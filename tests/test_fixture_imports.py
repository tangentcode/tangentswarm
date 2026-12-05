"""tangentswarm #154: a merge of main into the #154 branch conflicted on one import line in
test_fill.py. The line had to name the autouse fixture codex_reads, so that it ran in
test_fill too, and main changed the same line for #167. A fixture shared by test modules
lives in conftest.py, and a module turns it on with pytest.mark.usefixtures. These tests
stop a new import of a fixture by name from another test module."""
import ast
import pathlib

TESTS = pathlib.Path(__file__).parent

# The neighbors of the same class that were there before #154. Each one is an import line
# that must name a fixture. Move one to conftest.py, then take it off this list.
KNOWN = {
    ('test_needsinput', 'test_stophook', 'wt'),
    ('test_spool', 'test_stophook', 'wt'),
    ('test_worker_mcp', 'test_stophook', 'wt'),
    ('test_one_claude', 'test_slots', 'wt'),
    ('test_one_claude', 'test_worktrees', 'claude_bin'),
    ('test_one_claude', 'test_worktrees', 'w'),
    ('test_submit', 'test_swarm_tools', 'control'),
    ('test_scope', 'test_registry', 'fake_bins'),
    ('test_scope', 'test_registry', 'root'),
    ('test_top_ready', 'test_premerge', 'world'),
}


def _is_fixture(dec):
    node = dec.func if isinstance(dec, ast.Call) else dec
    return (isinstance(node, ast.Attribute) and node.attr == 'fixture') or \
        (isinstance(node, ast.Name) and node.id == 'fixture')


def fixtures_of(tree):
    return {f.name for f in ast.walk(tree) if isinstance(f, ast.FunctionDef)
            and any(_is_fixture(d) for d in f.decorator_list)}


def fixture_imports(tests=TESTS):
    """(importer, module, name) for each fixture one test module imports from another."""
    trees = {p.stem: ast.parse(p.read_text()) for p in tests.glob('test_*.py')}
    found = set()
    for importer, tree in trees.items():
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module in trees:
                names = fixtures_of(trees[node.module])
                found |= {(importer, node.module, a.name) for a in node.names if a.name in names}
    return found


def test_no_new_fixture_is_imported_from_another_test_module():
    new = fixture_imports() - KNOWN
    assert not new, f'put these fixtures in conftest.py and use pytest.mark.usefixtures: {sorted(new)}'


def test_the_known_list_has_no_stale_entry():
    assert not KNOWN - fixture_imports(), 'a known import is gone: take it off KNOWN'


def test_the_check_finds_a_fixture_import_and_an_autouse_one(tmp_path):
    (tmp_path / 'test_a.py').write_text(
        'import pytest\n\n@pytest.fixture(autouse=True)\ndef reads():\n    return {}\n\n'
        '@pytest.fixture\ndef wt():\n    return 1\n\ndef helper():\n    return 2\n')
    (tmp_path / 'test_b.py').write_text('from test_a import helper, reads, wt\n')
    assert fixture_imports(tmp_path) == {('test_b', 'test_a', 'reads'), ('test_b', 'test_a', 'wt')}


def test_codex_reads_is_shared_from_conftest_not_imported():
    assert not any(name == 'codex_reads' for _, _, name in fixture_imports())
    assert 'codex_reads' in fixtures_of(ast.parse((TESTS / 'conftest.py').read_text()))
