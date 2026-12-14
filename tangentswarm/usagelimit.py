"""Claude's usage-limit screen (tangentswarm #611).

When a worker's usage limit runs out, Claude shows for example:

  Usage limit reached - set to continue automatically at 6pm
  Continuing automatically at 6pm - esc to cancel - /usage-credits to continue now

It is not a menu: Claude continues by itself when the limit resets. Its "esc to cancel"
footer matched tick.MENU_RE, so the pane watcher filed a "menu" incident for each worker
(methodology #387 to #393). The pane watcher, tick and the status page class such a screen
as 'limit' with this module: no incident and no keys before the reset time on the screen.

Pure: no tmux, no GitHub.
"""
import datetime as dt
import re

# Only the bottom of the screen counts: the limit lines sit at the bottom, and the same
# words higher up are transcript text (a worker that works on this very ticket).
DEPTH = 15
LIMIT_RE = re.compile(r"^\W{0,4}(?:(?:claude\s+)?usage limit reached|"
                      r"you(?:'|’)ve hit your\b[^\n]{0,40}?\blimit\b|"
                      r"\d+-hour limit reached)", re.I)
_TIME = (r"(?:(?P<mon>[A-Z][a-z]{2})[a-z]*\.?\s+(?P<day>\d{1,2})(?:st|nd|rd|th)?,?\s+(?:at\s+)?)?"
         r"(?P<h>\d{1,2})(?::(?P<m>\d{2}))?\s*(?P<ap>am|pm)\b"
         r"(?:\s*\((?P<tz>[A-Za-z_]+(?:/[A-Za-z0-9_+-]+)+|UTC)\))?")
RESET_RE = re.compile(r"(?:\bresets?|\breset at|\bautomatically at|\bavailable at)\s+(?:at\s+)?(?:on\s+)?" + _TIME,
                      re.I)
# Newer content: a line after the limit line that shows Claude went on, so the limit line
# is old transcript text (Codex on PR #614): a transcript entry ('●'), an echoed user prompt,
# or a menu (a numbered choice, "Do you want to ...", "Enter to confirm"). The input box line
# ('❯ ' plus typed text), the bars and the footer ("Continuing automatically ... esc to
# cancel") are not newer content: they belong to the live limit screen.
NEWER_RE = re.compile(r'^(?:●|>\s*\S|[❯>›]?\s*\d+\.\s)|^do you want to\b|enter to confirm', re.I)
MONTHS = {m: i for i, m in enumerate(('jan', 'feb', 'mar', 'apr', 'may', 'jun',
                                      'jul', 'aug', 'sep', 'oct', 'nov', 'dec'), 1)}


def _bottom(screen):
    return [l.strip() for l in (screen or '').rstrip('\n').split('\n') if l.strip()][-DEPTH:]


def on_screen(screen):
    """{'line', 'reset', 'parts'} when the bottom of the screen is Claude's live usage-limit
    screen, else None. The newest limit line counts only when nothing newer follows it
    (NEWER_RE): a limit line followed by a message or a menu is old transcript text. reset
    is the reset time as the screen gives it ('6pm', '' if none); parts is the parsed time
    (a dict) or None."""
    lines = _bottom(screen)
    at = next((i for i in range(len(lines) - 1, -1, -1) if LIMIT_RE.search(lines[i])), None)
    if at is None or any(NEWER_RE.search(l) for l in lines[at + 1:]):
        return None  # no limit line, or Claude went on after it: old transcript text
    hit = lines[at]
    m = None
    for l in lines[at:]:
        m = RESET_RE.search(l)
        if m:
            break
    if not m:
        return {'line': hit[:200], 'reset': '', 'parts': None}
    start = m.start('mon') if m.group('mon') else m.start('h')
    return {'line': hit[:200], 'reset': m.string[start:m.end()][:60], 'parts': m.groupdict()}


def _zone(name):
    if not name:
        return None
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo('UTC' if name.upper() == 'UTC' else name)
    except Exception:
        return None


def reset_at(info, anchor):
    """Unix time of the reset the screen names, or None when it names none. anchor is a
    time the screen was on (the watcher's first sight of it). A time with no date is the
    occurrence nearest the anchor (a session limit resets within hours, so the occurrence
    12 h either side is the one meant; a watcher restarted after the reset still sees the
    reset as past). A date with no year is in the year that puts it nearest the anchor."""
    p = (info or {}).get('parts')
    if not p:
        return None
    zone = _zone(p.get('tz'))
    base = dt.datetime.fromtimestamp(anchor, zone) if zone else dt.datetime.fromtimestamp(anchor)
    h = int(p['h']) % 12 + (12 if p['ap'].lower() == 'pm' else 0)
    mi = int(p['m'] or 0)
    if h > 23 or mi > 59:
        return None
    try:
        if p.get('mon'):
            mon = MONTHS.get(p['mon'][:3].lower())
            if not mon:
                return None
            cands = [base.replace(year=base.year + y, month=mon, day=int(p['day']), hour=h, minute=mi,
                                  second=0, microsecond=0) for y in (-1, 0, 1)]
        else:
            day = base.replace(hour=h, minute=mi, second=0, microsecond=0)
            cands = [day + dt.timedelta(days=d) for d in (-1, 0, 1)]
    except ValueError:
        return None
    return min((c.timestamp() for c in cands), key=lambda t: abs(t - anchor))
