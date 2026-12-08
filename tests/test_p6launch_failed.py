"""tangentswarm #420: a failed Project 6 launch from the timed pull is not silent, and the pull
does not queue it again every pass. A detached but clean plain checkout is put back on main.
No network: every launcher, MethBot POST and alert is a fake; git runs on throwaway repos."""
import os
import subprocess
import threading
import time

import pytest

from tangentswarm import alerts, board, p6cap, p6launch as L, p6merge as M, worktrees
from tangentswarm.worktrees import PlainOffMain, WorktreeError

TS = 'tangentcode/tangentswarm'
METH = 'tangentcode/methodology'
B6 = board.for_repo(TS)
DETACHED = ("REFUSING: /home/x/ver/tangentswarm is on a detached HEAD, but the plain checkout must "
            "stay on main. Move that work into a worktree (tangentswarm.<branch>) and `git switch main` there.")


class Fake:
    """A launcher that raises err (or runs), and counts its runs."""

    def __init__(self, err=None):
        self.err, self.runs = err, 0

    def __call__(self, repo, n, title, **kw):
        self.kw = kw
        return self

    def run(self):
        self.runs += 1
        if self.err:
            raise self.err
        return ['ok']


def methbot():
    posts = []
    return posts, (lambda *a, **k: alerts.tell_methbot(*a, post=posts.append, **k))


def timed_pull(issues, launcher, tell, alert=None, now=None, **kw):
    """One timed pull: each pick goes straight to execute, as the spool serves it."""
    queued = []

    def launch(i):
        queued.append(f"{i['repo']}#{i['number']}")
        L.execute({'repo': i['repo'], 'issue': i['number'], 'title': 't', 'after': {}, 'by': 'pull'},
                  launcher=launcher, tell=tell, alert=alert or (lambda text, key: True))
    res = M.backlog_pull(B6, gql=None, live=lambda: 0, inflight=set, backlog=lambda: list(issues), launch=launch,
                         backoff=(lambda: L.backing_off(now=now)) if now is not None else None, **kw)
    return res, queued


# -- the timed pull: one exception, no re-queue storm -----------------------------------------

def test_a_timed_pull_whose_launch_fails_tells_methbot_once_and_does_not_queue_it_again():
    posts, tell = methbot()
    f = Fake(WorktreeError(DETACHED))
    issues = [{'repo': TS, 'number': 414}]
    res, queued = timed_pull(issues, f, tell)
    assert queued == [f'{TS}#414'] and f.runs == 1
    assert len(posts) == 1 and posts[0]['kind'] == 'exception' and posts[0]['pr'] == 414
    assert posts[0]['repo'] == TS and posts[0]['head'] == L.fingerprint(f'WorktreeError: {DETACHED}')
    assert 'launch of issue' in posts[0]['reason'] and 'detached HEAD' in posts[0]['reason']
    for _ in range(5):  # five more timed pulls: the issue waits for its backoff
        res, queued = timed_pull(issues, f, tell)
        assert queued == [] and res['backoff'] == [f'{TS}#414']
    assert f.runs == 1 and len(posts) == 1
    assert f'1 in launch backoff: {TS}#414' in res['note']
    assert f'1 failed in the last {L.FAIL_WINDOW // 60} min' in res['note']


def test_the_launcher_gets_by_pull_so_a_held_launch_keeps_it():
    f = Fake()
    L.execute({'repo': TS, 'issue': 414, 'title': 't', 'by': 'pull'}, launcher=f)
    assert f.kw.get('by') == 'pull'


def test_after_the_backoff_the_same_error_is_tried_again_but_not_told_again(monkeypatch):
    monkeypatch.setattr(L, 'FAIL_BACKOFF', 600)  # #321: set here, and asserted on what is set
    monkeypatch.setattr(L, 'FAIL_BACKOFF_MAX', 600 * 8)
    posts, tell = methbot()
    f = Fake(WorktreeError(DETACHED))
    issues = [{'repo': TS, 'number': 414}]
    timed_pull(issues, f, tell)
    rec = L.held(L.failed_file())[f'{TS}#414']
    assert rec['count'] == 1 and rec['until'] == pytest.approx(rec['at'] + 600)
    res, queued = timed_pull(issues, f, tell, now=rec['until'] + 1)  # the backoff passed
    assert queued == [f'{TS}#414'] and f.runs == 2
    assert len(posts) == 1  # the same error: one exception per issue and error
    rec = L.held(L.failed_file())[f'{TS}#414']
    assert rec['count'] == 2 and rec['until'] == pytest.approx(rec['at'] + 1200)  # it doubles
    assert L.backoff_for(10) == 600 * 8  # and stops at the max


def test_another_error_is_told_and_starts_the_backoff_again(monkeypatch):
    monkeypatch.setattr(L, 'FAIL_BACKOFF', 600)
    posts, tell = methbot()
    issues = [{'repo': TS, 'number': 414}]
    timed_pull(issues, Fake(WorktreeError(DETACHED)), tell)
    rec = L.held(L.failed_file())[f'{TS}#414']
    timed_pull(issues, Fake(RuntimeError('gh pr create: boom')), tell, now=rec['until'] + 1)
    assert len(posts) == 2 and 'boom' in posts[1]['reason'] and posts[0]['head'] != posts[1]['head']
    assert L.held(L.failed_file())[f'{TS}#414']['count'] == 1


def test_numbers_in_an_error_do_not_make_a_new_error():
    a = "REFUSING: main in /x has diverged from origin/main (3 commits ahead, 5 behind) at abc1234"
    b = "REFUSING: main in /x has diverged from origin/main (4 commits ahead, 9 behind) at def5678"
    assert L.fingerprint(a) == L.fingerprint(b) != L.fingerprint('another error')
    assert len(L.fingerprint(a)) == 40  # tell_methbot needs a 40-char head


def test_a_launch_that_runs_takes_the_failed_record_off():
    posts, tell = methbot()
    issues = [{'repo': TS, 'number': 414}]
    timed_pull(issues, Fake(WorktreeError(DETACHED)), tell)
    assert L.backing_off() == {(TS, 414)}
    L.execute({'repo': TS, 'issue': 414, 'title': 't', 'by': 'pull'}, launcher=Fake())  # a launch by hand runs
    assert L.backing_off() == set() and L.held(L.failed_file()) == {}
    res, queued = timed_pull(issues, Fake(), tell)
    assert queued == [f'{TS}#414'] and 'failed in the last' not in res['note']


def test_a_failed_launch_records_nothing_as_launched():
    """Class 3: the failure is the outcome recorded; no 'launched' row and no clear."""
    from tangentswarm import eventdb
    L.execute({'repo': TS, 'issue': 414, 'by': 'pull'}, launcher=Fake(RuntimeError('x')),
              tell=lambda *a, **k: True)
    assert [r['action'] for r in eventdb.store().rows("source='p6launch'")] == ['failed']
    assert L.backing_off() == {(TS, 414)}


def test_a_deferred_launch_is_no_failure_and_tells_nobody():
    out = L.execute({'repo': TS, 'issue': 414, 'by': 'pull'}, launcher=Fake(L.Deferred('memory')),
                    tell=lambda *a, **k: pytest.fail('no MethBot POST'))
    assert out['ok'] is True and L.backing_off() == set()


def test_a_hand_launch_backs_off_but_tells_nobody():
    out = L.execute({'repo': TS, 'issue': 98}, launcher=Fake(RuntimeError('x')),
                    tell=lambda *a, **k: pytest.fail('no MethBot POST'))
    assert out['ok'] is False and L.backing_off() == {(TS, 98)}


def test_the_same_number_in_two_repos_does_not_collide():
    """Class 4: tangentswarm#120 failing never holds methodology#120 back."""
    L.note_failed(TS, 120, 'boom')
    res, queued = timed_pull([{'repo': METH, 'number': 120}, {'repo': TS, 'number': 120}], Fake(), lambda *a, **k: True)
    assert queued == [f'{METH}#120'] and res['backoff'] == [f'{TS}#120']
    L.clear_failed(METH, 120)
    assert L.backing_off() == {(TS, 120)}


def test_two_writers_at_once_lose_no_failed_record():
    """Class 2: the failed records are read, changed and written under one lock."""
    ts = [threading.Thread(target=L.note_failed, args=(TS, n, 'boom')) for n in range(20)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert L.backing_off() == {(TS, n) for n in range(20)}


def test_a_failure_while_the_pull_runs_is_read_right_before_the_picks():
    """Class 1: the backoff is read after the Backlog read, so a launch that failed meanwhile
    is not picked again."""
    def backlog():
        L.note_failed(TS, 414, 'boom')  # a launch of #414 fails while the Backlog is read
        return [{'repo': TS, 'number': 414}, {'repo': TS, 'number': 99}]
    queued = []
    M.backlog_pull(B6, gql=None, live=lambda: p6cap.LIVE_TARGET - 1, inflight=set, backlog=backlog,
                   launch=lambda i: queued.append(i['number']))
    assert queued == [99]


def test_a_backoff_that_cannot_be_read_pulls_nothing():
    def backoff():
        raise OSError('disk')
    queued = []
    res = M.backlog_pull(B6, gql=None, live=lambda: 0, inflight=set, backlog=lambda: [{'repo': TS, 'number': 1}],
                         launch=lambda i: queued.append(i), backoff=backoff)
    assert queued == [] and 'cannot read the failed launches' in res['note']


def test_the_note_counts_the_failed_launches_of_the_window(monkeypatch):
    monkeypatch.setattr(L, 'FAIL_WINDOW', 1200)
    import time
    now = time.time()
    L.note_failed(TS, 1, 'a', now=now - 60)
    L.note_failed(TS, 2, 'b', now=now - 600)
    L.note_failed(TS, 3, 'c', now=now - 5000)  # out of the window
    assert L.failed_since(now=now) == 2
    res, queued = timed_pull([{'repo': TS, 'number': 9}], Fake(), lambda *a, **k: True)
    assert queued == [f'{TS}#9']
    assert res['note'].startswith(f'Backlog pull: queued launches of {TS}#9 ')
    assert res['note'].endswith('(2 failed in the last 20 min)')


def test_the_pull_queues_with_by_pull(monkeypatch):
    seen = []
    L.queue(TS, 5, 't', by='pull', submit=lambda op, cwd, **kw: seen.append(kw) or {'queued': 'r1'})
    assert seen[0]['by'] == 'pull'
    calls = []
    monkeypatch.setattr(L, 'queue', lambda *a, **k: calls.append(k) or 'r2')
    M.p6launch_queue({'repo': TS, 'number': 5, 'title': 't'})
    assert calls[0]['by'] == 'pull'


def test_a_held_pull_launch_keeps_by_pull_when_it_is_queued_again(tmp_path):
    path = tmp_path / 'held.json'
    L.hold(TS, 414, 't', by='pull', path=path)
    L.hold(TS, 414, 't', path=path)  # held again: by is kept
    seen = []
    L.retry_held(path=path, live=lambda: 0, flying=set, out=lambda s: None,
                 submit=lambda op, cwd, **kw: seen.append(kw) or {'queued': 'r'})
    assert seen and seen[0]['by'] == 'pull'


# -- the plain checkout off main: one alert ----------------------------------------------------

def test_a_plain_checkout_off_main_is_one_alert_per_checkout_and_place():
    keys = []
    err = PlainOffMain(DETACHED, path='/home/x/ver/tangentswarm', where='detached@abc123abc123')
    alert = lambda text, key: keys.append(key) or alerts.alert(text, key, post=lambda p: True)  # noqa: E731
    for n in (414, 403):  # two issues fail on the same checkout
        L.execute({'repo': TS, 'issue': n, 'by': 'pull'}, launcher=Fake(err), tell=lambda *a, **k: True, alert=alert)
    assert keys == ['plain-off-main:/home/x/ver/tangentswarm:detached@abc123abc123'] * 2
    assert L.off_main(err, alert) is False  # sent once: the key is marked


def test_another_failure_is_no_off_main_alert():
    L.execute({'repo': TS, 'issue': 1, 'by': 'pull'}, launcher=Fake(RuntimeError('x')), tell=lambda *a, **k: True,
              alert=lambda text, key: pytest.fail('no alert'))


# -- the plain checkout: a clean detached HEAD is put back on main ----------------------------

def sh(*args, cwd):
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def w(tmp_path, monkeypatch):
    for k, v in {'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@example.com',
                 'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@example.com',
                 'GIT_CONFIG_GLOBAL': str(tmp_path / 'gitconfig'), 'GIT_CONFIG_NOSYSTEM': '1'}.items():
        monkeypatch.setenv(k, v)
    seed = tmp_path / 'seed'
    seed.mkdir()
    sh('git', 'init', '-q', '-b', 'main', cwd=seed)
    (seed / 'README').write_text('x')
    sh('git', 'add', '.', cwd=seed)
    sh('git', 'commit', '-q', '-m', 'one', cwd=seed)
    origin = tmp_path / 'origin.git'
    sh('git', 'clone', '-q', '--bare', str(seed), str(origin), cwd=tmp_path)
    top = tmp_path / 'ver'
    top.mkdir()
    sh('git', 'clone', '-q', str(origin), 'proj', cwd=top)
    other = tmp_path / 'other'
    sh('git', 'clone', '-q', str(origin), str(other), cwd=tmp_path)
    (other / 'NEW').write_text('y')
    sh('git', 'add', '.', cwd=other)
    sh('git', 'commit', '-q', '-m', 'two', cwd=other)
    sh('git', 'push', '-q', 'origin', 'main', cwd=other)  # origin/main moves on
    monkeypatch.setenv('TANGENTSWARM_AGENT_ROOT', str(top))
    monkeypatch.setattr(worktrees, '_all_panes', lambda: [])
    return str((top / 'proj').resolve()), str(origin)


def test_a_clean_detached_plain_checkout_is_put_back_on_main(w):
    repo, _ = w
    sh('git', 'fetch', '-q', 'origin', cwd=repo)
    sh('git', 'checkout', '-q', 'origin/main', cwd=repo)  # the Dec 8 cause
    assert sh('git', 'branch', '--show-current', cwd=repo) == ''
    out = worktrees.ensure_worktree('proj', 'feat')
    assert sh('git', 'branch', '--show-current', cwd=repo) == 'main'
    assert sh('git', 'rev-parse', 'HEAD', cwd=repo) == sh('git', 'rev-parse', 'origin/main', cwd=repo)
    assert os.path.isdir(out['path'] if isinstance(out, dict) else out)


def test_a_dirty_detached_plain_checkout_is_refused_and_left_alone(w):
    repo, _ = w
    sh('git', 'checkout', '-q', '--detach', 'HEAD', cwd=repo)
    with open(os.path.join(repo, 'README'), 'w') as f:
        f.write('local edit')
    with pytest.raises(PlainOffMain, match='detached HEAD.*must stay on main') as e:
        worktrees.ensure_worktree('proj', 'feat')
    assert e.value.path == repo and e.value.where.startswith('detached@')
    assert sh('git', 'branch', '--show-current', cwd=repo) == ''


def test_a_detached_head_with_its_own_commit_is_refused(w):
    repo, _ = w
    sh('git', 'checkout', '-q', '--detach', 'HEAD', cwd=repo)
    with open(os.path.join(repo, 'LOCAL'), 'w') as f:
        f.write('z')
    sh('git', 'add', '.', cwd=repo)
    sh('git', 'commit', '-q', '-m', 'local only', cwd=repo)
    with pytest.raises(PlainOffMain):
        worktrees.ensure_worktree('proj', 'feat')
    assert sh('git', 'branch', '--show-current', cwd=repo) == ''  # the commit is not left behind


def test_a_plain_checkout_on_another_branch_is_not_switched(w):
    repo, _ = w
    sh('git', 'switch', '-q', '-c', 'wip', cwd=repo)
    with pytest.raises(PlainOffMain, match='is on wip'):
        worktrees.ensure_worktree('proj', 'feat')
    assert sh('git', 'branch', '--show-current', cwd=repo) == 'wip'


def test_a_local_main_that_diverged_is_not_switched_to(w):
    repo, _ = w
    with open(os.path.join(repo, 'LOCAL'), 'w') as f:
        f.write('z')
    sh('git', 'add', '.', cwd=repo)
    sh('git', 'commit', '-q', '-m', 'local main only', cwd=repo)
    sh('git', 'checkout', '-q', 'HEAD~1', cwd=repo)  # detached on a commit of origin/main
    with pytest.raises(PlainOffMain):
        worktrees.ensure_worktree('proj', 'feat')
    assert sh('git', 'branch', '--show-current', cwd=repo) == ''


# -- Codex on PR #433: every hold path keeps by 'pull' -----------------------------------------

def _hold_paths():
    from tangentswarm import gqlmeter

    def cap(lz):
        with pytest.raises(L.AtCap):
            lz.held('at the cap')

    def rate(lz):
        with pytest.raises(L.RateHeld):
            lz.rate_held(gqlmeter.RateLimited('GraphQL rate limit', time.time() + 600))

    def incomplete(lz):
        lz.pr = 7
        lz.incomplete(RuntimeError('no worker after the start'))
    return {'cap': cap, 'rate': rate, 'incomplete': incomplete}


@pytest.mark.parametrize('kind', ['cap', 'rate', 'incomplete'])
def test_every_hold_path_keeps_by_pull_for_the_retry(kind):
    """Root cause: the held record was written in three places, and only the cap hold kept by.
    Now all three go through P6Launcher.keep; the retry then queues the launch with by 'pull'."""
    lz = L.P6Launcher(TS, 414, 't', by='pull')
    _hold_paths()[kind](lz)
    assert L.held()[f'{TS}#414'].get('by') == 'pull'
    seen = []
    L.retry_held(live=lambda: 0, flying=set, out=lambda s: None, now=time.time() + 3600,
                 submit=lambda op, cwd, **kw: seen.append(kw) or {'queued': 'r'})
    assert seen and seen[0]['by'] == 'pull'


@pytest.mark.parametrize('kind', ['cap', 'rate', 'incomplete'])
def test_a_hold_with_no_pull_writes_no_by(kind):
    lz = L.P6Launcher(TS, 414, 't')
    _hold_paths()[kind](lz)
    assert 'by' not in L.held()[f'{TS}#414']


def test_a_held_pull_launch_that_fails_on_its_retry_tells_methbot():
    """The case Codex named: a timed pull launch is held, queued again by retry_held, then fails
    with no merge. The request carries by 'pull', so MethBot gets the exception."""
    from tangentswarm import gqlmeter
    lz = L.P6Launcher(TS, 414, 't', by='pull')
    with pytest.raises(L.RateHeld):
        lz.rate_held(gqlmeter.RateLimited('GraphQL rate limit', time.time() + 600))
    reqs = []
    L.retry_held(live=lambda: 0, flying=set, out=lambda s: None, now=time.time() + 3600,
                 submit=lambda op, cwd, **kw: reqs.append(kw) or {'queued': 'r'})
    posts, tell = methbot()
    L.execute(reqs[0], launcher=Fake(WorktreeError(DETACHED)), tell=tell, alert=lambda text, key: True)
    assert len(posts) == 1 and posts[0]['pr'] == 414 and posts[0]['kind'] == 'exception'


# -- Codex on PR #433: a broken failed-state file fails closed ----------------------------------

@pytest.mark.parametrize('text', ['{not json', '[1, 2]'])
def test_a_broken_failed_file_stops_the_pull(text):
    L.failed_file().parent.mkdir(parents=True, exist_ok=True)
    L.failed_file().write_text(text)
    with pytest.raises(ValueError):
        L.backing_off()
    queued = []
    res = M.backlog_pull(B6, gql=None, live=lambda: 0, inflight=set, backlog=lambda: [{'repo': TS, 'number': 1}],
                         launch=lambda i: queued.append(i))
    assert queued == [] and 'cannot read the failed launches' in res['note'] and not res['ran']


def test_an_unreadable_failed_file_stops_the_pull(monkeypatch):
    real = L.Path.read_text

    def read_text(self, *a, **k):
        if self.name == L.failed_file().name:
            raise PermissionError('denied')
        return real(self, *a, **k)
    monkeypatch.setattr(L.Path, 'read_text', read_text)
    queued = []
    res = M.backlog_pull(B6, gql=None, live=lambda: 0, inflight=set, backlog=lambda: [{'repo': TS, 'number': 1}],
                         launch=lambda i: queued.append(i))
    assert queued == [] and 'cannot read the failed launches' in res['note']


def test_a_missing_failed_file_is_no_backoff():
    assert not L.failed_file().exists() and L.backing_off() == set() and L.failed_since() == 0


@pytest.mark.parametrize('write', ['note', 'clear'])
def test_a_writer_never_writes_over_a_broken_failed_file(write):
    """Neighbor: note_failed and clear_failed read strictly too, so a broken file is not
    replaced by one record (which would drop every other backoff and hide the break)."""
    L.failed_file().parent.mkdir(parents=True, exist_ok=True)
    L.failed_file().write_text('{not json')
    with pytest.raises(ValueError):
        L.note_failed(TS, 1, 'boom') if write == 'note' else L.clear_failed(TS, 1)
    assert L.failed_file().read_text() == '{not json'
