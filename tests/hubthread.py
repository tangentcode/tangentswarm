"""tangentswarm #470: a real hub in a thread for one test, stopped at the end.

A hub thread that runs on after its test makes every later os.fork() in the suite a fork of a
threaded process, which can deadlock the child (the Dec 9 deploy test run hung). running_hub
shuts the server down and joins the thread."""
import contextlib
import threading

from tangentswarm.queue.hub import run_hub


@contextlib.contextmanager
def running_hub(db):
    """Yields the hub URL; the hub stops when the block ends."""
    ready, box = threading.Event(), {}

    def on_ready(port):
        box['port'] = port
        ready.set()
    t = threading.Thread(target=run_hub, args=(db,), daemon=True,
                         kwargs={'port': 0, 'ready': on_ready, 'on_server': lambda s: box.update(server=s)})
    t.start()
    try:
        assert ready.wait(5), 'hub did not start'
        yield f"http://127.0.0.1:{box['port']}"
    finally:
        if 'server' in box:
            box['server'].shutdown()
        t.join(10)
