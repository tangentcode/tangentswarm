"""GraphQL points and rate limits (Michal 2026-11-14 8:50 PM ET).

At about 8:50 PM ET the tangentcode-minbot App installation used its whole GraphQL quota
(5000 points an hour): cascade pass 2, flow-status and minbot card moves all failed on
"API rate limit exceeded". Every GraphQL read goes through hr-gate's gql(), which calls
call() here:

  points   each query also asks for rateLimit{cost remaining resetAt}. The cost is added
           to TALLY (this process) and one line goes to LOG (tab-separated: utc time,
           program, query shape, cost, remaining, resetAt). `python -m tangentswarm.gqlmeter`
           sums the log per program and per query shape.
  limit    a rate-limit error raises RateLimited with the reset time: from the answer when
           the last query showed remaining 0, else from `gh api rate_limit` (a REST read,
           free of GraphQL points). There is no retry and no fallback to another token.
  pause    tangentswarm #551: that error also starts one pause for every swarm process
           (ghpause). Until the reset, call() makes no GitHub call and raises at once.
  who      tangentswarm #903: the last field of a log line is the credential that paid: 'minbot'
           (the ghshim sends the read to the App) or 'user' (the gh login of this user). A line
           with no such field is older and counts as minbot. Every swarm `gh` call that spends
           the user's GraphQL points is logged too (prepare() and meter(), used by proc.sh,
           tick.sh and run()). No GitHub call is added: a query also asks for its rateLimit.
           GitHub gives no cost for a mutation, for `gh pr`, `gh issue` and `gh project`, or for
           a query with --jq: those lines have an empty cost and "(cost unknown)" in the name.
  counters tangentswarm #903: GitHub can keep more than one GraphQL counter for one credential,
           each with its own resetAt, and `gh api rate_limit` shows only one. counters() reads
           each of them from the answers in the log. A counter at 0 counts as used up until
           its own reset, also when `gh api rate_limit` shows points (reset_time, graphql_left).

    python -m tangentswarm.gqlmeter [--since MINUTES] [--until MINUTES] [--passes] [--merge]
                                       points per program (or per cascade pass) and query shape
                                       (--merge: one line for the same query on different PRs;
                                       --until: the window ends that many minutes back)
                                       (--who user or --who minbot: one credential only)
    python -m tangentswarm.gqlmeter --budget [POINTS]   the minbot points an hour of the window
                                       (tangentswarm #568). Exit 1 when the rate is over
                                       POINTS (default BUDGET: 1500, the steady-state target).
"""
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

PASS_ENV = 'SWARM_GQL_PASS'  # a cascade pass id; child processes (hr-gate) inherit it
LOG = Path(os.environ.get('SWARM_GQL_LOG', str(Path.home() / '.local' / 'state' / 'swarm-flow' / 'gql.log')))
# tangentswarm #333: gh's 'unknown owner type' is a hidden rate limit on the owner lookup
RATE_RE = re.compile(r'(?:API )?rate limit (?:already )?exceeded|secondary rate limit|unknown owner type', re.I)
# tangentswarm #452: a secondary (burst) limit shows while `gh api rate_limit` still has points; it
# clears in about a minute, not at the hourly reset. Wait this long, then try again.
SECONDARY_WAIT = int(os.environ.get('SWARM_SECONDARY_WAIT', '120'))
# tangentswarm #568: the steady-state target, in points an hour, with 5 boards and 10 workers
BUDGET = int(os.environ.get('SWARM_GQL_BUDGET', '1500'))
MINBOT, USER = 'minbot', 'user'  # tangentswarm #903: the credential that pays for a call
UNKNOWN_COST = ' (cost unknown)'
TAIL = 3_000_000  # bytes of LOG that counters() reads: much more than the lines of one hour
USER_RE = re.compile(r'\bfor user ID \d+', re.I)  # GitHub names the gh login, not the App, in the error
# the gh commands that use GraphQL (gh api, run, workflow and label create use REST)
PORCELAIN = {'pr': {'list', 'view', 'status', 'checks', 'create', 'ready', 'comment', 'edit', 'merge', 'close',
                    'reopen', 'review'},
             'issue': {'list', 'view', 'status', 'create', 'comment', 'edit', 'close', 'reopen'},
             'repo': {'view', 'list'}, 'label': {'list'}}
_local = threading.local()  # .call: call() logs this query itself, so meter() does not
TALLY = {'calls': 0, 'points': 0, 'remaining': None, 'reset': None, 'by': {}}


class RateLimited(RuntimeError):
    """GraphQL (or REST) quota used up. reset: epoch seconds when it comes back, or None."""

    def __init__(self, msg, reset=None):
        super().__init__(msg)
        self.reset = reset

    def when(self):
        return when(self.reset)


def when(reset):
    if not reset:
        return 'an unknown time'
    try:
        from zoneinfo import ZoneInfo
        t = datetime.fromtimestamp(reset, ZoneInfo('America/New_York')).strftime('%H:%M:%S ET')
    except Exception:
        t = datetime.fromtimestamp(reset).strftime('%H:%M:%S')
    return f"{t} (in {max(0, int(reset - time.time()))}s)"


def is_rate_limit(text):
    return bool(RATE_RE.search(text or ''))


def limited(e):
    """True for RateLimited, or any error whose text is a GitHub rate-limit error (a minbot
    write, a tool's output). Sets e.reset (the reset epoch, or None) when it can."""
    if isinstance(e, RateLimited):
        return True
    if is_rate_limit(str(e)):
        try:
            e.reset = getattr(e, 'reset', None) or _reset_for(str(e))
        except AttributeError:
            pass
        return True
    return False


def inject(q):
    """q with rateLimit{cost remaining resetAt} as the first top-level field (not mutations)."""
    s = q.lstrip()
    if s.startswith('mutation') or 'rateLimit' in q:
        return q
    i = q.find('{')
    return q if i < 0 else q[:i + 1] + 'rateLimit{cost remaining resetAt} ' + q[i + 1:]


def shape(q):
    """A short name for a query: its top-level fields after the variables, for the log."""
    s = re.sub(r'\s+', ' ', q)
    s = re.sub(r'^\s*query\s*(\([^)]*\))?\s*', '', s)
    s = re.sub(r'\([^)]*\)', '', s)      # arguments
    s = re.sub(r'[^A-Za-z0-9{} ]', '', s)
    parts = re.findall(r'[A-Za-z0-9]+', s.split('nodes')[0] if 'nodes' in s else s)
    parts = [p for p in parts if p not in ('rateLimit', 'cost', 'remaining', 'resetAt', 'pageInfo',
                                          'hasNextPage', 'endCursor')]
    import hashlib
    return '.'.join(parts)[:40] + '#' + hashlib.sha1(q.encode()).hexdigest()[:5]


def _epoch(iso):
    try:
        return datetime.strptime(iso, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc).timestamp()
    except (TypeError, ValueError):
        return None


def credential(argv, env=None):
    """Who pays for a gh call: MINBOT when the ghshim is the gh on PATH and sends this call to the
    App, else USER (the gh login). The shim's own rule: only a read-only `gh api` goes to the
    App. (When minbot refuses the arguments, the shim falls back to the gh login; that is not
    visible here.)"""
    env = os.environ if env is None else env
    argv = [str(a) for a in argv]
    if os.path.basename(argv[0]) == 'minbot':
        return MINBOT
    gh = argv[0] if os.sep in argv[0] else shutil.which(argv[0], path=env.get('PATH')) or ''
    if os.path.basename(os.path.dirname(gh)) != 'ghshim' or env.get('GH_SHIM_OFF') == '1' or argv[1:2] != ['api']:
        return USER
    rest = ' '.join(argv[2:])
    write = re.search(r'(^|\s)(-X|--method)\s*(?!GET\b)', rest) or re.search(r'\bmutation\b', rest)
    return USER if write else MINBOT


def _query(argv):
    """(index, query) of the query argument of a `gh api graphql` call, or (None, None)."""
    if [os.path.basename(str(a)) for a in argv[:1]] != ['gh'] or [str(a) for a in argv[1:3]] != ['api', 'graphql']:
        return None, None
    for i, a in enumerate(argv):
        if str(a).startswith('query='):
            return i, str(a)[len('query='):]
    return None, None


def prepare(argv):
    """argv, where a `gh api graphql` query also asks for its rateLimit (tangentswarm #903), so
    meter() can log the cost with no more GitHub calls. Every other argv, a mutation, and a call
    whose output is not the plain JSON answer (--jq, --template) come back as they are."""
    argv = list(argv)
    i, q = _query(argv)
    if i is None or not re.match(r'\s*(query\b|\{)', q) \
            or any(str(a).split('=')[0] in ('--jq', '-q', '--template', '-t') for a in argv):
        return argv
    argv[i] = 'query=' + inject(q)
    return argv


def _limits(text):
    """The rateLimit of each JSON answer in text (gh api --paginate prints one per page)."""
    dec, i, out = json.JSONDecoder(), 0, []
    text = (text or '').strip()
    while i < len(text):
        d, i = dec.raw_decode(text, i)
        for page in d if isinstance(d, list) else [d]:  # a list: --slurp
            rl = ((page.get('data') or {}) if isinstance(page, dict) else {}).get('rateLimit')
            if isinstance(rl, dict):
                out.append(rl)
        while i < len(text) and text[i].isspace():
            i += 1
    return out


def meter(argv, r, env=None):
    """Log one finished gh call r (a CompletedProcess of argv) when it spent GraphQL points of the
    gh login (tangentswarm #903). Never raises: the meter must not break the call. A call that
    GitHub refused for the rate limit spent nothing and is not logged."""
    try:
        argv = [str(a) for a in argv]
        if getattr(_local, 'call', False) or not argv or os.path.basename(argv[0]) != 'gh':
            return
        i, q = _query(argv)
        porcelain = argv[1:2] == ['project'] or argv[2:3] and argv[2] in PORCELAIN.get(argv[1], ())
        if (i is None and not porcelain) or credential(argv, env) != USER:
            return
        if r.returncode and is_rate_limit(f"{r.stderr or ''}{r.stdout or ''}"):
            return
        if i is None:
            _write(' '.join(['gh', *argv[1:3]]) + UNKNOWN_COST, None, None, USER)
            return
        try:
            found = _limits(r.stdout)
        except ValueError:
            found = []
        for rl in found:
            _write(shape(q), int(rl.get('cost') or 0), rl, USER)
        if not found:
            _write(shape(q) + UNKNOWN_COST, None, None, USER)
    except Exception:
        pass


def run(argv, **kw):
    """subprocess.run for a gh call, metered (tangentswarm #903)."""
    argv = prepare(argv)
    r = subprocess.run(argv, **kw)
    meter(argv, r, kw.get('env'))
    return r


def _tail():
    """The last lines of LOG (TAIL bytes), or []."""
    try:
        with open(LOG, 'rb') as f:
            f.seek(max(0, os.path.getsize(LOG) - TAIL))
            return f.read().decode('utf-8', 'replace').splitlines()
    except OSError:
        return []


def line_who(f):
    """The credential of a split log line. A line from before #903 has none: minbot."""
    return (f[8].strip() if len(f) > 8 else '') or MINBOT


def counters(who=MINBOT, now=None, lines=None):
    """{reset epoch: points left} of each GraphQL counter of who that is not reset yet, from the
    answers in LOG (tangentswarm #903). Points only go down before the reset, so the lowest value
    is the newest one, also when two processes wrote their lines out of order."""
    t = time.time() if now is None else now
    out = {}
    for line in _tail() if lines is None else lines:
        f = line.split('\t')
        if len(f) < 6 or line_who(f) != who or not f[4].isdigit():
            continue
        reset = _epoch(f[5])
        if reset and reset > t:
            out[reset] = min(int(f[4]), out.get(reset, int(f[4])))
    return out


def used_up(who=MINBOT, now=None):
    """The latest reset (epoch s) of the counters of who with no points left, or None."""
    return max((r for r, left in counters(who, now).items() if left <= 0), default=None)


def _own():
    """The credential of this process's `gh api` reads."""
    return credential(['gh', 'api', 'graphql'])


def _reset_for(err):
    """reset_time() for a rate-limit error text: of the gh login when GitHub names a user."""
    return reset_time(who=USER) if USER_RE.search(err or '') and _own() != USER else reset_time()


def reset_time(run=subprocess.run, now=time.time, who=None):
    """Epoch seconds when GraphQL works again, from `gh api rate_limit` (REST; through the
    ghshim it reads the minbot installation's limits). None if unknown.

    tangentswarm #452: when the hourly quota still has points, the error was a secondary
    (burst) limit or GitHub's "unknown owner type": it clears in about a minute, so the answer
    is SECONDARY_WAIT s from now, not the hourly reset.

    tangentswarm #903: but when the log shows another counter of the same credential with no
    points, the answer is that counter's reset. who: USER asks for the gh login's quota, also
    where the ghshim is on PATH."""
    own = _own()
    who = who or own
    if who == own and TALLY['remaining'] == 0 and TALLY['reset']:
        return TALLY['reset']
    out = used_up(who, now())
    kw = {'env': dict(os.environ, GH_SHIM_OFF='1')} if who != own else {}
    try:
        r = run(['gh', 'api', 'rate_limit'], capture_output=True, text=True, timeout=30, **kw)
        res = json.loads(r.stdout)['resources']
        g = res.get('graphql') or {}
        if int(g.get('remaining') or 0) > 0:
            return out or now() + SECONDARY_WAIT
        return max(float(g['reset']), out or 0) if 'reset' in g else out
    except Exception:
        return out


def graphql_left(run=subprocess.run, now=time.time):
    """(points left, reset epoch) of the GraphQL quota now, from `gh api rate_limit` (REST; the
    call itself costs no quota), or (None, None) when it cannot be read. tangentswarm #520: the
    daemon asks this before it runs a promote that a rate limit skipped. It never reads TALLY:
    that is the past of this process.

    tangentswarm #903: `gh api rate_limit` shows one counter only. When the log shows another
    counter with no points that is not reset yet, the answer is (0, its reset): the next call
    can hit that counter."""
    out = used_up(_own(), now())
    try:
        r = run(['gh', 'api', 'rate_limit'], capture_output=True, text=True, timeout=30)
        g = json.loads(r.stdout)['resources']['graphql']
        left, reset = int(g['remaining']), (float(g['reset']) if g.get('reset') else None)
    except Exception:
        return (0, out) if out else (None, None)
    if out:
        return 0, max(out, reset or 0) if left <= 0 else out
    return left, reset


def retry_at(e=None, now=time.time):
    """Epoch seconds when work that failed on rate limit e may run again: e.reset when it is
    still ahead, else SECONDARY_WAIT s from now (the reset is unknown or past; a call that is
    still limited then waits again)."""
    t = now()
    reset = getattr(e, 'reset', None)
    if reset is None and e is not None:
        limited(e)
        reset = getattr(e, 'reset', None)
    return reset if reset and reset > t else t + SECONDARY_WAIT


def record(q, rl, prog=None, log=None, who=None):
    cost = int((rl or {}).get('cost') or 0)
    k = shape(q)
    TALLY['calls'] += 1
    TALLY['points'] += cost
    TALLY['remaining'] = (rl or {}).get('remaining', TALLY['remaining'])
    TALLY['reset'] = _epoch((rl or {}).get('resetAt')) or TALLY['reset']
    c = TALLY['by'].setdefault(k, [0, 0])
    c[0] += 1
    c[1] += cost
    if rl:
        _write(k, cost, rl, who or _own(), prog, log)
    else:  # tangentswarm #903: a mutation has no rateLimit in its answer
        _write(k + UNKNOWN_COST, None, None, who or _own(), prog, log)


def _write(k, cost, rl, who, prog=None, log=None):
    """Append one line to the log. cost None: not known. One write of one short line in append
    mode, so the lines of two processes do not mix."""
    try:
        path = log or LOG
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, 'a') as f:
            f.write('\t'.join([datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
                               prog or os.path.basename(sys.argv[0] or 'python'), k,
                               '' if cost is None else str(cost),
                               str((rl or {}).get('remaining', '')), str((rl or {}).get('resetAt', '')),
                               str(os.getpid()), os.environ.get(PASS_ENV, ''), who]) + '\n')
    except OSError:
        pass


def call(sh, q, variables):
    """Run one GraphQL query through sh (hr-gate's sh: gh api graphql). Returns data, with
    rateLimit taken out and counted. Raises RateLimited on a quota error.

    tangentswarm #551: a quota error with a reset time starts the shared pause (ghpause.note).
    During the pause no call is made: ghpause.Paused, a RateLimited with the reset time."""
    from . import ghpause
    ghpause.check()  # tangentswarm #551: no call during the pause after a rate limit
    args = ['gh', 'api', 'graphql', '-f', f'query={inject(q)}']
    for k, val in variables.items():
        args += ['-F', f'{k}=null' if val is None else f'{k}={val}']
    _local.call = True  # tangentswarm #903: record() below logs it, not the meter in sh
    try:
        r = sh(*args, check=False)
    finally:
        _local.call = False
    if r.returncode:
        err = (r.stderr or '') + (r.stdout or '')
        if is_rate_limit(err):
            reset = reset_time()
            ghpause.note(reset, err)  # one pause for every swarm process, one log line
            raise RateLimited(f"GraphQL rate limit: {err.strip()[:160]}; resets at {when(reset)}", reset)
        raise RuntimeError(f"gh api graphql...: {err.strip()[:200]}")
    data = json.loads(r.stdout)['data']
    rl = data.pop('rateLimit', None) if isinstance(data, dict) else None
    record(q, rl, who=credential(args))
    return data


def since_mark(mark):
    """(calls, points) since mark = dict(TALLY) taken earlier."""
    return TALLY['calls'] - mark['calls'], TALLY['points'] - mark['points']


def merged(k):
    """A shape with its hash and numbers taken out: the same query for two PRs (aliases p657,
    p811) is one line (tangentswarm #308: what spends the installation's budget)."""
    return re.sub(r'(?<![A-Za-z0-9])p\d+(?![A-Za-z0-9])', 'p', k.split('#')[0]) \
        + (UNKNOWN_COST if '#' in k and k.endswith(UNKNOWN_COST) else '')


def summary(lines, since=None, by_pass=False, merge=False, until=None, who=None):
    """{program (or pass id): {shape: [calls, points]}} from log lines newer than since (and,
    tangentswarm #551, not newer than until: one past hour). merge: shapes that differ only in
    numbers are one (merged()). who: only the lines of that credential (tangentswarm #903)."""
    out = {}
    for line in lines:
        f = line.split('\t')
        if len(f) < 4:
            continue
        t = _epoch(f[0])
        if since and (t or 0) < since:
            continue
        if until and (t or 0) > until:
            continue
        if who and line_who(f) != who:
            continue
        key = (f[7] if len(f) > 7 else '') if by_pass else f[1]
        if by_pass and not key:
            continue
        c = out.setdefault(key, {}).setdefault(merged(f[2]) if merge else f[2], [0, 0])
        c[0] += 1
        c[1] += int(f[3] or 0)
    return out


def rate(lines, since, now, who=MINBOT):
    """tangentswarm #568: (points, points an hour) of the log lines from the epoch time since
    up to now. The rate is the points of that window for one hour. A window of no length
    has rate 0. Only the lines of the credential who count (tangentswarm #903)."""
    points = 0
    for line in lines:
        f = line.split('\t')
        if len(f) < 4 or line_who(f) != who:
            continue
        t = _epoch(f[0])
        if t is None or t < since or t > now:
            continue
        try:
            points += int(f[3] or 0)
        except ValueError:
            continue
    span = now - since
    return points, (points * 3600.0 / span if span > 0 else 0.0)


def over_budget(lines, since, now, budget=None, who=MINBOT):
    """(over, points an hour, budget): over is True when the rate of the window is more than
    budget (default BUDGET)."""
    budget = BUDGET if budget is None else budget
    per_hour = rate(lines, since, now, who)[1]
    return per_hour > budget, per_hour, budget


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(prog='python -m tangentswarm.gqlmeter', description=__doc__.split('\n')[0])
    ap.add_argument('--since', type=float, default=60, help='minutes back (default 60)')
    ap.add_argument('--passes', action='store_true', help='per cascade pass (with its hr-gate children)')
    ap.add_argument('--merge', action='store_true', help='one line per query, not per PR (tangentswarm #308)')
    ap.add_argument('--until', type=float, default=0,
                    help='minutes back where the window ends (default 0: now; tangentswarm #551)')
    ap.add_argument('--budget', type=int, nargs='?', const=-1, default=None, metavar='POINTS',
                    help=f'check the points an hour against POINTS (default {BUDGET}); exit 1 when over')
    ap.add_argument('--who', choices=(MINBOT, USER),
                    help='only this credential: the App or the gh login (default both; --budget: minbot)')
    a = ap.parse_args(argv)
    try:
        lines = LOG.read_text().splitlines()
    except OSError:
        lines = []
    now = time.time()
    since, until = now - a.since * 60, now - a.until * 60
    if a.budget is not None:
        over, per_hour, budget = over_budget(lines, since, until, None if a.budget < 0 else a.budget,
                                             a.who or MINBOT)
        print(f"{per_hour:.0f} points an hour from {a.since:g} to {a.until:g} min back; the budget is {budget}: "
              + ('OVER' if over else 'ok'))
        return 1 if over else 0
    for who in (a.who,) if a.who else (MINBOT, USER):
        s = summary(lines, since, by_pass=a.passes, merge=a.merge, until=until if a.until else None, who=who)
        if who == USER and not s and not a.who:
            continue
        total = 0
        for prog, by in sorted(s.items(), key=lambda kv: -sum(v[1] for v in kv[1].values())):
            pts = sum(v[1] for v in by.values())
            total += pts
            print(f"{prog}: {pts} points in {sum(v[0] for v in by.values())} queries")
            for k, (n, p) in sorted(by.items(), key=lambda kv: -kv[1][1]):
                print(f"  {p:6} pts {n:5} x {k}")
        blind = sum(v[0] for by in s.values() for k, v in by.items() if k.endswith(UNKNOWN_COST))
        print(f"total{' (gh login)' if who == USER else ''}: {total} points in the last {a.since:g} min"
              + (f" up to {a.until:g} min ago" if a.until else '')
              + (f"; {blind} more calls of unknown cost" if blind else ''))
        for reset, left in sorted(counters(who, now, lines).items()):
            print(f"  counter: {left} points left, resets at {when(reset)}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
