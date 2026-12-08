"""tangentswarm #174 state matrix (tangentswarm #243): the empty-diff and shared-commit facts in
each place a card move runs the one MinBot check, and the watchdog fix for each reason.

The PRs: #611 (commits s1, s2) and #613, which merged #611's branch (s1, s2, c1). #611 owns
the shared work and #613 carries it. #612 has an empty diff. #7 shares nothing. No network:
every read and write is a fake.
"""
import pytest

from tangentswarm import advance as A, board, flow, gatechecks as G, watchdog

from test_carried import C1, H, S1, S2, S3, codex_pr, make_world, opr

PRS = [opr(611, S2, S1), opr(613, C1, S1, S2), opr(612, S3, changed=0), opr(7, H)]
HEADS = {611: S2, 613: C1, 612: S3, 7: H}
FACTS = {'owner': 611, 'carries': 613, 'empty': 612, 'normal': 7}

# (place the check runs, the PR's fact, the expected outcome)
STATE_MATRIX = [
    ('Auto Review', 'normal', 'to Ready'),
    ('Auto Review', 'owner', 'to Ready'),
    ('Auto Review', 'carries', 'held, names #611'),
    ('Auto Review', 'empty', 'to Needs Input'),
    ('Ready', 'normal', 'passes, stays in Ready'),
    ('Ready', 'owner', 'passes, stays in Ready'),
    ('Ready', 'carries', 'held, names #611'),
    ('Ready', 'empty', 'to Needs Input'),
    ('Staging pull', 'normal', 'pulled'),
    ('Staging pull', 'owner', 'pulled'),
    ('Staging pull', 'carries', 'held, names #611'),
    ('Staging pull', 'empty', 'to Needs Input'),
    ('hr-gate row 4', 'normal', 'passes'),
    ('hr-gate row 4', 'owner', 'passes'),
    ('hr-gate row 4', 'carries', 'fails, names #611'),
    ('hr-gate row 4', 'empty', 'fails, empty'),
]


def details(n):
    return codex_pr(n=n, head=HEADS[n], changed=0 if n == 612 else 3)


@pytest.mark.parametrize('place,fact,want', STATE_MATRIX)
def test_carried_matrix(place, fact, want, monkeypatch):
    w = make_world(monkeypatch)
    w['prs'] = PRS
    n = FACTS[fact]
    card = dict(number=n, head=HEADS[n], item=f'I{n}', draft=False)
    w['details'] = {n: details(n)}
    if place in ('Auto Review', 'Ready'):
        col = board.AUTO_REVIEW if place == 'Auto Review' else board.READY
        w['cols'] = {col: [card]}
        w['adv']().minbot_one(n)
        moves, said = w['moves'], ' '.join(w['out'])
        got = ('to Ready' if moves == [(f'I{n}', board.READY)] else
               'to Needs Input' if moves == [(f'I{n}', board.NEEDS_INPUT)] else
               'held, names #611' if not moves and '#611 has to land first' in said else
               'passes, stays in Ready' if not moves and 'passed the MinBot check' in said else said)
    elif place == 'Staging pull':
        f = flow.Flow(dry_run=False, out=lambda line: None, g=w['g'])
        keep = f.held_back([card])
        notes = ' '.join(f.notes)
        got = ('pulled' if keep == [card] else
               'to Needs Input' if w['moves'] == [(f'I{n}', board.NEEDS_INPUT)] else
               'held, names #611' if '#611 has to land first' in notes else notes)
    else:
        monkeypatch.setattr(A, 'codex_details', lambda gql, m, repo=A.REPO: details(m))
        pr = {'number': n, 'headRefOid': HEADS[n], 'comments': {'nodes': []}}
        ok, why = G.minbot_pass([], [('head', HEADS[n])], pr=pr)
        got = ('passes' if ok else 'fails, names #611' if '#611 has to land first' in why else
               'fails, empty' if A.EMPTY_WHY in why else why)
    assert got == want


# (the reason the stall notice gives, the fix the watchdog names)
FIX_MATRIX = [
    (f'MinBot check on head {S3[:8]}: {A.EMPTY_WHY} at {S3[:8]}',
     'answer the Needs Input question on #612: close it as superseded'),
    (A.carried_why([611]), 'land the PR that #612 names first (tangentswarm #174)'),
]


@pytest.mark.parametrize('why,fix', FIX_MATRIX)
def test_watchdog_fix_matrix(why, fix):
    assert watchdog.fix_for(612, why) == fix
