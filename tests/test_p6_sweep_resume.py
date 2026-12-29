"""tangentswarm #710: the idle sweep resumes a parked Project 6 worker and its line goes in.

tangentswarm#619, bex#43 and bex#44: parking.wake resumed the session, but slots.p6_worker
(which reads Claude's session files) found no Claude right after the resume, so the sweep line
was never sent and the sweep logged 'no live Claude'. A minute later the fast pass parked the
idle worker again, with no record of why. Fake tmux, panes, sessions and board: no network."""
import functools

import pytest

from tangentswarm import board, brief, parking, slots, sweep

pytestmark = pytest.mark.usefixtures('swarm_made_trees')

SID = '825a14e9-f0e3-4f13-b781-61f9852cd1a4'
TS = 'tangentcode/tangentswarm'
BEX = 'tangentstorm/bex'
# the three PRs of the issue: (repo, PR, branch, parked pane)
CASES = [(TS, 619, 'register-self-hosted-ci', '%806'),
         (BEX, 43, 'add-c-wrapper-bdd', '%946'),
         (BEX, 44, 'port-extract-rust-sat', '%950')]


@pytest.fixture
def setup(tmp_path, monkeypatch):
    """bex is a swarm-flow repo here, p6_worker sees no Claude (the session file is not there
    yet), and the briefs go to tmp_path."""
    real = board.is_flow_repo
    monkeypatch.setattr(board, 'is_flow_repo', lambda repo: repo == BEX or real(repo))
    monkeypatch.setattr(brief, 'BRIEF_DIR', tmp_path / 'briefs')
    seen = []

    def no_session_file(repo, branch, claudes=None, **kw):
        seen.append((repo, branch))
        return None, f"no live Claude in a {repo} worktree on branch {branch}"
    monkeypatch.setattr(slots, 'p6_worker', no_session_file)
    return tmp_path


def parked_worker(tmp_path, repo, n, branch, pane):
    wt = tmp_path / 'ver' / f"{repo.split('/')[-1]}.{branch}"
    wt.mkdir(parents=True, exist_ok=True)
    t = parking.transcript(str(wt), SID)
    t.parent.mkdir(parents=True, exist_ok=True)
    t.write_text('{}\n')
    parking.append('park', session=SID, pane=pane, window=f"{repo.split('/')[-1]}-{n}-{branch}", cwd=str(wt),
                   branch=branch, repo=repo, pr=str(n))
    return str(wt)


def card(repo, n, branch):
    return dict(board=6, repo=repo, n=n, col=board.IN_PROGRESS, draft=True, branch=branch, head='a' * 40,
                url=f'https://github.com/{repo}/pull/{n}', reviews=0, labels=set(),
                issues=[(n + 1000, 'An issue')], issue_labels=set())


def sweep_resume(c, wake, tell, pane_claude):
    revive = functools.partial(slots.revive_p6, wake=wake, tell=tell, pane_claude=pane_claude)
    path = sweep.write_brief(c, 'parked', 'a draft with no pre-check')
    return sweep.resume(c, path, 'a draft with no pre-check', revive_p6=revive, can_resume=lambda c: True,
                        starter=lambda c, p: pytest.fail('a worker start next to a parked session')), path


def woke(log):
    def wake(pane):
        log.append(pane)
        return True, f"{pane}: resumed session {SID} in w"
    return wake


# -- the line goes in -------------------------------------------------------------------------------

@pytest.mark.parametrize('repo, n, branch, pane', CASES)
def test_the_sweep_resumes_a_parked_project_6_worker_and_sends_its_line(setup, repo, n, branch, pane):
    wt = parked_worker(setup, repo, n, branch, pane)
    woken, told = [], []
    (ok, note), path = sweep_resume(card(repo, n, branch), woke(woken), lambda p, t: told.append((p, t)),
                                    pane_claude=lambda p: wt if p == pane else None)
    assert ok and woken == [pane], note
    assert len(told) == 1 and told[0][0] == pane and str(path) in told[0][1]
    assert 'Coordinator: the idle sweep resumed you' in told[0][1]
    assert f"sent to the live Claude of {repo}#{n} in {pane}" in note
    assert parking.pending() == {}                          # nothing kept: it went in


def test_a_resume_in_a_fresh_window_sends_to_the_new_pane(setup):
    """parking.wake of a gone pane resumes in a new window: the line goes to that pane."""
    repo, n, branch, pane = CASES[0]
    wt = parked_worker(setup, repo, n, branch, pane)
    told = []
    (ok, note), _ = sweep_resume(card(repo, n, branch),
                                 lambda p: (True, f"{p}: resumed session {SID} in w (new pane %977)"),
                                 lambda p, t: told.append(p), pane_claude=lambda p: wt if p == '%977' else None)
    assert ok and told == ['%977'], note


def test_a_claude_in_a_subfolder_of_the_worktree_counts(setup):
    repo, n, branch, pane = CASES[1]
    wt = parked_worker(setup, repo, n, branch, pane)
    told = []
    (ok, _), _ = sweep_resume(card(repo, n, branch), woke([]), lambda p, t: told.append(p),
                              pane_claude=lambda p: wt + '/src')
    assert ok and told == [pane]


# -- no line went in: the refusal says why, and the line is kept ------------------------------------

def test_a_pane_that_runs_no_claude_in_the_worktree_is_not_told_and_the_line_is_kept(setup):
    """Class 1: the pane is read again after the resume. A Claude of another worktree there (or
    none) gets nothing; the line is kept as a held wake with the reason, so the worker is not
    parked again with no record, and the next sweep leaves the PR alone (no second line)."""
    repo, n, branch, pane = CASES[0]
    parked_worker(setup, repo, n, branch, pane)
    c = card(repo, n, branch)
    for other in ('/v/tangentswarm.other', None):
        (ok, note), _ = sweep_resume(c, woke([]), lambda p, t: pytest.fail('told the wrong Claude'),
                                     pane_claude=lambda p: other)
        assert ok and 'kept' in note and 'its pane runs no Claude in' in note
    rec = parking.pending()[f'{repo}#{n}']
    assert len(rec['texts']) == 1                           # the same line twice is kept once
    assert 'resumed, the line was not sent' in rec['why'] and rec['branch'] == branch
    assert sweep.waiting_test(st={}, p6flying=set())(c)     # a worker on its way: no second resume


def test_a_resumed_claude_whose_prompt_is_not_empty_is_named_and_kept(setup):
    """Expected 1: the refusal names the real reason (a full prompt or a dialog)."""
    repo, n, branch, pane = CASES[2]
    wt = parked_worker(setup, repo, n, branch, pane)

    def not_ready(p, t):
        raise RuntimeError(f"{p}: never reached an empty prompt (the user may be typing); nothing sent")
    (ok, note), _ = sweep_resume(card(repo, n, branch), woke([]), not_ready, pane_claude=lambda p: wt)
    assert ok and 'never reached an empty prompt' in note and 'kept' in note
    assert 'no live Claude' not in note
    rec = parking.pending()[f'{repo}#{n}']
    assert rec['not_ready_since'] and 'never reached an empty prompt' in rec['why']


def test_a_kept_line_is_sent_by_retry_held_once_the_prompt_is_empty(setup):
    """The kept line is not lost: retry_held resumes the session again (the fast pass parked
    it) and sends it, then the record is gone."""
    repo, n, branch, pane = CASES[0]
    parked_worker(setup, repo, n, branch, pane)
    (ok, _), _ = sweep_resume(card(repo, n, branch), woke([]), lambda p, t: pytest.fail('no Claude there'),
                              pane_claude=lambda p: None)
    assert ok and f'{repo}#{n}' in parking.pending()
    told, woken = [], []
    done, left = parking.retry_held(wake_fn=lambda p: woken.append(p) or (True, 'resumed'),
                                    tell_fn=lambda r, k, b, t: told.append((r, k, t)) or (True, 'sent'),
                                    out=lambda s: None, gate=lambda r, k: None)
    assert woken == [pane] and len(told) == 1 and told[0][:2] == (repo, n)
    assert done == [f'{repo}#{n}'] and left == 0


def test_a_failed_resume_keeps_nothing_and_says_why(setup):
    """Class 6: no resume, so no held line from this path (the sweep counts the failed try)."""
    repo, n, branch, pane = CASES[0]
    parked_worker(setup, repo, n, branch, pane)
    (ok, note), _ = sweep_resume(card(repo, n, branch), lambda p: (False, 'resume failed: no prompt'),
                                 lambda p, t: pytest.fail('nothing runs'), pane_claude=lambda p: pytest.fail('no pane read'))
    assert not ok and 'resume failed: no prompt' in note
    assert parking.pending() == {}


def test_without_keep_resumed_a_failed_send_is_not_kept(setup):
    """retry_held sends its kept lines through tell_p6 with no keep_resumed: a failed send there
    keeps retry_held's own record, and tell_p6 adds nothing (else retry_held would ack it)."""
    repo, n, branch, pane = CASES[0]
    parked_worker(setup, repo, n, branch, pane)
    ok, note = slots.tell_p6(repo, n, branch, 'go', tell=lambda p, t: pytest.fail('no Claude'), wake=woke([]),
                             pane_claude=lambda p: None)
    assert not ok and 'its pane runs no Claude' in note and parking.pending() == {}


def test_a_stuck_or_second_claude_is_never_replaced_by_the_pane_check(setup, monkeypatch):
    """Only 'no Claude seen' falls back to the pane: a stuck Claude or two Claudes on the branch
    keep their refusal."""
    repo, n, branch, pane = CASES[0]
    wt = parked_worker(setup, repo, n, branch, pane)
    monkeypatch.setattr(slots, 'p6_worker', lambda r, b, claudes=None, **kw: (None, f"2 live Claudes on branch {b}: a, b"))
    ok, note = slots.tell_p6(repo, n, branch, 'go', tell=lambda p, t: pytest.fail('told one of two'), wake=woke([]),
                             pane_claude=lambda p: wt)
    assert not ok and '2 live Claudes' in note


# -- the waiting test is by repo and PR -------------------------------------------------------------

def test_a_kept_line_holds_only_its_own_repo_and_pr():
    """Class 4: the same PR number in another repo is not held by it."""
    parking.hold_wake(TS, 43, 'x', text='go', why='resumed, the line was not sent')
    parking.hold_wake(BEX, 44, 'y', why='held: cap')            # a held wake with no line: not a kept line
    waiting = sweep.waiting_test(st={}, p6flying=set(), no_worker=lambda repo, branch: False)
    assert waiting(card(TS, 43, 'x'))
    assert not waiting(card(BEX, 43, 'x')) and not waiting(card(BEX, 44, 'y'))


def test_woken_claude_reads_the_new_pane_of_the_note_and_checks_the_worktree(tmp_path):
    wt = tmp_path / 'ver' / 'tangentswarm.x'
    wt.mkdir(parents=True)
    rec = dict(pane='%1', cwd=str(wt))
    seen = []

    def pc(p):
        seen.append(p)
        return str(wt)
    assert slots.woken_claude(rec, '%1: resumed session s in w (new pane %9)', pc) == dict(pane='%9', cwd=str(wt))
    assert slots.woken_claude(rec, '%1: resumed session s in w', pc) == dict(pane='%1', cwd=str(wt))
    assert seen == ['%9', '%1']
    assert slots.woken_claude(rec, 'x', lambda p: str(tmp_path / 'ver' / 'tangentswarm.xy')) is None
    assert slots.woken_claude(rec, 'x', lambda p: 1 / 0) is None
    assert slots.woken_claude(dict(pane='%1'), 'x', pc) is None
