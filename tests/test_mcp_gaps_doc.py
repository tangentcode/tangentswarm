"""docs/mcp-gaps.md must not lie about the MCP tools (tangentswarm #435)."""
import re
from pathlib import Path

from tangentswarm import agent_mcp_server, mcp_server, worker_mcp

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
