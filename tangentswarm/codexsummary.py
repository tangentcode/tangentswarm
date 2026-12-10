"""The one parser for Codex's review-state summary comment (tangentswarm #75).

Codex edits one summary comment while it reviews. Its hidden state JSON goes from
"status":"running" with null findings flags to "status":"completed" with real flags. A
reader that used `not has_any_findings` took the running state as clean (methodology #96,
tangentswarm #74, 2026-11-16). advance.codex_clean, advance.codex_decision and
tick.codex_status all read the summary through this module, so they cannot drift apart.

tangentswarm #490: a review that Codex could not complete is "status":"failed" ("We couldn't
complete this review"), told by an EDIT of the same summary comment. result() reads it as
pending (never clean). failed_at() gives the time of that edit, so codexrounds can ask again.
"""
import json
import re
from datetime import datetime

STATE_RE = re.compile(r'codex-review-state:v1\s*(\{.*?\})\s*-->', re.S)

CLEAN, FINDINGS, PENDING = 'clean', 'findings', 'pending'
FAILED = 'failed'  # a code_review status: Codex could not complete the review (#490)


def state(body):
    """The code_review dict of a summary comment body, or None when it has no state."""
    m = STATE_RE.search(body or '')
    if not m:
        return None
    try:
        st = json.loads(m.group(1))
    except ValueError:
        return None
    cr = st.get('code_review') if isinstance(st, dict) else None
    return cr if isinstance(cr, dict) else None


def result(body, head):
    """'clean' | 'findings' | 'pending' for one summary body on this head, or None when the
    body has no review state. Completed on the head with both flags exactly false is clean.
    Completed on the head with either flag true is findings. Anything else (running, null
    flags, another sha, no head) is pending, never clean."""
    st = state(body)
    if st is None:
        return None
    if not head or st.get('commit_sha') != head or st.get('status') != 'completed':
        return PENDING
    flags = (st.get('has_any_findings'), st.get('has_unresolved_findings'))
    if True in flags:
        return FINDINGS
    if flags == (False, False):
        return CLEAN
    return PENDING


def on_head(comments, head, is_codex):
    """The summary result for the head over all Codex comments: findings in any summary win,
    then clean, then pending; None when no Codex comment has a review state."""
    seen = {result(c.get('body'), head) for c in comments or [] if is_codex(c)} - {None}
    for r in (FINDINGS, CLEAN, PENDING):
        if r in seen:
            return r
    return None


def _ts(iso):
    try:
        return datetime.fromisoformat((iso or '').replace('Z', '+00:00')).timestamp()
    except (TypeError, ValueError):
        return None


def failed_at(comments, head, is_codex):
    """The latest time (epoch s) at which a Codex summary said the review of head FAILED, or
    None (tangentswarm #490). Codex tells a failure by editing its summary comment, so the time
    is the comment's updatedAt (else lastEditedAt, else createdAt): the edit, not the first post."""
    out = None
    for c in comments or []:
        if not is_codex(c):
            continue
        st = state(c.get('body'))
        if not st or not head or st.get('commit_sha') != head or st.get('status') != FAILED:
            continue
        t = next((x for x in (_ts(c.get(k)) for k in ('updatedAt', 'lastEditedAt', 'createdAt')) if x is not None),
                 None)
        if t is not None and (out is None or t > out):
            out = t
    return out
