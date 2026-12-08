#!/usr/bin/env python3
"""The swarm's project boards, for the /status/ Boards view (read-only, no GitHub call).

It prints tangentswarm.board.BOARDS (built from the tangentswarm config.toml) as JSON:
number, owner, repos and the configured Status column names in config order. Node ids, option
ids and bot files are left out.
"""
import json
import os
import sys

import webconfig  # noqa: E402,F401  (puts the tangentswarm checkout on sys.path)


def main():
    try:
        from tangentswarm import board
        boards = [{
            'number': b.number,
            'owner': b.owner,
            'repos': list(b.repos),
            'columns': [c for c, opt in b.option.items() if opt],
        } for b in board.BOARDS]
        print(json.dumps({'ok': True, 'boards': boards}))
        return 0
    except Exception as e:
        print(json.dumps({'ok': False, 'error': f'{type(e).__name__}: {e}'}))
        return 1


if __name__ == '__main__':
    sys.exit(main())
