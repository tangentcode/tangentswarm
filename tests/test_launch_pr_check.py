"""tangentswarm #373: a failed existing-PR check stops the launch. On 2026-12-07 a rate-limited
`gh pr list` read as "no PR", and the launchers went on to `gh pr create` for branches that
had draft PRs (#338, #339, #297). Fakes only: no network."""
import json

import pytest

from tangentswarm import launcher as LA, p6launch as L
from test_launcher import Run, gate
from test_p6launch import SLUG, World

LIMIT = 'GraphQL: API rate limit already exceeded for user ID 2150613'


class Limited(World):
    """The issue's branch and draft PR exist; `gh pr list` fails from call number fail_at on.
    The fake fails only a checked call, as tick.sh does; an unchecked one gives ''."""

    def __init__(self, tmp_path, fail_at=1, out=None, **kw):
        super().__init__(tmp_path, remote={SLUG}, tips={SLUG: 'Start work on tangentswarm #98'},
                         prs={SLUG: (338, 'Fixes #98')}, **kw)
        self.fail_at, self.out, self.lists = fail_at, out, 0

    def sh(self, argv, check=True):
        if argv[:3] == ['gh', 'pr', 'list']:
            self.lists += 1
            if self.lists >= self.fail_at:
                self.gh.append(argv)
                if self.out is not None:
                    return self.out
                if check:
                    raise RuntimeError(f'gh pr list...: {LIMIT}')
                return ''
        return super().sh(argv, check=check)

    def creates(self):
        return [a for a in self.gh if a[:3] == ['gh', 'pr', 'create']]


@pytest.mark.parametrize('fail_at', [1, 2], ids=['branch-pick', 'right-before-create'])
def test_a_rate_limited_pr_check_stops_the_p6_launch_with_no_create(tmp_path, fail_at):
    """fail_at 1: the branch pick's check fails. 2: the pick saw the PR, then the check right
    before the create fails (the state changed between the read and the action)."""
    w = Limited(tmp_path, fail_at=fail_at)
    with pytest.raises(RuntimeError, match='rate limit'):
        w.launcher(check_agent=lambda a: None).run()
    assert w.creates() == [] and w.starts == []


def test_a_garbled_pr_check_stops_the_p6_launch(tmp_path):
    w = Limited(tmp_path, out='<html>Bad gateway</html>')
    with pytest.raises(RuntimeError, match='gave no JSON'):
        w.launcher(check_agent=lambda a: None).run()
    assert w.creates() == [] and w.starts == []


def test_an_empty_pr_check_still_means_no_pr(tmp_path):
    """A good answer with no PR still opens the draft PR (the rule only stops on no answer)."""
    w = World(tmp_path)
    w.launcher(check_agent=lambda a: None).run()
    assert len([a for a in w.gh if a[:3] == ['gh', 'pr', 'create']]) == 1


def test_p6_open_pr_reads_with_check():
    """The check is never made with check=False again: a failure must raise."""
    seen = []

    def sh(argv, check=True):
        seen.append(check)
        raise RuntimeError(LIMIT) if check else None
    lau = L.P6Launcher('tangentcode/tangentswarm', 98, 't', sh=sh)
    with pytest.raises(RuntimeError, match='rate limit'):
        lau.open_pr('x')
    assert seen == [True]


class LimitedRun(Run):
    """Platform launcher: the scaffold branch exists, and `gh pr list` fails (rate limit)."""

    def __init__(self, out=None, **kw):
        super().__init__(branch_exists=True, pr_exists=601, **kw)
        self.out = out

    def __call__(self, argv, **k):
        if argv[:3] != ['gh', 'pr', 'list']:
            return super().__call__(argv, **k)
        self.calls.append(argv)
        out = self.out

        class R:
            returncode, stdout, stderr = (0, out, '') if out is not None else (1, '', LIMIT)
        return R()


def platform(tmp_path, monkeypatch, run):
    from tangentswarm import brief
    monkeypatch.setattr(brief, 'BRIEF_DIR', tmp_path / 'briefs')
    monkeypatch.setattr(brief, 'write_brief', lambda n, **k: None)
    return LA.Launcher(g=gate(), run=run, git_dir=tmp_path, launch=lambda *a, **k: ('held', {}))


def test_a_rate_limited_pr_check_stops_the_platform_launch_with_no_create(tmp_path, monkeypatch):
    run = LimitedRun()
    with pytest.raises(RuntimeError, match='rate limit'):
        platform(tmp_path, monkeypatch, run).launch(412, 'x')
    assert not any(c[:3] == ['gh', 'pr', 'create'] for c in run.calls)


def test_a_rate_limited_check_in_draft_pr_stops_with_no_create(tmp_path, monkeypatch):
    """draft_pr alone (the check right before the create) also raises on a failed read."""
    run = LimitedRun()
    with pytest.raises(RuntimeError, match='rate limit'):
        platform(tmp_path, monkeypatch, run).draft_pr(412, 'x', 'x-412')
    assert not any(c[:3] == ['gh', 'pr', 'create'] for c in run.calls)


def test_a_garbled_check_in_draft_pr_stops_with_no_create(tmp_path, monkeypatch):
    run = LimitedRun(out='<html>Bad gateway</html>')
    with pytest.raises(RuntimeError, match='not a PR number'):
        platform(tmp_path, monkeypatch, run).draft_pr(412, 'x', 'x-412')
    assert not any(c[:3] == ['gh', 'pr', 'create'] for c in run.calls)


@pytest.mark.parametrize('out', ['', 'null'])
def test_no_pr_in_draft_pr_still_opens_one(tmp_path, monkeypatch, out):
    run = LimitedRun(out=out)
    pr, note = platform(tmp_path, monkeypatch, run).draft_pr(412, 'x', 'x-412')
    assert pr == 601 and note.startswith('opened draft PR')
    assert json.dumps(run.calls).count('"create"') == 1
