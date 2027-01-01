"""tangentswarm #1030: Codex cloud and Claude cloud workers of the swarm-flow boards. Every process,
GitHub call and vendor CLI is a fake: no network."""
import json
import subprocess
import threading

import pytest

from tangentswarm import alerts, board, cloudworkers as C, donelabels, p6cap, p6merge as M, parking, promoted, slots, \
    spool, sweep, tslaunch as L, workeragent as W
from test_tslaunch import B6, METH, SLUG, TS, World

T1 = '6b355999-2a70-83e9-b043-b88a849530e5'
S1 = 'session_01AbC'
H0, H1 = 'a' * 40, 'b' * 40
PR = 108
KEY = f'{TS}#{PR}'


def ev(**kw):
    return json.dumps(kw) + '\n'


STARTED = ev(type='thread.started', thread_id=T1)
DONE = ev(type='turn.completed')


def say(text):
    return ev(type='item.completed', item={'type': 'agent_message', 'text': text})


class Host:
    """The vendor CLIs, systemd and GitHub in memory. log: what the next codex run writes."""

    def __init__(self, log=STARTED, alive=True):
        self.t, self.log, self.up = 1000.0, log, alive
        self.spawns, self.calls, self.posts, self.asked, self.dones, self.told = [], [], [], [], [], []
        self.pr = dict(state='open', draft=True, head=H0, updated='u0')
        self.answer = (0, json.dumps(dict(ok=True, session_id=S1, url='https://claude.ai/code/' + S1)), '')
        self.comments, self.fail = '', {}

    def _may(self, what):
        if self.fail.get(what):
            raise self.fail[what]

    def spawn(self, unit, argv, base, cwd):
        self._may('spawn')
        self.spawns.append((argv[1:], open(f'{base}.in').read()))
        self.base = base
        self.write(self.log)

    def write(self, text, err=''):
        with open(f'{self.base}.jsonl', 'a') as f:
            f.write(text)
        with open(f'{self.base}.err', 'a') as f:
            f.write(err)

    def end(self, *lines, err=''):
        self.write(''.join(lines), err)
        self.up = False

    def alive(self, unit):
        self._may('alive')
        return self.up

    def call(self, argv, text, cwd):
        self._may('call')
        self.calls.append((argv[1:], text))
        return self.answer

    def sh(self, argv):
        if '-X' in argv:
            self._may('post')
            self.posts.append((argv[4], argv[6]))
            return 'url'
        if argv[2].startswith('repos/') and '/pulls/' in argv[2]:
            return json.dumps(self.pr)
        return self.comments

    def cwd(self, repo):
        return '/ver/' + repo

    def sleep(self, s):
        self.t += s

    def now(self):
        return self.t

    def ask(self, repo, n, q):
        self._may('ask')
        self.asked.append((repo, n, q))
        return 'handed on'

    def done(self, repo, n, head):
        self._may('done')
        self.dones.append((repo, n, head))
        return 'it waits for review'

    def tell_owner(self, repo, n, head, name, reason):
        self._may('owner')
        self.told.append((repo, n, reason))


@pytest.fixture(autouse=True)
def bins(monkeypatch, tmp_path):
    monkeypatch.setattr(C, 'binary', lambda agent: '/bin/' + agent)
    monkeypatch.setattr(alerts, 'STATE', tmp_path / 'watch' / 'state.json')


def codex(h, repo=TS, **kw):
    return C.start(repo, PR, 'b1', 98, 'codex', 'env_1', 'THE BRIEF', host=h, **kw)


def claude(h, repo=TS):
    return C.start(repo, PR, 'b1', 98, 'claude', 'ccpool_1', 'THE BRIEF', host=h)


# -- the route ---------------------------------------------------------------------------------

@pytest.mark.parametrize('labels, field, want', [
    ([], None, ('claude', False)),
    (['cloud'], None, ('claude', True)),
    (['Cloud'], 'Codex', ('codex', True)),
    ([], 'codex', ('codex', False)),
    (['cloud', 'agent:codex'], None, ('codex', True)),       # the old label is the fallback
    (['cloud', 'agent:gemini'], 'codex', ('codex', True)),   # the field wins
    (['cloud', 'agent:muse', 'agent:gemini'], 'claude', ('claude', True)),
])
def test_the_agent_field_and_the_cloud_label_pick_the_route(labels, field, want):
    assert W.route(labels, field) == want
    assert W.is_local_default(labels, field) == (want == ('claude', False))


def test_an_unknown_agent_value_is_refused():
    with pytest.raises(W.UnsupportedAgent, match='jules'):
        W.route(['cloud'], 'jules')


@pytest.mark.parametrize('agent, cloud, why', [
    ('codex', True, None), ('claude', True, 'names no claude cloud environment'), ('gemini', True, 'Jules'),
    ('muse', True, 'no cloud route for muse'), ('claude', False, None), ('codex', False, 'local route of codex')])
def test_only_a_route_that_the_config_enables_is_set_up(monkeypatch, agent, cloud, why):
    monkeypatch.setattr(B6, 'cloud_env', {TS: {'codex': 'env_1'}})
    got = W.not_set_up(agent, cloud, B6, TS, local=lambda a: ['not resumable'])
    assert got is None if why is None else why in got
    if agent == 'codex' and cloud:
        assert 'names no codex' in W.not_set_up('codex', True, B6, METH)  # class 4: another repo


@pytest.mark.parametrize('bad', [{'x/y': {'codex': 'e'}}, {TS: {'jules': 'e'}}, {TS: {'codex': ''}}, {TS: 'e'}, ['e']])
def test_a_wrong_cloud_env_is_an_error(bad):
    with pytest.raises(ValueError, match='cloud_env'):
        board._cloud_env(bad, [TS], 6)
    assert board._cloud_env({TS: {'codex': ' e '}}, [TS], 6) == {TS: {'codex': 'e'}}


# -- start -------------------------------------------------------------------------------------

def test_codex_start_runs_the_command_and_posts_the_thread_once_on_the_issue():
    h = Host()
    r = codex(h)
    assert h.spawns == [(['exec', '--cloud', '--env', 'env_1', '--json', '-'], 'THE BRIEF')]
    assert r['status'] == C.RUNNING and r['thread'] == T1
    (path, body), = h.posts
    assert path == f'repos/{TS}/issues/98/comments'
    assert T1 in body and f'codex exec resume --cloud {T1}' in body and '<!-- swarm-note -->' in body
    C.poll(h)
    assert len(h.posts) == 1


def test_claude_start_names_the_environment_and_the_branch():
    h = Host()
    r = claude(h)
    assert h.calls == [(['-p', '--environment', 'ccpool_1', '--ref', 'b1', '--output-format', 'json'], 'THE BRIEF')]
    assert r['thread'] == S1 and S1 in h.posts[0][1]


def test_a_failed_post_is_tried_again_and_the_start_is_good():
    h = Host()
    h.fail['post'] = RuntimeError('HTTP 502')
    assert codex(h)['status'] == C.RUNNING and h.posts == []
    h.fail.clear()
    C.poll(h)
    assert len(h.posts) == 1


def test_a_second_start_starts_nothing_and_another_repo_is_another_worker():
    h = Host()
    codex(h)
    assert codex(h)['already'] and len(h.spawns) == 1
    assert not codex(h, repo=METH).get('already') and len(h.spawns) == 2  # class 4


def test_two_starts_at_once_make_one_thread():
    h, got = Host(), []
    ts = [threading.Thread(target=lambda: got.append(codex(h))) for _ in range(4)]
    [t.start() for t in ts]
    [t.join(20) for t in ts]
    assert len(got) == 4 and len(h.spawns) == 1


@pytest.mark.parametrize('how', ['spawn', 'no-thread'])
def test_a_failed_codex_start_releases_the_claim(how):
    h = Host()
    if how == 'spawn':
        h.fail['spawn'] = RuntimeError('no bus')
    else:
        h.log, h.up = '', False
    with pytest.raises(RuntimeError):
        codex(h)
    assert C.records() == {}
    h2 = Host()
    assert codex(h2)['thread'] == T1


def test_a_slow_thread_id_is_read_by_the_poll():
    h = Host(log='')
    assert codex(h)['status'] == C.STARTING and C.running(TS, n=PR) and h.posts == []
    h.write(STARTED)
    C.poll(h)
    assert C.record(TS, PR)['thread'] == T1 and len(h.posts) == 1


def test_a_claude_start_with_no_answer_is_never_repeated():
    h = Host()
    h.fail['call'] = subprocess.TimeoutExpired('claude', 1)
    with pytest.raises(RuntimeError, match='may run'):
        claude(h)
    h.fail.clear()
    with pytest.raises(RuntimeError, match='swarm-cloud-workers drop'):
        claude(h)
    assert h.calls == [] and C.record(TS, PR)['status'] == C.UNSURE


def test_a_claude_start_that_says_no_can_be_tried_again():
    h = Host()
    h.answer = (1, json.dumps(dict(ok=False, error='no such environment')), '')
    with pytest.raises(RuntimeError, match='no such environment'):
        claude(h)
    assert C.records() == {}


def test_a_broken_record_file_starts_nothing():
    h = Host()
    codex(h)
    C.state_path().write_text('{')
    with pytest.raises(ValueError):
        codex(h)
    assert len(h.spawns) == 1


# -- the end of a run ----------------------------------------------------------------------------

def test_a_finished_run_is_reported_done_at_the_head_it_pushed():
    h = Host()
    codex(h)
    C.poll(h)
    assert h.dones == [] and C.running(TS, 'b1')
    h.pr['head'] = H1
    h.end(say('All done'), DONE)
    C.poll(h)
    C.poll(h)
    assert h.dones == [(TS, PR, H1)] and not C.running(TS, 'b1') and C.can_take(TS, 'b1')


def test_a_question_goes_on_and_no_done_is_reported():
    h = Host()
    codex(h)
    h.pr['head'] = H1
    h.end(say('NEEDS-INPUT\nWhich name?'), DONE)
    C.poll(h)
    assert 'Which name?' in h.asked[0][2] and h.dones == []


def test_a_run_with_no_commit_tells_the_owner_bot():
    h = Host()
    codex(h)
    h.end(say('nothing'), DONE)
    C.poll(h)
    assert h.dones == [] and 'no commit' in h.told[0][2]


@pytest.mark.parametrize('what', ['done', 'ask'])
def test_a_handoff_that_fails_is_tried_again(what):
    h = Host()
    codex(h)
    h.pr['head'] = H1
    h.end(say('NEEDS-INPUT\nQ?' if what == 'ask' else 'ok'), DONE)
    h.fail[what] = RuntimeError('HTTP 502')
    assert 'not handed on' in C.poll(h)[0] and C.record(TS, PR)['status'] == C.RUNNING
    h.fail.clear()
    h.t += C.RETRY
    C.poll(h)
    assert len(h.dones) + len(h.asked) == 1 and C.record(TS, PR)['status'] == C.FINISHED


def test_an_unknown_process_state_is_not_an_end():
    h = Host()
    codex(h)
    h.fail['alive'] = RuntimeError('no bus')
    C.poll(h)
    assert C.record(TS, PR)['status'] == C.RUNNING and h.told == []


def test_a_lost_stream_is_resumed_on_the_same_thread_and_at_last_told(monkeypatch):
    monkeypatch.setattr(C, 'MAX_TRIES', 2)
    h = Host()
    codex(h)
    h.end(err='connection reset')
    C.poll(h)
    assert C.running(TS, 'b1') and len(h.spawns) == 1
    h.t += C.RETRY + 1
    h.up = True
    C.poll(h)
    argv, text = h.spawns[1]
    assert argv == ['exec', 'resume', '--cloud', '--json', T1, '-'] and 'THE BRIEF' in text
    h.end(err='connection reset')
    C.poll(h)
    assert 'connection reset' in h.told[0][2] and not C.can_take(TS, n=PR) and len(h.spawns) == 2


def test_a_merged_pr_ends_the_worker():
    h = Host()
    codex(h)
    h.pr.update(state='closed', head=H1)
    h.end(DONE)
    C.poll(h)
    assert C.records() == {} and h.dones == []


REAL = {'merged': (dict(merged=True), True), 'held for review': (dict(merged=False, ready=True), True),
        'to Ready': (dict(merged=False, waiting=True), True), 'owner bot told': (dict(merged=False, methbot=True), True),
        'owner bot not told': (dict(merged=False, methbot=False, why='x'), False),
        'hold stopped': (dict(merged=False, ready=False, why='card move failed'), False),
        'run failed': (dict(merged=False, why='the merge run failed'), False)}


@pytest.mark.parametrize('case', REAL)
def test_a_done_report_that_nobody_handled_raises(monkeypatch, case):
    res, handled = REAL[case]
    monkeypatch.setattr(M, 'run', lambda *a, **kw: res)
    if handled:
        assert C.Host().done(TS, PR, H1)
    else:
        with pytest.raises(RuntimeError):
            C.Host().done(TS, PR, H1)


def test_a_question_whose_comment_failed_raises_after_the_bot_has_it(monkeypatch):
    from tangentswarm import worker_mcp
    told = []
    monkeypatch.setattr(worker_mcp, 'p6_log_question', lambda *a: 'HTTP 502')
    monkeypatch.setattr(alerts, 'tell_owner_bot', lambda *a, **kw: told.append(a) or True)
    with pytest.raises(RuntimeError, match='HTTP 502'):
        C.Host().ask(TS, PR, 'Which?')
    assert len(told) == 1


def test_a_handoff_that_never_works_is_told_and_only_then_idle(monkeypatch):
    monkeypatch.setattr(C, 'MAX_TRIES', 2)
    h = Host()
    codex(h)
    h.pr['head'] = H1
    h.end(say('ok'), DONE)
    h.fail.update(done=RuntimeError('card move failed'), owner=RuntimeError('no bot'))
    for _ in range(3):  # the owner bot cannot be told either: it is tried again
        C.poll(h)
        assert C.record(TS, PR)['status'] == C.RUNNING
        h.t += C.RETRY
    del h.fail['owner']
    C.poll(h)
    C.poll(h)
    assert len(h.told) == 1 and 'card move failed' in h.told[0][2] and C.record(TS, PR)['status'] == C.FINISHED


def test_findings_that_wait_go_before_the_retry_of_a_failed_handoff():
    h = Host()
    codex(h)
    C.tell(TS, PR, 'Fix P1', host=h)
    h.pr['head'] = H1
    h.end(say('ok'), DONE)
    h.fail['done'] = RuntimeError('Codex findings came')
    C.poll(h)
    assert h.spawns[-1][1] == 'Fix P1' and C.record(TS, PR)['status'] == C.RUNNING


# -- follow-ups --------------------------------------------------------------------------------

def test_a_follow_up_waits_for_the_turn_and_goes_once():
    h = Host()
    codex(h)
    for _ in range(2):  # class 5: the same relay twice
        ok, note = C.tell(TS, PR, 'Fix P1', host=h)
        assert ok and 'queued' in note
    assert len(h.spawns) == 1
    h.pr['head'] = H1
    h.end(say('ok'), DONE)
    C.poll(h)
    assert h.spawns[1] == (['exec', 'resume', '--cloud', '--json', T1, '-'], 'Fix P1')
    h.up = True
    C.poll(h)
    assert len(h.spawns) == 2 and not C.record(TS, PR)['pending'] and C.record(TS, PR)['status'] == C.RUNNING


def finished(h):
    codex(h)
    h.pr['head'] = H1
    h.end(say('ok'), DONE)
    C.poll(h)


@pytest.mark.parametrize('agent', ['codex', 'claude'])
@pytest.mark.parametrize('by', ['tell', 'poll'])
def test_no_follow_up_goes_to_the_worker_of_a_closed_pr(agent, by):
    """The PR closes after the worker went idle, and before the timed prune."""
    h = Host()
    finished(h) if agent == 'codex' else claude(h)
    before = len(h.spawns + h.calls)
    if by == 'poll':  # the text was queued while the PR was open
        C._update(KEY, pending=['Late'])
    h.pr['state'] = 'closed'
    if by == 'tell':
        assert C.tell(TS, PR, 'Late', host=h)[0] is False
    else:
        C.poll(h)
    assert len(h.spawns + h.calls) == before and C.records() == {}


@pytest.mark.parametrize('agent', ['codex', 'claude'])
def test_a_follow_up_is_kept_when_the_pr_cannot_be_read(agent, monkeypatch):
    h = Host()
    finished(h) if agent == 'codex' else claude(h)
    before = len(h.spawns + h.calls)
    with monkeypatch.context() as m:
        def down(*a):
            raise RuntimeError('HTTP 502')
        m.setattr(C, 'pull', down)
        ok, note = C.tell(TS, PR, 'Fix P1', host=h)
    assert ok and 'queued' in note and len(h.spawns + h.calls) == before
    h.up = True
    C.poll(h)
    assert len(h.spawns + h.calls) == before + 1


@pytest.mark.parametrize('agent', [codex, claude])
def test_no_worker_starts_on_a_closed_pr(agent):
    h = Host()
    h.pr['state'] = 'closed'
    with pytest.raises(RuntimeError, match='not open'):
        agent(h)
    assert h.spawns == h.calls == [] and C.records() == {}


def test_a_follow_up_that_was_not_started_stays_queued():
    h = Host()
    finished(h)
    h.fail['spawn'] = RuntimeError('no bus')
    ok, note = C.tell(TS, PR, 'Fix P1', host=h)
    assert ok and 'queued' in note
    h.fail.clear()
    h.up = True
    C.poll(h)
    assert h.spawns[-1][1] == 'Fix P1'


def test_a_resume_refused_for_an_active_turn_keeps_the_text_and_the_worker_is_live():
    h = Host()
    finished(h)
    h.log = ''
    C.tell(TS, PR, 'Fix P1', host=h)
    h.end(err='remote thread already has an active turn')
    C.poll(h)
    r = C.record(TS, PR)
    assert r['pending'] == ['Fix P1'] and C.running(TS, 'b1') and not r.get('tries') and h.told == []


def test_claude_follow_up_goes_to_the_session_and_a_failed_one_is_kept():
    h = Host()
    claude(h)
    h.answer = (1, '', 'HTTP 503')
    assert 'queued' in C.tell(TS, PR, 'Fix P1', host=h)[1]
    h.answer = (0, json.dumps(dict(ok=True, session_id=S1)), '')
    C.poll(h)
    assert h.calls[-1] == (['-p', '--cloud', S1, '--output-format', 'json'], 'Fix P1')
    n = len(h.calls)
    C.poll(h)
    assert len(h.calls) == n


def test_tell_with_no_cloud_worker_is_false():
    assert C.tell(TS, PR, 'x', host=Host())[0] is False


# -- a claude session --------------------------------------------------------------------------

def test_claude_is_finished_when_the_pr_is_ready_and_live_again_as_a_draft():
    h = Host()
    claude(h)
    h.pr.update(draft=False, updated='u1')
    C.poll(h)
    assert not C.running(TS, 'b1')
    h.t += C.CLAUDE_EVERY
    h.pr.update(draft=True, updated='u2')
    C.poll(h)
    assert C.running(TS, 'b1')


def test_a_quiet_claude_session_is_told_once():
    h = Host()
    claude(h)
    C.poll(h)
    for _ in range(3):
        h.t += C.QUIET + 1
        C.poll(h)
    assert len(h.told) == 1 and not C.running(TS, 'b1') and C.can_take(TS, 'b1')


def test_a_claude_question_of_a_member_goes_on_once():
    h = Host()
    claude(h)
    h.comments = '\n'.join(json.dumps(x) for x in (
        dict(id=1, body='NEEDS-INPUT\nEvil?', by='NONE'), dict(id=2, body='NEEDS-INPUT\nWhich?', by='OWNER')))
    h.pr['updated'] = 'u1'
    C.poll(h)
    h.t += C.CLAUDE_EVERY
    h.pr['updated'] = 'u2'
    C.poll(h)
    assert len(h.asked) == 1 and 'Which?' in h.asked[0][2]


# -- the text ----------------------------------------------------------------------------------

@pytest.mark.parametrize('agent', ['codex', 'claude'])
@pytest.mark.parametrize('repo', [TS, METH])
def test_the_cloud_brief_is_the_local_brief_with_no_local_tool(agent, repo):
    local = L.brief_text(repo, 98, 'T', 'b1', PR, 'WT', spec='THE SPEC')
    text = C.brief(repo, 98, PR, 'b1', local, agent, comments='A DECISION')
    assert 'THE SPEC' in text and 'A DECISION' in text and 'AGENTS.md' in text and 'Edge-case checklist' in text
    for word in ('needs_input', '(handoff)', 'test-slot', 'in the pane'):
        assert word not in text, word
    assert 'NEEDS-INPUT' in text and '`b1`' in text


def test_a_brief_file_in_a_relay_is_added_and_no_other_file(tmp_path, monkeypatch):
    monkeypatch.setattr(L, 'brief_dir', lambda: tmp_path / 'briefs')
    (tmp_path / 'briefs').mkdir()
    f, other = tmp_path / 'briefs' / 'sweep.md', tmp_path / 'secret.md'
    f.write_text('Report: call needs_input instead of continuing.')
    other.write_text('SECRET')
    text = C.cloud_text(f'Read the brief {f} and {other}.', 'codex')
    assert '## The file sweep.md' in text and 'needs_input' not in text and 'SECRET' not in text


# -- the launch --------------------------------------------------------------------------------

class CloudWorld(World):
    """World with the Agent field on the issue card."""

    def __init__(self, *a, agent=None, **kw):
        super().__init__(*a, **kw)
        self.agent, self.host = agent, Host()

    def gql(self, q, owner=None, name=None, n=None, **v):
        if owner is None and 'fields' in q:
            return {'node': {'fields': {'nodes': []}}}
        d = super().gql(q, owner=owner, name=name, n=n, **v)
        if n == 98:
            for it in d['repository']['issueOrPullRequest']['projectItems']['nodes']:
                it['agent'] = {'name': self.agent} if self.agent else None
        return d

    def launcher(self, **kw):
        return super().launcher(cloud_host=self.host, **kw)


@pytest.fixture
def envs(monkeypatch):
    monkeypatch.setattr(B6, 'cloud_env', {TS: {'codex': 'env_1', 'claude': 'ccpool_1'}})


@pytest.mark.parametrize('field, labels, cmd', [
    ('codex', ['cloud'], ['exec', '--cloud', '--env', 'env_1']),
    (None, ['cloud', 'agent:codex'], ['exec', '--cloud', '--env', 'env_1']),
    ('claude', ['cloud'], ['-p', '--environment', 'ccpool_1']),
    (None, ['cloud'], ['-p', '--environment', 'ccpool_1']),
])
def test_a_cloud_card_starts_its_command_with_no_slot_worktree_or_window(tmp_path, monkeypatch, envs, field, labels, cmd):
    def boom(*a, **kw):
        raise AssertionError('a cloud launch looked at the worker cap')
    monkeypatch.setattr(p6cap, 'slot', boom)
    monkeypatch.setattr(p6cap, 'headroom', boom)
    w = CloudWorld(tmp_path, agent=field, labels=labels, admit=(False, 'slice full'))
    notes = w.launcher().run()
    argv, text = (w.host.spawns + w.host.calls)[0]
    assert argv[:len(cmd)] == cmd and len(w.host.spawns + w.host.calls) == 1
    assert w.worktrees == [] and w.starts == []
    assert w.moves() == [('PRITEM', B6.option[board.IN_PROGRESS]), ('ISSUE98', B6.option[board.ACTIVE])]
    assert SLUG in text and w.body in text
    assert ['gh', 'api', '-X', 'POST', f'repos/{TS}/issues/108/labels', '-f', 'labels[]=cloud'] in w.gh
    assert w.host.posts[0][0] == f'repos/{TS}/issues/98/comments'
    assert 'cloud worker' in notes[-1] and L.held() == {}


def test_a_local_card_is_launched_as_before(tmp_path, envs):
    w = CloudWorld(tmp_path)
    w.launcher().run()
    assert len(w.starts) == 1 and w.host.spawns == [] and w.host.calls == []


def test_a_cloud_start_that_fails_is_a_failed_launch(tmp_path, envs):
    w = CloudWorld(tmp_path, agent='codex', labels=['cloud'])
    w.host.fail['spawn'] = RuntimeError('no bus')
    with pytest.raises(RuntimeError, match='no bus'):
        w.launcher().run()
    assert C.records() == {}


def test_a_local_claude_on_the_branch_stops_the_cloud_start(tmp_path, envs):
    w = CloudWorld(tmp_path, agent='codex', labels=['cloud'], refuse='another Claude is live', remote={SLUG},
                   prs={SLUG: (108, 'Fixes #98')}, pr_col=board.IN_PROGRESS,
                   wts={f'/ver/tangentswarm.{SLUG}': SLUG})
    assert w.launcher().run()[-1] == 'no cloud start: another Claude is live' and w.host.spawns == []


@pytest.mark.parametrize('field, labels', [('gemini', ['cloud']), ('codex', []), ('claude', ['cloud'])])
def test_a_route_that_is_not_set_up_stays_in_backlog_with_one_comment(tmp_path, monkeypatch, field, labels):
    monkeypatch.setattr(B6, 'cloud_env', {})
    w = CloudWorld(tmp_path, agent=field, labels=labels)
    for _ in range(2):
        out = L.execute({'repo': TS, 'issue': 98, 'title': 'T', 'by': 'pull'},
                        launcher=lambda *a, **kw: w.launcher(), tell=lambda *a, **kw: pytest.fail('a bot was woken'))
        assert out['ok'] and out['no_route']
    posts = [a for a in w.gh if a[:4] == ['gh', 'api', '-X', 'POST']]
    assert len(posts) == 1 and 'Backlog' in posts[0][6] and posts[0][4] == f'repos/{TS}/issues/98/comments'
    assert w.writes() == [] and w.starts == [] and L.backing_off() == set()


def existing(tmp_path, **kw):
    return CloudWorld(tmp_path, remote={SLUG}, prs={SLUG: (PR, 'Fixes #98')}, pr_col=board.IN_PROGRESS, **kw)


def test_rework_with_a_brief_goes_to_the_same_thread(tmp_path, envs):
    w = existing(tmp_path, agent='codex', labels=['cloud'])
    finished(w.host)
    f = tmp_path / 'rework.md'
    f.write_text('Fix the P1.')
    w.launcher(brief=str(f)).run()
    argv, text = w.host.spawns[-1]
    assert len(w.host.spawns) == 2 and argv[:3] == ['exec', 'resume', '--cloud'] and 'Fix the P1.' in text


def test_a_card_with_no_cloud_label_any_more_gets_a_local_worker_after_the_run(tmp_path, envs):
    w = existing(tmp_path)
    codex(w.host)
    assert 'no start: a cloud worker' in w.launcher().run()[-1] and w.starts == []
    w.host.pr['head'] = H1
    w.host.end(say('ok'), DONE)
    C.poll(w.host)
    w.launcher().run()
    assert len(w.starts) == 1 and not C.can_take(TS, n=PR)


@pytest.mark.parametrize('status', [C.UNSURE, C.QUIET_S])
def test_no_local_worker_starts_or_wakes_while_a_cloud_run_is_uncertain(tmp_path, envs, monkeypatch, status):
    w = existing(tmp_path)
    claude(w.host)
    C._update(KEY, status=status)
    for _ in range(2):
        with pytest.raises(RuntimeError, match='swarm-cloud-workers drop'):
            w.launcher().run()
    assert w.starts == [] and C.record(TS, PR)['status'] == status
    monkeypatch.setattr(C, 'Host', lambda: w.host)
    C._update(KEY, status=C.UNSURE)
    monkeypatch.setattr(slots, '_tell_p6', lambda *a, **kw: pytest.fail('a local session got the relay'))
    ok, note = slots.tell_p6(TS, PR, 'b1', 'Fix P1')
    assert not ok and 'swarm-cloud-workers drop' in note
    C.main(['drop', KEY], out=lambda s: None)
    w.launcher().run()
    assert len(w.starts) == 1


@pytest.mark.parametrize('status', [C.RUNNING, C.FINISHED, C.QUIET_S, C.UNSURE, C.FAILED])
def test_a_parked_local_session_is_not_resumed_beside_a_cloud_worker(monkeypatch, status):
    codex(Host())
    C._update(KEY, status=status)
    woken = []
    monkeypatch.setattr(parking, 'find_of_pr', lambda **kw: {'pane': '%1', 'repo': TS, 'branch': 'b1'})
    out = parking.execute({'mode': 'wake', 'repo': TS, 'pr': PR, 'branch': 'b1'}, find_worker=lambda *a: (None, 'none'),
                          wake_fn=lambda pane: woken.append(pane) or (True, 'woken'))
    assert out['ok'] and bool(woken) == (status == C.FAILED)
    assert C.blocks_wake(METH, 'b1') is None  # class 4


def test_every_wake_of_a_pane_checks_for_a_cloud_worker(monkeypatch):
    codex(Host())
    monkeypatch.setattr(parking, 'find', lambda **kw: {'pane': '%1', 'repo': TS, 'branch': 'b1', 'session': 's'})
    monkeypatch.setattr(parking, 'resumable', lambda rec: True)
    ops = type('Ops', (), {'agent': lambda self, pane: (None, None)})()
    ok, note = parking._wake('%1', ops, None, None, None, None, 0, None)
    assert not ok and 'codex cloud worker' in note


def test_a_start_that_died_is_told_and_then_uncertain():
    h = Host()
    claude(h)
    C._update(KEY, status=C.STARTING, thread=None)
    h.t += 2 * C.CALL_TIMEOUT + 1
    h.fail['owner'] = RuntimeError('no bot')
    C.poll(h)
    assert C.record(TS, PR)['status'] == C.STARTING
    h.fail.clear()
    C.poll(h)
    assert C.record(TS, PR)['status'] == C.UNSURE and len(h.told) == 1


def test_a_unit_that_starts_late_is_not_started_twice():
    h = Host(log='', alive=False)
    h.fail['spawn'] = subprocess.TimeoutExpired('systemd-run', 60)
    assert codex(h)['status'] == C.STARTING and codex(h)['already']


def test_a_lost_run_of_a_closed_pr_is_not_resumed():
    h = Host()
    codex(h)
    h.end(err='reset')
    C.poll(h)
    h.pr['state'] = 'closed'
    h.t += C.RETRY + 1
    C.poll(h)
    assert len(h.spawns) == 1 and C.records() == {} and not list(C.runs_dir().iterdir())


# -- the pull ----------------------------------------------------------------------------------

ROWS = [dict(repo=TS, number=1, labels=[], agent=None), dict(repo=TS, number=2, labels=['cloud'], agent='codex'),
        dict(repo=TS, number=3, labels=[], agent='gemini')]


@pytest.fixture
def no_reads(monkeypatch):
    from tangentswarm import blockers, covered
    monkeypatch.setattr(blockers, 'unblocked', lambda rows, repo, limit=None, **kw: list(rows))
    monkeypatch.setattr(covered, 'uncovered', lambda rows, repo, **kw: list(rows))


def test_the_timed_pull_queues_cloud_cards_with_no_free_slot(envs, no_reads):
    assert M.pull_all(None, boards=[B6], read=lambda g, b: ROWS, live=lambda: p6cap.LIVE_TARGET, out=lambda s: None)
    assert L.spooled() == {(TS, 2), (TS, 3)} == L.cloud_flying()
    M.pull_all(None, boards=[B6], read=lambda g, b: ROWS, live=lambda: p6cap.LIVE_TARGET, out=lambda s: None)
    assert len(list(spool.SPOOL.glob('*.req.json'))) == 2  # in flight: not again


def test_the_local_pull_skips_cloud_cards_and_does_not_count_their_launches(envs, no_reads):
    L.queue(TS, 2, 'T', cloud=True)
    got = []
    M.backlog_pull(B6, None, live=lambda: p6cap.LIVE_TARGET - 1, backlog=lambda: ROWS,
                   launch=lambda i: got.append(i['number']))
    assert got == [1]


def test_a_card_that_was_told_is_not_queued_again(monkeypatch, no_reads):
    monkeypatch.setattr(B6, 'cloud_env', {})
    told = lambda repo, n, agent, cloud: n == 2  # noqa: E731
    assert M.cloud_pull(lambda: ROWS, launch=lambda i: None, told=told) == [f'{TS}#3']
    monkeypatch.setattr(B6, 'cloud_env', {TS: {'codex': 'env_1'}})  # the route is set up now
    assert f'{TS}#2' in M.cloud_pull(lambda: ROWS, launch=lambda i: None, told=told)


def test_a_held_cloud_launch_needs_no_slot():
    L.hold(TS, 1, 'local')
    L.hold(TS, 2, 'cloud', cloud=True)
    done, left = L.retry_held(live=lambda: p6cap.LIVE_TARGET, out=lambda s: None)
    assert done == [f'{TS}#2'] and left == 1


# -- the checks that ask for a live worker ---------------------------------------------------------

def test_a_cloud_run_is_a_live_worker_for_the_checks_and_gets_the_relays(monkeypatch):
    h = Host()
    codex(h)
    monkeypatch.setattr(C, 'Host', lambda: h)
    from tangentswarm import blocked, sanity
    monkeypatch.setattr(sanity, 'live_claudes', lambda: [])
    name = sanity._repo_name(TS)
    assert (sweep._name(TS), 'b1') in sweep.live_set()
    assert (name, 'b1') in parking.parked_branches()
    assert parking.has_worker(TS, 'b1') and not parking.no_worker(TS, 'b1') and blocked._p6_has_worker(TS, PR, 'b1')
    assert slots.tell_p6(TS, PR, 'b1', 'Fix P1')[0] and C.record(TS, PR)['pending'] == ['Fix P1']
    C._update(KEY, status=C.FAILED)
    assert (sweep._name(TS), 'b1') not in sweep.live_set() and (name, 'b1') not in parking.parked_branches()


def test_done_takes_off_cloud_and_the_agent_labels():
    for name in ('cloud', 'agent:codex', 'Agent:Gemini', 'fast-track'):
        assert donelabels.DONE_LABEL_RE.match(name), name
    for name in ('cloudy', 'agents', 'human-review'):
        assert not donelabels.DONE_LABEL_RE.match(name), name


def test_the_daemon_polls_on_its_time():
    p, ran = promoted.Promoter(g={}, dry_run=False), []
    for t in (1000.0, 1000.0 + C.POLL_EVERY - 1, 1000.0 + C.POLL_EVERY):
        p.poll_cloud(now=t, poll=lambda: ran.append(1), thread=False)
    assert len(ran) == 2

    def bad():
        raise OSError('x')
    p.poll_cloud(now=9e9, poll=bad, thread=False)  # never raises, and gives its lock back
    p.poll_cloud(now=9.1e9, poll=lambda: ran.append(1), thread=False)
    assert len(ran) == 3


# -- one check for every caller: threads that a person started (tangentswarm #1054) ----------------

import cloudfake as G  # noqa: E402


@pytest.mark.parametrize('mark', ['label', 'field'])
@pytest.mark.parametrize('text, provider, thread', [
    (G.BY_HAND, 'codex', G.CODEX),
    (G.CLAUDE_BY_HAND, 'claude', G.CLAUDE),
    (f'Started a Claude cloud worker.\n\nSession id: `{G.CLAUDE}`', 'claude', G.CLAUDE),
])
def test_a_thread_by_hand_is_found_with_no_state_file(mark, text, provider, thread):
    gh = G.by_hand(TS, PR, mark, text)
    assert not C.state_path().exists()
    w = C.cloud_worker(TS, PR, gh.gql)
    assert (w['provider'], w['thread'], w['hand'], w['branch']) == (provider, thread, True, f'b{PR}') and C.at_work(w)
    assert C.cloud_worker(TS, 3, gh.gql)['thread'] == thread  # the issue itself
    assert C.cloud_worker(METH, PR, gh.gql) is None           # the same number in another repo


def test_the_thread_comment_of_the_swarm_is_found_when_the_state_file_is_lost():
    h = Host()
    codex(h)
    C.state_path().unlink()
    gh = G.by_hand(TS, PR, text=h.posts[0][1].removeprefix('body='))
    assert C.cloud_worker(TS, PR, gh.gql)['thread'] == T1


def test_the_agent_field_on_a_board_of_another_owner(monkeypatch):
    repo = 'tangentproofs/conway-knots'
    monkeypatch.setattr(board, 'for_repo', lambda r, b=board.for_repo(TS): b)
    assert C.cloud_worker(repo, 7, G.by_hand(repo, 7, 'field').gql)['thread'] == G.CODEX


@pytest.mark.parametrize('kw', [
    dict(labels=[]),                                                     # a thread, but no mark
    dict(labels=[], field='codex'),                                      # an agent, but not in the cloud
    dict(comments=[]),                                                   # the mark, but no thread
    dict(comments=[('t', f'codex exec resume {G.CODEX} in the cloud?')]),     # a local thread
    dict(comments=[('t', '> ' + G.BY_HAND + '\n\nIs the cloud thread gone?')]),  # a quote
    dict(by='NONE'),                                                     # not a member
])
def test_what_is_no_cloud_worker(kw):
    gh = G.GitHub().item(TS, PR, closes=[(TS, 3)])
    gh.item(TS, 3, **{**dict(labels=['cloud'], comments=[('t', G.BY_HAND)]), **kw})
    assert C.cloud_worker(TS, PR, gh.gql) is None


def test_the_newest_thread_wins_on_any_page():
    new = G.BY_HAND.replace(G.CODEX, T1)
    gh = G.GitHub().item(TS, PR, closes=[(TS, 3)], comments=[('2027-01-02', new), ('2027-01-03', 'ok')])
    gh.item(TS, 3, labels=['Cloud'], comments=[('2027-01-01', G.BY_HAND)])
    assert C.cloud_worker(TS, PR, gh.gql)['thread'] == T1


def test_one_github_read_serves_a_pass(monkeypatch):
    gh = G.by_hand(TS, PR)
    C.cloud_worker(TS, PR, gh.gql)
    n = len(gh.asked)
    assert C.cloud_worker(TS, PR, gh.gql) and C.find(TS, PR, gh.gql) and len(gh.asked) == n
    monkeypatch.setattr(C, 'LOOKUP_TTL', 0)
    gh.items[TS, 3]['labels'] = []  # the label was taken off
    assert C.cloud_worker(TS, PR, gh.gql) is None


def test_a_record_of_this_host_needs_no_read_and_a_failed_run_is_no_worker():
    h = Host()
    codex(h)
    gh = G.by_hand(TS, PR, text=h.posts[0][1].removeprefix('body='))
    w = C.cloud_worker(TS, PR, gh.gql)
    assert w['thread'] == T1 and not w['hand'] and C.at_work(w) and gh.asked == []
    C._update(KEY, status=C.FINISHED)
    assert not C.at_work(C.cloud_worker(TS, PR, gh.gql))  # its thread can be resumed
    C._update(KEY, status=C.FAILED)
    assert C.cloud_worker(TS, PR, gh.gql) is None  # the comment names the thread that failed
    C._looked.clear()
    gh.items[TS, 3]['comments'].append(dict(createdAt='2027-01-02', body=G.BY_HAND, authorAssociation='OWNER'))
    assert C.cloud_worker(TS, PR, gh.gql)['thread'] == G.CODEX  # a person started a new one


def test_a_failed_read_hides_no_mark():
    gh = G.by_hand(TS, PR)
    gh.fail = 'comments(last'
    w = C.find(TS, PR, gh.gql)
    assert w['thread'] is None and C.send(w, 'Fix CI')[0] is False and C.records() == {}
    gh.fail = 'closingIssuesReferences'
    assert C.find(TS, PR, gh.gql) is None


def hand(provider='codex'):
    return C.cloud_worker(TS, PR, G.by_hand(TS, PR, text=G.BY_HAND if provider == 'codex' else G.CLAUDE_BY_HAND).gql)


def test_a_text_goes_to_the_codex_thread_of_a_person_and_the_pr_is_not_handed_off():
    h = Host(log=ev(type='thread.started', thread_id=G.CODEX))
    ok, note = C.send(hand(), 'Fix CI', h)
    assert ok and h.spawns == [(['exec', 'resume', '--cloud', '--json', G.CODEX, '-'], 'Fix CI')]
    C.poll(h)
    assert C.running(TS, n=PR)
    h.pr['head'] = H1
    h.end(say('Fixed.'), DONE)
    C.poll(h)
    assert C.records() == {} and (h.dones, h.told, h.asked, h.posts) == ([], [], [], [])


def test_a_busy_thread_of_a_person_gets_the_text_after_its_turn():
    h = Host(log='')
    C.send(hand(), 'Fix CI', h)
    h.end(err=f'the thread {C.ACTIVE_TURN}')
    C.poll(h)
    assert C.record(TS, PR)['status'] == C.LOST and C.record(TS, PR)['pending'] == ['Fix CI']
    h.t += C.RETRY
    h.up = True
    C.poll(h)
    assert len(h.spawns) == 2 and h.spawns[1][1].endswith('Fix CI') and h.told == []


@pytest.mark.parametrize('provider, what', [('codex', 'spawn'), ('claude', 'call')])
def test_a_text_that_cannot_be_sent_is_tried_then_only_logged(provider, what):
    h = Host()
    h.fail[what] = OSError('no route')
    ok, note = C.send(hand(provider), 'Fix CI', h)
    for _ in range(C.MAX_TRIES + 1):
        C.poll(h)  # too early: no try
        h.t += C.RETRY
        C.poll(h)
    assert C.records() == {} and h.told == [] and 'OSError' in note


def test_a_refused_thread_is_only_logged():
    h = Host(log='')
    C.send(hand(), 'Fix CI', h)
    h.end(err='no such thread')
    for _ in range(2 * C.MAX_TRIES):  # one poll sends the text again, the next one reads the refusal
        C.poll(h)
        h.write('', 'no such thread')
        h.t += C.RETRY
    assert C.records() == {} and h.told == []


def test_a_claude_session_of_a_person_gets_the_text_once():
    h = Host()
    w = hand('claude')
    assert C.send(w, 'Fix CI', h)[0]
    assert h.calls == [(['-p', '--cloud', G.CLAUDE, '--output-format', 'json'], 'Fix CI')]
    C.poll(h)
    assert C.records() == {} and len(h.calls) == 1 and h.told == []


def test_send_never_raises(monkeypatch):
    monkeypatch.setattr(C, 'tell', lambda *a, **k: 1 / 0)
    assert C.send(hand(), 'Fix CI', Host())[0] is False


def test_the_local_paths_see_the_thread_of_a_person(monkeypatch):
    """No local session is woken or started, and the relays go to the thread."""
    from tangentswarm import blocked
    h = Host()
    monkeypatch.setattr(C, 'Host', lambda: h)
    monkeypatch.setattr(C, 'default_gql', lambda: G.by_hand(TS, PR).gql)
    assert blocked._p6_has_worker(TS, PR, f'b{PR}') and not blocked._p6_has_worker(METH, PR, f'b{PR}')
    assert G.CODEX in C.blocks_wake(TS, f'b{PR}', PR) and C.blocks_wake(TS, f'b{PR}') is None
    assert slots.tell_p6(TS, PR, f'b{PR}', 'Fix P1')[0] and h.spawns[0][1] == 'Fix P1'
    C.drop(TS, PR)
    assert slots.revive_p6(TS, PR, 'Fix P2', branch_of=lambda *a: f'b{PR}', out=lambda s: None) == 0
    assert h.spawns[1][1] == 'Fix P2'


def test_two_relays_and_a_poll_at_once_lose_no_text_and_start_one_turn():
    h, w = Host(log=ev(type='thread.started', thread_id=G.CODEX)), hand()
    jobs = [threading.Thread(target=f) for f in (lambda: C.send(w, 'Fix CI', h), lambda: C.poll(h),
                                                 lambda: C.send(w, 'Fix P1', h))]
    for j in jobs:
        j.start()
    for j in jobs:
        j.join()
    first = h.spawns[0][1]
    assert len(h.spawns) == 1 and sorted([first, *C.record(TS, PR)['pending']]) == ['Fix CI', 'Fix P1']
    h.end(DONE)
    C.poll(h)  # the end of the turn sends the other text, and the record stays for it
    assert len(h.spawns) == 2 and C.running(TS, n=PR)
