"""tangentswarm #476 (methodology #349, #352): a resumed worker stopped on Claude's resume dialog
('Resume from summary' / 'Resume full session as-is'), and no relay reached it for hours.
The swarm now knows the dialog, answers it (swarm-resume, the relay, the pane watcher), logs
the choice, and the stuck-worker alert names an unknown menu and the key it needs."""
import time
from pathlib import Path

import pytest

from tangentswarm import agents, eventdb, panewatch, resumedialog, stuck, swarm_parking, tmux

from test_trust import CLAUDE

FIX = Path(__file__).parent / 'fixtures'

DIALOG = """\
● Resumed.

 This session is 22h 7m old and 362.4k tokens.

 Resuming the full session uses a lot of your usage limits. Resuming from a summary uses less.

 ❯ 1. Resume from summary (instant, recommended)
   2. Resume full session as-is
   3. Don't ask again

 Enter to confirm · Esc to cancel
"""


def dialog(tokens='362.4k', cursor=1):
    s = DIALOG.replace('362.4k', tokens)
    if cursor == 2:
        s = s.replace(' ❯ 1. Resume from summary', '   1. Resume from summary').replace(
            '   2. Resume full session', ' ❯ 2. Resume full session')
    return s


READY = (FIX / 'claude_ready.ansi').read_text()


class Pane:
    """One Claude pane on the resume dialog. A digit picks its option at once (digit_moves=False)
    or only moves the cursor to it, so Enter picks it (digit_moves=True)."""

    def __init__(self, tokens='362.4k', digit_moves=False):
        self.tokens, self.digit_moves = tokens, digit_moves
        self.cursor, self.picked, self.keys, self.typed = 1, None, [], ''

    def screen(self):
        return READY if self.picked else dialog(self.tokens, self.cursor)

    def send(self, key):
        self.keys.append(key)
        if self.picked:  # the dialog is gone: a key lands in the input box
            self.typed += key if key != 'Enter' else ''
            return
        if key == 'Enter':
            self.picked = self.cursor
        elif key.isdigit():
            self.cursor = int(key)
            if not self.digit_moves:
                self.picked = self.cursor


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(resumedialog, 'KEY_WAIT', 0)


# -- the classifier ------------------------------------------------------------------------

def test_the_resume_dialog_is_a_blocking_screen_not_a_generic_menu():
    b = agents.blocking_screen(dialog(), 'claude')
    assert b['kind'] == 'resume_dialog' and 'press 2' in b['hint']
    assert resumedialog.on_dialog(dialog())
    assert panewatch.classify(dialog(), False, True, panewatch.INTERVAL) == 'resume'


def test_the_dialog_quoted_above_a_live_input_box_is_not_the_dialog():
    screen = dialog() + "\n" + "─" * 40 + "\n❯ \n" + "─" * 40 + "\n"
    assert agents.blocking_screen(screen, 'claude') is None and not resumedialog.on_dialog(screen)


@pytest.mark.parametrize('text,n', [('362.4k', 362400), ('1.2M', 1200000), ('950', 950), ('12,345', 12345)])
def test_tokens_reads_the_session_size(text, n):
    assert resumedialog.tokens(dialog(text)) == n


def test_the_choice_is_the_full_session_unless_the_session_is_large(monkeypatch):
    n = resumedialog.tokens(dialog())
    monkeypatch.setattr(resumedialog, 'FULL_MAX_TOKENS', n)
    assert resumedialog.choose(dialog())[0] == resumedialog.FULL
    monkeypatch.setattr(resumedialog, 'FULL_MAX_TOKENS', n - 1)
    label, why = resumedialog.choose(dialog())
    assert label == resumedialog.SUMMARY and str(n - 1) in why
    no_size = dialog().replace('old and 362.4k tokens', 'old')
    assert resumedialog.choose(no_size)[0] == resumedialog.FULL


# -- the answer ------------------------------------------------------------------------------

@pytest.mark.parametrize('digit_moves', [False, True])
def test_answer_picks_the_full_session(monkeypatch, digit_moves):
    monkeypatch.setattr(resumedialog, 'FULL_MAX_TOKENS', resumedialog.tokens(dialog()))
    p = Pane(digit_moves=digit_moves)
    res = resumedialog.answer(p.screen, p.send, lambda s: None, pane='%1')
    assert res['answered'] and res['choice'] == resumedialog.FULL and p.picked == 2
    assert p.keys == (['2', 'Enter'] if digit_moves else ['2'])


def test_answer_picks_the_summary_for_a_large_session_with_enter_on_the_cursor(monkeypatch):
    monkeypatch.setattr(resumedialog, 'FULL_MAX_TOKENS', resumedialog.tokens(dialog()) - 1)
    p = Pane()
    res = resumedialog.answer(p.screen, p.send, lambda s: None, pane='%1')
    assert res['answered'] and res['choice'] == resumedialog.SUMMARY and p.keys == ['Enter'] and p.picked == 1


def test_answer_rereads_the_screen_and_sends_nothing_off_the_dialog():
    keys = []
    assert resumedialog.answer(lambda: READY, keys.append, lambda s: None, pane='%1') is None and keys == []


def test_answer_sends_no_enter_when_the_dialog_changed_after_the_digit(monkeypatch):
    """The screen is read again before the confirming Enter: a dialog that went away (or
    moved the cursor elsewhere) gets no Enter."""
    monkeypatch.setattr(resumedialog, 'FULL_MAX_TOKENS', resumedialog.tokens(dialog()))
    screens = iter([dialog(), dialog(cursor=1), dialog(cursor=1)])
    keys = []
    res = resumedialog.answer(lambda: next(screens), keys.append, lambda s: None, pane='%1')
    assert keys == ['2'] and res['answered'] is False


def test_the_answer_is_logged(monkeypatch):
    monkeypatch.setattr(resumedialog, 'FULL_MAX_TOKENS', resumedialog.tokens(dialog()))
    p = Pane()
    res = resumedialog.answer_pane('%445', 'pane-watch', capture=p.screen, sendkey=p.send,
                                   sleep=lambda s: None, pr=833)
    assert res['answered']
    (row,) = eventdb.store().rows("stage='event' AND event='resume-dialog'")
    assert 'answered' in str(row) and resumedialog.FULL in str(row) and '%445' in str(row)


# -- one answer at a time per pane (Codex on PR #485) --------------------------------------------

def test_two_callers_on_one_pane_send_one_answer(monkeypatch):
    """swarm-resume, the relay and the pane watcher can find the same dialog at once. Without the
    pane lock both read the dialog, both send '2', and the second '2' is typed into the resumed
    Claude's input box. With it, the second caller reads the screen after the first answer: no key."""
    import threading
    monkeypatch.setattr(resumedialog, 'FULL_MAX_TOKENS', resumedialog.tokens(dialog()))
    p = Pane()

    def slow_read():
        s = p.screen()
        time.sleep(0.2)  # both callers would read the dialog in this window without the lock
        return s
    out = []
    ts = [threading.Thread(target=lambda: out.append(resumedialog.answer(slow_read, p.send, lambda s: None,
                                                                         pane='%445'))) for _ in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert p.keys == ['2'] and p.typed == ''
    assert sorted(r is None for r in out) == [False, True]


def test_a_held_pane_lock_sends_no_key(monkeypatch):
    p = Pane()
    with resumedialog.pane_lock('%445') as got:
        assert got
        res = resumedialog.answer(p.screen, p.send, lambda s: None, pane='%445', lock_wait=0)
    assert p.keys == [] and res['answered'] is False and 'another answer held' in resumedialog.note(res)
    res = resumedialog.answer(p.screen, p.send, lambda s: None, pane='%999', lock_wait=0)
    assert res['answered']  # the lock is per pane


@pytest.mark.parametrize('entry', ['relay', 'wait_ready'])
def test_every_entry_point_takes_the_pane_lock(monkeypatch, entry):
    """The relay (answer_pane) and wait_ready (swarm-resume, wake) wait for the lock; the pane
    watcher goes through answer_pane too. A held lock: no key from either."""
    monkeypatch.setattr(resumedialog, 'LOCK_WAIT', 0)
    p = Pane()
    with resumedialog.pane_lock('%445'):
        if entry == 'relay':
            res = resumedialog.answer_pane('%445', 'relay', capture=p.screen, sendkey=p.send, sleep=lambda s: None)
            assert res['answered'] is False
        else:
            h = Host(p)
            monkeypatch.setattr(swarm_parking, 'READY_WAIT', 10)
            ok, _ = swarm_parking.wait_ready(h, '%445', 'u1')
            assert not ok
    assert p.keys == []


def test_the_relay_waits_for_the_prompt_when_another_caller_answered(relay_pane, monkeypatch):
    """The relay saw the dialog, but swarm-resume answered it first (answer_pane returns None):
    the relay still waits for the prompt and then sends, once."""
    def other(pane, source, **kw):
        relay_pane.send('2')
        return None
    monkeypatch.setattr(resumedialog, 'answer_pane', other)
    agents.tell_agent('%445', 'Codex found 1 issue')
    assert relay_pane.sent == ['Codex found 1 issue'] and relay_pane.keys == ['2']


# -- the relay: answer the dialog, then the relay goes through ----------------------------------

@pytest.fixture
def relay_pane(monkeypatch):
    p = Pane()
    monkeypatch.setattr(tmux, 'display', lambda t, f: '%445\t/dev/pts/8\t0\tagents\t0\t0')
    monkeypatch.setattr(agents, 'foreground_processes', lambda tty: CLAUDE)
    monkeypatch.setattr(tmux, 'capture_pane', lambda t, escapes=False: p.screen())
    monkeypatch.setattr(tmux, 'run_checked', lambda argv: p.send(argv[-1]))
    typed = []
    monkeypatch.setattr(tmux, 'send_keys_literal', lambda *a, **k: typed.append(a))
    monkeypatch.setattr(tmux, 'send_keys', lambda *a, **k: typed.append(a))
    sent = []
    monkeypatch.setattr(agents.TuiAgent, 'send_text', lambda self, text, enter=True, blank_before=False: sent.append(text) or {})
    p.sent = sent
    return p


def test_the_relay_answers_the_dialog_and_then_goes_through(relay_pane, monkeypatch):
    monkeypatch.setattr(resumedialog, 'FULL_MAX_TOKENS', resumedialog.tokens(dialog()))
    out = agents.tell_agent('%445', 'Codex found 1 issue')
    assert relay_pane.picked == 2 and relay_pane.sent == ['Codex found 1 issue'] and out['agent'] == 'claude'


def test_the_relay_still_refuses_a_dialog_it_cannot_answer(relay_pane, monkeypatch):
    monkeypatch.setattr(resumedialog, 'FULL_MAX_TOKENS', resumedialog.tokens(dialog()))
    relay_pane.send = lambda key: relay_pane.keys.append(key)  # the dialog ignores every key
    with pytest.raises(agents.AgentBlocked, match='on the resume_dialog screen'):
        agents.tell_agent('%445', 'hi')
    assert relay_pane.sent == []


# -- swarm-resume and parking.wake: wait_ready answers it -------------------------------------

class Host:
    def __init__(self, pane):
        self.p, self.t = pane, 0.0

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s

    def pane_alive(self, pane):
        return True

    def agent(self, pane):
        return 'claude', 777

    def screen(self, pane):
        s = self.p.screen()
        return s, s is READY

    def send_key(self, pane, key):
        self.p.send(key)

    def cgroup(self, pid):
        return f'/user.slice/{swarm_parking.SLICE}/u1.scope'


def test_wait_ready_answers_the_dialog_and_reaches_the_prompt(monkeypatch):
    monkeypatch.setattr(resumedialog, 'FULL_MAX_TOKENS', resumedialog.tokens(dialog()))
    p = Pane()
    ok, why = swarm_parking.wait_ready(Host(p), '%364', 'u1')
    assert ok, why
    assert p.picked == 2


# -- the stuck-worker alert names the screen and the key -------------------------------------

def test_menu_note_names_an_unknown_menu_and_its_key():
    screen = (" Pick a model\n\n ❯ 1. Opus\n   2. Sonnet\n\n Enter to confirm · Esc to cancel\n")
    note = agents.menu_note(screen)
    assert "'Pick a model'" in note and '1. Opus' in note and '2. Sonnet' in note and 'Enter picks 1' in note
    assert agents.menu_note(READY) is None


def test_the_stuck_alert_names_the_menu_not_an_empty_prompt():
    menu = agents.menu_note(" Pick a model\n\n ❯ 1. Opus\n   2. Sonnet\n")
    said = f"%445: never reached an empty prompt (the user may be typing); nothing sent; {menu}"
    why = stuck.why_stuck(said, stuck.STUCK_AFTER)
    assert 'Pick a model' in why and 'Enter picks 1' in why and 'never empty' not in why
    blocked = str(agents.AgentBlocked('%445', agents.blocking_screen(dialog(), 'claude')))
    why = stuck.why_stuck(blocked, stuck.STUCK_AFTER)
    assert 'resume_dialog screen' in why and 'press 2' in why
    plain = '%445: never reached an empty prompt (the user may be typing); nothing sent'
    assert 'its prompt was never empty' in stuck.why_stuck(plain, stuck.STUCK_AFTER)


def test_tell_agent_names_the_menu_when_the_prompt_never_empties(monkeypatch):
    menu = " Pick a model\n\n ❯ 1. Opus\n   2. Sonnet\n"
    monkeypatch.setattr(tmux, 'display', lambda t, f: '%445\t/dev/pts/8\t0\tagents\t0\t0')
    monkeypatch.setattr(agents, 'foreground_processes', lambda tty: CLAUDE)
    monkeypatch.setattr(tmux, 'capture_pane', lambda t, escapes=False: menu)
    monkeypatch.setattr(tmux, 'send_keys_literal', lambda *a, **k: None)
    monkeypatch.setattr(tmux, 'send_keys', lambda *a, **k: None)
    monkeypatch.setattr(agents, 'PROBE_SETTLE', 0)
    monkeypatch.setattr(agents, 'PROBE_RECHECK', 0)
    monkeypatch.setattr(agents, 'PROBE_CLEANUP', 0)
    with pytest.raises(agents.AgentNotReady, match="never reached an empty prompt.*Pick a model"):
        agents.tell_agent('%445', 'hi')
