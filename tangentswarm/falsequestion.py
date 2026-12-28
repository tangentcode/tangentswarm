"""Release a card that a status report sent to Needs Input (tangentswarm #909).

Dec 27: the Stop hook read "I do not need a decision from Michal" as a question, and platform
#1336, #1342 and #1345 sat in Needs Input for about 22 hours. The detector was fixed the same day
(#886), but nothing looked back at the cards that were there already.

release_pass() runs in the watchdog's Needs Input pass, before the question is routed. It reads
the posted question of each card once per detector version (DETECTOR: a deploy that changes the
detector checks every card again) and runs the current detector on it. A status report is no
question: its worker is told to go on and the card goes back to In Progress. When the worker
reported done after that text, the done report runs again (the handoff) instead.

Only a comment that the Stop hook made from a worker's last text is released (HOOK_RE). A
question that was asked on purpose (report_status, needs_input, a Codex round limit, a cloud
worker) names how it was asked in its first line, and stays. So does a text that was cut: when
it is not clear, the text asks.

The order: claim the answer (webhook.claim_answer, so no other relay resumes the worker too),
tell the worker, note that in STATE_FILE, move the card. A failed tell gives the claim back. A
failed move is tried again without a second tell. A failure is tried again after RETRY s, and
the normal routing (the owner bot, then Michal) goes on in the meantime.
"""
import contextlib
import fcntl
import hashlib
import json
import os
import re
from pathlib import Path

from . import board, localcfg, questioncard

STATE_FILE = 'needs-input-false.json'
RETRY = int(os.environ.get('SWARM_FALSE_QUESTION_RETRY', '300'))  # s between two tries of a failed release
HOOK_RE = re.compile(r'\A\s*\*\*Question from the worker on #(\d+)\*\* \(the card is in Needs Input\)\.')
QUOTE_RE = re.compile(r'^\*\*The question:\*\*\n\n((?:>[^\n]*(?:\n|\Z))+)', re.M)
GO_ON = ("Coordinator: #{n}: the swarm took your last status report for a question and moved the card to Needs "
         "Input. That was an error: the report asks nothing. The card goes back to In Progress. Go on with your "
         "work. When it is complete, commit and push, then call handoff. A wait for the test slot is not a question.")


def _detector():
    """A hash of the code that decides what a question is."""
    h = hashlib.sha256()
    for name in ('negation.py', 'questioncard.py', 'stophook.py', 'falsequestion.py'):
        h.update(Path(__file__).with_name(name).read_bytes())
    return h.hexdigest()[:16]


DETECTOR = _detector()


def posted_text(body, n):
    """The worker's text in a Stop hook question comment of PR n, or None for any other comment."""
    body = (body or '').replace('\r\n', '\n')
    head, quote = HOOK_RE.match(body), QUOTE_RE.search(body)
    if not head or int(head.group(1)) != int(n) or not quote:
        return None
    return '\n'.join(re.sub(r'^> ?', '', line) for line in quote.group(1).splitlines()).strip()


def status_report(body, n):
    """Why the posted question of PR n is only a status report, or None when it asks (or when
    this cannot be known)."""
    from . import stophook
    text = posted_text(body, n)
    if not text or questioncard.CUT in text:
        return None
    return stophook.no_question(text, None)


# -- the state file ------------------------------------------------------------------------

def state_path():
    from . import needsinput
    return needsinput.route_path().with_name(STATE_FILE)


@contextlib.contextmanager
def _state(path):
    """{repo#n: record}, read, changed and written under one lock."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(path.name + '.lock'), 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            data = {}
        data = data if isinstance(data, dict) else {}
        before = json.dumps(data, sort_keys=True)
        yield data
        if json.dumps(data, sort_keys=True) != before:
            tmp = path.with_name(f'{path.name}.{os.getpid()}.tmp')
            tmp.write_text(json.dumps(data, indent=1, sort_keys=True))
            os.replace(tmp, path)


def _note(path, k, **kw):
    with _state(path) as d:
        d.setdefault(k, {}).update(kw)


def _routed(k):
    """The routing entry of card k (needsinput.route), or {}: it knows when the card came in."""
    from . import needsinput
    try:
        e = json.loads(needsinput.route_path().read_text()).get(k)
    except (OSError, ValueError, AttributeError):
        return {}
    return e or {}


# -- the outside calls ---------------------------------------------------------------------

class Ops:
    """What a release does outside this module. Tests replace the methods."""

    def __init__(self, g, repo):
        from . import webhook
        self.repo = repo
        self.ex = webhook.Executor(g=g)

    def cloud(self, n):
        from . import cursor_workers
        return bool(cursor_workers.record(n))

    def card(self, n):
        return self.ex.card_direct(n)

    def claim(self, n):
        from . import webhook
        return webhook.claim_answer(self.repo, n)

    def unclaim(self, n):
        from . import webhook
        webhook.release_claim(self.repo, n)

    def tell(self, n, text):
        return self.ex._to_worker(n, text)

    def move(self, n, item):
        return self.ex.move(n, item, board.IN_PROGRESS, frm=board.NEEDS_INPUT, expect=(board.NEEDS_INPUT,))

    def done_window(self, n, since):
        """The window of PR n's worker when it reported done after since (report_status, or the
        handoff tool), else None."""
        from . import agent_report, eventdb
        try:
            window, wt, _ = agent_report.Reporter(g=self.ex.g).resolve(n)
            states = [a for a in map(agent_report._act, agent_report.reports(n, since)) if a in agent_report.STATES]
            tool = eventdb.store().rows('event=? AND action=? AND actor=? AND received>=?',
                                        ('mcp', 'handoff', Path(str(wt)).name, since))
        except Exception:
            return None  # not known: the worker is told to go on, and it hands off itself
        return window if tool or (states and states[-1] == 'done') else None

    def hand_off(self, n, window):
        """Queue the done report again: the handoff, then the close (agent_report.do_done)."""
        from . import agent_report
        out = agent_report.accept('done', n, window, agent='false question release')
        if not out.get('ok'):
            raise RuntimeError(out.get('error') or 'the done report was refused')


# -- the pass ------------------------------------------------------------------------------

def release_pass(g, cards, repo, read, elsewhere=(), now=None, path=None, ops=None):
    """One pass over repo's Needs Input cards. read(n): needsinput.read_question. elsewhere: the
    numbers the snapshot shows in another column. Returns (the numbers released, the log lines)."""
    from . import needsinput
    now = now or needsinput.clock
    path = path or state_path()
    ops = ops or Ops(g, repo)
    gone = {f'{repo}#{int(n)}' for n in elsewhere} - {f'{repo}#{int(n)}' for n in cards}
    with _state(path) as d:
        for k in gone & set(d):  # it left: only the released question is kept, a return is a new entry
            if d[k].get('released'):
                d[k] = {'released': d[k]['released']}
            else:
                del d[k]
        for n in cards:
            d.setdefault(f'{repo}#{int(n)}', {}).setdefault('since', now())
        recs = json.loads(json.dumps(d))
    out, freed = [], set()
    for n in sorted(cards):
        k = f'{repo}#{int(n)}'
        try:
            line, ok = _one(n, k, recs[k], read, ops, now, path)
        except Exception as e:  # one card never stops the rest
            _note(path, k, retry_at=now() + RETRY)
            line, ok = f"{k}: the release of a false question failed: {type(e).__name__}: {str(e)[:160]}", False
        if line:
            out.append(line)
        if ok:
            freed.add(n)
    return freed, out


def _one(n, k, rec, read, ops, now, path):
    """(log line or None, released) for one card."""
    from . import needsinput
    if rec.get('checked') == DETECTOR or now() < (rec.get('retry_at') or 0):
        return None, False
    e = _routed(k)
    since = min(rec['since'], e['since']) if e.get('since') and not e.get('gone') else rec['since']
    q = read(n)
    stale = q and (q['id'] == rec.get('released') or (q['at'] and q['at'] < since - needsinput.OLD_QUESTION))
    if not q or stale:  # the card moves before its question is posted: wait for it
        if now() - since >= needsinput.escalate_after():
            _note(path, k, checked=DETECTOR)
        return None, False
    why = None if q.get('answered') or q.get('kind') != 'PullRequest' else status_report(q['text'], n)
    if not why or ops.cloud(n):
        _note(path, k, checked=DETECTOR)
        return None, False
    item, col = ops.card(n)  # read right before the act: the snapshot can be old
    if not item or col != board.NEEDS_INPUT:
        return f"{k}: its question asks nothing, but the card is in {col or 'no column'} now: not moved", False
    window = ops.done_window(n, q['at'])
    if rec.get('told') != q['id']:
        if not ops.claim(n):
            _note(path, k, checked=DETECTOR)
            return f"{k}: its question asks nothing, but an answer was relayed already: left alone", False
        try:
            if not window:
                ok, said = ops.tell(n, GO_ON.format(n=n))
                if not ok:
                    raise RuntimeError(f"no worker could take it ({said})")
        except BaseException:
            ops.unclaim(n)
            raise
        _note(path, k, told=q['id'])
        item, col = ops.card(n)  # the tell can take a while
        if not item or col != board.NEEDS_INPUT:
            return f"{k}: the worker goes on; the card is in {col or 'no column'} now: not moved", False
    if ops.move(n, item) is False:
        _note(path, k, checked=DETECTOR)
        return f"{k}: the worker goes on, but the card was not moved (archived)", False
    _note(path, k, released=q['id'])
    did = 'told the worker to go on'
    if window:
        try:
            ops.hand_off(n, window)
            did = 'its worker reported done: queued the handoff'
        except Exception as ex:
            ops.tell(n, GO_ON.format(n=n))
            did = f"the handoff was not queued ({str(ex)[:120]}): told the worker to go on"
    return (f"{k}: its Needs Input question is not a question ({why}): moved the card to {board.IN_PROGRESS}; "
            f"{did}"), True
