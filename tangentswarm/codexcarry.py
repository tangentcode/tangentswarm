"""Carry a clean Codex result to a new head with the same patch (tangentswarm #162).

A rebase on main, a merge of main or a conflict fix outside the PR's own lines gives a new
head SHA, but the PR's own change is the same. The once-per-head rule (#63) then asked Codex
again, and Codex found nothing again (43 of 216 rounds, Nov 16-23).

codexrounds.ask() calls carry() before a first ask for a head. It finds the last head that
was asked or carried (the events DB, by repo), and carries only when all of these hold:
  - Codex is clean on that head in the PR read (real Codex results only, never a carry);
  - no open, not outdated Codex thread is left on any head;
  - the PR's patch at the new head is the same as at that head: patch() of each head
    against its merge-base with the base branch (GitHub compare, three dots).
patch() keeps the file names, the added, removed and context lines, and drops only the
hunk headers (line numbers). A conflict fix that touches the PR's lines, or main changing a
line next to them, gives another patch: Codex reviews that head. A patch that GitHub does
not give in full (a binary file, a file too big, 300 files or more) is unknown: Codex
reviews it.

A merge or rebase on main can also drop a change of the PR that main already landed
(tangentswarm #790: platform#1081 dropped a test file that main got in the same form). Then
the patch differs, but the new head adds nothing that Codex did not see. find() also carries
when both of these hold:
  - each hunk of the new patch (file, status, lines without the hunk header) is a hunk of the
    old patch: the new head adds no hunk and changes none;
  - each hunk that the new patch dropped is on main in the same place: all its lines
    (context, removed and added, in order) are one contiguous run of a hunk of the same file
    in main's diff since the old merge-base (compare old merge-base...base, three dots).
Any other change, or a diff that GitHub does not give in full, gets a Codex review.

A merge of main can also change the context lines around the PR's own lines, or split or join
its hunks, when sibling PRs land changes near them (tangentswarm #822: platform#1106 had 10
clean rounds on merge heads). Then neither rule above holds, but the PR's own change is the
same. find() also carries when, for each file, the PR's own lines are the same and in the
same place: own() keeps the file (status, previous name, name) and its added and removed lines
in order, and drops the context lines and the hunk headers. placed() checks the place (Codex on
PR #824: a worker can move an added line into another function with the same own lines): each
run of own lines starts at a line of the base, and main's diff between the old and the new
merge-base (compare old merge-base...new merge-base) maps that line to the base line where the
run must start on the new head. A base line that main removed, a run at another line, a merge-
base that did not move while the patch did, or a main diff that GitHub does not give in full:
no carry. A merge that resolved a conflict in the PR's own lines changes them, so Codex reviews
that head. The same patch (above) is checked for the place too: its id drops the hunk headers,
so a hunk with the same context lines could also have moved. landed() leaves out the files
that are the same and placed, so a merge that both lands some hunks on main and moves the
context of others still carries.

A commit can also change only the test selection of the PR (tangentswarm #888: 9 rounds in one
week on platform, all clean): it adds a path to scripts/affected-tests after the local CI audit
failed. find() also carries when the PR's own change differs only in the files of
SELECTION_FILES: every other file has the same own lines in the same place (placed()), and no
other file was added to or dropped from the PR's change. The compare is always against the
last head that Codex reviewed, so two such commits in a row carry too.

When no carry fires, find() says why with a short code (Why.code: one of MISS_CODES), and
codexrounds logs it on the round row (detail "no_carry"), so the weekly review can count the
misses by cause (tangentswarm #822).

On a carry the swarm posts one marker comment that names the head and the clean head, and
logs a codex-carry event ("skipped: same patch"). The readers of a Codex result on the head
(advance.codex_decision, tick.codex_status, tick.codex_reviewed_head, the watchdog) take the
marker as clean only when its author is the swarm and Codex is clean on its "from" head in
the same read (carried()).
"""
import hashlib
import json
import re
from collections import Counter

from . import localcfg

MARK = '<!-- swarm-codex-carry'
MARK_RE = re.compile(r'<!-- swarm-codex-carry\s*(\{.*?\})\s*-->', re.S)
AUTHORS = (localcfg.HUMAN_LOGIN, localcfg.MINBOT_LOGIN)  # the swarm's gh identities
MAX_FILES = 300  # GitHub compare lists at most 300 files
# The test selection of a repo and its audit: no product code (tangentswarm #888).
SELECTION_FILES = frozenset({'scripts/affected-tests', 'test/ci/test_affected_tests.py'})
SELECTION = 'affected-tests'  # the marker's "only" value for a SELECTION_FILES carry


def _login(node):
    name = ((node or {}).get('author') or {}).get('login') or ''
    return name[:-len('[bot]')] if name.endswith('[bot]') else name


def body(head, frm, pid, landed=False, own=False, selection=False):
    """The marker comment for head, carried from frm. landed: the patch only dropped changes
    that main already landed (tangentswarm #790). own: the PR's own lines are the same, only
    their context moved (tangentswarm #822). selection: only SELECTION_FILES differ
    (tangentswarm #888); the marker then has "only", for the readers' text (how())."""
    d = {'head': head, 'from': frm, 'patch': pid}
    if selection:
        d['only'] = SELECTION
    d = json.dumps(d)
    if selection:
        return (f"Codex review skipped for {head[:8]}: since {frm[:8]}, where Codex was clean, the PR's own "
                f"change differs only in the test selection ({', '.join(sorted(SELECTION_FILES))}). "
                f"The clean result carries forward (tangentswarm #888).\n\n{MARK} {d} -->")
    if own:
        return (f"Codex review skipped for {head[:8]}: the PR's own added and removed lines are the same as "
                f"on {frm[:8]}, where Codex was clean. Only the context lines around them moved (main changed). "
                f"The clean result carries forward (tangentswarm #822).\n\n{MARK} {d} -->")
    if landed:
        return (f"Codex review skipped for {head[:8]}: the PR's patch is the patch of {frm[:8]}, where Codex "
                f"was clean, less changes that main already landed. The clean result carries forward "
                f"(tangentswarm #790).\n\n{MARK} {d} -->")
    return (f"Codex review skipped for {head[:8]}: the PR's patch is the same as on {frm[:8]}, where Codex "
            f"was clean (only the base moved). The clean result carries forward (tangentswarm #162).\n\n"
            f"{MARK} {d} -->")


def marks(pr):
    """[{head, from, patch}] of the swarm's carry markers in the read, oldest first."""
    out = []
    for c in ((pr.get('comments') or {}).get('nodes')) or []:
        if _login(c).lower() not in AUTHORS:
            continue
        m = MARK_RE.search(c.get('body') or '')
        if not m:
            continue
        try:
            d = json.loads(m.group(1))
        except ValueError:
            continue
        if isinstance(d, dict) and d.get('head') and d.get('from'):
            out.append(d)
    return out


def codex_clean_on(pr, head):
    """True when real Codex results say clean on head (never a carry marker)."""
    from . import advance
    try:
        return advance.codex_decision(dict(pr, headRefOid=head), carry=False)[0] == 'clean'
    except (KeyError, TypeError, AttributeError):
        return False


def _carry_mark(pr):
    """The marker that carries a clean result to the PR head, or None."""
    head = pr.get('headRefOid') or ''
    if not head:
        return None
    for d in reversed(marks(pr)):
        if d['head'] == head and d['from'] != head and codex_clean_on(pr, d['from']):
            return d
    return None


def carried(pr):
    """The head the PR head's clean result is carried from, or None. Only a swarm marker that
    names the head, from a head where Codex is clean in this read."""
    d = _carry_mark(pr)
    return d['from'] if d else None


def selection_only(pr):
    """True when the PR head's clean result is carried over a change of only SELECTION_FILES
    (tangentswarm #888). A marker from before #888 has no "only": False."""
    return (_carry_mark(pr) or {}).get('only') == SELECTION


def how(pr):
    """Why the PR head's result is carried, in a few words for a status line."""
    return f'only {SELECTION} changed' if selection_only(pr) else 'same patch'


def open_threads(pr):
    """The open, not outdated Codex threads on any head."""
    from . import advance
    return advance._open_codex_threads(pr)


def normalize(files):
    """A patch id of GitHub compare files, or None when a patch is not given in full."""
    if not isinstance(files, list) or len(files) >= MAX_FILES:
        return None
    parts = []
    for f in files:
        name = f.get('filename')
        if not name:
            return None
        p = f.get('patch')
        if p is None:
            if f.get('status') != 'renamed' or f.get('changes'):
                return None  # a binary file or a diff too big: unknown
            p = ''  # a pure rename
        lines = [l for l in p.split('\n') if not l.startswith('@@')]
        parts.append(json.dumps([f.get('status'), f.get('previous_filename') or '', name, lines]))
    return hashlib.sha256('\n'.join(sorted(parts)).encode()).hexdigest()


def hunks(files):
    """A Counter of the hunks of GitHub compare files, or None when a patch is not given in
    full (as normalize). A hunk is (status, previous name, name, its lines without the
    header); a pure rename is one hunk with no lines."""
    if normalize(files) is None:
        return None
    out = Counter()
    for f in files:
        key = (f.get('status'), f.get('previous_filename') or '', f['filename'])
        cur = None
        for line in (f.get('patch') or '').split('\n'):
            if line.startswith('@@'):
                if cur is not None:
                    out[key + (tuple(cur),)] += 1
                cur = []
            elif cur is not None:
                cur.append(line)
        if cur is not None:
            out[key + (tuple(cur),)] += 1
        elif not f.get('patch'):
            out[key + ((),)] += 1
    return out


def own(files):
    """The PR's own change in GitHub compare files, or None when a patch is not given in full
    (as normalize): {(status, previous name, name): (its added and removed lines, in order)}.
    Context lines and hunk headers are dropped, so main changing the lines around the PR's own
    lines, or splitting or joining its hunks, gives the same value (tangentswarm #822). A
    "no newline at end of file" line counts only after an added or removed line."""
    if normalize(files) is None:
        return None
    out = {}
    for f in files:
        key = (f.get('status'), f.get('previous_filename') or '', f['filename'])
        lines, prev = [], False
        for line in (f.get('patch') or '').split('\n'):
            if line.startswith(('+', '-')):
                lines.append(line)
                prev = True
            elif line.startswith('\\') and prev:
                lines.append(line)
            else:
                prev = False
        if key in out:
            return None  # the same file twice: not a patch GitHub gives
        out[key] = tuple(lines)
    return out


HEADER_RE = re.compile(r'^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@')


def _headers(patch):
    """[(old start, old count, new start, new count, lines)] of one file patch, or None when a
    hunk header does not parse."""
    out = []
    for line in (patch or '').split('\n'):
        if line.startswith('@@'):
            m = HEADER_RE.match(line)
            if not m:
                return None
            a, b, c, d = m.groups()
            out.append((int(a), 1 if b is None else int(b), int(c), 1 if d is None else int(d), []))
        elif out:
            out[-1][4].append(line)
    return out


def _start(n, count):
    """The first line a hunk side covers: a side with no lines starts after line n."""
    return n if count else n + 1


def runs(files):
    """The runs of own lines of GitHub compare files, or None when a patch is not given in
    full or a hunk header does not parse: {(status, previous name, name): [(base line, lines)]}.
    A run is a block of added and removed lines with no context line in it; base line is the
    line of the base (the merge-base) where it starts: its first removed line, or the line that
    the added lines go before (Codex on PR #824)."""
    if normalize(files) is None:
        return None
    out = {}
    for f in files:
        key = (f.get('status'), f.get('previous_filename') or '', f['filename'])
        hs = _headers(f.get('patch'))
        if hs is None:
            return None
        rs = []
        for a, b, _c, _d, lines in hs:
            old, cur = _start(a, b), None
            for line in lines:
                if line.startswith(('+', '-')) or (line.startswith('\\') and cur is not None):
                    if cur is None:
                        cur = (old, [])
                        rs.append(cur)
                    cur[1].append(line)
                    if line.startswith('-'):
                        old += 1
                else:
                    cur = None
                    if not line.startswith('\\'):
                        old += 1
        out[key] = [(pos, tuple(ls)) for pos, ls in rs]
    return out


def _map_line(main_hunks, p):
    """The line of the new base that line p of the old base is, through main's hunks of one
    file (_headers), or None when main removed it."""
    off = 0
    for a, b, c, d, lines in main_hunks:
        old, new = _start(a, b), _start(c, d)
        if p < old:
            break
        for line in lines:
            if line.startswith('\\'):
                continue
            if line.startswith('+'):
                new += 1
                continue
            if old == p:
                return None if line.startswith('-') else new
            old += 1
            if not line.startswith('-'):
                new += 1
        off = new - old
    return p + off


def placed(old, new, main_files):
    """The files (own keys) whose own lines are the same in old and new and in the same place,
    through main_files: the compare of the old merge-base...the new merge-base, or [] when the
    merge-base did not move. A run of new must start at the line that main's diff maps the
    run's old start to, or right after the line before it (main added lines at the same place);
    each removed line must still be in the base, in order. A file of main with no patch shows
    no mapping: its files are not placed. A list of MAX_FILES files or more is capped by GitHub
    (a file of main can be missing from it): no file is placed. Pure (Codex on PR #824)."""
    oo, no = getattr(old, 'own', None), getattr(new, 'own', None)
    orr, nr = getattr(old, 'runs', None), getattr(new, 'runs', None)
    if oo is None or no is None or orr is None or nr is None or not isinstance(main_files, list):
        return set()
    if len(main_files) >= MAX_FILES:
        return set()  # Codex on PR #824: a capped list can leave a file out; absent is not unchanged
    by_name, unknown = {}, set()
    for f in main_files:
        name = f.get('filename')
        if not name:
            continue
        hs = _headers(f.get('patch')) if f.get('patch') is not None else None
        if hs is None:
            unknown.update({name, f.get('previous_filename') or name})
        else:
            by_name[name] = hs
            if f.get('previous_filename'):
                unknown.add(f['previous_filename'])  # main renamed it: the place is not known
    out = set()
    for k, v in oo.items():
        if no.get(k) != v or k not in orr or k not in nr:
            continue
        base = k[1] or k[2]
        if base in unknown or k[2] in unknown:
            continue
        mh = by_name.get(base, [])
        ors, nrs = orr[k], nr[k]
        if len(ors) != len(nrs):
            continue
        ok = True
        for (op, ol), (np_, nl) in zip(ors, nrs):
            if ol != nl:
                ok = False
                break
            removed = sum(1 for x in ol if x.startswith('-'))
            if removed:
                want = [_map_line(mh, op + j) for j in range(removed)]
                if None in want or want != [np_ + j for j in range(removed)]:
                    ok = False
                    break
                continue
            at = _map_line(mh, op)
            before = _map_line(mh, op - 1) if op > 1 else 0
            if np_ not in {at, None if before is None else before + 1}:
                ok = False
                break
        if ok:
            out.add(k)
    return out


class Patch(str):
    """A patch id (a str, so == compares ids) with the hunks, the PR's own lines (own()), the
    runs of own lines with their base lines (runs()) and the merge-base it came from."""

    def __new__(cls, pid, hunks=None, merge_base=None, own=None, runs=None):
        p = super().__new__(cls, pid)
        p.hunks, p.merge_base, p.own, p.runs = hunks, merge_base, own, runs
        return p


def compare(repo, base, head, sh=None):
    """The GitHub compare of base...head (a dict), or None."""
    from . import tick
    sh = sh or (lambda argv: tick.sh(argv))
    try:
        r = sh(['gh', 'api', f'repos/{repo}/compare/{base}...{head}'])
        if r.returncode:
            return None
        d = json.loads(r.stdout or 'null')
    except Exception:
        return None
    return d if isinstance(d, dict) else None


def patch(repo, base, head, sh=None):
    """The patch id of head against its merge-base with base (GitHub compare), or None. It is
    a Patch: it also has the hunks and the merge-base sha, for landed()."""
    d = compare(repo, base, head, sh)
    pid = normalize(d.get('files')) if d else None
    if pid is None:
        return None
    return Patch(pid, hunks(d['files']), ((d.get('merge_base_commit') or {}).get('sha')) or None,
                 own(d['files']), runs(d['files']))


def _hunk_lines(patch):
    """The hunks of one file patch: a list of line lists, with no hunk headers."""
    out, cur = [], None
    for line in (patch or '').split('\n'):
        if line.startswith('@@'):
            cur = []
            out.append(cur)
        elif cur is not None:
            cur.append(line)
    return out


def _runs(seq, lines):
    """The number of non-overlapping places where seq is a contiguous run of lines."""
    k, i, n = 0, 0, len(seq)
    while n and i + n <= len(lines):
        if lines[i:i + n] == seq:
            k, i = k + 1, i + n
        else:
            i += 1
    return k


def landed(old, new, main_files, same=()):
    """True when the new patch is the old one less hunks that main landed (tangentswarm #790):
    each hunk of new is a hunk of old, at least one hunk was dropped, and each dropped hunk is
    on main in the same place: all its lines (context, removed and added, in order) are one
    contiguous run of a hunk of the same file in main_files (the compare of the old
    merge-base...base). The same lines elsewhere in the file do not count (Codex on PR #800).
    same: the files (own keys) whose own lines are the same and in the same place (placed()):
    they are left out of both, only their context moved (tangentswarm #822). Pure."""
    oh, nh = getattr(old, 'hunks', None), getattr(new, 'hunks', None)
    if oh is None or nh is None or not isinstance(main_files, list):
        return False
    if same:
        oh = Counter({k: c for k, c in oh.items() if k[:3] not in same})
        nh = Counter({k: c for k, c in nh.items() if k[:3] not in same})
    if any(nh[k] > oh[k] for k in nh):
        return False  # the new head adds or changes a hunk
    dropped = oh - nh
    if not dropped:
        return False
    on_main = {}  # a file with no patch (or past GitHub's 300) shows nothing: its hunks need a review
    for f in main_files:
        if f.get('filename'):
            on_main.setdefault(f['filename'], []).extend(_hunk_lines(f.get('patch')))
    for (status, prev, name, lines), k in dropped.items():
        seq = list(lines)
        if not any(ln.startswith(('+', '-')) for ln in seq):
            return False  # a dropped pure rename (or no change): no line shows it on main
        if sum(_runs(seq, h) for h in on_main.get(name, [])) < k:
            return False
    return True


def last_head(n, repo, store):
    """The last head of PR n that was asked or carried, as its Codex-reviewed head: a carry
    row gives its "from" head. None when none is logged."""
    from . import codexrounds as CR
    try:
        rows = store.rows("stage='event' AND event IN (?, ?) AND pr=?", (CR.ROUND, CR.CARRY, int(n)))
    except Exception:
        return None
    best = None
    for r in rows:
        if (r.get('repo') or CR.REPO) != repo:
            continue
        try:
            d = json.loads(r['body'] or '{}')
        except ValueError:
            continue
        h = d.get('from') if r.get('event') == CR.CARRY else d.get('head')
        if h and (best is None or r['received'] >= best[0]):
            best = (r['received'], h)
    return best[1] if best else None


LANDED_WHY = 'only drops changes that main landed'
OWN_WHY = "the PR's own lines are the same"
SELECTION_WHY = f'only {SELECTION}'

# Why a carry did not fire (Why.code), logged on the round row (tangentswarm #822).
MISS_CODES = (
    'no-earlier-head',     # no earlier asked or carried head
    'not-clean',           # Codex is not clean on the last reviewed head
    'open-threads',        # an open Codex thread is left
    'patch-unknown',       # GitHub did not give a patch in full
    'own-lines-differ',    # the PR's own added or removed lines changed (a new, changed or dropped change)
    'own-lines-moved',     # the own lines are the same, but not in the same place (Codex on PR #824)
    'main-unknown',        # own lines were only dropped, but main's diff could not be read
    'dropped-not-on-main', # own lines were only dropped, and main did not land them in the same place
)


class Why(str):
    """The why of find() (a str), with a short code: one of MISS_CODES when no carry fires,
    'carry' when it fires."""

    def __new__(cls, text, code):
        w = super().__new__(cls, text)
        w.code = code
        return w


def _subseq(short, long):
    it = iter(long)
    return all(x in it for x in short)


def only_dropped(old, new):
    """True when the new head only took own lines out: each file of new is a file of old, and
    its own lines are old's own lines less some (in order). For the miss code only."""
    oo, no = getattr(old, 'own', None), getattr(new, 'own', None)
    if oo is None or no is None or oo == no:
        return False
    return all(k in oo and _subseq(v, oo[k]) for k, v in no.items())


def _is_selection(key):
    """True when an own() key is a file of SELECTION_FILES (and not a rename from another file)."""
    _status, prev, name = key
    return name in SELECTION_FILES and (not prev or prev in SELECTION_FILES)


def only_selection(oo, no, same):
    """True when the own changes oo and no (own()) differ only in SELECTION_FILES: every other
    file is in both with the same own lines, and in the same place (same, from placed()). Pure
    (tangentswarm #888)."""
    old = {k: v for k, v in oo.items() if not _is_selection(k)}
    new = {k: v for k, v in no.items() if not _is_selection(k)}
    return old == new and set(old) <= set(same)


def find(n, head, full, repo, store, patch_of=None, compare_of=None):
    """(from_head, patch id, why) when head can carry the clean result of the last reviewed
    head, else (None, None, why). why is a Why: why.code says the cause of a miss. compare_of(
    repo, base, head) is the GitHub compare (compare); it is read only for a patch whose own
    lines differ, to see whether main landed the dropped hunks."""
    frm = last_head(n, repo, store)
    if not frm or frm == head:
        return None, None, Why('no earlier reviewed head', 'no-earlier-head')
    if not codex_clean_on(full, frm):
        return None, None, Why(f"Codex is not clean on {frm[:8]}", 'not-clean')
    if open_threads(full):
        return None, None, Why('open Codex threads', 'open-threads')
    base = full.get('baseRefName') or 'main'
    patch_of = patch_of or patch
    old = patch_of(repo, base, frm)
    new = patch_of(repo, base, head) if old else None
    if not old or not new:
        return None, None, Why('patch unknown', 'patch-unknown')
    compare_of = compare_of or compare
    oo, no = getattr(old, 'own', None), getattr(new, 'own', None)
    if oo is None or no is None:  # a patch with no own lines (a fake or an older caller): the id only
        if old == new:
            return frm, str(new), Why(f"same patch as {frm[:8]}, where Codex was clean", 'carry')
        return None, None, Why(f"the patch differs from {frm[:8]} (own-lines-differ)", 'own-lines-differ')
    mb, nmb = getattr(old, 'merge_base', None), getattr(new, 'merge_base', None)
    same = set()
    if any(no.get(k) == v for k, v in oo.items()):
        # Codex on PR #824: the same own lines (and the same patch: it drops the hunk headers
        # too) must also be in the same place. main's diff between the two merge-bases says
        # where each base line went.
        moved = None
        if mb and nmb:
            moved = [] if mb == nmb else ((compare_of(repo, mb, nmb) or {}).get('files'))
        same = placed(old, new, moved)
        if oo == no and same == set(oo):
            if old == new:
                return frm, str(new), Why(f"same patch as {frm[:8]}, where Codex was clean", 'carry')
            return frm, str(new), Why(f"{OWN_WHY} as on {frm[:8]}, where Codex was clean (main moved "
                                      'only the context)', 'carry')
    if (oo or no) and only_selection(oo, no, same):  # tangentswarm #888
        return frm, str(new), Why(f"{SELECTION_WHY} differs from {frm[:8]}, where Codex was clean", 'carry')
    if oo and oo == no:
        code = 'own-lines-moved' if isinstance(moved, list) else 'main-unknown'
        return None, None, Why(f"the patch differs from {frm[:8]} ({code})", code)
    code = 'own-lines-differ'
    if mb and getattr(old, 'hunks', None) is not None and getattr(new, 'hunks', None) is not None:
        main = compare_of(repo, mb, base)
        if main and landed(old, new, main.get('files'), same):
            return frm, str(new), Why(f"the patch of {frm[:8]}, where Codex was clean, {LANDED_WHY}", 'carry')
        if only_dropped(old, new):
            code = 'dropped-not-on-main' if main else 'main-unknown'
    return None, None, Why(f"the patch differs from {frm[:8]} ({code})", code)
