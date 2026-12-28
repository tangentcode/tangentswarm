#!/usr/bin/env python3
"""Why a card waits, for the row popover of the Table view (tangentswarm #788).

The Node server runs this when a page asks for /status/api/why?refs=... (it caches the answer
per refs). It is read-only: it reads GitHub through REST (`gh api`), never GraphQL, so the board
reads keep their GraphQL budget. It prints one JSON object:

  why_card.py REF [REF ...]
      {"ok", "generated_at", "refs", "question", "blocked", "errors"}

A REF is owner/repo#n: the cards of the row that wait (in Needs Input or Blocked) and the
row's issue (the question of a PR is also posted on the issue it closes).

question: the newest swarm Needs Input comment (stophook.QUESTION_MARK) on any of the refs,
  as needsinput.pick_question finds it: {"text", "at", "on", "url", "answered", "blocker"}, or
  null. text: the quoted part under "**The question:**" (or "**The blocker:**"), else the
  whole comment without its marks. answered: a later comment, on any of the refs, that the
  swarm did not post. blocker: it is a worker blocker report (agent_report.BLOCKED_MARK).
blocked: {"by": [{"ref", "title", "url", "state"}], "source", "reason", "at", "url"}.
  source "native": the open GitHub "Blocked by" links of the refs (each ref is its own item
  or an issue the PR closes). Else "comment": the newest "Blocked by: owner/repo#N" hold of
  any ref that no lift comment on the same ref followed (blocked.hold_state per ref), with
  the "Reason:" line of that comment. Else source "" and no blockers.
errors: ["owner/repo#n: why"] of the refs whose reads failed. ok is false only when every
  ref failed.
"""
import json
import re
import subprocess
import sys
import time
from datetime import datetime

import webconfig  # noqa: F401  (puts the tangentswarm package on sys.path)
from tangentswarm import blocked as blocked_mod
from tangentswarm.agent_report import BLOCKED_MARK
from tangentswarm.needsinput import pick_question
from tangentswarm.stophook import QUESTION_MARK

REF_RE = re.compile(r'^([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#(\d{1,9})$')
MAX_REFS = 10
TIMEOUT = 15  # s for one gh call: the server kills the whole run after 20 s
_REPO_RE = re.compile(r'/repos/([^/]+/[^/]+)$')
_HEAD_RE = re.compile(r'^\*\*The (?:question|blocker):\*\*\s*$', re.M)
_REASON_RE = re.compile(r'^Reason:[ \t]*(.+)$', re.M)
_MARK_RE = re.compile(r'<!--\s*swarm-[^>]*-->')


def gh(argv):
    """stdout of a `gh api` call; raises on a failure (no retry: a page waits for this)."""
    p = subprocess.run(argv, capture_output=True, text=True, timeout=TIMEOUT)
    if p.returncode:
        raise RuntimeError((p.stderr or p.stdout or f"exit {p.returncode}").strip()[:300])
    return p.stdout


def _pages(out):
    """The items of a `gh api --paginate` answer. No --slurp: gh 2.45 (Ubuntu's /usr/bin/gh) does
    not have it (tangentswarm #893). A gh prints the pages as one merged list or as one list after
    the other (`[...][...]`), so this reads every JSON list of the text. A cut-off answer raises."""
    dec, text, at, items = json.JSONDecoder(), (out or '').strip(), 0, []
    while at < len(text):
        page, at = dec.raw_decode(text, at)
        if isinstance(page, list):
            items += [i for i in page if isinstance(i, dict)]
        while at < len(text) and text[at].isspace():
            at += 1
    return items


def _not_found(e):
    s = str(e)
    return 'HTTP 404' in s or 'Not Found' in s


def comments(sh, repo, n):
    """The comments of repo#n (issue or PR), oldest first, in the shape of a GraphQL read
    ({id, body, createdAt, url}). A 404 is no comment."""
    try:
        out = sh(['gh', 'api', '--paginate', f'repos/{repo}/issues/{int(n)}/comments?per_page=100'])
    except Exception as e:
        if _not_found(e):
            return []
        raise
    return [{'id': str(c.get('node_id') or c.get('id') or ''), 'body': c.get('body') or '',
             'createdAt': c.get('created_at') or '', 'url': c.get('html_url') or ''} for c in _pages(out)]


def blocked_by(sh, repo, n):
    """The native "Blocked by" items of repo#n: [{ref, title, url, state}]. A 404 is none."""
    try:
        out = sh(['gh', 'api', '--paginate', f'repos/{repo}/issues/{int(n)}/dependencies/blocked_by'])
    except Exception as e:
        if _not_found(e):
            return []
        raise
    got = []
    for i in _pages(out):
        if i.get('number') is None:
            continue
        m = _REPO_RE.search(i.get('repository_url') or '')
        got.append({'ref': f"{m.group(1) if m else repo}#{int(i['number'])}", 'title': i.get('title') or '',
                    'url': i.get('html_url') or '', 'state': (i.get('state') or '').lower()})
    return got


def _epoch(iso):
    try:
        return datetime.fromisoformat(str(iso).replace('Z', '+00:00')).timestamp()
    except ValueError:
        return 0.0


def question_text(body):
    """The question of a swarm question comment: the quoted lines under its "**The question:**"
    (or "**The blocker:**") head, without the quote marks. With no such head (an older or a
    hand-written comment): the whole body without the swarm marks."""
    body = body or ''
    m = _HEAD_RE.search(body)
    if not m:
        return _MARK_RE.sub('', body).strip()
    out, started = [], False
    for line in body[m.end():].splitlines():
        s = line.strip()
        if s.startswith('>'):
            started = True
            out.append(re.sub(r'^\s*> ?', '', line))
        elif started and s:
            break
        elif started:
            out.append('')
    return '\n'.join(out).strip() or _MARK_RE.sub('', body[m.end():]).strip()


def _url_of(ref):
    repo, n = ref.split('#')
    return f"https://github.com/{repo}/issues/{n}"


def why(refs, sh=gh, now=None):
    """The answer for refs (see the module doc)."""
    threads, native, errors = [], [], []
    for ref in refs:
        repo, n = REF_RE.match(ref).groups()
        try:
            cs = comments(sh, repo, n)
            deps = blocked_by(sh, repo, n)
        except Exception as e:
            errors.append(f"{ref}: {type(e).__name__}: {str(e)[:200]}")
            continue
        threads.append((ref, cs))
        for d in deps:
            if d['state'] == 'open' and d['ref'].lower() not in {x['ref'].lower() for x in native}:
                native.append(d)
    question = None
    got = pick_question(threads)
    if got:
        q, on, answered = got
        body = q.get('body') or ''
        question = {'text': question_text(body), 'at': _epoch(q.get('createdAt')), 'on': on,
                    'url': q.get('url') or '', 'answered': bool(answered), 'blocker': BLOCKED_MARK in body}
    blocked = {'by': native, 'source': 'native' if native else '', 'reason': '', 'at': 0, 'url': ''}
    if not native:
        # The fallback note: the newest hold that is still active. A hold and its lift belong to
        # one item, so blocked.hold_state runs on each ref's own comments (Codex on PR #793: a
        # lift on the PR must not end a hold on its issue); then the newest active hold wins.
        holds = []
        for _, t in threads:
            h, c, lifted = blocked_mod.hold_state(sorted(t, key=lambda x: x.get('createdAt') or ''))
            if h and c is not None and not lifted:
                holds.append((c.get('createdAt') or '', h, c))
        if holds:
            _, hold, at = max(holds, key=lambda x: x[0])
            m = _REASON_RE.search(at.get('body') or '')
            blocked = {'by': [{'ref': blocked_mod.ref(b), 'title': '', 'url': _url_of(blocked_mod.ref(b)), 'state': ''}
                              for b in hold],
                       'source': 'comment', 'reason': m.group(1).strip() if m else '',
                       'at': _epoch(at.get('createdAt')), 'url': at.get('url') or ''}
    return {'ok': bool(threads) or not refs, 'generated_at': time.time() if now is None else now, 'refs': list(refs),
            'question': question, 'blocked': blocked, 'errors': errors}


def parse(argv):
    """The refs of argv (each owner/repo#n, at most MAX_REFS, each once), or None."""
    refs = []
    for a in argv:
        if not REF_RE.match(a or ''):
            return None
        if a.lower() not in {r.lower() for r in refs}:
            refs.append(a)
    return refs if 0 < len(refs) <= MAX_REFS else None


def main(argv=None, sh=gh, out=sys.stdout):
    refs = parse(sys.argv[1:] if argv is None else argv)
    if refs is None:
        out.write(json.dumps({'ok': False, 'error': f'give 1 to {MAX_REFS} refs, each owner/repo#n'}))
        return 2
    out.write(json.dumps(why(refs, sh=sh)))
    return 0


if __name__ == '__main__':
    sys.exit(main())
