"""tangentswarm #1008: minbot rotated its wake hook (a new exception-wake.url and
exception-wake.key), and the swarm sent the new URL with the key of an older file: HTTP 401."""
import json
import urllib.error
from pathlib import Path

import pytest

from tangentswarm import alerts, localcfg
from tangentswarm import webhook as W

URL, NEW, OLD = 'exception-wake.url', 'exception-wake.key', 'final-review-webhook.secret'


@pytest.fixture
def conf(monkeypatch):
    """~/.config/minbot in the scratch home, with no environment or config override."""
    for var in ('SWARM_MINBOT_WAKE_URL_FILE', 'SWARM_MINBOT_WAKE_KEY_FILE'):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(localcfg, 'path', lambda *keys, default: Path(default))
    d = Path.home() / '.config' / 'minbot'
    d.mkdir(parents=True)
    (d / URL).write_text('https://minbot.example/hook-secret-path\n')
    return d


@pytest.mark.parametrize('there, want', [
    ((NEW, OLD), NEW),  # after the rotation: the old file is still there and must not win
    ((NEW,), NEW),
    ((OLD,), OLD),      # an older host: only the old file
    ((), NEW),          # neither: the log and the docs name the current file
])
def test_the_default_key_file(conf, there, want):
    for name in there:
        (conf / name).write_text(name)
    assert alerts.minbot_wake_files() == (conf / URL, conf / want)


def test_the_key_file_is_chosen_at_call_time(conf):
    (conf / OLD).write_text('old')
    assert alerts.minbot_wake_files()[1] == conf / OLD
    (conf / NEW).write_text('new')  # minbot rotates while the daemon runs
    assert alerts.minbot_wake_files()[1] == conf / NEW


def test_a_named_key_file_wins_over_the_defaults(conf, monkeypatch, tmp_path):
    (conf / OLD).write_text('old')
    monkeypatch.setattr(localcfg, 'path', lambda *keys, default:
                        tmp_path / 'cfg.key' if keys == ('minbot', 'wake_key_file') else Path(default))
    assert alerts.minbot_wake_files()[1] == tmp_path / 'cfg.key'  # also while it is missing
    monkeypatch.setenv('SWARM_MINBOT_WAKE_KEY_FILE', str(tmp_path / 'env.key'))
    assert alerts.minbot_wake_files()[1] == tmp_path / 'env.key'


def _refused(code, monkeypatch, tmp_path, **files):
    """The webhook log text of one wake that the bot answers with HTTP code."""
    log = tmp_path / 'webhook.log'
    monkeypatch.setattr(W, 'LOG', log)

    def refuse(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, code, 'no', {}, None)
    assert W.post_wake({'kind': 'exception', 'pr': 7}, urlopen=refuse, sleep=lambda s: None,
                       background=False, **files) is False
    return log.read_text()


def test_a_401_logs_the_two_files_by_path_and_never_the_values(conf, monkeypatch, tmp_path):
    (conf / NEW).write_text('sekrit\n')
    url, key = alerts.minbot_wake_files()
    text = _refused(401, monkeypatch, tmp_path, url_file=url, key_file=key)
    rec = json.loads(text)
    assert (rec['decision'], rec['status'], rec['pr']) == ('wake-failed', 401, 7)
    assert (rec['wake_url_file'], rec['wake_key_file'], rec['auth']) == (str(url), str(key), True)
    assert 'sekrit' not in text and 'minbot.example' not in text and 'hook-secret-path' not in text


def test_a_401_with_no_key_says_so(conf, monkeypatch, tmp_path):
    url, key = alerts.minbot_wake_files()
    rec = json.loads(_refused(401, monkeypatch, tmp_path, url_file=url, key_file=key))
    assert rec['wake_key_file'] == str(key) and rec['auth'] is False


def test_a_401_of_the_default_wake_names_the_swarmbot_files(conf, monkeypatch, tmp_path):
    monkeypatch.setattr(W, 'WAKE_URL_FILE', conf / URL)
    monkeypatch.setattr(W, 'WAKE_KEY_FILE', tmp_path / 'swarmbot.key')
    rec = json.loads(_refused(401, monkeypatch, tmp_path))
    assert (rec['wake_url_file'], rec['wake_key_file']) == (str(conf / URL), str(tmp_path / 'swarmbot.key'))


def test_another_failure_names_no_files(conf, monkeypatch, tmp_path):
    rec = json.loads(_refused(404, monkeypatch, tmp_path, url_file=conf / URL, key_file=conf / NEW))
    assert rec['status'] == 404 and 'wake_key_file' not in rec
