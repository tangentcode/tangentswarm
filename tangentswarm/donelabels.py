"""The fast-track, blocked and slow-track labels end at Done (tangentswarm #787).

Michal (2026-12-20 1:51 PM ET): "Let's remove the FastTrack label after it gets into done.
Also, make sure blocked and slow track removed once it gets into done."

An item is done when it is a merged pull request, or an issue closed as completed. Such an
item loses each label that DONE_LABEL_RE matches (any case; "fast track", "fast_track" and
"fasttrack" too). An open item, a closed unmerged PR and an issue closed as not planned or
as a duplicate keep their labels.

drop() reads the item (one GraphQL query) right before it removes a label, so a late or repeated
event, or an item that was reopened since, removes nothing (AGENTS.md classes 1 and 5).
The removal is a REST DELETE (its own quota). It is idempotent: a label that is already
gone is a 404, and the read after the removal decides. Callers: the merge and the issue-close handlers and the Done move of a card
(webhook.Executor.drop_done_labels), and the column sweep for an event that was lost
(colsweep.run).
"""
import re
from urllib.parse import quote

# tangentswarm #1030 (methodology #456): `cloud` and an old agent:<name> label end at Done too. The
# Agent field of the card stays: it is the record of who did the work.
DONE_LABEL_RE = re.compile(r'^\s*(fast[- _]?track|slow[- _]?track|blocked|cloud|agent:.+?)\s*$', re.I)


def done_labels(names):
    """The names in names that end at Done, in their own spelling."""
    return [x for x in names or () if DONE_LABEL_RE.match(x or '')]


ISSUE, PR = 'issue', 'pr'


def finished(node, kind):
    """True when the GraphQL node (ISSUE_Q or PR_Q) of kind ISSUE or PR is done: a merged PR,
    or an issue closed as completed. A closed issue with no state reason counts as completed
    (GitHub's default for a close)."""
    node = node or {}
    if kind == PR:
        return bool(node.get('merged'))
    if node.get('state') != 'CLOSED':
        return False
    return str(node.get('stateReason') or 'COMPLETED').upper() == 'COMPLETED'


_Q = """query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){
 %s(number:$n){%s labels(first:100){nodes{name}}}}}"""
ISSUE_Q = _Q % ('issue', 'state stateReason')
PR_Q = _Q % ('pullRequest', 'state merged')


def read(gql, repo, n, kind):
    """The issue (kind ISSUE) or PR (kind PR) node of repo#n now ({} when gone). A failed read
    raises."""
    owner, name = repo.split('/', 1)
    key = 'pullRequest' if kind == PR else 'issue'
    d = gql(PR_Q if kind == PR else ISSUE_Q, owner=owner, name=name, n=int(n))
    return ((d or {}).get('repository') or {}).get(key) or {}


def _names(node):
    return [(x or {}).get('name') or '' for x in ((node or {}).get('labels') or {}).get('nodes') or []]


def _state(node, kind):
    if node.get('state') != 'CLOSED':
        return str(node.get('state') or 'not found').lower()
    if kind == PR:
        return 'closed, not merged'
    return f"closed as {str(node.get('stateReason') or '').lower().replace('_', ' ')}"


def drop(gql, sh, repo, n, kind):
    """Remove the Done labels of repo#n (kind ISSUE or PR) when it is done now. Returns (removed, why):
    removed lists the label names that are gone; why says why nothing was removed (or '').
    A failed read raises. A removal that failed and left the label on raises its error, so a
    caller can hold a rate-limited delivery for the replay; the next call tries again."""
    node = read(gql, repo, n, kind)
    if not finished(node, kind):
        return [], f"{repo}#{int(n)} is {_state(node, kind)}: labels kept"
    want = done_labels(_names(node))
    if not want:
        return [], ''
    errs = {}
    for name in want:
        try:
            sh(['gh', 'api', '-X', 'DELETE', f"repos/{repo}/issues/{int(n)}/labels/{quote(name, safe='')}"])
        except Exception as e:  # a 404 (gone meanwhile) or a real failure: the read below decides
            errs[name] = e
    if not errs:
        return want, ''
    still = set(_names(read(gql, repo, n, kind)))
    failed = [x for x in errs if x in still]
    if failed:
        raise errs[failed[0]]
    return want, ''
