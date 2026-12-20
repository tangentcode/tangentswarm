"""tangentswarm #743: a coordinator message that was pasted into a worker Claude's input box but
never submitted must not block the idle park and every later relay. Fake panes only: no tmux,
no network."""
import threading

import pytest

from tangentswarm import agents, parking
from test_agents import BoxPane, tui
from test_parking import BLANK, IdleOps, worktree

pytestmark = pytest.mark.usefixtures('swarm_made_trees')

COORD = ('Coordinator: #1098 left the Staging place: local tests on 0123abcd failed: '
         'FAILED tests/test_x.py::test_y - AssertionError')
BAR = '─' * 40


# -- 1. the send: a text left in the box is cleared ------------------------------------------------

class ClearPane(BoxPane):
    """BoxPane with Claude's clearing keys. Ctrl-U clears one line (the last); Ctrl-C clears the
    whole box. garbled: after Ctrl-U the box does not read blank until a Ctrl-C redraws it."""

    def __init__(self, garbled=False, deaf=False, **kw):
        super().__init__(**kw)
        self.garbled, self.deaf, self.dirty = garbled, deaf, False

    def key(self, target, k):
        if k in ('C-e', 'C-u', 'C-c'):
            self.sent.append(('key', k))
            if self.deaf or self.dialog:
                return
            if k == 'C-u':
                self.buf = self.buf.rsplit('\n', 1)[0] if '\n' in self.buf else ''
                self.dirty = self.garbled and not self.buf
            elif k == 'C-c':
                self.buf, self.dirty = '', False
            return
        super().key(target, k)

    def raw(self):
        if self.dirty:  # the text is gone, but the screen still shows a part of it
            self.captures += 1
            return f"{BAR}\n❯ \n  FAILED tests/test_x.py\n{BAR}\n  ? for shortcuts\n"
        return super().raw()


def keys(pane):
    return [k for kind, k in pane.sent if kind == 'key' and k != 'Enter']


def test_a_send_that_stays_in_the_box_clears_it_and_a_later_relay_goes_in():
    pane = ClearPane(drop=99)
    t = tui(pane)
    with pytest.raises(agents.SubmitError) as e:
        t.send_text(COORD)
    assert e.value.state == 'pending' and e.value.cleared
    assert 'cleared from the input box' in str(e.value)
    assert pane.buf == '' and keys(pane) == ['C-e', 'C-u']      # no Ctrl-C when Ctrl-U was enough
    assert t.ensure_prompt_is_empty()                            # the next relay is not refused
    pane.drop = 0
    assert t.send_text('Coordinator: #1098 a later relay')['submit_verified']
    assert pane.submitted == ['Coordinator: #1098 a later relay']


def test_a_multiline_leftover_that_ctrl_u_does_not_clear_gets_one_ctrl_c():
    pane = ClearPane(drop=99, garbled=True)
    with pytest.raises(agents.SubmitError) as e:
        tui(pane).send_text(COORD + '\nE   assert 1 == 2\nE   more log')
    assert e.value.cleared and pane.buf == ''
    assert keys(pane) == ['C-e', 'C-u', 'C-c']                   # exactly one Ctrl-C: two would exit


def test_a_leftover_that_cannot_be_cleared_is_reported_not_hidden():
    pane = ClearPane(drop=99, deaf=True)
    with pytest.raises(agents.SubmitError) as e:
        tui(pane).send_text(COORD)
    assert not e.value.cleared and 'could not be cleared' in str(e.value)
    assert pane.buf.startswith('Coordinator:')


def test_a_dialog_after_enter_never_gets_the_clearing_keys():
    """'unconfirmed': the box did not come back as typed (a dialog opened). Ctrl-C would answer
    the dialog, so nothing is cleared."""
    pane = ClearPane(dialog_on_enter=True)
    with pytest.raises(agents.SubmitError) as e:
        tui(pane).send_text(COORD)
    assert e.value.state == 'unconfirmed' and not e.value.cleared and keys(pane) == []


def test_a_text_that_never_showed_is_not_cleared():
    pane = ClearPane(eat_typing=True)
    with pytest.raises(agents.SubmitError) as e:
        tui(pane).send_text(COORD)
    assert e.value.state == 'not_typed' and keys(pane) == []


def test_clear_input_sends_no_ctrl_c_when_no_box_is_on_screen():
    pane = ClearPane(garbled=True)
    pane.dialog = True                                           # a dialog in place of the box
    assert not tui(pane).clear_input()
    assert 'C-c' not in keys(pane)


def test_other_tuis_are_not_cleared():
    pane = ClearPane(style='codex', drop=99)
    with pytest.raises(agents.SubmitError) as e:
        tui(pane, 'codex').send_text(COORD)
    assert not e.value.cleared and keys(pane) == []


# -- 2. the idle park: a stale coordinator paste is cleared, saved, and the Claude parked ----------

def paste_hist(text=COORD, below=''):
    """The whole pane: the transcript, then the input box with an unsubmitted paste of text
    (long, so the box's top line scrolled above the screen), then Claude's footer."""
    log = '\n'.join(f'  E   log line {i}' for i in range(60))
    return (f"⏺ Done. MERGE-READY abc\n\n{BAR}\n❯ {text}\n{log}\n{BAR}\n  ? for shortcuts\n{below}")


class PasteOps(IdleOps):
    """One worker pane whose input box holds an unsubmitted paste, the box above the screen."""

    def __init__(self, panes, hist=None, clears=True, **kw):
        super().__init__(panes, **kw)
        self.hist = hist or paste_hist()
        self.screen = '\n'.join(self.hist.split('\n')[-20:])     # the visible screen: log lines only
        self.clears, self.cleared = clears, 0

    def clear_input(self, pane):
        self.cleared += 1
        if self.clears:
            self.screen = self.hist = BLANK
        return self.clears


def run_pass(ops, now, **kw):
    out, parked = [], []
    done = parking.idle_pass(ops=ops, now=now, out=out.append, sample=0, hz=100, excludes=[],
                             park_fn=lambda pane, **k: parked.append(pane) or (True, f'{pane} parked'), **kw)
    return done, parked, out


def test_the_box_is_found_above_the_screen_and_only_for_a_coordinator_text():
    ops = PasteOps([])
    assert '❯' not in ops.screen and not ops.blank(ops.screen)
    assert parking.stale_paste(ops, '%55').startswith('Coordinator: #1098')
    ops.hist = paste_hist('fix the tests please')                # a person's typed text: kept
    assert parking.stale_paste(ops, '%55') is None
    ops.hist = paste_hist(below='\n'.join(['Do you want to proceed?', '❯ 1. Yes', '  2. No'] * 4))
    assert parking.stale_paste(ops, '%55') is None               # the box is not the last thing


def test_the_idle_pass_clears_a_stale_coordinator_paste_saves_it_and_parks(tmp_path, monkeypatch):
    monkeypatch.setattr(parking, 'STALE_PASTE_IDLE', 1200)
    now = 1_800_000_000
    ops = PasteOps([('agents', 'swarm-1098-x', '%55', now - parking.STALE_PASTE_IDLE - 60)],
                   cwd=worktree(tmp_path))
    done, parked, out = run_pass(ops, now, min_idle=600)
    assert ops.cleared == 1 and done == parked == ['%55']
    saved = list(parking.CLEARED_PASTES.iterdir())
    assert len(saved) == 1 and COORD in saved[0].read_text()
    assert any(l.startswith('cleared %55') and 'Coordinator: #1098' in l for l in out)
    assert ops.blank(ops.raw('%55'))                             # the next relay finds an empty prompt


def test_a_paste_younger_than_the_stale_limit_is_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(parking, 'STALE_PASTE_IDLE', 1200)
    now = 1_800_000_000
    ops = PasteOps([('agents', 'swarm-1098-x', '%55', now - 700)], cwd=worktree(tmp_path))
    reads = []
    ops.history = lambda pane: reads.append(pane) or ops.hist
    done, parked, out = run_pass(ops, now, min_idle=600)
    assert done == [] and ops.cleared == 0 and reads == []      # no scrollback read before the limit
    assert any(parking.INPUT_NOT_EMPTY in l and '%55' in l for l in out)


def test_typed_text_that_is_not_a_coordinator_paste_still_keeps_the_claude(tmp_path, monkeypatch):
    monkeypatch.setattr(parking, 'STALE_PASTE_IDLE', 60)
    now = 1_800_000_000
    ops = PasteOps([('agents', 'swarm-1098-x', '%55', now - 7200)], hist=paste_hist('my own typed note'),
                   cwd=worktree(tmp_path))
    done, _, out = run_pass(ops, now, min_idle=60)
    assert done == [] and ops.cleared == 0 and any(parking.INPUT_NOT_EMPTY in l for l in out)


def test_a_failed_clear_records_no_success_and_keeps_the_claude(tmp_path, monkeypatch):
    monkeypatch.setattr(parking, 'STALE_PASTE_IDLE', 60)
    now = 1_800_000_000
    ops = PasteOps([('agents', 'swarm-1098-x', '%55', now - 7200)], clears=False, cwd=worktree(tmp_path))
    done, parked, out = run_pass(ops, now, min_idle=60)
    assert ops.cleared == 1 and done == parked == []
    assert not parking.CLEARED_PASTES.exists() or not list(parking.CLEARED_PASTES.iterdir())
    assert any('could not be cleared' in l for l in out) and not any(l.startswith('cleared') for l in out)
    # the next pass tries again
    ops.clears = True
    done, _, _ = run_pass(ops, now + 60, min_idle=60)
    assert done == ['%55'] and ops.cleared == 2


def test_a_paste_that_changed_before_the_clear_is_not_cleared(tmp_path, monkeypatch):
    """The pane is read again under the pane lock, right before the keys: a box that changed
    (someone typed, a new relay) is left alone."""
    monkeypatch.setattr(parking, 'STALE_PASTE_IDLE', 60)
    now = 1_800_000_000
    ops = PasteOps([('agents', 'swarm-1098-x', '%55', now - 7200)], cwd=worktree(tmp_path))
    first = ops.hist
    reads = []

    def history(pane):
        reads.append(pane)
        return first if len(reads) == 1 else paste_hist(COORD + ' and a newer line')
    ops.history = history
    done, _, out = run_pass(ops, now, min_idle=60)
    assert ops.cleared == 0 and done == [] and any('the input box changed' in l for l in out)


def test_a_pane_held_by_a_relay_is_not_cleared(tmp_path, monkeypatch):
    monkeypatch.setattr(parking, 'STALE_PASTE_IDLE', 60)
    now = 1_800_000_000
    ops = PasteOps([('agents', 'swarm-1098-x', '%55', now - 7200)], cwd=worktree(tmp_path))
    got, release = threading.Event(), threading.Event()

    def relay():
        with parking.hold('%55'):
            got.set()
            release.wait(10)
    th = threading.Thread(target=relay)
    th.start()
    try:
        got.wait(10)
        done, _, out = run_pass(ops, now, min_idle=60)
    finally:
        release.set()
        th.join()
    assert ops.cleared == 0 and done == [] and any('holds the pane' in l for l in out)


def test_a_dry_run_clears_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(parking, 'STALE_PASTE_IDLE', 60)
    now = 1_800_000_000
    ops = PasteOps([('agents', 'swarm-1098-x', '%55', now - 7200)], cwd=worktree(tmp_path))
    _, _, out = run_pass(ops, now, min_idle=60, dry=True)
    assert ops.cleared == 0 and any('would clear' in l for l in out)


def test_the_fast_pass_waits_for_the_stale_limit_not_its_few_seconds(tmp_path, monkeypatch):
    monkeypatch.setattr(parking, 'STALE_PASTE_IDLE', parking.FAST_IDLE + 1200)
    now = 1_800_000_000
    ops = PasteOps([('agents', 'swarm-1098-x', '%55', now - parking.FAST_IDLE - 5)], cwd=worktree(tmp_path))
    out, parked = [], []
    parking.fast_pass(ops=ops, now=now, out=out.append, sample=0, hz=100, excludes=[], verbose=True,
                      park_fn=lambda pane, **k: parked.append(pane) or (True, 'x'))
    assert ops.cleared == 0 and parked == []


# -- Codex on PR #747: a dialog below the box never gets the clearing keys ----------------------------

DIALOG = 'Do you want to proceed?\n❯ 1. Yes\n  2. No\n'


def test_a_short_dialog_below_a_coordinator_box_is_not_a_stale_paste():
    """Codex's case: an old Coordinator box, then a short approval dialog with no bar of its own,
    close to the end of the pane. The box is not the last thing, so nothing is cleared."""
    ops = PasteOps([])
    ops.hist = paste_hist(below=DIALOG)
    assert parking.stale_paste(ops, '%55') is None
    for below in ('Proceed?\n  1. Yes\n  2. No\n', '  Esc to cancel\n', '› 1. Yes\n'):
        ops.hist = paste_hist(below=below)
        assert parking.stale_paste(ops, '%55') is None, below
    ops.hist = paste_hist(below='  ⏵⏵ accept edits on (shift+tab to cycle)\n  1 shell\n')
    assert parking.stale_paste(ops, '%55').startswith('Coordinator:')   # a footer is fine


def test_a_box_that_does_not_end_at_the_lowest_bar_is_not_last():
    screen = f"{BAR}\n❯ {COORD}\n{BAR}\n  ? for shortcuts\n{BAR}\n Pick one\n"
    assert agents.box_is_last(screen) is None
    assert agents.box_is_last(f"{BAR}\n❯ {COORD}\n{BAR}\n  ? for shortcuts\n")[2] == COORD


def test_the_idle_pass_sends_no_keys_to_a_dialog_below_the_box(tmp_path, monkeypatch):
    monkeypatch.setattr(parking, 'STALE_PASTE_IDLE', 60)
    now = 1_800_000_000
    ops = PasteOps([('agents', 'swarm-1098-x', '%55', now - 7200)], hist=paste_hist(below=DIALOG),
                   cwd=worktree(tmp_path))
    done, parked, out = run_pass(ops, now, min_idle=60)
    assert ops.cleared == 0 and done == parked == [] and any(parking.INPUT_NOT_EMPTY in l for l in out)


class DialogBelowPane(ClearPane):
    """The box keeps the text (Enter is lost) and a dialog shows below the box's footer."""

    def raw(self):
        return super().raw() + DIALOG


def test_a_send_with_a_dialog_below_the_box_sends_no_clearing_keys():
    pane = DialogBelowPane(drop=99)
    with pytest.raises(agents.SubmitError) as e:
        tui(pane).send_text(COORD)
    assert not e.value.cleared and keys(pane) == []


def test_clear_input_offscreen_sends_no_ctrl_c_with_a_dialog_below():
    pane = DialogBelowPane(garbled=True)
    pane.buf = COORD + '\nmore'
    assert not tui(pane).clear_input(offscreen=True)
    assert 'C-c' not in keys(pane)
