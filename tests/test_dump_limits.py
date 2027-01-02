"""tangentswarm #659: web/server/dump_limits.py shows only the accounts that are configured.

An unset optional account is left out of "accounts". A configured account whose check fails
stays in, as "unknown" with the reason. No network: every command path is a missing file or a
fake `run`, the Claude credentials file is missing or has no token, and HOME and PATH are
temp dirs."""
import importlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tangentswarm import usage as U

WEB_SERVER = Path(__file__).resolve().parents[1] / 'web' / 'server'
NOW = 1_800_000_000.0
GROK = {'provider': 'grok', 'used': 37.5, 'limit': 100, 'unit': '%', 'resets_at': U.iso(NOW + 3600)}
REAL_CACHE = U.Cache
AGY_OUT = 'Gemini Models\tWeekly Limit Remaining\t80%\t2027-01-01T00:00:00Z\n'


@pytest.fixture
def load(monkeypatch, tmp_path):
    """load(web_toml) -> the dump_limits module, read again with that [web] table."""
    home = tmp_path / 'h659'
    home.mkdir()
    empty_bin = tmp_path / 'bin'
    empty_bin.mkdir()
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('PATH', str(empty_bin))          # no gh, agy or codex on PATH
    monkeypatch.setenv('TANGENTSWARM_STATE_DIR', str(tmp_path / 'state'))
    monkeypatch.setenv('TANGENTSWARM_CONFIG_DIR', str(tmp_path / 'cfgdir'))
    monkeypatch.setenv('TANGENTSWARM_USAGE_PUSH_KEY_FILE', str(tmp_path / 'no-push-key'))
    monkeypatch.setenv('SWARM_GQL_LOG', str(tmp_path / 'gql.log'))
    monkeypatch.syspath_prepend(str(WEB_SERVER))

    def _load(web=''):
        cfg = tmp_path / 'config.toml'
        cfg.write_text('[project]\nnumber = 4\n' + ('[web]\n' + web if web else ''))
        monkeypatch.setenv('TANGENTSWARM_CONFIG', str(cfg))
        import webconfig
        importlib.reload(webconfig)
        import dump_limits as dl
        dl = importlib.reload(dl)
        monkeypatch.setattr(dl.usage, 'Cache', cache)
        return dl
    return _load


def cache():
    """The usage cache in the temp state dir (dump_limits reads it through usage.Cache())."""
    return REAL_CACHE(min_age=180, readers=(), clock=lambda: NOW)


def shorts(accts):
    return [a['short'] for a in accts]


def missing(tmp_path, name):
    return str(tmp_path / 'missing' / name)


def test_nothing_configured_gives_no_accounts(load):
    dl = load()
    assert dl.bar_accounts() == []


def test_unconfigured_optional_accounts_are_left_out(load, tmp_path):
    # only Claude, GitHub and agy are set: the strip has three bars, no placeholders
    creds = tmp_path / 'creds.json'
    creds.write_text(json.dumps({'claudeAiOauth': {}}))      # no token: no network call
    dl = load(f'claude_credentials = "{creds}"\ngh = "{missing(tmp_path, "gh")}"\n'
              f'agy = "{missing(tmp_path, "agy")}"\n')
    accts = dl.bar_accounts()
    assert shorts(accts) == ['Claude', 'Gemini', 'GitHub']
    for a in ('Grok', 'Muse', 'minbot', 'Codex', 'Talk'):
        assert a not in shorts(accts)


def test_configured_accounts_that_fail_stay_unknown_with_the_reason(load, tmp_path):
    dl = load(f'claude_credentials = "{missing(tmp_path, "creds.json")}"\n'
              f'gh = "{missing(tmp_path, "gh")}"\nagy = "{missing(tmp_path, "agy")}"\n'
              f'codex = "{missing(tmp_path, "codex")}"\ntalk_key = "{missing(tmp_path, "talk.key")}"\n'
              f'sudo = "{missing(tmp_path, "sudo")}"\nminbot = "{missing(tmp_path, "minbot")}"\n'
              'minbot_user = "minbot"\n')
    accts = {a['short']: a for a in dl.bar_accounts()}
    assert list(accts) == ['Claude', 'Codex', 'Gemini', 'GitHub', 'minbot', 'Talk']
    for a in accts.values():
        assert a['status'] == 'unknown' and a['reason'], a
    assert 'credentials' in accts['Claude']['reason']
    assert 'agy usage' in accts['Gemini']['reason']
    assert 'gh api rate_limit failed' in accts['GitHub']['reason']
    assert 'not found' in accts['Talk']['reason']


def test_an_expired_claude_token_stays_unknown(load, tmp_path):
    creds = tmp_path / 'creds.json'
    creds.write_text(json.dumps({'claudeAiOauth': {'accessToken': 'x', 'expiresAt': 1000}}))
    dl = load(f'claude_credentials = "{creds}"\n')
    (a,) = dl.bar_accounts()
    assert (a['short'], a['status']) == ('Claude', 'unknown') and 'expired' in a['reason']


def test_configured_accounts_that_work_are_ok(load, tmp_path, monkeypatch):
    dl = load(f'agy = "{missing(tmp_path, "agy")}"\ngh = "{missing(tmp_path, "gh")}"\n')
    gh_out = json.dumps({'resources': {'core': {'remaining': 4000, 'limit': 5000, 'reset': NOW},
                                       'graphql': {'remaining': 500, 'limit': 5000, 'reset': NOW}}})
    calls = []

    def run(cmd, timeout=20):
        calls.append(cmd[0])
        return (0, AGY_OUT, '') if cmd[0] == dl.AGY else (0, gh_out, '')
    monkeypatch.setattr(dl, 'run', run)
    accts = {a['short']: a for a in dl.bar_accounts()}
    assert list(accts) == ['Gemini', 'GitHub']
    assert accts['Gemini']['status'] == 'ok' and accts['Gemini']['windows'][0]['remaining'] == 80.0
    assert accts['GitHub']['status'] == 'ok' and len(accts['GitHub']['windows']) == 2
    assert sorted(calls) == sorted([dl.AGY, dl.GH])          # no check runs for a hidden account


def test_claude_default_file_and_gh_on_path_count_as_configured(load, tmp_path):
    home = tmp_path / 'h659'
    (home / '.claude').mkdir()
    (home / '.claude' / '.credentials.json').write_text(json.dumps({'claudeAiOauth': {}}))
    gh = tmp_path / 'bin' / 'gh'
    gh.write_text('#!/bin/sh\nexit 1\n')
    gh.chmod(0o755)
    dl = load()
    accts = {a['short']: a for a in dl.bar_accounts()}
    assert list(accts) == ['Claude', 'GitHub']
    assert accts['GitHub']['status'] == 'unknown'


def test_grok_shows_after_a_push_and_with_a_push_key(load, tmp_path, monkeypatch):
    dl = load()
    assert dl.bar_accounts() == []
    key = tmp_path / 'push-key'
    key.write_text('k' * 40)
    monkeypatch.setenv('TANGENTSWARM_USAGE_PUSH_KEY_FILE', str(key))
    (a,) = dl.bar_accounts()
    assert (a['short'], a['status']) == ('Grok', 'unknown') and 'push' in a['reason']
    key.unlink()
    cache().push(U.parse_push(GROK, NOW))
    (a,) = dl.bar_accounts()
    assert (a['short'], a['status']) == ('Grok', 'ok')


def test_muse_shows_with_a_source_and_not_with_no_source(load):
    dl = load()
    c = cache()
    c.path.parent.mkdir(parents=True)
    c._write({'providers': [U.row('Muse', error=U.NO_SOURCE)], 'fetched_ts': NOW})
    assert dl.bar_accounts() == []
    c._write({'providers': [U.row('Muse', error='no usage data (server_sent_no_usage)')], 'fetched_ts': NOW})
    (a,) = dl.bar_accounts()
    assert (a['short'], a['status']) == ('Muse', 'unknown') and 'server_sent_no_usage' in a['reason']


def test_an_unreadable_usage_cache_shows_grok_and_muse_unknown(load, monkeypatch):
    dl = load()

    def boom():
        raise RuntimeError('bad cache')
    monkeypatch.setattr(dl, 'usage_rows', boom)
    accts = dl.bar_accounts()
    assert shorts(accts) == ['Grok', 'Muse']
    assert all(a['status'] == 'unknown' and 'RuntimeError' in a['reason'] for a in accts)


def _broken(path, how):
    path.parent.mkdir(parents=True, exist_ok=True)
    if how == 'not json':
        path.write_text('{not json')
    elif how == 'wrong shape':
        path.write_text('[1, 2]')
    elif how == 'unreadable':
        path.mkdir()                                   # read_text() gives IsADirectoryError (an OSError)


@pytest.mark.parametrize('which', ['usage.json', 'usage-pushed.json'])
@pytest.mark.parametrize('how', ['not json', 'wrong shape', 'unreadable'])
def test_a_broken_real_cache_file_keeps_grok_and_muse_shown_as_unknown(load, which, how):
    # Codex on #660: usage.Cache.read() gives None for a broken file, as for no file. A Muse
    # row that was there must not vanish when the cache file breaks; it shows the error.
    dl = load()
    c = cache()
    c.path.parent.mkdir(parents=True)
    c._write({'providers': [U.row('Muse', error='no usage data (x)')], 'fetched_ts': NOW})
    assert shorts(dl.bar_accounts()) == ['Muse']
    p = c.path if which == 'usage.json' else c.pushed_path
    if p.exists():
        p.unlink()
    _broken(p, how)
    accts = dl.bar_accounts()
    assert shorts(accts) == ['Grok', 'Muse']
    assert all(a['status'] == 'unknown' and which in a['reason'] for a in accts), accts


def test_missing_cache_files_are_not_an_error(load):
    dl = load()
    assert not cache().path.exists() and not cache().pushed_path.exists()
    assert dl.read_usage_rows() == ({}, None)


def test_web_accounts_turns_an_account_on_or_off(load, tmp_path):
    dl = load(f'talk_key = "{missing(tmp_path, "talk.key")}"\n'
              f'codex = "{missing(tmp_path, "codex")}"\n'
              'accounts = { talk = false, minbot = true }\n')
    accts = {a['short']: a for a in dl.bar_accounts()}
    assert list(accts) == ['Codex', 'minbot']
    assert accts['minbot']['status'] == 'unknown' and accts['minbot']['reason'] == 'not configured'


@pytest.mark.parametrize('table, err', [
    ('accounts = { gemeni = true }', 'unknown key'),
    ('accounts = { codex = "yes" }', 'true or false'),
    ('accounts = ["codex"]', 'table'),
])
def test_a_bad_web_accounts_table_is_an_error(load, table, err):
    dl = load(table + '\n')
    with pytest.raises(ValueError, match=err):
        dl.bar_accounts()


def test_a_used_up_counter_that_rate_limit_hides_is_shown(load, tmp_path, monkeypatch):
    """tangentswarm #903: `gh api rate_limit` shows the healthy counter; gql.log shows the other one."""
    dl = load(f'gh = "{missing(tmp_path, "gh")}"\n')
    now = int(dl.time.time())
    iso = lambda t: dl.datetime.fromtimestamp(t, dl.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')  # noqa: E731
    row = lambda left, reset, who: '\t'.join([iso(now), 'swarm-web', 'boards', '1', str(left), iso(reset), '1', '', who])  # noqa: E731
    (tmp_path / 'gql.log').write_text('\n'.join([
        row(0, now + 300, 'user'), row(3950, now + 2700, 'user'), row(0, now - 60, 'user'), row(70, now + 900, 'minbot')]) + '\n')
    out = json.dumps({'resources': {'core': {'remaining': 4000, 'limit': 5000, 'reset': now + 60},
                                    'graphql': {'remaining': 3942, 'limit': 5000, 'reset': now + 2700}}})
    monkeypatch.setattr(dl.gqlmeter, 'LOG', tmp_path / 'gql.log')
    monkeypatch.setattr(dl, 'GQL_LOG', str(tmp_path / 'gql.log'))
    monkeypatch.setattr(dl, 'run', lambda cmd, timeout=20: (0, out, ''))
    (a,) = dl.bar_accounts()
    gql = [(w['remaining'], w['limit'], w['reset_at'], w['blocked']) for w in a['windows'] if w['key'] == 'graphql']
    assert gql == [(3942, 5000, now + 2700, False), (0, 5000, now + 300, True)] and a['blocked'] is True
    assert list(dl.gql_log_buckets()) == [iso(now + 900)]  # the minbot fallback skips the gh login's lines


# -- Codex (tangentswarm #1076): the windows of its swarm-usage row ----------------------------

def codex_row(*windows, **kw):
    """A Codex row as usage.read_codex writes it, from (label, used, resets_at epoch) windows."""
    r = U._pick('Codex', 'prolite', 'chatgpt.com/backend-api/wham/usage',
                [(lb, used, U.iso(reset)) for lb, used, reset in windows])
    return dict(r, fetched_at=U.iso(NOW - 600), **kw)


@pytest.fixture
def codex(load, tmp_path, monkeypatch):
    """codex(row) -> (the Codex account of the strip, every account); None writes no cache file."""
    def _codex(row, web=''):
        dl = load(f'codex = "{missing(tmp_path, "codex")}"\n' + web)
        monkeypatch.setattr(dl, 'time', SimpleNamespace(time=lambda: NOW))
        monkeypatch.setattr(dl, 'run', lambda *a, **k: pytest.fail('the page runs no Codex command'))
        if row is not None:
            c = cache()
            c.path.parent.mkdir(parents=True, exist_ok=True)
            c._write({'providers': [row], 'fetched_ts': NOW})
        accts = dl.bar_accounts()
        return next((a for a in accts if a['short'] == 'Codex'), None), accts
    return _codex


def wins(a):
    return [(w['label'], w['remaining'], w['reset_at'], w['blocked']) for w in a['windows']]


def test_codex_shows_every_window_with_its_reset_the_plan_and_the_read_time(codex):
    a, _ = codex(codex_row(('5-hour', 92, NOW + 3600), ('7-day', 30, NOW + 86400)))
    assert (a['status'], a['plan'], a['as_of'], a['blocked']) == ('ok', 'prolite', NOW - 600, False)
    assert wins(a) == [('5-hour', 8, NOW + 3600, False), ('weekly', 70, NOW + 86400, False)]
    assert 'wham/usage' in a['source'] and 'reason' not in a


def test_codex_weekly_only_invents_no_other_window(codex):
    a, _ = codex(codex_row(('7-day', 6, NOW + 86400)))
    assert wins(a) == [('weekly', 94, NOW + 86400, False)]


def test_codex_at_its_limit_is_blocked(codex):
    a, _ = codex(codex_row(('5-hour', 100, NOW + 60), ('7-day', 30, NOW + 86400)))
    assert a['blocked'] is True


def test_a_codex_row_with_no_window_list_shows_its_one_window(codex):
    r = codex_row(('7-day', 6, NOW + 86400))
    del r['windows']
    assert wins(codex(r)[0]) == [('weekly', 94, NOW + 86400, False)]


def test_an_expired_codex_window_has_no_number_and_the_other_one_stays(codex):
    a, _ = codex(codex_row(('5-hour', 100, NOW), ('7-day', 30, NOW + 86400)))
    assert wins(a) == [('5-hour', None, None, None), ('weekly', 70, NOW + 86400, False)]
    assert (a['status'], a['blocked']) == ('ok', False) and '5-hour window reset' in a['reason']


def test_codex_with_only_expired_windows_is_unknown_until_a_newer_reading(codex):
    a, _ = codex(codex_row(('7-day', 6, NOW - 1)))
    assert a['status'] == 'unknown' and 'weekly window reset' in a['reason'] and a['as_of'] == NOW - 600
    assert all(w['remaining'] is None for w in a['windows'])
    a, _ = codex(codex_row(('7-day', 1, NOW + 7 * 86400)))
    assert a['status'] == 'ok' and wins(a) == [('weekly', 99, NOW + 7 * 86400, False)]


@pytest.mark.parametrize('row, why', [
    (None, 'no swarm-usage row yet'),
    (U.row('Codex', error='HTTP 401', fetched_at=U.iso(NOW)), 'HTTP 401'),
    (U.row('Codex', error=U.NO_SOURCE, fetched_at=U.iso(NOW)), 'no ChatGPT login'),
])
def test_codex_without_a_reading_is_unknown_with_the_reason(codex, row, why):
    a, _ = codex(row)
    assert (a['status'], a['windows']) == ('unknown', []) and why in a['reason']


def test_codex_with_a_broken_cache_file_is_unknown(codex):
    c = cache()
    _broken(c.path, 'not json')
    a, _ = codex(None)
    assert a['status'] == 'unknown' and 'usage.json: not JSON' in a['reason']


def test_codex_stays_hidden_when_it_is_off_or_not_set(codex, load):
    r = codex_row(('7-day', 6, NOW + 86400))
    assert codex(r, 'accounts = { codex = false }\n') == (None, [])
    assert load().bar_accounts() == []                       # a cache row alone does not show it


def test_codex_is_next_to_claude_and_before_grok(codex):
    cache().push(U.parse_push(GROK, NOW))
    _, accts = codex(codex_row(('7-day', 6, NOW + 86400)), 'accounts = { claude = true }\n')
    assert shorts(accts) == ['Claude', 'Codex', 'Grok']
    assert accts[2]['status'] == 'ok'


# -- Muse (tangentswarm #1077): the percentage windows, or the local token counts ---------------

def _tok(total, **kw):
    return dict({'input': total, 'cached': 0, 'output': 0, 'total': total}, **kw)


def muse_tokens(week=0, **kw):
    ws = [_tok(n, window=w, models=[_tok(n, model='muse-wonder')] if n else [])
          for w, n in (('5-hour', 0), ('7-day', week), ('30-day', 900))]
    return dict({'windows': ws, 'logs': 3, 'unreadable': 0, 'bad_lines': 0,
                 'last_activity_at': U.iso(NOW - 86400)}, **kw)


@pytest.fixture
def muse(load, monkeypatch):
    """muse(row) -> the Muse account of the strip at NOW."""
    def _muse(r):
        dl = load()
        monkeypatch.setattr(dl, 'time', SimpleNamespace(time=lambda: NOW))
        c = cache()
        c.path.parent.mkdir(parents=True, exist_ok=True)
        c._write({'providers': [dict(r, fetched_at=U.iso(NOW - 600))], 'fetched_ts': NOW})
        (a,) = dl.bar_accounts()
        return a
    return _muse


def muse_pct(five_reset=NOW + 3600, week_reset=NOW + 86400, **kw):
    return dict(U._pick('Muse', 'muse-pro', 'muse usage --json',
                        [('5-hour', 12, U.iso(five_reset)), ('7-day', 55, U.iso(week_reset))]), **kw)


NO_USAGE = 'no usage data (server_sent_no_usage)'


def test_muse_subscription_data_shows_both_windows_with_resets(muse):
    a = muse(muse_pct(tokens=muse_tokens()))
    assert [(w['label'], w['remaining'], w['reset_at']) for w in a['windows']] == \
        [('5-hour', 88, NOW + 3600), ('7-day', 45, NOW + 86400)]
    assert (a['status'], a['plan'], a['blocked'], a['as_of']) == ('ok', 'muse-pro', False, NOW - 600)
    assert 'reason' not in a


def test_muse_window_that_reset_after_the_reading_has_no_number(muse):
    a = muse(muse_pct(five_reset=NOW - 1))
    assert [w['remaining'] for w in a['windows']] == [None, 45]
    assert a['status'] == 'ok' and '5-hour window reset' in a['reason']
    a = muse(muse_pct(five_reset=NOW - 1, week_reset=NOW))
    assert a['status'] == 'unknown' and a['blocked'] is None


@pytest.mark.parametrize('week', [0, 250])
def test_muse_without_subscription_data_shows_the_token_counts(muse, week):
    a = muse(U.row('Muse', error=NO_USAGE, tokens=muse_tokens(week)))
    assert (a['status'], a['windows'], a['blocked'], a['as_of']) == ('ok', [], None, NOW - 600)
    assert [(w['label'], w['total']) for w in a['tokens']['windows']] == [('5-hour', 0), ('7-day', week), ('30-day', 900)]
    assert a['tokens']['last_activity_at'] == NOW - 86400
    assert 'session logs on this host' in a['source']
    assert 'percentage unavailable' in a['reason'] and 'server_sent_no_usage' in a['reason']


def test_muse_with_unreadable_logs_is_unknown_with_both_reasons(muse):
    a = muse(U.row('Muse', error=NO_USAGE, tokens_error='cannot read any Muse session log'))
    assert a['status'] == 'unknown' and 'tokens' not in a
    assert NO_USAGE in a['reason'] and 'cannot read any Muse session log' in a['reason']


def test_muse_passes_only_known_token_fields_and_survives_a_bad_shape(muse):
    t = muse_tokens(5, secret='PROMPT')
    t['windows'][1].update(secret='PROMPT')
    assert 'PROMPT' not in json.dumps(muse(U.row('Muse', error=NO_USAGE, tokens=t)))
    for bad in ('x', {}, {'windows': []}, {'windows': [{'window': '7-day'}]}, {'windows': [3]}):
        assert muse(U.row('Muse', error=NO_USAGE, tokens=bad))['status'] == 'unknown'
