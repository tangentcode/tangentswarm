"""Two hr-gate conditions that let a broken PR into Human Review (platform #479).

Condition 7a (screenshots). hr-gate's IMG_RE took any markdown image, so a bare relative
name such as ![x](pr479-attr-gui.png) passed. It never renders on GitHub. Now every image
in the body must be an absolute https URL that resolves:

  https://github.com/user-attachments/assets/<id>    issued by GitHub's own upload. In a
                                                      private repo only a signed-in reader
                                                      can open it, so the form is checked,
                                                      not fetched (no user token is used).
  swarm-shots branch of the PR's repo, as
    https://github.com/<repo>/blob/swarm-shots/<path>?raw=true
    https://github.com/<repo>/raw/swarm-shots/<path>
    https://raw.githubusercontent.com/<repo>/swarm-shots/<path>
                                                      the file must exist on swarm-shots
                                                      (contents API, app quota)
  any other host                                      fails (tangentswarm #190)

tangentswarm #190 (Michal 2026-12-03): no image on an outside host, for every worker. In the
2026-12-02 trial, cloud agents put screenshots on imgur and pomf2.lain.la, and 7a passed them
because it took any https URL that answered with an image. Unreleased UI must not go to
outside hosts, so 7a no longer fetches other URLs: it fails them and names the two allowed
forms.

Condition 6 (deployed + served). It was best-effort and always passed. For a PR that
touches served files (web/, app/, api/), ENTRY (into Merging or Human Review, and the
instant promote) now needs the static .deploy-sha to contain the head. A re-gate of a card
already in Human Review (a merge-only re-gate) stays lenient. Entry also fails when
origin/work itself is broken (work_problem): it holds conflict markers, or its latest
Redeploy run failed. Work commit 0d249b69 (#447) reached work with markers at 1:19 AM ET,
its Redeploy failed, and the gate still passed.

Condition 6 checks EVERY staging site (check_served_sites). Each site serves the platform
work branch, so a PR with served files reaches all of them. Platform #493 entered Human
Review while one staging site still served 95f38a27, which did not contain its head
37ceb8f4; the gate had read only the one site that site_for picked.

tangentswarm #116 (Michal 2026-11-17 11:14 AM ET): each PR has ONE priority staging site.
Its milestone picks it ([staging] priority in the config: {milestone word: site key}; the
default is PTW -> ptw), else [staging] priority_default (default ptw). Condition 6 and every
column move wait only for that site. The other sites roll out in the background: their lag
is named in the reason, but it never fails the check.

tangentswarm #1055: a site in [staging] frozen_sites stays up at an old build on purpose. No lag
check waits for it. A PR whose priority site is frozen waits for every active site, and the
reason names the config conflict (active_sites, check_served_sites).

tangentswarm #130 (Michal 2026-11-17 12:21 PM ET): a PR body never says where the PR stands.
Platform #528 sat in Human Review while its body said "Not on staging yet: work... serves
a60245158, which does not have this branch." Merged or not into work, on staging or not, and
the sha a site serves go stale; the board column is the one place that says them.
status_lines() finds such sentences and body_problem() flags them. Before hr-gate --apply,
check_status() holds the PR, the swarm tells the worker to remove them, and an incident is
opened. The swarm never edits a PR body (Michal via MethBot on PR #133, option A).
"""
import re
from fnmatch import fnmatchcase

from . import localcfg

SHOTS_BRANCH = 'swarm-shots'

# The one rule every coder gets (launch line, gate relays). Keep it one line.
SHOTS_RULE = ("Screenshots in the PR body must be absolute https URLs that render on GitHub: drag the "
              "image into a GitHub comment box and paste the github.com/user-attachments/assets/... URL, "
              f"or push it to the {SHOTS_BRANCH} branch and use https://github.com/<owner>/<repo>/blob/"
              f"{SHOTS_BRANCH}/<path>?raw=true. Never a relative file name such as ![x](shot.png), and never "
              "an outside image host such as imgur: hr-gate fails both.")
# tangentswarm #834 (Michal 2026-12-22): a PR with no visible UI changes never needs screenshots.
# Every worker gets this with SHOTS_RULE, also in the screenshot relay. Keep it one line, and
# short: all worker jobs go in one relay of at most slots.FEEDBACK_MAX characters.
NO_UI_RULE = ("A PR with no visible UI changes needs no screenshots: the gate waives them by file path "
              "(gatechecks.needs_screenshots). If it still asks and no user can see a change, add no "
              "image: ask for the waiver as a question that names the files. A waiver holds for every "
              "later head of the PR: do not ask again.")
# Methodology #88 / tangentswarm #64: a verification worker wrote into the human's real staging
# tree (methodology #87). Every brief that sends a worker to staging carries this rule.
SCRATCH_RULE = ("A worker that does verification or takes screenshots must use a throwaway user or a "
                "scratch root. Do not sign in as the human, and never write, change, or delete files in "
                "the real staging tree of the human.")
# tangentswarm #1066: `rm -rf "$(cat .scratch/run)"` stopped the worker of platform #1693 on a permission
# prompt that nothing answered. Every brief and the screenshot relay carry this. Keep it one line.
RM_RULE = ("Never run rm on a target that Claude Code cannot read from the command: no $(...), no variable, no "
           "glob, and no cd in the same command. It stops you on a permission prompt. Read the path first, "
           "check that it is your own scratch path, then remove it in a command of its own with the literal "
           "absolute path.")
# tangentswarm #130: every worker gets this with SHOTS_RULE. Keep it one line.
STATUS_RULE = ("Never write in the PR body where the PR stands: not whether it is merged into work, not "
               "whether it is on staging, and not which commit a site serves. The board column shows that. "
               "The '## Steps to reproduce' section lists only the steps to reproduce the problem and see "
               "the fix, never whether it is deployed. The swarm removes such text and logs an incident.")
# tangentswarm #878: the worker of #876 saw its PR become a draft in Needs Input and marked it ready.
# Part of AFTER_REPORT_RULE, so every brief and start line carries it.
WAITING_RULE = ("While your PR's card is in Needs Input or Blocked, never mark the PR ready (`gh pr ready`): "
                "the swarm made it a draft on purpose. Leave it a draft until the swarm resumes you.")
# tangentswarm #1052: the order "#1591, #1593, then #1334" was written only in words, so the swarm lifted the
# hold of platform #1334 too early.
ORDER_RULE = ("When you write that an issue or PR must wait for another one, record it on the one that waits: a "
              "native \"Blocked by\" link, or a comment there with one line `Blocked by: owner/repo#N` for each "
              "blocker. The swarm does not read an order that is written only in words.")
# tangentswarm #307 (Michal 2026-12-07): workers ran their own Codex watchers, and the /exit after
# their report stopped on Claude's 'Background work is running' menu. Every brief carries this.
AFTER_REPORT_RULE = ("Do NOT start background tasks or polling loops (sleep loops, Monitor, watchers) to "
                     "wait for a Codex review or CI: the swarm tells you when one comes in. Do NOT file "
                     "tickets yourself while you wait. When your work is done, report done and exit "
                     "cleanly: the swarm parks you and resumes you when there is something to act on. "
                     "Absolute rule: nothing of yours may run after you report done or file your question. "
                     "No background tasks, no polling loops, no watchers. Stop every one you started "
                     "before you report, so you exit with zero background processes. Any runtime after "
                     "the report is forbidden. " + WAITING_RULE + " " + ORDER_RULE)
# tangentswarm #552: five '.mna-tmp/drive.sh avo 5400' runs outlived their 5400 s limit and their
# worker by 5 hours. Every brief carries this. Keep it one line, with no local-only tool in it
# (a cloud worker gets it too).
DRIVER_RULE = ("A script of yours that drives a browser, a dev server or a recording must enforce its "
               "own time limit: start it as `timeout -k 10 SECONDS COMMAND`, so the run is killed at the "
               "limit. A limit that the script only takes as an argument is not a limit. The swarm "
               "kills every process that a worker leaves behind when it is gone.")
SERVED_RE = re.compile(r'^(web|api|app)/')

_MD = re.compile(r'!\[[^\]]*\]\(\s*<?([^)\s>]+)>?(?:\s+"[^"]*")?\s*\)')
_TAG = re.compile(r'<img\s[^>]*?src\s*=\s*["\']?([^"\'\s>]+)', re.I)
# The "Open in Web" / "Open in Cursor" buttons Cursor adds to the PR body of a cloud agent
# (tangentswarm #188). They are fixed Cursor assets, not screenshots, so 7a does not count them.
_CURSOR_BADGE = re.compile(r'https://cursor\.com/assets/images/open-in-[a-z-]+\.png')
_ATTACH = re.compile(r'https://github\.com/user-attachments/assets/[0-9a-fA-F-]{16,}/?')


def image_urls(body):
    """Image URLs in a PR body (markdown and <img>), in order, without repeats. The brief
    section is not evidence: its SHOTS_RULE example `![x](shot.png)` made every launched UI
    PR look screenshotted (Codex on PR #26), so it is stripped first, as hr-gate does. Cursor's
    own footer buttons are not counted either (tangentswarm #190)."""
    from .brief import strip_brief
    body = strip_brief(body)
    found = sorted([(m.start(), m.group(1)) for m in _MD.finditer(body or '')] +
                   [(m.start(), m.group(1)) for m in _TAG.finditer(body or '')])
    out = []
    for _, u in found:
        if u not in out and not _CURSOR_BADGE.fullmatch(u):
            out.append(u)
    return out


def shots_path(url, repo):
    """The file path if url is a swarm-shots URL of repo, else None."""
    r = re.escape(repo)
    b = re.escape(SHOTS_BRANCH)
    for pat in (rf'https://github\.com/{r}/blob/{b}/([^?#]+)\?raw=true$',
                rf'https://github\.com/{r}/raw/{b}/([^?#]+)$',
                rf'https://raw\.githubusercontent\.com/{r}/{b}/([^?#]+)$'):
        m = re.match(pat, url)
        if m:
            return m.group(1)
    return None


# tangentswarm #810 (platform #1205): only the UI folders count for 7a. Every file under web/
# counts; under app/ only UI source (UI_EXT_RE). A backend .mts/.mjs/.ts/.js file in any other
# folder (auth/, svc/, tools/, api/, ...) needs no screenshots.
UI_PREFIXES = ('web/', 'app/')
UI_EXT_RE = re.compile(r'\.(css|html|mts|tsx?|jsx?|svg)$')
# tangentswarm #794 (platform #1189): files that only tests run need no screenshots, also
# under web/: test files (*.test.*, *.spec.*), test runner config (vitest.*, jest.config.*,
# playwright.config.*), files in a test-only folder, and named test-only helpers.
TEST_FILE_RE = re.compile(r'(^|/)[^/]+\.(test|spec)\.[^/]+$')
TEST_CONFIG_RE = re.compile(r'(^|/)(vitest|jest|playwright)(\.[^/]+)?\.(mts|cts|ts|mjs|cjs|js|json)$')
TEST_DIR_RE = re.compile(r'(^|/)(__tests__|__mocks__|__fixtures__|fixtures|testdata|test-utils|test-helpers)/')
# tangentswarm #834: test helper names (join-fixture.mts, doc-commands.fakes.mts, test-shims.mts)
# and recorded test output (p13-panel.golden.json). A fake-* prefix is not one (see below).
TEST_NAME_RE = re.compile(r'(^|/)([^/]+[-.](fixtures?|fakes|mocks)|test-(shims?|helpers?|utils?))\.(mts|cts|tsx?|mjs|cjs|jsx?)$'
                          r'|\.golden\.json$')
# Helpers that only test files import. A path cannot show what imports a file, so each one
# is named here after a check by hand. Put a new helper here or in a test-only folder.
TEST_HELPER_PATHS = frozenset({
    'web/tc/virtual-time.mts',  # platform #1189: only *.test.mts files import it
    # tangentswarm #816 (platform #1223): only obs-relay, MnObsPlugin and ObsTrackParser
    # *.test.mts files import it. No fake-* name rule: a fake-*.mts file can also feed a
    # demo page, and a missed UI change costs more than one wrong screenshot request.
    'web/js/obs/fake-obs.mts',
})


def is_test_only(path):
    """True when path is a file that only tests run (tangentswarm #794)."""
    return bool(path in TEST_HELPER_PATHS or TEST_FILE_RE.search(path)
                or TEST_CONFIG_RE.search(path) or TEST_DIR_RE.search(path)
                or TEST_NAME_RE.search(path))


# tangentswarm #834: file classes under web/ and app/ that draw nothing. A class is here only when
# the path alone proves it. Any other file still counts: a missed UI change costs more than one
# wrong screenshot request. So *-types.mts is not here (platform web/js/ptw/ptw-types.mts holds
# the row colors), and neither is a drawing (.gsd) or an outline (.avo) that a page shows.
NO_UI_EXT_RE = re.compile(r'(\.(md|org|txt|sql|py|sh|rs|toml|ya?ml|lock|map)|\.d\.[mc]?ts|(^|/)\.gitignore)$')
# Data files, but not data that sets what a page shows (site-profiles.json, a theme, a menu, text).
DATA_RE = re.compile(r'\.(json|jsonl|csv|tsv)$')
UI_DATA_RE = re.compile(r'(site|profile|theme|palette|colou?r|style|menu|layout|locale|i18n|lang|strings|messages'
                        r'|manifest|help)', re.I)
# Protocol, server client and cache modules, by the last word of the name: drive-protocol.mts,
# vc-api.mts, rs-cache.mts, WebAudioCache.mts.
NO_UI_MODULE_RE = re.compile(r'(^|/)(([^/]+[-.])?(protocol|api|cache)|[^/]*[a-z0-9](Protocol|Api|Cache))\.(mts|cts|ts|mjs|cjs|js)$')

# tangentswarm #938 (platform #1380): the file system client modules of web/js/fs/. That folder
# also holds UI (ui-file-list.mts, vc-status-view.mts, the dialog of save-conflict.mts, the labels
# of fs-ext-*.mts), and a path cannot show which is which. So each module here was read by hand:
# no element on the page, no rendering, no labels. A new file there counts until it is named here.
NO_UI_FS_PATHS = frozenset(f'web/js/fs/{name}.mts' for name in (
    'WebDavFs', 'direct-upload', 'ElectronFs', 'IFs', 'IFileSystem', 'anim-clerk', 'autosave-pref',
    'draft-file', 'mn-live', 'outline-file-ops', 'outline-format', 'remote-fs', 'save-as'))


# tangentswarm #1063 (platform #1585): the no-UI files of one repo, as path globs ("*" also
# matches "/"). [screenshots] no_ui in the config maps owner/repo -> its list, which replaces
# this default. Compile modules turn an outline into data and draw nothing themselves.
NO_UI_DEFAULT = ('*-compile.mts',)
# Styles, pages, component markup and drawings: no glob waives them, so a wide glob is safe.
ALWAYS_UI_RE = re.compile(r'\.(css|html?|[jt]sx|svg)$', re.I)


def no_ui_globs(repo=None):
    """The no-UI path globs of repo (default: the main repo, the one hr-gate checks). Read at
    call time. A wrong shape gives no globs: a typo never waives a screenshot."""
    from . import config
    repo = (repo or localcfg.MAIN_REPO).lower()
    table = config.get('screenshots', 'no_ui', default={})
    if not isinstance(table, dict):
        return ()
    for name, globs in table.items():
        if name.lower() == repo:
            ok = isinstance(globs, list) and all(isinstance(g, str) for g in globs)
            return tuple(globs) if ok else ()
    return NO_UI_DEFAULT


def is_no_ui(path, globs=NO_UI_DEFAULT):
    """True when the path alone shows that a file under web/ or app/ has no visible UI
    (tangentswarm #834): a test-only file, a doc, script or build file, a data file, a
    protocol, server client or cache module, a named file system client (NO_UI_FS_PATHS), or
    a file that one of the repo's globs (no_ui_globs) matches."""
    if not ALWAYS_UI_RE.search(path) and any(fnmatchcase(path, g) for g in globs):
        return True
    if is_test_only(path) or path in NO_UI_FS_PATHS or NO_UI_EXT_RE.search(path) or NO_UI_MODULE_RE.search(path):
        return True
    return bool(DATA_RE.search(path) and not UI_DATA_RE.search(path))


def template_problem(body):
    """Condition 7b (tangentswarm #167): why body does not meet the one PR body template
    (tangentswarm.prbody: each heading by its exact name, and at least one step), naming each
    missing heading, or None. hr-gate's 7b row and the fast move both call this."""
    from . import prbody
    return prbody.problem(body)


def body_problem(paths, body, repo=None):
    """Why the PR body no longer meets the body conditions (7a: an image when the PR needs
    screenshots; 7b: the PR body template), or None. Cheap (no image probe): the promotion
    fast path runs it, because a body edit after the gate pass could remove the evidence
    (Codex on PR #26). The brief section never counts."""
    from .brief import strip_brief
    body = strip_brief(body)
    if needs_screenshots(paths, body, repo) and not image_urls(body):
        return 'no image in body (edited after the gate pass)'
    why = template_problem(body)
    if why:
        return f'{why} (edited after the gate pass)'
    found = status_lines(body)
    if found:
        return f"the body states where the PR stands (tangentswarm #130): {found[0][:120]}"
    return None


# tangentswarm #130: sentences that say where the PR stands. Two kinds:
#   _STATE: deploy or merge state ("not on staging yet", "merged into work", "is live on
#           staging").
#   _SERVES: a site and the commit it serves ("work.example.com serves a6024515",
#           ".deploy-sha is a6024515", "the .deploy-sha lacks the head"). A bare mention of
#           the marker ("open /.deploy-sha") is not status.
# There are no wording exemptions: a false match only costs the worker one rewording.
_W = r'(?:origin/)?(?:work|staging)\b'
_STATE = re.compile(
    r"\bnot\s+(?:yet\s+|currently\s+)?(?:(?:merged|deployed|live|served|pushed|landed)\s+)?(?:on|in|into|to|onto)\s+" + _W
    + r"|\b(?:is|are|was|were|been|now|already|got|went|currently|isn't|aren't|wasn't)\s+"
      r"(?:now\s+|already\s+|also\s+|not\s+|yet\s+|currently\s+)?(?:(?:merged|deployed|live|up|served|pushed|landed|running)\s+)?"
      r"(?:on|in|into|to|onto)\s+" + _W
    + r"|\b(?:merged|deployed|landed|pushed|shipped|rolled\s+out|went\s+live)\s+(?:in|into|to|onto|on)\s+" + _W
    + r"|\b(?:on|in)\s+(?:work|staging)\s+(?:now|yet|already)\b"
    + r"|\b(?:does\s+not|doesn't|do\s+not|don't)\s+(?:yet\s+)?(?:have|contain|include|serve)\s+"
      r"(?:this|my|our)\s+(?:branch|change|changes|pr|head|fix|commit)\b",
    re.I)
_SERVES = re.compile(
    r"\bserv(?:es|ing|ed)\s+(?:commit\s+|sha\s+|head\s+)?`?[0-9a-f]{7,40}\b"
    r"|\b[0-9a-f]{7,40}`?\s+(?:is|was)\s+(?:now\s+)?(?:served|deployed|live)\b"
    r"|(?:\.deploy-sha|\bdeploy[- ]sha)`?\s*(?:(?:is|was|=|:|reads|says|shows)\s*)?(?:(?:now|still)\s+)?"
    r"(?:(?:is|was|=|:|reads|says|shows)\s*)?`?[0-9a-f]{7,40}\b"
    r"|(?:\.deploy-sha|\bdeploy[- ]sha)`?\s+(?:(?:now|still)\s+)?(?:has|lacks|contains|includes|"
    r"does\s+not\s+(?:have|contain|include)|doesn't\s+(?:have|contain|include))\s+"
    r"(?:the|this|my|our)\s+(?:head|branch|change|changes|pr|fix|commit)\b",
    re.I)
_BLOCK = re.compile(r'^\s*(?:[-*+]\s|\d+[.)]\s|#|>|\||<)')  # a line that starts a new Markdown block
_QUOTE = re.compile(r'^\s*(?:>\s?)+')
_FENCE = re.compile(r'^\s*(?:(?:[-*+]|\d+[.)])\s+)?(`{3,}|~{3,})(.*)$')  # list items may indent it
# A sentence ends at . ! or ? (closing inline marks may follow: "**Not on staging yet.**"), or
# at a line break before a capital letter. A line that goes on in lower case ("is deployed\n
# to staging") is the same sentence: Markdown renders soft line breaks as one paragraph.
_CLOSERS = '*_~`\'")\\]'
_SENT_END = re.compile(r'(?:(?<=[.!?])|(?<=[.!?][' + _CLOSERS + r'])|(?<=[.!?][' + _CLOSERS + r']{2})'
                       r'|(?<=[.!?][' + _CLOSERS + r']{3}))\s+(?=\S)|(?<![,;:(\-])[ \t]*\n\s*(?=[A-Z])')


def is_status(sentence):
    """True when one sentence says where the PR stands (tangentswarm #130)."""
    sentence = ' '.join(sentence.split())  # a soft line break is a space
    sentence = re.sub(r'(?<!\w)[_*~]+|[_*~]+(?!\w)', ' ', sentence)  # _Merged_ is Merged; snake_case stays
    return bool(_SERVES.search(sentence) or _STATE.search(sentence))


def _paragraphs(text):
    """The Markdown paragraphs and list items of text, each one string. Code fences (also
    inside a blockquote) are not read: a fence closes only on a run of the same character,
    as long or longer, with nothing after it (CommonMark)."""
    paras, para, fence = [], [], None
    for line in text.split('\n'):
        m = _FENCE.match(_QUOTE.sub('', line))
        if fence is not None:
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence) and not m.group(2).strip():
                fence = None
            continue
        if m and not (m.group(1)[0] == '`' and '`' in m.group(2)):  # a backtick info string has no backtick
            fence = m.group(1)
        elif line.strip() and not _BLOCK.match(line):
            para.append(line)
            continue
        if para:
            paras.append('\n'.join(para))
        para = [line] if (not m and line.strip()) else []
    if para:
        paras.append('\n'.join(para))
    return paras


def status_lines(body):
    """The sentences of a PR body that say where the PR stands. The brief section and code
    fences never count. The swarm never edits the body (Michal via MethBot on PR #133,
    option A): it only flags them."""
    from .brief import strip_brief
    return [' '.join(x.split()) for p in _paragraphs(strip_brief(body)) for x in _SENT_END.split(p) if is_status(x)]


def status_text(n, found):
    """The relay that tells PR n's worker to remove the status sentences."""
    said = '; '.join(f'"{g[:160]}"' for g in found[:5])
    return (f"Coordinator: #{n} is held before Human Review: its PR body says where the PR stands: {said}. "
            f"{STATUS_RULE} Remove or reword those sentences in the PR body. Do not change code; "
            "push nothing, edit only the PR body.")


def check_status(n, body, repo, head='', dry=False, incident=None):
    """(ok, why) for the body rule of tangentswarm #130. Not ok when the body states where
    the PR stands: the caller holds hr-gate --apply and tells the worker. One incident per
    head. The body is never edited."""
    found = status_lines(body)
    if not found:
        return True, ''
    said = '; '.join(f'"{g[:160]}"' for g in found[:5])
    why = f"the body states where the PR stands (tangentswarm #130): {said}"
    if dry:
        return False, why
    if incident is None:
        from . import alerts
        incident = alerts.incident
    try:
        incident(f"pr-status:{repo}#{n}@{(head or '')[:12]}", f"{repo}#{n} PR body stated where the PR stands",
                 f"The body of {repo}#{n} said: {said}. Status text goes stale and contradicts the board.",
                 why="A worker wrote deploy or merge state into the PR body.",
                 fix="The swarm held hr-gate --apply and told the worker to remove it.",
                 prevent="Workers get STATUS_RULE: the body says only how to see the change (tangentswarm #130).")
    except Exception:
        pass  # a failed ticket must not change the verdict
    return False, why


def needs_screenshots(paths, body='', repo=None):
    """True when condition 7a applies: the PR changes a visible UI file: a file under web/,
    or a UI source file (UI_EXT_RE) under app/. A file in any other folder never counts,
    also a backend .mts file (tangentswarm #810, platform #1205: auth/store/*.mts). body
    does not change the result: a code-only body never exempts a web/ or app/ UI file, and
    without one there is nothing to exempt (Michal 2026-11-15, #519). Files with no visible
    UI (is_no_ui: test-only files, docs, data, protocol modules, also under web/) never count
    (tangentswarm #794, #834), so a PR with only such files is waived with no override. One
    file that can be visible UI is enough to need screenshots. repo: owner/repo of the PR, for
    its no-UI globs (no_ui_globs, tangentswarm #1063); hr-gate passes none: the main repo."""
    globs = no_ui_globs(repo)
    return any(p.startswith(UI_PREFIXES) and not is_no_ui(p, globs)
               and (p.startswith('web/') or UI_EXT_RE.search(p)) for p in paths)


def check_images(body, repo, exists, pr=None):
    """(ok, why) for condition 7a. exists(path) -> bool says if a file is on swarm-shots.
    Only user-attachments and swarm-shots URLs pass; no URL is fetched (tangentswarm #190).
    tangentswarm #938: a body with no image passes when Michal or the board's owner bot waived
    the screenshots of this PR, on this head or an older one (shotswaiver). A waiver never
    passes an image on an outside host. pr: hr-gate's PR read. hr-gate calls this with no pr,
    so it is found in the caller's frame (body_pr)."""
    urls = image_urls(body)
    if not urls:
        pr = pr if pr is not None else body_pr(body)
        if pr and pr.get('number'):
            from . import shotswaiver
            who = shotswaiver.waiver(repo, pr['number'], pr)
            if who:
                return True, f'screenshots waived for this PR by {who} (tangentswarm #938)'
        return False, 'no image in body'
    bad = []
    for u in urls:
        if not u.lower().startswith('https://'):
            bad.append(f"{u[:60]} is not an absolute https URL (a relative name never renders)")
        elif _ATTACH.fullmatch(u):
            continue
        elif shots_path(u, repo) is not None:
            if not exists(shots_path(u, repo)):
                bad.append(f"{u[:80]} is not on the {SHOTS_BRANCH} branch")
        elif u.startswith('https://github.com/user-attachments/'):
            bad.append(f"{u[:80]} is not a whole github.com/user-attachments/assets/<id> URL")
        else:
            bad.append(f"{u[:80]} is on an outside host: use a github.com/user-attachments/assets/... "
                       f"upload or the {SHOTS_BRANCH} branch of {repo}, never an outside image host")
    if bad:
        return False, f"{len(bad)} of {len(urls)} image(s) are not allowed: " + '; '.join(bad[:3])
    return True, f"{len(urls)} image(s), all user-attachments or {SHOTS_BRANCH}"


MARKER_GREP = ['grep', '-l', '--all-match', '-e', '^<<<<<<< ', '-e', '^>>>>>>> ']  # git grep args


# tangentswarm #602: the Merging place reads this text in a gate wait to rerun the failed Redeploy once
REDEPLOY_FAILED = 'the latest work Redeploy run failed'
REDEPLOY_RED = ('failure', 'timed_out', 'startup_failure')


def work_problem(marker_files, redeploy=None):
    """Why origin/work is broken, or None. marker_files: files with both <<<<<<< and >>>>>>>
    lines (git <MARKER_GREP> origin/work). redeploy: the latest work Redeploy run
    {sha, status, conclusion} or None. Only a FAILED run counts (skipped is the webhook mode)."""
    if marker_files:
        more = f" and {len(marker_files) - 3} more" if len(marker_files) > 3 else ''
        return f"origin/work has conflict markers in {', '.join(marker_files[:3])}{more}"
    if redeploy and (redeploy.get('conclusion') or '').lower() in REDEPLOY_RED:
        return f"{REDEPLOY_FAILED} (work {(redeploy.get('sha') or '')[:8]})"
    return None


def check_served(paths, entering, static_sha, has_head, err=None, tips=(), contains=None, work_bad=None):
    """(ok, why) for condition 6. has_head(sha) -> bool: the deployed commit contains the head.
    entering: the card is not already in Human Review (strict). Else lenient (a re-gate).
    tips: [(name, sha)] the stack tips condition 9 picked (a <branch>-premerge preview branch). The staging pull
    merges that tip into work, not the plain head, so a deployed commit that contains the
    tip serves the PR. contains(tip_sha, static_sha) -> bool checks it.
    work_bad: work_problem()'s reason; it fails entry before any SHA check."""
    if not any(SERVED_RE.search(p) for p in paths):
        return True, 'n/a (no served files: web/, api/, app/)'
    if work_bad:
        return (False, work_bad) if entering else (True, 'lenient re-gate: ' + work_bad)
    if err or not static_sha:
        why = f"cannot read the static .deploy-sha ({err or 'empty'})"
        return (False, why) if entering else (True, 'lenient re-gate: ' + why)
    if has_head(static_sha):
        return True, f"static .deploy-sha {static_sha[:8]} contains the head"
    for name, sha in tips:
        if sha and contains and contains(sha, static_sha):
            return True, f"static .deploy-sha {static_sha[:8]} contains {name} {sha[:8]} (the tip condition 9 picked)"
    why = f"static .deploy-sha {static_sha[:8]} LACKS the head: staging does not serve it yet"
    return (False, why) if entering else (True, 'lenient re-gate: ' + why)


def _milestone_match(word, title):
    return re.search(r'(?<![A-Za-z0-9])' + re.escape(word) + r'(?![A-Za-z0-9])', title or '', re.I) is not None


def priority_site(milestones=(), cfg=None):
    """The site key of a PR's priority staging site (tangentswarm #116). milestones: the
    titles of the PR's milestone and of the issues it closes. The first title that holds a
    configured milestone word (case-insensitive, a whole word) picks its site; else the
    configured default ([staging] priority_default), or None: then every site is checked."""
    if cfg is None:
        from . import config
        cfg = config.get('staging', default={}) or {}
    table = cfg.get('priority') if isinstance(cfg.get('priority'), dict) else {}
    for title in milestones or ():
        for word, key in table.items():
            if _milestone_match(word, title):
                return key
    return cfg.get('priority_default') or None


def priority_host(milestones=(), cfg=None):
    """The host of the priority staging site ([staging] sites maps key -> host), or None when
    the config names no such site (then every site is checked, as before #116)."""
    if cfg is None:
        from . import config
        cfg = config.get('staging', default={}) or {}
    return (cfg.get('sites') or {}).get(priority_site(milestones, cfg))


def frozen_sites(cfg=None):
    """The site keys in [staging] frozen_sites, and their hosts, as one set (tangentswarm #1055).
    Read at call time, so a site that is unfrozen is checked again. A value that is not a list
    of names freezes nothing: a typo never turns a lag check off."""
    if cfg is None:
        from . import config
        cfg = config.get('staging', default={}) or {}
    keys = cfg.get('frozen_sites')
    if not isinstance(keys, (list, tuple)) or not all(isinstance(k, str) for k in keys):
        return set()
    hosts = cfg.get('sites') or {}
    return set(keys) | {hosts[k] for k in keys if k in hosts}


def active_sites(sites, names, frozen=None):
    """The sites that are not frozen (tangentswarm #1055). names(site): its key and/or host. When
    every site is frozen, all of them come back: nothing then shows that a PR is deployed, so
    a gate must not pass for lack of a site to check."""
    frozen = frozen_sites() if frozen is None else frozen
    return [s for s in sites if not frozen.intersection(names(s))] or list(sites)


_DEFAULT = object()


def check_served_sites(paths, entering, sites, has_head, tips=(), contains=None, work_bad=None, priority=_DEFAULT):
    """(ok, why) for condition 6. sites: [(host, static_sha, err)].

    tangentswarm #116: only the PR's priority site (host `priority`; by default the configured
    default priority site, see priority_host) must serve the head (or the preview tip condition 9
    picked). The other sites roll out in the background: a lag there is named after
    "rolling out", never a failure. When the priority host is not among `sites` (or the
    config names none), EVERY site must serve it (platform #493, the rule before #116).
    tangentswarm #1055: a frozen site is skipped (active_sites). When the priority site is
    frozen, every active site must serve the head, and the reason names the conflict.
    A re-gate (not entering) stays lenient, and names the sites that lag."""
    if not any(SERVED_RE.search(p) for p in paths):
        return True, 'n/a (no served files: web/, api/, app/)'
    if work_bad:
        return (False, work_bad) if entering else (True, 'lenient re-gate: ' + work_bad)
    if not sites:
        return (False, 'no staging site to check') if entering else (True, 'lenient re-gate: no staging site')
    if priority is _DEFAULT:
        try:
            priority = priority_host()
        except Exception:
            priority = None
    frozen = frozen_sites()
    conflict = (f"; config conflict: the priority site {priority} is in [staging] frozen_sites"
                if priority in frozen else '')
    active = active_sites(sites, lambda s: (s[0],), frozen)
    if not conflict and any(s[0] in frozen for s in active):
        conflict = '; config conflict: every site to check is in [staging] frozen_sites'
    sites = active
    lag = 'lenient re-gate: '
    res = [(host, *check_served(paths, entering, sha, has_head, err, tips, contains)) for host, sha, err in sites]
    first = [r for r in res if r[0] == priority] if priority else []
    rest = [r for r in res if r not in first] if first else []
    must = first or res
    bad = [f"{h}: {w[len(lag):] if w.startswith(lag) else w}" for h, ok, w in must if not ok or w.startswith(lag)]
    behind = [h for h, ok, w in rest if not ok or w.startswith(lag)]
    roll = f"; rolling out (not blocking): {', '.join(behind)}" if behind else ''
    if bad:
        why = (f"the priority site does not serve it: {bad[0]}" if first else
               f"{len(bad)} of {len(res)} staging sites do not serve it: " + '; '.join(bad)) + roll + conflict
        return (False, why) if entering else (True, lag + why)
    if first:
        h, _, w = first[0]
        return True, f"the priority site serves it: {h}: {w}" + roll + conflict
    return True, f"all {len(res)} staging sites serve it: " + '; '.join(f"{h}: {w}" for h, _, w in res) + conflict


# Condition 4. tangentswarm #154 (Michal 2026-12-01): condition 4 runs the MinBot check
# itself (advance.minbot_check, the same function as the MinBot step) on the PR's current
# head. It no longer looks for a "MinBot pass" comment that names the head: platform #613,
# fixed in place in Ready on head f89bf1d8, had clean Codex and green CI but no comment, and
# every fill dropped it. A sha that is not the PR head (the preview tip condition 9 picked, or
# the plain parent of a stacked tip) is not the head Codex reviewed, so for it the old
# comment ("### MinBot pass" with "Commit: `<sha>`", or "### MinBot pass on <sha>") is
# still read; the MinBot step posts no new ones.
MINBOT_LOGIN = localcfg.MINBOT_LOGIN
_PASS_TITLE = re.compile(r'^\s*###\s*MinBot pass\b')
_HEX = re.compile(r'\b[0-9a-f]{8,40}\b')


def minbot_pass(comments, shas, pr=None, gql=None, check=None):
    """(ok, why) for condition 4. shas: [(label, sha)] such as [('head', H)] or the preview tip.
    pr: hr-gate's PR read. hr-gate calls minbot_pass(pr["comments"]["nodes"], shas) with
    no pr, so it is found in the caller's frame (caller_pr). When a sha is the PR head,
    the result is the MinBot check on that head (check, default head_check). Else a MinBot
    pass comment must name one of the shas (8 or more hex characters of it)."""
    pr = pr if pr is not None else caller_pr(comments)
    head = (pr or {}).get('headRefOid') or ''
    for label, sha in shas:
        if head and sha == head:
            return (check or head_check)(pr, head, label, gql=gql)
    for c in reversed(list(comments or [])):
        login = ((c.get('author') or {}).get('login') or '').replace('[bot]', '').lower()
        body = c.get('body') or ''
        if login != MINBOT_LOGIN or not _PASS_TITLE.match(body):
            continue
        named = _HEX.findall(body)
        for label, sha in shas:
            if sha and any(sha.startswith(t) for t in named):
                return True, f"MinBot pass comment names {label} {sha[:8]}"
    want = ', '.join(f"{label} {sha[:8]}" for label, sha in shas if sha)
    return False, f"no MinBot pass comment names {want}"


CI_WAIT_WORDS = ('IN_PROGRESS', 'QUEUED', 'PENDING', 'WAITING', 'REQUESTED', 'no Linux GitHub checks')
CI_RUNNING = 'CI is still running'  # advance.ci_problem's text for a job that is not done yet


def ci_wait(name, why):
    """True when hr-gate row (name, why) fails only because CI on the head is not done yet:
    a wait, not a fail. Row 5 with a running state word and no FAILURE, or (tangentswarm
    #154, Codex on PR #169) row 4, the MinBot check, failing on its last fact "CI is still
    running", or (tangentswarm #889) on the short wait for the review that Codex starts when a
    draft is marked ready (readyreview). The one rule for flow.gate_verdict (wait, not a dropped pull) and
    tick.gate_reasons (not a judgment reason)."""
    why = why or ''
    if name.startswith('5 '):
        return 'FAILURE' not in why.upper() and any(w.upper() in why.upper() for w in CI_WAIT_WORDS)
    if name.startswith('4 '):
        from . import readyreview
        return CI_RUNNING in why or readyreview.WHY in why
    return False


def caller_pr(comments, depth=4):
    """The PR read whose comments list IS comments (the same object), from a caller's local
    "pr" (hr-gate's _evaluate and evaluate), or None. hr-gate lives in ~/bin and passes only
    the comments; the identity test means no other dict is ever taken for it."""
    if comments is None:
        return None
    return _frame_pr(lambda pr, v: ((pr.get('comments') or {}).get('nodes')) is comments, depth)


def body_pr(body, depth=4):
    """The PR read whose body check_images got (tangentswarm #938), or None: the local "pr" of
    the caller whose local "body" IS body (hr-gate's _evaluate cuts the brief section out of
    pr["body"], so the PR's own text can be another string)."""
    if body is None:
        return None
    return _frame_pr(lambda pr, v: v.get('body') is body, depth)


def _frame_pr(is_it, depth):
    """The local dict "pr" of the nearest frame above the caller's caller with is_it(pr, locals)."""
    import sys
    f = sys._getframe(3)
    for _ in range(depth):
        if f is None:
            break
        pr = f.f_locals.get('pr')
        if isinstance(pr, dict) and is_it(pr, f.f_locals):
            return pr
        f = f.f_back
    return None


def _gql(q, **v):
    """One GraphQL read through gh (gqlmeter counts it), for head_check outside swarm-advance."""
    from . import gqlmeter, proc
    return gqlmeter.call(lambda *a, check=False: proc.sh(*a, check=check, who='hr-gate'), q, v)


def head_check(pr, head, label='head', gql=None):
    """(ok, why): advance.minbot_check on a fresh codex_details read of the PR (it has the
    thread commits and the linked issues' last comments, which hr-gate's read lacks) and the
    check runs of the head. A read that fails is a fail, with its reason."""
    from . import advance
    n = pr.get('number')
    try:
        d = advance.codex_details(gql or _gql, n)
        fail = advance.minbot_check(d, head, gql=gql or _gql)
    except Exception as e:
        return False, f"MinBot check on {label} {head[:8]} could not run: {type(e).__name__}: {str(e)[:120]}"
    if fail:
        return False, f"MinBot check on {label} {head[:8]}: {fail[1]}"
    return True, advance.minbot_facts(head)


HUMAN = localcfg.HUMAN_LOGIN
# tangentswarm #500: a comment with a swarm marker (<!-- swarm-... -->) is the swarm's own,
# also when it goes out under the tangentstorm login: the Codex carry-forward note
# (<!-- swarm-codex-carry {...} -->, #162), the needs-input question (<!-- swarm-needs-input -->)
# and every later marked note. GitHub does not show an HTML comment, so Michal never types one.
SWARM_MARK_RE = re.compile(r'<!--\s*swarm-[a-z0-9][a-z0-9-]*\b.*?-->', re.S)


def swarm_marked(body):
    """True when body carries a swarm marker: a closed HTML comment that starts with "swarm-"."""
    return bool(SWARM_MARK_RE.search(body or ''))


def later_requests(pr):
    """Condition 8 (as hr-gate evaluate): [(kind, time)] of each tangentstorm comment, review
    with a body, review comment or review-thread comment newer than the head's commit date,
    except "@codex review", a MinBot pass, a Ready sweep note (readysweep.is_note,
    tangentswarm #441) and any comment with a swarm marker (swarm_marked, tangentswarm #500:
    the Codex carry-forward note, the needs-input question). [] when none, or when the read has no commit
    date (then hr-gate's own row decides). tangentswarm #136 (Codex on PR #138): Ready does
    not prove it, so the fast Ready -> Merging move checks it from the fresh PR read."""
    from datetime import datetime

    def ts(s):
        try:
            return datetime.fromisoformat(str(s).replace('Z', '+00:00'))
        except ValueError:
            return None

    def human(node):
        return localcfg.is_human(((node or {}).get('author') or {}).get('login'))

    def codex_only(body):
        from .readysweep import is_note  # tangentswarm #441: the Ready sweep's own note
        b = (body or '').strip()
        return b.lower() == '@codex review' or b.startswith('### MinBot pass on ') or is_note(b) or swarm_marked(b)
    commits = (pr.get('commits') or {}).get('nodes') or []
    head = ts(((commits[-1] if commits else {}).get('commit') or {}).get('committedDate') or '')
    if head is None:
        return None
    out = set()

    def check(kind, node, when_key='createdAt', need_body=False):
        when = ts(node.get(when_key) or '')
        body = node.get('body')
        if not human(node) or when is None or when <= head or codex_only(body):
            return
        if need_body and not (body or '').strip():
            return
        out.add((kind, when))
    for c in (pr.get('comments') or {}).get('nodes') or []:
        check('comment', c)
    for r in (pr.get('reviews') or {}).get('nodes') or []:
        check('review', r, 'submittedAt', need_body=True)
        for rc in (r.get('comments') or {}).get('nodes') or []:
            check('review comment', rc)
    for t in (pr.get('reviewThreads') or {}).get('nodes') or []:
        for rc in (t.get('comments') or {}).get('nodes') or []:
            check('review comment', rc)
    return sorted(out, key=lambda x: x[1], reverse=True)


ROW8 = '8 '


def row8(rows, pr):
    """hr-gate's rows with row 8 corrected (tangentswarm #441). The live hr-gate counts every
    tangentstorm comment after the head, so a Ready sweep note posted as tangentstorm (before
    the sweep posted as minbot) failed row 8 as if Michal asked for a change (platform #733).
    A failed row 8 passes when later_requests, which skips the swarm's own notes, finds no
    request on the same PR read. A read with no head commit date, or a real request, keeps
    hr-gate's row. A row that passes is never changed."""
    out = []
    for name, ok, why in rows:
        if name.startswith(ROW8) and not ok and later_requests(pr) == []:
            ok, why = True, f"no later {HUMAN} request after the head (swarm notes skipped; hr-gate: {why})"
        out.append((name, ok, why))
    return out
