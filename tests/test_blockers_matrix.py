"""tangentswarm #189 state matrix (#243): the blocked_by hold in both Backlog pickers. Rows:
Project 4 (the cascade signal) and Project 6 (the Backlog pull); Backlog empty, partly full
(some slots free) and full (no slot free); blockers none, some and all; the SWARM_BLOCKED_BY
flag on and off. No network: gh and GitHub are fakes."""
import json

import pytest

from tangentswarm import blockers, board, p6merge, slots, spool

PTW, TS = 'tangentcode/platform', 'tangentcode/tangentswarm'


def open_issue(n, repo):
    return {'number': n, 'state': 'open', 'repository_url': f'https://api.github.com/repos/{repo}'}


def fake_gh(blocked, repo):
    calls = []

    def gh(argv):
        calls.append(argv)
        n = int(argv[-1].split('/issues/')[1].split('/')[0])
        return json.dumps([[open_issue(1, repo)] if n in blocked else []])
    gh.calls = calls
    return gh


# (backlog, blocked issues, slots free, flag, expected picks, expected blocked reads)
P6_MATRIX = [
    ((), (), 4, '1', [], 0),                          # Backlog empty
    ((95, 96, 97), (), 4, '1', [95, 96, 97], 3),      # partly full, no blocker
    ((95, 96, 97), (96,), 4, '1', [95, 97], 3),       # partly full, one blocked
    ((95, 96, 97), (95, 96, 97), 4, '1', [], 3),      # every issue blocked
    ((95, 96, 97, 98, 99, 100), (95,), 2, '1', [96, 97], 3),  # full Backlog: no read past the last pick
    ((95, 96, 97), (95,), 0, '1', [], 0),             # no slot free: no read at all
    ((95, 96, 97), (95, 96), 4, '0', [95, 96, 97], 0),  # flag off: no read, no hold
]


@pytest.mark.parametrize('backlog,blocked,free,flag,want,reads', P6_MATRIX)
def test_project_6_pull_matrix(monkeypatch, tmp_path, backlog, blocked, free, flag, want, reads):
    monkeypatch.setenv('SWARM_BLOCKED_BY', flag)
    gh = fake_gh(set(blocked), TS)
    monkeypatch.setattr(blockers, '_gh', gh)
    from tangentswarm import p6cap
    launched = []
    b = board.for_repo(TS)
    res = p6merge.backlog_pull(b, gql=None, live=lambda: p6cap.LIVE_TARGET - free, inflight=lambda: set(),
                               backlog=lambda: [{'number': n, 'repo': TS, 'title': f't{n}'} for n in backlog],
                               launch=lambda i: launched.append(i['number']), lock_path=tmp_path / 'pull.lock')
    assert launched == want and len(gh.calls) == reads
    if blocked and flag == '1' and free and not want:
        assert 'blocked' in res['note']


# (backlog, blocked issues, live Claudes, flag, expected START_CLAUDE picks)
P4_MATRIX = [
    ((), (), 8, '1', []),                         # Backlog empty
    ((40, 41, 42), (), 8, '1', [40, 41]),         # partly full: 2 slots under the cap
    ((40, 41, 42), (40,), 8, '1', [41, 42]),      # the blocked one is passed over
    ((40, 41, 42), (40, 41, 42), 8, '1', []),     # every issue blocked
    ((40, 41, 42, 43, 44, 45), (41,), 8, '1', [40, 42]),  # full Backlog
    ((40, 41, 42), (40,), 8, '0', [40, 41]),      # flag off: no hold
]


@pytest.mark.parametrize('backlog,blocked,live,flag,want', P4_MATRIX)
def test_project_4_signal_matrix(monkeypatch, backlog, blocked, live, flag, want):
    from tangentswarm import advance as A
    from test_advance import CascadeGate
    monkeypatch.setenv('SWARM_BLOCKED_BY', flag)
    gh = fake_gh(set(blocked), PTW)
    monkeypatch.setattr(blockers, '_gh', gh)
    monkeypatch.setattr(slots, 'live_claudes', lambda: live)
    out = []
    A.Cascade(g=CascadeGate(issues=[(n, board.BACKLOG) for n in backlog]), dry_run=False, out=out.append).signal({})
    reqs = sorted(json.loads(p.read_text())['issue'] for p in spool.SPOOL.glob('*.req.json'))
    assert reqs == want
    for n in blocked:
        if flag == '1' and backlog:
            assert any(f'{PTW}#{n} skipped: blocked by {PTW}#1' in l for l in out), out
    if flag == '0':
        assert gh.calls == []


def test_project_4_signal_reads_nothing_when_no_slot_is_free(monkeypatch):
    """Quota: with the new-work slots full, the signal reads no blockers."""
    from tangentswarm import advance as A
    from test_advance import CascadeGate
    gh = fake_gh(set(), PTW)
    monkeypatch.setattr(blockers, '_gh', gh)
    monkeypatch.setattr(slots, 'live_claudes', lambda: 0)
    for n in range(slots.NEW_SLOTS + 2):
        slots.unstarted_add(700 + n, branch=f'b{n}', brief='', issue=900 + n, now=1)
    A.Cascade(g=CascadeGate(issues=[(40, board.BACKLOG)]), dry_run=True, out=lambda l: None).signal({})
    assert gh.calls == []
