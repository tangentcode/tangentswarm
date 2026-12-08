"""swarm-unit-check (methodology #84): every swarm unit imports tangentswarm from flow-live.
Fake systemctl output and a fake /proc only; nothing reads the real host."""
import json
import os

import pytest

from tangentswarm import sanity, unitcheck as U

H = '/home/u'
LIVE = f'{H}/ver/tangentswarm.flow-live'
OLD = f'{H}/srv/swarm-tmux'
VENV = f'{H}/.venvs/swarm-tmux/bin'
CHECKOUTS = {LIVE, OLD}


def has(d):
    return d in CHECKOUTS


def exec_start(argv, pid=0):
    return (f"{{ path={argv.split()[0]} ; argv[]={argv} ; ignore_errors=no ; start_time=[n/a] ; "
            f"stop_time=[n/a] ; pid={pid} ; code=(null) ; status=0/0 }}")


def unit(state='enabled', active='active', wd=LIVE, env=f'PYTHONPATH={LIVE}', argv=f'{VENV}/python -m tangentswarm.promoted',
         pid=0):
    return dict(UnitFileState=state, ActiveState=active, WorkingDirectory=wd, Environment=env,
                ExecStart=exec_start(argv, pid), MainPID=str(pid))


# the units as they are on the host after the #84 fix
GOOD = {
    'swarm-webhook.service': unit(wd=H, env=f'PYTHONPATH={LIVE} PATH=/usr/bin:/bin PYTHONUNBUFFERED=1',
                                  argv=f'{VENV}/python -m tangentswarm.webhook --port 8772'),
    'swarm-promoted.service': unit(),
    'swarm-mcp-apikey.service': unit(env=f'TANGENTSWARM_API_KEY_FILE={H}/k PYTHONPATH={LIVE}',
                                     argv=f'{VENV}/swarm-mcp --http --auth-mode apikey --port 8766'),
    'swarm-mcp-oauth.service': unit(env=f'PYTHONPATH={LIVE} "TANGENTSWARM_AUTH_REQUIRED_SCOPES=a:read a:shell"',
                                    argv=f'{VENV}/swarm-mcp --http --auth-mode builtin --port 8767'),
    'swarm-mcp-http.service': unit(state='disabled', active='inactive', wd='!' + H, env='',
                                   argv=f'{H}/.venvs/tangentswarm/bin/swarm-mcp --http --port 8765'),
}


class Systemctl:
    def __init__(self, units, memory=None):
        self.units = units
        self.memory = memory or {}  # units in memory with no unit file row: {name: props}
        self.calls = []

    def __call__(self, *args):
        self.calls.append(args)
        if args[0] == 'list-unit-files':
            rows = [f"{u} {p['UnitFileState']} enabled" for u, p in self.units.items()]
            return '\n'.join(rows + ['swarm@.service disabled enabled']) + '\n'
        if args[0] == 'list-units':
            both = {**self.units, **self.memory}
            return ''.join(f"{u} loaded {p['ActiveState']} running x\n" for u, p in both.items()
                           if p['ActiveState'] != 'inactive' or u in self.memory)
        assert args[0] == 'show'
        p = dict({**self.units, **self.memory}[args[1]], Id=args[1])
        return ''.join(f"{k}={p[k]}\n" for k in U.PROPS if k in p)


def run_check(units, **kw):
    return {r['unit']: r for r in U.check(run=Systemctl(units), live=LIVE, has=has, **kw)}


def test_all_good_units_pass_and_the_disabled_unit_is_skipped():
    sc = Systemctl(GOOD)
    res = U.check(run=sc, live=LIVE, has=has)
    assert sorted(r['unit'] for r in res) == sorted(u for u in GOOD if u != 'swarm-mcp-http.service')
    assert all(r['ok'] for r in res), res
    shown = [a[1] for a in sc.calls if a[0] == 'show']
    assert 'swarm@.service' not in shown  # a template unit is never shown


def test_the_84_incident_unit_on_srv_swarm_tmux_fails_and_is_named(capsys, monkeypatch):
    units = dict(GOOD)
    units['swarm-mcp-apikey.service'] = unit(wd=OLD, env=f'TANGENTSWARM_API_KEY_FILE={H}/k',
                                             argv=f'{VENV}/swarm-mcp --http --auth-mode apikey --port 8766')
    res = run_check(units)
    bad = [u for u, r in res.items() if not r['ok']]
    assert bad == ['swarm-mcp-apikey.service']
    text = ' '.join(res['swarm-mcp-apikey.service']['problems'])
    assert "venv's installed tangentswarm loads" in text and f'WorkingDirectory {OLD}' in text

    monkeypatch.setattr(U, 'check', lambda live=None, units=None: list(res.values()))
    assert U.main([]) == 1
    out = capsys.readouterr()
    assert 'FAIL swarm-mcp-apikey.service' in out.out and 'swarm-mcp-apikey.service' in out.err


def test_python_m_imports_from_a_stale_working_directory_before_pythonpath():
    units = {'swarm-promoted.service': unit(wd=OLD)}  # -m: the cwd comes first on sys.path
    r = run_check(units)['swarm-promoted.service']
    assert not r['ok'] and any(f'imports tangentswarm from {OLD}' in p for p in r['problems'])


def test_pythonpath_order_and_isolated_mode():
    r = run_check({'swarm-webhook.service': unit(wd=H, env=f'PYTHONPATH={OLD}:{LIVE}')})['swarm-webhook.service']
    assert any(f'from {OLD}' in p for p in r['problems'])
    r = run_check({'swarm-webhook.service': unit(wd=H, argv=f'{VENV}/python -I -m tangentswarm.webhook')})
    assert not r['swarm-webhook.service']['ok']  # -I: PYTHONPATH is ignored


def test_execstart_script_inside_another_checkout_fails():
    units = {'swarm-events.service': unit(argv=f'{OLD}/bin/swarm-events --follow')}
    r = run_check(units)['swarm-events.service']
    assert any(f'ExecStart runs {OLD}/bin/swarm-events' in p for p in r['problems'])


def test_a_running_template_instance_is_checked_and_a_dead_one_is_not():
    """Codex on PR #80: only swarm@.service has a unit file; its instance is found in memory."""
    mem = {'swarm@w1.service': unit(state='disabled', wd=OLD, env='', argv=f'{VENV}/python -m tangentswarm.tick'),
           'swarm@w2.service': unit(state='disabled', active='inactive', wd=OLD, env=''),
           'swarm-run-x.service': unit(state='transient', wd=OLD, env='')}
    sc = Systemctl(GOOD, memory=mem)
    res = {r['unit']: r for r in U.check(run=sc, live=LIVE, has=has)}
    assert not res['swarm@w1.service']['ok'] and 'swarm@w2.service' not in res
    assert not res['swarm-run-x.service']['ok']
    assert all(r['ok'] for u, r in res.items() if u in GOOD)


def test_an_inactive_transient_unit_waiting_on_its_timer_is_skipped():
    """tangentswarm #323: list-unit-files shows the scheduled swarm-cascade-after-ratelimit unit as
    'transient' while it waits on its timer. It has no PYTHONPATH, and it must not fail the check."""
    units = dict(GOOD)
    units['swarm-cascade-after-ratelimit.service'] = unit(
        state='transient', active='inactive', wd=H, env='', argv=f'{H}/bin/swarm-advance --cascade --if-flagged')
    sc = Systemctl(units)
    res = {r['unit']: r for r in U.check(run=sc, live=LIVE, has=has)}
    assert 'swarm-cascade-after-ratelimit.service' not in res and all(r['ok'] for r in res.values())
    # Transient=yes from show is enough too (a unit file row with another state)
    units['swarm-cascade-after-ratelimit.service'] = dict(units['swarm-cascade-after-ratelimit.service'],
                                                          UnitFileState='static', Transient='yes')
    assert 'swarm-cascade-after-ratelimit.service' not in run_check(units)


def test_a_running_transient_unit_is_checked_by_its_process(tmp_path):
    """tangentswarm #323: a running transient unit counts, and its live process is checked."""
    name = 'swarm-cascade-after-ratelimit.service'
    argv = [f'{VENV}/python', f'{H}/bin/swarm-advance', '--cascade', '--if-flagged']
    units = {name: unit(state='transient', active='active', wd=H, env='',
                        argv=f'{H}/bin/swarm-advance --cascade --if-flagged', pid=77)}
    (tmp_path / 'a').mkdir()
    bad = fake_proc(tmp_path / 'a', 77, argv, H, {'PYTHONPATH': OLD})
    r = run_check(units, proc=bad)[name]
    assert not r['ok'] and all(p.startswith('process 77:') for p in r['problems'])
    assert any(f'imports tangentswarm from {OLD}' in p for p in r['problems'])
    (tmp_path / 'b').mkdir()
    good = fake_proc(tmp_path / 'b', 77, argv, H, {'PYTHONPATH': LIVE})
    r = run_check(units, proc=good)[name]
    assert r['ok'], r  # the live process imports flow-live: the unit's own Environment is not asked


def test_a_disabled_unit_that_runs_is_checked():
    units = {'swarm-mcp-http.service': unit(state='disabled', active='active', wd=OLD, env='',
                                            argv=f'{VENV}/swarm-mcp --http')}
    assert not run_check(units)['swarm-mcp-http.service']['ok']


def fake_proc(tmp_path, pid, argv, cwd, env):
    d = tmp_path / str(pid)
    d.mkdir()
    (d / 'cmdline').write_bytes(b'\0'.join(a.encode() for a in argv) + b'\0')
    os.symlink(cwd, d / 'cwd')
    (d / 'environ').write_bytes(b'\0'.join(f"{k}={v}".encode() for k, v in env.items()) + b'\0')
    return tmp_path


def test_a_process_not_restarted_after_the_drop_in_fails(tmp_path):
    """The unit file is right, but the process still runs with the old cwd and no PYTHONPATH."""
    units = {'swarm-mcp-oauth.service': unit(argv=f'{VENV}/swarm-mcp --http', pid=4242)}
    proc = fake_proc(tmp_path, 4242, [f'{VENV}/python', f'{VENV}/swarm-mcp', '--http'], OLD, {'HOME': H})
    r = run_check(units, proc=proc)['swarm-mcp-oauth.service']
    assert not r['ok'] and all(p.startswith('process 4242:') for p in r['problems'])

    proc2 = tmp_path / 'b'
    proc2.mkdir()
    fake_proc(proc2, 4242, [f'{VENV}/python', f'{VENV}/swarm-mcp', '--http'], LIVE, {'PYTHONPATH': LIVE})
    assert run_check(units, proc=proc2)['swarm-mcp-oauth.service']['ok']


def test_a_missing_process_is_a_problem(tmp_path):
    units = {'swarm-promoted.service': unit(pid=999)}
    r = run_check(units, proc=tmp_path)['swarm-promoted.service']
    assert not r['ok'] and 'cannot read /proc/999' in r['problems'][0]


def test_flow_live_without_the_package_fails():
    res = U.check(run=Systemctl({}), live=LIVE, has=lambda d: False)
    assert res and not res[0]['ok'] and 'does not hold a tangentswarm package' in res[0]['problems'][0]


@pytest.mark.parametrize('argv, cwd, env, want', [
    (['/v/bin/swarm-mcp', '--http'], '/w', {}, ('/v/bin', True)),
    (['/v/bin/python', '-m', 'x'], '/w', {}, ('/w', True)),
    (['/v/bin/python3', '-u', '-m', 'x'], '/w', {}, ('/w', True)),
    (['/v/bin/python', '-c', 'pass'], '/w', {}, ('/w', True)),
    (['/v/bin/python', '-W', 'ignore', '/s/run.py'], '/w', {}, ('/s', True)),
    (['/v/bin/python', '-E', '-m', 'x'], '/w', {}, ('/w', False)),
    (['/v/bin/python', '-Im', 'x'], '/w', {}, (None, False)),
    (['/v/bin/python', '-m', 'x'], '/w', {'PYTHONSAFEPATH': '1'}, (None, True)),
])
def test_path0(argv, cwd, env, want):
    assert U.path0(argv, cwd, env) == want


def test_systemctl_show_parsing():
    env = U.environment('A=1 "B=two words" PYTHONPATH=/x:/y')
    assert env == {'A': '1', 'B': 'two words', 'PYTHONPATH': '/x:/y'}
    assert U.exec_argvs(exec_start('/v/python -m a --p 1')) == [['/v/python', '-m', 'a', '--p', '1']]


def test_sanity_reports_a_bad_unit_and_keeps_it_when_systemctl_fails(monkeypatch):
    bad = dict(unit='swarm-mcp-apikey.service', state='enabled', active='active', pid=0, ok=False,
               problems=['unit: imports tangentswarm from /srv, not /live'])
    found = sanity.unit_findings([bad, dict(bad, unit='swarm-promoted.service', ok=True, problems=[])])
    assert [f['rule'] for f in found] == ['unit-source'] and 'swarm-mcp-apikey.service' in found[0]['text']
    assert found[0]['key'] == 'unit-source:swarm-mcp-apikey.service'

    def broken(**kw):
        raise RuntimeError('systemctl --user: exit 1: no bus')
    monkeypatch.setattr(U, 'check', broken)
    monkeypatch.setattr(sanity, 'check', lambda *a, **k: [])
    from tangentswarm import slots
    monkeypatch.setattr(slots, 'load', lambda: {})
    monkeypatch.setattr(sanity, 'cards_from_snap', lambda snap: [])
    monkeypatch.setattr(sanity, 'cards_from_board', lambda gql, b: [])
    failed = {}
    assert sanity.gather({'gql': None}, {}, 0, claudes=[], failed=failed) == []
    assert 'no bus' in failed[sanity.UNITS]
    assert sanity.where(sanity.UNITS) == 'units' and sanity.where(6) == 'project 6'


def test_main_json_and_read_error(capsys, monkeypatch):
    monkeypatch.setattr(U, 'check', lambda live=None, units=None: [dict(unit='a', state='enabled', active='active',
                                                                        pid=0, ok=True, problems=[])])
    assert U.main(['--json']) == 0 and json.loads(capsys.readouterr().out)[0]['unit'] == 'a'

    def broken(live=None, units=None):
        raise RuntimeError('no bus')
    monkeypatch.setattr(U, 'check', broken)
    assert U.main([]) == 2 and 'cannot read the units' in capsys.readouterr().err


def test_a_unit_finding_is_kept_while_the_units_are_not_read(tmp_path):
    f = sanity.unit_findings([dict(unit='swarm-webhook.service', ok=False, problems=['unit: x'])])
    path = tmp_path / 'sanity.json'
    kw = dict(apply=True, alert=lambda *a, **k: None, incident=lambda *a, **k: 'dup', path=path, grace=0)
    sanity.report(f, 100, **kw)
    lines, due = sanity.report([], 200, unread={sanity.UNITS}, **kw)
    assert not any(x.startswith('resolved') for x in lines) and due == 200 + sanity.RETRY
    assert 'units not read; its findings are kept and the check runs again' in lines
    assert f[0]['key'] in json.loads(path.read_text())['open']
    lines, _ = sanity.report([], 300, **kw)  # tangentswarm #399: a filed finding is kept as gone first
    assert any(x.startswith('gone') for x in lines) and not any(x.startswith('resolved') for x in lines)
    lines, _ = sanity.report([], 300 + sanity.FORGET, **kw)
    assert any(x.startswith('resolved') for x in lines)


# -- tangentswarm #227: only the units tangentswarm owns can fail the check --------------------

PARK = 'swarm-park-idle.service'


def test_a_foreign_swarm_unit_outside_flow_live_only_warns(capsys, monkeypatch):
    """The #227 incident: swarmbot's ~/bin backup parker matched swarm* by name only. It runs
    outside any tangentswarm checkout, so it is not owned: a warning, never a failure."""
    units = dict(GOOD)
    units['swarm-foo.service'] = unit(state='static', active='inactive', wd=H, env='',
                                      argv=f'{H}/bin/swarm-foo --idle')
    res = run_check(units)
    foo = res['swarm-foo.service']
    assert foo['ok'] and not foo['owned'] and not foo['problems']
    assert any("venv's installed tangentswarm loads" in w for w in foo['warnings'])
    assert all(r['ok'] and r['owned'] for u, r in res.items() if u in GOOD)
    assert sanity.unit_findings(list(res.values())) == []  # no incident either

    monkeypatch.setattr(U, 'check', lambda live=None, units=None: list(res.values()))
    assert U.main([]) == 0
    out = capsys.readouterr().out
    assert 'warn swarm-foo.service' in out and 'never fails' in out


def test_an_owned_name_still_fails_outside_flow_live():
    """A unit named in OWNED (here the repo's own swarm-park-idle) fails like before when it
    does not run from flow-live, even with no checkout in its paths."""
    units = {PARK: unit(state='static', active='inactive', wd=H, env='', argv=f'{H}/bin/swarm-park-idle')}
    r = run_check(units)[PARK]
    assert r['owned'] and not r['ok'] and r['problems'] and not r['warnings']


def test_owned_covers_the_deploy_units_and_the_repo_units():
    import glob
    from tangentswarm import advance, deploy
    assert {f'{u}.service' for u in deploy.UNITS} <= U.OWNED
    assert f'{advance.RERUN_UNIT}.service' in U.OWNED
    root = os.path.dirname(os.path.dirname(os.path.abspath(U.__file__)))
    shipped = {os.path.basename(p) for p in glob.glob(os.path.join(root, 'deploy', 'swarm*.service'))}
    assert shipped and shipped <= U.OWNED


def test_a_unit_in_another_checkout_is_owned_by_its_paths():
    """The #84 drift with an unknown name: its paths are in a tangentswarm checkout, so it fails."""
    for props in (unit(wd=OLD, env='', argv=f'{H}/bin/x'),
                  unit(wd=H, env=f'PYTHONPATH={OLD}', argv=f'{H}/bin/x'),
                  unit(wd=H, env='', argv=f'{OLD}/bin/swarm-x')):
        r = run_check({'swarm-new.service': props})['swarm-new.service']
        assert r['owned'] and not r['ok'], r


def test_the_marker_line_makes_a_unit_owned(tmp_path):
    f = tmp_path / 'swarm-mark.service'
    f.write_text('[Unit]\nDescription=x\n\n[Service]\nExecStart=/x\n')
    props = unit(wd=H, env='', argv=f'{H}/bin/swarm-mark')
    props['FragmentPath'] = str(f)
    r = run_check({'swarm-mark.service': props})['swarm-mark.service']
    assert not r['owned'] and r['ok']
    drop = tmp_path / 'own.conf'
    drop.write_text('[Unit]\nX-Tangentswarm = yes\n')
    props['DropInPaths'] = f'{tmp_path}/missing.conf {drop}'
    r = run_check({'swarm-mark.service': props})['swarm-mark.service']
    assert r['owned'] and not r['ok']
    props['DropInPaths'] = ''
    f.write_text('[Unit]\nX-Tangentswarm=yes\n')
    assert not run_check({'swarm-mark.service': props})['swarm-mark.service']['ok']


def test_a_running_foreign_unit_with_a_process_in_a_checkout_is_owned(tmp_path):
    props = unit(wd=H, env='', argv=f'{H}/bin/swarm-y', pid=55)
    proc = fake_proc(tmp_path, 55, [f'{VENV}/python', '-m', 'tangentswarm.y'], OLD, {})
    r = run_check({'swarm-y.service': props}, proc=proc)['swarm-y.service']
    assert r['owned'] and not r['ok']


def test_a_unit_named_on_the_command_line_is_checked_as_owned():
    units = {'swarm-foo.service': unit(wd=H, env='', argv=f'{H}/bin/swarm-foo')}
    res = U.check(run=Systemctl(units), live=LIVE, has=has, units=['swarm-foo.service'])
    assert res[0]['owned'] and not res[0]['ok']
