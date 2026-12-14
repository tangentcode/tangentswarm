"""tangentswarm #470: the thread check of the conftest's no_thread_left, as plain functions.

tangentswarm #604: a test of the guard calls these in-process. It does not start a nested
pytest, which under the load of a full deploy run did not finish in time."""
import threading
import time


def snapshot():
    """The threads that run now."""
    return set(threading.enumerate())


def left_threads(before, grace, clock=time.monotonic):
    """The threads that are not in before and still run after grace s in all."""
    end = clock() + grace
    left = []
    for t in threading.enumerate():
        if t in before or t is threading.current_thread():
            continue
        t.join(max(0.0, end - clock()))
        if t.is_alive():
            left.append(t)
    return left


def left_failure(before, grace):
    """The failure text for the threads left running, or ''."""
    left = left_threads(before, grace)
    if not left:
        return ''
    return ('the test left threads running (stop them in its teardown): '
            + ', '.join(f"{t.name} ({getattr(t, '_target', None)})" for t in left))
