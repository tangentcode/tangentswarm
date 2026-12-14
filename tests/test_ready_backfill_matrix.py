"""tangentswarm #439: the Ready sweep's judgments reach the board's exception bot (minbot on
Project 4) while the script still merges, and a one-time backfill gives legacy Ready PRs a
staged head or sends them back through Staging.

State matrix (AGENTS.md, #243), the cells this change can reach:
  - Ready: empty, one PR, several PRs; at its head an unlabeled PR, a `human-review` PR
    (approved by Michal at the head, or not), and mixed orders of the two;
  - each Ready PR: already staged, head in the staging branch, head not in it, unknown;
  - Staging: empty or full (the place takes one sent-back PR at a time);
  - Project 4 (staging) and Project 6 (no staging: no backfill);
  - the exception_bot key on and off (there is no feature flag).
Auto Review, Human Review and Final Review are not read by the change: a PR moves into Auto
Review or Human Review, and their caps do not apply to that move.
"""
import contextlib

import pytest

from tangentswarm import alerts, board, gatelock, readymerge as R, readysweep, stagingplace

from test_readysweep_matrix import World, pr, sweep, PTW, TS, S, NEW

H1, H2, H3 = 'a' * 40, 'b' * 40, 'c' * 40


class Fake:
    """The board's Ready column, the fresh card reads, the staging branch and the moves."""

    def __init__(self, cards, work=(), unknown=(), fail_move=False, repo=PTW):
        self.cards = {(c.get('repo', repo), c['number']): dict(c, repo=c.get('repo', repo), col=board.READY,
                                                               item=f"I{c['number']}")
                      for c in cards}
        self.work, self.unknown, self.fail_move = set(work), set(unknown), fail_move
        self.moves, self.reads, self.on_read, self.on_compare = [], [], None, None

    def ready(self):
        return [dict(c) for c in self.cards.values() if c['col'] == board.READY]

    def card(self, p):
        self.reads.append(p['number'])
        if self.on_read:
            self.on_read(p)
        c = self.cards[(p['repo'], p['number'])]
        return c['col'], dict(c)

    def staged_in(self, repo, head):
        if self.on_compare:
            self.on_compare(self.cards[(repo, next(n for r, n in self.cards if r == repo and
                                                  self.cards[(r, n)]['head'] == head))])
        if head in self.unknown:
            return None
        return head in self.work

    def move(self, p, to):
        if self.fail_move:
            raise RuntimeError('rate limited')
        self.cards[(p['repo'], p['number'])]['col'] = to
        self.moves.append((p['repo'], p['number'], to))

    def run(self, b=None, dry=False, gql=None):
        out = []
        res = readysweep.Backfill(b or board.DEFAULT, ready=self.ready, card=self.card, staged_in=self.staged_in,
                                  move=self.move, gql=gql or (lambda *a, **k: pytest.fail('no GraphQL read')),
                                  dry=dry, out=out.append).run()
        return res, out


def card(n, head, hr=False, repo=PTW):
    return {'number': n, 'repo': repo, 'head': head, 'labels': [board.HUMAN_REVIEW_LABEL] if hr else []}


def outcomes(res):
    return [(n, o) for _, n, o, _ in res]


# -- the backfill: each Ready PR state --------------------------------------------------------

STATE_MATRIX = [
    # (id, card, in work, approved by Michal at the head, outcome, staged route, column after)
    ('unlabeled-in-work', card(7, H1), True, False, 'staged', board.READY, board.READY),
    ('unlabeled-not-in-work', card(7, H1), False, False, 'sent-back', None, board.AUTO_REVIEW),
    ('hr-in-work-approved', card(7, H1, hr=True), True, True, 'staged', board.HUMAN_REVIEW, board.READY),
    ('hr-in-work-not-approved', card(7, H1, hr=True), True, False, 'to-human-review', board.HUMAN_REVIEW,
     board.HUMAN_REVIEW),
    ('hr-not-in-work', card(7, H1, hr=True), False, False, 'sent-back', None, board.AUTO_REVIEW),
]


@pytest.mark.parametrize('cid, c, inside, approved, outcome, route, after', STATE_MATRIX,
                         ids=[r[0] for r in STATE_MATRIX])
def test_each_legacy_ready_pr_state(cid, c, inside, approved, outcome, route, after):
    if approved:
        R.note_approved(PTW, 7, H1)
    f = Fake([c], work=[H1] if inside else [])
    res, _ = f.run()
    assert outcomes(res) == [(7, outcome)]
    assert R.staged(PTW, 7).get('to') == route and (R.staged_head(PTW, 7) == H1) == (route is not None)
    assert f.cards[(PTW, 7)]['col'] == after


def test_a_staged_pr_is_the_sweeps_and_the_backfill_leaves_it():
    R.note_staged(PTW, 7, H2, board.READY)  # a head moved since: the sweep refuses it, not us
    f = Fake([card(7, H1)], work=[H1])
    res, _ = f.run()
    assert res == [] and f.moves == [] and R.staged_head(PTW, 7) == H2 and f.reads == []


def test_an_empty_ready_column_does_nothing():
    f = Fake([])
    assert f.run()[0] == [] and f.moves == []


@pytest.mark.parametrize('order', [(False, True), (True, False), (True, True), (False, False)],
                         ids=['plain-then-hr', 'hr-then-plain', 'hr-hr', 'plain-plain'])
def test_mixed_orders_at_the_head_of_ready_each_get_their_own_outcome(order):
    cards = [card(7, H1, hr=order[0]), card(8, H2, hr=order[1]), card(9, H3)]
    f = Fake(cards, work=[H1, H3])
    res, _ = f.run()
    want7 = 'to-human-review' if order[0] else 'staged'
    assert outcomes(res) == [(7, want7), (8, 'sent-back'), (9, 'staged')]
    assert [m[1:] for m in f.moves] == ([(7, board.HUMAN_REVIEW)] if order[0] else []) + [(8, board.AUTO_REVIEW)]


# -- class 1: the state is read again right before each step ---------------------------------

def test_a_card_that_left_ready_after_the_board_read_is_left_alone():
    f = Fake([card(7, H1)], work=[])
    f.on_read = lambda p: f.cards[(PTW, 7)].update(col=board.IN_PROGRESS)
    res, _ = f.run()
    assert outcomes(res) == [(7, 'skipped')] and f.moves == [] and R.staged(PTW, 7) == {}


def test_a_head_pushed_after_the_board_read_gets_no_record_and_no_move():
    f = Fake([card(7, H1)], work=[H1, H2])
    f.on_read = lambda p: f.cards[(PTW, 7)].update(head=H2)
    res, _ = f.run()
    assert outcomes(res) == [(7, 'skipped')] and 'head moved' in res[0][3]
    assert f.moves == [] and R.staged(PTW, 7) == {}


def test_a_head_pushed_between_the_check_and_the_move_is_not_moved():
    f = Fake([card(7, H1)], work=[])
    reads = []

    def push(p):
        reads.append(1)
        if len(reads) == 2:  # the read right before the move
            f.cards[(PTW, 7)]['head'] = H2
    f.on_read = push
    res, _ = f.run()
    assert outcomes(res) == [(7, 'skipped')] and f.moves == []


def test_a_staged_record_written_after_the_board_read_is_left_alone():
    f = Fake([card(7, H1)], work=[H1])
    f.on_read = lambda p: R.note_staged(PTW, 7, H1, board.READY, now=1.0)
    real = R.staged
    calls = []

    def staged(repo, n):  # the first look (before the card read) saw no record
        calls.append(1)
        return {} if len(calls) == 1 else real(repo, n)
    import unittest.mock as um
    with um.patch.object(R, 'staged', staged):
        res, _ = f.run()
    assert outcomes(res) == [(7, 'skipped')] and R.staged(PTW, 7)['at'] == 1.0


# Codex on PR #440: the state can change during the staging-branch check (a GitHub call).
# Every action (the record, the Human Review move, the Auto Review move) uses a card read
# after it. One row per change and per action it could hit.
DURING_COMPARE = [
    # (id, card, in work, change of the card during the compare, outcome, staged route, column after)
    ('push-before-record', card(7, H1), True, dict(head=H2), 'skipped', None, board.READY),
    ('push-before-hr-move', card(7, H1, hr=True), True, dict(head=H2), 'skipped', None, board.READY),
    ('push-before-ar-move', card(7, H1), False, dict(head=H2), 'skipped', None, board.READY),
    ('label-added-before-record', card(7, H1), True, dict(labels=[board.HUMAN_REVIEW_LABEL]),
     'to-human-review', board.HUMAN_REVIEW, board.HUMAN_REVIEW),
    ('label-removed-before-hr-move', card(7, H1, hr=True), True, dict(labels=[]), 'staged', board.READY,
     board.READY),
    ('left-ready-before-record', card(7, H1), True, dict(col=board.IN_PROGRESS), 'skipped', None,
     board.IN_PROGRESS),
    ('left-ready-before-ar-move', card(7, H1), False, dict(col=board.IN_PROGRESS), 'skipped', None,
     board.IN_PROGRESS),
]


@pytest.mark.parametrize('cid, c, inside, change, outcome, route, after', DURING_COMPARE,
                         ids=[r[0] for r in DURING_COMPARE])
def test_a_change_during_the_staging_check_is_seen_before_the_action(cid, c, inside, change, outcome, route,
                                                                      after):
    f = Fake([c], work=[H1] if inside else [])
    f.on_compare = lambda card_: card_.update(change)
    res, _ = f.run()
    assert outcomes(res) == [(7, outcome)], res
    assert R.staged(PTW, 7).get('to') == route
    if route:
        assert R.staged_head(PTW, 7) == H1
    assert f.cards[(PTW, 7)]['col'] == after


def test_a_staged_record_written_during_the_staging_check_is_left_alone():
    f = Fake([card(7, H1)], work=[H1])
    f.on_compare = lambda card_: R.note_staged(PTW, 7, H1, board.READY, now=1.0)
    res, _ = f.run()
    assert outcomes(res) == [(7, 'skipped')] and R.staged(PTW, 7)['at'] == 1.0 and f.moves == []


# Codex on PR #440 (2nd round): a cut card (route_complete False) reads its route from GitHub.
# The last card read comes after that read too, and the action makes no GitHub call after it.
DURING_ROUTE = [
    # (id, remote human-review label, in work, change of the card during the route read, outcome,
    #  staged route, column after)
    ('cut-plain-in-work', False, True, {}, 'staged', board.READY, board.READY),
    ('cut-hr-in-work', True, True, {}, 'to-human-review', board.HUMAN_REVIEW, board.HUMAN_REVIEW),
    ('cut-not-in-work', False, False, {}, 'sent-back', None, board.AUTO_REVIEW),
    ('left-ready-before-ar-move', False, False, dict(col=board.IN_PROGRESS), 'skipped', None, board.IN_PROGRESS),
    ('left-ready-before-hr-move', True, True, dict(col=board.IN_PROGRESS), 'skipped', None, board.IN_PROGRESS),
    ('left-ready-before-record', False, True, dict(col=board.IN_PROGRESS), 'skipped', None, board.IN_PROGRESS),
    ('push-before-record', False, True, dict(head=H2), 'skipped', None, board.READY),
    ('push-before-ar-move', False, False, dict(head=H2), 'skipped', None, board.READY),
    ('labels-changed-before-record', False, True, dict(review_labels=[board.HUMAN_REVIEW_LABEL]), 'skipped',
     None, board.READY),
]


@pytest.mark.parametrize('cid, hr, inside, change, outcome, route, after', DURING_ROUTE,
                         ids=[r[0] for r in DURING_ROUTE])
def test_a_change_during_the_route_read_is_seen_before_the_action(cid, hr, inside, change, outcome, route, after):
    f = Fake([dict(card(7, H1), review_labels=[], route_complete=False)], work=[H1] if inside else [])
    reads = []

    def gql(q, **v):
        reads.append(v)
        f.cards[(PTW, 7)].update(change)
        return {'repository': {'pullRequest': {
            'labels': {'pageInfo': {}, 'nodes': [{'name': board.HUMAN_REVIEW_LABEL}] if hr else []},
            'closingIssuesReferences': {'pageInfo': {}, 'nodes': []}}}}
    res, _ = f.run(gql=gql)
    assert reads, 'the cut card reads its route from GitHub'
    assert outcomes(res) == [(7, outcome)], res
    assert R.staged(PTW, 7).get('to') == route
    assert f.cards[(PTW, 7)]['col'] == after


# -- class 3: the outcome, not the attempt ----------------------------------------------------

def test_an_unknown_staging_answer_changes_nothing_and_the_next_run_tries_again():
    f = Fake([card(7, H1)], unknown=[H1])
    res, _ = f.run()
    assert outcomes(res) == [(7, 'skipped')] and f.moves == [] and R.staged(PTW, 7) == {}
    f.unknown.clear()
    f.work.add(H1)
    assert outcomes(f.run()[0]) == [(7, 'staged')]


def test_a_failed_move_records_nothing_and_the_next_run_tries_again():
    R.note_approved(PTW, 8, 'x' * 40)  # approved at another head: not this one
    f = Fake([card(7, H1), card(8, H2, hr=True)], work=[H2], fail_move=True)
    res, _ = f.run()
    assert outcomes(res) == [(7, 'error'), (8, 'error')]  # one failure never stops the pass
    assert R.staged(PTW, 8) == {} and f.cards[(PTW, 8)]['col'] == board.READY
    f.fail_move = False
    assert outcomes(f.run()[0]) == [(7, 'sent-back'), (8, 'to-human-review')]
    assert R.staged(PTW, 8)['to'] == board.HUMAN_REVIEW


def test_a_dry_run_changes_nothing():
    f = Fake([card(7, H1), card(8, H2)], work=[H1])
    res, _ = f.run(dry=True)
    assert outcomes(res) == [(7, 'dry'), (8, 'dry')] and f.moves == []
    assert R.staged(PTW, 7) == {} and R.staged(PTW, 8) == {}


# -- class 5: a second run is the same run ------------------------------------------------------

def test_a_second_run_changes_nothing_more():
    f = Fake([card(7, H1), card(8, H2), card(9, H3, hr=True)], work=[H1, H3])
    f.run()
    moves, rec = list(f.moves), {n: R.staged(PTW, n) for n in (7, 8, 9)}
    res, _ = f.run()
    assert res == [] and f.moves == moves and {n: R.staged(PTW, n) for n in (7, 8, 9)} == rec


# -- class 4: keys by repo ----------------------------------------------------------------------

def test_the_same_number_in_two_repos_does_not_collide(monkeypatch):
    b = board.Board(4, 'P', 'F', board.DEFAULT.option, (PTW, 'tangentcode/other'), True)
    monkeypatch.setattr(board, 'BOARDS', [b] + [x for x in board.BOARDS if x is not board.DEFAULT])
    R.note_staged('tangentcode/other', 7, H2, board.READY)
    f = Fake([card(7, H1), card(7, H2, repo='tangentcode/other')], work=[H1])
    res, _ = f.run(b=b)
    assert [(r, n, o) for r, n, o, _ in res] == [(PTW, 7, 'staged')]
    assert R.staged_head(PTW, 7) == H1 and R.staged_head('tangentcode/other', 7) == H2


# -- the boards ---------------------------------------------------------------------------------

def test_project_6_has_no_staging_branch_and_no_backfill():
    f = Fake([card(7, H1, repo=TS)], work=[H1], repo=TS)
    res, out = f.run(b=board.for_repo(TS))
    assert res == [] and f.moves == [] and 'nothing to backfill' in out[0] and R.staged(TS, 7) == {}


def test_after_the_backfill_the_sweep_merges_the_staged_pr():
    f = Fake([card(7, S)], work=[S])
    f.run()
    w = World([pr(7)])
    res, _ = sweep(w)
    assert res[0]['state'] == 'merged', res


@pytest.mark.parametrize('staging', ['empty', 'full'])
def test_sent_back_prs_enter_the_staging_place_one_at_a_time(staging):
    """The backfill moves each PR that is not in the staging branch to Auto Review; the
    MinBot pass marks it waiting, and the place takes one PR only when Staging is empty."""
    f = Fake([card(7, H1), card(8, H2)])
    f.run()
    ar = [dict(c, draft=False) for c in f.ready() + [f.cards[(PTW, 7)], f.cards[(PTW, 8)]]
          if c['col'] == board.AUTO_REVIEW]
    assert sorted(c['number'] for c in ar) == [7, 8]
    cols = {board.AUTO_REVIEW: ar, board.STAGING: [card(5, NEW)] if staging == 'full' else []}
    waiting = {'7': {'head': H1}, '8': {'head': H2}}
    got, why = stagingplace.admit(cols, waiting)
    if staging == 'full':
        assert got is None and '#5' in why
    else:
        assert got['number'] == 7
        cols[board.STAGING] = [got]
        cols[board.AUTO_REVIEW] = [c for c in ar if c['number'] != 7]
        assert stagingplace.admit(cols, waiting)[0] is None


# -- the real GitHub reads, faked at the shell -------------------------------------------------

@pytest.mark.parametrize('answer, want', [('ahead\n', True), ('identical', True), ('diverged', False),
                                          ('behind', False), ('', None), (RuntimeError('404'), None)])
def test_the_staging_branch_check_reads_the_compare_status(answer, want):
    calls = []

    def sh(argv):
        calls.append(argv)
        if isinstance(answer, Exception):
            raise answer
        return answer
    bf = readysweep.Backfill(board.DEFAULT, sh=sh)
    assert bf.staged_in(PTW, H1) is want
    assert calls == [['gh', 'api', f'repos/{PTW}/compare/{H1}...work', '--jq', '.status']]


# -- the exception bot: minbot is told, the script still merges -------------------------------

MINBOT = {'name': 'minbot', 'url_file': '/x/minbot.url', 'key_file': '/x/minbot.key'}


@pytest.fixture
def posts(monkeypatch):
    got = []
    monkeypatch.setattr(alerts, 'bot_post', lambda payload, bot: got.append((payload, bot)) or True)
    return got


@pytest.mark.parametrize('repo', [PTW, TS])
def test_the_exception_bot_gets_each_judgment_once_per_head_and_reason(repo, posts, monkeypatch):
    monkeypatch.setattr(board.for_repo(repo), 'exception_bot', dict(MINBOT))
    assert readysweep.sweeps(board.for_repo(repo))  # the key does not turn the script sweep off
    R.note_staged(repo, 7, S, board.READY)
    w = World([pr(repo=repo, threads=('T1',))], repo=repo)
    woke = []
    for _ in range(2):
        readysweep.Sweep(board.for_repo(repo), sh=w.sh, merge=w.merge, ready=w.ready, out=lambda x: None,
                         fallback=lambda n, why, key: woke.append(n)).run()
    assert len(posts) == 1 and woke == []
    payload, bot = posts[0]
    assert bot['name'] == 'minbot' and str(bot['url_file']) == MINBOT['url_file'] and not bot['default']
    assert payload['kind'] == 'exception' and payload['repo'] == repo and payload['pr'] == 7
    assert payload['head'] == S and 'unresolved review thread' in payload['reason']


def test_a_new_reason_or_head_is_a_new_exception(posts, monkeypatch):
    monkeypatch.setattr(board.DEFAULT, 'exception_bot', dict(MINBOT))
    R.note_staged(PTW, 7, S, board.READY)
    w = World([pr(threads=('T1',))])
    run = lambda: readysweep.Sweep(board.DEFAULT, sh=w.sh, merge=w.merge, ready=w.ready, out=lambda x: None,
                                   fallback=lambda *a: pytest.fail('no swarmbot')).run()
    run()
    w.prs[7] = pr(threads=(), mergeable='CONFLICTING')  # another reason, the same head
    run()
    R.note_staged(PTW, 7, NEW, board.READY)
    w.prs[7] = pr(head=NEW, mergeable='CONFLICTING')  # the same reason, a new head
    run()
    assert [(p['head'], 'conflicts with main' in p['reason']) for p, _ in posts] == [(S, False), (S, True), (NEW, True)]


def test_no_exception_bot_on_project_4_still_goes_to_swarmbot():
    """tangentswarm #504: Project 4 with no key has the built-in minbot (alerts.exception_bot).
    With no URL file its POST fails (the real bot_post, no network), so swarmbot still gets it."""
    assert board.DEFAULT.exception_bot is None and board.DEFAULT.owner_bot is None
    assert not alerts.minbot_wake_files()[0].exists()
    R.note_staged(PTW, 7, S, board.READY)
    w = World([pr(threads=('T1',))])
    woke = []
    readysweep.Sweep(board.DEFAULT, sh=w.sh, merge=w.merge, ready=w.ready, out=lambda x: None,
                     fallback=lambda n, why, key: woke.append(n)).run()
    assert woke == [7]


def test_no_exception_bot_key_on_project_4_tells_the_built_in_minbot(posts):
    R.note_staged(PTW, 7, S, board.READY)
    w = World([pr(threads=('T1',))])
    woke = []
    readysweep.Sweep(board.DEFAULT, sh=w.sh, merge=w.merge, ready=w.ready, out=lambda x: None,
                     fallback=lambda n, why, key: woke.append(n)).run()
    assert [b['name'] for _, b in posts] == ['minbot'] and posts[0][1]['builtin'] and woke == []


def test_project_6_with_no_exception_bot_still_tells_methbot(posts):
    R.note_staged(TS, 7, S, board.READY)
    w = World([pr(repo=TS, threads=('T1',))], repo=TS)  # a judgment (a conflict is a send-back: tangentswarm #586)
    readysweep.Sweep(board.for_repo(TS), sh=w.sh, merge=w.merge, ready=w.ready, out=lambda x: None,
                     fallback=lambda *a: pytest.fail('no swarmbot')).run()
    assert len(posts) == 1 and posts[0][1]['name'] == 'MethBot'


def test_a_failed_exception_bot_post_is_not_marked_and_goes_to_swarmbot(monkeypatch):
    monkeypatch.setattr(board.DEFAULT, 'exception_bot', dict(MINBOT))
    tries = []
    monkeypatch.setattr(alerts, 'bot_post', lambda payload, bot: tries.append(1) is not None)
    R.note_staged(PTW, 7, S, board.READY)
    w = World([pr(threads=('T1',))])
    woke = []
    for _ in range(2):
        readysweep.Sweep(board.DEFAULT, sh=w.sh, merge=w.merge, ready=w.ready, out=lambda x: None,
                         fallback=lambda n, why, key: woke.append(n)).run()
    assert len(tries) == 2 and woke == [7]  # the POST is tried again; swarmbot is told once


def test_the_exception_bot_key_comes_from_the_board_config():
    b = board._board({'number': 4, 'repos': [PTW], 'exception_bot': dict(MINBOT)}, board.DEFAULT.option, True)
    assert b.exception_bot == MINBOT and b.owner_bot is None and readysweep.sweeps(b)
    assert board._board({'number': 4, 'repos': [PTW], 'exception_bot': {'name': 'x'}},
                        board.DEFAULT.option, True).exception_bot is None  # no url_file: no bot


def test_an_owner_bot_without_an_exception_bot_is_the_exception_bot(monkeypatch):
    monkeypatch.setattr(board.for_repo(TS), 'owner_bot', {'name': 'Own', 'url_file': '/o'})
    assert alerts.exception_bot(TS)['name'] == 'Own'
    monkeypatch.setattr(board.for_repo(TS), 'exception_bot', dict(MINBOT))
    assert alerts.exception_bot(TS)['name'] == 'minbot'


# -- the command --------------------------------------------------------------------------------

def test_swarm_advance_runs_the_backfill_under_the_gate_lock_then_queues_a_sweep(monkeypatch):
    from tangentswarm import advance
    ran, locks = [], []
    real = gatelock.gate_lock

    @contextlib.contextmanager
    def lock(name):
        locks.append(name)
        with real(name):
            yield
    monkeypatch.setattr(gatelock, 'gate_lock', lock)
    monkeypatch.setattr(readysweep, 'backfill', lambda n, **k: ran.append((n, k.get('dry', False))) or [])
    n = board.DEFAULT.number
    assert advance.main(['--ready-backfill', str(n)]) == 0
    assert advance.main(['--ready-backfill', str(n), '--dry-run']) == 0
    assert ran == [(n, False), (n, True)] and locks == [f'swarm-advance --ready-backfill {n}']
    assert [r['argv'][1:] for _, r in gatelock.queued()] == [['--ready-sweep', str(n)]]


def test_a_busy_gate_lock_queues_the_backfill(monkeypatch):
    from tangentswarm import advance

    @contextlib.contextmanager
    def busy(name):
        raise gatelock.Busy('held')
        yield
    monkeypatch.setattr(gatelock, 'gate_lock', busy)
    n = str(board.DEFAULT.number)
    assert advance.main(['--ready-backfill', n]) == gatelock.EXIT_BUSY
    assert [r['argv'][1:] for _, r in gatelock.queued()] == [['--ready-backfill', n]]
