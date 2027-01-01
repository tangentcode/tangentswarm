"""tangentswarm #1047: an issue with the `blocked` label can wait on a pull request that no native
"Blocked by" link can name. Every GitHub call is a fake: no network."""
import threading

import pytest

from tangentswarm import blocked as B, board, gqlmeter
from test_blocked import PTW, TS, Hub

ISSUE, PR, PARENT = 10, 9, 6
ME = (TS, ISSUE)
HEAD = 'h' * 40  # the head that Hub gives each item
# the triage comment of tangentproofs/conway-knots#10
TEXT = (f'Triage: **Blocked**, labels `blocked`, `cloud`.\n\nBlocked by #{PR}, the statement proposal for #{PARENT} '
        f"(draft PR). #{ISSUE} proves the statements. When #{PR}'s statements are approved, move this to Backlog.\n\n"
        '<!-- swarm-note -->')
LINE = f'Blocked by: {TS}#{PR}'


class PRHub(Hub):
    """Hub with reviews [(state, head)] on a PR and items whose read fails (broken: {ref: error})."""

    def __init__(self):
        super().__init__()
        self.broken = {}

    def node(self, repo, n, **kw):
        out = super().node(repo, n, **kw)
        if out:
            out['latestOpinionatedReviews'] = {'nodes': [
                {'state': s, 'commit': {'oid': o}, 'submittedAt': (at or ['z'])[0]}
                for s, o, *at in self.items[(repo, n)].get('reviews', ())]}
        return out

    def gql(self, query, **v):
        ref = (f"{v.get('owner')}/{v.get('name')}", v.get('n'))
        if 'issueOrPullRequest(' in query and ref in self.broken:
            raise self.broken[ref]
        return super().gql(query, **v)


def world(text=TEXT, closes=((TS, PARENT),)):
    h = PRHub().add(TS, ISSUE, labels=['blocked'], comments=[text] if text else [], kind='Issue', col=board.BLOCKED)
    return h.add(TS, PARENT, kind='Issue').add(TS, PR, closes=closes)


def review(h, *reviews):
    h.items[(TS, PR)]['reviews'] = list(reviews)


def rows(h):
    def open_of(repo, n):
        return [b for b in h.deps.get((repo, n), []) if h.items[b]['state'] == 'OPEN']
    return [(r['rule'], r['repo'], r['n']) for r in B.label_findings(h.gql, repos=[TS, PTW], open_of=open_of)]


def check(h, **kw):
    """One check with the real next step (only the card move is a fake). Returns its state."""
    def wake(repo, n, blockers, head, key):
        def move(repo, n, kind, card, to, frm):
            h.items[(repo, n)]['col'] = to
        return B.next_step(repo, n, blockers, head, key, gql=h.gql, move=move, sh=h.sh)
    return B.check(TS, ISSUE, gql=h.gql, sh=h.sh, wake=wake, **kw)


def held(h):
    it = h.items[ME]
    return it['labels'] == ['blocked'] and it['col'] == board.BLOCKED


def lifted(h):
    it = h.items[ME]
    return it['labels'] == [] and it['col'] == board.BACKLOG


def at_item_read(h, k, change):
    """change(h) runs at the k-th read of the issue (0 is the first). Returns the reads."""
    real, seen = h.gql, []

    def gql(query, **v):
        if 'issueOrPullRequest(' in query and v['n'] == ISSUE:
            if len(seen) == k:
                change(h)
            seen.append(v)
        return real(query, **v)
    h.gql = gql
    return seen


FLAGGED = [(B.RULE_ISSUE, TS, ISSUE)]


# -- the text ----------------------------------------------------------------------------------------

@pytest.mark.parametrize('body, want', [
    (TEXT, [(TS, PR)]),
    ('Blocked by: #9', [(TS, 9)]),
    ('**Blocked by** draft pull request #9.', [(TS, 9)]),
    ('- Blocked by PR tangentcode/platform#9 until it lands', [(PTW, 9)]),
    ('Blocked by https://github.com/tangentcode/platform/pull/9', [(PTW, 9)]),
    ('Blocked by #9, #8 and the PR #7. See #5.', [(TS, 9), (TS, 8), (TS, 7)]),
    ('It is not blocked by #9.', []),
    ('Blocked by the review. See #9.', []),
    ('Blocked by #9th', []),
    (LINE, [(TS, PR)]),
    (f'{LINE}\nBlocked by #7', [(TS, PR), (TS, 7)])])  # one comment, both forms
def test_the_text_form(body, want):
    assert B.hold_state([{'body': body}], TS)[0] == want


def test_every_hold_comment_counts():  # tangentswarm #1052: a later one adds its blockers
    def said(*bodies):
        return B.hold_state([{'body': b} for b in bodies], TS)[0]
    assert said('Blocked by #9', 'Blocked by #8', 'Thanks.') == [(TS, 9), (TS, 8)]
    assert said('Blocked by #9', f'Blocked by: {TS}#7') == [(TS, 9), (TS, 7)]
    assert said(f'Blocked by: {TS}#7', 'Blocked by #9') == [(TS, 7), (TS, 9)]
    assert B.hold_state([{'body': TEXT}]) == ([], None, False)  # with no repo (a PR item): no text form


# -- the finding -------------------------------------------------------------------------------------

def test_an_issue_that_waits_on_an_open_pr_is_not_a_finding_and_stays_held():
    h = world()
    assert rows(h) == []
    assert check(h)['state'] == 'held' and held(h)
    assert h.deps == {} and h.calls == []  # never a link to #6, the issue that the PR closes


def test_a_machine_line_that_names_a_pr_with_no_open_issue_is_not_a_finding():
    for closes in ((), ((TS, PARENT),)):
        h = world(LINE, closes)
        h.items[(TS, PARENT)]['state'] = 'CLOSED'
        assert rows(h) == [] and check(h)['state'] == 'held' and h.deps == {}


def test_a_machine_line_that_names_a_pr_with_an_open_issue_still_gets_the_link():
    h = world(LINE)
    assert rows(h) == FLAGGED  # until the link is made
    check(h)
    assert h.deps == {ME: [(TS, PARENT)]} and rows(h) == []
    review(h, ('APPROVED', HEAD))
    assert check(h)['state'] == 'held' and held(h)  # the link is the hold: an approval does not end it


@pytest.mark.parametrize('change', [
    lambda h: h.items[ME].update(comments=[]),
    lambda h: h.items[(TS, PR)].update(kind='Issue'),  # a link can name an issue (conway-knots#4)
    lambda h: h.items[(TS, PR)].update(state='CLOSED'),
    lambda h: h.items[(TS, PR)].update(state='MERGED'),
    lambda h: review(h, ('APPROVED', HEAD)),
    lambda h: h.items.pop((TS, PR)),
    lambda h: h.broken.update({(TS, PR): RuntimeError('Could not resolve to an issue or pull request')})])
def test_other_labels_with_no_link_are_still_findings(change):
    h = world()
    change(h)
    assert rows(h) == FLAGGED


def test_a_pr_hold_does_not_hide_a_pull_request_row():
    h = world().add(TS, 20, labels=['blocked'], comments=[f'Blocked by #{PR}'])
    assert rows(h) == [(B.RULE_PR, TS, 20)]


def test_a_failed_read_is_unknown_and_a_rate_limit_raises():
    h = world()
    h.broken[(TS, PR)] = RuntimeError('boom')
    assert rows(h) == []
    h.broken[(TS, PR)] = gqlmeter.RateLimited('limit')
    with pytest.raises(gqlmeter.RateLimited):
        rows(h)


def test_the_same_number_in_two_repos_does_not_collide():
    h = world().add(PTW, PR, kind='Issue').add(PTW, ISSUE, labels=['blocked'], comments=[TEXT], kind='Issue')
    assert rows(h) == [(B.RULE_ISSUE, PTW, ISSUE)]  # there #9 is an issue


# -- the end of the hold -----------------------------------------------------------------------------

@pytest.mark.parametrize('text, closes', [(TEXT, ((TS, PARENT),)), (LINE, ())])
@pytest.mark.parametrize('end', [
    lambda h: h.items[(TS, PR)].update(state='MERGED'),
    lambda h: review(h, ('APPROVED', HEAD))])
def test_the_hold_ends_and_the_issue_goes_to_backlog(text, closes, end):
    h = world(text, closes)
    end(h)
    assert check(h, dry=True)['state'] == 'lifted' and held(h) and h.calls == []
    assert check(h)['state'] == 'lifted' and lifted(h)
    assert len([b for b in h.bodies(*ME) if B.LIFT_MARK in b]) == 1
    assert check(h)['state'] == 'no-hold' and rows(h) == []


@pytest.mark.parametrize('reviews', [
    [('APPROVED', 'a' * 40)], [('CHANGES_REQUESTED', HEAD)],
    [('APPROVED', HEAD), ('CHANGES_REQUESTED', 'a' * 40)], [('DISMISSED', HEAD)]])
def test_a_review_that_does_not_approve_the_current_head_keeps_the_hold(reviews):
    h = world()
    review(h, *reviews)
    assert check(h)['state'] == 'held' and held(h) and rows(h) == []


def test_a_pr_closed_without_a_merge_does_not_end_the_text_hold():
    h = world()
    h.items[(TS, PR)]['state'] = 'CLOSED'
    r = check(h)
    assert r['state'] == 'held' and 'closed without a merge' in r['why'] and held(h)


def test_every_named_blocker_must_end():
    h = world(f'Blocked by #{PR} and #7').add(TS, 7, kind='Issue')
    h.items[(TS, PR)]['state'] = 'MERGED'
    assert check(h)['state'] == 'held' and held(h)
    h.items[(TS, 7)]['state'] = 'CLOSED'
    assert check(h)['state'] == 'lifted' and lifted(h)


def test_a_closed_native_link_does_not_end_the_hold_on_an_open_pr():
    h = world().add(TS, 7, 'CLOSED', kind='Issue').block(ME, (TS, 7))
    assert check(h)['state'] == 'held' and held(h) and rows(h) == []


def test_an_open_native_link_holds_after_the_pr_merged():
    h = world().add(TS, 7, kind='Issue').block(ME, (TS, 7))
    h.items[(TS, PR)]['state'] = 'MERGED'
    assert check(h)['state'] == 'held' and held(h)


def test_text_that_names_an_issue_holds_until_it_closes_and_is_a_finding():
    h = world('Blocked by #7').add(TS, 7, kind='Issue')
    assert check(h)['state'] == 'held' and held(h) and rows(h) == FLAGGED and h.deps == {}
    h.items[(TS, 7)]['state'] = 'CLOSED'
    assert check(h)['state'] == 'lifted' and lifted(h)


# -- Codex on PR #1050: every name of the latest hold comment counts, and only that comment -----------

GONE = [RuntimeError('Could not resolve to an issue or pull request'), RuntimeError('gh: Not Found (HTTP 404)'),
        RuntimeError('boom'), None]  # None: GitHub gives no item and no error


@pytest.mark.parametrize('error', GONE)
@pytest.mark.parametrize('text', [f'Blocked by #{PR} and owner/private-repo#7', 'Blocked by owner/private-repo#7',
                                  f'{LINE}\nBlocked by: owner/private-repo#7'])
@pytest.mark.parametrize('end', [dict(state='MERGED'), dict(reviews=[('APPROVED', HEAD)])])
def test_a_name_that_cannot_be_read_keeps_the_hold(error, text, end):
    h = world(text, ()).add(TS, 7, 'CLOSED', kind='Issue').block(ME, (TS, 7))  # a closed link lifts nothing
    h.items[(TS, PR)].update(end)
    if error:
        h.broken[('owner/private-repo', 7)] = error
    r = check(h)
    assert r['state'] == 'held' and 'owner/private-repo#7 (not readable)' in r['why'] and held(h) and h.calls == []
    assert rows(h) == ([] if str(error) == 'boom' else FLAGGED)  # a failed read is unknown, never a finding


@pytest.mark.parametrize('k', [1, 2, 3])
def test_a_name_that_becomes_unreadable_during_the_lift_keeps_the_hold(k):
    h = world()
    h.items[(TS, PR)]['state'] = 'MERGED'
    at_item_read(h, k, lambda h: h.broken.update({(TS, PR): GONE[0]}))
    assert check(h)['state'] == 'held' and held(h)


def both(*bodies, closes=()):
    h = world(None, closes).add(TS, 8)
    for b in bodies:
        h.comment(TS, ISSUE, b)
    return h


@pytest.mark.parametrize('bodies', [(f'Blocked by: {TS}#8', f'Blocked by #{PR}'), ('Blocked by #8', LINE),
                                    ('Blocked by #8', f'Blocked by #{PR}'), (f'Blocked by: {TS}#8', LINE)])
def test_a_later_hold_comment_adds_to_the_older_one(bodies):  # tangentswarm #1052
    h = both(*bodies)
    h.items[(TS, 8)]['state'] = 'MERGED'  # the older one ended: this lifts nothing
    assert check(h)['state'] == 'held' and held(h) and rows(h) == []
    h = both(*bodies)
    h.items[(TS, PR)]['state'] = 'MERGED'  # #8 is open, and still holds the issue
    assert check(h)['state'] == 'held' and held(h)
    h.items[(TS, 8)]['state'] = 'MERGED'
    assert check(h)['state'] == 'lifted' and lifted(h)


def test_a_later_text_hold_keeps_the_link_of_an_older_machine_line():  # tangentswarm #1052
    h = both(f'Blocked by: {TS}#{PARENT}', f'Blocked by #{PR}')
    assert B.link_comment(TS, ISSUE, gql=h.gql, sh=h.sh)['state'] == 'linked'
    assert check(h)['state'] == 'held' and h.deps == {ME: [(TS, PARENT)]}


def test_one_comment_with_both_forms_links_only_the_machine_line():
    h = both(f'Blocked by: {TS}#7\nBlocked by #{PR}', closes=((TS, PARENT),)).add(TS, 7, kind='Issue')
    assert B.link_comment(TS, ISSUE, gql=h.gql, sh=h.sh)['state'] == 'linked' and h.deps == {ME: [(TS, 7)]}


def test_a_kept_wake_of_a_text_hold_is_sent_and_a_new_hold_drops_it():
    for new in (False, True):
        h = world()
        h.items[(TS, PR)]['state'] = 'MERGED'

        def boom(*a):
            raise RuntimeError('move boom')
        with pytest.raises(RuntimeError):
            B.check(TS, ISSUE, gql=h.gql, sh=h.sh, wake=boom)
        assert h.items[ME]['labels'] == [] and B.wake_kept(TS, ISSUE)
        if new:
            h.comment(TS, ISSUE, 'Blocked by #8')
        sent = []
        B.retry_wakes(gql=h.gql, wake=lambda *a: sent.append(a) or 'sent')
        assert len(sent) == (not new) and not B.wake_kept(TS, ISSUE)


def test_a_sweep_for_one_blocker_finds_the_text_form():
    h = world()
    h.items[(TS, PR)]['state'] = 'MERGED'
    rs = B.sweep(gql=h.gql, sh=h.sh, repos=[TS], blocker=f'{TS}#{PR}', dry=True)
    assert [(r['n'], r['state']) for r in rs] == [(ISSUE, 'lifted')]
    assert B.sweep(gql=h.gql, sh=h.sh, repos=[TS], blocker=f'{TS}#8', dry=True) == []


# -- edge cases: failure, stale events, concurrent callers ---------------------------------------------

def test_a_failed_read_of_the_pr_keeps_the_hold():
    h = world().add(TS, 7, 'CLOSED', kind='Issue').block(ME, (TS, 7))
    h.broken[(TS, PR)] = RuntimeError('boom')
    assert check(h)['state'] == 'held' and held(h)
    h.broken[(TS, PR)] = gqlmeter.RateLimited('limit')
    assert check(h)['state'] == 'error' and held(h)


def test_a_failed_label_removal_is_finished_by_the_next_pass():
    h = world()
    h.items[(TS, PR)]['state'] = 'MERGED'
    h.fail.add(('gh', 'api', '-X', 'DELETE'))
    assert check(h)['state'] == 'error' and held(h)
    h.fail.clear()
    assert check(h)['state'] == 'lifted' and lifted(h)
    assert len([b for b in h.bodies(*ME) if B.LIFT_MARK in b]) == 1


@pytest.mark.parametrize('k', [1, 2, 3])  # the reads of the PR after the first: each step's own
@pytest.mark.parametrize('change', [
    lambda h: review(h, ('APPROVED', 'a' * 40)),  # a push after the approval
    lambda h: h.comment(TS, ISSUE, 'Blocked by #8')])
def test_a_change_during_the_lift_keeps_the_hold(change, k):
    h = world().add(TS, 8)
    review(h, ('APPROVED', HEAD))
    seen = at_item_read(h, k, change)
    assert check(h)['state'] == 'held' and held(h) and len(seen) > k


def test_two_passes_at_once_lift_once():
    h = world()
    h.items[(TS, PR)]['state'] = 'MERGED'
    ts = [threading.Thread(target=check, args=(h,)) for _ in range(4)]
    [t.start() for t in ts]
    [t.join(30) for t in ts]
    assert lifted(h) and len([b for b in h.bodies(*ME) if B.LIFT_MARK in b]) == 1


# -- Codex on PR #1057: a blocker can end by an approval, which has no closedAt ------------------------

def pr_of_the_issue():
    """PR #20 closes the issue, whose comment waits on PR #9. It has an old native blocker that closed, and
    the label with its event."""
    h = world().add(TS, 20, closes=[ME]).add(TS, 7, kind='Issue').block((TS, 20), (TS, 7))
    h.close(TS, 7)
    B._label(h.sh, TS, 20)
    return h


def check20(h):
    return B.check(TS, 20, gql=h.gql, sh=h.sh, wake=lambda *a: 'woke')['state']


def test_a_pr_lifts_when_the_blocker_in_its_issues_comment_is_approved():
    h = pr_of_the_issue()
    assert check20(h) == 'held'
    review(h, ('APPROVED', HEAD, h.stamp()))
    assert check20(h) == 'lifted' and h.items[(TS, 20)]['labels'] == []


def test_a_pr_lifts_when_that_approval_came_before_its_label():
    """The comment on the issue still says why the PR waits, so the label is not unexplained."""
    h = world().add(TS, 20, closes=[ME])
    review(h, ('APPROVED', HEAD, h.stamp()))
    B._label(h.sh, TS, 20)
    assert check20(h) == 'lifted'


@pytest.mark.parametrize('end', ['approved', 'closed'])
def test_a_label_put_back_after_that_lift_waits_for_something_new(end):
    """The comment on the issue is from before the lift of the PR. It does not explain the new label."""
    h = pr_of_the_issue()
    if end == 'approved':
        review(h, ('APPROVED', HEAD, h.stamp()))
    else:
        h.close(TS, PR, 'MERGED')
    assert check20(h) == 'lifted'
    B._label(h.sh, TS, 20)
    assert check20(h) == 'held' and h.items[(TS, 20)]['labels'] == ['blocked']
    if end == 'approved':  # approved again, now after the label
        review(h, ('APPROVED', HEAD, h.stamp()))
    else:
        h.comment(TS, ISSUE, f'Blocked by #{PR}')  # named again since
    assert check20(h) == 'lifted'


def test_an_approval_of_an_old_head_is_no_end():
    h = pr_of_the_issue()
    review(h, ('APPROVED', 'a' * 40, h.stamp()))
    assert check20(h) == 'held'
