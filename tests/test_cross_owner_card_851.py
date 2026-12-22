"""tangentswarm #851: a done report of a repo whose owner is not the board's owner. The card is
read from the project's own items, a running webhook takes a repo that was added to a board, and
a label that is not on the PR is not removed. No network."""
import json
import os
from types import SimpleNamespace

import pytest
from tangentswarm import board, boards, config, flow, p6merge
from tangentswarm import webhook as W

OWN, FORK, FORK2 = 'tangentcode/own', 'forks/bench', 'storm/bex'
HEAD = 'a' * 40


@pytest.fixture
def b9(monkeypatch):
    b = board.Board(9, 'PVT_9', 'F9', {c: f'o9-{c}' for c in board.COLUMNS}, [OWN, FORK, FORK2], False,
                    owner='tangentcode')
    monkeypatch.setattr(board, 'BOARDS', [board.DEFAULT, b])
    return b


class Gql:
    """The PR and issue reads (own: the projectItems nodes) and the project's own items."""

    def __init__(self, b, own=(), project=(), fail=False):
        self.b, self.own, self.project, self.fail, self.project_reads = b, list(own), list(project), fail, 0

    def __call__(self, q, **v):
        if q == boards.CONTENT_ITEMS_Q:
            self.project_reads += 1
            if self.fail:
                raise RuntimeError('HTTP 502')
            return {'node': {'items': {'nodes': [
                {'id': i, 'fieldValueByName': {'name': col, 'optionId': self.b.option[col]},
                 'content': {'number': n, 'repository': {'nameWithOwner': repo}}}
                for i, repo, n, col in self.project], 'pageInfo': {'hasNextPage': False}}}}
        items = {'nodes': [{'id': i, 'project': {'id': pid},
                            'fieldValueByName': {'name': col, 'optionId': self.b.option[col]}}
                           for i, pid, col in self.own]}
        if q is board.PR_CARD_Q:
            return {'repository': {'pullRequest': {'state': 'OPEN', 'isDraft': True, 'headRefOid': HEAD,
                                                   'projectItems': items}}}
        assert q is p6merge.CARD_Q
        return {'repository': {'issueOrPullRequest': {'projectItems': items}}}


def merger(gql, repo=FORK, n=2):
    return p6merge.P6Merge(repo, n, HEAD, 'done', gql=gql, sh=lambda argv: '')


# -- the card --------------------------------------------------------------------------------------

def test_a_cross_owner_card_is_read_from_the_project(b9):
    """Class 4: number 2 of another repo on the same board is not taken."""
    g = Gql(b9, project=[('X2', FORK2, 2, board.READY), ('F2', FORK, 2, board.IN_PROGRESS)])
    got = board.pr_card(g, FORK, 2)
    assert (got['item'], got['col'], got['head'], got['draft']) == ('F2', board.IN_PROGRESS, HEAD, True)
    assert merger(g).card(2) == 'F2' and merger(g).card(2, FORK2) == 'X2'


def test_the_hold_of_a_cross_owner_done_report_goes_on(b9):
    assert merger(Gql(b9, project=[('F2', FORK, 2, board.IN_PROGRESS)])).hold_blocker(b9) is None
    assert merger(Gql(b9)).hold_blocker(b9) == 'the PR has no card on its board'
    # the card is read again at each call: one that a person moved stops the hold
    assert board.NEEDS_INPUT in merger(Gql(b9, project=[('F2', FORK, 2, board.NEEDS_INPUT)])).hold_blocker(b9)
    # a failed read is not "no card"
    assert 'could not be read' in merger(Gql(b9, fail=True)).hold_blocker(b9)


def test_the_project_is_read_only_when_it_can_help(b9):
    own = Gql(b9, own=[('F2', b9.id, board.READY)])  # GitHub gave the card with the PR
    assert board.pr_card(own, FORK, 2)['item'] == 'F2' and merger(own).card(2) == 'F2'
    same = Gql(b9, own=[('OTHER', 'PVT_x', board.READY)])  # the board's owner: no card is no card
    assert board.pr_card(same, OWN, 2)['item'] is None and merger(same, OWN).card(2) is None
    assert own.project_reads == same.project_reads == 0


# -- the config reload -----------------------------------------------------------------------------

def toml(repos, project='id = "PVT_4"\nstatus_field = "F4"\nrepos = ["o/platform"]'):
    return f'[project]\n{project}\n[[boards]]\nnumber = 9\nid = "PVT_9"\nrepos = {json.dumps(repos)}\n'


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    """write(text, age): write the config file as it was `age` s ago (default: long settled)."""
    p = tmp_path / 'swarm.toml'
    ticks = iter(range(1, 100))

    def write(text, age=None):
        import time
        p.write_text(text)
        at = time.time() - (config.SETTLE * 1000 - next(ticks) if age is None else age)
        os.utime(p, (at, at))
    write.path = p
    monkeypatch.setenv('TANGENTSWARM_CONFIG', str(p))
    monkeypatch.setattr(config, '_cache', {})
    monkeypatch.setattr(config, '_stamps', {})
    for k in ('BOARDS', 'DEFAULT', 'REPOS', 'BY_ID', 'OPTION', 'PROJECT_ID', 'STATUS_FIELD', '_refused', 'reload_waits'):
        monkeypatch.setattr(board, k, getattr(board, k))  # put back after the test
    write(toml([OWN]))
    config.load()
    board.BOARDS = board._config_boards(config.load())
    return write


def test_a_repo_added_to_a_board_is_known_without_a_restart(cfg):
    assert board.reload() is None and board.for_repo(FORK) is None
    cfg(toml([OWN, FORK]))
    assert board.reload() == f'config reloaded; new repos: {FORK}'
    assert board.for_repo(FORK).number == 9 and FORK in board.REPOS
    assert board.DEFAULT is board.BOARDS[0] and board.PROJECT_ID == 'PVT_4'
    assert config.get('boards')[0]['repos'] == [OWN, FORK]
    assert board.reload() is None  # once for each change


@pytest.mark.parametrize('bad', ['', '[project\n', toml([OWN, FORK], project='number = 4'),
                                 toml([OWN, FORK]) + 'flow = "typo"\n'])
def test_a_bad_config_keeps_the_old_boards_and_is_told_once(cfg, bad):
    """Checklist 1: nothing of a refused config is taken, and the next good one is."""
    old = board.BOARDS
    cfg(bad)
    assert 'refused' in board.reload()
    assert board.reload() is None and board.BOARDS is old and config.get('boards')[0]['repos'] == [OWN]
    cfg(toml([OWN, FORK]))
    assert board.reload() and board.for_repo(FORK)


def test_a_file_that_may_be_half_written_waits_and_a_gone_file_keeps_the_boards(cfg):
    old = board.BOARDS
    cfg(toml([OWN, FORK]), age=0)
    assert board.reload() is None and board.BOARDS is old and board.reload_waits == board.SETTLING
    cfg(toml([OWN, FORK]))
    assert board.reload() and board.reload_waits is None
    cfg.path.unlink()
    assert 'refused' in board.reload() and board.for_repo(FORK) and board.reload_waits == board.REFUSED


def test_a_file_that_changes_during_the_read_is_not_taken(cfg, monkeypatch):
    cfg(toml([OWN, FORK]))
    real = config.tomllib.load

    def load(f):
        data = real(f)
        cfg(toml([OWN]))
        return data
    monkeypatch.setattr(config.tomllib, 'load', load)
    assert board.reload() is None and board.reload_waits == board.SETTLING and board.for_repo(FORK) is None


@pytest.fixture
def inbox(tmp_path, monkeypatch):
    """run() drains the inbox and returns the deliveries handled in that pass; on_handle runs
    in each."""
    monkeypatch.setattr(W, 'INBOX', tmp_path / 'inbox')
    monkeypatch.setattr(W, 'held_behind', lambda *a: False)
    seen = []

    def handle(event, payload, delivery, ex, **kw):
        assert not W._off_board(event, payload) or run.off_board_ok
        seen.append(delivery)
        run.on_handle()

    def run():
        seen.clear()
        W.drain(ex_factory=lambda: None)
        return list(seen)
    run.on_handle, run.off_board_ok = (lambda: None), False
    monkeypatch.setattr(W, 'handle', handle)
    return run


def put(delivery, repo):
    W.enqueue('issues', delivery, {'repository': {'full_name': repo}})


def test_deliveries_wait_in_order_while_a_new_config_settles(cfg, inbox):
    """Codex on PR #861: an event right after the repo was added was judged with the old boards
    and lost. A move on a new project (no repo in the payload) waits too."""
    cfg(toml([OWN, FORK]).replace('PVT_9', 'PVT_new'), age=0)
    put('new', FORK)
    put('old', OWN)
    W.enqueue('projects_v2_item', 'move', {'projects_v2_item': {'project_node_id': 'PVT_new'}})
    assert inbox() == [] and len(list(W.INBOX.glob('*.json'))) == 3
    os.utime(cfg.path, (1e9, 1e9))  # settled
    assert inbox() == ['new', 'old', 'move'] and not list(W.INBOX.glob('*.json'))


@pytest.mark.parametrize('broken', ['bad', 'gone'])
def test_a_new_repo_waits_for_a_refused_config_and_the_others_go_on(cfg, inbox, broken):
    cfg('[project\n')
    if broken == 'gone':
        cfg.path.unlink()
    put('new1', FORK)
    W.enqueue('projects_v2_item', 'move', {'projects_v2_item': {'project_node_id': 'PVT_new'}})
    put('old', OWN)
    put('new2', FORK)
    # the file is corrected in the middle of the pass: new2 must not overtake new1
    inbox.on_handle = lambda: cfg(toml([OWN, FORK]).replace('PVT_9', 'PVT_new'))
    assert inbox() == ['old']
    inbox.on_handle = lambda: None
    assert inbox() == ['new1', 'move', 'new2']


def test_a_refused_config_does_not_hold_a_delivery_for_ever(cfg, inbox, monkeypatch):
    cfg('[project\n')
    put('new', FORK)
    assert inbox() == []
    monkeypatch.setattr(W, 'REFUSED_HOLD', 0)
    inbox.off_board_ok = True
    assert inbox() == ['new']


def test_an_off_board_repo_does_not_wait_when_the_config_is_in_use(cfg, inbox):
    put('other', FORK)
    inbox.off_board_ok = True
    assert inbox() == ['other']


def test_the_webhook_takes_the_new_repo_before_its_next_delivery(cfg, tmp_path, monkeypatch):
    """The change comes between two deliveries of one drain."""
    monkeypatch.setattr(W, 'INBOX', tmp_path / 'inbox')
    seen = []

    def handle(event, payload, delivery, ex, **kw):
        seen.append(board.for_repo(FORK) is not None)
        cfg(toml([OWN, FORK]))
    monkeypatch.setattr(W, 'handle', handle)
    monkeypatch.setattr(W, 'held_behind', lambda *a: False)
    for d in ('d1', 'd2'):
        W.enqueue('issues', d, {'repository': {'full_name': FORK}})
    W.drain(ex_factory=lambda: None)
    assert seen == [False, True]
    assert not any('not a swarm repo' in a.why for a in W.classify(
        'issues', {'action': 'opened', 'issue': {'number': 2}, 'repository': {'full_name': FORK}}, poke=False))


# -- the pre-merge labels --------------------------------------------------------------------------

@pytest.fixture
def labels(b9, monkeypatch):
    """(removed, set): what label_write removed; set(names or None) is the labels read."""
    removed, now = [], {'names': []}

    def sh(*a, **kw):
        assert a[2].startswith(f'repos/{FORK}/issues/2/labels')
        if now['names'] is None:
            return SimpleNamespace(returncode=1, stdout='', stderr='HTTP 502')
        return SimpleNamespace(returncode=0, stdout=json.dumps([{'name': x} for x in now['names']]), stderr='')

    def write(n, op, names, repo=None):
        removed.extend(names)
        return 'HTTP 403: Resource not accessible by integration'
    monkeypatch.setattr(flow.proc, 'sh', sh)
    monkeypatch.setattr(flow, 'label_write', write)
    return removed, lambda names: now.update(names=names)


def test_a_label_that_is_not_on_the_pr_is_not_removed(labels):
    removed, _ = labels
    assert flow.drop_premerge_labels(2, FORK) == [] and removed == []


def test_a_label_that_stays_on_the_pr_is_still_an_error(labels):
    """Class 3: the 403 is hidden only when there is nothing to remove."""
    removed, set_ = labels
    set_(['bug', flow.MERGE_READY])
    (err,) = flow.drop_premerge_labels(2, FORK)
    assert err.startswith(flow.MERGE_READY) and '403' in err and removed == [flow.MERGE_READY]
    set_(None)  # not readable: both are tried, as before
    assert len(flow.drop_premerge_labels(2, FORK)) == 2
