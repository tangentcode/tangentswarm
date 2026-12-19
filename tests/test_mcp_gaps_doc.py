"""docs/mcp-gaps.md must not lie about the MCP tools (tangentswarm #435)."""
import re
import subprocess
from pathlib import Path

import pytest

from tangentswarm import agent_mcp_server, mcp_server, worker_mcp, worktrees

DOC = Path(__file__).resolve().parent.parent / 'docs' / 'mcp-gaps.md'
VERDICTS = ('covered', 'partly covered', 'missing')
TOOL_NAME = re.compile(r'^[a-z][a-z0-9_]*$')


def tool_names():
    return {fn.__name__ for mod in (mcp_server, agent_mcp_server, worker_mcp) for fn in mod.TOOLS}


def rows(text=None):
    """(operation, verdict cell) for each table row of the doc."""
    text = DOC.read_text() if text is None else text
    out = []
    for line in text.splitlines():
        if not line.startswith('| ') or line.startswith('| Operation') or line.startswith('|---'):
            continue
        cells = [c.strip() for c in line.strip().strip('|').split(' | ')]
        assert len(cells) == 3, line
        out.append((cells[0], cells[2]))
    return out


def verdict(cell):
    for v in sorted(VERDICTS, key=len, reverse=True):
        if cell.startswith(v):
            return v
    return None


def named_tools(cell):
    return [t for t in re.findall(r'`([^`]+)`', cell) if TOOL_NAME.match(t)]


def test_every_row_has_a_verdict():
    rs = rows()
    assert rs
    for op, cell in rs:
        assert verdict(cell), f'{op}: MCP? cell must start with one of {VERDICTS}: {cell!r}'


def test_covered_rows_name_a_tool_and_every_named_tool_exists():
    names = tool_names()
    for op, cell in rows():
        tools = named_tools(cell)
        if verdict(cell) in ('covered', 'partly covered'):
            assert tools, f'{op}: a covered row must name its tool'
        for t in tools:
            assert t in names, f'{op}: {t} is not a tool of any MCP server'


def test_named_tool_check_catches_a_made_up_tool():
    fake = '| Op | how | covered: `merge_pr` |\n'
    (op, cell), = rows(fake)
    assert named_tools(cell) == ['merge_pr']
    assert 'merge_pr' not in tool_names()


def test_summary_counts_match_the_tables():
    rs = rows()
    counts = {v: sum(1 for _, c in rs if verdict(c) == v) for v in VERDICTS}
    text = DOC.read_text()
    for label, v in (('Covered', 'covered'), ('Partly covered', 'partly covered'),
                     ('Missing', 'missing')):
        m = re.search(rf'^- {label}: (\d+) of (\d+)', text, re.M)
        assert m, f'summary line for {label} is gone'
        assert (int(m.group(1)), int(m.group(2))) == (counts[v], len(rs)), label


def test_no_kill_tool_so_kill_stays_missing():
    # The doc says kill is missing by design; a kill tool would make it lie.
    assert not [n for n in tool_names() if 'kill' in n]
    kill = [c for op, c in rows() if op.startswith('Kill')]
    assert kill and verdict(kill[0]) == 'missing'



def _sh(*args, cwd):
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def test_start_agent_repairs_a_clean_detached_checkout(tmp_path, monkeypatch):
    # Codex on #706: the repair row said "missing", but start_agent (spawn_agent ->
    # _ensure_locked -> sync_default -> switch_back, #420) puts a clean detached plain
    # checkout back on its default branch. Run that path for real; stop before tmux.
    for k, v in {'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@example.com',
                 'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@example.com',
                 'GIT_CONFIG_GLOBAL': str(tmp_path / 'gitconfig'), 'GIT_CONFIG_NOSYSTEM': '1'}.items():
        monkeypatch.setenv(k, v)
    seed = tmp_path / 'seed'
    seed.mkdir()
    _sh('git', 'init', '-q', '-b', 'main', cwd=seed)
    (seed / 'README').write_text('x')
    _sh('git', 'add', '.', cwd=seed)
    _sh('git', 'commit', '-q', '-m', 'one', cwd=seed)
    origin = tmp_path / 'origin.git'
    _sh('git', 'clone', '-q', '--bare', str(seed), str(origin), cwd=tmp_path)
    top = tmp_path / 'ver'
    top.mkdir()
    _sh('git', 'clone', '-q', str(origin), 'proj', cwd=top)
    repo = str((top / 'proj').resolve())
    _sh('git', 'checkout', '-q', '--detach', 'HEAD', cwd=repo)
    assert _sh('git', 'branch', '--show-current', cwd=repo) == ''
    monkeypatch.setenv('TANGENTSWARM_AGENT_ROOT', str(top))
    monkeypatch.setattr(worktrees, '_all_panes', lambda: [])
    monkeypatch.setattr(worktrees.registry, 'launch_argv', lambda agent: ['true'])

    class Reached(Exception):
        pass
    real = worktrees._ensure_locked

    def ensure_then_stop(*a, **kw):
        real(*a, **kw)
        raise Reached()
    monkeypatch.setattr(worktrees, '_ensure_locked', ensure_then_stop)
    with pytest.raises(Reached):
        worktrees.spawn_agent('claude', 'proj', 'feat', top=str(top))
    assert _sh('git', 'branch', '--show-current', cwd=repo) == 'main'

    repair = [c for op, c in rows() if op.startswith('Repair a checkout')]
    assert repair and verdict(repair[0]) == 'partly covered'
    assert 'start_agent' in named_tools(repair[0])
