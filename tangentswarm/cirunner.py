"""swarm-ci-runner: CI on the self-hosted GitHub Actions runner on tcode (tangentswarm #532).

Michal (Dec 13, 2026 3:51 PM ET): the CI runs that remain after #531 run on a self-hosted
runner on tcode, so they cost no Actions minutes. The runner is an org-level runner
(tangentcode). It runs under the memnar user as the systemd user units in deploy/
(gh-runner@.service, gh-runner.slice). docs/ci-runner.md has the host setup.

This module has the parts that are code:

  check       Read the workflow files of a repo (or of a checkout) and name each job that
              breaks a runner rule. The rules:
                1. A Linux job runs on the labels LABELS ([self-hosted, linux, tcode]). A
                   job on a GitHub-hosted Linux runner (ubuntu-*) costs minutes: a problem.
                2. A self-hosted job names every label in LABELS. A bare `self-hosted` can
                   match a runner that is not tcode.
                3. A workflow that runs on pull_request_target uses no self-hosted runner.
                   It runs with the secrets of the base repo and can check out code from a
                   pull request, and a job on tcode runs as memnar. Such a workflow stays
                   on a GitHub-hosted runner (no-work-prs).
                4. A Windows or macOS job stays GitHub-hosted, and runs only on the nightly
                   schedule: the workflow has only the schedule trigger, or the `if` of
                   the job has the text github.event_name == 'schedule'. The check reads
                   the text. It does not evaluate the expression.
                5. A runs-on that the check cannot read is a problem, not a pass.
              A job that calls a reusable workflow of the same repo (uses:
              ./.github/workflows/x.yml) runs x.yml with the events of the caller. So
              x.yml is checked with the triggers of every workflow that calls it, also
              through other calls: rule 3 holds for a workflow that a pull_request_target
              workflow calls. A call from a pull_request_target workflow that the check
              cannot follow (another repo, a file that is not there) is a problem.
              Rules 1 and 4 are for the workflows that move to tcode: MOVED. The issue
              names rs, mna and web of platform, and every workflow of the other repos.
              Rules 2, 3 and 5 are for every workflow of every repo.
  verify-run  Read one workflow run after it ended. Pass only when every job ran on a tcode
              runner (or is an allowed GitHub-hosted job that is not Linux) and GitHub
              shows no billed minutes for it. This is the evidence for "runs on tcode,
              no billed minutes". A read that fails is not a pass (exit 2).
  clean       The job hook of the runner (bin/gh-runner-clean.sh): empty the workspace of
              the job before it starts and after it ends, so each job gets a clean
              workdir and no private code stays on disk between jobs.
  plan        Print the setup commands for the RUNNERS runner instances.

The concurrency cap is the number of runner instances: one runner runs one job at a time.
RUNNERS (default 2) instances run in gh-runner.slice, which caps their CPU and memory
together, so CI cannot starve the swarm Claudes.

    swarm-ci-runner check [owner/repo ...] [--ref REF]   exit 1 if a rule is broken
    swarm-ci-runner check --dir PATH                     the workflows of a checkout
    swarm-ci-runner verify-run owner/repo RUN_ID         exit 0 pass, 1 fail, 2 not read
    swarm-ci-runner clean                                the job hook (reads the env)
    swarm-ci-runner plan                                 the setup commands

Environment: SWARM_CI_RUNNER_LABELS (default "self-hosted linux tcode"), SWARM_CI_RUNNERS
(default 2), SWARM_CI_RUNNER_NAME (the runner name prefix, default "tcode"),
SWARM_CI_RUNNER_HOME (default ~/actions-runner), SWARM_CI_REPOS (the repos `check` reads
by default), SWARM_CI_ORG (default: the owner of [project]), SWARM_CI_MOVED (the workflows that move,
"owner/repo=a.yml,b.yml ..."; a repo that is not named moves every
workflow). Each has a key in [ci_runner] of config.toml, which the variable overrides.
"""
import argparse
import json
import os
import re
import shutil
import sys
from pathlib import Path

from . import localcfg

LABELS = tuple(x.lower() for x in localcfg.env_words(
    'SWARM_CI_RUNNER_LABELS', 'ci_runner', 'labels', default=('self-hosted', 'linux', localcfg.HOST)))
RUNNERS = int(os.environ.get('SWARM_CI_RUNNERS', '2'))
NAME = localcfg.env_or('SWARM_CI_RUNNER_NAME', 'ci_runner', 'name', default=localcfg.HOST)
ORG = localcfg.env_or('SWARM_CI_ORG', 'ci_runner', 'org', default=localcfg.OWNER)
RUNNER_HOME = Path(os.environ.get('SWARM_CI_RUNNER_HOME', str(Path.home() / 'actions-runner')))
REPOS = localcfg.env_words('SWARM_CI_REPOS', 'ci_runner', 'repos')
MOVED = {repo: frozenset(x for x in files.split(',') if x) for repo, _, files in (
    item.partition('=') for item in localcfg.env_words('SWARM_CI_MOVED', 'ci_runner', 'moved'))}
SELF_HOSTED = 'self-hosted'
UNSAFE_TRIGGER = 'pull_request_target'
NIGHTLY = 'schedule'
HOSTED_GROUP = 'GitHub Actions'  # the runner group name of every GitHub-hosted runner
EXPR = re.compile(r'\$\{\{.*?\}\}', re.S)
MATRIX_EXPR = re.compile(r'^\$\{\{\s*matrix\.([A-Za-z_][\w-]*)\s*\}\}$')
NIGHTLY_IF = re.compile(r"github\.event_name\s*==\s*['\"]schedule['\"]")
# GitHub-hosted runner labels: ubuntu-latest, ubuntu-24.04-arm, windows-2022, macos-14
HOSTED = re.compile(r'^(ubuntu|windows|macos)(-|$)')
LOCAL_CALL = re.compile(r'^\./\.github/workflows/([^/@\s]+\.ya?ml)$')


# -- check: the workflow rules ---------------------------------------------------------------

def triggers(doc):
    """The event names of a workflow. PyYAML reads the key `on` as True (YAML 1.1)."""
    doc = doc if isinstance(doc, dict) else {}
    on = doc['on'] if 'on' in doc else doc.get(True)
    if isinstance(on, str):
        return {on}
    if isinstance(on, (list, tuple)):
        return {str(x) for x in on}
    if isinstance(on, dict):
        return {str(k) for k in on}
    return set()


def _matrix_values(job, name):
    """The values that matrix.<name> takes in job, or None when they cannot be read."""
    strategy = job.get('strategy')
    matrix = strategy.get('matrix') if isinstance(strategy, dict) else None
    if not isinstance(matrix, dict):
        return None
    values = []
    base = matrix.get(name)
    if isinstance(base, list):
        values += base
    elif base is not None:
        return None  # an expression (fromJSON) or a scalar: not a list the check can read
    include = matrix.get('include')
    if isinstance(include, list):
        values += [row[name] for row in include if isinstance(row, dict) and name in row]
    elif include is not None:
        return None
    return values or None


def _labels(value):
    """One runs-on value as a tuple of lower-case labels, or None when it cannot be read."""
    if isinstance(value, dict):  # runs-on: {group: ..., labels: ...}
        value = value.get('labels')
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not value or not all(isinstance(x, str) and x.strip() for x in value):
        return None
    if any(EXPR.search(x) for x in value):
        return None
    return tuple(x.strip().lower() for x in value)


def job_runners(job):
    """Each label set that job can run on: one, or one for each matrix value. None when the
    job has no runs-on (it calls a reusable workflow). A label set that the check cannot
    read is None in the list."""
    if 'runs-on' not in job:
        return None
    value = job['runs-on']
    raw = value.get('labels') if isinstance(value, dict) else value
    items = [raw] if isinstance(raw, str) else raw
    if not isinstance(items, list) or not items:
        return [None]
    spots = [i for i, x in enumerate(items) if isinstance(x, str) and EXPR.search(x)]
    if not spots:
        return [_labels(items)]
    m = MATRIX_EXPR.match(items[spots[0]].strip()) if len(spots) == 1 else None
    values = _matrix_values(job, m.group(1)) if m else None
    if not values:
        return [None]
    out = []
    for v in values:
        if isinstance(v, list) and len(items) == 1:  # the matrix value is the whole label list
            out.append(_labels(v))
        elif isinstance(v, str):
            out.append(_labels(items[:spots[0]] + [v] + items[spots[0] + 1:]))
        else:
            out.append(None)
    return out


def hosted_os(labels):
    """'linux', 'windows' or 'macos' for a GitHub-hosted label set, else ''."""
    for x in labels:
        m = HOSTED.match(x)
        if m:
            return 'linux' if m.group(1) == 'ubuntu' else m.group(1)
    return ''


def nightly_only(doc, job):
    """True if job can run only on the nightly schedule (rule 4; a text check)."""
    if triggers(doc) == {NIGHTLY}:
        return True
    cond = job.get('if')
    return isinstance(cond, str) and bool(NIGHTLY_IF.search(cond))


def moves(repo, name):
    """True if workflow file name of repo must move to tcode (rules 1 and 4 apply). A repo
    that MOVED does not name (and a checkout with no repo name) moves every workflow."""
    return repo not in MOVED or name in MOVED[repo]


def calls(doc):
    """The reusable workflow calls of a parsed workflow: [(job, uses text, file name or None)].
    The file name is set for a call of a workflow file of the same repo."""
    jobs = doc.get('jobs') if isinstance(doc, dict) else None
    out = []
    for name, job in (jobs.items() if isinstance(jobs, dict) else []):
        if isinstance(job, dict) and 'runs-on' not in job and 'uses' in job:
            uses = job['uses']
            m = LOCAL_CALL.match(uses.strip()) if isinstance(uses, str) else None
            out.append((str(name), uses, m.group(1) if m else None))
    return out


def workflow_problems(doc, labels=None, move=True, inherited=(), known=None):
    """The rule breaks of one parsed workflow: [(job, text)]. [] when it keeps the rules.
    move False: the workflow does not have to move to tcode (rules 1 and 4 are off).
    inherited: the triggers of the workflows that call this one (a reusable workflow runs
    with the events of its caller). known: the workflow file names that are checked with
    it; None when the workflow is checked alone, and then no call can be followed."""
    want = tuple(LABELS if labels is None else labels)
    if not isinstance(doc, dict):
        return [('', 'the workflow is not a YAML mapping: it cannot be checked')]
    jobs = doc.get('jobs')
    if not isinstance(jobs, dict):
        return [('', 'the workflow has no jobs mapping: it cannot be checked')]
    unsafe = UNSAFE_TRIGGER in triggers(doc) or UNSAFE_TRIGGER in inherited
    followed = {name: target for name, _, target in calls(doc)}
    asked = '[' + ', '.join(want) + ']'
    out = []
    for name, job in jobs.items():
        if not isinstance(job, dict):
            out.append((str(name), 'the job is not a mapping: it cannot be checked'))
            continue
        sets = job_runners(job)
        if sets is None:
            # a call of a reusable workflow: the called file is checked with these triggers
            # (check_texts). In a pull_request_target context a call that cannot be followed
            # can reach the runner, so it is a problem and not a pass.
            target = followed.get(str(name))
            if unsafe and (target is None or known is None or target not in known):
                out.append((str(name), f'a {UNSAFE_TRIGGER} workflow calls a workflow that cannot be checked '
                                       f'({job.get("uses")!r}): it can use a self-hosted runner'))
            continue
        seen = set()
        for labels_ in sets:
            if labels_ is None:
                text = f'runs-on cannot be read ({job.get("runs-on")!r}): name the labels {asked} or a GitHub-hosted runner'
            elif SELF_HOSTED in labels_:
                missing = [x for x in want if x not in labels_]
                if unsafe:
                    text = (f'a {UNSAFE_TRIGGER} workflow must not use a self-hosted runner '
                            f'({", ".join(labels_)}): it can run code from a pull request as this user on {NAME}')
                elif missing:
                    text = f'the self-hosted job does not name the label {", ".join(missing)}: use {asked}'
                else:
                    continue
            else:
                kind = hosted_os(labels_)
                if kind and not move:
                    continue
                if kind == 'linux':
                    if unsafe:
                        continue  # rule 3: it stays GitHub-hosted
                    text = f'the Linux job runs on a GitHub-hosted runner ({", ".join(labels_)}): use {asked}'
                elif kind:
                    if nightly_only(doc, job):
                        continue
                    text = (f'the {kind} job ({", ".join(labels_)}) is GitHub-hosted and is not nightly only: '
                            f"add `if: github.event_name == 'schedule'`")
                else:
                    text = f'runs-on names no known runner ({", ".join(labels_)}): use {asked}'
            if text not in seen:
                seen.add(text)
                out.append((str(name), text))
    return out


def _gh(*args):
    from . import proc
    return proc.sh('gh', *args, check=False, who='swarm-ci-runner')


def repo_workflows(repo, ref=None, gh=None):
    """{file name: YAML text} of the workflows of repo at ref (default branch when None). {}
    when the repo has no .github/workflows. Raises RuntimeError when a read fails."""
    gh = gh or _gh
    q = f'?ref={ref}' if ref else ''
    r = gh('api', f'repos/{repo}/contents/.github/workflows{q}')
    if r.returncode:
        err = (r.stderr or r.stdout or '').strip()
        # a repo with no workflow directory: the contents API answers 404 for the path. A
        # repo that does not exist (or that the token cannot read) and a ref that does not
        # exist answer 404 too. So the thing that was asked for is read itself: the commit
        # of the ref, or the repo. Only when that is there is the directory missing.
        if '404' in err or 'Not Found' in err:
            there = (gh('api', f'repos/{repo}/commits/{ref}', '--jq', '.sha') if ref
                     else gh('api', f'repos/{repo}', '--jq', '.full_name'))
            if there.returncode == 0 and (there.stdout or '').strip():
                return {}
        raise RuntimeError(f'workflows of {repo}: {err[:160]}')
    try:
        listing = json.loads(r.stdout or '[]')
    except ValueError as e:
        raise RuntimeError(f'workflows of {repo}: {e}')
    out = {}
    for entry in listing if isinstance(listing, list) else []:
        name = entry.get('name') or ''
        if entry.get('type') != 'file' or not name.endswith(('.yml', '.yaml')):
            continue
        f = gh('api', '-H', 'Accept: application/vnd.github.raw',
               f'repos/{repo}/contents/.github/workflows/{name}{q}')
        if f.returncode:
            raise RuntimeError(f'{repo} {name}: {(f.stderr or f.stdout or "").strip()[:160]}')
        out[name] = f.stdout or ''
    return out


def dir_workflows(path):
    """{file name: YAML text} of the workflows of the checkout at path."""
    d = Path(path) / '.github' / 'workflows'
    return {p.name: p.read_text() for p in sorted(d.glob('*.y*ml')) if p.suffix in ('.yml', '.yaml')} if d.is_dir() else {}


def check_texts(texts, labels=None, repo=None):
    """The problems of {file name: YAML text} of repo: [(file, job, text)]. A file that is
    not YAML is a problem."""
    import yaml
    out, docs = [], {}
    for name in sorted(texts):
        try:
            docs[name] = yaml.safe_load(texts[name])
        except yaml.YAMLError as e:
            out.append((name, '', f'not valid YAML: {str(e).splitlines()[0][:120]}'))
    # a called workflow runs in the context of its callers: their triggers, and the duty to
    # move. Both go down the calls until nothing changes (a call can call again).
    events = {name: set(triggers(doc)) for name, doc in docs.items()}
    move = {name: moves(repo, name) for name in docs}
    changed = True
    while changed:
        changed = False
        for name, doc in docs.items():
            for _, _, target in calls(doc):
                if target in docs and target != name:
                    if not events[name] <= events[target] or (move[name] and not move[target]):
                        events[target] |= events[name]
                        move[target] = move[target] or move[name]
                        changed = True
    for name, doc in docs.items():
        out += [(name, job, text) for job, text in workflow_problems(
            doc, labels, move[name], inherited=events[name], known=texts)]
    return sorted(out, key=lambda x: x[0])


# -- verify-run: where a run ran and what it cost --------------------------------------------

def _api_json(gh, path, what):
    r = gh('api', path)
    if r.returncode:
        raise RuntimeError(f'{what}: {(r.stderr or r.stdout or "").strip()[:160]}')
    try:
        return json.loads(r.stdout or 'null')
    except ValueError as e:
        raise RuntimeError(f'{what}: {e}')


def run_jobs(repo, run_id, gh=None):
    """Every job of the newest attempt of run run_id (all pages)."""
    gh = gh or _gh
    jobs, page = [], 1
    while True:
        d = _api_json(gh, f'repos/{repo}/actions/runs/{int(run_id)}/jobs?per_page=100&page={page}',
                      f'jobs of {repo} run {run_id}')
        got = (d or {}).get('jobs') or []
        jobs += got
        if len(got) < 100:
            return jobs
        page += 1


def run_billable_ms(repo, run_id, gh=None):
    """The billed milliseconds of run run_id, summed over the runner kinds (0: nothing billed)."""
    d = _api_json(gh or _gh, f'repos/{repo}/actions/runs/{int(run_id)}/timing', f'timing of {repo} run {run_id}')
    if not isinstance(d, dict) or not isinstance(d.get('billable'), dict):
        raise RuntimeError(f'timing of {repo} run {run_id}: no billable field in the answer')
    return sum(int((v or {}).get('total_ms') or 0) for v in d['billable'].values())


def on_tcode(job, labels=None, name=None):
    """True if the finished job ran on a tcode runner: a runner outside the GitHub-hosted
    group, with the name prefix, for a job that asked for every label in LABELS."""
    want = tuple(LABELS if labels is None else labels)
    prefix = NAME if name is None else name
    asked = {str(x).lower() for x in job.get('labels') or []}
    runner = job.get('runner_name') or ''
    return (all(x in asked for x in want) and bool(runner) and runner.startswith(prefix)
            and (job.get('runner_group_name') or '') != HOSTED_GROUP)


def verify_run(repo, run_id, gh=None, labels=None, name=None):
    """(code, lines) for run run_id: 0 every job ran on tcode and nothing is billed; 1 a
    rule is broken; 2 the run is not finished or a read failed (no verdict)."""
    lines = []
    try:
        jobs = run_jobs(repo, run_id, gh)
    except RuntimeError as e:
        return 2, [f'not read: {e}']
    if not jobs:
        return 2, [f'not read: {repo} run {run_id} has no jobs']
    code = 0
    for j in jobs:
        title, runner = j.get('name') or '?', j.get('runner_name') or ''
        if j.get('status') != 'completed':
            lines.append(f'wait  {title}: {j.get("status") or "?"} (not finished)')
            code = max(code, 2)
        elif j.get('conclusion') == 'skipped' and not runner:
            lines.append(f'skip  {title}: skipped, it used no runner')
        elif on_tcode(j, labels, name):
            lines.append(f'ok    {title}: {runner} ({j.get("conclusion")})')
        elif (j.get('runner_group_name') or '') == HOSTED_GROUP and hosted_os(
                tuple(str(x).lower() for x in j.get('labels') or [])) in ('windows', 'macos'):
            lines.append(f'hosted {title}: {runner} (GitHub-hosted, not Linux: billed)')
        else:
            lines.append(f'FAIL  {title}: ran on "{runner or "?"}" (group "{j.get("runner_group_name") or "?"}", '
                         f'labels {", ".join(str(x) for x in j.get("labels") or []) or "none"}), not on {NAME}')
            code = max(code, 1)
    if code == 2:
        return code, lines
    hosted = [x for x in lines if x.startswith('hosted')]
    try:
        ms = run_billable_ms(repo, run_id, gh)
    except RuntimeError as e:
        lines.append(f'billed minutes not read: {e}')
        return max(code, 2), lines
    if ms and not hosted:
        lines.append(f'FAIL  GitHub shows {ms} billed ms for the run')
        code = max(code, 1)
    else:
        lines.append(f'billed: {ms} ms' + (' (the GitHub-hosted jobs above)' if ms else ''))
    return code, lines


# -- clean: the job hook ---------------------------------------------------------------------

def clean(workspace, root):
    """Remove everything inside workspace (the directory stays). workspace must be a real
    directory at least two levels below root (the _work directory of the runner:
    _work/<repo>/<repo>). Raises ValueError for any other path: nothing is removed then.
    A workspace that does not exist is clean. Returns the number of entries removed."""
    if not workspace or not root:
        raise ValueError('the workspace or the work root is not set')
    ws, rt = Path(workspace), Path(root)
    if not ws.is_absolute() or not rt.is_absolute():
        raise ValueError(f'not an absolute path: {workspace} (root {root})')
    if ws.is_symlink():
        raise ValueError(f'the workspace is a symlink: {ws}')
    real, real_root = Path(os.path.realpath(ws)), Path(os.path.realpath(rt))
    try:
        rel = real.relative_to(real_root)
    except ValueError:
        raise ValueError(f'the workspace {real} is not inside the work root {real_root}')
    if len(rel.parts) < 2:
        raise ValueError(f'the workspace {real} is not a job workspace below {real_root}')
    if not real.exists():
        return 0
    if not real.is_dir():
        raise ValueError(f'the workspace is not a directory: {real}')
    n = 0
    for entry in os.scandir(real):
        if entry.is_dir(follow_symlinks=False):
            shutil.rmtree(entry.path)  # rmtree does not follow symlinks
        else:
            os.unlink(entry.path)
        n += 1
    return n


def clean_main(env=None, out=None):
    """The job hook: clean $GITHUB_WORKSPACE below $SWARM_CI_RUNNER_WORK. Exit 1 (the job
    fails) when the workspace cannot be cleaned: a job must not run in a dirty workdir."""
    env = os.environ if env is None else env
    out = out or (lambda s: print(s, file=sys.stderr))
    try:
        n = clean(env.get('GITHUB_WORKSPACE'), env.get('SWARM_CI_RUNNER_WORK'))
    except (ValueError, OSError) as e:
        out(f'gh-runner-clean: the workspace is NOT clean: {e}')
        return 1
    out(f'gh-runner-clean: removed {n} entries from {env.get("GITHUB_WORKSPACE")}')
    return 0


# -- plan: the setup commands ----------------------------------------------------------------

def instances(n=None):
    """The runner instance names: 1 .. RUNNERS. The count is the concurrency cap."""
    return [str(i) for i in range(1, (RUNNERS if n is None else n) + 1)]


def plan(n=None):
    """The setup commands, one text. <TOKEN> is the registration token of the org."""
    own = [x for x in LABELS if x not in (SELF_HOSTED, 'linux')]  # the runner adds these two itself
    lines = ['# 1. unpack the runner once for each instance, then register it (org admin token):']
    for i in instances(n):
        lines.append(f'(cd {RUNNER_HOME}/{i} && ./config.sh --unattended --url https://github.com/{ORG} '
                     f'--token <TOKEN> --name {NAME}-{i} --labels {",".join(own)} --work _work --replace)')
    lines += ['# 2. install the units and start the instances:',
              'cp deploy/gh-runner@.service deploy/gh-runner.slice ~/.config/systemd/user/',
              'systemctl --user daemon-reload',
              'systemctl --user enable --now ' + ' '.join(f'gh-runner@{i}.service' for i in instances(n))]
    return '\n'.join(lines)


# -- CLI -------------------------------------------------------------------------------------

def main(argv=None, gh=None, out=print):
    ap = argparse.ArgumentParser(prog='swarm-ci-runner', description=__doc__.split('\n\n')[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    c = sub.add_parser('check', help='name each workflow job that breaks a runner rule')
    c.add_argument('repos', nargs='*', help='owner/repo (default: SWARM_CI_REPOS)')
    c.add_argument('--ref', help='the branch, tag or commit to read (default: the default branch)')
    c.add_argument('--dir', help='read the workflows of this checkout, not of GitHub '
                                 '(with one owner/repo: the checkout is of that repo)')
    v = sub.add_parser('verify-run', help='check where one workflow run ran and what it cost')
    v.add_argument('repo')
    v.add_argument('run_id', type=int)
    sub.add_parser('clean', help='the job hook: empty the workspace of the job')
    sub.add_parser('plan', help='print the setup commands')
    a = ap.parse_args(argv)
    if a.cmd == 'clean':
        return clean_main()
    if a.cmd == 'plan':
        out(plan())
        return 0
    if a.cmd == 'verify-run':
        code, lines = verify_run(a.repo, a.run_id, gh)
        for line in lines:
            out(line)
        out({0: f'PASS: {a.repo} run {a.run_id} ran on {NAME} with no billed minutes',
             1: f'FAIL: {a.repo} run {a.run_id}',
             2: f'NO VERDICT: {a.repo} run {a.run_id} is not finished or was not read'}[code])
        return code
    if a.dir and len(a.repos) > 1:
        ap.error('--dir takes at most one owner/repo')
    sources = [(a.dir, None)] if a.dir else [(r, a.ref) for r in (a.repos or REPOS)]
    bad = unread = 0
    for src, ref in sources:
        try:
            texts = dir_workflows(src) if a.dir else repo_workflows(src, ref, gh)
        except (RuntimeError, OSError) as e:
            out(f'not read  {src}: {e}')
            unread += 1
            continue
        problems = check_texts(texts, repo=(a.repos[0] if a.repos else None) if a.dir else src)
        for name, job, text in problems:
            out(f'FAIL  {src} {name}' + (f' job {job}' if job else '') + f': {text}')
        if not problems:
            out(f'ok    {src}: {len(texts)} workflow file(s)' if texts else f'ok    {src}: no workflows')
        bad += len(problems)
    return 1 if bad else 2 if unread else 0


if __name__ == '__main__':
    sys.exit(main())
