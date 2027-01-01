"""swarm-webhook: the deterministic GitHub hook for tangentcode/platform (tangentswarm #31).

Michal 2026-11-15 4:44 AM ET: swarmbot's GitHub activity hook woke an LLM on every platform
event and used 58% of all fleet usage. This server runs the same rules
(~/var/hook-rules-swarmbot.md) without an LLM, and wakes swarmbot only for the exceptions
it cannot handle.

  POST /github     a GitHub webhook delivery. The X-Hub-Signature-256 HMAC must match one
                   of the secrets (SECRET_FILES). The body goes to INBOX and the answer is
                   200 at once; one worker thread handles the inbox in order.
  GET  /health     "ok"

Every delivery and every decision is one JSON line in LOG, and rows in the append-only
SQLite event log (eventdb: a 'received' row before the reply, a 'handled' row after). classify() is a pure function of
(event, payload) -> [Action]; Executor runs the actions with the swarm's own tools:

  minbot   queue `swarm-advance --minbot N` (CI green, mergeable, Codex clean on the head,
           no open question; a pass moves the card to Ready and resolves addressed threads)
  cascade  set the rerun flag and queue `swarm-advance --cascade` for swarm-promoted
  codex    read the PR: findings on the head -> relay them to the worker (root-cause rule),
           card In Progress; clean -> minbot + cascade; no result yet -> nothing. On Project 6
           (tangentswarm #99) the worker is the live Claude in a tangentswarm.<slug> or
           methodology.<slug> worktree on the PR's head branch; with none, the findings are
           one deduped log line and swarmbot is not woken
  ci       a completed check suite on the PR head: red -> relay to the worker, card In
           Progress (only with a worker); green -> minbot (Auto Review, or Ready: a fix in
           place, tangentswarm #154) or cascade (Merging); red only from cancelled runs ->
           rerun each cancelled workflow run once per attempt, no relay, the card stays
           (tangentswarm #429)
  tip_ci   a completed run on a <branch>-vN pre-merge tip (no PR): the PR whose pre-merge
           record or pull has it gets a cascade (tangentswarm #149)
  handoff  a new head on a non-draft PR in In Progress or past it (or ready_for_review): mark
           ready, "@codex review" once per head, card Auto Review, cascade. A new head of a
           Ready PR fixed in place (tangentswarm #146) keeps the card in Ready. A card in Needs
           Input or Blocked is not moved: its PR becomes a draft again (tangentswarm #878)
  relay    a human comment on a PR in work: relay it to the worker, card In Progress
           A comment or review of Michal, or of the board owner bot for him, that asks for revisions
           while the card is in Human Review (revision_request, tangentswarm #844) moves the card
           to In Progress; that move is then a reject (below). Any other comment there waits
  issue_comment   Michal's comment (or minbot's relay of his words) on an issue whose open
           PR is in Needs Input: his answer, as on the PR (tangentswarm #249)
  reject / answered   Michal's card moves (Human Review -> In Progress, Needs Input -> In
           Progress, Active or Backlog): relay his comments since the head to the worker. A
           PR's card he moved to Backlog then goes to In Progress (tangentswarm #203). Any move out of
           Human Review first wakes swarm-promoted and queues the cascade (tangentswarm #136).
           A reject relays only the comments posted before the move (tangentswarm #210)
  park / unpark   a Project 6 card that leaves In Progress (any mover) parks its worker
           session; one that goes back to In Progress resumes it first (tangentswarm #219,
           methodology workflow.md "Park a worker session"). Both are the spool op 'park'
           (tangentswarm.parking); a relay of the same move resumes the worker before it sends
  sendback a Ready -> In Progress move (tangentswarm #210): the board owner bot sent the PR
           back. It comments first, then moves; the comments since the head and before the
           move go to the worker. A move with no such comment is the swarm's own (it relays
           its own reason) and is not relayed again
  merged   SIGUSR1 to swarm-promoted first (tangentswarm #67: Merging moves on at once),
           then the cascade, card Done, close each linked issue and its card Done, park the
           worker, active-gate sweeps
  closed   SIGUSR1 to swarm-promoted first, card Canceled; a close in Human Review or
           Merging queues the cascade (tangentswarm #136: its slot refills at once)
  closed_issue  after 'closed' (tangentswarm #679): each open issue of this repo that the
           closed PR closes goes Active -> Backlog when no open PR closes it now. It stays in
           Active when an answer on the closed PR says that another open PR keeps the work,
           until that PR ends (tangentswarm #981, kept.py). It goes to Discuss or Blocked when
           the answer that closed the PR keeps the issue open (tangentswarm #987, closeanswer.py)
  issue_closed  an issue closed while its card is in an open column (any column but Done and
           Canceled; tangentswarm #122, #264, #509): card Done (completed) or Canceled (not
           planned, duplicate); off the board if the board has no such column
  p6merge  a worker's `MERGE-READY <sha>` comment on a Project 6 PR: verify, merge and clean
           up at that sha with no AI (p6merge, tangentswarm #89)
  p6cleanup  a Project 6 merge event, after 'merged': p6merge at the merged head, never a merge
  cleanup  a merge event of any other repo (platform), after 'merged' (tangentswarm #118): end the
           idle worker with /exit, close its windows, remove the clean worktree, delete the local
           branch (mergecleanup; a busy worker is retried by swarm-promoted, a dirty tree reported once)
  deploy   a tangentcode/tangentswarm merge into main: start the deploy of main in its own
           unit (tangentswarm.deploy, #113: tests, restart, unit check, rollback)
  repo_deploy  a merge into the deploy branch of a repo with a [deploy_on_merge] entry: start
           its systemd unit with --no-block (tangentswarm.repodeploy, #689)
  card     a new PR or issue: Project 4 card with the right Status. A new platform PR is then
           checked for exactly one Active issue (tangentswarm #264, tangentswarm.oneactive)
  draft    a PR card moved into In Progress, Needs Input or Blocked by anyone (tangentswarm #266):
           the PR becomes a draft, after a fresh read shows it ready and still in that column
  issue_col  an issue card moved into a pull-request column by anyone (tangentswarm #647): the
           column sweep's rule open-issue-pr-col runs on that card at once, after a fresh read
           (Active when an open PR closes it, else Backlog), not at the next hourly sweep
  pr_col   a pull request card moved into an issue column by anyone (tangentswarm #700): the
           column sweep's rule pr-issue-col runs on that card at once, after a fresh read (open
           draft -> In Progress, open and ready -> Auto Review, merged -> Done, closed ->
           Canceled), not at the next hourly sweep
  fill    new work to start (tangentswarm #495): an issue card that comes into Backlog by
           anyone's move, a card added to the board already in Backlog, or a fast-track label
           added to an open issue on the board. Project 4: the cascade; Project 6: the
           Backlog pull of swarm-promoted (p6merge.request_pull); a manager board: nothing
  backlog_hold  the `blocked` label is added to an issue or PR, or a card comes into Backlog by
           anyone's move (tangentswarm #898): a blocked item in Backlog goes to Blocked, after a
           fresh read (blocked.hold_backlog). It runs before the fill and pr_col of the same move
  blocked_link  the `blocked` label is added to an issue or PR, or a comment with a
           `Blocked by: owner/repo#N` line is posted or edited, by anyone (tangentswarm #1039): an
           item with both, in either order, gets the native "Blocked by" link (blocked.link_comment)
  wake     an exception (EXCEPTIONS): one deduped, rate-limited POST to swarmbot's wake URL

`swarm-webhook replay --pr N [--pr M ...] [--dry]` runs the same handlers on a PR from its
current state (the Codex result and CI on the head), for events that were missed.
`swarm-webhook replay --delivery ID` runs them again on a delivery stored in the event DB.

A GitHub rate limit (tangentswarm #308): the action that hit it, and every later action of the
delivery, is not run and swarmbot is not woken. The delivery goes to the pending-replay queue
(replayq) from that action, and each later delivery with a real action waits behind it. After
the reset the worker runs them again oldest first, each from its first action that did not
run. A deploy is never started for a sha the live checkout already has.
`swarm-webhook replay --pending [--dry]` runs (or lists) the queue now.

A tooling error (tangentswarm #205: platform #736, a 120 s hr-gate timeout while tcode
thrashed; platform #713, a truncated `gh api --paginate` reply): a timeout or a truncated
GitHub reply says nothing about the PR, so it is never a CI failure and wakes no one at once.
The reads try again with a backoff (proc.read_json). If the action still fails, it is held in
the same pending-replay queue for TOOL_RETRY s. Only after TOOL_WAKE_AFTER tooling errors on
one action of one repo and PR within TOOL_WINDOW s is swarmbot woken, once, with all of them
in one report. A run of that action that succeeds clears the count.

A push to a non-draft PR whose card is in In Progress is a handoff (tangentswarm #84): the
card goes to Auto Review and "@codex review" is posted for that head. A push to a draft PR
is left to the Stop hook: a worker often pushes a draft and goes on working.
"""
import argparse
import contextlib
from datetime import datetime
import hashlib
import hmac
import json
import os
import re
import sys
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import board, boards, config, eventdb, localcfg, tracking

HOME = Path.home()
STATE = HOME / '.local' / 'state' / 'swarm-flow'
LOG = Path(os.environ.get('SWARM_WEBHOOK_LOG', str(STATE / 'webhook.log')))
INBOX = Path(os.environ.get('SWARM_WEBHOOK_INBOX', str(STATE / 'webhook-inbox')))
SEEN = Path(os.environ.get('SWARM_WEBHOOK_SEEN', str(STATE / 'webhook-seen.json')))
SECRET_FILES = ([Path(p) for p in os.environ['SWARM_WEBHOOK_SECRETS'].split(':') if p]
                if os.environ.get('SWARM_WEBHOOK_SECRETS') else config.files('webhook', 'secret_files'))
WAKE_URL_FILE = Path(os.environ.get('SWARM_WAKE_URL_FILE', str(HOME / '.config' / 'tangentswarm' / 'swarmbot-wake-url')))
WAKE_KEY_FILE = Path(os.environ.get('SWARM_WAKE_KEY_FILE', str(HOME / '.config' / 'tangentswarm' / 'swarmbot-wake-key')))
PORT = int(os.environ.get('SWARM_WEBHOOK_PORT', '8772'))
REPO = localcfg.MAIN_REPO
MICHAL = localcfg.HUMAN_LOGIN  # the maintainer's login, in lower case
CODEX = 'chatgpt-codex-connector'
WAKE_EVERY = 60          # s between two wakes
WAKE_DEDUPE = 1800       # s: the same exception key wakes once
WAKE_PENDING_MAX = 50    # exceptions kept for the next wake
CI_RERUN_MAX = int(os.environ.get('SWARM_CI_RERUN_MAX', '3'))  # tangentswarm #429: a cancelled run's last rerun attempt
CI_RERUN_KEEP = 7 * 86400  # s a rerun key is kept
TOOL_RETRY = int(os.environ.get('SWARM_WEBHOOK_TOOL_RETRY', '120'))         # s before the replay
TOOL_WAKE_AFTER = int(os.environ.get('SWARM_WEBHOOK_TOOL_WAKE_AFTER', '3'))  # tooling errors per wake
TOOL_WINDOW = int(os.environ.get('SWARM_WEBHOOK_TOOL_WINDOW', '3600'))       # s they are counted in
# tangentswarm #502: s a new issue's card with no Status waits before the move to Triage. Adding
# a card and setting its Status are two GitHub calls: the filer's Status must land first.
NEW_ISSUE_GRACE = float(os.environ.get('SWARM_NEW_ISSUE_GRACE', '15'))
MAX_BODY = 2 * 1024 * 1024
PROTECTED_BRANCHES = board.PLATFORM_PROTECTED  # tangentswarm #563: the platform list (used for REPO only)
# Logged in the event DB only: one row each, no action, never queued (Michal 1:55 PM ET).
LOG_ONLY = ('push', 'commit_comment', 'discussion', 'discussion_comment', 'pull_request_review_thread',
            'pull_request_review_comment')
# The event types classify() has rules for (a skip is a rule). Any other type is log-only too:
# a 2xx answer and one row, never an error (Michal 1:58 PM ET).
RUN_FIELDS = ('id', 'run_attempt', 'name', 'path', 'workflow_id', 'head_branch', 'head_sha', 'status', 'conclusion',
              'created_at', 'html_url')  # tangentswarm #322: the run fields the shared run check reads
HANDLED = ('ping', 'projects_v2_item', 'issue_comment', 'pull_request_review', 'check_suite', 'workflow_run',
           'pull_request', 'issues', 'check_run', 'status', 'workflow_job', 'create', 'delete')


def log_only(event):
    return event in LOG_ONLY or event not in HANDLED
OUR_MARKS = ('<!-- swarm-needs-input -->', '<!-- swarm-one-active', '### MinBot', 'MinBot pass', 'MinBot check',
             '<!-- swarm-brief', 'Coordinator: #', '<!-- swarm-codex-carry', '<!-- swarm-blocked-label -->',
             '<!-- swarm-blocked-lifted -->')

# First-line markers of a worker's status comment (tangentswarm #76; local_step.py reads the same words).
WORKER_STATUS = ('MERGE-READY', 'NEEDS-INPUT', 'BLOCKED', 'STEP-DONE')

ROOT_CAUSE = ("ROOT-CAUSE RULE: fix the root cause, list the neighbor cases, add tests, and say which "
              "ones they cover. Fix and push; do not touch the Codex threads and do not post on GitHub. "
              "If a finding is already fixed and you change nothing, still call report_status(state='done') "
              "(or handoff of the tangentswarm MCP server).")
# tangentswarm #99: a Project 6 worker replies on and resolves its Codex threads and asks for
# the next review itself (its brief says so), so its relay keeps those steps.
ROOT_CAUSE_P6 = ("ROOT-CAUSE RULE: fix the root cause, list the neighbor cases, add tests, and say which "
                 "ones they cover. Fix and push, then follow your brief for the Codex threads and the next review. "
                 "If a finding is already fixed and you change nothing, still report done (the handoff tool).")
# tangentswarm #179 (methodology #145, Michal 2026-11-30 11:22 AM ET): once Codex has passed
# a PR, a later feature request goes into a new PR, not the passed one. The coordinator files
# the issue; fixes for review findings still go on the same PR. Added to each relay of a
# human or bot comment (comment, reject, send-back) when Codex is clean on the head.
CODEX_PASSED = ("CODEX-PASSED RULE: Codex has passed this PR on {head}. If this asks for a NEW feature, do not "
                "add it to this PR and do not push for it: ask the coordinator through needs_input to file a new "
                "issue for the feature, which then gets its own PR, and leave this PR unchanged. Fixes for review "
                "findings and bugs in this PR's own change still go on this PR.")
CLOUD_NO_WAKE = ('CI failed', 'Codex findings')  # tangentswarm #1054: a relay that a cloud thread did not take
P6_NO_WAKE = ('Codex findings',)  # tangentswarm #99: on Project 6, no live worker is logged only


@dataclass
class Action:
    kind: str
    pr: int = 0
    why: str = ''
    args: dict = field(default_factory=dict)

    def as_dict(self):
        return dict(kind=self.kind, pr=self.pr, why=self.why, **self.args)


# -- signatures, log ---------------------------------------------------------------------

def secrets(files=None):
    out = []
    for f in files or SECRET_FILES:
        try:
            s = Path(f).read_text().strip()
        except OSError:
            continue
        if s:
            out.append(s)
    return out


def signed(raw, header, keys):
    """True when X-Hub-Signature-256 matches any secret."""
    if not header or not header.startswith('sha256='):
        return False
    return any(hmac.compare_digest('sha256=' + hmac.new(k.encode(), raw, hashlib.sha256).hexdigest(), header)
               for k in keys)


def log(**rec):
    rec = dict(ts=time.strftime('%Y-%m-%dT%H:%M:%S'), **rec)
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG, 'a') as f:
            f.write(json.dumps(rec, default=str) + '\n')
    except OSError:
        pass


# -- the rules (pure) --------------------------------------------------------------------

def login(obj):
    return ((obj or {}).get('login') or '').lower()


def is_codex(user=None, body=''):
    return 'codex' in login(user) or "Didn't find any major issues" in (body or '') or \
        'codex-review-state' in (body or '')


def is_bot_self(user):
    return 'minbot' in login(user)


# tangentswarm #210: authors whose PR comments are not a send-back reason (Codex reviews go
# through their own relay, CI bots say nothing a worker must act on). Compared with
# bare_login: REST gives an app as "github-actions[bot]", GraphQL as "github-actions"
# (Codex on PR #233).
NOT_REVIEWERS = {'chatgpt-codex-connector', 'github-actions', 'codecov'}


# tangentswarm #249: minbot relays Michal's words on GitHub as itself ("Michal (2026-12-05
# 1:13 PM ET): ...", "Michal chose option 1 ..."): the first line starts with his name.
MINBOT_RELAY_RE = re.compile(rf'^[\W_]*{localcfg.HUMAN_RE}\b', re.I)
# The relay wrapper in front of his own words: "Michal (2026-12-05 1:13 PM ET): ", "**Michal:** ",
# "Michal said: ". answer_hash drops it, so a relayed copy and his own copy have one hash.
RELAY_WRAPPER_RE = re.compile(rf'^[\W_]*{localcfg.HUMAN_RE}\b[*_\s]*(?:\([^)\n]*\))?[*_\s]*'
                              r'(?:(?:said|wrote|answered|chose)\b)?[*_\s]*:[*_\s]*', re.I)
# The minbot GitHub App: REST and webhooks give "tangentcode-minbot[bot]" (no user login can
# have brackets); GraphQL gives the bare login, so there the author type must be Bot too
# (Codex on PR #303: a user whose login only contains "minbot" is not minbot).
MINBOT_APP = localcfg.MINBOT_LOGIN


def is_minbot_app(user):
    """True only for the minbot App itself (tangentswarm #249), never for a look-alike login."""
    name = login(user)
    return name == MINBOT_APP + '[bot]' or (name == MINBOT_APP and (user or {}).get('__typename') == 'Bot')


def minbot_relay(user, body):
    """True when a minbot comment relays Michal's words (tangentswarm #249)."""
    first = next((l.strip() for l in (body or '').splitlines() if l.strip()), '')
    return is_minbot_app(user) and not ours(body) and bool(MINBOT_RELAY_RE.match(first))


def michal_said(c):
    """True for a comment (GraphQL author) that Michal wrote, or that minbot posted to relay
    his words (tangentswarm #249)."""
    user = c.get('author') or c.get('user')
    return (login(user) == MICHAL or minbot_relay(user, c.get('body'))) and not ours(c.get('body'))


# tangentswarm #450: the first line of an owner bot's answer: "Answer from minbot: A. ...",
# "**Answer:** ...". Its other comments (a status note, "#713 is merged to main") are no answer.
# tangentswarm #521: the bot may name itself in front of the word: "Board-owner answer: option 2."
# (platform #919), "MinBot's answer: A.", "The board owner bot's answer: B.".
OWNER_BOT_ANSWER_RE = re.compile(
    r"^[\W_]*(?:(?:the|my|our|board|owner|bot|minbot|"
    + re.escape(localcfg.text('default_owner_bot', 'name', default='bot')) + r")(?:['\u2019]s)?[\W_]+){0,5}answer\b", re.I)


def is_owner_bot(user, repo):
    """True when user (GraphQL author or REST user) is the owner bot of repo's board
    (alerts.owner_bot_logins: minbot on the platform board, MethBot on Project 6, a configured
    login elsewhere). An app-only login counts only with the author type Bot or the REST
    "[bot]" suffix, so a look-alike user login is not the bot."""
    from . import alerts
    want = alerts.owner_bot_logins(repo)
    name = bare_login(user)
    if name not in want:
        return False
    return not want[name] or login(user).endswith('[bot]') or (user or {}).get('__typename') == 'Bot'


def owner_bot_said(c, repo):
    """tangentswarm #450: True for a comment (GraphQL author or REST user) that the owner bot
    of repo's board (is_owner_bot) posted as its own answer: its first non-blank line starts
    with "Answer", or with the bot's name for itself and then "answer" (OWNER_BOT_ANSWER_RE).
    Never the swarm's own text, a worker status line or a Needs Input question: the minbot app
    is also the swarm's identity, so the swarm marker (ours), not the author, tells the
    swarm's own post from the owner bot's answer (tangentswarm #521)."""
    from .stophook import QUESTION_MARK
    user, body = c.get('author') or c.get('user'), c.get('body') or ''
    if not is_owner_bot(user, repo):
        return False
    first = next((l.strip() for l in body.splitlines() if l.strip()), '')
    return (bool(OWNER_BOT_ANSWER_RE.match(first)) and not ours(body) and not worker_status(body)
            and QUESTION_MARK not in body)


def answer_said(c, repo):
    """tangentswarm #450: an answer to a Needs Input question: Michal's own words (michal_said,
    with minbot's relay of them) or the board owner bot's answer (owner_bot_said)."""
    return michal_said(c) or owner_bot_said(c, repo)


# tangentswarm #832: the last line of a reply that the status page posted for Michal
# (web/server/needs_input_reply.py). It is not a swarm marker: ours() must not match it.
STATUS_REPLY_RE = re.compile(r'\s*<!-- status-reply id=[0-9A-Za-z-]+ -->\s*$')


def said_text(body):
    """body without the marker of a status page reply."""
    return STATUS_REPLY_RE.sub('', body or '')


def p6_status_reply(repo, c, n):
    """tangentswarm #832: the relay of Michal's reply from the status page on a PR of a repo with
    no worker relay (no_relay_skip: a plain comment is only logged there). The page posts it only
    while the card is in Needs Input, and do_relay reads the column again. None for any other
    comment, author or repo (platform relays every comment of his)."""
    if repo == REPO or not board.is_flow_repo(repo) or not STATUS_REPLY_RE.search(c.get('body') or '') \
            or not michal_said(c) or worker_status(c.get('body')):
        return None
    return [Action('relay', n, f"{localcfg.HUMAN}'s status page reply on {repo}#{n}",
                   dict(author=MICHAL, body=said_text(c.get('body'))[:2000], url=c.get('html_url'),
                        created=c.get('created_at'), status_reply=True))]


def answer_text(body):
    """The words of an answer: no relay wrapper, no markdown emphasis, one case, one space."""
    b = RELAY_WRAPPER_RE.sub('', said_text(body).strip(), count=1)
    return ' '.join(re.sub(r'[*_`]', '', b).lower().split())


def answer_hash(body):
    """The same answer text posted on the issue and on the PR has one hash (tangentswarm #249),
    also when one copy is minbot's relay of it (Codex on PR #303)."""
    return hashlib.sha256(answer_text(body).encode()).hexdigest()[:16]


def bare_login(obj):
    """login() without the "[bot]" suffix that REST adds to an app's login."""
    name = login(obj)
    return name[:-len('[bot]')] if name.endswith('[bot]') else name


def comment_relayed(repo, c):
    """True when the issue_comment rule (classify) relays comment c of repo itself: then a
    send-back must not relay it again. A board owner bot's comment and Michal's comment on a
    Project 6 repo are not relayed there. An app is a bot by its GraphQL type (Bot) or its
    REST "[bot]" suffix: GraphQL gives the bare login (Codex on PR #233: methbot)."""
    user, body = c.get('author') or c.get('user'), c.get('body') or ''
    if is_codex(user, body) or ours(body):
        return True  # never a send-back reason
    app = (user or {}).get('__typename') == 'Bot' or login(user).endswith('[bot]')
    return not (is_bot_self(user) or app or no_relay_skip(repo, user, body, 0))


SENDBACK_Q = """query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){
  pullRequest(number:$n){headRefOid commits(last:1){nodes{commit{committedDate}}}
  comments(last:40){nodes{author{__typename login} body createdAt}}
  reviews(last:20){nodes{author{__typename login} body state submittedAt commit{oid}}}}}}"""
# tangentswarm #844: the moves of the PR's card, oldest first
MOVES_Q = """query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){
  pullRequest(number:$n){timelineItems(last:50,itemTypes:[PROJECT_V2_ITEM_STATUS_CHANGED_EVENT]){nodes{
    ...on ProjectV2ItemStatusChangedEvent{createdAt actor{login} previousStatus status project{id}}}}}}}"""


SWARM_MARK = '<!-- swarm-'  # tangentswarm #651: every marker the swarm puts in its own comments

# tangentswarm #1024 (platform #1415): a bot that writes a note by hand with Michal's login
# ends it with NOTE_MARK. NOTE_RULE tells it so, in each text that puts a bot to work.
NOTE_MARK = '<!-- swarm-note -->'
NOTE_RULE = (f"End each status note that you post on GitHub with the line `{NOTE_MARK}`, so the swarm does not "
             f"take it for {localcfg.HUMAN}'s words. Do not put that line on a `MERGE-READY` or `@codex review` "
             "comment, on an answer to a question, or on a decision that you relay.")
# The first words of the swarm notes that were posted as tangentstorm before they had a marker
NOTE_OPENINGS = ('Held first start: ', 'Closed by the column sweep (tangentswarm #265)',
                 'The hourly sweep moved this plan from Active to Backlog')


def old_note(body):
    """True for a swarm note from before it had a marker (NOTE_OPENINGS, tangentswarm #1024)."""
    b = body or ''
    return SWARM_MARK not in b and b.lstrip().startswith(NOTE_OPENINGS)


def ours(body):
    """A comment the swarm itself posted (as tangentstorm through gh): never relayed back,
    never a Michal comment. tangentswarm #651: any `<!-- swarm-...` marker counts (the
    swarm-covered comment had no entry in OUR_MARKS and woke a false TRIAGE handoff).
    tangentswarm #1024: so does an old note without a marker (NOTE_OPENINGS)."""
    from .readysweep import is_note  # tangentswarm #441: the Ready sweep's card note
    b = body or ''
    return (b.strip().lower() == '@codex review' or SWARM_MARK in b or any(m in b for m in OUR_MARKS)
            or is_note(b) or old_note(b))


def worker_status(body):
    """The worker status marker that starts the first non-blank line of body, or None."""
    first = next((l.strip() for l in (body or '').splitlines() if l.strip()), '')
    first = first.lstrip('*_`#> ')
    return next((m for m in WORKER_STATUS if first.upper().startswith(m)), None)


# tangentswarm #844 (platform PR #1159): the words that ask for revisions of a PR.
REVISION_RE = re.compile(
    r"\b(?:(?:revisions?|changes?|rework)\s+(?:(?:is|are|was|were)\s+)?(?:requested|required|needed)"
    r"|(?<!\bthe )(?<!\ball )(?<!\bhis )(?<!\byour )request(?:s|ed|ing)?\s+(?:(?:some|a few|these|the following|more)\s+)?(?:revisions?|changes)"
    r"|please\s+(?:revise|rework|redo)"
    r"|needs?\s+(?:(?:some|a few|more)\s+)?(?:revisions?|changes|rework|work)"
    r"|send(?:ing)?\s+(?:it|this|(?:the|this)\s+pr)\s+back"
    r"|not\s+(?:yet\s+)?approved)\b", re.I)
PR_NOT_APPROVED_RE = re.compile(r"\bthis (?:pr|pull request) is not (?:yet )?approved\b", re.I)
# The clause a match is in starts after one of these. Each guard below reads only the words
# that belong to the match, never the rest of the line (Codex on PR #852).
CLAUSE_RE = re.compile(r"[.,;:!?()\u2013\u2014]|\s-+\s|\b(?:and|but|so|because|until)\b", re.I)
# No request: the words right before the match deny it or make it a condition ...
REVISION_NOT_RE = re.compile(r"(?:\b(?:no|not|never|without|zero|nothing|if|unless|whether|any)|n['\u2019]t)"
                             r"(?:\s+[\w'\u2019]+){0,3}\s*$", re.I)
# ... or say that the revisions are done ("addressed the changes requested") ...
REVISION_DID_RE = re.compile(r"\b(?:addressed|made|did|done|applied|fixed|pushed|implemented)\s+"
                             r"(?:(?:all|the|of|these|those|his|your|" + localcfg.HUMAN_RE + r"['\u2019]s)\s+)*$", re.I)
# ... or the words right after it do ("... are in 2941967d", but not "... in section 3")
REVISION_DONE_RE = re.compile(
    r"\s*(?:by\s+\w+\s*)?(?:"
    r"(?:(?:is|are|were|was|have been|has been)\s+)?(?:now\s+|all\s+)?(?:done|made|applied|addressed|fixed|pushed|complete)\b"
    r"|(?:is|are|were|was)\s+(?:now\s+|all\s+)?in\s*(?:$|[.,;!]|(?:commit\s+)?[0-9a-f]{7,40}\b)"
    r"|\s*[:-]\s*(?:all\s+)?(?:done|made|applied|addressed|fixed|pushed|complete)\s*(?:$|[.,;!]|in\b)"
    r"|by\s+codex\b)", re.I)
# A question whether revisions are needed: the match ends in "?", or its clause starts as one
QUESTION_RE = re.compile(r"\s*(?:are|is|was|were|do|does|did|should|what|which|why|who|when|how)\b", re.I)


def _asks(line, m):
    """True when the match m in line asks for revisions: not denied, not done, no question."""
    before, after = CLAUSE_RE.split(line[:m.start()])[-1], line[m.end():]
    question = QUESTION_RE.match(before) or re.match(r'\s*\?', after)
    return not (question or REVISION_NOT_RE.search(before) or REVISION_DID_RE.search(before)
                or REVISION_DONE_RE.match(after))


def revision_request(body):
    """tangentswarm #844: True when the text asks for revisions of the PR: its first line says so
    (REVISION_RE), or any line says "this PR is not approved". Quoted lines do not count. Only
    clear words count: a worker comments with Michal's login too, and a plain comment on a Human
    Review PR ("yes, these changes are fine") must leave the card there."""
    if ours(body) or worker_status(body):
        return False
    lines = [re.sub(r'[*_`]', '', l).strip() for l in (body or '').splitlines()]
    lines = [l for l in lines if l and not l.startswith('>')]
    return any(_asks(l, m) for l in lines for m in PR_NOT_APPROVED_RE.finditer(l)) or \
        any(_asks(l, m) for l in lines[:1] for m in REVISION_RE.finditer(l))


def revision_said(c, repo):
    """tangentswarm #844: True when comment or review c (GraphQL author or REST user) asks for
    revisions as Michal or for him: his own words, minbot's relay of them, or the text of the
    owner bot of repo's board. A review with the state "changes requested" asks by itself."""
    user, body = c.get('author') or c.get('user'), c.get('body')
    if ours(body) or not (login(user) == MICHAL or is_minbot_app(user) or is_owner_bot(user, repo)):
        return False
    return (c.get('state') or '').upper() == 'CHANGES_REQUESTED' or revision_request(body)


def revision_action(repo, c, n):
    """tangentswarm #844: the relay of a revision request (revision_said) that no other rule
    relays (a Project 6 repo, an owner bot comment or review). in_review: it acts only while the
    card is in Human Review. None for any other comment or review."""
    if not (repo == REPO or board.is_flow_repo(repo)) or not revision_said(c, repo):
        return None
    who = bare_login(c.get('user'))
    return [Action('relay', n, f"{who} requests revisions on {repo}#{n}",
                   dict(author=who, body=(c.get('body') or '')[:2000], url=c.get('html_url'),
                        created=c.get('created_at') or c.get('submitted_at'), commit=c.get('commit_id'),
                        revision=True, in_review=True))]


def no_relay_skip(repo, user, body, n):
    """tangentswarm #76: on a repo with no worker relay (Project 6: tangentswarm, methodology),
    a tangentstorm comment or review is logged only. It never relays and never wakes swarmbot:
    the swarm MCP report is the done and needs-input signal there, and MethBot reads the repo.
    None on platform, or for another author."""
    if repo == REPO or login(user) != MICHAL:
        return None
    m = worker_status(body)
    why = f'worker status comment ({m})' if m else f"{localcfg.HUMAN}'s comment on a repo of a board without staging: its owner bot reads it"
    return [Action('log-only', n, why)]


def flow_answer(repo, c, n, is_pr, ask=None):
    """tangentswarm #1033: the action of a comment or review that may answer a Needs Input question
    on a board without staging whose flow the swarm runs: Michal's own words, minbot's relay of
    them, or an answer that the board's owner bot posted with his login (MethBot, cornerbot).
    michal_said tells them from a swarm note, a question and the swarm's own comment (the
    `<!-- swarm-` markers, #1024). answer: it acts only while the card is in Needs Input, which
    the executor reads; in any other column it is only logged, as before. ask: the action of
    revision_action for the same text, which keeps its own rule for Human Review. None for any
    other text, for platform, and for a manager board (its cards never start a worker, #1022)."""
    body = c.get('body') or ''
    if repo == REPO or not board.is_flow_repo(repo) or not body.strip() or not michal_said(c) or worker_status(body):
        return None
    if ask:
        ask[0].args.update(answer=True)
        return ask
    args = dict(author=MICHAL, body=said_text(body)[:2000], url=c.get('html_url'), answer=True,
                created=c.get('created_at') or c.get('submitted_at'))
    if STATUS_REPLY_RE.search(body):
        args['status_reply'] = True
    return [Action('relay' if is_pr else 'issue_comment', n,
                   f"{localcfg.HUMAN}'s comment on {repo}#{n}: an answer when its card is in {board.NEEDS_INPUT}", args)]


def p6_merge_ready(repo, user, body, n):
    """tangentswarm #89: the worker's `MERGE-READY <full sha>` comment on a Project 6 PR (the
    fallback of its done report): verify and merge at that sha, with no AI (p6merge). None for
    any other comment, repo or author."""
    from . import p6merge
    # tangentswarm #220: only a board that runs the swarm flow; a manager board's bot merges
    if not board.is_flow_repo(repo) or login(user) != MICHAL:
        return None
    sha = p6merge.merge_ready_sha(body)
    if not sha:
        return None
    return [Action('p6merge', n, f"MERGE-READY {sha[:8]} on {repo}#{n}", dict(head=sha))]


CODE_REVIEW_STATUS_RE = re.compile(r'"code_review"\s*:\s*\{[^{}]*?"status"\s*:\s*"(\w+)"', re.I)
STATUS_RE = re.compile(r'"status"\s*:\s*"running"', re.I)


def codex_failed(body):
    """True for a Codex review-state summary whose code_review status is "failed" ("We couldn't
    complete this review", tangentswarm #490). do_codex reads the PR again and checks the head."""
    from . import codexsummary
    st = codexsummary.state(body)
    return bool(st) and st.get('status') == codexsummary.FAILED


def codex_running(body):
    """True for Codex's in-progress status comment (not a result). The state JSON has no
    spaces ("status":"running"), so a check for the spaced form never matched. The
    code_review status wins when it is there (a running security review is not one)."""
    b = (body or '').replace("'", '"')
    if 'codex-review-state' in b:
        m = CODE_REVIEW_STATUS_RE.search(b)
        return m.group(1).lower() == 'running' if m else bool(STATUS_RE.search(b))
    return 'Code Review' in b and '**Running**' in b


def classify(event, p, poke=True):
    """[Action] for one delivery (pure: no I/O). An empty list is "skip"; the first action's
    why says why when it is a skip. Every action carries the delivery's repository
    (tangentswarm #45: platform on Project 4, tangentswarm and methodology on Project 6).
    The one side effect is the sanity poke of a board event; poke=False leaves it out (the
    Meth Lab replay of recorded deliveries, tangentswarm #115)."""
    if poke and event == 'projects_v2_item':
        from . import sanity
        sanity.poke()  # a board change: the watchdog runs the sanity check (tangentswarm #43)
    acts = _classify(event, p)
    ln = blocked_link_action(event, p)
    if ln is not None:
        acts = [a for a in acts if a.kind != 'skip'] + [ln]
    repo = ((p.get('repository') or {}).get('full_name') or '')
    if poke and closes_item(event, p) and board.for_repo(repo) is not None:
        from . import blocked
        # tangentswarm #245/#431: it may be a blocker: swarm-promoted rechecks what it blocks at once
        n = (p.get('pull_request') or p.get('issue') or {}).get('number')
        blocked.poke(f"{repo}#{int(n)}" if n is not None else None)
    if repo:
        for a in acts:
            a.args.setdefault('repo', repo)
    return acts


def unblocked_by_hand(action, p):
    """tangentswarm #465: an `unlabeled` event of the `blocked` label (a person lifted the hold)."""
    return action == 'unlabeled' and ((p.get('label') or {}).get('name') or '').strip().lower() == BLOCKED_LABEL


def unblocked_action(n, item, what):
    return Action('unblocked', n, f"{what} #{n}: the {BLOCKED_LABEL} label was removed",
                  dict(stamp=item.get('updated_at') or ''))


def blocked_label_action(action, p, n, what):
    """tangentswarm #898: the 'backlog_hold' Action of a `labeled` event of the `blocked` label, by
    anyone, or None. A blocked item in Backlog goes to Blocked."""
    if action != 'labeled' or ((p.get('label') or {}).get('name') or '').strip().lower() != BLOCKED_LABEL:
        return None
    return Action('backlog_hold', n, f"{what} #{n} got the {BLOCKED_LABEL} label")


def blocked_link_action(event, p):
    """tangentswarm #1039: the 'blocked_link' Action of an event that can complete a hold made by
    hand, or None: the `blocked` label is added, or a comment with a `Blocked by:` line is posted
    or edited. By anyone, the swarm and its bots too. The payload's labels are not read: the
    other half can be newer than the payload, and the action reads the item fresh."""
    from . import blocked
    if board.for_repo((p.get('repository') or {}).get('full_name') or '') is None:
        return None
    action = p.get('action')
    if event in ('issues', 'pull_request'):
        n = (p.get('pull_request' if event == 'pull_request' else 'issue') or {}).get('number')
        if n and blocked_label_action(action, p, n, ''):
            return Action('blocked_link', n, f"#{n} got the {BLOCKED_LABEL} label: its native link")
    if event == 'issue_comment' and action in ('created', 'edited'):
        n, body = (p.get('issue') or {}).get('number'), (p.get('comment') or {}).get('body') or ''
        if n and blocked.blockers_in(body) and blocked.LIFT_MARK not in body:
            return Action('blocked_link', n, f"a \"Blocked by:\" comment on #{n}: its native link")
    return None


def closes_item(event, p):
    """True for the close or merge of an issue or PR: it may be the blocker of a `blocked`
    item (tangentswarm #245)."""
    return event in ('pull_request', 'issues') and p.get('action') == 'closed'


def _classify(event, p):
    repo = ((p.get('repository') or {}).get('full_name') or '')
    action = p.get('action') or ''
    sender = p.get('sender') or {}
    if event == 'ping':
        return [Action('skip', why='ping')]
    if event == 'projects_v2_item':
        return project_move(p)
    if board.for_repo(repo) is None:
        if event == 'pull_request' and action == 'closed':  # tangentswarm #689: an explicit opt-in
            from . import repodeploy
            dep = repodeploy.action(repo, p.get('pull_request') or {})
            if dep:
                return dep
        return [Action('skip', why=f'not a swarm repo ({repo or "no repo"})')]
    if log_only(event):
        return [Action('log-only', why=f'{event}: logged only')]
    if event in ('check_run', 'status', 'workflow_job', 'create', 'delete'):
        return [Action('skip', why=f'{event}: not handled (STEP 0)')]

    if event == 'issue_comment':
        c, issue = p.get('comment') or {}, p.get('issue') or {}
        n, body, is_pr = issue.get('number'), c.get('body') or '', 'pull_request' in issue
        if action == 'edited' and is_pr and 'codex' in login(c.get('user')) and codex_failed(body):
            # tangentswarm #490: Codex tells a failed review by editing its summary comment
            return [Action('codex', n, 'Codex summary edited: the review failed')]
        if action != 'created':
            return [Action('skip', why=f'issue_comment {action}')]
        if is_codex(c.get('user'), body):
            if not is_pr:
                return [Action('skip', why='Codex comment on an issue')]
            if codex_running(body):
                return [Action('skip', pr=n, why='Codex review is running')]
            return [Action('codex', n, 'Codex comment (summary or receipt)')]
        merge = p6_merge_ready(repo, c.get('user'), body, n) if is_pr else None
        if merge:
            return merge
        reply = p6_status_reply(repo, c, n) if is_pr else None
        if reply:
            return reply
        ask = revision_action(repo, c, n) if is_pr else None  # tangentswarm #844
        rev = dict(revision=True) if ask else {}
        if minbot_relay(c.get('user'), body):  # tangentswarm #249: Michal's words, posted by minbot
            skip = no_relay_skip(repo, {'login': MICHAL}, body, n)
            if skip:
                return flow_answer(repo, c, n, is_pr, ask) or ask or skip
            args = dict(author=MICHAL, body=body[:2000], url=c.get('html_url'), via=login(c.get('user')),
                        created=c.get('created_at'), **rev)
            return [Action('relay' if is_pr else 'issue_comment', n,
                           f"minbot relays {localcfg.HUMAN}'s words on {'PR' if is_pr else 'issue'} #{n}", args)]
        if owner_bot_said(c, repo):  # tangentswarm #450: the board owner bot's own answer
            who = bare_login(c.get('user'))
            args = dict(author=who, body=body[:2000], url=c.get('html_url'), owner_bot=True,
                        created=c.get('created_at'), **rev)
            return [Action('relay' if is_pr else 'issue_comment', n,
                           f"owner bot {who} comments on {'PR' if is_pr else 'issue'} #{n}", args)]
        if ours(body):
            return [Action('skip', pr=n, why='the swarm\'s own comment')]
        if is_owner_bot(c.get('user'), repo):
            # tangentswarm #521: no swarm marker, so it is the owner bot's comment, not the
            # swarm's; with no answer line (owner_bot_said above) it answers no question
            return ask or [Action('skip', pr=n, why=f"owner bot {bare_login(c.get('user'))} comment with no "
                                                    'answer line (its first line does not say "answer")')]
        if is_bot_self(c.get('user')):
            return ask or [Action('skip', pr=n, why='the swarm\'s own comment')]
        if login(c.get('user')).endswith('[bot]'):
            return [Action('skip', pr=n, why=f"bot comment by {login(c.get('user'))}")]
        skip = no_relay_skip(repo, c.get('user'), body, n)
        if skip:  # tangentswarm #1033: an answer to a Needs Input question is relayed there too
            return flow_answer(repo, c, n, is_pr, ask) or ask or skip
        if is_pr:
            return [Action('relay', n, f"comment by {login(c.get('user'))} on PR #{n}",
                           dict(author=login(c.get('user')), body=body[:2000], url=c.get('html_url'),
                                created=c.get('created_at'), **rev))]
        return [Action('issue_comment', n, f"comment by {login(c.get('user'))} on issue #{n}",
                       dict(author=login(c.get('user')), body=body[:2000], url=c.get('html_url'),
                            created=c.get('created_at')))]

    if event == 'pull_request_review':
        r, pr = p.get('review') or {}, p.get('pull_request') or {}
        n = pr.get('number')
        if action != 'submitted':
            return [Action('skip', pr=n, why=f'review {action}')]
        if is_codex(r.get('user'), r.get('body')):
            return [Action('codex', n, f"Codex review on {(r.get('commit_id') or '')[:8]}",
                           dict(commit=r.get('commit_id')))]
        ask = None if pr.get('draft') else revision_action(repo, r, n)  # tangentswarm #844
        if is_bot_self(r.get('user')):
            return ask or [Action('skip', pr=n, why='MinBot review')]
        if pr.get('draft'):
            return [Action('skip', pr=n, why='review on a draft PR')]
        skip = no_relay_skip(repo, r.get('user'), r.get('body'), n)
        if skip:
            return flow_answer(repo, r, n, True, ask) or ask or skip
        if ask and not ((r.get('body') or '').strip() and login(r.get('user')) == MICHAL):
            return ask  # no text to relay in another column, or the owner bot's review
        if (r.get('body') or '').strip():
            return [Action('relay', n, f"review by {login(r.get('user'))}",
                           dict(author=login(r.get('user')), body=(r.get('body') or '')[:2000], url=r.get('html_url'),
                                **(dict(created=r.get('submitted_at'), commit=r.get('commit_id'), revision=True)
                                   if ask else {})))]
        return [Action('skip', pr=n, why='review with no body (inline comments come with it)')]

    if event in ('check_suite', 'workflow_run'):
        o = p.get(event) or {}
        prs = [x.get('number') for x in o.get('pull_requests') or [] if x.get('number')]
        vn = re.fullmatch(r'(.+)-v\d+', o.get('head_branch') or '')
        if action == 'completed' and not prs and vn:  # tangentswarm #149: a pre-merge tip's tests
            return [Action('tip_ci', 0, f"{event} {o.get('conclusion')} on {o.get('head_branch')} "
                                        f"{(o.get('head_sha') or '')[:8]}",
                           dict(branch=o.get('head_branch'), base=vn.group(1), sha=o.get('head_sha'),
                                conclusion=o.get('conclusion')))]
        if (event == 'workflow_run' and action == 'completed' and not prs and o.get('id')
                and board.is_flow_repo(repo)):
            # tangentswarm #322: a run with no PR on a swarm-flow repo (a deploy on main, a
            # schedule) goes through the shared run check: alerted once, resolved by a success
            return [Action('run_alert', 0, f"workflow_run {o.get('conclusion')} on {o.get('head_branch')} "
                                           f"{(o.get('head_sha') or '')[:8]} (run {o.get('id')})",
                           dict(run={k: o.get(k) for k in RUN_FIELDS}))]
        if action != 'completed' or not prs:
            return [Action('skip', why=f'{event} {action} (no open PR, or not completed)')]
        return [Action('ci', n, f"{event} {o.get('conclusion')} on {(o.get('head_sha') or '')[:8]}",
                       dict(sha=o.get('head_sha'), conclusion=o.get('conclusion'))) for n in prs]

    if event == 'pull_request':
        pr = p.get('pull_request') or {}
        n, base = pr.get('number'), (pr.get('base') or {}).get('ref')
        b = board.for_repo(repo)
        main = b.base_for(repo) if b else 'main'  # tangentswarm #220: the board's base branch
        if unblocked_by_hand(action, p):
            return [unblocked_action(n, pr, 'PR')]
        held = blocked_label_action(action, p, n, 'PR')
        if held:
            return [held]
        if action in ('labeled', 'unlabeled', 'assigned', 'unassigned', 'review_requested',
                      'review_request_removed', 'milestoned', 'demilestoned', 'locked', 'unlocked'):
            return [Action('skip', pr=n, why=f'pull_request {action}')]
        if action == 'closed':
            from . import repodeploy
            dep = repodeploy.action(repo, pr)  # tangentswarm #689: the optional per-repo deploy unit
            if pr.get('merged') and base == main:
                head = pr.get('head') or {}
                # a fork's branch name says nothing about this repo's branches (Codex on PR #42);
                # tangentswarm #220: compared with this event's repo, not with platform
                own = ((head.get('repo') or {}).get('full_name') or repo) == repo
                acts = [Action('merged', n, f"#{n} merged into {main}", dict(head=head.get('sha'),
                                                                           branch=head.get('ref') if own else None))]
                from . import p6merge  # Codex on PR #90: its own action, so a failed board step cannot stop it
                flow = board.is_flow_repo(repo)  # tangentswarm #220: a board that runs the swarm flow
                if flow and p6merge.SHA_RE.match(head.get('sha') or ''):
                    acts.append(Action('p6cleanup', n, f"#{n} merged: the Project 6 cleanup", dict(head=head.get('sha'))))
                elif not flow:  # tangentswarm #118: platform merges clean up too
                    acts.append(Action('cleanup', n, f"#{n} merged: end the worker, remove the worktree",
                                       dict(head=head.get('sha'), branch=head.get('ref') if own else None)))
                from . import deploy
                if repo == deploy.REPO and p6merge.SHA_RE.match(head.get('sha') or ''):
                    merged = pr.get('merge_commit_sha') or ''  # tangentswarm #113: deploy main after a merge
                    acts.append(Action('deploy', n, f"#{n} merged: deploy tangentswarm main",
                                       dict(sha=merged if p6merge.SHA_RE.match(merged) else head.get('sha'))))
                return acts + dep
            if pr.get('merged'):
                return [Action('wake', n, f"#{n} merged into {base}, not {main}", dict(key=f'merge-base:{n}'))] + dep
            head = pr.get('head') or {}
            own = ((head.get('repo') or {}).get('full_name') or repo) == repo  # tangentswarm #220
            # tangentswarm #679: its own action, so a failed issue step cannot stop the close
            return [Action('closed', n, f"#{n} closed without a merge",
                           dict(branch=head.get('ref') if own else None)),
                    Action('closed_issue', n, f"#{n} closed without a merge: its open issues")]
        if action in ('opened', 'reopened'):
            if base not in (main, 'deploy'):
                return [Action('wake', n, f"#{n} targets {base}, not {main}", dict(key=f'base:{n}'))]
            return [Action('card', n, f"PR #{n} {action}", dict(draft=bool(pr.get('draft')), what='pr',
                                                               reopened=action == 'reopened'))]
        if pr.get('draft') and action not in ('ready_for_review',):
            return [Action('skip', pr=n, why=f'draft PR: {action}')]
        if action == 'ready_for_review':
            return [Action('handoff', n, 'ready for review', dict(head=(pr.get('head') or {}).get('sha')))]
        if action == 'synchronize':
            return [Action('handoff', n, f"new head {(pr.get('head') or {}).get('sha', '')[:8]}",
                           dict(head=(pr.get('head') or {}).get('sha'), push=True))]
        if action == 'edited':
            return [Action('edited', n, 'PR body edited (a Merging gate may pass now)')]
        return [Action('skip', pr=n, why=f'pull_request {action}')]

    if event == 'issues':
        i = p.get('issue') or {}
        if action == 'opened':
            return [Action('card', i.get('number'), f"issue #{i.get('number')} opened", dict(what='issue'))]
        if action == 'closed':
            reason = i.get('state_reason') or 'completed'
            return [Action('issue_closed', i.get('number'), f"issue #{i.get('number')} closed ({reason})",
                           dict(reason=reason))]
        if unblocked_by_hand(action, p):
            return [unblocked_action(i.get('number'), i, 'issue')]
        held = blocked_label_action(action, p, i.get('number'), 'issue')
        if held:
            return [held]
        name = ((p.get('label') or {}).get('name') or '').strip()
        if action == 'labeled' and (i.get('state') or 'open') == 'open' and tracking.opted_in([name]) \
                and getattr(board.for_repo(repo), 'tracking_only', False):
            # tangentswarm #1017: an issue of a tracking-only board was opted in: the pull may start it
            return [Action('fill', i.get('number'), f"issue #{i.get('number')} got the {name} label",
                           dict(on_board=True))]
        if action == 'labeled' and board.is_fast_track([name]) and (i.get('state') or 'open') == 'open':
            # tangentswarm #495: a fast-track label changes what the fill starts next
            return [Action('fill', i.get('number'), f"issue #{i.get('number')} got the {name} label",
                           dict(on_board=True))]
        return [Action('skip', pr=i.get('number'), why=f'issues {action}')]

    return [Action('skip', why=f'{event} {action}: no rule for this action')]


def tip_pr(branch, base, sha, premerge, pulls):
    """tangentswarm #149: the PR a run on pre-merge tip branch (<base>-vN) at sha belongs
    to, or None. A pre-merge record ({PR: {vbranch, tip, seed}}) with this -vN branch or
    this SHA wins; else a pull in flight whose head branch is base or whose work or tip
    is sha."""
    for k, rec in (premerge or {}).items():
        if not isinstance(rec, dict) or not str(k).isdigit():
            continue
        if (branch and rec.get('vbranch') == branch) or (sha and sha in (rec.get('tip'), rec.get('seed'))):
            return int(k)
    for d in pulls or []:
        if (base and d.get('branch') == base) or (sha and sha in (d.get('tip'), d.get('work'))):
            return d.get('pr')
    return None


def project_move(p):
    """projects_v2_item: the Status moves (_with_park), and tangentswarm #266: a PR card that
    comes into In Progress, Needs Input or Blocked (board.DRAFT_COLS) by anyone's move becomes a
    draft ('draft'). A reject or an answer drafts the PR itself, so it gets no second draft."""
    acts = _with_park(p)
    d = _draft_action(p)
    if d is not None and not any(a.kind in ('reject', 'answered') for a in acts):
        acts = [a for a in acts if a.kind != 'skip'] + [d]
    i = _issue_col_action(p)
    if i is not None:
        acts = [a for a in acts if a.kind != 'skip'] + [i]
    h = _backlog_hold_action(p)
    if h is not None and not any(a.kind == 'answered' for a in acts):  # do_answered holds it itself (#432)
        acts = [a for a in acts if a.kind != 'skip'] + [h]  # before pr_col and the fill
    r = _pr_col_action(p)
    if r is not None:
        acts = [a for a in acts if a.kind != 'skip'] + [r]
    dl = _done_labels_action(p)
    if dl is not None:
        acts = [a for a in acts if a.kind != 'skip'] + [dl]
    f = _fill_action(p)
    # the staging board's 'cascade' action is the same cascade: one is enough. tangentswarm #594:
    # not when the project has a flow part too: its Backlog pull is the fill's own step (do_fill)
    dup = any(a.kind == 'cascade' and a.args.get('board') == board.DEFAULT.number for a in acts)
    if f is None or (dup and not _flow_parts(board.DEFAULT)):
        return acts
    if dup:
        f.args['pull_only'] = True
    return [a for a in acts if a.kind != 'skip'] + [f]


# tangentswarm #495: the columns the fill starts new work from (slots.backlog_issues on
# Project 4, p6merge.backlog_pull on Project 6)
START_COLS = (board.BACKLOG,)
NOT_AN_ISSUE = ('PullRequest', 'DraftIssue')  # projects_v2_item content types the fill never starts


def _flow_parts(b):
    """tangentswarm #594: the parts of b's project that are not the staging board (Project 4's
    flow part: the repos of the [project] entry that run the flow of a board without staging).
    [] for the staging board alone; [b] for any other board. A projects_v2_item delivery names
    the project, not the card's repo, so its action is made for every part that may own the
    card; the handler reads the card's repo and takes the part (Executor.pr_of)."""
    return [x for x in board.parts(b) if x is not board.DEFAULT] if b is not None else []


def _fill_action(p):
    """tangentswarm #495: the 'fill' Action of a Status change into a start column
    (START_COLS), or None. Whoever made the move: Michal, swarmbot or a board workflow. An
    issue added to the board already in Backlog is such a change too: GitHub sends its Status
    as an edit from no value. A PR card or a draft issue is never new work to start."""
    item = p.get('projects_v2_item') or {}
    ch = ((p.get('changes') or {}).get('field_value') or {})
    b = board.for_project(item.get('project_node_id'))
    if p.get('action') != 'edited' or not ch or b is None or \
            (ch.get('field_node_id') and ch.get('field_node_id') != b.status_field):
        return None
    frm = board.column({'optionId': (ch.get('from') or {}).get('id'), 'name': (ch.get('from') or {}).get('name')})
    to = board.column({'optionId': (ch.get('to') or {}).get('id'), 'name': (ch.get('to') or {}).get('name')})
    if frm == to or to not in START_COLS or item.get('content_type') in NOT_AN_ISSUE:
        return None
    return Action('fill', 0, f"card moved {frm} -> {to}: new work to start", dict(board=b.number))


def _draft_action(p):
    """The 'draft' Action of a Status move into a DRAFT_COLS column, or None."""
    item = p.get('projects_v2_item') or {}
    ch = ((p.get('changes') or {}).get('field_value') or {})
    b = board.for_project(item.get('project_node_id'))
    if p.get('action') != 'edited' or not ch or b is None or \
            (ch.get('field_node_id') and ch.get('field_node_id') != b.status_field):
        return None
    frm = board.column({'optionId': (ch.get('from') or {}).get('id'), 'name': (ch.get('from') or {}).get('name')})
    to = board.column({'optionId': (ch.get('to') or {}).get('id'), 'name': (ch.get('to') or {}).get('name')})
    node = item.get('content_node_id')
    if frm == to or not node or to not in board.DRAFT_COLS:
        return None
    return Action('draft', 0, f"card moved {frm} -> {to}: {to} holds drafts", dict(node=node, board=b.number, to=to))


def _issue_col_action(p):
    """tangentswarm #647 (platform #996): the 'issue_col' Action of a Status move of an issue
    card into a pull-request column (colsweep.PR_FLOW_COLS), by anyone, or None. MinBot answered
    a Needs Input question on the closing issue and moved the issue card to In Progress; the
    hourly column sweep found it only after the sanity grace. This action repairs it at once."""
    from . import colsweep
    item = p.get('projects_v2_item') or {}
    ch = ((p.get('changes') or {}).get('field_value') or {})
    b = board.for_project(item.get('project_node_id'))
    if p.get('action') != 'edited' or not ch or b is None or \
            (ch.get('field_node_id') and ch.get('field_node_id') != b.status_field):
        return None
    frm = board.column({'optionId': (ch.get('from') or {}).get('id'), 'name': (ch.get('from') or {}).get('name')})
    to = board.column({'optionId': (ch.get('to') or {}).get('id'), 'name': (ch.get('to') or {}).get('name')})
    node, it = item.get('content_node_id'), item.get('node_id')
    # GitHub names the content type in every projects_v2_item delivery; with no type, the move
    # is left to the hourly sweep (a PR card move costs no read here)
    if frm == to or not node or not it or to not in colsweep.PR_FLOW_COLS or item.get('content_type') != 'Issue':
        return None
    return Action('issue_col', 0, f"card moved {frm} -> {to}: an issue card in a pull-request column",
                  dict(node=node, item=it, board=b.number, to=to))


def _pr_col_action(p):
    """tangentswarm #700 (platform PR #1144, methodology #411): the 'pr_col' Action of a Status
    move of a pull request card into an issue column (colsweep.ISSUE_COLS), by anyone, or None.
    A draft PR was moved In Progress -> Active; the webhook left the move alone as a decision,
    and the sanity check reported it before the hourly column sweep moved it back. This action
    runs the sweep's rule pr-issue-col on that card at once."""
    from . import colsweep
    item = p.get('projects_v2_item') or {}
    ch = ((p.get('changes') or {}).get('field_value') or {})
    b = board.for_project(item.get('project_node_id'))
    if p.get('action') != 'edited' or not ch or b is None or \
            (ch.get('field_node_id') and ch.get('field_node_id') != b.status_field):
        return None
    frm = board.column({'optionId': (ch.get('from') or {}).get('id'), 'name': (ch.get('from') or {}).get('name')})
    to = board.column({'optionId': (ch.get('to') or {}).get('id'), 'name': (ch.get('to') or {}).get('name')})
    node, it = item.get('content_node_id'), item.get('node_id')
    # as _issue_col_action: with no content type, the move is left to the hourly sweep
    if frm == to or not node or not it or to not in colsweep.ISSUE_COLS or item.get('content_type') != 'PullRequest':
        return None
    return Action('pr_col', 0, f"card moved {frm} -> {to}: a pull request card in an issue column",
                  dict(node=node, item=it, board=b.number, to=to))


def _backlog_hold_action(p):
    """tangentswarm #898: the 'backlog_hold' Action of a card that comes into Backlog by anyone's
    move, or is added to the board there, or None. A draft issue has no labels and no links."""
    item = p.get('projects_v2_item') or {}
    ch = ((p.get('changes') or {}).get('field_value') or {})
    b = board.for_project(item.get('project_node_id'))
    if p.get('action') != 'edited' or not ch or b is None or \
            (ch.get('field_node_id') and ch.get('field_node_id') != b.status_field):
        return None
    frm = board.column({'optionId': (ch.get('from') or {}).get('id'), 'name': (ch.get('from') or {}).get('name')})
    to = board.column({'optionId': (ch.get('to') or {}).get('id'), 'name': (ch.get('to') or {}).get('name')})
    node = item.get('content_node_id')
    if frm == to or to != board.BACKLOG or not node or item.get('content_type') == 'DraftIssue' or \
            all(x.manager for x in board.parts(b)):  # a manager bot runs its own flow
        return None
    return Action('backlog_hold', 0, f"card moved {frm} -> {to}: a blocked item does not stay there",
                  dict(node=node, board=b.number))


def _done_labels_action(p):
    """tangentswarm #787: the 'done_labels' Action of a Status move into Done, by anyone (a hand
    move, the merge, a sweep), or None. The action reads the item again and removes its
    fast-track, blocked and slow-track labels only when it is done now (donelabels.drop)."""
    item = p.get('projects_v2_item') or {}
    ch = ((p.get('changes') or {}).get('field_value') or {})
    b = board.for_project(item.get('project_node_id'))
    if p.get('action') != 'edited' or not ch or b is None or \
            (ch.get('field_node_id') and ch.get('field_node_id') != b.status_field):
        return None
    frm = board.column({'optionId': (ch.get('from') or {}).get('id'), 'name': (ch.get('from') or {}).get('name')})
    to = board.column({'optionId': (ch.get('to') or {}).get('id'), 'name': (ch.get('to') or {}).get('name')})
    node = item.get('content_node_id')
    if frm == to or to != board.DONE or not node:
        return None
    return Action('done_labels', 0, f"card moved {frm} -> {to}: the Done labels end",
                  dict(node=node, board=b.number))


def _with_park(p):
    """projects_v2_item: the Status moves. tangentswarm #219 (methodology workflow.md, "Park a
    worker session"): on a Project 6 board, a card that leaves In Progress parks its worker
    session ('park'), whoever moved it, and a card that goes back to In Progress resumes it
    first ('unpark'). Project 4 keeps its own park step (slots.park_ready in the cascade)."""
    acts = _project_move(p)
    item = p.get('projects_v2_item') or {}
    ch = ((p.get('changes') or {}).get('field_value') or {})
    b = board.for_project(item.get('project_node_id'))
    if p.get('action') != 'edited' or not ch or b is None or not _flow_parts(b) or \
            (ch.get('field_node_id') and ch.get('field_node_id') != b.status_field):
        return acts
    frm = board.column({'optionId': (ch.get('from') or {}).get('id'), 'name': (ch.get('from') or {}).get('name')})
    to = board.column({'optionId': (ch.get('to') or {}).get('id'), 'name': (ch.get('to') or {}).get('name')})
    node = item.get('content_node_id')
    if frm == to or not node:
        return acts
    if frm == board.IN_PROGRESS:
        park = Action('park', 0, f"card left In Progress for {to}: park its worker session",
                      dict(node=node, board=b.number, to=to))
    elif to == board.IN_PROGRESS:
        park = Action('unpark', 0, f"card moved {frm} -> In Progress: resume its worker session",
                      dict(node=node, board=b.number))
    else:
        return acts
    rest = [a for a in acts if a.kind != 'skip']
    return [park] + rest


def _project_move(p):
    item = p.get('projects_v2_item') or {}
    ch = ((p.get('changes') or {}).get('field_value') or {})
    if p.get('action') != 'edited' or not ch:
        return [Action('skip', why=f"projects_v2_item {p.get('action')}")]
    # Codex on PR #26: only the board's own project and its Status field (another project's
    # move with the same column names must never reach a platform worker)
    b = board.for_project(item.get('project_node_id'))
    if b is None:
        return [Action('skip', why=f"projects_v2_item of another project ({item.get('project_node_id')})")]
    if ch.get('field_node_id') and ch.get('field_node_id') != b.status_field:
        return [Action('skip', why='projects_v2_item: not the Status field')]
    frm = board.column({'optionId': (ch.get('from') or {}).get('id'), 'name': (ch.get('from') or {}).get('name')})
    to = board.column({'optionId': (ch.get('to') or {}).get('id'), 'name': (ch.get('to') or {}).get('name')})
    node = item.get('content_node_id')
    # tangentswarm #208: a card that enters Ready wakes its board's owner bot, whoever moved it
    # (Michal's hand move from Human Review, or the swarm's own move). Human Review wakes nobody.
    # tangentswarm #212: a move from Human Review to Ready approves the PR. tangentswarm #487
    # (platform #762, Michal 2026-12-10: "The system should not know or care who made the
    # move"): whoever made it, Michal or a bot such as minbot. The swarm's own tools never
    # make this move (board.move_card refuses it, #210).
    approved = frm == board.HUMAN_REVIEW and to == board.READY
    moved_at = item.get('updated_at') or ''
    wake = [Action('ready', 0, f"card entered Ready from {frm}",
                   dict(node=node, board=b.number, approved=approved, at=moved_at))] \
        if to == board.READY and frm != board.READY else []
    if frm == board.READY and to == board.IN_PROGRESS:  # tangentswarm #210: the owner bot sent it back
        return [Action('cascade', 0, f"card moved {frm} -> {to}", dict(board=b.number, freed=False)),
                Action('sendback', 0, f"{login(p.get('sender'))} sent the PR back from Ready",
                       dict(node=node, board=b.number, at=moved_at))]
    acts = _card_move(p, b, frm, to, node, wake, moved_at)
    if to == board.AUTO_REVIEW and frm != board.AUTO_REVIEW and node:
        # tangentswarm #625: whoever moved it, a PR back in Auto Review on a head Codex already
        # answered gets its MinBot check (no new Codex receipt queues it)
        acts = [a for a in acts if a.kind != 'skip'] + \
            [Action('entered_review', 0, f"card moved {frm} -> {to}", dict(node=node, board=b.number))]
    if to == board.TRIAGE and frm is None and node and item.get('content_type') not in NOT_AN_ISSUE:
        # tangentswarm #616: an issue added to the board in Triage wakes the board's manager bot
        triage = Action('triage', 0, f"card added to the board in {to}", dict(node=node, board=b.number))
        return [a for a in acts if a.kind != 'skip'] + [triage]
    if to == board.ACTIVE and frm in APPROVE_FROM and node and item.get('content_type') not in NOT_AN_ISSUE:
        # tangentswarm #682 (methodology #405): a move from Triage, Inbox or Discuss to Active is an
        # approval, but the launcher starts only Backlog issues. An open issue with no open PR goes
        # on to Backlog now (do_approved_active), not at the next hourly sweep. Whoever moved it.
        approved = Action('approved_active', 0, f"card moved {frm} -> {to}: approved",
                          dict(node=node, board=b.number))
        return [a for a in acts if a.kind != 'skip'] + [approved]
    if to == board.NEEDS_INPUT and frm != board.NEEDS_INPUT:
        # tangentswarm #176: a new question (by anyone's move): the next answer revives again
        asked = Action('asked', 0, f"card moved {frm} -> {to}: a new question", dict(node=node, board=b.number))
        return [a for a in acts if a.kind != 'skip'] + [asked]  # the refill (#135) first
    return acts


def _card_move(p, b, frm, to, node, wake, moved_at):
    """project_move's rules for one Status move of the board b (pure); wake: the #208 Ready
    wake; moved_at: the move's time (#212)."""
    if login(p.get('sender')) != MICHAL:
        return wake or [Action('skip', why=f"card move by {login(p.get('sender'))}")]
    if frm == board.HUMAN_REVIEW and to == board.IN_PROGRESS:
        # tangentswarm #135: the refill first (as for a merge, #67/#116), then the slow relay
        return [Action('cascade', 0, 'Human Review has a free slot', dict(board=b.number, freed=True)),
                Action('reject', 0, f'{localcfg.HUMAN} sent the PR back from Human Review',
                       dict(node=node, board=b.number, at=moved_at))]
    if frm == board.NEEDS_INPUT and to in ANSWER_COLS:
        # tangentswarm #176: also Needs Input -> Active (then -> In Progress): one revive, here
        return [Action('answered', 0, f'{localcfg.HUMAN} answered the question (card to {to})', dict(node=node, board=b.number))]
    if frm == board.NEEDS_INPUT and to == board.BACKLOG:
        # tangentswarm #203 (platform #657, Michal 2026-12-04 3:34 PM ET: "It should be unblocked
        # now", card to Backlog): also an answer. A PR's worker is resumed and its card goes to
        # In Progress; an issue with no PR stays in Backlog for the fill (do_answered).
        # tangentswarm #432: not on a card that waits on unlanded tickets: that is a hold, and
        # the card goes to Blocked (Executor.hold_blocked).
        return [Action('answered', 0, f'{localcfg.HUMAN} answered the question (card to {to})',
                       dict(node=node, board=b.number, backlog=True))]
    # tangentswarm #144: a card that leaves Human Review, Merging or Ready (or reaches one of
    # them by hand) changes what the one fill routine (tangentswarm.fill) needs: run it.
    fill_cols = (board.HUMAN_REVIEW, board.STAGING, board.READY)
    if frm in fill_cols or to in fill_cols or to == board.DONE:
        # tangentswarm #212 (Codex on PR #236): the ready action first. It records Michal's
        # approval, so a mover queued next already sees it.
        return wake + [Action('cascade', 0, f"card moved {frm} -> {to}", dict(board=b.number, freed=frm == board.HUMAN_REVIEW))]
    return [Action('skip', why=f"card moved {frm} -> {to}: his decision")]


# tangentswarm #176: the working columns a card that leaves Needs Input can reach; the move is his answer
ANSWER_COLS = (board.ACTIVE, board.IN_PROGRESS)

# tangentswarm #682: the intake columns a move to Active from approves the issue (the launcher
# itself moves Backlog -> Active, and the unblock step Blocked -> Active: neither is here)
APPROVE_FROM = (board.INBOX, board.TRIAGE, board.DISCUSS)
# tangentswarm #682: an issue's state and the open PRs that close it, read fresh
APPROVED_ISSUE_Q = ('query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name)'
                    '{issue(number:$n){state closedByPullRequestsReferences(first:20, includeClosedPrs:false)'
                    '{totalCount nodes{number state repository{nameWithOwner}}}}}}')


# tangentswarm #122, #264, #509: a closed issue's card leaves every open column (Triage, Discuss,
# Active, Backlog, Deferred, Needs Input, Blocked, a PR column, ...) for Done or Canceled. Only
# a card in one of these closed columns stays: a merge moved it there, or Michal did.
ISSUE_CLOSE_KEEP = (board.DONE, board.CANCELED)
ISSUE_STATE_Q = ('query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name)'
                 '{issue(number:$n){state stateReason}}}')


CARD_QUERY = """query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){
  issueOrPullRequest(number:$n){...on PullRequest{state projectItems(first:20){nodes{id project{id}
    fieldValueByName(name:"Status"){...on ProjectV2ItemFieldSingleSelectValue{name optionId}}}}}
  ...on Issue{projectItems(first:20){nodes{id project{id}
    fieldValueByName(name:"Status"){...on ProjectV2ItemFieldSingleSelectValue{name optionId}}}}}}}}"""


# tangentswarm #968: what do_merged needs of each linked issue, in the one query of closing_issues
LINKED_FIELDS = """number repository{nameWithOwner} labels(first:50){pageInfo{hasNextPage} nodes{name}}
  projectItems(first:20){nodes{id project{id}
    fieldValueByName(name:"Status"){...on ProjectV2ItemFieldSingleSelectValue{name optionId}}}}"""


# tangentswarm #1033: an answered issue with no PR: its state, title and newest questions
ISSUE_ASKED_Q = ('query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name)'
                 '{issue(number:$n){state title comments(last:50){nodes{body createdAt}}}}}')


TRIAGE_ISSUE_Q = """query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){
  issue(number:$n){state title body author{login} issueType{name} labels(first:100){nodes{name}}}}}"""
# tangentswarm #616; #649: title, body, author and issue type for the intake rules (intake.classify)


STATUS_SLACK = 5  # s: the item's updated_at and its Status updatedAt of one move may differ a little


def _later(t, ref, slack=0):
    """True when ISO time t is more than slack seconds after ISO time ref. A time that does not
    parse compares as text."""
    from datetime import datetime
    try:
        f = lambda x: datetime.fromisoformat(x.replace('Z', '+00:00')).timestamp()
        return f(t) - f(ref) > slack
    except (AttributeError, ValueError):
        return (t or '') > (ref or '')


# tangentswarm #472 (Codex on PR #473): the card's column and the time of its last Status change
STATUS_AT_Q = """query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){
  pullRequest(number:$n){projectItems(first:20){nodes{id project{id}
    fieldValueByName(name:"Status"){...on ProjectV2ItemFieldSingleSelectValue{name optionId updatedAt}}}}}}}"""


# tangentswarm #432: the hold read of a Needs Input -> Backlog move (Executor.blocked_why)
BLOCKED_LABEL = 'blocked'
BLOCKED_HOLD_Q = """query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){
  issueOrPullRequest(number:$n){...on Issue{labels(first:50){nodes{name}}}
  ...on PullRequest{labels(first:50){nodes{name}}
    closingIssuesReferences(first:10){nodes{number repository{nameWithOwner} labels(first:50){nodes{name}}}}}}}}"""


ANSWERS_Q = ('query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){pullRequest(number:$n)'
             '{closingIssuesReferences(first:3){nodes{comments(last:30){nodes{author{__typename login} body createdAt}}}}}}}')


def answer_key(repo, n):
    return f"{repo}:{n}"


def claim_answer(repo, n, now=time.time):
    """True once per question of repo#n (tangentswarm #176; Executor.claim_answer): the claim
    that its worker has the answer, so the next answer relay of the same question does not
    revive it again. tangentswarm #450: the Stop hook claims it too before it moves an answered
    Needs Input card of a running worker to In Progress (the move's webhook relays nothing)."""
    t = now()
    with _lock:
        st = _seen()
        got = st.setdefault('answered', {})
        for k in [k for k, v in got.items() if t - float(v) >= WAKE_DEDUPE]:
            del got[k]
        if answer_key(repo, n) in got:
            return False
        got[answer_key(repo, n)] = t
        _save_seen(st)
    return True


def release_claim(repo, n):
    """Give back the answer claim of repo#n (claim_answer), so the next answer relay revives
    the worker (tangentswarm #450, Codex on PR #455: the Stop hook's move failed)."""
    with _lock:
        st = _seen()
        if (st.get('answered') or {}).pop(answer_key(repo, n), None) is not None:
            _save_seen(st)


# -- the executor ------------------------------------------------------------------------

class Executor:
    """Runs actions with the swarm's tools. Every tool is injectable for tests."""

    def __init__(self, g=None, dry=False, sh=None, enqueue=None, cascade=None, give=None, wake_post=None,
                 signal_promoted=None, p6merge=None, deploy_start=None, repo_deploy=None, check_runs=None, merge_cleanup=None,
                 park_queue=None):
        self._g, self.dry = g, dry
        self.park_queue = park_queue  # tangentswarm #219: the spool submit of a park or a wake
        self.merge_cleanup = merge_cleanup
        self.check_runs = check_runs  # the CI read of a head (the Meth Lab fake, tangentswarm #115)
        self.workflow_runs = None  # the workflow-run read of a head (tangentswarm #163); None: startupfail.head_runs
        self.run_check = None  # the shared run check (tangentswarm #322); None: runalerts.check
        self.p6merge = p6merge
        self.p6ready = None  # tangentswarm #486: p6merge.ready_draft; tests set a fake
        self.deploy_start = deploy_start
        self.repo_deploy = repo_deploy  # tangentswarm #689: repodeploy.trigger in a test
        self.sh = sh
        self.signal_promoted = signal_promoted
        self.enqueue = enqueue
        self.cascade_fn = cascade
        self.give = give
        self.wake_post = wake_post
        self.done = []
        self.errors = []
        self.limited = None  # tangentswarm #308: the reset time (epoch s, 0: not known) after a rate limit
        self.held = None  # the index of the first action a rate limit stopped (handle)
        # tangentswarm #308 (Codex on PR #313): the step ledger. A rate limit can stop an action
        # after a side effect of it (a relay to the worker, then the card move). steps: the steps
        # done in this run; steps_before: the ones a held run did, which a replay does not redo
        self.steps, self.steps_before, self.action_i = set(), set(), 0
        self.live_check = None  # the 'main is live' check of a deploy; None: deploy.is_live

    @property
    def g(self):
        if self._g is None:
            from .advance import hr_gate
            self._g = hr_gate()
        return self._g

    def note(self, text):
        self.done.append(text)

    gh_sleep = staticmethod(time.sleep)  # ghretry's backoff; tests set a fake
    grace_sleep = staticmethod(time.sleep)  # the new-issue grace (tangentswarm #502); tests set a fake

    def once(self, step, n, fn, done=lambda r: True, skipped=None):
        """fn() for one side effect of the current action that must not run twice (tangentswarm
        #308). A step a held run of this delivery did already is skipped on the replay: the result
        is skipped. The key is the action's index, the step and the repo-qualified number.
        A step counts as done only when done(result) is true."""
        key = f"{self.action_i}:{step}:{self.repo}#{n}"
        if key in self.steps_before:
            self.steps.add(key)
            self.note(f"{self.repo}#{n}: {step} was done before the rate limit: not done again")
            return skipped
        r = fn()
        if done(r):
            self.steps.add(key)
        return r

    def _sh(self, argv):
        if self.sh:
            return self.sh(argv)
        from . import tick
        return tick.sh(argv, check=True).stdout

    # -- the action's repository and board (tangentswarm #45) -----------------------------
    repo = REPO
    board_ = board.DEFAULT

    def platform(self):
        return self.repo == REPO

    def card(self, n):
        """(item id, column) of PR or issue n on its board. The Project 4 snapshot has open
        items only, so a merged or closed one (do_merged, do_closed, a closed linked issue) is
        read from the item itself (Codex on PR #26: the Done/Canceled move never found its
        card); another board's card is always read from the item."""
        if not self.platform():
            return self.card_direct(n)
        from . import boardcache
        snap = boardcache.snapshot(self.g['gql'])  # tangentswarm #116: the event-fed cache
        for it, c in boardcache.open_prs(snap) + boardcache.open_issues(snap):
            if c['number'] == n:
                return it['id'], boardcache.col(it)
        return self.card_direct(n)

    def card_direct(self, n, repo=None):
        """(item id, column) from the PR or issue's own projectItems, open or closed. repo:
        the item's repo (default: the action's repo)."""
        owner, name = (repo or self.repo).split('/')
        d = self.g['gql'](CARD_QUERY, owner=owner, name=name, n=n)
        node = (((d or {}).get('repository') or {}).get('issueOrPullRequest') or {})
        for it in (node.get('projectItems') or {}).get('nodes') or []:
            if ((it.get('project') or {}).get('id')) == self.board_.id:
                return it['id'], board.column(it.get('fieldValueByName'))
        from . import boards
        if boards.cross_owner(self.board_, repo or self.repo):
            # tangentswarm #544: GitHub leaves the card of a repo of another owner (tangentstorm/b4
            # on a tangentcode board) out of projectItems, so the project's own items are read
            return self.board_item(n, repo)
        return None, None

    def board_item(self, n, repo=None):
        """(item id, column) of issue or PR n from the project's own items (tangentswarm #544)."""
        from . import boards
        return boards.content_item(self.g['gql'], self.board_, repo or self.repo, n)

    def pr_state_card(self, n, repo=None):
        """tangentswarm #568: (state, column) of PR n from ONE small read (CARD_QUERY: the PR's
        state and its project items), read now. state None: no such PR (or n is an issue). The card
        of a repo of another owner is read from the project's own items (tangentswarm #544)."""
        owner, name = (repo or self.repo).split('/')
        d = self.g['gql'](CARD_QUERY, owner=owner, name=name, n=n)
        node = (((d or {}).get('repository') or {}).get('issueOrPullRequest') or {})
        col = next((board.column(it.get('fieldValueByName')) for it in (node.get('projectItems') or {}).get('nodes') or []
                    if ((it.get('project') or {}).get('id')) == self.board_.id), None)
        if col is None and node.get('state'):
            from . import boards
            if boards.cross_owner(self.board_, repo or self.repo):  # tangentswarm #544: as card_direct
                col = self.board_item(n, repo)[1]
        return node.get('state'), col

    def move(self, n, item, col, repo=None, retry=False, expect=None, frm=None):
        """retry (the handoff, tangentswarm #284): a rate-limited move is tried again after
        each ghretry.BACKOFF delay, while the card is still in expect (or col).
        frm (Codex on PR #687): the column the caller read right before the move. A rate-limit
        retry (cardmove.retry) then moves only a card still in frm: a card that a person or
        another handler moved during the backoff stays (cardmove.Changed). Without it, the
        retry starts from the column read after the first failure, and undoes that newer move.
        tangentswarm #177 (#184): an archived card is not moved: a note, no error, no wake, and
        the action goes on. Returns False then, else True."""
        from . import harmless
        name = f"#{n}" if not repo or repo == self.repo else f"{repo}#{n}"
        if self.dry:
            return self.note(f"would move {name} to {col}")
        try:
            board.move_card(self.g, item, col, self._sh, n=n, b=self.board_, repo=repo or self.repo,
                            sleep=self.gh_sleep if retry else None, expect=expect, frm=frm,
                            **({'sync': True} if self.sync and self.board_.tracking_only else {}))
        except harmless.Skip as e:
            self.note(f"{name} not moved to {col}: skipped ({e.reason})")
            return False
        self.note(f"{name} -> {col}")
        return True

    def draft(self, n):
        """tangentswarm #95: Michal moved the card into In Progress (reject, answer); In
        Progress PRs are drafts, so the PR becomes one too. An issue card has no draft state."""
        if getattr(self, 'node_kind', None) == 'Issue':
            return
        if self.dry:
            return self.note(f"would convert #{n} to a draft")
        out = self.opted_out(n)
        if out:
            return self.note(f"no draft: {out}")
        if board.make_draft(n, self.repo, self._sh):
            self.note(f"#{n} is a draft")
        else:
            self.note(f"#{n}: the draft conversion failed (see the event log)")

    def do_draft(self, a):
        """tangentswarm #266: a PR card came into In Progress, Needs Input or Blocked by a move
        that did not go through board.move_card (a hand move, another bot, a worker's gh call).
        Read the PR and its card again first: a late or repeated event (the card moved on, or
        the PR is a draft already, or closed) changes nothing."""
        n = self.pr_of(a.args['node'])
        if not n or getattr(self, 'node_kind', None) != 'PullRequest':
            return self.note('draft: not a PR of this board')
        now = board.pr_card(self.g['gql'], self.repo, n, self.board_)
        if not now or now['state'] != 'OPEN':
            return self.note(f"{self.repo}#{n}: not open: no draft")
        if now['draft']:
            return self.note(f"{self.repo}#{n}: a draft already")
        if now['col'] not in board.DRAFT_COLS:
            return self.note(f"{self.repo}#{n}: the card is in {now['col']} now: no draft")
        self.draft(n)

    HELD_COLS = (board.NEEDS_INPUT, board.BLOCKED)  # the PR waits: a ready mark there is no handoff

    def redraft(self, n):
        """tangentswarm #878: PR n is ready while its card waits in Needs Input or Blocked (the
        worker of #876 ran `gh pr ready` after the swarm made it a draft). Make it a draft again
        now, not at the next sweep. The PR and its card are read again first: a late or repeated
        event changes nothing. They are read once more after it (draftq.undo_if_moved): a card
        that went on to a ready column meanwhile (an answer and a handoff, sweep.requeue_gone)
        gets its PR marked ready again."""
        name = f"{self.repo}#{n}"
        if self.dry:
            return self.note(f"would convert {name} to a draft if it is ready")

        def read(repo, num):
            return board.pr_card(self.g['gql'], repo, num, self.board_)
        now = read(self.repo, n)
        if not now or now['state'] != 'OPEN':
            return self.note(f"{name}: not open: no draft")
        if now['draft']:
            return self.note(f"{name}: a draft already")
        if now['col'] not in self.HELD_COLS:
            return self.note(f"{name}: the card is in {now['col']} now: no draft")
        ok = board.make_draft(n, self.repo, self._sh)
        if not ok:
            # the PR may be a draft all the same (only the label removal failed): go on to the read
            self.note(f"{name}: the draft conversion failed (see the event log)")
        else:
            self.note(f"{name} was marked ready in {now['col']}: a draft again")
        from . import draftq
        draftq.undo_if_moved(self.repo, n, read,
                             lambda repo, num: self._sh(['gh', 'pr', 'ready', str(num), '-R', repo]), self.note,
                             keep=not ok)  # a rate-limited conversion that draftq holds stays held

    held_launch = None  # tangentswarm #647: colsweep.hold_test() when None; tests set a fake

    def do_issue_col(self, a):
        """tangentswarm #647: an issue card came into a pull-request column (MinBot moved the
        closing issue to In Progress with its answer, platform #996). The column sweep's rule
        open-issue-pr-col runs now on this one card: Active when an open PR closes the issue,
        else Backlog. The card is read again right before the move (a late or repeated event,
        or a card that moved on, changes nothing), and a failed move raises: a rate limit holds
        the delivery for replay, and the hourly sweep still looks. The board's manager bot runs
        its own flow, and an issue with a launch in flight is left alone, as in the sweep."""
        from . import colsweep
        n = self.pr_of(a.args['node'])
        if not n or getattr(self, 'node_kind', None) != 'Issue':
            return self.note('issue_col: not an issue of this board')
        name = f"{self.repo}#{n}"
        if self.board_.manager:
            return self.note(f"{name}: Project {self.board_.number} has a manager bot: left to it")
        c = colsweep.read_card(self.g['gql'], a.args['item'], self.board_)
        d = colsweep.decide(c) if c else None
        if not d or d[0] != 'open-issue-pr-col':
            now = f"in {c['col']} ({str(c['state']).lower()})" if c else 'gone'
            return self.note(f"{name}: the card is {now}: not an open issue in a PR column: not moved")
        rule, action, to, why = d
        if action != 'move':
            return self.note(f"{name} ({rule}): {why}")
        if (self.held_launch or colsweep.hold_test())(c):
            return self.note(f"{name} ({rule}): {why}; a launch is in flight: left alone")
        if not self.board_.option.get(to):
            return self.note(f"{name} ({rule}): Project {self.board_.number} has no {to} column: left alone")
        if self.dry:
            return self.note(f"would move {name} {c['col']} -> {to} ({rule}): {why}")

        def move():
            board.move_card(self.g, c['item'], to, self._sh, n=n, b=self.board_, repo=c['repo'], kind='issue',
                            frm=c['col'], expect=(c['col'],))
        from . import closeanswer, kept
        # tangentswarm #987: the answer that closed its last PR keeps it open: a hold column
        held = to == board.BACKLOG and closeanswer.sweep_hold(self.g['gql'], self._sh, c['repo'], n, c['item'],
                                                              self.board_, self.issue_to)
        if held:
            return self.note(f"{held} ({rule})")
        if to != board.BACKLOG:
            move()
        elif not kept.unless_held(c['repo'], n, move)[0]:  # tangentswarm #981: a hold written since the read
            return self.note(f"{name} ({rule}): an open PR keeps its work now: not moved; the sweep looks again")
        self.note(f"moved {name} {c['col']} -> {to} ({rule}): {why}")

    def do_pr_col(self, a):
        """tangentswarm #700: a pull request card came into an issue column (platform PR #1144
        went In Progress -> Active, methodology #411). The column sweep's rule pr-issue-col runs
        now on this one card: open draft -> In Progress, open and ready -> Auto Review, merged
        into the base branch -> Done, merged into another branch -> In Progress, closed ->
        Canceled. The card is read again right before the move (a late or repeated event, or a
        card that moved on, changes nothing), and a failed move raises: a rate limit holds the
        delivery for replay, and the hourly sweep still looks. The board's manager bot runs
        its own flow, as in the sweep."""
        from . import colsweep
        n = self.pr_of(a.args['node'])
        if not n or getattr(self, 'node_kind', None) != 'PullRequest':
            return self.note('pr_col: not a PR of this board')
        name = f"{self.repo}#{n}"
        if self.board_.manager:
            return self.note(f"{name}: Project {self.board_.number} has a manager bot: left to it")
        c = colsweep.read_card(self.g['gql'], a.args['item'], self.board_)
        d = colsweep.decide(c) if c else None
        if not d or d[0] != 'pr-issue-col':
            now = f"in {c['col']} ({str(c['state']).lower()})" if c else 'gone'
            return self.note(f"{name}: the card is {now}: not a PR in an issue column: not moved")
        rule, action, to, why = d
        if action != 'move':
            return self.note(f"{name} ({rule}): {why}")
        if not self.board_.option.get(to):
            return self.note(f"{name} ({rule}): Project {self.board_.number} has no {to} column: left alone")
        if self.dry:
            return self.note(f"would move {name} {c['col']} -> {to} ({rule}): {why}")
        board.move_card(self.g, c['item'], to, self._sh, n=n, b=self.board_, repo=c['repo'], kind='pr',
                        frm=c['col'], expect=(c['col'],))
        self.note(f"moved {name} {c['col']} -> {to} ({rule}): {why}")

    def minbot(self, n):
        from . import gatelock
        from .promoted import BIN
        if self.dry:
            return self.note(f"would queue swarm-advance --minbot {n}")
        extra = [] if self.platform() else ['--repo', self.repo]  # #45: another repo's check
        self.once('minbot', n, lambda: (self.enqueue or gatelock.enqueue)(
            [str(BIN / 'swarm-advance'), '--minbot', str(n), *extra], by='swarm-webhook'))
        self.note(f"queued the MinBot check of #{n}" + ('' if self.platform() else f" ({self.repo})"))

    def cascade(self, why):
        from . import advance
        if self.dry:
            return self.note('would queue a cascade pass')
        if self.board_ is not board.DEFAULT:  # #45: a board without staging: its own promote step
            from . import gatelock
            from .promoted import BIN
            self.once('promote', 0, lambda: (self.enqueue or gatelock.enqueue)(
                [str(BIN / 'swarm-advance'), '--promote-board', str(self.board_.number)], by='swarm-webhook'))
            return self.note(f"queued the board {self.board_.number} promote ({why})")

        def queue():
            advance.flag_rerun(by=f'swarm-webhook: {why}')
            return (self.cascade_fn or advance.queue_cascade)()
        said = self.once('cascade', 0, queue, skipped='queued before the rate limit')
        self.note(f"cascade {said}")

    def to_worker(self, n, text):
        """(ok, note): the running worker gets the line, or its parked Claude is resumed. Once per
        action and PR: a replay after a rate limit does not send it again (tangentswarm #308)."""
        if self.dry:
            return True, 'would relay to the worker'
        out = self.opted_out(n)
        if out:
            return True, f"no relay: {out}"  # nothing to try again, and nobody to wake
        return self.once('relay', n, lambda: self._to_worker(n, text), done=lambda r: bool(r and r[0]),
                         skipped=(True, 'sent before the rate limit'))

    def cloud_of(self, n):
        """The cloud worker of PR n (cloudworkers.cloud_worker, tangentswarm #1054), or None. A rate limit or
        a tooling error raises: the delivery is held and runs again. Any other failed read is a note."""
        from . import cloudworkers, gqlmeter, proc
        try:
            return cloudworkers.cloud_worker(self.repo, n, self.g.get('gql'))
        except Exception as e:
            if gqlmeter.limited(e) or proc.transient(e):
                raise
            self.note(f"{self.repo}#{n}: its cloud worker was not read: {type(e).__name__}: {str(e)[:160]}")
            return cloudworkers.find(self.repo, n, self.g.get('gql')) if isinstance(e, cloudworkers.Unread) else None

    def _to_worker(self, n, text):
        cloud = self.cloud_of(n)
        if cloud:
            from . import cloudworkers
            return cloudworkers.send(cloud, text)
        if self.give:
            return self.give(n, text)
        if not self.platform():  # #99: the live Claude in a worktree on the PR's head branch
            from . import slots
            return slots.tell_p6(self.repo, n, self.head_branch(n), text, keep=True)  # #335: kept when not ready
        # tangentswarm #135: Flow.hand_off takes the board PR record and a relay file (#109)
        from . import flow
        relay_path = flow.RELAY_DIR / f"relay-{n}-webhook.md"
        try:
            relay_path.write_text(text + '\n')
        except OSError:
            pass
        p = {'number': n, 'branch': self.head_branch(n)}  # a deferred start needs the branch
        return flow.Flow(dry_run=False, out=lambda l: None, g=self.g).hand_off(p, text, relay_path)

    def live_state(self, n):
        """The current state of PR or issue n of this repo (OPEN, CLOSED, MERGED), or None when
        GitHub gives none. A failed read raises: the caller acts on no guess (Executor.run then
        wakes swarmbot). Codex on PR #173: a late 'closed' after a reopen, or a late 'reopened'
        after a new close, must not act on the old payload (AGENTS.md class 5)."""
        owner, name = self.repo.split('/')
        d = self.g['gql'](f'query{{repository(owner:"{owner}",name:"{name}"){{s: issueOrPullRequest(number:{int(n)})'
                          '{...on PullRequest{state} ...on Issue{state}}}}')
        return (((d or {}).get('repository') or {}).get('s') or {}).get('state')

    def stale(self, n, want_open, what):
        """True (and a note) when the live state of n no longer matches the event: a close
        event for an item that is open again, or a reopen event for one that is closed again."""
        if self.dry:
            return False
        state = self.live_state(n)
        if state is None or (state == 'OPEN') == want_open:
            return False
        self.note(f"{self.repo}#{n}: {what}, but it is {state.lower()} now: a stale event, nothing done")
        return True

    def head_branch(self, n):
        """The head branch name of PR n of this repo, or ''."""
        owner, name = self.repo.split('/')
        d = self.g['gql'](f'query{{repository(owner:"{owner}",name:"{name}"){{pullRequest(number:{int(n)})'
                          '{headRefName}}}')
        return (((d or {}).get('repository') or {}).get('pullRequest') or {}).get('headRefName') or ''

    def root_cause(self):
        return ROOT_CAUSE if self.platform() else ROOT_CAUSE_P6

    def codex_passed(self, n, details=None):
        """tangentswarm #179: ' ' + CODEX_PASSED when Codex is clean on PR n's head (a carry
        of the same patch counts), else ''. Read just before the relay (AGENTS.md class 1): a
        verdict from an older head never counts. details: a CODEX_FIELDS read made now."""
        from . import advance
        if details is None:
            details = advance.codex_details(self.g['gql'], n, self.repo)
        if advance.codex_decision(details)[0] != 'clean':
            return ''
        return ' ' + CODEX_PASSED.format(head=(details.get('headRefOid') or '')[:8])

    def back_to_work(self, n, text, why, passed_rule=False):
        """Relay, then In Progress, only when a worker has it (never demote into a column with
        no worker); else wake swarmbot. A merged or closed PR, or a card in Done, Canceled or
        Blocked, is left alone (Codex on PR #26: a late Codex or CI delivery restarted done work).
        passed_rule: add CODEX_PASSED when Codex has passed the head (tangentswarm #179).
        tangentswarm #146: a Ready PR fixed in place (flow.fixing) gets the relay and stays in Ready.
        tangentswarm #99: Codex findings on a Project 6 PR with no live worker never wake
        swarmbot; they are one deduped log line (the worker polls its own review).
        tangentswarm #1054: so is a CI failure that a cloud worker did not take: no local worker is missing."""
        from . import advance
        details = advance.codex_details(self.g['gql'], n, self.repo)
        state = (details.get('state') or 'OPEN')
        item, col = self.card(n)
        if state != 'OPEN' or col in (board.DONE, board.CANCELED, board.BLOCKED):
            return self.note(f"#{n}: {why}, but the PR is {state.lower()} and its card is in {col}: no rework")
        if passed_rule:
            text += self.codex_passed(n, details)
        ok, said = self.to_worker(n, text)
        if not ok:
            if why in CLOUD_NO_WAKE and self.cloud_of(n):
                return self.log_once(n, f"{self.repo}#{n}: {why}; its cloud worker did not take the relay ({said}): "
                                        "logged only, no swarmbot wake", key=f"{self.repo}:nocloud:{n}:{why[:40]}")
            if not self.platform() and why in P6_NO_WAKE:
                return self.log_once(n, f"{self.repo}#{n}: {why}; no live worker took the relay ({said}): logged only, "
                                        "no swarmbot wake", key=f"{self.repo}:noworker:{n}:{why[:40]}")
            return self.wake(n, f"#{n}: {why}; no worker could take the relay ({said})", key=f'noworker:{n}:{why[:40]}')
        if col == board.READY and self.platform():
            from . import flow
            if flow.fixing(n):  # tangentswarm #146: a Ready PR fixed in place is never moved back
                self.note(f"#{n} relayed to its worker ({said}); it is fixed in place: the card stays in Ready")
                return True
        if item and col not in (board.IN_PROGRESS, board.NEEDS_INPUT):
            self.move(n, item, board.IN_PROGRESS)
        self.note(f"#{n} relayed to its worker ({said})")
        return True

    def log_once(self, n, why, key, now=time.time):
        """One note and one log line per key for WAKE_DEDUPE s, and no wake (tangentswarm #99)."""
        if self.dry:
            return self.note(f"would log: {why}")
        t = now()
        with _lock:
            st = _seen()
            last = st.setdefault('logged', {})
            if t - float(last.get(key, 0)) < WAKE_DEDUPE:
                return self.note(f"already logged: {why[:120]}")
            last[key] = t
            for k in [k for k, v in last.items() if t - float(v) >= WAKE_DEDUPE]:
                del last[k]
            _save_seen(st)
        log(decision='logged-no-wake', pr=n or None, why=why)
        self.note(why)

    def wake(self, n, why, key=None, now=time.time):
        """An exception for swarmbot: deduped by key for WAKE_DEDUPE s, and at most one POST
        per WAKE_EVERY s for all keys together (Codex on PR #26: a burst of distinct failures
        woke the LLM once per delivery). Exceptions inside the interval wait in the pending
        list; the next POST carries them in "also". Another repo's exception names its repo in
        the text and the dedupe key (Codex on PR #47: same-number PRs of two repos)."""
        key = key or why[:80]
        if not self.platform():
            key = f"{self.repo}:{key}"
            why = why if why.startswith(self.repo) else f"{self.repo}: {why}"
        self.note(wake_exception(n, why, key=key, now=now, dry=self.dry, post=self.wake_post))

    # tangentswarm #1017: the actions that run for every card of a tracking-only board: they keep the
    # board in step with GitHub, or they only ask for a pass that has the rule of tracking.py itself.
    SYNC_KINDS = ('skip', 'card', 'issue_closed', 'done_labels', 'merged', 'closed', 'closed_issue', 'cascade',
                  'fill', 'cleanup', 'deploy', 'repo_deploy')

    sync = False  # the action that runs now keeps the board in step: its moves need no opt-in (#1017)

    def opted_out(self, n):
        """Why PR or issue n gets nothing more from this action, or '': its labels are read now, after
        the steps before (Codex on PR #1034)."""
        if self.sync or not tracking.read_alone(self.g.get('gql'), self.board_, self.repo, n):
            return ''
        return tracking.why(self.board_, self.repo, n)

    def alone(self, a):
        """Why action a does not run, or '': its card is on a tracking-only board and is not opted
        in (tracking.py). An action that names no card (a run on main) does not run there either.
        A failed read raises: the action is held or reported as any failed one."""
        b = self.board_
        if not getattr(b, 'tracking_only', False) or a.kind in self.SYNC_KINDS:
            return ''
        gql, node = self.g['gql'], a.args.get('node')
        if a.pr or node:
            if not (tracking.read_alone(gql, b, self.repo, a.pr) if a.pr else tracking.node_alone(gql, b, node)):
                return ''
        return f"the card is on the tracking-only board {b.number} and is not opted in: left alone"

    # -- handlers -----------------------------------------------------------------------
    def run(self, a):
        self.repo = a.args.get('repo') or REPO
        num = a.args.get('board')
        self.board_ = (next((b for b in board.BOARDS if b.number == num), None) if num else None) \
            or board.for_repo(self.repo) or board.DEFAULT
        fn = getattr(self, 'do_' + a.kind, None)
        if fn is None:
            return self.note(f"skip: {a.why}")
        if self.limited is not None:  # tangentswarm #308: after a limit the rest waits, in order
            return self.note(f"{a.kind} #{a.pr}: held for replay (GitHub rate limit or tooling error)")
        from . import harmless, proc
        try:
            self.sync = a.kind in self.SYNC_KINDS and a.kind != 'closed_issue'  # that one is per issue
            alone = self.alone(a)
            if alone:
                return self.note(f"{a.kind} #{a.pr}: {alone}")
            fn(a)
            self.tooling_ok(a)
        except harmless.Skip as e:  # tangentswarm #177: a harmless GitHub reply: no error, no wake
            return self.note(f"{a.kind} #{a.pr}: skipped ({e.reason})")
        except Exception as e:  # one action failing never stops the rest
            from . import gqlmeter
            if gqlmeter.limited(e):  # tangentswarm #308: held and run again after the reset, no wake
                self.limited = getattr(e, 'reset', None) or 0
                return self.note(f"{a.kind} #{a.pr}: GitHub rate limit, held for replay after "
                                 f"{gqlmeter.when(self.limited)}: {str(e)[:160]}")
            if proc.transient(e):  # tangentswarm #205, #751: a timeout, truncated reply or 5xx is no CI failure
                return self.tooling(a, e)
            self.errors.append(f"{a.kind} #{a.pr}: {type(e).__name__}: {str(e)[:300]}")
            try:
                self.wake(a.pr, f"{a.kind} on #{a.pr} failed: {type(e).__name__}: {str(e)[:200]}",
                          key=f'fail:{a.kind}:{a.pr}')
            except Exception as e2:  # the wake itself must never drop the delivery
                self.errors.append(f"wake failed: {type(e2).__name__}: {str(e2)[:200]}")

    @staticmethod
    def _tool_key(a):
        """The tooling count's key, from the action alone (Codex on PR #346): a handler can
        change self.repo while it runs (do_ready), and a card action has pr 0, so neither is a
        stable key. Repo and board as the action names them, its kind, and its card node (a
        board action) or PR number."""
        b = a.args.get('board')
        who = f"card {a.args['node']}" if a.args.get('node') else f"#{a.pr}"
        return f"{a.args.get('repo') or REPO}:{f'p{b}:' if b else ''}{a.kind}:{who}"

    @staticmethod
    def _tool_name(a):
        return f"card {a.args['node']}" if a.args.get('node') and not a.pr else f"#{a.pr}"

    def tooling_ok(self, a):
        """The action ran: its tooling errors no longer count toward a wake."""
        if self.dry:
            return
        key = self._tool_key(a)
        with _lock:
            st = _seen()
            if (st.get('tooling') or {}).pop(key, None) is not None:
                _save_seen(st)

    def tooling(self, a, e, now=time.time):
        """tangentswarm #205: action a failed on a timeout or a truncated GitHub reply. Counted
        per _tool_key (repo, board, action kind, card node or PR) under the SEEN lock. Below TOOL_WAKE_AFTER in TOOL_WINDOW s:
        held for replay after TOOL_RETRY s, no wake and no error. At TOOL_WAKE_AFTER: one wake
        with every error in one report, the count starts again and the delivery is not held."""
        msg = f"{type(e).__name__}: {str(e)[:160]}"
        if self.dry:
            return self.note(f"{a.kind} {self._tool_name(a)}: tooling error, not a CI failure: would hold it for replay: {msg}")
        key, t = self._tool_key(a), now()
        with _lock:
            st = _seen()
            led = st.setdefault('tooling', {})
            for k in list(led):
                led[k] = [f for f in led[k] if t - float(f.get('at') or 0) < TOOL_WINDOW]
                if not led[k]:
                    del led[k]
            fails = led.setdefault(key, [])
            fails.append(dict(at=t, err=msg))
            give_up = len(fails) >= TOOL_WAKE_AFTER
            if give_up:
                del led[key]
            _save_seen(st)
        if not give_up:
            self.limited = t + TOOL_RETRY
            return self.note(f"{a.kind} {self._tool_name(a)}: tooling error {len(fails)} of {TOOL_WAKE_AFTER}, not a CI "
                             f"failure: held for replay in {TOOL_RETRY}s: {msg}")
        report = '; '.join(f"{_et(f['at'])} {f['err']}" for f in fails)
        why = (f"{a.kind} on {self._tool_name(a)}: {len(fails)} tooling errors in {TOOL_WINDOW // 60} min (timeouts or "
               f"truncated GitHub replies, not a CI failure): {report}")
        self.errors.append(why[:300])
        self.repo = a.args.get('repo') or REPO  # the action's repo, not one a handler set meanwhile
        try:
            self.wake(a.pr, why, key=f'tooling:{key}')
        except Exception as e2:  # the wake itself must never drop the delivery
            self.errors.append(f"wake failed: {type(e2).__name__}: {str(e2)[:200]}")

    def do_skip(self, a):
        self.note(f"skip: {a.why}")

    def do_cascade(self, a):
        # tangentswarm #135: a card move out of Human Review frees a slot: wake swarm-promoted
        # at once, the same as a merge (#67), so the refill never waits for its next poll
        if a.args.get('freed') and self.board_ is board.DEFAULT:
            self.wake_promoted(a.pr, 'a Human Review slot is free')
        self.cascade(a.why)
        if self.board_ is board.DEFAULT and not a.args.get('repo'):
            # tangentswarm #594: a card move names the project, not the repo: the moved card may
            # be one of the flow part, so that part's promote step is queued too
            mine = self.board_
            for part in _flow_parts(mine):
                self.board_ = part
                try:
                    self.cascade(a.why)
                finally:
                    self.board_ = mine

    request_pull = None  # tangentswarm #495: p6merge.request_pull; tests set a fake

    def do_fill(self, a):
        """tangentswarm #495: new work came into a start column, or an open issue on the board
        got a fast-track label. The board's fill runs now, on its usual debounced path: on
        the staging board (Project 4) the cascade (its fill starts Backlog issues), on a board
        whose flow the swarm runs (Project 6) the Backlog pull of swarm-promoted. A manager
        board starts its own workers. No slot is counted here: the fill counts them itself."""
        b = self.board_
        if a.args.get('on_board'):  # the label event: read the card now, not from the event
            item, col = self.card(a.pr)
            if not item or not col or col in (board.DONE, board.CANCELED):
                return self.note(f"#{a.pr} has no open card on Project {b.number} "
                                 f"({col or 'not on the board'}): no fill")
        if b is board.DEFAULT:
            if not a.args.get('pull_only'):  # the delivery's own 'cascade' action queued it already
                self.cascade(a.why)
            # tangentswarm #594: a card move names the project only. The new work may be an issue
            # of the flow part (minavo.app on Project 4): its fill is the Backlog pull.
            flow = [x for x in _flow_parts(b) if x.swarm_flow] if not a.args.get('repo') else []
            if not flow:
                return
            b = flow[0]
        if not b.swarm_flow:
            return self.note(f"board {b.number} starts its own workers: no fill ({a.why})")
        if self.dry:
            return self.note(f"would ask for the board {b.number} Backlog pull ({a.why})")
        from . import p6merge

        def ask():
            return (self.request_pull or p6merge.request_pull)(f"swarm-webhook: {a.why}")
        # a failed write is not recorded as done: a replay of the delivery asks again
        asked = self.once('pull', a.pr, ask, done=bool, skipped=True)
        self.note(f"board {b.number} Backlog pull {'asked for' if asked else 'NOT asked for'} ({a.why})")

    def do_minbot(self, a):
        self.minbot(a.pr)

    def do_codex(self, a):
        from . import advance
        full = advance.codex_details(self.g['gql'], a.pr, self.repo)  # Codex on PR #47: this repo's PR
        if a.args.get('commit') and a.args['commit'] != full.get('headRefOid'):
            return self.note(f"#{a.pr}: Codex reviewed an older head: skip")
        status, detail = advance.codex_decision(full)  # exact head, like the MinBot pass
        if status in ('findings', 'clean') and not self.dry:
            from . import codexrounds
            # Codex on PR #380: a clean result carried from another head is not a Codex review of
            # this head, so it logs no round (codexrounds.result)
            reviewed = status == 'findings' or advance.codex_decision(full, carry=False)[0] == 'clean'
            from . import readyreview  # tangentswarm #889: what started the review
            codexrounds.result(a.pr, full.get('headRefOid'), status, detail, repo=self.repo, reviewed=reviewed,
                               trigger=readyreview.trigger(full, full.get('headRefOid')) if reviewed else None)
        if status == 'findings':
            from . import edgecases
            classes = edgecases.relay_lines(full)  # tangentswarm #583: the P0/P1 titles so far
            text = (f"Coordinator: #{a.pr}: Codex found issues on your head {full['headRefOid'][:8]} ({detail}). "
                    f"Read them with: gh pr view {a.pr} --comments (and the review threads). {self.root_cause()}"
                    + (f" {classes}" if classes else ''))
            return self.back_to_work(a.pr, text, 'Codex findings')
        if status == 'clean':
            self.ready_draft(a.pr, full)
            self.minbot(a.pr)
            return self.cascade(f'Codex clean on #{a.pr}')
        self.note(f"#{a.pr}: no Codex result on the head yet ({detail})")
        if a.args.get('commit') is None and full.get('headRefOid'):
            self.ask_codex(a.pr, full['headRefOid'], full, retry_only=True)  # "Something went wrong": retry

    def ask_codex(self, n, head, full, retry_only=False, col=None, item=None):
        """ "@codex review" for head through the one guarded poster (tangentswarm #63): every
        ask and retry is logged with its head; a skip is a note. A card in Done, Canceled,
        Blocked or Needs Input gets no ask (Codex on PR #92: a late Codex error reply on
        stopped work); ask() itself skips a PR that is not open. A head with the same patch
        as a Codex-clean head gets no ask: the clean result carries forward (tangentswarm #162),
        and the MinBot check and a cascade are queued, the same as for a Codex clean result.
        A rate-limited ask is retried only while the card is still in col or Auto Review
        (Codex on PR #329)."""
        from . import codexrounds
        if col is None:
            item, col = self.card(n)
        if col in (board.DONE, board.CANCELED, board.BLOCKED, board.NEEDS_INPUT):
            return self.note(f"#{n}: no Codex ask for {(head or '')[:8]}: the card is in {col}")
        res = codexrounds.ask(n, head, 'swarm-webhook', full, repo=self.repo, sh=self._sh, dry=self.dry,
                                retry_only=retry_only, sleep=self.gh_sleep,
                                still=board.still_in(self.g, item, (col, board.AUTO_REVIEW)) if item else None)
        if res['kind'] in ('skip', 'limit'):  # 'limit': tangentswarm #183, sent to Needs Input instead
            self.note(f"#{n}: no Codex ask for {(head or '')[:8]}: {res['why']}")
            if res['kind'] == 'skip':
                self.minbot_answered(n, head, full)
            return
        if res['kind'] == 'carry':
            self.note(f"#{n}: no Codex ask for {(head or '')[:8]}: {res['why']}")
            self.ready_draft(n, full)
            self.minbot(n)
            return self.cascade(f'Codex clean carried to #{n}')
        retry = f" ({res['why']}: retry)" if res['kind'] == 'retry' else ''
        self.note(f'#{n}: posted "@codex review" for {head[:8]}{retry}')

    def minbot_answered(self, n, head, full):
        """tangentswarm #625 (platform #125, 2026-12-14): a PR that comes back to Auto Review on a
        head Codex already answered gets no new Codex receipt, and the receipt is what queues
        its MinBot check. Without that check it never waits for the Merging place. So the
        check of that head is queued here, the same as for a receipt. Nothing is queued when
        the read is of another head or a Codex review of the head is still running."""
        from . import codexrounds
        if not head or full.get('headRefOid') != head:
            return False
        if not codexrounds.answered(full) or codexrounds.running(full):
            return False
        self.minbot(n)
        return True

    def do_entered_review(self, a):
        """tangentswarm #625: a card moved into Auto Review (by anyone). Codex sends no new
        receipt for a head it already answered, so the MinBot check of that head is queued
        here. A head with no Codex answer is left to the Codex ask and its receipt. The card
        is read again right before the queue: a card that left Auto Review gets nothing."""
        n = self.pr_of(a.args['node'])
        if not n or getattr(self, 'node_kind', None) != 'PullRequest':
            return self.note('entered_review: not a PR of this board')
        _, col = self.card_direct(n)  # a fresh read: the board cache can lag this move
        if col != board.AUTO_REVIEW:
            return self.note(f"{self.repo}#{n}: card is in {col}, not {board.AUTO_REVIEW}: no MinBot check")
        full = self.pr_full(n)
        head = full.get('headRefOid') or ''
        if full.get('state') not in (None, 'OPEN'):
            return self.note(f"{self.repo}#{n}: the PR is {str(full.get('state')).lower()}: no MinBot check")
        if not self.minbot_answered(n, head, full):
            self.note(f"{self.repo}#{n}: entered {board.AUTO_REVIEW} at {head[:8]} with no Codex answer "
                      "on it: the Codex receipt queues the MinBot check")

    def ready_draft(self, n, full):
        """tangentswarm #486: Codex is clean on the head of PR n (full: its codex_details read).
        A draft of a swarm-flow board (Project 6) gets the done report's hold steps
        (p6merge.ready_draft): a worker that pushed to its draft after a rework round (Codex
        findings, a conflict send-back and rebase), asked Codex itself and ended its turn makes
        no done report, so nothing else marks the PR ready. The step reads the PR and its card
        again itself; a ready PR or another board is left to the MinBot check."""
        head = full.get('headRefOid') or ''
        if not full.get('isDraft') or not head or not board.is_flow_repo(self.repo):
            return
        if self.dry:
            return self.note(f"would run the ready step of draft {self.repo}#{n} at {head[:8]}")
        from . import p6merge
        res = (self.p6ready or p6merge.ready_draft)(self.repo, n, head, gql=self.g['gql'], sh=self._sh)
        if res.get('ready'):
            return self.note(f"{self.repo}#{n}: Codex clean on its draft at {head[:8]}: made ready, "
                             f"in {board.AUTO_REVIEW}, worker parked; " + '; '.join(res.get('notes') or []))
        self.note(f"{self.repo}#{n}: draft not made ready at {head[:8]}: {res.get('why')}")

    def do_ci(self, a):
        from . import advance
        full = self.pr_full(a.pr)
        if a.args.get('sha') != full.get('headRefOid'):
            return self.note(f"#{a.pr}: CI on an older head: skip")
        if a.args.get('conclusion') == 'startup_failure' and self.ci_startup(a.pr, a.args['sha']):
            return None
        runs = (self.check_runs or advance.check_runs)(a.args['sha'], self.repo)
        problem = advance.ci_problem(runs)
        if problem and problem.startswith('CI is still running'):
            return self.note(f"#{a.pr}: {problem}")
        item, col = self.card(a.pr)
        cancelled = advance.cancelled_only(runs) if problem else []
        if cancelled:  # tangentswarm #429: never a "fix CI" brief, a card move or Needs Input
            return self.rerun_cancelled(a.pr, a.args['sha'], cancelled, col)
        if problem and a.args.get('conclusion') == 'success':
            # tangentswarm #258 (platform #759): a success event after a "CI is not green" block
            # re-queues the MinBot check (it reads the runs again and blocks or passes). It never
            # moves the card or relays a "fix CI" brief: the red run's own event does that.
            if col in (board.AUTO_REVIEW, board.READY):
                self.note(f"#{a.pr}: a CI success, but {problem}: no relay; the MinBot check runs again")
                return self.minbot(a.pr)
            return self.note(f"#{a.pr}: a CI success, but {problem}; the card is in {col}: no relay")
        if problem:
            text = (f"Coordinator: #{a.pr}: {problem} (head {a.args['sha'][:8]}). Read the failed job log "
                    f"(gh pr checks {a.pr}), fix the root cause, push. {self.root_cause()}")
            return self.ci_relay_once(a.pr, a.args['sha'], text)
        if col in (board.AUTO_REVIEW, board.READY):  # tangentswarm #154: a Ready fix in place too
            return self.minbot(a.pr)
        if col == board.STAGING:
            return self.cascade(f'CI green on Merging #{a.pr}')
        self.note(f"#{a.pr}: CI green; the card is in {col}: nothing to do")

    def rerun_cancelled(self, n, head, cancelled, col):
        """tangentswarm #429 (platform #759): the only red runs on the head were cancelled. A
        cancelled run is no reason for a "fix CI" brief, an In Progress move or Needs Input: a
        worker cannot fix it, and its question sent #759 to Needs Input. (A newer run of the
        same check that passed already wins in advance.counted_runs.) So each cancelled workflow
        run is rerun once per attempt (rerun_once), and the card stays where it is: the rerun's
        own completed event decides. A card in Done, Canceled or Blocked gets no rerun."""
        if col in (board.DONE, board.CANCELED, board.BLOCKED):
            return self.note(f"#{n}: a cancelled run on {head[:8]}; the card is in {col}: no rerun")
        names = ', '.join(f'"{c.get("name")}"' for c in cancelled)
        by_run = {}
        for c in cancelled:
            if c.get('run_id'):
                by_run.setdefault(c['run_id'], c)
        for rid in by_run:
            self.rerun_once(n, head, rid)
        lost = [f'"{c.get("name")}"' for c in cancelled if not c.get('run_id')]
        if lost:
            self.note(f"#{n}: cancelled {', '.join(lost)} on {head[:8]} is not from a workflow run: no rerun")
        self.note(f"#{n}: only cancelled runs ({names}) on {head[:8]}: no relay, the card stays in {col or 'no column'}")

    def rerun_once(self, n, head, rid, now=time.time):
        """Rerun the cancelled workflow run rid of PR n at head once (tangentswarm #429). The run
        is read again just before the rerun (AGENTS.md class 1): a run that is on another head,
        is not completed or is no longer cancelled (a rerun started) is left alone. So are a run
        whose check no longer counts it (a newer run of the check started or passed, or a real
        failure came: advance.cancelled_only on a fresh read) and a PR whose head moved. A run whose
        attempt is CI_RERUN_MAX or more is not rerun again. The key is the repo, the run id and
        the attempt, claimed under the SEEN lock before the POST, so a duplicate delivery (the
        check_suite and the workflow_run event of one cancel) reruns once; a failed POST releases
        the claim and raises, so a replay tries again (class 3)."""
        if self.dry:
            return self.note(f"#{n}: would rerun the cancelled run {rid} on {head[:8]}")
        w = json.loads(self._sh(['gh', 'api', f'repos/{self.repo}/actions/runs/{rid}']) or '{}')
        if w.get('head_sha') != head or w.get('status') != 'completed' or w.get('conclusion') != 'cancelled':
            return self.note(f"#{n}: run {rid} is {w.get('status')}/{w.get('conclusion')} on "
                             f"{(w.get('head_sha') or '-')[:8]} now: no rerun")
        # Codex on PR #430: a newer run of the same check (started or passed since the check read)
        # does not change this run, but counted_runs then reads the newer one; a new PR head
        # makes this head moot. Read both again: only a run that still counts as cancelled on
        # the PR's current head is rerun.
        from . import advance
        now_head = (self.pr_full(n) or {}).get('headRefOid')
        if now_head != head:
            return self.note(f"#{n}: the head moved to {(now_head or '-')[:8]}: run {rid} on {head[:8]} not rerun")
        fresh = advance.cancelled_only((self.check_runs or advance.check_runs)(head, self.repo))
        if not any(c.get('run_id') == rid for c in fresh):
            return self.note(f"#{n}: run {rid} no longer counts as a cancelled run on {head[:8]} "
                             "(a newer run of its check, or a real failure): no rerun")
        attempt = int(w.get('run_attempt') or 1)
        if attempt >= CI_RERUN_MAX:
            return self.note(f"#{n}: run {rid} was cancelled on attempt {attempt}: not rerun again "
                             f"(SWARM_CI_RERUN_MAX={CI_RERUN_MAX})")
        key = f"{self.repo}:cirerun:{rid}@{attempt}"
        t = now()
        with _lock:
            st = _seen()
            sent = st.setdefault('cirerun', {})
            for k in [k for k, v in sent.items() if t - float(v) >= CI_RERUN_KEEP]:
                del sent[k]
            if key in sent:
                return self.note(f"#{n}: the cancelled run {rid} (attempt {attempt}) was rerun already")
            sent[key] = t
            _save_seen(st)
        try:
            self._sh(['gh', 'api', '-X', 'POST', f'repos/{self.repo}/actions/runs/{rid}/rerun'])
        except BaseException:
            with _lock:
                st = _seen()
                if (st.get('cirerun') or {}).pop(key, None) is not None:
                    _save_seen(st)
            raise
        self.note(f"#{n}: reran the cancelled run {rid} (attempt {attempt}) on {head[:8]}")

    def ci_startup(self, n, head):
        """tangentswarm #163, #165: a run on the head ended in startup_failure, so no test ran
        and it is never "CI green". Read the head's runs again (a late or duplicate event, or
        a re-run that started since): when a workflow's newest run still failed to start, tell
        Michal once per repo, PR and head (no worker relay: a worker cannot fix it) and return
        True. False when every workflow's newest run started: the usual CI path decides."""
        from . import startupfail
        if self.dry:
            self.note(f"#{n}: a startup_failure on {head[:8]}: would read its runs and tell {localcfg.HUMAN} once")
            return True
        try:
            failed, note = startupfail.check(self.repo, n, head, read=self.workflow_runs)
        except Exception as e:
            self.note(f"#{n}: a startup_failure on {head[:8]}, but its runs cannot be read "
                      f"({type(e).__name__}: {str(e)[:120]}): not green; the MinBot check reads them again")
            return True
        if not failed:
            return False
        self.note(f"#{n}: GitHub could not start the checks on {head[:8]}: not green, no relay; {note}")
        return True

    def ci_relay_once(self, n, head, text, now=time.time):
        """tangentswarm #258: one "fix CI" brief per repo, PR and head. A duplicate delivery,
        or a second red job on the same head, gives no second relay or move. The key is claimed
        under the SEEN lock before the relay (two deliveries at once relay once) and is
        released when no worker took the relay, so the next red event tries again."""
        key = f"{self.repo}:cifix:{n}@{head}"
        if not self.dry:
            t = now()
            with _lock:
                st = _seen()
                sent = st.setdefault('cifix', {})
                for k in [k for k, v in sent.items() if t - float(v) >= WAKE_DEDUPE]:
                    del sent[k]
                if key in sent:
                    return self.note(f"#{n}: the CI failure on {head[:8]} was already relayed: no second relay")
                sent[key] = t
                _save_seen(st)
        ok = False
        try:
            ok = self.back_to_work(n, text, 'CI failed')
        finally:
            if not ok and not self.dry:
                with _lock:
                    st = _seen()
                    if (st.get('cifix') or {}).pop(key, None) is not None:
                        _save_seen(st)

    def do_run_alert(self, a):
        """tangentswarm #322: one completed run with no PR on a swarm-flow repo. A failure is
        alerted once (a duplicate or late delivery is not alerted again); a success resolves
        the earlier failures of its workflow on its branch."""
        from . import runalerts
        run = a.args.get('run') or {}
        if self.dry:
            return self.note(f"run {run.get('id')} {run.get('conclusion')}: would run the shared run check")
        res = (self.run_check or runalerts.check)(self.repo, runs=[run], read_live_too=False)
        self.note('run check: ' + runalerts.summary(self.repo, res))

    def do_tip_ci(self, a):
        """tangentswarm #149: a run on a <branch>-vN pre-merge tip has no open PR, so it was
        skipped and nothing woke the fill (2026-11-18: about 80 min with no cascade pass). Map
        it back to the PR whose pre-merge record or pull in flight has this -vN branch or tip
        SHA, and queue a cascade: the cascade reads the tip's runs itself (Flow.tip_tests)."""
        from . import flow
        if not self.platform():
            return self.note(f"{a.args.get('branch')}: a -vN run outside {REPO}: nothing to do")
        n = tip_pr(a.args.get('branch'), a.args.get('base'), a.args.get('sha'),
                   flow.load_premerge(), flow.load_pulls())
        if not n:
            return self.note(f"{a.args.get('branch')}: no pre-merge or pull waits on it: nothing to do")
        a.pr = n
        self.cascade(f"#{n}: tests finished on {a.args.get('branch')} {(a.args.get('sha') or '')[:8]}")

    def do_handoff(self, a):
        """A new head on a non-draft PR in In Progress or past it (or ready_for_review): to
        Auto Review, with "@codex review" once per head (tangentswarm #84, #63). tangentswarm
        #284: the PR read, ready, the comment (REST) and the move try a rate-limited call again
        after each ghretry.BACKOFF delay, so a short GraphQL burst limit does not fail it."""
        from . import ghretry
        item, col = self.card(a.pr)
        if col is None and a.args.get('push'):
            return self.note(f"#{a.pr}: a push with no card: not moved")
        if not item:
            # tangentswarm #573: the PR is not on its repo's board (b4-gd #14 and #15 on Project 8,
            # 2026-12-13: the move got item id None). It is added first, then the status is set.
            # The add reads the card again when GitHub says it is there, so its column counts.
            if self.dry:
                self.note(f"would add #{a.pr} to Project {self.board_.number}: it has no card")
            else:
                item, col = self.add_card(a.pr, f'https://github.com/{self.repo}/pull/{a.pr}')
                self.note(f"#{a.pr} had no card: added to Project {self.board_.number} (item {item}, "
                          f"{col or 'no Status'})")
        if col in (board.NEEDS_INPUT, board.DONE, board.CANCELED, board.BLOCKED):
            self.note(f"#{a.pr}: card in {col}: not moved")
            if col in self.HELD_COLS:
                self.redraft(a.pr)
            return
        full = ghretry.retry(lambda: self.pr_full(a.pr), self.gh_sleep)
        head = full.get('headRefOid')
        if col == board.IN_PROGRESS and a.args.get('push') and full.get('isDraft'):
            # the payload said ready, but the PR is a draft now: a draft in work is the Stop hook's
            return self.note(f"#{a.pr}: a push to a draft PR in In Progress: left to the Stop hook")
        if col == board.IN_PROGRESS:  # tangentswarm #264: exactly one Active issue before Auto Review
            v = self.one_active(a.pr)
            if v and (v['kind'] == 'error' or v.get('incomplete')
                      or v['kind'] in ('two', 'needs_input') and not v.get('done_before')):
                # tangentswarm #407: a fix that did not finish (no Active issue yet) waits too
                return self.note(f"#{a.pr}: not moved to Auto Review: {v['why']}"
                                 + (' (the fix did not finish; the next pass tries again)' if v.get('incomplete') else ''))
        if full.get('isDraft') and not self.dry:
            ghretry.mark_ready(self._sh, self.repo, a.pr, sleep=self.gh_sleep,
                              still=board.still_in(self.g, item, (col, board.AUTO_REVIEW)))
        if col == board.READY and a.args.get('push') and self.platform():
            from . import flow
            if flow.fixing(a.pr):  # tangentswarm #146: a fix in place keeps the card in Ready
                self.ask_codex(a.pr, head, full, col=col, item=item)
                self.cascade(f'#{a.pr} fixed in place in Ready: new head {(head or "")[:8]}')
                return self.note(f"#{a.pr}: new head {(head or '')[:8]} of a fix in place: the card stays in Ready "
                                 "(pre-merging); Codex reviews it")
        if col != board.AUTO_REVIEW:
            self.move(a.pr, item, board.AUTO_REVIEW, retry=True, expect=(col,))
        self.ask_codex(a.pr, head, full, col=col, item=item)
        if col in (board.PRE_MERGE, board.MERGE_QUEUE, board.READY, board.STAGING, board.HUMAN_REVIEW):  # #741, #795
            self.cascade(f'#{a.pr} left {col} with a new head')

    def send_back_revision(self, a):
        """tangentswarm #844 (platform PR #1159): a revision request on a PR in Human Review moves
        its card to In Progress. It sends nothing itself: the move's own event is a reject
        (do_reject), which relays the comments since the head, resumes or starts the worker and
        queues the cascade, as for Michal's hand move. So the worker gets the request once.
        False when the card is not in Human Review: the relay rules of the other columns apply,
        unless it was there when the request was made (left_review: a replay, a late delivery).
        Each read is fresh, never the board cache (AGENTS.md class 1), and an old request moves
        nothing (class 5): one older than the head is answered by that head. A review of an
        older commit (submitted late, so its time says nothing) wakes swarmbot. One older than the
        card's entry into Human Review may be a late delivery of a request that was handled, or
        one that no one handled: swarmbot is woken to look, and the card stays."""
        n, made = a.pr, a.args.get('created')
        item, col = self.card_direct(n)
        if not item or col != board.HUMAN_REVIEW:
            gone = None if a.args.get('in_review') else self.left_review(n, made)
            if gone:
                self.note(f"#{n}: revisions requested in {board.HUMAN_REVIEW}, but {gone}: no second relay")
            return bool(gone)
        if self.stale(n, True, 'revisions requested'):
            return True
        full = self.author_read(n)
        head, seen = full.get('headRefOid') or '', a.args.get('commit')
        if seen and head and seen != head:
            self.wake(n, f"#{n}: revisions requested in a review of {seen[:8]} ({a.args.get('url')}), but the head is "
                         f"{head[:8]} now: not moved; check if the request is still open",
                      key=f"revision:{n}:{a.args.get('url')}")
            return True
        head_at = ((full.get('commits') or {}).get('nodes') or [{}])[0].get('commit', {}).get('committedDate')
        if made and head_at and not _later(made, head_at):
            self.note(f"#{n}: the revision request of {made} is older than the head ({head_at}): not moved")
            return True
        # GitHub leaves a cross-owner card out of the PR's own items: no move time to compare there
        moved = None if not made or boards.cross_owner(self.board_, self.repo) else \
            self.move_superseded(self.repo, n, made, board.HUMAN_REVIEW)
        if moved:
            self.wake(n, f"#{n}: revisions requested at {made} ({a.args.get('url')}), but {moved}: not moved; "
                         "check if the request is still open", key=f"revision:{n}:{a.args.get('url')}")
            return True
        if self.move(n, item, board.IN_PROGRESS, frm=board.HUMAN_REVIEW):
            self.note(f"#{n}: {a.args.get('author')} requested revisions in {board.HUMAN_REVIEW}: sent back; the card "
                      "move relays the request to the worker")
        return True

    def left_review(self, n, made):
        """Why a request made at the ISO time made, while the card of PR n was in Human Review,
        needs no relay now that the card left; or None (Codex on PR #852). Read from GitHub's
        record of the card's moves, so it also holds when our own move raised after GitHub made
        it. The first move after made decides: to In Progress with Michal's login (his, or the
        swarm's own) is a reject, which relays the request; to Ready is a newer approval. A
        move by a bot relays nothing, so the request is still to be relayed."""
        if not made:
            return None
        owner, name = self.repo.split('/')
        d = self.g['gql'](MOVES_Q, owner=owner, name=name, n=int(n))
        pr = ((d or {}).get('repository') or {}).get('pullRequest') or {}
        for m in (pr.get('timelineItems') or {}).get('nodes') or []:
            if (m.get('project') or {}).get('id') != self.board_.id or _later(made, m.get('createdAt')):
                continue
            if board.column({'name': m.get('previousStatus')}) != board.HUMAN_REVIEW:
                return None
            to = board.column({'name': m.get('status')})
            if to == board.IN_PROGRESS and login(m.get('actor')) == MICHAL:
                return f"the card went to {to} at {m.get('createdAt')}: that move relays the request"
            return f"the card was approved at {m.get('createdAt')}" if to == board.READY else None
        return None

    def do_relay(self, a):
        if a.args.get('revision') and self.send_back_revision(a):
            return
        only_answer = a.args.get('answer')  # tangentswarm #1033: a board without staging (flow_answer)
        if a.args.get('in_review') and not only_answer:
            return self.note(f"#{a.pr}: revisions requested while not in {board.HUMAN_REVIEW}: no relay")
        item, col = self.card(a.pr)
        answerer = a.args.get('author') == MICHAL or a.args.get('owner_bot') or only_answer  # tangentswarm #450
        if col == board.NEEDS_INPUT and answerer and not worker_status(a.args.get('body')):
            return self.answer_by_comment(a, item)
        if a.args.get('in_review'):
            return self.note(f"#{a.pr}: revisions requested while not in {board.HUMAN_REVIEW}: no relay")
        if a.args.get('status_reply'):  # tangentswarm #832: an answer only while the card is in Needs Input
            return self.note(f"#{a.pr}: status page reply while in {col}: no relay")
        if only_answer:
            return self.note(f"#{a.pr}: {localcfg.HUMAN}'s comment while in {col}: logged only, its owner bot reads it")
        if answerer and self.answered_with(a.pr, a.args.get('body')):
            # tangentswarm #249: the same answer came on the issue first and revived the worker
            return self.note(f"#{a.pr}: comment while in {col}: the same answer was relayed already")
        if a.args.get('via'):  # a minbot relay out of Needs Input: as before, not relayed
            return self.note(f"#{a.pr}: minbot relay of {localcfg.HUMAN}'s words while in {col}: no relay")
        if a.args.get('owner_bot'):  # tangentswarm #450: an answer only while the card is in Needs Input
            return self.note(f"#{a.pr}: owner bot comment while in {col}: no relay")
        if col in (board.HUMAN_REVIEW, board.NEEDS_INPUT):
            return self.note(f"#{a.pr}: comment while in {col}: waiting for {localcfg.HUMAN}'s card move")
        if col not in (board.IN_PROGRESS, board.AUTO_REVIEW, board.PRE_MERGE, board.MERGE_QUEUE, board.READY,
                       board.STAGING):
            return self.note(f"#{a.pr}: comment while in {col}: no relay")
        text = (f"Coordinator: #{a.pr}: {a.args.get('author')} commented ({a.args.get('url')}): "
                f"{' '.join((a.args.get('body') or '').split())[:600]} {self.root_cause()}")
        self.back_to_work(a.pr, text, f"comment by {a.args.get('author')}", passed_rule=True)

    def do_issue_comment(self, a):
        if (a.args.get('author') == MICHAL or a.args.get('owner_bot')) and not worker_status(a.args.get('body')):
            if self.answer_on_issue(a):  # tangentswarm #450: the owner bot's answer too
                return
        if a.args.get('owner_bot'):
            return self.note(f"issue #{a.pr}: owner bot comment: no Needs Input PR")
        if a.args.get('answer'):  # tangentswarm #1033: a board without staging: never a triage wake
            return self.note(f"issue #{a.pr}: {localcfg.HUMAN}'s comment with no {board.NEEDS_INPUT} card: "
                             "logged only, its owner bot reads it")
        if a.args.get('via'):  # a minbot relay that answers no question: as before, not acted on
            return self.note(f"issue #{a.pr}: minbot relay of {localcfg.HUMAN}'s words: no Needs Input PR")
        item, col = self.card(a.pr)
        if col in (board.TRIAGE, board.BACKLOG, board.INBOX):
            return self.wake(a.pr, f"TRIAGE handoff: {a.args.get('author')} commented on issue #{a.pr} "
                                   f"({col}): {a.args.get('url')}", key=f"triage:{a.pr}:{a.args.get('url')}")
        self.note(f"issue #{a.pr} comment while in {col}: nothing to do")

    def answer_on_issue(self, a):
        """tangentswarm #249: Michal's comment (or minbot's relay of it) on an issue whose open PR
        has its card in Needs Input is his answer, the same as on the PR (answer_by_comment).
        True when such a PR was found. The column is read again for each PR just before the
        relay; the claim per PR makes the same answer on the issue and the PR revive once.
        tangentswarm #1033: on a board without staging the PR can be in another repo of the swarm
        (`Closes OWNER/REPO#N`), and an issue that no open PR closes can wait in Needs Input itself
        (answer_issue_card)."""
        found, prs = False, self.closing_prs(a.pr)
        for repo, n in prs:
            if repo != self.repo and (self.platform() or not self.relays_answers(repo)):
                continue
            with self.in_repo(repo):
                item, col = self.card(n)
                if col != board.NEEDS_INPUT:
                    continue
                found = True
                self.answer_by_comment(Action('relay', n, a.why, dict(a.args)), item)
        if not prs and not self.platform() and board.is_flow_repo(self.repo):
            return self.answer_issue_card(a)
        return found

    @staticmethod
    def relays_answers(repo):
        b = board.for_repo(repo)
        return bool(b and (b.staging or b.swarm_flow))

    @contextlib.contextmanager
    def in_repo(self, repo):
        """The action's repo and board are repo's inside the block (tangentswarm #1033)."""
        was = self.repo, self.board_
        if repo != self.repo:
            self.repo, self.board_ = repo, board.for_repo(repo)
        try:
            yield
        finally:
            self.repo, self.board_ = was

    def closing_prs(self, issue):
        """[(repo, number)] of the open PRs, in any repo, that close issue of this repo (the link
        needs_input and ANSWERS_Q use)."""
        owner, name = self.repo.split('/')
        d = self.g['gql'](f'query{{repository(owner:"{owner}",name:"{name}"){{issue(number:{int(issue)})'
                          '{closedByPullRequestsReferences(first:10,includeClosedPrs:false)'
                          '{nodes{number state repository{nameWithOwner}}}}}}')
        i = ((d or {}).get('repository') or {}).get('issue') or {}
        return [((p.get('repository') or {}).get('nameWithOwner'), p['number'])
                for p in (i.get('closedByPullRequestsReferences') or {}).get('nodes') or []
                if (p.get('state') or 'OPEN') == 'OPEN' and p.get('number')]

    def answer_issue_card(self, a):
        """tangentswarm #1033: an answer on an issue that no open PR closes, on a board without
        staging. When its own card is in Needs Input, the card goes to Active (the working column
        of an issue there) and a worker is started on the issue with the answer. True when the
        card waits in Needs Input. Once per question: the claim also keeps the card move's own
        event (do_answered) quiet. A start that fails gives back the claim and the column, and
        raises, so swarmbot is woken and the next answer or a replay tries again."""
        n = a.pr
        item, col = self.card_direct(n)
        if not item or col != board.NEEDS_INPUT:
            return False
        if a.args.get('status_reply'):  # the page moves this card itself, or leaves it as he chose (#832)
            self.note(f"issue #{n}: status page reply: the page moves the card")
            return True
        from . import tslaunch
        from .stophook import QUESTION_MARK
        owner, name = self.repo.split('/')
        d = self.g['gql'](ISSUE_ASKED_Q, owner=owner, name=name, n=int(n))
        issue = ((d or {}).get('repository') or {}).get('issue') or {}
        if (issue.get('state') or '').upper() != 'OPEN':
            self.note(f"issue #{n}: answered, but it is not open: left alone")
            return True
        asked = max((c.get('createdAt') or '' for c in (issue.get('comments') or {}).get('nodes') or []
                     if QUESTION_MARK in (c.get('body') or '')), default='')
        made = a.args.get('created')
        if made and asked and made <= asked:
            self.note(f"issue #{n}: the comment of {made} is older than the newest question ({asked}): not an answer")
            return True
        if self.dry:
            self.note(f"would move issue #{n} to {board.ACTIVE} and start a worker with the answer")
            return True
        if not self.claim_answer(n):
            self.note(f"issue #{n}: the answer was taken already: no second start")
            return True
        moved = False

        def back():  # Codex on PR #1042: a newer move by a person or another handler stays
            item, col = self.card_direct(n)
            if item and col == board.ACTIVE:
                self.issue_to(dict(item=item, col=col, n=n, repo=self.repo), self.board_, board.NEEDS_INPUT)
            else:
                self.note(f"issue #{n}: the card is in {col or 'no column'} now, not {board.ACTIVE}: not moved back")
        try:
            item, col = self.card_direct(n)  # again: the question read and the claim came between
            if not item or col != board.NEEDS_INPUT:
                self.release_answer(n)
                self.note(f"issue #{n}: the card is in {col or 'no column'} now, not {board.NEEDS_INPUT}: "
                          "not moved, no worker start")
                return True
            self.issue_to(dict(item=item, col=col, n=n, repo=self.repo), self.board_, board.ACTIVE)
            moved = True
            if (self.repo, int(n)) in tslaunch.in_flight():
                self.note(f"issue #{n}: answered; a worker start is on its way already: {board.ACTIVE}")
                return True
            # The launcher does not read the issue's column, so a newer hold must stop the start here.
            # Needs Input is let through: a read right after the move can still show the old column.
            _, col = self.card_direct(n)
            if col not in (board.ACTIVE, board.NEEDS_INPUT):
                self.release_answer(n)
                self.note(f"issue #{n}: the card was moved to {col or 'no column'} meanwhile: no worker start")
                return True
            tslaunch.queue(self.repo, n, issue.get('title') or '', brief=self.answer_text_for(a))
        except BaseException:
            self.release_answer(n)
            if moved:
                self.back_to_needs_input(back, n)
            raise
        self.note(f"issue #{n}: answered: {board.ACTIVE}, and a worker start is queued with the answer")
        return True

    def back_to_needs_input(self, move, n):
        """Undo the move of an answered card whose worker start failed (tangentswarm #1033). A failed
        undo is a note: the first error is the one to report."""
        try:
            move()
        except Exception as e:
            self.note(f"#{n}: not moved back to {board.NEEDS_INPUT} ({type(e).__name__}: {str(e)[:120]})")

    def closing_issues(self, n):
        """The issues PR n closes, with their repository (a cross-repo "Fixes o/r#17" is
        another repo's issue 17, not this repo's). tangentswarm #968: also the card and the labels
        of each issue, in the same query (linked_card, no_done_labels). When GitHub refuses
        those (an issue of a repo or a project that the App cannot read), the plain list."""
        from . import gqlmeter
        owner, name = self.repo.split('/')
        head = f'query{{repository(owner:"{owner}",name:"{name}"){{pullRequest(number:{int(n)})'
        try:
            d = self.g['gql'](head + '{closingIssuesReferences(first:20){nodes{' + LINKED_FIELDS + '}}}}}')
        except Exception as e:
            if gqlmeter.limited(e):
                raise
            d = self.g['gql'](head + '{closingIssuesReferences(first:20){nodes{number repository{nameWithOwner}}}}}}')
        pr = ((d or {}).get('repository') or {}).get('pullRequest') or {}
        return (pr.get('closingIssuesReferences') or {}).get('nodes') or []

    def pr_of(self, node):
        """The number of a card's PR or issue, only when it is in one of its board's repos
        (else None); the action's repo becomes that repo."""
        d = self.g['gql']('query($id:ID!){node(id:$id){__typename ...on PullRequest{number repository{nameWithOwner}} '
                          '...on Issue{number repository{nameWithOwner}}}}', id=node)
        nd = (d or {}).get('node') or {}
        repo = (nd.get('repository') or {}).get('nameWithOwner')
        # tangentswarm #594: the action has the project's number only. The card's repo picks the
        # part of the project (Project 4: the staging board, or its flow part), so every step
        # after this one runs that part's flow.
        part = board.part_for(self.board_, repo)
        if part is None:
            return None
        self.board_ = part
        self.repo, self.node_kind = repo, nd.get('__typename')
        return nd.get('number')

    def pr_full(self, n):
        """The PR's head, draft state, comments and reviews: hr-gate's read for platform, the
        CODEX_FIELDS read for another repo (hr-gate knows only platform)."""
        if self.platform():
            return self.g['fetch'](n, refresh=True)
        from . import advance
        return advance.codex_details(self.g['gql'], n, self.repo)

    def comments_since_head(self, n, before=None, anyone=False, answers=False, revisions=False):
        """Michal's comments on PR n after its head commit (anyone: every author but the swarm's
        own text and Codex). before: an ISO time (the card move); tangentswarm #210: only the
        comments posted before the move reach the worker. Both read the comments with
        their author's type (author_read): an app's GraphQL login has no "[bot]" suffix
        (Codex on PR #233), and the platform read (hr-gate fetch) does not give the type.
        Michal's comments need it too: a minbot relay of his words counts only with the
        author type Bot (tangentswarm #249; Codex on PR #303). answers (tangentswarm #450):
        the board owner bot's answers count too (answer_said). revisions (tangentswarm #844): the
        owner bot's revision requests count too (revision_said), and so do the reviews."""
        full = self.author_read(n)
        head_at = ((full.get('commits') or {}).get('nodes') or [{}])[0].get('commit', {}).get('committedDate', '')
        said = (full.get('comments') or {}).get('nodes') or []
        if revisions:
            def text(r):  # a review of an older commit says so: its points may be fixed already
                oid = (r.get('commit') or {}).get('oid')
                old = f"(review of the older commit {oid[:8]}) " if oid and oid != full.get('headRefOid', oid) else ''
                return old + (r.get('body') or '(changes requested: see the inline comments)')
            said = sorted(said + [dict(r, createdAt=r.get('submittedAt'), body=text(r))
                                  for r in (full.get('reviews') or {}).get('nodes') or []
                                  if (r.get('body') or '').strip() or r.get('state') == 'CHANGES_REQUESTED'],
                          key=lambda c: c.get('createdAt') or '')

        def counts(c):
            if anyone:
                return bare_login(c.get('author')) not in NOT_REVIEWERS
            return (answer_said(c, self.repo) if answers else michal_said(c)) or \
                (revisions and revision_said(c, self.repo))
        return [c for c in said if counts(c) and (c.get('createdAt') or '') > head_at and not ours(c.get('body'))
                and (not before or (c.get('createdAt') or '') <= before)]

    def author_read(self, n):
        """PR n's last commit time and its last comments, each author with __typename (Bot or
        User), in one GraphQL read of this PR's repo."""
        owner, name = (self.repo or REPO).split('/')
        d = self.g['gql'](SENDBACK_Q, owner=owner, name=name, n=int(n))
        return ((d or {}).get('repository') or {}).get('pullRequest') or {}

    def issue_answers(self, n):
        """Michal's comments on the issues PR n closes, after the last needs_input question
        there (needs_input posts the question on the ticket, so he answers there).
        tangentswarm #450: the board owner bot's answers there count too (answer_said)."""
        from .stophook import QUESTION_MARK
        owner, name = self.repo.split('/')  # tangentswarm #105: this PR's repo, not always platform
        try:  # Codex on PR #51: a failed read must never stop the resume
            d = self.g['gql'](ANSWERS_Q, owner=owner, name=name, n=int(n))
        except Exception as e:
            self.note(f"#{n}: the answer on the ticket was not read ({type(e).__name__}: {str(e)[:120]})")
            return []
        pr = ((d or {}).get('repository') or {}).get('pullRequest') or {}
        out = []
        for i in (pr.get('closingIssuesReferences') or {}).get('nodes') or []:
            cs = (i.get('comments') or {}).get('nodes') or []
            asked = [k for k, c in enumerate(cs) if QUESTION_MARK in (c.get('body') or '')]
            if asked:
                out += [c for c in cs[asked[-1] + 1:] if answer_said(c, self.repo)]  # #249, #450
        return out

    def do_ready(self, a):
        """tangentswarm #208: the card entered Ready: wake its board's owner bot for the PR's
        head (readywake). An issue card, or a PR of another repo, wakes nobody."""
        from . import readywake
        d = self.g['gql']('query($id:ID!){node(id:$id){__typename ...on PullRequest{number headRefOid '
                          'repository{nameWithOwner}}}}', id=a.args['node'])
        nd = (d or {}).get('node') or {}
        repo = (nd.get('repository') or {}).get('nameWithOwner')
        part = board.part_for(self.board_, repo)  # tangentswarm #594: as pr_of
        if nd.get('__typename') != 'PullRequest' or part is None:
            return self.note('ready: not a PR of this board: no wake')
        self.board_ = part
        self.repo = repo
        if a.args.get('approved') and not self.dry:  # tangentswarm #212: the merge needs this record
            from . import readymerge
            readymerge.note_approved(repo, nd.get('number'), nd.get('headRefOid'))
            self.note(f"{repo}#{nd.get('number')}: approved at {(nd.get('headRefOid') or '')[:8]} "
                      "(the card moved from Human Review to Ready)")
            self.unlabel_approved(repo, nd.get('number'), a.args.get('at') or '')
        self.note(readywake.wake(self.board_.number, repo, nd.get('number'), nd.get('headRefOid'), dry=self.dry))

    def drop_done_labels(self, n, kind, repo=None, replay=False):
        """tangentswarm #787: remove the fast-track, blocked and slow-track labels of repo#n when
        it is done now: a merged PR, or an issue closed as completed (donelabels.drop reads it
        again first, so an open item keeps them). kind: donelabels.ISSUE or donelabels.PR.
        replay: a rate limit or a transient error is raised, so the delivery is held and
        replayed; else it is an error line, and the column sweep tries again later."""
        from . import donelabels, gqlmeter, proc
        repo = repo or self.repo
        if self.dry:
            return self.note(f"would remove the Done labels of {repo}#{n} when it is done")
        try:
            removed, why = donelabels.drop(self.g['gql'], self._sh, repo, n, kind)
        except Exception as e:
            if replay and (gqlmeter.limited(e) or proc.transient(e)):
                raise
            self.errors.append(f"{repo}#{n}: the Done labels were not removed: {type(e).__name__}: {str(e)[:200]}")
            return
        if removed:
            self.note(f"{repo}#{n} is done: {', '.join(removed)} removed")

    def do_done_labels(self, a):
        """tangentswarm #787: a card came into Done (by anyone's move, also the swarm's own): its
        item loses the Done labels when it is done now (drop_done_labels)."""
        from . import donelabels
        n = self.pr_of(a.args['node'])
        kind = {'Issue': donelabels.ISSUE, 'PullRequest': donelabels.PR}.get(getattr(self, 'node_kind', None))
        if not n or not kind:
            return self.note('done_labels: not an issue or PR of this board')
        self.drop_done_labels(n, kind, replay=True)

    def unlabel_approved(self, repo, n, at=''):
        """tangentswarm #472: a move from Human Review to Ready removes the human-review
        label from PR n and from every issue it closes, so a later head routes Merging -> Ready
        with no second Human Review stop. tangentswarm #487: whoever made the move (Michal or
        a bot). Only that move calls this (the approved path of do_ready); the swarm's own
        tools never make it (#210). at: the time of the move.
        Codex on PR #473: a late or replayed approval removes nothing when the card is no
        longer in Ready, or its Status changed after at (he moved it again), and it keeps a
        label he put back after at (boards.drop_review_label). A rate limit or a transient
        error, of a read or of a removal that did not take, is raised, so the action is held
        and replayed; another failure is an error, and the owner bot wake still runs."""
        from . import gqlmeter, proc
        retry = lambda e: gqlmeter.limited(e) or proc.transient(e)
        try:
            why = self.approval_superseded(repo, n, at)
            if why:
                return self.note(f"{repo}#{n}: the {board.HUMAN_REVIEW_LABEL} label is not removed: {why}")
            removed, failed, kept, errs = self.once(
                'unlabel', n, lambda: boards.drop_review_label(self.g['gql'], self._sh, repo, n, since=at or None),
                done=lambda r: not r[1], skipped=([], [], [], []))
        except Exception as e:
            if retry(e):
                raise
            self.errors.append(f"{repo}#{n}: the {board.HUMAN_REVIEW_LABEL} label was not removed: "
                               f"{type(e).__name__}: {str(e)[:200]}")
            return
        if removed:
            self.note(f"{repo}#{n}: approved: the {board.HUMAN_REVIEW_LABEL} label is removed from "
                      f"{', '.join(removed)}")
        if kept:
            self.note(f"{repo}#{n}: the {board.HUMAN_REVIEW_LABEL} label was added again after the move: "
                      f"kept on {', '.join(kept)}")
        for e in errs:
            if retry(e):
                raise e
        if failed:
            self.errors.append(f"{repo}#{n}: the {board.HUMAN_REVIEW_LABEL} label is still on {', '.join(failed)}")

    def approval_superseded(self, repo, n, at):
        """Why the approval of PR n (the move to Ready at the ISO time at) no longer
        stands, read now from the card itself; or None. The card is not in Ready on this
        board, or its Status changed after at."""
        return self.move_superseded(repo, n, at, board.READY)

    def move_superseded(self, repo, n, at, want):
        """Why the move of PR n to column want at the ISO time at no longer stands, read now
        from the card itself (STATUS_AT_Q); or None. The card is not in want on this board, or
        its Status changed after at (a newer move: AGENTS.md classes 1 and 5)."""
        owner, name = repo.split('/')
        d = self.g['gql'](STATUS_AT_Q, owner=owner, name=name, n=int(n))
        node = (((d or {}).get('repository') or {}).get('pullRequest') or {})
        for it in (node.get('projectItems') or {}).get('nodes') or []:
            if ((it.get('project') or {}).get('id')) == self.board_.id:
                st = it.get('fieldValueByName') or {}
                col = board.column(st)
                if col != want:
                    return f"the card is in {col} now, not in {want}"
                if at and _later(st.get('updatedAt'), at, slack=STATUS_SLACK):
                    return f"the card moved again at {st.get('updatedAt')}, after the move at {at}"
                return None
        return 'the card is not on the board now'

    def do_reject(self, a):
        n = self.pr_of(a.args['node'])
        if not n:
            return self.note('reject: not a PR')
        self.note_sendback(n, 'reject', a)
        self.draft(n)
        # tangentswarm #105: a Project 6 PR goes to its live worker too (to_worker, #99)
        cs = self.comments_since_head(n, before=a.args.get('at'), revisions=True)
        bodies = [' '.join((c.get('body') or '').split()) for c in cs]
        said = ' | '.join(b[:400] for b in bodies)
        if any(len(b) > 400 for b in bodies):  # tangentswarm #844: the six decisions on #1159 were longer
            said += (f" [the relay keeps only the start: read each whole comment and review on the PR: "
                     f"gh pr view {n} -R {self.repo} --comments]")
        why = None if said else self.swarm_reason(n)
        if why:
            text = (f"Coordinator: #{n}: it is back in In Progress from Human Review: {why}. "
                    f"{self.root_cause()}{self.codex_passed(n)}")
        else:
            text = (f"Coordinator: #{n}: {localcfg.HUMAN} sent it back from Human Review: {said or '(no comment: see the PR)'} "
                    f"{self.root_cause()}{self.codex_passed(n)}")
        ok, note = self.to_worker(n, text)
        if not ok:
            if self.start_worker(n, 'reject', text, 'from Human Review', a, localcfg.HUMAN):
                return
            return self.wake(n, f"#{n} rejected; no worker could take it ({note})", key=f'reject:{n}')
        self.note(f"#{n}: {localcfg.HUMAN}'s rejection relayed ({note})")

    def start_worker(self, n, kind, text, why, a, by):
        """tangentswarm #691 (methodology #409): the relay of a send-back to In Progress found
        no Claude. A Project 6 PR with no live Claude and no parked session gets a worker
        started on the PR, with the relay text as its brief (boardflow.rework_start, as for an
        Auto Review rework bounce). The PR and its card are read again first (AGENTS.md classes
        1 and 5): an open PR whose card is still in In Progress, with no Status change after
        this move (move_superseded; Codex on PR #694: a late delivery of an older send-back
        would start a worker on old feedback), on its head now. Once per repo, PR,
        head and move (the move's time in the key: a duplicate delivery starts no second
        worker, and a later send-back of the same head gets its own). True when a worker is
        started or on its way: then no swarmbot wake. Never raises: a failed read or start is
        False, and the caller wakes swarmbot as before."""
        if self.platform() or self.dry or getattr(self, 'node_kind', None) == 'Issue':
            return False
        import types
        from . import boardflow, noissue
        try:
            pr = self.pr_full(n) or {}
            if (pr.get('state') or 'OPEN') != 'OPEN':
                self.note(f"{self.repo}#{n}: no worker start: the PR is {(pr.get('state') or '?').lower()}")
                return False
            gone = self.move_superseded(self.repo, n, a.args.get('at'), board.IN_PROGRESS)
            if gone:
                self.note(f"{self.repo}#{n}: no worker start for this move: {gone}")
                return False
            head = pr.get('headRefOid') or ''
            if not head:
                return False
            status, _ = boardflow.rework_start(
                types.SimpleNamespace(out=self.note), self.repo, n, pr.get('headRefName') or '', head,
                f"{kind}:{a.args.get('at') or ''}", text, why, no_issue=noissue.exempt(pr), by=by)
        except Exception as e:
            self.note(f"{self.repo}#{n}: the worker start failed ({type(e).__name__}: {str(e)[:160]})")
            return False
        return status in boardflow.STARTED

    def note_sendback(self, n, kind, a):
        """tangentswarm #275: one 'sendback' event row for a PR the card move sent back to In
        Progress (kind 'reject': from Human Review; 'sendback': from Ready). The card has moved
        already, so board.move_card writes no row for it; swarm-agents report counts this row as
        rework. Keyed by repo and PR. A duplicate delivery writes a second row: the report counts
        a PR as reworked once, so it does no harm. An issue card and a dry run write nothing."""
        if getattr(self, 'node_kind', None) != 'PullRequest' or self.dry:
            return
        from .workeragent import SENDBACK
        eventdb.log_event(SENDBACK, source='webhook', action=kind, pr=n, repo=self.repo,
                          detail={'at': a.args.get('at'), 'board': self.board_.number})

    def swarm_reason(self, n):
        """tangentswarm #157 (platform #591): the reason the swarm recorded (movewhy) when it
        moved PR n back to In Progress itself, for the PR's current head; or None. A failed
        head read gives None: the relay then says there is no comment, as before."""
        from . import movewhy
        try:
            head = (self.pr_full(n) or {}).get('headRefOid')
        except Exception:
            return None
        return movewhy.reason(self.repo, n, head=head) if head else None

    def do_sendback(self, a):
        """tangentswarm #210: the board owner bot sent the PR back from Ready (it comments
        first, then moves). Relay its comments since the head and before the move to the
        worker. A comment the comment relay already sent (comment_relayed) is not sent again.
        No such comment: the move is the swarm's own (it relayed its own reason).
        tangentswarm #531: the plain Ready merge sends a PR back when a test run on its head
        failed (readymerge.CI_RED). That relay says that CI failed and where the whole comment
        with the failing log is (the relay keeps only the start of a comment). It never has
        the "Codex passed" rule: red CI is a fix on this PR, never a feature request."""
        n = self.pr_of(a.args['node'])
        if not n:
            return self.note('sendback: not a PR')
        self.note_sendback(n, 'sendback', a)
        cs = [c for c in self.comments_since_head(n, before=a.args.get('at'), anyone=True)
              if not comment_relayed(self.repo, c)]
        if not cs:
            return self.note(f"#{n}: Ready -> In Progress with no bot comment since the head: the swarm's own "
                             "move, or the comment relay already sent it; no relay")
        self.draft(n)
        said = ' | '.join(f"{login(c.get('author'))}: " + ' '.join((c.get('body') or '').split())[:400] for c in cs)
        from .readymerge import CI_RED
        if any(CI_RED in (c.get('body') or '') for c in cs):
            text = (f"Coordinator: #{n}: the tests failed on the head at the Ready merge, so it is back in In "
                    f"Progress. Fix them on this PR: {said} [the relay keeps only the start: the whole comment, "
                    f"with the end of the failing log, is on the PR: gh pr view {n} -R {self.repo} --comments] "
                    f"{self.root_cause()}")
        else:
            text = (f"Coordinator: #{n}: the board owner bot sent it back from Ready: {said} "
                    f"{self.root_cause()}{self.codex_passed(n)}")
        ok, note = self.to_worker(n, text)
        if not ok:
            if self.start_worker(n, 'sendback', text, 'from Ready', a,
                                 'The board owner bot'):
                return
            return self.wake(n, f"#{n} sent back from Ready; no worker could take it ({note})", key=f'sendback:{n}')
        self.note(f"#{n}: the owner bot's send-back relayed ({note})")

    def do_park(self, a):
        """tangentswarm #219: the card left In Progress: park its worker session (the spool op
        'park' waits for the Claude to be idle, outside this thread)."""
        n = self.pr_of(a.args['node'])
        if not n or getattr(self, 'node_kind', None) != 'PullRequest':
            return self.note('park: not a PR of this board')
        if self.board_ is board.DEFAULT:  # tangentswarm #594: the action was made for the flow part
            return self.note(f"park: {self.repo}#{n} is on the staging board: the cascade parks its worker")
        self.queue_park(n, 'park', f"its card moved to {a.args.get('to')}")

    def do_unpark(self, a):
        """tangentswarm #219: the card is back in In Progress: resume its parked worker session.
        A relay of the same move (reject, answered, sendback) also resumes it before it sends."""
        n = self.pr_of(a.args['node'])
        if not n or getattr(self, 'node_kind', None) != 'PullRequest':
            return self.note('unpark: not a PR of this board')
        if self.board_ is board.DEFAULT:  # tangentswarm #594: the action was made for the flow part
            return self.note(f"unpark: {self.repo}#{n} is on the staging board: the cascade resumes its worker")
        self.queue_park(n, 'wake', 'its card is back in In Progress')

    def queue_park(self, n, mode, why):
        from . import parking, spool
        if self.dry:
            return self.note(f"would {mode} the worker session of {self.repo}#{n}")
        parking.intend(self.repo, n, mode)  # first: a park that waits stops at a wake
        if mode == 'wake':
            from . import tslaunch
            rec = tslaunch.held_pr(self.repo, n)
            if rec:  # tangentswarm #388: no session was ever started, so a wake could never fire
                return self.note(f"{self.repo}#{n}: no wake: its first start is held ({rec.get('why')}); "
                                 "the held launch starts its worker when a slot is free")
        branch = self.head_branch(n)
        self.once(mode, n, lambda: (self.park_queue or spool.submit)('park', str(Path.home()), mode=mode, repo=self.repo,
                                                                      pr=n, branch=branch, why=why))
        self.note(f"{self.repo}#{n}: queued the {mode} of its worker session ({why})")

    unlabeled = None  # tangentswarm #465: blocked.unlabeled; tests set a fake

    def do_unblocked(self, a):
        """tangentswarm #465: a person removed the `blocked` label: the hold is lifted, and the
        card gets the lift's next step (blocked.unlabeled reads the item again first)."""
        from . import blocked
        if self.dry:
            return self.note(f"would run the unblock step of {self.repo}#{a.pr}")
        self.note((self.unlabeled or blocked.unlabeled)(self.repo, a.pr, a.args.get('stamp') or ''))

    hold_backlog = None  # tangentswarm #898: blocked.hold_backlog; tests set a fake

    def do_backlog_hold(self, a):
        """tangentswarm #898: an item got the `blocked` label or came into Backlog. When it is in
        Backlog now and is blocked (the label, or an open native blocker), its card goes to
        Blocked. blocked.hold_backlog reads the item again first, under its lock, so a late or
        repeated event changes nothing. A failure is an error of this action; the sweep of
        swarm-promoted looks again within blocked.SWEEP_EVERY s."""
        from . import blocked
        n = a.pr or self.pr_of(a.args['node'])
        if not n:
            return self.note('backlog_hold: not an issue or PR of this board')
        if self.dry:
            return self.note(f"would move {self.repo}#{n} {board.BACKLOG} -> {board.BLOCKED} if it is blocked")

        def move(repo, x, kind, card, to, frm):
            board.move_card(self.g, card, to, self._sh, n=x, b=self.board_, repo=repo, kind=kind, frm=frm)
        r = (self.hold_backlog or blocked.hold_backlog)(self.repo, n, gql=self.g.get('gql'), sh=self._sh, move=move)
        if r['state'] == 'error':
            raise RuntimeError(r['why'])
        self.note(r['why'])

    link_comment = None  # tangentswarm #1039: blocked.link_comment; tests set a fake

    def do_blocked_link(self, a):
        """tangentswarm #1039: an item with the `blocked` label and a `Blocked by:` comment gets the
        native link. blocked.link_comment reads the item again first, under its lock, so a late or
        repeated event makes nothing twice. A failure is an error of this action; the sweep of
        swarm-promoted tries again within blocked.SWEEP_EVERY s."""
        from . import blocked
        if self.dry:
            return self.note(f"would make the native \"Blocked by\" link of {self.repo}#{a.pr} from its comment")
        r = (self.link_comment or blocked.link_comment)(self.repo, a.pr, gql=self.g.get('gql'), sh=self._sh)
        self.note(r['why'])

    def do_answered(self, a):
        n = self.pr_of(a.args['node'])
        backlog = bool(a.args.get('backlog'))
        if backlog and n:
            # tangentswarm #432: a card that waits only on unlanded tickets is held, not answered
            why = self.blocked_why(n)
            if why:
                return self.hold_blocked(n, why)
        if backlog and (not n or getattr(self, 'node_kind', None) == 'Issue'):
            # tangentswarm #203: an issue card is queued work; the fill launches it from Backlog
            return self.note(f"Needs Input -> Backlog on issue {'#' + str(n) if n else a.args['node']}: "
                             "it waits in Backlog for the fill")
        if not n:
            return self.wake(0, 'Needs Input answered on an issue with no PR: TRIAGE handoff', key=f"answered:{a.args['node']}")
        def text():
            self.draft(n)
            # tangentswarm #105: a Project 6 PR goes to its live worker too (to_worker, #99)
            cs = self.comments_since_head(n, answers=True)  # tangentswarm #450
            said = ' | '.join(' '.join(said_text(c.get('body')).split())[:600]
                              for c in cs + self.issue_answers(n)) or '(see the issue)'
            return f"Coordinator: #{n}: {localcfg.HUMAN} answered: {said} Build it, then push."
        ok, note = self.deliver_answer(n, text)
        if ok is None:  # tangentswarm #176: his comment (or a first move) revived it already
            self.note(f"#{n}: the answer was relayed already: no second revive")
            if backlog:  # Codex on PR #375: a move that failed after the relay is tried again
                self.backlog_to_work(n)
            return
        if not ok:
            return self.wake(n, f"#{n} answered; no worker could take it ({note})", key=f'answered:{n}')
        self.note(f"#{n}: {localcfg.HUMAN}'s answer relayed ({note})")
        if backlog:
            self.backlog_to_work(n)

    open_blockers = None  # tangentswarm #432: blockers.open_blockers(repo, n, max_age=0); tests set a fake

    def blocked_why(self, n):
        """tangentswarm #432 (Michal 2026-12-08 12:02 PM ET): why item n of the action's repo
        waits only on unlanded tickets, else ''. It does when it, or an issue its PR closes,
        has the `blocked` label or an open native blocker (blockers.py). Every read is fresh:
        the hold is decided right before the action. A failed read raises, so the action
        fails: nothing is relayed and nothing is moved, and a replay decides again."""
        from . import blockers
        owner, name = self.repo.split('/')
        self.blocked_issue = None
        d = self.g['gql'](BLOCKED_HOLD_Q, owner=owner, name=name, n=n)
        node = ((d or {}).get('repository') or {}).get('issueOrPullRequest') or {}
        items = [(self.repo, n, node)] + [
            ((i.get('repository') or {}).get('nameWithOwner') or self.repo, i.get('number'), i)
            for i in (node.get('closingIssuesReferences') or {}).get('nodes') or [] if i.get('number')]
        for repo, x, it in items:
            if BLOCKED_LABEL in {(l or {}).get('name') for l in (it.get('labels') or {}).get('nodes') or []}:
                return f"{repo}#{x} has the `{BLOCKED_LABEL}` label"
        if not blockers.enabled():
            return ''
        read = self.open_blockers or (lambda repo, x: blockers.open_blockers(repo, x, max_age=0))
        for repo, x, _ in items:
            got = read(repo, x)
            if got:
                # tangentswarm #590: the issue with the open link gets the label too (hold_blocked)
                self.blocked_issue = (repo, int(x))
                return f"{repo}#{x} is blocked by {', '.join(got)} (still open)"
        return ''

    blocked_issue = None  # tangentswarm #590: the (repo, n) whose open native blocker blocked_why found

    def hold_blocked(self, n, why):
        """tangentswarm #432: Michal moved card n from Needs Input to Backlog, but it waits only
        on unlanded tickets, so the move is a hold, not an answer. Nothing is relayed: the
        worker is not resumed (a Project 6 worker session is parked), the item gets the
        `blocked` label, and the card goes to Blocked. The unblock step (#431) takes it back
        to the flow when its last blocker lands. The column is read again from the item first,
        before any step (Codex on PR #437: a late delivery must not park a worker that his newer
        move to In Progress resumed): a card that left Backlog since is left alone."""
        self.note(f"{self.repo}#{n}: Needs Input -> Backlog is a hold, not an answer: {why}")
        item, col = self.card_direct(n)
        if not item or col != board.BACKLOG:
            return self.note(f"#{n}: the card is in {col or 'no column'} now, not {board.BACKLOG}: not moved, "
                             "nothing parked")
        if self.board_ is not board.DEFAULT and getattr(self, 'node_kind', None) == 'PullRequest':
            self.queue_park(n, 'park', f"its card waits in {board.BLOCKED} for its blockers")
        if not self.board_.option.get(board.BLOCKED):
            return self.note(f"{self.repo}#{n}: board {self.board_.number} has no {board.BLOCKED} column: "
                             f"the card stays in {board.BACKLOG}")
        # tangentswarm #590, rule 1: a PR has the label only when its issue has it. The issue with
        # the open "Blocked by" link (blocked_why) gets the label first, then the item.
        first, self.blocked_issue = self.blocked_issue, None
        for repo, x in ([first] if first and first != (self.repo, int(n)) else []) + [(self.repo, int(n))]:
            if self.dry:
                self.note(f"would add the {BLOCKED_LABEL} label to {repo}#{x}")
            else:
                self._sh(['gh', 'api', '-X', 'POST', f'repos/{repo}/issues/{x}/labels', '-f', f'labels[]={BLOCKED_LABEL}'])
        self.move(n, item, board.BLOCKED, frm=board.BACKLOG)

    def backlog_to_work(self, n):
        """tangentswarm #203: the worker of PR n has Michal's answer (his Needs Input -> Backlog
        move), so the card goes to In Progress, where a working PR belongs. The column is read
        again from the item itself first, never from the board cache (Codex on PR #375: the
        cache can lag a newer move): a card that left Backlog since (his next move, a replay)
        stays put. A replay of the answer runs this again, so a move that failed is retried."""
        item, col = self.card_direct(n)
        if not item or col != board.BACKLOG:
            return self.note(f"#{n}: the card is in {col or 'no column'} now, not {board.BACKLOG}: not moved")
        self.move(n, item, board.IN_PROGRESS, frm=board.BACKLOG)

    def answer_by_comment(self, a, item):
        """tangentswarm #176 (Michal 2026-12-01 2:36 PM ET): his comment on a PR whose card is in
        Needs Input is his answer: the worker gets that comment, and the card goes to In Progress
        (a draft). The card move this makes does not revive the worker a second time.
        tangentswarm #450 (Codex on PR #455): a comment that is not newer than the newest
        question (a late or replayed delivery of an answer to an older question) answers
        nothing: no relay, no move. The question is read fresh; a failed read raises, so
        nothing is relayed or moved, and a replay decides again."""
        n = a.pr
        stale = self.older_than_question(n, a.args.get('created'))
        if stale:
            return self.note(stale)
        # tangentswarm #1033: a board without staging starts a worker when none is left
        start = {} if self.platform() else dict(start=lambda text: self.start_answered(n, a, text))
        ok, note = self.deliver_answer(n, lambda: self.answer_text_for(a), body=a.args.get('body'), **start)
        if ok is None:
            return self.note(f"#{n}: comment while in {board.NEEDS_INPUT}: the answer was relayed already")
        if not ok:
            return self.wake(n, f"#{n} answered by a comment; no worker could take it ({note})", key=f'answered:{n}')
        # the worker has the answer: the claim stays even if this move fails (no second revive).
        # The column is read again from the item itself just before the move, never from the
        # board cache (Codex on PR #351, as for #375): a newer move of his can wait behind this
        # handler, and the cache still says Needs Input. The move also makes the PR a draft (#95).
        item, col = self.card_direct(n)
        if not item or col != board.NEEDS_INPUT:
            self.note(f"#{n}: the card is in {col or 'no column'} now, not {board.NEEDS_INPUT}: not moved")
        else:
            self.move(n, item, board.IN_PROGRESS, frm=board.NEEDS_INPUT)
        self.note(f"#{n}: the owner bot's comment relayed as its answer ({note})" if a.args.get('owner_bot')
                  else f"#{n}: {localcfg.HUMAN}'s comment relayed as his answer ({note})")

    def answer_text_for(self, a):
        """The line that gives the answer of comment action a to a worker."""
        said = ' '.join(said_text(a.args.get('body')).split())
        if len(said) > 600:
            said = said[:600] + ' [cut: read the whole comment at the link]'
        who = localcfg.HUMAN
        if a.args.get('owner_bot'):  # tangentswarm #450
            who = f"the owner bot {a.args.get('author')}"
        elif a.args.get('answer') and OWNER_BOT_ANSWER_RE.match(said):
            who = f"{localcfg.HUMAN} or the board's owner bot"  # #1033: one login; the text names the author
        return f"Coordinator: #{a.pr}: {who} answered ({a.args.get('url')}): {said} Build it, then push."

    def start_answered(self, n, a, text):
        """tangentswarm #1033: (ok, note): PR n of a board without staging is answered and no Claude
        took the answer. With no live Claude and no parked session, a worker is started on the PR
        with the answer as its brief (boardflow.rework_start, as for a send-back, #691). The card
        goes to In Progress first: the launcher starts nothing on a card in Needs Input. A start
        that fails moves it back, so the question still waits. Never on a manager board (#1022)."""
        from . import boardflow, noissue
        import types
        if self.dry or not board.is_flow_repo(self.repo):
            return False, 'no worker start on this board'
        pr = self.pr_full(n) or {}
        head, branch = pr.get('headRefOid') or '', pr.get('headRefName') or ''
        if (pr.get('state') or 'OPEN') != 'OPEN' or not head or not branch:
            return False, 'the PR is not open, or its head is not known'
        if boardflow.has_worker(self.repo, n, branch):
            return False, 'its worker is there, but did not take it'
        item, col = self.card_direct(n)
        if not item or col != board.NEEDS_INPUT:
            return False, f"the card is in {col or 'no column'} now"
        if not self.move(n, item, board.IN_PROGRESS, frm=board.NEEDS_INPUT):
            return False, 'the card did not move'
        status, note = boardflow.rework_start(
            types.SimpleNamespace(out=self.note), self.repo, n, branch, head,
            f"answer:{a.args.get('url')}:{a.args.get('created') or ''}", text,
            f'an answer to its {board.NEEDS_INPUT} question', no_issue=noissue.exempt(pr), by='The swarm')
        if status in boardflow.STARTED:
            return True, note or 'a worker start is queued already'

        def back():
            item, col = self.card_direct(n)
            if item and col == board.IN_PROGRESS:
                self.move(n, item, board.NEEDS_INPUT, frm=board.IN_PROGRESS)
        self.back_to_needs_input(back, n)
        return False, note or f'the worker start is {status}'

    def older_than_question(self, n, created):
        """tangentswarm #450: why a comment made at created (ISO) does not answer PR n's newest
        Needs Input question (advance.latest_question), or None. No time (an older queued
        action): None, as before."""
        if not created:
            return None
        from . import advance
        asked = advance.latest_question(advance.read_question_pr(self.g['gql'], n, self.repo))
        if asked and created <= asked:
            return (f"#{n}: the comment of {created} is older than the newest question ({asked}): "
                    "not an answer to it; not relayed, not moved")
        return None

    def deliver_answer(self, n, text, body=None, start=None):
        """(ok, note) of the one answer relay of PR n's question (tangentswarm #176): ok None when
        the answer was relayed already. The claim is kept only once the worker has the answer:
        a worker that does not take it, or any error before that (a failed read of the comments,
        the draft, the relay itself; Codex on PR #192), gives the claim back, so a replay or
        his next answer revives the worker. start (tangentswarm #1033): start(text) -> (ok, note)
        starts a worker with the answer when no worker took it."""
        if not self.claim_answer(n):
            return None, 'relayed already'
        try:
            line = text()
            ok, note = self.to_worker(n, line)
            if not ok and start:
                ok, why = start(line)
                note = why if ok else f"{note}; {why}"
        except BaseException:
            self.release_answer(n)
            raise
        if not ok:
            self.release_answer(n)
        elif body:
            self.note_answer_text(n, body)
        return ok, note

    def do_asked(self, a):
        """tangentswarm #176: a card came into Needs Input: a new question, so the next answer revives."""
        n = self.pr_of(a.args['node'])
        if n:
            self.release_answer(n)
        self.note(f"#{n or '?'}: in {board.NEEDS_INPUT}: waiting for {localcfg.HUMAN}'s answer")

    def _answer_key(self, n):
        return answer_key(self.repo, n)

    def claim_answer(self, n, now=time.time):
        """True once per question of PR n (tangentswarm #176): his comment and the card move it
        makes, or his move Needs Input -> Active -> In Progress, revive the worker once. A claim
        ends when the card comes into Needs Input again, or after WAKE_DEDUPE s."""
        if self.dry:
            return True
        return claim_answer(self.repo, n, now)

    def release_answer(self, n):
        if self.dry:
            return
        with _lock:
            st = _seen()
            gone = (st.get('answered') or {}).pop(self._answer_key(n), None) is not None
            gone = (st.get('answer_text') or {}).pop(self._answer_key(n), None) is not None or gone
            if gone:
                _save_seen(st)

    def note_answer_text(self, n, body, now=time.time):
        """tangentswarm #249: the hash of the answer the worker got, so the same text posted on
        the PR after the issue (the card is out of Needs Input then) is not sent a second time."""
        if self.dry:
            return
        with _lock:
            st, t = _seen(), now()
            texts = st.setdefault('answer_text', {})
            for k in list(texts):  # old answers expire, as the claims do
                texts[k] = {h: v for h, v in texts[k].items() if t - float(v) < WAKE_DEDUPE}
                if not texts[k]:
                    del texts[k]
            texts.setdefault(self._answer_key(n), {})[answer_hash(body)] = t
            _save_seen(st)

    def answered_with(self, n, body, now=time.time):
        """True when PR n's worker got this answer text in the last WAKE_DEDUPE s."""
        if self.dry or not body:
            return False
        with _lock:
            t = ((_seen().get('answer_text') or {}).get(self._answer_key(n)) or {}).get(answer_hash(body))
        return t is not None and now() - float(t) < WAKE_DEDUPE

    def wake_promoted(self, n, why=None):
        """tangentswarm #67: SIGUSR1 to swarm-promoted, so it reads the board and refills Human
        Review now (not at its next 30 s poll). Only a signal: never a restart or a kill."""
        if self.dry:
            return self.note('would send SIGUSR1 to swarm-promoted')
        try:
            said = (self.signal_promoted or signal_promoted)()
        except Exception as e:  # the event handling goes on; the poll still finds the free slot
            said = f"not woken: {type(e).__name__}: {str(e)[:120]}"
        self.note(f"{why or f'#{n} merged'}: swarm-promoted {said}")

    def active_gate(self, gate):
        """tangentswarm #968: the demotions and the promotions of active-gate in one run, with one
        board read. An error is a note, and the merge handling goes on. An installed copy from
        before #968 runs the two passes apart. A run that was killed at the time limit may not have
        come to the promotions, so they run alone then."""
        import subprocess
        from . import activegate

        def run(argv):
            try:
                self._sh([gate, *argv])
            except Exception as e:
                return e
        e, rest = run(activegate.COMBINED), ()
        if e and activegate.too_old(e):
            e, rest = None, activegate.SEPARATE
        elif isinstance(e, subprocess.TimeoutExpired):
            rest = (activegate.PROMOTE,)
        if e:
            self.note(f"{activegate.COMBINED[0]}: {str(e)[:240]}")
        for argv in rest:
            e = run(argv)
            if e:
                self.note(f"{argv[0]}: {str(e)[:240]}")

    def linked_card(self, issue, num, repo):
        """(item id, column) of an issue from closing_issues (tangentswarm #968): from that one
        read, else (it has no cards, or GitHub leaves them out, #544) from a read of its own."""
        from . import boards
        cards = issue.get('projectItems')
        if cards is not None:
            for it in cards.get('nodes') or []:
                if ((it or {}).get('project') or {}).get('id') == self.board_.id:
                    return it['id'], board.column(it.get('fieldValueByName'))
            if not boards.cross_owner(self.board_, repo):
                return None, None
        return self.card(num) if repo == self.repo else self.card_direct(num, repo)

    def no_done_labels(self, issue):
        """True when closing_issues read every label of the issue and none of them ends at Done:
        there is nothing to remove, so no read (tangentswarm #968). A label put on later is taken by
        the Done move of the card (do_done_labels) or the column sweep."""
        from . import donelabels
        labels = issue.get('labels')
        return labels is not None and not (labels.get('pageInfo') or {}).get('hasNextPage') \
            and not donelabels.done_labels((x or {}).get('name') for x in labels.get('nodes') or [])

    def do_merged(self, a):
        if self.platform():  # tangentswarm #67: wake swarm-promoted before the slow work below
            self.wake_promoted(a.pr)
        self.cascade(f'#{a.pr} merged')
        item, _ = self.card(a.pr)
        if item:
            self.move(a.pr, item, board.DONE)
        self.drop_done_labels(a.pr, 'pr')  # tangentswarm #787: the PR's own labels end at the merge
        for i in self.closing_issues(a.pr):
            num = i.get('number')
            repo = (i.get('repository') or {}).get('nameWithOwner')
            # Codex on PR #26: never close a same-number issue of another repo by this repo's
            # number. tangentswarm #114: an issue of another repo on this same board is closed
            # and moved in its own repo, the same as a same-repo closing link (a closing link
            # across repos left tangentswarm #107 open in Active after methodology #111 merged)
            if repo != self.repo and repo not in board.project_repos(self.board_):
                self.note(f"#{a.pr} closes {repo}#{num}: not an issue of this board, left to GitHub")
                continue
            if not num or self.dry:
                continue
            # before the close: a same-repo issue is still in the open snapshot
            it, _ = self.linked_card(i, num, repo)
            # tangentswarm #259: REST state first (a "Fixes" close is not closed again), and a
            # rate limit is retried with a backoff, not taken as a failed close
            from . import ghretry
            ghretry.close_issue(self._sh, repo, num, sleep=self.gh_sleep)
            if it:
                self.move(num, it, board.DONE, repo=repo)
            if not self.no_done_labels(i):
                self.drop_done_labels(num, 'issue', repo)  # tangentswarm #787
        if not self.dry and self.platform():  # active-gate knows only Project 4
            from .promoted import BIN
            self.active_gate(str(BIN / 'active-gate'))
        if not self.dry and self.platform():  # tangentswarm #65: the pre-merge labels end at the merge
            try:
                self.drop_premerge_labels(a.pr)
            except Exception as e:
                self.note(f"#{a.pr}: pre-merge label removal failed: {type(e).__name__}: {str(e)[:160]}")
        # the preview branches are platform's pre-merge tips (#39, #172): never on another repo, where
        # the branch name is now kept too (tangentswarm #220) but delete_vn would read platform's refs
        if not self.dry and a.args.get('branch') and self.platform():
            try:
                self.delete_vn(a.pr, a.args['branch'])
            except Exception as e:  # the rest of the merge handling is done; report this part
                self.note(f"#{a.pr}: preview branch cleanup failed: {type(e).__name__}: {str(e)[:160]}")
        try:  # tangentswarm #981: the issues that waited for this PR and that it did not close
            self.end_holds(a.pr)
        except Exception as e:  # the merge is handled; the record stays, and the watchdog sweep tries again
            self.note(f"#{a.pr}: the held issues were not released: {type(e).__name__}: {str(e)[:160]}")
        self.note(f"#{a.pr} merged: cascade, Done, linked issues closed")

    def do_p6cleanup(self, a):
        """tangentswarm #89 (Codex on PR #90): a Project 6 merge event runs p6merge at the merged
        head, as its own action after 'merged' (Executor.run catches each action alone, so a
        failed card read, card move, issue close or cascade queue in do_merged cannot stop it). It is idempotent: after the swarm's own merge it only sends the MethBot POSTs
        still pending; after a merge it could not confirm (a merge queue) or a merge by hand,
        it does the cleanup (windows, worktree, branch, deploy note, Backlog pull), never a merge."""
        from . import p6merge
        head = a.args.get('head') or ''
        if not board.is_flow_repo(self.repo) or not p6merge.SHA_RE.match(head):
            return
        if self.dry:
            return self.note(f"would run the Project 6 cleanup of {self.repo}#{a.pr} at {head[:8]}")
        res = (self.p6merge or p6merge.run)(self.repo, a.pr, head, 'merged', gql=self.g['gql'], sh=self._sh)
        self.note(f"{self.repo}#{a.pr} Project 6 cleanup at {head[:8]}: "
                  + ('; '.join(res.get('notes') or []) or res.get('why') or 'done'))

    def do_cleanup(self, a):
        """tangentswarm #118: after a merge of a repo that is not on Project 6 (platform), end
        the PR's idle worker with /exit, close its windows, remove its worktree when clean and
        delete the local branch (mergecleanup). A busy worker is left and the cleanup stays
        pending: swarm-promoted retries it. A dirty worktree is kept and reported once."""
        from . import mergecleanup
        branch, head = a.args.get('branch'), a.args.get('head') or ''
        if self.dry:
            return self.note(f"would run the merge cleanup of {self.repo}#{a.pr} ({branch or 'no local branch'})")
        res = (self.merge_cleanup or mergecleanup.after_merge)(self.repo, a.pr, branch, head)
        self.note(f"{self.repo}#{a.pr} merge cleanup: {res.get('state')}: " + '; '.join(res.get('notes') or []))

    def do_deploy(self, a):
        """tangentswarm #113: start the deploy of tangentswarm main (tangentswarm.deploy). It runs
        in its own transient unit, so the restart of this service does not stop it."""
        from . import deploy
        sha = a.args.get('sha') or ''
        if self.dry:
            return self.note(f"would start the deploy of tangentswarm main at {sha[:8]}")
        # tangentswarm #308: a replayed (or late) merge never deploys a sha the live checkout has
        if (self.live_check or deploy.is_live)(sha):
            return self.note(f"no deploy: the live checkout already has {sha[:8]}")
        self.note((self.deploy_start or deploy.start)(sha, a.pr))

    def do_repo_deploy(self, a):
        """tangentswarm #689: start the repo's configured deploy unit (repodeploy), no wait."""
        from . import repodeploy
        sha = a.args.get('sha') or ''
        if self.dry:
            return self.note(f"would start the deploy unit of {self.repo} at {sha[:8]}")
        self.note((self.repo_deploy or repodeploy.trigger)(self.repo, sha, pr=a.pr,
                                                           merged_at=a.args.get('merged_at')))

    def drop_premerge_labels(self, n):
        """Remove merge-ready and pre-merging from a PR merged to main (tangentswarm #65), and
        its pre-merge record. A label the PR does not carry is not an error."""
        from . import flow
        for err in flow.drop_premerge_labels(n):
            self.note(f"#{n}: label remove {err}")
        flow.set_premerge(n, None)  # under the pre-merge lock (Codex on PR #66)

    def delete_vn(self, n, branch):
        """tangentswarm #39 (Michal 2026-11-15 6:27 PM ET) and #172 (Michal 2026-12-01 2:04 PM
        ET: "delete and reuse the branches"): on a platform merge or close, delete the PR
        branch's preview branches: its one <branch>-premerge and any old <branch>-v1, -v2, ...
        (GitHub's delete-branch-on-merge removes the head branch itself). A preview that heads
        another open PR stays, and a protected name is never touched. Returns the deleted names."""
        from . import flow
        if not branch or branch in PROTECTED_BRANCHES:
            return []
        refs = json.loads(self._sh(['gh', 'api', f'repos/{REPO}/git/matching-refs/heads/{branch}-']) or '[]')
        names = [r['ref'][len('refs/heads/'):] for r in refs if isinstance(r, dict) and r.get('ref')]
        vn = [b for b in names if flow.is_preview(branch, b) and b not in PROTECTED_BRANCHES]
        if not vn:
            return []
        heads = set((self._sh(['gh', 'api', '--paginate', f'repos/{REPO}/pulls?state=open&per_page=100',
                               '--jq', '.[].head.ref']) or '').split())
        if branch in heads:  # Codex on PR #173: an open PR (reopened, or a new one on the same
            # branch name) owns these previews now; a late merge or close event never deletes them
            self.note(f"#{n}: kept the previews of {branch}: it heads an open PR")
            return []
        done = []
        for b in vn:
            if b in heads:
                self.note(f"#{n}: kept {b}: it heads an open PR")
                continue
            self._sh(['gh', 'api', '-X', 'DELETE', f'repos/{REPO}/git/refs/heads/{b}'])
            done.append(b)
        if done:
            self.note(f"#{n}: deleted {', '.join(done)}")
        flow.set_pruned(n, None)
        return done

    def do_closed(self, a):
        if self.platform():  # tangentswarm #136: a close may free a slot: refill before the card read
            self.wake_promoted(a.pr, f'#{a.pr} closed')
        # Codex on PR #173: a closed event that arrives after a reopen must not cancel the card,
        # drop the launch record or delete the pre-merge record and preview branches
        if self.stale(a.pr, False, 'closed without a merge'):
            return
        item, col = self.card(a.pr)
        if item and col != board.CANCELED:
            self.move(a.pr, item, board.CANCELED)
        if col in (board.HUMAN_REVIEW, board.STAGING) and self.board_ is board.DEFAULT:
            self.cascade(f"#{a.pr} closed in {col}")  # its slot is free: restock
        elif self.waited_on(a.pr):  # tangentswarm #174 (Codex on PR #175): a held PR may go on now
            self.cascade(f"#{a.pr} closed: an Auto Review PR waited on it")
        if not self.dry and self.platform() and a.args.get('branch'):
            try:  # tangentswarm #172: a closed PR keeps no preview branch and no pre-merge record
                from . import flow
                flow.set_premerge(a.pr, None)
                self.delete_vn(a.pr, a.args['branch'])
            except Exception as e:
                self.note(f"#{a.pr}: preview branch cleanup failed: {type(e).__name__}: {str(e)[:160]}")
        if not self.dry:  # a canceled launch must not be started again by the start retry
            from . import slots
            if self.platform():  # Codex on PR #47: launch records are platform PR numbers
                slots.unstarted_done(a.pr)

    def do_closed_issue(self, a):
        """tangentswarm #679 (methodology #403): PR a.pr was closed without a merge. Each open
        issue of this repo that it closes, whose card is in Active and that no open PR closes
        (read now), goes to Backlog (the sweep's open-issue-pr-col target). An issue that another
        open PR still closes, a closed issue, a card in another column and a closing PR list
        cut short are left alone. The card is read again right before the move (AGENTS.md
        class 1), and the move expects Active. A late close after a reopen does nothing (class
        5), and a repeated event finds the card in Backlog already. A failed move raises: a
        rate limit holds the delivery for replay, and the hourly sweep still looks. An issue of
        another repo (a cross-repo "Fixes o/r#N") is left alone (class 4).

        tangentswarm #981: a PR closed as a duplicate, whose work another open PR keeps, holds its
        issue in Active (kept.py) until that PR ends: in Backlog the launcher would open a new PR
        before the kept PR has its closing link. a.pr can be a kept PR itself: its holds end here.
        kept.settle makes the whole decision under one lock."""
        from . import kept
        if self.board_.manager:
            return self.note(f"#{a.pr} closed: Project {self.board_.number} has a manager bot: left to it")
        if self.stale(a.pr, False, 'closed without a merge (its issues)'):
            return
        for i in self.closing_issues(a.pr):
            n, repo = i.get('number'), (i.get('repository') or {}).get('nameWithOwner')
            if not n:
                continue
            name = f"{repo}#{n}"
            if repo != self.repo:
                self.note(f"#{a.pr} closed: {name} is in another repo: left alone")
                continue
            # tangentswarm #1017: its own read: closing_issues can answer without labels
            if tracking.read_alone(self.g['gql'], self.board_, repo, n):
                self.note(f"#{a.pr} closed: {tracking.why(self.board_, repo, n)}")
                continue
            item, _ = self.card_direct(n)
            if not item:
                self.note(f"#{a.pr} closed: {name} has no card on Project {self.board_.number}: left alone")
                continue
            line = kept.settle(self.g['gql'], repo, n, item, self.board_, self.issue_to, self.launching,
                               closed=a.pr, dry=self.dry, sh=self._sh)
            self.note(f"#{a.pr} closed without a merge: {line}")
        self.end_holds(a.pr)

    def issue_to(self, c, b, to):
        """The move of kept.settle: issue card c of board b, from the column of its last read."""
        board.move_card(self.g, c['item'], to, self._sh, n=c['n'], b=b, repo=c['repo'],
                        kind='issue', frm=c['col'], expect=(c['col'],))

    def launching(self, c):
        """True for an issue card with a launch in flight."""
        from . import colsweep
        return (self.held_launch or colsweep.hold_test())(c)

    def end_holds(self, n):
        """tangentswarm #981: PR n of this repo merged or closed: the issues that waited for it
        (kept.py) and that no PR closes go Active -> Backlog. A failed step keeps its record and
        raises: a replay or the watchdog sweep tries again."""
        from . import kept
        for line in kept.release(self.g['gql'], self.issue_to, self.launching, only=(self.repo, int(n)),
                                 dry=self.dry, sh=self._sh):
            self.note(line)

    def waited_on(self, n):
        """True when the failed MinBot check of an Auto Review PR waits on PR n (it carries
        n's commits, tangentswarm #174), so the close of n must wake the cascade's retry. The
        failed-check store holds platform PRs only, so a PR of another repo with the same
        number never matches (AGENTS.md class 4)."""
        from . import advance
        if not self.platform():
            return False
        try:
            return any(int(n) in (rec.get('waits') or ()) for rec in advance.load_failed().values()
                       if isinstance(rec, dict))
        except (TypeError, ValueError):
            return False

    def do_issue_closed(self, a):
        """tangentswarm #122 (Michal 2026-11-17 11:52 AM ET), #264, #509: a closed issue must not
        stay in an open column (Triage, Discuss, Active, Backlog, Deferred, Needs Input, Blocked
        and so on). Closed as completed: card Done; as not planned (or duplicate): card
        Canceled. A board with no such column: the card goes off the board. A card in Done or
        Canceled is left alone (a merge already moved it, or Michal put it there), and so is a
        card with no Status."""
        if self.stale(a.pr, False, 'issue closed'):  # Codex on PR #173: a late close after a reopen
            return
        # tangentswarm #787: closed as completed, it loses its Done labels (read again now: an
        # issue closed as not planned, or reopened since, keeps them), whatever its card holds
        self.drop_done_labels(a.pr, 'issue', replay=True)
        item, col = self.card(a.pr)
        if not item or not col or col in ISSUE_CLOSE_KEEP:
            return self.note(f"issue #{a.pr} closed: card in {col or 'no column'}, left alone")
        # Codex on PR #306: a late or repeated close event of an issue that was reopened since
        # must not move its card. Read the state and the reason now; the event's are old.
        owner, name = self.repo.split('/')
        cur = (((self.g['gql'](ISSUE_STATE_Q, owner=owner, name=name, n=int(a.pr)) or {}).get('repository') or {})
               .get('issue') or {})
        if cur.get('state') != 'CLOSED':
            return self.note(f"issue #{a.pr} close event, but the issue is {cur.get('state') or 'not found'} now: "
                             "left alone")
        reason = (cur.get('stateReason') or a.args.get('reason') or 'completed').lower()
        to = board.DONE if reason == 'completed' else board.CANCELED
        # tangentswarm #509 (AGENTS.md class 1): the first card read can be old (the Project 4
        # cache, or a merge or Michal moved the card since). Read the item itself right before
        # the move: a card that is gone, has no Status or is in Done or Canceled now stays.
        item, col = self.card_direct(a.pr)
        if not item or not col or col in ISSUE_CLOSE_KEEP:
            return self.note(f"issue #{a.pr} closed: card in {col or 'no column'} now, left alone")
        if self.board_.option.get(to):
            return self.move(a.pr, item, to)
        if self.dry:
            return self.note(f"would take issue #{a.pr} off Project {self.board_.number} (no {to} column)")
        self._sh(['gh', 'project', 'item-delete', str(self.board_.number), '--owner', self.board_.owner, '--id', item])
        from . import boardcache
        boardcache.patch({'op': 'item-gone', 'item': item})
        self.note(f"issue #{a.pr} closed: off Project {self.board_.number} (no {to} column)")

    def one_active(self, n):
        """tangentswarm #264: read platform PR n now and fix it when it does not belong to
        exactly one Active issue (tangentswarm.oneactive). Returns the verdict, or None (another
        board). A failed check returns kind 'error': the caller moves nothing, and the swarm-tick
        pass tries again."""
        if not self.platform():
            return None
        from . import oneactive
        try:
            fx = oneactive.Fixer(self.g, self._sh, b=self.board_, repo=self.repo, dry=self.dry, out=self.note)
            v = fx.check(n, oneactive.launched_issues().get(n))
        except Exception as e:  # Codex on PR #306: a part done (a move, no comment) must not be undone
            self.note(f"#{n}: one-active check failed: {type(e).__name__}: {str(e)[:160]}")
            return dict(kind='error', why=f"the one-active check failed ({type(e).__name__}); swarm-tick tries again")
        if v['kind'] not in ('ok', 'skip'):
            self.note(f"#{n}: one Active issue: {v['kind']}: {v['why']}" + (' (done before)' if v.get('done_before') else ''))
        return v

    def do_card(self, a):
        """A new PR (draft -> In Progress, ready -> Auto Review) or issue (Triage) gets its card.
        A new issue's card goes to Triage only when it still has no Status after NEW_ISSUE_GRACE s
        (tangentswarm #502): an issue filed straight into Backlog stays there.
        A reopened PR whose card is in Canceled or Done goes back to that working column."""
        if a.args.get('what') == 'issue':
            col = board.TRIAGE
            url = f'https://github.com/{self.repo}/issues/{a.pr}'
        else:
            col = board.IN_PROGRESS if a.args.get('draft') else board.AUTO_REVIEW
            url = f'https://github.com/{self.repo}/pull/{a.pr}'
            if tracking.read_alone(self.g['gql'], self.board_, self.repo, a.pr):  # #1017: tickets only
                return self.note(f"{tracking.why(self.board_, self.repo, a.pr)}: no card")
        if a.args.get('reopened') and self.stale(a.pr, True, 'reopened'):  # Codex on PR #173
            return
        item, cur = self.card(a.pr)
        if item and cur and not (a.args.get('reopened') and cur in (board.CANCELED, board.DONE)):
            self.note(f"#{a.pr} already has a card in {cur}")
            return self.triage_wake(a.pr, 'opened') if a.args.get('what') == 'issue' and cur == board.TRIAGE else None
        # Codex on PR #26: a reopened PR left its card in Canceled, where nothing works on it
        if self.dry:
            return self.note(f"would put #{a.pr} on Project {self.board_.number} in {col}")
        if not item:
            item, cur = self.add_card(a.pr, url)
            # tangentswarm #177: a bot put it on the board already, with a Status
            if cur and not (a.args.get('reopened') and cur in (board.CANCELED, board.DONE)):
                self.note(f"#{a.pr} already has a card in {cur}")
                return self.triage_wake(a.pr, 'opened') if a.args.get('what') == 'issue' and cur == board.TRIAGE else None
        if a.args.get('what') == 'issue':
            # tangentswarm #502: the filer adds the card and sets its Status in two calls (gh
            # project item-add, then the move to Backlog). An event read between them sees no
            # Status, and its Triage move landed after the filer's. So wait, then read the item
            # itself again (never the cache): a card that has a Status by now keeps it.
            if NEW_ISSUE_GRACE > 0:
                self.grace_sleep(NEW_ISSUE_GRACE)
            # tangentswarm #649: the intake verdict is read first, so the card read below is the
            # last read before the move (Codex on PR #650: a Status set during the issue read
            # was overwritten with Backlog)
            if self.intake_verdict(a.pr).rule == 1:
                col = board.BACKLOG  # a well-formed Claude Code ticket of Michal's skips Triage
            again, cur = self.card_direct(a.pr)
            if again and cur:
                self.note(f"#{a.pr} got a card in {cur} during the grace period: left alone")
                return self.triage_wake(a.pr, 'opened') if cur == board.TRIAGE else None
            item = again or item
        self.move(a.pr, item, col)
        if a.args.get('what') == 'issue' and col == board.TRIAGE:
            self.triage_wake(a.pr, 'opened')
        if a.args.get('what') == 'pr':
            self.one_active(a.pr)  # tangentswarm #263/#264: a PR with no or two Active issues, at open
            from .promoted import BIN
            try:  # tangentswarm #220: every board's PRs get their issues' labels (#155)
                self._sh([str(BIN / 'swarm-label-sync'), str(a.pr), '--repo', self.repo, '--apply'])
            except Exception as e:
                self.note(f"label sync: {str(e)[:120]}")

    def do_triage(self, a):
        """tangentswarm #616: an issue was added to the board in Triage (a Status edit from no
        value): wake the board's manager bot to triage it (triage_wake)."""
        n = self.pr_of(a.args['node'])
        if not n or getattr(self, 'node_kind', None) != 'Issue':
            return self.note('triage: not an issue of this board')
        self.triage_wake(n, 'added to the board')

    def do_approved_active(self, a):
        """tangentswarm #682 (methodology #405, platform #1140): an issue was moved from Triage,
        Inbox or Discuss to Active. That is an approval, but the launcher starts only Backlog
        issues, and the hourly sweep (watchdog.issue_sweep) stays the backstop. So an open issue
        that no open PR closes goes to Backlog now. The issue and its card are read fresh right
        before the move: a closed issue, an open closing PR, or a card that left Active since (a
        newer move, a replay of this event) is left alone. A plan issue that only groups child issues
        stays in Active too (tangentswarm #982). A failed read raises: nothing moves,
        and the sweep or a replay decides again.
        On a board with flow = "manager" nothing moves (tangentswarm #1022): its manager bot runs its
        own workers, so Active there is not an approval for the launcher."""
        n = self.pr_of(a.args['node'])
        if not n or getattr(self, 'node_kind', None) != 'Issue':
            return self.note('approved_active: not an issue of this board')
        if self.board_.manager:
            return self.note(f"{self.repo}#{n}: board {self.board_.number} has flow = \"manager\" and starts its "
                             f"own workers: left in {board.ACTIVE}")
        owner, name = self.repo.split('/')
        d = self.g['gql'](APPROVED_ISSUE_Q, owner=owner, name=name, n=int(n))
        issue = ((d or {}).get('repository') or {}).get('issue')
        if not issue:
            return self.note(f"{self.repo}#{n}: the issue cannot be read: left in {board.ACTIVE}")
        if (issue.get('state') or '').upper() != 'OPEN':
            return self.note(f"{self.repo}#{n}: not open: left alone")
        refs = issue.get('closedByPullRequestsReferences') or {}
        prs = [f"{(p.get('repository') or {}).get('nameWithOwner') or self.repo}#{p.get('number')}"
               for p in refs.get('nodes') or [] if (p.get('state') or 'OPEN').upper() == 'OPEN']
        if prs or len(refs.get('nodes') or []) < (refs.get('totalCount') or 0):
            return self.note(f"{self.repo}#{n}: open PR {', '.join(prs) or '(more than one read shows)'} "
                             f"closes it: left in {board.ACTIVE}")
        from . import umbrella
        try:
            umbrella.check(self.repo, n)
        except umbrella.Plan as e:
            return self.note(f"{e}: left in {board.ACTIVE}")
        item, col = self.card_direct(n)
        if not item or col != board.ACTIVE:
            return self.note(f"{self.repo}#{n}: the card is in {col or 'no column'} now, not {board.ACTIVE}: not moved")
        from . import kept
        ran, moved = kept.unless_held(self.repo, n, lambda: self.move(n, item, board.BACKLOG, frm=board.ACTIVE))
        if not ran:  # tangentswarm #981
            return self.note(f"{self.repo}#{n}: an open PR keeps its work: left in {board.ACTIVE}")
        if moved and not self.dry:
            self.note(f"{self.repo}#{n}: approved into {board.ACTIVE} with no PR: moved to {board.BACKLOG} for the launcher")

    triage_tell = None  # tangentswarm #616: alerts.tell_methbot; tests set a fake

    def triage_wake(self, n, how):
        """tangentswarm #616 (platform #930, #903): a new issue in Triage without the
        human-review label is the board manager's to approve into Backlog (board.triage_hold),
        but no event woke the manager: it sat until the 24-hour sitting scan. Wake the board's
        manager bot (alerts.exception_bot: minbot on Project 4, the board's exception or owner
        bot elsewhere) once per repo and issue. The issue and its card are read again first:
        a closed issue, a human-review label (Michal's to move) or a card that left Triage
        wakes nobody. No bot, or a failed POST: swarmbot gets a TRIAGE handoff instead."""
        if self.dry:
            return self.note(f"would wake the board {self.board_.number} manager to triage {self.repo}#{n}")
        issue = self.triage_issue(n)
        if not issue:
            return self.note(f"{self.repo}#{n}: the issue cannot be read: no triage wake")
        if (issue.get('state') or '').upper() != 'OPEN':
            return self.note(f"{self.repo}#{n}: not open: no triage wake")
        if tracking.alone(self.board_, tracking.labels_of(issue)):  # tangentswarm #1017
            return self.note(f"{tracking.why(self.board_, self.repo, n)}: no triage wake")
        from . import boards
        if boards.issue_tagged(issue):
            return self.note(f"{self.repo}#{n}: {board.HUMAN_REVIEW_LABEL} issue: {localcfg.HUMAN} triages it, no manager wake")
        item, col = self.card_direct(n)
        if col != board.TRIAGE:
            return self.note(f"{self.repo}#{n}: the card is in {col or 'no column'} now: no triage wake")
        from . import intake
        verdict = intake.classify(issue) if intake.applies(self.board_) else None
        if verdict and verdict.rule == 1:  # tangentswarm #649: auto-approved, nobody to wake
            if self.move(n, item, board.BACKLOG):
                self.note(f"{self.repo}#{n}: intake rule 1: {verdict.why}: approved into {board.BACKLOG}")
            return
        url = f'https://github.com/{self.repo}/issues/{n}'
        why = (f"new issue {self.repo}#{n} ({how}) is in Triage on Project {self.board_.number} without "
               f"{board.HUMAN_REVIEW_LABEL}: triage it (approve it into Backlog, or not): {url}. "
               + (f"{intake.tell(verdict)} " if verdict else '') + NOTE_RULE)
        from . import alerts
        bot = alerts.exception_bot(self.repo)
        res = (self.triage_tell or alerts.tell_methbot)('triage', self.repo, n, reason=why, bot=bot) \
            if bot is not None else f"{self.repo} has no board manager bot"
        if res is True or res == 'already sent':
            return self.note(f"{self.repo}#{n}: {bot['name']} woken to triage it" if res is True
                             else f"{self.repo}#{n}: the triage wake was sent already")
        self.note(f"{self.repo}#{n}: no manager woken ({res}): swarmbot gets it")
        self.wake(n, f"TRIAGE handoff: {why} (no manager bot woken: {res})", key=f"triage-new:{n}")

    def triage_issue(self, n):
        """The issue n of this repo read fresh (TRIAGE_ISSUE_Q), or None."""
        owner, name = self.repo.split('/')
        return (((self.g['gql'](TRIAGE_ISSUE_Q, owner=owner, name=name, n=int(n)) or {})
                 .get('repository') or {}).get('issue'))

    def intake_verdict(self, n):
        """tangentswarm #649: the intake verdict (intake.classify) of new issue n, or a Verdict
        with rule None when the intake does not apply: another board, an issue that cannot be
        read or is not open, or a human-review issue (Michal's, board.triage_hold)."""
        from . import boards, intake
        none = intake.Verdict(None, '')
        if not intake.applies(self.board_):
            return none
        issue = self.triage_issue(n)
        if not issue or (issue.get('state') or '').upper() != 'OPEN' or boards.issue_tagged(issue):
            return none
        return intake.classify(issue)

    def add_card(self, n, url):
        """(item id, column) of n after it is added to the board. tangentswarm #177: GitHub's
        "Content already exists in this project" means a bot added it already (MethBot by hand,
        a race of two events): the existing item is read and the card logic goes on. No error
        and no wake. The column is None for an item with no Status."""
        from . import harmless
        try:  # tangentswarm #220: the board's owner, also for a repo of another owner (tangentstorm/b4)
            return json.loads(self._sh(['gh', 'project', 'item-add', str(self.board_.number), '--owner',
                                        self.board_.owner, '--url', url, '--format', 'json']))['id'], None
        except Exception as e:
            if not harmless.is_(e, harmless.ALREADY_ON_BOARD):
                raise
        item, cur = self.card_direct(n)
        if not item:  # tangentswarm #544: GitHub has the card, but not in the item's projectItems
            item, cur = self.board_item(n)
        if not item:  # it is on the board but its item is not found: a real error
            raise RuntimeError(f"#{n}: {harmless.ALREADY_ON_BOARD}, but no item of Project "
                               f"{self.board_.number} was found")
        self.note(f"#{n}: {harmless.ALREADY_ON_BOARD} (item {item}, {cur or 'no Status'})")
        return item, cur

    def do_edited(self, a):
        """An edit of a PR's body or screenshots: a cascade. For a PR in Merging the cascade runs
        the Merging place (tangentswarm #211, #381): only the place moves its PR out of Merging."""
        _, col = self.card(a.pr)
        if col == board.STAGING:
            self.note(f"#{a.pr} in the Merging place was edited: the cascade runs the place")
        return self.cascade(a.why)

    def do_p6merge(self, a):
        """tangentswarm #89: verify, merge and clean up a Project 6 PR at the MERGE-READY sha."""
        if self.dry:
            return self.note(f"would verify and merge {self.repo}#{a.pr} at {a.args['head'][:8]}")
        from . import p6merge
        res = (self.p6merge or p6merge.run)(self.repo, a.pr, a.args['head'], 'comment', gql=self.g['gql'], sh=self._sh)
        if res.get('merged'):
            return self.note(f"{self.repo}#{a.pr} merged at {a.args['head'][:8]}"
                             + ''.join(f"; {x}" for x in res.get('notes') or []) + (f": {res['why']}" if res.get('why') else ''))
        self.note(f"{self.repo}#{a.pr} not merged at {a.args['head'][:8]}: {res.get('why')}")

    def do_wake(self, a):
        self.wake(a.pr, a.why, key=a.args.get('key'))


PROMOTED_UNIT = 'swarm-promoted.service'


def promoted_pid(sh=None):
    """The MainPID of the swarm-promoted user service, or None."""
    import subprocess
    run = sh or (lambda argv: subprocess.run(argv, capture_output=True, text=True, timeout=10).stdout)
    out = (run(['systemctl', '--user', 'show', '-p', 'MainPID', '--value', PROMOTED_UNIT]) or '').strip()
    return int(out) if out.isdigit() and int(out) > 0 else None


def catches_sigusr1(pid, proc=Path('/proc')):
    """True if process pid has a SIGUSR1 handler (SigCgt in /proc/<pid>/status). The default
    action of SIGUSR1 ends a process, so a process without the handler (swarm-promoted before
    its run() loop, or a reused pid) is never sent it."""
    import signal
    try:
        text = (proc / str(pid) / 'status').read_text()
    except OSError:
        return False
    for line in text.splitlines():
        if line.startswith('SigCgt:'):
            try:
                return bool(int(line.split()[1], 16) >> (signal.SIGUSR1 - 1) & 1)
            except (IndexError, ValueError):
                return False
    return False


def signal_promoted(pid_fn=None, catches=None, kill=None):
    """Send SIGUSR1 to swarm-promoted (tangentswarm #67). Returns a short note."""
    import signal
    pid = (pid_fn or promoted_pid)()
    if not pid:
        return 'not woken: no MainPID'
    if not (catches or catches_sigusr1)(pid):
        return f'not woken: pid {pid} has no SIGUSR1 handler'
    (kill or os.kill)(pid, signal.SIGUSR1)
    return f'woken (SIGUSR1 to pid {pid})'


def _read(path):
    try:
        return Path(path).read_text().strip()
    except OSError:
        return ''


def _retry_after(e):
    try:
        return int(e.headers.get('Retry-After') or 0) or None
    except (AttributeError, TypeError, ValueError):
        return None


def log_wake(payload, **rec):
    """One log line of a wake: rec, and the payload. A payload key that the line has too is logged as
    payload_<key>: an exception has a 'reason' (tangentswarm #504), the hourly test report a 'status'
    and an 'error' (#1026). Without this, a POST that was delivered raised, and was sent again."""
    log(**{f'payload_{k}' if k in rec or k == 'ts' else k: v for k, v in payload.items()}, **rec)


def post_wake(payload, url_file=None, key_file=None, urlopen=None, sleep=time.sleep, background=True):
    """POST the exception to swarmbot's wake URL (from WAKE_URL_FILE). No URL: logged only.
    background=False: the POST and its retries run now, and the answer is True (2xx) or
    False (no URL, or it failed); background=True answers None at once.
    An optional key (WAKE_KEY_FILE, mode 600) goes as "Authorization: Bearer <key>"; the key
    is never logged. A 401 is logged with the paths of the URL file and the key file, never their
    values (tangentswarm #1008). A failed POST is retried with board-sync's backoff() (Retry-After
    honored) up to eventdb.WAKE_MAX_ATTEMPTS; a 4xx other than 408/429 is not retried. The
    retries run in their own thread, so the handler never waits for them."""
    import urllib.error
    import urllib.request
    url_file, key_file = url_file or WAKE_URL_FILE, key_file or WAKE_KEY_FILE
    url = _read(url_file)
    if not url:
        log_wake(payload, decision='wake-not-sent', reason='no wake URL configured')
        return None if background else False
    headers = {'Content-Type': 'application/json', 'User-Agent': 'swarm-webhook'}
    key = _read(key_file)
    if key:
        headers['Authorization'] = f'Bearer {key}'
    data = json.dumps(payload).encode()
    urlopen = urlopen or urllib.request.urlopen

    def attempt():
        req = urllib.request.Request(url, data=data, method='POST', headers=headers)
        try:
            with urlopen(req, timeout=20) as r:
                return getattr(r, 'status', 200) or 200, None, None
        except urllib.error.HTTPError as e:
            return e.code, _retry_after(e), f'HTTP {e.code}'
        except Exception as e:
            return None, None, f'{type(e).__name__}: {e}'

    def run():
        for attempts in range(1, eventdb.WAKE_MAX_ATTEMPTS + 1):
            code, wait, err = attempt()
            if code is not None and 200 <= code < 300:
                log_wake(payload, decision='wake-sent', status=code, attempts=attempts, auth=bool(key))
                return True
            permanent = code is not None and 400 <= code < 500 and code not in (408, 429)
            if permanent or attempts >= eventdb.WAKE_MAX_ATTEMPTS:
                files = {} if code != 401 else {  # the paths only: which pair does not match
                    'wake_url_file': str(url_file), 'wake_key_file': str(key_file), 'auth': bool(key)}
                log_wake(payload, decision='wake-failed', status=code, attempts=attempts, error=err, **files)
                return False
            sleep(eventdb.backoff(attempts, wait))
    if background:
        t = threading.Thread(target=run, name='wake-post', daemon=True)
        with _posts_lock:
            _posts[:] = [x for x in _posts if x.is_alive()] + [t]
        t.start()
        return None
    return run()


_posts = []  # the background POST threads (drain_posts waits for them)
_posts_lock = threading.Lock()


def drain_posts(timeout=300.0, clock=time.monotonic):
    """Wait up to timeout s for the background POSTs of this process (with their retries)
    to end. A short-lived process (swarm-watch --once) calls it before it exits: its POST
    threads are daemon threads and die with it (Codex on PR #71). Returns the number still
    running."""
    end = clock() + timeout
    with _posts_lock:
        threads = list(_posts)
    for t in threads:
        t.join(max(0.0, end - clock()))
    return sum(1 for t in threads if t.is_alive())


def flush_wakes(post=None, now=time.time):
    """Send the pending exceptions as one POST when WAKE_EVERY s have passed since the last
    one. Returns True when it sent. The server's worker thread calls it every few seconds,
    so a held exception goes out without a new event."""
    t = now()
    with _lock:
        st = _seen()
        pending = st.get('wake_pending') or []
        if not pending or t - float(st.get('wake_last', 0)) < WAKE_EVERY:
            return False
        st['wake_pending'], st['wake_last'] = [], t
        _save_seen(st)
    payload = dict(pending[0])
    if len(pending) > 1:
        payload['also'] = [{k: p.get(k) for k in ('pr', 'why', 'at')} for p in pending[1:]]
    (post or post_wake)(payload)
    return True


def wake_exception(n, why, key=None, now=time.time, dry=False, post=None, source='swarm-webhook', extra=None):
    """An exception for swarmbot, from the webhook or any other swarm process (the daemon's
    deploy-lag check): deduped by key for WAKE_DEDUPE s, at most one POST per WAKE_EVERY s
    for all keys together. Returns a note line."""
    from .alerts import et_stamp
    key = key or why[:80]
    t = now()
    payload = {'source': source, 'kind': 'exception', 'pr': n or None, 'why': why,
               'at': et_stamp(t), 'log': str(LOG), **(extra or {})}  # #105: ET, as the spec says
    with _lock:
        st = _seen()
        last = st.setdefault('wake', {})
        if t - float(last.get(key, 0)) < WAKE_DEDUPE:
            return f"exception already sent: {why[:120]}"
        last[key] = t
        if not dry:
            st.setdefault('wake_pending', []).append(payload)
            del st['wake_pending'][:-WAKE_PENDING_MAX]
        _save_seen(st)
    log_wake(payload, decision='wake')
    if dry:
        return f"would wake swarmbot: {why}"
    if flush_wakes(post or post_wake, now=now):
        return f"woke swarmbot: {why}"
    return f"swarmbot wake queued (one POST per {WAKE_EVERY} s): {why}"


# -- dedupe state ------------------------------------------------------------------------

_tlock = threading.Lock()


class _SeenLock:
    """The SEEN state is shared by swarm-webhook and swarm-promoted (the deploy-lag wake):
    a thread lock plus an interprocess flock around every read-modify-write (Codex on PR #41)."""

    def __enter__(self):
        import fcntl
        _tlock.acquire()
        try:
            SEEN.parent.mkdir(parents=True, exist_ok=True)
            self.f = open(SEEN.with_name(SEEN.name + '.lock'), 'a')
            fcntl.flock(self.f, fcntl.LOCK_EX)
        except Exception:
            _tlock.release()
            raise
        return self

    def __exit__(self, *exc):
        try:
            self.f.close()
        finally:
            _tlock.release()


_lock = _SeenLock()


def _et(t):
    """Epoch s as a time of day in ET, for a report."""
    try:
        from zoneinfo import ZoneInfo
        return datetime.fromtimestamp(t, ZoneInfo('America/New_York')).strftime('%H:%M:%S ET')
    except Exception:
        return datetime.fromtimestamp(t).strftime('%H:%M:%S')


def _seen():
    try:
        return json.loads(SEEN.read_text())
    except (OSError, ValueError):
        return {}


def _save_seen(d):
    SEEN.parent.mkdir(parents=True, exist_ok=True)
    tmp = SEEN.with_name(f'{SEEN.name}.{os.getpid()}.{threading.get_ident()}.tmp')  # one per writer
    tmp.write_text(json.dumps(d))
    os.replace(tmp, SEEN)


# -- replay --------------------------------------------------------------------------------

def replay_plan(n, full, ci):
    """[Action] for PR n from its current state (pure). full: advance.codex_details(); ci: the
    advance.ci_problem() text for the head, or None when CI is green. The actions are the
    ones a live delivery would give: the Codex result on the head (codex) and a completed CI
    run on the head (ci). Red CI goes back to the worker and a clean Codex then gives no MinBot
    check (it would refuse on red CI). The handlers re-read the PR, so a replay is safe to run twice."""
    from . import advance
    head = full.get('headRefOid') or ''
    if (full.get('state') or 'OPEN') != 'OPEN':
        return [Action('skip', n, f"#{n} is {full.get('state', '').lower()}")]
    status, detail = advance.codex_decision(full)
    acts = []
    if ci and not ci.startswith('CI is still running'):
        acts.append(Action('ci', n, f'replay: {ci}', dict(sha=head)))
    if status == 'findings' or (status == 'clean' and not acts):  # red CI: no MinBot check
        acts.append(Action('codex', n, f'replay: Codex {status} on {head[:8]} ({detail})', dict(commit=head)))
    elif not acts:
        acts.append(Action('skip', n, f'replay: {detail}' + (f'; {ci}' if ci else '')))
    return acts


def replay(n, ex=None):
    """Run the live handlers on PR n from its current state. Returns (actions, notes)."""
    from . import advance
    ex = ex or Executor()
    full = advance.codex_details(ex.g['gql'], n)
    ci = advance.ci_problem((ex.check_runs or advance.check_runs)(full['headRefOid']))
    acts = replay_plan(n, full, ci)
    for a in acts:
        ex.run(a)
    if ci and ci.startswith('CI is still running'):
        ex.note(f"#{n}: {ci}")
    log(delivery=f'replay-{n}', event='replay', pr=n, decisions=[a.as_dict() for a in acts], done=ex.done)
    _add('replay', f'replay-{n}', 'replay', decisions=[a.kind for a in acts], notes=ex.done, pr=n,
         error='; '.join(ex.errors) or None)
    return acts, ex.done


# -- processing ----------------------------------------------------------------------------

def _add(*a, **kw):
    try:
        return eventdb.store().add(*a, **kw)
    except Exception as e:
        log(decision='eventdb failed', error=f'{type(e).__name__}: {e}')


def _arrived(event, payload, received=None):
    """The steps of a delivery at its arrival, never again on a replay. Returns the actions.
    tangentswarm #116: first the board cache follows the event (boardcache.apply_event), so
    the mover that this event wakes decides from a current cache with no board read. The
    shared snapshot of the event's board is marked old (boards.note_event, tangentswarm #558), and
    so are the shared reads of the PRs it is about (prcache.note_event, tangentswarm #568). A
    platform merge starts the merge clock (moves.note_merge): the next card move logs the
    time from the event to the move."""
    from . import boardcache, boards, prcache
    boardcache.apply_event(event, payload)
    boards.note_event(event, payload)  # tangentswarm #558: the other boards' shared snapshot
    prcache.note_event(event, payload)  # tangentswarm #568: the shared per-PR reads of the event's PRs
    acts = classify(event, payload)
    for a in acts:
        if a.kind == 'merged' and ((payload.get('repository') or {}).get('full_name') or '') == REPO:
            from . import moves
            moves.note_merge(a.pr, received=received, merged_at=(payload.get('pull_request') or {}).get('merged_at'))
    return acts


def handle(event, payload, delivery='', ex=None, received=None, start=0, replayed=False, hold=False):
    """Classify and run one delivery from action start; log the decision. Returns the actions.
    ex.held is the index of the first action a rate limit stopped (None: all ran). With hold,
    such a delivery goes to the pending-replay queue (tangentswarm #308). A replayed delivery
    skips the arrival steps (_arrived) and its rows say 'replayed'."""
    acts = classify(event, payload, poke=False) if replayed else _arrived(event, payload, received)
    ex = ex or Executor()
    ex.held = None
    for i, a in enumerate(acts):
        if i < start:
            continue
        ex.action_i = i
        ex.run(a)
        if ex.limited is not None and ex.held is None:
            ex.held = i
    pr = next((a.pr for a in acts if a.pr), None)
    if hold and ex.held is not None:
        from . import replayq
        with replayq.lock():
            replayq.hold(event, delivery, payload, received, ex.held, ex.limited, f'{acts[ex.held].kind} #{pr}',
                         steps=sorted(ex.steps))
    log(delivery=delivery, event=event, action=payload.get('action'), pr=pr, replayed=replayed or None,
        start=start or None, held=ex.held, decisions=[a.as_dict() for a in acts], done=ex.done)
    _add('replayed' if replayed else 'handled', delivery, event, payload, decisions=[a.kind for a in acts],
         notes=ex.done, error='; '.join(ex.errors) or None, pr=pr)
    return acts


def _inbox_name(delivery):
    return re.sub(r'[^A-Za-z0-9-]', '', delivery)[:40]


def enqueue(event, delivery, payload):
    """Install one inbox file (atomic rename)."""
    INBOX.mkdir(parents=True, exist_ok=True)
    f = INBOX / f"{time.time_ns()}-{_inbox_name(delivery)}.json"
    tmp = f.with_suffix('.tmp')
    tmp.write_text(json.dumps(dict(event=event, delivery=delivery, payload=payload, received=time.time())))
    os.replace(tmp, f)
    return f


def in_inbox(delivery):
    name = _inbox_name(delivery)
    return INBOX.is_dir() and any(f.name.split('-', 1)[-1] == f'{name}.json' for f in INBOX.glob('*.json'))


def _handled(delivery):
    try:
        return eventdb.store().handled(delivery)
    except Exception:
        return False


def recover_unqueued(now=None, min_age=60, max_age=2 * 86400):
    """Queue again each delivery the event DB received (and acknowledged) that has no
    'handled' row and no inbox file, older than min_age s (Codex on PR #26: a crash between
    the receipt row and the inbox write lost it, and its redelivery was a "duplicate").
    Returns the delivery ids queued."""
    now = time.time() if now is None else now
    out = []
    for delivery, event, body in eventdb.store().unhandled(now - max_age, now - min_age):
        if not delivery or in_inbox(delivery):
            continue
        try:
            enqueue(event, delivery, json.loads(body))
        except (OSError, ValueError, TypeError) as e:
            log(delivery=delivery, error=f'recover failed: {type(e).__name__}: {e}')
            continue
        log(delivery=delivery, event=event, decision='recovered an unqueued delivery')
        out.append(delivery)
    return out


INDEX_RETRY = 3600.0           # s: the wait after a failed build of the event DB indexes
_index = {'done': False, 'next': 0.0}


def index_events(now=None):
    """tangentswarm #965: build the missing time indexes of the event DB, once per process. Only
    swarm-webhook does it, after its start, in the worker thread. A failure is logged and tried
    again after INDEX_RETRY s."""
    now = time.time() if now is None else now
    if _index['done'] or now < _index['next']:
        return
    try:
        built = eventdb.build_indexes()
    except Exception as e:
        _index['next'] = now + INDEX_RETRY
        log(decision='event DB index build failed', error=f'{type(e).__name__}: {e}')
        return
    if built is None:  # another process builds them: look again on the next pass
        return
    _index['done'] = True
    if built:
        log(decision='built the event DB indexes: ' + ', '.join(f'{n} in {s} s' for n, s in built))


def held_behind(event, payload, delivery, received):
    """tangentswarm #308: while the pending-replay queue has a delivery, a new one with a real
    action waits behind it (the deliveries run in order). Returns True when it was held."""
    from . import replayq
    with replayq.lock():
        if not replayq.entries() or all(a.kind == 'skip' for a in classify(event, payload, poke=False)):
            return False
        acts = _arrived(event, payload, received)
        replayq.hold(event, delivery, payload, received, 0, None, 'behind a held delivery')
    pr = next((a.pr for a in acts if a.pr), None)
    log(delivery=delivery, event=event, action=payload.get('action'), pr=pr, held=0,
        decision='held for replay behind an earlier delivery (GitHub rate limit or tooling error)')
    _add('handled', delivery, event, payload, decisions=[a.kind for a in acts],
         notes=['held for replay behind an earlier delivery (GitHub rate limit or tooling error)'], pr=pr)
    return True


def reload_boards():
    """tangentswarm #851: take a changed board config before the next delivery, so a repo that
    was just added to a board is not skipped as "not a swarm repo". Only the worker thread
    calls it, between two deliveries."""
    try:
        said = board.reload()
    except Exception as e:
        said = f'config reload failed: {type(e).__name__}: {e}'
    if said:
        log(decision=said)


REFUSED_HOLD = 86400.0  # s: a delivery waits this long for a refused config to be corrected


def _off_board(event, payload):
    """True when the delivery names a repo or a project that is on no board now."""
    if event == 'projects_v2_item':
        node = (payload.get('projects_v2_item') or {}).get('project_node_id')
        return bool(node) and board.for_project(node) is None
    repo = (payload.get('repository') or {}).get('full_name')
    return bool(repo) and board.for_repo(repo) is None


def drain(ex_factory=Executor):
    """Handle the inbox files oldest first (one thread).

    Codex on PR #861: no delivery is judged with boards that are older than the config file.
    While a new file settles (config.SETTLE), every delivery stays in the inbox, in order.
    While the file is refused or gone, which can last, only a delivery of a repo or project
    that is on no board waits, for up to REFUSED_HOLD s: the new file may add it. After one
    delivery waits, this pass does not reload, so a later one of its repo cannot overtake it."""
    waits = False
    for f in sorted(INBOX.glob('*.json')) if INBOX.is_dir() else []:
        delivery = f.stem
        if not waits:
            reload_boards()
        if board.reload_waits == board.SETTLING:
            return
        try:
            d = json.loads(f.read_text())
            delivery = d.get('delivery') or delivery
            if board.reload_waits == board.REFUSED and _off_board(d['event'], d['payload']) \
                    and time.time() - float(d.get('received') or 0) < REFUSED_HOLD:
                waits = True
                continue
            if not held_behind(d['event'], d['payload'], delivery, d.get('received')):
                handle(d['event'], d['payload'], delivery, ex_factory(), received=d.get('received'), hold=True)
        except OSError as e:  # the hold could not be written: the inbox file stays for the next pass
            log(delivery=delivery, error=f'not handled, kept in the inbox: {type(e).__name__}: {e}')
            return
        except Exception as e:
            log(delivery=delivery, error=f'{type(e).__name__}: {e}')
            _add('handled', delivery, '', error=f'{type(e).__name__}: {str(e)[:500]}')
        f.unlink(missing_ok=True)


def replay_pending(ex_factory=None, now=time.time, force=False):
    """tangentswarm #308: run the held deliveries oldest first, each from its first action that
    did not run, once the reset time is past (force: now). A new limit keeps the delivery and
    stops the pass. Returns [(delivery, notes)] of the deliveries that ran to the end."""
    from . import replayq
    ex_factory = ex_factory or Executor
    out = []
    with replayq.pass_lock() as got:
        if not got:
            return out
        while True:
            with replayq.lock():
                if not force and now() < replayq.until():
                    break
                ents = replayq.entries()
                if not ents:
                    break
                path, d = ents[0], replayq.read(ents[0])
            if d is None:
                with replayq.lock():
                    replayq.done(path)
                continue
            delivery = d.get('delivery') or path.stem
            ex = ex_factory()
            ex.steps_before = set(d.get('steps') or [])  # the side effects a held run did already
            try:
                acts = handle(d['event'], d['payload'], delivery, ex, received=d.get('received'),
                              start=int(d.get('start') or 0), replayed=True)
            except Exception as e:  # never a loop on one bad file: logged and dropped
                log(delivery=delivery, error=f'replay failed: {type(e).__name__}: {e}')
                _add('replayed', delivery, d.get('event') or '', error=f'{type(e).__name__}: {str(e)[:500]}')
                with replayq.lock():
                    replayq.done(path)
                continue
            with replayq.lock():
                if ex.held is not None:
                    replayq.again(path, ex.held, ex.limited, f'{acts[ex.held].kind} again', now(),
                                  steps=sorted(ex.steps | ex.steps_before))
                    break
                replayq.done(path)
            out.append((delivery, ex.done))
    return out


class Handler(BaseHTTPRequestHandler):
    keys = None
    wake = None
    store = None

    def log_message(self, *a):
        pass

    def _reply(self, code, text):
        body = text.encode()
        self.send_response(code)
        self.send_header('Content-Type', 'text/plain')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._reply(200, 'ok\n') if self.path == '/health' else self._reply(404, 'not found\n')

    def _received(self, *a, **kw):
        """The 'received' row, before the reply. A DB failure is logged and the delivery is
        still handled (webhook.log has it). Returns (row id, duplicate)."""
        try:
            return (self.store or eventdb.store()).add_received(*a, **kw)
        except Exception as e:
            log(decision='eventdb failed', error=f'{type(e).__name__}: {e}')
            return None, False

    def do_POST(self):
        if self.path.split('?')[0] != '/github':
            return self._reply(404, 'not found\n')
        event = self.headers.get('X-GitHub-Event', '')
        hdrs = dict(self.headers.items())
        try:
            n = int(self.headers.get('Content-Length') or 0)
        except ValueError:
            n = -1
        if n <= 0 or n > MAX_BODY:
            self._received(self.headers.get('X-GitHub-Delivery', ''), event, None, hdrs, None, None,
                           reason='bad length', error=f'Content-Length {n}')
            return self._reply(400, 'bad length\n')
        raw = self.rfile.read(n)
        delivery = self.headers.get('X-GitHub-Delivery', '') or hashlib.sha1(raw).hexdigest()
        if not signed(raw, self.headers.get('X-Hub-Signature-256', ''), self.keys or secrets()):
            log(delivery=delivery, event=event, decision='rejected: bad signature')
            # an unsigned body is not trusted: it is kept raw, but no field is read from it
            self._received(delivery, event, None, hdrs, raw, False, reason='bad signature')
            return self._reply(401, 'bad signature\n')
        try:
            payload = json.loads(raw)
        except ValueError:
            self._received(delivery, event, None, hdrs, raw, True, reason='bad json', error='bad json')
            return self._reply(400, 'bad json\n')
        if log_only(event):
            self._received(delivery, event, payload, hdrs, raw, True, reason='log-only', decisions=['log-only'])
            return self._reply(200, 'logged\n')
        try:
            kinds = [a.kind for a in classify(event, payload)]
        except Exception as e:
            kinds = [f'classify failed: {type(e).__name__}']
        _, dup = self._received(delivery, event, payload, hdrs, raw, True, decisions=kinds)
        if dup and (in_inbox(delivery) or _handled(delivery)):
            log(delivery=delivery, event=event, decision='duplicate delivery: skip')
            return self._reply(200, 'duplicate\n')
        if dup:  # Codex on PR #26: received before but never queued (a crash or a failed write)
            log(delivery=delivery, event=event, decision='redelivery of an unqueued delivery: queued')
        try:
            enqueue(event, delivery, payload)
        except OSError as e:  # recover_unqueued() queues it from the event DB later
            log(delivery=delivery, event=event, error=f'inbox write failed: {e}')
            return self._reply(500, 'not queued\n')
        if self.wake:
            self.wake.set()
        self._reply(200, 'queued\n')


def serve(port=PORT, host='127.0.0.1'):
    wake = threading.Event()
    Handler.wake = wake

    def worker():
        last_recover = 0.0
        while True:
            wake.wait(5)
            wake.clear()
            reload_boards()  # also with no delivery: do_POST classifies with these boards too
            if time.time() - last_recover >= 60:  # also at start: deliveries lost in a crash
                last_recover = time.time()
                index_events()
                try:
                    recover_unqueued()
                except Exception as e:
                    log(decision='recover failed', error=f'{type(e).__name__}: {e}')
            try:  # tangentswarm #308: held deliveries first, after the reset, in order
                replay_pending()
            except Exception as e:
                log(decision='pending replay failed', error=f'{type(e).__name__}: {e}')
            drain()
            try:
                flush_wakes()
            except Exception as e:
                log(decision='wake flush failed', error=f'{type(e).__name__}: {e}')
    threading.Thread(target=worker, name='webhook-worker', daemon=True).start()
    srv = ThreadingHTTPServer((host, port), Handler)
    log(decision=f'swarm-webhook listening on {host}:{port}')
    srv.serve_forever()


def main(argv=None):
    eventdb.set_source('webhook')
    ap = argparse.ArgumentParser(prog='swarm-webhook', description=__doc__.split('\n', 1)[0])
    ap.add_argument('--port', type=int, default=PORT)
    ap.add_argument('--classify', metavar='FILE', help='print the actions for a recorded {event, payload} file')
    ap.add_argument('--dry', action='store_true', help='with replay: print what would be done')
    ap.add_argument('cmd', nargs='?', choices=['replay'], help='replay: run the handlers on --pr N from its current state')
    ap.add_argument('--pr', type=int, action='append', default=[], help='PR number for replay (repeat for more)')
    ap.add_argument('--delivery', action='append', default=[],
                    help='replay a stored delivery from the event DB (its raw body), by delivery id')
    ap.add_argument('--pending', action='store_true',
                    help='replay the deliveries held after a GitHub rate limit now (tangentswarm #308)')
    a = ap.parse_args(argv)
    if a.cmd == 'replay':
        if not a.pr and not a.delivery and not a.pending:
            ap.error('replay needs --pr N, --delivery ID or --pending')
        rc = 0
        if a.pending:
            if a.dry:
                from . import replayq
                for p in replayq.entries():
                    d = replayq.read(p) or {}
                    print(f"HELD {d.get('delivery')} ({d.get('event')}) from action {d.get('start')}: {d.get('why')}")
            else:
                for d, notes in replay_pending(force=True):
                    print(f"REPLAY {d}: " + ('; '.join(notes) or 'nothing done'))
        for d in a.delivery:
            got = eventdb.store().body_of(d)
            if not got:
                rc = 1
                print(f"REPLAY {d}: not in the event DB (or not a good delivery)")
                continue
            ex = Executor(dry=a.dry)
            acts = handle(got[0], got[1], f'replay:{d}', ex)
            print(f"REPLAY {d} ({got[0]}): " + ('; '.join(ex.done) or 'nothing done'))
        for n in a.pr:
            try:
                acts, done = replay(n, Executor(dry=a.dry))
                print(f"REPLAY #{n}: " + ('; '.join(done) or 'nothing done'))
            except Exception as e:
                rc = 1
                print(f"REPLAY #{n}: failed: {type(e).__name__}: {str(e)[:200]}")
        return rc
    if a.classify:
        d = json.loads(Path(a.classify).read_text())
        for act in classify(d['event'], d['payload']):
            print(json.dumps(act.as_dict()))
        return 0
    localcfg.require('swarm-webhook')
    serve(a.port)
    return 0


if __name__ == '__main__':
    sys.exit(main())
