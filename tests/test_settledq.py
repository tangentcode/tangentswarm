"""tangentswarm #976: a Needs Input question is answered by a move of the card out of Needs Input,
or by an answer on a linked tangentswarm ticket (settledq). Platform #1380 stayed held in Auto
Review on a question that was answered on tangentswarm #944. GitHub is a fake: no network."""
import json
import re

import pytest

from tangentswarm import advance as A, board, gqlmeter, localcfg, settledq as S
from tangentswarm.stophook import QUESTION_MARK

PLAT, TS = localcfg.MAIN_REPO, localcfg.SWARM_REPO
H = 'a' * 40
NI, IP, AR = board.NEEDS_INPUT, board.IN_PROGRESS, board.AUTO_REVIEW
HELD = 'issue #83 has an unanswered question for Michal'
ME = {'__typename': 'User', 'login': localcfg.HUMAN_LOGIN}
MINBOT = {'__typename': 'Bot', 'login': 'tangentcode-minbot'}
METHBOT = {'__typename': 'Bot', 'login': 'methbot'}
BEFORE, ASKED, LATER, LAST = (f'2026-12-29T0{h}:00:00Z' for h in (1, 2, 5, 6))


def move(at, frm, to, who=ME, repo=PLAT):
    return {'createdAt': at, 'actor': who, 'previousStatus': frm, 'status': to, 'project': {'id': board.for_repo(repo).id}}


def say(body, at=LATER, who=ME):
    return {'author': who, 'body': body, 'createdAt': at}


def ask(at=ASKED, text='How do you want to end it?'):
    return say(f'{QUESTION_MARK}\n{text}', at)


class GH:
    """GitHub with one PR (#1380, closes #83) whose issue ends in a question."""

    def __init__(self, moves=(), comments=(), tickets=None, xrefs=(), issue_body='', repo=PLAT, asked=ASKED, **pr):
        self.repo, self.moves, self.tickets, self.xrefs = repo, list(moves), tickets or {}, xrefs
        self.issue_body, self.fail, self.queries, self.more = issue_body, {}, [], None
        self.pr = dict({'number': 1380, 'state': 'OPEN', 'isDraft': False, 'headRefOid': H, 'body': 'Fixes #83',
                        'repository': {'nameWithOwner': repo}, 'comments': {'nodes': list(comments)},
                        'closingIssuesReferences': {'nodes': [{'number': 83, 'comments': {'nodes': [ask(asked)]}}]}}, **pr)

    def __call__(self, q, **v):
        kind = 'facts' if q == S.FACTS_Q else 'tickets' if 'issueOrPullRequest' in q else 'pr'
        self.queries.append(kind)
        if self.fail.get(kind):
            raise self.fail[kind]
        if kind == 'facts':
            assert (f"{v['owner']}/{v['name']}", v['n']) == (self.repo, 1380)
            return {'repository': {'pullRequest': {
                'cardMoves': {'nodes': self.moves},
                'xrefs': {'nodes': [{'source': {'number': k, 'repository': {'nameWithOwner': r}}} for r, k in self.xrefs]},
                'closingIssuesReferences': {'nodes': [{'number': 83, 'body': self.issue_body, 'comments': {'nodes': []},
                                                       'repository': {'nameWithOwner': self.repo}},
                                                      self.more]}}}}
        if kind == 'tickets':
            asked = [int(k) for k in re.findall(r'issueOrPullRequest\(number:(\d+)', q)]
            if any(k not in self.tickets for k in asked):
                raise RuntimeError('Could not resolve to an issue or pull request')
            return {'repository': {f't{k}': self.tickets[k] for k in asked}}
        return {'repository': {'p': self.pr}}

    def held(self):
        return A.open_question(A.codex_details(self, 1380, self.repo), self.repo)


def ticket(n, *comments, title='', body=''):
    return {n: {'number': n, 'title': title, 'body': body, 'comments': {'nodes': list(comments)}}}


# -- the card left Needs Input ----------------------------------------------------------------

@pytest.mark.parametrize('who', [ME, MINBOT])
def test_a_move_out_of_needs_input_after_the_question_answers_it(who):
    """The moves of platform #1380: asked 9:03 PM, minbot moved the card at 12:25 AM ET."""
    gh = GH([move(BEFORE, AR, NI), move(LATER, NI, IP, who), move(LAST, IP, AR)])
    assert gh.held() is None
    assert gh.queries == ['pr', 'facts']  # the moves answer it: no ticket is read


def test_a_question_after_the_last_move_out_stays_open():
    assert GH([move(BEFORE, NI, IP), move(LAST, IP, AR)]).held() == HELD
    assert GH([move(ASKED, NI, IP)]).held() == HELD  # the same second: not known to be later


def test_a_newer_question_on_the_pr_stays_open():
    """The post on the issue failed, so its last question is older than the one on the PR."""
    assert GH([move(LATER, NI, IP)], comments=[ask(LAST)]).held() == HELD


@pytest.mark.parametrize('moves', [
    [],
    [move(LATER, NI, IP, {'__typename': 'User', 'login': 'someone'})],
    [move(LATER, NI, IP, {'__typename': 'User', 'login': 'tangentcode-minbot'})],  # a look-alike user
    [move(LATER, NI, IP, METHBOT)],                       # the owner bot of another board
    [move(LATER, NI, IP, None)],
    [move(LATER, NI, IP, repo=TS)],                       # the card of another project
    [move(LATER, NI, board.BLOCKED)],                     # a hold is no answer
    [move(LATER, NI, 'Parked')],                          # the old name of Blocked
    [move(LATER, NI, board.BLOCKED), move(LAST, board.BLOCKED, IP)],
    [move(LATER, NI, IP), move(LAST, IP, NI)],            # it went back
    [move(LAST, IP, NI), move(LATER, NI, IP)],            # the same, out of order
    [move(LATER, IP, AR)],                                # it was not in Needs Input
])
def test_other_moves_leave_the_question_open(moves):
    assert GH(moves).held() == HELD


def test_the_owner_bot_of_project_6_moves_its_own_cards():
    assert GH([move(LATER, NI, IP, METHBOT, TS)], repo=TS).held() is None
    assert GH([move(LATER, NI, IP, MINBOT, TS)], repo=TS).held() == HELD


# -- an answer on a linked tangentswarm ticket ------------------------------------------------

ANSWER = 'Answer: option A.\n\nI am also resuming platform #1380.'


@pytest.mark.parametrize('kw', [
    dict(comments=[say('See tangentswarm #944.', BEFORE, MINBOT)]),
    dict(issue_body=f'Waits for {TS}#944'),
    dict(body=f'Fixes #83\nhttps://github.com/{TS}/pull/944'),
    dict(xrefs=[(TS, 944)]),
])
def test_an_answer_on_a_linked_ticket_answers_it(kw):
    assert GH(tickets=ticket(944, say(ANSWER)), **kw).held() is None


def test_an_answer_on_a_ticket_with_no_link_leaves_it_open():
    gh = GH(tickets=ticket(944, say(ANSWER)), xrefs=[(PLAT, 944)], body='Fixes #83, see #944')
    assert gh.held() == HELD and 'tickets' not in gh.queries  # platform #944 is another ticket


@pytest.mark.parametrize('t, held', [
    (ticket(944, say('Answer: A.'), body='The gate holds platform#1380.'), None),
    (ticket(944, say('Answer: A.'), title='Stuck: platform #83'), None),
    (ticket(944, ask(text='May platform #1380 go on?'), say('Answer: A.')), None),
    (ticket(944, say(ANSWER, who=METHBOT)), None),
    (ticket(944, say(ANSWER, who=MINBOT)), None),
    (ticket(944, say(ANSWER, BEFORE)), HELD),                            # older than the question
    (ticket(944, say('Answer: A.')), HELD),                              # it names no PR
    (ticket(944, ask(text='A or B?'), say('Answer: A.'), body='platform #1380'), HELD),  # another question
    (ticket(944, say('Answer: A. As in #1380 and minbot#1380.')), HELD),  # the same number in other repos
    (ticket(944, say('Answer: platform #13800.')), HELD),
    (ticket(944, say('platform #1380 is still held.')), HELD),           # a note
    (ticket(944, say(ANSWER, who={'__typename': 'User', 'login': 'x'})), HELD),
    (ticket(944, say('<!-- swarm-brief -->\n' + ANSWER)), HELD),
])
def test_which_comment_on_the_ticket_is_the_answer(t, held):
    assert GH(tickets=t, xrefs=[(TS, 944)]).held() == held


OTHER = 'issue #84 has an unanswered question for Michal'


def two_issues(gh, repo=PLAT, n=84):
    """The PR closes a second issue with its own question."""
    gh.pr['closingIssuesReferences']['nodes'].append(
        {'number': n, 'repository': {'nameWithOwner': repo}, 'comments': {'nodes': [ask()]}})
    gh.more = {'number': n, 'body': '', 'comments': {'nodes': []}, 'repository': {'nameWithOwner': repo}}
    return gh


@pytest.mark.parametrize('t, held', [
    (ticket(944, say('Answer: platform #83 use option A.')), OTHER),
    (ticket(944, say('Answer: platform #84 use option A.')), HELD),
    (ticket(944, say('Answer: platform #1380, issue platform #83: option A.')), OTHER),
    (ticket(944, say('Answer: platform #83 and #84: option A.')), None),
    (ticket(944, say(ANSWER)), None),                                     # the PR: every question
    (ticket(944, ask(text='For platform #1380: which?'), say('Answer: platform #83: A.')), OTHER),
    (ticket(944, ask(text='For platform #83: which?'), say('Answer: A.')), OTHER),
    (ticket(944, say('Answer: platform #83: A.'), say('Answer: platform #84: B.', LAST)), None),
])
def test_an_answer_for_one_issue_leaves_the_other_issue_open(t, held):
    """Codex on PR #979: an answer that named #83 also released the question of #84."""
    assert two_issues(GH(tickets=t, xrefs=[(TS, 944)])).held() == held


def test_two_closing_issues_with_one_number_in_two_repos():
    gh = two_issues(GH(tickets=ticket(944, say('Answer: platform #83: A.')), xrefs=[(TS, 944)]), TS, 83)
    assert gh.held() == HELD  # tangentswarm #83 is still open
    gh.tickets = ticket(944, say('Answer: platform #83 and tangentswarm #83: A.'))
    assert gh.held() is None
    assert 'nodes{number repository{nameWithOwner} comments(last:1)' in A.CODEX_FIELDS


@pytest.mark.parametrize('text, want', [
    ('#83', {(TS, 83)}), ('Answer: #83', {(TS, 83)}), ('see #83, #84 and #85', {(TS, 83), (TS, 84), (TS, 85)}),
    ('(#83)', {(TS, 83)}), ('the PR #83', {(TS, 83)}), ('Done.\n#83 is next', {(TS, 83)}),
    ('platform#83', {(PLAT, 83)}), ('Platform #83', {(PLAT, 83)}), ('platform PR #83', {(PLAT, 83)}),
    ('**platform** #83', {(PLAT, 83)}), ('platform #82, #83', {(PLAT, 82), (PLAT, 83)}),
    (f'{PLAT} #83', {(PLAT, 83)}), (f'https://github.com/{PLAT}/issues/83#issuecomment-5', {(PLAT, 83)}),
    # a repo that no board has is never this repo
    ('un-owner/un-repo #83 is fixed', {('un-owner/un-repo', 83)}),
    ('un-owner/un-repo#83', {('un-owner/un-repo', 83)}),
    ('un-owner/un-repo issue #83', {('un-owner/un-repo', 83)}),
    ('un-owner/un-repo pull request #83', {('un-owner/un-repo', 83)}),
    ('`un-owner/un-repo` #83', {('un-owner/un-repo', 83)}),
    ('un-owner/un-repo: #83', {('un-owner/un-repo', 83)}),
    ('un-owner/un-repo\n#83', {('un-owner/un-repo', 83)}),
    ('un-owner/un-repo #82, #83 and #84', {('un-owner/un-repo', k) for k in (82, 83, 84)}),
    ('https://github.com/un-owner/un-repo/pull/82, #83', {('un-owner/un-repo', 82), ('un-owner/un-repo', 83)}),
    ('un-repo #83', set()), ('un-repo#83', set()), ('un-repo issue #83', set()), ('un-repo #82, #83', set()),
    ('it&#83;s', set()), ('https://example.com/a#83', {('//example.com/a', 83)}),
])
def test_a_number_is_never_moved_to_another_repo(text, want):
    """Codex on PR #979: "un-owner/un-repo #83" was read as tangentswarm #83."""
    assert S.refs(text, TS) == want


def test_a_short_name_of_two_board_repos_names_none(monkeypatch):
    monkeypatch.setattr(board, 'all_repos', lambda: (PLAT, TS, 'elsewhere/platform'))
    assert S.refs('platform #83', TS) == set()
    assert S.refs(f'{PLAT} #83, elsewhere/platform #84', TS) == {(PLAT, 83), ('elsewhere/platform', 84)}


@pytest.mark.parametrize('answer, held', [
    ('Answer: un-owner/un-repo #83 is fixed.', HELD), ('Answer: un-repo #83 is fixed.', HELD), ('Answer: #83: A.', None)])
def test_the_same_number_in_an_unknown_repo_leaves_a_project_6_question_open(answer, held):
    assert GH(tickets=ticket(944, say(answer)), xrefs=[(TS, 944)], repo=TS).held() == held


def test_one_missing_ticket_does_not_hide_the_others():
    gh = GH(tickets=ticket(944, say(ANSWER)), xrefs=[(TS, 944), (TS, 99999)])
    assert gh.held() is None and gh.queries == ['pr', 'facts', 'tickets', 'tickets', 'tickets']


# -- the reads --------------------------------------------------------------------------------

@pytest.mark.parametrize('kind', ['facts', 'tickets'])
def test_a_failed_read_keeps_the_hold_and_the_next_read_tries_again(kind):
    gh = GH([] if kind == 'tickets' else [move(LATER, NI, IP)], tickets=ticket(944, say(ANSWER)), xrefs=[(TS, 944)])
    gh.fail[kind] = RuntimeError('HTTP 502')
    assert gh.held() == HELD
    gh.fail.clear()
    assert gh.held() is None


@pytest.mark.parametrize('kind', ['facts', 'tickets'])
def test_a_rate_limit_is_raised(kind, monkeypatch):
    class Limited(Exception):
        pass
    monkeypatch.setattr(gqlmeter, 'limited', lambda e: isinstance(e, Limited))
    gh = GH(xrefs=[(TS, 944)])
    gh.fail[kind] = Limited()
    with pytest.raises(Limited):
        gh.held()


@pytest.mark.parametrize('pr', [
    {'closingIssuesReferences': {'nodes': [{'number': 83, 'comments': {'nodes': [say('ok')]}}]}},
    {'isDraft': True}, {'state': 'MERGED'}, {'body': '## Question for Michal\nA or B?'},
])
def test_no_extra_read_when_no_issue_question_holds_the_pr(pr):
    gh = GH([move(LATER, NI, IP)], **pr)
    gh.held()
    assert gh.queries == ['pr']


def test_a_body_question_is_not_answered_by_a_move():
    gh = GH([move(LATER, NI, IP)], body='## Question for Michal\nA or B?')
    assert gh.held() == 'the PR body has an open question for Michal'


def test_the_facts_survive_the_shared_cache():
    """prcache keeps the read as JSON."""
    for gh in (GH([move(LATER, NI, IP)]), GH(tickets=ticket(944, say(ANSWER)), xrefs=[(TS, 944)])):
        assert A.open_question(json.loads(json.dumps(A.codex_details(gh, 1380, PLAT))), PLAT) is None


# -- tangentswarm #1053: answers older than the first read ------------------------------------

def t(minute):
    """minute after the question, as an ISO time (the question is at minute 0)."""
    return f'2026-12-29T{2 + minute // 60:02}:{minute % 60:02}:00Z'


CW = int(re.search(r'\n comments\(last:(\d+)\)', A.CODEX_FIELDS).group(1))      # the comments of the first read
MW = int(re.search(r'cardMoves: timelineItems\(last:(\d+)', S.FACTS_Q).group(1))  # its card moves


def notes(frm, count):
    return [say('a note', t(frm + k), {'__typename': 'Bot', 'login': 'github-actions'}) for k in range(count)]


def other_moves(frm, count, repo=PLAT):
    return [move(t(frm + k), *((IP, AR) if k % 2 else (AR, IP)), repo=repo) for k in range(count)]


class Long(GH):
    """GH that gives the last comments and card moves first, and the older ones in pages. A cursor
    is c<index> of the first node of a page."""

    def __init__(self, moves=(), comments=(), **kw):
        super().__init__(moves, comments, **kw)
        self.comments, self.page_head = list(comments), H

    def conn(self, nodes, q, what):
        m = re.search(what + r'\(last:(\d+)(?:,before:"c(\d+)")?', q)
        end = len(nodes) if m.group(2) is None else int(m.group(2))
        start = max(0, end - int(m.group(1)))
        return {'nodes': nodes[start:end], 'pageInfo': {'hasPreviousPage': start > 0, 'startCursor': f'c{start}'}}

    def __call__(self, q, **v):
        kind = ('comment page' if re.search(r' comments\(last:\d+,before:', q) else
                'move page' if re.search(r'timelineItems\(last:\d+,before:', q) else None)
        if kind:
            self.queries.append(kind)
            if self.fail.get(kind):
                raise self.fail[kind]
            assert f'name:"{self.repo.split("/")[1]}"' in q and 'pullRequest(number:1380)' in q
            if kind == 'move page':
                return {'repository': {'pullRequest': {'cardMoves': self.conn(self.moves, q, 'timelineItems')}}}
            return {'repository': {'p': {'headRefOid': self.page_head, 'comments': self.conn(self.comments, q, 'comments')}}}
        out = super().__call__(q, **v)
        if q == S.FACTS_Q:
            out['repository']['pullRequest']['cardMoves'] = self.conn(self.moves, q, 'timelineItems')
        elif 'issueOrPullRequest' not in q:
            out = {'repository': {'p': dict(self.pr, comments=self.conn(self.comments, q, r'\n comments'))}}
        return out

    def read(self):
        """(held, the queries of this pass)"""
        self.queries = []
        return self.held(), self.queries


ANSWERED = say('Use option A.', t(5))


@pytest.mark.parametrize('repo, who', [(PLAT, ME), (PLAT, MINBOT), (TS, ME), (TS, METHBOT)])
def test_an_answer_on_the_pr_older_than_the_first_read(repo, who):
    """Platform #1334: the answer of Dec 27 was not in the last comments on Dec 31."""
    gh = Long(comments=[ask(t(0)), say('Answer: option A.', t(5), who)] + notes(6, CW), repo=repo)
    assert gh.read() == (None, ['pr', 'comment page'])


@pytest.mark.parametrize('repo', [PLAT, TS])
def test_a_move_out_of_needs_input_older_than_the_first_read(repo):
    gh = Long([move(t(1), AR, NI, repo=repo), move(t(5), NI, IP, repo=repo)] + other_moves(6, MW, repo), repo=repo)
    assert gh.read() == (None, ['pr', 'facts', 'move page'])


def test_more_than_one_older_page_is_read():
    n = CW + A.PAGE
    assert Long(comments=[ANSWERED] + notes(6, n)).read() == (None, ['pr', 'comment page', 'comment page'])
    n = MW + A.PAGE
    assert Long([move(t(5), NI, IP)] + other_moves(6, n), repo=PLAT, asked=t(1)).read() == (
        None, ['pr', 'facts', 'move page', 'move page'])


@pytest.mark.parametrize('who, body', [
    ({'__typename': 'User', 'login': 'someone'}, 'Answer: A.'), (METHBOT, 'Answer: A.'), (MINBOT, 'A note.'),
    (ME, 'MERGE-READY abc'), (ME, '@codex review')])
def test_an_older_comment_that_is_no_answer_leaves_it_open(who, body):
    assert Long(comments=[say(body, t(5), who)] + notes(6, CW)).held() == HELD


def test_an_older_answer_from_before_the_question_leaves_it_open():
    gh = Long([move(BEFORE, NI, IP)] + other_moves(6, MW), [say('Use A.', BEFORE)] + notes(6, CW))
    assert gh.held() == HELD


def new_process(monkeypatch, tmp_path):
    """Only the files of the state dir are left: the PR cache starts empty."""
    from tangentswarm import prcache
    monkeypatch.setattr(prcache, 'DIR', tmp_path / 'new-cache')


def test_a_settled_answer_stays_settled_after_a_restart_and_more_comments(monkeypatch, tmp_path):
    gh = Long(comments=[ANSWERED] + notes(6, CW))
    assert gh.read() == (None, ['pr', 'comment page'])
    new_process(monkeypatch, tmp_path)
    gh.comments += notes(6 + CW, CW // 2)
    assert gh.read() == (None, ['pr'])  # the record answers: no older page
    gh.comments += notes(100, 2 * CW)   # many comments in one gap: read only back to the record
    assert gh.read() == (None, ['pr', 'comment page'])
    assert gh.read() == (None, ['pr'])


def test_a_settled_move_stays_settled_after_a_restart_and_more_moves(monkeypatch, tmp_path):
    gh = Long([move(t(5), NI, IP)] + other_moves(6, MW))
    assert gh.read() == (None, ['pr', 'facts', 'move page'])
    new_process(monkeypatch, tmp_path)
    gh.moves += other_moves(6 + MW, MW // 2)
    assert gh.read() == (None, ['pr', 'facts'])
    gh.moves += other_moves(100, 2 * MW)
    assert gh.read() == (None, ['pr', 'facts', 'move page'])
    assert gh.read() == (None, ['pr', 'facts'])


def test_a_card_that_goes_back_to_needs_input_ends_the_record_of_a_move():
    gh = Long([move(t(5), NI, IP)] + other_moves(6, MW))
    assert gh.held() is None
    gh.moves += [move(t(100), AR, NI), move(t(101), NI, board.BLOCKED)] + other_moves(102, MW)
    assert gh.held() == HELD


@pytest.mark.parametrize('fail', ['error', 'empty'])
def test_a_recorded_move_does_not_count_when_the_card_moves_cannot_be_read(fail, monkeypatch):
    """The card can be back in Needs Input since."""
    gh = Long([move(t(5), NI, IP)] + other_moves(6, MW))
    assert gh.held() is None
    if fail == 'error':
        gh.fail['facts'] = RuntimeError('HTTP 502')
        assert gh.held() == HELD
    else:
        empty = lambda q, **v: {'repository': {'pullRequest': None}} if q == S.FACTS_Q else gh(q, **v)
        assert A.open_question(A.codex_details(empty, 1380, PLAT), PLAT) == HELD
    gh.fail.clear()
    assert gh.held() is None


def test_an_answer_on_a_ticket_is_recorded():
    gh = Long(tickets=ticket(944, say(ANSWER)), xrefs=[(TS, 944)])
    assert gh.read() == (None, ['pr', 'facts', 'tickets'])
    assert gh.read() == (None, ['pr'])


def test_a_newer_question_on_the_issue_holds_the_pr_again():
    gh = Long(comments=[ANSWERED] + notes(6, CW))
    assert gh.held() is None
    gh.pr['closingIssuesReferences'] = {'nodes': [{'number': 83, 'comments': {'nodes': [ask(t(100))]}}]}
    assert gh.held() == HELD
    gh.comments += [say('Use B.', t(110))] + notes(111, CW)
    assert gh.held() is None


@pytest.mark.parametrize('recorded', [True, False])
@pytest.mark.parametrize('after', [0, CW])
@pytest.mark.parametrize('moves', [[], [move(t(50), NI, IP)]])
def test_a_newer_question_on_the_pr_holds_it_also_when_it_is_old(recorded, after, moves):
    """The post on the issue failed. The newer question can be older than the first read too, and
    the card left Needs Input before it."""
    gh = Long(moves, [ANSWERED] + notes(6, CW))
    if recorded:
        assert gh.held() is None
    gh.comments += [ask(t(100))] + notes(101, after)
    assert gh.held() == HELD


@pytest.mark.parametrize('kind', ['comment', 'move'])
def test_an_unanswered_question_with_a_long_history_still_holds(kind):
    gh = Long(other_moves(-30, 3 * A.PAGE), notes(-30, 3 * A.PAGE))
    held, queries = gh.read()
    assert held == HELD and f'{kind} page' in queries
    # no page from before the question is read
    assert queries.count(f'{kind} page') == -(-(3 * A.PAGE - 30 + 1 - (CW if kind == 'comment' else MW)) // A.PAGE)
    assert not S.store_path().exists()


@pytest.mark.parametrize('kind', ['comment page', 'move page'])
def test_a_failed_page_keeps_the_hold_and_the_next_read_tries_again(kind):
    """With a failed comment page a newer question can be hidden, so the move does not count."""
    gh = Long([move(t(5), NI, IP)] + other_moves(6, MW), notes(0, 2 * CW))
    gh.fail[kind] = RuntimeError('HTTP 502')
    assert gh.held() == HELD and not S.store_path().exists()
    gh.fail.clear()
    assert gh.held() is None


@pytest.mark.parametrize('kind', ['comment page', 'move page'])
def test_a_rate_limit_of_a_page_is_raised(kind, monkeypatch):
    class Limited(Exception):
        pass
    monkeypatch.setattr(gqlmeter, 'limited', lambda e: isinstance(e, Limited))
    gh = Long(other_moves(6, 2 * MW), notes(6, 2 * CW))
    gh.fail[kind] = Limited()
    with pytest.raises(Limited):
        gh.held()


def test_a_head_that_moves_during_the_page_read_gives_no_read():
    gh = Long(comments=[ANSWERED] + notes(6, CW))
    gh.page_head = 'b' * 40
    assert A.codex_details(gh, 1380, PLAT) == {} and gh.queries.count('pr') == A.READ_TRIES


@pytest.mark.parametrize('last', [say('ok'), ask(t(0))])
def test_no_page_is_read_without_an_open_question(last):
    """No question, or a question with its answer in the first read."""
    gh = Long(other_moves(6, 2 * MW), notes(6, 2 * CW) + [say('Use A.', t(150))],
              closingIssuesReferences={'nodes': [{'number': 83, 'comments': {'nodes': [last]}}]})
    assert gh.read() == (None, ['pr'])


def test_the_record_is_of_one_pr_and_one_issue():
    """AGENTS.md class 4: the same numbers in another repo, and the other issue of the PR."""
    assert Long(comments=[ANSWERED] + notes(6, CW)).held() is None
    assert Long(comments=notes(6, CW), repo=TS).held() == HELD
    gh = two_issues(Long(tickets=ticket(944, say('Answer: platform #83: A.')), xrefs=[(TS, 944)], repo=PLAT))
    gh.comments = [ANSWERED] + notes(6, CW)
    gh.pr['closingIssuesReferences']['nodes'][1]['comments']['nodes'] = [ask(t(50))]
    assert gh.held() == OTHER


def test_a_slow_reader_does_not_replace_a_newer_record():
    def rec(asked, to):
        return {'83': dict(kind='comment', why='x', issue_asked=asked, asked=asked, comments=to, moves='')}
    S._save(PLAT, 1380, rec(t(9), t(20)))
    S._save(PLAT, 1380, rec(t(0), t(30)))
    S._save(PLAT, 1380, rec(t(9), t(10)))
    S._save(TS, 1380, rec(t(1), t(1)))
    got = S._load()
    assert got[f'{PLAT}#1380']['83']['comments'] == t(20) and got[f'{TS}#1380']['83']['comments'] == t(1)


@pytest.mark.parametrize('text', ['', '[]', '{"x": 1}', json.dumps({f'{PLAT}#1380': {f'{PLAT}#83': {'kind': 'comment'}}})])
def test_a_broken_record_file_is_no_record(text):
    S.store_path().parent.mkdir(parents=True, exist_ok=True)
    S.store_path().write_text(text)
    gh = Long(comments=[ANSWERED] + notes(6, CW))
    assert gh.held() is None and gh.read() == (None, ['pr'])


def test_a_record_that_cannot_be_written_settles_this_pass(monkeypatch, tmp_path):
    (tmp_path / 'file').write_text('')
    monkeypatch.setenv('SWARM_SETTLED_QUESTIONS', str(tmp_path / 'file' / 'x.json'))
    gh = Long(comments=[ANSWERED] + notes(6, CW))
    assert gh.held() is None and gh.held() is None
