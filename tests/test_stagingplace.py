"""tangentswarm #211: the Staging place holds zero or one PR; one at a time on the AI path."""
import pytest

from tangentswarm import advance as A
from tangentswarm import autosit, board, fill, moves
from tangentswarm import stagingplace as S

H, H2, H3 = 'a' * 40, 'b' * 40, 'c' * 40
GREEN = [('1 not draft', True, 'ready'), ('2 mergeable onto main', True, 'clean'),
         ('4 MinBot pass on head', True, 'pass'), ('5 CI green (Linux)', True, 'green')]


@pytest.fixture(autouse=True)
def on(monkeypatch):
    monkeypatch.setenv('SWARM_STAGING_PLACE', '1')
    monkeypatch.setattr(S, 'TESTS', ('rs.yml', 'mna.yml'))


def card(n, head=H, labels=(), closes=(), **kw):
    return dict(number=n, head=head, item=f'I{n}', branch=f'b{n}', labels=list(labels), closes=list(closes), **kw)


class Scratch:
    def __enter__(self):
        return self

    def ensure(self, *revs):
        pass

    def __exit__(self, *a):
        return False


class G(dict):
    """The hr-gate namespace and the GitHub fakes of the place."""

    def __init__(self, runs=None, rows=None, docs=None, files=('web/x.ts',), smoke=None):
        super().__init__()
        self.moves, self.dispatched, self.comments, self.logged = [], [], [], []
        self.runs = runs if runs is not None else {}
        self.update(move=lambda item, col: self.moves.append((item, col)), OPT={c: c for c in board.COLUMNS},
                    fetch=lambda n, refresh=False: {'number': n, 'files': {'nodes': [{'path': p} for p in files]}},
                    list_hr_prs=lambda refresh=False: [],
                    evaluate=lambda pr, hr_peers=None, scratch=None: (rows or GREEN, {}),
                    ScratchRepo=Scratch,
                    log=lambda *a: self.logged.append(a),
                    place_runs=lambda repo, head, wfs: {w: (self.runs.get(head) or {}).get(w) for w in wfs},
                    place_dispatch=lambda repo, branch, wfs: self.dispatched.append((branch, list(wfs))) or [],
                    place_doc=lambda repo, wf, ref: (docs or {}).get(wf),
                    place_job=lambda repo, run: run.get('job', ''),
                    place_comment=lambda repo, n, head, body: self.comments.append((n, body)) or None,
                    place_smoke=lambda repo, n, head: smoke)


class F:
    """The flow.Flow parts the place uses."""

    def __init__(self, merge_ok=True, lag='', status=None):
        self.did, self.failed, self.merged, self.jobs = [], [], [], []
        self.merge_ok, self.lag, self.status = merge_ok, lag, status

    def status_hold(self, n, full, head):
        return (f'body: {self.status}', 'fix the body') if self.status else (None, None)

    def merge_into_work(self, scratch, n, tip, label):
        self.merged.append((n, tip))
        return ('W' * 40, None) if self.merge_ok else (None, 'conflict in web/x.ts')

    def unserved(self, d):
        return self.lag

    def fail(self, p, reason, relay=None, text=None):
        self.failed.append((p['number'], reason))
        self.did.append(f"#{p['number']} -> In Progress: {reason}")
        return True

    def worker_jobs(self, n, head, jobs, p=None):
        self.jobs.append((n, [k for k, _ in jobs]))


def ok(conclusion='success', job=''):
    return {'status': 'completed', 'conclusion': conclusion, 'id': 9, 'job': job}


def place(g, f, out, now=1000):
    return S.Place(g, f, out=out.append, now=lambda: now)


# -- the rules ----------------------------------------------------------------------------

def test_tagged_by_the_pr_or_by_an_issue_it_closes():
    assert S.tagged(card(1, labels=['human-review']))
    assert S.tagged(card(1, closes=[{'number': 9, 'labels': ['Human-Review']}]))
    assert not S.tagged(card(1, labels=['fast-track'], closes=[{'number': 9, 'labels': []}]))
    assert S.destination(card(1, labels=['human-review'])) == board.HUMAN_REVIEW
    assert S.destination(card(1)) == board.READY


def wait(*cards):
    return {str(c['number']): {'head': c['head']} for c in cards}


def test_admit_takes_nothing_while_staging_holds_a_card():
    a = card(5)
    p, why = S.admit({board.STAGING: [card(4)], board.AUTO_REVIEW: [a]}, wait(a))
    assert p is None and '#4' in why


def test_an_ai_path_pr_waits_for_the_ready_one_but_a_labeled_pr_does_not():
    a, b = card(5), card(6, labels=['human-review'])
    cols = {board.READY: [card(3)], board.AUTO_REVIEW: [a, b]}
    p, _ = S.admit(cols, wait(a, b))
    assert p['number'] == 6
    p, why = S.admit({board.READY: [card(3)], board.AUTO_REVIEW: [a]}, wait(a))
    assert p is None and '#5' in why and '#3' in why
    # a labeled PR in Ready (Michal's approval) does not hold the AI path
    p, _ = S.admit({board.READY: [card(3, labels=['human-review'])], board.AUTO_REVIEW: [a]}, wait(a))
    assert p['number'] == 5


def test_admit_queue_order_is_fast_track_then_milestone_then_number():
    a, b, c = card(9), card(8, due='2026-12-20', milestone='M'), card(12, labels=['fast-track'])
    p, _ = S.admit({board.AUTO_REVIEW: [a, b, c]}, wait(a, b, c))
    assert p['number'] == 12
    p, _ = S.admit({board.AUTO_REVIEW: [a, b]}, wait(a, b))
    assert p['number'] == 8


def test_admit_needs_a_pass_on_the_current_head_and_no_draft():
    a, b = card(5), card(6, draft=True)
    assert S.admit({board.AUTO_REVIEW: [a, b]}, {'5': {'head': H2}, '6': {'head': H}})[0] is None


def test_path_filters():
    assert S.applies(None, ['x'])
    assert S.applies({True: {'pull_request': {'paths': ['api/**']}}}, ['api/a/b.rs'])
    assert not S.applies({'on': {'pull_request': {'paths': ['api/**']}}}, ['web/a.ts'])
    assert not S.applies({'on': {'pull_request': {'paths': ['web/**', '!web/**/*.md']}}}, ['web/a/README.md'])
    assert S.applies({'on': {'pull_request': {'paths': ['web/**', '!web/**/*.md']}}}, ['web/a/b.ts'])
    assert not S.applies({'on': {'pull_request': {'paths-ignore': ['**.md', 'docs/**']}}}, ['docs/a.txt', 'R.md'])
    assert S.applies({'on': {'pull_request': {'paths-ignore': ['docs/**']}}}, ['docs/a', 'src/b.py'])
    assert S.applies({'on': {'workflow_dispatch': None}}, ['x'])
    assert S.applies({'on': ['push', 'pull_request']}, ['x'])


def test_a_skipped_run_is_not_a_pass():
    v, (wf, _) = S.tests_verdict(['rs.yml'], {'rs.yml': ok('skipped')})
    assert v == 'red' and wf == 'rs.yml'
    assert S.tests_verdict(['rs.yml', 'mna.yml'], {'rs.yml': ok(), 'mna.yml': None}) == ('start', ['mna.yml'])
    assert S.tests_verdict(['rs.yml'], {'rs.yml': {'status': 'in_progress'}})[0] == 'wait'
    assert S.tests_verdict(['rs.yml'], {'rs.yml': ok()}) == ('green', None)
    assert S.tests_verdict([], {}) == ('green', None)


def test_fill_stands_down_while_the_place_runs(monkeypatch):
    cols = {board.HUMAN_REVIEW: [], board.STAGING: [1], board.READY: [2, 3]}
    pl = fill.plan(cols, hr_target=2, staging_target=2)
    assert (pl.promote, pl.direct, pl.pull) == (0, 0, 0)
    monkeypatch.delenv('SWARM_STAGING_PLACE')
    assert fill.plan(cols, hr_target=2, staging_target=2).pull > 0


# -- the driver ---------------------------------------------------------------------------

def test_two_clean_ai_prs_go_one_at_a_time():
    a, b = card(5), card(6, head=H2)
    S.note_waiting(5, H)
    S.note_waiting(6, H2)
    g, f, out = G(), F(), []
    cols = {board.AUTO_REVIEW: [a, b]}
    assert place(g, f, out).run(cols) == [(5, board.STAGING)]
    assert g.moves == [('I5', board.STAGING)] and g.dispatched == [('b5', ['rs.yml', 'mna.yml'])]
    # the tests are green on the head: staging, the gate, then Ready; #6 waits for #5 in Ready
    g.runs[H] = {'rs.yml': ok(), 'mna.yml': ok()}
    cols = {board.STAGING: [a], board.AUTO_REVIEW: [b]}
    assert place(g, f, out, now=2000).run(cols) == [(5, board.READY)]
    assert g.moves[-1] == ('I5', board.READY) and f.merged == [(5, H)]
    assert any('#6 wait(s) for #5' in line for line in out)
    # #5 still in Ready: nothing enters
    assert place(g, f, out).run({board.READY: [a], board.AUTO_REVIEW: [b]}) == []
    # #5 merged to main (gone from the board): #6 starts
    assert place(g, f, out).run({board.AUTO_REVIEW: [b]}) == [(6, board.STAGING)]


def test_a_labeled_pr_goes_to_human_review_and_does_not_wait_for_ready():
    a = card(7, labels=['human-review'])
    S.note_waiting(7, H)
    g, f, out = G(runs={H: {'rs.yml': ok(), 'mna.yml': ok()}}), F(), []
    moved = place(g, f, out).run({board.READY: [card(3)], board.AUTO_REVIEW: [a]})
    assert moved == [(7, board.STAGING), (7, board.HUMAN_REVIEW)]
    assert g.moves == [('I7', board.STAGING), ('I7', board.HUMAN_REVIEW)]


def test_staging_never_holds_two_cards():
    a, b = card(5), card(6, head=H2, labels=['human-review'])
    S.note_waiting(5, H)
    S.note_waiting(6, H2)
    g, f, out = G(), F(), []
    moved = place(g, f, out).run({board.AUTO_REVIEW: [a, b]})
    assert moved == [(5, board.STAGING)] and g.moves == [('I5', board.STAGING)]
    # the next pass: #5 still runs its tests; #6 stays out
    assert place(g, f, out).run({board.STAGING: [a], board.AUTO_REVIEW: [b]}) == []
    assert g.moves == [('I5', board.STAGING)]


def test_red_tests_send_the_card_back_with_the_job_and_the_next_pr_starts():
    a, b = card(5), card(6, head=H2)
    S.note_waiting(6, H2)
    g, f, out = G(runs={H: {'rs.yml': ok(), 'mna.yml': ok('failure', job='Linux mna tests')}}), F(), []
    S.save({'waiting': {'6': {'head': H2}}, 'current': {'pr': 5, 'head': H, 'step': 'tests', 'started': 1}})
    moved = place(g, f, out).run({board.STAGING: [a], board.AUTO_REVIEW: [b]})
    assert moved == [(5, board.IN_PROGRESS), (6, board.STAGING)]
    assert len(g.comments) == 1 and g.comments[0][0] == 5 and 'Linux mna tests' in g.comments[0][1]
    assert f.failed[0][0] == 5 and 'mna.yml' in f.failed[0][1]
    assert S.load()['current']['pr'] == 6


def test_a_skipped_test_run_sends_the_card_back():
    a = card(5)
    g, f, out = G(runs={H: {'rs.yml': ok('skipped'), 'mna.yml': ok()}}), F(), []
    assert place(g, f, out).run({board.STAGING: [a]}) == [(5, board.IN_PROGRESS)]
    assert 'skipped' in f.failed[0][1]


def test_a_workflow_that_the_path_filters_skip_does_not_block():
    a = card(5)
    docs = {'rs.yml': {'on': {'pull_request': {'paths': ['api/**']}}}}
    g, f, out = G(runs={H: {'mna.yml': ok()}}, docs=docs, files=('web/x.ts',)), F(), []
    assert place(g, f, out).run({board.STAGING: [a]}) == [(5, board.READY)]
    assert g.dispatched == []


def test_a_test_run_that_never_shows_up_fails_late():
    a = card(5)
    g, f, out = G(), F(), []
    S.save({'waiting': {}, 'current': {'pr': 5, 'head': H, 'step': 'tests', 'started': 1,
                                       'dispatched': {'rs.yml': 1, 'mna.yml': 1}}})
    assert place(g, f, out, now=1 + S.START_LATE - 1).run({board.STAGING: [a]}) == []
    assert place(g, f, out, now=1 + S.START_LATE + 1).run({board.STAGING: [a]}) == [(5, board.IN_PROGRESS)]


@pytest.mark.parametrize('kw, want', [
    (dict(f=F(merge_ok=False)), 'does not merge into staging'),
    (dict(g=dict(smoke='the home page returned 500')), 'smoke test failed'),
    (dict(g=dict(rows=GREEN + [('2 mergeable onto main', False, 'CONFLICT web/x.ts')])), 'gate failed'),
])
def test_a_conflict_a_failed_smoke_test_or_a_failed_gate_sends_the_card_back(kw, want):
    a, b = card(5), card(6, head=H2)
    S.note_waiting(6, H2)
    g = G(runs={H: {'rs.yml': ok(), 'mna.yml': ok()}}, **kw.get('g', {}))
    f, out = kw.get('f') or F(), []
    moved = place(g, f, out).run({board.STAGING: [a], board.AUTO_REVIEW: [b]})
    assert moved == [(5, board.IN_PROGRESS), (6, board.STAGING)]
    assert want in f.failed[0][1] and want in g.comments[0][1]


def test_a_gate_wait_holds_and_screenshots_go_to_the_worker():
    a = card(5)
    rows = GREEN + [('7a screenshots current', False, 'no image')]
    g, f, out = G(runs={H: {'rs.yml': ok(), 'mna.yml': ok()}}, rows=rows), F(), []
    assert place(g, f, out).run({board.STAGING: [a]}) == []
    assert f.jobs == [(5, ['shots'])] and S.load()['current']['step'] == 'gate'


def test_staging_not_served_yet_holds():
    a = card(5)
    g, f, out = G(runs={H: {'rs.yml': ok(), 'mna.yml': ok()}}), F(lag='ptw.example (00000000)'), []
    assert place(g, f, out).run({board.STAGING: [a]}) == []
    assert S.load()['current']['step'] == 'served'


def test_a_new_head_in_staging_goes_back_to_auto_review():
    S.save({'waiting': {}, 'current': {'pr': 5, 'head': H, 'step': 'gate', 'started': 1}})
    g, f, out = G(), F(), []
    assert place(g, f, out).run({board.STAGING: [card(5, head=H3)]}) == [(5, board.AUTO_REVIEW)]
    assert g.moves == [('I5', board.AUTO_REVIEW)]


def test_dry_run_moves_and_saves_nothing():
    S.note_waiting(5, H)
    g, f, out = G(), F(), []
    S.Place(g, f, dry_run=True, out=out.append).run({board.AUTO_REVIEW: [card(5)]})
    assert g.moves == [] and g.dispatched == [] and S.load()['current'] is None


# -- the MinBot pass and the Auto Review timer --------------------------------------------

def test_a_minbot_pass_waits_in_auto_review_for_the_place(monkeypatch):
    monkeypatch.setattr(A.Advance, 'full_check', lambda self, n: None)
    from minbotfake import codex_read
    out = []
    adv = A.Advance(g={'move': lambda *a: out.append(('MOVE', a)), 'OPT': {c: c for c in board.COLUMNS}}, out=out.append, minbot=lambda *a: None)
    p = card(7)
    d = codex_read(7, head=H)
    monkeypatch.setattr(A, 'check_runs', lambda head, repo=None: [])
    assert adv.minbot_pass({board.AUTO_REVIEW: [p]}, details={7: d}), adv.why
    assert S.waiting_on(7, H) and not any(x[0] == 'MOVE' for x in out if isinstance(x, tuple))
    assert out[-1] == f"MinBot-pass #7 at {H[:8]}: waits in Auto Review for the Staging place"
    # the next pass does not check it again
    assert not adv.minbot_pass({board.AUTO_REVIEW: [p]}, details={})
    assert 'waits for the Staging place' in adv.why[-1]


def test_the_auto_review_timer_tells_waiting_from_stuck():
    p = {'board': 4, 'repo': A.REPO, 'number': 7, 'head': H, 'since': 0.0, 'title': 't', 'url': 'u'}
    S.note_waiting(7, H)
    assert autosit.waits_for_place(p)
    assert not autosit.waits_for_place(dict(p, head=H2))
    assert not autosit.waits_for_place(dict(p, repo='tangentcode/tangentswarm'))


def test_the_cascade_runs_the_place_in_place_of_the_promote_and_the_fill(monkeypatch):
    from tangentswarm import promoted, slots
    order = []
    monkeypatch.setattr(slots, 'run_queued', lambda out=print, prs=None, dry=False: order.append('queue'))
    c = A.Cascade.__new__(A.Cascade)
    c.out, c.dry, c.prs, c.why, c.g = (lambda line: None), False, {}, [], {'gql': None}
    c.clock = lambda: 0
    monkeypatch.setattr(promoted, 'read_columns', lambda gql, max_age=None: {})
    monkeypatch.setattr(A.Cascade, 'columns', lambda self: ({}, {}))
    for name in ('promote', 'unblock', 'stall', 'auto_review', 'park', 'flush', 'signal'):
        monkeypatch.setattr(A.Cascade, name, lambda self, *a, _n=name: order.append(_n) or True)
    monkeypatch.setattr(A.Cascade, 'fill', lambda self: order.append('fill') or {})
    monkeypatch.setattr(A.Cascade, 'place', lambda self: order.append('place') or {})
    assert c._run(0) == 0
    assert order == ['place', 'auto_review', 'park', 'queue', 'flush', 'signal']


def test_a_card_with_no_branch_gets_its_branch_from_github():
    """Codex on PR #235: board cards have no branch; the dispatch never gets an empty ref."""
    p = dict(card(5), branch='')
    g, f, out = G(), F(), []
    g['place_branch'] = lambda q: 'only-one-pull-request'
    place(g, f, out).run({board.STAGING: [p]})
    assert g.dispatched == [('only-one-pull-request', ['rs.yml', 'mna.yml'])]


def test_a_dispatch_that_keeps_failing_frees_the_place():
    """Codex on PR #235: no branch (or a gh error) holds, then fails after START_LATE."""
    p = dict(card(5), branch='')
    g, f, out = G(), F(), []
    g['place_branch'] = lambda q: ''
    assert place(g, f, out, now=100).run({board.STAGING: [p]}) == []
    assert g.dispatched == [] and S.load()['current']['dispatch_failed'] == 100
    assert place(g, f, out, now=100 + S.START_LATE).run({board.STAGING: [p]}) == []
    assert place(g, f, out, now=101 + S.START_LATE).run({board.STAGING: [p]}) == [(5, board.IN_PROGRESS)]
    assert 'could not start' in f.failed[0][1]
    # a gh error on a known branch: the same rule
    g2 = G()
    g2['place_dispatch'] = lambda repo, branch, wfs: ['rs.yml: HTTP 422']
    S.save({'waiting': {}, 'current': None})
    assert place(g2, f, out, now=0).run({board.STAGING: [card(6)]}) == []
    assert place(g2, f, out, now=S.START_LATE + 1).run({board.STAGING: [card(6)]}) == [(6, board.IN_PROGRESS)]


def test_status_text_in_the_body_holds_a_passing_gate_and_goes_to_the_worker():
    """Codex on PR #235 (tangentswarm #130): no move while the body says where the PR stands;
    the status job and the screenshot job go to the worker in one relay, and never time out."""
    a = card(5)
    g, f, out = G(runs={H: {'rs.yml': ok(), 'mna.yml': ok()}}), F(status='says staging serves abc'), []
    assert place(g, f, out).run({board.STAGING: [a]}) == []
    assert f.jobs == [(5, ['status'])] and g.moves == []
    rows = GREEN + [('7a screenshots current', False, 'no image')]
    g = G(runs={H: {'rs.yml': ok(), 'mna.yml': ok()}}, rows=rows)
    f = F(status='says staging serves abc')
    S.save({'waiting': {}, 'current': {'pr': 5, 'head': H, 'step': 'gate', 'started': 0, 'gate_at': 0}})
    assert place(g, f, out, now=10 ** 7).run({board.STAGING: [a]}) == []
    assert f.jobs == [(5, ['shots', 'status'])] and f.failed == []
