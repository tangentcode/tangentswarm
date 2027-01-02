"""tangentswarm #1026: every test of main once an hour, and the report of the result."""
import configparser
import contextlib
import fcntl
import json
import os
import shlex
import time
import urllib.error
from pathlib import Path

import pytest

from tangentswarm import alerts, board, deploy as D, fullci, hourlyci as H, webhook
from tangentswarm.localtests import _started_at

ROOT = Path(__file__).resolve().parents[1]
A, B = 'a' * 40, 'b' * 40
RED = ['tests/test_x.py::test_1', 'tests/test_x.py::test_2', 'tests/test_y.py::test_3']


class Suite:
    """A fake deploy.Deploy. res: the answer of tests(), or an exception. moves: main after the wait."""
    sleep = staticmethod(lambda s: None)

    def __init__(self, main=A, res=(True, 'ok', None, False), failed=(), moves=None, fetch=0, ran=True):
        self.sha, self.res, self.failed, self.moves, self.fetch, self.ran = main, res, failed, moves, fetch, ran
        self.tested, self.suite, self.locked = [], None, False

    def git(self, *a, timeout=300):
        if a[0] == 'fetch':
            assert '--no-write-fetch-head' in a
            return self.fetch, 'no net' if self.fetch else ''
        return 0, {'rev-list': '3', 'log': 'Merge x'}[a[0]]

    def rev(self, ref):
        return self.sha

    @contextlib.contextmanager
    def turn(self, polite=False):
        assert polite
        self.sha, self.locked = self.moves or self.sha, True
        yield
        self.locked = False

    def tests(self, sha, full=False, timeout=None):
        assert full and self.locked and timeout == H.TIMEOUT
        self.tested.append(sha)
        if isinstance(self.res, BaseException):
            raise self.res
        if self.ran:
            self.suite = {'mode': 'full', 'seconds': 9, 'tests': 5, 'files': 2, 'failed': list(self.failed), 'slowest': []}
        return self.res


class World:
    """gh, minbot and the owner bot. broken: the parts that fail."""

    def __init__(self):
        self.calls, self.posts, self.broken, self.issue_state, self.added, self.t = [], [], set(), 'open', [], 1000.0

    def sh(self, argv):
        kind = ('status' if '/statuses/' in ' '.join(argv[:5]) else 'ticket' if argv[2:4] == ['issue', 'create'] else
                'comment' if argv[2:3] == ['comment'] else 'state')
        if kind in self.broken:
            raise RuntimeError('HTTP 502')
        self.calls.append((kind, argv))
        return {'ticket': f'created https://github.com/{H.REPO}/issues/{70 + len(self.of("ticket"))}',
                'state': self.issue_state}.get(kind, '')

    def of(self, kind):
        return [a for k, a in self.calls if k == kind]

    def post(self, payload):
        if 'bot' in self.broken:
            return False
        self.posts.append(payload)

    def add(self, url, sh, project=None):
        if 'board' in self.broken:
            raise RuntimeError('no board')
        self.added.append(url)

    def run(self, suite, force=False, report=True):
        self.t += 3600
        h = H.Hourly(suite, report=H.Report(self.sh, self.post) if report else False, now=lambda: self.t)
        return h.run(force)


@pytest.fixture
def world(monkeypatch):
    w = World()
    monkeypatch.setattr(alerts, 'project_add', w.add)
    monkeypatch.setattr(alerts, 'owner_bot', lambda repo: {'name': 'Bot'})
    monkeypatch.setattr(board, 'for_repo', lambda repo: object())
    monkeypatch.setattr(H, 'report_issue', lambda: 66)
    return w


def last():
    return json.loads((H.state_dir() / 'last-run.json').read_text())


def fail(**kw):
    return Suite(res=(False, 'FAILED', None, False), failed=RED, **kw)


def test_main_is_tested_once_and_again_only_after_a_new_merge(world):
    s = Suite()
    assert world.run(s) == 0 and s.tested == [A] and last()['status'] == 'pass'
    n = len(world.calls)
    s = Suite()
    assert world.run(s) == 0 and not s.tested and len(world.calls) == n and len(world.posts) == 1  # a skip posts nothing
    s = Suite(main=B)
    world.run(s)
    assert s.tested == [B] and last()['range'] == f'{A[:8]}..{B[:8]} (3 commits)'
    s = Suite(main=B)
    world.run(s, force=True)
    assert s.tested == [B]


def test_a_pass_posts_a_status_a_comment_and_the_webhook_and_no_ticket(world):
    world.run(Suite())
    (status,), (comment,) = world.of('status'), world.of('comment')
    assert f'repos/{H.REPO}/statuses/{A}' in status and 'state=success' in status and f'context={H.context()}' in status
    assert '66' in comment and 'PASS' in comment[-1] and comment[-1].isascii()
    assert not world.of('ticket') and world.posts[0]['status'] == 'pass' and world.posts[0]['kind'] == 'hourly-full-ci'
    assert not json.loads((H.state_dir() / 'reports.json').read_text())


def test_a_red_run_opens_one_bug_ticket_while_it_is_open(world):
    assert world.run(fail()) == 1 and last()['status'] == 'fail'
    (t,) = world.of('ticket')
    assert t[t.index('--label') + 1] == 'bug' and t[t.index('--repo') + 1] == H.REPO and RED[0] in t[t.index('--title') + 1]
    assert all(x in t[-1] for x in RED) and t[-1].isascii()
    url = f'https://github.com/{H.REPO}/issues/71'
    assert world.added == [url] and world.posts[0]['ticket'] == url and url in world.of('comment')[0][-1]
    assert 'state=failure' in world.of('status')[0]
    world.run(fail(main=B))  # main is still red: the same ticket
    assert len(world.of('ticket')) == 1 and world.posts[1]['ticket'] == url
    world.issue_state = 'closed'
    world.run(fail(main='c' * 40))
    assert len(world.of('ticket')) == 2


@pytest.mark.parametrize('suite', [
    dict(res=(False, 'timed out', 'tests/test_x.py::test_1', False)),
    dict(res=(False, D.DIED + '15', '', False)),
    dict(res=(False, 'git worktree add failed: x', None, False), ran=False),
    dict(res=D.NotStarted('the lock was not free')),
    dict(res=OSError('disk full')),
], ids=['timeout', 'signal', 'worktree', 'lock', 'error'])
def test_a_run_with_no_result_is_no_pass_and_the_next_hour_runs_again(world, suite):
    assert world.run(Suite(**suite)) == 1
    assert last()['status'] == 'error' and last()['error'] and not (H.state_dir() / 'last-sha').exists()
    assert 'state=error' in world.of('status')[0] and not world.of('ticket') and world.posts[0]['status'] == 'error'
    s = Suite()
    assert world.run(s) == 0 and s.tested == [A]


def test_a_stopped_runner_reports_no_result(world):
    with pytest.raises(SystemExit):
        world.run(Suite(res=SystemExit(143)))
    assert last()['status'] == 'error' and 'stopped' in last()['error'] and len(world.posts) == 1


def test_a_killed_runner_is_reported_by_the_next_check(world):
    h = H.Hourly(Suite(), report=False, now=lambda: 5.0)
    h.dir.mkdir(parents=True)
    h.mark(h.record(B))  # what a runner leaves when it gets SIGKILL
    s = Suite()
    world.run(s)
    assert [p['status'] for p in world.posts] == ['error', 'pass'] and world.posts[0]['sha'] == B and s.tested == [A]


def test_a_runner_that_is_killed_after_its_result_keeps_the_result(world, monkeypatch):
    real = H.Hourly.close
    monkeypatch.setattr(H.Hourly, 'close', lambda self, rec: (_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        world.run(Suite())
    monkeypatch.setattr(H.Hourly, 'close', real)
    s = Suite()
    assert world.run(s) == 0 and not s.tested and [p['status'] for p in world.posts] == ['pass']


@pytest.mark.parametrize('part', ['status', 'ticket', 'board', 'comment', 'bot'])
def test_a_part_that_fails_is_sent_by_the_next_check_and_the_others_only_once(world, part):
    world.broken = {part}
    world.run(fail())
    world.broken = set()
    world.run(fail())  # no new merge: only the report
    assert [len(world.of(k)) for k in ('status', 'ticket', 'comment')] == [1, 1, 1]
    assert len(world.posts) == 1 and len(world.added) == 1
    world.run(fail())
    assert len(world.posts) == 1 and len(world.of('status')) == 1


@pytest.mark.parametrize('code', [200, 400])
def test_the_real_post_is_logged_and_a_delivered_report_is_sent_once(world, monkeypatch, tmp_path, code):
    """The payload has 'status' and 'error', and so has the log line of the POST."""
    sent = []

    def urlopen(req, timeout=None):
        sent.append(json.loads(req.data))
        if code != 200:
            raise urllib.error.HTTPError(req.full_url, code, 'no', {}, None)
        return contextlib.nullcontext()

    url = tmp_path / 'url'
    url.write_text('http://bot.invalid/wake')
    monkeypatch.setattr(webhook, 'LOG', tmp_path / 'webhook.log')
    monkeypatch.setattr('urllib.request.urlopen', urlopen)
    monkeypatch.setattr(alerts, 'owner_bot', lambda repo: {'name': 'Bot', 'url_file': url})
    monkeypatch.setattr(world, 'post', None)  # Report then uses alerts.bot_post
    world.run(fail())
    world.run(fail())  # no new merge: only what is left of the report
    assert len(sent) == (1 if code == 200 else 2) and sent[0]['status'] == 'fail'
    assert bool(json.loads((H.state_dir() / 'reports.json').read_text())) == (code != 200)
    rows = [json.loads(x) for x in webhook.LOG.read_text().splitlines()]
    assert [(x['decision'], x['status'], x['payload_status']) for x in rows] == \
        [('wake-sent' if code == 200 else 'wake-failed', code, 'fail')] * len(sent)


def test_a_report_that_is_never_delivered_goes_after_its_time(world, monkeypatch):
    monkeypatch.setattr(H, 'REPORT_KEEP', 5000)
    world.broken = {'bot'}
    world.run(Suite())
    world.run(Suite())
    assert json.loads((H.state_dir() / 'reports.json').read_text())
    world.run(Suite())
    assert not json.loads((H.state_dir() / 'reports.json').read_text())


def test_main_is_read_again_after_the_wait_for_the_lock(world):
    s = Suite(moves=B)
    world.run(s)
    assert s.tested == [B] and last()['sha'] == B and (H.state_dir() / 'last-sha').read_text().strip() == B


def test_two_checks_at_once_run_the_tests_once(world):
    H.state_dir().mkdir(parents=True)
    s = Suite()
    with open(H.state_dir() / 'run.lock', 'a') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        assert world.run(s) == 0
    assert not s.tested and not world.calls


def test_a_failed_fetch_or_no_report_changes_nothing_on_github(world):
    s = Suite(fetch=1)
    assert world.run(s) == 1 and not s.tested and not world.calls
    assert world.run(fail(), report=False) == 1 and last()['status'] == 'fail' and not world.calls and not world.posts


def test_the_status_page_gets_the_record(world):
    assert fullci.own() is None
    world.run(fail())
    got = fullci.own()
    assert (got['repo'], got['status'], got['sha']) == (H.REPO, 'fail', A)
    assert [s['name'] for s in got['suites']] == ['test_x.py', 'test_y.py']  # the red files
    world.run(Suite(main=B))
    assert [(s['name'], s['status']) for s in fullci.own()['suites']] == [('pytest', 'pass')]


def test_the_status_page_gets_the_run_that_goes_on_now(world):
    world.t = time.time()  # the start of a run is compared with the start of the process that holds the lock
    seen = []

    class Seen(Suite):
        def tests(self, *a, **kw):
            seen.append(fullci.own())
            return super().tests(*a, **kw)
    world.run(Seen())
    first = seen[0]
    assert (first['repo'], first['status'], first['suites']) == (H.REPO, 'none', [])  # no earlier result
    assert (first['running']['sha'], first['running']['subject'], first['running']['started']) == (A, 'Merge x', world.t)
    assert fullci.own()['running'] is None and fullci.own()['status'] == 'pass'
    world.run(Seen(main=B))
    assert (seen[1]['status'], seen[1]['sha'], seen[1]['running']['sha']) == ('pass', A, B)  # with the last result
    assert fullci.own()['running'] is None


@contextlib.contextmanager
def held():
    H.state_dir().mkdir(parents=True, exist_ok=True)
    with open(H.state_dir() / 'run.lock', 'a') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def test_the_start_of_a_killed_run_is_not_a_run(world):
    def mark(**kw):
        (H.state_dir() / 'running.json').write_text(json.dumps({'sha': A, 'started': time.time(), **kw}))
    with held():
        assert fullci.own() is None  # a check that did not start a run
        mark()
        assert fullci.own()['running']['sha'] == A
        mark(finished=time.time())
        assert fullci.own() is None  # the tests are over: it sends the report
        mark(started=_started_at(os.getpid()) - 60)
        assert fullci.own() is None  # the start of a killed run, and a new process that checks
        (H.state_dir() / 'running.json').write_text('{"sha"')
        assert fullci.own() is None
    mark()
    assert fullci.own() is None  # nobody holds the lock
    (H.state_dir() / 'run.lock').unlink()
    assert fullci.own() is None


@pytest.mark.parametrize('value, want', [('7', 7), ('0', None), ('"7"', None), ('true', None), (None, None)])
def test_the_results_issue_is_a_setting(tmp_path, monkeypatch, value, want):
    p = tmp_path / 'c.toml'
    p.write_text(f'[hourly_tests]\nreport_issue = {value}\nstatus_context = "acme/hourly"\n' if value else '')
    monkeypatch.setenv('TANGENTSWARM_CONFIG', str(p))
    assert H.report_issue() == want
    assert H.context() == ('acme/hourly' if value else 'swarm/hourly-full-ci')


def test_the_units_start_the_run_each_hour():
    def read(kind):
        c = configparser.ConfigParser(strict=False, interpolation=None)
        c.optionxform = str
        c.read(ROOT / 'deploy' / f'swarm-hourly-tests.{kind}')
        return c
    svc, timer = read('service')['Service'], read('timer')
    assert shlex.split(svc['ExecStart'])[-3:] == ['-m', 'tangentswarm.hourlyci', 'run'] and svc['Type'] == 'oneshot'
    assert svc['TimeoutStartSec'] == 'infinity' and timer['Timer']['OnCalendar'] == '*-*-* *:30:00'
    assert timer['Install']['WantedBy'] == 'timers.target'
