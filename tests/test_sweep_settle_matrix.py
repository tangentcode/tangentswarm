"""tangentswarm #798: a PR that sweep.requeue_gone moved out of Needs Input must not stay held in
Auto Review by advance.open_question on the old Needs Input question of the issue it closes.
sweep.settle_gone posts a swarm marker (SETTLE_MARK) after that old question, so it is not the
last comment any more; a new question after the requeue still holds the PR. Every read and post
is a fake: no network.

State matrix (rule #243):
  - the board: Project 4 (tangentcode/platform) and Project 6 (tangentcode/tangentswarm);
  - the column of the card at the settle: Auto Review, Merge Queue, Ready, Human Review,
    Staging (settled), and In Progress, Needs Input (not settled: a card back there may have
    a live question);
  - the last comment of the closing issue: an old question (settled), a question from after
    the requeue (held), no question (nothing to post).
Column fill (empty, partly full, full) does not reach this code: it acts on one PR's record.
The human-review label and the feature flags are not read here.
"""
import itertools
from datetime import datetime, timezone

import pytest

from tangentswarm import advance, board, sweep
from tangentswarm.stophook import QUESTION_MARK
from test_sweep_gone import HEAD, NOW, PLAT, TS, Fake, bounce, card, record, requeue

H = 3600
OUT_COLS = (board.AUTO_REVIEW, board.READY, board.HUMAN_REVIEW, board.MERGE_QUEUE, board.STAGING)
STATE_MATRIX = list(itertools.product((PLAT, TS), OUT_COLS + sweep.GONE_COLS, ('old', 'new', 'none')))


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def question(t):
    return {'body': f"{QUESTION_MARK}\n**Question** Which runner?", 'createdAt': iso(t)}


class GH:
    """The PR and its closing issues. issues: {(repo, n): [comments]}."""

    def __init__(self, issues, state='OPEN', draft=False, head=HEAD, read_ok=True, post_ok=True):
        self.issues, self.state, self.draft, self.head = issues, state, draft, head
        self.read_ok, self.post_ok, self.posts, self.reads = read_ok, post_ok, [], 0

    def read(self, c):
        self.reads += 1
        if not self.read_ok:
            raise RuntimeError('HTTP 502')
        return {'state': self.state, 'isDraft': self.draft, 'headRefOid': self.head,
                'closingIssuesReferences': {'nodes': [
                    {'number': n, 'repository': {'nameWithOwner': r}, 'comments': {'nodes': list(cs)}}
                    for (r, n), cs in self.issues.items()]}}

    def post(self, repo, n, body):
        self.posts.append((repo, n))
        if not self.post_ok:
            raise RuntimeError('HTTP 502')
        self.issues[(repo, n)].append({'body': body, 'createdAt': iso(NOW + 60)})

    def pr(self):
        """The PR as advance.open_question reads it."""
        r = self.read(None)
        return {'body': 'Fixes #800', 'comments': {'nodes': []}, 'closingIssuesReferences': r['closingIssuesReferences']}


def gone(repo=PLAT, n=1179, **kw):
    return {'gone': {f'{repo}#{n}': dict(dict(head=HEAD, at=NOW), **kw)}}


def settle(cards, gh, d, dry=False):
    out = []
    done = sweep.settle_gone(cards, None, d, dry=dry, out=out.append, read=gh.read, post=gh.post)
    return done, out


@pytest.mark.parametrize('repo,col,last', STATE_MATRIX)
def test_state_matrix(repo, col, last):
    comments = {'old': [question(NOW - 5 * H)], 'new': [question(NOW + 30)], 'none': [{'body': 'ok', 'createdAt': iso(NOW - H)}]}[last]
    gh = GH({(repo, 800): comments})
    d = gone(repo)
    c = card(repo=repo, col=col, draft=col in sweep.GONE_COLS)
    held = advance.open_question(gh.pr(), repo)
    done, _ = settle([c], gh, d)
    if col in sweep.GONE_COLS:
        assert done == [] and gh.posts == [] and not d['gone'][f'{repo}#1179'].get('settled')
    elif last == 'old':
        assert held and done == [f'{repo}#800'] and d['gone'][f'{repo}#1179']['settled']
        assert advance.open_question(gh.pr(), repo) is None
    else:
        assert done == [] and gh.posts == [] and d['gone'][f'{repo}#1179']['settled']
        assert (advance.open_question(gh.pr(), repo) is not None) == (last == 'new')


def test_requeue_from_needs_input_then_settle_frees_the_open_question():
    """The #798 regression: platform #1148 went Needs Input -> Auto Review by requeue_gone; its
    issue still ended in the old Needs Input question, and open_question held it for hours."""
    record()
    bounce()
    gh = GH({(PLAT, 800): [question(NOW - 8 * H)]})
    c = card(col=board.NEEDS_INPUT)
    done, _, d = requeue([c], Fake())
    assert done == [f'{PLAT}#1179'] and c['col'] == board.AUTO_REVIEW
    d['gone'][f'{PLAT}#1179']['at'] = NOW  # the fakes' clock
    assert advance.open_question(gh.pr(), PLAT) == 'issue #800 has an unanswered question for Michal'
    assert settle([c], gh, d)[0] == [f'{PLAT}#800']
    assert advance.open_question(gh.pr(), PLAT) is None
    gh.issues[(PLAT, 800)].append(question(NOW + 2 * H))  # a new question after the requeue holds it again
    assert advance.open_question(gh.pr(), PLAT) == 'issue #800 has an unanswered question for Michal'


def test_the_marker_is_a_swarm_post_and_never_an_answer():
    from tangentswarm import webhook
    body = sweep.settle_text(f'{PLAT}#1179', HEAD)
    assert webhook.ours(body)
    c = {'author': {'login': webhook.MICHAL, '__typename': 'User'}, 'body': body}
    assert not webhook.answer_said(c, PLAT)


def test_a_legacy_record_with_no_settled_key_is_settled():
    """Checklist 3: a record that requeue_gone wrote before #798 (head and at, no 'settled')."""
    gh = GH({(PLAT, 800): [question(NOW - 5 * H)]})
    d = gone()
    assert 'settled' not in d['gone'][f'{PLAT}#1179']
    assert settle([card(col=board.AUTO_REVIEW, draft=False)], gh, d)[0] == [f'{PLAT}#800']


def test_a_failed_post_records_nothing_and_the_next_sweep_tries_again():
    """Checklist 1 and class 3: the record is settled only after every post worked."""
    gh = GH({(PLAT, 800): [question(NOW - 5 * H)], (PLAT, 801): [question(NOW - 4 * H)]}, post_ok=False)
    d = gone()
    c = card(col=board.AUTO_REVIEW, draft=False)
    done, out = settle([c], gh, d)
    assert done == [] and not d['gone'][f'{PLAT}#1179'].get('settled') and 'tried again next sweep' in out[0]
    gh.post_ok = True
    assert sorted(settle([c], gh, d)[0]) == [f'{PLAT}#800', f'{PLAT}#801'] and d['gone'][f'{PLAT}#1179']['settled']


def test_a_failed_read_records_nothing():
    gh = GH({(PLAT, 800): [question(NOW - 5 * H)]}, read_ok=False)
    d = gone()
    done, out = settle([card(col=board.AUTO_REVIEW, draft=False)], gh, d)
    assert done == [] and gh.posts == [] and not d['gone'][f'{PLAT}#1179'].get('settled')
    assert 'read before the question settle failed' in out[0]


@pytest.mark.parametrize('change', [dict(head='c' * 40), dict(draft=True), dict(state='MERGED')])
def test_a_pr_that_changed_since_the_requeue_gets_no_post(change):
    """Checklist 2 and class 1: the fresh read right before the post decides."""
    gh = GH({(PLAT, 800): [question(NOW - 5 * H)]}, **change)
    d = gone()
    done, _ = settle([card(col=board.AUTO_REVIEW, draft=False)], gh, d)
    assert done == [] and gh.posts == [] and not d['gone'][f'{PLAT}#1179'].get('settled')


def test_a_card_at_a_new_head_or_gone_from_the_board_is_left():
    gh = GH({(PLAT, 800): [question(NOW - 5 * H)]})
    d = gone()
    assert settle([card(col=board.AUTO_REVIEW, draft=False, head='c' * 40)], gh, d)[0] == []
    assert settle([], gh, d)[0] == [] and gh.reads == 0


def test_a_second_run_posts_nothing():
    """Checklist 4 and class 5: a second sweep (or a second process with the same record) reads
    the marker as the last comment and posts no second one."""
    gh = GH({(PLAT, 800): [question(NOW - 5 * H)]})
    c = card(col=board.AUTO_REVIEW, draft=False)
    d1, d2 = gone(), gone()
    assert settle([c], gh, d1)[0] == [f'{PLAT}#800']
    assert settle([c], gh, d2)[0] == [] and gh.posts == [(PLAT, 800)] and d2['gone'][f'{PLAT}#1179']['settled']
    assert settle([c], gh, d1)[0] == [] and gh.reads == 3  # 2 reads (plan, before the post), 1 for d2; settled: not read again


def test_the_same_number_in_two_repos_is_settled_per_repo():
    """Class 4: the record of platform#1179 never settles tangentswarm#1179's issue."""
    gh = GH({(TS, 800): [question(NOW - 5 * H)]})
    d = gone(PLAT)
    assert settle([card(repo=TS, col=board.AUTO_REVIEW, draft=False)], gh, d)[0] == [] and gh.posts == []


def test_an_issue_in_another_repo_gets_the_post_in_its_repo():
    gh = GH({(TS, 800): [question(NOW - 5 * H)]})
    assert settle([card(col=board.AUTO_REVIEW, draft=False)], gh, gone())[0] == [f'{TS}#800']
    assert gh.posts == [(TS, 800)]


def test_a_dry_run_posts_nothing():
    gh = GH({(PLAT, 800): [question(NOW - 5 * H)]})
    d = gone()
    done, out = settle([card(col=board.AUTO_REVIEW, draft=False)], gh, d, dry=True)
    assert done == [] and gh.posts == [] and not d['gone'][f'{PLAT}#1179'].get('settled')
    assert 'would settle' in out[0]


def test_run_settles_after_the_requeue(monkeypatch):
    record()
    bounce()
    f = Fake()
    gh = GH({(PLAT, 800): [question(1.0)]})  # long before any requeue
    monkeypatch.setattr(sweep, 'read_cards', lambda gql, b: [card(col=board.NEEDS_INPUT)] if PLAT in b.repos else [])
    sweep.run(None, now=NOW, out=lambda line: None, live=set(), parked=lambda c: True, waiting=lambda c: False,
              starter=lambda c, rule, why: (True, 'ok'), room=lambda: 1, exited=False, fresh=lambda c: None,
              busy=lambda c: None, fix=dict(reread=f.reread, asker=f.ask), gone=f.kw(),
              settle=dict(read=gh.read, post=gh.post))
    assert gh.posts == [(PLAT, 800)] and sweep.load()['gone'][f'{PLAT}#1179']['settled']


class Racy(GH):
    """GH where each post runs a change first: changes[k](gh) before the post k."""

    def __init__(self, issues, changes, **kw):
        super().__init__(issues, **kw)
        self.changes = changes

    def post(self, repo, n, body):
        change = self.changes.get(len(self.posts))
        if change:
            change(self)
        super().post(repo, n, body)


def test_a_new_question_during_the_posts_is_never_settled():
    """Codex on PR #804 (class 1, interleaving): a worker asks a new question on the second
    issue while the swarm posts on the first. The fresh read before the second post sees it:
    no marker over it, and open_question still holds the PR."""
    gh = Racy({(PLAT, 800): [question(NOW - 5 * H)], (PLAT, 801): [question(NOW - 4 * H)]},
              {0: lambda g: g.issues[(PLAT, 801)].append(question(NOW + 30))})
    d = gone()
    done, out = settle([card(col=board.AUTO_REVIEW, draft=False)], gh, d)
    assert done == [f'{PLAT}#800'] and gh.posts == [(PLAT, 800)]
    assert any(f'{PLAT}#801 changed before the settle comment' in line for line in out)
    assert advance.open_question(gh.pr(), PLAT) == 'issue #801 has an unanswered question for Michal'
    assert d['gone'][f'{PLAT}#1179']['settled']  # the new question is the worker's: no later post


def test_a_pr_back_to_draft_during_the_posts_stops_them():
    """The same race for the PR: back in Needs Input (a draft) or at a new head before the
    second post. No more posts, and the record stays open for the next sweep."""
    for change in (lambda g: setattr(g, 'draft', True), lambda g: setattr(g, 'head', 'c' * 40)):
        gh = Racy({(PLAT, 800): [question(NOW - 5 * H)], (PLAT, 801): [question(NOW - 4 * H)]}, {0: change})
        d = gone()
        done, _ = settle([card(col=board.AUTO_REVIEW, draft=False)], gh, d)
        assert done == [f'{PLAT}#800'] and gh.posts == [(PLAT, 800)] and not d['gone'][f'{PLAT}#1179'].get('settled')


def test_a_failed_read_before_a_post_stops_the_posts_and_records_nothing():
    def fail(g):
        g.read_ok = False
    gh = Racy({(PLAT, 800): [question(NOW - 5 * H)], (PLAT, 801): [question(NOW - 4 * H)]}, {0: fail})
    d = gone()
    done, out = settle([card(col=board.AUTO_REVIEW, draft=False)], gh, d)
    assert done == [f'{PLAT}#800'] and gh.posts == [(PLAT, 800)] and not d['gone'][f'{PLAT}#1179'].get('settled')
    assert any('read before the settle comment' in line for line in out)
