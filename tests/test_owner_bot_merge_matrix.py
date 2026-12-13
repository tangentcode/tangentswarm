"""tangentswarm #539: who gets a board's alerts (owner_bot) and who merges its Ready column
(merge) are two keys.

State matrix: Project 4 (staging) and a "swarm" flow board (Project 6 kind) and a "manager"
board; owner_bot set or not; merge not set, "script" or "bot"; exception_bot set or not. Each
row says who merges (the sweep or the bot's 'ready' POST) and which bot gets the alerts.
"""
import json

import pytest

from tangentswarm import alerts, board, needsinput, readysweep, readywake

REPO, HEAD = 'o/r', 'c' * 40
BOT = {'name': 'tangentbot', 'url_file': '/nonexistent/bot.url', 'key_file': '/nonexistent/bot.key'}
EXC = {'name': 'excbot', 'url_file': '/nonexistent/exc.url'}
P4, P6, MGR = 'p4', 'swarm', 'manager'


def make(kind, owner_bot=None, merge=None, exception_bot=None, number=None):
    if kind == P4:  # the platform board's shape: staging
        return board.Board(number or board.DEFAULT.number, 'PVT', 'F', board.DEFAULT.option, [REPO], True,
                           owner_bot=owner_bot, merge=merge, exception_bot=exception_bot)
    return board.Board(number or 8, 'PVT', 'F', board.DEFAULT.option, [REPO], False, flow=kind,
                       owner_bot=owner_bot, merge=merge, exception_bot=exception_bot)


# kind, owner_bot, merge, exception_bot -> swept, the alert bot, the sweep's exception bot
MATRIX = [
    (P4, None, None, None, True, None, 'minbot'),
    (P4, None, 'script', None, True, None, 'minbot'),
    (P4, None, None, EXC, True, None, 'excbot'),
    (P4, BOT, None, None, False, 'tangentbot', 'tangentbot'),
    (P4, BOT, 'bot', None, False, 'tangentbot', 'tangentbot'),
    (P4, BOT, 'script', None, True, 'tangentbot', 'tangentbot'),
    (P4, BOT, 'script', EXC, True, 'tangentbot', 'excbot'),
    (P6, None, None, None, True, 'MethBot', 'MethBot'),
    (P6, None, 'script', None, True, 'MethBot', 'MethBot'),
    (P6, None, None, EXC, True, 'MethBot', 'excbot'),
    (P6, BOT, None, None, False, 'tangentbot', 'tangentbot'),
    (P6, BOT, 'bot', None, False, 'tangentbot', 'tangentbot'),
    (P6, BOT, 'script', None, True, 'tangentbot', 'tangentbot'),
    (P6, BOT, 'script', EXC, True, 'tangentbot', 'excbot'),
    (P6, BOT, ' Script ', None, True, 'tangentbot', 'tangentbot'),
    (MGR, None, None, None, False, None, None),
    (MGR, BOT, None, None, False, 'tangentbot', 'tangentbot'),
    (MGR, BOT, 'bot', None, False, 'tangentbot', 'tangentbot'),
]


@pytest.mark.parametrize('kind,owner_bot,merge,exception_bot,swept,alert_bot,exc_bot', MATRIX)
def test_who_merges_and_who_gets_the_alerts(monkeypatch, kind, owner_bot, merge, exception_bot, swept,
                                            alert_bot, exc_bot):
    b = make(kind, owner_bot, merge, exception_bot)
    monkeypatch.setattr(board, 'BOARDS', [b])
    monkeypatch.setattr(board, 'DEFAULT', b if kind == P4 else board.DEFAULT)
    posts = []
    monkeypatch.setattr(alerts, 'bot_post', lambda payload, bot: posts.append((payload, bot['name'])) or True)
    # who merges: the plain sweep, or the owner bot's 'ready' POST, never both
    assert readysweep.sweeps(b) is swept
    assert [x.number for x in readysweep.swept_boards()] == ([b.number] if swept else [])
    assert b.bot_merges is bool(owner_bot and not swept)
    note = readywake.wake(b.number, REPO, 7, HEAD)
    if swept:
        assert readywake.CALLS == [[str(b.number), REPO, '7', HEAD]] and posts == []
        assert note == f"Ready merge of board {b.number} queued for {REPO}#7 at {HEAD[:8]}"
    elif owner_bot:
        assert readywake.CALLS == [] and [(p['event'], n) for p, n in posts] == [('ready', 'tangentbot')]
    else:
        assert readywake.CALLS == [] and posts == [] and 'has no Ready merge' in note
    # who gets the alerts: the same bot, whoever merges
    assert (alerts.owner_bot(REPO) or {}).get('name') == alert_bot
    assert (needsinput.owner(REPO) or {}).get('name') == alert_bot
    assert (alerts.exception_bot(REPO) or {}).get('name') == exc_bot
    del posts[:]
    for sent in (alerts.tell_owner_bot('exception', REPO, 7, head=HEAD, reason='red CI'),
                 alerts.tell_owner_bot('needs-input', REPO, 7, question='which?')):
        assert sent is True if alert_bot else 'has no board owner bot' in sent
    assert [n for _, n in posts] == ([alert_bot] * 2 if alert_bot else [])


@pytest.mark.parametrize('kw', [
    dict(merge='auto', owner_bot=BOT),                    # a typo
    dict(merge='bot'),                                     # nobody to merge: no owner bot
    dict(merge='bot', owner_bot={'name': 'no url'}),       # an owner bot with no url_file is none
    dict(merge='script', flow='manager'),                  # the script does not run on a manager board
    dict(merge='script', flow='manager', owner_bot=BOT),
])
def test_a_merge_value_that_leaves_nobody_to_merge_is_refused_at_load(kw):
    with pytest.raises(ValueError, match='merge'):
        board.Board(8, 'PVT', 'F', {}, [REPO], False, **kw)


def test_the_config_entry_reads_the_merge_key():
    d = {'number': 8, 'repos': [REPO], 'owner_bot': BOT}
    assert board._board(d, {}, False).bot_merges
    b = board._board(dict(d, merge='script'), {}, False)
    assert not b.bot_merges and readysweep.sweeps(b) and b.owner_bot['name'] == 'tangentbot'


def test_a_kept_ready_wake_is_dropped_when_the_board_now_merges_by_script(monkeypatch):
    """AGENTS.md class 1: the board is read again at the retry. A 'ready' POST that failed while
    the bot merged is not sent after the config moved the merge to the script."""
    bot = make(P6, BOT)
    monkeypatch.setattr(board, 'BOARDS', [bot])
    monkeypatch.setattr(alerts, 'bot_post', lambda payload, b: False)
    assert 'failed' in readywake.wake(8, REPO, 7, HEAD)
    kept, = readywake.pending_dir().glob('*.json')
    assert json.loads(kept.read_text())['pr'] == 7
    monkeypatch.setattr(board, 'BOARDS', [make(P6, BOT, 'script')])
    monkeypatch.setattr(alerts, 'bot_post', lambda payload, b: pytest.fail('no ready POST: the script merges'))
    assert readywake.retry_pending() == (0, 0) and not kept.exists()
    assert readywake.wake(8, REPO, 7, HEAD).startswith('Ready merge of board 8 queued')


def test_the_sweeps_judgment_goes_to_the_owner_bot_of_a_script_merged_board(monkeypatch):
    """The exception of the sweep uses alerts.exception_bot: with merge = "script" and no
    exception_bot key that is the board's own owner bot, not MethBot."""
    monkeypatch.setattr(board, 'BOARDS', [make(P6, BOT, 'script')])
    posts = []
    monkeypatch.setattr(alerts, 'bot_post', lambda payload, bot: posts.append((payload['kind'], bot)) or True)
    assert alerts.tell_owner_bot('exception', REPO, 7, head=HEAD, key='ready-x', reason='needs a judgment',
                                 bot=alerts.exception_bot(REPO)) is True
    (kind, bot), = posts
    assert kind == 'exception' and bot['name'] == 'tangentbot' and bot['default'] is False
