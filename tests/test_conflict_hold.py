"""tangentswarm #157 (platform #591): a PR that conflicts with main never reaches Human Review.

(tangentswarm #381: Flow.stage and the promote fast path are gone with the old fill; the
Merging place moves the cards. The rest stays:)
3. A merge to main rechecks every Human Review PR too (main_pass); a conflicting one goes
   to In Progress with a merge-main relay.
4. The reject relay of a move the swarm made itself carries the swarm's reason (movewhy).
"""
import multiprocessing

import pytest

from tangentswarm import board, mainmerge as M, movewhy, promoted as P
from tangentswarm import webhook as W

H5, H6, H7 = '5' * 40, '6' * 40, '7' * 40
MAIN = 'm' * 40
HR, ST, RD, IP = board.HUMAN_REVIEW, board.STAGING, board.READY, board.IN_PROGRESS
LOG = ("2026-11-19T12:01:49-05:00\tapply\t#5\t55555555\tPASS\tfail=-\tcaller=x\n"
       "2026-11-19T12:01:49-05:00\tapply\t#6\t66666666\tPASS\tfail=-\tcaller=x\n")


# -- the daemon --------------------------------------------------------------------------------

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


def cols(*extra):
    return {ST: [dict(number=5, head=H5, item='I5')], **dict(extra)}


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

    def author_read(self, n):
        """The GitHub read only: the real comments_since_head runs on it (tangentswarm #862: a
        fake of that method missed a new argument, and the reject relayed nothing)."""
        return {'headRefOid': self.head,
                'commits': {'nodes': [{'commit': {'committedDate': '2026-11-19T17:00:00Z'}}]},
                'comments': {'nodes': [{'author': {'__typename': 'User', 'login': W.MICHAL}, 'body': b,
                                        'createdAt': '2026-11-19T17:10:00Z'} for b in self.said]}}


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
    assert ex.errors == []
    (text,) = relayed(ex)
    assert 'conflicts with main' in text and 'no comment' not in text and 'Michal sent it back' not in text


@pytest.mark.parametrize('head, said, want', [(H7, (), '(no comment: see the PR)'),
                                              (H6, ('Fix the header.',), 'Fix the header.')])
def test_michals_comment_or_a_new_head_never_takes_the_swarms_reason(head, said, want):
    movewhy.note(W.Executor(g={}).repo, 6, H6, 'conflicts with main')
    ex = Ex(head=head, said=said)
    W.handle('projects_v2_item', reject_move(), ex=ex)
    assert ex.errors == []
    (text,) = relayed(ex)
    assert 'Michal sent it back from Human Review' in text and want in text and 'conflicts with main' not in text
