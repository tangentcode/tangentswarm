"""tangentswarm #245: the `blocked` label holds a merge until the named blocker closes.
Every GitHub call is a fake: no network."""
import json
import time

import pytest

from tangentswarm import blocked as B, board, p6merge, readymerge as R, webhook as W

PTW, TS = 'tangentcode/platform', 'tangentcode/tangentswarm'


class Hub:
    """A fake GitHub: items keyed by (repo, n) with state, labels and comments. gql answers
    ITEM_Q and SEARCH_Q; sh runs the gh calls of blocked.py on the items."""

    def __init__(self):
        self.items, self.calls, self.fail, self.before = {}, [], set(), {}
        self.cid, self.deps, self.reads, self.dep_fail = 0, {}, [], set()
        self.prs_fail, self.link_drop = set(), False
        self.page, self.pages = 0, []
        self.talk_page, self.tick, self.frozen = 0, 0, ''  # talk_page: the page size of the comments and label changes (0: one page)

    def add(self, repo, n, state='OPEN', labels=(), comments=(), kind='PullRequest', col=None, closes=()):
        self.items[(repo, n)] = {'state': state, 'labels': list(labels), 'comments': [], 'kind': kind,
                                 'col': col, 'closes': list(closes)}
        for body in comments:
            self.comment(repo, n, body)
        return self

    def block(self, item, *by):
        """Native "Blocked by" relationships (tangentswarm #431): item is blocked by each of by."""
        self.deps.setdefault(item, []).extend(by)
        return self

    def _dep_items(self, refs):
        return [{'number': n, 'state': 'open' if self.items.get((r, n), {}).get('state', 'OPEN') == 'OPEN'
                 else 'closed', 'repository_url': f'https://api.github.com/repos/{r}'} for r, n in refs]

    def deps_read(self, argv):
        self.reads.append(argv[-1])
        parts = argv[-1].split('/')
        repo, n, rel = f"{parts[1]}/{parts[2]}", int(parts[4]), parts[6]
        if (repo, n) in self.dep_fail:
            raise RuntimeError('deps boom')
        if rel == 'blocked_by':
            refs = self.deps.get((repo, n), [])
        else:
            refs = [i for i, by in self.deps.items() if (repo, n) in by]
        return json.dumps([self._dep_items(refs)])

    def comment(self, repo, n, body):
        self.cid += 1
        self.items[(repo, n)]['comments'].append({'id': f'C{self.cid}', 'body': body, 'createdAt': self.stamp()})

    def stamp(self):
        """A time that sorts after every one before it."""
        self.tick += 1
        return self.frozen or f'{self.tick:06}'

    def event(self, repo, n, kind, label=B.LABEL):
        self.items[(repo, n)].setdefault('events', []).append(
            {'__typename': f'{kind}Event', 'createdAt': self.stamp(), 'id': f'E{self.tick}', 'label': {'name': label}})

    def close(self, repo, n, state='CLOSED'):
        self.items[(repo, n)].update(state=state, closed=self.stamp())

    def _page(self, nodes, before=None):
        if not self.talk_page:
            return {'nodes': nodes}
        end = len(nodes) if before is None else int(before)
        start = max(0, end - self.talk_page)
        return {'nodes': nodes[start:end], 'pageInfo': {'hasPreviousPage': start > 0, 'startCursor': str(start)}}

    def node(self, repo, n, before=None, ons=True):
        it = self.items.get((repo, n))
        if it is None:
            return None
        b = board.for_repo(repo)
        cards = [{'id': f'I{n}', 'project': {'id': b.id},
                  'fieldValueByName': {'name': it['col'], 'updatedAt': it.get('since')}}] \
            if it['col'] and b else []
        return {'__typename': it['kind'], 'state': it['state'], 'headRefOid': 'h' * 40,
                'labels': {'nodes': [{'name': x} for x in it['labels']]},
                'closedAt': it.get('closed', 'z') if it['state'] != 'OPEN' else None,  # no time given: just now
                'comments': self._page(list(it['comments']), before),
                'timelineItems': self._page([{'createdAt': at, 'label': {'name': x}} for x, at in it.get('unlabeled', ())]
                                            + [e for e in it.get('events', ()) if ons or e['__typename'] != 'LabeledEvent'],
                                            before),
                'closingIssuesReferences': {'nodes': [
                    {'number': cn, 'repository': {'nameWithOwner': cr},
                     'state': self.items.get((cr, cn), {}).get('state', 'OPEN'),
                     'labels': {'nodes': [{'name': x} for x in self.items.get((cr, cn), {}).get('labels', ())]}}
                    for cr, cn in it['closes']]},
                'closedByPullRequestsReferences': {'nodes': [
                    {'number': pn, 'state': p['state'], 'repository': {'nameWithOwner': pr},
                     'projectItems': {'nodes': self._cards(pr, pn, p['col'])}}
                    for (pr, pn), p in self.items.items() if (repo, n) in p['closes']]},
                'projectItems': {'nodes': cards}}

    def _cards(self, repo, n, col):
        b = board.for_repo(repo)
        return [{'id': f'I{n}', 'project': {'id': b.id}, 'fieldValueByName': {'name': col}}] if col and b else []

    def gql(self, query, **v):
        q = query
        if 'closedByPullRequestsReferences(' in q and 'issueOrPullRequest(' not in q:  # tangentswarm #590: PRS_Q
            repo = f"{v['owner']}/{v['name']}"
            if (repo, v['n']) in self.prs_fail:
                raise RuntimeError('prs boom')
            it = self.items.get((repo, v['n']))
            if it is None or it['kind'] != 'Issue':
                return {'repository': {'issue': None}}
            return {'repository': {'issue': {'closedByPullRequestsReferences': {'nodes': [
                {'number': pn, 'state': p['state'], 'repository': {'nameWithOwner': pr}}
                for (pr, pn), p in self.items.items() if (repo, v['n']) in p['closes']]}}}}
        if 'organization(login' in q:  # tangentswarm #847: boards.ITEMS_Q, the open PRs of a board
            b = next(b for b in board.BOARDS if b.number == v['n'] and b.owner == v['org'])
            nodes = [{'id': f'I{n}', 'fieldValueByName': {'name': it['col']} if it['col'] else None,
                      'content': dict(self.node(r, n), number=n, repository={'nameWithOwner': r}, isDraft=True)}
                     for (r, n), it in self.items.items()
                     if it['state'] == 'OPEN' and it['kind'] == 'PullRequest' and board.for_repo(r)
                     and board.same_project(board.for_repo(r), b)]
            return {'organization': {'projectV2': {'items': {'nodes': nodes, 'pageInfo': {'hasNextPage': False}}}}}
        if 'search(' in q:
            self.search = v['search']
            nodes = [dict(self.node(r, n), number=n, repository={'nameWithOwner': r})
                     for (r, n), it in self.items.items()
                     if it['state'] == 'OPEN' and B.LABEL in it['labels'] and f"repo:{r}" in v['search']]
            if not self.page:
                return {'search': {'nodes': nodes}}
            at = int(v.get('after') or 0)  # pages of self.page items; the cursor is the offset
            self.pages.append(at)
            more = at + self.page < len(nodes)
            return {'search': {'nodes': nodes[at:at + self.page],
                               'pageInfo': {'hasNextPage': more, 'endCursor': str(at + self.page) if more else None}}}
        repo = f"{v['owner']}/{v['name']}"
        hook = self.before.pop((repo, v['n']), None)
        if hook:  # a change between two reads (interleaving tests)
            hook()
        return {'repository': {'issueOrPullRequest': self.node(
            repo, v['n'], before=v.get('before'), ons='LABELED_EVENT,' in q)}}

    def sh(self, argv):
        if argv[2] == '--paginate' and '/dependencies/' in argv[-1]:
            return self.deps_read(argv)  # a read: not a side effect
        if argv[3] == 'GET':  # the REST id of an issue: a read
            parts = argv[4].split('/')
            return str(self.rest_id(f"{parts[1]}/{parts[2]}", int(parts[4])))
        self.calls.append(argv)
        key = tuple(argv[:4])
        if key in self.fail:
            raise RuntimeError('boom')
        if argv[:3] == ['gh', 'label', 'create']:
            return ''
        path = argv[4]
        parts = path.split('/')
        repo, n = f"{parts[1]}/{parts[2]}", int(parts[4])
        it = self.items[(repo, n)]
        if argv[3] == 'POST' and parts[5] == 'dependencies':  # a native "Blocked by" link
            assert argv[5] == '-F' and parts[6] == 'blocked_by'
            by = next(k for k in self.items if self.rest_id(*k) == int(argv[6].split('=', 1)[1]))
            if not self.link_drop:
                self.block((repo, n), by)
        elif argv[3] == 'POST' and parts[5] == 'comments':
            self.comment(repo, n, argv[6][len('body='):])
        elif argv[3] == 'POST' and parts[5] == 'labels':
            if argv[6].split('=', 1)[1] not in it['labels']:
                self.event(repo, n, 'Labeled', argv[6].split('=', 1)[1])
            it['labels'].append(argv[6].split('=', 1)[1])
        elif argv[3] == 'DELETE':
            it['labels'].remove(parts[6])
            self.event(repo, n, 'Unlabeled', parts[6])
        return ''

    def rest_id(self, repo, n):
        return 100000 + list(self.items).index((repo, n))

    def bodies(self, repo, n):
        return [c['body'] for c in self.items[(repo, n)]['comments']]


class Waker:
    """The fake wake. With a Hub it also takes a PR out of Blocked, as the real one (next_step)."""

    def __init__(self, hub=None):
        self.calls, self.hub = [], hub

    def __call__(self, repo, n, blockers, head, key):
        self.calls.append((repo, n, tuple(blockers), key))
        it = self.hub.items[(repo, n)] if self.hub else {}
        if it.get('kind') == 'PullRequest' and it.get('col') == board.BLOCKED:
            it['col'] = board.IN_PROGRESS
        return 'woke the bot'


def held(blocker=f'{TS}#203', reason='CI gate'):
    return B.hold_body([B.parse_ref(blocker)], reason)


# -- parsing -----------------------------------------------------------------------------------

def test_blocked_by_lines_are_read_repo_qualified_without_repeats():
    body = "x\nBlocked by: tangentcode/tangentswarm#203\n- Blocked by: tangentcode/platform#5\nBlocked by: tangentcode/tangentswarm#203"
    assert B.blockers_in(body) == [(TS, 203), (PTW, 5)]
    assert B.blockers_in('blocked by #203') == []  # a bare number names no repo


def test_each_hold_comment_adds_blockers_and_a_later_lift_marks_it_lifted():
    c = [{'body': held(f'{TS}#1')}, {'body': held(f'{TS}#2')}]
    assert B.hold_state(c)[0] == [(TS, 1), (TS, 2)] and B.hold_state(c)[2] is False
    part = {'body': B.lift_body([(TS, 2)], {(TS, 2): 'MERGED'})}  # #1052: a lift that does not name #1
    assert B.hold_state(c + [part])[2] is False
    lift = {'body': B.lift_body([(TS, 1), (TS, 2)], {(TS, 1): 'CLOSED', (TS, 2): 'MERGED'})}
    assert B.hold_state(c + [lift])[2] is True
    assert B.hold_state(c + [lift, {'body': held(f'{TS}#3')}])[:3:2] == ([(TS, 3)], False)  # a new hold after a lift


def test_the_hold_comment_has_the_machine_line_and_the_reason_and_is_not_a_worker_status():
    body = held()
    assert 'Blocked by: tangentcode/tangentswarm#203' in body and 'Reason: CI gate' in body
    assert W.worker_status(body) is None and W.ours(body)  # never read as BLOCKED, never relayed


def test_the_label_description_points_to_the_comment_and_fits_github():
    assert 'Blocked by:' in B.DESCRIPTION and len(B.DESCRIPTION) <= 100


# -- hold --------------------------------------------------------------------------------------

def _hub748():
    """PR platform#748 closes issue platform#700; tangentswarm#203 is an open issue."""
    return Hub().add(PTW, 748, closes=[(PTW, 700)]).add(PTW, 700, kind='Issue').add(TS, 203, kind='Issue')


def _kinds(h):
    return [c[2] if c[1] == 'label' else f"{c[4].split('/')[4]}:{c[4].rsplit('/', 1)[-1]}" for c in h.calls]


def test_hold_links_and_labels_the_issue_then_posts_the_comment_then_the_label():
    """tangentswarm #590: the link and the issue label come before the PR's comment and label."""
    h = _hub748()
    note = B.hold(PTW, 748, [f'{TS}#203'], 'Merging first leaves PRs with manual-dispatch CI only.', gql=h.gql, sh=h.sh)
    assert 'held' in note
    assert _kinds(h) == ['create', '700:blocked_by', '700:labels', '748:comments', '748:labels']
    assert h.items[(PTW, 748)]['labels'] == ['blocked'] and h.items[(PTW, 700)]['labels'] == ['blocked']
    assert h.deps == {(PTW, 700): [(TS, 203)]}
    assert B.blockers_in(h.bodies(PTW, 748)[0]) == [(TS, 203)]
    assert B.label_findings(h.gql, repos=[PTW, TS], open_of=lambda r, n: B_open(h, r, n)) == []


def B_open(h, repo, n):
    from tangentswarm import blockers
    return blockers.fetch(repo, n, sh=h.sh)


def test_a_hold_on_an_issue_links_and_labels_that_issue():
    h = Hub().add(TS, 431, kind='Issue').add(TS, 203, kind='Issue')
    B.hold(TS, 431, [f'{TS}#203'], 'r', gql=h.gql, sh=h.sh)
    assert _kinds(h) == ['create', '431:blocked_by', '431:comments', '431:labels']
    assert h.deps == {(TS, 431): [(TS, 203)]} and h.items[(TS, 431)]['labels'] == ['blocked']


def test_a_blocker_that_is_a_pr_links_the_issue_it_closes():
    """The platform #920 case: the blocker was PR #932. The link names the issue that PR closes."""
    h = _hub748().add(PTW, 932, closes=[(PTW, 930)]).add(PTW, 930, kind='Issue')
    B.hold(PTW, 748, [f'{PTW}#932'], 'r', gql=h.gql, sh=h.sh)
    assert h.deps == {(PTW, 700): [(PTW, 930)]}
    assert B.blockers_in(h.bodies(PTW, 748)[0]) == [(PTW, 932)]


def test_an_existing_link_and_issue_label_are_not_made_twice():
    h = _hub748().block((PTW, 700), (TS, 203))
    h.items[(PTW, 700)]['labels'].append('blocked')
    B.hold(PTW, 748, [f'{TS}#203'], 'r', gql=h.gql, sh=h.sh)
    assert _kinds(h) == ['create', '748:comments', '748:labels'] and h.deps == {(PTW, 700): [(TS, 203)]}


@pytest.mark.parametrize('case', ['pr closes no issue', 'blocker pr closes no issue', 'blocker not readable',
                                  'blocker is the issue of the pr'])
def test_hold_refuses_a_hold_that_no_link_can_carry(case):
    h = _hub748().add(PTW, 932)
    if case == 'pr closes no issue':
        h.items[(PTW, 748)]['closes'] = []
    by = {'blocker pr closes no issue': f'{PTW}#932', 'blocker not readable': f'{TS}#999',
          'blocker is the issue of the pr': f'{PTW}#700'}.get(case, f'{TS}#203')
    with pytest.raises(B.HoldError):
        B.hold(PTW, 748, [by], 'r', gql=h.gql, sh=h.sh)
    assert h.calls == [] and h.deps == {}


# class 3: a link that did not stick, or a failed link call, records no hold: no label, no comment
@pytest.mark.parametrize('how', ['dropped', 'fails'])
def test_a_link_that_is_not_made_is_an_error_and_nothing_is_labeled(how):
    h = _hub748()
    if how == 'dropped':
        h.link_drop = True
    else:
        h.fail.add(('gh', 'api', '-X', 'POST'))
    with pytest.raises(B.HoldError if how == 'dropped' else RuntimeError):
        B.hold(PTW, 748, [f'{TS}#203'], 'r', gql=h.gql, sh=h.sh)
    assert h.items[(PTW, 748)]['labels'] == [] and h.items[(PTW, 700)]['labels'] == []
    assert h.bodies(PTW, 748) == []


# class 4: the same issue number in another repo gets no link and no label
def test_the_hold_links_the_issue_of_its_own_repo_only():
    h = _hub748().add(TS, 700, kind='Issue')
    B.hold(PTW, 748, [f'{TS}#203'], 'r', gql=h.gql, sh=h.sh)
    assert (TS, 700) not in h.deps and h.items[(TS, 700)]['labels'] == []


@pytest.mark.parametrize('by,reason', [([], 'x'), ([f'{TS}#1'], ' '), (['tangentswarm#1'], 'x'), ([f'{PTW}#748'], 'x')])
def test_hold_refuses_a_wrong_input_with_no_side_effect(by, reason):
    h = _hub748()
    with pytest.raises(B.HoldError):
        B.hold(PTW, 748, by, reason, gql=h.gql, sh=h.sh)
    assert h.calls == []


def test_a_label_that_did_not_stick_is_an_error_not_a_hold():
    h = _hub748()
    h.sh_real = h.sh
    h.sh = lambda argv: '' if argv[-1] == 'labels[]=blocked' and '/748/' in argv[4] else h.sh_real(argv)
    with pytest.raises(B.HoldError, match='label is not on it'):
        B.hold(PTW, 748, [f'{TS}#203'], 'r', gql=h.gql, sh=h.sh)


def test_an_issue_label_that_did_not_stick_leaves_the_pr_without_the_label():
    h = _hub748()
    h.sh_real = h.sh
    h.sh = lambda argv: '' if argv[-1] == 'labels[]=blocked' and '/700/' in argv[4] else h.sh_real(argv)
    with pytest.raises(B.HoldError, match='is not held'):
        B.hold(PTW, 748, [f'{TS}#203'], 'r', gql=h.gql, sh=h.sh)
    assert h.items[(PTW, 748)]['labels'] == [] and h.bodies(PTW, 748) == []


# -- check and lift ------------------------------------------------------------------------------

def test_an_open_blocker_keeps_the_hold_with_no_side_effect():
    h = Hub().add(TS, 203).add(PTW, 748, labels=['blocked'], comments=[held()])
    w = Waker()
    r = B.check(PTW, 748, gql=h.gql, sh=h.sh, wake=w)
    assert r['state'] == 'held' and h.calls == [] and w.calls == []


@pytest.mark.parametrize('state', ['MERGED', 'CLOSED'])
def test_a_closed_or_merged_blocker_lifts_the_hold_comment_label_wake(state):
    h = Hub().add(TS, 203, state=state).add(PTW, 748, labels=['blocked', 'x'], comments=[held()])
    w = Waker()
    r = B.check(PTW, 748, gql=h.gql, sh=h.sh, wake=w)
    assert r['state'] == 'lifted', r
    assert h.items[(PTW, 748)]['labels'] == ['x']
    assert 'Hold lifted' in h.bodies(PTW, 748)[-1] and f'is {state.lower()}' in h.bodies(PTW, 748)[-1]
    assert [c[:2] for c in w.calls] == [(PTW, 748)]


def test_every_blocker_must_close():
    two = B.hold_body([(TS, 203), (PTW, 9)], 'both')
    h = Hub().add(TS, 203, state='MERGED').add(PTW, 9).add(PTW, 748, labels=['blocked'], comments=[two])
    assert B.check(PTW, 748, gql=h.gql, sh=h.sh, wake=Waker())['state'] == 'held'


def test_an_unreadable_blocker_keeps_the_hold():
    h = Hub().add(PTW, 748, labels=['blocked'], comments=[held(f'{TS}#999')])
    r = B.check(PTW, 748, gql=h.gql, sh=h.sh, wake=Waker())
    assert r['state'] == 'held' and 'not readable' in r['why']


def test_a_label_with_no_blocked_by_comment_is_left_alone():
    h = Hub().add(PTW, 748, labels=['blocked'], comments=['held for reasons'])
    assert B.check(PTW, 748, gql=h.gql, sh=h.sh, wake=Waker())['state'] == 'held' and h.calls == []


def test_a_newer_hold_comment_adds_its_blocker():
    h = Hub().add(TS, 1, state='MERGED').add(TS, 2).add(PTW, 748, labels=['blocked'],
                                                         comments=[held(f'{TS}#1'), held(f'{TS}#2')])
    assert B.check(PTW, 748, gql=h.gql, sh=h.sh, wake=Waker())['state'] == 'held'


# class 4: the same number in two repos
def test_the_same_number_in_another_repo_is_not_the_blocker():
    h = Hub().add(TS, 5, state='MERGED').add(PTW, 5).add(PTW, 748, labels=['blocked'], comments=[held(f'{PTW}#5')])
    assert B.check(PTW, 748, gql=h.gql, sh=h.sh, wake=Waker())['state'] == 'held'
    assert B.sweep(gql=h.gql, sh=h.sh, repos=[PTW, TS], blocker=f'{TS}#5', wake=Waker()) == []


# class 3: a failed step records no success, and the next pass finishes it
def test_a_failed_label_removal_is_no_lift_and_the_next_pass_finishes_it_without_a_second_comment():
    h = Hub().add(TS, 203, state='MERGED').add(PTW, 748, labels=['blocked'], comments=[held()])
    h.fail.add(('gh', 'api', '-X', 'DELETE'))
    w = Waker()
    r = B.check(PTW, 748, gql=h.gql, sh=h.sh, wake=w)
    assert r['state'] == 'error' and w.calls == [] and h.items[(PTW, 748)]['labels'] == ['blocked']
    h.fail.clear()
    r = B.check(PTW, 748, gql=h.gql, sh=h.sh, wake=w)
    assert r['state'] == 'lifted' and h.items[(PTW, 748)]['labels'] == []
    assert sum('Hold lifted' in b for b in h.bodies(PTW, 748)) == 1 and len(w.calls) == 1


def test_a_failed_lift_comment_leaves_the_label_on():
    h = Hub().add(TS, 203, state='MERGED').add(PTW, 748, labels=['blocked'], comments=[held()])
    h.fail.add(('gh', 'api', '-X', 'POST'))
    with pytest.raises(RuntimeError):
        B.check(PTW, 748, gql=h.gql, sh=h.sh, wake=Waker())
    assert h.items[(PTW, 748)]['labels'] == ['blocked']


# class 1: the label changes between the read and the action
def test_a_label_taken_off_by_hand_before_the_delete_is_not_deleted_again():
    h = Hub().add(TS, 203, state='MERGED').add(PTW, 748, labels=['blocked'], comments=[held()])
    seen = []

    def gql(q, **v):
        if v.get('n') == 748 and 'search(' not in q:
            seen.append(1)
            if len(seen) == 2:  # after the first read, before the delete
                h.items[(PTW, 748)]['labels'].clear()
        return h.gql(q, **v)
    w = Waker()
    r = B.check(PTW, 748, gql=gql, sh=h.sh, wake=w)
    assert r['state'] == 'lifted' and not any(c[3] == 'DELETE' for c in h.calls if len(c) > 3)
    assert len(w.calls) == 1


# classes 2 and 5: the same close event twice (webhook and daemon)
def test_a_second_check_after_a_lift_does_nothing():
    h = Hub().add(TS, 203, state='MERGED').add(PTW, 748, labels=['blocked'], comments=[held()])
    w = Waker()
    B.check(PTW, 748, gql=h.gql, sh=h.sh, wake=w)
    n = len(h.calls)
    assert B.check(PTW, 748, gql=h.gql, sh=h.sh, wake=w)['state'] == 'no-hold'
    assert len(h.calls) == n and len(w.calls) == 1


def test_the_wake_is_sent_once_per_hold_and_falls_back_to_swarmbot(monkeypatch):
    from tangentswarm import alerts
    monkeypatch.setattr(alerts, 'owner_bot', lambda repo: {'name': 'MethBot', 'default': True})
    posts, falls = [], []
    note = B.wake_owner(TS, 7, [(TS, 1)], 'h', 'k1', post=lambda p: posts.append(p) or False,
                        fallback=lambda: falls.append(1) or 'woke swarmbot')
    assert note == 'woke swarmbot' and posts[0]['event'] == 'unblocked' and posts[0]['blockers'] == [f'{TS}#1']
    assert B.wake_owner(TS, 7, [(TS, 1)], 'h', 'k1', post=posts.append, fallback=falls.append) == 'the bot was woken before'
    assert len(posts) == 1 and falls == [1]
    assert B.wake_owner(TS, 7, [(TS, 1)], 'h', 'k2', post=lambda p: True) == 'woke MethBot'


def test_sweep_checks_only_the_swarm_repos_and_one_failure_does_not_stop_the_rest():
    h = Hub().add(TS, 203, state='MERGED')
    h.add(PTW, 1, labels=['blocked'], comments=[held()]).add(TS, 2, labels=['blocked'], comments=[held()])
    h.add('other/repo', 3, labels=['blocked'], comments=[held()])
    h.before[(PTW, 1)] = lambda: (_ for _ in ()).throw(RuntimeError('read failed'))
    rs = B.sweep(gql=h.gql, sh=h.sh, repos=[PTW, TS], wake=Waker())
    assert 'other/repo' not in h.search
    assert sorted((r['repo'], r['n'], r['state']) for r in rs) == [(PTW, 1, 'error'), (TS, 2, 'lifted')]


# -- the gates ----------------------------------------------------------------------------------

def _labels(*names):
    return {'nodes': [{'name': x} for x in names]}


def test_ready_merge_refuses_a_blocked_pr():
    S = 's' * 40
    R.note_staged(PTW, 7, S, board.READY)
    calls = []
    pr = {'number': 7, 'state': 'OPEN', 'isDraft': False, 'baseRefName': 'main', 'headRefOid': S,
          'headRefName': 'f', 'headRepository': {'nameWithOwner': PTW}, 'mergeable': 'MERGEABLE',
          'labels': _labels('Blocked')}

    class Ex:
        g = {}

        def card_direct(self, n, repo=None):
            return 'I7', board.READY
    m = R.ReadyMerge(PTW, 7, head=S, gql=lambda q, **v: {'repository': {'p': pr}}, sh=calls.append, ex=Ex(),
                     sleep=lambda s: None)
    res = m.run()
    assert res['state'] == 'refused' and 'blocked' in res['why'] and calls == []
    assert 'labels(' in R.FIELDS


def test_the_p6_merge_check_names_the_blocked_label():
    pr = {'state': 'OPEN', 'isDraft': False, 'baseRefName': 'main', 'headRefOid': 'x', 'labels': _labels('blocked')}
    assert any('blocked label' in w for w in p6merge.problems(pr, 'x'))
    assert 'labels(' in p6merge.FIELDS


def test_the_flow_leaves_a_blocked_pr_out_of_its_columns_like_a_parked_one(monkeypatch):
    from tangentswarm import flow, tick

    def p(n, own, labels=()):
        return dict(number=n, state='OPEN', parked=False, col=board.READY, own_labels=own, labels=list(labels))
    prs = {1: p(1, ['blocked']), 2: p(2, []), 3: p(3, [], ['blocked'])}  # 3: only its closing issue is labeled
    monkeypatch.setattr(tick, 'board_prs_open', lambda g, stale_ok=False: prs)
    f = flow.Flow.__new__(flow.Flow)
    f.g, f.stale_ok = {'gql': None}, False
    _, cols = f.columns()
    assert [q['number'] for q in cols[board.READY]] == [2, 3]


# -- the webhook and the daemon -----------------------------------------------------------------

@pytest.mark.parametrize('event,payload', [
    ('pull_request', {'action': 'closed', 'pull_request': {'number': 203, 'merged': True, 'base': {'ref': 'main'},
                                                           'head': {'sha': 'a' * 40, 'ref': 'b'}}}),
    ('pull_request', {'action': 'closed', 'pull_request': {'number': 203, 'merged': False, 'base': {'ref': 'main'}}}),
    ('issues', {'action': 'closed', 'issue': {'number': 203, 'state_reason': 'completed'}}),
])
def test_a_close_in_a_swarm_repo_pokes_the_sweep_and_keeps_the_actions(event, payload):
    assert B.poked_at() == 0.0
    plain = W.classify(event, dict(payload, repository={'full_name': TS}), poke=False)
    assert B.poked_at() == 0.0  # the Meth Lab replay never pokes
    acts = W.classify(event, dict(payload, repository={'full_name': TS}))
    assert B.poked_at() > 0 and [a.kind for a in acts] == [a.kind for a in plain]


def test_no_poke_for_a_non_swarm_repo_or_an_open_event():
    pr = {'number': 1, 'base': {'ref': 'main'}}
    W.classify('pull_request', {'action': 'closed', 'pull_request': pr, 'repository': {'full_name': 'x/y'}})
    W.classify('pull_request', {'action': 'opened', 'pull_request': pr, 'repository': {'full_name': TS}})
    assert B.poked_at() == 0.0


def test_the_daemon_sweeps_every_sweep_every_seconds():
    from tangentswarm import promoted
    pm = promoted.Promoter.__new__(promoted.Promoter)
    runs, t0 = [], time.time() - 10 * B.SWEEP_EVERY
    pm.retry_blocked(now=t0, sweep=lambda: runs.append(1) or [])
    pm.retry_blocked(now=t0 + B.SWEEP_EVERY - 1, sweep=lambda: runs.append(1) or [])
    pm.retry_blocked(now=t0 + B.SWEEP_EVERY, sweep=lambda: runs.append(1) or [])
    assert runs == [1, 1]
    B.poke()  # a close event: the sweep runs at once, before SWEEP_EVERY
    now = time.time()
    pm.retry_blocked(now=now, sweep=lambda: runs.append(1) or [])
    assert runs == [1, 1, 1]
    pm.retry_blocked(now=now + 1, sweep=lambda: runs.append(1) or [])
    assert runs == [1, 1, 1]  # one poke, one sweep


# -- Codex on PR #302: a new hold during the check, and a wake lost after the removal ------------

def test_a_new_hold_posted_while_the_blockers_are_read_is_not_lifted():
    h = Hub().add(TS, 203, state='MERGED').add(TS, 9).add(PTW, 748, labels=['blocked'], comments=[held()])
    h.before[(TS, 203)] = lambda: h.comment(PTW, 748, held(f'{TS}#9'))  # the blocker read
    w = Waker()
    r = B.check(PTW, 748, gql=h.gql, sh=h.sh, wake=w)
    assert r['state'] == 'held' and 'changed' in r['why']
    assert h.items[(PTW, 748)]['labels'] == ['blocked'] and w.calls == [] and h.calls == []
    assert not list(B.wake_dir().glob('*.json')) if B.wake_dir().is_dir() else True


def test_a_new_hold_just_before_the_removal_gets_its_label_back_and_no_wake():
    h = Hub().add(TS, 203, state='MERGED').add(TS, 9).add(PTW, 748, labels=['blocked'], comments=[held()])
    real = h.sh

    def sh(argv):
        out = real(argv)
        if argv[3] == 'DELETE':
            h.comment(PTW, 748, held(f'{TS}#9'))  # posted after our read, before the label went
        return out
    w = Waker()
    r = B.check(PTW, 748, gql=h.gql, sh=sh, wake=w)
    assert r['state'] == 'held' and h.items[(PTW, 748)]['labels'] == ['blocked'] and w.calls == []
    assert B.check(PTW, 748, gql=h.gql, sh=h.sh, wake=w)['state'] == 'held'  # #9 is open
    assert B.retry_wakes(gql=h.gql, wake=w) == [] and w.calls == []


def test_hold_takes_the_same_lock_as_check(monkeypatch):
    import contextlib
    from tangentswarm import alerts
    keys = []
    real = alerts.once_lock

    @contextlib.contextmanager
    def lock(key):
        keys.append(key)
        with real(key):
            yield
    monkeypatch.setattr(alerts, 'once_lock', lock)
    h = Hub().add(TS, 203, kind='Issue', state='CLOSED').add(PTW, 748, closes=[(PTW, 700)]).add(PTW, 700, kind='Issue')
    B.hold(PTW, 748, [f'{TS}#203'], 'r', gql=h.gql, sh=h.sh)
    B.check(PTW, 748, gql=h.gql, sh=h.sh, wake=Waker())
    assert keys[0] == f'blocked-check:{PTW}#748' and keys.count(keys[0]) == 2


@pytest.mark.parametrize('fail', ['wake', 'read'])
def test_a_failure_after_the_label_removal_keeps_the_wake_and_the_next_sweep_sends_it_once(fail):
    h = Hub().add(TS, 203, state='MERGED').add(PTW, 748, labels=['blocked'], comments=[held()])
    w = Waker()
    if fail == 'wake':
        def bad(*a):
            raise RuntimeError('POST failed')
        with pytest.raises(RuntimeError):
            B.check(PTW, 748, gql=h.gql, sh=h.sh, wake=bad)
    else:
        real = h.sh

        def sh(argv):
            out = real(argv)
            if argv[3] == 'DELETE':
                h.before[(PTW, 748)] = lambda: (_ for _ in ()).throw(RuntimeError('graphql 502'))
            return out
        with pytest.raises(RuntimeError):
            B.check(PTW, 748, gql=h.gql, sh=sh, wake=w)
    assert h.items[(PTW, 748)]['labels'] == [] and len(list(B.wake_dir().glob('*.json'))) == 1
    assert B.check(PTW, 748, gql=h.gql, sh=h.sh, wake=w)['state'] == 'no-hold'
    B.sweep(gql=h.gql, sh=h.sh, repos=[PTW, TS], wake=w)  # no labeled item: the kept wake goes
    B.sweep(gql=h.gql, sh=h.sh, repos=[PTW, TS], wake=w)
    assert [c[:2] for c in w.calls] == [(PTW, 748)] and not list(B.wake_dir().glob('*.json'))


def test_a_kept_wake_of_a_closed_item_is_dropped():
    h = Hub().add(PTW, 748, state='CLOSED')
    B.keep_wake(PTW, 748, [(TS, 203)], 'h', 'blocked-lift:x#1:C1')
    w = Waker()
    assert 'dropped' in B.retry_wakes(gql=h.gql, wake=w)[0] and w.calls == []


@pytest.mark.parametrize('case', ['send', 'closed', 'new-hold'])
def test_a_dry_sweep_neither_sends_nor_drops_a_kept_wake(case):
    """Codex on PR #302: every path of retry_wakes only reports in a dry run."""
    h = Hub().add(TS, 9)
    h.add(PTW, 748, state='CLOSED' if case == 'closed' else 'OPEN', comments=[held()])
    old = h.items[(PTW, 748)]['comments'][0]['id']
    if case == 'new-hold':
        h.comment(PTW, 748, held(f'{TS}#9'))
        h.items[(PTW, 748)]['labels'].append('blocked')
    B.keep_wake(PTW, 748, [(TS, 203)], 'h', f'blocked-lift:{PTW}#748:{old}')
    w = Waker()
    rs = B.sweep(gql=h.gql, sh=h.sh, repos=[PTW, TS], wake=w, dry=True, out=lambda line: None)
    notes = B.retry_wakes(gql=h.gql, wake=w, dry=True)
    assert w.calls == [] and h.calls == [] and len(list(B.wake_dir().glob('*.json'))) == 1
    assert 'would be' in notes[0] and all(r['state'] != 'lifted' or 'would' in r['why'] for r in rs)
    B.retry_wakes(gql=h.gql, wake=w)  # the real run still acts
    assert len(w.calls) == (1 if case == 'send' else 0) and not list(B.wake_dir().glob('*.json'))


def test_a_kept_wake_is_not_sent_while_a_new_hold_has_its_comment_but_not_yet_its_label():
    """Codex on PR #302: hold() posts the comment, then the label. A retry in between must not
    send the old hold's wake: the latest hold is a new one."""
    h = Hub().add(TS, 9).add(PTW, 748, comments=[held()])
    old = h.items[(PTW, 748)]['comments'][0]['id']
    key = f'blocked-lift:{PTW}#748:{old}'
    B.keep_wake(PTW, 748, [(TS, 203)], 'h', key)
    h.comment(PTW, 748, held(f'{TS}#9'))  # the new hold's comment; its label is not on yet
    w = Waker()
    notes = B.retry_wakes(gql=h.gql, wake=w)
    assert w.calls == [] and 'new hold' in notes[0] and not list(B.wake_dir().glob('*.json'))


def test_a_kept_wake_waits_for_the_items_lock(monkeypatch):
    import contextlib
    from tangentswarm import alerts
    keys = []
    real = alerts.once_lock

    @contextlib.contextmanager
    def lock(key):
        keys.append(key)
        with real(key):
            yield
    monkeypatch.setattr(alerts, 'once_lock', lock)
    h = Hub().add(PTW, 748, comments=[held()])
    old = h.items[(PTW, 748)]['comments'][0]['id']
    B.keep_wake(PTW, 748, [(TS, 203)], 'h', f'blocked-lift:{PTW}#748:{old}')
    w = Waker()
    B.retry_wakes(gql=h.gql, wake=w)
    assert keys[0] == f'blocked-check:{PTW}#748' and len(w.calls) == 1  # same hold, no label: sent


# -- tangentswarm #431: native "Blocked by" relationships, the targeted recheck, the next step ----

def test_a_native_blocker_holds_a_labeled_item_with_no_hold_comment():
    h = Hub().add(TS, 203).add(TS, 431, kind='Issue', labels=['blocked'], col=board.BACKLOG).block((TS, 431), (TS, 203))
    w = Waker()
    r = B.check(TS, 431, gql=h.gql, sh=h.sh, wake=w)
    assert r['state'] == 'held' and f'{TS}#203' in r['why'] and h.calls == [] and w.calls == []
    assert f'repos/{TS}/issues/431/dependencies/blocked_by' in h.reads


def test_a_closed_native_blocker_lifts_the_hold_with_one_comment():
    h = Hub().add(TS, 203, state='CLOSED').add(TS, 431, kind='Issue', labels=['blocked'], col=board.BACKLOG)
    h.block((TS, 431), (TS, 203))
    w = Waker()
    r = B.check(TS, 431, gql=h.gql, sh=h.sh, wake=w)
    assert r['state'] == 'lifted' and h.items[(TS, 431)]['labels'] == []
    assert sum(B.LIFT_MARK in b for b in h.bodies(TS, 431)) == 1 and len(w.calls) == 1
    B.check(TS, 431, gql=h.gql, sh=h.sh, wake=w)  # a duplicate event: nothing more
    assert sum(B.LIFT_MARK in b for b in h.bodies(TS, 431)) == 1 and len(w.calls) == 1


def test_a_native_blocker_of_the_issue_a_pr_closes_holds_the_pr():
    h = Hub().add(TS, 203).add(TS, 431, kind='Issue').add(TS, 436, labels=['blocked'], closes=[(TS, 431)])
    h.block((TS, 431), (TS, 203))
    r = B.check(TS, 436, gql=h.gql, sh=h.sh, wake=Waker())
    assert r['state'] == 'held' and f'{TS}#203' in r['why'] and h.calls == []
    h.items[(TS, 203)]['state'] = 'CLOSED'
    assert B.check(TS, 436, gql=h.gql, sh=h.sh, wake=Waker())['state'] == 'lifted'


def test_an_open_native_blocker_holds_even_when_the_comment_blocker_merged():
    h = Hub().add(TS, 203, state='MERGED').add(TS, 9).add(PTW, 748, labels=['blocked'], comments=[held()])
    h.block((PTW, 748), (TS, 9))
    r = B.check(PTW, 748, gql=h.gql, sh=h.sh, wake=Waker())
    assert r['state'] == 'held' and f'{TS}#9' in r['why'] and h.calls == []


def test_an_unreadable_native_relationship_is_an_error_and_no_lift():
    h = Hub().add(TS, 203, state='MERGED').add(PTW, 748, labels=['blocked'], comments=[held()])
    h.dep_fail.add((PTW, 748))
    w = Waker()
    r = B.check(PTW, 748, gql=h.gql, sh=h.sh, wake=w)
    assert r['state'] == 'error' and h.calls == [] and w.calls == [] and h.items[(PTW, 748)]['labels'] == ['blocked']


# class 1: a native blocker added between the first read and the lift
def test_a_native_blocker_added_during_the_check_holds_it():
    h = Hub().add(TS, 203, state='MERGED').add(TS, 9).add(PTW, 748, labels=['blocked'], comments=[held()])
    h.before[(TS, 203)] = lambda: h.block((PTW, 748), (TS, 9))  # after the first native read
    w = Waker()
    r = B.check(PTW, 748, gql=h.gql, sh=h.sh, wake=w)
    assert r['state'] == 'held' and h.calls == [] and w.calls == []


# class 4: the same number in two repos
def test_a_native_blocker_in_another_repo_is_not_the_same_number_here():
    h = Hub().add(TS, 203, state='CLOSED').add(PTW, 203).add(TS, 431, kind='Issue', labels=['blocked'])
    h.block((TS, 431), (PTW, 203))
    r = B.check(TS, 431, gql=h.gql, sh=h.sh, wake=Waker())
    assert r['state'] == 'held' and f'{PTW}#203' in r['why']


def test_recheck_checks_only_what_the_closed_item_blocks():
    h = (Hub().add(TS, 203, state='MERGED').add(TS, 9)
         .add(TS, 431, kind='Issue', labels=['blocked'], col=board.BLOCKED)
         .add(TS, 432, kind='Issue', labels=['blocked'])
         .add(TS, 500, kind='Issue', labels=['blocked']).add(TS, 501, state='CLOSED'))
    h.block((TS, 431), (TS, 203)).block((TS, 432), (TS, 203), (TS, 9)).block((TS, 500), (TS, 501))
    rs = B.recheck([f'{TS}#203'], gql=h.gql, sh=h.sh, wake=Waker())
    assert [(r['n'], r['state']) for r in rs] == [(431, 'lifted'), (432, 'held')]
    assert h.items[(TS, 500)]['labels'] == ['blocked']  # not blocked by #203: left to the sweep


def test_recheck_of_a_merged_pr_follows_the_issues_it_closes():
    h = (Hub().add(TS, 436, state='MERGED', closes=[(TS, 431)]).add(TS, 431, kind='Issue', state='CLOSED')
         .add(TS, 440, kind='Issue', labels=['blocked'], col=board.BACKLOG))
    h.block((TS, 440), (TS, 431))
    rs = B.recheck([f'{TS}#436'], gql=h.gql, sh=h.sh, wake=Waker())
    assert [(r['n'], r['state']) for r in rs] == [(440, 'lifted')]


def test_recheck_drops_the_cached_blocker_read_of_an_unlabeled_target(tmp_path, monkeypatch):
    from tangentswarm import blockers
    monkeypatch.setenv('SWARM_BLOCKED_BY_CACHE', str(tmp_path / 'bb.json'))
    h = Hub().add(TS, 203, state='CLOSED').add(TS, 440, kind='Issue').block((TS, 440), (TS, 203))
    blockers.open_blockers(TS, 440, sh=lambda a: '[]', max_age=0)
    blockers.open_blockers(PTW, 440, sh=lambda a: '[]', max_age=0)
    rs = B.recheck([f'{TS}#203'], gql=h.gql, sh=h.sh, wake=Waker())
    assert [(r['n'], r['state']) for r in rs] == [(440, 'no-hold')]
    cached = json.loads((tmp_path / 'bb.json').read_text())
    assert f'{TS}#440' not in cached and f'{PTW}#440' in cached  # class 4: only that repo's entry


# class 3: a failed reverse read records no success and queues a full sweep
def test_a_failed_reverse_read_queues_a_full_sweep():
    h = Hub().add(TS, 203, state='CLOSED')
    h.dep_fail.add((TS, 203))
    out = []
    assert B.recheck([f'{TS}#203'], gql=h.gql, sh=h.sh, wake=Waker(), out=out.append) == []
    assert B.take_pokes() == [B.ALL] and 'full sweep' in out[0]


# classes 4 and 5: the webhook queues the closed item by repo, once
def test_the_webhook_queues_the_closed_item_by_repo_and_once():
    pr = {'action': 'closed', 'pull_request': {'number': 203, 'merged': True, 'base': {'ref': 'main'},
                                               'head': {'sha': 'a' * 40, 'ref': 'b'}}}
    W.classify('pull_request', dict(pr, repository={'full_name': TS}))
    W.classify('pull_request', dict(pr, repository={'full_name': TS}))  # a duplicate delivery
    W.classify('issues', {'action': 'closed', 'issue': {'number': 203}, 'repository': {'full_name': PTW}})
    assert B.take_pokes() == [f'{TS}#203', f'{PTW}#203']
    assert B.take_pokes() == []


# class 2: two writers of the poke queue keep every item
def test_two_pokers_keep_both_items():
    import threading
    ts = [threading.Thread(target=B.poke, args=(f'{TS}#{n}',)) for n in range(20)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert sorted(B.take_pokes()) == sorted(f'{TS}#{n}' for n in range(20))


def test_the_daemon_rechecks_a_poked_item_and_sweeps_only_on_time_or_a_bare_poke():
    from tangentswarm import promoted
    pm = promoted.Promoter.__new__(promoted.Promoter)
    swept, rechecked = [], []
    sweep = lambda: swept.append(1) or []  # noqa: E731
    recheck = lambda items, out=None: rechecked.append(list(items)) or []  # noqa: E731
    now = time.time()
    pm.retry_blocked(now=now, sweep=sweep, recheck=recheck)  # the first pass: the full sweep
    B.poke(f'{TS}#203')
    pm.retry_blocked(now=now + 1, sweep=sweep, recheck=recheck)
    assert swept == [1] and rechecked == [[f'{TS}#203']]
    pm.retry_blocked(now=now + 2, sweep=sweep, recheck=recheck)
    assert swept == [1] and rechecked == [[f'{TS}#203']]  # one poke, one recheck
    B.poke()
    pm.retry_blocked(now=now + 3, sweep=sweep, recheck=recheck)
    assert swept == [1, 1]


def test_a_recheck_that_crashes_queues_a_full_sweep_for_the_next_pass():
    from tangentswarm import promoted
    pm = promoted.Promoter.__new__(promoted.Promoter)
    swept = []
    now = time.time()
    pm.retry_blocked(now=now, sweep=lambda: swept.append(1) or [])
    B.poke(f'{TS}#203')

    def boom(items, out=None):
        raise RuntimeError('boom')
    pm.retry_blocked(now=now + 1, sweep=lambda: swept.append(1) or [], recheck=boom)
    pm.retry_blocked(now=now + 2, sweep=lambda: swept.append(1) or [], recheck=boom)
    assert swept == [1, 1]


# the next step after a lift
class Mover:
    def __init__(self, fail=0):
        self.calls, self.fail = [], fail

    def __call__(self, repo, n, kind, card, to, frm):
        if self.fail:
            self.fail -= 1
            raise RuntimeError('move boom')
        self.calls.append((repo, n, kind, to, frm))


def _step(h, repo, n, mover, owner):
    return B.next_step(repo, n, [(TS, 203)], None, f'k:{repo}#{n}', gql=h.gql, move=mover, owner=owner, sh=h.sh)


# class 1: the column is read right before the move
def test_the_next_step_reads_the_column_fresh():
    h = Hub().add(TS, 431, kind='Issue', col=board.BLOCKED)
    h.before[(TS, 431)] = lambda: h.items[(TS, 431)].update(col=board.BACKLOG)  # a person moved it
    m, o = Mover(), Waker()
    note = _step(h, TS, 431, m, o)
    assert m.calls == [] and o.calls == [] and 'stays in Backlog' in note


# class 3: a failed move keeps the wake, and the next sweep moves the card once
def test_a_failed_move_after_the_lift_is_kept_and_the_next_sweep_moves_it(monkeypatch):
    h = Hub().add(TS, 203, state='CLOSED').add(TS, 431, kind='Issue', labels=['blocked'], col=board.BLOCKED)
    h.block((TS, 431), (TS, 203))
    m = Mover(fail=1)

    def move(*a):
        m(*a)
        h.items[(TS, 431)]['col'] = board.BACKLOG
    monkeypatch.setattr(B, '_move', move)
    with pytest.raises(RuntimeError):
        B.check(TS, 431, gql=h.gql, sh=h.sh)
    assert h.items[(TS, 431)]['labels'] == [] and list(B.wake_dir().glob('*.json'))
    B.sweep(gql=h.gql, sh=h.sh, repos=[TS])
    B.sweep(gql=h.gql, sh=h.sh, repos=[TS])
    assert m.calls == [(TS, 431, 'issue', board.BACKLOG, board.BLOCKED)]
    assert not list(B.wake_dir().glob('*.json'))


# -- tangentswarm #623: a lifted issue that an open PR already closes goes to Active ------------

@pytest.mark.parametrize('repo', [PTW, TS])
def test_the_lift_of_an_issue_with_a_flow_pr_moves_it_to_active(monkeypatch, repo):
    """platform #974: held in Blocked by tangentswarm #621, its PR #125 in Auto Review. The lift
    moved it to Backlog, and it sat there. It must go to Active."""
    h = (Hub().add(TS, 621, state='CLOSED').add(repo, 974, kind='Issue', labels=['blocked'], col=board.BLOCKED)
         .add(repo, 125, col=board.AUTO_REVIEW, closes=[(repo, 974)]).block((repo, 974), (TS, 621)))
    m = Mover()
    monkeypatch.setattr(B, '_move', m)
    monkeypatch.setattr(B, 'wake_owner', lambda *a, **k: pytest.fail('a PR step for an issue'))
    r = B.check(repo, 974, gql=h.gql, sh=h.sh)
    assert r['state'] == 'lifted', r
    assert m.calls == [(repo, 974, 'issue', board.ACTIVE, board.BLOCKED)]
    assert f'{repo}#125' in r['why']


# Codex on PR #624: a work2 issue stays in its side lane after the lift, even with a flow PR
def test_the_lift_of_a_work2_issue_with_a_flow_pr_does_not_make_it_active(monkeypatch):
    h = (Hub().add(TS, 621, state='CLOSED')
         .add(PTW, 974, kind='Issue', labels=['blocked', 'work2'], col=board.BLOCKED)
         .add(PTW, 125, col=board.AUTO_REVIEW, closes=[(PTW, 974)]).block((PTW, 974), (TS, 621)))
    m = Mover()
    monkeypatch.setattr(B, '_move', m)
    assert B.check(PTW, 974, gql=h.gql, sh=h.sh)['state'] == 'lifted'
    assert m.calls == [(PTW, 974, 'issue', board.BACKLOG, board.BLOCKED)]


# class 1: a new hold (the label back on) between the lift and the step: no move to Active
def test_a_new_hold_before_the_next_step_keeps_the_issue_out_of_active():
    h = (Hub().add(PTW, 974, kind='Issue', col=board.BACKLOG)
         .add(PTW, 125, col=board.AUTO_REVIEW, closes=[(PTW, 974)]))
    h.before[(PTW, 974)] = lambda: h.items[(PTW, 974)]['labels'].append('blocked')
    m, o = Mover(), Waker()
    with pytest.raises(B.HeldAgain):  # tangentswarm #1052
        _step(h, PTW, 974, m, o)
    assert m.calls == [] and o.calls == []


# class 1: the PR column is read fresh at the next step, not from the read of the lift
def test_a_pr_that_left_the_flow_before_the_next_step_sends_the_issue_to_backlog(monkeypatch):
    h = (Hub().add(TS, 621, state='CLOSED').add(PTW, 974, kind='Issue', labels=['blocked'], col=board.BLOCKED)
         .add(PTW, 125, col=board.AUTO_REVIEW, closes=[(PTW, 974)]).block((PTW, 974), (TS, 621)))
    m = Mover()
    monkeypatch.setattr(B, '_move', m)
    real = B.send_wake

    def wake(*a, **k):  # after the label is off, before next_step reads the item: the PR is closed
        h.items[(PTW, 125)]['state'] = 'CLOSED'
        return real(*a, **k)
    monkeypatch.setattr(B, 'send_wake', wake)
    B.check(PTW, 974, gql=h.gql, sh=h.sh)
    assert m.calls == [(PTW, 974, 'issue', board.BACKLOG, board.BLOCKED)]


# class 3: a failed move to Active keeps the wake, and the next sweep moves the card once
def test_a_failed_move_to_active_is_tried_again_once(monkeypatch):
    h = (Hub().add(TS, 621, state='CLOSED').add(PTW, 974, kind='Issue', labels=['blocked'], col=board.BLOCKED)
         .add(PTW, 125, col=board.AUTO_REVIEW, closes=[(PTW, 974)]).block((PTW, 974), (TS, 621)))
    m = Mover(fail=1)

    def move(*a):
        m(*a)
        h.items[(PTW, 974)]['col'] = board.ACTIVE
    monkeypatch.setattr(B, '_move', move)
    with pytest.raises(RuntimeError):
        B.check(PTW, 974, gql=h.gql, sh=h.sh)
    assert h.items[(PTW, 974)]['col'] == board.BLOCKED and list(B.wake_dir().glob('*.json'))
    B.sweep(gql=h.gql, sh=h.sh, repos=[PTW])
    B.sweep(gql=h.gql, sh=h.sh, repos=[PTW])
    assert m.calls == [(PTW, 974, 'issue', board.ACTIVE, board.BLOCKED)]
    assert not list(B.wake_dir().glob('*.json'))


# class 4: a PR that closes the same number in another repo does not make this issue Active
def test_a_pr_that_closes_the_same_number_in_another_repo_does_not_count(monkeypatch):
    h = (Hub().add(TS, 621, state='CLOSED').add(PTW, 431, kind='Issue', labels=['blocked'], col=board.BLOCKED)
         .add(TS, 431, kind='Issue', col=board.ACTIVE)
         .add(TS, 432, col=board.AUTO_REVIEW, closes=[(TS, 431)]).block((PTW, 431), (TS, 621)))
    m = Mover()
    monkeypatch.setattr(B, '_move', m)
    B.check(PTW, 431, gql=h.gql, sh=h.sh)
    assert m.calls == [(PTW, 431, 'issue', board.BACKLOG, board.BLOCKED)]


# -- Codex on PR #436: the native blockers are part of the hold at every lift step ----------------

def _delete_fails_once(h):
    real, left = h.sh, [1]

    def sh(argv):
        if argv[3:4] == ['DELETE'] and left[0]:
            left[0] -= 1
            h.calls.append(argv)
            raise RuntimeError('502')
        return real(argv)
    return sh


# finding 1: a retry whose lift comment is already posted still rechecks the native blockers
def test_a_native_blocker_added_on_a_retry_after_the_lift_comment_holds_it():
    h = Hub().add(TS, 203, state='MERGED').add(TS, 9).add(PTW, 748, labels=['blocked'], comments=[held()])
    w = Waker()
    assert B.check(PTW, 748, gql=h.gql, sh=_delete_fails_once(h), wake=w)['state'] == 'error'
    assert sum(B.LIFT_MARK in b for b in h.bodies(PTW, 748)) == 1
    h.before[(TS, 203)] = lambda: h.block((PTW, 748), (TS, 9))  # while the comment blocker is read
    r = B.check(PTW, 748, gql=h.gql, sh=h.sh, wake=w)
    assert r['state'] == 'held' and h.items[(PTW, 748)]['labels'] == ['blocked'] and w.calls == []


# neighbor: a native blocker added just after the label removal puts the label back
def test_a_native_blocker_added_right_after_the_removal_puts_the_label_back():
    h = Hub().add(TS, 203, state='CLOSED').add(TS, 9).add(TS, 431, kind='Issue', labels=['blocked'])
    h.block((TS, 431), (TS, 203))
    real = h.sh

    def sh(argv):
        out = real(argv)
        if argv[3:4] == ['DELETE']:
            h.block((TS, 431), (TS, 9))
        return out
    w = Waker()
    r = B.check(TS, 431, gql=h.gql, sh=sh, wake=w)
    assert r['state'] == 'held' and h.items[(TS, 431)]['labels'] == ['blocked'] and w.calls == []
    assert not list(B.wake_dir().glob('*.json'))


# finding 2: a native-only hold posts its lift comment once, however many retries
@pytest.mark.parametrize('fails', [1, 3])
def test_a_native_only_lift_comment_is_posted_once_across_retries(fails):
    h = Hub().add(TS, 203, state='CLOSED').add(TS, 431, kind='Issue', labels=['blocked'])
    h.block((TS, 431), (TS, 203))
    w = Waker()
    for _ in range(fails):
        assert B.check(TS, 431, gql=h.gql, sh=_delete_fails_once(h), wake=w)['state'] == 'error'
    assert B.check(TS, 431, gql=h.gql, sh=h.sh, wake=w)['state'] == 'lifted'
    assert sum(B.LIFT_MARK in b for b in h.bodies(TS, 431)) == 1 and len(w.calls) == 1


# neighbor: a later native-only hold by another blocker gets its own lift comment and wake
def test_a_later_native_hold_by_another_blocker_gets_its_own_lift():
    h = Hub().add(TS, 203, state='CLOSED').add(TS, 9).add(TS, 431, kind='Issue', labels=['blocked'])
    h.block((TS, 431), (TS, 203))
    w = Waker()
    assert B.check(TS, 431, gql=h.gql, sh=h.sh, wake=w)['state'] == 'lifted'
    h.block((TS, 431), (TS, 9))
    h.items[(TS, 431)]['labels'].append('blocked')
    assert B.check(TS, 431, gql=h.gql, sh=h.sh, wake=w)['state'] == 'held'
    h.items[(TS, 9)]['state'] = 'CLOSED'
    assert B.check(TS, 431, gql=h.gql, sh=h.sh, wake=w)['state'] == 'lifted'
    assert sum(B.LIFT_MARK in b for b in h.bodies(TS, 431)) == 2 and len({c[3] for c in w.calls}) == 2


# -- tangentswarm #590: the label follows the native links -----------------------------------------

def _opens(h):
    return lambda repo, n: B_open(h, repo, n)


def test_a_closed_blocker_clears_the_label_of_the_issue_and_of_its_pr():
    """Rule 3: issue #203 closes; issue #700 has no other open link, so it and its PR #748 lose
    the label in the same recheck (no wait for the sweep)."""
    h = (Hub().add(PTW, 203, kind='Issue', state='CLOSED')
         .add(PTW, 700, kind='Issue', labels=['blocked'], col=board.ACTIVE)
         .add(PTW, 748, labels=['blocked'], closes=[(PTW, 700)], col=board.READY))
    h.block((PTW, 700), (PTW, 203))
    w = Waker()
    rs = B.recheck([f'{PTW}#203'], gql=h.gql, sh=h.sh, wake=w)
    assert [(r['n'], r['state']) for r in rs] == [(700, 'lifted'), (748, 'lifted')]
    assert h.items[(PTW, 700)]['labels'] == [] and h.items[(PTW, 748)]['labels'] == []
    assert [c[1] for c in w.calls] == [700, 748]


def test_another_open_blocker_keeps_the_label_on_the_issue_and_on_its_pr():
    h = (Hub().add(PTW, 203, kind='Issue', state='CLOSED').add(PTW, 204, kind='Issue')
         .add(PTW, 700, kind='Issue', labels=['blocked']).add(PTW, 748, labels=['blocked'], closes=[(PTW, 700)]))
    h.block((PTW, 700), (PTW, 203), (PTW, 204))
    w = Waker()
    rs = B.recheck([f'{PTW}#203'], gql=h.gql, sh=h.sh, wake=w)
    assert [(r['n'], r['state']) for r in rs] == [(700, 'held'), (748, 'held')]
    assert h.items[(PTW, 700)]['labels'] == ['blocked'] and h.items[(PTW, 748)]['labels'] == ['blocked']
    assert w.calls == [] and not any(c[3] == 'DELETE' for c in h.calls)
    h.items[(PTW, 204)]['state'] = 'CLOSED'  # the last blocker closes: now both are cleared
    rs = B.recheck([f'{PTW}#204'], gql=h.gql, sh=h.sh, wake=w)
    assert [(r['n'], r['state']) for r in rs] == [(700, 'lifted'), (748, 'lifted')]


# class 5: the close event delivered twice clears once: one lift comment, one wake per item
def test_a_second_delivery_of_the_close_does_nothing_more():
    h = (Hub().add(PTW, 203, kind='Issue', state='CLOSED').add(PTW, 700, kind='Issue', labels=['blocked'])
         .add(PTW, 748, labels=['blocked'], closes=[(PTW, 700)]))
    h.block((PTW, 700), (PTW, 203))
    w = Waker()
    B.recheck([f'{PTW}#203'], gql=h.gql, sh=h.sh, wake=w)
    calls, wakes = len(h.calls), len(w.calls)
    rs = B.recheck([f'{PTW}#203'], gql=h.gql, sh=h.sh, wake=w)
    assert [(r['n'], r['state']) for r in rs] == [(700, 'no-hold'), (748, 'no-hold')]
    assert len(h.calls) == calls and len(w.calls) == wakes  # no second comment, removal or wake
    assert [B.check(PTW, n, gql=h.gql, sh=h.sh, wake=w)['state'] for n in (700, 748)] == ['no-hold', 'no-hold']
    assert len(h.calls) == calls and len(w.calls) == wakes


# class 1: a blocker linked between the recheck's reads holds the issue and its PR
def test_a_blocker_added_during_the_recheck_keeps_the_pr_label():
    h = (Hub().add(PTW, 203, kind='Issue', state='CLOSED').add(PTW, 204, kind='Issue')
         .add(PTW, 700, kind='Issue', labels=['blocked']).add(PTW, 748, labels=['blocked'], closes=[(PTW, 700)]))
    h.block((PTW, 700), (PTW, 203))
    h.before[(PTW, 748)] = lambda: h.block((PTW, 700), (PTW, 204))
    h.items[(PTW, 700)]['labels'] = []  # the issue was cleared a moment ago; the PR check comes next
    rs = B.recheck([f'{PTW}#203'], gql=h.gql, sh=h.sh, wake=Waker())
    assert (748, 'held') in [(r['n'], r['state']) for r in rs]
    assert h.items[(PTW, 748)]['labels'] == ['blocked']


# class 4: a PR with the same number as the issue's PR, in another repo, keeps its label
def test_the_pr_of_the_same_number_in_another_repo_is_not_cleared():
    h = (Hub().add(PTW, 203, kind='Issue', state='CLOSED').add(PTW, 700, kind='Issue', labels=['blocked'])
         .add(PTW, 748, labels=['blocked'], closes=[(PTW, 700)])
         .add(TS, 700, kind='Issue', labels=['blocked']).add(TS, 748, labels=['blocked'], closes=[(TS, 700)])
         .add(TS, 9, kind='Issue'))
    h.block((PTW, 700), (PTW, 203)).block((TS, 700), (TS, 9))
    rs = B.recheck([f'{PTW}#203'], gql=h.gql, sh=h.sh, wake=Waker())
    assert [(r['repo'], r['n']) for r in rs] == [(PTW, 700), (PTW, 748)]
    assert h.items[(TS, 700)]['labels'] == ['blocked'] and h.items[(TS, 748)]['labels'] == ['blocked']


# class 3: the PRs of the issue could not be read: the issue is checked, and a full sweep is queued
def test_a_failed_read_of_the_prs_queues_a_full_sweep():
    h = (Hub().add(PTW, 203, kind='Issue', state='CLOSED').add(PTW, 700, kind='Issue', labels=['blocked'])
         .add(PTW, 748, labels=['blocked'], closes=[(PTW, 700)]))
    h.block((PTW, 700), (PTW, 203))
    h.prs_fail.add((PTW, 700))
    out = []
    rs = B.recheck([f'{PTW}#203'], gql=h.gql, sh=h.sh, wake=Waker(), out=out.append)
    assert [(r['n'], r['state']) for r in rs] == [(700, 'lifted')]
    assert h.items[(PTW, 748)]['labels'] == ['blocked']  # not cleared yet, and not recorded as cleared
    assert B.take_pokes() == [B.ALL] and 'full sweep' in out[0]
    assert [r['state'] for r in B.sweep(gql=h.gql, sh=h.sh, repos=[PTW], wake=Waker())] == ['lifted']
    assert h.items[(PTW, 748)]['labels'] == []


def test_a_dry_recheck_reads_the_prs_but_changes_nothing():
    h = (Hub().add(PTW, 203, kind='Issue', state='CLOSED').add(PTW, 700, kind='Issue', labels=['blocked'])
         .add(PTW, 748, labels=['blocked'], closes=[(PTW, 700)]))
    h.block((PTW, 700), (PTW, 203))
    rs = B.recheck([f'{PTW}#203'], gql=h.gql, sh=h.sh, wake=Waker(), dry=True)
    assert [(r['n'], r['state']) for r in rs] == [(700, 'lifted'), (748, 'lifted')] and h.calls == []


def test_the_sanity_rows_name_a_blocked_pr_whose_issue_is_not_blocked():
    """Rule 1, the platform #920 case: the PR had the label, its issue #198 did not."""
    h = (Hub().add(PTW, 198, kind='Issue').add(PTW, 920, labels=['blocked'], closes=[(PTW, 198)])
         .add(PTW, 921, labels=['blocked'])                                      # closes no issue
         .add(PTW, 700, kind='Issue', labels=['blocked']).add(PTW, 9, kind='Issue')
         .add(PTW, 748, labels=['blocked'], closes=[(PTW, 700)]))                # its issue has the label: fine
    h.block((PTW, 700), (PTW, 9))
    rows = B.label_findings(h.gql, repos=[PTW], open_of=_opens(h))
    assert [(r['rule'], r['repo'], r['n']) for r in rows] == [(B.RULE_PR, PTW, 920), (B.RULE_PR, PTW, 921)]
    assert f'{PTW}#198' in rows[0]['text'] and 'closes no issue' in rows[1]['text']


def test_the_sanity_rows_name_a_blocked_issue_with_no_open_link():
    """Rule 2: no link at all, or only a link to a closed issue, is a finding; an open link is not."""
    h = (Hub().add(PTW, 1, kind='Issue', labels=['blocked'])                     # no link
         .add(PTW, 2, kind='Issue', labels=['blocked']).add(PTW, 3, kind='Issue', state='CLOSED')
         .add(PTW, 4, kind='Issue', labels=['blocked']).add(PTW, 5, kind='Issue')
         .add(PTW, 6, kind='Issue', labels=['blocked'], state='CLOSED'))        # closed: not searched
    h.block((PTW, 2), (PTW, 3)).block((PTW, 4), (PTW, 5))
    rows = B.label_findings(h.gql, repos=[PTW], open_of=_opens(h))
    assert [(r['rule'], r['n']) for r in rows] == [(B.RULE_ISSUE, 1), (B.RULE_ISSUE, 2)]


# class 4: the same number in two repos gives two rows; a repo that is not asked for gives none
def test_the_sanity_rows_are_keyed_by_repo():
    h = (Hub().add(PTW, 1, kind='Issue', labels=['blocked']).add(TS, 1, kind='Issue', labels=['blocked'])
         .add(TS, 2, kind='Issue'))
    h.block((TS, 1), (TS, 2))
    assert [(r['repo'], r['n']) for r in B.label_findings(h.gql, repos=[PTW, TS], open_of=_opens(h))] == [(PTW, 1)]
    assert B.label_findings(h.gql, repos=[TS], open_of=_opens(h)) == []
    assert B.label_findings(h.gql, repos=[], open_of=_opens(h)) == []


# class 3: a blocker read that fails is unknown, never a finding; a failed search raises
def test_an_unreadable_blocker_list_is_not_a_finding():
    h = Hub().add(PTW, 1, kind='Issue', labels=['blocked'])
    h.dep_fail.add((PTW, 1))
    assert B.label_findings(h.gql, repos=[PTW], open_of=_opens(h)) == []

    def boom(query, **v):
        raise RuntimeError('search boom')
    with pytest.raises(RuntimeError):
        B.label_findings(boom, repos=[PTW], open_of=_opens(h))


# -- Codex on PR #591 ------------------------------------------------------------------------------

def _relink(h, to):
    def change():
        h.items[(PTW, 748)]['closes'] = [(PTW, to)]
    return change


# class 1: the closing link of the PR changed while the blockers were read (or the lock was awaited)
def test_a_closing_link_changed_before_the_hold_is_read_fresh():
    h = _hub748().add(PTW, 701, kind='Issue')
    h.before[(TS, 203)] = _relink(h, 701)
    B.hold(PTW, 748, [f'{TS}#203'], 'r', gql=h.gql, sh=h.sh)
    assert h.deps == {(PTW, 701): [(TS, 203)]} and h.items[(PTW, 701)]['labels'] == ['blocked']
    assert h.items[(PTW, 700)]['labels'] == [] and h.items[(PTW, 748)]['labels'] == ['blocked']


# classes 1 and 3: it changed while the links and labels were made: no success, the PR is not held
def test_a_closing_link_changed_during_the_hold_is_an_error_and_the_pr_is_not_held():
    h = _hub748().add(PTW, 701, kind='Issue')
    h.before[(PTW, 748)] = lambda: h.before.__setitem__((PTW, 748), _relink(h, 701))  # at its second read
    with pytest.raises(B.HoldError, match='changed during the hold'):
        B.hold(PTW, 748, [f'{TS}#203'], 'r', gql=h.gql, sh=h.sh)
    assert h.items[(PTW, 748)]['labels'] == [] and h.bodies(PTW, 748) == []
    B.hold(PTW, 748, [f'{TS}#203'], 'r', gql=h.gql, sh=h.sh)  # the next run holds the issue of now
    assert h.deps[(PTW, 701)] == [(TS, 203)] and h.items[(PTW, 701)]['labels'] == ['blocked']
    assert h.items[(PTW, 748)]['labels'] == ['blocked']


# neighbors of the same class: the item closed, or the blocker PR got another issue, during the hold
@pytest.mark.parametrize('case', ['item closed', 'blocker relinked'])
def test_other_changes_during_the_hold_are_an_error_too(case):
    h = _hub748().add(PTW, 932, closes=[(PTW, 930)]).add(PTW, 930, kind='Issue').add(PTW, 931, kind='Issue')

    def change():
        if case == 'item closed':
            h.items[(PTW, 748)]['state'] = 'CLOSED'
        else:
            h.items[(PTW, 932)]['closes'] = [(PTW, 931)]
    at = (PTW, 748) if case == 'item closed' else (PTW, 932)  # the change comes at the second read of it
    h.before[at] = lambda: h.before.__setitem__(at, change)
    with pytest.raises(B.HoldError, match='not held'):
        B.hold(PTW, 748, [f'{PTW}#932'], 'r', gql=h.gql, sh=h.sh)
    assert h.items[(PTW, 748)]['labels'] == [] and h.bodies(PTW, 748) == []


def _many(h, count):
    for n in range(1, count + 1):
        h.add(PTW, n, kind='Issue', labels=['blocked'])
    return h


def test_the_sanity_rows_come_from_every_page_of_the_search():
    h = _many(Hub(), 5)
    h.page = 2
    rows = B.label_findings(h.gql, repos=[PTW], open_of=_opens(h))
    assert [r['n'] for r in rows] == [1, 2, 3, 4, 5] and h.pages == [0, 2, 4]


# class 3: a list that is cut short is a failed read, never "these are all"
def test_a_search_with_too_many_pages_raises(monkeypatch):
    h = _many(Hub(), 5)
    h.page = 2
    monkeypatch.setattr(B, 'SEARCH_PAGES', 2)
    with pytest.raises(RuntimeError, match='not all items'):
        B.label_findings(h.gql, repos=[PTW], open_of=_opens(h))
    monkeypatch.setattr(B, 'SEARCH_PAGES', 3)
    assert len(B.label_findings(h.gql, repos=[PTW], open_of=_opens(h))) == 5


def test_the_sweep_checks_the_items_of_every_page():
    h = _many(Hub(), 5).add(PTW, 99, kind='Issue', state='CLOSED')
    for n in range(1, 6):
        h.block((PTW, n), (PTW, 99))
    h.page = 2
    rs = B.sweep(gql=h.gql, sh=h.sh, repos=[PTW], wake=Waker())
    assert [(r['n'], r['state']) for r in rs] == [(n, 'lifted') for n in range(1, 6)]


# -- tangentswarm #1052: every blocker is checked before the label comes off or the card moves ---------

OTHER = 'tangentcode/eliahou'  # a repo of no board
THREE = [(TS, 1), (PTW, 2), (OTHER, 3)]


def _lift(h, n=748, repo=PTW, **kw):
    """(check() with the real next step, the Mover): only the card move and the worker are fakes."""
    m = kw.pop('move', None) or Mover()

    def wake(r, k, blockers, head, key):
        return B.next_step(r, k, blockers, head, key, gql=h.gql, sh=h.sh, move=m, owner=lambda *a: 'woke',
                           resume=lambda *a: 'resumed')
    return B.check(repo, n, gql=h.gql, sh=h.sh, wake=wake, **kw), m


def _three(how):
    """A PR in Blocked that waits on three blockers; #379 is the issue it closes. how: where they are named."""
    h = Hub()
    for r, n in THREE:
        h.add(r, n, kind='Issue')
    h.add(PTW, 379, kind='Issue').add(PTW, 748, labels=['blocked'], col=board.BLOCKED, closes=[(PTW, 379)])
    first, rest = THREE[0], THREE[1:]
    h.comment(PTW, 748, held(B.ref(first)))
    on = (PTW, 748) if 'item' in how else (PTW, 379)
    if 'native' in how:
        h.block(on, *rest)
    else:
        for b in rest:
            h.comment(*on, held(B.ref(b)))
    return h


@pytest.mark.parametrize('how', ['item native', 'item comment', 'issue native', 'issue comment'])
@pytest.mark.parametrize('last', THREE)
def test_three_blockers_must_all_close(how, last):
    h = _three(how)
    for b in [b for b in THREE if b != last]:
        h.close(*b)
        r, m = _lift(h)
        assert r['state'] == 'held' and B.ref(last) in r['why'] and m.calls == []
        assert h.items[(PTW, 748)]['labels'] == ['blocked'] and not any(B.LIFT_MARK in x for x in h.bodies(PTW, 748))
    h.close(*last)
    r, m = _lift(h)
    assert r['state'] == 'lifted' and h.items[(PTW, 748)]['labels'] == []
    assert [c[3:] for c in m.calls] == [(board.IN_PROGRESS, board.BLOCKED)]


def test_every_blocker_that_is_left_is_named():
    h = _three('issue comment')
    h.close(*THREE[0])
    why = _lift(h)[0]['why']
    assert B.ref(THREE[1]) in why and B.ref(THREE[2]) in why and B.ref(THREE[0]) not in why


@pytest.mark.parametrize('on', [(PTW, 748), (PTW, 379)])  # the PR, and the issue it closes
def test_a_blocker_on_an_older_comment_page_holds(on):
    h = (Hub().add(TS, 1, state='CLOSED').add(TS, 2).add(PTW, 379, kind='Issue')
         .add(PTW, 748, labels=['blocked'], col=board.BLOCKED, closes=[(PTW, 379)]))
    h.talk_page = 3
    h.comment(*on, held(f'{TS}#2'))
    for _ in range(7):
        h.comment(*on, 'Still at work.')
    h.comment(PTW, 748, held(f'{TS}#1'))
    r, m = _lift(h)
    assert r['state'] == 'held' and f'{TS}#2' in r['why'] and m.calls == []
    h.close(TS, 2)
    assert _lift(h)[0]['state'] == 'lifted'


def test_a_history_that_cannot_be_read_to_its_end_keeps_the_hold(monkeypatch):
    h = Hub().add(TS, 1, state='CLOSED').add(PTW, 748, labels=['blocked'], comments=['x'] * 9 + [held(f'{TS}#1')])
    h.talk_page = 2
    monkeypatch.setattr(B, 'HISTORY_PAGES', 2)
    with pytest.raises(RuntimeError):
        _lift(h)
    assert h.items[(PTW, 748)]['labels'] == ['blocked'] and h.calls == []


@pytest.mark.parametrize('fail', ['the issue', 'its links', 'its blocker'])
def test_a_failed_read_of_the_linked_issue_keeps_the_hold(fail):
    h = _three('issue comment')
    for b in THREE:
        h.close(*b)
    if fail == 'its links':
        h.dep_fail.add((PTW, 379))
    else:
        del h.items[(PTW, 379) if fail == 'the issue' else THREE[1]]
    r, m = _lift(h)
    assert r['state'] in ('held', 'error') and m.calls == [] and h.calls == []


def _new(how):
    def native(h):
        h.block((PTW, 748), (TS, 9))

    def comment(h):
        h.comment(PTW, 748, held(f'{TS}#9'))

    def issue_comment(h):
        h.comment(PTW, 379, held(f'{TS}#9'))
    return {'native': native, 'comment': comment, 'issue comment': issue_comment}[how]


@pytest.mark.parametrize('how', ['native', 'comment', 'issue comment'])
@pytest.mark.parametrize('k', range(1, 9))  # each read of the PR, from the first check to the card move
def test_a_blocker_that_appears_during_the_lift_keeps_the_card_held(how, k):
    h = Hub().add(TS, 1, state='CLOSED').add(TS, 9).add(PTW, 379, kind='Issue')
    h.add(PTW, 748, labels=['blocked'], comments=[held(f'{TS}#1')], col=board.BLOCKED, closes=[(PTW, 379)])
    real, seen = h.gql, []

    def gql(q, **v):
        if 'issueOrPullRequest(' in q and v['n'] == 748:
            seen.append(1)
            if len(seen) == k:
                _new(how)(h)
        return real(q, **v)
    h.gql = gql
    r, m = _lift(h)
    if len(seen) < k or m.calls:  # it came after the last read before the move: work that goes on
        assert r['state'] == 'lifted' and k > 5
        return
    assert r['state'] == 'held' and h.items[(PTW, 748)]['labels'] == ['blocked']
    assert not B.wake_kept(PTW, 748)
    h.gql = real
    assert _lift(h)[0]['state'] == 'held'
    h.close(TS, 9)
    assert _lift(h)[0]['state'] == 'lifted'


def test_a_kept_wake_does_not_move_a_card_that_got_a_new_blocker():
    """The label is off, the move failed, and a native blocker was added before the retry."""
    h = Hub().add(TS, 1, state='CLOSED').add(TS, 9).add(TS, 50, kind='Issue', labels=['blocked'], col=board.BLOCKED)
    h.block((TS, 50), (TS, 1))

    def boom(*a):
        raise RuntimeError('move boom')
    with pytest.raises(RuntimeError):
        _lift(h, 50, TS, move=boom)
    assert h.items[(TS, 50)]['labels'] == [] and B.wake_kept(TS, 50)
    h.block((TS, 50), (TS, 9))
    m = Mover()
    notes = B.retry_wakes(gql=h.gql, sh=h.sh, wake=lambda *a: B.next_step(*a, gql=h.gql, sh=h.sh, move=m))
    assert m.calls == [] and f'{TS}#9' in notes[0] and h.items[(TS, 50)]['labels'] == ['blocked']
    assert not B.wake_kept(TS, 50)
    h.close(TS, 9)
    r, m = _lift(h, 50, TS)
    assert r['state'] == 'lifted' and len(m.calls) == 1


def test_a_label_put_back_after_a_lift_is_not_lifted_by_the_old_blockers():
    """platform #1334: #1576 merged and the hold was lifted. minbot put the label back, and wrote the
    rest of the order only in words. The swarm took the label off again one minute later."""
    h = Hub().add(PTW, 1576).add(PTW, 1497, kind='Issue').add(PTW, 1591).add(PTW, 1593).add(PTW, 379, kind='Issue')
    h.add(PTW, 1334, labels=['blocked'], comments=[held(f'{PTW}#1576')], col=board.HUMAN_REVIEW, closes=[(PTW, 379)])
    h.block((PTW, 379), (PTW, 1497))
    h.close(PTW, 1576, 'MERGED')
    h.close(PTW, 1497)
    assert _lift(h, 1334)[0]['state'] == 'lifted'
    h.comment(PTW, 1334, '`blocked` again: per the decided order, #1334 waits on #1591 and #1593.')
    B._label(h.sh, PTW, 1334)
    n = len(h.calls)
    r, m = _lift(h, 1334)
    assert r['state'] == 'held' and 'nothing since names a blocker' in r['why'] and len(h.calls) == n and m.calls == []
    h.comment(PTW, 1334, f'Blocked by: {PTW}#1591\nBlocked by: {PTW}#1593')
    assert _lift(h, 1334)[0]['state'] == 'held'
    h.close(PTW, 1591, 'MERGED')
    r = _lift(h, 1334)[0]
    assert r['state'] == 'held' and f'{PTW}#1593' in r['why'] and '#1576' not in r['why']
    h.close(PTW, 1593, 'MERGED')
    assert _lift(h, 1334)[0]['state'] == 'lifted' and h.items[(PTW, 1334)]['labels'] == []


def test_a_blocker_that_was_reopened_holds_and_lifts_again():
    h = Hub().add(TS, 1, kind='Issue').add(TS, 50, kind='Issue', labels=['blocked'], col=board.BLOCKED)
    h.block((TS, 50), (TS, 1))
    for _ in range(2):
        h.close(TS, 1)
        assert _lift(h, 50, TS)[0]['state'] == 'lifted'
        h.items[(TS, 1)]['state'] = 'OPEN'
        B._label(h.sh, TS, 50)
        assert _lift(h, 50, TS)[0]['state'] == 'held'
    assert sum(B.LIFT_MARK in b for b in h.bodies(TS, 50)) == 2  # one for each lift


def test_a_read_that_fails_after_the_removal_does_not_end_the_hold_for_ever():
    """The label goes back on. That removal is the swarm's own, so the next pass can still lift."""
    h = Hub().add(TS, 1, kind='Issue').add(TS, 50, kind='Issue', labels=['blocked'], col=board.BLOCKED)
    h.block((TS, 50), (TS, 1))
    h.close(TS, 1)
    real = h.sh

    def sh(argv):
        out = real(argv)
        if argv[3] == 'DELETE':
            h.dep_fail.add((TS, 50))
        return out
    h.sh = sh
    r, m = _lift(h, 50, TS)
    assert r['state'] == 'held' and h.items[(TS, 50)]['labels'] == ['blocked'] and m.calls == []
    h.dep_fail.clear()
    h.sh = real
    r, m = _lift(h, 50, TS)
    assert r['state'] == 'lifted' and len(m.calls) == 1 and sum(B.LIFT_MARK in b for b in h.bodies(TS, 50)) == 1
    assert '#50' not in B.put_back_path().read_text()


def test_blockers_of_a_hold_that_was_lifted_do_not_come_back():
    h = Hub().add(TS, 1).add(TS, 2).add(PTW, 748, labels=['blocked'], comments=[held(f'{TS}#1')])
    h.close(TS, 1)
    assert _lift(h)[0]['state'] == 'lifted'
    h.comment(PTW, 748, held(f'{TS}#2'))
    B._label(h.sh, PTW, 748)
    h.items[(TS, 1)]['state'] = 'OPEN'  # opened again later for some other reason
    h.close(TS, 2)
    assert _lift(h)[0]['state'] == 'lifted'


def test_a_hand_removal_ends_the_hold_and_its_blockers_do_not_hold_a_later_one():
    h = Hub().add(TS, 1).add(TS, 2).add(PTW, 748, labels=['blocked'], comments=[held(f'{TS}#1')])
    h.items[(PTW, 748)]['labels'] = []
    h.event(PTW, 748, 'Unlabeled')
    h.comment(PTW, 748, held(f'{TS}#2'))
    B._label(h.sh, PTW, 748)
    h.close(TS, 2)
    assert _lift(h)[0]['state'] == 'lifted'


def test_an_older_lift_that_did_not_name_every_blocker_does_not_drop_the_rest():
    """The comments of the swarm before #1052: the lift named only the blockers of the latest comment."""
    h = Hub().add(TS, 1).add(TS, 2, state='CLOSED')
    h.add(PTW, 748, comments=[held(f'{TS}#1'), held(f'{TS}#2'), B.lift_body([(TS, 2)], {(TS, 2): 'CLOSED'})])
    h.event(PTW, 748, 'Unlabeled')
    B._label(h.sh, PTW, 748)
    r = _lift(h)[0]
    assert r['state'] == 'held' and f'{TS}#1' in r['why']


@pytest.mark.parametrize('line', ['Blocked by: access to the vendor account', 'Blocked by: #9', 'Blocked by: the review of PR #9'])
@pytest.mark.parametrize('on', [(PTW, 748), (PTW, 379)])
def test_a_line_that_the_lift_cannot_follow_is_not_dropped(line, on):
    h = (Hub().add(TS, 1, state='CLOSED').add(PTW, 9).add(PTW, 379, kind='Issue')
         .add(PTW, 748, labels=['blocked'], comments=[held(f'{TS}#1')], closes=[(PTW, 379)]))
    h.comment(*on, line)
    assert _lift(h)[0]['state'] == 'held' and h.items[(PTW, 748)]['labels'] == ['blocked']


def test_the_cascade_and_the_sweep_keep_the_hold_for_the_same_blockers():
    h = _three('issue comment').block((PTW, 748), THREE[0])
    h.close(*THREE[0])
    w = Waker(h)
    assert [(r['n'], r['state']) for r in B.recheck([B.ref(THREE[0])], gql=h.gql, sh=h.sh, wake=w)] == [(748, 'held')]
    assert all(r['state'] != 'lifted' for r in B.sweep(gql=h.gql, sh=h.sh, repos=[PTW], wake=w)) and w.calls == []
    assert h.items[(PTW, 748)]['labels'] == ['blocked'] and h.items[(PTW, 748)]['col'] == board.BLOCKED


def test_each_new_set_of_open_blockers_is_logged_once(monkeypatch):
    logged = []
    monkeypatch.setattr(B, '_held_said', {})
    monkeypatch.setattr(B, '_log', lambda action, repo, n, notes: logged.append(notes) if action == 'held' else None)
    h = _three('item comment')
    for b in THREE[:1]:
        _lift(h), _lift(h)
        h.close(*b)
        _lift(h), _lift(h)
    assert len(logged) == 2 and B.ref(THREE[0]) in logged[0][0] and B.ref(THREE[0]) not in logged[1][0]
    assert all(B.ref(b) in logged[1][0] for b in THREE[1:])


# -- Codex on PR #1057: GitHub's times are whole seconds, so two events can have the same one -----------

def _at(t, body):
    return {'id': body, 'body': body, 'createdAt': t}


ONE, TWO = held(f'{TS}#1'), held(f'{TS}#2')
LIFT_ONE = B.lift_body([(TS, 1)], {(TS, 1): 'CLOSED'})
VENDOR = 'Blocked by: the vendor'


@pytest.mark.parametrize('comments, offs, want, unread', [
    ([_at('1', ONE), _at('2', TWO)], ['2'], [(TS, 2)], []),                      # a hand removal, then a new hold
    ([_at('1', ONE), _at('2', LIFT_ONE)], ['2'], [], []),                        # the lift comment, then its removal
    ([_at('1', ONE), _at('2', LIFT_ONE), _at('2', TWO)], ['2'], [(TS, 2)], []),  # and a new hold in that second
    ([_at('1', ONE), _at('2', LIFT_ONE), _at('2', ONE)], ['2'], [(TS, 1)], []),  # the same blocker named again
    ([_at('1', ONE), _at('2', TWO)], ['2', '2'], [(TS, 2)], []),                 # two removals in that second
    ([_at('1', ONE), _at('2', VENDOR)], ['2'], [], ['the vendor']),              # a line that names no item
    ([_at('1', ONE), _at('2', TWO)], ['3'], [], []),                             # a later removal still ends both
])
def test_a_removal_in_the_same_second_never_erases_a_new_hold(comments, offs, want, unread):
    h = B.read_hold(comments, PTW, offs=offs)
    assert (h.names, h.unread) == (want, unread)


def test_a_hold_made_in_the_second_of_a_removal_lifts_when_its_blocker_closes():
    h = Hub().add(TS, 1).add(TS, 2).add(PTW, 748, labels=['blocked'], comments=[ONE])
    h.frozen = h.stamp()
    h.items[(PTW, 748)]['labels'] = []
    h.event(PTW, 748, 'Unlabeled')
    h.comment(PTW, 748, TWO)
    B._label(h.sh, PTW, 748)
    h.frozen = ''
    r = _lift(h)[0]
    assert r['state'] == 'held' and f'{TS}#2' in r['why'] and f'{TS}#1' not in r['why']
    h.close(TS, 2)
    assert _lift(h)[0]['state'] == 'lifted'


def test_a_put_back_in_the_second_of_an_older_removal_is_recorded_alone():
    """The swarm's own removal has the time of a removal by a person: only its own is left out."""
    h = Hub().add(PTW, 748, labels=['blocked'])
    h.frozen = '5'
    h.event(PTW, 748, 'Unlabeled')
    h.event(PTW, 748, 'Labeled')
    before = B.read_item(h.gql, PTW, 748)
    h.event(PTW, 748, 'Unlabeled')
    B._put_back(PTW, 748, B.read_item(h.gql, PTW, 748), before)
    h.event(PTW, 748, 'Labeled')
    now = B.read_item(h.gql, PTW, 748)
    assert B.label_changes(now) == (['5'], ['5']) and B._removals(now) == B._removals(before)
