"""tangentswarm #470: run a small test file in its own pytest, with this suite's conftest.

The guards of tests/conftest.py (no real gh/minbot/sudo, no thread left running, the running
test written for the deploy) act on whole tests, so a test of a guard runs a test file in a
child pytest and checks how that run ends."""
import os
import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parent


def write(tmp_path, body, name='test_inner.py'):
    """The inner test dir: body as one test file. Returns the file."""
    d = tmp_path / 'inner'
    d.mkdir(exist_ok=True)
    f = d / name
    f.write_text(body)
    return f


def argv(test_file):
    return [sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider', '-p', 'conftest',
            '--rootdir', str(test_file.parent), str(test_file)]


def env(extra=None):
    """This suite's tests dir and checkout on PYTHONPATH (the conftest as a plugin), the
    caller's settings, and extra."""
    e = dict(os.environ, PYTHONPATH=os.pathsep.join([str(TESTS), str(TESTS.parent)]),
             PYTHONDONTWRITEBYTECODE='1')
    e.pop('PYTEST_CURRENT_TEST', None)
    e.pop('PYTEST_ADDOPTS', None)
    e.update(extra or {})
    return e
