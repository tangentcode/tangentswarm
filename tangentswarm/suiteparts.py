"""Which test files a run of the tangentswarm suite has, in parallel parts, and the trees that passed
(tangentswarm #1003, #1026).

Two fixed sets, the same for each change:
  unit  every test file in tests/ that is not in tests/full-only.txt. The check before a merge
        (mergesuite) and the deploy run it.
  full  every test file. The hourly run of main (hourlyci) runs it.
A new test file is in the unit set. A tree with no list has only unit tests.

A tree that passed is recorded with its set, the Python and the knobs. The deploy after a merge has
the tree of the check before the merge, so it does not run the tests again.
"""
import fcntl
import hashlib
import json
import os
import re
import subprocess
import time
from pathlib import Path
from xml.etree import ElementTree

FULL_ONLY = 'tests/full-only.txt'
TEST = re.compile(r'(test_.*|.*_test)\.py')  # what pytest collects
SHARDS = int(os.environ.get('SWARM_DEPLOY_SHARDS', '3'))  # the parts of one run at the same time
SHARD_MEM = 1 << 30  # bytes of MemAvailable for each part (0.9 GB: the peak of the whole suite)
SHARD_MIN = 20  # s of tests that are worth one more part
SLOWEST = 50  # the slowest tests in the deploy log
KEEP = 14 * 24 * 3600  # s a pass record is kept after its last use
SHA_RE = re.compile(r'^[0-9a-f]{40}$')


# -- the two sets -----------------------------------------------------------------------------

def test_files(tree):
    """Every test file of tree, in any folder of tests/."""
    return sorted(p.relative_to(tree).as_posix() for p in Path(tree, 'tests').rglob('*.py') if TEST.fullmatch(p.name))


def full_only(tree):
    """The files of the checked-in list, or none when tree has no list."""
    try:
        lines = Path(tree, FULL_ONLY).read_text().splitlines()
    except FileNotFoundError:
        return set()
    return {name for name in (x.split('#', 1)[0].strip() for x in lines) if name}


def files(tree, full=False):
    skip = set() if full else full_only(tree)
    return [t for t in test_files(tree) if t not in skip]


# -- the trees that passed ----------------------------------------------------------------------

def tree_of(live, ref):
    """The git tree of ref in the checkout live, or None."""
    try:
        r = subprocess.run(['git', '-C', str(live), 'rev-parse', '--verify', '--quiet', f'{ref}^{{tree}}'],
                           capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        return None
    out = r.stdout.strip()
    return out if r.returncode == 0 and SHA_RE.match(out) else None


def digest(python, knobs):
    """What a pass depends on besides the tree. The directory of the Python: the deploy and the
    check before the merge can name one venv's Python by two names (python, python3)."""
    return hashlib.sha256(json.dumps([os.path.dirname(os.path.abspath(python)), knobs]).encode()).hexdigest()[:16]


def record_path(state, tree, mode='unit'):
    return Path(state) / 'suite-pass' / f'{tree}.{mode}.json'


def passed(state, tree, dig):
    """The report of a pass of the unit set (or of the full set, which has it) on tree, or None."""
    for mode in ('unit', 'full') if tree else ():
        path = record_path(state, tree, mode)
        try:
            rec = json.loads(path.read_text())
            if rec['digest'] == dig and isinstance(rec['report'], dict):
                os.utime(path)  # in use: save() keeps it
                return rec['report']
        except (OSError, ValueError, KeyError, TypeError):
            pass
    return None


def save(state, tree, dig, report):
    """Record a pass. Two runs of one tree both write a pass: the last one stays."""
    path = record_path(state, tree, report['mode'])
    _write(path, {'digest': dig, 'report': report})
    now = time.time()
    for old in path.parent.iterdir():
        try:
            if now - old.stat().st_mtime > KEEP:
                old.unlink()
        except OSError:
            pass  # another run removed it


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f'{path.name}.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(data))
    os.replace(tmp, path)


# -- the parts ----------------------------------------------------------------------------------

def _known(state):
    try:
        d = json.loads((Path(state) / 'suite-times.json').read_text())
        return {k: float(v) for k, v in d.items()}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def learn(state, times, tree):
    """Keep the seconds of each test file that ran, to balance the parts of the next run."""
    new = {}
    for s, node in times:
        name = node.split('::')[0]
        new[name] = new.get(name, 0) + s
    path = Path(state) / 'suite-times.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name('suite-times.lock'), 'a') as f:  # the check, the deploy and the hourly run
        fcntl.flock(f, fcntl.LOCK_EX)
        old = {k: v for k, v in _known(state).items() if Path(tree, k).is_file()}
        _write(path, {**old, **{k: round(v, 2) for k, v in new.items()}})


def seconds(state, tree, tests):
    """{test file: seconds}: of its last run, else a guess from the size of the file."""
    known = _known(state)
    return {t: known[t] if t in known else 0.2 + os.path.getsize(os.path.join(tree, t)) / 10000 for t in tests}


def parts(tests, secs, limit=None, mem=None):
    """The test files in at most `limit` lists of about the same time: the longest file first, each
    to the part with the least. mem: MemAvailable in bytes (None: not known, no limit)."""
    n = min(SHARDS if limit is None else limit, len(tests), 1 + int(sum(secs[t] for t in tests) // SHARD_MIN))
    if mem is not None:
        n = min(n, mem // SHARD_MEM)
    out = [[0.0, []] for _ in range(max(1, int(n)))]
    for t in sorted(tests, key=lambda t: (-secs[t], t)):
        least = min(out, key=lambda p: p[0])
        least[0] += secs[t]
        least[1].append(t)
    return [sorted(p[1]) for p in out]


# -- the result ---------------------------------------------------------------------------------

def cases(report, name):
    """[(seconds, node id, passed)] of a pytest JUnit report; name(classname, name) makes the node id."""
    try:
        root = ElementTree.parse(report).getroot()
        return [(float(c.get('time') or 0), name(c.get('classname') or '', c.get('name') or ''),
                 c.find('failure') is None and c.find('error') is None) for c in root.iter('testcase')]
    except (OSError, ValueError, ElementTree.ParseError):
        return []


def slowest(times, n=SLOWEST):
    return [[round(s, 2), t] for s, t in sorted(times, key=lambda x: (-x[0], x[1]))[:n]]


def line(s):
    """The suite part of a deploy log row in one text: '41s unit 323/340 files in 3 parts'."""
    if not s:
        return ''
    if s.get('mode') == 'reused':
        return f"reused ({line(s.get('of')) or 'no times'})"
    return (f"{s.get('seconds')}s {s.get('mode')} {s.get('files')}/{s.get('all')} files in {s.get('parts')} "
            f"part{'' if s.get('parts') == 1 else 's'}")
