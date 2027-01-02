"""The last hourly full CI runs of main, for the top of the status page (tangentswarm #918).

A runner on the host, outside this repo, tests main once an hour when it has new merges, and writes
the result of its last run to one JSON file ([web] full_ci_run). This module only reads that file:
no GitHub call, no write. own() is the same for the swarm's own repo: hourlyci writes that record
(tangentswarm #1026).

Each also tells the run that goes on now (tangentswarm #1071): `running`. Both runners hold run.lock
next to their record while they check or run. A start that is on disk counts only when the process
that holds the lock now is the one that wrote it, so a killed run is never shown as running.
"""
import json
import math
import os
import re
import time
from datetime import datetime
from pathlib import Path

from . import localcfg

RETRY_S = 0.05  # the runner does not write the file atomically: a read can meet half a file
LOG_TAIL = 64 * 1024  # bytes of checks.log that are searched for the start of a run
START_SLACK = 2  # s: the start of a process is known to about a second, and so is a line of checks.log
# The line that the platform runner writes at the start of a run. It has no running.json.
RUN_LINE = re.compile(r'^(\S+) run: \S+ ([0-9a-f]{7,40})\b[^(]*\((.*)\); log (.+)$', re.M)


def record_path():
    """[web] full_ci_run, else ~/.local/state/<name of the staged repo>-full-ci/last-run.json."""
    name = localcfg.MAIN_NAME or 'main'
    return localcfg.path('web', 'full_ci_run', default=Path.home() / f'.local/state/{name}-full-ci/last-run.json')


def _num(v):
    """v as a finite number of 0 or more, else None."""
    ok = isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0
    return v if ok else None


def _text(v):
    return v if isinstance(v, str) else ''


def read(path):
    """The record as a dict, or None when there is no file. Raises when it cannot be read."""
    for last in (False, True):
        try:
            d = json.loads(Path(path).read_text())
            break
        except FileNotFoundError:
            return None
        except ValueError:
            if last:
                raise
            time.sleep(RETRY_S)
    if not isinstance(d, dict):
        raise ValueError('the record is not a JSON object')
    return d


def own():
    """status() of the last hourly run of the swarm's own tests, or None when there is none."""
    from . import hourlyci
    return _status(hourlyci.state_dir() / 'last-run.json', localcfg.SWARM_REPO, _marked)


def status(path=None):
    """{repo, status, sha, subject, range, started, finished, total_s, slot_wait_s, error, log,
    suites: [{name, status, seconds}], running} of the last run. status: pass | fail | error, or
    'unknown' with the reason in error when the record cannot be read. running: {sha, subject, range,
    started, log} of the run that goes on now, else None. With no record: None, or status 'none' while
    the first run goes on. Never raises."""
    return _status(path, localcfg.MAIN_REPO, _logged)


def _marked(folder):
    """The start that hourlyci.mark() wrote, or None. With a result in it the tests are over."""
    d = read(folder / 'running.json')
    return None if d is None or d.get('finished') else d


def _logged(folder):
    """The last start in checks.log of the platform runner, or None."""
    with open(folder / 'checks.log', 'rb') as f:
        f.seek(max(0, f.seek(0, os.SEEK_END) - LOG_TAIL))
        found = RUN_LINE.findall(f.read().decode('utf-8', 'replace'))
    if not found:
        return None
    at, sha, rng, log = found[-1]
    return {'started': datetime.fromisoformat(at.replace('Z', '+00:00')).timestamp(), 'sha': sha, 'range': rng, 'log': log}


def _holder_started(lock):
    """The epoch time at which the process that holds the flock on lock started, or None when none
    holds it. It only reads /proc/locks: a try to take the lock here could make the runner skip."""
    from .localtests import _started_at
    st = os.stat(lock)
    key = f'{os.major(st.st_dev):02x}:{os.minor(st.st_dev):02x}:{st.st_ino}'
    for line in Path('/proc/locks').read_text().splitlines():
        parts = line.split()
        if len(parts) >= 6 and parts[1] == 'FLOCK' and parts[5] == key:
            return _started_at(int(parts[4]))
    return None


def _running(folder, start):
    """The run that goes on now, or None. start: _marked or _logged."""
    try:
        d = start(folder)
        at = _num(d.get('started')) if d else None
        holder = None if at is None else _holder_started(folder / 'run.lock')
        if holder is None or at < holder - START_SLACK:  # nobody runs, or an older run that was killed
            return None
        return {'started': at, **{k: _text(d.get(k)) for k in ('sha', 'subject', 'range', 'log')}}
    except (OSError, ValueError):
        return None


def _status(path, repo, start):
    path = record_path() if path is None else Path(path)
    now = _running(path.parent, start)  # before the record: a run that ends between the reads is in the record
    try:
        d = read(path)
    except Exception as e:  # the windows must still show
        return {'repo': repo, 'status': 'unknown', 'error': f'{type(e).__name__}: {e}'[:200],
                'suites': [], 'running': now}
    if d is None:
        return now and {'repo': repo, 'status': 'none', 'error': '', 'suites': [], 'running': now}
    rows = d.get('suites')
    out = {k: _text(d.get(k)) for k in ('sha', 'subject', 'range', 'error', 'log')}
    out.update({k: _num(d.get(k)) for k in ('started', 'finished', 'total_s', 'slot_wait_s')})
    out.update(
        repo=repo, running=None if now and (out['finished'] or 0) >= now['started'] else now,  # it sends its report
        status=_text(d.get('status')) or 'unknown',
        suites=[{'name': s['name'], 'status': _text(s.get('status')) or 'unknown', 'seconds': _num(s.get('seconds'))}
                for s in (rows if isinstance(rows, list) else []) if isinstance(s, dict) and _text(s.get('name'))])
    return out
