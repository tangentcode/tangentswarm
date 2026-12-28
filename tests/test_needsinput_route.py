"""tangentswarm #187: a card that enters Needs Input wakes the repo's owner bot with priority,
carrying the question; one escalation to Michal after 15 minutes with no answer; the owner
map is per repo in config."""
from pathlib import Path

import pytest

from tangentswarm import alerts, config, needsinput as NI, stophook

P, OTHER = 'tangentcode/platform', 'tangentcode/other'
TS, METH = 'tangentcode/tangentswarm', 'tangentcode/methodology'
BOT = {'name': 'MinBot', 'board': None, 'url_file': Path('/u'), 'key_file': None, 'default': False}


class World:
    """The clock, the question comments, the POSTs and the alerts of one test."""

    def __init__(self):
        self.t = 1000.0
        self.q = {}           # (repo, n) -> read_question result
        self.posts, self.alerts = [], []
        self.post_ok = True
        self.bots = {P: BOT}

    def ask(self, n, text='Blue or red?', ago=5, repo=P, answered=False):
        self.q[(repo, n)] = {'id': f'C{len(self.q)}-{text}', 'at': self.t - ago, 'text': text, 'issues': [40], 'answered': answered, 'kind': 'PullRequest'}

    def post(self, payload, bot):
        self.posts.append((payload, bot['name']))
        return self.post_ok

    def alert(self, text, key, pr=None, st=None):
        if any(k == key for _, k in self.alerts):
            return False
        self.alerts.append((text, key))
        return True

    def run(self, cards, repo=P, st=None, **kw):
        return NI.route(st or alerts.state(), cards, repo, lambda n: self.q.get((repo, n)), post=self.post,
                        escalate=self.alert, now=lambda: self.t, owner_of=lambda r: self.bots.get(r), **kw)


@pytest.fixture
def w():
    return World()


def test_a_platform_card_in_needs_input_wakes_minbot_with_the_question_at_once(w):
    w.run({})                                    # the first look: nothing in Needs Input yet
    w.ask(7, 'Blue or red?')
    lines = w.run({7: 'Logo'})
    assert len(w.posts) == 1 and 'woke MinBot with priority' in lines[0]
    payload, name = w.posts[0]
    assert name == 'MinBot' and payload['priority'] == 'high' and payload['question'] == 'Blue or red?'
    assert payload['repo'] == P and payload['pr'] == 7 and payload['issues'] == [40] and payload['title'] == 'Logo'



def _cross_repo_pr(on_issue=True):
    """A methodology PR #7 that closes tangentswarm #107 and methodology #40; the question is
    on the tangentswarm issue (or on the PR itself)."""
    mark = stophook.QUESTION_MARK
    asked = [_c(mark + '\nBlue or red?', '2026-12-02T00:00:00Z')]
    return {'__typename': 'PullRequest', 'comments': {'nodes': [] if on_issue else asked},
            'closingIssuesReferences': {'nodes': [
                {'number': 107, 'repository': {'nameWithOwner': TS}, 'comments': {'nodes': asked if on_issue else []}},
                {'number': 40, 'repository': {'nameWithOwner': METH}, 'comments': {'nodes': []}}]}}


@pytest.mark.parametrize('on_issue', [True, False], ids=['question on the issue', 'question on the PR'])
def test_the_wake_names_the_question_thread_with_its_own_repo_and_moves_only_the_pr_card(w, on_issue):
    """tangentswarm #647 (platform #996): MinBot answered on the closing issue and moved the
    issue card to In Progress. The wake says which card moves. Codex on PR #648: a closing
    issue of another repo keeps its own repo (tangentswarm#107, never methodology#107)."""
    pr = _cross_repo_pr(on_issue)
    gql = lambda q, **v: {'repository': {'issueOrPullRequest': pr}}  # noqa: E731
    w.bots[METH] = BOT
    w.t = NI._epoch('2026-12-02T00:00:05Z')
    route = lambda cards: NI.route(alerts.state(), cards, METH, lambda n: NI.read_question(gql, METH, n),  # noqa: E731
                                   post=w.post, escalate=w.alert, now=lambda: w.t, owner_of=lambda r: w.bots.get(r))
    route({})
    route({7: 'Docs'})
    payload = w.posts[0][0]
    on = f'{TS}#107' if on_issue else f'{METH}#7'
    assert payload['issue_refs'] == [f'{TS}#107', f'{METH}#40'] and payload['question_on'] == on
    how = payload['answer_how']
    assert f'Answer on {on}, where the question is' in how and f'{METH}#107' not in how
    assert f'move only the PR card {METH}#7' in how
    assert f'Never move the card of {TS}#107, {METH}#40' in how and 'stays in Active' in how


def test_the_wake_of_an_issue_card_never_sends_it_to_a_pr_column():
    how = NI.answer_how(P, 9, 'issue', [])
    assert f'Answer on {P}#9' in how and 'In Progress' not in how and 'Backlog or Active' in how


def test_duplicate_passes_wake_the_owner_once(w):  # class 5
    w.run({})
    w.ask(7)
    for _ in range(3):
        w.run({7: ''})
    assert len(w.posts) == 1


def test_two_watchers_with_their_own_state_copy_wake_once(w):  # class 2: the once-key, under its lock
    w.run({})
    a, b = alerts.state(), alerts.state()      # both read before either wakes
    w.ask(7)
    w.run({7: ''}, st=a)
    w.run({7: ''}, st=b)
    assert len(w.posts) == 1


def test_two_watchers_that_first_see_the_card_a_second_apart_wake_once(w):  # class 2, Codex on PR #345
    a, b = alerts.state(), alerts.state()
    w.run({}, st=a)
    w.run({7: ''}, st=a)                         # the daemon sees it at 1000
    w.t += 1
    w.run({7: ''}, st=b)                         # swarm-watch --once at 1001, with its own state copy
    w.t += NI.TEXT_WAIT                          # no question comment: both fall back
    w.run({7: ''}, st=a)
    w.run({7: ''}, st=b)
    assert len(w.posts) == 1


def test_the_routing_state_is_read_and_written_under_one_lock(w, monkeypatch):  # class 2
    import threading
    w.run({})
    w.ask(7)
    inside, release, order = threading.Event(), threading.Event(), []

    def slow_post(payload, bot):
        order.append('a-post')
        inside.set()
        release.wait(5)
        return True
    other = threading.Thread(target=lambda: NI.route(alerts.state(), {7: ''}, P, lambda n: w.q.get((P, n)),
                                                     post=slow_post, escalate=w.alert, now=lambda: w.t,
                                                     owner_of=lambda r: BOT))
    other.start()
    assert inside.wait(5)
    second = threading.Thread(target=lambda: order.append('b-done') or w.run({7: ''}))
    second.start()
    second.join(0.3)
    assert second.is_alive()                     # b waits for a's pass to end
    release.set()
    other.join(5)
    second.join(5)
    assert w.posts == []                         # b found a's wake: no second POST


def test_a_quick_return_waits_for_the_new_question_not_the_old_one(w):  # class 5, Codex on PR #345
    w.run({})
    w.ask(7, 'first?')
    w.run({7: ''})
    w.run({})                                    # answered: the card left
    w.t += 20
    w.run({7: ''})                               # back 20 s later; 'first?' is still the newest comment
    assert [p[0]['question'] for p in w.posts] == ['first?']
    w.t += 10
    w.ask(7, 'second?')
    w.run({7: ''})
    assert [p[0]['question'] for p in w.posts] == ['first?', 'second?']
    w.t += NI.ESCALATE_AFTER
    w.run({7: ''})
    assert 'second?' in w.alerts[0][0]


def test_a_failed_post_is_not_recorded_and_is_tried_again(w):  # class 3
    w.run({})
    w.ask(7)
    w.post_ok = False
    assert 'failed' in w.run({7: ''})[0]
    w.t += 600                                   # no escalation clock runs from a failed wake
    w.post_ok = True
    w.run({7: ''})
    assert len(w.posts) == 2 and w.alerts == []


def test_the_wake_waits_for_the_question_comment_after_the_move(w):  # class 1: the card moves first
    w.run({})
    assert w.run({7: ''}) == [] and w.posts == []
    w.t += 30
    w.ask(7, 'Which logo?')
    w.run({7: ''})
    assert w.posts[0][0]['question'] == 'Which logo?'


def test_with_no_question_comment_the_owner_still_wakes_after_a_wait(w):
    w.run({})
    w.run({7: ''})
    w.t += NI.TEXT_WAIT
    w.run({7: ''})
    assert len(w.posts) == 1 and 'no swarm question comment' in w.posts[0][0]['question']


def test_an_old_question_of_an_earlier_stint_is_not_sent(w):
    w.run({})
    w.ask(7, 'old one', ago=NI.OLD_QUESTION + 60)
    assert w.run({7: ''}) == [] and w.posts == []
    w.ask(7, 'new one')
    w.run({7: ''})
    assert w.posts[0][0]['question'] == 'new one'


def test_unanswered_after_15_minutes_escalates_to_michal_once(w):
    w.run({})
    w.ask(7, 'Blue or red?')
    w.run({7: ''})
    w.t += NI.ESCALATE_AFTER - 1
    w.run({7: ''})
    assert w.alerts == []
    w.t += 1
    w.run({7: ''})
    w.t += 3600
    w.run({7: ''})
    assert len(w.alerts) == 1
    text, key = w.alerts[0]
    assert text.startswith('For Michal') and 'MinBot has not answered' in text and 'Blue or red?' in text
    assert key.startswith(f'needs-input-escalate:{P}#7:')


def test_an_answer_read_right_before_the_escalation_stops_it(w):  # class 1
    w.run({})
    w.ask(7)
    w.run({7: ''})
    w.q[(P, 7)]['answered'] = True               # MinBot answered between two passes
    w.t += NI.ESCALATE_AFTER
    assert 'has an answer' in w.run({7: ''})[0] and w.alerts == []


def test_a_card_that_left_needs_input_is_not_escalated_and_starts_again_when_back(w):
    w.run({})
    w.ask(7)
    w.run({7: ''})
    w.run({})                                    # answered: the card moved out
    w.t += NI.ESCALATE_AFTER
    w.run({})
    assert w.alerts == []
    w.ask(7, 'second question')
    w.run({7: ''})
    assert [p[0]['question'] for p in w.posts] == ['Blue or red?', 'second question']


def test_the_same_number_in_two_repos_does_not_collide(w):  # class 4
    w.bots[OTHER] = dict(BOT, name='OtherBot')
    st = alerts.state()
    w.run({}, st=st)
    w.run({}, repo=OTHER, st=st)
    w.ask(7, 'platform q')
    w.ask(7, 'other q', repo=OTHER)
    w.run({7: ''}, st=st)
    w.run({7: ''}, repo=OTHER, st=st)
    assert sorted(name for _, name in w.posts) == ['MinBot', 'OtherBot']
    w.run({}, st=st)                             # the platform card leaves; the other one stays tracked
    track = __import__('json').loads(NI.route_path().read_text())
    assert track[f'{OTHER}#7'].get('woken') and track[f'{P}#7'].get('gone')


def test_a_repo_with_no_owner_bot_escalates_to_michal_after_15_minutes(w):
    w.bots = {}                                  # tangentswarm #909: platform always has minbot
    w.run({}, repo=OTHER)
    w.ask(7, repo=OTHER)
    assert 'no owner bot' in w.run({7: ''}, repo=OTHER)[0] and w.posts == []
    w.t += NI.ESCALATE_AFTER
    w.run({7: ''}, repo=OTHER)
    assert len(w.alerts) == 1 and w.alerts[0][0].startswith('For Michal') and 'has no owner bot' in w.alerts[0][0]


def test_the_first_look_records_old_cards_without_waking(w):
    w.ask(7)
    w.run({7: ''})
    w.t += 3600
    w.run({7: ''})
    assert w.posts == [] and w.alerts == []


def test_the_owner_map_is_per_repo_in_config_and_falls_back_to_the_board_bot(monkeypatch):
    conf = {'needs_input': {'owners': {P: {'name': 'MinBot', 'url_file': '~/mb.url', 'key_file': '~/mb.key'}},
                            'escalate_after': 300}}
    monkeypatch.setattr(config, 'load', lambda: conf)
    bot = NI.owner(P)
    assert bot['name'] == 'MinBot' and bot['url_file'] == Path('~/mb.url').expanduser() and not bot['default']
    assert NI.escalate_after() == 300
    monkeypatch.setattr(alerts, 'owner_bot', lambda repo: {'name': 'BoardBot'})
    assert NI.owner(OTHER) == {'name': 'BoardBot'}


def _c(body, at, login='tangentstorm'):
    return {'author': {'login': login}, 'body': body, 'createdAt': at}


def test_read_question_finds_the_newest_question_and_an_answer_after_it():
    mark = stophook.QUESTION_MARK
    pr = {'__typename': 'PullRequest', 'comments': {'nodes': [_c(mark + '\nOld?', '2026-12-01T00:00:00Z'),
                                                             _c(mark + '\nNew?', '2026-12-02T00:00:00Z')]},
          'closingIssuesReferences': {'nodes': [{'number': 40, 'comments': {'nodes': []}}]}}
    gql = lambda q, **v: {'repository': {'issueOrPullRequest': pr}}  # noqa: E731
    q = NI.read_question(gql, P, 7)
    assert q['text'] == 'New?' and q['issues'] == [40] and not q['answered'] and q['at'] > 0
    pr['closingIssuesReferences']['nodes'][0]['comments']['nodes'].append(_c('Red.', '2026-12-02T00:05:00Z', 'minbot'))
    assert NI.read_question(gql, P, 7)['answered']
    pr['comments']['nodes'] = [_c('no question here', '2026-12-02T00:00:00Z')]
    pr['closingIssuesReferences']['nodes'] = []
    assert NI.read_question(gql, P, 7) is None


def test_a_card_gone_for_a_week_is_forgotten(w):
    w.run({})
    w.ask(7)
    w.run({7: ''})
    w.run({})
    w.t += NI.GONE_KEEP + 1
    w.run({})
    assert f'{P}#7' not in __import__('json').loads(NI.route_path().read_text())


def test_the_watchdog_pass_routes_the_platform_cards(monkeypatch):
    from tangentswarm import boardcache, watchdog
    seen = []
    monkeypatch.setattr(NI, 'new_cards', lambda *a, **k: [])
    monkeypatch.setattr(NI, 'route', lambda st, cards, repo, read, escalate=None, elsewhere=None: seen.append((cards, repo)) or ['x'])
    monkeypatch.setattr(boardcache, 'open_prs', lambda snap: [({'col': 'Needs Input'}, {'number': 7, 'title': 'T'})])
    monkeypatch.setattr(boardcache, 'open_issues', lambda snap: [])
    monkeypatch.setattr(boardcache, 'col', lambda it: it['col'])
    wd = watchdog.Watchdog.__new__(watchdog.Watchdog)
    wd.dry, wd.st, wd.alert, wd._g = False, alerts.state(), lambda *a, **k: True, {'gql': lambda q, **v: {}}
    assert wd.needs_input_pass({}) == ['x'] and seen == [({7: 'T'}, boardcache.REPO)]


def test_a_cache_gap_does_not_wake_the_owner_again(w):  # tangentswarm #362, class 5
    w.run({}, elsewhere=[])
    w.ask(7)
    w.run({7: ''}, elsewhere=[])
    w.t += 60
    w.run({}, elsewhere=[])                      # the cache dropped the card
    w.t += 600
    w.run({7: ''}, elsewhere=[])                 # and added it back: the same entry
    w.t += 600
    w.run({7: ''}, elsewhere=[])
    assert len(w.posts) == 1


def test_a_card_seen_elsewhere_has_left_and_its_return_waits_for_a_new_question(w):
    w.run({}, elsewhere=[])
    w.ask(7, 'First?')
    w.run({7: ''}, elsewhere=[])
    w.run({}, elsewhere=[7])                     # the snapshot shows it in another column
    w.t += 30
    w.ask(7, 'Second?')
    w.run({7: ''}, elsewhere=[])
    assert [p['question'] for p, _ in w.posts] == ['First?', 'Second?']


def test_a_close_event_marks_the_routing_entry_gone(w):  # Codex on PR #363
    w.run({}, elsewhere=[])
    w.ask(7, 'First?')
    w.run({7: ''}, elsewhere=[])
    assert NI.closed(P, 7, at=w.t + 1, now=lambda: w.t + 1)
    w.t += 30
    w.ask(7, 'Second?')
    w.run({7: ''}, elsewhere=[])
    assert [p['question'] for p, _ in w.posts] == ['First?', 'Second?']


def test_a_card_absent_past_gone_keep_is_dropped(w):
    w.run({}, elsewhere=[])
    w.ask(7)
    w.run({7: ''}, elsewhere=[])
    w.t += NI.GONE_KEEP + 1
    w.run({}, elsewhere=[])
    import json
    assert f'{P}#7' not in json.loads(NI.route_path().read_text())


# -- tangentswarm #410: the start hold and a once-key without the stint clock ----------------

def _hold_on():
    from tangentswarm import sanity
    sanity.start_hold_path().parent.mkdir(parents=True, exist_ok=True)
    sanity.start_hold_path().write_text('')


def test_the_start_hold_suppresses_the_no_owner_bot_escalation(w):
    w.bots = {}
    _hold_on()
    w.run({})
    w.ask(7)
    w.run({7: ''})
    for _ in range(3):
        w.t += NI.ESCALATE_AFTER + 120
        assert w.run({7: ''}) == []
    assert w.alerts == []
    __import__('tangentswarm.sanity').sanity.start_hold_path().unlink()
    w.run({7: ''})                               # the hold is lifted: it is sent once, for minbot (#909)
    w.run({7: ''})
    assert len(w.alerts) == 1 and w.alerts[0][0].startswith('For minbot')


def test_the_start_hold_keeps_a_repo_that_it_does_not_hold(w):
    w.bots = {}
    _hold_on()
    w.run({}, repo=OTHER)
    w.ask(7, repo=OTHER)
    w.run({7: ''}, repo=OTHER)
    w.t += NI.ESCALATE_AFTER
    w.run({7: ''}, repo=OTHER)
    assert len(w.alerts) == 1


def test_the_start_hold_keeps_the_escalation_of_a_repo_with_an_owner_bot(w):
    w.run({}, held=True)
    w.ask(7)
    w.run({7: ''}, held=True)
    w.t += NI.ESCALATE_AFTER
    w.run({7: ''}, held=True)
    assert len(w.alerts) == 1 and 'MinBot has not answered' in w.alerts[0][0]


def _reset_clock():
    """The routing entries are lost (a fresh stint for every card), as in the Dec 8 report."""
    NI.route_path().write_text('{}')


@pytest.mark.parametrize('with_question', [True, False])
def test_a_reset_of_the_stint_clock_does_not_escalate_again(w, with_question):  # class 5
    w.bots = {}
    w.run({}, held=False)
    if with_question:
        w.ask(7)
    for _ in range(3):
        w.run({7: ''}, held=False)               # a new stint starts its clock
        w.t += NI.TEXT_WAIT
        w.run({7: ''}, held=False)               # the wake (no owner bot: only a log line)
        w.t += NI.ESCALATE_AFTER + 60
        w.run({7: ''}, held=False)
        _reset_clock()
    assert len(w.alerts) == 1
    assert w.alerts[0][1] == f"needs-input-escalate:{P}#7:" + (w.q[(P, 7)]['id'] if with_question else 'no-question')


def test_a_reset_after_the_card_left_keeps_the_old_question_key(w):  # class 5
    w.bots = {}
    w.run({}, held=False)
    w.ask(7, ago=10)
    w.run({7: ''}, held=False)
    w.t += NI.ESCALATE_AFTER
    w.run({7: ''}, held=False)
    w.run({}, held=False)                        # it left; the entry keeps the last question id
    w.t += NI.OLD_QUESTION * 2
    w.run({7: ''}, held=False)                   # back: the old question is not this stint's
    w.t += NI.TEXT_WAIT + NI.ESCALATE_AFTER
    w.run({7: ''}, held=False)
    w.t += NI.ESCALATE_AFTER
    w.run({7: ''}, held=False)
    assert len(w.alerts) == 1                    # same card, same question: the page is sent once


def test_a_reset_of_the_stint_clock_does_not_wake_the_owner_again(w):  # class 5
    w.run({}, held=False)
    w.ask(7)
    for _ in range(3):
        w.run({7: ''}, held=False)
        w.t += NI.OLD_QUESTION + NI.TEXT_WAIT    # the question now looks like an older stint's
        w.run({7: ''}, held=False)
        _reset_clock()
    assert len(w.posts) == 1


def test_a_hold_set_during_the_pass_stops_the_next_escalation(w):  # class 1, Codex on PR #425
    w.bots = {}
    w.run({})
    w.ask(7)
    w.ask(8)
    w.run({7: '', 8: ''})
    w.t += NI.ESCALATE_AFTER
    read = lambda n: (_hold_on() if n == 7 and w.alerts == [] else None) or w.q.get((P, n))  # noqa: E731
    NI.route(alerts.state(), {7: '', 8: ''}, P, read, post=w.post,
             escalate=lambda text, key, pr=None, st=None: w.alerts.append((text, key)),
             now=lambda: w.t, owner_of=lambda r: None)
    assert [k for _, k in w.alerts] == [f"needs-input-escalate:{P}#7:{w.q[(P, 7)]['id']}"]  # 8 waits for the hold
