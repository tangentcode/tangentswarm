"""tangentswarm #938: a screenshot waiver by the owner bot (or Michal) holds on every later head
of the PR, so the card does not go back to Needs Input with the same question.

The state matrix: the place that runs the gate (Pre-Merge, the Merging place); the waiver (none,
on this head, on an older head, taken back, given again); the PR (unlabeled, human-review).
Not reachable: the fill level of the other columns and the head of Ready (the gate step reads
none of them for 7a), Project 6 (no hr-gate row runs there), feature flags (none is read).
No network: GitHub and the board are fakes."""
import itertools

import pytest

from tangentswarm import board, gatechecks, shotswaiver as W, slots
from tangentswarm import stagingplace as S
from tangentswarm.stophook import QUESTION_MARK

from test_premerge_matrix import pre_on, run, turn_on
from test_stagingplace import GREEN, F, G, card, ok, place

PLATFORM, SWARM = 'tangentcode/platform', 'tangentcode/tangentswarm'
MINBOT = {'login': 'tangentcode-minbot[bot]'}                      # as hr-gate's REST read gives it
MINBOT_GQL = {'__typename': 'Bot', 'login': 'tangentcode-minbot'}
STORM, OTHER = {'login': 'tangentstorm'}, {'login': 'someone'}
NEW = 'b' * 40
FILES = ['web/js/fs/WebDavFs.mts', 'web/js/fs/direct-upload.mts']  # platform #1380
ANSWER = ('Answer from minbot: screenshots are waived for this PR (no visible UI change; standing no-UI '
          'waiver rule tangentswarm#834). Use the tests as evidence.')
ASK = (f'{QUESTION_MARK}\n\n**Question from the worker on #5** (the card is in Needs Input).\n\n'
       '> Can you waive the screenshots for PR #5?\n>\n> Options:\n'
       '> 1. Waive the screenshots. The PR goes on with no image.\n'
       '> 2. Do not waive them. I run the app and add a picture.')


def said(body, who=MINBOT, at='2026-12-29T00:42:22Z'):
    return {'author': who, 'body': body, 'createdAt': at}


def pr_read(*comments, n=5, head=NEW, body='', issues=()):
    return {'number': n, 'headRefOid': head, 'body': body, 'comments': {'nodes': list(comments)},
            'files': {'nodes': [{'path': p} for p in FILES]}, 'state': 'OPEN',
            'closingIssuesReferences': {'nodes': [{'number': i} for i in issues]}}


def hr_gate_rows(pr, repo=PLATFORM):
    """hr-gate's _evaluate for row 7a: check_images gets only the body, never the PR."""
    body = ''.join(['', pr['body']])
    if gatechecks.needs_screenshots([f['path'] for f in pr['files']['nodes']], body):
        passed, why = gatechecks.check_images(body, repo, lambda path: True)
    else:
        passed, why = True, 'n/a'
    return GREEN + [('7a screenshots current', passed, why)]


# -- the words of a decision ----------------------------------------------------------------

@pytest.mark.parametrize('text', [
    ANSWER,
    'Answer from minbot: screenshots stay waived for this PR and every later head. Continue to handoff.',
    'Screenshots are waived for this PR (option 1). Michal waives screenshots for any PR with no UI changes.',
    "**Michal's decision (2026-12-22): Option 1 \u2014 waive the screenshot requirement.**",
    'This prototype has no UI, so the screenshot gate is waived for this PR.',
    'Answer: waive the screenshots for PR #5.',
    'Screenshot waiver granted.',
    'Screenshots are waived, even if the gate asks again.',
    'Screenshots: waived per the standing rule of #834.',
])
def test_a_waiver(text):
    assert W.decision(text, 5) == W.WAIVED


@pytest.mark.parametrize('text', [
    'Do not waive the screenshots.', "Answer: I won't waive the screenshots.",
    'The screenshots are not waived.', 'Screenshots are no longer waived.',
    'The screenshot waiver is withdrawn.', 'Please add screenshots of the new panel.',
    'This PR needs screenshots now.', 'Screenshots are waived for the API. Please add a screenshot of the menu.',
])
def test_a_refusal_or_a_later_request(text):
    assert W.decision(text, 5) == W.REQUIRED


@pytest.mark.parametrize('text', [
    '', None, 'Looks good, go on.', 'Can you waive the screenshots?', 'The worker asks to waive the screenshots.',
    'If no user can see it, waive the screenshots.', 'Screenshots are waived only if no style changed.',
    '> screenshots are waived\nI will look at this.', '```\nscreenshots are waived\n```',
    'Michal waives screenshots for any PR with no UI changes.', 'Always waive the screenshots for any PR with no UI.',
    'Screenshots are waived for PR #6.', 'Screenshots are waived for this head only.',
    'No screenshots needed.', 'Waive them.', 'The license check is waived; I saw the screenshots.',
])
def test_no_decision(text):
    assert W.decision(text, 5) is None


@pytest.mark.parametrize('text, want', [
    ('Answer from minbot: option 1.', True), ('1', True), ('Option 1 - go on.', True), ('Waive them.', True),
    ('Yes, waived.', True), ('No screenshots needed.', True), ("You don't need screenshots.", True),
    ('Answer from minbot (the board owner bot, through the swarm API):\n\n1. Use the tests.', True),
    ('Option 2', False), ('Do not waive them.', False), ('Option 3', False), ('Yes', False), ('1 more thing', False),
])
def test_a_short_answer_is_read_with_its_question(text, want):
    pr = pr_read(said(ASK, STORM, '1'), said(text, MINBOT, '2'))
    assert bool(W.waiver(PLATFORM, 5, pr)) is want
    other = pr_read(said(f'{QUESTION_MARK}\n> 1. Rename it.\n> 2. Keep it.', STORM, '1'), said(text, MINBOT, '2'))
    assert W.waiver(PLATFORM, 5, other) is None  # the same words answer another question


# -- who can waive ----------------------------------------------------------------------------

@pytest.mark.parametrize('who, repo, body, want', [
    (MINBOT, PLATFORM, ANSWER, True), (MINBOT_GQL, PLATFORM, ANSWER, True), (STORM, PLATFORM, ANSWER, True),
    ({'__typename': 'Bot', 'login': 'methbot'}, SWARM, ANSWER, True),
    ({'__typename': 'Bot', 'login': 'methbot'}, PLATFORM, ANSWER, False),   # another board's bot
    ({'__typename': 'User', 'login': 'tangentcode-minbot'}, PLATFORM, ANSWER, False),  # a look-alike
    (OTHER, PLATFORM, ANSWER, False),
    (STORM, PLATFORM, f'MERGE-READY {NEW}\nScreenshots are waived.', False),  # a worker's status line
    (STORM, PLATFORM, 'No screenshots needed: no UI change.', False),         # a worker's own note
    (MINBOT, PLATFORM, f'<!-- swarm-note -->\n{ANSWER}', False),              # the swarm's own comment
])
def test_only_michal_and_the_owner_bot_waive(who, repo, body, want):
    assert bool(W.waiver(repo, 5, pr_read(said(body, who)))) is want


# -- the newest decision, the linked issue ------------------------------------------------------

def test_the_newest_decision_wins_in_any_read_order():
    yes, no = said(ANSWER, at='1'), said('Please add screenshots.', STORM, '2')
    assert W.waiver(PLATFORM, 5, pr_read(yes, no)) is None
    assert W.waiver(PLATFORM, 5, pr_read(no, yes)) is None
    assert W.waiver(PLATFORM, 5, pr_read(no, yes, said(ANSWER, at='3'))) == 'tangentcode-minbot[bot] at 3'


def issue_gql(*comments, calls=None):
    def gql(q, **v):
        (calls if calls is not None else []).append(v)
        return {'repository': {'pullRequest': {'comments': {'nodes': []}, 'closingIssuesReferences': {'nodes': [
            {'number': 83, 'comments': {'nodes': list(comments)}}]}}}}
    return gql


def test_an_answer_on_the_linked_issue_counts_for_the_pr_that_asked_only():
    calls = []
    gql = issue_gql(said(ASK, STORM, '1'), said('Option 1.', MINBOT_GQL, '2'), calls=calls)
    assert W.waiver(PLATFORM, 5, pr_read(issues=[83]), gql=gql) == 'tangentcode-minbot at 2'
    assert calls == [dict(owner='tangentcode', name='platform', n=5)]
    assert W.waiver(PLATFORM, 6, pr_read(n=6, issues=[83]), gql=gql) is None  # the issue's other PR
    assert W.waiver(PLATFORM, 6, pr_read(n=6, issues=[83]), gql=issue_gql(said(ANSWER, at='2'))) is None


def test_a_failed_issue_read_stops_the_pass_and_is_not_no_waiver():
    """The place skips the PR in this pass; a 7a fail would send the screenshot job again."""
    def boom(q, **v):
        raise RuntimeError('HTTP 502')
    with pytest.raises(RuntimeError):
        W.waiver(PLATFORM, 5, pr_read(issues=[83]), gql=boom)


# -- gate check 7a ------------------------------------------------------------------------------

def test_a_waiver_never_passes_an_outside_image():
    pr = pr_read(said(ANSWER), body='![x](https://i.imgur.com/a.png)')
    passed, why = hr_gate_rows(pr)[-1][1:]
    assert not passed and 'outside host' in why


def test_check_images_takes_only_the_pr_of_its_own_body():
    pr, body = pr_read(said(ANSWER)), 'another body'
    assert pr and gatechecks.check_images(body, PLATFORM, None)[0]  # the frame's pr and body: hr-gate's shape
    assert gatechecks.check_images('text ' + str(1), PLATFORM, None) == (False, 'no image in body')


# -- the matrix: a waiver, then a new push -------------------------------------------------------

ASKED = said(ASK, STORM, '2026-12-29T00:20:15Z')
BEFORE, AFTER = '2026-12-29T00:10:00Z', '2026-12-29T01:06:00Z'  # the head's commit date
WAIVERS = {  # name: (the comments, when the head was pushed, 7a passes)
    'none': ((ASKED,), BEFORE, False),
    'on this head': ((ASKED, said(ANSWER)), BEFORE, True),
    'on an older head': ((ASKED, said(ANSWER)), AFTER, True),
    'taken back': ((ASKED, said(ANSWER), said('Please add screenshots.', STORM, '2026-12-29T02:00:00Z')), AFTER, False),
    'given again': ((ASKED, said('Do not waive the screenshots.', at='2026-12-29T00:30:00Z'), said(ANSWER)), AFTER, True),
}
LABELS = ((), ('human-review',))


@pytest.fixture(autouse=True)
def tests_set(monkeypatch):
    monkeypatch.setattr(S, 'TESTS', ('rs.yml', 'mna.yml'))


def gate(comments, pushed, monkeypatch):
    monkeypatch.setattr(gatechecks, '_gql', issue_gql())  # the closed issue has no comment
    g = G(runs={NEW: {w: ok() for w in S.TESTS}})
    g['fetch'] = lambda n, refresh=False: dict(pr_read(*comments, n=n, issues=[83]), commits={
        'nodes': [{'commit': {'committedDate': pushed}}]})
    g['evaluate'] = lambda pr, hr_peers=None, scratch=None: (hr_gate_rows(pr), {})
    return g


@pytest.mark.parametrize('waiver, labels', list(itertools.product(WAIVERS, LABELS)))
def test_a_new_head_in_pre_merge_sends_no_screenshot_job_after_a_waiver(waiver, labels, monkeypatch):
    comments, pushed, passes = WAIVERS[waiver]
    turn_on(monkeypatch)
    pre_on((5, NEW, 99995))
    moved, _, f, _ = run({board.PRE_MERGE: [card(5, head=NEW, labels=labels)]}, g=gate(comments, pushed, monkeypatch))
    assert ((5, board.MERGE_QUEUE) in moved) is passes
    assert bool(f.jobs) is not passes  # the job that made the worker ask again (Needs Input)
    assert f.failed == []


@pytest.mark.parametrize('waiver, labels', list(itertools.product(WAIVERS, LABELS)))
def test_a_new_head_in_the_merging_place_sends_no_screenshot_job_after_a_waiver(waiver, labels, monkeypatch):
    comments, pushed, passes = WAIVERS[waiver]
    f = F()
    moved = place(gate(comments, pushed, monkeypatch), f, []).run({board.STAGING: [card(5, head=NEW, labels=labels)]})
    want = board.HUMAN_REVIEW if labels else board.READY
    assert ((5, want) in moved) is passes
    assert bool(f.jobs) is not passes and f.failed == []


# -- the rework slot of the screenshot job --------------------------------------------------------

@pytest.mark.parametrize('comments, open_', [((), True), ((said(ANSWER, MINBOT_GQL),), False)])
def test_a_waiver_ends_the_screenshot_rework(comments, open_, monkeypatch):
    pr = dict(pr_read(*comments))
    monkeypatch.setattr(gatechecks, '_gql', lambda q, **v: {'repository': {'pullRequest': pr}})
    assert bool(slots.rework_open({'reason': 'shots'}, {'body': ''}, NEW, 5)) is open_


def test_a_failed_waiver_read_keeps_the_screenshot_rework(monkeypatch):
    def boom(q, **v):
        raise RuntimeError('HTTP 502')
    monkeypatch.setattr(gatechecks, '_gql', boom)
    assert slots.rework_open({'reason': 'shots'}, {'body': ''}, NEW, 5)
