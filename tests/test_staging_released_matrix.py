"""tangentswarm #733 (methodology #417, platform #1143): the Staging stall incident does not fire
for a PR that the Merging place moved on seconds ago.

The watchdog judges a board snapshot that can be SNAP_AGE s old, taken before the panes and
needs-input steps. So:
- before it reports a Staging PR, it reads the board (the cache that the place's own moves
  patch) and the place record again, and drops a PR that left Staging (class 1);
- a PR that the place released (stagingplace.last_left) less than PROMOTE_GRACE ago is no
  stall, even when the board still lists it in Staging;
- a PR in Staging with no place record and no promote result is still reported past the grace.

State matrix (rule #243): the Staging column empty and full (its cap is one PR; partly full is
the same as full) in the snapshot and in the fresh read; the place empty or holding the PR;
the PR left for Ready (an unlabeled PR), Human Review (a `human-review` PR) or In Progress
(sent back); Project 4 (the place's repo) and a release record of a Project 6 repo
(methodology: no Staging, so its record releases nothing on the platform board). The Auto
Review, Ready, Human Review and Final Review columns do not reach this code: the watchdog
reads only the Staging column and the place record. SWARM_WATCH off: no watchdog thread
(test_promote_drop_matrix.test_no_watchdog_thread_when_swarm_watch_is_off).
The knobs (PROMOTE_GRACE, TIMEOUT, TESTS) are set here with monkeypatch; the tests assert on
what they set.
"""
import pytest

from tangentswarm import board
from tangentswarm import stagingplace as S
from tangentswarm import watchdog as WD
from test_stagingplace import F, G, H, card, ok, place

MIN = 60
T0 = 1_000_000


@pytest.fixture(autouse=True)
def knobs(monkeypatch):
    monkeypatch.setattr(S, 'TIMEOUT', 90 * MIN)
    monkeypatch.setattr(WD, 'PROMOTE_GRACE', 10 * MIN)
    monkeypatch.setattr(S, 'TESTS', ('rs.yml', 'mna.yml'))


@pytest.fixture
def board_box(monkeypatch):
    """snap: the Staging PRs of the watchdog's snapshot; fresh: of the board read again."""
    from tangentswarm import boardcache
    box = {'snap': [], 'fresh': [], 'reads': 0}
    monkeypatch.setattr(boardcache, 'open_prs', lambda snap: [({'n': n}, {'number': n}) for n in snap['staging']])
    monkeypatch.setattr(boardcache, 'col', lambda it: board.STAGING)
    return box


class Rig:
    def __init__(self, box, recheck=None):
        self.box, self.alerts, self.incidents = box, [], []

        def alert(text, key, st=None):
            if any(k == key for _, k in self.alerts):
                return False
            self.alerts.append((text, key))
            return True

        def fresh():
            box['reads'] += 1
            return list(box['fresh'])
        self.w = WD.Watchdog(g={'gql': None}, alert=alert,
                             incident=lambda key, title, text: self.incidents.append((key, title, text)),
                             st=type('St', (), {})(), panes=object(), recheck=recheck or fresh)

    def look(self, now):
        return self.w.promote_pass({'staging': list(self.box['snap'])}, now)


def green_place(now, to=board.READY):
    """The place takes #5 in at now - 16 min and moves it on at now (platform #1143)."""
    labels = (board.HUMAN_REVIEW_LABEL,) if to == board.HUMAN_REVIEW else ()
    a = card(5, labels=labels)
    g, f, out = G(), F(), []
    place(g, f, out, now=now - 16 * MIN).run({board.STAGING: [a]})
    assert S.held(5)
    g.runs[H] = {'rs.yml': ok(), 'mna.yml': ok()}
    assert place(g, f, out, now=now).run({board.STAGING: [a]}) == [(5, to)]
    return g, f


# -- the issue's cases ----------------------------------------------------------------------

def test_a_pr_that_moved_to_ready_seconds_ago_is_no_incident(board_box):
    """Done when 1: the snapshot lists #5 in Staging; it moved to Ready 3 s ago; the place is
    empty. The board read again shows it gone."""
    board_box['snap'] = board_box['fresh'] = [5]
    r = Rig(board_box)
    r.look(T0 - 20 * MIN)  # the watchdog saw #5 in Staging before the place took it in
    green_place(T0)
    assert S.occupant() is None and S.last_left()['pr'] == 5
    board_box['fresh'] = []
    r.look(T0 + 3)
    assert r.incidents == [] and r.alerts == []


def test_a_pr_that_left_staging_since_the_snapshot_is_no_incident(board_box):
    """Class 1: the place record has no release (a place of an older version, or a hand move),
    but the board read again right before the alert shows #5 gone."""
    board_box['snap'] = board_box['fresh'] = [5]
    r = Rig(board_box)
    r.look(T0)
    assert board_box['reads'] == 0  # no stall: no read again
    board_box['fresh'] = []
    r.look(T0 + WD.PROMOTE_GRACE)
    assert r.incidents == [] and board_box['reads'] == 1
    assert not r.w.stall_since  # its clock is dropped


def test_a_released_pr_that_the_board_read_still_lists_is_no_incident_within_the_grace(board_box):
    """The fresh read is behind too (a cache patch that did not land): the place record says
    the place released #5 3 s ago."""
    board_box['snap'] = board_box['fresh'] = [5]
    r = Rig(board_box)
    r.look(T0 - 20 * MIN)
    green_place(T0)
    r.look(T0 + 3)
    assert r.incidents == []


def test_a_pr_in_staging_with_no_place_record_and_no_result_is_reported_past_the_grace(board_box):
    """Done when 2."""
    board_box['snap'] = board_box['fresh'] = [5]
    r = Rig(board_box)
    r.look(T0)
    r.look(T0 + WD.PROMOTE_GRACE - 1)
    assert r.incidents == []
    r.look(T0 + WD.PROMOTE_GRACE)
    assert len(r.incidents) == 1
    key, title, text = r.incidents[0]
    assert key == 'promote-stall:5' and title == 'Merging PRs do not move on' and 'no promote result' in text


def test_a_released_pr_still_in_staging_past_the_grace_is_reported(board_box):
    """The move went through for the place, but the board lists the card in Staging for the
    whole grace: that is a stall."""
    board_box['snap'] = board_box['fresh'] = [5]
    r = Rig(board_box)
    r.look(T0 - 20 * MIN)
    green_place(T0)
    r.look(T0 + WD.PROMOTE_GRACE)
    assert len(r.incidents) == 1 and r.incidents[0][0] == 'promote-stall:5'


# -- edge cases (classes 1, 3, 4 and 5) ---------------------------------------------------------

def test_a_failed_board_read_keeps_the_snapshot_answer(board_box):
    """Class 1, failure path: the read again fails; the stall is still reported, with a line."""
    board_box['snap'] = [5]

    def boom():
        raise OSError('no cache')
    r = Rig(board_box, recheck=boom)
    r.look(T0)
    lines = r.look(T0 + WD.PROMOTE_GRACE)
    assert len(r.incidents) == 1
    assert any('board not read again (OSError)' in ln for ln in lines)


def test_a_pr_that_only_the_fresh_read_lists_starts_its_clock_now(board_box):
    """Class 1: #6 entered Staging after the snapshot; it is judged from now, not reported."""
    board_box['snap'], board_box['fresh'] = [5], [6]
    r = Rig(board_box)
    r.look(T0)
    r.look(T0 + WD.PROMOTE_GRACE)
    assert r.incidents == []
    assert set(r.w.stall_since) == {6}


def test_a_release_record_of_another_repo_releases_nothing(board_box):
    """Class 4: #5 of methodology (Project 6) is not #5 of platform."""
    board_box['snap'] = board_box['fresh'] = [5]
    S.save({'waiting': {}, 'current': None,
            'left': {'pr': 5, 'repo': 'tangentcode/methodology', 'to': board.READY, 'at': T0 + WD.PROMOTE_GRACE - 3}})
    r = Rig(board_box)
    r.look(T0)
    r.look(T0 + WD.PROMOTE_GRACE)
    assert len(r.incidents) == 1


@pytest.mark.parametrize('left', [None, {'pr': 5}, {'pr': 5, 'repo': WD.REPO, 'at': 'x'},
                                  {'pr': 5, 'repo': WD.REPO, 'to': board.READY, 'at': T0 + 3 * WD.PROMOTE_GRACE}],
                         ids=['legacy place.json', 'no repo or time', 'bad time', 'time from the future'])
def test_a_legacy_or_odd_release_record_releases_nothing(board_box, left):
    """Class 3 (legacy state) and class 5: a place.json of an older version has no 'left'; a
    record with no repo, a bad time or a time after now releases nothing."""
    board_box['snap'] = board_box['fresh'] = [5]
    S.save({'waiting': {}, 'current': None, **({'left': left} if left else {})})
    r = Rig(board_box)
    r.look(T0)
    r.look(T0 + WD.PROMOTE_GRACE)
    assert len(r.incidents) == 1


def test_a_pr_that_the_place_took_in_again_is_judged_by_its_place_record(board_box):
    """Class 5: a release record of #5 is older than the place's new hold of #5."""
    board_box['snap'] = board_box['fresh'] = [5]
    S.save({'waiting': {}, 'left': {'pr': 5, 'repo': WD.REPO, 'to': board.AUTO_REVIEW, 'at': T0},
            'current': {'pr': 5, 'head': H, 'step': 'tests', 'started': T0, 'changed': T0, 'checked': T0}})
    r = Rig(board_box)
    r.look(T0)
    r.look(T0 + 5)
    assert r.incidents == []
    lim = S.TIMEOUT + WD.PROMOTE_GRACE
    r.look(T0 + lim)
    assert len(r.incidents) == 1 and r.incidents[0][0] == f'promote-stall:5@{T0}'


def test_a_failed_move_records_no_release():
    """Class 3: the move to Ready fails; the place keeps #5 and writes no release."""
    a = card(5)
    g, f, out = G(), F(), []
    place(g, f, out, now=T0 - 16 * MIN).run({board.STAGING: [a]})
    g.runs[H] = {'rs.yml': ok(), 'mna.yml': ok()}

    def fail(item, col):
        raise RuntimeError('move refused')
    g['move'] = fail
    with pytest.raises(RuntimeError):
        place(g, f, out, now=T0).run({board.STAGING: [a]})
    assert S.last_left() is None


def test_a_send_back_records_a_release_only_when_the_card_moved():
    """Class 3: send_back records In Progress only when flow.fail moved the card."""
    g, f, out = G(runs={H: {'rs.yml': ok('failure'), 'mna.yml': ok()}}), F(), []
    f.fail_ok = False
    real = f.fail
    f.fail = lambda p, reason, relay=None, text=None: real(p, reason, relay, text) and f.fail_ok
    assert place(g, f, out, now=T0).run({board.STAGING: [card(5)]}) == [(5, board.IN_PROGRESS)]
    assert S.last_left() is None
    f.fail_ok = True
    assert place(g, f, out, now=T0 + MIN).run({board.STAGING: [card(5)]}) == [(5, board.IN_PROGRESS)]
    assert S.last_left() == {'pr': 5, 'repo': S.Place(G(), F()).repo, 'to': board.IN_PROGRESS, 'at': T0 + MIN}


def test_a_dry_run_records_no_release():
    a = card(5)
    g, f, out = G(), F(), []
    place(g, f, out, now=T0 - 16 * MIN).run({board.STAGING: [a]})
    g.runs[H] = {'rs.yml': ok(), 'mna.yml': ok()}
    p = S.Place(g, f, dry_run=True, out=out.append, now=lambda: T0)
    p.leave(dict(a, branch='b5'), board.READY, 'dry')
    p._save()
    assert S.last_left() is None


# -- the matrix -------------------------------------------------------------------------------

# (name, snapshot Staging, fresh Staging, the place moved #5 on to (None: no place work),
#  release record repo, look at (s after T0), incident)
RELEASED_MATRIX = [
    ('Staging empty', [], [], None, None, WD.PROMOTE_GRACE, False),
    ('full, unlabeled PR moved to Ready, fresh read empty', [5], [], board.READY, None, 3, False),
    ('full, unlabeled PR moved to Ready, fresh read behind', [5], [5], board.READY, None, 3, False),
    ('full, human-review PR moved to Human Review, fresh read empty', [5], [], board.HUMAN_REVIEW, None, 3, False),
    ('full, human-review PR moved to Human Review, fresh read behind', [5], [5], board.HUMAN_REVIEW, None, 3, False),
    ('full, moved to Ready, still listed past the grace', [5], [5], board.READY, None, 'grace', True),
    ('full, moved to Ready, gone past the grace', [5], [], board.READY, None, 'grace', False),
    ('full, no place record, no result, past the grace', [5], [5], None, None, 'grace', True),
    ('full, Project 6 release record, past the grace', [5], [5], None, 'tangentcode/methodology', 'grace', True),
    ('full, Project 4 release record, within the grace', [5], [5], None, 'platform', 3, False),
]


@pytest.mark.parametrize('name,snap,fresh,to,repo,at,incident', RELEASED_MATRIX, ids=[x[0] for x in RELEASED_MATRIX])
def test_released_matrix(board_box, name, snap, fresh, to, repo, at, incident):
    board_box['snap'], board_box['fresh'] = snap, snap
    r = Rig(board_box)
    r.look(T0 - 20 * MIN)
    when = T0 + (WD.PROMOTE_GRACE if at == 'grace' else at)
    if to:
        green_place(T0, to)
    if repo:
        S.save({'waiting': {}, 'current': None,
                'left': {'pr': 5, 'repo': WD.REPO if repo == 'platform' else repo, 'to': board.READY, 'at': when - 3}})
    board_box['fresh'] = fresh
    r.look(when)
    assert bool(r.incidents) == incident
