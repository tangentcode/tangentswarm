"""State matrix of the failed-review ask in the Auto Review check (tangentswarm #490, matrix
rule #243).

boardflow.minbot_repo runs on each Auto Review PR of a board without staging. When the PR
stays in Auto Review and Codex's summary of the card's head says the review failed,
boardflow.failed_ask asks Codex again through codexrounds.ask (retry_only, with its retry
limit and backoff). Each row is one reachable cell: the board and repo (Project 6 with
tangentswarm and methodology; Project 4 has staging, so its board pass makes no check), the
Auto Review column (one PR, partly full, full over the board read), the label of the PR
(none, human-review), the summary of the head (failed, running, completed, none), the head
(same as the card, or moved since the board read) and the dry-run switch. The check reads no
feature flag, so there is no flag axis. A head with no summary and no Codex round gets a first
ask (tangentswarm #534): tests/test_first_ask_matrix.py has that cell. Ready is not read by this check, so the PRs at the
head of Ready are not an axis either.
"""
import json
import time

import pytest

from tangentswarm import board, boardflow, codexrounds as CR

from test_boards import B6, TS, gate_cols, pr
from test_webhook import codex_pr

AR = board.AUTO_REVIEW
METH = 'tangentcode/methodology'
B4 = next(b for b in board.BOARDS if b.number == 4)
H = 'h' * 40
CODEX = {'login': 'chatgpt-codex-connector'}


def iso(t):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(t))


def summary(status, head=H):
    st = {'code_review': {'commit_sha': head, 'status': status,
                          'has_any_findings': False if status == 'completed' else None,
                          'has_unresolved_findings': False if status == 'completed' else None}}
    t = time.time() - 3600
    return {'author': CODEX, 'body': f'<!-- codex-review-state:v1 {json.dumps(st)} -->',
            'createdAt': iso(t - 7200), 'updatedAt': iso(t)}


def details(status, head=H):
    d = dict(codex_pr(head), isDraft=False, mergeable='MERGEABLE', body='Closes #1', baseRefName='main',
             headRefName='b', state='OPEN')
    if status == 'completed-findings':
        d['reviewThreads'] = codex_pr(head, findings=True)['reviewThreads']
    if status:
        d['comments'] = {'nodes': [summary('completed' if status == 'completed-findings' else status, head)]}
    return d


def setup(monkeypatch, n, repo, status, head=H, others=0, labels=()):
    card = dict(pr(n, labels=list(labels)), repo=repo)
    rest = [pr(100 + k) for k in range(others)]
    adv, moved = gate_cols(monkeypatch, {AR: [card] + rest}, det={n: details(status, head)})
    asks = []
    monkeypatch.setattr(CR, 'ask', lambda *a, **kw: asks.append((a, kw)) or
                        {'posted': True, 'kind': 'retry', 'why': 'x'})
    monkeypatch.setattr(boardflow, 'back_to_rework', lambda *a, **kw: None)
    return adv, moved, asks


ROWS = [
    # repo, status, head moved, others in Auto Review, labels, dry, asks
    (TS, 'failed', False, 0, (), False, 1),
    (METH, 'failed', False, 0, (), False, 1),
    (TS, 'failed', False, 3, (), False, 1),  # partly full
    (TS, 'failed', False, 30, (), False, 1),  # many cards in Auto Review
    (TS, 'failed', False, 0, ('human-review',), False, 1),
    (TS, 'failed', False, 0, (), True, 1),  # dry: the ask itself is a dry run
    (TS, 'failed', True, 0, (), False, 0),  # the head moved since the board read
    (TS, 'running', False, 0, (), False, 0),
    (METH, 'running', False, 0, (), False, 0),
    (TS, 'completed-findings', False, 0, (), False, 0),
]


@pytest.mark.parametrize('repo,status,moved_head,others,labels,dry,want', ROWS)
def test_the_auto_review_check_asks_again_only_after_a_failed_review(monkeypatch, repo, status, moved_head,
                                                                     others, labels, dry, want):
    adv, moved, asks = setup(monkeypatch, 47, repo, status, head='m' * 40 if moved_head else H,
                             others=others, labels=labels)
    adv.dry = dry
    assert not boardflow.minbot_repo(adv, 47, repo)
    assert moved == [] and len(asks) == want
    if want:
        (n, head, by, d), kw = asks[0]
        assert (n, head, kw['repo'], kw['retry_only'], kw['dry']) == (47, H, repo, True, dry)
        assert any('failed' in line for line in adv.lines)


def test_a_clean_pr_passes_and_gets_no_ask(monkeypatch):
    adv, moved, asks = setup(monkeypatch, 47, TS, 'completed')
    assert boardflow.minbot_repo(adv, 47, TS) and asks == [] and moved == [('I47', AR, board.READY)]


def test_the_board_pass_of_project_6_asks_for_the_failed_pr_only(monkeypatch):
    adv, moved, asks = setup(monkeypatch, 47, TS, 'failed', others=2)
    assert boardflow.board_pass(adv, B6) == [100, 101]  # the others are clean and pass
    assert [a[0][0] for a in asks] == [47]


def test_project_4_has_staging_so_its_board_pass_asks_nothing(monkeypatch):
    adv, moved, asks = setup(monkeypatch, 47, TS, 'failed')
    assert boardflow.board_pass(adv, B4) == [] and asks == []


def test_a_failed_ask_is_logged_and_never_raises(monkeypatch):
    adv, moved, asks = setup(monkeypatch, 47, TS, 'failed')

    def boom(*a, **kw):
        raise OSError('gh down')
    monkeypatch.setattr(CR, 'ask', boom)
    assert not boardflow.minbot_repo(adv, 47, TS)
    assert any('did not go out' in line and 'gh down' in line for line in adv.lines)


def test_the_real_ask_posts_once_through_the_check(monkeypatch):
    """No fake ask: codexrounds.ask posts "@codex review" once; the next pass sees it pending."""
    from tangentswarm import ghretry
    calls = []
    real = CR.ask
    adv, moved, _ = setup(monkeypatch, 47, TS, 'failed')
    monkeypatch.setattr(CR, 'ask', lambda *a, **kw: real(*a, **dict(kw, sh=calls.append)))
    boardflow.minbot_repo(adv, 47, TS)
    boardflow.minbot_repo(adv, 47, TS)
    assert calls == [ghretry.comment_argv(TS, 47, '@codex review')]
