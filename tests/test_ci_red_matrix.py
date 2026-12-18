"""tangentswarm #531: CI runs once, when a PR takes the Staging place, and red CI is rework.

The rules under test:
  - a test run that failed on the reviewed head sends the PR back to In Progress, from the
    Staging place and from the plain Ready merge, with the end of the failing log. It is never
    a question for the board owner bot or for Michal. A cancelled or skipped run is no pass,
    and it is no test failure: it stays in Ready as before.
  - a workflow with no pull_request trigger is judged by its push path filters, so the place
    starts only the workflows that a PR's files need.

State matrix (AGENTS.md, #243): Project 4 (staging: Linux workflow runs) and Project 6 (no
staging: required checks); the PR in Staging and at the head of Ready; Ready with one PR and
with two; an unlabeled PR and a human-review PR that Michal approved; each run state (failure,
timed_out, cancelled, skipped, running, none). No feature flag: this is the only behavior.
"""
import pytest

from tangentswarm import advance, board, flow, p6merge, readymerge as R, readysweep, stagingplace as P, webhook
from test_readysweep_matrix import GREEN, METH, NEW, PTW, S, TS, World, merge_argv, pr, required, sweep
from test_stagingplace import F, G, H, H2, card, ok, place

LOG = 'FAILED tests/test_x.py::test_y - assert 1 == 2'
URL = 'https://github.com/tangentcode/platform/actions/runs/77'


def run(wf, conclusion='success', status='completed', rid=77):
    return {'name': wf, 'status': status, 'conclusion': conclusion, 'id': rid, 'html_url': URL}


def runs(**bad):
    """One run of each test workflow: success, or the conclusion named for its place in TESTS
    (first=..., last=...)."""
    out = [run(w) for w in P.TESTS]
    for where, c in bad.items():
        k = 0 if where == 'first' else -1
        out[k] = run(out[k]['name'], c)
    return out


SAY = [advance.MINBOT, '--apply', 'comment']  # the send-back comment goes out as minbot


def comments(w, n=7):
    assert not [c for c in w.calls if c[:3] == ['gh', 'pr', 'comment']]  # never as tangentstorm
    return [c[-1] for c in w.calls if c[:4] == SAY + [str(n)] and c[4:6] == ['--repo', w.repo]]


def logs(seen=None, text=LOG):
    return lambda repo, r: (seen.append((repo, r.get('id'))) if seen is not None else None) or text


# -- the plain Ready merge: a failed run is rework ------------------------------------------------

@pytest.mark.parametrize('conclusion', R.LINUX_RED)
def test_project_4_a_failed_run_at_ready_goes_back_to_in_progress_with_the_failing_log(conclusion):
    R.note_staged(PTW, 7, S, board.READY)
    seen = []
    w = World([pr()], runs=runs(last=conclusion))
    m = w.m(7, log=logs(seen))
    res = m.run()
    wf = P.TESTS[-1]
    assert res['state'] == 'sent-back' and w.merges() == [] and w.ex.moves == [(7, 'I7', board.IN_PROGRESS)]
    assert f"{wf}={conclusion}" in res['why'] and S[:8] in res['why'] and URL in res['why']
    body, = comments(w)
    assert body.startswith('Sent back from Ready: ') and f"{wf}={conclusion}" in body
    assert LOG in body and body.index(LOG) > body.index(URL)  # the one-line reason first, then the log
    assert seen == [(PTW, 77)]  # the log of the failed run, in this repo
    assert not m.wait and not m.unfinished


@pytest.mark.parametrize('conclusion', ['cancelled', 'skipped', 'action_required'])
def test_project_4_a_run_that_did_not_fail_a_test_stays_in_ready(conclusion):
    """A cancelled or skipped run is no pass, and no test failed: nothing for the worker to fix."""
    R.note_staged(PTW, 7, S, board.READY)
    w = World([pr()], runs=runs(last=conclusion))
    m = w.m(7, log=logs())
    res = m.run()
    assert res['state'] == 'refused' and 'stays in Ready' in res['why'] and m.red == []
    assert w.ex.moves == [] and comments(w) == [] and w.merges() == []


def test_project_4_a_failed_run_next_to_a_cancelled_one_goes_back():
    R.note_staged(PTW, 7, S, board.READY)
    w = World([pr()], runs=runs(first='cancelled', last='failure'))
    res = w.m(7, log=logs()).run()
    assert res['state'] == 'sent-back' and w.ex.moves == [(7, 'I7', board.IN_PROGRESS)]


@pytest.mark.parametrize('status, conclusion, why', [
    ('in_progress', None, 'still runs'),
    ('queued', None, 'still runs'),
])
def test_project_4_a_run_that_still_runs_is_a_wait_and_no_send_back(status, conclusion, why):
    R.note_staged(PTW, 7, S, board.READY)
    rs = runs()
    rs[-1] = run(rs[-1]['name'], conclusion, status)
    w = World([pr()], runs=rs)
    m = w.m(7, log=logs())
    res = m.run()
    assert res['state'] == 'refused' and why in res['why'] and m.wait and w.ex.moves == [] and comments(w) == []


def test_a_human_review_pr_that_michal_approved_goes_back_on_a_failed_run_too():
    R.note_staged(PTW, 7, S, board.HUMAN_REVIEW)
    R.note_approved(PTW, 7, S)
    w = World([pr()], runs=runs(first='failure'))
    assert w.m(7, log=logs()).run()['state'] == 'sent-back' and w.ex.moves == [(7, 'I7', board.IN_PROGRESS)]


def checks(*nodes, head=S):
    return {'nodes': [{'commit': {'oid': head, 'statusCheckRollup': {'contexts': {'pageInfo': {}, 'nodes': list(nodes)}}}}]}


def check(name='pytest', conclusion='FAILURE', status='COMPLETED', required_=True, url=URL + '/job/5'):
    return {'__typename': 'CheckRun', 'name': name, 'status': status, 'conclusion': conclusion,
            'isRequired': required_, 'detailsUrl': url}


def status(name='lint', state='FAILURE', required_=True, url='https://ci.example.test/1'):
    return {'__typename': 'StatusContext', 'context': name, 'state': state, 'isRequired': required_, 'targetUrl': url}


@pytest.mark.parametrize('repo', [TS, METH])
@pytest.mark.parametrize('nodes, log_of, text', [
    ([check()], 77, 'required CI is not green: "pytest" failure'),
    ([check(conclusion='TIMED_OUT')], 77, '"pytest" timed_out'),
    ([status()], None, '"lint" failure'),
    ([status(state='ERROR')], None, '"lint" error'),
])
def test_project_6_a_required_check_that_failed_goes_back_to_in_progress(repo, nodes, log_of, text):
    R.note_staged(repo, 7, S, board.READY)
    seen = []
    w = World([pr(repo=repo, checks=checks(*nodes))], repo=repo)
    res = w.m(7, log=lambda rp, r: seen.append((rp, r.get('id'))) or (LOG if r.get('id') else '')).run()
    assert res['state'] == 'sent-back' and text in res['why'] and w.merges() == []
    assert w.ex.moves == [(7, 'I7', board.IN_PROGRESS)] and seen == [(repo, log_of)]
    body, = comments(w)
    assert (LOG in body) is bool(log_of) and text in body


@pytest.mark.parametrize('nodes', [
    [check(conclusion='CANCELLED')],
    [check(conclusion='FAILURE', required_=False), check('docs', 'CANCELLED')],
    [status(state='FAILURE', required_=False), check('docs', 'ACTION_REQUIRED')],
])
def test_project_6_a_required_check_that_did_not_fail_a_test_stays_in_ready(nodes):
    R.note_staged(TS, 7, S, board.READY)
    w = World([pr(repo=TS, checks=checks(*nodes))], repo=TS)
    m = w.m(7, log=logs())
    res = m.run()
    assert res['state'] == 'refused' and 'required CI is not green' in res['why'] and m.red == []
    assert w.ex.moves == [] and comments(w) == []


def test_failed_checks_reads_only_required_checks_that_failed_on_the_head():
    p = pr(repo=TS, checks=checks(check(), check('docs', 'SUCCESS'), check('slow', None, 'IN_PROGRESS'),
                                  check('opt', required_=False), status(state='ERROR'), status('cov', 'PENDING'),
                                  check('ext', url='https://ci.example.test/x')))
    assert p6merge.failed_checks(p, S) == [
        {'name': 'pytest', 'conclusion': 'failure', 'html_url': URL + '/job/5', 'id': 77},
        {'name': 'lint', 'conclusion': 'error', 'html_url': 'https://ci.example.test/1', 'id': None},
        {'name': 'ext', 'conclusion': 'failure', 'html_url': 'https://ci.example.test/x', 'id': None}]
    assert p6merge.failed_checks(p, NEW) == []  # the CI read of another head says nothing about this one


# -- the send-back reads the state again right before it acts (AGENTS.md class 1) -----------------

class Racy(World):
    """A World that changes right after the first full check: before the send-back's own reads."""

    def __init__(self, *a, after=None, **k):
        super().__init__(*a, **k)
        self.after, self.asked = after, 0
        card_direct = self.ex.card_direct

        def direct(n, repo=None):
            self.asked += 1
            if self.asked == 2 and self.after:
                self.after(self)
            return card_direct(n, repo)
        self.ex.card_direct = direct


def _rerun_green(w):
    w.runs = GREEN


def _left_ready(w):
    w.ex.cols[7] = board.IN_PROGRESS


def _new_head(w):
    w.prs[7] = pr(head=NEW, checks=required(head=NEW))


def _closed(w):
    w.prs[7] = dict(w.prs[7], state='CLOSED')


@pytest.mark.parametrize('after, why', [
    (_rerun_green, 'the reason changed before the send-back'),  # a rerun of the red run passed meanwhile
    (_left_ready, 'not in Ready'),
    (_new_head, 'changed before the send-back'),
    (_closed, 'changed before the send-back'),
])
def test_a_red_run_that_changed_before_the_send_back_is_not_sent_back(after, why):
    R.note_staged(PTW, 7, S, board.READY)
    w = Racy([pr()], runs=runs(last='failure'), after=after)
    res = w.m(7, log=logs()).run()
    assert res['state'] == 'refused' and why in res['why']
    assert w.ex.moves == [] and comments(w) == [] and w.merges() == []


def test_a_red_run_that_passed_on_a_rerun_merges_on_the_next_sweep():
    R.note_staged(PTW, 7, S, board.READY)
    w = Racy([pr()], runs=runs(last='failure'), after=_rerun_green)
    assert w.m(7, log=logs()).run()['state'] == 'refused'
    assert w.m(7, log=logs()).run()['state'] == 'merged' and w.merges() == [merge_argv(7)]


def test_project_6_a_check_that_passed_on_a_rerun_is_not_sent_back():
    R.note_staged(TS, 7, S, board.READY)

    def green(w):
        w.prs[7] = pr(repo=TS)
    w = Racy([pr(repo=TS, checks=checks(check()))], repo=TS, after=green)
    res = w.m(7, log=logs()).run()
    assert res['state'] == 'refused' and w.ex.moves == [] and comments(w) == []


# -- the outcome, not the attempt (AGENTS.md class 3) ---------------------------------------------

def test_a_send_back_comment_that_fails_moves_no_card_and_the_next_sweep_sends_it_back():
    R.note_staged(PTW, 7, S, board.READY)
    w = World([pr()], runs=runs(last='failure'), fail={tuple(SAY)})
    with pytest.raises(RuntimeError):
        w.m(7, log=logs()).run()
    assert w.ex.moves == []  # the card stays in Ready: no move without the reason on the PR
    w.fail = ()
    assert w.m(7, log=logs()).run()['state'] == 'sent-back' and w.ex.moves == [(7, 'I7', board.IN_PROGRESS)]


@pytest.mark.parametrize('log', [lambda repo, r: '', lambda repo, r: (_ for _ in ()).throw(RuntimeError('HTTP 502'))])
def test_a_failing_log_that_cannot_be_read_never_stops_the_send_back(log):
    R.note_staged(PTW, 7, S, board.READY)
    w = World([pr()], runs=runs(last='failure'))
    m = w.m(7, log=log)
    res = m.run()
    assert res['state'] == 'sent-back' and w.ex.moves == [(7, 'I7', board.IN_PROGRESS)]
    body, = comments(w)
    assert 'failing log:' not in body and URL in body  # the reason still names the run


def test_a_log_with_a_mark_of_the_swarms_own_comments_is_left_out_so_the_relay_still_goes():
    """swarm-webhook never relays a comment with one of the swarm's own marks (webhook.ours)."""
    R.note_staged(PTW, 7, S, board.READY)
    w = World([pr()], runs=runs(last='failure'))
    res = w.m(7, log=logs(text=f"assert 'x' in '{webhook.OUR_MARKS[0]}'")).run()
    body, = comments(w)
    assert res['state'] == 'sent-back' and not webhook.ours(body) and 'failing log:' not in body and URL in body


def test_the_log_of_the_first_failed_run_that_has_one_is_used():
    R.note_staged(PTW, 7, S, board.READY)
    rs = [run(w, 'failure', rid=k) for k, w in enumerate(P.TESTS, 1)]
    w = World([pr()], runs=rs)
    w.m(7, log=lambda repo, r: LOG if r['id'] == 2 else '').run()
    body, = comments(w)
    assert f"{P.TESTS[1]}: The end of the failing log:" in body and LOG in body


# -- the sweep: no bot is asked, and the next PR goes on --------------------------------------------

@pytest.mark.parametrize('repo', [PTW, TS])
def test_the_sweep_sends_a_red_pr_back_asks_no_bot_and_merges_the_next_one(repo):
    for n in (7, 8):
        R.note_staged(repo, n, S, board.READY)
    red = checks(check()) if repo == TS else None
    w = World([pr(7, repo=repo, checks=red), pr(8, repo=repo)], repo=repo)
    if repo == PTW:
        green = w.runs
        w.m = lambda n, m=w.m, **kw: _with_runs(w, m, n, runs(last='failure') if n == 7 else green, **kw)
    real = w.merge

    def merge(p):
        res = real(p)
        if res['state'] == 'sent-back':
            w.ex.cols[p['number']] = board.IN_PROGRESS  # the move took the card out of Ready
        return res
    w.merge = merge
    woke = []
    res, told = sweep(w, woke=woke)
    assert [(r['pr'], r['state']) for r in res] == [(7, 'sent-back'), (8, 'merged')]
    assert told == [] and woke == []  # no judgment: it is rework
    assert not [c for c in w.notes() if readysweep.NOTE_PREFIX in c[-1]]  # and no "Ready check" note
    assert w.merges() == [merge_argv(8, repo)]
    assert readysweep.released(repo, 7, S) == ''  # no refusal record is left for it


def _with_runs(w, make, n, rs, **kw):
    kw.setdefault('log', logs())
    m = make(n, **kw)
    m._runs = lambda h, repo, wfs: rs
    return m


def test_the_same_pr_number_in_two_repos_is_sent_back_only_where_it_failed():
    """AGENTS.md class 4: the red run of platform#7 says nothing about tangentswarm#7."""
    for repo in (PTW, TS):
        R.note_staged(repo, 7, S, board.READY)
    a, b = World([pr()], runs=runs(last='failure')), World([pr(repo=TS)], repo=TS)
    assert a.m(7, log=logs()).run()['state'] == 'sent-back'
    assert b.m(7, log=logs()).run()['state'] == 'merged' and b.ex.moves == []


# -- the Staging place: a red run leaves with the failing log ----------------------------------------

def red_place(log, **kw):
    a = card(5)
    g, f, out = G(runs={H: {'rs.yml': ok(), 'mna.yml': dict(ok('failure', job='Linux mna tests'), html_url=URL)}}), F(), []
    g['place_log'] = log
    P.save({'waiting': {}, 'current': {'pr': 5, 'head': H, 'step': 'tests', 'started': 1}})
    relays = []
    f.fail = lambda p, reason, relay=None, text=None: (f.failed.append((p['number'], reason)), relays.append(text),
                                                        f.did.append(f"#{p['number']} -> In Progress: {reason}"))
    moved = place(g, f, out).run({board.STAGING: [a]})
    return g, f, relays, moved, out


def test_a_red_run_in_staging_leaves_with_the_failing_log_in_the_comment_and_the_relay(monkeypatch):
    monkeypatch.setattr(P, 'TESTS', ('rs.yml', 'mna.yml'))
    seen = []
    g, f, relays, moved, _ = red_place(lambda repo, r: seen.append((repo, r['id'])) or LOG)
    assert moved == [(5, board.IN_PROGRESS)] and seen == [(PTW, 9)]
    (n, body), = g.comments
    assert n == 5 and 'Linux mna tests' in body and LOG in body and body.index(LOG) > body.index(URL)
    assert body.rstrip().endswith('The card goes back to In Progress (Staging place, mechanical).')
    assert LOG in relays[0] and 'mna.yml' in relays[0] and relays[0].startswith('Coordinator: #5 left the Staging place')
    assert '\n' not in relays[0]  # a newline in a relay would submit a prompt of its own
    assert '\n' not in f.failed[0][1]  # the reason of the move log stays one line
    assert P.load()['current'] is None  # the place is free


@pytest.mark.parametrize('log', [lambda repo, r: '', lambda repo, r: (_ for _ in ()).throw(RuntimeError('HTTP 502'))])
def test_a_red_run_in_staging_leaves_also_when_the_log_cannot_be_read(monkeypatch, log):
    monkeypatch.setattr(P, 'TESTS', ('rs.yml', 'mna.yml'))
    g, f, relays, moved, out = red_place(log)
    assert moved == [(5, board.IN_PROGRESS)] and 'failing log:' not in g.comments[0][1] and URL in g.comments[0][1]
    assert 'failing log:' not in relays[0]


def test_the_relay_of_a_long_failing_log_stays_one_line_under_the_feedback_limit(monkeypatch):
    """slots.one_line refuses a relay over FEEDBACK_MAX chars: a long log must never make the
    relay fail. The comment keeps every line of the tail; the relay keeps the end."""
    from tangentswarm import slots
    monkeypatch.setattr(P, 'TESTS', ('rs.yml', 'mna.yml'))
    long = '\n'.join(f"line {k} " + 'x' * (P.LOG_WIDTH - 10) for k in range(P.LOG_LINES))
    assert len(long) > slots.FEEDBACK_MAX
    g, f, relays, moved, _ = red_place(lambda repo, r: long)
    assert moved == [(5, board.IN_PROGRESS)]
    assert slots.one_line(relays[0]) == relays[0] and f"line {P.LOG_LINES - 1} " in relays[0]
    assert 'line 0 ' not in relays[0] and 'the PR comment has more' in relays[0]
    assert all(f"line {k} " in g.comments[0][1] for k in range(P.LOG_LINES))


def test_log_relay_is_one_line_with_the_end_of_the_log(monkeypatch):
    monkeypatch.setattr(P, 'LOG_RELAY', 12)
    assert P.log_relay('a\n\n  bb  \nccccccccc') == 'The end of the failing log (the PR comment has more): ... ccccccccc'
    assert P.log_relay('a\nb', width=50).endswith(': a | b') and P.log_relay('') == '' and P.log_relay('a', width=0) == ''


def test_a_skipped_run_in_staging_leaves_with_no_log_read(monkeypatch):
    """A skipped run is not a pass (the card leaves), and it has no failing log to read."""
    monkeypatch.setattr(P, 'TESTS', ('rs.yml', 'mna.yml'))
    seen = []
    a = card(5)
    g, f, out = G(runs={H: {'rs.yml': ok(), 'mna.yml': ok('skipped')}}), F(), []
    g['place_log'] = lambda repo, r: seen.append(r) or LOG
    P.save({'waiting': {}, 'current': {'pr': 5, 'head': H, 'step': 'tests', 'started': 1}})
    assert place(g, f, out).run({board.STAGING: [a]}) == [(5, board.IN_PROGRESS)]
    assert seen == [] and LOG not in g.comments[0][1]


def test_ci_starts_once_for_a_head_in_staging_and_not_again_on_the_next_passes(monkeypatch):
    """The Done-when of #531: one start per workflow and head, however many passes run."""
    monkeypatch.setattr(P, 'TESTS', ('rs.yml', 'mna.yml'))
    a = card(5)
    P.note_waiting(5, H)
    g, f, out = G(), F(), []
    place(g, f, out).run({board.AUTO_REVIEW: [a]})
    for _ in range(3):
        place(g, f, out).run({board.STAGING: [a]})
    assert g.dispatched == [('b5', ['rs.yml', 'mna.yml'])]
    g.runs[H] = {'rs.yml': ok(), 'mna.yml': dict(ok(), status='in_progress', conclusion=None)}
    place(g, f, out).run({board.STAGING: [a]})
    assert len(g.dispatched) == 1  # a run that is on the head is never started again


# -- the path filters: only the workflows that the files need ---------------------------------------

PUSH = {'on': {'push': {'branches': ['main'], 'paths': ['web/**', '!**/*.md']}, 'workflow_dispatch': None}}


@pytest.mark.parametrize('doc, files, want', [
    (PUSH, ['web/a.ts'], True),
    (PUSH, ['docs/a.md'], False),  # before #531 this applied: a docs-only PR ran every workflow
    (PUSH, ['web/README.md'], False),
    (PUSH, ['docs/a.md', 'web/a.ts'], True),
    ({'on': {'push': {'paths-ignore': ['docs/**']}, 'workflow_dispatch': None}}, ['docs/a'], False),
    ({'on': {'push': {'paths-ignore': ['docs/**']}, 'workflow_dispatch': None}}, ['src/a'], True),
    ({'on': {'push': {'branches': ['main']}, 'workflow_dispatch': None}}, ['docs/a.md'], True),  # no filter
    ({'on': {'push': None, 'workflow_dispatch': None}}, ['docs/a.md'], True),
    ({'on': {'schedule': [{'cron': '1 2 * * *'}], 'workflow_dispatch': None}}, ['docs/a.md'], True),
    # a pull_request trigger decides when the workflow has one, also with no filter
    ({'on': {'pull_request': None, 'push': {'paths': ['web/**']}}}, ['docs/a.md'], True),
    ({'on': {'pull_request': {'paths': ['api/**']}, 'push': {'paths': ['web/**']}}}, ['web/a.ts'], False),
    ({'on': {'pull_request': {'paths': ['api/**']}, 'push': {'paths': ['web/**']}}}, ['api/a.py'], True),
    ({True: {'push': {'paths': ['web/**']}}}, ['docs/a.md'], False),  # YAML reads a bare `on` as True
])
def test_a_workflow_with_no_pull_request_trigger_is_judged_by_its_push_path_filters(doc, files, want):
    assert P.applies(doc, files) is want


def test_the_place_starts_only_the_workflows_that_the_files_need(monkeypatch):
    monkeypatch.setattr(P, 'TESTS', ('rs.yml', 'mna.yml'))
    a = card(5)
    P.note_waiting(5, H)
    g, f, out = G(docs={'rs.yml': PUSH, 'mna.yml': {'on': {'push': {'paths': ['tools/mna/**']}}}}, files=('web/x.ts',)), F(), []
    place(g, f, out).run({board.AUTO_REVIEW: [a]})
    assert g.dispatched == [('b5', ['rs.yml'])]


def test_a_docs_only_pr_starts_no_run_and_goes_on_to_the_deploy(monkeypatch):
    monkeypatch.setattr(P, 'TESTS', ('rs.yml', 'mna.yml'))
    a = card(5)
    P.note_waiting(5, H)
    g, f, out = G(docs={'rs.yml': PUSH, 'mna.yml': PUSH}, files=('docs/a.md',)), F(), []
    place(g, f, out).run({board.AUTO_REVIEW: [a]})
    assert g.dispatched == [] and any('no workflow applies' in line for line in out)
    assert f.merged and f.merged[0][0] == 5  # the deploy step ran: the tests step did not hold


@pytest.mark.parametrize('files, total', [
    ([f'docs/{k}.md' for k in range(P.FILES_READ)], None),  # the read may be cut at its size
    (['docs/a.md'], 2),  # the read says there are more files
    ([], None),  # no file list
])
def test_a_file_list_that_may_be_cut_skips_no_workflow(monkeypatch, files, total):
    monkeypatch.setattr(P, 'TESTS', ('rs.yml', 'mna.yml'))
    a = card(5)
    P.note_waiting(5, H)
    g, f, out = G(docs={'rs.yml': PUSH, 'mna.yml': PUSH}), F(), []
    nodes = {'nodes': [{'path': x} for x in files]}
    if total:
        nodes['totalCount'] = total
    g['fetch'] = lambda n, refresh=False: {'number': n, 'files': nodes}
    place(g, f, out).run({board.AUTO_REVIEW: [a]})
    assert g.dispatched == [('b5', ['rs.yml', 'mna.yml'])]


def test_the_ready_merge_does_not_wait_for_a_workflow_that_its_push_filters_skip():
    """The place and the Ready merge share applies(): a workflow the place never started must
    not hold the PR in Ready."""
    R.note_staged(PTW, 7, S, board.READY)
    p = dict(pr(), files={'totalCount': 1, 'nodes': [{'path': 'docs/a.md'}]})
    w = World([p], runs=[], docs={x: PUSH for x in P.TESTS})
    assert w.m(7).run()['state'] == 'merged' and w.started == []


# -- the failing log ---------------------------------------------------------------------------

def test_log_tail_keeps_the_last_lines_without_job_step_and_time(monkeypatch):
    monkeypatch.setattr(P, 'LOG_LINES', 3)
    monkeypatch.setattr(P, 'LOG_WIDTH', 20)
    fence = '`' * 3
    raw = '\n'.join([
        'Linux rs tests\tpytest\t2026-12-13T20:00:01.1234567Z old line',
        'Linux rs tests\tpytest\t2026-12-13T20:00:02.1234567Z ',
        'Linux rs tests\tpytest\t2026-12-13T20:00:03.1234567Z \x1b[31mFAILED\x1b[0m a::b',
        f'Linux rs tests\tpytest\t2026-12-13T20:00:04.1234567Z {fence}python',
        'Linux rs tests\tpytest\t2026-12-13T20:00:05.1234567Z ' + 'x' * 50,
    ])
    assert P.log_tail(raw).split('\n') == ['FAILED a::b', "'''python", 'x' * 20]
    assert P.log_tail('') == '' and P.log_tail(raw, lines=0) == ''
    block = P.log_block(P.log_tail(raw))
    assert block.count(fence) == 2 and block.startswith('The end of the failing log:') and P.log_block('') == ''


def test_failed_log_reads_the_failed_steps_of_the_run_in_its_repo(monkeypatch):
    seen = []

    def sh(*a, **k):
        seen.append(a)
        return type('R', (), {'returncode': 0, 'stdout': 'job\tstep\t2026-12-13T20:00:03.1Z boom\n', 'stderr': ''})()
    monkeypatch.setattr(P.proc, 'sh', sh)
    assert P.REAL_FAILED_LOG(TS, {'id': 5}) == 'boom'
    assert seen == [('gh', 'run', 'view', '5', '-R', TS, '--log-failed')]
    assert P.REAL_FAILED_LOG(TS, {}) == '' and P.REAL_FAILED_LOG(TS, None) == '' and len(seen) == 1  # no run id: no read
    monkeypatch.setattr(P.proc, 'sh', lambda *a, **k: type('R', (), {'returncode': 1, 'stdout': 'x', 'stderr': 'no'})())
    assert P.REAL_FAILED_LOG(TS, {'id': 5}) == ''


def test_tip_runs_full_has_the_run_id_and_url(monkeypatch):
    tip = 't' * 40
    one = dict(id=3, path='.github/workflows/rs.yml', head_sha=tip, status='completed', conclusion='failure',
               created_at='2026-12-13T20:00:00Z', html_url=URL)
    monkeypatch.setattr(flow, '_runs_json', lambda path, t: [one] if 'workflows/rs.yml' in path else [])
    assert flow.REAL_TIP_RUNS(tip, workflows=('rs.yml',), full=True) == [
        dict(name='rs.yml', status='completed', conclusion='failure', id=3, html_url=URL)]
    assert flow.REAL_TIP_RUNS(tip, workflows=('rs.yml',)) == [dict(name='rs.yml', status='completed', conclusion='failure')]


# -- the worker's relay of the send-back (swarm-webhook, action sendback) -----------------------------

def _sendback_relay(body):
    from test_webhook import _node_fake, codex_pr
    from tangentswarm import webhook as W
    ex = _node_fake('PullRequest')
    full = codex_pr(clean=True)
    full['comments']['nodes'].append({'author': {'__typename': 'Bot', 'login': 'tangentcode-minbot'},
                                      'body': body, 'createdAt': '2026-11-16T00:00:00Z'})
    ex.full = full
    ex.run(W.Action('sendback', 0, 'x', dict(node='PR_x', board=board.DEFAULT.number)))
    (n, text), = ex.relays
    return n, text, ex


def test_the_relay_of_a_red_ci_send_back_says_fix_it_here_and_has_no_codex_passed_rule():
    """Codex passed the head, and CI is red on it: the fix goes on this PR. The "Codex passed"
    rule (a new feature needs a new issue; leave this PR unchanged) must not be in the relay."""
    R.note_staged(PTW, 7, S, board.READY)
    w = World([pr()], runs=runs(last='failure'))
    w.m(7, log=logs(text='\n'.join(f'line {k}' for k in range(40)))).run()
    body, = comments(w)
    n, text, ex = _sendback_relay(body)
    assert 'the tests failed on the head at the Ready merge' in text and 'Fix them on this PR' in text
    assert f"{P.TESTS[-1]}=failure" in text and 'CODEX-PASSED' not in text and 'ROOT-CAUSE RULE' in text
    assert f"gh pr view {n} -R {ex.repo} --comments" in text  # where the whole failing log is


def test_the_relay_of_any_other_send_back_keeps_the_codex_passed_rule():
    n, text, ex = _sendback_relay('Sent back from Ready: please also add an export button')
    assert 'the board owner bot sent it back from Ready' in text and 'CODEX-PASSED RULE' in text
    assert 'the tests failed on the head' not in text


def test_the_failing_log_is_read_before_the_last_reads_and_dropped_when_its_run_is_not_red_any_more():
    """AGENTS.md class 1: the slow log read comes first; the card and the PR are read after it,
    right before the comment and the move. A log of a run that is no longer the red one (a
    rerun replaced it) is not put in the comment."""
    R.note_staged(PTW, 7, S, board.READY)
    order = []

    def rerun_red(w):
        order.append('reread')
        w.runs = [run(x, 'failure', rid=88) for x in P.TESTS]  # a rerun: another run, still red
    w = Racy([pr()], runs=runs(last='failure'), after=rerun_red)
    res = w.m(7, log=lambda repo, r: order.append(f"log {r['id']}") or LOG).run()
    assert order == ['log 77', 'reread'] and res['state'] == 'sent-back'
    body, = comments(w)
    assert LOG not in body and 'failing log:' not in body  # the log of run 77 says nothing about run 88


# -- Codex on PR #677: a failed local Staging test run at Ready is rework too -------------------------

def local_mode(tmp_path, record):
    """Put tangentcode/platform in local test mode with a local run record at HX (or none)."""
    from tangentswarm import localtests as L
    script = L.checkout(PTW) / L.RUNNER_SCRIPT
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text('# fake\n')
    L.set_override(PTW, 'local')
    if record:
        log = tmp_path / 'local.log'
        log.write_text('noise\n' + LOG + '\n')
        L.write_state(PTW, HX, {'repo': PTW, 'pr': 7, 'head': HX, 'status': record, 'pid': None,
                               'started': 0, 'groups': [], 'failed_group': 'vitest',
                               'error': 'vitest exited 1', 'log': str(log)})
    return L


HX = 'abcdef12' * 5  # a local run record is kept by a hex commit sha


def test_project_4_a_failed_local_run_at_ready_goes_back_with_the_local_log(tmp_path):
    local_mode(tmp_path, 'fail')
    R.note_staged(PTW, 7, HX, board.READY)
    w = World([pr(head=HX)], runs=runs())  # GitHub has no say in local mode
    m = w.m(7, log=lambda repo, r: pytest.fail('a GitHub log was read for a local run'))
    res = m.run()
    assert res['state'] == 'sent-back' and w.merges() == [] and w.ex.moves == [(7, 'I7', board.IN_PROGRESS)]
    assert 'Local Linux tests failed' in res['why'] and 'vitest exited 1' in res['why']
    body, = comments(w)
    assert body.startswith('Sent back from Ready: ') and LOG in body and str(tmp_path / 'local.log') in body
    assert not m.wait


def test_project_4_a_local_run_that_passes_before_the_send_back_stays_in_ready(tmp_path, monkeypatch):
    """Class 1: the record is read again right before the send-back. A run that passed meanwhile
    (a rerun on the same head) is no send-back."""
    L = local_mode(tmp_path, 'fail')
    R.note_staged(PTW, 7, HX, board.READY)
    real, calls = L.verdict, []

    def verdict(repo, head, *a, **k):
        calls.append(head)
        if len(calls) == 2:
            st = L.read_state(repo, head)
            L.write_state(repo, head, dict(st, status='pass', error=None))
        return real(repo, head, *a, **k)

    monkeypatch.setattr(L, 'verdict', verdict)
    w = World([pr(head=HX)], runs=runs())
    res = w.m(7, log=logs()).run()
    assert res['state'] == 'refused' and 'reason changed' in res['why'] and w.ex.moves == [] and comments(w) == []


def test_project_4_a_running_local_run_at_ready_is_a_wait_and_no_send_back(tmp_path):
    L = local_mode(tmp_path, 'running')
    L.write_state(PTW, HX, dict(L.read_state(PTW, HX), started=__import__('time').time()))
    R.note_staged(PTW, 7, HX, board.READY)
    w = World([pr(head=HX)], runs=runs())
    m = w.m(7, log=logs())
    res = m.run()
    assert res['state'] == 'refused' and 'still running' in res['why'] and m.wait and m.red == []
    assert w.ex.moves == [] and comments(w) == []
