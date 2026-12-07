"""tangentswarm #360: the suite must not depend on the caller's environment. The live units set
SWARM_CURSOR_MODEL=grok-4.7 (and SWARM_P6_LIVE_TARGET=10), and the deploy's test run inherited
them, so a cursor_workers test recorded an extra model and main 45c0225 did not deploy."""
import os
import subprocess
import sys
from pathlib import Path

from tangentswarm import cursor_workers as CW
from tangentswarm import deploy as D
from test_deploy import NEW, Fake, deploy

ROOT = Path(__file__).resolve().parent.parent
# the settings the swarm-webhook and swarm-promoted units set on the host (#360)
SERVICE_ENV = {'SWARM_CURSOR_MODEL': 'grok-4.7', 'SWARM_P6_LIVE_TARGET': '10',
               'TANGENTSWARM_STATE_DIR': '/nonexistent/live-state'}


def test_the_model_is_pinned_and_no_swarm_setting_reaches_a_test():
    assert CW.MODEL is None
    assert not [k for k in os.environ if k.startswith('SWARM_') and
                k not in ('SWARM_DEPLOY_STATE', 'SWARM_FLOW_LIVE')]  # those two the fixture sets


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
                      'XSWARM_KEEP': '1'})
    assert env == {'PATH': '/bin', 'HOME': '/h', 'XSWARM_KEEP': '1'}


def test_the_deploy_test_run_starts_from_a_scrubbed_environment(tmp_path, monkeypatch):
    for k, v in SERVICE_ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv('PATH', '/usr/bin:/bin')
    f = Fake()
    row, _ = deploy(f, tmp_path=tmp_path)
    assert row['result'] == 'deployed'
    (i,) = [i for i, c in enumerate(f.calls) if c[1:3] == ['-m', 'pytest']]
    env = f.envs[i]
    assert not [k for k in env if k.startswith(('SWARM_', 'TANGENTSWARM_'))]
    (add,) = [c for c in f.git('worktree') if c[1] == 'add' and c[-1] == NEW]
    assert env['PYTHONPATH'] == add[-2] and env['PATH'] == '/usr/bin:/bin'
