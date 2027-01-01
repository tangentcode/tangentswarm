"""tangentswarm #414: the plain Ready merge (readysweep, ReadyMerge plain=True). No AI, no bot tokens.

State matrix (AGENTS.md, #243): Ready empty, one PR, several PRs; Project 4 (staging, Linux
rs/mna runs) and Project 6 (no staging, required checks); a PR routed to Human Review (the
human-review label) at the head of Ready, approved or not; every rule passing and each one
failing. There is no feature flag: the sweep is the only Ready merge of a swept board.
"""
import pytest

from tangentswarm import advance, alerts, board, gatechecks, gatelock, readymerge as R, readysweep, readywake, stagingplace
from tangentswarm import webhook

PTW, TS, METH = 'tangentcode/platform', 'tangentcode/tangentswarm', 'tangentcode/methodology'
S, NEW = 's' * 40, 'n' * 40
NOTE = (advance.MINBOT, '--apply', 'comment')  # the card note goes out as minbot (tangentswarm #441)
GREEN = [{'name': w, 'status': 'completed', 'conclusion': 'success'} for w in stagingplace.TESTS]


class Ex:
    """A fake webhook.Executor: the card column of each PR."""

    def __init__(self, cols):
        self.cols, self.moves, self.g = cols, [], {}

    def card_direct(self, n, repo=None):
        return f'I{n}', self.cols.get(n, board.READY)

    def move(self, n, item, col, repo=None):
        self.moves.append((n, item, col))


def required(state='SUCCESS', status='COMPLETED', conclusion='SUCCESS', head=S):
    return {'nodes': [{'commit': {'oid': head, 'statusCheckRollup': {'contexts': {'pageInfo': {}, 'nodes': [
        {'__typename': 'CheckRun', 'name': 'pytest', 'status': status, 'conclusion': conclusion, 'isRequired': True},
        {'__typename': 'StatusContext', 'context': 'lint', 'state': state, 'isRequired': True}]}}}}]}


def pr(n=7, head=S, repo=PTW, mergeable='MERGEABLE', closes=True, threads=(), labels=(), checks=None, **kw):
    d = {'number': n, 'state': 'OPEN', 'isDraft': False, 'baseRefName': 'main', 'headRefOid': head,
         'headRefName': f'b{n}', 'headRepository': {'nameWithOwner': repo}, 'mergeable': mergeable,
         'labels': {'nodes': [{'name': x} for x in labels]},
         'closingIssuesReferences': {'nodes': [{'number': 100 + n, 'state': 'OPEN',
                                                'repository': {'nameWithOwner': repo}}] if closes else []},
         'reviewThreads': {'pageInfo': {}, 'nodes': [{'id': t, 'isResolved': False, 'isOutdated': False,
                                                       'comments': {'nodes': []}} for t in threads]},
         'commits': checks if checks is not None else required(head=head)}
    d.update(kw)
    return d


class World:
    """GitHub, the board and the shell for one repo: PR reads by number, merges recorded."""

    def __init__(self, prs, repo=PTW, runs=None, cols=None, fail=(), docs=None):
        self.prs = {p['number']: p for p in prs}
        self.docs, self.started = docs or {}, []  # {workflow: parsed YAML}; the workflow starts
        self.repo, self.runs, self.fail = repo, runs if runs is not None else GREEN, fail
        self.calls, self.reads, self.ex = [], [], Ex(cols or {})
        self.relays, self.started_workers = [], []  # tangentswarm #586: the conflict relay and the worker start

    def gql(self, q, **v):
        n = int(q.split('pullRequest(number:')[1].split(')')[0])
        self.reads.append(n)
        return {'repository': {'p': self.prs[n]}}

    def sh(self, argv):
        self.calls.append(argv)
        if tuple(argv[:3]) in self.fail:
            raise RuntimeError('boom')
        if argv[:3] == ['gh', 'pr', 'merge']:
            n = int(argv[3])
            self.prs[n] = dict(self.prs[n], state='MERGED')
            for o in self.prs.values():  # GitHub computes the others again against the new main
                if o['state'] == 'OPEN':
                    o['mergeable'] = o.get('after_merge', o['mergeable'])
        return ''

    def m(self, n, **kw):
        kw.setdefault('relay', lambda repo, n, branch, text: self.relays.append((repo, n, branch, text)) or (True, 'sent'))
        kw.setdefault('start', lambda repo, n, branch, head, text, why: self.started_workers.append((repo, n, branch, head)))
        m = R.ReadyMerge(self.repo, n, gql=self.gql, sh=self.sh, ex=self.ex, sleep=lambda s: None, plain=True,
                         runs=lambda h, repo, wfs: self.runs, p6cleanup=lambda *a, **k: {'notes': ['p6 cleanup']},
                         doc=lambda repo, w, head: self.docs.get(w),
                         dispatch=lambda ref, wfs, repo: self.started.append((repo, ref, tuple(wfs))) or [], **kw)
        return m

    def merge(self, p):
        m = self.m(p['number'])
        res = m.run()
        res['wait'], res['gone'] = m.wait, m.gone
        return res

    def ready(self):
        return [{'number': n, 'repo': self.repo, 'head': p['headRefOid']} for n, p in self.prs.items()
                if p['state'] == 'OPEN' and self.ex.cols.get(n, board.READY) == board.READY]

    def merges(self):
        return [c for c in self.calls if c[:3] == ['gh', 'pr', 'merge']]

    def notes(self):
        return [c for c in self.calls if tuple(c[:3]) == NOTE]


def sweep(w, b=None, told=None, tell=None, woke=None):
    told = [] if told is None else told
    s = readysweep.Sweep(b or board.for_repo(w.repo), sh=w.sh, merge=w.merge, ready=w.ready, out=lambda x: None,
                         tell=tell or (lambda kind, repo, n, **k: told.append((kind, repo, n, k)) or True),
                         fallback=lambda n, why, key: (woke if woke is not None else []).append((n, why, key)))
    return s.run(), told


def merge_argv(n, repo=PTW, head=S):
    return ['gh', 'pr', 'merge', str(n), '-R', repo, '--merge', '--match-head-commit', head]


# -- the rules, each on Project 4 and Project 6 ---------------------------------------------------

@pytest.mark.parametrize('repo', [PTW, TS])
def test_every_rule_passes_merges_with_a_merge_commit_at_the_head(repo):
    R.note_staged(repo, 7, S, board.READY)
    w = World([pr(repo=repo)], repo=repo)
    res = w.m(7).run()
    assert res['state'] == 'merged', res
    assert w.merges() == [merge_argv(7, repo)]  # merge_method=merge, sha=head


@pytest.mark.parametrize('repo', [PTW, TS])
@pytest.mark.parametrize('kw, why, wait', [
    # tangentswarm #467: no closing link is a send-back now, not a stay (test_closing_link_matrix)
    (dict(threads=('T1',)), '1 unresolved review thread', False),
    (dict(labels=('blocked',)), 'blocked', True),
    # tangentswarm #586: a conflict with main on a board without staging is a send-back now, not a
    # stay (test_ready_conflict_matrix); the platform row is the test below
    (dict(mergeable='UNKNOWN'), 'mergeable UNKNOWN', True),
    (dict(reviewThreads={'pageInfo': {'hasPreviousPage': True}, 'nodes': []}), 'the review threads cannot all be read', False),
])
def test_a_failed_rule_keeps_it_in_ready(repo, kw, why, wait):
    R.note_staged(repo, 7, S, board.READY)
    w = World([pr(repo=repo, **kw)], repo=repo)
    m = w.m(7)
    res = m.run()
    assert res['state'] == 'refused' and why in res['why'] and 'stays in Ready' in res['why']
    assert w.merges() == [] and w.ex.moves == [] and m.wait is wait


def test_project_4_a_conflict_with_main_keeps_it_in_ready():
    """The platform board: the merge-to-main pass (promoted.main_pass) sends it back, not this tool."""
    R.note_staged(PTW, 7, S, board.READY)
    w = World([pr(mergeable='CONFLICTING')])
    m = w.m(7)
    res = m.run()
    assert res['state'] == 'refused' and 'conflicts with main' in res['why'] and 'stays in Ready' in res['why']
    assert w.merges() == [] and w.ex.moves == [] and w.relays == [] and m.wait is False


@pytest.mark.parametrize('runs, why, wait, state', [
    ([dict(r, conclusion='skipped') for r in GREEN], '=skipped', False, 'refused'),
    ([dict(r, conclusion='cancelled') for r in GREEN], '=cancelled', False, 'refused'),
    # tangentswarm #531: a run that failed is no stay: the PR goes back to In Progress (test_ci_red_matrix)
    ([dict(r, conclusion='failure') for r in GREEN], '=failure', False, 'sent-back'),
    ([dict(r, status='in_progress', conclusion=None) for r in GREEN], 'still runs', True, 'refused'),
    (GREEN[:-1], 'has no run', True, 'refused'),
    ([], 'has no run', True, 'refused'),
])
def test_project_4_needs_real_passed_linux_runs_on_the_head(runs, why, wait, state):
    """Rule 3: a skipped or cancelled run does not count (stagingplace.TESTS: rs and mna)."""
    R.note_staged(PTW, 7, S, board.READY)
    w = World([pr()], runs=runs)
    m = w.m(7)
    res = m.run()
    assert res['state'] == state and why in res['why'] and w.merges() == [] and m.wait is wait


@pytest.mark.parametrize('web, why, wait, merged', [
    ('success', None, False, True),
    ('failure', 'web.yml=failure', False, False),
    ('skipped', 'web.yml=skipped', False, False),
    (None, 'web.yml has no run', True, False),
])
def test_green_rs_and_mna_with_a_web_run_that_did_not_pass_is_not_merged(monkeypatch, web, why, wait, merged):
    """tangentswarm #494: the web workflow is in the gate. A missing web run is started once."""
    monkeypatch.setattr(stagingplace, 'TESTS', ('rs.yml', 'mna.yml', 'web.yml'))
    R.note_staged(PTW, 7, S, board.READY)
    done = lambda wf, c='success': {'name': wf, 'status': 'completed', 'conclusion': c}  # noqa: E731
    w = World([pr()], runs=[done('rs.yml'), done('mna.yml')] + ([done('web.yml', web)] if web else []))
    m = w.m(7)
    res = m.run()
    if merged:
        assert res['state'] == 'merged' and len(w.merges()) == 1
        return
    # tangentswarm #531: a web run that failed sends the PR back to In Progress; it is never merged
    assert res['state'] == ('sent-back' if web == 'failure' else 'refused')
    assert why in res['why'] and w.merges() == [] and m.wait is wait
    assert [x[2] for x in w.started] == ([('web.yml',)] if web is None else [])


def only(path):
    """A workflow YAML whose pull_request trigger runs only for files under path."""
    return {'on': {'pull_request': {'paths': [path + '/**']}}}


def test_project_4_a_workflow_that_the_path_filters_skip_is_not_needed():
    """Codex on PR #416: the Merging place never starts a workflow whose path filters skip
    every changed file, so the Ready merge must not wait for its run."""
    R.note_staged(PTW, 7, S, board.READY)
    skipped, kept = stagingplace.TESTS[0], stagingplace.TESTS[1:]
    p = dict(pr(), files={'totalCount': 1, 'nodes': [{'path': 'docs/a.md'}]})
    w = World([p], runs=[r for r in GREEN if r['name'] != skipped], docs={skipped: only('src')})
    assert w.m(7).run()['state'] == 'merged' and w.started == []
    # every workflow skipped: nothing to wait for
    w = World([dict(p)], runs=[], docs={x: only('src') for x in stagingplace.TESTS})
    assert w.m(7).run()['state'] == 'merged'
    # a workflow that applies is still needed
    w = World([dict(p)], runs=[r for r in GREEN if r['name'] != skipped], docs={x: only('docs') for x in kept})
    res = w.m(7).run()
    assert res['state'] == 'refused' and f"{skipped} has no run" in res['why']


def test_a_cut_file_list_needs_every_workflow():
    R.note_staged(PTW, 7, S, board.READY)
    p = dict(pr(), files={'totalCount': 500, 'nodes': [{'path': 'docs/a.md'}]})
    w = World([p], runs=GREEN[1:], docs={x: only('src') for x in stagingplace.TESTS})
    assert w.m(7).run()['state'] == 'refused'


def test_an_applicable_workflow_with_no_run_is_started_once_per_head():
    """Codex on PR #416: no other part starts it, so the PR would wait in Ready forever."""
    R.note_staged(PTW, 7, S, board.READY)
    missing = stagingplace.TESTS[-1]
    w = World([pr()], runs=[r for r in GREEN if r['name'] != missing])
    m = w.m(7)
    assert m.run()['state'] == 'refused' and m.wait
    assert w.started == [(PTW, 'b7', (missing,))]
    w.m(7).run()
    assert len(w.started) == 1  # once per head
    w.prs[7] = pr(head=NEW, checks=required(head=NEW))
    R.note_staged(PTW, 7, NEW, board.READY)
    w.m(7).run()
    assert len(w.started) == 2  # a new head starts it again


def test_a_failed_start_is_not_marked_and_is_tried_again():
    R.note_staged(PTW, 7, S, board.READY)
    w = World([pr()], runs=[])
    m = w.m(7)
    m._dispatch = lambda ref, wfs, repo: ['HTTP 500']
    m.run()
    w.m(7).run()
    assert [x[2] for x in w.started] == [(x,) for x in stagingplace.TESTS]


def test_a_forks_branch_is_never_started():
    R.note_staged(PTW, 7, S, board.READY)
    w = World([pr(headRepository={'nameWithOwner': 'someone/platform'})], runs=[])
    w.m(7).run()
    assert w.started == []


def test_project_4_reads_the_linux_runs_of_the_exact_head():
    R.note_staged(PTW, 7, S, board.READY)
    seen = []
    w = World([pr()])
    m = w.m(7)
    m._runs = lambda h, repo, wfs: seen.append((h, repo, tuple(wfs))) or GREEN
    assert m.run()['state'] == 'merged' and seen == [(S, PTW, tuple(stagingplace.TESTS))]


@pytest.mark.parametrize('checks, why, wait', [
    (required(conclusion='FAILURE'), 'required CI is not green', False),
    (required(state='FAILURE'), 'required CI is not green', False),
    (required(status='IN_PROGRESS', conclusion=None), 'required CI is still running', True),
])
def test_project_6_needs_the_required_checks_passed(checks, why, wait):
    R.note_staged(TS, 7, S, board.READY)
    w = World([pr(repo=TS, checks=checks)], repo=TS)
    m = w.m(7)
    res = m.run()
    # tangentswarm #531: a required check that failed sends the PR back to In Progress
    assert res['state'] == ('refused' if wait else 'sent-back')
    assert why in res['why'] and w.merges() == [] and m.wait is wait


def test_project_6_a_path_filtered_workflow_that_did_not_run_is_not_applicable():
    """A workflow whose path filters exclude every changed file makes no check on the head;
    a skipped check counts as not applicable too."""
    R.note_staged(TS, 7, S, board.READY)
    checks = {'nodes': [{'commit': {'oid': S, 'statusCheckRollup': {'contexts': {'pageInfo': {}, 'nodes': [
        {'__typename': 'CheckRun', 'name': 'docs', 'status': 'COMPLETED', 'conclusion': 'SKIPPED', 'isRequired': True}]}}}}]}
    w = World([pr(repo=TS, checks=checks)], repo=TS)
    assert w.m(7).run()['state'] == 'merged'


@pytest.mark.parametrize('repo', [PTW, TS])
def test_a_head_that_is_not_the_reviewed_head_stays_in_ready_with_no_send_back(repo):
    """Rule 1. The bot's tool sends such a PR back; the plain sweep only records why."""
    R.note_staged(repo, 7, S, board.READY)
    w = World([pr(repo=repo, head=NEW, checks=required(head=NEW))], repo=repo)
    m = w.m(7)
    res = m.run()
    assert res['state'] == 'refused' and 'not the reviewed head' in res['why']
    assert w.calls == [] and w.ex.moves == [] and m.wait is False


@pytest.mark.parametrize('repo', [PTW, TS])
def test_a_human_review_pr_at_the_head_of_ready_needs_michals_move(repo):
    R.note_staged(repo, 7, S, board.HUMAN_REVIEW)
    w = World([pr(repo=repo)], repo=repo)
    m = w.m(7)
    assert m.run()['state'] == 'refused' and m.wait and w.merges() == []
    R.note_approved(repo, 7, S)
    assert w.m(7).run()['state'] == 'merged'


def test_no_reviewed_head_never_merges():
    w = World([pr()])
    assert w.m(7).run()['state'] == 'refused' and w.merges() == []


def test_the_plain_read_asks_for_the_threads_the_closing_links_and_the_checks_of_this_pr():
    R.note_staged(PTW, 7, S, board.READY)
    seen = []
    w = World([pr()])
    m = w.m(7)
    m._gql = lambda q, **v: seen.append(q) or w.gql(q, **v)
    m.run()
    assert all(x in seen[0] for x in ('closingIssuesReferences', 'reviewThreads', 'isRequired(pullRequestNumber:7)'))


# -- the sweep: one at a time, a fresh main after each merge ---------------------------------------

@pytest.mark.parametrize('repo', [PTW, TS])
def test_an_empty_ready_column_does_nothing(repo):
    w = World([], repo=repo)
    res, told = sweep(w)
    assert res == [] and w.calls == [] and told == []


@pytest.mark.parametrize('repo', [PTW, METH])
def test_several_ready_prs_merge_one_at_a_time_and_the_rest_are_rechecked_on_the_new_main(repo):
    for n in (7, 8, 9):
        R.note_staged(repo, n, S, board.READY)
    # 8 conflicts with main once 7 is in; 9 still merges
    w = World([pr(7, repo=repo), pr(8, repo=repo, after_merge='CONFLICTING'), pr(9, repo=repo)], repo=repo)
    res, told = sweep(w)
    # tangentswarm #586: on a board without staging the conflicting PR goes back to its worker
    assert [r['state'] for r in res] == ['merged', 'refused' if repo == PTW else 'sent-back', 'merged']
    assert w.merges() == [merge_argv(7, repo), merge_argv(9, repo)]
    assert 'conflicts with main' in res[1]['why']
    assert w.ex.moves == ([] if repo == PTW else [(8, 'I8', board.IN_PROGRESS)])
    assert w.reads.count(8) >= 1 and w.reads.index(8) > w.reads.index(7)  # 8 is read after 7 merged


@pytest.mark.parametrize('repo', [PTW, TS])
def test_a_failed_pr_stays_with_one_card_note_and_a_judgment_goes_to_the_owner_bot(repo):
    R.note_staged(repo, 7, S, board.READY)
    w = World([pr(repo=repo, threads=('T1',))], repo=repo)
    res, told = sweep(w)
    assert res[0]['state'] == 'refused' and w.merges() == [] and w.ex.moves == []
    assert len(w.notes()) == 1 and w.notes()[0][-1].startswith(readysweep.NOTE_PREFIX)
    assert 'unresolved review thread' in w.notes()[0][-1] and '\n' not in w.notes()[0][-1]
    assert [(k, r, n) for k, r, n, _ in told] == [('exception', repo, 7)]
    assert 'needs a judgment' in told[0][3]['reason'] and told[0][3]['head'] == S
    sweep(w, told=told)  # the same PR, head and reason: no second note
    assert len(w.notes()) == 1


def test_a_wait_gets_a_card_note_but_no_owner_bot_exception():
    R.note_staged(PTW, 7, S, board.READY)
    w = World([pr()], runs=[dict(r, status='queued', conclusion=None) for r in GREEN])
    woke = []
    res, told = sweep(w, woke=woke)
    assert res[0]['state'] == 'refused' and len(w.notes()) == 1 and told == [] and woke == []


@pytest.mark.parametrize('answer', ['tangentcode/platform has no board owner bot: no bot is woken',
                                    'the POST to MethBot failed'])
def test_a_judgment_no_owner_bot_took_goes_to_swarmbot_once(answer):
    """Codex on PR #416: Project 4 has no owner bot, so the judgment went nowhere. Now it goes
    to swarmbot (and so does one whose bot POST failed), once per PR, head and reason."""
    R.note_staged(PTW, 7, S, board.READY)
    w = World([pr(threads=('T1',))])
    woke = []
    sweep(w, tell=lambda *a, **k: answer, woke=woke)
    sweep(w, tell=lambda *a, **k: answer, woke=woke)
    assert len(woke) == 1 and woke[0][0] == 7 and 'unresolved review thread' in woke[0][1]
    assert woke[0][2].startswith(f'ready-judgment:{PTW}#7@{S}')


def test_a_judgment_the_owner_bot_took_wakes_no_swarmbot():
    R.note_staged(TS, 7, S, board.READY)
    w = World([pr(repo=TS, threads=('T1',))], repo=TS)
    woke = []
    res, told = sweep(w, woke=woke)
    assert woke == [] and len(told) == 1 and res[0]['state'] == 'refused'


def test_a_failed_swarmbot_wake_is_not_marked_and_the_next_sweep_sends_it():
    R.note_staged(PTW, 7, S, board.READY)
    w = World([pr(mergeable='CONFLICTING')])
    tries = []

    def wake(n, why, key):
        tries.append(key)
        if len(tries) == 1:
            raise OSError('down')
    for _ in range(3):
        readysweep.Sweep(board.DEFAULT, sh=w.sh, merge=w.merge, ready=w.ready, out=lambda x: None,
                         tell=lambda *a, **k: 'no board owner bot', fallback=wake).run()
    assert len(tries) == 2


def test_a_new_head_gets_a_new_note():
    R.note_staged(PTW, 7, S, board.READY)
    w = World([pr(mergeable='CONFLICTING')])
    sweep(w)
    R.note_staged(PTW, 7, NEW, board.READY)
    w.prs[7] = pr(head=NEW, mergeable='CONFLICTING', checks=required(head=NEW))
    sweep(w)
    assert len(w.notes()) == 2


def test_a_failed_card_note_is_not_marked_and_the_next_sweep_posts_it():
    """Class 3: the once-key is marked only after the comment went through."""
    R.note_staged(PTW, 7, S, board.READY)
    w = World([pr(mergeable='CONFLICTING')], fail={NOTE})
    sweep(w)
    w.fail = ()
    sweep(w)
    assert len(w.notes()) == 2  # the failed try and the one that went through
    sweep(w)
    assert len(w.notes()) == 2


def test_a_failed_merge_records_no_merge_and_the_next_sweep_tries_again():
    R.note_staged(PTW, 7, S, board.READY)
    w = World([pr()], fail={('gh', 'pr', 'merge')})
    res, _ = sweep(w)
    assert res[0]['state'] == 'refused' and w.prs[7]['state'] == 'OPEN'
    w.fail = ()
    res, _ = sweep(w)
    assert res[0]['state'] == 'merged'


def test_a_card_that_left_ready_after_the_board_read_is_not_merged_and_gets_no_note():
    """Class 1: the card is read again right before the merge."""
    R.note_staged(PTW, 7, S, board.READY)
    w = World([pr()])
    cards = w.ready()
    w.ex.cols[7] = board.IN_PROGRESS  # moved by hand between the board read and the merge
    s = readysweep.Sweep(board.DEFAULT, sh=w.sh, merge=w.merge, ready=lambda: cards, out=lambda x: None,
                         tell=lambda *a, **k: pytest.fail('no exception'))
    res = s.run()
    assert res[0]['state'] == 'refused' and w.merges() == [] and w.notes() == []


def test_a_head_pushed_after_the_board_read_is_not_merged():
    """Class 1: the PR is read again; the new head is not the reviewed one."""
    R.note_staged(PTW, 7, S, board.READY)
    w = World([pr()])
    cards = w.ready()
    w.prs[7] = pr(head=NEW, checks=required(head=NEW))
    s = readysweep.Sweep(board.DEFAULT, sh=w.sh, merge=w.merge, ready=lambda: cards, out=lambda x: None,
                         tell=lambda *a, **k: True)
    assert s.run()[0]['state'] == 'refused' and w.merges() == []


def test_the_same_pr_number_in_two_repos_does_not_collide():
    """Class 4: the notes' once-keys and the sweep's tried set are keyed by repo."""
    R.note_staged(TS, 7, S, board.READY)
    R.note_staged(METH, 7, S, board.READY)
    a, b = World([pr(repo=TS, threads=('T1',))], repo=TS), World([pr(repo=METH, threads=('T1',))], repo=METH)
    sweep(a)
    sweep(b)
    assert len(a.notes()) == 1 and len(b.notes()) == 1
    assert R.staged_head(TS, 7) == S and R.staged_head(METH, 7) == S


def test_one_broken_pr_never_stops_the_sweep():
    R.note_staged(PTW, 8, S, board.READY)
    w = World([pr(7), pr(8)])

    def merge(p):
        if p['number'] == 7:
            raise RuntimeError('read failed')
        return w.merge(p)
    s = readysweep.Sweep(board.DEFAULT, sh=w.sh, merge=merge, ready=w.ready, out=lambda x: None,
                         tell=lambda *a, **k: True)
    res = s.run()
    assert [r['state'] for r in res] == ['refused', 'merged'] and 'read failed' in res[0]['why']


def test_a_dry_sweep_changes_nothing():
    R.note_staged(PTW, 7, S, board.READY)
    w = World([pr(mergeable='CONFLICTING'), pr(8)])
    s = readysweep.Sweep(board.DEFAULT, sh=w.sh, ready=w.ready, dry=True, out=lambda x: None,
                         merge=lambda p: dict(w.m(p['number'], dry=True).run(), wait=False))
    s.run()
    assert w.calls == []


# -- which boards, the triggers and the queue -----------------------------------------------------

def test_project_4_and_project_6_are_swept_and_a_manager_board_is_not(monkeypatch):
    assert readysweep.sweeps(board.DEFAULT) and readysweep.sweeps(board.for_repo(TS))
    mgr = board.Board(5, 'P5', 'F', board.DEFAULT.option, ('o/r',), False, flow=board.FLOW_MANAGER,
                      owner_bot={'name': 'X', 'url_file': '/x'})
    assert not readysweep.sweeps(mgr)
    monkeypatch.setattr(board, 'BOARDS', [board.DEFAULT, board.for_repo(TS), mgr])
    assert [b.number for b in readysweep.swept_boards()] == [board.DEFAULT.number, board.for_repo(TS).number]


@pytest.mark.parametrize('repo', [PTW, TS])
def test_a_card_entering_ready_queues_the_plain_sweep_not_an_ai_wake(repo, monkeypatch):
    """The webhook, the Merging place and the MinBot pass all call readywake.wake."""
    n = board.for_repo(repo).number
    monkeypatch.setattr(alerts, 'bot_post', lambda *a, **k: pytest.fail('no POST to an owner bot'))
    assert readywake.wake(n, repo, 7, S).startswith(f'Ready merge of board {n} queued')
    assert readywake.CALLS == [[str(n), repo, '7', S]]


def test_two_wakes_for_one_board_are_one_queued_request(monkeypatch):
    """Class 5: a duplicate event (the webhook and the cascade backup) is the same request."""
    monkeypatch.setattr(readywake, 'queue', readywake.REAL_QUEUE)
    n = board.DEFAULT.number
    readywake.wake(n, PTW, 7, S)
    readywake.wake(n, PTW, 7, S)
    readywake.wake(n, PTW, 8, NEW)
    reqs = [r['argv'] for _, r in gatelock.queued()]
    assert len(reqs) == 1 and reqs[0][1:] == ['--ready-sweep', str(n)]
    assert reqs[0][0].endswith('/swarm-advance')


def test_the_periodic_fallback_queues_each_swept_board_when_due(monkeypatch):
    monkeypatch.setattr(readysweep, 'SWEEP_EVERY', 120)
    got = []
    now = 1000.0
    assert readysweep.periodic(now=now, last=None, enqueue=lambda n, by: got.append(n)) == \
        [b.number for b in readysweep.swept_boards()]
    assert readysweep.periodic(now=now + 119, last=now, enqueue=lambda n, by: got.append(n)) == []
    assert readysweep.periodic(now=now + 120, last=now, enqueue=lambda n, by: got.append(n)) != []
    assert got == 2 * [b.number for b in readysweep.swept_boards()]


def test_swarm_promoted_queues_the_sweeps_and_waits_for_the_next_due_time(monkeypatch):
    from tangentswarm import promoted
    monkeypatch.setattr(readysweep, 'SWEEP_EVERY', 120)
    d = promoted.Promoter.__new__(promoted.Promoter)
    got = []
    assert d.ready_sweeps(now=5000.0, enqueue=lambda n, by: got.append(n))
    assert d.ready_sweeps(now=5001.0, enqueue=lambda n, by: got.append(n)) == []
    assert d.ready_sweeps(now=5120.0, enqueue=lambda n, by: got.append(n))
    assert len(got) == 2 * len(readysweep.swept_boards())


def test_the_conftest_turns_the_periodic_sweep_off():
    assert readysweep.periodic(now=10 ** 9, last=None, enqueue=lambda n, by: pytest.fail('queued')) == []


def test_swarm_advance_runs_the_sweep_under_the_gate_lock(monkeypatch):
    from tangentswarm import advance
    ran = []
    monkeypatch.setattr(readysweep, 'run', lambda n, **k: ran.append((n, k.get('dry', False))) or [])
    assert advance.main(['--ready-sweep', str(board.DEFAULT.number)]) == 0
    assert advance.main(['--ready-sweep', str(board.DEFAULT.number), '--dry-run']) == 0
    assert ran == [(board.DEFAULT.number, False), (board.DEFAULT.number, True)]


def test_a_busy_gate_lock_queues_the_sweep(monkeypatch):
    from tangentswarm import advance
    import contextlib

    @contextlib.contextmanager
    def busy(name):
        raise gatelock.Busy('held')
        yield
    monkeypatch.setattr(gatelock, 'gate_lock', busy)
    assert advance.main(['--ready-sweep', '6']) == gatelock.EXIT_BUSY
    assert [r['argv'][1:] for _, r in gatelock.queued()] == [['--ready-sweep', '6']]


def test_no_swarm_code_posts_done_or_ready_to_methbot():
    """Part 2 of the issue: the swarm POSTs only needs_input and exceptions to the Project 6
    hook. No code sends a 'done' kind, and the Ready wake no longer calls the ready-notify
    helper (it POSTed 'ready' to MethBot)."""
    import pathlib
    import re
    src = pathlib.Path(readysweep.__file__).parent
    for f in src.glob('*.py'):
        text = f.read_text()
        assert not re.search(r"tell_(methbot|owner_bot)\)?\(\s*'done'", text), f
    assert 'ready-notify' not in pathlib.Path(readywake.__file__).read_text().split('"""', 2)[2]


@pytest.mark.parametrize('args', [['--ready-sweep', '6'], ['--ready-sweep', '6', '--dry-run']])
def test_swarm_advance_waits_for_its_wake_posts_before_it_exits(monkeypatch, args):
    """Codex on PR #416: the judgment wake POSTs in a daemon thread; the process must not exit
    (and so kill it) before the POST and its retries end."""
    from tangentswarm import advance, webhook
    order = []
    monkeypatch.setattr(readysweep, 'run', lambda n, **k: order.append('sweep') or [])
    monkeypatch.setattr(webhook, 'drain_posts', lambda timeout=300.0: order.append(('drain', timeout)) or 0)
    assert advance.main(args) == 0
    assert order == ['sweep', ('drain', advance.POST_DRAIN)]


def test_swarm_advance_drains_its_posts_when_the_sweep_fails_too(monkeypatch):
    from tangentswarm import advance, webhook
    drained = []

    def boom(n, **k):
        raise RuntimeError('read failed')
    monkeypatch.setattr(readysweep, 'run', boom)
    monkeypatch.setattr(webhook, 'drain_posts', lambda timeout=300.0: drained.append(timeout) or 0)
    assert advance.main(['--ready-sweep', '6']) == 2
    assert drained == [advance.POST_DRAIN]


def test_a_real_background_post_is_waited_for(monkeypatch):
    """The real drain: a slow POST thread of the run ends before main returns."""
    import threading
    import time as _t
    from tangentswarm import advance, webhook
    done = []

    def slow():
        _t.sleep(0.2)
        done.append(1)

    def sweep(n, **k):
        t = threading.Thread(target=slow, daemon=True)
        with webhook._posts_lock:
            webhook._posts.append(t)
        t.start()
        return []
    monkeypatch.setattr(readysweep, 'run', sweep)
    assert advance.main(['--ready-sweep', '6']) == 0 and done == [1]


def test_swarm_ready_merge_waits_for_its_wake_posts_too(monkeypatch):
    """The neighbor short-lived tool this PR touches: its Project 6 cleanup can wake swarmbot."""
    from tangentswarm import webhook
    order = []
    monkeypatch.setattr(R, 'run', lambda *a, **k: order.append('run') or
                        {'state': 'refused', 'why': 'x', 'repo': PTW, 'pr': 7, 'notes': []})
    monkeypatch.setattr(webhook, 'drain_posts', lambda timeout=300.0: order.append('drain') or 0)
    assert R.main([PTW, '7']) == 1 and order == ['run', 'drain']


# -- tangentswarm #441: the card note is a machine note, never Michal's request ----------

@pytest.mark.parametrize('repo', [PTW, TS])
def test_the_card_note_goes_out_as_minbot_with_the_marker(repo):
    """The note is posted with the minbot App (tangentcode-minbot[bot]), never with gh as
    tangentstorm, and it carries the marker that the gate and the relays skip."""
    R.note_staged(repo, 7, S, board.READY)
    w = World([pr(repo=repo, threads=('T1',))], repo=repo)
    sweep(w)
    assert [c for c in w.calls if c[:1] == ['gh'] and 'comment' in c] == []
    (argv,) = w.notes()
    assert argv[:4] == [advance.MINBOT, '--apply', 'comment', '7'] and argv[4:6] == ['--repo', repo]
    body = argv[-1]
    assert readysweep.NOTE_MARK in body and readysweep.is_note(body) and '\n' not in body


@pytest.mark.parametrize('body, note', [
    (readysweep.note_body('the PR has no staged head'), True),
    ('Ready check: tangentcode/platform#733 has no staged head', True),  # a note from before the marker
    ('Ready check: done.\n\nPlease also rename the button.', False),     # Michal's words, more than one line
    ('Please rename the button.', False),
    ('', False),
])
def test_is_note_matches_the_marker_or_a_one_line_legacy_note(body, note):
    assert readysweep.is_note(body) is note
    assert webhook.ours(body) is note  # the relays never pass a note on as Michal's words


def _later_pr(body, login='tangentstorm'):
    return {'commits': {'nodes': [{'commit': {'committedDate': '2026-12-08T10:00:00Z'}}]},
            'comments': {'nodes': [{'author': {'login': login}, 'body': body,
                                    'createdAt': '2026-12-08T11:00:00Z'}]}}


@pytest.mark.parametrize('body, login', [
    ('Ready check: tangentcode/platform#733 has no staged head', 'tangentstorm'),  # platform #733
    (readysweep.note_body('has no staged head'), 'tangentstorm'),
    (readysweep.note_body('has no staged head'), 'tangentcode-minbot'),
])
def test_a_sweep_note_never_counts_as_a_human_request(body, login):
    assert gatechecks.later_requests(_later_pr(body, login)) == []


# -- one board read for the cascade, the board passes and the Ready sweep (tangentswarm #1056) --

class Board4:
    """GitHub's Project 4 for both readers; each call is a board read. Each program has its own."""

    def __init__(self, *rows):
        self.rows, self.reads, self.fail = list(rows), 0, False

    def nodes(self):
        return [{'id': f'I{n}', 'updatedAt': '2027-01-01T00:00:00Z', 'isArchived': False,
                 'fieldValueByName': {'name': col, 'optionId': board.OPTION[col]},
                 'content': {'__typename': 'PullRequest', 'number': n, 'state': 'OPEN', 'isDraft': False, 'title': 't',
                             'headRefName': f'b{n}', 'headRefOid': S, 'mergeable': 'MERGEABLE',
                             'updatedAt': '2027-01-01T00:00:00Z', 'repository': {'nameWithOwner': PTW},
                             'labels': {'nodes': []}, 'closingIssuesReferences': {'nodes': []}}} for n, col in self.rows]

    def __call__(self, q, **v):
        from tangentswarm import boards
        self.reads += 1
        if self.fail:
            raise RuntimeError('GitHub is down')
        if q == boards.ITEMS_Q:
            return {'organization': {'projectV2': {'items': {'pageInfo': {'hasNextPage': False}, 'nodes': self.nodes()}}}}
        from boardfake import answer
        return answer(self.nodes())


def cascade(gql):
    from tangentswarm import promoted
    return [p['number'] for p in promoted.read_columns(gql).get(board.READY, [])]


def swept(gql, **kw):
    return [p['number'] for p in readysweep.Sweep(board.DEFAULT, gql=gql).ready(**kw)]


@pytest.mark.parametrize('rows, want', [([], []), ([(7, board.READY)], [7]),
                                        ([(7, board.READY), (8, board.AUTO_REVIEW), (9, board.READY)], [7, 9])])
def test_the_sweep_uses_the_board_read_of_the_cascade(rows, want):
    one, other = Board4(*rows), Board4()
    assert cascade(one) == want and one.reads == 1
    assert swept(other) == want and other.reads == 0


def test_the_cascade_uses_the_fresh_read_of_the_sweep_after_a_merge():
    one, other = Board4((7, board.READY), (8, board.READY)), Board4()
    cascade(one)
    one.rows = [(8, board.READY)]
    assert swept(one, fresh=True) == [8] and one.reads == 2
    assert cascade(other) == [8] and other.reads == 0


@pytest.mark.parametrize('how', ['own move', 'event', 'label'])
def test_a_move_or_a_label_changes_the_data_of_both_readers(how):
    from tangentswarm import boardcache, boards
    gql = Board4((7, board.READY), (8, board.READY))
    cascade(gql), swept(gql)
    if how == 'own move':
        board.move_card({'move': lambda item, col: None, 'OPT': {board.HUMAN_REVIEW: 'x'}}, 'I7', board.HUMAN_REVIEW, n=7, repo=PTW)
    elif how == 'event':
        ev = ('projects_v2_item', {'action': 'edited', 'projects_v2_item': {
            'node_id': 'I7', 'project_node_id': board.DEFAULT.id, 'content_type': 'PullRequest',
            'updated_at': '2027-01-01T00:01:00Z'}, 'changes': {'field_value': {
                'field_node_id': board.DEFAULT.status_field, 'field_name': 'Status',
                'from': {'id': board.OPTION[board.READY], 'name': board.READY},
                'to': {'id': board.OPTION[board.HUMAN_REVIEW], 'name': board.HUMAN_REVIEW}}}})
    else:
        ev = ('pull_request', {'action': 'labeled', 'repository': {'full_name': PTW}, 'pull_request': {
            'number': 7, 'updated_at': '2027-01-01T00:01:00Z', 'labels': [{'name': 'fast-track'}]}})
    if how != 'own move':
        boardcache.apply_event(*ev)
        boards.note_event(*ev)
    if how == 'label':
        from tangentswarm import promoted
        for cols in (promoted.read_columns(gql), boards.snapshot(gql, board.DEFAULT)):
            assert [p['labels'] for p in cols[board.READY] if p['number'] == 7] == [['fast-track']]
    else:
        assert cascade(gql) == swept(gql) == [8]
    assert gql.reads == 1


def test_a_failed_move_makes_the_sweep_read_the_board_again():
    gql = Board4((7, board.READY))
    cascade(gql), swept(gql)

    def broken(item, col):
        raise RuntimeError('a timeout after the write')
    with pytest.raises(RuntimeError):
        board.move_card({'move': broken, 'OPT': {board.HUMAN_REVIEW: 'x'}}, 'I7', board.HUMAN_REVIEW, n=7, repo=PTW)
    gql.rows = [(7, board.HUMAN_REVIEW)]
    assert swept(gql) == [] and cascade(gql) == [] and gql.reads == 2


def test_an_event_during_the_shared_read_is_not_lost():
    from tangentswarm import boardcache, boards
    gql = Board4((7, board.READY))
    real = gql.nodes

    def nodes():   # the answer is from before the merge; its event comes before the answer is kept
        got = real()
        ev = ('pull_request', {'action': 'closed', 'repository': {'full_name': PTW},
                               'pull_request': {'number': 7, 'updated_at': '2027-01-01T00:01:00Z'}})
        boardcache.apply_event(*ev)
        boards.note_event(*ev)
        return got
    gql.nodes = nodes
    cascade(gql)
    other = Board4()
    assert swept(other) == cascade(other) == [] and other.reads == 0


def test_a_failed_board_read_is_not_kept():
    gql = Board4((7, board.READY))
    gql.fail = True
    with pytest.raises(RuntimeError):
        cascade(gql)
    gql.fail = False
    assert swept(gql) == cascade(gql) == [7]
