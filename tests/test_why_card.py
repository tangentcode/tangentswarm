"""web/server/why_card.py: why a Table row's cards wait, for its popover and the tooltips of its
marks (tangentswarm #788): the Needs Input question and the Blocked reason, read through REST."""
import io
import json
import os
import shlex
from pathlib import Path

import pytest

from tangentswarm.agent_report import BLOCKED_MARK
from tangentswarm.blocked import HOLD_MARK, LIFT_MARK, hold_body
from tangentswarm.questioncard import body as question_body
from tangentswarm.stophook import QUESTION_MARK

WEB_SERVER = Path(__file__).resolve().parents[1] / 'web' / 'server'
PL = 'tangentcode/platform'
SW = 'tangentcode/tangentswarm'


@pytest.fixture
def wc(monkeypatch):
    monkeypatch.syspath_prepend(str(WEB_SERVER))
    import why_card
    return why_card


def c(body, at, cid='1', url=''):
    return {'node_id': cid, 'body': body, 'created_at': at, 'html_url': url or f'https://github.com/x/y/pull/1#issuecomment-{cid}'}


def dep(repo, n, state='open', title=''):
    return {'number': n, 'state': state, 'title': title or f't{n}', 'html_url': f'https://github.com/{repo}/issues/{n}',
            'repository_url': f'https://api.github.com/repos/{repo}'}


def fake(comments=None, deps=None, fail=()):
    """A gh that answers from comments {ref: [comment]} and deps {ref: dep} (one page each).
    fail: refs whose reads raise. A ref with no entry is a 404 on its blocked_by read."""
    calls = []

    def sh(argv):
        calls.append(argv)
        if '--slurp' in argv:
            raise RuntimeError('unknown flag: --slurp')   # gh 2.45 (tangentswarm #893)
        path = argv[-1]
        repo = '/'.join(path.split('/')[1:3])
        n = int(path.split('/')[4])
        ref = f'{repo}#{n}'
        if ref in fail:
            raise RuntimeError('HTTP 502: Bad Gateway')
        if path.endswith('/dependencies/blocked_by'):
            if ref not in (deps or {}):
                raise RuntimeError('gh: Not Found (HTTP 404)')
            return json.dumps([deps[ref]])
        return json.dumps((comments or {}).get(ref, []))
    sh.calls = calls
    return sh


def test_the_question_of_a_pr_in_needs_input_from_the_pr_or_its_issue(wc):
    q = question_body(QUESTION_MARK, 1081, 'Option A or B?\n\nSay which.', issues=[1064])
    sh = fake({f'{PL}#1081': [c('older talk', '2026-12-20T10:00:00Z', '1')],
               f'{PL}#1064': [c(q, '2026-12-20T11:00:00Z', '2', 'https://github.com/tangentcode/platform/issues/1064#issuecomment-2')]})
    got = wc.why([f'{PL}#1064', f'{PL}#1081'], sh=sh, now=5)
    assert got['ok'] and got['errors'] == []
    assert got['question']['text'] == 'Option A or B?\n\nSay which.'
    assert got['question']['on'] == f'{PL}#1064'
    assert got['question']['url'].endswith('#issuecomment-2')
    assert got['question']['answered'] is False and got['question']['blocker'] is False
    assert got['question']['at'] > 0
    assert got['blocked'] == {'by': [], 'source': '', 'reason': '', 'at': 0, 'url': ''}
    # REST only: no GraphQL call
    assert all(a[:2] == ['gh', 'api'] and 'graphql' not in a for a in sh.calls)


def test_the_newest_question_wins_and_a_later_human_comment_answers_it(wc):
    sh = fake({f'{PL}#1081': [c(f'{QUESTION_MARK}\nold ask', '2026-12-20T10:00:00Z', '1'),
                              c(f'{QUESTION_MARK}\nnew ask', '2026-12-20T12:00:00Z', '2'),
                              c('Option A.', '2026-12-20T13:00:00Z', '3')]})
    got = wc.why([f'{PL}#1081'], sh=sh)
    assert got['question']['text'] == 'new ask'
    assert got['question']['answered'] is True


def test_a_swarm_comment_after_the_question_is_no_answer(wc):
    sh = fake({f'{PL}#1081': [c(f'{QUESTION_MARK}\nask', '2026-12-20T10:00:00Z', '1'),
                              c(f'{HOLD_MARK}\nnote', '2026-12-20T11:00:00Z', '2')]})
    assert wc.why([f'{PL}#1081'], sh=sh)['question']['answered'] is False


def test_a_blocker_report_is_marked(wc):
    b = question_body(f'{QUESTION_MARK}\n{BLOCKED_MARK}', 73, 'The API is down.', kind='blocker')
    got = wc.why([f'{SW}#73'], sh=fake({f'{SW}#73': [c(b, '2026-12-20T10:00:00Z')]}))
    assert got['question']['blocker'] is True
    assert got['question']['text'] == 'The API is down.'


def test_the_open_native_blockers_of_the_pr_and_its_issue(wc):
    sh = fake(deps={f'{PL}#810': dep(PL, 806, title='Scene editor'), f'{PL}#819': dep(PL, 805, state='closed')})
    got = wc.why([f'{PL}#810', f'{PL}#819'], sh=sh)
    assert got['blocked']['source'] == 'native'
    assert got['blocked']['by'] == [{'ref': f'{PL}#806', 'title': 'Scene editor', 'url': f'https://github.com/{PL}/issues/806', 'state': 'open'}]


def test_a_blocker_in_another_repo_keeps_its_repo_and_shows_once(wc):
    sh = fake(deps={f'{PL}#1': dep(SW, 9), f'{PL}#2': dep(SW, 9)})
    got = wc.why([f'{PL}#1', f'{PL}#2'], sh=sh)
    assert [b['ref'] for b in got['blocked']['by']] == [f'{SW}#9']


def test_the_fallback_blocked_by_comment_with_its_reason(wc):
    note = hold_body([('tangentcode/implish', 3)], 'needs the new parser')
    sh = fake({'tangentcode/implish#25': [c(note, '2026-12-20T10:00:00Z', '7', 'https://github.com/tangentcode/implish/pull/25#issuecomment-7')]})
    got = wc.why(['tangentcode/implish#25'], sh=sh)
    assert got['blocked']['source'] == 'comment'
    assert got['blocked']['by'] == [{'ref': 'tangentcode/implish#3', 'title': '', 'url': 'https://github.com/tangentcode/implish/issues/3', 'state': ''}]
    assert got['blocked']['reason'] == 'needs the new parser'
    assert got['blocked']['url'].endswith('#issuecomment-7')
    assert got['blocked']['at'] > 0


def test_a_lifted_hold_and_a_native_blocker_win_over_old_notes(wc):
    """Stale state: a lift comment after the hold drops it; an open native link wins over a note."""
    note = hold_body([(SW, 3)], 'r')
    lifted = fake({f'{SW}#73': [c(note, '2026-12-20T10:00:00Z', '1'), c(f'{LIFT_MARK}\nlifted', '2026-12-20T11:00:00Z', '2')]})
    assert wc.why([f'{SW}#73'], sh=lifted)['blocked']['source'] == ''
    both = fake({f'{SW}#73': [c(note, '2026-12-20T10:00:00Z', '1')]}, deps={f'{SW}#73': dep(SW, 8)})
    got = wc.why([f'{SW}#73'], sh=both)
    assert got['blocked']['source'] == 'native' and [b['ref'] for b in got['blocked']['by']] == [f'{SW}#8']


def test_the_newest_note_of_all_refs_is_the_one_shown(wc):
    """Out of order across threads: the notes of every ref are merged by time."""
    sh = fake({f'{SW}#2': [c(hold_body([(SW, 30)], 'new'), '2026-12-20T12:00:00Z', '2')],
               f'{SW}#1': [c(hold_body([(SW, 10)], 'old'), '2026-12-20T10:00:00Z', '1')]})
    got = wc.why([f'{SW}#2', f'{SW}#1'], sh=sh)
    assert [b['ref'] for b in got['blocked']['by']] == [f'{SW}#30'] and got['blocked']['reason'] == 'new'


def test_a_failed_ref_is_reported_and_the_rest_is_shown(wc):
    q = f'{QUESTION_MARK}\nask'
    got = wc.why([f'{PL}#1', f'{PL}#2'], sh=fake({f'{PL}#2': [c(q, '2026-12-20T10:00:00Z')]}, fail={f'{PL}#1'}))
    assert got['ok'] is True and got['question']['text'] == 'ask'
    assert len(got['errors']) == 1 and got['errors'][0].startswith(f'{PL}#1: ')
    bad = wc.why([f'{PL}#1'], sh=fake(fail={f'{PL}#1'}))
    assert bad['ok'] is False and bad['question'] is None


def test_no_question_and_no_blocker(wc):
    got = wc.why([f'{PL}#5'], sh=fake())
    assert got['ok'] and got['question'] is None and got['blocked']['by'] == []


def test_question_text_of_an_older_comment_with_no_head(wc):
    assert wc.question_text(f'{QUESTION_MARK}\n{BLOCKED_MARK}\nplain words') == 'plain words'
    assert wc.question_text('**The question:**\n\n> a\n>\n> b\n\nTo answer: reply') == 'a\n\nb'


def test_main_refuses_bad_refs_and_prints_json(wc):
    out = io.StringIO()
    assert wc.main(['a/b#1;x'], sh=fake(), out=out) == 2
    assert json.loads(out.getvalue())['ok'] is False
    out = io.StringIO()
    assert wc.main(['--help'], sh=fake(), out=out) == 2
    assert wc.main([f'{PL}#{i}' for i in range(1, wc.MAX_REFS + 2)], sh=fake(), out=io.StringIO()) == 2
    out = io.StringIO()
    assert wc.main([f'{PL}#5', f'{PL}#5'], sh=fake(), out=out) == 0
    assert json.loads(out.getvalue())['refs'] == [f'{PL}#5']


def test_a_lift_on_one_ref_does_not_end_the_hold_of_another(wc):
    """Codex on PR #793: the issue's hold stays when the PR's own, later hold is lifted."""
    sh = fake({f'{SW}#1': [c(hold_body([(SW, 10)], 'issue hold'), '2026-12-20T10:00:00Z', '1')],
               f'{SW}#2': [c(hold_body([(SW, 20)], 'pr hold'), '2026-12-20T10:30:00Z', '2'),
                           c(f'{LIFT_MARK}\nlifted', '2026-12-20T11:00:00Z', '3')]})
    got = wc.why([f'{SW}#1', f'{SW}#2'], sh=sh)
    assert got['blocked']['source'] == 'comment'
    assert [b['ref'] for b in got['blocked']['by']] == [f'{SW}#10'] and got['blocked']['reason'] == 'issue hold'


def test_a_lift_on_one_ref_ends_only_its_own_hold_in_either_order(wc):
    """The neighbor case: the issue's hold is lifted and the PR's hold, older, stays."""
    sh = fake({f'{SW}#2': [c(hold_body([(SW, 20)], 'pr hold'), '2026-12-20T09:00:00Z', '2')],
               f'{SW}#1': [c(hold_body([(SW, 10)], 'issue hold'), '2026-12-20T10:00:00Z', '1'),
                           c(f'{LIFT_MARK}\nlifted', '2026-12-20T11:00:00Z', '3')]})
    got = wc.why([f'{SW}#1', f'{SW}#2'], sh=sh)
    assert [b['ref'] for b in got['blocked']['by']] == [f'{SW}#20']
    both = fake({f'{SW}#1': [c(hold_body([(SW, 10)], 'a'), '2026-12-20T10:00:00Z', '1'), c(f'{LIFT_MARK}\nx', '2026-12-20T11:00:00Z', '2')],
                 f'{SW}#2': [c(hold_body([(SW, 20)], 'b'), '2026-12-20T09:00:00Z', '3'), c(f'{LIFT_MARK}\ny', '2026-12-20T09:30:00Z', '4')]})
    assert wc.why([f'{SW}#1', f'{SW}#2'], sh=both)['blocked']['source'] == ''


@pytest.mark.parametrize('sep', ['', '\n', None], ids=['joined', 'newline', 'merged'])
def test_every_page_is_read_in_each_output_form_of_gh(wc, sep):
    """tangentswarm #893: gh prints the pages one after the other, or merged into one list."""
    def text(pages):
        return json.dumps(sum(pages, [])) if sep is None else sep.join(json.dumps(p) for p in pages) + '\n'

    def sh(argv):
        if argv[-1].endswith('/blocked_by'):
            return text([[dep(PL, 1)], [dep(PL, 2)]])
        return text([[c(f'{QUESTION_MARK}\nold ][ ask', '2026-12-20T10:00:00Z', '1')],
                     [c(f'{QUESTION_MARK}\nnew ask', '2026-12-20T12:00:00Z', '2')], []])
    got = wc.why([f'{PL}#5'], sh=sh)
    assert got['errors'] == [] and got['question']['text'] == 'new ask'
    assert [b['ref'] for b in got['blocked']['by']] == [f'{PL}#1', f'{PL}#2']


def test_an_empty_answer_has_no_items_and_a_cut_off_one_is_an_error(wc):
    assert wc._pages('') == wc._pages(None) == wc._pages('[]') == wc._pages('[][]\n') == []
    got = wc.why([f'{PL}#5'], sh=lambda argv: '[{"body": "a"}][{"bo')
    assert got['ok'] is False and len(got['errors']) == 1


def test_a_gh_with_no_slurp_flag_answers(wc, monkeypatch, tmp_path):
    """The real gh() runs a gh on PATH that refuses --slurp, as Ubuntu's gh 2.45 does."""
    pages = json.dumps([c('talk', '2026-12-20T10:00:00Z', '1')]) + json.dumps([c(f'{QUESTION_MARK}\nask', '2026-12-20T11:00:00Z', '2')])
    exe = tmp_path / 'gh'
    exe.write_text('#!/bin/sh\nfor a in "$@"; do\n  case "$a" in\n'
                   '    --slurp) echo "unknown flag: --slurp" >&2; exit 1;;\n'
                   '    */blocked_by) echo "[]"; exit 0;;\n  esac\ndone\n'
                   f"printf '%s' {shlex.quote(pages)}\n")
    exe.chmod(0o755)
    monkeypatch.setenv('PATH', f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    got = wc.why([f'{PL}#5'])
    assert got['errors'] == [] and got['question']['text'] == 'ask'


def test_the_status_page_unit_finds_the_gh_of_memnar_first():
    """deploy/swarm-status-page.service is a system unit: it gets no login PATH, so it sets one."""
    text = (WEB_SERVER.parents[1] / 'deploy' / 'swarm-status-page.service').read_text()
    paths = [ln.split('PATH=', 1)[1].split(':') for ln in text.splitlines() if ln.startswith('Environment=PATH=')]
    assert len(paths) == 1
    assert paths[0][0] == '/home/memnar/bin' and {'/usr/local/bin', '/usr/bin', '/bin'} <= set(paths[0])
    # the shim reads as the minbot app; the page posts replies as the user (needs_input_reply.py)
    assert not any('ghshim' in p for p in paths[0])
    assert '%h' not in text.split('[Unit]', 1)[1]   # in a system unit %h is root's home
