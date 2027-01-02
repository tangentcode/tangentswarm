"""tangentswarm #918: the Merging run of a PR has unit tests only, and the status page shows the last
hourly full CI run of main.

Edge cases (the checklist of the brief):
  1 failure: a script with no unit selection, or one that raises, skips the group with a note; the
    whole suite never runs
  2 stale or partial reads: a record that is half written is read again; one that stays bad is
    'unknown', never a pass
  3 legacy: a platform script from before platform #1365 (its plan is the whole suite, or an app drive);
    a config with no full_only key; a record without the newer fields
  4 concurrent callers: the status page only reads; the run record keeps its lock (run_once)
"""
import fcntl
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from tangentswarm import config, fullci, localcfg, localtests as L, scheduledci as S, suiteprogress as P
from tangentswarm.localtests import _started_at

PTW = S.REPO
H = 'c' * 40
FULL = ['npm', 'run', 'test:run', '--', '--maxWorkers=1', '--no-file-parallelism']
APP = ('mna-app', 'mna-diagram')


class Group:
    def __init__(self, name, argv, cwd='.', env=None):
        self.name, self.argv, self.cwd, self.env = name, argv, cwd, env or {}

    def shell(self):
        return ' '.join(self.argv)


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    def write(text):
        p = tmp_path / 'config-918.toml'
        p.write_text(text)
        monkeypatch.setenv('TANGENTSWARM_CONFIG', str(p))
        config._cache.pop(p, None)
    return write


def script(groups, core=('web/core.test.mts',), paths=('web/x.mts',), names=('mna', *APP)):
    """scripts/affected-tests of platform. core None: a script with no named suites."""
    mod = SimpleNamespace(
        changed=lambda base, wt: list(paths), plan=lambda p, wt: (groups, ['n1']), python=lambda wt: 'true',
        Group=Group, full_group=lambda whys: Group('vitest', list(FULL)),
        suites=lambda py: {n: (['true', n], '.', {}, [], []) for n in names},
        vitest_test=lambda p: p.endswith('.test.mts'))
    if core is not None:
        mod.named = SimpleNamespace(CORE='unit-core', vitest_files=lambda name, root: list(core))
    return mod


@pytest.fixture
def merging(monkeypatch, tmp_path):
    """run(mod, job='') -> (the commands that ran, the run record, the run log)."""
    wt = tmp_path / 'wt'
    wt.mkdir()
    monkeypatch.setattr(L, '_prepare_worktree', lambda repo, head, branch, log: wt)
    monkeypatch.setattr(L, '_wake_cascade', lambda *a: None)

    def run(mod, job=''):
        ran = []

        def run_groups(groups, st, *a, **kw):
            ran.extend((g.name, list(g.argv)) for g in groups)
            return None, None, None
        monkeypatch.setattr(L, '_load_affected_tests', lambda w: mod)
        monkeypatch.setattr(L, '_run_groups', run_groups)
        d = tmp_path / 'job' if job else None
        assert L.run_once(PTW, 7, H, 'feat', state_dir=d, job=job) == 0
        st = L.read_state(PTW, H, d)
        return ran, st, Path(st['log']).read_text()
    run.wt = wt
    return run


# ---------------------------------------------------------------- the run of a PR

def test_a_full_vitest_plan_runs_unit_core_and_the_changed_tests_not_the_whole_suite(merging):
    (merging.wt / 'web').mkdir()
    (merging.wt / 'web/new.test.mts').write_text('')
    mod = script([Group('vitest', list(FULL))],
                 paths=['package.json', 'web/new.test.mts', 'web/gone.test.mts'])
    ran, st, log = merging(mod)
    assert ran == [('vitest', ['npx', 'vitest', 'run', '--maxWorkers=1', '--no-file-parallelism',
                               'web/core.test.mts', 'web/new.test.mts'])]
    assert P.find(st['suites'], 'vitest')['status'] != P.SKIPPED
    assert st['notes'][0] == 'n1' and '2 unit test files' in st['notes'][1] and '2 unit test files' in log
    assert 'test:run' not in log


@pytest.mark.parametrize('core', [None, ()])
def test_a_repo_with_no_unit_selection_skips_the_whole_suite_with_a_note(merging, core):
    ran, st, log = merging(script([Group('vitest', list(FULL)), Group('rs', ['true'])], core=core))
    assert [n for n, _ in ran] == ['rs']
    e = P.find(st['suites'], 'vitest')
    assert (e['status'], e['why']) == (P.SKIPPED, P.FULL_ONLY)
    assert 'vitest: skipped' in log


def test_a_selection_that_raises_skips_the_whole_suite(merging):
    mod = script([Group('vitest', list(FULL))])
    mod.named.vitest_files = lambda name, root: 1 / 0
    assert merging(mod)[0] == []


@pytest.mark.parametrize('suites', ['', 'suites = { "%s" = ["mna", "mna-app", "mna-diagram"] }\n' % PTW])
def test_a_change_of_serve_rs_runs_no_app_drive(merging, cfg, suites):
    """Also with a config that names the drives in suites and has no full_only key."""
    cfg('[staging_tests]\n' + suites)
    mod = script([Group(n, ['true']) for n in ('mna', *APP)], paths=['tools/mna/src/serve.rs'])
    ran, st, log = merging(mod)
    assert [n for n, _ in ran] == ['mna']
    for n in APP:
        e = P.find(st['suites'], n)
        assert (e['status'], e['why']) == (P.SKIPPED, P.FULL_ONLY)
        assert f'{n}: runs in the full CI of main only' in log


def test_full_only_is_a_setting_per_repo(cfg):
    cfg('[staging_tests]\nfull_only = { "o/a" = ["slow"], "o/b" = [], "o/c" = "one" }\n')
    assert [L.full_only(r) for r in ('o/a', 'o/b', 'o/c', 'o/d')] == [('slow',), (), ('one',), L.DEFAULT_FULL_ONLY]


@pytest.mark.parametrize('argv, full', [
    (FULL, True), (['npm', 'run', 'test:run'], True), (['npx', 'vitest', 'run', '--maxWorkers', '1'], True),
    (['npx', 'vitest'], True),
    ([*FULL, 'web/a.test.mts'], False), (['npx', 'vitest', 'run', '--maxWorkers=1', 'api/ts/docs'], False),
    (['npx', 'vitest', 'run', '--config', 'proto/x/vitest.config.mts', '--maxWorkers=1'], False),
    (['npx', 'vitest', 'run', '--config=proto/x/vitest.config.mts'], False),
    (['npm', 'test'], False), (['npm', 'run', 'api-docs'], False), (['cargo', 'test'], False)])
def test_which_commands_are_the_whole_vitest_suite(argv, full):
    assert L.full_vitest(argv) is full


# ---------------------------------------------------------------- the scheduled full run

def test_a_scheduled_run_still_runs_every_suite(merging, cfg):
    """The whole Vitest suite and the app drives, also when suites does not name the drives."""
    cfg('[staging_tests]\nsuites = { "%s" = ["vitest", "mna"] }\n' % PTW)
    ran, st, _ = merging(script([]), job='nightly')
    assert dict(ran)['vitest'] == FULL
    assert {'vitest', 'mna', *APP} <= {n for n, _ in ran}
    assert all(s['status'] != P.SKIPPED for s in st['suites'])


def test_a_full_only_suite_that_main_lost_is_an_error(tmp_path, cfg):
    cfg('[staging_tests]\nsuites = { "%s" = ["vitest", "mna"] }\n' % PTW)
    with pytest.raises(L.SetupError, match='mna-diagram'):
        S.nightly_groups(PTW, script([], names=('mna', 'mna-app')), tmp_path)


# ---------------------------------------------------------------- the last hourly run (fullci)

RECORD = {'sha': 'a' * 40, 'subject': 'Merge x', 'range': 'a..b', 'started': 100, 'finished': 200, 'log': '/x.log',
          'status': 'fail', 'error': '', 'total_s': 99.5, 'slot_wait_s': 3.0, 'started_et': 'not used',
          'suites': [{'name': 'vitest', 'status': 'pass', 'exit': 0, 'seconds': 355.2, 'summary': ''},
                     {'name': 'svc/rs', 'status': 'fail', 'exit': 1, 'seconds': 10, 'summary': ''}]}


def test_the_record_of_the_last_run_is_read(tmp_path):
    p = tmp_path / 'last-run.json'
    p.write_text(json.dumps(RECORD))
    st = fullci.status(p)
    assert (st['repo'], st['status'], st['sha'], st['finished'], st['total_s']) == (
        localcfg.MAIN_REPO, 'fail', 'a' * 40, 200, 99.5)
    assert st['suites'] == [{'name': 'vitest', 'status': 'pass', 'seconds': 355.2},
                            {'name': 'svc/rs', 'status': 'fail', 'seconds': 10}]


def test_no_record_is_none_and_a_bad_record_is_unknown_never_a_pass(tmp_path, monkeypatch):
    monkeypatch.setattr(fullci, 'RETRY_S', 0)
    p = tmp_path / 'last-run.json'
    assert fullci.status(p) is None
    for text in ('', '{"status": "pa', '[]'):
        p.write_text(text)
        st = fullci.status(p)
        assert st['status'] == 'unknown' and st['error'] and st['suites'] == []
    p.write_text('{"suites": [1, {"name": "x", "seconds": "bad"}], "total_s": NaN}')
    st = fullci.status(p)
    assert st['status'] == 'unknown' and st['total_s'] is None and st['finished'] is None
    assert st['suites'] == [{'name': 'x', 'status': 'unknown', 'seconds': None}]


def test_a_half_written_record_is_read_again(tmp_path, monkeypatch):
    p = tmp_path / 'last-run.json'
    p.write_text('{"status": "pa')
    monkeypatch.setattr(fullci, 'time', SimpleNamespace(sleep=lambda s: p.write_text(json.dumps(RECORD))))
    assert fullci.status(p)['status'] == 'fail'


def stamp(t):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(t))


def test_the_run_that_goes_on_now_comes_from_the_log_and_the_lock_of_the_runner(tmp_path):
    p, log, now = tmp_path / 'last-run.json', tmp_path / 'checks.log', int(time.time())
    line = '{} run: origin/main {} has new merges (aaaaaaaa..{} (3 commits)); log /x/{}.log\n'
    old = line.format(stamp(now - 7200), 'b' * 8, 'b' * 8, 'b') + f'{stamp(now - 7000)} done: fail at bbbbbbbb in 3m20s\n'
    going = old + line.format(stamp(now), 'c' * 8, 'c' * 8, 'c') + f'{stamp(now)} skip: a previous full CI run is still going\n'
    p.write_text(json.dumps(RECORD))
    with open(tmp_path / 'run.lock', 'a') as f:
        log.write_text(going)
        assert fullci.status(p)['running'] is None  # the runner was killed: nobody holds the lock
        fcntl.flock(f, fcntl.LOCK_EX)
        st = fullci.status(p)
        assert st['status'] == 'fail' and st['running'] == {
            'started': now, 'sha': 'c' * 8, 'subject': '', 'range': 'aaaaaaaa..cccccccc (3 commits)', 'log': '/x/c.log'}
        p.write_text('[]')  # a record that cannot be read does not hide the run
        assert fullci.status(p)['status'] == 'unknown' and fullci.status(p)['running']
        p.write_text(json.dumps(dict(RECORD, started=now, finished=now + 1)))
        assert fullci.status(p)['running'] is None  # it has its result, and only sends the report
        p.write_text(json.dumps(RECORD))
        log.write_text(old.replace(stamp(now - 7200), stamp(_started_at(os.getpid()) - 60)))
        assert fullci.status(p)['running'] is None  # a check holds the lock, and the last start is not its own
        log.unlink()
        assert fullci.status(p)['running'] is None


def test_a_look_at_the_lock_never_takes_it(tmp_path, monkeypatch):
    """A runner that finds its lock taken skips the hour."""
    (tmp_path / 'run.lock').touch()
    monkeypatch.setattr(fcntl, 'flock', lambda *a: pytest.fail('took the lock'))
    assert fullci._holder_started(tmp_path / 'run.lock') is None


def test_the_path_comes_from_the_config_or_the_name_of_the_repo(cfg, tmp_path):
    cfg('[web]\nfull_ci_run = "~/x.json"\n')
    assert fullci.record_path() == Path.home() / 'x.json'
    cfg('[project]\nnumber = 4\n')
    assert fullci.record_path() == Path.home() / f'.local/state/{localcfg.MAIN_NAME}-full-ci/last-run.json'
