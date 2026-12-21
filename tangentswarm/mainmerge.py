"""swarm-mainmerge: after main moves, recheck ONLY "merges cleanly with main" per Staging PR.

tangentswarm #210: a Ready PR that already went through Staging is on staging too (it waits
for the owner bot's merge), so it gets the same recheck; its card column is in its 'col'.

A merge to main used to force full rechecks (hr-gate --sweep --demote, pending-promote),
each several minutes under the serial lock. Nothing else a Staging PR passed at entry
depends on main. So on a new main SHA, each Staging PR gets one local merge-tree probe
(no API call; cached per (main, head)). A PR that conflicts goes to In Progress and gets
a merge-main relay (merge commit, no rebase). A clean PR is left alone.

The relay is written to /tmp/relay-<PR>-mergemain-<HHMM>.md. The daemon gives it to the
PR's Claude through Flow.hand_off: now, or it waits for a Claude in In Progress
(tangentswarm #101). The swarm-promoted daemon calls recheck() when it sees a
new main SHA (git ls-remote, every poll).
"""
import json
import os
import subprocess
import time
from pathlib import Path

from . import board

CACHE = Path(os.environ.get('SWARM_MAINMERGE_CACHE', str(Path.home() / '.cache' / 'swarm-mainmerge.json')))
RELAY_DIR = Path(os.environ.get('SWARM_RELAY_DIR', '/tmp'))
KEEP = 500  # cache entries kept


def load_cache(path=None):
    path = path or CACHE
    try:
        d = json.loads(path.read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_cache(d, path=None):
    path = path or CACHE
    path.parent.mkdir(parents=True, exist_ok=True)
    keep = dict(list(d.items())[-KEEP:])
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(keep))
    os.replace(tmp, path)


def conflicts(staging, main, clean, cache):
    """[pr] in `staging` whose head does not merge cleanly onto main. clean(main, head) -> bool
    runs only on a cache miss; cache maps 'main:head' to the result."""
    out = []
    for p in staging:
        key = f"{main}:{p['head']}"
        if key not in cache:
            cache[key] = bool(clean(main, p['head']))
        if not cache[key]:
            out.append(p)
    return out


def _col(p):
    return {board.READY: 'Ready', board.HUMAN_REVIEW: 'Human Review'}.get(p.get('col'), board.shown(board.STAGING))


def relay_text(n, branch, head, main):
    return (f"Coordinator: main moved to {main[:8]}, and PR #{n} head {branch} {head[:8]} now CONFLICTS with main. "
            f"The card is In Progress. On branch {branch} run git fetch origin, then git merge origin/main "
            f"(a merge commit; NO rebase, NO force-push). Resolve the conflicts, run only the directly relevant "
            f"tests through ~/bin/test-slot, and push {branch}. Do not post on GitHub. Reply with the new head "
            f"SHA and the tests you ran.\n")


def write_relay(n, text, now=None):
    stamp = time.strftime('%H%M', time.localtime(now))
    path = RELAY_DIR / f"relay-{n}-mergemain-{stamp}.md"
    path.write_text(text)
    return path


def find_pane(pr, list_panes=None):
    """The tmux pane id of the PR's Claude, or None. pr needs number and branch."""
    from . import tick
    if list_panes is None:
        r = subprocess.run(['tmux', 'list-panes', '-a', '-F',
                            '#{pane_id}\t#{window_name}\t#{pane_current_command}\t#{pane_current_path}'],
                           capture_output=True, text=True, timeout=30)
        rows = r.stdout.splitlines() if r.returncode == 0 else []
    else:
        rows = list_panes()
    for row in rows:
        pid, window, cmd, path = (row.split('\t') + ['', '', '', ''])[:4]
        if tick.window_matches_pr(window, path, pr) and tick.is_claude(pid, cmd):
            return pid
    return None


def clear_pane_input(pane, tui=None):
    """Clear the input box of pane's Claude (slots.clear_claude_input, without a Host): the TUI
    clear first (tangentswarm #828: it also clears a long relay whose box top is above the
    screen), else Ctrl-E, Ctrl-U."""
    from . import tmux
    try:
        if tui is None:
            from .agents import ClaudeTui
            tui = ClaudeTui(pane)
        if tui.clear_leftover():
            return
    except Exception:
        pass
    tmux.send_keys(pane, 'C-e', enter=False)
    tmux.send_keys(pane, 'C-u', enter=False)


def deliver(pr, text, find=find_pane, tell=None, clear=None):
    """Send the relay if the PR's Claude has an empty prompt. Returns 'sent' or 'held: why'.
    tangentswarm #168: a prompt that is not empty is cleared once and the relay tried again;
    refused again, the worker is marked stuck and swarmbot told once (slots.clear_and_retry).
    clear(pane): the clear (tests; with an injected tell and no clear, nothing is cleared)."""
    if tell is None:
        from .agents import tell_agent as tell
        clear = clear or clear_pane_input
    pane = find(pr)
    if pane is None:
        return 'held: no live Claude pane'
    from . import eventdb, slots
    try:
        why = slots.clear_and_retry(pr.get('number'), pane, pane, slots.tell_attempt(tell, pane, text.strip()),
                                    lambda: (clear or (lambda p: None))(pane), out=lambda s: None)
    except Exception as e:  # AgentNotReady and tmux errors: keep the file for the retry
        why = str(e)
    if why:
        eventdb.log_event('tell', source='relay', action='held', pr=pr.get('number'), actor=pane, error=str(why)[:300])
        return f'held: {why}'
    eventdb.log_event('tell', source='relay', action='sent', pr=pr.get('number'), actor=pane,
                      notes=[text.strip()[:600]])  # tangentswarm #32
    return 'sent'


def recheck(staging, main, clean, move, say, details=None, dry=False, cache_path=None,
            send=deliver, now=None, give=None, repo=None):
    """Relay a merge-main to each Staging PR that conflicts with the new main, and move it to
    In Progress. give(pr, text, relay path) -> (ok, note) is the revive-capable handoff
    (Flow.hand_off): its Claude gets the relay now, or the relay waits for a Claude, and the
    card moves in both cases (tangentswarm #101: drop parking). Without give, send() to a
    live pane only; when that fails, the card stays in Staging (NEEDS_WORKER) and nothing is
    held. Returns the PR numbers that conflict. repo (owner/name): the move's reason is
    recorded first (movewhy, tangentswarm #157), so the reject relay of a Human Review card
    carries it."""
    cache = load_cache(cache_path)
    bad = conflicts(staging, main, clean, cache)
    save_cache(cache, cache_path)
    for p in bad:
        n = p['number']
        branch = ((details or {}).get(n) or {}).get('headRefName') or p.get('branch') or f'PR #{n} branch'
        if dry:
            say(f"would move #{n} {_col(p)} -> In Progress: head {p['head'][:8]} conflicts with main {main[:8]}")
            continue
        text = relay_text(n, branch, p['head'], main)
        path = write_relay(n, text, now)
        if give:
            ok, how = give(dict(p, branch=branch), text, path)
        else:
            how = send(dict(number=n, branch=branch), text)
            ok = how == 'sent'
        if not ok:
            say(f"NEEDS_WORKER #{n}: conflicts with main {main[:8]}; no live Claude took the merge-main relay "
                f"{path.name} ({how}); the card stays in {_col(p)}")
            continue
        if repo:
            from . import movewhy
            movewhy.note(repo, n, p['head'], f"the swarm moved it {_col(p)} -> In Progress: head {p['head'][:8]} "
                                             f"conflicts with main {main[:8]}; merge origin/main into {branch} "
                                             f"(a merge commit, no rebase) and push")
        try:
            move(p['item'], board.IN_PROGRESS, n)
        except Exception:
            if repo:
                movewhy.forget(repo, n, p['head'])
            raise
        say(f"moved #{n} {_col(p)} -> In Progress: conflicts with main {main[:8]}; merge-main relay {path.name} {how}")
    if staging and not bad:
        say(f"main {main[:8]}: every PR on staging still merges cleanly ({len(staging)})")
    return [p['number'] for p in bad]
