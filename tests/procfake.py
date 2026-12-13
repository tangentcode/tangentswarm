"""A fake /proc tree for the process tests (tangentswarm #552): stat, cmdline and cgroup files."""
import signal

SLICE_DIR = '/user.slice/user-1.slice/user@1.service/swarm.slice/swarm-workers.slice'
SYSTEMD, TMUX = 50, 60


class FakeProc:
    """root: a tmp dir; root/proc is used as /proc. kill() is the signal function: TERM and KILL remove the
    process, except TERM for a pid in deaf and any signal for a pid in immortal."""

    def __init__(self, root):
        self.root, self.sent, self.deaf, self.immortal = root / 'proc', [], set(), set()
        self.root.mkdir()
        self.on_signal = None
        self.add(SYSTEMD, 1, 'systemd')
        self.add(TMUX, SYSTEMD, 'tmux: server', where='/user.slice/user-1.slice/user@1.service/app.slice/t.scope')

    def add(self, pid, ppid, comm='node', cmd=None, unit=None, start=100, state='S', where=None):
        d = self.root / str(pid)
        d.mkdir(exist_ok=True)
        (d / 'stat').write_text(f"{pid} ({comm}) {state} {ppid} " + ' '.join(['0'] * 17) + f" {start} 0\n")
        (d / 'cmdline').write_bytes((cmd or comm).replace(' ', '\0').encode())
        (d / 'cgroup').write_text(f"0::{where or (SLICE_DIR + '/' + unit if unit else '/user.slice/x.service')}\n")
        return pid

    def rm(self, pid):
        d = self.root / str(pid)
        for f in d.iterdir():
            f.unlink()
        d.rmdir()

    def pids(self):
        return sorted(int(d.name) for d in self.root.iterdir())

    def kill(self, pid, sig):
        self.sent.append((pid, sig))
        if self.on_signal:
            self.on_signal(pid, sig)
        if pid in self.immortal or (sig == signal.SIGTERM and pid in self.deaf):
            return
        if (self.root / str(pid)).exists():
            self.rm(pid)

    def worker(self, window='mn-1-x', pane=100, claude=None):
        """A worker window: the pane's shell in its own scope and, with claude, the agent in
        its scope. Returns (pane scope, agent scope)."""
        a, b = f'swarm-{window}-aaaaaaaaaaaa.scope', f'swarm-{window}-bbbbbbbbbb.scope'
        self.add(pane, TMUX, 'bash', 'bash -l', unit=a)
        if claude:
            self.add(claude, pane, 'claude', '/home/u/.npm-global/bin/claude', unit=b)
        return a, b
