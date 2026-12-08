"""tangentswarm #164: a PR built on top of unmerged work shows only its own changes.
Platform PR #614 targeted main but was built on work: 636 commits, 27 its own. No network."""
import pytest

from tangentswarm import advance as A, board, p6merge, stacked, statematrix

H = 'e' * 40
TS = 'tangentcode/tangentswarm'


def commit(oid, parent, headline='work'):
    return {'commit': {'oid': oid, 'messageHeadline': headline,
                       'parents': {'nodes': [{'oid': parent}] if parent else []}}}


def stack(own=3, foreign=0, merge=False, start='Start #12', head=H, base='main', files=None, total=None):
    """A PR read: `foreign` commits of other unmerged work, then the start commit and own-1
    commits on top (rebased onto the other work), or (merge=True) the start commit on main,
    own-2 commits, then a merge of the other work (its first parent is the PR's own chain)."""
    nodes = [commit(f'f{i:039d}', f'f{i - 1:039d}' if i else None) for i in range(foreign)]
    below = f'f{foreign - 1:039d}' if foreign and not merge else None
    chain = [f's{0:039d}'] + [f'o{i:039d}' for i in range(1, own - 1 if merge else own)]
    nodes.append(commit(chain[0], below, start))
    nodes += [commit(c, chain[i]) for i, c in enumerate(chain[1:])]
    if merge:
        nodes.append(commit('m' * 40, chain[-1], 'Merge remote-tracking branch origin/work'))
        nodes[-1]['commit']['parents']['nodes'].append({'oid': f'f{foreign - 1:039d}'})
    nodes[-1]['commit']['oid'] = head
    return {'headRefOid': head, 'baseRefName': base, 'changedFiles': files,
            'stackCommits': {'totalCount': len(nodes) if total is None else total, 'nodes': nodes[-100:]}}


# -- own commits and the check ------------------------------------------------------------------

def test_a_pr_on_main_is_all_its_own_and_passes():
    d = stack(own=4)
    assert stacked.own_commits(d) == 4
    assert stacked.problem(d) is None


def test_a_pr_rebased_onto_unmerged_work_is_flagged_with_its_counts():
    """platform #614: many commits against main, few of them its own."""
    d = stack(own=3, foreign=30, files=779)
    assert stacked.own_commits(d) == 3
    assert stacked.problem(d) == ('stacked on unmerged work: 33 commits and 779 changed files against main, '
                                  'but only 3 are its own')


def test_a_merge_of_unmerged_work_into_the_branch_is_flagged():
    """The merge is on the PR's first-parent chain; the merged-in commits are not its own."""
    d = stack(own=4, foreign=40, merge=True)
    assert stacked.own_commits(d) == 4
    assert 'only 4 are its own' in stacked.problem(d)


def test_the_count_past_the_read_window_still_flags():
    """636 commits: only the last 100 are read, and the start commit is in them."""
    d = stack(own=27, foreign=609, files=779)
    assert len(d['stackCommits']['nodes']) == 100 and d['stackCommits']['totalCount'] == 636
    assert stacked.problem(d) == ('stacked on unmerged work: 636 commits and 779 changed files against main, '
                                  'but only 27 are its own')


def test_the_p6_start_message_counts_as_the_start():
    d = stack(own=2, foreign=20, start='Start work on tangentswarm #164')
    assert stacked.own_commits(d) == 2 and stacked.problem(d)


@pytest.mark.parametrize('d', [
    stack(own=3, foreign=30, start='Initial work'),     # no start commit: own commits not known
    stack(own=120, foreign=500),                       # the start commit is not in the last 100
    stack(own=3, foreign=9),                           # too few foreign commits
    stack(own=10, foreign=15),                         # 25 < 3 * 10
    stack(own=3, foreign=30, base='feature-x'),        # it targets its parent's branch already
    {},                                                # no read
])
def test_what_is_not_flagged(d):
    assert stacked.problem(d) is None


def test_the_thresholds_are_parameters():
    d = stack(own=10, foreign=15)
    assert stacked.problem(d, ratio=2, min_foreign=5)


def test_a_first_parent_loop_does_not_hang():
    d = {'headRefOid': H, 'stackCommits': {'totalCount': 2, 'nodes': [commit(H, 'x' * 40), commit('x' * 40, H)]}}
    assert stacked.own_commits(d) is None


# -- the merge checks ---------------------------------------------------------------------------

def test_the_reads_ask_for_the_commit_chain():
    assert 'stackCommits: commits(last:100)' in A.CODEX_FIELDS and 'changedFiles' in A.CODEX_FIELDS
    q = p6merge.FIELDS % (statematrix.FILES_FIELD, 90, 90)
    assert 'stackCommits: commits(last:100)' in q and 'parents(first:1)' in q


def clean(d):
    """A minbot_check read that passes every other fact."""
    receipt = {'author': {'login': 'chatgpt-codex-connector[bot]'},
               'body': '<!-- codex-review-state:v1 {"code_review":{"commit_sha":"%s","has_any_findings":false,'
                       '"has_unresolved_findings":false,"status":"completed"}} -->' % d['headRefOid']}
    return dict(d, number=7, isDraft=False, comments={'nodes': [receipt]}, reviews={'nodes': []},
                reviewThreads={'nodes': []})


def test_minbot_check_fails_a_stacked_pr_and_passes_one_on_main():
    ok = lambda head, repo: [{'name': 'tests', 'status': 'completed', 'conclusion': 'success'}]  # noqa: E731
    assert A.minbot_check(clean(stack(own=3)), H, runs=ok) is None
    kind, why = A.minbot_check(clean(stack(own=3, foreign=30)), H, runs=ok)
    assert kind == 'stacked' and 'only 3 are its own' in why


def test_minbot_check_judges_against_the_boards_base(monkeypatch):
    """A board whose base is not main: a PR that targets that base is judged against it."""
    b = board.for_repo(TS)
    monkeypatch.setattr(b, 'base', {TS: 'trunk'})
    ok = lambda head, repo: [{'name': 'tests', 'status': 'completed', 'conclusion': 'success'}]  # noqa: E731
    kind, why = A.minbot_check(clean(stack(own=3, foreign=30, base='trunk')), H, repo=TS, runs=ok)
    assert kind == 'stacked' and 'against trunk' in why


def test_the_p6_merge_check_lists_a_stacked_pr():
    out = p6merge.problems(dict(stack(own=3, foreign=30), state='OPEN', isDraft=False, mergeable='MERGEABLE'), H)
    assert any(r.startswith('the PR is stacked on unmerged work: 33 commits') for r in out), out


def test_the_rework_text_names_both_fixes():
    t = stacked.rework_text('tangentcode/platform', 614, H, 'stacked on unmerged work: 636 commits')
    assert 'git cherry-pick' in t and '--force-with-lease' in t
    assert 'gh api -X PATCH repos/tangentcode/platform/pulls/614 -f base=<that branch>' in t
    assert "'Builds on #<that PR>'" in t


# -- the launchers: "Builds on #X" --------------------------------------------------------------

@pytest.mark.parametrize('spec, want', [
    ('Builds on #90', 90),
    ('Some text.\n\nDepends on #90 for the parser.', 90),
    ('- Builds on tangentcode/tangentswarm#91', 91),
    ('Builds on tangentcode/platform#90', None),      # another repo: a PR cannot target its branch
    ('This builds on #90 in a sentence.', None),      # only at the start of a line
    ('', None),
])
def test_builds_on_reads_a_line_of_the_issue_body(spec, want):
    assert stacked.builds_on(spec, TS) == want


def test_a_repo_qualified_reference_to_another_repo_is_skipped_for_a_later_own_one():
    assert stacked.builds_on('Builds on tangentcode/platform#90\nBuilds on #7', TS) == 7


def pull(state='open', ref='parser-pr', repo=TS):
    return {'state': state, 'head': {'ref': ref, 'repo': {'full_name': repo}}}


@pytest.mark.parametrize('d, want', [
    (pull(), 'parser-pr'),
    (pull(state='closed'), None),                 # merged or closed: build on main
    (pull(repo='someone/tangentswarm'), None),    # a fork's branch is not a base here
    (None, None),                                 # the read failed
])
def test_parent_branch_is_an_open_pr_branch_of_the_same_repo(d, want):
    asked = []
    assert stacked.parent_branch(lambda path: asked.append(path) or d, TS, 90) == want
    assert asked == [f'repos/{TS}/pulls/90']


def test_the_body_note_links_a_compare_against_the_parent_branch():
    assert stacked.body_note(TS, 90, 'parser-pr', 'my-fix') == (
        "Builds on #90 (`parser-pr`). This PR targets that branch, so it shows only its own commits and "
        f"files. Its own changes: https://github.com/{TS}/compare/parser-pr...my-fix")
