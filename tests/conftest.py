import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# tangentswarm #530: the real home of the run, read before any test points HOME at tmp_path.
# tests/liveguard.py refuses each write under it while a test runs (the live swarm state).
REAL_HOME = os.path.expanduser('~')
CHECKOUT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# tangentswarm #360: modules read SWARM_* / TANGENTSWARM_* settings at import (cursor_workers.MODEL
# from SWARM_CURSOR_MODEL). The live units set some of them, and a run started from a service
# inherits them. Drop them all before any tangentswarm import, so the suite never depends on the
# caller's environment. A test that needs one sets it with monkeypatch.setenv.
SCRUBBED_ENV = {k: os.environ.pop(k) for k in list(os.environ) if k.startswith(('SWARM_', 'TANGENTSWARM_'))}
# tangentswarm #321: no test may hardcode a config value (the Project 6 cap, a memory floor ...).
# TANGENTSWARM_TEST_KNOBS sets chosen SWARM_* knobs to other values for one run, before the
# imports read them. The deploy test run uses deploy.TEST_KNOBS, so a test that assumes a
# default fails at review time, not at deploy.
import testknobs  # noqa: E402
TEST_KNOBS = testknobs.ACTIVE
TEST_KNOBS.update(testknobs.parse_knobs(SCRUBBED_ENV.get('TANGENTSWARM_TEST_KNOBS', '')))
os.environ.update(TEST_KNOBS)
# the private infra config: the tests use the placeholders of config.example.toml, never the real file
os.environ['TANGENTSWARM_CONFIG'] = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                                 'tangentswarm', 'config.example.toml')
# tangentswarm #952: fail loudly when anything in this process opens the real config. On before the
# first tangentswarm import, because modules read the config when they are imported.
import liveguard  # noqa: E402
liveguard.deny_reads(liveguard.real_configs(REAL_HOME, {**os.environ, 'TANGENTSWARM_CONFIG': '', **SCRUBBED_ENV},
                                            CHECKOUT))


from tangentswarm import deploy as _deploy  # noqa: E402
_REAL_DEPLOY_START = _deploy.start
from tangentswarm import stagingdeploy as _stagingdeploy  # noqa: E402
_REAL_STAGING_START = _stagingdeploy.start


def _git(cwd, *a):
    import subprocess
    return subprocess.run(['git', *a], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def wt(tmp_path, monkeypatch):
    """A worker worktree ~/ver/platform.feat (on branch feat, pushed to a bare origin). Shared by
    test_stophook, test_needsinput, test_spool, test_worker_mcp and test_worktree_pr (tangentswarm #154:
    a shared fixture lives here). test_slots has its own wt, which wins in that module."""
    from tangentswarm import slots, tick
    run = _git
    monkeypatch.setattr(slots, 'WORKTREE_PARENT', tmp_path)
    monkeypatch.setattr(tick, 'STATE_DIR', tmp_path / 'tick-state')
    origin = tmp_path / 'origin.git'
    run(tmp_path, 'init', '-q', '--bare', '-b', 'main', str(origin))
    w = tmp_path / 'platform.feat'
    run(tmp_path, 'clone', '-q', str(origin), str(w))
    run(w, 'config', 'user.email', 't@example.com')
    run(w, 'config', 'user.name', 't')
    (w / 'a.txt').write_text('1\n')
    run(w, 'add', '.')
    run(w, 'commit', '-qm', 'base')
    run(w, 'push', '-q', 'origin', 'HEAD:main')
    run(w, 'checkout', '-q', '-b', 'feat')
    (w / 'b.txt').write_text('feat\n')
    run(w, 'add', '.')
    run(w, 'commit', '-qm', 'feat')
    run(w, 'push', '-q', 'origin', 'feat')
    return w


@pytest.fixture
def swarm_made_trees(monkeypatch):
    """tangentswarm #538: board.worktree_repo counts only a tree that the swarm made (its marker,
    board.mark_tree). With this fixture every tree with a worker tree name counts as made by the
    swarm: for a test of another rule whose worker trees are bare paths or plain scratch repos.
    tests/test_worker_tree_marker.py tests the marker itself, with real worktrees."""
    from tangentswarm import board
    monkeypatch.setattr(board, 'swarm_made', lambda repo, name, path: True)


@pytest.fixture
def codex_reads(monkeypatch):
    """tangentswarm #154: the MinBot check reads advance.codex_details. With this fixture each
    PR is Codex clean on its head with green CI; a test sets reads[n] to change that. A module
    turns it on with pytestmark = pytest.mark.usefixtures('codex_reads')."""
    from minbotfake import codex_read
    from tangentswarm import advance
    reads = {}
    monkeypatch.setattr(advance, 'codex_details', lambda gql, n, repo=None: reads.get(n) or codex_read(n))
    return reads


@pytest.fixture
def cloud_bins(tmp_path, monkeypatch):
    """The vendor CLIs of cloudworkers as fixed paths, and its state in tmp_path. Shared by test_cloudworkers and
    test_cloud_takeover, which turn it on with pytestmark = pytest.mark.usefixtures('cloud_bins')."""
    from tangentswarm import alerts, cloudworkers
    monkeypatch.setattr(cloudworkers, 'binary', lambda agent: '/bin/' + agent)
    monkeypatch.setattr(alerts, 'STATE', tmp_path / 'watch' / 'state.json')


@pytest.fixture
def brief_path(tmp_path):
    """tangentswarm #818: brief_line takes only an existing brief file. A real one, for tests
    that only need a valid brief path."""
    path = tmp_path / 'briefs' / 'b.md'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('the brief')
    return str(path)


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    """cfg(text) writes a private infra config and makes it the one that tangentswarm.config reads."""
    from tangentswarm import config

    def write(text):
        p = tmp_path / f'config-{len(list(tmp_path.glob("config-*.toml")))}.toml'
        p.write_text(text)
        monkeypatch.setenv('TANGENTSWARM_CONFIG', str(p))
        config._cache.pop(p, None)
        return p
    return write


@pytest.fixture
def board_cfg(tmp_path, monkeypatch):
    """board_cfg(text, age) writes the config file that board.reload reads (boardcfg.make_board_cfg)."""
    from boardcfg import make_board_cfg
    return make_board_cfg(tmp_path, monkeypatch)


@pytest.fixture
def world(tmp_path):
    """The pre-merge scratch repo (premergeworld.make_world): (w, s, h, origin)."""
    from premergeworld import make_world
    return make_world(tmp_path)


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    """Keep logs, auth db and config out of the real home directory. HOME points at an
    empty temp dir, so a launch in a test can never pre-trust anything in the real
    ~/.claude.json or ~/.codex/config.toml, and nothing watches a real tmux pane."""
    monkeypatch.setenv('TANGENTSWARM_STATE_DIR', str(tmp_path / 'state'))
    monkeypatch.setenv('TANGENTSWARM_CONFIG_DIR', str(tmp_path / 'config'))
    (tmp_path / 'home').mkdir(exist_ok=True)
    monkeypatch.setenv('HOME', str(tmp_path / 'home'))
    for var in ('CLAUDE_CONFIG_DIR', 'CODEX_HOME'):
        monkeypatch.delenv(var, raising=False)
    # tangentswarm #321: no pin of a config value here (#320 pinned p6cap.LIVE_TARGET to 4).
    # A test that depends on a knob reads it, or sets it with monkeypatch and asserts on that.
    from tangentswarm import localtests  # tangentswarm #772: no test makes a real systemd scope
    monkeypatch.setattr(localtests, 'scope_ok', lambda env: False)
    for var in list(os.environ):  # a SWARM_* set after the import-time scrub (a test module, a plugin)
        if var.startswith('SWARM_') and var not in TEST_KNOBS:
            monkeypatch.delenv(var, raising=False)
    from tangentswarm import worktrees
    monkeypatch.setattr(worktrees, '_watch_startup',
                        lambda pane, agent, wait=None: {'state': 'unwatched', 'blocked': None})
    for var in list(os.environ):
        if var.startswith(('TANGENTSWARM_AUTH_', 'TANGENTSWARM_API_KEY', 'TANGENTSWARM_AGENT_')):
            monkeypatch.delenv(var, raising=False)
    for var in ('CURSOR_API_KEY', 'SWARM_CURSOR_KEY_FILE'):  # tangentswarm #188: never the real key
        monkeypatch.delenv(var, raising=False)
    from tangentswarm import cursor_api

    def no_cursor(*a, **k):
        raise AssertionError('a test called the real Cursor API')
    monkeypatch.setattr(cursor_api, 'urlopen', no_cursor)
    # tangentswarm #189: the blocked_by read never runs gh in a test; by default no issue has a
    # blocker. A test that needs blockers sets blockers._gh (or passes sh) itself.
    from tangentswarm import blockers
    monkeypatch.setattr(blockers, '_gh', lambda argv: '[[]]')
    # tangentswarm #1054: the cloud-worker lookup with no gql of its own reads nothing in a test, and no
    # answer stays for the next test. A test that needs GitHub's answer passes a gql (tests/cloudfake.py).
    from tangentswarm import cloudworkers
    monkeypatch.setattr(cloudworkers, 'default_gql', lambda: None)
    monkeypatch.setattr(cloudworkers, '_looked', {})
    # tangentswarm #1062: the read of the `cloud` label never runs gh in a test; by default no PR has it
    monkeypatch.setattr(cloudworkers, '_gh', lambda argv: '{"data": {"repository": {"pullRequests": {"nodes": []}}}}')
    monkeypatch.setattr(cloudworkers, '_SEEN', {})
    # tangentswarm #517: the open-PR read never runs gh in a test; by default no open PR covers an
    # issue. A test that needs open PRs sets covered._gh (or passes sh) itself.
    from tangentswarm import covered
    monkeypatch.setattr(covered, '_gh', lambda argv: (
        '{"data": {"repository": {"issue": null, "pullRequests": {"pageInfo": {"hasNextPage": false}, "nodes": []}}}}'))
    # tangentswarm #982: the plan-issue read never runs gh in a test; by default every issue is real
    # work. A test that needs a plan issue sets umbrella._gh itself.
    from tangentswarm import umbrella
    monkeypatch.setattr(umbrella, '_gh', lambda argv: '{"body": "Fix it."}')
    # PR #677: localtests reads its paths at import, from the real HOME. Never read the live
    # Staging tests switch (staging-tests.json, test-mode) or write a live run record.
    from tangentswarm import localtests
    lt = tmp_path / 'home' / '.local' / 'state' / 'swarm-flow'
    for name, sub in (('STATE_ROOT', ''), ('OVERRIDES', 'staging-tests.json'), ('LEGACY_MODE_FILE', 'test-mode'),
                      ('STATE_DIR', 'local-tests'), ('WORKTREE_ROOT', 'local-ci'), ('DEPS_DIR', 'local-test-deps')):
        monkeypatch.setattr(localtests, name, lt / sub if sub else lt)
    monkeypatch.setattr(localtests, 'TEST_SLOT', tmp_path / 'home' / 'bin' / 'test-slot')
    from tangentswarm import board
    monkeypatch.setattr(board, 'FT_STATE', tmp_path / 'swarm-fasttrack.json')
    # tangentswarm #502: the new-issue grace never waits for real in a test. A test that checks
    # the wait sets ex.grace_sleep itself.
    from tangentswarm import webhook
    monkeypatch.setattr(webhook.Executor, 'grace_sleep', staticmethod(lambda s: None))
    move_slept = []  # tangentswarm #299: a rate-limited board move waits on this fake, never for real
    monkeypatch.setattr(board, 'MOVE_SLEEP', [move_slept.append])
    monkeypatch.setattr(board, 'MOVE_SLEPT', move_slept, raising=False)
    from tangentswarm import readywake  # tangentswarm #208, #414: never a real Ready sweep queued in a test
    ready_calls = []
    monkeypatch.setattr(readywake, 'REAL_QUEUE', readywake.queue, raising=False)
    monkeypatch.setattr(readywake, 'queue', lambda n, repo, pr, head: ready_calls.append([str(n), repo, str(pr), head]))
    monkeypatch.setattr(readywake, 'CALLS', ready_calls, raising=False)
    drafted = []  # tangentswarm #95: never a real gh pr ready --undo in a test
    monkeypatch.setattr(board, 'REAL_MAKE_DRAFT', board.make_draft, raising=False)
    monkeypatch.setattr(board, 'make_draft', lambda n, repo, sh=None: drafted.append((n, repo)) or True)
    monkeypatch.setattr(board, 'DRAFTED', drafted, raising=False)
    from tangentswarm import boards  # tangentswarm #558: never the real shared board snapshots
    monkeypatch.setattr(boards, 'SNAP_DIR', tmp_path / 'swarm-boards')
    from tangentswarm import prcache  # tangentswarm #568: never the real shared PR reads
    monkeypatch.setattr(prcache, 'DIR', tmp_path / 'swarm-prs')
    from tangentswarm import watchdog as _wd  # tangentswarm #568: never the real pass schedule
    monkeypatch.setattr(_wd, 'SCHEDULE', tmp_path / 'watch-schedule.json')
    from tangentswarm import mergecleanup  # tangentswarm #118: never the real pending store
    monkeypatch.setattr(mergecleanup, 'STORE', tmp_path / 'merge-cleanup.json')
    from tangentswarm import parking  # tangentswarm #219: never the real parked record or intents
    monkeypatch.setattr(parking, 'RECORD', tmp_path / 'parked.tsv')
    monkeypatch.setattr(parking, 'LEGACY', tmp_path / 'claude-parked.tsv')
    monkeypatch.setattr(parking, 'INTENT', tmp_path / 'park-intent.json')
    monkeypatch.setattr(parking, 'IDLE_STATE', tmp_path / 'park-idle.json')
    monkeypatch.setattr(parking, 'EXCLUDE', tmp_path / 'park-exclude')
    monkeypatch.setattr(parking, 'LOCKS', tmp_path / 'park-locks')
    monkeypatch.setattr(parking, 'PENDING', tmp_path / 'park-pending.json')
    from tangentswarm import exitmenu  # tangentswarm #366: the sanity check never reads a real tmux
    monkeypatch.setattr(exitmenu, 'on_menu_panes', lambda ops=None: [])
    monkeypatch.setattr(parking, 'still_wanted', lambda repo, n: None)  # Codex on PR #392: no GitHub read
    monkeypatch.setattr(parking, 'SCREENS', tmp_path / 'park-screens')  # tangentswarm #367
    monkeypatch.setattr(parking, 'FAST_STATE', tmp_path / 'park-fast.json')
    monkeypatch.setattr(parking, 'CLEARED_PASTES', tmp_path / 'cleared-pastes')  # tangentswarm #743
    monkeypatch.setattr(parking, 'FAST', False)  # never a real tmux pass from a daemon test
    from tangentswarm import tmuxrecover  # tangentswarm #1013: never a real tmux server from a daemon test
    monkeypatch.setattr(tmuxrecover, 'ENABLED', False)
    monkeypatch.setattr(tmuxrecover, 'STATE', tmp_path / 'tmux-workers.json')
    monkeypatch.setattr(parking, 'exited_pass', lambda **kw: [])  # tangentswarm #547: the sweep's, never real tmux
    monkeypatch.setattr(parking, 'adopt_of_pr', lambda *a, **kw: None)  # tangentswarm #592: never real tmux
    monkeypatch.setattr(parking, 'capture_pane', lambda pane: f'last screen of {pane}\n')  # no real tmux
    from tangentswarm import mergequeue  # tangentswarm #779: a daemon test never makes a real tmux window
    monkeypatch.setattr(mergequeue, 'WINDOW', '')
    from tangentswarm import brief  # parking.ticket_of reads the briefs: never the real ones
    monkeypatch.setattr(brief, 'BRIEF_DIR', tmp_path / 'briefs')
    from tangentswarm import moves
    monkeypatch.setattr(moves, 'LOG', tmp_path / 'moves.log')
    monkeypatch.setattr(moves, 'SEEN', tmp_path / 'ready-seen.json')
    monkeypatch.setattr(moves, 'MERGES', tmp_path / 'merge-clock.json')
    monkeypatch.setattr(moves, 'CLOCK_LOG', tmp_path / 'merge-to-move.log')
    from tangentswarm import conflictmap
    monkeypatch.setattr(conflictmap, 'PATH', tmp_path / 'conflict-map.json')
    from tangentswarm import boardcache
    monkeypatch.setattr(boardcache, 'PATH', tmp_path / 'board-snapshot.json')
    monkeypatch.setattr(boardcache, 'DETAILS', tmp_path / 'pr-details.json')
    monkeypatch.setattr(boardcache, 'SYNC_LOG', tmp_path / 'board-sync.log')
    from tangentswarm import gqlmeter
    monkeypatch.setattr(gqlmeter, 'LOG', tmp_path / 'gql.log')
    from tangentswarm import ghpause  # tangentswarm #551: never the real pause file
    monkeypatch.setattr(ghpause, 'PATH', tmp_path / 'github-pause.json')
    from tangentswarm import advance, gatelock
    monkeypatch.setattr(advance, 'RERUN', tmp_path / 'swarm-serial.rerun')
    monkeypatch.setattr(advance, 'CASCADE_LOG', tmp_path / 'cascade.log')
    from tangentswarm import cascadegate  # tangentswarm #967
    monkeypatch.setattr(cascadegate, 'PATH', tmp_path / 'cascade-done.json')
    monkeypatch.setattr(gatelock, 'START_HOLD', tmp_path / 'platform-start.hold')
    from tangentswarm import flow
    monkeypatch.setattr(flow, 'RELAY_DIR', tmp_path)
    from tangentswarm import stagingplace  # tangentswarm #211: never the real place record
    monkeypatch.setattr(stagingplace, 'PATH', tmp_path / 'place.json')
    # tangentswarm #475: never the real tmux and /proc (tests that need it call REAL_WORKER_STATE)
    monkeypatch.setattr(stagingplace, 'worker_state', lambda repo, n, branch: 'unknown')
    monkeypatch.setattr(flow, 'HELD', tmp_path / 'held.json')
    monkeypatch.setattr(flow, 'head_branch', lambda n: '')  # never a real gh pr view in a test
    monkeypatch.setattr(flow, 'PREMERGE_STATE', tmp_path / 'premerge.json')
    from tangentswarm import movewhy  # tangentswarm #157: never the real move-reason store
    monkeypatch.setattr(movewhy, 'PATH', tmp_path / 'move-why.json')
    labels_written = []  # tangentswarm #65: never a real minbot label write in a test
    monkeypatch.setattr(flow, 'label_write', lambda n, op, names, repo=flow.REPO: labels_written.append((n, op, list(names))))
    flow.LABELS_WRITTEN = labels_written
    # tangentswarm #146: never a real workflow run, check-run read or fix state in a test; the
    # tip tests are off unless a test turns them on (with fakes in its g)
    monkeypatch.setattr(flow, 'FIX_STATE', tmp_path / 'fix-in-place.json')
    monkeypatch.setattr(flow, 'PRUNED_STATE', tmp_path / 'preview-pruned.json')
    monkeypatch.setattr(flow, 'open_pr_heads', lambda repo=flow.REPO: set())  # never a real gh api in a test
    monkeypatch.setattr(flow, 'PREMERGE_TESTS', ())

    def no_gh(*a, **k):
        raise AssertionError('a test called the real gh workflow run or check-run read')
    monkeypatch.setattr(flow, 'REAL_TIP_RUNS', flow.tip_runs, raising=False)
    monkeypatch.setattr(flow, 'dispatch_tests', no_gh)
    monkeypatch.setattr(flow, 'tip_runs', no_gh)
    from tangentswarm import stagingplace  # tangentswarm #531: never a real failing-log read (gh run view)
    monkeypatch.setattr(stagingplace, 'REAL_FAILED_LOG', stagingplace.failed_log, raising=False)
    monkeypatch.setattr(stagingplace, 'failed_log', lambda repo, run: '')
    from tangentswarm import runalerts  # tangentswarm #322: never a real run read or the real record
    monkeypatch.setattr(runalerts, 'RECORD', tmp_path / 'run-alerts.json')

    def no_runs_read(path, sh=None, paginate=False):
        if sh is not None:
            return [sh(path)]
        raise RuntimeError('a test called the real gh api run read')
    monkeypatch.setattr(runalerts, '_gh', no_runs_read)
    from tangentswarm import stall
    monkeypatch.setattr(stall, 'STALL_URL_FILE', tmp_path / 'stall-url')
    monkeypatch.setattr(stall, 'STALL_KEY_FILE', tmp_path / 'stall-key')
    from tangentswarm import stophook
    from tangentswarm import spool
    from tangentswarm import webhook as _wh
    monkeypatch.setattr(_wh, 'LOG', tmp_path / 'webhook.log')
    from tangentswarm import deploy  # tangentswarm #113: never a real deploy unit in a test
    started = []
    monkeypatch.setattr(deploy, 'start', lambda sha, pr=None, **kw: started.append((sha, pr)) or f"started {sha[:8]}")
    monkeypatch.setattr(deploy, 'STARTED', started, raising=False)
    monkeypatch.setattr(deploy, 'REAL_START', _REAL_DEPLOY_START, raising=False)
    # tangentswarm #977: the pre-merge suite gate is off in a test of another rule, and never a real
    # systemd-run or ls-remote. tests/test_mergesuite_matrix.py turns it on with fakes.
    from tangentswarm import mergesuite
    monkeypatch.setattr(mergesuite, 'REAL_APPLIES', mergesuite.applies, raising=False)
    monkeypatch.setattr(mergesuite, 'applies', lambda repo: False)
    from tangentswarm import stagingdeploy  # tangentswarm #136: never a real sudo systemctl start in a test
    staged = []
    monkeypatch.setattr(stagingdeploy, 'REAL_START', _REAL_STAGING_START, raising=False)
    monkeypatch.setattr(stagingdeploy, 'start', lambda why='', sh=None: staged.append(why) or f"started (test) ({why})")
    monkeypatch.setattr(stagingdeploy, 'STARTED', staged, raising=False)
    monkeypatch.setenv('SWARM_DEPLOY_STATE', str(tmp_path / 'deploy-state'))
    from tangentswarm import repodeploy  # tangentswarm #689: never a real systemctl or ls-remote

    def no_repo_deploy_run(argv, timeout=None):
        raise AssertionError(f'a test ran a real repo deploy command: {argv}')
    monkeypatch.setattr(repodeploy, '_run', no_repo_deploy_run)
    from tangentswarm import platformmain  # tangentswarm #830: never a real production deploy

    def no_platform_main_run(argv, **kw):
        raise AssertionError(f'a test ran a real platform main command: {argv}')
    monkeypatch.setattr(platformmain, 'REAL_RUN_CMD', platformmain.run_cmd, raising=False)
    monkeypatch.setattr(platformmain, 'run_cmd', no_platform_main_run)
    monkeypatch.setattr(platformmain, 'git_cmd', no_platform_main_run)
    monkeypatch.setenv('SWARM_FLOW_LIVE', str(tmp_path / 'no-flow-live'))
    # tangentswarm #401: never the real nginx root or a real sudo systemctl restart in a test
    monkeypatch.setenv('SWARM_WEB_ROOT', str(tmp_path / 'web-root' / 'dist-root'))
    monkeypatch.setenv('SWARM_WEB_RESTART', 'off')
    monkeypatch.setattr(_wh, 'INBOX', tmp_path / 'webhook-inbox')
    monkeypatch.setattr(_wh, 'SEEN', tmp_path / 'webhook-seen.json')
    from tangentswarm import replayq  # tangentswarm #308: never the real pending-replay queue
    monkeypatch.setattr(replayq, 'PENDING', tmp_path / 'webhook-pending')
    from tangentswarm import draftq  # tangentswarm #452: never the real pending-draft file
    monkeypatch.setattr(draftq, 'PENDING', tmp_path / 'draft-pending.json')
    from tangentswarm import limitq  # tangentswarm #520: never the real skipped-promote queue
    monkeypatch.setattr(limitq, 'PATH', tmp_path / 'limit-queue.json')
    from tangentswarm import draftclean  # tangentswarm #486: never the real ready-mark file
    monkeypatch.setattr(draftclean, 'PATH', tmp_path / 'draft-clean.json')
    monkeypatch.setattr(_wh, 'WAKE_URL_FILE', tmp_path / 'wake-url')
    monkeypatch.setattr(_wh, 'WAKE_KEY_FILE', tmp_path / 'wake-key')
    promoted_woken = []  # tangentswarm #67: never a real SIGUSR1 to the live swarm-promoted in a test
    monkeypatch.setattr(_wh, 'REAL_SIGNAL_PROMOTED', _wh.signal_promoted, raising=False)
    monkeypatch.setattr(_wh, 'signal_promoted', lambda: promoted_woken.append(1) or 'woken (test)')
    _wh.PROMOTED_WOKEN = promoted_woken
    from tangentswarm import resumedialog  # tangentswarm #476: never the real resume-dialog locks
    monkeypatch.setattr(resumedialog, 'LOCKS', tmp_path / 'resume-dialog-locks')
    from tangentswarm import eventdb
    monkeypatch.setattr(eventdb, 'PATH', str(tmp_path / 'webhook-events.sqlite'))
    monkeypatch.setattr(eventdb, '_store', None)
    monkeypatch.setattr(eventdb, 'SYNC', 'OFF')  # tangentswarm #1003: no disk sync per row of a scratch DB
    from tangentswarm import events as _events
    monkeypatch.setattr(_events, 'EVENTS', tmp_path / 'github-events.jsonl')
    monkeypatch.setattr(_events, 'OFFSET', tmp_path / 'events.offset')
    monkeypatch.setattr(_events, 'MN_PENDING', tmp_path / 'mn-pending')
    monkeypatch.setattr(_events, 'MN_CONFIG', tmp_path / 'mn-workflow-config.json')  # absent: platform only
    monkeypatch.setattr(spool, 'SPOOL', tmp_path / 'spool')
    monkeypatch.setattr(advance, 'check_runs', lambda head, repo=None: [])  # no real GitHub read in a test
    monkeypatch.setattr(advance, 'REAL_OPEN_PR_COMMITS', advance.open_pr_commits, raising=False)
    monkeypatch.setattr(advance, 'open_pr_commits', lambda repo=None, gql=None: [])  # tangentswarm #174
    from tangentswarm import ancestry  # tangentswarm #1068: no real read of the commit parents in a test
    monkeypatch.setattr(ancestry, 'REAL_READ', ancestry.read, raising=False)
    monkeypatch.setattr(ancestry, 'read', lambda gql, repo, numbers: {})
    from tangentswarm import startupfail as _sf  # tangentswarm #163: no real workflow-run read in a test
    monkeypatch.setattr(_sf, 'head_runs', lambda head, repo=None: [])
    from tangentswarm import gatechecks as _gc  # tangentswarm #154: head_check's own GraphQL read

    def _no_gql(q, **v):
        raise RuntimeError('no real GitHub read in a test')
    monkeypatch.setattr(_gc, '_gql', _no_gql)
    from tangentswarm import sanity as _sanity  # tangentswarm #590: no real read of the blocked items
    monkeypatch.setattr(_sanity, 'read_labels', lambda g: [])
    from tangentswarm import tick as _tick
    monkeypatch.setattr(_tick, 'STATE_DIR', tmp_path / 'tick-state')
    monkeypatch.setattr(stophook, 'LOG', tmp_path / 'stop-hook.log')
    monkeypatch.setattr(stophook, 'SEEN', tmp_path / 'stop-hook-seen.json')
    monkeypatch.setattr(stophook, 'LOCKS', tmp_path / 'stop-hook-locks')
    monkeypatch.setattr(stophook, 'read_registry', lambda: [])  # tangentswarm #168: never the real registry
    told, incidents = [], []  # tangentswarm #148: never a real pane tell or incident ticket from the hook
    monkeypatch.setattr(stophook, 'tell_worker', lambda n, text: told.append((n, text)) is None and False)
    monkeypatch.setattr(stophook, 'open_incident', lambda key, title, what, **kw: incidents.append(key) or 'url')
    # tangentswarm #403: never a real resume or worker start from the hook's merge-main fallbacks
    resumed, started = [], []
    monkeypatch.setattr(stophook, 'resume_worker', lambda n, text: (resumed.append(n), (False, 'no parked session'))[1])
    monkeypatch.setattr(stophook, 'start_worker',
                        lambda n, branch, head, text: (started.append(n), (False, 'no start (test)'))[1])
    monkeypatch.setattr(stophook, 'RESUMED', resumed, raising=False)
    monkeypatch.setattr(stophook, 'STARTED', started, raising=False)
    monkeypatch.setattr(stophook, 'TOLD', told, raising=False)
    monkeypatch.setattr(stophook, 'INCIDENTS', incidents, raising=False)
    monkeypatch.setattr(flow, 'STATE', tmp_path / 'pull.json')
    monkeypatch.setattr(flow, 'LOG', tmp_path / 'flow.log')
    monkeypatch.setattr(advance, 'schedule', lambda reset, **kw: 'not scheduled (test)')
    # a queued cascade would be run by a daemon test's drain as a REAL ~/bin/swarm-advance
    monkeypatch.setattr(advance, 'queue_cascade', lambda qdir=None: 'not queued (test)')
    monkeypatch.setattr(gatelock, 'QUEUE_DIR', tmp_path / 'gate-queue')
    from tangentswarm import promoted as _promoted
    monkeypatch.setattr(_promoted, 'BOARD_EVERY', float('inf'))  # no periodic board pass in a test
    from tangentswarm import readysweep as _readysweep
    monkeypatch.setattr(_readysweep, 'SWEEP_EVERY', float('inf'))  # no periodic Ready sweep in a test (#414)
    from tangentswarm import slots, launches as _launches
    monkeypatch.setattr(_launches, 'OLD_HELD', tmp_path / 'swarm-held.json')  # never the real retired list
    monkeypatch.setattr(_launches, 'pr_of_branch', lambda branch: None)  # no real gh in a test
    monkeypatch.setattr(slots, 'worker_memory', lambda: None)  # never the real systemd slice in a test
    monkeypatch.setattr(slots, 'STATE', tmp_path / 'slots.json')
    monkeypatch.setattr(slots, 'SESSIONS', tmp_path / 'claude-sessions')
    (tmp_path / 'no-proc').mkdir(exist_ok=True)  # tangentswarm #956: never count the real Claudes of the host
    monkeypatch.setattr(slots, 'PROC', tmp_path / 'no-proc')
    monkeypatch.setattr(slots, 'PROJECTS', tmp_path / 'claude-projects')
    from tangentswarm import slowtrack
    monkeypatch.setattr(slowtrack, 'STATE', tmp_path / 'slow-track.json')  # never the real override
    from tangentswarm import alerts, panewatch
    monkeypatch.setattr(alerts, 'STATE', tmp_path / 'watch.json')
    monkeypatch.setattr(alerts, 'ALERT_URL_FILE', tmp_path / 'alert-url')
    monkeypatch.setattr(alerts, 'ALERT_KEY_FILE', tmp_path / 'alert-key')
    monkeypatch.setattr(panewatch, 'REPORT', tmp_path / 'panes.json')
    # tangentswarm #285: the worker cap never reads the real tmux panes; a test sets its own count
    from tangentswarm import p6cap
    monkeypatch.setattr(p6cap, 'live_workers', lambda **kw: 0)
    # tangentswarm #585: a refused start never reads the real tmux panes for a worker on the
    # trust prompt; a test passes its own read (TSLauncher(stuck=...)) or calls REAL_TRUST_STUCK
    from tangentswarm import tslaunch as _tsl
    monkeypatch.setattr(_tsl, 'REAL_TRUST_STUCK', _tsl.trust_stuck, raising=False)
    monkeypatch.setattr(_tsl, 'trust_stuck', lambda *a, **kw: None)
    # tangentswarm #317: the gate never reads the real host memory or load; ample by default
    monkeypatch.setattr(p6cap, 'host_state', lambda: dict(current=None, high=None, max=None,
                                                          avail=64 * 1024 ** 3, load=[0.0, 0.0, 0.0], cpus=8))
    # tangentswarm #209: pre-staging is off, its state is scratch, and never a real systemd-run
    from tangentswarm import prestaging
    monkeypatch.delenv('SWARM_PRESTAGING', raising=False)
    monkeypatch.setattr(prestaging, 'STATE', tmp_path / 'prestaging.json')
    monkeypatch.setattr(prestaging, 'DATA', tmp_path / 'prestaging-data')
    monkeypatch.setattr(prestaging, 'LOCK', tmp_path / 'prestaging.lock')
    monkeypatch.setattr(prestaging, 'SMOKE_LOCK', tmp_path / 'prestaging-smoke.lock')
    monkeypatch.setattr(prestaging, 'PENDING', tmp_path / 'prestaging.pending')
    monkeypatch.setattr(prestaging, 'HOST_LOCK', str(tmp_path / 'no-host-lock'))
    kicked = []
    monkeypatch.setattr(prestaging, 'REAL_KICK', prestaging.kick, raising=False)
    monkeypatch.setattr(prestaging, 'kick', lambda why, run=None: kicked.append(why) or f"kicked (test) ({why})")
    monkeypatch.setattr(prestaging, 'KICKED', kicked, raising=False)
    monkeypatch.setattr(gatelock, 'LOCK', tmp_path / 'swarm-serial.lock')  # never the live gate lock
    from tangentswarm import oneactive  # tangentswarm #530: never the live one-active lock or record
    monkeypatch.setattr(oneactive, 'LOCK', tmp_path / 'one-active.lock')
    monkeypatch.setattr(oneactive, 'FILED', tmp_path / 'one-active-filed.json')
    yield tmp_path


# tangentswarm #365: a real-tmux test runs its own tmux server, which is not a child of pytest.
# It must never outlive the run: see tests/realtmux.py for the three guards.
import realtmux  # noqa: E402
# tangentswarm #470: no test may reach the real gh, minbot or sudo (the shims and the Popen
# check of tests/realcalls.py). no_real_calls fails the test that tried; a call that no test
# owns (a leftover child) fails the session.
import realcalls  # noqa: E402
import testwatch  # noqa: E402
import threadguard  # noqa: E402
REAL_CALLS_SEEN = [0]
LIVE_SEEN = [0]
LIVE_LATE = []  # refusals that came after their test's check (a later fixture teardown)


def pytest_configure(config):
    """Kill the private tmux servers that an earlier, killed pytest left behind. This runs
    before pytest makes its basetemp, which deletes a --basetemp dir and old pytest-N dirs."""
    realtmux.install()
    realtmux.reap_orphans()
    realcalls.install()
    testwatch.install(SCRUBBED_ENV.get(testwatch.ENV))
    liveguard.install(REAL_HOME, liveguard.default_allow(CHECKOUT), allow_files=[testwatch.PATH])


def pytest_runtest_logstart(nodeid, location):
    testwatch.started(nodeid)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item, nextitem):
    """tangentswarm #530: the live-state guard is on for the whole test: setup, call, teardown."""
    liveguard.on(item.nodeid)
    try:
        yield
    finally:
        liveguard.off()


@pytest.fixture(autouse=True)
def no_live_writes():
    """tangentswarm #530: fail the test that wrote the live swarm state (liveguard refused it)."""
    late = liveguard.new_failure(LIVE_SEEN)  # refused after an earlier test's own check
    if late:
        LIVE_LATE.append(late)
    yield
    why = liveguard.new_failure(LIVE_SEEN)
    if why:
        pytest.fail(why, pytrace=False)


@pytest.fixture(autouse=True)
def no_real_calls():
    """tangentswarm #470: fail the test that ran the real gh, minbot or sudo (or its child did)."""
    log = realcalls.SESSION_LOG  # also when the test points realcalls.LOG elsewhere
    yield
    why = realcalls.new_calls_failure(log, REAL_CALLS_SEEN)
    if why:
        pytest.fail(why, pytrace=False)


THREAD_GRACE = 3.0  # s a test's threads get to end after it, in all


@pytest.fixture(autouse=True)
def no_thread_left():
    """tangentswarm #470: fail a test that leaves a thread running. A leftover thread (a hub
    server that was never stopped) makes every later os.fork() in the suite a fork of a threaded
    process, which can deadlock the child: the Dec 9 deploy test run hung for 3 hours."""
    before = threadguard.snapshot()
    yield
    why = threadguard.left_failure(before, THREAD_GRACE)
    if why:
        pytest.fail(why, pytrace=False)


def pytest_sessionfinish(session, exitstatus):
    left = realcalls.lines(realcalls.SESSION_LOG)[REAL_CALLS_SEEN[0]:]
    if left:
        print('\ntangentswarm tests: real gh/minbot/sudo calls after their test ended:\n' + '\n'.join(left[:20]))
        session.exitstatus = 1
    late = LIVE_LATE + [w for w in [liveguard.new_failure(LIVE_SEEN)] if w]
    if late:
        print('\n' + '\n'.join(late))
        session.exitstatus = 1


def pytest_unconfigure(config):
    realtmux.kill_all()
    realcalls.uninstall()


@pytest.fixture
def tmux_server(tmp_path, monkeypatch):
    """A private tmux server for a real-tmux test (TMUX_TMPDIR=tmp_path, TMUX unset), killed at
    teardown, pass or fail. Yields its socket path. Bare 'tmux' calls in the test reach it."""
    import shutil
    if not shutil.which('tmux'):
        pytest.skip('tmux not installed')
    monkeypatch.setenv('TMUX_TMPDIR', str(tmp_path))      # own socket dir, so a private server
    monkeypatch.delenv('TMUX', raising=False)              # never the server we may run inside
    sock = realtmux.register(tmp_path)
    yield sock
    realtmux.kill(sock)


class PlaceRepo:
    def __init__(self, path):
        self.dir, self.main = str(path / '.git'), 'main'

    def ensure_main(self):
        pass

    def ensure(self, *revs):
        pass


@pytest.fixture
def place_repo(tmp_path):
    """(work tree, scratch repo, {name: sha}): a real local git repo with branches off main for the
    pre-staging tree of the Merging place (x and y conflict; tangentswarm #211, #1032)."""
    def git(cwd, *a):
        return subprocess.run(['git', *a], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()

    w = tmp_path / 'w'
    w.mkdir()
    git(w, 'init', '-q', '-b', 'main')
    git(w, 'config', 'user.email', 't@example.com')
    git(w, 'config', 'user.name', 't')
    (w / 'a.txt').write_text('1\n2\n3\n')
    git(w, 'add', '.')
    git(w, 'commit', '-qm', 'base')
    main = git(w, 'rev-parse', 'HEAD')

    def branch(name, path, text):
        git(w, 'checkout', '-q', '-b', name, main)
        (w / path).write_text(text)
        git(w, 'add', '.')
        git(w, 'commit', '-qm', name)
        return git(w, 'rev-parse', 'HEAD')
    heads = dict(main=main, hr=branch('hr', 'b.txt', 'hr\n'), bad=branch('bad', 'bad.txt', 'sent back\n'),
                 x=branch('x', 'a.txt', '1\nX\n3\n'), y=branch('y', 'a.txt', '1\nY\n3\n'),
                 z=branch('z', 'c.txt', 'z\n'))
    git(w, 'checkout', '-q', 'main')
    return w, PlaceRepo(w), heads
