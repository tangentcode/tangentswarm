"""tangentswarm #568: the state matrix of the cascade's Auto Review read (Advance.ar_details).

Each cascade pass read every Auto Review PR again (14-16 GraphQL points each). Now a kept read
(prcache) is used while no webhook delivery of the PR or its repo came, the card's head is the
kept head, and the step would do nothing with it; a kept read that would make the step act is
read again first (AGENTS.md class 1)."""
import pytest

from tangentswarm import advance as A, board, prcache
from tangentswarm import flow, promoted
from test_advance import Gate, H, cascade_ar, codex_pr, head_thread


@pytest.fixture
def ar7(monkeypatch):
    """One Auto Review PR (#7 at H), read with promoted.read_columns (as test_advance's ar7)."""
    cols = {board.HUMAN_REVIEW: [1, 2], board.STAGING: [],
            board.AUTO_REVIEW: [dict(number=7, head=H, item='I7')]}
    monkeypatch.setattr(promoted, 'read_columns', lambda gql, ft_state=None: cols)
    monkeypatch.setattr(flow, 'load_pull', lambda: None)
    return cols

PR_EVENT = ('pull_request', {'repository': {'full_name': A.REPO}, 'number': 7, 'pull_request': {'number': 7}})
PUSH = ('push', {'repository': {'full_name': A.REPO}})
CHECK = ('check_run', {'repository': {'full_name': A.REPO}, 'check_run': {'head_sha': H, 'pull_requests': [{'number': 7}]}})


@pytest.mark.parametrize('event, new_head, acts, reread', [
    (None, False, False, False),       # nothing changed: the kept read, no GitHub read
    (PR_EVENT, False, False, True),    # a push, review, label or edit of the PR: read again
    (PUSH, False, False, True),        # a push to the repo (main moved: mergeable): read again
    (CHECK, False, False, False),      # a check run: the Codex read holds no check state
    (None, True, False, True),         # the card shows another head: read again
    (None, False, True, True),         # the kept read would act (an open Codex thread): read again
])
def test_auto_review_read_matrix(ar7, event, new_head, acts, reread):
    reads = []
    g = Gate(ar7, details={7: codex_pr()})
    real = g['gql']
    g['gql'] = lambda q, **v: reads.append(q) or real(q, **v)
    c, out = cascade_ar(ar7, g)
    c.auto_review(ar7)
    before = len(reads)
    if event:
        prcache.note_event(*event)
    if new_head:
        ar7[board.AUTO_REVIEW][0]['head'] = 'c' * 40
        g.details[7] = codex_pr(head='c' * 40)
    if acts:  # the kept answer says there is an open Codex thread on the head
        p = prcache.path(A.REPO)
        import json
        d = json.loads(p.read_text())
        for r in d['prs']['7']['reads'].values():
            r['node'] = codex_pr(threads=[head_thread()])
        p.write_text(json.dumps(d))
    c.auto_review(ar7)
    assert (len(reads) > before) is reread
