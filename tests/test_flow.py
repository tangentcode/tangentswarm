"""swarm-flow: methodology#56 step: promote, pull one Ready PR, advance the pull, never touch other Ready PRs."""
import subprocess

import pytest

from tangentswarm import board, flow

IP, AR, RD, ST, HR = board.IN_PROGRESS, board.AUTO_REVIEW, board.READY, board.STAGING, board.HUMAN_REVIEW


@pytest.fixture(autouse=True)
def state(tmp_path, monkeypatch):
    monkeypatch.setattr(flow, 'STATE', tmp_path / 'pull.json')
    monkeypatch.setattr(flow, 'LOG', tmp_path / 'flow.log')
    return tmp_path


# --- pure helpers ---------------------------------------------------------------

@pytest.fixture(autouse=True)
def worker_runs(monkeypatch):
    """Flow.fail and the screenshot job need a worker: by default its Claude takes the relay
    (never a real tmux or systemd-run in a test)."""
    from tangentswarm import slots
    monkeypatch.setattr(slots, 'revive', lambda n, text, out=print, **k: out(f'sent to #{n}') or 0)


def test_gate_verdict_pass_wait_fail():
    assert flow.gate_verdict([('1 not draft', True, 'ready')]) == ('pass', [])
    v, why = flow.gate_verdict([('5 CI green (Linux)', False, 'Linux IN_PROGRESS'),
                                ('7a screenshots current', False, 'no image in body')])
    assert v == 'wait' and len(why) == 2
    assert flow.gate_verdict([('5 CI green (Linux)', False, 'rs-linux FAILURE')])[0] == 'fail'
    assert flow.gate_verdict([('3 Codex clean on head', False, 'open thread'),
                              ('7b where-to-see line', False, 'missing')])[0] == 'fail'


def test_event_filter_needs_no_api():
    st = {'action': 'edited', 'changes': {'field_value': {'field_node_id': board.STATUS_FIELD}}}
    other = {'action': 'edited', 'changes': {'field_value': {'field_node_id': 'PVTF_other'}}}
    assert flow.event_wants_step('projects_v2_item', st)
    assert not flow.event_wants_step('projects_v2_item', other)
    assert flow.event_wants_step('pull_request', {'action': 'closed', 'pull_request': {'merged': True}})
    assert not flow.event_wants_step('pull_request', {'action': 'closed', 'pull_request': {'merged': False}})
    assert not flow.event_wants_step('check_suite', {'action': 'completed'})


# --- stack merges in a real bare repo ------------------------------------------

class Scratch:
    def __init__(self, path):
        self.dir, self.main = str(path), None


def run(cwd, *a):
    return subprocess.run(['git', *a], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    w = tmp_path / 'w'
    w.mkdir()
    run(w, 'init', '-q', '-b', 'main')
    run(w, 'config', 'user.email', 't@example.com')
    run(w, 'config', 'user.name', 't')
    (w / 'a.txt').write_text('1\n2\n3\n')
    run(w, 'add', '.')
    run(w, 'commit', '-qm', 'base')
    main = run(w, 'rev-parse', 'HEAD')

    def branch(name, path, text):
        run(w, 'checkout', '-q', '-b', name, main)
        (w / path).write_text(text)
        run(w, 'add', '.')
        run(w, 'commit', '-qm', name)
        return run(w, 'rev-parse', 'HEAD')
    heads = dict(main=main, hr1=branch('hr1', 'b.txt', 'hr1\n'), x=branch('x', 'a.txt', '1\nX\n3\n'),
                 y=branch('y', 'a.txt', '1\nY\n3\n'), z=branch('z', 'c.txt', 'z\n'))
    return Scratch(w / '.git'), heads


def test_stack_conflict_finds_the_base_it_clashes_with(repo):
    s, h = repo
    assert flow.stack_conflict(s, h['main'], [('#1', h['hr1'])], h['z']) is None
    assert flow.stack_conflict(s, h['main'], [('#1', h['hr1']), ('#2', h['x'])], h['y']) == '#2'


def test_merge_commit_has_both_parents(repo):
    s, h = repo
    c = flow.merge_commit(s, h['x'], h['z'], 'm')
    parents = run(s.dir, 'log', '-1', '--format=%P', c).split()
    assert parents == [h['x'], h['z']]
    why = []
    assert flow.merge_commit(s, h['x'], h['y'], 'm', why=why) is None
    assert why and 'conflict' in why[0].lower()


def test_merge_problem_text_reads_exit_conflict_lines_and_markers():
    assert flow.merge_problem_text(1, 'abc\n', '') == 'merge-tree exit 1 (conflict)'
    assert flow.merge_problem_text(0, 'abc\nCONFLICT (content): Merge conflict in a.txt\n', '').startswith('CONFLICT')
    assert 'marker' in flow.merge_problem_text(0, 'abc\n', '+ok\n+<<<<<<< origin/work\n')
    assert flow.merge_problem_text(0, 'abc\n', '+a line that names <<<<<<< in text\n') is None
    assert flow.merge_problem_text(0, 'abc\n', '+fine\n') is None


def test_a_clean_merge_that_adds_conflict_markers_is_refused(repo):
    """Like work 0d249b69: a tip that carries committed <<<<<<< markers."""
    s, h = repo
    w = s.dir[:-len('/.git')]
    run(w, 'checkout', '-q', '-b', 'bad', h['main'])
    with open(f'{w}/d.txt', 'w') as f:
        f.write('<<<<<<< origin/work\nA\n=======\nB\n>>>>>>> tip\n')
    run(w, 'add', '.')
    run(w, 'commit', '-qm', 'bad')
    why = []
    assert flow.merge_commit(s, h['z'], run(w, 'rev-parse', 'HEAD'), 'm', why=why) is None
    assert 'conflict marker' in why[0]


def test_merge_work_refuses_a_conflict_and_leaves_work_alone(repo, tmp_path):
    s, h = repo
    origin = tmp_path / 'origin.git'
    run(tmp_path, 'init', '-q', '--bare', str(origin))
    run(s.dir, 'push', '-q', str(origin), f"{h['x']}:refs/heads/work")
    out = []
    g = {'origin_url': lambda: str(origin), 'ScratchRepo': lambda: _Ctx(s)}
    f = flow.Flow(out=out.append, g=g)
    s.ensure = lambda *a: None
    assert f.merge_work(447, h['y'], 'y-v2') == 1
    assert out[0].startswith('refused: y-v2') and 'work is unchanged' in out[0]
    assert run(s.dir, 'ls-remote', str(origin), 'refs/heads/work').split()[0] == h['x']
    out.clear()
    assert f.merge_work(447, h['z'], 'z') == 0 and out[0].startswith('pushed work')
    assert run(s.dir, 'ls-remote', str(origin), 'refs/heads/work').split()[0] != h['x']


class _Ctx:
    def __init__(self, s):
        self.s = s

    def __enter__(self):
        return self.s

    def __exit__(self, *a):
        return False


# --- the step with a fake hr-gate -------------------------------------------------

def card(n, col, head=None, rank=1, draft=False):
    """rank 0 (a priority milestone) is the soonest due date in the shared pick order (#35)."""
    due = dict(due='2026-11-15', milestone='ptw 15') if rank == board.MILESTONE else {}
    return dict(number=n, state='OPEN', draft=draft, branch=f'b{n}', head=head or f'{n:040d}', title='t',
                col=col, item=f'I{n}', rank=rank, parked=False, body='', **due)


class FakeG(dict):
    def __init__(self, prs, clean=lambda a, b: True, rows=None):
        super().__init__()
        self.prs, self.moves, self.rows = prs, [], rows or []

        class Sc:
            dir, main = '/x', 'main'

            def __enter__(s):
                return s

            def __exit__(s, *a):
                return False

            def ensure_main(s):
                return 'main'

            def ensure(s, *a):
                pass
        self.update(ScratchRepo=Sc, merge_tree_clean=lambda d, a, b: clean(a, b),
                    move=lambda item, col: self.moves.append((item, col)), origin_url=lambda: 'origin',
                    queue_from_board_or_file=lambda: [], fetch=lambda n, refresh=False: {'number': n},
                    list_hr_prs=lambda refresh=False: [], evaluate=lambda pr, **k: (self.rows, None),
                    gql=None)


def make_flow(prs, dry=True, **kw):
    g = FakeG(prs, **kw)
    f = flow.Flow(dry_run=dry, out=lambda line: None, g=g, now=lambda: 10_000)
    cols = {}
    for p in prs.values():
        cols.setdefault(p['col'], []).append(p)
    f.columns = lambda: (prs, cols)
    return f, g


def test_full_staging_pulls_nothing_and_touches_no_ready_pr(monkeypatch):
    prs = {1: card(1, HR), 2: card(2, HR), 3: card(3, ST), 4: card(4, ST), 5: card(5, ST), 6: card(6, RD)}
    f, g = make_flow(prs)
    monkeypatch.setattr(flow, 'stack_conflict', lambda *a: pytest.fail('no check on a Ready PR'))
    f.step()
    assert f.did == [] and g.moves == []


def place_jobs(f, g, n=7):
    """One gate wait of PR n in the Merging place: the worker jobs that stagingplace gives
    Flow.worker_jobs (gate_verdict, status_hold, worker_job_list). tangentswarm #381: the old
    pull's Flow.advance is gone; the place is the only caller."""
    p = card(n, RD)
    _, why = flow.gate_verdict(g.rows)
    held, status_job = f.status_hold(n, g['fetch'](n), p['head'])
    if held:
        why = why + [held]
    jobs = flow.worker_job_list(n, why, status_job)
    if jobs:
        f.worker_jobs(n, p['head'], jobs, p)


@pytest.fixture
def tick_state(tmp_path, monkeypatch):
    from tangentswarm import tick
    monkeypatch.setattr(tick, 'STATE_DIR', tmp_path / 'tick')
    return tmp_path / 'tick'


def told(monkeypatch):
    """Record each text a worker gets (slots.revive)."""
    from tangentswarm import slots
    sent = []
    monkeypatch.setattr(slots, 'revive', lambda n, text, out=print, **k: sent.append((n, text)) or out('sent') or 0)
    return sent


def test_main_busy_exits_75(monkeypatch):
    class B:
        def __enter__(self):
            raise flow.gatelock.Busy('hr-gate --apply 3 pid 1')

        def __exit__(self, *a):
            return False
    monkeypatch.setattr(flow.gatelock, 'gate_lock', lambda name: B())
    assert flow.main(['step']) == flow.gatelock.EXIT_BUSY


def test_merge_work_says_when_the_tip_is_already_in_work(repo, tmp_path):
    s, h = repo
    origin = tmp_path / 'origin.git'
    run(tmp_path, 'init', '-q', '--bare', str(origin))
    run(s.dir, 'push', '-q', str(origin), f"{h['x']}:refs/heads/work")
    out = []
    s.ensure = lambda *a: None
    f = flow.Flow(out=out.append, g={'origin_url': lambda: str(origin), 'ScratchRepo': lambda: _Ctx(s)})
    assert f.merge_work(447, h['main'], 'main') == 0 and 'already in work' in out[0]


def test_pulls_state_reads_the_old_single_pull_file_and_drops_one_pr(tmp_path):
    flow.STATE.write_text('{"pr": 495, "head": "4e", "work": "5b", "asked": true}')
    assert [d['pr'] for d in flow.load_pulls()] == [495] and flow.pulled_prs() == {495}
    flow.save_pull(dict(pr=514, head='f0', work='5b'))
    assert flow.pulled_prs() == {495, 514} and flow.load_pull()['pr'] == 495
    flow.drop_pull(495)
    assert flow.pulled_prs() == {514}
    flow.drop_pull(514)
    assert not flow.STATE.exists()


def test_needs_screenshots_exempts_api_docs_and_tooling():
    from tangentswarm.gatechecks import needs_screenshots as ns
    assert ns(['web/src/a.tsx'])
    assert ns(['app/view.ts', 'api/x.py'])
    assert not ns(['api/routes/x.ts', 'api/models.py'])
    assert not ns(['docs/a.md', 'AGENTS.md'])
    assert not ns(['.github/workflows/ci.yml', 'scripts/x.ts', 'tests/a.test.ts'])
    assert ns(['web/src/a.tsx'], body='This is code-only.')  # web/ files still need shots


# tangentswarm #794: platform #1189's file list (a vitest speed-up) changes only tests.
PR_1189_PATHS = [
    'scripts/affected-tests', 'test/ci/test_affected_tests.py',
    'vitest.config.mts', 'vitest.env.mts', 'vitest.files.mts', 'vitest.setup.mts',
    'web/js/fs/dg-live.test.mts', 'web/js/fs/ui-file-list.remote.test.mts',
    'web/js/mn-menu.test.mts', 'web/js/ui-edit.move.test.mts',
    'web/js/ui-file-clerk.test.mts', 'web/js/vitest-files.test.mts',
    'web/tc/virtual-time.mts',
]


def test_a_test_only_pr_needs_no_screenshots_794():
    from tangentswarm.gatechecks import needs_screenshots as ns
    assert not ns(PR_1189_PATHS)
    assert not ns(PR_1189_PATHS, body='This PR has no visible UI.')


@pytest.mark.parametrize('path', [
    'web/js/a.test.mts', 'web/js/a.spec.ts', 'app/view.test.tsx', 'web/__tests__/a.mts',
    'web/js/__mocks__/net.mts', 'web/test-utils/clock.mts', 'proto/obs-sync/vitest.config.mts',
    'vitest.workspace.ts', 'jest.config.js', 'playwright.config.ts', 'web/tc/virtual-time.mts',
    'web/js/obs/fake-obs.mts',
])
def test_each_test_only_file_is_exempt_794(path):
    from tangentswarm.gatechecks import needs_screenshots as ns
    assert not ns([path])


@pytest.mark.parametrize('extra', [
    'web/js/ui-file-clerk.mts', 'web/tc/Captions.mts', 'web/css/site.css', 'app/view.tsx',
    'web/tc/virtual-time-ui.mts', 'web/js/vitest-files.mts', 'web/latest.mts',
    'web/js/testbed.mts', 'web/index.html', 'web/js/obs/fake-obs-ui.mts',
    'web/js/obs/obs-relay.mts', 'web/js/fake-data.mts',
])
def test_a_real_ui_file_next_to_tests_still_needs_screenshots_794(extra):
    """7a still applies when the PR also changes a non-test UI source file, also with a
    code-only body (web/ and app/ files keep the old rule)."""
    from tangentswarm.gatechecks import needs_screenshots as ns
    assert ns(PR_1189_PATHS + [extra])
    if extra.startswith(('web/', 'app/')):
        assert ns(PR_1189_PATHS + [extra], body='This is code-only.')


# platform #1223 (tangentswarm #816): a proto/ change plus an OBS test and its fake.
PR_1223_PATHS = [
    'proto/punjabi-pronunciation/.gitignore', 'proto/punjabi-pronunciation/README.md',
    'proto/punjabi-pronunciation/REPORT.md', 'proto/punjabi-pronunciation/manifest.tsv',
    'proto/punjabi-pronunciation/pron.py', 'proto/punjabi-pronunciation/report.py',
    'proto/punjabi-pronunciation/requirements.txt', 'proto/punjabi-pronunciation/run.py',
    'proto/punjabi-pronunciation/setup.sh', 'proto/punjabi-pronunciation/test_pron.py',
    'web/js/obs/fake-obs.mts', 'web/js/obs/obs-relay.test.mts',
]


def test_pr_1223_needs_no_screenshots_816():
    from tangentswarm.gatechecks import needs_screenshots as ns, body_problem
    assert not ns(PR_1223_PATHS)
    why = body_problem(PR_1223_PATHS, 'body with no image')
    assert why is None or 'no image' not in why
    # A real OBS UI file in the same PR still needs screenshots.
    assert ns(PR_1223_PATHS + ['web/js/obs/obs-relay.mts'])


# tangentswarm #834: files under web/ and app/ with no visible UI, by class (platform file names).
NO_UI_PATHS = [
    'web/tc/join-fixture.mts', 'web/js/doc-commands.fakes.mts', 'web/tc/dictation-fakes.mts',
    'web/tc/test-shims.mts', 'web/gs/shapes/fixtures/svg-parity.svg', 'web/js/ptw/p13-panel.golden.json',
    'web/ap/pileup-methods.sql', 'web/gs/README-gs.org', 'web/tc/.gitignore', 'web/js/env.d.ts',
    'web/tc/avo-mcp-edits.json', 'web/js/ptw/music-cases.json', 'web/jp/package.json',
    'web/tc/drive-protocol.mts', 'web/js/fs/vc-api.mts', 'web/js/db/sdb-api.mts', 'web/tc/rs-cache.mts',
    'web/tc/WebAudioCache.mts', 'app/talk/talk-api.mts', 'app/talk/fixtures/a.html',
]


@pytest.mark.parametrize('path', NO_UI_PATHS)
def test_a_file_with_no_visible_ui_needs_no_screenshots_834(path):
    from tangentswarm.gatechecks import needs_screenshots as ns
    assert not ns([path])


@pytest.mark.parametrize('path', [
    'web/js/site/site-profiles.json', 'web/js/ptw/ptw-types.mts', 'web/js/ptw/ptw-theme.mts',
    'web/theme.json', 'web/tc/help/help-catalog.mts', 'web/ui/ui.css', 'web/ui/ui.html', 'web/ap/term.htm',
    'web/ui/mag.svg', 'web/gs/fonts/PressStart2P.ttf', 'web/scene.gsd', 'web/tc/Captions.mts',
    'web/tc/api-panel.mts', 'web/js/ui-cache-view.mts', 'web/tc/fixture-picker.mts', 'web/js/vc-api.tsx',
    'app/avo/protocol.html', 'app/talk/talk.mts',
])
def test_a_file_that_can_be_visible_ui_still_needs_screenshots_834(path):
    """Alone, and next to files of every waived class; the body never waives it."""
    from tangentswarm.gatechecks import needs_screenshots as ns, body_problem
    assert ns([path]) and ns(NO_UI_PATHS + [path])
    assert ns([path], body='No visible UI changes.')
    assert 'no image' in body_problem(NO_UI_PATHS + [path], 'body with no image')


# platform #1380 (tangentswarm #938): its files under web/, and the other fs client modules.
PR_1380_PATHS = ['web/js/fs/WebDavFs.mts', 'web/js/fs/direct-upload.mts', 'web/js/fs/direct-upload.test.mts']


@pytest.mark.parametrize('path', PR_1380_PATHS + [f'web/js/fs/{m}.mts' for m in (
    'ElectronFs', 'IFs', 'IFileSystem', 'anim-clerk', 'autosave-pref', 'draft-file', 'mn-live',
    'outline-file-ops', 'outline-format', 'remote-fs', 'save-as')])
def test_an_fs_client_module_needs_no_screenshots_938(path):
    from tangentswarm.gatechecks import needs_screenshots as ns
    assert not ns([path])


def test_pr_1380_needs_no_screenshots_938():
    from tangentswarm.gatechecks import needs_screenshots as ns, body_problem
    paths = PR_1380_PATHS + ['api/tcode/fs_direct.py', 'ref/api.md', 'tools/mna/ops.json']
    assert not ns(paths) and 'no image' not in (body_problem(paths, 'body with no image') or '')


@pytest.mark.parametrize('path', [
    'web/js/fs/ui-file-list.mts', 'web/js/fs/vc-status-view.mts', 'web/js/fs/vc-plugin.mts',
    'web/js/fs/save-conflict.mts', 'web/js/fs/autosave-sidecar.mts',  # each draws a dialog
    'web/js/fs/storage-usage.mts', 'web/js/fs/load-error.mts', 'web/js/fs/fs-ext-gsd.mts',
    'web/js/fs/new-module.mts',                                       # not read by hand yet
    'web/js/fs/WebDavFs.css', 'web/js/WebDavFs.mts', 'web/js/fs/ui/WebDavFs.mts',
])
def test_a_ui_or_unknown_fs_file_still_needs_screenshots_938(path):
    from tangentswarm.gatechecks import needs_screenshots as ns
    assert ns([path]) and ns(PR_1380_PATHS + [path])


# platform #1585 (tangentswarm #1063): a compile warning, with no change on screen.
PR_1585_PATHS = ['api/ts/README.md', 'api/ts/test/anim-warnings.test.mjs', 'web/tc/scene-compile.mts']


def test_pr_1585_needs_no_screenshots_1063():
    from tangentswarm.gatechecks import needs_screenshots as ns, body_problem
    assert not ns(PR_1585_PATHS)
    assert 'no image' not in (body_problem(PR_1585_PATHS, 'body with no image') or '')


@pytest.mark.parametrize('path', ['web/tc/scene-compile.css', 'web/tc/scene-compile.tsx', 'web/tc/compile.mts',
                                  'web/tc/scene-compile-view.mts', 'web/tc/AnimCompiler.mts', 'web/index.html'])
def test_a_ui_file_next_to_a_compile_module_still_needs_screenshots_1063(path):
    from tangentswarm.gatechecks import needs_screenshots as ns
    assert ns([path]) and ns(PR_1585_PATHS + [path])


def test_the_no_ui_globs_are_per_repo_1063(cfg):
    """A repo's list replaces the default for that repo only. No repo means the main repo."""
    from tangentswarm import localcfg
    from tangentswarm.gatechecks import needs_screenshots as ns, body_problem
    main, build, comp = localcfg.MAIN_REPO, ['web/js/build-sha.mts'], ['web/tc/scene-compile.mts']
    cfg(f'[screenshots]\nno_ui = {{ "{main.upper()}" = ["web/js/build-*.mts"], "o/off" = [] }}\n')
    assert not ns(build) and not ns(build, repo=main) and ns(comp)
    assert ns(build, repo='o/other') and not ns(comp, repo='o/other')
    assert ns(comp, repo='o/off')
    assert 'no image' in body_problem(build, 'x', repo='o/other')
    assert 'no image' not in (body_problem(build, 'x', repo=main) or '')


def test_a_wide_glob_never_waives_styles_or_markup_1063(cfg):
    from tangentswarm.gatechecks import needs_screenshots as ns
    cfg('[screenshots]\nno_ui = { "o/r" = ["web/*"] }\n')
    assert not ns(['web/js/a/b.mts'], repo='o/r')
    for path in ('web/a.css', 'web/a.html', 'web/a.htm', 'web/a.tsx', 'web/a.jsx', 'web/a.svg'):
        assert ns([path], repo='o/r'), path


@pytest.mark.parametrize('value', ['"*"', '["*"]', '{ "o/r" = "*" }', '{ "o/r" = ["*", 1] }'])
def test_a_no_ui_value_of_the_wrong_shape_waives_nothing_1063(cfg, value):
    from tangentswarm.gatechecks import needs_screenshots as ns
    cfg(f'[screenshots]\nno_ui = {value}\n')
    assert ns(['web/js/app.mts'], repo='o/r') and ns(['web/tc/scene-compile.mts'], repo='o/r')


def test_body_problem_waives_a_pr_with_no_visible_ui_834():
    from tangentswarm.gatechecks import body_problem
    assert 'no image' not in (body_problem(NO_UI_PATHS, 'body with no image') or '')


def test_worker_texts_carry_the_no_ui_waiver_834(tmp_path):
    """The brief (local and cloud), the brief line and the screenshot relay give the same rule."""
    from tangentswarm import launches
    from tangentswarm.gatechecks import NO_UI_RULE
    from tangentswarm.launcher import brief_text
    brief = tmp_path / 'b.md'
    brief.write_text('x')
    texts = [flow.shots_text(7), launches.brief_line(str(brief))]
    texts += [brief_text(5, 't', 'b', 7, runner=r) for r in ('local', 'cloud')]
    assert all(NO_UI_RULE in t for t in texts)
    assert NO_UI_RULE.isascii() and '\n' not in NO_UI_RULE


def test_the_longest_worker_jobs_relay_fits_the_revive_limit_834():
    """slots.one_line refuses a longer text, and then the worker never gets its jobs."""
    from tangentswarm import slots
    from tangentswarm.gatechecks import NO_UI_RULE, STATUS_RULE, status_text
    jobs = flow.worker_job_list(99999, ['7a x', '7b ' + 'y' * 400, 'body: z'], status_text(99999, ['a' * 200] * 6))
    assert [k for k, _ in jobs] == ['shots', 'body', 'status']
    text = slots.one_line('\n\n'.join(t for _, t in jobs))
    assert text.count(STATUS_RULE) == 1 and NO_UI_RULE in text


def test_body_problem_takes_the_test_only_exemption_794():
    """The promotion fast path (body_problem) uses the same rule as hr-gate's 7a row."""
    from tangentswarm.gatechecks import body_problem
    why = body_problem(PR_1189_PATHS, 'body with no image')
    assert why is None or 'no image' not in why
    why = body_problem(PR_1189_PATHS + ['web/js/ui-file-clerk.mts'], 'body with no image')
    assert why and 'no image' in why


def test_shots_relay_tells_the_worker_to_use_a_throwaway_user_or_scratch_root():
    """#64: the screenshot relay sends a worker to staging, so it carries the scratch rule."""
    from tangentswarm.gatechecks import SCRATCH_RULE
    text = flow.shots_text(7)
    assert SCRATCH_RULE in text and 'staging' in text and text.isascii()


def test_the_screenshot_job_asks_for_a_local_run_of_the_real_app():
    """tangentswarm #795: the job comes in Pre-Merge, before staging serves the head."""
    text = flow.shots_text(7)
    assert 'local run of the real app' in text and 'does not serve your head yet' in text
    assert 'it serves work with your head' not in text


# --- tangentswarm #101: drop parking ---------------------------------------------

def test_a_conflicting_pr_with_no_worktree_waits_for_a_worker_start_with_its_relay(monkeypatch):
    """No worktree to resume: the relay file is the brief of an unstarted record; the start
    retry starts its worker when capacity frees (no capacity check here: it only waits)."""
    from tangentswarm import slots
    monkeypatch.setattr(slots, 'revive', lambda n, text, out=print, **k: out('refused: worktree /x is gone') or 1)
    monkeypatch.setattr(slots, 'conflict_capacity', lambda: pytest.fail('no capacity check: it waits'))
    f, g = make_flow({7: card(7, RD)}, dry=False)
    assert f.fail(card(7, RD), 'conflicts with main', relay='merge-main', text='Coordinator: #7 merge main') is True
    assert g.moves == [('I7', IP)]
    rec = slots.load()['unstarted']['7']
    assert rec['brief'] == str(flow.RELAY_DIR / 'relay-7-merge-main.md') and rec['branch'] == 'b7'
    assert (flow.RELAY_DIR / 'relay-7-merge-main.md').read_text() == 'Coordinator: #7 merge main\n'
    assert '7' not in slots.load()['queued'] and 7 in slots.waiting()


def test_any_other_refusal_still_moves_and_queues_the_feedback(monkeypatch):
    from tangentswarm import slots
    monkeypatch.setattr(slots, 'revive', lambda n, text, out=print, **k: out('refused: another resume runs') or 1)
    f, g = make_flow({7: card(7, RD)}, dry=False)
    assert f.fail(card(7, RD), 'conflicts with main', text='Coordinator: #7 merge main') is True
    assert g.moves == [('I7', IP)] and slots.load()['queued']['7']['text'] == 'Coordinator: #7 merge main'


def test_a_no_worktree_pr_with_no_branch_on_its_card_reads_it_from_github(monkeypatch):
    """Codex on PR #109: the start needs the branch; a card without one gets it from GitHub,
    and with none at all the feedback stays queued with its relay. Same rule for the -vN
    worker start (start_worker)."""
    from tangentswarm import slots
    monkeypatch.setattr(slots, 'revive', lambda n, text, out=print, **k: out('refused: worktree /x is gone') or 1)
    monkeypatch.setattr(flow, 'head_branch', lambda n: {7: 'ptw/b7'}.get(n, ''))
    f, g = make_flow({}, dry=False)
    for n in (7, 8):
        assert f.fail(dict(number=n, head='h' * 40, item=f'I{n}', col=RD), 'conflicts', text=f'fix {n}') is True
    st = slots.load()
    assert st['unstarted']['7']['branch'] == 'ptw/b7' and '8' not in st['unstarted']
    assert st['queued']['8']['relay'] == str(flow.RELAY_DIR / 'relay-8-gate.md') and 8 in slots.waiting()
    monkeypatch.setattr(slots, 'conflict_capacity', lambda: (True, ''))
    monkeypatch.setattr('tangentswarm.spool.submit', lambda *a, **k: pytest.fail('no start on an empty branch'))
    assert 'branch is unknown' in f.start_worker(dict(number=9), flow.RELAY_DIR / 'r9.md', 'gone')


STATUS_BODY = 'Check it on staging: /x.\nNot on staging yet.'


@pytest.mark.parametrize('rows, kind', [
    ([('1 not draft', True, 'ready')], 'status'),
    ([('7a screenshots current', False, 'no image in body')], 'shots'),  # the same bug in the screenshot job
])
def test_a_worker_job_for_a_gone_worktree_queues_a_worker_start(monkeypatch, tick_state, tmp_path, rows, kind):
    """Codex on PR #133: a refusal such as "worktree /x is gone" was only logged, every pass.
    Now the relay is saved and a worker start is queued with it, once per head."""
    from tangentswarm import slots
    monkeypatch.setattr(flow, 'RELAY_DIR', tmp_path)
    prs = {7: card(7, RD)}
    f, g = make_flow(prs, dry=False, rows=rows)
    g['fetch'] = lambda n, refresh=False: {'number': n, 'body': STATUS_BODY if kind == 'status' else 'Where to see: /x.'}
    monkeypatch.setattr('tangentswarm.alerts.incident', lambda *a, **k: None)
    revived, started = [], []
    monkeypatch.setattr(slots, 'revive', lambda n, text, out=print, **k: revived.append(n) or out('worktree /x is gone') or 1)
    monkeypatch.setattr(slots, 'start_later', lambda n, branch, relay: started.append((n, branch, relay.name)) or True)
    place_jobs(f, g)
    place_jobs(f, g)
    assert revived == [7] and started == [(7, 'b7', 'relay-7-jobs.md')]
    assert (tmp_path / 'relay-7-jobs.md').read_text().strip()


def test_a_held_status_relay_is_queued(monkeypatch, tick_state, tmp_path):
    from tangentswarm import slots
    monkeypatch.setattr(flow, 'RELAY_DIR', tmp_path)
    prs = {7: card(7, RD)}
    f, g = make_flow(prs, dry=False, rows=[('1 not draft', True, 'ready')])
    g['fetch'] = lambda n, refresh=False: {'number': n, 'body': STATUS_BODY}
    monkeypatch.setattr('tangentswarm.alerts.incident', lambda *a, **k: None)
    queued = []
    monkeypatch.setattr(slots, 'revive', lambda n, text, out=print, **k: out('no rework slot') or 3)
    monkeypatch.setattr(slots, 'queue_revive', lambda n, text, **k: queued.append((n, k['relay'])))
    place_jobs(f, g)
    assert queued == [(7, str(tmp_path / 'relay-7-jobs.md'))]


SHOTS_ROW = [('7a screenshots current', False, 'no image in body')]


def test_both_worker_jobs_go_in_one_queued_relay(monkeypatch, tick_state, tmp_path):
    """Codex on PR #133: the revive queue keeps one entry per PR, so the screenshot job
    replaced the queued status job. Now one relay holds every open job."""
    from tangentswarm import slots
    monkeypatch.setattr(flow, 'RELAY_DIR', tmp_path)
    prs = {7: card(7, RD)}
    f, g = make_flow(prs, dry=False, rows=SHOTS_ROW)
    g['fetch'] = lambda n, refresh=False: {'number': n, 'body': STATUS_BODY}
    monkeypatch.setattr('tangentswarm.alerts.incident', lambda *a, **k: None)
    queued, revived = [], []
    monkeypatch.setattr(slots, 'revive', lambda n, text, out=print, **k: revived.append(n) or out('no rework slot') or 3)
    monkeypatch.setattr(slots, 'queue_revive', lambda n, text, **k: queued.append(text))
    place_jobs(f, g)
    place_jobs(f, g)
    assert revived == [7] and len(queued) == 1
    assert 'needs screenshots' in queued[0] and 'Not on staging yet.' in queued[0]
    assert (tmp_path / 'relay-7-jobs.md').read_text().strip() == queued[0]


def test_a_new_job_resends_every_open_job(monkeypatch, tick_state, tmp_path):
    """The status job went out alone; when screenshots are needed later on the same head,
    the new relay carries both, so a replace in the queue loses nothing."""
    from tangentswarm import slots
    monkeypatch.setattr(flow, 'RELAY_DIR', tmp_path)
    prs = {7: card(7, RD)}
    f, g = make_flow(prs, dry=False, rows=[('1 not draft', True, 'ready')])
    g['fetch'] = lambda n, refresh=False: {'number': n, 'body': STATUS_BODY}
    monkeypatch.setattr('tangentswarm.alerts.incident', lambda *a, **k: None)
    sent = []
    monkeypatch.setattr(slots, 'revive', lambda n, text, out=print, **k: sent.append(text) or out('sent') or 0)
    place_jobs(f, g)
    g.rows = SHOTS_ROW
    place_jobs(f, g)
    place_jobs(f, g)
    assert len(sent) == 2 and 'needs screenshots' not in sent[0]
    assert 'needs screenshots' in sent[1] and 'Not on staging yet.' in sent[1]


def test_both_jobs_for_a_gone_worktree_start_one_worker_with_both(monkeypatch, tick_state, tmp_path):
    from tangentswarm import slots
    monkeypatch.setattr(flow, 'RELAY_DIR', tmp_path)
    prs = {7: card(7, RD)}
    f, g = make_flow(prs, dry=False, rows=SHOTS_ROW)
    g['fetch'] = lambda n, refresh=False: {'number': n, 'body': STATUS_BODY}
    monkeypatch.setattr('tangentswarm.alerts.incident', lambda *a, **k: None)
    started = []
    monkeypatch.setattr(slots, 'revive', lambda n, text, out=print, **k: out('worktree /x is gone') or 1)
    monkeypatch.setattr(slots, 'start_later', lambda n, branch, relay: started.append(relay) or True)
    place_jobs(f, g)
    brief_text = started[0].read_text()
    assert len(started) == 1 and 'needs screenshots' in brief_text and 'Not on staging yet.' in brief_text


BODY_ROWS = [('7b PR body template', False, "missing heading '## Steps to reproduce'")]


def test_a_body_template_wait_is_a_worker_job_with_an_alert(monkeypatch, tick_state, tmp_path):
    """tangentswarm #149: platform #574 waited 61 min and #695 8 h on 7b, and nothing asked the
    worker to fix the body. Now the worker gets the job at once (once per head), and after
    BODY_ALERT_AFTER s Michal gets one alert (the Merging place calls body_alert, #381)."""
    from tangentswarm import alerts
    monkeypatch.setattr(flow, 'RELAY_DIR', tmp_path)
    sent = told(monkeypatch)
    alerted = []
    monkeypatch.setattr(alerts, 'alert', lambda text, key, pr=None, **k: alerted.append((key, pr, text)) or True)
    prs = {7: card(7, RD)}
    f, g = make_flow(prs, dry=False, rows=BODY_ROWS)
    g['fetch'] = lambda n, refresh=False: {'number': n, 'body': 'Fixes #1\n\n## Before\n\nx\n'}
    place_jobs(f, g)
    place_jobs(f, g)
    assert len(sent) == 1 and sent[0][0] == 7 and "missing heading '## Steps to reproduce'" in sent[0][1]
    assert '## Steps to reproduce' in sent[0][1] and 'Do not change code' in sent[0][1]
    assert alerted == []
    _, why = flow.gate_verdict(BODY_ROWS)
    f.body_alert(7, f'{7:040d}', flow.BODY_ALERT_AFTER, why)
    assert [(k, pr) for k, pr, _ in alerted] == [(f"body-blocked:7@{7:040d}", 7)]
    assert alerted[0][2].startswith('BODY_BLOCKED #7: its pull has waited')


def test_a_rate_limit_is_never_no_worker():
    """tangentswarm #259: "not in the registry" from a rate-limited lookup queues no worker start."""
    assert flow.no_worker("refused: #759: not in the registry and gh has no PR #759")
    assert not flow.no_worker("RateLimited: GitHub rate limit after 4 tries: gh api repos/x: not in the registry")
    assert not flow.no_worker("refused: #759: not in the registry: API rate limit exceeded")


# tangentswarm #810: platform #1205's file list changes backend .mts files outside api/
# (auth/store/*.mts) and no web/ or app/ file.
PR_1205_PATHS = [
    'api/ts/app.mts', 'api/ts/auth/wd-key-rules.mts', 'api/ts/docs/guides.mts',
    'api/ts/fs/upload-url.mts', 'api/ts/fs/wd-keys.mts', 'api/ts/fs/wd.mts',
    'api/ts/ops/docs.mts', 'api/ts/ops/table.mts', 'api/ts/test/wd-keys.test.mjs',
    'api/ts/test/webdav.test.mjs',
    'auth/server.mjs', 'auth/store/core.mts', 'auth/store/postgres.mts',
    'auth/store/sqlite.mts', 'auth/store/types.mts', 'auth/test-webdav-keys.mjs',
    'auth/webdav-api.mjs',
    'ref/api.md', 'ref/webdav.md',
    'svc/mcp/test/guide.test.mts',
    'tools/mna/ops.json', 'tools/mna/src/main.rs', 'tools/mna/src/wd.rs',
]


def test_a_backend_only_pr_needs_no_screenshots_810():
    from tangentswarm.gatechecks import needs_screenshots as ns
    assert not ns(PR_1205_PATHS)
    assert not ns(PR_1205_PATHS, body='no image here')


@pytest.mark.parametrize('path', [
    'auth/store/core.mts', 'auth/server.mjs', 'svc/mcp/x.ts', 'tools/x/a.js',
    'src/server.tsx', 'lib/style.css', 'proto/x/index.html', 'icons/a.svg',
    'app/build.py', 'app/README.md', 'web/README.md',
])
def test_a_file_outside_the_ui_folders_needs_no_screenshots_810(path):
    from tangentswarm.gatechecks import needs_screenshots as ns
    assert not ns([path])


@pytest.mark.parametrize('extra', ['web/js/ui-file-clerk.mts', 'web/index.html',
                                   'web/img/logo.png', 'app/view.tsx', 'app/style.css'])
def test_a_ui_file_next_to_backend_files_still_needs_screenshots_810(extra):
    """7a still applies to a web/ or app/ UI change in the same PR, also with a code-only body."""
    from tangentswarm.gatechecks import needs_screenshots as ns, body_problem
    assert ns(PR_1205_PATHS + [extra])
    assert ns(PR_1205_PATHS + [extra], body='This is code-only.')
    why = body_problem(PR_1205_PATHS + [extra], 'body with no image')
    assert why and 'no image' in why
