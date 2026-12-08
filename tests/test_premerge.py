"""tangentswarm #65 (Michal 2026-11-16 3:17, 3:22 and 3:24 PM ET): one shared pick order, strict
order with no queue-jumping, fixed WIP targets, pre-merge onto future main as <branch>-vN, the
pre-merging and merge-ready labels, and a worker only for a real conflict."""

import pytest

from tangentswarm import board, flow, slots

from premergeworld import run  # noqa: F401 (other test modules import run from here)

RD, ST, HR, IP = board.READY, board.STAGING, board.HUMAN_REVIEW, board.IN_PROGRESS


# --- (a) the shared pick order --------------------------------------------------

def test_the_active_ticket_and_the_label_regex_count_as_fast_track():
    assert board.item_fast_track(dict(number=9, closes=[488]), active=488)
    assert board.item_fast_track(dict(number=9, labels=['high priority']))
    assert not board.item_fast_track(dict(number=9, labels=['fast-tracked-later']))


# --- a real repo: main, a Human Review head, and Ready heads ----------------------

def card(n, col, head, labels=()):
    return dict(number=n, state='OPEN', draft=False, branch=f'b{n}', head=head, title='t', col=col, item=f'I{n}',
                rank=1, parked=False, body='', labels=list(labels), own_labels=list(labels))


def make(world, dry=False, rcs=None):
    w, s, h, origin = world
    g = {'origin_url': lambda: str(origin), 'merge_tree_clean': lambda d, a, b: True}
    f = flow.Flow(dry_run=dry, out=lambda line: None, g=g, now=lambda: 10_000)
    sent = []

    def give(n, text, priority=False):
        sent.append((n, text, priority))
        return (rcs.pop(0) if rcs else 0), 'sent to its Claude'
    f.give_worker = give
    return f, sent


def remote(s, origin, ref):
    out = run(s.dir, 'ls-remote', str(origin), f'refs/heads/{ref}')
    return out.split()[0] if out else None


# --- the hard limits: 9 live Claudes and MemAvailable -----------------------------

def test_conflict_capacity_holds_at_the_claude_cap_and_the_memory_floor():
    # tangentswarm #321: the cap (SWARM_CONFLICT_MAX_CLAUDES, 9) and the floor
    # (SWARM_CONFLICT_AVAIL_MIN_GB, 1.5) are config: the test reads them
    cap, floor, mb = slots.CONFLICT_MAX_CLAUDES, slots.CONFLICT_AVAIL_MIN, 1024 ** 2
    assert slots.conflict_capacity(load=cap - 1, avail=floor) == (True, '')
    ok, why = slots.conflict_capacity(load=cap, avail=floor * 4)
    assert not ok and f'cap {cap}' in why
    ok, why = slots.conflict_capacity(load=1, avail=floor - 512 * mb)
    assert not ok and f'MemAvailable {(floor - 512 * mb) // mb} MB (needs {floor // mb} MB)' in why
    assert slots.mem_available(lambda: 'MemTotal: 10 kB\nMemAvailable:    2048 kB\n') == 2048 * 1024


def test_a_priority_revive_waits_for_no_rework_slot_but_holds_at_the_limit(tmp_path, monkeypatch):
    """A conflict fix for the next PR does not wait for a rework slot; the Claude cap or the
    RAM limit gives NEEDS_WORKER (rc 3) and no launch."""
    import contextlib

    class Refused(Exception):
        pass

    class SP:
        RESUME_PARK_NEED_MB = RESUME_MIN_MB = 1
        MB = 1
        SLICE = 's'

        def resolve(self, host, key):
            return 'mn-7-b7', str(tmp_path), 'b7', None

        @contextlib.contextmanager
        def flocked(self, path, blocking=True):
            yield True

        def resume_lock(self, w):
            return w

        def live_pane(self, host, w):
            return None

        def scoped_command(self, w, resume=False):
            return ['claude'], 'unit'

        def launch_line(self, argv):
            return ' '.join(argv)

        def shell_for(self, host, w, wt, existing):
            pytest.fail('no launch over the limit')
    SP.Refused = Refused
    monkeypatch.setattr(slots, '_git', lambda wt, *a: 'b7')
    monkeypatch.setattr(slots, 'latest_session', lambda wt: 'S')
    path = tmp_path / 'slots.json'
    busy = range(1, slots.REWORK_SLOTS + 1)  # tangentswarm #321: the configured rework slots
    with slots.update(path) as d:  # every rework slot is in use
        for k in busy:
            d['rework'][str(k)] = dict(worktree=f'/w{k}')
    claudes = [dict(cwd=f'/w{k}', pid=k) for k in busy]
    lines = []
    rc = slots._revive(7, 'fix it', out=lines.append, sp=SP(), host=object(), claudes=claudes, path=path,
                       refuse=lambda wt: None, priority=True, capacity=lambda: (False, '9 Claudes run (cap 9)'))
    assert rc == 3 and lines[-1] == 'held: 9 Claudes run (cap 9); #7 resumes on the next pass'
    lines.clear()
    rc = slots._revive(7, 'fix it', out=lines.append, sp=SP(), host=object(), claudes=claudes, path=path,
                       refuse=lambda wt: None)
    assert rc == 3 and 'rework slots are in use' in lines[-1]  # without priority it waits for a slot


def test_a_merge_to_main_removes_the_pre_merge_labels_and_record():
    from tangentswarm import webhook as W
    flow.save_premerge({'7': {'head': 'h'}, '9': {'head': 'g'}})
    ex = W.Executor.__new__(W.Executor)
    notes = []
    ex.note = notes.append
    ex.drop_premerge_labels(7)
    assert (7, 'remove', ['merge-ready']) in flow.LABELS_WRITTEN
    assert (7, 'remove', ['pre-merging']) in flow.LABELS_WRITTEN
    assert list(flow.load_premerge()) == ['9'] and notes == []


# --- Codex on PR #66 -------------------------------------------------------------

def test_fast_tracked_items_sort_by_number_alone():
    """Codex on PR #66: fast-track #9 with a dated milestone went ahead of fast-track #7."""
    items = [dict(number=9, labels=['fast-track'], due='2026-11-17', milestone='soon'),
             dict(number=7, labels=['fast-track']), dict(number=3, due='2026-11-17', milestone='soon')]
    assert [p['number'] for p in sorted(items, key=board.pick_key)] == [7, 9, 3]
    assert slots.key_text(dict(number=9, labels=['fast-track'], due='2026-11-17', milestone='soon')) \
        == '#9=(ft:yes,due:2026-11-17 soon,n:9)'


def test_pre_merge_state_writes_are_locked_and_never_lose_another_record(tmp_path):
    """Codex on PR #66: the webhook's cleanup and the cascade's save raced on one file."""
    import threading
    flow.save_premerge({'7': {'head': 'h'}})
    with flow.premerge_update() as recs:
        done = []
        t = threading.Thread(target=lambda: done.append(flow.set_premerge(9, {'head': 'g'})))
        t.start()
        t.join(0.3)
        assert t.is_alive() and not done  # the second writer waits for the lock
        recs['8'] = {'head': 'x'}
    t.join(5)
    assert done == [True] and sorted(flow.load_premerge()) == ['7', '8', '9']
    assert flow.set_premerge(9, {'head': 'z'}, only_if=lambda old: old.get('head') == 'nope') is False
    flow.set_premerge(7, None)
    assert sorted(flow.load_premerge()) == ['8', '9'] and flow.load_premerge()['9'] == {'head': 'g'}
    assert not list(tmp_path.glob('premerge.json.*.tmp'))


# -- tangentswarm #111: a merge of a PR ahead keeps the pre-merge with no check ------------------
