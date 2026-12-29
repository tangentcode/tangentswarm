"""tangentswarm #1002: a test module that reads the clock when it is imported keeps that time for
the whole suite run. A test that runs late then sees a record that is too old for its time window,
and fails. Read the clock in a fixture or in the test."""
import ast
import pathlib

import pytest

TESTS = pathlib.Path(__file__).parent
CLOCKS = {'time', 'time_ns', 'monotonic', 'monotonic_ns', 'now', 'utcnow', 'today', 'gmtime', 'localtime'}


def import_clocks(node):
    """The lines of the clock calls that run at import: not in the body of a function or lambda,
    but in its decorators and its default values."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
        a = node.args
        run = [*getattr(node, 'decorator_list', ()), *a.defaults, *filter(None, a.kw_defaults)]
    else:
        run = ast.iter_child_nodes(node)
    lines = [n for c in run for n in import_clocks(c)]
    if isinstance(node, ast.Call):
        f = node.func
        if (f.attr if isinstance(f, ast.Attribute) else getattr(f, 'id', None)) in CLOCKS:
            lines.append(node.lineno)
    return lines


def test_no_test_module_reads_the_clock_at_import():
    found = [f'{p.relative_to(TESTS)}:{n}' for p in sorted(TESTS.rglob('*.py'))
             for n in import_clocks(ast.parse(p.read_text()))]
    assert not found, f'read the clock in a fixture or in the test (#1002): {found}'


@pytest.mark.parametrize('code,found', [
    ('NOW = int(time.time()) - 100', True),
    ("RACES = {'x': ({'finished': int(time())}, 'hold')}", True),
    ('class A:\n    at = datetime.now(timezone.utc)', True),
    ('def f(at=time.time()):\n    pass', True),
    ("@pytest.mark.parametrize('at', [time.time()])\ndef test_x(at):\n    pass", True),
    ('def f():\n    return time.time()', False),
    ("RACES = {'x': lambda: time.time()}", False),
    ('def f(clock=time.monotonic):\n    pass', False)])
def test_the_check_finds_only_a_clock_call_that_runs_at_import(code, found):
    assert bool(import_clocks(ast.parse(code))) is found
