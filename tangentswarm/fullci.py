"""The last hourly full CI runs of main, for the top of the status page (tangentswarm #918).

A runner on the host, outside this repo, tests main once an hour when it has new merges, and writes
the result of its last run to one JSON file ([web] full_ci_run). This module only reads that file:
no GitHub call, no write. own() is the same for the swarm's own repo: hourlyci writes that record
(tangentswarm #1026).
"""
import json
import math
import time
from pathlib import Path

from . import localcfg

RETRY_S = 0.05  # the runner does not write the file atomically: a read can meet half a file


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
    return _status(hourlyci.state_dir() / 'last-run.json', localcfg.SWARM_REPO)


def status(path=None):
    """{repo, status, sha, subject, range, started, finished, total_s, slot_wait_s, error, log,
    suites: [{name, status, seconds}]} of the last run. status: pass | fail | error, or 'unknown'
    with the reason in error when the record cannot be read. None with no record. Never raises."""
    return _status(path, localcfg.MAIN_REPO)


def _status(path, repo):
    try:
        d = read(record_path() if path is None else path)
    except Exception as e:  # the windows must still show
        return {'repo': repo, 'status': 'unknown', 'error': f'{type(e).__name__}: {e}'[:200],
                'suites': []}
    if d is None:
        return None
    rows = d.get('suites')
    out = {k: _text(d.get(k)) for k in ('sha', 'subject', 'range', 'error', 'log')}
    out.update({k: _num(d.get(k)) for k in ('started', 'finished', 'total_s', 'slot_wait_s')})
    out.update(
        repo=repo, status=_text(d.get('status')) or 'unknown',
        suites=[{'name': s['name'], 'status': _text(s.get('status')) or 'unknown', 'seconds': _num(s.get('seconds'))}
                for s in (rows if isinstance(rows, list) else []) if isinstance(s, dict) and _text(s.get('name'))])
    return out
