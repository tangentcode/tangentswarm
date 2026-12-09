"""tangentswarm #453 (platform #789): a needs_input report for a PR with no registry row.

At 5:41 PM ET on 2026-12-08 the report of platform #789 was refused "not in the registry and no
worktree under /home/memnar/ver has the head branch of PR #789" while GraphQL was rate-limited.
The question went on the ticket through the fallback, but the worker was not closed and
swarmbot got an exception. Now:

  - resume_resolve reads the PR branch through REST; a rate limit is never "no worktree";
  - slots.resolve falls back to the parked record with a session, then the worktree the report
    came from, then the folder of the PR branch, and its refusal names each lookup tried;
  - the needs_input tool sends its worktree with the lookup and the report;
  - a question that was posted is no exception for swarmbot.
"""
import json

import pytest

from tangentswarm import agent_report, board, gqlmeter, slots, worker_mcp as W
from tangentswarm import resume_resolve as rr

from test_resume_resolve import FakeHost, make_sp
from test_worktree_pr import board_g, on_copy, pr_node

NOT_FOUND_789 = "#789: not in the registry and no worktree under /h/ver has the head branch of PR #789"


class Refused(Exception):
    pass


class Sp:
    """swarm_parking: its own lookup refuses (or raises `first`); a live window by worktree."""
    Refused = Refused

    def __init__(self, first=None, live=None):
        self.first = first or Refused(NOT_FOUND_789)
        self.live = live or {}

    def resolve(self, host, key):
        raise self.first

    def pick_live_window(self, panes, *, key=None, pr=None, branch=None, wt=None):
        w = self.live.get(str(wt))
        return {'window': w} if w else None

    def canonical_window_name(self, wt, branch, pr, host=None):
        return f"mn-{pr}-{branch}"


class Host:
    def __init__(self, branch=None, error=None):
        self.branch, self.error, self.asked = branch, error, []

    def pr_branch(self, pr):
        self.asked.append(pr)
        if self.error:
            raise self.error
        return self.branch

    def panes(self):
        return []


def park_record(n, wt, session='sess-1', branch='feat'):
    with slots.update() as st:
        st['parked'][str(n)] = dict(session=session, pane='%9', worktree=str(wt), branch=branch)


# -- the lookup: REST, never a rate limit read as "no worktree" -------------------------------

def test_pr_branch_reads_rest_not_graphql(tmp_path):
    host = FakeHost(tmp_path, {'platform': [('swarm-app-draw-petri', 'swarm-app-draw-petri')]},
                    prs={('tangentcode/platform', '789'): 'swarm-app-draw-petri'})
    window, wt, branch, _ = rr.resolve(host, '789', make_sp(tmp_path))
    assert wt == str(tmp_path / 'platform.swarm-app-draw-petri') and branch == 'swarm-app-draw-petri'
    assert all(a[1] == 'api' for a in host.gh) and not any(a[1:3] == ('pr', 'view') for a in host.gh)


def test_a_rate_limit_raises_and_is_not_a_missing_worktree(tmp_path):
    """Failure path (class 3): a rate-limited read is no answer. It raises RateLimited after the
    backoff, so no caller records "no worktree" (and starts a second worker) for it."""
    host = FakeHost(tmp_path, {'platform': [('feat', 'feat')]}, prs={('tangentcode/platform', '789'): 'feat'})
    host.limited = True
    with pytest.raises(gqlmeter.RateLimited) as e:
        rr.resolve(host, '789', make_sp(tmp_path))
    assert rr.NOT_FOUND not in str(e.value) and host.sleeps  # the backoff ran (on the host's sleep)


# -- slots.resolve: the fallbacks ---------------------------------------------------------------

def test_a_parked_record_with_a_session_finds_the_worker(wt):
    park_record(789, wt)
    got = slots.resolve(Sp(live={str(wt): 'mn-789-swarm-app-draw-petri'}), Host(), 789)
    assert got == ('mn-789-swarm-app-draw-petri', str(wt), 'feat', None)


def test_a_parked_record_without_a_session_is_skipped_for_the_worktree_of_the_report(wt):
    park_record(789, '/nowhere/platform.gone', session='')
    got = slots.resolve(Sp(), Host(), 789, wt=str(wt))
    assert got == ('mn-789-feat', str(wt), 'feat', None)


def test_the_worktree_of_the_report_finds_the_worker_with_no_registry_row(wt):
    """The #789 case: no registry row, the lookup by PR branch failed, nothing parked. The
    worker's own worktree (from the needs_input tool) gives its window."""
    on_copy(wt)  # a speculative copy: the worktree's branch, as the report check reads it
    got = slots.resolve(Sp(live={str(wt): 'mn-789-feat'}), Host(), 789, wt=str(wt))
    assert got == ('mn-789-feat', str(wt), 'feat-v38', None)


def test_a_rate_limited_lookup_still_finds_the_worker_by_its_worktree(wt):
    limited = gqlmeter.RateLimited('GitHub rate limit after 4 tries: API rate limit exceeded')
    got = slots.resolve(Sp(first=limited), Host(error=limited), 789, wt=str(wt))
    assert got[1:3] == (str(wt), 'feat')


def test_a_parked_record_of_another_repo_with_the_same_number_is_not_used(wt, tmp_path):
    """Class 4: slots.json keys parked records by the bare number. tangentswarm #789 is not
    platform #789: its worktree is not a platform worktree, so it is skipped."""
    other = tmp_path / 'tangentswarm.feat'
    other.mkdir()
    park_record(789, other)
    with pytest.raises(Refused) as e:
        slots.resolve(Sp(), Host(), 789)
    assert str(other) in str(e.value) and 'not a platform worker worktree' in str(e.value)


def test_a_worktree_hint_outside_the_platform_worktrees_is_refused(wt, tmp_path):
    for bad in (str(tmp_path / 'tangentswarm.feat'), str(tmp_path / 'platform.gone'), str(tmp_path)):
        with pytest.raises(Refused, match='not a platform worker worktree'):
            slots.resolve(Sp(), Host(), 789, wt=bad)


def test_the_refusal_names_each_lookup_that_was_tried(wt):
    with pytest.raises(Refused) as e:
        slots.resolve(Sp(), Host(branch='other'), 789)
    text = str(e.value)
    assert rr.NOT_FOUND in text  # flow.no_worker still reads it as "no worktree"
    for part in ('registry and PR branch', 'parked record: none with a Claude session',
                 'worktree of the report: none given', 'folder of the PR branch: no folder'):
        assert part in text


def test_a_rate_limit_that_no_fallback_gets_past_is_raised_as_it_is(wt):
    """Class 3: a relay to a rate-limited PR must stay queued (Flow.to_worker), not be refused."""
    limited = gqlmeter.RateLimited('GitHub rate limit after 4 tries')
    with pytest.raises(gqlmeter.RateLimited):
        slots.resolve(Sp(first=limited), Host(error=limited), 789)


# -- the report carries the worktree to the daemon ------------------------------------------------

def test_the_needs_input_tool_sends_its_worktree_with_the_lookup_and_the_report(wt, monkeypatch):
    g = board_g(pr_node(7, 'feat', board.IN_PROGRESS))
    looked, sent = [], []
    monkeypatch.setattr(agent_report.Reporter, 'resolve',
                        lambda self, n, wt=None: looked.append((n, wt)) or ('mn-7-feat', wt, 'feat'))
    r = W.do_needs_input(wt, 7, 'Port 80 or 8080?', g=g,
                         accept=lambda *a, **k: sent.append((a, k)) or {'ok': True, 'queued': 'r1'})
    assert r['posted'] and looked == [(7, str(wt))]
    assert sent[0][0] == ('needs-input', 7, 'mn-7-feat') and sent[0][1]['worktree'] == str(wt)


def test_accept_queues_the_worktree_and_the_daemon_resolves_with_it(wt):
    queued = []
    out = agent_report.accept('needs-input', 7, 'mn-7-feat', question='Port 80 or 8080?', agent='needs_input tool',
                              worktree=str(wt), submit=lambda op, cmd, **req: queued.append(req) or {'queued': 'r1'})
    assert out['ok'] and queued[0]['worktree'] == str(wt)
    asked = []

    def resolve(pr, wt_=None):
        asked.append((pr, wt_))
        raise RuntimeError('stop here')
    rep = agent_report.Reporter(resolve=resolve)
    res = agent_report.execute(dict(queued[0], op='report'), reporter=rep)
    assert asked == [(7, str(wt))] and res['ok'] is False and 'stop here' in res['error']


def test_a_report_with_no_worktree_resolves_as_before():
    asked = []
    rep = agent_report.Reporter(resolve=lambda pr: asked.append(pr) or ('w', '/x', 'b'))
    assert rep.resolve(7) == ('w', '/x', 'b') and asked == [7]


# -- swarmbot: only a question that was not posted is an exception --------------------------------

class Rep(agent_report.Reporter):
    def __init__(self, posted, owned):
        super().__init__(g={}, owner=lambda text, key, pr=None: owned.append((key, text)) or True)
        self.posted = posted

    def post(self, *a, **k):
        return self.posted


@pytest.mark.parametrize('posted', [True, None])
def test_a_posted_question_is_not_an_exception_for_swarmbot(wt, monkeypatch, posted):
    owned, logged = [], []
    monkeypatch.setattr(agent_report, 'log', lambda *a, **k: logged.append((a, k)))
    why = f'RuntimeError: {NOT_FOUND_789}; worktree of the report: none given'
    ok, lines = agent_report.ask_anyway({}, wt, 789, [765], 'ITEM', 'Which?', why, reporter=Rep(posted, owned))
    assert ok is posted and owned == []
    assert logged and logged[0][0][0] == 'needs-input report path failed' and 'worktree of the report' in \
        json.dumps(logged[0][1]['detail'])


def test_a_question_that_could_not_be_posted_goes_to_swarmbot_with_what_was_tried(wt, monkeypatch):
    owned = []
    monkeypatch.setattr(agent_report, 'log', lambda *a, **k: None)
    why = f'{NOT_FOUND_789}; worktree of the report: none given'
    ok, _ = agent_report.ask_anyway({}, wt, 789, [765], 'ITEM', 'Which?', why, reporter=Rep(False, owned))
    assert ok is False and len(owned) == 1
    assert 'could NOT be posted' in owned[0][1] and 'worktree of the report: none given' in owned[0][1]


# -- Codex on #458: the live window comes from this repo's panes only ------------------------------

class RealPick(Sp):
    """Sp with swarm_parking's real pick_live_window (it matches by bare PR number)."""

    def pick_live_window(self, panes, **kw):
        from tangentswarm import swarm_parking
        return swarm_parking.pick_live_window(panes, **kw)


class PaneHost(Host):
    def __init__(self, panes, **kw):
        super().__init__(**kw)
        self._panes = panes

    def panes(self):
        return list(self._panes)


def pane(window, path):
    return {'session': 'agents', 'window': window, 'path': str(path), 'pane': '%1'}


@pytest.mark.parametrize('how', ['hint', 'parked', 'folder'])
def test_a_fallback_never_picks_another_repos_window_with_the_same_pr_number(wt, tmp_path, how):
    """Class 4: methodology #789 runs in meth-789-other (it sorts before mn-789-feat). Each
    fallback for platform #789 gives the platform window, never the methodology one."""
    meth = tmp_path / 'methodology.other'
    meth.mkdir()
    if how == 'parked':
        park_record(789, wt)
    panes = [pane('meth-789-other', meth), pane('mn-789-feat', wt)]
    got = slots.resolve(RealPick(), PaneHost(panes, branch='feat'), 789, wt=str(wt) if how == 'hint' else None)
    assert got[:2] == ('mn-789-feat', str(wt))
    # with only the other repo's window live, the platform PR gets its canonical name
    got = slots.resolve(RealPick(), PaneHost(panes[:1], branch='feat'), 789, wt=str(wt) if how == 'hint' else None)
    assert got[:2] == ('mn-789-feat', str(wt))
