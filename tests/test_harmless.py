"""tangentswarm #177: harmless GitHub replies (already on the board, archived card, label
already gone) are done or skipped, logged as such, and wake nobody. No network."""
import json

import pytest
from incidentfake import FakeGh
from tangentswarm import alerts, board, eventdb, flow, harmless
from tangentswarm import webhook as W

REPO6 = 'tangentcode/tangentswarm'
ALREADY = 'gh project item-add...: GraphQL: Content already exists in this project (addProjectV2ItemById)'
ARCHIVED = ('gh project item-edit...: GraphQL: The item is archived and cannot be updated '
            '(updateProjectV2ItemFieldValue)')


@pytest.fixture
def events(tmp_path, monkeypatch):
    st = eventdb.EventStore(str(tmp_path / 'log.sqlite'))
    monkeypatch.setattr(eventdb, '_store', st)
    return st


def p6():
    return board.Board(6, 'PVT_six', 'F6', {c: f'opt-{c}' for c in board.COLUMNS}, [REPO6], False)


class Gh:
    """gh calls: item-add and item-edit answer with the error given, else succeed."""

    def __init__(self, add=None, edit=None):
        self.calls, self.add, self.edit = [], add, edit

    def __call__(self, argv):
        self.calls.append(argv)
        if argv[:3] == ['gh', 'project', 'item-add']:
            if self.add:
                raise RuntimeError(self.add)
            return json.dumps({'id': 'NEW'})
        if argv[:3] == ['gh', 'project', 'item-edit'] and self.edit:
            raise RuntimeError(self.edit)
        return ''

    def moves(self):
        return [a[-1] for a in self.calls if a[:3] == ['gh', 'project', 'item-edit']]


def executor(monkeypatch, gh, items):
    """An Executor on Project 6; the card read answers with items (a list of the item nodes
    of the issue or PR, read again at each call). Wakes go to ex.woken."""
    b = p6()
    monkeypatch.setattr(board, 'BOARDS', [board.DEFAULT, b])
    ex = W.Executor(g={'gql': lambda q, **v: {'repository': {'issueOrPullRequest': {
        'projectItems': {'nodes': list(items)}}}}}, sh=gh)
    ex.woken = []
    monkeypatch.setattr(ex, 'wake', lambda n, why, key=None, now=None: ex.woken.append(why))
    return ex, b


def item(b, col=None):
    return {'id': 'OLD', 'project': {'id': b.id},
            'fieldValueByName': {'name': col, 'optionId': b.option[col]} if col else None}


def card(what='issue', draft=False):
    return W.Action('card', 177, args=dict(what=what, draft=draft, repo=REPO6, board=6))


# -- already on the board ---------------------------------------------------------------------

def test_an_issue_already_on_the_board_with_no_status_goes_to_triage_with_no_error_or_wake(monkeypatch):
    """Class 1 and 5: the first card read finds no card, then a bot adds it before item-add."""
    gh, items = Gh(add=ALREADY), []
    ex, b = executor(monkeypatch, gh, items)
    orig = gh.__call__

    def add_races(argv):  # MethBot adds the issue by hand between the read and the add
        if argv[:3] == ['gh', 'project', 'item-add']:
            items.append(item(b))
        return orig(argv)
    ex.sh = add_races
    ex.run(card())
    assert ex.errors == [] and ex.woken == []
    assert gh.moves() == [b.option[board.TRIAGE]]
    assert [a[a.index('--id') + 1] for a in gh.calls if a[2] == 'item-edit'] == ['OLD']
    assert any(harmless.ALREADY_ON_BOARD in d for d in ex.done)


@pytest.mark.parametrize('what, draft', [('issue', False), ('pr', True), ('pr', False)])
def test_an_item_already_on_the_board_with_a_status_is_left_alone(monkeypatch, what, draft):
    """The same event twice, or a bot that set a column: the card keeps it, no error, no wake."""
    gh, items = Gh(add=ALREADY), []
    ex, b = executor(monkeypatch, gh, items)
    orig = gh.__call__

    def add_races(argv):
        if argv[:3] == ['gh', 'project', 'item-add']:
            items.append(item(b, board.BACKLOG))
        return orig(argv)
    ex.sh = add_races
    ex.run(card(what, draft))
    assert ex.errors == [] and ex.woken == [] and gh.moves() == []
    assert any(f'already has a card in {board.BACKLOG}' in d for d in ex.done)


def test_another_item_add_error_still_fails_and_wakes(monkeypatch):
    ex, b = executor(monkeypatch, Gh(add='gh project item-add...: HTTP 422: Validation Failed'), [])
    ex.run(card())
    assert ex.errors and len(ex.woken) == 1


def test_already_on_the_board_but_no_item_found_is_a_real_failure(monkeypatch):
    ex, b = executor(monkeypatch, Gh(add=ALREADY), [])
    ex.run(card())
    assert ex.errors and len(ex.woken) == 1


def test_a_new_card_is_still_added_and_moved(monkeypatch):
    gh = Gh()
    ex, b = executor(monkeypatch, gh, [])
    ex.run(card())
    assert ex.errors == [] and gh.moves() == [b.option[board.TRIAGE]]


# -- the new-issue grace period (tangentswarm #502) -------------------------------------------

def graced(ex, during=None):
    """Set the fake grace wait of ex: it records the seconds and runs during(). Returns the list."""
    slept = []

    def sleep(s):
        slept.append(s)
        if during:
            during()
    ex.grace_sleep = sleep
    return slept


def test_an_issue_filed_straight_into_backlog_keeps_backlog(monkeypatch):
    """Class 1, the incident of #500: the event adds the card, then the filer sets Backlog
    before the Triage move. The card keeps Backlog."""
    gh, items = Gh(), []
    ex, b = executor(monkeypatch, gh, items)
    slept = graced(ex, lambda: items.append(item(b, board.BACKLOG)))
    ex.run(card())
    assert slept == [W.NEW_ISSUE_GRACE]
    assert ex.errors == [] and ex.woken == [] and gh.moves() == []
    assert any(f'got a card in {board.BACKLOG} during the grace period' in d for d in ex.done)


def test_a_card_the_filer_added_gets_its_status_during_the_grace(monkeypatch):
    """Class 1: the filer's item-add came first (no Status yet), then its move to Backlog."""
    gh, items = Gh(add=ALREADY), []
    ex, b = executor(monkeypatch, gh, items)
    orig = gh.__call__

    def add_races(argv):
        if argv[:3] == ['gh', 'project', 'item-add']:
            items.append(item(b))
        return orig(argv)
    ex.sh = add_races
    graced(ex, lambda: items.__setitem__(0, item(b, board.BACKLOG)))
    ex.run(card())
    assert ex.errors == [] and ex.woken == [] and gh.moves() == []


def test_an_issue_with_no_status_after_the_grace_goes_to_triage(monkeypatch):
    gh, items = Gh(), []
    ex, b = executor(monkeypatch, gh, items)
    slept = graced(ex, lambda: items.append(item(b)))
    ex.run(card())
    assert slept == [W.NEW_ISSUE_GRACE] and ex.errors == []
    assert gh.moves() == [b.option[board.TRIAGE]]
    # the item that the second read found is the one moved
    assert [a[a.index('--id') + 1] for a in gh.calls if a[2] == 'item-edit'] == ['OLD']


def test_the_grace_is_not_waited_when_it_is_zero_and_the_status_is_still_read(monkeypatch):
    monkeypatch.setattr(W, 'NEW_ISSUE_GRACE', 0)
    gh, items = Gh(), []
    ex, b = executor(monkeypatch, gh, items)
    slept = graced(ex)
    orig = gh.__call__

    def add_then_backlog(argv):  # the Status lands right after the add
        if argv[:3] == ['gh', 'project', 'item-add']:
            items.append(item(b, board.BACKLOG))
        return orig(argv)
    ex.sh = add_then_backlog
    ex.run(card())
    assert slept == [] and gh.moves() == []


@pytest.mark.parametrize('draft, col', [(True, board.IN_PROGRESS), (False, board.AUTO_REVIEW)])
def test_a_new_pr_card_does_not_wait(monkeypatch, draft, col):
    gh, items = Gh(), []
    ex, b = executor(monkeypatch, gh, items)
    monkeypatch.setattr(ex, 'one_active', lambda n: None)
    slept = graced(ex)
    ex.run(card('pr', draft))
    assert slept == [] and b.option[col] in gh.moves()


def test_a_dry_run_does_not_wait(monkeypatch):
    gh, items = Gh(), []
    ex, b = executor(monkeypatch, gh, items)
    ex.dry = True
    slept = graced(ex)
    ex.run(card())
    assert slept == [] and gh.calls == []


def test_an_incident_already_on_the_board_is_added(monkeypatch):
    sh = FakeGh(400, fail={'add': ['GraphQL: Content already exists in this project (addProjectV2ItemById)']})
    alerts.project_add('https://github.com/tangentcode/methodology/issues/400', sh, project=6)
    sh = FakeGh(401, fail={'add': ['HTTP 502']})
    with pytest.raises(RuntimeError):
        alerts.project_add('https://github.com/tangentcode/methodology/issues/401', sh, project=6)


# -- archived card ----------------------------------------------------------------------------

def test_closing_a_pr_whose_card_is_archived_is_skipped_with_no_error_or_wake(monkeypatch, events):
    gh = Gh(edit=ARCHIVED)
    ex, b = executor(monkeypatch, gh, [item(b=p6(), col=board.IN_PROGRESS)])
    ex.run(W.Action('closed', 181, args=dict(repo=REPO6, board=6)))
    assert ex.errors == [] and ex.woken == []
    assert any('skipped (card archived)' in d for d in ex.done)
    rows = events.rows("event='move'")
    assert rows and all(r['error'] is None for r in rows)
    assert json.loads(rows[-1]['decisions']) == ['skipped: card archived']


def test_another_move_error_is_still_a_failed_move_row(monkeypatch, events):
    def sh(argv):
        raise RuntimeError('gh project item-edit...: HTTP 502')
    with pytest.raises(RuntimeError) as e:
        board.move_card({}, 'I', board.DONE, sh, n=5, b=p6(), repo=REPO6)
    assert not isinstance(e.value, harmless.Skip)
    assert events.rows("event='move'")[-1]['error']


def test_move_card_raises_skip_for_an_archived_card(events):
    def sh(argv):
        raise RuntimeError(ARCHIVED)
    with pytest.raises(harmless.Skip) as e:
        board.move_card({}, 'I', board.DONE, sh, n=5, b=p6(), repo=REPO6)
    assert e.value.reason == harmless.CARD_ARCHIVED and isinstance(e.value, RuntimeError)


# -- label already gone -----------------------------------------------------------------------

GONE = "remove label 'merge-ready' from tangentcode/platform#713: HTTP 404 Label does not exist"


def test_removing_an_absent_label_is_a_skipped_command_not_a_failed_one(events):
    argv = ['minbot', '--apply', 'label', 'remove', '713', 'merge-ready', '--repo', 'tangentcode/platform']
    eventdb.log_command(argv, 1, 'swarm-flow', GONE)
    (row,) = events.rows("event='command'")
    assert row['error'] is None and json.loads(row['decisions']) == ['skipped: label already gone']


def test_adding_a_missing_label_is_still_a_failed_command(events):
    argv = ['minbot', '--apply', 'label', 'add', '713', 'nope', '--repo', 'tangentcode/platform']
    eventdb.log_command(argv, 1, 'swarm-flow', 'HTTP 404 Label does not exist')
    (row,) = events.rows("event='command'")
    assert row['error'] and json.loads(row['decisions']) == []


def test_gh_remove_label_and_rest_delete_count_as_label_removals():
    assert harmless.reason('Label does not exist', ['gh', 'pr', 'edit', '5', '--remove-label', 'x']) == harmless.LABEL_GONE
    assert harmless.reason('HTTP 404: Label does not exist', ['gh', 'api', '-X', 'DELETE',
                                                              'repos/o/r/issues/5/labels/x']) == harmless.LABEL_GONE
    assert harmless.reason('Label does not exist', ['gh', 'pr', 'edit', '5', '--add-label', 'x']) is None
    assert harmless.reason('HTTP 502', ['minbot', 'label', 'remove']) is None


def test_drop_premerge_labels_counts_a_gone_label_as_done(monkeypatch):
    monkeypatch.setattr(flow, 'label_write', lambda n, op, names, repo=None: 'Label does not exist')
    assert flow.drop_premerge_labels(713, 'tangentcode/platform') == []
