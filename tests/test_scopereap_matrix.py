"""The state matrix of the watchdog's reap pass (tangentswarm #552, a watchdog.py change,
#243). The pass reads no board column, label or project, so those cells are not reached. Its
cells are the scope states (the launcher alive or gone, an agent in the scope or not, the
processes that die on TERM, only on KILL, or not at all), each with the SWARM_REAP flag on and
off and with a dry pass."""
import signal

import pytest

from procfake import SYSTEMD, FakeProc
from tangentswarm import scopereap as R

UNIT = 'swarm-mn-1-x-bbbbbbbbbb.scope'
LIVE, DEAD = 200, SYSTEMD   # the parent of the driver: a live Claude, or systemd

# (cell, parent, agent in scope, dies on, flag, dry) -> (reaped, failed, signals sent)
T, K = signal.SIGTERM, signal.SIGKILL
MATRIX = [
    ('worker alive, flag on', LIVE, True, 'term', '1', False, (0, 0, [])),
    ('worker alive, flag off', LIVE, True, 'term', '0', False, (0, 0, [])),
    ('worker alive, dry', LIVE, True, 'term', '1', True, (0, 0, [])),
    ('worker gone, flag on', DEAD, False, 'term', '1', False, (1, 0, [T])),
    ('worker gone, flag off', DEAD, False, 'term', '0', False, (0, 0, [])),
    ('worker gone, dry', DEAD, False, 'term', '1', True, (1, 0, [])),
    ('worker gone, dry, flag off', DEAD, False, 'term', '0', True, (0, 0, [])),
    ('worker gone, TERM ignored', DEAD, False, 'kill', '1', False, (1, 0, [T, K])),
    ('worker gone, cannot be killed', DEAD, False, 'never', '1', False, (0, 1, [T, K])),
    ('launcher gone, agent in the scope', DEAD, True, 'term', '1', False, (0, 0, [])),
    ('flag unset is on', DEAD, False, 'term', None, False, (1, 0, [T])),
]


@pytest.mark.parametrize('cell,parent,agent,dies,flag,dry,want', MATRIX, ids=[m[0] for m in MATRIX])
def test_reap_matrix(tmp_path, cell, parent, agent, dies, flag, dry, want):
    fp = FakeProc(tmp_path)
    fp.worker(pane=100)
    if agent:
        fp.add(200, 100 if parent == LIVE else SYSTEMD, 'claude', 'claude', unit=UNIT)
    fp.add(300, parent, 'node', 'node driver.mjs', unit=UNIT)
    if dies == 'kill':
        fp.deaf.add(300)
    if dies == 'never':
        fp.immortal.add(300)
    env = {} if flag is None else {'SWARM_REAP': flag}
    reaped, failed = R.sweep(fp.root, dry=dry, signal_fn=fp.kill, sleep=lambda s: None, grace=0.4, env=env)
    assert (len(reaped), len(failed)) == want[:2]
    assert sorted({s for _, s in fp.sent}) == sorted(want[2])
    gone = bool(want[2]) and not failed
    assert (300 not in fp.pids()) == gone
    assert 100 in fp.pids()   # the pane's shell is never touched
