"""tangentswarm #679 (methodology #403): a PR closed without a merge left its open issue in
Active. Platform PR #1099 said "Fixes #836" and was closed; #836 stayed open in Active with no
open PR, and the hourly sweep moved it to Backlog and filed an incident.

The close now has a second action, closed_issue: each open issue of this repo that the closed
PR closes goes Active -> Backlog when no other open PR closes it.

The state matrix: the board (Project 4, Project 6) x the issue card (open in Active with no
other PR, with another open PR, with a closed or merged other PR, a cut-short PR list, a closed
issue, open in another column). Then the interleaving and failure rows: a reopen before the
event, a card that moved between the reads, a delivery that comes twice, a launch in flight, a
dry run, a failed move, an issue of another repo with the same number, and a manager board.
No network: GitHub is a dict and the move is a fake."""
import pytest

from tangentswarm import board, colsweep, harmless
from tangentswarm import webhook as W

P4, P6 = board.DEFAULT, board.BOARDS[1]
PLAT, TS, METH = 'tangentcode/platform', 'tangentcode/tangentswarm', 'tangentcode/methodology'
ACTIVE, BACKLOG = board.ACTIVE, board.BACKLOG
CLOSED_PR = 1099


class World:
    """One repo's PRs and issues, and their cards on board b."""

    def __init__(self, b, repo, pr_state='CLOSED'):
        self.b, self.repo, self.pr_state = b, repo, pr_state
        self.issues = {}  # (repo, n) -> dict(col, state, prs, partial)
        self.closes = []  # (repo, n): the issues the closed PR closes
        self.moves, self.before_item_read, self.fail = [], None, None
        self.comments, self.states = {}, {}  # tangentswarm #981: {PR: [comment]}, {PR: state}

    def issue(self, n, col, state='OPEN', prs=(), partial=False, repo=None):
        repo = repo or self.repo
        self.issues[(repo, n)] = dict(col=col, state=state, prs=list(prs), partial=partial)
        self.closes.append((repo, n))

    def item(self, repo, n):
        return f'I-{repo}-{n}'

    def _node(self, repo, n):
        i = self.issues[(repo, n)]
        prs = [(CLOSED_PR, self.pr_state)] + i['prs']
        return {'id': self.item(repo, n),
                'fieldValueByName': {'name': i['col'], 'optionId': self.b.option.get(i['col'])},
                'content': {'__typename': 'Issue', 'number': n, 'state': i['state'], 'stateReason': None,
                            'url': '', 'repository': {'nameWithOwner': repo}, 'labels': {'nodes': []},
                            'closedByPullRequestsReferences': {
                                'pageInfo': {'hasNextPage': i['partial']},
                                'nodes': [{'number': p, 'state': s, 'merged': s == 'MERGED',
                                           'baseRefName': 'main', 'repository': {'nameWithOwner': repo}}
                                          for p, s in prs]}}}

    def gql(self, q, **v):
        if 'kept: issueOrPullRequest' in q:  # kept.pr_state
            s = self.states.get(v['n'])
            return {'repository': {'kept': {'__typename': 'PullRequest', 'state': s} if s else {'__typename': 'Issue'}}}
        if 'comments(last:' in q:  # kept.kept_pr
            return {'repository': {'pullRequest': {'comments': {'nodes': self.comments.get(v['n'], [])}}}}
        if 'ProjectV2Item' in q and 'id' in v:  # colsweep.ITEM_Q: the read right before the move
            if self.before_item_read:
                self.before_item_read(self)
            key = next((k for k in self.issues if self.item(*k) == v['id']), None)
            return {'node': self._node(*key) if key else None}
        if 'issueOrPullRequest(number:$n)' in q:  # Executor.card_direct (CARD_QUERY)
            repo = f"{v['owner']}/{v['name']}"
            i = self.issues.get((repo, v['n']))
            if not i:
                return {'repository': {'issueOrPullRequest': {}}}
            return {'repository': {'issueOrPullRequest': {'projectItems': {'nodes': [
                {'id': self.item(repo, v['n']), 'project': {'id': self.b.id},
                 'fieldValueByName': {'name': i['col'], 'optionId': self.b.option.get(i['col'])}}]}}}}
        if 's: issueOrPullRequest' in q:  # Executor.live_state
            return {'repository': {'s': {'state': self.pr_state}}}
        if 'closingIssuesReferences' in q:  # Executor.closing_issues
            return {'repository': {'pullRequest': {'closingIssuesReferences': {'nodes': [
                {'number': n, 'repository': {'nameWithOwner': r}} for r, n in self.closes]}}}}
        raise AssertionError(f'unexpected query {q[:80]}')

    def move_card(self, g, item, col, sh=None, *, n, b=None, repo=None, kind='pr', frm=None, expect=None, **kw):
        if self.fail:
            raise self.fail
        key = next(k for k in self.issues if self.item(*k) == item)
        assert expect == (ACTIVE,) and self.issues[key]['col'] in expect
        self.moves.append((repo, n, frm, col, kind))
        self.issues[key]['col'] = col


def _ex(w, monkeypatch, held=lambda c: False, dry=False):
    monkeypatch.setattr(board, 'move_card', w.move_card)
    ex = W.Executor(g={'gql': w.gql}, dry=dry, sh=lambda argv: '')
    ex.held_launch = held
    return ex


def _acts(repo, n=CLOSED_PR):
    p = {'action': 'closed', 'repository': {'full_name': repo},
         'pull_request': {'number': n, 'merged': False, 'base': {'ref': 'main'},
                          'head': {'ref': 'fix-x', 'repo': {'full_name': repo}}}}
    return [a for a in W.classify('pull_request', p, poke=False) if a.kind == 'closed_issue']


def _run(w, ex):
    acts = _acts(w.repo)
    assert len(acts) == 1
    for a in acts:
        ex.run(a)
    return acts


# -- the action -----------------------------------------------------------------------------

@pytest.mark.parametrize('repo', [PLAT, TS, METH])
def test_a_close_without_a_merge_makes_both_actions_in_order(repo):
    p = {'action': 'closed', 'repository': {'full_name': repo},
         'pull_request': {'number': 7, 'merged': False, 'base': {'ref': 'main'}, 'head': {'ref': 'x'}}}
    assert [a.kind for a in W.classify('pull_request', p, poke=False)] == ['closed', 'closed_issue']


def test_a_merge_makes_no_closed_issue_action():
    p = {'action': 'closed', 'repository': {'full_name': PLAT},
         'pull_request': {'number': 7, 'merged': True, 'base': {'ref': 'main'}, 'head': {'ref': 'x', 'sha': 'a' * 40}}}
    assert 'closed_issue' not in [a.kind for a in W.classify('pull_request', p, poke=False)]


# -- the matrix -----------------------------------------------------------------------------

CARDS = {
    'open in Active, no other PR': (dict(col=ACTIVE), BACKLOG),
    'open in Active, another open PR': (dict(col=ACTIVE, prs=[(1200, 'OPEN')]), ACTIVE),
    'open in Active, another PR closed': (dict(col=ACTIVE, prs=[(1200, 'CLOSED')]), BACKLOG),
    'open in Active, another PR merged': (dict(col=ACTIVE, prs=[(1200, 'MERGED')]), BACKLOG),
    'open in Active, PR list cut short': (dict(col=ACTIVE, partial=True), ACTIVE),
    'closed in Active': (dict(col=ACTIVE, state='CLOSED'), ACTIVE),
    'open in Backlog': (dict(col=BACKLOG), BACKLOG),
    'open in Triage': (dict(col=board.TRIAGE), board.TRIAGE),
    'open in Needs Input': (dict(col=board.NEEDS_INPUT), board.NEEDS_INPUT),
}
MATRIX = [(b, repo, k) for b, repo in ((P4, PLAT), (P6, TS), (P6, METH)) for k in CARDS]


@pytest.mark.parametrize('b, repo, case', MATRIX, ids=[f"project {b.number}-{r}-{k}" for b, r, k in MATRIX])
def test_the_matrix(b, repo, case, monkeypatch):
    spec, want = CARDS[case]
    w = World(b, repo)
    w.issue(836, **spec)
    _run(w, _ex(w, monkeypatch))
    assert w.issues[(repo, 836)]['col'] == want
    assert w.moves == ([(repo, 836, ACTIVE, BACKLOG, 'issue')] if want != spec['col'] else [])


def test_the_incident_platform_1099_and_836(monkeypatch):
    """Done when (1): the open linked issue leaves Active for Backlog."""
    w = World(P4, PLAT)
    w.issue(836, ACTIVE)
    ex = _ex(w, monkeypatch)
    _run(w, ex)
    assert w.moves == [(PLAT, 836, ACTIVE, BACKLOG, 'issue')], (ex.done, ex.errors)


def test_another_open_pr_keeps_the_issue_in_active(monkeypatch):
    """Done when (2): the issue stays in Active when another open PR still closes it."""
    w = World(P4, PLAT)
    w.issue(836, ACTIVE, prs=[(1200, 'OPEN')])
    ex = _ex(w, monkeypatch)
    _run(w, ex)
    assert w.moves == [] and w.issues[(PLAT, 836)]['col'] == ACTIVE
    assert any('open PR #1200 closes it' in line for line in ex.done)


def test_each_issue_of_the_pr_is_decided_on_its_own(monkeypatch):
    w = World(P4, PLAT)
    w.issue(836, ACTIVE)
    w.issue(837, ACTIVE, prs=[(1200, 'OPEN')])
    w.issue(838, ACTIVE)
    _run(w, _ex(w, monkeypatch))
    assert [m[1] for m in w.moves] == [836, 838]


# -- interleaving, duplicates and failures --------------------------------------------------

def test_a_close_event_after_a_reopen_moves_nothing(monkeypatch):
    """AGENTS.md class 5: the PR is open again, so it still closes the issue."""
    w = World(P4, PLAT, pr_state='OPEN')
    w.issue(836, ACTIVE)
    _run(w, _ex(w, monkeypatch))
    assert w.moves == []


def test_the_same_event_twice_moves_once(monkeypatch):
    w = World(P4, PLAT)
    w.issue(836, ACTIVE)
    ex = _ex(w, monkeypatch)
    _run(w, ex)
    _run(w, ex)
    assert w.moves == [(PLAT, 836, ACTIVE, BACKLOG, 'issue')]


def test_a_new_open_pr_seen_in_the_fresh_read_keeps_the_issue(monkeypatch):
    """AGENTS.md class 1: a new PR that closes the issue opens between the event and the read."""
    w = World(P4, PLAT)
    w.issue(836, ACTIVE)
    w.before_item_read = lambda w: w.issues[(PLAT, 836)]['prs'].append((1201, 'OPEN'))
    _run(w, _ex(w, monkeypatch))
    assert w.moves == []


def test_a_reopen_between_the_stale_check_and_the_fresh_read_keeps_the_issue(monkeypatch):
    """Codex on PR #686 (AGENTS.md class 1): the PR reopens after stale() read it closed. The
    fresh card read shows it open, and it still closes the issue: no move."""
    w = World(P4, PLAT)
    w.issue(836, ACTIVE)
    w.before_item_read = lambda w: setattr(w, 'pr_state', 'OPEN')
    ex = _ex(w, monkeypatch)
    _run(w, ex)
    assert w.moves == [] and w.issues[(PLAT, 836)]['col'] == ACTIVE
    assert any(f'open PR #{CLOSED_PR} closes it' in l for l in ex.done)


def test_a_card_moved_on_before_the_fresh_read_stays(monkeypatch):
    """AGENTS.md class 1: the card read by card_direct says Active; the item read says Triage."""
    w = World(P4, PLAT)
    w.issue(836, ACTIVE)
    w.before_item_read = lambda w: w.issues[(PLAT, 836)].update(col=board.TRIAGE)
    _run(w, _ex(w, monkeypatch))
    assert w.moves == [] and w.issues[(PLAT, 836)]['col'] == board.TRIAGE


def test_a_launch_in_flight_leaves_the_issue_alone(monkeypatch):
    w = World(P6, TS)
    w.issue(836, ACTIVE)
    _run(w, _ex(w, monkeypatch, held=lambda c: c['n'] == 836))
    assert w.moves == []


def test_a_dry_run_moves_nothing(monkeypatch):
    w = World(P4, PLAT)
    w.issue(836, ACTIVE)
    ex = _ex(w, monkeypatch, dry=True)
    _run(w, ex)
    assert w.moves == [] and any('would move tangentcode/platform#836 Active -> Backlog' in l for l in ex.done)


def test_a_failed_move_records_no_move_and_a_rerun_moves_it(monkeypatch):
    """AGENTS.md class 3: a failed move leaves the card in Active, so a replay tries again."""
    w = World(P4, PLAT)
    w.issue(836, ACTIVE)
    w.fail = RuntimeError('boom')
    ex = _ex(w, monkeypatch)
    monkeypatch.setattr(ex, 'wake', lambda *a, **k: None)
    _run(w, ex)
    assert w.moves == [] and w.issues[(PLAT, 836)]['col'] == ACTIVE
    assert not any('moved tangentcode/platform#836' in l for l in ex.done)
    assert any('closed_issue' in e for e in ex.errors)
    w.fail = None
    _run(w, _ex(w, monkeypatch))
    assert w.moves == [(PLAT, 836, ACTIVE, BACKLOG, 'issue')]


def test_a_harmless_skip_is_no_error(monkeypatch):
    w = World(P4, PLAT)
    w.issue(836, ACTIVE)
    w.fail = harmless.Skip('archived')
    ex = _ex(w, monkeypatch)
    _run(w, ex)
    assert ex.errors == []


def test_an_issue_of_another_repo_with_the_same_number_is_not_touched(monkeypatch):
    """AGENTS.md class 4: "Fixes tangentcode/methodology#836" on a tangentswarm PR is not
    tangentswarm#836, and the methodology card is not moved from the tangentswarm close."""
    w = World(P6, TS)
    w.issue(836, ACTIVE, repo=METH)
    w.issues[(TS, 836)] = dict(col=ACTIVE, state='OPEN', prs=[], partial=False)  # not closed by the PR
    _run(w, _ex(w, monkeypatch))
    assert w.moves == []
    assert w.issues[(METH, 836)]['col'] == ACTIVE and w.issues[(TS, 836)]['col'] == ACTIVE


def test_a_manager_board_is_left_to_its_bot(monkeypatch):
    monkeypatch.setattr(P6, 'flow', board.FLOW_MANAGER)
    w = World(P6, TS)
    w.issue(836, ACTIVE)
    _run(w, _ex(w, monkeypatch))
    assert w.moves == []


def test_no_backlog_column_leaves_the_issue(monkeypatch):
    w = World(P4, PLAT)
    w.issue(836, ACTIVE)
    monkeypatch.setattr(P4, 'option', {k: v for k, v in P4.option.items() if k != BACKLOG})
    _run(w, _ex(w, monkeypatch))
    assert w.moves == []
