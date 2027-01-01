"""The swarm's project boards (Project 4, and Project 6: #45) and their Status columns, matched
by option id, never by name.

The board renames columns (Pending was shown as Staging, now as Merging: #795). Option ids stay the same,
so every reader maps a status value's optionId to the stable internal key below.
"""
import contextlib
import fcntl
import json
import os
import re
import time
from pathlib import Path

from . import config as _config, localcfg

PROJECT_ID = _config.get('project', 'id')  # private: ~/.config/tangentswarm/config.toml
STATUS_FIELD = _config.get('project', 'status_field')

# internal key -> option id
INBOX, TRIAGE, DISCUSS, BACKLOG, ACTIVE = 'Inbox', 'Triage', 'Discuss', 'Backlog', 'Active'
IN_PROGRESS, AUTO_REVIEW, NEEDS_INPUT = 'In Progress', 'Auto Review', 'Needs Input'
READY, STAGING, HUMAN_REVIEW = 'Ready', 'Pending', 'Human Review'  # STAGING keeps the internal key "Pending"
# tangentswarm #432 (Michal 2026-12-08 12:15 PM ET): the Parked column is now Blocked. It holds
# a card that waits only on unlanded tickets (native blocked-by links and the `blocked` label).
# The option id stays the same; OLD_NAMES maps the old name of a column to its key, in the
# config and in a Status value whose option id is not known. Worker-session parking
# (parking.py) is a different thing and keeps its name.
DONE, CANCELED, BLOCKED = 'Done', 'Canceled', 'Blocked'
OLD_NAMES = {'Parked': BLOCKED}
# tangentswarm #741 (Michal 2026-12-20 1:16 AM ET): the Merge Queue column, between Auto Review
# and Merging. It holds the PRs that passed the MinBot check and wait for the Merging place.
# It is optional: a board with no option id for it keeps them in Auto Review (Board.merge_queue).
MERGE_QUEUE = 'Merge Queue'
# tangentswarm #795 (Michal 2026-12-20 2:55 PM ET): the Pre-Merge column, between Auto Review and
# Merge Queue. It holds the PRs that passed the MinBot check while the swarm runs the checks that
# do not need the shared staging deploy, on many PRs at once (stagingplace.Place.premerge). Only a
# PR that passed them all enters Merge Queue. It is optional: a board with no option id for it
# (or with no Merge Queue) sends the PRs to Merge Queue (or Auto Review) as before (Board.pre_merge).
# The column that holds the one PR on the staging deploy keeps the key and option id "Pending".
# It is shown as Merging now (it was Staging): _SHOWN, ALIASES.
PRE_MERGE = 'Pre-Merge'
OPTIONAL_COLS = (PRE_MERGE, MERGE_QUEUE)  # a board may have no option id for these

COLUMNS = (INBOX, TRIAGE, DISCUSS, BACKLOG, ACTIVE, IN_PROGRESS, AUTO_REVIEW, PRE_MERGE, MERGE_QUEUE, NEEDS_INPUT, READY,
           STAGING, HUMAN_REVIEW, DONE, CANCELED, BLOCKED)
# tangentswarm #266: these columns hold draft pull requests only (workflow.md; sanity rule not-draft)
DRAFT_COLS = (IN_PROGRESS, NEEDS_INPUT, BLOCKED)


def _options(table):
    """{column key: option id} of a config options table. A column still under its old name
    there ("Parked" = ...) gives the id of its new key (tangentswarm #432)."""
    table = table if isinstance(table, dict) else {}
    old = {new: table.get(name) for name, new in OLD_NAMES.items()}
    return {c: table.get(c) or old.get(c) for c in COLUMNS}


OPTION = _options(_config.get('project', 'options'))
# tangentswarm #404: a PR card in one of these columns is held on purpose. No worker is started
# for it (the idle sweep), and a worker that stops there with a clean, pushed head is handled:
# it is parked, with no handoff and no incident (the Stop hook, the pane watcher). Deferred
# (#82, #1012) is a hold column with no option id in the config: board.column() gives its name.
DEFERRED = 'Deferred'
HOLD_COLS = (DEFERRED, BLOCKED, DISCUSS, NEEDS_INPUT, TRIAGE)


DEFAULT_OWNER = localcfg.OWNER  # the GitHub owner of a board with no owner key ([project] owner)
FLOW_SWARM, FLOW_MANAGER = 'swarm', 'manager'  # tangentswarm #220: who runs a board's flow
FLOWS = (FLOW_SWARM, FLOW_MANAGER)
MERGE_SCRIPT, MERGE_BOT = 'script', 'bot'  # tangentswarm #539: who merges a board's Ready column
MERGES = (MERGE_SCRIPT, MERGE_BOT)
# tangentswarm #1017: the shape of an issue card on the status page
CARD_ICONS = ('square', 'triangle', 'play')
DEFAULT_CHECKS = "the repo's own checks (see its README); they must pass"
# tangentswarm #563: the branch names no PR may have as its head are per repo. This list is
# the platform one (work is its integration branch; the others are its deploy and asset
# branches). On every other repo the default is main plus the repo's default branch, so a
# branch named work is an ordinary branch there (tanco PR #9 sat as a draft).
# tangentswarm #874: the platform list is [project] protected in the config (PLATFORM_PROTECTED).
PLATFORM_REPO = localcfg.MAIN_REPO
DEFAULT_PROTECTED = frozenset({'main'})


def _default_protected(repo):
    return PLATFORM_PROTECTED if repo == PLATFORM_REPO else DEFAULT_PROTECTED


def _protected(value, repos, number):
    """{repo: frozenset of names} of a board's protected key: one list for every repo, or a
    table {repo: list}. A wrong shape raises: a typo must not silently drop the protection."""
    def names(v):
        if isinstance(v, str) or not isinstance(v, (list, tuple)) or not all(isinstance(x, str) and x for x in v):
            raise ValueError(f"board {number}: protected must be a list of branch names, or a table "
                             f"{{repo: list}} (got {value!r})")
        return frozenset(v)
    if value is None:
        return {}
    if isinstance(value, dict):
        return {str(k): names(v) for k, v in value.items()}
    return {r: names(value) for r in repos}


PLATFORM_PROTECTED = (_protected(_config.get('project', 'protected'), [PLATFORM_REPO], 'project')
                      .get(PLATFORM_REPO, DEFAULT_PROTECTED))


def _per_repo(value, repos):
    """A config value that is one string for every repo, or a table {repo: string}."""
    if isinstance(value, dict):
        return {str(k): str(v) for k, v in value.items() if v}
    return {r: str(value) for r in repos} if value else {}


def _cloud_env(value, repos, number):
    """{repo: {agent: environment id}} of a board's cloud_env key (tangentswarm #1030). A wrong shape
    raises: a typo must not silently leave the cards of a repo in Backlog."""
    ok = isinstance(value or {}, dict) and all(
        r in repos and isinstance(v, dict) and all(a in ('codex', 'claude') and isinstance(i, str) and i.strip()
                                                   for a, i in v.items()) for r, v in (value or {}).items())
    if not ok:
        raise ValueError(f"board {number}: cloud_env must be a table {{repo of the board: {{codex or claude: "
                         f"environment id}}}} (got {value!r})")
    return {r: {a: i.strip() for a, i in v.items()} for r, v in (value or {}).items()}


class Board:
    """One project board the swarm runs (tangentswarm #45, Michal 2026-11-15 7:20 PM ET: the
    same flow on Project 4 with platform and on Project 6 with tangentswarm and
    methodology). Its node ids and option ids are private config.

    tangentswarm #220: a new board needs only its [[boards]] entry. The keys besides the ids:
      owner        the GitHub owner of the project (default tangentcode). A repo may be under
                   another owner (tangentstorm/b4 on a tangentcode board): every project call
                   uses the board's owner, never the repo's.
      window_code  {repo: code} of the worker windows <code>-<PR>-<slug> (default: the repo name)
      checks       the test command of the brief: one string, or {repo: string}
      base         the base branch: one string, or {repo: string} (default main)
      owner_bot    {name, url_file, key_file}: the bot woken for an exception, a worker's
                   question and a card that enters Ready. Each file is read at call time.
                   tangentswarm #450: optional "login" (one or a list: the bot's GitHub
                   login, whose answer to a Needs Input question counts as Michal's) and
                   "answer_key_file" (its key for POST /api/swarms/{b}/cards/{n}/bot-answer).
      exception_bot {name, url_file, key_file}: tangentswarm #439: the bot that gets only the
                   judgment exceptions of the plain Ready sweep (readysweep), so the swarm
                   still merges the board by script (owner_bot alone turns the sweep off).
                   Default: the owner bot (alerts.exception_bot).
      stall_bot    {name, url_file, key_file}: tangentswarm #707: the bot told when a worker of
                   the board is stuck (stuck.check, slots.clear_and_retry, slots.stuck_followup).
                   Default: the owner bot (MethBot on a "swarm" flow board), else SwarmBot (the
                   stall webhook or the swarmbot wake, as before). alerts.stall_bot.
      merge        tangentswarm #539: who merges the Ready column. "script": the plain Ready
                   sweep (readysweep). "bot": the owner bot, woken with the 'ready' POST
                   (readywake.post_bot). Default: "bot" on a board with an owner_bot key, else
                   "script". So owner_bot with merge = "script" gives the board its own bot
                   for every alert (exceptions, questions) while the script still merges.
                   "bot" needs an owner_bot key; "script" needs staging or the "swarm" flow.
      flow         "swarm" (default: the swarm's MinBot pass, MERGE-READY merge, Backlog pull
                   and launch) or "manager" (a manager bot merges from Ready and launches its
                   own workers: no automatic merge, no pull, no no-live-claude incident).
      hold_merge   tangentswarm #356: [repo, ...] whose PRs the swarm never merges (a done report
                   or MERGE-READY is refused, and the owner bot gets the exception); Michal
                   merges them by hand, and the merge event still runs the cleanup. true holds
                   every repo of the board. Default: none.
      name         the board's display name on the swarm page switcher (tangentswarm #216;
                   default: its repo names, for example "tangentswarm + methodology").
      cloud_env    tangentswarm #1030: the cloud environments of the repos, {repo: {agent: id}} with
                   agent codex or claude. A card with the `cloud` label starts a cloud worker
                   only when its repo has an id for its agent. Default: none.
      tracking_only tangentswarm #1017: true for a board that only tracks tickets whose work is done
                   outside the swarm. The swarm leaves each card alone that has no `swarm` label
                   (tracking.py). Not with staging. Keep flow = "swarm" for the opt-in label.
      card_icon    the shape of the board's issue cards on the status page: "square", "triangle"
                   or "play" (default: "triangle" with tracking_only, else "square"). An
                   opted-in issue of a tracking-only board always has the square.
      protected    tangentswarm #563: the branch names that are never a PR head and never a
                   worker branch: one list for every repo, or {repo: list}. Default: main
                   (tangentcode/platform: PLATFORM_PROTECTED). The repo's base branch and its
                   default branch are always added (protected_for)."""

    def __init__(self, number, id, status_field, option, repos, staging, owner=None, window_code=None,
                 checks=None, base=None, owner_bot=None, flow=None, hold_merge=None, name=None,
                 exception_bot=None, merge=None, protected=None, stall_bot=None, cloud_env=None,
                 tracking_only=None, card_icon=None):
        self.number, self.id, self.status_field = number, id, status_field
        self.option, self.repos, self.staging = dict(option), tuple(repos), bool(staging)
        if tracking_only not in (None, True, False):  # a typo must not silently let workers start
            raise ValueError(f"board {number}: tracking_only must be true or false (got {tracking_only!r})")
        self.tracking_only = bool(tracking_only)
        if self.tracking_only and self.staging:
            raise ValueError(f"board {number}: tracking_only does not go with staging")
        self.card_icon = card_icon or ('triangle' if self.tracking_only else 'square')
        if self.card_icon not in CARD_ICONS:
            raise ValueError(f"board {number}: card_icon must be one of {', '.join(CARD_ICONS)} (got {card_icon!r})")
        self.owner = str(owner or DEFAULT_OWNER)
        self.window_code = _per_repo(window_code, self.repos)
        self.checks = _per_repo(checks, self.repos)
        self.base = _per_repo(base, self.repos)
        self.protected = _protected(protected, self.repos, number)
        self.cloud_env = _cloud_env(cloud_env, self.repos, number)
        self.owner_bot = dict(owner_bot) if isinstance(owner_bot, dict) and owner_bot.get('url_file') else None
        self.exception_bot = (dict(exception_bot) if isinstance(exception_bot, dict) and exception_bot.get('url_file')
                              else None)
        self.stall_bot = dict(stall_bot) if isinstance(stall_bot, dict) and stall_bot.get('url_file') else None
        self.flow = str(flow or FLOW_SWARM).strip().lower()
        self.name = str(name or '').strip() or (' + '.join(r.split('/')[-1] for r in self.repos)
                                                 or f'Project {number}')
        if self.flow not in FLOWS:
            raise ValueError(f"board {number}: flow must be one of {', '.join(FLOWS)} (got {flow!r})")
        self.merge = str(merge or (MERGE_BOT if self.owner_bot else MERGE_SCRIPT)).strip().lower()
        # a typo, or a value that leaves nobody to merge, must not silently stop the merges
        if self.merge not in MERGES:
            raise ValueError(f"board {number}: merge must be one of {', '.join(MERGES)} (got {merge!r})")
        if self.merge == MERGE_BOT and not self.owner_bot:
            raise ValueError(f"board {number}: merge = \"bot\" needs an owner_bot with a url_file")
        if merge and self.merge == MERGE_SCRIPT and not (self.staging or self.flow == FLOW_SWARM):
            raise ValueError(f"board {number}: merge = \"script\" needs staging or flow \"swarm\" "
                             f"(the plain Ready merge does not run on a manager board)")
        if hold_merge is True:
            self.hold_merge = frozenset(self.repos)
        elif hold_merge in (None, False):
            self.hold_merge = frozenset()
        elif isinstance(hold_merge, (list, tuple)) and all(isinstance(r, str) for r in hold_merge):
            self.hold_merge = frozenset(hold_merge)
        else:  # a typo must not silently turn the hold off
            raise ValueError(f"board {number}: hold_merge must be true or a list of repos (got {hold_merge!r})")

    def __repr__(self):
        return f"Board({self.number}, {', '.join(self.repos)})"

    @property
    def manager(self):
        """True when a manager bot runs this board's flow (tangentswarm #220)."""
        return self.flow == FLOW_MANAGER

    @property
    def bot_merges(self):
        """tangentswarm #539: True when the board's own owner bot merges its Ready column (it
        gets the 'ready' POST, and the plain Ready sweep stays off). Who gets the alerts is
        another question: alerts.owner_bot."""
        return self.merge == MERGE_BOT and bool(self.owner_bot)

    @property
    def swarm_flow(self):
        """True for a board without staging whose flow the swarm runs (Project 6 today): the
        MERGE-READY merge (p6merge), the Backlog pull and the no-AI launch (tslaunch)."""
        return not self.staging and self.flow == FLOW_SWARM

    @property
    def merge_queue(self):
        """tangentswarm #741: True when the PRs that wait for this board's Merging place sit in
        the Merge Queue column: the board has a staging site and an option id for the column.
        Else they wait in Auto Review, as before (queue_col)."""
        return self.staging and bool(self.option.get(MERGE_QUEUE))

    @property
    def queue_col(self):
        """The column of the PRs that wait for the Merging place (tangentswarm #741)."""
        return MERGE_QUEUE if self.merge_queue else AUTO_REVIEW

    @property
    def pre_merge(self):
        """tangentswarm #795: True when a PR that passed the MinBot check goes to the Pre-Merge
        column first: the board has Merge Queue and an option id for Pre-Merge."""
        return self.merge_queue and bool(self.option.get(PRE_MERGE))

    @property
    def pass_col(self):
        """The column a PR goes to when it passes the MinBot check (tangentswarm #795):
        Pre-Merge, else the queue column (queue_col)."""
        return PRE_MERGE if self.pre_merge else self.queue_col

    def window_for(self, repo):
        # tangentswarm #594: a window code has no dot (tmux reads "window.pane"): minavo.app
        # gives minavoapp
        return self.window_code.get(repo) or re.sub(r'[^A-Za-z0-9_-]+', '', repo.split('/')[-1])

    def checks_for(self, repo):
        return self.checks.get(repo) or DEFAULT_CHECKS

    def base_for(self, repo):
        return self.base.get(repo) or 'main'

    def cloud_env_for(self, repo, agent):
        """The cloud environment id of agent for repo, or None (tangentswarm #1030)."""
        return (self.cloud_env.get(repo) or {}).get(agent)

    def protected_for(self, repo, default_branch=None):
        """The branch names of repo that are never a PR head (tangentswarm #563): its
        protected list (default: main; the platform list on tangentcode/platform), plus its
        base branch and, when the caller knows it, its default branch."""
        names = self.protected.get(repo)
        names = _default_protected(repo) if names is None else names
        return frozenset(names) | {self.base_for(repo)} | ({default_branch} if default_branch else set())

    def holds_merge(self, repo):
        """True when the swarm must not merge repo's PRs (tangentswarm #356: Michal merges them)."""
        return repo in self.hold_merge


def _board(d, options, default_staging):
    return Board(int(d['number']), d.get('id'), d.get('status_field'), options, d.get('repos') or [],
                 d.get('staging', default_staging), owner=d.get('owner'), window_code=d.get('window_code'),
                 checks=d.get('checks'), base=d.get('base'), owner_bot=d.get('owner_bot'), flow=d.get('flow'),
                 hold_merge=d.get('hold_merge'), name=d.get('name'), exception_bot=d.get('exception_bot'),
                 merge=d.get('merge'), protected=d.get('protected'), stall_bot=d.get('stall_bot'),
                 cloud_env=d.get('cloud_env'), tracking_only=d.get('tracking_only'), card_icon=d.get('card_icon'))


def _staged(value, repos, number):
    """The repos of a board entry that go through the staging site (tangentswarm #594).
    value is the entry's staging key: false (none), a list of repos (those), or true. The
    staging cascade serves tangentcode/platform only, so true means that repo when the entry
    has it next to other repos, else every repo of the entry (one repo, or a placeholder
    config). A wrong shape or a repo that is not in the entry raises: a typo must not
    silently change which flow a repo gets."""
    repos = tuple(repos)
    if value is True:
        return (PLATFORM_REPO,) if PLATFORM_REPO in repos and len(repos) > 1 else repos
    if value in (None, False):
        return ()
    if isinstance(value, (list, tuple)) and all(isinstance(r, str) for r in value):
        unknown = [r for r in value if r not in repos]
        if unknown:
            raise ValueError(f"board {number}: staging names {', '.join(unknown)}, which is not in its repos")
        return tuple(r for r in repos if r in value)
    raise ValueError(f"board {number}: staging must be true, false or a list of repos (got {value!r})")


def _per_part(value, repos, every=True):
    """A per-repo config value for one part of a split entry: a table keeps the rows of the
    part's repos; one value for every repo stays (every) or is dropped."""
    if isinstance(value, dict):
        return {k: v for k, v in value.items() if k in repos}
    return value if every else None


def _project_boards(d, options):
    """The boards of the [project] entry (tangentswarm #594): [the staging board] or, when the
    entry has repos that do not go through the staging site, [the staging board, the flow
    part]. The flow part is a Board of the same project (number, ids, options, owner, bots)
    with staging off and the other repos: they run the flow of a board without staging (the
    no-AI launch into ~/ver/<repo name>.<slug>, the MinBot pass, the Ready merge), and every
    reader that asks for a repo's board (for_repo) gets that part. The window code of the
    entry as ONE string (the default mn) is the staged repos' only: mn-<PR>-<slug> names a
    platform PR, so another repo gets its own code (window_code table, else its name)."""
    repos = tuple(d.get('repos') or [])
    staged = _staged(d.get('staging', True), repos, int(d['number']))
    rest = tuple(r for r in repos if r not in staged)
    if not staged or not rest:
        return [_board(d, options, True)]
    hold = d.get('hold_merge')
    code = d.get('window_code')
    main = _board(dict(d, repos=list(staged), staging=True, protected=_per_part(d.get('protected'), staged),
                       window_code=_per_part(code, staged), checks=_per_part(d.get('checks'), staged),
                       base=_per_part(d.get('base'), staged), cloud_env=_per_part(d.get('cloud_env'), staged),
                       hold_merge=hold if hold in (None, False, True) else [r for r in hold if r in staged]),
                  options, True)
    part = _board(dict(d, repos=list(rest), staging=False, name=None, window_code=_per_part(code, rest, every=False),
                       protected=_per_part(d.get('protected'), rest), checks=_per_part(d.get('checks'), rest),
                       base=_per_part(d.get('base'), rest), cloud_env=_per_part(d.get('cloud_env'), rest),
                       hold_merge=hold if hold in (None, False, True) else [r for r in hold if r in rest]),
                  options, False)
    return [main, part]


def _config_boards(cfg):
    """Every board of the config cfg, the [project] entry's first."""
    p4 = dict(cfg.get('project') or {})
    p4.setdefault('number', 0)  # not set: the daemons refuse to start (localcfg.require)
    p4.setdefault('repos', [])
    return _project_boards(p4, _options(p4.get('options'))) + [
        _board(b, _options(b.get('options')), False) for b in cfg.get('boards') or []]


def _by_id(boards):
    return {v: k for b in boards for k, v in b.option.items() if v}  # option ids are unique per board


BOARDS = _config_boards(_config.load())
DEFAULT = BOARDS[0]
REPOS = tuple(r for b in BOARDS for r in b.repos)
BY_ID = _by_id(BOARDS)
_refused = None  # the error of the last config that reload() refused: told once
SETTLING, REFUSED = 'settling', 'refused'
reload_waits = None  # why the boards are older than the config file now: SETTLING, REFUSED or None


def reload():
    """tangentswarm #851: read the boards again when the config file changed, so a long-lived
    process knows a repo that was added to a board after it started. Returns a line for the
    log, or None when nothing changed. Call it between two units of work, from one thread: a
    Board that a caller holds is not changed. A config that cannot be read, or that has a bad
    board or no [project] id, is refused: the old boards stay, and it is told once.
    reload_waits says after each call if the file has a config that is not in use yet.
    Values that another module read at its import stay until a restart."""
    global BOARDS, DEFAULT, REPOS, BY_ID, OPTION, PROJECT_ID, STATUS_FIELD, _refused, reload_waits
    try:
        got = _config.changed()
        if not got:
            _refused = reload_waits = None
            return None
        cfg, stamp = got
        if PROJECT_ID and not (cfg.get('project') or {}).get('id'):
            raise ValueError('no [project] id')
        boards = _config_boards(cfg)
    except _config.Settling:
        reload_waits = SETTLING
        return None
    except Exception as e:
        reload_waits = REFUSED
        why = f"{type(e).__name__}: {str(e)[:200]}"
        if why == _refused:
            return None
        _refused = why
        return f"config reload refused, the old boards stay: {why}"
    old = set(all_repos())
    _config.keep(cfg, stamp)
    BOARDS, DEFAULT, BY_ID, _refused = boards, boards[0], _by_id(boards), None
    reload_waits = None
    REPOS = tuple(r for b in boards for r in b.repos)
    OPTION, PROJECT_ID, STATUS_FIELD = DEFAULT.option, DEFAULT.id, DEFAULT.status_field
    new = set(all_repos())
    return 'config reloaded' + ''.join(f"; {what}: {', '.join(sorted(rs))}" for what, rs in
                                       (('new repos', new - old), ('removed repos', old - new)) if rs)


def for_repo(repo):
    """The board whose repos include repo, or None (a repo the swarm does not run)."""
    return next((b for b in BOARDS if repo in b.repos), None)


def same_project(a, b):
    """True when boards a and b are parts of one GitHub project (tangentswarm #594)."""
    return a is b or (a is not None and b is not None and str(a.number) == str(b.number)
                      and str(a.owner).lower() == str(b.owner).lower() and a.id == b.id)


def parts(b):
    """Every board of b's project, in config order (tangentswarm #594): [b] for most boards;
    the staging board and its flow part for a [project] entry with both kinds of repo. A board
    that is not in BOARDS (a test's own Board) is its only part. Read at call time."""
    found = [x for x in BOARDS if same_project(x, b)]
    return found if any(x is b for x in found) else [b]


def projects():
    """The first part of each project, in config order: one board for each GitHub project
    (tangentswarm #594), for a reader that takes a project's cards of every repo."""
    out = []
    for b in BOARDS:
        if not any(same_project(b, x) for x in out):
            out.append(b)
    return out


def part_for(b, repo):
    """The part of b's project whose repos include repo, or None (tangentswarm #594). A caller
    that has a board by its number or project id, and then learns the card's repo, takes the
    part with this: the two parts of Project 4 run two flows."""
    if b is None:
        return None
    return next((x for x in parts(b) if repo in x.repos), None)


def project_repos(b):
    """The repos of every part of b's project."""
    return tuple(dict.fromkeys(r for x in parts(b) for r in x.repos))


def for_project(node_id, repo=None):
    """The board with this project node id, or None. A project with two parts (tangentswarm
    #594) gives its first part (the staging board); with repo, the part that has the repo."""
    b = next((b for b in BOARDS if node_id and b.id == node_id), None)
    return b if repo is None or b is None else part_for(b, repo)


def by_number(number, repo=None):
    """The board with this project number, or None. A project with two parts (tangentswarm
    #594) gives its first part (the staging board); with repo, the part that has the repo."""
    b = next((b for b in BOARDS if str(b.number) == str(number)), None)
    return b if repo is None or b is None else part_for(b, repo)


def protected_branches(repo, default_branch=None):
    """The branch names of repo that are never a PR head (tangentswarm #563), per repo. A repo
    on no board (or an unknown one, None) has the default: main, plus its default branch."""
    b = for_repo(repo) if repo else None
    if b is not None:
        return b.protected_for(repo, default_branch)
    return frozenset(_default_protected(repo)) | ({default_branch} if default_branch else set())


def protected_anywhere():
    """Every name that is protected on some repo of some board, plus the platform list
    (tangentswarm #563). The launch never gives a worker a branch with one of these names,
    on any repo: such a name is refused at handoff where it is protected. Read at call time."""
    out = set(PLATFORM_PROTECTED) | set(DEFAULT_PROTECTED)
    for b in BOARDS:
        for r in b.repos:
            out |= b.protected_for(r)
    return frozenset(out)


def owner_of(number):
    """The GitHub owner of project number (its board's owner; DEFAULT_OWNER for a project the
    swarm does not run, such as an incident board)."""
    b = by_number(number)
    return b.owner if b else DEFAULT_OWNER


def split_ref(ref, repo=None):
    """(owner, number) of a project. ref is a Board, "owner/number", or a bare number. A project
    number is not unique across owners (Codex on PR #876), so a bare number needs a rule. With repo:
    the board that has repo when its number matches, else the project of repo's owner. With no
    repo: the first configured board with the number. A wrong ref raises ValueError."""
    if isinstance(ref, Board):
        return ref.owner, int(ref.number)
    owner, slash, n = str(ref).strip().rpartition('/')
    if not n.isdigit() or (slash and (not owner or '/' in owner)):
        raise ValueError(f'a project must be a number or "owner/number" (got {ref!r})')
    if owner:
        return owner, int(n)
    if repo:
        b = for_repo(repo)
        return (b.owner if b and str(b.number) == n else repo.split('/')[0]), int(n)
    return owner_of(n), int(n)


def by_ref(ref, repo=None):
    """The first configured board of the project that split_ref names, or None."""
    return next((b for b in BOARDS if is_project(b, ref, repo)), None)


def is_project(b, ref, repo=None):
    """True when board b is (a part of) the project that split_ref names: owner and number."""
    owner, n = split_ref(ref, repo)
    return b is not None and str(b.number) == str(n) and str(b.owner).lower() == owner.lower()


def flow_repos():
    """The repos of the boards that run the swarm flow without staging (Board.swarm_flow),
    read at call time (tests replace BOARDS)."""
    return tuple(r for b in BOARDS if b.swarm_flow for r in b.repos)


def is_flow_repo(repo):
    b = for_repo(repo)
    return bool(b and b.swarm_flow)


def _name(repo):
    return repo.split('/')[-1].lower()


def same_name(repo, repos=None):
    """The other configured repos with repo's name under another owner (one/shared and
    two/shared): their worker trees ~/ver/shared.<slug> and plain clones would collide."""
    repos = all_repos() if repos is None else repos
    return tuple(r for r in repos if r != repo and _name(r) == _name(repo))


def all_repos():
    """Every board's repos, read at call time (tests replace BOARDS)."""
    return tuple(dict.fromkeys(r for b in BOARDS for r in b.repos))


def checkout_name(folder, repos=None):
    """The plain checkout name of a folder under the agent root: <name> itself or the <name>
    of a worker tree <name>.<slug>. tangentswarm #594: a repo name can have a dot (minavo.app:
    its checkout is ~/ver/minavo.app and its worker trees are ~/ver/minavo.app.<slug>), so the
    text before the first dot is not always the name. The longest configured repo name that
    is the folder or its prefix wins; with none, the text before the first dot, as before."""
    folder = str(folder or '')
    low, best = folder.lower(), ''
    for r in (all_repos() if repos is None else repos):
        n = _name(r)
        if (low == n or low.startswith(n + '.')) and len(n) > len(best):
            best = n
    return folder[:len(best)] if best else folder.split('.', 1)[0]


def origin_repo(path):
    """owner/name of the origin remote of the git tree at path, or None."""
    import subprocess
    try:
        r = subprocess.run(['git', '-C', str(path), 'config', '--get', 'remote.origin.url'], capture_output=True,
                           text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r'[:/]([^/:]+)/([^/]+?)(?:\.git)?/?$', (r.stdout or '').strip())
    return f"{m.group(1)}/{m.group(2)}" if r.returncode == 0 and m else None


# tangentswarm #538: a worker tree is one the swarm made, never a tree made by hand with the
# same name pattern (~/ver/implish.rtl-eval). The record is a marker file in the tree's own git
# directory (<plain clone>/.git/worktrees/<id>/swarm-worker): it is not in the work tree, so it
# never makes the tree dirty, and git removes it together with the tree.
MARKER = 'swarm-worker'


def tree_gitdir(path):
    """The git directory of the linked worktree at path (the "gitdir:" line of its .git file),
    or None: no tree there, or a plain clone (its .git is a directory)."""
    try:
        text = (Path(path) / '.git').read_text()
    except (OSError, UnicodeDecodeError):
        return None
    m = re.match(r'gitdir:\s*(.+?)\s*$', text)
    if not m:
        return None
    d = Path(m.group(1))
    return d if d.is_absolute() else (Path(path) / d).resolve()


def mark_tree(path):
    """Record that the swarm made the worktree at path. Raises OSError when it is not a linked
    worktree or the marker cannot be written; safe to run again."""
    d = tree_gitdir(path)
    if d is None or not d.is_dir():
        raise OSError(f"{path} is not a linked git worktree: no swarm marker written")
    (d / MARKER).write_text(f"made by tangentswarm {time.strftime('%Y-%m-%dT%H:%M:%S%z')}\n")
    return d / MARKER


def is_marked(path):
    d = tree_gitdir(path)
    return bool(d and (d / MARKER).is_file())


SWEEP_BRIEF_RE = re.compile(r'# (\S+) PR #\d+: pick up idle work.*?\bon branch (\S+) is ', re.S)


def legacy_brief(repo, name, briefs=None):
    """True when the swarm wrote a worker brief for the tree named <repo name>.<slug>. It is the
    record of a worker tree that the swarm made before it wrote the marker (tangentswarm #538);
    a tree made by hand has no brief. Two kinds of brief count:
      - the launch brief <window code>-<PR>-<slug>.md (tslaunch);
      - the idle sweep's brief sweep-<repo name>-<PR>.md (sweep.write_brief; Codex on PR #556:
        a PR that the sweep adopted has no launch brief). Its name has no slug, so its text is
        read: its title names the repo (owner/name) and its first line the branch."""
    if briefs is None:
        from . import brief
        briefs = brief.BRIEF_DIR
    code, slug = window_code(repo), name[len(_name(repo)) + 1:]
    try:
        files = os.listdir(briefs)
    except OSError:
        return False
    pat = re.compile(rf'{re.escape(code)}-\d+-{re.escape(slug)}\.md', re.I)
    if any(pat.fullmatch(f) for f in files):
        return True
    from . import worktrees
    sweep = re.compile(rf'sweep-{re.escape(_name(repo))}-\d+\.md', re.I)
    for f in files:
        if not sweep.fullmatch(f):
            continue
        try:
            m = SWEEP_BRIEF_RE.match((Path(briefs) / f).read_text()[:2000])
        except (OSError, UnicodeDecodeError):
            continue
        if not m or m.group(1).lower() != repo.lower():
            continue
        try:  # Codex on PR #556: the sweep writes the brief of any branch, also one that
            found = worktrees.branch_slug(m.group(2))  # is no worker branch name (feature+test)
        except worktrees.WorktreeError:
            continue  # no worker tree has that branch: skipped, like a brief that cannot be read
        if found.lower() == slug.lower():
            return True
    return False


def swarm_made(repo, name, path):
    """True when the swarm made the tree at path, named <repo name>.<slug>: it has the marker
    (mark_tree), or the swarm wrote a worker brief for it before there was a marker."""
    return is_marked(path) or (tree_gitdir(path) is not None and legacy_brief(repo, name))


def worktree_repo(name, path=None, origin=None, made=None):
    """The repo of a worker worktree named <repo name>.<slug> (tangentswarm #19, #220), on a
    board that runs the swarm flow, or None. A manager board launches its own workers, so its
    trees are never swarm worker trees.

    tangentswarm #538: the name alone does not make a worker tree. With a path, the tree there
    must be one the swarm made (made(repo, name, path), default swarm_made): a tree made by
    hand (~/ver/implish.rtl-eval) is None, so no cap counts it and no cleanup removes it.
    With no path there is no tree to check: the answer is what the name says, for a caller
    that only reads a name. Every caller that acts on a tree gives its path.

    Codex on PR #276: two configured repos may share a name under two owners. Then the name
    alone says nothing: the tree's origin remote (origin(path), default origin_repo) decides,
    and with no path or no matching origin the answer is None, never the first match."""
    found = [r for r in flow_repos() if name.lower().startswith(_name(r) + '.') and len(name) > len(_name(r)) + 1]
    if not found:
        return None
    if len(found) == 1 and not same_name(found[0]):
        repo = found[0]
    elif path is None:
        return None
    else:
        o = (origin or origin_repo)(path)
        repo = next((r for r in found if o and r.lower() == o.lower()), None)
    if repo is None or path is None:
        return repo
    return repo if (made or swarm_made)(repo, name, path) else None


def window_code(repo):
    """The window code of repo's worker windows, or None for a repo on no board. A repo with no
    window_code key whose default code (its name) another configured repo also has gets
    <owner>-<name> (Codex on PR #276: mergecleanup closes windows by code and PR number)."""
    b = for_repo(repo)
    if b is None:
        return None
    if repo in b.window_code:
        return b.window_code[repo]
    code = b.window_for(repo)
    taken = {x.window_for(r) for x in BOARDS for r in x.repos if r != repo}
    return f"{repo.split('/')[0]}-{code}" if code in taken else code


# Timeline status-change events carry the column name as it was at the time.
ALIASES = {STAGING: {'Approved', 'Staging', 'Merging'}, BLOCKED: set(OLD_NAMES)}  # #795: Merging


def by_name(name):
    """The column key of a Status name with no known option id: the name itself, or the new
    key of an old name (tangentswarm #432: 'Parked' is BLOCKED)."""
    return OLD_NAMES.get(name, name)


def column(value):
    """Internal key for a Status field value {name, optionId}; the name only if the id is unknown."""
    value = value or {}
    return BY_ID.get(value.get('optionId')) or by_name(value.get('name'))


def event_names(*keys):
    """Every name a timeline event may use for these columns."""
    return set(keys).union(*(ALIASES.get(k, set()) for k in keys))


# Ordering (methodology#60): keep the flow full first; within that, a fast-track PR jumps
# the queue at every step. A PR is fast-track when it, or an issue it closes, has one of
# these labels.
FAST_TRACK_RE = re.compile(r'^\s*(fast[- _]?track|high[- _]?priority|priority[: /_-]*high)\s*$', re.I)
FAST_TRACK, MILESTONE, NORMAL = -1, 0, 1


def is_fast_track(labels):
    return any(FAST_TRACK_RE.match(l or '') for l in labels)


# tangentswarm #958: a fix for a red main blocks every deploy, so its launch goes with the
# fast-track ones, also with no label yet. Its ticket is titled "Main red: ..." (the draft PR of a
# launch has the same title). Only the start of the title counts: a ticket about red mains is no fix.
MAIN_RED_RE = re.compile(r'^\s*(main([- ]|\s+is\s+)red|red[- ]main)(\s*:|\s+-\s|\s*$)', re.I)


def is_main_red(title):
    return bool(MAIN_RED_RE.match(title or ''))


def starts_first(labels, title):
    """True when a launch goes ahead of the normal ones (tangentswarm #958): a fast-track label,
    or a fix for a red main."""
    return is_fast_track(labels) or is_main_red(title)


def priority_rank(fast_track, priority_milestone):
    """-1 fast-track, 0 priority milestone, 1 the rest. Lower goes first."""
    return FAST_TRACK if fast_track else (MILESTONE if priority_milestone else NORMAL)


# Only ONE fast-track ticket is active at a time (methodology PR #63). Several tickets may
# carry the label; the active one keeps the fast-track rank until it enters Human Review,
# is done or canceled, loses the label, or stalls (FT_STALL below). Then the candidate furthest along the board
# (lowest number on a tie) becomes active. A ticket is an issue or a PR: a PR counts as
# the issues it closes and itself. The swarm-promoted daemon keeps FT_STATE current; the
# other readers (swarm-tick, swarm-flow, hr-gate) read it with active_fast_track().
FT_STATE = Path(os.environ.get('SWARM_FASTTRACK_STATE',
                               str(Path.home() / '.local' / 'state' / 'swarm-fasttrack.json')))
FT_STAGES = (INBOX, TRIAGE, DISCUSS, BACKLOG, ACTIVE, IN_PROGRESS, NEEDS_INPUT, AUTO_REVIEW, PRE_MERGE, MERGE_QUEUE, READY,
             STAGING)
# tangentswarm #201: platform #646 held the place for four days in Auto Review. The active
# ticket is stalled when, from In Progress on, no card that carries it moved and no head was
# pushed for FT_STALL seconds. Then the place goes to the next fast-track candidate (pick_active
# order) and Michal is told. A stalled ticket is not a candidate again until a card that
# carries it moves or gets a push. With no other candidate it keeps the place, and Michal is
# told once. No label changes.
FT_STALL = int(os.environ.get('SWARM_FASTTRACK_STALL', '7200'))
FT_CLOCK_STAGES = (IN_PROGRESS, NEEDS_INPUT, AUTO_REVIEW, PRE_MERGE, MERGE_QUEUE, READY, STAGING)
_SHOWN = {STAGING: 'Merging'}  # internal key -> board name (tangentswarm #795: it was Staging)


def shown(col):
    """The name a column is shown with (tangentswarm #795: the key "Pending" is shown as Merging)."""
    return _SHOWN.get(col, col)


def _ft_tickets(it):
    """The fast-track tickets an item carries: itself if labeled, and each labeled issue it closes."""
    tickets = [it['number']] if is_fast_track(it.get('labels') or ()) else []
    return tickets + [c['number'] for c in it.get('closes') or () if is_fast_track(c.get('labels') or ())]


def ft_candidates(items):
    """{ticket number: stage index} for fast-track tickets that may be active.
    items: [{number, kind ('Issue'|'PullRequest'), state, col, labels, closes: [{number, labels}]}]."""
    out = {}
    released = _ft_released(items)
    for it in items:
        if it.get('state') != 'OPEN' or it.get('col') not in FT_STAGES:
            continue
        stage = FT_STAGES.index(it['col'])
        for t in _ft_tickets(it):
            if t not in released:
                out[t] = max(out.get(t, -1), stage)
    return out


def _ft_released(items):
    # Codex on PR #26: an issue card stays in Active while its PR moves on, so the issue was
    # still a candidate after its PR reached Human Review. A ticket whose PR is past Merging
    # (Human Review) is released, with the issues that PR closes.
    released = set()
    for it in items:
        if it.get('state') == 'OPEN' and it.get('kind') == 'PullRequest' and it.get('col') == HUMAN_REVIEW:
            released.add(it['number'])
            released.update(c['number'] for c in it.get('closes') or ())
    return released


def ft_progress(items):
    """{ticket: signature} (tangentswarm #201). The signature is the sorted [number, column,
    head] of every open card that carries the ticket: a card move or a push changes it."""
    out = {}
    for it in items:
        if it.get('state') != 'OPEN' or it.get('col') not in FT_STAGES:
            continue
        for t in _ft_tickets(it):
            out.setdefault(t, []).append([it['number'], it['col'], it.get('head') or ''])
    return {t: sorted(v) for t, v in out.items()}


def pick_active(cands, prev):
    """prev while it is still a candidate; else the furthest stage, then the lowest number."""
    if prev in cands:
        return prev
    if not cands:
        return None
    return min(cands, key=lambda t: (-cands[t], t))


def active_fast_track(path=None):
    """The active fast-track ticket number from FT_STATE, or None."""
    try:
        v = json.loads((path or FT_STATE).read_text()).get('active')
        return int(v) if v is not None else None
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def _ft_load(path):
    try:
        d = json.loads(path.read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


@contextlib.contextmanager
def _ft_lock(path):
    """One writer of the fast-track state at a time: the daemon pass, the notice sender
    thread and other processes that read the columns (Codex on PR #224)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_suffix('.lock'), 'a') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _ft_save(path, d):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(d))
    os.replace(tmp, path)


def _span(secs):
    m = int(secs // 60)
    return f"{m // 60} h {m % 60} min" if m >= 60 else f"{m} min"


def stall_notice(t, col, secs, nxt):
    """The plain notice to Michal when the active fast-track ticket t is stalled (#201)."""
    head = (f"Fast-track #{t} is stalled: no card move and no push for {_span(secs)}"
            f" (it is in {_SHOWN.get(col, col)}).")
    if nxt is not None:
        return (f"{head} The fast-track place goes to #{nxt}. #{t} can take it again after"
                f" a card move or a push. Please unblock #{t} or remove its fast-track label.")
    return f"{head} No other fast-track ticket waits, so it keeps the place. Please unblock it."


def update_active(items, path=None, now=None):
    """Recompute and save the active fast-track ticket. Returns (active, previous).
    A stalled active ticket (FT_STALL) gives the place to the next candidate, and the
    notice for Michal is queued in the state file ('untold'; ft_tell sends it)."""
    path = path or FT_STATE
    now = time.time() if now is None else now
    with _ft_lock(path):
        return _update_active(items, path, now)


def _update_active(items, path, now):
    old = _ft_load(path)
    prev = active_fast_track(path)
    cands, prog = ft_candidates(items), ft_progress(items)
    # A stalled ticket stays out while its cards are unchanged; a move or a push frees it.
    stalled = {}
    for k, sig in (old.get('stalled') or {}).items():
        if k.isdigit() and int(k) in cands and prog.get(int(k)) == sig:
            stalled[int(k)] = sig
    free = {t: s for t, s in cands.items() if t not in stalled}
    act = pick_active(free, prev)
    since, told, untold = old.get('since'), old.get('told'), list(old.get('untold') or [])
    if act != prev or old.get('sig') != prog.get(act) or not isinstance(since, (int, float)):
        since, told = now, False
    if act is not None and FT_STAGES[cands[act]] in FT_CLOCK_STAGES and now - since >= FT_STALL:
        col = FT_STAGES[cands[act]]
        others = {t: s for t, s in free.items() if t != act}
        nxt = pick_active(others, None)
        if nxt is not None:
            untold.append({'pr': act, 'key': f"ft-stall:{act}:{since:.0f}",
                           'text': stall_notice(act, col, now - since, nxt)})
            stalled[act] = prog.get(act)
            act, since, told = nxt, now, False
        elif not told:
            untold.append({'pr': act, 'key': f"ft-stall:{act}:{since:.0f}",
                           'text': stall_notice(act, col, now - since, None)})
            told = True
    new = {'active': act, 'candidates': sorted(cands), 'sig': prog.get(act), 'since': since,
           'told': told, 'stalled': {str(t): s for t, s in stalled.items()}, 'untold': untold}
    if new != old or not path.exists():
        _ft_save(path, new)
    return act, prev


def ft_tell(send, path=None):
    """Send each queued stall notice with send(text, key, pr) -> bool. A notice that was not
    delivered stays queued for the next pass. Returns the texts sent. It may block on the
    network: swarm-promoted runs it in its own thread (promoted.tell_stalls), never in a pass."""
    path = path or FT_STATE
    d = _ft_load(path)
    sent = []
    for n in d.get('untold') or []:
        try:
            ok = send(n['text'], n['key'], n.get('pr'))
        except Exception:
            ok = False
        if ok:
            sent.append(n)
    if sent:
        with _ft_lock(path):
            d = _ft_load(path)  # keep any notice queued meanwhile
            d['untold'] = [n for n in d.get('untold') or [] if n not in sent]
            _ft_save(path, d)
    return [n['text'] for n in sent]


def pick_key(item, active=None):
    """The ONE pick order of the swarm (tangentswarm #35, Michal 2026-11-15 6:09 PM ET): every
    picker (launch, fill Ready -> Merging, promote Merging -> Human Review, the MinBot check,
    swarm-tick) sorts by this key. A pure function of {number, ft, labels, closes, due,
    milestone}:
      (1) fast-track first, by the lowest number (tangentswarm #65, Michal 2026-11-16 3:17 PM
          ET): item_fast_track (a fast-track label on it or an issue it closes, or the
          active fast-track ticket);
      (2) then the milestone due date (YYYY-MM-DD), soonest first; a milestone without a due
          date after every dated one; no milestone last;
      (3) then the lowest number."""
    if item_fast_track(item, active):  # Codex on PR #66: fast-track by the number alone
        return (0, 0, '', item['number'])
    due = (item.get('due') or '')[:10]
    ms = 0 if due else 1 if item.get('milestone') else 2
    return (1, ms, due, item['number'])


def item_fast_track(item, active=None):
    """The ONE fast-track test of every picker (tangentswarm #65): item['ft'] (a builder set
    it from the PR's labels and its closing issues' labels), rank FAST_TRACK, a label that
    FAST_TRACK_RE matches on the item (item['labels']) or on an issue it closes (closes as
    {number, labels} dicts), or the active fast-track ticket (this item or an issue it closes)."""
    closes = item.get('closes') or ()
    nums = [c.get('number') if isinstance(c, dict) else c for c in closes]
    names = list(item.get('labels') or ())
    names += [l for c in closes if isinstance(c, dict) for l in c.get('labels') or ()]
    return bool(item.get('ft') or item.get('rank') == FAST_TRACK or is_fast_track(str(l) for l in names)
                or is_active_fast_track(item.get('number'), nums, active))


# tangentswarm #355 (Michal 2026-12-07, methodology #274): the cross-board order of the shared
# worker slots. A free slot goes to (1) a ticket of the methodology board (Project 6), then
# (2) a fast-track ticket of another board, then (3) a regular ticket of another board.
# A methodology ticket is not fast-track by this rule: it is first because of its board.
# methodology_board in the config, a number or "owner/number"; not set: 0, and no board goes first.
METHODOLOGY_BOARD = _config.get('methodology_board', default=0) or 0
if METHODOLOGY_BOARD:
    split_ref(METHODOLOGY_BOARD)  # a wrong value stops the start


def is_methodology(b):
    """True when b is the methodology board."""
    return bool(METHODOLOGY_BOARD) and is_project(b, METHODOLOGY_BOARD)


def board_tier(item, active=None):
    """The cross-board tier of item (tangentswarm #355): 0 for an item of the methodology board
    (item['repo'] is one of its repos), 1 for a fast-track item of another board
    (item_fast_track), 2 for every other item. An item with no known repo is not on the
    methodology board."""
    b = for_repo(item.get('repo')) if item.get('repo') else None
    if is_methodology(b):
        return 0
    return 1 if item_fast_track(item, active) else 2


def cross_board_key(item, active=None):
    """The pick order across boards (tangentswarm #355): board_tier first, then the shared
    pick order (pick_key) inside each tier. On one board it is the same as pick_key, except
    that it never moves a methodology item behind another one."""
    return board_tier(item, active), pick_key(item, active)


# tangentswarm #210 (Michal 2026-12-05 2:54, 3:02 and 3:18 PM ET): after Merging, finished
# work is routed by this ONE label and nothing else. A PR with it (or with an issue it closes
# that has it: "If the issue has the label and the PR does not, treat the PR as tagged") goes
# to Human Review, with no cap and no slot count. Michal approves it by moving its card to
# Ready; no tool makes that move. A PR without it goes straight to Ready, where the board
# owner bot merges it. The swarm never sets the label (Michal decides it at triage).
HUMAN_REVIEW_LABEL = 'human-review'


def item_human_review(item):
    """True when the item (a card dict: labels, review_labels, closes as {number, labels} dicts
    or numbers) or an issue it closes has the human-review label. Card builders fold the labels
    of every closing issue, in any repo, into item['review_labels'] (boards.route_fields).
    Callers outside this module and boards.py use boards.review_route (tangentswarm #242)."""
    closes = item.get('closes') or ()
    names = list(item.get('labels') or ()) + list(item.get('review_labels') or ())
    names += [l for c in closes if isinstance(c, dict) for l in c.get('labels') or ()]
    names = [(l.get('name') if isinstance(l, dict) else l) or '' for l in names]
    return any(str(l).strip().lower() == HUMAN_REVIEW_LABEL for l in names)


def after_staging(item):
    """tangentswarm #210: the column a finished PR goes to after the Merging step (or after
    the MinBot pass on a board without staging): Human Review with the label, else Ready."""
    return HUMAN_REVIEW if item_human_review(item) else READY


class HumanApprovalOnly(RuntimeError):
    """A tool tried the Human Review -> Ready move, which only Michal makes (#210)."""


class NotOnBoard(RuntimeError):
    """A status move of a card that has no board item (tangentswarm #573): the PR or issue is
    not on the project, so there is nothing to move. The caller adds it to the board first."""


def need_item(item, col, *, n=None, b=None, repo=None):
    """item, or NotOnBoard when it is no item id (None, '', or the text 'None'). tangentswarm
    #573: `gh project item-edit --id None` reached GitHub for tangentstorm/b4-gd #14 and #15
    (2026-12-13) and failed with "Could not resolve to a node with the global id of 'None'".
    No status move calls GitHub without an item id."""
    if isinstance(item, str) and item.strip() and item.strip() != 'None':
        return item
    b = b or DEFAULT
    name = f"{repo or _only_repo(b) or ''}#{n}" if n is not None else 'the card'
    raise NotOnBoard(f"{name} is not on project {b.number}: it has no board item, so its card "
                     f"is not moved to {col}")


def triage_hold(card, to, actor=None):
    """tangentswarm #220 (Michal 2026-12-05 7:53 PM ET), on every board: a human-review ISSUE
    stays in Triage until Michal himself moves it to Backlog. Why the move of card (a dict:
    kind, col, labels) to column to by actor (a GitHub login, or None for the swarm) is
    refused, or None. An untagged Triage issue is the board manager's to approve, and a
    human-review PR waits in Human Review instead (#210)."""
    from .webhook import MICHAL
    if (card.get('kind') == 'issue' and card.get('col') == TRIAGE and to != TRIAGE
            and item_human_review({'labels': card.get('labels') or ()}) and (actor or '').lower() != MICHAL):
        return (f"refused: #{card.get('number', '?')} is a {HUMAN_REVIEW_LABEL} issue in Triage: only {localcfg.HUMAN} "
                "moves it out of Triage (tangentswarm #220)")
    return None


def soonest_due(milestones):
    """(due YYYY-MM-DD or '', title or '') of the soonest dated milestone in [{title, dueOn}],
    else the first undated title. A PR's milestones are its own and its closing issues'."""
    dated = sorted(((m.get('dueOn') or '')[:10], m.get('title') or '') for m in milestones if m and m.get('dueOn'))
    if dated:
        return dated[0]
    titles = [m.get('title') for m in milestones if m and m.get('title')]
    return '', (titles[0] if titles else '')


def is_active_fast_track(number, closes=(), active=None):
    """True if PR/issue `number`, or an issue it closes, is the active fast-track ticket."""
    return active is not None and (number == active or active in set(closes))


HR_GATE_COLS = {IN_PROGRESS, AUTO_REVIEW, STAGING, HUMAN_REVIEW, DONE, BACKLOG}  # hr-gate's OPT names


ITEM_COL_Q = ('query($id:ID!){node(id:$id){...on ProjectV2Item{fieldValueByName(name:"Status")'
              '{...on ProjectV2ItemFieldSingleSelectValue{name optionId}}}}}')


def _left_alone(g, item, sh, b):
    """tracking.item_alone of card item, read now with g's gql, else `gh api graphql` through sh."""
    from . import tracking

    def by_gh(q, **v):
        argv = ['gh', 'api', 'graphql', '-f', f'query={q}', *(a for k, x in v.items() for a in ('-f', f'{k}={x}'))]
        if sh:
            out = _sh_checked(sh, argv)
        else:
            from . import tick
            out = tick.sh(argv, check=True)
        d = json.loads(getattr(out, 'stdout', out) or '{}')
        return d.get('data', d)
    return tracking.item_alone(g.get('gql') or by_gh, b, item)


def item_column(g, item, sh=None, b=None):
    """The column of card item, read from the item itself (not the board cache). A
    rate-limit error is raised. With hr-gate's gql (g['gql']) for Project 4 or no board;
    else `gh api graphql` through sh (tangentswarm #299: a Project 6 move has g = {}). The
    column key for a known option id, else the option name."""
    if g.get('gql') and (b is None or b is DEFAULT):
        d = g['gql'](ITEM_COL_Q, id=item) or {}
    else:
        argv = ['gh', 'api', 'graphql', '-f', f'query={ITEM_COL_Q}', '-f', f'id={item}']
        if sh:
            out = _sh_checked(sh, argv)
        else:
            from . import tick
            out = tick.sh(argv, check=True)
        out = getattr(out, 'stdout', out)
        d = json.loads(out or '{}')
        d = d.get('data', d)
    value = (d.get('node') or {}).get('fieldValueByName') or {}
    if b is not None and b is not DEFAULT:
        by_id = {v: k for k, v in b.option.items()}
        return by_id.get(value.get('optionId')) or by_name(value.get('name'))
    return column(value)


def still_in(g, item, cols):
    """A ghretry still() check: True while card item is in one of cols. No item: True
    (nothing to check)."""
    cols = tuple(cols)
    return lambda: item is None or item_column(g, item) in cols


def move_card(g, item, col, sh=None, *, n, b=None, repo=None, kind='pr', frm=None, sleep=None, expect=None,
              no_status=False, sync=False):
    """Move a card to column col, by option id. hr-gate's move() knows only its own
    OPT names (no Ready, Needs Input, Triage...): platform #537/#540/#542/#543 at 11:03 AM ET
    2026-11-15 got their MinBot pass comment, then KeyError 'Ready', and stayed in Auto
    Review. Every mover goes through here. n is required (None only when no number is known):
    the event row's PR number is what swarm-agents report counts (Codex on tangentswarm PR #240:
    a report_status Needs Input move had no number, so the report missed it). b: the card's board (default: Project 4, the
    only one hr-gate knows).

    tangentswarm #95: In Progress PRs are drafts. A move of PR n into In Progress also
    converts the PR to a draft (make_draft). tangentswarm #266: the same for Needs Input and
    Blocked (DRAFT_COLS): a worker's needs_input move left platform #759 ready in Needs Input.
    repo: the PR's repo (default: the board's only repo). kind: 'issue' for an issue card,
    which has no draft state.

    tangentswarm #210: frm is the column the card leaves. Every tool move into Ready names
    it, and Human Review -> Ready is refused (HumanApprovalOnly): that move is the approval,
    and no swarm tool makes it. tangentswarm #487: the webhook counts that move by anyone
    (Michal, or a bot such as minbot that moves the card outside the swarm).

    tangentswarm #284: sleep (the handoff's movers give it) tries a rate-limited move again
    after each ghretry.BACKOFF delay; a move is the same move when it is tried again. The
    event row is written once, with the final outcome. sleep None: see #299 below. expect (Codex
    on PR #329): the columns the card may be in for the move to still be wanted; before each
    retry the item is read again, and a card that left them (a person or another handler
    moved it during the backoff) is not moved: ghretry.Stale.

    tangentswarm #299: with no sleep, the move goes through cardmove.retry: a rate-limit error
    is tried again after a short wait (cardmove.DAEMON_WAIT, MOVE_SLEEP); other errors are
    raised at once. Before that retry the card's column is read again (item_column): a card
    already in col is not moved again, and a card that left frm (or the column read after the
    first limit) is not moved (cardmove.Changed, a ghretry.Stale; Codex on PR #301).
    no_status (tangentswarm #1018): the caller read the card with an empty Status, so a card
    that has a Status before the retry is not moved (frm None alone means: not known).

    tangentswarm #1017 (Codex on PR #1034): on a tracking-only board, each try reads the labels of
    the card first. A card that is not opted in is not moved: harmless.Skip. Free moves: to Done and
    Canceled, a first column (no_status), and sync=True (the board sync, and a move by a person)."""
    from . import cardmove, eventdb

    def go():
        if not (sync or no_status or col in (DONE, CANCELED)) and _left_alone(g, item, sh, b):
            from . import harmless
            raise harmless.Skip(harmless.NOT_OPTED_IN, f"#{n} is not moved to {col}")
        return _move(g, item, col, sh, b)
    if col == READY and frm == HUMAN_REVIEW:
        raise HumanApprovalOnly(f"refused: a tool may not move #{n} Human Review -> Ready "
                                "(only a move outside the swarm tools approves it, tangentswarm #210)")
    # the row names the repo (tangentswarm #231: swarm-agents report tells a Project 6
    # tangentswarm PR from a methodology PR with the same number)
    row_repo = repo or _only_repo(b)
    try:
        need_item(item, col, n=n, b=b, repo=row_repo)  # tangentswarm #573: before any GitHub call
        if sleep is None:
            cardmove.retry(go, cardmove.DAEMON_WAIT, MOVE_SLEEP[0],
                           read=lambda: item_column(g, item, sh, b), target=col,
                           start=cardmove.UNSET if frm is None and not no_status else frm)
        else:
            from . import ghretry
            still = still_in(g, item, (*expect, col)) if expect else None
            ghretry.retry(go, sleep, still=still)
    except Exception as e:  # Codex on PR #33: the row says what happened, not what was tried
        from . import harmless
        if harmless.is_(e, harmless.NOT_OPTED_IN):
            eventdb.log_event('move', source='board', action=col, pr=n, actor=eventdb.SOURCE or None,
                              decisions=[f'skipped: {harmless.NOT_OPTED_IN}'],
                              detail={'item': item, 'col': col, 'board': (b or DEFAULT).number}, repo=row_repo)
            raise
        if harmless.is_(e, harmless.CARD_ARCHIVED):  # tangentswarm #177 (#184): nothing to move
            eventdb.log_event('move', source='board', action=col, pr=n, actor=eventdb.SOURCE or None,
                              decisions=[f'skipped: {harmless.CARD_ARCHIVED}'],
                              detail={'item': item, 'col': col, 'board': (b or DEFAULT).number},
                              repo=row_repo)
            raise harmless.Skip(harmless.CARD_ARCHIVED, str(e)) from e
        eventdb.log_event('move', source='board', action=col, pr=n, actor=eventdb.SOURCE or None,
                          detail={'item': item, 'col': col, 'board': (b or DEFAULT).number},
                          error=f'{type(e).__name__}: {str(e)[:300]}', repo=row_repo)
        raise
    eventdb.log_event('move', source='board', action=col, pr=n, actor=eventdb.SOURCE or None,
                      detail={'item': item, 'col': col, 'board': (b or DEFAULT).number},
                      repo=row_repo)  # tangentswarm #32
    if col in DRAFT_COLS and n is not None and kind == 'pr':
        make_draft(n, repo or _only_repo(b), sh)


PR_CARD_FIELDS = """state isDraft headRefOid projectItems(first:20){nodes{id project{id}
    fieldValueByName(name:"Status"){...on ProjectV2ItemFieldSingleSelectValue{name optionId}}}}"""
PR_CARD_Q = """query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){
  pullRequest(number:$n){%s}}}""" % PR_CARD_FIELDS
PR_CARDS = 20  # PRs in one aliased query of pr_cards


def pr_card(gql, repo, n, b=None):
    """tangentswarm #266: a fresh read of PR n of repo, right before a draft or a move:
    {state, draft, head, item, col} with the card on board b (default: the repo's board), or
    None when the PR is not found. It reads the PR's own projectItems, never the cache. When
    the repo's owner is not the board's, GitHub can leave the card out of them (tangentswarm
    #544, #851): the card is then read from the project's own items (boards.content_item).
    Also None for a PR of a tracking-only board that is not opted in now (tangentswarm #1017): each
    caller then does nothing."""
    b = b or for_repo(repo) or DEFAULT
    owner, name = repo.split('/')
    d = gql(PR_CARD_Q, owner=owner, name=name, n=int(n))
    pr = ((d or {}).get('repository') or {}).get('pullRequest')
    if not pr:
        return None
    from . import tracking
    if tracking.read_alone(gql, b, repo, n):
        return None
    got = _pr_facts(pr, b)
    if not got['item']:
        from . import boards
        if boards.cross_owner(b, repo):
            got['item'], got['col'] = boards.content_item(gql, b, repo, n)
    return got


def _pr_facts(pr, b):
    """The pr_card answer of PR node pr (PR_CARD_FIELDS), with its card from its own projectItems."""
    item, col = None, None
    for it in (pr.get('projectItems') or {}).get('nodes') or []:
        if ((it.get('project') or {}).get('id')) == b.id:
            item, col = it['id'], column(it.get('fieldValueByName'))
            break
    return dict(state=pr.get('state'), draft=bool(pr.get('isDraft')), head=pr.get('headRefOid') or '',
                item=item, col=col)


def pr_cards(gql, refs, fields=''):
    """tangentswarm #1056: pr_card of several PRs, read now: {(repo, n): (card, node)} for refs
    [(repo, n)]. node: the PR's GraphQL node, with the extra fields. The PRs of all repos are
    aliases of one query (PR_CARDS a query). The cards that GitHub leaves out of projectItems (a
    repo of another owner) come from ONE lookup for each board and repo (boards.content_maps).
    It decides what needs work: read the one card again (pr_card) right before an action. A
    read that fails, or an answer that is not whole, raises: nothing is kept."""
    from . import boards, tracking
    refs, out, later = list(dict.fromkeys((r, int(n)) for r, n in refs)), {}, []
    for i in range(0, len(refs), PR_CARDS):
        part = refs[i:i + PR_CARDS]
        q = ' '.join('c%d: repository(owner:%s,name:%s){pullRequest(number:%d){%s %s}}'
                     % (k, *(json.dumps(x) for x in repo.split('/', 1)), n, PR_CARD_FIELDS, fields)
                     for k, (repo, n) in enumerate(part))
        d = gql(f'query{{{q}}}') or {}
        for k, (repo, n) in enumerate(part):
            if f'c{k}' not in d:
                raise LookupError(f'{repo}#{n}: no answer for it in the batched card read')
            pr, b = (d[f'c{k}'] or {}).get('pullRequest'), for_repo(repo) or DEFAULT
            if not pr or tracking.read_alone(gql, b, repo, n):
                out[repo, n] = None, pr
                continue
            out[repo, n] = _pr_facts(pr, b), pr
            if not out[repo, n][0]['item'] and boards.cross_owner(b, repo):
                later.append((b, repo, n))
    if later:
        found = boards.content_maps(gql, [(b, repo) for b, repo, _ in later])
        for b, repo, n in later:
            card = out[repo, n][0]
            card['item'], card['col'] = found[b.id, repo.lower()].get(n, (None, None))
    return out


def _only_repo(b):
    repos = (b or DEFAULT).repos
    return repos[0] if len(repos) == 1 else None


def make_draft(n, repo, sh=None):
    """Convert PR n of repo to a draft (tangentswarm #95: the pull sent platform #447 from
    Merging to In Progress and left it ready for review; the sanity check flagged it).
    gh does nothing for a PR that is a draft already. Never raises: the card has moved,
    and a failed conversion is a logged event that the sanity check reports (tangentswarm #452:
    one that failed on a rate limit is also kept in draftq and tried again after the reset). Returns
    True if the gh call and the label removal ran without an error.

    tangentswarm #134: a draft is work in progress, never merge-ready. The same step
    removes merge-ready and pre-merging (platform #528 was rejected into In Progress,
    became a draft and kept merge-ready). It is done here so no caller can forget it,
    and also when the gh call fails: the card is in In Progress either way."""
    ok = _draft(n, repo, sh)
    if repo:
        ok = _drop_premerge_labels(n, repo) and ok
    return ok


def _drop_premerge_labels(n, repo):
    from . import eventdb, flow
    try:
        errs = flow.drop_premerge_labels(n, repo)
    except Exception as e:
        errs = [f'{type(e).__name__}: {str(e)[:300]}']
    if errs:
        eventdb.log_event('draft', source='board', action='drop-labels', pr=n, actor=eventdb.SOURCE or None,
                          repo=repo, error='; '.join(errs)[:300])
        return False
    return True


def _draft(n, repo, sh=None):
    from . import eventdb
    if not repo:
        eventdb.log_event('draft', source='board', action='undo-ready', pr=n, actor=eventdb.SOURCE or None,
                          error='no repo for the PR: the board has more than one repo')
        return False
    argv = ['gh', 'pr', 'ready', str(n), '-R', repo, '--undo']
    from . import draftq
    try:
        kept = draftq.token(repo, n)  # Codex on PR #457: only this hold is dropped on a success
    except OSError:
        kept = None
    try:
        if sh:
            r = sh(argv)
            rc = getattr(r, 'returncode', 0)
            if rc:
                raise RuntimeError(f"rc={rc}: {(getattr(r, 'stderr', '') or getattr(r, 'stdout', '') or '').strip()[:200]}")
        else:
            from . import tick
            tick.sh(argv, check=True)
    except Exception as e:
        from . import draftq, gqlmeter
        held = ''
        if gqlmeter.limited(e):  # tangentswarm #452: kept and tried again after the limit clears
            try:
                held = f"; kept: tried again at {gqlmeter.when(draftq.hold(repo, n, gqlmeter.retry_at(e), why=str(e))['due'])}"
            except OSError as oe:
                held = f"; NOT kept ({oe})"
        eventdb.log_event('draft', source='board', action='undo-ready', pr=n, actor=eventdb.SOURCE or None,
                          repo=repo, error=f'{type(e).__name__}: {str(e)[:300]}{held}')
        return False
    eventdb.log_event('draft', source='board', action='undo-ready', pr=n, actor=eventdb.SOURCE or None, repo=repo)
    try:
        draftq.drop(repo, n, kept)  # a draft now: the hold read before is not needed; a newer one stays
    except OSError:
        pass
    return True


MOVE_SLEEP = [time.sleep]  # cardmove.retry's sleep for board moves; tests put a fake here


def _sh_checked(sh, argv):
    """sh(argv), raising on a result with a non-zero returncode: a failed move (a rate limit
    too) must never be logged as done (tangentswarm #299)."""
    r = sh(argv)
    rc = getattr(r, 'returncode', 0)
    if isinstance(rc, int) and rc:
        raise RuntimeError(f"{' '.join(str(a) for a in argv[:3])}...: rc={rc}: "
                           f"{(getattr(r, 'stderr', '') or getattr(r, 'stdout', '') or '').strip()[:300]}")
    return r


def _move(g, item, col, sh=None, b=None):
    need_item(item, col, b=b)  # tangentswarm #573: never item-edit with no item id
    if b is not None and b is not DEFAULT:
        argv = ['gh', 'project', 'item-edit', '--id', item, '--project-id', b.id,
                '--field-id', b.status_field, '--single-select-option-id', b.option[col]]
        from . import boards
        since = boards.generation(b)
        try:
            if sh:
                _sh_checked(sh, argv)
            else:
                from . import tick
                tick.sh(argv, check=True)
        except BaseException:
            # tangentswarm #558: after a failed call the shared snapshot is not trusted: the move
            # may have reached GitHub (a timeout after the write).
            boards.invalidate(b)
            raise
        boards.moved(b, item, col, since)  # tangentswarm #902: the snapshot shows the move, no board read
        return
    from . import boardcache, boards
    since = boards.generation(DEFAULT)
    try:
        _move_default(g, item, col, sh)
    except BaseException:
        boards.invalidate(DEFAULT)  # tangentswarm #1056: as above, for the snapshot of the Ready sweep
        raise
    boardcache.moved(item, col)  # tangentswarm #116: the cache shows the move, no board read
    boards.moved(DEFAULT, item, col, since)  # tangentswarm #1056: and so does the Ready sweep's snapshot


def _move_default(g, item, col, sh=None):
    """The GitHub write of a move on the platform board."""
    from . import boardcache
    if 'move' in g and col in (g.get('OPT') or HR_GATE_COLS):
        with boardcache.hold():  # hr-gate's move() calls invalidate(): we patch the cache instead
            g['move'](item, col)
        return
    argv = ['gh', 'project', 'item-edit', '--id', item, '--project-id', g['project_id'](),
            '--field-id', g['STATUS_FIELD'], '--single-select-option-id', OPTION[col]]
    if sh:
        _sh_checked(sh, argv)
    else:
        from . import tick
        tick.sh(argv, check=True)
    for name in ('board',):
        if g.get('cache_drop'):
            g['cache_drop'](name)
    if g.get('cache_drop_prefix'):
        g['cache_drop_prefix']('pr:')
