"""State matrix of tangentswarm #618 (matrix rule #243): every start of the staging deploy is
`sudo -n systemctl start --no-block deploy-hook-reconcile.service` (the tcode receiver, which
deploys every staging site behind origin/work, PTW first). Never ptw-staging-deploy.service.

The change reaches two callers of stagingdeploy.start:
  - Flow.pushed_work (after each push to work);
  - Promoter.deploy_watch (PTW's .deploy-sha changed and is behind origin work).

Axes:
  - caller: a push to work, a deploy_watch tick;
  - PTW's .deploy-sha against origin work: first look, same as work, behind work;
  - the start: succeeds, fails with rc != 0 (no sudoers line yet), raises;
  - SWARM_STAGING_DEPLOY_START: unset (on), '1', '0' (off).
The column fill (Auto Review, Ready, Human Review, Final Review, Staging) and the labels at the
head of Ready do not reach this code: it reads only the .deploy-sha files and origin work.
Project 6 has no staging site: deploy_watch finds no 'ptw' site and starts nothing (a row).
"""
import itertools
import subprocess

import pytest

from tangentswarm import flow, promoted as P, stagingdeploy

from pairwise import each

UNIT = 'deploy-hook-reconcile.service'
ARGV = ('sudo', '-n', '/usr/bin/systemctl', 'start', '--no-block', UNIT)


def shell(result, calls):
    def sh(*argv, **kw):
        calls.append(argv)
        if result == 'raises':
            raise OSError('no sudo')
        rc = 0 if result == 'ok' else 1
        return subprocess.CompletedProcess(argv, rc, '', '' if rc == 0 else 'a password is required')
    return sh


def real_start(result, calls):
    return lambda why='', sh=None: stagingdeploy.REAL_START(why, sh=shell(result, calls))


def expect(note, calls, result, flag):
    if flag == '0':
        assert calls == [] and 'off' in note and 'timer deploys' in note
        return
    assert calls == [ARGV]
    assert 'ptw-staging-deploy' not in note
    if result == 'ok':
        assert note.startswith('started deploy-hook-reconcile (')
    else:
        assert note.startswith('staging deploy start failed') and 'timer deploys' in note


RESULTS = ('ok', 'rc=1', 'raises')
FLAGS = (None, '1', '0')
PUSH = list(itertools.product(RESULTS, FLAGS))


@pytest.mark.parametrize('result,flag', PUSH)
def test_a_push_to_work_starts_the_receiver(monkeypatch, result, flag):
    if flag is None:
        monkeypatch.delenv('SWARM_STAGING_DEPLOY_START', raising=False)
    else:
        monkeypatch.setenv('SWARM_STAGING_DEPLOY_START', flag)
    calls = []
    monkeypatch.setattr(stagingdeploy, 'start', real_start(result, calls))
    notes = []
    f = flow.Flow(dry_run=False, out=lambda line: None, g={}, now=lambda: 1)
    monkeypatch.setattr(f, 'note', notes.append)
    f.pushed_work('a' * 40, '#7')
    assert len(notes) == 1
    expect(notes[0], calls, result, flag)


# (PTW's .deploy-sha on the first look, then on the second; origin work; is there a start)
WATCH = [
    ('first look only', ['b' * 40], 'c' * 40, False),
    ('same as work', ['a' * 40, 'c' * 40], 'c' * 40, False),
    ('behind work', ['a' * 40, 'b' * 40], 'c' * 40, True),
    ('project 6: no ptw site', [None, None], 'c' * 40, False),
]
WATCH_ROWS = [(*w, r, fl) for w in WATCH  # w[3]: it starts, so the result and the flag count
              for r, fl in (itertools.product if w[3] else each)(RESULTS, FLAGS)]


@pytest.mark.parametrize('cell,shas,work,starts,result,flag', WATCH_ROWS)
def test_deploy_watch_starts_the_receiver_when_ptw_is_behind(monkeypatch, cell, shas, work, starts, result, flag):
    if flag is None:
        monkeypatch.delenv('SWARM_STAGING_DEPLOY_START', raising=False)
    else:
        monkeypatch.setenv('SWARM_STAGING_DEPLOY_START', flag)
    sites = {}
    p = P.Promoter(g={'served_all': lambda: [(k, f'{k}.example', v, None) for k, v in sites.items()]})
    p.queue_cascade = lambda why, now=None: None
    p.poke = lambda: None
    calls = []
    start = real_start(result, calls)
    notes = []
    for sha in shas:
        sites.clear()
        sites.update({'work': 'w' * 40} if sha is None else {'ptw': sha, 'work': 'w' * 40})
        notes += [n for n in p.deploy_watch(work_sha=lambda: work, start=start) if 'deploy' in n and 'start' in n]
    if not starts:
        assert calls == [] and notes == []
        return
    assert len(notes) == 1
    expect(notes[0], calls, result, flag)
