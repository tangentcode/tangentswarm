"""Vendor-cloud workers of the swarm-flow boards: Codex cloud and Claude cloud (tangentswarm #1030).

A card picks its worker with the Project field Agent and the `cloud` label (workeragent.route,
methodology #456). With `cloud`, the worker runs in the cloud of its vendor. It has no worktree,
no tmux window and no Claude on this host, so it takes no worker slot and no load gate.
tslaunch makes the same branch, draft PR, cards and brief as for a local worker; start() here
takes the place of the tmux start.

  codex    `codex exec --cloud --env <ID> --json -` (the brief is on stdin), in a transient user
           unit, so a restart of the daemon does not end it. Its first JSON event names the
           thread; the process ends when the turn ends. So its log is the status of the run.
           A follow-up is `codex exec resume --cloud --json <thread> -`. The CLI refuses a
           resume while a turn is active: then the run is alive, and the text stays queued.
  claude   `claude -p --environment <ID> --ref <branch> --output-format json`. The form
           `claude --cloud "<brief>"` needs a terminal and a person, so a daemon cannot use it.
           A follow-up is `claude -p --cloud <session> --output-format json`. No command reads
           the state of a session, so the PR is read: a draft PR with no change for QUIET s
           means a quiet worker.

The environment ids are config: cloud_env of the [[boards]] entry, per repo and agent.

State: cloud-workers.json beside the watch state, {"owner/repo#PR": record}, under one lock.
Each change of one worker also holds that worker's own lock (alerts.once_lock).

  STARTING   the launch was made; its thread id is not known yet
  RUNNING    a turn runs (codex), or the session works on a draft PR (claude)
  HANDING    the end of a turn is being handed on (a question, or a done report)
  LOST       the stream of the run ended with no end of the turn: resumed after a wait
  FINISHED   idle; it takes a follow-up
  QUIET      (claude, adopted) nothing happened for QUIET s; the owner bot was told; it takes a follow-up
  UNSURE     (claude) the create call gave no answer: maybe a session runs. Never started again
             by itself: a second worker on one branch is worse. `drop` ends it.
  FAILED     it takes nothing more; a new start makes a new worker

A person can start a cloud thread too (tangentswarm #1054). Then this file has no record, and the
thread id is in a comment on the issue or the PR. cloud_worker() finds both kinds, and every check
that expects a local worker asks it. send() gives such a thread a text: a record with hand=True
lives only while the text is on its way. The swarm does not hand off that worker's PR, and a text
that cannot be sent is logged and wakes nobody. `adopt` makes it a worker as the swarm's own ones.

    swarm-cloud-workers                      the cloud workers and their state
    swarm-cloud-workers poll                 one poll pass now
    swarm-cloud-workers tell REPO#PR TEXT    send a follow-up
    swarm-cloud-workers drop REPO#PR         forget the worker (its cloud run is not stopped)
    swarm-cloud-workers adopt REPO#PR --agent codex|claude|gemini --thread ID
                                             register a cloud run that was started by hand

An adopted worker (tangentswarm #1062) has no stream on this host, so its PR is read, as for
claude. The first follow-up to an adopted codex thread starts a stream, and from then on it is as
a launched one. No command reaches a gemini session: its follow-ups go to the owner bot.

The `cloud` label on a PR, or on an issue it closes, also stops each resume of a local session
(blocks_wake), with or without a record here.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from . import localcfg

POLL_EVERY = int(os.environ.get('SWARM_CLOUD_POLL', '60'))          # s between two polls
CLAUDE_EVERY = int(os.environ.get('SWARM_CLOUD_CLAUDE_POLL', '600'))  # s between two PR reads of a worker
QUIET = int(os.environ.get('SWARM_CLOUD_QUIET', '21600'))           # s with no change on a draft PR
START_WAIT = int(os.environ.get('SWARM_CLOUD_START_WAIT', '90'))    # s a launch waits for the thread id
CALL_TIMEOUT = int(os.environ.get('SWARM_CLOUD_CALL_TIMEOUT', '180'))  # s of one claude call
RUN_MAX = int(os.environ.get('SWARM_CLOUD_RUN_MAX', '86400'))       # s one local stream may live
RETRY = int(os.environ.get('SWARM_CLOUD_RETRY', '600'))             # s before a lost run is resumed
MAX_TRIES = int(os.environ.get('SWARM_CLOUD_TRIES', '5'))           # resumes of a lost run in a row
LOOKUP_TTL = int(os.environ.get('SWARM_CLOUD_LOOKUP_TTL', '60'))    # s one GitHub answer of cloud_worker is used
LABEL_TTL = int(os.environ.get('SWARM_CLOUD_LABEL_TTL', '600'))     # s a `cloud` label that was seen is not read again
HANDING_TTL = int(os.environ.get('SWARM_CLOUD_HANDING_TTL', '1800'))  # s before a dead handoff runs again

STARTING, RUNNING, HANDING, LOST = 'STARTING', 'RUNNING', 'HANDING', 'LOST'
FINISHED, QUIET_S, UNSURE, FAILED = 'FINISHED', 'QUIET', 'UNSURE', 'FAILED'
LIVE = (STARTING, RUNNING, HANDING, LOST)
TAKES = LIVE + (FINISHED, QUIET_S)
ACTIVE_TURN = 'already has an active turn'
SESSION_RE = re.compile(r'\b((?:session|cse)_[A-Za-z0-9]+)')
SENT_MAX = 8000  # characters of the last text kept for a resume after a lost stream


# -- the record -------------------------------------------------------------------------------

def state_path():
    from . import alerts
    return Path(alerts.STATE).parent / 'cloud-workers.json'  # read at call time: tests move STATE


def runs_dir():
    return state_path().with_name('cloud-runs')


def key(repo, n):
    return f"{repo}#{int(str(n).lstrip('#'))}"  # by repo: PR numbers repeat across repos


def _rw(fn):
    """fn(records) under the file lock, then an atomic write. A broken file raises: an empty
    answer would start a second worker."""
    import fcntl
    p = state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p.with_name(p.name + '.lock'), 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        d = records()
        out = fn(d)
        tmp = p.with_name(f'.{p.name}.{os.getpid()}.tmp')
        tmp.write_text(json.dumps(d, indent=1, sort_keys=True))
        os.replace(tmp, p)
        return out


def records():
    try:
        d = json.loads(state_path().read_text())
    except FileNotFoundError:
        return {}
    if not isinstance(d, dict):
        raise ValueError(f"{state_path()} is not a table of cloud workers")
    return d


def record(repo, n):
    return records().get(key(repo, n))


def _update(k, **kw):
    """Change the record k when it is still there; a value None removes the field."""
    def fn(d):
        r = d.get(k)
        if r is None:
            return None
        for f, v in kw.items():
            if v is None:
                r.pop(f, None)
            else:
                r[f] = v
        return dict(r)
    return _rw(fn)


def drop(repo, n):
    r = _rw(lambda d: d.pop(key(repo, n), None))
    _clean((r or {}).get('base'))
    return r


def _clean(base):
    """Remove the files of a run that nothing reads any more (they hold a brief)."""
    for end in ('in', 'jsonl', 'err') if base else ():
        Path(f'{base}.{end}').unlink(missing_ok=True)


def _of(states, repo=None, branch=None, n=None):
    return [r for r in records().values() if r.get('status') in states
            and (repo is None or r['repo'] == repo)
            and (branch is None or r.get('branch') == branch) and (n is None or int(r['pr']) == int(n))]


def running(repo, branch=None, n=None):
    """True when a cloud run works on the PR now."""
    return bool(_of(LIVE, repo, branch, n))


def can_take(repo, branch=None, n=None):
    """True when the PR has a cloud worker that takes a follow-up (it runs, or can be resumed)."""
    return bool(_of(TAKES, repo, branch, n))


def owns(repo, n):
    """True when the relays of the PR belong to a cloud worker, also one that maybe runs (UNSURE): no
    local session may take them."""
    return bool(_of(TAKES + (UNSURE,), repo, n=n))


def blocks_wake(repo, branch, n=None):
    """Why a parked local session of the branch must not be resumed, or None: a cloud worker is
    registered, the PR or an issue it closes has the `cloud` label (tangentswarm #1062), or a person
    started a cloud thread for it (find). Labels that cannot be read block too (UNREAD): the next
    try reads them again.

    n is the PR number. Each caller gives the one it knows: a parked -vN copy is on another branch
    than its PR. With no number, a copy is judged by its base branch too."""
    from .swarm_parking import base_branch
    n = int(str(n).lstrip('#')) if str(n or '').lstrip('#').isdigit() else None
    r = next(iter(_of(TAKES + (UNSURE,), repo, branch) or (_of(TAKES + (UNSURE,), repo, n=n) if n else ())), None)
    if r:
        return f"{key(repo, r['pr'])} has a {r['agent']} cloud worker ({r['status']}): no local session is resumed"
    try:
        where = label_seen(repo, branch, n) or _read_label(repo, branch, n)
    except Exception as e:
        return f"{UNREAD} of {repo} branch {branch} ({type(e).__name__}: {str(e)[:160]}): no local session is resumed"
    if where:
        return f"{where} has the `{_cloud_label()}` label: no local session is resumed"
    if n is None:
        base = base_branch(branch)
        return blocks_wake(repo, base) if base != branch else None
    w = find(repo, n)
    return w and f"{key(repo, n)} has a cloud worker ({w['thread'] or w['why']}): no local session is resumed"


# -- the `cloud` label (tangentswarm #1062) -----------------------------------------------------

UNREAD = 'the cloud label was not read'
_SEEN = {}  # {(repo, branch or PR number): (time, 'owner/repo#N')} of the labels that were seen
_LABELLED = """number state labels(first:50){nodes{name}}
 closingIssuesReferences(first:20){nodes{number repository{nameWithOwner} labels(first:50){nodes{name}}}}"""
_BY_BRANCH = "pullRequests(headRefName:$b,states:OPEN,first:10){nodes{%s}}" % _LABELLED
LABEL_Q = "query($owner:String!,$name:String!,$b:String!){repository(owner:$owner,name:$name){%s}}" % _BY_BRANCH
LABEL_N_Q = ("query($owner:String!,$name:String!,$b:String!,$n:Int!){repository(owner:$owner,name:$name){%s "
             "issueOrPullRequest(number:$n){...on PullRequest{%s}}}}" % (_BY_BRANCH, _LABELLED))


def _cloud_label():
    from . import workeragent
    return workeragent.CLOUD_LABEL


def _gh(argv):
    from . import tick
    return (tick.sh(argv, check=True).stdout or '').strip()


def label_seen(repo, branch, n=None):
    """What has the `cloud` label, when it was seen less than LABEL_TTL s ago, or None. No GitHub
    read, so a held wake that is tried each minute does not read its labels each minute. Only a
    label that was seen is kept: "no label" is read again right before each resume."""
    for k in (branch, n and int(n)):
        at, where = _SEEN.get((repo, k)) or (0, None)
        if where and 0 <= time.time() - at < LABEL_TTL:
            return where
    return None


def _read_label(repo, branch, n=None):
    """The open PR of the branch (or PR n: a parked -vN copy has another branch), or the issue it
    closes, that has the `cloud` label now: 'owner/repo#N', or None. Raises when it was not read."""
    from . import ghretry, workeragent
    owner, name = repo.split('/', 1)
    argv = ['gh', 'api', 'graphql', '-f', f'query={LABEL_N_Q if n else LABEL_Q}', '-f', f'owner={owner}',
            '-f', f'name={name}', '-f', f'b={branch}'] + (['-F', f'n={n}'] if n else [])
    d = json.loads(ghretry.retry(lambda: _gh(argv), backoff=()))
    r = (d.get('data') or {}).get('repository')
    if d.get('errors') or not isinstance(r, dict) or not isinstance(r.get('pullRequests'), dict):
        raise RuntimeError(f"no PR labels in the answer: {str(d.get('errors'))[:160]}")
    for p in [*(r['pullRequests'].get('nodes') or []), r.get('issueOrPullRequest') or {}]:
        if p.get('state') != 'OPEN':
            continue
        for x in [p, *((p.get('closingIssuesReferences') or {}).get('nodes') or [])]:
            if workeragent.is_cloud((x.get('labels') or {}).get('nodes')):
                where = key((x.get('repository') or {}).get('nameWithOwner') or repo, x['number'])
                for k in (branch, int(p['number'])):  # the next caller may know only one of them
                    _SEEN[(repo, k)] = (time.time(), where)
                return where
    return None


def release_for_local(repo, n):
    """Before a local worker starts on the PR: None when no cloud run can still push to its branch (an
    idle worker is forgotten: the local one takes its place), else why not. One that maybe runs
    (UNSURE, QUIET) raises: a person looks at it and drops it. Under the worker's lock, so no
    relay starts a turn between the check and the drop."""
    k = key(repo, n)
    with _lock(k):
        r = record(repo, n)
        if not r:
            return None
        if r['status'] in (UNSURE, QUIET_S):
            raise RuntimeError(_look(r))
        if r['status'] in LIVE:
            return f"a cloud worker of PR #{n} runs"
        if r.get('pending'):
            return f"the cloud worker of PR #{n} has a follow-up to get"
        drop(repo, n)
        return None


def _look(r):
    k = key(r['repo'], r['pr'])
    return (f"the {r['agent']} cloud worker of {k} may still run ({r['status']}: {r.get('last') or 'no answer'}): "
            f"look at it, then run `swarm-cloud-workers drop {k}`")


def live_branches():
    """{(repo, branch)} of the cloud runs that work now."""
    return {(r['repo'], r['branch']) for r in _of(LIVE)}


def worker_branches():
    """{(repo, branch)} of the workers that count as live for the sanity check: a run that
    works, and one that ended its turn and can be resumed (as a parked session does)."""
    return {(r['repo'], r['branch']) for r in _of(LIVE + (FINISHED,))}


# -- which card has a cloud worker (tangentswarm #1054) -------------------------------------------

_MARKS = """labels(first:100){nodes{name}}
  projectItems(first:20){nodes{project{id} agent:fieldValueByName(name:"Agent"){...on ProjectV2ItemFieldSingleSelectValue{name}}}}"""
MARK_Q = """query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){issueOrPullRequest(number:$n){
 ...on Issue{%s}
 ...on PullRequest{headRefName %s
  closingIssuesReferences(first:20){nodes{number repository{nameWithOwner} %s}}}}}}""" % (_MARKS, _MARKS, _MARKS)
_PAGE = "comments(last:50,before:$before){pageInfo{hasPreviousPage startCursor} nodes{createdAt authorAssociation body}}"
COMMENTS_Q = """query($owner:String!,$name:String!,$n:Int!,$before:String){repository(owner:$owner,name:$name){
 issueOrPullRequest(number:$n){...on Issue{%s} ...on PullRequest{%s}}}}""" % (_PAGE, _PAGE)
MEMBERS = ('OWNER', 'MEMBER', 'COLLABORATOR')
# The id of a cloud thread in a comment: after `--cloud`, after the word thread or session, or in the
# link of a Claude session. The comment must name the cloud too: a local thread is no cloud worker.
THREAD_RE = re.compile(
    r"(?:--cloud\s+(?:--json\s+)?|\b(?:thread|session)(?:\s+id)?\s*(?:is\b|[:=])?\s*[`\"'(]*|claude\.ai/code/)"
    r"(?:(?P<codex>[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})|(?P<claude>(?:session|cse)_[A-Za-z0-9]+))\b", re.I)
_looked = {}  # (repo, n) -> (time, answer) of _on_github


class Unread(RuntimeError):
    """The card is marked for the cloud, but the comments that name its thread were not read."""


def thread_in(text):
    """(provider, thread id) of the cloud thread that a comment records, or None. Quoted lines do not
    count."""
    text = '\n'.join(x for x in (text or '').splitlines() if not x.lstrip().startswith('>'))
    m = THREAD_RE.search(text) if re.search(r'\bcloud\b', text, re.I) else None
    return m and (('codex', m['codex'].lower()) if m['codex'] else ('claude', m['claude']))


def default_gql():
    from .advance import hr_gate
    return hr_gate()['gql']


def cloud_worker(repo, n, gql=None):
    """The cloud worker of issue or PR repo#n, or None: {repo, pr, provider, thread, hand, status, branch}.

    Two kinds count:
      - a record of this host (the swarm started it), unless its run failed;
      - with no such record (no state file is normal): the card is marked for the cloud, and a member's
        comment records a thread. The mark is the `cloud` label, or an Agent field that names the
        cloud, on the item or on an issue that the PR closes. The newest comment wins. hand is True.

    Raises when GitHub cannot be read (Unread: the card has the mark). One GitHub answer is used for
    LOOKUP_TTL s, so the checks of one pass read a card once."""
    n = int(n)
    mine = [r for r in records().values() if r.get('repo') == repo and n in (int(r['pr']), r.get('issue'))]
    for r in mine:
        if r.get('status') in TAKES + (UNSURE,):
            return dict(repo=repo, pr=int(r['pr']), provider=r['agent'], thread=r.get('thread'),
                        hand=bool(r.get('hand')), status=r['status'], branch=r.get('branch'), why=r.get('last'))
    at, w = _looked.get((repo, n), (None, None))
    if at is None or time.time() - at >= LOOKUP_TTL:
        w, now = _on_github(gql or default_gql(), repo, n), time.time()
        for k in [k for k, v in list(_looked.items()) if now - v[0] >= LOOKUP_TTL]:
            _looked.pop(k, None)
        _looked[repo, n] = (now, w)
    # the thread of a run that failed takes nothing more: the card needs a new worker
    return None if w and w['thread'] in [r.get('thread') for r in mine] else w and dict(w)


def find(repo, n, gql=None):
    """cloud_worker for a caller that must go on when GitHub cannot be read. A card with the mark whose
    thread was not read is a cloud worker with no thread, so no local worker takes its place. With
    nothing known the answer is None: the card is a local one, as before."""
    try:
        return cloud_worker(repo, n, gql)
    except Unread as e:
        return dict(repo=repo, pr=int(n), provider=None, thread=None, hand=True, status=None, branch=None, why=str(e))
    except Exception as e:
        records()  # a broken state file still raises: no second worker starts
        _event('lookup-failed', dict(repo=repo, pr=n), error=f"{type(e).__name__}: {str(e)[:200]}")
        return None


def at_work(w):
    """True when a stall check must leave the card of cloud worker w alone: a turn runs or maybe runs, or a
    person started the thread. An idle worker of the swarm is False: its thread can be resumed."""
    return bool(w and (w['hand'] or w['status'] in LIVE + (UNSURE,)))


def _on_github(gql, repo, n):
    if not gql:
        return None
    owner, name = repo.split('/')
    d = gql(MARK_Q, owner=owner, name=name, n=n)
    it = ((d or {}).get('repository') or {}).get('issueOrPullRequest') or {}
    issues = [((i.get('repository') or {}).get('nameWithOwner') or repo, int(i['number']), i)
              for i in (it.get('closingIssuesReferences') or {}).get('nodes') or [] if i and i.get('number')]
    if _marked(gql, repo, n, it):
        ask = [(repo, n)] + [(r, i) for r, i, _ in issues]
    else:
        ask = [(r, i) for r, i, node in issues if _marked(gql, r, i, node)]
        if not ask:
            return None
        ask.append((repo, n))
    try:
        found = [t for t in (_thread_of(gql, r, i) for r, i in ask) if t]
    except Exception as e:
        raise Unread(f"{repo}#{n} is marked for the cloud, but its thread was not read: {type(e).__name__}: "
                     f"{str(e)[:200]}") from e
    if not found:
        return None
    _, provider, thread = max(found)
    return dict(repo=repo, pr=n, provider=provider, thread=thread, hand=True, status=None,
                branch=it.get('headRefName'), why=None)


def _marked(gql, repo, n, node):
    """True when the `cloud` label or the Agent field of the card says that it runs in the cloud."""
    from . import board, boards, tslaunch, workeragent
    if workeragent.is_cloud((node.get('labels') or {}).get('nodes')):
        return True
    b = board.for_repo(repo)
    if not b:
        return False
    for it in (node.get('projectItems') or {}).get('nodes') or []:
        if it and (it.get('project') or {}).get('id') == b.id:
            return workeragent.field_is_cloud((it.get('agent') or {}).get('name'))
    if not boards.cross_owner(b, repo):
        return False
    item, _ = boards.content_item(gql, b, repo, n)  # the item of another owner's board is not in the node
    d = gql(tslaunch.AGENT_Q, id=item) if item else None
    return workeragent.field_is_cloud((((d or {}).get('node') or {}).get('agent') or {}).get('name'))


def _thread_of(gql, repo, n):
    """(time, provider, thread) of the newest comment of a member on repo#n that records a cloud
    thread, or None."""
    owner, name = repo.split('/')
    before = None
    while True:
        d = gql(COMMENTS_Q, owner=owner, name=name, n=n, before=before)
        got = (((d or {}).get('repository') or {}).get('issueOrPullRequest') or {}).get('comments') or {}
        for c in reversed(got.get('nodes') or []):
            t = thread_in(c.get('body')) if c and c.get('authorAssociation') in MEMBERS else None
            if t:
                return (c.get('createdAt') or '', *t)
        page = got.get('pageInfo') or {}
        if not page.get('hasPreviousPage') or not page.get('startCursor'):
            return None
        before = page['startCursor']


def send(w, text, host=None):
    """(ok, note): text to cloud worker w (an answer of cloud_worker or find). ok is True also when the
    text is queued: the poll sends it. Never raises."""
    k = key(w['repo'], w['pr'])
    if w['hand'] and not w['thread']:
        return False, w.get('why') or f"{k}: its cloud thread is not known"
    try:
        return tell(w['repo'], w['pr'], text, host=host, adopt=w if w['hand'] else None)
    except Exception as e:
        _event('tell-failed', dict(w, agent=w['provider']), error=f"{type(e).__name__}: {str(e)[:200]}")
        return False, f"{k}: not sent to its cloud thread: {type(e).__name__}: {str(e)[:200]}"


def _lock(k):
    from . import alerts
    return alerts.once_lock(f"cloud-worker:{k}")


def _event(action, r, note='', error=None):
    from . import eventdb
    try:
        eventdb.log_event('cloud-worker', source='cloudworkers', action=action, pr=int(r['pr']), repo=r['repo'],
                          actor=r.get('thread') or r.get('agent'), notes=[note[:600]] if note else (), error=error)
    except Exception:
        pass  # the event row is a log only


# -- the text a cloud worker gets --------------------------------------------------------------

def _ask(agent):
    if agent == 'codex':
        return "end your run with the question as your final message, with NEEDS-INPUT as its first line"
    return "post the question as a comment on the PR, with NEEDS-INPUT as its first line, then end your turn"


def _done(agent):
    if agent == 'codex':
        return "push your commits and end your run; the swarm sees that the run ended and hands off the PR"
    return "push your commits and end your turn"


def cloud_text(text, agent):
    """text (a brief or a relay) for a cloud worker: the lines that name the swarm MCP server, the
    pane or a file on this host say what a cloud worker does in their place."""
    from . import runners
    ask, done = _ask(agent), _done(agent)
    text = inline_briefs(text)  # first: the lines of the file change too
    for old, new in (
            ("report that with evidence through needs_input and stop", f"report that with evidence and stop: {ask}"),
            ("say so with evidence through the swarm MCP needs_input tool and stop", f"say so with evidence and stop: {ask}"),
            ("call needs_input instead of continuing", f"do not continue: {ask}"),
            ("Do not ask questions in the pane. Ask questions only through the swarm MCP needs_input tool.",
             f"To ask a question, {ask}."),
            ("Do not ask questions in the pane. Ask only through the swarm MCP needs_input tool.",
             f"To ask a question, {ask}."),
            ("Ask only through the swarm MCP needs_input tool.", f"To ask a question, {ask}."),
            ("report done through the swarm MCP (handoff)", done),
            ("report through the swarm MCP (handoff)", done),
            (runners.SLOT_RULE, "Wait until your test run ends, then go on."),
            (runners.TEST_RULE, "Run only the exact test files you add or change, never the whole suite.")):
        text = text.replace(old, new)
    return runners.for_runner(text, runners.CLOUD).replace(runners.CLOUD_DONE, done).replace(runners.CLOUD_ASK, ask)


def inline_briefs(text):
    """A brief file on this host that the text names is added to the text: a cloud worker cannot
    read it. Only files in the brief directory."""
    from . import tslaunch
    base = Path(tslaunch.brief_dir()).resolve()
    out, seen = text, set()
    for m in re.findall(r'/[^\s\'"`;,()]+\.md', text):
        p = Path(m)
        if m in seen or not p.is_file() or not p.resolve().is_relative_to(base):
            continue
        seen.add(m)
        out += f"\n\n## The file {p.name}\n\n{p.read_text()}"
    return out


def brief(repo, n, pr, branch, text, agent, comments=''):
    """The brief of a cloud worker: the local brief, with the cloud rules before it."""
    out = (f"# You are a cloud worker for {repo} PR #{pr}\n\n"
           f"You run in the {agent.capitalize()} cloud. You have no swarm MCP server and no tmux window. These rules "
           "come before the brief below.\n\n"
           f"- Work on the branch `{branch}` only: git fetch origin {branch}, then git checkout {branch}. Push your "
           f"commits to `{branch}`. The draft PR #{pr} is open already: do not open another one.\n"
           "- Read AGENTS.md (and CLAUDE.md) in the root of the repo first, when they are there, and follow "
           "the workflow rules of the repo.\n"
           f"- When your work is done, {_done(agent)}.\n"
           f"- When only {localcfg.HUMAN} can decide, {_ask(agent)}. You get the answer as a follow-up.\n"
           + ("- Do not run `gh pr ready`, and do not post `@codex review` or `MERGE-READY`: the swarm does these "
              "steps when your run ends.\n" if agent == 'codex' else '') +
           "- Review findings come to you as follow-ups too. Do not wait or poll for them.\n\n")
    out += cloud_text(text, agent)
    if comments:
        out += f"\n\n## Issue #{n} with its comments at launch\n\n{comments.strip()}\n"
    return out


# -- the commands ------------------------------------------------------------------------------

def binary(agent):
    from . import registry
    p = registry.resolve_binary(agent)
    if not p:
        raise RuntimeError(f"{agent} is not installed on this host: no cloud worker can be started")
    return p


def codex_argv(env, thread=None):
    """The codex command of a new thread, or of a follow-up to thread. The text is on stdin. A
    resume takes no --env: the thread keeps its environment."""
    if thread:
        return [binary('codex'), 'exec', 'resume', '--cloud', '--json', thread, '-']
    return [binary('codex'), 'exec', '--cloud', '--env', env, '--json', '-']


def claude_argv(env, branch=None, session=None):
    if session:
        return [binary('claude'), '-p', '--cloud', session, '--output-format', 'json']
    return [binary('claude'), '-p', '--environment', env, '--ref', branch, '--output-format', 'json']


def resume_hint(r):
    if r['agent'] == 'codex':
        return f"codex exec resume --cloud {r['thread']}"
    return f"claude -p --cloud {r['thread']} \"<message>\""


class Host:
    """The real processes and GitHub. Tests replace it."""

    def _env(self):
        return dict(os.environ, XDG_RUNTIME_DIR=f'/run/user/{os.getuid()}')

    def spawn(self, unit, argv, base, cwd):
        """Run argv in a transient user unit: stdin base.in, stdout base.jsonl, stderr base.err."""
        cmd = ['systemd-run', '--user', '--quiet', '--collect', '--expand-environment=no', f'--unit={unit}',
               f'--working-directory={cwd}', f"--setenv=PATH={os.environ.get('PATH', '')}",
               f'--property=RuntimeMaxSec={RUN_MAX}', f'--property=StandardInput=file:{base}.in',
               f'--property=StandardOutput=file:{base}.jsonl', f'--property=StandardError=file:{base}.err',
               '--', *argv]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60, env=self._env())
        if r.returncode:
            raise RuntimeError(f"systemd-run {unit}: {(r.stderr or r.stdout).strip()[:300]}")

    def alive(self, unit):
        r = subprocess.run(['systemctl', '--user', 'show', '-p', 'ActiveState', '--value', f'{unit}.service'],
                           capture_output=True, text=True, timeout=30, env=self._env())
        if r.returncode:  # unknown is not "ended": the next poll reads it again
            raise RuntimeError(f"systemctl show {unit}: {r.stderr.strip()[:200]}")
        return r.stdout.strip() in ('active', 'activating', 'deactivating', 'reloading')

    def call(self, argv, text, cwd):
        """(exit code, stdout, stderr) of one command with text on stdin."""
        r = subprocess.run(argv, input=text, capture_output=True, text=True, timeout=CALL_TIMEOUT, cwd=cwd)
        return r.returncode, r.stdout, r.stderr

    def sh(self, argv):
        from . import tick
        return (tick.sh(argv, check=True).stdout or '').strip()

    def cwd(self, repo):
        from . import worktrees
        worktrees.clone_missing(repo)
        return str(worktrees.plain_repo(repo.split('/')[1]))

    sleep = staticmethod(time.sleep)
    now = staticmethod(time.time)

    def ask(self, repo, n, question):
        """Hand a question on as the local needs_input tool does: a PR comment and the owner bot."""
        from . import alerts, worker_mcp
        failed = worker_mcp.p6_log_question(repo, n, question)  # once per question, as the wake is
        sent = alerts.tell_owner_bot('needs-input', repo, n, question=question)
        if not (sent is True or sent == 'already sent'):
            raise RuntimeError(f"the owner bot was not woken: {sent}")
        if failed:  # the owner bot has it; the next try posts only the comment
            raise RuntimeError(f"the comment with the question was not posted: {failed}")
        return "question handed on"

    def done(self, repo, n, head):
        from . import p6merge
        res = p6merge.run(repo, n, head, 'done')  # never raises: the result says if it was handled
        if not (res.get('merged') or res.get('ready') or res.get('waiting') or res.get('methbot') is True):
            raise RuntimeError(str(res.get('why') or 'the done report was not handled'))
        return 'merged' if res.get('merged') else str(res.get('why') or 'handed off')

    def tell_owner(self, repo, n, head, name, reason):
        from . import alerts
        sent = alerts.tell_owner_bot('exception', repo, n, head=head, key=f"cloud-worker:{name}", reason=reason)
        if not (sent is True or sent == 'already sent'):
            raise RuntimeError(f"the owner bot was not woken: {sent}")


def pull(host, repo, n):
    """{state, draft, head, updated, branch, repo} of PR repo#n now."""
    d = json.loads(host.sh(['gh', 'api', f'repos/{repo}/pulls/{int(n)}', '--jq',
                            '{state,draft,head:.head.sha,updated:.updated_at,branch:.head.ref,repo:.base.repo.full_name}']))
    if len(d.get('head') or '') != 40:
        raise RuntimeError(f"no head read for {repo}#{n}")
    return d


# -- one codex run -----------------------------------------------------------------------------

def _read(path):
    try:
        return Path(path).read_text(errors='replace')
    except OSError:
        return ''


def read_run(base):
    """{thread, message, end, error} of a codex run from its log. end: 'completed', 'failed' or
    None. A line that is cut or not JSON is skipped."""
    out = dict(thread=None, message='', end=None, error='')
    for line in _read(f'{base}.jsonl').splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if not isinstance(e, dict):
            continue
        t, item = e.get('type'), e.get('item') or {}
        if t == 'thread.started':
            out['thread'] = e.get('thread_id')
        elif t == 'item.completed' and item.get('type') == 'agent_message':
            out['message'] = item.get('text') or ''
        elif t == 'turn.completed':
            out['end'] = 'completed'
        elif t == 'turn.failed':
            out.update(end='failed', error=str((e.get('error') or {}).get('message') or 'the turn failed'))
        elif t == 'error':
            out['error'] = str(e.get('message') or '')
    out['error'] = (out['error'] or _read(f'{base}.err').strip())[-600:]
    return out


def _spawn(host, r, text, thread=None):
    """Start one codex run. Returns the fields of the record that name it."""
    name = re.sub(r'[^A-Za-z0-9]+', '-', key(r['repo'], r['pr']))
    unit = f"swarm-cloud-{name}-{time.time_ns()}"
    base = runs_dir() / unit
    base.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    Path(f'{base}.in').write_text(text)
    try:
        host.spawn(unit, codex_argv(r.get('env'), thread), str(base), host.cwd(r['repo']))
    except subprocess.TimeoutExpired:
        slow = True  # the unit can still start: the poll reads its log and its state
    else:
        slow = None
    return dict(slow=slow, unit=unit, base=str(base), run_at=host.now())


# -- start -------------------------------------------------------------------------------------

def start(repo, pr, branch, issue, agent, env, text, host=None):
    """Start the cloud worker of PR repo#pr. Returns the record. One that runs or can be resumed is
    returned as it is ('already'). Raises when nothing runs; the record is then gone, so the next
    try starts again. The claim is in the file before the launch, so no second start goes out."""
    host = host or Host()
    k = key(repo, pr)
    with _lock(k):
        old = record(repo, pr)
        if old and old['status'] == UNSURE:
            raise RuntimeError(_look(old))
        if old and old['status'] in TAKES:
            return dict(old, already=True)
        now = pull(host, repo, pr)
        if now['state'] != 'open':
            raise RuntimeError(f"{k} is not open: no cloud worker is started")
        r = dict(repo=repo, pr=int(pr), branch=branch, issue=int(issue) if issue else None, agent=agent, env=env,
                 status=STARTING, at=host.now(), start_head=now['head'], sent=text[-SENT_MAX:])
        _rw(lambda d: d.__setitem__(k, r))
        try:
            got = _start_codex(host, r, text) if agent == 'codex' else _start_claude(host, r, text)
        except _Unsure as e:
            _update(k, status=UNSURE, last=str(e)[:300])
            raise RuntimeError(str(e)) from None
        except BaseException:
            drop(repo, pr)
            raise
        r = _update(k, **got)
        _event('started', r)
        from . import workeragent
        workeragent.log_start(pr, repo, f'{agent}-cloud', source='cloudworkers')
        _post_thread(host, k)
        return record(repo, pr) or r


class _Unsure(RuntimeError):
    pass


def _start_codex(host, r, text):
    got = _spawn(host, r, text)
    _update(key(r['repo'], r['pr']), **got)  # a crash after this leaves a run that the poll finds
    end = host.now() + START_WAIT
    while True:
        try:
            alive = host.alive(got['unit'])  # before the log: a run that ended has its whole log
        except Exception:
            alive = True
        run = read_run(got['base'])
        if run['thread']:
            return dict(got, thread=run['thread'], status=RUNNING)
        if not alive and not got['slow']:
            raise RuntimeError(f"codex exec --cloud started no thread: {run['error'] or 'no output'}")
        if host.now() >= end:
            return got  # STARTING: the poll reads the thread id when it comes
        host.sleep(2)


def _claude_call(host, repo, argv, text):
    """The JSON answer of one claude call. Raises when it says no."""
    rc, out, err = host.call(argv, text, host.cwd(repo))
    d = {}
    for line in (out or '').splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
    if rc or not isinstance(d, dict) or not d.get('ok'):
        why = (d.get('error') if isinstance(d, dict) else '') or (err or out or '').strip()
        raise RuntimeError(f"claude cloud: {str(why)[-300:] or f'exit code {rc}'}")
    return d


def _start_claude(host, r, text):
    try:
        d = _claude_call(host, r['repo'], claude_argv(r['env'], r['branch']), text)
    except subprocess.TimeoutExpired:
        raise _Unsure(f"claude gave no answer in {CALL_TIMEOUT} s: a cloud session may run") from None
    m = SESSION_RE.search(str(d.get('session_id') or d.get('url') or ''))
    if not m:
        raise _Unsure(f"claude made a cloud session but named no id: {str(d)[:200]}")
    return dict(thread=m.group(1), url=d.get('url') or None, status=RUNNING, seen_at=host.now())


def _post_thread(host, k):
    """The thread id on the issue (the PR, with no issue), once. A failed post is tried again by
    the poll: the start itself is good."""
    from . import ghretry
    from .webhook import NOTE_MARK
    r = records().get(k) or {}
    if not r.get('thread') or r.get('posted'):
        return None
    word = 'Thread' if r['agent'] == 'codex' else 'Session'
    body = (f"Started a {r['agent'].capitalize()} cloud worker on branch `{r['branch']}` (PR #{r['pr']}).\n\n"
            f"{word} id: `{r['thread']}`" + (f" ({r['url']})" if r.get('url') else '') + "\n"
            f"Resume it with `{resume_hint(r)}`. Do not start a local worker on this issue.\n\n{NOTE_MARK}")
    try:
        ghretry.comment(host.sh, r['repo'], r.get('issue') or r['pr'], body)
    except Exception as e:
        _event('post-failed', r, error=f"{type(e).__name__}: {str(e)[:200]}")
        return None
    return _update(k, posted=True)


# -- adopt: a cloud run that was started by hand (tangentswarm #1062) ----------------------------

ADOPTS = ('codex', 'claude', 'gemini')


def thread_id(agent, text):
    """The thread or session id in text (an id; for claude also the URL of the session)."""
    t = (text or '').strip()
    m = SESSION_RE.search(t) if agent == 'claude' else re.fullmatch(r'[A-Za-z0-9][\w.:-]*', t)
    if not m:
        raise ValueError(f"{t!r} is not a {agent} {'session' if agent == 'claude' else 'thread'} id")
    return m.group(1) if agent == 'claude' else t


def adopt(repo, pr, agent, thread, host=None):
    """Register the cloud run `thread` of PR repo#pr as its worker, as if start() had made it.
    Returns the record. The same run again changes nothing ('already'). Another worker of the PR
    that still takes follow-ups is never replaced: it is dropped by hand first."""
    if agent not in ADOPTS:
        raise ValueError(f"no cloud worker of {agent} can be adopted")
    thread = thread_id(agent, thread)
    host = host or Host()
    k = key(repo, pr)
    with _lock(k):
        now = pull(host, repo, pr)
        if now['state'] != 'open' or not now.get('branch'):
            raise RuntimeError(f"{k} is not an open PR: no cloud worker is adopted")
        if now.get('repo', repo) != repo:  # GitHub ignores the case of a name; the keys of the relays do not
            raise RuntimeError(f"the repo of {k} is named {now['repo']}: use that name")
        old = record(repo, pr) or {}
        same = (old.get('agent'), old.get('thread')) == (agent, thread)
        if old.get('hand') and same and old['status'] in TAKES:
            # send() made this record for one text (#1054): it stays from now on, with its text and its run
            # A turn that runs or is being handed on can have pushed already: no head to compare with.
            r = _update(k, hand=None, adopted=True, branch=now['branch'], seen_at=host.now(),
                        start_head=now['head'] if old['status'] == FINISHED else None,
                        status=RUNNING if old['status'] == FINISHED else old['status'], tries=None, retry_at=None)
            _event('adopted', r)
            return r
        if old.get('status') in TAKES and not (old.get('hand') and old['status'] == FINISHED):
            if same:
                return dict(old, already=True)
            raise RuntimeError(f"{k} has a {old['agent']} cloud worker already ({old.get('thread') or 'no id yet'}, "
                               f"{old['status']}): look at it, then run `swarm-cloud-workers drop {k}`")
        # posted: the person who started the run tells it, so no "started" comment goes out
        r = dict(repo=repo, pr=int(pr), branch=now['branch'], issue=None, agent=agent, env=None, thread=thread,
                 status=RUNNING, at=host.now(), seen_at=host.now(), start_head=now['head'], adopted=True, posted=True)
        if old.get('pending'):
            r['pending'] = old['pending']
        _rw(lambda d: d.__setitem__(k, r))
        _clean(old.get('base'))
        _event('adopted', r)
        return r


def _no_stream(r):
    """True for a worker whose state is read from its PR: no run of it writes a log on this host."""
    return r['agent'] != 'codex' or bool(r.get('adopted') and not r.get('base'))


# -- a follow-up -------------------------------------------------------------------------------

def tell(repo, n, text, host=None, adopt=None):
    """(ok, note): send text to the cloud worker of PR repo#n. ok is True also when the text is
    queued (a turn runs, or the send failed): the poll sends it. False when no worker takes it.
    adopt: the cloud_worker answer of a thread that a person started. With no worker on record, it
    gets a record until the text is sent and its turn ended."""
    host = host or Host()
    k = key(repo, n)
    with _lock(k):
        r = record(repo, n)
        if adopt and (not r or r['status'] == FAILED):
            r = dict(repo=repo, pr=int(n), branch=adopt.get('branch'), issue=None, agent=adopt['provider'], env=None,
                     thread=adopt['thread'], status=FINISHED, hand=True, posted=True, at=host.now(),
                     pending=[cloud_text(text, adopt['provider'])])  # in one write: the poll drops one with no text
            _rw(lambda d: d.__setitem__(k, r))
        if not r or r['status'] not in TAKES:
            return False, _look(r) if r and r['status'] == UNSURE else f"{k}: no cloud worker takes a follow-up"
        text = cloud_text(text, r['agent'])

        def add(d):
            q = d[k].setdefault('pending', [])
            if text not in q:  # the same relay twice (a repeated event) is one text
                q.append(text)
        _rw(add)
        note = _flush(host, k)
        return record(repo, n) is not None, note  # no record: the PR is closed


def _closed(host, k, r):
    """Read right before each send: a note when the PR is closed (the worker is then forgotten), or
    None when it is open. Raises when the PR cannot be read."""
    if pull(host, r['repo'], r['pr'])['state'] == 'open':
        return None
    drop(r['repo'], r['pr'])
    return f"{k}: the PR is closed: its cloud worker is forgotten and gets nothing more"


def _flush(host, k):
    """Send the queued texts of worker k when it can take them now. Under its lock. A text leaves the
    queue only when its send went out. A worker of a closed PR is forgotten."""
    r = records().get(k) or {}
    q = list(r.get('pending') or [])
    if not q:
        return f"{k}: nothing to send"
    if r['agent'] == 'codex':
        if r['status'] != FINISHED and not _no_stream(r):  # the CLI refuses a turn beside an active one (_lost)
            return f"{k}: queued; its codex cloud run gets it when the turn ends"
        return _resume(host, k, '\n\n'.join(q), pending=q)
    for t in q:
        try:
            gone = _closed(host, k, r)
            if gone:
                return gone
            if r['agent'] == 'gemini':
                _ask_owner(host, r, t)
            else:
                _claude_call(host, r['repo'], claude_argv(None, session=r['thread']), t)
        except Exception as e:
            return _unsent(host, k, r, e)

        def sent(d, t=t):
            d[k]['pending'] = [x for x in d[k].get('pending') or [] if x != t]
            d[k].update(status=RUNNING, seen_at=host.now())
        _rw(sent)
    _event('told', r, note=q[-1])
    if r['agent'] == 'gemini':
        return f"{k}: the owner bot was asked to send the follow-up to its gemini cloud session {r['thread']}"
    return f"{k}: follow-up sent to its claude cloud session {r['thread']}"


def _unsent(host, k, r, e):
    """The note of a send that failed. The text stays queued. For a thread that a person started there are
    MAX_TRIES tries, RETRY s apart: nobody checked that this host can reach it."""
    why = f"{type(e).__name__}: {str(e)[:160]}"
    _event('tell-failed', r, error=why)
    if r.get('hand'):
        tries = int(r.get('tries') or 0) + 1
        if tries >= MAX_TRIES:
            return _give_up(k, r, tries, why)
        _update(k, tries=tries, retry_at=host.now() + RETRY)
    return f"{k}: not sent ({why}); it is queued and the poll sends it"


def _give_up(k, r, tries, why):
    """A text for a thread that a person started cannot be sent: only logged (tangentswarm #1054)."""
    drop(r['repo'], r['pr'])
    _event('gave-up', r, error=why[:300])
    return f"{k}: not sent to its {r['agent']} cloud thread {r['thread']} after {tries} tries ({why[:200]}): logged only"


def _ask_owner(host, r, text):
    """No command sends a text to a gemini session: the owner bot gets it, once per text and head."""
    import hashlib
    host.tell_owner(r['repo'], r['pr'], pull(host, r['repo'], r['pr'])['head'],
                    f"relay:{hashlib.sha256(text.encode()).hexdigest()[:16]}",
                    f"the gemini cloud worker of {key(r['repo'], r['pr'])} (session {r['thread']}) has a follow-up, and the "
                    f"swarm cannot send it. Send it by hand: {text}")


def _resume(host, k, text, pending=()):
    """Start a codex turn on the thread of k. The texts leave the queue; they are kept in 'sending'
    until the run shows its thread, so a refused resume puts them back."""
    r = records()[k]
    try:
        gone = _closed(host, k, r)
        if gone:
            return gone
        got = _spawn(host, r, text, thread=r['thread'])
    except Exception as e:
        return _unsent(host, k, r, e)

    def fn(d):
        d[k]['pending'] = [x for x in d[k].get('pending') or [] if x not in pending]
        d[k].update(got, status=RUNNING, sending=list(pending), sent=text[-SENT_MAX:])
    _rw(fn)
    _clean(r.get('base'))
    _event('told', r, note=text)
    return f"{k}: follow-up sent to its codex cloud thread {r['thread']}"


# -- the poll ----------------------------------------------------------------------------------

def poll(host=None, out=None):
    """One pass over the cloud workers. Returns the notes. One worker that fails never stops the
    others; the next pass tries it again."""
    host = host or Host()
    notes = []
    for k, r in sorted(records().items()):
        if r.get('status') not in TAKES:
            continue
        try:
            note = (_poll_pr if _no_stream(r) else _poll_codex)(host, k)
        except Exception as e:
            note = f"{k}: the poll failed: {type(e).__name__}: {str(e)[:200]}"
        if note:
            notes.append(note)
            (out or (lambda line: None))(note)
    return notes


def _poll_hand(host, k, r):
    """An idle record of a thread that a person started: send what waits, else forget the record."""
    if not r.get('pending'):
        drop(r['repo'], r['pr'])
        return None
    return _flush(host, k) if host.now() >= float(r.get('retry_at') or 0) else None


def _poll_codex(host, k):
    from .cursor_workers import question_of
    with _lock(k):
        r = records().get(k)
        if not r or r['status'] not in TAKES:
            return None
        now = host.now()
        if r['status'] == HANDING and now - float(r.get('handing_at') or 0) <= HANDING_TTL:
            return None
        if r.get('hand') and r['status'] == FINISHED:
            return _poll_hand(host, k, r)
        if r['status'] == FINISHED:
            _post_thread(host, k)
            return _flush(host, k) if r.get('pending') else _prune(host, k, r)
        if r['status'] == LOST:
            if now < float(r.get('retry_at') or 0):
                return None
            q = list(r.get('pending') or [])
            text = ("The connection between the swarm and your run ended before your turn did. Go on with your work "
                    "from where you stopped. When it is done already, end your run again with the same final "
                    f"message. This was the last text to you:\n\n{r.get('sent') or ''}")
            return _resume(host, k, '\n\n'.join([text, *q]), pending=q)
        if _no_stream(r):  # adopted again since the caller looked: the next pass reads its PR
            return None
        if not r.get('base'):  # a start that died between the claim and the launch
            drop(r['repo'], r['pr'])
            return f"{k}: its start died before the launch: the record is dropped"
        alive = host.alive(r['unit'])  # before the log: a run that ended has its whole log
        run = read_run(r['base'])
        if run['thread'] and (r['status'] == STARTING or r.get('sending')):
            r = _update(k, thread=r.get('thread') or run['thread'], status=RUNNING, sending=None)
        _post_thread(host, k)
        if run['end'] != 'completed':
            return None if alive and not run['end'] else _lost(host, k, r, run)
        if now < float(r.get('hand_at') or 0) and not r.get('pending'):
            return None  # the last handoff failed: it waits for its next try
        r = _update(k, status=HANDING, handing_at=now)
    # outside the lock: the handoff can relay to this worker (the text is then queued)
    try:
        note, state = _finish(host, r, run['message'])
    except Exception as e:
        return _not_handed(host, k, r, run['message'], f"{type(e).__name__}: {str(e)[:300]}")
    with _lock(k):
        cur = _still_handing(k, r)
        if not cur:
            return f"{note}; its record changed meanwhile and is left as it is"
        if state == 'gone' or (cur.get('hand') and not cur.get('pending')):
            drop(r['repo'], r['pr'])
        elif r.get('hand') and not cur.get('hand') and not cur.get('pending') and not question_of(run['message']):
            # adopted meanwhile (#1062): _finish left the PR to a person, so the next poll hands on this same end
            _update(k, status=RUNNING, handing_at=None)
            return f"{note}; it was adopted meanwhile: the next poll hands on the PR"
        else:
            _update(k, status=FINISHED, handing_at=None, hands=None, hand_at=None, tries=None, checked=now,
                    last=note[:300])
            note += '; ' + _flush(host, k) if (records().get(k) or {}).get('pending') else ''
    _event('finished', r, note)
    return note


def _still_handing(k, r):
    """The record of k as it is now, when it is still at the handoff that r started, else None. The handoff
    runs outside the lock: the worker can be dropped, adopted or started again meanwhile, and only
    what is in the file now says what to do with it."""
    cur = records().get(k) or {}
    same = all(cur.get(f) == r.get(f) for f in ('status', 'handing_at', 'unit', 'thread'))
    return cur if cur and same else None


def _not_handed(host, k, was, message, why):
    """The end of a turn was not handed on. It is tried again, each time after a longer wait: the run
    stays RUNNING and the same log is read again. After MAX_TRIES the owner bot is told, and only
    then is the worker idle. A follow-up that waits goes first when the turn asked nothing: the end
    of the next turn is reported in place of this one."""
    from .cursor_workers import question_of
    with _lock(k):
        r = _still_handing(k, was)
        if not r:
            return None
        hands = int(r.get('hands') or 0) + 1
        idle = dict(status=FINISHED, handing_at=None, hands=None, hand_at=None, tries=None, last=why[:300])
        if r.get('pending') and not question_of(message):
            _update(k, **idle)
            return f"{k}: the end of its run was not handed on ({why}); {_flush(host, k)}"
        _update(k, status=RUNNING, handing_at=None, hands=hands, last=why[:300],
                hand_at=host.now() + min(RETRY, POLL_EVERY * 2 ** min(hands - 1, 10)))
        if hands < MAX_TRIES:
            return f"{k}: the end of its run was not handed on (try {hands} of {MAX_TRIES}): {why}"
        # raises when the bot cannot be told: the state above then tries it all again
        host.tell_owner(r['repo'], r['pr'], pull(host, r['repo'], r['pr'])['head'], f"handoff:{r.get('unit')}",
                        f"the codex cloud worker of {k} ended its run, but the swarm could not hand it on after "
                        f"{hands} tries: {why}. Its last message: {message[:600] or '(none)'}")
        _update(k, **idle)
        return f"{k}: the end of its run was not handed on: the owner bot was told: {why}"


def _finish(host, r, message):
    """(note, state) of a codex turn that ended: its question is handed on, or its head is done."""
    from .cursor_workers import question_of
    k = key(r['repo'], r['pr'])
    pr = pull(host, r['repo'], r['pr'])
    if pr['state'] != 'open':
        return f"{k}: the PR is closed: its cloud worker is done", 'gone'
    q = question_of(message)
    if q:
        return f"{k}: the cloud worker asks: {host.ask(r['repo'], r['pr'], q)}", None
    if r.get('hand'):  # the person who started the thread says when its work is done
        return f"{k}: its cloud thread ended the turn of the swarm's text at {pr['head'][:8]}", None
    if pr['head'] == r.get('start_head'):
        host.tell_owner(r['repo'], r['pr'], pr['head'], f"no-commit:{r.get('unit')}",
                        f"the codex cloud worker of {k} ended its run with no commit on {r['branch']}. "
                        f"Its last message: {message[:600] or '(none)'}")
        return f"{k}: the cloud run ended with no commit: the owner bot was told", None
    return f"{k}: the cloud run ended at {pr['head'][:8]}: {host.done(r['repo'], r['pr'], pr['head'])}", None


def _lost(host, k, r, run):
    """The run ended with no completed turn. Under the lock of k."""
    now, back = host.now(), list(r.get('sending') or [])
    if back:  # the resume was refused before the thread took it: the texts go back, first in line
        r = _update(k, pending=back + [x for x in r.get('pending') or [] if x not in back], sending=None)
    if ACTIVE_TURN in run['error']:  # the thread works: this is the status of the run, not a fail
        _update(k, status=LOST, retry_at=now + RETRY)
        return f"{k}: its cloud thread still works on a turn; the follow-up waits"
    tries = int(r.get('tries') or 0) + 1
    why = run['error'] or 'its stream ended with no reason'
    if r.get('thread') and tries < MAX_TRIES:
        _update(k, status=LOST, tries=tries, retry_at=now + RETRY, last=why[:300])
        return f"{k}: its cloud run stopped ({why[:200]}); resumed after {RETRY} s ({tries} of {MAX_TRIES})"
    if r.get('hand'):
        return _give_up(k, r, tries, why)
    gone = _closed(host, k, r)
    if gone:
        return gone
    host.tell_owner(r['repo'], r['pr'], pull(host, r['repo'], r['pr'])['head'], f"failed:{r.get('unit')}",
                    f"the codex cloud worker of {k} failed and is not resumed again: {why[:600]}")
    _update(k, status=FAILED, tries=tries, last=why[:300])
    _event('failed', r, error=why[:300])
    return f"{k}: its cloud run failed: {why[:200]}: the owner bot was told"


def _prune(host, k, r, every=6 * 3600):
    """Forget an idle worker whose PR is merged or closed (one read each `every` s)."""
    if host.now() - float(r.get('checked') or 0) < every:
        return None
    if pull(host, r['repo'], r['pr'])['state'] != 'open':
        drop(r['repo'], r['pr'])
        return f"{k}: the PR is closed: its cloud worker is forgotten"
    _update(k, checked=host.now())
    return None


def _poll_pr(host, k):
    """One pass over a worker with no stream (_no_stream): what its PR says."""
    with _lock(k):
        r = records().get(k)
        if not r or r['status'] not in TAKES or not _no_stream(r):
            return None
        now = host.now()
        if r.get('hand'):
            return _poll_hand(host, k, r)
        if r['status'] == STARTING:  # the start died between the claim and the answer
            if now - float(r.get('at') or 0) > 2 * CALL_TIMEOUT:
                host.tell_owner(r['repo'], r['pr'], r['start_head'], 'unsure', _look(r))  # first: a fail is tried again
                _update(k, status=UNSURE, last='the start died before its answer')
            return None
        _post_thread(host, k)
        sent = _flush(host, k) if r.get('pending') else None
        r = records().get(k)
        if not r or not _no_stream(r):
            return sent  # the PR is closed, or the follow-up gave a codex thread its stream
        if now - float(r.get('checked') or 0) < CLAUDE_EVERY:
            return sent
        pr = pull(host, r['repo'], r['pr'])
        if pr['state'] != 'open':
            drop(r['repo'], r['pr'])
            return f"{k}: the PR is closed: its cloud worker is forgotten"
        note = sent
        if pr['updated'] != r.get('updated'):
            asked = _questions(host, k, r)
            note = asked or note
            r = _update(k, updated=pr['updated'], seen_at=now)
        r = _update(k, checked=now)
        if not pr['draft']:  # it marked the PR ready: its turn is over
            _update(k, status=FINISHED)
        elif r['status'] in (RUNNING, FINISHED) and now - float(r.get('seen_at') or r['at']) > QUIET:
            host.tell_owner(r['repo'], r['pr'], pr['head'], f"quiet:{r['thread']}",
                            f"the {r['agent']} cloud worker of {k} (session {r['thread']}) changed nothing on its draft PR "
                            f"for {QUIET // 3600} h. Look at the session.")
            _update(k, status=QUIET_S)
            note = f"{k}: its {r['agent']} cloud session is quiet: the owner bot was told"
        elif r['status'] == FINISHED or (r['status'] == QUIET_S and r.get('seen_at') == now):
            _update(k, status=RUNNING)  # a draft again (rework), or it moved again
        return note


def _questions(host, k, r):
    """Hand on each new NEEDS-INPUT comment of a member on the PR. The id is marked after each
    hand-on, so a failed one is tried again and none goes twice."""
    from .cursor_workers import question_of
    since = datetime.fromtimestamp(float(r['at']), timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    out = host.sh(['gh', 'api', '--paginate', f"repos/{r['repo']}/issues/{r['pr']}/comments?since={since}&per_page=100",
                   '--jq', '.[] | {id,body,by:.author_association}'])
    asked = 0
    for line in out.splitlines():
        c = json.loads(line)
        first = (c.get('body') or '').lstrip().split('\n', 1)[0]
        if int(c['id']) <= int(r.get('question') or 0) or c.get('by') not in ('OWNER', 'MEMBER', 'COLLABORATOR') \
                or 'NEEDS-INPUT' not in first:
            continue
        q = question_of(c['body'])
        if q:
            host.ask(r['repo'], r['pr'], q)
            asked += 1
        r = _update(k, question=int(c['id']))
    return f"{k}: the cloud worker asked {asked} question(s)" if asked else None


# -- a card whose route is not set up ------------------------------------------------------------

def _told_key(repo, n, agent, cloud):
    return f"no-agent-route:{repo}#{int(n)}:{agent}{':cloud' if cloud else ''}"


def told_waiting(repo, n, agent, cloud):
    from . import alerts
    return alerts.done_now(alerts.state(), _told_key(repo, n, agent, cloud))


def tell_waiting(repo, n, agent, cloud, why, sh=None):
    """One comment on issue repo#n: its worker cannot start yet, and it stays in Backlog
    (methodology #456, point 5). Once per card and route; marked only after the post."""
    from . import alerts, ghretry
    from .webhook import NOTE_MARK
    once = _told_key(repo, n, agent, cloud)
    with alerts.once_lock(once):
        st = alerts.state()
        if alerts.done_now(st, once):
            return False
        ghretry.comment(sh or Host().sh, repo, n,
                        f"This card asks for a {agent.capitalize()} worker{' in the cloud' if cloud else ''}, but {why}. "
                        "It stays in Backlog, and no other worker starts on it. It starts when the route is set "
                        f"up, or when the Agent field or the `cloud` label changes.\n\n{NOTE_MARK}")
        st.mark(once)
        return True


# -- CLI ---------------------------------------------------------------------------------------

def main(argv=None, out=print):
    ap = argparse.ArgumentParser(prog='swarm-cloud-workers', description='Codex cloud and Claude cloud workers.')
    ap.add_argument('cmd', nargs='?', default='list', choices=('list', 'poll', 'tell', 'drop', 'adopt'))
    ap.add_argument('pr', nargs='?', help='owner/repo#PR')
    ap.add_argument('text', nargs='*')
    ap.add_argument('--agent', choices=ADOPTS, help='adopt: the vendor of the run')
    ap.add_argument('--thread', help='adopt: the thread or session id of the run')
    a = ap.parse_args(argv)
    if a.cmd == 'poll':
        poll(out=out)
        return 0
    if a.cmd == 'list':
        for k, r in sorted(records().items()):
            out(f"{k} {r['status']:9} {r['agent']} {r.get('thread') or '(no id yet)'} on {r['branch']}"
                + (f" queued {len(r['pending'])}" if r.get('pending') else '')
                + (f": {r['last'][:120]}" if r.get('last') else ''))
        return 0
    m = re.fullmatch(r'([^/\s]+/[^/\s#]+)#(\d+)', a.pr or '')
    if not m:
        print('swarm-cloud-workers: name the PR as owner/repo#PR', file=sys.stderr)
        return 2
    if a.cmd == 'drop':
        with _lock(a.pr):  # never while a poll or a relay works on it
            out(f"{a.pr}: " + ('dropped' if drop(m[1], m[2]) else 'no cloud worker'))
        return 0
    if a.cmd == 'adopt':
        if not a.agent or not a.thread:
            print('swarm-cloud-workers: adopt needs --agent and --thread', file=sys.stderr)
            return 2
        try:
            r = adopt(m[1], m[2], a.agent, a.thread)
        except Exception as e:
            print(f"swarm-cloud-workers: not adopted: {e}", file=sys.stderr)
            return 1
        out(f"{key(m[1], m[2])}: " + ('registered already' if r.get('already') else 'adopted')
            + f": {r['agent']} {r['thread']} on {r['branch']} ({r['status']})")
        return 0
    ok, note = tell(m[1], m[2], ' '.join(a.text))
    out(note)
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
