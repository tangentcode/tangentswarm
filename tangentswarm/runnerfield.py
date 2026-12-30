"""Where a ticket is worked: the Runner and Worker fields of a Project board (tangentswarm #189).

Michal 2026-12-08 8:27 PM ET: build the Runner and Worker fields on the Project 6 board,
filled from the swarm's own record at launch.

  Runner  single select: tmux (a local worker in a tmux window on tcode) or cursor-cloud
          (a Cursor cloud agent, tangentswarm #188). An empty Runner means tmux.
  Worker  text: where the live session is. For tmux, the window (agents:<window>); for a
          cloud agent, the agent's page.

The launchers set both fields on the issue card and the PR card (launcher.Launcher for
Project 4, tslaunch.TSLauncher for Project 6). A board with no such field is skipped with a
note: the launch never fails for a missing field. The swarm's own record (slots.json, the
'cursor' records of cursor_workers) stays the source the steps read; the fields show it on
the board.

The field ids of a project are kept in a small file cache (FIELDS_TTL s, keyed by the
project's node id), so a launch costs one card read and the mutations, not a field read.

    swarm-runner-fields show  --board N    the fields of board N, as the swarm reads them
    swarm-runner-fields ensure --board N   create the fields that board N does not have yet
"""
import argparse
import contextlib
import fcntl
import json
import os
import sys
import time
from pathlib import Path

RUNNER, WORKER = 'Runner', 'Worker'
TMUX, CLOUD = 'tmux', 'cursor-cloud'
CODEX_CLOUD, CLAUDE_CLOUD = 'codex-cloud', 'claude-cloud'  # tangentswarm #1030 (cloudworkers)
RUNNERS = (TMUX, CLOUD, CODEX_CLOUD, CLAUDE_CLOUD)
FIELDS_TTL = int(os.environ.get('SWARM_RUNNER_FIELDS_TTL', str(24 * 3600)))

FIELDS_Q = """query($id:ID!){node(id:$id){...on ProjectV2{fields(first:50){nodes{
 ...on ProjectV2FieldCommon{id name dataType} ...on ProjectV2SingleSelectField{options{id name}}}}}}}"""

ITEMS_Q = """query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){
 issueOrPullRequest(number:$n){...on Issue{projectItems(first:20){nodes{id project{id}}}}
  ...on PullRequest{projectItems(first:20){nodes{id project{id}}}}}}}"""

SET_OPTION_M = """mutation($p:ID!,$i:ID!,$f:ID!,$o:String!){updateProjectV2ItemFieldValue(input:{
 projectId:$p,itemId:$i,fieldId:$f,value:{singleSelectOptionId:$o}}){projectV2Item{id}}}"""

SET_TEXT_M = """mutation($p:ID!,$i:ID!,$f:ID!,$t:String!){updateProjectV2ItemFieldValue(input:{
 projectId:$p,itemId:$i,fieldId:$f,value:{text:$t}}){projectV2Item{id}}}"""

CREATE_RUNNER_M = """mutation($p:ID!){createProjectV2Field(input:{projectId:$p,dataType:SINGLE_SELECT,
 name:"Runner",singleSelectOptions:[
  {name:"tmux",color:GRAY,description:"A local worker in a tmux window (empty means tmux)"},
  {name:"cursor-cloud",color:BLUE,description:"A Cursor cloud agent"},
  {name:"codex-cloud",color:GREEN,description:"A Codex cloud thread"},
  {name:"claude-cloud",color:ORANGE,description:"A Claude cloud session"}]}){projectV2Field{
 ...on ProjectV2SingleSelectField{id}}}}"""

CREATE_WORKER_M = """mutation($p:ID!){createProjectV2Field(input:{projectId:$p,dataType:TEXT,
 name:"Worker"}){projectV2Field{...on ProjectV2Field{id}}}}"""


def cache_path():
    from . import paths
    return Path(os.environ.get('SWARM_RUNNER_FIELDS_CACHE') or paths.state_dir() / 'runner-fields.json')


@contextlib.contextmanager
def _locked(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(f"{path}.lock", 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def _read(path):
    try:
        d = json.loads(path.read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(path, d):
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(d, indent=1, sort_keys=True))
    os.replace(tmp, path)


def parse_fields(d):
    """{runner: {id, options: {name: option id}} or None, worker: {id} or None} from FIELDS_Q."""
    nodes = ((((d or {}).get('node') or {}).get('fields') or {}).get('nodes')) or []
    out = {'runner': None, 'worker': None}
    for f in nodes:
        name = (f or {}).get('name')
        if name == RUNNER and f.get('dataType') == 'SINGLE_SELECT':
            out['runner'] = {'id': f['id'], 'options': {o['name']: o['id'] for o in f.get('options') or []}}
        elif name == WORKER and f.get('dataType') == 'TEXT':
            out['worker'] = {'id': f['id']}
    return out


def fields(gql, project_id, path=None, now=None, max_age=None):
    """The Runner and Worker fields of the project (parse_fields), from the file cache when it
    is younger than max_age (default FIELDS_TTL). A read that finds both fields is cached;
    a project that lacks one is read again next time (a field made meanwhile is seen)."""
    path = Path(path) if path else cache_path()
    now = time.time() if now is None else now
    max_age = FIELDS_TTL if max_age is None else max_age
    with _locked(path):
        rec = _read(path).get(project_id)
    if rec and now - float(rec.get('at') or 0) < max_age:
        return rec['fields']
    got = parse_fields(gql(FIELDS_Q, id=project_id))
    if got['runner'] and got['worker']:
        with _locked(path):  # read-modify-write under the lock: another project's entry stays
            d = _read(path)
            d[project_id] = {'at': now, 'fields': got}
            _write(path, d)
    return got


def forget(project_id, path=None):
    """Drop the cached fields of the project (a set that failed may mean a stale id)."""
    path = Path(path) if path else cache_path()
    with _locked(path):
        d = _read(path)
        if d.pop(project_id, None) is not None:
            _write(path, d)


def card_items(gql, project_id, repo, n):
    """The item ids of repo#n's cards on the project (an issue or a PR)."""
    owner, name = repo.split('/')
    d = gql(ITEMS_Q, owner=owner, name=name, n=int(n))
    node = ((d or {}).get('repository') or {}).get('issueOrPullRequest') or {}
    return [it['id'] for it in ((node.get('projectItems') or {}).get('nodes') or [])
            if ((it.get('project') or {}).get('id')) == project_id]


def set_card(gql, project_id, item, runner, worker=None, path=None):
    """Set Runner (and Worker, when given) on one card. Returns a short note. A board with no
    Runner field, or no option for runner, sets nothing and says so; it never raises for that."""
    if runner not in RUNNERS:
        raise ValueError(f"unknown runner {runner!r}: one of {', '.join(RUNNERS)}")
    f = fields(gql, project_id, path=path)
    done, missing = [], []
    opt = ((f.get('runner') or {}).get('options') or {}).get(runner)
    if opt:
        try:
            gql(SET_OPTION_M, p=project_id, i=item, f=f['runner']['id'], o=opt)
        except Exception:
            forget(project_id, path)  # the next launch reads the field ids again
            raise
        done.append(f"Runner {runner}")
    else:
        missing.append(RUNNER if not f.get('runner') else f"{RUNNER} option {runner}")
    if worker is not None:
        if f.get('worker'):
            try:
                gql(SET_TEXT_M, p=project_id, i=item, f=f['worker']['id'], t=str(worker))
            except Exception:
                forget(project_id, path)
                raise
            done.append(f"Worker {worker}")
        else:
            missing.append(WORKER)
    note = ', '.join(done) or 'nothing set'
    if missing:
        note += f" (no {' or '.join(missing)} field on the board)"
    return note


def set_for(gql, project_id, repo, numbers, runner, worker=None, items=None, path=None):
    """Set Runner and Worker on the cards of repo#n for each n in numbers (the issue and its
    PR). items: {n: item id} already known (no read for those). Returns one note; a card
    that cannot be set is named in the note, so the launch goes on (the fields only show the
    swarm's record; the steps never read them back)."""
    items = dict(items or {})
    notes = []
    for n in numbers:
        try:
            ids = [items[n]] if items.get(n) else card_items(gql, project_id, repo, n)
            if not ids:
                notes.append(f"#{n}: no card")
                continue
            notes.append(f"#{n}: " + '; '.join(set_card(gql, project_id, i, runner, worker, path=path) for i in ids))
        except Exception as e:
            notes.append(f"#{n}: not set ({type(e).__name__}: {str(e)[:120]})")
    return 'runner fields: ' + ', '.join(notes)


def copy_option(gql, project_id, item, name, value):
    """Set the single-select field name of one card to the option value (any case). Returns a
    short note; a board with no such field or option sets nothing (tangentswarm #1030: the Agent
    field of the issue card goes on the PR card)."""
    for f in (((gql(FIELDS_Q, id=project_id) or {}).get('node') or {}).get('fields') or {}).get('nodes') or []:
        if (f or {}).get('name') != name:
            continue
        for o in f.get('options') or []:
            if o['name'].lower() == str(value).lower():
                gql(SET_OPTION_M, p=project_id, i=item, f=f['id'], o=o['id'])
                return f"{name} {o['name']}"
    return f"{name} not set: the board has no {name} option {value}"


def ensure(gql, project_id, path=None):
    """Create the Runner and Worker fields that the project does not have yet. Returns notes."""
    f = fields(gql, project_id, path=path, max_age=0)
    notes = []
    if not f['runner']:
        gql(CREATE_RUNNER_M, p=project_id)
        notes.append(f"made {RUNNER} ({', '.join(RUNNERS)})")
    else:
        lacking = [r for r in RUNNERS if r not in f['runner']['options']]
        notes.append(f"{RUNNER} exists" + (f"; it has no option {', '.join(lacking)}: add it on the board"
                                           if lacking else ''))
    if not f['worker']:
        gql(CREATE_WORKER_M, p=project_id)
        notes.append(f"made {WORKER} (text)")
    else:
        notes.append(f"{WORKER} exists")
    forget(project_id, path)
    return notes


def tmux_worker(window):
    """The Worker text of a tmux worker: its window in the agents session."""
    return f"agents:{window}" if window else ''


def main(argv=None):
    ap = argparse.ArgumentParser(prog='swarm-runner-fields', description=__doc__.split('\n\n')[0])
    ap.add_argument('cmd', choices=('show', 'ensure'))
    ap.add_argument('--board', type=int, required=True, help='the Project number, such as 6')
    a = ap.parse_args(argv)
    from . import board
    b = board.by_number(a.board)
    if b is None:
        print(f"no board {a.board} in the config", file=sys.stderr)
        return 2
    from .advance import hr_gate
    gql = hr_gate()['gql']
    if a.cmd == 'show':
        print(json.dumps(fields(gql, b.id, max_age=0), indent=1))
    else:
        for line in ensure(gql, b.id):
            print(line)
    return 0


if __name__ == '__main__':
    sys.exit(main())
