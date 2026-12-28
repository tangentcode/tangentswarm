"""The readers of the status page's loopback API behind the swarm-mcp tools (tangentswarm #900).
No network: urlopen is a fake that serves canned answers."""
import http.client
import io
import json
import time
import urllib.error
import urllib.parse

import pytest

from tangentswarm import config, status_client as sc

SWARM, METH = 'tangentcode/tangentswarm', 'tangentcode/methodology'


def card(repo, number, status, kind='issue', **kw):
    return {'id': f'ITEM_{repo[-3:]}_{number}', 'status': status, 'kind': kind, 'repo': repo, 'number': number,
            'title': f'{repo} {number}', 'url': f'https://github.com/{repo}/{number}', 'state': 'OPEN', 'draft': False,
            'labels': [], 'closes': [], 'closedBy': [], 'moved': '2026-01-01T00:00:00Z', **kw}


def boards(*cards4, six=()):
    def b(number, label, title, cards):
        return {'number': number, 'key': f'tangentcode/{number}', 'label': label, 'title': title, 'swarm': True,
                'columns': ['Backlog', 'Needs Input', 'Blocked', 'Ready', 'Merging', 'Done', 'Canceled'],
                'cards': list(cards), 'fetched_at': 5, 'error': ''}
    return {'ok': True, 'generated_at': 9, 'paused_until': None,
            'boards': [b(4, 'mn', 'Platform Work', cards4), b(6, 'meth', 'Methodology', six)]}


class Page:
    """The fake status page: answers by endpoint name, and the requests it got."""

    def __init__(self):
        self.answers = {}
        self.asked = []

    def __call__(self, url, timeout):
        u = urllib.parse.urlsplit(url)
        name = u.path.removeprefix('/status/api/')
        self.asked.append((name, dict(urllib.parse.parse_qsl(u.query))))
        a = self.answers[name]
        if isinstance(a, Exception):
            raise a
        return io.BytesIO(a if isinstance(a, bytes) else json.dumps(a).encode())

    def params(self, name):
        return [q for n, q in self.asked if n == name][-1]


def http_error(code, body):
    return urllib.error.HTTPError('http://x', code, 'no', {}, io.BytesIO(body))


@pytest.fixture
def page(monkeypatch):
    p = Page()
    monkeypatch.setattr(sc, 'urlopen', p)
    return p


# ---- the client

def test_base_url_from_env_config_and_default(monkeypatch):
    web = {}
    monkeypatch.setattr(config, 'get', lambda *k, default=None: web.get(k[1], default))
    assert sc.base_url() == f'http://{sc.DEFAULT_HOST}:{sc.DEFAULT_PORT}'
    web.update(host='0.0.0.0', port=1234)
    assert sc.base_url() == 'http://127.0.0.1:1234'
    web.update(host='::')
    assert sc.base_url() == 'http://[::1]:1234'
    monkeypatch.setenv('SWARM_STATUS_URL', 'http://127.0.0.1:99/')
    assert sc.base_url() == 'http://127.0.0.1:99'


@pytest.mark.parametrize('error,text', [
    (urllib.error.URLError(ConnectionRefusedError(111, 'Connection refused')), 'not reachable'),
    (http.client.RemoteDisconnected('closed'), 'not reachable'),
    (TimeoutError('timed out'), 'did not answer boards in'),
    (urllib.error.URLError(TimeoutError('timed out')), 'did not answer boards in'),
    (http_error(503, b'{"ok": false, "error": "busy: try again"}'), 'busy: try again'),
    (http_error(502, b'<html>'), 'HTTP 502'),
])
def test_a_failed_read_says_why(page, error, text):
    page.answers['boards'] = error
    with pytest.raises(sc.StatusError, match=text):
        sc.list_boards()


def test_an_answer_that_is_not_json_or_not_ok_is_an_error(page):
    page.answers['limits'] = b'<html>'
    with pytest.raises(sc.StatusError, match='not a JSON object'):
        sc.usage_limits()
    page.answers['limits'] = {'ok': False, 'error': 'no accounts'}
    with pytest.raises(sc.StatusError, match='no accounts'):
        sc.usage_limits()


def test_health_never_raises(page):
    page.answers['health'] = {'ok': True, 'service': 'swarm-status-page'}
    assert sc.health()['ok'] is True
    page.answers['health'] = ConnectionRefusedError()
    assert sc.health()['ok'] is False


# ---- boards

def test_list_boards_counts_each_column_also_the_empty_ones(page):
    page.answers['boards'] = boards(card(SWARM, 1, 'Backlog'), card(SWARM, 2, 'Backlog'), card(SWARM, 3, 'Odd'),
                                    card(SWARM, 4, None))
    b = sc.list_boards()['boards'][0]
    assert b['key'] == 'tangentcode/4'
    assert b['columns'] == {'Backlog': 2, 'Needs Input': 0, 'Blocked': 0, 'Ready': 0, 'Merging': 0, 'Done': 0,
                            'Canceled': 0, 'Odd': 1, '(no column)': 1}


def refs(out):
    return [(b['label'], col, c['repo'], c['number']) for b in out['boards'] for col, cs in b['columns'].items() for c in cs]


def test_board_cards_filters(page):
    page.answers['boards'] = boards(card(SWARM, 7, 'Backlog', labels=['Bug']), card(SWARM, 8, 'Done'),
                                    six=[card(METH, 7, 'Needs Input'), card(METH, 9, 'Backlog')])
    s7, m7, m9 = ('mn', 'Backlog', SWARM, 7), ('meth', 'Needs Input', METH, 7), ('meth', 'Backlog', METH, 9)
    out = sc.board_cards()
    assert refs(out) == [s7, m9, m7] and out['closed_not_shown'] == 1   # in board order of the columns
    for want in (6, '6', 'tangentcode/6', 'METH', 'methodology'):
        assert refs(sc.board_cards(board=want)) == [m9, m7]
    assert refs(sc.board_cards(column='needs input')) == [m7]
    assert refs(sc.board_cards(label='bug')) == [s7]
    assert refs(sc.board_cards(number=7)) == [s7, m7]                   # one number, two repos
    assert refs(sc.board_cards(number=7, repo='methodology')) == [m7]
    assert refs(sc.board_cards(number=7, repo=SWARM.upper())) == [s7]
    assert refs(sc.board_cards(repo='swarm')) == []                     # not a part of a name
    for kw in ({'include_closed': True, 'repo': SWARM}, {'column': 'Done'}, {'number': 8}):
        assert ('mn', 'Done', SWARM, 8) in refs(sc.board_cards(**kw))


def test_board_cards_limit_reports_the_total(page):
    page.answers['boards'] = boards(*[card(SWARM, n, 'Backlog') for n in range(1, 6)], six=[card(METH, 1, 'Backlog')])
    out = sc.board_cards(limit=3)
    assert (out['total'], out['shown'], len(refs(out))) == (6, 3, 3)


def test_board_cards_names_the_choices_for_a_wrong_board_or_column(page):
    page.answers['boards'] = boards()
    with pytest.raises(ValueError, match='tangentcode/4'):
        sc.board_cards(board='nope')
    with pytest.raises(ValueError, match='Needs Input'):
        sc.board_cards(column='nope')


def test_board_cards_shows_the_error_of_a_board_with_no_hit(page):
    d = boards()
    d['boards'][0]['error'] = 'rate limited'
    page.answers['boards'] = d
    assert [b['error'] for b in sc.board_cards()['boards']] == ['rate limited']


def test_merge_queue_gives_the_places_and_the_queue_columns(page):
    place = {'repo': SWARM, 'current': {'pr': 3}, 'waiting': [{'pr': 5}, {'pr': 4}]}
    page.answers.update({'merge-queue': {'ok': True, 'places': [place]},
                         'boards': boards(card(SWARM, 3, 'Merging', 'pr'), card(SWARM, 2, 'Ready', 'pr'), card(SWARM, 1, 'Backlog'))})
    out = sc.merge_queue()
    assert out['places'] == [place]
    assert {k: [c['number'] for c in v] for k, v in out['boards'][0]['columns'].items()} == {
        'Ready': [2], 'Pre-Merge': [], 'Merge Queue': [], 'Merging': [3]}
    page.answers['boards'] = http_error(503, b'{}')
    out = sc.merge_queue()
    assert out['places'] == [place] and out['boards'] is None and 'boards' in out['boards_error']


# ---- why

WHY = {'ok': True, 'generated_at': 1, 'refs': [], 'question': {'text': 'which?'}, 'blocked': {'by': []}, 'errors': []}


def test_why_asks_for_the_issue_of_a_pr_and_the_waiting_prs_of_an_issue(page):
    page.answers.update(why=WHY, boards=boards(
        card(SWARM, 1, 'Backlog', closedBy=[{'ref': f'{SWARM}#2'}, {'ref': f'{SWARM}#3'}]),
        card(SWARM, 2, 'Needs Input', 'pr', closes=[f'{SWARM}#1']),
        card(SWARM, 3, 'Ready', 'pr', closes=[f'{SWARM}#1']), six=[card(METH, 1, 'Blocked')]))
    out = sc.why_card_waits(SWARM, 1)
    assert page.params('why')['refs'] == f'{SWARM}#1,{SWARM}#2'   # not the PR in Ready, not METH#1
    assert out['question'] == {'text': 'which?'}
    assert [(c['ref'], c['status']) for c in out['cards']] == [(f'{SWARM}#1', 'Backlog'), (f'{SWARM}#2', 'Needs Input')]
    sc.why_card_waits(SWARM, 2)
    assert page.params('why')['refs'] == f'{SWARM}#2,{SWARM}#1'


def test_why_caps_the_refs_and_works_with_no_boards(page):
    page.answers.update(why=WHY, boards=boards(card(SWARM, 1, 'Blocked', 'pr', closes=[f'{SWARM}#{n}' for n in range(2, 40)])))
    sc.why_card_waits(SWARM, 1)
    assert len(page.params('why')['refs'].split(',')) == sc.MAX_WHY_REFS
    page.answers['boards'] = TimeoutError()
    assert sc.why_card_waits(SWARM, 1)['boards_error']
    assert page.params('why')['refs'] == f'{SWARM}#1'


def test_why_reports_the_failed_reads(page):
    page.answers.update(boards=boards(), why=http_error(503, json.dumps({'ok': False, 'errors': [f'{SWARM}#1: gh broke']}).encode()))
    with pytest.raises(sc.StatusError, match='gh broke'):
        sc.why_card_waits(SWARM, 1)


@pytest.mark.parametrize('repo,number', [('tangentswarm', 1), ('a/b,c/d', 1), ('', 1), (SWARM, 0)])
def test_a_bad_ref_is_refused_before_any_read(page, repo, number):
    for fn in (sc.why_card_waits, sc.issue_events):
        with pytest.raises(ValueError):
            fn(repo, number)
    assert page.asked == []


# ---- windows and transcripts

def test_windows_match_by_repo_and_number(page):
    def row(name, repo, number, **kw):
        return {'name': name, 'state': 'working', 'ticket_info': {'repo': repo, 'number': number, 'pr': None}, **kw}
    page.answers['windows'] = {'ok': True, 'windows': [
        row('a', SWARM, 7), row('b', METH, 7), row('c', SWARM, 1, state='idle', board_column={'number': 7})],
        'parked': [row('old', SWARM, 7, parked_at=1), row('new', SWARM, 7, parked_at=2),
                   row('legacy', '', 7, parked_at=3, worktree='/v/tangentswarm.fix'),
                   row('other', '', 7, parked_at=4, worktree='/v/tangentswarm-web.fix')]}

    def names(**kw):
        out = sc.swarm_windows(**kw)
        return [w['name'] for w in out['windows']], [w['name'] for w in out['parked']], out['parked_total']
    assert names(repo=SWARM, number=7) == (['a', 'c'], ['legacy', 'new', 'old'], 3)
    assert names(repo='tangentswarm', number=7, parked_limit=1) == (['a', 'c'], ['legacy'], 3)
    assert names(state='idle') == (['c'], [], 0)
    assert names(state='parked', repo=SWARM)[:2] == ([], ['legacy', 'new', 'old'])


def test_transcript_needs_one_source_and_cuts_long_entries(page):
    for kw in ({}, {'pane': '%1', 'parked': 'k'}):
        with pytest.raises(ValueError):
            sc.worker_transcript(**kw)
    page.answers['transcript'] = {'ok': True, 'start': 4, 'end': 6, 'total': 9, 'entries': [
        {'kind': 'user', 'text': 'x' * 150, 'cut': 5}, {'kind': 'assistant', 'text': 'short', 'cut': 0}]}
    out = sc.worker_transcript(pane='%1', before=6, limit=2, max_chars=100)
    assert page.params('transcript') == {'pane': '%1', 'before': '6', 'limit': '2'}
    assert out['start'] == 4
    assert out['entries'] == [{'kind': 'user', 'text': 'x' * 100, 'cut': 55}, {'kind': 'assistant', 'text': 'short'}]


def test_parked_screen_is_plain_text(page):
    page.answers['parked-screen'] = {'ok': True, 'key': 'k', 'parked_at': 1, 'truncated': False,
                                     'html': 'one\n<span style="color:#fff">a &lt;b&gt; &amp;amp;</span>\nlast\n\n'}
    assert sc.parked_screen('k')['text'] == 'one\na <b> &amp;\nlast'
    out = sc.parked_screen('k', lines=1)
    assert (out['text'], out['truncated'], out['lines_total']) == ('last', True, 3)


# ---- activity

def test_touched_joins_the_cards_and_counts_a_move_by_hand(page):
    a, b = card(SWARM, 1, 'Backlog'), card(METH, 1, 'Ready')
    page.answers.update(boards=boards(a, six=[b]), touched={'ok': True, 'touched': {
        f'{SWARM}#1': 10, f"item:{a['id']}": 30, f'{METH}#1': 20, f'{SWARM}#99': 5, 'item:GONE': 40}})
    got = sc.recently_touched()
    assert [(i['ref'], i['touched_at'], i.get('status')) for i in got['items']] == [
        (f'{SWARM}#1', 30, 'Backlog'), (f'{METH}#1', 20, 'Ready'), (f'{SWARM}#99', 5, None)]
    assert [i['ref'] for i in sc.recently_touched(repo='methodology')['items']] == [f'{METH}#1']
    assert [i['ref'] for i in sc.recently_touched(board='mn')['items']] == [f'{SWARM}#1']
    assert (len(sc.recently_touched(limit=1)['items']), got['total']) == (1, 3)
    page.answers['boards'] = TimeoutError()
    got = sc.recently_touched()
    assert [i['ref'] for i in got['items']] == [f'{METH}#1', f'{SWARM}#1', f'{SWARM}#99'] and got['boards_error']
    with pytest.raises(sc.StatusError):   # it cannot know which cards are on the board
        sc.recently_touched(board='mn')


def test_merged_prs_window_repo_and_order(page):
    now = time.time()
    page.answers['merged'] = {'ok': True, 'merges': [
        {'repo': SWARM, 'n': 1, 'at': now - 7200}, {'repo': SWARM, 'n': 2, 'at': now - 60}, {'repo': METH, 'n': 2, 'at': now - 90}]}
    assert [(m['repo'], m['number']) for m in sc.merged_prs(hours=1)['merges']] == [(SWARM, 2), (METH, 2)]
    out = sc.merged_prs(repo=SWARM, hours=3, limit=1)
    assert out['total'] == 2 and [m['url'] for m in out['merges']] == [f'https://github.com/{SWARM}/pull/2']


def test_issue_events_asks_for_the_linked_cards_and_keeps_the_newest(page):
    one = card(SWARM, 1, 'Backlog', closedBy=[{'ref': f'{SWARM}#2'}])
    two = card(SWARM, 2, 'Ready', 'pr')
    page.answers.update({'boards': boards(one, two), 'issue-events': {'ok': True, 'refs': [], 'events': [
        {'t': 3, 'what': 'c'}, {'t': 1, 'what': 'a'}, {'t': 2, 'what': 'ci', 'noise': True}]}})
    out = sc.issue_events(SWARM, 1)
    assert page.params('issue-events')['refs'] == f"{SWARM}#1,{SWARM}#2,item:{one['id']},item:{two['id']}"
    assert [e['what'] for e in out['events']] == ['a', 'c']
    assert [e['what'] for e in sc.issue_events(SWARM, 1, include_noise=True, limit=2)['events']] == ['ci', 'c']
    sc.issue_events(SWARM, 1, include_linked=False)
    assert page.params('issue-events')['refs'] == f"{SWARM}#1,item:{one['id']}"
    page.answers['boards'] = TimeoutError()
    assert sc.issue_events(SWARM, 1)['boards_error']
