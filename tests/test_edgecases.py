"""The edge-case checklist that cuts Codex review rounds (tangentswarm #583): the brief section and
self-review step, the P0/P1 class line of each Codex relay, and the round flag of the status page.
No network: the PR reads and the event DB are fakes."""
import pytest

from tangentswarm import advance as A, codexrounds as CR, edgecases as E, eventdb, launcher as L, p6launch, \
    runners, slots, status_api as S, webhook as W

from test_status_api import Env, node
from test_webhook import Fake, codex_pr

TS = 'tangentcode/tangentswarm'
CODEX = {'login': 'chatgpt-codex-connector'}
H = 'a' * 40


def badge(prio, title):
    return (f'**<sub><sub>![{prio} Badge](https://img.shields.io/badge/{prio}-orange?style=flat)</sub></sub>  '
            f'{title}**\n\nThe details.')


def thread(prio, title, path='tangentswarm/x.py', login=CODEX, resolved=False, outdated=False):
    return {'id': f'T-{title}', 'isResolved': resolved, 'isOutdated': outdated,
            'comments': {'nodes': [{'author': login, 'path': path, 'body': badge(prio, title),
                                    'originalCommit': {'oid': H}}]}}


def pr_with(*threads):
    full = codex_pr(H, findings=True)
    full['reviewThreads'] = {'nodes': list(threads)}
    return full


# -- the brief ---------------------------------------------------------------------------------

def test_every_item_is_in_the_project_6_brief_with_a_test_rule():
    text = p6launch.brief_text(TS, 583, 'Cut rounds', 'cut', 685, '/wt', spec='The spec.')
    assert '## Edge-case checklist (required)' in text and 'add a test for each item' in text
    for name, rule in E.ITEMS:
        assert f'{name}: {rule}' in text
    # the self-review comes before the PR is marked ready and Codex is asked
    assert text.index(E.SELF_REVIEW) < text.index('gh pr ready 685') < text.index('`@codex review` ONCE')
    # the spec stays the last section
    assert text.index('## Edge-case checklist') < text.index('## The issue text at launch')


@pytest.mark.parametrize('runner', runners.RUNNERS)
def test_every_item_is_in_the_platform_brief_for_each_runner(runner):
    text = L.brief_text(412, 'Board marks', 'board-marks', 601, runner=runner)
    assert all(f'{name}: {rule}' in text for name, rule in E.ITEMS)
    assert text.index('review your own diff against the edge-case checklist') < text.index('## Edge-case checklist')
    assert L.names_task(text, 412, 'board-marks')  # the first line still names the task


# -- the P0/P1 titles so far ---------------------------------------------------------------------

def test_prior_titles_keep_p0_and_p1_of_every_state_once():
    full = pr_with(thread('P1', 'Lock is not released'),
                   thread('P0', 'Old head lost', resolved=True),
                   thread('P1', 'Stale answer routed', outdated=True),
                   thread('P2', 'A minor case'),
                   thread('P1', 'Not Codex', login={'login': 'someone'}),
                   thread('P1', 'Lock is not released'))
    assert E.prior_titles(full) == ['P1 tangentswarm/x.py: Lock is not released',
                                    'P0 tangentswarm/x.py: Old head lost',
                                    'P1 tangentswarm/x.py: Stale answer routed']


def test_no_p0_or_p1_gives_no_class_line():
    assert E.relay_lines(pr_with(thread('P2', 'A minor case'))) == ''
    assert E.relay_lines({}) == '' and E.relay_lines(None) == ''


def test_the_class_line_is_capped_in_titles_and_length():
    n = E.TITLES_MAX + 2
    full = pr_with(*[thread('P1', f'finding {k} ' + 'x' * 300) for k in range(n)])
    line = E.relay_lines(full)
    assert line.startswith('CLASS RULE:') and '(and 2 more)' in line
    assert line.count('finding ') == E.TITLES_MAX
    assert len(line) < E.TITLES_MAX * (E.TITLE_CHARS + 2) + 200


# -- the relays ----------------------------------------------------------------------------------

def test_the_codex_relay_names_the_earlier_p1_classes():
    """The relay of round N lists a P1 that an earlier round found and the worker resolved."""
    full = pr_with(thread('P1', 'Retry not queued when the route fails'),
                   thread('P1', 'Claim kept when the move fails', resolved=True, outdated=True))
    ex = Fake(col='Auto Review', full=full)
    ex.run(W.Action('codex', 541))
    text = ex.relays[0][1]
    assert 'ROOT-CAUSE RULE' in text and 'CLASS RULE' in text
    assert 'Retry not queued when the route fails' in text and 'Claim kept when the move fails' in text


def test_the_codex_relay_has_no_class_line_without_p0_or_p1():
    ex = Fake(col='Auto Review', full=pr_with(thread('P2', 'A minor case')))
    ex.run(W.Action('codex', 541))
    assert ex.relays and 'CLASS RULE' not in ex.relays[0][1]


def test_the_rework_text_names_the_classes_and_fits_the_feedback_limit():
    open_thr = [thread('P1', f'open {k} ' + 'y' * 500) for k in range(6)]
    full = pr_with(*open_thr, thread('P0', 'Older class', resolved=True))
    text = A.thread_rework_text(7, H, open_thr, repo=TS, full=full)
    assert 'CLASS RULE' in text and 'Older class' in text and text.endswith('not only the cited lines.')
    assert len(text) <= slots.FEEDBACK_MAX
    assert 'CLASS RULE' not in A.thread_rework_text(7, H, open_thr, repo=TS)  # no read: as before


# -- the round count and the flag ---------------------------------------------------------------

def test_round_counts_are_keyed_by_repo(tmp_path):
    """Class 4: PR 7 in two repos, and a platform row with no repo."""
    st = eventdb.EventStore(str(tmp_path / 'e.sqlite'))
    for k in range(3):
        CR.log_round(7, f'{k:040x}', 'test', repo=TS, store=st)
    CR.log_round(7, 'b' * 40, 'test', repo=CR.REPO, store=st)
    assert CR.round_counts(st) == {(TS, 7): 3, (CR.REPO, 7): 1}
    assert CR.round_counts(st)[(TS, 7)] == CR.round_count(7, TS, st)


def test_round_counts_count_the_reasks(tmp_path):
    """tangentswarm #823: a codex-retry row (a re-ask of the same head) counts on the status
    page, keyed by repo as the rounds are (class 4)."""
    st = eventdb.EventStore(str(tmp_path / 'e.sqlite'))
    CR.log_round(7, 'a' * 40, 'test', repo=TS, store=st)
    CR.log_retry(7, 'a' * 40, 'test', 'the worker says this head is done', repo=TS, store=st)
    CR.log_retry(7, 'b' * 40, 'test', 'no Codex answer for 30 min', repo=CR.REPO, store=st)
    assert CR.round_counts(st) == {(TS, 7): 2, (CR.REPO, 7): 1}


def test_flagged_reads_the_configured_threshold(monkeypatch):
    monkeypatch.setattr(E, 'FLAG_AT', 4)
    assert not E.flagged(3) and E.flagged(4) and E.flagged(9) and not E.flagged(None)


def test_with_rounds_copies_and_marks_pr_cards_only():
    cards = [{'number': 7, 'repo': TS, 'kind': 'pr'}, {'number': 7, 'repo': 'o/x', 'kind': 'pr'},
             {'number': 8, 'repo': TS, 'kind': 'issue'}]
    out = S.with_rounds(cards, {(TS, 7): E.FLAG_AT, ('o/x', 9): 99})
    assert (out[0]['codex_rounds'], out[0]['codex_flag']) == (E.FLAG_AT, True)
    assert (out[1]['codex_rounds'], out[1]['codex_flag']) == (0, False)  # the same number in another repo
    assert 'codex_rounds' not in out[2]
    assert 'codex_rounds' not in cards[0]  # a kept board read is not changed


def test_places_give_each_pr_card_its_rounds_and_flag(tmp_path):
    e = Env(tmp_path, nodes4=[node(2, 'Auto Review'), node(3, 'Auto Review'), node(4, 'Triage', 'Issue')])
    for k in range(E.FLAG_AT):
        CR.log_round(2, f'{k:040x}', 'test', repo=CR.REPO, store=e.store)
    CR.log_round(3, 'c' * 40, 'test', repo=CR.REPO, store=e.store)
    CR.log_round(3, 'd' * 40, 'test', repo=TS, store=e.store)  # PR 3 of another repo
    st, obj = e.get('/api/swarms/4/places')
    cards = {c['number']: c for p in obj['places'] for c in p['cards']}
    assert st == 200
    assert (cards[2]['codex_rounds'], cards[2]['codex_flag']) == (E.FLAG_AT, True)
    assert (cards[3]['codex_rounds'], cards[3]['codex_flag']) == (1, E.FLAG_AT <= 1)
    assert 'codex_rounds' not in cards[4]


def test_places_still_answer_when_the_event_db_fails(tmp_path):
    """Class 3: a failed count read is no count, not a failed board view."""
    e = Env(tmp_path, nodes4=[node(2, 'Auto Review')])

    def broken():
        raise RuntimeError('database is locked')
    e.api.src._events = broken
    st, obj = e.get('/api/swarms/4/places')
    card = next(c for p in obj['places'] for c in p['cards'])
    assert st == 200 and card['codex_rounds'] == 0 and card['codex_flag'] is False
