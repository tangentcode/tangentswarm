"""tangentswarm #868: a worker start that fails wakes swarmbot once per cause. On 2026-12-22 an
untracked directory in ~/ver/platform stopped four PRs for hours, and only a log line said so.
No network: the launch, the wake POST and gh are fakes."""
import json
import threading

import pytest

from tangentswarm import launcher as L, launches, slots, startfail, webhook, worktrees

REPO = L.REPO
DIRTY = ("missing /home/u/ver/platform.{b}: WorktreeError: REFUSING: /home/u/ver/platform has uncommitted "
         "changes, so it cannot be fast-forwarded to origin/main:\n  ?? 883/")
PRS = {1244: 'timeline-keyframes', 1245: 'avo-add/scene', 1247: 'gs-ui', 1250: 'avo-preview'}


class Wake:
    """A fake stall.wake_now: keeps each wake, answers ok."""
    def __init__(self, ok=True):
        self.ok, self.sent = ok, []

    def __call__(self, text, key, **k):
        self.sent.append((text, key, k))
        return self.ok


@pytest.fixture
def waiting():
    for n, b in PRS.items():
        slots.unstarted_add(n, branch=b, brief='/b', issue=n - 1000, setup='done')


def fail(n, error=DIRTY, **k):
    return startfail.failed(REPO, n, PRS[n], error.format(b=PRS[n].replace('/', '-')), **k)


def test_one_dirty_checkout_is_one_wake_that_names_the_repo_the_prs_and_the_error(waiting):
    wake = Wake()
    for _ in range(3):
        for n in PRS:
            fail(n, wake=wake)
    assert len(wake.sent) == 1
    text, _, k = wake.sent[0]
    assert REPO in text and all(f'#{n}' in text for n in PRS)
    assert DIRTY.format(b=PRS[1244]) in text
    assert k['pr'] == 1244 and k['repo'] == REPO


def test_a_changed_list_of_dirty_files_is_the_same_cause(waiting):
    wake = Wake()
    fail(1244, wake=wake)
    fail(1244, DIRTY + '\n  ?? other.png', wake=wake)
    assert len(wake.sent) == 1


@pytest.mark.parametrize('cls', [worktrees.WorktreeError, *worktrees.WorktreeError.__subclasses__()])
def test_each_kind_of_worktree_error_wakes_at_the_first_failure(waiting, monkeypatch, cls):
    monkeypatch.setattr(startfail, 'FAIL_N', 5)
    wake = Wake()
    fail(1244, f'missing /x: {cls.__name__}: REFUSING', wake=wake)
    assert len(wake.sent) == 1


def test_another_error_wakes_after_n_failures_of_one_pr_in_a_row(waiting, monkeypatch):
    monkeypatch.setattr(startfail, 'FAIL_N', 3)
    wake = Wake()
    fail(1244, 'boom', wake=wake)
    fail(1245, 'boom', wake=wake)  # another PR: its own count
    fail(1244, 'boom', wake=wake)
    assert wake.sent == []
    fail(1244, 'boom', wake=wake)
    fail(1244, 'boom', wake=wake)
    assert len(wake.sent) == 1 and '#1245' in wake.sent[0][0]


def test_a_start_that_worked_between_two_failures_resets_the_count(waiting, monkeypatch):
    monkeypatch.setattr(startfail, 'FAIL_N', 2)
    wake = Wake()
    fail(1244, 'boom', wake=wake)
    startfail.started(REPO, 1244)
    fail(1244, 'boom', wake=wake)
    assert wake.sent == []


def test_the_next_failure_wakes_again_after_a_start_worked(waiting):
    wake = Wake()
    fail(1244, wake=wake)
    fail(1245, wake=wake)
    startfail.started(REPO, 1245)
    fail(1247, wake=wake)
    assert len(wake.sent) == 2


def test_a_start_of_a_pr_that_the_cause_did_not_stop_keeps_the_alert(waiting):
    """A PR whose worktree exists starts while the base checkout is still dirty."""
    wake = Wake()
    fail(1244, wake=wake)
    startfail.started(REPO, 1250)
    fail(1244, wake=wake)
    assert len(wake.sent) == 1


def test_a_cause_that_lasts_is_told_again_after_the_remind_time(waiting, monkeypatch):
    monkeypatch.setattr(startfail, 'REMIND', 100)
    wake, t = Wake(), [1000.0]
    for t[0] in (1000.0, 1099.0, 1100.0):
        fail(1244, wake=wake, now=lambda: t[0])
    assert len(wake.sent) == 2


@pytest.mark.parametrize('raises', [False, True])
def test_a_wake_that_failed_is_tried_again_at_the_next_failure(waiting, raises):
    """Classes 3 and 6: the outcome is recorded, not the attempt, and the claim is released."""
    def bad(*a, **k):
        if raises:
            raise OSError('down')
        return False
    fail(1244, wake=bad)
    c, = startfail.load()[REPO]['causes'].values()
    assert 'told' not in c and 'claim' not in c
    wake = Wake()
    fail(1244, wake=wake)
    assert len(wake.sent) == 1


def test_a_start_that_works_during_the_post_leaves_the_alert_cleared(waiting):
    """Class 1: the state changes between the claim and the mark."""
    def slow(*a, **k):
        startfail.started(REPO, 1244)
        return True
    fail(1244, wake=slow)
    wake = Wake()
    fail(1244, wake=wake)
    assert len(wake.sent) == 1


def test_starts_that_fail_at_the_same_time_send_one_wake(waiting):
    """Class 2: each start runs in its own process; here each in its own thread."""
    gate, wake = threading.Barrier(len(PRS)), Wake()

    def go(n):
        gate.wait()
        fail(n, wake=wake)
    ts = [threading.Thread(target=go, args=(n,)) for n in PRS]
    [x.start() for x in ts]
    [x.join(30) for x in ts]
    assert len(wake.sent) == 1
    c, = startfail.load()[REPO]['causes'].values()
    assert set(c['prs']) == {str(n) for n in PRS}


def test_a_lost_claim_ends(waiting):
    with startfail.update() as d:
        key = startfail.cause_key(REPO, 1244, PRS[1244], DIRTY.format(b=PRS[1244]))
        d[REPO] = {'counts': {}, 'causes': {key: {'prs': {'1244': 1000.0}, 'claim': 1000.0}}}
    wake = Wake()
    fail(1244, wake=wake, now=lambda: 1000.0 + startfail.CLAIM_MAX - 1)
    assert wake.sent == []
    fail(1244, wake=wake, now=lambda: 1000.0 + startfail.CLAIM_MAX)
    assert len(wake.sent) == 1


def test_the_same_pr_number_in_two_repos_does_not_collide(waiting):
    wake = Wake()
    fail(1244, wake=wake)
    startfail.started('tangentcode/other', 1244)
    startfail.failed('tangentcode/other', 1244, PRS[1244], 'x: WorktreeError: y', wake=wake)
    startfail.started('tangentcode/other', 1244)
    fail(1244, wake=wake)
    assert [k['repo'] for _, _, k in wake.sent] == [REPO, 'tangentcode/other']


def test_a_pr_that_waits_for_no_start_is_not_counted_and_leaves_its_cause(waiting):
    """A late failure of a closed PR; and a closed PR is not named in the next wake."""
    wake = Wake(ok=False)
    fail(1244, wake=wake)
    slots.unstarted_done(1244)
    assert 'not counted' in fail(1244, wake=wake)
    fail(1245, wake=wake)
    assert len(wake.sent) == 2 and '#1244' not in wake.sent[1][0]


def test_a_brief_line_that_was_not_sent_is_not_a_failed_start(waiting):
    slots.brief_pending(1244, '%9', None, '/b')
    wake = Wake()
    fail(1244, wake=wake)
    assert wake.sent == []


def test_an_unreadable_state_file_is_an_empty_one(waiting):
    startfail.state_file().write_text('{')
    wake = Wake()
    fail(1244, wake=wake)
    assert len(wake.sent) == 1


# -- the launcher ------------------------------------------------------------------------------

LAUNCHER = L.Launcher  # the real class: use_launch replaces the module's name


class Run:
    def __call__(self, argv, **k):
        class R:
            returncode, stderr = 0, ''
            stdout = 'OPEN' if argv[:3] == ['gh', 'pr', 'view'] else '' if argv[0] == 'gh' else 'claude'  # #1029: a plain card
        return R()


@pytest.fixture
def posts(monkeypatch):
    """The payloads of the real wake_now, with a fake POST."""
    got = []

    def post(payload, **k):
        assert k.get('background') is False  # a spool process ends before a queued POST is sent
        got.append(payload)
        return True
    monkeypatch.setattr(webhook, 'post_wake', post)
    return got


def use_launch(monkeypatch, answer):
    monkeypatch.setattr(launches, 'claude_live', lambda branch: None)
    monkeypatch.setattr(L, 'Launcher', lambda: LAUNCHER(g={}, run=Run(), launch=lambda branch, pr, brief: answer(branch)))


def test_the_start_op_wakes_once_and_again_after_a_start_worked(waiting, posts, monkeypatch):
    many = '\n'.join(f'  ?? screenshots/{i}.png' for i in range(40))  # longer than the log line keeps
    use_launch(monkeypatch, lambda b: ('refused', {'refused': DIRTY.format(b=b) + '\n' + many, 'branch': b}))
    for n in (1244, 1247, 1244):
        with pytest.raises(RuntimeError, match='swarm-start-scoped refused'):
            L.execute_start({'pr': n})
    assert len(posts) == 1
    assert posts[0]['kind'] == 'exception' and posts[0]['pr'] == 1244
    assert 'WorktreeError: REFUSING' in posts[0]['why'] and 'screenshots/39.png' in posts[0]['why']
    assert '1244' in slots.load()['unstarted']  # the start retry still has it

    use_launch(monkeypatch, lambda b: ('launched', {'window': 'w', 'pane': '%9'}))
    assert L.execute_start({'pr': 1244})['ok']
    use_launch(monkeypatch, lambda b: ('refused', {'refused': DIRTY.format(b=b), 'branch': b}))
    with pytest.raises(RuntimeError):
        L.execute_start({'pr': 1247})
    assert len(posts) == 2


def test_a_memory_hold_is_not_a_failed_start_and_does_not_clear_the_alert(waiting, posts, monkeypatch):
    use_launch(monkeypatch, lambda b: ('held', {'held': True, 'window': 'w'}))
    L.execute_start({'pr': 1244})
    assert posts == [] and startfail.load() == {}
    use_launch(monkeypatch, lambda b: ('refused', {'refused': DIRTY.format(b=b)}))
    for hold in (False, True):
        if hold:
            use_launch(monkeypatch, lambda b: ('held', {'held': True, 'window': 'w'}))
            L.execute_start({'pr': 1244})
            use_launch(monkeypatch, lambda b: ('refused', {'refused': DIRTY.format(b=b)}))
        with pytest.raises(RuntimeError):
            L.execute_start({'pr': 1244})
    assert len(posts) == 1


def test_a_first_launch_whose_start_fails_wakes_too(posts, monkeypatch, tmp_path):
    lz = L.Launcher(g={}, run=Run(), git_dir=tmp_path,
                    launch=lambda branch, pr, brief: ('refused', {'refused': DIRTY.format(b=branch)}))
    monkeypatch.setattr(slots, 'capacity', lambda mine=0: (1, ''))
    for name, value in (('agent', 'claude'), ('pick_branch', 'feat'), ('builds_on', None), ('branch', 'branch'),
                        ('draft_pr', (601, 'PR #601')), ('setup', ('/b', []))):
        monkeypatch.setattr(lz, name, lambda *a, _v=value, **k: _v)
    with pytest.raises(RuntimeError):
        lz.launch(412, 't')
    assert len(posts) == 1 and posts[0]['pr'] == 601 and '#601' in posts[0]['why']


def test_the_state_file_is_json_by_repo(waiting):
    fail(1244, wake=Wake())
    assert list(json.loads(startfail.state_file().read_text())) == [REPO]
