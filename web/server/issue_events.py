#!/usr/bin/env python3
"""The last touch and the event history of issues and PRs, for the Table view (tangentswarm #664).

The Node server runs this once per request (it caches the answer). The events DB is opened with
mode=ro. The only file it writes is the state of the touched map (below). It prints one JSON object:

  issue_events.py touched
      {"ok", "generated_at", "since", "touched": {"owner/repo#n": <epoch s>, ...}}
      the time of the newest real touch of each issue or PR in the last DAYS days
  issue_events.py history REF [REF ...]
      {"ok", "generated_at", "refs", "events": [...]}
      the events of these issues and PRs, oldest first (at most LIMIT, the newest)

A REF is owner/repo#n, or item:<node id> for a board item (its Status moves, last DAYS days).
The touched map has both kinds of keys. In the touched map a row matches a ref only by its repo
AND its number: a row with no repo (some swarm actions) never resets a clock.

The history adds two kinds of rows that have no repo (tangentswarm #675):
- A swarm row with a number but no repo (cascade minbot-check, gh and minbot commands, launcher,
  slots, stop-hook, mcp, watch). It goes to owner/repo#n only when its notes name that repo for
  the number (-R owner/repo, --repo owner/repo, owner/repo#n), or, when they name none, when the
  number has rows of exactly one repo in the last DAYS days. The same number in two repos: the
  row goes nowhere.
- The Merging place lines of a global cascade row ("place: #N tests started on ..."). The place
  serves one repo (advance.REPO), so a line goes to that repo's #N for each number it names.
  A run of "tests still running" lines of one PR shows once.
- A park or resume row of parking with no number (written before tangentswarm #718): it goes to
  owner/repo#n when its worker window is <code>-<n>-<branch> and <code> is the window code of
  owner/repo (board.window_code).
Neither kind resets the stopwatch (touch false), as in the touched map. A park is never a touch.

Each history event has a phase signal (phase_signal): what the event says about where the time
goes from then on. The page turns the signals into the spans of its timeline.

A real touch (touches) is an event on the work: a comment, a push, a review, a card move, a
swarm action that did something. These do not reset the clock: skipped events (log-only, a
'skip' decision, a cascade pass that did nothing), redeliveries, rejected deliveries (a bad
signature, an error) and bot progress (check runs, workflow runs, statuses: events_view.NOISE).
Skipped events of one kind do count: a column move on the board, also when the swarm takes no
action on it. A move by hand comes in two ways: an issues/status_changed webhook with a status
change (it has the repo and the number), and a projects_v2_item/edited webhook that changes the
Status field. The second has no repo and no number, only the node id of the board item, so it
is keyed by item:<node id> (unique on GitHub). The Table view knows the item id of each card.

A delivery has more than one row: the received row has the repo and the number, but a handled
row may have neither (webhook.drain records an exception with no payload). So the rows of a
ref are read with every other row of the same deliveries (with_deliveries) before they are
merged: else a failed delivery looks queued and counts as a touch.

The touched map is kept between runs (tangentswarm #965) in <events DB>.touched.sqlite: one row per
event that is a real touch, with its ref and time, and the last event id that was read. A run reads
only the newer rows (update_touched). The state keeps every touch, not only the newest of a ref: a
later row can turn a touch into none (a delivery that failed), and then the touch before it counts.
The state is only a cache. It is built again when it is missing or damaged, when this code or the
events DB is another one, and when the clock went back. When it cannot be used at all, the run reads
the whole window, and the answer has a note.
"""
import hashlib
import json
import os
import re
import sqlite3
import sys
import time

import webconfig  # noqa: F401  (puts the tangentswarm package on sys.path)
from tangentswarm import board, eventdb, events_view, workeragent
from tangentswarm.advance import REPO as PLACE_REPO
from tangentswarm.stagingplace import TESTS

import events_feed

DAYS = 14            # the touched map looks back this far; an older touch shows as no touch
MARGIN = 3600        # s: the state starts this long before the window, so two runs can overlap
STATE_WAIT = 10      # s: the wait for another run that writes the state
STATE_SUFFIX = '.touched.sqlite'   # the state of the touched map is next to its events DB
LIMIT = 300          # at most this many events in a history
MAX_REFS = 40        # at most this many refs in one history request
REF_RX = re.compile(r'^([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#(\d{1,9})$')
ITEM_RX = re.compile(r'^item:[A-Za-z0-9_-]{1,100}$')   # a node id is case sensitive: kept as is

# The columns that events_view.events() reads: no body, so a scan of DAYS days stays small.
COLS = ('id, delivery, stage, event, action, repo, pr, sender, sig_ok, reason, decisions, notes, '
        'error, received, received_at, source, actor, '
        "CASE WHEN event = 'issues' AND action = 'status_changed' AND stage = 'received' AND sig_ok = 1 "
        "THEN json_extract(CAST(body AS TEXT), '$.changes.status') IS NOT NULL END AS status_move, "
        "CASE WHEN event = 'projects_v2_item' AND stage = 'received' AND sig_ok = 1 "
        "AND json_extract(CAST(body AS TEXT), '$.changes.field_value.field_name') = 'Status' "
        "THEN json_extract(CAST(body AS TEXT), '$.projects_v2_item.node_id') END AS item_move")
CHUNK = 500          # at most this many delivery ids in one IN (...) query
NAMED_RX = re.compile(r'(?:-R|--repo)[ =]([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)')
NAMED_REF_RX = re.compile(r'([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#(\d{1,9})\b')
NUM_RX = re.compile(r'#(\d{1,9})\b')
WINDOW_RX = re.compile(r'(\d{1,9})-.')   # the rest of a worker window <code>-<PR>-<branch> after '<code>-'
STILL_RUNNING = 'tests still running'


def ref_of(repo, pr):
    """owner/repo#n in lower case, or '' when the repo or the number is not known."""
    return f"{repo}#{pr}".lower() if repo and pr else ''


def parse_refs(args):
    """The valid refs of args, lower case, each once, at most MAX_REFS. None when one is bad."""
    out = []
    for a in args:
        if ITEM_RX.match(a or ''):
            if a not in out:
                out.append(a)
            continue
        m = REF_RX.match(a or '')
        if not m:
            return None
        r = f"{m.group(1)}#{int(m.group(2))}".lower()
        if r not in out:
            out.append(r)
    return out[:MAX_REFS]


def base_event(e):
    """The GitHub event name of an event, without its action ('check_run/completed' -> 'check_run')."""
    return str(e.get('event') or '').split('/', 1)[0]


def status_move(r):
    """True for an issues/status_changed webhook row that changed the Status: a column move."""
    if 'status_move' in r:
        return bool(r.get('status_move'))
    if r.get('event') != 'issues' or r.get('action') != 'status_changed' or not r.get('sig_ok'):
        return False
    try:
        p = json.loads(r.get('body') or 'null')
    except (TypeError, ValueError):
        return False
    ch = p.get('changes') if isinstance(p, dict) else None
    return isinstance(ch, dict) and ch.get('status') is not None


def item_move(r):
    """The node id of the board item of a projects_v2_item row that changed the Status field
    (a column move), else ''."""
    if 'item_move' in r:
        return str(r.get('item_move') or '')
    if r.get('event') != 'projects_v2_item' or r.get('stage') != 'received' or not r.get('sig_ok'):
        return ''
    try:
        p = json.loads(r.get('body') or 'null')
    except (TypeError, ValueError):
        return ''
    if not isinstance(p, dict):
        return ''
    fv = (p.get('changes') or {}).get('field_value') if isinstance(p.get('changes'), dict) else None
    item = p.get('projects_v2_item') if isinstance(p.get('projects_v2_item'), dict) else {}
    node = item.get('node_id')
    return node if isinstance(fv, dict) and fv.get('field_name') == 'Status' and isinstance(node, str) else ''


def touches(e):
    """True when the event is a real touch of its issue or PR (see the module doc)."""
    rows = e.get('rows') or []
    if e.get('status') == 'skipped' and not e.get('error') and e.get('outcome') != 'redelivery' and any(
            r.get('stage') == 'received' and r.get('reason') is None and (status_move(r) or item_move(r))
            for r in rows):
        return True
    if e.get('status') in ('skipped', 'failed') or e.get('sig_bad') or e.get('error'):
        return False
    if any((r.get('source'), r.get('event')) in WORKER_STOPS for r in rows):
        return False   # a park is no work on the ticket (tangentswarm #718)
    if any(r.get('stage') in events_view.WEBHOOK_STAGES for r in rows) and base_event(e) in events_view.NOISE:
        return False
    return True


def event_ref(e):
    """The ref of an event: its repo and number, from its first row that has both; else
    item:<node id> for a Status move of a board item; else ''."""
    for r in e.get('rows') or []:
        k = ref_of(r.get('repo'), r.get('pr'))
        if k:
            return k
    k = ref_of(e.get('repo'), e.get('pr'))
    if k:
        return k
    node = next((item_move(r) for r in e.get('rows') or [] if item_move(r)), '')
    return f"item:{node}" if node else ''


def touch_list(rows):
    """[(event key, ref, epoch s)] of the real touches in DB rows."""
    out = []
    for e in events_view.events(rows, True):   # touches() drops the skipped ones but a status move
        k = event_ref(e) if touches(e) else ''
        if k:
            out.append((f"{e['key'][0]}:{e['key'][1]}", k, e.get('t') or 0))
    return out


def touched_map(rows, since=0):
    """{ref: epoch s of its newest real touch} from DB rows, without the touches before since."""
    out = {}
    for _, k, t in touch_list(rows):
        if t >= since and t > out.get(k, 0):
            out[k] = t
    return out


def history(rows, refs, limit=LIMIT):
    """The events of refs from DB rows, oldest first, each as events_feed.event_json plus its
    ref, whether it is a real touch, its phase signal and whether it moved the card (moved). Skipped events are in the list too
    (touch false), so the page can say why a ticket did not move. A row with '_ref' (a row with
    no repo or a place line, given to a ref by read_history) belongs to that ref only, and is
    never a touch."""
    want = set(refs)
    out = []
    for e in events_view.events(rows, True):
        given = next((r.get('_ref') for r in e.get('rows') or [] if r.get('_ref')), '')
        k = given or event_ref(e)
        if k not in want:
            continue
        j = events_feed.event_json(e)
        j.update(ref=k, touch=False if given else touches(e), phase=phase_signal(e),
                 moved=column_move(e) is not None)
        if given:
            j['key'] = f"{j['key']}:{k}"   # one place line can go to two PRs
        out.append(j)
    return out[-limit:]


# ---- the phase signals of the timeline (tangentswarm #675) ----------------------------------
# A signal says where the time goes from the event on:
#   dev      a worker works (any launcher starts it, or it is resumed)
#   dev?     the card moves to In Progress or Active: dev, unless the worker is idle (a held
#            resume, a stop or a park since its last start): a move starts no worker (#718)
#   held     a resume is held: waiting, until a worker starts
#   stop     the worker stopped or was parked: the end of dev (the next signal says what comes)
#   review   Codex reviews a head
#   review?  the PR is ready for review: review, when it ends dev
#   tests    the staging tests of the PR run
#   ci       the tests are green: staging merge, redeploy, the gate
#   input    the card waits for a person (INPUT_COLS): gold on the page (tangentswarm #845)
#   blocked  the card is in Blocked: red on the page (#845)
#   wait     waiting on anything else: on the place, in Ready, in the backlog, after a review
#   end      merged, closed or Done
# A column move gives the signal of its column, by the swarm (board move) or by hand (moved_to).
#   ''       no signal: the event is a tick only
# The same signal can come from an event that moves no card (ready for review, a test run, a
# Codex result, a closed PR). So each event also says if it is a column move (moved, column_move):
# only a move takes a card out of an input or Blocked column (#845, Codex on PR #856).
INPUT_COLS = ('needs input', 'human review', 'triage', 'discuss')  # the gold columns of the Table (TONES, table-view.ts)
BLOCKED_COLS = ('blocked', 'parked')  # Parked: the old name of Blocked (board.OLD_NAMES)
WAIT_COLS = ('ready', 'final review', 'backlog', 'todo', 'waiting', 'merge queue', 'pre-merge')  # #741: Merge Queue waits for the place; #795: Pre-Merge


def _payload(e):
    """The JSON body of the received row of a webhook event, or {}."""
    for r in e.get('rows') or []:
        if r.get('stage') == 'received' and r.get('body'):
            try:
                p = json.loads(r['body'])
            except (TypeError, ValueError):
                return {}
            return p if isinstance(p, dict) else {}
    return {}


def _notes(r):
    try:
        v = json.loads(r.get('notes') or '[]')
    except (TypeError, ValueError):
        return []
    return [str(x) for x in v] if isinstance(v, list) else []


def place_signal(line):
    """The signal of one 'place: ...' line of the Merging place."""
    if ' -> Ready' in line or ' -> In Progress' in line or ' in Ready ' in line or ' -> Merge Queue' in line \
            or ' -> Pre-Merge' in line:
        return 'wait'  # tangentswarm #741: a PR in Merge Queue waits for the place; #795: Pre-Merge too
    if ' -> Merging' in line or ' -> Pending' in line or 'tests started' in line:
        return 'tests'
    # ' -> Staging', ' -> Pending' and 'the Staging place' are in rows from before tangentswarm #835
    if (' -> Staging' in line or 'tests green' in line or 'merged into staging' in line or 'waits for staging to serve' in line
            or 'gate waits' in line or 'Redeploy run' in line):
        return 'ci'
    if ' waits: ' in line:
        return 'wait'
    return ''


def board_signal(col):
    c = (col or '').strip().lower()
    if c in ('in progress', 'active'):   # a column move starts no worker (tangentswarm #718)
        return 'dev?'
    if c == 'auto review':
        return 'review?'
    if c == 'pending':
        return 'tests'
    if c in ('merging', 'staging'):  # Staging: the name before tangentswarm #795
        return 'ci'
    if c == 'done':
        return 'end'
    if c in INPUT_COLS:
        return 'input'
    if c in BLOCKED_COLS:
        return 'blocked'
    return 'wait' if c in WAIT_COLS else ''


# A worker starts: worker-start from any launcher (workeragent.log_start: launcher, tslaunch,
# cursor), and the launch rows of each launcher. (source, event): the action that counts, None: any.
# A worker stops (tangentswarm #718): it is parked (parking: a board-event park, the fast and
# backup passes, an exited Claude; slots: a park of a Ready PR or an idle worker).
WORKER_STOPS = {('parking', 'park'), ('slots', 'park')}
WORKER_STARTS = {('launcher', 'launch'): None, ('launcher', 'start'): None, ('tslaunch', 'tslaunch'): 'launched',
                 ('p6launch', 'p6-launch'): 'launched',  # the rows from before tangentswarm #905
                 ('cursor', 'start'): None}


def moved_to(e, name, action):
    """The column a card moved into by hand, from its webhook: a projects_v2_item edit of the
    Status field (changes.field_value.to.name), or an issues/status_changed with a 'to' status.
    '' when the Status was cleared (to null). None when the event is no such move."""
    if not (name == 'projects_v2_item' and action == 'edited' or name == 'issues' and action == 'status_changed'):
        return None
    ch = _payload(e).get('changes')
    if not isinstance(ch, dict):
        return None
    if name == 'projects_v2_item':
        fv = ch.get('field_value')
        if not isinstance(fv, dict) or fv.get('field_name') != 'Status':
            return None
        ch = fv
    else:
        ch = ch.get('status')
    if not isinstance(ch, dict) or 'to' not in ch:
        return None
    to = ch['to']
    to = to.get('name') if isinstance(to, dict) else to
    return to if isinstance(to, str) else ''


def column_move(e):
    """The column that the event moved a card into, by the swarm or by hand ('' for no Status),
    or None when it moved no card: another event, or a move that failed or was skipped."""
    rows = e.get('rows') or []
    r = rows[0] if rows else {}
    if any(x.get('stage') in events_view.WEBHOOK_STAGES for x in rows):
        if e.get('status') == 'failed' or e.get('sig_bad'):
            return None
        return moved_to(e, base_event(e), str(e.get('event') or '').partition('/')[2])
    if r.get('source') != 'board' or r.get('event') != 'move' or r.get('error'):
        return None
    if 'skipped:' in str(r.get('decisions') or ''):   # board.move_card: the card is archived
        return None
    return str(r.get('action') or '')


def phase_signal(e):
    """The phase signal of an event (see above), '' for a tick only."""
    rows = e.get('rows') or []
    r = rows[0] if rows else {}
    src, ev, act = r.get('source') or '', r.get('event') or '', str(r.get('action') or '')
    if any(x.get('stage') in events_view.WEBHOOK_STAGES for x in rows):
        name, action = base_event(e), str(e.get('event') or '').partition('/')[2]
        if e.get('status') in ('failed',) or e.get('sig_bad'):
            return ''
        if name == 'pull_request' and action == 'ready_for_review':
            return 'review?'
        if name == 'pull_request' and action == 'closed':
            return 'end'
        if name == 'issues' and action == 'closed':
            return 'end'
        if name == 'workflow_run' and action == 'requested':
            path = str((_payload(e).get('workflow_run') or {}).get('path') or '')
            return 'tests' if path.rsplit('/', 1)[-1] in TESTS else ''
        return board_signal(column_move(e))
    if r.get('error'):
        return ''
    if src == 'cascade' and ev == 'place':
        sigs = [place_signal(n) for n in _notes(r)]
        return next((x for x in reversed(sigs) if x), '')
    if src == 'board' and ev == 'move':
        return board_signal(column_move(e))
    if ev == workeragent.START or (src, ev) in WORKER_STARTS and WORKER_STARTS[(src, ev)] in (None, act):
        return 'dev'
    # A cursor tell/cloud row is no signal (Codex on #676): cursor_workers.tell() writes it also when
    # the follow-up failed and only went to the retry queue, so it does not say the worker works.
    if src == 'slots' and ev in ('resume', 'feedback'):
        return 'dev' if act == 'done' else 'held' if act == 'held' else ''
    if src == 'stop-hook' and ev == 'stop' or (src, ev) in WORKER_STOPS:
        return 'stop'
    if (src, ev) == ('parking', 'resume'):
        return 'dev'
    if src == 'codex' and ev == 'codex-round':
        return 'review'
    if src == 'codex' and ev == 'codex-result':
        return 'wait'
    if src == 'readymerge' and act.startswith('merged'):
        return 'end'
    if src == 'gh' and ev == 'command' and act.startswith('pr ready') and not any('--undo' in n for n in _notes(r)):
        return 'review?'
    if src == 'cascade' and ev == 'minbot-check' and any('waits for the Merging place' in n or
                                                          'waits for the Staging place' in n or 'Pre-Merge' in n
                                                          for n in _notes(r)):
        return 'wait'
    return ''


def with_deliveries(db, rows, cols='*'):
    """rows plus every other row of the same deliveries, in id order (see the module doc)."""
    have = {r['id'] for r in rows}
    ids = sorted({r['delivery'] for r in rows if r.get('delivery')})
    out = list(rows)
    for i in range(0, len(ids), CHUNK):
        part = ids[i:i + CHUNK]
        q = f"SELECT {cols} FROM events WHERE delivery IN ({', '.join('?' * len(part))})"
        for r in db.execute(q, part):
            d = dict(r)
            if d['id'] not in have:
                have.add(d['id'])
                out.append(d)
    out.sort(key=lambda r: r['id'])
    return out


# The rows of the touched map: they name an issue or PR, or a board item. in_map() is the same rule.
IN_MAP = "((pr IS NOT NULL AND repo IS NOT NULL) OR (event = 'projects_v2_item' AND stage = 'received'))"


def in_map(r):
    return (r.get('pr') is not None and r.get('repo') is not None
            or r.get('event') == 'projects_v2_item' and r.get('stage') == 'received')


# No ORDER BY id in the first query: with it SQLite scans the table by id and does not use
# ev_received (#965). with_deliveries sorts the rows. The '+' in the second one keeps SQLite on the id.
WINDOW_Q = f"SELECT {COLS} FROM events WHERE received >= ? AND {IN_MAP}"
NEW_Q = (f"SELECT {COLS} FROM events WHERE id > ? AND id <= ? "
         f"AND (delivery IS NOT NULL OR (+received >= ? AND {IN_MAP}))")


def read_window(db, start):
    """Every row of the touched map received since start, with the other rows of its deliveries."""
    return with_deliveries(db, [dict(r) for r in db.execute(WINDOW_Q, (start,))], COLS)


def read_new(db, last, top, start):
    """(rows, deliveries): the deliveries that have a row with an id in (last, top], and every row
    that read_window(db, start) gives for them and for the new rows with no delivery. A new row of a
    delivery can have no repo and no number, but it can change what the delivery is."""
    new = [dict(r) for r in db.execute(NEW_Q, (last, top, start))]
    changed = {r['delivery'] for r in new if r.get('delivery')}
    rows = with_deliveries(db, new, COLS)
    good = [r for r in rows if in_map(r) and (r.get('received') or 0) >= start]
    ids, keep = {r['id'] for r in good}, {r['delivery'] for r in good if r.get('delivery')}
    return [r for r in rows if r['id'] in ids or r.get('delivery') in keep], changed


def code_id():
    """A hash of the code and the words that decide what a touch is: a state of other code is stale."""
    h = hashlib.sha256(repr(events_view.WORDS).encode())
    for f in (__file__, events_view.__file__):
        with open(f, 'rb') as fh:
            h.update(fh.read())
    return h.hexdigest()


def update_touched(db, state, now, days=DAYS):
    """The touched map of the last days, from the state file and the rows after its last id. One
    transaction of the state holds the read, the change and the write, so two runs cannot mix."""
    since = now - days * 86400
    start = since - MARGIN
    code = code_id()
    st = sqlite3.connect(state, timeout=STATE_WAIT, isolation_level=None)
    try:
        st.execute("BEGIN IMMEDIATE")   # close() without COMMIT rolls back
        st.execute("CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT)")
        got = st.execute("SELECT v FROM meta WHERE k = 'state'").fetchone()
        m = json.loads(got[0]) if got else {}
        # the bound first: a row that comes in during the reads has a higher id, and the next run reads it
        top = db.execute("SELECT id, received FROM events ORDER BY id DESC LIMIT 1").fetchone()
        top = (top[0], top[1]) if top else (0, None)
        at = db.execute("SELECT received FROM events WHERE id = ?", (m.get('last', 0),)).fetchone()
        good = m.get('code') == code and m['start'] <= since and at is not None and at[0] == m['at']
        if good:
            rows, changed = read_new(db, m['last'], top[0], m['start'])
            st.executemany("DELETE FROM touch WHERE key = ?", [(f'd:{d}',) for d in changed])
            start = max(start, m['start'])
        else:
            rows = read_window(db, start)
            st.execute("DROP TABLE IF EXISTS touch")
            st.execute("CREATE TABLE touch(key TEXT PRIMARY KEY, ref TEXT NOT NULL, t REAL NOT NULL) WITHOUT ROWID")
        st.executemany("INSERT OR REPLACE INTO touch(key, ref, t) VALUES(?, ?, ?)", touch_list(rows))
        st.execute("DELETE FROM touch WHERE t < ?", (start,))
        st.execute("INSERT OR REPLACE INTO meta(k, v) VALUES('state', ?)",
                   (json.dumps(dict(code=code, last=top[0], at=top[1], start=start)),))
        out = dict(st.execute("SELECT ref, max(t) FROM touch WHERE t >= ? GROUP BY ref", (since,)).fetchall())
        st.execute("COMMIT")
        return out
    finally:
        st.close()


def drop_state(state):
    """Remove a damaged state file. Its journal goes first: it must never be played into a new file."""
    for f in (state + '-journal', state):
        try:
            os.unlink(f)
        except OSError:
            pass


def read_touched(db, state, now, days=DAYS):
    """(since, touched map, note): from the state, else from the whole window with a note why."""
    since = now - days * 86400
    for last in (False, True):
        try:
            return since, update_touched(db, state, now, days), ''
        except (sqlite3.Error, OSError, ValueError, TypeError, KeyError, AttributeError) as e:
            note = f'touched state not used: {type(e).__name__}: {e}'
            # an OperationalError is a busy state or a full or read-only disk: the state can be good
            if last or isinstance(e, (sqlite3.OperationalError, OSError)):
                break
            drop_state(state)   # damaged: build it again now
    return since, touched_map(read_window(db, since - MARGIN), since), note


def named_repo(notes, n):
    """The repo that notes name for number n: one, '' when they name none, None when they name two."""
    got = set()
    for t in notes:
        got |= {m.lower() for m in NAMED_RX.findall(t)}
        got |= {m[0].lower() for m in NAMED_REF_RX.findall(t) if int(m[1]) == n}
    return None if len(got) > 1 else next(iter(got), '')


def repoless(db, nums, want, since):
    """The swarm rows (stage 'event') with a number of nums and no repo in the window, each with
    '_ref' and the repo of the one ref it belongs to (see the module doc); the others are left
    out. A webhook row with no repo is left out: its delivery has the repo in another row."""
    if not nums:
        return []
    marks = ', '.join('?' * len(nums))
    seen = {}
    for repo, pr in db.execute(f"SELECT DISTINCT lower(repo), pr FROM events WHERE pr IN ({marks}) "
                               "AND repo IS NOT NULL AND received >= ?", [*nums, since]):
        seen.setdefault(int(pr), set()).add(repo)
    out = []
    q = (f"SELECT * FROM events WHERE pr IN ({marks}) AND repo IS NULL AND stage = 'event' "
         "AND received >= ? ORDER BY id")
    for d in (dict(r) for r in db.execute(q, [*nums, since])):
        n = int(d['pr'])
        named = named_repo(_notes(d) + [str(d.get('action') or '')], n)
        if named is None:
            continue
        if not named:
            repos = seen.get(n) or set()
            if len(repos) != 1:
                continue
            named = next(iter(repos))
        k = ref_of(named, n)
        if k in want:
            out.append(dict(d, repo=named, _ref=k))
    return out


def window_rows(db, nums, want, since):
    """The park and resume rows of parking in the window that name no PR (written before
    tangentswarm #718), each given to the ref of its worker window: <code>-<n>-<branch>, where
    <code> is the window code of the ref's repo (board.window_code; unique per repo). A row with
    a repo that is not the ref's repo goes nowhere. '_ref' its ref; never a touch."""
    codes = {}
    for k in want:
        repo, _, n = k.rpartition('#')
        if repo and n.isdigit() and int(n) in nums:
            try:
                code = board.window_code(repo)
            except Exception:
                code = None
            if code and repo not in codes.setdefault(code.lower(), []):
                codes[code.lower()].append(repo)
    if not codes:
        return []
    q = ("SELECT * FROM events WHERE source = 'parking' AND event IN ('park', 'resume') AND pr IS NULL "
         "AND stage = 'event' AND received >= ? ORDER BY id")
    out = []
    for d in (dict(r) for r in db.execute(q, [since])):
        w = str(d.get('actor') or '').lower()
        for code, repos in codes.items():
            m = WINDOW_RX.match(w[len(code) + 1:]) if w.startswith(code + '-') else None
            for repo in repos if m else ():
                k = ref_of(repo, int(m.group(1)))
                if k in want and (not d.get('repo') or str(d['repo']).lower() == repo):
                    out.append(dict(d, repo=repo, pr=int(m.group(1)), _ref=k))
    return out


def place_rows(db, nums, want, since):
    """The Merging place lines of the global cascade rows in the window, as one row per PR of
    refs that a row names: source cascade, event place, its own lines only, '_ref' its ref.
    The place serves PLACE_REPO only. A run of 'tests still running' lines shows once."""
    mine = {n for n in nums if ref_of(PLACE_REPO, n) in want}
    if not mine:
        return []
    q = ("SELECT * FROM events WHERE source = 'cascade' AND event = 'cascade' AND received >= ? "
         "AND notes LIKE '%place: %' ORDER BY id")
    out, running = [], set()
    for d in (dict(r) for r in db.execute(q, [since])):
        per = {}
        for t in _notes(d):
            if not t.startswith('place: '):
                continue
            for n in {int(x) for x in NUM_RX.findall(t)} & mine:
                per.setdefault(n, []).append(t)
        for n, lines in sorted(per.items()):
            still = all(STILL_RUNNING in t for t in lines)
            if still and n in running:
                continue
            if still:
                running.add(n)
            else:
                running.discard(n)
            out.append(dict(d, repo=PLACE_REPO, pr=n, event='place', notes=json.dumps(lines),
                            decisions='[]', _ref=ref_of(PLACE_REPO, n)))
    return out


def read_history(db, refs, now=None, days=DAYS):
    """The rows of refs: by number through the (pr, id) index, then kept only when the repo is
    the ref's repo too. The rows of item:<node id> refs: the Status moves of those board items
    in the last days (no index has the node id: a scan of the projects_v2_item rows). Then the
    rows with no repo and the place lines of the last days (see the module doc)."""
    nums = sorted({int(r.rsplit('#', 1)[1]) for r in refs if not r.startswith('item:')})
    items = sorted({r[5:] for r in refs if r.startswith('item:')})
    want = set(refs)
    since = (time.time() if now is None else now) - days * 86400
    rows = []
    if nums:
        q = f"SELECT * FROM events WHERE pr IN ({', '.join('?' * len(nums))}) AND repo IS NOT NULL ORDER BY id"
        rows += [d for d in (dict(r) for r in db.execute(q, nums)) if ref_of(d.get('repo'), d.get('pr')) in want]
    if items:
        q = ("SELECT * FROM events WHERE event = 'projects_v2_item' AND stage = 'received' AND received >= ? "
             f"AND json_extract(CAST(body AS TEXT), '$.projects_v2_item.node_id') IN ({', '.join('?' * len(items))})")
        rows += [dict(r) for r in db.execute(q, [since, *items])]
    rows = with_deliveries(db, rows)
    extra = repoless(db, nums, want, since) + window_rows(db, nums, want, since) + place_rows(db, nums, want, since)
    rows = sorted(rows + extra, key=lambda r: (r['id'], r.get('_ref') or ''))
    return [events_feed.described({k: v for k, v in r.items() if k != 'headers'}) for r in rows]


def emit(obj, out=sys.stdout):
    out.write(json.dumps({'ok': obj.get('ok', True), 'generated_at': round(time.time(), 3),
                          **{k: v for k, v in obj.items() if k != 'ok'}}, separators=(',', ':'), default=str) + '\n')
    out.flush()


def run(argv, path, out=sys.stdout, now=None):
    now = time.time() if now is None else now
    if not argv or argv[0] not in ('touched', 'history') or (argv[0] == 'touched' and len(argv) != 1):
        emit(dict(ok=False, error='usage: issue_events.py touched | history REF [REF ...]'), out)
        return 2
    refs = None
    if argv[0] == 'history':
        refs = parse_refs(argv[1:])
        if not refs:
            emit(dict(ok=False, error='history needs one or more refs as owner/repo#n'), out)
            return 2
    if not os.path.exists(path):
        emit(dict(ok=True, note=f'no event DB at {path} yet', **(
            dict(refs=refs, events=[]) if refs else dict(since=now - DAYS * 86400, touched={}))), out)
        return 0
    try:
        db = events_view.connect(path)
        try:
            if refs:
                emit(dict(ok=True, refs=refs, events=history(read_history(db, refs, now), refs)), out)
            else:
                since, touched, note = read_touched(db, path + STATE_SUFFIX, now)
                emit(dict(ok=True, since=since, touched=touched, **(dict(note=note) if note else {})), out)
        finally:
            db.close()
    except sqlite3.Error as e:
        emit(dict(ok=False, error=f'events DB: {e}'), out)
        return 1
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    return run(argv, os.environ.get('SWARM_EVENTS_DB') or webconfig.path('events_db', eventdb.PATH))


if __name__ == '__main__':
    sys.exit(main())
