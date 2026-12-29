"""tangentswarm #799: the per-suite progress of a local Merging test run.

The local runner (localtests.run_once) keeps one entry per suite in its run record, under
'suites'. The Merge Queue modal draws one bar per entry (web/server/merge_queue.py read_place,
web/src/merge-queue-modal.ts), and the header indicator counts them (mergequeue.derive).

An entry:
  name      the scripts/affected-tests group
  status    skipped | queued | running | passed | failed | error | canceled
  why       for skipped: 'not affected', 'not in [staging_tests] suites' or
            'only in the full CI of main'
  started, finished   unix seconds (None until known)
  elapsed_s seconds the suite ran (set when it ends; the page counts a running one itself)
  completed tests that ended so far (passed, failed or skipped)
  total     the test count when the output gave it (cargo 'running N tests', the vitest and
            unittest summaries), else None
  failed    failed tests so far
  phase     'compiling' while the output shows a build, 'running' once tests run, else None

Each suite keeps its own status, counts and clock, so the same format holds when several suites
run at once. The counts come from the suite's own output (Counter.feed), read while it runs.
"""
from __future__ import annotations

import re

SKIPPED, QUEUED, RUNNING, PASSED, FAILED, ERROR, CANCELED = (
    'skipped', 'queued', 'running', 'passed', 'failed', 'error', 'canceled')
ENDED = (PASSED, FAILED, ERROR, CANCELED)
NOT_AFFECTED = 'not affected'
NOT_CONFIGURED = 'not in [staging_tests] suites'
FULL_ONLY = 'only in the full CI of main'  # tangentswarm #918

ANSI = re.compile(r'\x1b\[[0-9;?]*[A-Za-z]')
# vitest: one line per test file: "✓ web/x.test.ts (12 tests) 30ms", "× f (3 tests | 1 failed)",
# "❯ f (3 tests | 1 failed)" (vitest marks a failed file with ❯ or ×).
VITEST_FILE = re.compile(r'^\s*([\u2713\u00d7\u2714\u2716\u276f])\s+\S+.*?\((\d+) tests?((?:\s*\|\s*\d+ \w+)*)\)')
VITEST_TESTS = re.compile(r'^\s*Tests\s+(.*?)\((\d+)\)\s*$')
# cargo test and unittest -v: one line per test that ends with its result
RESULT = re.compile(r'\.\.\. (ok|FAILED|FAIL|ERROR|ignored|skipped\b.*|expected failure|unexpected success)\s*$')
BAD = ('FAILED', 'FAIL', 'ERROR', 'unexpected success')
CARGO_RUNNING = re.compile(r'^\s*running (\d+) tests?\s*$')
COMPILING = re.compile(r'^\s*(Compiling|Building|Downloaded|Downloading)\s')
UNITTEST_RAN = re.compile(r'^Ran (\d+) tests? in ')
# the runner's own lines in the shared log: the counts of a retry are not counted again
RUNNER_LINE = re.compile(r'^--- \[')


def entry(name: str, status: str = QUEUED, why: str | None = None) -> dict:
    e = {'name': name, 'status': status, 'started': None, 'finished': None, 'elapsed_s': None,
         'completed': 0, 'total': None, 'failed': 0, 'phase': None}
    if why:
        e['why'] = why
    return e


def plan(order: list, selected: list, configured: tuple | None, dropped: dict | None = None) -> list:
    """The suite entries of a new run, in order: the selected suites 'queued', every other suite
    'skipped' with the reason. order: every suite the repo defines (configured suites, or every
    group scripts/affected-tests knows, or only the selected ones); selected: the names to run;
    configured: the [staging_tests] suites of the repo, or None; dropped: {name: why} of the suites
    that the change affects and this run leaves out (#918)."""
    sel = list(dict.fromkeys(selected))
    dropped = dropped or {}
    names = list(dict.fromkeys([*order, *sel, *dropped]))
    out = []
    for n in names:
        if n in sel:
            out.append(entry(n))
        elif n in dropped:
            out.append(entry(n, SKIPPED, dropped[n]))
        elif configured is not None and n not in configured:
            out.append(entry(n, SKIPPED, NOT_CONFIGURED))
        else:
            out.append(entry(n, SKIPPED, NOT_AFFECTED))
    return out


def find(suites: list, name: str) -> dict | None:
    return next((s for s in suites if isinstance(s, dict) and s.get('name') == name), None)


def start(e: dict, now: float) -> None:
    e.update(status=RUNNING, started=int(now), finished=None, elapsed_s=None)


def end(e: dict, status: str, now: float) -> None:
    e['status'] = status
    e['finished'] = int(now)
    if e.get('started'):
        e['elapsed_s'] = round(max(0.0, now - e['started']), 1)
    if status == PASSED and e.get('total') is not None:
        e['completed'] = max(e.get('completed') or 0, e['total'])
    if status in ENDED:
        e['phase'] = None


def close(suites: list, status: str, now: float) -> None:
    """The run ended (status error or canceled, or a failed group stopped it): a suite that still
    runs gets status, a queued one that never ran gets 'canceled'."""
    for e in suites or []:
        if not isinstance(e, dict):
            continue
        if e.get('status') == RUNNING:
            end(e, status, now)
        elif e.get('status') == QUEUED:
            e['status'] = CANCELED


class Counter:
    """The live counts of one suite from its output. feed() takes text in any pieces; a line is
    counted once it ends. apply() writes the counts to the suite's entry and says if they changed."""

    def __init__(self):
        self.buf = ''
        self.completed = self.failed = 0
        self.total = None
        self.cargo_total = 0
        self.phase = None
        self.done = False   # a runner line was seen: what follows is a retry, not counted

    def feed(self, text: str) -> None:
        if self.done:
            return
        self.buf += text
        *lines, self.buf = self.buf.split('\n')
        for line in lines:
            self.line(ANSI.sub('', line).rstrip('\r'))
            if self.done:
                self.buf = ''
                return

    def line(self, s: str) -> None:
        if RUNNER_LINE.match(s):
            self.done = True
            return
        m = VITEST_FILE.match(s)
        if m:
            self.completed += int(m.group(2))
            f = re.search(r'(\d+) failed', m.group(3) or '')
            self.failed += int(f.group(1)) if f else 0
            self.phase = 'running'
            return
        m = VITEST_TESTS.match(s)
        if m:
            self.total = self.completed = int(m.group(2))
            f = re.search(r'(\d+) failed', m.group(1))
            self.failed = int(f.group(1)) if f else 0
            return
        m = RESULT.search(s)
        if m:
            self.completed += 1
            self.failed += m.group(1) in BAD
            self.phase = 'running'
            return
        m = CARGO_RUNNING.match(s)
        if m:
            self.cargo_total += int(m.group(1))
            self.total = self.cargo_total
            self.phase = 'running'
            return
        m = UNITTEST_RAN.match(s)
        if m:
            self.total = int(m.group(1))
            self.completed = max(self.completed, self.total)
            return
        if COMPILING.match(s) and self.phase != 'running':
            self.phase = 'compiling'

    def apply(self, e: dict) -> bool:
        new = {'completed': self.completed, 'failed': self.failed, 'phase': self.phase,
               'total': self.total if self.total is None or self.total >= self.completed else None}
        changed = any(e.get(k) != v for k, v in new.items())
        e.update(new)
        return changed


def settle(suites: list, run_status: str) -> list:
    """The suites as the page shows them: a copy, in which the suites of a run that ended
    (run_status not 'running') do not show 'running' or 'queued'. A runner that died or was
    killed without its own end (#752) wrote no end of its suites; one that ends now is closed
    there too (close). Pure."""
    if run_status == 'running':
        return list(suites)
    out = []
    for e in suites:
        st = e.get('status')
        if st == RUNNING:
            e = dict(e, status=ERROR, phase=None)
        elif st == QUEUED:
            e = dict(e, status=CANCELED)
        out.append(e)
    return out


def summary(suites) -> dict | None:
    """{done, total, failed, running}: the suites that ended / the suites that run in this run
    (not skipped). None when the record has no suites (an older runner, or the GitHub path)."""
    rows = [s for s in suites or [] if isinstance(s, dict)]
    if not rows:
        return None
    run = [s for s in rows if s.get('status') != SKIPPED]
    return {'done': sum(1 for s in run if s.get('status') in ENDED),
            'total': len(run),
            'failed': sum(1 for s in run if s.get('status') in (FAILED, ERROR)),
            'running': [s.get('name') for s in run if s.get('status') == RUNNING]}
