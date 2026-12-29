"""The launcher status of the status page (tangentswarm #904): the headroom and the held launches."""
import json

import pytest

from tangentswarm import launches, launchstatus as ls, p6cap, tslaunch

NOW = 1_800_000_000.0
REPO, OTHER = 'acme/tool', 'acme/other'
MB = 1024 ** 2


def host(load=0.0, avail=64_000):
    return lambda: dict(current=None, high=None, max=None, avail=avail * MB, load=[load, load, load], cpus=4)


def status(tmp_path, live=0, spooled=(), now=NOW, **kw):
    return ls.status(now=now, root=tmp_path, spooled=lambda: set(spooled), live=lambda: live, host=host(**kw))


def hold(tmp_path, n, repo=REPO, name='tslaunch-held.json', now=NOW - 60, **kw):
    tslaunch.hold(repo, n, f'Issue {n}', path=tmp_path / name, now=now, **kw)


def closed_load():
    return p6cap.LOAD_PER_CPU * 4 + 1


def test_nothing_held_and_the_headroom_of_the_gate(tmp_path):
    out = status(tmp_path, live=1, spooled={(REPO, 1)}, load=0.5)
    assert out['held'] == [] and out['error'] == ''
    free, _ = p6cap.headroom(live=lambda: 1, queued=1, host=host(load=0.5))
    assert out['headroom'] == dict(free=free, why='', live=1, cap=p6cap.LIVE_TARGET, queued=1, load=0.5, cpus=4,
                                   load_max=p6cap.LOAD_PER_CPU * 4)
    json.dumps(out)


def test_a_rate_limit_backoff_shows_its_not_before(tmp_path):
    hold(tmp_path, 7, why='rate limited: GhError: API rate limit exceeded', not_before=NOW + 900)
    r, = status(tmp_path)['held']
    assert (r['state'], r['reason'], r['not_before']) == ('backoff', 'rate limit backoff', NOW + 900)
    assert r['why'].startswith('rate limited: GhError') and r['held_at'] == NOW - 60


def test_a_launch_incomplete_is_not_called_a_rate_limit(tmp_path):
    hold(tmp_path, 7, why='launch incomplete: PR #8: OSError: x', not_before=NOW + 900, fails=1)
    assert status(tmp_path)['held'][0]['reason'].startswith('launch incomplete')


def test_the_load_gate_holds_with_the_reason_of_now(tmp_path):
    """The record keeps the reason of its last hold; the page shows what holds it now."""
    hold(tmp_path, 7, why='MemAvailable 3001 MB (needs 3036 MB)')
    out = status(tmp_path, load=closed_load())
    top = p6cap.LOAD_PER_CPU * 4
    want = f'load {closed_load():.1f} on 4 cores (holds at {top:.1f})'
    assert (out['headroom']['free'], out['headroom']['why']) == (0, want)
    r, = out['held']
    assert (r['state'], r['reason'], r['not_before']) == ('gate', want, None)
    assert r['why'].startswith('MemAvailable')


def test_the_5_minute_load_gate_has_a_short_reason(tmp_path):
    top = launches.load_max(4)
    h = dict(host()(), current=0, high=64_000 * MB, load=[0.0, top + 1, 0.0])
    out = ls.status(now=NOW, root=tmp_path, spooled=set, live=lambda: 0, host=lambda: h)
    assert out['headroom']['free'] == 0
    assert out['headroom']['why'] == f'5-minute load {top + 1:.1f} on 4 cores (holds at {top:.1f})'


def test_a_full_cap_still_shows_the_load(tmp_path, monkeypatch):
    monkeypatch.setattr(p6cap, 'LIVE_TARGET', 2)
    hold(tmp_path, 7)
    out = status(tmp_path, live=2, load=0.5)
    assert out['headroom']['free'] == 0 and out['headroom']['load'] == 0.5
    assert '(cap 2)' in out['held'][0]['reason']


def test_an_over_backoff_waits_for_the_gate_or_the_next_retry(tmp_path):
    hold(tmp_path, 7, why='rate limited: x', not_before=NOW - 1)
    r, = status(tmp_path)['held']
    assert (r['state'], r['not_before']) == ('next', None)
    assert status(tmp_path, load=closed_load())['held'][0]['state'] == 'gate'


def test_only_as_many_launches_are_next_as_the_headroom_admits(tmp_path, monkeypatch):
    monkeypatch.setattr(p6cap, 'LIVE_TARGET', 1)
    hold(tmp_path, 9, now=NOW - 90)
    hold(tmp_path, 7)
    hold(tmp_path, 7, repo=OTHER, not_before=NOW + 5)      # the same number in another repo
    rows = {(r['repo'], r['issue']): r for r in status(tmp_path)['held']}
    assert rows[OTHER, 7]['state'] == 'backoff'
    assert rows[REPO, 7]['state'] == 'next'                # the pick order, as retry_held
    assert rows[REPO, 9]['state'] == 'gate' and 'only 1 now' in rows[REPO, 9]['reason']


def test_a_held_launch_in_the_spool_is_starting_for_its_own_repo_only(tmp_path):
    hold(tmp_path, 7)
    hold(tmp_path, 7, repo=OTHER)
    states = {r['repo']: r['state'] for r in status(tmp_path, spooled={(REPO, 7)})['held']}
    assert states == {REPO: 'starting', OTHER: 'next'}


def test_a_record_in_the_file_of_before_the_rename_is_still_held(tmp_path):
    """tangentswarm #905: adopt_state has not moved it yet. Per key the later record counts."""
    old = 'p6launch-held.json'
    hold(tmp_path, 7, name=old, why='old 7')
    assert [r['issue'] for r in status(tmp_path)['held']] == [7]
    hold(tmp_path, 8, name=old, why='old 8', now=NOW - 90)
    hold(tmp_path, 8, why='new 8')
    hold(tmp_path, 9, why='new 9')
    assert {r['issue']: r['why'] for r in status(tmp_path)['held']} == {7: 'old 7', 8: 'new 8', 9: 'new 9'}
    assert (tmp_path / old).exists()                       # a read moves nothing


def test_the_default_file_is_the_one_the_launcher_writes(monkeypatch):
    tslaunch.hold(REPO, 7, 'x', now=NOW)                   # conftest puts alerts.STATE in a tmp dir
    assert list(ls.read_held()) == [f'{REPO}#7']


@pytest.mark.parametrize('text', ['{broken', '[]'])
def test_a_file_that_cannot_be_read_is_unknown_not_empty(tmp_path, text):
    (tmp_path / 'tslaunch-held.json').write_text(text)
    out = status(tmp_path)
    assert out['held'] is None and out['error'].startswith('held launches: ')
    assert out['headroom']['free'] > 0


def test_a_bad_record_does_not_hide_the_good_ones(tmp_path):
    hold(tmp_path, 7)
    f = tmp_path / 'tslaunch-held.json'
    d = json.loads(f.read_text())
    d.update(a='text', b={'repo': REPO}, c={'issue': 5}, d={'repo': REPO, 'issue': '6', 'at': 'x', 'not_before': 'x'})
    f.write_text(json.dumps(d))
    out = status(tmp_path)
    assert out['error'] == '' and sorted(r['issue'] for r in out['held']) == [6, 7]


def test_a_count_or_a_host_that_cannot_be_read_admits_no_start(tmp_path):
    def boom():
        raise OSError('no tmux')
    out = ls.status(now=NOW, root=tmp_path, spooled=set, live=boom, host=host(load=0.5))
    assert out['headroom']['free'] == 0 and 'no tmux' in out['headroom']['why']
    assert out['headroom']['live'] is None and out['headroom']['load'] == 0.5
    out = ls.status(now=NOW, root=tmp_path, spooled=set, live=lambda: 0, host=boom)
    assert out['headroom']['free'] == 0 and out['headroom']['load'] is None and out['headroom']['load_max'] is None


def test_a_spool_that_cannot_be_read_leaves_the_headroom_unknown(tmp_path):
    def boom():
        raise OSError('no spool')
    hold(tmp_path, 7, why='load 9.9')
    out = ls.status(now=NOW, root=tmp_path, spooled=boom, live=lambda: 0, host=host())
    assert out['headroom'] is None and 'no spool' in out['error']
    assert (out['held'][0]['state'], out['held'][0]['reason']) == ('gate', 'load 9.9')


def test_a_status_read_writes_nothing(tmp_path):
    hold(tmp_path, 7)
    f = tmp_path / 'tslaunch-held.json'
    before = sorted(tmp_path.iterdir()), f.read_bytes(), f.stat().st_mtime_ns
    status(tmp_path)
    assert (sorted(tmp_path.iterdir()), f.read_bytes(), f.stat().st_mtime_ns) == before
