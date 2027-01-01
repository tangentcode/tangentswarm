"""The same flow on a board without a staging site (tangentswarm #45, Michal 2026-11-15
7:20 PM ET: Project 6 with the tangentswarm and methodology repos, no special flow).

  minbot_repo   the MinBot check of one Auto Review PR of such a repo: not a draft, merges
                cleanly (GitHub mergeable), Codex clean on the exact head (a head with no
                Codex round gets "@codex review" once, tangentswarm #534), CI green on the
                head, no open question for Michal (advance.minbot_check, tangentswarm #154),
                and it closes an issue (tangentswarm #467: else back to its worker).
                A pass routes the card by its label (tangentswarm #210, board.after_staging):
                human-review on the PR or an issue it closes: Human Review, with no cap;
                no label: Ready, where the board owner bot merges it. The board has no
                staging site, so the Merging step is skipped.

There is no automatic Ready -> Human Review move and no Human Review target any more
(tangentswarm #210: the old promote filled Human Review to two from Ready). A PR leaves
Human Review for Ready only by a move on the board that no swarm tool makes (#210): that
move is the approval, whoever made it (Michal or a bot such as minbot, tangentswarm #487).

tangentswarm #220: the per-board flow switch (Board.flow). Both flows get this MinBot pass and
its label routing. A "swarm" board also gets the MERGE-READY merge, the Backlog pull and the
no-AI launch (p6merge, tslaunch); a "manager" board gets none of them: its manager bot merges
from Ready and launches its own workers, and the sanity check raises no no-live-claude for it.
On every board a human-review issue stays in Triage until Michal moves it (board.triage_hold).

Run as `swarm-advance --minbot N --repo OWNER/NAME` and `swarm-advance --promote-board N`
(queued by swarm-webhook), under the serial lock. --promote-board runs the board pass.
"""
import hashlib

from . import board, boards, harmless, localcfg


def _say(adv, line):
    adv.out(line)


def failed_ask(adv, n, repo, card, d, ask=None, first=False):
    """tangentswarm #490: the periodic check of a PR that stays in Auto Review. When Codex's
    summary of the card's head says the review failed, ask Codex again through the one guarded
    poster (codexrounds.ask, retry_only: its failure retry limit and backoff, then Needs Input).
    tangentswarm #534: first is True when the head has no Codex round (needs_first_ask). Then
    the same poster makes the first ask of the head: one "@codex review" per repo, PR and head,
    logged as a round. A silent Codex gets no second ask (no_silent_retry).
    A PR whose head moved since the board read gets no ask. A card that left Auto Review or
    got a new head after this check's read gets none either (card_still). Never raises."""
    from . import codexrounds
    head = d.get('headRefOid') or ''
    failed = codexrounds.failed_after(d, None) is not None
    if not head or head != card.get('head') or not (failed or first):
        return None
    try:
        res = (ask or codexrounds.ask)(n, head, 'swarm-advance', d, repo=repo, dry=adv.dry, retry_only=not first,
                                       no_silent_retry=True, guard_first=True,
                                       still=card_still(adv, n, repo, card, head))
    except Exception as e:
        what = 'after a failed review' if failed else f"for {head[:8]}, which has no Codex round,"
        _say(adv, f"{repo}#{n}: the Codex ask {what} did not go out: {type(e).__name__}: "
                  f"{str(e)[:200]}")
        return None
    if res.get('posted') and failed:
        _say(adv, f'{repo}#{n}: Codex said the review of {head[:8]} failed: posted "@codex review" ({res["why"]})')
    elif res.get('posted'):
        _say(adv, f'{repo}#{n}: no Codex round on {head[:8]}: posted "@codex review" ({res["why"]})')
    elif adv.dry and res.get('kind') in ('ask', 'retry'):
        _say(adv, f'{repo}#{n}: would post "@codex review" for {head[:8]} ({res.get("why")})')
    else:
        _say(adv, f"{repo}#{n}: no Codex ask for {head[:8]}: {res.get('why')}")
    return res


def card_still(adv, n, repo, card, head):
    """The guard of the Auto Review check's Codex ask (Codex on PR #543, AGENTS.md class 1):
    a function that reads the card again (one small query) and says True only while it is the
    card of repo#n in Auto Review with the head the ask is for. codexrounds.ask calls it right
    before the post and before each retry. A card with no item or a repo with no board: True
    (nothing to check)."""
    b = board.for_repo(repo)
    item = card.get('item')

    def still():
        if b is None or item is None:
            return True
        col, now = boards.item_card(adv.g['gql'], b, item)
        return now is not None and col == board.AUTO_REVIEW and now.get('number') == n \
            and now.get('repo') == repo and now.get('head') == head
    return still


def needs_first_ask(d, kind):
    """tangentswarm #534: True when the gate stopped PR d (advance.codex_details) only because
    Codex is not clean on its head (kind 'codex') and the head has no Codex round: no result
    for the head, no review of it running and no failed review (the #490 retry has that
    one). Such a PR (a Dependabot bump, a PR that a person
    opened ready) never got "@codex review", so nothing would ever make it Codex-clean. A
    draft, a PR with an open question, a conflict or open threads fails the gate with another
    kind, so it gets no ask here. Pure."""
    from . import codexrounds
    if kind != 'codex' or d.get('isDraft') or (d.get('state') or 'OPEN') != 'OPEN':
        return False
    return not codexrounds.answered(d) and not codexrounds.running(d) \
        and codexrounds.failed_after(d, None) is None


def gate_problem(d, head, repo):
    """Why PR d (advance.codex_details) does not pass the MinBot gate at this head, or None
    (the why of gate_fail)."""
    fail = gate_fail(d, head, repo)
    return fail[1] if fail else None


def gate_fail(d, head, repo):
    """(kind, why) when PR d (advance.codex_details) does not pass the MinBot gate at this
    head, or None. kind is the advance.minbot_check kind, or 'head', 'base' or 'mergeable'.
    The ONE gate of a board without staging: the MinBot check runs it before the card leaves
    Auto Review (for Ready or Human Review, tangentswarm #210). It is advance.minbot_check
    (tangentswarm #154: the same check as the platform MinBot step and hr-gate condition
    4), plus two facts this board needs: the PR targets main, and GitHub has confirmed that
    it merges cleanly (UNKNOWN is not a pass)."""
    from . import advance as A
    now = d.get('headRefOid') or ''
    if now != head:
        return 'head', f"head moved to {now[:8]}"
    b = board.for_repo(repo)
    base = b.base_for(repo) if b else 'main'  # tangentswarm #220: the board's base branch
    if d.get('baseRefName') != base:  # mergeable is against the PR's own base
        return 'base', f"targets {d.get('baseRefName')}, not {base}"
    fail = A.minbot_check(d, head, repo)
    if fail:
        return fail[0], 'is a draft' if fail[0] == 'draft' else fail[1]
    if d.get('mergeable') != 'MERGEABLE':
        return 'mergeable', f"GitHub has not confirmed it merges cleanly yet (mergeable {d.get('mergeable')})"
    return None


def quiet(n, repo, b, card, d):
    """tangentswarm #568: why Auto Review PR repo#n stays where it is with NO action of the
    MinBot check on the read d (advance.codex_details), or None. None means the check may act:
    the PR passes the gate, a rework reason holds (a relay and a move), Codex said its review
    failed (a new ask), or the head has no Codex round (the first ask, tangentswarm #534). A
    kept (cached) read may give this answer; every action reads the PR and its card again
    first (minbot_repo)."""
    fail = quiet_fail(n, repo, b, card, d)
    return fail[1] if fail else None


def quiet_fail(n, repo, b, card, d):
    """quiet(), as the (kind, why) of the failed gate."""
    from . import codexrounds, samerounds
    fail = gate_fail(d, card['head'], repo)
    back = rework_reason(n, repo, b, card, d)
    if fail and back and samerounds.stopped(repo, n, d, back[0], back[1]):
        return back[0], f"{back[1]}: the same review round came back too often (tangentswarm #1068)"
    if not fail or back or codexrounds.failed_after(d, None) is not None \
            or needs_first_ask(d, fail[0]):
        return None
    return fail


def _in_auto_review(col, card, n, repo):
    return card is not None and col == board.AUTO_REVIEW and card['number'] == n and card['repo'] == repo


def minbot_repo(adv, n, repo, card=None, seen=None, details=None):
    """The MinBot check of PR n in repo. Returns True when it passed: the card went to Ready,
    or to Human Review when it has the human-review label (tangentswarm #210).

    tangentswarm #332: card is the PR's card from the board pass's one board read. Then this
    check does not read the whole board again: it re-reads only that card (one small query),
    so the column, head and labels it acts on are current. With no card (the --minbot event
    path) it reads the card from the PR itself (boards.pr_item, tangentswarm #558): one small
    query, never the whole board.

    tangentswarm #568: the PR's details may come from the shared short-lived cache
    (advance.codex_cached; the webhook marks a PR old at each delivery about it), and the board
    pass gives what its two batched reads saw: seen, the (column, card) of this card, and
    details, the (read, cached) of this PR. Those answers only end the check when nothing is to
    do (quiet). Before any move, relay or ask, the card and the PR are read again, alone and
    now (AGENTS.md class 1)."""
    from . import advance as A
    b = board.for_repo(repo)
    if b is None:
        _say(adv, f"{repo} is not on a swarm board: no MinBot check")
        return False
    if seen is not None:
        col, card = seen
    elif card is None:
        col, card = boards.pr_item(adv.g['gql'], b, repo, n)
    else:
        col, card = boards.item_card(adv.g['gql'], b, card['item'])
    if not _in_auto_review(col, card, n, repo):  # not in Auto Review (or closed); or it left after the board read
        _say(adv, f"{repo}#{n} is not in Auto Review: no MinBot check")
        return False
    if details is None:
        got, hits = A.codex_cached(adv.g['gql'], repo, [n])
        details = (got.get(n) or {}, n in hits)
    d, cached = details
    if cached and (d.get('headRefOid') or '') != card['head']:  # the kept read is of another head: old
        d, cached = A.codex_details(adv.g['gql'], n, repo), False
    stays = quiet_fail(n, repo, b, card, d)
    if stays:
        from . import samerounds  # tangentswarm #1068: this round ends here too
        stop = samerounds.hold(repo, n, d, *stays, dry=adv.dry) if stays[0] in ('ci', 'carries') else None
        _say(adv, f"{repo}#{n} stays in Auto Review: {stays[1]}" + (f" ({stop})" if stop else ''))
        return False
    if seen is not None:  # the check may act: this card again, read alone and now
        col, card = boards.item_card(adv.g['gql'], b, card['item'])
        if not _in_auto_review(col, card, n, repo):
            _say(adv, f"{repo}#{n} is not in Auto Review: no MinBot check")
            return False
    if cached or seen is not None:  # and the PR, read now
        d = A.codex_details(adv.g['gql'], n, repo)
    head = d.get('headRefOid') or ''
    fail = gate_fail(d, card['head'], repo)
    if fail:
        if not back_to_rework(adv, n, repo, b, card, d):  # tangentswarm #408
            _say(adv, f"{repo}#{n} stays in Auto Review: {fail[1]}")
            failed_ask(adv, n, repo, card, d, first=needs_first_ask(d, fail[0]))  # tangentswarm #534
        return False
    from . import readymerge
    why = readymerge.closing_problem(d)
    if why:  # tangentswarm #467: the Ready merge cannot merge it; it never goes to Ready
        kind = 'closing-' + hashlib.sha1((d.get('body') or '').encode()).hexdigest()[:8]  # a new body: a new relay
        back_to_rework(adv, n, repo, b, card, d,
                       reason=(kind, why, readymerge.closing_text(repo, n, card['head'], board.AUTO_REVIEW)))
        return False
    to = boards.review_route(adv.g['gql'], card)  # tangentswarm #210, #242: the label routes it
    if adv.dry:
        _say(adv, f"would MinBot-pass {repo}#{n} at {head[:8]}: Auto Review -> {to}")
        return True
    try:
        board.move_card(adv.g, card['item'], to, n=n, b=b, frm=board.AUTO_REVIEW)  # no pass comment (#154)
    except harmless.Skip as e:  # tangentswarm #1017: opted out during the check
        _say(adv, f"{repo}#{n} stays in Auto Review: {e}")
        return False
    from . import readymerge  # tangentswarm #212: no staging site: this pass is the Merging step
    readymerge.note_staged(repo, n, card['head'], to)
    from . import samerounds
    samerounds.clear(repo, n)
    _say(adv, f"MinBot-pass {repo}#{n} at {head[:8]}: Auto Review -> {to}"
         + (f' (human-review: {localcfg.HUMAN} tests it and moves it to Ready)' if to == board.HUMAN_REVIEW else ''))
    if to == board.READY:
        from . import readywake  # tangentswarm #208: a backup of the webhook's wake (once per head)
        _say(adv, readywake.wake(b.number, repo, n, head))
    return True


def conflict_text(repo, n, head, base='main'):
    """tangentswarm #408: the feedback for a Project 6 PR that conflicts with its base. A
    Project 6 worker rebases (its brief: never merge main into the branch)."""
    return (f"Coordinator: {repo}#{n} cannot leave Auto Review: your head {head[:8]} conflicts with {base} "
            f"(GitHub mergeable is CONFLICTING). Rebase on origin/{base} and resolve the conflicts "
            f"(git fetch origin; git rebase origin/{base}). Do not merge {base} into the branch. Run the tests, "
            "push with --force-with-lease, then follow your brief for the next review.")


def rework_reason(n, repo, b, card, d):
    """tangentswarm #408: (kind, why, text) when Auto Review PR repo#n must go back to rework,
    else None. The same reasons as the platform's Advance.back_to_rework (tangentswarm #102,
    #164): GitHub says it conflicts with its base, it is stacked on unmerged work, or an open,
    not outdated Codex thread is on its head. Only for an open, ready PR whose head is still
    the card's head and that has no open question for Michal (the question holds it instead)."""
    from . import advance as A, stacked
    head = card.get('head') or ''
    if (d.get('state') or 'OPEN') != 'OPEN' or not head or d.get('headRefOid') != head \
            or d.get('isDraft') or A.open_question(d):
        return None
    base = b.base_for(repo)
    if d.get('mergeable') == 'CONFLICTING':
        # Codex on PR #423: mergeable is against the PR's own base, which may be the branch of
        # the PR it builds on (tslaunch: a dependency base), not the board's base
        own = d.get('baseRefName') or base
        return 'conflict', f"conflicts with {own} (GitHub mergeable)", conflict_text(repo, n, head, own)
    stack = stacked.problem(d, base=base)
    if stack:
        return 'stacked', stack, stacked.rework_text(repo, n, head, stack, base=base)
    threads = A.head_threads(d)
    if threads:
        return ('codex', f"has {len(threads)} open Codex thread(s) on {head[:8]}",
                A.thread_rework_text(n, head, threads, repo=repo, full=d))
    return None


def reason_gone(kind, n, repo, b, card, d):
    """Codex on PR #469: why the rework reason of kind no longer holds on the fresh read d
    (advance.codex_details) of repo#n, or None when it still holds. A 'closing-*' kind holds
    while the PR closes no issue (readymerge.closing_problem); any other kind holds while
    rework_reason finds a reason. A head that moved: the reason was for the old head."""
    from . import readymerge
    head = card.get('head') or ''
    if (d.get('headRefOid') or '') != head:
        return f"its head moved to {(d.get('headRefOid') or '?')[:8]}"
    if kind.startswith('closing'):
        return None if readymerge.closing_problem(d) else 'a closing link was added'
    return None if rework_reason(n, repo, b, card, d) else 'the reason went away'


def back_to_rework(adv, n, repo, b, card, d, reason=None):
    """tangentswarm #408 (the platform's #102 path, for a board without staging): an Auto
    Review PR with a rework_reason goes back to its worker. The finding text goes to its
    Claude (slots.tell_p6: a parked session is resumed first); when no Claude can take it
    now, the relay is kept (parking.hold_wake) and parking.retry_held sends it later. Then
    the card moves to In Progress, and board.move_card makes the PR a draft. The relay is sent
    once per repo, PR, head and reason (a state key), and the key is set only after the relay
    went in or was kept. Returns the note, or None when no reason holds. reason: the caller's
    (kind, why, text) (tangentswarm #467: no closing link), else rework_reason's."""
    reason = reason or rework_reason(n, repo, b, card, d)
    if not reason:
        return None
    kind, why, text = reason
    head = card['head']
    from . import samerounds
    stop = samerounds.hold(repo, n, d, kind, why, dry=adv.dry)  # tangentswarm #1068
    if stop:
        _say(adv, f"{repo}#{n} stays in Auto Review: {why}: {stop}")
        return why
    if adv.dry:
        _say(adv, f"would send {repo}#{n} back to rework ({why}): relay, Auto Review -> In Progress, draft")
        return why
    from . import advance as A, parking, slots, tick
    branch = d.get('headRefName') or card.get('branch') or ''
    state = tick.State(tick.STATE_DIR / 'state.json')
    key = f"p6-rework:{repo}#{n}@{head}:{kind}"
    if not state.done(key):
        ok, said = slots.tell_p6(repo, n, branch, text, keep=True)
        if not ok and branch:
            parking.hold_wake(repo, n, branch, text=slots.one_line(text), why=said)
            ok, said = True, f"no Claude took it now ({said}); the relay is kept (parking.retry_held)"
        if not ok:
            _say(adv, f"{repo}#{n} {why}: the relay did not go in and cannot be kept ({said}); "
                      "it stays in Auto Review")
            return why
        state.mark(key)
        _say(adv, f"{repo}#{n} {why}: {said}")
    # Codex on PR #469 (AGENTS.md class 1): the relay can wait for a parked session to resume,
    # and the reason can go away meanwhile with no new head or move (a "Closes #N" added to
    # the body, a thread resolved). Read the PR again: a reason that went away is not acted on.
    gone = reason_gone(kind, n, repo, b, card, A.codex_details(adv.g['gql'], n, repo))
    if gone:
        _say(adv, f"{repo}#{n} {why}: {gone} during the relay: not moved")
        return why
    # Codex on PR #423 (AGENTS.md class 1): read the card again: a card that left Auto Review
    # (a person, the worker's needs_input) or a new head pushed meanwhile is not moved on the
    # old read.
    col, now = boards.item_card(adv.g['gql'], b, card['item'])
    if now is None or col != board.AUTO_REVIEW or now.get('number') != n or now.get('repo') != repo \
            or now.get('head') != head:
        where = 'gone' if now is None else col if col != board.AUTO_REVIEW else f"head {(now.get('head') or '')[:8]}"
        _say(adv, f"{repo}#{n} {why}: the card changed during the relay ({where}): not moved")
        return why
    try:
        board.move_card(adv.g, card['item'], board.IN_PROGRESS, n=n, b=b, repo=repo, frm=board.AUTO_REVIEW)
    except harmless.Skip as e:  # tangentswarm #1017: opted out during the relay
        _say(adv, f"{repo}#{n} {why}: not moved: {e}")
        return why
    _say(adv, f"NEEDS_REWORK {repo}#{n} {why}: Auto Review -> In Progress, draft")
    from . import noissue
    start_rework_worker(adv, repo, n, branch, head, kind, text, why, d.get('url') or '',
                        no_issue=noissue.exempt(d))
    return why


def has_worker(repo, n, branch):
    """True when PR repo#n has a live Claude or a parked session (read now)."""
    from .blocked import _p6_has_worker
    return _p6_has_worker(repo, n, branch)


def start_rework_worker(adv, repo, n, branch, head, kind, text, why, url='', no_issue=False,
                        by='The MinBot check'):
    """tangentswarm #474 (methodology #350): the PR went back to In Progress for rework. When
    it has no worker at all (no live Claude, no parked session: read now, after the move), no
    relay can reach one, so a worker is started on the PR itself, keyed by the PR
    (tslaunch.queue_pr), with a brief that holds the relay text: what to fix. Once per repo,
    PR, head and reason (a state key, set only after the launch was queued); no second launch
    while one is in flight. Only on a board that runs the swarm flow (a manager board starts
    its own workers). Never raises: a failed start is one line, and the idle sweep is the
    backstop (it starts a PR-keyed worker too). Returns the note. by: who sent the PR back, for
    the brief (tangentswarm #586: the Ready merge, for a conflict with the base)."""
    return rework_start(adv, repo, n, branch, head, kind, text, why, url, no_issue=no_issue, by=by)[1]


# rework_start statuses (tangentswarm #691): a worker is started or on its way (STARTED), or not
STARTED = ('queued', 'started-before', 'in-flight')


def rework_start(adv, repo, n, branch, head, kind, text, why, url='', no_issue=False,
                 by='The MinBot check'):
    """start_rework_worker, as (status, note). status: 'queued' (a launch was queued now),
    'started-before' (this key queued one already: a duplicate event), 'in-flight' (a launch
    of the PR is in the spool), 'worker' (it has a live Claude or a parked session), 'off' (not
    a swarm-flow repo), 'no-branch' or 'failed'. tangentswarm #691: the webhook relays wake
    swarmbot only when no worker is there and none was started (status not in STARTED)."""
    from . import tslaunch, tick
    try:
        if not board.is_flow_repo(repo):
            return 'off', None
        if not branch:
            return 'no-branch', _say(adv, f"{repo}#{n}: its head branch is not known: no worker start for the rework")
        state = tick.State(tick.STATE_DIR / 'state.json')
        key = f"p6-rework-start:{repo}#{n}@{head}:{kind}"
        if state.done(key):
            return 'started-before', None
        if has_worker(repo, n, branch):  # it gets the relay (kept: parking.retry_held sends it)
            return 'worker', None
        if (repo, int(n)) in tslaunch.in_flight():
            return 'in-flight', _say(adv, f"{repo}#{n}: a worker start of the PR is on its way already")
        path = rework_brief(repo, n, branch, url, text, why, no_issue=no_issue, by=by)
        tslaunch.queue_pr(repo, n, f"PR #{n}", str(path))
        state.mark(key)
        status, note = 'queued', f"{repo}#{n}: no worker to resume: tslaunch of PR #{n} queued with brief {path}"
    except Exception as e:
        status, note = 'failed', (f"{repo}#{n}: the worker start for the rework failed ({type(e).__name__}: "
                                  f"{str(e)[:160]}); the idle sweep starts one later")
    _say(adv, note)
    return status, note


def rework_brief(repo, n, branch, url, text, why, no_issue=False, by='The MinBot check'):
    """The brief of a worker started on a PR sent back for rework (tangentswarm #474): what to
    fix (the relay text), the closing-link rule, and the launch brief to read first.
    no_issue (tangentswarm #576): a Dependabot PR, which needs no closing link."""
    from pathlib import Path
    from . import brief, noissue, sweep
    from .tslaunch import CLOSING_RULE
    if no_issue:
        CLOSING_RULE = noissue.BRIEF_RULE
    original = sweep.original_brief({'repo': repo, 'n': int(n)})
    first = (f"Read the original brief first: {original}. Its rules still hold." if original
             else "No launch brief was found: the PR body and its comments are the spec.")
    path = Path(brief.BRIEF_DIR) / f"rework-{repo.split('/')[-1].lower()}-{int(n)}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"""# {repo} PR #{n}: sent back for rework (tangentswarm #474)

{by} sent PR #{n} ({url or f'https://github.com/{repo}/pull/{n}'}) on branch {branch}
back to In Progress ({why}). No worker had it, so the swarm started you. You own it now.

{first}

What to fix:

{text}

{CLOSING_RULE}

The same text can come to you again as a relay: it is the same task.
Fix it, run the checks, commit and push, mark the PR ready, and report through the swarm MCP
(handoff), as the original brief says. Do not ask questions in the pane. Ask only through the
swarm MCP needs_input tool.
""")
    return path


def board_pass(adv, b):
    """The periodic pass of a board without staging (swarm-promoted queues it every
    BOARD_EVERY s): the MinBot check of each Auto Review PR. It retries what an event could
    not finish, such as GitHub's mergeable still UNKNOWN (Codex on PR #47). Returns the PRs
    that passed."""
    if b.staging:
        _say(adv, f"board {b.number} has a staging site: its flow is the cascade's")
        return []
    # tangentswarm #332: one board read per pass; each check re-reads only its own card.
    # tangentswarm #558: the list is the shared snapshot (no board read while it is current).
    # tangentswarm #568: the cards of the pass are read with ONE query, and the PRs of each
    # repo with ONE query (less what the shared cache still holds). A check that may act
    # reads its own card and PR again (minbot_repo).
    from . import advance as A
    gql = adv.g['gql']
    rows = [p for p in boards.snapshot(gql, b).get(board.AUTO_REVIEW, []) if not p['draft']]
    if len(rows) < 2:  # one card: its check reads it alone, as before (nothing to batch)
        return [p['number'] for p in rows if minbot_repo(adv, p['number'], p['repo'], card=p)]
    seen = boards.item_cards(gql, b, [p['item'] for p in rows])
    live = [p for p in rows if _in_auto_review(*seen.get(p['item'], (None, None)), p['number'], p['repo'])]
    details = {}
    for repo in dict.fromkeys(p['repo'] for p in live):
        got, hits = A.codex_cached(gql, repo, [p['number'] for p in live if p['repo'] == repo])
        details.update({(repo, n): (d, n in hits) for n, d in got.items()})
    return [p['number'] for p in rows
            if minbot_repo(adv, p['number'], p['repo'], card=p, seen=seen.get(p['item'], (None, None)),
                           details=details.get((p['repo'], p['number'])))]


def main(a, adv):
    if a.promote_board:
        b = next((x for x in board.BOARDS if x.number == a.promote_board), None)
        if b is None:
            _say(adv, f"board {a.promote_board} is not configured")
            return 2
        # tangentswarm #594: a project can have two parts (Project 4: the staging board and its
        # flow part). The pass runs on each part without staging; with none, the first part
        # says why there is no pass.
        found = board.parts(b)
        for part in [x for x in found if not x.staging] or found[:1]:
            board_pass(adv, part)  # tangentswarm #210: there is no Ready -> Human Review promote now
        return 0
    minbot_repo(adv, a.minbot, a.repo)
    return 0
