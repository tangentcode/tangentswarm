"""tangentswarm #388: a held first start. The launch made the branch, the draft PR, the cards
and the worktree, then the worker gate held the start. The PR is marked as held (a record, a
label, one comment); sanity and the unpark read the record; the run again starts in the same
worktree with the same PR and takes the mark off. No network: every GitHub, git and tmux call
is a fake (test_tslaunch.World)."""
import threading

import pytest

from tangentswarm import board, launches, p6cap, tslaunch as L, parking, sanity
from tangentswarm import webhook as W

from test_tslaunch import METH, SLUG, TITLE as TITLE_, TS, World
from test_parking import Ex, P6B
from test_sanity import T0, node, pr, rules

WHY = 'load 6.1 on 4 cores (holds at 6.0)'


@pytest.fixture(autouse=True)
def gate_open(monkeypatch):
    """The host gate always admits here; each test holds the start with its own cap."""
    monkeypatch.setattr(p6cap, 'full', lambda *a, **k: None)


class Late(World):
    """The gate admits the first read, then holds once the worktree is made (load went up)."""

    def __init__(self, tmp_path, fail=(), **kw):
        super().__init__(tmp_path, **kw)
        self.tight = False
        self.fail = fail  # ('labels', 'comments'): those gh api writes fail

    def worktree(self, name, branch):
        self.tight = True
        return super().worktree(name, branch)

    def sh(self, argv, check=True):
        if argv[:2] == ['gh', 'api'] and '-X' in argv and any(f in argv[4] for f in self.fail):
            self.gh.append(argv)
            raise RuntimeError(f"gh api: HTTP 502 for {argv[4]}")
        return super().sh(argv, check=check)

    def run(self, **kw):
        return self.launcher(cap=lambda: WHY if self.tight else None, **kw).run()

    def api(self, method, tail):
        return [a for a in self.gh if a[:4] == ['gh', 'api', '-X', method] and a[4].endswith(tail)]


def mark(repo, pr, issue, why=WHY):
    """A held first start: the launch is in the held queue and its PR is marked."""
    L.hold(repo, issue, 'a title', why=why)
    L.mark_held_pr(repo, pr, issue, why)


def held_run(tmp_path, **kw):
    w = Late(tmp_path, **kw)
    with pytest.raises(L.AtCap, match='load 6.1'):
        w.run()
    return w


# -- gap 1: the PR is marked as held, with the reason ------------------------------------------

def test_a_hold_after_the_pr_was_made_marks_the_pr_with_a_record_a_label_and_a_comment(tmp_path):
    w = held_run(tmp_path)
    assert w.starts == [] and w.worktrees == [('tangentswarm', SLUG)]
    rec = L.held_pr(TS, 108)
    assert rec['issue'] == 98 and WHY in rec['why'] and rec['branch'] == SLUG
    assert rec['window'] == f'swarm-108-{SLUG}' and rec['worktree'] == f'/ver/tangentswarm.{SLUG}'
    assert L.held_prs() == {(TS, 108)}
    assert w.api('POST', '/labels')[-1][-1] == f'labels[]={L.HELD_LABEL}'
    comments = w.api('POST', '/comments')
    assert len(comments) == 1 and WHY in comments[0][-1] and f'swarm-108-{SLUG}' in comments[0][-1]
    assert f'{TS}#98' in L.held()  # the launch is in the held queue too


def test_a_run_again_still_held_posts_no_second_comment_and_updates_the_reason(tmp_path):
    """Class 5 (a duplicate hold): the second hold is idempotent."""
    w = held_run(tmp_path)
    w.tight = False
    made = len(w.worktrees)
    with pytest.raises(L.AtCap):  # held again, after make(): the same PR
        w.launcher(cap=lambda: 'load 7.0' if len(w.worktrees) > made else None).run()
    assert len(w.api('POST', '/comments')) == 1 and len(w.api('POST', '/labels')) == 1
    assert L.held_pr(TS, 108)['why'] == 'load 7.0'
    with pytest.raises(L.AtCap):  # held before make() (the early gate): only the reason changes
        w.launcher(cap=lambda: 'load 8.0').run()
    assert len(w.api('POST', '/comments')) == 1 and L.held_pr(TS, 108)['why'] == 'load 8.0'


def test_when_load_drops_the_run_again_starts_in_the_same_worktree_with_the_same_pr(tmp_path):
    w = held_run(tmp_path)
    w.tight = False
    w.launcher(cap=lambda: None).run()
    assert len([a for a in w.gh if a[:3] == ['gh', 'pr', 'create']]) == 1  # the PR is reused
    assert w.worktrees == [('tangentswarm', SLUG)] * 2  # the same worktree (ensure_worktree reuses it)
    assert w.starts == [(f'swarm-108-{SLUG}', f'/ver/tangentswarm.{SLUG}', str(tmp_path / 'briefs' /
                                                                              f'swarm-108-{SLUG}.md'))]
    assert L.held_pr(TS, 108) is None and L.held() == {}
    assert w.api('DELETE', f'/labels/{L.HELD_LABEL}')


def test_a_hold_before_anything_is_made_marks_no_pr(tmp_path):
    w = World(tmp_path)
    with pytest.raises(L.AtCap):
        w.launcher(cap=lambda: WHY).run()
    assert L.held_prs() == set() and not [a for a in w.gh if a[:2] == ['gh', 'api'] and '-X' in a]


def test_a_failed_label_or_comment_still_records_the_hold(tmp_path):
    """Class 3: the record is written first; a failed GitHub write is a note, not a lost hold."""
    w = Late(tmp_path, fail=('labels', 'comments'))
    with pytest.raises(L.AtCap):
        w.run()
    assert L.held_pr(TS, 108) is not None and f'{TS}#98' in L.held()


def test_a_start_that_fails_keeps_the_mark(tmp_path):
    """Class 3: the mark comes off only after a worker runs."""
    w = held_run(tmp_path)
    w.tight = False
    w._running = lambda pane: None  # the launch line was typed, but no Claude runs
    with pytest.raises(RuntimeError, match='no claude runs'):
        w.launcher(cap=lambda: None).run()
    assert L.held_pr(TS, 108) is not None
    assert not w.api('DELETE', f'/labels/{L.HELD_LABEL}')


def test_a_closed_issue_takes_the_mark_off(tmp_path):
    w = held_run(tmp_path)
    w.issue_state = 'CLOSED'
    w.launcher().run()
    assert L.held_prs() == set() and L.held() == {}


def test_the_same_pr_number_in_two_repos_does_not_collide(tmp_path):
    """Class 4: the record is keyed by repo."""
    mark(METH, 108, 5, 'load')
    held_run(tmp_path)
    assert L.held_prs() == {(TS, 108), (METH, 108)}
    L.unmark_held_pr(TS, 108)
    assert L.held_prs() == {(METH, 108)} and L.held_pr(TS, 108) is None


def test_two_writers_at_once_lose_no_mark():
    """Class 2: every write holds the lock across the read, the change and the write."""
    ts = [threading.Thread(target=L.mark_held_pr, args=(TS, n, n, 'load')) for n in range(1, 21)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert set(L.held(L.held_prs_file())) == {f'{TS}#{n}' for n in range(1, 21)}


# -- gap 3: sanity reads the mark --------------------------------------------------------------

def test_sanity_files_no_no_live_claude_for_a_held_pr(monkeypatch):
    from tangentswarm import slots
    monkeypatch.setattr(slots, 'load', lambda: {'unstarted': {}, 'queued': {}})
    monkeypatch.setattr(sanity, 'cards_from_board', lambda gql_, b: [])
    snap = {'prs': [node(79, board.IN_PROGRESS, draft=True, closes=[(43, ())]),
                    node(80, board.IN_PROGRESS, draft=True, closes=[(44, ())])],
            'issues': [node(43, board.ACTIVE, kind='Issue'), node(44, board.ACTIVE, kind='Issue')], 'at': T0}
    found = sanity.gather({'gql': None}, snap, T0, claudes=[], units=[], parked=[])
    assert sorted(rules(found)) == [('no-live-claude', 79), ('no-live-claude', 80)]
    repo = found[0]['repo']
    mark(repo, 79, 43, WHY)
    mark(METH if repo != METH else TS, 80, 44, WHY)  # class 4: another repo's #80 holds nothing
    assert rules(sanity.gather({'gql': None}, snap, T0, claudes=[], units=[], parked=[])) == [('no-live-claude', 80)]


# -- gap 2: the unpark reads the mark ------------------------------------------------------------

def test_an_unpark_of_a_held_pr_queues_no_wake():
    mark(TS, 73, 98, WHY)
    ex = Ex()
    ex.run(W.Action('unpark', 0, args=dict(node='PR_n', board=P6B.number)))
    assert ex.errors == [] and ex.queued == []
    assert any('first start is held' in x for x in ex.done)
    assert parking.intent(TS, 73) == 'wake'  # a waiting park still stops
    mark(METH, 74, 98, WHY)  # class 4: methodology #74 does not hold tangentswarm #74
    L.unmark_held_pr(TS, 73)
    ex.run(W.Action('unpark', 0, args=dict(node='PR_n', board=P6B.number)))
    assert ex.queued and ex.queued[-1]['mode'] == 'wake'


def test_a_queued_wake_of_a_held_pr_says_the_held_launch_starts_it(tmp_path):
    """Class 5: a wake queued before the hold was marked runs late; it says why nothing runs."""
    mark(TS, 73, 98, WHY)
    out = parking.execute(dict(op='park', mode='wake', repo=TS, pr=73, branch='fix-x'),
                          find_worker=lambda r, b: (None, 'none'), wake_fn=lambda p: 1 / 0)
    assert out['ok'] and 'first start is held' in out['note']
    out = parking.execute(dict(op='park', mode='wake', repo=METH, pr=73, branch='fix-x'),
                          find_worker=lambda r, b: (None, 'none'), wake_fn=lambda p: 1 / 0)
    assert out['ok'] and 'nothing parked' in out['note']


# -- Codex on PR #398: a mark counts only while its launch still waits to run again --------------

def failed_retry(tmp_path):
    """The held launch was queued again (retry_held took it off the held queue), then its
    start failed: no worker runs, and no retry is left. tangentswarm #372: a failed start
    after the PR is kept for a retry until INCOMPLETE_TRIES fails, so this is the last one."""
    w = held_run(tmp_path)
    w.tight = False
    L.drop_held(TS, 98)  # what retry_held does when it queues the launch
    w._running = lambda pane: None
    with pytest.raises(RuntimeError, match='no claude runs'):
        w.launcher(cap=lambda: None, fails=L.INCOMPLETE_TRIES - 1).run()
    assert L.held() == {} and L.held_pr(TS, 108, flying=set()) is None
    return w


def test_a_failed_retry_with_tries_left_keeps_the_mark_counting(tmp_path):
    """tangentswarm #372: the failed start is kept in the held queue (a launch incomplete),
    so a retry waits and the mark still holds."""
    w = held_run(tmp_path)
    w.tight = False
    L.drop_held(TS, 98)
    w._running = lambda pane: None
    with pytest.raises(RuntimeError, match='no claude runs'):
        w.launcher(cap=lambda: None).run()
    assert L.held()[f'{TS}#98']['fails'] == 1
    assert L.held_pr(TS, 108) is not None and L.held_prs() == {(TS, 108)}


def test_a_mark_with_no_retry_left_holds_nothing(tmp_path):
    failed_retry(tmp_path)
    assert L.held(L.held_prs_file())  # the mark is still there ...
    assert L.held_prs() == set() and L.held_pr(TS, 108) is None  # ... but it says no retry waits


def test_a_mark_whose_launch_is_in_the_spool_still_holds(tmp_path):
    """The window between retry_held and the run: the request in the spool is the retry."""
    held_run(tmp_path)
    L.drop_held(TS, 98)
    assert L.held_pr(TS, 108, flying={(TS, 98)}) is not None
    assert L.held_prs(flying={(TS, 98)}) == {(TS, 108)}
    assert L.held_prs(flying={(METH, 98)}) == set()  # class 4: methodology #98 is another launch
    L.queue(TS, 98, TITLE_)  # the real spool read
    assert L.held_prs() == {(TS, 108)}


def test_a_deferred_launch_not_from_the_held_queue_leaves_no_retry_and_holds_nothing(tmp_path):
    """Neighbor case: a launch that retry_held did not queue (no held_at) is deferred by
    admission. It keeps no held record, so an old mark holds nothing."""
    w = held_run(tmp_path)
    L.drop_held(TS, 98)
    w._admit = (False, 'MemAvailable low')
    with pytest.raises(L.Deferred):
        w.launcher(cap=lambda: None).run()
    assert L.held_prs() == set()


# -- tangentswarm #920: a held launch whose queued retry is deferred by admission ----------------

def requeue(w, now=None):
    """retry_held queues the held launch; returns the kwargs of its run (what execute gives)."""
    sent = []
    done, _ = L.retry_held(live=lambda: 0, flying=set, out=lambda s: None, now=now, host=ROOMY,
                           submit=lambda op, cwd, **k: sent.append(k) or {})
    assert done == [f'{TS}#98'] and L.held() == {}  # its record is off the held queue
    return {k: v for k, v in sent[0].items() if k in ('held_at', 'fails', 'by', 'allow', 'brief', 'after') and v}


def ROOMY():
    mb = p6cap.MB
    return {'current': None, 'avail': launches.AVAIL_MIN + 4 * p6cap.WORKER_MB * mb, 'load': [0.0], 'cpus': 64}


def sanity_rules(monkeypatch):
    """The findings of the sanity check with PR tangentswarm#108 in In Progress on Project 6."""
    from tangentswarm import slots
    monkeypatch.setattr(slots, 'load', lambda: {'unstarted': {}, 'queued': {}})
    monkeypatch.setattr(sanity, 'cards_from_board', lambda gql_, b: [
        pr(108, board.IN_PROGRESS, closes=None, repo=TS, b=b.number)] if b.number == P6B.number else [])
    return rules(sanity.gather({'gql': None}, {'prs': [], 'issues': [], 'at': T0}, T0, claudes=[], units=[], parked=[]))


def test_a_held_first_start_whose_queued_retry_is_deferred_goes_back_and_starts_later(tmp_path, monkeypatch):
    w = held_run(tmp_path)
    w.tight = False
    first = L.held()[f'{TS}#98']['at']
    for _ in range(2):  # class 5: deferred twice is the same as once
        kw = requeue(w)
        assert sanity_rules(monkeypatch) == [('no-live-claude', 108)]  # a lost launch is still found
        w._admit = (False, 'MemAvailable low')
        with pytest.raises(L.Deferred, match='goes back to the held queue'):
            w.launcher(cap=lambda: None, **kw).run()
        rec = L.held()[f'{TS}#98']
        assert rec['at'] == first and 'MemAvailable low' in rec['why']  # its first place
        assert 'fails' not in rec and 'not_before' not in rec  # not a fail: the next pass may queue it
        assert L.held_prs() == {(TS, 108)} and 'MemAvailable low' in L.held_pr(TS, 108)['why']
        assert sanity_rules(monkeypatch) == []
    assert w.starts == []
    kw = requeue(w)
    w._admit = (True, 'room')
    w.launcher(cap=lambda: None, **kw).run()
    assert len(w.starts) == 1 and L.held() == {} and L.held_prs() == set()
    assert len([a for a in w.gh if a[:3] == ['gh', 'pr', 'create']]) == 1  # the same PR


def test_a_deferred_retry_keeps_every_field_of_its_record_and_no_other_repos(tmp_path):
    """Class 4: methodology #98 is another launch. The fail count and the asker stay."""
    L.hold(TS, 98, TITLE_, now=1.0, why='at cap', fails=1, by='pull', allow=['x/y#3'])
    w = World(tmp_path, admit=(False, 'slice full'))
    kw = requeue(w)
    L.hold(METH, 98, 'meth work', now=5.0, why='at cap')
    with pytest.raises(L.Deferred):
        w.launcher(**kw).run()
    rec = L.held()[f'{TS}#98']
    assert (rec['at'], rec['fails'], rec['by'], rec['allow']) == (1.0, 1, 'pull', ['x/y#3'])
    assert L.held()[f'{METH}#98']['why'] == 'at cap' and w.writes() == []


def test_a_retry_of_an_issue_closed_meanwhile_is_not_put_back(tmp_path):
    """Class 1: the issue is read before admission, so a closed one leaves the queue."""
    w = held_run(tmp_path)
    kw = requeue(w)
    w.issue_state, w._admit = 'CLOSED', (False, 'slice full')
    w.launcher(**kw).run()
    assert L.held() == {} and L.held_prs() == set()


def test_after_a_failed_retry_sanity_flags_the_pr_and_the_unpark_queues_a_wake(tmp_path, monkeypatch):
    failed_retry(tmp_path)
    from tangentswarm import slots
    monkeypatch.setattr(slots, 'load', lambda: {'unstarted': {}, 'queued': {}})
    monkeypatch.setattr(sanity, 'cards_from_board', lambda gql_, b: [])
    snap = {'prs': [node(108, board.IN_PROGRESS, draft=True, closes=[(98, ())])],
            'issues': [node(98, board.ACTIVE, kind='Issue')], 'at': T0}
    found = sanity.gather({'gql': None}, snap, T0, claudes=[], units=[], parked=[])
    assert rules(found) == [('no-live-claude', 108)]
    L.mark_held_pr(TS, 73, 98, WHY)  # a mark with no retry: the unpark still queues its wake
    ex = Ex()
    ex.run(W.Action('unpark', 0, args=dict(node='PR_n', board=P6B.number)))
    assert ex.queued and ex.queued[-1]['mode'] == 'wake'
