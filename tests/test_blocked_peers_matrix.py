"""State matrix of tangentswarm #1032 (matrix rule #243): the Merging place leaves a PR with the
`blocked` label out of pre-staging and out of the gate's conflict check.

Axes: the column of the peer (Human Review, Ready), its label (none, human-review, blocked, a
blocked issue that it closes), and the number of PRs in the column (empty, one, many in mixed
order). Project 4 only: a board with no staging site never runs the place. No flag is read."""
import pytest

from tangentswarm import board, flow, stagingplace as S

from test_stagingplace import F, G, H, H2, H3, card, git, ok, repo  # noqa: F401 (repo: a fixture)

HR, RD, ST = board.HUMAN_REVIEW, board.READY, board.STAGING


def peer(n, *own, closes=(), head=None):
    """A card as promoted.read_board makes it: labels has those of the closing issues too."""
    return card(n, head=head or f'{n:040d}', labels=[*own, *closes], own_labels=list(own))


# (Human Review, Ready, the peers that are built in, the peers that are left out)
STATE_MATRIX = [
    pytest.param([], [], [], [], id='both empty'),
    pytest.param([peer(1)], [], [1], [], id='HR unlabeled'),
    pytest.param([peer(1, 'human-review')], [], [1], [], id='HR human-review'),
    pytest.param([peer(1, 'human-review', 'blocked')], [], [], [1], id='HR blocked'),
    pytest.param([peer(1, 'Blocked')], [], [], [1], id='HR blocked, other case'),
    pytest.param([peer(1, closes=['blocked'])], [], [1], [], id='HR, only its issue is blocked'),
    pytest.param([], [peer(1)], [1], [], id='Ready unlabeled'),
    pytest.param([], [peer(1, 'human-review')], [1], [], id='Ready human-review'),
    pytest.param([], [peer(1, 'blocked')], [], [1], id='Ready blocked'),
    pytest.param([peer(1), peer(2, 'blocked'), peer(3, 'human-review')],
                 [peer(4, 'blocked'), peer(6, 'human-review'), peer(7)], [1, 3, 6, 7], [2, 4], id='many, mixed'),
    pytest.param([peer(1, 'blocked'), peer(2, 'blocked')], [peer(3, 'blocked')], [], [1, 2, 3], id='all blocked'),
]


@pytest.mark.parametrize('human,ready,built,left_out', STATE_MATRIX)
def test_the_tree_has_each_peer_but_the_blocked_ones(human, ready, built, left_out):
    f, out = F(), []
    pl = S.Place(G(), f, out=out.append)
    pl.cols, pl.active = {HR: human, RD: ready, ST: [card(5)]}, None
    assert sorted(n for n, _ in pl.peers(5)) == built
    lines = [x for x in out if 'leaves out' in x]
    assert len(lines) == len(left_out)
    for n in left_out:
        assert any(f'leaves out #{n} (' in x and 'blocked label' in x for x in lines)


def test_a_card_with_no_own_labels_field_is_judged_by_its_labels():
    pl = S.Place(G(), F(), out=lambda line: None)
    pl.cols, pl.active = {HR: [card(1, labels=['blocked']), card(2)]}, None
    assert [n for n, _ in pl.peers(5)] == [2]


@pytest.mark.parametrize('own,passes', [(['blocked'], True), ([], False)])
def test_a_conflict_with_a_held_pr_refuses_only_without_the_label(repo, own, passes):  # noqa: F811
    """The deadlock of platform #1576 and #1334, in a real git repo."""
    w, r, h = repo
    f = flow.Flow(dry_run=True, out=lambda line: None, g={})
    f.fetch_work = lambda scratch: h['main']
    out = []

    class Scratch:
        def __enter__(self):
            return r

        def __exit__(self, *a):
            return False
    pl = S.Place({'ScratchRepo': Scratch}, f, dry_run=True, out=out.append)
    pl.cols, pl.active = {HR: [peer(1334, *own, head=h['x'])]}, None
    rec = {}
    got = pl.step_deploy(card(1576, head=h['y']), rec)
    if passes:
        assert got == 'next' and git(w, 'show', f"{rec['work']}:a.txt") == '1\nY\n3'
        assert any('#1576 staging leaves out #1334 (Human Review)' in x for x in out)
    else:
        assert got[0] == 'fail' and 'conflicts with main + Human Review + Ready' in got[1]
        assert not any('leaves out' in x for x in out)


# -- the gate step: hr-gate row 9 reads Human Review again ---------------------------------

def hr(n, *names, head=H2):
    return {'number': n, 'head': head, 'pr': {'labels': {'nodes': [{'name': x} for x in names]}}}


def boom(*a):
    raise RuntimeError('no such commit')


GATE_MATRIX = [
    pytest.param([], lambda *a: False, [], id='empty'),
    pytest.param([hr(1)], lambda *a: False, [1], id='no label: still judged'),
    pytest.param([hr(1, 'blocked')], lambda *a: False, [], id='blocked: left out'),
    pytest.param([hr(1, 'blocked'), hr(2, 'human-review')], lambda *a: False, [2], id='mixed'),
    pytest.param([hr(1, 'blocked')], lambda *a: True, [1], id='blocked, but the head has its commits'),
    pytest.param([hr(1, 'blocked')], boom, [1], id='blocked, the shared commits cannot be read'),
    pytest.param([{'number': 1, 'head': H2}], lambda *a: False, [1], id='labels not in the read'),
    pytest.param([hr(5, 'blocked', head=H)], lambda *a: False, [5], id='the PR itself'),
]


@pytest.mark.parametrize('human,shares,judged', GATE_MATRIX)
def test_the_gate_judges_the_head_against(human, shares, judged):
    g, out = G(), []
    g.update(list_hr_prs=lambda refresh=False: human if refresh else pytest.fail('a stale read'),
             shares_commits=shares)
    pl = S.Place(g, F(), out=out.append)
    seen = [q['number'] for q in pl.gate_peers(None, 5, H)]
    assert seen == judged
    assert len([x for x in out if 'gate leaves out' in x]) == len(human) - len(judged)


@pytest.mark.parametrize('names,to', [(['blocked'], RD), ([], None)])
def test_a_whole_pass_lets_the_fix_out_past_the_held_pr(monkeypatch, names, to):
    """All steps of the place. The label comes off between deploy and gate in the second row (the
    card still has it, the fresh gate read does not): the gate refuses, as without the label."""
    monkeypatch.setattr(S, 'TESTS', ('rs.yml', 'mna.yml'))
    a = card(1576)
    f, out = F(), []
    g = G(runs={H: {'rs.yml': ok(), 'mna.yml': ok()}})

    def evaluate(pr, hr_peers=None, scratch=None):
        bad = [q['number'] for q in hr_peers]
        return [('9 stack-clean', not bad, f'conflicts with {bad}')], {}
    g.update(place_prestage=f.prestage, evaluate=evaluate, shares_commits=lambda *x: False,
             list_hr_prs=lambda refresh=False: [hr(1334, *names, head=H3)])
    moved = S.Place(g, f, out=out.append, now=lambda: 1000).run(
        {ST: [a], HR: [peer(1334, 'blocked', head=H3)]})
    assert f.merged == [(1576, H, [])]
    if to:
        assert moved == [(1576, to)] and f.failed == []
    else:
        assert (1576, RD) not in moved and f.failed and 'conflicts with' in f.failed[0][1]
