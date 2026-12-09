"""tangentswarm #470: let the deploy name the test that hangs.

The deploy's test run sets TANGENTSWARM_TEST_CURRENT to a file path (deploy.CURRENT_ENV). At the
start of each test the conftest writes the test's node id to that file (written to a temp file,
then renamed). The file's mtime is the test's start, so the deploy sees which test runs and for
how long, and stops the run when one test runs past its per-test limit.

Before the kill the deploy sends DUMP_SIGNAL: faulthandler then writes the stack of every thread
to the file PATH + STACK_SUFFIX (not to stderr: pytest captures it, and the capture is lost in
the kill), and the deploy adds it to the report, so it shows where the test hangs. No thread
runs in the test process for this (a watchdog thread would make every os.fork() in the suite a
fork of a threaded process).
A local run without the variable does nothing.
"""
import faulthandler
import os
import signal

ENV = 'TANGENTSWARM_TEST_CURRENT'
DUMP_SIGNAL = signal.SIGUSR2
STACK_SUFFIX = '.stack'
PATH = None
_stack = None  # the open stack file: faulthandler writes to its fd


def install(path):
    """Turn the watch on when path is set (the deploy's run). Returns path."""
    global PATH, _stack
    PATH = path or None
    if PATH:
        _stack = open(PATH + STACK_SUFFIX, 'w')
        faulthandler.register(DUMP_SIGNAL, file=_stack, all_threads=True)
        started('(collecting)')
    return PATH


def started(nodeid):
    if not PATH:
        return
    tmp = f"{PATH}.{os.getpid()}.tmp"
    try:
        with open(tmp, 'w') as f:
            f.write(nodeid + '\n')
        os.replace(tmp, PATH)
    except OSError:
        pass
