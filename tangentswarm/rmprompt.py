"""Claude's permission prompt for an rm that it cannot check (tangentswarm #1066).

Claude Code stops on this prompt when it cannot tell what an rm would remove, also in a worker
that runs with no other permission prompts (the captures of methodology #469 and #147):

     | $ rm -rf "$(cat .scratch/run)"
    - - - - - - - - - - - - - - - - - - - - - -   (a dashed rule)
     | Dangerous rm operation on statically-unresolvable target: command
     | substitution output

     Do you want to proceed?
     > 1. Yes
       2. No
     tab to amend - ctrl+x r to report unwanted prompt - esc to cancel

Nothing answered it, so the worker waited there with its job half done.

The rules:

  1. Workers are told not to write such a command (gatechecks.RM_RULE, in every brief).
  2. When the prompt shows anyway, the pane watcher (panewatch) answers No, never Yes: the swarm
     cannot see what the command would remove either. Then it tells the worker (TELL) to remove
     the literal path in a command of its own, so the worker goes on.
  3. The cursor starts on Yes, so a bare Enter would run the rm. The answer moves the cursor,
     reads the screen again, and sends Enter only with the cursor on the No line of this prompt.
  4. One answer at a time per pane (resumedialog.pane_lock). The screen is read after the lock.
  5. A No that was given and not yet told is kept on disk (the 'owed' time in the records), so a
     failed send or a restart of the watcher does not leave a worker that only knows "No".
  6. A worker that comes back to the prompt after MAX_NOES answers in WINDOW s, a prompt that
     stays, and a message that does not arrive in TELL_WAIT s go to the board's bot (panewatch).
     A prompt that the bot got ('stuck' in the records) gets no more keys: the bot or a person
     works on that pane until it leaves the prompt.
  7. Time alone never ends an 'owed' or a 'stuck' of a live pane: only what the watcher saw of that
     pane does (settle, set_stuck). A record is dropped only when its pane is gone, or when it
     holds nothing but old answers (prune).
"""
import contextlib
import fcntl
import json
import os
import re
import threading
import time
from pathlib import Path

from . import resumedialog

MAX_NOES = int(os.environ.get('SWARM_RM_MAX_NOES', '3'))  # answers to one Claude in WINDOW before the bot gets it
WINDOW = int(os.environ.get('SWARM_RM_WINDOW', '3600'))  # s
TELL_WAIT = int(os.environ.get('SWARM_RM_TELL_WAIT', '300'))  # s the message is tried before the bot gets it
KEY_WAIT = 1.0  # s after a key before the screen is read again
MAX_MOVES = 4   # cursor keys before the answer gives up
DEPTH = 30      # the prompt's reason and options sit this close to the bottom of the screen
RULE_RE = re.compile(r'^\s*\u254c{10,}\s*$')  # the dashed rule between the command and the reason
REASON_RE = re.compile(r'^Dangerous rm operation\b', re.I)
QUESTION_RE = re.compile(r'^\s*Do you want to proceed\?\s*$', re.I)
OPTION_RE = re.compile(r'^\s*(?P<sel>[\u276f>\u203a])?\s*\d\.\s+(?P<label>Yes|No)\b')
TELL = ("Coordinator: you stopped on Claude Code's permission prompt for an rm command ({reason}). The swarm "
        "answered No, so no part of that command ran. Do not send the same command again. Read the path first, "
        "check that it is your own scratch path, then remove it in a command of its own with the literal "
        "absolute path: no $(...), no variable, no glob and no cd. Skip the removal if you do not need it. "
        "Then go on with your job.")


# -- the screen ------------------------------------------------------------------------

def parse(screen):
    """{'reason', 'options': [(label, selected)]} when screen (plain or with escapes) is the live
    prompt, else None. The reason is the block right under the last dashed rule, so the words in
    the command itself, or in the transcript, are not the prompt."""
    from . import agents
    lines = [l.rstrip() for l in agents.strip_ansi(screen or '').split('\n') if l.strip()][-DEPTH:]
    ask = next((i for i in range(len(lines) - 1, -1, -1) if QUESTION_RE.match(lines[i])), None)
    if ask is None:
        return None
    rule = next((i for i in range(ask - 1, -1, -1) if RULE_RE.match(lines[i])), None)
    if rule is None:
        return None
    reason = ' '.join(' '.join(l.strip().strip('\u2502').strip() for l in lines[rule + 1:ask]).split())
    below = lines[ask + 1:]
    opts = [(m.group('label'), bool(m.group('sel'))) for m in map(OPTION_RE.match, below) if m]
    if not REASON_RE.match(reason) or not any('esc to cancel' in l.lower() for l in below) \
            or not {'Yes', 'No'} <= {label for label, _ in opts}:
        return None
    return dict(reason=reason, options=opts)


def on_prompt(screen):
    return parse(screen) is not None


def tell_text(reason):
    """The one-line message to the worker after the No."""
    return TELL.format(reason=reason.encode('ascii', 'replace').decode()[:200])


# -- the answer ------------------------------------------------------------------------

def answer(read, send, sleep=time.sleep, *, pane, lock_wait=None, before=None):
    """Answer the prompt of pane with No, under its lock (rule 4). read() -> the pane's screen
    now; send(key) sends one tmux key; before(reason) runs right before the Enter. Returns None
    when the screen is not the prompt (the worker went on), else {'answered', 'reason', 'why',
    'keys'}: answered is True only when the prompt is gone after the Enter."""
    with resumedialog.pane_lock(pane, lock_wait) as got:
        if not got:
            return dict(answered=False, reason='', keys=[], why=f"another answer held the pane {pane}")
        return _answer(read, send, sleep, before)


def _answer(read, send, sleep, before):
    got = parse(read())
    if got is None:
        return None
    out = dict(answered=False, reason=got['reason'], why='', keys=[])
    while True:
        if got is None or got['reason'] != out['reason']:  # checked as a whole before every key
            out['why'] = 'the prompt went away or changed after a cursor key and before Enter'
            return out
        labels = [label for label, _ in got['options']]
        cursor = next((i for i, (_, sel) in enumerate(got['options']) if sel), None)
        if cursor is None:
            out['why'] = 'no cursor on the prompt'
            return out
        if labels[cursor] == 'No':
            break
        if len(out['keys']) >= MAX_MOVES:
            out['why'] = f"the cursor did not reach the No line after {MAX_MOVES} keys"
            return out
        key = 'Down' if labels.index('No') > cursor else 'Up'
        send(key)
        out['keys'].append(key)
        sleep(KEY_WAIT)
        got = parse(read())
    if before:
        before(out['reason'])
    send('Enter')
    out['keys'].append('Enter')
    sleep(KEY_WAIT)
    out['answered'] = not on_prompt(read())
    out['why'] = 'the swarm cannot see what the command would remove' if out['answered'] else \
        'the prompt stayed after Enter on the No line'
    return out


def note(res):
    """One line about an answer() result."""
    if res is None:
        return "not on Claude's rm prompt"
    did = 'answered' if res['answered'] else 'tried to answer'
    return (f"{did} Claude's rm permission prompt with No: {res['why']}; keys: {' '.join(res['keys']) or 'no key'}"
            + (f"; the prompt: {res['reason'][:200]}" if res['reason'] else ''))


def log(res, pane, source, pr=None, repo=None):
    """One events DB row for an answer. Never raises."""
    if res is None:
        return
    from . import eventdb
    eventdb.log_event('rm-prompt', source=source, action='answered' if res['answered'] else 'not-answered',
                      pr=pr, actor=pane, repo=repo, notes=[note(res)], detail={'keys': res['keys']})


def answer_pane(pane, source, capture=None, sendkey=None, sleep=time.sleep, pr=None, repo=None, before=None):
    """answer() on a tmux pane, logged. Returns the result (None: not on the prompt)."""
    from . import tmux
    capture = capture or (lambda: tmux.capture_pane(pane, escapes=True))
    sendkey = sendkey or (lambda k: tmux.run_checked([tmux.TMUX, 'send-keys', '-t', pane, k]))
    res = answer(capture, sendkey, sleep, pane=pane, before=before)
    log(res, pane, source, pr=pr, repo=repo)
    return res


# -- the records: {"<pane id>/<pane pid>": {'noes': [time], 'owed': time or None, 'reason',
# 'stuck': the time the bot got the prompt that the pane is still on, or None}} ------

def key(p):
    """A pane id is used again after a restart of tmux, so the pane's own pid is in the key."""
    return f"{p['id']}/{p.get('pane_pid') or ''}"


def path():
    from . import alerts
    return Path(alerts.STATE).with_name('panewatch-rm.json')  # read at call time: tests move STATE


def load():
    """The records as they are now, read only. {} when there are none."""
    try:
        d = json.loads(path().read_text())
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


@contextlib.contextmanager
def records():
    """The records, read under their lock and written (atomically) when the block ends."""
    f = path()
    f.parent.mkdir(parents=True, exist_ok=True)
    with open(f.with_name(f.name + '.lock'), 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            d = load()
            yield d
            tmp = f.with_name(f'.{f.name}.{os.getpid()}.{threading.get_ident()}')
            tmp.write_text(json.dumps(d, indent=1, sort_keys=True))
            os.replace(tmp, f)
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def noes(p, now):
    """How many times this Claude's prompt was answered with No in the last WINDOW s."""
    return len([t for t in (load().get(key(p)) or {}).get('noes', []) if now - t < WINDOW])


def owe(p, reason, now):
    """Before the Enter: the worker of p gets TELL (rule 5)."""
    with records() as d:
        r = d.setdefault(key(p), {})
        r.update(owed=now, reason=reason)


def settle(p):
    """Nothing is owed to p any more."""
    with records() as d:
        if key(p) in d:
            d[key(p)]['owed'] = None


def count(p, now):
    """Count a No that was given; its message is still owed."""
    with records() as d:
        r = d.setdefault(key(p), {})
        r['noes'] = [t for t in r.get('noes', []) if now - t < WINDOW] + [now]


def owed(p):
    """{'owed', 'reason'} of the message that p still gets, or None."""
    r = load().get(key(p)) or {}
    return r if r.get('owed') else None


def stuck(p):
    """True when the bot of the board was told about the prompt that p is on."""
    return bool((load().get(key(p)) or {}).get('stuck'))


def set_stuck(p, at):
    """at: the time the bot was told, or None when the pane left that prompt."""
    with records() as d:
        d.setdefault(key(p), {})['stuck'] = at


def _spent(k, r, live, now):
    """True when record r of key k has no more use (rule 7). A pane that is not listed is gone
    only WINDOW s after its last record, so one short listing drops nothing."""
    last = max([r.get('owed') or 0, r.get('stuck') or 0, *(r.get('noes') or [])])
    return now - last >= WINDOW and (k not in live or not (r.get('owed') or r.get('stuck')))


def prune(panes, now):
    """Drop the spent records. panes: every pane of this pass."""
    live = {key(p) for p in panes}
    if any(_spent(k, r, live, now) for k, r in load().items()):  # no write in an ordinary pass
        with records() as d:  # read again under the lock
            for k in [k for k, r in d.items() if _spent(k, r, live, now)]:
                del d[k]
