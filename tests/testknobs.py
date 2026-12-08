"""tangentswarm #321: the config knobs of one test run.

TANGENTSWARM_TEST_KNOBS is a list of NAME=VALUE pairs, split by commas or spaces, for example
'SWARM_P6_LIVE_TARGET=10,SWARM_MAX_CLAUDES=13'. conftest.py puts them in the environment before
any tangentswarm import, so the modules read them as the live services would. Only SWARM_*
names are taken: the state paths and the auth settings (TANGENTSWARM_*) stay under the fixtures.
"""

ACTIVE = {}  # the knobs of this run: conftest.py fills it; read-only for tests


def parse_knobs(text):
    """{name: value} of a TANGENTSWARM_TEST_KNOBS string. A bad pair raises ValueError, so a typo
    in a guard run fails loudly instead of running the defaults."""
    knobs = {}
    for pair in text.replace(',', ' ').split():
        name, sep, value = pair.partition('=')
        if not sep or not name.startswith('SWARM_') or not value:
            raise ValueError(f"TANGENTSWARM_TEST_KNOBS: bad pair {pair!r} (want SWARM_NAME=value)")
        knobs[name] = value
    return knobs
