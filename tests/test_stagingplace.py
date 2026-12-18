"""tangentswarm #211: the Staging place holds zero or one PR; one at a time on the AI path."""
import pytest

from tangentswarm import advance as A
from tangentswarm import autosit, board, moves
from tangentswarm import stagingplace as S

H, H2, H3 = 'a' * 40, 'b' * 40, 'c' * 40
GREEN = [('1 not draft', True, 'ready'), ('2 mergeable onto main', True, 'clean'),
         ('4 MinBot pass on head', True, 'pass'), ('5 CI green (Linux)', True, 'green')]


@pytest.fixture(autouse=True)
def tests_set(monkeypatch):
    """The place always runs (tangentswarm #381: no flag); these tests name two workflows."""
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

    def prestage(self, scratch, p, peers):
        self.merged.append((p['number'], p['head'], peers))
        return ('W' * 40, None) if self.merge_ok else (None, 'conflict in web/x.ts')

    def unserved(self, d):
        self.served_asks = getattr(self, 'served_asks', []) + [d]
        return self.lag

    def fail(self, p, reason, relay=None, text=None):
        self.failed.append((p['number'], reason))
        self.did.append(f"#{p['number']} -> In Progress: {reason}")
        return True

    def worker_jobs(self, n, head, jobs, p=None, again=False):
        self.jobs.append((n, [k for k, _ in jobs]))
        self.again = getattr(self, 'again', []) + [again]

    def body_alert(self, n, head, age, why, worker=None):
        self.alerts = getattr(self, 'alerts', []) + [(n, age)]
        self.worker = worker


def ok(conclusion='success', job=''):
    return {'status': 'completed', 'conclusion': conclusion, 'id': 9, 'job': job}


def place(g, f, out, now=1000):
    g.setdefault('place_prestage', f.prestage)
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


def wait_at(*pairs):
    """{str(n): {head, since}} from (card, since) pairs; since None: no since field."""
    return {str(c['number']): {'head': c['head'], **({} if t is None else {'since': t})} for c, t in pairs}


def test_admit_is_first_come_first_served_not_lowest_number():
    # tangentswarm #673: #8 passed its MinBot check before #3 and #5
    a, b, c = card(3), card(5), card(8, due='2026-12-20', milestone='M')
    p, _ = S.admit({board.AUTO_REVIEW: [a, b, c]}, wait_at((a, 300), (b, 200), (c, 100)))
    assert p['number'] == 8
    p, _ = S.admit({board.AUTO_REVIEW: [a, b]}, wait_at((a, 300), (b, 200)))
    assert p['number'] == 5


def test_admit_takes_a_fast_track_pr_first():
    a, b = card(3), card(12, labels=['fast-track'])
    p, _ = S.admit({board.AUTO_REVIEW: [a, b]}, wait_at((a, 100), (b, 900)))
    assert p['number'] == 12
    p, _ = S.admit({board.AUTO_REVIEW: [a, b]}, wait_at((a, 100), (b, 900)), active=0)
    assert p['number'] == 12
    a = card(3)
    p, _ = S.admit({board.AUTO_REVIEW: [a, card(12)]}, wait_at((a, 900), (card(12), 100)), active=3)
    assert p['number'] == 3  # the active fast-track ticket
    f, g = card(20, labels=['fast-track']), card(21, labels=['fast-track'])
    p, _ = S.admit({board.AUTO_REVIEW: [f, g]}, wait_at((f, 500), (g, 400)))
    assert p['number'] == 21  # first come first served among fast-track PRs too


def test_admit_ties_and_a_missing_since_go_by_number():
    a, b, c = card(9), card(4), card(2)
    p, _ = S.admit({board.AUTO_REVIEW: [a, b]}, wait_at((a, 100), (b, 100)))
    assert p['number'] == 4
    p, _ = S.admit({board.AUTO_REVIEW: [a, c]}, wait_at((a, 100), (c, None)))
    assert p['number'] == 9  # a record with no since goes after one that has it
    p, _ = S.admit({board.AUTO_REVIEW: [a, c]}, {'9': {'head': H, 'since': 'x'}, '2': {'head': H}})
    assert p['number'] == 2  # no valid since on either: lowest number


def test_a_reworked_pr_goes_to_the_back():
    S.note_waiting(3, H, now=100)
    S.note_waiting(7, H, now=200)
    S.note_waiting(3, H, now=300)  # the same head again: the record keeps its place
    a, b = card(3), card(7)
    p, _ = S.admit({board.AUTO_REVIEW: [a, b]}, S.load()['waiting'])
    assert p['number'] == 3
    # #3 gets a new head (rework) and passes the MinBot check again: the back of the line
    S.note_waiting(3, H2, now=400)
    a = card(3, head=H2)
    p, _ = S.admit({board.AUTO_REVIEW: [a, b]}, S.load()['waiting'])
    assert p['number'] == 7


def test_a_pr_that_left_auto_review_waits_again_at_the_back():
    S.note_waiting(3, H, now=100)
    S.note_waiting(7, H, now=200)
    a, b, r = card(3), card(7), card(40)
    # #3 goes back to In Progress for rework; #40 in Ready holds the place, so nothing enters
    g, f, out = G(), F(), []
    assert place(g, f, out).run({board.IN_PROGRESS: [a], board.AUTO_REVIEW: [b], board.READY: [r]}) == []
    assert '3' not in S.load()['waiting']
    S.note_waiting(3, H, now=300)  # back in Auto Review, the MinBot check passes again
    p, _ = S.admit({board.AUTO_REVIEW: [a, b]}, S.load()['waiting'])
    assert p['number'] == 7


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
    assert g.moves[-1] == ('I5', board.READY) and f.merged == [(5, H, [])]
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
    monkeypatch.setattr(A.Advance, 'full_check', lambda self, n, place=False: None)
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


def test_the_cascade_runs_the_place_and_no_promote_or_fill(monkeypatch):
    from tangentswarm import promoted, slots
    order = []
    monkeypatch.setattr(slots, 'run_queued', lambda out=print, prs=None, dry=False: order.append('queue'))
    c = A.Cascade.__new__(A.Cascade)
    c.out, c.dry, c.prs, c.why, c.g = (lambda line: None), False, {}, [], {'gql': None}
    c.clock = lambda: 0
    monkeypatch.setattr(promoted, 'read_columns', lambda gql, max_age=None: {})
    monkeypatch.setattr(A.Cascade, 'columns', lambda self: ({}, {}))
    for name in ('copy_fast_track', 'auto_review', 'park', 'sweep', 'flush', 'signal'):
        monkeypatch.setattr(A.Cascade, name, lambda self, *a, _n=name: order.append(_n) or True)
    monkeypatch.setattr(A.Cascade, 'place', lambda self: order.append('place') or {})
    assert c._run(0) == 0
    assert order == ['place', 'copy_fast_track', 'auto_review', 'park', 'queue', 'sweep', 'flush', 'signal']
    assert not any(hasattr(A.Cascade, name) for name in ('promote', 'fill', 'unblock', 'stall', 'pull'))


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
    g['place_rest_pr'] = lambda repo, n: {}  # tangentswarm #520: the REST read finds no branch either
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


def test_pre_staging_holds_human_review_and_ready_in_pick_order():
    """Codex on PR #235: the deploy gets the Human Review and Ready heads, not old work."""
    a = card(5)
    g, f, out = G(runs={H: {'rs.yml': ok(), 'mna.yml': ok()}}), F(), []
    hr = [card(9, head=H2, labels=['human-review']), card(4, head=H3, labels=['human-review'])]
    cols = {board.HUMAN_REVIEW: hr, board.READY: [card(2, head='d' * 40, labels=['human-review'])],
            board.STAGING: [a]}
    place(g, f, out).run(cols)
    assert f.merged == [(5, H, [(4, H3), (9, H2), (2, 'd' * 40)])]


def test_a_push_seen_only_by_the_fresh_read_goes_back_to_auto_review():
    """Codex on PR #235: the gate never judges a head the place did not test and deploy."""
    a = card(5)
    g, f, out = G(runs={H: {'rs.yml': ok(), 'mna.yml': ok()}}), F(), []
    fetch = g['fetch']
    g['fetch'] = lambda n, refresh=False: dict(fetch(n), headRefOid=H3) if refresh else fetch(n)
    assert place(g, f, out).run({board.STAGING: [a]}) == [(5, board.AUTO_REVIEW)]
    assert g.moves == [('I5', board.AUTO_REVIEW)] and g.logged == []


# -- the pre-staging tree, in a real local git repo ---------------------------------------

def git(cwd, *a):
    import subprocess
    return subprocess.run(['git', *a], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


class Repo:
    def __init__(self, path):
        self.dir, self.main = str(path / '.git'), 'main'

    def ensure_main(self):
        pass

    def ensure(self, *revs):
        pass


@pytest.fixture
def repo(tmp_path):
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
    return w, Repo(w), heads


def files(w, commit):
    return set(git(w, 'ls-tree', '--name-only', '-r', commit).split())


def test_build_tree_starts_from_main_and_drops_a_sent_back_pr(repo):
    w, r, h = repo
    tree, skipped, why = S.build_tree(r, h['main'], [(1, h['hr']), (2, h['x'])], 5, h['z'])
    assert why is None and skipped == []
    assert files(w, tree) == {'a.txt', 'b.txt', 'c.txt'}  # no bad.txt: the sent-back PR is gone
    tree, skipped, why = S.build_tree(r, h['main'], [(2, h['x']), (3, h['y'])], 5, h['z'])
    assert skipped == [3] and why is None  # a peer that does not merge is skipped
    tree, skipped, why = S.build_tree(r, h['main'], [(2, h['x'])], 5, h['y'])
    assert tree is None and 'conflict' in why.lower()


def test_prestage_pushes_the_tree_as_a_fast_forward_commit(repo):
    """Flow.work_commit keeps work as a parent (no force push) but takes the new tree only."""
    from tangentswarm import flow
    w, r, h = repo
    f = flow.Flow(dry_run=True, out=lambda line: None, g={})
    f.fetch_work = lambda scratch: h['bad']  # old work holds the sent-back PR
    g = {'origin_url': lambda: 'unused', 'ScratchRepo': None}
    pl = S.Place(g, f, dry_run=True, out=lambda line: None)
    merged, why = pl.prestage(r, card(5, head=h['z']), [(1, h['hr'])])
    assert why is None and files(w, merged) == {'a.txt', 'b.txt', 'c.txt'}
    assert git(w, 'log', '-1', '--format=%P', merged).split() == [h['bad'], h['z']]
    merged, why = pl.prestage(r, card(5, head=h['y']), [(2, h['x'])])
    assert merged is None and 'conflicts with main' in why


# -- the daemon keeps scheduling passes (Codex on PR #235) --------------------------------

def test_the_daemon_runs_the_cascade_again_while_the_place_holds_or_a_pr_waits():
    from tangentswarm import promoted as P
    p = P.Promoter(g={}, dry_run=False)
    hr = {board.HUMAN_REVIEW: [{'number': 1}]}
    assert p.cascade_due(hr, False, now=0) is None  # the place is empty and nothing waits
    S.note_waiting(6, H2)
    assert p.cascade_due(hr, False, now=S.EVERY) == '#6 wait(s) for the Staging place'
    S.save({'waiting': {}, 'current': {'pr': 5, 'head': H, 'step': 'served'}})
    p.queue_cascade('x', now=100)
    assert p.cascade_due(hr, False, now=100 + S.EVERY - 1) is None  # not before EVERY
    assert p.cascade_due(hr, False, now=100 + S.EVERY) == 'the Staging place holds #5 (step served)'


def test_a_staging_deploy_queues_the_cascade_for_the_pr_in_the_place(monkeypatch):
    from tangentswarm import promoted as P
    sites = {'work': 'a' * 40}
    p = P.Promoter(g={'served_all': lambda: [(k, f'{k}.example', v, None) for k, v in sites.items()]})
    assert p.deploy_due() is None  # the place is empty
    S.save({'waiting': {}, 'current': {'pr': 5, 'head': H, 'step': 'served'}})
    assert p.deploy_due() is None  # the same .deploy-sha as last time
    sites['work'] = 'b' * 40
    assert p.deploy_due() == ('a staging .deploy-sha changed (work bbbbbbbb) with pulls in flight '
                              '(#5 in the Staging place)')


def test_the_served_check_gets_the_deploy_time():
    """Codex on PR #235: advance.lagging accepts an older build that holds the head only after
    DEPLOY_FALLBACK s from 'started'; the place passes its deploy time, never 0."""
    a = card(5)
    g, f, out = G(runs={H: {'rs.yml': ok(), 'mna.yml': ok()}}), F(lag='ptw.example (00000000)'), []
    place(g, f, out, now=5000).run({board.STAGING: [a]})
    assert f.served_asks[-1] == {'pr': 5, 'head': H, 'work': 'W' * 40, 'started': 5000}


def test_lagging_holds_an_older_build_that_holds_the_head_inside_the_grace_period():
    """The rule the deploy time feeds: a fresh deploy waits for its exact work commit."""
    g = {'served_all': lambda: [('ptw', 'ptw.example', 'O' * 40, None)], 'contains': lambda head, sha: True}
    d = {'pr': 5, 'head': H, 'work': 'W' * 40}
    assert A.lagging(g, dict(d, started=1000), now=lambda: 1000 + A.DEPLOY_FALLBACK - 1, priority=None)
    assert A.lagging(g, dict(d, started=1000), now=lambda: 1000 + A.DEPLOY_FALLBACK + 1, priority=None) == []
    assert A.lagging(g, d, now=lambda: 1000, priority=None) == []  # no 'started': accepted at once


# -- only the place moves a card out of Staging (Codex on PR #235) ------------------------

def _edited(monkeypatch, col):
    from tangentswarm import webhook as W
    queued, cascades = [], []
    ex = W.Executor(g={}, dry=False, enqueue=lambda argv, by='': queued.append(argv))
    monkeypatch.setattr(ex, 'card', lambda n: ('I5', col))
    monkeypatch.setattr(ex, 'cascade', lambda why: cascades.append(why))
    ex.do_edited(W.Action('edited', 5, 'PR body edited'))
    return queued, cascades


def test_a_body_edit_in_staging_runs_the_place_not_hr_gate(monkeypatch):
    queued, cascades = _edited(monkeypatch, board.STAGING)
    assert queued == [] and cascades == ['PR body edited']


def test_a_body_edit_in_another_column_still_queues_the_cascade(monkeypatch):
    queued, cascades = _edited(monkeypatch, board.AUTO_REVIEW)
    assert queued == [] and cascades == ['PR body edited']


def test_the_flow_step_does_nothing(monkeypatch):
    """No pull, no hr-gate --apply on a pulled PR, no promote (tangentswarm #381: the old fill
    is gone; swarm-flow step only says so)."""
    from tangentswarm import flow
    out = []
    f = flow.Flow(dry_run=False, out=out.append, g={})
    monkeypatch.setattr(flow.Flow, 'columns', lambda self: (_ for _ in ()).throw(AssertionError('read the board')))
    assert f.step() == 0 and 'no hr-gate --apply' in out[0]


def test_the_place_uses_the_one_label_rule_and_names_the_source_column():
    for c in (card(1, labels=['Human-Review ']), card(1, labels=[{'name': 'human-review'}]), card(1)):
        assert S.destination(c) == board.after_staging(c) and S.tagged(c) == board.item_human_review(c)
    import inspect
    assert 'frm=frm' in inspect.getsource(S.Place._move)



# -- every wait that never times out has a worker job (Codex on PR #235) ------------------

@pytest.mark.parametrize('row', __import__('tangentswarm.flow', fromlist=['x']).WORKER_JOB_ROWS)
def test_each_worker_job_row_gets_a_job_for_the_worker(row):
    """A WORKER_JOB_ROWS wait is exempt from the timeout, so it must reach the worker: else
    the PR holds the place for ever. One shared list for Flow.advance and the place."""
    from tangentswarm import flow
    jobs = flow.worker_job_list(5, [f"{row}something is missing"], status_job='fix the status text')
    assert len(jobs) == 1 and jobs[0][1]


def test_the_worker_job_list_has_one_relay_for_every_open_job():
    from tangentswarm import flow
    why = ['7a screenshots current: no image', '7b PR body template: no Steps', 'body: says staging serves x',
           '5 CI green: running']
    assert [k for k, _ in flow.worker_job_list(5, why, 'fix it')] == ['shots', 'body', 'status']
    assert flow.worker_job_list(5, ['5 CI green: running']) == []
    assert flow.worker_job_list(5, ['7b PR body template: no Steps'], status_job=None)[0][0] == 'body'


def test_a_body_template_wait_goes_to_the_worker_never_times_out_and_alerts():
    a = card(5)
    rows = GREEN + [('7b PR body template', False, "missing '## Steps to reproduce'")]
    g = G(runs={H: {'rs.yml': ok(), 'mna.yml': ok()}}, rows=rows)
    f, out = F(), []
    assert place(g, f, out).run({board.STAGING: [a]}) == []
    assert f.jobs == [(5, ['body'])] and not getattr(f, 'alerts', [])
    from tangentswarm import flow
    S.save({'waiting': {}, 'current': {'pr': 5, 'head': H, 'step': 'gate', 'started': 0, 'gate_at': 0}})
    assert place(g, f, out, now=10 ** 7).run({board.STAGING: [a]}) == []  # no timeout: it waits
    assert f.failed == [] and f.alerts == [(5, 10 ** 7)] and 10 ** 7 >= flow.BODY_ALERT_AFTER



# -- the place pushes staging through Flow.push_work (Codex on PR #235, #209) -------------

def test_prestage_pushes_through_the_one_push_to_work(repo):
    """With pre-staging on, Flow.push_work pushes only a tree that passed the smoke test."""
    from tangentswarm import flow
    w, r, h = repo
    f = flow.Flow(dry_run=False, out=lambda line: None, g={})
    f.fetch_work = lambda scratch: h['main']
    pushes = []
    f.push_refused = 'work NOT pushed: the pre-staging smoke test failed on x: page / 500'
    f.push_work = lambda scratch, sha, what: pushes.append((sha, what)) and False
    pl = S.Place({}, f, out=lambda line: None)
    merged, why = pl.prestage(r, card(5, head=h['z']), [])
    assert merged is None and why.startswith(S.HOLD) and 'smoke test failed' in why
    assert len(pushes) == 1 and pushes[0][1] == '#5'
    f.push_work = lambda scratch, sha, what: pushes.append((sha, what)) or True
    merged, why = pl.prestage(r, card(5, head=h['z']), [])
    assert why is None and pushes[-1][0] == merged


def test_a_refused_push_holds_the_place_then_times_out():
    a = card(5)
    g, f, out = G(runs={H: {'rs.yml': ok(), 'mna.yml': ok()}}), F(), []
    g['place_prestage'] = lambda scratch, p, peers: (None, S.HOLD + 'the pre-staging smoke test did not run')
    assert place(g, f, out, now=100).run({board.STAGING: [a]}) == []
    assert f.failed == [] and S.load()['current']['step'] == 'deploy'
    assert place(g, f, out, now=100 + S.TIMEOUT).run({board.STAGING: [a]}) == []
    assert place(g, f, out, now=101 + S.TIMEOUT).run({board.STAGING: [a]}) == [(5, board.IN_PROGRESS)]
    assert 'could not take' in f.failed[0][1]
