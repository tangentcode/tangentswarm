"""State matrix of tangentswarm #441 (matrix rule #243): the Staging place's gate row 8 ("no
later human request") never reads a Ready sweep note as Michal's request.

The live hr-gate counts every tangentstorm comment after the head. Before #441 the Ready sweep
posted its card note ("Ready check: ... has no staged head") as tangentstorm, so a PR that came
back through Staging failed row 8 and went back to In Progress (platform #733). Now the note
goes out as minbot with a marker, and the place corrects row 8 (gatechecks.row8) when the only
later tangentstorm comments are sweep notes.

Axes:
  - the Staging PR: unlabeled (goes to Ready) or human-review (goes to Human Review);
  - the comments after its head: none, a legacy sweep note (tangentstorm, no marker), a marked
    note (minbot), a marked note that tangentstorm posted, Michal's own request, a legacy
    note with Michal's request after it, and (tangentswarm #500) the Codex carry-forward note
    and the needs-input question that tangentstorm posted, each alone, both together, and
    with Michal's request after them;
  - the head of Ready: empty, unlabeled, human-review (the place's gate step does not read it);
  - Human Review: empty, partly full, full (no cap since #210: the gate step does not read it).
Project 4 only: the Staging place runs on the platform board. Project 6 has no staging site,
so no gate row 8 runs there. No feature flag is read by the changed code.
"""
import itertools

import pytest

from tangentswarm import board, codexcarry, readysweep, stophook
from tangentswarm import stagingplace as S
from test_stagingplace import F, G, H, card, ok, place

HEAD_AT, AFTER, LATER = '2026-12-08T10:00:00Z', '2026-12-08T11:00:00Z', '2026-12-08T12:00:00Z'
LEGACY = ('tangentstorm', 'Ready check: tangentcode/platform#733 has no staged head', AFTER)
MARKED = ('tangentcode-minbot', readysweep.note_body('has no staged head'), AFTER)
MARKED_BY_STORM = ('tangentstorm', readysweep.note_body('has no staged head'), AFTER)
ASKS = ('tangentstorm', 'Please rename the button first.', LATER)
# tangentswarm #500: the swarm's own marked comments under the tangentstorm login
CARRY = ('tangentstorm', f'Codex result carried forward.\n{codexcarry.MARK} {{"from": "a", "to": "b"}} -->', AFTER)
QUESTION = ('tangentstorm', f'{stophook.QUESTION_MARK}\nWhy did the gate fail?', AFTER)

COMMENTS = {  # name: (comments after the head, a real request is left)
    'none': ((), False),
    'legacy note': ((LEGACY,), False),
    'marked note (minbot)': ((MARKED,), False),
    'marked note (tangentstorm)': ((MARKED_BY_STORM,), False),
    'Michal asks': ((ASKS,), True),
    'legacy note then Michal asks': ((LEGACY, ASKS), True),
    'carry note (tangentstorm)': ((CARRY,), False),
    'needs-input question (tangentstorm)': ((QUESTION,), False),
    'carry note and question': ((CARRY, QUESTION), False),
    'carry note and question then Michal asks': ((CARRY, QUESTION, ASKS), True),
}
LABELS = {'unlabeled': (), 'human-review': ('human-review',)}
READY_HEAD = {'empty': [], 'unlabeled': [card(3, head='d' * 40)],
              'human-review': [card(3, head='d' * 40, labels=['human-review'])]}
HR_FILL = {'empty': 0, 'partly full': 1, 'full': 3}

STATE_MATRIX = list(itertools.product(LABELS, COMMENTS, READY_HEAD, HR_FILL))


def live_hr_gate_rows(full):
    """hr-gate's rows as the live ~/bin/hr-gate gives them: row 8 fails on any tangentstorm
    comment after the head except "@codex review" (it does not know the sweep note)."""
    head = full['commits']['nodes'][0]['commit']['committedDate']
    later = [c for c in full['comments']['nodes'] if c['author']['login'] == 'tangentstorm'
             and c['createdAt'] > head and c['body'].strip().lower() != '@codex review']
    row8 = ('8 no later human request', not later,
            f'{len(later)} later tangentstorm comment' if later else 'no later tangentstorm request')
    return [('1 not draft', True, 'ready'), ('2 mergeable onto main', True, 'clean'),
            ('4 MinBot pass on head', True, 'pass'), ('5 CI green (Linux)', True, 'green'), row8]


@pytest.fixture(autouse=True)
def tests_set(monkeypatch):
    monkeypatch.setattr(S, 'TESTS', ('rs.yml', 'mna.yml'))


@pytest.mark.parametrize('label, comments, ready, hr', STATE_MATRIX)
def test_a_sweep_note_never_holds_row_8(label, comments, ready, hr):
    after, asks = COMMENTS[comments]
    full = {'number': 5, 'headRefOid': H, 'files': {'nodes': [{'path': 'web/x.ts'}]},
            'commits': {'nodes': [{'commit': {'committedDate': HEAD_AT}}]},
            'comments': {'nodes': [{'author': {'login': who}, 'body': body, 'createdAt': at}
                                   for who, body, at in after]}}
    g = G(runs={H: {'rs.yml': ok(), 'mna.yml': ok()}})
    g.update(fetch=lambda n, refresh=False: full,
             evaluate=lambda pr, hr_peers=None, scratch=None: (live_hr_gate_rows(pr), {}))
    f, out = F(), []
    a = card(5, labels=LABELS[label])
    cols = {board.STAGING: [a], board.READY: READY_HEAD[ready],
            board.HUMAN_REVIEW: [card(20 + i, head='e' * 40) for i in range(HR_FILL[hr])]}
    moved = place(g, f, out).run(cols)
    if asks:  # Michal's own request after the head still fails the gate
        assert moved[0] == (5, board.IN_PROGRESS) and 'gate failed' in f.failed[0][1]
        assert '8 no later human request' in f.failed[0][1]
    else:
        want = board.HUMAN_REVIEW if label == 'human-review' else board.READY
        assert moved[0] == (5, want) and f.failed == []
