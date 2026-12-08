"""The same flow on a board without a staging site (tangentswarm #45, Michal 2026-11-15
7:20 PM ET: Project 6 with the tangentswarm and methodology repos, no special flow).

  minbot_repo   the MinBot check of one Auto Review PR of such a repo: not a draft, merges
                cleanly (GitHub mergeable), Codex clean on the exact head, CI green on the
                head, no open question for Michal (advance.minbot_check, tangentswarm #154).
                A pass routes the card by its label (tangentswarm #210, board.after_staging):
                human-review on the PR or an issue it closes: Human Review, with no cap;
                no label: Ready, where the board owner bot merges it. The board has no
                staging site, so the Staging step is skipped.

There is no automatic Ready -> Human Review move and no Human Review target any more
(tangentswarm #210: the old promote filled Human Review to two from Ready). A PR leaves
Human Review for Ready only by Michal's own move: that move is his approval.

tangentswarm #220: the per-board flow switch (Board.flow). Both flows get this MinBot pass and
its label routing. A "swarm" board also gets the MERGE-READY merge, the Backlog pull and the
no-AI launch (p6merge, p6launch); a "manager" board gets none of them: its manager bot merges
from Ready and launches its own workers, and the sanity check raises no no-live-claude for it.
On every board a human-review issue stays in Triage until Michal moves it (board.triage_hold).

Run as `swarm-advance --minbot N --repo OWNER/NAME` and `swarm-advance --promote-board N`
(queued by swarm-webhook), under the serial lock. --promote-board runs the board pass.
"""
from . import board, boards


def _say(adv, line):
    adv.out(line)


def gate_problem(d, head, repo):
    """Why PR d (advance.codex_details) does not pass the MinBot gate at this head, or None.
    The ONE gate of a board without staging: the MinBot check runs it before the card leaves
    Auto Review (for Ready or Human Review, tangentswarm #210). It is advance.minbot_check
    (tangentswarm #154: the same check as the platform MinBot step and hr-gate condition
    4), plus two facts this board needs: the PR targets main, and GitHub has confirmed that
    it merges cleanly (UNKNOWN is not a pass)."""
    from . import advance as A
    now = d.get('headRefOid') or ''
    if now != head:
        return f"head moved to {now[:8]}"
    b = board.for_repo(repo)
    base = b.base_for(repo) if b else 'main'  # tangentswarm #220: the board's base branch
    if d.get('baseRefName') != base:  # mergeable is against the PR's own base
        return f"targets {d.get('baseRefName')}, not {base}"
    fail = A.minbot_check(d, head, repo)
    if fail:
        return 'is a draft' if fail[0] == 'draft' else fail[1]
    if d.get('mergeable') != 'MERGEABLE':
        return f"GitHub has not confirmed it merges cleanly yet (mergeable {d.get('mergeable')})"
    return None


def minbot_repo(adv, n, repo, card=None):
    """The MinBot check of PR n in repo. Returns True when it passed: the card went to Ready,
    or to Human Review when it has the human-review label (tangentswarm #210).

    tangentswarm #332: card is the PR's card from the board pass's one board read. Then this
    check does not read the whole board again: it re-reads only that card (one small query),
    so the column, head and labels it acts on are current. With no card (the --minbot event
    path) it reads the board to find the card."""
    from . import advance as A
    b = board.for_repo(repo)
    if b is None:
        _say(adv, f"{repo} is not on a swarm board: no MinBot check")
        return False
    if card is None:
        card = next((p for p in boards.open_prs(adv.g['gql'], b).get(board.AUTO_REVIEW, []) if p['number'] == n
                     and p['repo'] == repo), None)
    else:
        col, card = boards.item_card(adv.g['gql'], b, card['item'])
        if card is None or col != board.AUTO_REVIEW or card['number'] != n or card['repo'] != repo:
            card = None  # it left Auto Review (or closed) after the board read
    if card is None:
        _say(adv, f"{repo}#{n} is not in Auto Review: no MinBot check")
        return False
    d = A.codex_details(adv.g['gql'], n, repo)
    head = d.get('headRefOid') or ''
    why = gate_problem(d, card['head'], repo)
    if why:
        _say(adv, f"{repo}#{n} stays in Auto Review: {why}")
        return False
    to = boards.review_route(adv.g['gql'], card)  # tangentswarm #210, #242: the label routes it
    if adv.dry:
        _say(adv, f"would MinBot-pass {repo}#{n} at {head[:8]}: Auto Review -> {to}")
        return True
    board.move_card(adv.g, card['item'], to, n=n, b=b, frm=board.AUTO_REVIEW)  # no pass comment (#154)
    from . import readymerge  # tangentswarm #212: no staging site: this pass is the Staging step
    readymerge.note_staged(repo, n, card['head'], to)
    _say(adv, f"MinBot-pass {repo}#{n} at {head[:8]}: Auto Review -> {to}"
         + (' (human-review: Michal tests it and moves it to Ready)' if to == board.HUMAN_REVIEW else ''))
    if to == board.READY:
        from . import readywake  # tangentswarm #208: a backup of the webhook's wake (once per head)
        _say(adv, readywake.wake(b.number, repo, n, head))
    return True


def board_pass(adv, b):
    """The periodic pass of a board without staging (swarm-promoted queues it every
    BOARD_EVERY s): the MinBot check of each Auto Review PR. It retries what an event could
    not finish, such as GitHub's mergeable still UNKNOWN (Codex on PR #47). Returns the PRs
    that passed."""
    if b.staging:
        _say(adv, f"board {b.number} has a staging site: its flow is the cascade's")
        return []
    # tangentswarm #332: one board read per pass; each check re-reads only its own card
    return [p['number'] for p in boards.open_prs(adv.g['gql'], b).get(board.AUTO_REVIEW, [])
            if not p['draft'] and minbot_repo(adv, p['number'], p['repo'], card=p)]


def main(a, adv):
    if a.promote_board:
        b = next((x for x in board.BOARDS if x.number == a.promote_board), None)
        if b is None:
            _say(adv, f"board {a.promote_board} is not configured")
            return 2
        board_pass(adv, b)  # tangentswarm #210: there is no Ready -> Human Review promote now
        return 0
    minbot_repo(adv, a.minbot, a.repo)
    return 0
