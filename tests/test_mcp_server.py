import anyio

from tangentswarm import mcp_server


def tool_names():
    return [t.name for t in anyio.run(mcp_server.build_server().list_tools)]


def test_expected_tools_registered():
    names = tool_names()
    for expected in ['list_sessions', 'list_panes', 'capture_pane', 'send_keys', 'tmux_action', 'list_agents',
                     'start_agent', 'list_worktrees', 'remove_worktree', 'agent_status',
                     'pane_ready', 'wait_for_idle',
                     'tell_agent', 'swarm_status', 'tell_worker', 'cloud_list_sessions',
                     'cloud_send_message', 'cloud_get_latest_response', 'cloud_wait_for_response']:
        assert expected in names


def test_no_kill_tools():
    assert not [n for n in tool_names() if 'kill' in n.lower()]


def test_no_arbitrary_command_tool():
    names = tool_names()
    assert 'shell_exec' not in names and not [n for n in names if 'exec' in n.lower()]
    assert not hasattr(mcp_server, 'shell_exec')


def test_every_tool_has_a_scope():
    names = set(tool_names())
    assert names == set(mcp_server.TOOL_SCOPES)
    assert mcp_server.TOOL_SCOPES['tell_agent'] == 'tangentswarm:shell'
    assert mcp_server.TOOL_SCOPES['send_keys'] == 'tangentswarm:shell'
    assert mcp_server.TOOL_SCOPES['tmux_action'] == 'tangentswarm:shell'
    assert mcp_server.TOOL_SCOPES['capture_pane'] == 'tangentswarm:read'
    assert mcp_server.TOOL_SCOPES['list_sessions'] == 'tangentswarm:read'



def test_no_free_command_tools():
    names = tool_names()
    assert 'new_session' not in names and 'new_window' not in names


def test_start_agent_schema_is_an_enum_without_command():
    tools = {t.name: t for t in anyio.run(mcp_server.build_server().list_tools)}
    props = tools['start_agent'].input_schema['properties'] if hasattr(tools['start_agent'], 'input_schema') \
        else tools['start_agent'].inputSchema['properties']
    assert set(props) == {'agent', 'repo', 'branch', 'session', 'window_name'}
    assert set(props['agent']['enum']) == {'claude', 'muse', 'grok', 'gemini', 'codex'}
    send = tools['send_keys']
    sprops = send.input_schema['properties'] if hasattr(send, 'input_schema') else send.inputSchema['properties']
    assert 'command' not in sprops


# ---- tangentswarm #900: the read-only board and status tools (tests/test_status_client.py has the rules)

STATUS_TOOLS = ['status_page_health', 'list_boards', 'board_cards', 'merge_queue', 'why_card_waits', 'swarm_windows',
                'usage_limits', 'worker_transcript', 'parked_screen', 'recently_touched', 'merged_prs', 'issue_events']


def test_status_tools_are_registered_read_only_and_described():
    tools = {t.name: t for t in anyio.run(mcp_server.build_server().list_tools)}
    for name in STATUS_TOOLS:
        assert mcp_server.TOOL_SCOPES[name] == 'tangentswarm:read'
        assert tools[name].description
        assert name in mcp_server.INSTRUCTIONS


def test_status_tool_passes_each_argument_to_its_reader(monkeypatch):
    # the wrappers pass by position: a swapped order would filter on the wrong field
    import inspect
    for name in STATUS_TOOLS:
        reader = getattr(mcp_server.status_client, 'health' if name == 'status_page_health' else name)
        tool = getattr(mcp_server, name)
        params = inspect.signature(reader).parameters
        assert list(inspect.signature(tool).parameters) == list(params), name
        assert [p.default for p in inspect.signature(tool).parameters.values()] == [p.default for p in params.values()]
        got = {}

        def fake(*a, _params=tuple(params), _got=got):
            _got.update(zip(_params, a, strict=True))
            return {}
        monkeypatch.setattr(mcp_server.status_client, reader.__name__, fake)
        want = {p: f'value of {p}' for p in params}
        anyio.run(lambda t=tool, w=want: t(**w))
        assert got == want, name


def test_a_status_tool_reports_a_page_that_is_down(monkeypatch):
    import pytest
    from tangentswarm import status_client

    def refuse(url, timeout):
        raise ConnectionRefusedError(111, 'Connection refused')
    monkeypatch.setattr(status_client, 'urlopen', refuse)
    with pytest.raises(mcp_server.ToolError, match='not reachable'):
        anyio.run(mcp_server.list_boards)
    down = anyio.run(mcp_server.status_page_health)
    assert down['ok'] is False and 'not reachable' in down['error']
