"""swarm-slow-track: keep slow-track tickets in reserve (tangentswarm #218).

Michal 2026-12-05 3:44 PM ET: low-priority work (such as porting the Python backend to
JavaScript) waits in Backlog, so the swarm does not spend his tokens on it during the week.
The label is "slow-track", the opposite of "fast-track".

Rules:
  - The fill skips a Backlog issue labeled slow-track while slow-track pickup is off. It
    stays in Backlog as reserve.
  - Pickup turns on by itself in the last WINDOW hours before the token allowance resets
    (Michal 2026-12-05 3:45 PM ET). The reset is ONE config value, [slow_track] reset, such
    as "Fri 23:00 America/New_York" (the Grok plan's weekly reset): the window runs from
    Thursday 23:00 to Friday 23:00 ET.
  - A manual override turns pickup on ("burn them") or off at any time. "auto" goes back
    to the window.
  - While pickup is on, slow-track issues come after every other Backlog issue.
  - The label affects only the start of new work. A slow-track PR that is already in flight
    keeps its place (board.pick_key does not read the label).
  - The label is copied from an issue to its PR like every other human label (labels.py).

    swarm-slow-track              show whether pickup is on, and why
    swarm-slow-track on|off       the manual override
    swarm-slow-track auto         clear the override: the window decides again
"""
import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import config, paths

LABEL_RE = re.compile(r'^\s*slow[- _]?track\s*$', re.I)
DEFAULT_RESET = 'Fri 23:00 America/New_York'
DEFAULT_WINDOW_HOURS = 24
DAYS = ('mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun')
MODES = ('auto', 'on', 'off')
STATE = Path(os.environ.get('SWARM_SLOW_TRACK_STATE', str(paths.state_dir() / 'slow-track.json')))


def is_slow_track(labels):
    """True when one of the label names is slow-track."""
    return any(LABEL_RE.match(str(l or '')) for l in labels or ())


def parse_reset(text):
    """(weekday 0-6, hour, minute, ZoneInfo) from a value like "Fri 23:00 America/New_York"."""
    m = re.match(r'^\s*([A-Za-z]{3})[A-Za-z]*\s+(\d{1,2}):(\d{2})\s+(\S+)\s*$', str(text or ''))
    if not m or m.group(1).lower() not in DAYS or int(m.group(2)) > 23 or int(m.group(3)) > 59:
        raise ValueError(f"slow_track.reset {text!r}: want a value like {DEFAULT_RESET!r}")
    return DAYS.index(m.group(1).lower()), int(m.group(2)), int(m.group(3)), ZoneInfo(m.group(4))


def settings():
    """(reset text, window hours) from the config."""
    return (config.get('slow_track', 'reset', default=DEFAULT_RESET),
            float(config.get('slow_track', 'window_hours', default=DEFAULT_WINDOW_HOURS)))


def next_reset(now=None, reset=None):
    """The next reset after now (an aware datetime in the reset's time zone)."""
    day, hh, mm, tz = parse_reset(reset or settings()[0])
    at = datetime.fromtimestamp(time.time() if now is None else now, tz)
    cand = datetime(at.year, at.month, at.day, hh, mm, tzinfo=tz) + timedelta(days=(day - at.weekday()) % 7)
    if cand.timestamp() <= at.timestamp():
        d = cand.date() + timedelta(days=7)
        cand = datetime(d.year, d.month, d.day, hh, mm, tzinfo=tz)
    return cand


def in_window(now=None, reset=None, hours=None):
    """True in the last `hours` before the next reset."""
    now = time.time() if now is None else now
    hours = settings()[1] if hours is None else hours
    return next_reset(now, reset).timestamp() - now <= hours * 3600


def load(path=None):
    try:
        d = json.loads(Path(path or STATE).read_text())
    except (OSError, ValueError):
        return {'mode': 'auto'}
    return d if isinstance(d, dict) and d.get('mode') in MODES else {'mode': 'auto'}


def set_mode(mode, path=None, now=None):
    if mode not in MODES:
        raise ValueError(f"mode {mode!r}: want one of {', '.join(MODES)}")
    d = {'mode': mode, 'at': time.time() if now is None else now}
    paths.write_private_file(Path(path or STATE), json.dumps(d) + '\n')
    return d


def status(now=None, path=None, reset=None, hours=None):
    """(on, why): may the fill start slow-track issues now?"""
    mode = load(path)['mode']
    if mode == 'on':
        return True, 'manual override: on'
    if mode == 'off':
        return False, 'manual override: off'
    r, h = settings()
    reset, hours = reset or r, h if hours is None else hours
    nxt = next_reset(now, reset)
    when = nxt.strftime('%a %Y-%m-%d %H:%M %Z')
    if in_window(now, reset, hours):
        return True, f"auto: in the last {hours:g} h before the reset at {when}"
    return False, f"auto: off until {hours:g} h before the reset at {when}"


def enabled(now=None, path=None):
    """True when the fill may start slow-track issues now. A bad config value keeps them
    in reserve (it never stops the fill)."""
    try:
        return status(now, path)[0]
    except Exception:
        return False


def order(issues, key, on=None):
    """The Backlog picker's issues with the slow-track rule: without pickup, slow-track
    issues are left out; with it, they come after every other issue. Each group keeps
    the order of key (board.pick_key)."""
    on = enabled() if on is None else on
    keep = [i for i in issues if on or not is_slow_track(i.get('labels'))]
    return sorted(keep, key=lambda i: (is_slow_track(i.get('labels')), key(i)))


def main(argv=None):
    ap = argparse.ArgumentParser(prog='swarm-slow-track', description=__doc__.split('\n')[0])
    ap.add_argument('mode', nargs='?', choices=MODES, help='set the override (auto clears it)')
    a = ap.parse_args(argv)
    if a.mode:
        set_mode(a.mode)
    try:
        on, why = status()
    except ValueError as e:
        print(f"slow-track pickup: off ({e})")
        return 2
    print(f"slow-track pickup: {'on' if on else 'off'} ({why})")
    return 0


if __name__ == '__main__':
    sys.exit(main())
