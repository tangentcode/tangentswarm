"""State matrix of the first Codex ask in the Auto Review check (tangentswarm #534, matrix
rule #243).

boardflow.minbot_repo runs on each Auto Review PR of a board without staging. A PR whose head
has no Codex round (a Dependabot bump, a PR that a person opened ready) fails the gate as
"not Codex-clean" on every pass, and before #534 nothing asked Codex for it. Now the check
asks once per repo, PR and head through codexrounds.ask (a first ask, no_silent_retry).

Each row is one reachable cell: the board and repo (Project 6 with tangentswarm and
methodology; Project 4 has staging, so its board pass makes no check), the Auto Review column
(one PR, partly full, full over the board read), the label of the PR (none, human-review),
the Codex state of the head (no round, a review running, findings in open threads, a failed
review), the PR (ready or draft, by a person or by Dependabot, with or without an open
question), the head (same as the card, or moved since the board read) and the dry-run switch.
The check reads no feature flag, so there is no flag axis. Ready is not read by this check,
so the PRs at the head of Ready are not an axis either.
"""
import pytest

from tangentswarm import advance as A, board, boardflow, codexrounds as CR, eventdb, ghretry

from test_boards import B6, TS
from test_codex_failed_matrix import AR, B4, H, METH, details, setup

BOT = {'login': 'dependabot[bot]'}


def no_round(**kw):
    return dict(details(None), **kw)


ROWS = [
    # repo, PR read, head moved, others in Auto Review, labels, dry, asks, first ask
    (TS, no_round(), False, 0, (), False, 1, True),
    (METH, no_round(), False, 0, (), False, 1, True),
    (TS, no_round(), False, 3, (), False, 1, True),  # partly full
    (TS, no_round(), False, 30, (), False, 1, True),  # many cards in Auto Review
    (TS, no_round(), False, 0, ('human-review',), False, 1, True),
    (TS, no_round(author=BOT), False, 0, (), False, 1, True),  # Dependabot: the same ask
    (TS, no_round(author=BOT), False, 0, ('human-review',), False, 1, True),
    (TS, no_round(), False, 0, (), True, 1, True),  # dry: the ask itself is a dry run
    (TS, no_round(), True, 0, (), False, 0, None),  # the head moved since the board read
    (TS, no_round(isDraft=True), False, 0, (), False, 0, None),  # a draft is not asked for
    (TS, no_round(mergeable='UNKNOWN'), False, 0, (), False, 1, True),  # Codex is the first gap
    (TS, details('running'), False, 0, (), False, 0, None),  # Codex reviews the head now
    (TS, details('completed-findings'), False, 0, (), False, 0, None),  # Codex answered: threads
    (TS, details('failed'), False, 0, (), False, 1, False),  # the #490 retry, as before
]


@pytest.mark.parametrize('repo,d,moved_head,others,labels,dry,want,first', ROWS)
def test_the_auto_review_check_asks_once_for_a_head_with_no_codex_round(monkeypatch, repo, d, moved_head, others,
                                                                        labels, dry, want, first):
    adv, moved, asks = setup(monkeypatch, 47, repo, None, others=others, labels=labels)
    d = dict(d, headRefOid='m' * 40) if moved_head else d
    monkeypatch.setattr(A, 'codex_details', lambda gql, n, repo=None: d if n == 47 else dict(
        details('completed'), body=''))
    adv.dry = dry
    assert not boardflow.minbot_repo(adv, 47, repo)
    assert moved == [] and len(asks) == want
    if want:
        (n, head, by, full), kw = asks[0]
        assert (n, head, kw['repo'], kw['dry'], kw['no_silent_retry']) == (47, H, repo, dry, True)
        assert kw['guard_first'] is True and callable(kw['still'])
        assert kw['retry_only'] is (not first)


def test_an_open_question_holds_the_pr_and_gets_no_ask(monkeypatch):
    adv, moved, asks = setup(monkeypatch, 47, TS, None)
    monkeypatch.setattr(A, 'open_question', lambda d, repo=None: 'has an open question for Michal')
    assert not boardflow.minbot_repo(adv, 47, TS) and asks == []


@pytest.mark.parametrize('kind,d,want', [
    ('codex', no_round(), True),
    ('codex', no_round(author=BOT), True),
    ('codex', no_round(isDraft=True), False),
    ('codex', no_round(state='CLOSED'), False),
    ('codex', details('running'), False),
    ('codex', details('failed'), False),  # the #490 retry has it
    ('codex', details('completed'), False),  # answered: draftclean and the worker own a re-ask
    ('ci', no_round(), False),
    ('question', no_round(), False),
    ('threads', no_round(), False),
    ('mergeable', no_round(), False),
    ('head', no_round(), False),
])
def test_needs_first_ask_only_for_a_ready_open_pr_stopped_by_codex_with_no_round(kind, d, want):
    assert boardflow.needs_first_ask(d, kind) is want


def test_gate_fail_names_the_kind_and_gate_problem_keeps_its_text():
    d = no_round()
    assert boardflow.gate_fail(d, H, TS) == ('codex', f"not Codex-clean on {H[:8]}")
    assert boardflow.gate_problem(d, H, TS) == f"not Codex-clean on {H[:8]}"
    assert boardflow.gate_fail(d, 'x' * 40, TS)[0] == 'head'
    assert boardflow.gate_fail(dict(d, baseRefName='work'), H, TS)[0] == 'base'
    assert boardflow.gate_fail(dict(d, isDraft=True), H, TS) == ('draft', 'is a draft')


def test_the_board_pass_of_project_6_asks_for_the_pr_with_no_round_only(monkeypatch):
    adv, moved, asks = setup(monkeypatch, 47, TS, None, others=2)
    assert boardflow.board_pass(adv, B6) == [100, 101]  # the others are clean and pass
    assert [a[0][0] for a in asks] == [47]


def test_project_4_has_staging_so_its_board_pass_asks_nothing(monkeypatch):
    adv, moved, asks = setup(monkeypatch, 47, TS, None)
    assert boardflow.board_pass(adv, B4) == [] and asks == []


def real(monkeypatch, n=47, repo=TS, sh=None, **kw):
    """The check with the real codexrounds.ask; gh is a list that records calls."""
    calls = []
    ask = CR.ask
    adv, moved, _ = setup(monkeypatch, n, repo, None, **kw)
    monkeypatch.setattr(CR, 'ask', lambda *a, **k: ask(*a, **dict(k, sh=sh or calls.append)))
    return adv, calls


def rounds(repo=TS, n=47):
    return [r for r in eventdb.store().rows("stage='event' AND event=? AND pr=?", (CR.ROUND, n))
            if r['repo'] == repo]


def test_the_real_ask_posts_once_per_head_and_logs_the_round(monkeypatch):
    """Class 5: the same pass twice (a duplicate event) posts one ask and logs one round."""
    adv, calls = real(monkeypatch)
    boardflow.minbot_repo(adv, 47, TS)
    boardflow.minbot_repo(adv, 47, TS)
    assert calls == [ghretry.comment_argv(TS, 47, '@codex review')] and len(rounds()) == 1
    assert any('no Codex round on' in line and 'posted "@codex review"' in line for line in adv.lines)
    assert any('still pending' in line for line in adv.lines)


def test_a_silent_codex_gets_no_second_ask_from_the_check(monkeypatch):
    """A repo where Codex never answers: one ask per head, not one each ASK_WAIT s."""
    import time
    adv, calls = real(monkeypatch)
    boardflow.minbot_repo(adv, 47, TS)
    t = time.time() + CR.ASK_WAIT + 60
    monkeypatch.setattr(time, 'time', lambda: t)
    boardflow.minbot_repo(adv, 47, TS)
    assert len(calls) == 1 and len(rounds()) == 1
    assert any('asked once' in line for line in adv.lines)


def test_a_dry_run_posts_and_records_nothing(monkeypatch):
    adv, calls = real(monkeypatch)
    adv.dry = True
    boardflow.minbot_repo(adv, 47, TS)
    assert calls == [] and rounds() == []
    assert any('would post "@codex review"' in line for line in adv.lines)


def test_a_post_that_fails_records_no_round_and_the_next_pass_asks_again(monkeypatch):
    """Class 3: the round is recorded only after the comment went out."""
    calls, fail = [], [True]

    def sh(argv):
        if fail[0]:
            raise OSError('gh down')
        calls.append(argv)
    adv, _ = real(monkeypatch, sh=sh)
    assert not boardflow.minbot_repo(adv, 47, TS)
    assert rounds() == [] and any('did not go out' in line and 'gh down' in line for line in adv.lines)
    fail[0] = False
    boardflow.minbot_repo(adv, 47, TS)
    assert calls == [ghretry.comment_argv(TS, 47, '@codex review')] and len(rounds()) == 1


def test_the_same_pr_number_in_two_repos_gets_one_ask_each(monkeypatch):
    """Class 4: the once-key and the round row name the repo."""
    adv, calls = real(monkeypatch)
    boardflow.minbot_repo(adv, 47, TS)
    adv.cols[AR][0]['repo'] = METH  # the card of methodology#47, with the same head sha
    boardflow.minbot_repo(adv, 47, METH)
    boardflow.minbot_repo(adv, 47, METH)
    assert calls == [ghretry.comment_argv(TS, 47, '@codex review'), ghretry.comment_argv(METH, 47, '@codex review')]
    assert len(rounds(TS)) == 1 and len(rounds(METH)) == 1


def test_a_card_that_left_auto_review_after_the_board_read_gets_no_ask(monkeypatch):
    """Class 1: the check reads its card again before the ask."""
    adv, calls = real(monkeypatch)
    card = adv.cols[AR][0]
    adv.cols = {board.IN_PROGRESS: [card]}  # moved between the board read and the check
    assert not boardflow.minbot_repo(adv, 47, TS, card=card)
    assert calls == [] and rounds() == []


def test_a_new_head_gets_its_own_ask(monkeypatch):
    adv, calls = real(monkeypatch)
    boardflow.minbot_repo(adv, 47, TS)
    new = 'n' * 40
    adv.cols[AR][0]['head'] = new
    monkeypatch.setattr(A, 'codex_details', lambda gql, n, repo=None: details(None, new))
    boardflow.minbot_repo(adv, 47, TS)
    assert len(calls) == 2 and len(rounds()) == 2


@pytest.mark.parametrize('change,posts', [
    (None, 1),
    ('In Progress', 0),  # a person or the worker took it back
    ('Needs Input', 0),
    ('gone', 0),  # the card was removed
    ('head', 0),  # a new head was pushed
])
def test_a_card_that_changes_between_the_check_and_the_post_gets_no_ask(monkeypatch, change, posts):
    """Codex on PR #543 (class 1): the card is read again right before the first post."""
    from tangentswarm import boards
    adv, calls = real(monkeypatch)
    card = adv.cols[AR][0]
    read = boards.item_card
    n = [0]

    def item_card(gql, b, item):
        n[0] += 1
        if n[0] == 2 and change:  # read 1 is the check's own; read 2 is the guard before the post
            if change == 'gone':
                adv.cols = {}
            elif change == 'head':
                adv.cols = {AR: [dict(card, head='n' * 40)]}
            else:
                adv.cols = {change: [card]}
        return read(gql, b, item)
    monkeypatch.setattr(boards, 'item_card', item_card)
    assert not boardflow.minbot_repo(adv, 47, TS, card=card)
    assert n[0] == 2 and len(calls) == posts and len(rounds()) == posts
    if not posts:
        assert any('card changed' in line for line in adv.lines)


@pytest.mark.parametrize('change,sent', [(None, 1), ('In Progress', 0), ('head', 0)])
def test_at_the_round_limit_a_card_that_changed_gets_no_needs_input(monkeypatch, change, sent):
    """Codex on PR #543 (class 1): the first ask of a new head at the round limit goes to
    Needs Input only while the card is still in Auto Review with that head."""
    from tangentswarm import boards
    for k in range(CR.LIMIT):
        CR.log_round(47, f'{k:040x}', 'test', repo=TS)
    ask = CR.ask
    adv, moved, _ = setup(monkeypatch, 47, TS, None)
    routed = []
    monkeypatch.setattr(CR, 'ask', lambda *a, **k: ask(*a, **dict(
        k, sh=lambda argv: 1 / 0, route=lambda *r, **kw: routed.append(r) or True)))
    card = adv.cols[AR][0]
    read = boards.item_card
    n = [0]

    def item_card(gql, b, item):
        n[0] += 1
        if n[0] == 2 and change:
            adv.cols = {AR: [dict(card, head='n' * 40)]} if change == 'head' else {change: [card]}
        return read(gql, b, item)
    monkeypatch.setattr(boards, 'item_card', item_card)
    assert not boardflow.minbot_repo(adv, 47, TS, card=card)
    assert n[0] == 2 and len(routed) == sent, adv.lines
