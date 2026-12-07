"""tangentswarm #155: a PR gets the fast-track label of the issue it fixes, at launch and on
every pass (drift), no matter who put the label on the issue. No network: every GitHub call
is a fake."""
import json

import pytest

from tangentswarm import advance as A, board, labels as L, launcher as LA, slots, tick

HUMAN = {'__typename': 'User', 'login': 'tangentstorm'}
MINBOT = {'__typename': 'Bot', 'login': 'tangentcode-minbot'}


def issue(n, labels=(), by=None):
    by = by or {}
    return {'number': n, 'labels': {'nodes': [{'name': x} for x in labels]}, 'milestone': None,
            'timelineItems': {'nodes': [{'label': {'name': x}, 'actor': by.get(x, HUMAN)} for x in labels]}}


def pr(n=591, labels=(), fixes=()):
    return {'number': n, 'state': 'OPEN', 'labels': {'nodes': [{'name': x} for x in labels]},
            'milestone': None, 'closingIssuesReferences': {'nodes': list(fixes)}}


# -- the sync rule -----------------------------------------------------------------------

def test_a_fast_track_label_that_a_bot_put_on_the_issue_is_copied():
    """platform #590 got fast-track through minbot; #591 must get it. Other bot labels are not."""
    add, _, _ = L.plan(pr(fixes=[issue(590, ['bug', 'fast-track'], by={'bug': MINBOT, 'fast-track': MINBOT})]))
    assert add == ['fast-track']


def test_a_pr_with_a_fast_track_label_gets_no_second_spelling():
    add, _, _ = L.plan(pr(labels=['Fast Track'], fixes=[issue(590, ['fast-track'])]))
    assert add == []
    assert L.missing_fast_track(['Fast Track'], ['fast-track']) == []
    assert L.missing_fast_track(['bug'], ['bug', 'fast-track']) == ['fast-track']
    assert L.missing_fast_track([], ['bug']) == []


# -- every pass: the cascade fixes drift ---------------------------------------------------

def pr_item(n, own=(), fixes=()):
    """A board snapshot node of an open platform PR that closes the issues fixes: [(n, labels)]."""
    return {'id': f'PR{n}', 'fieldValueByName': {'name': board.AUTO_REVIEW, 'optionId': board.OPTION[board.AUTO_REVIEW]},
            'content': {'__typename': 'PullRequest', 'number': n, 'state': 'OPEN', 'isDraft': True,
                        'headRefName': f'b{n}', 'headRefOid': 'a' * 40, 'title': 't', 'body': f'Fixes #{n - 1}',
                        'repository': {'nameWithOwner': L.REPO},
                        'labels': {'nodes': [{'name': x} for x in own]},
                        'closingIssuesReferences': {'nodes': [
                            {'number': i, 'repository': {'nameWithOwner': L.REPO},
                             'labels': {'nodes': [{'name': x} for x in ls]}} for i, ls in fixes]}}}


class Live:
    """The live GitHub that swarm-label-sync reads (gql) and writes through minbot (run)."""

    def __init__(self, prs, fail=False):
        self.prs, self.fail, self.reads, self.writes = {p['number']: p for p in prs}, fail, [], []

    def gql(self, q):
        self.reads.append(q)
        return {'repository': {f'p{n}': p for n, p in self.prs.items() if f'pullRequest(number:{n})' in q}}

    def run(self, sync, *args):
        if self.fail:
            raise RuntimeError('minbot label add failed: 502')
        if not sync.apply:  # minbot without --apply writes nothing
            self.reads.append(('dry', *args))
            return
        self.writes.append(args)
        if args[:2] == ('label', 'add'):  # the write lands: the PR has the label now
            self.prs[args[2]]['labels']['nodes'] += [{'name': x} for x in args[3:args.index('--repo')]]


def cascade(monkeypatch, board_nodes, live, dry=False):
    from boardfake import gql
    monkeypatch.setattr(L.Sync, '_gql', staticmethod(live.gql))
    monkeypatch.setattr(L.Sync, '_run', lambda sync, *a: live.run(sync, *a))
    c = object.__new__(A.Cascade)  # only the parts copy_fast_track reads
    c.dry, c.lines = dry, []
    c.out = c.lines.append
    c.prs = tick.board_prs_open({'gql': gql(board_nodes), 'PARKED': set()}, max_age=0)
    return c


def test_the_pass_puts_the_issues_fast_track_label_on_its_pr(monkeypatch):
    """The test the issue asks for: issue #590 has fast-track, its PR #591 has not; one pass
    later the PR has it. The label was added by a bot (minbot)."""
    live = Live([pr(591, fixes=[issue(590, ['bug', 'fast-track'], by={'fast-track': MINBOT})])])
    c = cascade(monkeypatch, [pr_item(591, fixes=[(590, ['bug', 'fast-track'])]), pr_item(600)], live)
    assert c.prs[591]['close_labels'] == ['bug', 'fast-track']
    assert c.copy_fast_track() == [591]
    assert live.writes == [('label', 'add', 591, 'fast-track', '--repo', L.REPO)]
    assert 'fast-track: #591: added fast-track' in c.lines
    assert board.is_fast_track(n['name'] for n in live.prs[591]['labels']['nodes'])


def test_a_pass_with_no_drift_reads_and_writes_nothing(monkeypatch):
    live = Live([])
    c = cascade(monkeypatch, [pr_item(591, own=['fast-track'], fixes=[(590, ['fast-track'])]),
                              pr_item(600, fixes=[(599, ['bug'])])], live)
    assert c.copy_fast_track() == [] and live.reads == [] and live.writes == []


def test_a_label_taken_off_the_issue_after_the_snapshot_is_not_copied(monkeypatch):
    """Class 1: the snapshot says drift, but the live read just before the write says the issue
    has no fast-track now. Nothing is written."""
    live = Live([pr(591, fixes=[issue(590, ['bug'])])])
    c = cascade(monkeypatch, [pr_item(591, fixes=[(590, ['bug', 'fast-track'])])], live)
    assert c.copy_fast_track() == [591]
    assert len(live.reads) == 1 and live.writes == []


def test_a_label_already_on_the_pr_live_is_not_added_twice(monkeypatch):
    """Class 5: a stale snapshot, or a second pass, after the label landed: no second write."""
    live = Live([pr(591, labels=['fast-track'], fixes=[issue(590, ['fast-track'])])])
    c = cascade(monkeypatch, [pr_item(591, fixes=[(590, ['fast-track'])])], live)
    c.copy_fast_track()
    c.copy_fast_track()
    assert live.writes == []


def test_a_failed_write_is_tried_again_on_the_next_pass(monkeypatch):
    """Class 3: a failed minbot write records no success, and the next pass tries again."""
    live = Live([pr(591, fixes=[issue(590, ['fast-track'])])], fail=True)
    c = cascade(monkeypatch, [pr_item(591, fixes=[(590, ['fast-track'])])], live)
    assert c.copy_fast_track() == [591]
    assert any('label copy to #591 failed' in line and 'next pass tries again' in line for line in c.lines)
    live.fail = False
    assert c.copy_fast_track() == [591]
    assert live.writes == [('label', 'add', 591, 'fast-track', '--repo', L.REPO)]


def test_a_dry_pass_writes_nothing(monkeypatch):
    live = Live([pr(591, fixes=[issue(590, ['fast-track'])])])
    c = cascade(monkeypatch, [pr_item(591, fixes=[(590, ['fast-track'])])], live, dry=True)
    c.copy_fast_track()
    assert 'fast-track: #591: would add fast-track' in c.lines and live.writes == []


def test_an_issue_of_another_repo_with_the_same_number_does_not_count(monkeypatch):
    """Class 4: "Fixes other/repo#590" with fast-track there is not this repo's #590."""
    node = pr_item(591)
    node['content']['closingIssuesReferences']['nodes'] = [
        {'number': 590, 'repository': {'nameWithOwner': 'tangentcode/tangentswarm'},
         'labels': {'nodes': [{'name': 'fast-track'}]}}]
    live = Live([])
    c = cascade(monkeypatch, [node], live)
    assert c.prs[591]['close_labels'] == [] and c.copy_fast_track() == []


# -- the platform launcher ---------------------------------------------------------------

class Run:
    """Fake subprocess.run for the launcher: the issue's labels by REST, and a failing write."""

    def __init__(self, issue_labels=(), fail_label=False):
        self.calls, self.issue_labels, self.fail_label = [], list(issue_labels), fail_label

    def __call__(self, argv, **k):
        self.calls.append(argv)
        out, rc = '', 0
        if argv[:3] == ['gh', 'api', f'repos/{LA.REPO}/issues/412'] and 'labels' in argv[-1]:
            out = json.dumps(self.issue_labels)
        elif argv[:3] == ['gh', 'pr', 'create']:
            out = 'https://github.com/tangentcode/platform/pull/601'
        elif argv[:3] == ['gh', 'project', 'item-add']:
            out = json.dumps({'id': 'PRITEM'})
        elif argv[:2] == ['tmux', 'display-message']:
            out = 'claude'
        elif argv[:5] == ['gh', 'api', '-X', 'POST', f'repos/{LA.REPO}/issues/601/labels'] and self.fail_label:
            rc = 1

        class R:
            returncode, stdout, stderr = rc, out, 'HTTP 502' if rc else ''
        return R()


def gate():
    from boardfake import answer
    it = {'id': 'ISSUEITEM', 'fieldValueByName': {'name': 'Backlog', 'optionId': board.OPTION[board.BACKLOG]},
          'content': {'__typename': 'Issue', 'number': 412, 'title': 't', 'state': 'OPEN',
                      'repository': {'nameWithOwner': LA.REPO}, 'labels': {'nodes': []}}}
    return {'gql': lambda q, **v: answer([it]), 'project_id': lambda: 'PROJ', 'STATUS_FIELD': 'FIELD'}


@pytest.fixture
def briefs(tmp_path, monkeypatch):
    from tangentswarm import brief
    monkeypatch.setattr(brief, 'BRIEF_DIR', tmp_path / 'briefs')
    monkeypatch.setattr(brief, 'write_brief', lambda n: None)
    return tmp_path


def test_the_launcher_copies_fast_track_to_the_new_draft_pr(briefs):
    run = Run(issue_labels=['bug', 'fast-track'])
    LA.Launcher(g=gate(), run=run, git_dir=briefs, launch=lambda *a, **k: ('held', {})).launch(412, 't')
    post = ['gh', 'api', '-X', 'POST', f'repos/{LA.REPO}/issues/601/labels', '-f', 'labels[]=fast-track']
    assert post in run.calls
    assert run.calls.index(post) > next(i for i, a in enumerate(run.calls) if a[:3] == ['gh', 'pr', 'create'])


def test_the_launcher_puts_no_label_on_a_pr_of_a_normal_issue(briefs):
    run = Run(issue_labels=['bug'])
    LA.Launcher(g=gate(), run=run, git_dir=briefs, launch=lambda *a, **k: ('held', {})).launch(412, 't')
    assert not [a for a in run.calls if a[:4] == ['gh', 'api', '-X', 'POST']]


def test_a_failed_label_write_leaves_the_setup_pending_for_the_retry(briefs):
    """Class 3: the setup is not marked done when the label write fails; the retry redoes it."""
    run = Run(issue_labels=['fast-track'], fail_label=True)
    with pytest.raises(Exception):
        LA.Launcher(g=gate(), run=run, git_dir=briefs, launch=lambda *a, **k: ('held', {})).launch(412, 't')
    assert slots.load()['unstarted']['601']['setup'] == 'pending'


# -- the Project 6 launcher --------------------------------------------------------------

def test_the_p6_launcher_copies_fast_track_read_just_before_the_write(tmp_path):
    """Class 1: the label is added to the issue after the launcher's first read of the issue;
    the copy reads the issue again, so the PR still gets it."""
    from test_p6launch import TS, World
    w = World(tmp_path, labels=['bug'])
    sh = w.sh

    def rest(argv, check=True):
        if argv[:3] == ['gh', 'api', f'repos/{TS}/issues/98']:
            w.gh.append(argv)
            return json.dumps(['bug', 'fast-track'])
        return sh(argv, check)
    w.sh = rest
    notes = w.launcher(check_agent=lambda a: None).run()
    assert ['gh', 'api', '-X', 'POST', f'repos/{TS}/issues/108/labels', '-f', 'labels[]=fast-track'] in w.gh
    assert 'label fast-track on PR #108' in notes


def test_the_p6_launcher_puts_no_fast_track_on_a_normal_issues_pr(tmp_path):
    from test_p6launch import World
    w = World(tmp_path)
    w.launcher(check_agent=lambda a: None).run()
    assert not [a for a in w.gh if a[:3] == ['gh', 'api', '-X']]
