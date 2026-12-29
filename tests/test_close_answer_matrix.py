"""tangentswarm #987: an answer "close without merging" is carried out. Platform #1413 was marked
ready and moved to Auto Review after that answer, and its issue #1408 went back to Backlog, where
the launcher opened the empty PR #1447. No network: GitHub is a dict."""
import json
import time

import pytest

from tangentswarm import agent_report, board, closeanswer as C, colsweep, eventdb, kept as K, stophook, watchdog as WD
from tangentswarm import webhook as W
from tangentswarm import gqlmeter, ghretry
from test_closed_issue_matrix import ACTIVE, BACKLOG, METH, P4, P6, PLAT, TS, World, _ex
from test_stophook import G, run
from test_watchdog import T0, Rig, _snap, snap_node

PR, ISSUE, NEW = 1413, 1408, 1447
ANSWER = ('Answer from minbot: Option A. Swarmbot adds the per-suite slot-wait column and its tests to '
          '~/bin/platform-full-ci as part of the #1415 script work. Close #1413 without merging. '
          'Keep #1408 open until a #1366 report shows the column.')
ANSWER2 = ('Answer from minbot: Option A. Close #1447 without merging. It repeats #1413. Hold #1408 with the blocked '
           'label so no new worker starts. Close #1408 once a #1366 report shows the column.')
CLOSING = ("Closing without merging, per minbot's 12:54 AM ET answer (option A). #1408 stays open until a #1366 "
           'report shows it.')
HUMAN = {'__typename': 'User', 'login': W.MICHAL}
STRANGER = {'__typename': 'User', 'login': 'someone'}


def ago(s):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() - s))


def said(body, user=HUMAN, at=600):
    return {'body': body, 'author': user, 'createdAt': ago(at), 'url': f'https://x/{at}'}


def question(n=PR, at=1200, body='Who finishes it?'):
    return said(f'{stophook.QUESTION_MARK}\n\n**Question from the worker on #{n}** (Needs Input).\n\n> {body}', at=at)


# -- the words ---------------------------------------------------------------------------------

@pytest.mark.parametrize('body, n, want', [
    (ANSWER, PR, True), (ANSWER2, NEW, True), (CLOSING, PR, True), (ANSWER2, PR, None),
    ('Close this PR without merging.', PR, True), ('Close it, do not merge it.', PR, True),
    ('**Close** the PR with no merge', PR, True),
    ('Close https://github.com/tangentcode/platform/pull/1413 without merging', PR, True),
    ('Close tangentcode/methodology#1413 without merging.', PR, None),
    ('Do not close #1413 without merging it.', PR, False), ("Don't close this without merging.", PR, False),
    ('Should I close #1413 without merging?', PR, None),
    ('If the test fails, close #1413 without merging.', PR, None),
    ('You can close #1413 without merging.', PR, True),
    ('Close #1413 without merging once #1415 is done.', PR, None),
    ('> Close #1413 without merging.\n\nNo, build it.', PR, None),
    ('Close #1408 when it is done.', PR, None), ('Build option B.', PR, None), ('', PR, None),
])
def test_the_words_that_close_a_pr(body, n, want):
    assert C.closes(body, PLAT, n) is want


@pytest.mark.parametrize('body, want', [
    (ANSWER, True), (ANSWER2, True), (CLOSING, True), ('Keep the issue open.', True),
    ('Leave issue #1408 open.', True), ('Put #1408 on hold.', True), ('Do not put #1408 back in Backlog. Hold it.', None),
    ('Keep #1409 open.', None), ('Keep tangentcode/methodology#1408 open.', None), ('Close it.', None),
    ('Do not keep #1408 open.', None), ('Keep #1408 open?', None),
    ('Keep #1408 open. A new worker takes it.', False), ('Keep #1408 open and requeue it.', False),
    ('Keep #1408 open, and start over in another PR.', False)])
def test_the_words_that_keep_an_issue_open(body, want):
    assert C.keeps_open(body, PLAT, ISSUE) is want


@pytest.mark.parametrize('body, want', [
    (ANSWER, []), (ANSWER2, []), ('Hold #1408. Blocked by #1415.', [(PLAT, 1415)]),
    ('Blocked by: tangentcode/tangentswarm#1408', [(TS, 1408)]), ('Keep it open until #1415 is merged.', [(PLAT, 1415)]),
    ('Blocked by #1408.', []), ('It is not blocked by #1415.', [])])
def test_the_blockers_that_an_answer_names(body, want):
    assert C.blockers(body, PLAT, ISSUE) == want


# -- which answer decides ------------------------------------------------------------------------

def pr_node(comments, issue_comments=(), head='h', commits=1, changed=0, state='OPEN'):
    oids = [head] + [f'c{i}' for i in range(1, commits)]
    return {'number': 7, 'state': state, 'headRefOid': head, 'changedFiles': changed,
            'comments': {'nodes': list(comments)},
            'stackCommits': {'totalCount': commits, 'nodes': [
                {'commit': {'oid': o, 'messageHeadline': 'Start #1408' if o == oids[-1] else 'work',
                            'parents': {'nodes': [{'oid': oids[i + 1] if i + 1 < commits else 'main'}]}}}
                for i, o in enumerate(oids)]},
            'closingIssuesReferences': {'nodes': [{'number': ISSUE, 'repository': {'nameWithOwner': PLAT},
                                                   'comments': {'nodes': list(issue_comments)}}]}}


CLOSE7 = 'Answer from minbot: Close #7 without merging. Keep #1408 open.'
WHO = {
    'an answer': ([question(7), said(CLOSE7)], [], True),
    'no question': ([said(CLOSE7)], [], True),
    'a stranger': ([question(7), said(CLOSE7, STRANGER)], [], False),
    'the worker question lists it': ([question(7, body='A. Close #7 without merging.')], [], False),
    'a newer question': ([said(CLOSE7, at=900), question(7, at=300)], [], False),
    'a newer answer': ([said(CLOSE7), said('Answer: build it here.', at=60)], [], False),
    'out of order in the read': ([said('Answer: build it here.', at=60), said(CLOSE7)], [], False),
    'an older answer': ([said('Answer: build it here.', at=900), said(CLOSE7)], [], True),
    'on the issue, to its question': ([question(7)], [question(7), said('Close this PR without merging.')], True),
    'on the issue, of another PR': ([], [question(8), said('Close this PR without merging.')], False),
    'on the issue, it names the PR': ([], [said(CLOSE7)], True),
    'a newer question of another PR that names it': ([said(CLOSE7)], [question(8, at=60, body='#7 was closed.')], True),
    'a short pick of an option': ([question(7, body='A. Close this PR with no merge.\n> B. Build it.'),
                                   said('Answer from minbot: Option A.')], [], True),
    'a short pick of the other': ([question(7, body='A. Close this PR with no merge.\n> B. Build it.'),
                                   said('Answer from minbot: Option B.')], [], False),
}


@pytest.mark.parametrize('case', WHO)
def test_which_answer_decides(case):
    comments, issue, want = WHO[case]
    assert bool(C.close_answer(pr_node(comments, issue), PLAT, 7)) is want


# -- the Stop hook -------------------------------------------------------------------------------

@pytest.fixture
def start(wt):
    """The worker tree with only the Start commit in its branch."""
    run(wt, 'reset', '-q', '--hard', 'origin/main')
    run(wt, 'commit', '-q', '--allow-empty', '-m', 'Start #1408')
    run(wt, 'push', '-qf', 'origin', 'feat')
    return wt


def stop(wt, comments=None, col=board.IN_PROGRESS, now=None, fail=None, text=None, tmp=None, node=None, **kw):
    """One Stop. now: the column right before the close. Returns (line, calls, g, outcome)."""
    head = run(wt, 'rev-parse', 'HEAD')
    g, calls, outcome = G(head, col=col), [], {}
    snap = g['gql']
    pr = pr_node([question(7), said(CLOSE7)] if comments is None else comments, head=head, **(node or {}))

    def gql(q, **v):
        if q == C.CLOSE_Q:
            return {'repository': {'pullRequest': pr}}
        if q == board.ITEM_COL_Q:
            c = now or col
            return {'node': {'fieldValueByName': {'name': c, 'optionId': board.OPTION.get(c)}}}
        return snap(q, **v)

    def sh(argv):
        if fail and argv[:len(fail)] == fail:
            raise RuntimeError('HTTP 502')
        calls.append(argv)
        return ''
    g['gql'] = gql
    if text:
        (tmp / 't.jsonl').write_text(json.dumps({'type': 'assistant', 'message': {'role': 'assistant', 'content': text}}))
        kw['transcript'] = tmp / 't.jsonl'
    line = stophook.run(wt, g=g, sh=sh, merges=lambda c, h: True, sleep=lambda s: None, procs=lambda c: [],
                        outcome=outcome, **kw)
    return line, calls, g, outcome


CLOSE_ARGV = ['gh', 'pr', 'close', '7', '-R', stophook.REPO]
READY = ['gh', 'pr', 'ready', '7', '-R', stophook.REPO]


@pytest.mark.parametrize('col', [board.IN_PROGRESS, board.AUTO_REVIEW, board.NEEDS_INPUT])
def test_the_stop_hook_closes_the_pr_and_does_not_hand_it_off(start, col):
    line, calls, g, outcome = stop(start, col=col)
    assert calls[0] == CLOSE_ARGV and len(calls) == 2 and C.CLOSE_MARK in str(calls[1])
    assert g.moves == [] and outcome == {'state': 'closed'} and 'Closed the pull request; not marked ready' in line


def test_a_last_text_that_asks_for_the_close_does_not_go_to_needs_input(start, tmp_path):
    _, calls, g, _ = stop(start, text='I did not hand off. Do you want me to close PR #7?', tmp=tmp_path)
    assert calls[0] == CLOSE_ARGV and g.moves == []


def test_the_pane_watcher_run_closes_it_too(start, tmp_path):
    """do_handoff with a transcript is forced, but it is no done report."""
    _, calls, _, _ = stop(start, text='Nothing to build here.', tmp=tmp_path, force=True)
    assert calls[0] == CLOSE_ARGV


@pytest.mark.parametrize('kw', [
    dict(comments=[]), dict(comments=[question(7), said('Answer: build it.')]), dict(force=True),
    dict(node=dict(changed=2)), dict(node=dict(commits=2))],
    ids=['no answer', 'another answer', 'a done report', 'changed files', 'a commit of its own'])
def test_the_normal_handoff_still_runs(start, kw):
    _, calls, g, _ = stop(start, **kw)
    assert calls[0] == READY and CLOSE_ARGV not in calls and g.moves == [('ITEM7', board.AUTO_REVIEW)]


def test_a_branch_with_work_makes_no_extra_read(wt, monkeypatch):
    monkeypatch.setattr(C, 'read', lambda *a: pytest.fail('read'))
    assert stop(wt)[1][0] == READY


@pytest.mark.parametrize('how', ['report_status', 'handoff'])
@pytest.mark.parametrize('when, closed', [(-60, False), (-3000, True)])
def test_a_done_report_after_the_answer_wins(start, how, when, closed, monkeypatch):
    real = time.time
    monkeypatch.setattr(time, 'time', lambda: real() + when)
    if how == 'handoff':
        eventdb.log_event('mcp', source='mcp', action='handoff', actor=start.name)
    else:
        eventdb.log_event(agent_report.EVENT, source='mcp', action='done', pr=7)
    monkeypatch.setattr(time, 'time', real)
    assert (CLOSE_ARGV in stop(start)[1]) is closed


def test_a_question_that_is_not_posted_yet_stops_the_close(start):
    eventdb.log_event(agent_report.EVENT, source='mcp', action='needs-input', pr=7)
    line, calls, _, _ = stop(start)
    assert calls == [] and 'not handled yet' in line


@pytest.mark.parametrize('now', [board.BLOCKED, board.DISCUSS, board.HUMAN_REVIEW])
def test_a_card_that_moved_before_the_close_is_not_closed(start, now):
    assert CLOSE_ARGV not in stop(start, now=now)[1]


def test_a_pr_that_is_closed_already_is_left_alone(start):
    line, calls, g, outcome = stop(start, node=dict(state='CLOSED'))
    assert calls == [] and g.moves == [] and 'closed already' in line and outcome['state'] == 'closed'


def test_a_failed_close_marks_nothing_and_the_next_stop_tries_again(start):
    with pytest.raises(RuntimeError):
        stop(start, fail=CLOSE_ARGV)
    assert not stophook.seen(f"feat@{run(start, 'rev-parse', 'HEAD')}")
    assert stop(start)[1][0] == CLOSE_ARGV


def test_a_failed_comment_does_not_undo_the_close(start):
    line, calls, _, outcome = stop(start, fail=['gh', 'api'])
    assert calls == [CLOSE_ARGV] and outcome['state'] == 'closed' and 'The comment failed' in line


def test_a_failed_read_does_not_mark_the_pr_ready(start, monkeypatch):
    monkeypatch.setattr(C, 'read', lambda *a: (_ for _ in ()).throw(RuntimeError('502')))
    with pytest.raises(RuntimeError):
        stop(start)


def test_an_answer_after_the_head_was_handled_still_closes(start):
    stop(start, comments=[])
    assert stop(start)[1][0] == CLOSE_ARGV


CHANGES = {  # what comes during the backoff after a rate limit -> is the PR still closed
    'nothing': (lambda pr, c: None, True),
    'a push': (lambda pr, c: pr.update(headRefOid='b' * 40), False),
    'changed files': (lambda pr, c: pr.update(changedFiles=1), False),
    'a newer answer': (lambda pr, c: pr['comments']['nodes'].append(said('Answer: build it here.', at=1)), False),
    'a newer question': (lambda pr, c: pr['comments']['nodes'].append(question(7, at=1)), False),
    'a question not posted yet': (lambda pr, c: eventdb.log_event(agent_report.EVENT, source='mcp',
                                                                  action='needs-input', pr=7), False),
    'a done report': (lambda pr, c: eventdb.log_event(agent_report.EVENT, source='mcp', action='done', pr=7), False),
    'a hold': (lambda pr, c: c.update(name=board.BLOCKED, optionId=board.OPTION.get(board.BLOCKED)), False),
    'somebody closed it': (lambda pr, c: pr.update(state='CLOSED'), False),
}


@pytest.mark.parametrize('case', CHANGES)
def test_a_retry_of_the_close_checks_every_reason_again(case):
    """Codex on PR #989: the retry after a rate limit looked only at the column."""
    change, closed = CHANGES[case]
    head, tries, calls = 'a' * 40, [], []
    pr, status = pr_node([question(7), said(CLOSE7)], head=head), {'name': board.IN_PROGRESS}

    def sh(argv):
        if argv == CLOSE_ARGV:
            tries.append(1)
            if len(tries) == 1:
                raise gqlmeter.RateLimited('API rate limit exceeded')
        calls.append(argv)

    def gql(q, **v):
        return {'repository': {'pullRequest': pr}} if q == C.CLOSE_Q else {'node': {'fieldValueByName': status}}

    def go():
        return C.honor({'gql': gql}, PLAT, 7, 'ITEM7', head, sh, lambda t: t, sleep=lambda s: change(pr, status))
    if closed:
        assert 'Closed the pull request' in go() and calls[0] == CLOSE_ARGV
    else:
        with pytest.raises(ghretry.Stale):
            go()
        assert calls == [] and len(tries) == 1


def test_a_dry_run_closes_nothing(start):
    line, calls, _, _ = stop(start, dry=True)
    assert calls == [] and 'would close it' in line


def test_a_cloud_worker_that_ended_is_closed_too(monkeypatch):
    head = 'a' * 40
    g, calls, outcome = G(head), [], {}
    pr = pr_node([said(CLOSE7)], head=head)
    g['gql'] = lambda q, **v: {'repository': {'pullRequest': pr}} if q == C.CLOSE_Q else \
        {'node': {'fieldValueByName': {'name': board.IN_PROGRESS}}}
    monkeypatch.setattr(stophook, 'find_pr', lambda g, branch: (7, 'ITEM7', board.IN_PROGRESS, True))
    stophook.hand_off_remote('feat', g=g, sh=calls.append, outcome=outcome)
    assert calls[0] == CLOSE_ARGV and outcome == {'state': 'closed'} and g.moves == []


# -- the issue: the state matrix ------------------------------------------------------------------

def world(b=P4, repo=PLAT, body=ANSWER, labels=(), **issue):
    w = World(b, repo)
    w.issue(ISSUE, **{'col': ACTIVE, 'prs': [(PR, 'CLOSED')], **issue})
    w.comments = {PR: [said(body)]}
    node = w._node

    def labelled(r, n):
        d = node(r, n)
        d['content']['labels']['nodes'] = [{'name': x} for x in labels]
        return d
    w._node = labelled

    def move_card(g, item, col, sh=None, *, n, b=None, repo=None, kind='pr', frm=None, expect=None, **kw):
        if w.fail:
            raise w.fail
        i = w.issues[(repo, n)]
        assert i['col'] == frm and expect in (None, (frm,))
        w.moves.append((frm, col))
        i['col'] = col
    w.move_card = move_card
    return w


def close(w, ex, n=PR):
    ex.repo, ex.board_ = w.repo, w.b
    ex.do_closed_issue(W.Action('closed_issue', n, 'closed'))
    return ex


def col(w):
    return w.issues[(w.repo, ISSUE)]['col']


CASES = {  # the world -> the column of the issue after the close
    'the answer keeps it open': (dict(), board.DISCUSS),
    'the closing note keeps it open': (dict(body=CLOSING), board.DISCUSS),
    'it has the blocked label': (dict(labels=['blocked']), board.BLOCKED),
    'only the close': (dict(body='Answer from minbot: Close #1413 without merging.'), BACKLOG),
    'only the open issue': (dict(body='Answer from minbot: Keep #1408 open.'), BACKLOG),
    'a new worker is wanted': (dict(body='Close #1413 without merging. Keep #1408 open for a new worker.'), BACKLOG),
    'another open PR closes it': (dict(prs=[(PR, 'CLOSED'), (NEW, 'OPEN')]), ACTIVE),
    'it is in Backlog': (dict(col=BACKLOG), BACKLOG),
    'it is in Needs Input': (dict(col=board.NEEDS_INPUT), board.NEEDS_INPUT),
    'it is closed': (dict(state='CLOSED'), ACTIVE),
}
MATRIX = [(b, repo, k) for b, repo in ((P4, PLAT), (P6, TS), (P6, METH)) for k in CASES]


@pytest.mark.parametrize('b, repo, case', MATRIX, ids=[f'project {b.number}-{r}-{k}' for b, r, k in MATRIX])
def test_the_issue_after_the_close(b, repo, case, monkeypatch):
    spec, want = CASES[case]
    w = world(b, repo, **spec)
    ex = close(w, _ex(w, monkeypatch))
    assert col(w) == want
    close(w, ex)  # the same event again
    assert col(w) == want and len(w.moves) <= 1


def test_a_closing_note_with_no_word_about_the_issue_does_not_hide_the_answer(monkeypatch):
    w = world()
    w.comments[PR].append(said("Closing without merging, per minbot's answer.", at=5))
    close(w, _ex(w, monkeypatch))
    assert col(w) == board.DISCUSS


def test_an_old_answer_does_not_hold_the_issue_after_a_newer_pr(monkeypatch):
    w = world(prs=[(PR, 'CLOSED'), (NEW, 'CLOSED')])
    w.comments[NEW] = [said('Close #1447 without merging. It is wrong.', at=5)]
    close(w, _ex(w, monkeypatch), NEW)
    assert col(w) == BACKLOG


HOLDS, WRONG = 'Close {} without merging. Keep #1408 open.', 'Close {} without merging. It is wrong.'


@pytest.mark.parametrize('event', [PR, NEW])
@pytest.mark.parametrize('old, new, last, want', [
    (HOLDS, WRONG, NEW, BACKLOG), (WRONG, HOLDS, NEW, board.DISCUSS),
    (HOLDS, WRONG, PR, board.DISCUSS), (WRONG, HOLDS, PR, BACKLOG)])
def test_the_order_of_the_close_events_does_not_matter(event, old, new, last, want, monkeypatch):
    """Codex on PR #989: a late close event of an older PR brought back its old hold. The PR that
    closed last decides, for each event and for the sweep."""
    def make():
        w = world(prs=[(PR, 'CLOSED'), (NEW, 'CLOSED')])
        w.comments = {PR: [said(old.format('#1413'))], NEW: [said(new.format('#1447'), at=5)]}
        base = w.gql

        def gql(q, **v):
            d = base(q, **v)
            if q == C.CLOSE_Q:
                d['repository']['pullRequest']['closedAt'] = ago(1 if v['n'] == last else 100)
            return d
        w.gql = gql
        return w
    w = make()
    close(w, _ex(w, monkeypatch), event)
    assert col(w) == want
    w = make()
    line = C.sweep_hold(w.gql, None, PLAT, ISSUE, w.item(PLAT, ISSUE), P4,
                        lambda c, b, to: w.move_card(None, c['item'], to, n=c['n'], repo=PLAT, frm=c['col']))
    assert bool(line) is (want == board.DISCUSS) and col(w) == (want if line else ACTIVE)


@pytest.mark.parametrize('change', [dict(col=BACKLOG), dict(state='CLOSED'), dict(prs=[(PR, 'CLOSED'), (NEW, 'OPEN')]),
                                    dict(prs=[(PR, 'CLOSED'), (NEW, 'CLOSED')])])
@pytest.mark.parametrize('how', ['event', 'sweep'])
def test_an_issue_that_changed_during_the_reads_is_not_moved(change, how, monkeypatch):
    w = world()
    real = C.kept
    monkeypatch.setattr(C, 'kept', lambda *a: (real(*a), w.issues[(PLAT, ISSUE)].update(change))[0])
    if how == 'event':
        close(w, _ex(w, monkeypatch))
    else:
        assert C.sweep_hold(w.gql, None, PLAT, ISSUE, w.item(PLAT, ISSUE), P4, lambda *a: pytest.fail('moved'))
    assert w.moves == []


def test_an_issue_that_left_discuss_during_the_block_is_not_moved(monkeypatch):
    from tangentswarm import blocked
    w = world(body='Close #1413 without merging. Hold #1408. Blocked by #1415.')
    monkeypatch.setattr(blocked, 'blocker_states', lambda gql, rs: {r: 'OPEN' for r in rs})
    monkeypatch.setattr(blocked, 'hold', lambda *a, **kw: w.issues[(PLAT, ISSUE)].update(col=ACTIVE))
    close(w, _ex(w, monkeypatch))
    assert col(w) == ACTIVE and w.moves == [(ACTIVE, board.DISCUSS)]


def test_a_failed_move_or_read_does_not_send_it_to_backlog(monkeypatch):
    w = world()
    ex = _ex(w, monkeypatch)
    w.fail = RuntimeError('502')
    with pytest.raises(RuntimeError):
        close(w, ex)
    w.fail = None
    with monkeypatch.context() as m:
        m.setattr(C, 'read', lambda *a: (_ for _ in ()).throw(RuntimeError('502')))
        with pytest.raises(RuntimeError):
            close(w, ex)
    assert col(w) == ACTIVE
    close(w, ex)
    assert col(w) == board.DISCUSS


def test_a_board_with_no_discuss_column_leaves_it_in_active(monkeypatch):
    w = world()
    monkeypatch.setitem(w.b.option, board.DISCUSS, None)
    close(w, _ex(w, monkeypatch))
    assert col(w) == ACTIVE and w.moves == []


def test_a_dry_run_moves_nothing(monkeypatch):
    w = world()
    ex = close(w, _ex(w, monkeypatch, dry=True))
    assert w.moves == [] and any('would move' in l and 'Discuss' in l for l in ex.done)


@pytest.mark.parametrize('state, fail, want', [
    ('OPEN', None, board.BLOCKED), ('CLOSED', None, board.DISCUSS), ('OPEN', RuntimeError('502'), board.DISCUSS)])
def test_a_named_blocker_blocks_the_issue(state, fail, want, monkeypatch):
    from tangentswarm import blocked
    w, held = world(body='Close #1413 without merging. Hold #1408. Blocked by #1415.'), []

    def hold(repo, n, by, reason, **kw):
        with K._locked():  # blocked.py runs with no lock of kept.py around it: no deadlock
            held.append((repo, n, by))
        if fail:
            raise fail
    monkeypatch.setattr(blocked, 'hold', hold)
    monkeypatch.setattr(blocked, 'blocker_states', lambda gql, rs: {r: state for r in rs})
    close(w, _ex(w, monkeypatch))
    assert col(w) == want and held == ([(PLAT, ISSUE, [(PLAT, 1415)])] if state == 'OPEN' else [])


# -- the sweeps, for a close event that was lost or is late ---------------------------------------

@pytest.mark.parametrize('body, want', [(ANSWER, board.DISCUSS), ('Close #1413 without merging.', None)])
def test_the_watchdog_sweep_holds_it(body, want, monkeypatch):
    w = world(body=body)
    monkeypatch.setattr(board, 'move_card', w.move_card)
    r = Rig([snap_node(ISSUE, ACTIVE, kind='Issue')])
    snap = _snap(r)
    monkeypatch.setattr(w, 'item', lambda repo, n: f'ITEM{n}')
    r.w.g['gql'] = lambda q, **v: {} if 'search(' in q else w.gql(q, **v)
    r.w.sweep_pass(snap, T0)
    assert (w.moves, bool(r.moves)) == (([(ACTIVE, want)], False) if want else ([], True))


@pytest.mark.parametrize('b, repo', [(P4, PLAT), (P6, TS)])
def test_the_column_sweep_holds_it(b, repo, monkeypatch):
    w = world(b, repo, col=board.IN_PROGRESS)
    c = colsweep.read_card(w.gql, w.item(repo, ISSUE), b)
    moves = []
    log = []

    def act():
        return colsweep.act(w.gql, c, b, colsweep.decide(c), True, lambda x, to, b: moves.append(to), None,
                            lambda t, c: log.append(t))
    line = act()
    assert moves == [board.DISCUSS] and 'keeps the issue open' in line and log == [line]
    monkeypatch.setattr(C, 'sweep_hold', lambda *a: 'changed since the read: not moved')
    act()
    assert log == [line]  # a move that was not made is not recorded
