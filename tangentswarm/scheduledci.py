"""swarm-scheduled-ci: the scheduled CI runs of platform main, on tcode (tangentswarm #839).

Two systemd user timers (deploy/) replace the `schedule:` runs of platform's GitHub workflows:

    nightly     swarm-nightly-main.timer      web.yml, rs.yml and mna.yml: every Merging suite on main
    dictation   swarm-weekly-dictation.timer  dictation.yml: the long dictated take drive

Rules:
  - A run tests the head of origin main with the local Merging runner (localtests.run_once): its
    worktree, packages, test-slot jobs, leftover cleanup and runner.lock. So it never runs at the
    same time as a Merging run: the later of the two waits for the lock.
  - Every suite of the repo runs, not only the affected ones, also those that a PR run leaves out
    ([staging_tests] full_only, #918), and a red suite does not stop the
    others, as with three separate workflows. A configured suite that main no longer has is an
    error, not a silent gap. What the workflows did beyond the Merging suites is here too:
    the docs build, dist/gs for the render tests, no skipped rs or ptw-ref test, the release
    build of mna, and the start of the front door from a production install.
  - The records are in STATE_ROOT/scheduled-ci/<job>, not with the records of PR heads.
  - This process waits for the runner and enforces the limits ([scheduled_ci] in config.toml).
  - Each run that is not a pass (red, a setup error, a timeout, an interrupt, a head that cannot
    be read) sends one alert on the channel of failed workflow runs (runalerts.send_notice). An
    alert that is not delivered is kept, and the next run of either job sends it.
  - One run of a job at a time (a lock); a second one exits 75 and changes nothing.

    swarm-scheduled-ci run nightly|dictation   run it now, and wait for the result
    swarm-scheduled-ci status                  the last result of each job
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import signal
import subprocess
import sys
import time
from pathlib import Path

from . import config, localcfg, localtests

REPO = localcfg.MAIN_REPO
JOBS = {'nightly': 'nightly main check', 'dictation': 'weekly dictation check'}
DEFAULT_MINUTES = {'nightly': 120, 'dictation': 75}  # [scheduled_ci] <job>_minutes
POLL_S = 10
BUSY = 75
DICTATION = Path(__file__).resolve().parent / 'dictationci.py'
PIPER_REQS = ('piper-tts',)
STT_REQS = ('--only-binary=av', '-r svc/stt/requirements.txt')

# rs.yml: a test that skips checks nothing, so a skip fails the suite.
NO_SKIP = r'''set -o pipefail
out=$(mktemp)
trap 'rm -f "$out"' EXIT
"$@" 2>&1 | tee "$out"
rc=$?
if grep -qE 'skipped=[1-9]' "$out"; then
  echo 'scheduled-ci: tests skipped, and none may skip'
  [ "$rc" -ne 0 ] || rc=1
fi
exit "$rc"
'''
# The render tests skip without dist/gs. It goes away again: a later Merging run must not test an old build.
BUILD_GS = r'''top=$(git rev-parse --show-toplevel) || exit 1
trap 'rm -rf "$top/dist/gs"' EXIT
(cd "$top" && npm run build-gs) || exit 1
bash -c "$0" no-skip "$@"
'''
# mna.yml: a production install has only `dependencies`, and the front door must still compile. nvm-node:
# the backend refuses the host's own older Node.
FRONT_DOOR = r'''set -e
d=$(mktemp -d)
trap 'rm -rf "$d"' EXIT
git archive HEAD | tar -x -C "$d"
if [ -e .venv ]; then ln -s "$(readlink -f .venv)" "$d/.venv"; fi
cd "$d"
npm ci --omit=dev --no-audit --no-fund
(cd api/ts && npm ci --omit=dev --no-audit --no-fund)
scripts/nvm-node --test api/ts/test/scene-parity.test.mjs
'''


def root() -> Path:
    return localtests.STATE_ROOT / 'scheduled-ci'  # read at call time: tests move it


def state_dir(job: str) -> Path:
    return root() / job


def limit_s(job: str) -> int:
    v = config.get('scheduled_ci', f'{job}_minutes', default=DEFAULT_MINUTES[job])
    return int(float(v) * 60)


# ---------------------------------------------------------------- what a job runs

def groups(job: str, repo: str, mod, wt: Path, log_fp) -> list:
    """The groups of one job (localtests.run_once calls it, in the prepared worktree).
    mod: the repo's scripts/affected-tests at the tested head."""
    if job == 'nightly':
        return nightly_groups(repo, mod, wt)
    if job == 'dictation':
        return dictation_groups(repo, mod, wt, log_fp)
    raise localtests.SetupError(f'no scheduled job {job!r}')


def nightly_groups(repo: str, mod, wt: Path) -> list:
    table = mod.suites(mod.python(wt))
    every = [mod.full_group(['scheduled']), *(mod.Group(n, *t[:3]) for n, t in table.items())]
    every = localtests.add_postgres_groups(repo, every)
    want = localtests.suites(repo)
    if want is not None:  # #918: also the groups that the runs of PRs leave to the full run
        want = tuple(dict.fromkeys([*want, *localtests.full_only(repo)]))
    out = [g for g in every if want is None or g.name in want]
    gone = [n for n in want or () if n not in {g.name for g in out}]
    if gone:
        raise localtests.SetupError(f"{localtests.RUNNER_SCRIPT} on main has no suite {', '.join(gone)}: "
                                    'correct [staging_tests] suites or full_only')
    for g in out:
        if g.name == 'api-docs':  # its tests are in the full vitest run; web.yml builds the docs
            g.argv = ['npm', 'run', 'api-docs']
        elif g.name == 'rs':
            g.argv = ['bash', '-c', BUILD_GS, NO_SKIP, *g.argv]
        elif g.name == 'ptw-ref':
            g.argv = ['bash', '-c', NO_SKIP, 'no-skip', *g.argv]
    if repo == REPO:
        out += [mod.Group('mna-release', ['cargo', 'build', '--release'], 'tools/mna'),
                mod.Group('front-door', ['bash', '-c', FRONT_DOOR])]
    return out


def dictation_groups(repo: str, mod, wt: Path, log_fp) -> list:
    """dictationci.py as one group: the release build of mna, an STT service of the tested head
    on a free port (never the host's minavo-stt), and the drive."""
    piper = localtests._runner_venv(repo, wt, PIPER_REQS, log_fp)
    stt = localtests._runner_venv(repo, wt, STT_REQS, log_fp)
    return [mod.Group('dictation', [
        sys.executable, '-I', str(DICTATION), '--piper', str(piper / 'bin/piper'),
        '--stt-python', str(stt / 'bin/python'), '--models', str(localtests.DEPS_DIR / 'dictation-models'),
        '--home', str(root() / 'dictation-mna')])]


# ---------------------------------------------------------------- alerts

@contextlib.contextmanager
def _alerts():
    """The kept alerts [{key, text}], under one lock across the read, the sends and the write."""
    p = root() / 'alerts.json'
    with localtests._flock(p.with_name('alerts.json.lock')):
        try:
            d = json.loads(p.read_text())
        except (OSError, ValueError):
            d = []
        d = [x for x in d if isinstance(x, dict) and x.get('key') and x.get('text')] if isinstance(d, list) else []
        yield d
        localtests._atomic_write(p, json.dumps(d, indent=1))


def alert(text: str | None = None, key: str = '', send=None, say=print) -> None:
    """Keep the alert text, then send every kept alert. One that is not delivered stays kept."""
    if send is None:
        from . import runalerts
        send = runalerts.send_notice
    if text:
        with _alerts() as d:  # on disk before the send: a crash in the send loses nothing
            if all(x['key'] != key for x in d):
                d.append({'key': key, 'text': text})
    with _alerts() as d:
        for x in list(d):
            try:
                ok, note = send(x['text'], x['key'])
            except Exception as e:
                ok, note = False, f'{type(e).__name__}: {str(e)[:160]}'
            say(f"alert {x['key']}: {note}")
            if ok:
                d.remove(x)


def failure(job: str, st: dict | None) -> str:
    """The alert text of a run record that is not a pass."""
    st = st or {}
    sha = (st.get('main') or st.get('head') or '?')[:8]
    red = [f"{g['name']} exited {g.get('exit_code')}" for g in st.get('groups') or [] if g.get('status') == 'fail']
    err = st.get('error')
    if err and not any(err == r for r in red):
        red.append(err)
    kind = 'failed' if st.get('status') == 'fail' else 'did not finish'
    return (f"The {JOBS[job]} of {REPO} on {localcfg.HOST} {kind} at {sha}: {'; '.join(red) or 'no result was recorded'}."
            + (f" Log: {st['log']}" if st.get('log') else ''))


# ---------------------------------------------------------------- the run

def _stop(signum, _frame):
    raise SystemExit(128 + signum)


class Run:
    """One run of a job. head() -> (sha, None) or (None, why); spawn, send and sleep: for tests."""

    def __init__(self, job: str, head=None, spawn=None, send=None, sleep=time.sleep, say=print):
        self.job, self.dir, self.head = job, state_dir(job), head or self._head
        self._spawn, self.send, self.sleep, self.say = spawn or subprocess.Popen, send, sleep, say
        self.proc = None

    @staticmethod
    def _head():
        from . import platformmain
        return platformmain.Runner().head()

    def spawn(self, *a, **kw):
        self.proc = self._spawn(*a, **kw)
        return self.proc

    def alert(self, text, key):
        alert(text, f'scheduled-ci:{self.job}:{key}', self.send, self.say)

    @property
    def marker(self) -> Path:
        """{head, at} of a run whose result is not settled yet. It outlives this process."""
        return self.dir / 'waiting.json'

    def settle(self, why: str):
        """Read the result of the run in the marker, report it when it is not a pass, then remove
        the marker. A runner that still runs is ended: its waiter (this process, or one that died:
        a reboot, a kill) does not wait any more. Returns (status, record), or (None, None)."""
        try:
            m = json.loads(self.marker.read_text())
            head, at = m['head'], int(m['at'])
        except (OSError, ValueError, KeyError, TypeError):
            return None, None
        if localtests.verdict(REPO, head, self.dir)[0] == 'running':
            localtests.cancel(REPO, head, why, self.dir)
        st = localtests.read_state(REPO, head, self.dir)
        if not st or (st.get('started') or 0) < at:  # no record, or the one of an older run
            st = {'head': head, 'started': at, 'status': 'error', 'error': why}
        if st.get('status') != 'pass':
            self.alert(failure(self.job, st), f"{head}:{st.get('started')}")
        self.marker.unlink(missing_ok=True)  # only after the alert is on disk
        return st.get('status'), st

    def run(self) -> int:
        """0: every suite passed. 1: not. BUSY: another run of the job holds the lock."""
        self.dir.mkdir(parents=True, exist_ok=True)
        with open(self.dir / 'job.lock', 'a') as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                self.say(f'busy: another {JOBS[self.job]} runs')
                return BUSY
            return self._locked()

    def _locked(self) -> int:
        alert(send=self.send, say=self.say)  # what an earlier run could not deliver
        self.settle('the run was cut off, and nothing waited for its result')
        try:
            sha, err = self.head()
        except Exception as e:
            sha, err = None, f'{type(e).__name__}: {e}'
        if err:
            self.alert(f'The {JOBS[self.job]} of {REPO} on {localcfg.HOST} did not start: {err}', f'head:{int(time.time())}')
            return 1
        localtests._atomic_write(self.marker, json.dumps({'head': sha, 'at': int(time.time())}))
        try:
            st = localtests.start(REPO, 0, sha, 'main', state_dir=self.dir, spawn=self.spawn, job=self.job,
                                  limit=limit_s(self.job))
            self.say(f"{JOBS[self.job]}: {sha[:8]}, log {st.get('log')}")
            while localtests.verdict(REPO, sha, self.dir)[0] == 'running':
                self.sleep(POLL_S)
                if self.proc is not None:
                    self.proc.poll()  # reap it: a zombie counts as a live runner
        except BaseException as e:  # systemctl stop, a shutdown, a bug: no runner stays behind
            self.settle(f'interrupted ({type(e).__name__}: {e})')
            raise
        status, st = self.settle('no result was recorded')
        if status != 'pass':
            return 1
        self.say(f"{JOBS[self.job]}: pass at {(st.get('main') or sha)[:8]}: {localtests.summary(st)}")
        return 0


def last(job: str) -> dict | None:
    """The newest run record of job."""
    recs = [localtests.read_state(REPO, p.stem, state_dir(job))
            for p in localtests.repo_dir(REPO, state_dir(job)).glob('*.json')]
    return max((r for r in recs if r), key=lambda r: r.get('started') or 0, default=None)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='swarm-scheduled-ci', description=__doc__.split('\n', 1)[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('run').add_argument('job', choices=list(JOBS))
    sub.add_parser('status')
    a = ap.parse_args(argv)
    if a.cmd == 'run':
        for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(s, _stop)
        return Run(a.job).run()
    for job, name in JOBS.items():
        st = last(job)
        if not st:
            print(f'{name}: no run is recorded')
            continue
        at = time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(st.get('started') or 0))
        print(f"{name}: {st.get('status')} at {(st.get('main') or st['head'])[:8]}, started {at}"
              + (f": {st['error']}" if st.get('error') else '') + f"\n  log: {st.get('log')}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
