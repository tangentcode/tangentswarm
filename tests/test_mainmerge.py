"""mainmerge: on a new main, only the merge-with-main probe; relay only the PRs that conflict."""
from tangentswarm import board, mainmerge as M

MAIN = 'm' * 40
A, B = 'a' * 40, 'b' * 40
ST = [dict(number=5, head=A, item='I5'), dict(number=6, head=B, item='I6')]


def test_conflicts_probe_once_per_main_and_head():
    calls, cache = [], {}

    def clean(m, h):
        calls.append(h)
        return h == A
    assert [p['number'] for p in M.conflicts(ST, MAIN, clean, cache)] == [6]
    assert [p['number'] for p in M.conflicts(ST, MAIN, clean, cache)] == [6]
    assert calls == [A, B]  # the second pass is all cache hits


def test_recheck_moves_and_relays_only_the_conflicting_pr(tmp_path, monkeypatch):
    monkeypatch.setattr(M, 'RELAY_DIR', tmp_path)
    moves, said, sent = [], [], []
    out = M.recheck(ST, MAIN, lambda m, h: h == A, lambda i, c, n=None: moves.append((i, c)), said.append,
                    details={6: {'headRefName': 'ptw/x'}}, cache_path=tmp_path / 'c.json',
                    send=lambda pr, text: sent.append((pr, text)) or 'sent')
    assert out == [6] and moves == [('I6', board.IN_PROGRESS)]
    (relay,) = tmp_path.glob('relay-6-mergemain-*.md')
    text = relay.read_text()
    assert 'git merge origin/main' in text and 'NO rebase' in text and 'ptw/x' in text
    assert sent == [({'number': 6, 'branch': 'ptw/x'}, text)]
    assert 'merge-main relay' in said[-1] and said[-1].endswith('sent')


def test_a_conflict_moves_the_card_now_or_waiting_and_holds_nothing(tmp_path, monkeypatch):
    """tangentswarm #101 (drop parking): the daemon's give (Flow.hand_off) says ok when its
    Claude has the relay or the relay waits for a Claude; the card moves either way. A
    send-only failure (no give) leaves it in Staging, and nothing is held."""
    from tangentswarm import flow
    monkeypatch.setattr(M, 'RELAY_DIR', tmp_path)
    moves, said, given = [], [], []
    out = M.recheck(ST, MAIN, lambda m, h: h == A, lambda i, c, n=None: moves.append((i, c)), said.append,
                    cache_path=tmp_path / 'c.json', details={6: {'headRefName': 'ptw/x'}},
                    give=lambda p, t, path: given.append((p['number'], p['branch'], path.name))
                    or (True, 'waiting for a Claude: the revive is queued'))
    assert out == [6] and given[0][:2] == (6, 'ptw/x') and given[0][2].startswith('relay-6-mergemain-')
    assert moves == [('I6', board.IN_PROGRESS)] and said[-1].endswith('waiting for a Claude: the revive is queued')
    moves.clear()
    M.recheck(ST, MAIN, lambda m, h: h == A, lambda i, c, n=None: moves.append((i, c)), said.append,
              cache_path=tmp_path / 'c.json', send=lambda pr, text: 'held: no live Claude pane')
    assert moves == [] and said[-1].startswith('NEEDS_WORKER #6') and not flow.HELD.exists()


def test_recheck_all_clean_moves_nothing(tmp_path):
    moves, said = [], []
    assert M.recheck(ST, MAIN, lambda m, h: True, moves.append, said.append, cache_path=tmp_path / 'c') == []
    assert moves == [] and 'still merges cleanly' in said[-1]


def test_recheck_dry_run_moves_and_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(M, 'RELAY_DIR', tmp_path)
    moves = []
    assert M.recheck(ST, MAIN, lambda m, h: False, moves.append, lambda s: None, dry=True,
                     cache_path=tmp_path / 'c') == [5, 6]
    assert moves == [] and not list(tmp_path.glob('relay-*'))


def test_deliver_holds_without_a_pane_or_when_the_prompt_is_busy():
    pr = dict(number=6, branch='ptw/x')
    assert M.deliver(pr, 't', find=lambda p: None, tell=None) == 'held: no live Claude pane'

    def busy(pane, text):
        raise RuntimeError('a dialog is open')
    assert M.deliver(pr, 't', find=lambda p: '%9', tell=busy).startswith('held: a dialog is open')
    got = []
    assert M.deliver(pr, 'hi\n', find=lambda p: '%9', tell=lambda pane, text: got.append((pane, text))) == 'sent'
    assert got == [('%9', 'hi')]


def test_deliver_clears_a_non_empty_prompt_once_then_marks_the_worker_stuck(monkeypatch):
    """tangentswarm #168: clear once and retry; refused again: stuck, swarmbot told once."""
    from tangentswarm import alerts, slots
    owned = []
    monkeypatch.setattr(alerts, 'alert', lambda text, key, pr=None: owned.append(key) or True)
    pr = dict(number=6, branch='ptw/x')
    tries, cleared, got = [], [], []

    def once_typed(pane, text):
        tries.append(1)
        if len(tries) == 1:
            raise RuntimeError('%9: never reached an empty prompt (the user may be typing); nothing sent')
        got.append(text)
    assert M.deliver(pr, 'hi', find=lambda p: '%9', tell=once_typed, clear=cleared.append) == 'sent'
    assert cleared == ['%9'] and got == ['hi'] and owned == []

    def typed(pane, text):
        raise RuntimeError('%9: never reached an empty prompt (the user may be typing); nothing sent')
    said = M.deliver(pr, 'hi', find=lambda p: '%9', tell=typed, clear=cleared.append)
    assert said.startswith('held: the worker of #6 in %9 is stuck') and cleared == ['%9', '%9']
    assert owned == ['stuck:6:%9'] and slots.load()['stuck']['6']['pane'] == '%9'


def test_find_pane_matches_window_or_worktree_and_needs_claude(monkeypatch):
    from tangentswarm import tick
    monkeypatch.setattr(tick, 'is_claude', lambda pid, cmd: cmd == 'claude')
    rows = ['%1\tptw-6-x\tbash\t/x', '%2\tptw-6-x\tclaude\t/x', '%3\tother\tclaude\t/y']
    assert M.find_pane(dict(number=6, branch='ptw/x'), list_panes=lambda: rows) == '%2'
    assert M.find_pane(dict(number=7, branch='ptw/z'), list_panes=lambda: rows) is None


def test_the_daemon_gives_recheck_a_success_boolean_not_give_workers_rc(tmp_path):
    """Codex on PR #26: give_worker returns (rc, note) with rc 0 = success; mainmerge reads
    (ok, note). Flow.hand_off converts at the boundary. tangentswarm #101: a held revive
    (rc 3) is ok too: the relay waits for a Claude."""
    from tangentswarm import flow, slots
    f = flow.Flow(dry_run=True, out=lambda l: None, g={})
    p = dict(number=6, branch='ptw/x')
    f.give_worker = lambda n, t, queue=False: (0, 'revived')
    assert f.hand_off(p, 't', tmp_path / 'relay-6.md') == (True, 'revived')
    f.give_worker = lambda n, t, queue=False: (3, 'rework slots full')
    ok, note = f.hand_off(p, 't', tmp_path / 'relay-6.md')
    assert ok and note.startswith('waiting for a Claude') and 6 not in slots.load()['unstarted']
    import inspect
    from tangentswarm import promoted
    src = inspect.getsource(promoted.Promoter.main_pass)
    assert '.hand_off' in src and '.give_worker' not in src
