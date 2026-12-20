"""tangentswarm #774: a revive that asks for the other update method than the PR's brief gets the
brief's method, so the worker does not stop on a rebase-or-merge menu."""
import pytest

from tangentswarm import board, launcher, slots, updaterule as U
from tangentswarm import p6launch as L
from test_p6launch import TS

# The prompt of the incident (platform #1109, methodology #420).
INCIDENT = ("Your branch currently conflicts with main. Please rebase onto origin/main, run your targeted "
            "tests through ~/bin/test-slot, push, and mark PR #1109 ready for review once checks pass.")


def _asks_rebase(text):
    """The text minus the swarm note, so only the caller's own words count."""
    return 'rebase' in text.split('(Swarm note:')[0].lower()


def test_the_incident_prompt_says_merge_and_not_rebase():
    out = U.guard(INCIDENT)
    assert not _asks_rebase(out)
    assert 'Please merge origin/main, run your targeted tests' in out
    assert out.endswith(U.MERGE_NOTE) and 'Do not stop to ask' in out


@pytest.mark.parametrize('ask', [
    'Rebase onto main and push.', 'rebase on origin/main', 'Please rebase your branch on top of main.',
    'rebase it against the latest main, then push', 'You need to rebase and push again.',
    'Do not force-push. Rebase onto main.',  # a negation in an earlier sentence does not count
])
def test_every_positive_rebase_ask_becomes_a_merge(ask):
    out = U.guard(ask)
    assert not _asks_rebase(out) and 'merge origin/main' in out and out.endswith(U.MERGE_NOTE)


@pytest.mark.parametrize('text', [
    'Do not rebase and do not force-push.', 'merge origin/main (a merge commit; NO rebase, NO force-push)',
    'Merge main instead of rebase.', 'never rebase this branch', 'Fix the Codex finding on line 40.',
    'the prebase step and rebase/ dir are unrelated', 'It was rebased onto main last week.',
])
def test_a_negated_or_absent_rebase_is_left_as_it_is(text):
    assert U.guard(text) == text


def test_a_project6_merge_ask_becomes_a_rebase():
    out = U.guard('Please merge origin/main into your branch and push.', merge=False)
    assert 'Please rebase on origin/main and push.' in out and out.endswith(U.REBASE_NOTE)
    assert 'merge origin/main' not in out.split('(Swarm note:')[0]


@pytest.mark.parametrize('text', [
    'Rebase on origin/main. Do not merge main into the branch.', 'Fix the merge conflict and push.',
    'Comment MERGE-READY when done.',
])
def test_a_project6_text_without_a_merge_ask_is_left_as_it_is(text):
    assert U.guard(text, merge=False) == text


def test_the_guard_is_idempotent():
    """A held revive is queued and sent again later: guarding twice adds no second note."""
    once = U.guard(INCIDENT)
    assert U.guard(once) == once
    p6 = U.guard('merge main into it', merge=False)
    assert U.guard(p6, merge=False) == p6


def test_swarm_revive_guards_free_text_by_the_board_of_the_pr(monkeypatch):
    calls = []
    monkeypatch.setattr(slots, 'revive', lambda n, text, **kw: calls.append(('platform', text)) or 0)
    monkeypatch.setattr(slots, 'revive_p6', lambda repo, n, text, **kw: calls.append((repo, text)) or 0)
    assert slots.revive_main(['1109', INCIDENT]) == 0
    assert calls[-1] == ('platform', U.guard(INCIDENT)) and not _asks_rebase(calls[-1][1])
    flow = board.flow_repos()
    assert flow, 'the test needs a board that runs the swarm flow'
    repo = flow[0]
    assert slots.revive_main([f"{repo}#7", 'merge main into your branch, then push']) == 0
    assert calls[-1] == (repo, f"rebase on origin/main, then push {U.REBASE_NOTE}")
    # a Project 6 rebase ask is that board's own rule: it is sent as it is
    assert slots.revive_main([f"{repo}#7", 'rebase onto origin/main']) == 0
    assert calls[-1] == (repo, 'rebase onto origin/main')


def test_the_platform_brief_says_merge_and_not_to_ask():
    text = launcher.brief_text(1109, 'T', 'b', 1110)
    assert 'Do not rebase' in text and U.MERGE_RULE in text


def test_the_project6_brief_says_rebase_and_not_to_ask(tmp_path):
    text = L.brief_text(TS, 98, 'T', 'b', 108, tmp_path)
    assert 'never merge main into the branch' in text and U.REBASE_RULE in text


@pytest.mark.parametrize('text', [
    'Run git rebase --abort, then merge origin/main.',  # Codex on #775: the recovery command stays
    'git rebase --continue', 'git rebase --skip', 'git rebase --quit', 'git rebase --edit-todo',
    'git rebase -i HEAD~3 to squash', 'rebase origin/feature-x', 'git rebase upstream/release-2',
])
def test_a_rebase_flag_or_another_ref_is_no_update_ask(text):
    assert U.guard(text) == text


@pytest.mark.parametrize('ask, want', [
    ('git rebase origin/main and push', 'git merge origin/main and push'),  # the target is consumed
    ('git rebase main', 'git merge origin/main'),
    ('Abort with git rebase --abort, then rebase onto main.',
     'Abort with git rebase --abort, then merge origin/main.'),
])
def test_a_rebase_command_onto_main_becomes_one_merge_command(ask, want):
    assert U.guard(ask) == f"{want} {U.MERGE_NOTE}"


@pytest.mark.parametrize('ask, want', [
    ('git merge origin/main then push', 'git rebase origin/main then push'),  # a valid git command
    ('merge main into your branch', 'rebase on origin/main'),
])
def test_a_project6_merge_command_becomes_a_valid_rebase(ask, want):
    assert U.guard(ask, merge=False) == f"{want} {U.REBASE_NOTE}"


@pytest.mark.parametrize('text', ['git merge --abort', 'merge origin/feature-x into it'])
def test_a_project6_merge_flag_or_another_ref_is_left_as_it_is(text):
    assert U.guard(text, merge=False) == text


@pytest.mark.parametrize('text', [
    'git rebase feature-x',  # Codex round 2: a local branch is another target
    'git rebase HEAD~3', 'git rebase v1.2', 'rebase it on feature-x', 'rebase onto main-v2',
    'git rebase origin/main.bak', 'rebase main~1', 'rebase onto main@{1}',
])
def test_a_rebase_onto_any_other_target_is_left_as_it_is(text):
    assert U.guard(text) == text


@pytest.mark.parametrize('ask, want', [
    ('rebase it and push', 'merge origin/main and push'), ('rebase, then push', 'merge origin/main, then push'),
    ('rebase then push', 'merge origin/main then push'), ('rebase', 'merge origin/main'),
    ('rebase onto main.', 'merge origin/main.'),
])
def test_a_bare_rebase_with_no_target_is_an_update_ask(ask, want):
    assert U.guard(ask) == f"{want} {U.MERGE_NOTE}"


@pytest.mark.parametrize('text', ['git merge main-v2', 'merge origin/main.bak', 'merge main~1 into it'])
def test_a_project6_merge_of_a_main_lookalike_is_left_as_it_is(text):
    assert U.guard(text, merge=False) == text
