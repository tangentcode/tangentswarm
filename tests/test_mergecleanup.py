"""After a PR merges, end its idle worker and remove its worktree (tangentswarm #118).
Real git in a temp directory; the Claude sessions, the /exit, tmux and the reports are fakes."""
import subprocess

import pytest

from tangentswarm import board, mergecleanup as C, webhook as W, worktrees as worktrees_mod

PLATFORM = 'tangentcode/platform'
TS = 'tangentcode/tangentswarm'


def git(cwd, *a):
    return subprocess.run(['git', '-C', str(cwd), '-c', 'user.name=t', '-c', 'user.email=t@x', *a],
                          capture_output=True, text=True, check=True).stdout.strip()


class World:
    """~/ver with a plain checkout of each repo, an origin for each, and fakes for the rest."""

    def __init__(self, tmp_path):
        self.tmp, self.top = tmp_path, tmp_path / 'ver'
        self.top.mkdir()
        self.claudes = {}    # worktree path -> [claude dict]
        self.panes = []      # (window id, window name, cwd, command)
        self.exited, self.killed, self.reports, self.dropped = [], [], [], []
        self.exit_refusal = None
        self.open = {}       # branch -> [open PR numbers] (gh, read on each attempt)
        self.report_result = True

    def repo(self, name):
        plain = self.top / name
        if not plain.exists():
            origin = self.tmp / f'{name}.git'
            subprocess.run(['git', 'init', '-q', '--bare', '-b', 'main', str(origin)], check=True)
            subprocess.run(['git', 'clone', '-q', str(origin), str(plain)], check=True, capture_output=True)
            git(plain, 'commit', '-q', '--allow-empty', '-m', 'root')
            git(plain, 'push', '-q', 'origin', 'main')
            git(plain, 'remote', 'set-head', 'origin', '--auto')
        return plain

    def worktree(self, name, branch, commit=True, made=True):
        """A worker worktree <name>.<branch> with one pushed commit. Returns (path, head).
        made: the swarm made it (its marker, tangentswarm #538); False is a tree made by hand."""
        plain = self.repo(name)
        path = self.top / f'{name}.{branch}'
        git(plain, 'worktree', 'add', '-q', '-b', branch, str(path), 'main')
        if made:
            board.mark_tree(path)
        if commit:
            (path / 'f.txt').write_text(branch)
            git(path, 'add', 'f.txt')
            git(path, 'commit', '-q', '-m', branch)
        git(path, 'push', '-q', 'origin', branch)
        return str(path.resolve()), git(path, 'rev-parse', 'HEAD')

    # -- the fakes ---------------------------------------------------------------------------
    def tmux(self, args):
        if args[0] == 'list-panes':
            return '\n'.join('\t'.join(p) for p in self.panes)
        if args[0] == 'kill-window':
            self.killed.append(args[-1])
            self.panes = [p for p in self.panes if p[0] != args[-1]]
        return ''

    def exit(self, c, out):
        if self.exit_refusal:
            return self.exit_refusal
        self.exited.append(c['pid'])
        for cs in self.claudes.values():
            if c in cs:
                cs.remove(c)
        for i, p in enumerate(self.panes):
            if p[0] == c.get('window'):
                self.panes[i] = (p[0], p[1], p[2], 'bash')  # the pane is back at its shell
        return None

    def kw(self, **extra):
        return {**dict(top=str(self.top), claudes=lambda path: list(self.claudes.get(path, [])), exit=self.exit,
                       tmux=self.tmux, procs=lambda path: [], sleep=lambda s: None,
                       report=self.report, open_prs=self.open_prs,
                       drop=lambda n, path: self.dropped.append((n, path))), **extra}

    def report(self, repo, n, head, text, why):
        self.reports.append((repo, n, why, text))
        if isinstance(self.report_result, Exception):
            raise self.report_result
        return self.report_result

    def open_prs(self, repo, branch):
        if isinstance(self.open, Exception):
            raise self.open
        return self.open.get(branch, [])

    def worker(self, path, window, status='idle', pid=11):
        c = dict(pid=pid, pane='%1', status=status, cwd=path, window=window)
        self.claudes.setdefault(path, []).append(c)
        self.panes.append((window, f'mn-501-{window}', path, 'claude'))
        return c

    def branches(self, name):
        return git(self.top / name, 'branch', '--format=%(refname:short)').split()


@pytest.fixture
def w(tmp_path):
    return World(tmp_path)


def gone(path):
    import os
    return not os.path.exists(path)


# -- the issue's two tests ---------------------------------------------------------------------

def test_a_merged_pr_with_an_idle_worker_is_fully_cleaned_up_from_the_merge_event(w):
    """tangentswarm #118: nobody asks. The merge event ends the idle Claude with /exit, closes its
    window, removes the clean worktree and deletes the local branch."""
    path, head = w.worktree('platform', 'ptw-quiz')
    w.worker(path, '@7')
    w.panes.append(('@8', 'other', str(w.top / 'platform'), 'bash'))  # another window stays
    ex = W.Executor(g={'gql': None}, sh=lambda argv: '', merge_cleanup=lambda *a: C.after_merge(*a, **w.kw()))
    payload = {'action': 'closed', 'repository': {'full_name': PLATFORM},
               'pull_request': {'number': 501, 'merged': True, 'base': {'ref': 'main'},
                                'head': {'sha': head, 'ref': 'ptw-quiz', 'repo': {'full_name': PLATFORM}}}}
    clean = [a for a in W.classify('pull_request', payload) if a.kind == 'cleanup']
    assert len(clean) == 1
    ex.run(clean[0])
    assert ex.errors == []
    assert w.exited == [11] and w.killed == ['@7']
    assert gone(path) and 'ptw-quiz' not in w.branches('platform')
    assert w.dropped == [(501, path)] and w.reports == []
    assert C.load() == {}  # nothing pending
    assert any('merge cleanup: done' in d and 'removed worktree' in d for d in ex.done)


def test_a_busy_worker_is_left_alone_and_cleaned_up_on_a_later_pass(w):
    path, head = w.worktree('tangentswarm', 'swarm-x')
    c = w.worker(path, '@3', status='busy')
    r = C.after_merge(TS, 90, 'swarm-x', head, **w.kw())
    assert r['state'] == C.BUSY
    assert w.exited == [] and w.killed == [] and not gone(path)  # nothing is killed
    assert C.load()[C.key(TS, 90)]['state'] == C.BUSY and w.reports == []
    assert C.sweep(full=False, out=lambda line: None, **w.kw()) and not gone(path)  # still busy: still pending
    c['status'] = 'idle'  # its turn ended
    res = C.sweep(full=False, out=lambda line: None, **w.kw())
    assert [x['state'] for x in res] == [C.DONE]
    assert w.exited == [11] and w.killed == ['@3'] and gone(path) and 'swarm-x' not in w.branches('tangentswarm')
    assert C.load() == {}


# -- the cases around them ---------------------------------------------------------------------

def test_a_dirty_worktree_is_kept_with_its_worker_and_reported_once(w):
    path, head = w.worktree('methodology', 'docs-x')
    w.worker(path, '@4')
    (w.top / 'methodology.docs-x' / 'notes.md').write_text('wip')
    t = [1000.0]
    kw = w.kw(now=lambda: t[0])
    r = C.after_merge('tangentcode/methodology', 111, 'docs-x', head, **kw)
    assert r['state'] == C.DIRTY and any('notes.md' in n for n in r['notes'])
    assert w.exited == [] and w.killed == [] and not gone(path)
    assert [x[2] for x in w.reports] == ['dirty'] and 'notes.md' in w.reports[0][3]
    for _ in range(2):  # within its backoff, then after it (tangentswarm #714)
        C.sweep(full=False, out=lambda line: None, **kw)
        t[0] += C.RETRY_EVERY
    assert len(w.reports) == 1  # once
    (w.top / 'methodology.docs-x' / 'notes.md').unlink()  # someone cleaned it: the next due pass removes it
    t[0] += C.BACKOFF_MAX
    assert [x['state'] for x in C.sweep(full=False, out=lambda line: None, **kw)] == [C.DONE]
    assert gone(path) and len(w.reports) == 1


def submodule_tree(w, branch):
    """tangentswarm #581: a merged worker tree with a checked-out submodule: (path, head, lib)."""
    path, _ = w.worktree('b4', branch)
    lib = w.tmp / 'lib.git'
    subprocess.run(['git', 'init', '-q', '--bare', '-b', 'main', str(lib)], check=True)
    seed = w.tmp / 'libseed'
    subprocess.run(['git', 'clone', '-q', str(lib), str(seed)], check=True, capture_output=True)
    git(seed, 'commit', '-q', '--allow-empty', '-m', 'lib root')
    git(seed, 'push', '-q', 'origin', 'HEAD:main')
    git(path, '-c', 'protocol.file.allow=always', 'submodule', '--quiet', 'add', str(lib), 'lib')
    git(path, 'commit', '-q', '-m', 'add lib')
    git(path, 'push', '-q', 'origin', branch)
    return path, git(path, 'rev-parse', 'HEAD'), w.top / f'b4.{branch}' / 'lib'


def test_a_clean_worktree_with_a_submodule_is_removed(w):
    path, head, lib = submodule_tree(w, 'sub-x')
    w.worker(path, '@5')
    r = C.after_merge('tangentstorm/b4', 73, 'sub-x', head, **w.kw())
    assert r['state'] == C.DONE, r['notes']
    assert w.exited == [11] and gone(path) and 'sub-x' not in w.branches('b4')
    assert w.dropped == [(73, path)] and w.reports == []


def test_a_worktree_with_unpushed_submodule_work_is_kept_with_its_worker(w):
    path, head, lib = submodule_tree(w, 'sub-y')
    w.worker(path, '@6')
    git(lib, 'commit', '-q', '--allow-empty', '-m', 'only here')
    git(path, 'commit', '-q', '-am', 'lib moves')
    git(path, 'push', '-q', 'origin', 'sub-y')
    head = git(path, 'rev-parse', 'HEAD')
    assert worktrees_mod._dirty_lines(path) == []  # the tree's own status shows nothing
    t = [1000.0]
    kw = w.kw(now=lambda: t[0])
    r = C.after_merge('tangentstorm/b4', 74, 'sub-y', head, **kw)
    assert r['state'] == C.DIRTY and any('unpushed work in its submodules' in n for n in r['notes'])
    assert w.exited == [] and w.killed == [] and not gone(path)  # the worker was not ended
    assert [x[2] for x in w.reports] == ['dirty']
    git(lib, 'push', '-q', 'origin', 'HEAD:main')  # made safe: a later pass (after its backoff, #714) removes it
    t[0] += C.RETRY_EVERY
    res = C.sweep(full=False, out=lambda line: None, **kw)
    assert [x['state'] for x in res] == [C.DONE] and gone(path)


def test_a_local_branch_with_commits_beyond_the_pr_head_is_kept_and_reported_once(w):
    path, head = w.worktree('platform', 'ptw-more')
    (w.top / 'platform.ptw-more' / 'g.txt').write_text('more')
    git(path, 'add', 'g.txt')
    git(path, 'commit', '-q', '-m', 'more')
    r = C.after_merge(PLATFORM, 502, 'ptw-more', head, **w.kw())
    assert r['state'] == C.KEPT and any('not in the PR head' in n for n in r['notes'])
    assert not gone(path) and 'ptw-more' in w.branches('platform')
    C.after_merge(PLATFORM, 502, 'ptw-more', head, **w.kw())
    assert [x[2] for x in w.reports] == ['kept']


def test_an_older_local_tip_is_in_the_merged_head(w):
    path, old = w.worktree('platform', 'ptw-old')
    (w.top / 'platform.ptw-old' / 'g.txt').write_text('later')
    git(path, 'add', 'g.txt')
    git(path, 'commit', '-q', '-m', 'later')
    git(path, 'push', '-q', 'origin', 'ptw-old')
    head = git(path, 'rev-parse', 'HEAD')
    git(path, 'reset', '-q', '--hard', old)  # the local branch is behind the merged head
    assert C.after_merge(PLATFORM, 503, 'ptw-old', head, **w.kw())['state'] == C.DONE and gone(path)


def test_a_window_that_runs_a_program_is_busy_and_not_closed(w):
    path, head = w.worktree('platform', 'ptw-tests')
    w.panes.append(('@5', 'mn-504-ptw-tests', path, 'pytest'))
    r = C.after_merge(PLATFORM, 504, 'ptw-tests', head, **w.kw())
    assert r['state'] == C.BUSY and w.killed == [] and not gone(path)
    w.panes = [('@5', 'mn-504-ptw-tests', path, 'bash')]
    assert C.retry(PLATFORM, 504, **w.kw())['state'] == C.DONE and w.killed == ['@5'] and gone(path)


def test_a_refused_exit_is_busy(w):
    path, head = w.worktree('platform', 'ptw-typing')
    w.worker(path, '@6')
    w.exit_refusal = 'prompt is not empty'
    r = C.after_merge(PLATFORM, 505, 'ptw-typing', head, **w.kw())
    assert r['state'] == C.BUSY and w.killed == [] and not gone(path)


def test_a_worker_busy_for_hours_is_reported_once(w, monkeypatch):
    path, head = w.worktree('platform', 'ptw-stuck')
    w.worker(path, '@9', status='busy')
    t = [1000.0]
    kw = w.kw(now=lambda: t[0])
    C.after_merge(PLATFORM, 506, 'ptw-stuck', head, **kw)
    assert w.reports == []
    t[0] += C.BUSY_REPORT + 1
    C.after_merge(PLATFORM, 506, 'ptw-stuck', head, **kw)
    C.after_merge(PLATFORM, 506, 'ptw-stuck', head, **kw)
    assert [x[2] for x in w.reports] == ['busy'] and not gone(path)


def test_the_pr_windows_close_and_the_branch_goes_when_the_worktree_is_already_gone(w):
    path, head = w.worktree('platform', 'ptw-gone')
    git(w.top / 'platform', 'worktree', 'remove', path)
    w.panes.append(('@2', 'mn-507-ptw-gone', str(w.top), 'bash'))
    r = C.after_merge(PLATFORM, 507, 'ptw-gone', head, **w.kw())
    assert r['state'] == C.DONE and w.killed == ['@2'] and 'ptw-gone' not in w.branches('platform')


def test_a_fork_head_or_the_never_remove_list_is_never_touched(w):
    assert C.after_merge(PLATFORM, 508, None, 'a' * 40, **w.kw())['state'] == C.DONE
    path, head = w.worktree('tangentswarm', 'flow-live')
    w.worker(path, '@1')
    r = C.after_merge(TS, 509, 'flow-live', head, **w.kw())
    assert r['state'] == C.DONE and 'never-remove' in r['notes'][-1]
    assert not gone(path) and w.exited == [] and w.killed == []


# -- the sweep ---------------------------------------------------------------------------------

def test_the_sweep_removes_merged_and_closed_trees_and_skips_open_no_pr_and_kept_ones(w):
    merged, mh = w.worktree('methodology', 'docs-fast-track')
    closed, ch = w.worktree('methodology', 'docs-dropped')
    still, sh_ = w.worktree('methodology', 'docs-open')
    nopr, _ = w.worktree('methodology', 'docs-nopr')
    dirty, dh = w.worktree('methodology', 'docs-dirty')
    (w.top / 'methodology.docs-dirty' / 'x').write_text('wip')
    reused, rh = w.worktree('methodology', 'docs-reused')  # an old closed PR and a new open one
    prs = {'docs-fast-track': [dict(number=63, state='MERGED', headRefOid=mh)],
           'docs-dropped': [dict(number=64, state='CLOSED', headRefOid=ch)],
           'docs-open': [dict(number=73, state='OPEN', headRefOid=sh_)],
           'docs-dirty': [dict(number=65, state='MERGED', headRefOid=dh)],
           'docs-reused': [dict(number=40, state='CLOSED', headRefOid=rh), dict(number=80, state='OPEN', headRefOid=rh)]}
    lines = []
    t = [1000.0]
    kw = w.kw(now=lambda: t[0])
    res = C.sweep(repos=['tangentcode/methodology'], prs=lambda repo: prs, out=lines.append, **kw)
    states = {r['pr']: r['state'] for r in res}
    assert states == {63: C.DONE, 64: C.DONE, 65: C.DIRTY}
    assert gone(merged) and gone(closed)
    assert not gone(still) and not gone(nopr) and not gone(dirty) and not gone(reused)
    assert [x[2] for x in w.reports] == ['dirty']
    assert any(line.startswith('cleanup tangentcode/methodology#63: done') for line in lines)
    assert C.sweep(repos=['tangentcode/methodology'], prs=lambda repo: prs, out=lines.append, **kw) == []  # its backoff (#714)
    t[0] += C.RETRY_EVERY
    res = C.sweep(repos=['tangentcode/methodology'], prs=lambda repo: prs, out=lines.append, **kw)
    assert [r['pr'] for r in res] == [65] and len(w.reports) == 1  # the pending one only, no new report


def test_the_sweep_skips_the_keep_list_and_proofbot_trees(w):
    kept, kh = w.worktree('tangentswarm', 'agent-dashboard', commit=False)
    prs = {'agent-dashboard': [dict(number=1, state='CLOSED', headRefOid=kh)]}
    assert C.sweep(repos=[TS], prs=lambda repo: prs, out=lambda line: None, **w.kw()) == []
    assert not gone(kept)
    assert 'tangentswarm.flow-live' in C.KEEP and 'tangentswarm.swarm-tick' in C.KEEP
    assert all(p.startswith(C.SKIP_PREFIXES) for p in ('leannyc.x', 'lean-nyc.explainer-1'))


def test_the_sweeper_runs_the_full_sweep_then_the_pending_retries(monkeypatch):
    calls = []
    s = C.Sweeper(every=900, retry=60, run=lambda full: calls.append(full))
    assert s.due(now=1000.0) == 'full'
    s.thread.join()
    assert s.due(now=1030.0) is None  # nothing pending and not due
    with C.update() as st:
        st['x#1'] = {'repo': 'x', 'pr': 1}
    assert s.due(now=1070.0) == 'pending'
    s.thread.join()
    assert s.due(now=1100.0) is None
    assert s.due(now=1900.0) == 'full'
    s.thread.join()
    assert calls == [True, False, True]


def test_swarm_promoted_starts_the_cleanup_pass(monkeypatch):
    from tangentswarm import promoted
    p = promoted.Promoter.__new__(promoted.Promoter)
    p.cleanup = C.Sweeper(run=lambda full: None)
    assert p.cleanup_pass(now=10.0 ** 9) == 'full'
    p.cleanup.thread.join()


# -- Codex on PR #166 (f85071a): an open PR is read on every attempt ----------------------------

def test_a_reopened_pr_stops_its_pending_cleanup_even_when_the_tree_is_clean_later(w):
    """A closed PR left a dirty tree (pending). It is reopened, then the tree is cleaned: the
    next pass touches nothing and drops the pending cleanup."""
    path, head = w.worktree('platform', 'ptw-reopen')
    w.worker(path, '@4')
    (w.top / 'platform.ptw-reopen' / 'wip').write_text('x')
    prs = {'ptw-reopen': [dict(number=520, state='CLOSED', headRefOid=head)]}
    res = C.sweep(repos=[PLATFORM], prs=lambda repo: prs, out=lambda line: None, **w.kw())
    assert [r['state'] for r in res] == [C.DIRTY] and C.key(PLATFORM, 520) in C.load()
    w.open['ptw-reopen'] = [520]  # reopened
    prs['ptw-reopen'][0]['state'] = 'OPEN'
    (w.top / 'platform.ptw-reopen' / 'wip').unlink()
    for full in (False, True):  # the pending pass and the full sweep
        res = C.sweep(repos=[PLATFORM], prs=lambda repo: prs, full=full, out=lambda line: None, **w.kw())
        assert not gone(path) and w.exited == [] and w.killed == []
    assert C.load() == {} and 'ptw-reopen' in w.branches('platform')


@pytest.mark.parametrize('pending', [True, False])
def test_a_new_open_pr_on_the_same_branch_owns_the_tree(w, pending):
    """A pending retry, or the merge event itself, when another open PR reuses the branch."""
    path, head = w.worktree('platform', 'ptw-reuse')
    w.worker(path, '@5', status='busy' if pending else 'idle')
    if pending:
        assert C.after_merge(PLATFORM, 521, 'ptw-reuse', head, **w.kw())['state'] == C.BUSY
        w.claudes[path][0]['status'] = 'idle'
    w.open['ptw-reuse'] = [530]
    r = (C.retry(PLATFORM, 521, **w.kw()) if pending
         else C.after_merge(PLATFORM, 521, 'ptw-reuse', head, **w.kw()))
    assert r['state'] == C.OPEN and any('open PR #530' in n for n in r['notes'])
    assert not gone(path) and w.exited == [] and w.killed == [] and C.load() == {}


def test_an_unreadable_open_pr_list_touches_nothing(w):
    path, head = w.worktree('platform', 'ptw-noapi')
    w.worker(path, '@6')
    w.open = RuntimeError('gh is down')
    r = C.after_merge(PLATFORM, 522, 'ptw-noapi', head, **w.kw())
    assert r['state'] == C.BUSY and not gone(path) and w.exited == []
    assert C.key(PLATFORM, 522) in C.load()  # pending: tried again


# -- Codex on PR #166 (f85071a): a report is marked sent only once it is delivered --------------

@pytest.mark.parametrize('failure', ['MethBot POST failed: 503', RuntimeError('no network')])
def test_a_report_that_was_not_delivered_is_sent_again_on_the_next_pass(w, failure):
    path, head = w.worktree('tangentswarm', 'swarm-dirty')
    (w.top / 'tangentswarm.swarm-dirty' / 'wip').write_text('x')
    w.report_result = failure
    r = C.after_merge(TS, 91, 'swarm-dirty', head, **w.kw())
    assert r['state'] == C.DIRTY and any('report not delivered' in n for n in r['notes'])
    assert C.load()[C.key(TS, 91)]['reported'] == []
    w.report_result = True  # MethBot is back
    C.sweep(full=False, out=lambda line: None, **w.kw())
    C.sweep(full=False, out=lambda line: None, **w.kw())
    assert [x[2] for x in w.reports] == ['dirty', 'dirty']  # the failed one, then once delivered
    assert C.load()[C.key(TS, 91)]['reported'] == ['dirty']


@pytest.mark.parametrize('result', [True, None, False, 'already sent'])
def test_delivered_results(result):
    assert C.delivered(result)
    assert not C.delivered('POST failed: timeout')


# -- tangentswarm #714: a dirty or kept cleanup backs off, then stops and is reported once ---------

def dirty_tree(w, branch, n, kw):
    path, head = w.worktree('platform', branch)
    (w.top / f'platform.{branch}' / 'wip.txt').write_text('work')
    assert C.after_merge(PLATFORM, n, branch, head, **kw)['state'] == C.DIRTY
    return path, head


def test_a_dirty_cleanup_backs_off_and_is_silent_while_it_waits(w, monkeypatch):
    monkeypatch.setattr(C, 'GIVE_UP_AFTER', 10 ** 9)  # no stop in this test
    t = [1000.0]
    kw = w.kw(now=lambda: t[0])
    dirty_tree(w, 'ptw-bo', 601, kw)
    waits, lines = [], []
    for _ in range(12):
        rec = C.load()[C.key(PLATFORM, 601)]
        waits.append(rec['next'] - t[0])
        t[0] = rec['next'] - 1  # one second early: not tried, and nothing is logged
        before = len(lines)
        assert C.sweep(full=False, out=lines.append, **kw) == [] and len(lines) == before
        t[0] += 1
        assert [r['state'] for r in C.sweep(full=False, out=lines.append, **kw)] == [C.DIRTY]
    want = [min(C.RETRY_EVERY * 2 ** i, C.BACKOFF_MAX) for i in range(12)]
    assert waits == want and len(lines) == 12
    assert C.load()[C.key(PLATFORM, 601)]['stay_tries'] == 13


def test_a_dirty_cleanup_stops_after_the_limit_and_is_reported_once_as_needing_a_person(w):
    t = [1000.0]
    kw = w.kw(now=lambda: t[0])
    path, head = dirty_tree(w, 'ptw-stuck2', 602, kw)
    k = C.key(PLATFORM, 602)
    while not C.load()[k].get('stuck'):
        t[0] = C.load()[k]['next']
        C.sweep(full=False, out=lambda line: None, **kw)
    assert t[0] - 1000.0 >= C.GIVE_UP_AFTER
    assert [x[2] for x in w.reports] == ['dirty', C.STUCK]
    assert 'needs a person' in w.reports[1][3] and f'--retry {k}' in w.reports[1][3]
    tries = C.load()[k]['tries']
    prs = {'ptw-stuck2': [dict(number=602, state='MERGED', headRefOid=head)]}
    s = C.Sweeper(every=10 ** 9, retry=60, run=lambda full: None)
    s.at = t[0]
    for _ in range(3):  # no pass tries it again, the full sweep neither
        t[0] += C.BACKOFF_MAX * 10
        assert C.sweep(repos=[PLATFORM], prs=lambda repo: prs, full=True, out=lambda line: None, **kw) == []
        assert s.due(now=t[0]) is None
    assert C.load()[k]['tries'] == tries and len(w.reports) == 2 and not gone(path)
    assert (w.top / 'platform.ptw-stuck2' / 'wip.txt').read_text() == 'work'  # never deleted
    assert C.retry(PLATFORM, 602, **kw) is None  # an event's retry (p6merge) waits too


def test_a_stuck_report_that_was_not_delivered_is_sent_on_the_next_pass(w, monkeypatch):
    monkeypatch.setattr(C, 'GIVE_UP_AFTER', 0)
    t = [1000.0]
    kw = w.kw(now=lambda: t[0])
    w.report_result = 'MethBot POST failed: 503'
    dirty_tree(w, 'ptw-stuck3', 603, kw)
    k = C.key(PLATFORM, 603)
    assert C.load()[k]['stuck'] and C.load()[k]['reported'] == []
    w.report_result = True
    assert [r['state'] for r in C.sweep(full=False, out=lambda line: None, **kw)] == [C.DIRTY]  # no backoff
    assert [x[2] for x in w.reports] == ['dirty', C.STUCK, 'dirty', C.STUCK]
    assert sorted(C.load()[k]['reported']) == ['dirty', C.STUCK]
    assert C.sweep(full=False, out=lambda line: None, **kw) == [] and len(w.reports) == 4


def test_an_old_dirty_record_with_no_backoff_stops_on_its_next_try(w):
    """The two live records of the issue: dirty since Dec 4, 20,509 tries, from the older version."""
    path, head = w.worktree('platform', 'gsd-sidecar-autosave')
    (w.top / 'platform.gsd-sidecar-autosave' / 'wip.txt').write_text('work')
    k = C.key(PLATFORM, 317)
    t = [2_000_000.0]
    with C.update() as st:
        st[k] = dict(repo=PLATFORM, pr=317, branch='gsd-sidecar-autosave', head=head, merged=True,
                     since=t[0] - 15 * 86400, last=t[0] - 60, state=C.DIRTY, tries=20509, reported=['dirty'],
                     notes=['old'])
    kw = w.kw(now=lambda: t[0])
    assert [r['state'] for r in C.sweep(full=False, out=lambda line: None, **kw)] == [C.DIRTY]
    rec = C.load()[k]
    assert rec['stuck'] and rec['reported'] == ['dirty', C.STUCK] and [x[2] for x in w.reports] == [C.STUCK]
    t[0] += C.BACKOFF_MAX * 10
    assert C.sweep(full=False, out=lambda line: None, **kw) == [] and not gone(path)


def test_another_state_ends_the_backoff_streak(w):
    t = [1000.0]
    kw = w.kw(now=lambda: t[0])
    path, head = dirty_tree(w, 'ptw-streak', 604, kw)
    k = C.key(PLATFORM, 604)
    t[0] = C.load()[k]['next']
    C.sweep(full=False, out=lambda line: None, **kw)
    assert C.load()[k]['stay_tries'] == 2
    w.worker(path, '@2', status='busy')  # a Claude works in it again
    t[0] = C.load()[k]['next']
    assert [r['state'] for r in C.sweep(full=False, out=lambda line: None, **kw)] == [C.BUSY]
    rec = C.load()[k]
    assert not {'stay_since', 'stay_tries', 'next', 'stuck'} & set(rec)


def test_a_stuck_cleanup_runs_again_with_retry_or_when_its_tree_is_gone(w, monkeypatch, capsys):
    monkeypatch.setattr(C, 'GIVE_UP_AFTER', 0)
    t = [1000.0]
    kw = w.kw(now=lambda: t[0])
    path, head = dirty_tree(w, 'ptw-forced', 605, kw)
    path2, head2 = dirty_tree(w, 'ptw-byhand', 606, kw)
    assert C.load()[C.key(PLATFORM, 605)]['stuck'] and C.load()[C.key(PLATFORM, 606)]['stuck']
    (w.top / 'platform.ptw-forced' / 'wip.txt').unlink()  # a person pushed the work and cleaned it
    assert C.retry(PLATFORM, 605, force=True, **kw)['state'] == C.DONE and gone(path)
    git(w.top / 'platform', 'worktree', 'remove', '--force', path2)  # a person removed the tree
    t[0] += 1
    assert [(r['pr'], r['state']) for r in C.sweep(full=False, out=lambda line: None, **kw)] == [(606, C.DONE)]
    assert C.load() == {} and 'ptw-byhand' not in w.branches('platform')


def test_the_retry_command_needs_a_pending_cleanup(capsys):
    assert C.main(['--retry', 'tangentcode/platform#999']) == 1
    assert 'no pending cleanup' in capsys.readouterr().out
    with pytest.raises(SystemExit):
        C.main(['--retry', '999'])


def test_two_runs_at_once_record_the_stop_once(w, monkeypatch):
    """Concurrent callers (a sweep and an event): the store lock makes the stuck report once."""
    import threading
    monkeypatch.setattr(C, 'GIVE_UP_AFTER', 0)
    path, head = w.worktree('platform', 'ptw-twice')
    (w.top / 'platform.ptw-twice' / 'wip.txt').write_text('work')
    gate = threading.Barrier(2)
    kw = w.kw(now=lambda: 1000.0, procs=lambda p: [])

    def one():
        gate.wait()
        C.after_merge(PLATFORM, 607, 'ptw-twice', head, **kw)
    ts = [threading.Thread(target=one) for _ in range(2)]
    for x in ts:
        x.start()
    for x in ts:
        x.join()
    whys = [x[2] for x in w.reports]
    assert C.load()[C.key(PLATFORM, 607)]['reported'] == ['dirty', C.STUCK]
    assert whys.count(C.STUCK) >= 1 and C.load()[C.key(PLATFORM, 607)]['tries'] == 2


# -- tangentswarm #714: an untracked generated marker does not keep a merged tree ----------------

def test_an_untracked_generated_marker_alone_does_not_keep_the_tree(w):
    path, head = w.worktree('platform', 'gsd-x')
    w.worker(path, '@4')
    d = w.top / 'platform.gsd-x' / 'tools' / 'mna' / 'driver'
    d.mkdir(parents=True)
    (d / 'keep.txt').write_text('tracked')
    git(path, 'add', '.')
    git(path, 'commit', '-q', '-m', 'driver')
    git(path, 'push', '-q', 'origin', 'gsd-x')
    head = git(path, 'rev-parse', 'HEAD')
    (d / C.DROPPABLE[0]).write_text('')
    r = C.after_merge(PLATFORM, 608, 'gsd-x', head, **w.kw())
    assert r['state'] == C.DONE and gone(path) and w.reports == []
    assert any('deleted the generated file' in n for n in r['notes'])


def test_changed_tracked_files_are_never_deleted_with_the_marker(w):
    path, head = w.worktree('platform', 'scene-x')
    w.worker(path, '@4')
    (w.top / 'platform.scene-x' / 'f.txt').write_text('changed')  # tracked, modified
    (w.top / 'platform.scene-x' / C.DROPPABLE[0]).write_text('')
    r = C.after_merge(PLATFORM, 609, 'scene-x', head, **w.kw())
    assert r['state'] == C.DIRTY and not gone(path) and w.exited == [] and w.killed == []
    assert (w.top / 'platform.scene-x' / 'f.txt').read_text() == 'changed'
    assert (w.top / 'platform.scene-x' / C.DROPPABLE[0]).exists()  # nothing is deleted while it stays
    assert any('f.txt' in n for n in r['notes']) and not any(C.DROPPABLE[0] in n for n in r['notes'])


def test_work_that_appears_before_the_remove_keeps_the_tree_and_the_marker(w):
    """Stale state: the status is read again right before the marker is deleted."""
    path, head = w.worktree('platform', 'late-x')
    (w.top / 'platform.late-x' / C.DROPPABLE[0]).write_text('')

    def procs(p):  # the wait for the closed windows: someone writes work meanwhile
        (w.top / 'platform.late-x' / 'late.txt').write_text('work')
        return []
    r = C.after_merge(PLATFORM, 610, 'late-x', head, **w.kw(procs=procs))
    assert r['state'] == C.DIRTY and not gone(path)
    assert (w.top / 'platform.late-x' / C.DROPPABLE[0]).exists()


@pytest.mark.parametrize('line,ok', [('?? a/b/.browsers-installed', True), ('?? .browsers-installed', True),
                                     (' M .browsers-installed', False), ('?? .browsers-installed/', False),
                                     ('?? other.txt', False), ('?? "a b/.browsers-installed"', False),
                                     ('A  .browsers-installed', False)])
def test_droppable_lines(line, ok, monkeypatch):
    monkeypatch.setattr(C, 'DROPPABLE', ('.browsers-installed',))
    assert C.droppable(line) is ok
