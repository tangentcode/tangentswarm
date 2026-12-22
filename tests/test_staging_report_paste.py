"""tangentswarm #828: a Staging failure report sat unsent in a worker's input box (platform
#1227). The relay was one long line with '❯' characters in its test log, and it wrapped past
the screen's height, so the box's top bar and prompt line were above the screen. The prompt
check then took a '... | ❯' line of the text for a blank prompt. So:

- every later relay typed onto the leftover and failed as "the typed text never showed up";
- the idle park pass took the worker for idle, and its /exit failed the same way, every pass,
  while it held the window's resume lock for EXIT_WAIT s;
- the queued revive lost that lock ("another resume of this window is running").

The tests: the prompt check reads that box as not blank (the park pass skips it, a relay
is refused as "not empty"), the relay's one clear removes the leftover (Ctrl-C after Ctrl-E
Ctrl-U), a refused /exit does not wait under the resume lock, and the whole sequence: the
report is pasted but not sent, the park pass runs on the same pane, the queued revive retries
and delivers it.

Checklist (edgecases.py): 1 failure and rollback: a clear that fails leaves the relay refused,
and the queue keeps it (test_a_clear_that_fails_leaves_the_relay_refused); 2 stale state: the
screen is read again right before the Ctrl-C (clear_input reads it after Ctrl-E Ctrl-U), and a
busy agent or a dialog below the box gets no Ctrl-C; 3 legacy state: the leftover of an older
swarm (the box as it sits on the pane now) is the screen the tests use; 4 concurrent callers:
the park pass no longer holds the resume lock for EXIT_WAIT on a refused /exit.
"""
import contextlib
import subprocess

import pytest

from tangentswarm import agents, parking, slots

BAR = '─' * 80
FOOTER = '  ⏵⏵ auto mode on (shift+tab to cycle) · PR #1227'
# The wrapped middle of the relay as the pane showed it: the box's top bar and its ❯ prompt line
# are above the screen; the ❯ of the quoted test log sit at the end of lines and inside them.
STUCK_TEXT = [
    "  more): ... (reading 'reset') | ❯ paint web/gs/extras/GsVTerm.test.mts:86:12",
    "  | 84| return {vt, ui: div.querySelector('ui-vterm') as UiVTerm, div}} | 85|",
    "  const paint = (ui: UiVTerm) => { | 86|",
    "  ui.buf.reset().fgc('w').bgc('k').cscr() | | ^ | 87| ui.buf.puts('a') | 88|",
    "  ui.buf.bgx(0x0000ff).puts('b').bgc('k') | ❯",
    "  web/gs/extras/GsVTerm.test.mts:99:21 | ⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯[1/2]⎯ | FAIL",
    "  |shared-12| web/gs/extras/GsVTerm.test.mts > gs-vterm bg (#1225) > still",
    "  TypeError: Cannot read properties of null (reading 'reset') | ❯ paint",
    "  web/gs/extras/GsVTerm.test.mts:86:12 | 84| return {vt, ui:",
    "  ui.buf.puts('a') | 88| ui.buf.bgx(0x0000ff).puts('b').bgc('k') | ❯",
    "  web/gs/extras/GsVTerm.test.mts:105:19 | ⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯⎯[2/2]⎯ |",
    "  Test Files 1 failed | 16 passed (17) | Tests 2 failed | 268 passed (270) |",
    "  exit=1 duration=120.2s wait=0.0s exec=120.2s load=2.56 1.71 1.29 | Mem:",
]
STUCK = '\n'.join(STUCK_TEXT + [BAR, FOOTER, '', ''])
BLANK = '\n'.join(['● Done.', '', BAR, '❯ ', BAR, FOOTER])
TYPED = '\n'.join(['● Done.', '', BAR, '❯ Coordinator: #1227 left the Merging place', BAR, FOOTER])
RELAY = "Coordinator: #1227 left the Merging place: local tests on a0a0ab4c failed: ... | ❯ paint x.test.mts"


class Pane:
    """One Claude pane as the keys change it. stuck: the relay's leftover with the box's top
    above the screen; Ctrl-E Ctrl-U leave it there (it is one long wrapped line), one Ctrl-C
    clears it. ctrl_c: whether Ctrl-C clears (False: a clear that fails)."""

    def __init__(self, screen=STUCK, ctrl_c=True):
        self.text, self.keys, self.typed, self.ctrl_c = screen, [], [], ctrl_c
        self.delivered = []

    def capture(self, target):
        return self.text

    def send_literal(self, target, s):
        self.typed.append(s)
        if self.text == BLANK and s.strip():
            self.text = TYPED   # the box now holds what was typed
        # a space probe on the stuck box goes after the leftover: still not blank

    def send_key(self, target, key):
        self.keys.append(key)
        if key == 'C-c' and self.ctrl_c and self.text == STUCK:
            self.text = BLANK
        elif key == 'BSpace' and self.text == TYPED and self.typed and not self.typed[-1].strip():
            self.text = BLANK
        elif key == 'Enter' and self.text == TYPED:
            self.delivered.append(self.typed[-1])
            self.text = BLANK

    def tui(self):
        return agents.ClaudeTui('%1081', capture=self.capture, send_literal=self.send_literal,
                                send_key=self.send_key, sleep=lambda s: None)


# -- the prompt check ----------------------------------------------------------------------------

def test_a_box_whose_top_is_above_the_screen_is_not_blank_for_a_quoted_prompt_glyph():
    """The bug: '... | ❯' at the end of a wrapped line of the relay read as a blank prompt."""
    assert not agents.claude_prompt_blank(STUCK)
    assert not agents.claude_prompt_blank(agents.input_view(STUCK))
    assert not parking.Ops().blank(STUCK)          # so the idle park pass never picks it
    assert agents.claude_prompt_blank(BLANK) and parking.Ops().blank(BLANK)


@pytest.mark.parametrize('line, blank', [
    ('❯ ', True),                 # the prompt in column 0
    ('❯', True),
    ('❯ typed', False),
    ('  x | ❯', False),           # a quoted glyph at the end of a continuation line
    ('  ❯ ', False),              # a wrapped continuation line that starts with a quoted glyph
])
def test_only_a_glyph_in_column_0_is_the_prompt(line, blank):
    """tangentswarm #828: with one bar on screen (the box's top above it), and with two."""
    assert agents.claude_prompt_blank('\n'.join(['  text above', line, BAR, FOOTER])) is blank
    two = '\n'.join(['● x', BAR, '❯ typed text that wraps', '  more', line, BAR, FOOTER])
    assert agents.claude_prompt_blank(two) is False   # the first ❯ line in column 0 is the prompt
    if line.startswith('❯'):
        assert agents.claude_prompt_blank('\n'.join(['● x', BAR, line, BAR, FOOTER])) is blank


def test_the_space_probe_refuses_the_stuck_box():
    pane = Pane()
    assert pane.tui().ensure_prompt_is_empty() is False
    assert pane.keys[-1] == 'BSpace' and pane.text == STUCK   # the probe took its space back


# -- the clear -----------------------------------------------------------------------------------

def test_the_clear_removes_a_leftover_whose_box_top_is_above_the_screen():
    pane = Pane()
    assert pane.tui().clear_leftover() is True
    assert pane.keys == ['C-e', 'C-u', 'C-c'] and pane.text == BLANK


def test_the_clear_of_a_blank_prompt_sends_nothing():
    pane = Pane(BLANK)
    assert pane.tui().clear_leftover() is True and pane.keys == []


@pytest.mark.parametrize('screen', [
    STUCK.replace(FOOTER, '  ✻ Working… (12s · esc to interrupt)\n' + FOOTER),   # busy: Ctrl-C would stop it
    STUCK.replace(FOOTER, ' Do you want to proceed?\n ❯ 1. Yes\n   2. No'),       # a dialog below the box
], ids=['busy', 'dialog'])
def test_the_clear_never_sends_ctrl_c_to_a_busy_agent_or_a_dialog(screen):
    pane = Pane(screen)
    assert pane.tui().clear_leftover() is False
    assert 'C-c' not in pane.keys


def test_the_clear_needs_a_tui_that_clears():
    pane = Pane()
    tui = agents.CodexTui('%1', capture=pane.capture, send_literal=pane.send_literal, send_key=pane.send_key,
                          sleep=lambda s: None)
    assert tui.clear_leftover() is False and pane.keys == []


def test_slots_clear_uses_the_host_tui_clear_and_falls_back_to_the_keys():
    ran = []

    class H:
        def run(self, *a, **k):
            ran.append(a)

    class TuiHost(H):
        def clear_agent_input(self, pane):
            ran.append(('tui', pane))
            return True

    class FailHost(H):
        def clear_agent_input(self, pane):
            raise RuntimeError('no tmux')
    slots.clear_claude_input(TuiHost(), '%9')
    assert ran == [('tui', '%9')]
    ran.clear()
    slots.clear_claude_input(FailHost(), '%9')
    assert ran == [('tmux', 'send-keys', '-t', '%9', 'C-e', 'C-u')]
    ran.clear()
    slots.clear_claude_input(H(), '%9')
    assert ran == [('tmux', 'send-keys', '-t', '%9', 'C-e', 'C-u')]


def test_mainmerge_clear_uses_the_tui_clear_first(monkeypatch):
    from tangentswarm import mainmerge, tmux
    sent = []
    monkeypatch.setattr(tmux, 'send_keys', lambda pane, key, enter=True: sent.append(key))
    pane = Pane()
    mainmerge.clear_pane_input('%1081', tui=pane.tui())
    assert pane.text == BLANK and sent == []
    pane = Pane(ctrl_c=False)
    mainmerge.clear_pane_input('%1081', tui=pane.tui())
    assert sent == ['C-e', 'C-u']   # the TUI clear failed: the old keys


# -- the park pass: a refused /exit does not hold the resume lock --------------------------------

def test_a_refused_exit_does_not_wait_under_the_resume_lock(tmp_path):
    from test_parking import FakeOps, worktree
    ops = FakeOps(cwd=worktree(tmp_path))
    held, slept_held = [], []

    def refuse(pane, text):
        raise agents.AgentNotReady(f"{pane}: never reached an empty prompt (the user may be typing); nothing sent")
    ops.tell = refuse
    sleep = ops.sleep

    def track(s):
        if held:
            slept_held.append(s)
        sleep(s)
    ops.sleep = track

    @contextlib.contextmanager
    def lock(window):
        held.append(window)
        try:
            yield True
        finally:
            held.remove(window)
    ok, note = parking.park('%55', ops=ops, settle=0, lock=lock)
    assert not ok and '/exit was not sent: its prompt is not empty' in note
    assert sum(slept_held) < parking.EXIT_WAIT and not held   # no EXIT_WAIT wait, and the lock is free


def test_a_sent_exit_still_waits_for_claude_to_end(tmp_path):
    """The other path is unchanged: /exit went in, Claude runs on, the park waits EXIT_WAIT."""
    from test_parking import FakeOps, open_lock, worktree
    ops = FakeOps(cwd=worktree(tmp_path), exits=False)
    ok, note = parking.park('%55', ops=ops, settle=0, lock=open_lock)
    assert not ok and 'still runs after' in note and sum(ops.slept) >= parking.EXIT_WAIT


# -- the whole sequence --------------------------------------------------------------------------

@pytest.fixture
def wt(tmp_path):
    w = tmp_path / 'platform.b7'
    subprocess.run(['git', 'init', '-q', '-b', 'b7', str(w)], check=True)
    subprocess.run(['git', '-C', str(w), '-c', 'user.name=t', '-c', 'user.email=t@e', 'commit', '-q',
                    '--allow-empty', '-m', 'x'], check=True)
    return str(w)


class PaneHost:
    """A Host over one modeled Claude pane: tell runs tell_agent's probe and send."""

    def __init__(self, pane):
        self.pane, self.told, self.typed = pane, [], []

    def tell(self, target, text):
        tui = self.pane.tui()
        if not tui.ensure_prompt_is_empty():
            raise agents.AgentNotReady(f"{target}: never reached an empty prompt (the user may be typing); "
                                       "nothing sent")
        tui.send_text(text, blank_before=True)
        self.told.append((target, text))

    def clear_agent_input(self, target):
        return self.pane.tui().clear_leftover()

    def run(self, *a, **k):
        pass

    def type_line(self, pane, line):
        self.typed.append(line)


def _sp(wt):
    from test_slots import FakeSP
    return FakeSP(wt, live={'pane': '%1081', 'agent': 'claude'})


def test_pasted_report_then_park_pass_then_the_queued_revive_delivers_it(wt, monkeypatch):
    """The issue's sequence. 1: the Staging report sits unsent in the box (box top above the
    screen). 2: the idle park pass runs on the same pane: it does not take the worker for idle.
    3: the queued revive retries: the leftover is cleared once and the report is delivered."""
    pane = Pane()
    # 2: the park pass's idle test: an empty input box. The stuck box is not empty.
    assert not parking.Ops().blank(pane.capture('%1081'))
    # 3: the queued revive of the running Claude
    host, out = PaneHost(pane), []
    slots.save({'parked': {}, 'rework': {}})
    rc = slots.revive(7, RELAY, out=out.append, sp=_sp(wt), host=host, claudes=[])
    assert rc == 0, out
    assert host.told == [('%1081', RELAY)] and pane.delivered == [RELAY]
    assert 'C-c' in pane.keys and any('cleared it once; trying again' in line for line in out)
    assert slots.load()['rework']['7']['pane'] == '%1081' and slots.load()['stuck'] == {}


def test_a_clear_that_fails_leaves_the_relay_refused(wt, monkeypatch):
    """Class 3 / checklist 1: the clear fails; nothing is recorded as sent, no rework row, and
    the worker is marked stuck (swarmbot told once) as before (tangentswarm #168)."""
    monkeypatch.setattr(slots, 'stuck_alert', lambda *a, **k: True)
    pane = Pane(ctrl_c=False)
    host, out = PaneHost(pane), []
    slots.save({'parked': {}, 'rework': {}})
    rc = slots.revive(7, RELAY, out=out.append, sp=_sp(wt), host=host, claudes=[])
    assert rc == 1 and host.told == [] and pane.delivered == []
    st = slots.load()
    assert '7' not in st['rework'] and st['stuck']['7']['pane'] == '%1081'
    assert out[-1].startswith('refused: mn-7-b7:')


# -- Codex on PR #829: the busy state is read again after the settle, before the Ctrl-C -----------

SPIN = '✻ Working… (3s · esc to interrupt)'
IDLE_BOX = '\n'.join(['● Done.', '', BAR, '❯ a leftover line', '  and its second line', BAR, FOOTER])
BUSY_BOX = '\n'.join(['● Done.', '', SPIN, '', BAR, '❯ a leftover line', '  and its second line', BAR, FOOTER])
BUSY_STUCK = '\n'.join(STUCK_TEXT[:-1] + [SPIN, BAR, FOOTER, '', ''])


class TurnsBusy(Pane):
    """Idle when read first; the text gets submitted during the settle (after Ctrl-U), so the
    screen read after it shows the agent at work."""

    def __init__(self, idle, busy):
        super().__init__(idle)
        self.busy = busy

    def send_key(self, target, key):
        super().send_key(target, key)
        if key == 'C-u':
            self.text = self.busy


@pytest.mark.parametrize('idle, busy', [(IDLE_BOX, BUSY_BOX), (STUCK, BUSY_STUCK)], ids=['box-last', 'offscreen'])
def test_an_agent_that_turns_busy_during_the_settle_gets_no_ctrl_c(idle, busy):
    """Interleaving (class 1): the busy check before Ctrl-E Ctrl-U is stale after the settle."""
    assert agents.box_is_last(busy) is not None or agents.footer_only(busy)   # the old checks pass
    pane = TurnsBusy(idle, busy)
    assert pane.tui().clear_leftover() is False
    assert pane.keys == ['C-e', 'C-u']


@pytest.mark.parametrize('offscreen, idle, busy', [(False, IDLE_BOX, BUSY_BOX), (True, STUCK, BUSY_STUCK)],
                         ids=['box-last', 'offscreen'])
def test_every_caller_of_clear_input_gets_the_recheck(offscreen, idle, busy):
    """The neighbors: _drop_leftover, _drop_not_typed and parking.Ops.clear_input call
    clear_input directly; the recheck sits there, so they get it too."""
    pane = TurnsBusy(idle, busy)
    assert pane.tui().clear_input(offscreen=offscreen) is False and 'C-c' not in pane.keys
