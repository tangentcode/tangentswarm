"""tangentswarm #847: no PR stays in Blocked without the `blocked` label. The sweep holds it the
right way when a blocker is open, and else returns it to In Progress (platform #1042, #1072 and
#1191, methodology #425). Every GitHub call is a fake: no network."""
import sys
import time
from datetime import datetime, timezone

import pytest

from tangentswarm import blocked as B, board, boards, sanity
from test_blocked import Hub, Waker
from test_blocked_follow_matrix import PTW, TS, Mover, _claude, _issue, _pr, follows

NOW = None  # the time each test starts (fresh_board): B.sweep takes the real time


def at(age):
    """GitHub's time text of `age` s before NOW."""
    return datetime.fromtimestamp(NOW - age, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


@pytest.fixture(autouse=True)
def fresh_board(monkeypatch):
    monkeypatch.setattr(boards, 'SNAP_TTL', 0)  # each pass reads the fake board
    monkeypatch.setattr(sys.modules[__name__], 'NOW', time.time())  # never at import (#1002)


def world(repo=TS, col=board.BLOCKED, issue_labels=(), pr_labels=(), comments=(), age=None, icol=board.ACTIVE):
    """platform #1041 / #1042 as they were: the issue in Active, its draft PR moved to Blocked."""
    h = Hub().add(repo, 928, kind='Issue', labels=issue_labels, col=icol)
    h.add(repo, 120, labels=pr_labels, col=col, closes=[(repo, 928)], comments=comments)
    h.add(repo, 203, kind='Issue', col=board.BACKLOG).add(repo, 204, kind='Issue', state='CLOSED', col=board.DONE)
    h.items[(repo, 120)]['since'] = at(B.UNHELD_GRACE + 1 if age is None else age)
    return h


class Flow:
    """The real next step with a fake card move and a fake worker resume."""

    def __init__(self, h, move_fail=0, resume_fail=0, sh=None):
        self.sh = sh or h.sh
        self.h, self.move, self.resumed, self.resume_fail = h, Mover(h, move_fail), [], resume_fail

    def resume(self, repo, n, item, why, key):
        if self.resume_fail:
            self.resume_fail -= 1
            raise RuntimeError('resume boom')
        self.resumed.append((repo, n))
        return 'resumed'

    def __call__(self, repo, n, blockers, head, key):
        return B.next_step(repo, n, blockers, head, key, gql=self.h.gql, move=self.move, resume=self.resume, sh=self.sh,
                           owner=lambda *a: pytest.fail('a merge wake'))


def unheld(h, wake, repos=(PTW, TS)):
    return B.unheld(gql=h.gql, sh=h.sh, repos=list(repos), wake=wake, now=NOW)


def states(rs):
    return [(r['repo'], r['n'], r['state']) for r in rs]


def native_issue(h, repo):
    h.block((repo, 928), (repo, 203))


def native_closed(h, repo):  # platform #1054: its blocked-by link was to a closed issue
    h.block((repo, 928), (repo, 204))


def native_pr(h, repo):
    h.block((repo, 120), (repo, 203))


def said_open(h, repo):
    h.comment(repo, 120, B.hold_body([(repo, 203)], 'CI gate'))


def said_closed(h, repo):
    h.comment(repo, 120, B.hold_body([(repo, 204)], 'CI gate'))


def said_lifted(h, repo):
    said_open(h, repo)
    h.comment(repo, 120, B.lift_body([(repo, 203)], {(repo, 203): 'CLOSED'}))


def held_issue(h, repo):
    h.items[(repo, 928)]['labels'].append('blocked')


def closed_held_issue(h, repo):  # nothing lifts the label of a closed issue
    h.items[(repo, 928)].update(state='CLOSED', labels=['blocked'])


def labeled(h, repo):
    h.items[(repo, 120)]['labels'].append('blocked')


def nothing(h, repo):
    pass


# (what holds it, the outcome)
HOLDS = [(nothing, 'returned'), (native_closed, 'returned'), (said_closed, 'returned'), (said_lifted, 'returned'),
         (closed_held_issue, 'returned'), (native_issue, 'followed'), (native_pr, 'followed'),
         (said_open, 'followed'), (held_issue, 'followed'), (labeled, None)]


@pytest.mark.parametrize('repo', [PTW, TS])
@pytest.mark.parametrize('holds,want', HOLDS)
def test_a_pr_in_blocked_is_held_with_the_label_or_goes_back_to_the_flow(repo, holds, want):
    h = world(repo)
    holds(h, repo)
    w = Flow(h)
    rs = unheld(h, w)
    pr, issue = h.items[(repo, 120)], h.items[(repo, 928)]
    assert states(rs) == ([(repo, 120, want)] if want else [])
    if want == 'returned':
        assert pr['col'] == board.IN_PROGRESS and pr['labels'] == [] and w.resumed == [(repo, 120)]
        assert w.move.calls == [(repo, 120, 'pr', board.IN_PROGRESS, board.BLOCKED)]
    else:
        assert pr['col'] == board.BLOCKED and pr['labels'] == ['blocked'] and w.move.calls == w.resumed == []
    if want == 'followed':  # the label rules of #590: the issue has the label and an open link
        assert issue['labels'] == ['blocked'] and len(follows(h, (repo, 120))) == 1
        assert holds is held_issue or (repo, 203) in h.deps[(repo, 928)] + h.deps.get((repo, 120), [])
    assert not list(B.wake_dir().glob('*.json'))
    n = len(h.calls)  # a second pass does nothing more
    assert unheld(h, w) == [] and len(h.calls) == n and len(w.move.calls) <= 1 and len(w.resumed) <= 1


@pytest.mark.parametrize('repo', [PTW, TS])
@pytest.mark.parametrize('col', [board.IN_PROGRESS, board.AUTO_REVIEW, board.MERGE_QUEUE, board.NEEDS_INPUT, board.READY,
                                 board.STAGING, board.HUMAN_REVIEW, board.DONE, board.CANCELED, None])
def test_a_pr_in_any_other_column_is_left_alone(repo, col):
    h = world(repo, col)
    w = Flow(h)
    assert unheld(h, w) == [] and w.move.calls == w.resumed == h.calls == []


@pytest.mark.parametrize('b,repo', [(4, PTW), (6, TS)])
def test_needs_input_to_blocked_with_no_label_opens_no_active_pr_count_incident(b, repo):
    """The incident of methodology #425: the finding is there after the move and gone after one
    full sweep, and the move and one sweep fit in the sanity check's grace."""
    h = world(repo, board.NEEDS_INPUT)

    def rules():
        pr = h.items[(repo, 120)]
        cards = [_issue(928, h.items[(repo, 928)]['col'], h.items[(repo, 928)]['labels'], repo, b),
                 _pr(120, pr['col'], [(928, ())], repo, b, pr['labels'])]
        return [f['rule'] for f in sanity.check(cards, [_claude(120, repo)])]
    assert rules() == []
    h.items[(repo, 120)]['col'] = board.BLOCKED  # minbot's move
    assert rules() == ['active-pr-count']
    rs = B.sweep(gql=h.gql, sh=h.sh, repos=[repo], wake=Flow(h))
    assert states(rs) == [(repo, 120, 'returned')] and rules() == []


def test_the_sweep_acts_before_the_sanity_grace_ends():
    assert B.SWEEP_EVERY + B.UNHELD_GRACE < sanity.GRACE


def test_a_fresh_move_waits_for_the_label_of_a_hold_made_by_hand():
    h = world(age=B.UNHELD_GRACE - 1)
    w = Flow(h)
    assert unheld(h, w) == [] and h.items[(TS, 120)]['col'] == board.BLOCKED
    h.items[(TS, 120)]['since'] = at(B.UNHELD_GRACE)
    assert states(unheld(h, w)) == [(TS, 120, 'returned')]


# the hold that the pass makes lifts with its blocker, by the normal lift
@pytest.mark.parametrize('holds', [native_issue, native_pr, said_open])
def test_the_hold_lifts_when_the_blocker_closes(holds):
    h = world()
    holds(h, TS)
    w = Flow(h)
    unheld(h, w)
    h.items[(TS, 203)]['state'] = 'CLOSED'
    for _ in range(2):
        B.sweep(gql=h.gql, sh=h.sh, repos=[TS], wake=w)
    pr = h.items[(TS, 120)]
    assert pr['col'] == board.IN_PROGRESS and pr['labels'] == h.items[(TS, 928)]['labels'] == []
    assert w.resumed == [(TS, 120)]


def test_a_blocker_that_the_pr_closes_itself_is_no_blocker():
    h = world().add(TS, 929, kind='Issue', col=board.BACKLOG)
    h.items[(TS, 120)]['closes'].append((TS, 929))
    h.block((TS, 928), (TS, 929))
    assert states(unheld(h, Flow(h))) == [(TS, 120, 'returned')]


def test_only_the_issue_with_the_open_link_gets_the_label():
    h = world().add(TS, 929, kind='Issue', col=board.BACKLOG)
    h.items[(TS, 120)]['closes'].append((TS, 929))
    native_issue(h, TS)
    assert states(unheld(h, Flow(h))) == [(TS, 120, 'followed')]
    assert h.items[(TS, 928)]['labels'] == ['blocked'] and h.items[(TS, 929)]['labels'] == []


def test_a_pr_with_an_open_blocker_that_closes_no_issue_is_an_error_and_starts_no_worker():
    h = world()
    h.items[(TS, 120)]['closes'] = []
    native_pr(h, TS)
    w = Flow(h)
    assert states(unheld(h, w)) == [(TS, 120, 'error')] and w.move.calls == [] and h.calls == []


def test_a_board_with_a_manager_bot_is_left_to_it(monkeypatch):
    h = world()
    monkeypatch.setattr(type(board.for_repo(TS)), 'manager', True)
    assert unheld(h, Flow(h)) == [] and h.items[(TS, 120)]['col'] == board.BLOCKED


# class 1 and 5: the state changes between the first read and the action
@pytest.mark.parametrize('change', [
    lambda h: h.items[(TS, 120)].update(col=board.NEEDS_INPUT),
    lambda h: h.items[(TS, 120)].update(col=board.CANCELED),
    lambda h: h.items[(TS, 120)].update(state='CLOSED'),
    lambda h: h.items[(TS, 120)].update(labels=['blocked']),
    lambda h: h.items[(TS, 928)].update(labels=['blocked']),
    lambda h: h.items[(TS, 120)].update(since=at(0)),  # it left Blocked and came back
    lambda h: said_open(h, TS)])
def test_a_change_during_the_blocker_reads_leaves_the_pr_for_the_next_pass(change):
    h, left = world(), [1]

    def sh(argv):
        if '/dependencies/' in argv[-1] and left[0]:
            left[0] -= 1
            change(h)
        return h.sh(argv)
    w = Flow(h)
    assert B.unheld(gql=h.gql, sh=sh, repos=[TS], wake=w, now=NOW) == []
    assert left == [0] and w.move.calls == w.resumed == h.calls == []


def test_a_card_that_moves_on_right_before_the_move_is_not_reported_as_returned():
    h = world()
    w = Flow(h)

    def wake(*a):
        h.items[(TS, 120)]['col'] = board.NEEDS_INPUT
        return w(*a)
    assert unheld(h, wake) == [] and w.move.calls == w.resumed == []
    assert h.items[(TS, 120)]['col'] == board.NEEDS_INPUT and not B.wake_kept(TS, 120)


def on_dep_read(h, k, change):
    """An sh that makes change() once, right before the k-th read of native blockers."""
    seen = [0]

    def sh(argv):
        if '/dependencies/' in argv[-1]:
            if seen[0] == k:
                change()
            seen[0] += 1
        return h.sh(argv)
    return sh, seen


def settles_held(h, w, resumed=()):
    """The next passes hold the PR with the label, and no (more) worker starts."""
    for _ in range(2):
        B.sweep(gql=h.gql, sh=h.sh, repos=[TS], wake=w)
    pr = h.items[(TS, 120)]
    assert pr['col'] == board.BLOCKED and pr['labels'] == h.items[(TS, 928)]['labels'] == ['blocked']
    assert w.resumed == list(resumed) and not B.wake_kept(TS, 120)


# Codex on PR #853: three checks (the decision, before the move, after it), each reads the issue
# and then the PR. A blocker added before any read but the last (after the move) is seen.
# A hold comment is read with the PR itself, so it is seen up to the read of the PR after the move.
@pytest.mark.parametrize('holds,k', [(native_issue, k) for k in range(5)] + [(said_open, k) for k in range(4)])
def test_a_blocker_added_during_any_blocker_read_starts_no_worker(holds, k):
    h = world()
    sh, seen = on_dep_read(h, k, lambda: holds(h, TS))
    w = Flow(h, sh=sh)
    rs = B.unheld(gql=h.gql, sh=sh, repos=[TS], wake=w, now=NOW)
    assert 'returned' not in [r['state'] for r in rs]
    assert seen[0] > k and w.resumed == []
    settles_held(h, Flow(h))


@pytest.mark.parametrize('holds', [native_issue, native_pr, said_open])
def test_a_blocker_added_right_before_the_move_takes_the_card_back(holds):
    h = world()
    w = Flow(h)
    real = w.move

    def move(*a):
        if a[4] == board.IN_PROGRESS:
            holds(h, TS)
        return real(*a)
    w.move = move
    assert unheld(h, w) == [] and w.resumed == []
    assert [c[3] for c in real.calls] == [board.IN_PROGRESS, board.BLOCKED]
    settles_held(h, w)


def test_a_failed_read_or_move_back_after_the_move_is_finished_by_the_next_pass():
    h = world()
    w = Flow(h)
    real, fail = w.move, [1]

    def move(*a):
        if a[4] == board.IN_PROGRESS:
            native_issue(h, TS)
        elif fail[0]:
            fail[0] -= 1
            raise RuntimeError('move back boom')
        return real(*a)
    w.move = move
    assert states(unheld(h, w)) == [(TS, 120, 'error')] and B.wake_kept(TS, 120) and w.resumed == []
    settles_held(h, w)


def test_a_blocker_added_before_a_retried_resume_starts_no_worker():
    h = world()
    w = Flow(h, resume_fail=1)
    unheld(h, w)
    native_issue(h, TS)
    settles_held(h, w)


# Codex on PR #853: a person moves, closes or holds the PR while blockers are read. The return
# reads them three times (issue, PR each), so k covers every read, also the last one.
MOVES = [dict(col=board.NEEDS_INPUT), dict(col=board.CANCELED), dict(state='CLOSED'), dict(labels=['blocked'])]


@pytest.mark.parametrize('k', range(6))
@pytest.mark.parametrize('to', MOVES)
def test_a_card_changed_during_any_blocker_read_of_the_return_is_left_as_it_is(k, to):
    h = world()
    pr, after = h.items[(TS, 120)], {}

    def change():
        pr.update({a: list(v) if isinstance(v, list) else v for a, v in to.items()})
        after.update(col=pr['col'], state=pr['state'], labels=list(pr['labels']))
    sh, seen = on_dep_read(h, k, change)
    w = Flow(h, sh=sh)
    assert B.unheld(gql=h.gql, sh=sh, repos=[TS], wake=w, now=NOW) == []
    assert after and {a: pr[a] for a in after} == after and w.resumed == []
    assert len(w.move.calls) == (1 if k >= 4 else 0) and not B.wake_kept(TS, 120)


def test_a_card_that_leaves_after_the_move_is_not_taken_back_to_blocked():
    h = world()

    def change():
        native_issue(h, TS)
        h.items[(TS, 120)]['col'] = board.NEEDS_INPUT
    sh, _ = on_dep_read(h, 4, change)
    w = Flow(h, sh=sh)
    B.unheld(gql=h.gql, sh=sh, repos=[TS], wake=w, now=NOW)
    assert h.items[(TS, 120)]['col'] == board.NEEDS_INPUT and len(w.move.calls) == 1 and w.resumed == []


def test_a_comment_during_the_last_check_is_looked_at_again_and_the_worker_starts_once():
    h = world()
    sh, _ = on_dep_read(h, 5, lambda: said_closed(h, TS))
    w = Flow(h, sh=sh)
    assert states(B.unheld(gql=h.gql, sh=sh, repos=[TS], wake=w, now=NOW)) == [(TS, 120, 'returned')]
    B.sweep(gql=h.gql, sh=h.sh, repos=[TS], wake=w)
    assert h.items[(TS, 120)]['col'] == board.IN_PROGRESS and w.resumed == [(TS, 120)]


# the same in the hold path: no label goes on a PR that left Blocked, at any blocker read or write
@pytest.mark.parametrize('holds', [native_issue, native_pr])
@pytest.mark.parametrize('to', [dict(col=board.NEEDS_INPUT), dict(state='CLOSED')])
def test_a_card_changed_during_the_hold_gets_no_label(holds, to):
    def run(k):
        h = world()
        holds(h, TS)
        calls = [0]

        def sh(argv):
            if argv[-1] == 'labels[]=blocked' and '/120/' in argv[4]:
                return h.sh(argv)  # the PR label itself: the step that must not run after a change
            if calls[0] == k:
                h.items[(TS, 120)].update(to)
            calls[0] += 1
            return h.sh(argv)
        B.unheld(gql=h.gql, sh=sh, repos=[TS], wake=Flow(h), now=NOW)
        return h, calls[0]
    _, n = run(-1)
    assert n >= 5
    for k in range(n):
        h, _ = run(k)
        assert h.items[(TS, 120)]['labels'] == [], k


# the neighbor in the hold: the link goes away before the issue gets the label
def test_a_link_removed_before_the_label_leaves_no_label_that_nothing_lifts():
    h = world()
    native_issue(h, TS)
    sh, seen = on_dep_read(h, 2, h.deps.clear)
    assert states(B.unheld(gql=h.gql, sh=sh, repos=[TS], wake=Flow(h), now=NOW)) == [(TS, 120, 'error')]
    assert seen[0] == 3 and h.items[(TS, 928)]['labels'] == h.items[(TS, 120)]['labels'] == []
    assert states(unheld(h, Flow(h))) == [(TS, 120, 'returned')]


# class 3 and 6: unknown is not "no blocker", and a failed step is no success
def test_a_blocker_that_cannot_be_read_changes_nothing():
    h = world()
    h.dep_fail.add((TS, 928))
    w = Flow(h)
    assert states(unheld(h, w)) == [(TS, 120, 'error')] and w.move.calls == [] and h.calls == []
    h.dep_fail.clear()
    h.comment(TS, 120, B.hold_body([(TS, 777)], 'a blocker that is not there'))
    assert states(unheld(h, w)) == [(TS, 120, 'error')] and w.move.calls == [] and h.calls == []


def test_a_failed_move_keeps_no_wake_and_the_next_pass_decides_again():
    h = world()
    w = Flow(h, move_fail=1)
    assert states(unheld(h, w)) == [(TS, 120, 'error')] and not B.wake_kept(TS, 120)
    native_issue(h, TS)  # a blocker came in between: now it is held, not returned
    assert states(unheld(h, w)) == [(TS, 120, 'followed')] and w.resumed == []


def test_a_failed_resume_after_the_move_is_tried_again_once():
    h = world()
    w = Flow(h, resume_fail=1)
    assert states(unheld(h, w)) == [(TS, 120, 'error')] and B.wake_kept(TS, 120)
    for _ in range(2):
        B.sweep(gql=h.gql, sh=h.sh, repos=[TS], wake=w)
    assert len(w.move.calls) == 1 and w.resumed == [(TS, 120)] and not B.wake_kept(TS, 120)


def test_a_lift_whose_wake_is_still_due_gets_no_second_resume():
    h = world()
    B.keep_wake(TS, 120, [], 'h', 'blocked-lift:x:')
    B.keep_wake(PTW, 121, [], 'h', 'blocked-lift:y:')
    w = Flow(h)
    assert unheld(h, w) == [] and w.move.calls == [] and not B.wake_kept(PTW, 120)


def test_a_kept_wake_of_a_pr_that_moved_on_wakes_no_merge():
    h = world(col=board.HUMAN_REVIEW)
    B.keep_wake(TS, 120, [], 'h', f'{B.UNHELD_KEY}{TS}#120:t:')
    w = Flow(h)
    B.retry_wakes(gql=h.gql, wake=w)
    assert w.resumed == w.move.calls == [] and not B.wake_kept(TS, 120)


@pytest.mark.parametrize('target', [928, 120])
def test_a_label_that_does_not_stick_is_an_error_and_the_next_pass_finishes_it(target):
    h = world()
    native_issue(h, TS)

    def sh(argv):
        if argv[-1] == 'labels[]=blocked' and f'/{target}/' in argv[4]:
            return ''
        return h.sh(argv)
    assert states(B.unheld(gql=h.gql, sh=sh, repos=[TS], wake=Flow(h), now=NOW)) == [(TS, 120, 'error')]
    assert h.items[(TS, 120)]['labels'] == []
    assert states(unheld(h, Flow(h))) == [(TS, 120, 'followed')] and len(follows(h)) == 1


# class 4: the same numbers in two repos
def test_the_same_numbers_in_another_repo_do_not_collide():
    h = world(TS)
    native_issue(h, TS)
    h.add(PTW, 928, kind='Issue', col=board.ACTIVE).add(PTW, 120, col=board.BLOCKED, closes=[(PTW, 928)])
    w = Flow(h)
    assert sorted(states(unheld(h, w))) == [(PTW, 120, 'returned'), (TS, 120, 'followed')]
    assert w.resumed == [(PTW, 120)]


def test_a_failed_board_read_is_one_error_row_and_the_other_board_goes_on():
    h = world(TS)

    def gql(q, **v):
        if v.get('n') == board.for_repo(PTW).number and 'organization(' in q:
            raise RuntimeError('board boom')
        return h.gql(q, **v)
    rs = B.unheld(gql=gql, sh=h.sh, repos=[PTW, TS], wake=Flow(h), now=NOW)
    assert 'error' in [r['state'] for r in rs] and (TS, 120, 'returned') in states(rs)


def test_the_worker_is_told_why_and_that_its_question_may_be_open(monkeypatch):
    said = []
    monkeypatch.setattr(B, '_resume_p6', lambda repo, n, item, text, manual=False: said.append((text, manual)) or 'ok')
    B.resume_worker(TS, 120, {}, 'x', f'{B.UNHELD_KEY}{TS}#120:t:')
    assert said == [(B.unheld_text(TS, 120), False)] and 'needs_input' in said[0][0]


def test_a_dry_sweep_changes_nothing():
    h = world()
    B.sweep(gql=h.gql, sh=h.sh, repos=[TS], wake=Waker(), dry=True)
    assert h.items[(TS, 120)]['col'] == board.BLOCKED and h.calls == []
