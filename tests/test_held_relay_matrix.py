"""tangentswarm #599: a kept closing-link relay is judged again before it goes in.

tangentstorm/b4#63 (a Dependabot bump) got "cannot leave Auto Review: ... no closing link" at
17:39 UTC on 2026-12-14, after #576 (deployed the night before) exempted Dependabot PRs. The
relay was not new: boardflow.back_to_rework kept it at 00:10 UTC (parking.hold_wake: no Claude
took it), before #576, and parking.retry_held sent it 17 hours later to the worker that the idle
sweep started. Now retry_held reads the PR again and drops a closing-link relay whose reason
went away (a Dependabot author, or a closing link added), and keeps one that it cannot judge.

State matrix (AGENTS.md, #243). This change is in parking.retry_held, not in a board-flow file;
the held relays come from the Auto Review rework (boardflow, Project 6 and advance, Project 4)
and the plain Ready merge (readymerge, Project 6). The cells: the board (Project 4, Project 6),
the column the relay came from (Auto Review, Ready), the author (Dependabot by each of its
three names, a person), the closing link (none, one), the PR read (ok, failed, no closing
field), and a live worker or none. The changed code reads no feature flag. Each MATRIX row is one
reachable cell.
"""
import pytest

from tangentswarm import board, parking, readymerge as R

P6 = 'tangentstorm/b4'
P4 = 'tangentcode/platform'
H = '2cff843d' + 'a' * 32
REST = {'login': 'dependabot[bot]'}
CLI = {'login': 'app/dependabot'}
GQL = {'__typename': 'Bot', 'login': 'dependabot'}
PERSON = {'__typename': 'User', 'login': 'tangentstorm'}
NONE = {'nodes': []}
ONE = {'nodes': [{'number': 12}]}


def auto_review(repo, n):
    return R.closing_text(repo, n, H, board.AUTO_REVIEW)


def ready(repo, n):
    """The plain Ready merge's send-back text of a PR with no closing link (readymerge)."""
    return (f"{R.NO_CLOSING}: the plain Ready merge cannot merge {H[:8]}; add a closing line for the "
            "issue it builds (for example \"Closes #N\") to the PR body, then follow your brief")


def pr(author, closes):
    out = {'state': 'OPEN', 'headRefOid': H, 'closingIssuesReferences': closes}
    if author is not None:
        out['author'] = author
    return out


def fail(repo, n):
    raise RuntimeError('HTTP 502')


def run(read, sent=None, live=True, woke=None):
    """One retry_held pass with a live (or no) worker; read(repo, n) is the PR read now."""
    sent = [] if sent is None else sent
    calls = []

    def reads(repo, n):
        calls.append((repo, n))
        return read(repo, n)
    gate = lambda r, k, x: parking.relay_wanted(r, k, x, read=reads)
    done, left = parking.retry_held(
        wake_fn=lambda p: (woke.append(p) if woke is not None else None) or (True, 'resumed'),
        tell_fn=lambda r, n, b, t: sent.append((r, n, t)) or (True, 'sent'),
        gate=lambda r, n: None, live_fn=lambda r, b: live, relay_gate=gate, out=lambda s: None)
    return done, left, sent, calls


SENT, DROPPED, KEPT = 'sent', 'dropped', 'kept'
MATRIX = [
    # (cell, repo, relay, read of the PR now, outcome)
    ('p6 auto review: dependabot (GraphQL name), no link', P6, auto_review, lambda r, n: pr(GQL, NONE), DROPPED),
    ('p6 auto review: dependabot (REST name), no link', P6, auto_review, lambda r, n: pr(REST, NONE), DROPPED),
    ('p6 auto review: dependabot (gh CLI name), no link', P6, auto_review, lambda r, n: pr(CLI, NONE), DROPPED),
    ('p6 auto review: a person, no link', P6, auto_review, lambda r, n: pr(PERSON, NONE), SENT),
    ('p6 auto review: a person, a link added since', P6, auto_review, lambda r, n: pr(PERSON, ONE), DROPPED),
    ('p6 auto review: a read with no author, no link', P6, auto_review, lambda r, n: pr(None, NONE), SENT),
    ('p6 auto review: the read failed', P6, auto_review, fail, KEPT),
    ('p6 auto review: the read is empty', P6, auto_review, lambda r, n: {}, KEPT),
    ('p6 ready: dependabot, no link', P6, ready, lambda r, n: pr(GQL, NONE), DROPPED),
    ('p6 ready: a person, no link', P6, ready, lambda r, n: pr(PERSON, NONE), SENT),
    ('p6 ready: the read failed', P6, ready, fail, KEPT),
    ('p4 auto review: dependabot, no link', P4, auto_review, lambda r, n: pr(REST, NONE), DROPPED),
    ('p4 auto review: a person, no link', P4, auto_review, lambda r, n: pr(PERSON, NONE), SENT),
    ('p4 auto review: a person, a link added since', P4, auto_review, lambda r, n: pr(PERSON, ONE), DROPPED),
    ('p4 auto review: the read failed', P4, auto_review, fail, KEPT),
]


@pytest.mark.parametrize('cell,repo,relay,read,outcome', MATRIX, ids=[m[0] for m in MATRIX])
def test_held_closing_relay_matrix(cell, repo, relay, read, outcome):
    text = relay(repo, 63)
    parking.hold_wake(repo, 63, 'dependabot/npm_and_yarn/x', text=text)
    done, left, sent, calls = run(read)
    assert calls == [(repo, 63)]
    if outcome == SENT:
        assert sent == [(repo, 63, text)] and left == 0
    elif outcome == DROPPED:
        assert sent == [] and left == 0 and done == [f'{repo}#63']
    else:  # KEPT: no verdict, no send, the relay waits for the next pass
        assert sent == [] and done == [] and left == 1
        assert [t['text'] for t in parking.pending()[f'{repo}#63']['texts']] == [text]


def test_the_b4_63_relay_kept_before_576_is_not_sent_to_the_sweep_worker():
    """The pin of the issue: the kept text, as it was sent at 17:39 UTC."""
    text = ("Coordinator: tangentstorm/b4#63 cannot leave Auto Review: the PR body lists no issue that it "
            "closes (no closing link), so the swarm cannot merge it (head 2cff843d). Add a closing line for "
            "the issue that this PR builds to the PR body, for example \"Closes #N\" (or \"Closes OWNER/REPO#N\" "
            "for an issue in another repo). Then follow your brief for the next review.")
    assert text == auto_review(P6, 63)  # the same text as closing_text gives today
    parking.hold_wake(P6, 63, 'dependabot/npm_and_yarn/mcp-b4i/ip-address-10.7.5', text=text)
    done, left, sent, _ = run(lambda r, n: pr(GQL, NONE))
    assert sent == [] and left == 0


def test_a_dropped_relay_with_no_live_worker_is_dropped_at_the_idle_read(monkeypatch):
    """b4 #64-#66 sat with a kept closing relay and no worker: the idle pass drops it, so no
    later worker gets it."""
    monkeypatch.setattr(parking, 'IDLE_GATE_EVERY', 1800)
    parking.hold_wake(P6, 64, 'dependabot/x', text=auto_review(P6, 64))
    done, left, sent, calls = run(lambda r, n: pr(GQL, NONE), live=False)
    assert calls == [(P6, 64)] and sent == [] and left == 0


def test_no_wake_when_every_kept_relay_was_dropped(tmp_path):
    from test_parking import park_row, worktree
    park_row(worktree(tmp_path), repo=P6, pr='63', branch='fix-x')
    parking.hold_wake(P6, 63, 'fix-x', text=auto_review(P6, 63))
    woke = []
    done, left, sent, _ = run(lambda r, n: pr(GQL, NONE), woke=woke)
    assert woke == [] and sent == [] and left == 0


def test_other_relays_are_sent_in_order_with_no_pr_read():
    parking.hold_wake(P6, 63, 'b', text='first')
    parking.hold_wake(P6, 63, 'b', text='second')
    done, left, sent, calls = run(lambda r, n: 1 / 0)
    assert calls == [] and [t for _, _, t in sent] == ['first', 'second'] and left == 0


def test_a_closing_relay_is_dropped_and_the_other_relays_still_go_in():
    parking.hold_wake(P6, 63, 'b', text='first')
    parking.hold_wake(P6, 63, 'b', text=auto_review(P6, 63))
    parking.hold_wake(P6, 63, 'b', text='last')
    done, left, sent, calls = run(lambda r, n: pr(GQL, NONE))
    assert [t for _, _, t in sent] == ['first', 'last'] and left == 0 and done == [f'{P6}#63']


def test_the_pr_is_read_once_for_two_closing_relays(monkeypatch):
    """The default gate (no relay_gate): one PR read for all the kept relays of a record."""
    parking.hold_wake(P6, 63, 'b', text=auto_review(P6, 63))
    parking.hold_wake(P6, 63, 'b', text=ready(P6, 63))
    calls = []
    monkeypatch.setattr(parking, '_closing_read', lambda r, n: calls.append((r, n)) or pr(GQL, NONE))
    parking.retry_held(tell_fn=lambda *a: 1 / 0, wake_fn=lambda p: 1 / 0, gate=lambda r, n: None,
                       live_fn=lambda r, b: True, out=lambda s: None)
    assert calls == [(P6, 63)] and parking.pending() == {}


def test_a_failed_read_sends_nothing_and_keeps_every_relay():
    """AGENTS.md class 3: no verdict on a failed read; the next pass judges it."""
    parking.hold_wake(P6, 63, 'b', text='first')
    parking.hold_wake(P6, 63, 'b', text=auto_review(P6, 63))
    done, left, sent, _ = run(fail)
    assert sent == [] and done == [] and left == 1
    assert len(parking.pending()[f'{P6}#63']['texts']) == 2
    done, left, sent, _ = run(lambda r, n: pr(PERSON, NONE))  # the read works now
    assert [t for _, _, t in sent] == ['first', auto_review(P6, 63)] and left == 0


def test_the_same_number_in_two_repos_is_judged_by_its_own_read():
    """AGENTS.md class 4: b4#63 by Dependabot and platform#63 by a person."""
    parking.hold_wake(P6, 63, 'b', text=auto_review(P6, 63), now=1)
    parking.hold_wake(P4, 63, 'b', text=auto_review(P4, 63), now=2)
    reads = {P6: pr(GQL, NONE), P4: pr(PERSON, NONE)}
    done, left, sent, calls = run(lambda r, n: reads[r])
    assert sorted(calls) == sorted([(P6, 63), (P4, 63)])
    assert sent == [(P4, 63, auto_review(P4, 63))] and left == 0


def test_a_relay_kept_while_the_pass_drops_the_others_is_not_lost():
    """AGENTS.md classes 2 and 5: a relay that hold_wake adds during the pass stays kept."""
    parking.hold_wake(P6, 63, 'b', text=auto_review(P6, 63))

    def read(r, n):
        parking.hold_wake(P6, 63, 'b', text='a new relay')  # another writer, mid-pass
        return pr(GQL, NONE)
    done, left, sent, _ = run(read)
    assert sent == [] and done == [] and left == 1
    assert [t['text'] for t in parking.pending()[f'{P6}#63']['texts']] == ['a new relay']
    done, left, sent, _ = run(lambda r, n: 1 / 0)
    assert [t for _, _, t in sent] == ['a new relay'] and left == 0


def test_a_duplicate_closing_relay_is_dropped_once():
    """AGENTS.md class 5: the same relay kept twice is kept once (#335) and dropped once."""
    text = auto_review(P6, 63)
    assert parking.hold_wake(P6, 63, 'b', text=text) is True
    assert parking.hold_wake(P6, 63, 'b', text=text) is False
    done, left, sent, calls = run(lambda r, n: pr(GQL, NONE))
    assert sent == [] and left == 0 and calls == [(P6, 63)]
    assert run(lambda r, n: 1 / 0)[1:] == (0, [], [])
