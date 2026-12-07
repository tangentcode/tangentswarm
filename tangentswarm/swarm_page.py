"""swarm-page: publish the swarm page build to its static docroot (tangentswarm #246).

The swarm page client (app/swarm, web/js/swarm) is a Vite build. `npm run build` writes
dist/swarm: index.html plus hashed JS and CSS in assets/. This command copies that build
into a docroot (swarm.tangentcode.com: /web/serve/swarm.tangentcode.com) and records the
source sha in .deploy-sha. It does not build, and it does not touch nginx or any service.

Order, so a page that is open keeps working: the assets are copied first, then index.html
is replaced in one rename, then .deploy-sha. Old hashed assets stay, because an open page
can still load its lazy chunks.

    swarm-page publish --docroot DIR [--dist dist/swarm] [--sha SHA]
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

SHA_FILE = '.deploy-sha'


class PublishError(Exception):
    pass


def repo_dir() -> Path:
    """This checkout: the page source and its dist/ are here."""
    return Path(__file__).resolve().parent.parent


def check_build(dist: Path) -> None:
    """Refuse a build that is not the docroot layout: index.html and a non-empty assets/."""
    if not (dist / 'index.html').is_file():
        raise PublishError(f'no build at {dist}: index.html is missing (run npm run build)')
    assets = dist / 'assets'
    if not assets.is_dir() or not any(assets.iterdir()):
        raise PublishError(f'no build at {dist}: assets/ is missing or empty')


def head_sha(repo: Path | None = None) -> str:
    """The sha of the checkout the build came from. Refuses a checkout with changes to the page."""
    repo = repo or repo_dir()
    run = lambda *a: subprocess.run(['git', '-C', str(repo), *a], capture_output=True, text=True, check=True).stdout
    dirty = run('status', '--porcelain', '--', 'app', 'web', 'page', 'package.json',
                'package-lock.json', 'vite.config.mjs').strip()
    if dirty:
        raise PublishError(f'the page source has local changes, so no sha names it:\n{dirty}')
    return run('rev-parse', 'HEAD').strip()


def publish(dist: Path, docroot: Path, sha: str) -> list[str]:
    """Copy the build in dist into docroot and write .deploy-sha. Returns the files written."""
    check_build(dist)
    if not docroot.is_dir():
        raise PublishError(f'no docroot at {docroot}')
    written = []
    for src in sorted(p for p in dist.rglob('*') if p.is_file() and p.name != 'index.html'):
        rel = src.relative_to(dist)
        (docroot / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, docroot / rel)
        written.append(str(rel))
    for name, copy in (('index.html', lambda tmp: shutil.copy2(dist / 'index.html', tmp)),
                       (SHA_FILE, lambda tmp: tmp.write_text(sha + '\n'))):
        tmp = docroot / f'.{name}.tmp'
        copy(tmp)
        os.replace(tmp, docroot / name)
        written.append(name)
    return written


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog='swarm-page', description='Publish the swarm page build to a docroot.')
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('publish', help='copy dist/swarm into the docroot and write .deploy-sha')
    p.add_argument('--docroot', required=True, type=Path)
    p.add_argument('--dist', type=Path, help='the build to publish (default: dist/swarm in this checkout)')
    p.add_argument('--sha', help='the source sha to record (default: HEAD of this checkout)')
    a = ap.parse_args(argv)
    try:
        sha = a.sha or head_sha()
        written = publish(a.dist or repo_dir() / 'dist' / 'swarm', a.docroot, sha)
    except (PublishError, subprocess.CalledProcessError) as e:
        print(f'swarm-page: {e}', file=sys.stderr)
        return 1
    print(f'swarm-page: published {sha} to {a.docroot} ({len(written)} files)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
