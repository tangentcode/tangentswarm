"""tangentswarm #467 (platform #783): a PR without a closing link never holds the place.

Platform #783 sat in Ready for hours: each Ready sweep refused it (no closing link), and the
one-at-a-time Staging place kept 11 Auto Review PRs waiting behind it. Now:
  - the MinBot check (Project 4: Advance.minbot_pass; Project 6: boardflow.minbot_repo) sends
    a PR that closes no issue back to its worker, so it never waits for the place or goes to
    Ready;
  - the Staging place reads the PR again at entry (Place.no_entry) and in the gate step, and
    sends such a PR back to In Progress; the next waiting PR enters in the same pass;
  - the plain Ready sweep sends back a PR refused for a reason its worker can fix (no closing
    link, no state-matrix test), after a fresh read of the card and the PR.

State matrix (AGENTS.md, #243). Columns: Auto Review (one PR, several, a waiting queue),
Staging (empty, full), Ready (empty, an unlabeled PR, a human-review PR, a mixed order).
Boards: Project 4 (staging) and Project 6 (no staging). The changed code reads no feature
flag. Each STATE_MATRIX row is one reachable cell.
"""
import pytest

from tangentswarm import advance as A, board, boardflow, promoted, readymerge as R, readysweep, slots
from tangentswarm import stagingplace as S
from test_advance import Gate, codex_pr as p4_codex
from test_advance import run as p4_run
from test_boardflow_rework_matrix import World as P6World, det, CONFLICT
from test_boardflow_matrix import node
from test_boards import B6, TS
from test_readysweep_matrix import PTW, METH, World as ReadyWorld, pr as ready_pr, sweep
from test_stagingplace import F, G, card, ok, place, wait

AR, ST, RD, HR, IP = board.AUTO_REVIEW, board.STAGING, board.READY, board.HUMAN_REVIEW, board.IN_PROGRESS
H = 'a' * 40
LINK = {'closingIssuesReferences': {'nodes': [{'number': 900}]}}
NONE = {'closingIssuesReferences': {'nodes': []}}


# -- the place: entry and the gate step (Project 4) -------------------------------------------

def fetcher(no_link=(), moved=(), fails=()):
    """The place's fresh PR read: no closing link for no_link, a new head for moved."""
    def fetch(n, refresh=False):
        if n in fails:
            raise RuntimeError('read failed')
        d = {'number': n, 'files': {'nodes': [{'path': 'web/x.ts'}]}, 'headRefOid': 'f' * 40 if n in moved else H}
        d.update(NONE if n in no_link else LINK)
        return d
    return fetch


def by_a_person(repo, n):
    """tangentswarm #576: the place reads the author of a PR with no closing link by REST."""
    return {'author': {'login': 'tangentstorm'}}


# (cell, cols, waiting, no_link, moved, fails, entered, sent back)
PLACE = [
    ('staging empty, ready empty, one unlabeled PR with no link: sent back, nothing enters',
     {AR: [card(5)]}, [5], [5], [], [], None, [5]),
    ('staging empty, ready empty, no link at the head of the queue: the next PR enters',
     {AR: [card(5), card(6)]}, [5, 6], [5], [], [], 6, [5]),
    ('staging empty, an unlabeled PR in ready: a human-review PR with no link is sent back',
     {RD: [card(3)], AR: [card(5, labels=['human-review']), card(6, labels=['human-review'])]}, [5, 6], [5], [], [],
     6, [5]),
    ('staging empty, a human-review PR in ready: an unlabeled PR with a link enters',
     {RD: [card(3, labels=['human-review'])], AR: [card(5)]}, [5], [], [], [], 5, []),
    ('staging empty, a mixed ready head: the unlabeled PR waits, no read, nothing sent back',
     {RD: [card(3, labels=['human-review']), card(4)], AR: [card(5)]}, [5], [5], [], [], None, []),
    ('staging full: no entry check, nothing sent back',
     {ST: [card(4)], AR: [card(5)]}, [5], [5], [], [], None, []),
    ('head moved after the board read: it waits no more, nothing sent back, the next enters',
     {AR: [card(5), card(6)]}, [5, 6], [], [5], [], 6, []),
    ('the fresh read fails: it enters; the gate step checks the link again',
     {AR: [card(5)]}, [5], [], [], [5], 5, []),
    ('auto review full: three with no link, the fourth enters',
     {AR: [card(5), card(6), card(7), card(8)]}, [5, 6, 7, 8], [5, 6, 7], [], [], 8, [5, 6, 7]),
]


@pytest.mark.parametrize('cell,cols,waiting,no_link,moved,fails,entered,back', PLACE, ids=[r[0] for r in PLACE])
def test_place_entry_matrix(cell, cols, waiting, no_link, moved, fails, entered, back):
    g, f, out = G(), F(), []
    g['fetch'], g['place_rest_pr'] = fetcher(no_link, moved, fails), by_a_person
    for n in waiting:
        S.note_waiting(n, H)
    if ST in cols:  # the PR in Staging holds at the tests step
        g['place_runs'] = lambda repo, head, wfs: {w: {'status': 'in_progress'} for w in wfs}
    pl = place(g, f, out)
    pl.run(dict(cols))
    assert [x[0] for x in f.failed] == back
    assert all('no closing link' in why for _, why in f.failed)
    assert all(S.waiting_on(n, H) is None for n in back + list(moved))  # they wait no more
    took = [item for item, col in g.moves if col == ST]
    assert took == ([f'I{entered}'] if entered else [])
    assert (S.occupant() or {}).get('pr') == entered if ST not in cols else True
    for n in back:  # the worker's relay says what to fix
        assert any(c[0] == n and 'no closing link' in c[1] for c in g.comments)


def test_a_pr_in_staging_whose_link_went_away_fails_the_gate_step():
    """The body changed while the PR was in Staging: the gate step reads it again."""
    g, f, out = G(runs={H: {w: ok() for w in S.TESTS}}), F(), []
    g['fetch'], g['place_rest_pr'] = fetcher(no_link=[5]), by_a_person
    S.save({'waiting': {}, 'current': {'pr': 5, 'head': H, 'step': 'gate', 'started': 1, 'gate_at': 1}})
    g['evaluate'] = lambda *a, **k: pytest.fail('no hr-gate rows for a PR with no closing link')
    moved = place(g, f, out).run({ST: [card(5)]})
    assert moved == [(5, IP)] and f.failed[0][0] == 5 and 'no closing link' in f.failed[0][1]
    assert (S.load().get('current') or None) is None  # the place is free


def test_a_dry_run_sends_nothing_back_at_entry():
    g, f, out = G(), F(), []
    g['fetch'], g['place_rest_pr'] = fetcher(no_link=[5]), by_a_person
    S.note_waiting(5, H)
    S.Place(dict(g, place_prestage=f.prestage), f, dry_run=True, out=out.append, now=lambda: 1000).run({AR: [card(5)]})
    assert f.failed == [] and g.comments == [] and any('would send #5 back' in x for x in out)


# -- the MinBot check: Project 4 ----------------------------------------------------------------

@pytest.fixture
def p4(monkeypatch):
    revived, during = [], []

    def revive(n, text, out=print, **k):
        revived.append((n, text))
        for act in during:  # a change while the relay goes in (Codex on PR #469)
            act(Gate.last)
        out('sent')
        return 0
    monkeypatch.setattr(slots, 'revive', revive)
    from tangentswarm import flow
    monkeypatch.setattr(flow, 'load_pull', lambda: None)

    def go(cols, details):
        monkeypatch.setattr(promoted, 'read_columns', lambda gql, ft_state=None: cols)
        g = Gate(cols, details=details)
        out, _ = p4_run(g)
        return g, out
    go.revived, go.during = revived, during
    return go


# (cell, cols, details, moves, waits, relays)
P4 = [
    ('p4 auto review one PR, no link: back to its worker, never waits',
     {ST: [], AR: [dict(number=7, head=H, item='I7')]}, {7: dict(p4_codex(), **NONE)},
     [('I7', IP)], [], [7]),
    ('p4 auto review one PR, a link: waits for the place',
     {ST: [], AR: [dict(number=7, head=H, item='I7')]}, {7: dict(p4_codex(), **LINK)}, [], [7], []),
    ('p4 staging full, ready unlabeled: still checked, sent back',
     {ST: [4], RD: [3], AR: [dict(number=7, head=H, item='I7')]}, {7: dict(p4_codex(), **NONE)},
     [('I7', IP)], [], [7]),
    ('p4 two PRs, the first with no link: it goes back, the second waits',
     {ST: [], AR: [dict(number=7, head=H, item='I7'), dict(number=8, head=H, item='I8')]},
     {7: dict(p4_codex(), **NONE), 8: dict(p4_codex(n=8), **LINK)}, [('I7', IP)], [8], [7]),
    ('p4 a conflict and no link: the conflict relay goes, one move',
     {ST: [], AR: [dict(number=7, head=H, item='I7')]}, {7: dict(p4_codex(), mergeable='CONFLICTING', **NONE)},
     [('I7', IP)], [], [7]),
]


@pytest.mark.parametrize('cell,cols,details,moves,waits,relays', P4, ids=[r[0] for r in P4])
def test_p4_minbot_matrix(p4, cell, cols, details, moves, waits, relays):
    g, out = p4(cols, details)
    assert g.moves == moves
    assert [n for n in (7, 8) if S.waiting_on(n, H)] == waits
    assert [n for n, _ in p4.revived] == relays
    if 'no link' in cell and 'conflict' not in cell:
        assert 'no closing link' in p4.revived[0][1] and 'Closes #N' in p4.revived[0][1]


def test_p4_the_relay_goes_once_per_body(p4):
    """Class 5: the same body twice is one relay; a new body with still no link is a new one."""
    cols = {ST: [], AR: [dict(number=7, head=H, item='I7')]}
    p4(cols, {7: dict(p4_codex(), body='a', **NONE)})
    p4(cols, {7: dict(p4_codex(), body='a', **NONE)})
    assert len(p4.revived) == 1
    p4(cols, {7: dict(p4_codex(), body='b', **NONE)})
    assert len(p4.revived) == 2


# -- the MinBot check: Project 6 ----------------------------------------------------------------

READY_HEAD = [node(30, RD), node(31, RD, ['human-review'])]

# (cell, nodes, reads, passed, moves (item, to), relays (repo, n))
P6 = [
    ('p6 unlabeled, no link: in progress, not ready', [node(40, AR)], {(TS, 40): det(40, **NONE)},
     [], [('I40', IP)], [(TS, 40)]),
    ('p6 human-review, no link: in progress, not human review', [node(40, AR, ['human-review'])],
     {(TS, 40): det(40, **NONE)}, [], [('I40', IP)], [(TS, 40)]),
    ('p6 a link, ready head unlabeled and human-review: goes to ready', [node(40, AR)] + READY_HEAD,
     {(TS, 40): det(40, **LINK)}, [40], [('I40', RD)], []),
    ('p6 methodology, no link: relayed in its own repo', [node(40, AR, repo=METH)], {(METH, 40): det(40, **NONE)},
     [], [('I40', IP)], [(METH, 40)]),
    ('p6 a conflict and no link: the conflict relay, one move', [node(40, AR)],
     {(TS, 40): det(40, **CONFLICT, **NONE)}, [], [('I40', IP)], [(TS, 40)]),
    ('p6 auto review full, mixed', [node(n, AR, ['human-review'] if n % 2 else []) for n in (40, 41, 42, 43)]
     + READY_HEAD, {(TS, 40): det(40, **NONE), (TS, 41): det(41, **NONE), (TS, 42): det(42, **LINK),
                    (TS, 43): det(43, **LINK)}, [42, 43], [('I40', IP), ('I41', IP), ('I42', RD), ('I43', HR)],
     [(TS, 40), (TS, 41)]),
]


@pytest.mark.parametrize('cell,nodes,reads,passed,moves,relays', P6, ids=[r[0] for r in P6])
def test_p6_minbot_matrix(monkeypatch, cell, nodes, reads, passed, moves, relays):
    w = P6World(monkeypatch, nodes, reads)
    assert boardflow.board_pass(w.adv, B6) == passed
    assert [(m[0], m[2]) for m in w.moved] == moves
    assert [(r[0], r[1]) for r in w.relays] == relays
    if 'no link' in cell and 'conflict' not in cell:
        assert all('no closing link' in r[3] and 'Closes #N' in r[3] for r in w.relays)
    assert not any(R.staged(m[3], int(m[0][1:])) for m in w.moved if m[2] == IP)  # never staged


def test_p6_the_same_number_in_two_repos_does_not_collide(monkeypatch):
    """Class 4: tangentswarm#40 and methodology#40 with no link each get their own relay."""
    nodes = [node(40, AR), dict(node(40, AR, repo=METH), id='J40')]
    w = P6World(monkeypatch, nodes, {(TS, 40): det(40, **NONE), (METH, 40): det(40, **NONE)})
    boardflow.board_pass(w.adv, B6)
    assert sorted((r[0], r[1]) for r in w.relays) == [(METH, 40), (TS, 40)]


def test_p6_a_failed_move_keeps_the_card_and_the_next_pass_moves_it_with_no_second_relay(monkeypatch):
    """Class 3: the relay key is set after the relay went in; the move is tried again."""
    w = P6World(monkeypatch, [node(40, AR)], {(TS, 40): det(40, **NONE)}, move_fails=1)
    with pytest.raises(RuntimeError):
        boardflow.board_pass(w.adv, B6)
    assert w.moved == [] and len(w.relays) == 1
    boardflow.board_pass(w.adv, B6)
    assert [(m[0], m[2]) for m in w.moved] == [('I40', IP)] and len(w.relays) == 1


# -- the Ready sweep ----------------------------------------------------------------------------

def sent_back(w):
    return [(n, col) for n, _, col in w.ex.moves]


def comments(w):
    return [c for c in w.calls if c[:3] == ['gh', 'pr', 'comment']]


# (cell, repo, prs, routes, merged, sent back)
SN = 's' * 40
READY = [
    ('p4 one unlabeled PR, no link: sent back', PTW, [ready_pr(7, closes=False)], {7: RD}, [], [7]),
    ('p6 one unlabeled PR, no link: sent back', TS, [ready_pr(7, repo=TS, closes=False)], {7: RD}, [], [7]),
    ('p4 no link at the head, a good PR behind it: back, then the next merges', PTW,
     [ready_pr(7, closes=False), ready_pr(8)], {7: RD, 8: RD}, [8], [7]),
    ('p4 an approved human-review PR, no link: sent back', PTW, [ready_pr(7, closes=False)], {7: HR}, [], [7]),
    ('p4 a human-review PR not approved, no link: waits for Michal, not sent back', PTW,
     [ready_pr(7, closes=False)], {7: 'unapproved'}, [], []),
    ('p6 no state-matrix test: sent back', TS,
     [ready_pr(7, repo=TS, files={'nodes': [{'path': 'tangentswarm/fill.py'}], 'totalCount': 1})], {7: RD}, [], [7]),
    # tangentswarm #586: a conflict on Project 6 is a send-back with a relay and no comment now
    # (test_ready_conflict_matrix), so the judgment cell is an open review thread
    ('p6 a judgment reason (an open review thread): stays in ready, not sent back', TS,
     [ready_pr(7, repo=TS, threads=['T1'])], {7: RD}, [], []),
    ('p4 ready empty: nothing', PTW, [], {}, [], []),
]


@pytest.mark.parametrize('cell,repo,prs,routes,merged,back', READY, ids=[r[0] for r in READY])
def test_ready_sweep_matrix(cell, repo, prs, routes, merged, back):
    for n, to in routes.items():
        R.note_staged(repo, n, SN, HR if to == 'unapproved' else to)
        if to == HR:
            R.note_approved(repo, n, SN)
    w = ReadyWorld(prs, repo=repo)
    res, told = sweep(w)
    assert [int(c[3]) for c in w.merges()] == merged
    assert sent_back(w) == [(n, IP) for n in back]
    assert [int(c[3]) for c in comments(w)] == back
    assert all('Sent back from Ready' in c[-1] for c in comments(w))
    for n in back:
        r = next(x for x in res if x['pr'] == n)
        assert r['state'] == 'sent-back'
        assert not any(t[2] == n for t in told)  # no judgment for the owner bot


def test_the_closing_link_send_back_says_how_to_fix_it():
    R.note_staged(PTW, 7, SN, RD)
    w = ReadyWorld([ready_pr(7, closes=False)])
    sweep(w)
    body = comments(w)[0][-1]
    assert 'no closing link' in body and 'Closes #N' in body


def test_a_card_that_left_ready_before_the_send_back_is_not_moved():
    """Class 1: the card is read again right before the send-back."""
    R.note_staged(PTW, 7, SN, RD)
    w = ReadyWorld([ready_pr(7, closes=False)])
    reads = []
    real = w.ex.card_direct

    def card_direct(n, repo=None):
        reads.append(n)
        return real(n) if len(reads) == 1 else (f'I{n}', HR)  # moved by hand after the first read
    w.ex.card_direct = card_direct
    res = w.m(7).run()
    assert res['state'] == 'refused' and w.ex.moves == [] and comments(w) == []


def test_a_head_pushed_before_the_send_back_is_not_sent_back():
    """Class 1: the PR is read again right before the send-back; a new head is judged again."""
    R.note_staged(PTW, 7, SN, RD)
    w = ReadyWorld([ready_pr(7, closes=False)])
    real = w.gql

    def gql(q, **v):
        out = real(q, **v)
        w.prs[7] = ready_pr(7, head='n' * 40, closes=False)  # pushed after the first read
        return out
    w.gql = gql
    res = w.m(7).run()
    assert res['state'] == 'refused' and 'changed before the send-back' in res['why'] and w.ex.moves == []


def test_a_link_added_before_the_send_back_keeps_it_in_ready():
    """Class 1: the reason went away on the fresh read: no send-back."""
    R.note_staged(PTW, 7, SN, RD)
    w = ReadyWorld([ready_pr(7, closes=False)])
    real = w.gql

    def gql(q, **v):
        out = real(q, **v)
        w.prs[7] = ready_pr(7, threads=('T1',))  # the link is there now; another reason holds
        return out
    w.gql = gql
    res = w.m(7).run()
    assert res['state'] == 'refused' and 'reason changed' in res['why'] and w.ex.moves == []


def test_a_failed_send_back_move_records_no_send_back_and_the_next_sweep_tries_again():
    """Class 3: the move failed: the result is a refusal, and the card is still in Ready."""
    R.note_staged(PTW, 7, SN, RD)
    w = ReadyWorld([ready_pr(7, closes=False)])

    def boom(n, item, col, repo=None):
        raise RuntimeError('rate limited')
    real, w.ex.move = w.ex.move, boom
    res, _ = sweep(w)
    assert res[0]['state'] == 'refused' and 'rate limited' in res[0]['why']
    w.ex.move = real
    res, _ = sweep(w)
    assert res[0]['state'] == 'sent-back' and sent_back(w) == [(7, IP)]


def test_the_same_number_in_two_repos_is_sent_back_in_its_own_repo():
    """Class 4."""
    R.note_staged(TS, 7, SN, RD)
    R.note_staged(METH, 7, SN, RD)
    a, b = ReadyWorld([ready_pr(7, repo=TS, closes=False)], repo=TS), ReadyWorld([ready_pr(7, repo=METH)], repo=METH)
    sweep(a)
    sweep(b)
    assert sent_back(a) == [(7, IP)] and b.ex.moves == [] and [int(c[3]) for c in b.merges()] == [7]
    assert all(c[5] == TS for c in comments(a))


def test_a_sent_back_pr_frees_the_place_for_the_next_ai_path_pr():
    """The issue's own case: once the Ready PR with no link is sent back, the Staging place
    admits the next unlabeled PR that waits in Auto Review."""
    R.note_staged(PTW, 7, SN, RD)
    w = ReadyWorld([ready_pr(7, closes=False)])
    a = card(9)
    cols = {RD: [dict(card(7), repo=PTW)], AR: [a]}
    assert S.admit(cols, wait(a))[0] is None  # held behind #7
    sweep(w)
    assert sent_back(w) == [(7, IP)]
    cols[RD] = []  # the board read after the send-back
    assert S.admit(cols, wait(a))[0]['number'] == 9


def test_closing_problem_reads_only_a_read_that_has_the_field():
    assert R.closing_problem({'number': 1}) is None  # this read cannot tell
    assert R.closing_problem(dict(LINK)) is None
    assert R.closing_problem(dict(NONE)) == R.NO_CLOSING
    assert R.closing_problem({'closingIssuesReferences': None}) == R.NO_CLOSING


# -- Codex on PR #469: the reason can go away while the relay goes in ----------------------------

def p4_thread():
    from test_advance import head_thread
    return [head_thread()]


# (cell, first read, the read after the relay, moved)
P4_DURING = [
    ('p4 a closing link added during the relay: not moved', dict(p4_codex(), **NONE), dict(p4_codex(), **LINK), False),
    ('p4 no link still: moved', dict(p4_codex(), **NONE), dict(p4_codex(), **NONE), True),
    ('p4 the conflict went away during the relay: not moved', dict(p4_codex(), mergeable='CONFLICTING'),
     dict(p4_codex(), mergeable='MERGEABLE'), False),
    ('p4 the codex thread was resolved during the relay: not moved', p4_codex(threads=p4_thread()), p4_codex(), False),
    ('p4 a new head during the relay: not moved', dict(p4_codex(), **NONE), dict(p4_codex(head='e' * 40), **NONE),
     False),
]


@pytest.mark.parametrize('cell,first,after,moved', P4_DURING, ids=[r[0] for r in P4_DURING])
def test_p4_the_reason_is_read_again_after_the_relay(p4, cell, first, after, moved):
    p4.during.append(lambda g: g.details.update({7: after}))
    g, out = p4({ST: [], AR: [dict(number=7, head=H, item='I7')]}, {7: first})
    assert len(p4.revived) == 1
    assert g.moves == ([('I7', IP)] if moved else [])
    if not moved:
        assert any('during the relay: not moved' in x for x in out)


# (cell, first read, the read after the relay, moved)
P6_DURING = [
    ('p6 a closing link added during the relay: not moved', det(40, **NONE), det(40, **LINK), False),
    ('p6 no link still: moved', det(40, **NONE), det(40, **NONE), True),
    ('p6 the conflict went away during the relay: not moved', det(40, **CONFLICT), det(40, **LINK), False),
    ('p6 a new head during the relay: not moved', det(40, **NONE), det(40, headRefOid='e' * 40, **NONE), False),
]


@pytest.mark.parametrize('cell,first,after,moved', P6_DURING, ids=[r[0] for r in P6_DURING])
def test_p6_the_reason_is_read_again_after_the_relay(monkeypatch, cell, first, after, moved):
    w = P6World(monkeypatch, [node(40, AR)], {(TS, 40): first})
    w.during = lambda w: w.reads.update({(TS, 40): after})
    boardflow.board_pass(w.adv, B6)
    assert len(w.relays) == 1
    assert [(m[0], m[2]) for m in w.moved] == ([('I40', IP)] if moved else [])
    if not moved:
        assert any('during the relay: not moved' in x for x in w.adv.lines)
    if not moved and 'head' not in cell:  # the fixed PR passes on the next pass, with no second relay
        assert boardflow.board_pass(w.adv, B6) == [40]
        assert len(w.relays) == 1 and [(m[0], m[2]) for m in w.moved] == [('I40', RD)]
