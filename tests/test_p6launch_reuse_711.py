"""tangentswarm #711: p6launch reuses the issue's own open PR when GitHub links it as closing
the issue, whatever form its closing line has, and a launch that cannot reuse an open PR gives
up after GIVE_UP_TRIES fails and reports it once. No network: GitHub, git and MethBot are fakes."""
import json

import pytest

from tangentswarm import alerts, eventdb, p6launch as L
from test_p6launch import TS, World

METH = 'tangentcode/methodology'
URL_BODY = f'Closes https://github.com/{TS}/issues/98 (with the b4 web PR).'


# -- rule 1: the closing forms and GitHub's link ---------------------------------------------

@pytest.mark.parametrize('body', [
    'Fixes #98', 'Fixes: #98', f'closes {TS}#98', f'Closes {TS.upper()}#98',
    f'Closes https://github.com/{TS}/issues/98', f'resolves http://github.com/{TS}/issues/98.',
    URL_BODY,
])
def test_every_closing_form_github_takes_closes_the_issue(body):
    assert L.P6Launcher(TS, 98, 't').closes(body)


@pytest.mark.parametrize('body', [
    'Fixes #980', 'see #98', f'Closes https://github.com/{TS}/issues/980',
    'Closes https://github.com/tangentcode/other/issues/98', f'Closes https://github.com/{TS}/pull/98',
    'Closes tangentcode/other#98',
])
def test_a_line_that_closes_another_issue_does_not(body):
    assert not L.P6Launcher(TS, 98, 't').closes(body)


@pytest.mark.parametrize('body', [URL_BODY, 'Part of the issue (no closing line; linked by hand on GitHub).'])
def test_an_issue_whose_open_pr_github_links_is_reused(tmp_path, body):
    """b4-gd#6 / PR #7: the PR closes the issue with a URL line (or GitHub links it by hand).
    Before #711 the launch raised "cannot reuse" on every try."""
    branch = 'feat/ld28-map-editor'
    w = World(tmp_path, remote={branch}, prs={branch: (7, body)}, linked=[(7, branch, 'OPEN', TS)])
    notes = w.launcher().run()
    assert f'{TS}#98 already has open PR #7 on {branch}' in notes
    assert w.worktrees == [('tangentswarm', branch)] and len(w.starts) == 1
    assert not [a for a in w.gh if a[:3] == ['gh', 'pr', 'create']]  # no second PR
    assert not [a for a in w.gits if a[0] in ('push', 'commit-tree')]  # no new branch


def test_a_branch_whose_open_pr_is_not_the_linked_one_is_still_refused(tmp_path):
    """Class 1: GitHub links PR #7, but the branch's open PR read right before the reuse is #8
    (the branch changed hands) and its body closes another issue: never reused."""
    w = World(tmp_path, remote={'x'}, prs={'x': (8, 'Fixes #5')}, linked=[(7, 'x', 'OPEN', TS)])
    with pytest.raises(L.CannotReuse, match='cannot reuse'):
        w.launcher().run()
    assert w.writes() == [] and w.starts == []


def test_a_pick_branch_candidate_with_an_unlinked_pr_is_other_work(tmp_path):
    """The link counts only for the PRs GitHub links to this issue: a slug branch whose PR is
    not linked and does not close the issue stays other work (the next name is used)."""
    from tangentswarm.launcher import slug
    b = slug('Some title', 98)
    w = World(tmp_path, remote={b}, prs={b: (50, 'Fixes #5')}, linked=[])
    w.launcher(title='Some title').run()
    assert w.worktrees == [('tangentswarm', f'{b}-98')]


# -- rule 3: give up after a few CannotReuse fails, report once ------------------------------

class Fake:
    def __init__(self, err=None):
        self.err, self.runs = err, 0

    def __call__(self, repo, n, title, **kw):
        return self

    def run(self):
        self.runs += 1
        if self.err:
            raise self.err
        return ['ok']


def methbot():
    posts = []
    return posts, (lambda *a, **k: alerts.tell_methbot(*a, post=posts.append, **k))


CANNOT = L.CannotReuse(f'{METH}#120 already has open PR #7 on x, which this launcher cannot reuse')


@pytest.mark.parametrize('by', [None, 'pull'])
def test_a_launch_that_cannot_reuse_gives_up_and_reports_once(monkeypatch, by):
    monkeypatch.setattr(L, 'GIVE_UP_TRIES', 2)  # #321: set here, asserted on what is set
    posts, tell = methbot()
    f = Fake(CANNOT)
    req = {'repo': METH, 'issue': 120, 'title': 't', **({'by': by} if by else {})}
    for _ in range(L.GIVE_UP_TRIES):
        L.execute(req, launcher=f, tell=tell)
    assert f.runs == L.GIVE_UP_TRIES
    rec = L.failed_records()[f'{METH}#120']
    assert rec['gave_up'] is True and rec['count'] == L.GIVE_UP_TRIES
    gave = [p for p in posts if 'gave up' in p['reason']]
    assert len(gave) == 1 and gave[0]['pr'] == 120 and 'cannot reuse' in gave[0]['reason']
    n_posts = len(posts)
    for _ in range(3):  # every caller after it: no launch, no new report
        out = L.execute(req, launcher=f, tell=tell)
        assert out['ok'] is False and 'gave up' in out['gave_up']
    assert f.runs == L.GIVE_UP_TRIES and len(posts) == n_posts
    assert (METH, 120) in L.backing_off()  # the pull skips it too
    assert 'gave-up' in [r['action'] for r in eventdb.store().rows("source='p6launch'")]


def test_another_error_never_gives_up(monkeypatch):
    monkeypatch.setattr(L, 'GIVE_UP_TRIES', 2)
    f = Fake(RuntimeError('gh pr create: boom'))
    for i in range(L.GIVE_UP_TRIES + 1):
        L.execute({'repo': METH, 'issue': 120}, launcher=f, tell=lambda *a, **k: True)
    assert f.runs == L.GIVE_UP_TRIES + 1 and not L.failed_records()[f'{METH}#120'].get('gave_up')


def test_a_legacy_record_with_many_fails_but_no_give_up_is_tried_again(monkeypatch):
    """Existing state: the record of an older version (count 28, no gave_up) does not stop the
    launch. The fixed launch runs and takes the record off."""
    monkeypatch.setattr(L, 'GIVE_UP_TRIES', 3)
    L.failed_file().parent.mkdir(parents=True, exist_ok=True)
    L.failed_file().write_text(json.dumps({f'{METH}#120': {
        'repo': METH, 'issue': 120, 'error': 'RuntimeError: x', 'fp': L.fingerprint('RuntimeError: x'),
        'count': 28, 'at': 0, 'until': 0}}))
    f = Fake()
    assert L.execute({'repo': METH, 'issue': 120}, launcher=f)['ok'] is True
    assert f.runs == 1 and L.failed_records() == {}


def test_after_the_hold_one_try_runs_and_a_fail_is_not_reported_again(monkeypatch):
    monkeypatch.setattr(L, 'GIVE_UP_TRIES', 1)
    posts, tell = methbot()
    f = Fake(CANNOT)
    L.execute({'repo': METH, 'issue': 120}, launcher=f, tell=tell)
    assert len(posts) == 1 and L.gave_up(METH, 120)
    L._held_rw(L.failed_file(), lambda d: d[f'{METH}#120'].update(until=0), read=L.failed_records)
    assert L.gave_up(METH, 120) is None  # the hold passed
    L.execute({'repo': METH, 'issue': 120}, launcher=f, tell=tell)
    assert f.runs == 2 and len(posts) == 1 and L.gave_up(METH, 120)


def test_only_one_of_two_callers_at_the_threshold_reports(monkeypatch):
    """Class 2 and 5: new_give_up is read and written under the lock, so a second fail at or
    past the threshold (a duplicate request, a second daemon) does not report again."""
    monkeypatch.setattr(L, 'GIVE_UP_TRIES', 2)
    text = str(CANNOT)
    a = L.note_failed(METH, 120, text, final=True)
    b = L.note_failed(METH, 120, text, final=True)
    c = L.note_failed(METH, 120, text, final=True)
    assert [a['new_give_up'], b['new_give_up'], c['new_give_up']] == [False, True, False]


def test_a_hand_launch_that_runs_ends_a_give_up(monkeypatch):
    monkeypatch.setattr(L, 'GIVE_UP_TRIES', 1)
    L.execute({'repo': METH, 'issue': 120}, launcher=Fake(CANNOT), tell=lambda *a, **k: True)
    assert L.gave_up(METH, 120)

    class Runs:
        def __init__(self, *a, **k):
            pass

        def run(self):
            return ['ok']
    monkeypatch.setattr(L, 'P6Launcher', Runs)
    assert L.main([METH, '120', 'a title']) == 0
    assert L.gave_up(METH, 120) is None and L.failed_records() == {}


def test_a_hand_launch_that_fails_keeps_the_give_up(monkeypatch):
    """Class 3: only a launch that ran clears the record."""
    monkeypatch.setattr(L, 'GIVE_UP_TRIES', 1)
    L.execute({'repo': METH, 'issue': 120}, launcher=Fake(CANNOT), tell=lambda *a, **k: True)

    class Fails:
        def __init__(self, *a, **k):
            pass

        def run(self):
            raise CANNOT
    monkeypatch.setattr(L, 'P6Launcher', Fails)
    assert L.main([METH, '120', 'a title']) == 1
    assert L.gave_up(METH, 120)


# -- Codex on PR #724: the link is read fresh at each step that relies on it -----------------

def test_a_link_taken_off_during_the_launch_refuses_the_reuse_at_draft_pr(tmp_path):
    """Class 1: GitHub links PR #7 when the launch starts. While the worktree is made, the link
    is taken off (the PR now does other work, and its body does not close the issue). draft_pr
    reads the link again and refuses: no card move, no worker."""
    branch = 'feat/x'
    w = World(tmp_path, remote={branch}, prs={branch: (7, 'Other work now.')}, linked=[(7, branch, 'OPEN', TS)])
    make = w.worktree

    def unlink(name, b):
        w.linked = []
        return make(name, b)
    w.worktree = unlink
    with pytest.raises(RuntimeError, match='does not close'):
        w.launcher().run()
    assert w.starts == [] and w.moves() == []


def test_a_link_taken_off_before_the_owner_check_makes_the_branch_other_work(tmp_path):
    """Class 1, the other step: owner() reads the link again right after the branch's open PR,
    so a link that is gone by then is not taken from the issue read at the start."""
    branch = 'feat/x'
    w = World(tmp_path, remote={branch}, prs={branch: (7, 'Other work now.')}, linked=[(7, branch, 'OPEN', TS)])
    lz = w.launcher()
    lz.linked_prs(lz.node(98))
    assert lz.linked == {7}
    w.linked = []
    assert lz.owner(branch) == 'other'


def test_a_body_that_closes_the_issue_needs_no_second_read(tmp_path):
    """The fresh read is done only when the body does not close the issue."""
    w = World(tmp_path, remote={'b'}, prs={'b': (7, 'Fixes #98')}, linked=[(7, 'b', 'OPEN', TS)])
    lz = w.launcher()
    lz.node = lambda n: pytest.fail('no read of the issue')
    assert lz.owns(7, 'Fixes #98')
