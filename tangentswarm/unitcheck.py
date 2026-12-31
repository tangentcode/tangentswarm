"""swarm-unit-check: every swarm service must import tangentswarm from flow-live (methodology #84).

Incident (methodology #84): swarm-mcp-apikey and swarm-mcp-oauth ran from ~/srv/swarm-tmux
while the other swarm services ran from ~/ver/tangentswarm.flow-live, so a deploy to
flow-live did not reach them. This check makes that drift fail loudly.

For each swarm user unit (systemctl --user, swarm*.service) that is enabled or active, it
reads WorkingDirectory, Environment (PYTHONPATH) and ExecStart, and finds where Python would
import tangentswarm from, in the order Python uses:

  1. the first sys.path entry: the working directory for `python -m` / `-c`, or the
     directory of the script (a venv console script such as swarm-mcp: the venv bin);
  2. the PYTHONPATH entries, in order;
  3. else the installed copy in the venv (an editable install points at some other
     checkout: that is how the #84 units loaded ~/srv/swarm-tmux).

The first of 1 and 2 that holds a tangentswarm package must be flow-live. The unit fails also
when its WorkingDirectory, or a path in ExecStart, is inside a tangentswarm checkout that is
not flow-live. When the unit runs, its process is checked the same way, with the cwd and
PYTHONPATH from /proc (a drop-in that is not restarted yet shows there).

A disabled unit that is not active is skipped. Template units (name@.service) are skipped,
but their running instances (name@x.service) are checked: the units in memory (list-units)
are added to the unit files, so a running instance or transient unit is not missed.

A transient unit (systemd-run; list-unit-files shows it as 'transient') counts only while it
runs, and then only its live process is checked (tangentswarm #323): the scheduled
swarm-cascade-after-ratelimit unit waits on its timer, inactive, and must not fail a deploy.

Only the units tangentswarm owns can fail the check (tangentswarm #227). The swarm*.service
glob also finds units of other tools, such as swarmbot's old ~/bin/swarm-park-idle, which
failed a deploy and its rollback. A unit is owned when:

  1. its name is in OWNED (the deploy's UNITS and the other units this repo ships or starts);
  2. its unit file or a drop-in has the marker line X-Tangentswarm=yes (in any section); or
  3. its WorkingDirectory, a PYTHONPATH entry or an ExecStart path (or the same in its live
     process) is in flow-live or in another tangentswarm checkout: the #84 drift.

Any other unit is not owned. Its problems are printed as warnings ('warn'), and it never
fails the check. A unit named on the command line is always checked as owned.

    swarm-unit-check          print one line per unit; exit 1 if any unit fails
    swarm-unit-check --json   the results as JSON

The flow-live path is $SWARM_FLOW_LIVE, default ~/ver/tangentswarm.flow-live.
"""
import argparse
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

from . import localcfg

PATTERN = 'swarm*.service'
SKIP_STATES = ('disabled', 'masked', 'masked-runtime', 'bad', 'not-found')
PROPS = ('Id', 'UnitFileState', 'ActiveState', 'WorkingDirectory', 'Environment', 'ExecStart', 'MainPID',
         'Transient', 'FragmentPath', 'DropInPaths')
# the units tangentswarm owns by name: deploy.UNITS (kept equal by a test), the units in deploy/,
# swarm-mcp-http and advance.RERUN_UNIT
OWNED = frozenset(f'{u}.service' for u in (
    'swarm-mcp-apikey', 'swarm-mcp-oauth', 'swarm-promoted', 'swarm-webhook',
    'swarm-api', 'swarm-park-idle', 'swarm-usage', 'swarm-mcp-http', 'swarm-cascade-after-ratelimit',
    'swarm-board-store-check', 'swarm-platform-main', 'swarm-nightly-main', 'swarm-weekly-dictation',
    'swarm-status-page', 'swarm-tmux', 'swarm-hourly-tests'))
MARKER = 'x-tangentswarm'
RUNNING = ('active', 'activating', 'reloading')


def transient(props, state=None):
    """True for a transient unit (systemd-run): no unit file on disk."""
    return props.get('Transient') == 'yes' or 'transient' in (props.get('UnitFileState'), state)


def live_path():
    return os.path.realpath(os.path.expanduser(
        os.environ.get('SWARM_FLOW_LIVE') or str(localcfg.live_checkout())))


def systemctl(*args):
    """Run systemctl --user; returns stdout. Raises on a failed call."""
    r = subprocess.run(['systemctl', '--user', *args], capture_output=True, text=True, timeout=30)
    if r.returncode != 0:
        raise RuntimeError(f"systemctl --user {' '.join(args)}: exit {r.returncode}: {r.stderr.strip()[:200]}")
    return r.stdout


def has_pkg(d):
    """True when directory d holds a tangentswarm package (a checkout, or a copy of one)."""
    return bool(d) and os.path.isfile(os.path.join(d, 'tangentswarm', '__init__.py'))


def _norm(p):
    return os.path.realpath(p) if p else p


# -- reading systemd --------------------------------------------------------------------------

def unit_files(run=systemctl):
    """[(unit, state)] of the swarm*.service unit files, then the swarm*.service units in
    memory that have no file row (Codex on PR #80): a running template instance
    (swarm@x.service; only swarm@.service has a file), a transient unit, or a unit whose
    file is gone. Their state is None; check() reads it with show."""
    out = run('list-unit-files', '--type=service', '--no-legend', '--plain', '--no-pager', PATTERN)
    rows, seen = [], set()
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].endswith('.service'):
            rows.append((parts[0], parts[1]))
            seen.add(parts[0])
    out = run('list-units', '--type=service', '--all', '--no-legend', '--plain', '--no-pager', PATTERN)
    for line in out.splitlines():
        parts = line.split()
        if parts and parts[0].endswith('.service') and parts[0] not in seen:
            rows.append((parts[0], None))
            seen.add(parts[0])
    return rows


def show(unit, run=systemctl):
    """The PROPS of one unit as a dict (systemctl show prints Key=value lines)."""
    out = run('show', unit, '--no-pager', *(f'-p{p}' for p in PROPS))
    props = {}
    for line in out.splitlines():
        k, sep, v = line.partition('=')
        if sep:
            props.setdefault(k, v)  # ExecStart can repeat in old systemd output; the first wins
    return props


def exec_argvs(value):
    """The argv lists in a systemctl show ExecStart value: '{ path=... ; argv[]=a b c ; ... }'."""
    out = []
    for chunk in value.split('argv[]=')[1:]:
        argv = chunk.split(' ; ', 1)[0].strip()
        try:
            out.append(shlex.split(argv))
        except ValueError:
            out.append(argv.split())
    return out


def environment(value):
    """A systemctl show Environment value (KEY=v pairs, quoted when they hold spaces) as a dict."""
    try:
        words = shlex.split(value or '')
    except ValueError:
        words = (value or '').split()
    return dict(w.split('=', 1) for w in words if '=' in w)


# -- where Python imports from ----------------------------------------------------------------

def path0(argv, cwd, env):
    """(first sys.path entry or None, PYTHONPATH honoured) for this argv, like CPython does."""
    if not argv:
        return None, True
    safe = bool(env.get('PYTHONSAFEPATH'))
    use_env = True
    if not os.path.basename(argv[0]).startswith('python'):
        return os.path.dirname(_norm(argv[0])), True  # a script (a venv console script)
    args = argv[1:]
    i = 0
    while i < len(args):
        a = args[i]
        if a == '-' or not a.startswith('-'):
            if a == '-':
                return (None if safe else cwd), use_env
            return (None if safe else os.path.dirname(_norm(os.path.join(cwd or '/', a)))), use_env
        if a.startswith('--'):
            i += 1
            continue
        flags = a[1:]
        for j, c in enumerate(flags):
            if c == 'I':
                use_env, safe = False, True
            elif c == 'E':
                use_env = False
            elif c == 'P':
                safe = True
            elif c in 'mc':
                return (None if safe else cwd), use_env
            elif c in 'WX':
                if j == len(flags) - 1:
                    i += 1  # the value is the next word
                break
        i += 1
    return (None if safe else cwd), use_env


def import_root(argv, cwd, env, has=has_pkg):
    """The directory tangentswarm is imported from, or None (then the venv's installed copy loads)."""
    first, use_env = path0(argv, cwd, env)
    entries = [first] if first else []
    if use_env:
        entries += [p for p in (env.get('PYTHONPATH') or '').split(':') if p]
    for e in entries:
        e = _norm(os.path.join(cwd or '/', e))
        if has(e):
            return e
    return None


def checkout_of(path, has=has_pkg):
    """The tangentswarm checkout that holds path (path or a parent has the package), or None."""
    p = _norm(path)
    while p and p != '/':
        if has(p):
            return p
        p = os.path.dirname(p)
    return None


def problems(argv, cwd, env, live, has=has_pkg, where='unit'):
    """The reasons this argv/cwd/env does not run flow-live code ([] when it does)."""
    out = []
    root = import_root(argv, cwd, env, has)
    if root is None:
        out.append(f"{where}: no sys.path entry holds flow-live (PYTHONPATH={env.get('PYTHONPATH') or 'unset'}); "
                   f"the venv's installed tangentswarm loads, not {live}")
    elif root != live:
        out.append(f"{where}: imports tangentswarm from {root}, not {live}")
    co = checkout_of(cwd, has) if cwd else None
    if co and co != live:
        out.append(f"{where}: WorkingDirectory {cwd} is in the checkout {co}, not {live}")
    for a in argv:
        if a.startswith('/'):
            co = checkout_of(a, has)
            if co and co != live:
                out.append(f"{where}: ExecStart runs {a} from the checkout {co}, not {live}")
    return out


# -- processes --------------------------------------------------------------------------------

def proc_info(pid, proc=Path('/proc')):
    """(argv, cwd, env) of a live process, or None when it is gone or not readable."""
    base = Path(proc) / str(pid)
    try:
        argv = [a for a in (base / 'cmdline').read_bytes().decode(errors='replace').split('\0') if a]
        cwd = os.readlink(base / 'cwd').removesuffix(' (deleted)')
        raw = (base / 'environ').read_bytes().decode(errors='replace').split('\0')
    except OSError:
        return None
    return argv, cwd, dict(w.split('=', 1) for w in raw if '=' in w)


# -- ownership (tangentswarm #227) ------------------------------------------------------------

def marked(props):
    """True when the unit file or one of its drop-ins has the line X-Tangentswarm=yes."""
    paths = [props.get('FragmentPath') or ''] + (props.get('DropInPaths') or '').split()
    for f in paths:
        if not f:
            continue
        try:
            text = Path(f).read_text(errors='replace')
        except OSError:
            continue
        for line in text.splitlines():
            k, sep, v = line.partition('=')
            if sep and k.strip().lower() == MARKER and v.strip().lower() in ('yes', 'true', '1', 'on'):
                return True
    return False


def touches(argvs, cwd, env, live, has=has_pkg):
    """True when cwd, a PYTHONPATH entry or an absolute ExecStart path is in flow-live or in
    another tangentswarm checkout."""
    paths = [cwd] + [p for p in (env.get('PYTHONPATH') or '').split(':') if p]
    paths += [a for argv in argvs for a in argv if a.startswith('/')]
    for p in paths:
        if not p:
            continue
        p = _norm(os.path.join(cwd or '/', p))
        if p == live or p.startswith(live + '/') or checkout_of(p, has):
            return True
    return False


# -- the check --------------------------------------------------------------------------------

def check_unit(unit, props, live, has=has_pkg, proc=Path('/proc'), process_only=False, owned=True):
    """One result dict: unit, state, active, pid, owned, ok, problems, warnings. process_only:
    when the unit has a main process, check only that process (a running transient unit,
    tangentswarm #323). owned: True, or None to find it (tangentswarm #227). The problems of a
    unit that is not owned go in warnings, and it is ok."""
    pid = int(props.get('MainPID') or 0)
    env = environment(props.get('Environment'))
    cwd = props.get('WorkingDirectory') or ''
    cwd = cwd.lstrip('!-+')  # the systemd prefixes: '!' (ignore the user), '-' (may be absent)
    if cwd in ('', '~'):
        cwd = os.path.expanduser('~')  # a user unit runs in $HOME when it has none ('~' is $HOME too)
    found = []
    argvs = exec_argvs(props.get('ExecStart') or '')
    if owned is None:
        owned = unit in OWNED or marked(props) or touches(argvs, cwd, env, live, has)
    if not (process_only and pid > 0):
        if not argvs:
            found.append(f"unit: cannot read ExecStart ({(props.get('ExecStart') or 'empty')[:80]})")
        for argv in argvs:
            found += problems(argv, cwd, env, live, has, 'unit')
    if pid > 0:
        info = proc_info(pid, proc)
        if info is None:
            found.append(f"process {pid}: cannot read /proc/{pid} (cmdline, cwd, environ)")
        else:
            found += problems(info[0], info[1], info[2], live, has, f"process {pid}")
            owned = owned or touches([info[0]], info[1], info[2], live, has)
    return dict(unit=unit, state=props.get('UnitFileState') or '', active=props.get('ActiveState') or '',
                pid=pid, owned=owned, ok=not (owned and found), problems=found if owned else [],
                warnings=[] if owned else found)


def check(run=systemctl, live=None, has=has_pkg, proc=Path('/proc'), units=None):
    """The results for every swarm unit that is enabled or active. units: names to check
    instead of the swarm*.service list (each one is checked whatever its state, as owned).
    A unit of the list that tangentswarm does not own only warns (tangentswarm #227).
    Raises when systemctl cannot be read."""
    live = _norm(live or live_path())
    out = []
    if not has(live):
        out.append(dict(unit='(flow-live)', state='', active='', pid=0, owned=True, ok=False, warnings=[],
                        problems=[f"{live} does not hold a tangentswarm package"]))
    names = [(u, None) for u in units] if units else unit_files(run)
    for unit, state in names:
        if unit.endswith('@.service'):
            continue
        props = show(unit, run)
        running = props.get('ActiveState') in RUNNING
        trans = transient(props, state)
        if units is None:
            st = props.get('UnitFileState') or state or ''
            # a unit with no file row (an instance) or a transient unit (one that waits on its
            # timer, tangentswarm #323) counts only while it runs
            if not running and (state is None or trans or st in SKIP_STATES):
                continue
        out.append(check_unit(unit, props, live, has, proc, process_only=trans and running,
                              owned=True if units else None))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(prog='swarm-unit-check', description=__doc__.split('\n', 1)[0])
    ap.add_argument('--json', action='store_true', help='print the results as JSON')
    ap.add_argument('--live', help='the flow-live checkout (default: $SWARM_FLOW_LIVE or [swarm] live_checkout)')
    ap.add_argument('units', nargs='*', help='check these units instead of every swarm*.service unit')
    a = ap.parse_args(argv)
    try:
        res = check(live=a.live, units=a.units or None)
    except Exception as e:
        print(f"swarm-unit-check: FAIL: cannot read the units: {e}", file=sys.stderr)
        return 2
    bad = [r for r in res if not r['ok']]
    if a.json:
        print(json.dumps(res, indent=1))
    else:
        for r in res:
            tag = 'FAIL' if not r['ok'] else 'warn' if r.get('warnings') else 'ok  '
            note = '' if r.get('owned', True) else ', not tangentswarm\'s: never fails'
            print(f"{tag} {r['unit']} ({r['state'] or '-'}, {r['active'] or '-'}{note})")
            for p in r['problems'] + r.get('warnings', []):
                print(f"     {p}")
        if not res:
            print("no swarm units found")
    if bad:
        print(f"swarm-unit-check: FAIL: {len(bad)} unit(s) do not run from {_norm(a.live or live_path())}: "
              + ', '.join(r['unit'] for r in bad), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
