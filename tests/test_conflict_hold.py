"""tangentswarm #157 (platform #591): a PR that conflicts with main never reaches Human Review.

1. Flow.stage writes no gate pass for a PR head whose pre-merge was its worker's resolution
   on the preview branch (the PR branch lacks it): "needs main merge".
2. The promote fast path (head_check) holds such a head while a PR it was resolved against
   is still on the board, and reads GitHub's mergeability once before each move:
   CONFLICTING or DIRTY refuses, UNKNOWN waits and the next poll retries.
3. A merge to main rechecks every Human Review PR too (main_pass); a conflicting one goes
   to In Progress with a merge-main relay.
4. The reject relay of a move the swarm made itself carries the swarm's reason (movewhy).
"""
import multiprocessing

import pytest

from tangentswarm import board, flow, mainmerge as M, movewhy, promoted as P
from tangentswarm import webhook as W

H5, H6, H7 = '5' * 40, '6' * 40, '7' * 40
MAIN = 'm' * 40
HR, ST, RD, IP = board.HUMAN_REVIEW, board.STAGING, board.READY, board.IN_PROGRESS
LOG = ("2026-11-19T12:01:49-05:00\tapply\t#5\t55555555\tPASS\tfail=-\tcaller=x\n"
       "2026-11-19T12:01:49-05:00\tapply\t#6\t66666666\tPASS\tfail=-\tcaller=x\n")


def resolved(n=5, head=H5, ahead=(6,), seed='f' * 40):
    """A pre-merge record: the worker resolved PR n's conflict with future main on its
    preview branch (seed set), or a mechanical one (seed=None)."""
    rec = dict(head=head, base=' '.join(['m' * 12] + [f'#{k}@{str(k) * 12}' for k in ahead]),
               vbranch=f'b{n}-premerge', tip='c' * 40, status='ready')
    if seed:
        rec['seed'] = seed
    flow.set_premerge(n, rec)
    return rec


# -- 1. Flow.stage ---------------------------------------------------------------------------

def test_resolved_off_branch_names_the_prs_ahead_only_for_a_worker_resolution():
    assert flow.resolved_off_branch(5, H5) is None  # no record
    resolved(ahead=(6, 7))
    assert flow.resolved_off_branch(5, H5) == ('b5-premerge', 'c' * 40, [6, 7])
    assert flow.resolved_off_branch(5, H6) is None  # another head: the record is not for it
    resolved(seed=None)
    assert flow.resolved_off_branch(5, H5) is None  # mechanical: future main + the head


class StageG(dict):
    def __init__(self):
        super().__init__()
        self.moves, self.logs = [], []
        self.update(move=lambda item, col: self.moves.append((item, col)), log=lambda *a: self.logs.append(a))


@pytest.mark.parametrize('seed, passed', [('f' * 40, False), (None, True)])
def test_stage_writes_no_gate_pass_for_a_resolution_the_pr_branch_lacks(seed, passed):
    """platform #591: the pass was for the preview tip, but it was written for the PR head
    4e36b680, and the fast path moved that head on. A mechanical pre-merge still passes."""
    resolved(seed=seed)
    g = StageG()
    f = flow.Flow(dry_run=False, out=lambda line: None, g=g)
    f.stage(dict(pr=5, head=H5), dict(number=5, item='I5'), served=True)
    assert g.moves == [('I5', ST)]
    assert (g.logs == [('apply', 5, '55555555', 'PASS', [])]) is passed
    assert any('needs main merge' in x for x in f.notes) is not passed


# -- 2. the fast path -------------------------------------------------------------------------

class G(dict):
    def __init__(self, tmp_path, merge=None):
        super().__init__()
        (tmp_path / 'hr.log').write_text(LOG)
        self.moves, self.reads = [], []
        merge = merge or {}

        def gql(q, **v):
            self.reads.append(q)
            out = {}
            for n, h in ((5, H5), (6, H6)):
                m = merge.get(n, ('MERGEABLE', 'CLEAN'))
                if isinstance(m, Exception):
                    raise m
                out[f'p{n}'] = dict(number=n, state='OPEN', isDraft=False, headRefOid=h,
                                    mergeable=m[0], mergeStateStatus=m[1])
            return {'repository': out}
        self.update(LOG=str(tmp_path / 'hr.log'), read_queue_file=lambda: [], gql=gql,
                    move=lambda i, c: self.moves.append((i, c)), log=lambda *a: None)


@pytest.fixture(autouse=True)
def to_human_review(monkeypatch):
    monkeypatch.setattr(board, 'item_human_review', lambda item: True)
    monkeypatch.setattr(P.Promoter, '_pair_clean', lambda self, a, b: True)


def cols(*extra):
    return {ST: [dict(number=5, head=H5, item='I5')], **dict(extra)}


@pytest.mark.parametrize('m, s', [('CONFLICTING', 'DIRTY'), ('CONFLICTING', 'UNKNOWN'), ('MERGEABLE', 'DIRTY')])
def test_a_gated_head_that_github_says_conflicts_is_not_moved(tmp_path, m, s):
    """platform #591 timeline: gate pass at 12:01 (main was clean then); #567 merged at
    12:16:22; the fast path ran at 12:16:27. The pass is older than main: the one read
    before the move sees the conflict, and the card stays in Staging."""
    g = G(tmp_path, merge={5: (m, s)})
    p = P.Promoter(g=g)
    assert p.fast_path(cols(), reread=lambda: cols()) == [] and g.moves == []
    (n, h, why), = p.left
    assert (n, h) == (5, H5) and why.startswith('conflicts with main')
    assert p.waited.get((5, H5))  # BACKSTOP: the main recheck sends it to In Progress


@pytest.mark.parametrize('bad', ['UNKNOWN', None, RuntimeError('502')])
def test_unknown_mergeability_or_a_failed_read_waits_and_is_retried_soon(tmp_path, bad):
    g = G(tmp_path, merge={5: bad if isinstance(bad, Exception) else (bad, 'UNKNOWN')})
    p = P.Promoter(g=g)
    assert p.fast_path(cols(), reread=lambda: cols()) == [] and g.moves == []
    assert p.left[0][2].startswith(P.SOON)
    assert (5, H5) not in p.waited and p.promotion_due(cols())  # the next poll tries again
    assert p.regate() == []  # a wait is not a missing gate pass: no hr-gate re-run


def test_a_clean_answer_on_the_next_poll_moves_it(tmp_path):
    """Class 1 and 5: the state changes between two passes (UNKNOWN, then MERGEABLE)."""
    merge = {5: ('UNKNOWN', 'UNKNOWN')}
    g = G(tmp_path, merge=merge)
    p = P.Promoter(g=g)
    assert p.fast_path(cols(), reread=lambda: cols()) == []
    merge[5] = ('MERGEABLE', 'CLEAN')
    assert p.fast_path(cols(), reread=lambda: cols()) == [5] and g.moves == [('I5', HR)]


def test_github_on_another_head_than_the_cache_waits(tmp_path):
    g = G(tmp_path)
    p = P.Promoter(g=g)
    stale = {ST: [dict(number=6, head=H6, item='I6')]}
    g['gql'] = lambda q, **v: {'repository': {'p6': dict(number=6, state='OPEN', headRefOid=H7,
                                                         mergeable='MERGEABLE', mergeStateStatus='CLEAN')}}
    assert p.fast_path(stale, reread=lambda: stale) == [] and g.moves == []
    assert 'GitHub has head 77777777' in p.left[0][2]


def test_a_head_that_lacks_its_resolution_waits_while_the_pr_ahead_is_open(tmp_path):
    """Rule 1 in the fast path: a pass written by hr-gate (or an old pass) for a head whose
    conflict was resolved only on its preview branch does not move it while #6, which it
    conflicts with, is still on the board. It is not re-gated either."""
    resolved(ahead=(6,))
    g = G(tmp_path)
    p = P.Promoter(g=g)
    board_ = cols((HR, [dict(number=6, head=H6, item='I6')]))
    assert p.fast_path(board_, reread=lambda: board_) == [] and g.moves == []
    (n, h, why), = p.left
    assert why.startswith('needs main merge') and '#6' in why and 'b5-premerge' in why
    assert p.regate() == [] and g.reads == []  # no GitHub read for a held head
    gone = cols()  # #6 left the board (merged or sent back): the usual checks decide
    assert p.fast_path(gone, reread=lambda: gone) == [5]


class Scratch:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


# -- 3. a merge to main rechecks Human Review --------------------------------------------------

def test_a_main_move_rechecks_every_human_review_pr_and_the_ones_just_moved(tmp_path, monkeypatch):
    g = G(tmp_path)
    g['ScratchRepo'] = Scratch
    p = P.Promoter(g=g)
    seen = []
    monkeypatch.setattr(M, 'recheck', lambda staging, main, *a, **k: seen.append(
        ([(q['number'], q.get('col')) for q in staging], k.get('repo'))) or [])
    monkeypatch.setattr(P, 'read_details', lambda gql, ns: {})
    lag = {ST: [dict(number=5, head=H5, item='I5')], HR: [dict(number=6, head=H6, item='I6')]}
    p.main_pass(lag, [5], MAIN)  # #5 moved in this pass; the read still shows it in Staging
    assert seen == [([(5, HR), (6, HR)], P.REPO)]
    both = {ST: [dict(number=5, head=H5, item='I5')], HR: [dict(number=5, head=H5, item='I5')]}
    p.main_pass(both, [5], MAIN)
    assert seen[-1][0] == [(5, HR)]  # once, not twice


def test_recheck_sends_a_conflicting_human_review_pr_back_with_its_reason(tmp_path, monkeypatch):
    monkeypatch.setattr(M, 'RELAY_DIR', tmp_path)
    moved, said = [], []
    hr = [dict(number=6, head=H6, item='I6', col=HR)]
    out = M.recheck(hr, MAIN, lambda m, h: False, lambda i, c, n=None: moved.append((i, c)), said.append,
                    details={6: {'headRefName': 'b6'}}, cache_path=tmp_path / 'c.json',
                    send=lambda pr, text: 'sent', repo='o/r')
    assert out == [6] and moved == [('I6', IP)]
    assert 'moved #6 Human Review -> In Progress' in said[-1]
    why = movewhy.reason('o/r', 6, head=H6)
    assert 'Human Review -> In Progress' in why and 'conflicts with main mmmmmmmm' in why and 'b6' in why


def test_a_failed_move_leaves_no_reason(tmp_path, monkeypatch):
    """Class 3: the reason is for a move that happened; a failed move drops it."""
    monkeypatch.setattr(M, 'RELAY_DIR', tmp_path)

    def boom(i, c, n=None):
        raise RuntimeError('board write failed')
    with pytest.raises(RuntimeError):
        M.recheck([dict(number=6, head=H6, item='I6', col=HR)], MAIN, lambda m, h: False, boom, lambda s: None,
                  cache_path=tmp_path / 'c.json', send=lambda pr, text: 'sent', repo='o/r')
    assert movewhy.reason('o/r', 6) is None


# -- 4. the reason store and the reject relay ---------------------------------------------------

def test_reasons_are_keyed_by_repo_and_head_and_expire():
    """Class 4: #6 of two repos do not collide."""
    movewhy.note('o/a', 6, H6, 'why a', now=1000)
    movewhy.note('o/b', 6, H7, 'why b', now=1000)
    assert movewhy.reason('o/a', 6, head=H6, now=1001) == 'why a'
    assert movewhy.reason('o/b', 6, head=H7, now=1001) == 'why b'
    assert movewhy.reason('o/a', 6, head=H7, now=1001) is None  # a new head: the reason is old
    assert movewhy.reason('o/a', 6, now=1000 + movewhy.MAX_AGE + 1) is None
    movewhy.forget('o/a', 6, head=H7)  # another head: kept
    assert movewhy.reason('o/a', 6, now=1001) == 'why a'
    movewhy.forget('o/a', 6)
    assert movewhy.reason('o/a', 6, now=1001) is None and movewhy.reason('o/b', 6, now=1001) == 'why b'


def _writer(path, base):
    movewhy.PATH = path
    for k in range(20):
        movewhy.note('o/r', base + k, 'h', f'w{base + k}')


def test_two_writers_lose_no_reason(tmp_path):
    """Class 2: each write is one locked read-modify-write."""
    path = tmp_path / 'mw.json'
    ctx = multiprocessing.get_context('fork')
    procs = [ctx.Process(target=_writer, args=(path, k * 100)) for k in range(3)]
    for x in procs:
        x.start()
    for x in procs:
        x.join(30)
        assert x.exitcode == 0
    assert all(movewhy.reason('o/r', k * 100 + j, path=path) for k in range(3) for j in range(20))


class Ex(W.Executor):
    def __init__(self, head=H6, said=()):
        self.order, self.said, self.head = [], list(said), head
        super().__init__(g={'project_id': lambda: 'P', 'STATUS_FIELD': 'F', 'gql': lambda q, **v: {}},
                         sh=lambda argv: '', cascade=lambda: 'queued',
                         give=lambda n, text: self.order.append(('relay', n, text)) or (True, 'sent'),
                         wake_post=lambda payload: None, signal_promoted=lambda: 'woken (test)')

    def card(self, n):
        return ('ITEM', IP)

    def pr_of(self, node):
        return 6

    def pr_full(self, n):
        return {'headRefOid': self.head}

    def comments_since_head(self, n, before=None, anyone=False):
        return [{'body': b} for b in self.said]


def reject_move():
    return {'action': 'edited', 'sender': {'login': W.MICHAL},
            'projects_v2_item': {'content_node_id': 'PR_x', 'node_id': 'IX', 'project_node_id': board.PROJECT_ID,
                                 'updated_at': '2026-11-19T17:23:00Z'},
            'changes': {'field_value': {'field_node_id': board.STATUS_FIELD, 'from': {'id': board.OPTION[HR]},
                                        'to': {'id': board.OPTION[IP]}}}}


def relayed(ex):
    return [t for k, n, t in (o for o in ex.order if o[0] == 'relay')]


def test_the_reject_relay_of_the_swarms_own_move_carries_its_reason():
    """platform #591: the worker woke with "(no comment: see the PR)" and went looking for a
    note from Michal. Now the swarm's reason goes with the relay."""
    movewhy.note(W.Executor(g={}).repo, 6, H6, 'the swarm moved it Human Review -> In Progress: conflicts with main')
    ex = Ex()
    W.handle('projects_v2_item', reject_move(), ex=ex)
    (text,) = relayed(ex)
    assert 'conflicts with main' in text and 'no comment' not in text and 'Michal sent it back' not in text


@pytest.mark.parametrize('head, said, want', [(H7, (), '(no comment: see the PR)'),
                                              (H6, ('Fix the header.',), 'Fix the header.')])
def test_michals_comment_or_a_new_head_never_takes_the_swarms_reason(head, said, want):
    movewhy.note(W.Executor(g={}).repo, 6, H6, 'conflicts with main')
    ex = Ex(head=head, said=said)
    W.handle('projects_v2_item', reject_move(), ex=ex)
    (text,) = relayed(ex)
    assert 'Michal sent it back from Human Review' in text and want in text and 'conflicts with main' not in text
