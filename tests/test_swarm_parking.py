"""Focused tests for swarm-park / swarm-resume (tangentswarm.swarm_parking) with a fake host.

They lived in ~/bin next to swarm_parking.py until tangentswarm #214. No git, systemd, gh
or Claude is touched; one test reads a missing pane from a running tmux server, if any.
"""
import json
import multiprocessing
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from tangentswarm import swarm_parking as sp

MB = sp.MB
SCOPE = '/user.slice/user-1002.slice/user@1002.service/swarm.slice/swarm-workers.slice/swarm-{}-abc.scope'
IDLE = 'some output\n────────────\n❯ \n────────────\n  ? for shortcuts'


class FakeHost:
    def __init__(self, workers, memory=(3000 * MB, 2900 * MB)):
        self.w = {w.window: w for w in workers}
        self.mem = list(memory) if isinstance(memory, list) else [memory]
        self.told, self.launched, self.parks, self.sleeps = [], [], [], 0
        self.shells, self.extra = [], []
        self.slots, self.t, self.inspected = [], 1000.0, []
        self.exit_closes = True
        self.pane_stays = False
        self.mem_after_park = {}
        self.ready_agent = 'claude'
        self.ready_cgroup = None
        self.prs = {}               # {(owner/repo, n): head branch}, what gh answers
        self.gh_calls = []

    def panes(self):
        return [dict(session=w.session, window_index=w.index, window=w.window, pane=w.pane, pid=w.pid,
                     dead=False, activity=w.activity, path=w.path, panes=w.npanes)
                for w in list(self.w.values()) + self.extra if not w.gone]

    def _by_pane(self, pane):
        return next((w for w in self.w.values() if w.pane == pane and not w.gone), None)

    def agent(self, pane):
        w = self._by_pane(pane)
        return (w.agent, w.pid if w.agent else None) if w else (None, None)

    def screen(self, pane):
        w = self._by_pane(pane)
        s = w.screens.pop(0) if len(w.screens) > 1 else w.screens[0]
        return s, ('❯ \n' in s and 'typed' not in s)

    def git(self, wt, *args):
        w = next((w for w in self.w.values() if w.path == str(wt)), None)
        ok = lambda out='': SimpleNamespace(returncode=0, stdout=out, stderr='')  # noqa: E731
        bad = SimpleNamespace(returncode=1, stdout='', stderr='no')
        if w is None:
            return bad
        if args[:2] == ('remote', 'get-url'):
            return ok(f'https://github.com/{w.origin}.git\n') if w.origin else bad
        if args[:2] == ('rev-parse', '--path-format=absolute'):
            return ok(f"{w.common}\n{w.path}\n") if w.common else bad
        if args[:2] == ('status', '--porcelain'):
            return ok(w.status)
        if args[0] == 'symbolic-ref':
            return ok(w.branch + '\n')
        if args[:2] == ('rev-parse', '--abbrev-ref'):
            return ok(f'origin/{w.branch}\n') if w.upstream else bad
        if args[:2] == ('rev-list', '--count'):
            return ok(f'{w.ahead}\n')
        if args == ('rev-parse', 'HEAD'):
            return ok('a' * 40 + '\n')
        return bad

    def memory(self):
        high, cur = self.mem[0]
        return high, cur

    def cgroup(self, pid):
        if self.ready_cgroup is not None and pid == 999:
            return self.ready_cgroup
        w = next((w for w in self.w.values() if w.pid == pid), None)
        return w.cgroup if w else None

    def processes(self):
        procs = [(w.pid, w.cgroup, w.path, [1]) for w in self.w.values() if not w.gone]
        return procs + [(pid, cg, cwd, anc) for pid, cg, cwd, anc, _ in self.slots]

    def uses_slot(self, pid):
        self.inspected.append(pid)
        use = next((u for p_, *_, u in self.slots if p_ == pid), False)
        if use == 'protected':
            raise sp.Refused(f"cannot inspect process {pid} for test-slot use: Permission denied")
        return use

    def pid_alive(self, pid):
        w = next((w for w in self.w.values() if w.pid == pid), None)
        return bool(w and not w.gone)

    def pane_alive(self, pane):
        if self.pane_stays:
            return any(w.pane == pane for w in self.w.values())
        return self._by_pane(pane) is not None

    def tell(self, pane, text):
        self.told.append((pane, text))
        w = self._by_pane(pane)
        if w and w.tell_error:
            raise RuntimeError(w.tell_error)
        if text == '/exit' and self.exit_closes:
            w.gone = True
            if len(self.mem) > 1:
                self.mem.pop(0)

    def new_shell(self, window, cwd):
        self.shells.append((window, str(cwd)))
        self.w[window] = Worker(window, pane='%99', pid=998, path=str(cwd), agent=None)
        return '%99'

    def shell_state(self, pane):
        w = self._by_pane(pane)
        if w is None:
            return None
        cwd = getattr(w, 'cwd', w.path)         # the shell's own cd, apart from the worktree
        return (w.agent, cwd, '') if w.agent else (w.fg, cwd, w.prompt)

    def shell_problem(self, pane, wt, first=False):
        """Mirrors tangentswarm.registry.shell_problem's outcomes (tested there for real)."""
        w = self._by_pane(pane)
        if w is None:
            return f"{pane}: no such pane"
        cwd = getattr(w, 'cwd', w.path)
        if (w.agent or w.fg) not in sp.SHELL_NAMES:
            return f"busy: foreground is {w.agent or w.fg}, not an idle bash"
        if os.path.realpath(cwd) != os.path.realpath(str(wt)):
            return f"shell is in {cwd}, not {wt}"
        if w.prompt != '$':
            return f"input buffer not positively empty (cursor line {w.prompt!r})"
        return None

    def type_line(self, pane, line):
        w = self._by_pane(pane)
        self.launched.append((w.window, w.path, line))
        unit = line.split('--unit=')[1].split()[0]
        if self.ready_agent:
            w.agent, w.pid = self.ready_agent, 999
            w.cgroup = f'/user.slice/swarm.slice/swarm-workers.slice/{unit}.scope'

    def run(self, *argv, cwd=None, check=True):
        """gh only, answered from self.prs. Anything else is a test bug."""
        ok = lambda out='': SimpleNamespace(returncode=0, stdout=out, stderr='')  # noqa: E731
        self.gh_calls.append(argv)
        if argv[:2] == ('gh', 'api'):  # tangentswarm #453: the PR branch is read through REST
            _, owner, repo, _, n = argv[2].split('/')
            b = self.prs.get((f'{owner}/{repo}', n))
            return ok(b + '\n') if b else SimpleNamespace(returncode=1, stdout='', stderr='gh: Not Found (HTTP 404)')
        if argv[:3] == ('gh', 'pr', 'list'):
            repo, head = argv[argv.index('--repo') + 1], argv[argv.index('--head') + 1]
            rows = [{'number': int(n), 'state': 'OPEN'} for (r, n), b in self.prs.items() if r == repo and b == head]
            return ok(json.dumps(rows))
        raise AssertionError(f'unexpected command {argv}')

    def run_park(self, need):
        self.parks.append(need)
        if len(self.mem) > 1:
            self.mem.pop(0)
        return 0

    def sleep(self, s):
        self.sleeps += 1
        self.t += s

    def now(self):
        return self.t


class ResolveHost(FakeHost):
    """FakeHost plus what tangentswarm.resume_resolve needs: managed repos as real directories
    under top, `git worktree list --porcelain` and `remote get-url` per repo, and gh through
    run(). wts: {repo: [(slug, branch)]}; prs: {(owner/repo, n): head branch}."""
    ORIGINS = {'platform': 'tangentcode/platform', 'tangentswarm': 'tangentcode/tangentswarm'}

    def __init__(self, top, wts, prs=None):
        super().__init__([], memory=(3000 * MB, 2000 * MB))
        self.top, self.repo_wts, self.prs = Path(top), wts, dict(prs or {})
        for repo in wts:
            (self.top / repo / '.git').mkdir(parents=True, exist_ok=True)

    def git(self, wt, *args):
        p = Path(wt)
        if p.parent != self.top or p.name not in self.repo_wts:
            return super().git(wt, *args)
        ok = lambda out='': SimpleNamespace(returncode=0, stdout=out, stderr='')  # noqa: E731
        if args[:2] == ('remote', 'get-url'):
            return ok(f'https://github.com/{self.ORIGINS[p.name]}.git\n')
        if args == ('worktree', 'list', '--porcelain'):
            blocks = [f'worktree {p}\nHEAD 0\nbranch refs/heads/main']
            blocks += [f'worktree {self.top / f"{p.name}.{slug}"}\nHEAD 0\nbranch refs/heads/{b}'
                       for slug, b in self.repo_wts[p.name]]
            return ok('\n\n'.join(blocks) + '\n')
        return SimpleNamespace(returncode=1, stdout='', stderr='no')


class Worker(SimpleNamespace):
    _n = 0

    def __init__(self, window, **kw):
        Worker._n += 1
        n = Worker._n
        d = dict(window=window, session='agents', pane=f'%{n}', pid=1000 + n, agent='claude',
                 activity=100 + n, path=f'/home/memnar/ver/platform.{window}', npanes=1,
                 common=str(sp.PLATFORM / '.git'), status='', branch=window, upstream=True, ahead=0,
                 screens=[IDLE], cgroup=SCOPE.format(window), gone=False, tell_error=None,
                 fg='bash', prompt='$', index=str(n), origin='tangentcode/platform')
        d.update(kw)
        super().__init__(**d)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='swarm-park-test-', dir=os.environ.get('SWARM_PARK_TEST_TMP'))
        self.saved = (sp.VAR, sp.REGISTRY, sp.LOCKS, sp.IDLE_SETTLE)
        sp.VAR = Path(self.tmp)
        sp.REGISTRY = sp.VAR / 'swarm-parked.tsv'
        sp.LOCKS = sp.VAR / 'swarm-locks'
        self.log = []

    def tearDown(self):
        sp.VAR, sp.REGISTRY, sp.LOCKS, sp.IDLE_SETTLE = self.saved
        shutil.rmtree(self.tmp, ignore_errors=True)

    def park(self, host, *argv):
        return sp.park_main(list(argv), host=host, log=self.log.append)

    def resume(self, host, *argv):
        return sp.resume_main(list(argv), host=host, log=self.log.append)

    def text(self):
        return '\n'.join(self.log)


class ParkRefusals(Base):
    def refused(self, worker, why, host=None):
        host = host or FakeHost([worker])
        self.assertEqual(self.park(host, worker.window), 1, self.text())
        self.assertIn(why, self.text())
        self.assertEqual(host.told, [])
        self.assertEqual(sp.read_registry(), [])

    def test_nonempty_prompt(self):
        self.refused(Worker('a', screens=['────\n❯ typed half a sentence\n────']), 'prompt is not empty')

    def test_busy_worker(self):
        self.refused(Worker('a', screens=[IDLE + '\n✻ Thinking… (esc to interrupt)']), 'busy')

    def test_screen_moving_while_checked(self):
        self.refused(Worker('a', screens=[IDLE, IDLE + '\nnew output']), 'not idle')

    def test_dirty_tree(self):
        self.refused(Worker('a', status='?? notes.txt\n'), 'uncommitted or untracked')

    def test_commits_ahead(self):
        self.refused(Worker('a', ahead=2), '2 commit(s) ahead')

    def test_missing_upstream(self):
        self.refused(Worker('a', upstream=False), 'no upstream')

    def test_local_merge_of_main_counts_only_branch_commits(self):
        """tangentswarm #451: the count comes from real git. A local merge of 7 main commits
        is 1 unpushed commit (the merge), not 8."""
        repo = Path(tempfile.mkdtemp(prefix='park451-'))
        self.addCleanup(shutil.rmtree, repo, True)
        g = lambda *a: subprocess.run(['git', '-C', str(repo), '-c', 'user.name=t', '-c', 'user.email=t@t', *a],  # noqa: E731
                                      check=True, capture_output=True, text=True)
        g('init', '-q', '-b', 'main')
        g('commit', '-q', '--allow-empty', '-m', 'base')
        g('checkout', '-q', '-b', 'feat')
        g('commit', '-q', '--allow-empty', '-m', 'own')
        g('update-ref', 'refs/remotes/origin/feat', 'HEAD')
        g('config', 'branch.feat.remote', 'origin')
        g('config', 'branch.feat.merge', 'refs/heads/feat')
        g('remote', 'add', 'origin', str(repo))
        g('checkout', '-q', 'main')
        for i in range(7):
            g('commit', '-q', '--allow-empty', '-m', f'main {i}')
        g('update-ref', 'refs/remotes/origin/main', 'HEAD')
        g('checkout', '-q', 'feat')
        g('merge', '-q', '--no-edit', '--no-ff', 'origin/main')
        host = FakeHost([Worker('a')])
        fake_git = host.git

        def git(wt, *args):
            if args[:2] == ('rev-list', '--count'):
                return subprocess.run(['git', '-C', str(repo), *args], capture_output=True, text=True)
            return fake_git(wt, *args)
        host.git = git
        self.refused(Worker('a'), '1 commit(s) ahead', host=host)

    def test_detached_head(self):
        self.refused(Worker('a', branch=''), 'detached HEAD')

    def test_test_slot_in_the_workers_cgroup(self):
        w = Worker('a')
        host = FakeHost([w])
        host.slots = [(5555, w.cgroup, '/elsewhere', [1], True)]
        self.refused(w, 'test-slot process 5555', host)

    def test_test_slot_running_in_the_worktree(self):
        w = Worker('a')
        host = FakeHost([w])
        host.slots = [(5556, '/app.slice/x.scope', w.path + '/tools/mna', [1], True)]
        self.refused(w, 'test-slot process 5556', host)

    def test_test_slot_descended_from_the_pane(self):
        w = Worker('a')
        host = FakeHost([w])
        host.slots = [(5557, '/app.slice/x.scope', '/elsewhere', [4000, w.pid, 1], True)]
        self.refused(w, 'test-slot process 5557', host)

    def test_an_uninspectable_process_of_the_worker_refuses(self):
        w = Worker('a')
        host = FakeHost([w])
        host.slots = [(5558, w.cgroup, None, [1], 'protected')]
        self.refused(w, 'cannot inspect process 5558', host)

    def test_another_workers_test_slot_does_not_block(self):
        w = Worker('a')
        host = FakeHost([w])
        host.slots = [(5559, SCOPE.format('other'), '/home/memnar/ver/platform.other', [1], True)]
        self.assertEqual(self.park(host, '--dry-run', 'a'), 0, self.text())

    def test_reserved_and_non_platform_and_non_claude(self):
        self.refused(Worker('ptw-tutorial-story'), 'reserved')
        self.refused(Worker('b', common='/home/memnar/srv/other/.git'), 'not a platform worktree')
        self.refused(Worker('c', agent=None), 'not running Claude')
        self.refused(Worker('d', npanes=2), '2 panes')

    def test_window_being_resumed_is_skipped(self):
        w = Worker('a')
        with sp.flocked(sp.resume_lock('a')):
            self.refused(w, 'resume of this window is in progress')

    def test_all_idle_is_manual_only(self):
        os.environ.pop('SWARM_PARK_MANUAL', None)
        stdin, sys.stdin = sys.stdin, open(os.devnull)
        try:
            self.assertEqual(self.park(FakeHost([Worker('a')]), '--all-idle'), 2)
        finally:
            sys.stdin.close()
            sys.stdin = stdin
        self.assertIn('manual only', self.text())


class Parking(Base):
    def test_unrelated_protected_process_is_never_inspected(self):
        w = Worker('a')
        host = FakeHost([w], memory=(3000 * MB, 2900 * MB))
        host.slots = [(1120, '/user.slice/user-1002.slice/user@1002.service/init.scope', None, [1], 'protected')]
        self.assertEqual(self.park(host, '--if-pressure', '--dry-run'), 0, self.text())
        self.assertIn('would park a', self.text())
        self.assertNotIn(1120, host.inspected)

    def test_park_exits_only_claude_and_never_kills_a_window(self):
        src = Path(sp.__file__).read_text()
        self.assertNotIn('kill-window', src)
        self.assertNotIn('kill-pane', src)
        self.assertNotIn('respawn', src)

    def test_park_records_then_exits_and_confirms(self):
        w = Worker('a')
        host = FakeHost([w])
        host.prs = {('tangentcode/platform', '326'): 'a'}
        self.assertEqual(self.park(host, 'a'), 0, self.text())
        self.assertEqual(host.told, [(w.pane, '/exit')])
        row, = sp.read_registry()
        self.assertEqual((row['window'], row['pane'], row['branch'], row['pr'], row['head']),
                         ('a', w.pane, 'a', '326', 'a' * 40))
        self.assertRegex(row['parked_at'], r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d-0[45]:00$')

    def test_failed_exit_is_not_parked(self):
        host = FakeHost([Worker('a')])
        host.exit_closes = False
        self.assertEqual(self.park(host, 'a'), 1)
        self.assertIn('not parked', self.text())
        self.assertEqual(sp.read_registry(), [])

    def test_refused_tell_is_not_parked_and_keeps_the_old_entry(self):
        sp.upsert(dict(window='a', pane='%0', branch='a', head='b' * 40))
        host = FakeHost([Worker('a', tell_error='never reached an empty prompt')])
        self.assertEqual(self.park(host, 'a'), 1)
        self.assertEqual([r['head'] for r in sp.read_registry()], ['b' * 40])

    def test_dry_run_sends_and_writes_nothing(self):
        host = FakeHost([Worker('a')])
        self.assertEqual(self.park(host, '--dry-run', 'a'), 0)
        self.assertEqual(host.told, [])
        self.assertFalse(sp.REGISTRY.exists())
        self.assertIn('would park a', self.text())


class HostLiveness(unittest.TestCase):
    def host(self, stdout, rc=0):
        h = object.__new__(sp.Host)
        h.calls = []
        h.run = lambda *argv, **kw: (h.calls.append(argv),
                                     SimpleNamespace(returncode=rc, stdout=stdout, stderr='boom'))[1]
        return h

    def test_a_closed_pane_is_not_alive_even_when_tmux_answers_blank(self):
        h = self.host('%2\t0\n%7\t0\n%9\t1\n')
        self.assertFalse(h.pane_alive('%3'))
        self.assertTrue(h.pane_alive('%2'))
        self.assertFalse(h.pane_alive('%9'))
        self.assertFalse(h.pane_alive('%7x'))
        self.assertTrue(all(c[:3] == ('tmux', 'list-panes', '-a') for c in h.calls))

    def test_an_empty_listing_means_no_pane(self):
        self.assertFalse(self.host('').pane_alive('%3'))

    def test_a_failed_listing_is_uncertain_not_dead(self):
        with self.assertRaises(sp.Refused):
            self.host('', rc=1).pane_alive('%3')

    def test_real_tmux_missing_pane(self):
        if not shutil.which('tmux') or subprocess.run(['tmux', 'list-panes', '-a'], capture_output=True).returncode:
            self.skipTest('no tmux server')
        h = object.__new__(sp.Host)
        h.env = dict(os.environ)
        r = subprocess.run(['tmux', 'display-message', '-p', '-t', '%999999', '#{pane_id}:#{pane_dead}'],
                           capture_output=True, text=True)
        self.assertFalse(h.pane_alive('%999999'), f"display-message said rc={r.returncode} {r.stdout!r}")

    def test_a_zombie_is_not_running(self):
        h = object.__new__(sp.Host)
        self.assertTrue(h.pid_alive(os.getpid()))
        pid = os.fork()
        if pid == 0:
            os._exit(0)
        try:
            for _ in range(200):
                if Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[0] == 'Z':
                    break
                time.sleep(0.01)
            self.assertFalse(h.pid_alive(pid))
        finally:
            os.waitpid(pid, 0)
        self.assertFalse(h.pid_alive(pid))


class HostShellChecks(unittest.TestCase):
    """The real Host uses tangentswarm.registry's checks: pending input ending in '#' or '$'
    is refused, and Enter is never pressed unless the typed line reads back exactly."""
    def host(self, **kw):
        # The Host imports this checkout's tangentswarm, so the fake is this checkout's too.
        from fake_shell import FakeShell
        h = sp.Host()
        h.tmux_run = FakeShell(cwd='/w', **kw)
        return h

    def test_pending_input_is_refused(self):
        for pending in ('rm -rf /tmp/example #', 'ls $'):
            h = self.host(pending=pending)
            self.assertIn('not positively empty', h.shell_problem('%99', '/w'))

    def test_enter_only_after_exact_read_back(self):
        h = self.host()
        self.assertIsNone(h.shell_problem('%99', '/w', first=True))
        h.tmux.ENTER_DELAY, saved = 0, h.tmux.ENTER_DELAY
        try:
            h.type_line('%99', 'echo ok')
            self.assertEqual(h.tmux_run.entered, ['echo ok'])
            h.tmux_run.echo = False
            h.registry.ECHO_WAIT, saved_wait = 0.05, h.registry.ECHO_WAIT
            try:
                with self.assertRaises(sp.Refused):
                    h.type_line('%99', 'echo again')
            finally:
                h.registry.ECHO_WAIT = saved_wait
            self.assertEqual(h.tmux_run.entered, ['echo ok'])
        finally:
            h.tmux.ENTER_DELAY = saved


class Pressure(Base):
    def test_claude_exited_but_pane_still_listed_is_parked_and_room_rechecked(self):
        a, b = Worker('a', activity=1), Worker('b', activity=2)
        host = FakeHost([a, b], memory=[(3000 * MB, 2900 * MB), (3000 * MB, 2200 * MB)])
        host.pane_stays = True
        self.assertEqual(self.park(host, '--if-pressure'), 0, self.text())
        self.assertEqual([t[0] for t in host.told], [a.pane])
        self.assertEqual([r['window'] for r in sp.read_registry()], ['a'])
        self.assertIn('its shell stays open', self.text())

    def test_enough_headroom_parks_nothing(self):
        host = FakeHost([Worker('a')], memory=(3000 * MB, 2000 * MB))
        self.assertEqual(self.park(host, '--if-pressure'), 0)
        self.assertIn('headroom fine', self.text())
        self.assertEqual(host.told, [])

    def test_need_raises_the_floor(self):
        host = FakeHost([Worker('a')], memory=(3000 * MB, 2200 * MB))
        self.park(host, '--if-pressure', '--dry-run', '--need', '900')
        self.assertIn('would park a', self.text())

    def test_longest_idle_first_and_stops_once_there_is_room(self):
        old, mid, new = Worker('old', activity=10), Worker('mid', activity=20), Worker('new', activity=30)
        host = FakeHost([new, old, mid], memory=[(3000 * MB, 2900 * MB), (3000 * MB, 2500 * MB),
                                                 (3000 * MB, 2200 * MB)])
        self.assertEqual(self.park(host, '--if-pressure'), 0, self.text())
        self.assertEqual([t[0] for t in host.told], [old.pane, mid.pane])
        self.assertEqual([r['window'] for r in sp.read_registry()], ['old', 'mid'])

    def test_skips_unsafe_and_reserved_and_out_of_slice_workers_and_reports_shortfall(self):
        ws = [Worker('busy', activity=1, screens=[IDLE + ' esc to interrupt']),
              Worker('dirty', activity=2, status=' M x\n'),
              Worker('ptw-tutorial-story', activity=3),
              Worker('unscoped', activity=4, cgroup='/user.slice/app.slice/tmux-spawn-x.scope'),
              Worker('shell', activity=5, agent=None)]
        host = FakeHost(ws, memory=(3000 * MB, 2900 * MB))
        self.assertEqual(self.park(host, '--if-pressure'), 3)
        self.assertEqual(host.told, [])
        t = self.text()
        for why in ('busy', 'uncommitted', 'reserved', 'frees no slice headroom', 'not running Claude',
                    'insufficient eligible capacity'):
            self.assertIn(why, t)


class Registry(Base):
    def test_dedupe_by_window(self):
        sp.upsert(dict(window='a', head='1'))
        sp.upsert(dict(window='b', head='2'))
        sp.upsert(dict(window='a', head='3'))
        self.assertEqual([(r['window'], r['head']) for r in sp.read_registry()], [('b', '2'), ('a', '3')])

    def test_concurrent_writers_never_lose_or_tear_rows(self):
        ctx = multiprocessing.get_context('fork')
        procs = [ctx.Process(target=_upsert_many, args=(str(sp.VAR), i)) for i in range(4)]
        for p in procs:
            p.start()
        for p in procs:
            p.join(30)
        rows = sp.read_registry()
        self.assertEqual(sorted(r['window'] for r in rows), sorted(f'w{i}-{j}' for i in range(4) for j in range(10)))
        self.assertTrue(all(len(r['head']) == 40 for r in rows))
        self.assertEqual([p for p in os.listdir(sp.VAR) if p.startswith('.swarm-parked')], [])


def _upsert_many(var, i):
    sp.VAR = Path(var)
    sp.REGISTRY = sp.VAR / 'swarm-parked.tsv'
    sp.LOCKS = sp.VAR / 'swarm-locks'
    for j in range(10):
        sp.upsert(dict(window=f'w{i}-{j}', head='c' * 40))
        sp.upsert(dict(window=f'w{i}-{j}', head='d' * 40))


class Resume(Base):
    def setUp(self):
        super().setUp()
        self.wt = Path(self.tmp) / 'platform.a'
        self.wt.mkdir()
        self.saved_session()

    def saved_session(self):
        """A Claude transcript for the worktree: "claude --continue" has a session (#498)."""
        from tangentswarm import slots
        d = slots.PROJECTS / re.sub(r'[^A-Za-z0-9]', '-', str(self.wt))
        d.mkdir(parents=True, exist_ok=True)
        (d / 'sid-a.jsonl').write_text('{}')
        return d

    def test_resume_with_no_saved_session_starts_a_fresh_claude(self):
        """tangentswarm #498: no transcript for the worktree (a PR older than the swarm):
        swarm-resume starts Claude without --continue, which would exit at once."""
        (self.saved_session() / 'sid-a.jsonl').unlink()
        host = self.parked()
        self.assertEqual(self.resume(host, '#326'), 0, self.text())
        (window, cwd, line), = host.launched
        self.assertRegex(line, r'--unit=swarm-a-[0-9a-f]{10} -- \S+/claude$')
        self.assertIn('no saved session: a fresh Claude', self.text())

    def parked(self, **kw):
        e = dict(window='a', pane='%3', session='agents', worktree=str(self.wt), branch='a', pr='326',
                 head='a' * 40, parked_at='2026-11-07T16:00:00-05:00')
        e.update(kw)
        sp.upsert(e)
        w = Worker('a', path=str(self.wt), gone=True)
        return FakeHost([w], memory=(3000 * MB, 2000 * MB))

    def test_scoped_command_is_fresh_unless_resuming(self):
        argv, unit = sp.scoped_command('a', 'u1')
        self.assertEqual(argv, ['XDG_RUNTIME_DIR=/run/user/1002', 'systemd-run', '--user',
                                '--slice=swarm-workers.slice', '--scope', '--unit=swarm-a-u1', '--',
                                str(sp.CLAUDE), '--continue'])
        self.assertEqual(unit, 'swarm-a-u1')
        fresh, _ = sp.scoped_command('a', 'u1', resume=False)
        self.assertEqual(fresh, argv[:-1])
        self.assertEqual(sp.launch_line(fresh), 'XDG_RUNTIME_DIR=/run/user/1002 systemd-run --user '
                         f'--slice=swarm-workers.slice --scope --unit=swarm-a-u1 -- {sp.CLAUDE}')

    def test_resume_by_pr_types_the_scoped_line_into_a_new_shell_and_clears_the_entry(self):
        host = self.parked()
        self.assertEqual(self.resume(host, '#326'), 0, self.text())
        self.assertEqual(host.shells, [('a', str(self.wt))])
        (window, cwd, line), = host.launched
        self.assertEqual((window, cwd), ('a', str(self.wt)))
        self.assertRegex(line, r'^XDG_RUNTIME_DIR=/run/user/1002 systemd-run --user --slice=swarm-workers.slice '
                               r'--scope --unit=swarm-a-[0-9a-f]{10} -- \S+/claude --continue$')
        self.assertEqual(sp.read_registry(), [])

    def test_already_live_is_idempotent(self):
        host = self.parked()
        host.w['a'].gone = False
        self.assertEqual(self.resume(host, 'a'), 0)
        self.assertEqual(host.launched, [])
        self.assertIn('already live in pane', self.text())

    def test_an_idle_shell_in_the_window_is_reused_not_duplicated(self):
        host = self.parked()
        host.w['a'].gone, host.w['a'].agent = False, None
        self.assertEqual(self.resume(host, 'a'), 0, self.text())
        self.assertEqual(host.shells, [])
        (window, cwd, line), = host.launched
        self.assertEqual((window, cwd), ('a', str(self.wt)))
        self.assertTrue(line.endswith('--continue'))
        self.assertIn('reused shell pane', self.text())
        self.assertEqual(sp.read_registry(), [])

    def test_busy_wrong_directory_or_typed_shells_are_never_launched_into(self):
        for kw, why in ((dict(fg='sleep'), 'busy'), (dict(cwd='/home/memnar/ver/platform.other'), 'shell is in /home/memnar/ver/platform.other'),
                        (dict(prompt='$ half typed'), 'not positively empty'),
                        (dict(prompt='$ rm -rf /tmp/example #'), 'not positively empty'),
                        (dict(npanes=2), '2 panes'),
                        (dict(agent='muse'), 'runs muse')):
            self.log.clear()
            host = self.parked()
            host.w['a'].gone, host.w['a'].agent = False, None
            for k, v in kw.items():
                setattr(host.w['a'], k, v)
            self.assertEqual(self.resume(host, 'a'), 1, (kw, self.text()))
            self.assertIn(why, self.text(), kw)
            self.assertEqual((host.launched, host.shells, host.parks), ([], [], []), kw)
            self.assertEqual(len(sp.read_registry()), 1)
            sp.remove_window('a')

    def test_a_moved_or_busy_shell_is_found_by_name_and_refused_not_duplicated(self):
        for kw in (dict(cwd='/tmp'), dict(fg='sleep')):
            host = self.parked()
            host.w['a'].gone, host.w['a'].agent = False, None
            for k, v in kw.items():
                setattr(host.w['a'], k, v)
            self.assertEqual(self.resume(host, 'a'), 1, kw)
            self.assertEqual((host.shells, host.launched), ([], []))
            sp.remove_window('a')

    def test_two_windows_with_the_name_are_refused(self):
        host = self.parked()
        host.w['a'].gone, host.w['a'].agent = False, None
        host.extra = [Worker('a', path=str(self.wt), agent=None)]
        self.assertEqual(self.resume(host, 'a'), 1)
        self.assertIn('2 windows have this name', self.text())
        self.assertEqual((host.shells, host.launched), ([], []))

    def test_claude_exiting_back_to_the_shell_fails_fast_and_keeps_the_shell(self):
        host = self.parked()
        orig = host.type_line

        seen = []

        def exits(pane, line):
            orig(pane, line)
            seen.append(pane)
        host.type_line = exits

        def agent(pane):              # Claude shows once, then dies; bash is back at its prompt
            if seen and len(seen) < 2:
                seen.append('shown')
                return 'claude', 999
            host.w['a'].agent = None
            return None, None
        host.agent = agent
        host.screen = lambda pane: ('starting', False)
        self.assertEqual(self.resume(host, 'a'), 1)
        self.assertIn('exited back to the shell', self.text())
        self.assertFalse(host.w['a'].gone)
        self.assertEqual(len(sp.read_registry()), 1)

    def test_dry_run_reports_the_shell_and_line_without_creating_anything(self):
        host = self.parked()
        self.assertEqual(self.resume(host, '--dry-run', 'a'), 0, self.text())
        self.assertEqual((host.shells, host.launched), ([], []))
        self.assertIn('would type into a new shell window', self.text())

    def test_concurrent_resume_of_the_same_window_launches_once(self):
        host = self.parked()
        with sp.flocked(sp.resume_lock('a')):
            self.assertEqual(self.resume(host, 'a'), 1)
        self.assertEqual(host.launched, [])
        self.assertIn('another swarm-resume', self.text())

    def test_low_memory_asks_park_then_holds(self):
        host = self.parked()
        host.mem = [(3000 * MB, 2800 * MB), (3000 * MB, 2700 * MB)]
        self.assertEqual(self.resume(host, 'a'), 3)
        self.assertEqual(host.parks, [450])
        self.assertEqual(host.launched, [])
        self.assertIn('held', self.text())
        self.assertEqual(len(sp.read_registry()), 1)

    def test_low_memory_resumes_once_park_made_room(self):
        host = self.parked()
        host.mem = [(3000 * MB, 2800 * MB), (3000 * MB, 2500 * MB)]
        self.assertEqual(self.resume(host, 'a'), 0, self.text())
        self.assertEqual(host.parks, [450])
        self.assertEqual(len(host.launched), 1)

    def test_force_launches_short_of_memory(self):
        host = self.parked()
        host.mem = [(3000 * MB, 2900 * MB)]
        self.assertEqual(self.resume(host, '--force', 'a'), 0, self.text())
        self.assertEqual(len(host.launched), 1)

    def test_launch_that_never_reaches_a_prompt_keeps_the_entry(self):
        host = self.parked()
        host.ready_agent = None
        self.assertEqual(self.resume(host, 'a'), 1)
        self.assertIn('registry entry kept', self.text())
        self.assertIn('never left the shell', self.text())
        self.assertFalse(host.w['a'].gone)          # the shell window is left open, never killed
        self.assertEqual(len(sp.read_registry()), 1)

    def test_launch_outside_the_scope_is_a_failure(self):
        host = self.parked()
        host.ready_cgroup = '/user.slice/app.slice/tmux-spawn-x.scope'
        self.assertEqual(self.resume(host, 'a'), 1)
        self.assertIn('not swarm-workers.slice', self.text())
        self.assertEqual(len(sp.read_registry()), 1)

    def test_message_is_sent_through_tell_after_ready(self):
        host = self.parked()
        msg = Path(self.tmp) / 'msg.txt'
        msg.write_text('Resumed after parking; check CI then continue.\n')
        self.assertEqual(self.resume(host, 'a', str(msg)), 0, self.text())
        self.assertEqual(host.told, [('%99', 'Resumed after parking; check CI then continue.')])

    def test_message_guard_refuses_before_launching(self):
        host = self.parked()
        for body in ('', 'two\nlines', 'x' * 5000, 'bell\x07'):
            msg = Path(self.tmp) / 'msg.txt'
            msg.write_text(body)
            self.assertEqual(self.resume(host, 'a', str(msg)), 1)
        self.assertEqual(host.launched, [])
        self.assertEqual(len(sp.read_registry()), 1)

    def test_resolve_without_registry_via_pr_and_window(self):
        # tangentswarm #251/#305: resolve() is a shim over tangentswarm.resume_resolve. With no
        # registry row it finds the worktree in every repo under the top directory (git
        # worktree list per repo, gh per repo), never by a platform.<slug> guess. A temp top
        # with real repo dirs stands in for ~/ver.
        top = Path(self.tmp) / 'ver'
        saved = sp.PLATFORM
        sp.PLATFORM = top / 'platform'
        self.addCleanup(setattr, sp, 'PLATFORM', saved)
        host = ResolveHost(top, {
            'platform': [('mn-thing', 'mn/thing'), ('timeline-track-labels', 'timeline-track-labels'),
                         ('ptw-tutorial-story', 'ptw-tutorial-story')],
            'tangentswarm': [('sweep-cards-sit-column', 'sweep-cards-sit-column'),
                             ('needs-input-answer-posted', 'needs-input-answer-posted')],
        }, prs={('tangentcode/platform', '325'): 'mn/thing',
                ('tangentcode/tangentswarm', '303'): 'needs-input-answer-posted'})
        mn = str(top / 'platform.mn-thing')
        self.assertEqual(sp.resolve(host, '325')[:3], ('mn-325-mn-thing', mn, 'mn/thing'))
        self.assertEqual(sp.resolve(host, 'timeline-track-labels')[0], 'timeline-track-labels')
        with self.assertRaises(sp.Refused):   # tangentswarm #873: no PR number is an alias in code
            sp.resolve(host, '#311')
        self.assertEqual(sp.resolve(host, 'ptw-tutorial-story')[2], 'ptw-tutorial-story')
        # a tangentswarm worker is found in its own repo, by PR key and by window name
        ts = str(top / 'tangentswarm.needs-input-answer-posted')
        self.assertEqual(sp.resolve(host, 'tangentswarm#303')[:3],
                         ('swarm-303-needs-input-answer-posted', ts, 'needs-input-answer-posted'))
        self.assertEqual(sp.resolve(host, '303')[1], ts)
        self.assertEqual(sp.resolve(host, 'tangentswarm-309-sweep-cards-sit-column')[1],
                         str(top / 'tangentswarm.sweep-cards-sit-column'))
        with self.assertRaises(sp.Refused) as no_pr:
            sp.resolve(host, '999')
        self.assertIn('not in the registry', str(no_pr.exception))
        # A live window still under a legacy or unnumbered name is reused, not duplicated.
        host.w['legacy'] = Worker('avo-325-mn-thing', path=mn, branch='mn/thing', agent=None)
        self.assertEqual(sp.resolve(host, '325')[0], 'avo-325-mn-thing')
        self.assertEqual(sp.resolve(host, 'mn-325-mn-thing')[0], 'avo-325-mn-thing')
        self.assertEqual(sp.resolve(host, 'mn-thing')[0], 'avo-325-mn-thing')

    def test_window_name_helpers_use_repo_codes_and_numeric_sort(self):
        self.assertEqual(sp.repo_code('tangentcode/platform'), 'mn')
        self.assertEqual(sp.repo_code('tangentcode/methodology'), 'meth')
        self.assertEqual(sp.repo_code('tangentstorm/tangentswarm'), 'swarm')
        self.assertEqual(sp.github_repo('https://github.com/tangentcode/platform.git'),
                         'tangentcode/platform')
        self.assertEqual(sp.parse_window_name('mn-372-mn-view-renders'),
                         ('mn', 372, 'mn-view-renders'))
        self.assertEqual(sp.window_branch_slug('mn-357-outline-join-lines-shell'),
                         'outline-join-lines')
        self.assertEqual(sp.canonical_window_name('/home/memnar/ver/platform.x', 'ptw/foo', 406),
                         'mn-406-ptw-foo')
        self.assertEqual(sp.canonical_window_name('/tmp/x', 'no-pr', ''), 'no-pr')
        self.assertEqual(sp.base_branch('avo/youtube-publish-v2'), 'avo/youtube-publish')
        names = ['mn-9-a', 'claude-swarm-shells', 'mn-372-b', 'meth-12-c', 'mn-372-b-shell']
        self.assertEqual(sorted(names, key=sp.window_sort_key),
                         ['claude-swarm-shells', 'meth-12-c', 'mn-9-a', 'mn-372-b', 'mn-372-b-shell'])

    def test_list(self):
        self.parked()
        self.assertEqual(self.resume(None, '--list'), 0)
        self.assertIn('a\t%3\tagents', self.text())



class ParkPr(Base):
    """tangentswarm #214: the PR a parked worker's row records comes from its worktree (the
    window the swarm named for its PR, then gh in the worktree's own repo), not from the
    checked-out branch looked up in tangentcode/platform."""

    def test_copy_branch_parks_under_the_pr_in_its_window_name(self):
        # A -v2 copy branch has no PR of its own and its base branch has none either here:
        # the old lookup recorded no PR. The window name says 326.
        w = Worker('mn-326-thing', branch='thing-v2')
        host = FakeHost([w])
        self.assertEqual(self.park(host, 'mn-326-thing'), 0, self.text())
        row, = sp.read_registry()
        self.assertEqual((row['branch'], row['pr']), ('thing-v2', '326'))
        self.assertEqual(host.gh_calls, [])

    def test_same_branch_in_two_repos_does_not_collide(self):
        # Branch "fix" has PR 12 in platform and PR 40 in tangentswarm. A tangentswarm
        # worktree gets 40; the old lookup asked tangentcode/platform and gave 12.
        w = Worker('fix', path='/home/memnar/ver/tangentswarm.fix', origin='tangentcode/tangentswarm')
        host = FakeHost([w])
        host.prs = {('tangentcode/platform', '12'): 'fix', ('tangentcode/tangentswarm', '40'): 'fix'}
        self.assertEqual(sp.pr_of_worktree(host, 'fix', w.path, 'fix'), '40')
        host.prs = {('tangentcode/platform', '12'): 'fix'}
        self.assertEqual(sp.pr_of_worktree(host, 'fix', w.path, 'fix'), '')

    def test_window_code_of_another_repo_is_not_trusted(self):
        # swarm-77-fix on a platform worktree names tangentswarm #77, not a platform PR.
        w = Worker('swarm-77-fix', branch='fix')
        host = FakeHost([w])
        host.prs = {('tangentcode/platform', '12'): 'fix'}
        self.assertEqual(sp.pr_of_worktree(host, w.window, w.path, 'fix'), '12')
        # a legacy product prefix is not a repo code: its PR number stands
        self.assertEqual(sp.pr_of_worktree(host, 'avo-325-fix', w.path, 'fix'), '325')

    def test_unnumbered_window_falls_back_to_branch_then_vn_base(self):
        w = Worker('a', branch='a-v3')
        host = FakeHost([w])
        host.prs = {('tangentcode/platform', '326'): 'a'}
        self.assertEqual(sp.pr_of_worktree(host, 'a', w.path, 'a-v3'), '326')
        host.prs[('tangentcode/platform', '400')] = 'a-v3'
        self.assertEqual(sp.pr_of_worktree(host, 'a', w.path, 'a-v3'), '400')

    def test_no_origin_records_no_pr_and_asks_no_fixed_repo(self):
        w = Worker('a', origin=None)
        host = FakeHost([w])
        host.prs = {('tangentcode/platform', '326'): 'a'}
        self.assertEqual(sp.pr_of_worktree(host, 'a', w.path, 'a'), '')
        self.assertEqual(host.gh_calls, [])

    def test_host_has_no_fixed_repo_branch_lookups(self):
        for name in ('pr_for_branch', 'pr_branch', 'worktrees'):
            self.assertFalse(hasattr(sp.Host, name), name)
        self.assertNotIn("'tangentcode/platform'", Path(sp.__file__).read_text().split('REPO_CODES = {')[0])


class InRepo(unittest.TestCase):
    """tangentswarm #214: callers use this package's module, never ~/bin/swarm_parking.py."""

    def test_slots_parking_is_the_package_module(self):
        from tangentswarm import slots
        self.assertIs(slots.parking(), sp)

    def test_no_caller_puts_bin_on_sys_path_to_import_it(self):
        pkg = Path(sp.__file__).parent
        for f in pkg.glob('*.py'):
            text = f.read_text()
            self.assertNotIn('import swarm_parking', text.replace('from . import swarm_parking', ''), f.name)

    def test_main_dispatches_park_and_resume(self):
        self.assertEqual(sp.main([]), 2)
        self.assertEqual(sp.main(['nope']), 2)
        tmp = tempfile.mkdtemp(prefix='swarm-park-test-')
        self.addCleanup(shutil.rmtree, tmp, True)
        saved = sp.REGISTRY
        sp.REGISTRY = Path(tmp) / 'swarm-parked.tsv'
        self.addCleanup(setattr, sp, 'REGISTRY', saved)
        self.assertEqual(sp.main(['resume', '--list']), 0)

    def test_bin_wrappers_run_the_package(self):
        root = Path(sp.__file__).resolve().parent.parent
        for name, cmd in (('swarm-park-slice', 'park'), ('swarm-resume', 'resume')):
            b = root / 'bin' / name
            self.assertTrue(os.access(b, os.X_OK), name)
            self.assertIn(f'-m tangentswarm.swarm_parking {cmd} ', b.read_text())

    def test_run_park_runs_this_checkouts_module(self):
        calls = []
        h = object.__new__(sp.Host)
        h.env = {'PATH': '/usr/bin'}
        saved = sp.subprocess.run
        sp.subprocess.run = lambda argv, env: (calls.append((argv, env)), SimpleNamespace(returncode=3))[1]
        try:
            self.assertEqual(h.run_park(450), 3)
        finally:
            sp.subprocess.run = saved
        (argv, env), = calls
        self.assertEqual(argv[1:], ['-m', 'tangentswarm.swarm_parking', 'park', '--if-pressure', '--need', '450'])
        root = str(Path(sp.__file__).resolve().parent.parent)
        self.assertEqual(env['PYTHONPATH'].split(os.pathsep)[0], root)


if __name__ == '__main__':
    unittest.main()


def test_host_memory_does_not_count_page_cache_and_slab():
    """tangentswarm #550: the real Host read MemoryCurrent, which has the slice's file cache and
    slab in it, so the headroom looked short. The use is MemoryCurrent less the reclaimable part
    of memory.stat; with no memory.stat it is MemoryCurrent."""
    stat = "anon 600\nfile 99999\nshmem 4\nactive_file 1000\ninactive_file 200\nslab_reclaimable 30\nslab 31\n"
    cgroup = '/user.slice/user-1.slice/user@1.service/swarm.slice/' + sp.SLICE
    host = sp.Host.__new__(sp.Host)
    asked = []
    host.run = lambda *argv, **kw: SimpleNamespace(
        returncode=0, stderr='', stdout=f"MemoryCurrent=5000\nMemoryHigh=6000\nControlGroup={cgroup}\n")
    host.memory_stat = lambda cg: asked.append(cg) or stat
    assert host.memory() == (6000, 5000 - 1230) and asked == [cgroup]
    assert sp.headroom(host) == 1000 + 1230
    host.memory_stat = lambda cg: ''
    assert host.memory() == (6000, 5000)
    host.run = lambda *argv, **kw: SimpleNamespace(returncode=0, stderr='', stdout="MemoryCurrent=[not set]\n")
    try:
        host.memory()
    except sp.Refused as e:
        assert 'cannot read' in str(e)
    else:
        raise AssertionError('an unreadable slice must refuse')


def test_host_memory_of_a_slice_that_does_not_run_is_zero():
    """tangentswarm #1013: no process is in it. With no unit file it has no MemoryHigh either."""
    host = sp.Host.__new__(sp.Host)

    def memory(high, state):
        host.run = lambda *argv, **kw: SimpleNamespace(returncode=0, stderr='', stdout=(
            f"MemoryCurrent=[not set]\nMemoryHigh={high}\nControlGroup=\nActiveState={state}\n"))
        return host.memory()
    assert memory(6000, 'inactive') == (6000, 0)
    assert memory('infinity', 'inactive') == (sp.NO_LIMIT, 0) and sp.headroom(host) == sp.NO_LIMIT
    try:
        memory(6000, 'active')
    except sp.Refused as e:
        assert 'cannot read' in str(e)
    else:
        raise AssertionError('a running slice with no number must refuse')
