"""proc: every gate subprocess has a hard timeout; a hang becomes a normal failure."""
import json
import subprocess

import pytest

from tangentswarm import proc


def test_a_hang_raises_with_check_and_says_so_on_stderr(capsys):
    with pytest.raises(RuntimeError, match='timed out after 1s: sleep 30'):
        proc.sh('sleep', '30', timeout=1)
    assert 'hr-gate: timed out after 1s: sleep 30' in capsys.readouterr().err


def test_a_hang_without_check_returns_124():
    r = proc.sh('sleep', '30', check=False, timeout=1, who='flow-status')
    assert r.returncode == proc.TIMED_OUT == 124
    assert r.stderr == 'flow-status: timed out after 1s: sleep 30'


def test_the_default_timeout_is_always_set():
    seen = {}

    def run(a, **k):
        seen.update(k)
        return subprocess.CompletedProcess(a, 0, 'ok', '')
    assert proc.sh('git', 'fetch', run=run).stdout == 'ok'
    assert seen['timeout'] == proc.SH_TIMEOUT > 0


def test_a_failure_with_check_raises_with_stderr():
    with pytest.raises(RuntimeError, match='bad thing'):
        proc.sh('sh', '-c', 'echo bad thing >&2; exit 3')
    assert proc.sh('sh', '-c', 'exit 3', check=False).returncode == 3


def test_commit_tree_makes_a_merge_commit_with_two_parents(tmp_path, monkeypatch):
    for k in ('GIT_AUTHOR_NAME', 'GIT_AUTHOR_EMAIL', 'GIT_COMMITTER_NAME', 'GIT_COMMITTER_EMAIL'):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv('HOME', str(tmp_path))  # no user identity: commit_env must supply one
    g = str(tmp_path / 'r.git')
    subprocess.run(['git', 'init', '--bare', '-q', g], check=True)
    tree = proc.sh('git', '--git-dir', g, 'mktree', check=True).stdout.strip()
    a = proc.commit_tree(g, tree, msg='a')
    b = proc.commit_tree(g, tree, msg='b')
    m = proc.commit_tree(g, tree, a, b)
    parents = proc.sh('git', '--git-dir', g, 'rev-list', '--parents', '-n1', m).stdout.split()[1:]
    assert parents == [a, b]


def test_commit_tree_timeout_is_a_runtime_error():
    def run(a, **k):
        raise subprocess.TimeoutExpired(a, k['timeout'])
    with pytest.raises(RuntimeError, match='exit 124'):
        proc.commit_tree('g', 't', 'a', 'b', run=run)


# -- tangentswarm #957: a commit never changes, so one process reads it once -------------------

SHA = 'c' * 40


@pytest.fixture
def child(monkeypatch):
    """The calls that start a child process; each answers with rc and, by default, the
    commit that was asked for and its own number."""
    calls = []

    def run(args, **kw):
        calls.append(list(args))
        good = json.dumps({'sha': args[-1].rsplit('/', 1)[-1], 'read': len(calls)})
        return subprocess.CompletedProcess(args, child.rc, child.bad.pop(0) if child.bad else good, '')
    child.rc, child.bad = 0, []
    monkeypatch.setattr(proc, '_run_group', run)
    monkeypatch.setattr(proc, '_commits', {})
    child.calls = calls
    return child


def read_no(repo='o/r'):
    """The number of the read that answered."""
    return json.loads(proc.sh('gh', 'api', f'repos/{repo}/commits/{SHA}').stdout)['read']


def test_a_commit_is_read_once_in_a_process(child):
    assert [read_no(), read_no()] == [1, 1] and len(child.calls) == 1


def test_the_same_sha_in_two_repos_is_two_reads(child):
    """Class 4: the key holds owner/repo."""
    assert [read_no('o/r'), read_no('o/fork')] == [1, 2]


def test_a_failed_commit_read_is_not_kept(child):
    """Class 3: only a good answer is kept."""
    child.rc = 1
    assert proc.sh('gh', 'api', f'repos/o/r/commits/{SHA}', check=False).returncode == 1
    child.rc = 0
    assert read_no() == 2


@pytest.mark.parametrize('bad', ['', '{"sha": "ccc', 'null', '[]', '{"message": "Server Error"}',
                                 json.dumps({'sha': 'd' * 40})])
def test_an_answer_that_is_not_the_commit_is_not_kept(child, bad):
    """Codex on PR #961: exit 0 with a truncated, empty or other answer. The next read asks again."""
    child.bad = [bad]
    assert proc.sh('gh', 'api', f'repos/o/r/commits/{SHA}').stdout == bad
    assert [read_no(), read_no()] == [2, 2]


def test_a_truncated_commit_answer_is_retried_by_read_json(child):
    child.bad = ['{"sha": "ccc']
    got = proc.read_json('gh', 'api', f'repos/o/r/commits/{SHA}', sleep=lambda s: None, backoff=(1, 1))
    assert got == {'sha': SHA, 'read': 2} and len(child.calls) == 2


@pytest.mark.parametrize('args', [
    (f'repos/o/r/commits/{SHA}/status',), (f'repos/o/r/commits/{SHA}/check-runs?per_page=100',),
    ('repos/o/r/commits/main',), (f'repos/o/r/commits/{SHA[:8]}',), ('-X', 'POST', f'repos/o/r/commits/{SHA}'),
    (f'repos/o/r/commits/{SHA}', '--jq', '.sha')])
def test_what_can_change_is_read_each_time(child, args):
    proc.sh('gh', 'api', *args), proc.sh('gh', 'api', *args)
    assert len(child.calls) == 2


def test_the_kept_commits_are_bounded(child, monkeypatch):
    monkeypatch.setattr(proc, 'COMMITS_MAX', 2)
    for k in range(5):
        proc.sh('gh', 'api', f'repos/o/r/commits/{k:040x}')
    assert len(proc._commits) <= 2


def test_no_signal_goes_to_every_process_of_the_user(monkeypatch):
    """tangentswarm #1013: killpg(1) is kill(-1). A mocked Popen has pid 1."""
    from unittest import mock
    from tangentswarm import deploy, localtests, prestaging
    sent = []
    monkeypatch.setattr(proc.os, 'killpg', lambda *a: sent.append(a))
    for pgid in (1, 0, -1, mock.MagicMock().pid):
        with pytest.raises(OSError, match='every process of the user'):
            proc.signal_group(pgid, 15)
    prestaging.stop(mock.MagicMock())  # each caller goes on, as after a killpg that failed
    proc.kill_group(mock.MagicMock())
    assert deploy.signal_group is localtests.procs.signal_group is proc.signal_group
    assert sent == []
    proc.signal_group(4242, 15)
    assert sent == [(4242, 15)]
