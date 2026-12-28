"""A head that differs from the last Codex-clean head only in the test selection
(scripts/affected-tests and its audit) carries the clean result (tangentswarm #888). No
network: the compare reads are fakes, gh is a list that records calls."""
import json

import pytest

from tangentswarm import advance, codexcarry as CC, codexrounds as CR, ghretry, tick

from test_codexcarry import A, B, C, SWARM, iso, pr, receipt, rows, thread
from test_codex_landed_carry import FIX, MAIN, MB_OLD, OTHER, SERVE, SERVE_ON_MAIN, cmp, reads
from test_codex_own_carry import (GUARD, GUARD_ELSEWHERE, MB_NEW, ROUTES, ROUTES_MAIN, ROUTES_MOVED,
                                  ask_landed, capped, miss_code)

SEL = {'filename': 'scripts/affected-tests', 'status': 'modified',
       'patch': "@@ -70,3 +70,3 @@\n a\n-  ['web/x.*'],\n+  ['web/x.*', 'web/y.*'],\n b"}
SEL2 = dict(SEL, patch="@@ -70,3 +70,4 @@\n a\n-  ['web/x.*'],\n+  ['web/x.*', 'web/y.*',\n+   'web/z.*'],\n b")
AUDIT = {'filename': 'test/ci/test_affected_tests.py', 'status': 'modified',
         'patch': "@@ -9,2 +9,3 @@\n a\n+  assert 'api-ts' in groups('web/y.mts')\n b"}


@pytest.fixture
def same_base():
    return {'new_mb': MB_OLD}


# -- rule 1: only the test selection differs ----------------------------------------------

@pytest.mark.parametrize('old, new', [
    ([FIX], [FIX, SEL]),               # platform#1334: the first fix adds the script
    ([FIX], [FIX, SEL, AUDIT]),        # platform#1222: with its audit test
    ([FIX], [FIX, AUDIT]),
    ([FIX, SEL], [FIX, SEL2]),         # platform#1343: a second fix of the script
    ([FIX, SEL, AUDIT], [FIX]),        # taken out again
    ([SEL], [SEL2]),                   # a PR of only the test selection
], ids=['script', 'script+audit', 'audit', 'changed-again', 'dropped', 'selection-only-pr'])
def test_only_the_selection_differs_carries(old, new, same_base):
    res, calls, _ = ask_landed(old, new, [], **same_base)
    assert res['kind'] == 'carry' and not res['posted'] and 'skipped: only affected-tests' in res['why']
    (call,) = calls
    body = ghretry.comment_body(call)
    assert body != CR.ASK and 'scripts/affected-tests' in body and 'is the same as' not in body
    mark = json.loads(CC.MARK_RE.search(body).group(1))
    assert mark['head'] == B and mark['from'] == A and mark['only'] == CC.SELECTION
    (row,) = rows(CR.CARRY)
    assert row['action'] == 'skipped: only affected-tests' and json.loads(row['body'])['from'] == A
    assert len(rows(CR.ROUND)) == 1  # not a round


def test_a_main_merge_with_the_selection_fix_carries():
    res, _, _ = ask_landed([ROUTES], [ROUTES_MOVED, SEL], [ROUTES_MAIN], [ROUTES_MAIN])
    assert res['kind'] == 'carry' and rows(CR.CARRY)[0]['action'] == 'skipped: only affected-tests'


def test_the_selection_lines_that_only_moved_carry(same_base):
    moved = dict(SEL, patch=SEL['patch'].replace('-70,3 +70,3', '-90,3 +90,3'))
    res, _, _ = ask_landed([FIX, SEL], [FIX, moved], [], **same_base)
    assert res['kind'] == 'carry' and rows(CR.CARRY)[0]['action'] == 'skipped: only affected-tests'


def test_two_selection_commits_in_a_row_carry_from_the_reviewed_head(same_base):
    full = pr(comments=[receipt(A)])
    ask_landed([FIX], [FIX, SEL], [], full=full, **same_base)
    sh = reads({f'{MAIN}...{A}': cmp([FIX]), f'{MAIN}...{C}': cmp([FIX, SEL2])})
    res = CR.ask(7, C, 'test', pr(head=C, comments=[receipt(A)]), sh=[].append,
                 patch_of=lambda r, b, h: CC.patch(r, b, h, sh=sh), compare_of=lambda r, b, h: CC.compare(r, b, h, sh=sh))
    assert res['kind'] == 'carry'
    assert {json.loads(r['body'])['from'] for r in rows(CR.CARRY)} == {A} and len(rows(CR.CARRY)) == 2


# -- rule 2: any other file that differs gets a review -------------------------------------

@pytest.mark.parametrize('old, new, code', [
    ([FIX], [FIX, SEL, GUARD], 'own-lines-differ'),
    ([FIX], [dict(FIX, patch='@@ -1,2 +1,3 @@\n a\n+fix2\n b'), SEL], 'own-lines-differ'),
    ([FIX, GUARD], [FIX, SEL], 'own-lines-differ'),
    ([FIX, GUARD], [FIX, GUARD_ELSEWHERE, SEL], 'own-lines-differ'),
    ([FIX], [FIX, dict(SEL, filename='app/scripts/affected-tests')], 'own-lines-differ'),
    ([FIX], [FIX, dict(SEL, filename='test/ci/test_other.py')], 'own-lines-differ'),
    ([FIX], [FIX, dict(SEL, status='renamed', previous_filename='src/auth.py')], 'own-lines-differ'),
    ([FIX], [FIX, dict(SEL, status='renamed', previous_filename='scripts/affected-tests',
                       filename='src/run.py')], 'own-lines-differ'),
    ([FIX], [FIX, dict(SEL, patch=None)], 'patch-unknown'),
], ids=['new-file', 'changed-file', 'dropped-file', 'moved-lines', 'same-name-elsewhere', 'other-ci-test',
        'renamed-from-code', 'renamed-to-code', 'no-patch'])
def test_another_file_that_differs_gets_a_review(old, new, code, same_base):
    res, calls, _ = ask_landed(old, new, [], **same_base)
    assert res['kind'] == 'ask' and ghretry.comment_body(calls[-1]) == CR.ASK and rows(CR.CARRY) == []
    assert miss_code() == code


@pytest.mark.parametrize('between', [None, capped()], ids=['unread', 'capped'])
def test_an_unknown_main_diff_gets_a_review(between):
    # the place of the other file is not known
    res, _, _ = ask_landed([ROUTES], [ROUTES_MOVED, SEL], [], between)
    assert res['kind'] == 'ask' and rows(CR.CARRY) == []


@pytest.mark.parametrize('full, code', [
    (pr(), 'not-clean'), (pr(comments=[receipt(A)], threads=[thread(C)]), 'open-threads'),
], ids=['not-clean', 'open-thread'])
def test_the_last_head_must_be_clean(full, code, same_base):
    res, _, _ = ask_landed([FIX], [FIX, SEL], [], full=full, **same_base)
    assert res['kind'] == 'ask' and miss_code() == code


# -- the edge cases: failure, repeat, repo, readers ----------------------------------------

def test_a_failed_marker_post_records_nothing_and_the_next_ask_carries(same_base):
    def fail(argv):
        raise RuntimeError('gh down')
    with pytest.raises(Exception):
        ask_landed([FIX], [FIX, SEL], [], gh=fail, sleep=lambda s: None, **same_base)
    assert rows(CR.CARRY) == [] and not tick.State(tick.STATE_DIR / 'state.json').done(CR.once_key(7, B))
    sh = reads({f'{MAIN}...{A}': cmp([FIX]), f'{MAIN}...{B}': cmp([FIX, SEL])})
    calls = []
    for _ in range(2):  # and a duplicate event posts no second marker
        CR.ask(7, B, 'test', pr(comments=[receipt(A)]), sh=calls.append,
               patch_of=lambda r, b, h: CC.patch(r, b, h, sh=sh), compare_of=lambda r, b, h: CC.compare(r, b, h, sh=sh))
    assert len(calls) == 1 and len(rows(CR.CARRY)) == 1


def test_a_clean_round_in_another_repo_does_not_carry():
    CR.log_round(7, A, 'test', repo=OTHER)
    sh = reads({f'{MAIN}...{A}': cmp([FIX]), f'{MAIN}...{B}': cmp([FIX, SEL])})
    res = CR.ask(7, B, 'test', pr(comments=[receipt(A)]), sh=[].append,
                 patch_of=lambda r, b, h: CC.patch(r, b, h, sh=sh), compare_of=lambda r, b, h: CC.compare(r, b, h, sh=sh))
    assert res['kind'] == 'ask' and miss_code() == 'no-earlier-head'


def marked(**kw):
    return pr(comments=[receipt(A), {'author': SWARM, 'body': CC.body(B, A, 'p', **kw), 'createdAt': iso(0)}])


def test_the_readers_take_the_marker_as_clean_and_say_why():
    for kw, words in (({'selection': True}, 'only affected-tests changed'), ({}, 'same patch')):  # {}: before #888
        for state, detail in (advance.codex_decision(marked(**kw)), tick.codex_status(marked(**kw))):
            assert state == 'clean' and words in detail


def test_empty_changes_do_not_carry_as_selection(same_base):
    res, _, _ = ask_landed([], [], [], **same_base)
    assert res['kind'] == 'ask' and rows(CR.CARRY) == []


def test_a_file_that_main_landed_still_carries_as_before():
    res, _, _ = ask_landed([FIX, SERVE], [FIX], [SERVE_ON_MAIN], [SERVE_ON_MAIN])
    assert res['kind'] == 'carry' and rows(CR.CARRY)[0]['action'] == 'skipped: main landed the rest of the patch'
