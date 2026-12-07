"""Tests for swarm-page publish: the swarm page build goes to its docroot with .deploy-sha (#246)."""

import subprocess

import pytest

from tangentswarm import swarm_page
from tangentswarm.swarm_page import PublishError, head_sha, main, publish


def build(tmp_path, html='<script src="/assets/swarm-AbCd1234.js"></script>'):
    dist = tmp_path / 'dist'
    (dist / 'assets').mkdir(parents=True)
    (dist / 'index.html').write_text(html)
    (dist / 'assets' / 'swarm-AbCd1234.js').write_text('js')
    (dist / 'assets' / 'index-EfGh5678.css').write_text('css')
    return dist


def test_publish_writes_index_assets_and_sha(tmp_path):
    dist, docroot = build(tmp_path), tmp_path / 'docroot'
    docroot.mkdir()
    written = publish(dist, docroot, 'abc123')
    assert (docroot / 'index.html').read_text() == (dist / 'index.html').read_text()
    assert (docroot / 'assets' / 'swarm-AbCd1234.js').read_text() == 'js'
    assert (docroot / '.deploy-sha').read_text() == 'abc123\n'
    assert written[-2:] == ['index.html', '.deploy-sha']
    assert sorted(p.name for p in docroot.iterdir()) == ['.deploy-sha', 'assets', 'index.html']


def test_publish_keeps_old_assets_and_other_files(tmp_path):
    dist, docroot = build(tmp_path), tmp_path / 'docroot'
    (docroot / 'assets').mkdir(parents=True)
    (docroot / 'assets' / 'swarm-Old00000.js').write_text('old')
    (docroot / 'index.html').write_text('old page')
    (docroot / '.deploy-sha').write_text('old\n')
    publish(dist, docroot, 'new')
    assert (docroot / 'assets' / 'swarm-Old00000.js').read_text() == 'old'
    assert (docroot / 'index.html').read_text() != 'old page'
    assert (docroot / '.deploy-sha').read_text() == 'new\n'


@pytest.mark.parametrize('broken', ['no-index', 'no-assets', 'empty-assets'])
def test_publish_refuses_a_broken_build_and_changes_nothing(tmp_path, broken):
    dist, docroot = build(tmp_path), tmp_path / 'docroot'
    docroot.mkdir()
    (docroot / 'index.html').write_text('live')
    if broken == 'no-index':
        (dist / 'index.html').unlink()
    else:
        for f in (dist / 'assets').iterdir():
            f.unlink()
        if broken == 'no-assets':
            (dist / 'assets').rmdir()
    with pytest.raises(PublishError, match='no build'):
        publish(dist, docroot, 'sha')
    assert sorted(p.name for p in docroot.iterdir()) == ['index.html']
    assert (docroot / 'index.html').read_text() == 'live'


def test_publish_refuses_a_missing_docroot(tmp_path):
    with pytest.raises(PublishError, match='no docroot'):
        publish(build(tmp_path), tmp_path / 'nope', 'sha')


def git(repo, *args):
    subprocess.run(['git', '-C', str(repo), *args], check=True, capture_output=True)


def repo_with_page(tmp_path):
    repo = tmp_path / 'repo'
    (repo / 'app' / 'swarm').mkdir(parents=True)
    (repo / 'app' / 'swarm' / 'index.html').write_text('page')
    (repo / 'README.md').write_text('readme')
    git(repo, 'init', '-q')
    git(repo, 'add', '.')
    git(repo, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-qm', 'page')
    return repo


def test_head_sha_names_a_clean_checkout(tmp_path):
    repo = repo_with_page(tmp_path)
    sha = subprocess.run(['git', '-C', str(repo), 'rev-parse', 'HEAD'], capture_output=True, text=True).stdout.strip()
    (repo / 'README.md').write_text('changed, not page source')
    assert head_sha(repo) == sha


def test_head_sha_refuses_changes_to_the_page_source(tmp_path):
    repo = repo_with_page(tmp_path)
    (repo / 'app' / 'swarm' / 'index.html').write_text('changed')
    with pytest.raises(PublishError, match='local changes'):
        head_sha(repo)


def test_main_publishes_and_reports_errors(tmp_path, capsys):
    dist, docroot = build(tmp_path), tmp_path / 'docroot'
    docroot.mkdir()
    assert main(['publish', '--docroot', str(docroot), '--dist', str(dist), '--sha', 'cafe']) == 0
    assert (docroot / '.deploy-sha').read_text() == 'cafe\n'
    assert main(['publish', '--docroot', str(tmp_path / 'nope'), '--dist', str(dist), '--sha', 'x']) == 1
    assert 'no docroot' in capsys.readouterr().err


def test_main_takes_the_sha_from_the_checkout(tmp_path, monkeypatch):
    dist, docroot = build(tmp_path), tmp_path / 'docroot'
    docroot.mkdir()
    monkeypatch.setattr(swarm_page, 'head_sha', lambda: 'from-head')
    assert main(['publish', '--docroot', str(docroot), '--dist', str(dist)]) == 0
    assert (docroot / '.deploy-sha').read_text() == 'from-head\n'
