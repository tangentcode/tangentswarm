"""runners: a cloud agent gets the local brief and relays, with only the runner lines swapped (#190)."""
import pytest

from tangentswarm import gatechecks, prbody, runners, webhook
from tangentswarm.launcher import brief_text

ARGS = (190, 'Cloud agents get the same brief', 'cloud-agents-get-same', 196)
LOCAL_ONLY = ('report_status', 'test-slot', "'#W'", 'tmux display-message', 'in your pane', 'swarm-agent MCP')


def test_local_brief_is_unchanged_by_default():
    assert brief_text(*ARGS) == brief_text(*ARGS, runner='local') == runners.for_runner(brief_text(*ARGS))


def test_cloud_brief_comes_from_the_same_function_and_differs_only_in_the_swaps():
    local, cloud = brief_text(*ARGS), brief_text(*ARGS, runner='cloud')
    assert cloud != local
    rebuilt = local
    for old, new in runners.SWAPS:
        rebuilt = rebuilt.replace(old.format(pr=196), new.format(pr=196))
    assert rebuilt == cloud
    # every other line is word for word the local one
    assert [ln for ln in local.splitlines() if not any(o.format(pr=196) in ln for o, _ in runners.SWAPS)] == \
           [ln for ln in cloud.splitlines() if not any(n.format(pr=196) in ln for _, n in runners.SWAPS)]


def test_every_swap_matches_the_text_it_is_for():
    """A rule edited in launcher or webhook without its swap would leave a local line in the
    cloud text: each local line must still be found in the real text."""
    local = brief_text(*ARGS) + webhook.ROOT_CAUSE
    for old, _ in runners.SWAPS:
        assert old.format(pr=196) in local, old[:60]


def test_cloud_brief_has_no_local_only_lines_and_keeps_every_shared_rule():
    cloud = brief_text(*ARGS, runner='cloud')
    for word in LOCAL_ONLY:
        assert word not in cloud, word
    for rule in (gatechecks.SCRATCH_RULE, gatechecks.SHOTS_RULE, gatechecks.STATUS_RULE, prbody.RULE):
        assert rule in cloud
    assert 'swarm-shots' in cloud and 'NEEDS-INPUT' in cloud and 'PR #196' in cloud


def test_the_codex_and_ci_relay_gets_the_same_swap():
    cloud = runners.for_runner(webhook.ROOT_CAUSE, 'cloud', 196)
    assert 'report_status' not in cloud and runners.CLOUD_DONE in cloud
    assert cloud.startswith('ROOT-CAUSE RULE: fix the root cause')


def test_an_unknown_runner_is_refused():
    with pytest.raises(ValueError):
        runners.for_runner('x', 'cursor')
