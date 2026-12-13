"""Sorting the agents windows keeps each attached client on its pane (tangentswarm #518).

FakeTmux models what tmux does: a client follows its window index, so move-window -r and
swap-window -d put it on another window. Only switch-client with a valid target puts it back."""
import unittest
from types import SimpleNamespace

from tangentswarm import swarm_parking as sp


def _r(rc=0, out='', err=''):
    return SimpleNamespace(returncode=rc, stdout=out, stderr=err)


class FakeTmux:
    def __init__(self, windows, clients=None):
        """windows: [(index, name, pane id)]; clients: {tty: pane id it views}."""
        self.win = {idx: (name, pane) for idx, name, pane in windows}
        self.client_idx = {tty: self._index_of(pane) for tty, pane in (clients or {}).items()}
        self.calls = []
        self.before_restore = None     # called once, just before the first switch-client
        self.fail_sort = False

    def _index_of(self, pane):
        return next((i for i, (_n, p) in self.win.items() if p == pane), None)

    def names(self):
        return [self.win[i][0] for i in sorted(self.win)]

    def viewing(self, tty):
        idx = self.client_idx.get(tty)
        return self.win[idx][1] if idx in self.win else None

    def run(self, *argv, cwd=None, check=True):
        self.calls.append(argv)
        assert argv[0] == 'tmux', argv
        cmd = argv[1]
        if cmd == 'list-clients':
            return _r(out=''.join(f'{tty}\t{self.viewing(tty)}\n' for tty in self.client_idx))
        if cmd == 'list-windows':
            return _r(out=''.join(f'{i} {self.win[i][0]}\n' for i in sorted(self.win)))
        if cmd == 'move-window':
            if self.fail_sort:
                raise RuntimeError('tmux: server exited')
            # -r renumbers; the session's current window keeps its place in the order, so a
            # client stays on its window through the renumber.
            order = sorted(self.win)
            self.client_idx = {t: order.index(i) for t, i in self.client_idx.items()}
            self.win = {n: self.win[i] for n, i in enumerate(order)}
            return _r()
        if cmd == 'swap-window':
            s = int(argv[argv.index('-s') + 1].rsplit(':', 1)[1])
            t = int(argv[argv.index('-t') + 1].rsplit(':', 1)[1])
            # -d: the client keeps its index, so it now shows the other window.
            self.win[s], self.win[t] = self.win[t], self.win[s]
            return _r()
        if cmd == 'switch-client':
            if self.before_restore:
                hook, self.before_restore = self.before_restore, None
                hook()
            tty, target = argv[argv.index('-c') + 1], argv[argv.index('-t') + 1]
            if tty not in self.client_idx:
                return _r(1, err=f"can't find client: {tty}")
            idx = self._index_of(target)
            if idx is None:
                return _r(1, err=f"can't find pane: {target}")
            self.client_idx[tty] = idx
            return _r()
        if cmd == 'select-window':
            # '<tty>:<pane>' is not a tmux target; tmux answers "can't find window".
            return _r(1, err=f"can't find window: {argv[argv.index('-t') + 1]}")
        raise AssertionError(f'unexpected command {argv}')


WINDOWS = [(1, 'mn-372-b', '%3'), (2, 'claude-swarm-shells', '%1'), (5, 'meth-12-c', '%2'), (7, 'mn-9-a', '%4')]
SORTED = ['claude-swarm-shells', 'meth-12-c', 'mn-9-a', 'mn-372-b']


class SortKeepsClient(unittest.TestCase):
    def sort(self, tmux):
        logs = []
        sp.sort_session_windows(tmux, log=logs.append)
        return logs

    def test_model_moves_the_client_when_nothing_restores_it(self):
        # The fake shows the bug: the raw sort leaves the client on another pane.
        tmux = FakeTmux(WINDOWS, {'/dev/pts/1': '%3'})
        sp._sort_session_windows(tmux, sp.SESSION)
        self.assertEqual(tmux.names(), SORTED)
        self.assertNotEqual(tmux.viewing('/dev/pts/1'), '%3')

    def test_each_attached_client_stays_on_its_pane(self):
        for pane in ('%1', '%2', '%3', '%4'):
            with self.subTest(pane=pane):
                tmux = FakeTmux(WINDOWS, {'/dev/pts/1': pane, '/dev/pts/7': pane})
                logs = self.sort(tmux)
                self.assertEqual(tmux.names(), SORTED)       # the sort still runs while attached
                self.assertEqual(tmux.viewing('/dev/pts/1'), pane)
                self.assertEqual(tmux.viewing('/dev/pts/7'), pane)
                self.assertEqual(logs, [])

    def test_restore_is_switch_client_with_the_pane_id_as_target(self):
        tmux = FakeTmux(WINDOWS, {'/dev/pts/1': '%3'})
        self.sort(tmux)
        self.assertIn(('tmux', 'switch-client', '-c', '/dev/pts/1', '-t', '%3'), tmux.calls)
        self.assertFalse([c for c in tmux.calls if c[1] == 'select-window'])

    def test_no_client_no_restore(self):
        tmux = FakeTmux(WINDOWS)
        self.assertEqual(self.sort(tmux), [])
        self.assertEqual(tmux.names(), SORTED)
        self.assertFalse([c for c in tmux.calls if c[1] == 'switch-client'])

    def test_already_sorted_keeps_client(self):
        tmux = FakeTmux([(0, 'claude-swarm-shells', '%1'), (1, 'meth-12-c', '%2')], {'/dev/pts/1': '%2'})
        self.assertEqual(self.sort(tmux), [])
        self.assertEqual(tmux.viewing('/dev/pts/1'), '%2')

    def test_failed_restore_is_logged_and_the_other_clients_are_restored(self):
        # The state changes between the read and the restore: one client detaches.
        tmux = FakeTmux(WINDOWS, {'/dev/pts/1': '%3', '/dev/pts/7': '%3'})
        tmux.before_restore = lambda: tmux.client_idx.pop('/dev/pts/1')
        logs = self.sort(tmux)
        self.assertEqual(len(logs), 1)
        self.assertIn('/dev/pts/1', logs[0])
        self.assertIn('%3', logs[0])
        self.assertIn("can't find client", logs[0])
        self.assertEqual(tmux.viewing('/dev/pts/7'), '%3')

    def test_pane_closed_before_restore_is_logged(self):
        tmux = FakeTmux(WINDOWS, {'/dev/pts/1': '%3'})
        tmux.before_restore = lambda: tmux.win.pop(tmux._index_of('%3'))
        logs = self.sort(tmux)
        self.assertEqual(len(logs), 1)
        self.assertIn("can't find pane: %3", logs[0])

    def test_restore_counts_only_the_clients_it_put_back(self):
        tmux = FakeTmux(WINDOWS, {'/dev/pts/1': '%3'})
        logs = []
        n = sp.restore_client_panes(tmux, [('/dev/pts/1', '%4'), ('/dev/pts/9', '%4')], log=logs.append)
        self.assertEqual(n, 1)
        self.assertEqual(tmux.viewing('/dev/pts/1'), '%4')
        self.assertEqual(len(logs), 1)
        self.assertIn('/dev/pts/9', logs[0])

    def test_run_that_raises_is_logged_and_does_not_stop_the_restore(self):
        tmux = FakeTmux(WINDOWS, {'/dev/pts/1': '%3', '/dev/pts/7': '%3'})
        real = tmux.run

        def run(*argv, **kw):
            if argv[1] == 'switch-client' and '/dev/pts/1' in argv:
                raise OSError('tmux not found')
            return real(*argv, **kw)

        tmux.run = run
        logs = []
        n = sp.restore_client_panes(tmux, [('/dev/pts/1', '%4'), ('/dev/pts/7', '%4')], log=logs.append)
        self.assertEqual(n, 1)
        self.assertEqual(tmux.viewing('/dev/pts/7'), '%4')
        self.assertIn('tmux not found', logs[0])

    def test_client_is_restored_when_the_sort_fails(self):
        tmux = FakeTmux(WINDOWS, {'/dev/pts/1': '%3'})
        tmux.fail_sort = True
        with self.assertRaises(RuntimeError):
            self.sort(tmux)
        self.assertIn(('tmux', 'switch-client', '-c', '/dev/pts/1', '-t', '%3'), tmux.calls)

    def test_default_log_goes_to_stderr(self):
        import contextlib
        import io
        tmux = FakeTmux(WINDOWS, {'/dev/pts/1': '%3'})
        err, out = io.StringIO(), io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(out):
            sp.restore_client_panes(tmux, [('/dev/pts/9', '%3')])
        self.assertIn('/dev/pts/9', err.getvalue())
        self.assertEqual(out.getvalue(), '')


if __name__ == '__main__':
    unittest.main()
