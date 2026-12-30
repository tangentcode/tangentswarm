"""Board events as small operations, folded into the kept items of a board (tangentswarm #902).

boards.py keeps the open PR cards of each board in a file, and p6merge.py keeps the open
issues. Before #902 each webhook delivery marked them old, and the next reader read the whole
board again. Now a delivery becomes operations (ops_for) in the journal of the board's file, and
a reader folds the operations after its own place into what it holds (fold). This module has no
file and no GitHub access.

An item (a "rec") is the GraphQL project item as the board read gave it:
{'id', 'updatedAt', 'fieldValueByName', 'content'}, and what the fold adds: 'st' (field -> the
GitHub time of the newest event applied), 'own' (the column is from a swarm move whose webhook
did not come yet), 'cg' (the generation of the last column event of the item), and 'seen' and
'ordered' (its place in the board order: see _order).

Rules:

- The order is GitHub's time (updated_at), per field, never the arrival. An older event changes
  nothing. The board read's own updatedAt is the start time of each field.
- Two different values with the same time (GitHub has whole seconds) cannot be ordered, and some
  events do not say the new data (a new card, a body edit that changes the closing issues). Such
  an item is named in the result, and the reader reads that ONE item, not the board.
- A delivery with no time or no number cannot be placed at all: the operation is 'dirty', and the
  reader reads the board.
"""
from . import board

PR, ISSUE = 'PullRequest', 'Issue'
DIRTY = {'op': 'dirty'}


def _labels(node):
    return {'pageInfo': {'hasNextPage': False},
            'nodes': [{'name': x['name']} for x in node.get('labels') or [] if x.get('name')]}


def _milestone(node):
    m = node.get('milestone')
    return {'title': m.get('title'), 'dueOn': m.get('due_on')} if isinstance(m, dict) and m.get('title') else None


def ops_for(event, p, b):
    """The operations of delivery (event, p) for board b. [] when it changes nothing that a
    reader keeps."""
    p = p or {}
    action = p.get('action')
    if event == 'projects_v2_item':
        return _item_ops(action, p, b)
    if event not in ('pull_request', 'issues'):
        return []
    node = p.get('pull_request' if event == 'pull_request' else 'issue') or {}
    repo, n, at = (p.get('repository') or {}).get('full_name'), node.get('number'), node.get('updated_at')
    if not (action and repo and n and at):
        return [DIRTY]
    who = {'repo': repo, 'n': n, 'at': at}
    if action in ('labeled', 'unlabeled'):
        put = {'labels': _labels(node)}
    elif action in ('milestoned', 'demilestoned'):
        put = {'milestone': _milestone(node)}
    elif event == 'issues':
        if action in ('closed', 'deleted', 'transferred'):
            return [dict(who, op='issue-gone')]
        if action == 'reopened':
            return [dict(who, op='issue-back')]
        put = {'title': node.get('title') or ''} if action == 'edited' else None
        if put and 'body' in (p.get('changes') or {}):  # tangentswarm #982: is it a plan now?
            put['body'] = node.get('body') or ''
    elif action == 'closed':
        return [dict(who, op='pr-gone')]
    elif action == 'reopened':
        return [dict(who, op='pr-read')]
    elif action == 'synchronize':
        put = {'headRefOid': (node.get('head') or {}).get('sha')}
        if not put['headRefOid']:
            return [dict(who, op='pr-read')]
        who['before'] = p.get('before')
    elif action in ('converted_to_draft', 'ready_for_review'):
        put = {'isDraft': action == 'converted_to_draft'}
    elif action == 'edited':
        ch = p.get('changes')
        # a body edit can add or drop "Fixes #N": only GitHub knows the closing issues
        put = None
        if not isinstance(ch, dict) or 'body' in ch or not ch:
            return [dict(who, op='pr-read')]
    else:
        put = None
    return [dict(who, op='pr' if event == 'pull_request' else 'issue', set=put)] if put else []


def _item_ops(action, p, b):
    it = p.get('projects_v2_item') or {}
    item, at, kind = it.get('node_id'), it.get('updated_at'), it.get('content_type')
    if not (action and item and at):
        return [DIRTY]
    who = {'item': item, 'type': kind, 'at': at}
    if action in ('deleted', 'archived'):
        return [dict(who, op='item-gone')]
    if action in ('created', 'converted', 'restored'):
        return [dict(who, op='item-read', new=action == 'created')]
    if action == 'reordered':
        ch = (p.get('changes') or {}).get('previous_projects_v2_item_node_id')
        return [dict(who, op='order', after=ch.get('to'))] if isinstance(ch, dict) and 'to' in ch else [DIRTY]
    if action != 'edited':
        return []
    ch = (p.get('changes') or {}).get('field_value') or {}
    if ch.get('field_type') == 'linked_pull_requests':
        return [dict(who, op='linked')]  # an issue got or lost a closing PR; the event does not say which
    if ch.get('field_name') == 'Agent':  # tangentswarm #1030: it picks the worker of a Backlog card
        return [dict(who, op='item-read')]
    if not (ch.get('field_node_id') == b.status_field if ch.get('field_node_id') else ch.get('field_name') == 'Status'):
        return []
    if 'to' not in ch:
        return [dict(who, op='item-read')]
    op = dict(who, op='col', to=_value(ch['to']))
    if 'from' in ch:
        op['frm'] = _value(ch['from'])
    return [op]


def _value(v):
    """A webhook Status value as the GraphQL shape, or None (no Status)."""
    return {'name': v.get('name'), 'optionId': v.get('id')} if isinstance(v, dict) and (v.get('id') or v.get('name')) \
        else None


def own_move(item, to, since):
    """A move the swarm made: to is the GraphQL Status value; since is the generation of the
    board's file before the move was sent to GitHub."""
    return {'op': 'own', 'item': item, 'to': to, 'since': since}


def _refs(rec):
    return [i for i in (((rec.get('content') or {}).get('closingIssuesReferences')) or {}).get('nodes') or [] if i]


def is_content(c, op):
    return c.get('number') == op['n'] and \
        ((c.get('repository') or {}).get('nameWithOwner') or '').lower() == op['repo'].lower()


def closes(recs, op):
    """True when a kept PR closes the issue of op (in any repo)."""
    return any(is_content(i, op) for rec in recs.values() for i in _refs(rec))


def _put(node, st, field, value, at, base, before=None):
    """Set one field of node when the event at `at` is newer. False: the order cannot be known."""
    mine = st.get(field) or base
    if mine and at < mine:
        return True
    if node.get(field) != value and mine == at and not (before and node.get(field) == before):
        return False
    node[field] = value
    st[field] = at
    return True


def _names(conn):
    return sorted(x.get('name') or '' for x in (conn or {}).get('nodes') or [])


def _put_fields(node, st, op, base):
    ok = True
    for field, value in op['set'].items():
        if field == 'labels' and _names(node.get('labels')) == _names(value) and \
                not ((node.get('labels') or {}).get('pageInfo') or {}).get('hasNextPage'):
            value = node['labels']  # the same labels in another order are no change
        ok = _put(node, st, field, value, op['at'], base, op.get('before')) and ok
    return ok


def _col(rec, op):
    """Apply one Status event. False: the order cannot be known."""
    st = rec.setdefault('st', {})
    mine, at = st.get('col') or rec.get('updatedAt'), op['at']
    if mine and at < mine:
        return True
    cur, to = board.column(rec.get('fieldValueByName')), board.column(op['to'])
    left = 'frm' in op and board.column(op['frm']) == cur
    if cur != to and not left and (rec.get('own') or mine == at):
        return False
    rec['fieldValueByName'] = op['to']
    st['col'] = at
    rec.pop('own', None)
    return True


def fold(recs, ops, kind):
    """Fold ops (each with its generation 'g') into recs ({item id: rec}, in board order) of
    content kind (PR or ISSUE), in place. Returns (ok, items, prs): ok False when the board must
    be read; items and prs ((repo, number)) are what must be read alone."""
    items, prs = [], []

    def ask(item):
        if item not in items:
            items.append(item)
    for op in ops:
        what = op['op']
        if what == 'dirty' or (what == 'issue-back' and kind == ISSUE):  # its item id is not known
            return False, [], []
        if op.get('item'):
            item = op['item']
            rec = recs.get(item)
            other = op.get('type') and op['type'] != kind
            if what == 'linked':
                if kind == PR:
                    for x in recs:
                        ask(x)
            elif rec is None:
                # a swarm move of an item that is not kept: its webhook, which says the type, brings it
                if not other and what in ('col', 'item-read'):
                    ask(item)
            elif what == 'item-gone':
                if not (rec.get('updatedAt') and op['at'] < rec['updatedAt']):
                    del recs[item]
            elif what == 'item-read':
                if not op.get('new'):
                    ask(item)
            elif what == 'col':
                if not _col(rec, op):
                    ask(item)
                rec['cg'] = op['g']
            elif what == 'own':
                if board.column(rec.get('fieldValueByName')) != board.column(op['to']):
                    if rec.get('cg', 0) > op['since']:
                        ask(item)  # a webhook of this card came while the move ran: which is newer?
                    else:
                        rec['fieldValueByName'], rec['own'] = op['to'], True
            elif what == 'order':
                if not _order(recs, item, op):
                    return False, [], []
            continue
        if what.startswith('issue') and kind == PR:
            if what == 'issue' and 'title' not in op['set']:  # a PR card has no issue title
                for item, rec in recs.items():
                    for i in _refs(rec):
                        if is_content(i, op) and not _put_fields(i, i.setdefault('st', {}), op, i.get('updatedAt')):
                            ask(item)
            continue
        if what.startswith('pr') != (kind == PR):
            continue
        item = next((x for x, rec in recs.items() if is_content(rec.get('content') or {}, op)), None)
        if item is None:
            if what == 'pr-read' and (op['repo'], op['n']) not in prs:
                prs.append((op['repo'], op['n']))
            continue  # not on the board, or closed: its own item event brings it
        c = recs[item]['content']
        if what in ('pr-gone', 'issue-gone'):
            if not (c.get('updatedAt') and op['at'] < c['updatedAt']):
                del recs[item]
        elif what == 'pr-read':
            ask(item)
        else:
            head = c.get('headRefOid')
            if not _put_fields(c, recs[item].setdefault('st', {}), op, c.get('updatedAt')):
                ask(item)
            if c.get('headRefOid') != head:
                c['mergeable'] = 'UNKNOWN'  # GitHub computes it again for a new head
    # an item that left after it was named is still read: the read is the newer truth
    return True, items, prs


def _seen(rec):
    """The GitHub time up to which the place of rec in the order is known from a board read."""
    return rec['seen'] if 'seen' in rec else rec.get('updatedAt')


def placed(node, old):
    """node, an item read alone, with what the kept rec old knows of its place in the order: a
    read of one item does not say its place."""
    out = dict(node, seen=_seen(old) if old else None)
    if old and old.get('ordered'):
        out['ordered'] = old['ordered']
    return out


def _order(recs, item, op):
    """Apply one reorder. False: read the board. A place is relative to the other items, so the
    reorders of ALL items have one order: one that is older than a reorder already applied (or of
    the same second, with another result) cannot be put in afterwards."""
    rec, after, at = recs[item], op['after'], op['at']
    seen = _seen(rec)
    if seen and at < seen:
        return True  # the board read has it
    if after and after not in recs:
        return False  # after an item that is not kept (closed, or another kind)
    newest = max((r['ordered'] for r in recs.values() if r.get('ordered')), default='')
    keys = list(recs)
    k = keys.index(item)
    if at >= newest and after == (keys[k - 1] if k else None):
        rec['ordered'] = at  # it is there already
        return True
    if at <= newest or at == seen:
        return False
    if after != item:
        _reorder(recs, item, after)
    rec['ordered'] = at
    return True


def _reorder(recs, item, after):
    keys = [x for x in recs if x != item]
    keys.insert(keys.index(after) + 1 if after else 0, item)
    old = dict(recs)
    recs.clear()
    recs.update((x, old[x]) for x in keys)
