"""tangentswarm #207 (platform #733, 2026-12-05): a relay that cannot reach a worker for about
10 minutes, or a worker on Claude's /exit 'Background work is running' menu, is a stuck
worker. The fill and the revive queue go on, and Michal gets one plain-English alert."""
import pytest

from tangentswarm import agents, board, flow, slots, stuck, tmux

from test_trust import CLAUDE

EXIT_MENU = """\
● Done. I pushed the fix.

──────────────────────────────────────────────────────────────────────
 Background work is running

 1 background shell is still running. Exiting stops it.

 ❯ 1. Exit and stop tasks
   2. Cancel
"""

NOT_READY = '%376: never reached an empty prompt (the user may be typing); nothing sent'
ON_MENU = ("%376: agent is on the exit_menu screen; nothing sent (the worker is stuck on Claude's "
           "/exit menu ('Background work is running'))")


@pytest.fixture
def sent():
    """The alerts stuck.check sends (stall.send's stand-in): no network."""
    out = []

    def send(text, k, pr=None, now=None, kind='stall'):
        out.append(dict(text=text, key=k, pr=pr, kind=kind))
        return True, 'sent to the stall webhook'
    send.out = out
    return send


# -- fix 2: the /exit menu is a stuck worker, not a typing user ------------------------------

def test_the_exit_menu_is_a_blocking_screen_for_claude():
    b = agents.blocking_screen(EXIT_MENU, 'claude')
    assert b['kind'] == 'exit_menu' and 'stuck' in b['hint']


def test_the_exit_menu_quoted_above_a_live_input_box_is_not_a_dialog():
    screen = EXIT_MENU + "\n" + "─" * 40 + "\n❯ \n" + "─" * 40 + "\n"
    assert agents.blocking_screen(screen, 'claude') is None


def test_tell_agent_refuses_the_exit_menu_as_a_blocked_agent(monkeypatch):
    monkeypatch.setattr(tmux, 'display', lambda t, f: '%376\t/dev/pts/8\t0\tagents\t0\t0')
    monkeypatch.setattr(agents, 'foreground_processes', lambda tty: CLAUDE)
    monkeypatch.setattr(tmux, 'capture_pane', lambda t, escapes=False: EXIT_MENU)
    typed = []
    monkeypatch.setattr(tmux, 'send_keys_literal', lambda *a, **k: typed.append(a))
    monkeypatch.setattr(tmux, 'send_keys', lambda *a, **k: typed.append(a))
    with pytest.raises(agents.AgentBlocked, match='on the exit_menu screen') as e:
        agents.tell_agent('%376', 'merge main')
    assert 'may be typing' not in str(e.value) and typed == []  # nothing typed into the menu
    assert stuck.why_stuck(f"not ready: {e.value}", 0)  # stuck at once, no 10 minute wait


# -- fix 1: about 10 minutes of not-ready relays ---------------------------------------------

def test_a_not_ready_relay_is_stuck_only_after_ten_minutes(sent):
    assert stuck.STUCK_AFTER == 600
    assert stuck.check(733, f'not ready: {NOT_READY}', now=1000, send=sent) is None
    assert stuck.check(733, f'not ready: {NOT_READY}', now=1599, send=sent) is None
    assert sent.out == []
    why = stuck.check(733, f'not ready: {NOT_READY}', now=1600, send=sent)
    assert why == 'its Claude did not take a relay for 10 minutes (its prompt was never empty)'
    assert len(sent.out) == 1


def test_a_delivered_relay_stops_the_timer(sent):
    stuck.check(733, f'not ready: {NOT_READY}', now=1000, send=sent)
    assert stuck.check(733, '', now=1500, send=sent) is None and stuck.load() == {}
    assert stuck.check(733, f'not ready: {NOT_READY}', now=1700, send=sent) is None  # a new timer
    assert sent.out == []


def test_other_refusals_are_not_a_stuck_worker():
    s = lambda *a, **k: pytest.fail('no alert')  # noqa: E731
    for said in ('held: the 2 rework slots are in use', 'refused: #7: worktree /x is gone', 'sent'):
        assert stuck.check(7, said, now=0, send=s) is None
        assert stuck.check(7, said, now=10_000, send=s) is None


def test_the_exit_menu_is_stuck_at_once_and_michal_gets_one_plain_alert(sent):
    why = stuck.check(733, f'not ready: {ON_MENU}', now=1000, send=sent)
    assert why.startswith("its Claude is stuck on the /exit menu 'Background work is running'")
    assert stuck.check(733, f'not ready: {ON_MENU}', now=1060, send=sent) == why
    assert len(sent.out) == 1  # once per stuck spell
    a = sent.out[0]
    assert a['pr'] == 733 and a['kind'] == 'stuck' and a['text'].isascii()
    assert a['text'].startswith('The swarm cannot reach the worker of #733: ')
    assert 'in tmux pane %376' in a['text'] and 'the next PR moves on' in a['text']


def test_a_failed_alert_is_sent_again_on_the_next_check():
    calls = []

    def s(text, k, pr=None, now=None, kind='stall'):
        calls.append(k)
        return len(calls) > 1, 'note'
    stuck.check(733, f'not ready: {ON_MENU}', now=1000, send=s)
    stuck.check(733, f'not ready: {ON_MENU}', now=1060, send=s)
    stuck.check(733, f'not ready: {ON_MENU}', now=1120, send=s)
    assert len(calls) == 2 and calls[0] == calls[1]


def test_the_alert_goes_through_the_stall_channel(monkeypatch, tmp_path):
    from tangentswarm import stall
    (tmp_path / 'stall-url').write_text('https://example.invalid/hook')
    monkeypatch.setattr(stall, 'STALL_URL_FILE', tmp_path / 'stall-url')
    posts = []
    from tangentswarm import webhook
    monkeypatch.setattr(webhook, 'post_wake', lambda payload, **k: posts.append(payload) or True)
    assert stuck.check(733, f'not ready: {ON_MENU}', now=1000)
    assert len(posts) == 1 and posts[0]['kind'] == 'stuck' and posts[0]['pr'] == 733
    assert stall._load() == {}  # the Human Review stall key is not touched


# -- the revive queue: a not-ready worker is a refusal, and the queue goes on ----------------

class FakeSP:
    class Refused(Exception):
        pass

    def __init__(self, wt):
        self.wt = wt

    def resolve(self, host, n):
        return f'code-{n}-b', self.wt, 'b7', None

    def flocked(self, *a, **k):
        import contextlib
        return contextlib.nullcontext(True)

    def resume_lock(self, window):
        return 'x'

    def live_pane(self, host, window):
        return {'pane': '%376', 'agent': 'claude'}


class StuckHost:
    def tell(self, pane, text):
        raise agents.AgentBlocked(pane, {'kind': 'exit_menu', 'hint': agents.BLOCKING_HINTS['exit_menu']})


def test_revive_reports_a_not_ready_claude_as_a_refusal(tmp_path):
    out = []
    rc = slots.revive(7, 'merge main', out=out.append, sp=FakeSP(str(tmp_path)), host=StuckHost(), claudes=[])
    assert rc == 1 and out[-1].startswith('not ready: %376: agent is on the exit_menu screen')


def test_revive_still_raises_other_errors(tmp_path):
    class Broken:
        def tell(self, pane, text):
            raise OSError('tmux died')
    with pytest.raises(OSError):
        slots.revive(7, 'x', out=lambda s: None, sp=FakeSP(str(tmp_path)), host=Broken(), claudes=[])


def test_a_stuck_worker_does_not_stop_the_revive_queue(monkeypatch):
    """#733 tried the relay forever: the not-ready error stopped the queue, so the PRs behind
    it waited too. Now it is a refusal, the queue goes on, and the stuck one is named."""
    from tangentswarm import stall
    alerts = []
    monkeypatch.setattr(stall, 'send', lambda text, k, **kw: alerts.append(text) or (True, 'ok'))
    slots.queue_revive(733, 'merge main', branch='b733', now=1)
    slots.queue_revive(742, 'fix ci', branch='b742', now=2)

    def fake(n, text, out=print, **k):
        if n == 733:
            out(f'not ready: {ON_MENU}')
            return 1
        out('sent')
        return 0
    out = []
    assert slots.run_queued(out=out.append, revive_fn=fake) == [742]
    assert any(l.startswith('STUCK_WORKER #733: its Claude is stuck on the /exit menu') for l in out)
    assert list(slots.load()['queued']) == ['733'] and len(alerts) == 1


# -- the fill: a stuck worker's PR goes to In Progress and the fill goes on ------------------

@pytest.fixture
def moved(monkeypatch):
    out = []
    monkeypatch.setattr(board, 'move_card', lambda g, item, col, n=None, repo=None, **k: out.append((n, col)))
    return out


def ready(n):
    return dict(number=n, state='OPEN', draft=False, branch=f'b{n}', head=f'h{n}' * 4, title='t',
                col=board.READY, item=f'I{n}', labels=[], own_labels=[])


@pytest.mark.parametrize('said,stuck_now', [(ON_MENU, True), (NOT_READY, False)])
def test_fix_in_place_moves_a_stuck_workers_card_to_in_progress(monkeypatch, moved, said, stuck_now):
    from tangentswarm import stall
    monkeypatch.setattr(stall, 'send', lambda text, k, **kw: (True, 'ok'))
    monkeypatch.setattr(slots, 'revive', lambda n, text, out=print, **k: out(f'not ready: {said}') or 1)
    f = flow.Flow(out=lambda line: None, g={}, now=lambda: 1000)
    p = ready(733)
    assert f.fix_in_place(p, 'conflict', 'it conflicts with main in a.ts', ['a.ts']) is False
    if not stuck_now:  # a typing user for a moment: the fill waits, the card stays in Ready
        assert moved == [] and '733' in flow.load_fixes() and 733 in f.blocked
        f.now = lambda: 1000 + stuck.STUCK_AFTER
        flow.drop_fix(733)
        f.fix_in_place(p, 'conflict', 'it conflicts with main in a.ts', ['a.ts'])
    assert moved == [(733, board.IN_PROGRESS)] and 733 in f.stuck
    assert '733' not in flow.load_fixes() and 733 not in f.blocked
    q = slots.load()['queued']['733']
    assert q['branch'] == 'b733' and q['relay'].endswith('relay-733-fix.md')  # the relay waits for a Claude
    assert any('STUCK_WORKER' in d for d in f.did)


def test_vn_worker_moves_a_stuck_workers_card_to_in_progress(monkeypatch, moved):
    from tangentswarm import stall
    monkeypatch.setattr(stall, 'send', lambda text, k, **kw: (True, 'ok'))
    monkeypatch.setattr(slots, 'revive', lambda n, text, out=print, **k: out(f'not ready: {ON_MENU}') or 1)
    f = flow.Flow(out=lambda line: None, g={}, now=lambda: 1000)
    p = ready(746)
    rec = dict(head=p['head'], vbranch='b746-v1', files=['a.ts'], relayed='')
    assert f.vn_worker(p, rec) is False
    assert moved == [(746, board.IN_PROGRESS)] and '746' in slots.load()['queued']


def test_ready_label_adds_no_pre_merge_label_after_a_stuck_test_fix(monkeypatch, moved):
    """Codex on PR #226: ready_label -> tip_tests -> fix_in_place (kind tests) moved the card to
    In Progress, then ready_label put pre-merging back. Every later label write of a PR moved
    for a stuck worker only takes labels off, and it blocks nothing."""
    from tangentswarm import stall
    monkeypatch.setattr(stall, 'send', lambda text, k, **kw: (True, 'ok'))
    monkeypatch.setattr(slots, 'revive', lambda n, text, out=print, **k: out(f'not ready: {ON_MENU}') or 1)
    monkeypatch.setattr(flow, 'PREMERGE_TESTS', ['tests'])
    f = flow.Flow(out=lambda line: None, g={}, now=lambda: 1000)
    tip = 't' * 40
    why = "its tests fail after the update onto main (b733-v1): unit"

    def tip_tests(p, t, rec):  # the real _tip_tests on a red tip
        f.fix_in_place(p, 'tests', why, token=t)
        return why
    f._tip_tests = tip_tests
    p = dict(ready(733), own_labels=['merge-ready'])
    flow.LABELS_WRITTEN.clear()
    assert f.ready_label(p, tip) == tip
    assert moved == [(733, board.IN_PROGRESS)]
    assert flow.LABELS_WRITTEN[-1] == (733, 'remove', ['pre-merging'])  # nothing after the move adds it
    assert p['own_labels'] == [] and 733 not in f.blocked
    # the same pass again: no second relay or move, no label, no block
    assert f.fix_in_place(p, 'conflict', 'x') is False
    assert f.vn_worker(p, dict(head=p['head'], vbranch='b733-v1', files=[], relayed='')) is False
    f.set_labels(p, flow.PRE_MERGING)
    assert moved == [(733, board.IN_PROGRESS)] and p['own_labels'] == [] and 733 not in f.blocked
    assert list(slots.load()['queued']) == ['733']


# -- tangentswarm #153 items 2 and 3: one relay kind per pass, and a fix relay that went nowhere --

def test_no_premerge_relay_while_the_head_conflicts_with_main(monkeypatch):
    """tangentswarm #153 item 2 (platform #567, #643): the head itself conflicts with main, so
    only the fix in place goes out. The pre-merge relay waits until the head merges with main
    (clear_main_conflict), then it is sent."""
    sent = []
    monkeypatch.setattr(slots, 'revive', lambda n, text, out=print, **k: sent.append(text) or out('ok') or 0)
    f = flow.Flow(out=lambda line: None, g={}, now=lambda: 1000)
    p = ready(567)
    assert f.fix_in_place(p, 'conflict', 'it conflicts with main in a.ts', ['a.ts']) is True
    assert len(sent) == 1 and flow.load_fixes()['567']['conflict_head'] == p['head']
    rec = dict(head=p['head'], vbranch='b567-premerge', seed='s' * 40, files=['a.ts'], relayed='')
    assert f.vn_worker(p, rec) is False and len(sent) == 1
    assert any('no pre-merge relay' in n for n in f.notes)
    assert flow.clear_main_conflict(567, 'other') is False  # another head: the record stays
    assert flow.clear_main_conflict(567, p['head']) is True
    assert flow.fixing(567)  # the record stays: a later push still stays in Ready
    assert f.vn_worker(p, rec) is True and len(sent) == 2


def test_a_fix_relay_with_no_claude_after_thirty_minutes_is_sent_again(monkeypatch):
    """tangentswarm #153 item 3: the fill waits on a PR whose fix relay went out, but no Claude
    runs in its worktree. After FIX_RELAY_AGAIN the relay goes out again (not "notice already
    sent" for hours); before that, or with a live Claude or a waiting start, it does not."""
    sent, live, now = [], {'v': None}, {'v': 1000}
    monkeypatch.setattr(slots, 'revive', lambda n, text, out=print, **k: sent.append(text) or out('ok') or 0)
    f = flow.Flow(out=lambda line: None, g={'claude_live': lambda branch: live['v']}, now=lambda: now['v'])
    p = ready(567)
    fix = lambda: f.fix_in_place(p, 'conflict', 'it conflicts with main in a.ts', ['a.ts'])  # noqa: E731
    assert fix() is True and len(sent) == 1
    now['v'] = 1000 + flow.FIX_RELAY_AGAIN - 1
    assert fix() is True and len(sent) == 1  # too soon
    now['v'] = 1000 + flow.FIX_RELAY_AGAIN
    live['v'] = 'another Claude is live in the worktree'
    assert fix() is True and len(sent) == 1  # its Claude runs: it has the relay
    live['v'] = None
    slots.start_later(567, 'b567', '/tmp/relay-567-fix.md')
    assert fix() is True and len(sent) == 1  # a start waits with the relay
    slots.unstarted_done(567)
    assert fix() is True and len(sent) == 2  # no Claude, nothing waits: sent again
    assert flow.load_fixes()['567']['relayed_at'] == now['v']
    assert fix() is True and len(sent) == 2  # and the timer starts again
