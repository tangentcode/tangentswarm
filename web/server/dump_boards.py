#!/usr/bin/env python3
"""The swarm's project boards, for the /status/ Boards view (read-only, no GitHub call).

It prints tangentswarm.board.BOARDS (built from the tangentswarm config.toml) as JSON:
number, owner, repos, name and the configured Status column names in config order. Node ids,
option ids and bot files are left out. "labels" is the short label of each board on the grid,
keyed owner/number (webconfig.board_labels, tangentswarm #512). "prefixes" is the ticket
prefix of a repo, keyed owner/repo (webconfig.repo_prefixes, tangentswarm #770).
"no_ticket_columns" names the columns that do not accept an open issue
(colsweep.NO_TICKET_COLS, tangentswarm #832). "tracking_only" and "card_icon" give the shape
of a board's issue cards (tangentswarm #1017). The Node server adds the other open projects of
the owners from GitHub (web/server/board-list.mts).
"""
import json
import os
import sys

import webconfig  # noqa: E402  (puts the tangentswarm checkout on sys.path)


def main():
    try:
        from tangentswarm import board, colsweep
        # tangentswarm #594: one row for each GitHub project. Project 4 can have two parts (the
        # staging board and its flow part): its row has the repos and the names of both.
        boards = [{
            'number': b.number,
            'owner': b.owner,
            'repos': list(board.project_repos(b)),
            'name': ' + '.join(dict.fromkeys(x.name for x in board.parts(b))),
            'columns': [c for c, opt in b.option.items() if opt],
            'tracking_only': b.tracking_only,  # tangentswarm #1017
            'card_icon': b.card_icon,
        } for b in board.projects()]
        print(json.dumps({'ok': True, 'boards': boards, 'labels': webconfig.board_labels(),
                          'prefixes': webconfig.repo_prefixes(),
                          'no_ticket_columns': sorted(board.event_names(*colsweep.NO_TICKET_COLS))}))
        return 0
    except Exception as e:
        print(json.dumps({'ok': False, 'error': f'{type(e).__name__}: {e}'}))
        return 1


if __name__ == '__main__':
    sys.exit(main())
