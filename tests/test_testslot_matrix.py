"""The state matrix of the watchdog's test-slot sweep (tangentswarm #405, a watchdog.py
change, #243). The sweep reads no board column, label or project, so those cells are not
reached; its cells are the lease states: slot held or free, the lease under or past its max,
the owner pane alive, gone or unknown, a lease with no pane (owner pid alive or dead), and the
kill that frees the slot or not."""
import pytest

from tangentswarm import testslot

T0 = 2_000_000.0
MAX = 60


def lease(age, pane='%5', pid=4242):
    return dict(slot=0, unit='u0', pane=pane, pid=pid, scope=True, started=T0 - age, max=MAX,
                cmd='npm run shots', cwd='/w/x')


OVER, UNDER = MAX + 1, MAX - 1

# (cell, lease, held, panes, pid alive, kill frees the slot) -> (released, failed, lease file stays)
MATRIX = [
    ('held, past max, pane gone', lease(OVER), True, set(), False, True, (1, 0, False)),
    ('held, past max, pane alive', lease(OVER), True, {'%5'}, False, True, (0, 0, True)),
    ('held, past max, panes unknown', lease(OVER), True, None, False, True, (0, 0, True)),
    ('held, under max, pane gone', lease(UNDER), True, set(), False, True, (0, 0, True)),
    ('held, under max, pane alive', lease(UNDER), True, {'%5'}, False, True, (0, 0, True)),
    ('held, past max, no pane, pid dead', lease(OVER, pane=None), True, {'%5'}, False, True, (1, 0, False)),
    ('held, past max, no pane, pid alive', lease(OVER, pane=None), True, set(), True, True, (0, 0, True)),
    ('held, past max, pane gone, kill fails', lease(OVER), True, set(), False, False, (0, 1, True)),
    ('free slot, stale lease file', lease(OVER), False, set(), False, True, (0, 0, False)),
    ('free slot, young lease file', lease(UNDER), False, {'%5'}, False, True, (0, 0, False)),
]


@pytest.mark.parametrize('cell,row,held,panes,alive,frees,want', MATRIX, ids=[m[0] for m in MATRIX])
def test_sweep_matrix(tmp_path, monkeypatch, cell, row, held, panes, alive, frees, want):
    monkeypatch.setattr(testslot, 'live_panes', lambda run=None: panes)
    testslot.write_lease(tmp_path, row)
    slots = {0} if held else set()
    killed = []

    def kill(unit, scope):
        killed.append(unit)
        if frees:
            slots.discard(0)

    released, failed = testslot.sweep(T0, tmp_path, held=lambda c: set(slots), kill=kill,
                                      alive=lambda p: alive, wrapper=lambda p: False,
                                      sleep=lambda s: None, settle=0.4)
    stays = testslot.lease_path(tmp_path, 0).exists()
    assert (len(released), len(failed), stays) == want, cell
    assert bool(killed) == bool(released or failed), cell


@pytest.mark.parametrize('cell,row,held,panes,alive,frees,want', MATRIX, ids=[m[0] for m in MATRIX])
def test_sweep_matrix_dry_run_changes_nothing(tmp_path, monkeypatch, cell, row, held, panes, alive, frees, want):
    monkeypatch.setattr(testslot, 'live_panes', lambda run=None: panes)
    testslot.write_lease(tmp_path, row)
    slots = {0} if held else set()
    stale, _ = testslot.sweep(T0, tmp_path, held=lambda c: set(slots), kill=lambda *a: pytest.fail('killed'),
                              alive=lambda p: alive, dry=True)
    assert len(stale) == want[0] + want[1], cell
    assert testslot.lease_path(tmp_path, 0).exists()
