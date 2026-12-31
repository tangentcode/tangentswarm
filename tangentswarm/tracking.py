"""Tracking-only boards: the swarm shows the cards and does not work on them (tangentswarm #1017).

A [[boards]] entry with tracking_only = true tracks work that is done outside the swarm (the vid
board: videos made live with Claude in Minavo). Its cards are issues. "Active" there means that
somebody outside the swarm works on the card now. It is no approval for the launcher and no stall.

The rule, for each card of such a board (alone):

  no `swarm` label     the swarm leaves the card alone: no launch, no worker, no worktree, no
                       branch, no PR, no card move by a gate or a sweep, no merge, no check that
                       reports it, and no wake of a bot
  the `swarm` label    the card is opted in: it is handled as on any other board

A PR is opted in when it has the label, or an issue that it closes has it. The label is read when
the swarm acts, so a card goes back to tracking-only when the label is removed. A worker that runs
already is not stopped.

What still runs for each card: the board sync (a new issue gets its card in Triage, a closed issue
goes to Done or Canceled) and the status page.

A label can go away while a run waits. So it is read again right before each action. The check sits
where all callers meet: each try of board.move_card, codexrounds.ask, board.pr_card (the last read
before an action), tslaunch.make, the merges, and blocked._act_item. A list of labels that was cut never decides that a card is
not opted in (seen_alone). Codex on PR #1034.

A failed read raises: the caller does nothing, and its next pass tries again. A board without the
flag costs no read.
"""
from . import blockers

LABEL = 'swarm'


class TrackingOnly(blockers.Blocked):
    """The card is on a tracking-only board and has no `swarm` label: nothing was made. A kind of
    Blocked, so each launch path handles it the same way: no worker, no failure to retry."""


def _names(node):
    return [(x or {}).get('name') for x in ((node or {}).get('labels') or {}).get('nodes') or []]


def opted_in(labels):
    """True when the label names have the opt-in label (any case)."""
    return any(str(x or '').strip().lower() == LABEL for x in labels or ())


def alone(b, labels):
    """True when the swarm leaves a card of board b with these labels alone. Pure. For a PR,
    labels must also have the labels of the issues that it closes."""
    return bool(getattr(b, 'tracking_only', False)) and not opted_in(labels)


_FIELDS = """__typename
 ...on Issue{number repository{nameWithOwner} labels(first:100){nodes{name}}}
 ...on PullRequest{number repository{nameWithOwner} labels(first:100){nodes{name}}
  closingIssuesReferences(first:20){pageInfo{hasNextPage} nodes{labels(first:100){nodes{name}}}}}"""
CARD_Q = """query($owner:String!,$name:String!,$n:Int!){repository(owner:$owner,name:$name){
 issueOrPullRequest(number:$n){%s}}}""" % _FIELDS
NODE_Q = 'query($id:ID!){node(id:$id){%s}}' % _FIELDS
ITEM_Q = 'query($id:ID!){node(id:$id){...on ProjectV2Item{content{%s}}}}' % _FIELDS


def labels_of(node):
    """The label names of an issue or PR node, and of the issues that a PR closes."""
    refs = ((node or {}).get('closingIssuesReferences') or {}).get('nodes') or []
    return [x for c in [node, *refs] for x in _names(c)]


def _node_alone(gql, b, node, repo=None, n=None):
    """alone() of a node that _FIELDS read. A PR with more closing issues than one page holds is
    read again, every page, before it counts as not opted in (Codex on PR #1034)."""
    if not alone(b, labels_of(node)):
        return False
    refs = (node or {}).get('closingIssuesReferences') or {}
    if not (refs.get('pageInfo') or {}).get('hasNextPage'):
        return True
    from . import boards
    repo = repo or (node.get('repository') or {}).get('nameWithOwner')
    return alone(b, boards.read_review_labels(gql, repo, n or node['number']))


def seen_alone(gql, b, repo, n, labels, complete):
    """alone() of a card whose labels came with another read. A read that did not hold every label
    (complete False) can only show that the card is opted in: else its labels are read now."""
    return alone(b, labels) and (bool(complete) or read_alone(gql, b, repo, n))


def read_alone(gql, b, repo, n):
    """alone() of issue or PR repo#n on board b, with its labels read now. An item that is not
    found is left alone. No read on a board without the flag."""
    if not getattr(b, 'tracking_only', False):
        return False
    owner, name = repo.split('/', 1)
    d = gql(CARD_Q, owner=owner, name=name, n=int(n))
    return _node_alone(gql, b, ((d or {}).get('repository') or {}).get('issueOrPullRequest'), repo, n)


def node_alone(gql, b, node):
    """read_alone() of the issue or PR with this node id."""
    if not getattr(b, 'tracking_only', False):
        return False
    return _node_alone(gql, b, (gql(NODE_Q, id=node) or {}).get('node'))


def item_alone(gql, b, item):
    """read_alone() of the card with this project item id."""
    if not getattr(b, 'tracking_only', False):
        return False
    return _node_alone(gql, b, ((gql(ITEM_Q, id=item) or {}).get('node') or {}).get('content'))


def why(b, repo, n):
    return (f"{repo}#{n} is on the tracking-only board {b.number} and has no `{LABEL}` label: "
            "the swarm leaves it alone")


def check(gql, b, repo, n):
    """Raise TrackingOnly when the swarm leaves repo#n alone. The labels are read now."""
    if read_alone(gql, b, repo, n):
        raise TrackingOnly(why(b, repo, n))
