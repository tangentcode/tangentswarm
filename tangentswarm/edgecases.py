"""The edge-case checklist that cuts Codex review rounds (tangentswarm #583).

The weekly Codex-rounds review (2026-12-14) found that most rounds came from four cases that
a brief did not name: failure and rollback paths, stale or out-of-order events, existing or
legacy state, and concurrent callers. Each Codex round found one or two of them, so a PR
took many rounds. This module holds:
  - the checklist that every worker brief carries (brief_section), with a test per item;
  - the self-review step before the first "@codex review" (SELF_REVIEW);
  - the P0/P1 titles of the earlier Codex findings of a PR (prior_titles, relay_lines), which
    each Codex relay repeats, so a worker fixes the whole class across the PR;
  - the round count at which the status page flags a PR for a brief review (FLAG_AT, flagged).
"""
import os

ITEMS = (
    ('Failure and rollback', "what if a write, move, post or launch fails halfway? Roll back or release "
     "what was done (a claim, lock, label or queue entry), and leave state that lets the next pass try again."),
    ('Stale or out-of-order events', "what if an event, answer or read is older than the state you have, "
     "or comes twice? Read the state again right before you act, and ignore what is older."),
    ('Existing or legacy state', "what if the state was made by an older version: old records, files, "
     "comments, labels, worktrees or briefs? Recognize it, or say why it cannot exist."),
    ('Concurrent callers', "what if two daemons, hooks or workers run the same code at the same time? "
     "Serialize it with one lock, and make it idempotent."),
)

FLAG_AT = int(os.environ.get('SWARM_CODEX_ROUND_FLAG', '5'))  # rounds; the status page flags the PR
TITLES_MAX = 8  # earlier P0/P1 titles in one relay
TITLE_CHARS = 120  # characters of one title in a relay (the relay has a size limit)


def checklist():
    """The checklist as a numbered list, one line per item."""
    return '\n'.join(f"{i}. {name}: {text}" for i, (name, text) in enumerate(ITEMS, 1))


def brief_section():
    """The required edge-case section of a worker brief."""
    return ("\n## Edge-case checklist (required)\n\n"
            "Briefs name the happy path. Codex rounds come from the cases below. For each changed code path, "
            "answer each item, and add a test for each item that applies (a test that fails without the fix). "
            "Say in the PR body which tests cover which item, or why an item does not apply.\n\n"
            + checklist() + "\n")


SELF_REVIEW = ("Before the first `@codex review`, review your own diff against the edge-case checklist below, "
               "and fix what it finds.")


def prior_titles(full):
    """The P0/P1 lines (codexrounds.finding_line) of every Codex thread of the PR read full:
    open, resolved and outdated ones, in thread order, with no repeats."""
    from . import codexrounds
    out = []
    for t in ((full or {}).get('reviewThreads') or {}).get('nodes') or []:
        nodes = ((t.get('comments') or {}).get('nodes')) or []
        if not nodes or not codexrounds._login(nodes[0]).startswith(codexrounds.CODEX):
            continue
        line = codexrounds.finding_line(t)
        if line[:3] in ('P0 ', 'P1 ') and line not in out:
            out.append(line)
    return out


def relay_lines(full):
    """The text a Codex relay adds: the P0/P1 titles of the PR so far, or '' when there are none."""
    titles = prior_titles(full)
    if not titles:
        return ''
    more = f" (and {len(titles) - TITLES_MAX} more)" if len(titles) > TITLES_MAX else ''
    return ("CLASS RULE: the P0/P1 Codex findings on this PR so far: "
            + '; '.join(cut(t) for t in titles[:TITLES_MAX]) + more
            + ". Check every changed code path for the same classes, not only the cited lines.")


def cut(title):
    return title if len(title) <= TITLE_CHARS else title[:TITLE_CHARS - 3] + '...'


def flagged(rounds):
    """True when a PR with this many Codex rounds needs a brief review (tangentswarm #583)."""
    return int(rounds or 0) >= FLAG_AT
