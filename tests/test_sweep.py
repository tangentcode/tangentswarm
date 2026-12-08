"""The idle sweep (tangentswarm #250). Every board read, worker start and process read is a
fake: no network in these tests."""
import pytest

from tangentswarm import board, brief, slots, sweep

PLAT = 'tangentcode/platform'
TS = 'tangentcode/tangentswarm'
NOW = 1_800_000_000.0
H = 3600


def card(n=835, repo=PLAT, col=board.IN_PROGRESS, draft=True, age=30 * H, quiet=30 * H, reviews=0,
         mergeable='MERGEABLE', labels=(), issues=((800, 'Some issue'),), head='a' * 40, branch=None):
    return dict(board=4 if repo == PLAT else 6, repo=repo, n=n, col=col, draft=draft, branch=branch or f'b{n}',
                head=head, url=f'https://github.com/{repo}/pull/{n}', created=NOW - age, updated=NOW - quiet,
                reviews=reviews, mergeable=mergeable, labels=set(labels), issues=list(issues))


def no(c):
    return False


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


@pytest.mark.parametrize('col', [board.NEEDS_INPUT, board.PARKED, board.DONE, board.CANCELED])
def test_a_hold_column_is_never_touched(col):
    assert picks([card(1, col=col)]) == []


@pytest.mark.parametrize('label', ['blocked', 'parked'])
def test_a_hold_label_is_never_touched(label):
    assert picks([card(1, labels=(label,))]) == []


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


def test_waiting_for_a_platform_start_or_a_p6_launch():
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


def test_a_project_6_pick_queues_a_p6launch_with_the_brief(tmp_path):
    seen = []
    c = card(250, repo=TS, issues=[(250, 'Sweep idle drafts')])
    ok, note = sweep.start(c, tmp_path / 'b.md', p6queue=lambda *a, **k: seen.append((a, k)))
    assert ok and seen == [((TS, 250, 'Sweep idle drafts'), {'brief': str(tmp_path / 'b.md')})]
    ok, note = sweep.start(card(251, repo=TS, issues=[]), tmp_path / 'b.md', p6queue=lambda *a, **k: 1 / 0)
    assert not ok and 'closes no issue' in note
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
    """Two pages of board 4, one of board 6."""

    def __init__(self, fail=()):
        self.calls, self.fail = [], set(fail)

    def __call__(self, q, org, n, c):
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
    kw = dict(live=set(), parked=no, waiting=no, starter=starter(log), out=lambda l: None)
    read = sweep.read_cards  # with no hold label and no review, both cards are idle drafts
    monkeypatch.setattr(sweep, 'read_cards', lambda gql, b: [dict(c, labels=set(), reviews=0) for c in read(gql, b)])
    assert sweep.run(g, now=NOW, **kw) == [f'{PLAT}#1', f'{TS}#5']
    assert sweep.run(g, now=NOW + 60, **kw) is None  # not due yet
    assert sweep.run(g, now=NOW + sweep.EVERY, **kw) == []  # due, but acted on within the idle time
    d = sweep.load()
    assert set(d['prs']) == {f'{PLAT}#1', f'{TS}#5'} and d['at'] == NOW + sweep.EVERY
    assert log == [(1, 'draft'), (5, 'draft')]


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
