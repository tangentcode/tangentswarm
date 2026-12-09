"""tangentswarm #156: the Needs Input question goes on the PR card, stands on its own, names a
conflict with main, and a brief-only PR body gets a summary. No network: gh and GraphQL are fakes."""
import pytest

from tangentswarm import brief, questioncard as qc
from tangentswarm.stophook import QUESTION_MARK

PR = dict(title='Badge colors', body='', mergeable='MERGEABLE', issues={588: 'Old badge colors'})
Q = ('The badge can use the old colors or the new ones. Old: no change for users. New: matches the '
     'design doc, but the screenshots change. I pick new.')


def test_the_comment_stands_on_its_own():
    b = qc.body(QUESTION_MARK, 589, Q, PR, [588])
    assert b.startswith(QUESTION_MARK)
    assert '**What this PR is for:** PR #589: Badge colors. It fixes issue #588 (Old badge colors).' in b
    assert '> The badge can use the old colors' in b and 'I pick new.' in b
    assert 'issue #588 and PR #589' in b and 'move the card back to In Progress' in b
    assert 'conflict' not in b.lower()
    assert '**What this PR is for:** PR #7.' in qc.body(QUESTION_MARK, 7, Q, {}, [])  # a failed read still says the PR


def test_a_conflict_with_main_is_named_with_who_fixes_it():
    b = qc.body(QUESTION_MARK, 589, Q, PR, [588], conflict=True)
    assert '**Merge conflict:** PR #589 also conflicts with main. The worker will fix the conflict after your answer' in b


def test_a_blocker_uses_the_same_shape():
    b = qc.body('M', 12, 'staging is down', PR, [], kind='blocker', how='reported with report_status')
    assert '**The worker is blocked on #12** (the card is in Needs Input; reported with report_status).' in b
    assert '**The blocker:**\n\n> staging is down' in b and 'this question is on PR #12' in b


def test_targets_are_the_issue_and_the_pr_each_with_its_own_key():
    assert qc.targets(589, [588, 590]) == [('issue', 588, ''), ('pr', 589, ':pr589')]
    assert qc.targets(12, []) == [('pr', 12, '')]
    assert qc.comment_argv('pr', 12, 'o/r', 'x') == ['gh', 'pr', 'comment', '12', '-R', 'o/r', '--body', 'x']


@pytest.mark.parametrize('q, pointer', [
    ('see the issue', True), ('See #588.', True), ('Please read the brief', True),
    ('see https://github.com/tangentcode/platform/issues/588', True), ('Look at the ticket comments', True),
    ('See the issue. Read the brief!', True), ('see #588; see the PR', True), ('', False),
    ('Which port, 80 or 8080?', False), (Q, False),
    ('See the issue for context. Should we use port 80 or 8080? I recommend 8080.', False),  # Codex on PR #159
    ('see the issue: which port, 80 or 8080?', False), ('Read the brief. Old or new colors? I pick new.', False),
    ('See: ' + 'the badge can use old or new colors; old changes nothing, new changes shots. ' * 3, False),
])
def test_a_question_that_only_points_elsewhere(q, pointer):
    assert qc.pointer_only(q) is pointer


@pytest.mark.parametrize('body, only', [
    ('', True), ('Fixes #588', True), ('Fixes #588\n\n' + brief.section('the brief'), True),
    ('Closes tangentcode/platform#588.\n' + brief.section('b'), True),
    ('Fixes #588\n\nThe badge gets new colors.\n\n' + brief.section('b'), False),
    (qc.SUMMARY_MARK + '\n## Summary\n\nx\nFixes #588\n' + brief.section('b'), False),
])
def test_brief_only_bodies(body, only):
    assert qc.brief_only(body) is only


def test_a_brief_only_body_gets_a_summary_at_the_top():
    ran = []
    body = 'Fixes #588\n\n' + brief.section('the brief')
    assert qc.summarize(589, dict(PR, body=body), [588], 'o/r', ran.append) == 'wrote'
    (argv,) = ran
    assert argv[:5] == ['gh', 'api', '-X', 'PATCH', 'repos/o/r/pulls/589'] and argv[5] == '-f'
    new = argv[6][len('body='):]
    assert new.startswith(qc.SUMMARY_MARK + '\n## Summary\n\nPR #589: Badge colors. It fixes issue #588')
    assert 'The worker has a question for Michal' in new and new.endswith(body)
    assert brief.has_brief(new) and not qc.brief_only(new)  # once only
    ran.clear()
    assert qc.summarize(589, dict(PR, body='Fixes #588\n\nReal text.'), [588], 'o/r', ran.append) is None
    assert qc.summarize(589, {}, [588], 'o/r', ran.append) is None and ran == []  # unread body: no edit


def test_conflicts():
    never = lambda wt, head: pytest.fail('no git when GitHub knows')  # noqa: E731
    assert qc.conflicts({'mergeable': 'CONFLICTING'}, 'wt', 'a' * 40, never) is True
    assert qc.conflicts({'mergeable': 'MERGEABLE'}, 'wt', 'a' * 40, never) is False
    assert qc.conflicts({'mergeable': 'UNKNOWN'}, 'wt', 'a' * 40, lambda wt, h: False) is True
    assert qc.conflicts({}, 'wt', 'a' * 40, lambda wt, h: True) is False
    assert qc.conflicts({}, 'wt', 'uncommitted changes', never) is False  # no pushed head: unknown

    def boom(wt, head):
        raise OSError('no git')
    assert qc.conflicts({'mergeable': 'UNKNOWN'}, 'wt', 'a' * 40, boom) is False


def test_info_reads_the_pr_and_never_raises():
    seen = []

    def gql(q, **v):
        seen.append(v)
        return {'repository': {'pullRequest': {'title': 'T', 'body': 'B', 'mergeable': 'CONFLICTING',
                'closingIssuesReferences': {'nodes': [{'number': 588, 'title': 'I'}]}}}}
    assert qc.info({'gql': gql}, 589, 'o/r') == dict(title='T', body='B', mergeable='CONFLICTING', issues={588: 'I'})
    assert seen == [dict(owner='o', name='r', n=589)]

    def down(q, **v):
        raise RuntimeError('502')
    assert qc.info({'gql': down}, 589, 'o/r') == {} and qc.info({}, 589, 'o/r') == {}


@pytest.mark.parametrize('q, nothing', [
    # tangentswarm #442: platform #811's status report and #819's handoff note ask nothing
    ('Merged main as 12bc8fb6, staged it onto work as 348b0f19. 114 tests pass.', True),
    ('Done. Handed off at abc1234; Codex is clean and CI passed.', True),
    ('MERGE-READY 0123456789abcdef0123456789abcdef01234567', True),
    ('', False), ('Which port, 80 or 8080?', False), (Q, False),
    ('Port 80 or 8080. I pick 8080. Please confirm.', False),
    ('The spec names two ports. I need your decision: 80 or 8080. I pick 8080.', False),
    ('Should we keep the old badge colors. I pick new.', False),
    ('Two ways: options: (a) keep it, (b) drop it. I pick (b).', False),
    ('Let me know if the new colors are fine.', False),
    ('Old colors change nothing; new colors match the doc. I recommend new.', False),
])
def test_text_with_no_question_asks_nothing(q, nothing):
    assert qc.asks_nothing(q) is nothing


# tangentswarm #449: platform #826's merge and test report. Its only open point is a follow-up.
REPORT_826 = ('Merged main into the branch. New head eb1ccfdc; the conflicts are resolved.\n\n'
              '42/42 Node and 45/45 Vitest pass.\n\n**Possible follow-up**\n'
              'Making the two share one kernel needs a decision, so I did not change it in this merge.')


@pytest.mark.parametrize('q, nothing', [
    (REPORT_826, True),
    (REPORT_826.replace('**Possible follow-up**\n', '**Possible follow-up**: '), True),
    (REPORT_826.replace('**Possible follow-up**\n', 'Follow-up: '), True),
    (REPORT_826.replace('**Possible follow-up**\n', '## Out of scope\n'), True),
    (REPORT_826.replace('**Possible follow-up**\n', ''), True),  # "so I did not change it"
    ('Tests pass. The kernel needs a decision, but it is a separate decision and not part of this PR.', True),
    # a follow-up section ends at the next heading; a label paragraph at the next blank line
    ('## Out of scope\nThe kernel needs a decision.\n\n## Next\nPlease decide which port to use.', False),
    ('Follow-up: the kernel needs a decision.\n\nPlease confirm the merge.', False),
    ('Step 2 needs a decision. I did not change it until you decide.', False),  # it still waits
    ('Step 2 needs your decision.', False),
    ('**Possible follow-up**\nShould the two share one kernel?', False),  # a "?" still asks
    # Codex on #456: a deferred change that waits for Michal still asks
    ('I did not change the API because it needs your decision.', False),
    ('I did not change the API; it needs a decision.', False),
    ('I did not change the API, so it needs a decision.', False),  # not limited to this merge
    ('**Possible follow-up**\nThe kernel needs your decision before this merges.', False),
    ('## Out of scope\nPlease confirm the kernel plan.', False),
    ('Out of scope: you decide which port we use.', False),
    ('Follow-up: Michal needs a decision on the kernel.', False),
    ('The kernel needs a decision, so I did not touch it in this PR.', True),
])
def test_a_follow_up_that_is_not_part_of_the_pr_asks_nothing(q, nothing):
    assert qc.asks_nothing(q) is nothing


# tangentswarm #463, platform #706: a finish summary was posted whole as "the question", cut
# mid-word at the front. The only ask was in its "Not in this PR" follow-up list.
from tangentswarm.stophook import WAITING_RE  # noqa: E402

SAVE = "The editor reads the take with its own code. Then it saves with the editor's own save. "
SUMMARY_706 = ("Merged main; new head 9a22822. " + SAVE * 40 + "\n\n"
               "Tests: 35 api/ts, 58 Python, 77 svc/mcp, 79 editor pass.\n\nChecked in the real app.\n\n"
               "**Not in this PR (the follow-ups we agreed)**\n"
               "- **A word-timings tool needs a decision from Michal.** It waits until that rule changes.\n"
               "- **Hide muted:** it is a view setting in the URL hash, not in the file.\n"
               "- **Split a long take into lines:** this waits for #160.")
OPTIONS = "Step 2 has two ways:\n- A: port 80, needs root.\n- B: port 8080, no root.\n\nI pick B. Port 80 or 8080?"
LONG_ASK = "Step 1 is done. " * (qc.QUESTION_MAX // 16 + 10) + "\n\n" + OPTIONS + "\n\n**Follow-ups**\n- tidy the docs"


@pytest.mark.parametrize('text, want', [
    (SUMMARY_706, None),                                             # its only ask is a follow-up
    ('Done. Tests pass.\n\n- **Follow-up:** the kernel needs a decision.', None),        # a follow-up label
    ('Done. Tests pass.\n\n## Out of scope\nThe kernel needs a decision.', None),
    ('Tests pass. See https://x.test/a?b=1', None),                  # the "?" of a URL does not ask
    (OPTIONS, OPTIONS),                                              # short: whole
    ('Step 1 is pushed. Step 2 needs your decision.', 'Step 1 is pushed. Step 2 needs your decision.'),
    ('Port 80 or 8080?\n\n## Out of scope\nThe docs.', 'Port 80 or 8080?'),  # a follow-up after the ask is dropped
    ('Done.\n\n**Follow-ups**\n- the docs\n\n## Question\nPort 80 or 8080?', 'Done.\n\n## Question\nPort 80 or 8080?'),
])
def test_question_part_drops_follow_ups_and_keeps_a_short_question_whole(text, want):
    assert qc.question_part(text, WAITING_RE) == want


def test_a_long_summary_gives_only_the_part_that_asks_with_its_options():
    part = qc.question_part(LONG_ASK, WAITING_RE)
    assert part == qc.CUT + '\n\n' + OPTIONS
    assert len(part) < qc.QUESTION_MAX and 'Step 1 is done' not in part and 'tidy' not in part
    ask = qc.question_part("Done. " * qc.QUESTION_MAX + "\n\nWhich way should I go:\n- A: old\n- B: new\n\nOld or new?",
                           WAITING_RE)
    assert ask == qc.CUT + '\n\nWhich way should I go:\n- A: old\n- B: new\n\nOld or new?'  # the options after a "...:"


def test_quote_cuts_at_a_line_boundary_never_mid_word():
    text = '\n'.join(f'line {i}: ' + ' '.join(['word'] * 20) for i in range(400))
    lines = text.splitlines()
    q = qc.quote(text)
    out = [l[2:] for l in q.splitlines()]
    assert out[0] == qc.CUT and all(l in lines for l in out[1:])  # whole lines only
    assert out[-1] == lines[-1] and len('\n'.join(out)) <= qc.QUOTE_MAX + len(qc.CUT) + 1
    assert qc.quote('short\ntext') == '> short\n> text'


def test_quote_keeps_the_question_when_it_is_not_at_the_end():
    lines = ['Old or new?'] + [f'note {i}: ' + ' '.join(['word'] * 30) for i in range(200)]
    out = [l[2:] for l in qc.quote('\n'.join(lines), limit=500).splitlines()]
    assert out[0] == 'Old or new?' and out[-1] == qc.CUT and all(l in lines for l in out[:-1])
    lines = [f'note {i}: ' + ' '.join(['word'] * 30) for i in range(50)] + ['Old or new?'] + ['I pick new.']
    out = [l[2:] for l in qc.quote('\n'.join(lines), limit=500).splitlines()]
    assert out[0] == qc.CUT and out[-2:] == ['Old or new?', 'I pick new.']


def test_quote_cuts_one_long_line_at_a_word_boundary():
    out = qc.quote('abcdefgh ' * 1000, limit=100)
    assert out.startswith('> ' + qc.CUT + ' abcdefgh ') and len(out) <= 102 and out.endswith('abcdefgh')
    out = qc.quote('Old ' * 100 + 'or new?\n' + 'note\n' * 200, limit=100).splitlines()
    assert out[0].startswith('> ' + qc.CUT + ' Old') and out[0].endswith('or new?') and out[1] == '> ' + qc.CUT
    assert qc.tail_words('one two three', 9) == 'three' and qc.tail_words('one two', 20) == 'one two'


# Codex on #464: a heading that asks is the question, even with nothing under it, and after a
# follow-up section.
PAD = "Step 1 is done. " * (qc.QUESTION_MAX // 16 + 10)


@pytest.mark.parametrize('text, want', [
    ('Done.\n\n## Follow-ups\n- docs\n\n## Should I use port 80 or 8080?', 'Done.\n\n## Should I use port 80 or 8080?'),
    ('## Follow-ups\n- docs\n## Should I use port 80 or 8080?', '## Should I use port 80 or 8080?'),
    ('Done.\n\n## Follow-ups\n- docs\n\n## Step 2 needs your decision', 'Done.\n\n## Step 2 needs your decision'),
    ('Done.\n\n## Follow-ups\n- docs\n\n## Port 80 or 8080?\nI pick 8080. Port 80 or 8080?',
     'Done.\n\n## Port 80 or 8080?\nI pick 8080. Port 80 or 8080?'),
    (PAD + '\n\n## Follow-ups\n- docs\n\n## Should I use port 80 or 8080?', qc.CUT + '\n\n## Should I use port 80 or 8080?'),
])
def test_a_heading_that_asks_is_the_question(text, want):
    assert qc.question_part(text, WAITING_RE) == want


# Codex on #464: the options, the worker's pick and the ask stay together across paragraphs.
CHOICE = 'Options:\n- A: port 80, needs root.\n- B: port 8080, no root.\n\nI recommend B to avoid requiring root.\n\nShould I use A or B?'


@pytest.mark.parametrize('tail, want', [
    (CHOICE, CHOICE),                                                    # "Options:" is a heading line
    (CHOICE.replace('Options:\n', 'Two ways to do step 2:\n'), CHOICE.replace('Options:\n', 'Two ways to do step 2:\n')),
    ('Two ways:\n\n- A: old\n- B: new\n\nMy pick is B.\n\nOld or new?', 'Two ways:\n- A: old\n- B: new\n\nMy pick is B.\n\nOld or new?'),
    ('Old or new?\n\nI pick new.\n\nThe docs are done.', 'Old or new?\n\nI pick new.'),   # the pick after the ask
    ('Which one should I use:\n- A: old\n- B: new\n\nI pick B.', 'Which one should I use:\n- A: old\n- B: new\n\nI pick B.'),
])
def test_a_long_summary_keeps_the_options_and_the_pick_with_the_ask(tail, want):
    part = qc.question_part(PAD + '\n\nThe build is green.\n\n' + tail + '\n\nPort 80 or 8080?', WAITING_RE)
    assert part.startswith(qc.CUT + '\n\n' + want) and 'Step 1 is done' not in part
    assert 'The build is green' not in part


# Codex on #464: a follow-up heading stays a follow-up heading even when it asks.
@pytest.mark.parametrize('text', [
    'Done. Tests pass.\n\n## Future work needs a decision\n- Choose a replacement API later.',
    'Done. Tests pass.\n\n## Follow-ups: should I add a cache later?\n- A cache for the board.',
    'Done. Tests pass.\n\n**Out of scope: needs a decision**\n- The kernel.',
    'Done. Tests pass.\n\nNot in this PR, needs a decision:\n- The kernel.',
    PAD + '\n\n## Future work needs a decision\n- Choose a replacement API later.',
])
def test_a_follow_up_heading_that_asks_is_still_a_follow_up(text):
    assert qc.question_part(text, WAITING_RE) is None
