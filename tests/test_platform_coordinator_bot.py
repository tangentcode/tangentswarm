"""tangentswarm #519: the platform board (Project 4) has minbot as the bot for its Needs Input
questions and its coordinator tells, with no config. #504 gave it minbot only for the Ready
sweep's judgment exceptions, so a platform question still went to Michal as "no owner bot"."""
import json

import pytest

from tangentswarm import alerts, board, needsinput as NI, tslaunch, parking
from tangentswarm import webhook as W

P, TS = 'tangentcode/platform', 'tangentcode/tangentswarm'
HEAD = 'a' * 40


@pytest.fixture
def wake(tmp_path, monkeypatch):
    """minbot's wake URL and key files (alerts.minbot_wake_files), in a scratch dir."""
    url, key = tmp_path / 'wake.url', tmp_path / 'wake.key'
    monkeypatch.setenv('SWARM_MINBOT_WAKE_URL_FILE', str(url))
    monkeypatch.setenv('SWARM_MINBOT_WAKE_KEY_FILE', str(key))
    url.write_text('https://minbot.example/hook\n')
    key.write_text('k1')
    return url, key


@pytest.fixture
def posts(monkeypatch):
    """Each real POST (webhook.post_wake), kept; out['ok'] False makes it fail."""
    out = {'sent': [], 'ok': True}

    def post_wake(payload, url_file=None, key_file=None, background=True):
        out['sent'].append((payload, str(url_file)))
        return out['ok']
    monkeypatch.setattr(W, 'post_wake', post_wake)
    return out


# -- the mapping ---------------------------------------------------------------------------------

def test_project_4_has_minbot_as_its_coordinator_bot_with_no_config(wake):
    assert board.DEFAULT.owner_bot is None and board.DEFAULT.exception_bot is None
    bot = alerts.coordinator_bot(P)
    assert (bot['name'], bot['url_file'], bot['key_file'], bot['builtin']) == ('minbot', wake[0], wake[1], True)
    assert NI.owner(P) == bot
    assert alerts.owner_bot(P) is None  # not an owner bot: the plain Ready merge stays on


def test_with_no_wake_url_project_4_has_no_coordinator_bot(wake):
    wake[0].write_text(' \n')  # an empty file is no URL
    assert alerts.coordinator_bot(P) is None and NI.owner(P) is None
    wake[0].unlink()
    assert alerts.coordinator_bot(P) is None and NI.owner(P) is None
    assert alerts.exception_bot(P)['name'] == 'minbot'  # #504 is unchanged: its POST fails over to swarmbot


def test_the_other_boards_keep_their_own_bot(wake, monkeypatch):
    assert alerts.coordinator_bot(TS)['name'] == 'MethBot' and alerts.coordinator_bot(TS)['default'] is True
    assert alerts.coordinator_bot('nobody/nothing') is None and alerts.coordinator_bot(None) is None
    monkeypatch.setattr(board.DEFAULT, 'owner_bot', {'name': 'boss', 'url_file': '/x/u'})
    assert alerts.coordinator_bot(P)['name'] == 'boss'  # a board's owner_bot key wins


def test_a_manager_board_4_has_no_built_in_minbot(wake, monkeypatch):
    monkeypatch.setattr(board.DEFAULT, 'flow', board.FLOW_MANAGER)
    assert board.DEFAULT.manager and alerts.coordinator_bot(P) is None


def test_the_needs_input_owners_table_wins_over_the_built_in_minbot(wake, monkeypatch):
    from tangentswarm import config
    real = config.get

    def get(*keys, default=None):
        if keys == ('needs_input', 'owners'):
            return {P: {'name': 'Asker', 'url_file': '/x/u'}}
        return real(*keys, default=default)
    monkeypatch.setattr(config, 'get', get)
    assert NI.owner(P)['name'] == 'Asker'


def test_the_owner_bot_only_paths_do_not_see_the_built_in_minbot(wake):
    """A Codex round limit and a merge cleanup report ask alerts.owner_bot: both stay as they
    were on Project 4, and the plain Ready sweep still merges the board."""
    from tangentswarm import readysweep
    assert alerts.owner_bot(P) is None and readysweep.sweeps(board.DEFAULT) == bool(board.DEFAULT.staging)


# -- Needs Input: minbot is woken, not Michal ----------------------------------------------------

class Cards:
    def __init__(self):
        self.t, self.q, self.alerts = 1000.0, {}, []

    def ask(self, n, text='Blue or red?'):
        self.q[n] = {'id': f'C{n}-{text}', 'at': self.t - 5, 'text': text, 'issues': [40], 'answered': False,
                     'kind': 'PullRequest'}

    def alert(self, text, key, pr=None, st=None):
        self.alerts.append((text, key))
        return True

    def run(self, cards, repo=P):
        return NI.route(alerts.state(), cards, repo, lambda n: self.q.get(n), escalate=self.alert,
                        now=lambda: self.t, post=alerts.bot_post, owner_of=NI.owner)


def test_a_platform_needs_input_card_wakes_minbot_and_names_it_in_the_escalation(wake, posts):
    c = Cards()
    c.run({})
    c.ask(923)
    lines = c.run({923: 'Logo'})
    assert 'woke minbot with priority' in lines[0]
    (payload, url), = posts['sent']
    assert url == str(wake[0]) and payload['kind'] == 'needs-input' and payload['repo'] == P
    assert payload['number'] == 923 and payload['question'] == 'Blue or red?'
    c.t += NI.escalate_after()
    c.run({923: 'Logo'})
    (text, _), = c.alerts
    assert 'minbot has not answered' in text and 'has no owner bot' not in text
    assert len(posts['sent']) == 1  # class 5: the later pass did not wake minbot again


def test_with_no_wake_url_the_platform_question_goes_to_minbot_through_swarmbot(wake, posts):
    """tangentswarm #909: the escalation said "has no owner bot", so the question went to Michal."""
    wake[0].unlink()
    c = Cards()
    c.run({})
    c.ask(923)
    line = c.run({923: ''})[0]
    assert 'has no owner bot' not in line and 'minbot answers for this board' in line and posts['sent'] == []
    c.t += NI.escalate_after()
    c.run({923: ''})
    c.run({923: ''})
    (text, _), = c.alerts
    assert text.startswith('For minbot:') and 'has no owner bot' not in text and str(wake[0]) in text
    assert 'Answer from minbot:' in text and 'Blue or red?' in text


def test_a_failed_post_to_minbot_marks_nothing_and_the_next_pass_tries_again(wake, posts):  # class 3
    c = Cards()
    c.run({})
    c.ask(923)
    posts['ok'] = False
    assert 'the POST to minbot failed' in c.run({923: ''})[0]
    posts['ok'] = True
    assert 'woke minbot with priority' in c.run({923: ''})[0]
    assert len(posts['sent']) == 2


def test_the_same_number_on_two_boards_wakes_each_boards_own_bot(wake, posts):  # class 4
    c = Cards()
    for repo in (P, TS):
        c.run({}, repo=repo)
    c.ask(7)
    assert 'woke minbot' in c.run({7: ''}, repo=P)[0]
    assert 'woke MethBot' in c.run({7: ''}, repo=TS)[0]
    assert [p['repo'] for p, _ in posts['sent']] == [P, TS]


# -- coordinator tells ---------------------------------------------------------------------------

def test_tell_coordinator_tells_minbot_for_a_platform_pr(wake, posts):
    ok, note = parking.tell_coordinator(P, 73, 'park-not-ready', 'why', head_fn=lambda r, n: HEAD)
    assert ok and note == 'minbot was told'
    (payload, url), = posts['sent']
    assert url == str(wake[0])
    assert (payload['kind'], payload['repo'], payload['pr'], payload['head']) == ('exception', P, 73, HEAD)
    assert not list(tslaunch.pending_dir().glob('*.json'))
    assert parking.tell_coordinator(P, 73, 'park-not-ready', 'why', head_fn=lambda r, n: HEAD)[0]
    assert len(posts['sent']) == 1  # class 5: once per repo, PR, head and key


def test_a_failed_tell_to_minbot_is_kept_and_sent_by_the_retry(wake, posts):  # class 3
    posts['ok'] = False
    ok, note = parking.tell_coordinator(P, 73, 'k', 'why', head_fn=lambda r, n: HEAD)
    assert ok and note.startswith('kept for minbot') and 'the POST to minbot failed' in note
    kept = [json.loads(p.read_text()) for p in tslaunch.pending_dir().glob('*.json')]
    assert [(x['repo'], x['pr'], x['key']) for x in kept] == [(P, 73, 'k')]
    posts['ok'] = True
    assert tslaunch.retry_pending(head_fn=lambda r, n: HEAD) == (1, 0)
    assert posts['sent'][-1][0]['repo'] == P and posts['sent'][-1][1] == str(wake[0])


def test_with_no_wake_url_tell_coordinator_tells_nobody_and_keeps_nothing(wake, posts):
    wake[0].unlink()
    ok, note = parking.tell_coordinator(P, 73, 'k', 'why', head_fn=lambda r, n: HEAD)
    assert ok and 'has no board owner bot: nobody is told' in note and posts['sent'] == []
    assert not list(tslaunch.pending_dir().glob('*.json'))
    assert 'has no board owner bot' in alerts.tell_owner_bot('exception', P, 73, head=HEAD, reason='why')


def test_tell_coordinator_still_tells_methbot_on_project_6(wake):
    ok, note = parking.tell_coordinator(TS, 73, 'k', 'why', head_fn=lambda r, n: HEAD, tell=lambda *a, **k: True)
    assert ok and note == 'MethBot was told'


# -- Codex on PR #525: a wake that keeps failing still reaches Michal ----------------------------

def test_a_post_that_keeps_failing_escalates_to_michal_after_the_wait(wake, posts):  # class 3
    c = Cards()
    c.run({})
    c.ask(923)
    posts['ok'] = False
    assert 'the POST to minbot failed' in c.run({923: ''})[0]
    c.t += NI.escalate_after() - 1
    c.run({923: ''})
    assert c.alerts == [] and len(posts['sent']) == 2    # before the wait: only the next try
    c.t += 1
    lines = c.run({923: ''})
    assert any('escalated to Michal' in x for x in lines)
    (text, key), = c.alerts
    assert 'nobody was woken: the POST to minbot failed' in text and 'Blue or red?' in text
    assert key.startswith(f"needs-input-escalate:{P}#923:C923")
    n = len(posts['sent'])
    c.t += NI.escalate_after()
    c.run({923: ''})                                     # class 5: one alert, and no more POSTs
    assert len(c.alerts) == 1 and len(posts['sent']) == n


def test_a_wake_that_goes_through_after_a_failure_waits_for_the_answer_again(wake, posts):
    c = Cards()
    c.run({})
    c.ask(923)
    posts['ok'] = False
    c.run({923: ''})
    c.t += NI.escalate_after() - 1
    posts['ok'] = True
    assert 'woke minbot with priority' in c.run({923: ''})[0]
    c.t += NI.escalate_after() - 1
    c.run({923: ''})
    assert c.alerts == []                                # the clock is the wake, not the old failure
    c.t += 1
    c.run({923: ''})
    assert len(c.alerts) == 1 and 'minbot has not answered' in c.alerts[0][0]


def test_a_failed_post_whose_question_got_an_answer_is_not_escalated(wake, posts):
    c = Cards()
    c.run({})
    c.ask(923)
    posts['ok'] = False
    c.run({923: ''})
    c.q[923]['answered'] = True
    c.t += NI.escalate_after()
    assert any('has an answer: no escalation' in x for x in c.run({923: ''}))
    assert c.alerts == []


def test_a_question_read_that_keeps_raising_escalates_to_michal_after_the_wait(wake, posts):
    """The neighbor case: the wake fails before the POST. Michal gets the card with no text."""
    c = Cards()
    c.run({})

    def read(n):
        raise RuntimeError('gh is down')
    run = lambda: NI.route(alerts.state(), {923: ''}, P, read, escalate=c.alert, now=lambda: c.t,  # noqa: E731
                           post=alerts.bot_post, owner_of=NI.owner)
    assert 'needs-input routing failed' in run()[0]
    c.t += NI.escalate_after()
    assert any('escalated to Michal' in x for x in run())
    (text, _), = c.alerts
    assert 'nobody was woken: the routing failed (RuntimeError)' in text and posts['sent'] == []


def test_a_failed_alert_for_michal_is_tried_again_on_the_next_pass(wake, posts):  # class 3
    c = Cards()
    c.run({})
    c.ask(923)
    posts['ok'] = False
    c.run({923: ''})
    c.t += NI.escalate_after()
    good, c.alert = c.alert, lambda *a, **k: (_ for _ in ()).throw(RuntimeError('no swarmbot'))
    assert any('needs-input escalation failed' in x for x in c.run({923: ''}))
    c.alert = good
    c.run({923: ''})
    assert len(c.alerts) == 1


# -- Codex on PR #525, round 2: the start hold also holds a failed wake with no owner bot --------

def _raising_read(n):
    raise RuntimeError('gh is down')


@pytest.mark.parametrize('has_url, held, paged', [
    (False, True, False),   # no owner bot and the hold is on: no page (tangentswarm #410)
    (False, False, True),   # no owner bot, no hold: Michal gets it
    (True, True, True),     # minbot is the owner: the hold does not keep the page back
    (True, False, True),
])
def test_the_start_hold_keeps_back_a_failed_wake_only_with_no_owner_bot(wake, posts, has_url, held, paged):
    from tangentswarm import sanity
    assert P in sanity.HOLD_REPOS
    if not has_url:
        wake[0].unlink()
    c = Cards()
    run = lambda held: NI.route(alerts.state(), {923: ''}, P, _raising_read, escalate=c.alert,  # noqa: E731
                                now=lambda: c.t, post=alerts.bot_post, owner_of=NI.owner, held=held,
                                first_run_quiet=False)
    run(held)
    c.t += NI.escalate_after()
    run(held)
    assert len(c.alerts) == (1 if paged else 0)
    if not paged:
        run(False)          # the hold is lifted: the page goes out now, once
        run(False)
        assert len(c.alerts) == 1 and 'nobody was woken' in c.alerts[0][0]


def test_an_owner_lookup_that_raises_does_not_hold_the_page_back(wake, posts):
    c = Cards()

    def owner_of(repo):
        raise RuntimeError('config unreadable')
    run = lambda: NI.route(alerts.state(), {923: ''}, P, _raising_read, escalate=c.alert,  # noqa: E731
                           now=lambda: c.t, owner_of=owner_of, held=True, first_run_quiet=False)
    run()
    c.t += NI.escalate_after()
    run()
    assert len(c.alerts) == 1
