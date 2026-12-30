"""Worker agents (tangentswarm #231): the agent:<name> label picks the agent, the launch line per
agent, the refusal of an agent the swarm cannot run, and swarm-agents report. Fixtures only: no
real CLI, no network."""
import json

import pytest

from tangentswarm import board, codexrounds, eventdb, registry, workeragent as W

TS = 'tangentcode/tangentswarm'
PLAT = 'tangentcode/platform'


# -- the label picks the agent ----------------------------------------------------------------

def test_the_labels_are_exactly_the_confirmed_names():
    """Michal 2026-12-07 (PR #240): agent:muse, agent:gemini and agent:claude. tangentswarm #1030
    (methodology #456) adds agent:codex. No other."""
    assert W.LABELS == {'agent:muse': 'muse', 'agent:gemini': 'gemini', 'agent:claude': 'claude',
                        'agent:codex': 'codex'}
    assert [W.label_of(a) for a in W.AGENTS] == ['agent:claude', 'agent:muse', 'agent:gemini', 'agent:codex']


@pytest.mark.parametrize('labels, agent', [
    ([], 'claude'),
    (None, 'claude'),
    (['bug', 'fast-track'], 'claude'),
    (['agent:muse'], 'muse'),
    (['agent:gemini', 'bug'], 'gemini'),
    (['agent:claude'], 'claude'),
    ([{'name': 'Agent:Muse'}], 'muse'),        # gh label dicts, any case
    (['agent:muse', 'agent:muse'], 'muse'),
])
def test_the_label_picks_the_agent(labels, agent):
    assert W.from_labels(labels) == agent


def test_two_agent_labels_are_refused():
    with pytest.raises(W.UnsupportedAgent, match='2 agent labels.*agent:gemini, agent:muse'):
        W.from_labels(['agent:muse', 'agent:gemini'])


def test_an_unknown_agent_label_is_refused():
    with pytest.raises(W.UnsupportedAgent, match='agent:grok names no agent'):
        W.from_labels(['agent:grok'])


# -- the refusal ------------------------------------------------------------------------------

def ok(agent):
    return True


def test_claude_has_no_problem():
    assert W.problems('claude', installed=lambda a: False, verified=lambda a: False, mcp=lambda a: False) == []
    W.refuse('claude')


def test_each_missing_step_is_named():
    why = W.problems('gemini', installed=lambda a: False, verified=lambda a: False, mcp=ok)
    assert why[0] == 'launch: gemini is not installed on this host'
    assert why[1].startswith('tell: the prompt detector of gemini is not verified')
    assert why[2].startswith('revive:') and 'gemini' in why[2]
    why = W.problems('muse', installed=ok, verified=ok, mcp=lambda a: False)
    assert why[0].startswith('needs_input and handoff: muse has no tangentswarm MCP server')


def test_every_other_agent_is_refused_while_revive_is_claude_only():
    """Even with everything else in place, the Needs Input resume is claude --resume only."""
    with pytest.raises(W.UnsupportedAgent, match=r'cannot run muse as a worker yet: revive:'):
        W.refuse('muse', installed=ok, verified=ok, mcp=ok)


def test_an_agent_with_no_problem_is_not_refused(monkeypatch):
    monkeypatch.setattr(W, 'CLAUDE_ONLY', ())
    assert W.refuse('muse', installed=ok, verified=ok, mcp=ok) is None


def test_an_unknown_agent_is_refused():
    assert W.problems('grok')[0].startswith("'grok' is not a worker agent")


def test_registry_adapters_decide_verified():
    assert W._verified('muse') and not W._verified('gemini')


def test_has_swarm_mcp_reads_the_agents_mcp_list(monkeypatch):
    monkeypatch.setattr(registry, 'resolve_binary', lambda a: '/bin/' + a)
    calls = []

    def run(out, rc=0):
        def f(argv, **k):
            calls.append(argv)

            class R:
                returncode, stdout = rc, out
            return R()
        return f
    assert W.has_swarm_mcp('muse', run=run('tangentswarm  http://127.0.0.1:8765/mcp\n'))
    assert calls == [['/bin/muse', 'mcp', 'list']]
    assert not W.has_swarm_mcp('muse', run=run('No MCP servers\n'))
    assert not W.has_swarm_mcp('muse', run=run('tangentswarm', rc=1))
    monkeypatch.setattr(registry, 'resolve_binary', lambda a: None)
    assert not W.has_swarm_mcp('muse', run=run('tangentswarm'))


def test_the_cli_check_prints_the_reasons():
    out = []
    assert W.main(['check', 'claude'], out=out.append) == 0
    assert out == ['claude: the swarm can run it as a worker']
    out.clear()
    assert W.main(['check', 'grok'], out=out.append) == 1


# -- the launch line --------------------------------------------------------------------------

@pytest.mark.parametrize('agent, tail', [
    ('muse', ['/x/muse', '--trust-workspace']),
    ('gemini', ['/usr/bin/env', '--', '/x/gemini']),
])
def test_the_launch_line_per_agent(monkeypatch, agent, tail):
    monkeypatch.setattr(registry, 'resolve_binary', lambda a: f'/x/{a}')
    argv, unit = W.scoped_argv(agent, 'swarm-240-x', 'abc')
    assert unit == 'swarm-swarm-240-x-abc'
    assert argv[:7] == [f'XDG_RUNTIME_DIR={W.RUNTIME_DIR}', 'systemd-run', '--user', '--slice=swarm-workers.slice',
                        '--scope', '--unit=swarm-swarm-240-x-abc', '--']
    assert argv[7:] == tail


def test_the_launch_line_of_a_missing_agent_raises(monkeypatch):
    monkeypatch.setattr(registry, 'resolve_binary', lambda a: None)
    with pytest.raises(registry.AgentError, match='not installed'):
        W.scoped_argv('gemini', 'w', 'u')


# -- the report -------------------------------------------------------------------------------

T0 = 1_700_000_000


def iso(t):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(t, timezone.utc).isoformat().replace('+00:00', 'Z')


def pr(n, labels=(), state='OPEN', merged=None, created=T0):
    return {'number': n, 'state': state, 'createdAt': iso(created), 'mergedAt': iso(merged) if merged else None,
            'labels': [{'name': x} for x in labels]}


def move(store, n, col, at, b=None, repo=TS, error=None):
    b = b or board.for_repo(TS)
    store.add_event('board', 'move', action=col, pr=n, repo=repo, detail={'item': 'I', 'col': col, 'board': b.number},
                    error=error, now=at)


def test_the_report_per_agent():
    s = eventdb.store()
    h = 3600
    # #1 Claude: 2 rounds, the second passes; Auto Review 2 h after its worker start; merged
    W.log_start(1, TS, 'claude', 'tslaunch', now=T0)
    codexrounds.log_round(1, 'a1', 'w', store=s, now=T0 + h, repo=TS)
    codexrounds.result(1, 'a1', 'findings', store=s, now=T0 + h, repo=TS)
    codexrounds.log_round(1, 'a2', 'w', store=s, now=T0 + 2 * h, repo=TS)
    codexrounds.result(1, 'a2', 'clean', store=s, now=T0 + 2 * h, repo=TS)
    move(s, 1, board.IN_PROGRESS, T0)
    move(s, 1, board.AUTO_REVIEW, T0 + 2 * h)
    # #2 Muse: the draft waits 3 h on a memory hold, its worker starts at T0+3h; one Needs Input,
    # Auto Review at T0+9h (6 h after the start), then back to In Progress (reworked); 1 round, clean
    W.log_start(2, TS, 'muse', 'tslaunch', now=T0 + 3 * h)
    W.log_start(2, TS, 'muse', 'tslaunch', now=T0 + 4 * h)  # a later restart: the first start counts
    W.log_start(2, PLAT, 'claude', 'launcher', now=T0)       # platform #2: not tangentswarm #2's
    move(s, 2, board.IN_PROGRESS, T0)
    move(s, 2, board.NEEDS_INPUT, T0 + h)
    move(s, 2, board.AUTO_REVIEW, T0 + 9 * h)
    move(s, 2, board.IN_PROGRESS, T0 + 10 * h)
    move(s, 2, board.AUTO_REVIEW, T0 + 11 * h, error='boom')  # a failed move does not count
    codexrounds.log_round(2, 'b1', 'w', store=s, now=T0 + 6 * h, repo=TS)
    codexrounds.result(2, 'b1', 'clean', store=s, now=T0 + 6 * h, repo=TS)
    # #3: labelled agent:gemini, but its start row says Muse ran it (the row decides); closed
    # unmerged (abandoned); in Auto Review only before its start: time unknown
    W.log_start(3, TS, 'muse', 'tslaunch', now=T0 + 2 * h)
    move(s, 3, board.AUTO_REVIEW, T0 + h)
    # #4 (two agent labels) and #5 (no label, opened by hand) and #6 (a held draft) have no start
    # row: no worker ran for them, so they are in no agent's totals
    move(s, 6, board.AUTO_REVIEW, T0 + h)
    # platform #2 (Claude): its rows must not count for tangentswarm #2
    codexrounds.log_round(2, 'p1', 'w', store=s, now=T0, repo=PLAT)
    codexrounds.result(2, 'p1', 'clean', store=s, now=T0, repo=PLAT)
    move(s, 2, board.NEEDS_INPUT, T0 + h, b=board.DEFAULT, repo=None)  # an old platform row: no repo
    move(s, 1, board.NEEDS_INPUT, T0 + h, repo=None)  # an old Project 6 row: no repo, two repos, not counted
    move(s, 1, board.NEEDS_INPUT, T0 + h, repo='tangentcode/methodology')  # methodology #1
    prs = [(TS, pr(1, merged=T0 + 3 * h, state='MERGED')), (TS, pr(2, ['agent:muse'])),
           (TS, pr(3, ['agent:gemini'], state='CLOSED')), (PLAT, pr(2)),
           (TS, pr(4, ['agent:muse', 'agent:gemini'])), (TS, pr(5, state='MERGED', merged=T0)),
           (TS, pr(6, ['agent:muse']))]
    lines = W.report(prs, W.event_rows(s))
    by = {x['agent']: x for x in lines}
    assert [x['agent'] for x in lines] == ['claude', 'muse']
    assert by['claude'] == dict(agent='claude', started=2, merged=1, rounds_to_pass=1.5, needs_input=1,
                                hours_to_auto=2.0, abandoned=0, reworked=0)
    assert by['muse'] == dict(agent='muse', started=2, merged=0, rounds_to_pass=1.0, needs_input=1,
                              hours_to_auto=6.0, abandoned=1, reworked=1)
    text = W.format_report(lines)
    assert text.splitlines()[0].split()[:3] == ['agent', 'started', 'merged']
    assert W.format_report(W.report([(TS, pr(5))], [])) == 'no PRs in the window'


def test_a_card_move_row_names_its_repo(monkeypatch):
    monkeypatch.setattr(board, '_move', lambda *a: None)
    b6 = board.for_repo(TS)
    board.move_card({}, 'I', board.AUTO_REVIEW, lambda argv: '', n=9, b=b6, repo=TS, kind='issue')
    board.move_card({}, 'I', board.AUTO_REVIEW, lambda argv: '', n=9, kind='issue')
    rows = eventdb.store().rows("event='move'")
    assert [r['repo'] for r in rows] == [TS, PLAT]


def test_the_report_cli_reads_prs_and_rows():
    seen = []

    def fetch(repos, days):
        seen.append((tuple(repos), days))
        return [(TS, pr(5, ['agent:gemini']))]
    out = []
    assert W.main(['report', '--days', '7', '--repo', TS, '--json'], fetch=fetch, rows=lambda: [],
                  out=out.append) == 0
    assert seen == [((TS,), 7.0)]
    assert json.loads(out[0]) == []  # #5 has no worker-start row
    out.clear()
    start = {'event': W.START, 'pr': 5, 'repo': TS, 'action': 'gemini', 'received': T0, 'body': '{}'}
    W.main(['report', '--json'], fetch=fetch, rows=lambda: [start], out=out.append)
    assert json.loads(out[0])[0]['agent'] == 'gemini'
    out.clear()
    W.main(['report'], fetch=fetch, rows=lambda: [start], out=out.append)
    assert out[0].splitlines()[1].split()[:3] == ['gemini', '1', '0']
    assert out[0].splitlines()[1].split()[3] == '-'  # no Codex pass: shown as -
    out.clear()
    W.main(['report'], fetch=lambda r, d: [], rows=lambda: [], out=out.append)
    assert out == ['no PRs in the window']


def test_fetch_prs_asks_gh_per_repo():
    calls = []

    def run(argv, **k):
        calls.append(argv)

        class R:
            returncode, stdout, stderr = 0, json.dumps([pr(7)]), ''
        return R()
    got = W.fetch_prs([TS, PLAT], 30, now=T0, run=run)
    assert [r for r, _ in got] == [TS, PLAT]
    assert calls[0][:5] == ['gh', 'pr', 'list', '-R', TS] and calls[0][calls[0].index('--search') + 1].startswith('created:>=')


def test_a_needs_input_report_moves_the_card_with_its_pr_number():
    """Codex on PR #240: agent_report moved the card with no PR number, so the report missed it.
    n is now required by board.move_card and stophook.move_card: a call without it fails."""
    from tangentswarm import stophook
    with pytest.raises(TypeError):
        board.move_card({}, 'I', board.NEEDS_INPUT, lambda argv: '')
    with pytest.raises(TypeError):
        stophook.move_card({}, 'I', board.NEEDS_INPUT, lambda argv: '')


def test_every_move_card_call_passes_the_pr_number():
    """The neighbor callers: every move_card call in the package names n."""
    import ast
    import pathlib
    import tangentswarm
    missing = []
    for path in pathlib.Path(tangentswarm.__file__).parent.rglob('*.py'):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call) and getattr(node.func, 'attr', getattr(node.func, 'id', None)) == 'move_card':
                if not any(k.arg == 'n' for k in node.keywords):
                    missing.append(f"{path.name}:{node.lineno}")
    assert missing == []


def test_log_start_writes_one_row():
    W.log_start(7, TS, 'muse', 'tslaunch', now=T0)
    rows = eventdb.store().rows(f"event='{W.START}'")
    assert [(r['pr'], r['repo'], r['action'], r['source']) for r in rows] == [(7, TS, 'muse', 'tslaunch')]


# -- tangentswarm #275: a send-back from Human Review or Ready counts as rework -------------------


def sendback(store, n, kind, at, repo=TS, error=None):
    store.add_event('webhook', W.SENDBACK, action=kind, pr=n, repo=repo, detail={'at': iso(at)}, error=error, now=at)


@pytest.mark.parametrize('kind', ['reject', 'sendback'])  # Human Review -> In Progress; Ready -> In Progress
def test_a_send_back_row_counts_the_pr_as_reworked_once(kind):
    s = eventdb.store()
    W.log_start(7, TS, 'claude', 'tslaunch', now=T0)
    move(s, 7, board.AUTO_REVIEW, T0 + 10)
    sendback(s, 7, kind, T0 + 20)
    sendback(s, 7, kind, T0 + 20)  # a duplicate webhook delivery: still one reworked PR
    W.log_start(8, TS, 'claude', 'tslaunch', now=T0)  # no send-back: not reworked
    move(s, 8, board.AUTO_REVIEW, T0 + 10)
    lines = W.report([(TS, pr(7)), (TS, pr(8))], W.event_rows(s))
    assert [(x['agent'], x['started'], x['reworked']) for x in lines] == [('claude', 2, 1)]


def test_a_send_back_with_no_auto_review_move_row_still_counts():
    """The card reached Human Review or Ready without a move_card row (a hand move): the send-back
    alone shows the rework."""
    s = eventdb.store()
    W.log_start(7, TS, 'claude', 'tslaunch', now=T0)
    sendback(s, 7, 'reject', T0 + 20)
    assert W.pr_stats(pr(7), TS, W.event_rows(s))['reworked'] is True


def test_a_send_back_of_another_repo_is_not_this_prs():
    s = eventdb.store()
    W.log_start(7, TS, 'claude', 'tslaunch', now=T0)
    sendback(s, 7, 'reject', T0 + 20, repo='tangentcode/methodology')  # methodology #7
    sendback(s, 7, 'sendback', T0 + 20, repo=None)  # no repo: platform's, not tangentswarm #7
    assert W.pr_stats(pr(7), TS, W.event_rows(s))['reworked'] is False
