"""tangentswarm #209 (carries #121): pre-staging is built and smoke tested in its own checkout
and port, and only a passed tree is redeployed to staging. No network: git runs on local
repos only, and the build, the server and the HTTP reads are fakes."""
import subprocess

import pytest

from tangentswarm import board, flow, prestaging, stagingdeploy

RD, ST, HR = board.READY, board.STAGING, board.HUMAN_REVIEW


def run(cwd, *a):
    return subprocess.run(['git', *a], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


class Scratch:
    def __init__(self, path, main):
        self.dir, self.main = str(path), main

    def ensure_main(self):
        return self.main

    def ensure(self, *a):
        pass


@pytest.fixture
def world(tmp_path):
    w = tmp_path / 'w'
    w.mkdir()
    run(w, 'init', '-q', '-b', 'main')
    run(w, 'config', 'user.email', 't@example.com')
    run(w, 'config', 'user.name', 't')
    (w / 'a.txt').write_text('1\n')
    run(w, 'add', '.')
    run(w, 'commit', '-qm', 'base')
    main = run(w, 'rev-parse', 'HEAD')

    def branch(name, path, text, base=main):
        run(w, 'checkout', '-q', '-b', name, base)
        (w / path).write_text(text)
        run(w, 'add', '.')
        run(w, 'commit', '-qm', name)
        return run(w, 'rev-parse', 'HEAD')
    h = dict(main=main, hr=branch('hr', 'b.txt', 'hr\n'), rd=branch('rd', 'r.txt', 'rd\n'),
             cand=branch('cand', 'c.txt', 'cand\n'), clash=branch('clash', 'b.txt', 'clash\n'),
             marker=branch('marker', 'm.txt', '<<<<<<< HEAD\nx\n>>>>>>> other\n'))
    run(w, 'checkout', '-q', 'main')
    origin = tmp_path / 'origin.git'
    run(tmp_path, 'init', '-q', '--bare', str(origin))
    run(w, 'push', '-q', str(origin), f"{main}:refs/heads/work", f"{main}:refs/heads/main")
    return w, Scratch(w / '.git', main), h, origin


def card(n, col, head, **kw):
    return dict(dict(number=n, state='OPEN', draft=False, branch=f'b{n}', head=head, title='t', col=col,
                     item=f'I{n}', labels=[], own_labels=[]), **kw)


def make_flow(world):
    w, s, h, origin = world
    g = {'origin_url': lambda: str(origin), 'merge_tree_clean': lambda d, a, b: True}
    f = flow.Flow(out=lambda line: None, g=g, now=lambda: 10_000)
    f.give_worker = lambda n, text, priority=False: (0, 'sent to its Claude')
    f.failed = []
    f.fail = lambda p, reason, relay=None, text=None: f.failed.append((p['number'], reason, relay)) or True
    return f


def remote(origin, ref):
    out = subprocess.run(['git', 'ls-remote', str(origin), f'refs/heads/{ref}'], capture_output=True, text=True).stdout
    return out.split()[0] if out else None


def files(w, sha):
    return sorted(run(w, 'ls-tree', '--name-only', sha).split())


# --- 1. the queue and the merge chain ----------------------------------------------

def test_the_queue_is_human_review_then_open_ready_then_one_staging_candidate():
    cols = {HR: [card(5, HR, 'a'), card(2, HR, 'b')],
            RD: [card(9, RD, 'c'), card(4, RD, 'd', draft=True), card(3, RD, 'e', state='MERGED')],
            ST: [card(8, ST, 'f'), card(7, ST, 'g')]}
    base, cand = prestaging.queue(cols)
    assert [p['number'] for p in base] == [2, 5, 9]
    assert cand['number'] == 7  # only the first Staging PR in the pick order
    assert prestaging.queue({HR: [], RD: []}) == ([], None)


def test_compose_merges_main_human_review_ready_and_the_candidate_in_that_order(world):
    w, s, h, origin = world
    f = make_flow(world)
    prs = [card(1, HR, h['hr']), card(2, RD, h['rd']), card(3, ST, h['cand'])]
    c = prestaging.compose(f, s, h['main'], prs)
    assert [p['number'] for p, _, _ in c.merged] == [1, 2, 3] and c.left == []
    assert files(w, c.tip) == ['a.txt', 'b.txt', 'c.txt', 'r.txt']
    assert files(w, c.prefix(1)) == ['a.txt', 'b.txt'] and c.prefix(0) == h['main']
    # each step is a merge onto the one before it (the chain), first parent first
    assert run(w, 'rev-parse', f'{c.tip}^1') == c.prefix(2)


def test_a_candidate_that_conflicts_gets_a_vn_from_the_merged_state_and_is_never_half_merged(world):
    """Rule 4: #3 conflicts with Human Review #1 in b.txt. b3-premerge = main + #1 + #2 is pushed for
    its worker; #3 is left out of pre-staging; its own branch is never touched."""
    w, s, h, origin = world
    f = make_flow(world)
    prs = [card(1, HR, h['hr']), card(2, RD, h['rd']), card(3, ST, h['clash'])]
    c = prestaging.compose(f, s, h['main'], prs)
    assert [p['number'] for p, _, _ in c.merged] == [1, 2]
    assert [p['number'] for p, _ in c.left] == [3] and 'b3-premerge' in c.left[0][1]
    assert remote(origin, 'b3-premerge') == c.tip  # the preview branch holds the merged state for the worker
    assert remote(origin, 'b3') is None
    assert run(w, 'show', f'{c.tip}:b.txt') == 'hr'  # no conflict marker, no half merge
    assert flow.load_premerge()['3']['status'] == 'conflict'


def test_the_resolved_vn_goes_through_the_loop_again(world):
    w, s, h, origin = world
    f = make_flow(world)
    prs = [card(1, HR, h['hr']), card(3, ST, h['clash'])]
    prestaging.compose(f, s, h['main'], prs)
    run(w, 'fetch', '-q', str(origin), '+refs/heads/b3-premerge:refs/heads/b3-premerge')
    run(w, 'checkout', '-q', 'b3-premerge')
    subprocess.run(['git', 'merge', '-q', '--no-edit', h['clash']], cwd=w, capture_output=True)
    (w / 'b.txt').write_text('hr\nclash\n')
    run(w, 'add', '.')
    run(w, 'commit', '-qm', 'resolve')
    run(w, 'push', '-q', str(origin), 'b3-premerge:refs/heads/b3-premerge')
    tip = run(w, 'rev-parse', 'HEAD')
    c = prestaging.compose(make_flow(world), s, h['main'], prs)
    assert [p['number'] for p, _, _ in c.merged] == [1, 3] and c.merged[1][1] == tip
    assert run(w, 'show', f'{c.tip}:b.txt') == 'hr\nclash'


def test_a_human_review_pr_that_conflicts_with_the_new_main_gets_its_vn(world):
    """Rule 5: after a merge to main a Human Review PR that no longer merges cleanly is
    updated on its preview branch; pre-staging leaves it out until its worker resolves it."""
    w, s, h, origin = world
    f = make_flow(world)
    c = prestaging.compose(f, s, h['clash'], [card(1, HR, h['hr']), card(2, RD, h['rd'])])
    assert [p['number'] for p, _ in c.left] == [1] and remote(origin, 'b1-premerge') == h['clash']
    assert [p['number'] for p, _, _ in c.merged] == [2]


def test_compose_refuses_a_conflict_marker(world):
    w, s, h, origin = world
    f = make_flow(world)
    c = prestaging.compose(f, s, h['main'], [card(1, HR, h['hr']), card(4, ST, h['marker'])])
    assert [p['number'] for p, _, _ in c.merged] == [1]
    assert [p['number'] for p, _ in c.left] == [4]
    assert 'm.txt' not in files(w, c.tip)


# --- 2. the smoke test ---------------------------------------------------------------

class FakeProc:
    def __init__(self, rc=None):
        self.pid, self.returncode, self.stopped = 999999, rc, False

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode


def smoke_with(tmp_path, statuses=None, build_rc=0, proc_rc=None, load=0.5):
    calls = dict(build=0, start=[])

    def fake_run(cmd, cwd=None, env=None, timeout=None):
        if cmd == prestaging.BUILD:
            calls['build'] += 1
            return build_rc, 'vite: error' if build_rc else 'built'
        return 0, ''

    def fake_popen(cmd, **kw):
        calls['start'].append((cmd, kw['env']))
        return FakeProc(proc_rc)

    def get(url):  # nothing answers before the start
        return (statuses or {}).get(url.split(':7001', 1)[1], 0) if calls['start'] else 0
    t = [0.0]

    def clock():
        t[0] += 1
        return t[0]
    sm = prestaging.Smoke(path=str(tmp_path), port=7001, run=fake_run, popen=fake_popen,
                          get=get,
                          sleep=lambda s: None, clock=clock, load=lambda: load)
    sm.checkout = lambda scratch, sha: None
    return sm, calls


def test_the_smoke_test_builds_starts_on_its_own_port_and_checks_the_main_pages_and_login(tmp_path, monkeypatch):
    monkeypatch.setattr(prestaging, 'stop', lambda proc: None)
    sm, calls = smoke_with(tmp_path, {'/': 302, '/login': 200})
    assert sm(None, 'sha', 'tree1') == (True, 'passed')
    assert calls['build'] == 1 and calls['start'][0][0].endswith('--port 7001')
    env = calls['start'][0][1]
    assert env['FS_ROOT'].startswith(str(prestaging.DATA))  # throwaway data, never staging or prod
    assert sm(None, 'sha2', 'tree1') == (True, 'passed before')  # kept per tree: no second build
    assert calls['build'] == 1


@pytest.mark.parametrize('statuses,build_rc,proc_rc,want', [
    ({'/': 302, '/login': 200}, 2, None, 'build failed'),
    ({'/': 302, '/login': 500}, 0, None, 'GET /login -> 500 (want 200)'),
    ({'/': 404, '/login': 200}, 0, None, 'GET / -> 404'),
    ({}, 0, None, 'GET /: no answer'),
    ({}, 0, 1, 'the server exited'),
])
def test_a_smoke_failure_is_kept_with_its_reason(tmp_path, monkeypatch, statuses, build_rc, proc_rc, want):
    monkeypatch.setattr(prestaging, 'stop', lambda proc: None)
    sm, _ = smoke_with(tmp_path, statuses, build_rc, proc_rc)
    ok, why = sm(None, 'sha', 'treeX')
    assert ok is False and want in why
    assert prestaging.smoked('treeX')['ok'] is False


def test_a_busy_port_is_never_a_pass(tmp_path, monkeypatch):
    monkeypatch.setattr(prestaging, 'stop', lambda proc: None)
    sm, calls = smoke_with(tmp_path, {'/': 302, '/login': 200})
    sm.get = lambda url: 200  # another server already answers on the port
    ok, why = sm(None, 'sha', 'treeP')
    assert ok is False and 'busy' in why and calls['start'] == []


def test_a_failure_is_kept_for_a_while_and_a_pass_for_good():
    prestaging.keep_smoke('f', False, 'build failed', now=1000)
    prestaging.keep_smoke('p', True, None, now=1000)
    assert prestaging.smoked('f', now=1000 + prestaging.FAIL_TTL)['ok'] is False
    assert prestaging.smoked('f', now=1001 + prestaging.FAIL_TTL) is None
    assert prestaging.smoked('p', now=10 ** 9)['ok'] is True


def test_no_build_while_tcode_is_loaded_and_nothing_is_kept(tmp_path):
    sm, calls = smoke_with(tmp_path, load=prestaging.MAX_LOAD + 1)
    ok, why = sm(None, 'sha', 'treeL')
    assert ok is None and 'load' in why and calls['build'] == 0 and prestaging.smoked('treeL') is None


def test_checkout_puts_the_composed_commit_in_the_prestaging_checkout(world, tmp_path):
    w, s, h, origin = world
    c = prestaging.compose(make_flow(world), s, h['main'], [card(1, HR, h['hr']), card(2, RD, h['rd'])])
    pre = tmp_path / 'pre'
    run(tmp_path, 'clone', '-q', str(w), str(pre))
    (pre / 'stray.txt').write_text('x')
    sm = prestaging.Smoke(path=str(pre), run=lambda argv, cwd=None, env=None, timeout=None:
                          (lambda r: (r.returncode, r.stdout + r.stderr))(
                              subprocess.run(argv, cwd=cwd, capture_output=True, text=True)))
    assert sm.checkout(s, c.tip) is None
    assert run(pre, 'rev-parse', 'HEAD') == c.tip
    assert not (pre / 'stray.txt').exists() and (pre / 'r.txt').exists()
    assert 'no pre-staging checkout' in prestaging.Smoke(path=str(tmp_path / 'none')).checkout(s, c.tip)


# --- 3. the run: drop a breaking PR, publish only a passed tree, confirm -----------------

class TreeSmoke:
    """Fails every tree that holds a file named in bad."""
    def __init__(self, w, bad):
        self.w, self.bad, self.seen = w, set(bad), []

    def __call__(self, scratch, sha, tree):
        self.seen.append(sha)
        names = set(files(self.w, sha))
        hit = names & self.bad
        return (False, f"GET /login -> 500 ({', '.join(sorted(hit))})") if hit else (True, 'passed')


def cols_for(h):
    return {HR: [card(1, HR, h['hr'])], RD: [card(2, RD, h['rd'])], ST: [card(3, ST, h['cand'])]}


def test_a_candidate_that_breaks_the_smoke_test_never_reaches_staging(world, monkeypatch):
    """Rule 2: #3 breaks the smoke test. It goes to In Progress with the failure, pre-staging
    is built again without it, and only that passed tree is pushed to work."""
    w, s, h, origin = world
    f = make_flow(world)
    sm = TreeSmoke(w, {'c.txt'})
    f.smoke = sm
    served = []
    monkeypatch.setattr(prestaging, 'confirm', lambda sha, read, wait=None: (True, served.append(sha) or sha))
    last = prestaging.Prestaging(f, smoke=sm, out=lambda l: None).run(cols_for(h), s)
    assert last['result'] == 'deployed' and last['rejected'] == [3]
    assert [n for n, _, _ in f.failed] == [3] and 'GET /login -> 500' in f.failed[0][1]
    work = remote(origin, 'work')
    assert files(w, work) == ['a.txt', 'b.txt', 'r.txt'] and served == [work]
    assert run(w, 'merge-base', '--is-ancestor', h['main'], work) == ''  # a fast-forward of work
    assert stagingdeploy.STARTED  # the push started the staging redeploy


def test_a_breaking_human_review_pr_is_found_and_dropped(world, monkeypatch):
    w, s, h, origin = world
    f = make_flow(world)
    sm = TreeSmoke(w, {'b.txt'})
    f.smoke = sm
    monkeypatch.setattr(prestaging, 'confirm', lambda sha, read, wait=None: (True, sha))
    last = prestaging.Prestaging(f, smoke=sm, out=lambda l: None).run(cols_for(h), s)
    assert last['result'] == 'deployed' and last['rejected'] == [1]
    assert files(w, remote(origin, 'work')) == ['a.txt', 'c.txt', 'r.txt']


def test_when_main_alone_fails_nothing_is_deployed_and_staging_keeps_serving(world, monkeypatch):
    w, s, h, origin = world
    f = make_flow(world)
    sm = TreeSmoke(w, {'a.txt'})
    monkeypatch.setattr(prestaging, 'confirm', lambda *a, **k: pytest.fail('no deploy'))
    last = prestaging.Prestaging(f, smoke=sm, out=lambda l: None).run(cols_for(h), s)
    assert last['result'] == 'not-deployed' and 'alone fails the smoke test' in last['why']
    assert f.failed == [] and remote(origin, 'work') == h['main'] and not stagingdeploy.STARTED


def test_a_run_with_no_change_pushes_nothing(world, monkeypatch):
    w, s, h, origin = world
    f = make_flow(world)
    monkeypatch.setattr(prestaging, 'confirm', lambda sha, read, wait=None: (True, sha))
    last = prestaging.Prestaging(f, smoke=lambda *a: (True, 'passed'), out=lambda l: None).run({}, s)
    assert last['result'] == 'deployed' and last['work'] == h['main'] and not stagingdeploy.STARTED


def test_the_dry_run_composes_and_changes_nothing(world):
    w, s, h, origin = world
    f = make_flow(world)
    last = prestaging.Prestaging(f, smoke=lambda *a: pytest.fail('no build'), out=lambda l: None,
                                 dry_run=True).run(cols_for(h), s)
    assert last['result'] == 'dry-run' and last['prs'] == '#1, #2, #3' and remote(origin, 'work') == h['main']


def test_confirm_reads_the_served_deploy_sha_until_it_is_the_pushed_commit():
    reads = iter(['old', 'old', 'new'])
    t = [0]

    def clock():
        t[0] += 10
        return t[0]
    assert prestaging.confirm('new', lambda: next(reads), wait=100, sleep=lambda s: None, clock=clock) == (True, 'new')
    assert prestaging.confirm('new', lambda: 'old', wait=30, sleep=lambda s: None, clock=clock) == (False, 'old')


# --- the one push to work ---------------------------------------------------------------

def test_while_prestaging_is_on_no_untested_tree_is_pushed_to_work(world, monkeypatch):
    """Flow.push_work is the only push to work: a failed smoke test refuses it and kicks a run
    that finds the PR to drop."""
    w, s, h, origin = world
    monkeypatch.setenv('SWARM_PRESTAGING', '1')
    f = make_flow(world)
    f.smoke = lambda scratch, sha, tree: (False, 'build failed (rc=2)')
    merged, why = f.merge_into_work(s, 2, h['rd'], 'b2')
    assert merged is None and 'smoke test failed' in why
    assert remote(origin, 'work') == h['main'] and prestaging.KICKED
    f.smoke = lambda scratch, sha, tree: (True, 'passed')
    merged, why = f.merge_into_work(s, 2, h['rd'], 'b2')
    assert merged and remote(origin, 'work') == merged


def test_while_prestaging_is_off_the_push_is_as_before(world):
    w, s, h, origin = world
    f = make_flow(world)
    f.smoke = lambda *a: pytest.fail('no smoke test while off')
    merged, why = f.merge_into_work(s, 2, h['rd'], 'b2')
    assert merged and remote(origin, 'work') == merged and not prestaging.KICKED


# --- 5. stay current ----------------------------------------------------------------------

def test_a_merge_to_main_kicks_a_prestaging_run(monkeypatch):
    from tangentswarm import promoted
    p = promoted.Promoter.__new__(promoted.Promoter)
    p.dry, p.last_main = False, None
    monkeypatch.setenv('SWARM_PRESTAGING', '1')
    assert p.prestaging_kick('a' * 40) is None  # the first look is not a merge
    p.last_main = 'b' * 40
    assert 'kicked' in p.prestaging_kick('a' * 40) and prestaging.KICKED == ['main moved to aaaaaaaa']
    monkeypatch.setenv('SWARM_PRESTAGING', '0')
    assert p.prestaging_kick('c' * 40) is None and len(prestaging.KICKED) == 1


def test_kick_starts_its_own_transient_unit(monkeypatch):
    monkeypatch.setenv('SWARM_PRESTAGING', '1')
    seen = []

    class R:
        returncode, stdout, stderr = 0, '', ''
    note = prestaging.REAL_KICK('main moved', run=lambda argv, **kw: seen.append(argv) or R())
    assert 'started' in note and seen[0][:2] == ['systemd-run', '--user']
    assert seen[0][-2:] == ['tangentswarm.prestaging', 'run']
    monkeypatch.setenv('SWARM_PRESTAGING', '0')
    assert prestaging.REAL_KICK('x', run=lambda *a, **k: pytest.fail('off')) is None


def test_page_problem_rules():
    assert prestaging.page_problem('/', 302) is None
    assert prestaging.page_problem('/login=200', 200) is None
    assert prestaging.page_problem('/login=200', 302) == 'GET /login -> 302 (want 200)'
    assert prestaging.page_problem('/', 0) == 'GET /: no answer'


# --- Codex on PR #229 ------------------------------------------------------------------

def test_a_smoke_test_waits_for_the_one_checkout_and_reads_the_result_kept_meanwhile(tmp_path, monkeypatch):
    """Finding 1: both entry points (swarm-prestaging run and Flow.push_work) use Smoke, and
    the whole checkout/build/start/check/keep runs under SMOKE_LOCK. A second caller never
    builds while the lock is held; it waits, and then takes the result the first one kept."""
    import fcntl
    monkeypatch.setattr(prestaging, 'stop', lambda proc: None)
    sm, calls = smoke_with(tmp_path, {'/': 302, '/login': 200})
    prestaging.SMOKE_LOCK.parent.mkdir(parents=True, exist_ok=True)
    holder = open(prestaging.SMOKE_LOCK, 'a')
    fcntl.flock(holder, fcntl.LOCK_EX)
    waits = []

    def other_one_finishes(s):  # while we wait, the holder keeps a pass for the tree and lets go
        waits.append(s)
        prestaging.keep_smoke('treeS', True, None)
        fcntl.flock(holder, fcntl.LOCK_UN)
    monkeypatch.setattr(prestaging.time, 'sleep', other_one_finishes)
    assert sm(None, 'sha', 'treeS') == (True, 'passed before')
    assert waits and calls['build'] == 0 and calls['start'] == []
    holder.close()


def test_a_smoke_lock_that_stays_held_is_no_result():
    import fcntl
    prestaging.SMOKE_LOCK.parent.mkdir(parents=True, exist_ok=True)
    with open(prestaging.SMOKE_LOCK, 'a') as holder:
        fcntl.flock(holder, fcntl.LOCK_EX)
        t = [0]

        def clock():
            t[0] += 100
            return t[0]
        with prestaging.smoke_lock(150, sleep=lambda s: None, clock=clock) as got:
            assert got is False


def test_a_run_asked_for_during_a_run_is_not_lost():
    """Finding 2: a kick while a run holds the lock marks PENDING and exits; the going run
    runs again after it lets go, with a fresh read (one() is called again)."""
    seen = []

    def one(dry_run, out):
        seen.append(1)
        if len(seen) == 1:  # a merge to main during the first run: the new process finds the lock
            with pytest.raises(BlockingIOError):
                prestaging.run_once(one=lambda *a: pytest.fail('no second run in parallel'))
            assert prestaging.PENDING.exists()
        return 0
    assert prestaging.run_once(one=one, out=lambda l: None) == 0
    assert seen == [1, 1] and not prestaging.PENDING.exists()


def test_a_kick_whose_unit_does_not_start_is_retried_by_swarm_promoted(monkeypatch):
    """Neighbor of finding 2: the request is kept as PENDING and the daemon starts it again."""
    from tangentswarm import promoted
    monkeypatch.setenv('SWARM_PRESTAGING', '1')

    class R:
        returncode, stdout, stderr = 1, '', 'Failed to start'
    assert 'did not start' in prestaging.REAL_KICK('main moved', run=lambda argv, **kw: R())
    assert prestaging.PENDING.exists()
    p = promoted.Promoter.__new__(promoted.Promoter)
    p.prestaging_retry_at = 0.0
    assert 'kicked' in p.retry_prestaging(now=1000)
    assert prestaging.KICKED == ['a pending run']
    assert p.retry_prestaging(now=1010) is None  # once a minute at most
    with prestaging.run_lock():  # a run is going: it takes the pending mark itself
        assert prestaging.retry_pending() is None


def test_a_detached_unit_never_inherits_a_lock_held_marker(monkeypatch):
    """Finding 3, and its neighbor deploy.start: the transient unit gets the SWARM_ settings
    but never SWARM_SERIAL_HELD or HR_GATE_LOCK_HELD, so its own gate_lock really locks."""
    from tangentswarm import deploy, gatelock
    monkeypatch.setenv('SWARM_PRESTAGING', '1')
    monkeypatch.setenv(gatelock.HELD_ENV, '1')
    monkeypatch.setenv(gatelock.OLD_HELD_ENV, '1')
    monkeypatch.setenv('SWARM_OTHER', 'kept')
    seen = []

    class R:
        returncode, stdout, stderr = 0, '', ''
    prestaging.REAL_KICK('x', run=lambda argv, **kw: seen.append(argv) or R())
    deploy.REAL_START('a' * 40, run=lambda argv, timeout=None: seen.append(argv) or (0, ''))
    for argv in seen:
        sets = [a for a in argv if a.startswith('--setenv=')]
        assert '--setenv=SWARM_OTHER=kept' in sets
        assert not any(gatelock.HELD_ENV in a or gatelock.OLD_HELD_ENV in a for a in sets)
    assert len(seen) == 2


# --- Codex on PR #229, round 2 ------------------------------------------------------------

def push_file(w, origin, ref, name, text):
    """Another flow pushes a commit to origin ref (on top of it)."""
    run(w, 'fetch', '-q', str(origin), f'+refs/heads/{ref}:refs/heads/x-{ref}')
    run(w, 'checkout', '-q', f'x-{ref}')
    (w / name).write_text(text)
    run(w, 'add', '.')
    run(w, 'commit', '-qm', f'other {name}')
    run(w, 'push', '-q', str(origin), f'HEAD:refs/heads/{ref}')
    sha = run(w, 'rev-parse', 'HEAD')
    run(w, 'checkout', '-q', 'main')
    return sha


def test_a_pull_pushed_during_the_smoke_test_is_never_overwritten(world, monkeypatch):
    """Finding 1: while pre-staging tests its snapshot, a pull pushes #6 into work. The publish
    sees that work moved, does not push the old tree over it, reads the columns again and
    builds again: work keeps #6."""
    w, s, h, origin = world
    f = make_flow(world)
    cols = cols_for(h)
    p6 = branch_off(w, 'p6', 'p6.txt')
    pushed = []

    def smoke(scratch, sha, tree):
        if not pushed:  # the concurrent pull, during the first smoke test
            run(w, 'push', '-q', str(origin), f'{p6}:refs/heads/x6')
            pushed.append(push_file(w, origin, 'work', 'p6.txt', 'p6\n'))
            cols[RD] = cols[RD] + [card(6, RD, p6)]
        return True, 'passed'
    monkeypatch.setattr(prestaging, 'confirm', lambda sha, read, wait=None: (True, sha))
    out = []
    last = prestaging.Prestaging(f, smoke=smoke, out=out.append).run(cols, s, reread=lambda: cols)
    assert last['result'] == 'deployed'
    assert any('stale' in l and 'origin work moved' in l for l in out)
    work = remote(origin, 'work')
    assert 'p6.txt' in files(w, work) and run(w, 'merge-base', '--is-ancestor', pushed[0], work) == ''


def test_a_queue_change_during_the_smoke_test_builds_again(world, monkeypatch):
    w, s, h, origin = world
    f = make_flow(world)
    cols = {HR: [card(1, HR, h['hr'])]}
    seen = []

    def reread():
        seen.append(1)
        return {HR: [card(1, HR, h['hr'])], RD: [card(2, RD, h['rd'])]}
    monkeypatch.setattr(prestaging, 'confirm', lambda sha, read, wait=None: (True, sha))
    out = []
    last = prestaging.Prestaging(f, smoke=lambda *a: (True, 'passed'), out=out.append).run(cols, s, reread=reread)
    assert last['result'] == 'deployed' and any('the queue changed' in l for l in out)
    assert files(w, remote(origin, 'work')) == ['a.txt', 'b.txt', 'r.txt']


def test_a_stale_snapshot_that_keeps_moving_is_not_published_and_stays_pending(world, monkeypatch):
    w, s, h, origin = world
    f = make_flow(world)
    n = [0]

    def smoke(scratch, sha, tree):
        n[0] += 1
        push_file(w, origin, 'work', f'o{n[0]}.txt', 'o\n')
        return True, 'passed'
    monkeypatch.setattr(prestaging, 'confirm', lambda *a, **k: pytest.fail('no publish'))
    ps = prestaging.Prestaging(f, smoke=smoke, out=lambda l: None)
    last = ps.run(cols_for(h), s)
    assert last['result'] == 'not-deployed' and 'moved' in last['why'] and ps.deferred
    assert 'c.txt' not in files(w, remote(origin, 'work'))  # the other pushes were never replaced


def branch_off(w, name, path):
    run(w, 'checkout', '-q', '-b', name, run(w, 'rev-parse', 'main'))
    (w / path).write_text(name + '\n')
    run(w, 'add', '.')
    run(w, 'commit', '-qm', name)
    sha = run(w, 'rev-parse', 'HEAD')
    run(w, 'checkout', '-q', 'main')
    return sha


def test_a_resolved_vn_built_on_a_rejected_pr_is_not_reused(world, monkeypatch):
    """Finding 2: #3's resolved b3-premerge is built on #1 + #2. #2 breaks the smoke test and is
    rejected. The next composition looks at #3 again on the new base (main + #1): its cached
    tip would carry #2 back in, so b3-premerge is rebuilt and #3 is left out; only #2 is rejected."""
    w, s, h, origin = world
    prs = [card(1, HR, h['hr']), card(2, RD, h['rd']), card(3, ST, h['clash'])]
    prestaging.compose(make_flow(world), s, h['main'], prs)
    run(w, 'fetch', '-q', str(origin), '+refs/heads/b3-premerge:refs/heads/b3-premerge')
    run(w, 'checkout', '-q', 'b3-premerge')
    subprocess.run(['git', 'merge', '-q', '--no-edit', h['clash']], cwd=w, capture_output=True)
    (w / 'b.txt').write_text('hr\nclash\n')
    run(w, 'add', '.')
    run(w, 'commit', '-qm', 'resolve')
    run(w, 'push', '-q', str(origin), 'b3-premerge:refs/heads/b3-premerge')
    resolved = run(w, 'rev-parse', 'HEAD')
    run(w, 'checkout', '-q', 'main')
    f = make_flow(world)
    sm = TreeSmoke(w, {'r.txt'})
    monkeypatch.setattr(prestaging, 'confirm', lambda sha, read, wait=None: (True, sha))
    cols = {HR: [prs[0]], RD: [prs[1]], ST: [prs[2]]}
    last = prestaging.Prestaging(f, smoke=sm, out=lambda l: None).run(cols, s)
    assert last['result'] == 'deployed' and last['rejected'] == [2]
    assert [n for n, _, _ in f.failed] == [2]
    assert files(w, remote(origin, 'work')) == ['a.txt', 'b.txt']
    # tangentswarm #172: the same b3-premerge is rebuilt on main + #1 for its worker; the
    # resolved tip with #2 in it is not kept
    assert remote(origin, 'b3-premerge') not in (None, resolved)


# --- Codex on PR #229, round 3: a put-off run is kept and tried again later -------------

class FakeFlowForRun:
    def __init__(self, *a, **k):
        import contextlib
        self.did, self.notes = [], []
        self.g = {'ScratchRepo': contextlib.nullcontext}

    def columns(self):
        return {}, {}


@pytest.mark.parametrize('result,deferred', [('waiting', True), ('not-deployed', True), ('deployed', False),
                                             ('not-deployed', False)])
def test_a_put_off_run_is_kept_as_pending_with_a_delay(monkeypatch, result, deferred):
    """A high load, a busy smoke lock, the build limit or a snapshot that keeps moving put
    the run off (deferred): the request is kept, due DEFER s later, and run_once does not
    run it again at once. A final result (deployed, main alone fails) keeps nothing."""
    monkeypatch.setattr(flow, 'Flow', FakeFlowForRun)

    def fake_run(self, cols, scratch, reread=None):
        self.deferred = deferred
        return dict(result=result, why='tcode load 9.0 is over 6')
    monkeypatch.setattr(prestaging.Prestaging, 'run', fake_run)
    calls = []
    real = prestaging._one_run
    prestaging.run_once(one=lambda d, o: calls.append(1) or real(d, o), out=lambda l: None)
    assert calls == [1]  # never an at-once rerun
    if deferred:
        at = prestaging.pending_at()
        assert at is not None and not prestaging.pending_due() and prestaging.pending_due(now=at)
        assert prestaging.load_state()['last']['retry_in'] == prestaging.DEFER
    else:
        assert prestaging.pending_at() is None


def test_a_run_that_raises_is_kept_as_pending():
    def boom(d, o):
        raise RuntimeError('git fetch failed')
    with pytest.raises(RuntimeError):
        prestaging.run_once(one=boom, out=lambda l: None)
    assert prestaging.pending_at() is not None and not prestaging.pending_due()


def test_swarm_promoted_retries_a_pending_run_only_when_it_is_due(monkeypatch):
    monkeypatch.setenv('SWARM_PRESTAGING', '1')
    prestaging.mark_pending(300, now=1000)
    assert prestaging.retry_pending(now=1200) is None and prestaging.KICKED == []
    assert 'kicked' in prestaging.retry_pending(now=1300)


def test_a_request_for_now_is_never_put_off_by_a_deferred_one():
    prestaging.mark_pending(300, now=1000)
    prestaging.mark_pending(0, now=1000)
    assert prestaging.pending_at() == 1000
    prestaging.mark_pending(300, now=1000)  # a later due time does not replace an earlier one
    assert prestaging.pending_at() == 1000


def test_a_request_for_now_is_due_at_once_even_in_mid_second():
    """A due time rounded to whole seconds could be up to 0.5 s in the future, so a request
    for now was not due yet (a flaky rerun); the exact time is kept."""
    prestaging.mark_pending(0, now=1000.6)
    assert prestaging.pending_due(now=1000.6)


# --- Codex on PR #229, round 4 ------------------------------------------------------------

def test_a_build_that_times_out_is_stopped_with_all_its_children(tmp_path):
    """A shell build starts a child that keeps writing; on the timeout the whole group is
    stopped and reaped before run_cmd returns, so nothing writes in the checkout after it.
    The child ignores SIGTERM, so only the group SIGKILL stops it."""
    import time as _t

    class Popen(subprocess.Popen):
        def wait(self, timeout=None):  # it ignores SIGTERM: the 10 s grace always runs out (#1003)
            return super().wait(0.5 if timeout == 10 else timeout)
    out = tmp_path / 'ticks'
    cmd = (f"sh -c 'trap \"\" TERM; while true; do echo x >> {out}; sleep 0.05; done' & "
           "trap '' TERM; wait")
    rc, why = prestaging.run_cmd(cmd, cwd=str(tmp_path), timeout=1, popen=Popen)
    assert rc == 124 and 'timed out' in why
    n = out.read_text().count('x')
    _t.sleep(0.4)
    assert out.read_text().count('x') == n  # no child writes after the return


def test_run_cmd_keeps_the_output_and_the_exit_code(tmp_path):
    assert prestaging.run_cmd('echo hi; exit 3', cwd=str(tmp_path)) == (3, 'hi')
    assert prestaging.run_cmd(['true'], cwd=str(tmp_path)) == (0, '')


def test_kept_results_do_not_use_the_build_budget_so_a_put_off_search_goes_on(world, monkeypatch):
    """Eight PRs and the first one breaks the smoke test: the first run uses its MAX_BUILDS
    real builds and is put off. The next run reads those results from the kept state for
    free, goes on to the passing prefix (main), finds #11 and deploys the rest."""
    w, s, h, origin = world
    monkeypatch.setattr(prestaging, 'MAX_BUILDS', 4)
    heads = [branch_off(w, f'q{i}', f'q{i}.txt') for i in range(8)]
    cols = {RD: [card(11 + i, RD, x) for i, x in enumerate(heads)]}
    built = []

    def smoke(scratch, sha, tree):
        kept = prestaging.smoked(tree)
        if kept:
            return kept['ok'], kept['why']
        built.append(sha)
        ok = 'q0.txt' not in files(w, sha)
        prestaging.keep_smoke(tree, ok, None if ok else 'GET /login -> 500')
        return ok, 'passed' if ok else 'GET /login -> 500'
    monkeypatch.setattr(prestaging, 'confirm', lambda sha, read, wait=None: (True, sha))
    seen, failed, last = [], [], None
    for _ in range(5):  # each run goes on from the kept results; never the same prefix again
        f = make_flow(world)
        ps = prestaging.Prestaging(f, smoke=smoke, out=lambda l: None)
        last = ps.run(cols, s)
        failed += [n for n, _, _ in f.failed]
        seen.append(len(built))
        if last['result'] == 'deployed':
            break
        assert ps.deferred and len(seen) < 2 or seen[-1] > seen[-2]  # real progress each run
    assert last['result'] == 'deployed' and failed == [11] and len(seen) == 3
    assert 'q0.txt' not in files(w, remote(origin, 'work')) and 'q7.txt' in files(w, remote(origin, 'work'))


# --- Codex on PR #229, round 5 ------------------------------------------------------------

def test_a_busy_host_lock_puts_the_build_off_and_never_builds_beside_it(tmp_path, monkeypatch):
    """Another deploy holds the host build lock past the wait: no build runs, the result is
    'not now' (None) and nothing is kept, so the run is put off and tried again."""
    import fcntl
    lock = tmp_path / 'host.lock'
    lock.write_text('')
    monkeypatch.setattr(prestaging, 'HOST_LOCK', str(lock))
    monkeypatch.setattr(prestaging, 'BUILD_TIMEOUT', 0)
    sm, calls = smoke_with(tmp_path)
    with open(lock) as holder:
        fcntl.flock(holder, fcntl.LOCK_EX)
        ok, why = sm(None, 'sha', 'treeH')
    assert ok is None and 'still busy' in why and calls['build'] == 0
    assert prestaging.smoked('treeH') is None


def test_the_host_lock_is_held_exclusive_during_the_build(tmp_path, monkeypatch):
    import fcntl
    lock = tmp_path / 'host.lock'
    lock.write_text('')
    with prestaging.host_lock(0, path=str(lock)):
        with open(lock) as other:  # another reader cannot share it while we build
            with pytest.raises(OSError):
                fcntl.flock(other, fcntl.LOCK_SH | fcntl.LOCK_NB)
    assert not (tmp_path / 'none.lock').exists()
    with prestaging.host_lock(0, path=str(tmp_path / 'none.lock')):  # no lock file: no host deploy here
        pass


def test_a_host_lock_that_cannot_be_opened_puts_the_build_off(tmp_path):
    lock = tmp_path / 'host.lock'
    lock.write_text('')
    lock.chmod(0)
    try:
        if os_can_read(lock):
            pytest.skip('running as a user that can read any file')
        with pytest.raises(prestaging.Deferred):
            with prestaging.host_lock(0, path=str(lock)):
                pytest.fail('no build without the lock')
    finally:
        lock.chmod(0o644)


def os_can_read(path):
    try:
        open(path).close()
        return True
    except OSError:
        return False


def test_concurrent_state_writers_lose_nothing():
    """The smoke results (Flow.push_work's smoke test) and the last run (_one_run) are written
    by different processes and threads at the same time: every write is kept, and no writer
    fails on a shared temp file."""
    import threading
    errors = []

    def smokes(i):
        try:
            for j in range(15):
                prestaging.keep_smoke(f"t{i}-{j}", True, None)
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    def lasts():
        try:
            for j in range(15):
                prestaging.update_state(lambda d: d.update(last={'n': j}))
        except Exception as e:  # noqa: BLE001
            errors.append(e)
    ts = [threading.Thread(target=smokes, args=(i,)) for i in range(3)] + [threading.Thread(target=lasts)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert errors == []
    d = prestaging.load_state()
    assert len(d['smoked']) == 45 and d['last'] == {'n': 14}
    assert not list(prestaging.STATE.parent.glob('*.tmp'))


def test_concurrent_pending_marks_keep_the_earliest_time():
    import threading
    ts = [threading.Thread(target=prestaging.mark_pending, args=(d,), kwargs={'now': 1000}) for d in (300, 0, 120, 60)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert prestaging.pending_at() == 1000


# --- Codex on PR #229, round 6 ------------------------------------------------------------

def test_a_dry_run_leaves_a_pending_rebuild_in_place():
    """A dry run (a look) builds and publishes nothing, so a kept run request stays for the
    real run; a real run takes it."""
    prestaging.mark_pending(0, now=1000)
    prestaging.run_once(dry_run=True, one=lambda d, o: 0, out=lambda l: None)
    assert prestaging.pending_at() == 1000
    prestaging.run_once(one=lambda d, o: 0, out=lambda l: None)
    assert prestaging.pending_at() is None


# --- Michal through MethBot on PR #229 (option A): Human Review and Staging PRs get the preview-branch relay

def relay_flow(world, rcs=None, prestaging_on=True):
    f = make_flow(world)
    f.sent = []

    def give(n, text, priority=False):
        f.sent.append((n, text))
        return (rcs.pop(0) if rcs else (0, 'sent to its Claude'))
    f.give_worker = give
    if prestaging_on:
        prestaging.Prestaging(f, smoke=lambda *a: (True, 'passed'), out=lambda l: None)
    return f


@pytest.fixture
def no_moves(monkeypatch):
    moved = []
    monkeypatch.setattr(board, 'move_card', lambda g, item, col, **kw: moved.append((item, col)))
    return moved


def test_a_human_review_pr_that_conflicts_with_main_gets_its_vn_relay_and_keeps_its_place(world, no_moves):
    """Rule 5: after a merge to main, Human Review #1 conflicts with it. Pre-staging pushes
    b1-premerge and its worker gets the relay; the card stays in Human Review."""
    w, s, h, origin = world
    f = relay_flow(world)
    c = prestaging.compose(f, s, h['clash'], [card(1, HR, h['hr'])])
    assert [p['number'] for p, _ in c.left] == [1] and remote(origin, 'b1-premerge') == h['clash']
    assert [n for n, _ in f.sent] == [1]
    assert 'is in Human Review and must stay current with main' in f.sent[0][1] and 'b1-premerge ONLY' in f.sent[0][1]
    assert no_moves == [] and f.failed == []
    assert flow.load_premerge()['1']['relayed'].startswith('b1-premerge#')


def test_the_staging_candidate_that_conflicts_gets_its_vn_relay_named_staging(world, no_moves):
    """Rule 4: the Staging candidate conflicts with Human Review #1; its worker gets the relay,
    and the text says Staging, never the internal key Pending."""
    w, s, h, origin = world
    f = relay_flow(world)
    prestaging.compose(f, s, h['main'], [card(1, HR, h['hr']), card(3, ST, h['clash'])])
    assert [n for n, _ in f.sent] == [3]
    assert 'is in Merging' in f.sent[0][1] and 'Pending' not in f.sent[0][1]  # #795: shown as Merging
    assert no_moves == []


def test_without_prestaging_a_human_review_pr_still_gets_no_vn_relay(world):
    """tangentswarm #151 stays for the normal flow: only pre-staging widens vn_cols."""
    w, s, h, origin = world
    f = relay_flow(world, prestaging_on=False)
    assert f.vn_cols == (board.READY,)
    prestaging.compose(f, s, h['clash'], [card(1, HR, h['hr'])])
    assert f.sent == [] and any('not Ready: no pre-merge relay' in x for x in f.notes)


def test_a_stuck_worker_of_a_human_review_pr_gets_the_relay_queued_and_the_card_stays(world, no_moves):
    """Neighbor case: a Ready PR with a stuck worker goes to In Progress (#207), but a Human
    Review or Staging PR keeps its place: the relay waits for a Claude in the revive queue."""
    from tangentswarm import slots
    w, s, h, origin = world
    f = relay_flow(world, rcs=[(1, 'STUCK_WORKER: its Claude is in a dialog')])
    prestaging.compose(f, s, h['clash'], [card(1, HR, h['hr'])])
    assert no_moves == [] and 1 not in f.stuck
    q = slots.load()['queued']['1']
    assert q['relay'].endswith('relay-1-premerge.md')
    assert flow.load_premerge()['1']['relayed'].startswith('b1-premerge#')


def test_the_vn_relay_of_a_human_review_pr_replaces_a_waiting_merge_main_relay(world, tmp_path):
    """Neighbor case, tangentswarm #151 never both relays: a waiting merge-main relay of #1 is
    dropped when its preview-branch relay goes."""
    from tangentswarm import slots
    w, s, h, origin = world
    slots.queue_revive(1, 'merge main', relay=str(tmp_path / 'relay-1-merge-main.md'))
    f = relay_flow(world)
    prestaging.compose(f, s, h['clash'], [card(1, HR, h['hr'])])
    assert '1' not in slots.load()['queued'] and [n for n, _ in f.sent] == [1]
    assert any('replaces the waiting relay' in x for x in f.notes)


def test_the_relay_text_of_a_ready_pr_is_as_before():
    rec = dict(vbranch='b9-premerge', head='a' * 40, base='m #1@x', files=['x.txt'])
    assert flow.vn_text(9, 'b9', rec).startswith('Coordinator: #9 is next in Ready, and its head aaaaaaaa')
    assert flow.vn_text(9, 'b9', rec, col=board.READY) == flow.vn_text(9, 'b9', rec)


# --- Codex on PR #229, round 7 ------------------------------------------------------------

def test_a_pr_with_a_new_head_since_the_snapshot_is_not_sent_back_for_its_old_failure(world, monkeypatch):
    """The candidate breaks the smoke test, but its worker pushed a fixed head during the
    build: it is not sent back; the run reads the columns again and builds the new head."""
    w, s, h, origin = world
    f = make_flow(world)
    fixed = branch_off(w, 'cand-fix', 'fixed.txt')
    cols = cols_for(h)
    now = {HR: cols[HR], RD: cols[RD], ST: [card(3, ST, h['cand'])]}

    def reread():
        return now
    sm = TreeSmoke(w, {'c.txt'})
    monkeypatch.setattr(prestaging, 'confirm', lambda sha, read, wait=None: (True, sha))
    tests = []

    def smoke(scratch, sha, tree):
        tests.append(sha)
        if len(tests) == 1:  # during the first build the worker pushes the fix
            now[ST] = [card(3, ST, fixed)]
        return sm(scratch, sha, tree)
    out = []
    last = prestaging.Prestaging(f, smoke=smoke, out=out.append).run(cols, s, reread=reread)
    assert f.failed == [] and last['rejected'] == []
    assert any('#3 has a new head' in l for l in out)
    assert last['result'] == 'deployed' and 'fixed.txt' in files(w, remote(origin, 'work'))


@pytest.mark.parametrize('change,want', [('col', 'moved to'), ('gone', 'left the queue')])
def test_a_pr_that_moved_since_the_snapshot_is_not_sent_back(world, monkeypatch, change, want):
    w, s, h, origin = world
    f = make_flow(world)
    cols = cols_for(h)
    now = {k: list(v) for k, v in cols.items()}
    sm = TreeSmoke(w, {'c.txt'})

    def smoke(scratch, sha, tree):
        if change == 'col':
            now[ST] = []
            now[HR] = now[HR] + [card(3, HR, h['cand'])]
        else:
            now[ST] = []
        return sm(scratch, sha, tree)
    monkeypatch.setattr(prestaging, 'confirm', lambda sha, read, wait=None: (True, sha))
    out = []
    prestaging.Prestaging(f, smoke=smoke, out=out.append).run(cols, s, reread=lambda: now)
    assert any(want in l for l in out)  # the old snapshot's failure sent nothing back
    if change == 'gone':
        assert f.failed == []  # off the queue: nothing to send back
    else:  # rebuilt from the fresh columns: the same failing head, now in Human Review
        assert [n for n, _, _ in f.failed] == [3]


def test_a_rejected_pr_is_skipped_only_at_the_head_that_failed(world, monkeypatch):
    """Neighbor case: after a stale snapshot the run builds again from fresh columns; the PR
    it sent back stays out at its failed head, but a new head of it is tried."""
    w, s, h, origin = world
    f = make_flow(world)
    ps = prestaging.Prestaging(f, smoke=lambda *a: (True, 'passed'), out=lambda l: None)
    ps.rejected_heads = {3: h['cand']}
    monkeypatch.setattr(prestaging, 'confirm', lambda sha, read, wait=None: (True, sha))
    snap, prs = ps.snapshot(s, cols_for(h))
    assert 'c.txt' not in files(w, ps.build(s, snap, prs, [])['tip'])
    ps2 = prestaging.Prestaging(make_flow(world), smoke=lambda *a: (True, 'passed'), out=lambda l: None)
    ps2.rejected_heads = {3: 'f' * 40}
    snap, prs = ps2.snapshot(s, cols_for(h))
    assert 'c.txt' in files(w, ps2.build(s, snap, prs, [])['tip'])
