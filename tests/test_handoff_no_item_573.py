"""tangentswarm #573: the ready-for-review handoff of tangentstorm/b4-gd #14 and #15 found no
item of Project 8 and passed item id None to `gh project item-edit` (2026-12-13). A handoff
that finds no board item adds the PR to its repo's board first, then sets the status. No status
move calls GitHub with no item id: it fails with "not on project N". No network."""
import json

import pytest
from tangentswarm import board, boards, eventdb, harmless, launcher
from tangentswarm import webhook as W

TANCO, B4, B4GD = 'tangentcode/tanco', 'tangentstorm/b4', 'tangentstorm/b4-gd'
ALREADY = 'gh project item-add...: GraphQL: Content already exists in this project (addProjectV2ItemById)'
H = 'a' * 40
EDIT, ADD = ['gh', 'project', 'item-edit'], ['gh', 'project', 'item-add']


@pytest.fixture
def b8(monkeypatch):
    b = board.Board(8, 'PVT_8', 'F8', {c: f'o8-{c}' for c in board.COLUMNS}, [TANCO, B4, B4GD], False,
                    owner='tangentcode', window_code={B4: 'b4'})
    monkeypatch.setattr(board, 'BOARDS', [board.DEFAULT, b])
    return b


@pytest.fixture
def rows(monkeypatch):
    """The event rows of the board moves (eventdb.log_event), not written anywhere."""
    out = []
    monkeypatch.setattr(eventdb, 'log_event', lambda event, **kw: out.append(dict(kw, event=event)))
    return out


def node(b, item, repo, n, col=None):
    return {'id': item, 'isArchived': False,
            'fieldValueByName': {'name': col, 'optionId': b.option[col]} if col else None,
            'content': {'__typename': 'PullRequest', 'number': n, 'repository': {'nameWithOwner': repo}}}


class World:
    """Project 8 as GitHub serves it: the PR's own projectItems is empty for a repo of another
    owner, and the cards are in the project's own items (`cards`). gh adds and moves them."""

    def __init__(self, b, cards=(), add_error=None, on_add=None, edit_error=None):
        self.b, self.cards, self.calls = b, list(cards), []
        self.add_error, self.on_add, self.edit_error = add_error, on_add, edit_error

    def gql(self, q, **v):
        if q == boards.CONTENT_ITEMS_Q:
            repo = v['search'].removeprefix('repo:')
            return {'node': {'items': {'nodes': [c for c in self.cards
                                                 if c['content']['repository']['nameWithOwner'] == repo],
                                       'pageInfo': {'hasNextPage': False, 'endCursor': None}}}}
        return {'repository': {'issueOrPullRequest': {'state': 'OPEN', 'projectItems': {'nodes': []}}}}

    def gh(self, argv):
        self.calls.append(argv)
        if argv[:3] == ADD:
            if self.on_add:
                self.on_add()
            if self.add_error:
                raise RuntimeError(self.add_error)
            url = argv[argv.index('--url') + 1].split('/')
            self.cards.append(node(self.b, 'NEW', f'{url[3]}/{url[4]}', int(url[6])))
            return json.dumps({'id': 'NEW'})
        if argv[:3] == EDIT:
            if self.edit_error:
                raise RuntimeError(self.edit_error)
            item, opt = argv[argv.index('--id') + 1], argv[-1]
            col = next(c for c, o in self.b.option.items() if o == opt)
            for c in self.cards:
                if c['id'] == item:
                    c['fieldValueByName'] = {'name': col, 'optionId': opt}
        return ''

    def moves(self):
        return [(a[a.index('--id') + 1], a[-1]) for a in self.calls if a[:3] == EDIT]

    def adds(self):
        return [a for a in self.calls if a[:3] == ADD]

    def executor(self, monkeypatch):
        ex = W.Executor(g={'gql': self.gql}, sh=self.gh)
        ex.woken, ex.asked = [], []
        monkeypatch.setattr(ex, 'wake', lambda n, why, key=None, now=None: ex.woken.append(why))
        monkeypatch.setattr(ex, 'pr_full', lambda n: {'headRefOid': H, 'isDraft': False, 'state': 'OPEN'})
        monkeypatch.setattr(ex, 'ask_codex', lambda n, head, full, **kw: ex.asked.append((n, kw.get('item'))))
        ex.gh_sleep = lambda s: None
        return ex


def ready(n=14, repo=B4GD, **args):
    return W.Action('handoff', n, 'ready for review', dict(head=H, repo=repo, board=8, **args))


# -- the handoff adds the PR to its repo's board, then sets the status -------------------------------

def test_a_handoff_of_a_pr_that_is_not_on_the_board_adds_it_then_sets_the_status(monkeypatch, b8, rows):
    """The b4-gd #14 failure: no item of Project 8. The add comes first, then the move."""
    w = World(b8)
    ex = w.executor(monkeypatch)
    ex.run(ready())
    assert ex.errors == [] and ex.woken == []
    add, = w.adds()
    # the repo's board (Project 8 for b4-gd) and the board's owner, never the repo's
    assert add[3:] == ['8', '--owner', 'tangentcode', '--url', f'https://github.com/{B4GD}/pull/14', '--format', 'json']
    assert w.moves() == [('NEW', b8.option[board.AUTO_REVIEW])]
    assert w.calls.index(add) < min(i for i, a in enumerate(w.calls) if a[:3] == EDIT)
    assert ex.asked == [(14, 'NEW')]
    assert not [a for a in w.calls if 'None' in a or None in a]  # no call names item None
    assert [(r['action'], r.get('error'), r['detail']['item'], r['repo']) for r in rows if r['event'] == 'move'] \
        == [(board.AUTO_REVIEW, None, 'NEW', B4GD)]


def test_a_handoff_whose_card_comes_between_the_read_and_the_add_uses_that_card(monkeypatch, b8, rows):
    """Class 1: a bot adds the card after the handoff read no item. The add says "already
    exists"; the card is read again and its column counts."""
    w = World(b8, add_error=ALREADY)
    w.on_add = lambda: w.cards.append(node(b8, 'BOT14', B4GD, 14, board.IN_PROGRESS))
    ex = w.executor(monkeypatch)
    ex.run(ready())
    assert ex.errors == [] and ex.woken == [] and len(w.adds()) == 1
    assert w.moves() == [('BOT14', b8.option[board.AUTO_REVIEW])] and ex.asked == [(14, 'BOT14')]


def test_a_card_that_came_in_needs_input_is_not_moved_by_the_handoff(monkeypatch, b8, rows):
    """Class 1: the card that the add found is in a column the handoff never leaves."""
    w = World(b8, add_error=ALREADY)
    w.on_add = lambda: w.cards.append(node(b8, 'BOT14', B4GD, 14, board.NEEDS_INPUT))
    ex = w.executor(monkeypatch)
    ex.run(ready())
    assert ex.errors == [] and w.moves() == [] and ex.asked == []
    assert any(f'card in {board.NEEDS_INPUT}: not moved' in d for d in ex.done)


def test_the_same_handoff_twice_adds_and_moves_the_card_once(monkeypatch, b8, rows):
    """Class 5: a duplicate ready_for_review delivery finds the card in Auto Review."""
    w = World(b8)
    ex = w.executor(monkeypatch)
    ex.run(ready())
    ex.run(ready())
    assert ex.errors == [] and len(w.adds()) == 1
    assert w.moves() == [('NEW', b8.option[board.AUTO_REVIEW])]


def test_a_handoff_does_not_take_the_card_of_the_same_number_in_another_repo(monkeypatch, b8, rows):
    """Class 4: b4 #14 has a card; b4-gd #14 has none. The b4 card is not moved."""
    w = World(b8, cards=[node(b8, 'B4-14', B4, 14, board.IN_PROGRESS)])
    ex = w.executor(monkeypatch)
    ex.run(ready())
    assert ex.errors == [] and len(w.adds()) == 1
    assert w.moves() == [('NEW', b8.option[board.AUTO_REVIEW])]
    assert [c['fieldValueByName']['name'] for c in w.cards if c['id'] == 'B4-14'] == [board.IN_PROGRESS]
    assert [r['repo'] for r in rows if r['event'] == 'move'] == [B4GD]


def test_a_failed_add_moves_nothing_and_records_no_move(monkeypatch, b8, rows):
    """Class 3: the add fails, so no status is set, no move row says done, and no Codex ask is
    made. The error is reported; a redelivery tries again and completes."""
    w = World(b8, add_error='gh project item-add...: HTTP 502')
    ex = w.executor(monkeypatch)
    ex.run(ready())
    assert len(ex.errors) == 1 and 'HTTP 502' in ex.errors[0] and len(ex.woken) == 1
    assert w.moves() == [] and ex.asked == [] and not [r for r in rows if r['event'] == 'move']
    w.add_error = None
    ex2 = w.executor(monkeypatch)
    ex2.run(ready())
    assert ex2.errors == [] and w.moves() == [('NEW', b8.option[board.AUTO_REVIEW])]


def test_an_add_that_says_already_there_with_no_item_found_fails_with_a_clear_message(monkeypatch, b8, rows):
    """Class 3: GitHub says the card exists, but no item of Project 8 is found: no move."""
    w = World(b8, add_error=ALREADY)
    ex = w.executor(monkeypatch)
    ex.run(ready())
    assert len(ex.errors) == 1 and f'{harmless.ALREADY_ON_BOARD}, but no item of Project 8' in ex.errors[0]
    assert w.moves() == [] and not [a for a in w.calls if 'None' in a]


def test_a_failed_status_move_after_the_add_records_the_failure(monkeypatch, b8, rows):
    """Class 3: the add works and the move fails. The row has the error, and no Codex ask goes out."""
    w = World(b8, edit_error='gh project item-edit...: HTTP 502')
    ex = w.executor(monkeypatch)
    ex.run(ready())
    assert len(ex.errors) == 1 and ex.asked == []
    move, = [r for r in rows if r['event'] == 'move']
    assert 'HTTP 502' in move['error'] and move['detail']['item'] == 'NEW'


def test_a_push_with_no_card_and_a_dry_run_add_nothing(monkeypatch, b8, rows):
    w = World(b8)
    ex = w.executor(monkeypatch)
    ex.run(ready(push=True))
    assert w.calls == [] and any('a push with no card: not moved' in d for d in ex.done)
    ex = w.executor(monkeypatch)
    ex.dry = True
    ex.run(ready())
    assert w.calls == [] and any('would add #14 to Project 8' in d for d in ex.done)


def test_a_handoff_of_a_pr_with_a_card_adds_nothing(monkeypatch, b8, rows):
    w = World(b8, cards=[node(b8, 'PR14', B4GD, 14, board.IN_PROGRESS)])
    ex = w.executor(monkeypatch)
    ex.run(ready())
    assert ex.errors == [] and w.adds() == [] and w.moves() == [('PR14', b8.option[board.AUTO_REVIEW])]


# -- a worker PR gets its card on the repo's board when it opens ----------------------------------

@pytest.mark.parametrize('draft,col', [(True, board.IN_PROGRESS), (False, board.AUTO_REVIEW)])
def test_a_new_pr_of_a_project_8_repo_gets_its_card_on_project_8(monkeypatch, b8, rows, draft, col):
    acts = W.classify('pull_request', {'action': 'opened', 'repository': {'full_name': B4GD},
                                       'pull_request': {'number': 14, 'draft': draft, 'base': {'ref': 'main'},
                                                        'head': {'sha': H, 'ref': 'w', 'repo': {'full_name': B4GD}}}}, poke=False)
    card, = [a for a in acts if a.kind == 'card']
    assert card.args.get('repo') == B4GD
    w = World(b8)
    ex = w.executor(monkeypatch)
    monkeypatch.setattr(ex, 'one_active', lambda n: None)
    monkeypatch.setattr(board, 'make_draft', lambda *a, **k: None)
    ex.run(card)
    add, = w.adds()
    assert add[3:6] == ['8', '--owner', 'tangentcode'] and add[add.index('--url') + 1].endswith(f'{B4GD}/pull/14')
    assert w.moves() == [('NEW', b8.option[col])]


# -- no status move calls GitHub with no item id ---------------------------------------------------

@pytest.mark.parametrize('item', [None, '', 'None', ' '])
def test_move_card_refuses_a_move_with_no_item_before_any_call(b8, rows, item):
    calls = []
    with pytest.raises(board.NotOnBoard, match=f'{B4GD}#14 is not on project 8'):
        board.move_card({}, item, board.AUTO_REVIEW, calls.append, n=14, b=b8, repo=B4GD)
    assert calls == []
    row, = rows  # the row says what happened: an error, not a move (class 3)
    assert row['event'] == 'move' and row['error'].startswith('NotOnBoard:') and row['repo'] == B4GD


@pytest.mark.parametrize('item', [None, 'None'])
def test_a_project_4_move_and_a_retried_move_refuse_no_item_too(rows, item):
    calls, moved = [], []
    g = {'move': lambda i, c: moved.append(i), 'OPT': board.OPTION, 'project_id': lambda: 'P4', 'STATUS_FIELD': 'F4'}
    with pytest.raises(board.NotOnBoard, match=f'{board.DEFAULT.repos[0]}#7 is not on project {board.DEFAULT.number}'):
        board.move_card(g, item, board.AUTO_REVIEW, calls.append, n=7)
    with pytest.raises(board.NotOnBoard):  # the handoff's mover (sleep given)
        board.move_card(g, item, board.AUTO_REVIEW, calls.append, n=7, sleep=lambda s: None,
                        expect=(board.IN_PROGRESS,))
    with pytest.raises(board.NotOnBoard):
        board._move(g, item, board.AUTO_REVIEW, calls.append)
    assert calls == [] and moved == []


def test_the_launchers_status_call_refuses_no_item():
    calls = []
    la = launcher.Launcher.__new__(launcher.Launcher)
    la.sh = lambda *a: calls.append(a)
    with pytest.raises(board.NotOnBoard, match='is not on project'):
        la.set_status(None, board.IN_PROGRESS)
    assert calls == []


def test_a_real_item_id_still_moves(b8, rows):
    calls = []
    board.move_card({}, 'PVTI_1', board.AUTO_REVIEW, calls.append, n=14, b=b8, repo=B4GD)
    assert [c[c.index('--id') + 1] for c in calls if c[:3] == EDIT] == ['PVTI_1']
    assert [r.get('error') for r in rows] == [None]
