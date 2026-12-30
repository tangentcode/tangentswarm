"""Small sets of cells for a state matrix (tangentswarm #1010).

itertools.product of four axes runs each pair of values many times. These two give fewer cells:

  pairs(*axes)  each value of each axis, and each pair of values of two axes, is in a cell;
  each(*axes)   each value of each axis is in a cell: for cells where the code must read none
                of the axes (the outcome is the same in all of them).

The order is fixed: the same axes give the same cells on each run.

An axis value that ends the code early hides the other axes ("tests off", a board with no
staging). Do not mix it into pairs(): give it cells of its own. A rule that reads three axes at
once needs the full product of those three: pass that product as one axis, or add its cells.
"""
import itertools


def pairs(*axes):
    """Cells (tuples with one value of each axis) that hold each pair of values of two axes."""
    axes = [list(a) for a in axes]
    every = list(itertools.product(*(range(len(a)) for a in axes)))

    def of(cell):
        return set(itertools.combinations(enumerate(cell), 2))
    left, cells = set().union(*map(of, every)), []
    while left:
        cells.append(max(every, key=lambda c: len(of(c) & left)))  # the first of the best
        left -= of(cells[-1])
    return [tuple(a[i] for a, i in zip(axes, c)) for c in cells]


def each(*axes):
    """As many cells as the longest axis has values; the shorter axes start again."""
    axes = [list(a) for a in axes]
    return [tuple(a[i % len(a)] for a in axes) for i in range(max(map(len, axes)))]
