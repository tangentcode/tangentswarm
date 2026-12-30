"""tests/pairwise.py (tangentswarm #1010): the cells of the state matrices lose no pair."""
import itertools

import pytest

from pairwise import each, pairs

AXES = [('ab', 'cde'), ('ab', 'cde', 'fghij', 'kl'), ('abcdefg', 'hi', 'jk', 'lm'), ('a', 'bc', 'de')]


@pytest.mark.parametrize('axes', AXES)
def test_pairs_holds_each_pair_of_values_and_each_cell_once(axes):
    cells = pairs(*axes)
    for (i, a), (j, b) in itertools.combinations(enumerate(axes), 2):
        assert {(c[i], c[j]) for c in cells} == set(itertools.product(a, b))
    assert len(set(cells)) == len(cells) and set(cells) <= set(itertools.product(*axes))
    assert pairs(*axes) == cells  # a fixed order: the test ids do not change from run to run


def test_pairs_takes_equal_and_unhashable_values():
    assert pairs([[], []], [{}], ['x']) == [([], {}, 'x'), ([], {}, 'x')]


@pytest.mark.parametrize('axes', AXES)
def test_each_holds_each_value(axes):
    cells = each(*axes)
    assert [set(column) for column in zip(*cells)] == [set(a) for a in axes]
    assert len(cells) == max(map(len, axes))
