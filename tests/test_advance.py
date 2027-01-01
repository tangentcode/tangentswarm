"""swarm-advance: one step from the end of the line (promote, else pull, else MinBot pass)."""
import json
import os
import re

import pytest

from tangentswarm import advance as A
from tangentswarm import board, flow, promoted


H = 'a' * 40
REAL_CHECK_RUNS = A.check_runs  # conftest fakes it in every test; this is the real one (tangentswarm #257)


@pytest.fixture(autouse=True)
def worker_runs(monkeypatch):
    """Flow.fail and the screenshot job need a worker: by default its Claude takes the relay
    (never a real tmux or systemd-run in a test)."""
    from tangentswarm import slots
    monkeypatch.setattr(slots, 'revive', lambda n, text, out=print, **k: out(f'sent to #{n}') or 0)


def receipt(head, login='chatgpt-codex-connector[bot]'):
    return {'author': {'login': login},
            'body': f"Codex Review: Didn't find any major issues. :+1:\n\n**Reviewed commit:** `{head[:10]}`"}


def codex_pr(head=H, comments=None, reviews=(), threads=(), draft=False, n=7):
    return {'number': n, 'isDraft': draft, 'headRefOid': head,
            'comments': {'nodes': list(comments if comments is not None else [receipt(head)])},
            'reviews': {'nodes': list(reviews)}, 'reviewThreads': {'nodes': list(threads)}}


def test_codex_clean_needs_a_receipt_for_the_exact_head():
    assert A.codex_clean(codex_pr())
    assert not A.codex_clean(codex_pr(comments=[receipt('b' * 40)]))
    assert not A.codex_clean(codex_pr(comments=[receipt(H, login='someone')]))
    state = {'author': {'login': 'chatgpt-codex-connector[bot]'},
             'body': '<!-- codex-review-state:v1 {"code_review":{"commit_sha":"%s","has_any_findings":false,'
                     '"has_unresolved_findings":false,"status":"completed"}} -->' % H}
    assert A.codex_clean(codex_pr(comments=[state]))


def test_codex_clean_fails_on_findings_or_an_open_codex_thread():
    codex = {'login': 'chatgpt-codex-connector[bot]'}
    finding = {'author': codex, 'commit': {'oid': H}, 'comments': {'totalCount': 2}}
    assert not A.codex_clean(codex_pr(reviews=[finding]))
    thread = {'isResolved': False, 'isOutdated': False, 'comments': {'nodes': [{'author': codex}]}}
    assert not A.codex_clean(codex_pr(threads=[thread]))
    assert A.codex_clean(codex_pr(threads=[dict(thread, isOutdated=True)]))


NOTICE = ('To use Codex here, [create an environment for this repo]'
          '(https://chatgpt.com/codex/cloud/settings/environments).')


def codex_review(*bodies, total=None):
    return {'author': {'login': 'chatgpt-codex-connector[bot]'}, 'commit': {'oid': H},
            'comments': {'totalCount': len(bodies) if total is None else total,
                         'nodes': [{'body': b} for b in bodies]}}


def test_env_notice_matches_only_the_notice():
    assert A.env_notice(NOTICE)
    assert A.env_notice('To use Codex here, create an environment for this repo.')
    assert not A.env_notice('P1: this breaks. To use Codex here, create an environment for this repo.')
    assert not A.env_notice(NOTICE + '\n\nAlso: the lock is not held here.')
    assert not A.env_notice('')


def test_the_env_notice_with_a_clean_receipt_is_codex_clean():
    """tangentswarm #160 (seen on #159, head 5fcc1eaa): Codex's only review comment on the
    head is the environment notice, and its receipt is clean. That is clean, not findings."""
    pr = codex_pr(reviews=[codex_review(NOTICE)])
    assert A.codex_decision(pr)[0] == 'clean'
    assert A.minbot_check(dict(pr, mergeable='MERGEABLE'), H, runs=lambda h, r: []) is None


def test_a_real_finding_next_to_the_env_notice_still_blocks():
    assert A.codex_decision(codex_pr(reviews=[codex_review(NOTICE, 'P1: a real bug')]))[0] == 'findings'
    # a comment that was not read (cut-off read, or no bodies read) is a finding: fail closed
    assert A.codex_decision(codex_pr(reviews=[codex_review(NOTICE, total=2)]))[0] == 'findings'
    assert A.codex_decision(codex_pr(reviews=[{'author': {'login': 'chatgpt-codex-connector[bot]'},
                                               'commit': {'oid': H}, 'comments': {'totalCount': 1}}]))[0] == 'findings'


def test_a_review_with_only_the_env_notice_is_not_a_clean_result():
    """No receipt and no summary: the notice alone says Codex did not review, so it waits."""
    assert A.codex_decision(codex_pr(comments=[], reviews=[codex_review(NOTICE)]))[0] == 'pending'
    assert A.codex_decision(codex_pr(comments=[], reviews=[codex_review()]))[0] == 'clean'


def test_minbot_order_puts_the_active_fast_track_first():
    prs = [dict(number=9), dict(number=4), dict(number=12, closes=[488])]
    assert [p['number'] for p in A.minbot_order(prs, 488)] == [12, 4, 9]
    assert [p['number'] for p in A.minbot_order(prs, None)] == [4, 9, 12]


@pytest.fixture(autouse=True)
def option_id_moves(monkeypatch):
    """A move hr-gate's move() does not know (Ready) goes by option id through tick.sh: record
    it on the last Gate, like hr-gate's move(), and never run gh."""
    from tangentswarm import tick
    by_id = {v: k for k, v in board.OPTION.items()}

    def sh(argv, check=True, **kw):
        assert argv[:3] == ['gh', 'project', 'item-edit'], argv
        Gate.last.moves.append((argv[argv.index('--id') + 1], by_id[argv[-1]]))
    monkeypatch.setattr(tick, 'sh', sh)


class Gate(dict):
    last = None

    def __init__(self, cols, details=None, rows=None):
        super().__init__()
        Gate.last = self
        self.moves = []
        self.cols = cols
        self.update(gql=self.gql, move=lambda item, col: self.moves.append((item, col)),
                    OPT={c: board.OPTION[c] for c in board.HR_GATE_COLS},
                    project_id=lambda: 'P', STATUS_FIELD='F',
                    fetch=lambda n, refresh=False: {'number': n},
                    list_hr_prs=lambda refresh=False: [],
                    evaluate=lambda pr, hr_peers=None, scratch=None: (rows or GOOD_ROWS, {}),
                    ScratchRepo=Scratch)
        self.details = details or {}

    def gql(self, q, **v):
        import re
        one = re.search(r'\bp: pullRequest\(number:(\d+)\)', q)  # prcache's one-PR read (alias p)
        if one:
            return {'repository': {'p': self.details.get(int(one.group(1)))}}
        return {'repository': {f'p{n}': d for n, d in self.details.items()}}


class Scratch:
    main = 'M' * 40

    def __enter__(self):
        return self

    def ensure_main(self):
        pass

    def ensure(self, *revs):
        pass

    def __exit__(self, *a):
        return False


GOOD_ROWS = [('1 not draft', True, 'ready'), ('2 mergeable onto main', True, 'clean'),
             ('3 Codex clean on head', True, 'clean'), ('4 MinBot pass on head', False, 'never'),
             ('5 CI green (Linux)', True, 'green'), ('7a screenshots current', False, 'no image')]


@pytest.fixture
def board_read(monkeypatch):
    """Advance.step reads the columns once with promoted.read_columns."""
    def use(cols):
        monkeypatch.setattr(promoted, 'read_columns', lambda gql, ft_state=None: cols)
    monkeypatch.setattr(flow, 'load_pull', lambda: None)
    return use


def run(g, dry=False):
    out, calls = [], []
    adv = A.Advance(g=g, dry_run=dry, out=out.append, minbot=lambda *a: calls.append(a))
    assert adv.step() == 0
    return out, calls


def waits(n=7, head=H):
    """tangentswarm #211, #381: a MinBot pass leaves the card in Auto Review, waiting for the
    Merging place on that head."""
    from tangentswarm import stagingplace
    return stagingplace.waiting_on(n, head) is not None


def test_minbot_pass_waits_for_the_staging_place_with_no_comment(board_read):
    """tangentswarm #154: hr-gate condition 4 runs minbot_check itself; no pass comment.
    tangentswarm #381: the pass moves no card; the PR waits in Auto Review for the place."""
    cols = {board.HUMAN_REVIEW: [1, 2], board.STAGING: [],
            board.AUTO_REVIEW: [dict(number=7, head=H, item='I7')]}
    board_read(cols)
    g = Gate(cols, details={7: codex_pr()})
    out, calls = run(g)
    assert calls == [] and g.moves == [] and waits()
    assert out == [f"MinBot-pass #7 at {H[:8]}: waits in Auto Review for the Merging place"]
    from tangentswarm import readywake
    assert readywake.CALLS == []  # no Ready move, so no Ready wake


def test_a_pr_that_waits_for_the_place_is_not_checked_again(board_read):
    """tangentswarm #211: a PR that passed on its head waits; the next step does not check it."""
    cols = {board.HUMAN_REVIEW: [1, 2], board.STAGING: [],
            board.AUTO_REVIEW: [dict(number=7, head=H, item='I7')]}
    board_read(cols)
    g = Gate(cols, details={7: codex_pr()})
    run(g)
    out, calls = run(g)
    assert g.moves == [] and calls == []
    assert out == ['nothing to do: Auto Review: #7 waits for the Merging place']


def test_minbot_pass_dry_run_moves_nothing(board_read):
    cols = {board.HUMAN_REVIEW: [1, 2], board.STAGING: [],
            board.AUTO_REVIEW: [dict(number=7, head=H, item='I7')]}
    board_read(cols)
    g = Gate(cols, details={7: codex_pr()})
    out, calls = run(g, dry=True)
    assert g.moves == [] and calls == [] and out[0].startswith('would MinBot-pass #7')


def test_minbot_pass_refuses_a_failed_gate_row(board_read):
    cols = {board.HUMAN_REVIEW: [1, 2], board.STAGING: [],
            board.AUTO_REVIEW: [dict(number=7, head=H, item='I7')]}
    board_read(cols)
    rows = [r if not r[0].startswith('5 ') else ('5 CI green (Linux)', False, 'FAILURE') for r in GOOD_ROWS]
    g = Gate(cols, details={7: codex_pr()}, rows=rows)
    out, calls = run(g)
    assert calls == [] and g.moves == []
    assert out[0].startswith('nothing to do: Auto Review: #7 5 Linux CI: FAILURE') and not waits()


def test_minbot_pass_says_in_plain_words_that_skipped_linux_tests_are_not_a_pass(board_read):
    """tangentswarm #203 (platform #662, event 43078): only skipped Linux runs on the head.
    The note names the skipped jobs and says that no real run happened, not "CI green".
    tangentswarm #412 (platform #758): in Auto Review the Merging place runs the Linux tests,
    so the PR waits for the place on its head; the note still says that no real run happened."""
    cols = {board.HUMAN_REVIEW: [1, 2], board.STAGING: [],
            board.AUTO_REVIEW: [dict(number=7, head=H, item='I7')]}
    board_read(cols)
    why = 'Linux GitHub Linux rs tests=skipped, Linux mna tests=skipped'
    rows = [r if not r[0].startswith('5 ') else ('5 CI green (Linux)', False, why) for r in GOOD_ROWS]
    g = Gate(cols, details={7: codex_pr()}, rows=rows)
    out, calls = run(g)
    assert calls == [] and g.moves == [] and waits()
    assert out[0] == ('#7 5 Linux CI: Linux tests skipped, not a pass: Linux rs tests, Linux mna tests '
                      '(no real run on this head); the Merging place runs them')
    assert all('CI green' not in line for line in out)
    assert out[-1] == f"MinBot-pass #7 at {H[:8]}: waits in Auto Review for the Merging place"


def test_skipped_linux_tests_still_fail_the_minbot_check_in_ready(monkeypatch, events):
    """tangentswarm #412: a Ready PR has been through the Merging place, so skipped Linux runs
    on its head are not a pass there (tangentswarm #203). The note says so in plain words."""
    why = 'Linux GitHub Linux rs tests=skipped, Linux mna tests=skipped'
    rows = [r if not r[0].startswith('5 ') else ('5 CI green (Linux)', False, why) for r in GOOD_ROWS]
    cols = {board.READY: [dict(number=7, head=H, item='I7')]}
    g, out, calls, queued = one(cols, {7: codex_pr()}, monkeypatch, rows=rows)
    assert g.moves == [] and queued == [] and not waits()
    assert ('no MinBot pass on aaaaaaaa: 5 Linux CI: Linux tests skipped, not a pass: '
            'Linux rs tests, Linux mna tests (no real run on this head)') in out[-1]


@pytest.mark.parametrize('why, want', [
    ('Linux GitHub Linux rs tests=skipped, Linux mna tests=skipped',
     'Linux tests skipped, not a pass: Linux rs tests, Linux mna tests (no real run on this head)'),
    ('Linux GitHub Linux rs tests=failure, Linux mna tests=SKIPPED',
     'Linux tests not green: Linux rs tests=failure; Linux tests skipped, not a pass: Linux mna tests '
     '(no real run on this head)'),
    ('Linux GitHub Linux mna tests=skipped; other GitHub failures: [x]',
     'Linux tests skipped, not a pass: Linux mna tests (no real run on this head); other GitHub failures: [x]'),
    ('no Linux GitHub checks on this exact head',
     'Linux tests did not run: no Linux mna or rs run on this exact head'),
    ('Linux GitHub Linux rs tests=failure', 'Linux GitHub Linux rs tests=failure'),
    ('Linux GitHub Linux rs tests=in_progress', 'Linux GitHub Linux rs tests=in_progress'),
    ('CI PR merged: missing Linux rs checks on this exact head', 'CI PR merged: missing Linux rs checks on this exact head'),
    ('', ''), (None, ''),
])
def test_plain_linux_why(why, want):
    assert A.plain_linux_why(why) == want


def test_row_text_names_row_5_without_green_and_keeps_other_rows():
    assert A.row_text('5 CI green (Linux)', 'Linux GitHub Linux rs tests=skipped').startswith(
        '5 Linux CI: Linux tests skipped, not a pass: Linux rs tests')
    assert A.row_text('2 mergeable onto main ', 'x' * 200) == '2 mergeable onto main: ' + 'x' * 80
    assert A.row_text('3 Codex clean on head', None) == '3 Codex clean on head: '


def test_a_failed_job_on_the_head_blocks_the_minbot_pass_and_says_why(board_read, monkeypatch):
    """tangentswarm #30, platform #516: "Linux mna tests" failed at 10:17 PM ET, and a MinBot
    pass at 10:20 PM ET still claimed "CI green (5 checks)"."""
    cols = {board.HUMAN_REVIEW: [1, 2], board.STAGING: [],
            board.AUTO_REVIEW: [dict(number=7, head=H, item='I7')]}
    board_read(cols)
    runs = [{'name': 'Linux mna tests', 'status': 'completed', 'conclusion': 'failure'},
            {'name': 'Linux rs tests', 'status': 'completed', 'conclusion': 'success'},
            {'name': 'docs', 'status': 'completed', 'conclusion': 'skipped'}]
    monkeypatch.setattr(A, 'check_runs', lambda head, repo=None: runs)
    g = Gate(cols, details={7: codex_pr()})
    out, calls = run(g)
    assert g.moves == [] and len(calls) == 1
    assert calls[0][calls[0].index('--title') + 1] == 'MinBot check'  # not "MinBot pass"
    body = calls[0][calls[0].index('--body') + 1]
    assert body.startswith('CI is not green: "Linux mna tests" failure on this head.') and 'stays out of Ready' in body
    assert '#7 CI is not green' in out[0]
    _, again = run(g)
    assert again == []  # the check comment is posted once per head


def test_ci_problem_reads_every_job():
    ok = {'status': 'completed', 'conclusion': 'success', 'name': 'a'}
    assert A.ci_problem([ok, dict(ok, conclusion='skipped'), dict(ok, conclusion='neutral')]) is None
    assert A.ci_problem([ok, dict(ok, conclusion='cancelled', name='b')]) == 'CI is not green: "b" cancelled on this head'
    assert A.ci_problem([ok, {'status': 'in_progress', 'name': 'c'}]) == 'CI is still running: "c"'


def test_nothing_to_do_is_one_line(board_read):
    cols = {board.HUMAN_REVIEW: [1, 2], board.STAGING: [],
            board.AUTO_REVIEW: [dict(number=7, head=H, item='I7'), dict(number=8, head=H, item='I8')]}
    board_read(cols)
    cols[board.AUTO_REVIEW].append(dict(number=9, head=H, item='I9'))
    g = Gate(cols, details={7: codex_pr(comments=[]), 8: codex_pr(draft=True, n=8),
                            9: dict(codex_pr(n=9), body='## Questions for Michal\n1. which one?')})
    g['fetch'] = lambda n, refresh=False: pytest.fail('a skipped PR must not get the full read')
    out, calls = run(g)
    assert len(out) == 1 and calls == []
    assert out[0] == (f"nothing to do: Auto Review: #7 not Codex-clean on {H[:8]}, #8 draft, "
                      "#9 the PR body has an open question for Michal")


# --- --cascade: the drain loop -------------------------------------------------------

def test_cascade_reruns_until_no_flag_is_left(tmp_path):
    flag, lock = tmp_path / 'rerun', tmp_path / 'lock'
    runs, out = [], []

    def body():  # two events arrive during the first pass, one during the second
        runs.append(1)
        if len(runs) < 3:
            A.flag_rerun(flag)
    assert A.run_locked(body, flag=flag, lock=lock, out=out.append, env={}) == 0
    assert len(runs) == 3 and not flag.exists()
    assert out == ['rerun flag found: cascade pass 2', 'rerun flag found: cascade pass 3']


def test_a_busy_caller_flags_queues_and_exits(tmp_path):
    import fcntl
    flag, lock = tmp_path / 'rerun', tmp_path / 'lock'
    out, queued = [], []
    with open(lock, 'a') as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        rc = A.run_locked(lambda: pytest.fail('busy: must not run'), flag=flag, lock=lock, out=out.append,
                          env={}, enqueue=lambda: queued.append(1) or 'queued for swarm-promoted')
    assert rc == 0 and flag.exists() and queued == [1]
    assert out[0].startswith('busy: ') and 'rerun flag set' in out[0]
    # the holder (here: the next run) drains the flag
    runs = []
    A.run_locked(lambda: runs.append(1), flag=flag, lock=lock, out=out.append, env={}, if_flagged=True)
    assert runs == [1] and not flag.exists()


def test_if_flagged_without_a_flag_does_nothing(tmp_path):
    out = []
    A.run_locked(lambda: pytest.fail('no flag: must not run'), flag=tmp_path / 'rerun', lock=tmp_path / 'lock',
                 out=out.append, env={}, if_flagged=True)
    assert out == ['no rerun flag: nothing to do']


def test_the_drain_loop_stops_after_max_passes(tmp_path):
    flag, runs, out = tmp_path / 'rerun', [], []
    A.run_locked(lambda: runs.append(1) or A.flag_rerun(flag), flag=flag, lock=tmp_path / 'lock',
                 out=out.append, env={}, max_passes=4)
    assert len(runs) == 4 and flag.exists() and out[-1].startswith('stopped after 4 cascade passes')


def test_a_flag_after_the_release_takes_the_lock_again(tmp_path, monkeypatch):
    """The race: a caller writes the flag, finds the lock busy and exits, and the holder had
    already looked. The holder looks again after the release."""
    flag, runs = tmp_path / 'rerun', []
    real = A.gatelock.gate_lock
    import contextlib

    @contextlib.contextmanager
    def lock_then_late_flag(*a, **kw):
        with real(*a, **kw):
            yield
            if len(runs) == 1:
                A.flag_rerun(flag)  # written after the inner look, before the release
    monkeypatch.setattr(A.gatelock, 'gate_lock', lock_then_late_flag)
    A.run_locked(lambda: runs.append(1), flag=flag, lock=tmp_path / 'lock', out=lambda s: None, env={})
    assert len(runs) == 2 and not flag.exists()


# --- --cascade: Staging and Ready limits ---------------------------------------------

def pr(n, col, **kw):
    return dict(dict(number=n, head=f'{n:040d}', item=f'I{n}', branch=f'b{n}', draft=False, rank=9,
                     col=col, state='OPEN', parked=False), **kw)


SITES3 = ('work', 'minavo', 'ptw')


class CascadeGate(dict):
    """served: {site key: static sha}; a sha in `has` contains the head."""
    def __init__(self, served_files=True, served=None, has=(), issues=()):
        super().__init__()
        from test_slots import board_items
        self['gql'] = lambda q, **v: board_items(issues)
        files = {'nodes': [{'path': 'web/a.ts' if served_files else 'README.md'}]}
        self.served = dict(served or {k: 'o' * 40 for k in SITES3})
        self.update(fetch=lambda n, refresh=False: {'number': n, 'files': files, 'headRefName': f'b{n}'},
                    ScratchRepo=Scratch, contains=lambda anc, desc: desc in has,
                    served_all=lambda: [(k, f'{k}.example', sha, None) for k, sha in self.served.items()])


def merge_fakes(monkeypatch, dirty=(), main_dirty=()):
    """Flow merge-tree checks without git: a Ready head n conflicts with origin/main when n is in
    main_dirty, and with every other base when n is in dirty."""
    from tangentswarm import flow as F
    monkeypatch.setattr(F.Flow, 'sha_of', staticmethod(lambda scratch, ref: ref))
    monkeypatch.setattr(F.Flow, 'fetch_work', lambda self, scratch: 'W' * 40)



def cascade(monkeypatch, tmp_path, cols, g, dry=True):
    """The signal step of a cascade on cols (tangentswarm #381: there is no fill any more).
    A test that names no Human Review gets a full one (#901, #902)."""
    from tangentswarm import flow as F
    if board.HUMAN_REVIEW not in cols:
        cols = dict(cols, **{board.HUMAN_REVIEW: [pr(n, board.HUMAN_REVIEW) for n in (901, 902)]})
    monkeypatch.setattr(F.Flow, 'columns', lambda self: ({}, {k: list(v) for k, v in cols.items()}))
    out = []
    c = A.Cascade(g=g, dry_run=dry, out=out.append, sleep=lambda s: None)
    c.signal(cols)
    return out


def test_empty_ready_starts_coders_on_active_issues(monkeypatch, tmp_path):
    from tangentswarm import slots
    # tangentswarm #321: Ready is short, so NEW_SLOTS_SHORT Claudes start; one issue more waits
    k = min(slots.NEW_SLOTS_SHORT, slots.MAX_CLAUDES)
    issues = list(range(40, 40 + slots.NEW_SLOTS_SHORT + 1))
    cols = {board.STAGING: [pr(1, board.STAGING)], board.HUMAN_REVIEW: []}
    g = CascadeGate(issues=[(n, board.BACKLOG) for n in issues])
    out = cascade(monkeypatch, tmp_path, cols, g)
    picked = issues[:k]
    assert out == [f"START_CLAUDE n={k} issues={','.join(f'#{n}' for n in picked)} "
                                    f"new=0/{slots.NEW_SLOTS_SHORT} rework=0/{slots.REWORK_SLOTS} "
                                    f"ready=0/{A.READY_TARGET} backlog_without_pr={len(issues)} "
                                    f"claudes=0/{slots.MAX_CLAUDES} launching=0 unstarted=0 keys="
                                    + ';'.join(f'#{n}=(ft:no,due:none,n:{n})' for n in picked),
                                    *[f'launch: would queue #{n} (issue {n})' for n in picked]]


def test_start_claude_also_when_ready_is_full(monkeypatch, tmp_path):
    """(c) Not only when Ready is short: Ready is the buffer, new work never stops."""
    from tangentswarm import slots
    rt = A.READY_TARGET  # tangentswarm #321: one PR over the configured target
    monkeypatch.setattr(slots, 'NEW_SLOTS', 3)  # Ready full: room for both issues, set here (Codex on #338)
    cols = {board.READY: [pr(n, board.READY) for n in range(10, 11 + rt)]}
    out = cascade(monkeypatch, tmp_path, cols, CascadeGate(issues=[(50, board.BACKLOG), (51, board.BACKLOG)]))
    assert out[-3] == (f'START_CLAUDE n=2 issues=#50,#51 new=0/{slots.NEW_SLOTS} rework=0/{slots.REWORK_SLOTS} '
                       f'ready={rt + 1}/{rt} backlog_without_pr=2 claudes=0/{slots.MAX_CLAUDES} launching=0 '
                       'unstarted=0 keys=#50=(ft:no,due:none,n:50);#51=(ft:no,due:none,n:51)')
    assert out[-2:] == ['launch: would queue #50 (issue 50)', 'launch: would queue #51 (issue 51)']


def live(monkeypatch, tmp_path, g, advance=None, ready=(9,), staging=(1,), hr=(901, 902)):
    """A live fill: Flow.pull_batch merges the clean Ready PRs into work ('w'*40) in one push.
    Returns (out, gated PRs, seconds slept, board)."""
    from tangentswarm import flow as F
    gated = []

    def batch(self, prs, c, scratch, room):
        got = c[board.READY][:room]
        F.save_pulls(F.load_pulls() + [dict(pr=p['number'], head=p['head'], branch=f"b{p['number']}", item='I',
                                            work='w' * 40, started=0) for p in got])
        return got

    def adv(self, d, prs, scratch, served=False):
        gated.append(d['pr'])
        F.drop_pull(d['pr'])  # hr-gate --apply moved it
        c[board.READY] = [q for q in c[board.READY] if q['number'] != d['pr']]
        c[board.STAGING].append(pr(d['pr'], board.STAGING))
        self.change(f"#{d['pr']} hr-gate --apply: moved")
    c = {board.STAGING: [pr(n, board.STAGING) for n in staging], board.READY: [pr(n, board.READY) for n in ready],
         board.HUMAN_REVIEW: [pr(n, board.HUMAN_REVIEW) for n in hr]}
    monkeypatch.setattr(F, 'STATE', tmp_path / 'pull.json')
    merge_fakes(monkeypatch)
    monkeypatch.setattr(F.Flow, 'pull_batch', batch)
    monkeypatch.setattr(F.Flow, 'premerge', lambda self, cols, scratch: {})  # tested in test_flow
    monkeypatch.setattr(F.Flow, 'advance', advance or adv)
    monkeypatch.setattr(F.Flow, 'columns', lambda self: ({}, c))
    out, slept = [], []
    A.Cascade(g=g, dry_run=False, out=out.append, sleep=slept.append).fill()
    return out, gated, sum(slept), c


W, O = 'w' * 40, 'o' * 40
# --- --cascade: run budget, timeouts, clean stop (7:02 PM ET tick ran past 600 s, no output) ---

def test_a_timeout_keeps_the_rerun_flag_and_releases_the_lock(tmp_path):
    flag, lock, out = tmp_path / 'rerun', tmp_path / 'lock', []

    def body():
        raise A.CascadeTimeout('run budget used up')
    rc = A.run_locked(body, flag=flag, lock=lock, out=out.append, env={})
    assert rc == A.EXIT_TIMEOUT and flag.exists()
    assert out[-1] == 'stopped: CascadeTimeout: run budget used up; lock released, rerun flag kept'
    assert not A.gatelock.is_busy(lock)


def test_an_error_keeps_the_rerun_flag_releases_the_lock_and_raises(tmp_path):
    flag, lock, out = tmp_path / 'rerun', tmp_path / 'lock', []

    def body():
        raise RuntimeError('gh api graphql: rate limit')
    with pytest.raises(RuntimeError):
        A.run_locked(body, flag=flag, lock=lock, out=out.append, env={})
    assert flag.exists() and not A.gatelock.is_busy(lock) and 'rerun flag kept' in out[-1]


def test_the_watchdog_turns_sigterm_and_the_alarm_into_a_timeout(tmp_path):
    import os
    import signal
    old = signal.getsignal(signal.SIGALRM), signal.getsignal(signal.SIGTERM)
    try:
        A.watchdog(budget=0)
        with pytest.raises(A.CascadeTimeout, match='signal'):
            os.kill(os.getpid(), signal.SIGTERM)
        with pytest.raises(A.CascadeTimeout, match='budget'):
            signal.raise_signal(signal.SIGALRM)
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old[0])
        signal.signal(signal.SIGTERM, old[1])


def test_progress_lines_carry_a_time_and_go_to_the_log(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(A, 'CASCADE_LOG', tmp_path / 'cascade.log')
    A._say('gate: hr-gate on #9')
    printed = capsys.readouterr().out
    import re
    assert re.fullmatch(r'\d\d:\d\d:\d\d gate: hr-gate on #9\n', printed)
    assert (tmp_path / 'cascade.log').read_text().endswith(printed)


def test_the_deadline_is_per_process_not_per_pass(monkeypatch):
    import signal
    import time
    old = signal.getsignal(signal.SIGALRM), signal.getsignal(signal.SIGTERM)
    try:
        A.watchdog(budget=500)
        first = A.Cascade(g=CascadeGate()).deadline
        assert abs(first - (time.monotonic() + 500)) < 5
        assert A.Cascade(g=CascadeGate()).deadline == first  # a rerun pass keeps the same deadline
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old[0])
        signal.signal(signal.SIGTERM, old[1])
        monkeypatch.setattr(A, 'DEADLINE', None)


def test_codex_clean_on_the_head_outweighs_an_open_thread_from_an_older_head():
    """MethBot 2026-11-15: the worker pushed the fix but did not resolve the thread."""
    head, old = 'a' * 40, 'b' * 40

    def thread(commit, tid='T1'):
        return {'id': tid, 'isResolved': False, 'isOutdated': False,
                'comments': {'nodes': [{'author': {'login': 'chatgpt-codex-connector'},
                                        'originalCommit': {'oid': commit} if commit else None}]}}
    receipt = {'author': {'login': 'chatgpt-codex-connector'},
               'body': f"Reviewed commit: {head[:8]} Didn't find any major issues."}
    pr = {'headRefOid': head, 'comments': {'nodes': [receipt]}, 'reviews': {'nodes': []},
          'reviewThreads': {'nodes': [thread(old)]}}
    assert A.codex_clean(pr) and A.addressed_threads(pr) == ['T1']
    pr['reviewThreads']['nodes'] = [thread(head)]
    assert not A.codex_clean(pr) and A.addressed_threads(pr) == []  # a thread on the head blocks
    pr['reviewThreads']['nodes'] = [thread(None)]
    assert not A.codex_clean(pr)  # unknown commit: counts as on the head
    pr['reviewThreads']['nodes'] = [thread(old)]
    pr['comments']['nodes'] = []
    assert not A.codex_clean(pr)  # no clean Codex result on the head yet


def test_the_minbot_pass_resolves_the_addressed_threads(monkeypatch):
    out, mutations = [], []
    adv = A.Advance(g={'gql': lambda q, **v: mutations.append((q.split('(')[0], v['id']))}, out=out.append,
                    minbot=lambda *a: None)
    pr = {'headRefOid': 'a' * 40, 'reviews': {'nodes': [{'author': {'login': 'chatgpt-codex-connector'},
                                                          'commit': {'oid': 'a' * 40}, 'comments': {'totalCount': 0}}]},
          'comments': {'nodes': []},
          'reviewThreads': {'nodes': [{'id': 'T9', 'isResolved': False, 'isOutdated': False,
                                       'comments': {'nodes': [{'author': {'login': 'chatgpt-codex-connector'},
                                                               'originalCommit': {'oid': 'b' * 40}}]}}]}}
    adv.resolve_addressed(7, pr)
    assert mutations == [('mutation', 'T9')] and out == ['#7 resolved 1 addressed Codex thread(s) from an older head']


def test_a_live_signal_queues_the_launches_and_respects_the_claude_cap(monkeypatch, tmp_path):
    """MethBot 2026-11-15 3:35 AM ET: START_CLAUDE named issues seven times; none started.
    tangentswarm #44: capacity is live state: running Claudes, launch and start requests in
    the spool, and the worker memory; never reservations or a held list."""
    from tangentswarm import launches, slots, spool
    g = CascadeGate(issues=[(n, board.BACKLOG) for n in (40, 41, 42, 43)])
    out = []
    c = A.Cascade(g=g, dry_run=False, out=out.append)
    cap = slots.MAX_CLAUDES  # tangentswarm #321: counts are in terms of the configured cap
    monkeypatch.setattr(slots, 'NEW_SLOTS_SHORT', 4)  # Ready is short: 4 new-work slots, set here
    monkeypatch.setattr(slots, 'live_claudes', lambda: cap - 2)  # 2 under the cap
    c.signal({})
    reqs = sorted(json.loads(p.read_text())['issue'] for p in spool.SPOOL.glob('*.req.json'))
    assert reqs == [40, 41]
    assert out[-1] == 'launch: queued #40, #41 for swarm-promoted (branch, draft PR, brief, worker)'
    assert slots.load()['named'] == {}  # named only once a draft PR exists
    out.clear()
    c.signal({})  # the 2 launch requests in the spool are 2 Claudes about to start
    assert not any(l.startswith('START_CLAUDE') for l in out) and 'launching=2' in out[-1], out
    monkeypatch.setattr(slots, 'live_claudes', lambda: cap - 4)
    out.clear()
    c.signal({})  # room again: the picker skips the issues being launched
    assert any(l.startswith('START_CLAUDE n=2 issues=#42,#43') for l in out), out
    for p in spool.SPOOL.glob('*.req.json'):
        p.unlink()  # the launches ended
    slots.save(dict(slots.load(), launching={}))
    monkeypatch.setattr(slots, 'worker_memory', lambda: dict(current=4500 * 1024 ** 2, high=4608 * 1024 ** 2,
                                                             max=5120 * 1024 ** 2, avail=4 * 1024 ** 3))
    out.clear()
    c.signal({})  # the worker memory holds starts: no launch, read live
    assert any('no capacity: worker memory holds starts' in l for l in out), out
    monkeypatch.setattr(slots, 'worker_memory', lambda: None)
    monkeypatch.setattr(slots, 'live_claudes', lambda: cap)
    out.clear()
    c.signal({})
    assert any(f'no capacity: {cap} Claudes run or start (cap {cap})' in l for l in out), out


def test_no_minbot_pass_while_the_pr_has_an_open_question_for_michal():
    """platform #541 (2026-11-15): the MinBot pass moved a PR to Ready while its worker waited
    for Michal's decision."""
    from tangentswarm.stophook import QUESTION_MARK
    assert A.open_question({'body': '## Question for Michal\nOld or new colors?'}) == \
        'the PR body has an open question for Michal'
    issue = {'number': 419, 'comments': {'nodes': [{'body': QUESTION_MARK + '\nQuestion from the worker'}]}}
    assert A.open_question({'body': '', 'closingIssuesReferences': {'nodes': [issue]}}) == \
        'issue #419 has an unanswered question for Michal'
    answered = {'number': 419, 'comments': {'nodes': [{'body': 'Use the new colors.'}]}}  # Michal replied last
    assert A.open_question({'body': 'Fixes #419', 'closingIssuesReferences': {'nodes': [answered]}}) is None



def test_an_answer_on_the_pr_answers_the_issue_question_too():
    """tangentswarm #156: the question goes on the PR and the issue; Michal may answer on either.
    Codex on PR #159: only an answer after the open issue question counts."""
    from tangentswarm.stophook import QUESTION_MARK
    issue = {'number': 419, 'comments': {'nodes': [{'body': QUESTION_MARK + '\nQ2', 'createdAt': '2026-11-20T10:00:00Z'}]}}

    def c(body, at, who='tangentstorm'):
        return {'author': {'login': who}, 'body': body, 'createdAt': at}
    q2 = c(QUESTION_MARK + '\nQ2', '2026-11-20T10:00:01Z')
    pr = {'body': 'Fixes #419', 'closingIssuesReferences': {'nodes': [issue]}, 'comments': {'nodes': [q2]}}
    held = 'issue #419 has an unanswered question for Michal'
    assert A.open_question(pr) == held
    for not_an_answer in (c('Codex Review: x', '2026-11-20T11:00:00Z', 'chatgpt-codex-connector'),
                          c('@codex review', '2026-11-20T11:00:00Z'), c('hello', '2026-11-20T11:00:00Z', 'tangent-minbot'),
                          c('MERGE-READY abc', '2026-11-20T11:00:00Z'),
                          c('Preview deployment succeeded.', '2026-11-20T11:00:00Z', 'github-actions'),  # Codex on PR #159
                          c('Deployed.', '2026-11-20T11:00:00Z', 'vercel[bot]'), c('+1', '2026-11-20T11:00:00Z', 'someone')):
        pr['comments']['nodes'] = [q2, not_an_answer]
        assert A.open_question(pr) == held, not_an_answer
    pr['comments']['nodes'] = [q2, c('Use the new colors.', '2026-11-20T11:00:00Z')]
    assert A.open_question(pr) is None
    # an old question and its answer on the PR; the new question reached only the issue (the PR post failed)
    pr['comments']['nodes'] = [c(QUESTION_MARK + '\nQ1', '2026-11-19T09:00:00Z'), c('Port 80.', '2026-11-19T12:00:00Z')]
    assert A.open_question(pr) == held
    # the PR question is newer than its answer: still open
    pr['comments']['nodes'] = [c('old note', '2026-11-20T11:00:00Z'), c(QUESTION_MARK + '\nQ3', '2026-11-20T12:00:00Z')]
    assert A.open_question(pr) == held
    # an issue comment without its time (an old read): the hold stays
    del issue['comments']['nodes'][0]['createdAt']
    pr['comments']['nodes'] = [q2, c('Use the new colors.', '2026-11-20T11:00:00Z')]
    assert A.open_question(pr) == held
    assert 'comments(last:1){nodes{body createdAt}}' in A.CODEX_FIELDS


class QuestionRead:
    """tangentswarm #1053: the ANSWERED_Q read of PR 7 and its older comment pages."""

    def __init__(self, comments, issue, fail=None, heads=()):
        self.comments, self.issue, self.fail, self.heads, self.pages = comments, issue, fail, list(heads), 0

    def __call__(self, q, **v):
        m = re.search(r' comments\(last:(\d+)(?:,before:"c(\d+)")?', q)
        end = len(self.comments) if m.group(2) is None else int(m.group(2))
        start = max(0, end - int(m.group(1)))
        pr = {'body': 'Closes #70', 'headRefOid': 'a' * 40, 'comments': {
            'nodes': self.comments[start:end], 'pageInfo': {'hasPreviousPage': start > 0, 'startCursor': f'c{start}'}}}
        if m.group(2) is None:
            pr['closingIssuesReferences'] = {'nodes': [{'number': 70, 'comments': {'nodes': self.issue}}]}
            return {'repository': {'pullRequest': pr}}
        self.pages += 1
        if self.fail:
            raise self.fail
        return {'repository': {'p': dict(pr, headRefOid=self.heads.pop(0) if self.heads else 'a' * 40)}}


def _said(body, minute, who='tangentstorm'):
    return {'author': {'login': who}, 'body': body, 'createdAt': f'2026-12-08T{20 + minute // 60}:{minute % 60:02}:00Z'}


def _question_read(*comments, asked=True, **kw):
    """Comments, then more notes than one read has; the issue has a question at minute 0."""
    from tangentswarm.stophook import QUESTION_MARK
    window = int(re.search(r'comments\(last:(\d+)\)', A.ANSWERED_Q).group(1))
    notes = [_said('a note', 20 + k, 'github-actions') for k in range(window)]
    return QuestionRead(list(comments) + notes, [_said(QUESTION_MARK if asked else 'hello', 0)], **kw)


def test_the_fresh_question_read_finds_an_answer_older_than_its_window():
    gql = _question_read(_said('Use A.', 5))
    assert A.read_answered(gql, 7) == (True, 'answered by tangentstorm at 2026-12-08T20:05:00Z') and gql.pages == 1
    assert A.read_answered(_question_read(_said('+1', 5, 'someone')), 7)[0] is False


def test_the_fresh_question_read_finds_a_newer_question_older_than_its_window():
    from tangentswarm.stophook import QUESTION_MARK
    gql = _question_read(_said('Use A.', 5), _said(QUESTION_MARK, 10))
    assert A.latest_question(A.read_question_pr(gql, 7)) == '2026-12-08T20:10:00Z'
    assert A.read_answered(gql, 7)[0] is False


def test_the_fresh_question_read_without_a_question_reads_no_page():
    gql = _question_read(_said('Use A.', 5), asked=False)
    assert A.read_answered(gql, 7)[0] is False and gql.pages == 0


def test_the_fresh_question_read_fails_when_a_page_fails():
    """stophook.release_answered then keeps the card held, and the next Stop tries again."""
    with pytest.raises(RuntimeError, match='HTTP 502'):
        A.read_answered(_question_read(_said('Use A.', 5), fail=RuntimeError('HTTP 502')), 7)


def test_the_fresh_question_read_starts_again_when_the_head_moves():
    assert A.read_answered(_question_read(_said('Use A.', 5), heads=['b' * 40]), 7)[0] is True
    with pytest.raises(RuntimeError, match='head kept moving'):
        A.read_answered(_question_read(_said('Use A.', 5), heads=['b' * 40] * A.READ_TRIES), 7)


def test_a_minbot_pass_from_green_ci_queues_a_cascade(board_read, monkeypatch):
    """Codex on PR #26: a CI-driven pass moved the PR to Ready and nothing restocked Staging."""
    cols = {board.HUMAN_REVIEW: [1, 2], board.STAGING: [],
            board.AUTO_REVIEW: [dict(number=7, head=H, item='I7')]}
    board_read(cols)
    queued = []
    monkeypatch.setattr(A, 'queue_cascade', lambda qdir=None: queued.append(1) or 'queued')
    monkeypatch.setattr('tangentswarm.promoted.read_columns', lambda gql, max_age=0: cols)
    out, calls = [], []
    adv = A.Advance(g=Gate(cols, details={7: codex_pr()}), out=out.append, minbot=lambda *a: calls.append(a))
    adv.minbot_one(7)
    assert queued == [1] and A.RERUN.exists() and 'waits for the Merging place: cascade queued' in out[-1]


# --- tangentswarm #154: one MinBot check for the MinBot step and hr-gate condition 4 ---

def test_minbot_check_names_the_first_fact_that_fails(monkeypatch):
    red = [{'name': 'Linux mna tests', 'status': 'completed', 'conclusion': 'failure'}]
    thread = {'isResolved': False, 'isOutdated': False,
              'comments': {'nodes': [{'author': {'login': 'chatgpt-codex-connector[bot]'}, 'originalCommit': {'oid': H}}]}}
    assert A.minbot_check(codex_pr(), H) is None
    assert A.minbot_check(codex_pr(), 'b' * 40)[0] == 'head'
    assert A.minbot_check(codex_pr(draft=True), H)[0] == 'draft'
    assert A.minbot_check(dict(codex_pr(), body='Questions for Michal: which?'), H)[0] == 'question'
    assert A.minbot_check(dict(codex_pr(threads=[thread]), mergeable='CONFLICTING'), H)[0] == 'conflict'
    assert A.minbot_check(codex_pr(threads=[thread]), H)[0] == 'threads'
    assert A.minbot_check(codex_pr(comments=[]), H)[0] == 'codex'
    assert A.minbot_check(codex_pr(), H, runs=lambda h, repo: red) == ('ci', 'CI is not green: "Linux mna tests" failure on this head')
    seen = []
    A.minbot_check(codex_pr(), H, repo='tangentcode/tangentswarm', runs=lambda h, repo: seen.append((h, repo)) or [])
    assert seen == [(H, 'tangentcode/tangentswarm')]


@pytest.fixture
def events(monkeypatch):
    rows = []
    from tangentswarm import eventdb
    monkeypatch.setattr(eventdb, 'log_event', lambda event, **k: rows.append(dict(k, event=event)))
    return rows


def one(cols, details, monkeypatch, dry=False, rows=None):
    monkeypatch.setattr('tangentswarm.promoted.read_columns', lambda gql, max_age=0: cols)
    queued = []
    monkeypatch.setattr(A, 'queue_cascade', lambda qdir=None: queued.append(1) or 'queued')
    out, calls = [], []
    g = Gate(cols, details=details, rows=rows)
    g.mutations = []
    gql = g['gql']
    g['gql'] = lambda q, **v: g.mutations.append(v) if q.startswith('mutation') else gql(q, **v)
    adv = A.Advance(g=g, dry_run=dry, out=out.append, minbot=lambda *a: calls.append(a))
    assert adv.minbot_one(7) == 0
    return g, out, calls, queued


def test_a_ready_fix_in_place_passes_the_minbot_check_and_stays_in_ready(monkeypatch, events):
    """platform #613 (head f89bf1d8): fixed in place in Ready, Codex clean, CI green. The
    check used to return early ("not in Auto Review") with no event row."""
    old = {'id': 'OLD', 'isResolved': False, 'isOutdated': False,
           'comments': {'nodes': [{'author': {'login': 'chatgpt-codex-connector[bot]'}, 'originalCommit': {'oid': 'b' * 40}}]}}
    cols = {board.READY: [dict(number=7, head='c' * 40, item='I7')]}  # a stale board head: the read wins
    g, out, calls, queued = one(cols, {7: codex_pr(threads=[old])}, monkeypatch)
    assert g.moves == [] and calls == [] and queued == [1]
    assert g.mutations == [{'id': 'OLD'}]  # the addressed thread from the older head
    assert f"passed the MinBot check of #7 at {H[:8]}: the card stays in Ready" in out
    assert [(r['event'], r['action'], r['notes']) for r in events] == [
        ('minbot-check', 'pass', [f'Ready at {H[:8]}: stays in Ready'])]


def test_a_ready_head_with_a_red_job_gets_no_pass_and_one_check_comment(monkeypatch, events):
    monkeypatch.setattr(A, 'check_runs', lambda head, repo=None: [
        {'name': 'Linux rs tests', 'status': 'completed', 'conclusion': 'failure'}])
    cols = {board.READY: [dict(number=7, head=H, item='I7')]}
    g, out, calls, queued = one(cols, {7: codex_pr()}, monkeypatch)
    assert g.moves == [] and queued == [] and len(calls) == 1
    assert calls[0][calls[0].index('--title') + 1] == 'MinBot check'
    assert out == [f'#7 in Ready: no MinBot pass on {H[:8]}: CI is not green: "Linux rs tests" failure on this head']
    assert [(r['action'], r['notes'][0][:30]) for r in events] == [('no pass', 'Ready: CI is not green: "Linux')]


def test_a_ready_head_with_an_open_thread_or_a_failed_gate_row_gets_no_pass(monkeypatch, events):
    thread = {'id': 'T', 'isResolved': False, 'isOutdated': False,
              'comments': {'nodes': [{'author': {'login': 'chatgpt-codex-connector[bot]'}, 'originalCommit': {'oid': H}}]}}
    cols = {board.READY: [dict(number=7, head=H, item='I7')]}
    g, out, calls, queued = one(cols, {7: codex_pr(threads=[thread])}, monkeypatch)
    assert g.moves == [] and calls == [] and queued == [] and g.mutations == []
    assert 'has 1 open Codex thread(s)' in out[0] and events[0]['action'] == 'no pass'
    monkeypatch.setattr(Gate, '__init__', lambda self, cols, details=None, rows=None, _i=Gate.__init__: _i(
        self, cols, details, [r if not r[0].startswith('2 ') else ('2 mergeable onto main', False, 'CONFLICTS') for r in GOOD_ROWS]))
    g, out, calls, queued = one(cols, {7: codex_pr()}, monkeypatch)
    assert queued == [] and '2 mergeable onto main: CONFLICTS' in out[0]


def test_a_card_in_another_column_writes_a_skip_row(monkeypatch, events):
    g, out, calls, queued = one({board.STAGING: [dict(number=7, head=H, item='I7')]}, {7: codex_pr()}, monkeypatch)
    assert out == ['#7 is not in Auto Review or Ready: no MinBot check'] and queued == []
    assert [(r['event'], r['action']) for r in events] == [('minbot-check', 'skip')]


def test_a_ready_dry_run_changes_nothing(monkeypatch, events):
    g, out, calls, queued = one({board.READY: [dict(number=7, head=H, item='I7')]}, {7: codex_pr()}, monkeypatch, dry=True)
    assert g.moves == [] and calls == [] and queued == [] and events == []
    assert out == [f"would pass the MinBot check of #7 at {H[:8]}: the card stays in Ready"]


# --- tangentswarm #102: Auto Review PRs held by a Codex thread or a conflict go back to rework ---

CODEX = {'login': 'chatgpt-codex-connector[bot]'}


def head_thread(commit=H, outdated=False, body='P1: the retry drops the last page', path='api/x.py', tid='T1'):
    return {'id': tid, 'isResolved': False, 'isOutdated': outdated,
            'comments': {'nodes': [{'author': CODEX, 'originalCommit': {'oid': commit}, 'path': path, 'body': body}]}}


class Seen(list):
    pass


@pytest.fixture
def revives(monkeypatch):
    """slots.revive stand-in: records (n, text, kwargs) and returns the next rc (default 0)."""
    from tangentswarm import slots
    seen, rcs = Seen(), []

    def fake(n, text, out=print, **k):
        seen.append((n, text, k))
        rc = rcs.pop(0) if rcs else 0
        out({0: f'sent to #{n}', 3: 'held: the 3 rework slots are in use', 1: 'refused: worktree is gone'}[rc])
        return rc
    monkeypatch.setattr(slots, 'revive', fake)
    seen.rcs = rcs
    return seen


@pytest.fixture
def ar7(board_read):
    cols = {board.HUMAN_REVIEW: [1, 2], board.STAGING: [],
            board.AUTO_REVIEW: [dict(number=7, head=H, item='I7')]}
    board_read(cols)
    return cols


def test_an_open_codex_thread_on_the_head_sends_the_pr_back_to_rework(ar7, revives, monkeypatch):
    """methodology #106: platform #528 had an open Codex P2 thread on its head and a later clean
    receipt on the same head; it sat in Auto Review for hours."""
    g = Gate(ar7, details={7: codex_pr(threads=[head_thread()])})  # the clean receipt is there too
    g['fetch'] = lambda n, refresh=False: pytest.fail('no full read for a PR that goes back to rework')
    out, calls = run(g)
    assert calls == [] and g.moves == [('I7', board.IN_PROGRESS)] and board.DRAFTED == [(7, A.REPO)]
    (n, text, kw), = revives
    assert n == 7 and kw.get('queue') is True
    assert 'open Codex thread(s) on your head' in text and '[api/x.py] P1: the retry drops the last page' in text
    assert 'ROOT-CAUSE RULE' in text
    assert f"NEEDS_REWORK #7 has 1 open Codex thread(s) on {H[:8]}: Auto Review -> In Progress, draft" in out
    from tangentswarm import moves
    assert 'Auto Review' in moves.LOG.read_text() and 'In Progress' in moves.LOG.read_text()


def test_a_conflict_with_main_sends_the_pr_back_to_rework(ar7, revives):
    """methodology #106: platform #539 was Codex-clean but CONFLICTING with main."""
    g = Gate(ar7, details={7: dict(codex_pr(), mergeable='CONFLICTING')})
    out, calls = run(g)
    assert g.moves == [('I7', board.IN_PROGRESS)] and board.DRAFTED == [(7, A.REPO)]
    (n, text, kw), = revives
    assert 'Merge origin/main and resolve the conflicts' in text and 'Do not rebase' in text
    assert out[-1].endswith('#7 conflicts with main (GitHub mergeable): sent back to rework')


def test_a_stacked_pr_sends_the_pr_back_to_rework(ar7, revives):
    """tangentswarm #164: platform #614 targeted main but was built on work (636 commits, 27
    its own). It goes back to rework with the two fixes, not to Ready."""
    from test_stacked import stack
    g = Gate(ar7, details={7: dict(codex_pr(), **stack(own=3, foreign=30, head=H))})
    g['fetch'] = lambda n, refresh=False: pytest.fail('no full read for a PR that goes back to rework')
    out, calls = run(g)
    assert g.moves == [('I7', board.IN_PROGRESS)] and board.DRAFTED == [(7, A.REPO)]
    (n, text, kw), = revives
    assert 'is stacked on unmerged work: 33 commits' in text and 'git cherry-pick' in text
    assert out[-1].endswith('#7 stacked on unmerged work: 33 commits against main, but only 3 are its own: '
                            'sent back to rework')


def test_a_held_revive_is_queued_and_the_card_still_moves(ar7, revives):
    revives.rcs.append(3)
    g = Gate(ar7, details={7: dict(codex_pr(), mergeable='CONFLICTING')})
    out, _ = run(g)
    assert g.moves == [('I7', board.IN_PROGRESS)]
    assert any('WAITING_FOR_CLAUDE: waiting for a Claude: the revive is queued' in line for line in out)
    assert revives[0][2] == {'queue': True}


def test_one_revive_per_head_and_reason(ar7, revives):
    """A failed card move is retried on the next check without a second feedback."""
    g = Gate(ar7, details={7: codex_pr(threads=[head_thread()])})
    run(g)
    run(g)
    assert len(revives) == 1 and g.moves == [('I7', board.IN_PROGRESS)] * 2


def test_no_worker_still_sends_the_card_to_in_progress_to_wait(ar7, revives, tmp_path):
    """tangentswarm #101 (drop parking): a conflicting Auto Review PR whose worktree is gone
    goes to In Progress anyway. Its relay is saved as the brief of a worker start, which the
    cascade's start retry runs when capacity frees."""
    from tangentswarm import slots
    revives.rcs.append(1)  # 'refused: worktree is gone'
    # Codex on PR #109: the board record has no branch; the start takes headRefName
    g = Gate(ar7, details={7: dict(codex_pr(), mergeable='CONFLICTING', headRefName='ptw/b7')})
    out, _ = run(g)
    assert g.moves == [('I7', board.IN_PROGRESS)] and board.DRAFTED == [(7, A.REPO)]
    assert any('WAITING_FOR_CLAUDE' in line and 'a worker start with the relay relay-7-conflict.md' in line
               for line in out)
    rec = slots.load()['unstarted']['7']
    assert rec['brief'] == str(tmp_path / 'relay-7-conflict.md') and rec['setup'] == 'done'
    assert rec['branch'] == 'ptw/b7' and 'headRefName' in A.CODEX_FIELDS
    assert 'merge origin/main' in (tmp_path / 'relay-7-conflict.md').read_text().lower()
    run(g)  # one revive per head and reason
    assert len(revives) == 1

def test_an_outdated_or_older_head_thread_is_no_rework(ar7, revives):
    """Only an open, not outdated thread on the head counts; an older-head thread with Codex
    clean on the head is resolved by the MinBot pass (addressed_threads)."""
    for t in (head_thread(outdated=True), head_thread(commit='b' * 40)):
        g = Gate(ar7, details={7: codex_pr(threads=[t])})
        out, _ = run(g)
        assert revives == [] and g.moves == [] and waits(), out
        from tangentswarm import stagingplace
        stagingplace.save({'current': None, 'waiting': {}})  # the next case checks again


def test_a_draft_or_an_open_question_is_no_rework(ar7, revives):
    for d in (codex_pr(draft=True, threads=[head_thread()]),
              dict(codex_pr(threads=[head_thread()]), body='Questions for Michal: which?')):
        g = Gate(ar7, details={7: d})
        run(g)
        assert revives == [] and g.moves == []


def test_a_dry_run_sends_nothing_back(ar7, revives):
    g = Gate(ar7, details={7: dict(codex_pr(), mergeable='CONFLICTING')})
    out, _ = run(g, dry=True)
    assert revives == [] and g.moves == [] and board.DRAFTED == []
    assert out[0].startswith('would send #7 back to rework (conflicts with main')


def test_the_cascade_sends_auto_review_prs_back_to_rework(ar7, revives):
    """The cascade checks every Auto Review PR, not only the one a Stop hook names."""
    ar7[board.AUTO_REVIEW].append(dict(number=8, head=H, item='I8'))
    ar7[board.AUTO_REVIEW].append(dict(number=9, head=H, item='I9'))
    g = Gate(ar7, details={7: codex_pr(threads=[head_thread()]), 8: codex_pr(n=8),
                           9: dict(codex_pr(n=9), mergeable='CONFLICTING')})
    out = []
    adv = A.Advance(g=g, out=out.append, minbot=lambda *a: pytest.fail('no MinBot pass in this step'))
    A.Cascade.auto_review(adv, ar7)
    assert [r[0] for r in revives] == [7, 9]
    assert g.moves == [('I7', board.IN_PROGRESS), ('I9', board.IN_PROGRESS)]


def test_the_cascade_runs_the_revive_queue_after_park(monkeypatch):
    """A park frees a rework slot: the queued revives run right after it, in the same pass."""
    from tangentswarm import slots
    order = []
    monkeypatch.setattr(slots, 'run_queued', lambda out=print, prs=None, dry=False: order.append(('queue', prs)))
    c = A.Cascade.__new__(A.Cascade)
    c.out, c.dry, c.prs, c.why, c.g = (lambda line: None), False, {7: {'state': 'OPEN'}}, [], {'gql': None}
    c.clock = lambda: 0
    monkeypatch.setattr(promoted, 'read_columns', lambda gql, max_age=None: {})
    for name in ('place', 'copy_fast_track', 'auto_review', 'park', 'sweep', 'flush', 'signal'):
        monkeypatch.setattr(A.Cascade, name, lambda self, *a, _n=name: order.append(_n) or True)
    monkeypatch.setattr(A.Cascade, 'columns', lambda self: order.append('columns') or ({}, {}))
    assert c._run(0) == 0
    assert order == ['place', 'columns', 'copy_fast_track', 'auto_review', 'park',
                     ('queue', {7: {'state': 'OPEN'}}), 'sweep', 'flush', 'signal']


def test_the_thread_feedback_fits_one_revive_line():
    from tangentswarm import slots
    threads = [head_thread(body='x' * 5000, tid=f'T{i}') for i in range(10)]
    text = A.thread_rework_text(7, H, threads)
    assert slots.one_line(text) and len(text) <= slots.FEEDBACK_MAX


def test_the_start_retry_starts_waiting_workers_in_pick_order():
    """tangentswarm #101: a conflicting PR with no worktree waits as an unstarted record; when
    capacity frees, the starts go in the shared pick order, not by record age."""
    a = A.Cascade.__new__(A.Cascade)
    out = []
    a.out, a.dry = out.append, True
    a.prs = {n: dict(number=n, state='OPEN', labels=[], closes=[]) for n in (5, 6)}
    a.prs[6].update(due='2026-11-20', milestone='m')
    unstarted = {'5': dict(branch='b5', at=1), '6': dict(branch='b6', at=2)}
    assert a.retry_starts(unstarted, 1) == 0
    assert out == ['start: would queue the worker start of #6 (b6)']


def test_an_auto_review_pr_with_no_branch_anywhere_keeps_its_feedback_queued(ar7, revives):
    """Codex on PR #109: no branch in the record or the read: no start on an empty branch.
    The feedback stays queued (with its relay), and the card still waits in In Progress."""
    from tangentswarm import slots
    revives.rcs.append(1)  # 'refused: worktree is gone'
    g = Gate(ar7, details={7: dict(codex_pr(), mergeable='CONFLICTING')})
    run(g)
    assert g.moves == [('I7', board.IN_PROGRESS)]
    assert slots.load()['unstarted'] == {} and slots.load()['queued']['7']['relay'].endswith('relay-7-conflict.md')


# -- tangentswarm #111: a merge checks only the top Ready PR ----------------------------------

# --- tangentswarm #185: resolve fixed Codex threads first; the cascade retries a failed check ---

def row3_counts_open_threads(g, d):
    """hr-gate row 3 as it is live: it fails on every open Codex thread, of any head."""
    def evaluate(pr, hr_peers=None, scratch=None):
        n = sum(1 for t in d['reviewThreads']['nodes'] if not t['isResolved'] and not t['isOutdated'])
        rows = [r if not r[0].startswith('3 ') else
                ('3 Codex clean on head', not n, f"0 Codex finding review(s) on head, {n} open Codex thread(s)")
                for r in GOOD_ROWS]
        return rows, {}
    gql = g['gql']

    def mutate(q, **v):
        if not q.startswith('mutation'):
            return gql(q, **v)
        g.mutations.append(v['id'])
        for t in d['reviewThreads']['nodes']:
            if t['id'] == v['id']:
                t['isResolved'] = True
    g.mutations = []
    g.update(evaluate=evaluate, gql=mutate)


def test_old_head_threads_and_a_clean_newer_head_receipt_pass_minbot(board_read):
    """platform #665: two P2 threads on the old head ef262593, fixed in b7cf09c8, Codex clean
    on b7cf09c8. hr-gate row 3 counted the 2 open threads, and the threads were resolved only
    after a pass, so the check could never pass."""
    cols = {board.HUMAN_REVIEW: [1, 2], board.STAGING: [],
            board.AUTO_REVIEW: [dict(number=7, head=H, item='I7')]}
    board_read(cols)
    d = codex_pr(threads=[head_thread(commit='b' * 40, tid='T1'), head_thread(commit='b' * 40, tid='T2')])
    g = Gate(cols, details={7: d})
    row3_counts_open_threads(g, d)
    out, calls = run(g)
    assert g.mutations == ['T1', 'T2'] and g.moves == [] and waits()
    assert out == ['#7 resolved 2 addressed Codex thread(s) from an older head',
                   f"MinBot-pass #7 at {H[:8]}: waits in Auto Review for the Merging place"]
    assert A.load_failed() == {}


def test_a_ready_fix_in_place_resolves_old_threads_before_the_gate_rows(monkeypatch, events):
    d = codex_pr(threads=[head_thread(commit='b' * 40, tid='OLD')])
    cols = {board.READY: [dict(number=7, head=H, item='I7')]}
    monkeypatch.setattr('tangentswarm.promoted.read_columns', lambda gql, max_age=0: cols)
    monkeypatch.setattr(A, 'queue_cascade', lambda qdir=None: 'queued')
    g = Gate(cols, details={7: d})
    row3_counts_open_threads(g, d)
    out = []
    A.Advance(g=g, out=out.append, minbot=lambda *a: None).minbot_one(7)
    assert g.mutations == ['OLD'] and [r['action'] for r in events] == ['pass']


def test_threads_on_an_older_head_stay_open_while_codex_is_not_clean_on_the_head(board_read):
    cols = {board.HUMAN_REVIEW: [1, 2], board.STAGING: [],
            board.AUTO_REVIEW: [dict(number=7, head=H, item='I7')]}
    board_read(cols)
    d = codex_pr(comments=[], threads=[head_thread(commit='b' * 40)])
    g = Gate(cols, details={7: d})
    row3_counts_open_threads(g, d)
    out, _ = run(g)
    assert g.mutations == [] and g.moves == [] and 'not Codex-clean' in out[0]
    assert A.load_failed()['7']['threads'] == ['T1']


def cascade_ar(cols, g):
    out = []
    c = A.Cascade.__new__(A.Cascade)
    c.g, c.dry, c.out, c.why, c.moved = g, False, out.append, [], []
    c.minbot = lambda *a: None
    return c, out


def test_a_failed_minbot_check_is_retried_by_the_next_cascade_when_the_pr_changed(ar7, revives):
    """platform #665: later --cascade runs never retried the failed MinBot check."""
    rows = [r if not r[0].startswith('5 ') else ('5 CI green (Linux)', False, 'pending') for r in GOOD_ROWS]
    d = codex_pr(comments=[dict(receipt(H), createdAt='2026-12-02T09:00:00Z')])
    g = Gate(ar7, details={7: d}, rows=rows)
    out, _ = run(g)
    assert g.moves == [] and A.load_failed()['7']['head'] == H

    g = Gate(ar7, details={7: d})  # CI turned green, but the PR itself did not change
    c, out = cascade_ar(ar7, g)
    c.auto_review(ar7)
    assert g.moves == [] and out == [] and not A.RERUN.exists()

    later = dict(receipt(H), createdAt='2026-12-02T12:00:00Z')  # a new Codex receipt
    d['comments']['nodes'].append(later)
    from tangentswarm import prcache  # tangentswarm #568: its webhook delivery makes the kept read old
    prcache.note_event('issue_comment', {'repository': {'full_name': A.REPO}, 'issue': {'number': 7, 'pull_request': {}}})
    c.auto_review(ar7)
    assert g.moves == [] and waits() and A.RERUN.exists()
    assert out[0] == '#7 changed since its failed MinBot check: retry'
    assert A.load_failed() == {} and revives == []


def test_checks_that_did_not_start_block_the_minbot_pass_tell_michal_once_and_retry(ar7, monkeypatch):
    """tangentswarm #163: platform #614 sat in Auto Review with 24 startup_failure runs and
    nobody told. The pass blocks, Michal is told once per head, and every cascade pass
    checks again, so a re-run that starts moves the PR on."""
    from tangentswarm import startupfail
    stuck = [{'id': 101, 'workflow_id': 1, 'name': 'Linux rs tests', 'head_sha': H, 'conclusion': 'startup_failure',
              'created_at': '2026-11-29T12:13:00Z', 'html_url': 'https://github.com/x/y/actions/runs/101'}]
    runs, sent = {'now': stuck}, []
    monkeypatch.setattr(startupfail, 'head_runs', lambda head, repo=None: runs['now'])
    monkeypatch.setattr(startupfail, 'send_notice', lambda text, key, pr=None: sent.append(text) or (True, 'sent'))
    d = codex_pr()
    g = Gate(ar7, details={7: d})
    out, calls = run(g)
    assert g.moves == [] and calls == [] and len(sent) == 1
    assert 'GitHub could not start the checks on this head' in out[-1]
    assert A.load_failed()['7']['startup'] == H

    c, out = cascade_ar(ar7, g)
    c.auto_review(ar7)  # nothing changed on the PR, but the check runs again: no second notice
    assert g.moves == [] and len(sent) == 1
    runs['now'] = stuck + [dict(stuck[0], id=102, conclusion='success', created_at='2026-11-29T13:00:00Z')]
    c.auto_review(ar7)
    assert g.moves == [] and waits() and A.load_failed() == {}


def test_a_resolved_thread_or_a_new_head_makes_the_cascade_retry(ar7):
    d = codex_pr(threads=[head_thread(commit='b' * 40, tid='T1')])
    A.save_failed(7, A.minbot_state(d))
    g = Gate(ar7, details={7: d})
    c, out = cascade_ar(ar7, g)
    assert not c.retry_minbot(ar7[board.AUTO_REVIEW][0], d, A.load_failed()['7'])  # nothing new
    resolved = codex_pr(threads=[dict(head_thread(commit='b' * 40, tid='T1'), isResolved=True)])
    assert A.minbot_state(resolved) != A.load_failed()['7']
    assert A.minbot_state(d, resolved=['T1']) == A.minbot_state(resolved)  # this run's resolves count
    assert A.minbot_state(codex_pr(head='c' * 40)) != A.minbot_state(codex_pr())
    assert c.retry_minbot(ar7[board.AUTO_REVIEW][0], resolved, A.load_failed()['7'])
    assert g.moves == [] and waits()


def test_a_pr_with_no_failed_check_is_not_retried_and_a_dry_run_records_nothing(ar7):
    g = Gate(ar7, details={7: codex_pr()})
    c, out = cascade_ar(ar7, g)
    c.auto_review(ar7)
    assert g.moves == [] and out == []
    rows = [r if not r[0].startswith('5 ') else ('5 CI green (Linux)', False, 'pending') for r in GOOD_ROWS]
    run(Gate(ar7, details={7: codex_pr()}, rows=rows), dry=True)
    assert A.load_failed() == {}


def test_a_codex_summary_edited_in_place_makes_the_cascade_retry(ar7):
    """Codex on PR #221: a running summary becomes completed by an edit of the same comment
    (same createdAt); the state must change, or the cascade never retries."""
    def summary(status, findings=None):
        return {'author': CODEX, 'createdAt': '2026-12-02T09:00:00Z',
                'body': '<!-- codex-review-state:v1 {"code_review":{"commit_sha":"%s","has_any_findings":%s,'
                        '"has_unresolved_findings":%s,"status":"%s"}} -->' % (H, findings, findings, status)}
    running = codex_pr(comments=[summary('running', 'null')])
    done = codex_pr(comments=[summary('completed', 'false')])
    assert A.codex_decision(running)[0] == 'pending' and A.codex_decision(done)[0] == 'clean'
    A.save_failed(7, A.minbot_state(running))
    assert A.minbot_state(done) != A.load_failed()['7']
    g = Gate(ar7, details={7: done})
    c, out = cascade_ar(ar7, g)
    c.auto_review(ar7)
    assert g.moves == [] and waits()
    review = {'author': CODEX, 'commit': {'oid': H}, 'comments': {'totalCount': 0}}
    assert A.minbot_state(codex_pr(reviews=[review])) != \
        A.minbot_state(codex_pr(reviews=[dict(review, comments={'totalCount': 2})]))



# tangentswarm #257: the CI verdict reads only the latest pull_request run of each check, and
# never a cancelled or workflow_dispatch run while another run of the check is left.

def _run(name, conclusion, event, started, rid, status='completed'):
    return dict(name=name, status=status, conclusion=conclusion, event=event, started_at=started, id=rid)


def test_platform_759_a_cancelled_dispatch_run_does_not_block_green_pull_request_runs():
    """Platform PR #759, head 4dd00284, Dec 7 12:06 PM ET: a manual workflow_dispatch "Linux
    mna tests" run was cancelled before any step ran; the pull_request runs passed."""
    runs = [_run('Linux mna tests', 'success', 'pull_request', '2026-12-07T16:54:30Z', 146811210123),
            _run('Linux rs tests', 'success', 'pull_request', '2026-12-07T17:18:11Z', 146811207374),
            _run('Linux mna tests', 'cancelled', 'workflow_dispatch', '2026-12-07T16:56:00Z', 146808809902),
            _run('Linux rs tests', 'success', 'workflow_dispatch', '2026-12-07T16:46:55Z', 146808789184)]
    assert A.ci_problem(runs) is None


def test_a_workflow_dispatch_run_never_counts():
    runs = [_run('t', 'success', 'pull_request', '2026-12-07T10:00:00Z', 1),
            _run('t', 'failure', 'workflow_dispatch', '2026-12-07T11:00:00Z', 2)]
    assert A.ci_problem(runs) is None
    running = [_run('t', 'success', 'pull_request', '2026-12-07T10:00:00Z', 1),
               _run('t', None, 'workflow_dispatch', '2026-12-07T11:00:00Z', 2, status='in_progress')]
    assert A.ci_problem(running) is None
    # a check that has only dispatch runs is not read at all
    assert A.ci_problem([_run('d', 'failure', 'workflow_dispatch', '2026-12-07T11:00:00Z', 3)]) is None


def test_only_the_latest_pull_request_run_of_a_check_counts():
    old_bad = [_run('t', 'failure', 'pull_request', '2026-12-07T10:00:00Z', 1),
               _run('t', 'success', 'pull_request', '2026-12-07T11:00:00Z', 2)]
    assert A.ci_problem(old_bad) is None
    assert A.ci_problem(list(reversed(old_bad))) is None  # list order does not matter
    new_bad = [_run('t', 'success', 'pull_request', '2026-12-07T10:00:00Z', 1),
               _run('t', 'failure', 'pull_request', '2026-12-07T11:00:00Z', 2)]
    assert A.ci_problem(new_bad) == 'CI is not green: "t" failure on this head'
    rerun = [_run('t', 'success', 'pull_request', '2026-12-07T10:00:00Z', 1),
             _run('t', None, 'pull_request', '2026-12-07T11:00:00Z', 2, status='in_progress')]
    assert A.ci_problem(rerun) == 'CI is still running: "t"'
    # a pull_request run wins over a newer run of another event (push, or no event)
    other = [_run('t', 'success', 'pull_request', '2026-12-07T10:00:00Z', 1),
             _run('t', 'failure', 'push', '2026-12-07T11:00:00Z', 2),
             _run('t', 'failure', None, '2026-12-07T12:00:00Z', 3)]
    assert A.ci_problem(other) is None


def test_a_cancelled_run_is_ignored_while_the_check_has_another_run():
    runs = [_run('t', 'success', 'pull_request', '2026-12-07T10:00:00Z', 1),
            _run('t', 'cancelled', 'pull_request', '2026-12-07T11:00:00Z', 2)]
    assert A.ci_problem(runs) is None
    failed = [_run('t', 'failure', 'pull_request', '2026-12-07T10:00:00Z', 1),
              _run('t', 'cancelled', 'pull_request', '2026-12-07T11:00:00Z', 2)]
    assert A.ci_problem(failed) == 'CI is not green: "t" failure on this head'
    # every run of the check was cancelled: still not green (no CI is not green CI)
    only = [_run('t', 'cancelled', 'pull_request', '2026-12-07T10:00:00Z', 1)]
    assert A.ci_problem(only) == 'CI is not green: "t" cancelled on this head'


def test_check_runs_reads_all_runs_and_tags_each_with_its_workflow_event(monkeypatch):
    calls = []
    checks = [{'check_runs': [
        {'id': 3, 'name': 'Linux mna tests', 'status': 'completed', 'conclusion': 'success', 'check_suite': {'id': 30}},
        {'id': 2, 'name': 'Linux mna tests', 'status': 'completed', 'conclusion': 'cancelled', 'check_suite': {'id': 20}},
        {'id': 1, 'name': 'other app', 'status': 'completed', 'conclusion': 'success', 'check_suite': {'id': 10}}]}]
    wruns = [{'workflow_runs': [{'check_suite_id': 30, 'event': 'pull_request'},
                                {'check_suite_id': 20, 'event': 'workflow_dispatch'}]}]

    def sh(*a, **k):
        calls.append(a)
        out = checks if '/check-runs' in a[-1] else wruns
        return type('R', (), dict(returncode=0, stdout=json.dumps(out), stderr=''))()
    monkeypatch.setattr(A.proc, 'sh', sh)
    runs = REAL_CHECK_RUNS(H, 'o/r')
    assert [c['event'] for c in runs] == ['pull_request', 'workflow_dispatch', None]
    assert [(c['run_id'], c['run_attempt']) for c in runs] == [(None, None)] * 3  # these fakes carry no id
    assert 'filter=all' in calls[0][-1] and f'repos/o/r/commits/{H}/' in calls[0][-1]
    assert f'repos/o/r/actions/runs?head_sha={H}' in calls[1][-1]
    assert A.ci_problem(runs) is None


def test_check_runs_tags_each_check_with_its_workflow_run_id_and_attempt(monkeypatch):
    """tangentswarm #429: the webhook reruns a cancelled run by its workflow run id."""
    checks = [{'check_runs': [{'id': 2, 'name': 't', 'status': 'completed', 'conclusion': 'cancelled',
                               'check_suite': {'id': 20}}]}]
    wruns = [{'workflow_runs': [{'id': 4787, 'run_attempt': 2, 'check_suite_id': 20, 'event': 'pull_request'}]}]

    def sh(*a, **k):
        out = checks if '/check-runs' in a[-1] else wruns
        return type('R', (), dict(returncode=0, stdout=json.dumps(out), stderr=''))()
    monkeypatch.setattr(A.proc, 'sh', sh)
    runs = REAL_CHECK_RUNS(H, 'o/r')
    assert [(c['run_id'], c['run_attempt'], c['event']) for c in runs] == [(4787, 2, 'pull_request')]
    assert A.cancelled_only(runs) == runs


def test_cancelled_only_is_empty_when_a_counted_run_really_failed_or_none_was_cancelled():
    can = _run('a', 'cancelled', 'pull_request', '2026-12-07T10:00:00Z', 1)
    assert A.cancelled_only([can, _run('b', 'success', 'pull_request', '2026-12-07T10:00:00Z', 2)]) == [can]
    assert A.cancelled_only([can, _run('b', 'failure', 'pull_request', '2026-12-07T10:00:00Z', 2)]) == []
    assert A.cancelled_only([can, _run('b', 'timed_out', 'pull_request', '2026-12-07T10:00:00Z', 2)]) == []
    assert A.cancelled_only([_run('b', 'success', 'pull_request', '2026-12-07T10:00:00Z', 2)]) == []
    # a newer passing run of the same check counts, so nothing is left to rerun (platform #759)
    assert A.cancelled_only([can, _run('a', 'success', 'pull_request', '2026-12-07T11:00:00Z', 3)]) == []


def test_check_runs_raises_when_the_workflow_run_read_fails(monkeypatch):
    def sh(*a, **k):
        ok = '/check-runs' in a[-1]
        return type('R', (), dict(returncode=0 if ok else 1, stdout='[]' if ok else '', stderr='' if ok else 'HTTP 404: Not Found'))()
    monkeypatch.setattr(A.proc, 'sh', sh)
    with pytest.raises(RuntimeError, match='workflow runs of'):
        REAL_CHECK_RUNS(H, 'o/r')


def test_a_queued_rerun_with_no_start_time_is_newer_than_an_older_finished_run():
    """Codex on PR #288: a rerun that is still queued has started_at None. It must not lose
    to an older finished run of the same check: CI is still running, not green."""
    runs = [_run('t', 'success', 'pull_request', '2026-12-07T10:00:00Z', 1),
            _run('t', None, 'pull_request', None, 2, status='queued')]
    assert A.ci_problem(runs) == 'CI is still running: "t"'
    assert A.ci_problem(list(reversed(runs))) == 'CI is still running: "t"'
    failed = [_run('t', 'failure', 'pull_request', '2026-12-07T10:00:00Z', 1),
              _run('t', None, 'pull_request', None, 2, status='queued')]
    assert A.ci_problem(failed) == 'CI is still running: "t"'


# --- tangentswarm #413: a clean receipt on the head, stale summary flags from older-head threads ---

OLD = 'b' * 40


def stale_flags(head=H, any_findings=True, unresolved=True):
    """Codex's summary of the head as on platform #835 (head b905ead5): both flags true,
    though the receipt for the same head is clean. The flags are for the whole PR."""
    return {'author': CODEX, 'createdAt': '2026-12-08T07:27:57Z',
            'body': '<!-- codex-pull-request-review-summary -->\n<!-- codex-review-state:v1 '
                    '{"code_review":{"commit_sha":"%s","has_any_findings":%s,"has_unresolved_findings":%s,'
                    '"status":"completed"}} -->' % (head, json.dumps(any_findings), json.dumps(unresolved))}


def pr835(threads=None, comments=None, reviews=()):
    """The platform #835 shape: a stale summary and a clean receipt on the head, one open and
    one outdated unresolved Codex thread on the older head."""
    if threads is None:
        threads = [head_thread(commit=OLD, tid='OPEN'), head_thread(commit=OLD, outdated=True, tid='OUTDATED')]
    if comments is None:
        comments = [stale_flags(), receipt(H)]
    pr = dict(codex_pr(comments=comments, reviews=reviews, threads=threads), mergeable='MERGEABLE')
    for key in ('reviews', 'reviewThreads'):  # a CODEX_FIELDS read: both are read in full
        pr[key]['pageInfo'] = {'hasPreviousPage': False}
    return pr


def cut(pr, key, info):
    """pr with the pageInfo of connection key set to info (None: no pageInfo in the read)."""
    conn = dict(pr[key])
    conn.pop('pageInfo', None)
    if info is not None:
        conn['pageInfo'] = info
    return dict(pr, **{key: conn})


def test_a_clean_receipt_outweighs_summary_flags_from_older_head_threads():
    """tangentswarm #413: the summary flags came from the older-head threads. Codex is clean on
    the head, and the MinBot pass resolves the open older-head thread."""
    pr = pr835()
    assert A.stale_summary(pr)
    assert A.codex_decision(pr)[0] == 'clean' and A.codex_clean(pr)
    assert A.addressed_threads(pr) == ['OPEN']
    assert A.minbot_check(pr, H, runs=lambda h, r: [], prs=[]) is None


def test_the_summary_stays_clean_after_the_minbot_pass_resolved_the_threads():
    """Codex does not edit the flags when a thread is resolved: a resolved older-head thread
    still explains them, so the PR does not deadlock again after the resolve (duplicate pass)."""
    threads = [dict(head_thread(commit=OLD, tid='OPEN'), isResolved=True),
               dict(head_thread(commit=OLD, outdated=True, tid='OUTDATED'), isResolved=True)]
    pr = pr835(threads=threads)
    assert A.codex_decision(pr)[0] == 'clean' and A.addressed_threads(pr) == []


@pytest.mark.parametrize('why, pr', [
    ('no receipt for the head', pr835(comments=[stale_flags()])),
    ('the receipt is for the older head', pr835(comments=[stale_flags(), receipt(OLD)])),
    ('the receipt is not from Codex', pr835(comments=[stale_flags(), receipt(H, login='someone')])),
    ('no Codex thread at all', pr835(threads=[])),
    ('an open thread on the head', pr835(threads=[head_thread(commit=OLD, tid='OPEN'), head_thread(tid='HEAD')])),
    ('an outdated unresolved thread on the head',
     pr835(threads=[head_thread(commit=OLD, tid='OPEN'), head_thread(outdated=True, tid='HEAD')])),
    ('a thread of unknown commit',
     pr835(threads=[head_thread(commit=OLD, tid='OPEN'),
                    dict(head_thread(tid='X'), comments={'nodes': [{'author': CODEX, 'originalCommit': None}]})])),
    ('a Codex review of the head with comments', pr835(reviews=[codex_review('P1: a real bug')])),
    # Codex on PR #428: a review or thread of the head can be cut off by the last:N window
    ('more reviews than the read has', cut(pr835(), 'reviews', {'hasPreviousPage': True})),
    ('more threads than the read has', cut(pr835(), 'reviewThreads', {'hasPreviousPage': True})),
    ('a reviews read with no pageInfo', cut(pr835(), 'reviews', None)),
    ('a threads read with no pageInfo', cut(pr835(), 'reviewThreads', None)),
    ('a pageInfo with no hasPreviousPage', cut(pr835(), 'reviewThreads', {})),
])
def test_summary_flags_stay_findings_unless_older_head_threads_explain_them(why, pr):
    """Fail closed: only the #835 shape makes stale flags clean."""
    assert not A.stale_summary(pr), why
    assert A.codex_decision(pr)[0] != 'clean', why
    assert A.addressed_threads(pr) == [], why


def test_codex_fields_read_the_page_info_that_stale_summary_needs():
    """Codex on PR #428: the real read asks for the pageInfo of both connections, else
    stale_summary could never establish a complete read."""
    for conn in ('reviews(last:', 'reviewThreads(last:'):
        rest = A.CODEX_FIELDS.split(conn, 1)[1]
        assert rest.split('nodes{', 1)[0].count('pageInfo{hasPreviousPage startCursor}') == 1, conn


def test_a_cut_off_review_of_the_head_with_findings_keeps_the_summary_findings():
    """Codex on PR #428 (advance.py stale_summary): a findings review of the head fell out of
    the reviews window and its thread is resolved. The read looks like the #835 shape, but the
    reviews page says there is more: the summary findings stay."""
    pr = pr835()
    assert A.codex_decision(pr)[0] == 'clean'
    pr = cut(pr, 'reviews', {'hasPreviousPage': True})
    assert A.codex_decision(pr) == ('findings', f'the Codex summary of {H[:8]} has findings')
    assert A.addressed_threads(pr) == []
    assert A.minbot_check(pr, H, runs=lambda h, r: [], prs=[]) is not None


def note_gql(d, fail=()):
    """A gql fake that records (kind, thread id) of each mutation, marks a resolved thread
    resolved, and raises for a kind in fail."""
    calls = []

    def gql(q, **v):
        kind = 'resolve' if 'resolveReviewThread' in q else 'note' if 'addPullRequestReviewThreadReply' in q else q
        if kind in fail:
            raise RuntimeError(f'{kind} failed')
        calls.append((kind, v['id']) if kind != 'note' else (kind, v['id'], v['body']))
        if kind == 'resolve':
            for t in d['reviewThreads']['nodes']:
                if t['id'] == v['id']:
                    t['isResolved'] = True
    return gql, calls


def test_the_minbot_pass_resolves_a_stale_flag_thread_with_a_note():
    """tangentswarm #413: resolve first, then the note, which names both heads."""
    d = pr835()
    gql, calls = note_gql(d)
    out = []
    adv = A.Advance(g={'gql': gql}, out=out.append, minbot=lambda *a: None)
    assert adv.resolve_addressed(7, d) == ['OPEN']
    assert [c[:2] for c in calls] == [('resolve', 'OPEN'), ('note', 'OPEN')]
    assert H[:8] in calls[1][2] and OLD[:8] in calls[1][2] and 'MinBot' in calls[1][2]
    # a second pass (a duplicate MinBot event) has nothing left to resolve: no second note
    assert adv.resolve_addressed(7, d) == [] and len(calls) == 2


def test_a_failed_resolve_posts_no_note_and_records_no_resolve():
    d = pr835()
    gql, calls = note_gql(d, fail=('resolve',))
    out = []
    assert A.Advance(g={'gql': gql}, out=out.append, minbot=lambda *a: None).resolve_addressed(7, d) == []
    assert calls == [] and not d['reviewThreads']['nodes'][0]['isResolved']
    assert out[-1] == '#7 resolved 0 addressed Codex thread(s) from an older head'


def test_a_failed_note_keeps_the_resolve():
    d = pr835()
    gql, calls = note_gql(d, fail=('note',))
    out = []
    assert A.Advance(g={'gql': gql}, out=out.append, minbot=lambda *a: None).resolve_addressed(7, d) == ['OPEN']
    assert calls == [('resolve', 'OPEN')] and any('no MinBot note' in line for line in out)


def test_no_note_when_the_summary_is_clean():
    """An older-head thread with a clean summary is the #185 case: resolved with no note, as before."""
    d = codex_pr(threads=[head_thread(commit=OLD, tid='OPEN')])
    gql, calls = note_gql(d)
    A.Advance(g={'gql': gql}, out=lambda line: None, minbot=lambda *a: None).resolve_addressed(7, d)
    assert calls == [('resolve', 'OPEN')]


def test_the_835_deadlock_passes_the_minbot_step(board_read):
    """tangentswarm #413 end to end: the Auto Review PR with stale flags is resolved and passes,
    where before it neither passed nor went back to rework."""
    cols = {board.HUMAN_REVIEW: [1, 2], board.STAGING: [],
            board.AUTO_REVIEW: [dict(number=7, head=H, item='I7')]}
    board_read(cols)
    d = pr835()
    g = Gate(cols, details={7: d})
    row3_counts_open_threads(g, d)
    out, calls = run(g)
    assert g.mutations == ['OPEN', 'OPEN'] and g.moves == [] and waits()  # resolve, then the note
    assert d['reviewThreads']['nodes'][0]['isResolved']
    assert A.load_failed() == {}



# -- tangentswarm #568: the cascade's Auto Review read uses the kept per-PR read -------------------

def test_the_cascade_does_not_read_an_unchanged_auto_review_pr_again(ar7):
    from tangentswarm import prcache
    reads = []
    g = Gate(ar7, details={7: codex_pr()})
    real = g['gql']
    g['gql'] = lambda q, **v: reads.append(q) or real(q, **v)
    c, out = cascade_ar(ar7, g)
    c.auto_review(ar7)
    c.auto_review(ar7)
    first = len(reads)
    assert first >= 1
    c.auto_review(ar7)
    assert len(reads) == first                  # nothing changed: no new read
    prcache.note_event('pull_request', {'repository': {'full_name': A.REPO}, 'number': 7, 'pull_request': {'number': 7}})
    c.auto_review(ar7)
    assert len(reads) == first + 1              # a delivery of the PR: read again


def test_a_kept_read_with_another_head_is_read_again(ar7):
    reads = []
    g = Gate(ar7, details={7: codex_pr()})
    c, out = cascade_ar(ar7, g)
    c.auto_review(ar7)
    ar7[board.AUTO_REVIEW][0]['head'] = 'c' * 40   # the card shows a new head; no delivery came
    g.details[7] = codex_pr(head='c' * 40)
    details, cached = c.ar_details(ar7[board.AUTO_REVIEW])
    assert 7 not in cached and details[7]['headRefOid'] == 'c' * 40


# -- tangentswarm #957: fewer gh process chains in a pass -------------------------------------------

def hr_snapshot(monkeypatch, *cards):
    """The board snapshot holds cards: (number, column, head)."""
    from tangentswarm import boardcache
    prs = [{'id': f'I{n}', 'fieldValueByName': {'name': col, 'optionId': board.OPTION[col]},
            'content': {'__typename': 'PullRequest', 'number': n, 'state': 'OPEN', 'headRefOid': head,
                        'repository': {'nameWithOwner': A.REPO}}} for n, col, head in cards]
    monkeypatch.setattr(boardcache, 'snapshot', lambda gql, *a, **k: {'prs': prs, 'issues': []})


def test_the_minbot_check_reads_no_human_review_pr_in_full(monkeypatch):
    """list_hr_prs was 10 gh calls for each Human Review PR on each check; the rows that
    full_check judges use only the heads."""
    hr_snapshot(monkeypatch, (9, board.HUMAN_REVIEW, 'b' * 40), (8, board.HUMAN_REVIEW, 'c' * 40),
                (5, board.READY, 'd' * 40))
    seen = []
    g = Gate({})
    g['list_hr_prs'] = lambda refresh=False: pytest.fail('a Human Review PR was read in full')
    g['evaluate'] = lambda pr, hr_peers=None, scratch=None: (seen.append(hr_peers) or GOOD_ROWS, {})
    assert A.Advance(g=g, dry_run=True, out=lambda s: None).full_check(7) is None
    assert seen == [[{'number': 8, 'head': 'c' * 40}, {'number': 9, 'head': 'b' * 40}]]


def test_the_heads_come_from_hr_gate_when_the_snapshot_cannot_be_read(monkeypatch):
    from tangentswarm import boardcache

    def broken(gql, *a, **k):
        raise RuntimeError('HTTP 502')
    monkeypatch.setattr(boardcache, 'snapshot', broken)
    assert A.human_review_heads({'gql': None, 'list_hr_prs': lambda: ['full']}) == ['full']


@pytest.mark.parametrize('conclusion, kind', [('success', None), ('startup_failure', 'startup')])
def test_the_minbot_check_reads_the_workflow_runs_of_a_head_once(monkeypatch, conclusion, kind):
    from tangentswarm import proc, startupfail
    wf = [{'workflow_runs': [{'id': 1, 'check_suite_id': 5, 'workflow_id': 3, 'name': 'rs', 'event': 'pull_request',
                              'head_sha': H, 'status': 'completed', 'conclusion': conclusion}]}]
    calls = []
    monkeypatch.setattr(proc, 'read_json', lambda *a, **k: calls.append(a[-1]) or (wf if 'actions/runs' in a[-1] else []))
    monkeypatch.setattr(A, 'check_runs', REAL_CHECK_RUNS)
    monkeypatch.setattr(startupfail, 'head_runs', lambda *a: pytest.fail('a second read of the workflow runs'))
    got = A.minbot_check(codex_pr(), H, prs=[])
    assert (got and got[0]) == kind
    assert len([c for c in calls if 'actions/runs' in c]) == 1


# -- tangentswarm #1055: frozen staging sites ------------------------------------------------------

STAGING_CFG = '[staging]\nsites = { ceo = "ceo.example", ptw = "ptw.example", work = "work.example" }\n'


def lag_keys(served, priority):
    g = {'served_all': lambda: [(k, f'{k}.example', v, None) for k, v in served.items()],
         'contains': lambda head, sha: False}
    return [x[0] for x in A.lagging(g, dict(pr=9, head=H, work='w' * 40, started=0), now=lambda: 0, priority=priority)]


def test_lagging_skips_a_frozen_site_and_waits_for_the_active_ones(cfg):
    served = {'ceo': 'o' * 40, 'ptw': 'p' * 40, 'work': 'w' * 40}
    cfg(STAGING_CFG + 'frozen_sites = ["ceo"]\n')
    assert lag_keys(served, None) == ['ptw']
    assert lag_keys(dict(served, ptw='w' * 40), None) == []
    cfg(STAGING_CFG)  # no setting, or unfrozen again: every site counts
    assert lag_keys(served, None) == ['ceo', 'ptw']


def test_a_pull_with_a_frozen_priority_site_waits_for_every_active_site(cfg):
    cfg(STAGING_CFG + 'frozen_sites = ["ceo"]\n')
    assert lag_keys({'ceo': 'o' * 40, 'ptw': 'p' * 40, 'work': 'w' * 40}, 'ceo.example') == ['ptw']
    assert lag_keys({'ceo': 'o' * 40, 'ptw': 'w' * 40, 'work': 'w' * 40}, 'ceo.example') == []


def test_a_pull_is_never_served_because_every_site_is_frozen(cfg):
    cfg(STAGING_CFG + 'frozen_sites = ["ceo", "ptw"]\n')
    g = {'served_all': lambda: [(k, f'{k}.example', 'o' * 40, None) for k in ('ceo', 'ptw')],
         'contains': lambda head, sha: False, 'gql': None}
    f = flow.Flow.__new__(flow.Flow)
    f.g, f.now = g, lambda: 0
    full = {'files': {'nodes': [{'path': 'web/a.ts'}]}}
    assert f.unserved(dict(pr=9, head=H, work='w' * 40, started=0), full) == (
        'ceo.example (oooooooo, frozen in the config); ptw.example (oooooooo, frozen in the config)')
