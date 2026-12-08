#!/usr/bin/env python3
"""Print the web/ server settings as one JSON object (webconfig.settings()).

The Node server runs this once at start, with no arguments. Read-only.
"""
import json
import sys


def main():
    try:
        import webconfig
        print(json.dumps({'ok': True, **webconfig.settings()}))
        return 0
    except Exception as e:
        print(json.dumps({'ok': False, 'error': f'{type(e).__name__}: {e}'}))
        return 1


if __name__ == '__main__':
    sys.exit(main())
