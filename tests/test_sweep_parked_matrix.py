"""tangentswarm #547: the idle sweep and a parked worker. A parked session is not a live worker:
an In Progress card whose worker is parked, with no live Claude, is resumed. The state matrix:
each column x the worker state x the board (Project 4 with a staging site, Project 6 with
none). Every board read, resume and worker start is a fake: no network, no tmux."""
import itertools
import pytest

from tangentswarm import board, brief, parking, slots, sweep

from pairwise import pairs

PLAT = 'tangentcode/platform'
TS = 'tangentcode/tangentswarm'
NOW = 1_800_000_000.0
H = 3600
IDLE = sweep.IDLE_HOURS * H   # the configured idle time: never a number in a test
WORKERS = LIVE, PARKED, COMING, NONE = 'live', 'parked', 'coming', 'none'


def card(n, repo=PLAT, col=board.IN_PROGRESS, quiet=None, draft=False, labels=(), branch=None, reviews=1,
         mergeable='MERGEABLE', head='a' * 40):
    quiet = 4 * IDLE if quiet is None else quiet
    return dict(board=4 if repo == PLAT else 6, repo=repo, n=n, col=col, draft=draft, branch=branch or f'b{n}',
                head=head, url=f'https://github.com/{repo}/pull/{n}', created=NOW - 10 * IDLE - quiet,
                updated=NOW - quiet, reviews=reviews, mergeable=mergeable, labels=set(labels),
                issues=[(n + 1000, 'An issue')], issue_labels=set())


def picked(c, worker):
    """The rules the sweep picks card c by, for a worker in the given state."""
    live = {(sweep._name(c['repo']), c['branch'])} if worker == LIVE else set()
    parked = lambda x: worker in (PARKED, COMING)   # noqa: E731  a queued resume has a parked session too
    waiting = lambda x: worker == COMING            # noqa: E731
    args = ([c], live, parked, waiting, NOW)
    return [rule for _, rule, _ in sweep.pick(*args) + sweep.pick_parked(*args)]


COLS = list(board.COLUMNS) + [board.DEFERRED]   # every column of the board

# (column, worker state, repo) -> the rules that pick it. Every cell not listed here picks nothing.
RESUMED = {(board.IN_PROGRESS, PARKED, PLAT): ['parked'], (board.IN_PROGRESS, PARKED, TS): ['parked'],
           (board.IN_PROGRESS, NONE, PLAT): ['in-progress'], (board.IN_PROGRESS, NONE, TS): ['in-progress']}
STATE_MATRIX = [(col, worker, repo, RESUMED.get((col, worker, repo), []))
                for col, worker, repo in itertools.chain(
                    itertools.product([board.IN_PROGRESS], WORKERS, (PLAT, TS)),
                    pairs([c for c in COLS if c != board.IN_PROGRESS], WORKERS, (PLAT, TS)))
                if not (repo == TS and col == board.STAGING)]   # Project 6 has no staging site


@pytest.mark.parametrize('col, worker, repo, want', STATE_MATRIX)
def test_only_an_in_progress_card_with_no_live_worker_is_picked(col, worker, repo, want):
    assert picked(card(735, repo=repo, col=col), worker) == want


def test_the_stuck_platform_prs_are_picked_for_a_resume():
    """platform #735, #736, #782, #821, #915: In Progress, a bash-only window, a parked session."""
    cards = [card(n) for n in (735, 736, 782, 821, 915)]
    got = sweep.pick_parked(cards, set(), lambda c: True, lambda c: False, NOW)
    assert [(c['n'], rule) for c, rule, _ in got] == [(n, 'parked') for n in (735, 736, 782, 821, 915)]
    assert all('its worker is parked and no Claude runs' in why for _, _, why in got)
    assert sweep.pick(cards, set(), lambda c: True, lambda c: False, NOW) == []  # never a second worker


@pytest.mark.parametrize('change, want', [
    (dict(quiet=IDLE / 2), []),                       # active less than the idle time ago
    (dict(quiet=IDLE), ['parked']),
    (dict(labels=('blocked',)), []),                  # an intentional hold
    (dict(labels=('parked',)), ['parked']),           # #870: the GitHub label is no hold
    (dict(draft=True, reviews=0), ['parked']),        # a draft: still one resume, not a new worker
    (dict(mergeable='CONFLICTING'), ['parked']),
])
def test_a_parked_in_progress_card_waits_for_the_idle_time_and_respects_a_hold(change, want):
    assert picked(card(735, **change), PARKED) == want


@pytest.mark.parametrize('col', [c for c in COLS if c not in sweep.HOLD_COLS])
@pytest.mark.parametrize('repo', [PLAT, TS])
def test_an_idle_draft_with_no_pre_check_and_a_parked_worker_is_resumed_in_any_work_column(col, repo):
    """platform #835 with the fast pass (tangentswarm #367): every idle worker is parked in
    seconds, so the idle draft has a parked session. It is resumed; it gets no second worker."""
    c = card(835, repo=repo, col=col, draft=True, reviews=0)
    assert picked(c, PARKED) == ['parked'] and picked(c, LIVE) == [] and picked(c, COMING) == []
    assert picked(c, NONE) == ['draft']


@pytest.mark.parametrize('col', sweep.HOLD_COLS)
def test_a_parked_worker_of_a_card_in_a_hold_column_stays_parked(col):
    assert picked(card(835, col=col, draft=True, reviews=0), PARKED) == []


def test_a_live_claude_of_another_repo_on_the_same_branch_does_not_count():
    """Class 4: the live test is by repo name and branch."""
    c = card(12, repo=TS, branch='fix-x')
    args = (lambda x: True, lambda x: False, NOW)
    assert sweep.pick_parked([c], {('platform', 'fix-x')}, *args) != []
    assert sweep.pick_parked([c], {('tangentswarm', 'fix-x')}, *args) == []


# -- the parked test -------------------------------------------------------------------------------

def test_a_fast_pass_park_row_counts_as_parked_by_repo_and_branch():
    """platform #915: parked by the fast pass, so only the park record knew it (no slots.json
    record, no registry window). The sweep called it "no worker" and would start a second one."""
    parking.append('park', session='s1', pane='%691', window='mn-915-x', cwd='/v/platform.x', branch='b915',
                   repo=PLAT, pr='')
    parked = sweep.parked_test(st={'parked': {}}, windows={})
    assert parked(card(915)) and not parked(card(916))
    assert not parked(card(915, repo=TS))            # class 4: the same branch name in another repo
    parking.mark_live('/v/platform.x', 'resumed')
    assert not sweep.parked_test(st={'parked': {}}, windows={})(card(915))


# -- the resume ------------------------------------------------------------------------------------

@pytest.fixture
def briefs(monkeypatch, tmp_path):
    monkeypatch.setattr(brief, 'BRIEF_DIR', tmp_path / 'briefs')
    return tmp_path / 'briefs'


def test_a_platform_resume_goes_in_the_revive_queue_with_the_brief(briefs):
    c = card(735)
    ok, note = sweep.start_or_resume(c, 'parked', 'In Progress with a parked worker and no live Claude, idle 99.0 h')
    assert ok and 'queued' in note
    rec = slots.load()['queued']['735']
    path = str(briefs / 'sweep-platform-735.md')
    assert rec['branch'] == 'b735' and rec['relay'] == path and path in rec['text']
    assert 'PR #735' in rec['text'] and 'idle sweep' in rec['why']
    assert slots.one_line(rec['text']) == rec['text']       # one line: a newline would submit twice
    assert slots.load()['unstarted'] == {}                  # a resume, never a second worker
    assert 735 in slots.waiting()                           # so the next sweep leaves it alone
    assert sweep.waiting_test()(c)


def test_a_project_6_resume_goes_to_revive_p6_with_the_branch_of_the_board_read(briefs):
    seen = []

    def revive(repo, n, text, out=print, branch_of=None):
        seen.append((repo, n, branch_of(repo, n)))
        out(f"sent to the live Claude of {repo}#{n}")
        return 0
    c = card(547, repo=TS, branch='fix-x')
    ok, note = sweep.resume(c, briefs / 'b.md', 'why', revive_p6=revive, can_resume=lambda c: True,
                            starter=lambda c, path: pytest.fail('a worker start next to a parked session'))
    assert ok and seen == [(TS, 547, 'fix-x')] and 'sent' in note


def test_a_refused_project_6_resume_is_not_a_success(briefs):
    """Class 3: the outcome, not the attempt."""
    def revive(repo, n, text, out=print, branch_of=None):
        out(f"refused: {repo}#{n}: the parked session was not resumed")
        return 1
    ok, note = sweep.resume(card(547, repo=TS), briefs / 'b.md', 'why', revive_p6=revive, can_resume=lambda c: True)
    assert not ok and 'refused' in note


def test_a_project_6_card_with_no_session_to_resume_gets_a_worker_start(briefs):
    started = []
    ok, note = sweep.resume(card(547, repo=TS), briefs / 'b.md', 'why', can_resume=lambda c: False,
                            revive_p6=lambda *a, **k: pytest.fail('a resume with no session'),
                            starter=lambda c, path: (started.append((c['n'], path)) or (True, 'tslaunch queued')))
    assert ok and started == [(547, briefs / 'b.md')] and 'cannot be resumed' in note


def test_p6_can_resume_needs_a_worktree_and_a_transcript(tmp_path):
    c = card(547, repo=TS, branch='fix-x')
    assert not sweep.p6_can_resume(c)                          # no record
    wt = tmp_path / 'tangentswarm.fix-x'
    parking.append('park', session='s1', pane='%7', window='swarm-547-fix-x', cwd=str(wt), branch='fix-x', repo=TS)
    assert not sweep.p6_can_resume(c)                          # a record, but the worktree is gone
    wt.mkdir()
    t = parking.transcript(str(wt), 's1')
    t.parent.mkdir(parents=True)
    t.write_text('{}\n')
    assert sweep.p6_can_resume(c)
    assert not sweep.p6_can_resume(card(547, repo=PLAT, branch='fix-x'))   # class 4


def test_a_repo_with_no_worker_path_is_refused(briefs):
    ok, note = sweep.resume(card(1, repo='tangentcode/other'), briefs / 'b.md', 'why')
    assert not ok and 'no worker start path' in note


# -- act: the recheck right before the resume --------------------------------------------------------

def parked_pick(c):
    return [(c, 'parked', 'In Progress with a parked worker and no live Claude, idle 9.0 h')]


def test_a_worker_that_runs_again_before_the_resume_is_not_resumed_and_no_try_is_counted():
    """Class 1: a relay resumed the worker between the picks and the resume."""
    c, d, said, calls = card(735), {'prs': {}}, [], []
    got = sweep.act(parked_pick(c), d, NOW, out=said.append, starter=lambda *a: calls.append(a) or (True, 'x'),
                    busy=lambda c: 'a Claude runs on its branch now')
    assert got == [] and calls == [] and d['prs'] == {}
    assert 'a Claude runs on its branch now' in said[-1] and 'no start' in said[-1]
    got = sweep.act(parked_pick(c), d, NOW, out=said.append, starter=lambda *a: calls.append(a) or (True, 'x'),
                    busy=lambda c: None)
    assert got == [f'{PLAT}#735'] and len(calls) == 1 and d['prs'][f'{PLAT}#735']['tries'] == 1


def test_the_recheck_is_only_for_a_parked_pick():
    c, d, calls = card(741), {'prs': {}}, []
    sweep.act([(c, 'in-progress', 'why')], d, NOW, out=lambda s: None,
              starter=lambda *a: calls.append(a) or (True, 'x'), busy=lambda c: pytest.fail('read for a new worker'))
    assert len(calls) == 1


def test_busy_now_reads_the_live_claudes_and_the_waiting_workers():
    c = card(735)
    assert sweep.busy_now(c, live=set(), waiting=lambda c: False) is None
    assert 'runs on its branch' in sweep.busy_now(c, live={('platform', 'b735')}, waiting=lambda c: False)
    assert 'on its way' in sweep.busy_now(c, live=set(), waiting=lambda c: True)
    assert sweep.busy_now(c, live={('tangentswarm', 'b735')}, waiting=lambda c: False) is None  # class 4


def test_a_failed_resume_is_a_needs_worker_line_and_is_tried_again_up_to_the_cap():
    """Class 3: a failed resume records a try, not a success; after MAX_TRIES a person is told."""
    c, d, said = card(735), {'prs': {}}, []
    for i in range(sweep.MAX_TRIES + 1):
        got = sweep.act(parked_pick(c), d, NOW + i * 2 * IDLE, out=said.append, idle=IDLE,
                        starter=lambda *a: (False, 'refused: no rework slot'))
        assert got == []
    assert [s.split()[1] for s in said] == ['NEEDS_WORKER'] * sweep.MAX_TRIES + ['GAVE_UP']


# -- run: park the exited windows first, then pick -------------------------------------------------

def item(n, repo, col):
    return {'id': f'I{n}', 'fieldValueByName': {'name': col, 'optionId': 'o'},
            'content': {'__typename': 'PullRequest', 'number': n, 'state': 'OPEN', 'isDraft': True,
                        'createdAt': '2026-01-01T00:00:00Z', 'updatedAt': '2026-01-01T00:00:00Z',
                        'headRefName': f'b{n}', 'headRefOid': 'a' * 40, 'mergeable': 'MERGEABLE',
                        'url': f'https://github.com/{repo}/pull/{n}', 'repository': {'nameWithOwner': repo},
                        'labels': {'nodes': []}, 'reviews': {'totalCount': 2},
                        'closingIssuesReferences': {'nodes': []}}}


def gql_of(items):
    def gql(q, org=None, n=None, c=None, **kw):
        nodes = [it for b, it in items if b == n]
        return {'organization': {'projectV2': {'items': {'nodes': nodes, 'pageInfo': {'hasNextPage': False}}}}}
    return gql


def test_run_parks_the_exited_windows_first_and_then_resumes_their_cards(monkeypatch):
    """The whole path for platform #735 and tangentswarm #547: the exited window gets its park
    record in this sweep, the parked test sees it, and the card is resumed, not started."""
    b4 = next(b for b in board.BOARDS if PLAT in b.repos)
    b6 = next(b for b in board.BOARDS if TS in b.repos)
    order, starts = [], []

    def exited(dry=False, out=print):
        order.append('exited')
        parking.append('park', session='s1', pane='%1', window='mn-735-x', cwd='/v/platform.x', branch='b735', repo=PLAT)
        parking.append('park', session='s2', pane='%2', window='swarm-547-x', cwd='/v/tangentswarm.x', branch='b547', repo=TS)
        out('%1 (mn-735-x) parked')
        return ['%1', '%2']

    def starter(c, rule, why):
        order.append('start')
        starts.append((c['repo'], c['n'], rule))
        return True, 'resumed'
    items = [(b4.number, item(735, PLAT, board.IN_PROGRESS)), (b4.number, item(910, PLAT, board.AUTO_REVIEW)),
             (b6.number, item(547, TS, board.IN_PROGRESS))]
    said = []
    got = sweep.run(gql_of(items), now=NOW, out=said.append, boards=[b4, b6], live=set(), exited=exited,
                    waiting=lambda c: False, starter=starter, room=lambda: 5, fresh=lambda c: dict(c, state='OPEN'),
                    busy=lambda c: None, fix={'reread': lambda c: None})
    assert order[0] == 'exited'
    assert sorted(starts) == [(PLAT, 735, 'parked'), (TS, 547, 'parked')]   # #910 waits in Auto Review
    assert sorted(got) == [f'{PLAT}#735', f'{TS}#547']
    assert any(s.startswith('sweep: park: %1') for s in said)


def test_a_failed_park_of_exited_windows_never_stops_the_sweep():
    said = []

    def boom(**kw):
        raise OSError('no tmux server')
    assert sweep.park_exited(out=said.append, exited=boom) == []
    assert 'failed' in said[-1] and 'no tmux server' in said[-1]
