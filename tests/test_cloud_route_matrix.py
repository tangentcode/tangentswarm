"""tangentswarm #1030, the state matrix of the Backlog pull with cloud cards: the route of the card
(local Claude, a cloud route that is set up, one that is not, another local agent), the worker slots
(free or full) and the board (Project 6, or Project 4 with a staging column). A cloud card is
queued with no free slot; a local card never is; a board with staging is never pulled."""
import pytest

from tangentswarm import blockers, board, covered, p6cap, p6merge as M, tslaunch as L
from test_tslaunch import B6, TS

ROUTES = {'claude': ([], None), 'codex cloud': (['cloud'], 'codex'), 'claude cloud, not set up': (['cloud'], None),
          'old codex label, cloud': (['cloud', 'agent:codex'], None), 'codex, local': ([], 'codex')}


@pytest.mark.parametrize('slots_free', [True, False])
@pytest.mark.parametrize('b', [B6, board.DEFAULT], ids=['project 6', 'project 4'])
@pytest.mark.parametrize('route', ROUTES)
def test_the_pull_of_one_backlog_card(monkeypatch, route, b, slots_free):
    monkeypatch.setattr(B6, 'cloud_env', {TS: {'codex': 'env_1'}})
    monkeypatch.setattr(blockers, 'unblocked', lambda rows, repo, limit=None, **kw: list(rows))
    monkeypatch.setattr(covered, 'uncovered', lambda rows, repo, **kw: list(rows))
    labels, field = ROUTES[route]
    assert M.pull_all(None, boards=[b], read=lambda g, _: [dict(repo=TS, number=7, labels=labels, agent=field)],
                      live=lambda: p6cap.LIVE_TARGET - (1 if slots_free else 0), out=lambda s: None)
    want = b is B6 and (slots_free or route != 'claude')
    assert L.spooled() == ({(TS, 7)} if want else set())
    assert L.cloud_flying() == ({(TS, 7)} if want and route != 'claude' else set())


def test_an_agent_field_event_reads_the_card_again():
    """The kept Backlog (p6merge.cached_backlog) sees a changed Agent field at the next pull."""
    from tangentswarm import boardfold
    p = {'action': 'edited', 'projects_v2_item': {'node_id': 'I1', 'updated_at': '2026-12-30T10:00:00Z',
                                                  'content_type': 'Issue'},
         'changes': {'field_value': {'field_name': 'Agent', 'field_node_id': 'F_A', 'to': {'name': 'codex'}}}}
    assert [o['op'] for o in boardfold.ops_for('projects_v2_item', p, B6)] == ['item-read']


# -- tangentswarm #1029: the local pickup skips a card for the cloud or for another agent -------------
# card -> (labels, Agent field); the first two are local Claude cards

LOCAL = {'plain': ([], None), 'agent:claude': (['agent:claude'], None), 'field claude': ([], 'Claude')}
AWAY = {'cloud label': (['cloud'], None), 'agent label': (['agent:codex'], None), 'agent field': ([], 'codex'),
        'unknown agent': (['agent:grok'], None), 'two agents': (['agent:claude', 'agent:codex'], None),
        'cloud, field claude': (['cloud'], 'claude')}
CARDS = {**LOCAL, **AWAY}


def platform_node(n, labels, field):
    from test_slots import issue_nodes
    node, = issue_nodes([(n, board.BACKLOG, {'labels': labels})])
    return dict(node, agent={'name': field} if field else None)


class PlatformRun:
    """test_launcher.Run with the labels and the Agent field that a fresh read of the card gives. The
    first project item is a card on another board: its Agent field does not count."""

    def __init__(self, labels, field, **kw):
        from test_launcher import Run
        self.run, self.labels, self.field, self.read = Run(**kw), labels, field, []

    def __call__(self, argv, **k):
        import json
        r = self.run(argv, **k)
        if argv[:3] == ['gh', 'issue', 'view']:
            self.read.append(argv[3])
            r.stdout = json.dumps(self.labels)
        elif argv[:3] == ['gh', 'api', 'graphql']:
            r.stdout = json.dumps([{'project': {'id': 'OTHER'}, 'agent': {'name': 'gemini'}},
                                   {'project': {'id': board.DEFAULT.id},
                                    'agent': {'name': self.field} if self.field else None}])
        elif argv[:3] == ['gh', 'pr', 'view']:
            r.stdout = 'OPEN'
        return r


@pytest.mark.parametrize('card', CARDS)
def test_the_local_pull_of_project_6_takes_only_local_claude_cards(monkeypatch, card):
    monkeypatch.setattr(blockers, 'unblocked', lambda rows, repo, limit=None, **kw: list(rows))
    monkeypatch.setattr(covered, 'uncovered', lambda rows, repo, **kw: list(rows))
    labels, field = CARDS[card]
    got = M.backlog_pull(B6, None, backlog=lambda: [dict(repo=TS, number=7, labels=labels, agent=field)],
                         live=lambda: p6cap.LIVE_TARGET - 1)
    assert got['pulled'] == ([f'{TS}#7'] if card in LOCAL else [])


def test_a_bad_agent_name_does_not_stop_the_other_cloud_cards(monkeypatch):
    monkeypatch.setattr(B6, 'cloud_env', {TS: {'codex': 'env_1'}})
    monkeypatch.setattr(blockers, 'unblocked', lambda rows, repo, limit=None, **kw: list(rows))
    monkeypatch.setattr(covered, 'uncovered', lambda rows, repo, **kw: list(rows))
    rows = [dict(repo=TS, number=7, labels=['agent:grok'], agent=None),
            dict(repo=TS, number=8, labels=['cloud'], agent='codex')]
    assert M.cloud_pull(lambda: rows) == [f'{TS}#7', f'{TS}#8']
    assert L.cloud_flying() == {(TS, 7), (TS, 8)}  # neither takes a worker slot
    assert M.cloud_pull(lambda: rows) == []  # in flight: not queued twice


@pytest.mark.parametrize('card', CARDS)
def test_the_platform_picker_takes_only_local_claude_cards(card):
    from tangentswarm import slots
    snap = {'issues': [platform_node(7, *CARDS[card]), platform_node(8, [], None)], 'prs': []}
    assert [i['number'] for i in slots.backlog_issues(snap, prs={}, now=0)] == ([7, 8] if card in LOCAL else [8])


@pytest.mark.parametrize('card', CARDS)
def test_a_platform_launch_reads_the_card_again_and_makes_nothing_for_another_worker(tmp_path, monkeypatch, card):
    """The card changed after the pick (class 1). The launch claim goes (class 6)."""
    from tangentswarm import brief, launcher, slots
    from test_launcher import gate
    monkeypatch.setattr(brief, 'BRIEF_DIR', tmp_path / 'briefs')
    monkeypatch.setattr(brief, 'write_brief', lambda n, **k: None)
    monkeypatch.setattr(slots, 'capacity', lambda mine=0: (1, ''))
    run, real = PlatformRun(*CARDS[card]), launcher.Launcher
    monkeypatch.setattr(launcher, 'Launcher', lambda: real(g=gate(), run=run, git_dir=tmp_path,
                                                           launch=lambda *a, **k: ('held', {})))
    slots.launch_mark([412])
    out = launcher.execute({'issue': 412, 'title': 't'})
    made = [c for c in run.run.calls if c[:3] == ['gh', 'pr', 'create'] or 'push' in c]
    assert out['ok'] and '412' not in slots.load()['launching']
    if card in LOCAL:
        assert out['steps'][0] == 'worker agent claude' and made and slots.load()['unstarted']
    else:
        assert out['not_local'] and not made and not slots.load()['unstarted']


@pytest.mark.parametrize('issue', [412, None], ids=['launch', 'rework relay'])
@pytest.mark.parametrize('card', CARDS)
def test_a_held_platform_start_waits_while_its_card_asks_for_another_worker(tmp_path, card, issue):
    from tangentswarm import launcher, slots
    from test_launcher import gate
    started = []
    slots.unstarted_add(601, branch='b', brief='/b/601.txt', issue=issue)
    run = PlatformRun(*CARDS[card])
    lz = launcher.Launcher(g=gate(), run=run, git_dir=tmp_path, live=lambda branch: None,
                           launch=lambda *a, **k: started.append(a) or ('launched', {'window': 'w', 'pane': '%9'}))
    note = lz.start_existing(601, slots.load()['unstarted']['601'])
    assert run.read == [str(issue or 601)]
    if card in LOCAL:
        assert started and slots.load()['unstarted'] == {}
        return
    assert started == [] and note.startswith('no local worker start')
    assert 601 in slots.waiting()  # kept, and the sanity check counts it as a PR that waits
    run.labels, run.field = [], None
    lz.start_existing(601, slots.load()['unstarted']['601'])
    assert started and slots.load()['unstarted'] == {}


@pytest.mark.parametrize('repo', [TS, board.PLATFORM_REPO])
def test_the_sanity_check_does_not_flag_a_backlog_card(repo):
    from tangentswarm import sanity
    from test_sanity import issue
    assert sanity.check([issue(7, board.BACKLOG, repo=repo, b=board.for_repo(repo).number)], []) == []


def test_an_agent_field_event_makes_the_platform_snapshot_stale():
    from tangentswarm import boardcache

    def ops(kind, field='Agent'):
        return boardcache.ops_for('projects_v2_item', {
            'action': 'edited', 'projects_v2_item': {'node_id': 'I1', 'project_node_id': board.DEFAULT.id,
                                                     'content_type': kind},
            'changes': {'field_value': {'field_name': field, 'field_node_id': 'F_A', 'to': {'name': 'codex'}}}})
    assert ops('Issue') == [{'op': 'stale'}] and ops('PullRequest') == [] and ops('Issue', 'Runner') == []
    q = boardcache.query(boardcache.PRS, boardcache.ISSUES)
    assert q.count('name:"Agent"') == 1 and q.index('issues:') < q.index('name:"Agent"')
