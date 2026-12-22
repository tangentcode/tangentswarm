"""State matrix of tangentswarm #835 (matrix rule #243): the column of the one PR on staging is
named Merging in every note, log line, comment and relay of the place. Its internal key stays
"Pending" (board.STAGING), and every GitHub call and comparison uses the key.

Axes:
  - the move: into Merging (from Auto Review or Merge Queue), and out of it to Human Review,
    Ready, Auto Review (a new head) or Merge Queue (a Cancel);
  - the first try of the move: it works, or it hits the GitHub rate limit;
  - the card after the rate limit: still in its column, or moved by a person.
Project 4 only: Project 6 has no staging site, so no Place runs there. The fill counts and the
Ready head do not matter to a move that is already chosen, and the change reads no feature flag.
"""
import itertools

import pytest

from tangentswarm import board, cardmove, moves, stagingplace as S

from test_stagingplace import F, G, card, place

AR, MQ, ST, RD, HR, IP = (board.AUTO_REVIEW, board.MERGE_QUEUE, board.STAGING, board.READY,
                          board.HUMAN_REVIEW, board.IN_PROGRESS)
LIMIT = 'gh: API rate limit exceeded for user ID 1'
NAME = 'Merging'

ROUTES = [(AR, ST), (MQ, ST), (ST, HR), (ST, RD), (ST, AR), (ST, MQ)]
STATE_MATRIX = list(itertools.product(ROUTES, ('works', 'limited', 'limited, moved by hand')))


@pytest.fixture
def log(monkeypatch, tmp_path):
    path = tmp_path / 'moves.log'
    monkeypatch.setattr(moves, 'LOG', path)
    return path


def rig(frm, first):
    """g whose first move is rate-limited (or not); the card reads as in frm, or moved by hand."""
    g, tries = G(), []
    now = IP if first == 'limited, moved by hand' else frm
    ids = {**board.OPTION, MQ: 'opt-mq'}

    def move(item, col):
        tries.append(col)
        if first != 'works' and len(tries) == 1:
            raise RuntimeError(LIMIT)
        g.moves.append((item, col))
    g['move'] = move
    g['gql'] = lambda q, **v: {'node': {'fieldValueByName': {'name': board.shown(now), 'optionId': ids[now]}}}
    return g


def do(p, frm, to):
    if to == ST:
        p.enter(card(5), frm=frm)
    elif to == MQ:  # Place.cancel moves the card with _move
        p._move(card(5), to, frm, 'canceled')
    else:
        p.leave(card(5), to, 'a note')


@pytest.mark.parametrize('route,first', STATE_MATRIX, ids=lambda v: v if isinstance(v, str) else ' to '.join(v))
def test_each_move_names_merging_and_survives_a_rate_limit(monkeypatch, log, route, first):
    frm, to = route
    monkeypatch.setitem(board.BY_ID, 'opt-mq', MQ)
    g, out = rig(frm, first), []
    p = place(g, F(), out)
    if first == 'limited, moved by hand':  # class 1: the retry never undoes a move by a person
        with pytest.raises(cardmove.Changed):
            do(p, frm, to)
        assert g.moves == [] and not log.exists() and out == []  # class 3: no success recorded
        return
    do(p, frm, to)
    assert g.moves == [('I5', to)]  # the GitHub move uses the internal key
    shown = [NAME if c == ST else c for c in route]
    assert out[0].startswith(f'place: #5 {shown[0]} -> {shown[1]}: ')
    row = log.read_text().splitlines()[0].split('\t')
    assert row[3:5] == shown and row[8].startswith('Merging place: ')


@pytest.mark.parametrize('frm,left', [
    (ST, 'left the Merging place'), (AR, 'may not enter the Merging place'), (MQ, 'may not enter the Merging place'),
    (board.PRE_MERGE, 'did not pass the Pre-Merge checks')])
def test_the_send_back_comment_and_relay_say_merging(frm, left):
    g, f = G(), F()
    texts = []
    f.fail = lambda p, reason, relay=None, text=None, send=True: texts.append(text) or True
    place(g, f, []).send_back(card(5), 'tests failed', frm=frm)
    body = g.comments[0][1]
    assert left in texts[0]
    assert ('(Pre-Merge, mechanical)' if frm == board.PRE_MERGE else '(Merging place, mechanical)') in body
    assert 'Staging' not in body + texts[0]
