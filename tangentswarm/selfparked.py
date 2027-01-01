"""A worker that stops by itself never leaves its card with no worker and no alert (tangentswarm #928).

On Dec 26 the worker of PR #876 tried an edit of the live config. Claude Code auto mode blocked
it, and the worker ended its turn. The fast park pass (parking.fast_pass) parked it 10 s later.
The card stayed in In Progress for 22 hours, and nobody was told:
  - the pane watcher looks once a minute, so it never saw the idle Claude;
  - the sanity check counts a parked session as a live worker;
  - the idle sweep waits 2 hours, and it runs only when the cascade runs. The board was quiet.

This pass runs in the watchdog, once a minute, on every swarm board (never on a board with a
manager bot). It takes each open PR in In Progress that has no live Claude and no worker on its
way (stuck), for GRACE s or more. It reads the last turn of the parked session (read_stop) and
does one thing:

  denied     the last call of the turn was blocked or denied. The swarm posts the question for the
             worker, and the card goes to Needs Input. Claude Code tells the worker not to ask.
  asked      the worker called needs_input, but its card did not move (Project 6): the card goes to
             Needs Input. The question is on the PR already.
  question   the last text asks Michal something: posted, and the card goes to Needs Input.
  waits      the last text waits for an open issue or PR: the hold of tangentswarm.blocked (native
             link, label, comment), and the card goes to Blocked.
  retry      all else: the parked session is resumed (the way of the idle sweep), at most
             MAX_TRIES times per head, RETRY_EVERY s apart. Then SwarmBot is told that a person
             must look, again every REALERT s.
  gone       no parked session for START_GRACE s: SwarmBot is told, again every REALERT s. No
             worker is started: a person or an agent that is not a Claude can work on the PR.
             The idle sweep starts one when the PR is idle for its longer time.

A stop was handled when the card went to Needs Input or Blocked after the turn of that stop began:
it is a retry, so an answered question is never asked again. The time is the one of GitHub's own
status change event (Ops.history), never the time when a pass saw the column: a snapshot can show a
hold that is over, and a new stop would look handled (Codex on PR #934). It is compared with the
start of the turn: a worker that got its answer can stop again before its card leaves the hold.

SwarmBot gets one ping for each action (stall.wake_now). A ping that fails is kept and sent again.
An action that fails is tried again after ERROR_WAIT s, and after MAX_FAILS failures SwarmBot is
told. The full call that was denied can hold a secret, so no comment has it: only the tool, its
description or file, and the reason.

A card whose worker runs in the cloud is left alone, also when a person started the cloud thread
(cloudworkers.cloud_worker, tangentswarm #1054). Nothing local is resumed or started for it.

An issue in Active with no open PR and no launch in flight has no worker either. The sanity check
reports it on the platform board. For the other boards this pass tells SwarmBot (active_pass).

tangentswarm #1056: a card where a look found nothing to do is not read again each minute. Its record
keeps seen = {key, at, due}: key, a hash of what the events and this host show (the card of the
snapshot, its worker, the parked session and its transcript: _key); due, when a timer of this pass
ends (the next resume or the next alert). The pass reads the card again when the key changed, at
due, and RECHECK s after the last read (an event can get lost). All cards that need a look are read
together (Ops.facts). Those facts never start an action: the card is read alone right before it.

State: selfparked.json beside the watch state, keyed by owner/repo#n. One pass runs at a time.
"""
import contextlib
import fcntl
import hashlib
import json
import os
import re
import time
from pathlib import Path

from . import board, localcfg

GRACE = int(os.environ.get('SWARM_SELFPARK_GRACE', '60'))  # s with no worker before the pass acts
# s with no worker and no parked session: a launch can still be on its way
START_GRACE = int(os.environ.get('SWARM_SELFPARK_START_GRACE', '600'))
MAX_TRIES = int(os.environ.get('SWARM_SELFPARK_MAX_TRIES', '2'))  # resumes per PR head
RETRY_EVERY = int(os.environ.get('SWARM_SELFPARK_RETRY', '600'))  # s between two resumes
CLOUD_EVERY = int(os.environ.get('SWARM_SELFPARK_CLOUD', '600'))  # s before a cloud worker is looked up again
ERROR_WAIT = int(os.environ.get('SWARM_SELFPARK_ERROR_WAIT', '300'))  # s after a failed action
MAX_FAILS = int(os.environ.get('SWARM_SELFPARK_MAX_FAILS', '3'))  # failures in a row before SwarmBot is told
REALERT = int(os.environ.get('SWARM_SELFPARK_REALERT', '14400'))  # s between two "a person must look" alerts
# tangentswarm #1056: s after which a card with no change is read again (a lost event)
RECHECK = int(os.environ.get('SWARM_SELFPARK_RECHECK', '1800'))
TAIL = 4_000_000  # bytes of a transcript that are read
DENIED, ASKED, QUESTION, WAITS, RETRY, GONE = 'denied', 'asked', 'question', 'waits', 'retry', 'gone'
# the spool requests that can still move the card or start its worker
SPOOL_OPS = ('stophook', 'handoff', 'report', 'needs_input', 'launch', 'start', 'tslaunch', 'park')

DENIAL_RE = re.compile(r"^\s*(?:Error:\s*)?(?:Permission for this (?:action|command|tool use) (?:was|has been) denied|"
                       r"Permission to use .{1,80} has been denied|The user doesn['\u2019]t want to proceed with this tool use)")
REASON_RE = re.compile(r'Reason:\s*(.{1,200}?)\.\s')
POSTED_RE = re.compile(r'"posted"\s*:\s*true')
SENTENCE_RE = re.compile(r'(?<=[.!?])\s+|\n+')
# A wait of the worker itself: "I wait for #12", "this PR is blocked by owner/repo#12", "I cannot go
# on until #12 is merged". A wrong hold stops good work, so the words must stand close together:
# the worker or its PR, the wait words, at most five plain words, the reference.
_NEAR = r"(?:\s+(?!but\b|and\b|so\b|because\b)[\w'\u2019-]+){0,5}?\s+\(?$"
WAIT_RE = re.compile(
    r"\b(?:i|we|it|(?:this|the|my)\s+(?:pr|work|branch|change|issue|ticket|merge|rest|next\s+step)|(?:pr\s+)?#\d+)\b"
    r"(?:\s+(?:am|is|are|now|still|also|only|must|have\s+to|has\s+to|will|['\u2019]m)|['\u2019](?:m|s|re)){0,4}\s+"
    r"(?:blocked\s+(?:by|on|until)|wait(?:s|ing)?\s+(?:for|on|until)|depends?\s+on|"
    r"(?:cannot|can\s?not|can['\u2019]t)\s+(?:go\s+on|continue|start|finish|proceed)\s+(?:until|before|without))" + _NEAR, re.I)
REF_RE = re.compile(r'https://github\.com/([\w.-]+/[\w.-]+)/(?:pull|issues)/(\d+)|(?<![\w/#])([\w.-]+/[\w.-]+)#(\d+)|'
                    r'(?<![\w/#])#(\d+)')


# -- the last turn of a session (pure) -------------------------------------------------------

def _text_of(content):
    if isinstance(content, str):
        return content
    return '\n'.join(x.get('text') or '' for x in content or () if isinstance(x, dict) and x.get('type') == 'text')


def _call(name, args):
    """What a denied call was, in words that are safe on GitHub: never the command itself."""
    args = args if isinstance(args, dict) else {}
    what = args.get('description') or args.get('file_path') or args.get('notebook_path') or args.get('url') or ''
    return f"{name}: {' '.join(str(what).split())[:300]}" if what else str(name)


def read_stop(path):
    """The last turn of the Claude transcript at path: {began, at, text, denied, asked}, or None
    when it cannot be read.
      began   epoch s of its first message (the prompt or relay that started it)
      at      epoch s of its last message
      text    its last assistant text ('' for none)
      denied  {call, reason} when a call was denied and no later call of the turn worked
      asked   True when needs_input took a question in the turn"""
    try:
        with open(path, 'rb') as f:
            size = f.seek(0, os.SEEK_END)
            f.seek(max(0, size - TAIL))
            lines = f.read().decode('utf-8', 'replace').splitlines()
    except (OSError, TypeError):
        return None
    from .sweep import _ts
    out, uses, seq = None, {}, 0
    for raw in lines:
        try:
            d = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(d, dict) or d.get('isSidechain') or d.get('type') not in ('user', 'assistant'):
            continue
        content = (d.get('message') or {}).get('content')
        parts = [x for x in content if isinstance(x, dict)] if isinstance(content, list) else []
        results = [x for x in parts if x.get('type') == 'tool_result']
        if d['type'] == 'user' and not results:
            if d.get('isMeta') or not _text_of(content).strip():
                continue
            out, uses = dict(began=None, at=None, text='', denied=None, asked=False), {}  # a new prompt: a new turn
        if out is None:
            out = dict(began=None, at=None, text='', denied=None, asked=False)
        seq += 1
        out['at'] = _ts(d.get('timestamp')) or out['at']
        out['began'] = out['began'] or out['at']
        if d['type'] == 'assistant':
            out['text'] = _text_of(content).strip() or out['text']
            for x in parts:
                if x.get('type') == 'tool_use':
                    uses[x.get('id')] = (seq, x.get('name') or 'a tool', x.get('input'))
            continue
        for x in results:
            began, name, args = uses.get(x.get('tool_use_id')) or (0, 'a tool', None)
            said = _text_of(x.get('content'))
            if x.get('is_error') and (d.get('toolDenialKind') or DENIAL_RE.match(said)):
                m = REASON_RE.search(said + ' ')
                out['denied'] = dict(call=_call(name, args), reason=m.group(1).strip() if m else '', seq=seq)
            elif out['denied'] and began > out['denied']['seq'] and not x.get('is_error'):
                out['denied'] = None  # it went on another way
            if str(name).endswith('needs_input') and POSTED_RE.search(said):
                out['asked'] = True
    if out and out['denied']:
        out['denied'].pop('seq')
    return out


def waits_for(text, repo, own=()):
    """[(repo, n)] of the issues and PRs that text says it waits for, in order. own: the numbers
    in repo that are the worker's own PR and issues."""
    out = []
    for s in SENTENCE_RE.split(text or ''):
        hit = False  # after the first reference, "#12 and #13" goes on
        for r in REF_RE.finditer(s):
            before = s[:r.start()]
            hit = bool(WAIT_RE.search(before)) or (hit and bool(re.search(r'\d\)?(?:,|\s+and|,\s+and)\s+(?:pr\s+|issue\s+)?\(?$', before, re.I)))
            ref = (r.group(1) or r.group(3) or repo, int(r.group(2) or r.group(4) or r.group(5)))
            if hit and ref not in out and not (ref[0].lower() == repo.lower() and ref[1] in own):
                out.append(ref)
    return out


def asks(text):
    """The question for Michal in the last text, or None (the test of the Stop hook)."""
    from . import questioncard as qc, stophook
    q = qc.question_part(text, stophook.WAITING_RE) if text else None
    if not q or stophook.no_question(q, None) or qc.self_step(q, stophook.WAITING_RE):
        return None
    return q


def denied_question(stop):
    d = stop['denied']
    said = f"\n\nThe last words of the worker:\n\n{stop['text'][:1500]}" if stop.get('text') else ''
    why = f" Claude Code gave this reason: {d['reason']}." if d['reason'] else ''
    return (f"Claude Code blocked an action of the worker, and the worker stopped. What must happen with this action?\n\n"
            f"The blocked action: {d['call']}.{why}{said}\n\n"
            "Options:\n"
            "A. You do the action. Answer here when it is done.\n"
            "B. You allow the action in the Claude Code permissions of the host. Answer here, and the worker tries "
            "it again.\n"
            "C. The worker goes on without the action. Say what it must do in its place.")


# -- the state -------------------------------------------------------------------------------

def state_path():
    from . import alerts
    return Path(alerts.STATE).parent / 'selfparked.json'  # read at call time: tests move STATE


@contextlib.contextmanager
def _alone(path):
    """True while no other pass runs (the daemon and swarm-watch --once), else False. The state
    file is read and written only under this lock."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(f'{path}.lock', 'a') as lk:
        try:
            fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True


def _load(path):
    try:
        d = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in d.items() if isinstance(v, dict)} if isinstance(d, dict) else {}


def _save(path, d):
    tmp = path.with_name(f'{path.name}.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(d, indent=1, sort_keys=True))
    os.replace(tmp, path)


# -- the cards -------------------------------------------------------------------------------

def read_cards(gql, snap, out=print):
    """(cards, repos): the open PR cards of each swarm board, from the shared snapshots, and the
    repos whose board was read. A board that cannot be read is left out, with one line."""
    from . import boardcache, boards, noissue
    cards, repos = [], set()

    def add(b, repo, n, col, branch, head, labels, closes, mergeable, no_issue=False, moved=None):
        cards.append(dict(board=b.number, repo=repo, n=int(n), col=col, branch=branch, head=head or '',
                          labels={str(x).lower() for x in labels}, closes=[int(i) for i in closes],
                          issues=[(int(i), '') for i in closes],
                          mergeable=mergeable, no_issue=no_issue, moved=moved, url=f'https://github.com/{repo}/pull/{n}'))
    for it, c in boardcache.open_prs(snap):
        add(board.DEFAULT, boardcache.REPO, c['number'], boardcache.col(it), c.get('headRefName'), c.get('headRefOid'),
            boardcache.pr_labels(c), [i['number'] for i in boardcache.closes(c)], c.get('mergeable'),
            noissue.exempt(c), moved=(snap.get('moves') or {}).get(it.get('id')))
    repos.add(boardcache.REPO)
    for b in board.BOARDS[1:]:
        if b.manager:
            continue
        try:
            for col, rows in boards.snapshot(gql, b).items():
                for p in rows:
                    add(b, p['repo'], p['number'], col, p.get('branch'), p.get('head'), p.get('labels') or (),
                        p.get('closes') or (), p.get('mergeable'), moved=p.get('moved'))
            repos |= set(b.repos)
        except Exception as e:
            out(f"self-parked: board {b.number} not read: {type(e).__name__}: {str(e)[:160]}")
    return cards, repos


HISTORY_FIELDS = """timelineItems(last:50,itemTypes:[PROJECT_V2_ITEM_STATUS_CHANGED_EVENT]){nodes{
  ...on ProjectV2ItemStatusChangedEvent{createdAt previousStatus status project{id}}}}"""
HISTORY_Q = """query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){pullRequest(number:$n){
 %s}}}""" % HISTORY_FIELDS


def history_of(nodes, project):
    """{held, left, stay} (epoch s, or None) from the status change events of a PR on project:
    its last move into Needs Input or Blocked, its last move out of one of them, and its last move
    of any kind."""
    from .sweep import _ts
    hold = (board.NEEDS_INPUT, board.BLOCKED)
    ev = [(_ts(e.get('createdAt')) or 0, e.get('previousStatus'), e.get('status')) for e in nodes or ()
          if e and (e.get('project') or {}).get('id') == project]
    last = lambda ts: max(ts, default=None)  # noqa: E731
    return dict(held=last([t for t, _, to in ev if to in hold]), left=last([t for t, frm, _ in ev if frm in hold]),
                stay=last([t for t, _, _ in ev]))


def _history(pr, repo):
    return history_of(((pr or {}).get('timelineItems') or {}).get('nodes'), board.for_repo(repo).id)


class Ops:
    """What the pass reads and does outside this module. Tests replace the methods."""

    def __init__(self, g):
        self.g, self.pages = g, {}

    # -- reads
    def workers(self, now):
        """(live, waiting, parked): live, the live_set of the sweep; waiting(c), True when a worker
        is on its way or the start is held; parked(c), True with a parked session."""
        from . import sanity, slots, sweep, tslaunch
        coming = sweep.waiting_test()
        hold = {(board.PLATFORM_REPO, n) for n in slots.waiting()} | tslaunch.held_prs() \
            | sweep.waiting_prs(now) | tslaunch.pr_launches(now)
        held = sanity.start_held()
        return (sweep.live_set(), lambda c: coming(c) or (c['repo'], c['n']) in hold
                or (held and c['repo'] in sanity.HOLD_REPOS), sweep.parked_test())

    def row(self, c):
        """The park record of card c's session: {session, cwd, screen, at}, or None."""
        from . import parking, slots
        rec = parking.find_of_pr(repo=c['repo'], branch=c['branch'])
        if rec:
            return rec
        if c['repo'] == board.PLATFORM_REPO:
            rec = (slots.load().get('parked') or {}).get(str(c['n']))
        else:
            rec = slots.closed_record(c['repo'], c['n'], c['branch'])
        return dict(rec, cwd=rec.get('worktree') or '') if rec else None

    def mark(self, row):
        """What changes when the parked session of row writes its transcript: [mtime, size], or None."""
        from . import parking
        try:
            st = os.stat(parking.transcript(row.get('cwd') or '', row.get('session') or ''))
        except OSError:
            return None
        return [st.st_mtime_ns, st.st_size]

    def stop(self, row):
        from . import parking
        return read_stop(parking.transcript(row.get('cwd') or '', row.get('session') or ''))

    def in_flight(self, c, row):
        """True while a spool request of this worker waits or runs: it can still move the card."""
        from . import spool
        cwd = (row or {}).get('cwd')
        return any((cwd and r.get('cwd') == cwd) or (str(r.get('pr') or '') == str(c['n'])
                                                     and r.get('repo') in (None, '', c['repo']))
                   for r in spool.in_flight(ops=SPOOL_OPS))

    def facts(self, cards):
        """{(repo, n): (card, history)} of the cards, read now with batched queries: the answers
        of card() and history(). Raises when they were not all read."""
        got = board.pr_cards(self.g['gql'], [(c['repo'], c['n']) for c in cards], HISTORY_FIELDS)
        return {(repo, n): (card, _history(pr, repo)) for (repo, n), (card, pr) in got.items()}

    def card(self, c):
        return board.pr_card(self.g['gql'], c['repo'], c['n'], board.for_repo(c['repo']))

    def busy(self, c):
        from . import sweep
        return sweep.busy_now(c)

    def cloud(self, c):
        """True when a cloud worker has issue or PR c, and nothing must resume it."""
        from . import cloudworkers
        return cloudworkers.at_work(cloudworkers.cloud_worker(c['repo'], c['n'], self.lookup))

    def lookup(self, q, **v):
        """gql, with one read of the cards of a repo for this pass (an Ops lives for one pass): the
        cloud lookup of each card of another owner asks for them (tangentswarm #1056). Only an
        answer is kept, and no action uses it."""
        from . import boards
        if q != boards.CONTENT_ITEMS_Q:
            return self.g['gql'](q, **v)
        k = tuple(sorted(v.items(), key=lambda x: x[0]))
        if k not in self.pages:
            self.pages[k] = self.g['gql'](q, **v)
        return self.pages[k]

    def history(self, c):
        owner, name = c['repo'].split('/')
        d = self.g['gql'](HISTORY_Q, owner=owner, name=name, n=int(c['n']))
        return _history(((d or {}).get('repository') or {}).get('pullRequest'), c['repo'])

    def answered(self, c, since):
        """True when the question of the turn that began at since has an answer. An older question
        with an answer says nothing: the comment of the new one can have failed."""
        from . import needsinput
        q = needsinput.read_question(self.g['gql'], c['repo'], c['n']) or {}
        return bool(q.get('answered') and (q.get('at') or 0) >= since)

    def open_refs(self, refs):
        from . import blocked
        states = blocked.blocker_states(self.g['gql'], refs)
        return [r for r in refs if states.get(r) == 'OPEN']

    # -- actions
    def _ex(self, c):
        from . import webhook
        ex = webhook.Executor(g=self.g)
        ex.repo, ex.board_ = c['repo'], board.for_repo(c['repo']) or board.DEFAULT
        return ex

    def post(self, c, q, key):
        """The question on the PR, once per key, and for a board with its own owner bot the wake of
        that bot (the platform board's questions are routed from the column: needsinput.route)."""
        from . import alerts, ghretry, questioncard as qc, stophook
        st, once = alerts.state(), f"self-parked:{key}"
        with alerts.once_lock(once):
            if not alerts.done_now(st, once):
                body = qc.body(stophook.QUESTION_MARK, c['n'], q, qc.info(self.g, c['n'], c['repo']), c['closes'],
                               how='asked by the swarm for the worker that stopped')
                ghretry.comment(self._ex(c)._sh, c['repo'], c['n'], body)
                st.mark(once)
        if c['repo'] != board.PLATFORM_REPO:
            sent = alerts.tell_owner_bot('needs-input', c['repo'], c['n'], question=q)
            if sent is not True and sent != 'already sent':
                return f"the owner bot was not woken: {sent}"
        return None

    def move(self, c, item, col):
        return self._ex(c).move(c['n'], item, col, repo=c['repo'], frm=board.IN_PROGRESS, expect=(board.IN_PROGRESS,))

    def hold(self, c, refs, reason):
        from . import blocked
        blocked.hold(c['repo'], c['n'], refs, reason, gql=self.g['gql'])
        r = blocked.follow_pr(c['repo'], c['n'], gql=self.g['gql'])
        if r['state'] == 'error':
            raise RuntimeError(r['why'])
        return r['why']

    def resume(self, c, rule, why):
        from . import questioncard as qc, sweep
        titles = qc.info(self.g, c['n'], c['repo']).get('issues') or {}
        return sweep.start_or_resume(dict(c, issues=[(i, titles.get(i) or f'issue #{i}') for i in c['closes']]), rule, why)

    def ping(self, text, key, c):
        from . import stall
        return stall.wake_now(text, key, pr=c['n'], kind='self-parked', repo=c['repo'])


# -- the pass --------------------------------------------------------------------------------

def run(g, snap, now=None, dry=False, ops=None, path=None, cards=None, active=None):
    """One pass. Returns the log lines. cards: read_cards' answer, active: active_pass (tests)."""
    now = time.time() if now is None else now
    ops, path = ops or Ops(g), path or state_path()
    lines = []
    with _alone(path) as mine:
        if not mine:
            return ['self-parked: another pass runs: skipped']
        d = _load(path)
        got, repos = cards if cards is not None else read_cards(g['gql'], snap, lines.append)
        live, waiting, parked = ops.workers(now)
        plans = {}
        for c in got:
            k = f"{c['repo']}#{c['n']}"
            try:
                plans[k] = _plan(c, d.setdefault(k, {}), live, waiting, parked, ops, now, dry)
            except Exception as e:  # told below, in the turn of its card
                plans[k] = e
        facts = _facts(ops, [c for c in got if isinstance(p := plans[f"{c['repo']}#{c['n']}"], dict) and p['look']])
        for c in got:
            k = f"{c['repo']}#{c['n']}"
            rec = d.setdefault(k, {})
            try:
                plan = plans[k]
                if isinstance(plan, Exception):
                    raise plan
                if not plan:
                    for x in ('since', 'seen'):
                        rec.pop(x, None)
                    if c['col'] != board.IN_PROGRESS:
                        for x in ('fails', 'error_at'):
                            rec.pop(x, None)
                    line = None
                else:
                    line = _one(c, k, rec, plan, ops, now, dry, facts.get((c['repo'], c['n']))) if plan['look'] else None
            except Exception as e:  # one card never stops the rest
                line = _failed(c, k, rec, e, now)
            if line:
                lines.append(f"self-parked: {k}: {line}")
            if not dry:
                _send(c, k, rec, ops, lines)
                _save(path, d)  # after each card: a crash later in the pass loses no outcome
        try:
            lines += (active or active_pass)(ops, got, repos, d, now, dry) or []
        except Exception as e:
            lines.append(f"self-parked: the Active issues were not checked: {type(e).__name__}: {str(e)[:160]}")
        if not dry:
            open_ = {f"{c['repo']}#{c['n']}" for c in got}
            for k in [k for k, r in d.items() if not r.get('issue')
                      and (not r or (k not in open_ and k.rsplit('#', 1)[0] in repos))]:
                del d[k]
            _save(path, d)
    return lines


def _stuck(c, live, waiting):
    """True when the card is in In Progress and nobody works on it or is on the way."""
    from .sweep import HOLD_LABELS, _name
    return (c['col'] == board.IN_PROGRESS and not c['labels'] & HOLD_LABELS
            and (_name(c['repo']), c['branch']) not in live and (None, c['branch']) not in live and not waiting(c))


def _tell(rec, key, text):
    """Keep a ping for SwarmBot in the record until it is delivered (_send)."""
    rec['pings'] = ([p for p in rec.get('pings') or [] if p[0] != key] + [[key, text]])[-5:]


def _send(c, k, rec, ops, lines):
    left = []
    for key, text in rec.get('pings') or []:
        try:
            ok = ops.ping(text, key, c)
        except Exception as e:
            ok = False
            lines.append(f"self-parked: {k}: {type(e).__name__}: {str(e)[:160]}")
        if not ok:
            left.append([key, text])
            lines.append(f"self-parked: {k}: SwarmBot was not reached: the next pass sends it again")
    rec.pop('pings', None)
    if left:
        rec['pings'] = left


def _failed(c, k, rec, e, now):
    rec['error_at'] = now
    rec['fails'] = int(rec.get('fails') or 0) + 1
    why = f"{type(e).__name__}: {str(e)[:300]}"
    if rec['fails'] % MAX_FAILS == 0:
        _tell(rec, f"self-parked-failed:{k}@{int(now)}",
              f"{k} is in {c['col']} with no live worker, and the swarm could not act on it {rec['fails']} times: {why}. "
              "A person must look.")
    return f"failed: {why}; tried again later"


def decide(stop, c, handled, answered=lambda: False, open_refs=lambda refs: refs, came_back=False):
    """(kind, detail) for a card whose worker stopped. handled: the card went to Needs Input or
    Blocked for this stop. came_back: it left one of them after this stop. detail of a retry: True when the worker must read an answer first."""
    if stop and not handled:
        if stop['asked'] and not answered():
            if c['repo'] != board.PLATFORM_REPO:  # there needs_input moves the card: it came back
                return ASKED, None
        elif stop['denied']:
            return DENIED, denied_question(stop)
        elif not stop['asked']:
            q = asks(stop['text'])
            if q:
                return QUESTION, q
            refs = waits_for(stop['text'], c['repo'], [c['n']] + c['closes'])
            refs = open_refs(refs) if refs else []
            if refs:
                return WAITS, refs
    return RETRY, bool(handled or came_back or (stop and stop['asked']))


def _key(c, parked, row, ops):
    """A hash of what the events and this host show of card c and its worker."""
    row = row or {}
    what = [c['col'], c['head'], c['branch'], sorted(c['labels']), sorted(c['closes']), c.get('moved'), bool(parked),
            [str(row.get(x) or '') for x in ('session', 'cwd', 'at')], ops.mark(row) if row else None]
    return hashlib.sha1(json.dumps(what).encode()).hexdigest()


def _plan(c, rec, live, waiting, is_parked, ops, now, dry):
    """What this pass knows of card c with no GitHub read: None when it is not stuck, else {look,
    parked, row, key}. look: the card must be read now."""
    if not _stuck(c, live, waiting):
        return None
    parked = is_parked(c)
    row = ops.row(c) if parked else None
    if dry and row:
        from .parking import at_key
        rec.setdefault('since', at_key(row))
    since = rec.setdefault('since', now)
    if now - since < (GRACE if parked else START_GRACE) or now - rec.get('error_at', 0) < ERROR_WAIT:
        return dict(look=False)
    if now - rec.get('cloud_at', 0) < CLOUD_EVERY or ops.in_flight(c, row):
        return dict(look=False)
    key, seen = _key(c, parked, row, ops), rec.get('seen') or {}
    same = seen.get('key') == key and 0 <= now - seen.get('at', 0) < RECHECK and now < seen.get('due', 0)
    look = dry or not same
    if look and _in_cloud(c, rec, ops, now):  # it reads GitHub: only for a card that needs a look (#1056)
        look = False
    return dict(look=look, parked=parked, row=row, key=key)


def _still(c, plan, ops, now):
    """True when the worker of card c (as the snapshot gave it) is as _plan saw it, all read again now:
    no live worker, none on its way, no spool request, and the same parked session with the same
    transcript. The plans are made before the first action, and each action can take minutes: a
    relay can resume a worker, and it can park a new session (Codex on PR #1061). A card that
    changed gets no action and no alert: the next pass decides from the new facts."""
    live, waiting, is_parked = ops.workers(now)
    if not _stuck(c, live, waiting):
        return False
    parked = is_parked(c)
    row = ops.row(c) if parked else None
    return not ops.in_flight(c, row) and _key(c, parked, row, ops) == plan['key']


def _in_cloud(c, rec, ops, now):
    """True when a cloud worker has card c (tangentswarm #1054): it is left alone for CLOUD_EVERY s."""
    if not ops.cloud(c):
        return False
    rec['cloud_at'] = now
    for x in ('fails', 'error_at', 'seen'):
        rec.pop(x, None)
    return True


def _facts(ops, cards):
    """Ops.facts of the cards that need a look. When the batched read fails, {}: each card is then
    read alone, so one bad card stops no other, and a failure is counted for its own card."""
    if not cards:
        return {}
    try:
        return ops.facts(cards)
    except Exception:
        return {}


def _due(rec, kind, now):
    """When a timer of this pass ends for a card that stays as it is."""
    again = rec.get('tried_at', 0) + RETRY_EVERY
    return again if kind == RETRY and now < again else rec.get('looked_at', now) + REALERT


def _one(c, k, rec, plan, ops, now, dry, facts=None):
    """Act on one stuck card. Returns the log line, or None. facts: what the batched read of this
    pass says of it, enough to see that there is nothing to do; an action reads the card again."""
    parked, row, given = plan['parked'], plan['row'], c
    rec.pop('seen', None)  # a look that fails leaves none: the next pass reads the card again
    # the actions on other cards can take a while
    if not facts and (ops.in_flight(c, row) or _in_cloud(c, rec, ops, now)):
        return None
    # the snapshot can be old: the card and the worker are read again right before the action
    fresh = facts[0] if facts else ops.card(c)
    if not fresh or fresh.get('state') != 'OPEN' or fresh.get('col') != board.IN_PROGRESS:
        rec['seen'] = dict(key=plan['key'], at=now, due=now + RECHECK)
        return None
    if ops.busy(c):
        return None
    c = dict(c, head=fresh.get('head') or c['head'])
    past = facts[1] if facts else ops.history(c)
    if (rec.get('head'), rec.get('stay')) != (c['head'], past['stay']):  # new work, or the card came in again
        for x in ('tries', 'tried_at', 'looked_at'):
            rec.pop(x, None)
        rec.update(head=c['head'], stay=past['stay'])
    stop = ops.stop(row) if row else None
    at, began = (stop or {}).get('at') or 0, (stop or {}).get('began') or 0
    # held_at: this pass's own move. GitHub can show its event late, or not at all (another owner's board)
    handled = max(past['held'] or 0, rec.get('held_at') or 0) >= max(began, 1)
    kind, detail = decide(stop, c, handled, lambda: ops.answered(c, began), ops.open_refs,
                          (past['left'] or 0) > at) if parked else (GONE, None)
    if dry:
        return f"would act: {kind}{f' {detail}' if kind == WAITS else ''}"
    if facts and not (kind == GONE or kind == RETRY and (now - rec.get('tried_at', 0) < RETRY_EVERY
                                                         or int(rec.get('tries') or 0) >= MAX_TRIES)):
        return _one(given, k, rec, plan, ops, now, dry)
    if not _still(given, plan, ops, now):  # the last look before an action or an alert
        return None
    stop_key = f"{k}:{(row or {}).get('session') or '-'}@{int(at)}"
    if kind == RETRY:
        line = _retry(c, k, rec, detail, ops, now)
    elif kind == GONE:
        line = _look(c, k, rec, 'no parked session, and no worker is on its way', now)
    elif kind == WAITS:
        refs = ', '.join(f'{r}#{n}' for r, n in detail)
        said = ops.hold(c, detail, f"The worker stopped and waits for {refs}.")
        after = (ops.card(c) or {}).get('col')
        # a skip of the hold is no error there, but then the card is not held (a board with no
        # Blocked column holds the PR where it is, by its label)
        if after != board.BLOCKED and board.BLOCKED in board.for_repo(c['repo']).option:
            raise RuntimeError(f"the hold did not move the card: it is in {after or 'no column'} ({said})")
        rec['held_at'] = now
        _tell(rec, f"self-parked:{stop_key}", f"{k}: its worker stopped and waits for {refs}. The swarm holds the PR: {said}")
        line = f"its worker waits for {refs}: {said}"
    else:
        note = ops.post(c, detail, stop_key) if kind != ASKED else None
        again = ops.card(c)  # the post can take a while
        if not again or again.get('col') != board.IN_PROGRESS or ops.busy(c) or not _still(given, plan, ops, now):
            return 'the card or its worker changed during the post: not moved'
        if ops.move(c, again['item'], board.NEEDS_INPUT) is False:
            raise RuntimeError('the card was not moved to Needs Input (archived)')
        rec['held_at'] = now
        why = {DENIED: f"stopped after a blocked action ({(stop['denied'] or {}).get('call')})",
               ASKED: 'asked a question with needs_input and its card had not moved',
               QUESTION: 'stopped with a question'}[kind]
        screen = f" The saved screen: {row['screen']}." if row.get('screen') else ''
        _tell(rec, f"self-parked:{stop_key}",
              f"{k}: its worker {why}. The swarm moved the card to {board.NEEDS_INPUT}; the question for "
              f"{localcfg.HUMAN} is on the PR.{screen}" + (f" Note: {note}." if note else ''))
        line = f"its worker {why}: moved the card to {board.NEEDS_INPUT}" + (f"; {note}" if note else '')
    for x in ('fails', 'error_at'):
        rec.pop(x, None)
    if kind in (RETRY, GONE):
        rec['seen'] = dict(key=plan['key'], at=now, due=_due(rec, kind, now))
    return line


def _look(c, k, rec, why, now):
    """Tell SwarmBot, once per REALERT s, that a person must look at the card."""
    if now - rec.get('looked_at', 0) < REALERT:
        return None
    rec['looked_at'] = now
    _tell(rec, f"self-parked-look:{k}@{int(now)}",
          f"{k} is in {c['col']} with no live worker: {why}. A person must look.")
    return f"{why}: SwarmBot is told"


def _retry(c, k, rec, came_back, ops, now):
    tries = int(rec.get('tries') or 0)
    if now - rec.get('tried_at', 0) < RETRY_EVERY:
        return None
    if tries >= MAX_TRIES:
        return _look(c, k, rec, f"{tries} resumes at head {c['head'][:8]} did not move it", now)
    from .sweep import PARKED
    why = (f"{board.IN_PROGRESS} with no live worker; its worker stopped by itself and is parked"
           + ('; the card came back from a hold or a question: read the newest comments on the PR first'
              if came_back else ''))
    rec.update(tries=tries + 1, tried_at=now)
    ok, note = ops.resume(c, PARKED, why)
    if not ok:
        raise RuntimeError(f"the worker was not resumed: {note}")
    _tell(rec, f"self-parked-retry:{k}@{int(now)}",
          f"{k} was in {c['col']} with no live worker. The swarm resumed its worker (try {tries + 1} of "
          f"{MAX_TRIES}): {note}")
    return f"resumed its worker (try {tries + 1} of {MAX_TRIES}): {note}"


# -- Active issues of the boards with no issue snapshot --------------------------------------

def store_active(b):
    """[(repo, n)] of the open issues in Active on board b, from the board store."""
    import sqlite3
    from . import boardstore
    path = Path(boardstore.default_path())
    if not path.exists():
        return []
    with contextlib.closing(sqlite3.connect(f'file:{path}?mode=ro', uri=True, timeout=30)) as db:
        rows = db.execute("SELECT repo, number FROM cards WHERE board=? AND kind='Issue' AND open=1 AND gone=0 "
                          "AND place=? AND number IS NOT NULL ORDER BY repo, number", (b.number, board.ACTIVE)).fetchall()
    return [(repo, int(n)) for repo, n in rows if repo in b.repos]


def active_pass(ops, cards, repos, d, now, dry, listed=store_active, flying=None, read=None):
    """Tell SwarmBot of each issue in Active with no open PR and no launch in flight for
    START_GRACE s, on the boards whose issues the sanity check does not read. The store only
    names the issues: each one is read from GitHub before the alert."""
    from . import blocked, tracking, tslaunch
    have = {(c['repo'], i) for c in cards for i in c['closes']}
    lines, seen = [], set()
    flying = tslaunch.in_flight() if flying is None else flying
    for b in board.BOARDS[1:]:
        if b.manager:
            continue
        for repo, n in listed(b):
            k = f"issue:{repo}#{n}"
            if repo not in repos:  # its PRs were not read: not known, and its record stays
                seen.add(k)
                continue
            if (repo, n) in have or (repo, n) in flying:
                continue
            seen.add(k)
            rec = d.setdefault(k, {'issue': True})
            if now - rec.setdefault('since', now) < START_GRACE or \
                    now - max(rec.get('looked_at', 0), rec.get('alone_at', 0)) < REALERT:
                continue
            it = (read or blocked.read_item)(ops.g['gql'], repo, n)
            if (it or {}).get('state') != 'OPEN' or blocked.card_of(it, repo)[1] != board.ACTIVE:
                continue
            if tracking.alone(b, tracking.labels_of(it)):  # tangentswarm #1017: it is worked outside the swarm
                rec['alone_at'] = now  # read again after REALERT s: it can be opted in later
                continue
            try:
                cloud = ops.cloud(dict(repo=repo, n=n))
            except Exception as e:  # not known: the next pass looks again
                lines.append(f"self-parked: {repo}#{n}: its cloud worker was not read: {type(e).__name__}: {str(e)[:160]}")
                continue
            if cloud:  # tangentswarm #1054: its thread has no PR yet
                rec['alone_at'] = now
                continue
            text = (f"{repo}#{n} is in {board.ACTIVE} with no open PR, no worker and no launch on its way. "
                    "Start it again, or move it back to Backlog.")
            if dry:
                lines.append(f"self-parked: would tell SwarmBot: {text}")
                continue
            if ops.ping(text, f"self-parked-active:{repo}#{n}@{int(now)}", dict(repo=repo, n=n)):
                rec['looked_at'] = now  # only a delivered ping counts
                lines.append(f"self-parked: told SwarmBot: {text}")
    for k in [k for k, r in d.items() if r.get('issue') and k not in seen]:
        del d[k]
    return lines
