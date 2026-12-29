"""tangentswarm #517, #651: no worker starts on an issue that an open PR in another repo
closes. The doubt goes to Needs Input with a question for the board owner, and the answer
releases it. A mention is no link. No network: gh is a fake."""
import json
import re

import pytest

from tangentswarm import board, covered as C
from tangentswarm.stophook import QUESTION_MARK

TS, PTW, METH = 'tangentcode/tangentswarm', 'tangentcode/platform', 'tangentcode/methodology'
REPOS = (PTW, TS, METH)


def closes(n, repo=PTW):
    """A closing reference of a PR: issue repo#n."""
    return {'number': n, 'repository': {'nameWithOwner': repo}}


def pr(n, body='', refs=()):
    """An open PR node. body is not read any more (#651); it stays to show that."""
    return {'number': n, 'body': body, 'closingIssuesReferences': {'nodes': list(refs)}}


class Gh:
    """Fake gh: the GraphQL read of a repo's open PRs ({repo: [PR nodes]}, one page each unless
    page is set), the card read of an issue ({'owner/repo#n': column name or None}, default
    Backlog), the card move (gh project item-edit) and the REST comment post."""

    def __init__(self, prs=None, fail=None, comment_fail=None, move_fail=None, page=None, cards=None, state='OPEN'):
        self.prs, self.fail, self.page, self.state = dict(prs or {}), fail, page, state
        self.comment_fail, self.move_fail = comment_fail, move_fail
        self.cards, self.calls, self.comments, self.moves = dict(cards or {}), [], [], []
        self.batches = []  # the repos of each query for many repos

    def page_of(self, repo, at):
        nodes = self.prs.get(repo, [])
        size = self.page or max(len(nodes), 1)
        return {'pullRequests': {'nodes': nodes[at:at + size],
                                 'pageInfo': {'hasNextPage': at + size < len(nodes), 'endCursor': str(at + size)}}}

    def col(self, k):
        return self.cards.get(k, board.BACKLOG)

    def __call__(self, argv):
        self.calls.append(argv)
        if argv[:3] == ['gh', 'api', 'graphql']:
            if self.fail:
                raise RuntimeError(self.fail)
            v = dict(a.split('=', 1) for a in argv[4::2])
            many = re.findall(r'(r\d+): repository\(owner:"([^"]+)",name:"([^"]+)"\)', v['query'])
            if many:  # tangentswarm #957: one aliased query for many repos, the first page of each
                self.batches.append([f'{o}/{n}' for _, o, n in many])
                return json.dumps({'data': {a: self.page_of(f'{o}/{n}', 0) for a, o, n in many}})
            repo = f"{v['owner']}/{v['name']}"
            if 'issue(number:$n)' in v['query']:  # the card read
                k, b = f"{repo}#{v['n']}", board.for_repo(repo)
                col = self.col(k)
                items = [] if col is None else [
                    {'id': f'item-{k}', 'project': {'id': b.id},
                     'fieldValueByName': {'name': col, 'optionId': (board.OPTION if b is board.DEFAULT else b.option)[col]}}]
                return json.dumps({'data': {'repository': {'issue': {'state': self.state,
                                                                     'projectItems': {'nodes': items}}}}})
            return json.dumps({'data': {'repository': self.page_of(repo, int(v.get('c') or 0))}})
        if argv[:3] == ['gh', 'project', 'item-edit']:
            if self.move_fail:
                raise RuntimeError(self.move_fail)
            item, opt = argv[argv.index('--id') + 1], argv[argv.index('--single-select-option-id') + 1]
            k = item[len('item-'):]
            b = board.for_repo(k.split('#')[0])
            names = {v: c for c, v in (board.OPTION if b is board.DEFAULT else b.option).items()}
            self.cards[k] = names[opt]
            self.moves.append((k, names[opt]))
            return ''
        assert argv[:4] == ['gh', 'api', '-X', 'POST'] and argv[4].endswith('/comments'), argv
        if self.comment_fail:
            raise RuntimeError(self.comment_fail)
        self.comments.append((argv[4], next(a[len('body='):] for a in argv if a.startswith('body='))))
        return 'https://github.com/x/y/issues/1#issuecomment-1'

    def reads(self, repo=None):
        return len([a for a in self.calls if a[:3] == ['gh', 'api', 'graphql'] and 'pullRequests' in a[4]
                    and (repo is None or f"name={repo.split('/')[1]}" in a)])


def mentions():
    """2026-12-16 (#651): tangentswarm PR #650 closes #649, and #649 (and the PR body) only name
    platform #1007 and #1008 as examples. 2026-12-13 (#517): platform PR #116 names #78."""
    return Gh({TS: [pr(650, 'Closes #649. See platform #1007 and #1008.', [closes(649, TS)])],
               PTW: [pr(116, 'Closes #918\n\nThis also does #78, #79 and #80.', [closes(918)])]})


def cross():
    """tangentswarm PR #522 closes platform #78 with a cross-repo closing keyword."""
    return Gh({TS: [pr(522, 'Closes tangentcode/platform#78', [closes(78, PTW)])]})


def issues(*numbers, repo=PTW, labels=()):
    return [{'number': n, 'repo': repo, 'labels': list(labels)} for n in numbers]


def pick(gh, p, *numbers, repo=PTW, **kw):
    return [i['number'] for i in C.uncovered(issues(*numbers, repo=repo), lambda i: i['repo'], sh=gh, path=p,
                                              scan=kw.pop('scan', REPOS), **kw)]


# -- the links ------------------------------------------------------------------------------------

def test_links_gives_each_closing_link_same_repo_and_cross_repo():
    got = C.links([pr(116, 'Does #78.', [closes(918), closes(5, TS)]), pr(117, '', [closes(918)])], PTW)
    assert got == {'closes': {f'{PTW}#918': [f'{PTW}#116', f'{PTW}#117'], f'{TS}#5': [f'{PTW}#116']},
                   'shared': {f'{PTW}#918': [f'{PTW}#116'], f'{TS}#5': [f'{PTW}#116']}}  # #988: 116 closes two


def test_a_mention_in_a_pr_body_or_another_issue_is_no_coverage(tmp_path):
    """#651: the incident. A plain mention holds nothing and asks nothing."""
    gh, p = mentions(), tmp_path / 'c.json'
    for repo, n in ((PTW, 1007), (PTW, 1008), (PTW, 78), (PTW, 79)):
        assert C.why_covered(repo, n, sh=gh, path=p, scan=REPOS) == ('', [])
        C.check(repo, n, sh=gh, path=p, scan=REPOS)  # no raise
    assert pick(gh, p, 1007, 1008, 78) == [1007, 1008, 78]
    assert gh.comments == [] and gh.moves == []


def test_an_issue_with_its_own_pr_is_left_to_the_code_that_handles_it(tmp_path):
    """A PR in its own repo that closes it is its own PR: no doubt, also when a PR in another
    repo closes it too."""
    gh = Gh({PTW: [pr(120, '', [closes(78)])], TS: [pr(522, '', [closes(78, PTW)])]})
    assert C.why_covered(PTW, 78, sh=gh, path=tmp_path / 'c.json', scan=REPOS) == ('', [])
    C.check(PTW, 78, sh=gh, path=tmp_path / 'c.json', scan=REPOS)
    assert gh.comments == [] and gh.moves == []


def test_a_cross_repo_closing_pr_is_a_doubt(tmp_path):
    why, found = C.why_covered(PTW, 78, sh=cross(), path=tmp_path / 'c.json', scan=REPOS)
    assert why == f'it may already have a PR: open PR {TS}#522 closes this issue' and found == [{'pr': f'{TS}#522'}]


# -- the question: Needs Input, not a silent hold -------------------------------------------------

def test_a_doubt_moves_the_card_to_needs_input_with_one_question(tmp_path):
    gh, p, out = cross(), tmp_path / 'c.json', []
    assert pick(gh, p, 77, 78, out=out.append) == [77]
    (where, body), = gh.comments
    assert where == f'repos/{PTW}/issues/78/comments'
    assert body.startswith(QUESTION_MARK) and C.MARK in body and f'{TS}#522' in body
    assert 'start-anyway' not in body and 'label' not in body.lower()
    assert gh.moves == [(f'{PTW}#78', board.NEEDS_INPUT)]
    assert f'pick: {PTW}#78 skipped' in out[0] and 'the card is in Needs Input' in out[0]
    assert json.loads(p.read_text())['asked'][f'{PTW}#78']['prs'] == [f'{TS}#522']
    gh.cards[f'{PTW}#78'] = board.NEEDS_INPUT
    with pytest.raises(C.Covered, match='its card is in Needs Input, not in Backlog or Active'):  # a launch while it waits
        C.check(PTW, 78, sh=gh, path=p, scan=REPOS)
    assert len(gh.comments) == 1 and len(gh.moves) == 1


def test_no_label_starts_it_anyway(tmp_path):
    """#651: the start-anyway override label is gone."""
    gh, p = cross(), tmp_path / 'c.json'
    got = C.uncovered(issues(78, labels=['start-anyway']), lambda i: i['repo'], sh=gh, path=p, scan=REPOS)
    assert got == [] and gh.moves == [(f'{PTW}#78', board.NEEDS_INPUT)]
    assert not hasattr(C, 'LABEL')


def test_the_owners_answer_releases_it(tmp_path):
    """The owner moves the card Needs Input -> Backlog: the picker sees it and it starts, and
    the launch reads the card again (class 1) before it goes on."""
    gh, p, out = cross(), tmp_path / 'c.json', []
    assert pick(gh, p, 78) == []
    gh.cards[f'{PTW}#78'] = board.BACKLOG  # the answer
    assert pick(gh, p, 78, out=out.append) == [78]
    assert 'the board owner answered the question' in out[0]
    C.check(PTW, 78, sh=gh, path=p, scan=REPOS)  # no raise
    assert len(gh.comments) == 1 and len(gh.moves) == 1  # not asked again


def test_a_new_covering_pr_asks_again(tmp_path):
    gh, p = cross(), tmp_path / 'c.json'
    pick(gh, p, 78, now=100)
    gh.cards[f'{PTW}#78'] = board.BACKLOG
    gh.prs[METH] = [pr(9, '', [closes(78, PTW)])]
    assert pick(gh, p, 78, now=100 + C.TTL + 1) == []
    assert len(gh.comments) == 2 and f'{METH}#9' in gh.comments[1][1]
    assert gh.moves[-1] == (f'{PTW}#78', board.NEEDS_INPUT)


def test_a_dry_run_asks_nothing(tmp_path):
    gh = cross()
    assert pick(gh, tmp_path / 'c.json', 78, tell=False) == []
    assert gh.comments == [] and gh.moves == []


def test_a_card_that_left_backlog_is_not_moved(tmp_path):
    """Class 1: the card is read again right before the move; a person moved it meanwhile."""
    gh, p, out = cross(), tmp_path / 'c.json', []
    gh.cards[f'{PTW}#78'] = board.TRIAGE
    assert pick(gh, p, 78, out=out.append) == []
    assert gh.comments == [] and gh.moves == [] and 'its card is in Triage now' in out[0]
    assert json.loads(p.read_text())['asked'] == {}


@pytest.mark.parametrize('to', [board.TRIAGE, board.BLOCKED, None])
def test_a_card_moved_while_the_question_is_posted_is_not_moved(tmp_path, to):
    """Class 1 (Codex on PR #652): the card is read again after the post, right before the
    move; the owner's move during the post stands, and no ask is recorded."""
    p, k = tmp_path / 'c.json', f'{PTW}#78'

    class MoveDuringPost(Gh):
        def __call__(self, argv):
            if argv[:4] == ['gh', 'api', '-X', 'POST']:
                self.cards[k] = to
            return super().__call__(argv)
    gh, out = MoveDuringPost(cross().prs), []
    assert pick(gh, p, 78, out=out.append) == []
    assert len(gh.comments) == 1 and gh.moves == [] and gh.cards[k] == to
    assert 'moved while it was posted' in out[0]
    d = json.loads(p.read_text())
    assert d['asked'] == {} and k in d['noted']  # no second comment on the next pass
    gh.cards[k] = board.BACKLOG
    pick(gh, p, 78)
    assert len(gh.comments) == 1 and gh.moves == [(k, board.NEEDS_INPUT)]


@pytest.mark.parametrize('col,starts', [
    (board.BACKLOG, True), (board.ACTIVE, True),
    (board.BLOCKED, False), (board.TRIAGE, False), (board.NEEDS_INPUT, False), (None, False),
])
def test_a_launch_starts_an_asked_issue_only_from_backlog_or_active(tmp_path, col, starts):
    """Codex on PR #652: Blocked is the owner's "the PR does it"; no card is no answer."""
    gh, p = cross(), tmp_path / 'c.json'
    pick(gh, p, 78)
    gh.cards[f'{PTW}#78'] = col
    if starts:
        C.check(PTW, 78, sh=gh, path=p, scan=REPOS)
    else:
        with pytest.raises(C.Covered, match='not in Backlog or Active: no start'):
            C.check(PTW, 78, sh=gh, path=p, scan=REPOS)
    assert len(gh.comments) == 1 and len(gh.moves) == 1  # never asked again


def test_a_card_in_needs_input_gets_the_question_and_no_move(tmp_path):
    gh, p = cross(), tmp_path / 'c.json'
    gh.cards[f'{PTW}#78'] = board.NEEDS_INPUT
    pick(gh, p, 78)
    assert len(gh.comments) == 1 and gh.moves == []
    assert f'{PTW}#78' in json.loads(p.read_text())['asked']


def test_an_issue_with_no_card_is_not_asked_and_not_recorded(tmp_path):
    gh, p, out = cross(), tmp_path / 'c.json', []
    gh.cards[f'{PTW}#78'] = None
    assert pick(gh, p, 78, out=out.append) == [] and 'no card' in out[0]
    assert gh.comments == [] and json.loads(p.read_text())['asked'] == {}


def test_a_failed_comment_records_nothing_and_the_next_pass_asks(tmp_path):
    """Class 3: nothing is recorded before the comment is posted; no move without it."""
    gh, p, out = cross(), tmp_path / 'c.json', []
    gh.comment_fail = 'HTTP 500'
    assert pick(gh, p, 78, out=out.append) == [] and 'the question was not asked' in out[0]
    d = json.loads(p.read_text())
    assert d['noted'] == {} and d['asked'] == {} and gh.moves == []
    gh.comment_fail = None
    pick(gh, p, 78)
    assert len(gh.comments) == 1 and gh.moves == [(f'{PTW}#78', board.NEEDS_INPUT)]


def test_a_failed_move_is_not_recorded_as_asked_and_the_next_pass_moves_without_a_second_comment(tmp_path):
    """Class 3: the ask is recorded only once the card is in Needs Input."""
    gh, p, out = cross(), tmp_path / 'c.json', []
    gh.move_fail = 'HTTP 502'
    assert pick(gh, p, 78, out=out.append) == [] and 'the question was not asked' in out[0]
    d = json.loads(p.read_text())
    assert d['asked'] == {} and f'{PTW}#78' in d['noted'] and len(gh.comments) == 1
    gh.move_fail = None
    gh.cards[f'{PTW}#78'] = board.BACKLOG
    assert pick(gh, p, 78) == []  # not released: the owner was never asked through the card
    assert len(gh.comments) == 1 and gh.moves == [(f'{PTW}#78', board.NEEDS_INPUT)]


def test_the_launch_asks_when_the_picker_did_not(tmp_path):
    """A PR that closes the issue came after the pick: the launch-time check asks."""
    gh, p = cross(), tmp_path / 'c.json'
    with pytest.raises(C.Covered, match='asked the board owner'):
        C.check(PTW, 78, sh=gh, path=p, scan=REPOS)
    assert gh.moves == [(f'{PTW}#78', board.NEEDS_INPUT)] and len(gh.comments) == 1


def test_a_released_launch_holds_when_its_card_cannot_be_read(tmp_path):
    gh, p = cross(), tmp_path / 'c.json'
    pick(gh, p, 78)

    class CardFail(Gh):
        def __call__(self, argv):
            if argv[:3] == ['gh', 'api', 'graphql'] and 'issue(number:$n)' in argv[4]:
                raise RuntimeError('HTTP 502')
            return super().__call__(argv)
    bad = CardFail(dict(gh.prs))
    with pytest.raises(C.Covered, match='its card could not be read'):
        C.check(PTW, 78, sh=bad, path=p, scan=REPOS)


def test_two_askers_ask_once(tmp_path):
    """Class 2 and 5: the read of the record, the post, the move and the write are under one
    lock; a second ask of the same set (a second picker, a duplicate pass) asks nothing."""
    gh, p = cross(), tmp_path / 'c.json'
    found = C.find(PTW, 78, sh=gh, path=p, scan=REPOS)
    assert C.ask(PTW, 78, found, sh=gh, path=p).startswith('asked the board owner')
    assert C.ask(PTW, 78, found, sh=gh, path=p) == 'asked before'
    assert len(gh.comments) == 1 and len(gh.moves) == 1


def test_two_writers_keep_both_entries(tmp_path):
    """Class 2: the cache of one repo and the ask record stay when another repo is written."""
    gh, p = cross(), tmp_path / 'c.json'
    found = C.find(PTW, 78, sh=gh, path=p, now=100, scan=(PTW, TS))
    C.ask(PTW, 78, found, sh=gh, path=p, now=100)
    C.repo_links(METH, sh=Gh(), path=p, now=100)
    d = json.loads(p.read_text())
    assert set(d['repos']) == {PTW, TS, METH} and set(d['asked']) == {f'{PTW}#78'}


def test_the_same_number_in_two_repos_does_not_collide(tmp_path):
    """Class 4: links, the cache and the ask record are keyed by owner/repo#n."""
    gh, p = cross(), tmp_path / 'c.json'
    assert pick(gh, p, 78, repo=TS) == [78]  # tangentswarm #78: nothing closes it
    assert pick(gh, p, 78) == []
    assert set(json.loads(p.read_text())['asked']) == {f'{PTW}#78'}
    assert C.released(PTW, 78, [{'pr': f'{TS}#522'}], p) and not C.released(TS, 78, [{'pr': f'{TS}#522'}], p)


# -- the reads -------------------------------------------------------------------------------------

def test_every_page_of_open_prs_is_read(tmp_path):
    gh = Gh({TS: [pr(100 + k) for k in range(4)] + [pr(522, '', [closes(78, PTW)])]}, page=2)
    assert C.why_covered(PTW, 78, sh=gh, path=tmp_path / 'c.json', scan=(PTW, TS))[0]
    assert gh.reads(TS) == 3


def test_the_pickers_read_through_the_cache_and_the_launch_reads_fresh(tmp_path):
    """Class 1: the closing link came after the pick read; the launch reads again."""
    p = tmp_path / 'c.json'
    gh = Gh({TS: []})
    assert C.why_covered(PTW, 78, sh=gh, path=p, now=100, scan=(PTW, TS)) == ('', [])
    gh.prs[TS] = [pr(522, '', [closes(78, PTW)])]
    assert C.why_covered(PTW, 78, sh=gh, path=p, now=101, scan=(PTW, TS)) == ('', []) and gh.reads() == 2
    with pytest.raises(C.Covered, match=f'{PTW}#78: it may already have a PR'):
        C.check(PTW, 78, sh=gh, path=p, scan=(PTW, TS))
    assert gh.reads() == 4


def test_an_old_cache_entry_is_read_again(tmp_path):
    p = tmp_path / 'c.json'
    gh = Gh({TS: []})
    assert C.why_covered(PTW, 78, sh=gh, path=p, now=100, scan=(PTW, TS)) == ('', [])
    gh.prs[TS] = [pr(522, '', [closes(78, PTW)])]
    assert C.why_covered(PTW, 78, sh=gh, path=p, now=100 + C.TTL + 1, scan=(PTW, TS))[0]


def test_an_old_format_cache_entry_is_read_again(tmp_path):
    """A record written before #651 has no 'closes' of this form: it is not trusted."""
    p = tmp_path / 'c.json'
    p.write_text(json.dumps({'repos': {TS: {'links': {}, 'at': 100}}, 'noted': {}}))
    gh = Gh({TS: [pr(522, '', [closes(78, PTW)])]})
    assert C.why_covered(PTW, 78, sh=gh, path=p, now=101, scan=(PTW, TS))[0]


def test_an_older_read_never_replaces_a_newer_one(tmp_path):
    """Class 5: a slow read that ends after a newer one is not written over it."""
    p = tmp_path / 'c.json'
    C.repo_links(TS, sh=Gh({TS: [pr(522, '', [closes(78, PTW)])]}), max_age=0, path=p, now=200)
    C.repo_links(TS, sh=Gh({TS: []}), max_age=0, path=p, now=100)
    assert json.loads(p.read_text())['repos'][TS]['at'] == 200
    C.repo_links(PTW, sh=Gh(), max_age=0, path=p, now=200)
    assert C.why_covered(PTW, 78, sh=Gh(fail='no read'), path=p, now=201, scan=(PTW, TS))[0].startswith('it may')


class FailFor(Gh):
    """Gh whose read of the repos in bad fails."""

    def __init__(self, bad, why='HTTP 502', **kw):
        super().__init__(**kw)
        self.bad, self.why = set(bad), why

    def __call__(self, argv):
        if argv[:3] == ['gh', 'api', 'graphql'] and any(
                f"name={r.split('/')[1]}" in argv or f'name:"{r.split("/")[1]}"' in argv[4] for r in self.bad):
            self.calls.append(argv)
            raise RuntimeError(self.why)
        return super().__call__(argv)


def test_its_own_pr_starts_the_issue_when_another_repo_cannot_be_read(tmp_path):
    gh = FailFor({TS}, prs={PTW: [pr(120, '', [closes(78)])]})
    for scan in (REPOS, (TS, METH, PTW)):
        assert C.why_covered(PTW, 78, sh=gh, path=tmp_path / 'c.json', scan=scan, memo={}) == ('', [])
        C.check(PTW, 78, sh=gh, path=tmp_path / 'c.json', scan=scan)


def test_a_failed_read_holds_and_asks_nothing(tmp_path):
    gh = FailFor({METH}, prs={PTW: []})
    why, found = C.why_covered(PTW, 78, sh=gh, path=tmp_path / 'c.json', scan=REPOS)
    assert 'could not be read' in why and found == [] and gh.reads(TS) == 1  # the scan went on past PTW
    own = FailFor({PTW})
    with pytest.raises(C.Covered, match='could not be read'):  # its own PR is not known: held
        C.check(PTW, 78, sh=own, path=tmp_path / 'c.json', scan=REPOS)
    assert own.reads(TS) == 0
    limited = FailFor({TS}, why='API rate limit exceeded')
    with pytest.raises(C.Covered, match='could not be read'):
        C.check(PTW, 78, sh=limited, path=tmp_path / 'c.json', scan=(PTW, TS, METH))
    assert limited.reads(METH) == 0  # the quota is out: no read after it
    assert gh.comments == own.comments == limited.comments == [] and gh.moves == []


def test_a_failed_read_is_not_cached(tmp_path):
    p = tmp_path / 'c.json'
    why, found = C.why_covered(PTW, 78, sh=Gh(fail='HTTP 502'), path=p, scan=(PTW,))
    assert 'could not be read' in why and found == [] and not p.exists()
    assert C.why_covered(PTW, 78, sh=Gh(), path=p, scan=(PTW,)) == ('', [])


def test_a_rate_limit_stops_the_scan(tmp_path):
    gh, out = Gh(fail='API rate limit exceeded'), []
    assert pick(gh, tmp_path / 'c.json', 1, 2, 3, out=out.append, scan=(PTW,)) == []
    assert gh.reads() == 1 and '3 issue(s) wait for the next pass' in out[0]
    with pytest.raises(C.Covered, match='could not be read'):  # the launch holds, never crashes
        C.check(PTW, 1, sh=gh, path=tmp_path / 'c.json', scan=(PTW,))


# -- tangentswarm #957: one query for the open PRs of the other repos ------------------------------

def test_the_other_repos_are_read_with_one_query(tmp_path):
    """The scan of N repos was N gh process chains. Now: the own repo, then one for the rest."""
    others = [f'o/r{k}' for k in range(C.BATCH)]
    gh = Gh({others[-1]: [pr(5, '', [closes(78, PTW)])]})
    why, found = C.why_covered(PTW, 78, sh=gh, path=tmp_path / 'c.json', scan=[PTW, *others])
    assert found == [{'pr': f'{others[-1]}#5'}] and 'open PR' in why
    assert len(gh.calls) == 2 and gh.batches == [others]
    gh.calls.clear()  # each repo of the query is in the cache for the pickers
    assert C.why_covered(PTW, 78, sh=gh, path=tmp_path / 'c.json', scan=[PTW, *others])[1] == found
    assert gh.calls == []


def test_more_repos_than_one_query_holds(tmp_path, monkeypatch):
    monkeypatch.setattr(C, 'BATCH', 2)
    others = [f'o/r{k}' for k in range(5)]
    gh = Gh()
    assert C.why_covered(PTW, 78, sh=gh, path=tmp_path / 'c.json', scan=[PTW, *others]) == ('', [])
    assert gh.batches == [others[:2], others[2:4]] and gh.reads('o/r4') == 1


def test_only_the_repos_with_an_old_record_are_read_again(tmp_path):
    p, gh = tmp_path / 'c.json', Gh()
    C.repo_links(TS, sh=gh, path=p, now=100)
    C.read_many([PTW, TS, METH], sh=gh, path=p, now=101)
    assert gh.batches == [[PTW, METH]]


def test_the_next_page_of_a_repo_in_the_query_is_read(tmp_path):
    gh = Gh({TS: [pr(100 + k) for k in range(4)] + [pr(522, '', [closes(78, PTW)])]}, page=2)
    assert C.why_covered(PTW, 78, sh=gh, path=tmp_path / 'c.json', scan=REPOS)[1] == [{'pr': f'{TS}#522'}]
    assert gh.batches == [[TS, METH]] and gh.reads(TS) == 2  # pages 2 and 3


def test_a_failed_query_reads_each_repo_alone_and_caches_only_the_good_ones(tmp_path):
    """Class 3: the bad repo is no answer and is not cached; the good one still counts."""
    p, gh = tmp_path / 'c.json', FailFor({METH}, prs={TS: [pr(522, '', [closes(78, PTW)])]})
    got = C.read_many([TS, METH], sh=gh, path=p, now=100)
    assert got[TS]['closes'] == {f'{PTW}#78': [f'{TS}#522']} and isinstance(got[METH], RuntimeError)
    assert set(json.loads(p.read_text())['repos']) == {TS}


def test_a_repo_that_is_missing_in_the_answer_is_not_read_as_no_prs(tmp_path):
    class Null(Gh):
        def page_of(self, repo, at):
            return None if repo == METH else super().page_of(repo, at)
    got = C.read_many([TS, METH], sh=Null(), path=tmp_path / 'c.json', now=100)
    assert got[TS]['closes'] == {} and isinstance(got[METH], RuntimeError)


def test_a_truncated_answer_of_the_query_is_not_cached(tmp_path):
    """The neighbor case of Codex on PR #961: exit 0 with half of the JSON. Each repo is read alone."""
    class Cut(Gh):
        def __call__(self, argv):
            out = super().__call__(argv)
            return out[:len(out) // 2] if self.batches and 'r0: ' in argv[4] else out
    p, gh = tmp_path / 'c.json', Cut({TS: [pr(522, '', [closes(78, PTW)])]})
    got = C.read_many([TS, METH], sh=gh, path=p, now=100)
    assert got[TS]['closes'] == {f'{PTW}#78': [f'{TS}#522']} and gh.reads(TS) == gh.reads(METH) == 1
    assert json.loads(p.read_text())['repos'] == got


def test_a_rate_limit_of_the_query_ends_the_reads(tmp_path):
    p, gh = tmp_path / 'c.json', Gh(fail='API rate limit exceeded')
    got = C.read_many([PTW, TS, METH], sh=gh, path=p)
    assert len(gh.calls) == 1 and set(got) == {PTW, TS, METH} and not p.exists()
    assert all(isinstance(e, RuntimeError) for e in got.values())


def test_an_older_query_never_replaces_a_newer_record(tmp_path):
    """Class 5: a slow query that ends after a newer read of one of its repos."""
    p = tmp_path / 'c.json'
    C.repo_links(TS, sh=Gh({TS: [pr(522, '', [closes(78, PTW)])]}), max_age=0, path=p, now=200)
    C.read_many([TS, METH], sh=Gh(), max_age=0, path=p, now=100)
    repos = json.loads(p.read_text())['repos']
    assert repos[TS]['at'] == 200 and repos[TS]['closes'] and repos[METH]['at'] == 100


def test_the_flag_turns_the_checks_off(monkeypatch, tmp_path):
    monkeypatch.setenv('SWARM_COVERED', '0')
    gh = cross()
    C.check(PTW, 78, sh=gh, path=tmp_path / 'c.json', scan=REPOS)
    assert gh.calls == []


# -- the swarm's own comments --------------------------------------------------------------------

@pytest.mark.parametrize('body', [
    C.question([{'pr': f'{TS}#522'}]),
    '<!-- swarm-covered -->\nThe swarm did not start a worker on this issue.',  # the comment before #651
    '<!-- swarm-anything-new -->\nA later swarm note.',
])
def test_a_swarm_comment_by_tangentstorm_is_no_michal_comment(body):
    """#651: the swarm-covered comment, posted as tangentstorm, woke a false TRIAGE handoff."""
    from tangentswarm import webhook as W
    from test_webhook import comment
    (a,) = W.classify('issue_comment', comment(PTW, body, user={'login': W.MICHAL}, n=1007, is_pr=False))
    assert a.kind == 'skip' and a.why == "the swarm's own comment"
    assert W.ours(body)


# -- the pickers -----------------------------------------------------------------------------------

@pytest.fixture
def caps(monkeypatch):
    from tangentswarm import cursor_workers, slots
    monkeypatch.setattr(slots, 'MAX_CLAUDES', 10)
    monkeypatch.setattr(slots, 'NEW_SLOTS', 3)
    monkeypatch.setattr(slots, 'NEW_SLOTS_SHORT', 4)
    monkeypatch.setattr(cursor_workers, 'MAX_AGENTS', 2)
    return {'claudes': 10}


def world(kind):
    return {'mentions': mentions, 'none': Gh, 'cross': cross,
            'own': lambda: Gh({PTW: [pr(120, '', [closes(78)])]})}[kind]()


# (Backlog, open PRs, flag, expected START_CLAUDE picks, issues asked in Needs Input)
P4 = [
    ((78, 81), 'mentions', '1', [78, 81], []),       # a mention is no link (#651)
    ((78, 81, 82), 'none', '1', [78, 81], []),       # no open PR: as before (2 slots)
    ((78, 81, 82), 'cross', '1', [81, 82], [78]),    # a cross-repo closing PR: asked
    ((78,), 'cross', '1', [], [78]),                 # every issue in doubt
    ((78, 81, 82), 'cross', '0', [78, 81], []),      # flag off: no doubt, no read
]


@pytest.mark.parametrize('backlog,prs,flag,want,asked', P4)
def test_the_project_4_signal_asks_about_a_covered_issue(monkeypatch, caps, backlog, prs, flag, want, asked):
    from tangentswarm import advance as A, slots, spool
    from test_advance import CascadeGate
    monkeypatch.setenv('SWARM_COVERED', flag)
    gh = world(prs)
    monkeypatch.setattr(C, '_gh', gh)
    monkeypatch.setattr(slots, 'live_claudes', lambda: caps['claudes'] - 2)  # 2 Claude slots free
    out = []
    A.Cascade(g=CascadeGate(issues=[(n, board.BACKLOG) for n in backlog]), dry_run=False, out=out.append).signal({})
    reqs = sorted(json.loads(p.read_text())['issue'] for p in spool.SPOOL.glob('*.req.json'))
    assert reqs == want
    assert sorted(int(w.split('/')[-2]) for w, _ in gh.comments) == asked
    assert [k for k, col in gh.moves] == [f'{PTW}#{n}' for n in asked]
    if flag == '0':
        assert gh.calls == []


def test_the_project_4_signal_reads_no_open_prs_when_no_slot_is_free(monkeypatch, caps):
    from tangentswarm import advance as A, slots
    from test_advance import CascadeGate
    gh = cross()
    monkeypatch.setattr(C, '_gh', gh)
    monkeypatch.setattr(slots, 'live_claudes', lambda: caps['claudes'])
    A.Cascade(g=CascadeGate(issues=[(78, board.BACKLOG)]), dry_run=False, out=lambda s: None).signal({})
    assert gh.calls == []


def test_a_dry_project_4_signal_asks_nothing(monkeypatch, caps):
    from tangentswarm import advance as A, slots
    from test_advance import CascadeGate
    gh = cross()
    monkeypatch.setattr(C, '_gh', gh)
    monkeypatch.setattr(slots, 'live_claudes', lambda: caps['claudes'] - 2)
    out = []
    A.Cascade(g=CascadeGate(issues=[(78, board.BACKLOG), (81, board.BACKLOG)]), dry_run=True, out=out.append).signal({})
    assert gh.comments == [] and gh.moves == [] and any(f'{PTW}#78 skipped' in l for l in out)


# (Backlog, open PRs of platform, slots free, flag, expected picks, open-PR reads, asked)
P6 = [
    ((95, 96, 97), [pr(90, 'Closes tangentswarm #96', [closes(96, TS)])], 4, '1', [95, 97], True, [96]),
    ((95, 96, 97), [pr(90, 'Parts: tangentswarm #95, #96, #97', [closes(50)])], 4, '1', [95, 96, 97], True, []),
    ((95, 96, 97), [], 4, '1', [95, 96, 97], True, []),
    ((95, 96, 97), [pr(90, '', [closes(95, TS)])], 0, '1', [], False, []),           # no slot free: no read
    ((95, 96, 97), [pr(90, '', [closes(95, TS)])], 4, '0', [95, 96, 97], False, []),  # flag off: no read
]


@pytest.mark.parametrize('backlog,prs,free,flag,want,reads,asked', P6)
def test_the_project_6_pull_asks_about_a_covered_issue(monkeypatch, tmp_path, backlog, prs, free, flag, want,
                                                       reads, asked):
    from tangentswarm import p6cap, p6merge
    monkeypatch.setenv('SWARM_COVERED', flag)
    gh = Gh({PTW: prs})
    monkeypatch.setattr(C, '_gh', gh)
    launched = []
    res = p6merge.backlog_pull(board.for_repo(TS), gql=None, live=lambda: p6cap.LIVE_TARGET - free,
                               inflight=lambda: set(),
                               backlog=lambda: [{'number': n, 'repo': TS, 'title': f't{n}'} for n in backlog],
                               launch=lambda i: launched.append(i['number']), lock_path=tmp_path / 'pull.lock')
    assert launched == want and bool(gh.reads()) == reads
    assert gh.moves == [(f'{TS}#{n}', board.NEEDS_INPUT) for n in asked]
    if asked:
        assert len(res['covered']) == len(asked)


def test_the_project_6_pull_starts_an_answered_issue(monkeypatch, tmp_path):
    from tangentswarm import p6cap, p6merge
    gh = Gh({PTW: [pr(90, '', [closes(96, TS)])]})
    monkeypatch.setattr(C, '_gh', gh)
    launched = []

    def pull():
        return p6merge.backlog_pull(board.for_repo(TS), gql=None, live=lambda: p6cap.LIVE_TARGET - 4,
                                    inflight=lambda: set(),
                                    backlog=lambda: [{'number': 96, 'repo': TS, 'title': 't'}],
                                    launch=lambda i: launched.append(i['number']), lock_path=tmp_path / 'pull.lock')
    pull()
    assert launched == [] and gh.cards[f'{TS}#96'] == board.NEEDS_INPUT
    gh.cards[f'{TS}#96'] = board.BACKLOG  # the owner's answer
    res = pull()
    assert launched == [96] and res['covered'] == []


# -- the launchers ---------------------------------------------------------------------------------

def test_a_covered_project_6_issue_makes_nothing_and_drops_its_held_record(tmp_path, monkeypatch):
    from test_tslaunch import World
    from tangentswarm import tslaunch as L
    gh = Gh({PTW: [pr(90, '', [closes(98, TS)])]})
    monkeypatch.setattr(C, '_gh', gh)
    dropped = []
    monkeypatch.setattr(L, 'drop_held', lambda repo, n, path=None: dropped.append((repo, n)))
    w = World(tmp_path)
    with pytest.raises(C.Covered, match='asked the board owner'):
        w.launcher().run()
    assert w.writes() == [] and w.starts == [] and dropped == [(TS, 98)]
    assert gh.moves == [(f'{TS}#98', board.NEEDS_INPUT)]


def test_project_6_execute_logs_a_covered_issue_and_tells_methbot_nothing(tmp_path, monkeypatch):
    from tangentswarm import eventdb, tslaunch as L

    class Lz:
        agent = None

        def __init__(self, *a, **k):
            pass

        def run(self):
            raise C.Covered(f'{TS}#98: it may already have a PR: open PR {PTW}#90 closes this issue')
    told = []
    res = L.execute({'repo': TS, 'issue': 98, 'title': 't'}, launcher=Lz, tell=lambda x: told.append(x) or True)
    assert res['ok'] and 'may already have a PR' in res['covered'] and told == []
    assert [r['action'] for r in eventdb.store().rows("source='tslaunch'")] == ['covered']


def test_a_covered_platform_issue_makes_nothing(tmp_path, monkeypatch):
    from test_launcher import Run, gate
    from tangentswarm import launcher as L, slots
    gh = Gh({TS: [pr(522, '', [closes(412, PTW)])]})
    monkeypatch.setattr(C, '_gh', gh)
    run = Run()
    lz = L.Launcher(g=gate(), run=run, git_dir=tmp_path, launch=lambda *a, **k: pytest.fail('no start'))
    with pytest.raises(C.Covered):
        lz.launch(412, 'Board marks right and wrong')
    assert run.calls == [] and slots.load()['unstarted'] == {}
    assert gh.moves == [(f'{PTW}#412', board.NEEDS_INPUT)]


def test_platform_execute_frees_a_covered_issue_for_the_picker(monkeypatch):
    from tangentswarm import launcher as L, slots
    monkeypatch.setattr(C, '_gh', Gh({TS: [pr(522, '', [closes(412, PTW)])]}))
    slots.launch_mark([412])
    res = L.execute({'issue': 412, 'title': 't'})
    assert res['ok'] and 'may already have a PR' in res['covered'] and '412' not in slots.load()['launching']
