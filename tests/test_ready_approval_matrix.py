"""tangentswarm #487 (platform #762): any move of a card from Human Review to Ready approves
the PR, whoever made it (Michal, minbot or another bot). The webhook records the approval and
removes the human-review label; then the Ready merge merges the PR at the staged head.

State matrix (the cells this change can reach):
- board: Project 4 (platform, with staging) and Project 6 (tangentswarm, methodology);
- sender: Michal, minbot, another login;
- source column of the move into Ready: Human Review (approval), Staging, Auto Review (none);
- the staged route: Human Review (needs the approval) and Ready (needs none).
"""
import pytest

from tangentswarm import board, readymerge as R, webhook as W

from pairwise import pairs
from test_readymerge import Ex, make, pr
from test_unlabel_approved import HEAD, GitHub, executor, has_label, move

MINBOT = 'tangentcode-minbot[bot]'
P4 = W.REPO
P6 = ('tangentcode/tangentswarm', 'tangentcode/methodology')
SENDERS = (W.MICHAL, MINBOT, 'someone-else')

# (repo, sender, from column, staged route, approved, merged)
STATE_MATRIX = [
    (repo, who, frm, route, frm == board.HUMAN_REVIEW, frm == board.HUMAN_REVIEW or route == board.READY)
    for repo, who, frm, route in pairs((P4,) + P6, SENDERS, (board.HUMAN_REVIEW, board.STAGING, board.AUTO_REVIEW),
                                       (board.HUMAN_REVIEW, board.READY))
]


@pytest.mark.parametrize('repo,who,frm,route,approved,merged', STATE_MATRIX)
def test_the_approval_and_the_merge_do_not_depend_on_the_sender(repo, who, frm, route, approved, merged):
    gh = GitHub(repo)
    ex = executor(gh)
    W.handle('projects_v2_item', move(frm, board.READY, board.for_repo(repo), who=who), ex=ex)
    assert ex.errors == []
    assert (R.approved_head(repo, 541) == HEAD) is approved
    assert has_label(gh, (repo, 541)) is not approved
    assert has_label(gh, (repo, 472)) is not approved
    # the Ready sweep's merge of the same PR at the staged head
    R.note_staged(repo, 7, HEAD, route)
    if approved:
        R.note_approved(repo, 7, R.approved_head(repo, 541))  # the PR number of the merge fake
    m = make([pr(head=HEAD, repo=repo)], repo=repo, ex=Ex())
    res = m.run()
    assert res['state'] == ('merged' if merged else 'refused'), res
    if not merged:
        assert 'no move from Human Review to Ready approved it' in res['why'] and m.calls == []
