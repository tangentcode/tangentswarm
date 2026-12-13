"""tangentswarm #517: no worker starts on an issue that an open PR may already do, through an
umbrella issue, a sub-issue link or a mention in a body. No network: gh is a fake."""
import json

import pytest

from tangentswarm import board, covered as C

TS, PTW, METH = 'tangentcode/tangentswarm', 'tangentcode/platform', 'tangentcode/methodology'
REPOS = (PTW, TS, METH)


def umbrella(n, body='', subs=(), repo=PTW):
    """An issue that a PR closes: its body and its sub-issues [(repo, n)]."""
    return {'number': n, 'body': body, 'repository': {'nameWithOwner': repo},
            'subIssues': {'nodes': [{'number': s, 'repository': {'nameWithOwner': r}} for r, s in subs]}}


def pr(n, body='', closes=()):
    return {'number': n, 'body': body, 'closingIssuesReferences': {'nodes': list(closes)}}


class Gh:
    """Fake gh: the GraphQL read of a repo's open PRs ({repo: [PR nodes]}, one page each
    unless page is set), the labels of an issue ({'owner/repo#n': [names]}), and the REST
    comment post."""

    def __init__(self, prs=None, labels=None, fail=None, comment_fail=None, page=None):
        self.prs, self.labels, self.fail = dict(prs or {}), dict(labels or {}), fail
        self.comment_fail, self.page, self.calls, self.comments = comment_fail, page, [], []

    def __call__(self, argv):
        self.calls.append(argv)
        if argv[:3] == ['gh', 'api', 'graphql']:
            if self.fail:
                raise RuntimeError(self.fail)
            v = dict(a.split('=', 1) for a in argv[4::2])
            repo = f"{v['owner']}/{v['name']}"
            nodes, at = self.prs.get(repo, []), int(v.get('c') or 0)
            size = self.page or max(len(nodes), 1)
            r = {'pullRequests': {'nodes': nodes[at:at + size],
                                  'pageInfo': {'hasNextPage': at + size < len(nodes), 'endCursor': str(at + size)}}}
            if 'n' in v:
                assert 'issue(number:$n)' in v['query']
                r['issue'] = {'labels': {'nodes': [{'name': x} for x in self.labels.get(f"{repo}#{v['n']}", [])]}}
            return json.dumps({'data': {'repository': r}})
        assert argv[:4] == ['gh', 'api', '-X', 'POST'] and argv[4].endswith('/comments'), argv
        if self.comment_fail:
            raise RuntimeError(self.comment_fail)
        self.comments.append((argv[4], next(a[len('body='):] for a in argv if a.startswith('body='))))
        return 'https://github.com/x/y/issues/1#issuecomment-1'

    def reads(self, repo=None):
        return len([a for a in self.calls if a[:3] == ['gh', 'api', 'graphql']
                    and (repo is None or f"name={repo.split('/')[1]}" in a)])


def incident():
    """2026-12-13: platform PR #116 closes only #918 and names #78, #79 and #80."""
    return Gh({PTW: [pr(116, 'Closes #918\n\nThis also does #78, #79 and #80.', [umbrella(918)])]})


# -- the issues a body names ----------------------------------------------------------------------

@pytest.mark.parametrize('body,want', [
    ('Does #78.', [f'{PTW}#78']),
    ('Does tangentcode/tangentswarm#7 and https://github.com/tangentcode/methodology/issues/9.', [f'{TS}#7', f'{METH}#9']),
    ('See tangentswarm #517 for the cause.', [f'{TS}#517']),
    ('Part of the work: tangentswarm #78, #79 and #80; also #5', [f'{TS}#78', f'{TS}#79', f'{TS}#80', f'{PTW}#5']),
    ('Does #78.\nDoes #78 again.', [f'{PTW}#78']),
    ('`#78` and\n```\n#79\n```\n<!-- #80 -->', []),
    ('Blocked by #78\nDepends on #79\nBuilds on #80\nFollow-up: #81\nDoes #82', [f'{PTW}#82']),
    ('abc#78 &#39; x/y/z#5 color #fff', []),
    ('https://github.com/tangentcode/platform/pull/116', []),
    ('', []),
    (None, []),
])
def test_named_reads_each_form_of_an_issue_reference(body, want):
    assert C.named(body, PTW, REPOS) == want


def test_links_gives_each_kind_of_link_with_its_pr():
    got = C.links([pr(116, 'Closes #918. Does #78.', [
        umbrella(918, 'Tracks #79 and tangentswarm #5', subs=[(PTW, 80), (TS, 6)])])], PTW, REPOS)
    assert got['closes'] == {f'{PTW}#918': [f'{PTW}#116']}
    link = got['links']
    assert link[f'{PTW}#78'] == [{'pr': f'{PTW}#116', 'how': C.NAMED, 'via': None}]
    assert link[f'{PTW}#79'] == [{'pr': f'{PTW}#116', 'how': C.TRACKED, 'via': f'{PTW}#918'}]
    assert link[f'{PTW}#80'] == [{'pr': f'{PTW}#116', 'how': C.SUB, 'via': f'{PTW}#918'}]
    assert link[f'{TS}#5'][0]['how'] == C.TRACKED and link[f'{TS}#6'][0]['how'] == C.SUB


# -- each rule -------------------------------------------------------------------------------------

def test_the_incident_an_issue_the_pr_body_names_is_not_started(tmp_path):
    gh = incident()
    for n in (78, 79, 80):
        why, found = C.why_covered(PTW, n, labels=(), sh=gh, path=tmp_path / 'c.json', scan=(PTW,))
        assert f'the body of open PR {PTW}#116 names this issue' in why and C.is_mention(found)
    assert C.why_covered(PTW, 81, labels=(), sh=gh, path=tmp_path / 'c.json', scan=(PTW,)) == ('', [])


def test_an_issue_that_the_umbrella_issue_names_is_not_started(tmp_path):
    gh = Gh({PTW: [pr(116, 'Closes #918', [umbrella(918, 'The parts: #78 and #79')])]})
    why, found = C.why_covered(PTW, 78, labels=(), sh=gh, path=tmp_path / 'c.json', scan=(PTW,))
    assert f'open PR {PTW}#116 closes {PTW}#918, and {PTW}#918 names this issue' in why
    assert C.is_mention(found)


def test_a_sub_issue_of_an_issue_the_pr_closes_is_not_started_and_is_no_mention(tmp_path):
    gh = Gh({PTW: [pr(116, 'Closes #918', [umbrella(918, subs=[(PTW, 78)])])]})
    why, found = C.why_covered(PTW, 78, labels=(), sh=gh, path=tmp_path / 'c.json', scan=(PTW,))
    assert f'this issue is a sub-issue of {PTW}#918' in why and not C.is_mention(found)


def test_an_issue_with_its_own_pr_is_left_to_the_code_that_handles_it(tmp_path):
    """A PR that closes the issue is its own PR (a launch that runs again, a draft): no hold
    from this check, also when another PR names the issue."""
    gh = Gh({PTW: [pr(116, 'Does #78', [umbrella(918)]), pr(120, 'Closes #78', [umbrella(78)])]})
    assert C.why_covered(PTW, 78, labels=(), sh=gh, path=tmp_path / 'c.json', scan=(PTW,)) == ('', [])
    C.check(PTW, 78, sh=gh, path=tmp_path / 'c.json', scan=(PTW,))  # no raise


def test_the_override_label_starts_the_issue_anyway(tmp_path):
    gh = incident()
    p = tmp_path / 'c.json'
    assert C.why_covered(PTW, 78, labels=[C.LABEL.upper()], sh=gh, path=p, scan=(PTW,)) == ('', [])
    assert gh.reads() == 0  # known from the labels: no read
    gh.labels[f'{PTW}#78'] = [C.LABEL]
    C.check(PTW, 78, sh=gh, path=p, scan=(PTW,))  # the launch reads the labels itself: no raise
    with pytest.raises(C.Covered):
        C.check(PTW, 79, sh=gh, path=p, scan=(PTW,))


class FailFor(Gh):
    """Gh whose read of the repos in bad fails."""

    def __init__(self, bad, why='HTTP 502', **kw):
        super().__init__(**kw)
        self.bad, self.why = set(bad), why

    def __call__(self, argv):
        if argv[:3] == ['gh', 'api', 'graphql'] and any(f"name={r.split('/')[1]}" in argv for r in self.bad):
            self.calls.append(argv)
            raise RuntimeError(self.why)
        return super().__call__(argv)


def test_the_label_read_at_launch_starts_the_issue_when_another_repo_cannot_be_read(tmp_path):
    """Codex on PR #522: the picker has the labels and lets the issue through without a read.
    The launcher reads the labels; a failed read of another repo must not hold the launch then,
    or the issue is queued each pass and never starts."""
    p = tmp_path / 'c.json'
    gh = FailFor({TS, METH}, prs={PTW: [pr(116, 'Does #78')]}, labels={f'{PTW}#78': [C.LABEL]})
    assert C.why_covered(PTW, 78, labels=[C.LABEL], sh=gh, path=p, scan=REPOS) == ('', [])  # the picker
    C.check(PTW, 78, sh=gh, path=p, scan=REPOS)  # the launcher: no raise
    C.check(PTW, 78, sh=gh, path=p, scan=(TS, METH, PTW))  # also when the scan lists its repo last
    assert gh.reads(TS) == 0  # the label ends the scan
    with pytest.raises(C.Covered, match='could not be read'):  # without the label the failure holds
        C.check(PTW, 79, sh=gh, path=p, scan=REPOS)


def test_its_own_pr_starts_the_issue_when_another_repo_cannot_be_read(tmp_path):
    """The same class: the own-PR rule holds in any scan order, also after a failed read."""
    gh = FailFor({TS}, prs={PTW: [pr(120, 'Closes #78', [umbrella(78)])]})
    for scan in (REPOS, (TS, METH, PTW)):
        assert C.why_covered(PTW, 78, labels=(), sh=gh, path=tmp_path / 'c.json', scan=scan, memo={}) == ('', [])
        C.check(PTW, 78, sh=gh, path=tmp_path / 'c.json', scan=scan)
    own_pr_elsewhere = FailFor({PTW}, prs={TS: [pr(522, 'Closes tangentcode/platform#78', [umbrella(78)])]})
    assert C.why_covered(PTW, 78, labels=(), sh=own_pr_elsewhere, path=tmp_path / 'd.json', scan=REPOS) == ('', [])


def test_a_failed_read_of_another_repo_still_holds_an_issue_with_no_such_fact(tmp_path):
    gh = FailFor({METH}, prs={PTW: []})
    why, found = C.why_covered(PTW, 78, labels=(), sh=gh, path=tmp_path / 'c.json', scan=REPOS)
    assert 'could not be read' in why and found == [] and gh.reads(TS) == 1  # the scan went on past PTW
    unknown = FailFor({PTW}, labels={f'{PTW}#78': [C.LABEL]})
    with pytest.raises(C.Covered, match='could not be read'):  # the labels were not read: held
        C.check(PTW, 78, sh=unknown, path=tmp_path / 'c.json', scan=REPOS)
    assert unknown.reads(TS) == 0
    limited = FailFor({TS}, why='API rate limit exceeded')
    with pytest.raises(C.Covered, match='could not be read'):
        C.check(PTW, 78, sh=limited, path=tmp_path / 'c.json', scan=(PTW, TS, METH))
    assert limited.reads(METH) == 0  # the quota is out: no read after it


def test_a_pr_in_another_swarm_repo_covers_the_issue_by_its_qualified_name(tmp_path):
    gh = Gh({TS: [pr(522, 'Closes #517. Also does platform #78.', [umbrella(517, repo=TS)])]})
    why, _ = C.why_covered(PTW, 78, labels=(), sh=gh, path=tmp_path / 'c.json', scan=REPOS)
    assert f'the body of open PR {TS}#522 names this issue' in why


def test_the_same_number_in_two_repos_does_not_collide(tmp_path):
    """Class 4: links and the cache are keyed by owner/repo#n."""
    gh = Gh({TS: [pr(522, 'Does #78', [umbrella(517, repo=TS)])]})
    p = tmp_path / 'c.json'
    assert C.why_covered(TS, 78, labels=(), sh=gh, path=p, scan=REPOS)[0]
    assert C.why_covered(PTW, 78, labels=(), sh=gh, path=p, scan=REPOS) == ('', [])
    assert set(json.loads(p.read_text())['repos']) == set(REPOS)


def test_every_page_of_open_prs_is_read(tmp_path):
    gh = Gh({PTW: [pr(100 + k) for k in range(4)] + [pr(116, 'Does #78')]}, page=2)
    assert C.why_covered(PTW, 78, labels=(), sh=gh, path=tmp_path / 'c.json', scan=(PTW,))[0]
    assert gh.reads() == 3


# -- stale state, the lock, the outcome --------------------------------------------------------

def test_the_pickers_read_through_the_cache_and_the_launch_reads_fresh(tmp_path):
    """Class 1: the PR body got the mention after the pick read; the launch reads again."""
    p = tmp_path / 'c.json'
    gh = Gh({PTW: [pr(116, 'Closes #918', [umbrella(918)])]})
    assert C.why_covered(PTW, 78, labels=(), sh=gh, path=p, now=100, scan=(PTW,)) == ('', [])
    gh.prs[PTW] = [pr(116, 'Closes #918. Does #78.', [umbrella(918)])]
    assert C.why_covered(PTW, 78, labels=(), sh=gh, path=p, now=101, scan=(PTW,)) == ('', []) and gh.reads() == 1
    with pytest.raises(C.Covered, match=f'{PTW}#78: it may already have a PR'):
        C.check(PTW, 78, sh=gh, path=p, scan=(PTW,))
    assert gh.reads() == 2


def test_an_old_cache_entry_is_read_again(tmp_path):
    p = tmp_path / 'c.json'
    gh = Gh({PTW: []})
    assert C.why_covered(PTW, 78, labels=(), sh=gh, path=p, now=100, scan=(PTW,)) == ('', [])
    gh.prs[PTW] = [pr(116, 'Does #78')]
    assert C.why_covered(PTW, 78, labels=(), sh=gh, path=p, now=100 + C.TTL + 1, scan=(PTW,))[0]


def test_an_older_read_never_replaces_a_newer_one(tmp_path):
    """Class 5: a slow read that ends after a newer one is not written over it."""
    p = tmp_path / 'c.json'
    C.repo_links(PTW, sh=Gh({PTW: [pr(116, 'Does #78')]}), max_age=0, path=p, now=200)
    C.repo_links(PTW, sh=Gh({PTW: []}), max_age=0, path=p, now=100)
    assert json.loads(p.read_text())['repos'][PTW]['at'] == 200
    assert C.why_covered(PTW, 78, labels=(), sh=Gh(fail='no read'), path=p, now=201, scan=(PTW,))[0].startswith('it may')


def test_two_writers_keep_both_entries(tmp_path):
    """Class 2: each write is a read-modify-write under the lock; the record of one repo and
    the note record stay when another repo is written."""
    p = tmp_path / 'c.json'
    gh = incident()
    found = C.find(PTW, 78, labels=(), sh=gh, path=p, now=100, scan=(PTW,))
    assert C.note(PTW, 78, found, sh=gh, path=p, now=100)
    C.repo_links(TS, sh=Gh(), path=p, now=100)
    d = json.loads(p.read_text())
    assert set(d['repos']) == {PTW, TS} and set(d['noted']) == {f'{PTW}#78'}


def test_a_failed_read_holds_for_this_pass_and_is_not_cached(tmp_path):
    p = tmp_path / 'c.json'
    why, found = C.why_covered(PTW, 78, labels=(), sh=Gh(fail='HTTP 502'), path=p, scan=(PTW,))
    assert 'could not be read' in why and found == [] and not p.exists()
    with pytest.raises(C.Covered, match='could not be read'):
        C.check(PTW, 78, sh=Gh(fail='HTTP 502'), path=p, scan=(PTW,))
    assert C.why_covered(PTW, 78, labels=(), sh=Gh(), path=p, scan=(PTW,)) == ('', [])


def test_the_flag_turns_the_checks_off(monkeypatch, tmp_path):
    monkeypatch.setenv('SWARM_COVERED', '0')
    gh = incident()
    C.check(PTW, 78, sh=gh, path=tmp_path / 'c.json', scan=(PTW,))
    assert gh.calls == []


# -- the note for the board owner ----------------------------------------------------------------

def issues(*numbers, repo=PTW, labels=()):
    return [{'number': n, 'repo': repo, 'labels': list(labels)} for n in numbers]


def test_a_mention_leaves_the_issue_and_posts_one_comment_that_names_the_pr(tmp_path):
    gh, p, out = incident(), tmp_path / 'c.json', []
    got = C.uncovered(issues(77, 78, 81), lambda i: i['repo'], sh=gh, path=p, out=out.append, scan=(PTW,))
    assert [i['number'] for i in got] == [77, 81] and gh.reads() == 1  # one read for the pass
    assert len(out) == 1 and f'pick: {PTW}#78 skipped: it may already have a PR' in out[0]
    (where, body), = gh.comments
    assert where == f'repos/{PTW}/issues/78/comments'
    assert body.startswith(C.MARK) and f'{PTW}#116' in body and f'`{C.LABEL}`' in body
    C.uncovered(issues(77, 78, 81), lambda i: i['repo'], sh=gh, path=p, scan=(PTW,))
    assert len(gh.comments) == 1  # the next pass: no second comment


def test_a_failed_comment_is_not_recorded_and_the_next_pass_posts_it(tmp_path):
    """Class 3: the note is recorded only after the comment is posted."""
    gh, p, out = incident(), tmp_path / 'c.json', []
    gh.comment_fail = 'HTTP 500'
    got = C.uncovered(issues(78), lambda i: i['repo'], sh=gh, path=p, out=out.append, scan=(PTW,))
    assert got == [] and 'was not posted' in out[0]  # still not started
    assert json.loads(p.read_text())['noted'] == {}
    gh.comment_fail = None
    C.uncovered(issues(78), lambda i: i['repo'], sh=gh, path=p, scan=(PTW,))
    assert len(gh.comments) == 1 and json.loads(p.read_text())['noted'][f'{PTW}#78']['prs'] == [f'{PTW}#116']


def test_a_new_pr_gets_a_new_comment_and_a_dry_run_or_a_hard_link_gets_none(tmp_path):
    gh, p = incident(), tmp_path / 'c.json'
    C.uncovered(issues(78), lambda i: i['repo'], sh=gh, path=p, now=100, scan=(PTW,), tell=False)
    assert gh.comments == []  # a dry run posts nothing
    C.uncovered(issues(78), lambda i: i['repo'], sh=gh, path=p, now=100, scan=(PTW,))
    gh.prs[PTW].append(pr(130, 'Does #78'))
    C.uncovered(issues(78), lambda i: i['repo'], sh=gh, path=p, now=100 + C.TTL + 1, scan=(PTW,))
    assert len(gh.comments) == 2 and f'{PTW}#130' in gh.comments[1][1]
    hard = Gh({PTW: [pr(116, 'Closes #918', [umbrella(918, subs=[(PTW, 78)])])]})
    assert C.uncovered(issues(78), lambda i: i['repo'], sh=hard, path=tmp_path / 'h.json', scan=(PTW,)) == []
    assert hard.comments == []  # a sub-issue is taken: nothing for the owner to decide


def test_a_rate_limit_stops_the_scan(tmp_path):
    gh, out = Gh(fail='API rate limit exceeded'), []
    got = C.uncovered(issues(1, 2, 3), lambda i: i['repo'], sh=gh, path=tmp_path / 'c.json', out=out.append,
                      scan=(PTW,))
    assert got == [] and gh.reads() == 1 and '3 issue(s) wait for the next pass' in out[0]
    with pytest.raises(C.Covered, match='could not be read'):  # the launch holds, never crashes
        C.check(PTW, 1, sh=gh, path=tmp_path / 'c.json', scan=(PTW,))


# -- the pickers -----------------------------------------------------------------------------------

@pytest.fixture
def caps(monkeypatch):
    from tangentswarm import cursor_workers, slots
    monkeypatch.setattr(slots, 'MAX_CLAUDES', 10)
    monkeypatch.setattr(slots, 'NEW_SLOTS', 3)
    monkeypatch.setattr(slots, 'NEW_SLOTS_SHORT', 4)
    monkeypatch.setattr(cursor_workers, 'MAX_AGENTS', 2)
    return {'claudes': 10}


# (Backlog, open PRs, flag, expected START_CLAUDE picks, issues with a comment)
P4 = [
    ((78, 79, 80, 81), 'incident', '1', [81], [78, 79, 80]),          # the incident: only #81 starts
    ((78, 81, 82), 'none', '1', [78, 81], []),                        # no open PR: as before
    ((78, 81, 82), 'sub', '1', [81, 82], []),                         # a sub-issue: skipped, no comment
    ((78, 79, 80), 'incident', '1', [], [78, 79, 80]),                # every issue covered
    ((78, 81, 82), 'incident', '0', [78, 81], []),                    # flag off: no hold, no read
]


def world(kind):
    return {'incident': incident, 'none': Gh,
            'sub': lambda: Gh({PTW: [pr(116, 'Closes #918', [umbrella(918, subs=[(PTW, 78)])])]})}[kind]()


@pytest.mark.parametrize('backlog,prs,flag,want,noted', P4)
def test_the_project_4_signal_skips_a_covered_issue(monkeypatch, caps, backlog, prs, flag, want, noted):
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
    assert sorted(int(w.split('/')[-2]) for w, _ in gh.comments) == noted
    if flag == '0':
        assert gh.calls == []
    elif prs != 'none':
        assert any(f'{PTW}#78 skipped: it may already have a PR' in l for l in out), out


def test_the_project_4_signal_reads_no_open_prs_when_no_slot_is_free(monkeypatch, caps):
    from tangentswarm import advance as A, slots
    from test_advance import CascadeGate
    gh = incident()
    monkeypatch.setattr(C, '_gh', gh)
    monkeypatch.setattr(slots, 'live_claudes', lambda: caps['claudes'])
    A.Cascade(g=CascadeGate(issues=[(78, board.BACKLOG)]), dry_run=False, out=lambda s: None).signal({})
    assert gh.calls == []


def test_a_dry_project_4_signal_posts_no_comment(monkeypatch, caps):
    from tangentswarm import advance as A, slots
    from test_advance import CascadeGate
    gh = incident()
    monkeypatch.setattr(C, '_gh', gh)
    monkeypatch.setattr(slots, 'live_claudes', lambda: caps['claudes'] - 2)
    out = []
    A.Cascade(g=CascadeGate(issues=[(78, board.BACKLOG), (81, board.BACKLOG)]), dry_run=True, out=out.append).signal({})
    assert gh.comments == [] and any(f'{PTW}#78 skipped' in l for l in out)


# (Backlog, open PRs of tangentswarm, slots free, flag, expected picks, open-PR reads)
P6 = [
    ((95, 96, 97), [pr(90, 'Closes #50. Does #96.', [umbrella(50, repo=TS)])], 4, '1', [95, 97], True),
    ((95, 96, 97), [pr(90, 'Closes #50', [umbrella(50, 'Parts: #95, #96, #97', repo=TS)])], 4, '1', [], True),
    ((95, 96, 97), [], 4, '1', [95, 96, 97], True),
    ((95, 96, 97), [pr(90, 'Does #95')], 0, '1', [], False),          # no slot free: no read
    ((95, 96, 97), [pr(90, 'Does #95')], 4, '0', [95, 96, 97], False),  # flag off: no hold, no read
]


@pytest.mark.parametrize('backlog,prs,free,flag,want,reads', P6)
def test_the_project_6_pull_skips_a_covered_issue(monkeypatch, tmp_path, backlog, prs, free, flag, want, reads):
    from tangentswarm import p6cap, p6merge
    monkeypatch.setenv('SWARM_COVERED', flag)
    gh = Gh({TS: prs})
    monkeypatch.setattr(C, '_gh', gh)
    launched = []
    res = p6merge.backlog_pull(board.for_repo(TS), gql=None, live=lambda: p6cap.LIVE_TARGET - free,
                               inflight=lambda: set(),
                               backlog=lambda: [{'number': n, 'repo': TS, 'title': f't{n}'} for n in backlog],
                               launch=lambda i: launched.append(i['number']), lock_path=tmp_path / 'pull.lock')
    assert launched == want and bool(gh.reads()) == reads
    if reads and prs and not want:
        assert 'may have a PR' in res['note'] and len(res['covered']) == len(backlog)


# -- the launchers ---------------------------------------------------------------------------------

def test_a_covered_project_6_issue_makes_nothing_and_drops_its_held_record(tmp_path, monkeypatch):
    from test_p6launch import World
    from tangentswarm import p6launch as L
    monkeypatch.setattr(C, '_gh', Gh({TS: [pr(90, 'Closes #50. Does #98.', [umbrella(50, repo=TS)])]}))
    dropped = []
    monkeypatch.setattr(L, 'drop_held', lambda repo, n, path=None: dropped.append((repo, n)))
    w = World(tmp_path)
    with pytest.raises(C.Covered):
        w.launcher().run()
    assert w.writes() == [] and w.starts == [] and dropped == [(TS, 98)]


def test_project_6_execute_logs_a_covered_issue_and_tells_methbot_nothing(tmp_path, monkeypatch):
    from tangentswarm import eventdb, p6launch as L

    class Lz:
        agent = None

        def __init__(self, *a, **k):
            pass

        def run(self):
            raise C.Covered(f'{TS}#98: it may already have a PR: the body of open PR {TS}#90 names this issue')
    told = []
    res = L.execute({'repo': TS, 'issue': 98, 'title': 't'}, launcher=Lz, tell=lambda x: told.append(x) or True)
    assert res['ok'] and 'may already have a PR' in res['covered'] and told == []
    assert [r['action'] for r in eventdb.store().rows("source='p6launch'")] == ['covered']


def test_a_covered_platform_issue_makes_nothing(tmp_path, monkeypatch):
    from test_launcher import Run, gate
    from tangentswarm import launcher as L, slots
    monkeypatch.setattr(C, '_gh', Gh({PTW: [pr(116, 'Closes #918. Does #412.', [umbrella(918)])]}))
    run = Run()
    lz = L.Launcher(g=gate(), run=run, git_dir=tmp_path, launch=lambda *a, **k: pytest.fail('no start'))
    with pytest.raises(C.Covered):
        lz.launch(412, 'Board marks right and wrong')
    assert run.calls == [] and slots.load()['unstarted'] == {}


def test_platform_execute_frees_a_covered_issue_for_the_picker(monkeypatch):
    from tangentswarm import launcher as L, slots
    monkeypatch.setattr(C, '_gh', Gh({PTW: [pr(116, 'Closes #918. Does #412.', [umbrella(918)])]}))
    slots.launch_mark([412])
    res = L.execute({'issue': 412, 'title': 't'})
    assert res['ok'] and 'may already have a PR' in res['covered'] and '412' not in slots.load()['launching']
