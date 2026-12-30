"""tangentswarm #182: flag cards that sit too long in Needs Input, Triage, Discuss or Human Review."""
import json

import pytest

from tangentswarm import board, sitting, tslaunch, webhook
from tangentswarm import watchdog as WD

H = 3600
T0 = 1_800_000_000  # 2027-01-15


def iso(t):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(t, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def comment(body, t, who='tangentstorm'):
    return {'author': {'login': who}, 'body': body, 'createdAt': iso(t), 'url': f'https://x/c{int(t)}'}


def node(n, col, since, kind='PullRequest', repo='tangentcode/platform', comments=(), state='OPEN',
         closes=(), b=None):
    c = {'__typename': kind, 'number': n, 'title': f't{n}', 'state': state,
         'url': f'https://github.com/{repo}/pull/{n}', 'repository': {'nameWithOwner': repo},
         'comments': {'nodes': list(comments)}}
    if kind == 'PullRequest':
        c['closingIssuesReferences'] = {'nodes': [
            {'number': i, 'repository': {'nameWithOwner': repo}, 'comments': {'nodes': list(cs)}}
            for i, cs in closes]}
    opt = (b or board.DEFAULT).option[col]
    return {'id': f'I{n}', 'fieldValueByName': {'name': col, 'optionId': opt, 'updatedAt': iso(since)},
            'content': c}


class Gql:
    """A fake gql: {board number: [item nodes]}, two pages each; a board in fail raises."""
    def __init__(self, boards, fail=()):
        self.boards, self.fail, self.calls = boards, set(fail), []

    def __call__(self, q, org, n, c=None):
        self.calls.append((n, c))
        if n in self.fail:
            raise RuntimeError('rate limited')
        nodes = self.boards.get(n, [])
        page, half = (0 if c is None else 1), len(nodes) // 2
        part = nodes[:half] if page == 0 else nodes[half:]
        return {'organization': {'projectV2': {'items': {
            'nodes': part, 'pageInfo': {'hasNextPage': page == 0, 'endCursor': 'p1' if page == 0 else None}}}}}


class Sent:
    def __init__(self, ok=True):
        self.ok, self.bodies = ok, []

    def __call__(self, body, k, now):
        self.bodies.append(body)
        return self.ok, 'sent (test)'


P6 = board.BOARDS[1]


def run(gql, now, send, apply=True):
    return sitting.run(gql, now, apply=apply, send=send, hours=24)


def test_a_card_in_needs_input_past_the_threshold_is_reported_once_in_a_combined_report():
    g = Gql({4: [node(1, board.NEEDS_INPUT, T0), node(2, board.TRIAGE, T0, kind='Issue'),
                 node(3, board.NEEDS_INPUT, T0 + 2 * H), node(4, board.IN_PROGRESS, T0)],
             6: [node(7, board.HUMAN_REVIEW, T0, repo='tangentcode/tangentswarm', b=P6),
                 node(8, board.DISCUSS, T0, kind='Issue', repo='tangentcode/methodology', b=P6)]})
    s = Sent()
    lines = run(g, T0 + 25 * H, s)
    assert len(s.bodies) == 1  # one combined report for the whole run
    body = s.bodies[0]
    assert body.startswith('4 card(s) sit in Needs Input, Triage, Discuss or Human Review longer than 24 h')
    for ref in ('tangentcode/platform#1 t1: in Needs Input for 1d 1h', 'tangentcode/platform#2 t2: in Triage',
                'tangentcode/tangentswarm#7 t7: in Human Review', 'tangentcode/methodology#8 t8: in Discuss'):
        assert ref in body
    assert '#3 ' not in body and '#4 ' not in body  # under the threshold; not a watched column
    assert 'sent (test)' in lines
    run(g, T0 + 25 * H + 1800, s)
    assert len(s.bodies) == 1  # no repeats across runs
    run(g, T0 + 26 * H, s)  # #3 now crosses the threshold: only #3 is new
    assert len(s.bodies) == 2 and s.bodies[1].startswith('1 card(s)') and 'platform#3 t3' in s.bodies[1]


def test_a_card_that_moves_and_gets_stuck_again_is_reported_again():
    s = Sent()
    run(Gql({4: [node(1, board.NEEDS_INPUT, T0)]}), T0 + 25 * H, s)
    run(Gql({4: [node(1, board.HUMAN_REVIEW, T0 + 26 * H)]}), T0 + 30 * H, s)  # moved, not stuck yet
    assert len(s.bodies) == 1
    run(Gql({4: [node(1, board.HUMAN_REVIEW, T0 + 26 * H)]}), T0 + 51 * H, s)
    assert len(s.bodies) == 2 and 'in Human Review' in s.bodies[1]
    # back to Needs Input with a new entry time: a new stay
    run(Gql({4: [node(1, board.NEEDS_INPUT, T0 + 60 * H)]}), T0 + 90 * H, s)
    assert len(s.bodies) == 3 and 'in Needs Input' in s.bodies[2]


def test_a_card_with_an_unhandled_answer_from_michal_is_called_out_first():
    ans = comment('Yes, do A.', T0 + 3 * H)
    g = Gql({4: [node(1, board.NEEDS_INPUT, T0 - H),
                 node(2, board.NEEDS_INPUT, T0, comments=[comment('Use B.', T0 - 5 * H), ans])]})
    s = Sent()
    run(g, T0 + 30 * H, s)
    body = s.bodies[0].splitlines()
    assert body[0].endswith('; 1 with an answer from Michal that the swarm missed (tangentswarm #182):')
    assert body[1].startswith('- tangentcode/platform#2 t2: in Needs Input for 1d 6h. Michal answered on ')
    assert 'the swarm missed his answer. https://x/c' in body[1]
    assert 'missed' not in body[2]  # #1 has no answer


def test_an_answer_on_the_issue_the_pr_closes_counts():
    g = Gql({4: [node(1, board.NEEDS_INPUT, T0, closes=[(9, [comment('Go with A.', T0 + H)])])]})
    s = Sent()
    run(g, T0 + 30 * H, s)
    assert 'the swarm missed his answer' in s.bodies[0]


def test_only_michals_own_new_comment_is_an_answer():
    since = T0
    for c in (comment('Old answer', since - H),  # before the card entered the column
              comment('<!-- swarm-needs-input -->\n**Question on #1**', since + H),  # the swarm's own card
              comment('MERGE-READY abc', since + H), comment('@codex review', since + H),
              comment('Looks fine', since + H, who='chatgpt-codex-connector[bot]'),
              comment('+1', since + H, who='someone')):
        assert not sitting.is_answer(c, since), c['body']
    assert sitting.is_answer(comment('Yes.', since + H), since)
    assert sitting.is_answer(comment('Yes.', since + H, who='TangentStorm'), since)


# tangentswarm #1024: notes of the swarm that were posted with Michal's login
SWEEP_NOTE = ('The hourly sweep moved this plan from Active to Backlog at 6:02 AM ET because no open PR closes it.\n\n'
              'It is now in Discuss, which the launcher does not pick.')  # platform #1415: no marker


def seed(reported):
    """Write the state file as an earlier run left it. Returns its path."""
    path = sitting.state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({'reported': reported}))
    return path


@pytest.mark.parametrize('note', [
    f'The card is in Discuss on purpose.\n\n{webhook.NOTE_MARK}',
    SWEEP_NOTE,
    tslaunch.held_comment('tangentcode/tangentswarm', 7, 'the cap', 'w', '/wt'),
    tslaunch.held_comment('tangentcode/tangentswarm', 7, 'the cap', 'w', '/wt').replace(webhook.NOTE_MARK, ''),
    f'Held first start: {tslaunch.OLD_NAME} made this PR, its card and the worktree `/wt`, then the worker gate held the start.',
    'Closed by the column sweep (tangentswarm #265): merged PR #400 closes it.',
])
def test_a_swarm_note_with_michals_login_is_no_missed_answer(note):
    s = Sent()
    run(Gql({4: [node(1415, board.DISCUSS, T0, kind='Issue', comments=[comment(note, T0 + H)])]}), T0 + 26 * H, s)
    assert len(s.bodies) == 1 and 'platform#1415 t1415: in Discuss for 1d 2h.' in s.bodies[0]
    assert 'missed' not in s.bodies[0] and 'answered' not in s.bodies[0]


@pytest.mark.parametrize('words', [
    'Start the child issues first.',
    f'> {SWEEP_NOTE.splitlines()[0]}\n\nMove it back to Active.',  # he quotes the note
    'Why did the hourly sweep move this plan?',
])
def test_michals_own_comment_after_a_swarm_note_is_a_missed_answer(words):
    s = Sent()
    run(Gql({4: [node(1415, board.DISCUSS, T0, kind='Issue', comments=[
        comment(SWEEP_NOTE, T0 + H), comment(words, T0 + 2 * H)])]}), T0 + 26 * H, s)
    assert '1 with an answer from Michal that the swarm missed' in s.bodies[0]
    assert f'https://x/c{int(T0 + 2 * H)}' in s.bodies[0]  # his comment, not the note


def test_a_note_recorded_as_an_answer_does_not_hide_a_later_real_answer():
    """State from before #1024: sitting.json says "answered" for a card that had only a note."""
    s, note = Sent(), comment(SWEEP_NOTE, T0 + H)
    card = node(1415, board.DISCUSS, T0, kind='Issue', comments=[note])
    k = sitting.key(sitting.cards_from_board(Gql({4: [card]}), board.DEFAULT)[0])
    path = seed({k: sitting.ANSWERED})
    run(Gql({4: [card]}), T0 + 26 * H, s)
    assert s.bodies == []  # no second report of the same stay
    assert json.loads(path.read_text())['reported'] == {k: sitting.WAITING}
    real = node(1415, board.DISCUSS, T0, kind='Issue', comments=[note, comment('Do A.', T0 + 27 * H)])
    run(Gql({4: [real]}), T0 + 28 * H, s)
    assert len(s.bodies) == 1 and 'the swarm missed his answer' in s.bodies[0]


def test_a_real_answer_after_a_note_recorded_as_an_answer_is_reported_on_the_first_run():
    s = Sent()
    g = Gql({4: [node(1415, board.DISCUSS, T0, kind='Issue', comments=[
        comment(SWEEP_NOTE, T0 + H), comment('Do A.', T0 + 2 * H)])]})
    k = sitting.key(sitting.cards_from_board(g, board.DEFAULT)[0])
    seed({k: sitting.ANSWERED})
    run(g, T0 + 26 * H, s)
    run(g, T0 + 27 * H, s)
    assert len(s.bodies) == 1 and 'the swarm missed his answer' in s.bodies[0]


@pytest.mark.parametrize('before', [[], [comment(SWEEP_NOTE, T0 + H)]], ids=['no note', 'old note'])
def test_a_stale_read_does_not_lower_an_answer_that_another_run_reported(before):
    """Codex on PR #1028: the cards are read before the lock. Run A reads "waiting", run B reports
    the answer, then A takes the lock with its old read. The next run must not report again."""
    def read(*more):
        g = Gql({4: [node(1, board.NEEDS_INPUT, T0, comments=[*before, *more])]})
        return sitting.stuck(sitting.cards_from_board(g, board.DEFAULT), T0 + 30 * H, 24)
    s, old, new = Sent(), read(), read(comment('A.', T0 + 26 * H))
    for found in (new, old, new):
        sitting.report(found, {4}, T0 + 30 * H, apply=True, send=s, hours=24)
    assert len(s.bodies) == 1 and 'the swarm missed his answer' in s.bodies[0]


def test_an_old_record_of_a_real_answer_is_not_reported_again():
    """A plain "answered" record with no swarm note behind it is right: no repeat, also when a
    read does not show the answer or a note came after it."""
    s, ans = Sent(), comment('A.', T0 + H)
    cards = [node(1, board.NEEDS_INPUT, T0, comments=cs) for cs in ([ans], [], [ans, comment(SWEEP_NOTE, T0 + 2 * H)])]
    k = sitting.key(sitting.cards_from_board(Gql({4: cards[:1]}), board.DEFAULT)[0])
    seed({k: sitting.ANSWERED})
    for c in cards + cards[:1]:
        run(Gql({4: [c]}), T0 + 26 * H, s)
    assert s.bodies == [] and json.loads(sitting.state_path().read_text())['reported'] == {k: sitting.ANSWERED}


def test_the_worker_briefs_tell_a_worker_to_mark_its_notes():
    repo = 'tangentcode/tangentswarm'
    for text in (tslaunch.brief_text(repo, 7, 'Fix', 'b', 12, '/w'), tslaunch.pr_brief_text(repo, 12, 'b', '/w')):
        assert webhook.NOTE_RULE in text


def test_a_card_reported_as_waiting_is_reported_once_more_when_michal_answers():
    s = Sent()
    run(Gql({4: [node(1, board.NEEDS_INPUT, T0)]}), T0 + 25 * H, s)
    g = Gql({4: [node(1, board.NEEDS_INPUT, T0, comments=[comment('A.', T0 + 26 * H)])]})
    run(g, T0 + 27 * H, s)
    run(g, T0 + 40 * H, s)
    assert len(s.bodies) == 2 and 'the swarm missed his answer' in s.bodies[1]


def test_a_failed_post_is_tried_again_on_the_next_run():
    g = Gql({4: [node(1, board.NEEDS_INPUT, T0)]})
    s = Sent(ok=False)
    run(g, T0 + 25 * H, s)
    s.ok = True
    run(g, T0 + 26 * H, s)
    run(g, T0 + 27 * H, s)
    assert len(s.bodies) == 2


def test_a_dry_run_sends_nothing_and_remembers_nothing():
    g = Gql({4: [node(1, board.NEEDS_INPUT, T0)]})
    s = Sent()
    lines = run(g, T0 + 25 * H, s, apply=False)
    assert s.bodies == [] and lines[-1] == 'dry run: not sent'
    run(g, T0 + 25 * H, s)
    assert len(s.bodies) == 1


def test_a_board_whose_read_fails_keeps_its_keys():
    s = Sent()
    cards = {4: [node(1, board.NEEDS_INPUT, T0)], 6: [node(7, board.TRIAGE, T0, kind='Issue',
                                                       repo='tangentcode/tangentswarm', b=P6)]}
    run(Gql(cards), T0 + 25 * H, s)
    lines = run(Gql(cards, fail={6}), T0 + 26 * H, s)
    assert lines[0] == 'Project 6 not read: RuntimeError: rate limited'
    run(Gql(cards), T0 + 27 * H, s)
    assert len(s.bodies) == 1  # #7 was not forgotten while board 6 was not read


def test_closed_cards_other_repos_and_cards_without_a_status_time_are_skipped():
    n = node(5, board.NEEDS_INPUT, T0)
    n['fieldValueByName'].pop('updatedAt')
    g = Gql({4: [node(1, board.NEEDS_INPUT, T0, state='CLOSED'), n,
                 node(2, board.NEEDS_INPUT, T0, repo='someone/else'),
                 {'id': 'D', 'fieldValueByName': None, 'content': {'__typename': 'DraftIssue'}}]})
    s = Sent()
    lines = run(g, T0 + 25 * H, s)
    assert s.bodies == [] and lines == ['0 card(s) past 24 h, nothing new']


def test_the_threshold_is_one_config_value():
    from tangentswarm import config
    assert config.get('sitting', 'hours') == 24 and sitting.HOURS == 24


def test_the_report_goes_to_the_stall_webhook_or_wakes_swarmbot(monkeypatch):
    from tangentswarm import stall, webhook
    posted = []
    answers = iter([True, False, False])

    def post_wake(payload, url_file=None, key_file=None, background=True):
        assert background is False  # it waits for the answer (Codex on PR #194)
        posted.append((url_file, payload))
        return next(answers)
    monkeypatch.setattr(webhook, 'post_wake', post_wake)
    assert sitting.deliver('report', 'k1', T0) == (True, f'no stall webhook ({stall.STALL_URL_FILE}): swarmbot woken')
    assert posted[0][0] == webhook.WAKE_URL_FILE and posted[0][1]['why'] == 'report'
    ok, note = sitting.deliver('report', 'k2', T0)  # the swarmbot wake POST failed
    assert ok is False and 'the swarmbot wake POST failed' in note
    stall.STALL_URL_FILE.write_text('https://example.test/stall\n')
    assert sitting.deliver('report', 'k3', T0)[0] is False
    assert posted[2][0] == stall.STALL_URL_FILE and posted[2][1]['kind'] == 'sitting'


def test_with_no_url_at_all_the_cards_are_not_marked_and_the_next_run_tries_again():
    """Codex on PR #194: the fallback swarmbot wake must be delivered before the keys are
    saved. No stall URL and no wake URL: the real deliver fails and nothing is marked."""
    g = Gql({4: [node(1, board.NEEDS_INPUT, T0)]})
    lines = sitting.run(g, T0 + 25 * H, apply=True, hours=24)
    assert 'the swarmbot wake POST failed' in lines[-1]
    assert not sitting.state_path().exists()  # nothing saved
    s = Sent()
    run(g, T0 + 26 * H, s)
    assert len(s.bodies) == 1


def test_the_watchdog_runs_it_at_startup_and_then_every_hour():
    calls = []
    w = WD.Watchdog(g={'gql': None}, sitting=lambda now: calls.append(now) or ['x'], out=lambda line: None,
                    panes=object())
    assert w.sitting_tick(T0) == ['x']
    assert w.sitting_tick(T0 + sitting.EVERY - 1) == []
    assert w.sitting_tick(T0 + sitting.EVERY) == ['x']
    assert calls == [T0, T0 + sitting.EVERY]
