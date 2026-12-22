"""tangentswarm #576: a Dependabot PR passes the closing-link check with no closing issue.

A Dependabot bump has no issue, and Dependabot writes the PR body again on a rebase, so a
closing line never stays (tangentstorm/b4#81 and nine older bumps were held for ever). Now a
PR whose author is Dependabot is not held for the missing link. Every other step is the
normal flow. A PR by a person with no closing link is still held.

State matrix (AGENTS.md, #243). The author: Dependabot (each of its three names) or a person.
Columns: Auto Review (one PR, several), Staging (empty, full), Ready (empty, an unlabeled PR,
a human-review PR). Boards: Project 4 (staging) and Project 6 (no staging). The changed code
reads no feature flag. Each row of PLACE, P4, P6 and READY is one reachable cell.
"""
import pytest

from tangentswarm import blocked, board, boardflow, brief, noissue, oneactive as O, promoted, readymerge as R
from tangentswarm import sanity, slots, sweep
from tangentswarm import stagingplace as S
from test_advance import Gate, codex_pr as p4_codex
from test_advance import run as p4_run
from test_boardflow_rework_matrix import CONFLICT, H as H6, World as P6World, det
from test_boardflow_matrix import node
from test_boards import B6, TS
from test_closing_link_matrix import H, NONE, SN, comments, fetcher, sent_back
from test_readysweep_matrix import PTW, World as ReadyWorld, pr as ready_pr, sweep as ready_sweep
from test_stagingplace import F, G, card, ok, place

AR, ST, RD, HR, IP = board.AUTO_REVIEW, board.STAGING, board.READY, board.HUMAN_REVIEW, board.IN_PROGRESS
REST = {'login': 'dependabot[bot]'}                  # the REST name
CLI = {'login': 'app/dependabot'}                    # the gh CLI name
GQL = {'__typename': 'Bot', 'login': 'dependabot'}   # GraphQL author{__typename login}
PERSON = {'__typename': 'User', 'login': 'tangentstorm'}
BOT = {'author': GQL}


# -- the rule -----------------------------------------------------------------------------------

@pytest.mark.parametrize('author,want', [
    (REST, True), (CLI, True), (GQL, True), ('dependabot[bot]', True), ('app/dependabot', True),
    ({'login': 'Dependabot[bot]'}, True),
    (PERSON, False), (None, False), ({}, False), ({'login': None}, False),
    ({'login': 'dependabot'}, False),                         # the bare login with no type: not known to be the bot
    ({'__typename': 'User', 'login': 'dependabot'}, False),   # a person, whatever the login
    ({'__typename': 'Bot', 'login': 'renovate'}, False),      # another bot is not exempt
    ({'__typename': 'Bot', 'login': 'dependabot-preview'}, False),
    ({'login': 'my-dependabot[bot]'}, False),
])
def test_only_the_dependabot_author_is_exempt(author, want):
    assert noissue.exempt_author(author) is want
    assert noissue.exempt({'author': author}) is want


def test_a_dependabot_pr_with_no_closing_link_is_not_held_and_a_pr_by_a_person_is():
    """The pin of the issue: the same read, the author decides."""
    assert R.closing_problem(dict(NONE, author=GQL)) is None
    assert R.closing_problem(dict(NONE, author=REST)) is None
    assert R.closing_problem(dict(NONE, author=CLI)) is None
    assert R.closing_problem(dict(NONE, author=PERSON)) == R.NO_CLOSING
    assert R.closing_problem(dict(NONE)) == R.NO_CLOSING  # a read with no author: the normal rule
    assert R.closing_problem(dict(NONE, title='Bump qs from 6.16.0 to 6.17.2', headRefName='dependabot/npm/qs',
                                  labels={'nodes': [{'name': 'dependencies'}]}, author=PERSON)) == R.NO_CLOSING


def test_every_read_that_feeds_the_check_asks_for_the_author():
    from tangentswarm import advance, boardcache
    for q in (R.FIELDS, R.PLAIN_FIELDS, advance.CODEX_FIELDS, O.PR_Q, sweep.ITEMS_Q, blocked.ITEM_Q,
              boardcache.PR_FIELDS):
        assert noissue.AUTHOR_FIELD in q.replace('{{', '{').replace('}}', '}')


# -- the Merging place (Project 4): entry and the gate step ---------------------------------------

def rest(authors, fails=()):
    """The place's REST read of the author. authors: {PR: author}; a PR not named is a person's."""
    calls = []

    def read(repo, n):
        calls.append((repo, n))
        if n in fails:
            raise RuntimeError('REST read failed')
        return {'author': authors.get(n, PERSON)}
    read.calls = calls
    return read


# (cell, cols, waiting, no_link, authors, entered, sent back)
PLACE = [
    ('staging empty, ready empty, a Dependabot PR with no link: it enters',
     {AR: [card(5)]}, [5], [5], {5: REST}, 5, []),
    ('staging empty, ready empty, a PR by a person with no link: sent back',
     {AR: [card(5)]}, [5], [5], {}, None, [5]),
    ('staging empty, a person with no link at the head, Dependabot behind: back, then the bump enters',
     {AR: [card(5), card(6)]}, [5, 6], [5, 6], {6: REST}, 6, [5]),
    ('staging empty, an unlabeled PR in ready: a human-review Dependabot PR with no link enters',
     {RD: [card(3)], AR: [card(5, labels=['human-review'])]}, [5], [5], {5: REST}, 5, []),
    ('staging empty, a human-review PR in ready: an unlabeled Dependabot PR with no link enters',
     {RD: [card(3, labels=['human-review'])], AR: [card(5)]}, [5], [5], {5: REST}, 5, []),
    ('staging full: no entry check and no author read',
     {ST: [card(4)], AR: [card(5)]}, [5], [5], {5: REST}, None, []),
    ('a Dependabot PR with a link: it enters with no author read',
     {AR: [card(5)]}, [5], [], {5: REST}, 5, []),
]


@pytest.mark.parametrize('cell,cols,waiting,no_link,authors,entered,back', PLACE, ids=[r[0] for r in PLACE])
def test_place_entry_matrix(cell, cols, waiting, no_link, authors, entered, back):
    g, f, out = G(), F(), []
    g['fetch'], g['place_rest_pr'] = fetcher(no_link), rest(authors)
    for n in waiting:
        S.note_waiting(n, H)
    if ST in cols:  # the PR in Merging holds at the tests step
        g['place_runs'] = lambda repo, head, wfs: {w: {'status': 'in_progress'} for w in wfs}
    place(g, f, out).run(dict(cols))
    assert [x[0] for x in f.failed] == back
    assert [item for item, col in g.moves if col == ST] == ([f'I{entered}'] if entered else [])
    assert not any(c[0] == entered for c in g.comments)  # no relay asks the bump for a closing line
    if 'no author read' in cell:
        assert g['place_rest_pr'].calls == []


def test_a_failed_author_read_at_entry_sends_nothing_back_and_the_gate_step_reads_again():
    """Class 3: a read that cannot tell refuses no PR. The gate step decides on a new read."""
    g, f, out = G(), F(), []
    g['fetch'], g['place_rest_pr'] = fetcher(no_link=[5]), rest({5: REST}, fails=[5])
    S.note_waiting(5, H)
    place(g, f, out).run({AR: [card(5)]})
    assert f.failed == [] and g.comments == [] and (S.occupant() or {}).get('pr') == 5
    assert any('author not read' in x for x in out)


def gate_step(author, fails=()):
    g, f, out = G(runs={H: {w: ok() for w in S.TESTS}}), F(), []
    g['fetch'], g['place_rest_pr'] = fetcher(no_link=[5]), rest({5: author}, fails)
    S.save({'waiting': {}, 'current': {'pr': 5, 'head': H, 'step': 'gate', 'started': 1, 'gate_at': 1}})
    judged = []
    green = g['evaluate']
    g['evaluate'] = lambda pr, **k: judged.append(pr['number']) or green(pr, **k)
    return g, f, out, judged


def test_a_dependabot_pr_in_staging_with_no_link_gets_the_normal_gate_rows():
    g, f, out, judged = gate_step(REST)
    place(g, f, out).run({ST: [card(5)]})
    assert judged == [5] and f.failed == []  # hr-gate judged it: the normal flow, not a free pass


def test_a_pr_by_a_person_in_staging_with_no_link_fails_the_gate_step():
    g, f, out, judged = gate_step(PERSON)
    moved = place(g, f, out).run({ST: [card(5)]})
    assert judged == [] and moved == [(5, IP)] and 'no closing link' in f.failed[0][1]


def test_a_failed_author_read_in_the_gate_step_records_no_verdict():
    """Class 3: no pass and no send-back on a read that cannot tell; the PR keeps the place."""
    g, f, out, judged = gate_step(REST, fails=[5])
    with pytest.raises(RuntimeError):
        place(g, f, out).closing_problem(fetcher(no_link=[5])(5), 5)
    assert judged == [] and f.failed == [] and g.moves == []


def test_the_rest_read_gives_the_author(monkeypatch):
    import json
    from test_limit_queue_matrix import P4, sh_fake
    sh_fake(monkeypatch, 0, json.dumps({'number': 81, 'state': 'open', 'head': {'sha': H, 'ref': 'dependabot/npm/qs'},
                                        'user': {'login': 'dependabot[bot]', 'type': 'Bot'}}))
    assert noissue.exempt(S.rest_pr(P4, 81))


# -- the MinBot check: Project 4 ------------------------------------------------------------------

@pytest.fixture
def p4(monkeypatch):
    """One MinBot pass of Project 4 on fakes: go(cols, details) -> (the gate, the output)."""
    revived = []

    def revive(n, text, out=print, **k):
        revived.append((n, text))
        out('sent')
        return 0
    monkeypatch.setattr(slots, 'revive', revive)
    from tangentswarm import flow
    monkeypatch.setattr(flow, 'load_pull', lambda: None)

    def go(cols, details):
        monkeypatch.setattr(promoted, 'read_columns', lambda gql, ft_state=None: cols)
        g = Gate(cols, details=details)
        out, _ = p4_run(g)
        return g, out
    go.revived = revived
    return go


# (cell, cols, details, moves, waits, relays)
P4M = [
    ('p4 auto review one Dependabot PR, no link: waits for the place',
     {ST: [], AR: [dict(number=7, head=H, item='I7')]}, {7: dict(p4_codex(), **NONE, **BOT)}, [], [7], []),
    ('p4 auto review one PR by a person, no link: back to its worker',
     {ST: [], AR: [dict(number=7, head=H, item='I7')]}, {7: dict(p4_codex(), author=PERSON, **NONE)},
     [('I7', IP)], [], [7]),
    ('p4 staging full, ready unlabeled, a Dependabot PR with no link: waits',
     {ST: [4], RD: [3], AR: [dict(number=7, head=H, item='I7')]}, {7: dict(p4_codex(), **NONE, **BOT)}, [], [7], []),
    ('p4 two PRs with no link, a person then Dependabot: one goes back, the bump waits',
     {ST: [], AR: [dict(number=7, head=H, item='I7'), dict(number=8, head=H, item='I8')]},
     {7: dict(p4_codex(), author=PERSON, **NONE), 8: dict(p4_codex(n=8), **NONE, **BOT)}, [('I7', IP)], [8], [7]),
    ('p4 a Dependabot PR with a conflict and no link: the conflict relay goes, the normal flow',
     {ST: [], AR: [dict(number=7, head=H, item='I7')]},
     {7: dict(p4_codex(), mergeable='CONFLICTING', **NONE, **BOT)}, [('I7', IP)], [], [7]),
]


@pytest.mark.parametrize('cell,cols,details,moves,waits,relays', P4M, ids=[r[0] for r in P4M])
def test_p4_minbot_matrix(p4, cell, cols, details, moves, waits, relays):
    g, out = p4(cols, details)
    assert g.moves == moves
    assert [n for n in (7, 8) if S.waiting_on(n, H)] == waits
    assert [n for n, _ in p4.revived] == relays
    if 'conflict' in cell:
        assert 'no closing link' not in p4.revived[0][1]


# -- the MinBot check: Project 6 ------------------------------------------------------------------

READY_HEAD = [node(30, RD), node(31, RD, ['human-review'])]
B4 = 'tangentstorm/b4'

# (cell, nodes, reads, passed, moves (item, to), relays (repo, n))
P6M = [
    ('p6 unlabeled Dependabot PR, no link: goes to ready', [node(40, AR)], {(TS, 40): det(40, **NONE, **BOT)},
     [40], [('I40', RD)], []),
    ('p6 human-review Dependabot PR, no link: goes to human review', [node(40, AR, ['human-review'])],
     {(TS, 40): det(40, **NONE, **BOT)}, [40], [('I40', HR)], []),
    ('p6 a person, no link: in progress, not ready', [node(40, AR)], {(TS, 40): det(40, author=PERSON, **NONE)},
     [], [('I40', IP)], [(TS, 40)]),
    ('p6 ready head unlabeled and human-review, a Dependabot PR with no link: goes to ready',
     [node(40, AR)] + READY_HEAD, {(TS, 40): det(40, **NONE, **BOT)}, [40], [('I40', RD)], []),
    ('p6 a Dependabot PR with a conflict, no link: the conflict relay, the normal flow', [node(40, AR)],
     {(TS, 40): det(40, **CONFLICT, **NONE, **BOT)}, [], [('I40', IP)], [(TS, 40)]),
    ('p6 auto review full, mixed authors, no link on any',
     [node(n, AR) for n in (40, 41, 42, 43)],
     {(TS, 40): det(40, author=PERSON, **NONE), (TS, 41): det(41, **NONE, **BOT),
      (TS, 42): det(42, author=PERSON, **NONE), (TS, 43): det(43, author=REST, **NONE)},
     [41, 43], [('I40', IP), ('I41', RD), ('I42', IP), ('I43', RD)], [(TS, 40), (TS, 42)]),
]


@pytest.mark.parametrize('cell,nodes,reads,passed,moves,relays', P6M, ids=[r[0] for r in P6M])
def test_p6_minbot_matrix(monkeypatch, cell, nodes, reads, passed, moves, relays):
    w = P6World(monkeypatch, nodes, reads)
    assert boardflow.board_pass(w.adv, B6) == passed
    assert [(m[0], m[2]) for m in w.moved] == moves
    assert [(r[0], r[1]) for r in w.relays] == relays
    if 'conflict' in cell:
        assert all('no closing link' not in r[3] for r in w.relays)


def test_p6_the_same_number_in_two_repos_is_judged_by_its_own_author(monkeypatch):
    """Class 4: a Dependabot #40 in one repo never exempts a person's #40 in the other."""
    from test_readysweep_matrix import METH
    nodes = [node(40, AR), dict(node(40, AR, repo=METH), id='J40')]
    w = P6World(monkeypatch, nodes, {(TS, 40): det(40, **NONE, **BOT), (METH, 40): det(40, author=PERSON, **NONE)})
    boardflow.board_pass(w.adv, B6)
    assert [(r[0], r[1]) for r in w.relays] == [(METH, 40)]
    assert sorted((m[0], m[2]) for m in w.moved) == [('I40', RD), ('J40', IP)]


def test_the_exemption_is_read_again_after_the_relay():
    """Class 1: the rework reason of kind closing is gone on a fresh read by Dependabot."""
    card_ = {'head': H6}
    assert boardflow.reason_gone('closing-x', 40, TS, B6, card_, det(40, author=PERSON, **NONE)) is None
    assert boardflow.reason_gone('closing-x', 40, TS, B6, card_, det(40, **NONE, **BOT))


# -- the Ready sweep --------------------------------------------------------------------------------

# (cell, repo, prs, routes, merged, sent back)
READY = [
    ('p4 one unlabeled Dependabot PR, no link: merged', PTW, [ready_pr(7, closes=False, **BOT)], {7: RD}, [7], []),
    ('p6 one unlabeled Dependabot PR, no link: merged', TS, [ready_pr(7, repo=TS, closes=False, **BOT)], {7: RD},
     [7], []),
    ('p4 one unlabeled PR by a person, no link: sent back', PTW, [ready_pr(7, closes=False, author=PERSON)],
     {7: RD}, [], [7]),
    ('p4 an approved human-review Dependabot PR, no link: merged', PTW, [ready_pr(7, closes=False, **BOT)],
     {7: HR}, [7], []),
    ('p4 a human-review Dependabot PR not approved, no link: waits for Michal', PTW,
     [ready_pr(7, closes=False, **BOT)], {7: 'unapproved'}, [], []),
    ('p4 a person at the head, Dependabot behind, no link on either: back, then the bump merges', PTW,
     [ready_pr(7, closes=False, author=PERSON), ready_pr(8, closes=False, **BOT)], {7: RD, 8: RD}, [8], [7]),
    ('p6 a Dependabot PR with an open review thread: not merged', TS,
     [ready_pr(7, repo=TS, closes=False, threads=['T1'], **BOT)], {7: RD}, [], []),
]


@pytest.mark.parametrize('cell,repo,prs,routes,merged,back', READY, ids=[r[0] for r in READY])
def test_ready_sweep_matrix(cell, repo, prs, routes, merged, back):
    for n, to in routes.items():
        R.note_staged(repo, n, SN, HR if to == 'unapproved' else to)
        if to == HR:
            R.note_approved(repo, n, SN)
    w = ReadyWorld(prs, repo=repo)
    ready_sweep(w)
    assert [int(c[3]) for c in w.merges()] == merged
    assert sent_back(w) == [(n, IP) for n in back]
    assert [int(c[3]) for c in comments(w)] == back


def test_p6_a_dependabot_pr_with_a_conflict_in_ready_takes_the_normal_flow():
    """tangentswarm #586: the normal flow of a conflict in Ready on a board without staging: the
    relay to its worker and the card to In Progress, with no comment. No closing link is asked."""
    R.note_staged(TS, 7, SN, RD)
    w = ReadyWorld([ready_pr(7, repo=TS, closes=False, mergeable='CONFLICTING', **BOT)], repo=TS)
    ready_sweep(w)
    assert w.merges() == [] and sent_back(w) == [(7, IP)] and comments(w) == []
    assert [r[:2] for r in w.relays] == [(TS, 7)] and 'closing' not in w.relays[0][3]


# -- the readers of the closing issues: nothing to block, nothing to unblock ---------------------

def test_the_one_active_check_files_no_issue_and_edits_no_body_for_a_dependabot_pr():
    from test_oneactive import B, REPO, pr
    bump = dict(pr(n=81, col=board.AUTO_REVIEW, branch='dependabot/npm_and_yarn/qs-6.17.2'),
                title='Bump qs from 6.16.0 to 6.17.2')
    v = O.judge(dict(bump, author=GQL), B, REPO, None, lambda r, n: None)
    assert v['kind'] == 'skip' and 'Dependabot' in v['why']
    assert O.judge(dict(bump, author=PERSON), B, REPO, None, lambda r, n: None)['kind'] == 'file'


def test_a_dependabot_pr_that_closes_two_active_issues_is_still_judged():
    """The exemption is for no closing issue only."""
    from test_oneactive import B, REPO, iss, pr
    v = O.judge(dict(pr(closes=[iss(802), iss(803)]), author=GQL), B, REPO, None, lambda r, n: None)
    assert v['kind'] == 'two'


def snap_pr(n, author, closes=()):
    it = {'fieldValueByName': {'name': board.READY}}
    c = {'number': n, 'state': 'OPEN', 'isDraft': False, 'headRefName': f'b{n}', 'author': author,
         'labels': {'nodes': []}, 'closingIssuesReferences': {'nodes': list(closes)}}
    return it, c


def test_the_board_pass_reads_no_dependabot_pr_again(monkeypatch):
    from tangentswarm import boardcache
    rows = [snap_pr(81, GQL), snap_pr(82, PERSON)]
    monkeypatch.setattr(boardcache, 'open_prs', lambda snap: rows)
    monkeypatch.setattr(boardcache, 'open_issues', lambda snap: [])
    monkeypatch.setattr(boardcache, 'col', lambda it: it['fieldValueByName']['name'])
    assert O.suspects({}) == [82]


def test_the_sanity_check_has_no_finding_for_a_dependabot_pr_with_no_link(monkeypatch):
    from tangentswarm import boardcache
    rows = [snap_pr(81, GQL), snap_pr(82, PERSON)]
    monkeypatch.setattr(boardcache, 'open_prs', lambda snap: rows)
    monkeypatch.setattr(boardcache, 'open_issues', lambda snap: [])
    monkeypatch.setattr(boardcache, 'col', lambda it: it['fieldValueByName']['name'])
    cards = sanity.cards_from_snap({})
    assert [c['no_issue'] for c in cards] == [True, False]
    found = [(f['rule'], f['n']) for f in sanity.check(cards, []) if f['rule'] == 'flow-pr-active-count']
    assert found == [('flow-pr-active-count', 82)]


def test_the_blocked_by_check_reads_only_the_pr_itself_when_it_closes_no_issue(monkeypatch):
    """Nothing to block: no closing issue gives no other item to read, and no error."""
    from tangentswarm import blockers
    read = []
    monkeypatch.setattr(blockers, 'fetch_states', lambda repo, n, sh=None: read.append((repo, n)) or {})
    item = {'__typename': 'PullRequest', 'author': GQL, 'closingIssuesReferences': {'nodes': []}}
    assert blocked._closes(item, B4) == []
    assert blocked.native_states(None, B4, 81, item) == {} and read == [(B4, 81)]
    assert blocked.native_states(None, B4, 81, dict(item, closingIssuesReferences=None)) == {}


def test_the_merge_of_a_pr_with_no_closing_issue_unblocks_and_closes_nothing(monkeypatch):
    """Unblock-on-merge: the card goes to Done; no issue is closed or moved; no error."""
    from tangentswarm import boardcache, webhook as W
    monkeypatch.setattr(boardcache, 'snapshot', lambda gql, max_age=0: {})
    monkeypatch.setattr(boardcache, 'open_prs', lambda snap: [])
    monkeypatch.setattr(boardcache, 'open_issues', lambda snap: [])
    calls = []

    def gql(q, **v):
        if 'closingIssuesReferences' in q:
            return {'repository': {'pullRequest': {'closingIssuesReferences': {'nodes': []}}}}
        return {'repository': {'issueOrPullRequest': {'projectItems': {'nodes': [
            {'id': 'IT81', 'project': {'id': board.PROJECT_ID},
             'fieldValueByName': {'name': 'Ready', 'optionId': board.OPTION[board.READY]}}]}}}}
    ex = W.Executor(g={'project_id': lambda: 'P', 'STATUS_FIELD': 'F', 'gql': gql,
                       'fetch': lambda n, refresh=False: {}}, sh=lambda argv: calls.append(argv) or '')
    monkeypatch.setattr(ex, 'cascade', lambda why: None)
    monkeypatch.setattr(ex, 'wake_promoted', lambda n: None)
    assert ex.closing_issues(81) == []
    ex.do_merged(W.Action('merged', 81))
    assert [c[-1] for c in calls if '--id' in c] == [board.OPTION[board.DONE]]
    assert not any('close' in c for c in calls)


def test_the_backlog_pick_counts_no_issue_as_taken_by_a_pr_with_no_closing_issue():
    from tangentswarm import boardcache
    assert boardcache.closes({'author': GQL, 'closingIssuesReferences': {'nodes': []}}) == []
    assert boardcache.closes({'author': GQL}) == []


# -- the worker briefs: no brief asks a Dependabot PR for a closing link -------------------------

def test_the_sweep_card_and_brief_of_a_dependabot_pr(monkeypatch):
    from test_sweep import card as sweep_card
    bump = dict(sweep_card(81, repo=TS, issues=[]), no_issue=True)
    text = sweep.brief_text(bump, 'in-progress', 'idle')
    assert noissue.BRIEF_RULE in text and 'closes no issue' not in text and 'Closes OWNER/REPO#N' not in text
    text = sweep.brief_text(sweep_card(82, repo=TS, issues=[]), 'in-progress', 'idle')
    assert 'closes no issue' in text and noissue.BRIEF_RULE not in text

    def gql(q, **v):
        content = {'__typename': 'PullRequest', 'state': 'OPEN', 'number': 81, 'author': GQL,
                   'repository': {'nameWithOwner': TS}, 'closingIssuesReferences': {'nodes': []}}
        return {'organization': {'projectV2': {'items': {'pageInfo': {'hasNextPage': False}, 'nodes': [
            {'content': content}, {'content': dict(content, number=82, author=PERSON)}]}}}}
    assert [c['no_issue'] for c in sweep.read_cards(gql, B6)] == [True, False]


def test_the_unblock_and_rework_briefs_of_a_dependabot_pr(monkeypatch, tmp_path):
    from tangentswarm.p6launch import CLOSING_RULE
    monkeypatch.setattr(brief, 'BRIEF_DIR', str(tmp_path))
    bump = blocked.write_brief(TS, 81, 'dependabot/npm/qs', '', [], 'go on', no_issue=True).read_text()
    person = blocked.write_brief(TS, 82, 'b82', '', [], 'go on').read_text()
    assert noissue.BRIEF_RULE in bump and CLOSING_RULE not in bump
    assert CLOSING_RULE in person and noissue.BRIEF_RULE not in person
    bump = boardflow.rework_brief(TS, 81, 'dependabot/npm/qs', '', 'fix the conflict', 'a conflict',
                                  no_issue=True).read_text()
    person = boardflow.rework_brief(TS, 82, 'b82', '', 'fix the conflict', 'a conflict').read_text()
    assert noissue.BRIEF_RULE in bump and CLOSING_RULE not in bump
    assert CLOSING_RULE in person and noissue.BRIEF_RULE not in person
