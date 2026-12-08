"""tangentswarm #299: every card move tries a GitHub rate limit again with a backoff."""
import io
import json
import subprocess

import pytest

from tangentswarm import board, cardmove as C, eventdb, gqlmeter, launcher as L

REPO = 'tangentcode/tangentswarm'
LIMIT = ('minbot: rate limit: tangentcode-minbot hit the GitHub graphql rate limit '
         '(graphql: API rate limit exceeded for installation ID 7); it resets at 2026-12-08 14:00:00 EST (in 9m 0s)')
B6 = board.Board(6, 'P6', 'F6', {c: f'o-{c}' for c in board.COLUMNS}, [REPO, 'tangentcode/methodology'], False)


def answer(status, project=6, other=None):
    """A CARD_Q answer: the card on `project` in status (and one on project 4 in other)."""
    nodes = [{'project': {'number': project}, 'fieldValueByName': {'name': status}}]
    if other:
        nodes.insert(0, {'project': {'number': 4}, 'fieldValueByName': {'name': other}})
    return json.dumps({'data': {'repository': {'issueOrPullRequest': {'projectItems': {'nodes': nodes}}}}})


class Run:
    """A fake minbot: each move takes the next result (an exception or stdout). A
    `minbot api graphql` read gives the card in self.status (or the next of self.reads)."""

    def __init__(self, *results, status='Ready', reads=()):
        self.results, self.calls, self.moves = list(results), [], []
        self.status, self.reads = status, list(reads)

    def __call__(self, argv):
        self.calls.append(argv)
        if argv[1] == 'api':
            r = self.reads.pop(0) if self.reads else self.status
            if isinstance(r, BaseException):
                raise r
            return answer(r)
        self.moves.append(argv)
        r = self.results.pop(0) if len(self.results) > 1 else self.results[0]
        if isinstance(r, BaseException):
            raise r
        return r


def _limited():
    return C.MoveFailed(C.EX_TEMPFAIL, LIMIT)


# -- the retry rule -----------------------------------------------------------------------

def test_a_rate_limit_then_success_is_tried_again(tmp_path):
    run, slept, log = Run(_limited(), 'moved #299 to Done'), [], tmp_path / 'move.log'
    out = C.move_minbot(REPO, 299, 'Done', sleep=slept.append, run=run, log=log)
    assert out == 'moved #299 to Done' and slept == [C.FIRST] and len(run.moves) == 2
    assert run.moves[0] == ['minbot', '--apply', 'project', 'status', '--project', '6', '--repo', REPO, '299', 'Done']
    lines = log.read_text().splitlines()
    assert [l.split('\t')[3:5] for l in lines] == [['try 1', 'rate-limited'], ['try 2', 'ok']]
    assert all(f'{REPO}#299' in l for l in lines)


def test_a_non_rate_limit_error_fails_at_once(tmp_path):
    run, slept = Run(C.MoveFailed(1, 'minbot: graphql: Could not resolve to a node with the global id')), []
    with pytest.raises(C.MoveFailed):
        C.move_minbot(REPO, 299, 'Done', sleep=slept.append, run=run, log=tmp_path / 'l')
    assert slept == [] and len(run.moves) == 1 and len(run.calls) == 1


def test_still_limited_at_the_end_raises_limited_with_the_raw_error(tmp_path):
    run, slept = Run(_limited()), []
    with pytest.raises(C.Limited) as e:
        C.move_minbot(REPO, 299, 'Done', max_wait=900, sleep=slept.append, run=run, log=tmp_path / 'l')
    assert slept == [30, 60, 120, 240, 240, 210] and sum(slept) == 900  # doubling, capped at 240, budget kept
    assert e.value.raw == LIMIT and e.value.waited == 900 and e.value.tries == len(slept) + 1 == len(run.moves)


@pytest.mark.parametrize('text', [
    'gh: API rate limit exceeded for user ID 12 (HTTP 403)',
    'gh: API rate limit exceeded for installation ID 7',
    'You have exceeded a secondary rate limit. Please wait a few minutes.',
    'You have triggered an abuse detection mechanism. Please wait a few minutes.',
    'GraphQL: type RATE_LIMITED',
])
def test_primary_secondary_and_abuse_limits_are_rate_limits(text):
    assert C.is_limit(RuntimeError(text))


def test_other_errors_and_other_exit_codes_are_not():
    assert not C.is_limit(RuntimeError('gh: HTTP 404 Not Found'))
    assert not C.is_limit(C.MoveFailed(1, 'minbot: auth failed'))
    assert C.is_limit(C.MoveFailed(75, 'minbot: something'))  # minbot's EX_TEMPFAIL
    assert C.is_limit(gqlmeter.RateLimited('quota', reset=1.0))


def test_the_account_and_reset_come_from_the_error():
    assert C.account(LIMIT) == 'tangentcode-minbot'
    assert C.account('API rate limit exceeded for user ID 12') == 'user ID 12'
    assert C.reset_text(LIMIT).startswith('2026-12-08 14:00:00 EST')
    assert C.account('secondary rate limit') is None and C.reset_text('secondary rate limit') is None


def test_minbot_retry_does_not_undo_a_hand_move(tmp_path):
    """Codex on PR #301, the CLI path: Michal moves the card during the wait."""
    run, slept = Run(_limited(), 'moved', reads=['Ready', 'Needs Input']), []
    with pytest.raises(C.Changed) as e:
        C.move_minbot(REPO, 299, 'Done', sleep=slept.append, run=run, log=tmp_path / 'l')
    assert len(run.moves) == 1 and slept == [C.FIRST] and e.value.now == 'Needs Input'
    err = io.StringIO()
    assert C.main([REPO, '299', 'Done'], move=lambda *a: (_ for _ in ()).throw(e.value), err=err) == 3
    assert 'changed from Ready to Needs Input' in err.getvalue()


def test_minbot_retry_stops_when_the_card_is_in_the_target(tmp_path, capsys):
    run = Run(_limited(), 'moved', reads=['Ready', 'Done'])
    assert C.move_minbot(REPO, 299, 'Done', sleep=lambda s: None, run=run, log=tmp_path / 'l') is None
    assert len(run.moves) == 1
    assert C.main([REPO, '299', 'Done'], move=lambda *a: None) == 0
    assert 'is in Done already' in capsys.readouterr().out


def test_card_status_reads_only_the_named_project():
    assert C.card_status(answer('Done', 6, other='Ready'), 6) == 'Done'
    assert C.card_status(answer('Done', 6, other='Ready'), 4) == 'Ready'
    assert C.card_status(answer('Done', 6), 9) is None
    assert C.read_argv(REPO, 299)[:3] == ['minbot', 'api', 'graphql'] and '-F' in C.read_argv(REPO, 299)


# -- the CLI --------------------------------------------------------------------------------

def test_cli_timing_out_exits_nonzero_with_the_raw_error_account_and_reset(tmp_path):
    run, err = Run(_limited()), io.StringIO()

    def move(repo, n, status, project, max_wait):
        return C.move_minbot(repo, n, status, project, max_wait, sleep=lambda s: None, run=run, log=tmp_path / 'l')
    rc = C.main([REPO, '299', 'Done', '--max-wait', '60'], move=move, err=err)
    text = err.getvalue()
    assert rc == 2 and LIMIT in text and 'still rate-limited after 60s' in text
    assert 'account: tangentcode-minbot; reset: 2026-12-08 14:00:00 EST' in text


def test_cli_non_rate_limit_exits_1_with_the_raw_error_and_no_wait(tmp_path):
    run, err, slept = Run(C.MoveFailed(1, 'minbot: no card for #299 on project 6')), io.StringIO(), []

    def move(repo, n, status, project, max_wait):
        return C.move_minbot(repo, n, status, project, max_wait, sleep=slept.append, run=run, log=tmp_path / 'l')
    assert C.main([REPO, '299', 'Done'], move=move, err=err) == 1
    assert 'not a rate limit' in err.getvalue() and 'minbot: no card for #299 on project 6' in err.getvalue()
    assert slept == []


def test_cli_success_prints_the_output_and_passes_the_project(capsys):
    seen = []
    assert C.main([REPO, '7', 'In Progress', '--project', '4'],
                  move=lambda *a: seen.append(a) or 'moved') == 0
    assert seen == [(REPO, 7, 'In Progress', 4, C.MAX_WAIT)] and capsys.readouterr().out == 'moved\n'


def test_run_minbot_keeps_the_exit_code_and_the_whole_output(monkeypatch):
    seen = {}

    def fake(argv, **kw):
        seen.update(kw)
        return subprocess.CompletedProcess(argv, 75, '', LIMIT + '\n')
    monkeypatch.setattr(C.subprocess, 'run', fake)
    with pytest.raises(C.MoveFailed) as e:
        C.run_minbot(C.minbot_argv(REPO, 299, 'Done'))
    assert e.value.rc == 75 and e.value.raw == LIMIT and C.is_limit(e.value)
    assert seen['cwd']  # a neutral directory, never the caller's cwd


# -- board.move_card: every swarm move ----------------------------------------------------

def _gate():
    return {'OPT': {}, 'project_id': lambda: 'P', 'STATUS_FIELD': 'S'}


def _rows(monkeypatch):
    rows = []
    monkeypatch.setattr(eventdb, 'log_event', lambda kind, **kw: rows.append(dict(kw, kind=kind)))
    return rows


class Board6:
    """A fake gh for one Project 6 card: item-edit sets the column; edits[i] (an exception)
    fails the i-th edit; graphql reads give the column, after on_read(reads) runs."""

    def __init__(self, col, edits=(), reads=(), on_read=None):
        self.col, self.edits, self.reads, self.on_read = col, list(edits), list(reads), on_read
        self.calls, self.n_edit, self.n_read = [], 0, 0

    def __call__(self, argv):
        self.calls.append(argv)
        if argv[:3] == ['gh', 'api', 'graphql']:
            self.n_read += 1
            if self.on_read:
                self.on_read(self)
            r = self.reads.pop(0) if self.reads else None
            if isinstance(r, BaseException):
                raise r
            opt = B6.option.get(self.col)
            return json.dumps({'data': {'node': {'fieldValueByName': {'name': self.col, 'optionId': opt}}}})
        self.n_edit += 1
        e = self.edits.pop(0) if self.edits else None
        if e:
            raise e
        self.col = {v: k for k, v in B6.option.items()}[argv[argv.index('--single-select-option-id') + 1]]
        return ''


SECONDARY = RuntimeError('gh project item-edit...: You have exceeded a secondary rate limit')


def test_board_move_tries_a_rate_limit_again(monkeypatch):
    rows, gh = _rows(monkeypatch), Board6(board.READY, edits=[SECONDARY])
    board.move_card({}, 'I9', board.DONE, gh, n=9, b=B6, repo=REPO)
    assert gh.n_edit == 2 and gh.col == board.DONE and board.MOVE_SLEPT == [C.DAEMON_WAIT]
    assert [r.get('error') for r in rows if r['kind'] == 'move'] == [None]


def test_board_move_still_limited_logs_the_error_not_a_move(monkeypatch):
    rows = _rows(monkeypatch)
    limit = RuntimeError('gh: API rate limit exceeded for installation ID 7')
    gh = Board6(board.READY, edits=[limit, limit, limit])
    with pytest.raises(C.Limited):
        board.move_card({}, 'I9', board.DONE, gh, n=9, b=B6, repo=REPO)
    moves = [r for r in rows if r['kind'] == 'move']
    assert len(moves) == 1 and 'rate limit' in moves[0]['error'] and sum(board.MOVE_SLEPT) == C.DAEMON_WAIT
    assert gh.col == board.READY


def test_a_card_moved_by_hand_during_the_wait_is_not_moved_back(monkeypatch):
    """Codex on PR #301: the first move is rate-limited, Michal moves the card to Needs Input
    during the wait; the retry reads the column again and does not move it."""
    rows = _rows(monkeypatch)

    def michal(gh):
        if gh.n_read == 2:  # the read before the retry; the first read was the baseline
            gh.col = board.NEEDS_INPUT
    gh = Board6(board.READY, edits=[SECONDARY], on_read=michal)
    with pytest.raises(C.Changed):
        board.move_card({}, 'I9', board.DONE, gh, n=9, b=B6, repo=REPO)
    assert gh.n_edit == 1 and gh.col == board.NEEDS_INPUT
    assert [bool(r.get('error')) for r in rows if r['kind'] == 'move'] == [True]


def test_the_callers_from_column_is_the_baseline(monkeypatch):
    """frm given: a card that is not in frm at the retry is not moved (no baseline read)."""
    _rows(monkeypatch)
    gh = Board6(board.AUTO_REVIEW, edits=[SECONDARY])
    with pytest.raises(C.Changed):
        board.move_card({}, 'I9', board.DONE, gh, n=9, b=B6, repo=REPO, frm=board.READY)
    assert gh.n_edit == 1 and gh.n_read == 1


def test_a_card_already_in_the_target_is_not_moved_again(monkeypatch):
    rows = _rows(monkeypatch)

    def other(gh):
        if gh.n_read == 2:
            gh.col = board.DONE  # another pass moved it during the wait
    gh = Board6(board.READY, edits=[SECONDARY], on_read=other)
    board.move_card({}, 'I9', board.DONE, gh, n=9, b=B6, repo=REPO)
    assert gh.n_edit == 1 and gh.col == board.DONE
    assert [r.get('error') for r in rows if r['kind'] == 'move'] == [None]


def test_no_baseline_read_means_no_retry(monkeypatch):
    _rows(monkeypatch)
    gh = Board6(board.READY, edits=[SECONDARY], reads=[RuntimeError('gh: API rate limit exceeded for user ID 1')])
    with pytest.raises(C.Limited) as e:
        board.move_card({}, 'I9', board.DONE, gh, n=9, b=B6, repo=REPO)
    assert gh.n_edit == 1 and board.MOVE_SLEPT == [] and 'could not be read' in str(e.value)


def test_a_rate_limited_recheck_waits_again_and_never_moves_blind(monkeypatch):
    _rows(monkeypatch)
    gh = Board6(board.READY, edits=[SECONDARY],
                reads=[None, RuntimeError('gh: You have exceeded a secondary rate limit')])
    with pytest.raises(C.Limited):
        board.move_card({}, 'I9', board.DONE, gh, n=9, b=B6, repo=REPO)
    assert gh.n_edit == 1 and gh.col == board.READY


def test_board_move_other_error_fails_at_once(monkeypatch):
    rows, calls = _rows(monkeypatch), []

    def sh(argv):
        calls.append(argv)
        raise RuntimeError('gh: HTTP 404 Not Found')
    with pytest.raises(RuntimeError):
        board.move_card(_gate(), 'I7', board.DONE, sh, n=7)
    assert len(calls) == 1 and board.MOVE_SLEPT == []


def test_board_move_with_a_failed_exit_code_is_not_recorded_as_done(monkeypatch):
    """A sh that returns a failed CompletedProcess (no exception) is a failed move."""
    rows = _rows(monkeypatch)
    sh = lambda argv: subprocess.CompletedProcess(argv, 1, '', 'gh: HTTP 502')
    with pytest.raises(RuntimeError):
        board.move_card({}, 'I9', board.DONE, sh, n=9, b=B6, repo=REPO)
    assert [bool(r.get('error')) for r in rows if r['kind'] == 'move'] == [True]


def test_same_number_in_two_repos_logs_two_lines(tmp_path):
    log = tmp_path / 'l'
    for repo in (REPO, 'tangentcode/methodology'):
        C.move_minbot(repo, 12, 'Done', run=Run('ok'), log=log)
    assert [l.split('\t')[1] for l in log.read_text().splitlines()] == [f'{REPO}#12', 'tangentcode/methodology#12']


# -- the Project 4 launcher's own move ------------------------------------------------------

def test_launcher_set_status_tries_a_rate_limit_again():
    calls, col = [], {'v': board.BACKLOG}
    lau = L.Launcher.__new__(L.Launcher)
    lau._g = dict(_gate(), gql=lambda q, **v: {'node': {'fieldValueByName': {'name': col['v']}}})

    def sh(*argv, **kw):
        calls.append(argv)
        if len(calls) == 1:
            raise RuntimeError('gh project item-edit: API rate limit exceeded for user ID 1')
        return ''
    lau.sh = sh
    lau.set_status('I1', board.IN_PROGRESS)
    assert len(calls) == 2 and board.MOVE_SLEPT == [C.DAEMON_WAIT]


def test_launcher_set_status_does_not_undo_a_hand_move():
    calls, col = [], {'v': board.BACKLOG}
    lau = L.Launcher.__new__(L.Launcher)

    def gql(q, **v):
        name = col['v']
        col['v'] = board.NEEDS_INPUT  # moved by hand after the baseline read
        return {'node': {'fieldValueByName': {'name': name}}}
    lau._g = dict(_gate(), gql=gql)

    def sh(*argv, **kw):
        calls.append(argv)
        raise RuntimeError('gh project item-edit: API rate limit exceeded for user ID 1')
    lau.sh = sh
    with pytest.raises(C.Changed):
        lau.set_status('I1', board.IN_PROGRESS)
    assert len(calls) == 1


def test_changed_is_a_stale_and_never_a_rate_limit():
    """Rebase on #284: Changed is a ghretry.Stale; the webhook never holds it for a replay."""
    from tangentswarm import ghretry
    e = C.Changed(board.NEEDS_INPUT, board.READY, board.DONE)
    assert isinstance(e, ghretry.Stale) and not C.is_limit(e) and not gqlmeter.limited(e)
