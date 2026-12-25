"""resume_resolve: swarm-resume finds a worker by repo, never by a platform.<slug> guess (#251).

No network and no ~/bin import: FakeSp stands in for swarm_parking's helpers, FakeHost
answers git and gh from tables, and the managed repos are real directories under tmp_path.
"""
import re
import subprocess
import types

import pytest

from tangentswarm import resume_resolve as rr

CODES = {'platform': 'mn', 'tangentswarm': 'swarm', 'methodology': 'meth', 'minbot': 'mb'}
ORIGINS = {'platform': 'tangentcode/platform', 'tangentswarm': 'tangentcode/tangentswarm',
           'methodology': 'tangentcode/methodology', 'minbot': 'tangentcode/minbot'}
NAME_RE = re.compile(r'^([a-z][a-z0-9]*)-(\d+)-(.+)$')


class Refused(Exception):
    pass


def make_sp(top, rows=()):
    """The parts of swarm_parking that resolve uses, with the same meaning."""
    sp = types.SimpleNamespace(Refused=Refused, PLATFORM=top / 'platform', rows=list(rows))
    sp.read_registry = lambda: [dict(r) for r in sp.rows]
    sp.branch_slug = lambda b: (b or '').replace('/', '-')

    def parse(name):
        m = NAME_RE.match(name or '')
        return (m.group(1), int(m.group(2)), m.group(3)) if m else None
    sp.parse_window_name = parse
    sp.window_branch_slug = lambda name: parse(name)[2] if parse(name) else (name or '')
    sp.base_branch = lambda b: re.sub(r'-v\d+$', '', b or '')
    sp.code_for_path = lambda path, host=None: CODES.get(str(path).rsplit('/', 1)[-1].split('.', 1)[0])

    def canonical(path, branch, pr, host=None):
        slug = sp.branch_slug(branch)
        return f"{sp.code_for_path(path) or 'mn'}-{int(pr)}-{slug}" if pr else slug
    sp.canonical_window_name = canonical

    def pick(panes, *, key=None, pr=None, branch=None, wt=None):
        for p in panes:
            parsed = parse(p['window'])
            if (key and p['window'] == key) or (pr and parsed and parsed[1] == int(pr)) \
                    or (wt and p.get('path') == wt) \
                    or (branch and p['window'] == sp.branch_slug(branch)):
                return p
        return None
    sp.pick_live_window = pick
    return sp


def done(out='', rc=0):
    return subprocess.CompletedProcess([], rc, out, '')


class FakeHost:
    """wts: {repo: [(slug, branch)]}; prs: {(owner/repo, n): branch}."""

    def __init__(self, top, wts, prs=None, panes=(), extra=None):
        self.top, self.wts, self.prs, self._panes = top, wts, prs or {}, list(panes)
        self.extra = extra or {}
        self.gh, self.limited, self.sleeps = [], False, []
        for repo in wts:
            (top / repo / '.git').mkdir(parents=True, exist_ok=True)

    def panes(self):
        return list(self._panes)

    def sleep(self, s):
        self.sleeps.append(s)

    def git(self, path, *args):
        name = str(path).rsplit('/', 1)[-1]
        if args[:2] == ('remote', 'get-url'):
            return done(f'https://github.com/{ORIGINS[name]}.git\n') if name in ORIGINS else done(rc=2)
        assert args == ('worktree', 'list', '--porcelain')
        blocks = [f'worktree {self.top / name}\nHEAD 0\nbranch refs/heads/main']
        blocks += [f'worktree {self.top / f"{name}.{slug}"}\nHEAD 0\nbranch refs/heads/{b}'
                   for slug, b in self.wts[name]]
        return done('\n\n'.join(blocks + self.extra.get(name, [])) + '\n')

    def run(self, *argv, check=False):
        assert argv[0] == 'gh'
        self.gh.append(argv)
        repo = gh_repo(argv)
        if argv[1] == 'api':  # tangentswarm #453: the PR branch is read through REST
            n = argv[2].rsplit('/', 1)[1]
            if self.limited:
                return subprocess.CompletedProcess([], 1, '', 'GraphQL: API rate limit exceeded')
            b = self.prs.get((repo, n))
            return done(b + '\n') if b else subprocess.CompletedProcess([], 1, '', 'gh: Not Found (HTTP 404)')
        branch = argv[argv.index('--head') + 1]
        rows = [{'number': int(n), 'state': 'OPEN'} for (r, n), b in self.prs.items()
                if r == repo and b == branch]
        return done(__import__('json').dumps(rows))


def gh_repo(argv):
    """owner/repo of a gh call: --repo X, or the repos/X/pulls/N path of `gh api`."""
    if argv[1] == 'api':
        return '/'.join(argv[2].split('/')[1:3])
    return argv[argv.index('--repo') + 1]


def pane(window, path):
    return {'session': 'agents', 'window': window, 'path': str(path), 'pane': '%1'}


# --- the #192 case: a tangentswarm worker that is not in the registry ---

def test_tangentswarm_worker_found_by_branch_slug_not_platform_guess(tmp_path):
    host = FakeHost(tmp_path, {'platform': [('other', 'other')],
                               'tangentswarm': [('treat-michal-s-comment', 'treat-michal-s-comment')]},
                    prs={('tangentcode/tangentswarm', '192'): 'treat-michal-s-comment'})
    sp = make_sp(tmp_path)
    window, wt, branch, row = rr.resolve(host, 'treat-michal-s-comment', sp)
    assert wt == str(tmp_path / 'tangentswarm.treat-michal-s-comment')
    assert (window, branch, row) == ('swarm-192-treat-michal-s-comment', 'treat-michal-s-comment', None)
    # The PR number for the window name came from the worktree's own repo, not platform.
    assert all(gh_repo(a) == 'tangentcode/tangentswarm' for a in host.gh)


def test_tangentswarm_worker_found_by_window_name(tmp_path):
    host = FakeHost(tmp_path, {'platform': [],
                               'tangentswarm': [('treat-michal-s-comment', 'treat-michal-s-comment')]})
    got = rr.resolve(host, 'swarm-192-treat-michal-s-comment', make_sp(tmp_path))
    assert got[:3] == ('swarm-192-treat-michal-s-comment',
                       str(tmp_path / 'tangentswarm.treat-michal-s-comment'), 'treat-michal-s-comment')


def test_bare_pr_number_finds_the_repo_whose_pr_has_a_worktree(tmp_path):
    # platform's #192 has no worktree; tangentswarm's #192 does.
    host = FakeHost(tmp_path, {'platform': [('x', 'x')],
                               'tangentswarm': [('treat-michal-s-comment', 'treat-michal-s-comment')]},
                    prs={('tangentcode/platform', '192'): 'gone-branch',
                         ('tangentcode/tangentswarm', '192'): 'treat-michal-s-comment'})
    window, wt, branch, _ = rr.resolve(host, '#192', make_sp(tmp_path))
    assert (window, wt) == ('swarm-192-treat-michal-s-comment',
                            str(tmp_path / 'tangentswarm.treat-michal-s-comment'))


def test_missing_worker_is_refused_without_a_platform_path(tmp_path):
    host = FakeHost(tmp_path, {'platform': [], 'tangentswarm': []})
    with pytest.raises(Refused) as e:
        rr.resolve(host, 'treat-michal-s-comment', make_sp(tmp_path))
    assert rr.NOT_FOUND in str(e.value)        # flow.no_worker still reads it as "no worktree"
    assert 'platform.' not in str(e.value)
    with pytest.raises(Refused, match=rr.NOT_FOUND):
        rr.resolve(host, '999', make_sp(tmp_path))


# --- tangentswarm #364: every board repo, not only platform ---

def test_methodology_and_minbot_workers_resume_by_repo_key(tmp_path):
    # The same PR number in four repos: each <repo>#<N> key finds its own repo's worktree,
    # and the bare number is refused, never guessed.
    wts = {'platform': [('p', 'p')], 'tangentswarm': [('t', 't')],
           'methodology': [('meth-fix', 'meth-fix')], 'minbot': [('mb-fix', 'mb-fix')]}
    prs = {('tangentcode/platform', '12'): 'p', ('tangentcode/tangentswarm', '12'): 't',
           ('tangentcode/methodology', '12'): 'meth-fix', ('tangentcode/minbot', '12'): 'mb-fix'}
    host, sp = FakeHost(tmp_path, wts, prs=prs), make_sp(tmp_path)
    assert rr.resolve(host, 'methodology#12', sp)[:3] == (
        'meth-12-meth-fix', str(tmp_path / 'methodology.meth-fix'), 'meth-fix')
    assert rr.resolve(host, 'minbot#12', sp)[:3] == ('mb-12-mb-fix', str(tmp_path / 'minbot.mb-fix'), 'mb-fix')
    assert rr.resolve(host, 'tangentcode/minbot#12', sp)[1] == str(tmp_path / 'minbot.mb-fix')
    with pytest.raises(Refused) as e:
        rr.resolve(host, '12', sp)
    assert rr.NOT_FOUND not in str(e.value)


# --- class 4: PR numbers and slugs are not unique across repos ---

def test_same_pr_number_in_two_repos_is_refused_not_guessed(tmp_path):
    host = FakeHost(tmp_path, {'platform': [('mn-thing', 'mn/thing')], 'tangentswarm': [('fix', 'fix')]},
                    prs={('tangentcode/platform', '192'): 'mn/thing', ('tangentcode/tangentswarm', '192'): 'fix'})
    sp = make_sp(tmp_path)
    with pytest.raises(Refused) as e:
        rr.resolve(host, '192', sp)
    assert rr.NOT_FOUND not in str(e.value)    # never read as "start a fresh worker"
    assert rr.resolve(host, 'tangentswarm#192', sp)[1] == str(tmp_path / 'tangentswarm.fix')
    assert rr.resolve(host, 'tangentcode/platform#192', sp)[1] == str(tmp_path / 'platform.mn-thing')


def test_same_slug_in_two_repos_uses_the_window_code_or_refuses(tmp_path):
    host = FakeHost(tmp_path, {'platform': [('fix', 'fix')], 'tangentswarm': [('fix', 'fix')]})
    sp = make_sp(tmp_path)
    assert rr.resolve(host, 'swarm-5-fix', sp)[1] == str(tmp_path / 'tangentswarm.fix')
    assert rr.resolve(host, 'mn-7-fix', sp)[1] == str(tmp_path / 'platform.fix')
    with pytest.raises(Refused, match='more than one repo'):
        rr.resolve(host, 'fix', sp)


def test_live_window_of_another_repo_with_the_same_pr_is_not_picked(tmp_path):
    other = pane('mn-192-mn-thing', tmp_path / 'platform.mn-thing')
    host = FakeHost(tmp_path, {'platform': [('mn-thing', 'mn/thing')], 'tangentswarm': [('fix', 'fix')]},
                    prs={('tangentcode/tangentswarm', '192'): 'fix'}, panes=[other])
    assert rr.resolve(host, 'tangentswarm#192', make_sp(tmp_path))[0] == 'swarm-192-fix'
    mine = pane('swarm-192-fix', tmp_path / 'tangentswarm.fix')
    host._panes = [other, mine]
    assert rr.resolve(host, 'tangentswarm#192', make_sp(tmp_path))[0] == 'swarm-192-fix'


def test_registry_row_wins_and_pr_rows_in_two_repos_are_refused(tmp_path):
    host = FakeHost(tmp_path, {'platform': [], 'tangentswarm': []})
    a = {'window': 'mn-192-a', 'worktree': str(tmp_path / 'platform.a'), 'branch': 'a', 'pr': '192'}
    b = {'window': 'swarm-192-b', 'worktree': str(tmp_path / 'tangentswarm.b'), 'branch': 'b', 'pr': '192'}
    sp = make_sp(tmp_path, [a])
    assert rr.resolve(host, '192', sp)[:3] == ('mn-192-a', a['worktree'], 'a')
    # tangentswarm #873: '#N' is always the PR number, never an alias of one old window
    c = dict(a, window='mn-311-c', pr='311')
    assert rr.resolve(host, '#311', make_sp(tmp_path, [dict(a, window='timeline-track-labels'), c]))[0] == 'mn-311-c'
    sp.rows.append(b)
    with pytest.raises(Refused, match='more than one repo'):
        rr.resolve(host, '192', sp)
    assert rr.resolve(host, 'tangentswarm#192', sp)[1] == b['worktree']
    assert rr.resolve(host, 'swarm-192-b', sp)[1] == b['worktree']   # exact window name still wins


# --- the lookup itself ---

def test_managed_repos_are_main_checkouts_only(tmp_path):
    for d in ('platform/.git', 'tangentswarm/.git', 'notes'):
        (tmp_path / d).mkdir(parents=True)
    (tmp_path / 'platform.fix').mkdir()
    (tmp_path / 'platform.fix' / '.git').write_text('gitdir: x\n')
    assert [p.name for p in rr.managed_repos(tmp_path)] == ['platform', 'tangentswarm']
    assert rr.managed_repos(tmp_path / 'missing') == []


def test_bare_detached_and_prunable_worktrees_are_skipped(tmp_path):
    text = ('worktree /v/r\nbare\n\n'
            'worktree /v/r.a\nHEAD 1\nbranch refs/heads/a\n\n'
            'worktree /v/r.b\nHEAD 2\ndetached\n\n'
            'worktree /v/r.c\nHEAD 3\nbranch refs/heads/c\nprunable gitdir file points to non-existent location\n')
    assert [(w.path, w.branch) for w in rr.parse_porcelain('/v/r', text)] == [('/v/r.a', 'a')]


def test_prunable_worktree_is_not_resumed(tmp_path):
    host = FakeHost(tmp_path, {'platform': [], 'tangentswarm': []},
                    extra={'tangentswarm': ['worktree /x/tangentswarm.gone\nHEAD 0\n'
                                            'branch refs/heads/gone\nprunable gitdir gone']})
    with pytest.raises(Refused, match=rr.NOT_FOUND):
        rr.resolve(host, 'gone', make_sp(tmp_path))


def test_split_repo_key():
    assert rr.split_repo_key('192') == (None, '192')
    assert rr.split_repo_key('tangentswarm#192') == ('tangentswarm', '192')
    assert rr.split_repo_key('tangentcode/tangentswarm#192') == ('tangentcode/tangentswarm', '192')
    assert rr.split_repo_key('a/b/c#1') == (None, None)
    assert rr.split_repo_key('swarm-192-fix') == (None, None)
    assert rr.split_repo_key('x#y') == (None, None)


# --- Codex on #305: a qualified key never lands in another repo ---

def test_window_code_is_enforced_for_a_single_matching_slug(tmp_path):
    # Only tangentswarm has slug fix; mn-192-fix names platform, so it is refused.
    host = FakeHost(tmp_path, {'platform': [], 'tangentswarm': [('fix', 'fix')]})
    sp = make_sp(tmp_path)
    with pytest.raises(Refused, match=rr.NOT_FOUND):
        rr.resolve(host, 'mn-192-fix', sp)
    assert rr.resolve(host, 'swarm-192-fix', sp)[1] == str(tmp_path / 'tangentswarm.fix')
    # A legacy product prefix is not a repo code and does not filter.
    assert rr.resolve(host, 'avo-192-fix', sp)[1] == str(tmp_path / 'tangentswarm.fix')


def test_owner_in_a_qualified_pr_key_must_match_the_origin(tmp_path):
    host = FakeHost(tmp_path, {'platform': [], 'tangentswarm': [('fix', 'fix')]},
                    prs={('tangentcode/tangentswarm', '192'): 'fix'})
    sp = make_sp(tmp_path)
    with pytest.raises(Refused, match=rr.NOT_FOUND):
        rr.resolve(host, 'another-owner/tangentswarm#192', sp)
    assert not any('another-owner' in ' '.join(a) or gh_repo(a) != 'tangentcode/tangentswarm'
                   for a in host.gh)
    assert rr.resolve(host, 'TangentCode/tangentswarm#192', sp)[1] == str(tmp_path / 'tangentswarm.fix')


def test_owner_in_a_qualified_key_filters_registry_rows(tmp_path):
    host = FakeHost(tmp_path, {'platform': [], 'tangentswarm': []})
    row = {'window': 'swarm-192-b', 'worktree': str(tmp_path / 'tangentswarm.b'), 'branch': 'b', 'pr': '192'}
    sp = make_sp(tmp_path, [row])
    assert rr.resolve(host, 'tangentcode/tangentswarm#192', sp)[1] == row['worktree']
    with pytest.raises(Refused, match=rr.NOT_FOUND):
        rr.resolve(host, 'another-owner/tangentswarm#192', sp)
