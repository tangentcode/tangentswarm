"""A main merge that only drops changes main landed, and the round limit after a clean pass
(tangentswarm #790, platform#1081). No network: the compare reads are fakes, gh is a list that
records calls."""
import json
import types

from tangentswarm import codexcarry as CC, codexrounds as CR, ghretry

from test_codexcarry import A, B, C, CODEX, ask, pr, receipt, rows

OTHER = 'tangentcode/tangentswarm'
MB_OLD, MAIN = 'd' * 40, 'main'

FIX = {'filename': 'src/fix.rs', 'status': 'modified', 'patch': '@@ -1,2 +1,3 @@\n a\n+fix\n b'}
SERVE = {'filename': 'tests/serve.rs', 'status': 'added', 'patch': '@@ -0,0 +1,2 @@\n+test one\n+test two'}
SERVE_ON_MAIN = {'filename': 'tests/serve.rs', 'status': 'added',
                 'patch': '@@ -0,0 +1,3 @@\n+test one\n+test two\n+more'}
NEW = {'filename': 'src/new.rs', 'status': 'added', 'patch': '@@ -0,0 +1 @@\n+unreviewed'}


def cmp(files, mb=MB_OLD):
    return {'files': files, 'merge_base_commit': {'sha': mb}}


def reads(table):
    """A gh fake for codexcarry.compare: the compare of each 'base...head' from table."""
    got = []

    def sh(argv):
        got.append(argv[-1])
        d = table.get(argv[-1].rsplit('/', 1)[-1])
        return types.SimpleNamespace(returncode=0 if d else 1, stdout=json.dumps(d))
    sh.got = got
    return sh


def fakes(old_files, new_files, main_files):
    """patch_of and compare_of fakes for head A (old) and B (new), and the reads they got."""
    sh = reads({f'{MAIN}...{A}': cmp(old_files), f'{MAIN}...{B}': cmp(new_files, mb='e' * 40),
                f'{MB_OLD}...{MAIN}': None if main_files is None else cmp(main_files),
                f'{MB_OLD}...{"e" * 40}': cmp([])})  # main between the merge-bases: no file of the PR (#824)

    def patch_of(repo, base, head):
        return CC.patch(repo, base, head, sh=sh)

    def compare_of(repo, base, head):
        return CC.compare(repo, base, head, sh=sh)
    return patch_of, compare_of, sh


def ask_landed(old_files, new_files, main_files, repo=CR.REPO, **kw):
    CR.log_round(7, A, 'test', repo=repo)
    patch_of, compare_of, sh = fakes(old_files, new_files, main_files)
    calls = []
    res = CR.ask(7, B, 'test', pr(comments=[receipt(A)]), repo=repo, sh=calls.append, patch_of=patch_of,
                 compare_of=compare_of, **kw)
    return res, calls, sh


# -- the carry of a patch that only drops what main landed ------------------------------

def test_dropping_a_file_main_landed_carries_the_clean_result():
    res, calls, sh = ask_landed([FIX, SERVE], [FIX], [SERVE_ON_MAIN])
    assert res['kind'] == 'carry' and CC.LANDED_WHY in res['why']
    body = ghretry.comment_body(calls[-1])
    assert body != CR.ASK and CC.MARK in body and 'main already landed' in body
    (row,) = rows(CR.CARRY)
    assert row['action'] == 'skipped: main landed the rest of the patch'
    assert json.loads(row['body'])['from'] == A
    assert f'{MB_OLD}...{MAIN}' in [g.rsplit('/', 1)[-1] for g in sh.got]  # main since the old merge-base


def test_the_same_patch_reads_no_main_compare():
    res, calls, sh = ask_landed([FIX], [FIX], [SERVE_ON_MAIN])
    assert res['kind'] == 'carry' and CC.LANDED_WHY not in res['why']
    assert rows(CR.CARRY)[0]['action'] == 'skipped: same patch'
    assert not any(g.endswith(f'{MB_OLD}...{MAIN}') for g in sh.got)  # no read of main since the old merge-base


def test_a_new_hunk_gets_a_review():
    res, calls, _ = ask_landed([FIX, SERVE], [FIX, NEW], [SERVE_ON_MAIN])
    assert res['kind'] == 'ask' and ghretry.comment_body(calls[-1]) == CR.ASK and rows(CR.CARRY) == []


def test_a_changed_hunk_gets_a_review():
    changed = dict(FIX, patch='@@ -1,2 +1,3 @@\n a\n+fix2\n b')
    res, calls, _ = ask_landed([FIX, SERVE], [changed], [SERVE_ON_MAIN, changed])
    assert res['kind'] == 'ask' and rows(CR.CARRY) == []


def test_a_dropped_hunk_that_main_did_not_land_gets_a_review():
    # the worker took the change out: the PR is less than Codex reviewed, so Codex looks again
    res, calls, _ = ask_landed([FIX, SERVE], [FIX], [FIX])
    assert res['kind'] == 'ask' and rows(CR.CARRY) == []


def test_a_dropped_hunk_main_landed_only_in_part_gets_a_review():
    part = {'filename': 'tests/serve.rs', 'status': 'added', 'patch': '@@ -0,0 +1 @@\n+test one'}
    res, calls, _ = ask_landed([FIX, SERVE], [FIX], [part])
    assert res['kind'] == 'ask'


def test_main_lines_in_another_file_do_not_count():
    other = dict(SERVE_ON_MAIN, filename='tests/other.rs')
    res, calls, _ = ask_landed([FIX, SERVE], [FIX], [other])
    assert res['kind'] == 'ask'


def test_an_unknown_main_compare_gets_a_review():
    res, calls, _ = ask_landed([FIX, SERVE], [FIX], None)
    assert res['kind'] == 'ask' and rows(CR.CARRY) == []


def test_a_dropped_pure_rename_gets_a_review():
    ren = {'filename': 'b.rs', 'previous_filename': 'a.rs', 'status': 'renamed', 'changes': 0}
    res, calls, _ = ask_landed([FIX, ren], [FIX], [ren])
    assert res['kind'] == 'ask'


def test_a_landed_carry_still_needs_codex_clean_on_the_last_head():
    CR.log_round(7, A, 'test')
    patch_of, compare_of, _ = fakes([FIX, SERVE], [FIX], [SERVE_ON_MAIN])
    calls = []
    res = CR.ask(7, B, 'test', pr(), sh=calls.append, patch_of=patch_of, compare_of=compare_of)
    assert res['kind'] == 'ask' and rows(CR.CARRY) == []


def test_a_failed_landed_marker_post_records_no_carry():
    def fail(argv):
        raise RuntimeError('gh down')
    CR.log_round(7, A, 'test')
    patch_of, compare_of, _ = fakes([FIX, SERVE], [FIX], [SERVE_ON_MAIN])
    try:
        CR.ask(7, B, 'test', pr(comments=[receipt(A)]), sh=fail, patch_of=patch_of, compare_of=compare_of,
               sleep=lambda s: None)
    except Exception:
        pass
    assert rows(CR.CARRY) == [] and CR.asks_logged(7, B) == []


def test_the_landed_carry_is_per_repo():
    # the clean round of A is in another repo: no carry and no main read here
    CR.log_round(7, A, 'test', repo=OTHER)
    patch_of, compare_of, sh = fakes([FIX, SERVE], [FIX], [SERVE_ON_MAIN])
    calls = []
    res = CR.ask(7, B, 'test', pr(comments=[receipt(A)]), sh=calls.append, patch_of=patch_of, compare_of=compare_of)
    assert res['kind'] == 'ask' and sh.got == []


def test_patch_keeps_the_hunks_and_the_merge_base():
    sh = reads({f'{MAIN}...{A}': cmp([FIX, SERVE])})
    p = CC.patch(CR.REPO, MAIN, A, sh=sh)
    assert p == CC.normalize([FIX, SERVE]) and p.merge_base == MB_OLD and sum(p.hunks.values()) == 2


def test_hunks_split_on_headers_and_ignore_line_numbers():
    two = {'filename': 'x', 'status': 'modified', 'patch': '@@ -1 +1 @@\n-a\n+b\n@@ -9 +9 @@\n-c\n+d'}
    moved = dict(two, patch='@@ -5 +5 @@\n-a\n+b\n@@ -40 +40 @@\n-c\n+d')
    assert CC.hunks([two]) == CC.hunks([moved]) and sum(CC.hunks([two]).values()) == 2
    assert CC.hunks([dict(two, patch=None)]) is None  # not given in full


def test_landed_counts_a_hunk_twice_when_it_was_there_twice():
    dup = {'filename': 'x', 'status': 'modified', 'patch': '@@ -1 +1 @@\n+same\n@@ -9 +9 @@\n+same'}
    one = dict(dup, patch='@@ -1 +1 @@\n+same')
    old = CC.Patch('o', CC.hunks([FIX, dup]))
    new = CC.Patch('n', CC.hunks([FIX]))
    assert not CC.landed(old, new, [one]) and CC.landed(old, new, [dup])


# -- the round limit counts the rounds since the last clean pass ------------------------

def result(head, status='clean', repo=CR.REPO, reviewed=True):
    CR.result(7, head, status, repo=repo, reviewed=reviewed)


def heads(k, start=0):
    return [f'{i:040x}' for i in range(start, start + k)]


def test_a_clean_result_starts_the_count_again():
    for h in heads(5):
        CR.log_round(7, h, 'test')
    result(heads(5)[-1])
    for h in heads(3, 100):
        CR.log_round(7, h, 'test')
    count, before = CR.streak(7)
    assert count == 3 and before == set(heads(5)) and CR.round_count(7) == 8


def test_findings_results_do_not_start_the_count_again():
    for h in heads(4):
        CR.log_round(7, h, 'test')
        result(h, 'findings')
    assert CR.streak(7)[0] == 4


def test_a_late_clean_result_of_an_older_head_keeps_the_later_rounds():
    hs = heads(6)
    for h in hs:
        CR.log_round(7, h, 'test')
    result(hs[1])  # arrives after rounds 3-6 were logged
    result(hs[1])  # and twice
    assert CR.streak(7) == (4, set(hs[:2]))


def test_a_carry_starts_the_count_again_and_so_does_a_clean_carried_result():
    hs = heads(3)
    for h in hs:
        CR.log_round(7, h, 'test')
    CR.log_carry(7, C, hs[0], 'p', 'test')
    assert CR.streak(7)[0] == 2  # the carry is from hs[0]
    result(C, reviewed=False)  # the clean result of the carried head: from hs[0] too
    assert CR.streak(7)[0] == 2
    CR.log_carry(7, B, hs[2], 'p', 'test')
    assert CR.streak(7)[0] == 0


def test_codex_clean_in_the_read_counts_with_no_result_row():
    hs = heads(4)
    for h in hs[:3]:
        CR.log_round(7, h, 'test')
    CR.log_round(7, A, 'test')
    assert CR.streak(7)[0] == 4
    assert CR.streak(7, full=pr(comments=[receipt(A)]))[0] == 0


def test_a_clean_pass_in_another_repo_does_not_count():
    for h in heads(3):
        CR.log_round(7, h, 'test')
    CR.log_round(7, heads(1)[0], 'test', repo=OTHER)
    result(heads(1)[0], repo=OTHER)
    assert CR.streak(7)[0] == 3 and CR.streak(7, OTHER)[0] == 0


def test_a_legacy_row_with_no_repo_is_a_platform_row():
    from tangentswarm import eventdb
    st = eventdb.store()
    for h in heads(3):
        st.add_event('codex', CR.ROUND, pr=7, detail={'head': h})
    st.add_event('codex', CR.RESULT, action='clean', pr=7, detail={'head': heads(3)[1], 'status': 'clean'})
    assert CR.streak(7)[0] == 1 and CR.streak(7, OTHER)[0] == 0


def test_the_limit_after_a_clean_pass_counts_only_the_rounds_since():
    # platform#1081: rounds 4-10 were clean, then a main merge gives a new patch
    for h in heads(CR.LIMIT - 1):
        CR.log_round(7, h, 'test')
        result(h)
    CR.log_round(7, A, 'test')
    result(A)
    sent = []
    res, calls, _ = ask(pr(comments=[receipt(A)]), table={A: 'P1', B: 'P2'},
                        route=lambda *a, **k: sent.append(a) or True)
    assert res['kind'] == 'ask' and sent == [] and CR.round_count(7) == CR.LIMIT + 1


def thread(head, outdated=True, resolved=False):
    return {'isResolved': resolved, 'isOutdated': outdated,
            'comments': {'nodes': [{'author': CODEX, 'path': f'f{head[:3]}.py', 'originalCommit': {'oid': head},
                                    'body': f'finding on {head[:8]}'}]}}


def test_the_needs_input_lists_no_finding_from_before_the_clean_pass():
    old, new = 'e' * 40, 'f' * 40
    CR.log_round(7, old, 'test')
    result(old)
    for h in heads(CR.LIMIT, 100):
        CR.log_round(7, h, 'test')
    CR.log_round(7, new, 'test')
    sent = []
    full = pr(threads=[thread(old), thread(new, outdated=False)])
    res, calls, _ = ask(full, route=lambda n, repo, q, branch=None: sent.append(q) or True)
    assert res['kind'] == 'limit' and calls == []
    (q,) = sent
    assert f'finding on {new[:8]}' in q and f'finding on {old[:8]}' not in q
    assert f'{CR.LIMIT + 1} Codex review rounds since its last clean pass, and none of them was clean' in q


def test_the_needs_input_with_no_clean_pass_keeps_the_old_text():
    for h in heads(CR.LIMIT):
        CR.log_round(7, h, 'test')
    sent = []
    res, _, _ = ask(pr(), route=lambda n, repo, q, branch=None: sent.append(q) or True)
    assert res['kind'] == 'limit'
    assert f'{CR.LIMIT} Codex review rounds without a clean pass' in sent[0]


# -- Codex on PR #800: a dropped hunk is landed only in the same place on main -----------

GUARD = {'filename': 'src/api.py', 'status': 'modified',
         'patch': '@@ -10,3 +10,4 @@\n def sensitive():\n+    authorize()\n     wipe()\n     log()'}


def test_the_same_lines_elsewhere_in_the_file_on_main_get_a_review():
    elsewhere = dict(GUARD, patch='@@ -40,3 +40,4 @@\n def unrelated():\n+    authorize()\n     read()\n     log()')
    res, calls, _ = ask_landed([FIX, GUARD], [FIX], [elsewhere])
    assert res['kind'] == 'ask' and rows(CR.CARRY) == []


def test_the_same_change_in_the_same_place_on_main_carries():
    res, calls, _ = ask_landed([FIX, GUARD], [FIX], [GUARD])
    assert res['kind'] == 'carry' and CC.LANDED_WHY in res['why']


def test_a_bigger_main_hunk_that_holds_the_dropped_hunk_carries():
    bigger = dict(GUARD, patch='@@ -8,6 +8,8 @@\n import os\n+import sys\n \n def sensitive():\n+    authorize()\n'
                              '     wipe()\n     log()\n+    done()')
    res, calls, _ = ask_landed([FIX, GUARD], [FIX], [bigger])
    assert res['kind'] == 'carry'


def test_the_lines_split_over_two_main_hunks_get_a_review():
    split = dict(GUARD, patch='@@ -10,1 +10,2 @@\n def sensitive():\n+    authorize()\n@@ -30,2 +31,2 @@\n     wipe()\n     log()')
    res, calls, _ = ask_landed([FIX, GUARD], [FIX], [split])
    assert res['kind'] == 'ask'


def test_the_lines_in_another_order_on_main_get_a_review():
    order = dict(GUARD, patch='@@ -10,3 +10,4 @@\n def sensitive():\n     wipe()\n+    authorize()\n     log()')
    res, calls, _ = ask_landed([FIX, GUARD], [FIX], [order])
    assert res['kind'] == 'ask'


def test_a_removed_line_removed_elsewhere_on_main_gets_a_review():
    rem = dict(GUARD, patch='@@ -10,4 +10,3 @@\n def sensitive():\n-    skip_auth()\n     wipe()\n     log()')
    other = dict(GUARD, patch='@@ -50,4 +50,3 @@\n def unrelated():\n-    skip_auth()\n     read()\n     log()')
    res, calls, _ = ask_landed([FIX, rem], [FIX], [other])
    assert res['kind'] == 'ask'
