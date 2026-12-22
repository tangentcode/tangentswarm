"""tangentswarm #516 (platform #116: 105 review threads held Ready for hours, and nobody was
told): the Ready merge and the Project 6 merge read every review thread, one page at a time
(p6merge.all_threads). Only a page that cannot be read is a refusal. A check that cannot finish
goes to the board owner bot as "could not finish its check", and a wake that cannot be sent is
one clear failure, with nothing marked.

State matrix (AGENTS.md, #243): Ready with one PR and with several PRs; Project 4 (staging)
and Project 6 (no staging); an unlabeled PR and a PR routed to Human Review (approved) at the
head of Ready; the threads on one page, two pages and three pages; the open thread on the
newest page, on an older page, or nowhere; each way a page read can fail. No feature flag
reads this code.
"""
import pytest

from tangentswarm import alerts, board, eventdb, p6merge as M, readymerge as R, readysweep, webhook
from test_outdated_codex_matrix import CLEAN, GWorld, opr, receipt, thread
from test_readysweep_matrix import NEW, PTW, S, TS, merge_argv

PAGE = M.THREAD_PAGE


def threads(count, open_at=(), outdated_codex=()):
    """count review threads, oldest first: resolved, but for the indexes in open_at (open, not
    outdated) and in outdated_codex (open, outdated, by Codex)."""
    out = []
    for i in range(count):
        t = thread(f'T{i}', outdated=i in outdated_codex, by='someone', resolved=True)
        if i in open_at or i in outdated_codex:
            t = thread(f'T{i}', outdated=i in outdated_codex, resolved=False)
        out.append(t)
    return out


class PWorld(GWorld):
    """GWorld whose review threads come in pages of THREAD_PAGE, as GitHub gives them: the
    first read has the newest page, and a read with before:"cN" has the page that ends before
    thread N. page_hook(k, p) runs before the k-th older page is built (k from 1), and may
    raise or change the world; bad(k, page) may change the answer of that page."""

    def __init__(self, *a, page_hook=None, bad=None, **k):
        super().__init__(*a, **k)
        self.all = {n: list(p['reviewThreads']['nodes']) for n, p in self.prs.items()}
        self.page_hook, self.bad, self.pages = page_hook, bad, []

    def page(self, n, end):
        start = max(0, end - PAGE)
        return {'pageInfo': {'hasPreviousPage': start > 0, 'startCursor': f'c{start}'}, 'nodes': self.all[n][start:end]}

    def gql(self, q, **v):
        if q.startswith('mutation'):
            for ts in self.all.values():
                for t in ts:
                    if 'resolveReviewThread' in q and t['id'] == v['id']:
                        t['isResolved'] = True
            return super().gql(q, **v)
        n = int(q.split('pullRequest(number:')[1].split(')')[0])
        p = self.prs[n]
        if 'before:"' in q:
            end = int(q.split('before:"c')[1].split('"')[0])
            self.pages.append((n, end))
            if self.page_hook:
                self.page_hook(len(self.pages), p)
            page = self.page(n, end)
            if self.bad:
                page = self.bad(len(self.pages), page)
            return {'repository': {'p': {'state': p['state'], 'headRefOid': p['headRefOid'], 'reviewThreads': page}}}
        self.reads.append(n)
        return {'repository': {'p': dict(p, reviewThreads=self.page(n, len(self.all[n])))}}


def world(repo, count, **kw):
    hook, bad = kw.pop('page_hook', None), kw.pop('bad', None)
    extra = {k: kw.pop(k) for k in ('comments',) if k in kw}
    return PWorld([opr(repo=repo, threads=threads(count, **kw), **extra)], repo=repo, page_hook=hook, bad=bad)


# -- the rule: every thread is read, on both boards ------------------------------------------------

STATE_MATRIX = [
    # (cell, thread count, open threads, older pages read, merged, the reason when refused)
    ('one page, no open thread', PAGE, (), 0, True, ''),
    ('one page, an open thread', PAGE, (3,), 0, False, '1 unresolved review thread'),
    ('two pages (platform #116: 105 threads), no open thread', PAGE + 5, (), 1, True, ''),
    ('two pages, an open thread on the newest page', PAGE + 5, (PAGE + 4,), 1, False, '1 unresolved review thread'),
    ('two pages, an open thread on the older page', PAGE + 5, (2,), 1, False, '1 unresolved review thread'),
    ('two pages, open threads on both', PAGE + 5, (0, PAGE + 1), 1, False, '2 unresolved review thread'),
    ('two full pages', 2 * PAGE, (), 1, True, ''),
    ('three pages, no open thread', 2 * PAGE + 1, (), 2, True, ''),
    ('three pages, an open thread on the oldest page', 2 * PAGE + 1, (0,), 2, False, '1 unresolved review thread'),
    ('three pages, an open thread on the middle page', 2 * PAGE + 1, (PAGE,), 2, False, '1 unresolved review thread'),
]


@pytest.mark.parametrize('repo', [PTW, TS])
@pytest.mark.parametrize('cell, count, open_at, pages, merged, why', STATE_MATRIX, ids=[c[0] for c in STATE_MATRIX])
def test_the_ready_merge_reads_every_review_thread(repo, cell, count, open_at, pages, merged, why):
    R.note_staged(repo, 7, S, board.READY)
    w = world(repo, count, open_at=open_at)
    m = w.m(7)
    res = m.run()
    assert len(w.pages) == pages, cell  # confirm_merged reads no thread page
    assert (res['state'] == 'merged') is merged, (cell, res)
    assert w.merges() == ([merge_argv(7, repo)] if merged else [])
    assert why in res['why'] and M.THREADS_CUT not in res['why'] and not m.unfinished


@pytest.mark.parametrize('cell, count, open_at, pages, merged, why', STATE_MATRIX, ids=[c[0] for c in STATE_MATRIX])
def test_the_project_6_merge_read_has_every_review_thread(cell, count, open_at, pages, merged, why):
    w = world(TS, count, open_at=open_at)
    pr = M.read(w.gql, TS, 7)
    assert len(w.pages) == pages
    assert [t['id'] for t in pr['reviewThreads']['nodes']] == [f'T{i}' for i in range(count)]  # oldest first, once each
    assert M.threads_problem(pr) is None
    assert M.unresolved_threads(pr) == [f'T{i}' for i in open_at]
    assert advance_whole(pr)


def advance_whole(pr):
    from tangentswarm import advance
    return advance._read_whole(pr, 'reviewThreads')


def test_a_human_review_pr_with_two_pages_merges_after_its_approval():
    """The head of Ready is a PR routed to Human Review: the approval rule stays first."""
    R.note_staged(PTW, 7, S, board.HUMAN_REVIEW)
    w = world(PTW, PAGE + 5)
    res = w.m(7).run()
    assert res['state'] == 'refused' and 'Human Review' in res['why'] and w.merges() == []
    R.note_approved(PTW, 7, S)
    assert w.m(7).run()['state'] == 'merged'


@pytest.mark.parametrize('repo', [PTW, TS])
def test_an_outdated_codex_thread_on_an_older_page_is_resolved_with_the_clean_receipt(repo):
    """tangentswarm #445 on a paged read: the passed thread is found on the older page, on the
    first read and on the read right before the resolve."""
    R.note_staged(repo, 7, S, board.READY)
    w = world(repo, PAGE + 5, outdated_codex=(1,), comments=[receipt(CLEAN)])
    res = w.m(7).run()
    assert res['state'] == 'merged', res
    assert ('resolve', 'T1') in w.kinds() and len(w.pages) == 2


# -- it fails closed only when a page cannot be read -----------------------------------------------

def _raise(k, p):
    raise RuntimeError('HTTP 502')


def _moved(k, p):
    p['headRefOid'] = NEW


FAILED_READS = [
    # (cell, thread count, world arguments, text in the reason)
    ('the page read raises', PAGE + 5, dict(page_hook=_raise), 'a page read failed: RuntimeError: HTTP 502'),
    ('the head moved between the pages (class 1)', PAGE + 5, dict(page_hook=_moved), 'the head moved during the read'),
    ('a page with no page info', PAGE + 5, dict(bad=lambda k, page: dict(page, pageInfo=None)), 'no page info'),
    ('a page with no hasPreviousPage', PAGE + 5, dict(bad=lambda k, page: dict(page, pageInfo={})), 'no page info'),
    ('a page that names its own cursor again', 2 * PAGE + 1,
     dict(bad=lambda k, page: dict(page, pageInfo={'hasPreviousPage': True, 'startCursor': f'c{PAGE + 1}'})),
     'no new cursor'),
    ('a page with no cursor for the next one', 2 * PAGE + 1,
     dict(bad=lambda k, page: dict(page, pageInfo={'hasPreviousPage': True})), 'no new cursor'),
    ('the second older page raises', 2 * PAGE + 1,
     dict(page_hook=lambda k, p: _raise(k, p) if k == 2 else None), 'a page read failed'),
]


@pytest.mark.parametrize('repo', [PTW, TS])
@pytest.mark.parametrize('cell, count, kw, text', FAILED_READS, ids=[c[0] for c in FAILED_READS])
def test_a_thread_page_that_cannot_be_read_refuses_and_is_no_judgment(repo, cell, count, kw, text):
    R.note_staged(repo, 7, S, board.READY)
    w = world(repo, count, **kw)
    m = w.m(7)
    res = m.run()
    assert res['state'] == 'refused' and f"{M.THREADS_CUT}: " in res['why'] and text in res['why'], res
    assert m.unfinished and not m.wait and not m.fixable and w.merges() == [] and w.ex.moves == []


@pytest.mark.parametrize('cell, count, kw, text', FAILED_READS, ids=[c[0] for c in FAILED_READS])
def test_the_project_6_merge_names_a_thread_page_that_cannot_be_read(cell, count, kw, text):
    w = world(TS, count, **kw)
    pr = M.read(w.gql, TS, 7)  # never raises
    assert text in M.threads_problem(pr) and M.threads_problem(pr).startswith(M.THREADS_CUT)
    assert any(M.THREADS_CUT in x for x in M.problems(pr, S, repo=TS))
    assert not advance_whole(pr)  # a cut read is never known complete


def test_more_pages_than_the_limit_is_a_reason(monkeypatch):
    monkeypatch.setattr(M, 'THREAD_PAGES_MAX', 2)
    w = world(TS, 3 * PAGE + 1)
    why = M.threads_problem(M.read(w.gql, TS, 7))
    assert f"more than {3 * PAGE} review threads" in why and len(w.pages) == 2
    monkeypatch.setattr(M, 'THREAD_PAGES_MAX', 3)
    w = world(TS, 3 * PAGE + 1)
    assert M.threads_problem(M.read(w.gql, TS, 7)) is None and len(w.pages) == 3


def test_the_page_query_names_the_repo_the_pr_and_the_cursor_as_text():
    q = M.threads_query('tangentcode/platform', 116, 'Y3Vyc29yOnYyOpK"0')
    assert 'repository(owner:"tangentcode",name:"platform")' in q and 'pullRequest(number:116)' in q
    assert f'reviewThreads(last:{PAGE},before:"Y3Vyc29yOnYyOpK\\"0")' in q
    assert 'hasPreviousPage startCursor' in q and M.THREAD_NODES in q and 'headRefOid' in q
    for fields in (M.FIELDS, R.PLAIN_FIELDS):  # the first read asks for the cursor too
        assert 'reviewThreads(last:100){pageInfo{hasPreviousPage startCursor}' in fields


def test_the_read_before_the_resolve_follows_the_pages_too():
    """Codex on PR #448, on a paged read: a page that fails on the read right before the
    resolve stops the resolve and the merge."""
    R.note_staged(PTW, 7, S, board.READY)
    w = world(PTW, PAGE + 5, outdated_codex=(1,), comments=[receipt(CLEAN)],
              page_hook=lambda k, p: _raise(k, p) if k == 2 else None)
    m = w.m(7)
    res = m.run()
    assert res['state'] == 'refused' and M.THREADS_CUT in res['why'] and m.unfinished
    assert w.muts == [] and w.merges() == []


# -- the sweep: who is told, and what is recorded ----------------------------------------------------

def run_sweep(w, tell, fallback, out=None, b=None):
    s = readysweep.Sweep(b or board.for_repo(w.repo), sh=w.sh, merge=None, ready=w.ready,
                         out=(out if out is not None else []).append, tell=tell, fallback=fallback)
    s.merge = lambda p: _merge(w, p)
    return s.run()


def _merge(w, p):
    m = w.m(p['number'])
    res = m.run()
    res['wait'], res['gone'], res['unfinished'] = m.wait, m.gone, m.unfinished
    return res


@pytest.mark.parametrize('repo', [PTW, TS])
def test_an_unfinished_check_goes_to_the_owner_bot_as_no_judgment(repo):
    R.note_staged(repo, 7, S, board.READY)
    w = world(repo, PAGE + 5, page_hook=_raise)
    told = []
    res = run_sweep(w, lambda kind, r, n, **k: told.append((kind, r, n, k)) or True, None)
    assert res[0]['state'] == 'refused' and res[0]['unfinished']
    (kind, r, n, k), = told
    assert (kind, r, n, k['head']) == ('exception', repo, 7, S)
    assert 'could not finish its check' in k['reason'] and 'needs a judgment' not in k['reason']
    assert M.THREADS_CUT in k['reason']


def test_a_judgment_keeps_its_text():
    R.note_staged(PTW, 7, S, board.READY)
    w = world(PTW, PAGE + 5, open_at=(2,))
    told = []
    run_sweep(w, lambda kind, r, n, **k: told.append(k) or True, None)
    assert 'needs a judgment: ' in told[0]['reason'] and 'could not finish' not in told[0]['reason']


def test_a_check_that_raised_is_an_unfinished_check_too():
    R.note_staged(PTW, 7, S, board.READY)
    w = world(PTW, 1)
    told = []
    s = readysweep.Sweep(board.DEFAULT, sh=w.sh, merge=lambda p: 1 / 0, ready=w.ready, out=lambda x: None,
                         tell=lambda kind, r, n, **k: told.append(k) or True)
    res = s.run()
    assert res[0]['unfinished'] and 'could not finish its check' in told[0]['reason']


@pytest.mark.parametrize('repo', [PTW, TS])
def test_an_unfinished_check_holds_the_staging_place_as_a_wait(repo):
    """One failed page read must not release the Merging place at once (tangentswarm #504)."""
    R.note_staged(repo, 7, S, board.READY)
    w = world(repo, PAGE + 5, page_hook=_raise)
    run_sweep(w, lambda *a, **k: True, None)
    rec = readysweep._read_refused()[f'{repo}#7']
    assert rec['wait'] is True and rec['head'] == S
    assert readysweep.released(repo, 7, S, now=rec['since'] + 1) == ''
    assert 'waits' in readysweep.released(repo, 7, S, now=rec['at'] + readysweep.HOLD_WAIT)


def test_an_unfinished_pr_at_the_head_of_ready_does_not_stop_the_next_one():
    """Ready with several PRs: the first cannot be read in full, the second merges."""
    for n in (7, 8):
        R.note_staged(PTW, n, S, board.READY)
    w = PWorld([opr(n=7, threads=threads(PAGE + 5)), opr(n=8, threads=threads(PAGE + 5))],
               page_hook=lambda k, p: _raise(k, p) if p['number'] == 7 else None)
    res = run_sweep(w, lambda *a, **k: True, None)
    assert {r['pr']: r['state'] for r in res} == {7: 'refused', 8: 'merged'}
    assert w.merges() == [merge_argv(8)]


def rows(kind):
    return [r for r in eventdb.store().rows() if r.get('event') == kind or r.get('action') == kind]


NO_BOT = 'the POST to minbot failed (no URL, or every try failed; see the webhook log)'


@pytest.mark.parametrize('got', [False, 'the POST to swarmbot failed'])
def test_a_wake_that_reaches_nobody_is_one_clear_failure_and_is_tried_again(got):
    """Class 3: nothing is marked until a wake went through. The failure is named in the
    sweep's log and in the events DB; the next sweep sends both wakes again."""
    R.note_staged(PTW, 7, S, board.READY)
    w = world(PTW, PAGE + 5, page_hook=_raise)
    out, told, woke, answer = [], [], [], [got]

    def tell(kind, r, n, **k):
        told.append(k['reason'])
        return NO_BOT

    def fallback(n, why, key):
        woke.append(key)
        return answer[0]
    run_sweep(w, tell, fallback, out)
    line, = [x for x in out if 'WAKE FAILED' in x]
    assert f'{PTW}#7' in line and S[:8] in line and 'NOBODY WAS WOKEN' in line and NO_BOT in line
    assert 'unfinished check' in line and not any('sent to swarmbot' in x for x in out)
    assert len(rows('ready-wake-failed')) == 1 and f'{PTW}#7' in str(rows('ready-wake-failed')[0])
    run_sweep(w, tell, fallback, out)
    assert len(told) == 2 and len(woke) == 2  # not marked: both wakes again
    answer[0] = None  # swarmbot takes it now
    run_sweep(w, tell, fallback, out)
    run_sweep(w, tell, fallback, out)
    assert len(woke) == 3 and len([x for x in out if 'sent to swarmbot' in x]) == 1
    assert len([x for x in out if 'WAKE FAILED' in x]) == 2


def test_the_same_pr_number_in_two_repos_keeps_its_own_wake():
    """Class 4: the wake of tangentswarm#7 that went through does not mark platform#7."""
    woke = []
    for repo in (TS, PTW):
        R.note_staged(repo, 7, S, board.READY)
        w = world(repo, PAGE + 5, page_hook=_raise)
        run_sweep(w, lambda *a, **k: 'no bot', lambda n, why, key: woke.append(key))
    assert len(woke) == 2 and f'{TS}#7@' in woke[0] and f'{PTW}#7@' in woke[1]


# -- the real swarmbot wake: its result decides -------------------------------------------------------

@pytest.fixture
def posts(monkeypatch):
    """webhook.post_wake replaced: each call is kept, and answers got[0]."""
    seen, got = [], [True]

    def post(payload, background=True, **k):
        seen.append((payload, background))
        return got[0]
    monkeypatch.setattr(webhook, 'post_wake', post)
    return seen, got


def one_sweep(out, tell=lambda *a, **k: NO_BOT):
    w = world(PTW, PAGE + 5, page_hook=_raise)
    return run_sweep(w, tell, None, out)


def test_the_swarmbot_wake_is_posted_now_and_marked_when_it_went_through(posts):
    seen, got = posts
    R.note_staged(PTW, 7, S, board.READY)
    out = []
    one_sweep(out)
    (payload, background), = seen
    assert background is False and payload['source'] == 'swarm-ready-sweep' and payload['pr'] == 7
    assert payload['repo'] == PTW and payload['head'] == S and payload['class'] == 'unfinished'
    assert payload['owner_bot_result'] == NO_BOT and 'could not finish its check' in payload['why']
    assert [x for x in out if 'unfinished check sent to swarmbot' in x] and not [x for x in out if 'WAKE FAILED' in x]
    one_sweep(out)
    assert len(seen) == 1  # marked: once per repo, PR, head and reason


def test_a_swarmbot_post_that_fails_is_a_clear_failure_and_not_marked(posts):
    seen, got = posts
    got[0] = False  # no wake URL, or every try failed
    R.note_staged(PTW, 7, S, board.READY)
    out = []
    one_sweep(out)
    line, = [x for x in out if 'WAKE FAILED' in x]
    assert 'NOBODY WAS WOKEN' in line and 'the POST to swarmbot failed' in line and str(webhook.WAKE_URL_FILE) in line
    assert len(rows('ready-wake-failed')) == 1
    # the webhook holds a repeat of the same key for WAKE_DEDUPE s: still a failure line, no new row
    one_sweep(out)
    assert len([x for x in out if 'WAKE FAILED' in x]) == 2 and readysweep.WAKE_HELD in out[-1]
    assert len(seen) == 1 and len(rows('ready-wake-failed')) == 1
    # after the hold the wake goes out again, and now it goes through
    got[0] = True
    with webhook._lock:  # WAKE_DEDUPE s passed
        st = webhook._seen()
        st['wake'], st['wake_last'] = {k: 0 for k in st['wake']}, 0
        webhook._save_seen(st)
    one_sweep(out)
    assert len(seen) == 2 and [x for x in out if 'sent to swarmbot' in x]


def test_the_failure_line_names_the_url_file_of_the_board_owner_bot(posts, monkeypatch, tmp_path):
    """Project 4 with no wake URL for minbot (the cause in #516): the real tell_owner_bot
    fails, the swarmbot POST fails, and the line says where the URL goes."""
    seen, got = posts
    got[0] = False
    url = tmp_path / 'exception-wake.url'
    monkeypatch.setenv('SWARM_MINBOT_WAKE_URL_FILE', str(url))
    assert alerts.exception_bot(PTW)['name'] == 'minbot'
    R.note_staged(PTW, 7, S, board.READY)
    w = world(PTW, PAGE + 5, page_hook=_raise)
    out = []
    s = readysweep.Sweep(board.DEFAULT, sh=w.sh, merge=lambda p: _merge(w, p), ready=w.ready, out=out.append)
    s.run()
    line, = [x for x in out if 'WAKE FAILED' in x]
    assert 'the POST to minbot failed' in line and f"Put the bot's wake URL in {url}" in line
    assert len(seen) == 2 and seen[0][0]['kind'] == 'exception' and seen[0][0]['repo'] == PTW  # minbot, then swarmbot


def test_a_queued_swarmbot_wake_counts_as_sent(posts):
    """One POST per WAKE_EVERY s for all keys: a wake inside that window is queued, and
    swarm-webhook sends its queue. It is marked, with no failure line."""
    seen, got = posts
    webhook.wake_exception(1, 'another exception', key='other', post=lambda p: None)
    R.note_staged(PTW, 7, S, board.READY)
    out = []
    one_sweep(out)
    assert seen == [] and [x for x in out if 'sent to swarmbot' in x] and not [x for x in out if 'WAKE FAILED' in x]
    assert any(f'{PTW}#7' in (p.get('why') or '') for p in webhook._seen().get('wake_pending') or [])
