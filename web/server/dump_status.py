#!/usr/bin/env python3
"""Read-only JSON snapshot of the swarm tmux windows, for the /status/ page.

It uses the same reader as `swarm-tmux-status` (tangentswarm.tmux_status.read_windows,
tangentswarm #49): tmux list-panes and capture-pane -p, /proc, the Claude session records
in the Claude session records and the worktrees' git files. It never sends keys and makes no
GitHub calls.

Without arguments it prints one snapshot and exits. The status server runs it with --serve
(tangentswarm #966): one process that prints one snapshot for each line on stdin, and does
nothing between two lines. It ends when stdin closes. It keeps the screens of the panes that did
not change (tmux_status.ScreenCache), and one tmux list-panes call reads all pane metadata.
When the code or the config file changed, it starts itself again (exec, the same pid), because
a deploy restarts the server only for a new Node bundle.

Without --serve, one extra fixed read-only tmux call adds the last-activity time of each window:
    tmux list-panes -s -t <session> -F '#{window_index}<TAB>#{window_activity}'

Output: one JSON object (one line) on stdout for each snapshot.
"""
import json
import os
import re
import subprocess
import sys
import time

STARTED = time.time()   # before the imports: a source file that is newer may not be the one in use

import webconfig  # noqa: E402  (puts the tangentswarm checkout on sys.path)
from tangentswarm import fullci, launchstatus, livestate, localcfg, mergequeue, slots, tmux_status  # noqa: E402

SESSION_RE = re.compile(r'^[A-Za-z0-9_.-]+$')
PARKED_DIR = os.environ.get('STATUS_PARKED_DIR') or webconfig.parked_dir() or ''
PARKED_KEY_RE = re.compile(r'^[A-Za-z0-9_.-]{1,200}$')
UUID_RE = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
PARKED_MAX = 500
CLAUDE_CLASSES = ('working', 'idle')
START_SLACK = 2.0   # s: Python read this file, and the file system clock ticked, before STARTED


def window_activity(session):
    """{window_index: unix seconds of the window's last activity} (fixed tmux read)."""
    try:
        r = subprocess.run(
            ['tmux', 'list-panes', '-s', '-t', session, '-F', '#{window_index}\t#{window_activity}'],
            capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return {}
    out = {}
    for line in (r.stdout or '').splitlines():
        idx, _, act = line.partition('\t')
        if idx.isdigit() and act.strip().isdigit():
            out[int(idx)] = int(act)
    return out


def claude_records(windows):
    """{window index: Claude session record} for the windows whose pane tree has a Claude."""
    try:
        table = livestate.procs()
        sess = livestate.sessions()
    except Exception:
        return {}
    out = {}
    for w in windows:
        try:
            c = next((p for p in livestate.tree(table, w.pid) if livestate.is_claude(table[p])), None)
        except Exception:
            c = None
        if c and c in sess:
            out[w.index] = sess[c]
    return out


def parked_sessions():
    """The parked (shut-down) workers: one row per <key>.meta in PARKED_DIR (read-only)."""
    if not PARKED_DIR:
        return []
    try:
        names = sorted(n for n in os.listdir(PARKED_DIR) if n.endswith('.meta'))
    except OSError:
        return []
    rows = []
    for n in names[-PARKED_MAX:]:
        key = n[:-len('.meta')]
        if not PARKED_KEY_RE.match(key):
            continue
        meta = {}
        try:
            with open(os.path.join(PARKED_DIR, n), encoding='utf-8', errors='replace') as f:
                for line in f.read(8192).splitlines():
                    k, sep, v = line.partition('=')
                    if sep:
                        meta[k.strip()] = v.strip()
        except OSError:
            continue
        worktree = meta.get('worktree', '')
        try:
            repo, branch = livestate.git_of(worktree) if worktree else (None, None)
        except Exception:
            repo, branch = None, None
        session = meta.get('session', '')
        parked_at = None
        try:
            from datetime import datetime
            parked_at = int(datetime.fromisoformat(meta.get('parked', '')).timestamp())
        except ValueError:
            pass
        cwd, sid = transcript_of(worktree, session if UUID_RE.match(session) else '')
        rows.append({
            'key': key,
            'name': meta.get('window', ''),
            'pane': meta.get('pane', ''),
            'worktree': worktree,
            'session': session if UUID_RE.match(session) else '',
            'parked': meta.get('parked', ''),
            'parked_at': parked_at,
            'repo': repo or '',
            'branch': branch or '',
            'has_screen': os.path.isfile(os.path.join(PARKED_DIR, key + '.ansi')),
            'transcript_cwd': cwd,               # #896: see transcript_of
            'transcript_session': sid,
        })
    rows.sort(key=lambda r: (r['parked_at'] or 0, r['key']), reverse=True)
    return rows


def projects_dir():
    """The directory of the Claude transcripts: [web] claude_projects (webconfig.settings)."""
    return webconfig.path('claude_projects', '~/.claude/projects') or ''


def found_session(path, projects=None):
    """The newest Claude session of the worktree of path, from its transcripts, or ''
    (tangentswarm #592). `claude --resume <id>` works in a worktree where Claude ran, also
    when the swarm recorded no session: <projects>/<worktree, each non-alphanumeric character
    as "-">/<session id>.jsonl. Read-only. Never raises."""
    projects = projects_dir() if projects is None else projects
    if not path or not projects:
        return ''
    try:
        from tangentswarm import sanity
        root = sanity.worktree_root(str(path)) or str(path)
    except Exception:
        root = str(path)
    d = os.path.join(str(projects), re.sub(r'[^A-Za-z0-9]', '-', root))
    best, best_at = '', None
    try:
        names = os.listdir(d)
    except OSError:
        return ''
    for n in names:
        sid = n[:-len('.jsonl')]
        if not n.endswith('.jsonl') or not UUID_RE.match(sid):
            continue
        try:
            at = os.stat(os.path.join(d, n)).st_mtime
        except OSError:
            continue
        if best_at is None or at > best_at:
            best, best_at = sid, at
    return best


def start_capacity(host=None):
    """How many more workers the swarm can start now, for the header of the Windows tab
    (tangentswarm #553): {free, why}. It is the capacity line of the Agents screen of
    `swarm-events` (livestate.capacity). free is None when the host state cannot be read.
    claudes and max_claudes (tangentswarm #663) are the counted Claudes and their cap, and
    working (tangentswarm #745) is how many of the counted Claudes are busy, for the
    "<N> of <M> workers open (<K> working)" line of the Table view; each is None when it is
    not known. working is None also when it is more than claudes, so the line never lies."""
    try:
        h = livestate.host() if host is None else host
        free, why = livestate.capacity(h)
    except Exception as e:  # the windows must still show
        return {'free': None, 'why': f'{type(e).__name__}: {e}'[:200], 'claudes': None, 'max_claudes': None,
                'working': None}
    claudes, working = count_or_none(h.get('claudes')), count_or_none(h.get('claudes_working'))
    if claudes is None or (working is not None and working > claudes):
        working = None
    return {'free': int(free), 'why': why or '', 'claudes': claudes,
            'max_claudes': count_or_none(h.get('max_claudes')), 'working': working}


def count_or_none(v):
    """v as an int when it is a whole count of 0 or more, else None."""
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None


def ms_to_s(v):
    try:
        return int(float(v) / 1000)
    except (TypeError, ValueError):
        return None


def merge_queue(rows):
    """tangentswarm #779: the status of the local Merge Queue / Merging runner for the header
    indicator (mergequeue.status), and the pane of its tmux window for the live modal: '' when
    the window is not there (the modal says so). Read-only. Never raises."""
    st = mergequeue.status()
    pane = next((r['pane'] for r in rows if r['name'] == mergequeue.WINDOW and r['pane']), '') if mergequeue.WINDOW else ''
    return dict(st, window=mergequeue.WINDOW, pane=pane)


def ci_run(run, repo):
    """A fullci result with the label of its button (tangentswarm #1071), or None."""
    return run and dict(run, label=webconfig.ci_badge_labels()[repo.lower()])


def transcript_of(path, session='', cwd=''):
    """(directory, session id) of the Claude transcript that the status page can show for a
    worker, or ('', '') when there is none (tangentswarm #896). session is the recorded one (the
    running Claude, or the parked row) and cwd is where that Claude started; the recorded session
    wins while its file exists. Without it, the newest transcript of the worktree of path is used
    (found_session). The transcript is in the project directory of the returned directory.
    Read-only. Never raises."""
    projects = projects_dir()
    if not projects:
        return '', ''
    dirs = [str(d) for d in (cwd, path) if d]
    root = ''
    # A deleted worktree has no root of its own: the walk up could find another checkout.
    if path and os.path.isdir(str(path)):
        try:
            from tangentswarm import sanity
            root = sanity.worktree_root(str(path)) or ''
        except Exception:
            root = ''
        dirs += [root] if root else []
    if UUID_RE.match(session or ''):
        for d in dirs:
            if os.path.isfile(os.path.join(projects, re.sub(r'[^A-Za-z0-9]', '-', d), session + '.jsonl')):
                return d, session
    if path and os.path.isdir(str(path)):
        sid = found_session(path, projects)
        if sid:
            return root or str(path), sid
    return '', ''


def is_interactive(name, cls, found, utility):
    """Whether a window is an interactive session (tangentswarm #895): Michal works there with a
    Claude, and the swarm did not start it. Its name is not that of a swarm worker
    (code-nnn-branch, slots.WORKER_WINDOW, or a ticket name), it is no utility window, and a
    Claude runs in it now or ran in its worktree (found: its found_session)."""
    if name in utility or slots.WORKER_WINDOW.match(name) or tmux_status.ticket(name):
        return False
    return cls in tmux_status.CLAUDE_CLASSES or bool(found)


def snapshot(session, screens=None):
    """The snapshot of the session. screens: the tmux_status.ScreenCache of a long-running reader."""
    now = time.time()
    utility = webconfig.utility_windows()
    if screens is None:
        windows = tmux_status.read_windows(session)
        activity = window_activity(session)
    else:   # one tmux call gives the activity too
        windows = tmux_status.read_windows(session, screens)
        activity = {w.index: w.active_at for w in windows}
    records = claude_records(windows)
    rows = []
    for w in sorted(windows, key=lambda w: w.index):
        branch = w.branch
        if not branch and w.path:
            try:
                branch = tmux_status.git_of(w.path)[1]
            except Exception:
                branch = ''
        rec = records.get(w.index) or {}
        try:
            repo = livestate.git_of(w.path)[0] if w.path else None
        except Exception:
            repo = None
        cwd, sid = transcript_of(w.path, rec.get('sessionId') or '', rec.get('cwd') or '')
        # tangentswarm #592: no Claude runs here, but the worktree has a transcript: resumable
        found = '' if w.cls in tmux_status.CLAUDE_CLASSES else found_session(w.path)
        rows.append({
            'index': w.index,
            'name': w.name,
            'ticket': w.ticket,
            'state': w.cls,                      # working | idle | shell | program
            'command': w.command,
            'branch': branch or '',
            'worktree': w.path or '',
            'last_activity': w.activity or '',  # last transcript/output line, from the tool
            'last_activity_at': activity.get(w.index),   # tmux window_activity (unix s)
            'claude_status': rec.get('status') or '',    # busy | idle | waiting (Claude's own record)
            'claude_status_at': ms_to_s(rec.get('statusUpdatedAt')),
            'waiting_for': rec.get('waitingFor') or '',
            'idle_s': w.idle_s,
            'pr': w.pr,
            'draft': bool(w.draft),
            'card': w.card or '',
            'panes': w.panes,
            'pane': w.pane or '',                # tmux pane id (%NNN) the row reports on
            'repo': repo or '',                  # origin owner/name of the worktree
            'found_session': found,
            'interactive': is_interactive(w.name, w.cls, found, utility),   # #895: user-driven
            'started_at': ms_to_s(rec.get('startedAt')),   # the start of the running Claude (#919)
            'transcript_cwd': cwd,               # #896: the transcript of the popup, see transcript_of
            'transcript_session': sid,
        })
    counts = {c: sum(1 for r in rows if r['state'] == c) for c in tmux_status.CLASSES}
    return {
        'ok': True,
        'generated_at': int(now),
        'session': session,
        'source': 'tangentswarm.tmux_status.read_windows (swarm-tmux-status)',
        'counts': counts,
        'claude_windows': sum(counts.get(c, 0) for c in CLAUDE_CLASSES),
        'capacity': start_capacity(),
        'windows': rows,
        'parked': parked_sessions(),
        'merge_queue': merge_queue(rows),
        'launcher': launchstatus.status(),   # #904: the start headroom and the held launches
        'full_ci': ci_run(fullci.status(), localcfg.MAIN_REPO),   # #918: the last hourly full CI run of main
        'swarm_ci': ci_run(fullci.own(), localcfg.SWARM_REPO),    # #1026: the same for tangentswarm itself
    }


def answer(session, screens=None):
    """(exit code, JSON text) of one snapshot. An error is an answer too."""
    if not SESSION_RE.match(session):
        return 2, json.dumps({'ok': False, 'error': 'bad SWARM_TMUX_SESSION'})
    try:
        return 0, json.dumps(snapshot(session, screens))
    except Exception as e:  # e.g. tmux.TmuxError: no such session
        return 1, json.dumps({'ok': False, 'error': f'{type(e).__name__}: {e}', 'session': session})


class Sources:
    """The files that this process loaded once: the Python files of the tangentswarm checkout and
    the config file (many module constants come from it). changed() is True when one of them is
    not the file that was loaded."""

    def __init__(self, started=STARTED, files=None):
        self.started, self.files = started, files or self.loaded
        self.stamps = {}
        self.changed()

    @staticmethod
    def loaded():
        from tangentswarm import config
        roots = tuple(os.path.join(os.path.realpath(d), '') for d in (webconfig.SRC, webconfig.REPO))
        found = {os.path.realpath(f) for f in (getattr(m, '__file__', None) for m in list(sys.modules.values())) if f}
        return {f for f in found if f.startswith(roots)} | {str(config.path())}

    @staticmethod
    def stamp(path):
        try:
            st = os.stat(path)
        except OSError:
            return None
        return st.st_mtime_ns, st.st_size, st.st_ino

    def changed(self):
        """A file seen for the first time counts as changed when it was written after the start:
        the import may have read the file before that write."""
        out = False
        for path in self.files():
            stamp = self.stamp(path)
            if path not in self.stamps:
                self.stamps[path] = stamp
                if stamp and self.started - START_SLACK <= stamp[0] / 1e9 <= time.time():
                    self.stamps[path] = 'newer than the start'
            out = out or stamp != self.stamps[path]
        return out


def restart():
    """Replace this process with a new one of the same command. It answers the request that is
    already read (--answer). stdin and stdout stay open."""
    os.execv(sys.executable, [sys.executable, os.path.abspath(__file__), '--serve', '--answer'])


def serve(session, requests, out, pending=False, sources=None, restart=restart):
    """One snapshot line on out for each line of requests, until requests ends. pending: a request
    was read before the restart."""
    screens = tmux_status.ScreenCache()
    sources = sources or Sources()
    while pending or requests.readline():
        if not pending and sources.changed():
            return restart()
        pending = False
        try:
            out.write(answer(session, screens)[1] + '\n')
            out.flush()
        except BrokenPipeError:   # the server is gone
            return 0
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    session = os.environ.get('SWARM_TMUX_SESSION', tmux_status.SESSION)
    if '--serve' in argv:
        out, sys.stdout = sys.stdout, sys.stderr   # a stray print must not break the line protocol
        return serve(session, sys.stdin, out, pending='--answer' in argv)
    code, text = answer(session)
    sys.stdout.write(text)
    return code


if __name__ == '__main__':
    sys.exit(main())
