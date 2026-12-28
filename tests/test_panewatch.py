"""The pane watcher (tangentswarm #40): capture compare, classes, and what it does to a pane."""
import pytest

from tangentswarm import alerts, board, panewatch as PW, slots

BAR = '─' * 40


def screen(body, typed='', busy=False):
    """A Claude screen: the message lines, the input box, the footer."""
    lines = list(body) + ([] if not busy else ['✻ Working… (12s · esc to interrupt)'])
    return '\n'.join(lines + [BAR, '❯ ' + typed, BAR, '  ? for shortcuts']) + '\n'


IDLE = screen(['● Done: pushed abc1234.'])
ASK = screen(['● Should the button be blue or red?'])
MENU = screen(['● Bash(rm -rf build)', 'Do you want to proceed?', '❯ 1. Yes', '  2. No'])
TRUST = screen(['Do you trust the files in this folder?', '❯ 1. Yes, proceed', '  2. No, exit'])


def test_compare_keeps_the_change_time_while_the_screen_is_the_same():
    a = PW.compare(None, {'hash': 'x'}, 100)
    assert a['changed_at'] == 100 and a['unchanged_s'] is None  # a first capture
    b = PW.compare(a, {'hash': 'x'}, 160)
    assert b['changed_at'] == 100 and b['unchanged_s'] == 60
    c = PW.compare(b, {'hash': 'y'}, 220)
    assert c['changed_at'] == 220 and c['unchanged_s'] == 0


@pytest.mark.parametrize('scr,blank,claude,unchanged,cls', [
    (IDLE, True, False, 60, 'shell'),
    (IDLE, True, True, None, 'new'),
    (IDLE, True, True, 0, 'working'),            # the screen moved: a timer runs
    (screen(['● x'], busy=True), True, True, 60, 'working'),
    (screen(['● x'], busy=True), True, True, 900, 'frozen'),
    (TRUST, True, True, 60, 'dialog'),
    (MENU, True, True, 60, 'menu'),
    (ASK, True, True, 60, 'asking'),
    (screen(['● Done.'], typed='relay text'), False, True, 60, 'input'),
    (IDLE, True, True, 60, 'idle'),
])
def test_classify(scr, blank, claude, unchanged, cls):
    assert PW.classify(scr, blank, claude, unchanged, frozen_s=600) == cls


@pytest.fixture
def worker(tmp_path, monkeypatch):
    monkeypatch.setattr(slots, 'WORKTREE_PARENT', tmp_path)
    top = str(tmp_path / 'platform.feat')
    return dict(top=top, branch='feat', head='h' * 40, dirty=False, ahead=0, scaffold=False)


def pane(wt, cls, window='mn-7-feat', screen=IDLE):
    return dict(id='%1', window=window, cls=cls, wt=wt, screen=screen, path=wt['top'])


def test_decide(worker):
    pr = dict(number=7, col=board.AUTO_REVIEW, draft=False, head='h' * 40)
    assert PW.decide(pane(worker, 'working'), pr) == []
    assert PW.decide(pane(worker, 'input'), pr) == [('submit', '')]
    assert PW.decide(pane(worker, 'idle'), pr) == [('exit', 'card in Auto Review')]
    assert PW.decide(pane(worker, 'idle'), None) == [('exit', 'no open PR for this branch')]
    ip = dict(pr, col=board.IN_PROGRESS)
    assert PW.decide(pane(worker, 'idle'), ip) == [('handoff', 'card In Progress')]
    assert PW.decide(pane(dict(worker, dirty=True), 'idle'), ip) == [('nudge', 'uncommitted changes')]
    assert PW.decide(pane(dict(worker, scaffold=True), 'idle'), ip) == []  # waits for its brief
    assert PW.decide(pane(worker, 'asking', screen=ASK), ip)[0][0] == 'ask'
    ni = dict(pr, col=board.NEEDS_INPUT)
    assert PW.decide(pane(worker, 'asking', screen=ASK), ni) == [('exit', 'card in Needs Input')]
    assert PW.decide(pane(dict(worker, dirty=True), 'idle'), ni) == [('exit', 'card in Needs Input')]  # no nudge
    assert PW.decide(pane(worker, 'idle', window='meth-26-auto-coordinator-1'), pr) == []  # never a coordinator


@pytest.mark.parametrize('col', [board.DEFERRED, board.BLOCKED, board.DISCUSS, board.TRIAGE])
def test_decide_parks_a_finished_worker_on_a_held_card(worker, col):
    """tangentswarm #404: a draft in Deferred went to the handoff, which had nothing to do,
    and then to an incident. A clean, pushed head on a held card is handled: park it."""
    held = dict(number=7, col=col, draft=True, head='h' * 40)
    assert PW.decide(pane(worker, 'idle'), held) == [('park', f'card in {col} (held)')]
    assert PW.decide(pane(dict(worker, dirty=True), 'idle'), held) == [('nudge', 'uncommitted changes')]
    assert PW.decide(pane(dict(worker, head='x' * 40), 'idle'), held)[0][0] == 'nudge'  # not the PR head


def sync(fn):
    """A spawn that runs the handoff at once (the thread is tested on its own)."""
    box = {}
    try:
        box['res'] = fn() or {}
    except Exception as e:
        box['res'] = {'done': False, 'why': f'{type(e).__name__}: {e}'}
    return box


class Rig:
    """A PaneWatch over fake panes, with every effect recorded."""

    def __init__(self, worker, screens, pr=None, shell_root=True, transcript='/t/s.jsonl'):
        self.worker, self.screens = worker, screens
        self.transcripts = []
        self.calls, self.told, self.handoffs, self.routes, self.wakes, self.incidents = [], [], [], [], [], []
        self.parks = []
        self.procs = []  # the worker's own processes in its worktree (tangentswarm #479)
        self.slot_runs = []  # test-slot jobs under the pane's process (tangentswarm #909)
        self.results = {}
        self.st = alerts.state()

        class R:
            returncode, stdout = 0, ''
        self.w = PW.PaneWatch(
            sh=lambda argv, timeout=30: self.calls.append(argv) or R(),
            panes=lambda: [dict(id='%1', widx='1', window='mn-7-feat', command='claude', path=worker['top'],
                                pane_pid='100')],
            cap=lambda pid: (self.screens[0], self.screens[1]), facts=lambda path: dict(self.worker),
            is_claude=lambda p: True, reported=lambda n: False, tell=lambda p, t: self.told.append((p, t)),
            handoff=lambda wt, t: self.transcripts.append(t) or self.handoffs.append(wt)
            or self.results.get(len(self.handoffs), {'done': True, 'state': 'handed', 'log': 'moved'}),
            transcript=lambda wt: transcript,
            route=lambda *a: self.routes.append(a) or 'routed',
            wake=lambda why, key, pr=None, detail=None: self.wakes.append((why, detail)),
            incident=lambda key, title, what, **kw: self.incidents.append((key, title, what, kw.get('fix'))),
            st=self.st, shell_root=lambda pid: shell_root, spawn=sync,
            park=lambda pane, n, why: self.parks.append((pane, n, why)) or (True, f'{pane}: parked'),
            procs=lambda top: list(self.procs), slot_runs=lambda p: list(self.slot_runs))
        self.prs = {'feat': pr} if pr else {}

    def run(self, now):
        return self.w.once(self.prs, now)


AR = dict(number=7, col=board.AUTO_REVIEW, draft=False, head='h' * 40)


def test_a_first_capture_does_nothing_and_an_unchanged_idle_pane_is_closed_with_exit(worker):
    r = Rig(worker, (IDLE, True), pr=AR)
    assert r.run(0) == []
    out = r.run(60)
    assert r.told == [('%1', '/exit')] and 'the window stays' in out[0]
    rep = PW.read_report()
    assert rep['panes']['%1']['cls'] == 'idle' and 'pushed abc1234' in rep['panes']['%1']['screen']


def test_exit_is_never_sent_when_claude_is_the_panes_own_process(worker):
    r = Rig(worker, (IDLE, True), pr=AR, shell_root=False)
    r.run(0)
    out = r.run(60)
    assert r.told == [] and 'would close the window' in out[0]


def test_a_changing_screen_is_working_and_left_alone(worker):
    r = Rig(worker, (IDLE, True), pr=AR)
    r.run(0)
    r.screens = (screen(['● Done: pushed abc1234.', '● more']), True)
    assert r.run(60) == [] and r.told == []


def test_a_missed_stop_hook_handoff_runs_once_with_an_incident(worker):
    r = Rig(worker, (IDLE, True), pr=dict(AR, col=board.IN_PROGRESS, draft=True))
    r.run(0)
    r.run(60)
    r.run(120)
    assert r.handoffs == [worker['top']]
    assert len(r.incidents) == 1 and 'Stop hook missed' in r.incidents[0][1]


def test_a_finished_worker_on_a_deferred_card_is_parked_once_with_no_handoff_or_incident(worker):
    """tangentswarm #404: platform #458-#463 (methodology #295-#306)."""
    r = Rig(worker, (IDLE, True), pr=dict(AR, col=board.DEFERRED, draft=True))
    r.run(0)
    out = r.run(60)
    assert r.parks == [('%1', 7, '#7: card in Deferred (held): a clean, pushed head on a held card')]
    assert 'handled, parking the worker' in out[0]
    r.w.file_findings(120)
    assert r.handoffs == [] and r.incidents == [] and r.wakes == [] and r.told == []


def test_a_park_that_failed_is_tried_again_and_a_running_one_is_waited_for(worker):
    """Class 3: nothing is recorded as done before the park worked."""
    r = Rig(worker, (IDLE, True), pr=dict(AR, col=board.BLOCKED, draft=True))
    answers = [(False, '%1: not parked: the screen changed while it settled'), (True, '%1: parked')]
    r.w.park = lambda pane, n, why: r.parks.append(pane) or answers.pop(0)
    r.run(0)
    r.run(60)
    out = r.run(120)
    assert r.parks == ['%1', '%1'] and 'the last park did not park it (%1: not parked' in out[0]
    boxes = []
    r.w.spawn = lambda fn: boxes.append(fn) or {}  # a park that is still running
    r.w.jobs.clear()
    r.run(180)
    assert r.run(240) == [] and len(boxes) == 1 and r.incidents == []


def test_a_card_held_between_the_read_and_the_handoff_is_parked_not_an_incident(worker):
    """tangentswarm #404 (class 1): the card was In Progress at the board read and went to
    Deferred before the handoff ran. The handoff answers 'held': park, no incident."""
    r = Rig(worker, (IDLE, True), pr=dict(AR, col=board.IN_PROGRESS, draft=True))
    r.results = {1: {'done': True, 'state': 'held', 'log': '#7 the card is in Deferred (held): no handoff'}}
    r.run(0)
    out = r.run(60)
    r.prs = {'feat': dict(AR, col=board.DEFERRED, draft=True)}  # the next board read shows the hold
    r.run(120)
    r.w.file_findings(180)
    # one handoff; then the pane (still an idle Claude in this fake) is parked, never filed
    assert r.handoffs == [worker['top']] and r.parks and all(p[0] == '%1' for p in r.parks)
    assert 'the handoff found the card held' in out[0] and 'parking the worker' in out[0]
    assert r.incidents == [] and r.wakes == []


def test_a_held_handoff_runs_again_when_the_card_is_back_in_in_progress_at_the_same_head(worker):
    """Codex on PR #418: the held answer marked the handoff of the head done, so the card back
    in In Progress at the same head never got its handoff."""
    r = Rig(worker, (IDLE, True), pr=dict(AR, col=board.IN_PROGRESS, draft=True))
    r.results = {1: {'done': True, 'state': 'held', 'log': '#7 the card is in Deferred (held): no handoff'}}
    r.run(0)
    r.run(60)
    r.w.jobs.clear()  # the park ended; the card is back in In Progress at the same head
    out = r.run(120)
    assert r.handoffs == [worker['top'], worker['top']] and 'ran the handoff' in out[0]


def test_the_missed_handoff_carries_the_workers_transcript(worker):
    """Codex on PR #52: the Stop hook's question check (partial scope, a pending decision goes
    to Needs Input, never ready) needs the transcript, also on a retry."""
    r = Rig(worker, (IDLE, True), pr=dict(AR, col=board.IN_PROGRESS))
    r.results = {1: {'done': False, 'why': 'x'}}
    r.run(0)
    r.run(60)
    r.run(120)
    assert r.transcripts == ['/t/s.jsonl', '/t/s.jsonl']


def test_no_transcript_means_a_wake_never_a_handoff(worker):
    r = Rig(worker, (IDLE, True), pr=dict(AR, col=board.IN_PROGRESS), transcript=None)
    r.run(0)
    out = r.run(60)
    r.run(120)
    assert r.handoffs == [] and 'no transcript' in out[0]
    assert len(r.wakes) == 1 and 'no transcript was found' in r.wakes[0][0]
    r.w.transcript = lambda wt: '/t/late.jsonl'  # the transcript shows up: the handoff runs
    r.run(180)
    assert r.handoffs == [worker['top']] and r.transcripts == ['/t/late.jsonl']


def test_transcript_of_finds_the_newest_session(tmp_path):
    import os
    wt = '/home/x/ver/repo.feat'
    d = tmp_path / '-home-x-ver-repo-feat'
    d.mkdir()
    (d / 'old.jsonl').write_text('{}')
    (d / 'new.jsonl').write_text('{}')
    os.utime(d / 'old.jsonl', (1, 1))
    assert PW.transcript_of(wt, tmp_path) == str(d / 'new.jsonl')
    assert PW.transcript_of('/home/x/none', tmp_path) is None


def test_unsent_input_is_submitted_once(worker):
    r = Rig(worker, (screen(['● x'], typed='relay'), False), pr=AR)
    r.run(0)
    r.run(60)
    r.run(120)
    assert r.calls.count(['tmux', 'send-keys', '-t', '%1', 'Enter']) == 1


def test_a_pane_that_asks_is_routed_like_needs_input_and_reported(worker):
    r = Rig(worker, (ASK, True), pr=dict(AR, col=board.IN_PROGRESS))
    r.run(0)
    r.run(60)
    r.run(120)
    assert len(r.routes) == 1 and r.routes[0][0] == 7 and 'blue or red' in r.routes[0][1]
    assert r.routes[0][2] == 'mn-7-feat'  # the window agent_report checks against the PR
    assert len(r.incidents) == 1 and 'asked in its pane' in r.incidents[0][1]


def test_a_claude_whose_card_is_in_needs_input_is_closed(worker):
    r = Rig(worker, (ASK, True), pr=dict(AR, col=board.NEEDS_INPUT))
    r.run(0)
    r.run(60)
    assert r.told == [('%1', '/exit')] and r.routes == []


def test_an_agents_own_recent_report_holds_the_watcher_off(worker):
    """tangentswarm #53: the pane capture is the fallback; a reporting agent is left alone."""
    r = Rig(worker, (IDLE, True), pr=dict(AR, col=board.IN_PROGRESS))
    r.w.reported = lambda n: n == 7
    r.run(0)
    assert r.run(60) == [] and r.handoffs == [] and r.told == []
    assert 'reported recently' in PW.read_report()['panes']['%1']['note']
    r.w.reported = lambda n: False
    r.run(120)
    assert r.handoffs == [worker['top']]


def test_a_menu_wakes_swarmbot_with_the_capture_once(worker):
    r = Rig(worker, (MENU, True), pr=AR)
    r.run(0)
    r.run(60)
    r.run(120)
    assert len(r.wakes) == 1 and 'Do you want to proceed' in r.wakes[0][1]['capture']
    assert len(r.incidents) == 1


def test_the_trust_dialog_gets_enter_then_swarmbot_if_it_stays(worker):
    r = Rig(worker, (TRUST, True), pr=AR)
    r.run(0)
    r.run(60)
    assert r.calls.count(['tmux', 'send-keys', '-t', '%1', 'Enter']) == 1 and r.wakes == []
    r.run(120)
    assert len(r.wakes) == 1


def test_a_dirty_idle_worker_is_nudged_once(worker):
    r = Rig(dict(worker, dirty=True, ahead=2), (IDLE, True), pr=AR)
    r.worker = dict(worker, dirty=True, ahead=2)
    r.run(0)
    r.run(60)
    r.run(120)
    assert len(r.told) == 1 and 'needs_input' in r.told[0][1] and '2 unpushed' in r.told[0][1]


def test_dry_run_only_says_what_it_would_do(worker):
    r = Rig(worker, (IDLE, True), pr=AR)
    r.w.dry = True
    r.run(0)
    assert r.run(60) == ['would exit #7 %1 mn-7-feat: card in Auto Review'] and r.told == []


def test_a_failing_action_on_one_pane_does_not_stop_the_pass(worker):
    r = Rig(worker, (IDLE, True), pr=AR)

    def tell(p, t):
        raise RuntimeError('never reached an empty prompt')
    r.w.tell = tell
    r.run(0)
    out = r.run(60)
    assert out == ['%1 mn-7-feat: exit failed: RuntimeError: never reached an empty prompt']
    assert PW.read_report()['panes']['%1']['cls'] == 'idle'  # the report is still written


def test_a_dry_run_writes_no_report_and_no_once_key(worker):
    r = Rig(worker, (screen(['● x'], typed='relay'), False), pr=AR)
    r.w.dry = True
    r.run(0)
    r.run(60)
    assert PW.read_report() == {'at': None, 'panes': {}} and alerts.state().data['done'] == {}


@pytest.mark.parametrize('scr,blank,col,attr', [
    (ASK, True, board.IN_PROGRESS, 'route'),
    (IDLE, True, board.IN_PROGRESS, 'handoff'),
    (screen(['● x'], typed='relay'), False, board.AUTO_REVIEW, 'sh'),
    (MENU, True, board.AUTO_REVIEW, 'wake'),
])
def test_a_failed_action_is_retried_next_pass_not_marked_done(worker, scr, blank, col, attr):
    """Codex on PR #51: the once-key is saved only after the action succeeds."""
    r = Rig(worker, (scr, blank), pr=dict(AR, col=col, draft=False))
    calls = []
    real = getattr(r.w, attr)

    def flaky(*a, **k):
        calls.append(a)
        if len(calls) == 1:
            raise RuntimeError('GitHub 502')
        return real(*a, **k)
    setattr(r.w, attr, flaky)
    r.run(0)
    assert 'RuntimeError: GitHub 502' in r.run(60)[0]
    assert r.run(120) and len(calls) == 2  # retried, and done
    r.run(180)
    assert len(calls) == 2  # then never again


def test_a_failed_tmux_send_keys_is_an_error_not_a_success(worker):
    r = Rig(worker, (screen(['● x'], typed='relay'), False), pr=AR)

    class Bad:
        returncode, stdout, stderr = 1, '', "can't find pane %1"
    r.w.sh = lambda argv, timeout=30: Bad()
    r.run(0)
    assert "can't find pane" in r.run(60)[0]


def test_typed_input_under_an_old_question_is_sent_not_routed(worker):
    """Codex on PR #51: the answer typed under a question must be submitted."""
    assert PW.classify(screen(['● Should the button be blue or red?'], typed='Blue.'), False, True, 60) == 'input'
    r = Rig(worker, (screen(['● Should the button be blue or red?'], typed='Blue.'), False), pr=AR)
    r.run(0)
    r.run(60)
    assert r.calls == [['tmux', 'send-keys', '-t', '%1', 'Enter']] and r.routes == []


def test_a_handoff_that_does_not_finish_is_retried_then_goes_to_swarmbot(worker, monkeypatch):
    """Codex on PR #51: a tried handoff is not a done handoff. tangentswarm #120: it is retried
    each pass, and after HANDOFF_WAIT the board's bot gets it once, with an incident."""
    monkeypatch.setattr(PW, 'HANDOFF_WAIT', 100)
    r = Rig(worker, (IDLE, True), pr=dict(AR, col=board.IN_PROGRESS))
    r.results = {1: {'done': False, 'why': 'GitHub still shows 1234567'}}

    def boom(wt, t):
        r.handoffs.append(wt)
        raise RuntimeError('gh: HTTP 502')
    r.run(0)
    assert 'did not finish (GitHub still shows 1234567): tries again' in r.run(60)[0]
    r.w.handoff = boom
    assert 'RuntimeError: gh: HTTP 502' in r.run(120)[0] and r.wakes == []
    out = r.run(180)
    assert 'did not finish in 1 min' in out[0] and 'woke swarmbot' in out[0]
    assert len(r.handoffs) == 3 and len(r.wakes) == 1 and 'handoff did not finish' in r.wakes[0][0]
    assert len(r.incidents) == 1 and 'could not hand off' in r.incidents[0][1]
    assert r.run(240) == [] and len(r.handoffs) == 3  # once per head


def test_a_dirty_idle_worker_is_nudged_and_told_to_swarmbot_once(worker, monkeypatch):
    """tangentswarm #120: stray files or unpushed commits: not moved; reported once to the bot.
    tangentswarm #479: the bot is told only when the worker is still idle in the same state
    NUDGE_WAIT s after the nudge."""
    monkeypatch.setattr(PW, 'NUDGE_WAIT', 300)
    r = Rig(dict(worker, dirty=True, ahead=2), (IDLE, True), pr=dict(AR, col=board.IN_PROGRESS))
    r.run(0)
    assert 'nudged' in r.run(60)[0] and len(r.told) == 1 and r.wakes == []
    assert r.run(60 + 299) == [] and r.wakes == [] and r.incidents == []
    out = r.run(60 + 300)
    assert r.handoffs == [] and len(r.told) == 1 and 'swarmbot told' in out[0]
    assert len(r.wakes) == 1 and 'uncommitted changes, 2 unpushed commit(s)' in r.wakes[0][0]
    assert len(r.incidents) == 1
    r.run(60 + 600)
    assert len(r.wakes) == 1 and len(r.told) == 1  # once per head and state


def test_a_nudge_that_works_wakes_no_one(worker, monkeypatch):
    """tangentswarm #479 (methodology #333, #334, #344, #345): the worker commits and pushes
    after the nudge, so swarmbot is never woken and no incident is filed."""
    monkeypatch.setattr(PW, 'NUDGE_WAIT', 120)
    r = Rig(dict(worker, dirty=True), (IDLE, True), pr=dict(AR, col=board.IN_PROGRESS))
    r.run(0)
    assert 'nudged' in r.run(60)[0]
    r.worker = dict(worker)  # committed and pushed; the Stop hook handed it off
    r.prs['feat'] = AR
    for t in (120, 180, 60 + 120, 60 + 600):
        r.run(t)
    assert len(r.told) >= 1 and r.told[0][1].startswith('Coordinator: #7:')
    assert r.wakes == [] and r.incidents == []


def test_a_dirty_worker_that_waits_for_its_own_test_run_is_left_alone(worker, monkeypatch):
    """tangentswarm #479: each of the four workers ended its turn while its own test run
    waited for a test slot. While its own processes run in the worktree, no nudge and no wake,
    up to BUSY_WAIT s of an unchanged screen; then the nudge."""
    monkeypatch.setattr(PW, 'BUSY_WAIT', 400)
    r = Rig(dict(worker, ahead=1), (IDLE, True), pr=dict(AR, col=board.IN_PROGRESS))
    r.procs = [(4154130, 'npx vitest run')]
    for t in (0, 60, 120, 399):
        assert r.run(t) == []
    assert r.told == [] and r.wakes == [] and r.incidents == []
    assert 'waits' in PW.read_report()['panes']['%1']['note']
    assert 'nudged' in r.run(400)[0] and len(r.told) == 1 and r.wakes == []


@pytest.mark.parametrize('seen_in', ['the worktree', 'the process tree'])
def test_a_worker_whose_test_slot_job_waits_is_never_nudged(worker, monkeypatch, seen_in):
    """tangentswarm #909: platform #1342 and #1336 were told to push untested work while their job
    waited for the slot. BUSY_WAIT does not end this wait. A job whose command line names "mcp"
    is only in the process tree (workerprocs.leftovers leaves it out)."""
    monkeypatch.setattr(PW, 'BUSY_WAIT', 100)
    monkeypatch.setattr(PW, 'NUDGE_WAIT', 100)
    r = Rig(dict(worker, ahead=2), (IDLE, True), pr=dict(AR, col=board.IN_PROGRESS))
    if seen_in == 'the worktree':
        r.procs = [(4154130, 'python3 /home/memnar/bin/test-slot npx vitest run')]
    else:
        r.slot_runs = [4154130]
    for t in (0, 60, 1000, 100000):
        assert r.run(t) == []
    assert r.told == [] and r.wakes == [] and r.incidents == []
    assert 'test-slot job' in PW.read_report()['panes']['%1']['note']
    r.procs, r.slot_runs = [], []
    assert 'nudged' in r.run(100060)[0] and len(r.told) == 1  # the job ended: the nudge is due


def test_the_nudge_does_not_lead_a_worker_to_write_about_decisions():
    """tangentswarm #909: "If you need a decision from Michal" got "I do not need a decision"."""
    assert 'decision' not in PW.NUDGE and 'test slot is not a question' in PW.NUDGE


def test_the_worker_starts_a_test_run_after_the_nudge_so_no_wake_yet(worker, monkeypatch):
    """tangentswarm #479 (class 1: the state is read again right before the escalation): the
    nudged worker went back to wait for its tests; swarmbot is told only once nothing of its
    own runs and it is still idle in the same state."""
    monkeypatch.setattr(PW, 'NUDGE_WAIT', 100)
    monkeypatch.setattr(PW, 'BUSY_WAIT', 10000)
    r = Rig(dict(worker, dirty=True), (IDLE, True), pr=dict(AR, col=board.IN_PROGRESS))
    r.run(0)
    assert 'nudged' in r.run(60)[0]
    r.procs = [(1665525, 'cargo test')]
    assert r.run(300) == [] and r.wakes == []
    r.procs = []
    assert 'swarmbot told' in r.run(360)[0] and len(r.wakes) == 1 and len(r.told) == 1


def test_a_test_run_past_busy_wait_gets_the_nudge_but_never_the_wake(worker, monkeypatch):
    """Codex on PR #484: BUSY_WAIT bounds only the wait before the nudge. A test run that
    still runs past BUSY_WAIT + NUDGE_WAIT gets the nudge, but swarmbot is woken only once
    no process of the worker's own runs."""
    monkeypatch.setattr(PW, 'BUSY_WAIT', 300)
    monkeypatch.setattr(PW, 'NUDGE_WAIT', 100)
    r = Rig(dict(worker, ahead=1), (IDLE, True), pr=dict(AR, col=board.IN_PROGRESS))
    r.procs = [(4154130, 'npx vitest run')]
    r.run(0)
    assert r.run(299) == [] and r.told == []
    assert 'nudged' in r.run(300)[0] and len(r.told) == 1
    for t in (400, 500, 2000):
        assert r.run(t) == [] and r.wakes == [] and r.incidents == []
    assert 'waits' in PW.read_report()['panes']['%1']['note']
    r.procs = []
    assert 'swarmbot told' in r.run(2060)[0] and len(r.wakes) == 1 and len(r.told) == 1


def test_a_restarted_watcher_waits_a_full_nudge_wait_before_the_wake(worker, monkeypatch):
    """tangentswarm #479: the nudge time is kept in memory; a watcher that starts after the
    nudge was sent (the once-key is on disk) does not nudge again and waits NUDGE_WAIT s."""
    monkeypatch.setattr(PW, 'NUDGE_WAIT', 200)
    r = Rig(dict(worker, dirty=True), (IDLE, True), pr=dict(AR, col=board.IN_PROGRESS))
    r.run(0)
    assert 'nudged' in r.run(60)[0]
    r2 = Rig(dict(worker, dirty=True), (IDLE, True), pr=dict(AR, col=board.IN_PROGRESS))
    r2.run(1000)
    assert r2.run(1060) == [] and r2.run(1060 + 199) == [] and r2.told == [] and r2.wakes == []
    assert 'swarmbot told' in r2.run(1060 + 200)[0] and len(r2.wakes) == 1 and r2.told == []


def test_the_watcher_runs_the_handoff_itself_not_through_the_spool(worker, monkeypatch):
    """tangentswarm #120: "queued the handoff" and nothing drained it. The default hook calls
    worker_mcp.do_handoff in this process; no spool request is written."""
    from tangentswarm import spool, worker_mcp
    monkeypatch.setattr(spool, 'submit', lambda *a, **k: pytest.fail('no spool request'))
    calls = []
    monkeypatch.setattr(worker_mcp, 'do_handoff', lambda wt, transcript=None: calls.append((wt, transcript))
                        or {'done': True, 'state': 'handed', 'log': '#7 head hhhhhhh pushed. Moved.'})
    r = Rig(worker, (IDLE, True), pr=dict(AR, col=board.IN_PROGRESS, draft=True))
    r.w.handoff = PW.PaneWatch._handoff
    r.run(0)
    out = r.run(60)
    assert calls == [(worker['top'], '/t/s.jsonl')]
    assert 'ran the handoff (the Stop hook missed it): #7 head hhhhhhh pushed. Moved.' in out[0]
    assert r.incidents[0][3] == 'The pane watcher ran the handoff itself: #7 head hhhhhhh pushed. Moved.'


def test_spool_peek_reads_an_answer_once(tmp_path):
    from tangentswarm import spool
    assert spool.peek('x', spool=tmp_path) is None
    (tmp_path / 'x.res.json').write_text('{"ok": true}')
    assert spool.peek('x', spool=tmp_path) == {'ok': True} and spool.peek('x', spool=tmp_path) is None


def test_a_slow_handoff_never_blocks_the_watchdog(worker, monkeypatch):
    """Codex on PR #129: the handoff runs in its own thread; the pass goes on while it runs,
    and one that runs past HANDOFF_WAIT goes to swarmbot (no second handoff for the head)."""
    import threading
    monkeypatch.setattr(PW, 'HANDOFF_WAIT', 100)
    gate, started = threading.Event(), threading.Event()

    def slow(wt, t):
        started.set()
        gate.wait(5)
        return {'done': True, 'log': 'moved'}
    r = Rig(worker, (IDLE, True), pr=dict(AR, col=board.IN_PROGRESS))
    r.w.handoff, r.w.spawn = slow, PW.run_in_thread
    r.run(0)
    assert 'running the handoff' in r.run(60)[0] and started.wait(5)
    assert r.run(120) == []  # still running: no second thread, no line
    out = r.run(180)
    assert 'did not finish in 1 min (still running): woke swarmbot' in out[0] and len(r.wakes) == 1
    gate.set()
    assert r.run(240) == [] and r.incidents[0][1].endswith('could not hand off')


def test_a_handoff_that_finishes_on_a_later_pass_is_done_then(worker):
    boxes = []
    r = Rig(worker, (IDLE, True), pr=dict(AR, col=board.IN_PROGRESS))
    r.w.spawn = lambda fn: boxes.append(fn) or {}
    r.run(0)
    assert 'running the handoff' in r.run(60)[0] and len(boxes) == 1
    r.w.jobs[next(iter(r.w.jobs))]['res'] = boxes[0]()
    assert 'ran the handoff (the Stop hook missed it): moved' in r.run(120)[0]
    assert r.run(180) == [] and len(boxes) == 1


@pytest.mark.parametrize('wt_extra,col', [({}, board.IN_PROGRESS), ({'dirty': True}, board.IN_PROGRESS)])
def test_a_failed_escalation_is_retried_not_marked_done(worker, monkeypatch, wt_extra, col):
    """Codex on PR #129: the once-key of a timed-out handoff or a dirty worker is saved only
    after swarmbot was told; a failed wake is tried again next pass (the nudge is not repeated)."""
    monkeypatch.setattr(PW, 'HANDOFF_WAIT', 0)
    monkeypatch.setattr(PW, 'NUDGE_WAIT', 0)
    r = Rig(dict(worker, **wt_extra), (IDLE, True), pr=dict(AR, col=col))
    r.results = {i: {'done': False, 'why': 'GitHub lag'} for i in range(1, 9)}
    real = r.w.wake

    def flaky(*a, **k):
        if not r.wakes and not getattr(flaky, 'failed', False):
            flaky.failed = True
            raise OSError('disk full')
        return real(*a, **k)
    r.w.wake = flaky
    r.run(0)
    t = 60
    if wt_extra:  # tangentswarm #479: the nudge goes first, on its own pass
        assert 'nudged' in r.run(t)[0] and r.wakes == []
        t += 60
    assert 'OSError: disk full' in r.run(t)[0] and r.wakes == []
    out = r.run(t + 60)
    assert len(r.wakes) == 1 and ('woke swarmbot' in out[0] or 'swarmbot told' in out[0])
    assert r.run(t + 120) == [] and len(r.wakes) == 1 and len(r.told) == (1 if wt_extra else 0)


# -- tangentswarm #180: one combined incident per pass, each finding filed once -------------

class Multi:
    """A PaneWatch over three menu panes, with a fake incident filer."""

    def __init__(self, worker, results=None, ids=('%1', '%2', '%3'), st=None):
        self.ids, self.wakes, self.incidents = list(ids), [], []
        self.results = list(results or [])  # the incident hook's answers in order; then a URL

        def incident(key, title, what, **kw):
            self.incidents.append((key, title, what, kw.get('fix')))
            got = self.results.pop(0) if self.results else f'https://github.com/o/r/issues/{len(self.incidents)}'
            if isinstance(got, BaseException):
                raise got
            return got
        self.w = PW.PaneWatch(
            sh=lambda argv, timeout=30: None,
            panes=lambda: [dict(id=i, widx=i[1:], window=f'mn-{i[1:]}-feat', command='claude', path=worker['top'],
                                pane_pid='100') for i in self.ids],
            cap=lambda pid: (MENU.replace('rm -rf build', f'rm -rf build{pid}'), True),
            facts=lambda path: dict(worker), is_claude=lambda p: True, reported=lambda n: False,
            tell=lambda p, t: None, transcript=lambda wt: None, route=lambda *a: 'routed',
            wake=lambda why, key, pr=None, detail=None: self.wakes.append(key), incident=incident,
            st=st or alerts.state(), shell_root=lambda pid: True, spawn=sync)

    def run(self, now):
        return self.w.once({}, now)


def test_several_stuck_panes_in_one_pass_file_one_incident(worker):
    """Methodology #148-#152: five incidents of one pass. Now one, with every finding."""
    m = Multi(worker)
    m.run(0)
    m.run(60)
    assert len(m.wakes) == 3 and len(m.incidents) == 1
    key, title, what, fix = m.incidents[0]
    assert key.startswith('panewatch:') and title.startswith('pane watcher: 3 findings: menu in mn-1-feat')
    assert all(f'menu in mn-{i}-feat' in what for i in '123') and 'build%3' in what
    assert fix == 'Each finding above says what the pane watcher did.'


def test_the_next_pass_never_files_the_same_findings_again(worker):
    m = Multi(worker)
    m.run(0)
    m.run(60)
    m.run(120)
    m.run(180)
    assert len(m.incidents) == 1
    m2 = Multi(worker)  # a restarted watcher (or swarm-watch --once) reads the same state
    m2.run(240)
    m2.run(300)
    assert m2.incidents == []


def test_a_new_finding_in_a_later_pass_is_its_own_incident_with_only_itself(worker):
    m = Multi(worker, ids=('%1', '%2'))
    m.run(0)
    m.run(60)
    m.ids.append('%3')
    m.run(120)
    m.run(180)
    assert len(m.incidents) == 2 and 'build%3' in m.incidents[1][2] and 'build%1' not in m.incidents[1][2]
    assert m.incidents[1][1] == 'menu in mn-3-feat'


@pytest.mark.parametrize('fail', ['capped', 'failed: gh: HTTP 502', 'limited: until 3:00 PM ET',
                                  RuntimeError('boom')])
def test_a_failed_incident_records_no_finding_and_is_retried_with_the_same_key(worker, fail):
    """Class 3: a finding counts as filed only after its incident was filed. The retry keeps the
    incident key, so alerts.incident reuses an issue it opened (tangentswarm #333)."""
    m = Multi(worker, results=[fail], ids=('%1', '%2'))
    m.run(0)
    out = m.run(60)
    assert len(m.incidents) == 1 and 'pane watcher incident not filed' in out[-1]
    assert not m.w.filed('menu:%1:' + PW.screen_hash(MENU.replace('rm -rf build', 'rm -rf build%1')))
    m.ids.append('%3')  # a new finding while the retry waits: not mixed into the tried incident
    m.run(60 + PW.INCIDENT_RETRY - 1)
    assert len(m.incidents) == 1  # waits for the retry time
    m.run(60 + PW.INCIDENT_RETRY)
    assert len(m.incidents) == 2 and m.incidents[1][0] == m.incidents[0][0]
    assert m.incidents[1][2] == m.incidents[0][2] and 'build%3' not in m.incidents[1][2]
    m.run(120 + PW.INCIDENT_RETRY)
    assert len(m.incidents) == 3 and m.incidents[2][1] == 'menu in mn-3-feat'
    m.run(180 + PW.INCIDENT_RETRY)
    assert len(m.incidents) == 3


def test_a_finding_filed_by_another_watcher_meanwhile_is_left_out(worker):
    """Class 1 and 5: the queue is checked against the state file right before the filing. A
    second watcher process that filed the same finding after this one queued it wins."""
    m = Multi(worker, results=['failed: x'], ids=('%1',))
    m.run(0)
    m.run(60)  # queued as a tried incident
    other = Multi(worker, ids=('%2',))
    k1 = 'menu:%1:' + PW.screen_hash(MENU.replace('rm -rf build', 'rm -rf build%1'))
    other.w.st.mark('watch-incident:' + k1)  # the other process filed %1
    with PW.queue_locked() as d:  # and the tried batch was dropped there
        d['tried'] = None
        d['queued'] = [{'key': k1, 'title': 't', 'what': 'w', 'fix': None, 'at': 0}]
        PW.save_queue(d)
    m.ids = []
    m.run(60 + PW.INCIDENT_RETRY)
    assert len(m.incidents) == 1  # nothing new to file: %1 was filed by the other watcher


def test_the_same_finding_twice_in_one_pass_is_listed_once(worker):
    m = Multi(worker, ids=('%1',))
    m.w.finding('k', 'a title', 'what')
    m.w.finding('k', 'a title', 'what')
    m.run(0)
    assert len(m.incidents) == 1 and m.incidents[0][1] == 'a title'


def test_a_dry_pass_files_no_incident(worker):
    m = Multi(worker)
    m.w.dry = True
    m.run(0)
    m.run(60)
    assert m.incidents == [] and m.wakes == []


def test_a_tried_incident_whose_findings_another_watcher_filed_is_dropped(worker):
    """Class 1: the tried batch is checked against the state file right before the retry."""
    m = Multi(worker, results=['failed: x'], ids=('%1',))
    m.run(0)
    m.run(60)
    k1 = 'menu:%1:' + PW.screen_hash(MENU.replace('rm -rf build', 'rm -rf build%1'))
    alerts.state().mark('watch-incident:' + k1)  # another process filed it
    m.run(60 + PW.INCIDENT_RETRY)
    assert len(m.incidents) == 1
    with PW.queue_locked() as d:
        assert d.get('tried') is None and d['queued'] == []


class Crash(BaseException):
    """The watcher process stops (a kill, a restart) in the middle of a call."""


def test_a_watcher_that_stops_during_the_filing_retries_the_same_batch_and_key(worker):
    """Codex on PR #344: the batch and its incident key are saved before the filing. A watcher
    stopped after the issue was opened retries the same batch with the same key, so
    alerts.incident reuses the issue, and no finding of the batch is lost."""
    m = Multi(worker, ids=('%1',))
    m.run(0)
    m.w.finding('old', 'an older finding', 'w', now=0)  # queued by an earlier pass
    m.results = [Crash()]
    with pytest.raises(Crash):
        m.run(60)
    key, _, what, _ = m.incidents[0]
    assert 'build%1' in what and 'an older finding' in what
    m2 = Multi(worker, ids=('%1', '%2'))  # the restarted watcher; a new pane finding meanwhile
    m2.run(120)
    m2.run(180)
    assert m2.incidents[0][0] == key and m2.incidents[0][2] == what  # the same key: the issue is reused
    assert 'build%2' in m2.incidents[1][2] and 'build%1' not in m2.incidents[1][2]


def test_a_finding_is_on_disk_before_the_action_is_marked(worker, monkeypatch):
    """Codex on PR #344: the action's own key is marked, so it never runs again. A finding
    kept only in memory was lost when the watcher stopped before the end of the pass."""
    m = Multi(worker, ids=('%1',))
    real = m.w.mark

    def mark(key):
        if key.startswith('watch-diagnose:'):
            raise Crash()
        real(key)
    m.w.mark = mark
    m.run(0)
    with pytest.raises(Crash):
        m.run(60)
    assert m.incidents == []
    with PW.queue_locked() as d:
        assert [f['title'] for f in d['queued']] == ['menu in mn-1-feat']
    m2 = Multi(worker, ids=())
    m2.run(120)
    assert len(m2.incidents) == 1 and 'build%1' in m2.incidents[0][2]


def test_every_finding_of_an_incident_fits_in_its_body_and_the_rest_wait(worker):
    """Codex on PR #344: a body cut at its limit dropped findings that were still marked filed.
    An incident takes at most INCIDENT_MAX_FINDINGS, each with its key in the body."""
    m = Multi(worker, ids=())
    n = PW.INCIDENT_MAX_FINDINGS * 2 + 5
    for i in range(n):
        m.w.finding(f'k{i}', f'menu in w{i}', 'x' * 3200, fix='woke swarmbot', now=i)
    for t in (0, 60, 120, 180):
        m.run(t)
    assert len(m.incidents) == 3
    keys = []
    for _, _, what, _ in m.incidents:
        assert len(what) <= PW.INCIDENT_BODY_MAX
        keys += [k for k in (f'k{i}' for i in range(n)) if f'Finding key `{k}`.' in what]
    assert sorted(keys) == sorted(f'k{i}' for i in range(n))
    assert all(m.w.filed(f'k{i}') for i in range(n))


def test_a_worker_on_the_resume_dialog_is_answered_in_one_pass(worker, monkeypatch):
    """tangentswarm #476 (methodology #349, #352): Claude's resume dialog is its own class, not
    a generic menu for swarmbot: the next pass answers it (resumedialog) and says what it chose."""
    from tangentswarm import resumedialog
    import test_resumedialog as T
    monkeypatch.setattr(resumedialog, 'KEY_WAIT', 0)
    p = T.Pane()
    r = Rig(worker, (T.dialog(), False), pr=dict(AR, col=board.IN_PROGRESS))
    answered = []

    def resume(pane, n):
        answered.append((pane, n))
        return resumedialog.answer(p.screen, p.send, lambda s: None, pane='%1')
    r.w.resume = resume
    assert r.run(0) == []  # the first capture
    out = r.run(60)
    assert answered == [('%1', 7)] and p.picked in (1, 2) and r.wakes == []
    assert len(out) == 1 and "answered Claude's resume dialog" in out[0]
    assert PW.decide(dict(pane(worker, 'resume')), AR) == [('resume', '')]


def test_a_resume_dialog_that_stays_goes_to_swarmbot(worker, monkeypatch):
    from tangentswarm import resumedialog
    import test_resumedialog as T
    monkeypatch.setattr(resumedialog, 'KEY_WAIT', 0)
    r = Rig(worker, (T.dialog(), False), pr=AR)
    r.w.resume = lambda pane, n: resumedialog.answer(T.dialog, lambda k: None, lambda s: None, pane='%1')
    r.run(0)
    out = r.run(60)
    assert len(r.wakes) == 1 and "tried to answer Claude's resume dialog" in r.wakes[0][0]
    assert out and 'woke swarmbot' in out[0]
