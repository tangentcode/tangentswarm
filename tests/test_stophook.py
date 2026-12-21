"""swarm-stop-hook (tangentswarm #28): a finished, pushed worker PR is marked ready, gets
"@codex review" and moves to Auto Review at once, not at the next 15-minute tick."""
import io
import json
import subprocess

import pytest

from tangentswarm import ghretry
from tangentswarm import board, slots, stophook, tick


def run(cwd, *a):
    return subprocess.run(['git', *a], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


def pr_node(n, branch, col, draft=True):
    return {'id': f'ITEM{n}', 'fieldValueByName': {'name': col, 'optionId': board.OPTION.get(col)},
            'content': {'__typename': 'PullRequest', 'number': n, 'state': 'OPEN', 'isDraft': draft,
                        'headRefName': branch, 'repository': {'nameWithOwner': stophook.REPO}}}


class G(dict):
    def __init__(self, head, col=board.IN_PROGRESS, draft=True, codex=None, findings=False, branch='feat'):
        super().__init__()
        from boardfake import answer
        self.moves = []
        comments = [{'author': {'login': 'chatgpt-codex-connector'},
                     'body': f"Reviewed commit {head[:8]}. Didn't find any major issues."}] if codex else []
        threads = [{'isResolved': False, 'isOutdated': False,
                    'comments': {'nodes': [{'author': {'login': 'chatgpt-codex-connector'}}]}}] if findings else []
        full = {'number': 7, 'headRefOid': head, 'isDraft': draft, 'comments': {'nodes': comments},
                'reviewThreads': {'nodes': threads}, 'reviews': {'nodes': []},
                'commits': {'nodes': [{'commit': {'committedDate': '2026-11-15T05:00:00Z'}}]}}
        self.update(gql=lambda q, **v: answer([pr_node(7, branch, col, draft)]),
                    fetch=lambda n, refresh=False: full, move=lambda item, col: self.moves.append((item, col)))


def handoff(wt, g, **kw):
    calls = []
    line = stophook.run(wt, g=g, sh=calls.append, merges=lambda cwd, head: kw.get('clean', True),
                        sleep=lambda s: None)
    return line, calls


def test_a_finished_pushed_draft_is_marked_ready_asked_for_codex_and_moved(wt):
    head = run(wt, 'rev-parse', 'HEAD')
    g = G(head)
    line, calls = handoff(wt, g)
    assert calls == [['gh', 'pr', 'ready', '7', '-R', stophook.REPO],
                     ghretry.comment_argv(stophook.REPO, 7, '@codex review')]
    assert g.moves == [('ITEM7', 'Auto Review')]
    assert line.endswith(f'#7 head {head[:7]} pushed. Marked the pull request ready, posted "@codex review", '
                         'and moved the card to Auto Review.')
    assert stophook.run(wt, g=g, sh=calls.append) is None and len(calls) == 2  # once per head
    assert tick.State(tick.STATE_DIR / 'state.json').done(f'codex-request:7@{head}')  # swarm-tick will not post again


def test_a_codex_clean_head_runs_the_minbot_check(wt, monkeypatch):
    head = run(wt, 'rev-parse', 'HEAD')
    g = G(head, codex=True)
    ran = []
    calls = []
    line = stophook.run(wt, g=g, sh=calls.append, merges=lambda cwd, head: True, sleep=lambda s: None,
                        minbot=lambda n: ran.append(n) or 'MinBot-pass #7 at abc: pass comment, Auto Review -> Ready')
    assert calls == [['gh', 'pr', 'ready', '7', '-R', stophook.REPO]]  # no "@codex review"
    assert g.moves == [('ITEM7', 'Auto Review')] and ran == [7]
    assert line.endswith(f'#7 head {head[:7]} is already Codex-clean. Marked the pull request ready, and ran the '
                         'MinBot check: MinBot-pass #7 at abc: pass comment, Auto Review -> Ready')


@pytest.mark.parametrize('case, want', [
    ('dirty', 'not finished: uncommitted changes'),
    ('unpushed', 'is not pushed (origin has '),
])
def test_an_unfinished_worktree_is_left_alone(wt, case, want):
    if case == 'dirty':
        (wt / 'b.txt').write_text('changed\n')
    else:
        (wt / 'c.txt').write_text('c\n')
        run(wt, 'add', '.')
        run(wt, 'commit', '-qm', 'more')
    line, calls = handoff(wt, G(run(wt, 'rev-parse', 'HEAD')))
    assert want in line and calls == []


def test_open_codex_findings_are_left_alone_and_a_main_conflict_is_not_marked_ready(wt):
    head = run(wt, 'rev-parse', 'HEAD')
    g = G(head, findings=True)
    g['fetch'](7)['reviews']['nodes'].append({'author': {'login': 'chatgpt-codex-connector'},
                                              'commit': {'oid': head}, 'comments': {'totalCount': 1}})
    line, calls = handoff(wt, g)
    assert 'Codex findings are open on this head' in line and calls == [] and g.moves == []
    (wt / 'c.txt').write_text('c\n')
    run(wt, 'add', '.')
    run(wt, 'commit', '-qm', 'next')
    run(wt, 'push', '-q', 'origin', 'feat')
    head = run(wt, 'rev-parse', 'HEAD')
    line, calls = handoff(wt, G(head), clean=False)
    assert 'does not merge cleanly onto origin/main' in line and calls == []


def test_a_card_outside_in_progress_and_auto_review_is_not_touched(wt):
    head = run(wt, 'rev-parse', 'HEAD')
    g = G(head, col=board.READY, draft=False)
    line, calls = handoff(wt, g)
    assert 'the card is in Ready: nothing to do' in line and calls == [] and g.moves == []


@pytest.mark.parametrize('col', [board.DEFERRED, board.BLOCKED, board.DISCUSS, board.TRIAGE])
def test_a_pushed_head_on_a_held_card_is_handled_with_no_handoff(wt, col):
    """tangentswarm #404: platform #458-#463 were in Deferred. The hook said "nothing to do",
    the handoff answered not done, and the pane watcher filed an incident for each one. A
    held card is handled: outcome 'held', nothing moved, marked ready or posted."""
    head = run(wt, 'rev-parse', 'HEAD')
    g, calls, outcome = G(head, col=col), [], {}
    line = stophook.run(wt, g=g, sh=calls.append, merges=lambda cwd, head: True, sleep=lambda s: None,
                        force=True, outcome=outcome)
    assert f'the card is in {col} (held): no handoff' in line
    assert outcome == {'state': 'held'} and calls == [] and g.moves == []


def test_a_held_head_is_handed_off_when_its_card_is_back_in_in_progress(wt):
    """Codex on PR #418: a held head was marked seen, so a later Stop at the same head with the
    card back in In Progress did nothing."""
    head = run(wt, 'rev-parse', 'HEAD')
    line, calls = handoff(wt, G(head, col=board.DEFERRED))
    assert '(held): no handoff' in line and calls == []
    from tangentswarm import boardcache
    boardcache.PATH.unlink(missing_ok=True)  # the card moved: the next board read sees In Progress
    g = G(head)
    line, calls = handoff(wt, g)
    assert calls[0] == ['gh', 'pr', 'ready', '7', '-R', stophook.REPO] and g.moves == [('ITEM7', 'Auto Review')]


def test_a_cloud_worker_on_a_held_card_is_handled(monkeypatch):
    monkeypatch.setattr(stophook, 'find_pr', lambda g, branch: (7, 'ITEM7', board.DEFERRED, None))
    from tangentswarm import agent_report
    monkeypatch.setattr(agent_report, 'pending_input', lambda n: False)
    outcome, calls = {}, []
    line = stophook.hand_off_remote('feat', g={'fetch': lambda *a, **k: pytest.fail('no PR read')},
                                    sh=calls.append, outcome=outcome)
    assert 'the card is in Deferred (held): no handoff' in line and outcome == {'state': 'held'} and calls == []


def test_a_real_merge_check_against_origin_main(wt):
    head = run(wt, 'rev-parse', 'HEAD')
    assert stophook.merges_onto_main(wt, head)
    run(wt, 'checkout', '-q', 'main')
    (wt / 'b.txt').write_text('main\n')
    run(wt, 'add', '.')
    run(wt, 'commit', '-qm', 'clash')
    run(wt, 'push', '-q', 'origin', 'HEAD:main')
    run(wt, 'checkout', '-q', 'feat')
    assert not stophook.merges_onto_main(wt, head)


def test_the_hook_only_queues_a_spool_request(wt, tmp_path):
    from tangentswarm import spool
    rc = stophook.hook(io.StringIO(json.dumps({'cwd': str(wt), 'transcript_path': '/t.jsonl'})))
    reqs = list(spool.SPOOL.glob('*.req.json'))
    assert rc == 0 and len(reqs) == 1
    assert json.loads(reqs[0].read_text())['op'] == 'stophook'
    assert json.loads(reqs[0].read_text())['transcript'] == '/t.jsonl'
    assert stophook.hook(io.StringIO(json.dumps({'cwd': str(tmp_path)}))) == 0
    assert len(list(spool.SPOOL.glob('*.req.json'))) == 1  # not a worker worktree: nothing queued


def test_install_adds_the_hook_once_and_keeps_other_keys(tmp_path):
    w = tmp_path / 'platform.x'
    (w / '.claude').mkdir(parents=True)
    (w / '.claude' / 'settings.local.json').write_text('{"disabledMcpjsonServers": ["j-mcp"]}')
    assert stophook.install(w, command='/bin/swarm-stop-hook') == 'added stop hook'
    assert stophook.install(w, command='/bin/swarm-stop-hook') == 'present'
    d = json.loads((w / '.claude' / 'settings.local.json').read_text())
    assert d['disabledMcpjsonServers'] == ['j-mcp']
    assert d['hooks']['Stop'] == [{'hooks': [{'type': 'command', 'command': '/bin/swarm-stop-hook'}]}]
    (w / '.claude' / 'settings.local.json').write_text('not json')
    assert stophook.install(w, command='/bin/x').startswith('not changed')


def transcript(tmp_path, text):
    p = tmp_path / 't.jsonl'
    p.write_text('\n'.join(json.dumps(d) for d in [
        {'type': 'user', 'message': {'role': 'user', 'content': 'go'}},
        {'type': 'assistant', 'message': {'role': 'assistant', 'content': [{'type': 'text', 'text': text}]}},
        {'type': 'assistant', 'message': {'role': 'assistant', 'content': [{'type': 'tool_use', 'name': 'Bash'}]}},
    ]) + '\n')
    return p


def test_a_question_moves_an_unfinished_card_to_needs_input(wt, tmp_path):
    (wt / 'b.txt').write_text('half done\n')  # not finished
    g = G(run(wt, 'rev-parse', 'HEAD'))
    g['OPT'] = {'In Progress': 'x', 'Auto Review': 'y'}  # hr-gate has no Needs Input name
    g['project_id'], g['STATUS_FIELD'] = (lambda: 'PROJ'), 'FIELD'
    calls = []
    t = transcript(tmp_path, 'Two options here.\n\nShould the badge use the old colors or the new ones?')
    line = stophook.run(wt, g=g, sh=calls.append, transcript=str(t))
    assert calls[0] == ['gh', 'project', 'item-edit', '--id', 'ITEM7', '--project-id', 'PROJ', '--field-id', 'FIELD',
                        '--single-select-option-id', board.OPTION[board.NEEDS_INPUT]]
    assert calls[1][:4] == ['gh', 'pr', 'comment', '7'] and stophook.QUESTION_MARK in calls[1][-1]
    assert 'stopped with a question' in line and line.endswith('not marked ready.')
    again = stophook.run(wt, g=g, sh=calls.append, transcript=str(t))
    assert 'already handed to Michal' in again and len(calls) == 2  # once per question


def test_a_question_goes_on_the_pr_and_its_issue_standing_on_its_own(wt, tmp_path, monkeypatch):
    """tangentswarm #156: the card in Needs Input is the PR, so the question goes there too, with
    a summary on a brief-only body and a note on a conflict with main."""
    from tangentswarm import brief, questioncard as qc
    (wt / 'b.txt').write_text('half done\n')
    g = G(run(wt, 'rev-parse', 'HEAD'))
    g['OPT'] = {'In Progress': 'x'}
    g['project_id'], g['STATUS_FIELD'] = (lambda: 'PROJ'), 'FIELD'
    board_gql = g['gql']
    info = {'title': 'Badge colors', 'body': 'Fixes #5\n' + brief.section('b'), 'mergeable': 'CONFLICTING',
            'closingIssuesReferences': {'nodes': [{'number': 5, 'title': 'Old badge'}]}}
    g['gql'] = lambda q, **v: {'repository': {'pullRequest': info}} if q == qc.INFO_Q else board_gql(q, **v)
    real = stophook.find_pr
    monkeypatch.setattr(stophook, 'find_pr', lambda g, b, issues=False, **k: real(g, b, **k) + ([5],))
    calls = []
    t = transcript(tmp_path, 'Old colors change nothing; new ones match the doc. I pick new. Old or new?')
    line = stophook.run(wt, g=g, sh=calls.append, transcript=str(t))
    move, patch, issue, pr = calls
    assert move[-1] == board.OPTION[board.NEEDS_INPUT] and patch[:4] == ['gh', 'api', '-X', 'PATCH']
    assert issue[:4] == ['gh', 'issue', 'comment', '5'] and pr[:4] == ['gh', 'pr', 'comment', '7']
    assert pr[-1] == issue[-1] and 'PR #7: Badge colors. It fixes issue #5 (Old badge).' in pr[-1]
    assert 'also conflicts with main. The worker will fix the conflict after your answer' in pr[-1]
    assert 'posted the question on issue #5 and #7' in line
    calls.clear()  # the PR post failed last time: a retry posts it alone, the card already in Needs Input
    info['body'] = patch[-1][len('body='):]  # the summary went in last time
    marks = json.loads(stophook.SEEN.read_text())
    stophook.SEEN.write_text(json.dumps({k: v for k, v in marks.items() if not k.endswith(':pr7')}))
    g2 = G(run(wt, 'rev-parse', 'HEAD'), col=board.NEEDS_INPUT)
    g2['OPT'], g2['gql'] = g['OPT'], g['gql']
    line = stophook.run(wt, g=g2, sh=calls.append, transcript=str(t))
    assert [c[:2] for c in calls] == [['gh', 'pr']] and 'on #7' in line


def test_no_question_means_no_needs_input(wt, tmp_path):
    (wt / 'b.txt').write_text('half done\n')
    calls = []
    t = transcript(tmp_path, 'Done with step 1. Running the tests next.')
    assert stophook.run(wt, g=G('x' * 40), sh=calls.append, transcript=str(t)).endswith('uncommitted changes')
    assert calls == [] and stophook.last_question(str(t)) is None
    assert stophook.last_question(str(transcript(tmp_path, 'Which one do you want?**'))) is not None


def test_a_push_after_codex_findings_is_handed_off_for_a_new_review(wt):
    """MethBot 2026-11-15 3:05 AM ET: #518, #524 and #525 pushed a fix for a Codex finding but
    did not resolve the thread; the hook said "left to mn-workflow", which planned nothing."""
    head = run(wt, 'rev-parse', 'HEAD')
    g = G(head, findings=True)  # an open Codex thread, and no Codex result on this head yet
    calls = []
    line = stophook.run(wt, g=g, sh=calls.append, merges=lambda c, h: True, sleep=lambda s: None)
    assert calls == [['gh', 'pr', 'ready', '7', '-R', stophook.REPO],
                     ghretry.comment_argv(stophook.REPO, 7, '@codex review')]
    assert g.moves == [('ITEM7', 'Auto Review')] and 'Codex re-reviews this head' in line


def test_findings_on_a_head_codex_already_reviewed_stay_with_mn_workflow(wt):
    head = run(wt, 'rev-parse', 'HEAD')
    g = G(head, findings=True)
    g['fetch'](7)['reviews']['nodes'].append({'author': {'login': 'chatgpt-codex-connector'},
                                              'commit': {'oid': head}, 'comments': {'totalCount': 1}})
    calls = []
    line = stophook.run(wt, g=g, sh=calls.append, merges=lambda c, h: True, sleep=lambda s: None)
    assert calls == [] and g.moves == [] and 'left to mn-workflow' in line


def test_install_allows_the_linked_node_modules(tmp_path):
    """MethBot: workers stopped at a permission prompt for node_modules, a symlink to the
    main checkout outside the worktree."""
    main_nm = tmp_path / 'platform' / 'node_modules'
    main_nm.mkdir(parents=True)
    w = tmp_path / 'platform.x'
    w.mkdir()
    (w / 'node_modules').symlink_to(main_nm)
    (w / 'inside').mkdir()
    (w / 'local-link').symlink_to(w / 'inside')  # inside the worktree: not added
    assert stophook.install(w, command='/bin/h').startswith('added stop hook; allowed ')
    d = json.loads((w / '.claude' / 'settings.local.json').read_text())
    assert d['permissions']['additionalDirectories'] == [str(main_nm.resolve())]
    assert stophook.install(w, command='/bin/h') == 'present'


def test_no_handoff_while_a_dev_server_runs_in_the_worktree(wt):
    """MethBot 2026-11-15 4:31 AM ET: the worker must stop its dev servers before the handoff."""
    head = run(wt, 'rev-parse', 'HEAD')
    g, calls, told = G(head), [], []
    left = [[(4242, 'python tcode-server.py --port 5391')]]
    line = stophook.run(wt, g=g, sh=calls.append, merges=lambda c, h: True, sleep=lambda s: None,
                        procs=lambda cwd: left[0], tell=lambda n, text: told.append((n, text)))
    assert calls == [] and g.moves == [] and 'asked the worker to stop them; no handoff yet' in line
    assert told[0][0] == 7 and 'pid 4242 (python tcode-server.py --port 5391)' in told[0][1]
    left[0] = []  # the worker stopped it; its next Stop hands off
    line = stophook.run(wt, g=g, sh=calls.append, merges=lambda c, h: True, sleep=lambda s: None,
                        procs=lambda cwd: left[0], tell=lambda n, text: told.append((n, text)))
    assert 'moved the card to Auto Review' in line and len(told) == 1


def test_a_question_with_a_clean_pushed_head_goes_to_needs_input_never_ready(wt, tmp_path):
    """platform #541 (2026-11-15): step 1 done, clean pushed head, a question for Michal. The
    hook marked it ready, asked Codex, and the MinBot pass moved it to Ready."""
    head = run(wt, 'rev-parse', 'HEAD')
    g = G(head, codex=True)  # even Codex-clean
    g['OPT'] = {'In Progress': 'x'}
    g['project_id'], g['STATUS_FIELD'] = (lambda: 'PROJ'), 'FIELD'
    calls, ran = [], []
    t = transcript(tmp_path, 'Step 1 is done and pushed (partial scope). Step 2 waits for your decision.')
    line = stophook.run(wt, g=g, sh=calls.append, merges=lambda c, h: True, sleep=lambda s: None,
                        minbot=lambda n: ran.append(n), transcript=str(t))
    assert 'Moved the card to Needs Input' in line and ran == []
    assert not any(c[:3] == ['gh', 'pr', 'ready'] or ghretry.comment_body(c) == '@codex review' for c in calls)
    assert calls[0][-1] == board.OPTION[board.NEEDS_INPUT]


def test_two_hook_runs_for_one_worktree_never_overlap(wt, monkeypatch):
    import threading
    import time as T
    inside, overlap = [], []

    def slow(*a, **k):
        if inside:
            overlap.append(1)
        inside.append(1)
        T.sleep(0.2)
        inside.pop()
    monkeypatch.setattr(stophook, '_run', slow)
    ts = [threading.Thread(target=stophook.run, args=(wt,)) for _ in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(5)
    assert overlap == []


def test_a_pending_needs_input_report_holds_the_handoff(wt):
    # Codex on PR #54: the Stop hook ran before the queued report and a Codex-clean head went to Ready
    from tangentswarm import agent_report
    head = run(wt, 'rev-parse', 'HEAD')
    g = G(head, codex=True)
    ran, calls = [], []

    def go():
        return stophook.run(wt, g=g, sh=calls.append, merges=lambda cwd, head: True, sleep=lambda s: None,
                            minbot=lambda n: ran.append(n) or 'pass')
    agent_report.accept('needs-input', 7, 'mn-7-feat', question='Which?', submit=lambda *a, **k: {'queued': 'x'})
    line = go()
    assert 'reported needs-input or blocked' in line and calls == [] and g.moves == [] and ran == []
    agent_report.log('needs-input handled', 7, 'mn-7-feat')
    go()  # not marked seen: once the report is handled, the next Stop hands off
    assert ran == [7]


def test_the_539_case_a_head_handed_off_before_is_handed_off_again_when_forced(wt):
    """tangentswarm #120, platform #539: the head was handed off and Codex-clean; a later
    finding sent it back to a draft; the worker found it already fixed and pushed nothing. The
    card is in Auto Review, so the Stop hook skips the head (once per head), but a forced
    handoff (the pane watcher, a done report) marks it ready and runs the next step.
    (tangentswarm #267: with the card back in In Progress the plain Stop hands off too; see
    the next tests.)"""
    head = run(wt, 'rev-parse', 'HEAD')
    stophook._mark_seen(f'feat@{head}')  # the first handoff of this head
    g = G(head, col=board.AUTO_REVIEW, codex=True)  # Auto Review, draft, Codex clean on the head
    calls, ran = [], []
    kw = dict(g=g, sh=calls.append, merges=lambda c, h: True, sleep=lambda s: None,
              minbot=lambda n: ran.append(n) or 'MinBot ran')
    assert stophook.run(wt, **kw) is None and calls == [] and g.moves == []  # the Stop hook: nothing
    out = {}
    line = stophook.run(wt, force=True, outcome=out, **kw)
    assert calls == [['gh', 'pr', 'ready', '7', '-R', stophook.REPO]]
    assert g.moves == [] and ran == [7] and out == {'state': 'handed'}
    assert 'Marked the pull request ready' in line


@pytest.mark.parametrize('codex', [True, False])
def test_the_795_case_the_stop_hook_hands_off_a_handled_head_whose_card_is_back_in_in_progress(wt, codex):
    """tangentswarm #267, platform #795: the head was handed off on Dec 5. On Dec 7 the worker
    was started again; the card went back to In Progress as a draft, and the worker stopped
    idle with the same clean, pushed head. The Stop hook skipped it (once per head) and the PR
    sat in In Progress until the pane watcher ran. Now the plain Stop (no force, as the spool
    runs it) marks it ready and moves the card, with no pane watcher."""
    head = run(wt, 'rev-parse', 'HEAD')
    stophook._mark_seen(f'feat@{head}')  # the Dec 5 handoff of this head
    stophook._mark_seen(f'{stophook.HANDED}feat@{head}')
    g = G(head, codex=codex)  # In Progress, draft
    calls, ran, out = [], [], {}
    line = stophook.run(wt, g=g, sh=calls.append, merges=lambda c, h: True, sleep=lambda s: None,
                        minbot=lambda n: ran.append(n) or 'MinBot ran', outcome=out)
    assert calls[0] == ['gh', 'pr', 'ready', '7', '-R', stophook.REPO]
    assert g.moves == [('ITEM7', 'Auto Review')] and out == {'state': 'handed'}
    assert ran == ([7] if codex else []) and 'Marked the pull request ready' in line
    assert stophook.run(wt, g=g, sh=calls.append) is None  # the card left In Progress: once again


def test_a_real_handoff_then_a_move_back_to_in_progress_is_handed_off_again(wt):
    """The same #795 case end to end: the first Stop hands off; the card goes back to In
    Progress as a draft (the restart); the next plain Stop on the same head hands off again."""
    head = run(wt, 'rev-parse', 'HEAD')
    calls = []
    kw = dict(sh=calls.append, merges=lambda c, h: True, sleep=lambda s: None)
    assert 'moved the card to Auto Review' in stophook.run(wt, g=G(head), **kw)
    from tangentswarm import boardcache
    boardcache.moved('ITEM7', board.IN_PROGRESS)  # the restart: back to In Progress (and a draft)
    g = G(head, codex=True)  # the PR read: a draft, Codex clean on the head
    line = stophook.run(wt, g=g, minbot=lambda n: 'MinBot ran', **kw)
    assert g.moves == [('ITEM7', 'Auto Review')] and 'Marked the pull request ready' in line


def test_a_head_left_in_in_progress_on_purpose_stays_skipped(wt):
    """Codex findings open on the head: the card stays in In Progress and mn-workflow relays
    them. That is not an undone handoff: later Stops on the head read nothing and log nothing."""
    head = run(wt, 'rev-parse', 'HEAD')
    g = G(head, findings=True)
    g['fetch'](7)['reviews']['nodes'].append({'author': {'login': 'chatgpt-codex-connector'},
                                              'commit': {'oid': head}, 'comments': {'totalCount': 1}})
    line, calls = handoff(wt, g)
    assert 'left to mn-workflow' in line
    g['fetch'] = lambda n, refresh=False: pytest.fail('no PR read for a head left in In Progress')
    assert handoff(wt, g) == (None, [])


def test_a_handled_head_is_not_read_again_while_its_card_stays_out_of_in_progress(wt):
    """The once-per-head key still holds while the handoff stands: no PR read, no gh call."""
    head = run(wt, 'rev-parse', 'HEAD')
    stophook._mark_seen(f'feat@{head}')
    g = G(head, col=board.AUTO_REVIEW, draft=False)
    g['fetch'] = lambda n, refresh=False: pytest.fail('no PR read for a handled head')
    calls = []
    assert stophook.run(wt, g=g, sh=calls.append, merges=lambda c, h: True, sleep=lambda s: None) is None
    assert calls == [] and g.moves == []


def test_two_writers_of_the_seen_file_lose_no_mark(tmp_path, monkeypatch):
    """Self-check class 2: hook runs of different worktrees mark the shared SEEN file at the
    same time. Without the lock, a write from a stale read drops the other run's mark (a lost
    HANDED mark is a missed handoff)."""
    import threading
    path = tmp_path / 'seen.json'
    real = json.loads
    gate = threading.Barrier(2, timeout=0.5)

    def slow_loads(text, *a, **k):
        try:
            gate.wait()  # both writers have read the file before either writes
        except threading.BrokenBarrierError:
            pass
        return real(text, *a, **k)
    monkeypatch.setattr(stophook.json, 'loads', slow_loads)
    path.write_text('{}')
    ts = [threading.Thread(target=stophook._mark_seen, args=(k, path)) for k in ('a@1', 'b@2')]
    for x in ts:
        x.start()
    for x in ts:
        x.join(5)
    monkeypatch.setattr(stophook.json, 'loads', real)
    assert set(json.loads(path.read_text())) == {'a@1', 'b@2'}


def test_a_skipped_stop_hook_still_gets_the_pane_watcher_handoff(wt):
    """tangentswarm #267: the backup stays. The Stop hook did not run at all (not installed, or
    its spool request was lost). The pane watcher's handoff (worker_mcp.do_handoff, forced)
    marks the PR ready, asks Codex and moves the card."""
    import functools
    from tangentswarm import worker_mcp
    head = run(wt, 'rev-parse', 'HEAD')
    g = G(head)
    calls = []
    res = worker_mcp.do_handoff(wt, g=g, run=functools.partial(
        stophook.run, sh=calls.append, merges=lambda c, h: True, sleep=lambda s: None))
    assert res['done'] and res['state'] == 'handed' and res['head'] == head
    assert calls == [['gh', 'pr', 'ready', '7', '-R', stophook.REPO],
                     ghretry.comment_argv(stophook.REPO, 7, '@codex review')]
    assert g.moves == [('ITEM7', 'Auto Review')]


def test_a_forced_handoff_asks_codex_again_on_a_head_with_findings(wt):
    """tangentswarm #120: "the finding is already fixed", nothing pushed: ask Codex again."""
    head = run(wt, 'rev-parse', 'HEAD')
    g = G(head, findings=True)
    g['fetch'](7)['reviews']['nodes'].append({'author': {'login': 'chatgpt-codex-connector'},
                                              'commit': {'oid': head}, 'comments': {'totalCount': 1}})
    calls, out = [], {}
    line = stophook.run(wt, g=g, sh=calls.append, merges=lambda c, h: True, sleep=lambda s: None,
                        force=True, outcome=out)
    assert calls == [['gh', 'pr', 'ready', '7', '-R', stophook.REPO],
                     ghretry.comment_argv(stophook.REPO, 7, '@codex review')]
    assert g.moves == [('ITEM7', 'Auto Review')] and out == {'state': 'handed'} and 'left to' not in line


def test_a_forced_handoff_that_cannot_finish_says_so(wt):
    """A main conflict is not a handoff: the outcome stays empty (the watcher retries, then
    tells swarmbot)."""
    head = run(wt, 'rev-parse', 'HEAD')
    out = {}
    line = stophook.run(wt, g=G(head), sh=[].append, merges=lambda c, h: False, sleep=lambda s: None,
                        force=True, outcome=out)
    assert out == {} and 'does not merge cleanly' in line


# --- tangentswarm #148: a main conflict gets a merge-main relay or an incident ----------

def conflict_run(wt, tell=None, force=False, dry=False):
    head = run(wt, 'rev-parse', 'HEAD')
    calls = []
    line = stophook.run(wt, g=G(head), sh=calls.append, merges=lambda c, h: False, sleep=lambda s: None,
                        tell=tell, force=force, dry=dry)
    return head, line, calls


def test_a_main_conflict_sends_the_worker_a_merge_main_relay_once_per_head(wt):
    told = []
    head, line, calls = conflict_run(wt, tell=lambda n, text: told.append((n, text)) or True)
    assert calls == [] and stophook.INCIDENTS == []  # never marked ready, no incident
    assert told and told[0][0] == 7 and 'git merge origin/main' in told[0][1] and head[:8] in told[0][1]
    assert 'NO rebase' in told[0][1] and 'feat' in told[0][1]
    assert 'not marked ready; sent the worker a merge-main relay' in line and 'swarm-tick' not in line
    _, line, _ = conflict_run(wt, tell=lambda n, text: told.append((n, text)) or True, force=True)
    assert len(told) == 1 and 'already has a merge-main relay' in line


@pytest.mark.parametrize('how', ['no worker', 'tell raises'])
def test_a_main_conflict_no_worker_takes_opens_an_incident(wt, how):
    def tell(n, text):
        if how == 'tell raises':
            raise RuntimeError('tmux gone')
        return False
    head, line, calls = conflict_run(wt, tell=tell)
    assert calls == [] and stophook.INCIDENTS == [f'merge-main:7@{head}']
    assert 'opened an incident' in line and ('tmux gone' in line if how == 'tell raises' else True)
    conflict_run(wt, tell=tell, force=True)  # a retry opens no second ticket
    assert stophook.INCIDENTS == [f'merge-main:7@{head}']


@pytest.mark.parametrize('result', ['failed: gh down', 'capped', 'limited: until 10:00:00 ET (in 60s)', 'raise'])
def test_an_incident_that_did_not_open_is_tried_again_on_the_next_plain_stop(wt, monkeypatch, result):
    """Codex on PR #255: a failed or capped incident (or one that raises) marks nothing, so
    the next ordinary Stop (no force, as the spool runs it) tries the relay and the incident
    again. Once the incident opens, later Stops do nothing for this head."""
    tries = []

    def incident(key, *a, **k):
        tries.append(key)
        if len(tries) > 1:
            return 'url'
        if result == 'raise':
            raise RuntimeError('gh down')
        return result
    monkeypatch.setattr(stophook, 'open_incident', incident)
    told = []
    _, line, _ = conflict_run(wt, tell=lambda n, text: told.append(n) or False)
    assert 'no incident was opened' in line and 'next run tries again' in line
    _, line, _ = conflict_run(wt, tell=lambda n, text: told.append(n) or False)
    assert len(tries) == 2 and told == [7, 7] and 'opened an incident (url)' in line
    assert conflict_run(wt, tell=lambda n, text: told.append(n) or False)[1] is None  # seen now
    assert len(tries) == 2 and told == [7, 7]


def test_a_dry_run_main_conflict_tells_no_one(wt):
    told = []
    _, line, _ = conflict_run(wt, tell=lambda n, text: told.append(n) or True, dry=True)
    assert told == [] and stophook.INCIDENTS == [] and 'would send the worker a merge-main relay' in line


@pytest.mark.parametrize('result', [True, False, None, 'raise'])
def test_every_main_conflict_ends_in_a_relay_or_an_incident(wt, result):
    """The rule of tangentswarm #148: whatever the worker tell does, a refused handoff for a
    main conflict always sends a merge-main relay or opens an incident."""
    told = []

    def tell(n, text):
        told.append(n)
        if result == 'raise':
            raise OSError('no pane')
        return result
    conflict_run(wt, tell=tell)
    assert told == [7]
    assert bool(result is True) != bool(stophook.INCIDENTS)


def test_the_remote_handoff_relays_a_merge_main_for_a_conflicting_head(monkeypatch):
    told = []
    monkeypatch.setattr(stophook, 'tell_worker', lambda n, text: told.append((n, text)) or True)
    g = G('c' * 40, branch='fix-it')
    g['fetch'](7)['mergeable'] = 'CONFLICTING'
    calls = []
    line = stophook.hand_off_remote('fix-it', g=g, sh=calls.append)
    assert calls == [] and told and 'fix-it' in told[0][1] and 'sent the worker a merge-main relay' in line


def test_no_live_handoff_text_names_swarm_tick():
    import inspect
    assert 'swarm-tick relays' not in inspect.getsource(stophook)
    assert 'left to swarm-tick' not in inspect.getsource(stophook)


def test_the_stop_hook_at_the_limit_neither_marks_ready_nor_asks_nor_moves(wt, monkeypatch):
    """tangentswarm #183: at 10 Codex rounds the PR goes to Needs Input, never ready."""
    from tangentswarm import codexrounds as CR
    sent = []
    monkeypatch.setattr(CR, 'route_limit', lambda n, repo, q, branch=None: sent.append(n) or True)
    for k in range(CR.LIMIT):
        CR.log_round(7, f'{k:040x}', 'test')
    head = run(wt, 'rev-parse', 'HEAD')
    g = G(head, findings=True)
    line, calls = handoff(wt, g)
    assert calls == [] and g.moves == [] and sent == [7]
    assert 'No Codex ask and not marked ready' in line and '10 Codex rounds' in line


def test_a_failed_limit_needs_input_is_tried_again_on_the_next_plain_stop(wt, monkeypatch):
    """Codex on PR #193: a refused or raising Needs Input route marks nothing, so the next
    ordinary Stop (no force) tries again; once it goes through, the head is seen."""
    from tangentswarm import codexrounds as CR
    tries = []

    def route(n, repo, q, branch=None):
        tries.append(n)
        if len(tries) == 1:
            raise RuntimeError('gh down')
        return 'refused' if len(tries) == 2 else True
    monkeypatch.setattr(CR, 'route_limit', route)
    for k in range(CR.LIMIT):
        CR.log_round(7, f'{k:040x}', 'test')
    head = run(wt, 'rev-parse', 'HEAD')
    g = G(head, findings=True)
    for want in ('gh down', 'refused'):
        out = {}
        line = stophook.run(wt, g=g, sh=[].append, merges=lambda c, h: True, sleep=lambda s: None, outcome=out)
        assert want in line and 'the next Stop tries again' in line and out == {}
    out = {}
    line = stophook.run(wt, g=g, sh=[].append, merges=lambda c, h: True, sleep=lambda s: None, outcome=out)
    assert 'tries again' not in line and out == {'state': 'question'} and len(tries) == 3
    assert stophook.run(wt, g=g, sh=[].append, merges=lambda c, h: True, sleep=lambda s: None) is None
    assert len(tries) == 3 and g.moves == []


def test_the_cloud_handoff_at_the_limit_goes_to_needs_input_never_ready(monkeypatch):
    """Codex on PR #193: a cloud worker (no worktree) at the limit: no ready, no ask, the
    GitHub-only route; a failed route marks nothing."""
    from tangentswarm import codexrounds as CR
    for k in range(CR.LIMIT):
        CR.log_round(7, f'{k:040x}', 'test')
    sent = []
    monkeypatch.setattr(CR, 'route_limit', lambda n, repo, q, branch=None: sent.append(branch) or ok[0])
    head = 'c' * 40
    g = G(head, findings=True, branch='cloud-7')
    g['fetch'] = lambda n, refresh=False: dict(G(head, findings=True)['fetch'](n), headRefName='cloud-7')
    ok, calls, out = ['refused'], [], {}
    line = stophook.hand_off_remote('cloud-7', g=g, sh=calls.append, outcome=out)
    assert calls == [] and g.moves == [] and out == {} and 'tries again' in line
    ok[0] = True
    line = stophook.hand_off_remote('cloud-7', g=g, sh=calls.append, outcome=out)
    assert calls == [] and g.moves == [] and out == {'state': 'question'} and sent == ['cloud-7', 'cloud-7']


def test_the_stop_hook_handoff_rides_out_a_graphql_burst_limit(wt):
    """tangentswarm #284: gh pr ready, the "@codex review" comment (REST) and the card move
    each hit a rate limit once; each is tried again after a backoff and the handoff completes."""
    head = run(wt, 'rev-parse', 'HEAD')
    g = G(head)
    limit = 'gh: API rate limit already exceeded for user ID 2150613. (HTTP 403)'
    calls, slept, left = [], [], {'ready': 1, 'POST': 1, 'move': 1}

    def sh(argv):
        calls.append(argv)
        k = 'ready' if argv[:3] == ['gh', 'pr', 'ready'] else 'POST' if argv[:4] == ['gh', 'api', '-X', 'POST'] else None
        if k and left[k]:
            left[k] -= 1
            raise RuntimeError(limit)
        if argv[-1] == '.state + " " + .head.sha':
            return f'open {head}'
        return 'true' if argv[-1] == '.draft' else ''
    move = g['move']

    def flaky_move(item, col):
        if left['move']:
            left['move'] -= 1
            raise RuntimeError(f"gh project item-edit...: {limit}")
        move(item, col)
    g['move'] = flaky_move
    gql = g['gql']
    g['gql'] = lambda q, **v: ({'node': {'fieldValueByName': {'name': 'In Progress', 'optionId': board.OPTION[board.IN_PROGRESS]}}}
                               if q == board.ITEM_COL_Q else gql(q, **v))
    line = stophook.run(wt, g=g, sh=sh, merges=lambda cwd, h: True, sleep=slept.append)
    ready, ask = ['gh', 'pr', 'ready', '7', '-R', stophook.REPO], ghretry.comment_argv(stophook.REPO, 7, '@codex review')
    assert calls.count(ready) == 2 and calls.count(ask) == 2 and g.moves == [('ITEM7', 'Auto Review')]
    assert len(slept) == 3 and 'moved the card to Auto Review' in line
    assert tick.State(tick.STATE_DIR / 'state.json').done(f'codex-request:7@{head}')


REPORT_826 = ('Merged main into the branch. New head eb1ccfdc; the conflicts are resolved.\n\n'
              '42/42 Node and 45/45 Vitest pass.\n\n**Possible follow-up**\n'
              'Making the two share one kernel needs a decision, so I did not change it in this merge.')


def asked_gate(head, col=board.IN_PROGRESS):
    g = G(head, col=col)
    g['OPT'] = {'In Progress': 'x', 'Auto Review': 'y'}
    g['project_id'], g['STATUS_FIELD'] = (lambda: 'PROJ'), 'FIELD'
    return g


def test_a_status_report_with_a_follow_up_is_handed_off_not_parked(wt, tmp_path, monkeypatch):
    """tangentswarm #449, platform #826: the Stop hook took a merge report whose only open point
    was a "Possible follow-up" that "needs a decision" as a question, moved the card to Needs
    Input and posted it. Now the head is handed off, nothing is posted as a question, and the
    owner bot gets one exception for the text."""
    from tangentswarm import agent_report
    told = []
    monkeypatch.setattr(agent_report, 'owner_alert', lambda text, key, pr=None: told.append((text, key, pr)) or True)
    head = run(wt, 'rev-parse', 'HEAD')
    g, calls = asked_gate(head), []
    t = transcript(tmp_path, REPORT_826)
    line = stophook.run(wt, g=g, sh=calls.append, merges=lambda c, h: True, sleep=lambda s: None, transcript=str(t))
    assert 'moved the card to Auto Review' in line and g.moves == [('ITEM7', 'Auto Review')]
    assert not any(stophook.QUESTION_MARK in str(c) or board.OPTION[board.NEEDS_INPUT] in c for c in calls)
    assert len(told) == 1 and told[0][2] == 7 and 'Possible follow-up' in told[0][0]
    assert told[0][1].startswith(f'no-question:{stophook.REPO}#7:')


def test_a_report_after_the_handoff_does_not_pull_the_card_back_from_auto_review(wt, tmp_path, monkeypatch):
    """tangentswarm #449: #826 was handed off at 17:01:48 and its next Stop at 17:02:06 moved
    the card from Auto Review to Needs Input. After a handoff of this head, only a text that
    ends in "?" pulls the card back."""
    from tangentswarm import agent_report
    monkeypatch.setattr(agent_report, 'owner_alert', lambda *a, **k: True)
    head = run(wt, 'rev-parse', 'HEAD')
    line, calls = handoff(wt, G(head))
    assert 'moved the card to Auto Review' in line
    t = transcript(tmp_path, 'Handed off. Step 2 is partial scope and waits for your decision.')
    g, calls = asked_gate(head, col=board.AUTO_REVIEW), []
    stophook.run(wt, g=g, sh=calls.append, transcript=str(t))
    assert calls == [] and g.moves == []
    t = transcript(tmp_path, 'Handed off. Step 2: port 80 or 8080?')
    line = stophook.run(wt, g=g, sh=calls.append, transcript=str(t))
    assert 'Moved the card to Needs Input' in line and calls[0][-1] == board.OPTION[board.NEEDS_INPUT]


def test_a_finish_summary_whose_only_ask_is_a_follow_up_is_handed_off(wt, tmp_path, monkeypatch):
    """tangentswarm #463, platform #706: the Stop hook took a finish summary as the question (its
    "Not in this PR" list said a follow-up "needs a decision from Michal"), moved the card to
    Needs Input and posted the whole summary, cut mid-word. Now the head is handed off, and the
    owner bot gets one exception for the text, as for #449."""
    from tangentswarm import agent_report
    from test_questioncard import SUMMARY_706
    told = []
    monkeypatch.setattr(agent_report, 'owner_alert', lambda text, key, pr=None: told.append((text, key, pr)) or True)
    head = run(wt, 'rev-parse', 'HEAD')
    g, calls = asked_gate(head), []
    assert stophook.last_question(str(transcript(tmp_path, SUMMARY_706))) is None
    line = stophook.run(wt, g=g, sh=calls.append, merges=lambda c, h: True, sleep=lambda s: None,
                        transcript=str(transcript(tmp_path, SUMMARY_706)))
    assert 'moved the card to Auto Review' in line and g.moves == [('ITEM7', 'Auto Review')]
    assert not any(stophook.QUESTION_MARK in str(c) or board.OPTION[board.NEEDS_INPUT] in c for c in calls)
    assert len(told) == 1 and told[0][2] == 7 and 'follow-up part' in told[0][0]


def test_a_question_in_a_long_summary_posts_only_the_question_part(wt, tmp_path):
    """tangentswarm #463: a real question inside a long summary posts the part that asks (with its
    options), whole lines only."""
    from test_questioncard import LONG_ASK, OPTIONS
    (wt / 'b.txt').write_text('half done\n')
    g = G(run(wt, 'rev-parse', 'HEAD'))
    g['OPT'] = {'In Progress': 'x'}
    g['project_id'], g['STATUS_FIELD'] = (lambda: 'PROJ'), 'FIELD'
    calls = []
    line = stophook.run(wt, g=g, sh=calls.append, transcript=str(transcript(tmp_path, LONG_ASK)))
    move, post = calls
    assert move[-1] == board.OPTION[board.NEEDS_INPUT] and stophook.QUESTION_MARK in post[-1]
    assert '\n'.join('> ' + l for l in OPTIONS.splitlines()) in post[-1]
    assert 'Step 1 is done' not in post[-1] and 'tidy the docs' not in post[-1]
    assert 'I pick B. Port 80 or 8080? Moved the card to Needs Input' in line


# -- tangentswarm #450: an answered Needs Input card is not held ------------------------------

BOT = {'__typename': 'Bot', 'login': 'tangentcode-minbot'}


def _asked(answer=None, who=BOT, on='pr'):
    """The ANSWERED_Q read of PR 7: the question on issue 70 at t2, maybe an answer at t3."""
    from tangentswarm.stophook import QUESTION_MARK
    q = {'author': {'login': 'tangentstorm'}, 'body': f'{QUESTION_MARK}\nA or B?', 'createdAt': '2026-12-08T20:00:00Z'}
    a = [{'author': who, 'body': answer, 'createdAt': '2026-12-08T20:30:00Z'}] if answer else []
    pr = {'body': 'Closes #70', 'comments': {'nodes': a if on == 'pr' else []},
          'closingIssuesReferences': {'nodes': [{'number': 70, 'comments': {'nodes': [q] + (a if on == 'issue' else [])}}]}}
    return {'repository': {'pullRequest': pr}}


def needs_input_g(head, read, live=board.NEEDS_INPUT, fail_move=False):
    """G with the card in Needs Input; read: the ANSWERED_Q answer; live: the column the item
    itself gives right before the move (another mover may have moved it since the snapshot)."""
    g = G(head, col=board.NEEDS_INPUT)
    snap = g['gql']
    def gql(q, **v):
        if 'pullRequest(number:$n){body' in q:
            return read() if callable(read) else read
        if 'node(id:$id)' in q:
            return {'node': {'fieldValueByName': {'name': live, 'optionId': board.OPTION.get(live)}}}
        return snap(q, **v)
    g['gql'] = gql
    if fail_move:
        def boom(item, col):
            raise RuntimeError('the move failed')
        g['move'] = boom
    return g


@pytest.mark.parametrize('who, on', [(BOT, 'pr'), (BOT, 'issue'), ({'login': 'tangentstorm'}, 'pr')])
def test_an_answered_needs_input_card_goes_to_in_progress_and_is_handed_off(wt, who, on):
    """platform #735 (17:38:57): minbot answered on the PR, the worker was resumed and reported
    done, and the hook parked it as held. Now the card moves to In Progress and on to Auto
    Review. The answer is claimed first, so the webhook does not relay it to the worker again."""
    from tangentswarm import webhook
    head = run(wt, 'rev-parse', 'HEAD')
    g, calls, outcome = needs_input_g(head, _asked('Answer from minbot: A.', who, on)), [], {}
    line = stophook.run(wt, g=g, sh=calls.append, merges=lambda cwd, head: True, sleep=lambda s: None,
                        force=True, outcome=outcome)
    assert outcome == {'state': 'handed'} and '(held)' not in line
    assert g.moves == [('ITEM7', board.IN_PROGRESS), ('ITEM7', board.AUTO_REVIEW)]
    assert not webhook.claim_answer(stophook.REPO, 7)  # claimed: the move's relay says "relayed already"


@pytest.mark.parametrize('read', [
    _asked(None),                                       # asked, no answer yet
    _asked('#713 is merged to main.'),                  # a minbot note, not an answer
    _asked('Answer: A.', {'__typename': 'User', 'login': 'tangentcode-minbot'}),  # a look-alike
    _asked('Answer: A.', {'__typename': 'Bot', 'login': 'methbot'}),  # not the platform owner bot
    {'repository': {'pullRequest': {'body': '', 'comments': {'nodes': []},
                                    'closingIssuesReferences': {'nodes': []}}}},  # no question at all
])
def test_an_unanswered_needs_input_card_stays_held(wt, read):
    head = run(wt, 'rev-parse', 'HEAD')
    g, calls, outcome = needs_input_g(head, read), [], {}
    line = stophook.run(wt, g=g, sh=calls.append, merges=lambda cwd, head: True, sleep=lambda s: None,
                        force=True, outcome=outcome)
    assert f'the card is in {board.NEEDS_INPUT} (held): no handoff' in line
    assert outcome == {'state': 'held'} and calls == [] and g.moves == []


def test_a_card_that_left_needs_input_before_the_move_is_not_moved_back(wt):
    """Class 1: the snapshot says Needs Input, but a person moved the card to Blocked since.
    The item is read again right before the move: no move, and the new column decides."""
    head = run(wt, 'rev-parse', 'HEAD')
    g, calls, outcome = needs_input_g(head, _asked('Answer: A.'), live=board.BLOCKED), [], {}
    line = stophook.run(wt, g=g, sh=calls.append, merges=lambda cwd, head: True, sleep=lambda s: None,
                        force=True, outcome=outcome)
    assert f'the card is in {board.BLOCKED} (held)' in line and g.moves == [] and calls == []


@pytest.mark.parametrize('fail', ['read', 'move'])
def test_a_failed_answer_read_or_move_leaves_the_card_held_for_the_next_stop(wt, fail):
    """Class 3: no handoff is recorded when the read or the move failed; the head is not
    marked seen, so the next Stop tries again and hands it off."""
    head = run(wt, 'rev-parse', 'HEAD')
    def broken():
        raise RuntimeError('GraphQL timeout')
    g = needs_input_g(head, broken if fail == 'read' else _asked('Answer: A.'), fail_move=fail == 'move')
    calls, outcome = [], {}
    line = stophook.run(wt, g=g, sh=calls.append, merges=lambda cwd, head: True, sleep=lambda s: None,
                        outcome=outcome)
    assert '(held): no handoff' in line and outcome == {'state': 'held'} and calls == []
    g = needs_input_g(head, _asked('Answer: A.'))
    outcome = {}
    stophook.run(wt, g=g, sh=calls.append, merges=lambda cwd, head: True, sleep=lambda s: None, outcome=outcome)
    assert outcome == {'state': 'handed'} and g.moves[-1] == ('ITEM7', board.AUTO_REVIEW)


def test_a_dry_run_moves_nothing_and_claims_nothing(wt):
    from tangentswarm import webhook
    head = run(wt, 'rev-parse', 'HEAD')
    g, calls = needs_input_g(head, _asked('Answer: A.')), []
    line = stophook.run(wt, g=g, sh=calls.append, dry=True, merges=lambda cwd, head: True, sleep=lambda s: None)
    assert g.moves == [] and calls == [] and '(held)' not in (line or '')
    assert webhook.claim_answer(stophook.REPO, 7)  # not claimed by the dry run


@pytest.mark.parametrize('held_before', [False, True])
def test_a_failed_move_gives_back_only_its_own_claim(wt, held_before):
    """Codex on PR #455 (class 3): the move failed, so the worker is parked held. The claim this
    Stop took is given back, so a later answer relay revives the worker. A claim that a relay
    took before (the worker got the answer that way) is not removed."""
    from tangentswarm import webhook
    if held_before:
        assert webhook.claim_answer(stophook.REPO, 7)
    head = run(wt, 'rev-parse', 'HEAD')
    g, calls, outcome = needs_input_g(head, _asked('Answer: A.'), fail_move=True), [], {}
    stophook.run(wt, g=g, sh=calls.append, merges=lambda cwd, head: True, sleep=lambda s: None, outcome=outcome)
    assert outcome == {'state': 'held'}
    assert webhook.claim_answer(stophook.REPO, 7) is (not held_before)


SLOT_1144 = ('The shot run still waits for the one shared test slot; other workers hold it. '
             'I wait for the run to finish before I go on.')


@pytest.mark.parametrize('text', [
    SLOT_1144,
    'The build runs in the background. I check its result before I continue.',
    'Tests are green. I rebase on main before I go on.',
])
def test_a_status_note_with_before_i_go_on_is_not_a_question(wt, tmp_path, text):
    """tangentswarm #698, platform #1144: a worker that waits on its own test run is not asking
    Michal, so the Stop hook posts nothing and does not move the card to Needs Input."""
    t = transcript(tmp_path, text)
    assert stophook.last_question(str(t)) is None and not stophook.looks_like_asking(text)
    g = G(run(wt, 'rev-parse', 'HEAD'))
    g['OPT'] = {'In Progress': 'x', 'Auto Review': 'y'}
    g['project_id'], g['STATUS_FIELD'] = (lambda: 'PROJ'), 'FIELD'
    calls = []
    line = stophook.needs_input(wt, 'feat', str(t), g=g, sh=calls.append, merges=lambda c, h: True)
    assert line is None and calls == []


REPORT_1072 = ('Pushed 1b0b325ae. The screenshots are still missing: the shot run waits for test-slot. '
               'The stale swarm summary at the top of the PR body still says "question for Michal".')


@pytest.mark.parametrize('text', [
    REPORT_1072,
    "Pushed. The old PR body still says 'Question for Michal: keep the flag', which is stale.",
    'Pushed. The summary still quotes "**Question for Michal:** keep the flag", which is stale.',
    'Pushed. There is no question for Michal in this PR; the earlier one was answered.',
    'Done. I removed the question for Michal from the PR body.',
    'Pushed. The PR body still has a stale heading:\n\n## Question for Michal\n\nI fix it in the next push.',
])
def test_a_mention_of_question_for_michal_is_not_a_question(wt, tmp_path, text):
    """tangentswarm #808, platform #1072: a status report that mentions or quotes "question for
    Michal" does not ask, so the Stop hook posts nothing and does not move the card."""
    assert not stophook.WAITING_RE.search(text)
    t = transcript(tmp_path, text)
    assert stophook.last_question(str(t)) is None and not stophook.looks_like_asking(text)
    g = G(run(wt, 'rev-parse', 'HEAD'))
    g['OPT'] = {'In Progress': 'x', 'Auto Review': 'y'}
    g['project_id'], g['STATUS_FIELD'] = (lambda: 'PROJ'), 'FIELD'
    calls = []
    line = stophook.needs_input(wt, 'feat', str(t), g=g, sh=calls.append, merges=lambda c, h: True)
    assert line is None and calls == []


@pytest.mark.parametrize('text', [
    'Step 2 changes the API. Please confirm the new route name before I go on.',
    'Two ways to store the token. Let me know which one you want before I continue.',
    'I need your go-ahead to drop the old table before I go on.',
    'This is a question for Michal: keep the old flag.',
    'Step 2 needs your decision.',
    'Pushed abc123.\n\n**Question for Michal:** keep the old flag.',
    'Pushed abc123.\n\n**Questions for Michal**: keep the old flag.',
    'Pushed abc123.\n\n## Question for Michal:\n\nI keep the old flag unless you say no.',
])
def test_a_real_ask_still_goes_to_needs_input(wt, tmp_path, text):
    """tangentswarm #698: the tighter WAITING_RE still catches a worker that asks Michal."""
    t = transcript(tmp_path, text)
    assert stophook.last_question(str(t)) == text and stophook.looks_like_asking(text)
    g = G(run(wt, 'rev-parse', 'HEAD'))
    g['OPT'] = {'In Progress': 'x', 'Auto Review': 'y'}
    g['project_id'], g['STATUS_FIELD'] = (lambda: 'PROJ'), 'FIELD'
    calls = []
    line = stophook.needs_input(wt, 'feat', str(t), g=g, sh=calls.append, merges=lambda c, h: True)
    assert 'Moved the card to Needs Input' in line
    assert any(board.OPTION[board.NEEDS_INPUT] in c for c in calls)
    assert any(stophook.QUESTION_MARK in str(c) for c in calls)
