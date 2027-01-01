"""tangentswarm #1068: open PRs that wait for each other. The matrix: each kind of hold on the parent, on
both boards, and each column of the parent when its hold is dropped. No network."""
import json

import pytest

from tangentswarm import advance as A, alerts, ancestry, blocked as B, board, promoted, waitcycle as W

from pairwise import each
from prgraph import Repo, stacked_1472
from test_blocked import Hub

PTW, TS = 'tangentcode/platform', 'tangentcode/tangentswarm'


class Net(Hub):
    """The fake GitHub of test_blocked with a git history for the PRs of one repo."""

    def __init__(self, repo, git):
        super().__init__()
        self.repo, self.git, self.body, self.graph_fail = repo, git, {}, False

    def gql(self, q, **v):
        if 'pullRequests(states:OPEN' not in q:
            return super().gql(q, **v)
        if self.graph_fail:
            raise RuntimeError('graph boom')
        repo = f"{v['owner']}/{v['name']}"
        nodes = [dict(self.node(repo, n), number=n, body=self.body.get(n, ''), headRefOid=self.git.oid(p['head']),
                      headRefName=p['branch'], baseRefName=p['base'])
                 for n, p in self.git.prs.items() if self.items.get((repo, n), {}).get('state') == 'OPEN']
        return {'repository': {'pullRequests': {'pageInfo': {'hasNextPage': False}, 'nodes': nodes}}}

    def records(self, repo=None, gql=None):
        return [p for p in self.git.records() if (repo or PTW) == self.repo
                and self.items[(self.repo, p['number'])]['state'] == 'OPEN']


class Told:
    def __init__(self, *answers):
        self.calls, self.answers = [], list(answers)

    def __call__(self, key, title, what, **kw):
        self.calls.append((key, title, what))
        return self.answers.pop(0) if self.answers else f'https://github.com/x/y/issues/{len(self.calls)}'


@pytest.fixture
def net(monkeypatch):
    def make(git, repo=PTW, **labels):
        h = Net(repo, git)
        for n in git.prs:
            h.add(repo, n + 5000, kind='Issue', col=board.ACTIVE)
            h.add(repo, n, col=board.AUTO_REVIEW, closes=[(repo, n + 5000)])
        monkeypatch.setattr(A, 'open_pr_commits', h.records)
        monkeypatch.setattr(ancestry, 'read', lambda gql, r, ns: ancestry.REAL_READ(git.line_gql, r, ns))
        return h
    return make


def one_pass(h, told):
    return W.run(gql=h.gql, sh=h.sh, repos=[h.repo], incident=told)


def hold(h, n, by, how):
    """PR n waits for PR by, with a hold of the kind how."""
    if how == 'builds on':
        h.body[n] = f'Builds on #{by}'
        return
    h.items[(h.repo, n)]['labels'].append(B.LABEL)
    if how == 'comment':
        h.comment(h.repo, n, B.hold_body([(h.repo, by)], 'order'))
    elif how == 'link':
        h.block((h.repo, n), (h.repo, by))
    else:  # the live form: a link from issue to issue
        h.items[(h.repo, n + 5000)]['labels'].append(B.LABEL)
        h.block((h.repo, n + 5000), (h.repo, by + 5000))


def carried(h, n):
    recs = A.read_open_prs(h.repo, gql=h.gql)
    return A.carried(n, recs, repo=h.repo)


@pytest.mark.parametrize('repo,how', each([PTW, TS], ['comment', 'link', 'issue link', 'builds on']))
def test_a_direct_cycle_lets_the_parent_go_and_opens_one_incident(net, repo, how):
    """The child carries the commits of its parent, and the parent has a hold of another kind on it."""
    h, told = net(stacked_1472(), repo), Told()
    hold(h, 1334, 1472, how)
    (rec,) = one_pass(h, told)
    assert rec['prs'] == [f'{repo}#1334', f'{repo}#1472'] and not rec['open']  # parent first
    assert {(d['waiter'], d['on']) for d in rec['dropped']} == {(f'{repo}#1334', f'{repo}#1472')}
    assert rec['rest'] == [[f'{repo}#1472', f'{repo}#1334']]
    assert carried(h, 1334) == [] and carried(h, 1472) == [1334]
    ((key, title, what),) = told.calls
    assert f'{repo}#1334@' in key and '#1472' in title
    assert what.count(f'{repo}#1472 waits for {repo}#1334') == 1 and 'Dropped' in what
    one_pass(h, told)
    assert len(told.calls) == 1
    h.git.prs[1334]['head'] = h.git.merge_main(h.git.prs[1334]['head'], 'again', 2)  # a new head, the same cycle
    one_pass(h, told)
    assert len(told.calls) == 1


@pytest.mark.parametrize('how', ['comment', 'link', 'issue link'])
def test_the_sweep_lifts_the_dropped_hold_and_the_cycle_does_not_come_back(net, how):
    h, told, woke = net(stacked_1472()), Told(), []
    hold(h, 1334, 1472, how)
    hold(h, 1472, 1334, 'comment')
    one_pass(h, told)

    def sweep():
        return {(r['repo'], r['n']): r['state'] for r in B.sweep(
            gql=h.gql, sh=h.sh, repos=[PTW], wake=lambda *a: woke.append(a[1]) or 'woke')}
    sweep()
    labels = {n: B.LABEL in h.items[(PTW, n)]['labels'] for n in (1334, 6334, 1472)}
    assert labels == {1334: False, 6334: False, 1472: True} and 1334 in woke
    for _ in range(2):  # the lifted hold is not in the graph now; its drop must stay
        (rec,) = one_pass(h, told)
        assert rec['dropped'] and W.freed(PTW, 1334)
        sweep()
    assert B.LABEL not in h.items[(PTW, 1334)]['labels'] and B.LABEL in h.items[(PTW, 1472)]['labels']
    assert len(told.calls) == 1


def three():
    """A, then B stacked on A, then C stacked on B."""
    r = Repo()
    r.commit('m0')
    a = r.chain(r.start(1, 'm0'), 'a1')
    r.pr(1, a)
    b = r.chain(r.start(2, a), 'b1')
    r.pr(2, b)
    r.pr(3, r.chain(r.start(3, b), 'c1'))
    return r


def test_a_longer_cycle_is_broken_parent_first_with_one_incident(net):
    h, told = net(three()), Told()
    hold(h, 1, 3, 'link')
    (rec,) = one_pass(h, told)
    assert rec['prs'] == [f'{PTW}#1', f'{PTW}#2', f'{PTW}#3'] and not rec['open']
    assert {(d['waiter'], d['on']) for d in rec['dropped']} == {(f'{PTW}#1', f'{PTW}#3')}
    one_pass(h, told)
    assert len(told.calls) == 1


def test_a_chain_is_no_cycle_and_changes_no_hold(net):
    h, told = net(three()), Told()
    hold(h, 3, 2, 'link')
    hold(h, 2, 1, 'comment')
    assert one_pass(h, told) == [] and told.calls == [] and W.drops() == set()
    assert [carried(h, n) for n in (1, 2, 3)] == [[], [1], [1, 2]]
    assert h.calls == []  # nothing was written on GitHub


def unrelated():
    r = Repo()
    r.commit('m0')
    for n in (1, 2):
        r.pr(n, r.chain(r.start(n, 'm0'), f'x{n}'))
    return r


def test_a_cycle_with_no_ancestry_drops_nothing_and_asks_a_person(net):
    h, told = net(unrelated()), Told()
    hold(h, 1, 2, 'link')
    hold(h, 2, 1, 'comment')
    (rec,) = one_pass(h, told)
    assert rec['dropped'] == [] and rec['open'] and 'No hold was dropped' in told.calls[0][2]
    one_pass(h, told)
    assert len(told.calls) == 1


def test_a_failed_incident_keeps_the_drop_and_is_tried_again_with_the_same_key(net):
    h, told = net(stacked_1472()), Told('failed: boom', 'capped')
    hold(h, 1334, 1472, 'link')
    one_pass(h, told)
    assert W.freed(PTW, 1334)
    h.git.prs[1334]['head'] = h.git.merge_main(h.git.prs[1334]['head'], 'again')
    for _ in range(3):
        one_pass(h, told)
    assert len(told.calls) == 3 and len({c[0] for c in told.calls}) == 1


@pytest.mark.parametrize('what', ['the graph read', 'a blocker read'])
def test_a_failed_read_keeps_the_record(net, what):
    h, told = net(stacked_1472()), Told()
    hold(h, 1334, 1472, 'link')
    one_pass(h, told)
    was = W.load()
    if what == 'the graph read':
        h.graph_fail = True
        with pytest.raises(RuntimeError):
            one_pass(h, told)
    else:
        h.dep_fail.add((PTW, 1334))
        one_pass(h, told)
    assert W.load() == was and len(told.calls) == 1


def test_the_drop_ends_when_the_child_closes_or_stops_waiting(net):
    for end in ('close', 'rebase'):
        h, told = net(stacked_1472()), Told()
        hold(h, 1334, 1472, 'link')
        assert one_pass(h, told)
        if end == 'close':
            h.close(PTW, 1472)
        else:
            h.git.pr(1472, h.git.chain(h.git.start(1469, 'm0', 'again'), 'own'))
        assert one_pass(h, told) == [] and W.drops() == set()


def test_the_same_numbers_in_another_repo_are_other_prs(net):
    h, told = net(stacked_1472()), Told()
    hold(h, 1334, 1472, 'link')
    one_pass(h, told)
    assert W.freed(PTW, 1334) and not W.freed(TS, 1334)
    assert B._with_drops(TS, 1334, {(TS, 1472): 'OPEN'}) == {(TS, 1472): 'OPEN'}


def test_a_broken_or_absent_store_drops_nothing():
    assert W.drops() == set()
    W.path().parent.mkdir(parents=True, exist_ok=True)
    W.path().write_text('{"old": 1}')
    assert W.drops() == set() and W.load() == []


# (column of the parent, Codex clean on its head) -> what its lift does
STEP_MATRIX = [
    (board.BLOCKED, True, ['move Auto Review', 'ready']),
    (board.BLOCKED, False, ['move In Progress', 'resume']),
    (board.AUTO_REVIEW, True, ['ready']),
    (board.IN_PROGRESS, True, ['resume']),
    (board.NEEDS_INPUT, True, []),
    (board.READY, True, ['wake']),
    (board.STAGING, True, ['wake']),
    (board.HUMAN_REVIEW, True, ['wake']),
]


@pytest.mark.parametrize('repo,row', each([PTW, TS], STEP_MATRIX))
def test_the_next_step_of_a_freed_parent_matrix(net, repo, row):
    col, clean, want = row
    h, did = net(stacked_1472(), repo), []
    hold(h, 1334, 1472, 'link')
    one_pass(h, Told())
    h.items[(repo, 1334)].update(labels=[], col=col)
    B.next_step(repo, 1334, [(repo, 1472)], None, 'k', gql=h.gql, sh=h.sh,
                move=lambda r, n, kind, card, to, frm: did.append(f'move {to}'),
                resume=lambda *a: did.append('resume') or '', owner=lambda *a: did.append('wake') or '',
                ready=lambda r, n: did.append('ready'), reviewed=lambda *a: clean)
    assert did == want


def test_a_failed_ready_mark_is_tried_again_after_the_move(net):
    h = net(stacked_1472())
    hold(h, 1334, 1472, 'link')
    one_pass(h, Told())
    h.items[(PTW, 1334)].update(labels=[], col=board.BLOCKED)
    marks = []

    def ready(repo, n):
        marks.append(n)
        if len(marks) == 1:
            raise RuntimeError('ready boom')

    def step():
        return B.next_step(PTW, 1334, [(PTW, 1472)], None, 'k', gql=h.gql, sh=h.sh, ready=ready,
                           reviewed=lambda *a: True,
                           move=lambda r, n, kind, card, to, frm: h.items[(r, n)].update(col=to))
    with pytest.raises(RuntimeError):
        step()
    assert 'marked ready' in step() and marks == [1334, 1334]


def test_the_daemon_looks_for_cycles_before_the_full_sweep_and_a_failure_does_not_stop_it():
    did = []

    def cycles(out=None):
        did.append('cycles')
        raise RuntimeError('boom')
    d = promoted.Promoter.__new__(promoted.Promoter)
    d.retry_blocked(now=1e9, sweep=lambda: did.append('sweep') or [], cycles=cycles)
    assert did == ['cycles', 'sweep']
    d.retry_blocked(now=1e9 + 1, sweep=lambda: did.append('sweep') or [], cycles=cycles)
    assert did == ['cycles', 'sweep']


def test_the_real_incident_is_opened_once(net, monkeypatch):
    h, made = net(stacked_1472()), []
    hold(h, 1334, 1472, 'link')
    monkeypatch.setattr(alerts, 'project_add', lambda url, sh, project=None: None)

    def incident(*a, **k):
        return alerts.incident(*a, sh=lambda argv: made.append(argv) or 'https://github.com/x/y/issues/1\n', **k)
    one_pass(h, incident)
    W._save([dict(r, url=None) for r in W.load()])  # the record of the URL was lost
    (rec,) = one_pass(h, incident)
    assert len(made) == 1 and rec['url'] == 'dup' and json.loads(W.path().read_text())
