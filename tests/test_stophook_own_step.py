"""tangentswarm #762: a closing question about the worker's own next routine step is not a
question for Michal. The Stop hook does not move the card to Needs Input for it: it tells the
worker to go on (once per question), or hands the text to the owner bot. A question that asks
Michal to decide or approve something still goes to Needs Input."""
import json

import pytest

from tangentswarm import agent_report, board, questioncard as qc, stophook
from test_stophook import G, run, transcript

# platform #1110 and #1191 (stop-hook.log, Dec 20): the texts that went to Needs Input
Q1110 = ('I wrote the new check and its tests. Earlier test runs of mine were left in the background.\n\n'
         '**What I found:** Should I start that one test run in the foreground, so that no process of mine '
         'is left behind after this turn?')
Q1191 = ('The palette entry comes from the command registry, so it needed no change.\n\n**Tests**\n'
         'Should I take the local screenshots for PR #1191 now and put them in the PR body before the handoff?')
OWN = {'1110': Q1110, '1191': Q1191,
       'push': 'Tests pass. Shall I push and hand off now?',
       'want': 'The suite passes locally. Do you want me to run the full suite again in the foreground?',
       'fgbg': 'Should I run that one test in the foreground or in the background?'}
# real questions for Michal: they still go to Needs Input
REAL = {'port': 'Two ways to do step 2. Port 80 or 8080?',
        'colors': 'Should the badge use the old colors or the new ones?',
        'api': 'Should I change the API so that the tests can call it?',
        'skip': 'One test is flaky. Should I skip that test and push?',
        'merge': 'Should I merge the PR after the checks pass?',
        'deploy': 'Should I run the deploy after the tests?',
        'which': 'Which tests should I run first?',
        'michal': 'Michal, should I run the full suite now?',
        'pick': 'Options: A) one file, B) two files. I pick A. Should I push it?',
        'wait': 'Step 1 is pushed (partial scope). Should I run the tests? Step 2 needs your decision.',
        'other': 'Should I run the tests? And should the badge be red or blue?',
        # Codex on #764: alternatives or a target in the ask are a decision for Michal
        'targets': 'Should I run the tests against production or staging?',
        'against': 'Should I run the test suite against the live database?',
        'prod': 'Should I run the checks on prod?',
        'slash': 'Should I run the tests on staging/prod first?',
        'vs': 'Should I push the fix to main vs a new branch?',
        'either': 'Should I take the screenshots with either the old theme first?',
        'or': 'Should I take the screenshots now or after the review?',
        'server': 'Should I run the screenshots on the shared server?'}


@pytest.mark.parametrize('name', sorted(OWN))
def test_an_own_step_question_is_self_step(name):
    q = qc.question_part(OWN[name], stophook.WAITING_RE)
    assert q and qc.self_step(q, stophook.WAITING_RE)


@pytest.mark.parametrize('name', sorted(REAL))
def test_a_question_for_michal_is_not_self_step(name):
    q = qc.question_part(REAL[name], stophook.WAITING_RE)
    assert q and not qc.self_step(q, stophook.WAITING_RE)


def test_text_with_no_question_is_not_self_step():
    assert not qc.self_step('')
    assert not qc.self_step('I ran the tests in the foreground and pushed.')


def marked():
    """The go-on marks in the seen file."""
    marks = json.loads(stophook.SEEN.read_text()) if stophook.SEEN.exists() else {}
    return [k for k in marks if k.endswith(stophook.GONE_ON)]


def gate(wt, col=board.IN_PROGRESS):
    g = G(run(wt, 'rev-parse', 'HEAD'), col=col)
    g['OPT'] = {'In Progress': 'x', 'Auto Review': 'y'}
    g['project_id'], g['STATUS_FIELD'] = (lambda: 'PROJ'), 'FIELD'
    return g


@pytest.fixture
def alerts(monkeypatch):
    told = []
    monkeypatch.setattr(agent_report, 'owner_alert', lambda t, key, pr=None: told.append(key) or True)
    return told


def ask(wt, tmp_path, text, col=board.IN_PROGRESS, tell=None, force=False, dry=False, outcome=None):
    calls = []
    line = stophook.needs_input(wt, 'feat', str(transcript(tmp_path, text)), g=gate(wt, col), sh=calls.append,
                                merges=lambda c, h: True, tell=tell, force=force, dry=dry, outcome=outcome)
    posted = [c for c in calls if stophook.QUESTION_MARK in str(c)]
    moved = [c for c in calls if board.OPTION[board.NEEDS_INPUT] in c]
    return line, moved, posted


@pytest.mark.parametrize('name', ['1110', '1191'])
@pytest.mark.parametrize('col', stophook.ASK_COLS)
def test_the_1110_and_1191_texts_do_not_move_the_card(wt, tmp_path, alerts, name, col):
    told, outcome = [], {}
    line, moved, posted = ask(wt, tmp_path, OWN[name], col=col, outcome=outcome,
                              tell=lambda n, text: told.append((n, text)) or True)
    assert not moved and not posted and 'Told it to go on' in line and outcome == {'state': 'told'}
    assert [n for n, _ in told] == [7] and 'not a question for Michal' in told[0][1]
    assert not alerts


@pytest.mark.parametrize('name', sorted(REAL))
def test_a_real_question_still_moves_the_card(wt, tmp_path, alerts, name):
    told = []
    line, moved, posted = ask(wt, tmp_path, REAL[name], tell=lambda n, text: told.append(n) or True)
    assert 'Moved the card to Needs Input' in line and moved and posted and not told


def test_the_worker_is_told_once_then_the_owner_bot_gets_it(wt, tmp_path, alerts):
    """Duplicate Stop (or two hook runs one after the other): one tell; the same question again
    goes to the owner bot, the card stays and the handoff may go on."""
    told = []
    tell = lambda n, text: told.append(n) or True
    assert 'Told it to go on' in ask(wt, tmp_path, Q1110, tell=tell)[0]
    line, moved, posted = ask(wt, tmp_path, Q1110, tell=tell)
    assert line is None and not moved and not posted and told == [7] and len(alerts) == 1


@pytest.mark.parametrize('how', ['not sent', 'raises'])
def test_a_failed_tell_marks_nothing_and_hands_it_to_the_owner_bot(wt, tmp_path, alerts, how):
    def tell(n, text):
        if how == 'raises':
            raise RuntimeError('tmux gone')
        return False
    outcome = {}
    line, moved, posted = ask(wt, tmp_path, Q1191, tell=tell, outcome=outcome)
    assert line is None and not moved and not posted and len(alerts) == 1 and not outcome
    assert not marked()
    told = []  # the next Stop tries the tell again
    assert 'Told it to go on' in ask(wt, tmp_path, Q1191, tell=lambda n, t: told.append(n) or True)[0]
    assert told == [7]


def test_a_done_report_is_not_held_by_an_own_step_question(wt, tmp_path, alerts):
    told = []
    line, moved, posted = ask(wt, tmp_path, Q1110, force=True, tell=lambda n, text: told.append(n) or True)
    assert line is None and not moved and not posted and not told and len(alerts) == 1


def test_a_dry_run_tells_no_one_and_marks_nothing(wt, tmp_path, alerts):
    told = []
    line, moved, posted = ask(wt, tmp_path, Q1110, dry=True, tell=lambda n, text: told.append(n) or True)
    assert 'Would tell it to go on' in line and not told and not moved and not posted and not alerts
    assert not marked()


@pytest.mark.parametrize('col', [board.NEEDS_INPUT, board.HUMAN_REVIEW])
def test_a_card_outside_the_ask_columns_is_left_alone(wt, tmp_path, alerts, col):
    """Legacy: a card that an older hook moved to Needs Input for such a text is not moved,
    not posted on again, and its worker is not told."""
    told = []
    line, moved, posted = ask(wt, tmp_path, Q1110, col=col, tell=lambda n, text: told.append(n) or True)
    assert line is None and not moved and not posted and not told and not alerts


def test_run_does_no_handoff_after_it_told_the_worker(wt, tmp_path, alerts):
    calls, told, outcome = [], [], {}
    line = stophook.run(wt, g=gate(wt), sh=calls.append, merges=lambda c, h: True, sleep=lambda s: None,
                        transcript=str(transcript(tmp_path, Q1191)), tell=lambda n, t: told.append(n) or True,
                        outcome=outcome)
    assert 'Told it to go on' in line and told == [7] and outcome == {'state': 'told'}
    assert not any('ready' in c for c in calls) and not any(board.OPTION[board.NEEDS_INPUT] in c for c in calls)


def test_the_handoff_tool_hands_off_with_an_own_step_text(wt, tmp_path, alerts):
    calls, told, outcome = [], [], {}
    line = stophook.run(wt, g=gate(wt), sh=calls.append, merges=lambda c, h: True, sleep=lambda s: None,
                        transcript=str(transcript(tmp_path, Q1191)), tell=lambda n, t: told.append(n) or True,
                        force=True, outcome=outcome)
    assert not told and outcome.get('state') == 'handed' and 'Told it' not in (line or '')
