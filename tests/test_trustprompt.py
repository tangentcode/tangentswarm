"""tangentswarm #585: a swarm worker on Claude's trust prompt is answered by the swarm (Yes,
for a swarm worker tree in ~/ver), and the brief line follows. An answer that fails goes to
the coordinator bot's needs-input hook. The prompt is the one of Claude Code 2.1.346
(tests/fixtures/claude_trust_2_1_346.ansi)."""
import threading
from pathlib import Path

import pytest

from tangentswarm import agents, alerts, launches, p6launch as L, panewatch as PW, slots, stuck
from tangentswarm import swarm_parking as sp, trustprompt as T
from test_p6launch import SLUG, World

FIX = Path(__file__).parent / 'fixtures'
RAW = agents.strip_ansi((FIX / 'claude_trust_2_1_346.ansi').read_text())
OLD = agents.strip_ansi((FIX / 'claude_trust.ansi').read_text())       # 2.1.302: no repository line
READY = agents.strip_ansi((FIX / 'claude_ready.ansi').read_text())
SCRATCH = '/tmp/claude-1002/s/995723153823/scratchpad/trustexp/keys/repo'  # the paths in the fixture
NO_ON = ' ❯ No, exit\n   Yes, I trust this folder and its repository'
YES_ON = '   No, exit\n ❯ Yes, I trust this folder and its repository'
UNIT = 'swarm-minbot-7-x-abc'
CGROUP = f'/user.slice/{sp.SLICE}/{UNIT}.scope'
SHELL = 'memnar@host:~/ver/minbot.wt$ \n'


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    monkeypatch.setattr(T, 'KEY_WAIT', 0)


@pytest.fixture
def ver(tmp_path, monkeypatch):
    """A scratch ~/ver with the plain checkout minbot and its linked worktree minbot.wt."""
    v = tmp_path / 'ver'
    gitdir = v / 'minbot' / '.git' / 'worktrees' / 'minbot.wt'
    gitdir.mkdir(parents=True)
    (v / 'minbot.wt').mkdir()
    (v / 'minbot.wt' / '.git').write_text(f'gitdir: {gitdir}\n')
    monkeypatch.setattr(slots, 'WORKTREE_PARENT', v)
    return v


def prompt(ver, cursor='no', workspace=None, repo=None):
    """The 2.1.346 prompt for ver/minbot.wt, with the cursor on the No or the Yes line."""
    s = RAW.replace(SCRATCH + '.wt', str(workspace or ver / 'minbot.wt'))
    s = s.replace(SCRATCH, str(repo or ver / 'minbot'))
    assert NO_ON in s
    return s if cursor == 'no' else s.replace(NO_ON, YES_ON)


class Pane:
    """A Claude on the trust prompt: Down and Up move the cursor, Enter confirms the line the
    cursor is on (Yes: the ready prompt; No: Claude exits to the shell)."""

    def __init__(self, ver, cursor='no', moves=True, stays=False, **kw):
        self.ver, self.cursor, self.moves, self.stays, self.kw = ver, cursor, moves, stays, kw
        self.keys, self.state = [], 'prompt'
        self.after_key = None  # called after each key: the state can change between two reads

    def screen(self):
        if self.state == 'prompt':
            return prompt(self.ver, self.cursor, **self.kw)
        return READY if self.state == 'ready' else SHELL

    def send(self, key):
        self.keys.append(key)
        if self.state == 'prompt':
            if key in ('Down', 'Up') and self.moves:
                self.cursor = 'yes' if key == 'Down' else 'no'
            elif key == 'Enter' and not self.stays:
                self.state = 'ready' if self.cursor == 'yes' else 'exited'
        if self.after_key:
            self.after_key(key)


def answer(pane, wt, **kw):
    return T.answer(pane.screen, pane.send, lambda s: None, pane='%7', wt=wt, **kw)


# -- the prompt ---------------------------------------------------------------------------------

def test_the_2_1_346_prompt_is_the_trust_prompt_and_its_cursor_starts_on_no():
    assert T.on_prompt(RAW) and T.on_prompt(OLD) and not T.on_prompt(READY)
    opts = T.options(RAW)
    assert opts[T.NO][1] is True and opts[T.YES][1] is False  # a bare Enter is 'No, exit'
    assert agents.blocking_screen(RAW, 'claude')['kind'] == 'trust_prompt'


def test_the_prompt_names_the_folder_and_the_repository():
    assert T.paths(RAW) == (SCRATCH + '.wt', SCRATCH)
    workspace, repo = T.paths(OLD)  # the older prompt wraps its path and names no repository
    assert workspace.endswith('/scratchpad/fx/proj') and repo is None
    assert T.paths(READY) == (None, None)


# -- rule 4: Yes, never a bare Enter ------------------------------------------------------------

def test_the_answer_moves_the_cursor_to_yes_and_then_confirms(ver):
    p = Pane(ver)
    res = answer(p, ver / 'minbot.wt')
    assert p.keys == ['Down', 'Enter'] and p.state == 'ready'  # never 'exited': Enter on 'No, exit'
    assert res['answered'] is True and res['keys'] == ['Down', 'Enter'] and not res['refused']
    assert T.note(res).startswith("answered Claude's trust prompt with Yes")


def test_a_cursor_that_is_on_yes_already_gets_only_enter(ver):
    p = Pane(ver, cursor='yes')
    assert answer(p, ver / 'minbot.wt')['answered'] is True and p.keys == ['Enter']


def test_a_screen_that_is_not_the_prompt_gets_no_key(ver):
    p = Pane(ver)
    p.state = 'ready'
    assert answer(p, ver / 'minbot.wt') is None and p.keys == []


def test_a_cursor_that_does_not_move_never_gets_enter(ver):
    """Enter with the cursor still on 'No, exit' would close the worker."""
    p = Pane(ver, moves=False)
    res = answer(p, ver / 'minbot.wt')
    assert 'Enter' not in p.keys and p.keys == ['Down'] * T.MAX_MOVES and p.state == 'prompt'
    assert res['answered'] is False and 'did not reach the Yes line' in res['why']


def test_a_prompt_that_goes_away_between_the_cursor_key_and_enter_gets_no_enter(ver):
    """The interleaving: a person answers the prompt after the swarm's Down. An Enter then
    would go into the worker's input box."""
    p = Pane(ver)
    p.after_key = lambda key: setattr(p, 'state', 'ready') if key == 'Down' else None
    res = answer(p, ver / 'minbot.wt')
    assert p.keys == ['Down'] and res['answered'] is False and 'went away' in res['why']


def test_a_prompt_that_stays_after_enter_is_not_recorded_as_answered(ver):
    p = Pane(ver, stays=True)
    res = answer(p, ver / 'minbot.wt')
    assert p.keys == ['Down', 'Enter'] and res['answered'] is False and 'stayed' in res['why']
    assert T.note(res).startswith("tried to answer Claude's trust prompt")


# -- rule 3: only for a swarm worker tree in ~/ver ----------------------------------------------

def test_a_folder_outside_ver_is_not_answered(ver, tmp_path):
    other = tmp_path / 'elsewhere' / 'minbot.wt'
    other.mkdir(parents=True)
    (other / '.git').write_text(f"gitdir: {ver / 'minbot' / '.git' / 'worktrees' / 'minbot.wt'}\n")
    p = Pane(ver)
    res = answer(p, other)
    assert p.keys == [] and res['refused'] is True and 'is not a folder in' in res['why']
    assert T.note(res).startswith("did not answer Claude's trust prompt")


def test_the_plain_checkout_and_a_folder_that_is_no_worktree_are_not_answered(ver):
    (ver / 'notes.txt').mkdir()  # a folder with a dot in its name that git does not know
    for wt, why in ((ver / 'minbot', 'not a worker tree'), (ver / 'notes.txt', 'not a linked git worktree'),
                    (None, 'not known')):
        p = Pane(ver)
        res = answer(p, wt)
        assert p.keys == [] and res['refused'] is True and why in res['why']


def test_a_prompt_for_another_folder_is_not_answered(ver):
    p = Pane(ver, workspace='/home/someone/project')
    res = answer(p, ver / 'minbot.wt')
    assert p.keys == [] and res['refused'] is True and 'the prompt is for /home/someone/project' in res['why']


def test_a_yes_that_would_trust_a_repository_outside_ver_is_not_given(ver):
    p = Pane(ver, repo='/home/someone/repo')
    res = answer(p, ver / 'minbot.wt')
    assert p.keys == [] and res['refused'] is True and 'which is not a folder in' in res['why']


def test_the_older_prompt_with_no_repository_line_is_answered_for_its_folder(ver):
    old = OLD.replace('Accessing workspace:', 'Accessing workspace:\n\n ' + str(ver / 'minbot.wt') + '\n\n was:')
    assert T.paths(old)[0] == str(ver / 'minbot.wt') and T.refusal(ver / 'minbot.wt', old) is None


def _swap(p, key, **kw):
    """After key, the pane shows another trust prompt (the pane was started again elsewhere)."""
    def after(k):
        if k == key:
            p.kw, p.cursor = kw, kw.pop('cursor', p.cursor)
    p.after_key = after


@pytest.mark.parametrize('kw, why', [
    (dict(workspace='/home/someone/project', cursor='yes'), 'the prompt is for /home/someone/project'),
    (dict(repo='/home/someone/repo', cursor='yes'), 'which is not a folder in'),
    (dict(workspace='/home/someone/project', cursor='no'), 'the prompt is for /home/someone/project'),
])
def test_a_prompt_that_is_replaced_by_one_for_another_folder_gets_no_more_keys(ver, kw, why):
    """Codex on PR #589, the interleaving: the first screen is allowed; after the Down the pane
    shows a trust prompt for another folder or repository (with the cursor on Yes, or not). The
    check of the first screen does not cover it: no Enter and no second cursor key go in."""
    p = Pane(ver)
    _swap(p, 'Down', **dict(kw))
    res = answer(p, ver / 'minbot.wt')
    assert p.keys == ['Down'] and p.state == 'prompt'
    assert res['answered'] is False and res['refused'] is True and why in res['why']
    assert T.note(res).startswith("did not answer Claude's trust prompt") and 'keys: Down' in T.note(res)


def test_a_worktree_that_is_gone_after_the_cursor_key_gets_no_enter(ver):
    """The same class: the folder itself stops being a worker tree between the two reads."""
    p = Pane(ver)
    p.after_key = lambda k: (ver / 'minbot.wt' / '.git').unlink() if k == 'Down' else None
    res = answer(p, ver / 'minbot.wt')
    assert p.keys == ['Down'] and res['refused'] is True and 'not a linked git worktree' in res['why']


def test_a_replaced_prompt_fails_the_launch_and_sends_no_brief(ver, brief_path):
    p = Pane(ver)
    _swap(p, 'Down', workspace='/home/someone/project', cursor='yes')
    host = Host(p, ver / 'minbot.wt')
    with pytest.raises(RuntimeError, match='trust_prompt screen'):
        launches.send_brief('%7', UNIT, brief_path, host=host, alert=lambda *a, **k: True)
    assert p.keys == ['Down'] and host.told == []


# -- rule 5: one answer at a time per pane ------------------------------------------------------

def test_two_answers_of_one_pane_send_the_keys_once(ver):
    """The launch and the pane watcher find the same prompt at once: the second one waits for
    the lock, then finds the prompt gone. Its Down or Enter would go into the worker's input."""
    p = Pane(ver)
    gate, results = threading.Event(), []
    first_send = p.send

    def slow_send(key):
        gate.wait(5)  # the first answer holds the lock while the second one starts
        first_send(key)
    p.send = slow_send

    def run():
        results.append(answer(p, ver / 'minbot.wt'))
    threads = [threading.Thread(target=run) for _ in range(2)]
    for t in threads:
        t.start()
    gate.set()
    for t in threads:
        t.join(10)
    assert p.keys == ['Down', 'Enter'] and p.state == 'ready'
    assert sorted(str(r and r['answered']) for r in results) == ['None', 'True']


def test_an_answer_that_cannot_get_the_lock_sends_no_key(ver):
    from tangentswarm import resumedialog
    p = Pane(ver)
    with resumedialog.pane_lock('%7') as got:
        assert got
        res = answer(p, ver / 'minbot.wt', lock_wait=0)
    assert p.keys == [] and res['answered'] is False and 'another answer held the pane' in res['why']


# -- the launch: the prompt is answered and the brief is sent (the acceptance test) -------------

class Host:
    """The swarm_parking.Host surface that wait_ready and send_brief use, over a Pane."""

    def __init__(self, pane, wt):
        self.p, self.wt = pane, str(wt)
        self.t, self.told = 1000.0, []

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s

    def pane_alive(self, pane):
        return True

    def agent(self, pane):
        return ('claude', 4242) if self.p.state != 'exited' else (None, None)

    def screen(self, pane):
        s = self.p.screen()
        return s, bool(agents.detector_for('claude')(s))

    def send_key(self, pane, key):
        self.p.send(key)

    def cgroup(self, pid):
        return CGROUP

    def shell_state(self, pane):
        return ('claude' if self.p.state != 'exited' else 'bash', self.wt, '')

    def tell(self, pane, text):
        assert self.p.state == 'ready', 'the brief line is typed only into the ready prompt'
        self.told.append((pane, text))


def test_a_launched_pane_on_the_2_1_346_trust_prompt_is_answered_and_gets_the_brief(ver, brief_path):
    """The acceptance test of #585: the prompt is answered and the brief is sent, with no person."""
    p = Pane(ver)
    host = Host(p, ver / 'minbot.wt')
    launches.send_brief('%7', UNIT, brief_path, host=host, alert=lambda *a, **k: pytest.fail('no alert'))
    assert p.keys == ['Down', 'Enter'] and p.state == 'ready'
    assert host.told == [('%7', launches.brief_line(brief_path))]


def test_wait_ready_takes_the_worktree_of_the_launch_before_the_folder_of_the_pane(ver):
    p = Pane(ver)
    host = Host(p, '/somewhere/else')  # the pane's folder cannot be read right
    assert sp.wait_ready(host, '%7', UNIT, wt=ver / 'minbot.wt') == (True, '') and p.keys == ['Down', 'Enter']


def test_the_answer_is_logged(ver):
    from tangentswarm import eventdb
    p = Pane(ver)
    assert sp.wait_ready(Host(p, ver / 'minbot.wt'), '%7', UNIT)[0] is True
    row, = eventdb.store().rows("event='trust-prompt'")
    assert row['action'] == 'answered' and row['actor'] == '%7'


def test_a_prompt_that_stays_is_a_failed_launch_with_its_name_and_one_alert(ver, brief_path):
    p = Pane(ver, stays=True)
    host, alerts_sent = Host(p, ver / 'minbot.wt'), []
    with pytest.raises(RuntimeError, match='trust_prompt screen') as e:
        launches.send_brief('%7', UNIT, brief_path, host=host, alert=lambda text, key: alerts_sent.append(key))
    why = str(e.value)
    assert sp.trust_blocked(why) and "tried to answer Claude's trust prompt" in why
    assert stuck.screen_of(why).startswith('it is on the trust_prompt screen')  # the hint is still read
    assert host.told == [] and alerts_sent == [f'trust-prompt:{UNIT}']
    assert p.keys == ['Down', 'Enter']  # one answer in one wait: no loop of keys


def test_a_prompt_that_comes_back_after_the_answer_is_not_answered_again(ver):
    """The read right after Enter sees the prompt gone; the next poll of the wait sees it again.
    One answer in one wait: the launch fails with its name, and no second Down and Enter go in."""
    p = Pane(ver)
    reads = {'after_enter': 0}
    screen = p.screen

    def flaky():
        if p.keys[-1:] == ['Enter']:
            reads['after_enter'] += 1
            if reads['after_enter'] > 1:
                p.state, p.cursor = 'prompt', 'no'
        return screen()
    p.screen = flaky
    ok, why = sp.wait_ready(Host(p, ver / 'minbot.wt'), '%7', UNIT)
    assert ok is False and sp.trust_blocked(why) and 'came back' in why and p.keys == ['Down', 'Enter']


def test_a_pane_whose_folder_is_not_a_worker_tree_fails_the_launch_and_gets_no_key(ver):
    p = Pane(ver)
    ok, why = sp.wait_ready(Host(p, ver / 'minbot'), '%7', UNIT)  # the plain checkout
    assert ok is False and sp.trust_blocked(why) and p.keys == [] and 'did not answer' in why


def test_an_answer_that_raises_is_a_failed_launch_not_a_crash(ver):
    p = Pane(ver)
    host = Host(p, ver / 'minbot.wt')
    host.send_key = lambda pane, key: (_ for _ in ()).throw(RuntimeError('tmux is gone'))
    ok, why = sp.wait_ready(host, '%7', UNIT)
    assert ok is False and sp.trust_blocked(why) and 'tmux is gone' in why


# -- an answer that fails goes to the coordinator bot's needs-input hook ------------------------

def test_the_needs_input_tell_names_the_worker_and_goes_to_the_needs_input_hook():
    sent = []

    def tell(kind, repo, pr, question=None):
        sent.append((kind, repo, pr, question))
        return True
    assert launches.trust_needs_input('tangentcode/minbot', 7, '%739', 'the prompt stayed', tell=tell) is True
    (kind, repo, pr, question), = sent
    assert (kind, repo, pr) == ('needs-input', 'tangentcode/minbot', 7)
    assert '%739' in question and 'tangentcode/minbot#7' in question and 'the prompt stayed' in question


def _methbot(posts, ok):
    def tell(kind, repo, pr, question=None):
        return alerts.tell_methbot(kind, repo, pr, question=question, bot={'name': 'methbot', 'default': True},
                                   post=lambda payload: posts.append(payload) or ok['ok'])
    return tell


def test_a_needs_input_post_that_fails_is_not_recorded_and_is_sent_again():
    posts, ok = [], {'ok': False}
    tell = _methbot(posts, ok)
    said = launches.trust_needs_input('tangentcode/minbot', 7, '%739', 'why', tell=tell)
    assert said is not True and 'failed' in said and len(posts) == 1
    ok['ok'] = True
    assert launches.trust_needs_input('tangentcode/minbot', 7, '%739', 'why', tell=tell) is True
    assert launches.trust_needs_input('tangentcode/minbot', 7, '%739', 'why', tell=tell) == 'already sent'
    assert len(posts) == 2 and posts[-1]['kind'] == 'needs-input' and posts[-1]['repo'] == 'tangentcode/minbot'


def test_the_same_pr_number_in_two_repos_is_two_needs_input_tells():
    posts = []
    tell = _methbot(posts, {'ok': True})
    assert launches.trust_needs_input('tangentcode/minbot', 7, '%1', 'why', tell=tell) is True
    assert launches.trust_needs_input('tangentcode/tanco', 7, '%1', 'why', tell=tell) is True
    assert [p['repo'] for p in posts] == ['tangentcode/minbot', 'tangentcode/tanco']


def test_a_needs_input_tell_that_raises_does_not_hide_the_failed_launch():
    def tell(*a, **kw):
        raise OSError('no route')
    assert 'OSError: no route' in launches.trust_needs_input('tangentcode/minbot', 7, '%1', 'why', tell=tell)


TRUST_WHY = '%7: agent is on the trust_prompt screen; nothing sent (h); tried to answer'


def test_swarm_launch_tells_the_bot_only_for_a_trust_prompt_of_a_known_pr():
    told = []

    def needs(repo, pr, pane, why):
        told.append((repo, pr, pane, why))
        return True

    def run(why, pr):
        def send(pane, unit, path):
            raise RuntimeError(why)
        return launches.launch('feat/x', window='w', pr=pr, brief='/b.md', send=send, needs_input=needs,
                               start=lambda b, w: (0, {'pane': '%7', 'unit': UNIT}))
    what, out = run(TRUST_WHY, 31)
    assert what == 'launched' and out['brief_error'] == TRUST_WHY and out['trust_told'] is True
    assert told == [(launches.PLATFORM, 31, '%7', TRUST_WHY)]
    assert 'trust_told' not in run('no ready Claude prompt in pane %7', 31)[1]  # another failure
    assert 'trust_told' not in run(TRUST_WHY, None)[1] and len(told) == 1       # no PR to name


# -- the run again of a Project 6 launch finds the worker on the prompt -------------------------

WINDOW = f'swarm-108-{SLUG}'
STUCK = dict(window=WINDOW, pane='%739', unit='swarm-u739')


def _made(tmp_path):
    """A launch whose PR, worktree and brief exist, and whose start is refused: a Claude runs."""
    w = World(tmp_path)
    w.launcher().run()
    assert L.brief_pending(w.repo, 108) is None  # that start sent its brief: no record
    return World(tmp_path, prs=w.prs, remote=w.remote, pr_col='In Progress', refuse='another Claude is live in /ver/x')


def test_a_run_again_that_finds_the_worker_on_the_trust_prompt_answers_it_and_sends_the_brief(tmp_path):
    """minbot #7: the worker had no record of a brief that was not sent, so the run again ended
    at 'another Claude is live' and the worker stayed on the prompt for 14 hours."""
    w, asked, sent = _made(tmp_path), [], []
    notes = w.launcher(stuck=lambda window, wt, agent: asked.append((window, agent)) or dict(STUCK),
                       pending_agent=lambda rec: 'claude',
                       send=lambda agent, pane, unit, path: sent.append((agent, pane, unit, str(path)))).run()
    assert asked == [(WINDOW, 'claude')] and w.starts == []  # no second worker
    assert sent == [('claude', '%739', 'swarm-u739', str(tmp_path / 'briefs' / f'{WINDOW}.md'))]
    assert any('is on the trust prompt and has no brief' in n for n in notes)
    assert notes[-1].startswith(f'brief line sent to the running Claude in {WINDOW} (%739)')
    assert L.brief_pending(w.repo, 108) is None  # dropped only after the send


def test_a_live_worker_that_is_not_on_the_trust_prompt_is_left_alone(tmp_path):
    w = _made(tmp_path)
    notes = w.launcher(stuck=lambda window, wt, agent: None,
                       send=lambda *a: pytest.fail('no brief line to a worker that works')).run()
    assert notes[-1] == 'no start: another Claude is live in /ver/x' and w.starts == []
    assert L.brief_pending(w.repo, 108) is None


def test_an_answer_that_fails_keeps_the_record_and_tells_the_bot(tmp_path):
    w, told = _made(tmp_path), []

    def send(agent, pane, unit, path):
        raise RuntimeError(TRUST_WHY)

    def tell(repo, pr, pane, why):
        told.append((repo, pr, pane, why))
        return True
    lz = w.launcher(stuck=lambda window, wt, agent: dict(STUCK), pending_agent=lambda rec: 'claude', send=send,
                    trust_tell=tell)
    with pytest.raises(RuntimeError, match='brief line was not sent again'):
        lz.run()
    assert told == [(w.repo, 108, '%739', TRUST_WHY)]
    assert L.brief_pending(w.repo, 108)['pane'] == '%739'  # success is not recorded: the next run tries again
    assert any('the coordinator bot was told (needs-input)' in n for n in lz.notes)


def test_a_first_start_that_stops_on_the_trust_prompt_tells_the_bot(tmp_path):
    told = []
    w = World(tmp_path, start=lambda window, wt, path: dict(window=window, pane='%9', unit='u9', brief_error=TRUST_WHY))
    lz = w.launcher(trust_tell=lambda repo, pr, pane, why: told.append((repo, pr, pane)) or 'the POST failed')
    with pytest.raises(RuntimeError, match='brief line was not sent'):
        lz.run()
    assert told == [(w.repo, 108, '%9')] and L.brief_pending(w.repo, 108)['pane'] == '%9'
    assert any('needs-input not sent: the POST failed' in n for n in lz.notes)


def test_a_brief_that_failed_for_another_reason_tells_no_one(tmp_path):
    w = World(tmp_path, start=lambda window, wt, path: dict(window=window, pane='%9', unit='u9',
                                                            brief_error='no ready Claude prompt in pane %9'))
    with pytest.raises(RuntimeError):
        w.launcher(trust_tell=lambda *a: pytest.fail('not a trust prompt')).run()


class StuckHost:
    def __init__(self, screen, agent='claude', cgroup=CGROUP):
        self._screen, self._agent, self._cgroup = screen, agent, cgroup

    def screen(self, pane):
        return self._screen, False

    def agent(self, pane):
        return self._agent, 4242

    def cgroup(self, pid):
        return self._cgroup


def test_trust_stuck_reads_the_pane_the_screen_and_the_scope_of_the_worker(ver, monkeypatch):
    wt = str(ver / 'minbot.wt')
    live = {'pane': '%739', 'agent': 'claude', 'path': wt}
    monkeypatch.setattr(sp, 'worktree_window', lambda host, w, window: 'minbot-7-x')
    monkeypatch.setattr(sp, 'live_pane', lambda host, window: dict(live))
    find = L.REAL_TRUST_STUCK
    assert find('w', wt, 'claude', host=StuckHost(prompt(ver))) == dict(window='minbot-7-x', pane='%739', unit=UNIT)
    assert find('w', wt, 'claude', host=StuckHost(READY)) is None             # it works: left alone
    assert find('w', wt, 'claude', host=StuckHost(prompt(ver), cgroup='')) is None  # no scope to wait on
    assert find('w', wt, 'codex', host=StuckHost(prompt(ver))) is None        # Claude's prompt only
    live['agent'] = None                                                      # a shell: no worker
    assert find('w', wt, 'claude', host=StuckHost(prompt(ver))) is None
    live.update(agent='claude', path=str(ver / 'minbot'))                     # a pane of another folder
    assert find('w', wt, 'claude', host=StuckHost(prompt(ver))) is None
    monkeypatch.setattr(sp, 'live_pane', lambda host, window: (_ for _ in ()).throw(sp.Refused('two windows')))
    assert find('w', wt, 'claude', host=StuckHost(prompt(ver))) is None       # never raises


# -- the pane watcher ---------------------------------------------------------------------------

def _rig(ver, pane):
    import test_panewatch as tp
    top = str(ver / 'platform.feat')
    worker = dict(top=top, branch='feat', head='h' * 40, dirty=False, ahead=0, scaffold=False)
    r = tp.Rig(worker, (pane.screen(), False), pr=tp.AR)
    r.w.cap = lambda pid: (pane.screen(), False)
    r.w.trust = lambda pid, n, wt: T.answer(pane.screen, pane.send, lambda s: None, pane=pid, wt=wt)
    return r


@pytest.fixture
def platform_ver(ver):
    gitdir = ver / 'platform' / '.git' / 'worktrees' / 'platform.feat'
    gitdir.mkdir(parents=True)
    (ver / 'platform.feat').mkdir()
    (ver / 'platform.feat' / '.git').write_text(f'gitdir: {gitdir}\n')
    return ver


def test_the_pane_watcher_answers_claudes_trust_prompt_with_yes_and_never_a_bare_enter(platform_ver):
    """Before #585 the watcher pressed Enter: on Claude's prompt that is 'No, exit'."""
    ver = platform_ver
    p = Pane(ver, workspace=ver / 'platform.feat', repo=ver / 'platform')
    r = _rig(ver, p)
    r.run(0)
    out = r.run(PW.INTERVAL)
    assert p.keys == ['Down', 'Enter'] and p.state == 'ready'
    assert r.calls.count(['tmux', 'send-keys', '-t', '%1', 'Enter']) == 0 and r.wakes == []
    assert len(out) == 1 and "answered Claude's trust prompt with Yes" in out[0]


def test_a_trust_prompt_that_the_pane_watcher_cannot_answer_goes_to_swarmbot_once(platform_ver):
    ver = platform_ver
    p = Pane(ver, workspace=ver / 'platform.feat', repo=ver / 'platform', stays=True)
    r = _rig(ver, p)
    r.run(0)
    r.run(PW.INTERVAL)
    r.run(2 * PW.INTERVAL)
    assert len(r.wakes) == 1 and "tried to answer Claude's trust prompt" in r.wakes[0][0]
    assert r.calls.count(['tmux', 'send-keys', '-t', '%1', 'Enter']) == 0
