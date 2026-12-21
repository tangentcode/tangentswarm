"""A main merge that moves only the context of the PR's own lines carries the clean result, and
a round row says why no carry fired (tangentswarm #822, platform#1106). No network: the compare
reads are fakes, gh is a list that records calls."""
import json

import pytest

from tangentswarm import codexcarry as CC, codexrounds as CR, ghretry

from test_codexcarry import A, B, C, ask, pr, receipt, rows, thread
from test_codex_landed_carry import FIX, MAIN, MB_OLD, OTHER, SERVE, SERVE_ON_MAIN, cmp, reads

MB_NEW = 'e' * 40
# the PR adds one route line before "import c" (base line 12); a sibling PR landed "import b2"
# before it on main, so on the new merge-base "import c" is line 13
ROUTES = {'filename': 'api/ts/main.mts', 'status': 'modified',
          'patch': '@@ -10,3 +10,4 @@\n import a\n import b\n+import mine\n import c'}
ROUTES_MAIN = dict(ROUTES, patch='@@ -10,3 +10,4 @@\n import a\n import b\n+import b2\n import c')
ROUTES_MOVED = dict(ROUTES, patch='@@ -11,3 +11,4 @@\n import b\n import b2\n+import mine\n import c')
# main put ten lines after line 2: the PR's one hunk becomes two
TWO = {'filename': 'api/ts/app.mts', 'status': 'modified',
       'patch': '@@ -1,4 +1,5 @@\n x\n+one\n y\n z\n-old\n+two'}
TWO_MAIN = dict(TWO, patch='@@ -2,0 +3,10 @@\n' + '\n'.join(f'+m{i}' for i in range(1, 11)))
TWO_SPLIT = dict(TWO, patch='@@ -1,2 +1,3 @@\n x\n+one\n y\n@@ -12,3 +13,3 @@\n m10\n z\n-old\n+two')


def ask_landed(old_files, new_files, main_files, between=(), new_mb=MB_NEW, repo=CR.REPO, full=None, gh=None, **kw):
    """Ask for B after a clean round on A. main_files: main since the old merge-base (for #790);
    between: main's diff from the old to the new merge-base (None: GitHub gives none)."""
    CR.log_round(7, A, 'test', repo=repo)
    sh = reads({f'{MAIN}...{A}': cmp(old_files), f'{MAIN}...{B}': cmp(new_files, mb=new_mb),
                f'{MB_OLD}...{MAIN}': None if main_files is None else cmp(main_files),
                f'{MB_OLD}...{new_mb}': None if between is None else cmp(list(between))})
    calls = []
    res = CR.ask(7, B, 'test', full or pr(comments=[receipt(A)]), repo=repo, sh=gh or calls.append,
                 patch_of=lambda r, b, h: CC.patch(r, b, h, sh=sh), compare_of=lambda r, b, h: CC.compare(r, b, h, sh=sh),
                 **kw)
    return res, calls, sh


def round_row(head=B):
    for r in rows(CR.ROUND):
        d = json.loads(r['body'])
        if d.get('head') == head:
            return d, r
    raise AssertionError(f'no round row for {head[:8]}')


def miss_code(head=B):
    return round_row(head)[0]['no_carry']['code']


# -- rule 1: the same own lines carry -----------------------------------------------------

def test_context_moved_around_the_own_lines_carries():
    res, calls, _ = ask_landed([FIX, ROUTES], [FIX, ROUTES_MOVED], [], [ROUTES_MAIN])
    assert res['kind'] == 'carry' and CC.OWN_WHY in res['why'] and not res['posted']
    body = ghretry.comment_body(calls[-1])
    assert body != CR.ASK and CC.MARK in body and 'own added and removed lines' in body
    (row,) = rows(CR.CARRY)
    assert row['action'] == 'skipped: same own lines' and json.loads(row['body'])['from'] == A
    assert [json.loads(r['body'])['head'] for r in rows(CR.ROUND)] == [A]  # no new round for B


def test_a_hunk_split_by_main_carries():
    res, _, _ = ask_landed([TWO], [TWO_SPLIT], [], [TWO_MAIN])
    assert res['kind'] == 'carry' and CC.OWN_WHY in res['why']


def test_a_conflict_fix_in_the_own_lines_gets_a_review():
    fixed = dict(ROUTES_MOVED, patch='@@ -11,3 +11,4 @@\n import b\n import b2\n+import mine, b2\n import c')
    res, calls, _ = ask_landed([FIX, ROUTES], [FIX, fixed], [], [ROUTES_MAIN])
    assert res['kind'] == 'ask' and ghretry.comment_body(calls[-1]) == CR.ASK and rows(CR.CARRY) == []
    assert miss_code() == 'own-lines-differ'


def test_own_lines_in_another_order_get_a_review():
    swapped = dict(TWO, patch='@@ -1,4 +1,5 @@\n x\n-old\n+two\n y\n z\n+one')
    res, _, _ = ask_landed([TWO], [swapped], [])
    assert res['kind'] == 'ask' and miss_code() == 'own-lines-differ'


def test_the_same_lines_with_another_status_get_a_review():
    added = dict(ROUTES, status='added')
    res, _, _ = ask_landed([ROUTES], [added], [])
    assert res['kind'] == 'ask'


def test_a_new_own_line_in_a_moved_file_gets_a_review():
    more = dict(ROUTES_MOVED, patch=ROUTES_MOVED['patch'] + '\n+import extra')
    res, _, _ = ask_landed([ROUTES], [more], [], [ROUTES_MAIN])
    assert res['kind'] == 'ask' and miss_code() == 'own-lines-differ'


def test_the_own_carry_still_needs_codex_clean_on_the_last_head():
    res, _, _ = ask_landed([ROUTES], [ROUTES_MOVED], [], [ROUTES_MAIN], full=pr())
    assert res['kind'] == 'ask' and rows(CR.CARRY) == [] and miss_code() == 'not-clean'


def test_the_own_carry_is_per_repo():
    CR.log_round(7, A, 'test', repo=OTHER)  # the clean round of A is in another repo
    sh = reads({})
    res = CR.ask(7, B, 'test', pr(comments=[receipt(A)]), sh=[].append,
                 patch_of=lambda r, b, h: CC.patch(r, b, h, sh=sh), compare_of=lambda r, b, h: CC.compare(r, b, h, sh=sh))
    assert res['kind'] == 'ask' and sh.got == [] and miss_code() == 'no-earlier-head'


def test_a_failed_own_marker_post_records_no_carry():
    def fail(argv):
        raise RuntimeError('gh down')
    try:
        ask_landed([ROUTES], [ROUTES_MOVED], [], [ROUTES_MAIN], gh=fail, sleep=lambda s: None)
    except Exception:
        pass
    assert rows(CR.CARRY) == [] and CR.asks_logged(7, B) == []


def test_a_second_ask_after_an_own_carry_does_not_carry_again():
    # a duplicate event for the same head: the carry once-key is set, so no second marker
    res, calls, sh = ask_landed([ROUTES], [ROUTES_MOVED], [], [ROUTES_MAIN])
    assert res['kind'] == 'carry'
    more = []
    CR.ask(7, B, 'test', pr(comments=[receipt(A)]), sh=more.append,
           patch_of=lambda r, b, h: CC.patch(r, b, h, sh=sh), compare_of=lambda r, b, h: CC.compare(r, b, h, sh=sh))
    assert len(rows(CR.CARRY)) == 1 and more == []


# -- rule 1 with landed hunks (#790) in the same merge -------------------------------------

def test_moved_context_and_a_landed_file_carry_together():
    res, _, _ = ask_landed([ROUTES, SERVE], [ROUTES_MOVED], [SERVE_ON_MAIN, ROUTES_MAIN], [SERVE_ON_MAIN, ROUTES_MAIN])
    assert res['kind'] == 'carry' and CC.LANDED_WHY in res['why']


def test_moved_context_and_a_dropped_file_not_on_main_get_a_review():
    res, _, _ = ask_landed([ROUTES, SERVE], [ROUTES_MOVED], [FIX], [ROUTES_MAIN])
    assert res['kind'] == 'ask' and miss_code() == 'dropped-not-on-main'


def test_a_dropped_file_with_no_main_read_says_main_unknown():
    res, _, _ = ask_landed([ROUTES, SERVE], [ROUTES], None)
    assert res['kind'] == 'ask' and miss_code() == 'main-unknown'


def test_a_moved_file_that_also_changed_a_hunk_is_not_left_out_of_landed():
    # the file with the same own lines is left out; the other file changed, so no carry
    changed = dict(FIX, patch='@@ -1,2 +1,3 @@\n a\n+fix2\n b')
    res, _, _ = ask_landed([ROUTES, FIX], [ROUTES_MOVED, changed], [changed], [ROUTES_MAIN, changed])
    assert res['kind'] == 'ask' and miss_code() == 'own-lines-differ'


# -- rule 3: the round row says why no carry fired ----------------------------------------

def test_the_first_round_says_no_earlier_head():
    res, _, _ = ask(pr())
    assert res['kind'] == 'ask'
    d, r = round_row()
    assert d['no_carry']['code'] == 'no-earlier-head' and 'no carry: no-earlier-head' in r['notes']


def test_open_threads_are_the_miss_code():
    CR.log_round(7, A, 'test')
    res, _, _ = ask(pr(comments=[receipt(A)], threads=[thread(C)]))
    assert res['kind'] == 'ask' and miss_code() == 'open-threads'


def test_an_unknown_patch_is_the_miss_code():
    CR.log_round(7, A, 'test')
    res, _, _ = ask(pr(comments=[receipt(A)]), table={A: 'P1'})
    assert res['kind'] == 'ask' and miss_code() == 'patch-unknown'


def test_a_legacy_patch_with_no_own_lines_gets_a_review():
    # a patch_of that gives only an id (no hunks, no own lines): the old rule, no carry
    CR.log_round(7, A, 'test')
    res, _, _ = ask(pr(comments=[receipt(A)]), table={A: 'P1', B: 'P2'})
    assert res['kind'] == 'ask' and miss_code() == 'own-lines-differ'


def test_every_miss_code_is_listed():
    for code in ('no-earlier-head', 'not-clean', 'open-threads', 'patch-unknown', 'own-lines-differ',
                 'main-unknown', 'dropped-not-on-main'):
        assert code in CC.MISS_CODES


def test_a_legacy_round_row_with_no_miss_still_reads():
    from tangentswarm import eventdb
    eventdb.store().add_event('codex', CR.ROUND, pr=7, detail={'head': A})  # no repo, no no_carry
    assert CC.last_head(7, CR.REPO, eventdb.store()) == A


# -- own() --------------------------------------------------------------------------------

def test_own_drops_context_and_headers():
    assert CC.own([ROUTES]) == CC.own([ROUTES_MOVED])
    assert CC.own([TWO]) == CC.own([TWO_SPLIT])
    assert CC.own([ROUTES]) == {('modified', '', 'api/ts/main.mts'): ('+import mine',)}


def test_own_keeps_a_no_newline_mark_only_after_an_own_line():
    a = {'filename': 'x', 'status': 'modified', 'patch': '@@ -1 +1 @@\n-a\n+b\n\\ No newline at end of file'}
    ctx = {'filename': 'x', 'status': 'modified', 'patch': '@@ -1,2 +1,3 @@\n+b\n a\n\\ No newline at end of file'}
    assert CC.own([a])[('modified', '', 'x')] == ('-a', '+b', '\\ No newline at end of file')
    assert CC.own([ctx])[('modified', '', 'x')] == ('+b',)


def test_own_is_none_when_github_does_not_give_the_patch_in_full():
    assert CC.own([dict(ROUTES, patch=None)]) is None


def test_patch_keeps_the_own_lines():
    from test_codex_landed_carry import MAIN, cmp, reads
    p = CC.patch(CR.REPO, MAIN, A, sh=reads({f'{MAIN}...{A}': cmp([ROUTES])}))
    assert p.own == CC.own([ROUTES]) and p.merge_base == MB_OLD


# -- Codex on PR #824: the same own lines must be in the same place ----------------------

GUARD = {'filename': 'src/api.py', 'status': 'modified',
         'patch': '@@ -10,3 +10,4 @@\n def sensitive():\n+    authorize()\n     wipe()\n     log()'}
GUARD_ELSEWHERE = dict(GUARD, patch='@@ -40,3 +40,4 @@\n def unrelated():\n+    authorize()\n     read()\n     log()')


def test_a_worker_moving_an_added_line_gets_a_review():
    # Codex's case: the same merge-base, the added line moved to another function
    res, calls, _ = ask_landed([FIX, GUARD], [FIX, GUARD_ELSEWHERE], [], new_mb=MB_OLD)
    assert res['kind'] == 'ask' and ghretry.comment_body(calls[-1]) == CR.ASK and rows(CR.CARRY) == []
    assert miss_code() == 'own-lines-moved'


def test_a_line_moved_across_a_main_merge_gets_a_review():
    # main moved the base, and the worker also moved the line: it is not where main put the line
    res, _, _ = ask_landed([GUARD], [GUARD_ELSEWHERE], [], [ROUTES_MAIN])
    assert res['kind'] == 'ask' and miss_code() == 'own-lines-moved'


def test_main_lines_above_shift_the_place_and_carry():
    main = dict(GUARD, patch='@@ -1,1 +1,3 @@\n import os\n+import a\n+import b')
    shifted = dict(GUARD, patch='@@ -12,3 +12,4 @@\n def sensitive():\n+    authorize()\n     wipe()\n     log()')
    res, _, _ = ask_landed([GUARD], [shifted], [], [main])
    assert res['kind'] == 'carry'


def test_the_same_patch_in_another_place_gets_a_review():
    # the patch id drops the hunk headers: the same hunk at another line is the same id, but
    # main shifted the base by two lines, so line 10 is not where the PR's change went
    main = dict(GUARD, patch='@@ -1,1 +1,3 @@\n import os\n+import a\n+import b')
    res, _, _ = ask_landed([GUARD], [GUARD], [], [main])
    assert res['kind'] == 'ask' and miss_code() == 'own-lines-moved'


def test_the_same_patch_moved_by_the_worker_gets_a_review():
    lower = dict(GUARD, patch='@@ -30,3 +30,4 @@\n def sensitive():\n+    authorize()\n     wipe()\n     log()')
    res, _, _ = ask_landed([GUARD], [lower], [], new_mb=MB_OLD)
    assert res['kind'] == 'ask' and miss_code() == 'own-lines-moved'


def test_main_removed_the_line_after_the_addition_keeps_the_line_before():
    # the addition still follows "def sensitive():", the same base line
    main = dict(GUARD, patch='@@ -10,3 +10,2 @@\n def sensitive():\n-    wipe()\n     log()')
    new = dict(GUARD, patch='@@ -10,2 +10,3 @@\n def sensitive():\n+    authorize()\n     log()')
    res, _, _ = ask_landed([GUARD], [new], [], [main])
    assert res['kind'] == 'carry'


def test_main_removed_both_lines_around_the_addition_gets_a_review():
    main = dict(GUARD, patch='@@ -9,4 +9,2 @@\n x\n-def sensitive():\n-    wipe()\n     log()')
    new = dict(GUARD, patch='@@ -9,2 +9,3 @@\n x\n+    authorize()\n     log()')
    res, _, _ = ask_landed([GUARD], [new], [], [main])
    assert res['kind'] == 'ask' and miss_code() == 'own-lines-moved'


@pytest.mark.parametrize('new', [
    dict(GUARD, patch='@@ -10,3 +10,4 @@\n def sensitive():\n+    authorize()\n     audit()\n     wipe()'),
    dict(GUARD, patch='@@ -11,3 +11,4 @@\n     audit()\n+    authorize()\n     wipe()\n     log()'),
], ids=['before-main-line', 'after-main-line'])
def test_a_main_line_added_at_the_same_place_carries_on_either_side(new):
    # main added audit() where the PR added authorize(): the merge can put either first
    main = dict(GUARD, patch='@@ -10,2 +10,3 @@\n def sensitive():\n+    audit()\n     wipe()')
    res, _, _ = ask_landed([GUARD], [new], [], [main])
    assert res['kind'] == 'carry'


def test_a_removed_line_must_still_be_the_same_base_line():
    rem = {'filename': 'x.py', 'status': 'modified', 'patch': '@@ -5,3 +5,2 @@\n a\n-    check()\n b'}
    main = {'filename': 'x.py', 'status': 'modified', 'patch': '@@ -1,0 +2,1 @@\n+top'}
    ok = dict(rem, patch='@@ -6,3 +6,2 @@\n a\n-    check()\n b')
    res, _, _ = ask_landed([rem], [ok], [], [main])
    assert res['kind'] == 'carry'


def test_an_unknown_main_diff_between_merge_bases_gets_a_review():
    res, _, _ = ask_landed([ROUTES], [ROUTES_MOVED], [], None)
    assert res['kind'] == 'ask' and miss_code() == 'main-unknown'
    assert not CC.placed(CC.Patch('o'), CC.Patch('n'), [ROUTES_MAIN])


def test_a_main_file_with_no_patch_is_not_placed():
    res, _, _ = ask_landed([ROUTES], [ROUTES_MOVED], [], [dict(ROUTES_MAIN, patch=None)])
    assert res['kind'] == 'ask' and miss_code() == 'own-lines-moved'


def test_a_moved_line_is_not_left_out_of_landed():
    # the moved file is not "same and placed", so landed() still sees its hunk change
    res, _, _ = ask_landed([GUARD, SERVE], [GUARD_ELSEWHERE], [SERVE_ON_MAIN], new_mb=MB_OLD)
    assert res['kind'] == 'ask' and rows(CR.CARRY) == []


def test_runs_give_the_base_line_of_each_run():
    assert CC.runs([TWO])[('modified', '', 'api/ts/app.mts')] == [(2, ('+one',)), (4, ('-old', '+two'))]
    assert CC.runs([TWO_SPLIT])[('modified', '', 'api/ts/app.mts')] == [(2, ('+one',)), (14, ('-old', '+two'))]
    assert CC.runs([dict(TWO, patch='@@ bad @@\n+x')]) is None


# -- Codex on PR #824: a capped main diff is not evidence ---------------------------------

def capped(*files):
    """main's diff at GitHub's cap: other files fill it up, so a file can be missing."""
    filler = [{'filename': f'gen/f{i}.py', 'status': 'modified', 'patch': '@@ -1 +1 @@\n-a\n+b'}
              for i in range(CC.MAX_FILES - len(files))]
    return list(files) + filler


def test_a_capped_main_diff_between_merge_bases_gets_a_review():
    # Codex's case: main moved sensitive() down, the worker moved the line to the old line
    # number, and the file is not in main's capped list
    same_line = dict(GUARD, patch='@@ -10,3 +10,4 @@\n def unrelated():\n+    authorize()\n     read()\n     log()')
    res, _, _ = ask_landed([GUARD], [same_line], [], capped())
    assert res['kind'] == 'ask' and rows(CR.CARRY) == [] and miss_code() == 'own-lines-moved'


def test_a_capped_main_diff_also_stops_the_same_patch_carry():
    res, _, _ = ask_landed([GUARD], [GUARD], [], capped())
    assert res['kind'] == 'ask' and miss_code() == 'own-lines-moved'


def test_a_capped_main_diff_with_the_file_in_it_still_gets_a_review():
    res, _, _ = ask_landed([ROUTES], [ROUTES_MOVED], [], capped(ROUTES_MAIN))
    assert res['kind'] == 'ask'


def test_one_file_under_the_cap_still_carries():
    filler = capped(ROUTES_MAIN)[:CC.MAX_FILES - 1]
    res, _, _ = ask_landed([ROUTES], [ROUTES_MOVED], [], filler)
    assert res['kind'] == 'carry'


def test_placed_rejects_a_capped_list():
    old = CC.Patch('o', own=CC.own([GUARD]), runs=CC.runs([GUARD]))
    assert CC.placed(old, old, []) == set(CC.own([GUARD]))
    assert CC.placed(old, old, capped()) == set()
