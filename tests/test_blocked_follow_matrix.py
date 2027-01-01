"""tangentswarm #607: the PR of a held issue waits with it in Blocked, and the sanity check does
not tell a held issue to move to Active. Every GitHub call is a fake: no network."""
import pytest

from tangentswarm import blocked as B, board, sanity
from test_blocked import Hub, Waker

PTW, TS = 'tangentcode/platform', 'tangentcode/tangentswarm'


class Mover:
    """The card move: records it and puts the card in the target column of the fake."""

    def __init__(self, h, fail=0):
        self.h, self.calls, self.fail = h, [], fail

    def __call__(self, repo, n, kind, card, to, frm):
        if self.fail:
            self.fail -= 1
            raise RuntimeError('move boom')
        self.calls.append((repo, n, kind, to, frm))
        self.h.items[(repo, n)]['col'] = to


def world(repo=TS, col=board.IN_PROGRESS, issue_labels=('blocked',), pr_labels=(), comments=()):
    """platform #928 / #120 as it was: the issue held in Backlog, its PR in a flow column."""
    h = Hub().add(repo, 928, kind='Issue', labels=issue_labels, col=board.BACKLOG)
    h.add(repo, 120, kind='PullRequest', labels=pr_labels, col=col, closes=[(repo, 928)], comments=comments)
    return h


def follows(h, bodies_of=(TS, 120)):
    return [b for b in h.bodies(*bodies_of) if B.FOLLOW_MARK in b]


@pytest.fixture
def mover(monkeypatch):
    holder = {}

    def make(h, fail=0):
        m = Mover(h, fail)
        monkeypatch.setattr(B, '_move', m)
        holder['m'] = m
        return m
    return make


# -- the follow: each flow column, both boards ----------------------------------------------------

# (repo, PR column, moved to Blocked?)
STATE_MATRIX = [(repo, col, col != board.NEEDS_INPUT)
                for repo in (PTW, TS)
                for col in (board.IN_PROGRESS, board.AUTO_REVIEW, board.MERGE_QUEUE, board.NEEDS_INPUT, board.READY,
                            board.STAGING, board.HUMAN_REVIEW)]  # #741: Merge Queue


@pytest.mark.parametrize('repo,col,moves', STATE_MATRIX)
def test_a_held_issue_holds_its_flow_pr_in_blocked(repo, col, moves, mover):
    h = world(repo, col)
    m = mover(h)
    rs = B.sweep(gql=h.gql, sh=h.sh, repos=[repo], wake=Waker())
    it = h.items[(repo, 120)]
    if moves:
        assert m.calls == [(repo, 120, 'pr', board.BLOCKED, col)]
        assert it['col'] == board.BLOCKED and 'blocked' in it['labels']
        assert len(follows(h, (repo, 120))) == 1 and f'{repo}#928' in follows(h, (repo, 120))[0]
        assert [(r['repo'], r['n'], r['state']) for r in rs if r['state'] == 'followed'] == [(repo, 120, 'followed')]
    else:  # Needs Input: the PR waits for an answer to its worker's question
        assert m.calls == [] and it['col'] == col and it['labels'] == [] and not follows(h, (repo, 120))


@pytest.mark.parametrize('col', [board.DONE, board.CANCELED, None])
def test_a_pr_outside_the_flow_columns_is_left_alone(col, mover):
    h = world(col=col)
    m = mover(h)
    B.sweep(gql=h.gql, sh=h.sh, repos=[TS], wake=Waker())
    assert m.calls == [] and h.items[(TS, 120)]['labels'] == [] and not follows(h)


def test_on_a_board_without_a_blocked_column_the_pr_stays_where_it_is(monkeypatch, mover):
    b = board.for_repo(TS)
    monkeypatch.setattr(b, 'option', {k: v for k, v in b.option.items() if k != board.BLOCKED})
    h = world()
    m = mover(h)
    B.sweep(gql=h.gql, sh=h.sh, repos=[TS], wake=Waker())
    assert m.calls == [] and h.items[(TS, 120)]['labels'] == [] and not follows(h)


def test_a_second_sweep_does_nothing_more(mover):
    h = world()
    m = mover(h)
    B.sweep(gql=h.gql, sh=h.sh, repos=[TS], wake=Waker())
    n_calls = len(h.calls)
    rs = B.sweep(gql=h.gql, sh=h.sh, repos=[TS], wake=Waker())
    assert len(m.calls) == 1 and len(h.calls) == n_calls and len(follows(h)) == 1
    assert not [r for r in rs if r['state'] in ('followed', 'unfollowed', 'error')]


def test_an_unheld_issue_moves_no_pr(mover):
    h = world(issue_labels=())
    m = mover(h)
    B.sweep(gql=h.gql, sh=h.sh, repos=[TS], wake=Waker())
    assert m.calls == [] and h.items[(TS, 120)]['labels'] == []


# class 4: the same issue number in another repo is not the held issue
def test_a_held_issue_of_the_same_number_in_another_repo_holds_no_pr(mover):
    h = world()
    h.items[(TS, 928)]['labels'] = []
    h.add(PTW, 928, kind='Issue', labels=['blocked'], col=board.BACKLOG)
    m = mover(h)
    B.sweep(gql=h.gql, sh=h.sh, repos=[PTW, TS], wake=Waker())
    assert m.calls == [] and h.items[(TS, 120)]['labels'] == []


# class 1: the issue label comes off between the search and the PR's fresh read
def test_a_label_taken_off_the_issue_before_the_pr_read_moves_nothing(mover):
    h = world()
    h.before[(TS, 120)] = lambda: h.items[(TS, 928)].update(labels=[])
    m = mover(h)
    B.follow(gql=h.gql, sh=h.sh, repos=[TS], wake=Waker())
    assert m.calls == [] and h.items[(TS, 120)]['labels'] == [] and not follows(h)


# class 1: the PR left the flow (a person moved it) before the fresh read
def test_a_pr_moved_out_of_the_flow_before_the_read_is_left_alone(mover):
    h = world()
    h.before[(TS, 120)] = lambda: h.items[(TS, 120)].update(col=board.CANCELED)
    m = mover(h)
    B.follow(gql=h.gql, sh=h.sh, repos=[TS], wake=Waker())
    assert m.calls == [] and h.items[(TS, 120)]['labels'] == []


# class 3: a failed move is an error, and the next pass moves the card without a second comment
def test_a_failed_move_is_an_error_and_the_next_pass_moves_it_once(mover):
    h = world()
    m = mover(h, fail=1)
    rs = B.follow(gql=h.gql, sh=h.sh, repos=[TS], wake=Waker())
    assert [r['state'] for r in rs] == ['error'] and h.items[(TS, 120)]['col'] == board.IN_PROGRESS
    rs = B.follow(gql=h.gql, sh=h.sh, repos=[TS], wake=Waker())
    assert [r['state'] for r in rs] == ['followed'] and h.items[(TS, 120)]['col'] == board.BLOCKED
    assert len(m.calls) == 1 and len(follows(h)) == 1


# class 3: a label that does not stick is an error, and no move is made
def test_a_label_that_does_not_stick_is_an_error_and_no_move(mover):
    h = world()
    real = h.sh

    def sh(argv):
        if argv[3:4] == ['POST'] and argv[4].endswith('/labels'):
            h.calls.append(argv)
            return ''  # the call returns, but the label is not on it
        return real(argv)
    m = mover(h)
    rs = B.follow(gql=h.gql, sh=sh, repos=[TS], wake=Waker())
    assert [r['state'] for r in rs] == ['error'] and m.calls == []


def test_a_failed_search_is_one_error_row():
    def gql(query, **v):
        raise RuntimeError('search boom')
    rs = B.follow(gql=gql, sh=lambda a: '', repos=[TS])
    assert [r['state'] for r in rs] == ['error']


# -- the lift: the issue label comes off ----------------------------------------------------------

def held_world(mover, **kw):
    h = world(**kw)
    mover(h)
    B.sweep(gql=h.gql, sh=h.sh, repos=[TS], wake=Waker())
    assert h.items[(TS, 120)]['col'] == board.BLOCKED
    return h


def test_removing_the_issue_label_returns_the_pr_to_the_normal_flow(mover):
    h = held_world(mover)
    h.items[(TS, 928)]['labels'] = []
    m = mover(h)
    resumed = []

    def wake(repo, n, blockers, head, key):
        return B.next_step(repo, n, blockers, head, key, gql=h.gql, move=m, sh=h.sh,
                           resume=lambda *a: resumed.append(a[:2]) or 'resumed')
    rs = B.sweep(gql=h.gql, sh=h.sh, repos=[TS], wake=wake)
    it = h.items[(TS, 120)]
    assert it['labels'] == [] and it['col'] == board.IN_PROGRESS and resumed == [(TS, 120)]
    assert m.calls == [(TS, 120, 'pr', board.IN_PROGRESS, board.BLOCKED)]
    assert [(r['n'], r['state']) for r in rs if r['state'] == 'unfollowed'] == [(120, 'unfollowed')]
    assert sum(B.FOLLOW_LIFT_MARK in b for b in h.bodies(TS, 120)) == 1
    assert not list(B.wake_dir().glob('*.json'))
    # the issue stays in Backlog for the pull; the sanity check sees no finding on it now that
    # the PR is in the flow again (the issue goes to Active by the normal flow)
    assert h.items[(TS, 928)]['col'] == board.BACKLOG


# class 5: a second pass after the lift (or a duplicate) wakes nothing more
def test_the_lift_runs_once(mover):
    h = held_world(mover)
    h.items[(TS, 928)]['labels'] = []
    w = Waker(h)
    B.sweep(gql=h.gql, sh=h.sh, repos=[TS], wake=w)
    B.sweep(gql=h.gql, sh=h.sh, repos=[TS], wake=w)
    assert len(w.calls) == 1 and sum(B.FOLLOW_LIFT_MARK in b for b in h.bodies(TS, 120)) == 1


# class 1: the label goes back on the issue between the search and the PR's fresh read
def test_a_label_put_back_on_the_issue_before_the_read_keeps_the_hold(mover):
    h = held_world(mover)
    h.items[(TS, 928)]['labels'] = []
    h.before[(TS, 120)] = lambda: h.items[(TS, 928)].update(labels=['blocked'])
    w = Waker()
    B.follow(gql=h.gql, sh=h.sh, repos=[TS], wake=w)
    assert w.calls == [] and 'blocked' in h.items[(TS, 120)]['labels']


# the follow lift never lifts a hold that is not its own
def test_a_pr_with_its_own_hold_comment_is_not_lifted_by_the_follow(mover):
    h = Hub().add(TS, 203).add(TS, 928, kind='Issue', col=board.BACKLOG)
    h.add(TS, 120, labels=['blocked'], col=board.BLOCKED, closes=[(TS, 928)],
          comments=[B.follow_body([(TS, 928)]), B.hold_body([(TS, 203)], 'CI gate')])
    w = Waker()
    B.follow(gql=h.gql, sh=h.sh, repos=[TS], wake=w)
    assert w.calls == [] and 'blocked' in h.items[(TS, 120)]['labels']


def test_a_pr_with_an_open_native_blocker_of_its_own_stays_held(mover):
    h = held_world(mover)
    h.add(TS, 203)
    h.block((TS, 120), (TS, 203))
    h.items[(TS, 928)]['labels'] = []
    w = Waker()
    rs = B.follow(gql=h.gql, sh=h.sh, repos=[TS], wake=w)
    assert w.calls == [] and 'blocked' in h.items[(TS, 120)]['labels'] and rs == []


def test_a_labeled_pr_gets_no_follow_comment_but_is_moved(mover):
    """A PR with its own hold keeps its own lift: the follow only moves it to Blocked."""
    h = world(pr_labels=('blocked',), comments=[B.hold_body([(TS, 203)], 'CI gate')])
    h.add(TS, 203)
    m = mover(h)
    B.follow(gql=h.gql, sh=h.sh, repos=[TS], wake=Waker())
    assert m.calls == [(TS, 120, 'pr', board.BLOCKED, board.IN_PROGRESS)] and not follows(h)


# class 3: a failed label removal keeps the wake for the next pass, which lifts it once
def test_a_failed_label_removal_is_no_lift_and_the_next_pass_finishes_it(mover):
    h = held_world(mover)
    h.items[(TS, 928)]['labels'] = []
    real, left = h.sh, [1]

    def sh(argv):
        if argv[3:4] == ['DELETE'] and left[0]:
            left[0] -= 1
            raise RuntimeError('502')
        return real(argv)
    w = Waker(h)
    rs = B.follow(gql=h.gql, sh=sh, repos=[TS], wake=w)
    assert [r['state'] for r in rs] == ['error'] and w.calls == [] and 'blocked' in h.items[(TS, 120)]['labels']
    B.sweep(gql=h.gql, sh=sh, repos=[TS], wake=w)
    assert len(w.calls) == 1 and h.items[(TS, 120)]['labels'] == []
    assert sum(B.FOLLOW_LIFT_MARK in b for b in h.bodies(TS, 120)) == 1


def test_a_hand_removal_from_an_issue_pokes_a_full_sweep():
    h = Hub().add(TS, 928, kind='Issue', col=board.BACKLOG)
    B.take_pokes()
    B.unlabeled(TS, 928, 'st1', gql=h.gql, wake=Waker())
    assert B.ALL in B.take_pokes()


def test_the_follow_comment_is_no_blocked_by_hold():
    body = B.follow_body([(TS, 928)])
    assert B.blockers_in(body) == [] and B.hold_state([{'body': body}])[1] is None
    assert B.follow_state([{'id': 'C1', 'body': body}]) == ({'id': 'C1', 'body': body}, False)


# -- the sanity check (tangentswarm #607) -----------------------------------------------------------

def _pr(n, col, closes, repo, b, labels=()):
    return dict(board=b, kind='pr', repo=repo, n=n, col=col, draft=col in sanity.DRAFT_COLS,
                branch=f'b{n}', labels=set(labels), closes=[(i, set(lab)) for i, lab in closes])


def _issue(n, col, labels, repo, b):
    return dict(board=b, kind='issue', repo=repo, n=n, col=col, draft=False, branch=None,
                labels=set(labels), closes=[])


def _claude(n, repo):
    return dict(pid=n, cwd=f'/w/{n}', root=f'/w/{n}', repo=repo, branch=f'b{n}')


# (issue column, issue labels, PR column, PR labels, expected rules)
SANITY_MATRIX = [
    (board.BACKLOG, ('blocked',), board.IN_PROGRESS, (), []),
    (board.BACKLOG, ('blocked',), board.READY, (), []),
    (board.TRIAGE, ('blocked',), board.AUTO_REVIEW, (), []),
    (board.BACKLOG, ('blocked',), board.BLOCKED, ('blocked',), []),
    (board.BACKLOG, (), board.IN_PROGRESS, (), [('issue-not-active', 928)]),
    (board.BACKLOG, (), board.READY, (), [('issue-not-active', 928)]),
    (board.ACTIVE, (), board.IN_PROGRESS, (), []),
]


@pytest.mark.parametrize('b,repo', [(4, PTW), (6, TS)])
@pytest.mark.parametrize('icol,ilabels,pcol,plabels,want', SANITY_MATRIX)
def test_the_sanity_check_knows_the_hold(b, repo, icol, ilabels, pcol, plabels, want):
    cards = [_issue(928, icol, ilabels, repo, b), _pr(120, pcol, [(928, ilabels)], repo, b, plabels)]
    got = sanity.check(cards, [_claude(120, repo)])
    assert sorted((f['rule'], f['n']) for f in got) == want


def test_a_held_issue_with_two_flow_prs_has_no_flow_pr_finding():
    cards = [_issue(928, board.BACKLOG, ['blocked'], PTW, 4),
             _pr(120, board.IN_PROGRESS, [(928, ['blocked'])], PTW, 4),
             _pr(121, board.READY, [(928, ['blocked'])], PTW, 4)]
    got = sanity.check(cards, [_claude(120, PTW)])
    assert got == []


# class 5: a second hold of the same PR gets its own follow comment, so its lift has its own key
def test_a_second_hold_after_a_lift_gets_its_own_comment_and_lift(mover):
    h = held_world(mover)
    h.items[(TS, 928)]['labels'] = []
    w = Waker(h)
    B.sweep(gql=h.gql, sh=h.sh, repos=[TS], wake=w)
    h.items[(TS, 120)]['col'] = board.IN_PROGRESS
    h.items[(TS, 928)]['labels'] = ['blocked']
    B.sweep(gql=h.gql, sh=h.sh, repos=[TS], wake=w)
    assert len(follows(h)) == 2 and h.items[(TS, 120)]['col'] == board.BLOCKED
    h.items[(TS, 928)]['labels'] = []
    B.sweep(gql=h.gql, sh=h.sh, repos=[TS], wake=w)
    assert len(w.calls) == 2 and w.calls[0][3] != w.calls[1][3] and h.items[(TS, 120)]['labels'] == []


# -- Codex on PR #609: the hold can come back while the lift runs (class 1 and 5) -----------------

def _on(h, match, change):
    """An sh that makes change() once, right before the first call that match(argv) names."""
    real, left = h.sh, [1]

    def sh(argv):
        if left[0] and match(argv):
            left[0] -= 1
            change()
        return real(argv)
    return sh


def _lift_comment(argv):
    return argv[3:4] == ['POST'] and argv[4].endswith('/comments') and B.FOLLOW_LIFT_MARK in argv[-1]


def _delete(argv):
    return argv[3:4] == ['DELETE']


def _relabel(h):
    return lambda: h.items[(TS, 928)].update(labels=['blocked'])


def _own_hold(h):
    return lambda: h.comment(TS, 120, B.hold_body([(TS, 203)], 'CI gate'))


def _own_native(h):
    return lambda: h.block((TS, 120), (TS, 203))


@pytest.mark.parametrize('when', [_lift_comment, _delete])
@pytest.mark.parametrize('change', [_relabel, _own_hold, _own_native])
def test_a_hold_that_comes_back_during_the_lift_keeps_the_label_and_wakes_nothing(when, change, mover):
    h = held_world(mover)
    h.add(TS, 203)
    h.items[(TS, 928)]['labels'] = []
    w = Waker()
    rs = B.follow(gql=h.gql, sh=_on(h, when, change(h)), repos=[TS], wake=w)
    assert w.calls == [] and 'blocked' in h.items[(TS, 120)]['labels'] and rs == []
    assert not list(B.wake_dir().glob('*.json'))
    B.sweep(gql=h.gql, sh=h.sh, repos=[TS], wake=w)  # the next pass: still held, still no wake
    assert w.calls == [] and 'blocked' in h.items[(TS, 120)]['labels']


def test_the_lift_goes_on_when_nothing_changed_after_a_retry(mover):
    """The same lift, tried again after a hold that came and went, still lifts once."""
    h = held_world(mover)
    h.items[(TS, 928)]['labels'] = []
    w = Waker()
    B.follow(gql=h.gql, sh=_on(h, _delete, _relabel(h)), repos=[TS], wake=w)
    assert w.calls == []
    h.items[(TS, 928)]['labels'] = []
    B.follow(gql=h.gql, sh=h.sh, repos=[TS], wake=w)
    assert len(w.calls) == 1 and h.items[(TS, 120)]['labels'] == []
    assert sum(B.FOLLOW_LIFT_MARK in b for b in h.bodies(TS, 120)) == 1


# the neighbor in the follow: the issue loses the label while the PR is being labeled
def test_an_issue_unheld_during_the_follow_gets_no_move_and_the_next_pass_lifts_the_label(mover):
    h = world()
    m = mover(h)
    label = lambda argv: argv[3:4] == ['POST'] and argv[4].endswith('/labels')  # noqa: E731
    B.follow(gql=h.gql, sh=_on(h, label, lambda: h.items[(TS, 928)].update(labels=[])), repos=[TS], wake=Waker())
    assert m.calls == [] and h.items[(TS, 120)]['col'] == board.IN_PROGRESS
    w = Waker()
    B.follow(gql=h.gql, sh=h.sh, repos=[TS], wake=w)
    assert h.items[(TS, 120)]['labels'] == [] and len(w.calls) == 1


# -- tangentswarm #680: a held issue's PR already in Blocked without the label ----------------------

# (repo, issue labels, PR labels, PR comments, label added?, follow comments after)
IN_BLOCKED_MATRIX = [(repo, il, pl, cm, add, nf)
                     for repo in (PTW, TS)
                     for il, pl, cm, add, nf in [
                         (('blocked',), (), (), True, 1),                    # moved there from Needs Input
                         ((), (), (), False, 0),                             # its issue is not held
                         (('blocked',), ('blocked',), (), False, 0),         # it has the label already
                         (('blocked',), (), (B.follow_body([(TS, 928)]),), True, 1),  # an old follow comment, no label
                     ]]


@pytest.mark.parametrize('repo,ilabels,plabels,comments,adds,n_follow', IN_BLOCKED_MATRIX)
def test_a_held_issues_pr_in_blocked_gets_the_label_and_no_move(repo, ilabels, plabels, comments, adds, n_follow,
                                                                mover):
    h = world(repo, board.BLOCKED, issue_labels=ilabels, pr_labels=plabels, comments=comments)
    m = mover(h)
    rs = B.sweep(gql=h.gql, sh=h.sh, repos=[repo], wake=Waker())
    it = h.items[(repo, 120)]
    assert m.calls == [] and it['col'] == board.BLOCKED
    assert ('blocked' in it['labels']) == (adds or 'blocked' in plabels)
    assert len(follows(h, (repo, 120))) == n_follow
    got = [(r['repo'], r['n'], r['state']) for r in rs if r['state'] in ('followed', 'error')]
    assert got == ([(repo, 120, 'followed')] if adds else [])


def test_a_pr_in_blocked_then_counts_for_its_active_issue(mover):
    """platform #1064 / #1081: the issue in Active with the label, its PR moved from Needs Input to
    Blocked with no label. Before the pass active-pr-count reports the issue; after it, nothing."""
    h = world(PTW, board.BLOCKED)
    h.items[(PTW, 928)]['col'] = board.ACTIVE
    mover(h)

    def cards():
        pr = h.items[(PTW, 120)]
        return [_issue(928, board.ACTIVE, ['blocked'], PTW, 4),
                _pr(120, pr['col'], [(928, ['blocked'])], PTW, 4, pr['labels'])]
    assert [f['rule'] for f in sanity.check(cards(), [_claude(120, PTW)])] == ['active-pr-count']
    B.follow(gql=h.gql, sh=h.sh, repos=[PTW], wake=Waker())
    assert sanity.check(cards(), [_claude(120, PTW)]) == []


# class 1: the issue label comes off between the search and the PR's fresh read
def test_a_pr_in_blocked_whose_issue_lost_the_label_before_the_read_is_left_alone(mover):
    h = world(col=board.BLOCKED)
    h.before[(TS, 120)] = lambda: h.items[(TS, 928)].update(labels=[])
    mover(h)
    B.follow(gql=h.gql, sh=h.sh, repos=[TS], wake=Waker())
    assert h.items[(TS, 120)]['labels'] == [] and not follows(h)


# class 3: a label that does not stick is an error, and the next pass adds it with no second comment
def test_a_failed_label_in_blocked_is_an_error_and_the_next_pass_finishes_it(mover):
    h = world(col=board.BLOCKED)
    mover(h)
    real = h.sh

    def no_label(argv):
        if argv[-1] == 'labels[]=blocked':
            return ''
        return real(argv)
    rs = B.follow(gql=h.gql, sh=no_label, repos=[TS], wake=Waker())
    assert [r['state'] for r in rs] == ['error'] and h.items[(TS, 120)]['labels'] == []
    rs = B.follow(gql=h.gql, sh=h.sh, repos=[TS], wake=Waker())
    assert [r['state'] for r in rs] == ['followed'] and 'blocked' in h.items[(TS, 120)]['labels']
    assert len(follows(h)) == 1


# the hold then lifts with the issue, as for a PR the follow moved
def test_a_pr_labeled_in_blocked_is_lifted_with_its_issue(mover):
    h = world(col=board.BLOCKED)
    mover(h)
    B.follow(gql=h.gql, sh=h.sh, repos=[TS], wake=Waker())
    h.items[(TS, 928)]['labels'] = []
    rs = B.follow(gql=h.gql, sh=h.sh, repos=[TS], wake=Waker())
    assert [r['state'] for r in rs] == ['unfollowed'] and h.items[(TS, 120)]['labels'] == []


# -- tangentswarm #1052: the follow lift uses the same full set of blockers as the check ------------------

def _by(how, h):
    line = B.hold_body([(PTW, 203)], 'order')
    if how == 'own native':
        h.block((TS, 120), (PTW, 203))
    elif how == 'issue native':
        h.block((TS, 928), (PTW, 203))
    elif how == 'own comment':  # older than the follow comment, so the follow hold is still the latest
        h.items[(TS, 120)]['comments'].insert(0, {'id': 'C0', 'body': line, 'createdAt': '0'})
    else:
        h.comment(TS, 928, line)


@pytest.mark.parametrize('how', ['own native', 'own comment', 'issue native', 'issue comment'])
@pytest.mark.parametrize('when', ['before', _lift_comment, _delete])
def test_the_follow_keeps_a_pr_that_still_has_an_open_blocker(how, when, mover):
    h = held_world(mover)
    h.add(PTW, 203, kind='Issue')
    h.items[(TS, 928)]['labels'] = []
    sh = h.sh
    if when == 'before':
        _by(how, h)
    else:
        sh = _on(h, when, lambda: _by(how, h))
    w = Waker(h)
    B.follow(gql=h.gql, sh=sh, repos=[TS], wake=w)
    B.follow(gql=h.gql, sh=h.sh, repos=[TS], wake=w)
    it = h.items[(TS, 120)]
    assert w.calls == [] and 'blocked' in it['labels'] and it['col'] == board.BLOCKED
    h.close(PTW, 203)
    B.sweep(gql=h.gql, sh=h.sh, repos=[TS], wake=w)
    assert len(w.calls) == 1 and it['labels'] == [] and it['col'] == board.IN_PROGRESS


def test_a_failed_read_keeps_the_follow_hold(mover):
    h = held_world(mover)
    h.items[(TS, 928)]['labels'] = []
    h.dep_fail.add((TS, 928))
    w = Waker(h)
    rs = B.follow(gql=h.gql, sh=h.sh, repos=[TS], wake=w)
    assert [r['state'] for r in rs] == ['error'] and w.calls == [] and 'blocked' in h.items[(TS, 120)]['labels']


# -- Codex on PR #1057: a follow lift ends the PR's own blockers that it checked ---------------------------

def own_then_follow(mover):
    """A PR with an own hold on #203, then the follow hold of its issue."""
    h = world(comments=[B.hold_body([(PTW, 203)], 'order')]).add(PTW, 203, kind='Issue').add(PTW, 204, kind='Issue')
    mover(h)
    B.follow(gql=h.gql, sh=h.sh, repos=[TS], wake=Waker(h))
    assert len(follows(h)) == 1
    h.close(PTW, 203)
    h.items[(TS, 928)]['labels'] = []
    return h


def later_hold(h):
    """#203 is open again, and the PR gets a new hold on #204 only. Returns the state once #204 closed."""
    h.items[(PTW, 203)]['state'] = 'OPEN'
    h.comment(TS, 120, B.hold_body([(PTW, 204)], 'new order'))
    B._label(h.sh, TS, 120)
    assert B.check(TS, 120, gql=h.gql, sh=h.sh, wake=Waker(h))['state'] == 'held'
    h.close(PTW, 204)
    return B.check(TS, 120, gql=h.gql, sh=h.sh, wake=Waker(h))['state']


def unfollow(h, sh=None):
    return B.unfollow_pr(TS, 120, gql=h.gql, sh=sh or h.sh, wake=Waker(h))['state']


def test_a_follow_lift_ends_the_own_blockers_of_the_pr(mover):
    h = own_then_follow(mover)
    assert unfollow(h) == 'unfollowed' and f'{PTW}#203 is closed' in h.bodies(TS, 120)[-1]
    assert later_hold(h) == 'lifted'


def test_a_failed_removal_of_a_follow_lift_ends_no_blocker(mover):
    h = own_then_follow(mover)
    real = h.sh

    def sh(argv):
        if _delete(argv):
            raise RuntimeError('502')
        return real(argv)
    assert unfollow(h, sh) == 'error'
    h.items[(PTW, 203)]['state'] = 'OPEN'
    assert unfollow(h) == 'skip' and 'blocked' in h.items[(TS, 120)]['labels']
    h.close(PTW, 203)
    assert unfollow(h) == 'unfollowed' and sum(B.FOLLOW_LIFT_MARK in b for b in h.bodies(TS, 120)) == 1


def test_an_older_follow_lift_comment_that_names_no_blocker_is_said_again(mover):
    h = own_then_follow(mover)
    fid = B.follow_state(h.items[(TS, 120)]['comments'])[0]['id']
    h.comment(TS, 120, B.follow_lift_body(fid))  # the removal after it failed
    assert unfollow(h) == 'unfollowed' and sum(B.FOLLOW_LIFT_MARK in b for b in h.bodies(TS, 120)) == 2
    assert later_hold(h) == 'lifted'


@pytest.mark.parametrize('line', ['Blocked by: #204', 'Blocked by: the vendor account'])
def test_each_form_of_an_own_hold_ends_the_follow_hold(line, mover):
    """read_hold counts these lines on a PR, so the follow must not lift over them."""
    h = own_then_follow(mover)
    h.comment(TS, 120, line)
    assert B.follow_state(h.items[(TS, 120)]['comments']) == (None, False)
    assert unfollow(h) == 'skip' and 'blocked' in h.items[(TS, 120)]['labels']
