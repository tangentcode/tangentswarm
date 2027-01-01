"""swarm-promoted: the refill daemon, with no LLM in the path.

tangentswarm #211, #381 (Michal 2026-12-07: "I don't even want it to be a flag. I want this to
be the behavior."): the Merging place (tangentswarm.stagingplace) is the only thing that moves
a card into or out of Merging, one PR at a time. This daemon does not move cards: there is no
fast path from Merging to Human Review, no re-gate of a leftover Merging head and no pull
from Ready. It only makes sure that the cascade, which runs the place, runs soon enough.

A systemd user service. Every POLL seconds (or at once on SIGUSR1, which a webhook
receiver may send) it reads the Project 4 Status column of every PR from the board cache
(tangentswarm.boardcache: the webhook events keep it current; a sync reads the board every
SWARM_BOARD_SYNC seconds, 30 min, and logs what the events missed). Then:

  1. When main moved (git ls-remote each poll, no API quota): recheck ONLY "merges
     cleanly with main" for each Merging PR, each Ready PR already on staging and each
     Human Review PR (tangentswarm.mainmerge). A conflict goes to In Progress with a
     merge-main relay; a clean PR is left alone. Then a pre-staging run starts (#209).
  2. Queued gate requests: a caller that found the serial lock busy queued its command
     (tangentswarm.gatelock) instead of giving up; the daemon runs each one under the lock.
  3. The cascade is queued when main moved, or as a backstop while the place holds a PR or
     a PR waits for it (stagingplace.backstop, every stagingplace.EVERY s), or while revives
     or worker starts wait in slots.json (waiters_due, every WAITERS_EVERY s; #709), or a
     capacity gate refused a new-work start and there is capacity now (#994).

  tangentswarm #136: every event that frees a Human Review slot (a merge, a close, a reject,
  any move out) sends SIGUSR1, so the refill starts within a second. The movers read a board
  cache that is only stale as is (boardcache: stale is not dirty); resync() reads the board
  after the move. Every second the daemon also reads the staging .deploy-sha files
  (deploy_watch): a change with pulls in flight queues the cascade at once, and a ptw deploy
  that ended behind origin work starts the staging deploy again (tangentswarm.stagingdeploy:
  deploy-hook-reconcile.service since tangentswarm #618).

  tangentswarm #282: the Project 6 Backlog pull (p6merge.backlog_pull) also runs here, not only
  after a merge: when a park, a Needs Input exit or new Backlog work (swarm-webhook's 'fill',
  tangentswarm #495) asked for it (p6merge.request_pull), when
  the live Project 6 worker count fell (checked every 15 s), and every p6merge.PULL_EVERY s.

  tangentswarm #551: a rate-limit error with a reset time starts one pause for every swarm
  process (tangentswarm.ghpause). During it no GraphQL read goes to GitHub, and the loops of
  each_second that read GitHub (the Backlog pull, the held wakes, the Codex ask retries, the
  draft retries, the blocked sweep) do not run, so nothing is tried again every few seconds.

  tangentswarm #520 (platform #913): a GitHub rate limit does not stop the Merging place. A
  promote pass that the limit skipped is kept on disk (tangentswarm.limitq). Every
  limitq.CHECK_EVERY s (limit_work) the daemon looks at it: when the limit is over (the reset
  time came and `gh api rate_limit` shows GraphQL points, or it shows them early) it queues the
  cascade at once and ends its own pause. While the limit is on it queues `swarm-advance
  --place` every stagingplace.EVERY s (the place works by REST where it can), and its pause
  drains the gate queue (drain_due). At its start it queues every kept pass again
  (requeue_skipped), so a restart loses none.

  tangentswarm #967: a cascade request waits for the end of a fixed debounce window, and the loop
  wakes when it is due. A quiet request (the place backstop, a .deploy-sha look) is skipped when
  nothing changed since the last complete cascade (tangentswarm.cascadegate). The board passes
  and Ready sweeps of one round run in one process (gatelock.run_batch).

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

from . import board, boards, cascadegate, gatelock, localcfg

HOME = Path.home()
BIN = Path(os.environ.get('SWARM_TICK_BIN', str(HOME / 'bin')))
POLL = int(os.environ.get('SWARM_PROMOTE_POLL', '30'))
STOP_LOG = Path.home() / '.local' / 'state' / 'swarm-flow' / 'stop-hook.log'
RETRY = int(os.environ.get('SWARM_PROMOTE_RETRY', '5'))
REPO = board.PLATFORM_REPO
BOARD_EVERY = int(os.environ.get('SWARM_BOARD_EVERY', '300'))  # s between passes of a board without staging (#45)
DEPLOY_LAG = int(os.environ.get('SWARM_DEPLOY_LAG', '600'))  # s before a staging deploy lag wakes swarmbot (#37)
LAG_EVERY = 60  # s between deploy-lag checks
WATCH = os.environ.get('SWARM_WATCH', '1') != '0'  # the watchdog thread (tangentswarm.watchdog)
# tangentswarm #709: the waiters backstop. While the revive queue or the held worker starts of
# slots.json are not empty, a cascade is queued at least this often, also with no event.
WAITERS_EVERY = int(os.environ.get('SWARM_WAITERS_EVERY', '300'))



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
_QUEUE_WINDOW = {'last': None}


def keep_queue_window(ensure=None):
    """tangentswarm #779: make the merge-queue tmux window again when it is gone (it shows the
    Merging place and its local test run live). Says only a change of the outcome, so a
    missing session is not said on each pass. Never raises."""
    try:
        if ensure is None:
            from .mergequeue import ensure_window as ensure
        got = ensure()
    except Exception as e:
        got = f"{type(e).__name__}: {e}"[:200]
    if got != _QUEUE_WINDOW['last'] and got not in ('ok', 'off'):
        say(f"merge-queue window: {got}")
    _QUEUE_WINDOW['last'] = 'ok' if got in ('made', 'restarted') else got
    return got


_STORE = {'thread': None, 'at': 0.0, 'failed': {}}


def keep_board_store(gql, now=None, keep=None):
    """tangentswarm #902: every boardstore.KEEP_EVERY s, one pass of the event-built board store
    (boardstore.keep) in its own thread: the seed of a board reads GitHub, and the fold of many
    events takes time. One pass at a time. Never raises. Returns the thread, or None."""
    import threading
    from . import boardstore
    now = time.time() if now is None else now
    t = _STORE['thread']
    if gql is None or boardstore.KEEP_EVERY <= 0 or now - _STORE['at'] < boardstore.KEEP_EVERY \
            or (t is not None and t.is_alive()):
        return None
    _STORE['at'] = now

    def run():
        try:
            if keep:
                return keep()
            from . import eventdb
            store = boardstore.Store()
            try:
                boardstore.keep(store, eventdb.store(), gql, out=say, failed=_STORE['failed'])
            finally:
                store.db.close()
        except Exception as e:
            say(f"board store: {type(e).__name__}: {str(e)[:200]}")
    t = _STORE['thread'] = threading.Thread(target=run, name='board-store', daemon=True)
    t.start()
    return t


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
    """The Merging PR that goes next by queue order alone (no labels read)."""
    order = staging_order(cols.get(board.STAGING, []), {}, queue)
    return order[0] if order else None


def waiters_due(now=None, path=None):
    """tangentswarm #709: why the cascade must run for the PRs that wait for a Claude, or None.
    Only the cascade runs the revive queue (slots.run_queued; a parked platform session that
    the idle sweep resumes is queued there too) and the held worker starts (retry_starts of
    slots 'unstarted'). With no webhook event, nothing else queues the cascade, so they waited
    for hours. A queued revive that backs off (slots.backing_off) does not count: the cascade
    would skip it. Local reads only (slots.json, the host state): no GitHub quota when nothing waits.
    tangentswarm #994: also a new-work start that a capacity gate refused (slots.start_refused),
    once slots.capacity() admits a start again; until then the cascade would only refuse it again.
    The held wakes of Project 6 (parking.retry_held) are not counted: this daemon retries them
    itself, with no cascade."""
    from . import slots
    try:
        st = slots.load(path)
        revives = [k for k, rec in st['queued'].items()
                   if isinstance(rec, dict) and not slots.backing_off(rec, now)]
        starts = list(st['unstarted'])
        refused = sorted(st['refused'])
    except Exception:
        return None
    if refused:
        try:
            if slots.capacity()[0] <= 0:
                refused = []
        except Exception as e:  # the other waiters still count
            say(f"refused starts: the capacity was not read: {type(e).__name__}: {str(e)[:160]}")
            refused = []
    parts = ([f"{len(revives)} queued revive(s)"] if revives else []) + \
        ([f"{len(starts)} held worker start(s)"] if starts else []) + \
        ([f"refused new-work start(s) of {', '.join(refused)}"] if refused else [])
    return ' and '.join(parts) + ' wait for the cascade' if parts else None


class Promoter:
    def __init__(self, g=None, dry_run=False):
        import runpy
        self.g = g if g is not None else runpy.run_path(str(BIN / 'hr-gate'), run_name='swarm_promoted')
        self.dry = dry_run
        self.last_main = None  # main SHA the last main-merge recheck ran for
        self.last_hr = None    # Human Review count at the last check
        self.last_empty = None  # tangentswarm #1018: the read time of the last board read empty_status did
        self.cascade_at = 0.0  # when this daemon last queued a cascade (an empty Human Review, a timed pull re-check)
        self.net_kicked, self.net_pending = {}, []  # tangentswarm #754: MinBot safety-net records (net_due)
        self.last_deploy = None  # the staging .deploy-sha values at the last check
        self.work_seen = (None, 0.0)  # (origin work SHA, when this daemon first saw it)
        self.lag_woken = set()  # work SHAs whose lag already woke swarmbot (once per SHA)
        self.lag_checked = 0.0
        self.p6_retry_at = 0.0
        self.prestaging_retry_at = 0.0  # tangentswarm #209: the last look at a pending pre-staging run
        self.cleanup = None      # tangentswarm #118: the merge cleanup sweeper (made on first use)
        self.events = None       # tangentswarm.events reader (made on first use)
        import threading
        self._deploy_lock = threading.Lock()
        self.poke = None         # wakes the main loop at once (run() sets it; the SIGUSR1 path)
        self.deploy_seen = None  # the ptw .deploy-sha deploy_watch saw last (tangentswarm #136)
        self.redeployed = None   # the origin work SHA deploy_watch last started the deploy for
        self.paused_until = 0.0  # tangentswarm #520: the end of the rate-limit pause of run()
        self.end_pause = None    # ends that pause now (run() sets it)
        self.limit_checked = 0.0  # the last look of limit_work
        self.limit_probed = 0.0  # its last early quota read
        self.place_pass_at = 0.0  # when it last queued a place-only pass
        self.drain_tried = 0.0   # the last drain_due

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
        has no target, so its count queues nothing. A main move queues it, and so does the
        Merging place backstop (a PR in the place or waiting for it) every stagingplace.EVERY s.
        tangentswarm #709: the waiters backstop (waiters_due) every WAITERS_EVERY s."""
        now = time.time() if now is None else now
        self.last_hr = len(cols.get(board.HUMAN_REVIEW, []))
        if main_moved and self.last_main is not None:
            return "main moved"
        from . import stagingplace  # tangentswarm #211, #381: the place holds a PR or a PR waits for it
        place = stagingplace.backstop()
        if place and now - self.cascade_at >= stagingplace.EVERY:
            # not quiet with an open worker job (no event says that it ended), nor with waiters:
            # this request moves cascade_at, so a skip would hold the waiters backstop back too
            if not stagingplace.job_holders() and not waiters_due(now):
                self.quiet(place)
            return place
        net = self.net_due(now)  # tangentswarm #754 (Codex on PR #759): a PR waits for its MinBot check
        if net:
            return f"MinBot safety net: {', '.join(net)} wait(s) for a MinBot result"
        ready = self.ready_due(now)  # tangentswarm #889: only time ended the wait of a PR marked ready
        if ready:
            return f"Codex did not review the ready PR(s) {', '.join(ready)} in time: MinBot check again"
        if now - self.cascade_at >= WAITERS_EVERY:
            return waiters_due(now)
        return None

    def quiet(self, why):
        """tangentswarm #967: the cascade for why may be skipped when nothing changed."""
        self.__dict__.setdefault('quiet_whys', set()).add(why)
        return why

    def net_due(self, now):
        """tangentswarm #754: the MinBot safety-net records (minbotnet.due) that this daemon did
        not run a cascade for in the last minbotnet.LOST_AFTER s. They are kept in
        net_pending; queue_cascade marks them in net_kicked only once the request was queued."""
        from . import minbotnet
        try:
            keys = minbotnet.due(now)
        except Exception as e:
            say(f"MinBot safety net: not read: {type(e).__name__}: {str(e)[:160]}")
            return []
        kicked = self.__dict__.setdefault('net_kicked', {})
        self.net_pending = [k for k in keys if now - kicked.get(k, float('-inf')) >= minbotnet.LOST_AFTER]
        return self.net_pending

    def ready_due(self, now):
        """tangentswarm #889: the failed MinBot checks whose wait for Codex's own review of a PR
        marked ready ended by time (readyreview.due), less those this daemon ran a cascade for in
        the last minbotnet.LOST_AFTER s. No event comes then, so an idle board would leave the PR.
        Kept in ready_pending; queue_cascade marks them only once the request was queued."""
        from . import advance, minbotnet, readyreview
        kicked = self.__dict__.setdefault('ready_kicked', {})
        keys = sorted(readyreview.due(advance.load_failed(), now))
        self.ready_pending = [k for k in keys if now - kicked.get(k, float('-inf')) >= minbotnet.LOST_AFTER]
        return self.ready_pending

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
        GraphQL. A site in [staging] frozen_sites never counts (#1055). Returns the lagging
        sites, or []."""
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
        from . import gatechecks
        frozen = gatechecks.frozen_sites()
        behind = [(k, host, sha) for k, host, sha, _ in sites if sha != work and not frozen & {k, host}]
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
        cur = stagingplace.occupant()  # tangentswarm #211: the PR in the Merging place waits on a deploy too
        if (not pulls and not cur) or key == prev:
            return None
        names = ', '.join([f"#{d['pr']}" for d in pulls] + ([f"#{cur.get('pr')} in the Merging place"] if cur else []))
        if prev is None:
            return self.quiet(f"pulls in flight ({names}): first .deploy-sha check")
        new = ', '.join(f"{k} {sha[:8] if sha else '-'}" for k, sha in key if (k, sha) not in prev)
        return self.quiet(f"a staging .deploy-sha changed ({new}) with pulls in flight ({names})")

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
        origin work moved past what the ptw deploy built, start the staging deploy again (a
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
                note = (start or stagingdeploy.start)(f"{stagingdeploy.SITE} serves {(ptw or '-')[:8]}, origin work is {work[:8]}")
                say(note)
                out.append(note)
        return out

    def reload_boards(self):
        """tangentswarm #1022: take a changed board config, as swarm-webhook does (#851), so a new
        flow = "manager" reaches the Backlog pull and the watchdog checks with no restart. Only
        the each-second thread calls it: a long drain or a rate-limit pause of the main loop does
        not delay it. The other threads read board.BOARDS at each pass. Never raises."""
        try:
            said = board.reload()
        except Exception as e:
            said = f"config reload failed: {type(e).__name__}: {str(e)[:200]}"
        if said:
            say(said)

    def each_second(self):
        """Cheap work every second (its own thread): serve the worker spool
        (tangentswarm.spool: the Stop hook and swarm-worker-mcp requests from inside
        swarm-workers.slice), act on new GitHub events (tangentswarm.events, #31), and watch
        the staging .deploy-sha files (deploy_watch, tangentswarm #136). It takes a changed
        board config before the passes that use the boards (reload_boards, tangentswarm #1022)."""
        if self.dry:
            return
        try:
            self.deploy_watch()
        except Exception as e:
            say(f"deploy watch: {type(e).__name__}: {e}")
        self.reload_boards()
        from . import events, spool
        try:
            for rid in spool.dispatch(log=str(STOP_LOG)):
                say(f"spool: serving {rid}")
        except Exception as e:
            say(f"spool: {type(e).__name__}: {e}")
        self.limit_work()
        # tangentswarm #551: the loops that read GitHub do not run during the rate-limit pause.
        # Each keeps its own "last run" time, so each runs at once when the pause is over.
        go = not self.gh_paused(time.time())
        if go:
            self.retry_drafts()
        if go:
            self.retry_ready_asks()
        if go:
            self.retry_failed_asks()
        self.retry_tslaunch()
        self.retry_ready_wakes()
        if go:
            self.retry_blocked()
        if go:
            self.retry_p6held()
        if go and board.reload_waits != board.SETTLING:  # #1022: no pull with boards older than the file
            self.p6_pull()
        self.retry_prestaging()
        self.keep_tmux()  # before the held wakes: they need the agents session
        if go:
            self.retry_wakes()
        self.park_idle_workers()
        self.poll_cursor()
        self.poll_cloud()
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

    def gh_paused(self, now=None):
        """tangentswarm #551: True during the shared pause after a GitHub rate limit
        (ghpause): the caller makes no GitHub read and writes no line. The pause file is read
        again at each call. One line for each new pause end says what waits. Never raises."""
        from . import ghpause, gqlmeter
        now = time.time() if now is None else now
        try:
            end = ghpause.until(now)
        except Exception as e:
            say(f"rate-limit pause: {type(e).__name__}: {str(e)[:160]}")
            return False
        if end <= now:
            return False
        if end != getattr(self, 'gh_pause_said', None):
            self.gh_pause_said = end
            say(f"GitHub rate-limit pause until {gqlmeter.when(end)}: the Backlog pull, the held wakes, "
                "the Codex ask retries, the draft retries and the blocked sweep wait until then")
        return True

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

    def cascade_now(self, why, now=None):
        """Queue the whole cascade, due after its debounce window (#967), and set its rerun flag.
        `swarm-advance --cascade` without --if-flagged is its own request in the gate queue: a `--cascade --if-flagged`
        that waits there for a later time (advance.requeue_after: the reset + 60 s) does not
        hold it back, and no queue file is rewritten."""
        from . import advance
        advance.flag_rerun(by=f"swarm-promoted: {why}")
        gatelock.enqueue([str(BIN / 'swarm-advance'), '--cascade'], by=f"swarm-promoted: {why}"[:160],
                         after=(time.time() if now is None else now) + cascadegate.debounce())

    def limit_work(self, now=None, probe=None):
        """tangentswarm #520: every limitq.CHECK_EVERY s, the promotes that a rate limit skipped
        (limitq) and the Merging place during a limit. Returns 'retry' (the limit is over: the
        cascade is queued, the pause ends), 'place' (the limit is on: a place-only pass is
        queued), or None.

        The limit is over when an entry is due and GitHub shows GraphQL points now (probe:
        gqlmeter.graphql_left, a REST read that costs no quota; read just before the action).
        A probe that cannot be read counts as over for a due entry: the retry itself finds
        out. While a long wait is ahead (more than gqlmeter.SECONDARY_WAIT + limitq.SLACK s) the probe also
        runs every limitq.PROBE_EVERY s, so a limit that ends early is seen early. The entries
        stay until a place pass ran to its end (limitq.done): after a queued retry they wait
        gqlmeter.SECONDARY_WAIT s for the next one. Never raises."""
        from . import gqlmeter, limitq, stagingplace
        now = time.time() if now is None else now
        if self.dry or now - self.limit_checked < limitq.CHECK_EVERY:
            return None
        self.limit_checked = now
        try:
            pend = limitq.pending(now)
            paused = now < self.paused_until
            if not pend and not paused:
                return None
            due = [e for e in pend if float(e.get('retry_at') or 0) <= now]
            far = [e for e in pend
                   if float(e.get('retry_at') or 0) - now > gqlmeter.SECONDARY_WAIT + limitq.SLACK]
            left = reset = None
            asked = bool(due) or (bool(far) and now - self.limit_probed >= limitq.PROBE_EVERY)
            if asked:
                self.limit_probed = now
                read_at = time.time()
                left, reset = (probe or gqlmeter.graphql_left)()
                if left:  # tangentswarm #551: points again: end the pause that is older than this read
                    from . import ghpause
                    ghpause.clear(f"GraphQL points left: {left}", out=say, noted_before=read_at)
            if asked and (left or (due and left is None)):
                names = ', '.join(limitq.name(e) for e in pend)
                early = '' if due else ' (before the reset time)'
                self.cascade_now(f"the rate limit is over{early}: {len(pend)} skipped promote(s)", now=now)
                # after the queue write: a failed write leaves the entries due for the next look
                limitq.defer(now + gqlmeter.SECONDARY_WAIT, now=now)
                say(f"rate limit over{early} (GraphQL points left: {'unknown' if left is None else left}): "
                    f"queued the cascade for {names}")
                if self.end_pause:
                    self.end_pause()
                if self.poke:
                    self.poke()
                return 'retry'
            if due:  # still no points: wait for the reset that GitHub names now
                until = (reset if reset and reset > now else now + gqlmeter.SECONDARY_WAIT) + limitq.SLACK
                limitq.defer(until, now=now)
                say(f"rate limit still on (GraphQL points left: 0): {len(due)} skipped promote(s) wait "
                    f"until {gqlmeter.when(until)}")
            if now - self.place_pass_at >= stagingplace.EVERY and stagingplace.backstop():
                gatelock.enqueue([str(BIN / 'swarm-advance'), '--place'], by='swarm-promoted: rate limit')
                self.place_pass_at = now  # after the queue write
                say(f"rate limit on: queued a place-only pass ({stagingplace.backstop()})")
                if self.poke:
                    self.poke()
                return 'place'
        except Exception as e:
            say(f"limit work: {type(e).__name__}: {str(e)[:160]}")
        return None

    def requeue_skipped(self, now=None):
        """tangentswarm #520: at the daemon's start, queue again every promote that a rate limit
        skipped before the restart (limitq, on disk). The rerun flag is set, and the cascade
        waits in the gate queue for the earliest retry time; limit_work runs it earlier when
        GitHub shows points. Returns the entries. Never raises."""
        from . import advance, gqlmeter, limitq
        now = time.time() if now is None else now
        try:
            pend = limitq.pending(now)
            if not pend or self.dry:
                return pend
            first = min(float(e.get('retry_at') or 0) for e in pend)
            advance.flag_rerun(by='swarm-promoted: skipped promotes kept over a restart')
            gatelock.enqueue([str(BIN / 'swarm-advance'), '--cascade', '--if-flagged'],
                             by='swarm-promoted: skipped promotes kept over a restart',
                             after=first if first > now else None)
            for e in pend:
                say(f"{limitq.name(e)}: its promote pass was skipped by a rate limit "
                    f"{int(now - (e.get('at') or now))}s ago; queued again, due "
                    + (f"at {gqlmeter.when(e.get('retry_at'))}" if float(e.get('retry_at') or 0) > now else 'now'))
            return pend
        except Exception as e:
            say(f"skipped promotes not queued again: {type(e).__name__}: {str(e)[:160]}")
            return []

    def drain_due(self, now=None, every=None):
        """tangentswarm #520: run the swarm-advance requests that are due, under the lock, with
        no board read. run() calls it each second of a rate-limit pause (at most every `every`
        s, RETRY), so the gate queue is drained during the limit too. A swarm-advance run that
        meets the limit exits EXIT_BUSY and is queued again for later (advance.requeue_after,
        gatelock.requeue), so no request is lost and there is no busy loop. The other tools
        (hr-gate, pending-promote) give no such exit code: their requests wait for the end of
        the pause, as before. Returns [(argv, rc)]. Never raises."""
        now = time.time() if now is None else now
        if self.dry or now - self.drain_tried < (RETRY if every is None else every):
            return []
        self.drain_tried = now
        def ours(argv):
            return os.path.basename(argv[0]) == 'swarm-advance'
        try:
            if not [1 for _, r in gatelock.queued(now=now) if r.get('argv') and ours(r['argv'])] \
                    and not gatelock.stale_claims():  # #754: the drain puts a stale claim back first
                return []
            with gatelock.gate_lock('swarm-promoted'):
                return gatelock.drain(self.run_request, say, only=ours, batch=gatelock.run_batch)
        except gatelock.Busy as e:
            say(f"busy: {e}; the queued gate requests wait")
        except Exception as e:
            say(f"drain during the rate-limit pause: {type(e).__name__}: {str(e)[:160]}")
        return []

    def retry_tslaunch(self, now=None, retry=None):
        """Every tslaunch.RETRY_EVERY s: send again the MethBot exceptions of Project 6
        launches whose POST failed (Codex on PR #108). Never raises."""
        from . import tslaunch
        now = time.time() if now is None else now
        if now - self.p6_retry_at < tslaunch.RETRY_EVERY:
            return
        self.p6_retry_at = now
        try:
            sent, left = (retry or tslaunch.retry_pending)()
            if sent or left:
                say(f"tslaunch: {sent} kept owner bot exception(s) sent, {left} still kept")
        except Exception as e:
            say(f"tslaunch retry: {type(e).__name__}: {e}")

    def retry_ready_wakes(self, now=None, retry=None):
        """Every tslaunch.RETRY_EVERY s: send again the Ready wakes of boards with their own
        owner bot whose POST failed (tangentswarm #220, Codex on PR #276). Never raises."""
        from . import tslaunch, readywake
        now = time.time() if now is None else now
        if now - getattr(self, 'ready_retry_at', 0.0) < tslaunch.RETRY_EVERY:
            return
        self.ready_retry_at = now
        try:
            sent, left = (retry or readywake.retry_pending)()
            if sent or left:
                say(f"ready wake: {sent} kept wake(s) sent, {left} still kept")
        except Exception as e:
            say(f"ready wake retry: {type(e).__name__}: {e}")
    def retry_blocked(self, now=None, sweep=None, recheck=None, cycles=None):
        """tangentswarm #245: lift the `blocked` holds whose blockers closed. tangentswarm #431:
        after the webhook's poke (a close or merge in a swarm repo) it rechecks at once only the
        items that the closed item blocks (blocked.recheck, the reverse native relationship);
        every blocked.SWEEP_EVERY s, or after a poke with no item, the full sweep is the
        backstop (a missed event, or a blocker outside the swarm repos). tangentswarm #1068: right
        before the full sweep, cycles() finds the PRs that wait for each other (waitcycle.run) and
        opens the incidents that are still due; its failure does not stop the sweep. Never raises."""
        from . import blocked
        now = time.time() if now is None else now
        last = getattr(self, 'blocked_at', 0.0)
        try:
            items = blocked.take_pokes()
        except Exception as e:
            say(f"blocked pokes: {type(e).__name__}: {e}")
            items = [blocked.ALL]
        full = now - last >= blocked.SWEEP_EVERY or blocked.ALL in items
        if not full and not items:
            return
        try:
            if full:
                self.blocked_at = now
                if cycles or sweep is None:
                    self.wait_cycles(cycles)
                rs = (sweep or blocked.sweep)()
            else:
                rs = (recheck or blocked.recheck)(items, out=lambda line: say(f"blocked: {line}"))
            for r in rs:
                if r['state'] in ('lifted', 'error'):
                    say(f"blocked: {r['state']}: {r['why']}")
        except Exception as e:
            say(f"blocked sweep: {type(e).__name__}: {e}")
            if not full:
                blocked.poke()  # the next pass sweeps every held item: no poke is lost

    def wait_cycles(self, run=None):
        """tangentswarm #1068: one pass of waitcycle.run and samerounds.retry. Never raises."""
        from . import samerounds, waitcycle
        try:
            (run or waitcycle.run)(out=say)
        except Exception as e:
            say(f"wait cycles: {type(e).__name__}: {str(e)[:200]}; the next sweep tries again")
        try:
            for line in samerounds.retry():
                say(f"same rounds: {line}")
        except Exception as e:
            say(f"same rounds: {type(e).__name__}: {str(e)[:200]}")

    def retry_p6held(self, now=None, retry=None, every=60):
        """tangentswarm #285: every `every` s, queue again the Project 6 launches that the worker
        cap held (tslaunch.retry_held), while a slot is free. Never raises."""
        from . import tslaunch
        now = time.time() if now is None else now
        if now - getattr(self, 'p6_held_at', 0.0) < every:
            return
        self.p6_held_at = now
        try:
            if retry is None and not tslaunch.held():
                return
            if retry is None:  # tangentswarm #311: the labels are read again just before the order is used
                tslaunch.retry_held(out=lambda line: say(f"tslaunch: {line}"), fresh=tslaunch.read_pick)
            else:
                retry(out=lambda line: say(f"tslaunch: {line}"))
        except Exception as e:
            say(f"tslaunch held: {type(e).__name__}: {e}")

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

    def retry_drafts(self, now=None, card=None, draft=None):
        """tangentswarm #452: every draftq.EVERY s, the draft conversions that a rate limit
        stopped (draftq.retry_due: the PR and card are read again first). Never raises."""
        from . import board, draftq
        now = time.time() if now is None else now
        if now - getattr(self, 'draft_retry_at', 0.0) < draftq.EVERY:
            return None
        self.draft_retry_at = now
        try:
            if not draftq.pending():
                return None
            card = card or (lambda repo, n: board.pr_card(self.g['gql'], repo, n))
            draft = draft or (lambda repo, n: board.make_draft(n, repo))
            return draftq.retry_due(card, draft, out=lambda line: say(line))
        except Exception as e:
            say(f"draft retry: {type(e).__name__}: {e}")
            return None

    def retry_ready_asks(self, now=None, read=None, ask=None):
        """tangentswarm #486 (Codex on PR #489): every draftclean.EVERY s, the post-ready Codex
        ask of each PR the swarm made ready on a draft-time clean result, until Codex posts a
        result for the head (draftclean.retry_asks; codexrounds.ask skips a pending ask). Never
        raises."""
        from . import draftclean
        now = time.time() if now is None else now
        if now - getattr(self, 'ready_ask_at', 0.0) < draftclean.EVERY:
            return None
        self.ready_ask_at = now
        try:
            if not draftclean.load():
                return None
            from . import advance, codexrounds
            read = read or (lambda repo, n: advance.codex_details(self.g['gql'], n, repo))
            ask = ask or (lambda repo, n, head, full: codexrounds.ask(n, head, 'swarm-promoted', full, repo=repo))
            return draftclean.retry_asks(read, ask, out=lambda line: say(line))
        except Exception as e:
            say(f"ready ask retry: {type(e).__name__}: {e}")
            return None

    def retry_failed_asks(self, now=None, read=None, card=None, ask=None):
        """tangentswarm #490 (Codex on PR #491): every codexfail.EVERY s, a new Codex ask for each
        PR whose review Codex could not complete, on every board, once its backoff ended
        (codexfail.retry; codexrounds.ask keeps the retry limit and the backoff). Never raises."""
        from . import codexfail
        now = time.time() if now is None else now
        if now - getattr(self, 'failed_ask_at', 0.0) < codexfail.EVERY:
            return None
        self.failed_ask_at = now
        try:
            if not codexfail.load():
                return None
            from . import advance, board, codexrounds
            read = read or (lambda repo, n: advance.codex_details(self.g['gql'], n, repo))
            card = card or (lambda repo, n: board.pr_card(self.g['gql'], repo, n))
            ask = ask or (lambda repo, n, head, full, c: codexrounds.ask(
                n, head, 'swarm-promoted', full, repo=repo, retry_only=True,
                still=board.still_in(self.g, c.get('item'), (c.get('col'),))))
            return codexfail.retry(read, card, ask, out=lambda line: say(line), now=now)
        except Exception as e:
            say(f"codex failed retry: {type(e).__name__}: {e}")
            return None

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

    def keep_tmux(self, now=None, check=None, thread=True):
        """tangentswarm #1013: every tmuxrecover.EVERY s, make the tmux server and the agents
        session again when they are gone, and keep a wake for each worker that ended with them,
        in a thread of its own. One pass at a time. Never raises."""
        from . import tmuxrecover
        if not tmuxrecover.ENABLED:
            return
        now = time.time() if now is None else now
        if now - getattr(self, 'tmux_at', 0.0) < tmuxrecover.EVERY:
            return
        t = getattr(self, 'tmux_thread', None)
        if t and t.is_alive():
            return
        self.tmux_at = now

        def go():
            try:
                (check or tmuxrecover.check)(out=lambda line: say(f"tmux: {line}"))
                self.tmux_error = None
            except Exception as e:
                error = f"{type(e).__name__}: {e}"
                if error != getattr(self, 'tmux_error', None):  # the same error is said once
                    say(f"tmux: {error}")
                self.tmux_error = error
        if not thread:
            return go()
        self.tmux_thread = threading.Thread(target=go, name='keep-tmux', daemon=True)
        self.tmux_thread.start()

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

    def poll_cloud(self, now=None, poll=None, thread=True):
        """Every cloudworkers.POLL_EVERY s: one poll of the Codex cloud and Claude cloud workers
        (tangentswarm #1030), in a thread of its own. One poll at a time. Never raises."""
        from . import cloudworkers
        now = time.time() if now is None else now
        if now - getattr(self, 'cloud_poll_at', 0.0) < cloudworkers.POLL_EVERY:
            return
        self.cloud_poll_at = now
        busy = getattr(self, 'cloud_lock', None) or threading.Lock()
        self.cloud_lock = busy
        if not busy.acquire(blocking=False):
            return

        def go():
            try:
                (poll or (lambda: cloudworkers.poll(out=lambda line: say(f"cloud worker: {line}"))))()
            except Exception as e:
                say(f"cloud worker poll: {type(e).__name__}: {str(e)[:200]}")
            finally:
                busy.release()
        if thread:
            threading.Thread(target=go, name='cloud-poll', daemon=True).start()
        else:
            go()

    def queue_cascade(self, why, now=None):
        """Set the rerun flag and queue `swarm-advance --cascade --if-flagged` in the gate
        queue. tangentswarm #709 (AGENTS.md class 3): cascade_at, which spaces the backstops,
        is kept only when the request was queued; a failed flag or queue write is tried again
        at the next poll."""
        from . import advance
        prev, self.cascade_at = self.cascade_at, time.time() if now is None else now
        if self.dry:
            say(f"{why}: would queue swarm-advance --cascade")
            return
        quiet = why in self.__dict__.setdefault('quiet_whys', set())
        self.quiet_whys.discard(why)
        try:
            advance.flag_rerun(by=f"swarm-promoted: {why}", **({'quiet': True} if quiet else {}))
            note = advance.queue_cascade()
        except OSError as e:
            note = f"NOT queued ({e})"
        if note.startswith('NOT'):
            self.cascade_at = prev
        else:  # tangentswarm #754: the net records this cascade is for (class 3: after the queue write)
            kicked = self.__dict__.setdefault('net_kicked', {})
            for k in getattr(self, 'net_pending', None) or []:
                kicked[k] = self.cascade_at
            self.net_pending = []
            kicked = self.__dict__.setdefault('ready_kicked', {})  # tangentswarm #889, the same rule
            for k in getattr(self, 'ready_pending', None) or []:
                kicked[k] = self.cascade_at
            self.ready_pending = []
        say(f"{why}: cascade {note}")

    def run_request(self, argv):
        """Run one queued request in its own process, or none for a cascade that has nothing to
        do (cascadegate.skip, #967). A cascade that was killed or timed out gets its rerun flag
        back (it took the flag when it started), so its retry runs. Returns the exit code."""
        if not cascadegate.is_cascade(argv):
            return gatelock.run_held(argv)
        from . import advance
        try:
            why = cascadegate.skip(self.g.get('SITES') if hasattr(self.g, 'get') else None)
        except Exception as e:
            say(f"cascade skip check: {type(e).__name__}: {str(e)[:160]}")
            why = None
        if why:
            say(f"cascade skipped: {why}")
            return 0
        rc = None
        try:
            rc = gatelock.run_held(argv)
        finally:
            if rc is None or rc < 0:
                advance.flag_rerun(by='swarm-promoted: the cascade did not end')
        return rc

    def drain(self):
        """Run the queued gate requests (tangentswarm.gatelock queue) under our lock."""
        if self.dry:
            for _, req in gatelock.queued():
                say(f"would run queued {' '.join(req.get('argv') or [])}")
            return []
        return gatelock.drain(self.run_request, say, batch=gatelock.run_batch)

    def main_pass(self, cols, moved, main):
        """Main moved: recheck only "merges cleanly with main" for the Merging PRs left, for
        the Ready PRs already on staging (tangentswarm #210: they wait there for their merge;
        a conflict with main would also block the future main of every later pull), and for
        every Human Review PR (tangentswarm #157, platform #591: Michal merges it, so a merge
        to main that makes it conflict sends it back to In Progress with a merge-main relay).
        A PR this pass moved on is checked in the column it went to, also when a lagging
        read still shows it in Merging."""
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
            if not b.staging and b.number not in out:  # tangentswarm #594: one request a project
                gatelock.enqueue([str(BIN / 'swarm-advance'), '--promote-board', str(b.number), '--board-pass'],
                                 by='swarm-promoted')
                out.append(b.number)
        return out

    def ready_sweeps(self, now=None, enqueue=None):
        """tangentswarm #414: every readysweep.SWEEP_EVERY s, queue the plain Ready merge of
        each swept board (the fallback of the Ready event). Returns the boards queued. Never
        raises."""
        from . import readysweep
        now = time.time() if now is None else now
        try:
            out = readysweep.periodic(now=now, last=getattr(self, 'ready_sweep_at', None), enqueue=enqueue)
        except Exception as e:
            say(f"ready sweep queue: {type(e).__name__}: {str(e)[:160]}")
            return []
        if out:
            self.ready_sweep_at = now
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

    def repo_deploy_pass(self, now=None, check=None):
        """tangentswarm #689: every deploy.PASS_EVERY s, the reconcile pass of the per-repo deploy
        units (repodeploy.pass_all): a merge whose webhook was missed still starts its unit.
        One git ls-remote per configured repo, no GraphQL. Returns the notes."""
        from . import deploy, repodeploy
        now = time.time() if now is None else now
        if now - getattr(self, 'repo_deploy_at', 0.0) < deploy.PASS_EVERY:
            return []
        self.repo_deploy_at = now
        try:
            notes = (check or repodeploy.pass_all)()
        except Exception as e:
            notes = [f"repo deploy pass failed: {type(e).__name__}: {str(e)[:160]}"]
        for note in notes:
            say(note)
        return notes

    def resync(self):
        """tangentswarm #136: the movers act on a board cache that is only stale (an event that
        only the other readers need). The board read that clears it runs at the END of once():
        after the moves AND the drain of the queued refill cascade (Codex on PR #138), outside
        the serial lock, so it is never on the critical path of either refill move. It reads
        only when the cache is stale, dirty or due for its sync. Never raises."""
        from . import boardcache
        try:
            self.empty_status(boardcache.snapshot(self.g['gql']))
        except Exception as e:
            say(f"board resync: {type(e).__name__}: {str(e)[:160]}")

    def empty_status(self, snap):
        """tangentswarm #1018: an open issue that the board read shows with an empty Status (its
        opened delivery was lost) goes to Triage (colsweep.repair_empty). Once for each board
        read: a move that failed is tried again after the next one, and by the column sweep."""
        from . import boardcache, colsweep
        if self.dry or snap.get('at') == self.last_empty:
            return
        items = [it['id'] for it, _ in boardcache.open_issues(snap) if boardcache.col(it) is None]
        lines = colsweep.repair_empty(self.g['gql'], items, board.DEFAULT, g=self.g)
        if lines is None:  # the column sweep runs now: look again at the next check
            return
        self.last_empty = snap.get('at')
        for line in lines:
            say(f"board sync: {line}")

    def side_work(self, cols):
        """(main SHA, main moved, queued requests): the work of a check that is not a card
        move: git ls-remote of main, the board passes, the deploy-lag check, and the cascade
        when it is due. It runs after the move (tangentswarm #116)."""
        main = self.main_sha()
        main_moved = main is not None and main != self.last_main
        if not self.dry:
            self.board_passes()
            self.ready_sweeps()
            self.deploy_lag()
            self.deploy_pass()
            self.repo_deploy_pass()
        why = self.cascade_due(cols, main_moved) or self.deploy_due()
        if why:
            self.queue_cascade(why)
        if main_moved:
            say(f"main is at {main[:8]} (was {(self.last_main or 'unknown')[:8]}): Merging recheck")
        # tangentswarm #411: due only; #754: a stale claim (its drainer died) also needs a drain
        return main, main_moved, gatelock.queued(now=time.time()) + gatelock.stale_claims()

    def once(self, retry=False):
        """One check. Returns 'idle', 'busy' or 'promoted'. A retry after busy goes straight
        to the lock. tangentswarm #116: the columns come from the event-fed board cache. The
        Merging place moves the cards (tangentswarm #211, #381): this daemon only queues the
        cascade, drains queued gate requests and rechecks against a new main."""
        main = main_moved = None
        waiting = gatelock.queued(now=time.time())
        if not retry:
            cols = read_columns(self.g['gql'])  # tangentswarm #116: the event-fed cache
            main, main_moved, waiting = self.side_work(cols)
            if not main_moved and not waiting:
                if not self.dry:
                    self.resync()  # tangentswarm #136: nothing to drain or recheck now
                return 'idle'
            if waiting:
                say(f"{len(waiting)} queued gate request(s): draining")
        try:
            with (gatelock.gate_lock('swarm-promoted') if not self.dry else _null()):
                cols = read_columns(self.g['gql'])  # the cache: our own moves and the events patch it
                self.clock_line()
                if main is None:
                    main, main_moved, _ = self.side_work(cols)
                if self.drain():  # a queued run may have moved cards: read again before the rest
                    cols = read_columns(self.g['gql'])  # the cache already has the drained moves
                    self.clock_line()
                if main and main_moved:
                    self.main_pass(cols, (), main)
                    self.prestaging_kick(main)
                    self.last_main = main
        except gatelock.Busy as e:
            say(f"busy: {e}; retrying in {RETRY}s")
            return 'busy'
        if not self.dry:  # Codex on PR #138: after the drain (the refill cascade) and the lock
            self.resync()
        return 'promoted'

    def clock_line(self):
        """tangentswarm #116: a merge gets its merge clock line also when no card moves here."""
        if not self.dry:
            from . import moves
            moves.merge_clock([], upto=time.time())

class _null:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def limit_pause(e, now=time.time):
    """Seconds to pause after a GitHub rate-limit error (until the reset + 30 s), or None for
    any other error. No busy retries: each would fail again and the quota stays at 0.
    tangentswarm #520: run() still drains the gate queue in the pause, and limit_work ends the
    pause as soon as GitHub shows points for a skipped promote."""
    from . import gqlmeter
    if not gqlmeter.limited(e):
        return None
    reset = getattr(e, 'reset', None)
    say(f"GitHub rate limit; it resets at {gqlmeter.when(reset)}; no board pass until then (SIGUSR1 "
        "ignored); the gate queue is still drained, and a skipped promote runs when the limit is over")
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
    p.end_pause = lambda: wake.update(over=True)  # tangentswarm #520: limit_work ends a rate-limit pause
    say(f"swarm-promoted: polling every {poll}s (SIGUSR1 wakes it)")
    if hasattr(p, 'requeue_skipped'):
        p.requeue_skipped()  # before the spool thread: limit_work finds the queue request there
    start_spool_thread(p)
    if WATCH:
        from . import watchdog
        watchdog.start_thread(p)  # tangentswarm #40: the pane watcher and the watchdog checks
    what = 'idle'
    while True:
        limited, looked = None, time.time()
        try:
            what = p.once(retry=what == 'busy')
        except Exception as e:  # keep the daemon alive; report and retry
            say(f"error: {type(e).__name__}: {e}")
            limited = limit_pause(e)
            what = 'idle' if limited else 'busy'
        if not getattr(p, 'dry', False):
            tell_stalls()  # after the pass, outside the lock, in its own thread (tangentswarm #201)
            keep_queue_window()
            keep_board_store((getattr(p, 'g', None) or {}).get('gql'))
        pause = limited or (retry if what == 'busy' else poll)
        if not limited:
            wake['over'] = False  # a "limit over" from before is not for a later pause
        p.paused_until = time.time() + pause if limited else 0.0
        for _ in range(pause):
            if wake['now'] and not limited:
                wake['now'] = False  # an event: the webhook has patched the cache (tangentswarm #116)
                break
            if what != 'busy' and not limited:  # #967: a request whose debounce window ended
                now = time.time()
                if gatelock.ripe(looked, now):
                    break
                looked = now
            if limited and wake.get('over'):  # tangentswarm #520: the limit is over; run the skipped promote
                say('the rate-limit pause ends now: the limit is over')
                break
            if limited and time.time() >= p.paused_until:
                break  # a long drain in the pause does not make the pause longer
            if limited and hasattr(p, 'drain_due'):
                p.drain_due()  # tangentswarm #520: the gate queue is drained during the limit too
            sleep(1)
        p.paused_until = 0.0
        wake['over'] = False
        wake['now'] = wake['now'] and not limited


def main(argv=None):
    ap = argparse.ArgumentParser(prog='swarm-promoted', description=__doc__.split('\n', 1)[0])
    ap.add_argument('--once', action='store_true')
    ap.add_argument('--dry-run', action='store_true')
    a = ap.parse_args(argv)
    localcfg.require('swarm-promoted')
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
