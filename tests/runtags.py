"""tangentswarm #997: run tags for tests that start or end tagged processes.

localtests.end_run and end_all look for a tag in every process of the host, and more than one
copy of this suite can run on it at once (a worker, a merge gate, the deploy). With a fixed tag
one copy kills the children of the other, so each tag is made new here."""
import uuid


def new_tag(name):
    """A run tag that no other test and no other test run has: <name>-<uuid>."""
    return f'{name}-{uuid.uuid4().hex}'
