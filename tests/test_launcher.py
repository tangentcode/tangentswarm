"""tangentswarm.launcher (MethBot 2026-11-15 3:35 AM ET): the cascade launches the Backlog
issues it names (branch, draft PR "Fixes #N", board, brief, worker). Nothing consumed
START_CLAUDE before, so Platform In Progress sat empty."""
import json

import pytest

from tangentswarm import board, launcher as L, slots


class Run:
    """Fake subprocess.run: records argv, answers by command."""
    def __init__(self, branch_exists=False, pr_exists=None, pane_cmd='claude'):
        self.calls, self.branch_exists, self.pr_exists = [], branch_exists, pr_exists
        self.pane_cmd = pane_cmd

    def __call__(self, argv, **k):
        self.calls.append(argv)
        out = ''
        if 'ls-remote' in argv:
            out = 'abc\trefs/heads/x' if self.branch_exists else ''
        elif 'commit-tree' in argv:
            out = 'c' * 40
        elif argv[:3] == ['gh', 'pr', 'list']:
            out = str(self.pr_exists or '')
        elif argv[:3] == ['gh', 'pr', 'create']:
            out = 'https://github.com/tangentcode/platform/pull/601'
        elif argv[:3] == ['gh', 'project', 'item-add']:
            out = json.dumps({'id': 'PRITEM'})
        elif argv[:2] == ['tmux', 'display-message']:
            out = self.pane_cmd

        class R:
            returncode, stdout, stderr = 0, out, ''
        return R()


def gate():
    from boardfake import answer
    issue = {'id': 'ISSUEITEM', 'fieldValueByName': {'name': 'Backlog', 'optionId': board.OPTION[board.BACKLOG]},
             'content': {'__typename': 'Issue', 'number': 412, 'title': 't', 'state': 'OPEN',
                         'repository': {'nameWithOwner': L.REPO}, 'labels': {'nodes': []}}}
    return {'gql': lambda q, **v: answer([issue]), 'project_id': lambda: 'PROJ', 'STATUS_FIELD': 'FIELD'}


def test_slug_is_issue_number_plus_short_title():
    """MethBot 3:55 AM ET: windows must read mn-<PR>-<short slug>, like mn-536-avo-save-icon."""
    assert L.slug('Board: mark right / wrong answers in the PTW quiz view!', 412) == 'board-mark-right-wrong'
    assert L.slug('Dictate on a non plain text field should insert at the cursor', 503) == \
        'dictate-plain-text-field'
    assert L.slug('', 7) == 'issue-7'


def test_a_launch_makes_the_branch_draft_pr_board_brief_and_worker(tmp_path, monkeypatch):
    from tangentswarm import brief
    monkeypatch.setattr(brief, 'BRIEF_DIR', tmp_path / 'briefs')
    monkeypatch.setattr(brief, 'write_brief', lambda n, **k: None)
    run, started, held = Run(), [], []
    slots.launch_mark([412])

    def launch(branch, pr, brief):
        st = slots.load()  # Codex on PR #26: at every step the launch holds a slot somewhere
        held.append('412' in st['launching'] or str(pr) in st['unstarted'])
        started.append((branch, pr, brief))
        return ('launched', {'window': 'mn-601-x', 'pane': '%9'})
    lz = L.Launcher(g=gate(), run=run, git_dir=tmp_path, launch=launch)
    steps = lz.launch(412, 'Board marks right and wrong')
    assert held == [True]
    br = 'board-marks-right-wrong'
    assert ['git', '-C', str(tmp_path), 'push', '-q', 'origin', f"{'c' * 40}:refs/heads/{br}"] in run.calls
    create = [c for c in run.calls if c[:3] == ['gh', 'pr', 'create']][0]
    assert '--draft' in create and create[create.index('--body') + 1] == L.prbody.template(412)
    edits = [c for c in run.calls if c[:3] == ['gh', 'project', 'item-edit']]
    assert [(e[e.index('--id') + 1], e[-1]) for e in edits] == [
        ('PRITEM', board.OPTION[board.IN_PROGRESS]), ('ISSUEITEM', board.OPTION[board.ACTIVE])]
    assert started == [(br, 601, str(tmp_path / 'briefs' / '601.txt'))]
    text = (tmp_path / 'briefs' / '601.txt').read_text()
    assert text.startswith('Task #412: Board marks right and wrong') and 'draft PR #601' in text
    assert steps[-1] == 'worker launched in mn-601-x (%9, claude runs)'
    st = slots.load()
    assert '412' in st['named'] and '412' not in st['launching']  # named only once the PR exists


def test_a_rerun_reuses_the_branch_and_the_pr(tmp_path, monkeypatch):
    from tangentswarm import brief
    monkeypatch.setattr(brief, 'BRIEF_DIR', tmp_path / 'briefs')
    monkeypatch.setattr(brief, 'write_brief', lambda n, **k: None)
    run = Run(branch_exists=True, pr_exists=601)
    L.Launcher(g=gate(), run=run, git_dir=tmp_path, launch=lambda *a, **k: ('held', {})).launch(412, 'x')
    assert not any('commit-tree' in c or c[:3] == ['gh', 'pr', 'create'] for c in run.calls)


class StackedRun(Run):
    """tangentswarm #164: issue #412's body says "Builds on #600"; PR #600 is `pull`."""
    def __init__(self, pull, body='Builds on #600', **kw):
        super().__init__(**kw)
        self.pull, self.body = pull, body

    def __call__(self, argv, **k):
        out = None
        if argv[:3] == ['gh', 'api', f'repos/{L.REPO}/issues/412'] and '.body' in argv:
            out = self.body
        elif argv == ['gh', 'api', f'repos/{L.REPO}/pulls/600']:
            out = json.dumps(self.pull) if self.pull else ''
        if out is None:
            return super().__call__(argv, **k)
        self.calls.append(argv)

        class R:
            returncode, stdout, stderr = 0, out, ''
        return R()


@pytest.mark.parametrize('pull, base', [
    ({'state': 'open', 'head': {'ref': 'avo-parser', 'repo': {'full_name': L.REPO}}}, 'avo-parser'),
    ({'state': 'closed', 'head': {'ref': 'avo-parser', 'repo': {'full_name': L.REPO}}}, 'main'),
    (None, 'main'),
])
def test_an_issue_that_builds_on_an_open_pr_targets_its_branch(tmp_path, monkeypatch, pull, base):
    """tangentswarm #164 (platform #614: built on work, PR on main, 636 commits shown)."""
    from tangentswarm import brief
    monkeypatch.setattr(brief, 'BRIEF_DIR', tmp_path / 'briefs')
    monkeypatch.setattr(brief, 'write_brief', lambda n: None)
    run = StackedRun(pull)
    L.Launcher(g=gate(), run=run, git_dir=tmp_path, launch=lambda *a, **k: ('held', {})).launch(412, 'Board marks')
    g = ['git', '-C', str(tmp_path)]
    assert g + ['fetch', '-q', 'origin', base] in run.calls
    assert g + ['commit-tree', f'origin/{base}^{{tree}}', '-p', f'origin/{base}', '-m', 'Start #412'] in run.calls
    create, = [c for c in run.calls if c[:3] == ['gh', 'pr', 'create']]
    assert create[create.index('--base') + 1] == base
    body = create[create.index('--body') + 1]
    if base == 'main':
        assert body == L.prbody.template(412)
    else:
        assert body.startswith('Fixes #412\n\nBuilds on #600 (`avo-parser`).')
        assert f'https://github.com/{L.REPO}/compare/avo-parser...board-marks' in body
        assert all(h in body for h in L.prbody.HEADINGS)  # the template is kept
    # Codex on PR #296: the brief names the real base, and the record keeps it for a setup retry
    text = (tmp_path / 'briefs' / '601.txt').read_text()
    assert f'cut from origin/{base}' in text and f'(base {base},' in text
    assert ('builds on' in text) == (base != 'main')
    assert slots.load()['unstarted']['601'].get('on') == ([600, base] if base != 'main' else None)


def test_a_setup_retry_writes_the_stacked_brief(tmp_path, monkeypatch):
    """Codex on PR #296: retry_starts -> start_existing redoes the setup of a stacked launch;
    its brief must name the parent's branch, not main."""
    from tangentswarm import brief
    monkeypatch.setattr(brief, 'BRIEF_DIR', tmp_path / 'briefs')
    monkeypatch.setattr(brief, 'write_brief', lambda n: None)
    slots.unstarted_add(601, branch='board-marks', issue=412, setup='pending', on=[600, 'avo-parser'])
    lz = L.Launcher(g=gate(), run=Run(), git_dir=tmp_path, launch=lambda *a, **k: ('held', {}))
    lz.start_existing(601, slots.load()['unstarted']['601'])
    text = (tmp_path / 'briefs' / '601.txt').read_text()
    assert 'cut from origin/avo-parser, the branch of PR #600' in text and '(base avo-parser,' in text
    assert 'When #600 merges, GitHub moves its base to main' in text


def test_a_failed_launch_frees_the_issue_for_the_picker(monkeypatch):
    slots.launch_mark([412])

    def boom(self, n, title):
        raise RuntimeError('gh pr create: no commits between main and the branch')
    monkeypatch.setattr(L.Launcher, 'launch', boom)
    with pytest.raises(RuntimeError):
        L.execute({'issue': 412, 'title': 't'})
    assert slots.load()['launching'] == {}


def test_the_picker_skips_a_queued_launch(tmp_path):
    from test_slots import issue_nodes
    snap = {'issues': issue_nodes([(412, board.BACKLOG), (413, board.BACKLOG)]), 'prs': []}
    got = slots.backlog_issues(snap, launching={'412': 1000.0}, now=1000 + 60)
    assert [i['number'] for i in got] == [413]
    got = slots.backlog_issues(snap, launching={'412': 1000.0}, now=1000 + slots.LAUNCHING_TTL)
    assert [i['number'] for i in got] == [412, 413]


def test_the_launch_copies_the_issue_milestone_to_the_pr(tmp_path, monkeypatch):
    from tangentswarm import brief
    monkeypatch.setattr(brief, 'BRIEF_DIR', tmp_path / 'briefs')
    monkeypatch.setattr(brief, 'write_brief', lambda n, **k: None)
    run = Run()
    real = run.__call__

    def answer(argv, **k):
        r = real(argv, **k)
        if argv[:3] == ['gh', 'api', 'repos/tangentcode/platform/issues/412'] and '.milestone' in argv[-1]:
            r.stdout = '7'
        return r
    L.Launcher(g=gate(), run=answer, git_dir=tmp_path, launch=lambda *a, **k: ('held', {})).launch(412, 't')
    assert ['gh', 'api', '-X', 'PATCH', 'repos/tangentcode/platform/issues/601', '-F', 'milestone=7'] in run.calls


def test_stale_named_entries_without_a_draft_pr_are_dropped():
    """2026-11-15: #399-#431, #502, #503 stayed "named" from passes that never launched."""
    slots.save(dict(slots.load(), named={'399': 1000.0, '412': 1000.0, '502': 5000.0}))
    assert slots.prune_named(taken={412}, now=5300.0) == [399]  # #502 is fresh: its PR may lag
    assert set(slots.load()['named']) == {'412', '502'}


def test_a_launch_is_done_only_when_claude_runs_in_the_pane(tmp_path, monkeypatch):
    """MethBot 3:55 AM ET: #537-#542 got a window with only a bash prompt."""
    from tangentswarm import brief
    monkeypatch.setattr(brief, 'BRIEF_DIR', tmp_path / 'briefs')
    monkeypatch.setattr(brief, 'write_brief', lambda n, **k: None)
    run = Run(pane_cmd='bash')
    lz = L.Launcher(g=gate(), run=run, git_dir=tmp_path,
                    launch=lambda branch, pr, brief: ('launched', {'window': 'mn-601-x', 'pane': '%9'}))
    with pytest.raises(RuntimeError, match='no claude runs in %9 after the start .it runs bash.'):
        lz.launch(412, 'Board marks right and wrong')
    rec = slots.load()['unstarted']['601']
    assert rec['branch'] == 'board-marks-right-wrong' and rec['issue'] == 412  # retried by the next pass
    run.pane_cmd = 'claude'
    assert lz.start_existing(601, rec).endswith('claude runs)')
    assert slots.load()['unstarted'] == {}


def test_a_held_start_is_not_a_failure(tmp_path, monkeypatch):
    lz = L.Launcher(g=gate(), run=Run(), git_dir=tmp_path, launch=lambda *a, **k: ('held', {'window': 'w'}))
    assert lz.start('b', 601, '/brief').startswith('worker held (memory)')


def test_swarm_start_scoped_runs_without_the_daemon_pythonpath():
    """03:44-03:51 ET: the daemon's PYTHONPATH made swarm-start-scoped load this checkout's
    tangentswarm.registry, which lacks first_prompt_problem; every start crashed."""
    from tangentswarm import launches
    env = launches.clean_env({'PYTHONPATH': '/x/flow-live', 'PATH': '/bin'})
    assert env == {'PATH': '/bin'}


def test_the_cascade_retries_unstarted_prs_before_it_names_new_issues(monkeypatch):
    from tangentswarm import advance as A, spool
    from test_advance import CascadeGate
    slots.unstarted_add(537, branch='dictate-plain-text-field', brief='/b/537.txt', issue=503, now=1)
    slots.unstarted_add(538, branch='minavo-open-file', brief='/b/538.txt', issue=415, now=2)
    monkeypatch.setattr(slots, 'live_claudes', lambda: slots.MAX_CLAUDES - 2)  # #321: 2 under the configured cap
    out = []
    A.Cascade(g=CascadeGate(issues=[(40, board.BACKLOG)]), out=out.append).signal({})
    reqs = sorted(json.loads(p.read_text())['pr'] for p in spool.SPOOL.glob('*.req.json'))
    assert reqs == [537, 538]  # both fit under the cap
    assert not any(l.startswith('START_CLAUDE') for l in out)  # no room left for new issues
    assert 'start: queued the worker start of #537 (dictate-plain-text-field): its worktree has no Claude' in out


def test_a_setup_failure_after_the_draft_pr_is_recovered_by_the_start_retry(tmp_path, monkeypatch):
    """Codex on PR #26: a launch that failed after the draft PR but before unstarted_add was
    stranded (the picker skips the issue, and retry_starts had no record)."""
    from tangentswarm import brief
    monkeypatch.setattr(brief, 'BRIEF_DIR', tmp_path / 'briefs')
    monkeypatch.setattr(brief, 'write_brief', lambda n, **k: None)
    started = []
    lz = L.Launcher(g=gate(), run=Run(), git_dir=tmp_path,
                    launch=lambda branch, pr, brief: started.append(pr) or ('launched', {'window': 'w', 'pane': '%9'}))
    slots.launch_mark([412])
    # tangentswarm #530: a scoped patch, never monkeypatch.undo(): that undid the conftest
    # isolation too, and the retry below wrote this fake board into the live board snapshot
    with monkeypatch.context() as m:
        m.setattr(L.Launcher, 'board', lambda self, n, pr: (_ for _ in ()).throw(RuntimeError('rate limited')))
        with pytest.raises(RuntimeError):
            lz.launch(412, 'Board marks right and wrong')
    rec = slots.load()['unstarted']['601']
    assert rec['setup'] == 'pending' and rec['queued'] > 0 and '412' not in slots.load()['launching']
    note = lz.start_existing(601, rec)
    assert started == [601] and 'claude runs' in note and '601' not in slots.load()['unstarted']
    assert (tmp_path / 'briefs' / '601.txt').exists()


def test_a_failed_brief_send_keeps_the_record_and_the_retry_sends_only_the_brief(tmp_path, monkeypatch):
    """Codex on PR #26: a Claude that ran without its brief line counted as launched, and
    nothing sent the brief again."""
    from tangentswarm import brief, launches
    monkeypatch.setattr(brief, 'BRIEF_DIR', tmp_path / 'briefs')
    monkeypatch.setattr(brief, 'write_brief', lambda n, **k: None)
    lz = L.Launcher(g=gate(), run=Run(), git_dir=tmp_path,
                    launch=lambda branch, pr, brief: ('launched', {'window': 'w', 'pane': '%9', 'unit': 'u.scope',
                                                                   'brief_error': 'prompt not ready'}))
    steps = lz.launch(412, 'Board marks right and wrong')
    assert 'the start retry sends it' in steps[-1]
    rec = slots.load()['unstarted']['601']
    assert rec['brief_pane'] == '%9' and rec['unit'] == 'u.scope' and rec['brief'].endswith('601.txt')
    sent = []
    monkeypatch.setattr(launches, 'send_brief', lambda pane, unit, path: sent.append((pane, unit, path)))
    lz._launch = lambda *a, **k: (_ for _ in ()).throw(AssertionError('no second worker start'))
    note = lz.start_existing(601, rec)
    assert sent == [('%9', 'u.scope', rec['brief'])] and 'brief line sent' in note
    assert '601' not in slots.load()['unstarted']


def test_a_branch_is_reused_only_for_an_exact_closing_reference():
    """Codex on PR #26: issue #50 reused the branch of a PR whose body says "Fixes #507"."""
    assert L.closes('Fixes #50', 50) and L.closes('closes tangentcode/platform#50.', 50)
    assert L.closes('Some text\nResolves #50\n', 50)
    assert not L.closes('Fixes #507', 50) and not L.closes('see #50', 50) and not L.closes('', 50)


def test_a_pending_brief_is_retried_even_at_the_claude_cap(monkeypatch):
    """Codex on PR #26: the cap check stopped the retry of a brief to a Claude that runs."""
    from tangentswarm import advance as A, spool
    from test_advance import CascadeGate
    slots.unstarted_add(537, branch='a', brief='/b/537.txt', issue=503, now=1)
    slots.brief_pending(539, '%9', 'u.scope', '/b/539.txt', branch='c', now=2)
    monkeypatch.setattr(slots, 'live_claudes', lambda: slots.MAX_CLAUDES)
    out = []
    A.Cascade(g=CascadeGate(issues=[(40, board.BACKLOG)]), out=out.append).signal({})
    reqs = sorted(json.loads(p.read_text())['pr'] for p in spool.SPOOL.glob('*.req.json'))
    assert reqs == [539]  # the brief line, not the new worker start of #537
    assert 'start: queued the brief line of #539 (c)' in out


def test_a_closed_pr_is_never_started_again_by_the_retry():
    """Codex on PR #26: a canceled launch's record restarted the worker."""
    slots.unstarted_add(601, branch='b', brief='/b/601.txt', issue=412)
    lz = L.Launcher(g=gate(), run=Run(), launch=lambda *a, **k: (_ for _ in ()).throw(AssertionError('started')))
    lz.sh = lambda *a, check=True: 'CLOSED' if a[:3] == ('gh', 'pr', 'view') else ''
    note = lz.start_existing(601, slots.load()['unstarted']['601'])
    assert 'closed' in note and '601' not in slots.load()['unstarted']


def test_no_live_capacity_makes_nothing_and_the_issue_stays_in_backlog(tmp_path, monkeypatch):
    """tangentswarm #40/#44: the Backlog is the queue; a launch checks live capacity first."""
    from tangentswarm import spool
    monkeypatch.setattr(slots, 'live_claudes', lambda *a, **k: slots.MAX_CLAUDES)
    spool.submit('launch', '', issue=412)  # this launch's own request (capacity counts it, mine=1)
    run = Run()
    lz = L.Launcher(g=gate(), run=run, git_dir=tmp_path, launch=lambda *a, **k: ('launched', {}))
    slots.launch_mark([412])
    import pytest as _pytest
    with _pytest.raises(L.Deferred):
        lz.launch(412, 'Board marks right and wrong')
    assert run.calls == []  # no branch, no PR
    monkeypatch.setattr(L, 'Launcher', lambda: lz)
    res = L.execute({'issue': 412, 'title': 'Board marks right and wrong'})
    assert res['ok'] and 'stays in Backlog' in res['deferred'] and '412' not in slots.load()['launching']


def test_a_migrated_held_row_with_no_brief_and_no_issue_starts_with_no_brief(tmp_path):
    """Codex on PR #46: such a row (swarm-launch never needed a brief or an issue) raised
    TypeError on int(None) at every retry; the old held list started it with no brief."""
    from tangentswarm import launches
    old = tmp_path / 'swarm-held.json'
    old.write_text(json.dumps([{'branch': 'b486', 'pr': 486}]))
    assert launches.migrate_held(old) == [486]
    sent = []
    lz = L.Launcher(g=gate(), run=Run(), git_dir=tmp_path,
                    launch=lambda branch, pr, brief: sent.append(brief) or ('launched', {'window': 'w', 'pane': '%9'}))
    note = lz.start_existing(486, slots.load()['unstarted']['486'])
    assert sent == [None] and 'claude runs' in note and '486' not in slots.load()['unstarted']


def test_an_unfinished_setup_with_no_issue_fails_with_a_clear_reason(tmp_path):
    lz = L.Launcher(g=gate(), run=Run(), git_dir=tmp_path, launch=lambda *a, **k: ('launched', {}))
    with pytest.raises(RuntimeError, match='setup is not done and the record names no issue'):
        lz.start_existing(7, {'branch': 'b', 'setup': 'pending'})


def test_the_brief_tells_verification_workers_to_use_a_throwaway_user_or_scratch_root():
    """#64 (methodology #88): a verification worker wrote into the human's staging tree."""
    from tangentswarm.gatechecks import SCRATCH_RULE
    text = L.brief_text(64, 'T', 'b', 93)
    assert SCRATCH_RULE in text
    assert 'throwaway user or a scratch root' in SCRATCH_RULE
    assert 'never write, change, or delete files in the real staging tree of the human' in SCRATCH_RULE
    assert SCRATCH_RULE.isascii() and text.isascii()


@pytest.mark.parametrize('labels', [['agent:muse'], ['agent:gemini'], ['agent:muse', 'agent:gemini']])
def test_platform_refuses_any_agent_label_but_claude_and_makes_nothing(tmp_path, labels):
    """tangentswarm #231: swarm-start-scoped starts Claude only; the pilot runs on Project 6."""
    from tangentswarm import workeragent
    run = Run()
    real = run.__call__

    def answer(argv, **k):
        r = real(argv, **k)
        if argv[:3] == ['gh', 'issue', 'view']:
            r.stdout = json.dumps(labels)
        return r
    lz = L.Launcher(g=gate(), run=answer, git_dir=tmp_path,
                    launch=lambda *a, **k: (_ for _ in ()).throw(AssertionError('started')))
    with pytest.raises(workeragent.UnsupportedAgent):
        lz.launch(412, 't')
    assert [c[:3] for c in run.calls] == [['gh', 'issue', 'view'], ['gh', 'api', 'graphql']]  # two reads (#1029)
    assert '412' not in slots.load()['unstarted'] and not slots.load()['unstarted']


def test_platform_records_the_agent_in_the_unstarted_record(tmp_path, monkeypatch):
    from tangentswarm import brief
    monkeypatch.setattr(brief, 'BRIEF_DIR', tmp_path / 'briefs')
    monkeypatch.setattr(brief, 'write_brief', lambda n, **k: None)
    run = Run()
    real = run.__call__

    def answer(argv, **k):
        r = real(argv, **k)
        if argv[:3] == ['gh', 'issue', 'view']:
            r.stdout = json.dumps(['agent:claude'])
        return r
    steps = L.Launcher(g=gate(), run=answer, git_dir=tmp_path, launch=lambda *a, **k: ('held', {})).launch(412, 't')
    assert steps[0] == 'worker agent claude'
    assert slots.load()['unstarted']['601']['agent'] == 'claude'


def test_a_worker_start_writes_a_start_row_and_a_hold_none(tmp_path, monkeypatch):
    """Codex on PR #240: a memory hold delays the start; the row is written when Claude runs."""
    from tangentswarm import brief, eventdb
    monkeypatch.setattr(brief, 'BRIEF_DIR', tmp_path / 'briefs')
    monkeypatch.setattr(brief, 'write_brief', lambda n, **k: None)
    L.Launcher(g=gate(), run=Run(), git_dir=tmp_path, launch=lambda *a, **k: ('held', {})).launch(412, 't')
    assert eventdb.store().rows("event='worker-start'") == []
    lz = L.Launcher(g=gate(), run=Run(), git_dir=tmp_path,
                    launch=lambda *a, **k: ('launched', {'window': 'w', 'pane': '%9', 'unit': 'u'}))
    lz.start_existing(601, slots.load()['unstarted']['601'])
    rows = eventdb.store().rows("event='worker-start'")
    assert [(r['pr'], r['repo'], r['action']) for r in rows] == [(601, L.REPO, 'claude')]


def test_a_platform_start_with_no_claude_in_the_pane_writes_no_start_row(tmp_path, monkeypatch):
    """Codex on PR #240, the neighbor of the Project 6 case: the pane must run Claude first."""
    from tangentswarm import brief, eventdb
    monkeypatch.setattr(brief, 'BRIEF_DIR', tmp_path / 'briefs')
    monkeypatch.setattr(brief, 'write_brief', lambda n, **k: None)
    lz = L.Launcher(g=gate(), run=Run(pane_cmd='bash'), git_dir=tmp_path,
                    launch=lambda *a, **k: ('launched', {'window': 'w', 'pane': '%9', 'unit': 'u'}))
    with pytest.raises(RuntimeError, match='no claude runs in %9'):
        lz.launch(412, 't')
    assert eventdb.store().rows("event='worker-start'") == []


# -- tangentswarm #158: a brief file of another task is moved aside -------------------------
def brief_launcher(tmp_path, monkeypatch, calls=None):
    from tangentswarm import brief
    monkeypatch.setattr(brief, 'BRIEF_DIR', tmp_path / 'briefs')
    monkeypatch.setattr(brief, 'write_brief', lambda n, **k: (calls if calls is not None else []).append((n, k)))
    (tmp_path / 'briefs').mkdir(exist_ok=True)
    return L.Launcher(g=gate(), run=Run(), git_dir=tmp_path), tmp_path / 'briefs'


def test_a_brief_of_another_task_is_moved_aside_and_a_fresh_one_written(tmp_path, monkeypatch):
    calls = []
    lz, d = brief_launcher(tmp_path, monkeypatch, calls)
    old = L.brief_text(377, 'An old task', 'old-branch', 601)
    (d / '601.txt').write_text(old)
    path, note = lz.brief(412, 'Board marks', 'board-marks', 601)
    assert path.read_text() == L.brief_text(412, 'Board marks', 'board-marks', 601)
    stale = list(d.glob('601.txt.stale-*'))
    assert len(stale) == 1 and stale[0].read_text() == old and stale[0].name in note
    assert calls == [(601, {'replace': True})]  # the body section is rewritten from the fresh file


def test_a_brief_of_the_same_task_is_kept(tmp_path, monkeypatch):
    calls = []
    lz, d = brief_launcher(tmp_path, monkeypatch, calls)
    mine = L.brief_text(412, 'Board marks', 'board-marks', 601) + '\nA note the coordinator added.\n'
    (d / '601.txt').write_text(mine)
    path, note = lz.brief(412, 'Board marks', 'board-marks', 601)
    assert path.read_text() == mine and not list(d.glob('601.txt.stale-*')) and 'stale' not in note
    assert calls == [(601, {'replace': True})]
    lz.brief(412, 'Board marks', 'board-marks', 601, cloud=True)  # a cloud brief of the same task too
    assert path.read_text() == mine


@pytest.mark.parametrize('old', [
    L.brief_text(412, 'Board marks', 'board-marks-412', 601),  # same issue, another branch
    L.brief_text(41, 'Board marks', 'board-marks', 601),  # issue #41 is not #412
    L.brief_text(412, 'Board marks', 'board-marks', 601).replace(f'--repo {L.REPO}', '--repo tangentcode/tangentswarm'),
    'Your brief for tangentswarm PR #601: on branch board-marks, issue #412.\n',  # not a launcher brief
    '',
])
def test_a_brief_that_does_not_name_this_issue_repo_and_branch_is_replaced(tmp_path, monkeypatch, old):
    """Brief files are keyed by the bare PR number: the same number in another repo, or
    another issue or branch, must not keep its file (pre-ready class 4)."""
    lz, d = brief_launcher(tmp_path, monkeypatch)
    (d / '601.txt').write_text(old)
    path, _ = lz.brief(412, 'Board marks', 'board-marks', 601)
    assert path.read_text() == L.brief_text(412, 'Board marks', 'board-marks', 601)
    assert [p.read_text() for p in d.glob('601.txt.stale-*')] == [old]


def test_a_stale_name_that_is_taken_gets_a_counter(tmp_path, monkeypatch):
    lz, d = brief_launcher(tmp_path, monkeypatch)
    monkeypatch.setattr(L.time, 'strftime', lambda fmt: '20261207-120000')
    for k in (377, 378):
        (d / '601.txt').write_text(L.brief_text(k, 'old', 'old', 601))
        lz.brief(412, 'Board marks', 'board-marks', 601)
    assert sorted(p.name for p in d.glob('601.txt.stale-*')) == [
        '601.txt.stale-20261207-120000', '601.txt.stale-20261207-120000-2']


def test_the_brief_waits_for_the_lock_of_another_writer(tmp_path, monkeypatch):
    """Pre-ready class 2: the read, the move aside and the write hold one lock, so a writer
    that holds it is not overwritten in the middle of its own read-modify-write."""
    import threading
    lz, d = brief_launcher(tmp_path, monkeypatch)
    (d / '601.txt').write_text('an old brief')
    done = threading.Event()
    with L.brief_lock(d / '601.txt'):
        t = threading.Thread(target=lambda: (lz.brief(412, 'Board marks', 'board-marks', 601), done.set()))
        t.start()
        assert not done.wait(0.3)  # blocked on the lock
        (d / '601.txt').write_text(L.brief_text(412, 'Board marks', 'board-marks', 601) + 'mine\n')
    t.join(5)
    assert done.is_set()
    assert (d / '601.txt').read_text().endswith('mine\n')  # the writer's brief for this task is kept
    assert not list(d.glob('601.txt.stale-*'))


def test_a_failed_body_edit_is_redone_from_the_kept_file(tmp_path, monkeypatch):
    """Pre-ready class 3: a stale file moved aside, then the body edit failed. The retry
    keeps the fresh file, and must still rewrite the stale section in the body."""
    from tangentswarm import brief
    from test_brief import FakeGh
    real = brief.write_brief
    lz, d = brief_launcher(tmp_path, monkeypatch)
    monkeypatch.setattr(brief, 'write_brief', real)
    (d / '601.txt').write_text(L.brief_text(377, 'old', 'old', 601))
    gh = FakeGh(brief.with_brief('Fixes #412', L.brief_text(377, 'old', 'old', 601)))
    monkeypatch.setattr(brief, '_gh', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('rate limited')))
    _, note = lz.brief(412, 'Board marks', 'board-marks', 601)
    assert 'PR body section not written' in note
    monkeypatch.setattr(brief, '_gh', gh)
    _, note = lz.brief(412, 'Board marks', 'board-marks', 601)
    assert 'not written' not in note and gh.patches == 1
    assert 'Task #412: Board marks' in gh.body and 'Task #377' not in gh.body


class RaceRun(Run):
    """tangentswarm #315: item-add fails with "Content already exists in this project"."""
    def __init__(self, error='Content already exists in this project', **k):
        super().__init__(**k)
        self.error = error

    def __call__(self, argv, **k):
        if argv[:3] == ['gh', 'project', 'item-add']:
            self.calls.append(argv)
            err = self.error

            class R:
                returncode, stdout, stderr = 1, '', err
            return R()
        return super().__call__(argv, **k)


def race_gate(with_pr=True):
    from boardfake import answer
    g = gate()
    issue = g['gql']('q')['organization']['projectV2']['issues']['nodes'][0]
    pr = {'id': 'WEBHOOKITEM', 'fieldValueByName': {'name': 'Backlog', 'optionId': board.OPTION[board.BACKLOG]},
          'content': {'__typename': 'PullRequest', 'number': 601, 'title': 't', 'state': 'OPEN',
                      'repository': {'nameWithOwner': L.REPO}, 'labels': {'nodes': []}}}
    g['gql'] = lambda q, **v: answer([issue] + ([pr] if with_pr else []))
    return g


def test_board_item_add_already_exists_uses_the_existing_card():
    run = RaceRun()
    lz = L.Launcher(g=race_gate(), run=run, git_dir='/x')
    note = lz.board(412, 601)
    edits = [c for c in run.calls if c[:3] == ['gh', 'project', 'item-edit']]
    assert [(e[e.index('--id') + 1], e[-1]) for e in edits] == [
        ('WEBHOOKITEM', board.OPTION[board.IN_PROGRESS]), ('ISSUEITEM', board.OPTION[board.ACTIVE])]
    assert note == 'PR #601 in In Progress; issue #412 Backlog -> Active'


def test_board_item_add_already_exists_with_no_card_found_fails():
    run = RaceRun()
    lz = L.Launcher(g=race_gate(with_pr=False), run=run, git_dir='/x')
    with pytest.raises(RuntimeError, match='already on the board, but no item'):
        lz.board(412, 601)
    assert not [c for c in run.calls if c[:3] == ['gh', 'project', 'item-edit']]


def test_board_item_add_other_error_still_fails():
    run = RaceRun(error='Could not resolve to a node')
    lz = L.Launcher(g=race_gate(), run=run, git_dir='/x')
    with pytest.raises(RuntimeError, match='Could not resolve'):
        lz.board(412, 601)
    assert not [c for c in run.calls if c[:3] == ['gh', 'project', 'item-edit']]
