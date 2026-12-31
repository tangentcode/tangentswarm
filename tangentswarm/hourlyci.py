"""swarm-hourly-tests: every test of tangentswarm main, once an hour, on this host (tangentswarm #1026).

The check before a merge and the deploy run a fixed unit set (suiteparts). This run has every test
file, also those of tests/full-only.txt. deploy/swarm-hourly-tests.timer starts it. It follows the
hourly full run of the platform:

  1. git fetch of main in the live checkout's object store: refs only, no file of the checkout and no
     FETCH_HEAD changes. When main is the sha of the last finished run: a line in checks.log, and
     nothing else.
  2. deploy.Deploy.tests(full=True) in a scratch worktree of its own, under the serial test lock
     (testslot.serial, #1025). A Merging run that waits for a slot goes first. main is read again
     after the wait.
  3. The result: pass or fail; or error, which is no result (a setup error, a timeout, a suite or a
     runner that was killed). Only pass and fail move last-sha, so after an error the next hour runs
     the same main again. The record is last-run.json (fullci reads it for the status page), and one
     line of history.jsonl.
  4. The report: the commit status context() on the tested sha; for a red run a `bug` ticket on the
     swarm's board, while no earlier one is open; a comment on the results issue ([hourly_tests]
     report_issue); and a POST to the board's owner bot. Each part is kept in reports.json until it
     is delivered, for REPORT_KEEP s: the next check sends what is left.

    python -m tangentswarm.hourlyci run [--force] [--no-report]
    python -m tangentswarm.hourlyci status
"""
import argparse
import fcntl
import json
import os
import signal
import sys
import time
from pathlib import Path

from . import config, deploy, fetchretry, localcfg, proc
from .localtests import _atomic_write

REPO = localcfg.SWARM_REPO
REF = 'refs/hourly-tests/main'
TIMEOUT = int(os.environ.get('SWARM_HOURLY_TESTS_TIMEOUT', '2400'))  # s for the whole run, without the wait
REPORT_KEEP = 24 * 3600  # s that a report which cannot be delivered is tried again
MAX_NAMES = 20  # failed tests in the ticket and the comment
STATES = {'pass': 'success', 'fail': 'failure', 'error': 'error'}  # of a commit status


def state_dir():
    """Next to the platform's own record: ~/.local/state/<repo name>-full-ci."""
    return Path(os.environ.get('SWARM_HOURLY_TESTS_STATE')
                or Path.home() / '.local' / 'state' / f"{REPO.split('/')[-1]}-full-ci")


def report_issue():
    """[hourly_tests] report_issue: the number of the results issue in REPO, or None."""
    v = config.get('hourly_tests', 'report_issue', default=0)
    return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else None


def context():
    """[hourly_tests] status_context: the name of the commit status."""
    v = config.get('hourly_tests', 'status_context')
    return v if isinstance(v, str) and v.strip() else 'swarm/hourly-full-ci'


def _read(path, default):
    try:
        d = json.loads(Path(path).read_text())
        return d if isinstance(d, type(default)) else default
    except (OSError, ValueError):
        return default


def _sh(argv):
    """stdout of a gh or minbot call. Raises when it fails."""
    r = proc.sh(*argv, check=False, who='swarm-hourly-tests', timeout=120)
    if r.returncode:
        raise RuntimeError(f"{argv[0]} exited {r.returncode}: {(r.stderr or r.stdout or '').strip()[-200:]}")
    return (r.stdout or '').strip()


# -- the texts ------------------------------------------------------------------------------------

def _took(s):
    s = int(s or 0)
    return f"{s // 60}m{s % 60:02d}s" if s >= 60 else f"{s}s"


def _failed(rec):
    names = rec.get('failed') or []
    more = [f"- and {len(names) - MAX_NAMES} more"] if len(names) > MAX_NAMES else []
    return [f"- `{x}`" for x in names[:MAX_NAMES]] + more


def comment_text(rec, ticket=None):
    """The report comment of one run."""
    lines = [f"## Hourly full tests: {rec['status'].upper()} at {rec['sha'][:8]}", '',
             f"- Tested: {REPO} main at {rec['sha']} ({rec['subject']})", f"- Commits: {rec['range']}",
             f"- Time: {_took(rec['total_s'] - rec['slot_wait_s'])}, after a wait of {_took(rec['slot_wait_s'])} for the test lock",
             f"- Tests: {rec.get('tests') or 0}, in {rec.get('files') or 0} files"]
    if rec.get('log'):
        lines.append(f"- Log on {localcfg.HOST}: {rec['log']}")
    if ticket:
        lines.append(f"- Ticket: {ticket}")
    if rec['status'] == 'error':
        lines += ['', f"No result: {rec['error']}", 'The next hourly run tests this commit again.']
    if rec.get('failed'):
        lines += ['', 'Failed tests:', *_failed(rec)]
    return '\n'.join(lines) + '\n'


def ticket_text(rec):
    return '\n'.join([
        '## Problem', '', f"The hourly run of every test is red on main at {rec['sha']} ({rec['subject']}).", '',
        'Failed tests:', *(_failed(rec) or [f"- not known: {rec['error'][-600:]}"]), '',
        '## Cause', '', f"Not known yet. One of the commits {rec['range']} is the first to look at. The check before "
        'a merge does not run the files of `tests/full-only.txt`.', '',
        '## Fix', '', 'Find the root cause and fix it. Do not delete or weaken a test.', '',
        f"Log on {localcfg.HOST}: {rec['log'] or 'none'}"]) + '\n'


# -- the report -----------------------------------------------------------------------------------

class Report:
    """The four parts of a report. Each returns a note, and raises when it was not delivered."""

    def __init__(self, sh=_sh, post=None):
        self.sh, self.post = sh, post
        self.ticket_file = state_dir() / 'ticket.json'

    def status(self, item):
        rec = item['rec']
        text = f"every test: {rec['status']} in {_took(rec['total_s'] - rec['slot_wait_s'])}"
        if rec['status'] != 'pass':
            text += f": {', '.join(rec.get('failed') or []) or rec['error']}"
        self.sh(['gh', 'api', '-X', 'POST', f"repos/{REPO}/statuses/{rec['sha']}", '-f', f"state={STATES[rec['status']]}",
                 '-f', f'context={context()}', '-f', f"description={' '.join(text.split())[:139]}"])
        return 'posted'

    def ticket(self, item):
        """One open ticket at a time: main stays red for hours, and each hour is the same problem."""
        from . import advance, alerts, board
        rec = item['rec']
        if rec['status'] != 'fail':
            return 'not needed'
        old = _read(self.ticket_file, {})
        if old.get('url') and old.get('on_board') and old.get('sha') != rec['sha']:
            if self.sh(['gh', 'api', f"repos/{REPO}/issues/{old['url'].rsplit('/', 1)[-1]}", '--jq', '.state']) != 'open':
                old = {}
        if not old.get('url'):
            title = f"The hourly full test run is red on main at {rec['sha'][:8]}: {(rec.get('failed') or ['see the log'])[0]}"
            out = self.sh([advance.MINBOT, '--apply', 'issue', 'create', '--repo', REPO, '--title', title[:200],
                           '--label', 'bug', '--body', ticket_text(rec)])
            url = next((w for w in reversed(out.split()) if w.startswith(f'https://github.com/{REPO}/issues/')), None)
            if not url:
                raise RuntimeError(f"no issue URL in the answer: {out[-160:]}")
            old = {'url': url, 'sha': rec['sha'], 'on_board': False}
            _atomic_write(self.ticket_file, json.dumps(old))  # it exists: a retry of the next step does not open one more
        item['ticket'] = old['url']
        if not old.get('on_board'):
            b = board.for_repo(REPO)
            if b:
                alerts.project_add(old['url'], self.sh, project=b)
            _atomic_write(self.ticket_file, json.dumps(dict(old, on_board=True)))
        return old['url']

    def comment(self, item):
        from . import advance
        n = report_issue()
        if n is None:
            return 'no results issue is set ([hourly_tests] report_issue)'
        self.sh([advance.MINBOT, '--apply', 'comment', str(n), '--repo', REPO, '--body',
                 comment_text(item['rec'], item.get('ticket'))])
        return f'posted on #{n}'

    def bot(self, item):
        from . import alerts
        bot = alerts.owner_bot(REPO)
        if bot is None:
            return 'the board has no owner bot'
        rec, n = item['rec'], report_issue()
        payload = {'source': 'swarm', 'kind': 'hourly-full-ci', 'repo': REPO, 'at': rec['finished_et'],
                   'status': rec['status'], 'sha': rec['sha'], 'range': rec['range'], 'total_s': rec['total_s'],
                   'slot_wait_s': rec['slot_wait_s'], 'failed': (rec.get('failed') or [])[:MAX_NAMES],
                   'error': rec['error'][:600], 'ticket': item.get('ticket'),
                   'issue_url': f'https://github.com/{REPO}/issues/{n}' if n else None}
        if (self.post or (lambda p: alerts.bot_post(p, bot)))(payload) is False:
            raise RuntimeError(f"the POST to {bot['name']} failed")
        return f"sent to {bot['name']}"

    PARTS = ('status', 'ticket', 'comment', 'bot')  # the ticket first: the later parts name it


def deliver(report, say, now=time.time):
    """Send what is left of each report. A part goes from reports.json only after it was delivered."""
    path = state_dir() / 'reports.json'
    items = _read(path, [])
    for item in list(items):
        for part in list(item['left']):
            try:
                note = getattr(report, part)(item)
            except Exception as e:
                say(f"report of {item['rec']['sha'][:8]}: {part} FAILED: {type(e).__name__}: {str(e)[:200]}")
                continue
            say(f"report of {item['rec']['sha'][:8]}: {part}: {note}")
            item['left'].remove(part)
            _atomic_write(path, json.dumps(items))
        if not item['left'] or now() - item['at'] > REPORT_KEEP:
            items.remove(item)
            _atomic_write(path, json.dumps(items))


# -- the run --------------------------------------------------------------------------------------

class Hourly:
    """One check. d: a deploy.Deploy, or a fake with git, rev, turn, tests and suite."""

    def __init__(self, d=None, report=None, now=time.time, say=None):
        self.dir, self.now, self.d = state_dir(), now, d
        self.report = Report() if report is None else report  # False: no report
        self.say = say or self._say

    def _say(self, text):
        line = f"{deploy.et_now(self.now())} {text}"
        print(line, flush=True)
        with open(self.dir / 'checks.log', 'a') as f:
            f.write(line + '\n')

    def last_sha(self):
        try:
            return (self.dir / 'last-sha').read_text().strip()
        except OSError:
            return ''

    def main(self):
        """The sha of main on GitHub now, fetched into REF."""
        rc, out = fetchretry.retry(
            lambda: self.d.git('fetch', '--quiet', '--no-tags', '--no-write-fetch-head', 'origin',
                               f'+refs/heads/main:{REF}', timeout=120), lambda r: r[1] if r[0] else '', self.d.sleep)
        sha = self.d.rev(REF) if rc == 0 else None
        if not sha:
            raise RuntimeError(f"git fetch failed: {out[-300:]}")
        return sha

    def range(self, last, sha):
        if not last:
            return f'first run, at {sha[:8]}'
        rc, n = self.d.git('rev-list', '--count', f'{last}..{sha}')
        return f"{last[:8]}..{sha[:8]}" + (f' ({n.strip()} commits)' if rc == 0 else '')

    def run(self, force=False):
        """0: main passed, or there is nothing to do. 1: red or no result."""
        self.dir.mkdir(parents=True, exist_ok=True)
        with open(self.dir / 'run.lock', 'a') as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                self.say('skip: an earlier run still goes on')
                return 0
            return self._run(force)

    def _run(self, force):
        self.settle()
        if self.report:
            deliver(self.report, self.say, self.now)
        if self.d is None:
            python = deploy.suite_python()
            if not python:
                self.say('no run: this host has no Python with pytest')
                return 1
            self.d = deploy.Deploy('', python=python, scratch=self.dir / 'worktree')
        try:
            sha = self.main()
        except Exception as e:
            self.say(f'no run: {type(e).__name__}: {e}')
            return 1
        if sha == self.last_sha() and not force:
            self.say(f'skip: main {sha[:8]} has no new merges since the last run')
            return 0
        rec = self.record(sha)
        self.mark(rec)
        out = ''
        try:
            self.say(f"run: main {sha[:8]} ({rec['range']})")
            with self.d.turn(polite=True):
                waited = round(self.now() - rec['started'], 1)
                new = self.main()  # again: the wait can take hours
                if new != sha:
                    rec = dict(self.record(new), started=rec['started'])
                    self.mark(rec)
                rec['slot_wait_s'] = waited
                ok, out, hung, _ = self.d.tests(rec['sha'], full=True, timeout=TIMEOUT)
            suite = self.d.suite or {}
            rec.update(failed=suite.get('failed') or [], tests=suite.get('tests'), files=suite.get('files'),
                       slowest=suite.get('slowest'))
            none = hung is not None or not suite  # a hang, a signal, or no worktree: no result
            rec.update(status='pass' if ok else 'error' if none else 'fail', error='' if ok else out[-1500:])
        except Exception as e:
            rec.update(status='error', error=f'{type(e).__name__}: {str(e)[:600]}')
        except BaseException as e:  # systemctl stop, a shutdown
            self.finish(dict(rec, status='error', error=f'the run was stopped ({type(e).__name__}: {e})'), out)
            raise
        self.finish(rec, out)
        return 0 if rec['status'] == 'pass' else 1

    def record(self, sha):
        rc, subject = self.d.git('log', '-1', '--format=%s', sha)
        return {'sha': sha, 'subject': subject.strip()[:100] if rc == 0 else '', 'range': self.range(self.last_sha(), sha),
                'started': self.now(), 'slot_wait_s': 0, 'status': 'error', 'error': 'the run ended with no result',
                'failed': [], 'log': ''}

    def mark(self, rec):
        """The run that goes on now. It stays when this process is killed: settle() ends it."""
        _atomic_write(self.dir / 'running.json', json.dumps(rec))

    def settle(self):
        """End a run whose process was killed: with its result when it had one, else with none."""
        rec = _read(self.dir / 'running.json', {})
        if rec:
            self.close(rec) if rec.get('finished') else self.finish(rec, '')

    def finish(self, rec, out):
        end = self.now()
        rec = dict(rec, finished=end, finished_et=deploy.et_now(end), total_s=round(end - rec['started'], 1))
        if out:
            log = self.dir / 'runs' / f"{int(rec['started'])}-{rec['sha'][:8]}.log"
            _atomic_write(log, out + '\n')
            rec['log'] = str(log)
        rec['suites'] = suites(rec)
        self.mark(rec)  # the result is on disk now: after a kill, settle() does the rest
        self.close(rec)
        if self.report:
            deliver(self.report, self.say, self.now)

    def close(self, rec):
        """Write the record and queue the report. last-sha moves only for a result. Safe to repeat."""
        _atomic_write(self.dir / 'last-run.json', json.dumps(rec, indent=1))
        with open(self.dir / 'history.jsonl', 'a') as f:
            f.write(json.dumps({k: v for k, v in rec.items() if k != 'slowest'}) + '\n')
        if self.report:
            path = self.dir / 'reports.json'
            items = _read(path, [])
            if all(x['rec']['started'] != rec['started'] for x in items):
                _atomic_write(path, json.dumps([*items, {'rec': dict(rec, slowest=None), 'at': rec['finished'],
                                                         'left': list(Report.PARTS)}]))
        if rec['status'] in ('pass', 'fail'):
            _atomic_write(self.dir / 'last-sha', rec['sha'] + '\n')
        (self.dir / 'running.json').unlink(missing_ok=True)
        self.say(f"done: {rec['status']} at {rec['sha'][:8]} in {_took(rec['total_s'])}"
                 + (f": {' '.join(rec['error'].split())[-200:]}" if rec['error'] else ''))


def suites(rec):
    """The rows of the status page: the red test files, else one row for all."""
    red = dict.fromkeys(x.split('::')[0].removeprefix('tests/') for x in rec.get('failed') or [])
    row = {'pass': 'pass', 'fail': 'fail'}.get(rec['status'])
    if red and row == 'fail':
        return [{'name': name, 'status': 'fail'} for name in list(red)[:MAX_NAMES]]
    return [{'name': 'pytest', 'status': row, 'seconds': rec['total_s'] - rec['slot_wait_s']}] if row else []


def _stop(signum, _frame):
    raise SystemExit(128 + signum)


def main(argv=None):
    ap = argparse.ArgumentParser(prog='python -m tangentswarm.hourlyci', description=__doc__.split('\n', 1)[0])
    ap.add_argument('cmd', choices=['run', 'status'])
    ap.add_argument('--force', action='store_true', help='run also when main has no new merges')
    ap.add_argument('--no-report', action='store_true', help='only the local record: no status, ticket, comment or POST')
    a = ap.parse_args(argv)
    if a.cmd == 'status':
        rec = _read(state_dir() / 'last-run.json', {})
        print(comment_text(rec) if rec else 'no hourly run is recorded')
        return 0
    from . import advance, alerts, board, eventdb, webhook  # noqa: F401  loaded now: a deploy can change the code on disk
    eventdb.set_source('hourly-tests')
    for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(s, _stop)
    return Hourly(report=False if a.no_report else None).run(a.force)


if __name__ == '__main__':
    sys.exit(main())
