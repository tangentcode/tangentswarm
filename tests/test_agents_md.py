"""AGENTS.md (tangentswarm #161): Codex review guidelines, the pre-ready self-check and the
one-test-per-class rule. Reads the file only, no network."""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TEXT = (ROOT / 'AGENTS.md').read_text()


def section(title):
    m = re.search(r'^(#+) ' + re.escape(title) + r'\n', TEXT, re.M)
    assert m, f'AGENTS.md has no section {title!r}'
    end = re.compile(r'^#{1,%d} ' % len(m.group(1)), re.M).search(TEXT, m.end())
    return TEXT[m.end():end.start() if end else len(TEXT)]


def test_section_stops_at_the_next_heading():
    assert '## Review guidelines' not in section('Tests')
    assert 'Qualify keys by repo' in section('Pre-ready self-check')
    assert 'interleaving test' not in section('Tests')


def test_ascii_only():
    bad = sorted({c for c in TEXT if ord(c) > 127})
    assert not bad, bad


@pytest.mark.parametrize('rule', [
    'Focus on correctness',
    "Review the PR's changed lines and their direct effects",
    'On re-review, look only at what changed since the last reviewed commit',
    '`file:line` evidence and a concrete failure scenario',
    'At most 3 P2s per review',
    'Start the summary with the number of findings',
    'After 3 review rounds on a PR',
    'Know what failure looks like here',
])
def test_review_guidelines_match_platform(rule):
    assert rule in section('Review guidelines')


def test_review_guidelines_point_at_the_self_check():
    body = section('Review guidelines')
    assert 'pre-ready self-check' in body
    for term in ('stale state', 'read-modify-write', 'recorded before the outcome',
                 'qualified by repo', 'out-of-order or duplicate', 'not released on a failure path'):
        assert term in body, term


@pytest.mark.parametrize('n, head, issues', [
    (1, 'Recheck state right before each action', ['#68', '#117', '#138']),
    (2, 'Take the lock for every read-modify-write of shared state files',
     ['#66', '#71', '#103', '#117']),
    (3, 'Record the outcome, not the attempt', ['#90', '#108', '#129', '#147']),
    (4, 'Qualify keys by repo', ['#79', '#90', '#108', '#128']),
    (5, 'Handle out-of-order and duplicate webhooks and events', ['#66', '#71', '#103', '#117']),
    (6, 'Release every claim, lock or label on each failure path', ['#455', '#491', '#583']),
])
def test_self_check_classes(n, head, issues):
    body = section('Pre-ready self-check')
    m = re.search(r'^%d\. \*\*%s\.\*\*(.*?)(?=^\d+\. |^#|\Z)' % (n, re.escape(head)), body, re.M | re.S)
    assert m, f'class {n} missing'
    for i in issues:
        assert i in m.group(1), (n, i)


def test_one_test_per_touched_class():
    body = section('One test per touched class')
    assert 'interleaving test for classes 1, 2 and 5' in body
    assert 'failure-path test for classes 3, 4 and 6' in body
    assert 'every claim, lock or label is released' in body
    assert 'fails without the fix' in body


def test_self_check_runs_before_the_first_codex_review_with_the_edge_case_checklist():
    """tangentswarm #583: the self-review comes before the first Codex round, with the brief's checklist."""
    from tangentswarm import edgecases
    body = section('Pre-ready self-check')
    assert 'before the first `@codex review`' in body and 'edge-case checklist' in body
    for name, _ in edgecases.ITEMS:
        assert name.lower() in body.lower(), name
    assert 'P0/P1 findings' in body


def test_test_section_names_real_command_and_fakes():
    body = section('Tests')
    assert '~/.venvs/swarm-tmux/bin/python -m pytest' in body
    for fake in re.findall(r'`(\w+\.py)`', body):
        assert (ROOT / 'tests' / fake).is_file(), fake
