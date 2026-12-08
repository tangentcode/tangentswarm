"""tangentswarm #360: the suite must not depend on the caller's environment. The live units set
SWARM_CURSOR_MODEL=grok-4.7 (and SWARM_P6_LIVE_TARGET=10), and the deploy's test run inherited
them, so a cursor_workers test recorded an extra model and main 45c0225 did not deploy."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

import testknobs
from tangentswarm import cursor_workers as CW
from tangentswarm import deploy as D
from tangentswarm import launches, p6cap, slots
from test_deploy import NEW, Fake, deploy

ROOT = Path(__file__).resolve().parent.parent
# the settings the swarm-webhook and swarm-promoted units set on the host (#360)
SERVICE_ENV = {'SWARM_CURSOR_MODEL': 'grok-4.7', 'SWARM_P6_LIVE_TARGET': '10',
               'TANGENTSWARM_STATE_DIR': '/nonexistent/live-state'}


def test_the_model_is_pinned_and_no_swarm_setting_reaches_a_test():
    # tangentswarm #321: only the knobs of this run (TANGENTSWARM_TEST_KNOBS) get through
    assert CW.MODEL == (testknobs.ACTIVE.get('SWARM_CURSOR_MODEL') or None)
    assert not [k for k in os.environ if k.startswith('SWARM_') and k not in testknobs.ACTIVE and
                k not in ('SWARM_DEPLOY_STATE', 'SWARM_FLOW_LIVE',  # the fixture sets these, all
                          'SWARM_WEB_ROOT', 'SWARM_WEB_RESTART')]  # to tmp_path and 'off' (#401)
    assert os.environ['SWARM_WEB_RESTART'] == 'off' and '/ver/swarm-status-page/' not in os.environ['SWARM_WEB_ROOT']


# tangentswarm #321: where each knob of the guard run lands, and how it is read
KNOB_ATTRS = {
    'SWARM_P6_LIVE_TARGET': (p6cap, 'LIVE_TARGET', int),
    'SWARM_MAX_CLAUDES': (slots, 'MAX_CLAUDES', int),
    'SWARM_CONFLICT_MAX_CLAUDES': (slots, 'CONFLICT_MAX_CLAUDES', int),
    'SWARM_CONFLICT_AVAIL_MIN_GB': (slots, 'CONFLICT_AVAIL_MIN', lambda v: int(float(v) * 1024 ** 3)),
    'SWARM_LOAD_PER_CPU': (launches, 'LOAD_PER_CPU', float),
    'SWARM_CURSOR_MODEL': (CW, 'MODEL', str),
}


def test_the_run_knobs_reach_the_modules():
    """Run by the subprocess tests below with knobs set; with none it checks nothing."""
    for name, value in testknobs.ACTIVE.items():
        if name in KNOB_ATTRS:
            mod, attr, read = KNOB_ATTRS[name]
            assert getattr(mod, attr) == read(value), name


def run_suite(knobs, *tests):
    env = {k: v for k, v in os.environ.items() if not k.startswith(('SWARM_', 'TANGENTSWARM_'))}
    env.update(TANGENTSWARM_TEST_KNOBS=knobs, PYTHONDONTWRITEBYTECODE='1')
    return subprocess.run([sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider', *tests],
                          cwd=ROOT, env=env, capture_output=True, text=True, timeout=300)


def test_the_deploy_knobs_reach_the_modules_of_a_test_run():
    """The guard of #321: a run with TANGENTSWARM_TEST_KNOBS sees the knobs as the modules read
    them at import. With the #320 pin (LIVE_TARGET = 4 in conftest) this fails."""
    assert set(testknobs.parse_knobs(D.TEST_KNOBS)) & set(KNOB_ATTRS) == set(KNOB_ATTRS)
    r = run_suite(D.TEST_KNOBS, 'tests/test_service_env.py::test_the_run_knobs_reach_the_modules',
                  'tests/test_service_env.py::test_the_model_is_pinned_and_no_swarm_setting_reaches_a_test')
    assert r.returncode == 0 and '2 passed' in r.stdout, r.stdout[-2000:] + r.stderr[-2000:]


@pytest.mark.parametrize('cap', [3, 10])
def test_the_cap_tests_pass_under_another_cap(cap):
    """The incident of #321: SWARM_P6_LIVE_TARGET=10 on the host failed the cap tests at deploy."""
    r = run_suite(f'SWARM_P6_LIVE_TARGET={cap}', 'tests/test_p6merge.py', 'tests/test_p6pull.py',
                  'tests/test_p6cap.py', '-k', 'pull or slot or queued or cap')
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]


def test_a_bad_knob_fails_the_run():
    assert testknobs.parse_knobs('SWARM_A=1,SWARM_B=x SWARM_C=2.5') == \
        {'SWARM_A': '1', 'SWARM_B': 'x', 'SWARM_C': '2.5'}
    assert testknobs.parse_knobs('') == {}
    for bad in ('SWARM_A', 'SWARM_A=', 'HOME=/x', 'TANGENTSWARM_STATE_DIR=/live'):
        with pytest.raises(ValueError):
            testknobs.parse_knobs(bad)
    r = run_suite('SWARM_P6_LIVE_TARGET', 'tests/test_service_env.py::test_the_run_knobs_reach_the_modules')
    assert r.returncode != 0 and 'bad pair' in r.stdout + r.stderr


def test_the_cursor_launch_test_passes_under_the_service_environment(tmp_path):
    """The failing test of the 45c0225 deploy, run in a fresh interpreter whose environment has
    the service settings: the import-time read of SWARM_CURSOR_MODEL must not leak into it."""
    env = dict(os.environ, **SERVICE_ENV, PYTHONDONTWRITEBYTECODE='1')
    test = 'tests/test_cursor_workers.py::test_start_launches_the_agent_on_the_pr_branch_and_records_it'
    r = subprocess.run([sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider', test],
                       cwd=ROOT, env=env, capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]


def test_test_env_drops_every_swarm_setting_and_keeps_the_rest():
    env = D.test_env({**SERVICE_ENV, 'SWARM_FLOW_LIVE': '/live', 'PATH': '/bin', 'HOME': '/h',
                      'XSWARM_KEEP': '1'}, knobs='')
    assert env == {'PATH': '/bin', 'HOME': '/h', 'XSWARM_KEEP': '1'}
    # tangentswarm #321: the only setting added is the knob list, never a service value
    env = D.test_env({**SERVICE_ENV, 'TANGENTSWARM_TEST_KNOBS': 'SWARM_P6_LIVE_TARGET=10', 'PATH': '/bin'})
    assert env == {'PATH': '/bin', 'TANGENTSWARM_TEST_KNOBS': D.TEST_KNOBS}
    assert testknobs.parse_knobs(D.TEST_KNOBS)['SWARM_P6_LIVE_TARGET'] not in ('4', '10')  # not default, not live


def test_the_deploy_test_run_starts_from_a_scrubbed_environment(tmp_path, monkeypatch):
    for k, v in SERVICE_ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv('PATH', '/usr/bin:/bin')
    f = Fake()
    row, _ = deploy(f, tmp_path=tmp_path)
    assert row['result'] == 'deployed'
    (i,) = [i for i, c in enumerate(f.calls) if c[1:3] == ['-m', 'pytest']]
    env = f.envs[i]
    assert [k for k in env if k.startswith(('SWARM_', 'TANGENTSWARM_'))] == ['TANGENTSWARM_TEST_KNOBS']
    assert env['TANGENTSWARM_TEST_KNOBS'] == D.TEST_KNOBS  # #321: the run uses non-default knobs
    (add,) = [c for c in f.git('worktree') if c[1] == 'add' and c[-1] == NEW]
    assert env['PYTHONPATH'] == add[-2] and env['PATH'] == '/usr/bin:/bin'


def test_the_slot_tests_pass_under_minimal_knobs():
    """Codex on #338: a test that needs a minimum slot count or cap sets it. With
    SWARM_NEW_SLOTS=1 the two-launch scenario expected two launches; the neighbors needed
    NEW_SLOTS_SHORT >= 2 and MAX_CLAUDES > 5."""
    knobs = ('SWARM_NEW_SLOTS=1,SWARM_NEW_SLOTS_SHORT=1,SWARM_REWORK_SLOTS=1,SWARM_CURSOR_MAX=1,'
             'SWARM_READY_TARGET=1,SWARM_STAGING_FLOOR=1,SWARM_P6_LIVE_TARGET=3,SWARM_MAX_CLAUDES=4,'
             'SWARM_CONFLICT_MAX_CLAUDES=2')
    r = run_suite(knobs,
                  'tests/test_advance.py::test_start_claude_also_when_ready_is_full',
                  'tests/test_cursor_workers.py::test_the_cascade_starts_a_fast_track_issue_in_the_cloud_when_tcode_is_full',
                  'tests/test_slots.py::test_claude_load_counts_live_claudes_and_spool_starts_only')
    assert r.returncode == 0 and '3 passed' in r.stdout, r.stdout[-2000:] + r.stderr[-2000:]
