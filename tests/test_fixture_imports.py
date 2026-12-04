"""tangentswarm #174: an autouse fixture is never shared by importing it from another test module.

PR #175 hit a merge conflict on the line `from test_refill import ..., codex_reads, ...`: one
branch added the autouse fixture to the line, main added a helper. An autouse fixture shared
that way is also silent when it is missed: a module that does not import it runs without it
and no test says so. Fixtures that more than one module needs live in conftest.py.
"""
import ast
import os

TESTS = os.path.dirname(os.path.abspath(__file__))


def autouse_fixtures(tree):
    """The names of the autouse fixtures that a test module defines."""
    names = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef):
            continue
        for dec in node.decorator_list:
            if isinstance(dec, ast.Call) and any(
                    k.arg == 'autouse' and isinstance(k.value, ast.Constant) and k.value.value is True
                    for k in dec.keywords):
                names.add(node.name)
    return names


def modules():
    for name in sorted(os.listdir(TESTS)):
        if name.endswith('.py') and name.startswith('test_'):
            with open(os.path.join(TESTS, name)) as f:
                yield name[:-3], ast.parse(f.read(), name)


def bad_imports(trees):
    """(module, source module, fixture) for each autouse fixture imported from another test module."""
    autouse = {mod: autouse_fixtures(tree) for mod, tree in trees.items()}
    bad = []
    for mod, tree in trees.items():
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module in autouse:
                bad += [(mod, node.module, a.name) for a in node.names if a.name in autouse[node.module]]
    return bad


def test_no_test_module_imports_an_autouse_fixture_of_another():
    assert bad_imports(dict(modules())) == []


def test_the_check_finds_an_imported_autouse_fixture():
    src = ast.parse('import pytest\n@pytest.fixture(autouse=True)\ndef reads(monkeypatch):\n    return {}\n')
    user = ast.parse('from test_src import helper, reads  # noqa: F401\n')
    assert bad_imports({'test_src': src, 'test_user': user}) == [('test_user', 'test_src', 'reads')]


def test_a_plain_fixture_or_helper_import_is_fine():
    src = ast.parse('import pytest\n@pytest.fixture\ndef wt(tmp_path):\n    return tmp_path\ndef helper():\n    pass\n')
    user = ast.parse('from test_src import helper, wt  # noqa: F401\n')
    assert bad_imports({'test_src': src, 'test_user': user}) == []
