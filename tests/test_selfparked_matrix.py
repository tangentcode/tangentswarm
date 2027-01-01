"""tangentswarm #928: a worker that stopped by itself never leaves its card with no worker and no
alert. The state matrix (the #243 rule: watchdog.py changed), then the failure, stale, legacy and
concurrency cases. Every read, move, post, resume and ping is a fake: no network, no tmux.

Cells the change cannot reach: how full a column is, the head of Ready, and the feature flags (the
pass judges each In Progress card alone and reads no flag)."""
import fcntl
import json

import pytest

from tangentswarm import alerts, blocked, board, boards, ghretry, needsinput, questioncard as qc, selfparked as S
from tangentswarm import stall, stophook, sweep, watchdog as WD

PLAT, TS = board.PLATFORM_REPO, 'tangentcode/tangentswarm'
IP, NI, BL = board.IN_PROGRESS, board.NEEDS_INPUT, board.BLOCKED
T0 = 1_800_000_000.0
DENIAL = ('Permission for this action was denied by the Claude Code auto mode classifier. Reason: [Destructive or '
          "Unwanted Actions]. If you have other tasks that don't depend on this action, continue.")


def iso(t):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(t, timezone.utc).isoformat().replace('+00:00', 'Z')


def user(text):
    return {'type': 'user', 'message': {'role': 'user', 'content': text}}


def say(text):
    return {'type': 'assistant', 'message': {'role': 'assistant', 'content': [{'type': 'text', 'text': text}]}}


def use(i, name='Bash', **args):
    return {'type': 'assistant', 'message': {'role': 'assistant', 'content': [
        {'type': 'tool_use', 'id': i, 'name': name, 'input': args}]}}


def result(i, text, error=False, **kw):
    return {'type': 'user', 'message': {'role': 'user', 'content': [
        {'type': 'tool_result', 'tool_use_id': i, 'content': text, 'is_error': error}]}, **kw}


def write(path, *rows, t=T0):
    path.write_text(''.join(json.dumps(dict(r, timestamp=iso(t + i))) + '\n' for i, r in enumerate(rows)))
    return path


def stop(text='The work goes on.', denied=False, asked=False, at=T0, began=None):
    return dict(began=at - 5 if began is None else began, at=at, text=text, asked=asked,
                denied={'call': 'Bash: Install the new config', 'reason': '[Unwanted]'} if denied else None)


STOPS = {'denied': stop(denied=True), 'asked': stop(asked=True), 'question': stop('Port 80 or 8080?'),
         'waits': stop('I wait for #77.'), 'plain': stop(), 'unreadable': None}


def card(n=876, repo=TS, col=IP, labels=(), head='a' * 40, closes=(874,)):
    b = board.for_repo(repo)
    return dict(board=b.number, repo=repo, n=n, col=col, branch=f'b{n}', head=head, labels=set(labels), closes=list(closes),
                issues=[(i, '') for i in closes], mergeable='MERGEABLE', url=f'https://github.com/{repo}/pull/{n}')


class Ops:
    """The world: the cards by (repo, n), their workers, and what the pass did."""
    g = {'gql': None}

    def __init__(self, *cards, stop=None, parked=True):
        self.cards = {(c['repo'], c['n']): c for c in cards}
        self.live, self.coming, self.parked, self.the_stop = set(), set(), parked, stop
        self.did, self.pings, self.fail, self.flying, self.is_answered = [], [], {}, False, False
        self.closed_refs, self.on_post, self.ping_ok = set(), lambda: None, True
        self.cloud_reads = []
        self.sessions, self.stops, self.no_session = {}, {}, set()  # of one card, by its number
        self.clouds = set()  # the issues and PRs with a cloud worker (tangentswarm #1054)
        self.events, self.t = [], T0   # GitHub's status changes: (time, from, to)
        self.reads, self.batch_ok = [], True   # ('card' or 'history', n) alone, ('facts', n, ...) batched

    def workers(self, now):
        return self.live, lambda c: (c['repo'], c['n']) in self.coming, \
            lambda c: self.parked and c['n'] not in self.no_session

    def row(self, c):
        return dict(session=self.sessions.get(c['n'], f"s{c['n']}"), cwd=f"/w/{c['n']}", screen='/screens/x.ansi', at=iso(T0))

    def stop(self, row):
        return self.stops.get(row['session'], self.the_stop)

    def mark(self, row):
        return repr(self.stop(row))

    def in_flight(self, c, row):
        return self.flying

    def facts(self, cards):
        self.reads.append(('facts', *(c['n'] for c in cards)))
        if not self.batch_ok:
            raise RuntimeError('the batched read failed')
        kept = list(self.reads)
        out = {(c['repo'], c['n']): (self.card(c), self.history(c)) for c in cards}
        self.reads = kept
        return out

    def card(self, c):
        self.reads.append(('card', c['n']))
        now = self.cards[c['repo'], c['n']]
        return dict(state='OPEN', draft=True, head=now['head'], item=f"IT{c['n']}", col=now['col'])

    def busy(self, c):
        return 'live now' if (sweep._name(c['repo']), c['branch']) in self.live else None

    def cloud(self, c):
        self.cloud_reads.append(c['n'])
        if self.fail.get('cloud'):
            raise RuntimeError('cloud failed')
        return (c['repo'], c['n']) in self.clouds

    def history(self, c):
        self.reads.append(('history', c['n']))
        project = board.for_repo(c['repo']).id
        return S.history_of([dict(createdAt=iso(t), previousStatus=a, status=b, project={'id': project})
                             for t, a, b in self.events], project)

    def to(self, col, t, repo=TS):
        """The card goes to col at t (a person, a bot or the swarm)."""
        c = self.cards[repo, 876]
        self.events.append((t, c['col'], col))
        c['col'] = col

    def answered(self, c, since):
        return self.is_answered

    def open_refs(self, refs):
        return [r for r in refs if r not in self.closed_refs]

    def _do(self, what, c, *a):
        if self.fail.get(what):
            raise RuntimeError(f'{what} failed')
        self.did.append((what, c['repo'], c['n'], *a))

    def post(self, c, q, key):
        self._do('post', c, q)
        self.on_post()

    def move(self, c, item, col):
        self._do('move', c, col)
        self.events.append((self.t, IP, col))
        self.cards[c['repo'], c['n']]['col'] = col

    def hold(self, c, refs, reason):
        self._do('hold', c, tuple(refs))
        self.events.append((self.t, IP, BL))
        self.cards[c['repo'], c['n']]['col'] = BL
        return 'held'

    def resume(self, c, rule, why):
        self._do('resume', c, rule, why)
        return True, 'sent'

    def ping(self, text, key, c):
        if self.ping_ok:
            self.pings.append(text)
        return self.ping_ok

    def kinds(self):
        return [x[0] for x in self.did]


@pytest.fixture
def path(tmp_path):
    return tmp_path / 'selfparked.json'


def go(ops, path, t, **kw):
    ops.t = t
    got = [dict(c) for c in ops.cards.values()]
    return S.run(ops.g, None, now=t, ops=ops, path=path, cards=(got, {c['repo'] for c in got}),
                 active=lambda *a: [], **kw)


def settle(ops, path, t=T0 + 10):
    """The pass that first sees the card, and the pass after the grace. Returns the later time."""
    go(ops, path, t)
    t += max(S.GRACE, S.START_GRACE if not ops.parked else 0)
    go(ops, path, t)
    return t


# -- the state matrix ------------------------------------------------------------------------

COLS = [c for c in list(board.COLUMNS) + [board.DEFERRED]]
WANT = {'denied': ['post', 'move'], 'asked': ['move'], 'question': ['post', 'move'], 'waits': ['hold'],
        'plain': ['resume'], 'unreadable': ['resume']}


@pytest.mark.parametrize('repo', [PLAT, TS])
@pytest.mark.parametrize('kind', sorted(WANT))
def test_an_in_progress_card_with_a_parked_worker_gets_one_action_and_one_ping(path, repo, kind):
    ops = Ops(card(repo=repo), stop=STOPS[kind])
    settle(ops, path)
    want = ['resume'] if (kind, repo) == ('asked', PLAT) else WANT[kind]   # platform: the tool moved the card then
    assert ops.kinds() == want and len(ops.pings) == 1
    col = ops.cards[repo, 876]['col']
    assert col == {'hold': BL, 'resume': IP}.get(want[-1], NI)


@pytest.mark.parametrize('repo', [PLAT, TS])
@pytest.mark.parametrize('col', [c for c in COLS if c != IP])
def test_no_other_column_is_touched(path, col, repo):
    ops = Ops(card(repo=repo, col=col), stop=STOPS['denied'])
    settle(ops, path)
    assert ops.did == [] and ops.pings == []


@pytest.mark.parametrize('repo', [PLAT, TS])
@pytest.mark.parametrize('state', ['live', 'coming', 'blocked label', 'request in the spool'])
def test_a_card_with_a_worker_or_a_hold_is_left_alone(path, state, repo):
    ops = Ops(card(repo=repo, labels=('blocked',) if state == 'blocked label' else ()), stop=STOPS['denied'])
    if state == 'live':
        ops.live = {(sweep._name(repo), 'b876')}
    ops.coming = {(repo, 876)} if state == 'coming' else set()
    ops.flying = state == 'request in the spool'
    settle(ops, path)
    assert ops.did == [] and ops.pings == []


@pytest.mark.parametrize('repo', [PLAT, TS])
def test_a_card_with_no_session_is_told_and_gets_no_second_worker(path, repo, monkeypatch):
    """A person, or an agent that is not a Claude, can work on it: only the idle sweep starts one."""
    monkeypatch.setattr(S, 'START_GRACE', 10 * S.GRACE + 10)
    ops = Ops(card(repo=repo), parked=False)
    go(ops, path, T0)
    go(ops, path, T0 + S.GRACE)                      # its launch can still be on its way
    assert ops.pings == []
    for t in (0, 60):
        go(ops, path, T0 + S.START_GRACE + t)
    assert ops.did == [] and len(ops.pings) == 1 and 'no parked session' in ops.pings[0]
    go(ops, path, T0 + S.START_GRACE + S.REALERT)
    assert ops.did == [] and len(ops.pings) == 2


def test_it_acts_at_the_first_pass_after_the_grace(path):
    ops = Ops(card(), stop=STOPS['denied'])
    go(ops, path, T0)
    go(ops, path, T0 + S.GRACE - 1)
    assert ops.did == []
    go(ops, path, T0 + S.GRACE)
    assert ops.kinds() == ['post', 'move']


# -- retries and the last alert --------------------------------------------------------------

def test_the_retries_end_with_a_person_and_the_alert_comes_again(path):
    ops = Ops(card(), stop=STOPS['plain'])
    t = settle(ops, path)
    for _ in range(S.MAX_TRIES + 3):
        t += S.RETRY_EVERY
        go(ops, path, t)
    assert ops.kinds() == ['resume'] * S.MAX_TRIES
    looks = [p for p in ops.pings if 'A person must look' in p]
    assert len(looks) == 1
    go(ops, path, t + S.REALERT)
    assert len([p for p in ops.pings if 'A person must look' in p]) == 2
    ops.cards[TS, 876]['head'] = 'b' * 40           # new work: new tries
    go(ops, path, t + S.REALERT + 1)
    assert ops.kinds() == ['resume'] * (S.MAX_TRIES + 1)


def test_two_retries_are_spaced(path):
    ops = Ops(card(), stop=STOPS['plain'])
    t = settle(ops, path)
    go(ops, path, t + S.RETRY_EVERY - 1)
    assert ops.kinds() == ['resume']


# -- class 1 and 5: stale and repeated facts -------------------------------------------------

def test_the_card_is_read_again_before_the_action(path):
    ops = Ops(card(), stop=STOPS['denied'])
    old = [dict(card())]
    ops.cards[TS, 876]['col'] = board.AUTO_REVIEW    # the snapshot still says In Progress
    for t in (T0, T0 + S.GRACE):
        S.run(ops.g, None, now=t, ops=ops, path=path, cards=(old, {TS}), active=lambda *a: [])
    assert ops.did == []


@pytest.mark.parametrize('change', ['the card moved', 'the worker runs'])
def test_a_change_during_the_post_stops_the_move(path, change):
    ops = Ops(card(), stop=STOPS['denied'])

    def on_post():
        if change == 'the card moved':
            ops.cards[TS, 876]['col'] = board.AUTO_REVIEW
        else:
            ops.live = {(sweep._name(TS), 'b876')}
    ops.on_post = on_post
    settle(ops, path)
    assert ops.kinds() == ['post']


@pytest.mark.parametrize('kind, col', [('denied', NI), ('question', NI), ('asked', NI), ('waits', BL)])
def test_a_stop_that_was_handled_is_never_asked_or_held_again(path, kind, col):
    ops = Ops(card(), stop=STOPS[kind])
    t = settle(ops, path)
    assert ops.cards[TS, 876]['col'] == col
    ops.to(IP, t + 30)                               # the answer came: the same old stop is seen again
    ops.did.clear()
    settle(ops, path, t + 60)
    assert ops.kinds() == ['resume'] and 'read the newest comments' in ops.did[0][4]


def test_a_question_that_the_stop_hook_handled_before_is_not_asked_again(path):
    ops = Ops(card(repo=PLAT), stop=STOPS['question'])
    ops.to(NI, T0 + 5, PLAT)                         # no pass saw it there
    ops.to(IP, T0 + 15, PLAT)
    settle(ops, path, T0 + 20)
    assert ops.kinds() == ['resume']


def test_a_new_stop_after_the_answer_asks_again(path):
    ops = Ops(card(), stop=STOPS['denied'])
    t = settle(ops, path)
    ops.to(IP, t + 20)
    ops.the_stop = stop(denied=True, at=t + 30)
    ops.did.clear()
    settle(ops, path, t + 60)
    assert ops.kinds() == ['post', 'move']


@pytest.mark.parametrize('kind, col', [('denied', NI), ('question', NI), ('asked', NI), ('waits', NI), ('denied', BL)])
def test_a_stale_snapshot_of_a_hold_never_hides_a_new_stop(path, kind, col):
    """Codex on PR #934: the hold is over and the worker stopped again, but the snapshot still
    shows the old column. That look is no hold of the new stop."""
    ops = Ops(card(), stop=dict(STOPS[kind], began=T0 + 100, at=T0 + 110))
    ops.to(col, T0 + 10)
    ops.to(IP, T0 + 90)
    old = [dict(card(col=col))]
    S.run(ops.g, None, now=T0 + 120, ops=ops, path=path, cards=(old, {TS}), active=lambda *a: [])
    settle(ops, path, T0 + 130)
    assert ops.kinds() == WANT[kind]


def test_a_new_stop_before_the_card_left_the_hold_is_asked(path):
    """The answer resumed the worker, and it was blocked again while the card was in Needs Input."""
    ops = Ops(card(), stop=stop(denied=True, began=T0 + 50, at=T0 + 60))
    ops.to(NI, T0 + 10)
    ops.to(IP, T0 + 90)
    settle(ops, path, T0 + 100)
    assert ops.kinds() == ['post', 'move']


def test_a_hold_in_the_middle_of_the_turn_is_for_that_turn(path):
    """report_status moves the card during the turn, before the last words of the worker."""
    ops = Ops(card(), stop=stop('Port 80 or 8080?', began=T0, at=T0 + 60))
    ops.to(NI, T0 + 40)
    ops.to(IP, T0 + 90)
    settle(ops, path, T0 + 100)
    assert ops.kinds() == ['resume']


def test_a_stop_during_a_hold_is_told_to_read_the_answer(path):
    """The second stop of #876: a status text in Needs Input, then the answer and the move back."""
    ops = Ops(card(), stop=stop(began=T0 + 50, at=T0 + 60))
    ops.to(NI, T0 + 10)
    ops.to(IP, T0 + 900)
    settle(ops, path, T0 + 910)
    assert ops.kinds() == ['resume'] and 'read the newest comments' in ops.did[0][4]


def test_an_event_of_another_project_is_no_hold():
    ev = [dict(createdAt=iso(T0), previousStatus=IP, status=NI, project={'id': 'other'}), None, {}]
    assert S.history_of(ev, 'mine') == dict(held=None, left=None, stay=None)


def test_the_own_move_counts_before_github_shows_its_event(path):
    ops = Ops(card(), stop=STOPS['denied'])
    t = settle(ops, path)
    ops.events.clear()
    ops.cards[TS, 876]['col'] = IP
    settle(ops, path, t + 60)
    assert ops.kinds() == ['post', 'move', 'resume']


def test_a_hold_that_did_not_move_the_card_is_not_recorded(path):
    ops = Ops(card(), stop=STOPS['waits'])
    ops.hold = lambda c, refs, reason: 'its issue lost the label during the hold; no move'
    settle(ops, path)
    rec = json.loads(path.read_text())[f'{TS}#876']
    assert 'held_at' not in rec and rec['fails'] == 1 and ops.pings == []


def test_a_board_with_no_blocked_column_holds_by_the_label(path, monkeypatch):
    b = board.for_repo(TS)
    monkeypatch.setattr(b, 'option', {k: v for k, v in b.option.items() if k != BL})
    ops = Ops(card(), stop=STOPS['waits'])
    ops.hold = lambda c, refs, reason: 'its board has no Blocked column; it stays in In Progress'
    settle(ops, path)
    assert 'fails' not in json.loads(path.read_text())[f'{TS}#876'] and len(ops.pings) == 1


def test_a_failed_history_read_takes_no_action(path):
    ops = Ops(card(), stop=STOPS['denied'])

    def broken(c):
        raise RuntimeError('GitHub is down')
    ops.history = broken
    settle(ops, path)
    assert ops.did == []


def test_a_stale_column_does_not_give_new_tries_but_a_real_return_does(path):
    ops = Ops(card(), stop=STOPS['plain'])
    t = settle(ops, path)
    old = [dict(card(col=board.AUTO_REVIEW))]
    S.run(ops.g, None, now=t + 1, ops=ops, path=path, cards=(old, {TS}), active=lambda *a: [])
    assert json.loads(path.read_text())[f'{TS}#876']['tries'] == 1
    ops.to(board.AUTO_REVIEW, t + 2)
    ops.to(IP, t + 3)
    settle(ops, path, t + 4)
    assert ops.kinds() == ['resume'] * 2 and json.loads(path.read_text())[f'{TS}#876']['tries'] == 1


def test_the_real_history_and_answer_reads(monkeypatch):
    b, asked = board.for_repo(TS), []
    ev = [dict(createdAt=iso(T0), previousStatus=IP, status=NI, project={'id': b.id}),
          dict(createdAt=iso(T0 + 9), previousStatus=NI, status=IP, project={'id': b.id})]

    def gql(q, **kw):
        asked.append(kw)
        return {'repository': {'pullRequest': {'timelineItems': {'nodes': ev}}}}
    ops = S.Ops({'gql': gql})
    assert ops.history(card()) == dict(held=T0, left=T0 + 9, stay=T0 + 9)
    assert asked == [dict(owner='tangentcode', name='tangentswarm', n=876)]
    monkeypatch.setattr(needsinput, 'read_question', lambda *a: {'at': T0, 'answered': True})
    assert ops.answered(card(), T0 - 1) and not ops.answered(card(), T0 + 1)   # an older question's answer


def test_an_answered_question_resumes_the_worker(path):
    ops = Ops(card(), stop=STOPS['asked'])
    ops.is_answered = True
    settle(ops, path)
    assert ops.kinds() == ['resume'] and 'read the newest comments' in ops.did[0][4]


def test_a_wait_for_closed_work_is_over(path):
    ops = Ops(card(), stop=STOPS['waits'])
    ops.closed_refs = {(TS, 77)}
    settle(ops, path)
    assert ops.kinds() == ['resume']


# -- class 3 and 6: failures -----------------------------------------------------------------

@pytest.mark.parametrize('kind, what', [('denied', 'post'), ('denied', 'move'), ('waits', 'hold'), ('plain', 'resume')])
def test_a_failed_action_is_tried_again_and_then_reported(path, kind, what):
    ops = Ops(card(), stop=STOPS[kind])
    ops.fail = {what: True}
    t = settle(ops, path)
    rec = json.loads(path.read_text())[f'{TS}#876']
    assert rec['fails'] == 1 and 'held_at' not in rec and ops.pings == []     # no success is recorded
    go(ops, path, t + S.ERROR_WAIT - 1)
    assert json.loads(path.read_text())[f'{TS}#876']['fails'] == 1
    step = max(S.ERROR_WAIT, S.RETRY_EVERY)
    for i in range(1, S.MAX_FAILS + 1):
        go(ops, path, t + i * step)
    assert any('A person must look' in p for p in ops.pings)                 # never silent
    if kind != 'plain':                                                      # (its tries are used up)
        ops.fail = {}
        go(ops, path, t + (S.MAX_FAILS + 1) * step)
        assert ops.cards[TS, 876]['col'] in (NI, BL)
        assert 'fails' not in json.loads(path.read_text())[f'{TS}#876']


def test_a_ping_that_fails_is_sent_by_the_next_pass(path):
    ops = Ops(card(), stop=STOPS['denied'])
    ops.ping_ok = False
    t = settle(ops, path)
    assert ops.kinds() == ['post', 'move'] and ops.pings == []
    ops.ping_ok = True
    go(ops, path, t + 60)
    go(ops, path, t + 120)
    assert len(ops.pings) == 1 and ops.kinds() == ['post', 'move']


def test_one_bad_card_never_stops_the_rest(path):
    ops = Ops(card(1), card(2), stop=STOPS['plain'])
    real = ops.resume
    ops.resume = lambda c, *a: real(c, *a) if c['n'] == 2 else (False, 'no slot')
    settle(ops, path)
    assert [x[2] for x in ops.did] == [2]


# -- class 2 and 4: concurrency, keys, old state ---------------------------------------------

def test_two_passes_never_run_at_once(path):
    ops = Ops(card(), stop=STOPS['denied'])
    go(ops, path, T0)
    with open(f'{path}.lock', 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        assert 'another pass' in go(ops, path, T0 + S.GRACE)[0]
    assert ops.did == []


def test_one_number_in_two_repos_does_not_collide(path):
    ops = Ops(card(7, PLAT), card(7, TS), stop=STOPS['denied'])
    ops.live = {(sweep._name(PLAT), 'b7')}
    settle(ops, path)
    assert ops.did and {x[1] for x in ops.did} == {TS}


@pytest.mark.parametrize('old', ['', '[]', '{"x": 1}', 'not json'])
def test_a_bad_state_file_is_a_fresh_start(path, old):
    path.write_text(old)
    ops = Ops(card(), stop=STOPS['denied'])
    settle(ops, path)
    assert ops.kinds() == ['post', 'move']


def test_a_record_goes_with_its_pr_but_not_with_an_unread_board(path):
    path.write_text(json.dumps({f'{TS}#1': {'held_at': 5}, 'o/unread#2': {'held_at': 5}}))
    go(Ops(card(), stop=STOPS['plain']), path, T0)
    assert set(json.loads(path.read_text())) == {f'{TS}#876', 'o/unread#2'}


def test_a_dry_run_changes_nothing(path):
    ops = Ops(card(), stop=STOPS['denied'])
    lines = go(ops, path, T0 + S.GRACE, dry=True)
    assert 'would act: denied' in lines[0] and ops.did == ops.pings == [] and not path.exists()


# -- the transcript --------------------------------------------------------------------------

def test_the_876_stop_is_a_denied_action(tmp_path):
    f = write(tmp_path / 't.jsonl', user('Read the brief.'), use('a', description='Check'), result('a', 'ok'),
              use('b', command='SECRET=x install', description='Install the new config'),
              result('b', DENIAL, True, toolDenialKind='automode-blocked'),
              say("What's left is to install the version with the new keys."))
    got = S.read_stop(f)
    assert got == dict(began=T0, at=T0 + 5, text="What's left is to install the version with the new keys.", asked=False,
                       denied=dict(call='Bash: Install the new config', reason='[Destructive or Unwanted Actions]'))
    q = S.decide(got, card(), False)[1]
    assert 'Install the new config' in q and 'SECRET' not in q
    assert not qc.asks_nothing(q)


@pytest.mark.parametrize('why, rows, denied', [
    ('a built-in check, no kind', [use('b'), result('b', 'Permission for this command was denied by a built-in check.', True)], True),
    ('the user said no', [use('b'), result('b', "The user doesn't want to proceed with this tool use.", True)], True),
    ('a file error', [use('b'), result('b', 'Exit code 1\ncat: x: Permission denied', True)], False),
    ('it found another way', [use('b'), result('b', DENIAL, True), use('c'), result('c', 'ok')], False),
    ('the next call failed too', [use('b'), result('b', DENIAL, True), use('c'), result('c', 'Exit code 1', True)], True),
    ('a new prompt came', [use('b'), result('b', DENIAL, True), user('Go on.'), say('Done.')], False),
    ('a call that began before the denial', [use('b'), use('c'), result('b', DENIAL, True), result('c', 'ok')], True),
])
def test_which_turns_end_in_a_denial(tmp_path, why, rows, denied):
    assert bool(S.read_stop(write(tmp_path / 't.jsonl', user('Go.'), *rows))['denied']) is denied, why


def test_a_posted_needs_input_is_asked_and_a_refused_one_is_not(tmp_path):
    name = 'mcp__tangentswarm__needs_input'
    rows = lambda ok: [user('Go.'), use('q', name, pr=1), result('q', json.dumps({'posted': ok}))]  # noqa: E731
    assert S.read_stop(write(tmp_path / 'a.jsonl', *rows(True)))['asked'] is True
    assert S.read_stop(write(tmp_path / 'b.jsonl', *rows(False)))['asked'] is False


def test_a_missing_or_broken_transcript(tmp_path):
    assert S.read_stop(tmp_path / 'none.jsonl') is None
    (tmp_path / 'x.jsonl').write_text('not json\n[]\n')
    assert S.read_stop(tmp_path / 'x.jsonl') is None


@pytest.mark.parametrize('text, refs', [
    ('I wait for #12.', [(TS, 12)]),
    ('This PR is blocked by tangentcode/platform#900 and #13.', [(PLAT, 900), (TS, 13)]),
    ('I cannot go on until https://github.com/tangentcode/platform/pull/5 is merged.', [(PLAT, 5)]),
    ('I am not waiting for #12.', []),
    ('I no longer wait for #12.', []),
    ('I wait for the Codex review of #876.', []),                          # its own PR
    ('This PR waits for #874.', []),                                       # its own issue
    ('It adds a native "Blocked by" hold for launches (#189).', []),       # these two are real worker texts
    ('Until this fix or #1336 is on main, other PRs can fail the same check.', []),
    ('I wait for the test slot. See #12.', []),
])
def test_what_a_worker_waits_for(text, refs):
    assert S.waits_for(text, TS, (876, 874)) == refs


@pytest.mark.parametrize('text, asked', [('Port 80 or 8080?', True), ('I do not need a decision from Michal.', False),
                                         ('Should I run the tests now?', False), ('', False)])
def test_only_a_real_question_goes_to_michal(text, asked):
    assert bool(S.asks(text)) is asked


# -- the real outside calls, with fakes below them -------------------------------------------

def test_the_question_is_posted_once_and_the_owner_bot_is_woken(monkeypatch):
    posts, woken = [], []
    monkeypatch.setattr(ghretry, 'comment', lambda sh, repo, n, body: posts.append((repo, n, body)))
    monkeypatch.setattr(alerts, 'tell_owner_bot', lambda kind, repo, n, question: woken.append((kind, repo, n)) or True)
    monkeypatch.setattr(qc, 'info', lambda *a: {})
    ops = S.Ops({'gql': None})
    for repo in (TS, TS, PLAT):
        assert ops.post(card(repo=repo), 'Port 80 or 8080?', f'{repo}#876:s@1') is None
    assert [p[:2] for p in posts] == [(TS, 876), (PLAT, 876)]
    assert set(woken) == {('needs-input', TS, 876)}                          # platform: the column routes it
    body = posts[0][2]
    assert body.startswith(stophook.QUESTION_MARK)
    from tangentswarm import falsequestion
    assert falsequestion.status_report(body.replace(stophook.QUESTION_MARK, '').strip(), 876) is None  # never released


def test_a_failed_post_is_not_marked_as_posted(monkeypatch):
    calls = []

    def comment(*a):
        calls.append(a)
        if len(calls) == 1:
            raise RuntimeError('GitHub is down')
    monkeypatch.setattr(ghretry, 'comment', comment)
    monkeypatch.setattr(alerts, 'tell_owner_bot', lambda *a, **k: True)
    monkeypatch.setattr(qc, 'info', lambda *a: {})
    ops = S.Ops({'gql': None})
    with pytest.raises(RuntimeError):
        ops.post(card(), 'A or B?', 'k')
    ops.post(card(), 'A or B?', 'k')
    assert len(calls) == 2


def test_the_hold_and_the_ping_use_the_swarm_paths(monkeypatch):
    seen = []
    monkeypatch.setattr(blocked, 'hold', lambda *a, **k: seen.append(('hold', *a)))
    monkeypatch.setattr(blocked, 'follow_pr', lambda *a, **k: {'state': 'error', 'why': 'no label'})
    monkeypatch.setattr(stall, 'wake_now', lambda text, key, pr, kind, repo: seen.append((kind, repo, pr)) or True)
    ops = S.Ops({'gql': None})
    with pytest.raises(RuntimeError, match='no label'):
        ops.hold(card(), [(TS, 77)], 'It waits.')
    assert seen == [('hold', TS, 876, [(TS, 77)], 'It waits.')]
    assert ops.ping('x', 'k', card()) and seen[-1] == ('self-parked', TS, 876)


def test_the_cards_come_from_the_snapshots_and_a_failed_board_is_left_out(monkeypatch):
    node = lambda repo, n: {'number': n, 'repo': repo, 'head': 'h', 'branch': 'b', 'closes': [3], 'labels': ['Blocked']}  # noqa: E731

    def snapshot(gql, b):
        if TS not in b.repos:
            raise RuntimeError('limit')
        return {IP: [node(TS, 9)]}
    monkeypatch.setattr(boards, 'snapshot', snapshot)
    lines = []
    cards, repos = S.read_cards(None, {'prs': [], 'issues': []}, lines.append)
    assert [(c['repo'], c['n'], c['labels'], c['issues']) for c in cards] == [(TS, 9, {'blocked'}, [(3, '')])]
    assert TS in repos and len(lines) == len([b for b in board.BOARDS[1:] if not b.manager and TS not in b.repos])


def test_the_move_and_the_resume_name_the_repo_and_the_column(monkeypatch):
    seen = []
    monkeypatch.setattr(board, 'move_card', lambda g, item, col, sh=None, **k: seen.append((item, col, k)))
    monkeypatch.setattr(sweep, 'start_or_resume', lambda c, rule, why: seen.append((c['issues'], rule)) or (True, 'ok'))
    monkeypatch.setattr(qc, 'info', lambda *a: {'issues': {874: 'A title'}})
    ops = S.Ops({'gql': None})
    assert ops.move(card(), 'IT', NI) is True
    item, col, kw = seen[0]
    assert (item, col, kw['repo'], kw['n'], kw['frm'], kw['expect'], kw['b']) == ('IT', NI, TS, 876, IP, (IP,), board.for_repo(TS))
    assert ops.resume(card(), sweep.PARKED, 'why') == (True, 'ok') and seen[1] == ([(874, 'A title')], sweep.PARKED)


def test_the_worker_reads_find_the_parked_session(monkeypatch, tmp_path):
    from tangentswarm import parking, slots, spool
    monkeypatch.setattr(sweep, 'live_set', lambda: set())
    monkeypatch.setattr(slots, 'PROJECTS', tmp_path / 'projects')
    wt = tmp_path / 'tangentswarm.b876'
    wt.mkdir()
    parking.append('park', session='s1', pane='%1', window='w', cwd=str(wt), branch='b876', repo=TS, pr='', note='idle')
    ops, c = S.Ops({'gql': None}), card()
    live, waiting, parked = ops.workers(T0)
    assert S._stuck(c, live, waiting) and parked(c) and not parked(card(5))
    row = ops.row(c)
    assert row['session'] == 's1' and ops.row(card(5)) is None
    t = parking.transcript(str(wt), 's1')
    t.parent.mkdir(parents=True)
    write(t, user('Go.'), say('Port 80 or 8080?'))
    assert ops.stop(row)['text'] == 'Port 80 or 8080?'
    monkeypatch.setattr(spool, 'in_flight', lambda ops: [{'op': 'stophook', 'cwd': str(wt)}])
    assert ops.in_flight(c, row) and not ops.in_flight(card(5), None)


# -- fewer reads (tangentswarm #1056) ---------------------------------------------------------

FAR = 'someone/far'   # a repo of another owner on a board of ours


@pytest.fixture
def far(monkeypatch):
    b = board.for_repo(TS)
    monkeypatch.setattr(b, 'repos', (*b.repos, FAR))
    assert boards.cross_owner(b, FAR) and board.for_repo(FAR) is b
    return b


def stuck(ops, path, t=T0):
    """Passes until SwarmBot was told of every card (no session: nothing to resume). The time."""
    t = settle(ops, path, t)
    assert len(ops.pings) == len(ops.cards)
    ops.reads.clear(), ops.pings.clear()
    return t


def test_unchanged_stuck_cards_are_not_read_again_and_the_alert_still_comes(path, far, monkeypatch):
    monkeypatch.setattr(S, 'RECHECK', 10 * S.REALERT)        # only the alert timer is due here
    ops = Ops(card(1, FAR), card(2, FAR), card(3, FAR), parked=False)
    t = stuck(ops, path)
    for i in range(1, 4):
        go(ops, path, t + 60 * i)
    assert ops.reads == [] and ops.pings == []
    go(ops, path, t + S.REALERT)
    assert ops.reads == [('facts', 1, 2, 3)] and len(ops.pings) == 3
    go(ops, path, t + S.REALERT + 60)
    assert len(ops.reads) == 1 and len(ops.pings) == 3


@pytest.mark.parametrize('repo', [PLAT, TS, FAR])
@pytest.mark.parametrize('change', ['head', 'labels', 'moved', 'worker', 'transcript', 'backstop'])
def test_a_change_or_the_backstop_reads_the_card_again(path, far, change, repo, monkeypatch):
    monkeypatch.setattr(S, 'REALERT', 10 * S.RECHECK)
    ops = Ops(card(1, repo), card(2, repo), parked=change == 'transcript', stop=STOPS['plain'])
    t = T0 + 10
    for _ in range(S.MAX_TRIES + 3):
        go(ops, path, t)
        t += max(S.RETRY_EVERY, S.START_GRACE)
    ops.reads.clear()
    go(ops, path, t - 1)
    if ops.reads:       # the backstop can end in the passes above, by its configured value
        ops.reads.clear()
    last = json.loads(path.read_text())[f'{repo}#1']['seen']['at']
    go(ops, path, last + 1)
    assert ops.reads == []
    one = ops.cards[repo, 1]
    t = last + 2
    if change == 'head':
        one['head'] = 'c' * 40
    elif change == 'labels':
        one['labels'] = {'bug'}
    elif change == 'moved':
        one['moved'] = iso(t)
    elif change == 'worker':                 # one came, and it is gone again
        ops.coming = {(repo, 1)}
        go(ops, path, t)
        ops.coming = set()
        go(ops, path, t)
        t += S.START_GRACE
        monkeypatch.setattr(S, 'RECHECK', 10 * S.RECHECK + S.START_GRACE)
    elif change == 'transcript':
        ops.the_stop = dict(STOPS['plain'], text='New words.')
    else:
        t = last + S.RECHECK
    go(ops, path, t)
    want = ('facts', 1, 2) if change in ('backstop', 'transcript') else ('facts', 1)
    assert ops.reads[0] == want


def test_an_action_reads_the_card_alone_right_before_it(path):
    ops = Ops(card(1), card(2), stop=STOPS['plain'])
    settle(ops, path)
    assert ops.kinds() == ['resume'] * 2
    assert ops.reads == [('facts', 1, 2), ('card', 1), ('history', 1), ('card', 2), ('history', 2)]


def test_a_card_that_moved_after_the_batched_read_gets_no_action(path):
    ops = Ops(card(1), card(2), stop=STOPS['plain'])
    real = ops.resume

    def resume(c, *a):   # the resume of the first card takes a while
        ops.cards[TS, 2]['col'] = board.AUTO_REVIEW
        return real(c, *a)
    ops.resume = resume
    settle(ops, path)
    assert [x[2] for x in ops.did] == [1]


def test_a_failed_read_is_not_kept_and_a_failed_batch_reads_each_card(path):
    ops = Ops(card(1), card(2), parked=False)
    ops.batch_ok = False
    real = ops.card

    def one_fails(c):
        if c['n'] == 1:
            raise RuntimeError('GitHub is down')
        return real(c)
    ops.card = one_fails
    t = settle(ops, path)
    d = json.loads(path.read_text())
    assert 'seen' not in d[f'{TS}#1'] and d[f'{TS}#1']['fails'] == 1 and d[f'{TS}#2']['seen']
    ops.card, ops.batch_ok = real, True
    ops.reads.clear()
    go(ops, path, t + S.ERROR_WAIT)
    assert ops.reads == [('facts', 1)] and len(ops.pings) == 2


@pytest.mark.parametrize('seen', [None, {}, {'key': 'x'}])
def test_a_record_with_no_or_an_old_look_is_read(path, seen):
    path.write_text(json.dumps({f'{TS}#1': {'since': T0 - 2 * S.START_GRACE, 'looked_at': T0 - 1, 'seen': seen}}))
    ops = Ops(card(1), parked=False)
    go(ops, path, T0)
    assert ops.reads == [('facts', 1)]


def test_a_dry_run_always_looks(path):
    ops = Ops(card(1), parked=False)
    t = stuck(ops, path)
    assert 'would act' in go(ops, path, t + 1, dry=True)[0] and ops.reads == [('facts', 1)]


class BatchGql:
    """GitHub for Ops.facts: the PRs in cols ({(repo, n): column}), with the cards of FAR left out
    of projectItems. pages: the card lookup of a repo gives its cards one a page."""

    def __init__(self, b, cols, pages=False):
        self.b, self.cols, self.pages, self.asked, self.lost = b, cols, pages, [], None

    def value(self, col):
        return {'name': col, 'optionId': self.b.option.get(col)}

    def items(self, repo, at=0):
        nodes = [{'id': f'{r}:{n}', 'isArchived': False, 'fieldValueByName': self.value(col),
                  'content': {'__typename': 'PullRequest', 'number': n, 'repository': {'nameWithOwner': r}}}
                 for (r, n), col in self.cols.items() if r == repo]
        size = 1 if self.pages else len(nodes)
        return {'nodes': nodes[at:at + size], 'pageInfo': {'hasNextPage': at + size < len(nodes), 'endCursor': str(at + size)}}

    def __call__(self, q, **v):
        import re
        self.asked.append(q)
        if q == boards.CONTENT_ITEMS_Q:
            return {'node': {'items': self.items(v['search'][5:], int(v['c']))}}
        out = {}
        for k, owner, name, n in re.findall(r'(c\d+): repository\(owner:"(.+?)",name:"(.+?)"\)\{pullRequest\(number:(\d+)\)', q):
            repo, n = f'{owner}/{name}', int(n)
            own = [] if repo == FAR else [{'id': f'{repo}:{n}', 'project': {'id': self.b.id},
                                           'fieldValueByName': self.value(self.cols[repo, n])}]
            ev = dict(createdAt=iso(T0 + n), previousStatus=NI, status=IP, project={'id': self.b.id})
            out[k] = {'pullRequest': {'state': 'OPEN', 'isDraft': True, 'headRefOid': f'h{n}',
                                      'projectItems': {'nodes': own}, 'timelineItems': {'nodes': [ev]}}}
        for k, repo in re.findall(r'(r\d+): node\(id:"[^"]+"\).*?query: ?"repo:(.+?)"', q):
            out[k] = {'items': self.items(repo)}
        return {k: x for k, x in out.items() if k != self.lost}


@pytest.mark.parametrize('pages', [False, True])
def test_the_reads_of_several_cards_are_batched_with_one_lookup_for_a_repo(far, pages):
    cols = {(FAR, 1): IP, (FAR, 2): NI, (FAR, 3): IP, (TS, 1): IP}
    gql = BatchGql(far, cols, pages)
    got = S.Ops({'gql': gql}).facts([card(n, repo) for repo, n in cols])
    assert len(gql.asked) == (2 + 2 if pages else 2)   # the PRs, the cards of FAR (and its next pages)
    for (repo, n), col in cols.items():
        fresh, past = got[repo, n]
        assert fresh == dict(state='OPEN', draft=True, head=f'h{n}', item=f'{repo}:{n}', col=col)
        assert past == dict(held=None, left=T0 + n, stay=T0 + n)
    S.Ops({'gql': gql}).facts([card(1, FAR)])
    assert len(gql.asked) == (4 if pages else 2) + (4 if pages else 2)   # the next pass looks it up again


@pytest.mark.parametrize('lost', ['c1', 'r0'])
def test_an_answer_that_is_not_whole_is_a_failed_read(far, lost):
    gql = BatchGql(far, {(FAR, 1): IP, (FAR, 2): IP})
    gql.lost = lost
    with pytest.raises(LookupError):
        S.Ops({'gql': gql}).facts([card(1, FAR), card(2, FAR)])


def test_many_cards_take_few_queries(far, monkeypatch):
    monkeypatch.setattr(board, 'PR_CARDS', 3)
    cols = {(TS, n): IP for n in range(1, 8)}
    gql = BatchGql(far, cols)
    assert len(S.Ops({'gql': gql}).facts([card(n) for _, n in cols])) == 7 and len(gql.asked) == 3


def test_the_mark_follows_the_transcript(tmp_path, monkeypatch):
    from tangentswarm import parking, slots
    monkeypatch.setattr(slots, 'PROJECTS', tmp_path)
    ops, row = S.Ops({'gql': None}), {'cwd': '/w/1', 'session': 's1'}
    assert ops.mark(row) is None
    t = parking.transcript('/w/1', 's1')
    t.parent.mkdir(parents=True)
    write(t, user('Go.'))
    before = ops.mark(row)
    write(t, user('Go.'), say('Done.'))
    assert before and ops.mark(row) != before


# -- Active issues ---------------------------------------------------------------------------

def active(ops, d, t, cards=(), repos=(TS,), col=board.ACTIVE, flying=()):
    b = board.for_repo(TS)
    node = {'state': 'OPEN', 'projectItems': {'nodes': [
        {'id': 'I', 'project': {'id': b.id}, 'fieldValueByName': {'name': col, 'optionId': b.option.get(col)}}]}}
    return S.active_pass(ops, list(cards), set(repos), d, t, False, flying=set(flying), read=lambda *a: node,
                         listed=lambda x: [(TS, 874)] if TS in x.repos else [])


def test_an_active_issue_with_no_pr_is_told_once():
    ops, d = Ops(), {}
    active(ops, d, T0)
    assert ops.pings == []
    active(ops, d, T0 + S.START_GRACE)
    active(ops, d, T0 + S.START_GRACE + 60)
    assert len(ops.pings) == 1 and f'{TS}#874' in ops.pings[0]


@pytest.mark.parametrize('kw', [dict(cards=[card()]), dict(flying=[(TS, 874)]), dict(repos=()), dict(col=board.BACKLOG)])
def test_an_active_issue_that_is_fine_or_not_known_is_not_told(kw):
    ops, d = Ops(), {}
    active(ops, d, T0, **kw)
    active(ops, d, T0 + S.START_GRACE, **kw)
    assert ops.pings == []


def test_an_undelivered_active_ping_is_sent_again():
    ops, d = Ops(), {}
    ops.ping_ok = False
    active(ops, d, T0)
    active(ops, d, T0 + S.START_GRACE)
    ops.ping_ok = True
    active(ops, d, T0 + S.START_GRACE + 60)
    assert len(ops.pings) == 1


def test_the_store_read_with_no_store_and_with_one(tmp_path, monkeypatch):
    from tangentswarm import boardstore
    db = tmp_path / 'store.sqlite'
    monkeypatch.setattr(boardstore, 'default_path', lambda: db)
    b = board.for_repo(TS)
    assert S.store_active(b) == [] and not db.exists()
    s = boardstore.Store(db)
    for i, (kind, place, open_) in enumerate([('Issue', board.ACTIVE, 1), ('Issue', board.ACTIVE, 0),
                                              ('Issue', board.BACKLOG, 1), ('PullRequest', board.ACTIVE, 1)]):
        s.db.execute('INSERT INTO cards(item, board, kind, repo, number, place, open) VALUES(?,?,?,?,?,?,?)',
                     (f'i{i}', b.number, kind, TS, i + 1, place, open_))
    assert S.store_active(b) == [(TS, 1)]


# -- the watchdog ----------------------------------------------------------------------------

@pytest.mark.parametrize('dry', [False, True])
def test_the_watchdog_runs_the_pass_each_minute(dry):
    calls = []
    w = WD.Watchdog(g={'gql': None}, dry=dry, out=lambda line: None, st=object(), panes=object(),
                    selfparked=lambda g, snap, now, dry: calls.append((snap, now, dry)) or ['x'])
    assert w.selfparked_pass('SNAP', T0) == ['x'] and calls == [('SNAP', T0, dry)]


# -- cloud workers (tangentswarm #1054) --------------------------------------------------------

@pytest.mark.parametrize('parked', [True, False])
@pytest.mark.parametrize('repo', [board.PLATFORM_REPO, TS])
def test_a_card_with_a_cloud_worker_is_left_alone(path, repo, parked):
    ops = Ops(card(repo=repo), stop=stop(), parked=parked)
    ops.clouds = {(repo, 876)}
    t = settle(ops, path)
    go(ops, path, t + S.REALERT)
    assert ops.did == [] and ops.pings == []
    ops.clouds = set()  # the label was taken off: a local worker is expected again
    go(ops, path, t + S.REALERT + S.CLOUD_EVERY)
    assert ops.pings


def test_a_cloud_worker_that_cannot_be_read_starts_nothing(path):
    ops = Ops(card(), stop=stop())
    ops.fail['cloud'] = True
    settle(ops, path)
    assert ops.did == [] and ops.pings == []


@pytest.mark.parametrize('mark', ['label', 'field'])
def test_the_real_cloud_read(mark):
    import cloudfake
    ops = S.Ops({'gql': cloudfake.by_hand(TS, 876, mark).gql})
    assert ops.cloud(card()) and ops.cloud(dict(repo=TS, n=3)) and not ops.cloud(card(877))


def test_an_active_issue_with_a_cloud_thread_and_no_pr_is_not_told():
    ops, d = Ops(), {}
    ops.clouds = {(TS, 874)}
    active(ops, d, T0)
    active(ops, d, T0 + S.START_GRACE)
    assert ops.pings == []


def test_an_unchanged_stuck_card_costs_no_cloud_read(path, monkeypatch):
    """tangentswarm #1056: the cloud lookup reads GitHub, so the skip comes before it."""
    monkeypatch.setattr(S, 'RECHECK', 10 * S.REALERT)
    ops = Ops(card(1), card(2), parked=False)
    t = stuck(ops, path)
    ops.cloud_reads.clear()
    go(ops, path, t + 60)
    assert ops.cloud_reads == [] and ops.reads == []
    ops.clouds = {(TS, 1)}                       # a person started a thread since the last look
    go(ops, path, t + S.REALERT)
    assert ops.cloud_reads == [1, 2] and ops.reads == [('facts', 2)] and len(ops.pings) == 1


def test_a_cloud_worker_that_came_after_the_batched_read_stops_the_action(path):
    ops = Ops(card(1), card(2), stop=STOPS['plain'])
    real = ops.resume

    def resume(c, *a):
        ops.clouds = {(TS, 2)}
        return real(c, *a)
    ops.resume = resume
    settle(ops, path)
    assert [x[2] for x in ops.did] == [1]


def test_the_cloud_lookups_of_a_pass_share_one_read_of_a_repo_and_keep_no_failure(far):
    asked, down = [], [True]

    def gql(q, **v):
        asked.append(q)
        if down[0]:
            raise RuntimeError('GitHub is down')
        return {'node': {'items': {'nodes': [], 'pageInfo': {'hasNextPage': False}}}}
    ops = S.Ops({'gql': gql})
    with pytest.raises(RuntimeError):
        boards.content_item(ops.lookup, far, FAR, 1)
    down[0] = False
    for n in (1, 2, 3):
        boards.content_item(ops.lookup, far, FAR, n)
    assert len(asked) == 2
    boards.content_item(S.Ops({'gql': gql}).lookup, far, FAR, 1)    # the next pass reads again
    assert len(asked) == 3


# -- the worker of a later card changes while the pass works on an earlier one (Codex on PR #1061) --

def change_worker(ops, what):
    """The worker of card 2 changes."""
    if what == 'a new session':
        ops.sessions[2], ops.stops['new'] = 'new', stop(at=T0 + 500)
    elif what == 'the same session went on':
        ops.stops['s2'] = stop(at=T0 + 500)
    elif what == 'its session is gone':
        ops.no_session = {2}
    elif what == 'it runs':
        ops.live = {(sweep._name(TS), 'b2')}
    elif what == 'it is on its way':
        ops.coming = {(TS, 2)}
    else:
        ops.in_flight = lambda c, row: c['n'] == 2


CHANGES = ['a new session', 'the same session went on', 'its session is gone', 'it runs', 'it is on its way',
           'a spool request']


@pytest.mark.parametrize('what', CHANGES)
@pytest.mark.parametrize('kind', ['denied', 'asked', 'question', 'waits', 'plain'])
@pytest.mark.parametrize('when', ['first card', 'own read'])
def test_an_old_stop_of_a_changed_worker_starts_no_action(path, kind, what, when):
    ops = Ops(card(1), card(2), stop=STOPS[kind])
    ops.stops['s1'] = stop()                     # card 1 is resumed, and that takes a while
    if when == 'first card':
        real = ops.resume

        def resume(c, *a):
            if c['n'] == 1:
                change_worker(ops, what)
            return real(c, *a)
        ops.resume = resume
    else:                                        # during the last GitHub read of card 2 itself
        real = ops.history

        def history(c):
            if ops.reads[-1] == ('card', 2):
                change_worker(ops, what)
            return real(c)
        ops.history = history
    t = settle(ops, path)
    assert [x[2] for x in ops.did] == [1] and len(ops.pings) == 1
    if what in ('a new session', 'the same session went on'):
        go(ops, path, t + 60)                    # the next pass reads the new stop: a plain one
        assert [x[:3] for x in ops.did[1:]] == [('resume', TS, 2)]


@pytest.mark.parametrize('what', CHANGES)
def test_a_worker_that_changed_during_the_post_keeps_its_card(path, what):
    ops = Ops(card(2), stop=STOPS['denied'])
    ops.on_post = lambda: change_worker(ops, what)
    settle(ops, path)
    assert ops.kinds() == ['post'] and ops.cards[TS, 2]['col'] == IP


def test_a_session_that_parked_during_the_pass_stops_the_alert(path):
    ops = Ops(card(1), card(2), stop=STOPS['plain'])
    ops.no_session = {2}
    real = ops.resume

    def resume(c, *a):
        ops.no_session = set()
        return real(c, *a)
    go(ops, path, T0)
    ops.resume = resume
    t = T0 + max(S.GRACE, S.START_GRACE)
    go(ops, path, t)
    assert not any('no parked session' in p for p in ops.pings)
