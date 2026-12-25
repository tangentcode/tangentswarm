"""tangentswarm #830: platform main deploys on tcode after a merge, with no GitHub Actions."""
import fcntl
import re
import shlex
import sys
from pathlib import Path

import pytest

from tangentswarm import config
from tangentswarm import platformmain as M
from tangentswarm import repodeploy as R

ROOT = Path(__file__).resolve().parent.parent
UNIT = ROOT / 'deploy' / 'swarm-platform-main.service'
SHA_A, SHA_B = 'a' * 40, 'b' * 40
ORDER = ['main', 'auth-minneron', 'ceo-main', 'auth-ceomatic', 'avo-main']
NODE_FAULT = ('config check fail: cannot run api/ts/public-url-check.mts with the node of '
              'web-avo-api.service (#1228)')


class Host:
    """A fake tcode: git in the platform clone, the sudo entry and the check scripts.
    fail: target -> output of its failed deploy. bad: (script, first argument) that fails."""
    def __init__(self, head=SHA_A):
        self.head, self.fail, self.bad = head, {}, set()
        self.fetch_errors, self.missing = [], set()
        self.deploys, self.checks, self.reports, self.on_deploy = [], [], [], None

    def git(self, argv, timeout=None):
        assert argv[:3] == ['git', '-C', '/clone']
        cmd, *args = argv[3:]
        if cmd == 'fetch':
            return (1, self.fetch_errors.pop(0)) if self.fetch_errors else (0, '')
        if cmd == 'rev-parse':
            return 0, self.head + '\n'
        assert cmd == 'show'
        return (128, 'fatal: path does not exist') if args[0] in self.missing else (0, f'# {args[0]}\n')

    def run(self, argv, cwd=None, timeout=None):
        assert timeout  # every step has a limit
        if argv[0] == 'sudo':
            assert argv[:5] == ['sudo', '-n', '-u', M.DEPLOY_USER, M.ENTRY]
            self.deploys.append(tuple(argv[5:]))
            if self.on_deploy:
                self.on_deploy(argv[5])
            return (1, self.fail[argv[5]]) if argv[5] in self.fail else (0, 'redeploy ok')
        assert argv[0] == 'bash' and cwd == '/clone'
        name, text = Path(argv[1]).name, Path(argv[1]).read_text()
        self.checks.append((text.strip('# \n'), *argv[2:]))
        return (1, f'error: {argv[2]} is wrong') if (name, argv[2]) in self.bad else (0, 'ok')

    def report(self, why, key):
        self.reports.append((why, key))
        return 'woke swarmbot'

    def go(self, **kw):
        self.deploys, self.checks = [], []
        return M.Runner(run=self.run, git=self.git, report=self.report, repo_dir='/clone', now=lambda: 7200.0,
                        sleep=lambda s: None, say=lambda *a: None).run(**kw)

    def deployed(self):
        return [t for t, _ in self.deploys]


def results():
    return {k: v['result'] for k, v in M.read_state()['targets'].items()}


def test_a_run_deploys_every_target_in_order_and_checks_the_live_sha():
    h = Host()
    assert h.go() == 0
    assert h.deploys == [(t, SHA_A) for t in ORDER]
    live = f'{SHA_A}:check-live-sha.sh'  # the scripts of the deployed commit
    assert h.checks == [(live, 'https://make.example.test/build-sha.txt', SHA_A),
                        (live, 'https://ceo.example.test/build-sha.txt', SHA_A),
                        (live, 'https://avo.example.test/build-sha.txt', SHA_A),
                        (f'{SHA_A}:check-site-auth.sh', 'https://avo.example.test', 'https://auth.example.test')]
    assert results() == dict.fromkeys(ORDER, 'ok') and not h.reports


def test_a_repeated_start_at_the_same_head_deploys_nothing_and_a_new_head_deploys_all():
    h = Host()
    h.go()
    assert h.go() == 0 and not h.deploys
    h.head = SHA_B
    assert h.go() == 0 and h.deploys == [(t, SHA_B) for t in ORDER]


def test_a_failed_target_does_not_stop_the_rest_and_only_it_is_tried_again():
    h = Host()
    h.fail['main'] = 'building\nerror: timed out waiting for the lock\ncleanup'
    assert h.go() == 1
    assert h.deployed() == ORDER
    assert results() == dict(dict.fromkeys(ORDER, 'ok'), main='failed')
    (why, _), = h.reports
    assert 'main: error: timed out waiting for the lock' in why and SHA_A[:8] in why
    h.fail.clear()
    assert h.go() == 0 and h.deployed() == ['main']


@pytest.mark.parametrize('bad', [('check-live-sha.sh', 'https://avo.example.test/build-sha.txt'),
                                 ('check-site-auth.sh', 'https://avo.example.test')])
def test_a_failed_check_is_a_failed_target(bad):
    """Class 3: the redeploy ended well, but the live site is wrong: no success is recorded."""
    h = Host()
    h.bad.add(bad)
    assert h.go() == 1
    assert results()['avo-main'] == 'failed' and bad[0] in h.reports[0][0]


def test_a_check_script_that_cannot_be_read_fails_the_target():
    h = Host()
    h.missing.add(f'{SHA_A}:check-live-sha.sh')
    assert h.go() == 1
    assert results()['main'] == 'failed' and results()['auth-minneron'] == 'ok'


def test_the_node_mismatch_is_named_and_not_built_again_until_forced_or_a_new_head():
    h = Host()
    h.fail['avo-main'] = f'vite build\nsmoke ok\n{NODE_FAULT}\n'
    assert h.go() == 1
    assert results()['avo-main'] == 'config'
    assert 'HOST SETUP FAULT' in h.reports[0][0] and NODE_FAULT in h.reports[0][0]
    assert h.go() == 1 and not h.deploys  # still a failure, but no build
    assert h.reports[0][1] == h.reports[1][1]  # the same key: wake_exception drops the second one
    h.fail.clear()
    assert h.go(force=True) == 0 and h.deployed() == ORDER
    h.fail['avo-main'] = NODE_FAULT
    h.head = SHA_B
    assert h.go() == 1 and h.deployed() == ORDER


def test_a_second_run_at_the_same_time_changes_nothing():
    """Class 2: the unit and a run by hand."""
    h = Host()
    M.state_path().parent.mkdir(parents=True, exist_ok=True)
    with open(M.state_path().with_suffix('.lock'), 'a') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        assert h.go() == M.BUSY and not h.deploys and not M.read_state()
    assert h.go() == 0  # the lock is free again


def test_a_run_that_dies_keeps_the_done_targets_and_frees_the_lock():
    """Class 6, and a restart in the middle: the target that ran has no record."""
    h = Host()

    def die(target):
        if target == 'ceo-main':
            raise KeyboardInterrupt
    h.on_deploy = die
    with pytest.raises(KeyboardInterrupt):
        h.go()
    assert results() == {'main': 'ok', 'auth-minneron': 'ok'}
    h.on_deploy = None
    assert h.go() == 0 and h.deployed() == ORDER[2:]


def test_one_failed_fetch_is_tried_again_and_two_deploy_nothing():
    h = Host()
    h.fetch_errors = ['error: cannot lock ref']
    assert h.go() == 0
    h.head, h.fetch_errors = SHA_B, ['x', 'fatal: no route to host']
    assert h.go() == 1 and not h.deploys
    assert 'no route to host' in h.reports[0][0] and M.read_state()['sha'] == SHA_A


def test_a_lost_report_does_not_change_the_outcome():
    h = Host()
    h.fail['main'] = 'error: x'

    def broken(why, key):
        raise OSError('no network')
    h.report = broken
    assert h.go() == 1 and results()['main'] == 'failed'


@pytest.mark.parametrize('text', ['', 'not json', '[]', '{"tangentcode/platform": {"sha": "x"}}'])
def test_a_bad_state_file_counts_as_no_state(text):
    M.state_path().parent.mkdir(parents=True, exist_ok=True)
    M.state_path().write_text(text)
    h = Host()
    assert h.go() == 0 and h.deployed() == ORDER


def test_run_cmd_returns_the_whole_output_and_stops_a_late_step():
    rc, out = M.REAL_RUN_CMD([sys.executable, '-c', "print('x' * 9000)"], timeout=60)
    assert rc == 0 and len(out.strip()) == 9000
    rc, out = M.REAL_RUN_CMD(['sleep', '60'], timeout=0.2)
    assert rc == 124 and 'timed out' in out
    assert M.REAL_RUN_CMD(['/no/such/program'])[0] == 127


# -- the wiring -------------------------------------------------------------------------

def test_the_example_entry_starts_the_unit_on_a_merge_into_main(tmp_path, monkeypatch):
    line = next(x for x in config.EXAMPLE.read_text().splitlines() if UNIT.name in x).lstrip('# ')
    cfg = tmp_path / 'config.toml'
    cfg.write_text(f'[deploy_on_merge]\n{line}\n')
    monkeypatch.setenv('TANGENTSWARM_CONFIG', str(cfg))
    pr = {'number': 7, 'merged': True, 'merge_commit_sha': SHA_A, 'base': {'ref': 'main'}}
    assert [a.kind for a in R.action(M.REPO, pr)] == ['repo_deploy']
    assert R.action(M.REPO, dict(pr, base={'ref': 'work'})) == []
    assert R.argv(R.entry(M.REPO)) == ['systemctl', '--user', 'start', '--no-block', UNIT.name]


def test_the_unit_runs_this_module_and_can_use_sudo():
    lines = [x for x in UNIT.read_text().splitlines() if x and not x.startswith('#')]
    start = next(x for x in lines if x.startswith('ExecStart='))
    assert shlex.split(start)[-3:] == ['-m', 'tangentswarm.platformmain', 'run']
    assert 'Type=oneshot' in lines and not any(x.startswith('NoNewPrivileges') for x in lines)


def test_the_documented_sudoers_line_allows_exactly_the_commands_of_a_run():
    line = next(x for x in (ROOT / 'README.md').read_text().splitlines() if 'NOPASSWD: ' + M.ENTRY in x)
    args = re.compile(line.split(M.ENTRY, 1)[1].strip())
    h = Host()
    h.go()
    assert all(args.search(' '.join(d)) for d in h.deploys)
    assert not args.search(f'work {SHA_A}') and not args.search(f'main {SHA_A} x')
