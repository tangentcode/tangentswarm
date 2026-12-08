"""tangentswarm #188: Cursor cloud agents as a second kind of worker. A fast-track ticket with
no tcode slot starts as a Cursor agent; relays reach it as follow-ups; its PR goes through the
usual handoff. No network: the Cursor API and gh are fakes."""
import io
import json
import os
import re
import subprocess
import urllib.error
from pathlib import Path

import pytest

from tangentswarm import ghretry
from tangentswarm import board, cursor_api, cursor_workers as CW, launcher as L, slots, spool, stophook


class Fake:
    """A stand-in for cursor_api.Client."""
    def __init__(self, status='RUNNING', summary='', messages=(), fail=None):
        self.calls, self.st, self.summary, self.messages, self.fail = [], status, summary, list(messages), fail
        self.fail_conversation = None
        self.models_sent, self.known = [], ['grok-4.7', 'gpt-5', 'Claude-Sonnet-5']

    def models(self):
        self.calls.append(('models',))
        return list(self.known)

    def launch(self, prompt, pr_url, model=None):
        self.calls.append(('launch', prompt, pr_url))
        self.models_sent.append(model)
        return {'id': 'bc_1', 'status': 'CREATING', 'target': {'url': 'https://cursor.com/agents?id=bc_1'}}

    def status(self, agent):
        if self.fail:
            raise cursor_api.CursorError(self.fail)
        self.calls.append(('status', agent))
        return {'id': agent, 'status': self.st, 'summary': self.summary}

    def followup(self, agent, text):
        if self.fail:
            raise cursor_api.CursorError(self.fail)
        self.calls.append(('followup', agent, text))
        return {'id': agent}

    def conversation(self, agent):
        if self.fail_conversation:
            raise cursor_api.CursorError(self.fail_conversation)
        return {'messages': [{'type': 'assistant_message', 'text': t} for t in self.messages]}


def cloud(pr=601, **kw):
    rec = dict(agent='bc_1', branch='fix-it', issue=412, status='RUNNING', start_head='a' * 40, sent=0)
    rec.update(kw)
    with slots.update() as d:
        d['cursor'][str(pr)] = rec
    return rec


# -- the client and the key -------------------------------------------------------------

class Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_the_client_sends_a_bearer_key_and_opens_no_pr_of_its_own():
    seen = []

    def opener(req, timeout):
        seen.append(req)
        return Resp(json.dumps({'id': 'bc_9', 'status': 'CREATING'}).encode())
    c = cursor_api.Client(key='k' * 40, base='https://cursor.test', opener=opener)
    assert c.launch('do it', 'https://github.com/tangentcode/platform/pull/601')['id'] == 'bc_9'
    req = seen[0]
    assert req.full_url == 'https://cursor.test/v0/agents' and req.get_method() == 'POST'
    assert req.get_header('Authorization') == 'Bearer ' + 'k' * 40
    assert json.loads(req.data) == {'prompt': {'text': 'do it'},
                                    # Codex on #195: push to the existing draft PR's head, make no new branch
                                    'source': {'prUrl': 'https://github.com/tangentcode/platform/pull/601'},
                                    'target': {'autoCreatePr': False, 'autoBranch': False}}
    c.followup('bc_9', 'fix the finding')
    assert seen[1].full_url.endswith('/v0/agents/bc_9/followup') and json.loads(seen[1].data) == {
        'prompt': {'text': 'fix the finding'}}


def test_an_http_error_is_a_cursor_error_without_the_key():
    def opener(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 401, 'no', {}, io.BytesIO(b'bad key'))
    with pytest.raises(cursor_api.CursorError) as e:
        cursor_api.Client(key='s3cret' * 8, opener=opener).status('bc_1')
    assert 'HTTP 401' in str(e.value) and 's3cret' not in str(e.value)


def test_no_test_reaches_the_real_api():
    with pytest.raises(AssertionError, match='real Cursor API'):
        cursor_api.Client(key='k' * 40).status('bc_1')


def test_the_key_comes_from_the_env_or_a_private_file_on_the_host(tmp_path, monkeypatch):
    assert not cursor_api.key_configured() and not CW.enabled()
    f = Path(cursor_api.key_file())
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text('key_' + 'a' * 40 + '\n')
    os.chmod(f, 0o644)
    assert cursor_api.key_configured()
    with pytest.raises(cursor_api.CursorError, match='chmod 600'):
        cursor_api.load_key()
    os.chmod(f, 0o600)
    assert cursor_api.load_key() == 'key_' + 'a' * 40
    monkeypatch.setenv('CURSOR_API_KEY', 'from-env')
    assert cursor_api.load_key() == 'from-env'


def test_no_cursor_key_is_in_the_repository():
    root = Path(__file__).resolve().parent.parent
    files = subprocess.run(['git', 'ls-files'], cwd=root, capture_output=True, text=True).stdout.split()
    for name in files:
        p = root / name
        if p.suffix not in ('.py', '.toml', '.md', '.json', '.txt', '.cfg', '.ini', '.sh', '') or not p.is_file():
            continue
        text = p.read_text(errors='replace')
        assert not re.search(r'key_[0-9a-f]{40,}', text), name
        assert not re.search(r'CURSOR_API_KEY\s*=\s*["\']?\w{20,}', text), name


# -- who goes to the cloud --------------------------------------------------------------

def issue(n, labels=(), ft=False):
    return dict(number=n, title=f'issue {n}', labels=list(labels), ft=ft)


def test_only_fast_track_issues_without_a_local_label_go_to_the_cloud(monkeypatch):
    monkeypatch.setattr(CW, 'MAX_AGENTS', 2)  # tangentswarm #321: room for both picks, set here
    st = slots.load()
    picks = CW.cloud_picks([issue(1), issue(2, ['fast-track']), issue(3, ['fast-track', 'needs-staging']),
                            issue(4, ft=True), issue(5, ['fast-track', 'PTW-video'])], st, ok=True, flying=[])
    assert [i['number'] for i in picks] == [2, 4]
    assert CW.eligible(issue(3, ['fast-track', 'needs-staging'])) == (False, 'label needs-staging: a local worker only')


def test_no_key_means_no_cloud_worker():
    assert CW.cloud_picks([issue(2, ['fast-track'])], slots.load(), flying=[]) == []


def test_cloud_workers_are_capped(monkeypatch):
    monkeypatch.setattr(CW, 'MAX_AGENTS', 2)
    cloud(601)
    cloud(602, status='FINISHED')  # a finished agent holds no cloud slot
    with slots.update() as d:
        d['unstarted']['603'] = dict(branch='b', cloud=True)
    st = slots.load()
    assert CW.cloud_picks([issue(7, ft=True)], st, ok=True, flying=[]) == []
    cloud(601, status='FINISHED')
    assert len(CW.cloud_picks([issue(7, ft=True), issue(8, ft=True)], slots.load(), ok=True, flying=[])) == 1
    assert CW.cloud_picks([issue(7, ft=True)], slots.load(), ok=True, flying=[{'cloud': True}]) == []


def test_the_cascade_starts_a_fast_track_issue_in_the_cloud_when_tcode_is_full(monkeypatch):
    from test_advance import CascadeGate
    from tangentswarm import advance as A
    g = CascadeGate(issues=[(40, board.BACKLOG, {'labels': ['fast-track']}), (41, board.BACKLOG)])
    out = []
    monkeypatch.setattr(slots, 'live_claudes', lambda: slots.MAX_CLAUDES)  # tcode is full (#321: the configured cap)
    monkeypatch.setattr(slots, 'NEW_SLOTS_SHORT', 4)  # #321: a free new-work slot, so the cap is what holds
    monkeypatch.setattr(CW, 'enabled', lambda: True)
    A.Cascade(g=g, dry_run=False, out=out.append).signal({})
    reqs = [json.loads(p.read_text()) for p in spool.SPOOL.glob('*.req.json')]
    assert [(r['op'], r['issue'], r.get('cloud')) for r in reqs] == [('launch', 40, True)]
    assert any(l.startswith('START_CURSOR n=1 issues=#40') for l in out), out
    assert slots.claude_load() == slots.MAX_CLAUDES  # a cloud launch is not a Claude on tcode
    out.clear()
    A.Cascade(g=g, dry_run=False, out=out.append).signal({})  # its launch is in flight: not twice
    assert len(list(spool.SPOOL.glob('*.req.json'))) == 1
    assert any('no capacity' in l for l in out), out


def test_the_cloud_pick_looks_past_issues_that_need_a_local_worker(monkeypatch):
    # Codex on #195: local-only issues at the head of Backlog hid a cloud-eligible one
    from test_advance import CascadeGate
    from tangentswarm import advance as A
    local = [(40 + i, board.BACKLOG, {'labels': ['fast-track', 'needs-tcode']}) for i in range(4)]
    g = CascadeGate(issues=local + [(50, board.BACKLOG, {'labels': ['fast-track']}),
                                    (51, board.BACKLOG, {'labels': ['fast-track']})])
    out = []
    monkeypatch.setattr(slots, 'live_claudes', lambda: slots.MAX_CLAUDES)  # tcode is full
    monkeypatch.setattr(slots, 'start_plan', lambda *a: (1, 4))  # one free new-work slot
    monkeypatch.setattr(CW, 'enabled', lambda: True)
    A.Cascade(g=g, dry_run=False, out=out.append).signal({})
    reqs = [json.loads(p.read_text()) for p in spool.SPOOL.glob('*.req.json')]
    assert [(r['issue'], r.get('cloud')) for r in reqs] == [(50, True)], out  # capped at the one free slot


def test_without_a_key_a_full_tcode_still_holds_the_launch(monkeypatch):
    from test_advance import CascadeGate
    from tangentswarm import advance as A
    g = CascadeGate(issues=[(40, board.BACKLOG, {'labels': ['fast-track']})])
    out = []
    cap = slots.MAX_CLAUDES  # tangentswarm #321: the configured cap
    monkeypatch.setattr(slots, 'live_claudes', lambda: cap)
    A.Cascade(g=g, dry_run=False, out=out.append).signal({})
    assert not list(spool.SPOOL.glob('*.req.json'))
    assert any(f'no capacity: {cap} Claudes run or start' in l for l in out), out


def test_a_cloud_start_retry_needs_no_tcode_capacity():
    from test_advance import CascadeGate
    from tangentswarm import advance as A
    out = []
    left = A.Cascade(g=CascadeGate(), dry_run=False, out=out.append).retry_starts(
        {'601': dict(branch='fix-it', issue=412, cloud=True), '602': dict(branch='b', issue=413)}, 0)
    reqs = [json.loads(p.read_text()) for p in spool.SPOOL.glob('*.req.json')]
    assert [(r['pr'], r.get('cloud')) for r in reqs] == [(601, True)] and left == 0
    assert out == ['start: queued the cloud worker start of #601 (fix-it)']


# -- the launch -------------------------------------------------------------------------

def test_a_cloud_launch_skips_the_tcode_capacity_and_starts_a_cursor_agent(tmp_path, monkeypatch):
    from test_launcher import Run, gate
    from tangentswarm import brief
    monkeypatch.setattr(brief, 'BRIEF_DIR', tmp_path / 'briefs')
    monkeypatch.setattr(brief, 'write_brief', lambda n, **k: None)
    monkeypatch.setattr(slots, 'capacity', lambda **k: pytest.fail('a cloud launch needs no tcode capacity'))
    started = []

    def start(pr, branch, issue, path):
        assert slots.load()['unstarted'][str(pr)]['cloud'] is True
        started.append((pr, branch, issue, path))
        return 'cloud worker bc_1 started'
    lz = L.Launcher(g=gate(), run=Run(), git_dir=tmp_path, launch=lambda *a, **k: pytest.fail('no tmux start'),
                    cloud=start)
    steps = lz.launch(412, 'Board marks right and wrong', cloud=True)
    path = tmp_path / 'briefs' / '601.txt'
    assert started == [(601, 'board-marks-right-wrong', 412, str(path))] and steps[-1] == 'cloud worker bc_1 started'
    # tangentswarm #231: the worker agent of a cloud launch is Cursor, not Claude
    assert steps[0] == 'worker agent cursor'
    text = path.read_text()
    # tangentswarm #190: the local brief with only the cloud runner lines
    from tangentswarm import runners
    assert text == L.brief_text(412, 'Board marks right and wrong', 'board-marks-right-wrong', 601,
                                runner=runners.CLOUD)
    assert 'NEEDS-INPUT' in text and 'report_status' not in text and 'test-slot' not in text


def test_start_launches_the_agent_on_the_pr_branch_and_records_it(tmp_path, monkeypatch):
    # tangentswarm #321: no SWARM_CURSOR_MODEL here (the conftest pin of #360 is gone); the model
    # label tests below set CW.MODEL themselves
    monkeypatch.setattr(CW, 'MODEL', None)
    brief = tmp_path / 'b.txt'
    brief.write_text('Task #412: x\n')
    slots.unstarted_add(601, branch='fix-it', cloud=True)
    c = Fake()
    sh = lambda argv: ('ISSUE BODY' if argv[:3] == ['gh', 'issue', 'view'] else
                       '["bug"]' if argv[:3] == ['gh', 'api', f'repos/{CW.REPO}/issues/412'] else 'h' * 40)
    note = CW.start(601, 'fix-it', 412, str(brief), client=c, sh=sh, now=5.0)
    _, prompt, pr_url = c.calls[0]
    assert pr_url == 'https://github.com/tangentcode/platform/pull/601'
    assert prompt.startswith('Task #412: x') and prompt.endswith('## Issue #412\n\nISSUE BODY')
    st = slots.load()
    assert '601' not in st['unstarted']
    assert st['cursor']['601'] == dict(agent='bc_1', branch='fix-it', issue=412, status='CREATING',
                                       url='https://cursor.com/agents?id=bc_1', start_head='h' * 40, sent=0, at=5.0)
    assert note.startswith('cloud worker bc_1 started on fix-it')
    assert CW.start(601, 'fix-it', 412, str(brief), client=c, sh=sh).endswith('already exists (CREATING)')
    assert len([x for x in c.calls if x[0] == 'launch']) == 1
    # tangentswarm #231: one worker-start row for the real launch, none for the existing agent
    from tangentswarm import eventdb
    rows = eventdb.store().rows("event='worker-start'")
    assert [(r['pr'], r['repo'], r['action'], r['source']) for r in rows] == [(601, CW.REPO, 'cursor', 'cursor')]


# -- the model label (tangentswarm #256) --------------------------------------------------

def labels_sh(labels, log=None):
    """A gh fake: the issue text, the issue's labels (read anew on each call) and a branch head."""
    def sh(argv):
        if log is not None:
            log.append(argv)
        if argv[:3] == ['gh', 'issue', 'view']:
            return 'ISSUE BODY'
        if argv[:3] == ['gh', 'api', f'repos/{CW.REPO}/issues/412']:
            return json.dumps(labels() if callable(labels) else labels)
        return 'h' * 40
    return sh


def test_a_model_label_picks_the_model_of_the_cloud_launch(tmp_path, monkeypatch):
    monkeypatch.setattr(CW, 'MODEL', 'env-model')
    slots.unstarted_add(601, branch='fix-it', cloud=True)
    c = Fake()
    log = []
    note = CW.start(601, 'fix-it', 412, None, client=c, sh=labels_sh(['bug', 'Model:GROK-4.7'], log),
                    ask=lambda b, q: pytest.fail('no question'))
    # the API's spelling is sent; case is ignored, and the label beats SWARM_CURSOR_MODEL
    assert c.models_sent == ['grok-4.7'] and note.startswith('cloud worker bc_1 started')
    assert slots.load()['cursor']['601']['model'] == 'grok-4.7' and '601' not in slots.load()['unstarted']
    # the labels are read on GitHub at the start, not taken from the launch
    assert ['gh', 'api', f'repos/{CW.REPO}/issues/412', '--jq', '[.labels[].name]'] in log


def test_no_model_label_uses_swarm_cursor_model_and_asks_cursor_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(CW, 'MODEL', 'env-model')
    slots.unstarted_add(601, branch='fix-it', cloud=True)
    c = Fake()
    CW.start(601, 'fix-it', 412, None, client=c, sh=labels_sh(['bug', 'agent:claude']))
    assert c.models_sent == ['env-model'] and ('models',) not in c.calls
    assert slots.load()['cursor']['601']['model'] == 'env-model'
    monkeypatch.setattr(CW, 'MODEL', None)  # no env either: Cursor's default, as before
    slots.unstarted_add(602, branch='fix-2', cloud=True)
    CW.start(602, 'fix-2', 412, None, client=c, sh=labels_sh([]))
    assert c.models_sent[-1] is None and 'model' not in slots.load()['cursor']['602']


@pytest.mark.parametrize('labels, said', [
    (['model:grok-9'], 'model:grok-9 names a model that Cursor does not list'),
    (['model:grok-4.7', 'model:gpt-5'], '2 model labels (model:gpt-5, model:grok-4.7)'),
    (['model:'], 'a model: label with no model name'),
])
def test_an_unknown_model_goes_to_needs_input_and_launches_nothing(tmp_path, monkeypatch, labels, said):
    monkeypatch.setattr(CW, 'MODEL', 'env-model')
    slots.unstarted_add(601, branch='fix-it', cloud=True)
    c = Fake()
    asked = []
    ask = lambda b, q: asked.append((b, q)) or f"#601 ... Moved the card to Needs Input and posted the question"
    note = CW.start(601, 'fix-it', 412, None, client=c, sh=labels_sh(labels), ask=ask)
    assert not [x for x in c.calls if x[0] == 'launch'] and c.models_sent == []  # not on any default
    assert len(asked) == 1 and asked[0][0] == 'fix-it' and said in asked[0][1]
    assert asked[0][1].rstrip().endswith('In Progress.') and '?' in asked[0][1]  # a plain question
    if labels == ['model:grok-9']:
        assert 'model:grok-4.7, model:gpt-5, model:Claude-Sonnet-5' in asked[0][1]  # what to pick from
    st = slots.load()
    assert '601' not in st['cursor'] and st['unstarted']['601']['model_question'] == asked[0][1]
    assert 'not started' in note
    from tangentswarm import eventdb
    assert eventdb.store().rows("event='worker-start'") == []


def test_a_retry_asks_once_then_launches_when_the_label_is_fixed(tmp_path):
    slots.unstarted_add(601, branch='fix-it', cloud=True)
    c = Fake()
    labels = [['model:grok-9']]
    asked = []
    ask = lambda b, q: asked.append(q) or "#601 ... Moved the card to Needs Input"
    sh = labels_sh(lambda: labels[0])
    CW.start(601, 'fix-it', 412, None, client=c, sh=sh, ask=ask)
    assert CW.start(601, 'fix-it', 412, None, client=c, sh=sh, ask=ask).endswith('The question is on the card already.')
    assert len(asked) == 1  # a duplicate start retry does not ask again
    labels[0] = ['model:grok-10']  # a new wrong name is a new question
    CW.start(601, 'fix-it', 412, None, client=c, sh=sh, ask=ask)
    assert len(asked) == 2 and 'model:grok-10' in asked[1]
    labels[0] = ['model:gpt-5']  # Michal fixed the label: the next retry reads it and launches
    note = CW.start(601, 'fix-it', 412, None, client=c, sh=sh, ask=ask)
    assert note.startswith('cloud worker bc_1 started') and c.models_sent == ['gpt-5'] and len(asked) == 2
    assert '601' not in slots.load()['unstarted']


def test_a_failed_ask_is_not_recorded_and_is_asked_again(tmp_path):
    slots.unstarted_add(601, branch='fix-it', cloud=True)
    c = Fake()
    answers = [None, '#601: the Claude asks a question, but the card is in Backlog: not moved',
               '#601 ... Moved the card to Needs Input']
    asked = []
    ask = lambda b, q: asked.append(q) or answers[len(asked) - 1]
    for _ in range(4):
        CW.start(601, 'fix-it', 412, None, client=c, sh=labels_sh(['model:nope']), ask=ask)
    # no PR card, then a card that did not move: neither is recorded, so it asks until it is on the card
    assert len(asked) == 3 and not c.models_sent
    assert slots.load()['unstarted']['601']['model_question'] == asked[-1]


def test_a_failed_label_or_model_read_launches_nothing(tmp_path):
    slots.unstarted_add(601, branch='fix-it', cloud=True)
    c = Fake()
    bad = lambda argv: ('ISSUE' if argv[:3] == ['gh', 'issue', 'view'] else
                        'HTTP 502' if 'issues/412' in argv[2] else 'h' * 40)
    with pytest.raises(RuntimeError, match='labels of issue #412 were not read'):
        CW.start(601, 'fix-it', 412, None, client=c, sh=bad)

    def no_list():
        raise cursor_api.CursorError('GET /v0/models: HTTP 503')
    c.models = no_list
    with pytest.raises(cursor_api.CursorError):
        CW.start(601, 'fix-it', 412, None, client=c, sh=labels_sh(['model:gpt-5']))
    assert c.models_sent == [] and '601' in slots.load()['unstarted']  # the start retry tries again


def test_the_client_reads_the_model_list():
    seen = []

    def opener(req, timeout):
        seen.append(req)
        return Resp(json.dumps({'models': ['gpt-5', 'grok-4.7', 7]}).encode())
    c = cursor_api.Client(key='k' * 40, base='https://cursor.test', opener=opener)
    assert c.models() == ['gpt-5', 'grok-4.7']
    assert seen[0].full_url == 'https://cursor.test/v0/models' and seen[0].get_method() == 'GET'
    c = cursor_api.Client(key='k' * 40, base='https://cursor.test', opener=lambda req, timeout: Resp(b'{}'))
    with pytest.raises(cursor_api.CursorError, match='no model list'):
        c.models()


# -- relays -----------------------------------------------------------------------------

def test_a_revive_of_a_cloud_pr_is_a_follow_up(monkeypatch):
    cloud(601, status='FINISHED')
    c = Fake()
    monkeypatch.setattr(cursor_api, 'Client', lambda: c)
    monkeypatch.setattr(slots, 'parking', lambda: pytest.fail('no tmux for a cloud worker'))
    with slots.update() as d:
        d['queued']['601'] = dict(text='old', at=1.0)
    out = []
    assert slots.revive(601, 'Coordinator: #601: codex commented:\nfix it', out=out.append, queue=True) == 0
    assert c.calls == [('followup', 'bc_1', 'Coordinator: #601: codex commented: fix it')]
    st = slots.load()
    assert st['cursor']['601']['status'] == 'RUNNING' and st['cursor']['601']['sent'] == 1
    assert '601' not in st['queued'] and out == ['#601: follow-up sent to its Cursor agent bc_1']
    assert slots.tell_worker(601, 'stop the server', out=out.append) is True
    assert c.calls[-1] == ('followup', 'bc_1', 'stop the server')


def test_the_flow_relay_reaches_the_cloud_worker(monkeypatch, tmp_path):
    """Codex comments and Needs Input answers go through flow.hand_off (webhook.to_worker)."""
    from tangentswarm import flow
    cloud(601)
    c = Fake()
    monkeypatch.setattr(cursor_api, 'Client', lambda: c)
    ok, said = flow.Flow(dry_run=False, out=lambda l: None, g={}).hand_off(
        {'number': 601, 'branch': 'fix-it'}, 'Coordinator: answer: use the new colors', tmp_path / 'r.md')
    assert ok and said == '#601: follow-up sent to its Cursor agent bc_1'
    assert c.calls == [('followup', 'bc_1', 'Coordinator: answer: use the new colors')]


def test_a_failed_send_has_one_retry_owner_and_is_delivered_once(monkeypatch, tmp_path):
    # Codex on #195: the cloud queue and slots.queued both kept a failed relay: sent twice
    from tangentswarm import flow
    cloud(601)
    monkeypatch.setattr(cursor_api, 'Client', lambda: Fake(fail='HTTP 503'))
    waiting, said = flow.Flow(dry_run=False, out=lambda l: None, g={}).to_worker(
        {'number': 601, 'branch': 'fix-it'}, 'fix it', tmp_path / 'r.md')
    st = slots.load()
    assert '601' not in st['queued'] and st['cursor']['601']['pending'] == ['fix it']
    f = Fake()
    CW.poll(client=f)
    assert [c for c in f.calls if c[0] == 'followup'] == [('followup', 'bc_1', 'fix it')]
    assert 'pending' not in slots.load()['cursor']['601']


def test_an_ended_agent_gets_a_replacement_worker_with_the_relay(monkeypatch, tmp_path):
    # Codex on #195: an ended agent refused every relay, and the queued revive repeated that for good
    from tangentswarm import flow
    cloud(601, status='EXPIRED', undelivered=['old answer'])
    monkeypatch.setattr(cursor_api, 'Client', lambda: pytest.fail('an ended agent gets no call'))
    started = []
    monkeypatch.setattr(slots, 'start_later', lambda n, branch, relay: started.append((n, branch)) or True)
    waiting, said = flow.Flow(dry_run=False, out=lambda l: None, g={}).to_worker(
        {'number': 601, 'branch': 'fix-it'}, 'fix it', tmp_path / 'r.md')
    assert waiting and started == [(601, 'fix-it')] and '601' not in slots.load()['queued']
    st = slots.load()
    assert '601' not in st['cursor'] and st['cursor_ended']['601']['undelivered'] == ['old answer']
    assert CW.record(601) is None  # the next relay takes the local path, not the dead agent


def test_a_dry_tell_to_an_ended_agent_retires_nothing():
    cloud(601, status='ERROR')
    ok, note = CW.tell(601, 'x', client=Fake(), dry=True)
    assert not ok and 'ended (ERROR)' in note and CW.record(601)


def test_a_cloud_pr_waits_for_no_claude_until_its_agent_ends():
    cloud(601)
    cloud(602, status='FINISHED')
    cloud(603, status='ERROR')
    assert slots.waiting() == {601, 602}


# -- status and handoff -----------------------------------------------------------------

def test_a_finished_agent_that_pushed_is_handed_off(monkeypatch):
    cloud(601)
    handed = []
    notes = CW.poll(client=Fake(status='FINISHED', summary='done'), hand=lambda b: handed.append(b) or 'handed',
                    head_of=lambda b: 'b' * 40, now=9.0)
    assert handed == ['fix-it'] and notes == ['handed']
    r = slots.load()['cursor']['601']
    assert r['status'] == 'FINISHED' and r['checked'] == 9.0 and r['last'] == 'handed'
    assert CW.poll(client=Fake(status='FINISHED'), hand=lambda b: pytest.fail('once')) == []  # not live now


def test_a_finished_agent_with_no_new_commit_is_not_handed_off():
    cloud(601)
    notes = CW.poll(client=Fake(status='FINISHED'), hand=lambda b: pytest.fail('no push, no handoff'),
                    head_of=lambda b: 'a' * 40)
    assert notes == ['#601: the cloud worker finished with no new commit on fix-it: no handoff']


def test_a_follow_up_with_no_new_commit_is_handed_off_again():
    """A Codex finding the agent found already fixed: the head is reviewed again (as with report done)."""
    cloud(601, sent=1)
    handed = []
    CW.poll(client=Fake(status='FINISHED'), hand=lambda b: handed.append(b) or 'handed', head_of=lambda b: 'a' * 40)
    assert handed == ['fix-it']


def test_a_needs_input_line_goes_to_needs_input_not_ready():
    cloud(601)
    asked = []
    msg = 'I stopped here.\n\nNEEDS-INPUT: PR #601 adds badges. Old colors or new ones? I pick new.'
    CW.poll(client=Fake(status='FINISHED', messages=['hi', msg]), hand=lambda b: pytest.fail('never ready'),
            ask=lambda b, q: asked.append((b, q)) or 'moved')
    assert asked == [('fix-it', 'PR #601 adds badges. Old colors or new ones? I pick new.')]


@pytest.mark.parametrize('msg, want', [
    ('NEEDS-INPUT\nPR #601 adds badges.\nOld or new? I pick new.', 'PR #601 adds badges. Old or new? I pick new.'),
    ('**NEEDS-INPUT:** Old or new?', 'Old or new?'),
    ('needs-input - Old or new?', 'Old or new?'),
    ('BLOCKED: the repo has no test command', 'Blocked: the repo has no test command'),
    ('BLOCKED\nno access to staging', 'Blocked: no access to staging'),
    ('Done. Pushed abc.', None),
    ('NEEDS-INPUT', None),  # no question text: not a question
    ('I did not need NEEDS-INPUT here.', None),  # the word inside a line is not the marker
])
def test_the_cloud_ask_and_blocked_forms_are_read(msg, want):
    assert CW.question_of(msg) == want


def test_a_blocked_agent_goes_to_needs_input_not_ready():
    cloud(601)
    asked = []
    CW.poll(client=Fake(status='FINISHED', messages=['BLOCKED: no staging on a cloud VM']),
            hand=lambda b: pytest.fail('never ready'), ask=lambda b, q: asked.append((b, q)) or 'moved')
    assert asked == [('fix-it', 'Blocked: no staging on a cloud VM')]


def test_a_relay_to_a_cloud_worker_gets_the_cloud_runner_lines(monkeypatch):
    from tangentswarm import runners, webhook
    cloud(601)
    f = Fake()
    ok, _ = CW.tell(601, f"Fix it. {webhook.ROOT_CAUSE}", client=f)
    (_, _, text), = f.calls
    assert ok and 'report_status' not in text and runners.CLOUD_DONE in text


def test_an_ended_agent_is_logged_and_a_failed_read_retries(monkeypatch):
    from tangentswarm import eventdb
    cloud(601)
    assert CW.poll(client=Fake(fail='timeout')) == ['cloud #601: status not read: timeout']
    assert slots.load()['cursor']['601']['status'] == 'RUNNING'
    assert CW.poll(client=Fake(status='ERROR')) == ['#601: its Cursor agent bc_1 ended with ERROR: NEEDS_WORKER']
    assert slots.load()['cursor']['601']['status'] == 'ERROR'
    rows = eventdb.store().rows("source='cursor'")
    assert [(r['event'], r['action'], r['pr']) for r in rows] == [('cloud', 'ERROR', 601)]


def test_a_follow_up_during_a_poll_keeps_the_agent_live():
    cloud(601)

    class Racing(Fake):
        def status(self, agent):
            with slots.update() as d:  # a relay lands while the status read runs
                d['cursor']['601'].update(sent=1, status='RUNNING')
            return {'status': 'FINISHED'}
    CW.poll(client=Racing(), hand=lambda b: pytest.fail('a stale FINISHED must not hand off'),
            ask=lambda b, q: pytest.fail('nor ask'), head_of=lambda b: 'b' * 40)
    r = slots.load()['cursor']['601']
    assert (r['status'], r['sent']) == ('RUNNING', 1)


def test_a_follow_up_during_the_handoff_is_queued_then_sent_after_it():
    import threading
    cloud(601)
    f = Fake(status='FINISHED', messages=['Done.'])
    seen = {}

    def hand(b):
        t = threading.Thread(target=lambda: seen.update(told=CW.tell(601, 'Fix the finding.', client=f)))
        t.start()
        t.join(5)
        seen['alive'] = t.is_alive()  # it must not wait for the handoff
        seen['during'] = [c for c in f.calls if c[0] == 'followup']
        seen['rec'] = dict(slots.load()['cursor']['601'])
        return 'handed'
    CW.poll(client=f, hand=hand, head_of=lambda b: 'b' * 40)
    assert seen['alive'] is False and seen['told'][0] and 'queued' in seen['told'][1]
    assert seen['during'] == [] and seen['rec']['status'] == CW.HANDING  # no follow-up before the handoff ends
    assert seen['rec']['pending'] == ['Fix the finding.']
    assert [c for c in f.calls if c[0] == 'followup'] == [('followup', 'bc_1', 'Fix the finding.')]
    r = slots.load()['cursor']['601']
    assert (r['status'], r['sent'], 'pending' in r) == ('RUNNING', 1, False)


def test_a_relay_from_another_process_during_the_handoff_does_not_deadlock(tmp_path):
    # Codex on #195: the handoff waits for MinBot, whose subprocess relays to this same agent
    import subprocess
    import sys
    cloud(601)
    f = Fake(status='FINISHED', messages=['Done.'])
    script = ("import sys; from tangentswarm import cursor_api, cursor_workers as CW\n"
              "def no(*a, **k): raise AssertionError('real Cursor API')\n"
              "cursor_api.urlopen = no\n"
              "print(CW.tell(601, 'Add the screenshots.')[1])\n")
    out = {}

    def hand(b):
        env = dict(os.environ, SWARM_SLOTS_STATE=str(slots.STATE), SWARM_EVENTS_DB=str(tmp_path / 'ev.sqlite'))
        out['p'] = subprocess.run([sys.executable, '-c', script], env=env, capture_output=True, text=True,
                                  timeout=60, cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        return 'handed'
    CW.poll(client=f, hand=hand, head_of=lambda b: 'b' * 40)
    assert out['p'].returncode == 0 and 'queued' in out['p'].stdout, out['p'].stderr
    assert ('followup', 'bc_1', 'Add the screenshots.') in f.calls
    assert slots.load()['cursor']['601']['status'] == 'RUNNING'


def test_a_queued_follow_up_that_failed_is_sent_on_the_next_pass():
    cloud(601, status='FINISHED', pending=['Fix it.'])
    f = Fake(fail='HTTP 503')
    CW.poll(client=f)
    assert slots.load()['cursor']['601']['pending'] == ['Fix it.']
    f = Fake()
    CW.poll(client=f)
    r = slots.load()['cursor']['601']
    assert f.calls == [('followup', 'bc_1', 'Fix it.')] and (r['status'], r['sent'], 'pending' in r) == ('RUNNING', 1, False)


def test_a_new_follow_up_keeps_the_queued_ones_and_goes_after_them():
    # Codex on #195: a new tell replaced the queue, so a queued answer could be lost
    cloud(601, status='FINISHED', pending=['Answer: new colors.'])
    f = Fake(fail='HTTP 503')
    ok, note = CW.tell(601, 'Codex finding: fix the test.', client=f)
    assert ok and 'queued' in note and slots.load()['cursor']['601']['pending'] == ['Answer: new colors.', 'Codex finding: fix the test.']
    f = Fake()
    assert CW.tell(601, 'One more.', client=f)[0]
    assert [c[2] for c in f.calls] == ['Answer: new colors.', 'Codex finding: fix the test.', 'One more.']
    r = slots.load()['cursor']['601']
    assert (r['sent'], 'pending' in r) == (3, False)


class Expired(Fake):
    """An agent that ended: follow-ups are refused, the status says EXPIRED."""
    def followup(self, agent, text):
        self.calls.append(('followup', agent, text))
        raise cursor_api.CursorError('HTTP 409: the agent expired')


def test_an_agent_that_ended_with_queued_follow_ups_is_closed_out():
    # Codex on #195: a failed queued send skipped the status read, so an expired agent held a slot for good
    cloud(601, pending=['Answer: new colors.'])
    f = Expired(status='EXPIRED')
    notes = CW.poll(client=f)
    assert ('status', 'bc_1') in f.calls
    r = slots.load()['cursor']['601']
    assert r['status'] == 'EXPIRED' and 'pending' not in r and r['undelivered'] == ['Answer: new colors.']
    assert any('NEEDS_WORKER' in n and '1 follow-up(s) not delivered' in n for n in notes), notes
    assert CW.busy(slots.load()) == []  # the cloud slot is free
    f.calls.clear()
    assert CW.poll(client=f) == [] and f.calls == []  # an ended agent is not polled again
    out = []
    CW.report(out.append)
    assert 'NOT DELIVERED 1' in out[0]


@pytest.mark.parametrize('status', ['FINISHED', 'RUNNING'])
def test_a_live_agent_with_unsent_follow_ups_is_not_handed_off(status):
    cloud(601, pending=['Fix it.'])
    f = Fake(status=status, fail=None)
    f.followup = lambda agent, text: (_ for _ in ()).throw(cursor_api.CursorError('HTTP 503'))
    CW.poll(client=f, hand=lambda b: pytest.fail('feedback not in yet'), ask=lambda b, q: pytest.fail('no'),
            head_of=lambda b: 'b' * 40)
    r = slots.load()['cursor']['601']
    assert ('status', 'bc_1') in f.calls and r['pending'] == ['Fix it.'] and r['status'] == 'RUNNING'


def test_a_handoff_left_by_a_dead_poll_is_picked_up_again():
    cloud(601, status=CW.HANDING, handing_at=1000.0)
    handed = []
    CW.poll(client=Fake(status='FINISHED', messages=['Done.']), hand=lambda b: handed.append(b) or 'handed',
            head_of=lambda b: 'b' * 40, now=1000.0 + 60)
    assert handed == []  # still fresh: another poll may be on it
    CW.poll(client=Fake(status='FINISHED', messages=['Done.']), hand=lambda b: handed.append(b) or 'handed',
            head_of=lambda b: 'b' * 40, now=1000.0 + CW.HANDING_TTL + 1)
    assert handed == ['fix-it'] and slots.load()['cursor']['601']['status'] == 'FINISHED'


def test_a_failed_handoff_leaves_the_worker_live_for_the_next_pass():
    cloud(601)

    def hand(b):
        raise RuntimeError('gh: 502')
    CW.poll(client=Fake(status='FINISHED', messages=['Done.']), hand=hand, head_of=lambda b: 'b' * 40)
    assert slots.load()['cursor']['601']['status'] == 'RUNNING'


def test_a_relay_from_inside_the_completion_step_does_not_deadlock():
    cloud(601)
    f = Fake(status='FINISHED', messages=['Done.'])
    CW.poll(client=f, hand=lambda b: CW.tell(601, 'note', client=f)[1], head_of=lambda b: 'b' * 40)
    assert ('followup', 'bc_1', 'note') in f.calls


def test_a_failed_conversation_read_is_retried_not_handed_off():
    cloud(601)
    f = Fake(status='FINISHED')
    f.fail_conversation = 'HTTP 503'
    notes = CW.poll(client=f, hand=lambda b: pytest.fail('never hand off an unread run'), head_of=lambda b: 'b' * 40)
    assert slots.load()['cursor']['601']['status'] == 'RUNNING' and 'HTTP 503' in notes[0]


def test_a_failed_head_read_is_retried_not_handed_off():
    cloud(601)

    def head(b):
        raise RuntimeError('gh: timeout')
    CW.poll(client=Fake(status='FINISHED', messages=['Done.']), hand=lambda b: pytest.fail('no handoff'),
            head_of=head)
    assert slots.load()['cursor']['601']['status'] == 'RUNNING'
    with pytest.raises(RuntimeError):
        CW.branch_head('fix-it', sh=lambda argv: '')


def test_the_cloud_fallback_brief_names_the_stacked_base(tmp_path):
    """Codex on PR #296 (tangentswarm #164): with no brief file, the cloud brief is built from the
    unstarted record, which names the branch the PR builds on."""
    slots.unstarted_add(601, branch='fix-it', cloud=True, on=[600, 'avo-parser'])
    c = Fake()
    CW.start(601, 'fix-it', 412, None, client=c, sh=labels_sh([]), now=5.0)
    _, prompt, _ = c.calls[0]
    assert 'cut from origin/avo-parser' in prompt and '(base avo-parser,' in prompt


def test_a_failed_head_read_at_start_launches_no_agent(tmp_path):
    slots.unstarted_add(601, branch='fix-it', cloud=True)
    c = Fake()
    sh = lambda argv: 'ISSUE' if argv[:3] == ['gh', 'issue', 'view'] else ''
    with pytest.raises(RuntimeError):
        CW.start(601, 'fix-it', 412, None, client=c, sh=sh)
    assert not c.calls and '601' in slots.load()['unstarted']
    from tangentswarm import eventdb
    assert eventdb.store().rows("event='worker-start'") == []  # tangentswarm #231: no agent ran


def test_the_remote_handoff_marks_ready_asks_codex_and_moves_the_card():
    from test_stophook import G
    head = 'c' * 40
    g = G(head, branch='fix-it')
    calls = []
    line = stophook.hand_off_remote('fix-it', g=g, sh=calls.append)
    assert calls == [['gh', 'pr', 'ready', '7', '-R', stophook.REPO],
                     ghretry.comment_argv(stophook.REPO, 7, '@codex review')]
    assert g.moves == [('ITEM7', 'Auto Review')] and 'Marked the pull request ready' in line


def test_the_remote_handoff_holds_a_conflicting_head():
    from test_stophook import G
    g = G('c' * 40, branch='fix-it')
    full = g['fetch'](7)
    full['mergeable'] = 'CONFLICTING'
    calls = []
    line = stophook.hand_off_remote('fix-it', g=g, sh=calls.append)
    assert calls == [] and 'does not merge cleanly' in line


def test_a_cloud_question_goes_on_the_pr_with_no_worktree(monkeypatch):
    from test_stophook import G
    from tangentswarm import questioncard as qc
    g = G('c' * 40, branch='fix-it')
    g['project_id'], g['STATUS_FIELD'] = (lambda: 'PROJ'), 'FIELD'
    monkeypatch.setattr(qc, 'info', lambda g, n, repo: {'title': 't', 'body': 'b', 'mergeable': 'MERGEABLE'})
    monkeypatch.setattr(qc, 'summarize', lambda *a, **k: None)
    calls = []
    line = stophook.needs_input(None, 'fix-it', None, g=g, sh=calls.append, question='Old colors or new?')
    assert calls[0][-1] == board.OPTION[board.NEEDS_INPUT]
    assert calls[1][:4] == ['gh', 'pr', 'comment', '7'] and 'Old colors or new?' in calls[1][-1]
    assert 'the worker stopped with a question' in line


def _question_gate(monkeypatch, col=board.IN_PROGRESS):
    from test_stophook import G
    from tangentswarm import questioncard as qc
    g = G('c' * 40, col=col, branch='fix-it')
    g['project_id'], g['STATUS_FIELD'] = (lambda: 'PROJ'), 'FIELD'
    monkeypatch.setattr(qc, 'info', lambda g, n, repo: {'title': 't', 'body': 'b', 'mergeable': 'MERGEABLE'})
    monkeypatch.setattr(qc, 'summarize', lambda *a, **k: None)
    return g


def test_a_cloud_question_with_no_runner_is_posted_through_the_real_runner(monkeypatch):
    # Codex on #195: the cloud poll calls needs_input with no sh; it must not crash after the move
    from tangentswarm import tick
    g = _question_gate(monkeypatch)
    calls = []
    monkeypatch.setattr(tick, 'sh', lambda argv, check=False: calls.append(argv) or '')
    line = stophook.needs_input(None, 'fix-it', None, g=g, question='Old colors or new?')
    assert any(c[:4] == ['gh', 'pr', 'comment', '7'] and 'Old colors or new?' in c[-1] for c in calls)
    assert 'Moved the card to Needs Input' in line


def test_a_question_whose_post_failed_after_the_move_is_posted_on_the_retry(monkeypatch):
    def failing(argv):
        if argv[:3] == ['gh', 'pr', 'comment']:
            raise RuntimeError('gh: 502')
    with pytest.raises(RuntimeError):
        stophook.needs_input(None, 'fix-it', None, g=_question_gate(monkeypatch), sh=failing, question='Old or new?')
    calls = []  # the card is in Needs Input now: the retry still posts, and does not move it again
    line = stophook.needs_input(None, 'fix-it', None, g=_question_gate(monkeypatch, board.NEEDS_INPUT),
                                sh=calls.append, question='Old or new?')
    assert [c[:4] for c in calls] == [['gh', 'pr', 'comment', '7']] and 'Old or new?' in calls[0][-1]
    assert 'Moved the card' in line


def test_a_new_question_on_a_card_already_in_needs_input_is_not_posted(monkeypatch):
    # the neighbor guard stays: no move was made for this question, so it is not ours to post
    calls = []
    line = stophook.needs_input(None, 'fix-it', None, g=_question_gate(monkeypatch, board.NEEDS_INPUT),
                                sh=calls.append, question='Something else?')
    assert not calls and 'not moved' in line


def test_the_daemon_polls_at_most_every_poll_interval():
    from tangentswarm import promoted
    p = promoted.Promoter.__new__(promoted.Promoter)
    ran = []
    p.poll_cursor(now=1000.0, poll=lambda: ran.append(1), thread=False)
    p.poll_cursor(now=1000.0 + CW.POLL_EVERY - 1, poll=lambda: ran.append(2), thread=False)
    p.poll_cursor(now=1000.0 + CW.POLL_EVERY, poll=lambda: ran.append(3), thread=False)
    assert ran == [1, 3]


def test_swarm_slots_and_swarm_cursor_show_the_cloud_workers(capsys):
    cloud(601)
    out = []
    slots.report(out=out.append)
    assert out[-1].startswith('cloud #601 RUNNING   agent bc_1 on fix-it follow-ups 0')
    assert CW.main([]) == 0 and 'cloud #601' in capsys.readouterr().out
