"""The state matrix of the false question release (tangentswarm #909; the #243 rule: watchdog.py
changed), and its failure, legacy and concurrency cases. No network.

Cells the change cannot reach: the head of Ready (unlabeled or human-review) and the fill of
the later columns (the pass reads only the Needs Input column), and the feature flags of
Project 4 and Project 6 (the pass reads only the platform board's cards; no flag is read)."""
import json

import pytest

from tangentswarm import (agent_report, alerts, board, boardcache, codexrounds, falsequestion as FQ, needsinput as NI,
                          questioncard as qc, stophook, webhook)
from test_needsinput_matrix import P6, World, comment, item, snap

P = boardcache.REPO
NI_, IP = board.NEEDS_INPUT, board.IN_PROGRESS

# The exact texts that the Stop hook posted as questions on Dec 27.
T1342 = """Both commits are pushed: `vfs-backup-status-storage` is now at `a3f71a21c`, and my worktree is clean. #1342 is not finished, and it must stay a draft.

**Not tested yet:** you asked for the push, so I pushed before the tests ran. The host has one test slot, and my job has waited for it since 20:34 with other workers in the queue. The earlier SQL run had 3 failures out of 142. All 3 were mistakes in the new test file. I fixed them, but I have not run them again. No API, web or browser check has run on this code.

**Still to do:**
1. Run the changed SQL, Python, API and web tests, and fix what they find.
2. Take screenshots of the real app on scratch data.
3. Review my diff against the checklist in the brief.
4. Push the fixes and fill in the PR body.
5. Stop my processes, including the private test Postgres, and hand off.

The queued job is still active and stops at about 21:24 if it gets no slot. I will continue when it ends, and queue it again if it did not run. I do not need a decision from Michal."""
T1345 = """The work for #1345 is now committed and pushed as `d94b6572e` on `avo-voice-clips-evened`. The worktree is clean.

**This commit is not tested.** The test run and the real-app screenshot run still wait for the shared test slot (it now has one slot), so no test has run on this code. The commit message says so. Keep the PR a draft.

I do not need a decision from Michal.

What is left:
1. Run the tests and fix the failures.
2. Take the screenshots from the real app and check the loudness of a render.
3. Fill in the PR body, which is still the empty template.
4. Push the fixes and call `handoff`.

The two queued runs are mine, and I continue when they finish. I have not reported done."""
T1336 = """I pushed the merge. The head is `819ca3db42c2a57843199456db2ffc3e2f056c6a`, it has no conflicts with the current `origin/main`, and the worktree is clean.

**This head is not tested yet, so I have not handed off.** The relevant tests still wait for the shared test slot. I also tried to load the API code without the slot, but that check gave no answer: the API uses import paths that only its Vite loader can find.

One background job is queued, with a time limit. It runs the Facebook, LinkedIn, YouTube, MCP, auth, web and `mna` tests, and takes the picture of the **Publish again...** button.
- **If it passes:** I add the picture to the PR body, delete my temporary files and hand off.
- **If a test fails:** I fix it and push again before the handoff.

I do not need a decision from Michal."""
STATUS = {1342: T1342, 1345: T1345, 1336: T1336}


def body(n, text, **kw):
    """The comment as the Stop hook posts it (without the marker, as read_question gives it)."""
    return qc.body('', n, text, {'title': 'T'}, [40], **kw).strip()


# -- the detector on the posted texts --------------------------------------------------------

@pytest.mark.parametrize('n', sorted(STATUS))
def test_the_three_status_texts_are_no_question(n, tmp_path):
    t = tmp_path / 't.jsonl'
    t.write_text(json.dumps({'type': 'assistant', 'message': {'role': 'assistant', 'content': STATUS[n]}}) + '\n')
    assert stophook.last_question(str(t)) is None                  # the Stop hook does not ask it now
    assert FQ.posted_text(body(n, STATUS[n]), n) == STATUS[n]      # the quote is read back word for word
    assert 'status report' in FQ.status_report(body(n, STATUS[n]), n)


@pytest.mark.parametrize('why, n, text', [
    ('a question', 7, body(7, 'The tests wait for the slot. Port 80 or 8080?')),
    ('waiting words', 7, body(7, 'Step 1 is pushed. Step 2 needs your decision.')),
    ('a blocker', 7, body(7, 'The host is down.', kind='blocker')),
    ('asked with a tool', 7, body(7, 'Tests pass.', how='reported with report_status')),
    ('asked for the worker', 7, body(7, codexrounds.fail_question(7, 'a' * 40, 'it failed'), how='asked for the worker')),
    ('another PR', 8, body(7, 'Tests pass.')),
    ('a cut text', 7, body(7, qc.CUT + '\n\nTests pass.')),
    ('no quote', 7, '**Question from the worker on #7** (the card is in Needs Input).\n\nTests pass.'),
    ('another swarm question', 7, '**Question** (the card is in Needs Input; the swarm, mechanical).\n\nx'),
    ('empty', 7, ''),
])
def test_what_is_never_released(why, n, text):
    assert FQ.status_report(text, n) is None, why


def test_a_question_asked_for_a_cloud_worker_says_so(monkeypatch):
    """It has the Stop hook's form but no detector ran on it: it must not look like a hook question."""
    sent = []
    monkeypatch.setattr(stophook, 'find_pr', lambda *a, **k: (7, 'IT7', NI_, True, []))
    monkeypatch.setattr(stophook, 'seen', lambda k: k.endswith(stophook.MOVED))
    monkeypatch.setattr(stophook, '_mark_seen', lambda k: None)
    monkeypatch.setattr(qc, 'info', lambda *a: {})
    stophook.needs_input(None, 'feat', None, g={}, sh=sent.append, question='BLOCKED: the VM is down.')
    text = next(a[-1] for a in sent if stophook.QUESTION_MARK in str(a[-1])).replace(stophook.QUESTION_MARK, '')
    assert 'asked for the worker' in text and FQ.status_report(text, 7) is None


# -- one release -----------------------------------------------------------------------------

class Ops:
    def __init__(self, cols):
        self.cols, self.told, self.moves, self.handoffs, self.claims = cols, [], [], [], set()
        self.takes, self.move_ok, self.window, self.handoff_ok, self.is_cloud = True, True, None, True, False
        self.on_tell = lambda n: None

    def cloud(self, n):
        return self.is_cloud

    def card(self, n):
        return f'IT{n}', self.cols.get(n)

    def claim(self, n):
        return n not in self.claims and not self.claims.add(n)

    def unclaim(self, n):
        self.claims.discard(n)

    def done_window(self, n, since):
        return self.window

    def tell(self, n, text):
        if self.takes:
            self.told.append((n, text))
            self.on_tell(n)
        return self.takes, 'said'

    def move(self, n, item):
        if not self.move_ok:
            raise RuntimeError('GitHub is down')
        self.moves.append(n)
        self.cols[n] = IP

    def hand_off(self, n, window):
        if not self.handoff_ok:
            raise RuntimeError('no spool')
        self.handoffs.append((n, window))


class Rig:
    def __init__(self, text=T1342, n=1342):
        self.t, self.n, self.reads = 1_000_000.0, n, 0
        self.ops = Ops({n: NI_})
        self.q = dict(id='C1', at=self.t - 5, text=body(n, text), answered=False, kind='PullRequest')

    def read(self, n):
        self.reads += 1
        return self.q

    def run(self, cards=None, **kw):
        cards = {self.n: 'T'} if cards is None else cards
        return FQ.release_pass({}, cards, P, self.read, now=lambda: self.t, ops=self.ops, **kw)


@pytest.fixture
def r():
    return Rig()


def test_a_status_report_goes_back_to_work_once(r):
    freed, lines = r.run()
    assert freed == {1342} and r.ops.moves == [1342] and 'is not a question' in lines[0]
    (n, text), = r.ops.told
    assert n == 1342 and 'Go on with your work' in text and 1342 in r.ops.claims  # no second resume by the webhook


def test_a_worker_that_reported_done_gets_the_handoff(r):
    r.ops.window = 'mn-1342-vfs'
    r.run()
    assert r.ops.moves == [1342] and r.ops.handoffs == [(1342, 'mn-1342-vfs')] and r.ops.told == []


def test_a_handoff_that_is_not_queued_falls_back_to_the_worker(r):
    r.ops.window, r.ops.handoff_ok = 'w', False
    freed, _ = r.run()
    assert freed == {1342} and len(r.ops.told) == 1


@pytest.mark.parametrize('change', ['answered', 'issue', 'cloud', 'asks'])
def test_other_cards_stay_and_are_read_once_per_detector(r, change, monkeypatch):
    if change == 'cloud':
        r.ops.is_cloud = True
    else:
        r.q.update({'answered': {'answered': True}, 'issue': {'kind': 'Issue'},
                    'asks': {'text': body(1342, 'Red or blue?')}}[change])
    for _ in range(3):
        assert r.run() == (set(), [])
    assert r.reads == 1 and r.ops.told == r.ops.moves == []
    monkeypatch.setattr(FQ, 'DETECTOR', 'the next version')
    r.run()
    assert r.reads == 2


def test_a_detector_fix_frees_a_card_that_was_there_before(r, monkeypatch):
    """Legacy state: the card came in 22 hours ago, and only the routing file knows when."""
    r.q['at'] = r.t - 22 * 3600
    NI.route_path().parent.mkdir(parents=True, exist_ok=True)
    NI.route_path().write_text(json.dumps({f'{P}#1342': {'since': r.t - 22 * 3600 + 5, 'escalated': 1}}))
    with monkeypatch.context() as m:  # the old detector: it asks
        m.setattr(FQ, 'DETECTOR', 'old')
        m.setattr(FQ, 'status_report', lambda text, n: None)
        assert r.run() == (set(), [])
    assert r.run()[0] == {1342}


def test_the_question_of_an_earlier_stint_releases_nothing(r):
    r.q['at'] = r.t - NI.OLD_QUESTION - 60
    assert r.run() == (set(), []) and r.ops.told == []
    r.q = dict(r.q, id='C2', at=r.t)  # the question of this stint comes: it is read
    assert r.run()[0] == {1342}


def test_a_released_question_does_not_release_a_card_that_comes_back(r):
    r.run()
    r.run({}, elsewhere=[1342])
    r.ops.cols[1342] = NI_          # Michal moves the card to Needs Input himself
    r.ops.claims.clear()
    assert r.run() == (set(), []) and r.ops.moves == [1342] and len(r.ops.told) == 1


def test_a_card_that_moved_since_the_snapshot_is_left_alone(r):  # class 1
    r.ops.cols[1342] = board.BLOCKED
    freed, lines = r.run()
    assert not freed and r.ops.told == r.ops.moves == [] and 'not moved' in lines[0]


def test_a_card_that_moves_during_the_tell_is_not_moved(r):  # class 1
    r.ops.on_tell = lambda n: r.ops.cols.update({n: board.BLOCKED})
    freed, _ = r.run()
    assert not freed and r.ops.moves == []


def test_a_claim_of_another_relay_is_respected_and_looked_at_again(r):  # classes 3 and 5, Codex on PR #923
    """The other relay can still fail and give the claim back: then the card is released."""
    r.ops.claims.add(1342)
    assert r.run()[0] == set() and r.ops.told == r.ops.moves == []
    r.ops.claims.clear()
    r.t += FQ.RETRY
    assert r.run()[0] == {1342}


@pytest.mark.parametrize('fails', ['tell', 'move'])
def test_an_overlapping_pass_does_not_end_the_retries_of_the_first(r, fails):  # class 2, Codex on PR #923
    def second(n):
        r.ops.on_tell = lambda n: None
        assert r.run() == (set(), [])
        if fails == 'tell':
            raise RuntimeError('the pane is gone')
    r.ops.on_tell, r.ops.move_ok = second, fails != 'move'
    assert r.run()[0] == set() and r.ops.moves == []
    r.ops.move_ok = True
    r.t += FQ.RETRY
    assert r.run()[0] == {1342} and r.ops.moves == [1342]


@pytest.mark.parametrize('when', ['during the tell', 'after a failed move'])
def test_a_newer_real_question_keeps_the_card(r, when):  # class 1, Codex on PR #923
    def ask(n=None):
        r.q = dict(r.q, id='C2', at=r.t, text=body(1342, 'Red or blue?', how='reported with report_status'))
    if when == 'during the tell':
        r.ops.on_tell = ask
        r.run()
    else:
        r.ops.move_ok = False
        r.run()
        r.ops.move_ok = True
        ask()
    for _ in range(2):
        r.t += FQ.RETRY
        assert r.run()[0] == set()
    assert r.ops.moves == [] and r.ops.claims == set()  # the claim is free: its answer reaches the worker


def test_a_comment_during_the_tell_reaches_the_worker(r):
    """Our claim keeps the webhook from relaying it, so the worker is told to read it, once."""
    def answer(n):
        r.ops.on_tell = lambda n: None
        r.q = dict(r.q, answered=True)
    r.ops.on_tell, r.ops.move_ok = answer, False
    r.run()
    r.ops.move_ok = True
    r.t += FQ.RETRY
    assert r.run()[0] == {1342}
    assert [t for _, t in r.ops.told] == [FQ.GO_ON.format(n=1342), FQ.READ_IT.format(n=1342)]


def owed(r):
    """The card is in In Progress, and neither the handoff nor the text went through."""
    r.ops.window, r.ops.handoff_ok, r.ops.takes = 'w', False, False
    out = r.run()
    r.t += FQ.RETRY
    return out


def pending():
    return json.loads(FQ.state_path().read_text())[f'{P}#1342'].get('pending')


def test_a_handoff_and_a_fallback_that_both_fail_are_tried_again(r):  # class 3, Codex on PR #923
    freed, lines = owed(r)
    assert freed == {1342} and 'tried again' in lines[0]
    r.t -= 1
    assert r.run({}, elsewhere=[1342]) == (set(), [])  # the card left Needs Input; not before RETRY
    r.t += 1
    r.run({}, elsewhere=[1342])                        # it fails again: still owed
    assert pending()
    r.ops.handoff_ok = r.ops.takes = True
    for _ in range(2):
        r.t += FQ.RETRY
        r.run({}, elsewhere=[1342])
    # a late pass never forces the old done report: the worker is told once, and hands off itself
    assert r.ops.handoffs == [] and len(r.ops.told) == 1 and not pending() and r.ops.moves == [1342]


@pytest.mark.parametrize('col', [IP, NI_])
def test_a_newer_question_ends_an_owed_handoff(r, col):  # classes 1 and 5, Codex on PR #923
    """The worker asked a real question since, and its answer can ask for more work."""
    owed(r)
    r.q = dict(r.q, id='C2', at=r.t, answered=col == IP, text=body(1342, 'Red or blue?', how='reported with report_status'))
    r.ops.cols[1342], r.ops.handoff_ok, r.ops.takes = col, True, True
    r.run(*([{}] if col == IP else []), elsewhere=[1342] if col == IP else [])
    assert r.ops.handoffs == [] and r.ops.told == [] and not pending() and r.ops.moves == [1342]
    assert 1342 in r.ops.claims  # it can be the claim of the relay of the new answer


def test_a_comment_after_the_done_report_stops_the_handoff(r):  # class 5: the comment can ask for more work
    r.ops.window = 'w'
    reads = []

    def read(n):
        reads.append(n)
        return dict(r.q, answered=len(reads) > 1)
    FQ.release_pass({}, {1342: 'T'}, P, read, now=lambda: r.t, ops=r.ops)
    assert r.ops.moves == [1342] and r.ops.handoffs == [] and not pending()
    assert [t for _, t in r.ops.told] == [FQ.READ_IT.format(n=1342)]


def test_an_owed_handoff_is_dropped_when_the_card_moves_on(r):  # class 1
    owed(r)
    r.ops.cols[1342], r.ops.handoff_ok, r.ops.takes = board.AUTO_REVIEW, True, True
    r.run({}, elsewhere=[1342])
    assert r.ops.handoffs == r.ops.told == [] and not pending()


@pytest.mark.parametrize('col, handoffs', [(IP, 1), (board.BLOCKED, 0)])
def test_a_done_worker_whose_card_is_moved_by_hand_is_not_lost(r, col, handoffs):  # classes 1 and 6
    """The hand move finds our claim, so the webhook relays nothing: the handoff is still owed."""
    r.ops.window = 'w'
    reads = []

    def read(n):
        reads.append(n)
        if len(reads) == 2:
            r.ops.cols[1342] = col
        return r.q
    FQ.release_pass({}, {1342: 'T'}, P, read, now=lambda: r.t, ops=r.ops)
    assert r.ops.moves == [] and len(r.ops.handoffs) == handoffs
    assert (1342 in r.ops.claims) == (col == IP)


def test_an_owed_handoff_is_kept_by_repo(r):  # class 4
    owed(r)
    r.ops.handoff_ok = r.ops.takes = True
    FQ.release_pass({}, {}, 'tangentcode/other', lambda n: None, now=lambda: r.t, ops=r.ops)
    assert r.ops.handoffs == r.ops.told == [] and pending()


def test_a_failed_tell_gives_the_claim_back_and_is_tried_again(r):  # classes 3 and 6
    r.ops.takes = False
    freed, lines = r.run()
    assert not freed and 'failed' in lines[0] and r.ops.moves == [] and r.ops.claims == set()
    r.ops.takes = True
    assert r.run() == (set(), [])          # not before RETRY
    r.t += FQ.RETRY
    assert r.run()[0] == {1342}


def test_a_failed_move_is_tried_again_without_a_second_tell(r):  # class 3
    r.ops.move_ok = False
    assert r.run()[0] == set() and len(r.ops.told) == 1
    r.ops.move_ok = True
    r.t += FQ.RETRY
    assert r.run()[0] == {1342} and len(r.ops.told) == 1 and r.ops.moves == [1342]


def test_two_watchers_tell_the_worker_once(r):  # class 2: the second runs while the first tells
    inner = []

    def second(n):
        r.ops.on_tell = lambda n: None
        inner.append(r.run())
    r.ops.on_tell = second
    r.run()
    assert inner[0][0] == set() and len(r.ops.told) == 1 and r.ops.moves == [1342]


def test_the_same_number_in_another_repo_has_its_own_state(r):  # class 4
    r.run()
    FQ.release_pass({}, {1342: 'T'}, 'tangentcode/other', lambda n: None, now=lambda: r.t, ops=r.ops)
    FQ.release_pass({}, {}, 'tangentcode/other', lambda n: None, elsewhere=[1342], now=lambda: r.t, ops=r.ops)
    assert json.loads(FQ.state_path().read_text())[f'{P}#1342']['released'] == 'C1'


# -- the real outside calls ------------------------------------------------------------------

@pytest.mark.parametrize('after, before, want', [
    (['done'], [], 'w'), (['done', 'done handled'], [], 'w'), ([], ['done'], None), (['done', 'needs-input'], [], None),
    (['working'], [], None), ([], [], None)])
def test_a_done_report_counts_only_after_the_question(monkeypatch, after, before, want):
    monkeypatch.setattr(agent_report.Reporter, 'resolve', lambda self, n, wt=None: ('w', '/v/platform.x', 'x'))
    for state in before:
        agent_report.log(state, 1342, 'w')
    rows = agent_report.reports(1342)
    since = (rows[-1]['received'] + 0.001) if rows else 0
    import time
    time.sleep(0.01)
    for state in after:
        agent_report.log(state, 1342, 'w')
    assert FQ.Ops({}, P).done_window(1342, since) == want


def test_the_handoff_tool_counts_as_a_done_report(monkeypatch):
    from tangentswarm import eventdb
    monkeypatch.setattr(agent_report.Reporter, 'resolve', lambda self, n, wt=None: ('w', '/v/platform.x', 'x'))
    eventdb.log_event('mcp', source='mcp', action='handoff', actor='platform.y')
    assert FQ.Ops({}, P).done_window(1342, 0) is None  # another worker's
    eventdb.log_event('mcp', source='mcp', action='handoff', actor='platform.x')
    assert FQ.Ops({}, P).done_window(1342, 0) == 'w'


def test_the_claim_is_the_one_that_the_webhook_relay_takes():
    ops = FQ.Ops({}, P)
    assert ops.claim(1342) and not webhook.claim_answer(P, 1342)
    ops.unclaim(1342)
    assert webhook.claim_answer(P, 1342)


# -- the matrix: the real watchdog pass ------------------------------------------------------

# cell: (the cards on the board, {number: worker text}) -> (released, owner bot wakes)
@pytest.mark.parametrize('cell, items, texts, released, wakes', [
    ('Needs Input empty', [item(1, IP)], {}, [], 0),
    ('partly full: one status report', [item(1342, NI_), item(1, IP)], {1342: T1342}, [1342], 0),
    ('partly full: one question', [item(7, NI_)], {7: 'Red or blue?'}, [], 1),
    ('full: the three false ones and a question', [item(n, NI_) for n in (1336, 1342, 1345, 7)],
     {**STATUS, 7: 'Red or blue?'}, [1336, 1342, 1345], 1),
    ('a status report in Ready', [item(1342, board.READY)], {1342: T1342}, [], 0),
    ('a status report in Auto Review', [item(1342, board.AUTO_REVIEW)], {1342: T1342}, [], 0),
    ('a status report in In Progress', [item(1342, IP)], {1342: T1342}, [], 0),
    ('a Project 6 card in Needs Input', [item(1342, NI_, repo=P6)], {1342: T1342}, [], 0),
])
def test_release_matrix(monkeypatch, cell, items, texts, released, wakes):
    w = World(monkeypatch, True, True, False)
    ops = Ops({n: NI_ for n in texts})
    monkeypatch.setattr(FQ, 'Ops', lambda g, repo: ops)

    def gql(q, owner, name, n):
        from datetime import datetime, timezone
        at = datetime.fromtimestamp(w.t - 5, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        c = comment(stophook.QUESTION_MARK + '\n\n' + body(n, texts[n]), at)
        return {'repository': {'issueOrPullRequest': {'__typename': 'PullRequest', 'comments': {'nodes': [c]},
                                                      'closingIssuesReferences': {'nodes': []}}}}
    w.gql = gql
    w.wd._g = {'gql': gql}
    w.pass_(snap())
    w.pass_(snap(*items))
    assert sorted(ops.moves) == released and len(w.posts) == wakes, cell
    assert len([a for a in w.alerts if a.startswith('Needs Input: #')]) == wakes, cell  # no ping for a released card
    w.pass_(snap(*items))  # the snapshot still shows the old column: nothing twice
    assert sorted(ops.moves) == released and len(ops.told) == len(released), cell


def test_a_release_check_that_breaks_does_not_stop_the_routing(monkeypatch):
    w = World(monkeypatch, True, True, False)
    monkeypatch.setattr(FQ, 'release_pass', lambda *a, **k: 1 / 0)
    w.pass_(snap())
    lines = w.pass_(snap(item(7, NI_)))
    assert 'false question check failed' in ' '.join(lines) and len(w.posts) == 1
    assert alerts.unreachable_bot('nobody/nothing') is None
