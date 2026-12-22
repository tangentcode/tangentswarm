"""The state matrix for board-flow changes (tangentswarm #243): which files are board flow,
which tests count as matrix tests, the merge rule, and which issue texts get the brief
section. Pure functions: no network."""
import pytest

from tangentswarm import p6launch as L, statematrix as S

TS = 'tangentcode/tangentswarm'
METH = 'tangentcode/methodology'


@pytest.mark.parametrize('path, flow', [
    ('tangentswarm/fill.py', True),
    ('tangentswarm/promoted.py', True),
    ('tangentswarm/boardflow.py', True),
    ('tangentswarm/stagingplace.py', True),
    ('tangentswarm/prestaging.py', True),
    ('tangentswarm/watchdog.py', True),
    ('tangentswarm/readymerge.py', True),
    ('./tangentswarm/fill.py', True),
    ('tangentswarm/fill.pyc', False),
    ('tangentswarm/queue/fill.py', False),
    ('tests/test_fill.py', False),
    ('docs/fill.py', False),
    ('tangentswarm/board.py', False),
    ('', False),
    (None, False),
])
def test_board_flow_files(path, flow):
    assert S.is_board_flow(path) is flow


@pytest.mark.parametrize('path, matrix', [
    ('tests/test_fill_matrix.py', True),
    ('tests/test_matrix.py', True),
    ('tests/test_statematrix.py', True),
    ('tests/test_fill.py', False),
    ('tests/fill_matrix.py', False),
    ('tests/test_fill_matrix.txt', False),
    ('docs/test_fill_matrix.py', False),
    ('tests/sub/test_fill_matrix.py', False),
])
def test_matrix_test_files(path, matrix):
    assert S.is_matrix_test(path) is matrix


# STATE_MATRIX of the merge rule: (changed paths, complete list, refused)
STATE_MATRIX = [
    ([], True, False),                                                             # nothing changed
    (['README.md', 'tangentswarm/board.py'], True, False),                         # no board-flow file
    (['tangentswarm/fill.py'], True, True),                                        # flow, no test
    (['tangentswarm/fill.py', 'tests/test_fill.py'], True, True),                  # a test, not a matrix test
    (['tangentswarm/fill.py', 'tests/test_fill_matrix.py'], True, False),          # flow and matrix test
    (['tangentswarm/watchdog.py', 'tangentswarm/fill.py', 'tests/test_fill_matrix.py'], True, False),
    (['tests/test_fill_matrix.py'], True, False),                                  # matrix test only
    (['tangentswarm/fill.py'], False, True),                                       # cut off, flow seen
    (['README.md'], False, True),                                                  # cut off: fail closed
    (['README.md', 'tests/test_fill_matrix.py'], False, False),                    # cut off, matrix seen
]


@pytest.mark.parametrize('paths, complete, refused', STATE_MATRIX)
def test_missing_matrix_test(paths, complete, refused):
    why = S.missing_matrix_test(paths, complete=complete)
    assert bool(why) is refused
    if refused:
        assert '#243' in why


def test_the_reason_names_the_changed_board_flow_files():
    why = S.missing_matrix_test(['tangentswarm/watchdog.py', 'tangentswarm/fill.py', 'README.md'])
    assert 'tangentswarm/fill.py, tangentswarm/watchdog.py' in why and 'README.md' not in why


@pytest.mark.parametrize('text, touches', [
    ('Fix the pull count in fill.py', True),
    ('`readymerge.py` merges twice', True),
    ('watchdog.py wakes too often', True),
    ('With Final Review full, the fill requests two pulls', True),
    ('Promote from Ready to Human Review', True),
    ('The Merging cascade stalls', True),
    ('The Staging cascade stalls', True),                    # the name before #795
    ('Open a pull request and mark it ready', False),        # "pull request" and a lowercase "ready"
    ('Mark the PR Ready when the pull request is green', False),
    ('Add a column to the swarm page', False),
    ('The fill color of the chart', False),                  # a flow word with no column
    ('Human Review has a typo in its label', False),         # a column with no flow word
    ('refill.py is a new tool', False),
    ('', False),
    (None, False),
])
def test_touches_board_flow(text, touches):
    assert S.touches_board_flow(text) is touches


def brief(repo=TS, title='Fill Staging from Ready', spec=''):
    return L.brief_text(repo, 243, title, 'b', 279, '/ver/x', spec=spec)


def test_a_board_flow_brief_has_the_matrix_section_before_the_spec():
    text = brief(spec='Change fill.py.')
    assert '## State matrix (board-flow change)' in text
    assert text.index('## State matrix') < text.index('## The issue text at launch')
    for cell in ('empty, partly', 'full (at its cap', '`human-review`', 'Project 4', 'Project 6',
                 'on and off', 'one table-driven test row', '## State matrix` section',
                 'tests/test_*matrix*.py'):
        assert cell in text, cell
    for f in S.BOARD_FLOW_FILES:
        assert f'`{f}`' in text, f


def test_the_title_alone_can_make_it_a_board_flow_brief():
    assert '## State matrix' in brief(title='Watchdog: fill Human Review again', spec='No file named.')


def test_other_briefs_have_no_matrix_section():
    assert '## State matrix' not in brief(title='Swarm page: dark mode', spec='Add a dark theme.')


def test_a_methodology_issue_with_the_same_text_gets_no_matrix_section():
    # the board-flow files are only in tangentswarm: the same words in methodology are docs
    assert '## State matrix' in brief(TS, spec='Change fill.py.')
    assert '## State matrix' not in brief(METH, spec='Change fill.py.')


def test_the_section_is_ascii():
    assert all(ord(c) < 128 for c in S.matrix_section())
