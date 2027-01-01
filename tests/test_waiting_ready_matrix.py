"""tangentswarm #878: the worker of #876 marked its PR ready while its card waited in Needs Input,
which undid the swarm's draft. The webhook makes such a PR a draft again at once, and the worker
texts forbid the step. Fakes only: no network."""
import pytest

from tangentswarm import board, draftq, gatechecks, gqlmeter, launches, tslaunch, webhook as W, worker_mcp
from test_sweep_gone import Fake as GoneFake, HEAD, bounce, card, record, requeue

PLATFORM = 'tangentcode/platform'
TS = 'tangentcode/tangentswarm'
METH = 'tangentcode/methodology'
HELD = (board.NEEDS_INPUT, board.BLOCKED)


class World:
    """One PR and its card. on_draft: called after the PR becomes a draft (an interleaving)."""

    def __init__(self, monkeypatch, repo=TS, n=876, col=board.NEEDS_INPUT, draft=False, state='OPEN', seen=None):
        self.repo, self.n, self.col, self.draft, self.state = repo, n, col, draft, state
        self.seen = seen or col  # the column that the first card read (or the board cache) shows
        self.calls, self.drafted, self.reads, self.on_draft = [], [], [], None
        self.draft_ok = self.ready_ok = True
        self.b = board.for_repo(repo)
        monkeypatch.setattr(board, 'make_draft', self.make_draft)
        self.ex = W.Executor(g={'gql': self.gql}, sh=self.sh)
        self.ex.card = lambda n: ('I1', self.seen)

    def gql(self, q, **v):
        assert q == board.PR_CARD_Q
        self.reads.append((f"{v['owner']}/{v['name']}", v['n']))
        return {'repository': {'pullRequest': {
            'state': self.state, 'isDraft': self.draft, 'headRefOid': HEAD, 'projectItems': {'nodes': [
                {'id': 'I1', 'project': {'id': self.b.id}, 'fieldValueByName': {
                    'name': self.col, 'optionId': self.b.option[self.col]}}]}}}}

    def make_draft(self, n, repo, sh=None):
        self.drafted.append((n, repo))
        if self.draft_ok:
            self.draft = True
        if self.on_draft:
            self.on_draft()
        return self.draft_ok

    def sh(self, argv):
        self.calls.append(argv)
        if argv[:3] == ['gh', 'pr', 'ready']:
            if not self.ready_ok:
                raise RuntimeError('HTTP 502')
            self.draft = False
        return ''

    def deliver(self, action='ready_for_review'):
        p = {'action': action, 'repository': {'full_name': self.repo},
             'pull_request': {'number': self.n, 'draft': False, 'base': {'ref': 'main'}, 'head': {'sha': HEAD}}}
        acts = [a for a in W.classify('pull_request', p, poke=False) if a.kind == 'handoff']
        assert len(acts) == 1
        self.ex.run(acts[0])
        assert self.ex.errors == []


@pytest.mark.parametrize('repo', [PLATFORM, TS, METH])
@pytest.mark.parametrize('col', HELD)
@pytest.mark.parametrize('action', ['ready_for_review', 'synchronize'])
def test_a_ready_pr_in_a_waiting_column_becomes_a_draft_again(monkeypatch, repo, col, action):
    """Class 4 too: the read and the draft name the PR's own repo."""
    w = World(monkeypatch, repo=repo, col=col)
    w.deliver(action)
    assert w.drafted == [(876, repo)] and w.draft and w.col == col
    assert w.calls == [] and set(w.reads) == {(repo, 876)}  # no move, no Codex ask, no ready


@pytest.mark.parametrize('col', [board.DONE, board.CANCELED])
def test_a_finished_card_is_left_alone(monkeypatch, col):
    w = World(monkeypatch, col=col)
    w.deliver()
    assert w.drafted == [] and w.calls == [] and w.reads == []


@pytest.mark.parametrize('kw, said', [
    (dict(draft=True), 'a draft already'), (dict(state='CLOSED'), 'not open'), (dict(state='MERGED'), 'not open'),
    (dict(col=board.AUTO_REVIEW, seen=board.NEEDS_INPUT), 'is in Auto Review now'),
    (dict(col=board.IN_PROGRESS, seen=board.NEEDS_INPUT), 'is in In Progress now')])
def test_a_late_event_changes_nothing(monkeypatch, kw, said):
    """Class 1 and 5: the PR or its card changed since the event, or since the cached board."""
    w = World(monkeypatch, **kw)
    w.deliver()
    assert w.drafted == [] and w.calls == [] and said in w.ex.done[-1]


def test_the_same_event_twice_drafts_once(monkeypatch):
    w = World(monkeypatch)
    w.deliver()
    w.deliver()
    assert w.drafted == [(876, TS)]


def test_a_dry_run_changes_nothing(monkeypatch):
    w = World(monkeypatch)
    w.ex.dry = True
    w.deliver()
    assert w.drafted == [] and w.calls == [] and 'would convert' in w.ex.done[-1]


def test_a_failed_conversion_is_not_told_as_done(monkeypatch):
    """Class 3."""
    w = World(monkeypatch)
    w.draft_ok = False
    w.deliver()
    assert w.calls == [] and 'the draft conversion failed' in w.ex.done[-1]
    assert not any('a draft again' in x for x in w.ex.done)


@pytest.mark.parametrize('to, ready', [(board.AUTO_REVIEW, True), (board.IN_PROGRESS, False)])
def test_a_card_that_moves_during_the_conversion(monkeypatch, to, ready):
    """Class 1: an answer and a handoff came while gh converted the PR. A ready column gets its PR
    ready again; In Progress holds drafts."""
    w = World(monkeypatch)
    w.on_draft = lambda: setattr(w, 'col', to)
    w.deliver()
    assert w.draft is not ready
    assert w.calls == ([['gh', 'pr', 'ready', '876', '-R', TS]] if ready else [])


def test_a_failed_ready_restore_is_kept_for_the_daemon(monkeypatch, tmp_path):
    """Class 6: the draft in Auto Review is not left behind; swarm-promoted tries it again."""
    monkeypatch.setattr(draftq, 'PENDING', tmp_path / 'draft-pending.json')
    w = World(monkeypatch)
    w.on_draft = lambda: setattr(w, 'col', board.AUTO_REVIEW)
    w.ready_ok = False
    w.deliver()
    assert draftq.load()[f'{TS}#876']['action'] == 'ready'


@pytest.mark.parametrize('drafted', [True, False])
def test_the_requeue_of_a_needs_input_draft_survives_the_webhook(drafted):
    """sweep.requeue_gone marks a Needs Input PR ready, then moves it. The webhook may make it a
    draft between the two steps: the PR must not stay a draft in Auto Review."""
    record()
    bounce()

    class F(GoneFake):
        def reread(self, c):
            if self.moved:
                return dict(state='OPEN', draft=drafted, head=c['head'], item='I1', col=board.AUTO_REVIEW)
            return super().reread(c)
    f = F()
    done, _, _ = requeue([card(col=board.NEEDS_INPUT)], f)
    assert done == [f'{PLATFORM}#1179'] and f.drafted == []
    assert f.readied == [(PLATFORM, 1179)] * (2 if drafted else 1)


# -- Codex on PR #879: a failed read after the conversion or the move is tried again -------------

def retry(card_now, ready=None):
    """One due pass of swarm-promoted: (outcomes, the PRs marked ready)."""
    made = []
    late = max(e['due'] for e in draftq.load().values()) + 1
    got = draftq.retry_due(lambda r, n: card_now, lambda r, n: pytest.fail('no conversion'), now=lambda: late,
                           out=lambda line: None, ready=lambda r, n: made.append((r, n)))
    return got, made


def pr_now(col, draft=True):
    return dict(state='OPEN', draft=draft, head=HEAD, item='I1', col=col)


@pytest.mark.parametrize('move_ok', [True, False])
@pytest.mark.parametrize('now, made', [(pr_now(board.AUTO_REVIEW), 1), (pr_now(board.AUTO_REVIEW, draft=False), 0),
                                       (pr_now(board.NEEDS_INPUT), 0)])
def test_a_failed_read_after_the_requeue_move_is_tried_again(move_ok, now, made):
    """Also when the move raised: it may have reached GitHub."""
    record()
    bounce()

    class F(GoneFake):
        def reread(self, c):
            if self.moved:
                raise RuntimeError('read: timeout')
            return super().reread(c)
    requeue([card(col=board.NEEDS_INPUT)], F(move_ok=move_ok))
    assert draftq.load()[f'{PLATFORM}#1179']['action'] == 'ready'
    assert retry(now)[1] == [(PLATFORM, 1179)] * made
    assert draftq.load() == {}


def test_a_failed_read_after_the_webhook_conversion_is_tried_again(monkeypatch):
    w = World(monkeypatch)

    def broken(q, **v):
        raise RuntimeError('read: timeout')
    w.on_draft = lambda: w.ex._g.update(gql=broken)
    w.deliver()
    assert retry(pr_now(board.AUTO_REVIEW)) == ([(f'{TS}#876', 'readied')], [(TS, 876)])


def test_a_failed_read_does_not_replace_a_held_conversion(monkeypatch):
    """The conversion and the read hit the same rate limit: the conversion must still be retried."""
    monkeypatch.setattr(gqlmeter, 'reset_time', lambda *a, **k: 200.0)
    w = World(monkeypatch)
    w.draft_ok = False

    def broken(q, **v):
        raise RuntimeError('API rate limit exceeded')

    def limited():
        draftq.hold(TS, 876, 100.0)
        w.ex._g.update(gql=broken)
    w.on_draft = limited
    w.deliver()
    assert draftq.load()[f'{TS}#876']['action'] == 'draft'


def test_the_daemon_retry_restores_a_moved_card_when_only_the_labels_failed():
    """make_draft is False but the PR is a draft (board._draft dropped the entry)."""
    draftq.hold(TS, 876, 100.0, now=lambda: 90.0)
    reads, made = [pr_now(board.NEEDS_INPUT, draft=False), pr_now(board.AUTO_REVIEW)], []

    def convert(r, n):
        draftq.drop(r, n, draftq.token(r, n))
        return False
    got = draftq.retry_due(lambda r, n: reads.pop(0), convert, now=lambda: 101.0, out=lambda line: None,
                           ready=lambda r, n: made.append((r, n)))
    assert got == [(f'{TS}#876', 'readied')] and made == [(TS, 876)]


def test_every_worker_text_forbids_the_ready_mark_while_it_waits(tmp_path):
    rule = gatechecks.WAITING_RULE
    assert 'Needs Input' in rule and 'gh pr ready' in rule and '\n' not in rule
    f = tmp_path / 'b.md'
    f.write_text('x')
    assert rule in launches.brief_line(str(f))
    assert rule in tslaunch.brief_text(TS, 878, 't', 'b', 879, '/wt')
    assert 'never mark the PR ready' in ' '.join(worker_mcp.INSTRUCTIONS.split())


def test_every_brief_says_to_record_an_order_on_the_item_that_waits():  # tangentswarm #1052
    assert gatechecks.ORDER_RULE in gatechecks.AFTER_REPORT_RULE and '`Blocked by: owner/repo#N`' in gatechecks.ORDER_RULE
