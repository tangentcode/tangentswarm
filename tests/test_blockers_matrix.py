"""tangentswarm #189 state matrix (#243): the blocked_by hold in both Backlog pickers. Rows:
Project 4 (the cascade signal) and Project 6 (the Backlog pull); Backlog empty, partly full
(some slots free) and full (no slot free); blockers none, some and all; the SWARM_BLOCKED_BY
flag on and off. No network: gh and GitHub are fakes."""
import json

import pytest

from tangentswarm import blockers, board, p6merge, slots, spool

PTW, TS = 'tangentcode/platform', 'tangentcode/tangentswarm'


@pytest.fixture(autouse=True)
def caps(monkeypatch):
    """Codex on PR #324 (AGENTS.md, #321): no row may assume a configured default. The caps
    are set here, and each Project 4 row names its FREE Claude slots relative to the cap set."""
    from tangentswarm import cursor_workers
    monkeypatch.setattr(slots, 'MAX_CLAUDES', 10)
    monkeypatch.setattr(slots, 'NEW_SLOTS', 3)
    monkeypatch.setattr(slots, 'NEW_SLOTS_SHORT', 4)
    monkeypatch.setattr(cursor_workers, 'MAX_AGENTS', 2)
    return {'claudes': 10, 'new_short': 4}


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


# (backlog, blocked issues, free Claude slots under the cap, flag, expected START_CLAUDE picks)
P4_MATRIX = [
    ((), (), 2, '1', []),                         # Backlog empty
    ((40, 41, 42), (), 2, '1', [40, 41]),         # partly full: 2 slots under the cap
    ((40, 41, 42), (40,), 2, '1', [41, 42]),      # the blocked one is passed over
    ((40, 41, 42), (40, 41, 42), 2, '1', []),     # every issue blocked
    ((40, 41, 42, 43, 44, 45), (41,), 2, '1', [40, 42]),  # full Backlog
    ((40, 41, 42), (40,), 2, '0', [40, 41]),      # flag off: no hold
]


@pytest.mark.parametrize('backlog,blocked,free,flag,want', P4_MATRIX)
def test_project_4_signal_matrix(monkeypatch, caps, backlog, blocked, free, flag, want):
    from tangentswarm import advance as A
    from test_advance import CascadeGate
    monkeypatch.setenv('SWARM_BLOCKED_BY', flag)
    gh = fake_gh(set(blocked), PTW)
    monkeypatch.setattr(blockers, '_gh', gh)
    assert free < caps['new_short']  # the Claude cap, not the new-work target, limits the picks
    monkeypatch.setattr(slots, 'live_claudes', lambda: caps['claudes'] - free)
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


# -- Codex on PR #324: the Project 4 scan is bounded by the picks, never the whole Backlog --------

def test_project_4_reads_no_further_than_the_free_slots(monkeypatch):
    """One tcode slot and a Backlog of six: one read, one pick (before the fix: six reads)."""
    from tangentswarm import advance as A
    from test_advance import CascadeGate
    gh = fake_gh(set(), PTW)
    monkeypatch.setattr(blockers, '_gh', gh)
    monkeypatch.setattr(slots, 'live_claudes', lambda: slots.MAX_CLAUDES - 1)
    A.Cascade(g=CascadeGate(issues=[(n, board.BACKLOG) for n in range(40, 46)]), dry_run=False,
              out=lambda l: None).signal({})
    assert len(gh.calls) == 1
    assert sorted(json.loads(p.read_text())['issue'] for p in spool.SPOOL.glob('*.req.json')) == [40]


def test_project_4_reads_past_a_blocked_one_only_as_far_as_needed(monkeypatch):
    from tangentswarm import advance as A
    from test_advance import CascadeGate
    gh = fake_gh({40}, PTW)
    monkeypatch.setattr(blockers, '_gh', gh)
    monkeypatch.setattr(slots, 'live_claudes', lambda: slots.MAX_CLAUDES - 1)
    A.Cascade(g=CascadeGate(issues=[(n, board.BACKLOG) for n in range(40, 46)]), dry_run=False,
              out=lambda l: None).signal({})
    assert len(gh.calls) == 2
    assert sorted(json.loads(p.read_text())['issue'] for p in spool.SPOOL.glob('*.req.json')) == [41]


def test_project_4_cloud_lookahead_reads_up_to_the_first_cloud_eligible_issue(monkeypatch):
    """tcode is full and one cloud slot is free: the scan passes local-only issues and stops at
    the first unblocked cloud-eligible one."""
    from tangentswarm import advance as A, cursor_workers as CW
    from test_advance import CascadeGate
    gh = fake_gh({50}, PTW)
    monkeypatch.setattr(blockers, '_gh', gh)
    local = [(40 + i, board.BACKLOG, {'labels': ['fast-track', 'needs-tcode']}) for i in range(2)]
    ft = [(n, board.BACKLOG, {'labels': ['fast-track']}) for n in (50, 51, 52, 53)]
    monkeypatch.setattr(slots, 'live_claudes', lambda: slots.MAX_CLAUDES)  # tcode is full
    monkeypatch.setattr(slots, 'start_plan', lambda *a: (1, 4))  # one free new-work slot
    monkeypatch.setattr(CW, 'enabled', lambda: True)
    A.Cascade(g=CascadeGate(issues=local + ft), dry_run=False, out=lambda l: None).signal({})
    reqs = [json.loads(p.read_text()) for p in spool.SPOOL.glob('*.req.json')]
    assert [(r['issue'], r.get('cloud')) for r in reqs] == [(51, True)]
    assert len(gh.calls) == 4  # #40, #41, #50 (blocked), #51; never #52 or #53


def test_project_4_with_no_capacity_reads_nothing_and_says_so(monkeypatch):
    from tangentswarm import advance as A
    from test_advance import CascadeGate
    gh = fake_gh(set(), PTW)
    monkeypatch.setattr(blockers, '_gh', gh)
    monkeypatch.setattr(slots, 'live_claudes', lambda: slots.MAX_CLAUDES)  # the Claude cap is used
    out = []
    A.Cascade(g=CascadeGate(issues=[(40, board.BACKLOG)]), dry_run=False, out=out.append).signal({})
    assert gh.calls == [] and any('no capacity' in l for l in out), out


def test_a_rate_limit_stops_the_scan(monkeypatch, tmp_path):
    """Neighbor case: each later read would wait out the backoff and fail too."""
    from tangentswarm import gqlmeter
    calls = []

    def gh(argv):
        calls.append(argv)
        raise gqlmeter.RateLimited('API rate limit exceeded')
    monkeypatch.setattr(blockers, 'BACKOFF', ())
    monkeypatch.setattr(blockers, '_gh', gh)
    out = []
    got = blockers.unblocked([{'number': n} for n in (1, 2, 3)], lambda i: TS, path=tmp_path / 'bb.json',
                             out=out.append)
    assert got == [] and len(calls) == 1 and '3 issue(s) wait for the next pass' in out[0]
    with pytest.raises(blockers.Blocked, match='could not be read'):  # the launch holds, never crashes
        blockers.check(TS, 1, path=tmp_path / 'bb.json')
