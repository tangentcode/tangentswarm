"""A main merge that moves only the context of the PR's own lines carries the clean result, and
a round row says why no carry fired (tangentswarm #822, platform#1106). No network: the compare
reads are fakes, gh is a list that records calls."""
import json

from tangentswarm import codexcarry as CC, codexrounds as CR, ghretry

from test_codexcarry import A, B, C, ask, pr, receipt, rows, thread
from test_codex_landed_carry import FIX, MB_OLD, OTHER, SERVE, SERVE_ON_MAIN, ask_landed

# the PR adds one route line; sibling PRs landed other routes around it on main
ROUTES = {'filename': 'api/ts/main.mts', 'status': 'modified',
          'patch': '@@ -10,3 +10,4 @@\n import a\n import b\n+import mine\n import c'}
ROUTES_MOVED = dict(ROUTES, patch='@@ -12,3 +12,4 @@\n import b\n import b2\n+import mine\n import c3')
# main put lines between the PR's two changes: one hunk becomes two
TWO = {'filename': 'api/ts/app.mts', 'status': 'modified',
       'patch': '@@ -1,4 +1,5 @@\n x\n+one\n y\n z\n-old\n+two'}
TWO_SPLIT = dict(TWO, patch='@@ -1,3 +1,4 @@\n x\n+one\n y\n@@ -20,3 +21,3 @@\n w\n z\n-old\n+two')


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
    res, calls, _ = ask_landed([FIX, ROUTES], [FIX, ROUTES_MOVED], [])
    assert res['kind'] == 'carry' and CC.OWN_WHY in res['why'] and not res['posted']
    body = ghretry.comment_body(calls[-1])
    assert body != CR.ASK and CC.MARK in body and 'own added and removed lines' in body
    (row,) = rows(CR.CARRY)
    assert row['action'] == 'skipped: same own lines' and json.loads(row['body'])['from'] == A
    assert [json.loads(r['body'])['head'] for r in rows(CR.ROUND)] == [A]  # no new round for B


def test_a_hunk_split_by_main_carries():
    res, _, _ = ask_landed([TWO], [TWO_SPLIT], [])
    assert res['kind'] == 'carry' and CC.OWN_WHY in res['why']


def test_a_conflict_fix_in_the_own_lines_gets_a_review():
    fixed = dict(ROUTES_MOVED, patch='@@ -12,3 +12,4 @@\n import b\n import b2\n+import mine, b2\n import c3')
    res, calls, _ = ask_landed([FIX, ROUTES], [FIX, fixed], [])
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
    res, _, _ = ask_landed([ROUTES], [more], [])
    assert res['kind'] == 'ask' and miss_code() == 'own-lines-differ'


def test_the_own_carry_still_needs_codex_clean_on_the_last_head():
    CR.log_round(7, A, 'test')
    from test_codex_landed_carry import fakes
    patch_of, compare_of, _ = fakes([ROUTES], [ROUTES_MOVED], [])
    calls = []
    res = CR.ask(7, B, 'test', pr(), sh=calls.append, patch_of=patch_of, compare_of=compare_of)
    assert res['kind'] == 'ask' and rows(CR.CARRY) == [] and miss_code() == 'not-clean'


def test_the_own_carry_is_per_repo():
    CR.log_round(7, A, 'test', repo=OTHER)  # the clean round of A is in another repo
    from test_codex_landed_carry import fakes
    patch_of, compare_of, sh = fakes([ROUTES], [ROUTES_MOVED], [])
    res = CR.ask(7, B, 'test', pr(comments=[receipt(A)]), sh=[].append, patch_of=patch_of, compare_of=compare_of)
    assert res['kind'] == 'ask' and sh.got == [] and miss_code() == 'no-earlier-head'


def test_a_failed_own_marker_post_records_no_carry():
    def fail(argv):
        raise RuntimeError('gh down')
    CR.log_round(7, A, 'test')
    from test_codex_landed_carry import fakes
    patch_of, compare_of, _ = fakes([ROUTES], [ROUTES_MOVED], [])
    try:
        CR.ask(7, B, 'test', pr(comments=[receipt(A)]), sh=fail, patch_of=patch_of, compare_of=compare_of,
               sleep=lambda s: None)
    except Exception:
        pass
    assert rows(CR.CARRY) == [] and CR.asks_logged(7, B) == []


def test_a_second_ask_after_an_own_carry_does_not_carry_again():
    # a duplicate event for the same head: the carry once-key is set, so no second marker
    res, calls, _ = ask_landed([ROUTES], [ROUTES_MOVED], [])
    assert res['kind'] == 'carry'
    from test_codex_landed_carry import fakes
    patch_of, compare_of, _ = fakes([ROUTES], [ROUTES_MOVED], [])
    more = []
    CR.ask(7, B, 'test', pr(comments=[receipt(A)]), sh=more.append, patch_of=patch_of, compare_of=compare_of)
    assert len(rows(CR.CARRY)) == 1 and more == []


# -- rule 1 with landed hunks (#790) in the same merge -------------------------------------

def test_moved_context_and_a_landed_file_carry_together():
    res, _, _ = ask_landed([ROUTES, SERVE], [ROUTES_MOVED], [SERVE_ON_MAIN])
    assert res['kind'] == 'carry' and CC.LANDED_WHY in res['why']


def test_moved_context_and_a_dropped_file_not_on_main_get_a_review():
    res, _, _ = ask_landed([ROUTES, SERVE], [ROUTES_MOVED], [FIX])
    assert res['kind'] == 'ask' and miss_code() == 'dropped-not-on-main'


def test_a_dropped_file_with_no_main_read_says_main_unknown():
    res, _, _ = ask_landed([ROUTES, SERVE], [ROUTES], None)
    assert res['kind'] == 'ask' and miss_code() == 'main-unknown'


def test_a_moved_file_that_also_changed_a_hunk_is_not_left_out_of_landed():
    # the file with the same own lines is left out; the other file changed, so no carry
    changed = dict(FIX, patch='@@ -1,2 +1,3 @@\n a\n+fix2\n b')
    res, _, _ = ask_landed([ROUTES, FIX], [ROUTES_MOVED, changed], [changed])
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
