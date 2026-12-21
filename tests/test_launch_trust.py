"""tangentswarm #549: every swarm launch path trusts the worktree before it types the launch
line, a trust prompt is a failed launch (named, with one alert), and a brief line that was not
sent is sent again by the next run of the launch."""
import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from tangentswarm import agents, launches, p6launch as L, parking, slots, swarm_parking as sp, trust
from test_p6launch import SLUG, World

FIX = Path(__file__).parent / 'fixtures'
TRUST_SCREEN = agents.strip_ansi((FIX / 'claude_trust.ansi').read_text())
READY_SCREEN = agents.strip_ansi((FIX / 'claude_ready.ansi').read_text())
UNIT = 'swarm-w-abc'
CGROUP = f'/user.slice/{sp.SLICE}/{UNIT}.scope'


class Host:
    """The swarm_parking.Host surface that wait_ready and send_brief use."""

    def __init__(self, screens, agent='claude'):
        self.screens, self._agent = list(screens), agent
        self.t, self.sleeps, self.told, self.keys = 1000.0, 0, [], []

    def now(self):
        return self.t

    def sleep(self, s):
        self.sleeps += 1
        self.t += s

    def pane_alive(self, pane):
        return True

    def agent(self, pane):
        return self._agent, 4242

    def screen(self, pane):
        s = self.screens.pop(0) if len(self.screens) > 1 else self.screens[0]
        return s, bool(agents.detector_for('claude')(s))

    def send_key(self, pane, key):
        self.keys.append(key)

    def cgroup(self, pid):
        return CGROUP

    def shell_state(self, pane):
        return ('claude', '/wt', '')

    def tell(self, pane, text):
        self.told.append((pane, text))


# -- rule 1: the worktree is trusted before the launch line, on every launch path --------------

def test_pretrust_writes_the_trust_entry_of_the_worktree(tmp_path, monkeypatch):
    monkeypatch.setenv('CLAUDE_CONFIG_DIR', str(tmp_path))
    (tmp_path / '.claude.json').write_text(json.dumps({'projects': {}}))
    wt = tmp_path / 'bvm.fix'
    wt.mkdir()
    assert trust.is_trusted('claude', str(wt)) is False
    assert sp.pretrust(wt)['status'] == 'trusted'
    assert trust.is_trusted('claude', str(wt)) is True
    assert sp.pretrust(wt)['status'] == 'already_trusted'  # a second launch changes nothing


def test_pretrust_never_stops_a_launch_and_logs_the_warning(tmp_path, monkeypatch):
    monkeypatch.setenv('CLAUDE_CONFIG_DIR', str(tmp_path))  # no .claude.json there
    log = []
    res = sp.pretrust(tmp_path / 'wt', log=log.append)
    assert res['status'] == 'skipped' and log and 'does not exist' in log[0]


def test_swarm_launch_trusts_the_worktree_before_swarm_start_scoped(monkeypatch):
    order = []

    def run(argv, **kw):
        order.append(('run', argv[1]))
        return SimpleNamespace(returncode=0, stdout='{"pane": "%1", "unit": "u"}\n', stderr='')
    monkeypatch.setattr(launches.subprocess, 'run', run)
    rc, out = launches.start_scoped('feat/x', refuse=lambda p: None,
                                    trust=lambda wt: order.append(('trust', str(wt))) or {'status': 'trusted'})
    assert rc == 0 and out['pane'] == '%1' and 'trust_warning' not in out
    assert order == [('trust', str(launches.worktree_of('feat/x'))), ('run', 'feat/x')]


def test_swarm_launch_reports_a_trust_warning_and_still_starts(monkeypatch):
    monkeypatch.setattr(launches.subprocess, 'run', lambda argv, **kw: SimpleNamespace(
        returncode=0, stdout='{"pane": "%1", "unit": "u"}\n', stderr=''))
    rc, out = launches.start_scoped('feat/x', refuse=lambda p: None,
                                    trust=lambda wt: {'status': 'skipped', 'warning': 'config is broken'})
    assert rc == 0 and out['trust_warning'] == 'config is broken'


def test_swarm_launch_uses_the_real_pretrust_by_default(tmp_path, monkeypatch):
    monkeypatch.setenv('CLAUDE_CONFIG_DIR', str(tmp_path))
    (tmp_path / '.claude.json').write_text(json.dumps({'projects': {}}))
    monkeypatch.setattr(launches.subprocess, 'run', lambda argv, **kw: SimpleNamespace(
        returncode=0, stdout='{"pane": "%1", "unit": "u"}\n', stderr=''))
    launches.start_scoped('feat/x', refuse=lambda p: None)
    assert trust.is_trusted('claude', str(launches.worktree_of('feat/x'))) is True


class StartSP:
    """swarm_parking as p6launch.start_claude uses it: the order of its calls is kept."""

    def __init__(self, monkeypatch, order, trust_result=None):
        import contextlib
        host = SimpleNamespace(type_line=lambda pane, line: order.append(('type', pane, line)))
        monkeypatch.setattr(sp, 'Host', lambda: host)
        monkeypatch.setattr(sp, 'worktree_window', lambda h, wt, window: window)
        monkeypatch.setattr(sp, 'flocked', lambda name, blocking=True: contextlib.nullcontext(True))
        monkeypatch.setattr(sp, 'live_pane', lambda h, window: None)
        monkeypatch.setattr(sp, 'shell_for', lambda h, window, wt, existing: ('%7', False))
        monkeypatch.setattr(sp, 'scoped_command', lambda window, resume=False: (['claude'], UNIT))
        monkeypatch.setattr(sp, 'launch_line', lambda argv: ' '.join(argv))
        monkeypatch.setattr(sp, 'pretrust', lambda wt, agent='claude', **kw: (
            order.append(('trust', str(wt), agent)) or trust_result or {'status': 'trusted'}))


def test_p6_start_trusts_the_worktree_before_the_launch_line(monkeypatch):
    order = []
    StartSP(monkeypatch, order)
    monkeypatch.setattr(launches, 'send_brief', lambda pane, unit, path: order.append(('brief', pane, unit, path)))
    out = L.start_claude('tanco-16-x', '/ver/tanco.x', '/b.md')
    assert order == [('trust', '/ver/tanco.x', 'claude'), ('type', '%7', 'claude'), ('brief', '%7', UNIT, '/b.md')]
    assert out == {'window': 'tanco-16-x', 'pane': '%7', 'unit': UNIT}


def test_p6_start_reports_a_trust_warning(monkeypatch):
    StartSP(monkeypatch, [], trust_result={'status': 'skipped', 'warning': 'no config'})
    monkeypatch.setattr(launches, 'send_brief', lambda pane, unit, path: None)
    assert L.start_claude('w', '/ver/x', '/b.md')['trust_warning'] == 'no config'
    w = World_(start=lambda window, wt, path: {'window': window, 'pane': '%9', 'unit': 'u', 'trust_warning': 'no config'})
    assert 'trust: no config' in w.launcher().run()


def test_swarm_resume_trusts_the_worktree_before_the_launch_line(tmp_path, monkeypatch):
    import test_swarm_parking as tsp
    monkeypatch.setattr(sp, 'VAR', tmp_path)
    monkeypatch.setattr(sp, 'REGISTRY', tmp_path / 'swarm-parked.tsv')
    monkeypatch.setattr(sp, 'LOCKS', tmp_path / 'swarm-locks')
    wt = tmp_path / 'platform.a'
    wt.mkdir()
    room = (sp.RESUME_PARK_NEED_MB + sp.RESUME_MIN_MB) * 2 * sp.MB  # over both floors, whatever they are
    host = tsp.FakeHost([tsp.Worker('a', path=str(wt), gone=True)], memory=(room, 0))
    order = []
    monkeypatch.setattr(sp, 'pretrust', lambda w, **kw: order.append(('trust', str(w), list(host.launched))))
    monkeypatch.setattr(sp, 'resolve', lambda h, key: ('a', str(wt), 'a', None))
    monkeypatch.setattr(sp, 'has_session', lambda w: False)
    assert sp.resume_main(['a'], host=host, log=lambda s: None) == 0
    assert order == [('trust', str(wt), [])] and len(host.launched) == 1  # trusted while nothing was typed


def test_revive_trusts_the_worktree_before_the_launch_line(revive_wt):
    import test_slots as ts
    wt = revive_wt
    slots.save({'parked': {'7': dict(session='sid-7', worktree=wt)}, 'rework': {}})
    fsp, host = ts.FakeSP(wt, live={'pane': '%50', 'agent': None}), ts.FakeHost()
    seen = []
    typed = host.type_line
    host.type_line = lambda pane, line: (seen.append(list(fsp.__dict__.get('trusted', []))), typed(pane, line))
    assert slots.revive('#7', 'go', out=lambda s: None, sp=fsp, host=host, claudes=[]) == 0
    assert seen == [[wt]] and host.typed


def test_wake_trusts_the_worktree_before_the_launch_line(tmp_path):
    import test_parking as tp
    ops, wt = tp.parked_ops(tmp_path)
    fsp, host = tp.FakeSP(), tp.FakeHost(ops)
    seen = []
    typed = host.type_line
    host.type_line = lambda pane, line: (seen.append(list(fsp.__dict__.get('trusted', []))), typed(pane, line))
    ok, note = parking.wake('%55', ops=ops, sp=fsp, host=host)
    assert ok, note
    assert seen == [[str(wt)]] and host.typed


@pytest.fixture
def revive_wt(tmp_path):
    """A git worktree on branch b7, as the revive tests of test_slots use."""
    import subprocess
    w = tmp_path / 'platform.b7'
    subprocess.run(['git', 'init', '-q', '-b', 'b7', str(w)], check=True)
    subprocess.run(['git', '-C', str(w), '-c', 'user.name=t', '-c', 'user.email=t@e', 'commit', '-q',
                    '--allow-empty', '-m', 'x'], check=True)
    return str(w)


# -- rule 2: a trust prompt is a failed launch, named at once, with one alert -------------------

def test_wait_ready_fails_at_once_on_the_trust_prompt():
    host = Host([TRUST_SCREEN])
    ok, why = sp.wait_ready(host, '%7', UNIT)
    assert ok is False and sp.trust_blocked(why) and why.startswith('%7: ')
    assert host.sleeps == 0 and host.keys == []  # no wait for READY_WAIT, and no key typed at the prompt
    from tangentswarm import stuck
    assert stuck.screen_of(why).startswith('it is on the trust_prompt screen')


def test_wait_ready_still_passes_a_ready_prompt():
    assert sp.wait_ready(Host([READY_SCREEN]), '%7', UNIT) == (True, '')
    assert sp.trust_block(READY_SCREEN) is None and not sp.trust_blocked('no ready Claude prompt in pane %7')


def test_a_trust_prompt_that_shows_after_a_first_blank_frame_fails_the_launch():
    """The interleaving: the first frame is not the trust prompt yet; the next one is."""
    host = Host(['starting...', TRUST_SCREEN])
    ok, why = sp.wait_ready(host, '%7', UNIT)
    assert ok is False and sp.trust_blocked(why) and host.sleeps == 1


def test_send_brief_on_the_trust_prompt_raises_alerts_once_and_sends_nothing(brief_path):
    host, alerts_sent = Host([TRUST_SCREEN]), []

    def alert(text, key):
        alerts_sent.append((text, key))
        return True
    with pytest.raises(RuntimeError, match='trust_prompt screen'):
        launches.send_brief('%7', UNIT, brief_path, host=host, alert=alert)
    assert host.told == []
    (text, key), = alerts_sent
    assert key == f'trust-prompt:{UNIT}' and '%7' in text and 'no brief' in text


def test_the_trust_alert_goes_out_once_for_one_launch(monkeypatch, brief_path):
    from tangentswarm import alerts
    woke = []
    monkeypatch.setattr(alerts, 'wake_swarmbot', lambda why, key, **kw: woke.append(key))
    for _ in range(3):  # the start retry meets the same prompt again
        with pytest.raises(RuntimeError):
            launches.send_brief('%7', UNIT, brief_path, host=Host([TRUST_SCREEN]))
    assert woke == [f'alert:trust-prompt:{UNIT}']


def test_a_failed_alert_does_not_hide_the_failed_launch(brief_path):
    def boom(text, key):
        raise OSError('no route')
    with pytest.raises(RuntimeError, match='trust_prompt screen'):
        launches.send_brief('%7', UNIT, brief_path, host=Host([TRUST_SCREEN]), alert=boom)


def test_send_brief_with_another_failure_raises_with_no_trust_alert(brief_path):
    host, alerts_sent = Host(['working...'], agent=None), []
    host.shell_state = lambda pane: ('bash', '/wt', '$')
    with pytest.raises(RuntimeError, match='never left the shell'):
        launches.send_brief('%7', UNIT, brief_path, host=host, alert=lambda *a, **k: alerts_sent.append(a))
    assert alerts_sent == [] and host.told == []


def test_send_brief_sends_the_brief_line_to_a_ready_claude(brief_path):
    host = Host([READY_SCREEN])
    launches.send_brief('%7', UNIT, brief_path, host=host, alert=lambda *a, **k: pytest.fail('no alert'))
    assert host.told == [('%7', launches.brief_line(brief_path))]


def test_swarm_launch_keeps_the_trust_block_as_the_brief_error(brief_path):
    def send(pane, unit, path):
        launches.send_brief(pane, unit, path, host=Host([TRUST_SCREEN]), alert=lambda *a, **k: True)
    what, out = launches.launch('feat/x', brief=brief_path, start=lambda b, w: (0, {'pane': '%7', 'unit': UNIT}),
                                send=send)
    assert what == 'launched' and sp.trust_blocked(out['brief_error'])  # the launcher keeps the brief for a retry


def test_another_agent_on_the_trust_prompt_is_one_alert_and_no_brief(brief_path):
    alerts_sent, told = [], []
    st = {'state': 'blocked', 'blocked': {'kind': 'trust_prompt', 'hint': 'h'}}
    with pytest.raises(RuntimeError, match='no brief line sent'):
        L.send_brief_to('codex', '%4', brief_path, watch=lambda p, a, wait: st, tell=lambda *a, **k: told.append(a),
                        alert=lambda text, key: alerts_sent.append(key))
    assert alerts_sent == ['trust-prompt:codex:%4'] and told == []
    with pytest.raises(RuntimeError):  # another block is no trust alert
        L.send_brief_to('codex', '%4', brief_path, watch=lambda p, a, wait: {'state': 'blocked', 'blocked': {'kind': 'login'}},
                        alert=lambda text, key: pytest.fail('no trust alert'))


# -- rule 3: a brief line that was not sent is sent again ---------------------------------------

_TMP = {}


@pytest.fixture(autouse=True)
def _tmp(tmp_path):
    _TMP['p'] = tmp_path
    yield
    _TMP.clear()


def World_(**kw):
    return World(_TMP['p'], **kw)


WINDOW = f'swarm-108-{SLUG}'
FAILED = dict(pane='%9', unit='u9', brief_error='%9: agent is on the trust_prompt screen; nothing sent (h)')


def failed_start(window, wt, path):
    return dict(FAILED, window=window)


def test_a_brief_that_was_not_sent_leaves_a_record_of_the_running_worker():
    w = World_(start=failed_start)
    with pytest.raises(RuntimeError, match='brief line was not sent'):
        w.launcher().run()
    rec = L.brief_pending(w.repo, 108)
    assert (rec['window'], rec['pane'], rec['unit'], rec['agent']) == (WINDOW, '%9', 'u9', 'claude')


def test_a_start_whose_brief_was_sent_leaves_no_record():
    w = World_()
    w.launcher().run()
    assert L.brief_pending(w.repo, 108) is None


def test_the_run_again_sends_the_brief_line_and_starts_no_second_worker():
    w = World_(start=failed_start)
    with pytest.raises(RuntimeError):
        w.launcher().run()
    sent = []
    # the worker runs now, so a start is refused: before the fix the launch ended here, blank
    w2 = World_(prs=w.prs, remote=w.remote, pr_col='In Progress', refuse='a Claude already runs in /ver/x')
    notes = w2.launcher(pending_agent=lambda rec: 'claude',
                        send=lambda agent, pane, unit, path: sent.append((agent, pane, unit, str(path)))).run()
    assert w2.starts == []
    assert sent == [('claude', '%9', 'u9', str(_TMP['p'] / 'briefs' / f'{WINDOW}.md'))]
    assert notes[-1].startswith(f'brief line sent to the running Claude in {WINDOW} (%9)')
    assert L.brief_pending(w.repo, 108) is None  # dropped only after the send


def test_a_brief_that_fails_again_keeps_the_record_and_fails_the_launch():
    w = World_(start=failed_start)
    with pytest.raises(RuntimeError):
        w.launcher().run()

    def send(agent, pane, unit, path):
        raise RuntimeError('%9: agent is on the trust_prompt screen; nothing sent (h)')
    w2 = World_(prs=w.prs, remote=w.remote, pr_col='In Progress')
    with pytest.raises(RuntimeError, match='brief line was not sent again: %9: agent is on the trust_prompt'):
        w2.launcher(pending_agent=lambda rec: 'claude', send=send).run()
    assert w2.starts == [] and L.brief_pending(w.repo, 108)['pane'] == '%9'  # success is not recorded


def test_a_worker_that_is_gone_drops_the_record_and_gets_a_normal_start():
    """The state changed between the failed brief and the run again: the pane has no agent."""
    w = World_(start=failed_start)
    with pytest.raises(RuntimeError):
        w.launcher().run()
    w2 = World_(prs=w.prs, remote=w.remote, pr_col='In Progress')
    notes = w2.launcher(pending_agent=lambda rec: None, send=lambda *a: pytest.fail('no send to a dead pane')).run()
    assert len(w2.starts) == 1 and notes[-1].endswith('brief line sent')
    assert any('is gone from %9' in n for n in notes) and L.brief_pending(w.repo, 108) is None


def test_pending_agent_reads_the_window_again(monkeypatch):
    rec = dict(window='w', pane='%9', agent='claude')
    monkeypatch.setattr(L, 'running_agent', lambda pane: 'claude')
    live = {'pane': '%9', 'agent': 'claude'}
    monkeypatch.setattr(sp, 'live_pane', lambda host, window: live)
    assert L.pending_agent(rec, host=object()) == 'claude'
    live['pane'] = '%12'  # the window has another pane now: the record's pane is not the worker
    assert L.pending_agent(rec, host=object()) is None
    monkeypatch.setattr(sp, 'live_pane', lambda host, window: None)
    assert L.pending_agent(rec, host=object()) is None


def test_the_same_pr_number_in_two_repos_does_not_collide(tmp_path):
    path = tmp_path / 'pending.json'
    L.note_brief_pending('tangentcode/bvm', 70, 'bvm-70-x', '%1', 'u1', 'claude', path=path)
    L.note_brief_pending('tangentcode/tanco', 70, 'tanco-70-x', '%2', 'u2', 'claude', path=path)
    assert L.brief_pending('tangentcode/bvm', 70, path=path)['pane'] == '%1'
    assert L.drop_brief_pending('tangentcode/bvm', 70, path=path) is True
    assert L.brief_pending('tangentcode/bvm', 70, path=path) is None
    assert L.brief_pending('tangentcode/tanco', 70, path=path)['pane'] == '%2'


def test_a_drop_for_an_old_pane_keeps_the_record_of_a_newer_start(tmp_path):
    path = tmp_path / 'pending.json'
    L.note_brief_pending('tangentcode/bvm', 70, 'w', '%1', 'u1', 'claude', path=path)
    L.note_brief_pending('tangentcode/bvm', 70, 'w', '%5', 'u5', 'claude', path=path)  # a newer start
    assert L.drop_brief_pending('tangentcode/bvm', 70, pane='%1', path=path) is False
    assert L.brief_pending('tangentcode/bvm', 70, path=path)['pane'] == '%5'


def test_two_writers_of_the_pending_file_lose_no_record(tmp_path):
    path = tmp_path / 'pending.json'
    n = 24
    threads = [threading.Thread(target=L.note_brief_pending,
                                args=('tangentcode/bvm', i, f'w{i}', f'%{i}', f'u{i}', 'claude'), kwargs={'path': path})
               for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(json.loads(path.read_text())) == n
