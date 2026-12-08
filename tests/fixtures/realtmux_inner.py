"""tangentswarm #365: the inner test that tests/test_realtmux.py runs in a child pytest.

It starts a private tmux server through the tmux_server fixture, with a pane process that
ignores SIGHUP, writes '<socket> <pane pid>' to $REALTMUX_INFO, and then ends as
$REALTMUX_MODE says: 'fail' (an assert), 'term' (SIGTERM to its pytest) or 'kill' (SIGKILL).
"""
import os
import signal
import subprocess


def test_inner(tmux_server):
    subprocess.run(['tmux', '-f', '/dev/null', 'new-session', '-d', '-s', 'inner',
                    "sh -c 'trap \"\" HUP; exec sleep 300'"], check=True)
    pid = subprocess.run(['tmux', 'list-panes', '-a', '-F', '#{pane_pid}'], check=True,
                         capture_output=True, text=True).stdout.split()[0]
    with open(os.environ['REALTMUX_INFO'], 'w') as f:
        f.write(f'{tmux_server} {pid}\n')
    mode = os.environ['REALTMUX_MODE']
    if mode == 'term':
        os.kill(os.getpid(), signal.SIGTERM)
    elif mode == 'kill':
        os.kill(os.getpid(), signal.SIGKILL)
    assert False, 'the inner test fails on purpose'
