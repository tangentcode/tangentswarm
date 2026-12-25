"""tangentswarm #761: a draft that a dead local test runner sent back from Staging before #752
goes back to Auto Review (marked ready), so the Merging place runs its tests again. Its worker
is not revived. Every board read, gh call and move is a fake: no network in these tests."""
import pytest

from tangentswarm import board, localtests, moves, sweep

PLAT = 'tangentcode/platform'
TS = 'tangentcode/tangentswarm'
HEAD = '8d7626596a72285a0443709969b4554156516efc'
NOW = 1_800_000_000.0
H = 3600
GONE = 'local test runner (pid 1152623) exited unexpectedly'


def card(n=1179, repo=PLAT, col=board.IN_PROGRESS, draft=True, head=HEAD, labels=()):
    return dict(board=4 if repo == PLAT else 6, repo=repo, n=n, col=col, draft=draft, branch=f'b{n}',
                head=head, url=f'https://github.com/{repo}/pull/{n}', created=NOW - 30 * H,
                updated=NOW - 30 * H, reviews=0, mergeable='MERGEABLE', labels=set(labels),
                issues=[(800, 'Some issue')])


def record(repo=PLAT, head=HEAD, **kw):
    localtests.write_state(repo, head, dict(dict(repo=repo, status='fail', error=GONE, finished=int(NOW - 10 * H)), **kw))


def bounce(n=1179, head=HEAD, note=None, to=board.IN_PROGRESS, frm=board.STAGING):
    moves.log_move(n, frm, to, head, note=note or f"local tests on {head[:8]} failed: {GONE}")


class Fake:
    """The steps of requeue_gone. now: changes of the fresh read per (repo, n)."""

    def __init__(self, now=None, ready_ok=True, move_ok=True, ask_ok=True, after_col=None, after_read=None):
        self.now, self.ready_ok, self.move_ok, self.ask_ok = dict(now or {}), ready_ok, move_ok, ask_ok
        # the read after a failed move: changes of the card, or an exception for a failed read
        self.after_read = dict(col=after_col) if after_col else after_read
        self.readied, self.moved, self.drafted, self.asked, self.reads = [], [], [], [], []

    def reread(self, c):
        self.reads.append((c['repo'], c['n']))
        if self.moved_failed and self.after_read is not None:
            if isinstance(self.after_read, Exception):
                raise self.after_read
            return dict(dict(state='OPEN', draft=False, head=c['head'], item=f"I{c['n']}", col=c['col']),
                        **self.after_read)
        base = dict(state='OPEN', draft=True, head=c['head'], item=f"I{c['n']}", col=c['col'])
        return dict(base, **self.now.get((c['repo'], c['n']), {}))

    moved_failed = False

    def ready(self, c):
        self.readied.append((c['repo'], c['n']))
        if not self.ready_ok:
            raise RuntimeError('gh pr ready: HTTP 502')

    def mover(self, c, item, frm):
        self.moved.append((c['repo'], c['n'], item, frm))
        if not self.move_ok:
            self.moved_failed = True
            raise RuntimeError('move: HTTP 502')
        return ['moved']

    def draft(self, c):
        self.drafted.append((c['repo'], c['n']))
        return True

    def ask(self, c):
        self.asked.append((c['repo'], c['n'], c['head']))
        if not self.ask_ok:
            raise RuntimeError('HTTP 502')
        return ['asked']

    def kw(self):
        return dict(reread=self.reread, ready=self.ready, mover=self.mover, draft=self.draft, asker=self.ask)


def requeue(cards, f, d=None, dry=False, live=frozenset()):
    out, d = [], {} if d is None else d
    done = sweep.requeue_gone(cards, None, d, dry=dry, out=out.append, live=set(live), **f.kw())
    return done, out, d


def no(c):
    return False


def picks(cards, live=()):
    return [(c['n'], rule) for c, rule, _ in sweep.pick(cards, set(live), no, no, NOW)]


# -- the record and the move log ---------------------------------------------------------------

def test_gone_record_is_only_a_dead_runner_failure_of_the_head():
    c = card()
    assert sweep.gone_record(c) is None  # no record
    record()
    assert sweep.gone_record(c)['error'] == GONE
    record(error='local test runner was interrupted')
    assert sweep.gone_record(c)
    record(error='vitest: 3 tests failed', failed_group='web')  # a real failure: the worker's
    assert sweep.gone_record(c) is None
    record(error=f'{localtests.TIMEOUT_ERROR} after 30 min of test execution', timed_out=True)
    assert sweep.gone_record(c) is None
    record(status='error')  # #752 holds such a record in Staging: never sent back for it
    assert sweep.gone_record(c) is None
    record(status='pass', error='')
    assert sweep.gone_record(c) is None
    record()
    assert sweep.gone_record(card(head='b' * 40)) is None  # another head
    assert sweep.gone_record(card(repo=TS)) is None  # class 4: the same head in another repo


def test_gone_bounce_reads_the_last_move_into_in_progress_at_the_head():
    c = card()
    assert not sweep.gone_bounce(c)  # no move logged
    bounce()
    assert sweep.gone_bounce(c)
    moves.log_move(1179, board.IN_PROGRESS, board.NEEDS_INPUT, HEAD, note='needs input')
    assert sweep.gone_bounce(c)  # a question since: still the dead-runner bounce
    bounce(note=f"waiting for a Claude: local tests on {HEAD[:8]} failed: {GONE}")
    assert sweep.gone_bounce(c)
    bounce(frm=board.AUTO_REVIEW, note='conflict with main')  # a later bounce on the head for another reason
    assert not sweep.gone_bounce(c)
    assert not sweep.gone_bounce(card(head='b' * 40))  # another head
    assert not sweep.gone_bounce(card(n=1148))  # another PR


def test_a_real_test_failure_bounce_is_not_a_dead_runner_bounce():
    bounce(note=f"local tests on {HEAD[:8]} failed: vitest: 3 tests failed")
    assert not sweep.gone_bounce(card())


# -- requeue_gone ---------------------------------------------------------------------------------

@pytest.mark.parametrize('col', [board.IN_PROGRESS, board.NEEDS_INPUT])
def test_a_draft_bounced_only_by_a_dead_runner_goes_back_to_auto_review(col):
    """platform #1179 (In Progress) and #1148 (Needs Input): ready, Auto Review, Codex asked."""
    record()
    bounce()
    c = card(col=col)
    f = Fake()
    done, out, d = requeue([c], f)
    assert done == [f'{PLAT}#1179']
    assert f.readied == [(PLAT, 1179)] and f.moved == [(PLAT, 1179, 'I1179', col)]
    assert f.asked == [(PLAT, 1179, HEAD)] and f.drafted == []
    assert c['col'] == board.AUTO_REVIEW and not c['draft']
    assert d['gone'][f'{PLAT}#1179']['head'] == HEAD and not d['asks']
    assert any('REQUEUE' in line for line in out)
    assert picks([c]) == []  # its worker is not revived


def test_a_draft_bounced_by_a_real_test_failure_is_left_to_its_worker():
    record(error='vitest: 3 tests failed', failed_group='web')
    bounce(note=f"local tests on {HEAD[:8]} failed: vitest: 3 tests failed")
    c = card()
    f = Fake()
    done, out, d = requeue([c], f)
    assert done == [] and f.readied == f.moved == f.reads == [] and out == []
    assert c['draft'] and c['col'] == board.IN_PROGRESS
    assert picks([c]) == [(1179, 'draft')]  # the sweep gives it to its worker as before


def test_a_dead_runner_record_with_a_later_bounce_for_another_reason_is_left_to_its_worker():
    record()
    bounce()
    bounce(frm=board.AUTO_REVIEW, note='an open Codex thread on the head')
    f = Fake()
    assert requeue([card()], f)[0] == [] and f.readied == []


@pytest.mark.parametrize('c', [card(draft=False), card(col=board.AUTO_REVIEW), card(col=board.BLOCKED),
                               card(labels=('blocked',))])
def test_only_a_draft_in_in_progress_or_needs_input_with_no_hold_label_is_requeued(c):
    record()
    bounce()
    f = Fake()
    assert requeue([c], f)[0] == [] and f.readied == []


def test_a_draft_with_a_parked_label_is_requeued():
    """tangentswarm #870: the GitHub label `parked` is no hold."""
    record()
    bounce()
    f = Fake()
    assert requeue([card(labels=('parked',))], f)[0] == requeue([card()], Fake())[0] != []
    assert f.readied


def test_a_live_claude_on_its_branch_keeps_it():
    record()
    bounce()
    f = Fake()
    done, out, _ = requeue([card()], f, live={('platform', 'b1179')})
    assert done == [] and f.readied == [] and 'a Claude runs on its branch' in out[0]


@pytest.mark.parametrize('change', [dict(draft=False), dict(col=board.AUTO_REVIEW), dict(head='b' * 40),
                                    dict(state='CLOSED')])
def test_a_card_or_pr_that_changed_since_the_board_read_is_left_alone(change):
    """Class 1: the read right before the action sees the change."""
    record()
    bounce()
    c = card()
    f = Fake(now={(PLAT, 1179): change})
    done, out, d = requeue([c], f)
    assert done == [] and f.readied == f.moved == [] and 'changed since the board read' in out[0]
    assert c['draft'] and c['col'] == board.IN_PROGRESS and not d['gone']


def test_a_record_rewritten_before_the_action_stops_it():
    """Class 1: a rerun wrote a real failure between the check and the action."""
    record()
    bounce()
    f = Fake()

    def reread(c):
        record(error='vitest: 3 tests failed', failed_group='web')
        return Fake.reread(f, c)
    out = []
    done = sweep.requeue_gone([card()], None, {}, out=out.append, live=set(), **dict(f.kw(), reread=reread))
    assert done == [] and f.readied == [] and 'record of 8d762659 changed' in out[0]


def test_a_failed_ready_changes_nothing_and_the_next_sweep_tries_again():
    """Class 3."""
    record()
    bounce()
    c = card()
    f = Fake(ready_ok=False)
    done, out, d = requeue([c], f)
    assert done == [] and f.moved == [] and c['draft'] and not d['gone'] and 'tried again next sweep' in out[0]
    f.ready_ok = True
    assert requeue([c], f, d=d)[0] == [f'{PLAT}#1179']


def test_a_failed_move_makes_the_pr_a_draft_again_and_records_nothing():
    """Classes 3 and 6: the ready mark is rolled back, and the next sweep tries again."""
    record()
    bounce()
    c = card()
    f = Fake(move_ok=False)
    done, out, d = requeue([c], f)
    assert done == [] and f.readied == [(PLAT, 1179)] and f.drafted == [(PLAT, 1179)]
    assert f.asked == [] and c['draft'] and c['col'] == board.IN_PROGRESS and not d['gone']
    assert 'it is a draft again' in out[0]
    f.move_ok, f.moved_failed = True, False
    assert requeue([c], f, d=d)[0] == [f'{PLAT}#1179']


def test_a_move_that_raised_but_went_through_is_a_success():
    record()
    bounce()
    c = card()
    f = Fake(move_ok=False, after_col=board.AUTO_REVIEW)
    done, out, d = requeue([c], f)
    assert done == [f'{PLAT}#1179'] and f.drafted == [] and c['col'] == board.AUTO_REVIEW
    assert f.asked == [(PLAT, 1179, HEAD)]


@pytest.mark.parametrize('after', [dict(col=board.READY), dict(col=board.STAGING),
                                   dict(col=board.AUTO_REVIEW, head='b' * 40), dict(head='b' * 40),
                                   dict(state='CLOSED'), RuntimeError('read failed')])
def test_a_failed_move_never_rolls_back_a_card_that_changed(after):
    """Codex on PR #765 (class 6, with class 1): another handler moved the card on during the
    mover's backoff, a new head came, the PR closed, or the read after the failure failed. The
    ready mark stays: a draft would undo newer work. Nothing is recorded, nothing is asked."""
    record()
    bounce()
    c = card()
    f = Fake(move_ok=False, after_read=after)
    done, out, d = requeue([c], f)
    assert done == [] and f.drafted == [] and f.asked == [] and not d['gone']
    assert c['draft'] and c['col'] == board.IN_PROGRESS
    assert 'no rollback, no requeue' in out[0]


def test_a_failed_codex_ask_is_kept_for_the_next_sweep():
    record()
    bounce()
    c = card()
    f = Fake(ask_ok=False)
    done, out, d = requeue([c], f)
    assert done == [f'{PLAT}#1179'] and d['asks'] == {f'{PLAT}#1179': HEAD}
    assert c['col'] == board.AUTO_REVIEW and 'Codex ask' in out[-1]


def test_it_is_requeued_once_per_head():
    """Class 5: a second bounce on the same head (a duplicate, or the tests failed again for
    the runner) is left to the worker; a new head starts again."""
    record()
    bounce()
    f = Fake()
    d = requeue([card()], f)[2]
    assert requeue([card()], f, d=d)[0] == [] and len(f.readied) == 1
    record(head='c' * 40)
    bounce(head='c' * 40)
    assert requeue([card(head='c' * 40)], f, d=d)[0] == [f'{PLAT}#1179']


def test_the_same_number_in_two_repos_is_requeued_per_repo():
    """Class 4: only the repo whose record is a dead runner."""
    record()
    bounce()
    f = Fake()
    done, _, d = requeue([card(repo=TS), card()], f)
    assert done == [f'{PLAT}#1179'] and f.readied == [(PLAT, 1179)] and set(d['gone']) == {f'{PLAT}#1179'}


def test_a_dry_run_changes_nothing():
    record()
    bounce()
    c = card()
    f = Fake()
    done, out, d = requeue([c], f, dry=True)
    assert done == [] and f.readied == f.moved == f.reads == [] and c['draft'] and not d.get('gone')
    assert 'would mark' in out[0]


def test_a_failed_check_is_said_and_never_stops_the_pass():
    f = Fake()
    out = []

    def broken(c):
        raise OSError('disk')
    done = sweep.requeue_gone([card()], None, {}, out=out.append, live=set(), record=broken, **f.kw())
    assert done == [] and 'dead-runner check failed: OSError: disk' in out[0]


# -- the sweep run ---------------------------------------------------------------------------------

def test_run_requeues_before_the_picks_so_no_worker_starts(monkeypatch):
    record()
    bounce()
    started = []
    f = Fake()
    monkeypatch.setattr(sweep, 'read_cards', lambda gql, b: [card()] if PLAT in b.repos else [])
    got = sweep.run(None, now=NOW, out=lambda line: None, live=set(), parked=lambda c: True, waiting=no,
                    starter=lambda c, rule, why: started.append(c['n']) or (True, 'ok'), room=lambda: 1,
                    exited=False, fresh=lambda c: None, busy=lambda c: None,
                    fix=dict(reread=f.reread, asker=f.ask), gone=f.kw())
    assert got == [] and started == [] and f.moved == [(PLAT, 1179, 'I1179', board.IN_PROGRESS)]
    assert sweep.load()['gone'][f'{PLAT}#1179']['head'] == HEAD


def test_prune_forgets_the_record_of_a_closed_pr():
    d = {'prs': {}, 'gone': {f'{PLAT}#1179': {'head': HEAD}, f'{TS}#5': {'head': HEAD}}}
    sweep.prune(d, [], {PLAT})
    assert d['gone'] == {f'{TS}#5': {'head': HEAD}}
