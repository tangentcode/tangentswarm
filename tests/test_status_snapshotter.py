"""tangentswarm #966: the screen cache of the tmux reader (tmux_status.ScreenCache) and the
long-running `dump_status.py --serve`. A fake tmux with a fake clock, one private real tmux
server, and one real --serve process that reads no tmux."""
import importlib
import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tangentswarm import tmux, tmux_status as ts

WEB_SERVER = Path(__file__).resolve().parent.parent / 'web' / 'server'


class FakeTmux:
    """Panes with a screen. As in tmux, each output sets the window_activity of its window to the
    whole second of the clock."""

    def __init__(self, monkeypatch):
        self.now = 1000.0
        self.mono = 50.0
        self.panes, self.text, self.captured, self.lists = {}, {}, [], 0
        self.fail = set()
        monkeypatch.setattr(tmux, 'list_panes', self.list_panes)
        monkeypatch.setattr(tmux, 'capture_pane', self.capture_pane)

    def sleep(self, s):
        self.now += s
        self.mono += s

    def add(self, pane, window, text, **kw):
        self.panes[pane] = dict(
            dict(window_index=window, window_name=f'w{window}', window_id=f'@{window}', pane_id=pane, pane_index=0,
                 active=True, dead=False, current_command='bash', pid=100 + int(pane[1:]), width=80, height=24,
                 cursor_x=0, cursor_y=0, window_activity=0, current_path=''), **kw)
        self.output(pane, text)

    def output(self, pane, text):
        self.text[pane] = text
        for p in self.panes.values():
            if p['window_id'] == self.panes[pane]['window_id']:
                p['window_activity'] = int(self.now)

    def list_panes(self, session, fields=None):
        self.lists += 1
        return [dict(p) for p in self.panes.values()]

    def capture_pane(self, pane, **kw):
        self.captured.append(pane)
        if pane in self.fail or pane not in self.panes:
            raise tmux.TmuxError(['tmux'], 1, 'no such pane')
        return self.text[pane]


@pytest.fixture
def fake(monkeypatch):
    return FakeTmux(monkeypatch)


@pytest.fixture
def cache(fake):
    return ts.ScreenCache(clock=lambda: fake.now, mono=lambda: fake.mono)


def read(fake, cache):
    """(rows of the cached read, panes it captured), after a check against a full read."""
    fake.captured, fake.lists = [], 0
    rows = ts.read_windows('agents', cache)
    captured, lists = list(fake.captured), fake.lists
    assert lists == 1   # all pane metadata in one tmux call
    full = ts.read_windows('agents')     # it gives no active_at
    assert [dict(vars(w), active_at=None) for w in rows] == [dict(vars(w), active_at=None) for w in full]
    return rows, captured


def settled(fake, cache):
    """Two panes whose screens are kept."""
    fake.add('%1', 1, 'one\n')
    fake.add('%2', 2, 'two\n')
    fake.sleep(3)
    assert read(fake, cache)[1] == ['%1', '%2']
    fake.sleep(3)
    assert read(fake, cache)[1] == []


def test_an_unchanged_pane_is_not_captured_again(fake, cache):
    settled(fake, cache)
    for _ in range(3):
        fake.sleep(3)
        rows, captured = read(fake, cache)
        assert captured == [] and [w.activity for w in rows] == ['one', 'two']


def test_only_the_changed_pane_is_captured(fake, cache):
    settled(fake, cache)
    fake.output('%2', 'new\n')
    fake.sleep(3)
    rows, captured = read(fake, cache)
    assert captured == ['%2'] and [w.activity for w in rows] == ['one', 'new']


def test_a_second_change_in_the_second_of_the_capture_is_not_missed(fake, cache):
    settled(fake, cache)
    fake.output('%1', 'first\n')
    fake.sleep(0.2)
    assert read(fake, cache)[0][0].activity == 'first'
    fake.sleep(0.2)
    fake.output('%1', 'second\n')      # the same window_activity as the first output
    fake.sleep(3)
    rows, captured = read(fake, cache)
    assert captured == ['%1'] and rows[0].activity == 'second'
    fake.sleep(3)
    assert read(fake, cache)[1] == []


def test_an_output_between_the_list_and_the_capture_is_not_missed(fake, cache, monkeypatch):
    settled(fake, cache)
    fake.output('%1', 'a\n')
    real = fake.capture_pane

    def capture(pane, **kw):
        text = real(pane)
        if pane == '%1':               # right after the capture, in the same second
            fake.output('%1', 'b\n')
        return text
    monkeypatch.setattr(tmux, 'capture_pane', capture)
    ts.read_windows('agents', cache)
    monkeypatch.setattr(tmux, 'capture_pane', real)
    fake.sleep(3)
    assert read(fake, cache)[0][0].activity == 'b'


@pytest.mark.parametrize('change', [
    dict(width=100), dict(height=50), dict(pid=999), dict(current_command='vim'), dict(window_id='@9'),
    dict(cursor_x=7), dict(cursor_y=7)], ids=lambda c: next(iter(c)))
def test_a_resize_or_a_new_process_captures_the_pane_again(fake, cache, change):
    settled(fake, cache)
    fake.panes['%1'].update(change)
    fake.text['%1'] = 'other\n'         # no output: window_activity is the same
    rows, captured = read(fake, cache)
    assert captured == ['%1'] and rows[0].activity == 'other'


def test_new_closed_and_dead_panes(fake, cache):
    settled(fake, cache)
    fake.add('%3', 3, 'three\n')
    fake.sleep(3)
    rows, captured = read(fake, cache)
    assert captured == ['%3'] and [w.pane for w in rows] == ['%1', '%2', '%3']
    del fake.panes['%1']
    fake.panes['%2']['dead'] = True
    rows, captured = read(fake, cache)
    assert captured == [] and [w.pane for w in rows] == ['%3']
    assert set(cache.kept) == {'%3'}     # nothing is kept for a pane that is gone


def test_a_failed_capture_is_tried_again(fake, cache):
    settled(fake, cache)
    fake.output('%1', 'new\n')
    fake.sleep(3)
    fake.fail.add('%1')
    assert read(fake, cache)[0][0].activity == ''
    fake.fail.clear()
    rows, captured = read(fake, cache)
    assert captured == ['%1'] and rows[0].activity == 'new'


def test_a_clock_step_drops_the_kept_screens(fake, cache):
    settled(fake, cache)
    fake.now -= 600                      # the wall clock only
    assert read(fake, cache)[1] == ['%1', '%2']


def test_without_window_activity_every_pane_is_captured(fake, cache):
    settled(fake, cache)
    fake.panes['%1']['window_activity'] = None
    for _ in range(2):
        fake.sleep(3)
        assert read(fake, cache)[1] == ['%1']


def test_real_tmux(tmux_server, monkeypatch):
    """The real window_activity: an idle pane is kept, and output, a resize and a new window show."""
    def run(*args):
        subprocess.run(['tmux', *args], check=True, timeout=20, stdin=subprocess.DEVNULL)

    def until(check):
        deadline = time.monotonic() + 20
        while not check():
            assert time.monotonic() < deadline
            time.sleep(0.1)

    captured, real = [], tmux.capture_pane
    monkeypatch.setattr(tmux, 'capture_pane', lambda pane, **kw: captured.append(pane) or real(pane, **kw))
    run('-f', '/dev/null', 'new-session', '-d', '-s', 'agents', '-n', 'one', '-x', '80', '-y', '24', 'cat')
    cache = ts.ScreenCache()

    def quiet():
        captured.clear()
        ts.read_windows('agents', cache)
        return not captured

    def activity():
        rows = ts.read_windows('agents', cache)
        return [w.activity for w in rows]
    until(quiet)
    run('send-keys', '-t', 'agents:one', '-l', 'hello')
    until(lambda: activity() == ['hello'])
    until(quiet)
    run('resize-window', '-t', 'agents:one', '-x', '60', '-y', '20')
    assert not quiet()
    until(quiet)
    run('new-window', '-d', '-t', 'agents:', '-n', 'two', 'cat')
    assert not quiet()
    assert len(activity()) == 2


# -- dump_status.py --serve --------------------------------------------------------------------

@pytest.fixture
def ds(monkeypatch, tmp_path):
    cfg = tmp_path / 'config.toml'
    cfg.write_text('[project]\nnumber = 4\n')
    monkeypatch.setenv('TANGENTSWARM_CONFIG', str(cfg))
    monkeypatch.syspath_prepend(str(WEB_SERVER))
    import webconfig
    importlib.reload(webconfig)
    import dump_status
    return importlib.reload(dump_status)


class NoChange:
    def changed(self):
        return False


def test_serve_answers_each_request_with_one_cache(ds, monkeypatch):
    seen = []
    monkeypatch.setattr(ds, 'snapshot', lambda session, screens: seen.append(screens) or {'ok': True, 'n': len(seen)})
    out = io.StringIO()
    assert ds.serve('agents', io.StringIO('\n\n\n'), out, sources=NoChange()) == 0
    assert [json.loads(line)['n'] for line in out.getvalue().splitlines()] == [1, 2, 3]
    assert len(set(map(id, seen))) == 1 and isinstance(seen[0], ts.ScreenCache)


def test_serve_does_nothing_without_a_request(ds, monkeypatch):
    monkeypatch.setattr(ds, 'snapshot', lambda *a: pytest.fail('a snapshot with no request'))
    out = io.StringIO()
    assert ds.serve('agents', io.StringIO(''), out, sources=NoChange()) == 0
    assert out.getvalue() == ''


def test_serve_goes_on_after_an_error(ds, monkeypatch):
    answers = iter([tmux.TmuxError(['tmux'], 1, 'no session'), {'ok': True}])

    def snapshot(session, screens):
        a = next(answers)
        if isinstance(a, Exception):
            raise a
        return a
    monkeypatch.setattr(ds, 'snapshot', snapshot)
    out = io.StringIO()
    ds.serve('agents', io.StringIO('\n\n'), out, sources=NoChange())
    first, second = map(json.loads, out.getvalue().splitlines())
    assert first['ok'] is False and 'no session' in first['error'] and second == {'ok': True}


def test_the_served_snapshot_takes_the_activity_from_the_same_read(ds, fake, cache, monkeypatch):
    monkeypatch.setattr(ds.launchstatus, 'status', lambda: None)
    monkeypatch.setattr(ds.fullci, 'status', lambda: None)
    monkeypatch.setattr(ds, 'start_capacity', lambda: None)
    monkeypatch.setattr(ds, 'parked_sessions', lambda: [])
    monkeypatch.setattr(ds, 'claude_records', lambda windows: {})
    monkeypatch.setattr(ds, 'merge_queue', lambda rows: None)
    fake.add('%1', 1, 'one\n')
    monkeypatch.setattr(ds, 'window_activity', lambda session: {1: 1000})
    full = ds.snapshot('agents')
    monkeypatch.setattr(ds, 'window_activity', lambda session: pytest.fail('a second list-panes'))
    served = ds.snapshot('agents', cache)
    assert served['windows'] == full['windows'] and served['windows'][0]['last_activity_at'] == 1000


def test_sources_sees_a_changed_new_or_deleted_file(ds, tmp_path):
    a, b = tmp_path / 'a.py', tmp_path / 'b.py'
    a.write_text('1')
    os.utime(a, (100, 100))
    s = ds.Sources(started=1000, files=lambda: [str(a), str(b)])
    assert not s.changed()
    a.write_text('2')
    assert s.changed()
    s = ds.Sources(started=time.time() + 100, files=lambda: [str(a), str(b)])
    assert not s.changed()
    b.write_text('new')
    assert s.changed()
    b.unlink()
    assert not s.changed()
    a.unlink()
    assert s.changed()


def test_sources_does_not_trust_a_file_written_after_the_start(ds, tmp_path):
    a = tmp_path / 'a.py'
    a.write_text('1')
    at = a.stat().st_mtime
    assert ds.Sources(started=at - 60, files=lambda: [str(a)]).changed()
    assert not ds.Sources(started=at + 60, files=lambda: [str(a)]).changed()


def test_sources_covers_the_package_the_readers_and_the_config(ds, tmp_path):
    files = ds.Sources.loaded()
    assert {str(WEB_SERVER / 'dump_status.py'), str(Path(ts.__file__).resolve()), str(tmp_path / 'config.toml')} <= files


def test_serve_restarts_on_changed_code_and_then_answers_the_request(ds, monkeypatch):
    class Changed:
        def changed(self):
            return True
    monkeypatch.setattr(ds, 'snapshot', lambda session, screens: {'ok': True})
    out = io.StringIO()
    assert ds.serve('agents', io.StringIO('\n'), out, sources=Changed(), restart=lambda: 'restarted') == 'restarted'
    assert out.getvalue() == ''
    # the new process has the request that was read before the exec
    ds.serve('agents', io.StringIO(''), out, pending=True, sources=NoChange())
    assert json.loads(out.getvalue()) == {'ok': True}


def test_one_real_process_serves_many_requests_and_a_config_change(tmp_path):
    """The bad session name makes each answer an error with no tmux read."""
    cfg = tmp_path / 'config.toml'
    cfg.write_text('[project]\nnumber = 4\n')
    os.utime(cfg, (100, 100))
    env = {**os.environ, 'TANGENTSWARM_CONFIG': str(cfg), 'SWARM_TMUX_SESSION': 'bad name'}
    p = subprocess.Popen(['timeout', '-k', '5', '60', sys.executable, str(WEB_SERVER / 'dump_status.py'), '--serve'],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=env)
    try:
        def ask():
            p.stdin.write('\n')
            p.stdin.flush()
            return json.loads(p.stdout.readline())
        want = {'ok': False, 'error': 'bad SWARM_TMUX_SESSION'}
        assert ask() == want and ask() == want
        cfg.write_text('[project]\nnumber = 5\n')
        assert ask() == want and ask() == want and p.poll() is None
        p.stdin.close()                 # the server is gone
        assert p.wait(timeout=30) == 0
    finally:
        p.kill()
        p.wait()
        p.stdout.close()
