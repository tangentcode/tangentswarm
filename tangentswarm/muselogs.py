"""Local Muse token counts from the session logs of this host (tangentswarm #1077).

The server of Muse often sends no subscription usage (`muse usage --json`: server_sent_no_usage).
Then the swarm page shows how many tokens the Muse sessions on this host used. The counts say
nothing about the share of the subscription: Meta does not publish the allowance in tokens.

The logs are ~/.local/share/muse/sessions/YYYY/MM/DD/<session>/session.jsonl, and
.../<session>/subagent/<child>/session.jsonl. Several events report the same model call, so each
call is counted from one event only (checked on tcode, 2027-01-02, all 125 logs):

  goal_usage_attribution      the source for each call of a session or a subagent, and for a
                              compaction. It has no model name. The next line is the
                              model_completed of the same call, with the same numbers: that event
                              gives the model name and is never counted.
  a reminder child            its calls are in its own log and again in the log of its parent,
                              with another usage_id. The record of the parent names the child in
                              owner.owner_id. It counts only when the child has no log of its own.
  automated_review_completed  the source for a call of the automated reviewer. The reviewer also
                              has logs in <session>/approval-review/, but not for each review, and
                              their recorded_at is wrong (months off). Those logs are not read.

input_tokens contains the cached tokens. recorded_at is epoch microseconds.

Incremental: the state file keeps, for each log, its size, mtime and inode and the numbers of its
calls. A log that did not change is not opened. A log that changed is read again in full, so the
result is always the same as a full read. The state holds only numbers, times, model names and
hashes of ids: no prompt, no transcript, no credential. The caller (usage.Cache.refresh) holds
usage.lock. A state that is missing, broken or from another version means a full read.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = '.local/share/muse/sessions'
REVIEW_DIR = 'approval-review'
STATE_FILE = 'usage-muse-logs.json'
VERSION = 1
WINDOWS = (('5-hour', 5 * 3600), ('7-day', 7 * 86400), ('30-day', 30 * 86400))
KEEP_S = WINDOWS[-1][1] + 86400   # a day more than the longest window: a child and its parent stay together
MARKS = (b'"goal_usage_attribution"', b'"model_completed"', b'"automated_review_completed"')
MODEL_RE = re.compile(r'[A-Za-z0-9][\w.:/@+-]{0,63}', re.ASCII)


class Unreadable(Exception):
    """No log could be read. The message is safe to show."""


def _hash(s):
    return hashlib.sha256(s if isinstance(s, bytes) else str(s).encode()).hexdigest()[:20]


def _int(v):
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else 0


def _dict(v):
    return v if isinstance(v, dict) else {}


def _model(v):
    return v if isinstance(v, str) and MODEL_RE.fullmatch(v) else None


def _time(o):
    """recorded_at in epoch seconds, or None."""
    t = o.get('recorded_at')
    return t / 1e6 if isinstance(t, int) and not isinstance(t, bool) and t > 0 else None


def _parse(line):
    try:
        o = json.loads(line)
    except (ValueError, RecursionError):
        return None
    return o if isinstance(o, dict) else None


# One call: [key, time, model, input, cached, output, owner, own].
# owner: the hash of the child that made the call, or None. own: the record is in the child's own log.
KEY, TIME, MODEL, INPUT, CACHED, OUTPUT, OWNER, OWN = range(8)


def read_log(lines):
    """-> {'last': time of the last record, 'bad': malformed usage lines, 'calls': [...]}."""
    calls, pending, bad, last, tail = [], {}, 0, None, None
    for line in lines:
        if not line.endswith(b'\n'):
            break                         # Muse still writes this line; the next pass reads it
        tail = line
        if not any(m in line for m in MARKS):
            continue
        o = _parse(line)
        if o is None:
            bad += 1
            continue
        p = _dict(o.get('payload'))
        e = _dict(p.get('event'))
        kind, t = e.get('kind'), _time(o)
        if kind == 'model_completed':
            call, u = pending.pop(str(p.get('run_id')), None), _dict(e.get('usage'))
            if call and (_int(u.get('input_tokens')), _int(u.get('output_tokens'))) == (call[INPUT], call[OUTPUT]):
                call[MODEL] = _model(e.get('model'))
            continue
        if kind == 'goal_usage_attribution':
            r = _dict(e.get('record'))
            q, owner = _dict(r.get('quantity')), _dict(r.get('owner'))
            if q.get('unit') != 'tokens':
                continue
            child = owner.get('owner_id') if owner.get('owner_type') != 'main_root' else None
            call = [_hash(f"usage {r['usage_id']}") if r.get('usage_id') else _hash(line), t, None,
                    _int(q.get('input_tokens')), _int(q.get('cached_tokens')), _int(q.get('output_tokens')),
                    _hash(child) if child else None, bool(child) and child == _dict(o.get('stream')).get('id')]
        elif kind == 'automated_review_completed':
            u = _dict(e.get('usage'))
            call = [_hash(f"review {e['review_id']}") if e.get('review_id') else _hash(line), t,
                    _model(_dict(e.get('model')).get('model_id')), _int(u.get('input_tokens')),
                    _int(u.get('cached_input_tokens')), _int(u.get('output_tokens')), None, False]
        else:
            continue
        if not (call[INPUT] or call[OUTPUT]):
            continue                      # a tool or reminder record with no tokens
        if t is None:
            bad += 1                      # tokens with no time: no window can count them
            continue
        calls.append(call)
        last = max(last or t, t)
        if kind == 'goal_usage_attribution':
            pending[str(p.get('run_id'))] = call
    t = _time(_parse(tail) or {}) if tail else None
    if t is not None:
        last = max(last or t, t)
    return {'last': last, 'bad': bad, 'calls': calls}


def _stamp(st):
    return [st.st_size, st.st_mtime_ns, st.st_ino]


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _call_ok(c):
    return (isinstance(c, list) and len(c) == 8 and isinstance(c[KEY], str) and _num(c[TIME])
            and (c[MODEL] is None or _model(c[MODEL]) is not None)
            and all(isinstance(c[i], int) for i in (INPUT, CACHED, OUTPUT))
            and (c[OWNER] is None or isinstance(c[OWNER], str)) and isinstance(c[OWN], bool))


def _entry_ok(e):
    return (isinstance(e, dict) and isinstance(e.get('stamp'), list) and isinstance(e.get('bad'), int)
            and (e.get('last') is None or _num(e['last']))
            and isinstance(e.get('calls'), list) and all(_call_ok(c) for c in e['calls']))


def load_state(path):
    """{log: entry} of the last pass ({} when there is none, or it is not usable)."""
    try:
        d = json.loads(Path(path).read_text())
    except (OSError, ValueError, RecursionError):
        return {}
    files = d.get('files') if isinstance(d, dict) and d.get('version') == VERSION else None
    return {k: v for k, v in files.items() if _entry_ok(v)} if isinstance(files, dict) else {}


def save_state(path, files):
    """Write the state atomically. A failed write keeps the old one: the next pass reads more logs."""
    path = Path(path)
    tmp = path.with_name(f'.{path.name}.{os.getpid()}.{threading.get_ident()}.tmp')
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w') as f:
            json.dump({'version': VERSION, 'files': files}, f, separators=(',', ':'))
        os.replace(tmp, path)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(tmp)


def _logs(root):
    """-> ([log paths], number of directories that could not be listed)."""
    try:
        os.scandir(root).close()
    except OSError as e:
        raise Unreadable(f'cannot list the Muse session logs: {type(e).__name__}') from None
    errors, found = [], []
    for d, dirs, names in os.walk(root, onerror=errors.append):
        dirs[:] = [x for x in dirs if x != REVIEW_DIR]
        found += [Path(d) / n for n in names if n.endswith('.jsonl')]
    return sorted(found), sum(not isinstance(e, FileNotFoundError) for e in errors)


def collect(root, state=None, now=None):
    """-> ({log: entry} with the calls of the last KEEP_S seconds, number of unreadable places)."""
    old = load_state(state) if state else {}
    paths, unreadable = _logs(root)
    files, cutoff = {}, (time.time() if now is None else now) - KEEP_S
    for p in paths:
        rel = str(p.relative_to(root))
        try:
            entry = old.get(rel)
            if entry is None or entry['stamp'] != _stamp(p.stat()):
                with open(p, 'rb') as f:
                    stamp = _stamp(os.fstat(f.fileno()))   # before the read: a later append reads it again
                    entry = dict(read_log(f), stamp=stamp)
        except FileNotFoundError:
            continue                      # removed since the listing
        except OSError:
            unreadable += 1
            continue
        files[rel] = dict(entry, calls=[c for c in entry['calls'] if c[TIME] > cutoff])
    if unreadable and not files:
        raise Unreadable('cannot read any Muse session log')
    if state and files != old:
        save_state(state, files)
    return files, unreadable


def _sum(calls):
    i, c, o = (sum(x[k] for x in calls) for k in (INPUT, CACHED, OUTPUT))
    return {'input': i, 'cached': c, 'output': o, 'total': i + o}


def totals(root, state=None, clock=time.time):
    """The token totals of each window, with the models, and the time of the last activity."""
    files, unreadable = collect(root, state, clock())
    now = clock()                         # after the read: a call that came in during it is not "later"
    every = [c for e in files.values() for c in e['calls']]
    own = {c[OWNER] for c in every if c[OWN]}
    calls = {}
    for c in every:
        if c[OWN] or c[OWNER] not in own:
            calls.setdefault(c[KEY], c)   # a resumed or copied log can repeat a record
    windows = []
    for label, span in WINDOWS:
        inside = [c for c in calls.values() if now - span < c[TIME] <= now]
        models = [dict(_sum([c for c in inside if c[MODEL] == m]), model=m) for m in {c[MODEL] for c in inside}]
        models.sort(key=lambda m: (-m['total'], m['model'] or ''))
        windows.append(dict(_sum(inside), window=label, models=models))
    last = max((e['last'] for e in files.values() if e['last'] is not None and e['last'] <= now), default=None)
    return {'windows': windows, 'logs': len(files), 'unreadable': unreadable,
            # an old log with a bad line does not change the counts
            'bad_lines': sum(e['bad'] for e in files.values() if (e['last'] or now) > now - WINDOWS[-1][1]),
            'last_activity_at': None if last is None
            else datetime.fromtimestamp(last, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}
