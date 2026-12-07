"""tangentswarm #151 (platform #567 on 2026-11-18, #612 on 2026-11-30): an unstarted record
retried a worker start forever while a Claude was live in the PR's worktree, and the worker
got two relays for one conflict. No network: every pane, process and send is a fake."""
import json

from tangentswarm import board, flow, launcher as L, launches, slots

LIVE = 'another Claude is live in /x/platform.b (pid 42): one Claude per worktree; not starting another'


def no_start(*a, **k):
    raise AssertionError('swarm-start-scoped must not run while a Claude is live')


class Run:
    def __call__(self, argv, **k):
        class R:
            returncode, stdout, stderr = 0, 'OPEN' if argv[:3] == ['gh', 'pr', 'view'] else 'claude', ''
        return R()


def lz(find='%276', live=LIVE):
    return L.Launcher(g={}, run=Run(), launch=no_start, live=lambda branch: live,
                      find_pane=lambda pr: find)


# -- item 1: a live Claude gets the brief; no start, no endless retry ------------------------

def test_a_live_claude_gets_the_brief_and_the_record_goes(monkeypatch):
    """#567: the record (a merge-main relay, no brief_pane) made every pass call
    swarm-start-scoped, which refused. Now the brief goes to the live pane and nothing starts."""
    sent = []
    monkeypatch.setattr(launches, 'tell_brief', lambda pane, path: sent.append((pane, path)))
    slots.start_later(567, 'b', '/tmp/relay-567-merge-main.md')
    note = lz().start_existing(567, slots.load()['unstarted']['567'])
    assert sent == [('%276', '/tmp/relay-567-merge-main.md')]
    assert 'a Claude runs in the worktree (%276): brief line sent, no worker start' == note
    assert slots.load()['unstarted'] == {}


def test_a_busy_live_claude_keeps_the_record_for_the_brief_line_only(monkeypatch):
    def busy(pane, path):
        raise RuntimeError('prompt not empty')
    monkeypatch.setattr(launches, 'tell_brief', busy)
    slots.start_later(567, 'b', '/tmp/relay-567-merge-main.md')
    try:
        lz().start_existing(567, slots.load()['unstarted']['567'])
        raise AssertionError('the failed send must raise, so the retry runs')
    except RuntimeError as e:
        assert 'prompt not empty' in str(e)
    rec = slots.load()['unstarted']['567']
    assert rec['brief_pane'] == '%276' and rec['unit'] is None
    # the next pass: only the brief line, through tell_brief (no scope unit to wait on)
    sent = []
    monkeypatch.setattr(launches, 'tell_brief', lambda pane, path: sent.append((pane, path)))
    note = lz(live=None).start_existing(567, rec)
    assert sent == [('%276', '/tmp/relay-567-merge-main.md')] and 'brief line sent' in note
    assert slots.load()['unstarted'] == {}


def test_a_live_claude_with_no_pane_found_drops_the_record_with_a_notice(monkeypatch):
    monkeypatch.setattr(launches, 'tell_brief', no_start)
    slots.start_later(612, 'b', '/tmp/relay-612-fix.md')
    note = lz(find=None).start_existing(612, slots.load()['unstarted']['612'])
    assert 'STALE_START' in note and '/tmp/relay-612-fix.md' in note and 'no worker start' in note
    assert slots.load()['unstarted'] == {}


def test_a_resume_turns_the_unstarted_record_into_a_brief_for_its_pane():
    """#567: the resume in a rework slot left the unstarted record. Now it keeps the brief for
    the resumed pane only; a record with no brief goes."""
    slots.start_later(567, 'b', '/tmp/relay-567-merge-main.md')
    slots.unstarted_add(568, branch='c', brief='', setup='done')
    slots.unstarted_add(569, branch='d', brief='/b/569.txt', cloud=True)
    slots.unstarted_add(570, branch='e', brief='', issue=9, setup='pending')
    with slots.update() as d:
        for n in (567, 568, 569, 570):
            slots.claude_runs(d, n, '%276')
    st = slots.load()['unstarted']
    assert st['567']['brief_pane'] == '%276' and st['567']['unit'] is None
    assert '568' not in st and 'brief_pane' not in st['569']  # a cloud worker has no pane
    # Codex on PR #253: a setup that is not done stays for the start retry to finish
    assert st['570']['setup'] == 'pending' and 'brief_pane' not in st['570']


def test_a_pending_setup_is_finished_before_the_live_claude_gets_its_brief(tmp_path, monkeypatch):
    """Codex on PR #253: a launch failed in setup (board, brief), then a Claude came up in the
    worktree. The retry must finish the setup, then send the new brief, and start nothing."""
    from tangentswarm import brief
    monkeypatch.setattr(brief, 'BRIEF_DIR', tmp_path / 'briefs')
    monkeypatch.setattr(brief, 'write_brief', lambda n, **k: None)
    sent, setups = [], []
    monkeypatch.setattr(launches, 'tell_brief', lambda pane, path: sent.append((pane, path)))
    monkeypatch.setattr(L.Launcher, 'milestone', lambda self, n, pr: setups.append('milestone') or 'm')
    monkeypatch.setattr(L.Launcher, 'fast_track', lambda self, n, pr: setups.append('fast-track') or 'f')
    monkeypatch.setattr(L.Launcher, 'board', lambda self, n, pr: setups.append('board') or 'b')
    slots.unstarted_add(601, branch='b', issue=412, title='t', brief='', setup='pending')
    note = lz().start_existing(601, slots.load()['unstarted']['601'])
    assert setups == ['milestone', 'fast-track', 'board'] and 'brief line sent, no worker start' in note
    assert sent == [('%276', str(tmp_path / 'briefs' / '601.txt'))]
    assert slots.load()['unstarted'] == {}


def test_the_retry_says_a_claude_runs_and_uses_no_capacity(monkeypatch):
    """Item 2: the log said "its window has no Claude" while one ran."""
    from tangentswarm import advance as A, spool
    monkeypatch.setattr(launches, 'claude_live', lambda branch: LIVE if branch == 'b' else None)
    slots.start_later(567, 'b', '/tmp/relay-567-merge-main.md')
    slots.unstarted_add(568, branch='c', brief='/b/568.txt', issue=9, now=2)
    a = A.Cascade.__new__(A.Cascade)
    out = []
    a.out, a.dry = out.append, False
    assert a.retry_starts(slots.load()['unstarted'], 1) == 0  # only #568 takes the slot
    assert 'start: queued the brief of #567 (b): a Claude runs in the worktree; sending the brief' in out
    assert 'start: queued the worker start of #568 (c): its worktree has no Claude' in out
    assert sorted(json.loads(p.read_text())['pr'] for p in spool.SPOOL.glob('*.req.json')) == [567, 568]


# -- item 3: one relay per conflict ----------------------------------------------------------

def test_conflict_relay_kinds():
    assert slots.conflict_relay('/tmp/relay-567-premerge.md') == 'premerge'
    for name in ('relay-567-merge-main.md', 'relay-567-conflict.md', 'relay-567-mergemain-1356.md'):
        assert slots.conflict_relay('/tmp/' + name) == 'main'
    for name in ('relay-567-fix.md', 'relay-567-jobs.md', '/b/567.txt', '', None):
        assert slots.conflict_relay(name) is None


def test_a_merge_main_relay_drops_a_waiting_premerge_relay_and_back():
    slots.queue_revive(567, 'resolve on b-v5', relay='/tmp/relay-567-premerge.md', branch='b')
    assert slots.one_conflict_relay(567, '/tmp/relay-567-merge-main.md') == ['/tmp/relay-567-premerge.md']
    assert slots.load()['queued'] == {}
    slots.start_later(567, 'b', '/tmp/relay-567-merge-main.md')
    assert slots.one_conflict_relay(567, '/tmp/relay-567-merge-main.md') == []  # same kind: kept
    assert slots.one_conflict_relay(567, '/tmp/relay-567-jobs.md') == []  # not a conflict relay
    assert slots.one_conflict_relay(567, '/tmp/relay-567-premerge.md') == ['/tmp/relay-567-merge-main.md']
    assert slots.load()['unstarted'] == {}
    slots.unstarted_add(568, branch='c', brief='/b/568.txt', issue=9)  # a launch brief stays
    assert slots.one_conflict_relay(568, '/tmp/relay-568-premerge.md') == []


def make_flow(tmp_path, monkeypatch, rc=0, said='sent to its Claude'):
    monkeypatch.setattr(flow, 'RELAY_DIR', tmp_path)
    f = flow.Flow(dry_run=False, out=lambda line: None, g={}, now=lambda: 10_000)
    sent = []
    f.give_worker = lambda n, text, priority=False, queue=False: sent.append((n, text)) or (rc, said)
    return f, sent


def test_the_merge_main_relay_to_the_worker_drops_the_waiting_premerge_one(tmp_path, monkeypatch):
    f, sent = make_flow(tmp_path, monkeypatch)
    slots.start_later(567, 'b', str(tmp_path / 'relay-567-premerge.md'))
    waiting, _ = f.to_worker({'number': 567, 'branch': 'b'}, 'merge main', tmp_path / 'relay-567-merge-main.md')
    assert not waiting and sent == [(567, 'merge main')]
    assert slots.load()['unstarted'] == {}
    assert any('relay-567-merge-main.md replaces the waiting relay' in n for n in f.notes)


def test_the_premerge_relay_is_only_for_a_ready_pr(tmp_path, monkeypatch):
    """#567 was a draft In Progress PR when it got the -v5 relay and the merge-main one."""
    f, sent = make_flow(tmp_path, monkeypatch)
    rec = {'vbranch': 'b-v5', 'base': 'm', 'head': 'h'}
    p = dict(number=567, branch='b', col=board.IN_PROGRESS, head='h')
    assert f.vn_worker(p, rec) is False and sent == []
    assert any('not Ready: no pre-merge relay for b-v5' in n for n in f.notes)
    slots.start_later(567, 'b', str(tmp_path / 'relay-567-merge-main.md'))
    monkeypatch.setattr(flow, 'premerge_update', _no_premerge_update)
    assert f.vn_worker(dict(p, col=board.READY), rec) is True and len(sent) == 1
    assert slots.load()['unstarted'] == {}  # the waiting merge-main relay went


class _no_premerge_update:
    def __enter__(self):
        return {}

    def __exit__(self, *a):
        return False
