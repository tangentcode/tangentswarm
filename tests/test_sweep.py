"""The idle sweep (tangentswarm #250). Every board read, worker start and process read is a
fake: no network in these tests."""
import pytest

from tangentswarm import board, brief, slots, sweep

PLAT = 'tangentcode/platform'
TS = 'tangentcode/tangentswarm'
NOW = 1_800_000_000.0
REAL_ROOM = sweep.p6_room  # the autouse fixture below replaces it
H = 3600


def card(n=835, repo=PLAT, col=board.IN_PROGRESS, draft=True, age=30 * H, quiet=30 * H, reviews=0,
         mergeable='MERGEABLE', labels=(), issues=((800, 'Some issue'),), head='a' * 40, branch=None):
    return dict(board=4 if repo == PLAT else 6, repo=repo, n=n, col=col, draft=draft, branch=branch or f'b{n}',
                head=head, url=f'https://github.com/{repo}/pull/{n}', created=NOW - age, updated=NOW - quiet,
                reviews=reviews, mergeable=mergeable, labels=set(labels), issues=list(issues))


def no(c):
    return False


@pytest.fixture(autouse=True)
def no_live_room(monkeypatch):
    """No test reads the live worker count: a test that needs the free slots gives room."""
    monkeypatch.setattr(sweep, 'p6_room', lambda: pytest.fail('the free slots were read from the host'))


def picks(cards, live=(), parked=no, waiting=no):
    return [(c['n'], rule) for c, rule, _ in sweep.pick(cards, set(live), parked, waiting, NOW)]


# -- pick ---------------------------------------------------------------------------------------

def test_an_idle_draft_with_no_pre_check_gets_a_worker():
    """platform #835: a draft, opened and put on the board, never pre-checked or marked ready."""
    assert picks([card(835, col=None)]) == [(835, 'draft')]
    assert picks([card(835)]) == [(835, 'draft')]


def test_a_conflict_bounce_back_in_in_progress_gets_a_worker():
    """platform #741: reviewed, then bounced to In Progress for a conflict, and no worker took it."""
    c = card(741, draft=True, reviews=3, mergeable='CONFLICTING')
    (got, rule, why), = sweep.pick([c], set(), no, no, NOW)
    assert rule == 'in-progress' and 'conflicts with main' in why and 'idle 30.0 h' in why


def test_a_reviewed_draft_outside_in_progress_is_not_picked():
    assert picks([card(1, col=None, reviews=1)]) == []


def test_a_young_or_recently_active_pr_waits():
    assert picks([card(1, age=H, quiet=H)]) == []
    assert picks([card(2, draft=False, quiet=H)]) == []          # In Progress, active an hour ago
    assert picks([card(3, age=H, quiet=3 * H, col=None)]) == []  # a draft open only an hour
    assert picks([card(4, quiet=2 * H)]) == [(4, 'draft')]       # N hours is enough


def test_a_live_parked_or_coming_worker_is_never_touched():
    c = card(835, branch='feat')
    assert picks([c], live={('platform', 'feat')}) == []
    assert picks([c], live={(None, 'feat')}) == []
    assert picks([c], live={('tangentswarm', 'feat')}) == [(835, 'draft')]  # another repo's branch
    assert picks([c], parked=lambda x: True) == []
    assert picks([c], waiting=lambda x: True) == []


@pytest.mark.parametrize('col', [board.NEEDS_INPUT, board.BLOCKED, board.DONE, board.CANCELED,
                                 board.DEFERRED, board.DISCUSS, board.TRIAGE])
def test_a_hold_column_is_never_touched(col):
    """tangentswarm #404: platform #458-#463 were idle drafts in Deferred, and the sweep started
    a worker for each one. Deferred, Discuss and Triage hold a card the same as Blocked."""
    assert picks([card(1, col=col)]) == []
    assert picks([card(2, col=col, draft=False)]) == []


def test_the_deferred_column_name_from_the_board_read_is_held():
    """Deferred has no option id in the config (#82): board.column gives its name, and the
    sweep holds it."""
    col = board.column({'name': 'Deferred', 'optionId': 'not-in-the-config'})
    assert col == board.DEFERRED and picks([card(1, col=col)]) == []


def test_a_hold_label_is_never_touched():
    assert picks([card(1, labels=('blocked',))]) == []


def test_a_parked_label_is_no_hold():
    """tangentswarm #870: the GitHub label `parked` means nothing to the swarm."""
    assert picks([card(1, labels=('parked',))]) == [(1, 'draft')]
    assert picks([card(1, labels=('parked', 'blocked'))]) == []


# -- the live facts -----------------------------------------------------------------------------

def test_live_set_matches_by_repo_name_and_branch():
    claudes = [dict(repo='tangentcode/Platform', branch='x'), dict(repo=None, branch='y'), dict(repo=PLAT, branch=None)]
    assert sweep.live_set(claudes) == {('platform', 'x'), (None, 'y')}


def test_parked_by_slots_record_branch_or_window():
    st = {'parked': {'741': {'branch': 'b741'}, '9': {'branch': 'other'}}}
    parked = sweep.parked_test(st=st, windows={'swarm-250-sweep-idle': '250', 'mn-12-x': '12'})
    assert parked(card(741)) and parked(card(5, branch='other')) and parked(card(12))
    assert parked(card(250, repo=TS)) and not parked(card(250))  # mn-250- is not swarm-250-
    assert not parked(card(741, repo=TS))  # the slots records are platform only
    assert not parked(card(3))


def test_waiting_for_a_platform_start_or_a_tslaunch():
    st = {'unstarted': {'741': {}}, 'queued': {'742': {'text': 'x'}}, 'parked': {}}
    waiting = sweep.waiting_test(st=st, p6flying={(TS, 800)})
    assert waiting(card(741)) and waiting(card(742)) and not waiting(card(743))
    assert waiting(card(5, repo=TS, issues=[(800, 't')])) and not waiting(card(5, repo=TS, issues=[(801, 't')]))


# -- act ----------------------------------------------------------------------------------------

def starter(log, ok=True):
    def go(c, rule, why):
        log.append((c['n'], rule))
        return ok, 'queued'
    return go


def test_a_pick_starts_once_per_head_and_again_after_the_idle_time():
    d, log, out = {'prs': {}}, [], []
    p = sweep.pick([card(835)], set(), no, no, NOW)
    assert sweep.act(p, d, NOW, out=out.append, starter=starter(log)) == [f'{PLAT}#835']
    assert sweep.act(p, d, NOW + H, out=out.append, starter=starter(log)) == []
    assert sweep.act(p, d, NOW + 2 * H, out=out.append, starter=starter(log)) == [f'{PLAT}#835']
    assert log == [(835, 'draft')] * 2 and d['prs'][f'{PLAT}#835']['tries'] == 2
    assert out[0].startswith(f'sweep: START {PLAT}#835 (draft): a draft with no pre-check')


def test_a_new_head_starts_the_count_again():
    d, log = {'prs': {}}, []
    sweep.act(sweep.pick([card(835)], set(), no, no, NOW), d, NOW, out=lambda l: None, starter=starter(log))
    p = sweep.pick([card(835, head='b' * 40)], set(), no, no, NOW)
    assert sweep.act(p, d, NOW + 60, out=lambda l: None, starter=starter(log)) == [f'{PLAT}#835']
    assert d['prs'][f'{PLAT}#835'] == {'head': 'b' * 40, 'tries': 1, 'at': NOW + 60}


def test_it_gives_up_after_max_tries_and_says_so_once():
    d, log, out = {'prs': {}}, [], []
    p = sweep.pick([card(835)], set(), no, no, NOW)
    for i in range(sweep.MAX_TRIES + 2):
        sweep.act(p, d, NOW + i * 3 * H, out=out.append, starter=starter(log))
    assert len(log) == sweep.MAX_TRIES
    assert len([l for l in out if 'GAVE_UP' in l]) == 1


def test_at_most_max_starts_per_sweep():
    d, log, out = {'prs': {}}, [], []
    p = sweep.pick([card(n) for n in range(1, 6)], set(), no, no, NOW)
    assert len(sweep.act(p, d, NOW, out=out.append, starter=starter(log))) == sweep.MAX_STARTS
    assert len([l for l in out if 'waits' in l]) == 5 - sweep.MAX_STARTS
    assert len(d['prs']) == sweep.MAX_STARTS  # the others are tried on the next sweep


def test_a_failed_start_is_one_needs_worker_line_and_counts_as_a_try():
    d, out = {'prs': {}}, []

    def boom(c, rule, why):
        raise RuntimeError('spool full')
    sweep.act(sweep.pick([card(835)], set(), no, no, NOW), d, NOW, out=out.append, starter=boom)
    assert out == [f'sweep: NEEDS_WORKER {PLAT}#835 (draft): a draft with no pre-check, not marked ready, '
                   'idle 30.0 h; not started: RuntimeError: spool full']
    assert d['prs'][f'{PLAT}#835']['tries'] == 1


def test_a_dry_run_starts_nothing_and_records_nothing():
    d, out = {'prs': {}}, []
    got = sweep.act(sweep.pick([card(835)], set(), no, no, NOW), d, NOW, dry=True, out=out.append,
                    starter=lambda *a: pytest.fail('no start in a dry run'))
    assert got == [f'{PLAT}#835'] and d == {'prs': {}} and out[0].startswith('sweep: would start')


# -- start and the brief -----------------------------------------------------------------------

def test_a_platform_pick_becomes_an_unstarted_record(monkeypatch, tmp_path):
    monkeypatch.setattr(brief, 'BRIEF_DIR', tmp_path)
    c = card(741, mergeable='CONFLICTING')
    path = sweep.write_brief(c, 'in-progress', 'In Progress with no live or parked worker')
    ok, note = sweep.start(c, path)
    assert ok and 'start retry' in note
    rec = slots.load()['unstarted']['741']
    assert rec['branch'] == 'b741' and rec['brief'] == str(tmp_path / 'sweep-platform-741.md')
    assert 741 in slots.waiting()  # so the next sweep leaves it alone


def test_a_project_6_pick_queues_a_tslaunch_with_the_brief(tmp_path):
    seen = []
    c = card(250, repo=TS, issues=[(250, 'Sweep idle drafts')])
    ok, note = sweep.start(c, tmp_path / 'b.md', p6queue=lambda *a, **k: seen.append((a, k)))
    assert ok and seen == [((TS, 250, 'Sweep idle drafts'), {'brief': str(tmp_path / 'b.md')})]
    # tangentswarm #474: a PR that closes no issue gets a launch keyed by the PR, never "by hand"
    prs = []
    ok, note = sweep.start(card(251, repo=TS, issues=[]), tmp_path / 'b.md', p6queue=lambda *a, **k: 1 / 0,
                           p6queue_pr=lambda *a, **k: prs.append(a))
    assert ok and prs == [(TS, 251, 'PR #251', str(tmp_path / 'b.md'))] and 'by hand' not in note
    ok, note = sweep.start(card(1, repo='tangentcode/other'), tmp_path / 'b.md')
    assert not ok and 'no worker start path' in note


def test_the_brief_names_the_pr_the_reason_the_original_brief_and_the_checks(monkeypatch, tmp_path):
    monkeypatch.setattr(brief, 'BRIEF_DIR', tmp_path)
    (tmp_path / 'swarm-250-sweep-idle.md').write_text('the launch brief')
    c = card(250, repo=TS, issues=[(250, 't')])
    text = sweep.write_brief(c, 'draft', 'a draft with no pre-check').read_text()
    assert (tmp_path / 'sweep-tangentswarm-250.md').exists()
    assert f'PR #250 (https://github.com/{TS}/pull/250) on branch b250 is a draft with no pre-check' in text
    assert f'original brief first: {tmp_path / "swarm-250-sweep-idle.md"}' in text
    assert '~/.venvs/swarm-tmux/bin/python -m pytest' in text and f'gh pr ready 250 -R {TS}' in text
    assert 'needs_input' in text and text.isascii()
    (tmp_path / '741.txt').write_text('platform brief')
    assert f'original brief first: {tmp_path / "741.txt"}' in sweep.brief_text(card(741), 'in-progress', 'x',
                                                                                 sweep.original_brief(card(741)))
    assert 'No launch brief was found' in sweep.brief_text(card(9), 'draft', 'x', None)


# -- read and run -------------------------------------------------------------------------------

def item(n, repo=PLAT, col=board.IN_PROGRESS, draft=True, b=4, state='OPEN', typ='PullRequest'):
    opt = next(x for x in board.BOARDS if x.number == b).option[col]
    return {'id': f'I{n}', 'fieldValueByName': {'name': col, 'optionId': opt},
            'content': {'__typename': typ, 'number': n, 'state': state, 'isDraft': draft,
                        'createdAt': '2027-01-14T00:00:00Z', 'updatedAt': '2027-01-14T00:00:00Z',
                        'headRefName': f'b{n}', 'headRefOid': 'a' * 40, 'mergeable': 'MERGEABLE',
                        'url': f'https://github.com/{repo}/pull/{n}', 'repository': {'nameWithOwner': repo},
                        'labels': {'nodes': [{'name': 'Blocked'}]}, 'reviews': {'totalCount': 2},
                        'closingIssuesReferences': {'nodes': [
                            {'number': 7, 'title': 'T', 'repository': {'nameWithOwner': repo}},
                            {'number': 8, 'title': 'U', 'repository': {'nameWithOwner': 'x/y'}}]}}}


class Gql:
    """Two pages of board 4, one of board 6. A PR_CARD_Q read (the sweep's read right before a
    start, tangentswarm #404) answers the PR open at head a*40 with its card in cols[(repo, n)]
    (default In Progress)."""

    def __init__(self, fail=(), cols=None):
        self.calls, self.fail, self.cols, self.card_reads = [], set(fail), dict(cols or {}), []

    def __call__(self, q, org=None, n=None, c=None, owner=None, name=None):
        if q == board.PR_CARD_Q:
            repo = f'{owner}/{name}'
            self.card_reads.append((repo, n))
            b = board.for_repo(repo)
            col = self.cols.get((repo, n), board.IN_PROGRESS)
            opt = b.option.get(col)
            return {'repository': {'pullRequest': {'state': 'OPEN', 'isDraft': True, 'headRefOid': 'a' * 40,
                    'projectItems': {'nodes': [{'id': f'I{n}', 'project': {'id': b.id},
                                                'fieldValueByName': {'name': col, 'optionId': opt}}]}}}}
        self.calls.append((n, c))
        if n in self.fail:
            raise RuntimeError('rate limited')
        if n == 4 and c is None:
            nodes, nxt = [item(1), item(2, state='MERGED'), item(3, typ='Issue')], 'p2'
        elif n == 4:
            nodes, nxt = [item(4, repo='other/repo')], None
        else:
            nodes, nxt = [item(5, repo=TS, b=6)], None
        return {'organization': {'projectV2': {'items': {'nodes': nodes,
                                                         'pageInfo': {'hasNextPage': bool(nxt), 'endCursor': nxt}}}}}


def test_read_cards_keeps_open_prs_of_the_board_repos():
    g = Gql()
    cards = sweep.read_cards(g, board.BOARDS[0]) + sweep.read_cards(g, board.BOARDS[1])
    assert [(c['repo'], c['n']) for c in cards] == [(PLAT, 1), (TS, 5)]
    c = cards[0]
    assert c['col'] == board.IN_PROGRESS and c['draft'] and c['reviews'] == 2 and c['labels'] == {'blocked'}
    assert c['issues'] == [(7, 'T')] and c['created'] == c['updated'] == 1_799_884_800.0
    assert g.calls == [(4, None), (4, 'p2'), (6, None)]


def test_run_sweeps_every_board_once_per_interval_and_saves_its_state(monkeypatch):
    log, g = [], Gql()
    kw = dict(live=set(), parked=no, waiting=no, starter=starter(log), out=lambda l: None, room=lambda: 1)
    read = sweep.read_cards  # with no hold label and no review, both cards are idle drafts
    monkeypatch.setattr(sweep, 'read_cards', lambda gql, b: [dict(c, labels=set(), reviews=0) for c in read(gql, b)])
    # tangentswarm #372: the methodology board's pick first
    assert sweep.run(g, now=NOW, **kw) == [f'{TS}#5', f'{PLAT}#1']
    assert sweep.run(g, now=NOW + 60, **kw) is None  # not due yet
    assert sweep.run(g, now=NOW + sweep.EVERY, **kw) == []  # due, but acted on within the idle time
    d = sweep.load()
    assert set(d['prs']) == {f'{PLAT}#1', f'{TS}#5'} and d['at'] == NOW + sweep.EVERY
    assert log == [(5, 'draft'), (1, 'draft')]


def test_a_card_moved_to_a_hold_column_after_the_board_read_gets_no_start(monkeypatch):
    """tangentswarm #404 (class 1): the card went to Deferred between the board read and the
    start. The read right before the start sees it: no start, and no try is counted."""
    log, out, g = [], [], Gql(cols={(PLAT, 1): board.DEFERRED})
    read = sweep.read_cards
    monkeypatch.setattr(sweep, 'read_cards', lambda gql, b: [dict(c, labels=set(), reviews=0) for c in read(gql, b)])
    started = sweep.run(g, now=NOW, live=set(), parked=no, waiting=no, starter=starter(log), out=out.append,
                        room=lambda: 1)
    assert started == [f'{TS}#5'] and log == [(5, 'draft')]
    assert (PLAT, 1) in g.card_reads and (TS, 5) in g.card_reads
    assert any(f'{PLAT}#1 (draft) changed since the board read: its card is in Deferred now: no start' in l
               for l in out)
    assert f'{PLAT}#1' not in sweep.load()['prs']  # no try counted: a later sweep sees it fresh


@pytest.mark.parametrize('now, why', [
    (None, 'the PR is gone now'),
    (dict(state='MERGED', col=board.IN_PROGRESS, head='a' * 40), 'the PR is MERGED now'),
    (dict(state='OPEN', col=board.BLOCKED, head='a' * 40), 'its card is in Blocked now'),
    (dict(state='OPEN', col=board.IN_PROGRESS, head='b' * 40), 'its head is bbbbbbbb now'),
    (dict(state='OPEN', col=board.IN_PROGRESS, head='a' * 40), None),
])
def test_held_now_reads_the_pr_and_card_again(now, why):
    assert sweep.held_now(card(1), lambda c: now) == why


def test_held_now_holds_when_the_read_fails():
    def boom(c):
        raise RuntimeError('HTTP 502')
    assert 'the read before the start failed: RuntimeError: HTTP 502' in sweep.held_now(card(1), boom)


def test_a_board_that_fails_is_skipped_and_gone_prs_are_forgotten():
    out = []
    sweep.save({'at': 0, 'prs': {f'{PLAT}#99': {'head': 'x', 'tries': 1, 'at': 0}}})
    sweep.run(Gql(fail={6}), now=NOW, live=set(), parked=no, waiting=no, out=out.append,
              starter=lambda *a: pytest.fail('blocked cards are held'))
    assert any('board 6 not read: RuntimeError: rate limited' in l for l in out)
    assert sweep.load()['prs'] == {}


def test_a_board_that_fails_keeps_its_records_so_the_try_cap_holds():
    """Codex on PR #274: a failed read pruned the records of its board, so the same idle head
    got MAX_TRIES more starts once the board was read again."""
    capped = {'head': 'a' * 40, 'tries': sweep.MAX_TRIES, 'at': 0, 'told': True}
    sweep.save({'at': 0, 'prs': {f'{TS}#5': dict(capped), f'{PLAT}#99': dict(capped)}})
    sweep.run(Gql(fail={6}), now=NOW, live=set(), parked=no, waiting=no, out=lambda l: None,
              starter=lambda *a: pytest.fail('no start'))
    assert sweep.load()['prs'] == {f'{TS}#5': capped}  # board 6 kept; board 4 was read: #99 is gone
    sweep.run(Gql(fail={4, 6}), now=NOW + sweep.EVERY, live=set(), parked=no, waiting=no, out=lambda l: None)
    assert sweep.load()['prs'] == {f'{TS}#5': capped}  # nothing read: nothing forgotten


def test_a_capped_head_gets_no_start_after_its_board_is_read_again(monkeypatch):
    log = []
    read = sweep.read_cards
    monkeypatch.setattr(sweep, 'read_cards', lambda gql, b: [dict(c, labels=set(), reviews=0) for c in read(gql, b)])
    sweep.save({'at': 0, 'prs': {f'{TS}#5': {'head': 'a' * 40, 'tries': sweep.MAX_TRIES, 'at': 0, 'told': True}}})
    kw = dict(live=set(), parked=no, waiting=no, starter=starter(log), out=lambda l: None)
    sweep.run(Gql(fail={6}), now=NOW, **kw)
    sweep.run(Gql(), now=NOW + sweep.EVERY, **kw)
    assert log == [(1, 'draft')]  # platform #1 starts; tangentswarm #5 stays capped


# -- tangentswarm #266: a ready PR in In Progress, Needs Input or Parked -------------------------

class Fixer:
    """The fakes of fix_ready: the fresh read, the Codex read, the draft and the advance."""

    def __init__(self, reviewed=(), now=None, draft_ok=True):
        self.reviewed, self.now, self.draft_ok = set(reviewed), now or {}, draft_ok
        self.drafted, self.advanced, self.reads, self.asked = [], [], [], []
        self.ask_ok = True

    def reread(self, c):
        self.reads.append((c['repo'], c['n']))
        base = dict(state='OPEN', draft=c['draft'], head=c['head'], item=f"I{c['n']}", col=c['col'])
        return dict(base, **self.now.get((c['repo'], c['n']), {}))

    def kw(self):
        return dict(reread=self.reread, reviewed=lambda c: (c['repo'], c['n']) in self.reviewed,
                    draft=lambda c: self.drafted.append((c['repo'], c['n'])) or self.draft_ok,
                    advancer=lambda c, item: self.advanced.append((c['repo'], c['n'], item)) or ['moved'],
                    asker=self.ask)

    def ask(self, c):
        self.asked.append((c['repo'], c['n'], c['head']))
        if not self.ask_ok:
            raise RuntimeError('HTTP 502')
        return ['asked']


def fix(cards, f, dry=False, asks=None):
    out = []
    done = sweep.fix_ready(cards, None, dry=dry, out=out.append, asks=asks, **f.kw())
    return done, out


def sanity_not_draft(cards):
    """The sanity check's not-draft findings for the sweep's cards (a later sanity pass)."""
    from tangentswarm import sanity
    sc = [dict(board=c['board'], kind='pr', repo=c['repo'], n=c['n'], col=c['col'], draft=c['draft'],
               branch=c['branch'], labels=c['labels'], closes=[]) for c in cards]
    return [x['key'] for x in sanity.check(sc, [], parked=None) if x['rule'] == 'not-draft']


def test_a_ready_pr_in_in_progress_with_a_new_head_is_advanced_to_auto_review():
    """The worker marked a head ready that Codex has not seen: the work is done (#84)."""
    c = card(737, draft=False)
    f = Fixer()
    assert sanity_not_draft([c]) == [f'not-draft:{PLAT}#737']
    done, out = fix([c], f)
    assert done == [(f'{PLAT}#737', 'advance')] and f.advanced == [(PLAT, 737, 'I737')] and f.drafted == []
    assert c['col'] == board.AUTO_REVIEW and 'ADVANCE' in out[0]
    assert sanity_not_draft([c]) == []  # a later sweep does not report it
    assert picks([c]) == []             # and it gets no worker


def test_a_ready_pr_in_in_progress_whose_head_codex_saw_becomes_a_draft_and_gets_a_worker():
    """A head that was reviewed came back (a reject or findings): it needs work."""
    c = card(767, draft=False, reviews=2)
    f = Fixer(reviewed={(PLAT, 767)})
    done, out = fix([c], f)
    assert done == [(f'{PLAT}#767', 'draft')] and f.drafted == [(PLAT, 767)] and f.advanced == []
    assert c['draft'] and c['col'] == board.IN_PROGRESS and 'DRAFT' in out[0]
    assert sanity_not_draft([c]) == []
    assert picks([c]) == [(767, 'in-progress')]  # no live worker: the sweep starts one
    assert picks([c], live={('platform', c['branch'])}) == []  # a live worker keeps it


@pytest.mark.parametrize('col', [board.NEEDS_INPUT, board.BLOCKED])
def test_a_ready_pr_in_needs_input_or_parked_becomes_a_draft_and_is_never_advanced(col):
    """platform #759 sat ready in Needs Input. A question is open: never Auto Review, no worker."""
    c = card(759, col=col, draft=False)
    f = Fixer()  # Codex has not seen the head, but the card is not in In Progress
    done, _ = fix([c], f)
    assert done == [(f'{PLAT}#759', 'draft')] and f.advanced == [] and c['col'] == col
    assert sanity_not_draft([c]) == [] and picks([c]) == []


def test_drafts_and_other_columns_are_not_touched():
    cards = [card(1), card(2, col=board.AUTO_REVIEW, draft=False), card(3, col=board.NEEDS_INPUT)]
    f = Fixer()
    assert fix(cards, f) == ([], []) and f.reads == []


@pytest.mark.parametrize('change', [dict(draft=True), dict(col=board.AUTO_REVIEW), dict(head='b' * 40),
                                    dict(state='CLOSED')])
def test_a_card_or_pr_that_changed_since_the_board_read_is_left_alone(change):
    """Class 1: the worker handed off (Auto Review), drafted, pushed or closed it after the read."""
    c = card(816, draft=False)
    f = Fixer(now={(PLAT, 816): change})
    done, out = fix([c], f)
    assert done == [] and f.drafted == [] and f.advanced == [] and 'changed since the board read' in out[0]
    assert not c['draft'] and c['col'] == board.IN_PROGRESS


def test_a_failed_draft_records_nothing_and_the_next_sweep_tries_again():
    """Class 3: the outcome, not the attempt."""
    c = card(788, col=board.NEEDS_INPUT, draft=False)
    f = Fixer(draft_ok=False)
    done, out = fix([c], f)
    assert done == [] and not c['draft'] and 'tried again next sweep' in out[0]
    assert sanity_not_draft([c]) == [f'not-draft:{PLAT}#788']
    f.draft_ok = True
    assert fix([c], f)[0] == [(f'{PLAT}#788', 'draft')] and f.drafted == [(PLAT, 788)] * 2


def test_a_failed_advance_leaves_the_card_and_is_told():
    c = card(818, draft=False)
    f = Fixer()
    kw = dict(f.kw(), advancer=lambda c, item: (_ for _ in ()).throw(RuntimeError('gh down')))
    out = []
    assert sweep.fix_ready([c], None, out=out.append, **kw) == []
    assert c['col'] == board.IN_PROGRESS and 'fix failed: RuntimeError: gh down' in out[0]


def test_the_same_number_in_two_repos_is_fixed_per_repo():
    """Class 4: platform #254 and tangentswarm #254 are two PRs."""
    a, b = card(254, draft=False), card(254, repo=TS, draft=False)
    f = Fixer(reviewed={(TS, 254)})
    done, _ = fix([a, b], f)
    assert done == [(f'{PLAT}#254', 'advance'), (f'{TS}#254', 'draft')]
    assert f.advanced == [(PLAT, 254, 'I254')] and f.drafted == [(TS, 254)]


def test_a_dry_run_changes_nothing():
    cards = [card(1, draft=False), card(2, col=board.NEEDS_INPUT, draft=False)]
    f = Fixer()
    done, out = fix(cards, f, dry=True)
    assert done == [] and f.drafted == f.advanced == [] and not cards[0]['draft'] and not cards[1]['draft']
    assert 'would move' in out[0] and 'would convert' in out[1]


def test_run_fixes_before_it_picks(monkeypatch):
    """The sweep: the ready In Progress PR whose head was reviewed becomes a draft and gets a worker."""
    log, f = [], Fixer(reviewed={(PLAT, 1)})
    read = sweep.read_cards
    monkeypatch.setattr(sweep, 'read_cards', lambda gql, b: [dict(c, labels=set(), draft=False) for c in read(gql, b)
                                                             if c['n'] == 1])
    assert sweep.run(Gql(), now=NOW, live=set(), parked=no, waiting=no, starter=starter(log),
                     out=lambda l: None, fix=f.kw()) == [f'{PLAT}#1']
    assert f.drafted == [(PLAT, 1)] and log == [(1, 'in-progress')]


def test_a_failed_codex_ask_after_the_move_keeps_auto_review_and_is_asked_again_next_sweep():
    """Codex on PR #310: the move worked and the ask failed. The card is in Auto Review: it
    gets no worker, and the next sweep asks again while it is still there at that head."""
    c = card(795, draft=False)
    f, asks = Fixer(), {}
    f.ask_ok = False
    done, out = fix([c], f, asks=asks)
    assert done == [(f'{PLAT}#795', 'advance')] and c['col'] == board.AUTO_REVIEW
    assert asks == {f'{PLAT}#795': c['head']} and 'tried again next sweep' in out[-1]
    assert picks([c]) == []  # no worker for a PR that went to review
    f.ask_ok = True
    later = card(795, col=board.AUTO_REVIEW, draft=False)  # the next sweep's board read
    done, out = fix([later], f, asks=asks)
    assert done == [] and asks == {} and 'ASK' in out[0] and f.asked == [(PLAT, 795, 'a' * 40)] * 2
    assert f.advanced == [(PLAT, 795, 'I795')]  # moved once


def test_a_mover_that_raises_after_the_move_happened_still_counts_as_moved():
    """Same class: the error came after the card moved on GitHub. The fresh read decides."""
    c = card(657, draft=False)
    f = Fixer()
    reads = iter([dict(state='OPEN', draft=False, head=c['head'], item='I657', col=board.IN_PROGRESS),
                  dict(state='OPEN', draft=False, head=c['head'], item='I657', col=board.AUTO_REVIEW)])

    def boom(c, item):
        raise RuntimeError('cache patch failed')
    out = []
    done = sweep.fix_ready([c], None, out=out.append, **dict(f.kw(), reread=lambda c: next(reads), advancer=boom))
    assert done == [(f'{PLAT}#657', 'advance')] and c['col'] == board.AUTO_REVIEW and picks([c]) == []
    assert f.asked == [(PLAT, 657, 'a' * 40)] and 'the card is in Auto Review' in out[0]


def test_a_draft_step_that_fails_after_gh_converted_the_pr_counts_as_a_draft():
    """Same class: gh made it a draft, then the label removal failed (make_draft returns False)."""
    c = card(786, col=board.NEEDS_INPUT, draft=False)
    f = Fixer(draft_ok=False)
    reads = iter([dict(state='OPEN', draft=False, head=c['head'], item='I786', col=board.NEEDS_INPUT),
                  dict(state='OPEN', draft=True, head=c['head'], item='I786', col=board.NEEDS_INPUT)])
    out = []
    done = sweep.fix_ready([c], None, out=out.append, **dict(f.kw(), reread=lambda c: next(reads)))
    assert done == [(f'{PLAT}#786', 'draft')] and c['draft'] and 'label removal' in out[0]
    assert sanity_not_draft([c]) == []


def test_a_pending_ask_is_dropped_when_the_card_or_head_moved_on():
    for later in (card(795, col=board.IN_PROGRESS, draft=True), card(795, col=board.AUTO_REVIEW, draft=False,
                                                                       head='b' * 40)):
        f, asks = Fixer(), {f'{PLAT}#795': 'a' * 40}
        fix([later], f, asks=asks)
        assert asks == {} and f.asked == []


@pytest.mark.parametrize('change', [dict(col=board.BLOCKED), dict(col=board.NEEDS_INPUT), dict(draft=True),
                                    dict(head='b' * 40), dict(state='CLOSED')])
def test_a_pending_ask_reads_the_card_again_and_is_dropped_when_it_changed_after_the_board_read(change):
    """Codex on PR #310 (P2): the board read says Auto Review, but the card went to Parked or
    Needs Input, or the PR became a draft, got a new head or closed after that read: no ask."""
    later = card(795, col=board.AUTO_REVIEW, draft=False)
    f, asks = Fixer(now={(PLAT, 795): change}), {f'{PLAT}#795': 'a' * 40}
    done, out = fix([later], f, asks=asks)
    assert f.reads == [(PLAT, 795)] and f.asked == [] and asks == {} and 'no Codex ask' in out[0]


def test_a_pending_ask_stays_pending_when_the_read_before_it_fails():
    later = card(795, col=board.AUTO_REVIEW, draft=False)
    f, asks = Fixer(), {f'{PLAT}#795': 'a' * 40}
    out = []

    def boom(c):
        raise RuntimeError('HTTP 502')
    sweep.fix_ready([later], None, out=out.append, asks=asks, **dict(f.kw(), reread=boom))
    assert f.asked == [] and asks == {f'{PLAT}#795': 'a' * 40} and 'tried again next sweep' in out[0]


def test_run_keeps_a_failed_ask_in_the_sweep_state(monkeypatch):
    f = Fixer()
    f.ask_ok = False
    read = sweep.read_cards
    monkeypatch.setattr(sweep, 'read_cards', lambda gql, b: [dict(c, labels=set(), draft=False) for c in read(gql, b)
                                                             if c['n'] == 1])
    started = sweep.run(Gql(), now=NOW, live=set(), parked=no, waiting=no,
                        starter=lambda *a: pytest.fail('the PR went to review'), out=lambda l: None, fix=f.kw())
    assert started == [] and sweep.load()['asks'] == {f'{PLAT}#1': 'a' * 40}


def test_advance_card_moves_to_auto_review_and_asks_codex_for_the_head(monkeypatch):
    from tangentswarm import webhook as W
    seen = []
    monkeypatch.setattr(W.Executor, 'move', lambda self, n, item, col, repo=None:
                        seen.append(('move', self.repo, n, item, col)) or self.note(f"#{n} -> {col}"))
    monkeypatch.setattr(W.Executor, 'pr_full', lambda self, n: {'headRefOid': 'a' * 40})
    monkeypatch.setattr(W.Executor, 'ask_codex', lambda self, n, head, full, col=None:
                        seen.append(('ask', self.repo, n, head, col)))
    c = card(5, repo=TS, draft=False)
    assert sweep.advance_card(c, 'I5') == ['#5 -> Auto Review']
    assert seen == [('move', TS, 5, 'I5', board.AUTO_REVIEW)]
    sweep.ask_review(c)
    assert seen[1:] == [('ask', TS, 5, 'a' * 40, board.AUTO_REVIEW)]


# -- tangentswarm #372: the pick order and every free slot ---------------------------------------

def test_picks_start_methodology_then_fast_track_then_the_rest(monkeypatch):
    monkeypatch.setattr(sweep, 'MAX_STARTS', 10)
    cards = [card(10), card(30, labels=('fast-track',)), card(20, issues=((7, 'x'),)),
             card(40, repo=TS)]
    cards[2]['issue_labels'] = {'fast-track'}  # fast-track by the issue it closes
    log = []
    got = sweep.act(sweep.pick(cards, set(), no, no, NOW), {'prs': {}}, NOW, out=lambda l: None,
                    starter=starter(log), room=lambda: 1)
    assert got == [f'{TS}#40', f'{PLAT}#20', f'{PLAT}#30', f'{PLAT}#10']


def test_project_6_picks_fill_every_free_slot_and_no_more(monkeypatch):
    monkeypatch.setattr(sweep, 'MAX_STARTS', 1)  # the platform limit does not hold Project 6 starts
    reads, out, log = [], [], []

    def room():
        reads.append(1)
        return 3
    p = sweep.pick([card(n, repo=TS) for n in range(1, 6)], set(), no, no, NOW)
    got = sweep.act(p, {'prs': {}}, NOW, out=out.append, starter=starter(log), room=room)
    assert got == [f'{TS}#{n}' for n in (1, 2, 3)] and reads == [1]  # the free slots are read once
    assert len([l for l in out if 'waits: no free Project 6 worker slot' in l]) == 2


def test_no_free_slot_starts_no_project_6_pick_but_a_platform_pick_still_starts(monkeypatch):
    monkeypatch.setattr(sweep, 'MAX_STARTS', 1)
    d, log = {'prs': {}}, []
    p = sweep.pick([card(1, repo=TS), card(2)], set(), no, no, NOW)
    assert sweep.act(p, d, NOW, out=lambda l: None, starter=starter(log), room=lambda: 0) == [f'{PLAT}#2']
    assert f'{TS}#1' not in d['prs']  # not tried: the next sweep tries it, with no try counted


def test_a_failed_start_uses_no_slot(monkeypatch):
    log = []

    def go(c, rule, why):
        if c['n'] == 1:
            return False, 'spool full'
        return starter(log)(c, rule, why)
    p = sweep.pick([card(n, repo=TS) for n in (1, 2)], set(), no, no, NOW)
    assert sweep.act(p, {'prs': {}}, NOW, out=lambda l: None, starter=go, room=lambda: 1) == [f'{TS}#2']


def test_the_free_slots_fail_closed(monkeypatch):
    from tangentswarm import p6cap, tslaunch

    def boom(**kw):
        raise OSError('no tmux')
    monkeypatch.setattr(p6cap, 'headroom', boom)
    assert REAL_ROOM(queued=0) == 0
    monkeypatch.setattr(p6cap, 'headroom', lambda live=None, queued=0: (5 - queued, ''))
    monkeypatch.setattr(tslaunch, 'spooled', lambda: {(TS, 1), (TS, 2)})
    assert REAL_ROOM() == 3  # the queued launches use slots too


def test_read_cards_keeps_the_labels_of_the_issues_a_pr_closes():
    class G(Gql):
        def __call__(self, q, org, n, c):
            d = super().__call__(q, org, n, c)
            for it in d['organization']['projectV2']['items']['nodes']:
                for i in it['content']['closingIssuesReferences']['nodes']:
                    other = i['repository']['nameWithOwner'] == 'x/y'  # not closed by a PR of that repo
                    i['labels'] = {'nodes': [{'name': 'urgent' if other else 'Fast-Track'}]}
            return d
    c = sweep.read_cards(G(), board.BOARDS[0])[0]
    assert c['repo'] == PLAT and c['issue_labels'] == {'fast-track'}
    assert sweep.order_key((c, 'draft', ''))[0][0] == 1  # the fast-track tier of another board


def test_a_pr_launch_in_flight_counts_as_waiting_for_a_pr_with_no_issue():
    """tangentswarm #474, class 5: a queued PR-keyed start is not queued again by the next sweep.
    Class 4: the same number in another repo is not waiting."""
    waiting = sweep.waiting_test(st={}, p6flying={(TS, 251)})
    assert waiting(card(251, repo=TS, issues=[]))
    assert not waiting(card(251, repo='tangentcode/methodology', issues=[]))


def test_the_sweep_brief_of_a_pr_with_no_issue_names_the_closing_link(tmp_path):
    text = sweep.brief_text(card(251, repo=TS, issues=[]), 'in-progress', 'idle')
    assert 'closes no issue' in text and 'Closes OWNER/REPO#N' in text


# -- tangentswarm #610: the waits that the sanity check reads ----------------------------------

def test_a_pick_that_waits_for_a_slot_is_recorded_and_its_since_is_kept(monkeypatch):
    """b4#60 waited for a Project 6 slot pass after pass: one wait, its first sweep kept."""
    monkeypatch.setattr(sweep, 'EVERY', 600)
    d, log = {'prs': {}}, []
    p = sweep.pick([card(1, repo=TS)], set(), no, no, NOW)
    sweep.act(p, d, NOW, out=lambda l: None, starter=starter(log), room=lambda: 0)
    sweep.act(p, d, NOW + sweep.EVERY, out=lambda l: None, starter=starter(log), room=lambda: 0)  # a second sweep
    rec = d['waits'][f'{TS}#1']
    assert log == [] and rec['since'] == NOW and rec['at'] == NOW + sweep.EVERY and 'no free' in rec['why']
    late = NOW + sweep.EVERY + sweep.wait_fresh() + 1  # the sweeps did not see it wait meanwhile: a new wait
    sweep.act(p, d, late, out=lambda l: None, starter=starter(log), room=lambda: 0)
    assert d['waits'][f'{TS}#1']['since'] == late


def test_a_new_head_starts_a_new_wait():
    d = {'prs': {}}
    sweep.note_wait(d, card(1, repo=TS), NOW, 'w')
    sweep.note_wait(d, card(1, repo=TS, head='b' * 40), NOW + 60, 'w')
    assert d['waits'][f'{TS}#1']['since'] == NOW + 60


def test_a_started_pick_records_its_launch_and_a_failed_one_records_nothing():
    """Class 3: only a start that queued its launch is recorded; a failed start leaves no wait."""
    log = []

    def go(c, rule, why):
        return (False, 'spool full') if c['n'] == 2 else starter(log)(c, rule, why)
    d = {'prs': {}, 'waits': {f'{TS}#2': {'head': 'a' * 40, 'since': NOW - 60, 'at': NOW - 60, 'why': 'w'}}}
    p = sweep.pick([card(1, repo=TS, issues=((7, 'x'),)), card(2, repo=TS), card(3, repo=TS, issues=())],
                   set(), no, no, NOW)
    sweep.act(p, d, NOW, out=lambda l: None, starter=go, room=lambda: 5)
    assert d['waits'][f'{TS}#1']['launch'] == [TS, 7]  # the launch is keyed by its issue
    assert d['waits'][f'{TS}#3']['launch'] == [TS, 3]  # tangentswarm #474: keyed by the PR
    assert f'{TS}#2' not in d['waits']


def test_a_dry_sweep_records_no_wait():
    d = {'prs': {}}
    p = sweep.pick([card(1, repo=TS)], set(), no, no, NOW)
    sweep.act(p, d, NOW, dry=True, out=lambda l: None, room=lambda: 0)
    assert not d.get('waits')


def test_waiting_prs_counts_a_fresh_slot_wait_and_a_launch_in_flight_only(monkeypatch):
    monkeypatch.setattr(sweep, 'EVERY', 600)
    monkeypatch.setattr(sweep, 'WAIT_MAX_HOURS', 5)
    fresh = NOW - sweep.wait_fresh()
    d = {'waits': {
        f'{TS}#1': dict(head='h', since=fresh, at=fresh, why='w'),                    # seen by the last sweeps
        f'{TS}#2': dict(head='h', since=fresh - 1, at=fresh - 1, why='w'),            # not seen any more
        f'{TS}#3': dict(head='h', since=NOW - 7200, at=NOW - 7200, why='s', launch=[TS, 9]),  # in flight
        f'{TS}#4': dict(head='h', since=NOW - 7200, at=NOW - 7200, why='s', launch=[TS, 4]),  # ran already
        f'{PLAT}#5': dict(head='h', since=NOW - 5 * H, at=NOW, why='w'),              # past the limit
        'junk': {}, f'{TS}#x': {}}}
    got = sweep.waiting_prs(NOW, d=d, flying={(TS, 9), ('tangentcode/methodology', 4)})
    assert got == {(TS, 1), (TS, 3)}  # #4's launch is in flight in another repo only (class 4)


def test_waiting_prs_reads_the_saved_state_and_prune_forgets_closed_prs():
    d = sweep.load()
    sweep.note_wait(d, card(1, repo=TS), NOW, 'w')
    sweep.note_wait(d, card(2, repo=TS), NOW, 'w')
    sweep.prune(d, [card(1, repo=TS)], {TS})
    sweep.save(d)
    assert sweep.waiting_prs(NOW, flying=set()) == {(TS, 1)}


def test_a_wait_after_a_launch_that_ran_is_a_new_wait():
    """Codex on PR #613: the launch ran (its worker came and went), and the PR waits again much
    later. The new wait starts now; the old since would put it past the limit at once."""
    late = NOW + sweep.WAIT_MAX_HOURS * H + 1
    for launch in (None, [TS, 800]):  # a slot wait, or a second start
        d = {'prs': {}}
        sweep.note_wait(d, card(1, repo=TS), NOW, 'started', launch=[TS, 800])
        sweep.note_wait(d, card(1, repo=TS), late, 'again', launch=launch, flying=set)
        assert d['waits'][f'{TS}#1']['since'] == late
        assert sweep.waiting_prs(late, d=d, flying={(TS, 800)}) == {(TS, 1)}


def test_a_slot_wait_while_the_launch_is_still_queued_keeps_its_since():
    """The neighbor case: the launch still waits in the spool, so the wait has no break; a new
    head breaks it anyway."""
    d = {'prs': {}}
    sweep.note_wait(d, card(1, repo=TS), NOW, 'started', launch=[TS, 800])
    sweep.note_wait(d, card(1, repo=TS), NOW + 5 * H, 'slot wait', flying=lambda: {(TS, 800)})
    assert d['waits'][f'{TS}#1']['since'] == NOW
    sweep.note_wait(d, card(1, repo=TS), NOW, 'started', launch=[TS, 800])
    sweep.note_wait(d, card(1, repo=TS, head='b' * 40), NOW + 60, 'slot wait', flying=lambda: {(TS, 800)})
    assert d['waits'][f'{TS}#1']['since'] == NOW + 60


def test_a_relaunch_after_a_launch_that_ran_starts_a_new_wait(monkeypatch):
    """Codex on PR #613: the new request has the same (repo, issue) key as the old one. Read
    after the start, it looked like the old launch was still in flight, so the old since was
    kept and the new launch was past the limit at once. Continuity is read before the start."""
    from tangentswarm import tslaunch
    flying = set()
    monkeypatch.setattr(tslaunch, 'in_flight', lambda *a, **k: set(flying))

    def go(c, rule, why):
        flying.add((TS, 800))  # the start queues the new request under the old key
        return True, 'queued'
    later = NOW + sweep.WAIT_MAX_HOURS * H + 1
    d = {'prs': {}, 'waits': {f'{TS}#1': dict(head='a' * 40, since=NOW, at=NOW, why='s', launch=[TS, 800])}}
    p = sweep.pick([card(1, repo=TS, issues=((800, 'x'),))], set(), no, no, later)
    assert sweep.act(p, d, later, out=lambda l: None, starter=go, room=lambda: 1) == [f'{TS}#1']
    assert d['waits'][f'{TS}#1']['since'] == later
    assert sweep.waiting_prs(later, d=d, flying=flying) == {(TS, 1)}


def test_a_start_after_a_renewed_slot_wait_keeps_its_since(monkeypatch):
    """The neighbor case: the PR waited for a slot in the last sweep, and now starts: one wait."""
    monkeypatch.setattr(sweep, 'EVERY', 600)
    d = {'prs': {}, 'waits': {f'{TS}#1': dict(head='a' * 40, since=NOW - 7200, at=NOW - 600, why='w')}}
    p = sweep.pick([card(1, repo=TS)], set(), no, no, NOW)
    sweep.act(p, d, NOW, out=lambda l: None, starter=starter([]), room=lambda: 1)
    assert d['waits'][f'{TS}#1']['since'] == NOW - 7200 and d['waits'][f'{TS}#1']['launch'] == [TS, 800]


# -- cloud workers (tangentswarm #1054) ----------------------------------------------------------

def test_a_pick_with_a_cloud_worker_gets_no_local_worker():
    """No state file: the issue has the mark and a thread that a person wrote down. #6 has none, and
    the same number in another repo is another PR."""
    import cloudfake
    from tangentswarm import cloudworkers
    for mark in ('label', 'field'):
        cloudworkers._looked.clear()
        gh, out = cloudfake.by_hand(TS, 5, mark), []
        got = sweep.not_in_cloud([(card(n, repo=r), 'draft', 'idle') for r, n in ((TS, 5), (TS, 6), (PLAT, 5))], gh.gql, out.append)
        assert [(c['repo'], c['n']) for c, _, _ in got] == [(TS, 6), (PLAT, 5)] and cloudfake.CODEX in out[0]


def test_a_pick_whose_cloud_worker_is_not_read_waits_for_the_next_sweep():
    import cloudfake
    gh, out = cloudfake.by_hand(TS, 5), []
    gh.fail = 'comments(last'
    assert sweep.not_in_cloud([(card(5, repo=TS), 'draft', 'idle')], gh.gql, out.append) == [] and 'not read' in out[0]


def test_an_idle_cloud_worker_of_the_swarm_is_still_resumed():
    from tangentswarm import cloudworkers as C
    C._rw(lambda d: d.__setitem__(f'{TS}#5', dict(repo=TS, pr=5, branch='b5', agent='codex', thread='t', status=C.FINISHED)))
    pick = (card(5, repo=TS), sweep.PARKED, 'idle')
    assert sweep.not_in_cloud([pick], None) == [pick]
    C._update(f'{TS}#5', status=C.UNSURE)  # maybe a run works: no second worker
    assert sweep.not_in_cloud([pick], None, lambda s: None) == []


def test_the_sweep_run_asks_for_cloud_workers(monkeypatch):
    log, asked = [], []
    monkeypatch.setattr(sweep, 'read_cards', lambda gql, b: [card(5, repo=TS)] if TS in b.repos else [])
    monkeypatch.setattr(sweep, 'not_in_cloud', lambda picks, gql, out: asked.extend(picks) or [])
    sweep.run(None, now=NOW, live=set(), parked=no, waiting=no, starter=lambda *a: log.append(a), out=lambda s: None,
              exited=False, fresh=lambda c: None, room=lambda: 1)
    assert [c['n'] for c, _, _ in asked] == [5] and log == []
