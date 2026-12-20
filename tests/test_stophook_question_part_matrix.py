"""State matrix for the Stop hook's question part (tangentswarm #463, AGENTS.md #243).

The Stop hook posts only the part of the Claude's last text that asks, and a text whose only
ask is a follow-up ("Not in this PR", platform #706) is no question. One row per reachable
cell: the card's column x the text. The Stop hook runs only on Project 4 (platform worktrees:
stophook.run returns None for others), and this path reads no feature flag."""
import pytest

from tangentswarm import board, stophook
from test_questioncard import LONG_ASK, OPTIONS, SUMMARY_706
from test_stophook import G, run, transcript

COLS = (board.IN_PROGRESS, board.AUTO_REVIEW, board.MERGE_QUEUE, board.READY, board.NEEDS_INPUT, board.HUMAN_REVIEW)
ASKS = stophook.ASK_COLS
TEXTS = {'summary': SUMMARY_706, 'long-ask': LONG_ASK, 'short-ask': OPTIONS}


def want(col, text):
    """'none' (not a question: nothing at all), 'moved' (Needs Input and posted), or 'left'."""
    if text == 'summary':
        return 'none'
    return 'moved' if col in ASKS else 'left'


STATE_MATRIX = [(col, text, want(col, text)) for col in COLS for text in TEXTS]


@pytest.mark.parametrize('col, text, expect', STATE_MATRIX)
def test_stop_hook_question_part_matrix(wt, tmp_path, col, text, expect):
    g = G(run(wt, 'rev-parse', 'HEAD'), col=col)
    g['OPT'] = {'In Progress': 'x', 'Auto Review': 'y'}
    g['project_id'], g['STATUS_FIELD'] = (lambda: 'PROJ'), 'FIELD'
    calls = []
    line = stophook.needs_input(wt, 'feat', str(transcript(tmp_path, TEXTS[text])), g=g, sh=calls.append,
                                merges=lambda c, h: True)
    posted = [c[-1] for c in calls if stophook.QUESTION_MARK in str(c)]
    moved = [c for c in calls if board.OPTION[board.NEEDS_INPUT] in c]
    if expect == 'none':
        assert line is None and calls == []
    elif expect == 'left':
        assert 'not moved' in line and calls == []
    else:
        assert 'Moved the card to Needs Input' in line and moved and posted
        assert all('Port 80 or 8080?' in p and 'Step 1 is done' not in p for p in posted)
