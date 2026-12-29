"""Park a worker session, and resume it before work reaches it (tangentswarm #219; methodology
workflow.md "Park a worker session"). Fake tmux, /proc and board only: no network, no real pane."""
import contextlib
import json

import pytest

from tangentswarm import board, mergecleanup, parking, sanity, slots, spool
from tangentswarm import webhook as W

# tangentswarm #538: the worker trees here are bare paths and scratch repos (conftest)
pytestmark = pytest.mark.usefixtures('swarm_made_trees')

SID = '7bd79ab1-f436-4339-aabc-e54143da8653'
SID2 = 'd6f26f77-3cef-449b-82fe-df09485e7de4'
TS = 'tangentcode/tangentswarm'


def worktree(tmp_path, name='tangentswarm.fix-x', sid=SID):
    """A worktree dir and the Claude transcript of sid for it (so it can be resumed)."""
    wt = tmp_path / 'ver' / name
    wt.mkdir(parents=True, exist_ok=True)
    t = parking.transcript(str(wt), sid)
    t.parent.mkdir(parents=True, exist_ok=True)
    t.write_text('{}\n')
    return str(wt)


def park_row(wt, pane='%55', sid=SID, branch='fix-x', repo=TS, pr='73', at=None, window='swarm-73-fix-x'):
    return parking.append('park', session=sid, pane=pane, window=window, cwd=wt, branch=branch, repo=repo,
                          pr=pr, **({'at': at} if at else {}))


# -- the record --------------------------------------------------------------------------------

def test_the_record_is_append_only_and_the_last_row_of_a_worktree_tells_its_state(tmp_path):
    wt = worktree(tmp_path)
    park_row(wt, at='2026-12-06 01:00:00 UTC')
    assert parking.find(pane='%55')['session'] == SID
    assert parking.find(repo=TS, branch='fix-x')['cwd'] == wt
    assert parking.find(repo=TS, branch='other') is None
    parking.mark_live(wt, 'resumed', )
    assert parking.find(pane='%55') is None
    park_row(wt, sid=SID2)
    assert parking.find(cwd=wt)['session'] == SID2
    parking.drop(wt)
    assert parking.active() == {}
    rows = parking.read_rows()
    assert [r['event'] for r in rows] == ['park', 'live', 'park', 'drop']  # nothing rewritten
    assert parking.RECORD.read_text().splitlines()[0].split('\t') == list(parking.FIELDS)


def test_a_cell_never_breaks_the_tab_separated_row(tmp_path):
    parking.append('park', session=SID, pane='%1', cwd='/w', note='a\tb\nc')
    assert parking.read_rows()[0]['note'] == 'a b c'
    with pytest.raises(ValueError):
        parking.append('gone', cwd='/w')


def test_the_first_record_from_2026_12_05_is_read_as_park_rows(tmp_path, monkeypatch):
    monkeypatch.setattr(slots, 'WORKTREE_PARENT', tmp_path / 'ver')
    wt = worktree(tmp_path, 'tangentswarm.let-swarm-use-cursor')
    parking.LEGACY.write_text(
        'parked_at\tsession_id\tpane\twindow\tcwd\tbranch\tpr\trss_kb\tresume_cmd\n'
        f'2026-12-06 02:03:01 UTC\t{SID}\t%361\tswarm-195-x\t{wt}\tlet-swarm-use-cursor\tPR #195\t283312\t'
        f'claude --resume {SID}\n')
    rec = parking.find(pane='%361')
    assert rec and rec['pr'] == '195' and rec['repo'] == TS and rec['branch'] == 'let-swarm-use-cursor'
    parking.mark_live(wt, 'resumed')  # a later row of ours ends it
    assert parking.find(pane='%361') is None


def test_parked_branches_counts_only_sessions_that_can_be_resumed(tmp_path):
    wt = worktree(tmp_path)
    gone = str(tmp_path / 'ver' / 'tangentswarm.gone')                  # worktree removed
    no_t = str(tmp_path / 'ver' / 'tangentswarm.no-transcript')
    (tmp_path / 'ver' / 'tangentswarm.no-transcript').mkdir()
    park_row(wt)
    park_row(gone, pane='%2', branch='gone')
    park_row(no_t, pane='%3', branch='no-transcript', sid=SID2)
    pl = worktree(tmp_path, 'platform.b9', sid=SID2)                    # a platform park of slots.json
    st = {'parked': {'9': dict(session=SID2, worktree=pl, branch='b9')}}
    info = {wt: ('tangentcode/tangentswarm', 'fix-x'), pl: ('tangentcode/platform', 'b9')}
    got = parking.parked_branches(slots_state=st, info=lambda cwd: info.get(cwd, (None, None)))
    assert got == {('tangentswarm', 'fix-x'), ('platform', 'b9')}


def test_an_intent_to_wake_wins_over_an_older_park():
    assert parking.intent(TS, 73) is None
    parking.intend(TS, 73, 'park')
    assert parking.intent(TS, '#73') == 'park'
    parking.intend(TS, 73, 'wake')
    assert parking.intent(TS, 73) == 'wake' and parking.intent('tangentcode/methodology', 73) is None


# -- park ---------------------------------------------------------------------------------------

BLANK = 'blank'


class FakeOps:
    """tmux, /proc and tell_agent of one pane. screen: what capture-pane shows (BLANK: an empty
    input box). Each tmux call is kept."""

    def __init__(self, pane='%55', pid=4100, cwd='/w', top=False, screen=BLANK, procs=None, exits=True,
                 dead_after=False, sid=SID, agent='claude', cursor=None, prompt='memnar@tcode:~/ver/x$ ',
                 echo=True, left=0, recorded=None):
        self.pane, self.pid, self.cwd, self.top = pane, pid, cwd, top
        self.screen, self.exits, self.dead_after, self.sid = screen, exits, dead_after, sid
        self.table = procs if procs is not None else {pid: dict(ppid=1, comm='claude', cmd='claude', ticks=0)}
        self._agent, self.cursor = agent, cursor
        self.calls, self.told, self.slept, self.t = [], [], [], 0.0
        self.gone = False
        self.prompt, self.buf, self.ran, self.echo = prompt, '', [], echo   # the bash input line
        self.left = left                                   # the cursor is this many columns left of the end
        self.recorded = prompt if recorded is None else recorded            # the pane's @swarm_prompt

    def tmux(self, *args):
        self.calls.append(args)
        if args[0] == 'respawn-pane':
            self.dead_after = False
        if args[0] == 'send-keys':
            keys = tuple(a for a in args[3:] if a != '--')
            if keys[:1] == ('-l',) and self.echo:
                self.buf += keys[1]
            elif keys == ('Enter',):
                self.ran.append(self.buf)
                self.buf = ''
            elif keys == ('C-u',):
                self.buf = ''
            elif keys[:1] == ('-N',) and keys[2] == 'BSpace':
                self.buf = self.buf[:len(self.buf) - int(keys[1])]
        return ''

    def show(self, pane, fmt):
        return {'#{window_name}': 'swarm-73-fix-x', '#{pane_pid}': str(self.pid if self.top else 9),
                '#{pane_dead}': '1' if (self.gone and self.dead_after) else '0',
                '#{pane_current_command}': 'bash' if self.gone else 'claude', '#{cursor_y}': '0'}[fmt]

    def agent(self, pane):
        return (None, None) if self.gone else (self._agent, self.pid if self._agent else None)

    def raw(self, pane):
        return self.screen

    def blank(self, raw):
        return raw == BLANK or 'trust' in raw

    def blocking(self, raw):
        return 'trust the files' in raw

    def plain(self, raw):
        return raw

    def history(self, pane):
        self.captured = getattr(self, 'captured', 0) + 1
        return self.hist if hasattr(self, 'hist') else '\x1b[32mscrollback\x1b[0m\n' + self.screen

    def age(self, pid):
        return getattr(self, 'started', 3600.0)

    def footer_tasks(self, raw):
        return '1 shell' if raw.endswith('1 shell') else ''

    def cursor_line(self, pane):
        if self.cursor is not None:
            return self.cursor
        return (self.prompt + self.buf).rstrip(' ')  # capture-pane trims the last blanks

    def procs(self):
        return self.table

    def _run(self, argv):
        """tmux as registry calls it, over the modeled bash line (no real pane)."""
        from tangentswarm import registry

        class R:
            stdout = ''
        r, line = R(), self.prompt + self.buf
        if argv[-1] == registry.SHELL_STATE_FORMAT:
            st = dict(pane_id=self.pane, pane_current_command='bash' if self.gone else 'claude', window_panes='1',
                      history_size='5', pane_height='3', pane_width='300', cursor_y='2',
                      cursor_x=str(len(line) - self.left), pane_current_path=self.cwd)
            r.stdout = '\t'.join(st[k] for k in registry.SHELL_FIELDS) + '\n'
        elif argv[1] == 'display-message':
            r.stdout = self.recorded + '\n'
        elif argv[1] == 'capture-pane':
            a, b = int(argv[argv.index('-S') + 1]), int(argv[argv.index('-E') + 1])
            r.stdout = ('# old output\n' + line.rstrip(' ') + '\n') if a <= 1 and b >= 2 else ''
        else:
            self.tmux(*argv[1:])
        return r

    def idle_shell_problem(self, pane, cwd):
        from tangentswarm import registry
        return registry.shell_problem(pane, cwd, self._run)

    def type_checked(self, pane, line):
        from tangentswarm import registry
        registry.type_launch_line(pane, line, self._run, sleep=lambda s: None, wait=0)

    def alive(self, pid):
        return not self.gone

    def cwd_of(self, pid):
        return self.cwd

    def session_of(self, pid, cwd):
        return self.sid

    def tell(self, pane, text):
        self.told.append((pane, text))
        if text == '/exit' and self.exits:
            self.gone = True

    def sleep(self, s):
        self.slept.append(s)
        self.t += s

    def now(self):
        return self.t


def open_lock(window):
    return contextlib.nullcontext(True)


def test_park_records_first_then_exits_and_prints_the_resume_hint(tmp_path):
    wt = worktree(tmp_path)
    ops = FakeOps(cwd=wt)
    ok, note = parking.park('%55', repo=TS, pr=73, why='its card moved to Auto Review', ops=ops, settle=1,
                            lock=open_lock)
    assert ok, note
    assert ops.told == [('%55', '/exit')]
    rec = parking.find(pane='%55')
    assert rec['session'] == SID and rec['repo'] == TS and rec['pr'] == '73' and rec['cwd'] == wt
    assert rec['window'] == 'swarm-73-fix-x'
    hint = parking.hint_command(SID)
    assert ops.calls[-2:] == [('send-keys', '-t', '%55', '-l', '--', hint), ('send-keys', '-t', '%55', 'Enter')]
    assert ops.ran == [hint] and f'claude --resume {SID}' in hint     # it ran: the hint is output
    assert ops.buf == '' and not parking.TYPED_RE.search(ops.cursor_line('%55'))   # #244: empty input
    assert 'printed' in note
    assert not any(c[0] == 'respawn-pane' for c in ops.calls)
    assert not any(c[0] == 'kill-pane' or c[0] == 'kill-window' for c in ops.calls)


def test_a_claude_that_is_the_pane_process_keeps_its_pane_and_gets_a_bash_back(tmp_path):
    wt = worktree(tmp_path)
    ops = FakeOps(cwd=wt, top=True, dead_after=True)
    ok, _ = parking.park('%55', ops=ops, settle=0, lock=open_lock)
    assert ok
    assert ('set-option', '-p', '-t', '%55', 'remain-on-exit', 'on') in ops.calls
    respawn = [c for c in ops.calls if c[0] == 'respawn-pane']
    assert respawn == [('respawn-pane', '-t', '%55', '-c', wt, 'bash -l')]  # no -k: nothing killed
    assert ops.calls.index(respawn[0]) < ops.calls.index(('send-keys', '-t', '%55', '-l', '--', parking.hint_command(SID)))


@pytest.mark.parametrize('screen, procs, why', [
    ('typed text', None, 'input box is not empty'),
    ('* Working (esc to interrupt)', None, 'esc to interrupt'),
    ('Do you trust the files in this folder?', None, 'blocking screen'),
    (BLANK, {4100: dict(ppid=1, comm='claude', cmd='claude'),
             4200: dict(ppid=4100, comm='bash', cmd='bash -c pytest'),
             4201: dict(ppid=4200, comm='python', cmd='python -m pytest')}, 'child process'),
])
def test_park_never_exits_a_claude_with_input_a_tool_or_a_dialog(tmp_path, screen, procs, why):
    ops = FakeOps(cwd=worktree(tmp_path), screen=screen, procs=procs)
    ok, note = parking.park('%55', ops=ops, settle=0, lock=open_lock)
    assert not ok and why in note
    assert ops.told == [] and parking.active() == {}


def test_mcp_servers_are_not_a_running_tool(tmp_path):
    procs = {4100: dict(ppid=1, comm='claude', cmd='claude'),
             4300: dict(ppid=4100, comm='node', cmd='node /x/swarm-mcp --stdio'),
             4301: dict(ppid=4300, comm='python', cmd='python worker.py')}   # inside the MCP server
    ops = FakeOps(cwd=worktree(tmp_path), procs=procs)
    assert parking.park('%55', ops=ops, settle=0, lock=open_lock)[0]


def test_park_waits_for_idle_and_stops_when_work_comes_back(tmp_path):
    ops = FakeOps(cwd=worktree(tmp_path), screen='* Working (esc to interrupt)')
    ok, note = parking.park('%55', ops=ops, wait=10, settle=0, lock=open_lock)
    assert not ok and 'esc to interrupt' in note and ops.t >= 10      # waited, then gave up
    ops = FakeOps(cwd=worktree(tmp_path))
    ok, note = parking.park('%55', ops=ops, wait=600, settle=0, lock=open_lock, keep=lambda: 'work came back')
    assert not ok and 'work came back' in note and ops.told == []


def test_a_screen_that_changes_while_it_settles_is_not_parked(tmp_path):
    ops = FakeOps(cwd=worktree(tmp_path))
    screens = iter([BLANK, BLANK + ' ', BLANK, BLANK])
    ops.raw = lambda pane: next(screens)
    ops.blank = lambda raw: raw.strip() == BLANK
    ok, note = parking.park('%55', ops=ops, wait=0, settle=5, lock=open_lock)
    assert not ok and 'screen changed' in note and ops.told == []


def test_a_failed_exit_ends_the_parked_state_again(tmp_path):
    ops = FakeOps(cwd=worktree(tmp_path), exits=False)
    ok, note = parking.park('%55', ops=ops, settle=0, lock=open_lock)
    assert not ok and 'still runs' in note
    assert [r['event'] for r in parking.read_rows()] == ['park', 'live'] and parking.active() == {}


def test_park_refuses_while_a_resume_holds_the_window(tmp_path):
    ops = FakeOps(cwd=worktree(tmp_path))
    ok, note = parking.park('%55', ops=ops, settle=0, lock=lambda w: contextlib.nullcontext(False))
    assert not ok and 'resume' in note and ops.told == []


# -- wake ---------------------------------------------------------------------------------------

class FakeSP:
    SLICE, MB, RESUME_MIN_MB = 'swarm-workers.slice', 1024 ** 2, 400

    def __init__(self, ready=True, room=2000):
        self.ready, self.locks, self.room = ready, [], room

    def headroom(self, host):
        return self.room * self.MB

    def flocked(self, name, blocking=True, timeout=None):
        self.locks.append(name)
        return contextlib.nullcontext(True)

    def resume_lock(self, window):
        return 'resume-' + window

    def scoped_command(self, window, resume=True):
        assert resume is False
        return ['XDG_RUNTIME_DIR=/run/user/1', 'systemd-run', '--user', '--slice=swarm-workers.slice', '--scope',
                '--unit=u1', '--', 'claude'], 'u1'

    def launch_line(self, argv):
        return ' '.join(argv)

    def wait_ready(self, host, pane, unit):
        return (True, '') if self.ready else (False, 'no ready prompt')

    def pretrust(self, wt, **kw):  # tangentswarm #549: recorded, so a test can check it came first
        self.__dict__.setdefault('trusted', []).append(str(wt))
        return {'status': 'trusted'}


class FakeHost:
    def __init__(self, ops, problem=None):
        self.ops, self.problem, self.typed = ops, problem, []

    def shell_problem(self, pane, wt):
        return self.problem

    def type_line(self, pane, line):
        self.typed.append((pane, line))
        self.ops.gone = False  # Claude runs again


def parked_ops(tmp_path, cursor=f'memnar@tcode:~/ver/x$ claude --resume {SID}'):
    wt = worktree(tmp_path)
    park_row(wt)
    ops = FakeOps(cwd=wt, cursor=cursor)
    ops.gone = True
    return ops, wt


def test_wake_clears_the_typed_line_and_resumes_the_session_in_the_slice(tmp_path):
    ops, wt = parked_ops(tmp_path)
    sp, host = FakeSP(), None
    host = FakeHost(ops)
    ok, note = parking.wake('%55', ops=ops, sp=sp, host=host)
    assert ok, note
    assert ('send-keys', '-t', '%55', 'C-u') in ops.calls
    assert host.typed == [('%55', 'XDG_RUNTIME_DIR=/run/user/1 systemd-run --user --slice=swarm-workers.slice '
                                  f'--scope --unit=u1 -- claude --resume {SID}')]
    assert sp.locks == ['resume-swarm-73-fix-x']
    assert parking.find(pane='%55') is None and parking.read_rows()[-1]['event'] == 'live'


def test_wake_never_clears_other_text_at_the_prompt(tmp_path):
    for cursor in ('memnar@tcode:~$ claude --resume ' + SID + ' --foo', 'memnar@tcode:~$ rm -rf build',
                   'memnar@tcode:~$ claude --resume ' + SID2):
        ops = FakeOps(cursor=cursor)
        assert parking.clear_typed(ops, '%55', SID) is False and ops.calls == []
    ops = FakeOps(cursor='$ claude --resume ' + SID)
    assert parking.clear_typed(ops, '%55') is True and ops.calls == [('send-keys', '-t', '%55', 'C-u')]


def test_wake_does_nothing_to_a_running_claude_and_refuses_an_unparked_shell(tmp_path):
    ops = FakeOps()
    assert parking.wake('%55', ops=ops, sp=FakeSP(), host=FakeHost(ops)) == (True, '%55: Claude runs')
    ops.gone = True
    ok, note = parking.wake('%55', ops=ops, sp=FakeSP(), host=FakeHost(ops))
    assert not ok and 'no parked record' in note


def test_a_failed_resume_keeps_the_parked_record(tmp_path):
    ops, wt = parked_ops(tmp_path)
    ok, note = parking.wake('%55', ops=ops, sp=FakeSP(ready=False), host=FakeHost(ops))
    assert not ok and 'no ready prompt' in note and parking.find(pane='%55')
    ops, wt = parked_ops(tmp_path)
    ok, note = parking.wake('%55', ops=ops, sp=FakeSP(), host=FakeHost(ops, problem='not empty'))
    assert not ok and 'not an idle shell' in note and parking.find(pane='%55')


class GoneOps(FakeOps):
    """tangentswarm #408: tmux lists these panes; the parked pane %55 is not one of them.
    second: what refuse_second_claude says for the worktree."""

    def __init__(self, *a, panes='%1\n%2\n', second=None, **kw):
        super().__init__(*a, **kw)
        self.panes, self.second = panes, second

    def tmux(self, *args):
        if args[0] == 'list-panes':
            self.calls.append(args)
            return self.panes
        return super().tmux(*args)

    def second_claude(self, cwd):
        return self.second


class NewShellSP(FakeSP):
    class Refused(Exception):
        pass

    def __init__(self, refuse=None, **kw):
        super().__init__(**kw)
        self.refuse, self.shells = refuse, []

    def shell_for(self, host, window, wt, existing=None):
        assert existing is None
        if self.refuse:
            raise self.Refused(self.refuse)
        self.shells.append((window, wt))
        return '%77', False


def gone_ops(tmp_path, **kw):
    wt = worktree(tmp_path)
    park_row(wt)
    ops = GoneOps(cwd=wt, **kw)
    ops.gone = True
    return ops, wt


def test_wake_of_a_gone_pane_resumes_in_a_fresh_window(tmp_path):
    """tangentswarm #408: the parked pane %526 was gone, tmux gave empty fields for it, and the
    wake failed with "bad window_panes ''". Now a new shell window in the worktree gets the
    claude --resume line, and the live record names the new pane."""
    ops, wt = gone_ops(tmp_path)
    sp = NewShellSP()
    host = FakeHost(ops, problem="%55: bad window_panes '' for %55")
    ok, note = parking.wake('%55', ops=ops, sp=sp, host=host)
    assert ok and 'new pane %77' in note, note
    assert sp.shells == [('swarm-73-fix-x', wt)]
    assert host.typed == [('%77', 'XDG_RUNTIME_DIR=/run/user/1 systemd-run --user --slice=swarm-workers.slice '
                                  f'--scope --unit=u1 -- claude --resume {SID}')]
    assert parking.find(pane='%55') is None
    assert parking.read_rows()[-1]['event'] == 'live' and parking.read_rows()[-1]['pane'] == '%77'
    assert not any(c[0] == 'send-keys' and '%55' in c for c in ops.calls)  # nothing typed at the gone pane


def test_wake_of_a_gone_pane_never_starts_a_second_claude_in_the_worktree(tmp_path):
    ops, wt = gone_ops(tmp_path, second='another Claude is live in the worktree')
    sp = NewShellSP()
    host = FakeHost(ops)
    ok, note = parking.wake('%55', ops=ops, sp=sp, host=host)
    assert not ok and 'another Claude' in note and sp.shells == [] and host.typed == []
    assert parking.find(pane='%55')  # still parked: a later wake can try again


def test_wake_of_a_gone_pane_keeps_the_record_when_no_window_can_be_made(tmp_path):
    ops, wt = gone_ops(tmp_path)
    ok, note = parking.wake('%55', ops=ops, sp=NewShellSP(refuse='new shell not ready'), host=FakeHost(ops))
    assert not ok and 'new shell not ready' in note and parking.find(pane='%55')


def test_an_unreadable_pane_list_is_no_proof_the_pane_is_gone(tmp_path):
    """tmux failed to list (empty output): the old check of the pane itself runs, no new window."""
    ops, wt = gone_ops(tmp_path, panes='')
    sp = NewShellSP()
    ok, note = parking.wake('%55', ops=ops, sp=sp, host=FakeHost(ops, problem='not empty'))
    assert not ok and 'not an idle shell' in note and sp.shells == []
    ops, wt = gone_ops(tmp_path, panes='%55\n%2\n')  # the pane is listed: the same
    ok, note = parking.wake('%55', ops=ops, sp=sp, host=FakeHost(ops, problem='not empty'))
    assert not ok and 'not an idle shell' in note and sp.shells == []


def test_wake_if_parked_before_tell_agent(tmp_path):
    ops, _ = parked_ops(tmp_path)
    woke = []

    class Agents:
        @staticmethod
        def pane_agent(target):
            return {'pane_id': '%55', 'agent': None}
    ops.agents = Agents
    assert parking.wake_if_parked('swarm-73-fix-x', ops=ops,
                                  wake_fn=lambda p, ops=None: woke.append(p) or (True, 'resumed')) == 'resumed'
    assert woke == ['%55']
    Agents.pane_agent = staticmethod(lambda target: {'pane_id': '%55', 'agent': 'claude'})
    assert parking.wake_if_parked('%55', ops=ops, wake_fn=lambda *a, **k: 1 / 0) is None  # runs: no wake


# -- the board event (swarm-webhook) and the spool op ----------------------------------------------

P6B = board.for_repo(TS)


def p6_move(frm, to, who='tangentcode-minbot[bot]', b=P6B):
    return {'action': 'edited', 'sender': {'login': who},
            'projects_v2_item': {'content_node_id': 'PR_n', 'project_node_id': b.id},
            'changes': {'field_value': {'field_node_id': b.status_field, 'from': {'id': b.option[frm]},
                                        'to': {'id': b.option[to]}}}}


@pytest.mark.parametrize('to', [board.AUTO_REVIEW, board.NEEDS_INPUT, board.READY, board.HUMAN_REVIEW, board.DONE])
def test_a_project_6_card_that_leaves_in_progress_parks_its_worker_whoever_moved_it(to):
    for who in ('tangentcode-minbot[bot]', W.MICHAL):
        acts = W.classify('projects_v2_item', p6_move(board.IN_PROGRESS, to, who), poke=False)
        assert acts[0].kind == 'park' and acts[0].args['to'] == to
        assert 'skip' not in [a.kind for a in acts]


def test_a_project_6_card_back_in_in_progress_resumes_first_and_other_moves_do_not_park():
    acts = W.classify('projects_v2_item', p6_move(board.AUTO_REVIEW, board.IN_PROGRESS), poke=False)
    assert [a.kind for a in acts] == ['unpark', 'draft']  # tangentswarm #266: In Progress holds drafts
    acts = W.classify('projects_v2_item', p6_move(board.NEEDS_INPUT, board.IN_PROGRESS, W.MICHAL), poke=False)
    assert [a.kind for a in acts] == ['unpark', 'answered']                # resume, then the relay
    acts = W.classify('projects_v2_item', p6_move(board.AUTO_REVIEW, board.READY), poke=False)
    assert 'park' not in [a.kind for a in acts] and 'unpark' not in [a.kind for a in acts]


def test_project_4_keeps_its_own_park_step():
    acts = W.classify('projects_v2_item', p6_move(board.IN_PROGRESS, board.AUTO_REVIEW, b=board.DEFAULT), poke=False)
    # tangentswarm #625: the move into Auto Review gets its MinBot check of an answered head; no park
    assert [a.kind for a in acts] == ['entered_review']


class Ex(W.Executor):
    def __init__(self, kind='PullRequest'):
        self.queued = []
        super().__init__(g={'gql': lambda q, **v: {
            'node': {'__typename': kind, 'number': 73, 'repository': {'nameWithOwner': TS}},
            'repository': {'pullRequest': {'headRefName': 'fix-x'}}}},
            park_queue=lambda op, cwd, **kw: self.queued.append(dict(kw, op=op)))


def test_the_park_action_queues_the_spool_op_and_notes_the_intent():
    ex = Ex()
    ex.run(W.Action('park', 0, args=dict(node='PR_n', board=P6B.number, to=board.AUTO_REVIEW)))
    assert ex.errors == []
    assert ex.queued == [dict(op='park', mode='park', repo=TS, pr=73, branch='fix-x',
                              why='its card moved to Auto Review')]
    assert parking.intent(TS, 73) == 'park'
    ex.run(W.Action('unpark', 0, args=dict(node='PR_n', board=P6B.number)))
    assert ex.queued[-1]['mode'] == 'wake' and parking.intent(TS, 73) == 'wake'
    ex = Ex(kind='Issue')
    ex.run(W.Action('park', 0, args=dict(node='PR_n', board=P6B.number)))
    assert ex.queued == [] and 'park: not a PR of this board' in ex.done


def test_the_spool_runs_the_park_op(monkeypatch):
    seen = []
    monkeypatch.setattr(parking, 'execute', lambda req: seen.append(req) or {'ok': True})
    assert 'park' in spool.OPS
    assert spool.execute({'op': 'park', 'mode': 'park', 'repo': TS, 'pr': 73}) == {'ok': True}
    assert seen[0]['pr'] == 73


def test_execute_parks_the_prs_live_claude_unless_work_came_back(tmp_path):
    parked = []

    def park_fn(pane, **kw):
        parked.append((pane, kw['repo'], kw['pr'], kw['wait']))
        return True, 'parked'
    req = dict(op='park', mode='park', repo=TS, pr=73, branch='fix-x')
    worker = lambda repo, branch: ({'pane': '%55'}, None)  # noqa: E731
    assert parking.execute(req, find_worker=worker, park_fn=park_fn)['parked'] is True
    assert parked == [('%55', TS, 73, parking.PARK_WAIT)]
    parking.intend(TS, 73, 'wake')
    out = parking.execute(req, find_worker=worker, park_fn=park_fn)
    assert 'work came back' in out['note'] and len(parked) == 1
    out = parking.execute(dict(req, pr=74), find_worker=lambda r, b: (None, 'no live Claude'), park_fn=park_fn)
    assert out['ok'] and 'nothing to park' in out['note']


def test_execute_wake_resumes_the_parked_session_of_the_branch(tmp_path):
    park_row(worktree(tmp_path))
    woke = []
    out = parking.execute(dict(op='park', mode='wake', repo=TS, pr=73, branch='fix-x'),
                          wake_fn=lambda pane: woke.append(pane) or (True, 'resumed'))
    assert out == {'ok': True, 'note': 'resumed'} and woke == ['%55']
    out = parking.execute(dict(op='park', mode='wake', repo=TS, pr=74, branch='other'), wake_fn=lambda p: 1 / 0)
    assert out['ok'] and 'nothing parked' in out['note']


# -- the relay paths wake first ---------------------------------------------------------------------

def test_a_project_6_relay_resumes_a_parked_worker_then_sends(tmp_path, monkeypatch):
    park_row(worktree(tmp_path))
    live = []
    monkeypatch.setattr(slots, 'p6_worker', lambda repo, branch, claudes=None, **kw:
                        (live[0], None) if live else (None, f"no live Claude on branch {branch}"))
    told = []

    def wake(pane):
        live.append({'pane': pane, 'cwd': '/w'})
        return True, 'resumed'
    ok, note = slots.tell_p6(TS, 73, 'fix-x', 'Coordinator: fix it', tell=lambda p, t: told.append((p, t)), wake=wake)
    assert ok and told == [('%55', 'Coordinator: fix it')]
    assert parking.intent(TS, 73) == 'wake'  # a park that still waits stops


def test_a_project_6_relay_with_a_failed_resume_says_why(tmp_path, monkeypatch):
    park_row(worktree(tmp_path))
    monkeypatch.setattr(slots, 'p6_worker', lambda repo, branch, claudes=None, **kw: (None, 'no live Claude'))
    ok, note = slots.tell_p6(TS, 73, 'fix-x', 'go', tell=lambda p, t: 1 / 0, wake=lambda p: (False, 'no ready prompt'))
    assert not ok and 'no live Claude' in note and 'no ready prompt' in note


def test_tell_worker_resumes_a_parked_platform_window_first(tmp_path):
    wt = worktree(tmp_path, 'platform.b7')
    park_row(wt, pane='%50', repo='tangentcode/platform', branch='b7', window='mn-7-b7')
    state = {'agent': None}

    class SP:
        def resolve(self, host, key):
            return 'mn-7-b7', wt, 'b7', None

        def live_pane(self, host, w):
            return {'pane': '%50', 'agent': state['agent']}

    class Host:
        told = []

        def tell(self, pane, text):
            self.told.append((pane, text))
    host = Host()

    def wake(pane):
        state['agent'] = 'claude'
        return True, 'resumed'
    assert slots.tell_worker(7, 'go on', sp=SP(), host=host, out=lambda s: None, wake=wake)
    assert host.told == [('%50', 'go on')]


def test_swarm_revive_clears_the_typed_resume_line_and_ends_the_parked_state(tmp_path):
    from test_slots import FakeHost as RHost, FakeSP as RSP
    import subprocess
    w = tmp_path / 'platform.b7'
    subprocess.run(['git', 'init', '-q', '-b', 'b7', str(w)], check=True)
    subprocess.run(['git', '-C', str(w), '-c', 'user.name=t', '-c', 'user.email=t@e', 'commit', '-q',
                    '--allow-empty', '-m', 'x'], check=True)
    park_row(str(w), pane='%50', repo='tangentcode/platform', branch='b7')
    host = RHost()
    host.runs = []
    host.tmux_run = object()
    lines = {'%50': 'me@tcode:~/ver/platform.b7$ claude --resume ' + SID}
    parking_line = parking.logical_cursor_line
    parking.logical_cursor_line = lambda pane, run, reg=None: lines[pane]
    host.run = lambda *argv, check=True: host.runs.append(argv)
    rc = slots.revive(7, 'go', out=lambda s: None, sp=RSP(str(w), live={'pane': '%50', 'agent': None}), host=host,
                      claudes=[])
    parking.logical_cursor_line = parking_line
    assert rc == 0 and host.runs == [('tmux', 'send-keys', '-t', '%50', 'C-u')]
    assert parking.find(cwd=str(w)) is None


# -- the sanity check, the cap and the Done cleanup ---------------------------------------------------

def card(n, branch, repo=TS):
    return dict(board=6, kind='pr', repo=repo, n=n, col=board.IN_PROGRESS, draft=True, branch=branch,
                labels=set(), closes=None)


def test_a_parked_session_is_a_live_worker_and_a_real_orphan_is_still_flagged():
    cards = [card(171, 'parked-one'), card(172, 'orphan')]
    found = sanity.check(cards, [], parked={('tangentcode/tangentswarm', 'parked-one')})
    assert [(f['rule'], f['n']) for f in found] == [('no-live-claude', 172)]
    assert 'no parked session' in found[0]['text']
    assert sanity.check(cards, [], parked=None) == []  # the record was not read: no guess


def test_gather_reads_the_parked_record(tmp_path, monkeypatch):
    monkeypatch.setattr(parking, 'parked_branches', lambda slots_state=None: {('tangentswarm', 'parked-one')})
    monkeypatch.setattr(sanity, 'cards_from_snap', lambda snap: [card(171, 'parked-one'), card(172, 'orphan')])
    monkeypatch.setattr(board, 'BOARDS', board.BOARDS[:1])
    found = sanity.gather({}, {}, 0, claudes=[], units=[])
    assert [(f['rule'], f['n']) for f in found if f['rule'] == 'no-live-claude'] == [('no-live-claude', 172)]


def test_parked_sessions_do_not_count_toward_the_claude_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(slots, 'WORKTREE_PARENT', tmp_path / 'ver')
    park_row(worktree(tmp_path, 'platform.b1'), pane='%1', branch='b1')
    park_row(worktree(tmp_path, 'platform.b2'), pane='%2', branch='b2')
    slots.SESSIONS.mkdir(parents=True, exist_ok=True)
    (slots.SESSIONS / '41.json').write_text(json.dumps(dict(pid=41, cwd=str(tmp_path / 'ver' / 'platform.b3'))))
    (slots.SESSIONS / '42.json').write_text(json.dumps(dict(pid=42, cwd=str(tmp_path / 'ver' / 'platform.b1'))))
    from test_sanity import fake_proc
    monkeypatch.setattr(slots, 'PROC', fake_proc(tmp_path, {41: ('claude', 'claude', tmp_path / 'ver' / 'platform.b3', 0)}))
    assert slots.live_claudes() == 1   # pid 42 exited: parked


def test_the_done_cleanup_drops_the_parked_record(tmp_path):
    wt = worktree(tmp_path)
    park_row(wt)
    mergecleanup._drop_slots(73, wt)
    assert parking.active() == {} and parking.read_rows()[-1]['event'] == 'drop'


# -- the backup pass ---------------------------------------------------------------------------------

class IdleOps(FakeOps):
    def __init__(self, panes, **kw):
        super().__init__(**kw)
        self.panes = panes  # [(session, window, pane, activity)]

    def tmux(self, *args):
        if args[0] == 'list-panes':
            return ''.join(f"{s}\t{w}\t{p}\t0\t1\t{act}\n" for s, w, p, act in self.panes)
        return super().tmux(*args)

    def agent(self, pane):
        return ('claude', 4100)


def test_the_backup_parks_a_claude_idle_for_min_idle_and_keeps_the_rest(tmp_path):
    now = 1_800_000_000
    ops = IdleOps([('agents', 'swarm-73-fix-x', '%55', now - 3600), ('leannyc', 'proof', '%60', now - 3600),
                   ('agents', 'swarm-80-new', '%61', now - 60)], cwd=worktree(tmp_path))
    out, parked = [], []
    done = parking.idle_pass(ops=ops, now=now, out=out.append, sample=0, hz=100, excludes=[],
                             park_fn=lambda pane, **kw: parked.append(pane) or (True, f'{pane} parked'))
    assert done == ['%55'] and parked == ['%55']
    # %60: another tmux session (proofbot's leannyc) is never a candidate
    assert any('%61' in l and 'changed' in l for l in out)
    ops.screen = 'typed text'
    out = []
    assert parking.idle_pass(ops=ops, now=now + 10, out=out.append, sample=0, hz=100, excludes=['swarm-80-*'],
                             park_fn=lambda pane, **kw: 1 / 0) == []
    assert any('%55' in l and 'not empty' in l for l in out) and any('excluded' in l for l in out)


def test_the_backup_keeps_a_claude_that_uses_cpu_and_a_dry_run_parks_nothing(tmp_path):
    now = 1_800_000_000
    ops = IdleOps([('agents', 'swarm-73-fix-x', '%55', now - 3600)], cwd=worktree(tmp_path))
    ticks = iter([0, 500])

    def procs():
        return {4100: dict(ppid=1, comm='claude', cmd='claude', ticks=next(ticks))}
    ops.procs = procs
    out = []
    assert parking.idle_pass(ops=ops, now=now, out=out.append, sample=5, hz=100, excludes=[],
                             park_fn=lambda *a, **k: 1 / 0) == []
    assert any('CPU' in l for l in out)
    ops = IdleOps([('agents', 'swarm-73-fix-x', '%55', now - 3600)], cwd=worktree(tmp_path))
    out = []
    assert parking.idle_pass(ops=ops, now=now, out=out.append, sample=0, hz=100, excludes=[], dry=True,
                             park_fn=lambda *a, **k: 1 / 0) == []
    assert out == ['would park %55 swarm-73-fix-x']


# -- Codex on PR #262 ------------------------------------------------------------------------------

def test_the_typed_line_is_read_whole_when_the_prompt_wraps():
    """An 80-column pane: the prompt and the resume line take two rows. The last row alone is
    not a resume line; the logical line (capture-pane -J) is."""
    from tangentswarm import registry
    prompt = 'memnar@tcode:~/ver/tangentswarm.a-very-long-worktree-name-for-this-test$ '
    line = prompt + parking.resume_line(SID)
    rows = ['old output', line[:80], line[80:]]
    st = dict(pane_id='%55', pane_current_command='bash', window_panes='1', history_size='0',
              pane_height='3', pane_width='80', cursor_y='2', cursor_x=str(len(line) - 80),
              pane_current_path='/w')

    class R:
        stdout = ''

    def run(argv):
        r = R()
        if 'display-message' in argv:
            r.stdout = '\t'.join(st[k] for k in registry.SHELL_FIELDS) + '\n'
        else:
            a, b = int(argv[argv.index('-S') + 1]), int(argv[argv.index('-E') + 1])
            r.stdout = ('old output\n' + line + '\n') if a <= 0 and b >= 2 else ''
        return r
    assert not parking.TYPED_RE.search(rows[-1])               # the physical row alone misses it
    assert parking.logical_cursor_line('%55', run) == line
    ops = FakeOps()
    ops.cursor_line = lambda pane: parking.logical_cursor_line(pane, run)
    assert parking.clear_typed(ops, '%55', SID) and ops.calls == [('send-keys', '-t', '%55', 'C-u')]


def test_a_wake_waits_for_a_park_that_holds_the_pane(tmp_path):
    """A wake that comes while a park closes the Claude never reports success early: it waits
    for the pane lock, and then resumes the session the park recorded."""
    ops, wt = parked_ops(tmp_path)
    ops.gone = False  # Claude still exits
    with parking.hold('%55'):
        import threading
        res = []
        t = threading.Thread(target=lambda: res.append(parking.wake('%55', ops=ops, sp=FakeSP(),
                                                                    host=FakeHost(ops), lock_wait=0)))
        t.start()
        t.join()
    assert res and res[0][0] is False and 'held the pane' in res[0][1]  # no early "Claude runs"
    ops.gone = True                       # the park ended: Claude is gone, the record is there
    ok, note = parking.wake('%55', ops=ops, sp=FakeSP(), host=FakeHost(ops))
    assert ok and 'resumed session' in note


def test_a_park_never_closes_a_claude_while_a_relay_holds_its_pane(tmp_path):
    import threading
    ops = FakeOps(cwd=worktree(tmp_path))
    res = []
    with parking.hold('%55'):
        t = threading.Thread(target=lambda: res.append(parking.park('%55', ops=ops, settle=0, lock=open_lock)))
        t.start()
        t.join()
    assert res[0][0] is False and ops.told == [] and parking.active() == {}
    assert parking.park('%55', ops=ops, settle=0, lock=open_lock)[0]  # free again: parked


def test_the_park_checks_the_intent_again_under_the_pane_lock(tmp_path):
    ops = FakeOps(cwd=worktree(tmp_path))
    calls = iter([None, None, 'work came back (wake)'])
    ok, note = parking.park('%55', ops=ops, settle=0, lock=open_lock, keep=lambda: next(calls))
    assert not ok and 'work came back' in note and ops.told == [] and parking.active() == {}


def test_the_hold_is_reentrant_in_one_thread():
    with parking.hold('%9') as a:
        with parking.hold('%9', timeout=0) as b:
            assert a and b


@pytest.mark.parametrize('load, room, why', [(10, 2000, 'cap 10'), (0, 100, 'MB headroom')])
def test_a_resume_over_the_cap_or_the_slice_memory_stays_parked(tmp_path, monkeypatch, load, room, why):
    monkeypatch.setattr(slots, 'claude_load', lambda spool=None: load)
    monkeypatch.setattr(slots, 'MAX_CLAUDES', 10)
    ops, wt = parked_ops(tmp_path)
    host = FakeHost(ops)
    ok, note = parking.wake('%55', ops=ops, sp=FakeSP(room=room), host=host)
    assert not ok and 'held' in note and why in note
    assert host.typed == [] and ops.calls == [] and parking.find(pane='%55')


def test_the_admission_lets_a_resume_through_under_the_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(slots, 'claude_load', lambda spool=None: 3)
    ops, wt = parked_ops(tmp_path)
    host = FakeHost(ops)
    assert parking.wake('%55', ops=ops, sp=FakeSP(), host=host)[0] and host.typed


def test_tell_target_holds_the_pane_while_it_wakes_and_sends(tmp_path):
    ops, _ = parked_ops(tmp_path)

    class Agents:
        @staticmethod
        def pane_agent(target):
            return {'pane_id': '%55', 'agent': None}
    ops.agents = Agents
    seen, notes = [], []

    def send():
        seen.append(parking._held.panes.get('%55'))
        return 'sent'
    assert parking.tell_target('swarm-73-fix-x', send, ops=ops, note=notes.append,
                               wake_fn=lambda p, ops=None: (True, 'resumed')) == 'sent'
    assert seen == [True] and notes == ['resumed']


def test_a_project_6_relay_waits_for_a_park_that_holds_the_pane(tmp_path, monkeypatch):
    import threading
    monkeypatch.setattr(slots, 'p6_worker', lambda repo, branch, claudes=None, **kw: ({'pane': '%55', 'cwd': '/w'}, None))
    monkeypatch.setattr(parking, 'WAKE_LOCK_WAIT', 0)
    res = []
    with parking.hold('%55'):
        t = threading.Thread(target=lambda: res.append(slots.tell_p6(TS, 73, 'fix-x', 'go', tell=lambda p, x: 1 / 0)))
        t.start()
        t.join()
    assert res[0][0] is False and 'held the pane' in res[0][1]


# -- Codex on PR #262: a held wake is kept and retried -------------------------------------------------

def test_a_board_wake_held_by_capacity_is_kept_not_consumed(tmp_path):
    park_row(worktree(tmp_path))
    out = parking.execute(dict(op='park', mode='wake', repo=TS, pr=73, branch='fix-x'),
                          find_worker=lambda r, b: (None, 'parked'),
                          wake_fn=lambda pane: (False, '%55: held: 10 Claudes run or start (cap 10); kept'))
    assert out['ok'] and 'retried' in out['note']
    assert parking.pending()[f'{TS}#73']['branch'] == 'fix-x'


def test_a_relay_held_by_capacity_keeps_its_text(tmp_path, monkeypatch):
    park_row(worktree(tmp_path))
    monkeypatch.setattr(slots, 'p6_worker', lambda repo, branch, claudes=None, **kw: (None, 'no live Claude'))
    for t in ('first', 'second'):
        ok, note = slots.tell_p6(TS, 73, 'fix-x', t, tell=lambda p, x: 1 / 0,
                                 wake=lambda p: (False, '%55: held: 10 Claudes run (cap 10)'))
        assert ok and 'kept' in note
    assert [t['text'] for t in parking.pending()[f'{TS}#73']['texts']] == ['first', 'second']


def test_retry_held_resumes_then_sends_the_kept_relays_in_order(tmp_path):
    park_row(worktree(tmp_path))
    parking.hold_wake(TS, 73, 'fix-x', text='first')
    parking.hold_wake(TS, 73, 'fix-x', text='second')
    sent, woke = [], []
    done, left = parking.retry_held(wake_fn=lambda p: woke.append(p) or (True, 'resumed'),
                                    tell_fn=lambda r, n, b, t: sent.append(t) or (True, 'sent'), out=lambda s: None)
    assert woke == ['%55'] and sent == ['first', 'second'] and done == [f'{TS}#73'] and left == 0


def test_retry_held_stops_while_capacity_is_still_full_and_keeps_failed_sends(tmp_path):
    park_row(worktree(tmp_path))
    park_row(worktree(tmp_path, 'tangentswarm.other', sid=SID2), pane='%56', branch='other', pr='74')
    parking.hold_wake(TS, 73, 'fix-x', text='a', now=1)
    parking.hold_wake(TS, 74, 'other', text='b', now=2)
    tried = []
    done, left = parking.retry_held(wake_fn=lambda p: tried.append(p) or (False, f'{p}: held: cap'),
                                    tell_fn=lambda *a: 1 / 0, out=lambda s: None)
    assert tried == ['%55'] and done == [] and left == 2            # the oldest first, then stop
    done, left = parking.retry_held(wake_fn=lambda p: (True, 'resumed'),
                                    tell_fn=lambda r, n, b, t: (t == 'b', 'not ready'), out=lambda s: None)
    assert done == [f'{TS}#74'] and [t['text'] for t in parking.pending()[f'{TS}#73']['texts']] == ['a']


def test_retry_held_drops_a_bare_wake_whose_card_left_in_progress_again(tmp_path):
    parking.hold_wake(TS, 73, 'fix-x')
    parking.intend(TS, 73, 'park')
    assert parking.retry_held(wake_fn=lambda p: 1 / 0, tell_fn=lambda *a: 1 / 0, out=lambda s: None) == ([], 0)


def test_swarm_promoted_runs_the_held_wakes_every_retry_interval():
    from tangentswarm import promoted
    calls = []
    d = promoted.Promoter.__new__(promoted.Promoter)
    d.retry_wakes(now=1000, retry=lambda out: calls.append(1), thread=False)
    assert calls == []                                    # nothing held: no pass
    parking.hold_wake(TS, 73, 'fix-x')
    d.retry_wakes(now=1000 + parking.RETRY_EVERY, retry=lambda out: calls.append(1), thread=False)
    d.retry_wakes(now=1001 + parking.RETRY_EVERY, retry=lambda out: calls.append(1), thread=False)
    assert calls == [1]                                   # once per interval


def test_a_relay_kept_while_a_retry_runs_is_not_lost(tmp_path):
    """Codex on PR #262 (P1): the retry acknowledges only the relays it sent, by id."""
    park_row(worktree(tmp_path))
    parking.hold_wake(TS, 73, 'fix-x', text='first')
    sent = []

    def wake_fn(pane):  # another relay is held while this pass resumes the worker
        parking.hold_wake(TS, 73, 'fix-x', text='late')
        return True, 'resumed'
    done, left = parking.retry_held(wake_fn=wake_fn, tell_fn=lambda r, n, b, t: sent.append(t) or (True, 'sent'),
                                    out=lambda s: None)
    assert sent == ['first'] and done == [] and left == 1
    assert [t['text'] for t in parking.pending()[f'{TS}#73']['texts']] == ['late']
    done, left = parking.retry_held(wake_fn=lambda p: (True, 'runs'),
                                    tell_fn=lambda r, n, b, t: sent.append(t) or (True, 'sent'), out=lambda s: None)
    assert sent == ['first', 'late'] and done == [f'{TS}#73'] and left == 0


def test_a_partial_send_keeps_relays_added_meanwhile(tmp_path):
    park_row(worktree(tmp_path))
    parking.hold_wake(TS, 73, 'fix-x', text='a')
    parking.hold_wake(TS, 73, 'fix-x', text='b')

    def tell_fn(r, n, b, t):
        if t == 'a':
            parking.hold_wake(TS, 73, 'fix-x', text='c')  # kept while the pass sends
            return True, 'sent'
        return False, 'not ready'
    parking.retry_held(wake_fn=lambda p: (True, 'resumed'), tell_fn=tell_fn, out=lambda s: None)
    assert [t['text'] for t in parking.pending()[f'{TS}#73']['texts']] == ['b', 'c']


def test_a_bare_wake_is_not_dropped_when_a_relay_was_kept_meanwhile():
    parking.hold_wake(TS, 73, 'fix-x')
    parking.intend(TS, 73, 'park')
    key = f'{TS}#73'
    parking.hold_wake(TS, 73, 'fix-x', text='late')
    assert parking.ack(key, path=None, only_if_empty=True) is False and parking.pending()[key]['texts']


# -- tangentswarm #168: a worker parked on a speculative copy is found by its folder ----------------

def test_find_of_pr_finds_a_session_parked_on_a_vN_copy_by_its_folder(tmp_path):
    wt = worktree(tmp_path)                                   # ~/ver/tangentswarm.fix-x
    park_row(wt, branch='fix-x-v38')                          # the park records the checked-out branch
    assert parking.find(repo=TS, branch='fix-x') is None      # the old exact compare
    assert parking.find_of_pr(repo=TS, branch='fix-x')['cwd'] == wt
    assert parking.find_of_pr(repo='tangentcode/platform', branch='fix-x') is None  # another repo
    assert parking.find_of_pr(repo=TS, branch='fix') is None  # never a suffix strip


def test_a_wake_and_a_relay_reach_a_worker_parked_on_a_vN_copy(tmp_path, monkeypatch):
    park_row(worktree(tmp_path), branch='fix-x-v38')
    woke = []
    out = parking.execute(dict(op='park', mode='wake', repo=TS, pr=73, branch='fix-x'),
                          find_worker=lambda repo, branch: (None, 'none'),
                          wake_fn=lambda pane: woke.append(pane) or (True, 'resumed'))
    assert out == {'ok': True, 'note': 'resumed'} and woke == ['%55']
    live, told = [], []
    monkeypatch.setattr(slots, 'p6_worker', lambda repo, branch, claudes=None, **kw:
                        (live[0], None) if live else (None, f"no live Claude on branch {branch}"))
    ok, note = slots.tell_p6(TS, 73, 'fix-x', 'go', tell=lambda p, t: told.append((p, t)),
                             wake=lambda pane: live.append({'pane': pane, 'cwd': '/w'}) or (True, 'resumed'))
    assert ok and told == [('%55', 'go')]


def test_a_held_wake_resumes_a_worker_parked_on_a_vN_copy(tmp_path):
    park_row(worktree(tmp_path), branch='fix-x-v38')
    parking.hold_wake(TS, 73, 'fix-x', text='go', why='held: cap')
    woke, told = [], []
    parking.retry_held(wake_fn=lambda pane: woke.append(pane) or (True, 'resumed'),
                       tell_fn=lambda repo, n, branch, text: told.append(text) or (True, 'sent'), out=lambda s: None)
    assert woke == ['%55'] and told == ['go']


def test_parked_branches_also_names_the_folder_of_a_vN_copy(tmp_path):
    wt = worktree(tmp_path)
    park_row(wt, branch='fix-x-v38')
    got = parking.parked_branches(slots_state={}, info=lambda cwd: ('tangentcode/tangentswarm', 'fix-x-v38'))
    assert got == {('tangentswarm', 'fix-x-v38'), ('tangentswarm', 'fix-x')}


# -- tangentswarm #244: parking leaves no unsent input ----------------------------------------------

@pytest.mark.parametrize('typed', ['git status', 'echo unintended #', 'rm -rf build # $', 'x$ '])
def test_park_never_types_or_presses_enter_after_unsent_text(tmp_path, typed):
    """Codex on PR #353: unsent text that ends in '#' or '$' is not a prompt. Only the exact
    recorded prompt with the cursor at its end counts as an empty line."""
    ops = FakeOps(cwd=worktree(tmp_path))
    ops.buf = typed
    ok, note = parking.park('%55', ops=ops, settle=0, lock=open_lock)
    assert ok and 'not printed' in note
    assert ops.buf == typed and ops.ran == []                  # untouched, nothing ran
    assert not any(c[0] == 'send-keys' for c in ops.calls)


def test_park_prints_nothing_when_the_cursor_is_not_at_the_end_or_the_prompt_differs(tmp_path):
    wt = worktree(tmp_path)
    for ops in (FakeOps(cwd=wt, left=3), FakeOps(cwd=wt, recorded='other@host:~$ ')):
        ok, note = parking.park('%55', ops=ops, settle=0, lock=open_lock)
        assert ok and 'not an idle shell' in note
        assert ops.ran == [] and not any(c[0] == 'send-keys' for c in ops.calls)


def test_park_takes_back_its_keys_when_the_hint_does_not_read_back(tmp_path):
    """The typed keys never show at the prompt (stale read, a slow pane): no Enter, and only
    the keys it typed are taken back, so the line is not left with a half command."""
    ops = FakeOps(cwd=worktree(tmp_path), echo=False)
    ok, note = parking.park('%55', ops=ops, settle=0, lock=open_lock)
    assert ok and 'not printed' in note and 'NOT pressed' in note
    assert ('send-keys', '-t', '%55', 'Enter') not in ops.calls and ops.ran == []
    assert ops.calls[-1] == ('send-keys', '-t', '%55', '-N', str(len(parking.hint_command(SID))), 'BSpace')


def test_swarm_resume_idle_check_passes_after_a_park(tmp_path):
    """After a park the cursor line is the bare recorded prompt, which registry.shell_problem
    (swarm-resume's idle check) accepts; the old unsent resume line was refused."""
    wt = worktree(tmp_path)
    ops = FakeOps(cwd=wt)
    assert parking.park('%55', ops=ops, settle=0, lock=open_lock)[0]
    assert ops.ran == [parking.hint_command(SID)] and ops.idle_shell_problem('%55', wt) is None
    for typed in (parking.resume_line(SID), 'rm -rf build'):  # the old unsent line, or any other text
        ops.buf = typed
        assert ops.idle_shell_problem('%55', wt) is not None


# -- tangentswarm #373: the times are parsed before the sort ------------------------------------

@pytest.mark.parametrize('order', ['file-order', 'reversed'])
def test_a_newer_row_with_another_zone_wins_over_an_older_utc_row(tmp_path, order):
    """#171 on 2026-12-07: the record mixes '... UTC', 'Z', '+00:00' and '-05:00' times. As text
    the older +00:00 row of pane %476 sorted after the newer -05:00 row of pane %486, so
    swarm-park --wake %486 said "no parked record". Each order of the rows in the file."""
    wt = worktree(tmp_path)
    old = dict(pane='%476', sid=SID, at='2026-12-07T23:00:00+00:00')
    new = dict(pane='%486', sid=SID2, at='2026-12-07T19:30:00-05:00')  # 00:30 UTC on 12-08
    for r in ([old, new] if order == 'file-order' else [new, old]):
        park_row(wt, **r)
    assert parking.find(pane='%486')['session'] == SID2
    assert parking.find(pane='%476') is None
    assert [r['pane'] for r in parking.active().values()] == ['%486']


@pytest.mark.parametrize('a, b', [
    ('2026-12-07 23:59:00 UTC', '2026-12-07T19:00:01-05:00'),
    ('2026-12-07T23:59:00Z', '2026-12-08 00:00:01 UTC'),
    ('2026-12-07T18:59:00-05:00', '2026-12-07T23:59:01Z'),
    ('2026-12-07T23:00:00', '2026-12-07T23:00:01+00:00'),  # no zone: UTC
])
def test_at_key_orders_every_time_format_by_instant(a, b):
    assert parking.at_key({'at': a}) < parking.at_key({'at': b})


def test_at_key_puts_an_empty_or_unreadable_time_first():
    assert parking.at_key({'at': ''}) == parking.at_key({'at': 'junk'}) == parking.at_key({}) == 0.0
    assert parking.at_key({'at': '2026-12-07 01:00:00 UTC'}) > 0.0


def test_find_of_pr_picks_the_newest_row_by_instant(tmp_path):
    """find_of_pr's folder fallback takes the max of rows of two worktrees by parsed time."""
    a = worktree(tmp_path, 'tangentswarm.fix-x')
    b = str(tmp_path / 'ver2' / 'tangentswarm.fix-x')  # the same folder name in another root
    park_row(a, pane='%1', branch='fix-x-v2', at='2026-12-07T23:00:00+00:00')
    park_row(b, pane='%2', sid=SID2, branch='fix-x-v38', at='2026-12-07T19:30:00-05:00')
    got = parking.find_of_pr(repo=TS, branch='fix-x')
    assert got is not None and got['pane'] == '%2'


# -- tangentswarm #367: idle workers are parked within seconds, and their last screen is kept ----------

def test_every_park_saves_the_colored_screen_and_its_record_next_to_the_park_row(tmp_path):
    from tangentswarm import brief
    brief.BRIEF_DIR.mkdir(parents=True, exist_ok=True)
    (brief.BRIEF_DIR / 'swarm-73-fix-x.md').write_text('# tangentswarm PR #73 / tangentswarm issue #367: x\n')
    wt = worktree(tmp_path)
    ops = FakeOps(cwd=wt)
    ok, note = parking.park('%55', repo=TS, pr=73, why='idle', ops=ops, settle=0, lock=open_lock)
    assert ok, note
    rec = parking.find(pane='%55')
    assert rec['ticket'] == '367' and rec['screen'].endswith('.ansi')
    screen = parking.SCREENS / rec['screen'].rsplit('/', 1)[1]
    assert screen.read_text() == '\x1b[32mscrollback\x1b[0m\n' + BLANK      # colors and scrollback kept
    meta = parking.read_meta(screen.with_suffix('.meta'))
    assert meta['session'] == SID and meta['window'] == 'swarm-73-fix-x' and meta['ticket'] == '367'
    assert meta['pr'] == '73' and meta['repo'] == TS and meta['worktree'] == wt and meta['pane'] == '%55'
    assert meta['resume'] == f'claude --resume {SID}'
    assert meta['parked'] == rec['at'].replace(' UTC', '+00:00').replace(' ', 'T')  # ISO, as #368 reads it
    assert screen.name.startswith('swarm-73-fix-x-') and ops.captured == 1


def test_a_second_screen_in_the_same_second_never_overwrites_the_first(tmp_path):
    rec = dict(window='w-1-x', session=SID, pane='%1', cwd='/w')
    a = parking.save_screen('one', rec, at='2026-12-07 23:20:27 UTC')
    b = parking.save_screen('two', rec, at='2026-12-07 23:20:27 UTC')
    assert a != b and open(a).read() == 'one' and open(b).read() == 'two'
    assert parking.read_meta(a[:-len('.ansi')] + '.meta')['parked'] == '2026-12-07T23:20:27+00:00'


def test_a_park_that_cannot_save_the_screen_records_nothing_and_sends_no_exit(tmp_path):
    ops = FakeOps(cwd=worktree(tmp_path))
    ops.hist = ''                                                    # capture-pane failed
    ok, note = parking.park('%55', ops=ops, settle=0, lock=open_lock)
    assert not ok and 'last screen was not saved' in note
    assert ops.told == [] and parking.read_rows() == [] and parking.active() == {}


def test_a_failed_exit_keeps_the_screen_but_not_the_parked_state(tmp_path):
    ops = FakeOps(cwd=worktree(tmp_path), exits=False)
    ok, _ = parking.park('%55', ops=ops, settle=0, lock=open_lock)
    assert not ok and parking.active() == {}
    assert [r['event'] for r in parking.read_rows()] == ['park', 'live']
    assert parking.read_rows()[1]['screen'] == parking.read_rows()[0]['screen'] != ''


def test_an_exit_that_stops_on_the_background_work_menu_parks_nothing_and_stops_nothing(tmp_path):
    """#367 with #366: background work started between the idle check and the /exit, so the
    /exit stopped on Claude's menu. This park sends no menu key (the #366 passes answer the
    menu later, and only with watchers), and the session is recorded live again."""
    ops = FakeOps(cwd=worktree(tmp_path))

    def tell(pane, text):
        ops.told.append((pane, text))
        ops.screen = 'Background work is running\n1. Exit and stop tasks\n2. Move to background\n3. Stay'
    ops.tell = tell
    ok, note = parking.park('%55', ops=ops, settle=0, lock=open_lock)
    assert not ok and 'still runs' in note
    assert not any(c[0] == 'send-keys' for c in ops.calls)          # no '1', no Enter: nothing stopped
    assert parking.active() == {} and parking.read_rows()[-1]['event'] == 'live'
    assert parking.read_rows()[-1]['screen']                         # the screen was saved first


def test_a_claude_with_a_listed_background_task_is_never_parked(tmp_path):
    ops = FakeOps(cwd=worktree(tmp_path), screen=BLANK + '\n1 shell')
    ops.blank = lambda raw: raw.startswith(BLANK)
    ok, note = parking.park('%55', ops=ops, settle=0, lock=open_lock)
    assert not ok and 'background tasks still listed' in note and ops.told == [] and parking.read_rows() == []


def test_the_exit_menu_park_of_366_saves_the_screen_first_too(tmp_path):
    ops = FakeOps(cwd=worktree(tmp_path), screen='Background work is running\n1. Exit and stop tasks\n3. Stay')
    tmux = ops.tmux

    def keys(*args):
        if args[0] == 'send-keys':
            ops.gone = True
        return tmux(*args)
    ops.tmux = keys
    ok, note = parking.park('%55', ops=ops, settle=0, lock=open_lock)
    assert ok, note
    rec = parking.read_rows()[0]
    assert rec['event'] == 'park' and rec['screen'] and ops.captured == 1
    i_key = next(i for i, c in enumerate(ops.calls) if c[0] == 'send-keys')
    assert i_key >= 0 and parking.read_meta(rec['screen'][:-len('.ansi')] + '.meta')['session'] == SID


def fast_ops(tmp_path, monkeypatch, name='tangentswarm.fix-x', activity=0):
    monkeypatch.setattr(slots, 'WORKTREE_PARENT', tmp_path / 'ver')
    return IdleOps([('agents', 'swarm-73-fix-x', '%55', activity)], cwd=worktree(tmp_path, name))


def test_the_fast_pass_parks_an_idle_worker_within_seconds(tmp_path, monkeypatch):
    now = 1_800_000_000
    ops = fast_ops(tmp_path, monkeypatch, activity=now)        # it just went quiet
    parked = []

    def park_fn(pane, **kw):
        parked.append((pane, kw.get('settle'), kw.get('why')))
        return True, f'{pane} parked'
    run = dict(ops=ops, out=lambda s: None, sample=0, hz=100, excludes=[], park_fn=park_fn)
    assert parking.fast_pass(now=now, **run) == []                    # first sight: not quiet yet
    assert parking.fast_pass(now=now + parking.FAST_EVERY, **run) == []
    assert parking.fast_pass(now=now + parking.FAST_IDLE, **run) == ['%55']
    assert parking.FAST_IDLE + parking.FAST_EVERY + parking.FAST_SAMPLE + parking.FAST_SETTLE < 30
    assert parked == [('%55', parking.FAST_SETTLE, f'idle {parking.FAST_IDLE}s at its prompt (fast pass)')]


@pytest.mark.parametrize('change, why', [
    (dict(screen='* Working (esc to interrupt)'), 'esc to interrupt'),
    (dict(table={4100: dict(ppid=1, comm='claude', cmd='claude', ticks=0),
                 4200: dict(ppid=4100, comm='bash', cmd='bash -c pytest', ticks=0)}), 'child process'),
    (dict(screen=BLANK + '\n1 shell'), 'background tasks'),
    (dict(started=20.0), 'started less than'),
])
def test_the_fast_pass_never_parks_a_working_or_starting_worker(tmp_path, monkeypatch, change, why):
    now = 1_800_000_000
    ops = fast_ops(tmp_path, monkeypatch, activity=now - 3600)
    for k, v in change.items():
        setattr(ops, k, v)
    ops.blank = lambda raw: raw.startswith(BLANK)
    out = []
    assert parking.fast_pass(now=now, ops=ops, out=out.append, sample=0, hz=100, excludes=[], verbose=True,
                             park_fn=lambda *a, **k: 1 / 0) == []
    assert any(why in line for line in out), out


def test_the_fast_pass_keeps_a_claude_whose_screen_changes(tmp_path, monkeypatch):
    now = 1_800_000_000
    ops = fast_ops(tmp_path, monkeypatch, activity=now)
    run = dict(ops=ops, out=lambda s: None, sample=0, hz=100, excludes=[], park_fn=lambda *a, **k: 1 / 0)
    for i in range(6):                                                # new output every pass
        ops.screen = BLANK if i % 2 else BLANK + ' '
        ops.blank = lambda raw: raw.strip() == BLANK
        assert parking.fast_pass(now=now + i * parking.FAST_EVERY, **run) == []


def test_the_fast_pass_leaves_claudes_outside_worker_worktrees_to_the_backup(tmp_path, monkeypatch):
    now = 1_800_000_000
    ops = fast_ops(tmp_path, monkeypatch, name='notes', activity=now - 3600)   # ~/ver/notes: not a worker
    assert parking.fast_pass(now=now, ops=ops, out=lambda s: None, sample=0, hz=100, excludes=[],
                             park_fn=lambda *a, **k: 1 / 0) == []
    assert parking.idle_pass(ops=ops, now=now, out=lambda s: None, sample=0, hz=100, excludes=[], dry=True,
                             park_fn=lambda *a, **k: 1 / 0) == []          # the backup still sees it


def test_the_fast_pass_logs_only_parks_unless_verbose(tmp_path, monkeypatch):
    now = 1_800_000_000
    ops = fast_ops(tmp_path, monkeypatch, activity=now)
    out = []
    parking.fast_pass(now=now, ops=ops, out=out.append, sample=0, hz=100, excludes=[], park_fn=lambda *a, **k: 1 / 0)
    assert out == []                                                  # every 5 s: no 'keep' flood


def test_swarm_promoted_runs_the_fast_pass_every_few_seconds_one_at_a_time(monkeypatch):
    from tangentswarm import promoted
    monkeypatch.setattr(parking, 'FAST', True)
    calls = []
    d = promoted.Promoter.__new__(promoted.Promoter)
    d.park_idle_workers(now=1000, run=lambda out: calls.append(1), thread=False)
    d.park_idle_workers(now=1000 + parking.FAST_EVERY / 2, run=lambda out: calls.append(1), thread=False)
    d.park_idle_workers(now=1000 + parking.FAST_EVERY, run=lambda out: calls.append(1), thread=False)
    assert calls == [1, 1]
    monkeypatch.setattr(parking, 'FAST', False)                       # SWARM_PARK_FAST=0 turns it off
    d.park_idle_workers(now=5000, run=lambda out: calls.append(1), thread=False)
    assert calls == [1, 1]


def test_the_other_close_paths_save_the_screen_first_and_refuse_without_it(tmp_path, monkeypatch):
    """exit_idle (needs input, the merge cleanup) and slots._park close workers too: each keeps
    the last screen, and a failed capture sends no /exit (the whole class, #367)."""
    from tangentswarm import agent_report as R

    class Host:
        alive, told = True, []

        def agent(self, pane):
            return 'claude', 4242

        def screen(self, pane):
            return BLANK, True

        def tell(self, pane, text):
            self.told.append(text)
            self.alive = False

        def pid_alive(self, pid):
            return self.alive
    host = Host()
    monkeypatch.setattr(slots, 'parking', lambda: object())
    monkeypatch.setattr(slots, 'make_host', lambda sp: host)
    c = dict(pane='%5', session=SID, cwd='/w', window='swarm-9-x', pr=9)
    assert R.exit_idle(dict(c), print, wait=1, sleep=lambda s: None, history=lambda pane: '') is not None
    assert host.told == [] and not list(parking.SCREENS.glob('*.ansi')) if parking.SCREENS.exists() else True
    assert R.exit_idle(dict(c), print, wait=1, sleep=lambda s: None) is None
    assert host.told == ['/exit']
    meta = parking.read_meta(next(parking.SCREENS.glob('*.meta')))
    assert meta['session'] == SID and meta['window'] == 'swarm-9-x' and meta['pr'] == '9'


def test_the_strict_park_saves_the_screen_and_refuses_without_it(tmp_path, monkeypatch):
    import contextlib
    parked = []

    class SP:
        class Refused(Exception):
            pass
        SESSION = 'agents'

        @staticmethod
        def flocked(name, timeout=0):
            return contextlib.nullcontext(True)

        @staticmethod
        def park_one(h, p, log):
            parked.append(p['pane'])

    class Host:
        def panes(self):
            return [dict(pane='%5', window='mn-12-feat')]

        def screen(self, pane):
            return BLANK, True
    monkeypatch.setattr(slots, 'parking', lambda: SP)
    monkeypatch.setattr(slots, 'make_host', lambda sp: Host())
    monkeypatch.setattr(parking, 'capture_pane', lambda pane: '')
    why = slots._park(dict(pane='%5', session=SID, cwd='/w'), print)
    assert why and 'last screen was not saved' in why and parked == []
    monkeypatch.setattr(parking, 'capture_pane', lambda pane: 'the screen\n')
    assert slots._park(dict(pane='%5', session=SID, cwd='/w'), print) is None and parked == ['%5']
    meta = parking.read_meta(next(parking.SCREENS.glob('*.meta')))
    assert meta['window'] == 'mn-12-feat' and meta['session'] == SID


# -- tangentswarm #568: a held wake with no worker is not read from GitHub every pass ---------------

def test_retry_held_reads_no_pr_while_the_pr_has_no_worker(tmp_path, monkeypatch):
    monkeypatch.setattr(parking, 'IDLE_GATE_EVERY', 1800)  # Codex on PR #575: not the configured knob
    parking.hold_wake(TS, 73, 'fix-x', text='a')
    reads = []
    gate = lambda r, n: reads.append(n) or None
    for t in (1000, 1060, 1120):
        done, left = parking.retry_held(gate=gate, live_fn=lambda r, b: False, now=t, out=lambda s: None)
        assert done == [] and left == 1
    assert reads == [73]                           # once, not once a pass
    parking.retry_held(gate=gate, live_fn=lambda r, b: False, now=1000 + parking.IDLE_GATE_EVERY, out=lambda s: None)
    assert reads == [73, 73]                       # read again after IDLE_GATE_EVERY s


def test_retry_held_still_drops_a_merged_pr_with_no_worker(tmp_path):
    parking.hold_wake(TS, 73, 'fix-x', text='a')
    done, left = parking.retry_held(gate=lambda r, n: 'drop: the PR is merged', live_fn=lambda r, b: False,
                                    now=1000, out=lambda s: None)
    assert left == 0


def test_retry_held_reads_the_pr_right_before_a_send_once_a_worker_is_live(tmp_path, monkeypatch):
    monkeypatch.setattr(parking, 'IDLE_GATE_EVERY', 1800)  # Codex on PR #575: not the configured knob
    parking.hold_wake(TS, 73, 'fix-x', text='a')
    reads, sent = [], []
    live = {'on': False}
    kw = dict(gate=lambda r, n: reads.append(n) or None, live_fn=lambda r, b: live['on'], out=lambda s: None)
    parking.retry_held(now=1000, **kw)
    parking.retry_held(now=1060, **kw)
    assert reads == [73]
    live['on'] = True
    done, left = parking.retry_held(now=1120, tell_fn=lambda r, n, b, t: sent.append(t) or (True, 'sent'), **kw)
    assert reads == [73, 73] and sent == ['a'] and left == 0


def test_has_worker_is_true_for_a_parked_session_without_reading_github(tmp_path, monkeypatch):
    park_row(worktree(tmp_path))
    monkeypatch.setattr(slots, 'p6_worker', lambda *a, **k: 1 / 0)
    assert parking.has_worker(TS, 'fix-x') is True
    monkeypatch.setattr(slots, 'p6_worker', lambda *a, **k: (None, 'no live Claude'))
    assert parking.has_worker(TS, 'other-branch') is False


# -- tangentswarm #718: the park and resume rows name the PR of the worker window ----------------

@pytest.fixture
def events(monkeypatch):
    got = []
    monkeypatch.setattr(parking, '_event', lambda event, **kw: got.append((event, kw)))
    monkeypatch.setattr(board, 'window_code', lambda repo: {TS: 'swarm', 'o/other': 'oth'}.get(repo))
    return got


def test_window_pr_reads_the_pr_only_from_a_window_of_the_repo_and_branch(events):
    assert parking.window_pr('swarm-73-fix-x', TS, 'fix-x') == 73
    assert parking.window_pr('swarm-73-fix-x', TS, 'fix/x') == 73          # '/' in the branch is '-'
    assert parking.window_pr('swarm-73-fix-x', TS, 'fix-y') is None        # another branch
    assert parking.window_pr('oth-73-fix-x', TS, 'fix-x') is None          # class 4: another repo's code
    assert parking.window_pr('swarm-73-fix-x', 'o/none', 'fix-x') is None  # a repo on no board
    assert parking.window_pr('swarm-fix-x', TS, 'fix-x') is None
    assert parking.window_pr('', TS, 'fix-x') is None and parking.window_pr('swarm-73-fix-x', TS, '') is None
    assert parking.event_pr('12', TS, 'fix-x', 'swarm-73-fix-x') == 12      # a given PR wins


def test_window_pr_is_none_when_the_board_config_cannot_be_read(monkeypatch):
    def boom(repo):
        raise RuntimeError('no config')
    monkeypatch.setattr(board, 'window_code', boom)
    assert parking.window_pr('swarm-73-fix-x', TS, 'fix-x') is None


def test_an_idle_park_with_no_pr_logs_the_pr_and_repo_of_its_window(tmp_path, events, monkeypatch):
    """The fast and backup passes park with no repo and no PR: the row names them anyway."""
    wt = worktree(tmp_path)
    monkeypatch.setattr(sanity, 'git_info', lambda root: (TS, 'fix-x'))
    ok, note = parking.park('%55', why='idle 10s at its prompt (fast pass)', ops=FakeOps(cwd=wt), settle=1,
                            lock=open_lock)
    assert ok, note
    assert [(e, kw['pr'], kw['repo']) for e, kw in events] == [('park', 73, TS)]


def test_a_park_whose_window_is_not_its_branch_logs_no_pr(tmp_path, events, monkeypatch):
    wt = worktree(tmp_path)
    monkeypatch.setattr(sanity, 'git_info', lambda root: (TS, 'other-branch'))
    ok, note = parking.park('%55', why='idle', ops=FakeOps(cwd=wt), settle=1, lock=open_lock)
    assert ok, note
    assert [(e, kw['pr']) for e, kw in events] == [('park', None)]


def test_a_failed_park_logs_no_park_row(tmp_path, events):
    """Class 3: a Claude that does not end after /exit is not parked, and no park row says so."""
    wt = worktree(tmp_path)
    ok, _ = parking.park('%55', repo=TS, pr=73, why='x', ops=FakeOps(cwd=wt, exits=False), settle=0, lock=open_lock)
    assert not ok and [e for e, _ in events if e == 'park'] == []


def test_a_wake_of_a_record_with_no_pr_logs_the_pr_of_its_window(tmp_path, events):
    wt = worktree(tmp_path)
    park_row(wt, pr='')
    ops = FakeOps(cwd=wt, cursor=f'memnar@tcode:~/ver/x$ claude --resume {SID}')
    ops.gone = True
    ok, note = parking.wake('%55', ops=ops, sp=FakeSP(), host=FakeHost(ops))
    assert ok, note
    assert [(e, kw['pr'], kw['repo']) for e, kw in events] == [('resume', 73, TS)]
