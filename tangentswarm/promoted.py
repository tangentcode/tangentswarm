"""swarm-promoted: move gated Staging PRs on within seconds, with no LLM in the path.

tangentswarm #210 (Michal 2026-12-05): a Staging PR leaves by its label (board.after_staging):
human-review on the PR or an issue it closes goes to Human Review, with no cap and no slot
count; no label goes to Ready, where the board owner bot merges it. "Fill Human Review to 2"
below now reads "move every gated Staging PR on". The pull from Ready and its floor stay until
tangentswarm #211 puts the Staging step before Ready (option A on PR #233).

A systemd user service. Every POLL seconds (or at once on SIGUSR1, which a webhook
receiver may send) it reads the Project 4 Status column of every PR from the board cache
(tangentswarm.boardcache: the webhook events keep it current; a sync reads the board every
SWARM_BOARD_SYNC seconds, 30 min, and logs what the events missed). An OPEN PR counts; a
merged PR whose card still says Human Review does not. When Human Review holds fewer
than 2 and Staging is not empty, it takes the one serial lock (non-blocking; if busy
it retries every RETRY seconds) and:

  1. Fast path (tangentswarm #116, Michal 2026-11-17: "This is what ready means"). Every
     Human Review check ran when the PR entered Staging, and hr-gate logged the pass with
     the head. So a move only confirms that hr-gate's latest apply line for the PR's
     CURRENT head (in the board cache) is PASS or PENDING with no failed condition. No
     merge probe, no served check, no comment read: nothing is re-checked. The columns come
     from the board cache (tangentswarm.boardcache), which the webhook events keep current,
     so there is no board read before the move. Staging PRs go in the shared pick order.
     The card moves, an hr-gate PASS line is written, and the merge clock logs the time
     from the merge event to the move (tangentswarm.moves.merge_clock). The cache is read
     again after each move, and this repeats until Human Review is full (tangentswarm #67).
     After the moves, off the critical path, one GraphQL read confirms each moved head
     (confirm); a PR whose head moved, or that became a draft, goes back to Staging.
  2. When main moved (git ls-remote each poll, no API quota): recheck ONLY "merges
     cleanly with main" for each Staging PR left (tangentswarm.mainmerge). A conflict
     goes to In Progress with a merge-main relay; a clean PR is left alone.
  3. Queued gate requests: a caller that found the serial lock busy queued its command
     (tangentswarm.gatelock) instead of giving up; the daemon runs each one under the lock.
  4. Only if Human Review is still short and a Staging head has NO gate pass: hr-gate
     --apply N for that head, still under the lock (a full gate, no merge, no push). It
     runs ONCE per leftover (PR, head), then again only after BACKSTOP seconds. The work
     merge happens ONCE, at Staging entry: there is no pending-promote here and no preview
     re-merge at promotion. A stacked PR, or one that conflicts with a Human Review PR,
     waits; when that PR merges, step 2 rechecks it against main. 
  5. With SWARM_PROMOTE_PULL=1 (off by default): the swarm-flow pull and its advance,
     with no promote step. When Staging is short and Ready has a PR, the top Ready PR
     that stacks cleanly is merged into work ONCE (the push redeploys staging) and gated
     into Staging by hr-gate --apply.

  tangentswarm #136: every event that frees a Human Review slot (a merge, a close, a reject,
  any move out) sends SIGUSR1, so the refill starts within a second. The movers read a board
  cache that is only stale as is (boardcache: stale is not dirty); resync() reads the board
  after the move. Every second the daemon also reads the staging .deploy-sha files
  (deploy_watch): a change with pulls in flight queues the cascade at once, and a ptw deploy
  that ended behind origin work is started again (tangentswarm.stagingdeploy).

  tangentswarm #282: the Project 6 Backlog pull (p6merge.backlog_pull) also runs here, not only
  after a merge: when a park or a Needs Input exit asked for it (p6merge.request_pull), when
  the live Project 6 worker count fell (checked every 15 s), and every p6merge.PULL_EVERY s.

    swarm-promoted                  run the daemon
    swarm-promoted --once [--dry-run]   one check (and promotion) and exit
"""
import argparse
import os
import signal
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from . import board, boards, gatelock

HOME = Path.home()
BIN = Path(os.environ.get('SWARM_TICK_BIN', str(HOME / 'bin')))
POLL = int(os.environ.get('SWARM_PROMOTE_POLL', '30'))
STOP_LOG = Path.home() / '.local' / 'state' / 'swarm-flow' / 'stop-hook.log'
RETRY = int(os.environ.get('SWARM_PROMOTE_RETRY', '5'))
# An empty Human Review queues the cascade at once when it drops to 0, then again after this
# many seconds while it stays empty (the cascade escalates: NEEDS_REWORK, STALLED).
CASCADE_EMPTY_HR = int(os.environ.get('SWARM_CASCADE_EMPTY_HR', '900'))
# tangentswarm #149: while a pull waits, a cascade every PULL_RECHECK s, so a quiet webhook
# never freezes the fill (platform #695 waited 6 h 38 min with no pass).
PULL_RECHECK = int(os.environ.get('SWARM_PULL_RECHECK', '300'))
PULL = os.environ.get('SWARM_PROMOTE_PULL') == '1'  # also run the Staging pull
REPO = 'tangentcode/platform'
BACKSTOP = int(os.environ.get('SWARM_PROMOTE_BACKSTOP', '900'))  # retry a leftover head at most this often
SOON = 'waits: '  # tangentswarm #157: a head_check reason the next poll retries (not BACKSTOP)
BOARD_EVERY = int(os.environ.get('SWARM_BOARD_EVERY', '300'))  # s between passes of a board without staging (#45)
DEPLOY_LAG = int(os.environ.get('SWARM_DEPLOY_LAG', '600'))  # s before a staging deploy lag wakes swarmbot (#37)
LAG_EVERY = 60  # s between deploy-lag checks
WATCH = os.environ.get('SWARM_WATCH', '1') != '0'  # the watchdog thread (tangentswarm.watchdog)



def say(line):
    print(time.strftime('%H:%M:%S ') + line, flush=True)


def _names(node):
    return [l['name'] for l in ((node or {}).get('labels') or {}).get('nodes') or []]


def read_board(gql, max_age=None, stale_ok=True):
    """({column key: [{number, head, item, closes}]} for OPEN platform PRs by option id,
    [fast-track items for board.update_active]), from the shared board snapshot (boardcache;
    max_age 0 reads the board now). stale_ok (the default: every caller moves cards): a cache
    that is only stale is used as is (tangentswarm #136)."""
    from . import boardcache
    snap = boardcache.snapshot(gql, max_age, stale_ok=stale_ok)
    # tangentswarm #242: a stale cache may lag a body edit that changed the closing issues
    # (boardcache: such an edit marks it stale), so its cards' routes are read again
    stale = bool(snap.get('stale'))
    cols, ft = {}, []
    for it, c in boardcache.open_prs(snap):
        col = boardcache.col(it)
        closes = [dict(number=i['number'], labels=_names(i)) for i in boardcache.closes(c)]
        ft.append(dict(number=c['number'], kind='PullRequest', state='OPEN', col=col, labels=_names(c), closes=closes,
                       head=c.get('headRefOid')))  # a push is progress (tangentswarm #201)
        due, ms = boardcache.pr_due(c)
        route = boards.route_fields(c, trust_cross_repo=False)
        route['route_complete'] = route['route_complete'] and not stale
        names = boardcache.pr_labels(c)  # tangentswarm #65: the promote order sees every fast-track label
        cols.setdefault(col, []).append(dict(number=c['number'], head=c['headRefOid'], item=it['id'],
                                             closes=[i['number'] for i in closes], due=due, milestone=ms,
                                             labels=names, own_labels=_names(c), ft=board.is_fast_track(names),
                                             draft=bool(c.get('isDraft')), repo=REPO,
                                             **route))  # tangentswarm #242: events follow this repo's issues only
    for it, c in boardcache.open_issues(snap):
        ft.append(dict(number=c['number'], kind='Issue', state='OPEN', col=boardcache.col(it),
                       labels=_names(c), closes=[]))
    return cols, ft


def _tell_stall(text, key, pr):
    from . import stall
    return stall.send(text, key, pr=pr, kind='fast-track-stall')[0]


_TELLER = {'thread': None}


def tell_stalls(tell=None, ft_state=None, start=None):
    """tangentswarm #201, Codex on PR #224: send the queued fast-track stall notices in their own
    thread, so a slow or failing webhook never delays a refill or holds the serial lock. At most
    one sender runs; a notice that was not delivered stays queued for the next call. Returns the
    thread, or None when one is still running or nothing is queued."""
    import threading
    t = _TELLER['thread']
    if t is not None and t.is_alive():
        return None
    if not board._ft_load(ft_state or board.FT_STATE).get('untold'):
        return None

    def work():
        try:
            for text in board.ft_tell(tell or _tell_stall, ft_state):
                say(f"fast-track stall told: {text}")
        except Exception as e:
            say(f"fast-track stall notice not sent: {type(e).__name__}: {e}")
    t = (start or threading.Thread)(target=work, name='ft-stall-tell', daemon=True)
    _TELLER['thread'] = t
    t.start()
    return t


def read_columns(gql, ft_state=None, max_age=None, stale_ok=True):
    """Columns as read_board, and keep the ONE active fast-track ticket current (board.FT_STATE).
    A fast-track stall notice is only queued here; tell_stalls sends it (tangentswarm #201)."""
    cols, ft = read_board(gql, max_age, stale_ok)
    try:  # the Ready entry time, for the Ready -> Human Review wait in the move log
        from . import moves
        moves.note_ready([p['number'] for p in cols.get(board.READY, [])])
    except OSError as e:
        say(f"ready-seen not saved: {e}")
    try:
        act, prev = board.update_active(ft, ft_state)
        if act != prev:
            say(f"active fast-track: {'#' + str(act) if act else 'none'} (was {'#' + str(prev) if prev else 'none'})")
    except OSError as e:
        say(f"fast-track state not saved: {e}")
    return cols


def needs_pull(cols, running, staged=()):
    """With SWARM_PROMOTE_PULL=1: a pull runs, or Staging is short and Ready has a PR that is
    not staged yet (staged: PR numbers already on staging, tangentswarm #210)."""
    from . import flow
    from . import fill
    if not PULL:
        return False
    need = fill.plan(cols, staging_target=flow.STAGING_MIN).pull
    skip = set(staged or ())
    return bool(running) or (bool(need) and any((p['number'] if isinstance(p, dict) else p) not in skip
                                                  for p in cols.get(board.READY, [])))


def needs_promotion(cols):
    """tangentswarm #144: the one fill routine says a Staging PR may leave now (#210: each one
    may, to Human Review or Ready by its label; there is no Human Review slot to wait for)."""
    from . import fill
    return bool(fill.plan(cols).promote)


def _when(text):
    try:
        t = datetime.fromisoformat(text.replace('Z', '+00:00'))
    except (TypeError, ValueError):
        return None
    return t if t.tzinfo else None


def gate_times(log_text):
    """{(#n, head8): time} for heads whose LATEST hr-gate apply line is PASS or PENDING with
    no failed condition. A later BLOCKED or RELAY line at the same head cancels the pass."""
    last = {}
    for line in log_text.splitlines():
        p = line.split('\t')
        if len(p) > 5 and p[1] == 'apply':
            last[(p[2], p[3])] = (p[4] in ('PASS', 'PENDING') and p[5] == 'fail=-', _when(p[0]))
    return {k: t for k, (ok, t) in last.items() if ok and t is not None}


def gated_heads(log_text):
    return set(gate_times(log_text))


DETAIL_FIELDS = """number state headRefOid headRefName isDraft baseRefName body files(first:100){nodes{path}}
 labels(first:20){nodes{name}} closingIssuesReferences(first:10){nodes{number repository{nameWithOwner} labels(first:20){nodes{name}}}}
 comments(last:30){nodes{createdAt author{__typename login}}}
 reviews(last:30){nodes{submittedAt author{__typename login}}}"""


def read_details(gql, numbers):
    """{n: PR fields} for a few PRs in ONE GraphQL query (no REST). A PR whose head SHA and
    updatedAt in the board snapshot are unchanged is not read again (boardcache.detail_get)."""
    if not numbers:
        return {}
    from . import boardcache
    try:
        keys = boardcache.keys(boardcache.snapshot(gql, stale_ok=True))
    except Exception:
        keys = {}
    out = {}
    for n in numbers:
        hit = boardcache.detail_get(int(n), *keys.get(int(n), (None, None)))
        if hit is not None and hit.get('headRefOid') == keys[int(n)][0]:
            out[int(n)] = hit
    miss = [n for n in numbers if int(n) not in out]
    if miss:
        owner, name = REPO.split('/')
        parts = ' '.join(f'p{n}: pullRequest(number:{int(n)}){{{DETAIL_FIELDS}}}' for n in miss)
        data = gql(f'query{{repository(owner:"{owner}",name:"{name}"){{{parts}}}}}')['repository']
        for k, v in data.items():
            if v:
                out[int(k[1:])] = v
                head, upd = keys.get(int(k[1:]), (None, None))
                if v.get('headRefOid') == head:
                    boardcache.detail_put(int(k[1:]), head, upd, v)
    return out


def pr_labels(pr):
    names = [l['name'] for l in (pr.get('labels') or {}).get('nodes') or []]
    for iss in (pr.get('closingIssuesReferences') or {}).get('nodes') or []:
        names += [l['name'] for l in (iss.get('labels') or {}).get('nodes') or []]
    return names


def staging_order(staging, details, queue, active=None):
    """The promote order: the shared pick order (board.pick_key: the ONE active fast-track,
    the soonest milestone due date, the lowest number; tangentswarm #35). It replaces hr-gate's
    queue file order (queue is kept for the callers)."""
    def key(p):
        closes = p.get('closes')
        if closes is None:
            from . import boardcache
            closes = [i.get('number') for i in boardcache.closes(details.get(p['number'], {}))]
        return board.pick_key(dict(p, closes=closes), active)
    return sorted(staging, key=key)


def staging_head(cols, queue):
    """The Staging PR that goes next by queue order alone (no labels read)."""
    order = staging_order(cols.get(board.STAGING, []), {}, queue)
    return order[0] if order else None


class Promoter:
    def __init__(self, g=None, dry_run=False):
        import runpy
        self.g = g if g is not None else runpy.run_path(str(BIN / 'hr-gate'), run_name='swarm_promoted')
        self.dry = dry_run
        self.left = []    # [(n, head, why)] Staging PRs the last fast path did not move
        self.tried = {}   # {(n, head): time} the slow path last ran for this leftover head
        self.last_main = None  # main SHA the last main-merge recheck ran for
        self.last_hr = None    # Human Review count at the last check
        self.cascade_at = 0.0  # when this daemon last queued a cascade (an empty Human Review, a timed pull re-check)
        self.last_deploy = None  # the staging .deploy-sha values at the last check
        self.work_seen = (None, 0.0)  # (origin work SHA, when this daemon first saw it)
        self.lag_woken = set()  # work SHAs whose lag already woke swarmbot (once per SHA)
        self.lag_checked = 0.0
        self.p6_retry_at = 0.0
        self.prestaging_retry_at = 0.0  # tangentswarm #209: the last look at a pending pre-staging run
        self.cleanup = None      # tangentswarm #118: the merge cleanup sweeper (made on first use)
        self.events = None       # tangentswarm.events reader (made on first use)
        self.board, self.hr_count = None, 0  # fast_path's latest board read and Human Review slots in use
        import threading
        self._deploy_lock = threading.Lock()
        self.poke = None         # wakes the main loop at once (run() sets it; the SIGUSR1 path)
        self.deploy_seen = None  # the ptw .deploy-sha deploy_watch saw last (tangentswarm #136)
        self.redeployed = None   # the origin work SHA deploy_watch last started the deploy for
        self.pair_clean = None   # (head a, head b) -> merges cleanly? (tests; default: git merge-tree)
        self.waited = {}         # {(n, head): time} a fast path left it for a reason a re-gate does not fix

    def main_sha(self):
        """origin main's SHA via git ls-remote (no API quota), or None on an error."""
        try:
            r = self.g['sh']('git', 'ls-remote', self.g['origin_url'](), 'refs/heads/main', check=False)
            sha = (r.stdout or '').split()[0] if r.returncode == 0 and r.stdout.strip() else ''
            return sha if len(sha) == 40 else None
        except Exception:
            return None

    def cascade_due(self, cols, main_moved, now=None):
        """Why to queue `swarm-advance --cascade` now, or None. tangentswarm #210: Human Review
        has no target, so its count queues nothing. Staging short of its target while Ready
        holds a PR that is not staged yet queues it (again after CASCADE_EMPTY_HR s), and so
        does a main move (the cascade checks only the TOP Ready PR; tangentswarm #111)."""
        from . import fill
        now = time.time() if now is None else now
        self.last_hr = len(cols.get(board.HUMAN_REVIEW, []))
        staged = fill.staged(cols, gate_times(self.log_text()))
        if (fill.plan(cols).pull and fill.top(cols, staged=staged) is not None
                and now - self.cascade_at >= CASCADE_EMPTY_HR):
            st = len(cols.get(board.STAGING, []))
            return f"Staging {st}/{fill.STAGING_TARGET} and Ready has a PR to pull"
        if main_moved and self.last_main is not None:
            return "main moved"
        from . import stagingplace  # tangentswarm #211: fill.plan has no signal while the place runs
        place = stagingplace.backstop()
        if place and now - self.cascade_at >= stagingplace.EVERY:
            return place
        return None

    def pull_due(self, now=None):
        """tangentswarm #149: why to queue a cascade for the pulls in flight on a timer, or
        None: a pull waits and this daemon queued no cascade for PULL_RECHECK s. A pull that
        waits on its worker or a check otherwise gets no pass until an unrelated event.
        A file read only."""
        from . import flow
        now = time.time() if now is None else now
        pulls = flow.load_pulls()
        if not pulls or now - self.cascade_at < PULL_RECHECK:
            return None
        names = ', '.join(f"#{d['pr']}" for d in pulls)
        return f"pulls in flight ({names}): no cascade for {PULL_RECHECK // 60} min: a timed re-check"

    def work_sha(self):
        """origin work's SHA via git ls-remote (no API quota), or None on an error."""
        try:
            r = self.g['sh']('git', 'ls-remote', self.g['origin_url'](), 'refs/heads/work', check=False)
            sha = (r.stdout or '').split()[0] if r.returncode == 0 and r.stdout.strip() else ''
            return sha if len(sha) == 40 else None
        except Exception:
            return None

    def deploy_lag(self, now=None, wake=None):
        """tangentswarm #37 (it replaces part of the deleted swarm tick): when a staging
        .deploy-sha has not reached origin work for DEPLOY_LAG s, one swarm-webhook exception
        wake per work SHA. Checked every LAG_EVERY s: one git ls-remote and file reads, no
        GraphQL. Returns the lagging sites, or []."""
        now = time.time() if now is None else now
        if now - self.lag_checked < LAG_EVERY:
            return []
        self.lag_checked = now
        work = self.work_sha()
        if not work:
            return []
        if work != self.work_seen[0]:
            self.work_seen = (work, now)
            return []
        try:
            sites = self.g['served_all']()
        except Exception:
            return []
        behind = [(k, host, sha) for k, host, sha, _ in sites if sha != work]
        age = now - self.work_seen[1]
        if not behind or age < DEPLOY_LAG or work in self.lag_woken:
            return []
        self.lag_woken = {work}  # Codex on PR #41: once per work SHA, not again after the dedupe window
        why = (f"staging deploy lag: origin work {work[:8]} is {int(age // 60)} min old and not served by "
               + ', '.join(f"{host} ({(sha or '-')[:8]})" for _, host, sha in behind))
        if wake is None:
            from . import webhook
            wake = webhook.wake_exception
        note = wake(None, why, key=f'deploy-lag:{work}', source='swarm-promoted')
        say(note)
        return behind

    def deploy_due(self, sites=None):
        """Why to queue a cascade for the pulls in flight, or None (Michal 2026-11-15). The
        cascade never waits on a redeploy; it checks once and exits. So when a staging
        .deploy-sha changes while a pull is in flight (or at the first look after a start),
        the next cascade must gate it. Local file reads only: no GraphQL, no git fetch.
        sites: served_all() already read (deploy_watch)."""
        from . import flow
        try:
            key = tuple((k, sha) for k, _, sha, _ in (sites if sites is not None else self.g['served_all']()))
        except Exception:
            return None
        with self._deploy_lock:  # deploy_watch (each second) and side_work (each poll) share it
            prev, self.last_deploy = self.last_deploy, key
        from . import stagingplace
        pulls = flow.load_pulls()
        cur = stagingplace.occupant()  # tangentswarm #211: the PR in the Staging place waits on a deploy too
        if (not pulls and not cur) or key == prev:
            return None
        names = ', '.join([f"#{d['pr']}" for d in pulls] + ([f"#{cur.get('pr')} in the Staging place"] if cur else []))
        if prev is None:
            return f"pulls in flight ({names}): first .deploy-sha check"
        new = ', '.join(f"{k} {sha[:8] if sha else '-'}" for k, sha in key if (k, sha) not in prev)
        return f"a staging .deploy-sha changed ({new}) with pulls in flight ({names})"

    def deploy_shas(self):
        """[(site key, host, static .deploy-sha, err)] like hr-gate's served_all, but file reads
        only (served_all also runs git in each checkout; this runs every second)."""
        sites = self.g.get('SITES') if hasattr(self.g, 'get') else None
        if not sites:
            return self.g['served_all']()
        out = []
        for k, (host, shafile, *_) in sites.items():
            try:
                out.append((k, host, Path(shafile).read_text().strip(), None))
            except OSError as e:
                out.append((k, host, None, f"cannot read {shafile}: {e.strerror}"))
        return out

    def deploy_watch(self, work_sha=None, start=None):
        """tangentswarm #136: every second (file reads only), when a staging .deploy-sha changes
        (a deploy ended): (1) with pulls in flight, queue the cascade now and wake the main loop
        (before, the next poll found it up to 30 s later: 25 s lost on 2026-11-17); (2) when
        origin work moved past what the ptw deploy built, start ptw-staging-deploy again (a
        start during a running deploy is a no-op; tangentswarm.stagingdeploy). Returns the
        lines it logged."""
        from . import stagingdeploy
        try:
            sites = self.deploy_shas()
        except Exception:
            return []
        out = []
        ptw = next((sha for k, _, sha, _ in sites if k == stagingdeploy.SITE), None)
        why = self.deploy_due(sites)
        if why:
            self.queue_cascade(why)
            out.append(why)
            if self.poke:
                self.poke()
        if ptw is not None and ptw != self.deploy_seen:
            first, self.deploy_seen = self.deploy_seen is None, ptw
            work = (work_sha or self.work_sha)()
            if work and ptw != work and work != self.redeployed and not first:
                self.redeployed = work
                note = (start or stagingdeploy.start)(f"ptw serves {(ptw or '-')[:8]}, origin work is {work[:8]}")
                say(note)
                out.append(note)
        return out

    def each_second(self):
        """Cheap work every second (its own thread): serve the worker spool
        (tangentswarm.spool: the Stop hook and swarm-worker-mcp requests from inside
        swarm-workers.slice), act on new GitHub events (tangentswarm.events, #31), and watch
        the staging .deploy-sha files (deploy_watch, tangentswarm #136)."""
        if self.dry:
            return
        try:
            self.deploy_watch()
        except Exception as e:
            say(f"deploy watch: {type(e).__name__}: {e}")
        from . import events, spool
        try:
            for rid in spool.dispatch(log=str(STOP_LOG)):
                say(f"spool: serving {rid}")
        except Exception as e:
            say(f"spool: {type(e).__name__}: {e}")
        self.retry_p6launch()
        self.retry_ready_wakes()
        self.retry_blocked()
        self.retry_p6held()
        self.p6_pull()
        self.retry_prestaging()
        self.retry_wakes()
        self.park_idle_workers()
        self.poll_cursor()
        self.cleanup_pass()
        # tangentswarm #31: GitHub events instead of the mn-workflow timer and the Codex poll
        try:
            if self.events is None:
                self.events = events.Events()
            if events.pending() or self.events.mn_pending:
                for line in self.events.poll():
                    say(f"event: {line}")
        except Exception as e:
            say(f"events: {type(e).__name__}: {e}")

    def cleanup_pass(self, now=None):
        """tangentswarm #118: the merge cleanup (mergecleanup.Sweeper) in its own thread: the
        pending cleanups every minute, the sweep of merged and closed worktrees every 15 min.
        Never raises."""
        from . import mergecleanup
        try:
            if self.cleanup is None:
                self.cleanup = mergecleanup.Sweeper()
            what = self.cleanup.due(now)
            if what == 'full':
                say('merge cleanup: sweep of merged and closed worktrees started')
            return what
        except Exception as e:
            say(f"merge cleanup: {type(e).__name__}: {e}")
            return None

    def retry_p6launch(self, now=None, retry=None):
        """Every p6launch.RETRY_EVERY s: send again the MethBot exceptions of Project 6
        launches whose POST failed (Codex on PR #108). Never raises."""
        from . import p6launch
        now = time.time() if now is None else now
        if now - self.p6_retry_at < p6launch.RETRY_EVERY:
            return
        self.p6_retry_at = now
        try:
            sent, left = (retry or p6launch.retry_pending)()
            if sent or left:
                say(f"p6launch: {sent} kept MethBot exception(s) sent, {left} still kept")
        except Exception as e:
            say(f"p6launch retry: {type(e).__name__}: {e}")

    def retry_ready_wakes(self, now=None, retry=None):
        """Every p6launch.RETRY_EVERY s: send again the Ready wakes of boards with their own
        owner bot whose POST failed (tangentswarm #220, Codex on PR #276). Never raises."""
        from . import p6launch, readywake
        now = time.time() if now is None else now
        if now - getattr(self, 'ready_retry_at', 0.0) < p6launch.RETRY_EVERY:
            return
        self.ready_retry_at = now
        try:
            sent, left = (retry or readywake.retry_pending)()
            if sent or left:
                say(f"ready wake: {sent} kept wake(s) sent, {left} still kept")
        except Exception as e:
            say(f"ready wake retry: {type(e).__name__}: {e}")
    def retry_blocked(self, now=None, sweep=None):
        """tangentswarm #245: lift the `blocked` holds whose blockers closed. At once after the
        webhook's poke (a close or merge in a swarm repo), and every blocked.SWEEP_EVERY s (a
        missed event, or a blocker outside the swarm repos). Never raises."""
        from . import blocked
        now = time.time() if now is None else now
        last = getattr(self, 'blocked_at', 0.0)
        if now - last < blocked.SWEEP_EVERY and blocked.poked_at() <= last:
            return
        self.blocked_at = now
        try:
            for r in (sweep or blocked.sweep)():
                if r['state'] in ('lifted', 'error'):
                    say(f"blocked: {r['state']}: {r['why']}")
        except Exception as e:
            say(f"blocked sweep: {type(e).__name__}: {e}")

    def retry_p6held(self, now=None, retry=None, every=60):
        """tangentswarm #285: every `every` s, queue again the Project 6 launches that the worker
        cap held (p6launch.retry_held), while a slot is free. Never raises."""
        from . import p6launch
        now = time.time() if now is None else now
        if now - getattr(self, 'p6_held_at', 0.0) < every:
            return
        self.p6_held_at = now
        try:
            if retry is None and not p6launch.held():
                return
            if retry is None:  # tangentswarm #311: the labels are read again just before the order is used
                p6launch.retry_held(out=lambda line: say(f"p6launch: {line}"), fresh=p6launch.read_pick)
            else:
                retry(out=lambda line: say(f"p6launch: {line}"))
        except Exception as e:
            say(f"p6launch held: {type(e).__name__}: {e}")

    def p6_pull(self, now=None, pull=None, live=None, thread=True, live_every=15):
        """tangentswarm #282: the Project 6 Backlog pull outside a merge, in a thread of its own
        (the Backlog read is a GitHub call). It runs when a pull was asked for (a park or a
        Needs Input exit: p6merge.request_pull), when the live worker count fell since the
        last look (every live_every s: a Claude that ended in any way), and every
        p6merge.PULL_EVERY s. A pull that did not run or failed is owed, and the next look
        runs it again. One pass at a time. Never raises."""
        from . import p6merge
        now = time.time() if now is None else now
        due = p6merge.pull_due_path().exists() and now - getattr(self, 'p6_pull_at', 0.0) >= live_every
        if not due and now - getattr(self, 'p6_live_at', 0.0) < live_every:
            return  # a request right after a pull waits for the next look: no retry storm
        busy = getattr(self, 'p6_pull_lock', None) or threading.Lock()
        self.p6_pull_lock = busy
        if not busy.acquire(blocking=False):
            return
        self.p6_live_at = now
        count = live or (lambda: p6merge.live_workers(exclude=p6merge.finishing()))
        run = pull or (lambda why: p6merge.pull_all(self.g['gql'], why=why, out=lambda l: say(f"p6 pull: {l}"),
                                                    live=count))

        def go():
            claimed, ok = None, False
            try:
                claimed = p6merge.claim_pull()
                try:
                    n = count()
                except Exception as e:
                    n = None
                    say(f"p6 pull: cannot count the live workers ({type(e).__name__}: {str(e)[:120]})")
                seen = getattr(self, 'p6_live_seen', None)
                why = []
                if claimed is not None:
                    why.append('asked for (a park or worker exit)')
                if n is not None and seen is not None and n < seen:
                    why.append(f"live workers {seen} -> {n}")
                if getattr(self, 'p6_pull_owed', False):
                    why.append('owed by an earlier pass')
                if now - getattr(self, 'p6_pull_at', 0.0) >= p6merge.PULL_EVERY:
                    why.append('timed')
                if n is not None:
                    self.p6_live_seen = n
                if not why:
                    ok = True
                    return
                self.p6_pull_owed = True  # until a pull ran with no failure
                self.p6_pull_at = now
                ok = bool(run('; '.join(why)))
                if ok:
                    self.p6_pull_owed = False
            except Exception as e:
                say(f"p6 pull: {type(e).__name__}: {str(e)[:200]}")
            finally:
                p6merge.unclaim_pull(claimed, ok)
                busy.release()
        if thread:
            threading.Thread(target=go, name='p6-pull', daemon=True).start()
        else:
            go()

    def retry_prestaging(self, now=None, every=60):
        """tangentswarm #209 (Codex on PR #229): a pre-staging run that was asked for but did
        not run (its unit did not start, or no run took the pending mark) is started again,
        once a minute at most. Never raises."""
        from . import prestaging
        now = time.time() if now is None else now
        if now - self.prestaging_retry_at < every:
            return None
        self.prestaging_retry_at = now
        try:
            note = prestaging.retry_pending()
        except Exception as e:
            note = f"pre-staging retry: {type(e).__name__}: {e}"
        if note:
            say(note)
        return note

    def retry_wakes(self, now=None, retry=None, thread=True):
        """Every parking.RETRY_EVERY s: the held wakes (tangentswarm #219, Codex on PR #262: a
        resume that the Claude cap or the slice memory held), in a thread of their own (a
        resume waits for its prompt). One pass at a time. Never raises."""
        from . import parking
        now = time.time() if now is None else now
        if now - getattr(self, 'wake_retry_at', 0.0) < parking.RETRY_EVERY:
            return
        t = getattr(self, 'wake_thread', None)
        if t and t.is_alive():
            return
        self.wake_retry_at = now
        if not parking.pending():
            return

        def run():
            try:
                (retry or parking.retry_held)(out=lambda line: say(f"park: {line}"))
            except Exception as e:
                say(f"park: held wakes: {type(e).__name__}: {e}")
        if not thread:
            return run()
        self.wake_thread = threading.Thread(target=run, name='held-wakes', daemon=True)
        self.wake_thread.start()

    def park_idle_workers(self, now=None, run=None, thread=True):
        """tangentswarm #367: every parking.FAST_EVERY s, the fast park pass (an idle worker
        Claude is parked within seconds, its last screen saved), in a thread of its own (a park
        waits for /exit). One pass at a time. Never raises."""
        from . import parking
        if not parking.FAST:
            return
        now = time.time() if now is None else now
        if now - getattr(self, 'fast_park_at', 0.0) < parking.FAST_EVERY:
            return
        t = getattr(self, 'fast_park_thread', None)
        if t and t.is_alive():
            return
        self.fast_park_at = now

        def go():
            try:
                (run or parking.fast_pass)(out=lambda line: say(f"park: {line}"))
            except Exception as e:
                say(f"park: fast pass: {type(e).__name__}: {e}")
        if not thread:
            return go()
        self.fast_park_thread = threading.Thread(target=go, name='fast-park', daemon=True)
        self.fast_park_thread.start()

    def poll_cursor(self, now=None, poll=None, thread=True):
        """Every cursor_workers.POLL_EVERY s: read the status of the live Cursor cloud
        workers (tangentswarm #188) in a thread of its own, so a slow Cursor API never holds
        the spool. One poll at a time. Never raises."""
        from . import cursor_workers
        now = time.time() if now is None else now
        if now - getattr(self, 'cursor_poll_at', 0.0) < cursor_workers.POLL_EVERY:
            return
        self.cursor_poll_at = now
        run = poll or (lambda: cursor_workers.poll(out=lambda l: say(f"cloud: {l}")))
        busy = getattr(self, 'cursor_lock', None) or threading.Lock()
        self.cursor_lock = busy
        if not busy.acquire(blocking=False):
            return

        def go():
            try:
                run()
            except Exception as e:
                say(f"cloud poll: {type(e).__name__}: {str(e)[:200]}")
            finally:
                busy.release()
        if thread:
            threading.Thread(target=go, name='cursor-poll', daemon=True).start()
        else:
            go()

    def queue_cascade(self, why, now=None):
        from . import advance
        self.cascade_at = time.time() if now is None else now
        if self.dry:
            say(f"{why}: would queue swarm-advance --cascade")
            return
        advance.flag_rerun(by=f"swarm-promoted: {why}")
        say(f"{why}: cascade {advance.queue_cascade()}")

    def drain(self):
        """Run the queued gate requests (tangentswarm.gatelock queue) under our lock."""
        if self.dry:
            for _, req in gatelock.queued():
                say(f"would run queued {' '.join(req.get('argv') or [])}")
            return []
        return gatelock.drain(gatelock.run_held, say)

    def main_pass(self, cols, moved, main):
        """Main moved: recheck only "merges cleanly with main" for the Staging PRs left, for
        the Ready PRs already on staging (tangentswarm #210: they wait there for their merge;
        a conflict with main would also block the future main of every later pull), and for
        every Human Review PR (tangentswarm #157, platform #591: Michal merges it, so a merge
        to main that makes it conflict sends it back to In Progress with a merge-main relay).
        A PR this pass moved on is checked in the column it went to, also when a lagging
        read still shows it in Staging."""
        from . import fill, flow, mainmerge
        staged = fill.staged(cols, gate_times(self.log_text()))
        staging = [p if p['number'] not in moved else dict(p, col=boards.card_route(p))
                   for p in cols.get(board.STAGING, [])]
        staging += [dict(p, col=board.READY) for p in cols.get(board.READY, []) if p['number'] in staged]
        staging += [dict(p, col=board.HUMAN_REVIEW) for p in cols.get(board.HUMAN_REVIEW, [])]
        seen = set()  # a lagging read can show a card in two columns: check it once
        staging = [p for p in staging if not (p['number'] in seen or seen.add(p['number']))]
        if not staging:
            return []
        details = read_details(self.g['gql'], [p['number'] for p in staging])
        with self.g['ScratchRepo']() as scratch:
            def clean(m, head):
                scratch.ensure(m, head)
                return flow.merge_commit(scratch, m, head, 'probe main') is not None
            give = flow.Flow(dry_run=self.dry, out=lambda l: None, g=self.g).hand_off  # (ok, note); now or waiting
            return mainmerge.recheck(staging, main, clean, lambda item, col, n=None: board.move_card(self.g, item, col, n=n), say,
                                     details=details, dry=self.dry, give=give, repo=REPO)

    def prestaging_kick(self, main):
        """tangentswarm #209: after a merge to main, rebuild pre-staging from the new main plus
        the Human Review and Ready PRs, smoke test it and redeploy staging (its own unit).
        Not at the first look (last_main None: no merge seen) and not while pre-staging is off."""
        from . import prestaging
        if self.last_main is None or not prestaging.enabled():
            return None
        if self.dry:
            say(f"main moved to {main[:8]}: would start a pre-staging run")
            return None
        note = prestaging.kick(f"main moved to {main[:8]}")
        say(note)
        return note

    def promotion_due(self, cols, now=None):
        """True when the poll should take the lock for the fast path (tangentswarm #210: with
        no Human Review cap, a Staging PR is not a reason by itself, or the daemon would take
        the lock on every poll while a head waits for its gate): a Staging PR has a gate pass
        at its head, or an ungated head is due for its re-gate (once, then every BACKSTOP s)."""
        if not needs_promotion(cols):
            return False
        now = time.time() if now is None else now
        gated = gate_times(self.log_text())
        for p in cols.get(board.STAGING, []):
            key = (p['number'], p.get('head') or '')
            if now - self.waited.get(key, -BACKSTOP) < BACKSTOP:
                continue  # the last pass left it for another reason (a draft, a Human Review conflict)
            if (f"#{key[0]}", key[1][:8]) in gated:
                return True
            if now - self.tried.get(key, -BACKSTOP) >= BACKSTOP:
                return True
        return False

    def regate(self):
        """Leftover Staging heads with no gate pass: the only ones the slow path re-gates."""
        from . import stagingplace
        if stagingplace.enabled():  # tangentswarm #211: only the place gates a Staging PR
            return []
        return [(n, h, w) for n, h, w in self.left if w.endswith('has no gate pass')]

    def slow_due(self, now=None):
        """True if a leftover head with no gate pass has not been re-gated yet, or not for
        BACKSTOP seconds. A blocked head is re-gated by its own event (the CI hook), so a
        re-gate on every poll would only hold the lock against that event."""
        now = time.time() if now is None else now
        return any(now - self.tried.get((n, h), -BACKSTOP) >= BACKSTOP for n, h, _ in self.regate())

    def mark_tried(self, now=None):
        now = time.time() if now is None else now
        for n, h, _ in self.regate():
            self.tried[(n, h)] = now

    def log_text(self):
        try:
            return Path(self.g['LOG']).read_text()
        except (KeyError, TypeError, OSError):  # no hr-gate log: no gate pass
            return ''

    def queue(self):
        try:
            return self.g['read_queue_file']()
        except Exception:
            return []

    def head_check(self, p, gated):
        """None if Staging PR p may move to Human Review now, else why not. tangentswarm #116
        (Michal 2026-11-17: "they should have been checked before they went into ready. This is
        what ready means."): every Human Review check ran when the PR entered Staging, and
        hr-gate logged the pass with the head. A move confirms that the head in the board
        cache is still the gated head. tangentswarm #157 (platform #591) adds two checks, as a
        gate pass can be older than main: a head that lacks its preview-branch resolution
        waits (resolution_hold), and ONE GitHub read must say it merges cleanly (merge_hold)."""
        n, head = p['number'], p['head'] or ''
        why = self.resolution_hold(p)  # first: a held head is not re-gated either (regate)
        if why:
            return why
        if (f'#{n}', head[:8]) not in gated:
            return f'head {head[:8]} has no gate pass'
        if p.get('draft'):  # the cache follows converted_to_draft, and confirm() writes what it found
            return 'is a draft'
        return self.merge_hold(p)

    def resolution_hold(self, p):
        """tangentswarm #157 (platform #591): why Staging PR p waits, or None. Its pre-merge
        was its worker's resolution on the preview branch (flow.resolved_off_branch), so the
        PR head lacks it. While a PR it was resolved against is still on the board (Ready,
        Staging or Human Review), the head is held: it needs a merge of main once that PR
        merges (the main recheck relays it) or a new head. Then the gate decides again."""
        from . import flow
        n, head = p['number'], p.get('head') or ''
        off = flow.resolved_off_branch(n, head)
        if not off:
            return None
        vb, tip, ahead = off
        cols = self.board or {}
        open_ = {q['number'] for c in (board.READY, board.STAGING, board.HUMAN_REVIEW) for q in cols.get(c, [])}
        still = [k for k in ahead if k in open_]
        if not still:
            return None
        return (f"needs main merge: head {head[:8]} lacks the resolution on {vb} {tip[:8]}; "
                f"it waits for {', '.join(f'#{k}' for k in still)} to merge")

    def merge_hold(self, p):
        """tangentswarm #157 (platform #591, moved 5 s after a merge to main made it conflict):
        ONE read of PR p on GitHub. None when GitHub says it merges cleanly; else why it
        waits. CONFLICTING or DIRTY refuses the move (the main recheck relays the merge);
        UNKNOWN, another head or a failed read is a wait that the next pass retries soon."""
        n = int(p['number'])
        owner, name = REPO.split('/')
        q = (f'query{{repository(owner:"{owner}",name:"{name}"){{p{n}: pullRequest(number:{n})'
             f'{{state headRefOid mergeable mergeStateStatus}}}}}}')
        try:
            d = (self.g['gql'](q)['repository'] or {}).get(f'p{n}') or {}
        except Exception as e:
            return f"{SOON}the mergeability read failed ({type(e).__name__}: {str(e)[:80]})"
        m, s = d.get('mergeable'), d.get('mergeStateStatus')
        if d.get('headRefOid') and d['headRefOid'] != p.get('head'):
            return f"{SOON}GitHub has head {d['headRefOid'][:8]}, not {(p.get('head') or '')[:8]}"
        if m == 'CONFLICTING' or s == 'DIRTY':
            return f"conflicts with main (GitHub mergeable {m}, mergeStateStatus {s})"
        if m != 'MERGEABLE':
            return f"{SOON}GitHub mergeable is {m or 'not known'}"
        return None

    def fast_path(self, cols, reread=None):
        """Move gated Staging PRs on. Returns the moved PRs. tangentswarm #210: each one goes
        where its label says (board.after_staging): human-review to Human Review, else Ready.
        Neither has a cap, so the pass goes on while Staging has a candidate. tangentswarm
        #116: the columns come from the board cache that the events keep current (no board
        read), and each move only confirms the gated head (head_check). After each move the
        cache is read again (reread). A PR moved in this pass is not picked again even when
        the cache still shows it in Staging. After the moves, off the critical path, confirm()
        asks GitHub."""
        from . import moves
        self.board, self.hr_count = cols, len(cols.get(board.HUMAN_REVIEW, []))
        if not cols.get(board.STAGING):
            return []
        reread = reread or (lambda: read_columns(self.g['gql']))
        gated = gate_times(self.log_text())
        moved, done = [], {}  # done: {n: the Staging card moved in this pass}
        routes = {}  # tangentswarm #242: (repo, n, head) -> route, for the cols of this loop only

        def route(p):
            k = (p.get('repo') or REPO, p['number'], p.get('head'))
            if k not in routes:
                routes[k] = boards.review_route(self.g['gql'], p, REPO)
            return routes[k]
        while True:
            routes.clear()  # Codex on PR #300: a reread can change labels at the same head
            staging = [q for q in cols.get(board.STAGING, []) if q['number'] not in done]
            self.board = cols
            self.hr_count = len(cols.get(board.HUMAN_REVIEW, [])) + sum(
                1 for n, q in done.items() if q.get('to') == board.HUMAN_REVIEW
                and n in {x['number'] for x in cols.get(board.STAGING, [])})
            if not staging:
                break
            order = staging_order(staging, {}, self.queue(), board.active_fast_track())
            self.left, pick = [], None
            for p in order:
                why = self.head_check(p, gated)
                if why:
                    say(f"#{p['number']} stays in Staging: {why}")
                    self.left.append((p['number'], p['head'], why))
                    continue
                if route(p) == board.HUMAN_REVIEW:
                    hr = [q for q in cols.get(board.HUMAN_REVIEW, []) if q['number'] not in done]
                    hr += [q for q in done.values() if q.get('to') == board.HUMAN_REVIEW]
                    why = self.hr_conflict(p, hr)
                    if why:
                        say(f"#{p['number']} stays in Staging: {why}")
                        self.left.append((p['number'], p['head'], why))
                        continue
                pick = p
                break
            if pick is None:
                break
            n, head = pick['number'], pick['head']
            to = route(pick)
            name = 'Human Review' if to == board.HUMAN_REVIEW else 'Ready'
            if self.dry:
                say(f"would move #{n} Staging -> {name} (gate pass at {head[:8]})")
            else:
                board.move_card(self.g, pick['item'], to, n=n, frm=board.STAGING)
                for line in moves.merge_clock([n]):  # tangentswarm #116: event -> move time
                    say(line.split('\t', 2)[2].replace('\t', ' '))
                self.g['log']('apply', n, head[:8], 'PASS', [])
                moves.log_move(n, 'Staging', name, head, note='gate pass at this head; routed by label (#210)')
                from . import readymerge  # tangentswarm #212: the head that was on staging
                readymerge.note_staged(REPO, n, head, to)
                say(f"moved #{n} Staging -> {name} (gate pass at {head[:8]})")
                if to == board.READY:
                    from . import readywake  # tangentswarm #208: a backup of the webhook's wake
                    say(readywake.wake(board.DEFAULT.number, REPO, n, head))
            done[n] = dict(pick, to=to)
            moved.append(n)
            try:  # the cache again: a move during this pass may change the order
                cols = reread()
            except Exception as e:  # go on with the last read (this pass's moves are in done)
                say(f"re-read after #{n} failed: {type(e).__name__}: {e}; the last read is used")
        now = time.time()
        for n, h, why in self.left:
            if not why.endswith('has no gate pass') and not why.startswith(SOON):
                self.waited[(n, h)] = now  # SOON (tangentswarm #157): GitHub UNKNOWN is retried on the next poll
        if done and not self.dry:
            self.confirm(done)
        return moved

    def hr_conflict(self, p, hr):
        """Why Staging PR p may not enter Human Review now, or None. tangentswarm #210 (it
        extends #178 from two PRs to all of them): every PR in Human Review merges cleanly
        with every other one, so all of them can be on staging together. p's merge with main
        is checked at Staging entry and on each main move (mainmerge); here p is test-merged
        with each Human Review head (git merge-tree, no push). A conflict keeps p in Staging
        until that PR leaves Human Review; then the main recheck relays any conflict."""
        heads = [(q['number'], q.get('head')) for q in hr if q['number'] != p['number'] and q.get('head')]
        if not heads:
            return None
        clean = self.pair_clean or self._pair_clean
        try:
            bad = [n for n, h in heads if not clean(p['head'], h)]
        except Exception as e:
            return f"the merge check with Human Review failed ({type(e).__name__}: {str(e)[:80]})"
        if bad:
            return "conflicts with Human Review " + ', '.join(f'#{n}' for n in bad)
        return None

    def _pair_clean(self, a, b):
        with self.g['ScratchRepo']() as scratch:
            scratch.ensure(a, b)
            return bool(self.g['merge_tree_clean'](scratch.dir, a, b))

    def confirm(self, done):
        """tangentswarm #116: after the moves (off the critical path), ONE GraphQL read of the
        moved PRs. A PR that is open but no longer at the head it moved at, or that became a
        draft, goes back to Staging (its new head needs its own gate). Returns the PRs sent
        back. A failed read is logged; the next sync shows any difference."""
        owner, name = REPO.split('/')
        parts = ' '.join(f'p{int(n)}: pullRequest(number:{int(n)}){{number state isDraft headRefOid}}' for n in done)
        try:
            data = self.g['gql'](f'query{{repository(owner:"{owner}",name:"{name}"){{{parts}}}}}')['repository']
        except Exception as e:
            say(f"confirm: GitHub read failed ({type(e).__name__}: {str(e)[:120]}); the moves stand")
            return []
        back = []
        for n, p in done.items():
            d = (data or {}).get(f'p{int(n)}') or {}
            if d.get('state') != 'OPEN':
                continue
            why = (f"head is {(d.get('headRefOid') or '-')[:8]}, not {p['head'][:8]}" if d.get('headRefOid') != p['head']
                   else 'is a draft' if d.get('isDraft') else None)
            if not why:
                continue
            from . import boardcache, moves
            # Codex on PR #117: the cache gets what GitHub said, so the next pass does not
            # pick the same PR again (a new head has no gate pass; a draft is refused). A
            # ready_for_review or synchronize event clears it the usual way.
            boardcache.patch({'op': 'pr', 'number': n,
                              'set': {'headRefOid': d.get('headRefOid'), 'isDraft': bool(d.get('isDraft'))}})
            try:
                board.move_card(self.g, p['item'], board.STAGING, n=n)
            except Exception as e:
                say(f"confirm: #{n} {why}; the move back to Staging failed: {type(e).__name__}: {str(e)[:120]}")
                continue
            frm = 'Ready' if p.get('to') == board.READY else 'Human Review'
            moves.log_move(n, frm, 'Staging', d.get('headRefOid') or '', note=f'confirm: {why}')
            say(f"confirm: #{n} {why}: moved back to Staging")
            back.append(n)
        return back

    def fill(self, cols):
        """(latest board, moved PRs, Human Review slots in use) after the fast path, when
        Human Review needs it. The count is from fast_path's last board read (Codex on PR #68:
        a PR moved in this pass that merged since does not hold a slot)."""
        from . import moves
        start = time.time()
        if not needs_promotion(cols):
            if not self.dry:  # tangentswarm #116: a merge that frees no move still gets its clock line
                moves.merge_clock([], upto=start)
            return cols, [], len(cols.get(board.HUMAN_REVIEW, []))
        self.board = None
        moved = self.fast_path(cols)
        if not moved and not self.dry:
            moves.merge_clock([], upto=start)
        if self.board is None:  # no board from the fast path: count as before
            return cols, moved, len(cols.get(board.HUMAN_REVIEW, [])) + len(moved)
        return self.board, moved, self.hr_count

    def slow_path(self, run=None):
        """After the fast move, Human Review still short: hr-gate --apply for each leftover head
        with no gate pass (a full gate under our lock; it moves the card to Human Review when a
        slot is free, or logs a pass the next fast path uses). No pending-promote, no merge."""
        run = run or gatelock.run_held
        for n, h, _ in self.regate():
            argv = [str(BIN / 'hr-gate'), '--apply', str(n)]
            if self.dry:
                say(f"would run {' '.join(argv)} (head {h[:8]} has no gate pass)")
                continue
            rc = run(argv)
            say(f"re-gated #{n} at {h[:8]}: hr-gate --apply rc={rc}")

    def pull_path(self):
        """SWARM_PROMOTE_PULL=1: the swarm-flow pull and its advance, with no promote step.
        The work merge happens ONCE, when the pulled PR enters Staging."""
        from . import flow
        f = flow.Flow(dry_run=self.dry, out=lambda line: None, g=self.g)
        f.step(promote=False)
        for line in f.did + f.notes:
            say('flow: ' + line)

    def board_passes(self, now=None):
        """Every BOARD_EVERY s, queue the pass of each board without staging (#45: Project 6):
        its MinBot checks and promote, for what no event finished (Codex on PR #47: a promote
        that met GitHub's mergeable UNKNOWN had no retry). Returns the boards queued."""
        now = time.time() if now is None else now
        if now - getattr(self, 'boards_at', 0.0) < BOARD_EVERY:
            return []
        self.boards_at = now
        out = []
        for b in board.BOARDS:
            if not b.staging:
                gatelock.enqueue([str(BIN / 'swarm-advance'), '--promote-board', str(b.number), '--board-pass'],
                                 by='swarm-promoted')
                out.append(b.number)
        return out

    def deploy_pass(self, now=None, check=None):
        """tangentswarm #113: every deploy.PASS_EVERY s, start the deploy of tangentswarm main
        when the live checkout lacks it and no deploy of it was tried (a merge event lost
        during a restart). One git ls-remote, no GraphQL. Returns the note or None."""
        from . import deploy
        now = time.time() if now is None else now
        if now - getattr(self, 'deploy_at', 0.0) < deploy.PASS_EVERY:
            return None
        self.deploy_at = now
        try:
            note = (check or deploy.pass_check)()
        except Exception as e:
            note = f"deploy pass failed: {type(e).__name__}: {str(e)[:160]}"
        if note:
            say(note)
        return note

    def resync(self):
        """tangentswarm #136: the movers act on a board cache that is only stale (an event that
        only the other readers need). The board read that clears it runs at the END of once():
        after the moves AND the drain of the queued refill cascade (Codex on PR #138), outside
        the serial lock, so it is never on the critical path of either refill move. It reads
        only when the cache is stale, dirty or due for its sync. Never raises."""
        from . import boardcache
        try:
            boardcache.snapshot(self.g['gql'])
        except Exception as e:
            say(f"board resync: {type(e).__name__}: {str(e)[:160]}")

    def side_work(self, cols):
        """(main SHA, main moved, queued requests): the work of a check that is not a card
        move: git ls-remote of main, the board passes, the deploy-lag check, and the cascade
        when it is due. It runs after the move (tangentswarm #116)."""
        main = self.main_sha()
        main_moved = main is not None and main != self.last_main
        if not self.dry:
            self.board_passes()
            self.deploy_lag()
            self.deploy_pass()
        why = self.cascade_due(cols, main_moved) or self.deploy_due() or self.pull_due()
        if why:
            self.queue_cascade(why)
        if main_moved:
            say(f"main is at {main[:8]} (was {(self.last_main or 'unknown')[:8]}): Staging merge recheck")
        return main, main_moved, gatelock.queued()

    def once(self, retry=False):
        """One check. Returns 'idle', 'busy' or 'promoted'. A retry after busy goes straight
        to the lock. tangentswarm #116: the columns come from the event-fed board cache, and
        when Human Review has a free slot the move runs FIRST: the main SHA (git ls-remote),
        the board passes, the deploy-lag check and the cascade check run after it."""
        main = main_moved = None
        waiting = gatelock.queued()
        if not retry:
            cols = read_columns(self.g['gql'])  # tangentswarm #116: the event-fed cache
            if self.promotion_due(cols):
                hr, st = len(cols.get(board.HUMAN_REVIEW, [])), len(cols.get(board.STAGING, []))
                say(f"Human Review {hr} (no cap), Staging {st}: moving gated Staging PRs on")
            else:
                main, main_moved, waiting = self.side_work(cols)
                from . import flow
                from . import fill
                pull_due = needs_pull(cols, flow.load_pull(), fill.staged(cols, gate_times(self.log_text())))
                if not main_moved and not waiting and not pull_due:
                    if not self.dry:
                        self.resync()  # tangentswarm #136: nothing to move or drain now
                    return 'idle'
                if waiting:
                    say(f"{len(waiting)} queued gate request(s): draining")
        try:
            with (gatelock.gate_lock('swarm-promoted') if not self.dry else _null()):
                cols = read_columns(self.g['gql'])  # the cache: our own moves and the events patch it
                cols, moved, hr = self.fill(cols)
                if moved:  # a free Staging slot: restock it now (the drain below runs it under our lock)
                    self.queue_cascade(f"promoted {', '.join('#' + str(n) for n in moved)}: restock Staging")
                if main is None:  # after the move (tangentswarm #116)
                    main, main_moved, _ = self.side_work(cols)
                drained = self.drain()
                if drained:  # a queued run may have moved cards: read again before the rest
                    cols = read_columns(self.g['gql'])  # the cache already has the drained moves
                    # tangentswarm #67: a slot freed during the drain (a merge) is filled in this pass
                    cols, moved, hr = self.fill(cols)
                    if moved:
                        self.queue_cascade(f"promoted {', '.join('#' + str(n) for n in moved)}: restock Staging")
                if main and main_moved:
                    self.main_pass(cols, moved, main)
                    self.prestaging_kick(main)
                    self.last_main = main
                if any(a[0].endswith('pending-promote') for a, _ in drained):
                    self.mark_tried()  # a queued pending-promote just ran: that was the slow path
                elif self.slow_due():
                    self.mark_tried()
                    self.slow_path()
                elif self.regate():
                    say('re-gate already ran for ' + ', '.join(f'#{n} at {h[:8]}' for n, h, _ in self.regate())
                        + f'; waiting for a new head or gate event (backstop {BACKSTOP}s)')
                if PULL:
                    self.pull_path()
        except gatelock.Busy as e:
            say(f"busy: {e}; retrying in {RETRY}s")
            return 'busy'
        if not self.dry:  # Codex on PR #138: after the drain (the refill cascade) and the lock
            self.resync()
        return 'promoted'


class _null:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def limit_pause(e, now=time.time):
    """Seconds to sleep after a GitHub rate-limit error (until the reset + 30 s), or None for
    any other error. No busy retries: each would fail again and the quota stays at 0."""
    from . import gqlmeter
    if not gqlmeter.limited(e):
        return None
    reset = getattr(e, 'reset', None)
    say(f"GitHub rate limit; it resets at {gqlmeter.when(reset)}; sleeping until then (SIGUSR1 ignored)")
    return int(max(60, (reset or now() + 600) - now() + 30))


def start_spool_thread(p, interval=1.0, stop=None):
    """Serve the worker spool every second in its own thread, so a long pass or a drain
    under the lock never delays a worker's Stop-hook or MCP request."""
    import threading
    stop = stop or threading.Event()
    if not p.dry:
        from . import spool
        back = spool.reclaim()  # a restart killed every serve process of the old daemon
        if back:
            say(f"spool: {len(back)} request(s) claimed before the restart are queued again")

    def loop():
        while not stop.is_set():
            p.each_second()
            stop.wait(interval)
    t = threading.Thread(target=loop, name='spool', daemon=True)
    t.start()
    return t


def run(p, poll=POLL, retry=RETRY, sleep=time.sleep):
    wake = {'now': False}
    signal.signal(signal.SIGUSR1, lambda *a: wake.update(now=True))
    p.poke = lambda: wake.update(now=True)  # tangentswarm #136: a deploy end wakes the loop too
    say(f"swarm-promoted: polling every {poll}s (SIGUSR1 wakes it)")
    start_spool_thread(p)
    if WATCH:
        from . import watchdog
        watchdog.start_thread(p)  # tangentswarm #40: the pane watcher and the watchdog checks
    what = 'idle'
    while True:
        limited = None
        try:
            what = p.once(retry=what == 'busy')
        except Exception as e:  # keep the daemon alive; report and retry
            say(f"error: {type(e).__name__}: {e}")
            limited = limit_pause(e)
            what = 'idle' if limited else 'busy'
        if not getattr(p, 'dry', False):
            tell_stalls()  # after the pass, outside the lock, in its own thread (tangentswarm #201)
        pause = limited or (retry if what == 'busy' else poll)
        for _ in range(pause):
            if wake['now'] and not limited:
                wake['now'] = False  # an event: the webhook has patched the cache (tangentswarm #116)
                break
            sleep(1)
        wake['now'] = wake['now'] and not limited


def main(argv=None):
    ap = argparse.ArgumentParser(prog='swarm-promoted', description=__doc__.split('\n', 1)[0])
    ap.add_argument('--once', action='store_true')
    ap.add_argument('--dry-run', action='store_true')
    a = ap.parse_args(argv)
    from . import eventdb
    eventdb.set_source('daemon')
    if not a.dry_run:
        from . import launches
        moved = launches.migrate_held(warn=say)
        if moved:
            say('held-launch list retired: unstarted records for ' + ', '.join(f'#{n}' for n in moved))
        from . import flow
        cleared = flow.clear_held()  # tangentswarm #101: no parking; the first passes find each conflict again
        if cleared:
            say('parking retired: cleared held.json (' + ', '.join(f'#{n}' for n in cleared)
                + '); each conflict goes to In Progress on the next pass')
    p = Promoter(dry_run=a.dry_run)
    if a.once:
        say('result: ' + p.once())
        return 0
    run(p)


if __name__ == '__main__':
    sys.exit(main())
