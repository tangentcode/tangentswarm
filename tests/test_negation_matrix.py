"""A negated ask is a status note, not a question (tangentswarm #886; platform #1336, #1342,
#1345 went to Needs Input on "I do not need a decision from Michal")."""
import pytest

from tangentswarm import board, panewatch, stophook, tick
from tangentswarm import questioncard as qc
from test_stophook import G, run, transcript

NEGATED = [
    'I do not need a decision from Michal',
    "I don't need a decision from Michal.",
    'I don\u2019t need a decision.',
    'I dont need a decision.',
    'I do **not** need a decision.',
    'I do not\nneed a decision.',
    'The PR does not need a decision.',
    "It doesn't need your decision.",
    "I didn't need a decision.",
    'I did not need a decision.',
    'I do not currently need a decision.',
    'I do not think I need a decision.',
    'I no longer need a decision.',
    'I am not waiting on a decision.',
    'I am not waiting for a decision.',
    "The PR isn't waiting for Michal's decision.",
    'It is no longer waiting on your decision.',
    'I finished without waiting for a decision.',
    'I am not needing a decision.',
    'No decision needed.',
    'Nothing here needs a decision.',
    'No open finding needs a decision.',
    'There is nothing that needs a decision.',
    'There is no finding that needs a decision.',
    'I DO NOT NEED A DECISION.',
    'Nor does it need a decision.',
    'None of the findings need a decision.',
    'The PR neither needs a decision nor blocks others.',
    'The PR is neither blocked nor waiting on a decision.',
    'Neither PR needs a decision.',
    'Neither Michal nor I need a decision.',
    'The fix does not change the API or need a decision.',
    'I do not need a decision on whether to keep the flag.',
    'I do not need a decision from Michal before I go on.',
    'I do not need a decision or approval from Michal before I go on.',
    'I do not need a decision on the port from Michal before I go on.',
    'I do not need a decision on the tests while the API does not need a decision.',
]
REAL = [
    'I need a decision from Michal',
    'I am waiting on your decision.',
    "I am waiting for Michal's decision.",
    'Step 2 needs a decision.',
    'I did not change the API because it needs your decision.',
    'I cannot go on: I need a decision.',
    'The tests do not pass, and I need a decision.',
    'I do not need a decision on the port, but I need a decision on the host.',
    'I do not need a decision on the port. The host needs your decision.',
    'I not only need a decision, I need it today.',
    'Neither option works so I need a decision.',
    'I cannot go on without waiting for your decision.',
    'This is not a bug but needs a decision.',
    'I am not sure whether I need a decision.',
    'Nothing is pushed while waiting on your decision.',
    'I do not know the port. Need a decision.',
    'Blockers: none\nNeed a decision on the port.',
    'Open questions: none\n\nWaiting on your decision.',
    '- blockers: none\n- need a decision on the port',
]
# Codex on #887: the whole list that the negation governs is negated, in any order.
NEGATED += [f'I do not need {objects} before I continue.' for objects in (
    'a decision from Michal or your approval', 'a decision or your approval from Michal', 'your approval',
    "Michal's approval", 'your approval or a decision from Michal', 'a decision from you or Michal',
    'a decision, an answer, or your approval', 'a decision on the port or your approval',
    'a decision from Michal on the port or your approval', 'a decision and your approval',
    'a decision from Michal, nor do I need your approval', 'a decision or want your input',
    'a decision or have to wait for your approval', 'Michal', 'Michal to confirm the port',
    'a decision or for Michal to confirm the port', 'a decision from Michal or\nyour approval',
    'a decision on A and B from Michal or your approval', 'a decision from Michal/you or your approval',
    'a decision from **Michal** or **your approval**', 'a decision from Michal or your approval of the port')]
NEGATED += ['I am not waiting for Michal before I go on.', 'No decision from Michal is needed before I go on.',
            'The PR needs neither a decision from Michal nor your approval before I continue.',
            'I need no decision from Michal or your approval before I go on.']
# ... but a new clause or a new ask after such a list is not.
REAL += [f'I do not need a decision from Michal {rest} before I continue.' for rest in (
    'but I need your approval', 'and I need your approval', 'and need your approval', 'or MethBot. I need your approval')]
# These ask only with the "... before I continue" of WAITING_RE; ASK_RE has no words for them.
WAITS = [f'I do not need a decision from Michal {rest} before I continue.' for rest in (
    'and Michal must confirm the port', 'or you, and Michal must confirm the port', 'and your approval is needed',
    'while your approval is open', ', Michal must confirm the port')]
WAITS += ['I have no input from you and your decision is needed before I go on.',
          'Blockers: no\nYour approval before I go on.', 'Blockers: no\nMichal, confirm the port before I go on.',
          'There is no answer from Michal, so your approval is needed before I go on.']
REAL += ['I do not need Michal to confirm whilst Step 2 needs your decision.',
         'I do not need a decision or your approval on A while B needs your decision.',
         'I need your approval before I go on.']
# Codex on #887: a real ask after a negated one counts, whatever joins the two.
JOINS = ['while', 'whereas', 'though', 'although', 'but', 'and', 'yet', 'since', 'because', 'as', 'when', 'once', 'if',
         'except that', 'even though', 'now that', 'given that', 'whilst', '-', '(', ',', ';', '.', '']
REAL += [f'I do not need a decision on the tests {j} the API needs your decision.' for j in JOINS]
REAL += [f'I do not need a decision {j} Step 2 needs your decision.' for j in JOINS]
REAL += [f'Neither works {j} API needs your decision.' for j in ('though', 'whereas', 'while', 'yet', 'once')]
PAD = 'The build is green and the docs are done. ' * 40


def stop(wt, tmp_path, text, col):
    g = G(run(wt, 'rev-parse', 'HEAD'), col=col)
    g['OPT'] = {'In Progress': 'x', 'Auto Review': 'y'}
    g['project_id'], g['STATUS_FIELD'] = (lambda: 'PROJ'), 'FIELD'
    calls = []
    line = stophook.needs_input(wt, 'feat', str(transcript(tmp_path, text)), g=g, sh=calls.append,
                                merges=lambda c, h: True)
    return line, calls


@pytest.mark.parametrize('col', stophook.ASK_COLS)
@pytest.mark.parametrize('text', ['Tests pass on 819ca3db. I do not need a decision from Michal', 'I need a decision from Michal'])
def test_stop_hook_negated_ask_matrix(wt, tmp_path, col, text):
    line, calls = stop(wt, tmp_path, text, col)
    if 'do not' in text:
        assert line is None and calls == []
    else:
        assert 'Moved the card to Needs Input' in line
        assert any(board.OPTION[board.NEEDS_INPUT] in c for c in calls)


@pytest.mark.parametrize('text', NEGATED)
def test_a_negated_ask_asks_nothing(text):
    for t in (text, 'Tests pass. ' + text, PAD + '\n\n' + text):
        assert not stophook.WAITING_RE.search(t)
        assert not stophook.looks_like_asking(t)
        assert qc.question_part(t, stophook.WAITING_RE) is None
        assert qc.asks_nothing(t)


@pytest.mark.parametrize('text', REAL)
def test_a_real_ask_still_asks(text):
    for t in (text, 'Tests pass. ' + text, PAD + '\n\n' + text):
        assert stophook.WAITING_RE.search(t) and stophook.looks_like_asking(t)
        assert qc.question_part(t, stophook.WAITING_RE)
        assert not qc.asks_nothing(t)


@pytest.mark.parametrize('text', WAITS)
def test_a_real_wait_after_a_negated_list_goes_to_needs_input(wt, tmp_path, text):
    line, calls = stop(wt, tmp_path, text, board.IN_PROGRESS)
    assert 'Moved the card to Needs Input' in line and calls


@pytest.mark.parametrize('join', JOINS)
def test_the_other_asks_after_a_negated_one(join):
    lead = f'I do not need a decision on the tests {join} '
    assert stophook.WAITING_RE.search(lead + 'Michal must confirm the API before I go on.')
    for ask in ('please confirm the port.', 'let me know the port.', 'I recommend port 80.', 'I need your approval.'):
        assert not qc.asks_nothing(lead + ask)
    assert tick.question_line(screen(f'No decision needed on the tests {join} waiting on Michal for the API.'))
    assert tick.question_line(screen(f'I am not blocked by CI {join} I am waiting on Michal.'))


@pytest.mark.parametrize('word', ['answer', 'choice', 'approval', 'go-ahead', 'ok'])
def test_the_other_ask_words_of_a_question_card(word):
    assert qc.asks_nothing(f'Done. I do not need your {word}.')
    assert not qc.asks_nothing(f'Done. I need your {word}.')


def test_the_600_character_window_does_not_cut_off_the_negation():
    ask = 'need a decision.'
    text = 'Done. I do not ' + ask + ' ' + 'x' * (600 - len(ask) - 1)
    assert text[-600:].startswith(ask)
    assert not stophook.looks_like_asking(text)
    assert qc.question_part(text, stophook.WAITING_RE) is None
    assert stophook.looks_like_asking(text.replace('do not', 'really'))


def screen(*lines):
    bar = '\u2500' * 40
    return '\n'.join(['\u25cf Status of #382.', *('  ' + l for l in lines), bar, '\u276f ', bar])


@pytest.mark.parametrize('lines, asks', [
    (['No decision needed.'], False), (['There is no further decision needed.'], False),
    (['There is no', 'decision needed.'], False), (['There is no answer or decision needed.'], False),
    (['I am not waiting on Michal.'], False), (['The PR is not blocked by CI.'], False),
    (['Nothing is still owed.'], False),
    (['Decision needed: port 80 or 8080.'], True), (['No, decision needed on the port.'], True),
    (['Did it fail: no', 'Decision needed: the port.'], True), (['No decision needed?'], True),
    (['No decision needed on the port, waiting on Michal for the host.'], True),
    (['I am waiting on Michal.'], True), (['The PR is blocked by CI.'], True),
])
def test_the_pane_question_line(lines, asks):
    assert bool(tick.question_line(screen(*lines))) is asks


def test_the_pane_watcher_reads_the_negation():
    assert panewatch.asked(screen('I do not need a decision from Michal.')) is None
    assert panewatch.asked(screen('I need a decision from Michal.'))
