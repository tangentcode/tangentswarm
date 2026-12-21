"""Agent status reports (tangentswarm #53): report_status over swarm-agent's MCP HTTP server,
the events DB rows, and the daemon's actions (done, needs-input, blocked)."""
import json

import pytest

from tangentswarm import agent_mcp_server as S
from tangentswarm import agent_report as R
from tangentswarm import board, eventdb, launcher, slots, spool, stophook
from test_agent_mcp_server import AGENT_KEY, AgentMcp, AgentServer, key_file

HEAD = 'a' * 40
WT = '/home/x/ver/platform.feat'


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    for var in (S.ENV_KEY, S.ENV_KEY_FILE, S.ENV_PUBLIC_URL):
        monkeypatch.delenv(var, raising=False)
    S.IDENTITIES.clear()
    S.REPORTERS.clear()
    yield
    S.IDENTITIES.clear()
    S.REPORTERS.clear()
    S.API_KEY_MODE = False


def rows():
    return eventdb.store().rows("event='agent-report'")


def requests():
    return [json.loads(p.read_text()) for p in sorted(spool.SPOOL.glob('*.req.json'))]


# -- the report itself ---------------------------------------------------------------------

def test_check_normalizes_and_refuses():
    assert R.check('Needs Input', '#12', 'mn-12-feat', question='Which port?') == dict(
        state='needs-input', pr=12, window='mn-12-feat', message='', question='Which port?')
    assert R.check('blocker', 12, 'w', message='no creds')['state'] == 'blocked'
    assert R.check('done', 12, 'w')['state'] == 'done'
    for args, why in ((('finished', 12, 'w'), 'state must be'), (('done', 'x', 'w'), 'PR number'),
                      (('done', 0, 'w'), 'PR number'), (('done', 12, 'bad window; rm'), 'window'),
                      (('needs-input', 12, 'w'), 'question'), (('blocked', 12, 'w'), 'reason')):
        with pytest.raises(R.ReportError, match=why):
            R.check(*args)


# -- over MCP HTTP -------------------------------------------------------------------------

def test_reports_over_http_go_to_the_events_db_and_the_spool(tmp_path):
    with AgentServer({'api_key_file': str(key_file(tmp_path))}) as srv:
        m = AgentMcp(srv, AGENT_KEY, headers={'X-Swarm-Agent': 'mn-12-feat'})
        assert m.initialize()[0] == 200
        done = m.tool('report_status', state='done', pr=12, window='mn-12-feat')
        assert done['ok'] and done['state'] == 'done' and 'end your turn' in done['next']
        q = m.tool('report_status', state='needs-input', pr=12, window='mn-12-feat', question='Port 80 or 8080?')
        assert q['ok'] and 'Needs Input' in q['next']
        b = m.tool('report_status', state='blocked', pr=12, window='mn-12-feat', message='staging is down')
        assert b['ok']
        w = m.tool('report_status', state='working', pr=12, window='mn-12-feat', message='tests next')
        assert w['ok'] and 'queued' not in w
        with pytest.raises(RuntimeError, match='question'):
            m.tool('report_status', state='needs-input', pr=12, window='mn-12-feat')

    got = rows()
    assert [(r['pr'], json.loads(r['decisions']) or [r.get('action')]) for r in got] == [
        (12, ['done']), (12, ['needs-input']), (12, ['blocked']), (12, ['working'])]
    assert 'Port 80 or 8080?' in got[1]['notes'] and 'staging is down' in got[2]['notes']
    reqs = requests()
    assert [(r['op'], r['state'], r['pr'], r['window']) for r in reqs] == [
        ('report', 'done', 12, 'mn-12-feat'), ('report', 'needs-input', 12, 'mn-12-feat'),
        ('report', 'blocked', 12, 'mn-12-feat')]
    assert reqs[1]['question'] == 'Port 80 or 8080?'
    assert reqs[0]['agent'] == 'mn-12-feat' and reqs[0]['principal'] == 'apikey'
    assert reqs[0]['event'] == got[0]['id']


def test_a_session_reports_for_one_pr_and_window_only(tmp_path):
    with AgentServer({'api_key_file': str(key_file(tmp_path))}) as srv:
        m = AgentMcp(srv, AGENT_KEY)
        assert m.initialize()[0] == 200
        m.tool('report_status', state='working', pr=12, window='mn-12-feat', message='x')
        with pytest.raises(RuntimeError, match="registered as '12@mn-12-feat'"):
            m.tool('report_status', state='done', pr=13, window='mn-13-other')
        with pytest.raises(RuntimeError, match="registered as '12@mn-12-feat'"):
            m.tool('report_status', state='done', pr=12, window='mn-99-spoof')
        other = AgentMcp(srv, AGENT_KEY)
        assert other.initialize()[0] == 200
        assert other.tool('report_status', state='working', pr=13, window='mn-13-other', message='y')['ok']
    assert [r['pr'] for r in rows()] == [12, 13]


def test_a_failed_queue_still_logs_and_says_so():
    def boom(*a, **k):
        raise OSError('disk full')
    res = R.accept('done', 12, 'w', submit=boom)
    assert not res['ok'] and 'disk full' in res['error']
    assert [r['error'] for r in rows()] == [None, 'OSError: disk full']


# -- the daemon's actions ------------------------------------------------------------------

class Fake:
    """The daemon's outside world: one PR #12 on branch feat in window mn-12-feat."""

    def __init__(self, monkeypatch, tmp_path, col=board.IN_PROGRESS, issues=(7,), statuses=('busy', 'idle'),
                 pushed=('feat', HEAD), park_why=(), pr=None, merges=True):
        self.moves, self.sh, self.told, self.parked, self.exited, self.handoffs = [], [], [], [], [], []
        self.move_prs = []
        self.pr = pr if pr is not None else dict(title='Badge colors', body='Fixes #7\n\nThe badge gets new colors.', mergeable='MERGEABLE',
                                                closingIssuesReferences={'nodes': [{'number': 7, 'title': 'Old badge'}]})
        self.statuses, self.park_why = list(statuses), list(park_why)
        self.slots_path = tmp_path / 'slots.json'
        self.col = col
        monkeypatch.setattr(stophook, 'find_pr', lambda g, b, **k: (12, 'ITEM12', self.col, False, list(issues)))
        monkeypatch.setattr(stophook, 'move_card', self.move)
        self.reporter = R.Reporter(
            g={'gql': lambda q, **v: {'repository': {'pullRequest': self.pr}}}, sh=self.sh.append,
            merges=lambda wt, head: merges, resolve=lambda pr: ('mn-12-feat', WT, 'feat'),
            running=self.running, handoff=lambda wt: self.handoffs.append(wt) or '#12 handed off',
            park=lambda c, out: self.parked.append(c['pane']) or (self.park_why.pop(0) if self.park_why else None),
            exit_claude=lambda c, out: self.exited.append(c['pane']), tell=lambda n, t: self.told.append(t),
            pushed_head=lambda wt: pushed, sleep=lambda s: None, slots_path=self.slots_path,
            lock=self.lock, owner=self.owner)
        self.owned = []  # tangentswarm #168: the reports to the board's owning bot (swarmbot)
        self.lock_free = True

    def owner(self, text, key, pr=None):
        """alerts.alert: once per key."""
        if key in [k for k, _ in self.owned]:
            return False
        self.owned.append((key, text))
        return True

    def lock(self, window):
        import contextlib
        return contextlib.nullcontext(self.lock_free)

    def move(self, g, item, c, sh, *, n):
        self.moves.append((item, c))
        self.move_prs.append(n)
        self.col = c

    def running(self):
        st = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
        return [dict(pid=1, session='sess-1234', cwd=WT, pane='%5', status=st, branch='feat')]

    def run(self, state, **kw):
        return R.execute(dict(op='report', state=state, pr=12, window='mn-12-feat', event=1, **kw),
                         reporter=self.reporter)


def test_done_hands_off_then_exits_the_idle_claude_keeping_the_window(monkeypatch, tmp_path):
    f = Fake(monkeypatch, tmp_path, statuses=('busy', 'busy', 'idle'), park_why=["busy (shows 'esc to interrupt')"])
    res = f.run('done')
    assert res['ok'] and f.handoffs == [WT]
    assert f.parked == ['%5', '%5']  # busy at first: tried again until /exit went through
    assert any('closed the Claude with /exit; window mn-12-feat stays' in l for l in res['lines'])
    rec = slots.load(f.slots_path)['parked']['12']
    assert rec['session'] == 'sess-1234' and rec['window'] == 'mn-12-feat' and rec['reason'] == 'done'
    handled = rows()[-1]
    assert 'done handled' in (handled.get('action') or '') + handled['decisions']
    assert '#12 handed off' in handled['notes']


def test_done_with_unpushed_work_is_refused_and_the_claude_keeps_running(monkeypatch, tmp_path):
    f = Fake(monkeypatch, tmp_path, pushed=('feat', 'uncommitted changes'))
    res = f.run('done')
    assert res['ok'] and f.handoffs == [] and f.parked == []
    assert f.told and 'uncommitted changes' in f.told[0] and "report_status(state='done')" in f.told[0]


def test_needs_input_posts_the_question_moves_the_card_and_closes_the_claude(monkeypatch, tmp_path):
    f = Fake(monkeypatch, tmp_path, pushed=('feat', 'uncommitted changes'))
    res = f.run('needs-input', question='Port 80 or 8080?')
    assert res['ok']
    assert f.moves == [('ITEM12', board.NEEDS_INPUT)]
    assert f.move_prs == [12]  # Codex on PR #240: the move row names the PR, so swarm-agents report counts it
    issue, pr = f.sh  # tangentswarm #156: on the issue and on the PR (the card Michal opens)
    assert issue[:4] == ['gh', 'issue', 'comment', '7'] and pr[:4] == ['gh', 'pr', 'comment', '12']
    body = issue[issue.index('--body') + 1]
    assert pr[-1] == body and stophook.QUESTION_MARK in body and '> Port 80 or 8080?' in body
    assert f.exited == ['%5'] and f.parked == []  # not strict: a dirty worktree may be closed
    assert slots.load(f.slots_path)['parked']['12']['reason'] == 'needs-input'
    f.sh.clear()
    f.run('needs-input', question='Port 80 or 8080?')  # the same question again: not posted twice
    assert f.sh == []


def test_a_new_question_on_a_card_already_in_needs_input_is_posted_without_a_move(monkeypatch, tmp_path):
    # Codex on PR #54: after a blocked report the card is in Needs Input; a later question must still reach Michal
    f = Fake(monkeypatch, tmp_path, col=board.NEEDS_INPUT)
    res = f.run('needs-input', question='Which?')
    assert f.moves == [] and len(f.sh) == 2 and '> Which?' in f.sh[0][-1] and f.exited == ['%5']
    assert any('already in Needs Input; posted the question on issue #7 and #12' in l for l in res['lines'])
    f.sh.clear()
    f.run('needs-input', question='Which?')
    assert f.sh == []  # the same question once only
    f.run('blocked', message='new blocker')
    assert f.moves == [] and len(f.sh) == 2 and all(R.BLOCKED_MARK in c[-1] for c in f.sh)


def test_the_589_case_a_brief_only_conflicting_pr_gets_a_summary_and_a_standalone_question(monkeypatch, tmp_path):
    """tangentswarm #156 (platform #589, 2026-11-19): the question was only on the issue, and the
    PR had only the brief and a merge-conflict banner."""
    from tangentswarm import brief, questioncard as qc
    body = 'Fixes #7\n\n' + brief.section('Task #7: the brief')
    f = Fake(monkeypatch, tmp_path, merges=True,
             pr=dict(title='Badge colors', body=body, mergeable='CONFLICTING',
                     closingIssuesReferences={'nodes': [{'number': 7, 'title': 'Old badge'}]}))
    res = f.run('needs-input', question='Old or new badge colors? Old changes nothing; new matches the doc. I pick new.')
    patch, issue, pr = f.sh
    assert patch[:5] == ['gh', 'api', '-X', 'PATCH', 'repos/tangentcode/platform/pulls/12']
    assert patch[-1].startswith(f'body={qc.SUMMARY_MARK}\n## Summary\n\nPR #12: Badge colors. It fixes issue #7')
    assert patch[-1].endswith(body)
    assert issue[:4] == ['gh', 'issue', 'comment', '7'] and pr[:4] == ['gh', 'pr', 'comment', '12']
    text = pr[-1]
    assert 'What this PR is for:** PR #12: Badge colors. It fixes issue #7 (Old badge).' in text
    assert '> Old or new badge colors?' in text and 'I pick new.' in text
    assert 'PR #12 also conflicts with main. The worker will fix the conflict after your answer' in text
    assert any('summary at the top' in l for l in res['lines'])
    assert any('on issue #7 and #12 (it also conflicts with main' in l for l in res['lines'])


def test_a_failed_summary_still_posts_the_question(monkeypatch, tmp_path):
    f = Fake(monkeypatch, tmp_path, pr=dict(title='T', body='Fixes #7', mergeable='UNKNOWN'), merges=False)

    def sh(argv):
        if argv[1] == 'api':
            raise RuntimeError('gh: 422')
        f.sh.append(argv)
    f.reporter.sh = sh
    res = f.run('needs-input', question='Which port, 80 or 8080?')
    assert [c[1] for c in f.sh] == ['issue', 'pr'] and 'also conflicts with main' in f.sh[0][-1]  # UNKNOWN: git says
    assert any('summary was not added' in l and '422' in l for l in res['lines'])


def test_a_question_that_only_says_see_the_issue_is_refused():
    for q in ('see the issue', 'See #588.', 'please read the brief'):
        with pytest.raises(R.ReportError, match='stands on its own'):
            R.check('needs-input', 12, 'w', question=q)
    with pytest.raises(R.ReportError, match='stands on its own'):
        R.check('needs-input', 12, 'w', message='see the ticket')
    R.check('blocked', 12, 'w', message='see the issue: staging is down')  # a blocker is not a question


def test_a_failed_post_is_posted_on_retry(monkeypatch, tmp_path):
    # Codex on PR #54: the move went through, the comment failed; the retry must post it.
    # tangentswarm #168: one failed comment no longer stops the other, and the failure is
    # reported once to swarmbot.
    f = Fake(monkeypatch, tmp_path)
    calls = []

    def sh(argv):
        calls.append(argv)
        if len(calls) == 1:
            raise RuntimeError('gh: 502')
    f.reporter.sh = sh
    res = f.run('needs-input', question='Which?')
    assert f.moves == [('ITEM12', board.NEEDS_INPUT)]
    assert [c[1] for c in calls] == ['issue', 'pr'] and '> Which?' in calls[1][-1]
    assert any('failed: the comment on issue #7: RuntimeError: gh: 502' in l for l in res['lines'])
    assert len(f.owned) == 1 and 'Posted on #12 instead' in f.owned[0][1] and 'Which?' in f.owned[0][1]
    col = {'v': board.NEEDS_INPUT}
    monkeypatch.setattr(stophook, 'find_pr', lambda g, b, **k: (12, 'ITEM12', col['v'], False, [7]))
    f.run('needs-input', question='Which?')
    assert [c[1] for c in calls] == ['issue', 'pr', 'issue']  # the retry posts the issue only
    calls.clear()  # tangentswarm #156: a failed PR post after the issue post retries the PR only
    fail = {'pr'}

    def sh2(argv):
        calls.append(argv)
        if argv[1] in fail:
            fail.discard(argv[1])
            raise RuntimeError('gh: 502')
    f.reporter.sh = sh2
    f.run('needs-input', question='Which port: 80 or 8080?')
    f.run('needs-input', question='Which port: 80 or 8080?')
    assert [c[1] for c in calls] == ['issue', 'pr', 'pr']


def test_a_failed_pr_post_falls_back_to_the_issue_and_still_moves_the_card(monkeypatch, tmp_path):
    """tangentswarm #168: GitHub refuses the PR comment; the question is on the issue, the
    card is in Needs Input, swarmbot is told once, and the Claude is still closed."""
    f = Fake(monkeypatch, tmp_path)
    calls = []

    def sh(argv):
        calls.append(argv)
        if argv[1] == 'pr' and argv[2] == 'comment':
            raise RuntimeError('gh: GraphQL: Resource not accessible')
    f.reporter.sh = sh
    res = f.run('needs-input', question='Which port: 80 or 8080?')
    assert f.moves == [('ITEM12', board.NEEDS_INPUT)]
    assert [c[1:3] for c in calls if c[2] == 'comment'] == [['issue', 'comment'], ['pr', 'comment']]
    assert any('moved the card to Needs Input and posted the question on issue #7' in l for l in res['lines'])
    assert len(f.owned) == 1 and 'the comment on #12' in f.owned[0][1] and 'Posted on issue #7 instead' in f.owned[0][1]
    assert 'The card is in Needs Input' in f.owned[0][1]
    assert f.exited  # the ask went through: the Claude is closed and resumed with the answer
    f.run('needs-input', question='Which port: 80 or 8080?')  # the PR comment is retried; no second report
    assert len(f.owned) == 1


def test_a_failed_move_still_posts_and_is_reported(monkeypatch, tmp_path):
    f = Fake(monkeypatch, tmp_path)

    def broken(*a, **k):
        raise RuntimeError('gql: 502')
    monkeypatch.setattr(stophook, 'move_card', broken)
    res = f.run('needs-input', question='Which?')
    assert len([c for c in f.sh if c[2] == 'comment']) == 2
    assert any('the card was NOT moved; posted the question' in l for l in res['lines'])
    assert len(f.owned) == 1 and 'the move to Needs Input' in f.owned[0][1] and 'still in In Progress' in f.owned[0][1]


def test_a_question_from_a_card_in_ready_moves_it_to_needs_input(monkeypatch, tmp_path):
    """tangentswarm #168: platform #643 asked from Ready (a speculative copy); the card must
    go to Needs Input, or the swarm keeps moving it."""
    f = Fake(monkeypatch, tmp_path, col=board.READY)
    res = f.run('needs-input', question='Which?')
    assert f.moves == [('ITEM12', board.NEEDS_INPUT)]
    assert any('moved the card to Needs Input' in l for l in res['lines']) and f.owned == []


def test_a_question_from_a_card_in_merge_queue_moves_it_to_needs_input(monkeypatch, tmp_path):
    """tangentswarm #741 (Codex on PR #742): a PR that waits for the Staging place in Merge
    Queue is still the worker's: a question puts it on hold, as it did in Auto Review."""
    f = Fake(monkeypatch, tmp_path, col=board.MERGE_QUEUE)
    res = f.run('needs-input', question='Which?')
    assert f.moves == [('ITEM12', board.NEEDS_INPUT)]
    assert any('moved the card to Needs Input' in l for l in res['lines']) and f.owned == []


def test_a_card_in_another_column_is_left_alone(monkeypatch, tmp_path):
    f = Fake(monkeypatch, tmp_path, col=board.HUMAN_REVIEW)
    for state, kw in (('needs-input', {'question': 'Which?'}), ('blocked', {'message': 'x'})):
        res = f.run(state, **kw)
        assert any('in Human Review: not moved, not posted' in l for l in res['lines'])
    assert f.moves == [] and f.sh == [] and f.exited == []
    # tangentswarm #168: never silent: swarmbot gets each one once
    assert len(f.owned) == 2 and 'Which?' in f.owned[0][1]


def test_the_rework_slot_is_kept_until_the_claude_is_closed(monkeypatch, tmp_path):
    # Codex on PR #54: a refused close must not free the rework slot of a still-running Claude
    f = Fake(monkeypatch, tmp_path, park_why=['worktree has leftover processes'])
    with slots.update(f.slots_path) as st:
        st['rework']['12'] = {'worktree': WT}
    res = f.run('done')
    assert any('was not closed' in l for l in res['lines'])
    assert '12' in slots.load(f.slots_path)['rework']
    f.run('needs-input', question='Which?')  # exit_idle succeeds
    assert '12' not in slots.load(f.slots_path)['rework']


def test_blocked_posts_and_moves_but_keeps_the_claude(monkeypatch, tmp_path):
    f = Fake(monkeypatch, tmp_path, issues=())
    f.run('blocked', message='staging is down')
    assert f.moves == [('ITEM12', board.NEEDS_INPUT)]
    assert f.sh[0][:4] == ['gh', 'pr', 'comment', '12'] and R.BLOCKED_MARK in f.sh[0][-1] and len(f.sh) == 1
    assert f.exited == [] and f.parked == []
    f.sh.clear()
    f.run('blocked', message='staging is down')  # the same blocker again: not posted twice
    assert f.sh == []


def test_identity_is_the_prs_own_window(monkeypatch, tmp_path):
    f = Fake(monkeypatch, tmp_path)
    res = R.execute(dict(op='report', state='done', pr=12, window='mn-99-other'), reporter=f.reporter)
    assert not res['ok'] and 'belongs to window mn-12-feat' in res['error']
    assert f.handoffs == [] and f.parked == []
    assert rows()[-1]['error'] and 'refused' in (rows()[-1].get('action') or rows()[-1]['decisions'])
    monkeypatch.setattr(stophook, 'find_pr', lambda g, b, **k: (13, 'ITEM13', board.IN_PROGRESS, False, []))
    res = f.run('done')
    assert not res['ok'] and 'is PR #13, not #12' in res['error']


def test_a_claude_that_stays_busy_is_not_closed(monkeypatch, tmp_path):
    f = Fake(monkeypatch, tmp_path, statuses=('busy',))
    t = [0.0]
    f.reporter.clock = lambda: t[0]
    f.reporter.sleep = lambda s: t.__setitem__(0, t[0] + s)
    f.reporter.close_wait = 10
    res = f.run('needs-input', question='?')
    assert f.exited == [] and any('stayed busy' in l for l in res['lines'])


def test_the_spool_serves_report(monkeypatch):
    got = []
    monkeypatch.setattr(R, 'execute', lambda req: got.append(req) or {'ok': True})
    assert spool.execute({'op': 'report', 'state': 'done', 'pr': 12, 'window': 'w'}) == {'ok': True}
    assert got[0]['pr'] == 12 and 'report' in spool.OPS


def test_last_report_is_for_the_watchdog():
    assert R.last_report(12) is None
    R.accept('working', 12, 'w', message='tests')
    R.log('working handled', 12, 'w')
    assert R.last_report(12)['pr'] == 12
    assert R.last_report(13) is None
    assert R.last_report(12, within=10, now=10 ** 11) is None


def test_pending_input_until_handled_or_superseded():
    noop = lambda *a, **k: {'queued': 'x'}
    assert R.pending_input(12) is None
    R.accept('needs-input', 12, 'w', question='Which?', submit=noop)
    R.accept('working', 12, 'w', message='waiting')
    assert R.pending_input(12)['pr'] == 12 and R.pending_input(13) is None
    R.log('needs-input refused', 12, 'w', error='x')
    assert R.pending_input(12) is None
    R.accept('blocked', 12, 'w', message='down', submit=noop)
    assert R.pending_input(12)
    R.accept('done', 12, 'w', submit=noop)
    assert R.pending_input(12) is None
    R.accept('blocked', 12, 'w', message='down', submit=noop)
    assert R.pending_input(12, now=10 ** 11) is None  # a report never handled stops holding after the TTL


def test_an_answer_while_the_close_waits_cancels_the_close(monkeypatch, tmp_path):
    # Codex on PR #54: Michal answered (card back to In Progress, swarm-revive told the worker)
    # while the close waited for the Claude to go idle; the worker must not be closed
    f = Fake(monkeypatch, tmp_path, statuses=('busy', 'idle'))
    cols = [board.IN_PROGRESS, board.NEEDS_INPUT, board.IN_PROGRESS]  # post(), post() recheck, the close
    monkeypatch.setattr(stophook, 'find_pr', lambda g, b, **k: (12, 'ITEM12', cols.pop(0) if len(cols) > 1 else cols[0],
                                                                 False, [7]))
    res = f.run('needs-input', question='Which?')
    assert f.exited == [] and any('answered' in l for l in res['lines'])
    assert '12' not in slots.load(f.slots_path)['parked']


def test_a_revive_while_the_close_waits_keeps_the_worker_and_its_slot(monkeypatch, tmp_path):
    f = Fake(monkeypatch, tmp_path, statuses=('busy', 'idle'))
    real = f.running

    def running():
        out = real()
        if out[0]['status'] == 'busy':  # the revive lands while the Claude is busy
            with slots.update(f.slots_path) as st:
                st['rework']['12'] = {'worktree': WT, 'feedback': 'Michal answered: 8080'}
        return out
    f.reporter._running = running
    res = f.run('done')
    assert f.parked == [] and any('swarm-revive gave the worker new work' in l for l in res['lines'])
    assert slots.load(f.slots_path)['rework']['12']['feedback'] == 'Michal answered: 8080'


def test_a_revive_right_after_the_exit_keeps_its_rework_slot(monkeypatch, tmp_path):
    # Codex on PR #54: a revive that lands between /exit and the cleanup keeps its reservation
    f = Fake(monkeypatch, tmp_path, statuses=('idle',))
    with slots.update(f.slots_path) as st:
        st['rework']['12'] = {'worktree': WT, 'feedback': 'old'}

    def exit_then_revive(c, out):
        f.exited.append(c['pane'])
        with slots.update(f.slots_path) as st:
            st['rework']['12'] = {'worktree': WT, 'feedback': 'Michal answered: 8080'}
    f.reporter._exit = exit_then_revive
    f.run('needs-input', question='Which?')
    assert f.exited == ['%5']
    assert slots.load(f.slots_path)['rework']['12']['feedback'] == 'Michal answered: 8080'


def test_a_resume_holding_the_window_lock_delays_the_exit(monkeypatch, tmp_path):
    f = Fake(monkeypatch, tmp_path, statuses=('idle',))
    f.lock_free = False
    t = [0.0]
    f.reporter.clock = lambda: t[0]
    f.reporter.sleep = lambda s: t.__setitem__(0, t[0] + s)
    f.reporter.close_wait = 10
    res = f.run('needs-input', question='Which?')
    assert f.exited == [] and any('a resume of this window is running' in l for l in res['lines'])


# -- the worker brief ----------------------------------------------------------------------

def test_the_brief_tells_the_worker_to_report():
    text = launcher.brief_text(7, 'Fix the port', 'issue-7-port', 12)
    assert "report_status(state='done', pr=12" in text
    assert "report_status(state='needs-input', pr=12" in text
    assert 'swarm-agent MCP server' in text and "tmux display-message -p '#W'" in text


def test_a_done_report_forces_the_handoff_of_a_head_handed_off_before(monkeypatch):
    """tangentswarm #120: a worker that found a finding already fixed reports done with the same
    head; the default handoff runs the Stop hook forced (not skipped once per head)."""
    seen = []
    monkeypatch.setattr(stophook, 'run', lambda wt, **k: seen.append(k) or '#12 handed off')
    assert R.Reporter(g={}, sh=lambda a: None).handoff(WT) == '#12 handed off'
    assert seen and seen[0]['force'] is True


# -- tangentswarm #307: no /exit while Claude lists a background task ---------------------

BAR = '─' * 60
CLEAN = '\n'.join(['● Done. I ran a shell loop earlier; 2 shells are mentioned here.', BAR, '❯ ', BAR,
                   '  ⏵⏵ auto mode on (shift+tab to cycle)'])
SHELL = '\n'.join(['● Done.', BAR, '❯ ', BAR, '  ⏵⏵ auto mode on · 1 shell · ↓ to manage'])


def test_the_footer_names_background_tasks_and_only_the_footer():
    from tangentswarm.agents import background_tasks
    assert background_tasks(CLEAN) == ''
    assert background_tasks(SHELL) == '1 shell'
    for foot, want in (('  2 shells · ↓ to manage', '2 shells'), ('  1 shell still running', '1 shell'),
                       ('  ⏵⏵ bypass permissions on · 1 background task', '1 background task'),
                       ('  1 monitor · ↓ to manage', '1 monitor'), ('  0 shells', '')):
        assert background_tasks('\n'.join(['x', BAR, '❯ ', BAR, foot])) == want, foot


class ExitHost:
    """swarm_parking's Host for exit_idle and _park: pane %5 shows one screen per read."""

    def __init__(self, screens):
        self.screens, self.told, self.alive = list(screens), [], True

    def agent(self, pane):
        return 'claude', 4242

    def screen(self, pane):
        s = self.screens.pop(0) if len(self.screens) > 1 else self.screens[0]
        return s, True

    def tell(self, pane, text):
        self.told.append((pane, text))
        self.alive = False

    def pid_alive(self, pid):
        return self.alive

    def panes(self):
        return [dict(pane='%5', window='mn-12-feat')]


def exit_host(monkeypatch, screens):
    host = ExitHost(screens)
    monkeypatch.setattr(slots, 'parking', lambda: object())
    monkeypatch.setattr(slots, 'make_host', lambda sp: host)
    return host


def clocked(f, wait=60):
    t = [0.0]
    f.reporter.clock = lambda: t[0]
    f.reporter.sleep = lambda s: t.__setitem__(0, t[0] + s)
    f.reporter.close_wait = wait


def test_the_close_waits_for_background_tasks_then_sends_exit(monkeypatch, tmp_path):
    f = Fake(monkeypatch, tmp_path, statuses=('idle',))
    host = exit_host(monkeypatch, [SHELL, SHELL, CLEAN])
    f.reporter._exit = lambda c, out: R.exit_idle(c, out, sleep=lambda s: None)
    clocked(f)
    res = f.run('needs-input', question='Which?')
    assert host.told == [('%5', '/exit')]  # once, and only after the footer listed no task
    assert host.screens == [CLEAN]
    assert any('closed the Claude with /exit' in l for l in res['lines'])


def test_the_close_never_sends_exit_while_a_task_stays_and_says_why(monkeypatch, tmp_path):
    f = Fake(monkeypatch, tmp_path, statuses=('idle',))
    host = exit_host(monkeypatch, [SHELL])
    f.reporter._exit = lambda c, out: R.exit_idle(c, out, sleep=lambda s: None)
    clocked(f, wait=10)
    res = f.run('needs-input', question='Which?')
    assert host.told == []
    bug = [l for l in res['lines'] if 'WORKER BUG' in l]
    assert bug and 'background tasks still listed (1 shell)' in bug[0] and '/exit was not sent' in bug[0]


def test_the_strict_park_waits_for_background_tasks_too(monkeypatch, tmp_path):
    import contextlib
    host = ExitHost([SHELL, CLEAN])
    parked = []

    class SP:
        class Refused(Exception):
            pass
        SESSION = 'agents'

        @staticmethod
        def flocked(name, timeout=0):
            return contextlib.nullcontext(True)

        @staticmethod
        def park_one(h, p, log):
            parked.append(p['pane'])
    monkeypatch.setattr(slots, 'parking', lambda: SP)
    monkeypatch.setattr(slots, 'make_host', lambda sp: host)
    f = Fake(monkeypatch, tmp_path, statuses=('idle',))
    f.reporter._park = slots._park
    clocked(f)
    res = f.run('done')
    assert parked == ['%5'] and host.screens == [CLEAN]
    assert any('closed the Claude with /exit' in l for l in res['lines'])
    host.screens, parked[:] = [SHELL], []
    assert 'background tasks still listed (1 shell)' in slots._park(dict(pane='%5'), print)
    assert parked == []


def test_every_brief_forbids_watchers_and_runtime_after_the_report(brief_path):
    from tangentswarm import gatechecks, launches, p6launch
    rule = gatechecks.AFTER_REPORT_RULE
    for want in ('Do NOT start background tasks or polling loops', 'Do NOT file tickets yourself',
                 'report done and exit cleanly', 'nothing of yours may run after you report',
                 'Any runtime after the report is forbidden'):
        assert want in rule
    assert rule in launcher.brief_text(7, 'Fix', 'issue-7-fix', 12)
    assert rule in launcher.brief_text(7, 'Fix', 'issue-7-fix', 12, runner='cloud')
    assert rule in p6launch.brief_text('tangentcode/tangentswarm', 7, 'Fix', 'b', 12, '/w')
    assert rule in launches.brief_line(brief_path)
    assert rule.isascii()


def test_a_report_with_no_question_is_refused():
    """tangentswarm #442: a status report or a handoff note sent as needs-input never parks a PR."""
    for kw in ({'question': 'Merged main as 12bc8fb6, staged it onto work as 348b0f19. 114 tests pass.'},
               {'message': 'Done. Handed off; Codex is clean.'}):
        with pytest.raises(R.ReportError, match='asks nothing'):
            R.check('needs-input', 12, 'w', **kw)
    R.check('working', 12, 'w', message='114 tests pass')  # a status report is fine as a status
    assert R.check('needs-input', 12, 'w', question='Port 80 or 8080. I pick 8080. Please confirm.')['pr'] == 12
