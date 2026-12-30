"""State matrix of tangentswarm #772 (matrix rule #243): a local Staging test runner that died
(for example on a restart of swarm-promoted) is started again after runner_retry_s(), not after
setup_retry_s(), at most runner_retry_max() times in a row for one head. And start() launches the
runner in a systemd scope of its own, so a restart of swarm-promoted does not kill it.

Axes:
  - the 'error' record of the head: a running record whose runner pid is dead (verdict() turns
    it into 'error'), a legacy runner-death 'fail' record (#752), a spawn that did not start,
    and the control: a runner setup error (#712, always setup_retry_s());
  - the quick retries before it (gone_retries): none (a record written before #772), one less
    than the cap, and the cap;
  - its age: inside runner_retry_s(), between runner_retry_s() and setup_retry_s(), and past
    setup_retry_s();
  - the board: Project 4 (tangentcode/platform, through the Merging place tests step) and
    Project 6 (tangentcode/tangentswarm, through start(), as the Ready merge calls it).
Columns empty, partly full or full do not reach this code: start() and the tests step run for
one PR. The human-review label does not reach it. No feature flag is read here.

Self-check classes (AGENTS.md): 1 and 5 (a second pass at the same time starts one run, a
stale record does not reset the count), 3 (a failed spawn records 'error', not 'running', and
counts as a death), 4 (the scope unit and the records are keyed by owner/repo).
"""
import itertools
import time

import pytest

from tangentswarm import localtests as L, stagingplace as S

from pairwise import pairs

PTW, TS = 'tangentcode/platform', 'tangentcode/tangentswarm'
H = '7abcdef0' * 5
WF = 'web.yml'
REAL_SCOPE_OK = L.scope_ok  # conftest.py sets L.scope_ok to False for each test

RECORDS = ('dead-pid', 'legacy-exited', 'no-start', 'setup-error')
PRIOR = ('none', 'below-cap', 'at-cap')
AGES = ('quick', 'between', 'past')
BOARDS = (PTW, TS)
# the retry rule of start() reads three axes: all of them on Project 6, which calls it directly
STATE_MATRIX = ([(*cell, TS) for cell in itertools.product(RECORDS, PRIOR, AGES)]
                + [(*cell, PTW) for cell in pairs(RECORDS, PRIOR, AGES)])


@pytest.fixture
def knobs(tmp_path, monkeypatch):
    """Set the retry knobs; every expectation reads them back."""
    from tangentswarm import config
    p = tmp_path / 'retry.toml'
    p.write_text('[staging_tests]\nsetup_retry_minutes = 20\nrunner_retry_minutes = 2\nrunner_retry_max = 2\n')
    monkeypatch.setenv('TANGENTSWARM_CONFIG', str(p))
    config._cache.pop(p, None)
    assert (L.setup_retry_s(), L.runner_retry_s(), L.runner_retry_max()) == (1200, 120, 2)


class Spawn:
    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    def __call__(self, cmd, **kw):
        if self.fail:
            raise OSError('no python')
        self.calls.append(cmd)
        return type('P', (), {'pid': 4343})()


def prior_count(prior):
    return {'none': None, 'below-cap': L.runner_retry_max() - 1, 'at-cap': L.runner_retry_max()}[prior]


def age_s(age):
    q, s = L.runner_retry_s(), L.setup_retry_s()
    return {'quick': q - 30, 'between': (q + s) // 2, 'past': s + 30}[age]


def set_record(record, prior, age, repo, monkeypatch):
    now = int(time.time())
    finished = now - age_s(age)
    st = {'repo': repo, 'pr': 7, 'head': H, 'status': 'error', 'started': finished - 60,
          'finished': finished, 'pid': 4242, 'groups': []}
    n = prior_count(prior)
    if n is not None:
        st['gone_retries'] = n
    if record == 'dead-pid':  # verdict() finds it dead now and writes finished=now
        st.update(status='running')
        st.pop('finished')
    elif record == 'legacy-exited':
        st.update(status='fail', error='local test runner (pid 4242) exited unexpectedly')
    elif record == 'no-start':
        st.update(error='local test runner did not start: OSError: no python', pid=None)
    else:
        st.update(error='runner setup error: no Python on this host')
    monkeypatch.setattr(L, '_pid_alive', lambda pid: pid == 4343)
    L.write_state(repo, H, st)


def expected(record, prior, age):
    """(rerun now, gone_retries of the new run)."""
    if record == 'dead-pid':
        return False, None  # it died just now: never at once (no tight respawn loop)
    gone = record != 'setup-error'
    quick = gone and (prior_count(prior) or 0) < L.runner_retry_max()
    if age == 'past' or (age == 'between' and quick):
        return True, (prior_count(prior) or 0) + 1 if gone else 0
    return False, None


@pytest.mark.parametrize('record,prior,age,repo', STATE_MATRIX)
def test_runner_death_retry_matrix(knobs, monkeypatch, record, prior, age, repo):
    set_record(record, prior, age, repo, monkeypatch)
    sp = Spawn()
    logs = []
    if repo == PTW:  # Project 4: the Merging place tests step holds the PR and calls start()
        monkeypatch.setattr(S, 'TESTS', (WF,))
        monkeypatch.setattr(L, 'mode', lambda r, **k: 'local')
        real = L.start
        monkeypatch.setattr(L, 'start', lambda r, n, h, b='': real(r, n, h, b, spawn=sp))
        g = {'place_runs': lambda *a: {}, 'place_dispatch': lambda *a: [],
             'place_job': lambda *a: 'linux', 'place_log': lambda *a: ''}
        place = S.Place(g, None, out=logs.append, now=lambda: 1000, repo=PTW)
        monkeypatch.setattr(place, 'applying', lambda n, head: [WF])
        rec = {'step': 'tests'}
        res = place.step_tests({'number': 7, 'head': H, 'branch': 'feat'}, rec)
        assert res == 'hold' and rec['step'] == 'tests'
        assert any("not the PR's fault" in x for x in logs)
    else:  # Project 6: the Ready merge calls start() on each pass
        L.start(repo, 7, H, spawn=sp)
    rerun, count = expected(record, prior, age)
    st = L.read_state(repo, H)
    if rerun:
        assert len(sp.calls) == 1 and st['status'] == 'running' and st['pid'] == 4343
        assert st['gone_retries'] == count
    else:
        assert sp.calls == [] and L.verdict(repo, H)[0] == 'error'
        if record == 'dead-pid':
            assert st['status'] == 'error' and 'exited unexpectedly' in st['error']


def test_the_place_log_names_the_quick_retry_time(knobs, monkeypatch):
    monkeypatch.setattr(S, 'TESTS', (WF,))
    monkeypatch.setattr(L, 'mode', lambda r, **k: 'local')
    set_record('legacy-exited', 'none', 'quick', PTW, monkeypatch)
    real = L.start
    monkeypatch.setattr(L, 'start', lambda r, n, h, b='': real(r, n, h, b, spawn=Spawn()))
    logs = []
    place = S.Place({}, None, out=logs.append, now=lambda: 1000, repo=PTW)
    monkeypatch.setattr(place, 'applying', lambda n, head: [WF])
    place.step_tests({'number': 7, 'head': H, 'branch': 'feat'}, {'step': 'tests'})
    assert any(f'tried again {L.runner_retry_s() // 60} min after it' in x for x in logs)


def test_deaths_in_a_row_count_up_to_the_cap_then_wait_the_setup_time(knobs, monkeypatch):
    """Each quick retry whose runner dies again counts one more; at the cap the death waits
    setup_retry_s(). A run that ends any other way starts the count again."""
    alive = set()
    monkeypatch.setattr(L, '_pid_alive', lambda pid: pid in alive)
    sp = Spawn()
    L.write_state(PTW, H, {'repo': PTW, 'pr': 7, 'head': H, 'status': 'running', 'pid': 4242,
                           'started': int(time.time()) - 60})
    for i in range(1, L.runner_retry_max() + 1):
        assert L.verdict(PTW, H)[0] == 'error'  # the runner is dead: finished now
        assert L.start(PTW, 7, H, spawn=sp)['status'] == 'error'  # not at once
        st = L.read_state(PTW, H)
        L.write_state(PTW, H, dict(st, finished=int(time.time()) - L.runner_retry_s() - 1))
        assert L.start(PTW, 7, H, spawn=sp)['gone_retries'] == i and len(sp.calls) == i
    L.verdict(PTW, H)  # this one dies too: the cap is reached
    st = L.read_state(PTW, H)
    assert L.retry_after_s(st) == L.setup_retry_s()
    L.write_state(PTW, H, dict(st, finished=int(time.time()) - L.runner_retry_s() - 1))
    assert L.start(PTW, 7, H, spawn=sp)['status'] == 'error'
    L.write_state(PTW, H, dict(st, finished=int(time.time()) - L.setup_retry_s() - 1))
    assert L.start(PTW, 7, H, spawn=sp)['gone_retries'] == L.runner_retry_max() + 1
    # a setup error ends this run: the next run counts from 0 again
    st = L.read_state(PTW, H)
    L.write_state(PTW, H, dict(st, status='error', error='runner setup error: x',
                               finished=int(time.time()) - L.setup_retry_s() - 1))
    assert L.start(PTW, 7, H, spawn=sp)['gone_retries'] == 0


def test_a_spawn_failure_is_a_death_and_is_retried_quickly(knobs, monkeypatch):
    """Class 3: a spawn that fails records 'error', never 'running', and gets the quick retry."""
    st = L.start(PTW, 7, H, spawn=Spawn(fail=True))
    assert st['status'] == 'error' and L.runner_gone(st)
    assert L.retry_after_s(st) == L.runner_retry_s()


def test_two_passes_after_the_retry_time_start_one_run(knobs, monkeypatch):
    """Classes 1 and 5: the Merging step and the Ready merge both call start() after the
    retry time; the lock and the recheck give one run, and its count is set once."""
    set_record('legacy-exited', 'none', 'between', PTW, monkeypatch)
    sp = Spawn()
    a = L.start(PTW, 7, H, spawn=sp)
    b = L.start(PTW, 7, H, spawn=sp)
    assert len(sp.calls) == 1 and a['gone_retries'] == b['gone_retries'] == 1


def test_a_record_with_a_bad_count_reads_as_none(knobs):
    assert L._gone_retries({'gone_retries': 'x'}) == 0 and L._gone_retries(None) == 0


def test_runner_retry_never_exceeds_setup_retry(tmp_path, monkeypatch):
    from tangentswarm import config
    p = tmp_path / 'r.toml'
    p.write_text('[staging_tests]\nsetup_retry_minutes = 1\nrunner_retry_minutes = 5\n')
    monkeypatch.setenv('TANGENTSWARM_CONFIG', str(p))
    config._cache.pop(p, None)
    assert L.runner_retry_s() == L.setup_retry_s() == 60


# -- the runner's own scope -------------------------------------------------------------------

@pytest.mark.parametrize('repo', BOARDS)
def test_start_runs_the_runner_in_a_scope_of_its_own(knobs, monkeypatch, repo):
    """With a user bus, start() wraps the runner in systemd-run --scope (which execs it in
    place, so the recorded pid is the runner's). The unit name is qualified by repo."""
    seen = []
    monkeypatch.setattr(L, 'scope_ok', lambda env: seen.append(env.get('XDG_RUNTIME_DIR')) or True)
    sp = Spawn()
    st = L.start(repo, 7, H, 'feat', spawn=sp)
    cmd = sp.calls[0]
    assert cmd[:5] == ['systemd-run', '--user', '--quiet', '--scope', '--collect']
    unit = next(a for a in cmd if a.startswith('--unit='))
    assert unit.startswith(f'--unit={L.RUNNER_UNIT_PREFIX}{L.slug(repo)}-{H[:12]}-')
    inner = cmd[cmd.index('--') + 1:]
    assert inner[1:3] == ['-m', 'tangentswarm.localtests'] and inner[inner.index('--repo') + 1] == repo
    assert st['pid'] == 4343 and st['status'] == 'running' and seen and seen[0]


def test_start_runs_the_runner_plainly_with_no_user_bus(knobs, monkeypatch):
    monkeypatch.setattr(L, 'scope_ok', lambda env: False)
    sp = Spawn()
    L.start(PTW, 7, H, spawn=sp)
    assert sp.calls[0][1:3] == ['-m', 'tangentswarm.localtests']


def test_two_repos_get_two_scope_units(knobs, monkeypatch):
    """Class 4: the same head in two repos gives two units and two records."""
    monkeypatch.setattr(L, 'scope_ok', lambda env: True)
    sp = Spawn()
    L.start(PTW, 7, H, spawn=sp)
    L.start(TS, 7, H, spawn=sp)
    units = [next(a for a in c if a.startswith('--unit=')) for c in sp.calls]
    assert len(sp.calls) == 2 and units[0] != units[1]
    assert L.read_state(PTW, H)['repo'] == PTW and L.read_state(TS, H)['repo'] == TS



def test_the_scope_probe_runs_once_and_a_failed_probe_starts_plainly(knobs, monkeypatch):
    """Edge case 1: when systemd-run cannot make a scope, start() runs the runner plainly, so
    it does not die at once on every retry. The probe runs once per process."""
    monkeypatch.setattr(L, 'scope_ok', REAL_SCOPE_OK)
    monkeypatch.setattr(L, '_SCOPE_PROBE', {})
    monkeypatch.setattr(L.testslot, 'user_bus_ok', lambda env: True)
    probes = []

    def run(argv, **kw):
        probes.append(argv)
        return type('R', (), {'returncode': 1})()
    monkeypatch.setattr(L.subprocess, 'run', run)
    sp = Spawn()
    L.start(PTW, 7, H, spawn=sp)
    L.start(TS, 7, H, spawn=sp)
    assert len(probes) == 1 and probes[0][:4] == ['systemd-run', '--user', '--quiet', '--scope']
    assert all(c[1:3] == ['-m', 'tangentswarm.localtests'] for c in sp.calls) and len(sp.calls) == 2


def test_a_working_scope_probe_wraps_the_runner(knobs, monkeypatch):
    monkeypatch.setattr(L, 'scope_ok', REAL_SCOPE_OK)
    monkeypatch.setattr(L, '_SCOPE_PROBE', {})
    monkeypatch.setattr(L.testslot, 'user_bus_ok', lambda env: True)
    monkeypatch.setattr(L.subprocess, 'run', lambda argv, **kw: type('R', (), {'returncode': 0})())
    sp = Spawn()
    L.start(PTW, 7, H, spawn=sp)
    assert sp.calls[0][0] == 'systemd-run'


def test_no_user_bus_means_no_probe(knobs, monkeypatch):
    monkeypatch.setattr(L, 'scope_ok', REAL_SCOPE_OK)
    monkeypatch.setattr(L, '_SCOPE_PROBE', {})
    monkeypatch.setattr(L.testslot, 'user_bus_ok', lambda env: False)
    monkeypatch.setattr(L.subprocess, 'run', lambda *a, **k: pytest.fail('probed with no bus'))
    assert L.scope_ok({}) is False
