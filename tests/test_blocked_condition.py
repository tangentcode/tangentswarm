"""tangentswarm #1048: the sanity rule blocked-no-link accepts an issue that is held on a condition
outside GitHub, when its `Blocked by:` comment names that condition. Every GitHub call is a fake: no
network."""
import re

import pytest

from tangentswarm import blocked as B, gqlmeter
from test_blocked import PTW, TS, Hub, _opens

# The comment of tangentproofs/eliahou-collatz-bounds#5, the issue that was reported.
TRIAGE = """Triage: approved, but **Blocked**.

This is Lean validation for #3 / PR #4, run on Codex Cloud. It can't proceed there.

Blocked by: internet access for the Codex Cloud environment to reach the Mathlib artifact cache (an \
environment setting, not a code change). Once that is allowed, move this to Backlog.

PR #4 stays draft and is blocked by this issue.

<!-- swarm-note -->
"""
REF = f'Blocked by: {TS}#203'
LIFT = B.lift_body([(TS, 203)], {(TS, 203): 'CLOSED'})


def world(*comments, repo=PTW, n=5):
    return Hub().add(repo, n, kind='Issue', labels=['blocked'], comments=comments)


def found(h, repos=(PTW, TS), gql=None):
    return [(r['rule'], r['repo'], r['n'])
            for r in B.label_findings(gql or h.gql, repos=list(repos), open_of=_opens(h))]


FINDING = [(B.RULE_ISSUE, PTW, 5)]


@pytest.mark.parametrize('comments, want', [
    ((TRIAGE,), []),
    (('**Blocked by:** the vendor account is not active yet',), []),
    ((TRIAGE, 'Still waiting, see #3.'), []),             # a later comment with no line changes nothing
    ((REF, TRIAGE), []),                                  # the latest `Blocked by:` comment counts
    ((LIFT, TRIAGE), []),                                 # a new hold after a lift
    ((), FINDING),
    (('It waits for the network policy.',), FINDING),     # no `Blocked by:` line
    (('Blocked by:',), FINDING),
    (('Blocked by: TBD.',), FINDING),
    ((REF,), FINDING),                                    # a GitHub item needs its link
    (('Blocked by: #203',), FINDING),
    (('Blocked by: the review of PR #9',), FINDING),
    (('Blocked by: https://github.com/o/r/pull/9',), FINDING),
    ((f'{TRIAGE}\n{REF}',), FINDING),                     # one of the two needs a link
    ((TRIAGE, REF), FINDING),
    ((TRIAGE, LIFT), FINDING),                            # that hold is over
])
def test_which_comments_are_a_hold_on_a_condition(comments, want):
    assert found(world(*comments)) == want


# class 2 / 5: the label came off after the comment, and came back with no new comment
@pytest.mark.parametrize('label, at, want', [('blocked', '2', FINDING), ('blocked', '0', []), ('bug', '2', [])])
def test_a_comment_older_than_a_label_removal_is_a_finished_hold(label, at, want):
    h = world(TRIAGE)  # its createdAt is '1'
    h.items[(PTW, 5)]['unlabeled'] = [(label, at)]
    assert found(h) == want


def test_a_closed_link_does_not_hide_the_condition():
    h = world(TRIAGE).add(PTW, 9, kind='Issue', state='CLOSED')
    h.block((PTW, 5), (PTW, 9))
    assert found(h) == []


# class 4: the same number in two repos
def test_the_condition_is_read_for_the_right_repo():
    h = world(TRIAGE).add(TS, 5, kind='Issue', labels=['blocked'])
    assert found(h) == [(B.RULE_ISSUE, TS, 5)]


# class 3: comments that cannot be read are unknown, not a finding; a rate limit stops the pass
def test_a_failed_read_of_the_comments_is_not_a_finding():
    h = world()

    def gql_with(error):
        def gql(q, **v):
            if q == B.CONDITION_Q:
                if error is None:
                    return {'repository': {'issueOrPullRequest': None}}
                raise error
            return h.gql(q, **v)
        return gql
    assert found(h, gql=gql_with(RuntimeError('boom'))) == []
    assert found(h, gql=gql_with(None)) == []
    with pytest.raises(gqlmeter.RateLimited):
        found(h, gql=gql_with(gqlmeter.RateLimited('limit')))
    assert found(h) == FINDING


def test_the_hold_stays_when_the_sweep_checks_it():
    h = world(TRIAGE)
    assert B.check(PTW, 5, gql=h.gql, sh=h.sh)['state'] == 'held'
    assert h.calls == [] and h.items[(PTW, 5)]['labels'] == ['blocked']


# -- Codex on PR #1051: one page of the history is not the whole history ---------------------------

def paged(h, reads):
    """h.gql with the real paging of CONDITION_Q and UNLABELED_Q: the page size is the query's own."""
    def gql(q, **v):
        d = h.gql(q, **v)
        field = {B.CONDITION_Q: 'comments', B.UNLABELED_Q: 'timelineItems'}.get(q)
        if field:
            node = d['repository']['issueOrPullRequest']
            nodes = node[field]['nodes']
            end = int(v.get('before') or len(nodes))
            start = max(0, end - page_size(q))
            reads.append(field)
            node[field] = {'nodes': nodes[start:end],
                           'pageInfo': {'hasPreviousPage': start > 0, 'startCursor': str(start)}}
        return d
    return gql


def page_size(q):
    return int(re.search(r'last:(\d+)', q).group(1))


def talk(h, count):
    for _ in range(count):
        h.comment(PTW, 5, 'A comment with no hold line.')
    for i, c in enumerate(h.items[(PTW, 5)]['comments']):
        c['createdAt'] = f'{i:06}'  # sorts as the real time stamps do
    return h


@pytest.mark.parametrize('comments, want', [((TRIAGE,), []), ((TRIAGE, LIFT), FINDING), ((TRIAGE, REF), FINDING),
                                            ((REF, TRIAGE), []), ((), FINDING)])
def test_the_hold_comment_is_found_behind_full_pages_of_comments(comments, want):
    reads = []
    h = talk(world(*comments), 2 * page_size(B.CONDITION_Q))
    assert found(h, gql=paged(h, reads)) == want
    assert reads.count('comments') == (3 if comments else 2)


# the neighbor: the removal of `blocked` is behind a full page of removals of other labels
@pytest.mark.parametrize('first, want', [('blocked', FINDING), ('bug', [])])
def test_the_label_removal_is_found_behind_full_pages_of_other_removals(first, want):
    h = talk(world(TRIAGE), 0)
    h.items[(PTW, 5)]['unlabeled'] = [(first, '000001')] + [('bug', '000002')] * page_size(B.UNLABELED_Q)
    assert found(h, gql=paged(h, [])) == want


def test_no_page_is_read_that_is_not_needed():
    reads = []
    h = talk(world(*['old'] * page_size(B.CONDITION_Q), TRIAGE), 0)
    h.items[(PTW, 5)]['unlabeled'] = [('blocked', '000000')] * (page_size(B.UNLABELED_Q) + 1)
    assert found(h, gql=paged(h, reads)) == [] and reads == ['comments', 'timelineItems']


# class 3: a history that is not read to its end is unknown, not a finding
def test_a_history_with_too_many_pages_is_not_a_finding(monkeypatch):
    h = talk(world(), page_size(B.CONDITION_Q) + 1)
    monkeypatch.setattr(B, 'HISTORY_PAGES', 1)
    assert found(h, gql=paged(h, [])) == []
    monkeypatch.setattr(B, 'HISTORY_PAGES', 2)
    assert found(h, gql=paged(h, [])) == FINDING


# -- with tangentswarm #1047: the plain-text form "Blocked by #9" holds an issue on a PR ------------

TEXT = 'Blocked by #9, the proposal.'


@pytest.mark.parametrize('state, comments, want', [
    ('OPEN', (TRIAGE, TEXT), []),          # the open PR holds it
    ('CLOSED', (TRIAGE, TEXT), FINDING),   # the latest hold counts: the older condition does not hide it
    ('CLOSED', (f'{TRIAGE}\n{TEXT}',), FINDING),
    ('CLOSED', (TEXT, TRIAGE), []),        # the condition is the latest hold
    ('OPEN', (TEXT, TRIAGE), []),
])
def test_the_latest_hold_counts_when_the_other_one_is_on_a_pull_request(state, comments, want):
    assert found(world(*comments).add(PTW, 9, state=state)) == want
