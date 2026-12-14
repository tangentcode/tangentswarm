"""State matrix of the batched and cached reads of the board flow (tangentswarm #568, matrix rule #243).

tangentswarm #568: a board pass reads its cards with ONE query and the PRs of each repo with ONE
query, less what the shared short-lived cache (prcache) still holds; the --minbot N event run
uses the same cache; the Ready sweep takes its list from the shared board snapshot; and the
watchdog's slow passes keep their last run across a start of the daemon.

Each row is one reachable cell: the board (Project 4 with staging, Project 6 without), the
Auto Review column (empty, partly full, full), the PRs at the head of Ready (unlabeled,
human-review, both orders), the state of the cache (cold, warm, old, marked by a delivery,
off) and the board snapshot switch (on, off), and what the PR is now (it waits, it passes, it
changed after the kept read). The fake GitHub counts GraphQL points with the costs that
gql.log showed on 2026-12-13, so the last tests measure the points of one hour.
"""
import re
from datetime import datetime, timezone

import pytest

from boardfake import item_batch_answer, pr_item_answer
from tangentswarm import advance as A, board, boardflow, boards, gqlmeter, prcache, readysweep, watchdog
from test_boardflow_matrix import node
from test_boardflow_rework_matrix import H, det
from test_boards import B6, TS, gate_cols
from test_webhook import codex_pr

AR, HR, RD, IP = board.AUTO_REVIEW, board.HUMAN_REVIEW, board.READY, board.IN_PROGRESS
METH = 'tangentcode/methodology'
REAL = dict(open_prs=boards.open_prs, item_card=boards.item_card, pr_item=boards.pr_item, snapshot=boards.snapshot,
            codex_details=A.codex_details)
TTL = 50.0       # the cache TTL these tests set (never the default, never a deploy knob)
SNAP_TTL = 240.0  # the board snapshot TTL these tests set
# the points of each read in gql.log (2026-12-13): a board page, one card, one PR's Codex read
COST = {'board': 4, 'card': 1, 'cards': 1, 'pr-card': 1, 'pr': 2}


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class Hub:
    """A fake GitHub of one board: its item nodes and its PR reads {(repo, n): CODEX_FIELDS}.
    It records each read as (kind, what) and counts the points. after_cards: called once after
    the pass's one card read (a change between that read and a move)."""

    def __init__(self, nodes, reads=None, clock=None):
        self.nodes, self.reads, self.clock = nodes, reads or {}, clock
        self.calls, self.points, self.log, self.after_cards = [], 0, [], None

    def spend(self, kind, what, n=1):
        self.calls.append((kind, what))
        self.points += COST[kind] * n
        if self.clock:  # one gql.log line, at the fake time
            t = datetime.fromtimestamp(self.clock(), timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
            self.log.append('\t'.join([t, 'swarm-advance', kind, str(COST[kind] * n), '', '', '1', '']))

    def item(self, i):
        return next((x for x in self.nodes if x['id'] == i), None)

    def pr(self, repo, n):
        return self.reads.get((repo, n)) or det(n)

    def kinds(self):
        return [k for k, _ in self.calls]

    def __call__(self, q, **v):
        got = item_batch_answer(q, v, self.item)
        if got is not None:
            self.spend('cards', [v[f'i{k}'] for k in range(len(v))])
            if self.after_cards:
                hook, self.after_cards = self.after_cards, None
                hook()
            return got
        if q == boards.ITEM_Q:
            self.spend('card', v['id'])
            return {'node': self.item(v['id'])}
        if q == boards.PR_ITEM_Q:
            self.spend('pr-card', v['n'])
            return pr_item_answer(self.nodes, v, B6)
        if q == boards.ITEMS_Q:
            self.spend('board', v['n'])
            return {'organization': {'projectV2': {'items': {
                'nodes': self.nodes, 'pageInfo': {'hasNextPage': False, 'endCursor': None}}}}}
        m = re.search(r'owner:"([^"]+)",name:"([^"]+)"', q)
        pairs = re.findall(r'(p\d*): pullRequest\(number:(\d+)\)', q)
        assert m and pairs and A.CODEX_FIELDS in q, q[:120]
        repo = '/'.join(m.groups())
        self.spend('pr', [int(n) for _, n in pairs], len(pairs))
        return {'repository': {alias: self.pr(repo, int(n)) for alias, n in pairs}}


RUNNING = {'author': {'login': 'chatgpt-codex-connector[bot]'}, 'createdAt': '2026-12-13T20:00:00Z',
           'body': '<!-- codex-review-state:v1 {"code_review":{"commit_sha":"%s","has_any_findings":false,'
                   '"has_unresolved_findings":false,"status":"running"}} -->' % H}


def waits(n):
    """The Codex read of a PR whose Codex review runs: it stays in Auto Review, no action."""
    return det(n, comments={'nodes': [RUNNING]})


def test_the_waiting_read_is_quiet_and_the_other_reads_are_not():
    """What a kept answer may decide: only "it waits, nothing to do". A pass, a rework reason,
    a failed review and a head with no Codex round (the first ask, #534) may act: not quiet."""
    card = {'head': H, 'number': 40, 'repo': TS}
    assert 'Codex' in boardflow.quiet(40, TS, B6, card, waits(40))
    assert boardflow.quiet(40, TS, B6, card, det(40)) is None  # it passes
    assert boardflow.quiet(40, TS, B6, card, det(40, mergeable='CONFLICTING')) is None  # a rework reason
    assert boardflow.quiet(40, TS, B6, card, det(40, comments={'nodes': []})) is None  # no Codex round: an ask
    assert boardflow.quiet(40, TS, B6, card, det(40, mergeable='UNKNOWN')) is not None  # GitHub still computes
    assert boardflow.quiet(40, TS, B6, dict(card, head='g' * 40), det(40)) is not None  # the head moved


@pytest.fixture
def world(monkeypatch):
    """(make, clock): make(nodes, reads) gives (adv, moved, hub) over the real readers."""
    clock = Clock()
    monkeypatch.setattr(prcache, 'TTL', TTL)
    monkeypatch.setattr(prcache, '_time', clock)
    monkeypatch.setattr(boards, 'SNAP_TTL', SNAP_TTL)

    def make(nodes, reads=None):
        adv, moved = gate_cols(monkeypatch, {})
        for name in ('open_prs', 'item_card', 'pr_item'):
            monkeypatch.setattr(boards, name, REAL[name])
        monkeypatch.setattr(boards, 'snapshot', lambda g, b, **kw: REAL['snapshot'](g, b, **dict(kw, now=clock)))
        monkeypatch.setattr(A, 'codex_details', REAL['codex_details'])
        hub = Hub(nodes, reads, clock)
        adv.g = {'gql': hub}
        return adv, moved, hub
    return make, clock


def prime(hub, clock, cache, snap=True):
    """Bring the cache to its state before the pass: another program read the PRs before."""
    if snap and boards.SNAP_TTL > 0:
        boards.snapshot(hub, B6)
    prs = {}
    for (repo, n) in hub.reads:
        prs.setdefault(repo, []).append(n)
    if cache in ('warm', 'old', 'marked'):
        for repo, ns in prs.items():
            A.codex_cached(hub, repo, ns)
    if cache == 'old':
        clock.t += TTL
    if cache == 'marked':
        for repo, ns in prs.items():
            prcache.note_event('pull_request_review', {'repository': {'full_name': repo}, 'pull_request': {'number': ns[0]}})
    hub.calls, hub.points = [], 0


FULL = [40, 41, 42, 43]
HEADS = {'unlabeled': [node(30, RD)], 'human-review': [node(31, RD, ['human-review'])],
         'unlabeled, human-review': [node(30, RD), node(31, RD, ['human-review'])],
         'human-review, unlabeled': [node(31, RD, ['human-review']), node(30, RD)], 'empty': []}


def ar(ns, labels=None, repo=TS):
    return [node(n, AR, (labels or {}).get(n, ()), repo=repo) for n in ns]


def W(ns, repo=TS):
    return {(repo, n): waits(n) for n in ns}


def C(ns, repo=TS):
    return {(repo, n): det(n) for n in ns}


# (cell, board, Auto Review nodes, Ready head, PR reads now, cache, passed, moves, the reads of the pass)
PASS_ROWS = [
    ('p4 staging board: its flow is the cascade, no read', board.DEFAULT, ar([40]), 'unlabeled', W([40]), 'cold',
     [], [], []),
    ('p6 auto review empty, ready unlabeled then human-review: no card or PR read', B6, [], 'unlabeled, human-review',
     {}, 'cold', [], [], []),
    ('p6 auto review empty, ready human-review then unlabeled: no card or PR read', B6, [], 'human-review, unlabeled',
     {}, 'cold', [], [], []),
    ('p6 partly full, it waits, cache cold: one card, one PR read', B6, ar([40]), 'unlabeled', W([40]), 'cold',
     [], [], [('card', 'I40'), ('pr', [40])]),
    ('p6 partly full, it waits, cache warm: one card, no PR read', B6, ar([40]), 'human-review', W([40]), 'warm',
     [], [], [('card', 'I40')]),
    ('p6 partly full, it waits, cache old: the PR is read again', B6, ar([40]), 'empty', W([40]), 'old',
     [], [], [('card', 'I40'), ('pr', [40])]),
    ('p6 partly full, it waits, marked by a delivery: the PR is read again', B6, ar([40]), 'empty', W([40]), 'marked',
     [], [], [('card', 'I40'), ('pr', [40])]),
    ('p6 partly full, it passes, cache warm: the PR is read again before the move', B6, ar([40]), 'unlabeled', C([40]),
     'warm', [40], [('I40', RD)], [('card', 'I40'), ('pr', [40])]),
    ('p6 full, all wait, cache cold: ONE card query, ONE PR query', B6, ar(FULL), 'unlabeled, human-review', W(FULL),
     'cold', [], [], [('cards', ['I40', 'I41', 'I42', 'I43']), ('pr', FULL)]),
    ('p6 full, all wait, cache warm: ONE card query, no PR read', B6, ar(FULL), 'human-review, unlabeled', W(FULL),
     'warm', [], [], [('cards', ['I40', 'I41', 'I42', 'I43'])]),
    ('p6 full, all wait, cache old: ONE PR query again', B6, ar(FULL), 'empty', W(FULL), 'old',
     [], [], [('cards', ['I40', 'I41', 'I42', 'I43']), ('pr', FULL)]),
    ('p6 full, all wait, one marked by a delivery: only that PR is read', B6, ar(FULL), 'empty', W(FULL), 'marked',
     [], [], [('cards', ['I40', 'I41', 'I42', 'I43']), ('pr', [40])]),
    ('p6 full, all wait, cache off: ONE card query, ONE PR query each pass', B6, ar(FULL), 'empty', W(FULL), 'off',
     [], [], [('cards', ['I40', 'I41', 'I42', 'I43']), ('pr', FULL)]),
    ('p6 full, mixed: the waiting PRs cost nothing more, each passing PR reads its card and itself again', B6,
     ar(FULL, {41: ['human-review']}), 'unlabeled', {**W([40, 42]), **C([41, 43])}, 'warm',
     [41, 43], [('I41', HR), ('I43', RD)],
     [('cards', ['I40', 'I41', 'I42', 'I43']), ('card', 'I41'), ('pr', [41]), ('card', 'I43'), ('pr', [43])]),
    ('p6 full over two repos: ONE PR query for each repo', B6, ar([40, 41]) + ar([50, 51], repo=METH), 'empty',
     {**W([40, 41]), **W([50, 51], METH)}, 'cold',
     [], [], [('cards', ['I40', 'I41', 'I50', 'I51']), ('pr', [40, 41]), ('pr', [50, 51])]),
]


@pytest.mark.parametrize('cell,b,cards,head,reads,cache,passed,moves,calls', PASS_ROWS, ids=[r[0] for r in PASS_ROWS])
@pytest.mark.parametrize('snap', ['snapshot on', 'snapshot off'])
def test_board_pass_reads_matrix(world, monkeypatch, snap, cell, b, cards, head, reads, cache, passed, moves, calls):
    make, clock = world
    if cache == 'off':
        monkeypatch.setattr(prcache, 'TTL', 0)
    if snap == 'snapshot off':
        monkeypatch.setattr(boards, 'SNAP_TTL', 0)
    adv, moved, hub = make(cards + HEADS[head], reads)
    prime(hub, clock, cache)
    assert boardflow.board_pass(adv, b) == passed
    assert [(m[0], m[2]) for m in moved] == moves and all(m[1] == AR for m in moved)
    board_reads = [] if b.staging or snap == 'snapshot on' else [('board', b.number)]
    assert hub.calls == board_reads + calls
    for item, _ in moves:  # class 1: each moved card and its PR were read alone, after the batched reads
        n = int(item[1:])
        last_batch = max([i for i, (k, w) in enumerate(hub.calls) if k == 'cards'] or [-1])
        assert hub.calls.index(('card', item)) > last_batch and ('pr', [n]) in hub.calls[last_batch + 1:]


def test_a_kept_answer_never_moves_a_card_the_pr_is_read_again(world):
    """Class 1 (interleaving): the kept read says the PR passes. Codex posted a finding after
    it, and the delivery was lost. The check reads the PR again before the move: no move."""
    make, clock = world
    adv, moved, hub = make(ar([40, 41]), C([40, 41]))
    prime(hub, clock, 'warm')
    hub.reads[(TS, 40)] = waits(40)  # changed after the kept read; no delivery marked it
    assert boardflow.board_pass(adv, B6) == [41]
    assert [(m[0], m[2]) for m in moved] == [('I41', RD)]
    assert ('pr', [40]) in hub.calls and any('#40 stays in Auto Review' in x for x in adv.lines)


def test_a_card_that_left_after_the_one_card_read_is_not_moved(world):
    """Class 1 (interleaving): the card left Auto Review between the pass's one card read and
    its check. The check reads the card again, alone, before the move."""
    make, clock = world
    adv, moved, hub = make(ar([40, 41]), C([40, 41]))
    prime(hub, clock, 'cold')
    hub.after_cards = lambda: hub.nodes.__setitem__(0, node(40, IP))
    assert boardflow.board_pass(adv, B6) == [41]
    assert [(m[0], m[2]) for m in moved] == [('I41', RD)]
    assert ('card', 'I40') in hub.calls and any('#40 is not in Auto Review' in x for x in adv.lines)


def test_a_kept_read_of_another_head_is_not_used(world):
    """The card has a new head, and the push delivery was lost: the kept read is of the old
    head, so the PR is read again at once (not after the TTL)."""
    make, clock = world
    adv, moved, hub = make(ar([40]), W([40]))
    prime(hub, clock, 'warm')
    g = 'g' * 40
    hub.nodes[0]['content']['headRefOid'] = g
    hub.reads[(TS, 40)] = dict(det(40), **codex_pr(g, clean=True))  # the new head is clean
    assert boardflow.board_pass(adv, B6) == [40] and [(m[0], m[2]) for m in moved] == [('I40', RD)]


def test_a_waiting_pr_moves_at_the_latest_when_the_ttl_ends(world):
    """A lost delivery costs at most the TTL: the kept read says "waits"; Codex is clean now."""
    make, clock = world
    adv, moved, hub = make(ar([40]), W([40]))
    prime(hub, clock, 'warm')
    hub.reads[(TS, 40)] = det(40)
    assert boardflow.board_pass(adv, B6) == [] and moved == []
    clock.t += TTL
    assert boardflow.board_pass(adv, B6) == [40] and [(m[0], m[2]) for m in moved] == [('I40', RD)]


def test_a_delivery_makes_the_waiting_pr_move_at_once(world):
    """Class 5: the Codex review delivery marks the PR; the next pass reads it. The same
    delivery again (a duplicate) changes nothing."""
    make, clock = world
    adv, moved, hub = make(ar([40]), W([40]))
    prime(hub, clock, 'warm')
    hub.reads[(TS, 40)] = det(40)
    review = {'repository': {'full_name': TS}, 'pull_request': {'number': 40}}
    assert prcache.note_event('pull_request_review', review) and prcache.note_event('pull_request_review', review)
    assert boardflow.board_pass(adv, B6) == [40] and [(m[0], m[2]) for m in moved] == [('I40', RD)]


def test_a_rework_reason_in_a_kept_read_is_checked_on_a_fresh_read(world, monkeypatch):
    """A kept read with a conflict would start a relay and a move: the PR is read again, and
    the conflict is gone (the worker rebased; GitHub computed mergeable again with no delivery)."""
    from tangentswarm import slots
    relays = []
    monkeypatch.setattr(slots, 'tell_p6', lambda *a, **k: relays.append(a) or (True, 'sent'))
    make, clock = world
    adv, moved, hub = make(ar([40, 41]), {**W([41]), (TS, 40): det(40, mergeable='CONFLICTING')})
    prime(hub, clock, 'warm')
    hub.reads[(TS, 40)] = det(40)
    assert boardflow.board_pass(adv, B6) == [40] and relays == [] and [(m[0], m[2]) for m in moved] == [('I40', RD)]


def test_a_first_codex_ask_is_made_from_a_fresh_read(world, monkeypatch):
    """tangentswarm #534 with the cache: the kept read shows a head with no Codex round, so the
    check may post "@codex review". It reads the PR again first; Codex started meanwhile (the
    delivery was lost), so no ask goes out."""
    from tangentswarm import codexrounds
    asks = []
    monkeypatch.setattr(codexrounds, 'ask', lambda n, head, *a, **k: asks.append(n) or {'posted': True, 'why': 'x'})
    make, clock = world
    adv, moved, hub = make(ar([40, 41]), {(TS, 40): det(40, comments={'nodes': []}), (TS, 41): det(41, comments={'nodes': []})})
    prime(hub, clock, 'warm')
    hub.reads[(TS, 40)] = waits(40)  # Codex runs now
    assert boardflow.board_pass(adv, B6) == [] and moved == []
    assert asks == [41] and ('pr', [40]) in hub.calls and ('pr', [41]) in hub.calls


# (cell, nodes, PR reads now, cache, passed, moves, the reads of the run)
EVENT_ROWS = [
    ('event, it waits, cache cold: its card from the PR, one PR read', ar([40, 41]), W([40, 41]), 'cold',
     False, [], [('pr-card', 40), ('pr', [40])]),
    ('event, it waits, cache warm: only its card', ar([40, 41]), W([40, 41]), 'warm', False, [], [('pr-card', 40)]),
    ('event, it waits, marked by the delivery: read again', ar([40, 41]), W([40, 41]), 'marked',
     False, [], [('pr-card', 40), ('pr', [40])]),
    ('event, it passes, cache warm: read again, then the move', ar([40, 41], {40: ['human-review']}), C([40, 41]),
     'warm', True, [('I40', HR)], [('pr-card', 40), ('pr', [40])]),
    ('event, it passes, cache cold: one PR read is enough (it is fresh)', ar([40]), C([40]), 'cold',
     True, [('I40', RD)], [('pr-card', 40), ('pr', [40])]),
    ('event, not in auto review: no PR read', [node(40, RD)], C([40]), 'cold', False, [], [('pr-card', 40)]),
]


@pytest.mark.parametrize('cell,nodes,reads,cache,passed,moves,calls', EVENT_ROWS, ids=[r[0] for r in EVENT_ROWS])
def test_minbot_event_reads_matrix(world, cell, nodes, reads, cache, passed, moves, calls):
    make, clock = world
    adv, moved, hub = make(nodes, reads)
    prime(hub, clock, cache, snap=False)
    assert boardflow.minbot_repo(adv, 40, TS) is passed
    assert [(m[0], m[2]) for m in moved] == moves and hub.calls == calls


# -- the Ready sweep's list (readysweep.Sweep.ready) --------------------------------------------

# (cell, Ready nodes, snapshot state, board reads of the first list)
SWEEP_ROWS = [
    ('ready empty, snapshot kept: no board read', [], 'kept', 0),
    ('ready unlabeled and human-review, snapshot kept: no board read', HEADS['unlabeled, human-review'], 'kept', 0),
    ('ready human-review then unlabeled, no snapshot: one board read', HEADS['human-review, unlabeled'], 'none', 1),
    ('ready unlabeled, snapshot marked by a card move: one board read', HEADS['unlabeled'], 'marked', 1),
    ('ready unlabeled, snapshot old: one board read', HEADS['unlabeled'], 'old', 1),
    ('ready unlabeled, snapshot off: one board read', HEADS['unlabeled'], 'off', 1),
]


@pytest.mark.parametrize('cell,nodes,snap,reads', SWEEP_ROWS, ids=[r[0] for r in SWEEP_ROWS])
def test_ready_sweep_list_matrix(world, monkeypatch, cell, nodes, snap, reads):
    make, clock = world
    _, _, hub = make(nodes + ar([40]))
    if snap == 'off':
        monkeypatch.setattr(boards, 'SNAP_TTL', 0)
    if snap in ('kept', 'marked', 'old'):
        boards.snapshot(hub, B6)
    if snap == 'marked':
        boards.invalidate(B6)
    if snap == 'old':
        clock.t += SNAP_TTL
    hub.calls = []
    sweep = readysweep.Sweep(B6, gql=hub, sh=lambda argv: '')
    want = [x['content']['number'] for x in nodes]
    assert [p['number'] for p in sweep.ready()] == want and hub.kinds() == ['board'] * reads
    hub.calls = []
    assert [p['number'] for p in sweep.ready(fresh=True)] == want and hub.kinds() == ['board']  # after a merge: read now


def test_the_sweep_reads_the_column_again_after_a_merge(world):
    """Class 1: after a merge the list is read from the board, never from the snapshot."""
    make, clock = world
    _, _, hub = make([node(30, RD), node(31, RD)])
    boards.snapshot(hub, B6)
    hub.calls = []
    merged = []

    def merge(p):
        merged.append(p['number'])
        hub.nodes[:] = [x for x in hub.nodes if x['content']['number'] != p['number']]
        return {'state': 'merged', 'repo': p['repo'], 'pr': p['number'], 'wait': False, 'notes': []}
    sweep = readysweep.Sweep(B6, gql=hub, sh=lambda argv: '', merge=merge, dry=True)
    sweep.run()
    assert merged == [30, 31] and hub.kinds() == ['board', 'board']  # one fresh read after each merge


# -- the watchdog's slow passes across a start of the daemon ---------------------------------------

def dog(tmp_path, calls, now, schedule='file', dry=False, fail=None, unread=None):
    """A Watchdog whose slow passes only record their name. fail: the pass that raises;
    unread: the pass that could not read a board."""
    def step(name):
        def f(t):
            calls.append(name)
            if fail == name:
                raise RuntimeError('boom')
            return ['Project 6 not read: RuntimeError: 502'] if unread == name else []
        return f
    w = watchdog.Watchdog(g={'gql': None}, dry=dry, out=lambda line: None, st=object(), panes=object(),
                          alert=lambda *a, **k: None, wake=lambda *a, **k: None, incident=lambda *a, **k: None,
                          sitting=step('sitting'), autosit=step('autosit'), colsweep=step('colsweep'),
                          schedule=(tmp_path / 'watch-schedule.json') if schedule == 'file' else None, now=now)
    w.sweep_pass = lambda snap, t: calls.append('sweep') or []
    return w


def slow(w, now):
    """The slow part of Watchdog.once at time now (the same order and the same guards)."""
    if now - w.last_sweep >= watchdog.SWEEP_EVERY:
        w.last_sweep = now
        seen = []

        def colsweep(t):
            seen.extend(w.colsweep_pass(t) or [])
            return seen
        ok = w.step('sweep', w.sweep_pass, None, now)
        if w.step('colsweep', colsweep, now) and ok:
            w.ran('sweep', now, seen)
    w.step('sitting', w.sitting_tick, now)
    w.step('auto-review-sitting', w.autosit_tick, now)


ALL = ['sweep', 'colsweep', 'sitting', 'autosit']
# (cell, the first daemon (schedule, dry, fail, unread), the time to the next start, what the next start runs)
# The time is a word, never a number of seconds: the test takes it from the configured periods
# (Codex on PR #571: a fixed 480 s failed with SWARM_AUTOSIT_EVERY=300). 'soon': half of the
# shortest period; 'autosit': autosit is made the shortest, and the start comes when it is due;
# 'all': the longest period.
START_ROWS = [
    ('no schedule file (the first start): every pass runs', None, 'soon', ALL),
    ('a start soon after a full pass: no slow pass', ('file', False, None, None), 'soon', []),
    ('a start after the shortest period: only the passes that are due', ('file', False, None, None), 'autosit',
     ['autosit']),
    ('a start after the longest period: every pass', ('file', False, None, None), 'all', ALL),
    ('a pass that failed runs again at the next start', ('file', False, 'sitting', None), 'soon', ['sitting']),
    ('a pass that could not read a board runs again', ('file', False, None, 'autosit'), 'soon', ['autosit']),
    ('a column sweep that could not read a board: the sweep runs again', ('file', False, None, 'colsweep'), 'soon',
     ['sweep', 'colsweep']),
    ('a dry run keeps nothing: every pass runs', ('file', True, None, None), 'soon', ALL),
    ('swarm-watch --once (no schedule) keeps nothing', (None, False, None, None), 'soon', ALL),
]


@pytest.mark.parametrize('cell,first,later,want', START_ROWS, ids=[r[0] for r in START_ROWS])
def test_watchdog_start_matrix(tmp_path, monkeypatch, cell, first, later, want):
    from tangentswarm import autosit, sitting
    periods = {'sweep': watchdog.SWEEP_EVERY, 'sitting': sitting.EVERY, 'autosit': autosit.EVERY}
    if later == 'autosit':  # make autosit the shortest period, whatever the knobs are
        monkeypatch.setattr(autosit, 'EVERY', min(periods.values()) // 2)
        later = autosit.EVERY
    elif later == 'all':
        later = max(periods.values())
    else:
        assert later == 'soon'
        later = min(periods.values()) / 2  # before any pass is due, whatever the knobs are
    t0 = 2_000_000.0
    if first:
        schedule, dry, fail, unread = first
        calls = []
        w = dog(tmp_path, calls, t0, schedule, dry, fail, unread)
        slow(w, t0)
        assert calls == ALL  # the first start runs every pass
    calls = []
    w = dog(tmp_path, calls, t0 + later)  # the daemon starts again (a deploy)
    slow(w, t0 + later)
    assert calls == want


def test_the_real_once_keeps_the_sweep_time(tmp_path, monkeypatch):
    """Watchdog.once itself (not the copy above): the sweep and the two sitting passes write
    the schedule, and a new Watchdog on the same file runs none of them."""
    from tangentswarm import boardcache
    monkeypatch.setattr(boardcache, 'snapshot', lambda gql, max_age=None, **kw: {'prs': [], 'issues': []})
    calls = []
    t0 = 2_000_000.0

    def mute(w):
        for name in ('pane_pass', 'needs_input_pass', 'promote_pass', 'hung_pass', 'slot_pass', 'reap_pass',
                     'codex_pass', 'runs_pass', 'sanity_tick'):
            monkeypatch.setattr(w, name, lambda *a, **k: [])
        return w
    mute(dog(tmp_path, calls, t0)).once(t0)
    assert calls == ALL
    assert watchdog.last_runs(tmp_path / 'watch-schedule.json', t0) == {'sweep': t0, 'sitting': t0, 'autosit': t0}
    calls.clear()
    from tangentswarm import autosit, sitting
    soon = t0 + min(watchdog.SWEEP_EVERY, sitting.EVERY, autosit.EVERY) / 2  # before any pass is due
    mute(dog(tmp_path, calls, soon)).once(soon)
    assert calls == []


def test_the_schedule_file_rules(tmp_path):
    """Class 2 and 5: an older time never replaces a newer one; a time in the future (the clock
    went back) or a broken file means "run now"."""
    path = tmp_path / 'watch-schedule.json'
    assert watchdog.note_run(path, 'sweep', 500.0) and watchdog.note_run(path, 'sitting', 400.0)
    assert watchdog.note_run(path, 'sweep', 300.0)  # a late writer
    assert watchdog.last_runs(path, 1000.0) == {'sweep': 500.0, 'sitting': 400.0}
    assert watchdog.last_runs(path, 450.0) == {'sitting': 400.0}  # sweep is in the future: left out
    assert not list(tmp_path.glob('*.tmp'))
    path.write_text('{broken')
    assert watchdog.last_runs(path, 1000.0) == {}
    assert watchdog.note_run(path, 'autosit', 900.0) and watchdog.last_runs(path, 1000.0) == {'autosit': 900.0}
    path.write_text('{"sweep": "x", "sitting": true, "other": 5}')
    assert watchdog.last_runs(path, 1000.0) == {}


def test_two_writers_of_the_schedule_lose_no_pass(tmp_path):
    """Class 2: the daemon and swarm-watch write at the same time; both times are in the file."""
    import threading
    path = tmp_path / 'watch-schedule.json'
    names = list(watchdog.SLOW_PASSES)

    def work(name):
        for k in range(50):
            watchdog.note_run(path, name, 100.0 + k)
    threads = [threading.Thread(target=work, args=(n,)) for n in names]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert watchdog.last_runs(path, 1000.0) == {n: 149.0 for n in names}


# -- the parking gate: one small read for each kept relay --------------------------------------------

@pytest.mark.parametrize('state,col,want', [
    ('OPEN', IP, None), ('OPEN', AR, None), ('MERGED', board.DONE, 'drop:'), ('CLOSED', IP, 'drop:'),
    ('OPEN', board.BLOCKED, 'drop:'), (None, None, 'wait:')])
def test_the_parking_gate_reads_state_and_column_with_one_query(monkeypatch, state, col, want):
    from tangentswarm import parking, webhook
    REAL_EXECUTOR = webhook.Executor
    calls = []

    def gql(q, **v):
        calls.append((q, v))
        assert q == webhook.CARD_QUERY and 'PullRequest{state ' in q
        items = [{'id': 'I73', 'project': {'id': B6.id}, 'fieldValueByName': {'optionId': B6.option[col]}}] if col else []
        pr = {'state': state, 'projectItems': {'nodes': items}} if state else None
        return {'repository': {'issueOrPullRequest': pr}}
    monkeypatch.setattr(webhook, 'Executor', lambda dry=False: REAL_EXECUTOR(g={'gql': gql}, dry=dry))
    got = parking.pr_gate(TS, 73)
    assert (got is None) if want is None else got.startswith(want)
    assert len(calls) == 1 and calls[0][1] == {'owner': 'tangentcode', 'name': 'tangentswarm', 'n': 73}


# -- the points of one hour ------------------------------------------------------------------------

def hour(world, monkeypatch, ttl):
    """One steady hour of Project 6 with four PRs that wait in Auto Review for Codex: a board
    pass every 30 s, a --minbot N run every 20 s (a burst of check deliveries), and a review
    delivery about one PR every 5 minutes. Returns the gql.log lines of the hour."""
    make, clock = world
    monkeypatch.setattr(prcache, 'TTL', ttl)
    adv, moved, hub = make(ar(FULL) + HEADS['unlabeled, human-review'], W(FULL))
    start = clock.t
    for s in range(0, 3600, 10):
        clock.t = start + s
        if s % 300 == 0:
            n = FULL[(s // 300) % len(FULL)]
            payload = {'repository': {'full_name': TS}, 'pull_request': {'number': n}}
            prcache.note_event('pull_request_review', payload)
            boards.note_event('pull_request', payload)
        if s % 30 == 0:
            boardflow.board_pass(adv, B6)
        if s % 20 == 0:
            n = FULL[(s // 20) % len(FULL)]
            prcache.note_event('check_run', {'repository': {'full_name': TS},
                                             'check_run': {'head_sha': H, 'pull_requests': [{'number': n}]}})
            boardflow.minbot_repo(adv, n, TS)
    assert moved == []
    return hub.log, start


def test_the_points_of_a_steady_hour_stay_in_the_budget(world, monkeypatch):
    """The gql.log check (gqlmeter.rate, over_budget) on one simulated hour: with the shared
    cache the hour is in the budget; with the cache off (every PR read again by each run) the
    same hour is over it, and its PR reads cost more than twice as much."""
    lines, start = hour(world, monkeypatch, TTL)
    off, start_off = hour(world, monkeypatch, 0)
    points, per_hour = gqlmeter.rate(lines, start, start + 3600)
    points_off, per_hour_off = gqlmeter.rate(off, start_off, start_off + 3600)
    assert points == per_hour and points_off == per_hour_off  # the window is one hour
    assert per_hour < per_hour_off
    budget = (per_hour + per_hour_off) / 2  # a budget between the two rates
    assert gqlmeter.over_budget(lines, start, start + 3600, budget) == (False, per_hour, budget)
    assert gqlmeter.over_budget(off, start_off, start_off + 3600, budget) == (True, per_hour_off, budget)
    # the PR reads of the hour: at most one of each PR for each TTL, plus one for each review delivery
    def pr_points_of(log):
        return sum(int(x.split('\t')[3]) for x in log if x.split('\t')[2] == 'pr')
    pr_points = pr_points_of(lines)
    assert pr_points * 2 < pr_points_of(off)
    assert pr_points <= COST['pr'] * len(FULL) * (3600 / TTL + 1) + COST['pr'] * 12


def test_the_meter_measures_points_an_hour_and_checks_the_budget(monkeypatch, tmp_path, capsys):
    """python -m tangentswarm.gqlmeter --budget: the rate of the window, exit 1 when over."""
    import time
    now = time.time()

    def line(age, cost):
        t = datetime.fromtimestamp(now - age, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        return '\t'.join([t, 'swarm-advance', 'q#1', str(cost), '4000', '', '1', ''])
    lines = [line(3000, 500), line(600, 100), line(60, 50), line(5000, 9999), 'bad line', line(30, 'x')]
    assert gqlmeter.rate(lines, now - 3600, now) == (650, 650.0)
    assert gqlmeter.rate(lines, now - 900, now) == (150, 600.0)  # 15 minutes: four times the points
    assert gqlmeter.rate(lines, now, now) == (0, 0.0)
    monkeypatch.setattr(gqlmeter, 'BUDGET', 640)
    assert gqlmeter.over_budget(lines, now - 3600, now)[0] and not gqlmeter.over_budget(lines, now - 900, now)[0]
    (tmp_path / 'gql.log').write_text('\n'.join(lines) + '\n')
    monkeypatch.setattr(gqlmeter, 'LOG', tmp_path / 'gql.log')
    assert gqlmeter.main(['--since', '60', '--budget']) == 1 and 'OVER' in capsys.readouterr().out
    assert gqlmeter.main(['--since', '60', '--budget', '700']) == 0 and 'ok' in capsys.readouterr().out
    assert gqlmeter.main(['--since', '15', '--budget']) == 0


def test_the_parking_gate_reads_a_cross_owner_card_from_the_project(monkeypatch):
    """tangentswarm #544 with the one-query gate: GitHub leaves the card of a repo of another
    owner out of the PR's projectItems. The gate then reads the project's own items (as
    card_direct does), so a card in Done still drops the kept relay."""
    from tangentswarm import parking, webhook
    REAL_EXECUTOR = webhook.Executor
    other = 'otherowner/' + TS.split('/')[1]
    asked = []

    def gql(q, **v):
        return {'repository': {'issueOrPullRequest': {'state': 'OPEN', 'projectItems': {'nodes': []}}}}
    monkeypatch.setattr(webhook, 'Executor', lambda dry=False: REAL_EXECUTOR(g={'gql': gql}, dry=dry))
    monkeypatch.setattr(board, 'for_repo', lambda repo: B6)
    monkeypatch.setattr(boards, 'content_item', lambda g, b, repo, n: asked.append((repo, n)) or ('I73', board.DONE))
    assert parking.pr_gate(other, 73).startswith('drop:') and asked == [(other, 73)]
    asked.clear()
    assert parking.pr_gate(TS, 73) is None and asked == []  # the board's own owner: no second read
