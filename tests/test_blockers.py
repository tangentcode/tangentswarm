"""tangentswarm #189: a ticket with an open blocker (GitHub's native "Blocked by") is not
launched, and it is launched once the blocker closes. No network: gh is a fake."""
import json

import pytest

from tangentswarm import blockers as B

TS, PTW, METH = 'tangentcode/tangentswarm', 'tangentcode/platform', 'tangentcode/methodology'


def issue(n, state='open', repo=TS):
    return {'number': n, 'state': state, 'repository_url': f'https://api.github.com/repos/{repo}'}


class Gh:
    """Fake `gh api ... dependencies/blocked_by`: {'owner/repo#n': [issue rows]} or an error."""

    def __init__(self, deps=None, fail=None):
        self.deps, self.fail, self.calls = dict(deps or {}), fail, []

    def __call__(self, argv):
        self.calls.append(argv)
        path = argv[-1]
        assert argv[:2] == ['gh', 'api'] and path.endswith('/dependencies/blocked_by'), argv
        if self.fail:
            raise RuntimeError(self.fail)
        repo = path.split('/issues/')[0].removeprefix('repos/')
        n = int(path.split('/issues/')[1].split('/')[0])
        return json.dumps([self.deps.get(f'{repo}#{n}', [])])  # --slurp: one list per page

    def reads(self):
        return len(self.calls)


def test_only_open_blockers_count_and_their_repo_is_kept():
    gh = Gh({f'{TS}#5': [issue(3), issue(4, 'closed'), issue(9, repo=METH)]})
    assert B.fetch(TS, 5, sh=gh) == [f'{METH}#9', f'{TS}#3']


def test_pages_are_joined():
    def sh(argv):
        return json.dumps([[issue(1)], [issue(2)]])
    assert B.fetch(TS, 5, sh=sh) == [f'{TS}#1', f'{TS}#2']


def test_a_404_is_no_blocker():
    assert B.fetch(TS, 5, sh=Gh(fail='gh: Not Found (HTTP 404)')) == []


def test_a_blocked_issue_is_held_and_launches_once_the_blocker_closes(tmp_path):
    p = tmp_path / 'bb.json'
    gh = Gh({f'{TS}#5': [issue(3)]})
    with pytest.raises(B.Blocked, match=f'{TS}#5 is blocked by {TS}#3'):
        B.check(TS, 5, sh=gh, path=p)
    gh.deps[f'{TS}#5'] = [issue(3, 'closed')]  # the blocker's PR merged and closed it
    B.check(TS, 5, sh=gh, path=p)  # no raise: it may launch


def test_a_failed_read_blocks_for_this_pass_and_is_not_cached(tmp_path):
    """Class 3: the outcome is unknown, so nothing is recorded and the next pass reads again."""
    p = tmp_path / 'bb.json'
    why = B.why_blocked(TS, 5, sh=Gh(fail='HTTP 502'), path=p, now=100)
    assert why.startswith('its blockers could not be read')
    assert not p.exists() or json.loads(p.read_text()) == {}
    gh = Gh()
    assert B.why_blocked(TS, 5, sh=gh, path=p, now=101) == '' and gh.reads() == 1


def test_the_pickers_read_through_the_cache_and_the_launch_reads_fresh(tmp_path):
    """Class 1: a blocker added after the pick still holds the launch (max_age 0)."""
    p = tmp_path / 'bb.json'
    gh = Gh()
    assert B.why_blocked(TS, 5, sh=gh, path=p, now=100) == ''
    assert B.why_blocked(TS, 5, sh=gh, path=p, now=100 + B.TTL - 1) == '' and gh.reads() == 1  # cached
    gh.deps[f'{TS}#5'] = [issue(3)]  # Michal adds a blocker after the pick
    with pytest.raises(B.Blocked):
        B.check(TS, 5, sh=gh, path=p)
    assert gh.reads() == 2
    assert B.why_blocked(TS, 5, sh=gh, path=p).startswith('blocked by')  # the fresh read is cached for the pickers
    assert gh.reads() == 2


def test_an_old_cache_entry_is_read_again(tmp_path):
    p = tmp_path / 'bb.json'
    gh = Gh({f'{TS}#5': [issue(3)]})
    assert B.why_blocked(TS, 5, sh=gh, path=p, now=100)
    gh.deps[f'{TS}#5'] = []
    assert B.why_blocked(TS, 5, sh=gh, path=p, now=100 + B.TTL + 1) == '' and gh.reads() == 2


def test_the_same_number_in_two_repos_does_not_collide(tmp_path):
    """Class 4: the cache key is owner/repo#n."""
    p = tmp_path / 'bb.json'
    gh = Gh({f'{TS}#5': [issue(3)]})
    assert B.why_blocked(TS, 5, sh=gh, path=p, now=100)
    assert B.why_blocked(PTW, 5, sh=gh, path=p, now=100) == ''
    assert B.why_blocked(TS, 5, sh=gh, path=p, now=101) and gh.reads() == 2
    assert set(json.loads(p.read_text())) == {f'{TS}#5', f'{PTW}#5'}


def test_two_writers_keep_both_entries(tmp_path):
    """Class 2: each write is a read-modify-write under the lock; a second writer that read
    the file before the first one wrote does not drop the first one's entry."""
    p = tmp_path / 'bb.json'
    B.open_blockers(TS, 1, sh=Gh(), path=p, now=100)
    B.open_blockers(TS, 2, sh=Gh({f'{TS}#2': [issue(7)]}), path=p, now=100)
    assert set(json.loads(p.read_text())) == {f'{TS}#1', f'{TS}#2'}


def test_unblocked_keeps_order_and_reads_no_further_than_the_limit(tmp_path):
    gh = Gh({f'{TS}#2': [issue(9)]})
    issues = [{'number': n, 'repo': TS} for n in (1, 2, 3, 4, 5)]
    out = []
    got = B.unblocked(issues, lambda i: i['repo'], limit=2, sh=gh, path=tmp_path / 'bb.json', out=out.append)
    assert [i['number'] for i in got] == [1, 3] and gh.reads() == 3  # #4 and #5 never read
    assert out == [f'pick: {TS}#2 skipped: blocked by {TS}#9 (still open)']
    assert B.unblocked(issues, lambda i: i['repo'], limit=0, sh=gh, path=tmp_path / 'bb.json') == []
    assert gh.reads() == 3


def test_the_flag_turns_the_checks_off(monkeypatch, tmp_path):
    monkeypatch.setenv('SWARM_BLOCKED_BY', '0')
    gh = Gh({f'{TS}#5': [issue(3)]})
    B.check(TS, 5, sh=gh, path=tmp_path / 'bb.json')
    assert gh.reads() == 0


# -- the launchers ----------------------------------------------------------------------------

def test_a_blocked_project_6_issue_makes_nothing_and_drops_its_held_record(tmp_path, monkeypatch):
    from test_p6launch import World
    from tangentswarm import p6launch as L
    monkeypatch.setattr(B, '_gh', Gh({f'{TS}#98': [issue(97)]}))
    dropped = []
    monkeypatch.setattr(L, 'drop_held', lambda repo, n, path=None: dropped.append((repo, n)))
    w = World(tmp_path)
    with pytest.raises(B.Blocked):
        w.launcher().run()
    assert w.writes() == [] and w.starts == [] and dropped == [(TS, 98)]


def test_project_6_execute_logs_a_block_and_tells_methbot_nothing(tmp_path, monkeypatch):
    from tangentswarm import eventdb, p6launch as L

    class Lz:
        agent = None

        def __init__(self, *a, **k):
            pass

        def run(self):
            raise B.Blocked(f'{TS}#98 is blocked by {TS}#97 (still open)')
    told = []
    res = L.execute({'repo': TS, 'issue': 98, 'title': 't', 'after': {'repo': TS, 'pr': 90, 'head': 'a' * 40}},
                    launcher=Lz, tell=lambda x: told.append(x) or True)
    assert res['ok'] and 'blocked by' in res['blocked'] and told == []
    assert [r['action'] for r in eventdb.store().rows("source='p6launch'")] == ['blocked']


def test_a_blocked_platform_issue_makes_nothing(tmp_path, monkeypatch):
    from test_launcher import Run, gate
    from tangentswarm import launcher as L, slots
    monkeypatch.setattr(B, '_gh', Gh({f'{PTW}#412': [issue(400, repo=PTW)]}))
    run = Run()
    lz = L.Launcher(g=gate(), run=run, git_dir=tmp_path, launch=lambda *a, **k: pytest.fail('no start'))
    with pytest.raises(B.Blocked):
        lz.launch(412, 'Board marks right and wrong')
    assert run.calls == [] and slots.load()['unstarted'] == {}


def test_platform_execute_frees_the_issue_for_the_picker(monkeypatch):
    from tangentswarm import launcher as L, slots
    monkeypatch.setattr(B, '_gh', Gh({f'{PTW}#412': [issue(400, repo=PTW)]}))
    slots.launch_mark([412])
    res = L.execute({'issue': 412, 'title': 't'})
    assert res['ok'] and 'blocked by' in res['blocked'] and '412' not in slots.load()['launching']
