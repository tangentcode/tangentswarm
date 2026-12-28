"""tangentswarm #504 (platform #458 held the Merging place 10 hours over one outdated Codex
thread, and nobody was woken):

  1. a Ready PR that the Ready sweep refuses does not hold the Merging place (the refusal
     store of readysweep, read by stagingplace.admit through Place.released);
  2. an outdated Codex thread passes when the head's clean Codex result is carried from a head
     with the same patch (readymerge.passed_outdated), and the sweep resolves it;
  3. Project 4 has minbot as its exception bot with no config (alerts.exception_bot).

State matrix (AGENTS.md, #243):
  - Staging: empty, full (one card);
  - Auto Review: empty, one waiting PR, two waiting PRs;
  - the PRs at the head of Ready: none, unlabeled, human-review, both mixed orders; the
    unlabeled one not refused, refused by judgment, refused by a short wait, refused by a long
    wait, refused at an older head, refused by a record that no sweep refreshed;
  - Project 4 (the place) and Project 6 (no place: the sweep writes the store, nothing reads it);
  - feature flags: none (the changed code reads no flag).
"""
import threading

import pytest

from tangentswarm import alerts, board, codexcarry, readymerge as R, readysweep, stagingplace as S
from test_outdated_codex_matrix import CLEAN, CODEX, FINDINGS, GWorld, opr, receipt, thread
from test_readysweep_matrix import GREEN, NEW, PTW, TS, World, pr, sweep
from test_stagingplace import F, G, place

H5, H6, H7, H8, OLD = '5' * 40, '6' * 40, '7' * 40, '8' * 40, 'e' * 40
HS = 's' * 40  # the head of test_readysweep_matrix.pr
T0 = 1_000_000.0


@pytest.fixture(autouse=True)
def sweep_period(monkeypatch):
    """conftest sets no finite sweep period (the periodic sweep never fires in a test). These
    tests set one, and read fresh_for() and HOLD_WAIT for every time they use."""
    monkeypatch.setattr(readysweep, 'SWEEP_EVERY', 120)


def card(n, head, labels=(), repo=PTW):
    return dict(number=n, repo=repo, head=head, item=f'I{n}', branch=f'b{n}', labels=list(labels), closes=[])


# -- the refusal store ------------------------------------------------------------------------

def test_a_judgment_releases_at_once_and_a_wait_only_after_hold_wait():
    readysweep.note_refused(PTW, 7, H7, '1 unresolved review thread(s)', wait=False, now=T0)
    readysweep.note_refused(PTW, 8, H8, 'Linux tests still run', wait=True, now=T0)
    assert 'judgment' in readysweep.released(PTW, 7, H7, now=T0)
    assert readysweep.released(PTW, 8, H8, now=T0) == ''
    # each sweep writes the wait again; 'since' stays, so the wait is over after HOLD_WAIT
    later = T0 + readysweep.HOLD_WAIT
    readysweep.note_refused(PTW, 8, H8, 'Linux tests still run', wait=True, now=later - 1)
    assert readysweep.released(PTW, 8, H8, now=later - 1) == ''
    readysweep.note_refused(PTW, 8, H8, 'Linux tests still run', wait=True, now=later)
    assert 'waits' in readysweep.released(PTW, 8, H8, now=later)


def test_a_record_of_another_head_releases_nothing():
    """Class 1: the head moved after the sweep read it. The new head is judged first."""
    readysweep.note_refused(PTW, 7, OLD, 'conflict', wait=False, now=T0)
    assert readysweep.released(PTW, 7, H7, now=T0) == ''
    assert readysweep.released(PTW, 7, '', now=T0) == ''


def test_a_record_that_no_sweep_refreshed_releases_nothing():
    readysweep.note_refused(PTW, 7, H7, 'conflict', wait=False, now=T0)
    assert readysweep.released(PTW, 7, H7, now=T0 + readysweep.fresh_for())
    assert readysweep.released(PTW, 7, H7, now=T0 + readysweep.fresh_for() + 1) == ''
    assert readysweep.released(PTW, 7, H7, now=T0 - 1) == ''  # a record from the future: not trusted


def test_a_new_head_starts_a_new_wait():
    readysweep.note_refused(PTW, 8, OLD, 'CI', wait=True, now=T0)
    readysweep.note_refused(PTW, 8, H8, 'CI', wait=True, now=T0 + readysweep.HOLD_WAIT)
    assert readysweep.released(PTW, 8, H8, now=T0 + readysweep.HOLD_WAIT) == ''


def test_the_same_pr_number_in_two_repos_does_not_collide():
    """Class 4: the store key is repo#PR."""
    readysweep.note_refused(TS, 7, H7, 'conflict', wait=False, now=T0)
    assert readysweep.released(PTW, 7, H7, now=T0) == ''
    assert readysweep.released(TS, 7, H7, now=T0)
    readysweep.clear_refused(PTW, 7)
    assert readysweep.released(TS, 7, H7, now=T0)
    readysweep.prune_refused({PTW}, set())  # platform's Ready is empty: the tangentswarm record stays
    assert readysweep.released(TS, 7, H7, now=T0)
    readysweep.prune_refused({TS}, set())
    assert readysweep.released(TS, 7, H7, now=T0) == ''


def test_an_older_write_never_replaces_a_newer_record():
    """Class 5: a late write of an older sweep is dropped."""
    readysweep.note_refused(PTW, 7, H7, 'new', wait=False, now=T0 + 50)
    readysweep.note_refused(PTW, 7, OLD, 'old', wait=True, now=T0)
    assert readysweep._read_refused()[f'{PTW}#7']['head'] == H7


def test_two_writers_lose_no_record():
    """Class 2: the read, the change and the write run under one lock."""
    def writer(k):
        for i in range(20):
            readysweep.note_refused(PTW, k * 100 + i, H7, 'x', wait=False, now=T0)
    ts = [threading.Thread(target=writer, args=(k,)) for k in range(1, 7)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert len(readysweep._read_refused()) == 6 * 20


def test_a_broken_store_releases_nothing():
    readysweep.refused_path().parent.mkdir(parents=True, exist_ok=True)
    readysweep.refused_path().write_text('{"tangentcode/platform#7": {"head": 5, "at": "x"}}')
    assert readysweep.released(PTW, 7, H7, now=T0) == ''
    readysweep.refused_path().write_text('not json')
    assert readysweep.released(PTW, 7, H7, now=T0) == ''


# -- the sweep writes the store: Project 4 and Project 6 --------------------------------------

def _queued():
    return [dict(r, status='queued', conclusion=None) for r in GREEN]


SWEEP_MATRIX = [
    # (cell, repo, pr kwargs, world kwargs, staged, the record: None or its wait flag)
    ('P4 unresolved thread: a judgment', PTW, dict(threads=('T1',)), {}, True, False),
    ('P4 conflict: a judgment', PTW, dict(mergeable='CONFLICTING'), {}, True, False),
    ('P4 CI still runs: a wait', PTW, {}, dict(runs=_queued()), True, True),
    ('P4 blocked label: a wait', PTW, dict(labels=('blocked',)), {}, True, True),
    ('P4 no staged head: a judgment', PTW, {}, {}, False, False),
    ('P4 merged: no record', PTW, {}, {}, True, None),
    ('P4 no closing link: sent back, no record', PTW, dict(closes=False), {}, True, None),
    ('P4 the card left Ready: no record', PTW, dict(threads=('T1',)), dict(cols={7: board.IN_PROGRESS}), True, None),
    ('P6 unresolved thread: a judgment', TS, dict(threads=('T1',)), {}, True, False),
    ('P6 merged: no record', TS, {}, {}, True, None),
]


@pytest.mark.parametrize('cell, repo, kw, wkw, staged, want', SWEEP_MATRIX, ids=[c[0] for c in SWEEP_MATRIX])
def test_the_sweep_writes_each_refusal_and_drops_the_rest(cell, repo, kw, wkw, staged, want):
    if staged:
        R.note_staged(repo, 7, HS, board.READY)
    readysweep.note_refused(repo, 7, OLD, 'an older refusal', wait=True, now=1.0)
    w = World([pr(repo=repo, **kw)], repo=repo, **wkw)
    if wkw.get('cols'):  # the board read still lists it; the fresh card read shows the other column
        w.ready = lambda: [{'number': 7, 'repo': repo, 'head': HS}]
    sweep(w)
    rec = readysweep._read_refused().get(f'{repo}#7')
    if want is None:
        assert rec is None
    else:
        assert rec['head'] == HS and rec['wait'] is want and rec['why']
        assert bool(readysweep.released(repo, 7, HS, now=rec['at'])) is (not want)


def test_a_check_that_raised_is_recorded_as_a_wait():
    """One failed read must not release the place at once; HOLD_WAIT of failures does."""
    def boom(p):
        raise RuntimeError('GitHub is down')
    s = readysweep.Sweep(board.DEFAULT, sh=lambda argv: '', merge=boom, out=lambda x: None,
                         ready=lambda: [{'number': 7, 'repo': PTW, 'head': H7}],
                         tell=lambda *a, **k: True, fallback=lambda *a: None)
    s.run()
    rec = readysweep._read_refused()[f'{PTW}#7']
    assert rec['wait'] is True and readysweep.released(PTW, 7, H7, now=rec['at']) == ''


def test_a_dry_sweep_writes_nothing():
    R.note_staged(PTW, 7, HS, board.READY)
    w = World([pr(threads=('T1',))])
    readysweep.Sweep(board.DEFAULT, sh=w.sh, merge=w.merge, ready=w.ready, out=lambda x: None, dry=True).run()
    assert readysweep._read_refused() == {}


def test_a_pr_that_left_ready_loses_its_record_and_another_repo_keeps_its_own():
    readysweep.note_refused(PTW, 9, H7, 'conflict', wait=False, now=T0)  # #9 is not in Ready any more
    readysweep.note_refused(TS, 9, H7, 'conflict', wait=False, now=T0)
    R.note_staged(PTW, 7, HS, board.READY)
    sweep(World([pr(threads=('T1',))]))
    assert sorted(readysweep._read_refused()) == [f'{PTW}#7', f'{TS}#9']


def test_a_failed_store_write_never_stops_the_sweep(monkeypatch):
    """Class 3: the note and the judgment still go out; no refusal is recorded."""
    R.note_staged(PTW, 7, HS, board.READY)
    monkeypatch.setattr(readysweep, 'note_refused', lambda *a, **k: (_ for _ in ()).throw(OSError('disk')))
    w = World([pr(threads=('T1',))])
    res, told = sweep(w)
    assert res[0]['state'] == 'refused' and len(w.notes()) == 1 and len(told) == 1
    assert readysweep.released(PTW, 7, HS) == ''


# -- the Merging place: the state matrix ------------------------------------------------------

def _refuse(kind):
    """Write the refusal of Ready #7 (head H7) for one cell. The admission runs at T0."""
    if kind == 'judgment':
        readysweep.note_refused(PTW, 7, H7, 'thread', wait=False, now=T0)
    elif kind == 'short wait':
        readysweep.note_refused(PTW, 7, H7, 'CI', wait=True, now=T0)
    elif kind == 'long wait':
        readysweep.note_refused(PTW, 7, H7, 'CI', wait=True, now=T0 - readysweep.HOLD_WAIT)
        readysweep.note_refused(PTW, 7, H7, 'CI', wait=True, now=T0)
    elif kind == 'older head':
        readysweep.note_refused(PTW, 7, OLD, 'thread', wait=False, now=T0)
    elif kind == 'stale':
        readysweep.note_refused(PTW, 7, H7, 'thread', wait=False, now=T0 - readysweep.fresh_for() - 1)
    else:
        assert kind == 'none'


U, HRV = card(7, H7), card(8, H8, ['human-review'])
A5, A6 = card(5, H5), card(6, H6)
STATE_MATRIX = [
    # (cell, Staging, Ready, Auto Review (all wait), refusal of #7, the PR that enters or None)
    ('Ready unlabeled not refused', [], [U], [A5], 'none', None),
    ('Ready unlabeled refused by judgment', [], [U], [A5], 'judgment', 5),
    ('Ready unlabeled refused by a short wait', [], [U], [A5], 'short wait', None),
    ('Ready unlabeled refused by a long wait', [], [U], [A5], 'long wait', 5),
    ('Ready unlabeled refused at an older head', [], [U], [A5], 'older head', None),
    ('Ready unlabeled, a record no sweep refreshed', [], [U], [A5], 'stale', None),
    ('Ready unlabeled refused, two PRs wait: one enters', [], [U], [A5, A6], 'judgment', 5),
    ('Ready unlabeled refused, Staging full', [card(4, 'd' * 40)], [U], [A5], 'judgment', None),
    ('Ready unlabeled refused, Auto Review empty', [], [U], [], 'judgment', None),
    ('Ready empty', [], [], [A5], 'none', 5),
    ('Ready human-review only', [], [HRV], [A5], 'none', 5),
    ('Ready unlabeled then human-review, not refused', [], [U, HRV], [A5], 'none', None),
    ('Ready unlabeled then human-review, refused', [], [U, HRV], [A5], 'judgment', 5),
    ('Ready human-review then unlabeled, not refused', [], [HRV, U], [A5], 'none', None),
    ('Ready human-review then unlabeled, refused', [], [HRV, U], [A5], 'judgment', 5),
    ('Ready two unlabeled, one refused: the other holds', [], [U, card(9, 'f' * 40)], [A5], 'judgment', None),
]


@pytest.mark.parametrize('cell, staging, ready, auto, refusal, want', STATE_MATRIX, ids=[c[0] for c in STATE_MATRIX])
def test_the_place_state_matrix(cell, staging, ready, auto, refusal, want):
    _refuse(refusal)
    g, f, out = G(), F(), []
    for p in auto:
        S.note_waiting(p['number'], p['head'])
    cols = {board.STAGING: list(staging), board.READY: list(ready), board.AUTO_REVIEW: list(auto)}
    pl = S.Place(g, f, out=out.append, now=lambda: T0)
    p, why = S.admit(cols, pl.d['waiting'], gql=None, released=pl.released)
    assert (p['number'] if p else None) == want, why
    if want and refusal != 'none':
        assert '#7 in Ready do(es) not hold the place' in why
    if want is None and auto and not staging:
        assert 'wait(s) for' in why and ('#7' in why or '#9' in why)


def test_the_place_takes_the_next_pr_while_the_refused_one_stays_in_ready():
    """The whole pass (Place.run): #7 is refused in Ready, so #5 enters Staging; #7 does not move."""
    _refuse('judgment')
    S.note_waiting(5, H5)
    g, f, out = G(), F(), []
    g.setdefault('place_prestage', f.prestage)
    moved = S.Place(g, f, out=out.append, now=lambda: T0).run({board.READY: [U], board.AUTO_REVIEW: [A5]})
    assert moved == [(5, board.STAGING)] and g.moves == [('I5', board.STAGING)]
    assert any('#7 in Ready do(es) not hold the place' in line for line in out)


def test_without_a_refusal_the_place_holds_as_before():
    S.note_waiting(5, H5)
    g, f, out = G(), F(), []
    assert place(g, f, out).run({board.READY: [U], board.AUTO_REVIEW: [A5]}) == []
    assert any('#5 wait(s) for #7 in Ready' in line for line in out)


def test_a_head_that_moved_after_the_sweep_holds_the_place():
    """Class 1, interleaved: the sweep refused #7 at H7; a push follows; the admission reads the
    card with the new head, so the refusal of the old head releases nothing."""
    _refuse('judgment')
    S.note_waiting(5, H5)
    g, f, out = G(), F(), []
    pushed = card(7, NEW)
    assert S.Place(g, f, out=out.append, now=lambda: T0).run({board.READY: [pushed], board.AUTO_REVIEW: [A5]}) == []
    # the next sweep clears it (the PR passes now): still held, until it merges
    readysweep.clear_refused(PTW, 7)
    assert S.Place(g, f, out=out.append, now=lambda: T0).run({board.READY: [U], board.AUTO_REVIEW: [A5]}) == []


def test_admit_holds_when_the_released_read_raises_or_is_not_given():
    cols = {board.READY: [U], board.AUTO_REVIEW: [A5]}
    waiting = {'5': {'head': H5}}

    def boom(p):
        raise OSError('disk')
    assert S.admit(cols, waiting, released=boom)[0] is None
    assert S.admit(cols, waiting)[0] is None
    assert S.admit(cols, waiting, released=lambda p: 'refused')[0]['number'] == 5


def test_the_sweep_then_the_place_end_to_end():
    """The platform #458 case: the sweep refuses #7 over a live review thread; the place then
    takes #5. When #7 passes and merges, its record is gone."""
    R.note_staged(PTW, 7, HS, board.READY)
    w = World([pr(threads=('T1',))])
    sweep(w)
    at = readysweep._read_refused()[f'{PTW}#7']['at']
    S.note_waiting(5, H5)
    g, f, out = G(), F(), []
    g.setdefault('place_prestage', f.prestage)
    cols = {board.READY: [card(7, HS)], board.AUTO_REVIEW: [A5]}
    assert S.Place(g, f, out=out.append, now=lambda: at).run(cols) == [(5, board.STAGING)]
    w.prs[7] = pr()
    res, _ = sweep(w)
    assert res[0]['state'] == 'merged' and readysweep._read_refused() == {}


# -- the outdated Codex thread with a carried clean result ------------------------------------

def carry(head=HS, frm=OLD, by='tangentstorm'):
    return {'author': {'login': by}, 'body': codexcarry.body(head, frm, 'p1'), 'url': 'https://gh/c/9'}


CARRY_MATRIX = [
    # (cell, threads, comments, merged, resolved)
    ('carried from a head with a clean receipt', [thread('T1')], [receipt(CLEAN, head=OLD), carry()], True, ['T1']),
    ('carried, two outdated threads', [thread('T1'), thread('T2')], [receipt(CLEAN, head=OLD), carry()], True,
     ['T1', 'T2']),
    ('the carry comment is not the swarm\'s', [thread('T1')], [receipt(CLEAN, head=OLD), carry(by='someone')],
     False, []),
    ('carried from a head whose receipt has findings', [thread('T1')], [receipt(FINDINGS, head=OLD), carry()],
     False, []),
    ('carried from a head with no receipt', [thread('T1')], [carry()], False, []),
    ('the carry names another head', [thread('T1')], [receipt(CLEAN, head=OLD), carry(head=NEW)], False, []),
    ('carried, but a findings receipt on the head itself', [thread('T1')],
     [receipt(CLEAN, head=OLD), carry(), receipt(FINDINGS, n=2)], False, []),
    ('carried, but a live Codex thread too', [thread('T1'), thread('T2', outdated=False)],
     [receipt(CLEAN, head=OLD), carry()], False, []),
    ('carried, but the outdated thread is not Codex\'s', [thread('T1', by='someone')],
     [receipt(CLEAN, head=OLD), carry()], False, []),
]


@pytest.mark.parametrize('repo', [PTW, TS])
@pytest.mark.parametrize('cell, threads, comments, merged, resolved', CARRY_MATRIX, ids=[c[0] for c in CARRY_MATRIX])
def test_the_outdated_thread_rule_with_a_carried_result(repo, cell, threads, comments, merged, resolved):
    R.note_staged(repo, 7, HS, board.READY)
    w = GWorld([opr(repo=repo, threads=threads, comments=comments)], repo=repo)
    res = w.m(7).run()
    assert (res['state'] == 'merged') is merged, res
    if not merged:
        assert 'unresolved review thread' in res['why'] and w.merges() == []
    assert [t for k, t in w.kinds() if k == 'resolve'] == resolved
    assert [t for k, t in w.kinds() if k == 'reply'] == resolved
    for k, v in w.muts:
        if k == 'reply':  # the note names the reviewed head, the head and the receipt
            assert OLD[:8] in v['body'] and HS[:8] in v['body'] and 'https://gh/c/1' in v['body']
            assert 'same patch' in v['body']


def test_a_findings_receipt_that_lands_before_the_resolve_stops_the_carried_merge():
    """Class 1, interleaved: Codex posts findings on the head between the check and the resolve."""
    R.note_staged(PTW, 7, HS, board.READY)
    w = GWorld([opr(threads=[thread('T1')], comments=[receipt(CLEAN, head=OLD), carry()])])
    m = w.m(7)
    first = m.merge_problem

    def then_findings(p):
        why = first(p)
        w.prs[7]['comments']['nodes'].append(receipt(FINDINGS, n=2))
        return why
    m.merge_problem = then_findings
    res = m.run()
    assert res['state'] == 'refused' and w.merges() == [] and w.muts == []


# -- the exception bot of Project 4 -----------------------------------------------------------

def test_project_4_has_minbot_as_its_exception_bot_with_no_config(tmp_path, monkeypatch):
    assert board.DEFAULT.exception_bot is None and board.DEFAULT.owner_bot is None
    bot = alerts.exception_bot(PTW)
    assert bot['name'] == 'minbot' and bot['builtin'] and not bot['default'] and bot['board'] == board.DEFAULT.number
    assert bot['url_file'] == alerts.minbot_wake_files()[0] and bot['key_file'] == alerts.minbot_wake_files()[1]
    assert str(bot['url_file']).startswith(str(tmp_path / 'home'))  # read at call time: never the real home
    monkeypatch.setenv('SWARM_MINBOT_WAKE_URL_FILE', str(tmp_path / 'u'))
    monkeypatch.setenv('SWARM_MINBOT_WAKE_KEY_FILE', str(tmp_path / 'k'))
    bot = alerts.exception_bot(PTW)
    assert (bot['url_file'], bot['key_file']) == (tmp_path / 'u', tmp_path / 'k')
    assert alerts.owner_bot(PTW) is None  # only the Ready sweep's exceptions; the owner bot is unchanged


def test_a_configured_bot_wins_and_other_boards_are_unchanged(monkeypatch):
    assert alerts.exception_bot(TS)['name'] == 'MethBot'
    assert alerts.exception_bot('nobody/nothing') is None and alerts.exception_bot(None) is None
    monkeypatch.setattr(board.DEFAULT, 'exception_bot', {'name': 'x', 'url_file': '/x/u'})
    assert alerts.exception_bot(PTW)['name'] == 'x'
    monkeypatch.setattr(board.DEFAULT, 'exception_bot', None)
    monkeypatch.setattr(board.DEFAULT, 'owner_bot', {'name': 'boss', 'url_file': '/x/o'})
    assert alerts.exception_bot(PTW)['name'] == 'boss'
    monkeypatch.setattr(board.DEFAULT, 'owner_bot', None)
    monkeypatch.setattr(board.DEFAULT, 'flow', board.FLOW_MANAGER)  # a manager board: its own bot or nobody
    assert alerts.exception_bot(PTW) is None


def test_the_sweep_judgment_of_a_platform_pr_goes_to_minbot(monkeypatch):
    posts = []
    monkeypatch.setattr(alerts, 'bot_post', lambda payload, bot: posts.append((payload, bot)) or True)
    R.note_staged(PTW, 7, HS, board.READY)
    w = World([pr(threads=('T1',))])
    woke = []
    for _ in range(2):
        readysweep.Sweep(board.DEFAULT, sh=w.sh, merge=w.merge, ready=w.ready, out=lambda x: None,
                         fallback=lambda n, why, key: woke.append(n)).run()
    assert len(posts) == 1 and woke == []
    payload, bot = posts[0]
    assert bot['name'] == 'minbot' and payload['kind'] == 'exception' and payload['repo'] == PTW
    assert payload['pr'] == 7 and payload['head'] == HS and 'unresolved review thread' in payload['reason']


def test_with_no_minbot_url_the_judgment_goes_to_swarmbot_and_is_tried_again(tmp_path, monkeypatch):
    """Class 3: no URL file, so the real POST fails: nothing is marked as sent to minbot, swarmbot
    gets it once, and when the URL is there the next sweep sends it to minbot."""
    assert not alerts.minbot_wake_files()[0].exists()
    R.note_staged(PTW, 7, HS, board.READY)
    w = World([pr(threads=('T1',))])
    woke, lines = [], []
    run = lambda: readysweep.Sweep(board.DEFAULT, sh=w.sh, merge=w.merge, ready=w.ready, out=lines.append,
                                   fallback=lambda n, why, key: woke.append(n)).run()
    run()
    run()
    assert woke == [7]
    assert any('judgment sent to swarmbot' in x and 'the POST to minbot failed' in x for x in lines)
    posts = []
    monkeypatch.setattr(alerts, 'bot_post', lambda payload, bot: posts.append(bot['name']) or True)
    run()
    assert posts == ['minbot'] and woke == [7]



def test_a_bot_post_with_no_url_file_answers_false_and_never_raises():
    """The exception payload has a 'reason' key: the log row of a missing URL must take it."""
    payload = {'source': 'swarm', 'kind': 'exception', 'repo': PTW, 'pr': 7, 'head': HS, 'reason': 'why'}
    assert alerts.bot_post(payload, alerts.exception_bot(PTW)) is False
    sent = alerts.tell_owner_bot('exception', PTW, 7, head=HS, reason='why', bot=alerts.exception_bot(PTW))
    assert 'the POST to minbot failed' in sent
    assert alerts.tell_owner_bot('exception', PTW, 7, head=HS, reason='why', bot=alerts.exception_bot(PTW),
                                 post=lambda p: True) is True  # nothing was marked by the failed POST


@pytest.mark.parametrize('repo', [PTW, TS])
def test_the_note_of_an_affected_tests_carry_does_not_say_same_patch(repo):
    """tangentswarm #888: the head differs in the test selection, so the note must say that."""
    from tangentswarm import advance
    R.note_staged(repo, 7, HS, board.READY)
    c = dict(carry(), body=codexcarry.body(HS, OLD, 'p2', selection=True))
    full = opr(repo=repo, threads=[thread('T1')], comments=[receipt(CLEAN, head=OLD), c])
    assert 'only affected-tests changed' in advance.codex_decision(full)[1]
    w = GWorld([full], repo=repo)
    assert w.m(7).run()['state'] == 'merged'
    (note,) = [v['body'] for k, v in w.muts if k == 'reply']
    assert OLD[:8] in note and HS[:8] in note and 'affected-tests' in note and 'same patch' not in note
