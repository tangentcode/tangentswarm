"""tangentswarm #946: a finished no-code PR is not held as an unbuilt Start-only PR.

tangentswarm #931 changed only a board setting. Its PR has the empty Start commit and no changed
file, and the MinBot check held it as "never built" at each pass. No network: every read is a fake.

State matrix: Auto Review with one PR (unlabeled, human-review) on Project 6, and Auto Review and
Ready on Project 4. Nothing here reads a feature flag, or how full a column is.
"""
import pytest

from tangentswarm import advance as A, board, boardflow, eventdb, nocode

from test_blocked_column import start_only_pr
from test_boards import TS, gate_cols, pr
from test_carried import S2, make_world, waits
from test_p6merge import RUNNING, World, full

P4 = 'tangentcode/platform'
H = 'h' * 40  # the head of a test_boards card
SAYS = 'Closes #929\n\nA board settings change. There is no code change in this PR.\n'
LAUNCH = 'Fixes #946\n\nWorker agent: claude'
MICHAL = {'__typename': 'User', 'login': 'tangentstorm'}
METHBOT = {'__typename': 'Bot', 'login': 'methbot'}
OTHER = {'__typename': 'User', 'login': 'someone'}


def said(body, by=MICHAL, at='2026-12-29T01:00:00Z'):
    return {'author': by, 'body': body, 'createdAt': at}


def with_comments(d, *comments):
    return dict(d, comments={'nodes': d['comments']['nodes'] + list(comments)})


def report(repo, n, head, trigger='done', action='ready'):
    eventdb.log_event('p6-merge', source='p6merge', action=action, pr=n, repo=repo,
                      detail={'head': head, 'trigger': trigger})


# -- the worker's words in the PR body ---------------------------------------------------------

@pytest.mark.parametrize('body, want', [
    (SAYS, True),
    ('This PR has no code changes.', True),
    ('- **No-code PR:** the option moved on the board.', True),
    (LAUNCH, False),
    ('', False),
    (None, False),
    ('There is no code change in this PR yet.', False),
    ('This PR has no code change if option C is picked.', False),
    ('This PR has no code changes?', False),
    ('> There is no code change in this PR.', False),
    ('The gate reads "There is no code change in this PR." in the body.', False),
    ('```\nThere is no code change in this PR.\n```', False),
    ('<!-- There is no code change in this PR. -->', False),
    ('With option A this PR may have no code diff.', False),
    ('~~There is no code change in this PR.~~', False),
    ('"There is no code change in this PR.', False),              # a quotation with no end
    ('This PR has no code changes, the reviewer says.', False),
    ('There is no code change in this PR, provided that option C is picked.', False),
    ('There is no code change in this PR\nif option C is picked.', False),     # a wrapped line
    ('There is no code change in this PR. That holds only if option C is picked.', False),
    ('There is no code change in this PR.\n\n## Checks\n\n- Ask again if an id is new.', True),
])
def test_only_a_plain_statement_in_the_body_counts(body, want):
    assert nocode.says_no_code(body) is want


# -- the waiver --------------------------------------------------------------------------------

@pytest.mark.parametrize('comments, want', [
    ([said('No-code waiver\n\nThe work is a board setting, there is no code to write.')], True),
    ([said('**No-code waiver** granted', METHBOT)], True),
    ([said('Answer: No-code waiver.', METHBOT)], True),
    ([said('No-code waiver', OTHER)], False),
    ([said('> No-code waiver\n\nI do not agree.')], False),
    ([said('No-code waiver needed?')], False),
    ([said('<!-- swarm-needs-input -->\nNo-code waiver')], False),
    ([said('No-code waiver'), said('No-code waiver revoked.', at='2026-12-29T02:00:00Z')], False),
    # out of order in the read: the time decides, not the place in the list
    ([said('No-code waiver', at='2026-12-29T03:00:00Z'), said('No-code waiver revoked.')], True),
])
def test_a_waiver_is_the_newest_decision_of_michal_or_the_owner_bot(comments, want):
    assert bool(nocode.waived({'comments': {'nodes': comments}}, TS)) is want


# Codex on PR #951: words that the author quotes, strikes out, reports or takes back
@pytest.mark.parametrize('text, want', [
    # a waiver: the first line is only the decision
    ('No-code waiver', True),
    ('**No-code waiver**', True),
    ('No-code waiver: granted.', True),
    ('The no-code waiver is granted.', True),
    ('No-code waiver granted for this PR', True),
    ('No-code waiver for #951', True),
    ('No-code waiver for tangentcode/tangentswarm#951: granted', True),
    ('No-code waiver\n\nThe option moved on the board, and the ids are the same.', True),
    ('> May this PR have no code?\n\nNo-code waiver for this PR.', True),
    # no decision on this PR: an older waiver stays as it is
    ('No-code waiver for #930', None),
    ('No-code waiver for tangentcode/platform#951', None),
    ('~~No-code waiver~~', None),
    ('<del>No-code waiver</del>', None),
    ('"No-code waiver" is only an example, not my decision.', None),
    ('"No-code waiver', None),
    ("'No-code waiver' is what you write.", None),
    ('`No-code waiver` is what you write.', None),
    ('```\nNo-code waiver\n```', None),
    ('No-code waiver?', None),
    ('~~I withdraw the no-code waiver.~~', None),
    ('Looks good.', None),
    # not a clear waiver: it is held, and an older waiver ends
    ('No-code waiver: granted only if the board is right.', False),       # Codex on PR #951
    ('No-code waiver for #951 if the board is right.', False),            # Codex on PR #951
    ('No-code waiver for #951: granted, provided the board is right.', False),
    ('No-code waiver (granted once the ids are checked)', False),
    ('No-code waiver granted for this PR, as long as the ids stay.', False),
    ('No-code waiver, assuming the ids stay.', False),
    ('No-code waiver for this PR subject to a check of the ids.', False),
    ('No-code waiver\n\nOnly if the board is right.', False),
    ('No-code waiver granted.\nThis is valid after Michal checks the board.', False),
    ('No-code waiver will be granted tomorrow', False),
    ('No-code waiver would be wrong here.', False),
    ('No-code waiver, the worker wrote.', False),
    ('No-code waiver: I did not approve this.', False),
    ('No-code waiver.\n\nThat is wrong.', False),
    ('No-code waiver: revoked', False),
    ('No-code waiver: granted yesterday, revoked today', False),
    ('The no-code waiver is no longer good.', False),
    ('I withdraw the no-code waiver.', False),
    ('The board is wrong.\n\nI withdraw the no-code waiver.', False),
])
def test_only_the_authors_own_decision_on_this_pr_is_a_waiver(text, want):
    assert nocode.waiver_decision(text, TS, 951) is want


class Comments:
    """A fake GitHub of one Start-only PR with many comments, read in pages like the real one."""

    def __init__(self, comments, fail=False, **kw):
        self.all, self.fail, self.pages = comments, fail, 0
        self.pr = dict(start_only_pr(), state='OPEN', mergeable='MERGEABLE', repository={'nameWithOwner': TS}, **kw)

    def __call__(self, q, **v):
        import re
        older = re.search(r' comments\(last:(\d+),before:"c(\d+)"\)', q)
        if older:
            self.pages += 1
            if self.fail:
                raise RuntimeError('HTTP 502')
            size, end = int(older.group(1)), int(older.group(2))
        else:
            size, end = int(re.search(r'\n comments\(last:(\d+)\)', A.CODEX_FIELDS).group(1)), len(self.all)
        start = max(0, end - size)
        conn = {'nodes': self.all[start:end], 'pageInfo': {'hasPreviousPage': start > 0, 'startCursor': f'c{start}'}}
        return {'repository': {'p': {'headRefOid': S2, 'comments': conn} if older else dict(self.pr, comments=conn)}}


def chatter(n):
    return [said(f'note {i}', OTHER, at=f'2026-12-29T02:{i // 60:02}:{i % 60:02}Z') for i in range(n)]


def test_a_waiver_older_than_the_first_comment_page_still_counts():
    gh = Comments([said('No-code waiver')] + chatter(2 * A.PAGE))
    assert nocode.waived(A.codex_details(gh, 819, TS), TS) == 'tangentstorm' and gh.pages == 2


def test_a_newer_revocation_beats_a_waiver_on_an_older_page():
    late = said('No-code waiver revoked', at='2026-12-29T09:00:00Z')
    assert nocode.waived(A.codex_details(Comments([said('No-code waiver')] + chatter(A.PAGE) + [late]), 819, TS), TS) is None


def test_an_older_page_that_cannot_be_read_holds_the_pr():
    gh = Comments([said('No-code waiver')] + chatter(A.PAGE), fail=True)
    assert nocode.finished(A.codex_details(gh, 819, TS), TS) is None and gh.pages == 1


def test_a_pr_with_files_reads_no_older_comments():
    gh = Comments(chatter(2 * A.PAGE))
    gh.pr['changedFiles'] = 3
    A.codex_details(gh, 819, TS)
    assert gh.pages == 0


def test_a_later_condition_ends_an_older_waiver():
    d = {'number': 951, 'comments': {'nodes': [
        said('No-code waiver'), said('No-code waiver for #951 if the board is right.', at='2026-12-29T02:00:00Z')]}}
    assert nocode.waived(d, TS) is None


# -- the done report ---------------------------------------------------------------------------

def test_a_done_report_counts_only_for_its_repo_pr_head_and_trigger():
    report(TS, 819, S2)
    assert nocode.reported(TS, 819, S2)
    assert not nocode.reported('tangentcode/methodology', 819, S2)  # AGENTS.md class 4
    assert not nocode.reported(TS, 820, S2)
    assert not nocode.reported(TS, 819, 'e' * 40)                    # a report of an older head
    report(TS, 821, S2, trigger='codex-clean')                       # the swarm's own step: no report
    assert not nocode.reported(TS, 821, S2)


def test_an_event_log_that_cannot_be_read_is_no_report():
    class Broken:
        def rows(self, *a):
            raise OSError('disk')
    assert nocode.reported(TS, 819, S2, store=Broken()) is False


def test_the_real_handoff_of_a_pr_that_waits_for_review_leaves_the_report():
    w = World([full(draft=True, checks=[RUNNING])])
    w.run(ask=lambda *a, **k: {'posted': True}, park=lambda pr: 'queued the park')
    assert nocode.reported(TS, 90, full()['headRefOid'])


# -- the MinBot check --------------------------------------------------------------------------

def finish(how, d, repo, n, head):
    """PR read d with one of the three signs that its work is finished."""
    if how == 'body':
        return dict(d, body=SAYS)
    if how == 'waiver':
        return with_comments(d, said('No-code waiver'))
    if how == 'report':
        report(repo, n, head)
    return d


@pytest.mark.parametrize('how', ['body', 'waiver', 'report'])
def test_the_check_still_runs_every_other_fact(how):
    d = finish(how, start_only_pr(), TS, 819, S2)
    kw = dict(repo=TS, prs=[], wf_runs=lambda *a: [])
    green = lambda *a: [{'name': 't', 'status': 'completed', 'conclusion': 'success'}]  # noqa: E731
    red = lambda *a: [{'name': 't', 'status': 'completed', 'conclusion': 'failure'}]  # noqa: E731
    assert A.minbot_check(d, S2, runs=green, **kw) is None
    assert A.minbot_check(d, S2, runs=red, **kw)[0] == 'ci'
    assert A.minbot_check(dict(d, isDraft=True), S2, runs=green, **kw)[0] == 'draft'
    assert A.minbot_check(dict(d, mergeable='CONFLICTING'), S2, runs=green, **kw)[0] == 'conflict'


def test_the_hold_says_how_to_finish_a_no_code_pr():
    kind, why = A.minbot_check(dict(start_only_pr(), body=LAUNCH), S2, TS)
    assert kind == 'unbuilt' and 'never built' in why and nocode.HOW in why


def test_a_superseded_pr_is_still_asked_about_with_the_words_in_its_body():
    from test_carried import codex_pr
    assert A.minbot_check(codex_pr(n=611, head=S2, changed=0, body=SAYS), S2, TS)[0] == 'empty'


@pytest.mark.parametrize('how', ['body', 'waiver', 'report'])
def test_a_later_sign_changes_the_failed_check_record_so_the_cascade_retries(how):
    d = dict(start_only_pr(), repository={'nameWithOwner': TS})
    before = A.minbot_state(d)
    assert A.minbot_state(finish(how, d, TS, 819, S2)) != before


# -- the board flow ----------------------------------------------------------------------------

@pytest.mark.parametrize('labels, to', [((), board.READY), (('human-review',), board.HUMAN_REVIEW)])
@pytest.mark.parametrize('how', ['body', 'waiver', 'report', None])
def test_project_6_auto_review(monkeypatch, how, labels, to):
    d = dict(start_only_pr(n=47, head=H), state='OPEN', mergeable='MERGEABLE', body=LAUNCH)
    adv, moved = gate_cols(monkeypatch, {board.AUTO_REVIEW: [pr(47, labels=list(labels))]},
                           det={47: finish(how, d, TS, 47, H)})
    assert boardflow.minbot_repo(adv, 47, TS) is bool(how)
    assert moved == ([('I47', board.AUTO_REVIEW, to)] if how else [])


@pytest.mark.parametrize('col', [board.AUTO_REVIEW, board.READY])
@pytest.mark.parametrize('how', ['body', 'waiver', None])
def test_project_4_auto_review_and_ready(monkeypatch, how, col):
    w = make_world(monkeypatch)
    monkeypatch.setattr(A, 'check_runs', lambda h, repo=None: [
        {'name': 't', 'status': 'completed', 'conclusion': 'success'}])
    w['cols'] = {col: [dict(number=819, head=S2, item='I819')]}
    w['details'] = {819: finish(how, start_only_pr(), P4, 819, S2)}
    assert w['adv']().minbot_one(819) == 0
    assert w['moves'] == []  # a pass waits for the Merging place, or stays in Ready
    assert any('never built' in x for x in w['out']) is (not how)
    if col == board.AUTO_REVIEW:
        assert waits(819, S2) is bool(how)


def test_the_project_6_brief_tells_the_worker_how_to_say_it():
    from tangentswarm import tslaunch
    text = tslaunch.brief_text(TS, 946, 'x', 'b', 951, '/w', b=board.for_repo(TS))
    assert nocode.BRIEF_RULE in text
    said_ = nocode.BRIEF_RULE.split('"')[1]
    assert nocode.says_no_code(said_)
