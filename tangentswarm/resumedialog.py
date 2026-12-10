"""Claude's resume dialog (tangentswarm #476).

A resumed Claude (swarm-resume, parking.wake) can stop on this dialog before its prompt:

    This session is 22h 7m old and 362.4k tokens.
    Resuming the full session uses a lot of your usage limits. Resuming from a summary uses less.
      1. Resume from summary (instant, recommended)
      2. Resume full session as-is
      3. Don't ask again
    Enter to confirm · Esc to cancel

On 2026-12-09 two platform workers sat on it for hours: every relay failed with AgentNotReady,
and the pane watcher filed it as a generic "numbered choice menu".

The rules:

  1. The dialog is a blocking screen (agents.BLOCKING_SCREENS 'resume_dialog').
  2. Whoever finds it answers it: swarm-resume and parking.wake while they wait for the
     prompt (swarm_parking.wait_ready), the relay (agents.tell_agent) before it types, and
     the pane watcher (panewatch, class 'resume') on its next pass.
  3. The choice: 'Resume full session as-is' (2), so the worker keeps its own context, unless
     the session has more than FULL_MAX_TOKENS tokens: then 'Resume from summary' (1). A
     session whose size is not on the screen is resumed in full.
  4. The screen is read again right before each key. A digit may only move the cursor, so
     Enter follows only when the cursor is on the chosen line and the dialog is still up.
  5. Each answer is logged (eventdb event 'resume-dialog'): the pane, the choice and why.

The dialog does not show when the global Claude config (~/.claude.json) has
"resumeReturnDismissed": true; '3. Don't ask again' sets it. That file belongs to the user
and every Claude of this user writes it, so the swarm does not change it.
"""
import os
import re
import time

FULL_MAX_TOKENS = int(os.environ.get('SWARM_RESUME_FULL_MAX_TOKENS', '500000'))
SUMMARY = 'Resume from summary'
FULL = 'Resume full session as-is'
PHRASES = (SUMMARY, FULL)
OPTION_RE = re.compile(r'^\s*(?P<sel>❯|>|›)?\s*(?P<n>\d)\.\s+(?P<label>' + re.escape(SUMMARY) + '|'
                       + re.escape(FULL) + r')')
TOKENS_RE = re.compile(r'old and\s+(?P<n>\d[\d,]*(?:\.\d+)?)\s*(?P<unit>[kKmM]?)\s+tokens')
KEY_WAIT = 1.0  # s after a key before the screen is read again


def _plain(screen):
    from . import agents
    return agents.strip_ansi(screen or '')


def on_dialog(screen):
    """True when screen (plain or with escapes) is Claude's live resume dialog."""
    from . import agents
    b = agents.blocking_screen(_plain(screen), 'claude')
    return bool(b) and b['kind'] == 'resume_dialog'


def tokens(screen):
    """The session size the dialog names ('362.4k tokens' -> 362400), or None."""
    m = None
    for m in TOKENS_RE.finditer(_plain(screen)):
        pass
    if not m:
        return None
    n = float(m.group('n').replace(',', ''))
    return int(n * {'k': 1000, 'm': 1000000}.get(m.group('unit').lower(), 1))


def choose(screen, full_max=None):
    """(label, why): the option to pick on this dialog (rule 3)."""
    full_max = FULL_MAX_TOKENS if full_max is None else full_max
    n = tokens(screen)
    if n is None:
        return FULL, "the session size is not on the screen: the worker keeps its own context"
    if n > full_max:
        return SUMMARY, f"the session has {n} tokens, over {full_max}"
    return FULL, f"the session has {n} tokens, at most {full_max}: the worker keeps its own context"


def option(screen, label):
    """(digit, selected) of the line of label on the dialog, or None."""
    for line in reversed(_plain(screen).split('\n')):
        m = OPTION_RE.match(line)
        if m and m.group('label') == label:
            return m.group('n'), bool(m.group('sel'))
    return None


def answer(read, send, sleep=time.sleep, full_max=None):
    """Answer the resume dialog. read() -> the pane's screen now; send(key) sends one tmux key.
    Returns None when the screen is not the dialog, else {'answered', 'choice', 'why', 'keys',
    'tokens'}: answered is True only when the dialog is gone after the keys."""
    screen = read()
    if not on_dialog(screen):
        return None
    label, why = choose(screen, full_max)
    out = dict(answered=False, choice=label, why=why, keys=[], tokens=tokens(screen))
    o = option(screen, label)
    if not o:
        out['why'] = f"no '{label}' line on the dialog"
        return out
    key = 'Enter' if o[1] else o[0]
    send(key)
    out['keys'].append(key)
    sleep(KEY_WAIT)
    screen = read()
    if key != 'Enter' and on_dialog(screen):  # the digit only moved the cursor: confirm it
        o = option(screen, label)
        if o and o[1]:
            send('Enter')
            out['keys'].append('Enter')
            sleep(KEY_WAIT)
            screen = read()
    out['answered'] = not on_dialog(screen)
    return out


def note(res):
    """One line about an answer() result."""
    if res is None:
        return "not on Claude's resume dialog"
    did = 'answered' if res['answered'] else 'tried to answer'
    keys = ' '.join(res['keys']) or 'no key'
    return f"{did} Claude's resume dialog: '{res['choice']}' ({res['why']}; keys: {keys})"


def log(res, pane, source, pr=None, repo=None):
    """Record the answer (rule 5). Never raises."""
    if res is None:
        return
    from . import eventdb
    eventdb.log_event('resume-dialog', source=source, action='answered' if res['answered'] else 'not-answered',
                      pr=pr, actor=pane, repo=repo, notes=[note(res)],
                      detail={'choice': res['choice'], 'tokens': res['tokens'], 'keys': res['keys']})


def answer_pane(pane, source, capture=None, sendkey=None, sleep=time.sleep, pr=None, repo=None):
    """answer() on a tmux pane, logged. Returns the result (None: not on the dialog)."""
    from . import tmux
    capture = capture or (lambda: tmux.capture_pane(pane, escapes=True))
    sendkey = sendkey or (lambda k: tmux.run_checked([tmux.TMUX, 'send-keys', '-t', pane, k]))
    res = answer(capture, sendkey, sleep)
    log(res, pane, source, pr=pr, repo=repo)
    return res
