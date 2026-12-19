"""tangentswarm #707: stuck rework workers held all 3 rework slots for 19 to 37 hours, so the
revive queue never drained; and the stuck alerts went only to swarmbot, once.

State matrix of the rework slots (slots.rework_holders, slots._revive): the rework column is
empty, partly full and full (at REWORK_SLOTS); each holder is live, stuck (its pane is in the
stuck records, or the Claude is marked stuck) or the Claude of a Blocked card; the PR being
revived holds a slot itself or not. The board is Project 4: the rework slots are the platform
board's (slots.STATE); Project 6 workers are revived by revive_p6, with no rework slot. No
feature flag is read.

State matrix of the stall alert route (alerts.stall_bot, stall.send with a repo): Project 4
with and without a stall_bot or owner_bot key; a Project 6 ("swarm" flow) board with and
without them.
"""
import subprocess

import pytest

from tangentswarm import alerts, board, slots, stall

from test_slots import FakeHost, FakeSP, claude


@pytest.fixture
def wt(tmp_path):
    """PR 7's worktree: a git repo on branch b7 (FakeSP resolves #7 to it)."""
    w = tmp_path / 'platform.b7'
    subprocess.run(['git', 'init', '-q', '-b', 'b7', str(w)], check=True)
    subprocess.run(['git', '-C', str(w), '-c', 'user.name=t', '-c', 'user.email=t@e', 'commit', '-q',
                    '--allow-empty', '-m', 'x'], check=True)
    return str(w)

LIVE, STUCK, FLAGGED, BLOCKED = 'live', 'stuck', 'flagged', 'blocked'


def holders(kinds):
    """The state and Claudes for rework holders of these kinds: PR 1, 2, ... in /w/1, /w/2, ..."""
    st = {'parked': {}, 'rework': {}, 'stuck': {}}
    cl = []
    for i, kind in enumerate(kinds, 1):
        st['rework'][str(i)] = dict(worktree=f'/w/{i}', **({'blocked': True} if kind == BLOCKED else {}))
        c = claude(i, f'/w/{i}', f'b{i}', f's{i}', pane=f'%{i}')
        if kind == STUCK:
            st['stuck'][str(i)] = dict(pane=f'%{i}', window=f'mn-{i}', why='input not empty', at='x')
        if kind == FLAGGED:
            c['stuck'] = True  # running() marks it from the stuck records
        cl.append(c)
    return st, cl


def full(n=None):
    return slots.REWORK_SLOTS if n is None else n


# (holder kinds as a function of the slot count, held?)
STATE_MATRIX = [
    ('empty', lambda k: [], False),
    ('partly full, all live', lambda k: [LIVE] * (k - 1), False),
    ('full, all live', lambda k: [LIVE] * k, True),
    ('full, all stuck (#707)', lambda k: [STUCK] * k, False),
    ('full, all marked stuck by running()', lambda k: [FLAGGED] * k, False),
    ('full, one stuck', lambda k: [LIVE] * (k - 1) + [STUCK], False),
    ('full, one Blocked (#1081)', lambda k: [LIVE] * (k - 1) + [BLOCKED], False),
    ('full, all Blocked', lambda k: [BLOCKED] * k, False),
    ('over full, one stuck', lambda k: [LIVE] * k + [STUCK], True),
    ('over full, one Blocked', lambda k: [LIVE] * k + [BLOCKED], True),
]


@pytest.mark.parametrize('cell,kinds,held', STATE_MATRIX, ids=[r[0] for r in STATE_MATRIX])
def test_the_rework_slots_count_only_live_unblocked_holders(wt, monkeypatch, cell, kinds, held):
    monkeypatch.setattr(slots, 'REWORK_SLOTS', 3)
    k = slots.REWORK_SLOTS
    st, cl = holders(kinds(k))
    slots.save(st)
    out, host = [], FakeHost()
    rc = slots.revive(7, 'go', out=out.append, sp=FakeSP(wt), host=host, claudes=cl)
    if held:
        assert rc == 3 and out[0].startswith(f'held: the {k} rework slots are in use (') and not host.typed
        assert out[0].count('#') == k  # only the holders are named
    else:
        assert rc == 0 and host.typed, out


def test_the_revived_prs_own_record_is_not_a_rival(wt, monkeypatch):
    monkeypatch.setattr(slots, 'REWORK_SLOTS', 3)
    st, cl = holders([LIVE] * (slots.REWORK_SLOTS - 1))
    st['rework']['7'] = dict(worktree='/w/7')  # PR 7's old rework record, another worktree
    cl.append(claude(70, '/w/7', 'b7', 's70', pane='%70'))
    slots.save(st)
    assert slots.revive(7, 'go', out=lambda s: None, sp=FakeSP(wt), host=FakeHost(), claudes=cl) == 0


# -- the alert route ---------------------------------------------------------------------------

REPO = 'o/r'
BOT = {'name': 'tangentbot', 'url_file': '/nonexistent/bot.url'}
STALLBOT = {'name': 'stallbot', 'url_file': '/nonexistent/stall.url'}
P4, P6 = 'p4', 'p6'


def make(kind, owner_bot=None, stall_bot=None):
    if kind == P4:
        return board.Board(board.DEFAULT.number, 'PVT', 'F', board.DEFAULT.option, [REPO], True,
                           owner_bot=owner_bot, stall_bot=stall_bot, merge='script')
    return board.Board(8, 'PVT', 'F', board.DEFAULT.option, [REPO], False, owner_bot=owner_bot,
                       stall_bot=stall_bot, merge='script')


ROUTE_MATRIX = [  # board, owner_bot, stall_bot -> the bot (None: SwarmBot)
    (P4, None, None, None),
    (P4, None, STALLBOT, 'stallbot'),
    (P4, BOT, None, 'tangentbot'),
    (P4, BOT, STALLBOT, 'stallbot'),
    (P6, None, None, 'MethBot'),
    (P6, None, STALLBOT, 'stallbot'),
    (P6, BOT, None, 'tangentbot'),
    (P6, BOT, STALLBOT, 'stallbot'),
]


@pytest.mark.parametrize('kind,owner_bot,stall_bot,want', ROUTE_MATRIX)
def test_a_stuck_alert_goes_to_the_boards_bot(monkeypatch, kind, owner_bot, stall_bot, want):
    b = make(kind, owner_bot, stall_bot)
    monkeypatch.setattr(board, 'BOARDS', [b])
    monkeypatch.setattr(board, 'DEFAULT', b if kind == P4 else board.DEFAULT)
    posts, wakes = [], []
    got = alerts.stall_bot(REPO)
    assert (got or {}).get('name') == want
    ok, note = stall.send('the worker of #5 is stuck', 'stuck:#5@1', pr=5, now=1000, kind='stuck', repo=REPO,
                          bot_post=lambda payload, bot: posts.append((payload, bot['name'])) or True,
                          wake=lambda *a, **k: wakes.append(a) or True)
    assert ok is True
    if want is None:  # SwarmBot: the swarmbot wake (no stall webhook in the tests)
        assert wakes and not posts and 'swarmbot woken' in note
    else:
        assert not wakes and [n for _, n in posts] == [want] and note == f'sent to {want}'
        payload = posts[0][0]
        assert payload['repo'] == REPO and payload['pr'] == 5 and payload['event'] == 'stuck'
        assert payload['kind'] == 'exception' and 'stuck' in payload['reason']
