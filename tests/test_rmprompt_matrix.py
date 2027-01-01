"""tangentswarm #1066: a worker on Claude's rm permission prompt is answered with No and told how
to go on; the bot of its board is told when that does not work. The screens are the captures of
methodology #469 and #147. No tmux and no network."""
import json

import pytest
import test_panewatch as tp

from tangentswarm import board, flow, gatechecks, launcher, launches, panewatch as PW, rmprompt as R, slots

RULE = '\u254c' * 80
SUBST = f'''\
 \u2502 $ find .scratch -name "*.png"; rm -rf "$(cat .scratch/run)"
{RULE}
 \u2502 Dangerous rm operation on statically-unresolvable target: command
 \u2502 substitution output

 Do you want to proceed?
 \u276f 1. Yes
   2. No
 \u2191 19 more lines
 tab to amend \u00b7 ctrl+x r to report unwanted prompt \u00b7 esc to cancel
'''
GLOB = f'''\
 \u2502 tools/mna/target/tmp/cases tools/mna/target/tmp/mna-home/sessions/*; git
 \u2502 status --short
{RULE}
 \u2502 Dangerous rm operation on 'tools/mna/target/tmp/mna-home/sessions/*': Claude
 \u2502 Code can't follow the directory changes in this command, so it can't tell
 \u2502 what that would remove

 Do you want to proceed?
 \u276f 1. Yes
   2. No
 \u2191 11 more lines
 Esc to cancel \u00b7 Tab to amend
'''
REFUSED = tp.screen(['\u25cf Bash(rm -rf "$(cat .scratch/run)")', '  \u23bf  Interrupted \u00b7 What should Claude do instead?'])
BUSY = tp.screen(['\u25cf Reading .scratch/run'], busy=True)
MIN = PW.INTERVAL


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    monkeypatch.setattr(R, 'KEY_WAIT', 0)


class Pane:
    """A Claude on the prompt: Down and Up move the cursor, Enter picks the line under it."""

    def __init__(self, text=SUBST, moves=True, stays=False):
        self.text, self.moves, self.stays = text, moves, stays
        self.cursor, self.keys, self.picked, self.after, self.now = 1, [], None, None, None

    def screen(self):
        if self.now is not None:
            return self.now
        if self.cursor == 1:
            return self.text
        return self.text.replace('\u276f 1. Yes', '  1. Yes').replace('   2. No', ' \u276f 2. No')

    def send(self, key):
        self.keys.append(key)
        if key in ('Down', 'Up') and self.moves:
            self.cursor = 2 if key == 'Down' else 1
        elif key == 'Enter' and not self.stays:
            self.picked, self.now = ('Yes', 'No')[self.cursor - 1], REFUSED
        if self.after:
            self.after(key)

    def again(self):
        self.cursor, self.picked, self.now = 1, None, None


def answer(pane, **kw):
    return R.answer(pane.screen, pane.send, lambda s: None, pane='%7', **kw)


# -- the prompt and the answer ------------------------------------------------------------

@pytest.mark.parametrize('text,reason', [
    (SUBST, 'Dangerous rm operation on statically-unresolvable target: command substitution output'),
    (GLOB, "Dangerous rm operation on 'tools/mna/target/tmp/mna-home/sessions/*': Claude Code can't follow the "
           "directory changes in this command, so it can't tell what that would remove"),
])
def test_the_captured_prompts_are_answered_with_no(text, reason):
    assert R.parse(text)['reason'] == reason
    assert PW.classify(text, False, True, MIN) == 'menu'
    p = Pane(text)
    res = answer(p)
    assert res['answered'] and p.picked == 'No' and p.keys == ['Down', 'Enter'] and res['reason'] == reason


@pytest.mark.parametrize('text', [
    tp.MENU, tp.TRUST, REFUSED, BUSY, '',
    SUBST.replace('Dangerous rm operation on', 'This command reads'),            # another permission prompt
    SUBST.replace('find .scratch', 'echo "Dangerous rm operation on x"')         # the words are in the command only
         .replace('Dangerous rm operation on statically', 'Something on statically'),
    SUBST + tp.BAR + '\n\u276f \n' + tp.BAR + '\n' + 'more\n' * R.DEPTH,          # old text far up the screen
    SUBST.replace('   2. No\n', ''),
])
def test_other_screens_are_not_the_prompt_and_get_no_key(text):
    p = Pane(text)
    assert answer(p) is None and p.keys == []


def test_enter_is_never_sent_with_the_cursor_on_yes():
    p = Pane(moves=False)
    res = answer(p)
    assert not res['answered'] and 'Enter' not in p.keys and len(p.keys) == R.MAX_MOVES


@pytest.mark.parametrize('then', [REFUSED, BUSY, GLOB, tp.MENU])
def test_a_screen_that_changes_after_the_cursor_key_gets_no_enter(then):
    """Class 1: a person answered, or another prompt came, between the two reads."""
    p = Pane()
    p.after = lambda key: setattr(p, 'now', then)
    res = answer(p)
    assert not res['answered'] and p.keys == ['Down']


def test_an_answer_that_holds_the_pane_is_waited_for_and_not_doubled():
    """Class 2: one answer at a time per pane."""
    p = Pane()
    with PW.resumedialog.pane_lock('%7'):
        res = answer(p, lock_wait=0)
    assert not res['answered'] and p.keys == []


# -- the pane watcher ---------------------------------------------------------------------

@pytest.fixture
def ver(tmp_path, monkeypatch):
    monkeypatch.setattr(slots, 'WORKTREE_PARENT', tmp_path)
    return tmp_path


def rig(ver, pane, tree='platform.feat', window='mn-7-feat', col=board.PRE_MERGE, bot=True):
    worker = dict(top=str(ver / tree), branch='feat', head='h' * 40, dirty=False, ahead=0, scaffold=False)
    platform = tree.startswith('platform.')
    r = tp.Rig(worker, (None, False), pr=dict(tp.AR, col=col, draft=col == board.NEEDS_INPUT) if platform else None)
    r.w.panes_fn = lambda: [dict(id='%1', widx='1', window=window, command='claude', path=worker['top'], pane_pid='100')]
    if not platform:
        r.w.facts = lambda path: None  # tick.worktree_facts knows platform trees only
    r.w.cap = lambda pid: (pane.screen(), False)
    r.w.rm = lambda pid, n, repo, before: R.answer(pane.screen, pane.send, lambda s: None, pane=pid, before=before)
    r.bots = []
    r.w.tell_bot = lambda kind, repo, pr, question=None: r.bots.append((kind, repo, pr, question)) or bot
    return r


def files(r, now):
    r.w.file_findings(now)
    return r.incidents


TS = 'tangentcode/tangentswarm'
COLUMNS = [board.IN_PROGRESS, board.AUTO_REVIEW, board.PRE_MERGE, board.READY, board.HUMAN_REVIEW, board.STAGING,
           board.NEEDS_INPUT, board.BLOCKED]
STATE_MATRIX = [('platform.feat', 'mn-7-feat', c) for c in COLUMNS] + [('tangentswarm.feat', 'tangentswarm-7-feat', None)]


@pytest.mark.parametrize('tree,window,col', STATE_MATRIX)
def test_a_worker_on_the_prompt_goes_on_in_each_column_and_on_each_board(ver, monkeypatch, tree, window, col):
    """No key before the screen stood still for a pass; then No, one message, no alert, and no
    card action (no handoff, no /exit, no question on the ticket) on the screen after the No."""
    monkeypatch.setattr(slots, 'project6_repo', lambda cwd: TS if str(cwd).endswith('tangentswarm.feat') else None)
    p = Pane()
    r = rig(ver, p, tree, window, col or board.PRE_MERGE)
    assert r.run(0) == [] and p.keys == []
    out = r.run(MIN)
    assert p.picked == 'No' and len(r.told) == 1 and len(out) == 1 and 'with No' in out[0]
    assert r.told[0][0] == '%1' and 'literal absolute path' in r.told[0][1] and '\n' not in r.told[0][1]
    assert r.told[0][1].isascii()
    p.now = BUSY  # the worker goes on
    r.run(2 * MIN)
    assert len(r.told) == 1 and files(r, 2 * MIN) == [] and (r.wakes, r.bots, r.handoffs, r.routes) == ([], [], [], [])


@pytest.mark.parametrize('tree,window', [
    ('platform.feat', 'meth-26-auto-coordinator-1'),  # a coordinator
    ('byhand.feat', 'byhand-7-feat'),                 # a tree that the swarm did not make
    ('tangentswarm.feat', 'shell'),                   # a person's window
])
def test_a_pane_that_is_not_a_worker_is_left_alone(ver, monkeypatch, tree, window):
    monkeypatch.setattr(slots, 'project6_repo', lambda cwd: TS if str(cwd).endswith('tangentswarm.feat') else None)
    p = Pane()
    r = rig(ver, p, tree, window)
    r.run(0)
    assert r.run(MIN) == [] and p.keys == [] and r.told == [] and r.wakes == []


def test_a_dry_run_sends_nothing(ver):
    p = Pane()
    r = rig(ver, p)
    r.w.dry = True
    r.run(0)
    assert r.run(MIN)[0].startswith('would rm #7') and p.keys == [] and r.told == [] and not R.path().exists()


def fail_tell(r, times):
    def tell(pane, text):
        times.append(text)
        raise RuntimeError('never reached an empty prompt')
    return tell


def test_a_message_that_fails_is_sent_by_the_next_pass_also_after_a_restart(ver):
    """Classes 3 and 6. The screen after the No ends with a question and the card is handed
    off: without the owed message the watcher asked Michal or sent /exit."""
    p, tries = Pane(), []
    r = rig(ver, p)
    r.w.tell = fail_tell(r, tries)
    r.run(0)
    assert 'tries again' in r.run(MIN)[0] and len(tries) == 1
    r2 = rig(ver, p)  # a new watcher process
    out = r2.run(2 * MIN)
    assert 'told the worker' in out[0] and len(r2.told) == 1 and r2.routes == [] and p.keys == ['Down', 'Enter']
    assert R.owed(dict(id='%1', pane_pid='100')) is None


def test_a_message_that_never_arrives_goes_to_the_bot_once(ver):
    p, tries = Pane(), []
    r = rig(ver, p)
    r.w.tell = fail_tell(r, tries)
    r.run(0)
    r.run(MIN)
    r.run(MIN + R.TELL_WAIT - 1)
    assert r.wakes == []
    r.run(MIN + R.TELL_WAIT)
    assert len(r.wakes) == 1 and 'did not reach the worker' in r.wakes[0][0]
    assert R.owed(dict(id='%1', pane_pid='100')) is None


def test_a_bot_that_cannot_be_woken_keeps_the_message_owed(ver):
    """Class 3: the escalation is recorded only after it went through."""
    p = Pane()
    r = rig(ver, p)
    r.w.tell = fail_tell(r, [])
    r.run(0)
    r.run(MIN)
    wake, r.w.wake = r.w.wake, lambda *a, **k: (_ for _ in ()).throw(OSError('no route'))
    r.run(MIN + R.TELL_WAIT)
    assert R.owed(dict(id='%1', pane_pid='100'))
    r.w.wake = wake
    r.run(2 * MIN + R.TELL_WAIT)
    assert len(r.wakes) == 1


@pytest.mark.parametrize('after', ['busy', 'shell'])
def test_a_worker_that_went_on_or_ended_gets_no_late_message(ver, after):
    """Class 5: the owed message is older than the state of the pane."""
    p = Pane()
    r = rig(ver, p)
    tell, r.w.tell = r.w.tell, fail_tell(r, [])
    r.run(0)
    r.run(MIN)
    r.w.tell = tell
    if after == 'busy':
        p.now = BUSY
    else:
        row = dict(r.w.panes_fn()[0], command='bash')
        r.w.panes_fn, r.w.is_claude = lambda: [row], lambda p: False
    r.run(2 * MIN)
    assert r.told == [] and R.owed(dict(id='%1', pane_pid='100')) is None


def test_a_new_pane_with_an_old_pane_id_is_not_owed_the_message(ver):
    R.owe(dict(id='%1', pane_pid='99'), 'x', 0)
    p = Pane()
    p.now = REFUSED
    r = rig(ver, p)
    r.run(0)
    assert r.told == [] and R.owed(dict(id='%1', pane_pid='100')) is None


def test_a_prompt_that_stays_goes_to_swarmbot_once_with_one_incident(ver):
    p = Pane(stays=True)
    r = rig(ver, p)
    for i in range(4):
        r.run(i * MIN)  # the cursor stays on No: another screen, and still one alert and no more keys
    assert p.keys == ['Down', 'Enter']
    assert len(r.wakes) == 1 and 'stayed after Enter' in r.wakes[0][0] and r.told == []
    assert 'Dangerous rm operation' in r.wakes[0][1]['capture'] and len(files(r, 3 * MIN)) == 1


def test_the_next_prompt_of_a_pane_that_was_stuck_is_answered(ver):
    p = Pane(stays=True)
    r = rig(ver, p)
    r.run(0)
    r.run(MIN)
    p.now = BUSY  # a person answered
    r.run(2 * MIN)
    p.again()
    p.stays, p.text = False, GLOB
    r.run(3 * MIN)
    r.run(4 * MIN)
    assert p.picked == 'No' and len(r.told) == 1 and len(r.wakes) == 1


def test_a_person_who_answers_first_wins_and_nobody_is_told(ver):
    """Class 1: the prompt went away between the cursor key and Enter."""
    p = Pane()
    p.after = lambda key: setattr(p, 'now', BUSY)
    r = rig(ver, p)
    r.run(0)
    assert r.run(MIN) == [] and p.keys == ['Down'] and r.told == [] and r.wakes == []


def test_a_worker_that_comes_back_to_the_prompt_goes_to_the_bot_after_the_limit(ver, monkeypatch):
    monkeypatch.setattr(R, 'MAX_NOES', 2)
    p = Pane()
    r = rig(ver, p)
    now = 0
    for _ in range(3):
        p.again()
        r.run(now)
        r.run(now + MIN)
        p.now = BUSY
        r.run(now + 2 * MIN)
        now += 3 * MIN
    assert p.keys == ['Down', 'Enter'] * 2 and len(r.told) == 2
    assert len(r.wakes) == 1 and 'again after 2 answers' in r.wakes[0][0]
    p.again()  # the old answers do not count for ever
    r.run(now + R.WINDOW)
    r.run(now + R.WINDOW + MIN)
    assert len(r.told) == 3


@pytest.mark.parametrize('bot,wakes', [(True, 0), ('already sent', 0), ('the POST to MethBot failed', 1)])
def test_a_stuck_worker_of_another_board_goes_to_the_bot_of_that_board(ver, monkeypatch, bot, wakes):
    """Class 4: #7 of tangentswarm is never reported as #7 of platform."""
    monkeypatch.setattr(slots, 'project6_repo', lambda cwd: TS)
    p = Pane(stays=True)
    r = rig(ver, p, 'tangentswarm.feat', 'tangentswarm-7-feat', bot=bot)
    monkeypatch.setattr(r.w, 'wake', lambda why, key, pr=None, detail=None: r.wakes.append((why, pr)))
    for i in range(4):
        r.run(i * MIN)
    assert len(r.bots) == 1 and r.bots[0][:3] == ('needs-input', TS, 7) and 'stayed after Enter' in r.bots[0][3]
    assert len(r.wakes) == wakes and all(pr is None and f'{TS}#7' in why for why, pr in r.wakes)


def test_two_writers_of_the_records_do_not_lose_each_other(ver):
    a, b = dict(id='%1', pane_pid='1'), dict(id='%2', pane_pid='2')
    R.owe(a, 'x', 10)
    R.owe(b, 'y', 11)
    R.count(a, 12)
    R.settle(b)
    d = json.loads(R.path().read_text())
    assert d['%1/1'] == {'owed': 10, 'reason': 'x', 'noes': [12]} and d['%2/2']['owed'] is None


A, B, GONE = (dict(id=f'%{i}', pane_pid=str(i)) for i in (1, 2, 3))


@pytest.mark.parametrize('state', ['stuck', 'owed'])
def test_an_open_record_of_a_live_pane_is_never_dropped_by_time_or_by_another_pane(ver, state):
    """Codex on PR #1067: an owe() for pane B dropped the stuck mark of pane A, which has no
    other time in its record, and the watcher typed into the prompt that the bot had."""
    for p in (A, GONE):
        R.set_stuck(p, 10) if state == 'stuck' else R.owe(p, 'x', 10)
    R.owe(B, 'y', 20)
    R.prune([B], 20)  # a listing that missed A once
    assert set(R.load()) == {'%1/1', '%2/2', '%3/3'}
    R.prune([A, B], 10 + 5 * R.WINDOW)
    assert getattr(R, state)(A) and '%3/3' not in R.load()


def test_old_answers_are_dropped_and_recent_ones_are_kept(ver):
    R.count(A, 10)
    R.count(B, 10 + R.WINDOW)
    R.prune([A, B], 10 + R.WINDOW)
    assert set(R.load()) == {'%2/2'}


def test_a_stuck_prompt_gets_no_more_keys_while_other_panes_are_answered_or_a_read_fails(ver):
    p = Pane(stays=True)
    r = rig(ver, p)
    r.run(0)
    r.run(MIN)
    keys = list(p.keys)
    R.owe(B, 'y', 2 * MIN)
    r.run(2 * MIN)
    shown, p.now = p.screen(), ''  # tmux gave no capture
    r.run(3 * MIN)
    p.now = shown
    for i in (4, 5):
        r.run(i * MIN)
    r.run(5 * MIN + 2 * R.WINDOW)
    assert p.keys == keys and len(r.wakes) == 1


def test_a_failed_read_does_not_settle_the_owed_message(ver):
    p = Pane()
    r = rig(ver, p)
    tell, r.w.tell = r.w.tell, fail_tell(r, [])
    r.run(0)
    r.run(MIN)
    r.w.tell, r.w.is_claude = tell, lambda p: False  # ps failed: the pane does not run a shell
    r.run(2 * MIN)
    r.w.is_claude, p.now = (lambda p: True), ''
    r.run(3 * MIN)
    assert r.told == []
    p.now = REFUSED
    r.run(4 * MIN)
    assert len(r.told) == 1


# -- the brief rule -----------------------------------------------------------------------

def test_every_brief_and_the_screenshot_relay_carry_the_rm_rule(brief_path):
    rule = gatechecks.RM_RULE
    assert rule.isascii() and '\n' not in rule and '$(...)' in rule
    for text in (launches.brief_line(brief_path), launcher.brief_text(64, 'T', 'b', 93), flow.shots_text(7)):
        assert rule in text
