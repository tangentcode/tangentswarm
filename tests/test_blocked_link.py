"""tangentswarm #1039: an item with the `blocked` label and a `Blocked by: owner/repo#N` comment, in
either order, gets the native "Blocked by" link. Every GitHub call is a fake: no network."""
import threading

import pytest

from tangentswarm import blocked as B, webhook as W
from test_blocked import PTW, TS, Hub
from test_tracking_only_matrix import VID, make_board, use

N, BY = 1026, 1003
LINE = f'Blocked by: {TS}#{BY}'
ME = (TS, N)


def world(labels=(), comments=(), kind='Issue', closes=(), state='OPEN'):
    h = Hub().add(TS, N, state, labels=labels, comments=comments, kind=kind, closes=closes)
    for n in (BY, 7):
        h.add(TS, n, kind='Issue')
    return h


def links(h):
    return [c for c in h.calls if 'dependencies/blocked_by' in ' '.join(c)]


def label_event(repo=TS, n=N, event='issues', name='blocked'):
    return event, {'action': 'labeled', 'label': {'name': name}, 'repository': {'full_name': repo},
                   'sender': {'login': 'x'}, 'issue' if event == 'issues' else 'pull_request':
                   {'number': n, 'state': 'open', 'draft': True, 'base': {'ref': 'main'}}}


def comment_event(body=LINE, repo=TS, n=N, action='created', who='tangentstorm', pr=False):
    issue = {'number': n, 'state': 'open', 'labels': [], **({'pull_request': {}} if pr else {})}
    return 'issue_comment', {'action': action, 'repository': {'full_name': repo}, 'sender': {'login': who},
                             'issue': issue, 'comment': {'body': body, 'user': {'login': who}}}


def deliver(h, ev):
    """The blocked_link actions of one delivery, run by the real executor. Returns it."""
    ex = W.Executor(g={'gql': h.gql}, sh=h.sh)
    ex.wakes = []
    ex.wake = lambda *a, **k: ex.wakes.append(a)
    for a in W.classify(*ev, poke=False):
        if a.kind == 'blocked_link':
            ex.run(a)
    return ex


def kinds(ev):
    return [a.kind for a in W.classify(*ev, poke=False)]


# -- the three cases of the issue ------------------------------------------------------------------

def test_label_then_comment_makes_the_link():
    h = world(labels=['blocked'])
    assert deliver(h, label_event()).errors == [] and links(h) == []
    h.comment(TS, N, LINE)
    assert deliver(h, comment_event()).errors == []
    assert h.deps == {ME: [(TS, BY)]}


def test_comment_then_label_makes_the_link():
    h = world(comments=[LINE])
    assert deliver(h, comment_event()).errors == [] and links(h) == []
    h.items[ME]['labels'].append('blocked')
    assert deliver(h, label_event()).errors == []
    assert h.deps == {ME: [(TS, BY)]}


def test_a_label_with_no_comment_is_left_for_the_sanity_check():
    h = world(labels=['blocked'], comments=['It waits.'])
    assert deliver(h, label_event()).errors == []
    B.check(TS, N, gql=h.gql, sh=h.sh)
    assert h.calls == [] and h.items[ME]['labels'] == ['blocked']


# -- the events --------------------------------------------------------------------------------------

@pytest.mark.parametrize('who', ['tangentstorm', 'swarmbot', 'someapp[bot]'])
@pytest.mark.parametrize('pr', [True, False])
@pytest.mark.parametrize('action, want', [('created', True), ('edited', True), ('deleted', False)])
def test_a_blocked_by_comment_by_anyone_is_an_event(who, pr, action, want):
    assert ('blocked_link' in kinds(comment_event(who=who, pr=pr, action=action))) is want


@pytest.mark.parametrize('repo', [PTW, TS])
@pytest.mark.parametrize('pr', [True, False])
@pytest.mark.parametrize('who', [W.MICHAL, 'someapp[bot]'])
@pytest.mark.parametrize('body', [LINE, f'It waits.\n{LINE}'])  # the first reads as a worker status (BLOCKED)
def test_a_comment_keeps_its_other_actions(repo, pr, who, body):
    ev = comment_event(body, repo=repo, who=who, pr=pr)
    others = [a.kind for a in W._classify(*ev) if a.kind != 'skip']  # the same text with no link action
    assert kinds(ev) == others + ['blocked_link']


def test_an_answer_with_a_blocked_by_line_is_relayed_and_linked():
    assert kinds(comment_event(f'It waits.\n{LINE}', repo=PTW, who=W.MICHAL, pr=True)) == ['relay', 'blocked_link']


def test_other_events_are_not_link_events():
    lift = B.lift_body([(TS, BY)], {(TS, BY): 'CLOSED'}) + '\n' + LINE
    for ev in (comment_event('It waits.'), comment_event('Blocked by #1003'), comment_event(lift),
               comment_event(repo='other/repo'), label_event(repo='other/repo'), label_event(name='bug')):
        assert 'blocked_link' not in kinds(ev)
    assert 'blocked_link' in kinds(label_event(event='pull_request'))


def test_a_dry_run_makes_nothing():
    h = world(['blocked'], [LINE])
    ex = W.Executor(g={'gql': h.gql}, sh=h.sh, dry=True)
    for a in W.classify(*label_event(), poke=False):
        if a.kind == 'blocked_link':
            ex.run(a)
    assert ex.errors == [] and h.calls == []
    B.check(TS, N, gql=h.gql, sh=h.sh, dry=True)
    assert h.calls == []


# -- which link --------------------------------------------------------------------------------------

def link(h, repo=TS, n=N):
    return B.link_comment(repo, n, gql=h.gql, sh=h.sh)['state']


def test_every_comment_of_the_hold_names_blockers():  # tangentswarm #1052: a later comment adds to the hold
    h = world(['blocked'], [f'Blocked by: {TS}#7', LINE])
    assert link(h) == 'linked' and sorted(h.deps[ME]) == sorted([(TS, 7), (TS, BY)])


def test_an_open_native_link_to_another_issue_is_the_hold_already():
    h = world(['blocked'], [LINE]).block(ME, (TS, 7))
    assert link(h) == 'skip' and links(h) == []


def test_a_closed_native_link_does_not_count():
    h = world(['blocked'], [LINE]).block(ME, (TS, 7))
    h.items[(TS, 7)]['state'] = 'CLOSED'
    assert link(h) == 'linked' and h.deps[ME] == [(TS, 7), (TS, BY)]


@pytest.mark.parametrize('change', [
    lambda h: h.items[(TS, BY)].update(state='CLOSED'),
    lambda h: h.items[ME].update(state='CLOSED'),
    lambda h: h.items.pop((TS, BY)),
    lambda h: h.items[(TS, BY)].update(kind='PullRequest'),  # it closes no issue: no link can name it
    lambda h: h.items[ME]['comments'][0].update(body=f'Blocked by: {TS}#{N}')])
def test_a_blocker_that_no_link_can_name_makes_nothing(change):
    h = world(['blocked'], [LINE])
    change(h)
    assert link(h) == 'skip' and h.calls == []


def test_one_bad_blocker_does_not_stop_the_other():
    h = world(['blocked'], [f'Blocked by: {TS}#99999\n{LINE}'])
    assert link(h) == 'linked' and h.deps == {ME: [(TS, BY)]}


def test_a_blocker_that_is_a_pr_counts_as_its_open_issues():
    h = world(['blocked'], [f'Blocked by: {TS}#8']).add(TS, 6, 'CLOSED', kind='Issue')
    h.add(TS, 8, closes=[(TS, 7), (TS, 6)])
    assert link(h) == 'linked' and h.deps == {ME: [(TS, 7)]}


def test_the_link_of_a_pr_goes_on_the_issue_it_closes():
    h = world(['blocked'], [LINE], kind='PullRequest', closes=[(TS, 7)])
    assert link(h) == 'linked' and h.deps == {(TS, 7): [(TS, BY)]}
    h = world(['blocked'], [LINE], kind='PullRequest')
    assert link(h) == 'skip' and h.calls == []


def test_the_same_number_in_two_repos_does_not_collide():
    h = world(['blocked'], [f'Blocked by: {PTW}#{BY}']).add(PTW, BY, kind='Issue')
    h.add(PTW, N, labels=['blocked'], kind='Issue')
    assert link(h) == 'linked' and link(h, PTW) == 'skip'
    assert h.deps == {ME: [(PTW, BY)]}


# -- edge cases: failure, stale events, old state, concurrent callers ---------------------------------


def test_a_failed_link_is_an_error_and_the_sweep_makes_it():
    h = world(['blocked'], [LINE])
    h.fail.add(('gh', 'api', '-X', 'POST'))
    ex = deliver(h, label_event())
    assert len(ex.errors) == 1 and h.deps == {}
    assert 'the next pass tries again' in B.check(TS, N, gql=h.gql, sh=h.sh)['why']
    h.fail.clear()
    r = B.check(TS, N, gql=h.gql, sh=h.sh)
    assert r['state'] == 'held' and 'link made from the comment' in r['why'] and h.deps == {ME: [(TS, BY)]}


def test_a_link_that_did_not_stick_is_an_error():
    h = world(['blocked'], [LINE])
    h.link_drop = True
    assert len(deliver(h, label_event()).errors) == 1


def test_a_half_made_pass_is_finished():
    h = world(['blocked'], [f'{LINE}\nBlocked by: {TS}#7']).block(ME, (TS, BY))  # the second link failed
    assert link(h) == 'linked' and h.deps == {ME: [(TS, BY), (TS, 7)]}


def test_the_sweep_links_an_old_hold_that_had_no_event():
    h = world(['blocked'], [LINE])
    B.check(TS, N, gql=h.gql, sh=h.sh)
    B.check(TS, N, gql=h.gql, sh=h.sh)
    assert h.deps == {ME: [(TS, BY)]} and len(links(h)) == 1


@pytest.mark.parametrize('change', [
    lambda h: h.items[ME]['labels'].clear(),
    lambda h: h.items[ME].update(state='CLOSED'),
    lambda h: h.comment(TS, N, f'Blocked by: {TS}#7')])
def test_a_change_during_the_reads_makes_no_link(change):
    h = world(['blocked'], [LINE])
    h.before[(TS, BY)] = lambda: change(h)  # after the item was read, before the link
    assert link(h) == 'skip' and links(h) == []


def test_a_late_label_event_after_the_label_came_off_makes_nothing():
    h = world(comments=[LINE])
    assert deliver(h, label_event()).errors == [] and h.calls == []


def test_two_events_at_once_make_one_link():
    h = world(['blocked'], [LINE])
    ts = [threading.Thread(target=link, args=(h,)) for _ in range(4)]
    [t.start() for t in ts]
    [t.join(30) for t in ts]
    assert h.deps == {ME: [(TS, BY)]} and len(links(h)) == 1


# -- Codex on PR #1043: the whole decision is made again right before each link ------------------------

def at_read(h, k, change):
    """change(h) runs at the k-th read of a native-link list or an issue id (0 is the first)."""
    real, seen = h.sh, []

    def sh(argv):
        if '/dependencies/' in argv[-1] and argv[2] == '--paginate' or argv[3] == 'GET':
            if len(seen) == k:
                change(h)
            seen.append(argv)
        return real(argv)
    h.sh = sh
    return seen


CHANGES = {
    'another native link': lambda h: h.block(ME, (TS, 7)),
    'the blocker closed': lambda h: h.items[(TS, BY)].update(state='CLOSED'),
    'the label came off': lambda h: h.items[ME]['labels'].clear(),
    'the item closed': lambda h: h.items[ME].update(state='CLOSED'),
}


@pytest.mark.parametrize('k', [0, 1, 2])  # the plan's links, link()'s own read, the id
@pytest.mark.parametrize('what', CHANGES)
def test_a_change_before_the_link_makes_no_link(what, k):
    h = world(['blocked'], [LINE])
    seen = at_read(h, k, CHANGES[what])
    assert link(h) == 'skip' and links(h) == [] and len(seen) > k


@pytest.mark.parametrize('k', [0, 1, 2])
def test_a_newer_comment_before_the_link_adds_a_blocker_and_keeps_the_first(k):
    h = world(['blocked'], [LINE])
    at_read(h, k, lambda h: h.comment(TS, N, f'Blocked by: {TS}#7'))
    assert link(h) == 'linked' and (TS, BY) in h.deps[ME]
    link(h)  # the event of the newer comment
    assert sorted(h.deps[ME]) == sorted([(TS, 7), (TS, BY)])


def test_another_native_link_during_the_last_item_read_makes_no_link():
    h = world(['blocked'], [LINE])  # the case that Codex gave
    h.before[(TS, BY)] = lambda: h.before.update({ME: lambda: CHANGES['another native link'](h)})
    assert link(h) == 'skip' and h.deps == {ME: [(TS, 7)]}


@pytest.mark.parametrize('what', ['another native link', 'the label came off', 'the item closed'])
def test_a_change_between_two_links_stops_the_second(what):
    h = world(['blocked'], [f'{LINE}\nBlocked by: {TS}#8']).add(TS, 8, kind='Issue')
    real = h.sh

    def sh(argv):
        out = real(argv)
        if len(links(h)) == 1 and argv[3] == 'POST':
            CHANGES[what](h)
        return out
    h.sh = sh
    r = B.link_comment(TS, N, gql=h.gql, sh=h.sh)
    assert r['state'] == 'linked' and 'not needed any more' in r['why'] and len(links(h)) == 1


def test_a_native_link_on_another_issue_of_the_pr_counts_right_before_the_link():
    h = world(['blocked'], [LINE], kind='PullRequest', closes=[(TS, 7), (TS, 9)]).add(TS, 9, kind='Issue')
    h.add(TS, 5, kind='Issue')
    at_read(h, 3, lambda h: h.block((TS, 9), (TS, 5)))  # after the first plan: the id of the blocker
    assert link(h) == 'skip' and links(h) == []


# -- tangentswarm #1017: a card of a tracking-only board that is not opted in is left alone -------------

@pytest.mark.parametrize('track, labels, want', [
    (True, [], 'skip'), (True, ['swarm'], 'linked'), (False, [], 'linked')])
def test_only_an_opted_in_card_of_a_tracking_only_board_gets_the_link(monkeypatch, track, labels, want):
    use(monkeypatch, make_board(track))
    h = Hub().add(VID, 5, labels=['blocked', *labels], comments=[LINE], kind='Issue').add(TS, BY, kind='Issue')
    assert link(h, VID, 5) == want and len(links(h)) == (want == 'linked')
    assert deliver(h, label_event(VID, 5)).errors == []


@pytest.mark.parametrize('k', [0, 1, 2])
def test_an_opt_out_before_the_link_makes_no_link(monkeypatch, k):
    use(monkeypatch, make_board())
    h = Hub().add(VID, 5, labels=['blocked', 'swarm'], comments=[LINE], kind='Issue').add(TS, BY, kind='Issue')
    at_read(h, k, lambda h: h.items[(VID, 5)]['labels'].remove('swarm'))
    assert link(h, VID, 5) == 'skip' and links(h) == []


@pytest.mark.parametrize('closes, want', [([(VID, 5)], []), ([(VID, 5), (TS, 7)], [(TS, 7)]), ([(VID, 6)], [(VID, 6)])])
def test_an_issue_of_a_pr_that_is_not_opted_in_gets_no_link(monkeypatch, closes, want):
    use(monkeypatch, make_board())
    h = world(['blocked'], [LINE], kind='PullRequest', closes=closes)
    h.add(VID, 5, kind='Issue').add(VID, 6, labels=['swarm'], kind='Issue')
    link(h)
    assert sorted(h.deps) == want
