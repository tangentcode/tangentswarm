"""tangentswarm #168: a worker's PR is found from its worktree, not from the checked-out
branch, and a question or relay never silently disappears.

Platform #643: the worker sat on a speculative copy ptw-annotation-snapshot-v38. Its
needs_input found no PR with that branch, so the question was lost and the card stayed in
Ready. Then every relay was refused because an unsent `claude --resume` sat in the input."""
import pytest

from tangentswarm import agent_report, board, slots, stophook, worker_mcp as W

from boardfake import answer
from test_stophook import G, pr_node, run


def on_copy(wt, name='feat-v38'):
    """Check out a pushed speculative copy, as a premerge relay makes the worker do."""
    run(wt, 'checkout', '-q', '-b', name)
    run(wt, 'push', '-q', 'origin', name)
    return run(wt, 'rev-parse', 'HEAD')


def board_g(*nodes):
    g = {}
    g['gql'] = lambda q, **v: answer(list(nodes))
    return g


# -- Fix 1: the PR of a worktree ------------------------------------------------------------------

def test_find_pr_by_worktree_finds_the_pr_from_a_vN_copy(wt):
    on_copy(wt)
    g = board_g(pr_node(7, 'feat', board.READY), pr_node(8, 'other', board.READY))
    assert stophook.find_pr(g, 'feat-v38') is None  # the old exact branch compare
    assert stophook.find_pr(g, 'feat-v38', cwd=wt, issues=True)[:3] == (7, 'ITEM7', board.READY)


def test_the_assigned_pr_goes_first_then_the_folder_then_the_branch(wt, tmp_path):
    g = board_g(pr_node(7, 'feat', board.IN_PROGRESS), pr_node(9, 'renamed', board.IN_PROGRESS),
                pr_node(5, 'x-v2', board.IN_PROGRESS))
    with slots.update() as st:
        st['rework']['9'] = {'worktree': str(wt)}
    assert stophook.assigned_prs(wt) == [9]
    assert stophook.find_pr(g, 'x-v2', cwd=wt)[0] == 9  # what the swarm assigned
    assert stophook.find_pr(g, 'x-v2', cwd=wt, assigned=[])[0] == 7  # the folder name platform.feat
    elsewhere = tmp_path / 'not-a-worktree'
    assert stophook.find_pr(g, 'x-v2', cwd=elsewhere, assigned=[])[0] == 5  # the branch, exact
    assert stophook.find_pr(g, 'x', cwd=elsewhere, assigned=[]) is None  # never a suffix strip


def test_a_closed_assigned_pr_is_skipped_and_the_registry_counts(wt):
    g = board_g(pr_node(7, 'feat', board.IN_PROGRESS))
    rows = [{'window': 'mn-3-feat', 'worktree': str(wt), 'pr': '3'}, {'worktree': '/x', 'pr': '4'}]
    assert stophook.assigned_prs(wt, registry=lambda: rows) == [3]
    assert stophook.find_pr(g, 'feat-v1', cwd=wt, assigned=[3])[0] == 7  # #3 is not open: the folder


def test_folder_slug_and_branch_slug():
    assert stophook.folder_slug('/h/ver/platform.ptw-annotation-snapshot') == 'ptw-annotation-snapshot'
    assert stophook.folder_slug('/h/ver/tangentswarm.x') == 'x'
    assert stophook.folder_slug('/h/ver/platform') is None and stophook.folder_slug('/h/ver/platform.') is None
    assert stophook.branch_slug('a/b') == 'a-b'


def test_needs_input_from_a_vN_copy_reaches_the_right_pr(wt):
    on_copy(wt)
    g = board_g(pr_node(7, 'feat', board.READY))
    got = []
    accept = lambda *a, **k: got.append((a, k)) or {'ok': True, 'state': 'needs-input', 'pr': a[1]}  # noqa: E731
    r = W.do_needs_input(wt, 7, 'Which port: 80 or 8080?', accept=accept, window_of=lambda n: 'mn-7-feat', g=g)
    assert r['posted'] is True and got[0][0] == ('needs-input', 7, 'mn-7-feat')
    wrong = W.do_needs_input(wt, 8, 'Which?', accept=accept, window_of=lambda n: 'w', g=g)
    assert wrong['posted'] is False and 'yours is #7' in wrong['why']


def test_status_and_request_review_find_the_pr_from_a_vN_copy(wt, monkeypatch):
    head = on_copy(wt)
    g = G(head)  # PR #7 has branch feat; the worktree is on feat-v38
    s = W.status(wt, g=g, checks_of=lambda n: [])
    assert s['branch'] == 'feat-v38' and s['pr'] == 7


def test_the_stop_hook_never_hands_off_a_vN_copy_as_the_pr(wt):
    head = on_copy(wt)
    g = G(head)
    calls = []
    line = stophook.run(wt, g=g, sh=calls.append, merges=lambda c, h: True, sleep=lambda s: None)
    assert line.endswith('#7: the worktree is on feat-v38, not the PR branch feat: no handoff')
    assert calls == [] and g.moves == []


def test_the_stop_hook_question_from_a_vN_copy_in_ready_goes_to_needs_input(wt, tmp_path, monkeypatch):
    on_copy(wt)
    t = tmp_path / 't.jsonl'
    import json
    t.write_text(json.dumps({'type': 'assistant', 'message': {'role': 'assistant', 'content': [
        {'type': 'text', 'text': 'I wait for Michal. Should the button live in the toolbar?'}]}}) + '\n')
    moves, calls = [], []
    monkeypatch.setattr(stophook, 'move_card', lambda g, item, col, sh, n=None: moves.append((item, col)))
    g = board_g(pr_node(7, 'feat', board.READY))
    g['fetch'] = lambda n, refresh=False: {'number': 7, 'title': 'T', 'body': 'Fixes #3\n\nA change.'}
    line = stophook.needs_input(wt, 'feat-v38', t, g=g, sh=calls.append, merges=lambda c, h: True)
    assert 'Moved the card to Needs Input' in line and moves == [('ITEM7', board.NEEDS_INPUT)]
    assert any(c[:3] == ['gh', 'pr', 'comment'] for c in calls)


def test_p6_pr_of_finds_the_pr_by_the_folder_from_a_vN_copy(wt):
    p6 = wt.parent / 'tangentswarm.feat'
    wt.rename(p6)
    head = on_copy(p6)
    asked = []

    def p6_pr(repo, branch, sh=None):
        asked.append(branch)
        return (71, 'a' * 40) if branch == 'feat' else None
    import unittest.mock as m
    with m.patch.object(W, 'p6_pr', p6_pr):
        assert W.p6_pr_of('tangentcode/tangentswarm', p6, 'feat-v38') == (71, 'a' * 40, 'feat')
        r = W.p6_done(p6, 'tangentcode/tangentswarm', merge=lambda *a, **k: pytest.fail('no merge of a copy'))
    assert asked[0] == 'feat' and r['done'] is False and 'not the PR branch feat' in r['why']
    assert head


class Refused(Exception):
    pass


class ParkingHost:
    def __init__(self, branch='feat'):
        self.branch = branch

    def pr_branch(self, pr):
        return self.branch

    def panes(self):
        return []


class Parking:
    Refused = Refused

    def resolve(self, host, key):  # resume_resolve's refusal text since #251
        raise Refused(f"#{key}: not in the registry and no worktree under /h/ver has the head branch of PR #{key}")

    def pick_live_window(self, panes, **kw):
        return None

    def canonical_window_name(self, wt, branch, pr, host=None):
        return f"mn-{pr}-{branch}"


def test_slots_resolve_finds_the_worktree_by_its_folder_when_it_is_on_a_copy(wt):
    on_copy(wt)  # the folder platform.feat is on the copy feat-v38, not on the PR branch feat
    assert slots.resolve(Parking(), ParkingHost(), 643) == ('mn-643-feat', str(wt), 'feat', None)
    with pytest.raises(Refused, match='no folder'):  # no folder platform.zzz: still refused
        slots.resolve(Parking(), ParkingHost('zzz'), 643)


# -- Fix 2: a failed ask still moves the card -----------------------------------------------------

def test_a_needs_input_whose_report_cannot_be_queued_is_posted_directly(wt):
    on_copy(wt)
    g = board_g(pr_node(7, 'feat', board.READY))
    seen = []

    def no_window(n):
        raise RuntimeError('#7: no swarm window or worktree')

    def anyway(g_, wt_, n, issues, item, question, why):
        seen.append((n, item, question, why))
        return True, ['#7 needs-input: moved the card to Needs Input and posted the question on #7']
    r = W.do_needs_input(wt, 7, 'Which?', window_of=no_window, g=g, ask_anyway=anyway,
                         accept=lambda *a, **k: pytest.fail('no window: no report'))
    assert r['posted'] is True and r['pr'] == 7 and 'Needs Input' in r['next']
    assert seen == [(7, 'ITEM7', 'Which?', 'RuntimeError: #7: no swarm window or worktree')]


def test_ask_anyway_moves_the_card_posts_and_reports_once(wt, monkeypatch):
    on_copy(wt)
    moves, calls, owned = [], [], []
    monkeypatch.setattr(stophook, 'move_card', lambda g, item, col, sh, n=None: moves.append((item, col)))

    def sh(argv):
        calls.append(argv)
        if argv[1] == 'pr' and argv[2] == 'comment':
            raise RuntimeError('gh: 502')
    g = board_g(pr_node(7, 'feat', board.READY))
    rep = agent_report.Reporter(g=g, sh=sh, merges=lambda c, h: True, pushed_head=lambda w: ('feat-v38', 'uncommitted'),
                                owner=lambda text, key, pr=None: owned.append((key, text)) or True)
    ok, lines = agent_report.ask_anyway(g, wt, 7, [3], 'ITEM7', 'Which port?', 'no window', reporter=rep)
    assert ok and moves == [('ITEM7', board.NEEDS_INPUT)]
    assert [c[1] for c in calls if c[2] == 'comment'] == ['issue', 'pr']
    assert any('posted the question on issue #3' in l for l in lines)
    # tangentswarm #453: the failed PR comment is reported; the report path that failed is not
    # (the question is posted and the card is in Needs Input), it is logged
    assert len(owned) == 1 and 'Posted on issue #3 instead' in owned[0][1]
    assert any('the fast idle pass parks it' in l for l in lines)


def test_a_failed_move_is_retried_when_the_question_is_already_posted(wt, monkeypatch):
    """Codex on #171: the comments went out but the move failed. The same question again still
    moves the card; it does not post the comments again."""
    on_copy(wt)
    moves, calls, owned = [], [], []
    fail = [True]

    def move(g, item, col, sh, n=None):
        if fail[0]:
            raise RuntimeError('gql: 502')
        moves.append((item, col))
    monkeypatch.setattr(stophook, 'move_card', move)
    g = board_g(pr_node(7, 'feat', board.READY))  # the fake board keeps the card in Ready
    rep = agent_report.Reporter(g=g, sh=calls.append, merges=lambda c, h: True,
                                pushed_head=lambda w: ('feat-v38', 'uncommitted'),
                                owner=lambda text, key, pr=None: owned.append((key, text)) or True)
    r = {'pr': 7, 'state': 'needs-input'}
    assert rep.post(r, wt, 'feat-v38', 'ITEM7', [3], 'question', 'Which port?', stophook.QUESTION_MARK)
    posted = [c for c in calls if c[2] == 'comment']
    assert len(posted) == 2 and moves == [] and len(owned) == 1 and 'the move to Needs Input' in owned[0][1]
    fail[0] = False
    assert rep.post(r, wt, 'feat-v38', 'ITEM7', [3], 'question', 'Which port?', stophook.QUESTION_MARK)
    assert moves == [('ITEM7', board.NEEDS_INPUT)]
    assert [c for c in calls if c[2] == 'comment'] == posted  # not posted twice
    assert 'moved the card to Needs Input now' in rep.lines[-1] and len(owned) == 1


def _reporter(g, calls, owned=None):
    return agent_report.Reporter(g=g, sh=calls.append, merges=lambda c, h: True,
                                 pushed_head=lambda w: ('feat-v38', 'uncommitted'),
                                 owner=(lambda t, k, pr=None: owned.append((k, t)) or True) if owned is not None
                                 else (lambda *a, **k: pytest.fail('no report')))


def test_a_duplicate_report_after_the_answer_does_not_move_the_card_back(wt, monkeypatch):
    """Codex on #171: the question went out and the card went to Needs Input. Michal answered and
    the card went back to In Progress. A duplicate report of that question moves nothing, posts
    nothing, and does_needs_input does not close the worker that got the answer."""
    on_copy(wt)
    moves, calls, closed = [], [], []
    monkeypatch.setattr(stophook, 'move_card', lambda g, item, col, sh, n=None: moves.append(col))
    rep = _reporter(board_g(pr_node(7, 'feat', board.IN_PROGRESS)), calls)
    r = {'pr': 7, 'state': 'needs-input', 'question': 'Which port?'}
    assert rep.post(r, wt, 'feat-v38', 'ITEM7', [3], 'question', 'Which port?', stophook.QUESTION_MARK)
    assert moves == [board.NEEDS_INPUT] and len(calls) >= 2
    posted = list(calls)
    rep = _reporter(board_g(pr_node(7, 'feat', board.IN_PROGRESS)), calls)  # answered: back in In Progress
    rep.close = lambda *a, **k: closed.append(1)
    rep.do_needs_input(r, wt, 'feat-v38', 'ITEM7', board.IN_PROGRESS, [3])
    assert moves == [board.NEEDS_INPUT] and calls == posted and closed == []
    assert '(answered): not moved again' in rep.lines[-1]


def test_an_old_question_with_only_post_marks_is_not_moved_again(wt, monkeypatch):
    """A question posted before the move marks existed: nothing says its move failed, so a
    duplicate report never moves the card (only MOVE_FAILED retries a move)."""
    on_copy(wt)
    monkeypatch.setattr(stophook, 'move_card', lambda *a, **k: pytest.fail('no move'))
    calls = []
    rep = _reporter(board_g(pr_node(7, 'feat', board.IN_PROGRESS)), calls)
    import hashlib
    key = f"q:feat-v38:{hashlib.sha1(b'Which port?').hexdigest()[:12]}"
    from tangentswarm import questioncard as qc
    for t in qc.targets(7, [3]):
        stophook._mark_seen(key + t[2])
    assert rep.post({'pr': 7, 'state': 'needs-input'}, wt, 'feat-v38', 'ITEM7', [3], 'question', 'Which port?',
                    stophook.QUESTION_MARK)
    assert calls == [] and rep.lines[-1] == '#7: this question was already posted'


def test_the_stop_hook_does_not_move_an_answered_question_back_on_a_post_retry(wt, tmp_path, monkeypatch):
    """The same class in the Stop hook: the move went through, the post failed, Michal answered
    (he saw the card in Needs Input) and the card went back to In Progress. The next Stop retries
    the post, but must not move the card back."""
    on_copy(wt)
    t = tmp_path / 't.jsonl'
    import json
    t.write_text(json.dumps({'type': 'assistant', 'message': {'role': 'assistant', 'content': [
        {'type': 'text', 'text': 'Should the button live in the toolbar?'}]}}) + '\n')
    moves, calls = [], []
    monkeypatch.setattr(stophook, 'move_card', lambda g, item, col, sh, n=None: moves.append(col))

    def sh(argv):
        if argv[2:3] == ['comment']:
            raise RuntimeError('gh: 502')
        calls.append(argv)
    fetch = lambda n, refresh=False: {'number': 7, 'title': 'T', 'body': 'Fixes #3\n\nA change.'}  # noqa: E731
    g = board_g(pr_node(7, 'feat', board.IN_PROGRESS))
    g['fetch'] = fetch
    with pytest.raises(RuntimeError):
        stophook.needs_input(wt, 'feat-v38', t, g=g, sh=sh, merges=lambda c, h: True)
    assert moves == [board.NEEDS_INPUT]
    g = board_g(pr_node(7, 'feat', board.IN_PROGRESS))  # answered: back in In Progress
    g['fetch'] = fetch
    line = stophook.needs_input(wt, 'feat-v38', t, g=g, sh=sh, merges=lambda c, h: True)
    assert moves == [board.NEEDS_INPUT] and '(answered): not moved again' in line


def test_an_already_posted_question_with_the_card_in_needs_input_does_nothing(wt, monkeypatch):
    on_copy(wt)
    monkeypatch.setattr(stophook, 'move_card', lambda *a, **k: pytest.fail('no move'))
    calls = []
    for col in (board.NEEDS_INPUT, board.HUMAN_REVIEW):
        g = board_g(pr_node(7, 'feat', col))
        rep = agent_report.Reporter(g=g, sh=calls.append, merges=lambda c, h: True,
                                    pushed_head=lambda w: ('feat-v38', 'uncommitted'),
                                    owner=lambda *a, **k: pytest.fail('no report'))
        for _ in (1, 2):  # the second one finds the comments posted: nothing more happens
            rep.post({'pr': 7, 'state': 'needs-input'}, wt, 'feat-v38', 'ITEM7', [3], 'question', 'Which?',
                     stophook.QUESTION_MARK)
        if col == board.NEEDS_INPUT:
            assert rep.lines[-1] == '#7: this question was already posted'


def test_needs_input_with_no_pr_at_all_tells_swarmbot(wt):
    owned = []
    g = board_g(pr_node(8, 'other', board.READY))
    r = W.do_needs_input(wt, 7, 'Which?', g=g, owner=lambda t, k, pr=None: owned.append((k, t)) or True,
                         accept=lambda *a, **k: pytest.fail('no PR: no report'))
    assert r['posted'] is False and 'swarmbot has the question' in r['why']
    assert len(owned) == 1 and 'Which?' in owned[0][1]


# -- Fix 2: a relay refused for a non-empty input -------------------------------------------------

NOT_EMPTY = "input buffer not positively empty (cursor line 'claude --resume abc')"


def test_a_non_empty_input_is_cleared_once_and_the_relay_tried_again():
    answers, cleared, out = [NOT_EMPTY, None], [], []
    why = slots.clear_and_retry(643, '%9', 'mn-643-x', lambda: answers.pop(0), lambda: cleared.append(1), out.append,
                                owner=lambda *a, **k: pytest.fail('no report'))
    assert why is None and cleared == [1] and 'cleared it once' in out[0]
    assert slots.load()['stuck'] == {}


def test_refused_again_marks_the_worker_stuck_and_reports_it_once():
    owned, cleared, out = [], [], []

    def owner(text, key, pr=None):
        owned.append((key, pr))
        return True
    why = slots.clear_and_retry(643, '%9', 'mn-643-x', lambda: NOT_EMPTY, lambda: cleared.append(1), out.append,
                                owner=owner)
    assert 'is stuck' in why and cleared == [1]
    assert slots.load()['stuck']['643']['pane'] == '%9' and owned == [('stuck:643:%9', 643)]
    assert slots.stuck_panes() == {'%9'}
    # the next relay does not type into the stuck pane again, and does not report again
    why = slots.clear_and_retry(643, '%9', 'mn-643-x', lambda: NOT_EMPTY, lambda: cleared.append(1), out.append,
                                owner=owner)
    assert 'is stuck' in why and cleared == [1] and len(owned) == 1
    # someone cleared it by hand: the relay goes through and the mark goes
    assert slots.clear_and_retry(643, '%9', 'mn-643-x', lambda: None, lambda: None, out.append) is None
    assert slots.load()['stuck'] == {}


def test_another_refusal_is_not_cleared():
    cleared = []
    why = slots.clear_and_retry(1, '%9', 'w', lambda: 'pane %9 is dead', lambda: cleared.append(1))
    assert why == 'pane %9 is dead' and cleared == []


def test_a_stuck_claude_is_not_a_live_worker(tmp_path):
    import json
    import os
    slots.SESSIONS.mkdir(parents=True, exist_ok=True)
    (slots.SESSIONS / f'{os.getpid()}.json').write_text(json.dumps(
        {'pid': os.getpid(), 'sessionId': 's', 'cwd': '/w/platform.x', 'tmux': 'agents:@1.%9'}))
    with slots.update() as st:
        st['stuck']['7'] = {'pane': '%9'}
    cl = slots.running(where=lambda cwd: True, branch_of=lambda cwd: 'x', alive=lambda pid: True)
    assert cl[0]['stuck'] is True
    assert slots.kinds([dict(cl[0], pr=7)], slots.load())['new'] == []
    c, why = slots.p6_worker('r', 'x', claudes=cl)
    assert c is None and 'is stuck' in why


def test_a_stuck_p6_claude_whose_input_is_empty_again_gets_the_relay_and_is_unstuck():
    """Codex on #171: tell_p6 must reach clear_and_retry for a stuck Claude, so that a pane
    that someone cleared by hand is unstuck. It only checks the pane: no clear, no second report."""
    cl = [dict(cwd='/h/ver/tangentswarm.feat', branch='feat', pane='%9', stuck=True)]
    with slots.update() as st:
        st['stuck']['tangentswarm#7'] = {'pane': '%9'}
    assert slots.p6_worker('tangentswarm', 'feat', claudes=cl)[0] is None  # not a live worker
    told = []

    def refuse(pane, text):
        raise RuntimeError(NOT_EMPTY)
    ok, why = slots.tell_p6('tangentswarm', 7, 'feat', 'hi', claudes=cl, tell=refuse,
                            clear=lambda: pytest.fail('a stuck pane is not cleared again'))
    assert not ok and 'is stuck' in why and 'tangentswarm#7' in slots.load()['stuck']
    ok, why = slots.tell_p6('tangentswarm', 7, 'feat', 'hi', claudes=cl, tell=lambda p, t: told.append((p, t)))
    assert ok and told == [('%9', 'hi')] and slots.load()['stuck'] == {}


def test_revive_clears_a_shell_with_an_unsent_line_once_then_resumes(tmp_path):
    from test_slots import FakeHost, FakeSP
    import subprocess
    w = tmp_path / 'platform.b7'
    subprocess.run(['git', 'init', '-q', '-b', 'b7', str(w)], check=True)
    sp, host = FakeSP(str(w), live={'pane': '%50', 'agent': None}), FakeHost()
    answers = [NOT_EMPTY, None]
    sp.idle_shell_problem = lambda h, p, wt: answers.pop(0) if answers else None
    keys = []
    host.run = lambda *argv, check=True: keys.append(argv)
    out = []
    assert slots.revive(7, 'go', out=out.append, sp=sp, host=host, claudes=[]) == 0
    assert keys == [('tmux', 'send-keys', '-t', '%50', 'C-e', 'C-u')] and host.told == [('%50', 'go')]


def test_revive_of_a_running_claude_with_typed_input_clears_retries_then_is_stuck(tmp_path, monkeypatch):
    from test_slots import FakeHost, FakeSP
    from tangentswarm import alerts
    owned = []
    monkeypatch.setattr(alerts, 'alert', lambda text, key, pr=None: owned.append(key) or True)
    sp, host = FakeSP(str(tmp_path), live={'pane': '%5', 'agent': 'claude'}), FakeHost()
    keys = []
    host.run = lambda *argv, check=True: keys.append(argv)

    def tell(pane, text):
        raise RuntimeError('%5: never reached an empty prompt (the user may be typing); nothing sent')
    host.tell = tell
    out = []
    assert slots.revive(7, 'go', out=out.append, sp=sp, host=host, claudes=[]) == 1
    assert len(keys) == 1 and owned == ['stuck:7:%5'] and 'is stuck' in out[-1]
    assert slots.revive(7, 'go', out=out.append, sp=sp, host=host, claudes=[]) == 1
    assert len(keys) == 1 and owned == ['stuck:7:%5']  # once


def test_attach_prs_and_p6_worker_find_a_worker_on_a_vN_copy():
    cl = [dict(cwd='/h/ver/platform.feat', branch='feat-v38', pane='%1'),
          dict(cwd='/h/ver/platform.other', branch='other', pane='%2')]
    prs = {7: {'branch': 'feat', 'col': board.READY}, 8: {'branch': 'other', 'col': board.IN_PROGRESS},
           9: {'branch': 'feat-v38', 'state': 'CLOSED'}}
    assert [(c['pr'], c['col']) for c in slots.attach_prs(cl, prs)] == [(7, board.READY), (8, board.IN_PROGRESS)]
    p6 = [dict(cwd='/h/ver/tangentswarm.feat', branch='feat-v2', pane='%3')]
    c, why = slots.p6_worker('tangentcode/tangentswarm', 'feat', claudes=p6)
    assert c['pane'] == '%3' and why is None


# -- Codex on #171: a worktree found by its folder also resumes ------------------------------------

def _repo(tmp_path, folder, branch):
    import subprocess
    w = tmp_path / folder
    subprocess.run(['git', 'init', '-q', '-b', 'b7', str(w)], check=True)
    subprocess.run(['git', '-C', str(w), '-c', 'user.name=t', '-c', 'user.email=t@e', 'commit', '-q',
                    '--allow-empty', '-m', 'x'], check=True)
    if branch != 'b7':
        subprocess.run(['git', '-C', str(w), 'checkout', '-q', '-b', branch], check=True)
    return str(w)


def _revive(w):
    from test_slots import FakeHost, FakeSP
    sp, host, out = FakeSP(w, live={'pane': '%50', 'agent': None}), FakeHost(), []
    rc = slots.revive(7, 'the answer', out=out.append, sp=sp, host=host, claudes=[])
    return rc, host, out


def test_the_answer_resumes_a_worker_parked_on_a_vN_copy(tmp_path):
    """needs_input closed the Claude of #7 in platform.b7 on b7-v38. The answer resumes it there
    (resolve() gives the PR branch b7; the worktree is #7's by its folder)."""
    w = _repo(tmp_path, 'platform.b7', 'b7-v38')
    slots.save({'parked': {'7': dict(session='sid-7', worktree=w)}, 'rework': {}})
    rc, host, out = _revive(w)
    assert rc == 0 and host.told == [('%50', 'the answer')] and host.typed
    assert slots.load()['rework']['7']['worktree'] == w


def test_a_worktree_assigned_to_pr_7_resumes_on_any_named_branch(tmp_path):
    w = _repo(tmp_path, 'platform.renamed', 'b7-v2')  # the folder does not match: the assignment counts
    slots.save({'parked': {'7': dict(session='sid-7', worktree=w)}, 'rework': {}})
    assert _revive(w)[0] == 0


@pytest.mark.parametrize('folder,branch,parked_as', [
    ('platform.other', 'b7-v38', None),   # not named after b7, not assigned: another worktree
    ('platform.b7', 'b7-v38', '9'),       # assigned to another PR: never resumed for #7
])
def test_a_worktree_of_another_pr_is_still_refused(tmp_path, folder, branch, parked_as):
    w = _repo(tmp_path, folder, branch)
    if parked_as:
        slots.save({'parked': {parked_as: dict(session='sid-9', worktree=w)}, 'rework': {}})
    rc, host, out = _revive(w)
    assert rc == 1 and host.typed == [] and f'is on {branch}, expected b7' in out[-1]


def test_a_detached_head_is_still_refused(tmp_path):
    import subprocess
    w = _repo(tmp_path, 'platform.b7', 'b7')
    subprocess.run(['git', '-C', w, 'checkout', '-q', '--detach'], check=True)
    rc, host, out = _revive(w)
    assert rc == 1 and host.typed == [] and 'a detached HEAD, expected b7' in out[-1]


def test_owns_worktree_follows_the_find_pr_order():
    assert stophook.owns_worktree('/h/ver/platform.feat', 7, 'feat', assigned=[])
    assert stophook.owns_worktree('/h/ver/platform.feat', 7, 'feat', assigned=[7])
    assert not stophook.owns_worktree('/h/ver/platform.feat', 7, 'feat', assigned=[9])  # assigned wins
    assert stophook.owns_worktree('/h/ver/platform.x', 7, 'feat', assigned=[7])
    assert not stophook.owns_worktree('/h/ver/platform.x', 7, 'feat', assigned=[])
    assert not stophook.owns_worktree('/h/ver/platform', 7, 'feat', assigned=[])
    assert stophook.owns_worktree('/h/ver/platform.a-b', 7, 'a/b', assigned=[])  # '/' becomes '-'
