"""swarm-usage (tangentswarm #232): each reader on fixtures, the error shape, the cache and its
debounce, and the /api/usage routes. No network: HTTP and commands are fakes."""
import json
import os
import threading
import time

import pytest

from tangentswarm import status_api as S
from tangentswarm import muselogs as ML
from tangentswarm import usage as U
from tangentswarm import auth as A

NOW = 1_800_000_000.0
TOKEN = 'sk-ant-oat01-SECRET-TOKEN'
SECRET = 's' * 40
HUMAN = {'X-Swarm-User': 'tangentstorm', 'X-Swarm-Proxy-Secret': SECRET}

CLAUDE_ANSWER = {'five_hour': {'utilization': 41.0, 'resets_at': '2027-01-15T10:00:00Z'},
                 'seven_day': {'utilization': 63.5, 'resets_at': '2027-01-19T00:00:00Z'},
                 'seven_day_opus': None}
CODEX_ANSWER = {'plan_type': 'pro', 'rate_limit': {
    'primary_window': {'used_percent': 92, 'limit_window_seconds': 18000, 'reset_at': NOW + 3600},
    'secondary_window': {'used_percent': 30, 'limit_window_seconds': 604800, 'reset_at': NOW + 86400}}}
MUSE_ANSWER = {'schemaVersion': 1, 'allowance': {
    'tier': 'muse-pro', 'observedAtMs': int(NOW * 1000),
    'window': {'usedPercent': 12, 'resetsAtMs': int((NOW + 7200) * 1000), 'windowDurationMins': 300},
    'weekly': {'usedPercent': 55, 'resetsAtMs': int((NOW + 5 * 86400) * 1000)}}}
MUSE_EMPTY = {'allowance': None, 'reason': 'server_sent_no_usage', 'hint': 'no usage data yet', 'schemaVersion': 1}


def write_cred(home, rel, data, mode=0o600):
    p = home / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data))
    os.chmod(p, mode)
    return p


class Fake:
    """A host with fixture answers: http by URL, a muse command, a fixed clock."""

    def __init__(self, tmp_path, http=None, muse=None, which=True, agy=None):
        self.home = tmp_path / 'home'
        self.home.mkdir(exist_ok=True)
        self.answers = dict(http or {})
        self.calls, self.ran = [], []
        self.muse = muse   # (exit code, stdout) or None: no muse CLI
        self.agy = agy     # (exit code, stdout) or None: no agy CLI
        self.host = U.Host(home=self.home, http=self.http, run=self.run,
                           which=lambda n: f'/usr/bin/{n}' if which and self.cmds().get(n) is not None else None,
                           now=lambda: NOW)

    def cmds(self):
        return {'muse': self.muse, 'agy': self.agy}

    def http(self, url, headers):
        self.calls.append((url, dict(headers)))
        a = self.answers.get(url)
        if isinstance(a, Exception):
            raise a
        if a is None:
            raise U.UsageError('HTTP 404')
        return a

    def run(self, argv):
        self.ran.append(argv)
        return self.cmds()[os.path.basename(argv[0])]


def claude_cred(home, **kw):
    c = {'accessToken': TOKEN, 'expiresAt': int((NOW + 3600) * 1000), 'subscriptionType': 'max'}
    c.update(kw)
    return write_cred(home, '.claude/.credentials.json', {'claudeAiOauth': c})


# -- the error shape ---------------------------------------------------------------------------

def test_every_row_has_every_field_and_no_source_is_unknown(tmp_path):
    f = Fake(tmp_path)   # no credential files, no muse
    rows = U.collect(f.host)
    assert [r['provider'] for r in rows] == ['Claude', 'Codex', 'Muse', 'Gemini']
    for r in rows:
        assert set(U.FIELDS) <= set(r)
        assert r['error'] == U.NO_SOURCE
        assert r['used'] is None and r['limit'] is None and r['plan'] is None
        assert r['fetched_at'] == U.iso(NOW)
    assert not f.calls and not f.ran


def test_a_reader_bug_is_a_row_with_the_error_type_only(tmp_path):
    def boom(host):
        raise RuntimeError(f'leaked {TOKEN}')
    rows = U.collect(Fake(tmp_path).host, (('Claude', boom),))
    assert rows[0]['error'] == 'reader failed: RuntimeError'
    assert TOKEN not in json.dumps(rows)


# -- Claude ------------------------------------------------------------------------------------

def test_claude_reads_the_oauth_usage_endpoint_and_shows_the_nearest_window(tmp_path):
    f = Fake(tmp_path, {U.CLAUDE_URL: CLAUDE_ANSWER})
    claude_cred(f.home)
    r = U.read_one('Claude', U.read_claude, f.host)
    assert r['error'] is None
    assert (r['plan'], r['used'], r['limit'], r['unit']) == ('max', 63.5, 100, '%')
    assert (r['window'], r['resets_at']) == ('7-day', '2027-01-19T00:00:00Z')
    assert [w['window'] for w in r['windows']] == ['5-hour', '7-day']
    url, h = f.calls[0]
    assert url == U.CLAUDE_URL and h['Authorization'] == f'Bearer {TOKEN}'
    assert h['anthropic-beta'] == 'oauth-2025-04-20'
    assert TOKEN not in json.dumps(r)


def test_claude_expired_token_is_not_fetched_or_renewed(tmp_path):
    f = Fake(tmp_path, {U.CLAUDE_URL: CLAUDE_ANSWER})
    claude_cred(f.home, expiresAt=int((NOW - 1) * 1000))
    r = U.read_one('Claude', U.read_claude, f.host)
    assert r['error'].startswith('token expired') and r['used'] is None
    assert not f.calls


def test_a_credential_file_others_can_read_is_refused(tmp_path):
    f = Fake(tmp_path, {U.CLAUDE_URL: CLAUDE_ANSWER})
    os.chmod(claude_cred(f.home), 0o644)
    r = U.read_one('Claude', U.read_claude, f.host)
    assert 'chmod 600' in r['error'] and not f.calls


def test_claude_http_failure_is_an_error_without_the_token(tmp_path):
    f = Fake(tmp_path, {U.CLAUDE_URL: U.UsageError('HTTP 401')})
    claude_cred(f.home)
    r = U.read_one('Claude', U.read_claude, f.host)
    assert r['error'] == 'HTTP 401' and TOKEN not in json.dumps(r)


def test_claude_answer_without_windows_is_an_error(tmp_path):
    f = Fake(tmp_path, {U.CLAUDE_URL: {'five_hour': None}})
    claude_cred(f.home)
    assert U.read_one('Claude', U.read_claude, f.host)['error'] == 'the answer has no usage window'


# -- Codex -------------------------------------------------------------------------------------

def test_codex_reads_wham_usage_with_the_account_header(tmp_path):
    f = Fake(tmp_path, {U.CODEX_URL: CODEX_ANSWER})
    write_cred(f.home, '.codex/auth.json', {'tokens': {'access_token': TOKEN, 'account_id': 'acct-1'}})
    r = U.read_one('Codex', U.read_codex, f.host)
    assert (r['plan'], r['used'], r['unit'], r['window']) == ('pro', 92, '%', '5-hour')
    assert r['resets_at'] == U.iso(NOW + 3600)
    assert [w['window'] for w in r['windows']] == ['5-hour', '7-day']
    assert f.calls[0][1]['ChatGPT-Account-Id'] == 'acct-1'


def test_codex_weekly_only_labels_the_window_by_its_duration(tmp_path):
    # #1076: the account reports one window, in the primary slot; the other one is null
    one = {'plan_type': 'prolite', 'rate_limit': {
        'primary_window': {'used_percent': 6, 'limit_window_seconds': 604800, 'reset_at': NOW + 86400},
        'secondary_window': None}}
    f = Fake(tmp_path, {U.CODEX_URL: one})
    write_cred(f.home, '.codex/auth.json', {'tokens': {'access_token': TOKEN}})
    r = U.read_one('Codex', U.read_codex, f.host)
    assert (r['plan'], r['used'], r['window'], r['error']) == ('prolite', 6, '7-day', None)
    assert r['windows'] == [{'window': '7-day', 'used': 6, 'resets_at': U.iso(NOW + 86400)}]
    assert TOKEN not in json.dumps(r)


def test_codex_api_key_login_has_no_source(tmp_path):
    f = Fake(tmp_path, {U.CODEX_URL: CODEX_ANSWER})
    write_cred(f.home, '.codex/auth.json', {'OPENAI_API_KEY': 'sk-x', 'tokens': None})
    assert U.read_one('Codex', U.read_codex, f.host)['error'] == U.NO_SOURCE
    assert not f.calls


def test_codex_near_limit_shows_the_weekly_window_when_it_is_fuller(tmp_path):
    near = {'plan_type': 'plus', 'rate_limit': {
        'primary_window': {'used_percent': 40, 'limit_window_seconds': 18000, 'reset_at': NOW + 600},
        'secondary_window': {'used_percent': 99.46, 'limit_window_seconds': 604800, 'reset_at': NOW + 2 * 86400}}}
    f = Fake(tmp_path, {U.CODEX_URL: near})
    write_cred(f.home, '.codex/auth.json', {'tokens': {'access_token': TOKEN}})
    r = U.read_one('Codex', U.read_codex, f.host)
    assert (r['plan'], r['used'], r['limit'], r['window'], r['error']) == ('plus', 99.5, 100, '7-day', None)
    assert r['resets_at'] == U.iso(NOW + 2 * 86400)
    assert 'ChatGPT-Account-Id' not in f.calls[0][1]


def test_codex_without_a_login_file_has_no_source(tmp_path):
    f = Fake(tmp_path, {U.CODEX_URL: CODEX_ANSWER})
    r = U.read_one('Codex', U.read_codex, f.host)
    assert r['error'] == U.NO_SOURCE and r['used'] is None and not f.calls


@pytest.mark.parametrize('answer, error', [
    (U.UsageError('HTTP 401'), 'HTTP 401'),
    (U.UsageError('fetch failed: timeout'), 'fetch failed: timeout'),
    (['not', 'an', 'object'], 'the answer is not an object'),
    ({'plan_type': 'pro', 'rate_limit': None}, 'the answer has no usage window'),
    ({'plan_type': 'pro', 'rate_limit': {'primary_window': {'used_percent': None}}}, 'the answer has no usage window'),
])
def test_codex_error_shapes_are_honest_errors_without_the_token(tmp_path, answer, error):
    f = Fake(tmp_path, {U.CODEX_URL: answer})
    write_cred(f.home, '.codex/auth.json', {'tokens': {'access_token': TOKEN, 'account_id': 'acct-1'}})
    r = U.read_one('Codex', U.read_codex, f.host)
    assert r['error'] == error and r['used'] is None and r['resets_at'] is None
    assert TOKEN not in json.dumps(r)


def test_codex_login_file_others_can_read_is_refused(tmp_path):
    f = Fake(tmp_path, {U.CODEX_URL: CODEX_ANSWER})
    write_cred(f.home, '.codex/auth.json', {'tokens': {'access_token': TOKEN}}, mode=0o640)
    r = U.read_one('Codex', U.read_codex, f.host)
    assert 'chmod 600' in r['error'] and not f.calls


# -- Muse --------------------------------------------------------------------------------------

def test_muse_reads_its_own_usage_command(tmp_path):
    f = Fake(tmp_path, muse=(0, json.dumps(MUSE_ANSWER)))
    r = U.read_one('Muse', U.read_muse, f.host)
    assert f.ran == [['/usr/bin/muse', 'usage', '--json']]
    assert (r['plan'], r['used'], r['window']) == ('muse-pro', 55, '7-day')
    assert r['resets_at'] == U.iso(NOW + 5 * 86400)
    assert [w['window'] for w in r['windows']] == ['5-hour', '7-day']


def test_muse_with_no_allowance_says_why(tmp_path):
    f = Fake(tmp_path, muse=(0, json.dumps(MUSE_EMPTY)))
    r = U.read_one('Muse', U.read_muse, f.host)
    assert r['error'] == 'no usage data (server_sent_no_usage)' and r['used'] is None


def muse_answer(window_pct, weekly_pct):
    a = json.loads(json.dumps(MUSE_ANSWER))
    a['allowance']['window']['usedPercent'] = window_pct
    a['allowance']['weekly']['usedPercent'] = weekly_pct
    return a


def test_muse_near_limit_shows_the_window_nearest_its_limit(tmp_path):
    f = Fake(tmp_path, muse=(0, json.dumps(muse_answer(97, 40))))
    r = U.read_one('Muse', U.read_muse, f.host)
    assert r['error'] is None
    assert (r['used'], r['limit'], r['unit'], r['window']) == (97, 100, '%', '5-hour')
    assert r['resets_at'] == U.iso(NOW + 7200)


def test_muse_over_quota_percent_is_kept_verbatim(tmp_path):
    # The Muse schema says usedPercent may pass 100; the row must not clip it.
    r = U.read_one('Muse', U.read_muse, Fake(tmp_path, muse=(0, json.dumps(muse_answer(20, 104)))).host)
    assert (r['used'], r['window'], r['error']) == (104, '7-day', None)


@pytest.mark.parametrize('out, error', [
    ({'allowance': None, 'schemaVersion': 1}, 'no usage data (no allowance)'),
    ({'allowance': None, 'reason': {'x': 1}}, 'no usage data (no allowance)'),
    ([1, 2], 'no usage data (no allowance)'),
    ('text', 'no usage data (no allowance)'),
    (None, 'no usage data (no allowance)'),
    ({'allowance': {'tier': 'muse-pro', 'observedAtMs': 1}}, 'the answer has no usage window'),
    ({'allowance': {'tier': 'muse-pro', 'window': {'usedPercent': 'x'}}}, 'the answer has no usage window'),
])
def test_muse_odd_answers_are_honest_errors(tmp_path, out, error):
    r = U.read_one('Muse', U.read_muse, Fake(tmp_path, muse=(0, json.dumps(out))).host)
    assert r['error'] == error
    assert (r['used'], r['limit'], r['resets_at']) == (None, None, None)


def test_muse_failure_and_bad_output_are_errors(tmp_path):
    assert U.read_one('Muse', U.read_muse, Fake(tmp_path, muse=(3, '')).host)['error'] == \
        'muse usage --json exited 3'
    assert U.read_one('Muse', U.read_muse, Fake(tmp_path, muse=(0, 'hello')).host)['error'] == \
        'muse usage --json did not print JSON'


def test_muse_found_in_local_bin_when_not_on_path(tmp_path):
    f = Fake(tmp_path, muse=(0, json.dumps(MUSE_ANSWER)), which=False)
    exe = f.home / '.local/bin/muse'
    exe.parent.mkdir(parents=True)
    exe.write_text('')
    U.read_one('Muse', U.read_muse, f.host)
    assert f.ran == [[str(exe), 'usage', '--json']]


def log_line(event, at, run='r1', stream='s1', **payload):
    return json.dumps({'stream': {'kind': 'session', 'id': stream}, 'recorded_at': int(at * 1e6),
                       'payload': dict({'kind': 'run', 'run_id': run, 'event': event}, **payload)}) + '\n'


def attribution(uid, at, inp, cached, out, owner=None, family='provider', **kw):
    return log_line({'kind': 'goal_usage_attribution', 'record': {
        'usage_id': uid, 'usage_family': family,
        'owner': {'owner_id': owner or 'main-root', 'owner_type': 'reminder_child' if owner else 'main_root'},
        'quantity': {'unit': 'tokens', 'input_tokens': inp, 'cached_tokens': cached, 'output_tokens': out}}}, at, **kw)


def completed(model, at, inp, cached, out, **kw):
    return log_line({'kind': 'model_completed', 'model': model, 'usage': {
        'input_tokens': inp, 'cached_tokens': cached, 'output_tokens': out}}, at, **kw)


def review(rid, at, inp, cached, out, model='muse-spark'):
    return log_line({'kind': 'automated_review_completed', 'review_id': rid, 'model': {'model_id': model},
                     'assessment': {'rationale': 'PROMPT-TEXT'}, 'usage': {
                         'input_tokens': inp, 'cached_input_tokens': cached, 'output_tokens': out}}, at, kind='approval')


def call(uid, at, inp, cached, out, model='muse-wonder', **kw):
    """One model call as Muse logs it: two events with the same numbers."""
    return attribution(uid, at, inp, cached, out, **kw) + completed(model, at, inp, cached, out, **kw)


def muse_log(home, text, rel='2027/01/15/s1/session.jsonl', mode='w'):
    p = home / ML.ROOT / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, mode) as f:
        f.write(text)
    return p


def counts(t):
    return {w['window']: (w['input'], w['cached'], w['output'], w['total']) for w in t['windows']}


def muse_row(f, out=MUSE_EMPTY):
    f.muse = (0, json.dumps(out))
    return U.read_one('Muse', U.read_muse, f.host)


def scan(f, state=None):
    return ML.totals(f.home / ML.ROOT, state, lambda: NOW)


def test_muse_with_no_allowance_has_the_local_token_counts(tmp_path):
    f = Fake(tmp_path)
    muse_log(f.home, call('u1', NOW - 20 * 86400, 1000, 900, 10) + call('u2', NOW - 2 * 86400, 200, 100, 20, model='muse-spark')
             + call('u3', NOW - 3600, 30, 0, 3))
    r = muse_row(f)
    assert (r['error'], r['used'], r['limit']) == ('no usage data (server_sent_no_usage)', None, None)   # no percentage
    assert counts(r['tokens']) == {'5-hour': (30, 0, 3, 33), '7-day': (230, 100, 23, 253),
                                   '30-day': (1230, 1000, 33, 1263)}
    assert [(m['model'], m['total']) for m in r['tokens']['windows'][1]['models']] == [('muse-spark', 220), ('muse-wonder', 33)]
    assert r['tokens']['last_activity_at'] == U.iso(NOW - 3600)
    assert U._line(r).startswith('Muse: local tokens 33 / 5-hour, 253 / 7-day')


def test_muse_allowance_stays_the_number_when_the_logs_cannot_be_read(tmp_path):
    r = muse_row(Fake(tmp_path), MUSE_ANSWER)           # no session log directory
    assert (r['used'], r['error']) == (55, None) and 'tokens' not in r
    assert 'FileNotFoundError' in r['tokens_error']


def test_muse_without_the_cli_reads_no_log(tmp_path):
    f = Fake(tmp_path)
    muse_log(f.home, call('u1', NOW - 60, 1, 0, 1))
    r = U.read_one('Muse', U.read_muse, f.host)
    assert r['error'] == U.NO_SOURCE and 'tokens' not in r


def test_muse_counts_each_call_once_over_the_overlapping_events(tmp_path):
    f = Fake(tmp_path)
    t = NOW - 60
    main = (call('u1', t, 100, 50, 5) + attribution('u2', t, 0, 0, 0, family='tool')
            + attribution('u3', t, 40, 0, 4, family='compaction') + review('v1', t, 7, 1, 2)
            + attribution('p1', t, 20, 0, 2, owner='child1')      # child1 has its own log
            + attribution('p2', t, 11, 0, 1, owner='child2'))     # child2 has none
    muse_log(f.home, main)
    muse_log(f.home, call('c1', t, 20, 0, 2, owner='child1', stream='child1'), '2027/01/15/s1/subagent/child1/session.jsonl')
    muse_log(f.home, call('x1', t, 7, 1, 2), '2027/01/15/s1/approval-review/v1.jsonl')   # the log of review v1
    muse_log(f.home, main, '2027/01/15/s2/session.jsonl')         # a copy repeats the records
    tok = scan(f)
    assert counts(tok)['5-hour'] == (100 + 40 + 7 + 20 + 11, 51, 5 + 4 + 2 + 2 + 1, 178 + 14)
    models = {m['model']: m['input'] for m in tok['windows'][0]['models']}
    assert models == {'muse-wonder': 120, 'muse-spark': 7, None: 51}


def test_muse_window_edges_and_future_records(tmp_path):
    f = Fake(tmp_path)
    muse_log(f.home, ''.join(call(f'u{i}', NOW - age, 10 ** i, 0, 0) for i, age in enumerate(
        (5 * 3600 - 1, 5 * 3600, 7 * 86400 - 1, 7 * 86400, 30 * 86400 - 1, 30 * 86400, -3600))))
    assert {k: v[0] for k, v in counts(scan(f)).items()} == {'5-hour': 1, '7-day': 111, '30-day': 11111}


def test_muse_no_activity_is_zero_tokens(tmp_path):
    f = Fake(tmp_path)
    (f.home / ML.ROOT).mkdir(parents=True)
    tok = scan(f)
    assert set(counts(tok).values()) == {(0, 0, 0, 0)} and tok['last_activity_at'] is None
    muse_log(f.home, call('u1', NOW - 90 * 86400, 5, 0, 5))
    tok = scan(f)
    assert set(counts(tok).values()) == {(0, 0, 0, 0)} and tok['last_activity_at'] == U.iso(NOW - 90 * 86400)


def test_muse_malformed_lines_are_skipped_and_counted(tmp_path):
    f = Fake(tmp_path)
    good = call('u1', NOW - 60, 10, 0, 1)
    no_time = attribution('u5', NOW, 9, 0, 9).replace('"recorded_at"', '"other"')
    odd = ''.join(json.dumps(x) + '\n' for x in (['"model_completed"'], {'payload': 'goal_usage_attribution'},
                                                 {'payload': {'event': {'kind': 'goal_usage_attribution', 'record': 3}}}))
    muse_log(f.home, good[:40] + '"goal_usage_attribution" {\n' + no_time + odd + good)
    tok = scan(f)
    assert counts(tok)['5-hour'] == (10, 0, 1, 11) and tok['bad_lines'] >= 2


def test_muse_unreadable_logs_are_unknown_or_marked(tmp_path, monkeypatch):
    f = Fake(tmp_path)
    bad = muse_log(f.home, call('u1', NOW - 60, 10, 0, 1))
    real = open

    def deny(p, *a, **k):
        if str(p) == str(bad):
            raise PermissionError(13, 'denied')
        return real(p, *a, **k)
    monkeypatch.setattr(ML, 'open', deny, raising=False)
    r = muse_row(f)
    assert 'tokens' not in r and r['tokens_error'] == 'cannot read any Muse session log'
    muse_log(f.home, call('u2', NOW - 60, 4, 0, 1), '2027/01/15/s2/session.jsonl')
    tok = muse_row(f)['tokens']
    assert counts(tok)['5-hour'] == (4, 0, 1, 5) and tok['unreadable'] == 1


def test_muse_incremental_reads_equal_a_full_read(tmp_path, monkeypatch):
    f, state = Fake(tmp_path), tmp_path / 'state.json'
    child = '2027/01/15/s1/subagent/child1/session.jsonl'
    a = muse_log(f.home, call('u1', NOW - 60, 100, 0, 1))
    muse_log(f.home, call('u2', NOW - 60, 7, 0, 1), '2027/01/15/s2/session.jsonl')
    opened = []
    real = open
    monkeypatch.setattr(ML, 'open', lambda p, *x, **k: opened.append(str(p)) or real(p, *x, **k), raising=False)

    def check(inputs, logs):
        opened.clear()
        tok = scan(f, state)
        assert opened == [str(f.home / ML.ROOT / x) for x in logs]
        assert tok == scan(f) and counts(tok)['5-hour'][0] == inputs
    s1, s2 = '2027/01/15/s1/session.jsonl', '2027/01/15/s2/session.jsonl'
    check(107, [s1, s2])
    check(107, [])                                      # nothing changed: no log is opened
    line = call('u3', NOW - 50, 1000, 0, 1)
    half = len(attribution('u3', NOW - 50, 1000, 0, 1)) // 2
    muse_log(f.home, line[:half], mode='a')             # Muse is in the middle of a line
    check(107, [s1])
    muse_log(f.home, line[half:] + attribution('p1', NOW - 40, 20, 0, 2, owner='child1'), mode='a')
    check(1127, [s1])
    c = muse_log(f.home, call('c1', NOW - 41, 20, 0, 2, owner='child1', stream='child1'), child)
    check(1127, [child])                                # the child's own log takes over from the parent
    c.unlink()
    check(1127, [])
    a.unlink()
    check(7, [])                                        # a removed log is gone from the counts
    state.write_text('{"version": 0, "files": {"x": 1}}')
    check(7, [s2])                                      # a state of another version: a full read
    state.write_text('{broken')
    check(7, [s2])


def test_muse_a_failed_state_write_keeps_the_counts(tmp_path, monkeypatch):
    f, state = Fake(tmp_path), tmp_path / 'state.json'
    muse_log(f.home, call('u1', NOW - 60, 10, 0, 1))

    def full(*a):
        raise OSError('disk full')
    with monkeypatch.context() as m:
        m.setattr(ML.os, 'replace', full)
        assert counts(scan(f, state))['5-hour'] == (10, 0, 1, 11)
    assert not state.exists() and not list(tmp_path.glob('.state*'))
    scan(f, state)
    assert state.exists()


def test_muse_cache_and_state_hold_no_text_of_a_session(tmp_path):
    f = Fake(tmp_path, muse=(0, json.dumps(MUSE_EMPTY)))
    muse_log(f.home, call('usage-id-1', NOW - 60, 10, 0, 1, model='PROMPT-TEXT with spaces') + review('review-id-1', NOW - 60, 5, 0, 1)
             + log_line({'kind': 'user_message', 'text': 'PROMPT-TEXT'}, NOW - 50))
    f.host.muse_state = tmp_path / ML.STATE_FILE
    c = U.Cache(tmp_path / 'usage.json', host=f.host, min_age=0, readers=(('Muse', U.read_muse),), clock=lambda: NOW)
    rep, _ = c.refresh()
    assert counts(rep['providers'][0]['tokens'])['5-hour'] == (15, 0, 2, 17)
    for p in (c.path, f.host.muse_state):
        text = p.read_text()
        assert not any(x in text for x in ('PROMPT-TEXT', 'usage-id-1', 'review-id-1')), p
        assert p.stat().st_mode & 0o077 == 0


def test_the_cache_gives_its_host_a_muse_state_next_to_it(tmp_path):
    seen = []

    def reader(host):
        seen.append(host.muse_state)
        return U.row('Muse')
    U.Cache(tmp_path / 'usage.json', min_age=0, readers=(('Muse', reader),)).refresh()
    assert seen == [tmp_path / ML.STATE_FILE]


# -- Gemini ------------------------------------------------------------------------------------

def agy_answer(weekly_left=0.9739791750907898, five_left=1, status='SUCCESS', group='Gemini Models',
               five_reset='2027-01-15T08:36:09Z'):
    """The shape of `agy usage --json` on tcode (2026-12-08), with the numbers as arguments."""
    def bucket(i, w, left, reset):
        return {'id': i, 'name': 'Limit Remaining', 'window': w, 'remaining_fraction': left, 'reset_time': reset}
    return json.dumps({
        'conversation_id': '', 'status': status, 'response': 'Gemini Models\tWeekly Limit Remaining\t97%\n',
        'usage': {'input_tokens': 0, 'output_tokens': 0},
        'command': {'name': 'usage', 'data': {'description': 'Within each group ...', 'groups': [
            {'name': group, 'buckets': [bucket('gemini-weekly', 'weekly', weekly_left, '2027-01-19T03:08:10Z'),
                                        bucket('gemini-5h', '5h', five_left, five_reset)]},
            {'name': 'Claude and GPT models', 'buckets': [
                bucket('3p-weekly', 'weekly', 0.01, '2027-01-19T00:00:00Z'),
                bucket('3p-5h', '5h', 1, '1970-01-01T00:00:00Z')]}]}}})


def test_gemini_reads_agy_usage_and_shows_the_gemini_group(tmp_path):
    f = Fake(tmp_path, agy=(0, agy_answer()))
    r = U.read_one('Gemini', U.read_gemini, f.host)
    assert f.ran == [['/usr/bin/agy', 'usage', '--json']]
    assert r['error'] is None
    # the weekly bucket is nearest to its limit; the 99%-used Claude/GPT group is not Gemini
    assert (r['used'], r['limit'], r['unit'], r['window']) == (2.6, 100, '%', '7-day')
    assert r['resets_at'] == '2027-01-19T03:08:10Z'
    assert r['source'] == 'agy usage --json' and r['plan'] is None
    assert [(w['window'], w['used']) for w in r['windows']] == [('7-day', pytest.approx(2.602, abs=1e-3)),
                                                                ('5-hour', 0)]


def test_gemini_near_the_limit_shows_the_fullest_window(tmp_path):
    f = Fake(tmp_path, agy=(0, agy_answer(weekly_left=0.5, five_left=0.03)))
    r = U.read_one('Gemini', U.read_gemini, f.host)
    assert (r['used'], r['window'], r['resets_at']) == (97.0, '5-hour', '2027-01-15T08:36:09Z')
    f = Fake(tmp_path, agy=(0, agy_answer(weekly_left=0, five_left=0.5)))
    assert U.read_one('Gemini', U.read_gemini, f.host)['used'] == 100


def test_gemini_bucket_never_used_has_no_reset_time(tmp_path):
    f = Fake(tmp_path, agy=(0, agy_answer(weekly_left=1, five_left=0.9, five_reset='1970-01-01T00:00:00Z')))
    r = U.read_one('Gemini', U.read_gemini, f.host)
    assert (r['window'], r['resets_at']) == ('5-hour', None)


@pytest.mark.parametrize('answer, error', [
    ((4, ''), 'agy usage --json exited 4'),
    ((0, 'Please sign in'), 'agy usage --json did not print JSON'),
    ((0, '[]'), 'agy usage --json did not print an object'),
    ((0, agy_answer(status='UNAUTHENTICATED')), 'agy usage status UNAUTHENTICATED'),
    ((0, agy_answer(status='bad token sk-ant-xyz')), 'agy usage status not SUCCESS'),
    ((0, agy_answer(group='Other Models')), 'agy usage has no Gemini Models group'),
    ((0, agy_answer(weekly_left=None, five_left='x')), 'the answer has no usage window'),
    ((0, json.dumps({'status': 'SUCCESS'})), 'agy usage has no Gemini Models group'),
])
def test_gemini_failure_and_bad_output_are_errors(tmp_path, answer, error):
    r = U.read_one('Gemini', U.read_gemini, Fake(tmp_path, agy=answer).host)
    assert r['error'] == error
    assert r['used'] is None and r['resets_at'] is None


def test_gemini_without_agy_has_no_source(tmp_path):
    f = Fake(tmp_path)
    assert U.read_one('Gemini', U.read_gemini, f.host)['error'] == U.NO_SOURCE
    assert not f.ran


def test_agy_found_in_local_bin_when_not_on_path(tmp_path):
    f = Fake(tmp_path, agy=(0, agy_answer()), which=False)
    exe = f.home / '.local/bin/agy'
    exe.parent.mkdir(parents=True)
    exe.write_text('')
    r = U.read_one('Gemini', U.read_gemini, f.host)
    assert f.ran == [[str(exe), 'usage', '--json']] and r['error'] is None


# -- cache and debounce ------------------------------------------------------------------------

class Counted:
    """Readers that count fetches; each fetch can be slowed down."""

    def __init__(self, delay=0.0):
        self.n, self.delay, self.lock = 0, delay, threading.Lock()

    def readers(self):
        def r(host):
            with self.lock:
                self.n += 1
            time.sleep(self.delay)
            return U.row('Claude', used=1, limit=100, unit='%')
        return (('Claude', r),)


def make_cache(tmp_path, counted, clock, min_age=180):
    return U.Cache(path=tmp_path / 'state' / 'usage.json', host=Fake(tmp_path).host, min_age=min_age,
                   readers=counted.readers(), clock=clock)


def test_refresh_is_a_noop_while_the_cache_is_young(tmp_path):
    c, t = Counted(), [NOW]
    cache = make_cache(tmp_path, c, lambda: t[0])
    rep, did = cache.refresh()
    assert did and c.n == 1
    assert oct(os.stat(cache.path).st_mode & 0o777) == '0o600'
    t[0] = NOW + 179
    rep2, did2 = cache.refresh()
    assert not did2 and c.n == 1 and rep2 == rep
    assert cache.public(rep2)['next_refresh_at'] == U.iso(NOW + 180)
    t[0] = NOW + 180
    assert cache.refresh()[1] and c.n == 2
    t[0] = NOW + 181
    assert cache.refresh(force=True)[1] and c.n == 3


def test_two_refreshes_at_once_fetch_once(tmp_path):
    c = Counted(delay=0.2)
    cache = make_cache(tmp_path, c, time.time)
    out = []
    ths = [threading.Thread(target=lambda: out.append(cache.refresh()[1])) for _ in range(2)]
    for th in ths:
        th.start()
    for th in ths:
        th.join()
    assert c.n == 1 and sorted(out) == [False, True]


def test_a_failed_write_records_no_fetch_and_the_next_refresh_fetches(tmp_path, monkeypatch):
    c, t = Counted(), [NOW]
    cache = make_cache(tmp_path, c, lambda: t[0])
    real = os.replace

    def broken(a, b):
        raise OSError('disk full')
    monkeypatch.setattr(U.os, 'replace', broken)
    with pytest.raises(OSError):
        cache.refresh()
    assert cache.read() is None and not list(cache.path.parent.glob('.usage.json.*'))
    monkeypatch.setattr(U.os, 'replace', real)
    t[0] = NOW + 1
    assert cache.refresh()[1] and c.n == 2


def test_min_age_from_the_environment():
    assert U.min_age_s({}) == 180
    assert U.min_age_s({'SWARM_USAGE_MIN_AGE_MIN': '10'}) == 600
    for bad in ('x', '-1'):
        with pytest.raises(ValueError):
            U.min_age_s({'SWARM_USAGE_MIN_AGE_MIN': bad})


# -- API ---------------------------------------------------------------------------------------

def api(tmp_path, cache):
    auth = S.AuthConfig(proxy_secret=SECRET, read_only=True,
                        store_factory=lambda: A.AuthStore(tmp_path / 'auth.db'))
    return S.Api(S.Sources(usage=cache), auth)


def test_api_serves_the_cache_and_a_debounced_refresh(tmp_path):
    c, t = Counted(), [NOW]
    a = api(tmp_path, make_cache(tmp_path, c, lambda: t[0]))
    st, h, obj = a.handle('GET', '/api/usage', HUMAN)
    assert st == 200 and obj == {'providers': [], 'fetched_at': None, 'next_refresh_at': None}
    # a refresh is not a human action: the read-only site may run it, with no JSON body
    st, h, obj = a.handle('POST', '/api/usage/refresh', HUMAN)
    assert st == 200 and obj['refreshed'] and c.n == 1
    assert obj['next_refresh_at'] == U.iso(NOW + 180)
    st, h, obj = a.handle('POST', '/api/usage/refresh', HUMAN)
    assert st == 200 and not obj['refreshed'] and c.n == 1
    st, h, obj = a.handle('GET', '/api/usage', HUMAN)
    assert [r['provider'] for r in obj['providers']] == ['Claude'] and obj['fetched_at'] == U.iso(NOW)


def test_api_usage_needs_the_site_login_and_the_same_origin(tmp_path):
    c = Counted()
    a = api(tmp_path, make_cache(tmp_path, c, lambda: NOW))
    assert a.handle('GET', '/api/usage', {})[0] == 401
    assert a.handle('POST', '/api/usage/refresh', {})[0] == 401
    cross = dict(HUMAN, Origin='https://evil.example', Host='swarm.example')
    assert a.handle('POST', '/api/usage/refresh', cross)[0] == 403
    assert c.n == 0
    same = dict(HUMAN, Origin='https://swarm.example', Host='swarm.example')
    assert a.handle('POST', '/api/usage/refresh', same)[0] == 200 and c.n == 1
