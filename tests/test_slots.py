import json
import subprocess
from pathlib import Path

import pytest

from tangentswarm import board, slots


def issue_nodes(issues):
    """Snapshot issue nodes. issues: (number, column[, {labels, milestone, repo, state}])."""
    nodes = []
    for t in issues:
        n, col, kw = t[0], t[1], (t[2] if len(t) > 2 else {})
        nodes.append({'id': f'I{n}', 'fieldValueByName': {'name': col, 'optionId': board.OPTION[col]},
                      'content': {'__typename': 'Issue', 'number': n, 'title': f'issue {n}',
                                  'state': kw.get('state', 'OPEN'),
                                  'repository': {'nameWithOwner': kw.get('repo', slots.REPO)},
                                  'milestone': ({'title': kw['milestone'], 'dueOn': kw.get('due')}
                                                if kw.get('milestone') else None),
                                  'labels': {'nodes': [{'name': l} for l in kw.get('labels', ())]}}})
    return nodes


def board_items(issues):
    """The boardcache snapshot answer for these issues (no PRs)."""
    from boardfake import answer
    return answer(issue_nodes(issues))


def pr_node(n, closes, col=board.IN_PROGRESS):
    return {'id': f'P{n}', 'fieldValueByName': {'name': col, 'optionId': board.OPTION[col]},
            'content': {'__typename': 'PullRequest', 'number': n, 'state': 'OPEN',
                        'repository': {'nameWithOwner': slots.REPO},
                        'closingIssuesReferences': {'nodes': [{'number': i} for i in closes]}}}


# -- (c) the launch picker: Backlog issues without a PR ---------------------------------

def test_launch_key_is_fast_track_then_nearest_due_date_then_number():
    """Michal 2026-11-15 12:31 AM ET: a deterministic sort, no LLM choice, no tokens."""
    issues = [
        dict(number=412),                                                    # no milestone
        dict(number=399),
        dict(number=510, milestone='ptw 15', due='2026-11-20T00:00:00Z'),
        dict(number=490, milestone='MVP', due='2026-12-15T00:00:00Z'),
        dict(number=505, milestone='ptw 15', due='2026-11-20T00:00:00Z'),
        dict(number=600, milestone='someday'),                               # milestone, no due date
        dict(number=700, labels=['Fast-Track']),                            # the label wins over all
        dict(number=650, ft=True),                                           # the active fast-track
    ]
    assert [i['number'] for i in sorted(issues, key=slots.launch_key)] == [650, 700, 505, 510, 490, 600, 399, 412]
    assert slots.launch_key(dict(number=1)) == slots.launch_key(dict(number=1))  # pure: same input, same key
    assert slots.key_text(issues[2]) == '#510=(ft:no,due:2026-11-20 ptw 15,n:510)'
    assert slots.key_text(issues[0]) == '#412=(ft:no,due:none,n:412)'
    assert slots.key_text(issues[5]) == '#600=(ft:no,due:none someday,n:600)'
    assert slots.key_text(issues[6]) == '#700=(ft:yes,due:none,n:700)'


def test_the_picker_takes_only_backlog_issues():
    """Michal 2026-11-15 12:16 AM ET: START_CLAUDE named Parked #344 (active_without_pr=1)
    while Backlog held the approved issues, so the tick launched nothing."""
    snap = {'issues': issue_nodes([
        (344, board.ACTIVE),                                   # Active: not the launch queue
        (499, board.BACKLOG), (412, board.BACKLOG),
        (505, board.BACKLOG, {'milestone': 'ptw 15', 'due': '2026-11-20T00:00:00Z'}),
        (490, board.BACKLOG, {'milestone': 'MVP', 'due': '2026-12-15T00:00:00Z'}),
        (420, board.BACKLOG, {'labels': ['parked']}),           # #870: this label means nothing
        (421, board.BACKLOG, {'labels': ['Triage']}),
        (430, board.TRIAGE), (431, board.BLOCKED), (432, board.INBOX), (433, board.DISCUSS),
        (434, board.BACKLOG),                                  # an open PR closes it
        (435, board.BACKLOG, {'repo': 'tangentcode/other'}), (436, board.BACKLOG, {'state': 'CLOSED'}),
        (507, board.BACKLOG, {'labels': ['fast-track']})]),
        'prs': [pr_node(90, [434])]}
    got = slots.backlog_issues(snap, active_ft=None, prs={}, now=0)
    assert [i['number'] for i in got] == [507, 505, 490, 412, 420, 499]
    ft = [i['number'] for i in slots.backlog_issues(snap, active_ft=499, prs={}, now=0)]
    assert ft[:2] == [499, 507]  # both fast-track: the lower number first


def test_the_picker_holds_no_issue_by_number_or_parked_label():
    """tangentswarm #873: no ticket number is held in code (and #870: no `parked` label)."""
    nums = [21, 38, 110, 350, 377, 412, 413]
    assert not hasattr(slots, 'NEVER_START')
    snap = {'issues': issue_nodes([(n, board.BACKLOG) for n in nums[:-1]]
                                  + [(413, board.BACKLOG, {'labels': ['Parked']})]), 'prs': []}
    assert [i['number'] for i in slots.backlog_issues(snap, prs={}, now=0)] == nums


def test_a_named_issue_is_not_named_again_until_the_grace_ends(tmp_path):
    snap = {'issues': issue_nodes([(412, board.BACKLOG), (413, board.BACKLOG)]), 'prs': []}
    path = tmp_path / 'slots.json'
    slots.mark_named([412], path=path, now=1000)
    named = slots.load(path)['named']
    assert [i['number'] for i in slots.backlog_issues(snap, named=named, now=1000 + 60)] == [413]
    assert [i['number'] for i in slots.backlog_issues(snap, named=named, now=1000 + slots.LAUNCH_GRACE)] == [412, 413]
    slots.mark_named([413], path=path, now=1000 + slots.LAUNCH_GRACE)  # drops the old entry
    assert set(slots.load(path)['named']) == {'413'}


@pytest.mark.parametrize('new, issues, ready, want', [
    (0, 19, 7, (3, 3)),   # Ready full: 3 new-work slots
    (2, 19, 7, (1, 3)),
    (3, 19, 7, (0, 3)),
    (3, 19, 2, (1, 4)),   # Ready short: a 4th slot
    (0, 2, 7, (2, 3)),    # never more than the issues waiting
    (5, 19, 7, (0, 3)),
])
def test_start_plan(new, issues, ready, want, monkeypatch):
    monkeypatch.setattr(slots, 'NEW_SLOTS', 3)  # tangentswarm #321: the table is for 3 and 4 slots
    monkeypatch.setattr(slots, 'NEW_SLOTS_SHORT', 4)
    assert slots.start_plan(new, [{}] * issues, ready, 6) == want


# -- running Claudes ----------------------------------------------------------------

def session(tmp_path, pid, cwd, sid, tmux='agents:@1.%9', status='idle'):
    d = tmp_path / 'claude-sessions'
    d.mkdir(exist_ok=True)
    (d / f'{pid}.json').write_text(json.dumps(dict(pid=pid, sessionId=sid, cwd=str(cwd), tmux=tmux, status=status)))


def test_branch_of_names_the_branch_of_a_rebase_in_progress(tmp_path):
    """#94: HEAD is detached during a rebase; the worker still owns its branch and its PR."""
    wt, gd = tmp_path / 'platform.x', tmp_path / 'gd'
    (wt / 'web').mkdir(parents=True)
    gd.mkdir()
    (wt / '.git').write_text(f'gitdir: {gd}\n')
    (gd / 'HEAD').write_text('0123456789abcdef0123456789abcdef01234567\n')
    assert slots._branch_of(wt / 'web') == ''
    (gd / 'rebase-apply').mkdir()
    (gd / 'rebase-apply' / 'head-name').write_text('refs/heads/feat/x\n')
    assert slots._branch_of(wt / 'web') == 'feat/x'


def test_running_lists_only_live_claudes_in_platform_worktrees(tmp_path, monkeypatch):
    monkeypatch.setattr(slots, 'WORKTREE_PARENT', tmp_path / 'ver')
    ver = tmp_path / 'ver'
    session(tmp_path, 11, ver / 'platform.a', 's-a', tmux='agents:@3.%30')
    session(tmp_path, 12, ver / 'platform.b', 's-b')          # dead
    session(tmp_path, 13, ver / 'platform', 's-main')         # the main checkout
    session(tmp_path, 14, ver / 'tangentswarm.x', 's-x')
    session(tmp_path, 15, ver / 'platform.c', 's-c', tmux='other:@1.%2')
    got = slots.running(alive=lambda pid: pid != 12, branch_of=lambda cwd: Path(cwd).name[9:])
    assert [(c['pid'], c['session'], c['pane'], c['branch']) for c in got] == [
        (11, 's-a', '%30', 'a'), (15, 's-c', '', 'c')]


def test_claude_counts_split_the_counted_claudes_into_working_and_idle(tmp_path):
    """tangentswarm #745: the status page shows how many of the counted Claudes work. #956: each
    running Claude counts, an idle one that is not a worker too."""
    ver = tmp_path / 'ver'
    session(tmp_path, 21, ver / 'platform.a', 's-a', status='busy')
    session(tmp_path, 22, ver / 'platform.b', 's-b')                    # idle worker
    session(tmp_path, 23, ver / 'platform.c', 's-c', status='busy')     # dead: a stale session file
    session(tmp_path, 24, tmp_path / 'other', 's-o', status='busy')     # busy non-worker
    session(tmp_path, 25, ver / 'tangentswarm.live', 's-live')          # idle non-worker: counted
    session(tmp_path, 26, ver / 'platform.d', 's-d', status='')         # no status: idle
    d = tmp_path / 'claude-sessions'
    (d / '27.json').write_text('not json')
    pids = [21, 22, 24, 25, 26, 27, 28]                                 # 27: bad file, 28: no file
    assert slots.claude_counts(sessions=d, pids=pids) == (7, 2)
    assert slots.live_claudes(sessions=d, pids=pids) == 7


def test_kinds_split_rework_from_new_work():
    claudes = slots.attach_prs([dict(cwd='/w/a', session='s1', branch='a'), dict(cwd='/w/b', session='s2', branch='b'),
                                dict(cwd='/w/c', session='s3', branch='c')],
                               {7: {'branch': 'a'}, 8: {'branch': 'b'}, 9: {'branch': 'c', 'col': board.READY}})
    k = slots.kinds(claudes, {'rework': {'8': {'worktree': '/w/b', 'session': 'old'}}})
    assert [c['pr'] for c in k['new']] == [7] and [c['pr'] for c in k['rework']] == [8]
    assert [c['pr'] for c in k['done']] == [9]  # its PR is in Ready: no new-work slot


def test_latest_session_reads_the_claude_project_dir(tmp_path):
    d = tmp_path / 'claude-projects' / '-home-u-ver-platform-x-y'
    d.mkdir(parents=True)
    import os
    for i, sid in enumerate(('old', 'new')):
        (d / f'{sid}.jsonl').write_text('{}')
        os.utime(d / f'{sid}.jsonl', (1000 + i, 1000 + i))
    assert slots.latest_session('/home/u/ver/platform.x-y') == 'new'
    assert slots.latest_session('/home/u/ver/platform.none') is None


# -- (a) park the Claude of a PR in Ready ----------------------------------------------------

def claude(pid, wt, branch, sid, pane='%1'):
    return dict(pid=pid, cwd=wt, branch=branch, session=sid, pane=pane, status='idle')


PRS = {7: dict(branch='b7', head='7' * 40, state='OPEN'), 8: dict(branch='b8', head='8' * 40, state='OPEN'),
       9: dict(branch='b9', head='9' * 40, state='OPEN')}
COLS = {board.READY: [dict(number=7), dict(number=8)], board.IN_PROGRESS: [dict(number=9)]}


def test_park_records_the_session_then_parks_only_ready_prs():
    parked, out = [], []

    def park(c, say):
        assert slots.load()['parked'][str(c['pr'])]['session'] == c['session']  # recorded before the /exit
        c['window'] = f"mn-{c['pr']}-x"
        parked.append(c['pr'])
    cl = [claude(1, '/w/b7', 'b7', 's7', '%7'), claude(2, '/w/b9', 'b9', 's9', '%9'),
          claude(3, '/w/b8', 'b8', 's8', '')]  # #8 runs outside the agents session
    assert slots.park_ready(PRS, COLS, out=out.append, claudes=cl, park=park) == [7]
    assert parked == [7]
    rec = slots.load()['parked']['7']
    assert (rec['session'], rec['window'], rec['worktree'], rec['head']) == ('s7', 'mn-7-x', '/w/b7', '7' * 40)
    assert 'park: #8 Claude pid 3 is not in the agents tmux session: not parked' in out


def test_park_dry_run_changes_nothing():
    out = []
    slots.park_ready(PRS, COLS, dry=True, out=out.append, claudes=[claude(1, '/w/b7', 'b7', 'abcdef123')],
                     park=lambda c, say: pytest.fail('a dry run parked'))
    assert out == ['park: would park #7 (pane %1, session abcdef12): its PR is in Ready']
    assert not slots.STATE.exists()


def test_a_refused_park_keeps_the_claude_and_the_session_record():
    out = []
    slots.park_ready(PRS, COLS, out=out.append, claudes=[claude(1, '/w/b7', 'b7', 's7')],
                     park=lambda c, say: 'mn-7-x: prompt is not empty')
    assert out == ['park: #7 not parked: mn-7-x: prompt is not empty']
    assert slots.load()['parked']['7']['session'] == 's7'


def test_a_rework_claude_back_in_ready_is_parked_even_without_a_new_head():
    """MethBot 2026-11-15 3:35 AM ET: a rework Claude kept its slot because it pushed no new
    head, and rework=3/3 held #516 with NEEDS_WORKER."""
    slots.save({'parked': {}, 'rework': {'7': dict(worktree='/w/b7', session='s7', head='7' * 40,
                                                   feedback='Coordinator: #7 conflicts with work'),
                                         '5': dict(worktree='/w/b5', head='5' * 40)}})
    out, cl = [], [claude(1, '/w/b7', 'b7', 's7')]
    assert slots.park_ready(PRS, COLS, out=out.append, claudes=cl, park=lambda c, say: None) == [7]
    st = slots.load()
    assert st['rework'] == {} and st['parked']['7']['head'] == '7' * 40  # #5 is no longer open: forgotten


def test_a_screenshot_job_keeps_its_claude_until_the_body_has_an_image():
    """#519: revived for screenshots while its card stayed in Ready; it is parked once the
    body has an image (the reason is gone), not before."""
    text = 'Coordinator: #7 needs screenshots before Human Review. Take them from staging.'
    slots.save({'parked': {}, 'rework': {'7': dict(worktree='/w/b7', session='s7', head='7' * 40,
                                                   feedback=text, reason=slots.revive_reason(text))}})
    out, cl = [], [claude(1, '/w/b7', 'b7', 's7')]
    assert slots.park_ready(PRS, COLS, out=out.append, claudes=cl, park=lambda c, say: None) == []
    assert out == ['park: #7 is in rework and its PR body has no screenshot yet: it keeps running']
    prs = {**PRS, 7: dict(PRS[7], body='![shot](https://github.com/user-attachments/assets/0123456789abcdef0123)')}
    assert slots.park_ready(prs, COLS, out=out.append, claudes=cl, park=lambda c, say: None) == [7]


# -- (b) revive ------------------------------------------------------------------------

class Refused(Exception):
    pass


class FakeSP:
    """The swarm_parking surface that revive uses."""
    Refused = Refused
    SESSION, SLICE, MB = 'agents', 'swarm-workers.slice', 1024 ** 2
    RESUME_PARK_NEED_MB, RESUME_MIN_MB = 450, 400

    def __init__(self, wt, live=None, room=2000):
        self.wt, self.live, self.room, self.removed = wt, live, room, []
        import contextlib
        self.flocked = lambda name, blocking=True: contextlib.nullcontext(True)

    def resolve(self, host, key):
        return 'mn-7-b7', self.wt, 'b7', {'window': 'mn-7-b7'}

    def resume_lock(self, w):
        return 'resume-' + w

    def live_pane(self, host, w):
        return self.live

    def idle_shell_problem(self, host, p, wt):
        return None

    def scoped_command(self, window, resume=True):
        assert resume is False
        return ['XDG_RUNTIME_DIR=/run/user/1', 'systemd-run', '--user', '--scope', '--unit=u1', '--', 'claude'], 'u1'

    def launch_line(self, argv):
        return ' '.join(argv)

    def headroom(self, host):
        return self.room * self.MB

    def shell_for(self, host, window, wt, existing=None):
        return (existing or {}).get('pane', '%50'), bool(existing)

    def pretrust(self, wt, **kw):  # tangentswarm #549: recorded, so a test can check it came first
        self.__dict__.setdefault('trusted', []).append(str(wt))
        return {'status': 'trusted'}

    def wait_ready(self, host, pane, unit):
        return True, ''

    def remove_window(self, w):
        self.removed.append(w)


class FakeHost:
    def __init__(self):
        self.typed, self.told = [], []

    def type_line(self, pane, line):
        self.typed.append((pane, line))

    def tell(self, pane, text):
        self.told.append((pane, text))

    def run_park(self, mb):
        pass


@pytest.fixture
def wt(tmp_path, monkeypatch):
    import subprocess
    w = tmp_path / 'platform.b7'
    subprocess.run(['git', 'init', '-q', '-b', 'b7', str(w)], check=True)
    subprocess.run(['git', '-C', str(w), '-c', 'user.name=t', '-c', 'user.email=t@e', 'commit', '-q',
                    '--allow-empty', '-m', 'x'], check=True)
    return str(w)


def test_revive_resumes_the_recorded_session_and_sends_the_feedback(wt):
    slots.save({'parked': {'7': dict(session='sid-7', worktree=wt)}, 'rework': {}})
    sp, host, out = FakeSP(wt, live={'pane': '%50', 'agent': None}), FakeHost(), []
    rc = slots.revive('#7', 'Fix the\nlabel   text.', out=out.append, sp=sp, host=host, claudes=[])
    assert rc == 0
    assert host.typed == [('%50', 'XDG_RUNTIME_DIR=/run/user/1 systemd-run --user --scope --unit=u1 -- claude '
                                  '--resume sid-7')]
    assert host.told == [('%50', 'Fix the label text.')]  # one line
    st = slots.load()
    assert st['parked'] == {} and st['rework']['7']['session'] == 'sid-7' and st['rework']['7']['worktree'] == wt
    assert sp.removed == ['mn-7-b7']


def test_revive_falls_back_to_the_newest_session_of_the_worktree(wt):
    d = slots.PROJECTS / slots.re.sub(r'[^A-Za-z0-9]', '-', wt)
    d.mkdir(parents=True)
    (d / 'sid-latest.jsonl').write_text('{}')
    host = FakeHost()
    assert slots.revive(7, 'go', out=lambda s: None, sp=FakeSP(wt), host=host, claudes=[]) == 0
    assert host.typed[0][1].endswith('--resume sid-latest')


def test_revive_is_held_when_the_rework_slots_are_full(wt, monkeypatch):
    monkeypatch.setattr(slots, 'REWORK_SLOTS', 2)
    slots.save({'parked': {}, 'rework': {'1': dict(worktree='/w/1'), '2': dict(worktree='/w/2')}})
    out, host = [], FakeHost()
    cl = [claude(1, '/w/1', 'b1', 's1'), claude(2, '/w/2', 'b2', 's2')]
    assert slots.revive(7, 'go', out=out.append, sp=FakeSP(wt), host=host, claudes=cl) == 3
    assert out == ['held: the 2 rework slots are in use (#1, #2); try again when one is parked'] and not host.typed


def test_revive_of_a_running_claude_only_sends_the_feedback(wt):
    host = FakeHost()
    rc = slots.revive(7, 'more', out=lambda s: None, sp=FakeSP(wt, live={'pane': '%5', 'agent': 'claude'}),
                      host=host, claudes=[claude(1, wt, 'b7', 's7')])
    assert rc == 0 and host.typed == [] and host.told == [('%5', 'more')]
    assert slots.load()['rework']['7']['pane'] == '%5'


def test_revive_dry_run_and_empty_feedback(wt):
    out, host = [], FakeHost()
    assert slots.revive(7, '  ', out=out.append, sp=FakeSP(wt), host=host) == 1
    assert out == ['refused: the feedback is empty']
    assert slots.revive(7, 'go', dry=True, out=out.append, sp=FakeSP(wt), host=host, claudes=[]) == 0
    assert out[-2].startswith('would resume #7 in mn-7-b7 (no saved session: a fresh Claude)')
    assert '--continue' not in out[-2] and '--resume' not in out[-2]  # tangentswarm #498
    assert not host.typed and not host.told and not slots.STATE.exists()


FRESH = 'XDG_RUNTIME_DIR=/run/user/1 systemd-run --user --scope --unit=u1 -- claude'


def test_revive_with_no_saved_session_starts_a_fresh_claude(wt):
    """tangentswarm #498 (platform #120): no session id and no transcript for the worktree:
    a fresh Claude gets the rework text. "claude --continue" exited there on every pass."""
    assert slots.latest_session(wt) is None
    sp, host, out = FakeSP(wt), FakeHost(), []
    assert slots.revive(7, 'Rebuild it on main.', out=out.append, sp=sp, host=host, claudes=[]) == 0
    assert host.typed == [('%50', FRESH)]
    assert host.told == [('%50', 'Rebuild it on main.')]
    assert slots.load()['rework']['7']['session'] == ''
    assert out[-1] == '#7: Claude started fresh in mn-7-b7 (%50) in a rework slot; feedback sent'


EXITED = "Claude exited back to the shell in pane %50 before it was ready"
NEVER_LEFT = "the launch line never left the shell in pane %50"  # it exited between two polls


class GoneSessionSP(FakeSP):
    """The first launch (--resume) exits back to the shell; a later one reaches the prompt."""
    def __init__(self, wt, shell_problem=None, why=EXITED, **kw):
        super().__init__(wt, **kw)
        self.waits, self.problem, self.why = 0, shell_problem, why

    def wait_ready(self, host, pane, unit):
        self.waits += 1
        if self.waits == 1:
            return False, self.why
        return True, ''

    def idle_shell_problem(self, host, p, wt):
        return self.problem


class ScreenHost(FakeHost):
    def __init__(self, text):
        super().__init__()
        self.text = text

    def screen(self, pane):
        return self.text, False


@pytest.mark.parametrize('why', [EXITED, NEVER_LEFT])
def test_revive_of_a_recorded_session_that_is_not_saved_starts_fresh_once(wt, why):
    """tangentswarm #498, the same class: the recorded session id has no transcript any more
    ("No conversation found with session ID"). One fresh start in the same shell. Codex on PR
    #499: also when Claude exited between two polls of wait_ready (NEVER_LEFT)."""
    slots.save({'parked': {'7': dict(session='sid-7', worktree=wt)}, 'rework': {}})
    screen = f'$ systemd-run --unit=u1 -- claude --resume sid-7\nNo conversation found with session ID: sid-7\n$ '
    sp, host, out = GoneSessionSP(wt, why=why), ScreenHost(screen), []
    assert slots.revive(7, 'go', out=out.append, sp=sp, host=host, claudes=[]) == 0
    assert host.typed == [('%50', FRESH + ' --resume sid-7'), ('%50', FRESH)]
    assert host.told == [('%50', 'go')] and slots.load()['rework']['7']['session'] == ''


@pytest.mark.parametrize('screen, problem', [
    ('Segmentation fault\n$ ', None),                       # another failure: the session may be saved
    # the answer to an earlier launch in the pane (unit u0), then another failure of this one (u1)
    ('$ systemd-run --unit=u0 -- claude --resume old\nNo conversation found with session ID: old\n'
     '$ systemd-run --unit=u1 -- claude --resume sid-7\nKilled\n$ ', None),
    ('No conversation found with session ID: sid-7', 'busy'),  # the shell is not idle now
])
def test_a_failed_resume_records_no_rework_and_starts_nothing_else(wt, screen, problem):
    """Class 3: a failed resume is not recorded as a running rework, and the parked record
    (with its session) stays for the next try. Class 1: no second line in a shell that is not idle."""
    slots.save({'parked': {'7': dict(session='sid-7', worktree=wt)}, 'rework': {}})
    sp, host, out = GoneSessionSP(wt, shell_problem=problem), ScreenHost(screen), []
    assert slots.revive(7, 'go', out=out.append, sp=sp, host=host, claudes=[]) == 1
    assert host.typed == [('%50', FRESH + ' --resume sid-7')] and not host.told
    st = slots.load()
    assert st['rework'] == {} and st['parked']['7']['session'] == 'sid-7'
    assert out[-1].startswith('failed: #7: Claude exited back to the shell')


def test_revive_is_held_without_memory(wt):
    out = []
    assert slots.revive(7, 'go', out=out.append, sp=FakeSP(wt, room=100), host=FakeHost(), claudes=[]) == 3
    assert out[-1].startswith('held: mn-7-b7 needs 400 MB')


def test_make_host_takes_the_tmux_modules_from_the_deployed_checkout(tmp_path, monkeypatch):
    pkg = tmp_path / 'srv' / 'tangentswarm'
    pkg.mkdir(parents=True)
    (pkg / '__init__.py').write_text('')
    (pkg / 'tmux.py').write_text('WHERE = "srv"\ndef run_checked(*a): pass\n')
    (pkg / 'registry.py').write_text('from . import tmux\ndef shell_problem(*a): return tmux.WHERE\n')
    (pkg / 'agents.py').write_text('from . import registry, tmux\n')
    monkeypatch.setattr(slots, 'TMUX_SRC', tmp_path / 'srv')
    monkeypatch.setattr(slots, 'TMUX_PKG', 'swarm_tmux_test')

    class SP:
        RUNTIME_DIR = '/run/user/1'

        class Host:
            def __init__(self):
                raise AssertionError('the default Host would import the caller checkout')
    h = slots.make_host(SP)
    assert h.registry.shell_problem() == 'srv' and h.env['XDG_RUNTIME_DIR'] == '/run/user/1'
    monkeypatch.setattr(slots, 'TMUX_SRC', tmp_path / 'none')
    with pytest.raises(AssertionError):
        slots.make_host(SP)


def test_idle_workers_in_staging_and_human_review_are_parked_too():
    """MethBot 2026-11-15 4:13 AM ET: #531 and #532 were in Staging with idle Claudes since
    about 3:00 and held two of the cap slots, because park looked only at Ready."""
    cols = {board.STAGING: [dict(number=7)], board.HUMAN_REVIEW: [dict(number=8)], board.IN_PROGRESS: [dict(number=9)]}
    cl = [dict(claude(1, '/w/b7', 'b7', 's7', '%7'), status='idle'), dict(claude(2, '/w/b8', 'b8', 's8', '%8'), status='busy'),
          dict(claude(3, '/w/b9', 'b9', 's9', '%9'), status='idle')]
    out = []
    assert slots.park_ready(PRS, cols, out=out.append, claudes=cl, park=lambda c, say: None) == [7]
    assert 'park: #7 parked; session s7 kept for swarm-revive 7' in out  # #8 is busy, #9 is still in work


def test_the_cap_counts_every_running_claude_from_proc(tmp_path, monkeypatch):
    """tangentswarm #956: the idle live slot was not counted, so 6 of 7 running Claudes counted.
    The session files do not decide it: one Claude here has no file, and one file is stale."""
    from test_sanity import fake_proc
    ver = tmp_path / 'ver'
    session(tmp_path, 1, ver / 'platform.a', 's-1')
    session(tmp_path, 2, ver / 'tangentswarm.x', 's-2', status='busy')
    session(tmp_path, 3, ver / 'tangentswarm.live', 's-3')               # idle, not on a ticket
    session(tmp_path, 9, ver / 'platform.gone', 's-9', status='busy')    # its process ended
    monkeypatch.setattr(slots, 'PROC', fake_proc(tmp_path, {
        1: ('claude', 'claude', ver / 'platform.a', 0),
        2: ('claude', 'claude --resume x', ver / 'tangentswarm.x', 0),
        3: ('claude', 'claude', ver / 'tangentswarm.live', 0),
        4: ('claude', 'claude', tmp_path / 'claude-talk-control', 0),    # no session file
        5: ('bash', 'bash -c claude', ver / 'tangentswarm.x', 2),
        6: ('claude', 'claude -p hi', ver / 'tangentswarm.x', 5),        # part of pid 2
        7: ('python3', 'python3 -m claude_tool', ver, 0)}))
    assert slots.claude_counts() == (4, 1)
    assert slots.live_claudes() == slots.claude_load() == 4
    monkeypatch.setattr(slots, 'MAX_CLAUDES', 4)
    assert slots.capacity(mem=lambda: None) == (0, '4 Claudes run or start (cap 4)')
    from tangentswarm import livestate
    h = livestate.host(mem=lambda: None)  # the status page: the same count and the same cap
    assert (h['claudes'], h['claudes_working'], h['max_claudes']) == (4, 1, 4)


def test_a_refused_park_names_the_leftover_process_to_the_worker_once():
    told, out = [], []
    left = [(2790171, '.venv/bin/python tcode-server.py --port 5391')]
    for _ in range(2):
        slots.relay_leftovers(532, '/w/b532', out=out.append, find=lambda cwd: left,
                              tell=lambda n, text: told.append((n, text)))
    assert len(told) == 1 and 'pid 2790171' in told[0][1]
    assert out == ['park: #532: asked its worker to stop 1 leftover process(es): 2790171']
    left.append((2790200, 'node vite'))
    slots.relay_leftovers(532, '/w/b532', out=out.append, find=lambda cwd: left,
                          tell=lambda n, text: told.append((n, text)))
    assert len(told) == 2  # a new set of pids is told again


def test_idle_non_pr_workers_are_parked_but_never_a_coordinator(tmp_path, monkeypatch):
    """Michal 2026-11-15 4:40 AM ET: idle agents get /exit; the window stays (imp-22-rtl-eval)."""
    d = tmp_path / 'sessions'
    d.mkdir()
    now = 100_000.0
    rows = [(1, '/home/u/ver/implish.rtl-eval', 'idle', '%151', now - 3 * 3600),   # imp-22: parked
            (2, '/home/u/ver/tangentswarm.auto', 'idle', '%9', now - 3 * 3600),    # meth-26: coordinator
            (3, '/home/u/ver/implish.other', 'idle', '%7', now - 60),             # idle 1 min: kept
            (4, '/home/u/ver/platform.x', 'idle', '%5', now - 3 * 3600),          # PR worker: by its card
            (5, '/home/u/ver/implish.busy', 'busy', '%4', now - 3 * 3600)]
    for pid, cwd, st, pane, at in rows:
        (d / f'{pid}.json').write_text(json.dumps({'pid': pid, 'cwd': cwd, 'status': st, 'sessionId': f's{pid}',
                                                   'tmux': f'agents:@1.{pane}', 'statusUpdatedAt': at * 1000}))
    monkeypatch.setattr(slots, 'WORKTREE_PARENT', Path('/home/u/ver'))
    windows = {'%151': 'imp-22-rtl-eval', '%9': 'meth-26-auto-coordinator-1', '%7': 'imp-23-other',
               '%5': 'mn-5-x', '%4': 'imp-24-busy'}
    found = slots.idle_others(sessions=d, alive=lambda pid: True, now=now, windows=windows)
    assert [c['window'] for c in found] == ['imp-22-rtl-eval'] and found[0]['idle_s'] == 3 * 3600
    out, exited = [], []
    assert slots.park_idle_others(out=out.append, found=found, park=lambda c, say: exited.append(c['pane'])) == \
        ['imp-22-rtl-eval']
    assert exited == ['%151'] and slots.load()['parked']['imp-22-rtl-eval']['session'] == 's1'
    assert out == ['park: imp-22-rtl-eval parked after 180 min idle; session s1 kept; its window stays']
    lines = []
    slots.report(out=lines.append)  # a window-keyed entry does not break the report
    assert any(l.startswith('parked imp-22-rtl-eval') for l in lines)


@pytest.mark.parametrize('window, worker', [
    ('imp-22-rtl-eval', True),              # a letters-only code: as before
    ('mn-5-x', True),
    ('tangentswarm-555-slots-worker', True),
    ('b4-48-fix-login', True),              # tangentswarm #537: a digit in the code
    ('b4-gd-7-board', True),                # a repo-name code with a hyphen and a digit
    ('a1b2-3-x', True),
    ('claude-swarm-shells', False),         # no number part: not a worker window
    ('dol-cert-caller', False),
    ('events', False),
    ('b4', False),
    ('b4-gd', False),
    ('b4-48', False),                       # no branch after the number
    ('b4-48-', False),
    ('4b-48-fix', False),                   # a code starts with a letter
    ('48-fix', False),
    ('2026-12-13-notes', False),
    ('b4-4x-fix', False),                   # the part after the code is all digits
    ('B4-48-fix', False),
    ('b4_gd-48-fix', False),
    (' b4-48-fix', False),
    ('', False)])
def test_worker_window_allows_digits_in_the_code(window, worker):
    """tangentswarm #537: b4-48-... is a worker window; windows with no code-nnn-branch form are not."""
    assert bool(slots.WORKER_WINDOW.match(window)) is worker


def test_idle_worker_with_a_digit_code_is_parked_and_unrelated_windows_are_not(tmp_path, monkeypatch):
    """tangentswarm #537: idle_others finds b4-48-... and b4-gd-7-..., keeps imp-22-rtl-eval as
    before, and leaves a coordinator and the windows with no code-nnn-branch form alone."""
    d = tmp_path / 'sessions'
    d.mkdir()
    now = 100_000.0
    idle_at = now - slots.IDLE_PARK - 1
    windows = {'%1': 'b4-48-fix-login', '%2': 'b4-gd-7-board', '%3': 'imp-22-rtl-eval',
               '%4': 'claude-swarm-shells', '%5': 'b4', '%6': 'b4-gd', '%7': '4b-48-fix',
               '%8': slots.NO_PARK_PREFIXES[0] + '26-auto-coordinator-1', '%9': '2026-12-13-notes'}
    for i, pane in enumerate(sorted(windows), 1):
        (d / f'{i}.json').write_text(json.dumps({'pid': i, 'cwd': f'/home/u/ver/other.w{i}', 'status': 'idle',
                                                 'sessionId': f's{i}', 'tmux': f'{slots.TMUX_SESSION}:@1.{pane}',
                                                 'statusUpdatedAt': idle_at * 1000}))
    monkeypatch.setattr(slots, 'WORKTREE_PARENT', Path('/home/u/ver'))
    found = slots.idle_others(sessions=d, alive=lambda pid: True, now=now, windows=windows)
    assert sorted(c['window'] for c in found) == ['b4-48-fix-login', 'b4-gd-7-board', 'imp-22-rtl-eval']


def _writer(path, base, n):
    from tangentswarm import slots as S
    for i in range(n):
        S.unstarted_add(base + i, path=path, branch='b')


def test_concurrent_writers_never_lose_a_record(tmp_path):
    """Codex on PR #26: the spool's launchers and the cascade wrote the state at the same
    time with no lock; one could drop another's unstarted or parked record."""
    import multiprocessing
    from tangentswarm import slots as S
    path = tmp_path / 'slots.json'
    ctx = multiprocessing.get_context('fork')
    procs = [ctx.Process(target=_writer, args=(path, k * 100, 25)) for k in range(4)]
    for p in procs:
        p.start()
    for p in procs:
        p.join(30)
        assert p.exitcode == 0
    assert len(S.load(path)['unstarted']) == 100
    assert not list(tmp_path.glob('*.tmp'))


def test_revive_holds_a_new_claude_at_the_global_cap_but_still_tells_a_running_one(wt, monkeypatch):
    """Codex on PR #26: a resume started a Claude with MAX_CLAUDES already running."""
    monkeypatch.setattr(slots, 'live_claudes', lambda *a, **k: slots.MAX_CLAUDES)
    out, host = [], FakeHost()
    assert slots.revive(7, 'go', out=out.append, sp=FakeSP(wt), host=host, claudes=[]) == 3
    assert not host.typed and 'cap' in out[-1]
    host = FakeHost()
    rc = slots.revive(7, 'more', out=lambda s: None, sp=FakeSP(wt, live={'pane': '%5', 'agent': 'claude'}),
                      host=host, claudes=[claude(1, wt, 'b7', 's7')])
    assert rc == 0 and host.told == [('%5', 'more')]


def test_claude_load_counts_live_claudes_and_spool_starts_only(monkeypatch):
    """tangentswarm #44: no reservations, no held list; the spool requests are live work."""
    from tangentswarm import spool
    monkeypatch.setattr(slots, 'MAX_CLAUDES', 10)  # tangentswarm #321: room over a load of 5, set here
    monkeypatch.setattr(slots, 'live_claudes', lambda *a, **k: 3)
    slots.save({'launching': {'5': __import__('time').time()}, 'unstarted': {'601': {'branch': 'b'}}})
    assert slots.claude_load() == 3
    spool.submit('launch', '', issue=40)
    spool.submit('start', '', pr=601)
    spool.submit('handoff', '/w')
    assert slots.claude_load() == 5
    assert slots.capacity() == (slots.MAX_CLAUDES - 5, '')
    assert slots.capacity(mine=1) == (slots.MAX_CLAUDES - 4, '')


def test_a_revive_is_one_events_row(wt):
    """tangentswarm #32: resuming an agent and feedback to a running one are logged."""
    from tangentswarm import eventdb
    host = FakeHost()
    slots.revive(7, 'more', out=lambda s: None, sp=FakeSP(wt, live={'pane': '%5', 'agent': 'claude'}),
                 host=host, claudes=[claude(1, wt, 'b7', 's7')])
    (r,) = eventdb.store().rows("source='slots'")
    assert r['event'] == 'feedback' and r['action'] == 'done' and r['pr'] == 7


# -- tangentswarm #99: the live Claude of a Project 6 PR ------------------------------------

@pytest.mark.usefixtures('swarm_made_trees')
def test_project6_repo_names_only_worker_worktrees(tmp_path, monkeypatch):
    ver = tmp_path / 'ver'
    monkeypatch.setattr(slots, 'WORKTREE_PARENT', ver)
    assert slots.project6_repo(ver / 'tangentswarm.a') == 'tangentcode/tangentswarm'
    assert slots.project6_repo(ver / 'methodology.b') == 'tangentcode/methodology'
    assert slots.project6_repo(ver / 'tangentswarm') is None and slots.project6_repo(ver / 'platform.a') is None
    assert slots.project6_repo(tmp_path / 'tangentswarm.a') is None and slots.project6_repo(None) is None


@pytest.mark.usefixtures('swarm_made_trees')
def test_p6_worker_finds_the_one_live_claude_on_the_branch(tmp_path, monkeypatch):
    ver = tmp_path / 'ver'
    monkeypatch.setattr(slots, 'WORKTREE_PARENT', ver)
    session(tmp_path, 21, ver / 'tangentswarm.a', 's-a', tmux='agents:@3.%30')
    session(tmp_path, 22, ver / 'methodology.a', 's-m', tmux='agents:@4.%40')   # another repo, same branch
    session(tmp_path, 23, ver / 'platform.a', 's-p', tmux='agents:@5.%50')      # a platform worker
    session(tmp_path, 24, ver / 'tangentswarm.b', 's-b', tmux='agents:@6.%60')  # dead
    kw = dict(alive=lambda pid: pid != 24, branch_of=lambda cwd: Path(cwd).name.split('.', 1)[1])
    c, why = slots.p6_worker('tangentcode/tangentswarm', 'a', **kw)
    assert why is None and (c['pid'], c['pane']) == (21, '%30')
    c, why = slots.p6_worker('tangentcode/methodology', 'a', **kw)
    assert (c['pid'], c['pane']) == (22, '%40')
    assert slots.p6_worker('tangentcode/tangentswarm', 'b', **kw) == (
        None, 'no live Claude in a tangentcode/tangentswarm worktree on branch b')
    assert slots.p6_worker('tangentcode/tangentswarm', '', **kw)[1] == 'the PR head branch is unknown'


def test_p6_worker_refuses_no_pane_and_two_claudes():
    one = dict(cwd='/v/tangentswarm.a', branch='a', pane='')
    assert 'has no agents pane' in slots.p6_worker('r', 'a', claudes=[one])[1]
    two = [dict(one, pane='%1'), dict(cwd='/v/tangentswarm.b', branch='a', pane='%2')]
    assert slots.p6_worker('r', 'a', claudes=two)[1].startswith('2 live Claudes on branch a')


def test_tell_p6_sends_one_line_and_reports_a_failed_send():
    c = [dict(cwd='/v/tangentswarm.a', branch='a', pane='%7')]
    told = []
    ok, note = slots.tell_p6('tangentcode/tangentswarm', 9, 'a', 'fix\nthis', claudes=c,
                             tell=lambda pane, text: told.append((pane, text)))
    assert ok and told == [('%7', 'fix this')] and 'tangentcode/tangentswarm#9' in note

    def boom(pane, text):
        raise RuntimeError('busy')
    ok, note = slots.tell_p6('tangentcode/tangentswarm', 9, 'a', 'x', claudes=c, tell=boom)
    assert not ok and 'not sent: RuntimeError: busy' in note
    assert slots.tell_p6('r', 9, 'a', '  ', claudes=c, tell=boom) == (False, 'refused: the feedback is empty')


# -- tangentswarm #102: a held revive is queued and runs when a rework slot frees ----------

def test_a_held_revive_is_queued_and_runs_after_a_slot_frees(wt, monkeypatch):
    monkeypatch.setattr(slots, 'REWORK_SLOTS', 2)
    slots.save({'parked': {}, 'rework': {'1': dict(worktree='/w/1'), '2': dict(worktree='/w/2')}})
    host, out = FakeHost(), []
    cl = [claude(1, '/w/1', 'b1', 's1'), claude(2, '/w/2', 'b2', 's2')]

    def again(n, text, **k):
        return slots.revive(n, text, sp=FakeSP(wt), host=host, claudes=cl, **k)
    assert again(7, 'merge origin/main', out=out.append, queue=True) == 3
    assert out[-1].startswith('queued: #7 is revived when a rework slot frees')
    assert slots.load()['queued']['7']['text'] == 'merge origin/main'
    assert 'queued revive #7' in ' '.join(_report())

    # the slots are still full: the queue keeps it and tells nothing
    said = []
    assert slots.run_queued(out=said.append, revive_fn=again) == []
    assert '7' in slots.load()['queued'] and not host.told and 'still held' in said[-1]

    # #1 is parked: its slot frees, and the next run revives #7 with the queued feedback
    with slots.update() as st:
        st['rework'].pop('1')
    cl.pop(0)
    assert slots.run_queued(out=said.append, revive_fn=again) == [7]
    assert host.told == [('%50', 'merge origin/main')] and slots.load()['queued'] == {}
    assert said[-1].startswith('revive queue: #7 revived')


def _report():
    lines = []
    import unittest.mock as m
    with m.patch.object(slots, 'running', lambda: []):
        slots.report(out=lines.append)
    return lines


def test_a_held_revive_without_queue_is_not_queued(wt, monkeypatch):
    """flow.give_worker does not retry by itself (tangentswarm #101: a held revive waits in the queue)."""
    assert slots.revive(7, 'go', out=lambda s: None, sp=FakeSP(wt, room=100), host=FakeHost(), claudes=[]) == 3
    assert slots.load()['queued'] == {}


def test_the_queue_drops_a_closed_pr_and_a_refused_revive(tmp_path):
    slots.queue_revive(7, 'a', 'held', now=1)
    slots.queue_revive(8, 'b', 'held', now=2)
    slots.queue_revive(9, 'c', 'held', now=3)
    ran, out = [], []

    def fake(n, text, out=print, **k):
        ran.append(n)
        out('refused: worktree is gone')
        return 1
    prs = {7: {'state': 'MERGED'}, 8: {'state': 'OPEN'}, 9: {'state': 'OPEN'}}
    assert slots.run_queued(out=out.append, prs=prs, revive_fn=fake) == []
    # oldest first; #7 is not open. Codex on PR #109: a refusal keeps the saved feedback
    assert ran == [8, 9] and sorted(slots.load()['queued']) == ['8', '9']
    assert out[0] == 'revive queue: #7 is not an open board PR: dropped'
    assert out[1].startswith('NEEDS_WORKER #8: the queued revive was refused') and out[1].endswith('it stays queued')


def test_a_newer_feedback_replaces_the_queued_one_and_keeps_its_place():
    slots.queue_revive(7, 'old', now=1)
    slots.queue_revive(8, 'x', now=2)
    slots.queue_revive(7, 'new', now=3)
    q = slots.load()['queued']
    assert q['7']['text'] == 'new' and q['7']['at'] == 1


def test_a_dry_queue_run_changes_nothing():
    slots.queue_revive(7, 'a', now=1)
    out = []
    assert slots.run_queued(out=out.append, dry=True, revive_fn=lambda *a, **k: pytest.fail('dry')) == []
    assert out == ['revive queue: would revive #7 ()'] and '7' in slots.load()['queued']


def test_waiting_claudes_start_in_pick_order_not_queue_age(monkeypatch):
    """tangentswarm #101: when capacity frees, the waiting In Progress PRs get their Claudes in
    the shared pick order (fast-track, milestone due date, number), not by queue age."""
    from tangentswarm import board
    slots.queue_revive(30, 'a', now=1)
    slots.queue_revive(20, 'b', now=2)
    slots.queue_revive(10, 'c', now=3)
    slots.queue_revive(99, 'd', now=0)  # not on the board: after the board PRs
    prs = {n: dict(number=n, state='OPEN', labels=[], closes=[]) for n in (10, 20, 30, 99)}
    prs[30].update(due='2026-11-20', milestone='m')
    order = []
    slots.run_queued(out=lambda l: None, prs={k: v for k, v in prs.items() if k != 99} | {99: {'state': 'OPEN'}},
                     revive_fn=lambda n, text, out=print, **k: order.append(n) or 0)
    assert order == [30, 10, 20, 99]
    assert [k for k, _ in slots.wait_order({'5': {'at': 2}, '6': {'at': 1}})] == ['6', '5']


def test_waiting_counts_queued_and_unstarted():
    slots.queue_revive(7, 'x')
    slots.unstarted_add(8, branch='b8')
    assert slots.waiting() == {7, 8}
    assert slots.waiting(st={'queued': {'3': {}}, 'unstarted': {}}) == {3}


def test_a_refused_queued_revive_stays_until_delivered_then_is_flagged(monkeypatch):
    """Codex on PR #109: a refusal (a busy resume lock, a shell that is not idle) never drops
    the saved feedback; every pass retries it. After QUEUE_REFUSALS refusals in a row it
    no longer counts as waiting, so swarm-tick and the sanity check flag the card. Then
    (tangentswarm #498) it is retried every QUEUE_RETRY seconds, not on every pass."""
    slots.queue_revive(7, 'Coordinator: #7 merge main', branch='b7', relay='/r/relay-7.md')
    rcs = [1] * slots.QUEUE_REFUSALS + [0]

    def fake(n, text, out=print, **k):
        rc = rcs.pop(0)
        out('refused: another resume of this window is running' if rc else 'sent')
        return rc
    for i in range(slots.QUEUE_REFUSALS):
        assert 7 in slots.waiting()
        assert slots.run_queued(out=lambda l: None, revive_fn=fake, now=1000 + i) == []
        assert slots.load()['queued']['7']['text'] == 'Coordinator: #7 merge main'
    assert 7 not in slots.waiting() and slots.load()['queued']['7']['refused'] == slots.QUEUE_REFUSALS
    last = 1000 + slots.QUEUE_REFUSALS - 1
    assert slots.run_queued(out=lambda l: None, revive_fn=fake, now=last + slots.QUEUE_RETRY) == [7]
    assert slots.load()['queued'] == {}


def test_a_revive_that_keeps_failing_is_not_retried_on_every_pass(monkeypatch):
    """tangentswarm #498 (platform #120: 81 refusals in two hours, one per cascade pass). After
    QUEUE_REFUSALS refusals in a row the revive runs once per QUEUE_RETRY seconds, with no
    line on the passes between. The feedback stays queued, and the PRs behind it still run."""
    monkeypatch.setattr(slots, 'QUEUE_RETRY', 600)
    slots.queue_revive(120, 'rebuild', now=1)
    slots.queue_revive(121, 'other', now=2)
    ran, out = [], []

    def fake(n, text, out=print, **k):
        ran.append(n)
        out(f'failed: #{n}: Claude exited back to the shell in pane %669 before it was ready')
        return 1 if n == 120 else 0
    for i in range(slots.QUEUE_REFUSALS):
        slots.run_queued(out=out.append, revive_fn=fake, now=5000 + i)
    t = 5000 + slots.QUEUE_REFUSALS - 1  # the last refusal
    assert ran.count(120) == slots.QUEUE_REFUSALS and ran.count(121) == 1
    del ran[:], out[:]
    slots.queue_revive(122, 'behind', now=3)
    for now in (t + 1, t + 300, t + 599):
        assert slots.run_queued(out=out.append, revive_fn=fake, now=now) == ([122] if now == t + 1 else [])
    assert ran == [122] and not [l for l in out if '#120' in l]  # no try, no NEEDS_WORKER line
    assert slots.load()['queued']['120']['text'] == 'rebuild'
    assert slots.backing_off(slots.load()['queued']['120'], now=t + 1) == 599
    dry = []
    slots.run_queued(out=dry.append, dry=True, revive_fn=fake, now=t + 1)
    assert dry == [f'revive queue: #120 was refused {slots.QUEUE_REFUSALS} times; the next try is in 599s']
    # QUEUE_RETRY later: one more try, and then the wait starts again from that refusal
    slots.run_queued(out=out.append, revive_fn=fake, now=t + 600)
    assert ran == [122, 120] and out[-1].startswith('NEEDS_WORKER #120')
    slots.run_queued(out=out.append, revive_fn=fake, now=t + 601)
    assert ran == [122, 120]


def test_a_new_feedback_or_a_closed_pr_ends_the_wait_of_a_refused_revive(monkeypatch):
    """tangentswarm #498: a new feedback for the PR is tried on the next pass (a new record),
    and a PR that is not open any more is dropped while it waits. Class 1: a feedback that
    came in while the revive ran is not counted as refused."""
    monkeypatch.setattr(slots, 'QUEUE_RETRY', 600)  # the times below are inside this wait
    slots.queue_revive(7, 'old', now=1)
    refuse = lambda n, text, out=print, **k: out('refused: x') or 1
    for i in range(slots.QUEUE_REFUSALS):
        slots.run_queued(out=lambda l: None, revive_fn=refuse, now=100 + i)
    soon = 100 + slots.QUEUE_REFUSALS  # one second after the last refusal
    assert slots.backing_off(slots.load()['queued']['7'], now=soon) > 0
    slots.queue_revive(7, 'new', now=soon)
    assert 'refused' not in slots.load()['queued']['7'] and 7 in slots.waiting()
    got = []
    assert slots.run_queued(out=lambda l: None, now=soon,
                            revive_fn=lambda n, text, out=print, **k: got.append(text) or 0) == [7]
    assert got == ['new']

    slots.queue_revive(8, 'a', now=1)

    def replaced(n, text, out=print, **k):
        slots.queue_revive(8, 'b')  # a newer feedback while the revive of 'a' ran
        out('refused: x')
        return 1
    slots.run_queued(out=lambda l: None, revive_fn=replaced, now=300)
    assert slots.load()['queued']['8'].get('refused') is None and slots.load()['queued']['8']['text'] == 'b'

    with slots.update() as st:
        st['queued']['8'].update(refused=slots.QUEUE_REFUSALS, refused_at=400)
    out = []
    slots.run_queued(out=out.append, prs={8: {'state': 'MERGED'}}, revive_fn=refuse, now=401)
    assert out == ['revive queue: #8 is not an open board PR: dropped'] and slots.load()['queued'] == {}


def test_a_queued_revive_with_no_worktree_becomes_a_worker_start_with_its_relay(monkeypatch):
    """Codex on PR #109: "worktree is gone" at the queue drain moves the feedback to a worker
    start (its relay as the brief) on the PR's branch; with no branch known, GitHub is read;
    with none at all, it stays queued (never a start on an empty branch)."""
    from tangentswarm import flow
    gone = lambda n, text, out=print, **k: out(f'refused: #{n}: worktree /x is gone') or 1
    slots.queue_revive(7, 't7', branch='b7', relay='/r/relay-7.md', now=1)
    slots.queue_revive(8, 't8', relay='/r/relay-8.md', now=2)  # branch from GitHub
    slots.queue_revive(9, 't9', relay='/r/relay-9.md', now=3)  # no branch anywhere
    monkeypatch.setattr(flow, 'head_branch', lambda n: {8: 'b8'}.get(n, ''))
    slots.run_queued(out=lambda l: None, revive_fn=gone)
    st = slots.load()
    assert {k: (r['branch'], r['brief']) for k, r in st['unstarted'].items()} == \
        {'7': ('b7', '/r/relay-7.md'), '8': ('b8', '/r/relay-8.md')}
    assert list(st['queued']) == ['9'] and st['queued']['9']['refused'] == 1


def test_start_later_needs_a_branch():
    slots.queue_revive(7, 't')
    assert slots.start_later(7, '', '/r/x.md') is False and '7' in slots.load()['queued']
    assert slots.start_later(7, 'b7', '/r/x.md') is True
    assert '7' not in slots.load()['queued'] and slots.load()['unstarted']['7']['branch'] == 'b7'


def test_the_host_reads_the_pr_branch_through_rest_and_a_rate_limit_is_not_no_pr():
    """tangentswarm #259: platform #759 was refused as "gh has no PR" while GraphQL was rate-limited."""
    from tangentswarm import ghretry, gqlmeter

    class H:
        def __init__(self, *answers):
            self.answers, self.calls = list(answers), []

        def run(self, *argv, cwd=None, check=True):
            self.calls.append(list(argv))
            a = self.answers.pop(0)
            if isinstance(a, Exception):
                raise a
            return subprocess.CompletedProcess(argv, 0, a, '')

    slept = []
    limit = RuntimeError('gh api ...: gh: API rate limit exceeded for user ID 2150613.')
    h = slots.rest_pr_branch(H(limit, 'b759\n'), sleep=slept.append)
    assert h.pr_branch('759') == 'b759' and slept == [ghretry.BACKOFF[0]]
    assert h.calls[0][:3] == ['gh', 'api', 'repos/tangentcode/platform/pulls/759']
    h = slots.rest_pr_branch(H(*[limit] * (len(ghretry.BACKOFF) + 1)), sleep=slept.append)
    with pytest.raises(gqlmeter.RateLimited):
        h.pr_branch('759')
    h = slots.rest_pr_branch(H(RuntimeError('gh: Not Found (HTTP 404)')), sleep=slept.append)
    assert h.pr_branch('759') is None


# -- tangentswarm #364: swarm-revive for every board repo ------------------------------------

def test_revive_target_reads_a_platform_number_or_any_board_repo():
    assert slots.revive_target('480') == slots.revive_target('#480') == (slots.REPO, 480)
    repos = board.all_repos()
    for repo in repos:
        name = repo.split('/')[-1]
        assert slots.revive_target(f'{name}#12', repos) == (repo, 12)
        assert slots.revive_target(f'{repo.upper()}#12', repos) == (repo, 12)
    for bad in ('nope#3', 'abc', '', 'a/b/c#3'):
        with pytest.raises(ValueError):
            slots.revive_target(bad, repos)
    shared = ('one/shared', 'two/shared')  # class 4: a bare name two owners share is refused
    with pytest.raises(ValueError, match='more than one board repo'):
        slots.revive_target('shared#3', shared)
    assert slots.revive_target('two/shared#3', shared) == ('two/shared', 3)


def test_revive_main_sends_a_board_repo_pr_to_revive_p6(monkeypatch):
    calls = []
    monkeypatch.setattr(slots, 'revive', lambda n, text, **kw: calls.append(('platform', n, text)) or 0)
    monkeypatch.setattr(slots, 'revive_p6', lambda repo, n, text, **kw: calls.append((repo, n, text)) or 0)
    flow = board.flow_repos()
    assert flow, 'the test needs a board that runs the swarm flow'
    assert slots.revive_main(['173', 'fix', 'it']) == 0
    for repo in flow:
        assert slots.revive_main([f"{repo.split('/')[-1]}#173", 'fix']) == 0
    assert calls == [('platform', 173, 'fix it')] + [(repo, 173, 'fix') for repo in flow]
    assert slots.revive_main(['nope#1', 'x']) == 1 and len(calls) == 1 + len(flow)


@pytest.fixture
def p6(tmp_path, monkeypatch, swarm_made_trees):
    """A Project 6 worktree layout: WORKTREE_PARENT, the live Claudes running() sees, and the
    sends. Each repo of board.flow_repos is a Project 6 repo."""
    ver = tmp_path / 'ver'
    monkeypatch.setattr(slots, 'WORKTREE_PARENT', ver)
    live, told = [], []
    monkeypatch.setattr(slots, 'running', lambda *a, **k: list(live))
    return types_ns(ver=ver, live=live, told=told, tell=lambda pane, text: told.append((pane, text)))


def types_ns(**kw):
    import types
    return types.SimpleNamespace(**kw)


def closed_rec(wt, n=173, branch='fix', pane='%524', session='1d6c3a21'):
    """The slots.json record agent_report.close writes for a worker it closed after its report."""
    rec = dict(session=session, pane=pane, worktree=str(wt), branch=branch, head='h1',
               window=f'swarm-{n}-{branch}', parked_at='2026-12-07 18:00 ET', reason='done')
    slots.save({'parked': {str(n): rec}, 'rework': {}})
    return rec


def test_revive_p6_sends_to_the_live_claude_of_each_flow_repo(p6):
    for repo in board.flow_repos():
        p6.live[:] = [dict(cwd=str(p6.ver / f"{repo.split('/')[-1]}.fix"), branch='fix', pane='%7')]
        out = []
        rc = slots.revive_p6(repo, 12, 'fix\nthe P1', out=out.append, branch_of=lambda r, n: 'fix', tell=p6.tell)
        assert rc == 0 and f'{repo}#12' in out[-1]
    assert p6.told == [('%7', 'fix the P1')] * len(board.flow_repos())


def test_revive_p6_resumes_a_worker_closed_after_its_report(p6):
    """The #364 case: agent_report.close kept the session only in slots.json, so the relay
    found no live Claude and no parked session. revive_p6 wakes it and sends the line."""
    from tangentswarm import parking
    repo = 'tangentcode/tangentswarm'
    wt = p6.ver / 'tangentswarm.fix'
    rec = closed_rec(wt)
    woke = []

    def wake(pane):
        row = parking.find_of_pr(repo=repo, branch='fix')
        assert row and (row['session'], row['pane'], row['cwd'], row['pr']) == ('1d6c3a21', '%524', str(wt), '173')
        woke.append(pane)
        p6.live.append(dict(cwd=str(wt), branch='fix', pane=pane))
        return True, f'{pane}: resumed session 1d6c3a21'
    out = []
    rc = slots.revive_p6(repo, 173, 'Codex P1', out=out.append, branch_of=lambda r, n: 'fix', tell=p6.tell, wake=wake)
    assert rc == 0 and woke == ['%524'] and p6.told == [('%524', 'Codex P1')]
    assert '173' not in slots.load()['parked']  # the parking log has it now
    assert rec  # the record that was read is the one that went


def test_revive_p6_keeps_the_closed_record_when_the_wake_fails(p6):
    """Class 3: a failed resume records no success and keeps what the next try needs."""
    repo = 'tangentcode/methodology'
    rec = closed_rec(p6.ver / 'methodology.fix', n=12)
    out = []
    rc = slots.revive_p6(repo, 12, 'x', out=out.append, branch_of=lambda r, n: 'fix', tell=p6.tell,
                         wake=lambda pane: (False, f'{pane}: resume failed: no prompt'))
    assert rc == 1 and out[-1].startswith(f'refused: {repo}#12') and p6.told == []
    assert slots.load()['parked']['12'] == rec


def test_revive_p6_never_takes_another_repos_record_with_the_same_number(p6):
    """Class 4: slots.json keys a closed worker by the bare number. Platform #173, or a
    tangentswarm worker on another branch, is not tangentswarm#173's worker."""
    from tangentswarm import parking
    for wt, branch in ((p6.ver / 'platform.fix', 'fix'), (p6.ver / 'methodology.fix', 'fix'),
                       (p6.ver / 'tangentswarm.other', 'other')):
        rec = closed_rec(wt, branch=branch)
        out = []
        rc = slots.revive_p6('tangentcode/tangentswarm', 173, 'x', out=out.append, branch_of=lambda r, n: 'fix',
                             tell=p6.tell, wake=lambda pane: pytest.fail('woke another repo'))
        assert rc == 1 and 'no live Claude' in out[-1]
        assert slots.load()['parked']['173'] == rec and not parking.RECORD.exists()


def test_revive_p6_a_claude_back_before_the_lock_wins_over_the_old_record(p6, monkeypatch):
    """Class 1: the worker came back between the first read and the pane lock. No park row is
    written for a running Claude, and the line goes to it."""
    from tangentswarm import parking
    wt = p6.ver / 'tangentswarm.fix'
    closed_rec(wt)
    calls = []

    def running(*a, **k):
        calls.append(1)
        return [] if len(calls) == 1 else [dict(cwd=str(wt), branch='fix', pane='%524')]
    monkeypatch.setattr(slots, 'running', running)
    rc = slots.revive_p6('tangentcode/tangentswarm', 173, 'x', out=lambda s: None, branch_of=lambda r, n: 'fix',
                         tell=p6.tell, wake=lambda pane: pytest.fail('woke a running Claude'))
    assert rc == 0 and p6.told == [('%524', 'x')]
    assert not parking.RECORD.exists() and '173' in slots.load()['parked']


def test_revive_p6_twice_resumes_once(p6):
    """Class 5: a duplicate revive finds the Claude the first one resumed."""
    wt = p6.ver / 'tangentswarm.fix'
    closed_rec(wt)
    woke = []

    def wake(pane):
        woke.append(pane)
        p6.live.append(dict(cwd=str(wt), branch='fix', pane=pane))
        return True, 'resumed'
    for _ in range(2):
        assert slots.revive_p6('tangentcode/tangentswarm', 173, 'x', out=lambda s: None,
                               branch_of=lambda r, n: 'fix', tell=p6.tell, wake=wake) == 0
    assert woke == ['%524'] and p6.told == [('%524', 'x')] * 2


def test_revive_p6_dry_run_changes_nothing_and_bad_input_is_refused(p6):
    from tangentswarm import parking
    rec = closed_rec(p6.ver / 'minbot.fix', n=7)
    out = []
    kw = dict(out=out.append, tell=p6.tell, wake=lambda pane: pytest.fail('woke on a dry run'))
    assert slots.revive_p6('tangentcode/minbot', 7, 'x', dry=True, branch_of=lambda r, n: 'fix', **kw) == 0
    assert 'would resume the parked session 1d6c3a21' in out[-1]
    assert slots.load()['parked']['7'] == rec and not parking.RECORD.exists() and p6.told == []
    assert slots.revive_p6('tangentcode/minbot', 7, 'x', branch_of=lambda r, n: None, **kw) == 1
    assert out[-1] == 'refused: tangentcode/minbot#7: GitHub has no such PR'

    def boom(r, n):
        raise RuntimeError('API rate limit exceeded')
    assert slots.revive_p6('tangentcode/minbot', 7, 'x', branch_of=boom, **kw) == 1
    assert 'head branch was not read' in out[-1]
    assert slots.revive_p6('tangentcode/minbot', 7, '  ', branch_of=lambda r, n: 'fix', **kw) == 1
    assert slots.load()['parked']['7'] == rec and p6.told == []


def test_folder_slug_covers_every_board_repo():
    """Codex on #385: the folder prefixes named only platform, tangentswarm and methodology."""
    from tangentswarm import stophook
    for repo in board.all_repos():
        assert stophook.folder_slug(f"/h/ver/{repo.split('/')[-1]}.fix") == 'fix'
    assert stophook.folder_slug('/h/ver/notaboardrepo.fix') is None


def test_revive_p6_finds_a_closed_worker_on_a_vn_copy_in_every_flow_repo(p6):
    """Codex on #385: a closed minbot worker recorded on fix-v38 in minbot.fix was copied into
    the parking log, then not found by tell_p6 (find_of_pr), so nothing was sent. Neighbors
    through the same folder_slug: p6_worker (the live Claude after the wake) and find_of_pr."""
    for i, repo in enumerate(board.flow_repos()):
        wt = p6.ver / f"{repo.split('/')[-1]}.fix"
        p6.live.clear()
        closed_rec(wt, n=7 + i, branch='fix-v38', pane=f'%{i}')
        woke = []

        def wake(pane, wt=wt):
            woke.append(pane)
            p6.live.append(dict(cwd=str(wt), branch='fix-v38', pane=pane))  # p6_worker: by folder
            return True, 'resumed'
        out = []
        rc = slots.revive_p6(repo, 7 + i, 'x', out=out.append, branch_of=lambda r, n: 'fix', tell=p6.tell, wake=wake)
        assert rc == 0 and woke == [f'%{i}'], (repo, out)
    assert p6.told == [(f'%{i}', 'x') for i in range(len(board.flow_repos()))]
