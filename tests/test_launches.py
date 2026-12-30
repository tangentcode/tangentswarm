"""swarm-launch: live memory limits, no held-launch list, one launch per pass, the pressure flag."""
import pytest

from tangentswarm import launches as L, tick

MB, GB = L.MB, 1024 ** 3




def show(current, high='4831838208', mx='5368709120'):
    return lambda s: f"MemoryCurrent={current}\nMemoryHigh={high}\nMemoryMax={mx}\n"


def meminfo(avail_kb):
    return lambda: f"MemTotal: 16000000 kB\nMemFree: 100 kB\nMemAvailable: {avail_kb} kB\n"


def mem(current, high=4608 * MB, mx=5120 * MB, avail=4 * GB):
    return dict(current=current, high=high, max=mx, avail=avail)


def test_memory_reads_the_live_limits_not_a_fixed_size():
    m = L.memory(show=show(3347681280), meminfo=meminfo(4000000), loadavg=lambda: (0.5, 0.4, 0.3), cpus=lambda: 4)
    assert m == dict(current=3347681280, total=3347681280, cache=0, high=4831838208, max=5368709120,
                     avail=4000000 * 1024, load=[0.5, 0.4, 0.3], cpus=4)
    assert L.headroom(m) == 4831838208 - 3347681280


def test_memory_handles_unset_limits():
    m = L.memory(show=show(100, high='infinity', mx='infinity'), meminfo=meminfo(4000000), loadavg=lambda: (0, 0, 0))
    assert m['high'] is None and m['max'] is None and L.headroom(m) is None and L.admits(m)
    m = L.memory(show=show(100, high='infinity', mx=str(1000 * MB)), meminfo=meminfo(4000000))
    assert L.headroom(m) == 1000 * MB - 100


def test_memory_refuses_unreadable_slice():
    for text in ('', 'MemoryCurrent=\n', 'MemoryCurrent=[not set]\nActiveState=active\n'):  # no bus; no number
        with pytest.raises(RuntimeError):
            L.memory(show=lambda s: text, meminfo=meminfo(1))


@pytest.mark.parametrize('state', ['ActiveState=inactive\n', 'ActiveState=failed\n', ''])
def test_a_slice_that_does_not_run_uses_no_memory(state):
    """tangentswarm #1013: the user manager was stopped and nothing had started the slice again. Each
    launch failed with "cannot read swarm-workers.slice MemoryCurrent: '[not set]'"."""
    m = L.memory(show=lambda s: show('[not set]')(s) + 'ControlGroup=\n' + state, meminfo=meminfo(4000000),
                 loadavg=lambda: (0, 0, 0))
    assert m['current'] == m['total'] == m['cache'] == 0 and L.headroom(m) == 4831838208
    assert L.memory_admits(dict(m, high=L.FLOOR, avail=L.AVAIL_MIN + 1))


def test_admits_needs_cpu_load_under_the_per_cpu_limit(monkeypatch):
    """tangentswarm #44: starts are decided on the live CPU load too (the 5-minute average)."""
    monkeypatch.setattr(L, 'LOAD_PER_CPU', 1.5)  # tangentswarm #321: the limit is config; set it here
    assert L.admits(dict(mem(3000 * MB), load=[9.0, 5.9, 3.0], cpus=4))
    assert not L.admits(dict(mem(3000 * MB), load=[1.0, 6.0, 3.0], cpus=4))
    assert not L.cpu_admits(dict(load=[0, 2.0, 0], cpus=1)) and L.cpu_admits({})


def test_admits_needs_slice_headroom_and_host_memory():
    assert L.admits(mem(3000 * MB))
    assert not L.admits(mem(4000 * MB))                       # 608 MB under MemoryHigh
    assert not L.admits(mem(1000 * MB, avail=int(1.4 * GB)))  # host short
    assert L.admits(mem(3000 * MB, high=None))                # falls back to MemoryMax


# tangentswarm #550: a memory.stat of swarm-workers.slice with almost no Claude running
# (Dec 13 2026): 0.6 GB anon, 1.6 GB file cache, 0.37 GB reclaimable slab.
MEMORY_STAT = """\
anon 640655360
file 1710465024
kernel 402808832
kernel_stack 819200
pagetables 6168576
percpu 908640
sock 4096
shmem 4096
file_mapped 177369088
file_dirty 46952448
inactive_anon 163840
active_anon 640565248
inactive_file 209403904
active_file 1501057024
unevictable 0
slab_reclaimable 391307064
slab_unreclaimable 1657344
slab 392964408
workingset_refault_file 565045634
"""
STAT_CACHE = 209403904 + 1501057024 + 391307064
CGROUP = '/user.slice/user-1002.slice/user@1002.service/swarm.slice/swarm-workers.slice'


def show_cg(current, high, cgroup=CGROUP):
    return lambda s: f"MemoryCurrent={current}\nMemoryHigh={high}\nMemoryMax=infinity\nControlGroup={cgroup}\n"


def test_reclaimable_is_the_file_cache_and_the_reclaimable_slab():
    """#550: only the file LRU lists and slab_reclaimable; not anon, shmem or the other kernel memory."""
    assert L.reclaimable(MEMORY_STAT) == STAT_CACHE
    assert L.reclaimable('') == 0 and L.reclaimable(None) == 0
    assert L.reclaimable('active_file x\ninactive_file\nslab_reclaimable 5 6\nfile 99\nanon 7\n') == 0
    assert L.in_use(STAT_CACHE + 5, MEMORY_STAT) == 5 and L.in_use(10, MEMORY_STAT) == 0  # never negative


def test_the_gauge_does_not_count_page_cache_and_slab(monkeypatch):
    """#550: MemoryCurrent near MemoryHigh held starts with almost no Claude running; the
    file cache and the reclaimable slab of memory.stat are not memory in use."""
    monkeypatch.setattr(L, 'FLOOR', 700 * MB)
    monkeypatch.setattr(L, 'AVAIL_MIN', 1 * GB)
    high = 6144 * MB
    total = high - L.FLOOR + 1 * MB  # MemoryCurrent alone leaves less than FLOOR
    asked = []

    def stat(cgroup):
        asked.append(cgroup)
        return MEMORY_STAT
    m = L.memory(show=show_cg(total, high), meminfo=meminfo(4000000), loadavg=lambda: (0, 0, 0), stat=stat)
    assert asked == [CGROUP]
    assert m['total'] == total and m['cache'] == STAT_CACHE and m['current'] == total - STAT_CACHE
    assert L.headroom(m) == high - total + STAT_CACHE and L.admits(m)
    assert not L.admits(dict(m, current=m['total']))  # the old reading held this start
    said = L.describe(m)
    assert f"uses {m['current'] // MB} MB (and {STAT_CACHE // MB} MB of reclaimable cache)" in said


def test_real_use_near_the_limit_still_holds(monkeypatch):
    """#550: only reclaimable memory is taken off; anon memory near MemoryHigh holds as before."""
    monkeypatch.setattr(L, 'FLOOR', 700 * MB)
    monkeypatch.setattr(L, 'AVAIL_MIN', 1 * GB)
    high = 6144 * MB
    total = high - L.FLOOR + 1 * MB + STAT_CACHE
    m = L.memory(show=show_cg(total, high), meminfo=meminfo(4000000), loadavg=lambda: (0, 0, 0),
                 stat=lambda cg: MEMORY_STAT)
    assert L.headroom(m) == L.FLOOR - 1 * MB and not L.admits(m)


def test_an_unreadable_memory_stat_falls_back_to_memory_current(tmp_path, monkeypatch):
    """No memory.stat (no ControlGroup, a missing file): the gauge is MemoryCurrent, which can
    only hold more, never admit more."""
    m = L.memory(show=show_cg(3000 * MB, 4000 * MB), meminfo=meminfo(4000000), stat=lambda cg: '')
    assert m['current'] == m['total'] == 3000 * MB and m['cache'] == 0
    assert 'reclaimable' not in L.describe(m)
    monkeypatch.setattr(L, 'CGROUP_ROOT', tmp_path)
    assert L._memory_stat(CGROUP) == '' and L._memory_stat('') == '' and L._memory_stat('relative/x') == ''
    d = tmp_path / CGROUP.lstrip('/')
    d.mkdir(parents=True)
    (d / 'memory.stat').write_text(MEMORY_STAT)
    assert L._memory_stat(CGROUP) == MEMORY_STAT
    m = L.memory(show=show_cg(3000 * MB, 4000 * MB), meminfo=meminfo(4000000))  # the real reader
    assert m['current'] == 3000 * MB - STAT_CACHE


class Starter:
    def __init__(self, *results):
        self.results, self.calls = list(results), []

    def __call__(self, branch, window=None):
        self.calls.append((branch, window))
        return self.results.pop(0)


def test_a_memory_hold_writes_no_list():
    """tangentswarm #40 (Michal 2026-11-15 6:44 PM ET): the held-launch list is retired."""
    st = Starter((3, dict(held=True, window='mn-1-a', pane='%1')))
    assert L.launch('a', pr=1, brief='/b/1.txt', start=st)[0] == 'held'
    assert not hasattr(L, 'read_queue') and not hasattr(L, 'hold') and not hasattr(L, 'QUEUE')


def test_launch_sends_the_brief_line():
    sent = []
    st = Starter((0, dict(window='mn-1-a', pane='%1', unit='u1')))
    what, out = L.launch('a', 'mn-1-a', 1, '/b/1.txt', start=st, send=lambda *a: sent.append(a))
    assert what == 'launched' and sent == [('%1', 'u1', '/b/1.txt')]


def test_launch_reports_a_failed_brief_but_counts_as_launched():
    def boom(*a):
        raise RuntimeError('no ready Claude prompt')
    what, out = L.launch('a', brief='/b', start=Starter((0, dict(pane='%1', unit='u'))), send=boom)
    assert what == 'launched' and 'no ready' in out['brief_error']


def test_brief_line_is_one_line(brief_path):
    assert '\n' not in L.brief_line(brief_path) and brief_path in L.brief_line(brief_path)


def make_tick(prs, dry=True, data=None):
    t = tick.Tick.__new__(tick.Tick)
    t.dry, t.verbose, t.out, t.did, t.notes = dry, False, print, [], []
    t.prs, t.panes = prs, []

    class S:
        pass
    t.state = S()
    t.state.data = data if data is not None else {}
    return t


def scaffold_tick(monkeypatch, tmp_path, subject, brief_text='brief'):
    from tangentswarm import brief
    monkeypatch.setattr(brief, 'BRIEF_DIR', tmp_path)
    if brief_text:
        (tmp_path / '7.txt').write_text(brief_text)
    monkeypatch.setattr(tick, 'git', lambda path, *a: subject)
    pr = dict(number=7, state='OPEN', draft=True, branch='b', head='h' * 40, col='In Progress', parked=False,
              rank=1, item='i', title='t')
    shell = dict(id='%9', window='mn-7-b', claude=False, cls='shell', pr=7, parked=False, path='/w',
                 wt=dict(top='/w', branch='b', head='h' * 40, dirty=False, ahead=0))
    t = make_tick({7: pr})
    t.panes = [shell]
    return t


def test_an_idle_scaffold_shell_is_reported_not_queued(monkeypatch, tmp_path):
    """No held list (#40): the cascade's start retry starts it when capacity is free."""
    t = scaffold_tick(monkeypatch, tmp_path, 'Start #440')
    t.dry = False
    t.no_claude(7, t.prs[7], t.panes)
    assert t.did == [] and "the cascade's start retry starts it" in t.notes[0][1]


def test_shell_with_real_commits_or_no_brief_is_still_judgment(monkeypatch, tmp_path):
    t = scaffold_tick(monkeypatch, tmp_path, 'Fix the title record button')
    t.no_claude(7, t.prs[7], t.panes)
    assert 'Claude exited' in t.notes[0][1]
    (tmp_path / '7.txt').unlink()
    t = scaffold_tick(monkeypatch, tmp_path, 'Start #440', brief_text=None)
    t.no_claude(7, t.prs[7], t.panes)
    assert 'Claude exited' in t.notes[0][1]


def test_brief_line_tells_the_coder_to_use_absolute_image_urls(brief_path):
    line = L.brief_line(brief_path)
    assert 'absolute https URLs' in line and 'user-attachments' in line and 'swarm-shots' in line
    assert 'Never a relative file name' in line


def test_rows_of_the_retired_held_list_become_unstarted_records_once(tmp_path):
    """Codex on PR #46: a launch held before the upgrade kept its retry only in that file."""
    import json as _json
    from tangentswarm import slots
    old = tmp_path / 'swarm-held.json'
    old.write_text(_json.dumps([{'branch': 'b486', 'pr': 486, 'brief': '/b/486.txt'}]))
    assert L.migrate_held(old) == [486] and not old.exists()
    rec = slots.load()['unstarted']['486']
    assert rec['branch'] == 'b486' and rec['brief'] == '/b/486.txt'
    assert L.migrate_held(old) == []  # no file: nothing


def test_a_held_row_with_no_pr_gets_its_branchs_pr_or_stays_and_is_reported(tmp_path):
    """Codex on PR #46: the old hold() took pr=None; such a row was deleted with the file."""
    import json as _json
    from tangentswarm import slots
    old = tmp_path / 'swarm-held.json'
    old.write_text(_json.dumps([{'branch': 'found', 'brief': '/b/f.txt'}, {'branch': 'lost'}, 'junk']))
    said = []
    prs = {'found': 77}
    assert L.migrate_held(old, find_pr=prs.get, warn=said.append) == [77]
    assert slots.load()['unstarted']['77']['branch'] == 'found'
    assert _json.loads(old.read_text()) == [{'branch': 'lost'}, 'junk']  # kept, not deleted
    assert len(said) == 1 and 'lost' in said[0]
    prs['lost'] = 78  # its PR shows up: the next daemon start moves it
    assert L.migrate_held(old, find_pr=prs.get, warn=said.append) == [78]
    assert _json.loads(old.read_text()) == ['junk']


def test_an_unreadable_held_list_is_kept_and_reported(tmp_path):
    old = tmp_path / 'swarm-held.json'
    old.write_text('{not json')
    said = []
    assert L.migrate_held(old, warn=said.append) == [] and old.exists() and 'unreadable' in said[0]
    old.write_text('{}')
    assert L.migrate_held(old, warn=said.append) == [] and old.exists() and 'not a list' in said[1]


def test_the_scaffold_fallback_restores_the_retry_record(monkeypatch, tmp_path):
    from tangentswarm import slots
    t = scaffold_tick(monkeypatch, tmp_path, 'Start #440')
    t.dry = False
    t.no_claude(7, t.prs[7], t.panes)
    assert slots.load()['unstarted']['7']['branch'] == 'b'


def test_the_migration_reads_the_old_swarm_held_path(tmp_path, monkeypatch):
    """Codex on PR #46: the old code wrote the list to $SWARM_HELD when it was set."""
    import json as _json
    from tangentswarm import slots
    old = tmp_path / 'custom-held.json'
    old.write_text(_json.dumps([{'branch': 'b9', 'pr': 9, 'brief': '/b/9.txt'}]))
    monkeypatch.setattr(L, 'OLD_HELD', None)
    monkeypatch.setenv('SWARM_HELD', str(old))
    assert L.old_held() == old
    assert L.migrate_held() == [9] and not old.exists()
    assert slots.load()['unstarted']['9']['branch'] == 'b9'
    monkeypatch.delenv('SWARM_HELD')
    assert L.old_held() == L.HOME / 'var' / 'swarm-held.json'


def test_brief_line_carries_the_scratch_root_rule(brief_path):
    """#64: the one line every worker gets names the throwaway user / scratch root rule."""
    from tangentswarm.gatechecks import SCRATCH_RULE
    line = L.brief_line(brief_path)
    assert SCRATCH_RULE in line and line.isascii() and '\n' not in line
