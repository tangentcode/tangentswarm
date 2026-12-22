"""tangentswarm #799: the state matrix of what the Merge Queue page shows of the tests of the PR in
Staging (mergequeue.tests_view, used by derive for the header indicator and by
web/server/merge_queue.py read_place for the modal's bars).

Each row: the place's current record, the local run record of its head (or None), and what the
page must show: nothing (the place is empty), the GitHub path with no bars, or the local run with
its bars. The rows cover a local run that is planned, partly done, done, failed, canceled and
legacy (no suites), ended by a runner that died (its suites left running), and a pass of an
earlier entry that the place reuses; no known local run (no record, a record of another head, a
failed run of an earlier entry); a local run that timed out (local, #837); the GitHub path (workflows
dispatched, with or without a local record) (Codex P2 x2 on PR #801)."""
import pytest

from tangentswarm import localtests as L
from tangentswarm import mergequeue as MQ
from tangentswarm import suiteprogress as P

H, H2 = 'a' * 40, 'b' * 40
CUR = {'pr': 4, 'head': H, 'step': 'tests', 'started': 1000, 'changed': 1100}


def suites(*states):
    out = []
    for i, st in enumerate(states):
        e = P.entry(f's{i}', st)
        out.append(e)
    return out


def run(status='running', head=H, finished=None, **kw):
    r = {'repo': 'tangentcode/platform', 'head': head, 'status': status, 'started': 1001}
    if finished is not None:
        r['finished'] = finished
    return dict(r, **kw)


# (name, current, run, want_on, want_bar_states, want_summary)
STATE_MATRIX = [
    ('empty place', None, None, None, None, None),
    ('local, planned', CUR, run(suites=suites('queued', 'queued', 'skipped')), 'local',
     ['queued', 'queued', 'skipped'], {'done': 0, 'total': 2, 'failed': 0, 'running': []}),
    ('local, partly done', CUR, run(suites=suites('passed', 'running', 'queued', 'skipped')), 'local',
     ['passed', 'running', 'queued', 'skipped'], {'done': 1, 'total': 3, 'failed': 0, 'running': ['s1']}),
    ('local, all passed', CUR, run('pass', finished=1500, suites=suites('passed', 'passed', 'skipped')), 'local',
     ['passed', 'passed', 'skipped'], {'done': 2, 'total': 2, 'failed': 0, 'running': []}),
    ('local, failed', CUR, run('fail', finished=1500, suites=suites('failed', 'canceled')), 'local',
     ['failed', 'canceled'], {'done': 2, 'total': 2, 'failed': 1, 'running': []}),
    ('local, runner error', CUR, run('error', finished=1500, suites=suites('error', 'canceled')), 'local',
     ['error', 'canceled'], {'done': 2, 'total': 2, 'failed': 1, 'running': []}),
    ('local, legacy record with no suites', CUR, run(), 'local', [], None),
    ('local, the runner died: no suite shows running or queued', CUR,
     run('error', finished=1500, suites=suites('passed', 'running', 'queued', 'skipped')), 'local',
     ['passed', 'error', 'canceled', 'skipped'], {'done': 3, 'total': 3, 'failed': 1, 'running': []}),
    ('local, a pass of an earlier entry that the place reuses', CUR,
     run('pass', finished=900, suites=suites('passed', 'skipped')), 'local',
     ['passed', 'skipped'], {'done': 1, 'total': 1, 'failed': 0, 'running': []}),
    ('none: no local record', CUR, None, 'none', None, None),
    ('none: a record of another head', CUR, run(head=H2, suites=suites('passed')), 'none', None, None),
    ('none: a failed run of an earlier entry', CUR, run('fail', finished=900, suites=suites('failed')), 'none', None, None),
    ('none: an errored run of an earlier entry', CUR, run('error', finished=900, suites=suites('error')), 'none', None, None),
    ('local, timed out (#837)', CUR,
     run('fail', finished=1500, error=L.TIMEOUT_ERROR, suites=suites('error')), 'local',
     ['error'], {'done': 1, 'total': 1, 'failed': 1, 'running': []}),
    ('none: a timeout of an earlier entry', CUR,
     run('fail', finished=900, error=L.TIMEOUT_ERROR, suites=suites('error')), 'none', None, None),
    ('github: workflows dispatched', dict(CUR, dispatched=True), run(suites=suites('running')), 'github', None, None),
    ('github: workflows dispatched, no local record', dict(CUR, dispatched=True), None, 'github', None, None),
]


@pytest.mark.parametrize('name,cur,rec,on,bars,summary', STATE_MATRIX, ids=[r[0] for r in STATE_MATRIX])
def test_each_cell_of_the_state_matrix(name, cur, rec, on, bars, summary):
    tv = MQ.tests_view(cur, rec)
    if on is None:
        assert tv is None
        return
    assert tv['on'] == on
    if on != 'local':
        assert tv == {'on': on}
        return
    assert [s['status'] for s in tv['suites']] == bars
    assert tv['summary'] == summary
    assert tv['reused'] == ('reuses' in name)
    # the header indicator agrees, and keeps the time of entry whatever the step
    st = MQ.derive({'current': cur}, rec, 1200)
    assert st['entered'] == cur['started']
    assert st['suites'] == summary
    assert st['text'] == (f"#4 tests {summary['done']}/{summary['total']} suites" if summary else '#4 tests')
