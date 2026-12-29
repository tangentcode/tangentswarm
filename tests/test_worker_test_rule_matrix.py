"""tangentswarm #746: every worker relay asks for ultra-targeted test runs, and no relay asks for
test counts. Staging and the Merge Queue run the full checks, so a worker runs only the exact
test files it adds or changes, through ~/bin/test-slot (runners.TEST_RULE).

State matrix (AGENTS.md, #243): the change is the relay text only. A row is one relay that a
board-flow path sends: the Merging place send-back (from Staging and refused at entry from
Auto Review), the Staging pull fail, the pre-staging smoke reject, the conflict relays and the
Ready fix-in-place relay; each for a local worker and a cloud agent (Project 4 and Project 6
workers get the same text). Column fill, the head of Ready and feature flags do not change the
text, so those cells are not reachable.
"""
import pytest

from tangentswarm import advance, board, flow, launcher, prestaging, runners, stacked
from tangentswarm import stagingplace as P

OLD = ('test counts', 'run the tests', 'Run the tests')
CLOUD_TEST = dict(runners.SWAPS)[runners.TEST_RULE]


class _Flow:
    """A stand-in for flow.Flow: keeps the relay that fail() gets."""
    def __init__(self):
        self.sent, self.did = [], []

    def fail(self, p, reason, relay=None, text=None):
        self.sent.append(text)
        return True


def place_send_back(frm=board.STAGING, **kw):
    """Place.send_back with no text: the relay that its worker gets."""
    pl = P.Place.__new__(P.Place)
    pl.f, pl.g, pl.d, pl.dry, pl.repo = _Flow(), {'place_comment': lambda *a: None}, {}, False, 'o/r'
    pl.out, pl.now = (lambda line: None), (lambda: 1000)
    pl.send_back({'number': 7, 'head': 'a' * 40, 'item': 'I7'}, 'red tests', frm=frm, **kw)
    return pl.f.sent


def smoke_reject():
    ps = prestaging.Prestaging.__new__(prestaging.Prestaging)
    ps.f = _Flow()
    ps.reject({'number': 7}, 'HTTP 500 on /')
    return ps.f.sent[0]


def flow_fail(monkeypatch, tmp_path):
    """Flow.fail with no text: the default relay goes to the worker and to the relay file."""
    monkeypatch.setattr(flow, 'RELAY_DIR', tmp_path)
    monkeypatch.setattr(flow, 'drop_pull', lambda n: None)
    monkeypatch.setattr(board, 'move_card', lambda *a, **k: None)
    from tangentswarm import moves
    monkeypatch.setattr(moves, 'log_move', lambda *a, **k: None)
    f = flow.Flow.__new__(flow.Flow)
    f.dry, f.did, f.g, sent = False, [], None, []
    f.to_worker = lambda p, text, path: sent.append(text) or (False, 'told')
    f.change = lambda line: None
    assert f.fail({'number': 7, 'item': 'I7', 'head': 'a' * 40}, 'it conflicts')
    assert (tmp_path / 'relay-7-gate.md').read_text() == sent[0] + '\n'
    return sent[0]


RELAYS = {
    'staging place send-back (Staging)': lambda mp, tp: place_send_back()[0],
    'staging place refused at entry (Auto Review)': lambda mp, tp: place_send_back(board.AUTO_REVIEW)[0],
    'staging place send-back with a failing log': lambda mp, tp: place_send_back(log='FAILED tests/test_x.py')[0],
    'staging pull fail (Flow.fail default)': flow_fail,
    'pre-staging smoke reject': lambda mp, tp: smoke_reject(),
    'staging pull: merge main': lambda mp, tp: flow.merge_main_text(7, 'it conflicts'),
    'ready fix in place: tests': lambda mp, tp: flow.fix_text(7, 'b7', 'tests', 'its tests fail'),
    'ready fix in place: conflict': lambda mp, tp: flow.fix_text(7, 'b7', 'conflict', 'it conflicts'),
    'ready fix in place: no branch': lambda mp, tp: flow.fix_text(7, '', 'tests', 'its tests fail'),
    'preview branch conflict (Ready)': lambda mp, tp: flow.vn_text(
        7, 'b7', {'vbranch': 'v7', 'head': 'a' * 40, 'files': ['x.py'], 'base': 'main'}),
    'preview branch conflict (Staging)': lambda mp, tp: flow.vn_text(
        7, 'b7', {'vbranch': 'v7', 'head': 'a' * 40, 'files': ['x.py'], 'base': 'main'}, col=board.STAGING),
    'preview branch with markers left': lambda mp, tp: flow.vn_text(
        7, 'b7', {'vbranch': 'v7', 'head': 'a' * 40, 'bad_tip': 'b' * 40}),
    'auto review conflict': lambda mp, tp: advance.conflict_rework_text(7, 'a' * 40),
    'auto review stacked commits': lambda mp, tp: stacked.rework_text('o/r', 7, 'a' * 40, 'stacked'),
}

STATE_MATRIX = [(name, runner) for name in RELAYS for runner in runners.RUNNERS]


@pytest.mark.parametrize('name,runner', STATE_MATRIX)
def test_each_relay_asks_for_the_exact_test_files_and_no_test_counts(name, runner, monkeypatch, tmp_path):
    text = runners.for_runner(RELAYS[name](monkeypatch, tmp_path), runner, 7)
    for old in OLD:
        assert old not in text, (name, old)
    if runner == runners.LOCAL:
        assert runners.TEST_RULE in text and '~/bin/test-slot' in text
    else:  # a cloud agent has no test-slot: it gets the swap, word for word
        assert CLOUD_TEST in text and 'test-slot' not in text


def test_the_brief_and_the_relays_say_the_one_rule():
    """One rule in one place: the brief carries it, and its cloud swap pairs with it."""
    assert runners.TEST_RULE in launcher.brief_text(746, 't', 'b', 750)
    assert runners.TEST_RULE in dict((old, old) for old, _ in runners.SWAPS)
    assert 'test-slot' not in launcher.brief_text(746, 't', 'b', 750, runner=runners.CLOUD)


def test_a_given_relay_text_is_kept_as_is():
    """A caller that passes its own relay (the smoke reject) is not replaced by the default."""
    assert place_send_back(text='custom relay') == ['custom relay']


def test_every_brief_says_that_a_slot_wait_is_not_a_question():
    """tangentswarm #909: a platform and a Project 6 brief; a cloud agent has no test slot."""
    from tangentswarm import tslaunch
    import inspect
    text = launcher.brief_text(746, 't', 'b', 750)
    assert runners.SLOT_RULE in text and runners.NO_DECISION_RULE in text
    cloud = launcher.brief_text(746, 't', 'b', 750, runner='cloud')
    assert runners.SLOT_RULE not in cloud and runners.NO_DECISION_RULE in cloud
    assert inspect.getsource(tslaunch).count('{runners.SLOT_RULE} {runners.NO_DECISION_RULE}') == 2
