"""tangentswarm #450: an answer of the board's owner bot (minbot on the platform board, MethBot
on Project 6, a configured login elsewhere) counts as Michal's answer to a Needs Input
question, and the owner bot has its own answer route on swarm-api. No network: GitHub and the
board are fakes."""
import json

import pytest

from tangentswarm import advance, alerts, board, eventdb
from tangentswarm.stophook import QUESTION_MARK

from test_any_board import IMPLISH, manager_board
from test_status_api import Env, JSON, node

PLATFORM, SWARM = 'tangentcode/platform', 'tangentcode/tangentswarm'
MINBOT = {'__typename': 'Bot', 'login': 'tangentcode-minbot'}
METHBOT = {'__typename': 'Bot', 'login': 'methbot'}
ASKED, LATER = '2026-12-08T20:00:00Z', '2026-12-08T20:30:00Z'


@pytest.fixture(autouse=True)
def no_real_events(tmp_path, monkeypatch):
    """eventdb.log_event writes to a temp DB, never the live one."""
    st = eventdb.EventStore(str(tmp_path / 'log.sqlite'))
    monkeypatch.setattr(eventdb, '_store', st)
    monkeypatch.setattr(eventdb, 'SOURCE', 'api')
    return st


# -- the owner bot logins, keyed by the repo's board ---------------------------------------------

def test_each_board_has_its_own_owner_bot_login(monkeypatch):
    b5 = manager_board(owner_bot={'name': 'ImplishBot', 'url_file': '/x', 'login': ['ImplishBot[bot]', 'pawnbot']})
    monkeypatch.setattr(board, 'BOARDS', [board.DEFAULT, board.for_repo(SWARM), b5])
    assert alerts.owner_bot_logins(PLATFORM) == {'tangentcode-minbot': True}
    assert alerts.owner_bot_logins(SWARM) == {'methbot': True}
    assert alerts.owner_bot_logins(IMPLISH) == {'implishbot': False, 'pawnbot': False}
    assert alerts.owner_bot_logins('tangentcode/elsewhere') == {}
    assert alerts.owner_bot_logins(None) == {}


def test_a_board_with_no_owner_bot_has_no_answering_bot(monkeypatch):
    b5 = manager_board()
    monkeypatch.setattr(board, 'BOARDS', [board.DEFAULT, board.for_repo(SWARM), b5])
    assert alerts.owner_bot_logins(IMPLISH) == {}
    assert alerts.owner_bot_answer_key_file(5) is None


# -- advance.open_question: the MinBot check's question fact --------------------------------------

def pr_with(answer=None, who=MINBOT, repo=PLATFORM):
    """A CODEX_FIELDS read: the issue's latest comment is the question, maybe an answer on the PR."""
    q = {'body': f'{QUESTION_MARK}\nA or B?', 'createdAt': ASKED}
    cs = [{'author': who, 'body': answer, 'createdAt': LATER}] if answer else []
    return {'body': 'Closes #680', 'repository': {'nameWithOwner': repo}, 'comments': {'nodes': cs},
            'closingIssuesReferences': {'nodes': [{'number': 680, 'comments': {'nodes': [q]}}]}}


def test_a_minbot_answer_on_the_pr_clears_the_open_question():
    """platform #739 (5:31 PM ET): "issue #680 has an unanswered question for Michal" though
    minbot had answered on the PR."""
    assert advance.open_question(pr_with('Answer from minbot: A. Keep it.')) is None
    assert advance.open_question(pr_with('Answer from minbot: A.'), PLATFORM) is None


@pytest.mark.parametrize('answer, who, repo', [
    (None, MINBOT, PLATFORM),                                                 # nobody answered
    ('#713 (the TypeScript front door) is merged to main.', MINBOT, PLATFORM),  # a note, no answer
    ('Answer: A.', {'__typename': 'User', 'login': 'tangentcode-minbot'}, PLATFORM),  # a look-alike user
    ('Answer: A.', MINBOT, SWARM),                                            # not Project 6's owner bot
    ('Answer: A.', METHBOT, PLATFORM),                                        # not the platform's owner bot
    ('MERGE-READY abc', {'login': 'tangentstorm'}, PLATFORM),                 # a worker status line
])
def test_other_comments_leave_the_question_open(answer, who, repo):
    assert advance.open_question(pr_with(answer, who, repo)) == 'issue #680 has an unanswered question for Michal'


@pytest.mark.parametrize('answer', [
    'Board-owner answer: option 2. Let #919 go ahead without the rs run.',
    "**MinBot's answer:** A.",
])
def test_a_board_owner_answer_clears_the_open_question(answer):
    """tangentswarm #521 (platform #919): the answer line may name the bot before "answer"."""
    assert advance.open_question(pr_with(answer)) is None
    q = {'author': {'login': 'tangentstorm'}, 'body': f'{QUESTION_MARK} x?', 'createdAt': '1'}
    a = {'author': MINBOT, 'body': answer, 'createdAt': '2'}
    assert advance.question_answered({'body': '', 'comments': {'nodes': [q, a]},
                                      'closingIssuesReferences': {'nodes': []}}, PLATFORM)[0] is True


def test_a_swarm_marked_board_owner_answer_leaves_the_question_open():
    assert advance.open_question(pr_with('<!-- swarm-brief -->\nBoard-owner answer: A.'))


def test_methbot_answers_on_project_6():
    assert advance.open_question(pr_with('Answer: option 2.', METHBOT, SWARM)) is None


def test_an_answer_before_the_question_does_not_count():
    """Out of order (class 5): an older answer must not clear a newer question."""
    pr = pr_with()
    pr['comments']['nodes'] = [{'author': MINBOT, 'body': 'Answer: A.', 'createdAt': '2026-12-08T19:00:00Z'}]
    assert advance.open_question(pr)


def test_the_codex_fields_read_gives_the_author_type_and_the_repo():
    """The GraphQL login of an app has no "[bot]": the type is needed to tell minbot from a
    look-alike user, and the repo picks the board's owner bot."""
    assert 'comments(last:40){nodes{author{__typename login}' in advance.CODEX_FIELDS
    assert 'repository{nameWithOwner}' in advance.CODEX_FIELDS


# -- advance.question_answered: the Stop hook's release -------------------------------------------

def answered_read(*comments, body=''):
    return {'body': body, 'comments': {'nodes': list(comments)}, 'closingIssuesReferences': {'nodes': []}}


def test_only_an_answer_after_the_newest_question_counts():
    q1 = {'author': {'login': 'tangentstorm'}, 'body': f'{QUESTION_MARK} one?', 'createdAt': '1'}
    a1 = {'author': MINBOT, 'body': 'Answer: one.', 'createdAt': '2'}
    q2 = {'author': {'login': 'tangentstorm'}, 'body': f'{QUESTION_MARK} two?', 'createdAt': '3'}
    assert advance.question_answered(answered_read(q1, a1), PLATFORM)[0] is True
    assert advance.question_answered(answered_read(q1, a1, q2), PLATFORM)[0] is False
    a2 = {'author': {'login': 'tangentstorm'}, 'body': 'two: yes', 'createdAt': '4'}
    assert advance.question_answered(answered_read(q1, a1, q2, a2), PLATFORM)[0] is True


def test_a_body_question_or_no_question_is_never_answered():
    a = {'author': MINBOT, 'body': 'Answer: A.', 'createdAt': '2'}
    assert advance.question_answered(answered_read(a), PLATFORM) == \
        (False, 'no Needs Input question found on the PR or its issue')
    q = {'author': {'login': 'tangentstorm'}, 'body': f'{QUESTION_MARK} x?', 'createdAt': '1'}
    assert advance.question_answered(answered_read(q, a, body='## Questions for Michal\n1. x?'), PLATFORM)[0] is False


# -- POST /api/swarms/{b}/cards/{n}/bot-answer ----------------------------------------------------

KEY = 'k' * 40


@pytest.fixture
def key_file(tmp_path):
    f = tmp_path / 'owner-bot-answer-key'
    f.write_text(KEY)
    f.chmod(0o600)
    return f


def bot_env(tmp_path, key_file, nodes4=(), nodes6=(), read_only=False):
    e = Env(tmp_path, nodes4=nodes4, nodes6=nodes6)
    e.api.bot_key_file = key_file
    e.auth.read_only = read_only
    return e


def bot_post(e, path, body, key=KEY):
    hd = dict(JSON, Authorization=f'Bearer {key}')
    st, h, obj = e.api.handle('POST', path, hd, json.dumps(body).encode())
    return st, obj


def test_the_owner_bot_answers_a_needs_input_card_and_moves_it(tmp_path, key_file, no_real_events):
    e = bot_env(tmp_path, key_file, nodes4=[node(12, board.NEEDS_INPUT)])
    st, obj = bot_post(e, '/api/swarms/4/cards/12/bot-answer', {'body': 'A. Keep the front door.'})
    assert st == 200 and obj['col'] == board.IN_PROGRESS
    (argv,) = e.ran
    assert argv[:6] == ['gh', 'issue', 'comment', '12', '-R', PLATFORM]
    assert argv[7].startswith('Answer from minbot (the board owner bot') and argv[7].endswith('A. Keep the front door.')
    assert e.moved == [('item-12', board.IN_PROGRESS)]
    rows = no_real_events.rows()
    assert rows[0]['action'] == 'answer' and '"via": "bot"' in rows[0]['body']


def test_the_bot_answer_works_in_read_only_mode(tmp_path, key_file):
    """The site runs read-only (no human writes); the bot's key is no human login."""
    e = bot_env(tmp_path, key_file, nodes4=[node(12, board.NEEDS_INPUT)], read_only=True)
    assert bot_post(e, '/api/swarms/4/cards/12/bot-answer', {'body': 'A.'})[0] == 200
    assert e.post('/api/swarms/4/cards/12/answer', {'body': 'A.'})[0] == 403  # the human route stays off


@pytest.mark.parametrize('key, want', [('x' * 40, 401), ('', 401)])
def test_a_wrong_key_is_refused_and_nothing_happens(tmp_path, key_file, key, want):
    e = bot_env(tmp_path, key_file, nodes4=[node(12, board.NEEDS_INPUT)])
    assert bot_post(e, '/api/swarms/4/cards/12/bot-answer', {'body': 'A.'}, key=key)[0] == want
    assert e.ran == [] and e.moved == []


def test_a_human_login_is_not_the_bot(tmp_path, key_file):
    e = bot_env(tmp_path, key_file, nodes4=[node(12, board.NEEDS_INPUT)])
    assert e.post('/api/swarms/4/cards/12/bot-answer', {'body': 'A.'})[0] == 401
    assert e.ran == [] and e.moved == []


def test_no_key_file_turns_the_route_off(tmp_path):
    e = bot_env(tmp_path, tmp_path / 'missing', nodes4=[node(12, board.NEEDS_INPUT)])
    st, obj = bot_post(e, '/api/swarms/4/cards/12/bot-answer', {'body': 'A.'})
    assert st == 503 and e.ran == [] and e.moved == []


def test_a_card_out_of_needs_input_or_an_empty_body_is_refused(tmp_path, key_file):
    """Class 1: the card is read fresh; a card that left Needs Input (answered by hand) is not
    answered again and not moved."""
    e = bot_env(tmp_path, key_file, nodes4=[node(12, board.IN_PROGRESS), node(13, board.NEEDS_INPUT)])
    assert bot_post(e, '/api/swarms/4/cards/12/bot-answer', {'body': 'A.'})[0] == 409
    assert bot_post(e, '/api/swarms/4/cards/13/bot-answer', {'body': '  '})[0] == 400
    assert bot_post(e, '/api/swarms/9/cards/13/bot-answer', {'body': 'A.'})[0] == 404
    assert e.ran == [] and e.moved == []


def test_each_board_has_its_own_answer_key_file(monkeypatch, tmp_path):
    monkeypatch.setattr(alerts, 'MINBOT_ANSWER_KEY_FILE', tmp_path / 'm')
    monkeypatch.setattr(alerts, 'METHBOT_ANSWER_KEY_FILE', tmp_path / 'e')
    b5 = manager_board(owner_bot={'name': 'ImplishBot', 'url_file': '/x', 'answer_key_file': str(tmp_path / 'i')})
    monkeypatch.setattr(board, 'BOARDS', [board.DEFAULT, board.for_repo(SWARM), b5])
    assert alerts.owner_bot_answer_key_file(4) == tmp_path / 'm'
    assert alerts.owner_bot_answer_key_file(6) == tmp_path / 'e'
    assert alerts.owner_bot_answer_key_file(5) == tmp_path / 'i'
    assert alerts.owner_bot_answer_key_file(99) is None


def test_the_key_of_another_board_does_not_answer_on_this_board(tmp_path, monkeypatch):
    """Keys by board (class 4): MethBot's key answers on Project 6 only."""
    m, e6 = tmp_path / 'm', tmp_path / 'e'
    for f, k in ((m, 'm' * 40), (e6, 'e' * 40)):
        f.write_text(k)
        f.chmod(0o600)
    monkeypatch.setattr(alerts, 'MINBOT_ANSWER_KEY_FILE', m)
    monkeypatch.setattr(alerts, 'METHBOT_ANSWER_KEY_FILE', e6)
    e = Env(tmp_path, nodes4=[node(12, board.NEEDS_INPUT)])
    assert bot_post(e, '/api/swarms/4/cards/12/bot-answer', {'body': 'A.'}, key='e' * 40)[0] == 401
    assert bot_post(e, '/api/swarms/4/cards/12/bot-answer', {'body': 'A.'}, key='m' * 40)[0] == 200


def test_project_4_with_an_owner_bot_entry_still_answers_as_minbot(monkeypatch, tmp_path):
    """An owner_bot entry on Project 4 (a wake URL for minbot, #439) with no "login" and no
    "answer_key_file" keeps minbot's login and minbot's answer key file."""
    monkeypatch.setattr(alerts, 'MINBOT_ANSWER_KEY_FILE', tmp_path / 'm')
    p4 = board.Board(4, board.DEFAULT.id, board.DEFAULT.status_field, board.DEFAULT.option, [PLATFORM], True,
                     window_code='mn', owner_bot={'name': 'minbot', 'url_file': '/x'})
    monkeypatch.setattr(board, 'DEFAULT', p4)
    monkeypatch.setattr(board, 'BOARDS', [p4, board.for_repo(SWARM)])
    assert alerts.owner_bot_logins(PLATFORM) == {'tangentcode-minbot': True}
    assert alerts.owner_bot_answer_key_file(4) == tmp_path / 'm'
