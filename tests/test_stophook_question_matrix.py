"""State matrix for the Stop hook's question check (tangentswarm #449, AGENTS.md #243).

The Stop hook reads the Claude's last text. A question goes to Needs Input; a status report
(its only ask is a follow-up, platform #826) and, after a handoff of the head, a text that
does not end in "?" do not. 'summary' is platform #706's finish summary, whose only ask is in
its "Not in this PR" list (tangentswarm #463). One row per reachable cell: the card's column x the text x
whether this head was handed off. The Stop hook runs only on Project 4 (platform worktrees:
stophook.run returns None for others), and this path reads no feature flag."""
import itertools
import pytest

from tangentswarm import agent_report, board, stophook
from pairwise import pairs
from test_questioncard import SUMMARY_706
from test_stophook import G, run, transcript

REPORT = ('Merged main; 42/42 tests pass.\n\n**Possible follow-up**\n'
          'Making the two share one kernel needs a decision, so I did not change it in this merge.')
ASK = 'Two ways to do step 2. Port 80 or 8080?'
WAIT = 'Step 1 is pushed (partial scope). Step 2 needs your decision.'
DEFER = 'Tests pass. I did not change the API because it needs your decision.'  # Codex on #456
COLS = (board.IN_PROGRESS, board.AUTO_REVIEW, board.MERGE_QUEUE, board.READY, board.NEEDS_INPUT, board.HUMAN_REVIEW)
ASKS = (board.IN_PROGRESS, board.AUTO_REVIEW, board.MERGE_QUEUE, board.READY)  # stophook.ASK_COLS (#741: Merge Queue)


def want(col, text, handed):
    """'moved' (Needs Input and posted), 'left' (a question, but not in an ask column), or
    'report' (not a question: nothing posted, no move; the owner bot is told in an ask column)."""
    if text in ('report', 'summary') or (handed and col == board.AUTO_REVIEW and text in ('wait', 'defer')):
        return 'report'
    return 'moved' if col in ASKS else 'left'


TEXTS = ('report', 'summary', 'ask', 'wait', 'defer')
STATE_MATRIX = [(col, text, handed, want(col, text, handed))
                for col, text, handed in itertools.chain(
                    itertools.product([board.AUTO_REVIEW], TEXTS, (False, True)),  # the handoff rule
                    pairs([c for c in COLS if c != board.AUTO_REVIEW], TEXTS, (False, True)))]


@pytest.mark.parametrize('col, text, handed, expect', STATE_MATRIX)
def test_stop_hook_question_matrix(wt, tmp_path, monkeypatch, col, text, handed, expect):
    told = []
    monkeypatch.setattr(agent_report, 'owner_alert', lambda t, key, pr=None: told.append(key) or True)
    head = run(wt, 'rev-parse', 'HEAD')
    if handed:
        stophook._mark_seen(f'feat@{head}')
        stophook._mark_seen(stophook.HANDED + f'feat@{head}')
    g = G(head, col=col)
    g['OPT'] = {'In Progress': 'x', 'Auto Review': 'y'}
    g['project_id'], g['STATUS_FIELD'] = (lambda: 'PROJ'), 'FIELD'
    calls = []
    t = transcript(tmp_path, {'report': REPORT, 'summary': SUMMARY_706, 'ask': ASK, 'wait': WAIT, 'defer': DEFER}[text])
    line = stophook.needs_input(wt, 'feat', str(t), g=g, sh=calls.append, merges=lambda c, h: True)
    posted = [c for c in calls if stophook.QUESTION_MARK in str(c)]
    moved = [c for c in calls if board.OPTION[board.NEEDS_INPUT] in c]
    if expect == 'moved':
        assert 'Moved the card to Needs Input' in line and moved and posted
    elif expect == 'left':
        assert 'not moved' in line and not moved and not posted
    else:
        assert line is None and not moved and not posted
        assert len(told) == (1 if col in ASKS else 0)
