"""swarm-worker-mcp (tangentswarm #29): a worker Claude's own MCP server. Its tools only see
the caller's worktree and PR; there is no tmux, pane or shell tool."""
import anyio
import pytest

from tangentswarm import ghretry
from tangentswarm import board, worker_mcp as W

from test_stophook import G, run

# tangentswarm #538: the worker trees here are bare paths and scratch repos (conftest)
pytestmark = pytest.mark.usefixtures('swarm_made_trees')


def test_only_the_four_worker_tools_are_exposed():
    names = [t.name for t in anyio.run(W.build_server().list_tools)]
    assert names == ['worker_status', 'handoff', 'request_review', 'needs_input']


def test_outside_a_worker_worktree_every_tool_refuses_with_the_reason(tmp_path, monkeypatch):
    monkeypatch.setenv('SWARM_WORKER_CWD', str(tmp_path))
    for op in ('status', 'handoff', 'request_review', 'needs_input'):
        r = W.via_daemon(op)
        assert r['ok'] is False and 'not a worker worktree' in r['error']


def test_status_reports_the_pr_card_codex_and_ci(wt):  # noqa: F811
    head = run(wt, 'rev-parse', 'HEAD')
    s = W.status(wt, g=G(head), checks_of=lambda n: [('Linux mna tests', 'fail'), ('lint', 'pass'),
                                                     ('build', 'pending')])
    assert s['branch'] == 'feat' and s['pushed'] and s['pr'] == 7 and s['card'] == board.IN_PROGRESS
    assert s['draft'] is True and s['codex'] == 'pending'
    assert s['ci'] == {'failed': ['Linux mna tests'], 'pending': ['build'], 'passed': 1}


def test_request_review_posts_once_per_head(wt, monkeypatch):  # noqa: F811
    head = run(wt, 'rev-parse', 'HEAD')
    monkeypatch.setitem(W._G, 'g', G(head))
    posted = []
    assert W.do_request_review(wt, sh=posted.append)['posted'] is True
    assert posted == [ghretry.comment_argv(W.REPO, 7, '@codex review')]
    again = W.do_request_review(wt, sh=posted.append)
    assert again['posted'] is False and 'still pending' in again['why'] and len(posted) == 1


def test_handoff_refuses_an_unpushed_head(wt, monkeypatch):  # noqa: F811
    (wt / 'x.txt').write_text('x\n')
    run(wt, 'add', '.')
    run(wt, 'commit', '-qm', 'x')
    monkeypatch.setitem(W._G, 'g', G(run(wt, 'rev-parse', 'HEAD')))
    r = W.do_handoff(wt)
    assert r['done'] is False and 'is not pushed' in r['why']


def test_the_spool_handoff_passes_the_transcript_to_the_stop_hook(wt, monkeypatch):  # noqa: F811
    """Codex on PR #52: the pane watcher's recovered handoff runs the hook's question check."""
    from tangentswarm import spool, stophook
    seen = []
    monkeypatch.setitem(W._G, 'g', G(run(wt, 'rev-parse', 'HEAD')))
    monkeypatch.setattr(stophook, 'run', lambda cwd, **k: seen.append(k.get('transcript'))
                        or k['outcome'].update(state='handed') or 'ran')
    assert spool.execute({'op': 'handoff', 'cwd': str(wt), 'transcript': '/t/s.jsonl'})['done'] is True
    assert spool.execute({'op': 'handoff', 'cwd': str(wt)})['done'] is True  # the worker's own tool
    assert seen == ['/t/s.jsonl', None]


# -- Project 6 worktrees (tangentswarm #19): done and needs_input wake MethBot ---------------

@pytest.fixture
def p6(wt):  # noqa: F811
    """A Project 6 worker worktree ~/ver/tangentswarm.feat (the platform.feat clone renamed)."""
    w = wt.parent / 'tangentswarm.feat'
    wt.rename(w)
    return w


def gh_prs(head, n=71, branch='feat'):
    calls = []

    def sh(argv):
        calls.append(argv)
        import json
        return json.dumps([{'number': n, 'headRefOid': head, 'headRefName': branch}])
    sh.calls = calls
    return sh


def test_project6_repo_is_known_by_the_worktree_name(wt):  # noqa: F811
    parent = wt.parent
    assert W.project6_repo(parent / 'tangentswarm.fix-x') == 'tangentcode/tangentswarm'
    assert W.project6_repo(parent / 'methodology.doc') == 'tangentcode/methodology'
    assert W.project6_repo(wt) is None
    assert W.project6_repo(parent / 'tangentswarm') is None  # the main checkout
    assert W.project6_repo(parent / 'tangentswarm.') is None
    assert W.project6_repo(parent / 'elsewhere' / 'tangentswarm.x') is None


def test_project6_done_runs_the_server_merge_for_the_pushed_head(p6):
    """tangentswarm #89: done no longer wakes MethBot; the swarm verifies and merges."""
    head = run(p6, 'rev-parse', 'HEAD')
    sh, ran = gh_prs(head), []
    merge = lambda *a, **k: ran.append((a, k)) or {'merged': True, 'notes': ['card -> Done']}  # noqa: E731
    r = W.p6_done(p6, 'tangentcode/tangentswarm', sh=sh, merge=merge)
    assert r['done'] is True and r['pr'] == 71 and r['head'] == head
    assert r['log'] == f'tangentcode/tangentswarm#71 merged at {head[:8]}; card -> Done'
    assert ran == [(('tangentcode/tangentswarm', 71, head, 'done'), {'wt': p6})]
    assert sh.calls[0][:5] == ['gh', 'pr', 'list', '-R', 'tangentcode/tangentswarm']


def test_project6_done_that_fails_a_check_says_why(p6):
    head = run(p6, 'rev-parse', 'HEAD')
    merge = lambda *a, **k: {'merged': False, 'why': 'the PR is a draft', 'methbot': True}  # noqa: E731
    r = W.p6_done(p6, 'tangentcode/tangentswarm', sh=gh_prs(head), merge=merge)
    assert r['done'] is False and r['pr'] == 71
    assert r['why'] == f'tangentcode/tangentswarm#71 not merged at {head[:8]}: the PR is a draft; the owner bot has the exception'


def test_project6_done_that_only_waits_for_review_says_end_your_turn(p6):
    """tangentswarm #270: a draft with no Codex result is made ready and the worker parked."""
    head = run(p6, 'rev-parse', 'HEAD')
    merge = lambda *a, **k: {'merged': False, 'ready': True, 'why': 'it waits for review'}  # noqa: E731
    r = W.p6_done(p6, 'tangentcode/tangentswarm', sh=gh_prs(head), merge=merge)
    assert r['done'] is False and r['ready'] is True and 'it waits for review' in r['log']
    assert 'End your turn' in r['next'] and 'why' not in r


def test_project6_done_through_the_spool_never_posts_done_to_methbot(p6, monkeypatch):
    from tangentswarm import alerts, p6merge, spool, stophook
    head = run(p6, 'rev-parse', 'HEAD')
    monkeypatch.setattr(W, 'p6_pr', lambda repo, branch, sh=None: (71, head))
    posts, ran = [], []
    monkeypatch.setattr(alerts, 'methbot_post', posts.append)
    monkeypatch.setattr(p6merge, 'run', lambda *a, **k: ran.append(a) or {'merged': True, 'notes': []})
    monkeypatch.setattr(stophook, 'run', lambda *a, **k: pytest.fail('no platform Stop-hook handoff'))
    assert spool.execute({'op': 'handoff', 'cwd': str(p6)})['done'] is True
    assert ran == [('tangentcode/tangentswarm', 71, head, 'done')] and posts == []


def test_project6_done_refuses_an_unpushed_or_unseen_head(p6):
    head = run(p6, 'rev-parse', 'HEAD')
    ran = []
    merge = lambda *a, **k: ran.append(a) or {'merged': True}  # noqa: E731
    r = W.p6_done(p6, 'tangentcode/tangentswarm', sh=gh_prs('c' * 40), merge=merge)
    assert r['done'] is False and 'does not show head' in r['why']
    r = W.p6_done(p6, 'tangentcode/tangentswarm', sh=lambda argv: '[]', merge=merge)
    assert r['done'] is False and 'no open tangentcode/tangentswarm PR' in r['why']
    (p6 / 'x.txt').write_text('x\n')
    run(p6, 'add', '.')
    run(p6, 'commit', '-qm', 'x')
    r = W.p6_done(p6, 'tangentcode/tangentswarm', sh=gh_prs(head), merge=merge)
    assert r['done'] is False and 'is not pushed' in r['why']
    assert ran == []


def test_project6_needs_input_wakes_methbot_with_the_question(p6, monkeypatch):
    from tangentswarm import agent_report, alerts, spool
    head = run(p6, 'rev-parse', 'HEAD')
    monkeypatch.setattr(W, 'p6_pr', lambda repo, branch, sh=None: (71, head))
    monkeypatch.setattr(agent_report, 'accept', lambda *a, **k: pytest.fail('no platform report'))
    logged = []  # tangentswarm #832: the comment on the PR (its own tests are below)
    monkeypatch.setattr(W, 'p6_log_question', lambda repo, n, q, sh=None: logged.append((repo, n, q)))
    posts = []
    monkeypatch.setattr(alerts, 'methbot_post', posts.append)
    r = spool.execute({'op': 'needs_input', 'cwd': str(p6), 'pr': 71, 'question': 'Which flag?'})
    assert r['posted'] is True and r['pr'] == 71
    assert len(posts) == 1 and posts[0]['kind'] == 'needs-input' and posts[0]['question'] == 'Which flag?'
    assert posts[0]['repo'] == 'tangentcode/tangentswarm' and 'head' not in posts[0]
    wrong = spool.execute({'op': 'needs_input', 'cwd': str(p6), 'pr': 70, 'question': 'Which flag?'})
    assert wrong['posted'] is False and 'not your PR' in wrong['why'] and len(posts) == 1
    assert logged == [('tangentcode/tangentswarm', 71, 'Which flag?')]


def test_a_platform_needs_input_or_done_never_posts_to_methbot(wt, monkeypatch):  # noqa: F811
    from tangentswarm import alerts, stophook
    posts = []
    monkeypatch.setattr(alerts, 'methbot_post', posts.append)
    monkeypatch.setitem(W._G, 'g', G(run(wt, 'rev-parse', 'HEAD')))
    monkeypatch.setattr(stophook, 'run', lambda *a, **k: k['outcome'].update(state='handed') or 'ran')
    assert W.do_handoff(wt)['done'] is True
    W.do_needs_input(wt, 7, 'q?', accept=lambda *a, **k: {'ok': True}, window_of=lambda n: 'w')
    assert posts == []


def test_platform_only_tools_refuse_a_project6_worktree(p6):
    from mcp.server.mcpserver.exceptions import ToolError
    for fn in (W.status, W.do_request_review):
        with pytest.raises(ToolError, match='platform worktrees only'):
            fn(p6)


def test_the_worker_mcp_accepts_a_project6_worktree(p6, monkeypatch):
    monkeypatch.setenv('SWARM_WORKER_CWD', str(p6))
    assert W.worktree() == p6


def test_handoff_from_a_methodology_worktree_passes_through_via_daemon(wt, monkeypatch):  # noqa: F811
    """tangentswarm #77: a ~/ver/methodology.<slug> worker gets a done handoff from the MCP
    tool (via_daemon), not 'not a worker worktree'."""
    from tangentswarm import alerts, p6merge, spool
    m = wt.parent / 'methodology.docs-x'
    wt.rename(m)
    head = run(m, 'rev-parse', 'HEAD')
    monkeypatch.setenv('SWARM_WORKER_CWD', str(m))
    monkeypatch.setattr(spool, 'submit', lambda op, cwd, wait=0, **extra:
                        spool.execute(dict(extra, op=op, cwd=str(cwd))))
    # gh pr list --head answers only for the PR's real branch (the folder here is docs-x)
    monkeypatch.setattr(W, 'p6_pr', lambda repo, branch, sh=None: (96, head) if branch == 'feat' else None)
    posts, ran = [], []
    monkeypatch.setattr(alerts, 'methbot_post', posts.append)
    monkeypatch.setattr(p6merge, 'run', lambda *a, **k: ran.append(a) or {'merged': True, 'notes': []})
    r = W.via_daemon('handoff')
    assert r['ok'] is True and r['done'] is True, r
    assert r['repo'] == 'tangentcode/methodology' and r['pr'] == 96 and r['head'] == head
    assert ran == [('tangentcode/methodology', 96, head, 'done')]  # tangentswarm #89: the server merge
    assert posts == []


def test_request_review_is_not_retried_after_the_card_moved(wt, monkeypatch):  # noqa: F811
    """Codex on PR #329: the worker's ask is rate-limited and the card moves to Needs Input
    during the backoff: no second post, nothing recorded."""
    from tangentswarm import codexrounds as CR, tick
    head = run(wt, 'rev-parse', 'HEAD')
    g = G(head)
    gql, col = g['gql'], [board.IN_PROGRESS]
    g['gql'] = lambda q, **v: ({'node': {'fieldValueByName': {'name': col[0], 'optionId': board.OPTION[col[0]]}}}
                               if q == board.ITEM_COL_Q else gql(q, **v))
    monkeypatch.setitem(W._G, 'g', g)
    left, posted = [1], []

    def sh(argv):
        posted.append(argv)
        if argv[:4] == ['gh', 'api', '-X', 'POST'] and left[0]:
            left[0] -= 1
            raise RuntimeError('gh: API rate limit already exceeded for user ID 2150613. (HTTP 403)')
        return f'open {head}' if argv[-1] == '.state + " " + .head.sha' else ''
    with pytest.raises(ghretry.Stale):
        W.do_request_review(wt, sh=sh, sleep=lambda s: col.__setitem__(0, board.NEEDS_INPUT))
    assert posted.count(ghretry.comment_argv(W.REPO, 7, '@codex review')) == 1
    assert not tick.State(tick.STATE_DIR / 'state.json').done(CR.once_key(7, head))


STATUS = 'Merged main as 12bc8fb6, staged it onto work as 348b0f19. 114 tests pass.'


def test_a_platform_needs_input_with_no_question_is_refused_and_swarmbot_told(wt, monkeypatch):  # noqa: F811
    """tangentswarm #442 (platform #811): a status report sent through needs_input is refused:
    no report, no post, no card move, and swarmbot gets it once per PR and text."""
    monkeypatch.setitem(W._G, 'g', G(run(wt, 'rev-parse', 'HEAD')))
    told = []
    owner = lambda text, key, pr=None: told.append((text, key, pr)) or len(told) == 1
    refuse = lambda *a, **k: pytest.fail('no report, post or card move for text with no question')
    for _ in range(2):  # a duplicate call refuses again and never parks
        r = W.do_needs_input(wt, 7, STATUS, accept=refuse, window_of=lambda n: 'w', ask_anyway=refuse, owner=owner)
        assert r['posted'] is False and r['ok'] is False and 'asks nothing' in r['error'] and 'handoff' in r['next']
    assert told[0][1] == told[1][1] and told[0][1].startswith(f'no-question:{W.REPO}#7:') and told[0][2] == 7
    assert '348b0f19' in told[0][0]
    asked = []
    W.do_needs_input(wt, 7, 'Port 80 or 8080?', accept=lambda *a, **k: asked.append(k) or {'ok': True},
                     window_of=lambda n: 'w', owner=owner)
    assert len(asked) == 1 and len(told) == 2  # a real question still goes through


def test_a_project6_needs_input_with_no_question_is_an_exception_not_a_park(p6, monkeypatch):
    """tangentswarm #442 (#819): a handoff note through needs_input goes to MethBot as an
    exception for the PR's head, never as a needs-input."""
    head = run(p6, 'rev-parse', 'HEAD')
    monkeypatch.setattr(W, 'p6_pr', lambda repo, branch, sh=None: (71, head))
    sent = []
    tell = lambda kind, repo, pr, **k: sent.append(dict(k, kind=kind, repo=repo, pr=pr)) or True
    r = W.p6_needs_input(p6, 'tangentcode/tangentswarm', 71, 'Done. Handed off; Codex is clean.', tell=tell)
    assert r['posted'] is False and 'asks nothing' in r['error'] and r['owner_told'] is True
    assert [s['kind'] for s in sent] == ['exception'] and sent[0]['head'] == head and sent[0]['pr'] == 71
    assert sent[0]['key'].startswith('no-question:') and 'Handed off' in sent[0]['reason']
    W.p6_needs_input(p6, 'tangentcode/tangentswarm', 71, 'Which flag?', tell=tell, log=lambda *a: None)
    assert [s['kind'] for s in sent] == ['exception', 'needs-input']
    wrong = W.p6_needs_input(p6, 'tangentcode/tangentswarm', 70, 'Done.', tell=tell)
    assert 'not your PR' in wrong['why'] and len(sent) == 2  # the PR check still comes first


# -- tangentswarm #832: a Project 6 question is also a comment on the PR -----------------------

def test_a_project6_question_is_logged_on_the_pr_once_and_methbot_is_told(p6, monkeypatch):
    from tangentswarm import ghretry
    from tangentswarm.stophook import QUESTION_MARK
    head = run(p6, 'rev-parse', 'HEAD')
    sent, posts, fail = [], [], [True]
    tell = lambda kind, repo, pr, **k: sent.append((kind, repo, pr, k['question'])) or True
    monkeypatch.setattr(W, 'p6_pr', lambda repo, branch, sh=None: (71, head))

    def sh(argv):
        if fail[0]:
            raise RuntimeError('HTTP 500')
        posts.append(argv)
        return 'url'
    ask = lambda q='Which flag?', repo='tangentcode/tangentswarm': W.p6_needs_input(p6, repo, 71, q, sh=sh, tell=tell)
    r = ask()  # a failed comment never stops the wake, and it is told
    assert r['posted'] is True and 'HTTP 500' in r['comment_failed'] and len(sent) == 1
    fail[0] = False
    for _ in range(2):  # the failed post is tried again; the second call posts nothing
        assert 'comment_failed' not in ask()
    assert len(posts) == 1 and posts[0][4] == 'repos/tangentcode/tangentswarm/issues/71/comments'
    body = ghretry.comment_body(posts[0])
    assert QUESTION_MARK in body and '**The question:**\n\n> Which flag?' in body
    ask('Which port?')
    ask(repo='tangentcode/methodology')  # the same number and question on another repo
    assert len(posts) == 3 and 'methodology' in posts[2][4]


def test_a_project6_status_report_is_not_logged_as_a_question(p6, monkeypatch):
    monkeypatch.setattr(W, 'p6_pr', lambda repo, branch, sh=None: (71, run(p6, 'rev-parse', 'HEAD')))
    r = W.p6_needs_input(p6, 'tangentcode/tangentswarm', 71, 'Done. Handed off.', tell=lambda *a, **k: True,
                         log=lambda *a: pytest.fail('no comment for text with no question'))
    assert r['posted'] is False
