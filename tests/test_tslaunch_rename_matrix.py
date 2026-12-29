"""tangentswarm #905: p6launch is now tslaunch. What the version before the rename left behind (state
files, spool requests, the label of a held PR, event rows, the module name) still works, and
the promoted daemon's held queue drains it. No network: every GitHub, git and tmux call is a
fake (test_tslaunch.World)."""
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from tangentswarm import alerts, p6cap, promoted, spool, tslaunch as L

from test_p6held import held_run
from test_tslaunch import METH, TS

ROOT = Path(__file__).resolve().parent.parent
FILES = {'held.json': L.held_file, 'failed.json': L.failed_file, 'held-prs.json': L.held_prs_file,
         'brief-pending.json': L.brief_pending_file}


def old(name):
    p = Path(alerts.STATE).parent / f'p6launch-{name}'
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def rec(repo, n, at, **kw):
    return dict(kw, repo=repo, issue=n, title='t', after={}, at=at)


# -- the state files -------------------------------------------------------------------------

@pytest.mark.parametrize('name', FILES)
@pytest.mark.parametrize('was, now, want', [
    ({'a#1': {'at': 5}}, None, {'a#1': 5}),                                       # only the old file
    ({}, None, {}),                                                               # an empty old file
    ({'a#1': {'at': 5}}, {'b#1': {'at': 6}}, {'a#1': 5, 'b#1': 6}),               # one number, two repos
    ({'a#1': {'at': 5}}, {'a#1': {'at': 6}}, {'a#1': 6}),                         # the old one is older
    ({'a#1': {'at': 7}}, {'a#1': {'at': 6}}, {'a#1': 7}),                         # an old process wrote later
])
def test_the_old_state_file_is_taken_over_and_removed(name, was, now, want):
    old(name).write_text(json.dumps(was))
    new = old(name).with_name(f'tslaunch-{name}')
    if now is not None:
        new.write_text(json.dumps(now))
    assert FILES[name]() == new and not old(name).exists()
    assert {k: r['at'] for k, r in json.loads(new.read_text()).items()} == want


def test_an_old_file_written_again_after_the_move_is_merged_too():
    """Class 2: a process of the old version writes its file once more during the deploy."""
    old('held.json').write_text(json.dumps({f'{TS}#1': rec(TS, 1, 5)}))
    assert set(L.held()) == {f'{TS}#1'}
    L.drop_held(TS, 1)
    old('held.json').write_text(json.dumps({f'{METH}#1': rec(METH, 1, 6)}))
    assert L.in_flight() == {(METH, 1)}  # the new one is there, and the dropped one stays dropped


def test_a_move_that_stops_before_the_remove_is_done_again(monkeypatch):
    """Class 3: the old file goes only after the new one is written; a write that fails keeps both."""
    old('held.json').write_text(json.dumps({f'{TS}#1': rec(TS, 1, 5)}))
    new = old('held.json').with_name('tslaunch-held.json')
    new.write_text(json.dumps({f'{METH}#1': rec(METH, 1, 6)}))
    with monkeypatch.context() as m:
        def full(*a):
            raise OSError('disk full')
        m.setattr(L.os, 'replace', full)
        with pytest.raises(OSError):
            L.held_file()
    assert old('held.json').exists() and set(json.loads(new.read_text())) == {f'{METH}#1'}
    assert L.in_flight() == {(TS, 1), (METH, 1)} and not old('held.json').exists()


def test_a_broken_old_failed_file_still_stops_the_pull():
    old('failed.json').write_text('{not json')
    with pytest.raises(ValueError):
        L.backing_off()
    assert L.failed_file().read_text() == '{not json'


def test_a_broken_file_never_drops_the_records_of_the_other_one():
    new = L.held_file()
    new.write_text(json.dumps({f'{TS}#1': rec(TS, 1, 5)}))
    old('held.json').write_text('{not json')
    assert set(L.held()) == {f'{TS}#1'}
    assert old('held.json.bad').read_text() == '{not json'
    new.write_text('{not json')
    old('held.json').write_text(json.dumps({f'{TS}#2': rec(TS, 2, 5)}))
    L.held_file()
    assert new.read_text() == '{not json' and old('held.json').exists()


def test_the_kept_exceptions_of_the_old_dir_are_sent():
    d = old('pending')
    d.mkdir(parents=True)
    x = {'repo': TS, 'pr': 9, 'head': 'a' * 40, 'key': 'k', 'reason': 'r'}
    (d / 'x.json').write_text(json.dumps(x))
    sent = []
    assert L.retry_pending(tell=lambda *a, **k: sent.append(a) or True) == (1, 0)
    assert sent == [('exception', TS, 9)] and not d.exists() and not list(L.pending_dir().glob('*'))


# -- the held queue in the promoted daemon (board flow) ------------------------------------------

@pytest.mark.parametrize('free', [0, 1])
def test_the_daemon_queues_a_launch_held_before_the_rename(monkeypatch, free):
    monkeypatch.setattr(p6cap, 'headroom', lambda **kw: (free, 'the gate'))
    old('held.json').write_text(json.dumps({f'{TS}#1': rec(TS, 1, 5, by='pull')}))
    promoted.Promoter.__new__(promoted.Promoter).retry_p6held(now=1000.0)
    reqs = [(r['op'], r['repo'], r['issue'], r['by']) for r in spool.in_flight(ops=('tslaunch',))]
    assert reqs == ([('tslaunch', TS, 1, 'pull')] if free else [])
    assert set(L.held()) == (set() if free else {f'{TS}#1'})


# -- the spool op ------------------------------------------------------------------------------

def test_a_request_queued_under_the_old_op_is_in_flight_and_served(monkeypatch):
    spool.SPOOL.mkdir(parents=True, exist_ok=True)
    run = spool.SPOOL / '1-1.run.json'
    run.write_text(json.dumps({'op': 'p6launch', 'cwd': '/', 'repo': TS, 'issue': 98, 'at': 1}))
    assert L.in_flight() == {(TS, 98)}  # so no pull picks it again
    seen = []
    monkeypatch.setattr(L, 'execute', lambda req: seen.append((req['repo'], req['issue'])) or {'ok': True})
    assert spool.serve(run) == 0 and seen == [(TS, 98)]
    assert not list(spool.SPOOL.glob('1-1.*'))  # a no-answer op: no answer file stays


def test_an_old_caller_that_submits_the_old_op_queues_the_new_one():
    rid = spool.submit('p6launch', '/', repo=TS, issue=98)['queued']
    assert json.loads((spool.SPOOL / f'{rid}.req.json').read_text())['op'] == 'tslaunch'


# -- the label of a held PR -----------------------------------------------------------------------

@pytest.mark.parametrize('before', [True, False])
def test_the_label_that_the_hold_put_on_comes_off(tmp_path, monkeypatch, before):
    monkeypatch.setattr(p6cap, 'full', lambda *a, **k: None)
    w = held_run(tmp_path)
    if before:  # the record as the version before the rename wrote it
        path = L.held_prs_file()
        d = json.loads(path.read_text())
        for r in d.values():
            del r['label']
        old('held-prs.json').write_text(json.dumps(d))
        path.unlink()
        L.mark_held_pr(TS, 108, 98, 'held again')  # a new hold keeps the label it has
    w.tight = False
    w.launcher(cap=lambda: None).run()
    gone, = [a[4].rsplit('/', 1)[1] for a in w.gh if a[:4] == ['gh', 'api', '-X', 'DELETE'] and '/labels/' in a[4]]
    assert gone == (L.OLD_HELD_LABEL if before else L.HELD_LABEL)


# -- the names -----------------------------------------------------------------------------------

def test_the_old_module_name_is_the_same_module():
    out = subprocess.run([sys.executable, '-c', 'from tangentswarm import p6launch, tslaunch; '
                          'import tangentswarm.p6launch as q; print(p6launch is tslaunch is q)'],
                         cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == 'True', out.stderr


def test_the_old_name_is_only_in_the_compatibility_code():
    allowed = {'README.md', 'tangentswarm/p6launch.py', 'tangentswarm/tslaunch.py', 'tangentswarm/spool.py',
               # it reads the held file of before the rename (#904, HELD_FILES)
               'tangentswarm/launchstatus.py', 'tests/test_launchstatus.py',
               'web/server/issue_events.py', 'tests/test_issue_events.py', 'tests/' + Path(__file__).name}
    found = set()
    for top in ('tangentswarm', 'tests', 'web/server', 'web/src', 'deploy', 'docs', 'bin', 'README.md'):
        p = ROOT / top
        for f in [p] if p.is_file() else p.rglob('*'):
            if f.is_file() and '__pycache__' not in f.parts and 'node_modules' not in f.parts and re.search(
                    r'p6[-_]?launch', f.read_text(errors='replace'), re.I):
                found.add(str(f.relative_to(ROOT)))
    assert found <= allowed
