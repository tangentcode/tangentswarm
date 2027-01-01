"""The sanity check (tangentswarm #43): board column rules, one Claude per worktree, and one
deduped report per pass (#82). Fake GitHub and /proc data only, no network."""
import json
import os

import pytest

from tangentswarm import alerts, board, boardcache, boards, sanity, watchdog as WD
from tangentswarm import webhook as W

T0 = 1_800_000_000.0
P = 'tangentcode/platform'
TS = 'tangentcode/tangentswarm'


def pr(n, col, draft=None, branch=None, closes=((1, ()),), repo=P, b=4):
    draft = col in sanity.DRAFT_COLS if draft is None else draft
    return dict(board=b, kind='pr', repo=repo, n=n, col=col, draft=draft, branch=branch or f'b{n}', labels=set(),
                closes=None if closes is None else [(i, set(lab)) for i, lab in closes])


def issue(n, col, labels=(), repo=P, b=4):
    return dict(board=b, kind='issue', repo=repo, n=n, col=col, draft=False, branch=None, labels=set(labels),
                closes=[])


def claude(pid, root, branch=None, repo=P):
    return dict(pid=pid, cwd=root, root=root, repo=repo, branch=branch)


def rules(found):
    return sorted((f['rule'], f['n']) for f in found)


# -- the rules --------------------------------------------------------------------------------

def test_a_clean_board_has_no_findings():
    cards = [issue(1, board.ACTIVE), pr(10, board.IN_PROGRESS, closes=[(1, ())]),
             issue(2, board.ACTIVE), pr(11, board.HUMAN_REVIEW, closes=[(2, ())]),
             issue(3, board.BACKLOG), issue(4, board.TRIAGE), issue(5, board.INBOX, labels=['work2']),
             pr(12, board.READY, closes=[(5, ['work2'])]),  # a work2 PR: no Active card
             pr(13, board.BLOCKED, closes=[(3, ())])]
    assert sanity.check(cards, [claude(1, '/w/platform.b10', 'b10')]) == []


def test_each_column_rule_has_its_finding():
    cards = [pr(1, None), issue(2, None),
             pr(3, board.BACKLOG), issue(4, board.READY), issue(5, board.DONE),
             pr(6, board.DONE), pr(7, board.CANCELED),
             pr(8, board.NEEDS_INPUT, draft=False), pr(9, board.BLOCKED, draft=False),
             pr(10, board.AUTO_REVIEW, draft=True), pr(11, board.STAGING, draft=True)]
    got = [r for r in rules(sanity.check(cards, [])) if r[0] != 'flow-pr-active-count']
    assert got == [('draft', 10), ('draft', 11), ('issue-in-pr-column', 4), ('issue-in-pr-column', 5),
                   ('no-status', 1), ('no-status', 2), ('not-draft', 8), ('not-draft', 9),
                   ('open-pr-in-canceled', 7), ('open-pr-in-done', 6), ('pr-in-issue-column', 3)]


def test_an_open_issue_in_canceled_is_not_a_finding():
    """tangentswarm #753 (platform #450): an issue canceled on purpose may stay open in Canceled."""
    cards = [issue(450, board.CANCELED), issue(451, board.CANCELED, b=6, repo=TS),
             issue(452, board.CANCELED, labels=['work2'])]
    assert sanity.check(cards, []) == []
    assert rules(sanity.check([issue(453, board.DONE)], [])) == [('issue-in-pr-column', 453)]


def test_a_column_that_workflow_md_does_not_name_is_one_finding():
    cards = [issue(1, 'Later'), pr(2, 'Later'), issue(3, 'Later', b=6)]
    got = sanity.check(cards, [])
    assert [(f['rule'], f['key']) for f in got] == [('unknown-column', 'unknown-column:project 4:Later'),
                                                    ('unknown-column', 'unknown-column:project 6:Later')]
    assert '2 open card(s)' in got[0]['text']


def test_deferred_is_a_valid_column_of_every_board_and_its_cards_are_never_flagged():
    """#82 rule 3, #1012 (methodology #444): Deferred is a hold column on every board. The same card
    numbers are on each board, and a column that no board has is still a finding there."""
    for b, repo in ((4, P), (6, TS), (10, 'tangentcode/minavo.app')):
        cards = [issue(1, sanity.DEFERRED, b=b, repo=repo), issue(2, sanity.DEFERRED, labels=['work2'], b=b, repo=repo),
                 pr(3, sanity.DEFERRED, draft=False, closes=[], b=b, repo=repo),
                 pr(4, sanity.DEFERRED, draft=True, closes=[(9, ())], b=b, repo=repo),
                 pr(5, sanity.DEFERRED, branch='nobody', b=b, repo=repo),
                 pr(6, sanity.DEFERRED, closes=None, b=b, repo=repo)]  # a board read with open PRs only
        assert sanity.check(cards, []) == []
        got = sanity.check(cards + [issue(7, 'Later', b=b, repo=repo)], [])
        assert [f['key'] for f in got] == [f'unknown-column:project {b}:Later']


def test_a_deferred_pr_counts_as_the_pr_of_its_active_issue():
    """#82 addendum: platform #471 in Active with PR #486 in Deferred is not an active-pr-count finding.
    #1012: the same on the other boards."""
    for b, repo in ((4, P), (6, TS), (10, 'tangentcode/minavo.app')):
        cards = [issue(471, board.ACTIVE, b=b, repo=repo), pr(486, sanity.DEFERRED, closes=[(471, ())], b=b, repo=repo)]
        assert sanity.check(cards, []) == []
        cards.append(pr(487, board.READY, closes=[(471, ())], b=b, repo=repo))  # a second PR is one too many
        got = sanity.check(cards, [])
        assert rules(got) == [('active-pr-count', 471)]
        assert 'flow column, Deferred or Blocked (#486, #487' in got[0]['text']


def blocked_pr(n, closes, repo=P, b=4, labels=(sanity.BLOCKED_LABEL,)):
    c = pr(n, board.BLOCKED, closes=closes, repo=repo, b=b)
    c['labels'] = set(labels)
    return c


def test_a_blocked_pr_counts_as_the_pr_of_its_active_issue():
    """tangentswarm #478: platform #794 in Active with its only PR #834 in Blocked (blocked label) is not an
    active-pr-count finding, on Project 4 and Project 6."""
    for b, repo in ((4, P), (6, TS)):
        cards = [issue(794, board.ACTIVE, repo=repo, b=b), blocked_pr(834, [(794, ())], repo=repo, b=b)]
        assert sanity.check(cards, []) == []
        cards.append(pr(835, board.READY, closes=[(794, ())], repo=repo, b=b))  # a second PR is one too many
        got = sanity.check(cards, [])
        assert rules(got) == [('active-pr-count', 794)]
        assert 'flow column, Deferred or Blocked (#834, #835' in got[0]['text']


def test_an_active_issue_with_no_pr_or_an_unlabeled_blocked_pr_still_has_the_finding():
    """tangentswarm #478: no PR at all is still a finding; a PR in Blocked without the blocked label does not
    count, and the same number in another repo does not count either."""
    assert rules(sanity.check([issue(794, board.ACTIVE)], [])) == [('active-pr-count', 794)]
    cards = [issue(794, board.ACTIVE), blocked_pr(834, [(794, ())], labels=())]
    assert rules(sanity.check(cards, [])) == [('active-pr-count', 794)]
    cards = [issue(794, board.ACTIVE), blocked_pr(834, [(794, ())], repo=TS)]
    assert rules(sanity.check(cards, [])) == [('active-pr-count', 794)]


def test_a_flow_pr_of_a_deferred_issue_is_not_flagged():
    cards = [issue(5, sanity.DEFERRED), pr(50, board.READY, closes=[(5, ())])]
    assert sanity.check(cards, []) == []


def test_an_issue_in_needs_input_goes_to_triage_or_discuss_or_its_pr_goes_there():
    """#82 rule 4: with no PR, the issue goes in Triage or Discuss; with a PR, the PR goes in
    Needs Input (and the issue in Active)."""
    got = sanity.check([issue(1, board.NEEDS_INPUT)], [])
    assert rules(got) == [('issue-in-needs-input', 1)] and 'Triage' in got[0]['text'] and 'Discuss' in got[0]['text']
    cards = [issue(2, board.NEEDS_INPUT), pr(20, board.NEEDS_INPUT, closes=[(2, ())])]
    got = sanity.check(cards, [])
    assert rules(got) == [('issue-in-needs-input', 2)]  # the PR finding is not sent twice
    assert 'its PR (#20) goes in Needs Input and the issue in Active' in got[0]['text']
    cards = [issue(3, board.NEEDS_INPUT), pr(30, board.BLOCKED, closes=[(3, ())])]
    assert 'its PR (#30)' in sanity.check(cards, [])[0]['text']


def test_an_issue_moves_to_active_as_soon_as_its_pr_is_made():
    """#82 rule 4: an issue with an open flow-column PR is in Active."""
    for col in (board.INBOX, board.TRIAGE, board.DISCUSS, board.BACKLOG):
        cards = [issue(1, col), pr(10, board.IN_PROGRESS, closes=[(1, ())])]
        got = sanity.check(cards, [claude(1, '/w/x', 'b10')])
        assert rules(got) == [('issue-not-active', 1)], col  # one finding, not a second one on the PR
        assert f'is in {col} but has an open PR (#10); it goes in Active' in got[0]['text']
    assert sanity.check([issue(1, board.BACKLOG), pr(10, board.BLOCKED, closes=[(1, ())])], []) == []
    assert sanity.check([issue(1, board.INBOX, labels=['work2']),
                         pr(10, board.READY, closes=[(1, ['work2'])])], []) == []


def test_in_progress_needs_a_draft_and_a_live_claude_on_its_branch():
    cards = [issue(1, board.ACTIVE), pr(10, board.IN_PROGRESS, draft=False, closes=[(1, ())])]
    assert rules(sanity.check(cards, [claude(1, '/w/x', 'b10')])) == [('not-draft', 10)]
    cards[1]['draft'] = True
    assert rules(sanity.check(cards, [claude(1, '/w/x', 'other')])) == [('no-live-claude', 10)]
    assert rules(sanity.check(cards, [claude(1, '/w/x', 'b10', repo=TS)])) == [('no-live-claude', 10)]  # other repo
    assert sanity.check(cards, [claude(1, '/w/x', 'b10', repo=None)]) == []  # no origin: branch alone
    assert sanity.check(cards, [], hold_prs={(P, 10)}) == []  # its Claude is starting now
    assert rules(sanity.check(cards, [], hold_prs={(TS, 10)})) == [('no-live-claude', 10)]  # another repo's #10


def test_a_stale_origin_or_a_moved_repo_does_not_hide_a_live_claude():
    """#94: origin tangentstorm/tangentswarm still matches the card's tangentcode/tangentswarm."""
    cards = [issue(1, board.ACTIVE, repo=TS), pr(10, board.IN_PROGRESS, repo=TS, closes=[(1, ())])]
    assert sanity.check(cards, [claude(1, '/w/x', 'b10', repo='tangentstorm/tangentswarm')]) == []
    assert sanity.check(cards, [claude(1, '/w/x', 'b10', repo='TangentCode/TangentSwarm')]) == []
    assert rules(sanity.check(cards, [claude(1, '/w/x', 'b10', repo='tangentstorm/platform')])) == \
        [('no-live-claude', 10)]  # another repo name on the same branch name


def test_human_review_has_no_cap_so_no_finding():
    """tangentswarm #210: the human-review-over-two rule is gone (Human Review has no cap)."""
    cards = [pr(n, board.HUMAN_REVIEW, closes=None) for n in (1, 2)] + \
            [pr(n, board.HUMAN_REVIEW, closes=None, repo=TS, b=6) for n in (3, 4, 5)]
    assert sanity.check(cards, []) == []
    assert 'human-review-over-two' not in sanity.RULES


def test_active_holds_open_issues_with_exactly_one_flow_pr_and_no_work2():
    cards = [issue(1, board.ACTIVE),                                     # no PR
             issue(2, board.ACTIVE), pr(20, board.READY, closes=[(2, ())]), pr(21, board.STAGING, closes=[(2, ())]),
             issue(3, board.ACTIVE, labels=['work2']), pr(30, board.READY, closes=[(3, ['work2'])]),
             issue(4, board.ACTIVE), pr(40, board.BLOCKED, closes=[(4, ())])]   # Parked is not a flow column
    got = rules(sanity.check(cards, []))
    assert got == [('active-pr-count', 1), ('active-pr-count', 2), ('active-pr-count', 4), ('active-work2', 3)]
    assert rules(sanity.check(cards[:1], [], hold_issues={(P, 1)})) == []  # launch in flight
    assert rules(sanity.check(cards[:1], [], hold_issues={(TS, 1)})) == [('active-pr-count', 1)]


def test_a_flow_pr_belongs_to_exactly_one_active_issue():
    cards = [pr(10, board.READY, closes=[]),                              # no closing link
             issue(1, board.BACKLOG), pr(11, board.READY, closes=[(1, ())]),   # its issue not in Active
             issue(2, board.ACTIVE), issue(3, board.ACTIVE),
             pr(12, board.READY, closes=[(2, ()), (3, ())])]               # two Active issues
    got = rules(sanity.check(cards, []))
    assert ('flow-pr-active-count', 10) in got and ('flow-pr-active-count', 12) in got
    assert ('issue-not-active', 1) in got and ('flow-pr-active-count', 11) not in got  # one finding: the issue card
    assert 'no closing link' in next(f['text'] for f in sanity.check(cards, []) if f['n'] == 10)


def test_project_6_cards_without_issue_data_skip_the_active_rules():
    cards = [pr(5, board.READY, closes=None, repo=TS, b=6)]
    assert sanity.check(cards, []) == []


def test_two_claudes_in_one_worktree_is_a_finding_keyed_by_the_worktree():
    got = sanity.check([], [claude(1, '/w/a'), claude(2, '/w/a'), claude(3, '/w/b'), claude(4, None)])
    assert [f['rule'] for f in got] == ['duplicate-claudes']
    assert got[0]['key'] == 'duplicate-claudes:/w/a' and 'pids 1, 2' in got[0]['text']


# -- reading the board ------------------------------------------------------------------------

def node(n, col, kind='PullRequest', draft=False, labels=(), closes=()):
    c = {'__typename': kind, 'number': n, 'state': 'OPEN', 'title': f't{n}', 'repository': {'nameWithOwner': P},
         'labels': {'nodes': [{'name': x} for x in labels]}}
    if kind == 'PullRequest':
        c.update(headRefName=f'b{n}', headRefOid='h' * 40, isDraft=draft, updatedAt='u',
                 closingIssuesReferences={'nodes': [{'number': i, 'repository': {'nameWithOwner': P},
                                                     'labels': {'nodes': [{'name': x} for x in lab]}}
                                                    for i, lab in closes]})
    status = {'name': col, 'optionId': board.OPTION[col]} if col else None
    return {'id': f'ITEM{n}', 'fieldValueByName': status, 'content': c}


def test_cards_from_the_project_4_snapshot():
    from boardfake import gql
    snap = boardcache.snapshot(gql([node(7, board.IN_PROGRESS, draft=True, closes=[(1, ['work2'])]),
                                    node(1, board.INBOX, kind='Issue', labels=['work2']), node(8, None)]), max_age=0)
    got = {c['n']: c for c in sanity.cards_from_snap(snap)}
    assert got[7]['kind'] == 'pr' and got[7]['draft'] and got[7]['branch'] == 'b7' and got[7]['col'] == board.IN_PROGRESS
    assert got[7]['closes'] == [(1, {'work2'})] and got[1]['labels'] == {'work2'} and got[8]['col'] is None


def test_cards_from_another_board_carry_the_branch():
    b6 = board.BOARDS[1]
    page = {'organization': {'projectV2': {'items': {'pageInfo': {'hasNextPage': False, 'endCursor': None}, 'nodes': [
        {'id': 'I1', 'fieldValueByName': {'name': 'In Progress', 'optionId': b6.option[board.IN_PROGRESS]},
         'content': {'__typename': 'PullRequest', 'number': 79, 'state': 'OPEN', 'isDraft': True,
                     'headRefName': 'feat/x', 'headRefOid': 'h', 'repository': {'nameWithOwner': TS},
                     'labels': {'nodes': []}, 'closingIssuesReferences': {'nodes': []}}}]}}}}
    assert boards.open_prs(lambda q, **v: page, b6)[board.IN_PROGRESS][0]['branch'] == 'feat/x'
    (c,) = sanity.cards_from_board(lambda q, **v: page, b6)
    assert (c['repo'], c['n'], c['branch'], c['draft'], c['closes'], c['board']) == (TS, 79, 'feat/x', True, None, 6)


# -- live Claudes from /proc ------------------------------------------------------------------

def git_repo(path, branch, url='git@github.com:tangentcode/platform.git'):
    (path / '.git').mkdir(parents=True)
    (path / '.git' / 'HEAD').write_text(f'ref: refs/heads/{branch}\n')
    (path / '.git' / 'config').write_text(f'[core]\n\tbare = false\n[remote "origin"]\n\turl = {url}\n'
                                          '[remote "fork"]\n\turl = https://github.com/me/fork.git\n')
    return path


def git_worktree(main, path, branch):
    gd = main / '.git' / 'worktrees' / path.name
    gd.mkdir(parents=True)
    (gd / 'HEAD').write_text(f'ref: refs/heads/{branch}\n')
    (gd / 'commondir').write_text('../..\n')
    path.mkdir(parents=True)
    (path / '.git').write_text(f'gitdir: {gd}\n')
    return path


def fake_proc(tmp_path, procs):
    root = tmp_path / 'proc'
    root.mkdir()
    for pid, (comm, cmd, cwd, ppid) in procs.items():
        d = root / str(pid)
        d.mkdir()
        (d / 'comm').write_text(comm + '\n')
        (d / 'cmdline').write_bytes(cmd.replace(' ', '\0').encode())
        (d / 'stat').write_text(f"{pid} ({comm}) S {ppid} " + ' '.join(['0'] * 30))
        os.symlink(str(cwd), d / 'cwd')
    return root


def test_git_info_reads_the_origin_and_branch_of_a_checkout_and_a_worktree(tmp_path):
    main = git_repo(tmp_path / 'platform', 'main')
    wt = git_worktree(main, tmp_path / 'platform.feat', 'feat/x')
    assert sanity.git_info(str(main)) == (P, 'main')
    assert sanity.git_info(str(wt)) == (P, 'feat/x')
    (wt / 'sub').mkdir()
    assert sanity.worktree_root(str(wt / 'sub')) == str(wt) and sanity.worktree_root('/') is None


def test_git_info_names_the_branch_of_a_rebase_in_progress(tmp_path):
    """#94: during a rebase HEAD is detached; rebase-merge or rebase-apply/head-name names the branch."""
    main = git_repo(tmp_path / 'platform', 'main')
    for kind in ('rebase-merge', 'rebase-apply'):
        wt = git_worktree(main, tmp_path / f'platform.{kind}', 'feat/x')
        gd = main / '.git' / 'worktrees' / wt.name
        (gd / 'HEAD').write_text('0123456789abcdef0123456789abcdef01234567\n')
        assert sanity.git_info(str(wt)) == (P, None)  # detached, no rebase
        (gd / kind).mkdir()
        (gd / kind / 'head-name').write_text('refs/heads/feat/x\n')
        assert sanity.git_info(str(wt)) == (P, 'feat/x'), kind
    (main / '.git' / 'HEAD').write_text('0123456789abcdef0123456789abcdef01234567\n')
    (main / '.git' / 'rebase-merge').mkdir()
    (main / '.git' / 'rebase-merge' / 'head-name').write_text('refs/heads/main\n')
    assert sanity.git_info(str(main)) == (P, 'main')  # a main checkout too
    (main / '.git' / 'rebase-merge' / 'head-name').write_text('detached HEAD\n')
    assert sanity.git_info(str(main)) == (P, None)  # a rebase of a detached HEAD: no branch


def test_a_live_claude_mid_rebase_counts_on_its_branch(tmp_path):
    """#94: a worker mid-rebase in a worktree with a stale origin is still the live Claude of its PR."""
    main = git_repo(tmp_path / 'tangentswarm', 'main', url='https://github.com/tangentstorm/tangentswarm.git')
    wt = git_worktree(main, tmp_path / 'tangentswarm.b10', 'b10')
    gd = main / '.git' / 'worktrees' / wt.name
    (gd / 'HEAD').write_text('0123456789abcdef0123456789abcdef01234567\n')
    (gd / 'rebase-merge').mkdir()
    (gd / 'rebase-merge' / 'head-name').write_text('refs/heads/b10\n')
    got = sanity.live_claudes(proc=fake_proc(tmp_path, {10: ('claude', 'claude', wt, 1)}), uid=os.getuid())
    assert [(c['repo'], c['branch']) for c in got] == [('tangentstorm/tangentswarm', 'b10')]
    cards = [issue(1, board.ACTIVE, repo=TS), pr(10, board.IN_PROGRESS, repo=TS, closes=[(1, ())])]
    assert sanity.check(cards, got) == []


def test_live_claudes_finds_each_top_claude_with_its_worktree(tmp_path):
    main = git_repo(tmp_path / 'platform', 'main')
    a = git_worktree(main, tmp_path / 'platform.a', 'a')
    b = git_worktree(main, tmp_path / 'platform.b', 'b')
    (a / 'web').mkdir()
    root = fake_proc(tmp_path, {10: ('claude', 'claude --resume x', a, 1),
                                11: ('claude', 'claude', a / 'web', 1),
                                12: ('bash', 'bash -c claude -p hi', a, 11),
                                13: ('claude', 'claude -p hi', a, 12),  # a Claude started by a Claude
                                14: ('claude', 'claude', b, 1),
                                15: ('python3', 'python3 -m pytest', b, 14)})
    got = sanity.live_claudes(proc=root, uid=os.getuid())
    assert [(c['pid'], c['branch']) for c in got] == [(10, 'a'), (11, 'a'), (14, 'b')]
    assert {c['root'] for c in got} == {str(a), str(b)} and got[0]['repo'] == P
    found = sanity.check([], got)
    assert [f['rule'] for f in found] == ['duplicate-claudes'] and str(a) in found[0]['text']


# -- report: grace, one alert and one incident per pass, dedupe --------------------------------

class Sink:
    def __init__(self, results=None):
        self.alerts, self.incidents, self.results = [], [], list(results or [])

    def alert(self, text, key, pr=None):
        self.alerts.append((text, key, pr))

    def incident(self, key, title, what, **kw):
        self.incidents.append((key, title, what))
        return self.results.pop(0) if self.results else f'https://github.com/tangentcode/methodology/issues/{len(self.incidents)}'

    def run(self, found, now, apply=True):
        return sanity.report(found, now, apply=apply, alert=self.alert, incident=self.incident, grace=600)


F1 = sanity.finding('not-draft', 'PR tangentcode/platform#8 is in Parked but is not a draft', P, 8, board_no=4)
F2 = sanity.finding('duplicate-claudes', '2 live Claudes in the worktree /w/a: pids 1, 2', scope='/w/a')


def test_a_finding_waits_its_grace_then_is_told_and_filed_once():
    s = Sink()
    lines, due = s.run([F1, F2], T0)
    assert due == T0 + 600 and s.alerts == [] and s.incidents == [] and all(x.startswith('pending') for x in lines)
    lines, due = s.run([F1, F2], T0 + 600)
    assert due is None and len(s.alerts) == 1 and len(s.incidents) == 1  # #82: one ticket for the pass
    assert '2 new finding(s)' in s.alerts[0][0] and s.alerts[0][2] == 8
    assert 'issues/1' in s.alerts[0][0]  # the message names the ticket
    (key, title, what), = s.incidents
    assert title.startswith('sanity: 2 finding(s)') and '(+1 more)' in title
    assert F1['text'] in what and F2['text'] in what and 'Rule `duplicate-claudes`' in what and 'Rule `not-draft`' in what
    s.run([F1, F2], T0 + 4200)  # the hourly backstop: same findings, nothing new
    assert len(s.alerts) == 1 and len(s.incidents) == 1


def test_only_new_findings_make_a_report_and_each_finding_is_reported_once():
    """#82 rules 1 and 2: a later pass reports only its new findings, in one ticket and one message."""
    F3 = sanity.finding('draft', 'PR tangentcode/platform#9 is in Ready but is a draft', P, 9, board_no=4)
    s = Sink()
    s.run([F1, F2], T0)
    s.run([F1, F2], T0 + 600)
    s.run([F1, F2, F3], T0 + 700)
    s.run([F1, F2, F3], T0 + 1300)
    assert len(s.incidents) == 2 and len(s.alerts) == 2
    _, title, what = s.incidents[1]
    assert F3['text'] in what and F1['text'] not in what and F2['text'] not in what
    assert '1 new finding(s)' in s.alerts[1][0] and F1['text'] not in s.alerts[1][0]
    s.run([F1, F2, F3], T0 + 9000)
    assert len(s.incidents) == 2 and len(s.alerts) == 2


def test_a_finding_that_clears_inside_its_grace_is_never_reported():
    s = Sink()
    s.run([F1], T0)
    lines, _ = s.run([], T0 + 300)
    s.run([], T0 + 900)
    assert s.alerts == [] and s.incidents == [] and lines == [f"resolved: {F1['text']}"]


def test_a_capped_ticket_is_tried_again_and_a_dup_counts_as_filed():
    s = Sink(results=['capped', 'dup'])
    s.run([F1], T0)
    lines, due = s.run([F1], T0 + 600)
    assert due == T0 + 600 + sanity.RETRY and any('not filed (capped)' in x for x in lines) and len(s.alerts) == 1
    lines, due = s.run([F1], T0 + 1200)
    assert due is None and len(s.incidents) == 2 and len(s.alerts) == 1  # told once only
    s.run([F1], T0 + 1800)
    assert len(s.incidents) == 2


def test_a_finding_that_comes_back_is_a_new_incident():
    """A finding that is gone longer than FORGET (tangentswarm #399) is resolved; if it comes
    back after that, it is new again."""
    s = Sink()
    s.run([F1], T0)
    s.run([F1], T0 + 600)
    s.run([], T0 + 700)
    lines, _ = s.run([], T0 + 700 + sanity.FORGET)
    assert lines == [f"resolved: {F1['text']}"]
    back = T0 + 700 + sanity.FORGET + 100
    s.run([F1], back)
    s.run([F1], back + 600)
    assert len(s.incidents) == 2 and len(s.alerts) == 2
    assert s.incidents[0][0] != s.incidents[1][0]  # a new key: alerts.incident does not drop it as a dup


def test_a_short_read_does_not_file_the_same_findings_again(monkeypatch):
    """tangentswarm #399 (methodology #286 and #288): one pass sees none of the filed findings
    (a short board read), the next pass sees them all again. They keep their first-seen time
    and their ticket, and no second incident is filed."""
    monkeypatch.setattr(sanity, 'FORGET', 10 * (sanity.RETRY + 1200))  # longer than every gap here
    s = Sink()
    s.run([F1, F2], T0)
    s.run([F1, F2], T0 + 600)
    assert len(s.incidents) == 1 and len(s.alerts) == 1
    lines, _ = s.run([], T0 + 1000)  # the short read
    assert not any(x.startswith('resolved') for x in lines) and len(lines) == 2
    assert all(x.startswith(f'gone (kept {sanity.FORGET} s') for x in lines)
    lines, _ = s.run([], T0 + 1030)  # still gone: said once only
    assert lines == []
    for t in (T0 + 1060, T0 + 1060 + 600, T0 + 1060 + 1200):
        s.run([F1, F2], t)
    assert len(s.incidents) == 1 and len(s.alerts) == 1
    st = json.loads(sanity.state_path().read_text())['open']
    for f in (F1, F2):
        assert st[f['key']]['first'] == T0 and st[f['key']]['filed'].endswith('/issues/1')
        assert 'gone' not in st[f['key']]  # it is back


def test_two_watchdogs_across_a_restart_file_one_incident(monkeypatch):
    """tangentswarm #399: the check the issue asks for. A watchdog files the findings, its
    last pass sees none of them, it stops; a new watchdog (a restart or a deploy) sees the
    same findings again. One incident in all."""
    from boardfake import gql
    found = [[F1, F2]]
    monkeypatch.setattr(sanity, 'gather', lambda g, snap, now, failed=None, **kw: found[0])
    monkeypatch.setattr(sanity, 'GRACE', 600)
    monkeypatch.setattr(sanity, 'FORGET', 3600)
    filed = []

    def watchdog():
        return WD.Watchdog(g={'gql': gql([])}, panes=type('P', (), {'latest': {}})(), out=lambda line: None,
                           alert=lambda text, key, pr=None, st=None: True,
                           incident=lambda key, title, what, **kw: filed.append(key) or f'https://x/{len(filed)}')
    snap = {'prs': [], 'issues': []}
    w = watchdog()
    w.sanity_pass(snap, T0, 'startup')
    w.sanity_pass(snap, T0 + 600, 'recheck')
    found[0] = []
    w.sanity_pass(snap, T0 + 700, 'board change')
    found[0] = [F1, F2]
    w = watchdog()  # the restart
    for t in (T0 + 760, T0 + 760 + 600, T0 + 760 + 1200):
        w.sanity_pass(snap, t, 'run')
    assert len(filed) == 1


def test_a_gone_finding_is_resolved_after_forget(monkeypatch):
    """tangentswarm #399: the keep time is SANITY_FORGET (read from the knob, not a fixed number)."""
    monkeypatch.setattr(sanity, 'FORGET', 1234)
    s = Sink()
    s.run([F1], T0)
    s.run([F1], T0 + 600)
    assert s.run([], T0 + 700)[0] == [f"gone (kept 1234 s in case it comes back): {F1['text']}"]
    assert s.run([], T0 + 700 + 1233)[0] == []
    assert s.run([], T0 + 700 + 1234)[0] == [f"resolved: {F1['text']}"]
    assert json.loads(sanity.state_path().read_text())['open'] == {}


def test_a_finding_that_returns_after_forget_with_no_pass_between_is_new(monkeypatch):
    """Codex on PR #400: the gone record expires even when no pass ran while it was gone (a
    watchdog stopped overnight). The finding comes back new: a new first-seen time, its grace,
    and a new incident and alert."""
    monkeypatch.setattr(sanity, 'FORGET', 100)
    s = Sink()
    s.run([F1], T0)
    s.run([F1], T0 + 600)
    s.run([], T0 + 620)
    back = T0 + 620 + 100
    lines, _ = s.run([F1], back)
    assert any(x.startswith('pending') for x in lines)
    assert json.loads(sanity.state_path().read_text())['open'][F1['key']]['first'] == back
    s.run([F1], back + 600)
    assert len(s.incidents) == 2 and len(s.alerts) == 2


def test_a_finding_that_returns_just_before_forget_keeps_its_record(monkeypatch):
    """The other side of the deadline: back at FORGET - 1 s, the same finding, nothing new."""
    monkeypatch.setattr(sanity, 'FORGET', 100)
    s = Sink()
    s.run([F1], T0)
    s.run([F1], T0 + 600)
    s.run([], T0 + 620)
    s.run([F1], T0 + 620 + 99)
    s.run([F1], T0 + 620 + 99 + 600)
    assert len(s.incidents) == 1 and len(s.alerts) == 1
    assert json.loads(sanity.state_path().read_text())['open'][F1['key']]['first'] == T0


def test_a_gone_finding_kept_by_an_unread_board_still_expires_on_return(monkeypatch):
    """Codex on PR #400, neighbor: an unread board keeps a gone record as it is, past FORGET.
    When the finding returns after FORGET, it is new all the same."""
    monkeypatch.setattr(sanity, 'FORGET', 100)
    s = Sink()
    s.run([F1], T0)
    s.run([F1], T0 + 600)
    s.run([], T0 + 620)
    sanity.report([], T0 + 800, apply=True, alert=s.alert, incident=s.incident, grace=600, unread={4})
    assert 'gone' in json.loads(sanity.state_path().read_text())['open'][F1['key']]
    s.run([F1], T0 + 900)
    s.run([F1], T0 + 1500)
    assert len(s.incidents) == 2 and len(s.alerts) == 2


def test_a_gone_finding_keeps_its_gone_time_on_a_late_pass(monkeypatch):
    """tangentswarm #399, out of order: a pass with an older time than the stored gone time (two
    processes) keeps the record and does not move its gone time."""
    monkeypatch.setattr(sanity, 'FORGET', 10 * (sanity.RETRY + 1200))  # longer than every gap here
    s = Sink()
    s.run([F1], T0)
    s.run([F1], T0 + 600)
    s.run([], T0 + 900)
    s.run([], T0 + 800)
    st = json.loads(sanity.state_path().read_text())['open']
    assert st[F1['key']]['gone'] == T0 + 900
    s.run([F1], T0 + 950)
    assert len(s.incidents) == 1


def test_a_gone_ticket_retry_keeps_its_key(monkeypatch):
    """tangentswarm #399 with #333: a ticket that was tried and not filed keeps its key while its
    finding is gone, so the retry still reuses the issue it may have opened."""
    monkeypatch.setattr(sanity, 'FORGET', 10 * (sanity.RETRY + 1200))  # longer than every gap here
    s = Sink(results=['capped'])
    s.run([F1], T0)
    s.run([F1], T0 + 600)
    s.run([], T0 + 700)
    s.run([F1], T0 + 800 + sanity.RETRY)
    assert len(s.incidents) == 2 and s.incidents[0][0] == s.incidents[1][0]
    assert len(s.alerts) == 1


def test_a_gone_finding_is_not_written_in_a_dry_run(monkeypatch):
    monkeypatch.setattr(sanity, 'FORGET', 10 * (sanity.RETRY + 1200))  # longer than every gap here
    s = Sink()
    s.run([F1], T0)
    s.run([F1], T0 + 600)
    before = sanity.state_path().read_text()
    lines, _ = s.run([], T0 + 700, apply=False)
    assert lines[0].startswith('gone') and sanity.state_path().read_text() == before


def test_a_dry_run_says_what_it_would_do_and_writes_nothing():
    s = Sink()
    lines, _ = s.run([F1], T0, apply=False)
    assert lines[0].startswith('pending') and not sanity.state_path().exists()
    s.run([F1], T0)  # the real first sighting
    lines, _ = s.run([F1], T0 + 600, apply=False)
    assert s.alerts == [] and s.incidents == []
    assert any(x.startswith('would file one incident for 1 finding(s)') for x in lines) and any('would tell swarmbot' in x for x in lines)
    assert json.loads(sanity.state_path().read_text())['open'][F1['key']]['told'] is False


def test_the_default_incident_goes_to_project_6_once_per_key(monkeypatch):
    from incidentfake import FakeGh
    sh = FakeGh(900)
    calls = sh.calls
    monkeypatch.setattr(alerts, 'record', lambda *a, **k: None)
    inc = lambda key, title, what, **kw: alerts.incident(key, title, what, sh=sh, now=lambda: T0, **kw)  # noqa: E731
    sanity.report([F1], T0, apply=True, alert=lambda *a, **k: None, incident=inc, grace=0)
    sanity.report([F1], T0 + 60, apply=True, alert=lambda *a, **k: None, incident=inc, grace=0)
    assert sh.steps().count('create') == 1 and sh.steps()[-1] == 'add'
    assert calls[0][calls[0].index('--repo') + 1] == 'tangentcode/methodology'


def test_a_failed_ticket_is_retried_with_its_key_and_never_files_a_duplicate(monkeypatch):
    """tangentswarm #333: the issue was created, the project add hit 'unknown owner type', and
    a new finding came in before the retry. The retry reuses the issue under the same key; the
    new finding waits for its own ticket."""
    from incidentfake import FakeGh
    sh = FakeGh(242, fail={'add': ['unknown owner type']}, reset=T0 + 1500)
    monkeypatch.setattr(alerts, 'record', lambda *a, **k: None)
    t = [T0]
    keys = []

    def inc(key, title, what, **kw):
        keys.append(key)
        return alerts.incident(key, title, what, sh=sh, now=lambda: t[0], **kw)
    F3 = sanity.finding('draft', 'PR tangentcode/platform#9 is in Ready but is a draft', P, 9, board_no=4)
    rep = lambda found: sanity.report(found, t[0], apply=True, alert=lambda *a, **k: None,  # noqa: E731
                                      incident=inc, grace=600)
    rep([F1])  # first seen
    t[0] = T0 + 600
    lines, due = rep([F1])
    assert any('not filed (limited' in x for x in lines) and due == T0 + 1500  # waits for the reset
    t[0] = T0 + 900  # a board poke inside the backoff: no gh call
    rep([F1, F3])
    n = len(sh.calls)
    t[0] = T0 + 1300
    rep([F1, F3])
    assert len(sh.calls) == n
    t[0] = T0 + 1501
    lines, due = rep([F1, F3])
    assert sh.steps().count('create') == 1 and keys[-1] == keys[0]
    assert any('/issues/242' in x for x in lines) and due == T0 + 1501 + sanity.RETRY
    t[0] = T0 + 1501 + sanity.RETRY
    rep([F1, F3])
    assert sh.steps().count('create') == 2 and keys[-1] != keys[0]  # F3 alone, on its own ticket
    st = json.loads(sanity.state_path().read_text())['open']
    assert st[F1['key']]['filed'].endswith('/issues/242') and st[F3['key']]['filed'].endswith('/issues/243')


# -- triggers: startup, board change, hourly, recheck -------------------------------------------

def test_the_watchdog_runs_the_check_at_startup_on_a_board_change_hourly_and_on_recheck(monkeypatch):
    from boardfake import gql
    runs = []
    monkeypatch.setattr(sanity, 'gather', lambda g, snap, now, failed=None, **kw: runs.append(now) or [F1])
    monkeypatch.setattr(sanity, 'GRACE', 600)
    monkeypatch.setattr(sanity, 'CHANGE_GAP', 0)  # tangentswarm #568: the gap has its own test
    w = WD.Watchdog(g={'gql': gql([])}, panes=type('P', (), {'latest': {}})(), out=lambda line: None,
                    alert=lambda text, key, pr=None, st=None: True,
                    incident=lambda key, title, what, **kw: 'https://x/1')
    snap = {'prs': [node(7, board.IN_PROGRESS)], 'issues': []}
    assert w.sanity_tick(snap, T0)[0].startswith('sanity (startup): pending')
    assert w.sanity_tick(snap, T0 + 60) == []                               # nothing changed
    moved = {'prs': [node(7, board.AUTO_REVIEW)], 'issues': []}
    assert w.sanity_tick(moved, T0 + 120)[0].startswith('sanity (board change)')
    assert w.sanity_tick(moved, T0 + 180) == []
    sanity.poke()                                                         # a webhook board event
    os.utime(sanity.poke_path(), (T0 + 200, T0 + 200))
    assert w.sanity_tick(moved, T0 + 240)[0].startswith('sanity (board change)')
    assert w.sanity_tick(moved, T0 + 590) == []
    assert w.sanity_tick(moved, T0 + 610)[0].startswith('sanity (recheck)')  # F1's grace ended
    assert w.sanity_tick(moved, T0 + 700) == []
    assert w.sanity_tick(moved, T0 + 610 + sanity.EVERY)[0].startswith('sanity (hourly)')
    assert len(runs) == 5


def test_a_dry_watchdog_never_writes_the_sanity_state(monkeypatch):
    from boardfake import gql
    monkeypatch.setattr(sanity, 'gather', lambda g, snap, now, failed=None, **kw: [F1])
    w = WD.Watchdog(g={'gql': gql([])}, panes=type('P', (), {'latest': {}})(), out=lambda line: None, dry=True)
    w.sanity_tick({'prs': [], 'issues': []}, T0)
    assert not sanity.state_path().exists()


def test_a_project_board_event_pokes_the_sanity_check():
    assert not sanity.poke_path().exists()
    W.classify('projects_v2_item', {'action': 'edited', 'projects_v2_item': {'project_node_id': 'other'},
                                    'changes': {'field_value': {'field_node_id': 'f'}}})
    assert sanity.poked_at() > 0


def test_a_failed_sanity_pass_is_tried_again_after_the_retry(monkeypatch):
    from boardfake import gql
    calls = []

    def gather(g, snap, now, failed=None, **kw):
        calls.append(now)
        if len(calls) == 1:
            raise RuntimeError('gh api graphql: rate limited')
        return []
    monkeypatch.setattr(sanity, 'gather', gather)
    lines = []
    w = WD.Watchdog(g={'gql': gql([])}, panes=type('P', (), {'latest': {}})(), out=lines.append)
    snap = {'prs': [], 'issues': []}
    w.step('sanity', w.sanity_tick, snap, T0)
    assert 'rate limited' in lines[-1]
    assert w.sanity_tick(snap, T0 + sanity.RETRY - 1) == []
    assert w.sanity_tick(snap, T0 + sanity.RETRY)[0].startswith('sanity (recheck)')


def test_a_failed_board_read_still_runs_the_other_checks_and_keeps_its_findings(monkeypatch):
    """Codex on PR #79: a Project 6 read error must not stop the Project 4 and Claude
    checks, and must not resolve (then file again) the Project 6 findings."""
    from boardfake import gql
    F6 = sanity.finding('draft', 'PR tangentcode/tangentswarm#5 is in Ready but is a draft', TS, 5, board_no=6)
    s = Sink()
    s.run([F1, F6], T0)
    s.run([F1, F6], T0 + 600)
    assert len(s.incidents) == 1

    def broken(gql_, b):
        raise RuntimeError('gh api graphql: rate limited')
    monkeypatch.setattr(sanity, 'cards_from_board', broken)
    snap = boardcache.snapshot(gql([node(8, board.BLOCKED, draft=False, closes=[(1, ())])]), max_age=0)
    failed = {}
    found = sanity.gather({'gql': None}, snap, T0 + 700, claudes=[], failed=failed, units=[])
    assert [f['key'] for f in found] == [F1['key']] and 'rate limited' in failed[6]
    lines, due = sanity.report(found, T0 + 700, apply=True, alert=s.alert, incident=s.incident, grace=600,
                               unread={6})
    assert not any(x.startswith('resolved') for x in lines) and due == T0 + 700 + sanity.RETRY
    s.run([F1, F6], T0 + 1300)  # the read works again: the same finding, not a new incident
    assert len(s.incidents) == 1 and len(s.alerts) == 1
    s.run([F1], T0 + 1400)  # tangentswarm #399: F6 was filed, so it is kept as gone for FORGET s
    assert json.loads(sanity.state_path().read_text())['open'][F6['key']]['gone'] == T0 + 1400
    s.run([F1], T0 + 1400 + sanity.FORGET)
    assert F6['key'] not in json.loads(sanity.state_path().read_text())['open']


def test_gather_holds_only_the_platform_numbers_of_the_launch_records(monkeypatch):
    """Codex on PR #79: an unstarted platform #79 must not hide tangentswarm #79."""
    from tangentswarm import slots
    monkeypatch.setattr(slots, 'load', lambda: {'unstarted': {'79': {'issue': 43}}})
    monkeypatch.setattr(sanity, 'cards_from_board', lambda gql_, b: [pr(79, board.IN_PROGRESS, repo=TS, b=6, closes=None)])
    snap = {'prs': [node(79, board.IN_PROGRESS, draft=True, closes=[(43, ())])],
            'issues': [node(43, board.ACTIVE, kind='Issue')], 'at': T0}
    got = rules(sanity.gather({'gql': None}, snap, T0, claudes=[], units=[]))
    assert got == [('no-live-claude', 79)]
    assert next(f for f in sanity.gather({'gql': None}, snap, T0, claudes=[], units=[]))['repo'] == TS


def test_a_pr_waiting_for_a_claude_is_no_live_claude_finding(monkeypatch):
    """tangentswarm #101: an In Progress PR with a queued revive waits for a Claude: valid."""
    from tangentswarm import slots
    monkeypatch.setattr(slots, 'load', lambda: {'unstarted': {}, 'queued': {'79': {'text': 'x'}}})
    monkeypatch.setattr(sanity, 'cards_from_board', lambda gql_, b: [])
    snap = {'prs': [node(79, board.IN_PROGRESS, draft=True, closes=[(43, ())]),
                    node(80, board.IN_PROGRESS, draft=True, closes=[(44, ())])],
            'issues': [node(43, board.ACTIVE, kind='Issue'), node(44, board.ACTIVE, kind='Issue')], 'at': T0}
    got = rules(sanity.gather({'gql': None}, snap, T0, claudes=[], units=[]))
    assert got == [('no-live-claude', 80)]


# -- parked Claudes (tangentswarm #261) -------------------------------------------------------

PARKED_HEAD = 'parked_at\tsession_id\tpane\twindow\tcwd\tbranch\tpr\trss_kb\tresume_cmd\n'


def parked_row(cwd, branch, pr_='PR #10', sid='s1'):
    return f'2026-12-06 02:03:06 UTC\t{sid}\t%355\tswarm-10-x\t{cwd}\t{branch}\t{pr_}\t1\tclaude --resume {sid}\n'


def test_a_claude_parked_in_claude_parked_tsv_counts_as_live(tmp_path):
    """#261: swarm-park-idle parked the worker of tangentswarm #192: no no-live-claude finding."""
    main = git_repo(tmp_path / 'tangentswarm', 'main', url='https://github.com/tangentcode/tangentswarm.git')
    wt = git_worktree(main, tmp_path / 'tangentswarm.b10', 'b10')
    tsv = tmp_path / 'claude-parked.tsv'
    tsv.write_text(PARKED_HEAD + parked_row(wt, 'b10') + parked_row(wt, 'b10', sid='s2'))
    got = sanity.parked_claudes(tsv)
    assert [(c['pid'], c['root'], c['repo'], c['branch'], c['parked']) for c in got] == \
        [(None, str(wt), TS, 'b10', True)]  # one per worktree and branch
    cards = [issue(1, board.ACTIVE, repo=TS), pr(10, board.IN_PROGRESS, repo=TS, closes=[(1, ())])]
    assert sanity.check(cards, got) == []
    assert rules(sanity.check(cards, [])) == [('no-live-claude', 10)]  # not parked: still a finding


def test_a_parked_row_counts_in_its_own_repo_only(tmp_path):
    """Class 4: the row names a bare PR number; the repo comes from its worktree."""
    main = git_repo(tmp_path / 'platform', 'main')
    wt = git_worktree(main, tmp_path / 'platform.b10', 'b10')
    tsv = tmp_path / 'claude-parked.tsv'
    tsv.write_text(PARKED_HEAD + parked_row(wt, 'b10'))
    cards = [issue(1, board.ACTIVE, repo=TS), pr(10, board.IN_PROGRESS, repo=TS, closes=[(1, ())])]
    assert rules(sanity.check(cards, sanity.parked_claudes(tsv))) == [('no-live-claude', 10)]


def test_a_stale_parked_row_does_not_count(tmp_path):
    """The file is a log: a row of a gone worktree, or of a worktree now on another branch, is stale."""
    main = git_repo(tmp_path / 'tangentswarm', 'main', url='https://github.com/tangentcode/tangentswarm.git')
    wt = git_worktree(main, tmp_path / 'tangentswarm.other', 'other')
    tsv = tmp_path / 'claude-parked.tsv'
    tsv.write_text(PARKED_HEAD + parked_row(wt, 'b10') + parked_row(tmp_path / 'gone', 'b10')
                   + 'short\trow\n')
    assert sanity.parked_claudes(tsv) == []
    assert sanity.parked_claudes(tmp_path / 'missing.tsv') == []


def test_a_parked_and_a_resumed_claude_in_one_worktree_are_not_duplicates(tmp_path):
    main = git_repo(tmp_path / 'tangentswarm', 'main', url='https://github.com/tangentcode/tangentswarm.git')
    wt = git_worktree(main, tmp_path / 'tangentswarm.b10', 'b10')
    tsv = tmp_path / 'claude-parked.tsv'
    tsv.write_text(PARKED_HEAD + parked_row(wt, 'b10'))
    live = sanity.live_claudes(proc=fake_proc(tmp_path, {10: ('claude', 'claude', wt, 1)}), uid=os.getuid())
    assert sanity.check([], live + sanity.parked_claudes(tsv)) == []


def test_gather_reads_the_parked_claudes(tmp_path, monkeypatch):
    """#261: gather adds the parked Claudes to the live ones."""
    from tangentswarm import slots
    main = git_repo(tmp_path / 'platform', 'main')
    wt = git_worktree(main, tmp_path / 'platform.b79', 'b79')
    tsv = tmp_path / 'claude-parked.tsv'
    tsv.write_text(PARKED_HEAD + parked_row(wt, 'b79'))
    monkeypatch.setattr(sanity, 'PARKED_TSV', tsv)
    monkeypatch.setattr(sanity, 'live_claudes', lambda: [])
    monkeypatch.setattr(slots, 'load', lambda: {'unstarted': {}, 'queued': {}})
    monkeypatch.setattr(sanity, 'cards_from_board', lambda gql_, b: [])
    snap = {'prs': [node(79, board.IN_PROGRESS, draft=True, closes=[(43, ())]),
                    node(80, board.IN_PROGRESS, draft=True, closes=[(44, ())])],
            'issues': [node(43, board.ACTIVE, kind='Issue'), node(44, board.ACTIVE, kind='Issue')], 'at': T0}
    assert rules(sanity.gather({'gql': None}, snap, T0, units=[])) == [('no-live-claude', 80)]


def test_a_claude_on_a_vN_copy_is_the_live_worker_of_its_pr():
    """tangentswarm #168: the worker of #10 (branch b10) checked out b10-v38 in ~/ver/platform.b10."""
    cards = [issue(1, board.ACTIVE), pr(10, board.IN_PROGRESS, closes=[(1, ())])]
    assert sanity.check(cards, [claude(1, '/h/ver/platform.b10', 'b10-v38')]) == []
    assert rules(sanity.check(cards, [claude(1, '/h/ver/platform.other', 'b10-v38')])) == [('no-live-claude', 10)]
    assert rules(sanity.check(cards, [claude(1, '/h/ver/platform.b10', 'b10-v38', repo=TS)])) == \
        [('no-live-claude', 10)]  # another repo's folder of the same name
    assert sanity.check(cards, [], parked={('platform', 'b10')}) == []  # parked_branches gives the folder


# -- Needs Input exits and the start hold (tangentswarm #286) ---------------------------------

def test_a_pr_that_just_left_needs_input_is_no_live_claude_finding_keyed_by_repo():
    """#286: platform #705 left Needs Input; its resume waits. tangentswarm #705 is not hidden."""
    cards = [pr(705, board.IN_PROGRESS), pr(705, board.IN_PROGRESS, repo=TS, b=6, closes=None),
             pr(706, board.IN_PROGRESS)]
    found = sanity.check(cards, [], left_ni={(P, 705)})
    assert sorted((f['repo'], f['n']) for f in found if f['rule'] == 'no-live-claude') == [(P, 706), (TS, 705)]


def test_the_start_hold_holds_platform_prs_only():
    """#286: the hold keeps platform Claudes from starting; Project 6 still runs, so its PRs are checked."""
    cards = [pr(705, board.IN_PROGRESS), pr(9, board.IN_PROGRESS, repo=TS, b=6, closes=None)]
    def nlc(found):
        return sorted((f['repo'], f['n']) for f in found if f['rule'] == 'no-live-claude')
    assert nlc(sanity.check(cards, [], held=True)) == [(TS, 9)]
    assert nlc(sanity.check(cards, [])) == [(P, 705), (TS, 9)]


def test_start_held_reads_the_hold_file_at_call_time(tmp_path, monkeypatch):
    monkeypatch.delenv('SWARM_START_HOLD', raising=False)
    assert not sanity.start_held()
    hold = sanity.start_hold_path()
    hold.parent.mkdir(parents=True)
    hold.write_text('swarmbot hold\n')
    assert sanity.start_held() and str(hold).startswith(os.environ['HOME'])
    monkeypatch.setenv('SWARM_START_HOLD', str(tmp_path / 'other.hold'))
    assert not sanity.start_held()


def test_needs_input_seen_records_expires_and_a_dry_run_writes_nothing():
    ni = [pr(705, board.NEEDS_INPUT), pr(705, board.NEEDS_INPUT, repo=TS, b=6, closes=None)]
    assert sanity.needs_input_seen(ni, T0, record=False, grace=600) == {(P, 705), (TS, 705)}
    assert not sanity.state_path().exists()                                  # a dry run writes nothing
    assert sanity.needs_input_seen(ni[:1], T0, record=True, grace=600) == {(P, 705)}
    moved = [pr(705, board.IN_PROGRESS)]
    assert sanity.needs_input_seen(moved, T0 + 599, record=True, grace=600) == {(P, 705)}
    assert sanity.needs_input_seen(moved, T0 + 600, record=True, grace=600) == set()
    assert json.loads(sanity.state_path().read_text())['needs_input'] == {}


def test_a_late_pass_never_moves_a_needs_input_time_back():
    """Class 5: a pass that runs late (an older now) after a newer one keeps the newer time."""
    ni = [pr(705, board.NEEDS_INPUT)]
    sanity.needs_input_seen(ni, T0 + 500, record=True, grace=600)
    sanity.needs_input_seen(ni, T0, record=True, grace=600)                  # late and repeated
    assert json.loads(sanity.state_path().read_text())['needs_input'] == {f'{P}#705': T0 + 500}


def test_the_report_and_the_needs_input_record_keep_each_other():
    """Class 2: both write sanity.json under one lock; neither drops the other's key."""
    s = Sink()
    sanity.needs_input_seen([pr(705, board.NEEDS_INPUT)], T0, record=True)
    s.run([F1], T0)
    d = json.loads(sanity.state_path().read_text())
    assert d['needs_input'] == {f'{P}#705': T0} and F1['key'] in d['open']
    sanity.needs_input_seen([], T0 + 1, record=True)
    assert F1['key'] in json.loads(sanity.state_path().read_text())['open']


def ni_snap(col):
    return {'prs': [node(705, col, draft=True, closes=[(43, ())])],
            'issues': [node(43, board.ACTIVE, kind='Issue')], 'at': T0}


def test_gather_gives_a_pr_that_left_needs_input_its_grace(monkeypatch):
    """#286: seen in Needs Input, then In Progress with no Claude: no finding until NI_GRACE ends."""
    from tangentswarm import slots
    monkeypatch.setattr(slots, 'load', lambda: {'unstarted': {}, 'queued': {}})
    monkeypatch.setattr(sanity, 'cards_from_board', lambda gql_, b: [])
    monkeypatch.setattr(sanity, 'NI_GRACE', 3600)
    assert rules(sanity.gather({'gql': None}, ni_snap(board.NEEDS_INPUT), T0, claudes=[], units=[], parked=[],
                               record=True)) == []
    left = ni_snap(board.IN_PROGRESS)
    assert rules(sanity.gather({'gql': None}, left, T0 + 3599, claudes=[], units=[], parked=[], record=True)) == []
    assert rules(sanity.gather({'gql': None}, left, T0 + 3600, claudes=[], units=[], parked=[],
                               record=True)) == [('no-live-claude', 705)]


def test_a_dry_gather_does_not_record_needs_input(monkeypatch):
    """A dry run (record False) writes nothing, so a later pass does not exempt the PR."""
    from tangentswarm import slots
    monkeypatch.setattr(slots, 'load', lambda: {'unstarted': {}, 'queued': {}})
    monkeypatch.setattr(sanity, 'cards_from_board', lambda gql_, b: [])
    sanity.gather({'gql': None}, ni_snap(board.NEEDS_INPUT), T0, claudes=[], units=[], parked=[])
    assert not sanity.state_path().exists()
    assert rules(sanity.gather({'gql': None}, ni_snap(board.IN_PROGRESS), T0 + 60, claudes=[], units=[],
                               parked=[])) == [('no-live-claude', 705)]


def test_gather_skips_a_platform_pr_while_the_start_hold_is_on(monkeypatch):
    from tangentswarm import slots
    monkeypatch.setattr(slots, 'load', lambda: {'unstarted': {}, 'queued': {}})
    monkeypatch.setattr(sanity, 'cards_from_board', lambda gql_, b: [])
    snap = ni_snap(board.IN_PROGRESS)
    assert rules(sanity.gather({'gql': None}, snap, T0, claudes=[], units=[], parked=[])) == [('no-live-claude', 705)]
    hold = sanity.start_hold_path()
    hold.parent.mkdir(parents=True, exist_ok=True)
    hold.write_text('hold\n')
    assert rules(sanity.gather({'gql': None}, snap, T0, claudes=[], units=[], parked=[])) == []
    hold.unlink()
    assert rules(sanity.gather({'gql': None}, snap, T0, claudes=[], units=[], parked=[])) == [('no-live-claude', 705)]


def test_a_live_watchdog_records_needs_input_and_a_dry_one_does_not(monkeypatch):
    from boardfake import gql
    from tangentswarm import slots
    monkeypatch.setattr(slots, 'load', lambda: {'unstarted': {}, 'queued': {}})
    monkeypatch.setattr(sanity, 'cards_from_board', lambda gql_, b: [])
    monkeypatch.setattr(sanity, 'live_claudes', lambda: [])
    from tangentswarm import parking, unitcheck
    monkeypatch.setattr(parking, 'parked_branches', lambda slots_state=None: set())
    monkeypatch.setattr(unitcheck, 'check', lambda: [])
    kw = dict(g={'gql': gql([])}, panes=type('P', (), {'latest': {}})(), out=lambda line: None,
              alert=lambda text, key, pr=None, st=None: True, incident=lambda key, title, what, **kw: 'https://x/1')
    WD.Watchdog(dry=True, **kw).sanity_pass(ni_snap(board.NEEDS_INPUT), T0)
    assert not sanity.state_path().exists()
    WD.Watchdog(**kw).sanity_pass(ni_snap(board.NEEDS_INPUT), T0)
    assert json.loads(sanity.state_path().read_text())['needs_input'] == {f'{P}#705': T0}


def test_a_board_change_runs_the_check_at_most_once_per_change_gap_and_is_not_lost(monkeypatch):
    """tangentswarm #568: each run read every board again (about once a minute)."""
    from boardfake import gql
    runs = []
    monkeypatch.setattr(sanity, 'gather', lambda g, snap, now, failed=None, **kw: runs.append(now) or [])
    monkeypatch.setattr(sanity, 'CHANGE_GAP', 300)
    w = WD.Watchdog(g={'gql': gql([])}, panes=type('P', (), {'latest': {}})(), out=lambda line: None,
                    alert=lambda text, key, pr=None, st=None: True,
                    incident=lambda key, title, what, **kw: 'https://x/1')
    snap = {'prs': [node(7, board.IN_PROGRESS)], 'issues': []}
    w.sanity_tick(snap, T0)
    moved = {'prs': [node(7, board.AUTO_REVIEW)], 'issues': []}
    assert w.sanity_tick(moved, T0 + 60) == []                    # changed, but inside the gap
    assert w.sanity_tick(moved, T0 + 200) == []
    assert w.sanity_tick(moved, T0 + 300)[0].startswith('sanity (board change)')  # not lost
    assert w.sanity_tick(moved, T0 + 360) == []
    assert runs == [T0, T0 + 300]


# -- tangentswarm #590: the blocked label follows the native links ---------------------------------

def _label_rows():
    from tangentswarm import blocked
    return [dict(rule=blocked.RULE_PR, repo=P, n=920, text=f"PR {P}#920 has the blocked label, but ..."),
            dict(rule=blocked.RULE_ISSUE, repo=P, n=7, text=f"issue {P}#7 has the blocked label, but ..."),
            dict(rule=blocked.RULE_ISSUE, repo=TS, n=7, text=f"issue {TS}#7 has the blocked label, but ...")]


def test_the_blocked_label_rows_are_findings_keyed_by_repo():
    found = sanity.label_findings(_label_rows())
    assert [f['key'] for f in found] == [f'blocked-pr-issue:{P}#920', f'blocked-no-link:{P}#7',
                                         f'blocked-no-link:{TS}#7']  # class 4: #7 of two repos, two keys
    assert all(f['rule'] in sanity.RULES and f['board'] == sanity.LABELS for f in found)
    assert sanity.label_findings([]) == [] and sanity.label_findings(None) == []


def test_gather_reads_the_blocked_label_rows(monkeypatch):
    monkeypatch.setattr(sanity, 'read_labels', lambda g: _label_rows()[:1])
    monkeypatch.setattr(sanity, 'cards_from_board', lambda gql_, b: [])
    snap = {'prs': [], 'issues': []}
    found = sanity.gather({'gql': None}, snap, T0, claudes=[], units=[], parked=[], menus=[], testslots=[])
    assert rules(found) == [('blocked-pr-issue', 920)]
    assert sanity.gather({'gql': None}, snap, T0, claudes=[], units=[], parked=[], menus=[], testslots=[],
                         labels=[]) == []


# class 3: a failed read is "not read", not "no finding": the kept findings stay and the pass runs again
def test_a_failed_read_of_the_blocked_items_keeps_its_findings(tmp_path, monkeypatch):
    def boom(g):
        raise RuntimeError('search boom')
    snap = {'prs': [], 'issues': []}
    path = tmp_path / 'sanity.json'
    first = sanity.label_findings(_label_rows()[:1])
    sanity.report(first, T0, apply=True, alert=lambda *a, **k: None, incident=lambda *a, **k: None, path=path, grace=0)
    monkeypatch.setattr(sanity, 'read_labels', boom)
    monkeypatch.setattr(sanity, 'cards_from_board', lambda gql_, b: [])
    failed = {}
    found = sanity.gather({'gql': None}, snap, T0 + 10, claudes=[], units=[], parked=[], menus=[], testslots=[],
                          failed=failed)
    assert found == [] and 'search boom' in failed[sanity.LABELS]
    lines, due = sanity.report(found, T0 + 10, apply=True, alert=lambda *a, **k: None,
                               incident=lambda *a, **k: None, path=path, grace=0, unread=set(failed))
    assert not any(line.startswith(('resolved', 'gone')) for line in lines) and due is not None
    import pytest
    with pytest.raises(RuntimeError):
        sanity.gather({'gql': None}, snap, T0, claudes=[], units=[], parked=[], menus=[], testslots=[])


# -- tangentswarm #610: a PR that the sweep queues for a worker slot is a queue, not a fault ----

def sweep_snap():
    return {'prs': [node(n, board.IN_PROGRESS, draft=True, closes=[(40 + n, ())]) for n in (1, 2, 3)],
            'issues': [node(40 + n, board.ACTIVE, kind='Issue') for n in (1, 2, 3)], 'at': T0}


def sweep_gather(monkeypatch, flying=()):
    from tangentswarm import tslaunch, slots
    monkeypatch.setattr(slots, 'load', lambda: {'unstarted': {}, 'queued': {}})
    monkeypatch.setattr(sanity, 'cards_from_board', lambda gql_, b: [pr(1, board.IN_PROGRESS, repo=TS, b=6, closes=None)])
    monkeypatch.setattr(tslaunch, 'in_flight', lambda *a, **k: set(flying))

    def run(now):
        return rules(sanity.gather({'gql': None}, sweep_snap(), now, claudes=[], units=[], parked=[], menus=[],
                                   testslots=[], labels=[]))
    return run


def save_waits(waits):
    from tangentswarm import sweep
    d = sweep.load()
    d['waits'] = waits
    sweep.save(d)


def test_a_pr_that_waits_for_a_slot_or_has_a_queued_launch_gets_no_no_live_claude(monkeypatch):
    """b4#59 to #67: In Progress with no worker, but the sweep queued each one for a free
    Project 6 worker slot. #1 waits for a slot, #2's launch is queued, #3 is not queued: only #3
    is a fault. The same number in another repo is not held (TS #1 has no wait)."""
    from tangentswarm import sweep
    save_waits({f'{P}#1': dict(head='h', since=T0 - 60, at=T0 - 60, why='no free slot'),
                f'{P}#2': dict(head='h', since=T0 - 60, at=T0 - 60, why='started', launch=[P, 42])})
    run = sweep_gather(monkeypatch, flying={(P, 42)})
    assert run(T0) == [('no-live-claude', 1), ('no-live-claude', 3)]
    found = sanity.gather({'gql': None}, sweep_snap(), T0, claudes=[], units=[], parked=[], menus=[],
                          testslots=[], labels=[])
    assert {(f['repo'], f['n']) for f in found if f['rule'] == 'no-live-claude'} == {(TS, 1), (P, 3)}
    assert sweep.waiting_prs(T0) == {(P, 1), (P, 2)}


def test_a_wait_past_the_sweep_limit_or_a_launch_no_longer_queued_is_reported_again(monkeypatch):
    from tangentswarm import sweep
    monkeypatch.setattr(sweep, 'WAIT_MAX_HOURS', 3)
    limit = sweep.WAIT_MAX_HOURS * 3600
    now = T0 + limit
    save_waits({f'{P}#1': dict(head='h', since=T0, at=now, why='no free slot'),        # waits too long
                f'{P}#2': dict(head='h', since=now - 60, at=now - 60, why='s', launch=[P, 42]),  # launch gone
                f'{P}#3': dict(head='h', since=now - 60, at=now - 60 - sweep.wait_fresh(), why='w')})  # stale
    run = sweep_gather(monkeypatch, flying=set())
    assert run(now) == [('no-live-claude', 1), ('no-live-claude', 1), ('no-live-claude', 2), ('no-live-claude', 3)]
    assert run(now - 1).count(('no-live-claude', 1)) == 1  # TS #1 only: P #1 is still within the limit


def test_an_unreadable_sweep_state_checks_the_prs_as_usual(monkeypatch):
    from tangentswarm import sweep

    def broken(now):
        raise ValueError('bad sweep.json')
    monkeypatch.setattr(sweep, 'waiting_prs', broken)
    sweep_gather(monkeypatch)
    failed = {}
    found = sanity.gather({'gql': None}, sweep_snap(), T0, claudes=[], units=[], parked=[], menus=[],
                          testslots=[], labels=[], failed=failed)
    assert rules(found).count(('no-live-claude', 1)) == 2 and 'bad sweep.json' in failed['sweep']


# -- tangentswarm #688: a PR whose own rework launch waits in the held queue is a queue --------

def test_a_pr_whose_rework_launch_is_held_or_spooled_gets_no_no_live_claude(monkeypatch):
    """bex#40 and bex#42: Codex rework sent each back to In Progress with no worker; the rework
    launch (keyed by the PR) waited in tslaunch-held.json while tslaunch-held-prs.json was {}.
    #1 is held, #2 is in the spool, #3 has no launch: only #3 is a fault. An issue launch held
    with the number 3 does not name PR #3, and TS #1 (the same number in another repo) is not held."""
    from tangentswarm import tslaunch, spool
    tslaunch.hold(P, 1, 'PR #1', brief='/b/rework-1.md', why='no free slot', kind=tslaunch.PR, now=T0 - 60)
    tslaunch.hold(P, 3, 'issue 3', why='no free slot', now=T0 - 60)
    spool.SPOOL.mkdir(parents=True, exist_ok=True)  # a spooled rework launch, as queue_pr writes it
    (spool.SPOOL / '1-1.req.json').write_text(json.dumps(dict(op='tslaunch', repo=P, issue=2, kind=tslaunch.PR,
                                                              brief='/b/rework-2.md', at=T0 - 60)))
    run = sweep_gather(monkeypatch)
    monkeypatch.setattr(sanity, 'sweep_waits', lambda now, failed=None: set())
    assert tslaunch.pr_launches(T0) == {(P, 1), (P, 2)}
    assert run(T0) == [('no-live-claude', 1), ('no-live-claude', 3)]
    found = sanity.gather({'gql': None}, sweep_snap(), T0, claudes=[], units=[], parked=[], menus=[],
                          testslots=[], labels=[])
    assert {(f['repo'], f['n']) for f in found if f['rule'] == 'no-live-claude'} == {(TS, 1), (P, 3)}


def test_a_held_rework_launch_past_the_wait_limit_or_gone_is_reported_again(monkeypatch):
    from tangentswarm import tslaunch, sweep
    monkeypatch.setattr(sweep, 'WAIT_MAX_HOURS', 3)
    limit = sweep.WAIT_MAX_HOURS * 3600
    tslaunch.hold(P, 1, 'PR #1', brief='/b/r.md', why='no free slot', kind=tslaunch.PR, now=T0)
    run = sweep_gather(monkeypatch)
    assert run(T0 + limit - 1).count(('no-live-claude', 1)) == 1  # TS #1 only: P #1 still waits
    assert run(T0 + limit).count(('no-live-claude', 1)) == 2      # past the limit: a fault again
    tslaunch.drop_held(P, 1)  # the launch ran: a worker is there, or it is a fault
    assert run(T0 + 10).count(('no-live-claude', 1)) == 2


def test_an_unreadable_held_queue_checks_the_prs_as_usual(monkeypatch):
    from tangentswarm import tslaunch

    def broken(now):
        raise ValueError('bad held queue')
    monkeypatch.setattr(tslaunch, 'pr_launches', broken)
    sweep_gather(monkeypatch)
    failed = {}
    found = sanity.gather({'gql': None}, sweep_snap(), T0, claudes=[], units=[], parked=[], menus=[],
                          testslots=[], labels=[], failed=failed)
    assert rules(found).count(('no-live-claude', 1)) == 2 and 'bad held queue' in failed['tslaunch']


def test_a_requeued_held_launch_keeps_its_first_hold_time_for_the_wait_limit(monkeypatch):
    """Codex on PR #693: retry_held queues a held launch again with held_at (the first hold) and
    the spool gives it a new at. The wait counts from held_at, waiting or running, so a requeue
    past the limit is reported; one within the limit is still a queue."""
    from tangentswarm import p6cap, tslaunch, spool, sweep
    monkeypatch.setattr(sweep, 'WAIT_MAX_HOURS', 3)
    monkeypatch.setattr(p6cap, 'headroom', lambda **kw: (1, 'a slot is free'))
    limit = sweep.WAIT_MAX_HOURS * 3600
    now = T0 + limit
    tslaunch.hold(P, 1, 'PR #1', brief='/b/r.md', why='no free slot', kind=tslaunch.PR, now=T0)
    tslaunch.retry_held(live=lambda: 0, out=lambda *a: None, now=now - 60)
    reqs = spool.in_flight(ops=('tslaunch',))
    assert [(r['issue'], r.get('held_at')) for r in reqs] == [(1, T0)] and not tslaunch.held()
    for f in spool.SPOOL.glob('*.req.json'):  # the spool's own time is the real clock: set it near now
        f.write_text(json.dumps(dict(json.loads(f.read_text()), at=now - 60)))
    assert tslaunch.pr_launches(now) == set() and tslaunch.pr_launches(now - 1) == {(P, 1)}
    run = sweep_gather(monkeypatch)
    assert run(now).count(('no-live-claude', 1)) == 2  # TS #1 and P #1: past the limit since the first hold
    for f in list(spool.SPOOL.glob('*.req.json')):  # running now: the same start time
        f.rename(f.with_name(f.name.replace('.req.json', '.run.json')))
    assert tslaunch.pr_launches(now) == set() and tslaunch.pr_launches(now - 1) == {(P, 1)}


# -- cloud workers: the `cloud` label (tangentswarm #1046) ------------------------------------

def no_live(found):
    return sorted((f['repo'], f['n']) for f in found if f['rule'] == 'no-live-claude')


def test_a_pr_with_the_cloud_label_or_of_a_cloud_issue_needs_no_local_claude():
    """tangentswarm #1046 on Project 4: a cloud run has no Claude on this host. The label counts on the
    PR, on an issue it closes, and on an issue of another repo; a PR with other labels is still a finding."""
    other = node(83, board.IN_PROGRESS, draft=True, closes=[(8, ['Cloud'])])
    other['content']['closingIssuesReferences']['nodes'][0]['repository'] = {'nameWithOwner': TS}
    snap = {'prs': [node(80, board.IN_PROGRESS, draft=True, closes=[(5, ['bug'])]),
                    node(81, board.IN_PROGRESS, draft=True, labels=['cloud'], closes=[(6, ())]),
                    node(82, board.IN_PROGRESS, draft=True, closes=[(7, ['bug', 'cloud'])]),
                    other,
                    node(84, board.IN_PROGRESS, draft=True, labels=['cloudy'])],
            'issues': [], 'at': T0}
    assert no_live(sanity.check(sanity.cards_from_snap(snap), [])) == [(P, 80), (P, 84)]


def test_a_cloud_pr_of_another_board_needs_no_local_claude(monkeypatch):
    """tangentswarm #1046 (methodology #466): tangentproofs/laptop PRs whose issues have the `cloud` label.
    The cards come from the board reader, so the labels of the closing issue reach the rule."""
    b6 = board.BOARDS[1]
    repo = sorted(b6.repos)[0]

    def item(n, labels=(), issue_labels=()):
        it = node(n, board.IN_PROGRESS, draft=True, labels=labels, closes=[(n + 100, issue_labels)])
        it['content']['repository'] = {'nameWithOwner': repo}
        for i in it['content']['closingIssuesReferences']['nodes']:
            i['repository'] = {'nameWithOwner': repo}
        return it
    rows = [boards._card(it, b6)[1] for it in (item(98, issue_labels=['cloud']), item(99, labels=['cloud']), item(100))]
    monkeypatch.setattr(boards, 'snapshot', lambda gql, b: {board.IN_PROGRESS: rows})
    assert no_live(sanity.check(sanity.cards_from_board(None, b6), [])) == [(repo, 100)]


def test_the_cloud_label_hides_no_other_rule():
    """tangentswarm #1046: only no-live-claude has the exception, and the label is read in each pass."""
    c = pr(10, board.IN_PROGRESS, draft=False, closes=None)
    c['route_labels'] = {'cloud'}
    assert rules(sanity.check([c], [])) == [('not-draft', 10)]
    c['route_labels'] = set()  # the label was taken off: a local worker is expected again
    assert rules(sanity.check([c], [])) == [('no-live-claude', 10), ('not-draft', 10)]


@pytest.mark.parametrize('mark', ['label', 'field'])
def test_the_shared_cloud_check_hides_no_live_claude(monkeypatch, mark):
    """tangentswarm #1054: no state file, no label on the PR; its issue has the mark and a thread. An
    ordinary PR with no worker is still a finding, and a failed read is no finding but runs again."""
    import cloudfake
    from tangentswarm import slots
    gh = cloudfake.by_hand(P, 80, mark)
    monkeypatch.setattr(slots, 'load', lambda: {'unstarted': {}, 'queued': {}})
    monkeypatch.setattr(sanity, 'cards_from_board', lambda gql_, b: [])
    snap = {'prs': [node(n, board.IN_PROGRESS, draft=True, closes=[(n + 100, ())]) for n in (80, 81)], 'issues': [], 'at': T0}

    def run(failed):
        return no_live(sanity.gather({'gql': gh.gql}, snap, T0, claudes=[], units=[], parked=[], menus=[], testslots=[],
                                     labels=[], failed=failed))
    failed = {}
    assert run(failed) == [(P, 81)] and 'cloud' not in failed
    from tangentswarm import cloudworkers
    cloudworkers._looked.clear()
    gh.fail = cloudworkers.MARK_Q
    assert run(failed) == [] and 'GitHub said no' in failed['cloud']
