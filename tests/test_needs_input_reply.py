"""web/server/needs_input_reply.py: Michal's reply from the status page (tangentswarm #832). A fake
GitHub, no network."""
import io
import json
import threading
from pathlib import Path

import pytest

from tangentswarm import board, colsweep, eventdb, paths, questioncard, webhook
from tangentswarm.stophook import QUESTION_MARK

WEB_SERVER = Path(__file__).resolve().parents[1] / 'web' / 'server'
PL, SW = 'tangentcode/platform', 'tangentcode/tangentswarm'
ID, ID2 = '11111111-2222-4333-8444-555555555555', '11111111-2222-4333-8444-666666666666'
ASKED = '2026-12-22T10:00:00Z'
NOW = 1_800_000_000.0


@pytest.fixture
def nir(monkeypatch):
    monkeypatch.syspath_prepend(str(WEB_SERVER))
    import needs_input_reply
    return needs_input_reply


class GitHub:
    """One card with its comments. fail_post: 'before' (nothing is posted) or 'after' (the comment
    is posted, and the answer is lost)."""

    def __init__(self, repo=PL, kind='PullRequest', col='Needs Input', login='tangentstorm', extra=()):
        self.repo, self.kind, self.col, self.login = repo, kind, col, login
        self.b = board.for_repo(repo)
        self.options = [(board.shown(k), v) for k, v in self.b.option.items() if v] + list(extra)
        self.state, self.fail_post, self.fail_move, self.fail_read = 'OPEN', None, None, False
        self.comments = [self.comment(f'{QUESTION_MARK}\n**The question:**\n\n> A or B?', ASKED)]
        self.posts, self.moves, self.before_post = [], [], None

    def comment(self, body, at):
        return {'node_id': 'c', 'body': body, 'created_at': at, 'html_url': f'https://github.com/{self.repo}/pull/7#c'}

    def __call__(self, argv):
        if argv[:3] == ['gh', 'api', 'user']:
            if self.login is None:
                raise RuntimeError('gh: Resource not accessible by integration (HTTP 403)')
            return self.login + '\n'
        if argv[:3] == ['gh', 'api', 'graphql']:
            if any('fieldValueByName(name:"Status")' in a and 'node(id:$id)' in a for a in argv):
                return json.dumps({'data': {'node': {'fieldValueByName': self.value()}}})
            node = {'__typename': self.kind, 'state': self.state, 'projectItems': {'nodes': [
                {'id': 'OTHER', 'isArchived': False, 'project': {'id': 'other'}, 'fieldValueByName': {'name': 'Done'}},
                {'id': 'ITEM', 'isArchived': False, 'project': {'id': self.b.id}, 'fieldValueByName': self.value()}]}}
            return json.dumps({'data': {'repository': {'issueOrPullRequest': node},
                                        'field': {'options': [{'name': n, 'id': i} for n, i in self.options]}}})
        assert '--slurp' not in argv   # gh 2.45 has no such flag (tangentswarm #893)
        if '--paginate' in argv:
            if self.fail_read:
                raise RuntimeError('HTTP 502')
            return json.dumps(self.comments)
        if argv[:4] == ['gh', 'api', '-X', 'POST']:
            if self.before_post:
                self.before_post()
            if self.fail_post == 'before':
                raise RuntimeError('HTTP 500')
            body = next(a[5:] for a in argv if a.startswith('body='))
            self.posts.append((argv[4], body))
            self.comments.append(self.comment(body, '2026-12-22T11:00:00Z'))
            if self.fail_post == 'after':
                raise TimeoutError('timed out')
            return self.comments[-1]['html_url'] + '\n'
        if argv[:3] == ['gh', 'project', 'item-edit']:
            if self.fail_move:
                raise RuntimeError(self.fail_move)
            assert argv[argv.index('--id') + 1] == 'ITEM' and argv[argv.index('--project-id') + 1] == self.b.id
            oid = argv[argv.index('--single-select-option-id') + 1]
            self.col = next(n for n, i in self.options if i == oid)
            self.moves.append(self.col)
            return ''
        raise AssertionError(argv)

    def value(self):
        return {'name': self.col, 'optionId': dict(self.options).get(self.col)} if self.col else None


def req(**kw):
    d = dict(repo=PL, pr=7, question_at='2026-12-22T10:00:00.000Z', text='Take B.', id=ID)
    d.update(kw)
    return {k: v for k, v in d.items() if v is not None}


def ask(nir, gh, now=NOW, **kw):
    try:
        return nir.reply(req(**kw), sh=gh, now=lambda: now)
    except nir.Refused as e:
        return {'ok': False, 'status': e.status, 'error': str(e), **e.extra}


def rows():
    return [(r['action'], r['repo'], r['pr'], r['error'], json.loads(r['body']))
            for r in eventdb.store().rows("event='status-reply'")]


def entries():
    try:
        return json.loads((paths.state_dir() / 'status-replies.json').read_text())
    except FileNotFoundError:
        return {}


# -- the post --------------------------------------------------------------------------------

def test_a_reply_is_one_comment_that_the_webhook_reads_as_michals_answer(nir):
    gh = GitHub()
    got = ask(nir, gh)
    assert got == {'ok': True, 'url': 'https://github.com/tangentcode/platform/pull/7#c', 'repo': PL, 'number': 7,
                   'kind': 'pr', 'moved': None, 'move_error': None}
    (path, body), = gh.posts
    assert path == f'repos/{PL}/issues/7/comments' and body == f'Take B.\n\n<!-- status-reply id={ID} -->'
    assert not webhook.ours(body) and webhook.michal_said({'user': {'login': 'tangentstorm'}, 'body': body})
    assert gh.moves == []  # the webhook moves a PR card, never the page
    (action, repo, pr, error, detail), = rows()
    assert (action, repo, pr, error) == ('posted', PL, 7, None)
    assert detail['id'] == ID and detail['comment_url'] == got['url'] and detail['chars'] == 7
    assert 'Take B.' not in json.dumps(detail)


def test_the_minbot_app_posts_the_relay_form(nir):
    gh = GitHub(login=None)
    assert ask(nir, gh)['ok']
    body = gh.posts[0][1]
    assert body.startswith('Michal (') and ', status page): Take B.' in body and not webhook.ours(body)
    assert webhook.michal_said({'user': {'login': 'tangentcode-minbot[bot]'}, 'body': body})
    assert webhook.answer_hash(body) == webhook.answer_hash('Take B.')


def test_another_login_posts_nothing(nir):
    gh = GitHub(login='someone')
    assert ask(nir, gh)['status'] == 500 and gh.posts == [] and entries() == {}


@pytest.mark.parametrize('text', ['BLOCKED on you: take B', '@codex review <!-- swarm-x -->', 'ok <!-- swarm-note -->'])
def test_text_that_the_swarm_would_not_read_as_an_answer_is_refused(nir, text):
    gh = GitHub()
    got = ask(nir, gh, text=text)
    assert (got['status'], got['code']) == (400, 'text') and gh.posts == [] and entries() == {}


@pytest.mark.parametrize('bad', [
    dict(repo='nope'), dict(repo=7), dict(pr=0), dict(pr=True), dict(pr='7'), dict(pr=None), dict(issue=3),
    dict(text='  '), dict(text=None), dict(id='x'), dict(id=None), dict(question_at='soon'), dict(to='Backlog')])
def test_a_bad_request_is_a_400_and_calls_nothing(nir, bad):
    gh = GitHub()
    gh.fail_read = True
    assert ask(nir, gh, **bad)['status'] == 400 and gh.posts == [] and entries() == {}


def test_a_text_over_the_cap_is_refused(nir, monkeypatch):
    monkeypatch.setattr(nir, 'MAX_TEXT', 10)
    assert ask(nir, GitHub(), text='x' * 11)['status'] == 400
    assert ask(nir, GitHub(), text='x' * 10)['ok']


# -- the guard: read right before the post -----------------------------------------------------

def test_a_repo_on_no_board_is_refused(nir):
    got = ask(nir, GitHub(), repo='someone/else')
    assert got['status'] == 409 and 'not a swarm repo' in got['error']


@pytest.mark.parametrize('col', ['In Progress', 'Blocked', None])
def test_a_card_out_of_needs_input_is_refused(nir, col):
    gh = GitHub(col=col)
    got = ask(nir, gh)
    assert (got['status'], got['code'], got['column']) == (409, 'answered', col)
    assert gh.posts == [] and entries() == {} and rows() == []


def test_a_closed_card_and_a_wrong_kind_are_refused(nir):
    gh = GitHub()
    gh.state = 'MERGED'
    assert ask(nir, gh)['status'] == 409
    assert ask(nir, GitHub(kind='Issue'))['status'] == 400


def test_a_newer_question_is_refused(nir):
    gh = GitHub()
    gh.comments.append(gh.comment(f'{QUESTION_MARK}\nC or D?', '2026-12-22T10:05:00Z'))
    got = ask(nir, gh)
    assert (got['status'], got['code']) == (409, 'new-question') and gh.posts == []
    assert ask(nir, gh, question_at='2026-12-22T10:05:00Z')['ok']


# -- idempotency -----------------------------------------------------------------------------

def test_the_same_id_posts_once_also_after_the_card_moved(nir):
    gh = GitHub()
    first = ask(nir, gh)
    gh.col = 'In Progress'
    assert ask(nir, gh) == first and len(gh.posts) == 1 and len(rows()) == 1


def test_a_failed_post_gives_the_claim_back_and_says_so(nir):
    gh = GitHub()
    gh.fail_post = 'before'
    got = ask(nir, gh)
    assert got['status'] == 502 and got['error'].startswith('Not posted') and entries() == {}
    assert [r[0] for r in rows()] == ['failed'] and 'HTTP 500' in rows()[0][3]
    gh.fail_post = None
    assert ask(nir, gh)['ok'] and len(gh.posts) == 1 and [r[0] for r in rows()] == ['failed', 'posted']


def test_a_failed_read_posts_nothing_and_gives_the_claim_back(nir):
    gh = GitHub()
    gh.fail_read = True
    assert ask(nir, gh)['status'] == 502 and gh.posts == [] and entries() == {}


def test_a_lost_answer_is_found_by_its_marker_and_not_posted_again(nir):
    gh = GitHub()
    gh.fail_post = 'after'
    assert ask(nir, gh)['status'] == 502
    gh.fail_post, gh.col = None, 'In Progress'  # the webhook relayed it already
    assert ask(nir, gh)['ok'] and len(gh.posts) == 1


def test_a_second_run_during_the_post_is_refused_and_a_dead_claim_is_taken(nir):
    gh, seen = GitHub(), []
    gh.before_post = lambda: seen.append(ask(nir, gh))
    assert ask(nir, gh)['ok']
    assert (seen[0]['status'], seen[0]['code']) == (409, 'in-progress') and len(gh.posts) == 1
    r = nir.parse(req(id=ID2))
    nir.claim(r, NOW)
    gh.before_post = None
    assert ask(nir, gh, id=ID2, now=NOW + nir.CLAIM_S - 1)['code'] == 'in-progress'
    assert ask(nir, gh, id=ID2, now=NOW + nir.CLAIM_S)['ok']


def test_a_run_that_lost_its_claim_does_not_release_the_new_one(nir):
    r = nir.parse(req())
    old, _ = nir.claim(r, NOW)
    new, _ = nir.claim(r, NOW + nir.CLAIM_S)
    nir.release(r, old, NOW + nir.CLAIM_S)
    assert entries()[nir.key_of(r)]['token'] == new


def test_two_writers_make_one_post(nir):
    gh, got = GitHub(), []
    ts = [threading.Thread(target=lambda: got.append(ask(nir, gh))) for _ in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(gh.posts) == 1 and any(g['ok'] for g in got)
    assert all(g['ok'] or g['code'] == 'in-progress' for g in got)


def test_the_key_has_the_repo_and_old_entries_expire(nir):
    assert ask(nir, GitHub())['ok']
    sw = GitHub(repo=SW)
    assert ask(nir, sw, repo=SW)['ok'] and len(sw.posts) == 1
    assert set(entries()) == {f'{PL}#7:{ID}', f'{SW}#7:{ID}'}
    ask(nir, GitHub(), id=ID2, now=NOW + nir.KEEP_S)
    assert set(entries()) == {f'{PL}#7:{ID2}'}


def test_a_damaged_file_counts_as_empty(nir):
    paths.state_dir().mkdir(parents=True, exist_ok=True)
    (paths.state_dir() / 'status-replies.json').write_text('{')
    assert ask(nir, GitHub())['ok']


# -- an issue with no PR ---------------------------------------------------------------------

def issue(**kw):
    return dict(dict(pr=None, issue=7), **kw)


def test_leave_as_is_posts_on_the_issue_and_moves_nothing(nir):
    gh = GitHub(kind='Issue')
    got = ask(nir, gh, **issue())
    assert got['ok'] and got['kind'] == 'issue' and gh.moves == [] and len(gh.posts) == 1


@pytest.mark.parametrize('repo', [PL, SW])
def test_a_column_moves_the_card_after_the_post(nir, repo):
    gh = GitHub(repo=repo, kind='Issue')
    got = ask(nir, gh, **issue(repo=repo, to='Backlog'))
    assert got['moved'] == 'Backlog' and got['move_error'] is None and gh.moves == ['Backlog']


def test_a_live_column_with_no_id_in_the_config_works(nir):
    gh = GitHub(kind='Issue', extra=[('Deferred', 'opt-deferred')])
    assert ask(nir, gh, **issue(to='Deferred'))['moved'] == 'Deferred' and gh.moves == ['Deferred']
    assert 'Deferred' not in board.for_repo(PL).option  # the shared board is not changed


@pytest.mark.parametrize('to', ['Human Review', 'Merging', 'Done', 'Needs Input', 'Blocked', 'No Such Column'])
def test_a_column_that_takes_no_ticket_is_refused_before_the_post(nir, to):
    gh = GitHub(kind='Issue')
    got = ask(nir, gh, **issue(to=to))
    assert (got['status'], got['code']) == (409, 'column') and gh.posts == [] and gh.moves == []


def test_a_failed_move_is_told_and_a_retry_only_moves(nir):
    gh = GitHub(kind='Issue')
    gh.fail_move = 'HTTP 500'
    got = ask(nir, gh, **issue(to='Backlog'))
    assert got['ok'] and got['moved'] is None and 'HTTP 500' in got['move_error']
    gh.fail_move = None
    again = ask(nir, gh, **issue(to='Backlog'))
    assert again['moved'] == 'Backlog' and len(gh.posts) == 1 and gh.moves == ['Backlog']
    assert ask(nir, gh, **issue(to='Backlog')) == again and gh.moves == ['Backlog']


def test_a_card_that_moved_after_the_post_is_not_moved_again(nir):
    gh = GitHub(kind='Issue')
    gh.before_post = lambda: setattr(gh, 'col', 'Discuss')
    got = ask(nir, gh, **issue(to='Backlog'))
    assert got['ok'] and 'Discuss' in got['move_error'] and gh.moves == [] and gh.col == 'Discuss'


def test_ticket_columns_are_the_ones_where_an_open_issue_stays():
    names = ['Inbox', 'Triage', 'Backlog', 'Active', 'Ideas', 'Deferred', 'Canceled', 'In Progress', 'Auto Review',
             'Pre-Merge', 'Merge Queue', 'Ready', 'Merging', 'Pending', 'Human Review', 'Done', 'Blocked', 'Parked',
             'Needs Input', '']
    assert [n for n in names if colsweep.takes_tickets(n)] == names[:7]


# -- a reply answers one question (Codex on PR #833) -------------------------------------------

Q2 = '2026-12-22T10:00:01Z'   # one second after the first question


def newer(gh, at=Q2):
    gh.comments.append(gh.comment(f'{QUESTION_MARK}\nC or D?', at))


def test_a_question_one_second_newer_is_refused(nir):
    gh = GitHub()
    newer(gh)
    assert ask(nir, gh)['code'] == 'new-question' and gh.posts == [] and entries() == {}
    assert ask(nir, gh, question_at='2026-12-22T10:00:01.000Z')['ok']


def test_a_question_that_comes_during_the_reads_is_refused(nir):
    gh = GitHub()

    def sh(argv):
        if argv[:3] == ['gh', 'api', 'user']:
            newer(gh)
        return gh(argv)
    assert ask(nir, sh)['code'] == 'new-question' and gh.posts == []


@pytest.mark.parametrize('question_at', [ASKED, '2026-12-22T12:00:00Z'])  # a page that shows the new question
def test_a_retried_move_is_refused_after_a_newer_question(nir, question_at):
    gh = GitHub(kind='Issue')
    gh.fail_move = 'HTTP 500'
    assert ask(nir, gh, **issue(to='Backlog'))['move_error']
    gh.fail_move = None
    newer(gh, '2026-12-22T12:00:00Z')
    for _ in range(2):
        got = ask(nir, gh, **issue(to='Backlog', question_at=question_at))
        assert got['ok'] and got['moved'] is None and 'new question' in got['move_error']
    assert gh.moves == [] and gh.col == 'Needs Input' and len(gh.posts) == 1


def test_the_first_move_is_refused_when_a_question_comes_after_the_post(nir):
    gh = GitHub(kind='Issue')
    gh.before_post = lambda: newer(gh)
    got = ask(nir, gh, **issue(to='Backlog'))
    assert got['ok'] and 'new question' in got['move_error'] and gh.moves == []


def test_a_reply_found_by_its_marker_does_not_answer_a_later_question(nir):
    gh = GitHub(kind='Issue')
    gh.fail_post = 'after'
    assert ask(nir, gh, **issue(to='Backlog'))['status'] == 502
    gh.fail_post = None
    newer(gh, '2026-12-22T12:00:00Z')
    got = ask(nir, gh, **issue(to='Backlog', question_at='2026-12-22T12:00:00Z'))
    assert got['ok'] and 'new question' in got['move_error'] and gh.moves == [] and len(gh.posts) == 1


def test_a_dead_claim_keeps_its_question(nir):
    nir.claim(nir.parse(req()), NOW)
    gh = GitHub()
    newer(gh)
    assert ask(nir, gh, now=NOW + nir.CLAIM_S, question_at=Q2)['code'] == 'new-question' and gh.posts == []


# -- the command -------------------------------------------------------------------------------

def test_main_reads_stdin_and_prints_one_json_object(nir):
    def run(text, sh):
        out = io.StringIO()
        assert nir.main(io.StringIO(text), sh=sh, out=out) == 0
        return json.loads(out.getvalue())
    assert run(json.dumps(req()), GitHub())['ok'] is True
    assert run('{', GitHub())['status'] == 400
    assert run('[]', GitHub())['status'] == 400

    def boom(argv):
        raise KeyError('x')
    got = run(json.dumps(req(id=ID2)), boom)
    assert got['ok'] is False and got['status'] == 502 and 'Traceback' not in json.dumps(got)


def test_the_p6_question_comment_is_found_by_the_popover(nir):
    import why_card
    body = questioncard.bot_body(QUESTION_MARK, SW, 7, 'Which flag?\nA or B', 'MethBot')
    assert why_card.question_text(body) == 'Which flag?\nA or B'
