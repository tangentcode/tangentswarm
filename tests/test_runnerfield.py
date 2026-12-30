"""tangentswarm #189: the Runner and Worker fields on the issue card and the PR card. No
network: GraphQL is a fake."""
import pytest

from tangentswarm import board, runnerfield as R

TS, PTW = 'tangentcode/tangentswarm', 'tangentcode/platform'


class Gql:
    """A fake project with Runner/Worker fields (or not), card items per repo#n, and a log of
    the field mutations."""

    def __init__(self, runner=True, worker=True, options=R.RUNNERS, items=None, fail_set=False):
        self.runner, self.worker, self.options = runner, worker, list(options)
        self.items = dict(items or {})  # 'repo#n' -> [(item id, project id)]
        self.fail_set, self.calls, self.sets, self.made = fail_set, [], [], []

    def __call__(self, q, **v):
        self.calls.append(q)
        if q == R.FIELDS_Q:
            nodes = [{'id': 'STATUS', 'name': 'Status', 'dataType': 'SINGLE_SELECT', 'options': []}]
            if self.runner:
                nodes.append({'id': 'F_RUN', 'name': 'Runner', 'dataType': 'SINGLE_SELECT',
                              'options': [{'id': f'O_{o}', 'name': o} for o in self.options]})
            if self.worker:
                nodes.append({'id': 'F_WRK', 'name': 'Worker', 'dataType': 'TEXT'})
            return {'node': {'fields': {'nodes': nodes}}}
        if q == R.ITEMS_Q:
            rows = self.items.get(f"{v['owner']}/{v['name']}#{v['n']}", [])
            return {'repository': {'issueOrPullRequest': {'projectItems': {'nodes': [
                {'id': i, 'project': {'id': p}} for i, p in rows]}}}}
        if q in (R.SET_OPTION_M, R.SET_TEXT_M):
            if self.fail_set:
                raise RuntimeError('HTTP 502')
            self.sets.append((v['i'], v['f'], v.get('o') or v.get('t')))
            return {}
        if q == R.CREATE_RUNNER_M:
            self.runner = True
            self.made.append('Runner')
            return {}
        if q == R.CREATE_WORKER_M:
            self.worker = True
            self.made.append('Worker')
            return {}
        raise AssertionError(q[:60])

    def field_reads(self):
        return self.calls.count(R.FIELDS_Q)


def test_runner_and_worker_go_on_the_issue_card_and_the_pr_card(tmp_path):
    g = Gql(items={f'{TS}#98': [('I98', 'P6'), ('X', 'P4')], f'{TS}#108': [('I108', 'P6')]})
    note = R.set_for(g, 'P6', TS, (98, 108), R.TMUX, 'agents:swarm-108-x', path=tmp_path / 'f.json')
    assert g.sets == [('I98', 'F_RUN', 'O_tmux'), ('I98', 'F_WRK', 'agents:swarm-108-x'),
                      ('I108', 'F_RUN', 'O_tmux'), ('I108', 'F_WRK', 'agents:swarm-108-x')]
    assert 'Runner tmux' in note and 'X' not in [s[0] for s in g.sets]  # never a card of another project


def test_the_field_ids_are_cached_per_project(tmp_path):
    """Quota: one field read per project per FIELDS_TTL; two projects do not collide (class 4)."""
    p = tmp_path / 'f.json'
    g = Gql()
    R.set_card(g, 'P6', 'I1', R.TMUX, path=p)
    R.set_card(g, 'P6', 'I2', R.CLOUD, path=p)
    assert g.field_reads() == 1
    R.set_card(g, 'P4', 'I3', R.TMUX, path=p)
    assert g.field_reads() == 2 and g.sets[1] == ('I2', 'F_RUN', 'O_cursor-cloud')


def test_a_board_without_the_fields_sets_nothing_and_says_so(tmp_path):
    p = tmp_path / 'f.json'
    g = Gql(runner=False, worker=False)
    note = R.set_card(g, 'P6', 'I1', R.TMUX, 'agents:w', path=p)
    assert g.sets == [] and 'no Runner or Worker field' in note
    R.set_card(g, 'P6', 'I1', R.TMUX, path=p)
    assert g.field_reads() == 2  # not cached: a field made meanwhile is seen
    g = Gql(options=('tmux',))
    assert 'no Runner option cursor-cloud' in R.set_card(g, 'P7', 'I1', R.CLOUD, path=p)


def test_a_failed_set_drops_the_cached_ids_and_the_launch_goes_on(tmp_path):
    """Class 3: a failed set is named in the note, never a success; the ids are read again."""
    p = tmp_path / 'f.json'
    g = Gql(items={f'{TS}#98': [('I98', 'P6')]}, fail_set=True)
    note = R.set_for(g, 'P6', TS, (98,), R.TMUX, 'agents:w', path=p)
    assert 'not set (RuntimeError: HTTP 502)' in note and 'Runner tmux' not in note
    g.fail_set = False
    R.set_for(g, 'P6', TS, (98,), R.TMUX, path=p)
    assert g.field_reads() == 2 and g.sets == [('I98', 'F_RUN', 'O_tmux')]


def test_an_unknown_runner_is_refused():
    with pytest.raises(ValueError):
        R.set_card(Gql(), 'P6', 'I1', 'laptop')


def test_ensure_makes_only_the_missing_fields(tmp_path):
    p = tmp_path / 'f.json'
    g = Gql(runner=False, worker=True)
    assert R.ensure(g, 'P6', path=p) == ['made Runner (tmux, cursor-cloud, codex-cloud, claude-cloud)', 'Worker exists']
    assert g.made == ['Runner']
    assert R.ensure(g, 'P6', path=p) == ['Runner exists', 'Worker exists'] and g.made == ['Runner']


# -- the launchers ----------------------------------------------------------------------------

def test_a_project_6_launch_sets_tmux_and_the_window_on_both_cards(tmp_path, monkeypatch):
    from test_tslaunch import World, SLUG
    B6 = board.for_repo(TS)
    monkeypatch.setenv('SWARM_RUNNER_FIELDS_CACHE', str(tmp_path / 'f.json'))
    g = Gql()

    class W(World):
        def gql(self, q, **v):
            if q in (R.FIELDS_Q, R.SET_OPTION_M, R.SET_TEXT_M):
                return g(q, **v)
            return super().gql(q, **v)
    w = W(tmp_path)
    notes = w.launcher().run()
    win = f'agents:swarm-108-{SLUG}'
    assert sorted(g.sets) == sorted([('PRITEM', 'F_RUN', 'O_tmux'), ('PRITEM', 'F_WRK', win),
                                     ('ISSUE98', 'F_RUN', 'O_tmux'), ('ISSUE98', 'F_WRK', win)])
    assert any(n.startswith('runner fields: #108: Runner tmux') for n in notes)
    assert B6.id  # the fields are set on the board's own project


def test_a_platform_launch_sets_tmux_and_the_window(tmp_path, monkeypatch):
    from test_launcher import Run, gate
    from tangentswarm import brief, launcher as L
    monkeypatch.setattr(brief, 'BRIEF_DIR', tmp_path / 'briefs')
    monkeypatch.setattr(brief, 'write_brief', lambda n, **k: None)
    monkeypatch.setenv('SWARM_RUNNER_FIELDS_CACHE', str(tmp_path / 'f.json'))
    g = Gql(items={f'{PTW}#412': [('ISSUEITEM', 'PROJ')], f'{PTW}#601': [('PRITEM', 'PROJ')]})
    gt = gate()
    base = gt['gql']
    gt['gql'] = lambda q, **v: g(q, **v) if q in (R.FIELDS_Q, R.ITEMS_Q, R.SET_OPTION_M, R.SET_TEXT_M) else base(q, **v)
    lz = L.Launcher(g=gt, run=Run(), git_dir=tmp_path,
                    launch=lambda branch, pr, brief: ('launched', {'window': f'mn-{pr}-{branch}', 'pane': '%9'}))
    lz.launch(412, 'Board marks right and wrong')
    win = 'agents:mn-601-board-marks-right-wrong'
    assert g.sets == [('ISSUEITEM', 'F_RUN', 'O_tmux'), ('ISSUEITEM', 'F_WRK', win),
                      ('PRITEM', 'F_RUN', 'O_tmux'), ('PRITEM', 'F_WRK', win)]


def test_a_cloud_launch_sets_cursor_cloud_then_the_agent_page(tmp_path, monkeypatch):
    from test_launcher import Run, gate
    from tangentswarm import brief, cursor_workers, launcher as L, slots
    monkeypatch.setattr(brief, 'BRIEF_DIR', tmp_path / 'briefs')
    monkeypatch.setattr(brief, 'write_brief', lambda n, **k: None)
    monkeypatch.setenv('SWARM_RUNNER_FIELDS_CACHE', str(tmp_path / 'f.json'))
    g = Gql(items={f'{PTW}#412': [('ISSUEITEM', 'PROJ')], f'{PTW}#601': [('PRITEM', 'PROJ')]})
    gt = gate()
    base = gt['gql']
    gt['gql'] = lambda q, **v: g(q, **v) if q in (R.FIELDS_Q, R.ITEMS_Q, R.SET_OPTION_M, R.SET_TEXT_M) else base(q, **v)

    def cloud(pr, branch, issue, path):
        with slots.update() as d:
            d.setdefault('cursor', {})[str(pr)] = {'agent': 'bc-1', 'status': 'CREATING',
                                                   'url': 'https://cursor.com/agents?id=bc-1'}
        return f"cloud worker bc-1 started on #{pr}"
    lz = L.Launcher(g=gt, run=Run(), git_dir=tmp_path, cloud=cloud)
    steps = lz.launch(412, 'Board marks right and wrong', cloud=True)
    assert g.sets == [('ISSUEITEM', 'F_RUN', 'O_cursor-cloud'), ('PRITEM', 'F_RUN', 'O_cursor-cloud'),
                      ('ISSUEITEM', 'F_RUN', 'O_cursor-cloud'), ('ISSUEITEM', 'F_WRK', 'https://cursor.com/agents?id=bc-1'),
                      ('PRITEM', 'F_RUN', 'O_cursor-cloud'), ('PRITEM', 'F_WRK', 'https://cursor.com/agents?id=bc-1')]
    assert 'Worker https://cursor.com/agents?id=bc-1' in steps[-1]
    assert cursor_workers.record(601)['agent'] == 'bc-1'
