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
        self.issue_body, self.fail, self.queries = issue_body, {}, []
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
                                                       'repository': {'nameWithOwner': self.repo}}]}}}}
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
