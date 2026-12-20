"""tangentswarm #795: the Pre-Merge column, between Auto Review and Merge Queue.

On a board with Merge Queue and an option id for Pre-Merge, a PR that passed the MinBot check
goes to Pre-Merge. Each pass of the place checks every Pre-Merge PR (many at once): hr-gate's
rows but 6 (served) and 9 (stack-clean), and the body status text. Only a PR that passed all of
them enters Merge Queue. The single slot (shown as Merging) keeps the sequential work.

The state matrix: Pre-Merge empty, one PR and full (three PRs); the Staging (Merging) column
empty and full; the Ready head unlabeled, human-review and mixed; a pass, a hard failure, a CI
wait and a worker-job wait; legacy state (no record, a record on an old head, a failed move);
the column on and off; Project 4 and Project 6. No network.
"""
import pytest

from tangentswarm import advance as A
from tangentswarm import board, status_api
from tangentswarm import stagingplace as S
from tangentswarm import webhook as W

from test_stagingplace import GREEN, G, F, card, place
from test_merge_queue_matrix import reader, turn_on as mq_on, wait_on, adv_with
from test_webhook import CODEX_REVIEW, Fake as WebhookFake, codex_pr

H, H2, H3 = 'a' * 40, 'b' * 40, 'c' * 40
AR, PM, MQ, ST, RD, HR, IP = (board.AUTO_REVIEW, board.PRE_MERGE, board.MERGE_QUEUE, board.STAGING,
                              board.READY, board.HUMAN_REVIEW, board.IN_PROGRESS)
OPT = 'opt-pre-merge-test'
NOW = 100000
T0 = NOW - 5  # the MinBot pass of a Pre-Merge record: a moment ago

CONFLICT = GREEN[:1] + [('2 mergeable onto main', False, 'CONFLICTS with origin/main')] + GREEN[2:]
CI_RUNS = GREEN[:3] + [('5 CI green (Linux)', False, 'web IN_PROGRESS')]
BODY = GREEN + [('7b where-to-see line', False, 'no ## Steps to reproduce')]
NO_LINUX = GREEN[:3] + [('5 CI green (Linux)', False, 'no Linux GitHub checks on this head')]
LINUX_SKIPPED = GREEN[:3] + [('5 CI green (Linux)', False, 'Linux GitHub Linux rs tests=skipped, Linux mna=skipped')]
LINUX_RED = GREEN[:3] + [('5 CI green (Linux)', False, 'Linux GitHub Linux rs tests=failure')]
LINUX_SKIPPED_OTHER_RED = GREEN[:3] + [('5 CI green (Linux)', False,
                                        "Linux GitHub Linux rs tests=skipped; other GitHub failures: [('build', 'FAILURE')]")]
STAGING_ROWS = GREEN + [('6 deployed + served', False, 'work LACKS head'), ('9 stack-clean', False, 'stacked: #3')]


@pytest.fixture(autouse=True)
def tests_set(monkeypatch):
    monkeypatch.setattr(S, 'TESTS', ('rs.yml', 'mna.yml'))


def turn_on(monkeypatch):
    """Merge Queue and Pre-Merge on for Project 4 (the example config has no id for them)."""
    mq_on(monkeypatch)
    monkeypatch.setitem(board.DEFAULT.option, PM, OPT)
    monkeypatch.setitem(board.OPTION, PM, OPT)
    monkeypatch.setitem(board.BY_ID, OPT, PM)


@pytest.fixture
def pm(monkeypatch):
    turn_on(monkeypatch)


def pre_on(*pairs):
    for n, head, since in pairs:
        S.note_premerge(n, head, now=since)


def run(cols, rows=None, g=None, f=None, out=None, now=NOW, override=None):
    g = g if g is not None else G(rows=rows)
    f = f if f is not None else F()
    out = out if out is not None else []
    g['place_card'] = reader(cols, override)
    moved = place(g, f, out, now=now).run({k: list(v) for k, v in cols.items()})
    return moved, g, f, out


# -- the board axis -------------------------------------------------------------------------

@pytest.mark.parametrize('staging, mq, pm, want', [
    (True, True, True, True),      # Project 4 with both option ids
    (True, True, False, False),    # Project 4 before the Pre-Merge option is wired: Merge Queue as before
    (True, False, True, False),    # no Merge Queue: Pre-Merge needs it
    (False, True, True, False),    # Project 6 (no staging site)
    (False, False, False, False),
], ids=['p4 on', 'p4 no pre-merge id', 'p4 no merge queue', 'p6 with ids', 'p6 off'])
def test_the_board_axis(staging, mq, pm, want):
    opts = {c: f'o-{c}' for c in board.COLUMNS if c not in board.OPTIONAL_COLS}
    if mq:
        opts[MQ] = 'o-mq'
    if pm:
        opts[PM] = 'o-pm'
    b = board.Board(9, 'P9', 'SF', opts, ['tangentcode/x'], staging)
    assert b.pre_merge is want
    assert b.pass_col == (PM if want else MQ if b.merge_queue else AR)


def test_the_column_sits_between_auto_review_and_merge_queue_and_is_optional():
    assert board.COLUMNS.index(AR) + 1 == board.COLUMNS.index(PM) == board.COLUMNS.index(MQ) - 1
    assert PM in board.OPTIONAL_COLS and not board.DEFAULT.pre_merge
    assert board.FT_STAGES.index(AR) < board.FT_STAGES.index(PM) < board.FT_STAGES.index(MQ)
    assert PM in board.FT_CLOCK_STAGES


def test_the_one_at_a_time_column_is_shown_as_merging_with_the_same_key():
    assert board.STAGING == 'Pending' and board.shown(board.STAGING) == 'Merging'
    assert board.event_names(board.STAGING) >= {'Pending', 'Staging', 'Merging'}


# -- the state matrix of the place ------------------------------------------------------------
# (id, pre-merge on, cols, Pre-Merge records [(n, head, since)], waiting records, rows,
#  want moves, want g.moves)

A5, B6, C7 = card(5), card(6, head=H2), card(7, head=H3)
FT7 = card(7, head=H3, labels=['fast-track'])
HR6 = card(6, head=H2, labels=['human-review'])
ONE = [(5, H, T0)]
THREE = [(5, H, T0), (6, H2, T0 + 1), (7, H3, T0 + 2)]

STATE_MATRIX = [
    ('pm empty, staging empty', True, {PM: []}, [], [], GREEN, [], []),
    ('pm one, pass, staging empty', True, {PM: [A5]}, ONE, [], GREEN,
     [(5, MQ), (5, ST)], [('I5', MQ), ('I5', ST)]),
    ('pm one, pass, staging full', True, {ST: [card(4)], PM: [A5]}, ONE, [], GREEN,
     [(5, MQ)], [('I5', MQ)]),
    ('pm full, all pass at once, staging full', True, {ST: [card(4)], PM: [A5, B6, C7]}, THREE, [], GREEN,
     [(5, MQ), (6, MQ), (7, MQ)], [('I5', MQ), ('I6', MQ), ('I7', MQ)]),
    ('pm full, all pass, staging empty, fast-track first', True, {PM: [A5, B6, FT7]}, THREE, [], GREEN,
     [(5, MQ), (6, MQ), (7, MQ), (7, ST)], [('I5', MQ), ('I6', MQ), ('I7', MQ), ('I7', ST)]),
    ('pm one, hard failure', True, {PM: [A5]}, ONE, [], CONFLICT, [(5, IP)], []),
    ('pm one, ci still runs', True, {PM: [A5]}, ONE, [], CI_RUNS, [], []),
    ('pm one, body job', True, {PM: [A5]}, ONE, [], BODY, [], []),
    # Codex on PR #797: no real Linux run yet is left to Merging, which starts them; real failures stay
    ('pm one, no Linux run on the head', True, {PM: [A5]}, ONE, [], NO_LINUX,
     [(5, MQ), (5, ST)], [('I5', MQ), ('I5', ST)]),
    ('pm one, Linux runs skipped', True, {PM: [A5]}, ONE, [], LINUX_SKIPPED,
     [(5, MQ), (5, ST)], [('I5', MQ), ('I5', ST)]),
    ('pm one, Linux run red', True, {PM: [A5]}, ONE, [], LINUX_RED, [(5, IP)], []),
    ('pm one, Linux skipped and other CI red', True, {PM: [A5]}, ONE, [], LINUX_SKIPPED_OTHER_RED, [(5, IP)], []),
    ('pm one, only staging rows fail', True, {PM: [A5]}, ONE, [], STAGING_ROWS,
     [(5, MQ), (5, ST)], [('I5', MQ), ('I5', ST)]),
    ('pm one, record on an old head', True, {PM: [A5]}, [(5, H2, T0)], [], GREEN, [(5, AR)], [('I5', AR)]),
    ('pm one, no record (legacy, hand move)', True, {PM: [A5]}, [], [], GREEN,
     [(5, MQ), (5, ST)], [('I5', MQ), ('I5', ST)]),
    # the fake fresh read still says Auto Review after the move, so the check waits for the next pass
    ('auto review, pre-merge record (failed move)', True, {ST: [card(4)], AR: [A5]}, ONE, [], GREEN,
     [(5, PM)], [('I5', PM)]),
    ('pm, waiting record (failed move to queue)', True, {ST: [card(4)], PM: [A5]}, ONE, [(5, H, 50)], GREEN,
     [(5, MQ)], [('I5', MQ)]),
    ('legacy waiting in auto review', True, {ST: [card(4)], AR: [A5]}, [], [(5, H, 10)], GREEN,
     [(5, MQ)], [('I5', MQ)]),
    ('ready head unlabeled', True, {RD: [card(3)], PM: [A5]}, ONE, [], GREEN, [(5, MQ)], [('I5', MQ)]),
    ('ready head human-review', True, {RD: [card(3, labels=['human-review'])], PM: [A5]}, ONE, [], GREEN,
     [(5, MQ), (5, ST)], [('I5', MQ), ('I5', ST)]),
    ('ready head unlabeled, pm mixed', True, {RD: [card(3)], PM: [A5, HR6]}, [(5, H, T0), (6, H2, T0 + 1)], [], GREEN,
     [(5, MQ), (6, MQ), (6, ST)], [('I5', MQ), ('I6', MQ), ('I6', ST)]),
    ('column off, pm card is not touched', False, {PM: [A5]}, ONE, [], GREEN, [], []),
    ('column off, merge queue as before', False, {MQ: [A5]}, [], [(5, H, 10)], GREEN, [(5, ST)], [('I5', ST)]),
]


@pytest.mark.parametrize('name, on, cols, pre, waiting, rows, want, want_g', STATE_MATRIX,
                         ids=[r[0] for r in STATE_MATRIX])
def test_each_cell_of_the_state_matrix(monkeypatch, name, on, cols, pre, waiting, rows, want, want_g):
    if on:
        turn_on(monkeypatch)
    else:
        mq_on(monkeypatch)
    pre_on(*pre)
    wait_on(*waiting)
    moved, g, f, out = run(cols, rows)
    assert moved == want, out
    assert g.moves == want_g


# -- the details of each outcome ----------------------------------------------------------

def test_a_pass_starts_the_queue_clock_and_drops_the_pre_merge_record(pm):
    pre_on((5, H, T0))
    run({ST: [card(4)], PM: [A5]})
    assert S.load()['waiting']['5'] == {'head': H, 'since': NOW}
    assert '5' not in S.load()['premerge']


def test_the_staging_rows_are_left_to_the_single_slot(pm):
    pre_on((5, H, T0))
    seen = []
    g = G(rows=STAGING_ROWS)
    g['evaluate'] = lambda pr, hr_peers=None, scratch=None: seen.append((hr_peers, scratch)) or (STAGING_ROWS, {})
    moved, *_ = run({ST: [card(4)], PM: [A5]}, g=g)
    assert moved == [(5, MQ)]
    assert seen and seen[0][0] == [] and seen[0][1] is not None  # no peers; a scratch for row 2


def test_a_hard_failure_comments_relays_and_drops_the_record(pm):
    pre_on((5, H, T0))
    moved, g, f, out = run({PM: [A5]}, CONFLICT)
    assert moved == [(5, IP)] and f.failed and 'the Pre-Merge checks failed' in f.failed[0][1]
    assert g.comments and '(Pre-Merge, mechanical)' in g.comments[0][1]
    assert '5' not in S.load()['premerge'] and S.load()['current'] is None


def test_a_failure_does_not_free_the_place_of_another_pr(pm):
    """send_back from Pre-Merge must not clear the place record of the PR in Merging."""
    pre_on((5, H, T0))
    d = S.load()
    t = NOW - 100
    d['current'] = {'pr': 4, 'head': H2, 'step': 'tests', 'started': t, 'dispatched': {'rs.yml': t, 'mna.yml': t}}
    S.save(d)
    run({ST: [card(4, head=H2)], PM: [A5]}, CONFLICT)
    cur = S.load()['current'] or {}
    assert cur.get('pr') == 4 and cur.get('started') == t and cur['dispatched']['rs.yml'] == t  # not a new record


def test_a_body_job_is_relayed_and_holds_the_worker(pm):
    pre_on((5, H, T0))
    moved, g, f, out = run({PM: [A5]}, BODY)
    assert moved == [] and f.jobs == [(5, ['body'])]
    assert S.job_holders() == [dict(pr=5, repo=S.load()['premerge']['5']['repo'], branch='b5', jobs=['body'],
                                    where='pre-merge')]
    assert S.job_holder() is None  # the place itself holds no job
    assert any('Pre-Merge waits' in line for line in out)


def test_the_park_rule_keeps_a_pre_merge_worker_with_a_job_running(pm):
    from tangentswarm import parking
    pre_on((5, H, T0))
    run({PM: [A5]}, BODY)
    repo = S.load()['premerge']['5']['repo']
    why = parking.hold_reason(repo=repo, pr=5)
    assert why and 'is in Pre-Merge' in why and 'body' in why
    assert parking.hold_reason(repo='other/repo', pr=5) is None  # class 4: keyed by repo


def test_a_status_text_hold_is_a_worker_job_too(pm):
    pre_on((5, H, T0))
    moved, g, f, out = run({PM: [A5]}, GREEN, f=F(status='says it is on staging'))
    assert moved == [] and f.jobs == [(5, ['status'])]


def test_a_wait_that_is_no_worker_job_fails_after_the_timeout(pm):
    pre_on((5, H, T0))
    moved, *_ = run({PM: [A5]}, CI_RUNS, now=T0 + S.TIMEOUT - 1)
    assert moved == []
    assert S.load()['premerge']['5']['head'] == H  # the record stays
    moved, g, f, out = run({PM: [A5]}, CI_RUNS, now=T0 + S.TIMEOUT + S.PREMERGE_EVERY + 1)
    assert moved == [(5, IP)] and 'still wait' in f.failed[0][1]


def test_worker_jobs_with_no_progress_stall_after_the_job_timeout(monkeypatch, pm):
    pre_on((5, H, T0))
    g = G(rows=BODY)
    g['worker_state'] = lambda repo, n, branch: 'idle'
    sent = []
    import tangentswarm.stall as stall
    monkeypatch.setattr(stall, 'send', lambda text, k, pr=None: sent.append((k, text)) or (True, 'sent'))
    t0 = NOW
    run({PM: [A5]}, g=g, now=t0)
    moved, g2, f, out = run({PM: [A5]}, g=g, now=t0 + S.JOB_TIMEOUT + S.PREMERGE_EVERY)
    assert moved == [(5, IP)]
    assert sent and 'pre-merge job wait' in sent[0][0] and 'was in Pre-Merge' in sent[0][1]


def test_a_recheck_waits_for_premerge_every(pm):
    pre_on((5, H, T0))
    n = []
    g = G(rows=CI_RUNS)
    g['evaluate'] = lambda pr, hr_peers=None, scratch=None: n.append(1) or (CI_RUNS, {})
    run({PM: [A5]}, g=g, now=NOW)
    run({PM: [A5]}, g=g, now=NOW + S.PREMERGE_EVERY - 1)
    assert len(n) == 1
    run({PM: [A5]}, g=g, now=NOW + S.PREMERGE_EVERY)
    assert len(n) == 2


def test_a_pr_with_no_closing_link_goes_back_from_pre_merge(pm):
    pre_on((5, H, T0))
    g = G()
    g['fetch'] = lambda n, refresh=False: {'number': n, 'headRefOid': H, 'closingIssuesReferences': {'nodes': []},
                                          'author': {'login': 'x'}, 'files': {'nodes': []}}
    moved, g, f, out = run({PM: [A5]}, g=g)
    assert moved == [(5, IP)] and 'Closes #N' in f.failed[0][1]


# -- class 1 and 5: stale reads, a new head, a duplicate pass ----------------------------------

def test_a_head_that_moved_since_the_board_read_goes_back_to_auto_review(pm):
    pre_on((5, H, T0))
    g = G()
    g['fetch'] = lambda n, refresh=False: {'number': n, 'headRefOid': H2, 'files': {'nodes': []}}
    moved, g, f, out = run({PM: [A5]}, g=g, override={5: dict(state='OPEN', head=H2, item='I5', col=PM)})
    assert moved == [(5, AR)] and g.moves == [('I5', AR)]
    assert '5' not in S.load()['premerge'] and '5' not in S.load()['waiting']


def test_a_card_that_moved_out_before_the_queue_move_is_not_moved(pm):
    pre_on((5, H, T0))
    moved, g, f, out = run({ST: [card(4)], PM: [A5]}, override={5: dict(state='OPEN', head=H, item='I5', col=IP)})
    assert moved == [] and g.moves == []


def test_a_second_pass_on_the_same_head_does_not_move_twice(pm):
    pre_on((5, H, T0))
    run({ST: [card(4)], PM: [A5]})
    moved, g, f, out = run({ST: [card(4)], MQ: [A5]})
    assert moved == [] and g.moves == []


def test_a_minbot_pass_on_the_same_head_keeps_the_pre_merge_clock():
    S.note_premerge(5, H, now=10)
    S.note_premerge(5, H, now=99)
    assert S.premerge_on(5, H)['since'] == 10
    S.note_premerge(5, H2, now=99)
    assert S.premerge_on(5, H) is None and S.premerge_on(5, H2)['since'] == 99


# -- class 3 and 6: a failed move keeps state for the next pass --------------------------------

def test_a_failed_move_to_merge_queue_keeps_the_waiting_record_and_the_next_pass_moves_it(pm):
    pre_on((5, H, T0))
    g = G()
    g['move'] = lambda item, col: (_ for _ in ()).throw(RuntimeError('item-edit failed'))
    moved, g, f, out = run({ST: [card(4)], PM: [A5]}, g=g)
    assert moved == [] and S.load()['waiting']['5']['head'] == H
    assert S.load()['premerge']['5']['head'] == H  # dropped only after the move went through
    moved, *_ = run({ST: [card(4)], PM: [A5]})
    assert moved == [(5, MQ)] and '5' not in S.load()['premerge']


def test_a_failed_move_to_in_progress_keeps_the_record(pm):
    pre_on((5, H, T0))

    class Boom(F):
        def fail(self, p, reason, relay=None, text=None):
            raise RuntimeError('item-edit failed')
    moved, g, f, out = run({PM: [A5]}, CONFLICT, f=Boom())
    assert moved == [] and S.load()['premerge']['5']['head'] == H
    assert any('Pre-Merge check stopped' in line for line in out)


def test_an_error_on_one_pr_does_not_stop_the_others(pm):
    pre_on((5, H, T0), (6, H2, T0 + 1))
    g = G()

    def fetch(n, refresh=False):
        if n == 5:
            raise RuntimeError('gql blip')
        return {'number': n, 'files': {'nodes': []}}
    g['fetch'] = fetch
    moved, *_ = run({ST: [card(4)], PM: [A5, B6]}, g=g)
    assert moved == [(6, MQ)]


def test_dry_run_moves_nothing_and_saves_nothing(pm):
    pre_on((5, H, T0))
    g, f, out = G(), F(), []
    g['place_card'] = reader({PM: [A5]})
    S.Place(g, f, dry_run=True, out=out.append, now=lambda: NOW).run({PM: [A5]})
    assert g.moves == [] and '5' not in S.load()['waiting']
    assert any(f'would move #5 {PM} -> {MQ}' in line for line in out)


def test_the_backstop_names_the_pre_merge_prs():
    S.note_premerge(5, H, now=10)
    assert '#5 run(s) the Pre-Merge checks' in S.backstop()


# -- the MinBot pass (advance.py) ----------------------------------------------------------------

def test_a_minbot_pass_moves_the_card_to_pre_merge(monkeypatch, pm):
    adv, out, moves, d = adv_with(monkeypatch, lambda n: dict(state='OPEN', head=H, item='I7', col=AR))
    assert adv.minbot_pass({AR: [card(7)]}, details=d), adv.why
    assert moves == [('I7', PM)] and S.premerge_on(7, H) and not S.waiting_on(7, H)
    assert out[-1] == f"MinBot-pass #7 at {H[:8]}: {AR} -> {PM}, the Pre-Merge checks run"


def test_a_minbot_pass_without_pre_merge_still_goes_to_merge_queue(monkeypatch):
    mq_on(monkeypatch)
    adv, out, moves, d = adv_with(monkeypatch, lambda n: dict(state='OPEN', head=H, item='I7', col=AR))
    assert adv.minbot_pass({AR: [card(7)]}, details=d)
    assert moves == [('I7', MQ)] and S.waiting_on(7, H) and not S.premerge_on(7, H)


def test_a_pr_in_pre_merge_is_not_minbot_checked_again(monkeypatch, pm):
    adv, out, moves, d = adv_with(monkeypatch, lambda n: dict(state='OPEN', head=H, item='I7', col=AR))
    assert adv.minbot_pass({AR: [card(7)]}, details=d)
    assert not adv.minbot_pass({AR: [card(7)]}, details={})


def test_a_failed_move_to_pre_merge_is_moved_by_the_place(monkeypatch, pm):
    adv, out, moves, d = adv_with(monkeypatch, lambda n: dict(state='OPEN', head=H, item='I7', col=AR),
                                  fail='item-edit failed')
    assert adv.minbot_pass({AR: [card(7)]}, details=d)
    assert moves == [] and 'the place moves it' in out[-1] and S.premerge_on(7, H)
    moved, *_ = run({ST: [card(4)], AR: [card(7)]})
    assert moved[:1] == [(7, PM)]


def test_the_auto_review_pass_sends_back_a_pre_merge_pr_too(monkeypatch, pm):
    seen = []
    c = A.Cascade.__new__(A.Cascade)
    c.out = lambda line: None
    c.ar_details = lambda ar: ({p['number']: {'headRefOid': p['head'], 'state': 'OPEN'} for p in ar}, set())
    c.open_prs_once = lambda: (lambda: [])
    c.back_to_rework = lambda p, d: seen.append((p['number'], p.get('col'))) or 'sent back'
    c.retry_minbot = lambda *a, **kw: None
    monkeypatch.setattr(A, 'load_failed', lambda: {})
    A.Cascade.auto_review(c, {AR: [card(5)], PM: [card(6, head=H2)], MQ: [card(7, head=H3)]})
    assert seen == [(5, None), (6, PM), (7, MQ)]


# -- the webhook: a new head in Pre-Merge ----------------------------------------------------------

def test_a_new_head_in_pre_merge_goes_back_to_auto_review_and_wakes_the_cascade(monkeypatch, pm):
    ex = WebhookFake(col=PM, full=dict(codex_pr(), isDraft=False))
    ex.run(W.Action('handoff', 7, args={'push': True}))
    assert ex.calls[0][-1] == board.OPTION[AR]
    assert CODEX_REVIEW in ex.calls and ex.cascades == [1]


# -- the column lists that name the flow columns (the class of #742's Codex rounds) ----------------

def test_every_flow_column_list_names_pre_merge():
    from tangentswarm import blocked, colsweep, labels, oneactive, sanity, stophook, watchdog
    for name, cols in [('oneactive.FLOW_COLS', oneactive.FLOW_COLS), ('oneactive.MOVE_FROM', oneactive.MOVE_FROM),
                       ('stophook.ASK_COLS', stophook.ASK_COLS), ('colsweep.PR_FLOW_COLS', colsweep.PR_FLOW_COLS),
                       ('labels.ASSIGNED_COLS', labels.ASSIGNED_COLS),
                       ('watchdog.ISSUE_SWEEP_COLS', watchdog.ISSUE_SWEEP_COLS),
                       ('sanity.FLOW_COLS', sanity.FLOW_COLS), ('sanity.READY_COLS', sanity.READY_COLS),
                       ('blocked.WORK_PR_COLS', blocked.WORK_PR_COLS), ('blocked.FOLLOW_COLS', blocked.FOLLOW_COLS)]:
        assert PM in cols, name


# -- the status API ----------------------------------------------------------------------------------

def test_the_status_api_shows_the_column_only_where_it_is_configured(monkeypatch):
    mq_on(monkeypatch)
    off = [p['key'] for p in status_api.places(board.DEFAULT, [])]
    assert PM not in off
    turn_on(monkeypatch)
    on = [p['key'] for p in status_api.places(board.DEFAULT, [])]
    assert on.index(AR) + 1 == on.index(PM) and on.index(PM) + 1 == on.index(MQ) < on.index(ST)
    by = {p['key']: p for p in status_api.places(board.DEFAULT, [])}
    assert by[ST]['name'] == 'Merging'


def test_the_transitions_go_auto_review_pre_merge_merge_queue_merging(monkeypatch):
    def steps(b):
        return {t['name']: (t['from'], t['to']) for t in status_api.transitions(b)['transitions']}
    mq_on(monkeypatch)
    off = steps(board.DEFAULT)
    assert off['MinBot pass'] == ([AR], MQ) and 'Pre-Merge pass' not in off
    turn_on(monkeypatch)
    on = steps(board.DEFAULT)
    assert on['MinBot pass'] == ([AR], PM) and on['Pre-Merge pass'] == ([PM], MQ)
    assert on['Pre-Merge fail'] == ([PM], IP) and on['new head in Pre-Merge'] == ([PM], AR)
    assert on['to Staging'] == ([MQ], ST)
    assert PM in on['back to work'][0] and PM in on['needs input'][0]


# -- Codex on PR #797 (class 1): the card is read again right before a failure or a relay ----------

@pytest.mark.parametrize('rows, now', [
    (CONFLICT, NOW),                                 # a hard failure
    (CI_RUNS, T0 + S.TIMEOUT + 1),                   # a wait past the timeout
    (BODY, NOW),                                     # a worker job relay
], ids=['hard failure', 'timeout', 'job relay'])
@pytest.mark.parametrize('now_card', [
    dict(state='OPEN', head=H, item='I5', col=board.NEEDS_INPUT),  # a person asked a question
    dict(state='OPEN', head=H2, item='I5', col=PM),                # a new head since the board read
    dict(state='OPEN', head=H, item='I5', col=PM, draft=True),     # back to draft
], ids=['needs input', 'new head', 'draft'])
def test_a_card_that_changed_is_not_sent_back_or_relayed(pm, rows, now, now_card):
    pre_on((5, H, T0))
    moved, g, f, out = run({PM: [A5]}, rows, now=now, override={5: now_card})
    assert moved == [] and g.moves == [] and f.failed == [] and f.jobs == [] and g.comments == []
    assert S.load()['premerge']['5']['head'] == H  # the next pass decides
    assert any('changed since the board read' in line for line in out)


def test_premerge_row_keeps_every_other_row():
    for row in GREEN + CONFLICT + CI_RUNS + LINUX_RED + LINUX_SKIPPED_OTHER_RED:
        if row[0].startswith('5 ') and not row[1]:
            assert S.premerge_row(row) == row
    assert S.premerge_row(NO_LINUX[-1])[1] is True
