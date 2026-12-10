"""tangentswarm #212: the board owner bot merges the staged Ready PR to main at once."""
import pytest

from tangentswarm import board, readymerge as R

PTW, TS = 'tangentcode/platform', 'tangentcode/tangentswarm'
S, NEW = 's' * 40, 'n' * 40


class Ex:
    """A fake webhook.Executor: the card of this PR only, moves and relays recorded."""

    def __init__(self, col=board.READY, relay=(True, 'sent')):
        self.col, self.relay = col, relay
        self.cards, self.moves, self.relays = [], [], []
        self.g = {}

    def card_direct(self, n, repo=None):
        self.cards.append(n)
        return f'I{n}', self.col

    def move(self, n, item, col, repo=None):
        self.moves.append((n, item, col))

    def to_worker(self, n, text):
        self.relays.append((n, text))
        return self.relay

    def root_cause(self):
        return 'Fix the root cause.'


def pr(head=S, state='OPEN', mergeable='MERGEABLE', draft=False, base='main', repo=PTW):
    return {'number': 7, 'state': state, 'isDraft': draft, 'baseRefName': base, 'headRefOid': head,
            'headRefName': 'feat', 'headRepository': {'nameWithOwner': repo}, 'mergeable': mergeable}


def make(reads, repo=PTW, head=None, send_back=None, ex=None, fail=()):
    """reads: the PR read answers in order (the last one repeats). fail: argv[:3] that raise."""
    reads = list(reads)
    calls, p6 = [], []

    def gql(q, **v):
        assert 'pullRequest(number:7)' in q  # only this PR is read: never another Ready or Human Review PR
        return {'repository': {'p': reads.pop(0) if len(reads) > 1 else reads[0]}}

    def sh(argv):
        calls.append(argv)
        if tuple(argv[:3]) in fail:
            raise RuntimeError('boom')
        if argv[:3] == ['gh', 'pr', 'merge']:  # GitHub merged it at the head
            reads[:] = [dict(reads[0], state='MERGED')]
        return ''

    m = R.ReadyMerge(repo, 7, head=head, send_back=send_back, gql=gql, sh=sh, ex=ex or Ex(), sleep=lambda s: None,
                     p6cleanup=lambda *a, **k: p6.append(a) or {'notes': ['cards Done, worker cleaned up']})
    m.calls, m.p6 = calls, p6
    return m


MERGE = ['gh', 'pr', 'merge', '7', '-R', PTW, '--merge', '--match-head-commit', S]


def test_a_staged_ready_pr_is_merged_at_the_staged_head_and_its_branch_deleted():
    R.note_staged(PTW, 7, S, board.READY)
    m = make([pr()], head=S)
    res = m.run()
    assert res['state'] == 'merged', res
    assert m.calls == [MERGE, ['gh', 'api', '-X', 'DELETE', f'repos/{PTW}/git/refs/heads/feat']]
    assert m.ex.cards == [7] and m.ex.moves == [] and m.p6 == []  # platform: the merge event does the rest
    assert any('the merge event closes the issues' in x for x in res['notes'])


def test_the_merge_never_reads_other_ready_or_human_review_prs():
    """It reads only this PR's card and this PR (make() asserts the PR query)."""
    R.note_staged(PTW, 7, S, board.READY)
    R.note_staged(PTW, 8, 'x' * 40, board.READY)
    m = make([pr()])
    assert m.run()['state'] == 'merged' and m.ex.cards == [7]


def test_a_project_6_merge_runs_the_project_6_cleanup_at_the_merged_head():
    R.note_staged(TS, 7, S, board.READY)
    m = make([pr(repo=TS)], repo=TS)
    assert m.run()['state'] == 'merged'
    assert m.p6 == [(TS, 7, S, 'merged')]
    assert m.calls[0] == ['gh', 'pr', 'merge', '7', '-R', TS, '--merge', '--match-head-commit', S]


@pytest.mark.parametrize('now,bot', [(NEW, None), (NEW, S), (S, NEW)])
def test_a_head_that_changed_after_staging_goes_back_to_in_progress_not_to_main(now, bot):
    R.note_staged(PTW, 7, S, board.READY)
    m = make([pr(head=now)], head=bot)
    res = m.run()
    assert res['state'] == 'sent-back' and 'head changed after the Staging step' in res['why']
    # the comment first, then the move: swarm-webhook's sendback (#210) relays it to the worker
    assert [c[:3] for c in m.calls] == [['gh', 'pr', 'comment']] and 'head changed' in m.calls[0][-1]
    assert m.ex.moves == [(7, 'I7', board.IN_PROGRESS)] and m.ex.relays == []


def test_no_staged_head_means_never_on_staging_and_no_change():
    m = make([pr()])
    res = m.run()
    assert res['state'] == 'refused' and 'no staged head' in res['why']
    assert m.calls == [] and m.ex.moves == []


@pytest.mark.parametrize('col', [board.HUMAN_REVIEW, board.STAGING, board.AUTO_REVIEW, None])
def test_a_card_not_in_ready_is_never_merged(col):
    R.note_staged(PTW, 7, S, board.READY)
    m = make([pr()], ex=Ex(col=col))
    assert m.run()['state'] == 'refused' and m.calls == [] and m.ex.moves == []


def test_a_closed_pr_is_left_alone():
    R.note_staged(PTW, 7, S, board.READY)
    m = make([pr(state='CLOSED')])
    assert m.run()['state'] == 'refused' and m.calls == []


def test_a_pr_routed_to_human_review_needs_an_approval_at_this_head():
    """Rule 2: the route recorded at the Staging step decides it (board.after_staging), not a
    second label read, so the merge and the routing always agree (Codex on PR #236)."""
    R.note_staged(PTW, 7, S, board.HUMAN_REVIEW)
    m = make([pr()])
    res = m.run()
    assert res['state'] == 'refused' and 'no move from Human Review to Ready approved it' in res['why'] and m.calls == []
    R.note_approved(PTW, 7, 'o' * 40)  # an approval of another head does not count
    assert make([pr()]).run()['state'] == 'refused'
    R.note_approved(PTW, 7, S)
    m = make([pr()])
    assert m.run()['state'] == 'merged' and m.calls[0] == MERGE


def test_a_pr_routed_to_ready_needs_no_approval_and_a_record_with_no_route_needs_one():
    R.note_staged(PTW, 7, S, board.READY)
    assert make([pr()]).run()['state'] == 'merged'
    R.note_staged(PTW, 7, S, None)  # an unknown route fails toward Michal
    assert make([pr()]).run()['state'] == 'refused'


@pytest.mark.parametrize('p,why', [(pr(draft=True), 'draft'), (pr(base='work'), 'targets work'),
                                   (pr(mergeable='CONFLICTING'), 'CONFLICTING')])
def test_a_pr_github_would_not_merge_stays_in_ready(p, why):
    R.note_staged(PTW, 7, S, board.READY)
    m = make([p])
    res = m.run()
    assert res['state'] == 'refused' and why in res['why'] and m.calls == [] and m.ex.moves == []


def test_an_unknown_mergeable_is_read_again():
    R.note_staged(PTW, 7, S, board.READY)
    m = make([pr(mergeable='UNKNOWN'), pr()])
    assert m.run()['state'] == 'merged'
    m = make([pr(mergeable='UNKNOWN')])
    assert m.run()['state'] == 'refused' and m.calls == []


def test_a_merge_github_only_queued_is_not_cleaned_up():
    R.note_staged(PTW, 7, S, board.READY)
    m = make([pr()])
    m._sh = lambda argv: m.calls.append(argv) or ''  # the PR stays OPEN after the merge call
    res = m.run()
    assert res['state'] == 'queued' and m.calls == [MERGE]


def test_a_failed_merge_call_changes_nothing():
    R.note_staged(PTW, 7, S, board.READY)
    m = make([pr()], fail={('gh', 'pr', 'merge')})
    assert m.run()['state'] == 'refused' and m.calls == [MERGE] and m.ex.moves == []


def test_a_failed_branch_delete_is_a_note_and_the_merge_stands():
    R.note_staged(PTW, 7, S, board.READY)
    m = make([pr()], fail={('gh', 'api', '-X')})
    res = m.run()
    assert res['state'] == 'merged' and any('not deleted' in x for x in res['notes'])


def test_a_forks_branch_or_main_is_never_deleted():
    R.note_staged(PTW, 7, S, board.READY)
    p = dict(pr(), headRepository={'nameWithOwner': 'someone/platform'})
    m = make([p])
    assert m.run()['state'] == 'merged' and m.calls == [MERGE]


def test_the_bot_sends_it_back_with_a_comment_then_the_move():
    """No staged record is needed. The webhook's sendback (#210) relays the comment."""
    m = make([pr()], send_back='the login page is blank on staging')
    res = m.run()
    assert res['state'] == 'sent-back'
    assert m.calls == [['gh', 'pr', 'comment', '7', '-R', PTW, '--body',
                        'Sent back from Ready: the login page is blank on staging']]
    assert m.ex.moves == [(7, 'I7', board.IN_PROGRESS)] and m.ex.relays == []


def test_a_repo_off_the_boards_is_refused():
    m = make([pr()], repo='someone/else')
    assert m.run()['state'] == 'refused' and m.ex.cards == []


def test_the_dry_run_merges_nothing():
    R.note_staged(PTW, 7, S, board.READY)
    m = make([pr()])
    m.dry = True
    assert m.run()['state'] == 'dry' and m.calls == []


def test_the_records_are_per_repo_and_pr():
    R.note_staged(PTW, 7, S, board.READY)
    R.note_staged(TS, 7, NEW, board.READY)
    R.note_staged(TS, 7, '', board.READY)  # an empty head never overwrites a record
    assert R.staged_head(PTW, 7) == S and R.staged_head(TS, 7) == NEW and R.approved_head(PTW, 7) is None
    assert R.staged(PTW, 7)['to'] == board.READY and R.staged(PTW, 99) == {}


def test_concurrent_staged_and_approval_records_are_never_lost():
    """Codex on PR #236: the webhook (approval) and the promote (staged head) write the same
    store at the same time; the lock keeps every record."""
    import threading
    def write(kind, base):
        for i in range(25):
            if kind == 's':
                R.note_staged(PTW, base + i, f's{i:039d}', board.READY)
            else:
                R.note_approved(PTW, base + i, f'a{i:039d}')
    ts = [threading.Thread(target=write, args=(k, b)) for k, b in (('s', 0), ('a', 0), ('s', 100), ('a', 100))]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    for b in (0, 100):
        for i in range(25):
            assert R.staged_head(PTW, b + i) == f's{i:039d}' and R.approved_head(PTW, b + i) == f'a{i:039d}'




# -- tangentswarm #243: the Ready merge path has the state-matrix rule too ---------------------

def files(p, *paths, total=None):
    return dict(p, files={'totalCount': len(paths) if total is None else total,
                          'nodes': [{'path': x} for x in paths]})


def test_the_changed_files_are_in_the_read_of_the_head():
    assert 'files(first:100){totalCount nodes{path}}' in R.FIELDS and 'headRefOid' in R.FIELDS


@pytest.mark.parametrize('paths, total, merged', [
    (('tangentswarm/fill.py',), None, False),
    (('tangentswarm/readymerge.py', 'tests/test_readymerge.py'), None, False),
    (('tangentswarm/fill.py', 'tests/test_fill_matrix.py'), None, True),
    (('README.md',), None, True),
    (('README.md',), 150, False),  # cut off with no matrix test: fails closed
])
def test_a_tangentswarm_board_flow_pr_needs_a_matrix_test_to_merge_from_ready(paths, total, merged):
    R.note_staged(TS, 7, S, board.READY)
    m = make([files(pr(repo=TS), *paths, total=total)], repo=TS)
    res = m.run()
    if merged:
        assert res['state'] == 'merged', res
        return
    assert res['state'] == 'refused' and '#243' in res['why'] and 'stays in Ready' in res['why']
    assert m.calls == [] and m.p6 == [] and m.ex.moves == []  # no merge, no cleanup, no move


def test_the_ready_matrix_rule_is_for_tangentswarm_only():
    # the same path in a platform PR is not the tangentswarm module
    R.note_staged(PTW, 7, S, board.READY)
    assert make([files(pr(), 'tangentswarm/fill.py')]).run()['state'] == 'merged'


def test_a_second_read_for_an_unknown_mergeable_is_checked_for_the_matrix_too():
    R.note_staged(TS, 7, S, board.READY)
    m = make([files(pr(repo=TS, mergeable='UNKNOWN'), 'README.md'),
              files(pr(repo=TS), 'tangentswarm/fill.py')], repo=TS)
    res = m.run()
    assert res['state'] == 'refused' and '#243' in res['why'] and m.calls == []
