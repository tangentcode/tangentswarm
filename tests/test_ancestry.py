"""tangentswarm #1068: the parent of two PRs that share commits comes from ancestry, not from the commit
count (platform #1334 waited for #1472, the PR stacked on it)."""
import pytest

from tangentswarm import advance as A, ancestry

from prgraph import Repo, pulled_611, stacked_1472
from test_carried import codex_pr


def records(r):
    recs = r.records()
    lines = ancestry.REAL_READ(r.line_gql, 'o/r', ancestry.overlapping(recs))
    return [dict(p, line=lines.get(p['number'])) for p in recs]


def held(r):
    recs = records(r)
    return {p['number']: A.carried(p['number'], recs) for p in recs}


def test_a_parent_that_grew_past_its_stacked_child_is_not_held_and_the_child_waits():
    r = stacked_1472()
    recs = {p['number']: p for p in r.records()}
    assert len(recs[1334]['commits'] & recs[1472]['commits']) == 9
    assert A.land_order(recs[1472]) < A.land_order(recs[1334])  # the commit count says the wrong one
    assert held(r) == {1334: [], 1472: [1334]}


def test_a_parent_with_fewer_commits_than_its_child_is_not_held():
    assert held(stacked_1472(grown=0)) == {1334: [], 1472: [1334]}


def test_a_pr_that_merged_the_branch_of_another_open_pr_waits_for_it():
    assert held(pulled_611()) == {611: [], 613: [611]}


def test_the_merged_pr_still_owns_its_work_after_it_grew():
    r = pulled_611()
    r.prs[611]['head'] = r.merge_main('s2', 'up', 20)
    assert held(r) == {611: [], 613: [611]}


def test_a_parent_that_rewrote_its_last_commits_is_still_the_parent():
    r = stacked_1472()
    r.prs[1334].update(head=r.merge_main(r.commit('6d99b', '93a2'), 'new', 30), before=['df16'])
    assert held(r) == {1334: [], 1472: [1334]}


def no_starts(r):
    for c in r.commits.values():
        c['title'] = c['title'].replace('Start #', 'Begin ')
    return r


def test_without_start_commits_the_force_push_history_shows_the_parent():
    r = no_starts(stacked_1472())
    r.prs[1334].update(head=r.merge_main(r.commit('6d99b', '93a2'), 'new', 30), before=['df16'])
    for p in r.prs.values():
        p['created'] = ''  # the times say nothing here
    assert held(r) == {1334: [], 1472: [1334]}


def test_without_start_commits_the_time_the_shared_work_was_made_shows_the_parent():
    r = no_starts(stacked_1472())
    r.prs = {}
    r.pr(1334, 'df16')
    head = r.commit('late', 'df16')  # pushed while only the parent was open
    r.pr(1472, r.commit('kid', head))
    r.prs[1334]['head'] = r.merge_main(head, 'after', 30)
    assert held(r) == {1334: [], 1472: [1334]}


def test_without_start_commits_a_second_parent_still_shows_the_merged_pr():
    r = no_starts(pulled_611())
    r.prs[611]['head'] = r.merge_main('s2', 'up', 20)
    assert held(r) == {611: [], 613: [611]}


def test_when_ancestry_cannot_tell_the_commit_count_and_the_number_decide():
    r = Repo()
    r.commit('m0')
    head = r.chain(r.start(1, 'm0'), 'a')
    r.pr(7, head)
    r.pr(8, head)  # one branch, two PRs
    recs = records(r)
    assert ancestry.parent(recs[0], recs[1]) is None
    assert held(r) == {7: [], 8: [7]}


def test_the_work_of_a_third_pr_makes_both_wait_for_it():
    r = pulled_611()
    r.pr(614, r.commit('d1', r.start(14, 'm0'), 's2'))
    got = held(r)
    assert got[611] == [] and 611 in got[613] and 611 in got[614]


def test_a_head_that_moved_between_the_two_reads_gives_no_line(monkeypatch):
    r = stacked_1472()
    recs = r.records()
    r.prs[1334]['head'] = r.merge_main('df16', 'newer', 1)
    monkeypatch.setattr(ancestry, 'read', ancestry.REAL_READ)
    got = {p['number']: p for p in ancestry.add(r.line_gql, 'o/r', recs)}
    assert 'line' not in got[1334] and 'line' in got[1472]


def test_prs_that_share_nothing_are_not_read_and_a_failed_read_raises(monkeypatch):
    def boom(q, **v):
        raise RuntimeError('read failed')
    monkeypatch.setattr(ancestry, 'read', ancestry.REAL_READ)
    r = Repo()
    r.pr(1, r.start(1, r.commit('m0')))
    assert ancestry.add(boom, 'o/r', r.records()) == r.records()
    with pytest.raises(RuntimeError, match='read failed'):
        ancestry.add(boom, 'o/r', stacked_1472().records())


def test_the_minbot_check_passes_the_parent_and_holds_the_child(monkeypatch):
    """The live case, through the real reads."""
    r = stacked_1472()
    monkeypatch.setattr(ancestry, 'read', ancestry.REAL_READ)
    monkeypatch.setattr(A, 'open_pr_commits', lambda repo=None, gql=None: r.records())
    heads = {n: r.oid(p['head']) for n, p in r.prs.items()}

    def check(n):
        return A.minbot_check(codex_pr(n=n, head=heads[n]), heads[n], gql=r.line_gql)
    assert check(1334) is None
    assert check(1472) == ('carries', A.carried_why([1334]))
