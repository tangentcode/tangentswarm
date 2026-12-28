"""tangentswarm #217 stage 2: the swarm's own board store, built from the events DB and
checked against a GitHub read (no network: gql is a fake)."""
import json
import threading
import time
from datetime import datetime, timezone

import pytest

from tangentswarm import board, boardstore, eventdb

B4 = board.DEFAULT
B6 = next(b for b in board.BOARDS if b.number == 6)
T = 1_800_000_000.0


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat().replace('+00:00', 'Z')


@pytest.fixture
def ev(tmp_path):
    return eventdb.EventStore(str(tmp_path / 'events.sqlite'))


@pytest.fixture
def st(tmp_path):
    return boardstore.Store(str(tmp_path / 'store.sqlite'))


_n = [0]


def hook(ev, event, payload, delivery=None):
    _n[0] += 1
    delivery = delivery or f'd{_n[0]}'
    return ev.add_received(delivery, event, payload, {}, json.dumps(payload).encode(), True)


def item(ev, item_id, action, at, b=B4, to=None, frm=None, content='C1', kind='PullRequest', field=None,
         delivery=None):
    p = {'action': action, 'projects_v2_item': {'node_id': item_id, 'project_node_id': b.id,
                                                'content_node_id': content, 'content_type': kind,
                                                'updated_at': iso(at)}}
    if action == 'edited':
        fv = {'field_node_id': field or b.status_field, 'field_name': 'Status' if field is None else 'Size'}
        if to is not None:
            fv['to'] = {'id': b.option[to], 'name': to}
        if frm is not None:
            fv['from'] = {'id': b.option[frm], 'name': frm}
        p['changes'] = {'field_value': fv}
    return hook(ev, 'projects_v2_item', p, delivery)


def content(ev, kind, action, node, number, repo, at):
    key = 'pull_request' if kind == 'pull_request' else 'issue'
    obj = {'node_id': node, 'number': number, 'updated_at': iso(at), 'closed_at': iso(at)}
    return hook(ev, kind, {'action': action, key: obj, 'repository': {'full_name': repo}})


def gh_board(items):
    """A fake gql that serves items [(item id, place, kind, repo, number, content)] in pages of 2."""
    calls = []

    def gql(q, c=None):
        calls.append(c)
        start = int(c or 0)
        page = items[start:start + 2]
        nodes = [{'id': i, 'isArchived': False,
                  'fieldValueByName': {'name': p, 'optionId': None} if p else None,
                  'content': {'__typename': k, 'id': cn, 'number': n, 'state': 'OPEN',
                              'repository': {'nameWithOwner': r}}} for i, p, k, r, n, cn in page]
        more = start + 2 < len(items)
        return {'organization': {'projectV2': {'items': {'nodes': nodes, 'pageInfo': {
            'hasNextPage': more, 'endCursor': str(start + 2) if more else None}}}}}
    gql.calls = calls
    return gql


def test_webhook_moves_build_the_board(ev, st):
    item(ev, 'I1', 'created', T)
    item(ev, 'I1', 'edited', T + 1, to=board.BACKLOG)
    item(ev, 'I1', 'edited', T + 2, to=board.IN_PROGRESS, frm=board.BACKLOG)
    content(ev, 'pull_request', 'opened', 'C1', 12, 'tangentcode/platform', T + 3)
    assert boardstore.update(st, ev) == 4
    c = st.card('I1')
    assert (c['place'], c['repo'], c['number'], c['board']) == (board.IN_PROGRESS, 'tangentcode/platform', 12, 4)
    moves = [(m['frm'], m['dest']) for m in reversed(st.view(4)['moves'])]
    assert moves == [(None, board.BACKLOG), (board.BACKLOG, board.IN_PROGRESS)]
    places = {p['name']: [x['number'] for x in p['cards']] for p in st.view(4)['places']}
    assert places[board.IN_PROGRESS] == [12] and places[board.BACKLOG] == []
    assert boardstore.update(st, ev) == 0  # the cursor moved: nothing is read twice


def test_an_older_move_delivered_late_is_ignored_and_a_duplicate_changes_nothing(ev, st):
    """Class 5: out of order and twice."""
    item(ev, 'I1', 'created', T)
    item(ev, 'I1', 'edited', T + 20, to=board.READY, delivery='new')
    item(ev, 'I1', 'edited', T + 10, to=board.AUTO_REVIEW, delivery='old')  # older, arrives later
    item(ev, 'I1', 'edited', T + 20, to=board.READY, delivery='new')       # GitHub sent it again
    boardstore.update(st, ev)
    assert st.card('I1')['place'] == board.READY
    assert len(st.view(4)['moves']) == 1
    # a redelivery written after a fold is still a no-op
    item(ev, 'I1', 'edited', T + 20, to=board.READY)
    boardstore.update(st, ev)
    assert len(st.view(4)['moves']) == 1


def test_only_the_status_field_moves_a_card(ev, st):
    item(ev, 'I1', 'created', T)
    item(ev, 'I1', 'edited', T + 1, to=board.BACKLOG)
    item(ev, 'I1', 'edited', T + 2, to=board.DONE, field='PVTF_size')  # another field
    item(ev, 'I1', 'reordered', T + 3)
    boardstore.update(st, ev)
    assert st.card('I1')['place'] == board.BACKLOG


def test_delete_archive_and_restore(ev, st):
    item(ev, 'I1', 'edited', T + 1, to=board.BACKLOG)
    item(ev, 'I1', 'archived', T + 2)
    boardstore.update(st, ev)
    assert st.card('I1')['gone'] == 1
    assert all(not p['cards'] for p in st.view(4)['places'])
    item(ev, 'I1', 'restored', T + 3)
    boardstore.update(st, ev)
    assert (st.card('I1')['gone'], st.card('I1')['place']) == (0, board.BACKLOG)


def test_a_card_on_an_unknown_board_is_not_stored(ev, st):
    p = {'action': 'created', 'projects_v2_item': {'node_id': 'X', 'project_node_id': 'PVT_other',
                                                   'updated_at': iso(T)}}
    hook(ev, 'projects_v2_item', p)
    boardstore.update(st, ev)
    assert st.card('X') is None


def test_same_number_in_two_repos_does_not_collide(ev, st):
    """Class 4: tangentswarm#5 and methodology#5 on board 6; closing one leaves the other open."""
    item(ev, 'A', 'edited', T, b=B6, to=board.BACKLOG, content='CA', kind='Issue')
    item(ev, 'B', 'edited', T, b=B6, to=board.BACKLOG, content='CB', kind='Issue')
    content(ev, 'issues', 'opened', 'CA', 5, 'tangentcode/tangentswarm', T + 1)
    content(ev, 'issues', 'opened', 'CB', 5, 'tangentcode/methodology', T + 1)
    content(ev, 'issues', 'closed', 'CA', 5, 'tangentcode/tangentswarm', T + 2)
    boardstore.update(st, ev)
    a, b = st.card('A'), st.card('B')
    assert (a['repo'], a['open']) == ('tangentcode/tangentswarm', 0)
    assert (b['repo'], b['open']) == ('tangentcode/methodology', 1)
    # a late "reopened" older than the close does not reopen it (class 5)
    content(ev, 'issues', 'reopened', 'CA', 5, 'tangentcode/tangentswarm', T + 1.5)
    boardstore.update(st, ev)
    assert st.card('A')['open'] == 0


def test_swarm_moves_apply_only_to_known_cards_on_their_board_and_only_when_they_worked(ev, st):
    item(ev, 'I1', 'edited', T, to=board.AUTO_REVIEW)
    ev.add_event('board', 'move', action=board.READY, pr=7, repo='tangentcode/platform',
                 detail={'item': 'I1', 'col': board.READY, 'board': 4}, now=T + 5)
    ev.add_event('board', 'move', action=board.DONE, pr=8, detail={'item': 'NEW', 'col': board.DONE, 'board': 4},
                 now=T + 5)
    ev.add_event('board', 'move', action=board.DONE, pr=7, detail={'item': 'I1', 'col': board.DONE, 'board': 6},
                 now=T + 6)
    ev.add_event('board', 'move', action=board.DONE, pr=7, error='HTTPError: 502',
                 detail={'item': 'I1', 'col': board.DONE, 'board': 4}, now=T + 7)
    boardstore.update(st, ev)
    c = st.card('I1')
    assert (c['place'], c['repo'], c['number']) == (board.READY, 'tangentcode/platform', 7)
    # Codex on PR #349: a swarm move of a card the store does not have yet makes the card
    assert (st.card('NEW')['place'], st.card('NEW')['board']) == (board.DONE, 4)
    # hr-gate rows carry no board number
    ev.add_event('hr-gate', 'move', action=board.HUMAN_REVIEW, detail={'item': 'I1', 'col': board.HUMAN_REVIEW},
                 now=T + 8)
    boardstore.update(st, ev)
    assert st.card('I1')['place'] == board.HUMAN_REVIEW
    # the webhook echo of the Ready move, stamped before the hr-gate move, does not undo it
    item(ev, 'I1', 'edited', T + 5, to=board.READY, frm=board.AUTO_REVIEW)
    boardstore.update(st, ev)
    assert st.card('I1')['place'] == board.HUMAN_REVIEW


def test_two_updaters_never_fold_the_same_rows(ev, tmp_path):
    """Class 2: the cursor is read and written under one write lock."""
    path = str(tmp_path / 'store.sqlite')
    a, b = boardstore.Store(path), boardstore.Store(path)
    for i in range(5):
        item(ev, f'I{i}', 'edited', T + i, to=board.BACKLOG)
    inside, release = threading.Event(), threading.Event()
    real = ev.rows

    def slow(*args, **kw):
        inside.set()
        release.wait(5)
        return real(*args, **kw)
    ev.rows = slow
    got = {}
    t = threading.Thread(target=lambda: got.setdefault('a', boardstore.update(a, ev)))
    t.start()
    assert inside.wait(5)
    ev.rows = real
    u = threading.Thread(target=lambda: got.setdefault('b', boardstore.update(b, ev)))
    u.start()
    time.sleep(0.2)
    assert u.is_alive()  # b waits for a's transaction
    release.set()
    t.join(5)
    u.join(5)
    assert got == {'a': 5, 'b': 0}
    assert len(a.view(4)['moves']) == 5


def board4(*rows):
    return [(i, p, 'PullRequest', 'tangentcode/platform', n, f'C{i}') for i, p, n in rows]


def test_seed_then_check_matches(ev, st):
    gql = gh_board(board4(('I1', board.BACKLOG, 1), ('I2', board.READY, 2), ('I3', None, 3)))
    assert boardstore.seed(st, ev, gql, B4, now=lambda: T) == 3
    assert gql.calls == [None, '2']
    item(ev, 'I2', 'edited', T + 100, to=board.STAGING, frm=board.READY, content='CI2')
    gql2 = gh_board(board4(('I1', board.BACKLOG, 1), ('I2', board.STAGING, 2), ('I3', None, 3)))
    res = boardstore.check(st, ev, gql2, B4, now=lambda: T + 1000)
    assert res['match'] and res['diffs'] == [] and res['cards'] == 3
    assert boardstore.say(res) == 'board 4: the store matches the GitHub board (3 open cards)'
    last = st.last_check(4)
    assert last['match'] == 1 and last['cards'] == 3
    rows = ev.rows("event='store-check'")
    assert rows and rows[-1]['action'] == 'match' and rows[-1]['source'] == 'board-store'


def test_check_names_the_first_difference(ev, st):
    boardstore.seed(st, ev, gh_board(board4(('I1', board.BACKLOG, 1), ('I2', board.READY, 2),
                                            ('I4', board.DONE, 4))), B4, now=lambda: T)
    content(ev, 'pull_request', 'closed', 'CI4', 4, 'tangentcode/platform', T + 50)
    # GitHub moved I1 with no event; I3 is new on GitHub; I2 left the open board; I4 closed in the store
    gql = gh_board(board4(('I1', board.ACTIVE, 1), ('I3', board.TRIAGE, 3), ('I4', board.DONE, 4)))
    res = boardstore.check(st, ev, gql, B4, now=lambda: T + 1000)
    assert not res['match']
    assert res['diffs'] == [
        'tangentcode/platform#1 is in Active on GitHub, in Backlog in the store',
        'tangentcode/platform#2 is in Ready in the store, but it is not an open card on GitHub',
        'tangentcode/platform#3 is in Triage on GitHub; the store does not have the card',
        'tangentcode/platform#4 is in Done on GitHub; the store has it closed',
    ]
    assert res['first'] == res['diffs'][0]
    assert boardstore.say(res).startswith('board 4: 4 differences; first: tangentcode/platform#1 is in Active')
    assert st.last_check(4)['match'] == 0
    # the check never moves a card to what GitHub says: the store stays a check
    assert st.card('I1')['place'] == board.BACKLOG


def test_a_move_while_the_read_runs_is_not_a_difference(ev, st):
    """Class 1: the event that comes in during the read is folded before the compare."""
    boardstore.seed(st, ev, gh_board(board4(('I1', board.READY, 1))), B4, now=lambda: T)
    seen = gh_board(board4(('I1', board.READY, 1)))  # the read saw the card before the move

    def gql(q, c=None):
        item(ev, 'I1', 'edited', T + 1001, to=board.STAGING, frm=board.READY, content='CI1')
        return seen(q, c)
    res = boardstore.check(st, ev, gql, B4, now=lambda: T + 1000)
    assert res['match'] and res['during'] == ['tangentcode/platform#1']


def test_a_failed_read_records_no_check(ev, st):
    """Class 3: no result without the read."""
    boardstore.seed(st, ev, gh_board(board4(('I1', board.READY, 1))), B4, now=lambda: T)

    def boom(q, c=None):
        raise RuntimeError('502')
    with pytest.raises(RuntimeError):
        boardstore.check(st, ev, boom, B4, now=lambda: T + 1000)
    assert st.last_check(4) is None
    assert ev.rows("event='store-check'") == []


def test_a_failed_seed_read_keeps_the_board(ev, st):
    item(ev, 'I1', 'edited', T, to=board.BACKLOG)
    boardstore.update(st, ev)

    def boom(q, c=None):
        raise RuntimeError('502')
    with pytest.raises(RuntimeError):
        boardstore.seed(st, ev, boom, B4, now=lambda: T + 10)
    assert st.card('I1')['place'] == board.BACKLOG and st.seeded(4) is None


def test_check_needs_a_seed(ev, st):
    with pytest.raises(boardstore.NotSeeded):
        boardstore.check(st, ev, gh_board([]), B4)


def test_github_read_skips_archived_closed_and_draft_items():
    def gql(q, c=None):
        assert 'projectV2(number:6)' in q and 'organization(login:"tangentcode")' in q
        nodes = [
            {'id': 'a', 'isArchived': True, 'fieldValueByName': None,
             'content': {'__typename': 'Issue', 'id': 'x', 'number': 1, 'state': 'OPEN'}},
            {'id': 'b', 'isArchived': False, 'fieldValueByName': None,
             'content': {'__typename': 'Issue', 'id': 'y', 'number': 2, 'state': 'CLOSED'}},
            {'id': 'c', 'isArchived': False, 'fieldValueByName': None, 'content': {'__typename': 'DraftIssue'}},
            {'id': 'd', 'isArchived': False, 'fieldValueByName': {'name': 'Backlog', 'optionId': B6.option['Backlog']},
             'content': {'__typename': 'Issue', 'id': 'z', 'number': 3, 'state': 'OPEN',
                         'repository': {'nameWithOwner': 'tangentcode/methodology'}}},
        ]
        return {'organization': {'projectV2': {'items': {'nodes': nodes, 'pageInfo': {'hasNextPage': False}}}}}
    assert list(boardstore.read_github(gql, B6)) == ['d']
    assert boardstore.read_github(gql, B6)['d']['place'] == board.BACKLOG


def test_cli_update_show_and_status(ev, tmp_path, capsys):
    item(ev, 'I1', 'edited', T, to=board.BACKLOG)
    content(ev, 'pull_request', 'opened', 'C1', 9, 'tangentcode/platform', T)
    db, evp = str(tmp_path / 'store.sqlite'), str(tmp_path / 'events.sqlite')
    assert boardstore.main(['--db', db, '--events', evp, 'update']) == 0
    assert '2 events rows read' in capsys.readouterr().out
    assert boardstore.main(['--db', db, '--events', evp, 'show', '--board', '4']) == 0
    assert 'Backlog: tangentcode/platform#9' in capsys.readouterr().out
    assert boardstore.main(['--db', db, '--events', evp, 'status', '--board', '4']) == 0
    assert 'board 4: never checked' in capsys.readouterr().out
    with pytest.raises(SystemExit):
        boardstore.main(['--db', db, '--events', evp, 'show', '--board', '99'])


# -- Codex on PR #349: an event for a card that is not in the store yet is never lost ----------

def test_a_removal_before_the_card_arrives_is_kept(ev, st):
    """A delete stamped T+20 delivered before an edit stamped T+10: the card stays off the board."""
    item(ev, 'I1', 'deleted', T + 20)
    item(ev, 'I1', 'edited', T + 10, to=board.READY)
    item(ev, 'I2', 'archived', T + 20)
    item(ev, 'I2', 'created', T + 5)
    boardstore.update(st, ev)
    assert st.card('I1')['gone'] == 1 and st.card('I2')['gone'] == 1
    assert all(not p['cards'] for p in st.view(4)['places'])
    item(ev, 'I2', 'restored', T + 30)  # a newer restore brings it back
    boardstore.update(st, ev)
    assert st.card('I2')['gone'] == 0


def test_a_close_before_the_card_arrives_is_kept(ev, st):
    """A PR close stamped T+20 delivered before its item edit stamped T+10: the card is closed."""
    content(ev, 'pull_request', 'closed', 'C1', 12, 'tangentcode/platform', T + 20)
    content(ev, 'pull_request', 'reopened', 'C1', 12, 'tangentcode/platform', T + 15)  # older: ignored
    item(ev, 'I1', 'edited', T + 10, to=board.READY, content='C1')
    boardstore.update(st, ev)
    c = st.card('I1')
    assert (c['open'], c['repo'], c['number'], c['place']) == (0, 'tangentcode/platform', 12, board.READY)
    assert all(not p['cards'] for p in st.view(4)['places'])
    content(ev, 'pull_request', 'reopened', 'C1', 12, 'tangentcode/platform', T + 40)
    boardstore.update(st, ev)
    assert st.card('I1')['open'] == 1


def test_a_card_converted_to_new_content_takes_that_content_state(ev, st):
    item(ev, 'I1', 'created', T, content=None, kind='DraftIssue')
    content(ev, 'issues', 'closed', 'C9', 9, 'tangentcode/platform', T + 5)
    item(ev, 'I1', 'converted', T + 6, content='C9', kind='Issue')
    boardstore.update(st, ev)
    c = st.card('I1')
    assert (c['kind'], c['open'], c['number']) == ('Issue', 0, 9)


def test_a_move_folded_by_another_updater_during_the_seed_read_is_kept(ev, tmp_path):
    """Another store folds a Ready move while the seed reads GitHub (and moves the cursor):
    the seed does not replace it with the older read."""
    path = str(tmp_path / 'store.sqlite')
    a, b = boardstore.Store(path), boardstore.Store(path)
    read = gh_board(board4(('I1', board.BACKLOG, 1), ('I2', board.BACKLOG, 2)))

    def gql(q, c=None):
        item(ev, 'I1', 'edited', T + 5, to=board.READY, frm=board.BACKLOG, content='CI1')
        content(ev, 'pull_request', 'closed', 'CI2', 2, 'tangentcode/platform', T + 5)
        boardstore.update(b, ev)  # the other updater folds both and moves the cursor
        return read(q, c)
    boardstore.seed(a, ev, gql, B4, now=lambda: T)
    assert a.card('I1')['place'] == board.READY
    assert a.card('I2')['open'] == 0
    assert boardstore.update(a, ev) == 0


def test_seed_reads_every_item_and_tombstones_cards_github_does_not_have(ev, st):
    item(ev, 'OLD', 'edited', T - 100, to=board.READY)  # in the store, gone from GitHub
    boardstore.update(st, ev)
    rows = board4(('I1', board.BACKLOG, 1)) + [('I2', board.DONE, 'Issue', 'tangentcode/platform', 2, 'CI2')]

    def gql(q, c=None):
        assert 'is:open' not in q  # the seed reads closed items too
        out = gh_board(rows)(q, c)
        for n in out['organization']['projectV2']['items']['nodes']:
            if n['id'] == 'I2':
                n['content']['state'] = 'CLOSED'
        return out
    assert boardstore.seed(st, ev, gql, B4, now=lambda: T) == 1
    assert st.card('OLD')['gone'] == 1
    assert (st.card('I2')['open'], st.card('I2')['place']) == (0, board.DONE)
    item(ev, 'OLD', 'edited', T - 50, to=board.AUTO_REVIEW)  # older than the seed: stays gone
    boardstore.update(st, ev)
    assert st.card('OLD')['gone'] == 1
    res = boardstore.check(st, ev, gh_board(board4(('I1', board.BACKLOG, 1))), B4, now=lambda: T + 1000)
    assert res['match'], res['diffs']


def test_an_hr_gate_move_of_an_unknown_card_is_left_to_its_webhook(ev, st):
    ev.add_event('hr-gate', 'move', action=board.DONE, detail={'item': 'X', 'col': board.DONE}, now=T)
    boardstore.update(st, ev)
    assert st.card('X') is None


def test_cards_made_while_the_seed_read_runs_stay_on_the_board(ev, tmp_path):
    """Codex on PR #349: another updater folds new cards during the seed read. The read does
    not have them, but they came after its start: they are not tombstoned. Neighbors: a card
    made by a created event, by a Status edit alone, and by a board.move_card row. A card the
    store had before the read and GitHub does not have is still tombstoned."""
    path = str(tmp_path / 'store.sqlite')
    a, b = boardstore.Store(path), boardstore.Store(path)
    item(ev, 'BEFORE', 'edited', T - 100, to=board.READY)
    boardstore.update(a, ev)
    read = gh_board(board4(('I1', board.BACKLOG, 1)))

    def gql(q, c=None):
        item(ev, 'NEW1', 'created', T + 5)
        item(ev, 'NEW1', 'edited', T + 6, to=board.READY)
        item(ev, 'NEW2', 'edited', T + 7, to=board.TRIAGE)
        ev.add_event('board', 'move', action=board.ACTIVE, detail={'item': 'NEW3', 'col': board.ACTIVE, 'board': 4},
                     now=T + 8)
        boardstore.update(b, ev)
        return read(q, c)
    boardstore.seed(a, ev, gql, B4, now=lambda: T)
    for i, place in (('NEW1', board.READY), ('NEW2', board.TRIAGE), ('NEW3', board.ACTIVE)):
        c = a.card(i)
        assert (c['gone'], c['place']) == (0, place), i
    assert a.card('BEFORE')['gone'] == 1
    assert boardstore.update(a, ev) == 0


def test_a_create_older_than_a_removal_does_not_bring_the_card_back(ev, st):
    item(ev, 'I1', 'deleted', T + 20)
    item(ev, 'I1', 'created', T + 5)
    boardstore.update(st, ev)
    assert st.card('I1')['gone'] == 1


# -- tangentswarm #902: swarm-promoted keeps the store ----------------------------------------

DAY = boardstore.RECONCILE_EVERY


def keep(st, ev, gql, t, failed=None):
    return boardstore.keep(st, ev, gql, now=lambda: t, out=lambda line: None, failed=failed)


@pytest.fixture
def one(tmp_path):
    """A store of one board."""
    return boardstore.Store(str(tmp_path / 'one.sqlite'), boards=[B4])


def test_keep_seeds_a_new_store_once_and_then_only_folds(ev, one):
    item(ev, 'I1', 'edited', T - 50, to=board.BACKLOG, content='CI1')  # before the store: the seed has it
    gql = gh_board(board4(('I1', board.READY, 1)))
    assert keep(one, ev, gql, T) == [(4, 'seeded')] and one.card('I1')['place'] == board.READY
    assert one.view(4)['moves'] == []  # the old rows were not folded
    reads = len(gql.calls)
    item(ev, 'I1', 'edited', T + 60, to=board.STAGING, frm=board.READY, content='CI1')
    assert keep(one, ev, gql, T + 100) == [] and len(gql.calls) == reads  # no GitHub read
    assert one.card('I1')['place'] == board.STAGING


def test_keep_checks_once_per_period_and_seeds_a_board_that_differs(ev, one):
    keep(one, ev, gh_board(board4(('I1', board.READY, 1))), T)
    same = gh_board(board4(('I1', board.READY, 1)))
    assert keep(one, ev, same, T + DAY - 1) == []
    assert keep(one, ev, same, T + DAY) == [(4, 'match')]
    lost = gh_board(board4(('I1', board.DONE, 1)))  # a move whose webhook never came
    assert keep(one, ev, lost, T + DAY + 10) == []
    assert keep(one, ev, lost, T + 2 * DAY) == [(4, 'reseeded')]
    assert one.last_check(4)['match'] == 0 and 'in Ready in the store' in one.last_check(4)['first']
    assert one.card('I1')['place'] == board.DONE


def test_a_failed_seed_after_a_difference_is_tried_again(ev, one):
    """Class 3: the check row is written, but the board is not repaired yet."""
    keep(one, ev, gh_board(board4(('I1', board.READY, 1))), T)
    lost, n = gh_board(board4(('I1', board.DONE, 1))), [0]

    def gql(q, c=None):
        n[0] += 1
        if n[0] == 2:
            raise RuntimeError('502')
        return lost(q, c)
    failed = {}
    assert keep(one, ev, gql, T + DAY, failed) == [(4, 'failed')] and one.card('I1')['place'] == board.READY
    assert keep(one, ev, gql, T + DAY + 1, failed) == []  # not at once
    assert keep(one, ev, gql, T + DAY + boardstore.RETRY_EVERY, failed) == [(4, 'seeded')]
    assert one.card('I1')['place'] == board.DONE and failed == {}


def test_one_failed_board_does_not_stop_the_others_and_a_rate_limit_does(ev, tmp_path):
    from tangentswarm import gqlmeter
    two = boardstore.Store(str(tmp_path / 'two.sqlite'), boards=[B4, B6])

    def fails(e):
        def gql(q, c=None):
            if f'number:{B4.number})' in q:
                raise e
            return gh_board([])(q, c)
        return gql
    assert keep(two, ev, fails(gqlmeter.RateLimited('API rate limit exceeded')), T) == [(4, 'failed')]
    assert keep(two, ev, fails(RuntimeError('502')), T) == [(4, 'failed'), (6, 'seeded')]
    assert two.seeded(4) is None


def test_a_new_events_db_seeds_every_board_again(ev, one, tmp_path):
    for k in range(3):
        item(ev, 'I1', 'edited', T + k, to=board.BACKLOG)
    keep(one, ev, gh_board(board4(('I1', board.READY, 1))), T)
    other = eventdb.EventStore(str(tmp_path / 'other.sqlite'))
    assert keep(one, other, gh_board(board4(('I1', board.DONE, 1))), T + 10) == [(4, 'seeded')]
    assert one.card('I1')['place'] == board.DONE


def test_a_reader_gets_the_newest_events_with_no_github_read(ev, one, tmp_path):
    with pytest.raises(boardstore.NotSeeded):
        boardstore.current(tmp_path / 'none.sqlite', ev)
    assert not (tmp_path / 'none.sqlite').exists()
    with pytest.raises(boardstore.NotSeeded):
        boardstore.current(one.path, ev, [B4])
    keep(one, ev, gh_board(board4(('I1', board.READY, 1))), T)
    item(ev, 'I1', 'edited', T + 60, to=board.STAGING, frm=board.READY, content='CI1')
    assert boardstore.current(one.path, ev, [B4]).card('I1')['place'] == board.STAGING


def test_the_daemon_runs_one_pass_at_a_time_every_keep_every_s(monkeypatch):
    from tangentswarm import promoted
    monkeypatch.setattr(promoted, '_STORE', {'thread': None, 'at': 0.0, 'failed': {}})
    monkeypatch.setattr(boardstore, 'KEEP_EVERY', 50.0)
    go, runs = threading.Event(), []

    def slow():
        runs.append(1)
        go.wait(5)
        raise RuntimeError('never kills the daemon')
    t = promoted.keep_board_store('gql', now=1000.0, keep=slow)
    assert promoted.keep_board_store('gql', now=2000.0, keep=slow) is None  # the first still runs
    go.set()
    t.join(5)
    assert promoted.keep_board_store('gql', now=1049.0, keep=slow) is None
    promoted.keep_board_store('gql', now=1050.0, keep=slow).join(5)
    assert len(runs) == 2
    monkeypatch.setattr(boardstore, 'KEEP_EVERY', 0.0)
    assert promoted.keep_board_store('gql', now=9000.0, keep=slow) is None
    assert promoted.keep_board_store(None, now=9000.0, keep=slow) is None


def test_the_daemon_pass_makes_and_seeds_the_store(ev, tmp_path, monkeypatch):
    from tangentswarm import promoted
    monkeypatch.setenv('SWARM_BOARD_STORE', str(tmp_path / 'made.sqlite'))
    monkeypatch.setattr(promoted, '_STORE', {'thread': None, 'at': 0.0, 'failed': {}})
    monkeypatch.setattr(boardstore, 'KEEP_EVERY', 50.0)
    monkeypatch.setattr(eventdb, 'store', lambda: ev)
    promoted.keep_board_store(gh_board([]), now=1000.0).join(20)
    got = boardstore.current(events=ev)
    assert all(got.seeded(b.number) for b in got.boards)
