"""tangentswarm #826 (platform #1227): a PR sent back from Staging is not marked ready again by
the pane watcher, and its worker gets the failure report.

1. A failure report that did not reach the worker (refused, cleared from the input box,
   queued) is not recorded as delivered: the next failure on the same head sends it again.
2. The pane watcher does not hand off a head that the Staging place sent back. A report
   that still waits in the revive queue is delivered; a delivered one leaves the fix to
   the worker.

STATE_MATRIX: the column the card leaves (Staging, Auto Review at entry, Pre-Merge) x the board
(Project 4: tangentcode/platform, Project 6: tangentcode/tangentswarm) x the relay outcome
(sent, waiting). The change reads no feature flag. The pane watcher watches platform worker
panes only (slots.is_platform_worktree), so its rows are Project 4 rows: the card In Progress
or a draft, and the head the place sent back or a newer one."""
import json

import pytest

from tangentswarm import alerts, board, panewatch as PW, slots
from tangentswarm import flow as FL
from tangentswarm import stagingplace as S

H, H2 = 'a' * 40, 'b' * 40
P4, P6 = 'tangentcode/platform', 'tangentcode/tangentswarm'
REASON = f"local tests on {H[:8]} failed: vitest exited 1"

STATE_MATRIX = [(frm, repo, outcome) for frm in (board.STAGING, board.AUTO_REVIEW, board.PRE_MERGE)
                for repo in (P4, P6) for outcome in ('sent', 'waiting')]


class F:
    """The flow.Flow part send_back uses. outcome: what became of each relay (relay_state)."""

    def __init__(self, outcomes=('sent',), boom=False):
        self.did, self.sent, self.moved, self.boom = [], [], [], boom
        self.outcomes = list(outcomes)

    def fail(self, p, reason, relay=None, text=None, send=True):
        if self.boom:
            raise RuntimeError('board write failed')
        self.moved.append((p['number'], p['col']))
        if send:
            self.sent.append((p['number'], text))
            self.relay_state = self.outcomes.pop(0) if len(self.outcomes) > 1 else self.outcomes[0]
        else:
            self.relay_state = 'skipped'
        self.did.append(f"#{p['number']} -> In Progress: {reason}")
        return True


def place(f, repo=P4, now=1000):
    g = {'place_comment': lambda repo, n, head, body: None}
    return S.Place(g, f, out=lambda line: None, now=lambda: now, repo=repo)


def card(n=7, head=H):
    return dict(number=n, head=head, item=f'I{n}', branch=f'b{n}')


# -- 1. the Staging place: record only a delivered report ---------------------------------

@pytest.mark.parametrize('frm,repo,outcome', STATE_MATRIX)
def test_a_report_is_recorded_only_when_it_reached_the_worker(frm, repo, outcome):
    f = F([outcome, 'sent'])
    place(f, repo).send_back(card(), REASON, frm=frm)
    place(f, repo, now=2000).send_back(card(), REASON, frm=frm)
    place(f, repo, now=3000).send_back(card(), REASON, frm=frm)
    # sent: once. waiting: sent again on the next failure, then once it went through, never again
    assert len(f.sent) == (1 if outcome == 'sent' else 2)
    assert f.moved == [(7, frm)] * 3  # the card leaves each time
    assert S.load()['relayed'][f"{repo}#7"]['delivered'] is True
    assert S.sent_back_head(repo, 7) == H


@pytest.mark.parametrize('repo', [P4, P6])
def test_a_report_refused_every_time_is_sent_on_every_failure(repo):
    """Class 3: never 'already got this failure' for a report that never went through."""
    f = F(['waiting'])
    for t in (1000, 2000, 3000):
        place(f, repo, now=t).send_back(card(), REASON)
    assert len(f.sent) == 3 and 'relayed' not in S.load()


def test_a_failed_move_records_no_sent_back_head():
    """Class 3: the head is recorded only after the card moved."""
    with pytest.raises(RuntimeError):
        place(F(boom=True)).send_back(card(), REASON)
    assert S.sent_back_head(P4, 7) is None


def test_the_sent_back_record_is_kept_by_repo_and_pr():
    """Class 4: the same number in the other repo is another PR."""
    place(F(), P4).send_back(card(), REASON)
    place(F(), P6).send_back(card(head=H2), REASON)
    assert S.sent_back_head(P4, 7) == H and S.sent_back_head(P6, 7) == H2
    assert S.sent_back_head(P4, 8) is None


def test_old_sent_back_records_go_after_relay_keep(monkeypatch):
    monkeypatch.setattr(S, 'RELAY_KEEP', 100)
    place(F(), now=1000).send_back(card(), REASON)
    place(F(), now=1050).send_back(card(8), REASON)
    place(F(), now=1120).send_back(card(9), REASON)
    assert set(S.load()['sent_back']) == {f"{P4}#8", f"{P4}#9"}


def queue_staging_relay(n=7, text='Coordinator: old report'):
    slots.queue_revive(n, text, why='refused: the typed text never showed up', branch=f'b{n}',
                       relay=f'/tmp/relay-{n}-staging.md')


def legacy_record(repo=P4, n=7, head=H):
    """A place.json of the older version: a relay record with no 'delivered', no 'sent_back'."""
    S.PATH.write_text(json.dumps({'waiting': {}, 'current': None, 'relayed': {
        f"{repo}#{n}": {'head': head, 'sigs': [S.relay_sig(REASON)], 'at': 1000}}}))


def test_a_legacy_record_of_a_report_that_still_waits_in_the_queue_is_sent_again():
    """Class 3 (legacy state): platform #1227. The old version recorded a refused report; it
    still waits in the revive queue, so its worker never got it."""
    legacy_record()
    queue_staging_relay()
    f = F()
    place(f).send_back(card(), REASON)
    assert len(f.sent) == 1
    assert S.load()['relayed'][f"{P4}#7"]['delivered'] is True


def test_a_legacy_record_with_no_waiting_report_is_still_trusted():
    legacy_record()
    f = F()
    place(f).send_back(card(), REASON)
    assert f.sent == []


def test_a_legacy_record_with_another_relay_queued_is_still_trusted():
    """Only the Staging relay of this PR counts: a queued conflict relay is another report."""
    legacy_record()
    slots.queue_revive(7, 'merge main', relay='/tmp/relay-7-merge-main.md')
    f = F()
    place(f).send_back(card(), REASON)
    assert f.sent == []


def test_a_queued_staging_relay_never_matches_a_pr_of_another_repo():
    """Class 4: the revive queue holds platform workers, keyed by the bare number."""
    legacy_record(repo=P6)
    queue_staging_relay()
    f = F()
    place(f, P6).send_back(card(), REASON)
    assert f.sent == []


def test_a_delivered_record_is_trusted_even_with_a_staging_relay_queued():
    """A report delivered on the head is not sent again: a newer report that waits keeps its place."""
    f = F()
    place(f).send_back(card(), REASON)
    queue_staging_relay(text='a newer report')
    place(f).send_back(card(), REASON)
    assert len(f.sent) == 1 and slots.load()['queued']['7']['text'] == 'a newer report'


def test_sent_back_head_reads_a_legacy_relay_record():
    legacy_record()
    assert S.sent_back_head(P4, 7) == H and S.sent_back_head(P6, 7) is None


@pytest.mark.parametrize('waiting,send,state', [(False, True, 'sent'), (True, True, 'waiting'),
                                                (False, False, 'skipped')])
def test_flow_fail_says_whether_its_claude_got_the_relay(monkeypatch, waiting, send, state):
    from tangentswarm import moves
    f = FL.Flow(dry_run=False, out=lambda line: None, g={})
    monkeypatch.setattr(FL.board, 'move_card', lambda g, item, col, **kw: None)
    monkeypatch.setattr(moves, 'log_move', lambda *a, **kw: None)
    monkeypatch.setattr(FL, 'drop_pull', lambda n: None)
    monkeypatch.setattr(FL.Flow, 'to_worker', lambda self, p, text, path: (waiting, 'said'))
    assert f.fail(dict(card(), col=board.STAGING), REASON, relay='staging', text='T', send=send) is True
    assert f.relay_state == state


def test_flow_fail_that_raises_in_the_relay_is_not_sent(monkeypatch):
    """Class 3: a relay that raised never counts as delivered."""
    f = FL.Flow(dry_run=False, out=lambda line: None, g={})
    f.relay_state = 'sent'  # a value of an earlier PR
    monkeypatch.setattr(FL, 'drop_pull', lambda n: None)

    def boom(self, p, text, path):
        raise RuntimeError('tmux gone')
    monkeypatch.setattr(FL.Flow, 'to_worker', boom)
    with pytest.raises(RuntimeError):
        f.fail(dict(card(), col=board.STAGING), REASON, relay='staging', text='T')
    assert f.relay_state != 'sent'


# -- 2. the pane watcher: no handoff of a sent-back head ----------------------------------

BAR = '\u2500' * 40
IDLE = '\n'.join(['\u25cf Done: pushed a0a0ab4.', BAR, '\u276f ', BAR, '  ? for shortcuts']) + '\n'


@pytest.fixture
def worker(tmp_path, monkeypatch):
    monkeypatch.setattr(slots, 'WORKTREE_PARENT', tmp_path)
    return dict(top=str(tmp_path / 'platform.feat'), branch='feat', head=H, dirty=False, ahead=0, scaffold=False)


def pane(wt):
    return dict(id='%1', window='mn-7-feat', cls='idle', wt=wt, screen=IDLE, path=wt['top'])


PANE_MATRIX = [(col, draft, sent, (('rework' if sent == H else 'handoff')))
               for col, draft in ((board.IN_PROGRESS, True), (board.IN_PROGRESS, False), (board.AUTO_REVIEW, True))
               for sent in (H, H2, None)]


@pytest.mark.parametrize('col,draft,sent,action', PANE_MATRIX)
def test_decide_never_hands_off_a_head_the_place_sent_back(worker, col, draft, sent, action):
    pr = dict(number=7, col=col, draft=draft, head=H, sent_back=sent)
    assert PW.decide(pane(worker), pr)[0][0] == action


def test_decide_still_nudges_a_worker_whose_local_head_is_not_the_pr_head(worker):
    pr = dict(number=7, col=board.IN_PROGRESS, draft=True, head=H, sent_back=H)
    assert PW.decide(pane(dict(worker, head=H2)), pr)[0][0] == 'nudge'


class Rig:
    """A PaneWatch over one idle worker pane of #7. sent_back and redeliver default to the
    real readers (place.json and the revive queue)."""

    def __init__(self, worker, pr, sent_back=None, redeliver=None):
        self.worker = worker
        self.handoffs, self.told, self.wakes, self.incidents = [], [], [], []

        class R:
            returncode, stdout = 0, ''
        kw = {k: v for k, v in (('sent_back', sent_back), ('redeliver', redeliver)) if v is not None}
        self.w = PW.PaneWatch(
            sh=lambda argv, timeout=30: R(),
            panes=lambda: [dict(id='%1', widx='1', window='mn-7-feat', command='claude', path=worker['top'],
                                pane_pid='100')],
            cap=lambda pid: (IDLE, True), facts=lambda path: dict(self.worker),
            is_claude=lambda p: True, reported=lambda n: False, tell=lambda p, t: self.told.append((p, t)),
            handoff=lambda wt, t: self.handoffs.append(wt) or {'done': True, 'state': 'handed', 'log': 'moved'},
            transcript=lambda wt: '/t/s.jsonl', route=lambda *a: 'routed',
            wake=lambda why, key, pr=None, detail=None: self.wakes.append(why),
            incident=lambda key, title, what, **kw: self.incidents.append(title),
            st=alerts.state(), shell_root=lambda pid: True, spawn=lambda fn: {'res': fn() or {}},
            park=lambda pane, n, why: (True, 'parked'), procs=lambda top: [], **kw)
        self.prs = {'feat': pr}

    def run(self, now):
        return self.w.once(self.prs, now)


IP = dict(number=7, col=board.IN_PROGRESS, draft=True, head=H)


def test_the_platform_1227_sequence(worker, monkeypatch):
    """Handoff, the Staging tests fail, the send to the worker is refused, and the pane watcher
    runs while the worker is idle on the same head: no handoff, the report is delivered."""
    # the Staging place sends #7 back; its relay is refused and waits in the revive queue
    f = F(['waiting'])
    place(f).send_back(card(), REASON)
    queue_staging_relay(text=f.sent[0][1])
    assert 'relayed' not in S.load()
    revived = []

    def revive(n, text, out=print, queue=False, **kw):
        revived.append((n, text, queue))
        slots.unqueue(n)  # slots.revive drops the entry once it went through
        out(f"#{n}: Claude already runs; feedback sent")
        return 0
    monkeypatch.setattr(slots, 'revive', revive)
    r = Rig(worker, IP)
    r.run(0)
    out = r.run(60)
    assert r.handoffs == [] and r.incidents == []
    assert revived == [(7, f.sent[0][1], True)] and 'delivered the failure report' in out[0]
    # the report is delivered: later passes leave the fix to the worker
    assert r.run(120) == [] and r.run(180 + PW.REWORK_RETRY) == []
    assert len(revived) == 1 and r.handoffs == []
    assert 'the fix is left to it' in PW.read_report()['panes']['%1']['note']


def test_a_pushed_fix_is_handed_off_as_before(worker):
    """Class 2: a record of an older head never holds a new head back."""
    place(F()).send_back(card(), REASON)
    worker['head'] = H2
    r = Rig(worker, dict(IP, head=H2))
    r.run(0)
    r.run(60)
    assert len(r.handoffs) == 1


def test_the_sent_back_head_is_read_on_each_pass(worker):
    """Class 1: the card sent back between two passes is read on the next pass."""
    heads = [None, None, H]
    r = Rig(worker, IP, sent_back=lambda n: heads.pop(0) if heads else H, redeliver=lambda n: None)
    r.run(0)  # a first capture: nothing
    r.w.handoff = lambda wt, t: r.handoffs.append(wt) or {'done': False, 'why': 'branch lock busy'}
    r.run(60)  # the handoff tries (not done)
    r.run(120)  # sent back now: no handoff
    assert len(r.handoffs) == 1


def test_a_refused_report_is_retried_then_goes_to_swarmbot_once(worker, monkeypatch):
    """Class 6 and 3: a refusal is no delivery; tried every REWORK_RETRY s; swarmbot after HANDOFF_WAIT."""
    monkeypatch.setattr(PW, 'REWORK_RETRY', 100)
    monkeypatch.setattr(PW, 'HANDOFF_WAIT', 250)
    tries = []
    r = Rig(worker, IP, sent_back=lambda n: H,
            redeliver=lambda n: tries.append(n) or (1, 'refused: the typed text never showed up'))
    r.run(0)
    r.run(60)
    r.run(120)  # within REWORK_RETRY: no try
    r.run(160)
    assert len(tries) == 2 and r.wakes == []
    r.run(260)
    r.run(360)  # past HANDOFF_WAIT after the first try: swarmbot once
    assert len(r.wakes) == 1 and '#7' in r.wakes[0] and len(r.incidents) == 1
    r.run(1000)
    assert len(r.wakes) == 1 and r.handoffs == []


def test_a_failed_escalation_is_tried_again(worker, monkeypatch):
    """Class 3: the stuck mark is written only after the wake went through."""
    monkeypatch.setattr(PW, 'REWORK_RETRY', 10)
    monkeypatch.setattr(PW, 'HANDOFF_WAIT', 50)
    r = Rig(worker, IP, sent_back=lambda n: H, redeliver=lambda n: (1, 'refused'))
    calls = []

    def wake(why, key, pr=None, detail=None):
        calls.append(why)
        if len(calls) == 1:
            raise RuntimeError('wake failed')
    r.w.wake = wake
    r.run(0)
    r.run(60)
    r.run(120)  # the escalation raises
    r.run(180)
    r.run(240)
    assert len(calls) == 2


def test_the_real_redeliver_finds_only_the_staging_relay_of_the_pr(worker, monkeypatch):
    revived = []
    monkeypatch.setattr(slots, 'revive', lambda n, text, out=print, queue=False, **kw: revived.append(n) or 0)
    w = PW.PaneWatch()
    assert w.redeliver(7) is None  # nothing waits
    slots.queue_revive(7, 'merge main', relay='/tmp/relay-7-merge-main.md')
    assert w.redeliver(7) is None and revived == []  # another report: not this one
    queue_staging_relay()
    assert w.redeliver(7) == (0, 'rc=0') and revived == [7]


def test_the_revive_queue_skips_an_entry_delivered_since_it_was_read(monkeypatch):
    """Class 1: the pane watcher delivered #7's report (and dropped it) while the cascade's
    queue run worked on #6: the queue run does not send it again."""
    slots.queue_revive(6, 'report six', relay='/tmp/relay-6-staging.md', now=1)
    queue_staging_relay(text='report seven')
    sent = []

    def revive(n, text, out=print, path=None):
        sent.append(n)
        if n == 6:
            slots.unqueue(7)  # the pane watcher delivered #7 meanwhile
        slots.unqueue(n)
        return 0
    assert slots.run_queued(out=lambda line: None, revive_fn=revive) == [6]
    assert sent == [6]


def drop_on_success(log):
    """A slots.revive that sends and, like the real one, drops the entry on success."""
    def revive(n, text, out=print, queue=False, path=None, **kw):
        log.append((n, text))
        slots.unqueue(n)
        return 0
    return revive


def test_the_pane_watcher_skips_a_report_the_queue_run_delivers_now(monkeypatch):
    """Codex on PR #827 (class 1 and 2): the queue run passed its check and revives #7. The
    pane watcher's redelivery in that window sends nothing: one entry, one delivery."""
    queue_staging_relay(text='report seven')
    sent, inner = [], []
    w = PW.PaneWatch()
    monkeypatch.setattr(slots, 'revive', drop_on_success(sent))

    def revive_fn(n, text, out=print, path=None):
        inner.append(w.redeliver(n))  # the pane watcher runs while the queue run holds the claim
        return drop_on_success(sent)(n, text)
    assert slots.run_queued(out=lambda line: None, revive_fn=revive_fn) == [7]
    assert inner == [None] and sent == [(7, 'report seven')]
    assert w.redeliver(7) is None and len(sent) == 1  # dropped: nothing left to send


def test_the_queue_run_skips_a_report_the_pane_watcher_delivers_now(monkeypatch):
    """Codex on PR #827, the other order: the pane watcher revives #7; the cascade's queue run
    in that window skips it, and after it the entry is gone."""
    queue_staging_relay(text='report seven')
    sent, runs = [], []

    def revive(n, text, out=print, queue=False, path=None, **kw):
        runs.append(slots.run_queued(out=lambda line: None, revive_fn=drop_on_success(sent)))
        return drop_on_success(sent)(n, text)
    monkeypatch.setattr(slots, 'revive', revive)
    assert PW.PaneWatch().redeliver(7) == (0, 'rc=0')
    assert runs == [[]] and sent == [(7, 'report seven')]
    assert slots.run_queued(out=lambda line: None, revive_fn=drop_on_success(sent)) == [] and len(sent) == 1


def test_the_delivery_claim_is_released_when_the_send_fails():
    """Class 6: a send that raises gives the claim back; the entry stays for the next try."""
    queue_staging_relay(text='report seven')

    def boom(rec):
        raise RuntimeError('tmux gone')
    with pytest.raises(RuntimeError):
        slots.deliver_queued(7, lambda rec: True, boom)
    assert slots.deliver_queued(7, lambda rec: True, lambda rec: 'sent') == 'sent'
    assert '7' in slots.load()['queued']


def test_the_delivery_claim_is_kept_by_pr():
    """The claim of one PR never holds up the delivery of another."""
    queue_staging_relay(n=8, text='report eight')
    queue_staging_relay(n=7, text='report seven')
    with slots.delivering(7) as got:
        assert got
        assert slots.deliver_queued(8, lambda rec: True, lambda rec: rec['text']) == 'report eight'
        assert slots.deliver_queued(7, lambda rec: True, lambda rec: 'x') is None
