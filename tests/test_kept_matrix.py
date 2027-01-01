"""tangentswarm #981 (methodology #438): platform #1446 was closed as a duplicate of #1441, which
had no closing link to issue #1416 yet. #1416 went back to Backlog, and the launcher opened #1448.

An issue whose closed PR has an answer that names the open PR that keeps the work stays in Active
until that PR ends. No network: GitHub is the World of test_closed_issue_matrix."""
import threading

import pytest

from tangentswarm import board, colsweep, kept as K, slots, watchdog as WD
from tangentswarm import webhook as W
from pairwise import each, pairs
from test_closed_issue_matrix import ACTIVE, BACKLOG, METH, P4, P6, PLAT, TS, World, _ex
from test_watchdog import T0, Rig, _snap, snap_node

DUP, KEPT, NEXT, ISSUE = 1446, 1441, 1450, 1416
KEEP = ('Answer from minbot: Option 1. Keep the test-selection work in #1441 and close #1446 without merging. '
        'Add "Fixes #1416" to #1441.')
HUMAN = {'__typename': 'User', 'login': W.MICHAL}


def said(body, user=None):
    return {'body': body, 'author': user or HUMAN}


def world(b=P4, repo=PLAT, body=KEEP, state='OPEN', **issue):
    """DUP is closed with the comment body; KEPT has state; the issue has no other PR."""
    w = World(b, repo)
    w.issue(ISSUE, **{'col': ACTIVE, **issue})
    w.comments, w.states = {DUP: [said(body)]}, {KEPT: state, DUP: 'CLOSED'}
    return w


def close(w, ex, n=DUP):
    ex.repo, ex.board_ = w.repo, w.b
    ex.do_closed_issue(W.Action('closed_issue', n, 'closed'))
    return ex


def col(w, n=ISSUE):
    return w.issues[(w.repo, n)]['col']


# -- the words --------------------------------------------------------------------------------

@pytest.mark.parametrize('body, want', [
    (KEEP, [KEPT]),
    ("Answer from minbot: close #1446. Its work is already in #1441, as decided on #1445.", [KEPT]),
    ("Don't open a new PR for #1416. Its PR is #1441.", [KEPT]),
    ("Closing as a duplicate, per minbot's answer: #1441 is the PR for #1416.", [KEPT]),
    ('A duplicate of #1441.', [KEPT]),
    ('Superseded by https://github.com/tangentcode/platform/pull/1441', [KEPT]),
    ('Closed in favor of PR #1441', [KEPT]),
    ('**Keep** PR #1441 and close this one', [KEPT]),
    ('Keep the work in tangentcode/platform#1441', [KEPT]),
])
def test_the_words_that_name_the_kept_pr(body, want):
    assert K.named(body, PLAT, DUP) == (want, True)


@pytest.mark.parametrize('body', [
    'Close it. We do not need this.', 'Blocked by #1441.', 'See #1441 for the map.', '',
    'Keep the work in #1446.', 'Keep the work in tangentcode/methodology#1441.', '> keep the work in #1441\n\nNo.'])
def test_other_words_name_no_kept_pr(body):
    assert K.named(body, PLAT, DUP) == ([], False)


@pytest.mark.parametrize('body', ['This is not a duplicate of #1441.', "Don't keep the work in #1441."])
def test_a_denial_names_none_but_it_is_said(body):
    assert K.named(body, PLAT, DUP) == ([], True)


# -- the matrix: a duplicate closes -----------------------------------------------------------

CASES = {  # the world -> the column of the issue after the close
    'the kept PR is open': (dict(), ACTIVE),
    'the kept PR is closed': (dict(state='CLOSED'), BACKLOG),
    'the kept PR is merged': (dict(state='MERGED'), BACKLOG),
    'the number is an issue': (dict(state=None), BACKLOG),
    'no kept PR is named': (dict(body='Close it. We do not need this.'), BACKLOG),
    'the kept PR closes the issue already': (dict(prs=[(KEPT, 'OPEN')]), ACTIVE),
    'the issue is in Backlog': (dict(col=BACKLOG), BACKLOG),
    'the issue is in Needs Input': (dict(col=board.NEEDS_INPUT), board.NEEDS_INPUT),
}
STATE_MATRIX = [(b, repo, k) for (b, repo), k in each(((P4, PLAT), (P6, TS), (P6, METH)), CASES)]


@pytest.mark.parametrize('b, repo, case', STATE_MATRIX, ids=[f'project {b.number}-{r}-{k}' for b, r, k in STATE_MATRIX])
def test_a_closed_duplicate(b, repo, case, monkeypatch):
    spec, want = CASES[case]
    w = world(b, repo, **spec)
    close(w, _ex(w, monkeypatch))
    assert col(w) == want
    assert K.held() == ({(repo, ISSUE)} if case == 'the kept PR is open' else set())


ENDS = {  # (the state of the kept PR, the issue's PRs, its state) -> its column and the hold
    'open': ('OPEN', [], 'OPEN', ACTIVE, True),
    'open, with the link': ('OPEN', [(KEPT, 'OPEN')], 'OPEN', ACTIVE, True),
    'closed, no link': ('CLOSED', [], 'OPEN', BACKLOG, False),
    'merged, no link': ('MERGED', [], 'OPEN', BACKLOG, False),
    'merged, with the link': ('MERGED', [(KEPT, 'MERGED')], 'OPEN', ACTIVE, False),
    'merged, the issue is closed': ('MERGED', [(KEPT, 'MERGED')], 'CLOSED', ACTIVE, False),
    'closed, another open PR has the link': ('CLOSED', [(NEXT, 'OPEN')], 'OPEN', ACTIVE, False),
}
END_MATRIX = [(b, repo, k) for b, repo in ((P4, PLAT), (P6, TS)) for k in ENDS]


@pytest.mark.parametrize('b, repo, case', END_MATRIX, ids=[f'project {b.number}-{k}' for b, _, k in END_MATRIX])
def test_the_kept_pr_ends(b, repo, case, monkeypatch):
    state, prs, issue_state, want, holds = ENDS[case]
    w = world(b, repo)
    ex = close(w, _ex(w, monkeypatch))
    w.states[KEPT] = state
    w.issues[(repo, ISSUE)].update(prs=prs, state=issue_state)
    ex.end_holds(KEPT)
    assert (col(w), bool(K.held())) == (want, holds)


# -- who says it -------------------------------------------------------------------------------

def test_a_question_that_lists_the_options_and_a_strangers_words_hold_nothing(monkeypatch):
    from tangentswarm.stophook import QUESTION_MARK
    for c in (said(f'{QUESTION_MARK}\n1. Keep the work in #1441 and close #1446 (my pick).'),
              said('Keep the work in #1441.', {'__typename': 'User', 'login': 'someone'})):
        w = world()
        w.comments[DUP] = [c]
        close(w, _ex(w, monkeypatch))
        assert col(w) == BACKLOG and K.held() == set()


def test_the_minbot_app_decides_on_platform(monkeypatch):
    w = world()
    w.comments[DUP] = [said(KEEP, {'__typename': 'Bot', 'login': W.MINBOT_APP})]
    close(w, _ex(w, monkeypatch))
    assert col(w) == ACTIVE


def test_the_newest_word_wins(monkeypatch):
    w = world()
    w.comments[DUP] += [said('This is not a duplicate of #1441. Close it.')]
    close(w, _ex(w, monkeypatch))
    assert col(w) == BACKLOG


# -- order, failures and races ----------------------------------------------------------------

def test_the_kept_pr_closes_while_the_hold_is_written(monkeypatch):
    """AGENTS.md class 1: its close event found no record, so the hold must see the close."""
    w = world()
    real = K._save

    def save(d):
        real(d)
        w.states[KEPT] = 'CLOSED'
    monkeypatch.setattr(K, '_save', save)
    close(w, _ex(w, monkeypatch))
    assert col(w) == BACKLOG and K.held() == set()


def test_a_close_minutes_after_the_launch_is_held(monkeypatch):
    """The launch record still counts as in flight then; the next sweep would move the issue."""
    w = world()
    close(w, _ex(w, monkeypatch, held=lambda c: True))
    assert K.held() == {(PLAT, ISSUE)}


def test_the_same_close_twice_and_a_late_end_event(monkeypatch):
    """AGENTS.md class 5: a repeat changes nothing, and an end event of an open PR ends nothing."""
    w = world()
    ex = _ex(w, monkeypatch)
    close(w, ex)
    close(w, ex)
    ex.end_holds(KEPT)
    assert w.moves == [] and K.held() == {(PLAT, ISSUE)}


def test_a_failed_move_keeps_the_hold_and_the_next_try_ends_it(monkeypatch):
    """AGENTS.md classes 3 and 6."""
    w = world()
    ex = close(w, _ex(w, monkeypatch))
    w.states[KEPT], w.fail = 'CLOSED', RuntimeError('boom')
    with pytest.raises(RuntimeError):
        ex.end_holds(KEPT)
    assert K.held() == {(PLAT, ISSUE)} and col(w) == ACTIVE
    w.fail = None
    ex.end_holds(KEPT)
    assert K.held() == set() and col(w) == BACKLOG


def test_a_failed_comment_read_moves_nothing(monkeypatch):
    w = world()
    monkeypatch.setattr(K, 'kept_pr', lambda *a: (_ for _ in ()).throw(RuntimeError('502')))
    with pytest.raises(RuntimeError):
        close(w, _ex(w, monkeypatch))
    assert w.moves == [] and col(w) == ACTIVE


def test_the_kept_pr_is_a_duplicate_too(monkeypatch):
    w = world()
    ex = close(w, _ex(w, monkeypatch))
    w.closes = []  # the kept PR never got the link
    w.states.update({KEPT: 'CLOSED', NEXT: 'OPEN'})
    w.comments[KEPT] = [said(f'Superseded by #{NEXT}.')]
    close(w, ex, KEPT)
    assert col(w) == ACTIVE and K.load()[K.key(PLAT, ISSUE)]['kept'] == NEXT


def test_the_close_of_the_kept_pr_ends_the_hold(monkeypatch):
    w = world()
    ex = close(w, _ex(w, monkeypatch))
    w.closes, w.states[KEPT] = [], 'CLOSED'
    close(w, ex, KEPT)
    assert w.moves == [(PLAT, ISSUE, ACTIVE, BACKLOG, 'issue')]


def test_the_merge_handler_ends_the_hold(monkeypatch):
    w = world(P6, TS)
    ex = close(w, _ex(w, monkeypatch))
    w.closes, w.states[KEPT] = [], 'MERGED'
    for name, fake in dict(cascade=None, card=(None, None), drop_done_labels=None).items():
        monkeypatch.setattr(ex, name, lambda *a, fake=fake, **k: fake)
    ex.do_merged(W.Action('merged', KEPT, 'merged', {}))
    assert w.moves == [(TS, ISSUE, ACTIVE, BACKLOG, 'issue')] and K.held() == set()


def test_the_same_pr_number_in_another_repo_ends_nothing(monkeypatch):
    """AGENTS.md class 4."""
    w = world(P6, TS)
    ex = close(w, _ex(w, monkeypatch))
    w.states[KEPT] = 'CLOSED'
    ex.repo = METH
    ex.end_holds(KEPT)
    assert w.moves == [] and K.held() == {(TS, ISSUE)}


def test_a_dry_run_writes_nothing(monkeypatch):
    w = world()
    ex = close(w, _ex(w, monkeypatch, dry=True))
    assert w.moves == [] and K.load() == {} and any('stays in Active' in l for l in ex.done)


def test_two_writers_keep_both_records():
    """AGENTS.md class 2."""
    ts = [threading.Thread(target=K.hold, args=(PLAT, n, f'I{n}', DUP, KEPT)) for n in range(1, 21)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(K.held()) == 20


# -- Codex on PR #984: another hold, another closed PR ----------------------------------------

OTHER = 1448  # a second closed PR of the issue


def two(b, repo, said_on):
    """DUP and OTHER are closed PRs of the issue; the answers {PR: the PR it names}."""
    w = world(b, repo, prs=[(DUP, 'CLOSED'), (OTHER, 'CLOSED')])
    w.comments = {p: [said(f'Superseded by #{k}.')] for p, k in said_on.items()}
    w.states[NEXT] = 'OPEN'
    return w


@pytest.mark.parametrize('b, repo', [(P4, PLAT), (P6, TS)])
@pytest.mark.parametrize('order', [(DUP, OTHER), (OTHER, DUP)])
@pytest.mark.parametrize('said_on', [{DUP: KEPT}, {OTHER: KEPT}, {DUP: KEPT, OTHER: NEXT}])
def test_two_closed_prs_in_any_order(b, repo, order, said_on, monkeypatch):
    """The close with no answer moves nothing while a kept PR is open, also when it comes first."""
    w = two(b, repo, said_on)
    ex = _ex(w, monkeypatch)
    for pr in order:
        close(w, ex, pr)
        assert col(w) == ACTIVE and K.held() == {(repo, ISSUE)}
    for k in sorted(set(said_on.values())):  # the hold lasts until the last kept PR has ended
        assert col(w) == ACTIVE
        w.states[k] = 'CLOSED'
        ex.end_holds(k)
    ex.end_holds(KEPT)
    ex.end_holds(NEXT)
    assert col(w) == BACKLOG and K.held() == set()


def test_a_hold_stays_when_a_pr_with_no_answer_closes_and_the_duplicate_lost_its_link(monkeypatch):
    w = world()
    ex = close(w, _ex(w, monkeypatch))
    close(w, ex, OTHER)
    assert w.moves == [] and K.load()[K.key(PLAT, ISSUE)]['kept'] == KEPT


CHAINS = {  # the answers {PR: the PRs it names}, the states -> the PR that the issue waits for
    'one closed keeper': ({DUP: [KEPT], KEPT: [NEXT]}, {NEXT: 'OPEN'}, NEXT),
    'two closed keepers': ({DUP: [KEPT], KEPT: [NEXT], NEXT: [1460]}, {NEXT: 'CLOSED', 1460: 'OPEN'}, 1460),
    'the closed keeper has no answer': ({DUP: [KEPT]}, {}, None),
    'the last keeper is merged': ({DUP: [KEPT], KEPT: [NEXT]}, {NEXT: 'MERGED'}, None),
    'a merged keeper is not followed': ({DUP: [KEPT], KEPT: [NEXT]}, {KEPT: 'MERGED', NEXT: 'OPEN'}, None),
    'a circle': ({DUP: [KEPT], KEPT: [NEXT], NEXT: [KEPT, DUP]}, {NEXT: 'CLOSED'}, None),
    'a circle with a way out': ({DUP: [KEPT], KEPT: [DUP, NEXT]}, {NEXT: 'OPEN'}, NEXT),
    'the second named PR leads on': ({DUP: [KEPT, 1470], 1470: [NEXT]}, {1470: 'CLOSED', NEXT: 'OPEN'}, NEXT),
}
CHAIN_MATRIX = [(b, repo, k, order) for (b, repo), k, order in pairs(
    ((P4, PLAT), (P6, TS)), CHAINS, ('keeper first', 'duplicate first'))]


@pytest.mark.parametrize('b, repo, case, order', CHAIN_MATRIX,
                         ids=[f'project {b.number}-{k}-{o}' for b, _, k, o in CHAIN_MATRIX])
def test_a_keeper_that_was_closed_too_is_followed(b, repo, case, order, monkeypatch):
    """Codex on PR #984: the keeper closed as a duplicate, with no link to the issue, before or
    after the close event of the first duplicate."""
    answers, states, want = CHAINS[case]
    w = world(b, repo, state='CLOSED')
    w.states.update(states)
    w.comments = {p: [said(' '.join(f'Superseded by #{n}.' for n in ns))] for p, ns in answers.items()}
    ex, link = _ex(w, monkeypatch), w.closes
    for pr in (KEPT, DUP) if order == 'keeper first' else (DUP, KEPT):
        w.closes = link if pr == DUP else []
        close(w, ex, pr)
    rec = K.load().get(K.key(repo, ISSUE)) or {}
    assert (col(w), rec.get('kept')) == (ACTIVE if want else BACKLOG, want)


def test_the_hold_follows_the_chain_when_the_last_keeper_ends(monkeypatch):
    w = world(state='CLOSED')
    w.states[NEXT] = 'OPEN'
    w.comments[KEPT] = [said(f'Superseded by #{NEXT}.')]
    ex = close(w, _ex(w, monkeypatch))
    w.states.update({NEXT: 'CLOSED', 1460: 'OPEN'})
    w.comments[NEXT] = [said('Superseded by #1460.')]
    ex.end_holds(NEXT)
    assert w.moves == [] and K.load()[K.key(PLAT, ISSUE)]['kept'] == 1460


def test_a_new_hold_waits_for_a_release_in_progress(monkeypatch):
    """The release holds the lock from its first read to its move: a hold written by another handler
    during the reads is not lost, and the release does not act on it half way."""
    w = world()
    ex = close(w, _ex(w, monkeypatch))
    w.states[KEPT] = 'CLOSED'
    seen, ts = [], []

    def hold():
        K.hold(PLAT, ISSUE, w.item(PLAT, ISSUE), OTHER, NEXT)
        seen.append(col(w))

    def before(w):
        if not ts:
            ts.append(threading.Thread(target=hold))
            ts[0].start()
            ts[0].join(0.2)
            assert ts[0].is_alive()  # it waits for the lock
    w.before_item_read = before
    ex.end_holds(KEPT)
    ts[0].join(10)
    assert seen == [BACKLOG]


def test_a_hold_replaced_before_the_release_gets_the_lock_stays(monkeypatch):
    """The release read the old record; the webhook then held the issue for an open PR."""
    w = world()
    ex = close(w, _ex(w, monkeypatch))
    w.states.update({KEPT: 'CLOSED', NEXT: 'OPEN'})
    real = K.settle

    def settle(*a, **k):
        K.hold(PLAT, ISSUE, w.item(PLAT, ISSUE), OTHER, NEXT)
        return real(*a, **k)
    monkeypatch.setattr(K, 'settle', settle)
    ex.end_holds(KEPT)
    assert w.moves == [] and K.load()[K.key(PLAT, ISSUE)]['kept'] == NEXT


def test_a_card_moved_during_the_answer_reads_is_not_moved(monkeypatch):
    w = world(state='CLOSED')
    real = K.kept_pr

    def kept_pr(*a):
        w.issues[(PLAT, ISSUE)]['col'] = board.TRIAGE
        return real(*a)
    monkeypatch.setattr(K, 'kept_pr', kept_pr)
    close(w, _ex(w, monkeypatch))
    assert w.moves == [] and col(w) == board.TRIAGE


@pytest.mark.parametrize('text', ['', 'not json', '[]', '{"a": 1}'])
def test_a_bad_store_is_no_hold(text):
    K.store_path().parent.mkdir(parents=True, exist_ok=True)
    K.store_path().write_text(text)
    assert K.held() == set()


# -- the sweep, the picker and the sanity check -----------------------------------------------

@pytest.mark.parametrize('state, moved', [('OPEN', False), ('CLOSED', True)])
def test_the_sweep_leaves_a_held_issue_and_ends_a_hold_whose_event_was_lost(state, moved, monkeypatch):
    w = world(state=state)
    monkeypatch.setattr(board, 'move_card', w.move_card)
    r = Rig([snap_node(ISSUE, ACTIVE, kind='Issue')])
    snap = _snap(r)
    K.hold(PLAT, ISSUE, w.item(PLAT, ISSUE), DUP, KEPT)
    r.w.g['gql'] = lambda q, **v: {} if 'search(' in q else w.gql(q, **v)
    r.w.sweep_pass(snap, T0)
    assert r.moves == [] and r.incidents == []  # the old snapshot moves nothing a second time
    assert w.moves == ([(PLAT, ISSUE, ACTIVE, BACKLOG, 'issue')] if moved else [])
    assert bool(K.held()) != moved


def test_a_sweep_with_a_failed_read_keeps_the_hold(monkeypatch):
    r = Rig([snap_node(ISSUE, ACTIVE, kind='Issue')])
    snap = _snap(r)
    K.hold(PLAT, ISSUE, 'I', DUP, KEPT)

    def gql(q, **v):
        if 'search(' in q:
            return {}
        raise RuntimeError('502')
    r.w.g['gql'] = gql
    out = r.w.sweep_pass(snap, T0)
    assert r.moves == [] and K.held() == {(PLAT, ISSUE)} and any('502' in l for l in out)


def test_the_picker_names_the_issue_only_after_the_hold(monkeypatch):
    """The incident: START_CLAUDE named #1416 right after the close of #1446."""
    w = world()
    ex = close(w, _ex(w, monkeypatch))

    def picks():
        return [i['number'] for i in slots.backlog_issues(_snap(Rig([snap_node(ISSUE, col(w), kind='Issue')])))]
    assert picks() == []
    w.states[KEPT] = 'CLOSED'
    ex.end_holds(KEPT)
    assert picks() == [ISSUE]


def test_a_held_issue_in_a_pr_column_goes_to_active():
    """minbot moves the closing issue to In Progress with its answer (#647)."""
    c = dict(kind='issue', repo=PLAT, n=ISSUE, col=board.IN_PROGRESS, state='OPEN', prs=[], labels=())
    assert colsweep.decide(c)[2] == BACKLOG
    K.hold(PLAT, ISSUE, 'I', DUP, KEPT)
    assert colsweep.decide(c)[2] == ACTIVE and colsweep.decide(dict(c, repo=TS))[2] == BACKLOG


# -- the other swarm moves into Backlog -------------------------------------------------------

def test_no_guarded_move_runs_while_the_issue_is_held():
    ran = []
    assert K.unless_held(PLAT, ISSUE, lambda: ran.append(1) or 'x') == (True, 'x')
    K.hold(PLAT, ISSUE, 'I', DUP, KEPT)
    assert K.unless_held(PLAT, ISSUE, lambda: ran.append(2)) == (False, None)
    assert K.unless_held(TS, ISSUE, lambda: ran.append(3)) == (True, None)  # AGENTS.md class 4
    assert ran == [1, 3]


def test_the_sweep_sees_a_hold_written_after_its_first_read(monkeypatch):
    from tangentswarm import umbrella
    r = Rig([snap_node(ISSUE, ACTIVE, kind='Issue')])
    snap = _snap(r)
    monkeypatch.setattr(umbrella, 'check', lambda repo, n: K.hold(PLAT, ISSUE, 'I', DUP, KEPT))
    out = r.w.sweep_pass(snap, T0)
    assert r.moves == [] and any('an open PR keeps its work' in l for l in out)


def test_the_column_sweep_sees_a_hold_written_after_its_read():
    c = dict(kind='issue', repo=PLAT, n=ISSUE, item='I', col=board.IN_PROGRESS, state='OPEN', prs=[], labels=())
    d, moves = colsweep.decide(c), []
    real = colsweep.read_card
    with pytest.MonkeyPatch.context() as m:
        m.setattr(colsweep, 'decide', lambda f: d)  # decided just before the hold
        m.setattr(colsweep, 'read_card', lambda *a: K.hold(PLAT, ISSUE, 'I', DUP, KEPT) or c)
        line = colsweep.act(None, c, P4, d, True, lambda *a: moves.append(a), None, lambda *a: None)
    assert real is colsweep.read_card and moves == [] and 'keeps its work' in line


@pytest.mark.parametrize('held', [False, True])
def test_an_unblocked_issue_goes_to_active_while_it_is_held(held, monkeypatch):
    from tangentswarm import blocked, blockers
    monkeypatch.setattr(blocked, 'read_item', lambda *a, **k: {'state': 'OPEN', '__typename': 'Issue'})
    monkeypatch.setattr(blocked, 'card_now', lambda *a: ('I', board.BLOCKED))
    monkeypatch.setattr(blocked, 'work_prs', lambda *a: [])
    monkeypatch.setattr(blockers, 'forget', lambda *a: None)
    if held:
        K.hold(PLAT, ISSUE, 'I', DUP, KEPT)
    moves = []
    blocked.next_step(PLAT, ISSUE, '', None, 'k', gql=object(), sh=lambda a: '[]', move=lambda *a: moves.append(a[4]))
    assert moves == [ACTIVE if held else BACKLOG]


@pytest.mark.parametrize('held', [False, True])
def test_an_approval_into_active_leaves_a_held_issue(held, monkeypatch):
    w = world()
    ex = _ex(w, monkeypatch)
    ex.repo, ex.board_, ex.node_kind = PLAT, P4, 'Issue'
    monkeypatch.setattr(ex, 'pr_of', lambda node: ISSUE)
    real, moves = w.gql, []
    ex.g['gql'] = lambda q, **v: {'repository': {'issue': {'state': 'OPEN'}}} if q == W.APPROVED_ISSUE_Q else real(q, **v)
    monkeypatch.setattr(ex, 'move', lambda n, item, to, **k: moves.append(to) or True)
    if held:
        K.hold(PLAT, ISSUE, 'I', DUP, KEPT)
    ex.do_approved_active(W.Action('approved_active', None, '', dict(node='N')))
    assert moves == ([] if held else [BACKLOG])


@pytest.mark.parametrize('late', [False, True])
def test_an_issue_card_in_a_pr_column_sees_a_hold_written_after_the_decision(late, monkeypatch):
    w = world(col=board.IN_PROGRESS)
    ex = _ex(w, monkeypatch, held=lambda c: late and K.hold(PLAT, ISSUE, 'I', DUP, KEPT))
    ex.repo, ex.board_, ex.node_kind, moves = PLAT, P4, 'Issue', []
    monkeypatch.setattr(ex, 'pr_of', lambda node: ISSUE)
    monkeypatch.setattr(board, 'move_card', lambda g, item, to, *a, **k: moves.append(to))
    ex.do_issue_col(W.Action('issue_col', None, '', dict(node='N', item=w.item(PLAT, ISSUE))))
    assert moves == ([] if late else [BACKLOG])
