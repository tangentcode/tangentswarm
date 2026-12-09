"""needs_input (tangentswarm #40 item 4) on top of agent_report (#53): the worker tool queues
a needs-input report, and a new Needs Input card pings Michal once."""
import pytest  # noqa: F401

from tangentswarm import alerts, board, launcher, needsinput as NI, spool, stophook, webhook, worker_mcp as W

from test_stophook import G, run


def test_a_new_needs_input_card_pings_michal_but_not_twice():
    st, pings = alerts.state(), []
    ping = lambda text, key, pr=None, st=None: pings.append(text)  # noqa: E731
    assert NI.new_cards(st, [3], ping) == []          # the first look only records
    assert NI.new_cards(st, [3, 9], ping, titles={9: 'Logo'}) == [9]
    assert NI.new_cards(st, [3, 9], ping) == [] and len(pings) == 1 and 'Logo' in pings[0]
    assert NI.new_cards(st, [3], ping, elsewhere=[9]) == [] and NI.new_cards(st, [3, 9], ping) == [9]  # it left and came back


def _pinger():
    pings = []
    return pings, (lambda text, key, pr=None, st=None: pings.append(pr))


def test_a_cache_gap_is_not_a_new_entry_into_needs_input():
    """tangentswarm #362: board-sync's cache dropped eight Needs Input cards and added them
    back, and each card was pinged again. Only a card seen closed or elsewhere has left."""
    st, (pings, ping) = alerts.state(), _pinger()
    cards = [759, 761, 819, 823]
    assert NI.new_cards(st, [], ping) == []
    assert NI.new_cards(st, cards, ping) == cards
    assert NI.new_cards(st, [], ping) == []             # the cache dropped them all
    assert NI.new_cards(st, [761], ping) == []          # some came back
    assert NI.new_cards(st, cards, ping) == []          # and the rest: still no new entry
    assert NI.new_cards(alerts.state(), cards, ping) == []  # a restarted daemon agrees
    assert pings == cards
    assert NI.new_cards(st, [759], ping, elsewhere=[761, 819]) == []  # two really left
    assert NI.new_cards(st, cards, ping) == [761, 819]


def test_the_old_seen_list_carries_over_without_pings():
    st, (pings, ping) = alerts.state(), _pinger()
    st.data['needs_input_seen'] = [3, 5]
    st.save()
    assert NI.new_cards(alerts.state(), [3, 5, 9], ping) == [9] and pings == [9]


def test_a_card_long_gone_from_needs_input_is_forgotten():
    st, (pings, ping) = alerts.state(), _pinger()
    t = [1000.0]
    clock = lambda: t[0]  # noqa: E731
    NI.new_cards(st, [], ping, now=clock)
    assert NI.new_cards(st, [3, 4], ping, now=clock) == [3, 4]
    t[0] += NI.PRUNE_AFTER - 1
    assert NI.new_cards(st, [4], ping, now=clock) == []
    t[0] += 2                                          # 3 is now absent past PRUNE_AFTER, 4 is not
    assert NI.new_cards(st, [3, 4], ping, now=clock) == [3]


def test_a_failed_ping_is_not_recorded_as_seen():
    st, pings = alerts.state(), []

    def ping(text, key, pr=None, st=None):
        if pr == 9:
            raise RuntimeError('wake failed')
        pings.append(pr)
    NI.new_cards(st, [], ping)
    with pytest.raises(RuntimeError):
        NI.new_cards(st, [3, 9], ping)
    assert pings == [3]
    _, ok = _pinger()
    assert NI.new_cards(alerts.state(), [3, 9], ok) == [9]  # 3 was kept, 9 is tried again


def test_a_stale_writer_does_not_bring_back_pings():
    """Two processes (the daemon and swarm-watch --once) with their own loaded state: the
    second reads the seen set again under the lock, and a save of a stale watch state does
    not roll the seen set back."""
    a, b = alerts.state(), alerts.state()
    pings, ping = _pinger()
    NI.new_cards(a, [], ping)
    stale = alerts.state()                             # loaded before the pings
    assert NI.new_cards(a, [3, 9], ping) == [3, 9]
    assert NI.new_cards(b, [3, 9], ping) == []
    stale.mark('something-else')                       # its full rewrite of the watch state
    assert NI.new_cards(alerts.state(), [3, 9], ping) == [] and pings == [3, 9]


def _item(n, col, repo=NI.REPO, state='OPEN', kind='Issue'):
    return {'fieldValueByName': {'name': col},
            'content': {'__typename': kind, 'number': n, 'title': f't{n}', 'state': state,
                        'repository': {'nameWithOwner': repo}}}


def _watchdog(ping):
    from tangentswarm import watchdog as WD
    w = WD.Watchdog(g={'gql': lambda *a, **k: {}}, panes=type('P', (), {'latest': {}})(), out=lambda line: None,
                    alert=ping)
    w.st.data.pop('needs_input_seen', None)
    return w


def test_the_watchdog_counts_only_platform_cards_elsewhere_as_left():
    pings, ping = _pinger()
    w = _watchdog(ping)
    NI.new_cards(w.st, [], ping)
    snap = {'prs': [], 'issues': [_item(9, board.NEEDS_INPUT), _item(5, board.NEEDS_INPUT)]}
    assert w.needs_input_pass(snap)[:2] == ['woke swarmbot: #5 is new in Needs Input',
                                            'woke swarmbot: #9 is new in Needs Input']
    snap = {'prs': [], 'issues': [_item(9, board.IN_PROGRESS, repo='tangentcode/tangentswarm'),
                                  _item(5, board.IN_PROGRESS)]}
    w.needs_input_pass(snap)
    snap = {'prs': [], 'issues': [_item(9, board.NEEDS_INPUT), _item(5, board.NEEDS_INPUT)]}
    assert w.needs_input_pass(snap)[:1] == ['woke swarmbot: #5 is new in Needs Input']  # 5 left and came back
    assert pings == [5, 9, 5]


def _close_event(n, closed_at, kind='issue'):
    from tangentswarm import boardcache
    return boardcache.apply_event('issues' if kind == 'issue' else 'pull_request',
                                  {'action': 'closed', 'repository': {'full_name': NI.REPO},
                                   kind: {'number': n, 'closed_at': closed_at}})


def test_a_close_webhook_ends_the_entry_so_a_reopen_pings_again():
    """Codex on PR #363: the cache drops a closed card, so the snapshot never shows it
    closed. The close webhook tells needsinput, and a reopen into Needs Input is new."""
    pings, ping = _pinger()
    t = [1_800_000_000.0]
    st = alerts.state()
    NI.new_cards(st, [], ping, now=lambda: t[0])
    assert NI.new_cards(st, [5, 6], ping, now=lambda: t[0]) == [5, 6]
    t[0] += 60
    assert _close_event(5, '2027-01-15T08:01:00Z')  # 60 s after 1_800_000_000 (08:00:00Z)
    _close_event(6, '2027-01-15T08:01:00Z', kind='pull_request')
    t[0] += 60
    assert NI.new_cards(st, [5, 6], ping, now=lambda: t[0]) == [5, 6]
    assert NI.new_cards(st, [5, 6], ping, now=lambda: t[0]) == [] and pings == [5, 6, 5, 6]


def test_a_late_close_event_does_not_end_a_newer_entry():  # class 5
    pings, ping = _pinger()
    t = [1_800_000_000.0]
    st = alerts.state()
    NI.new_cards(st, [], ping, now=lambda: t[0])
    assert NI.new_cards(st, [5], ping, now=lambda: t[0]) == [5]
    _close_event(5, '2027-01-15T07:00:00Z')        # closed an hour before this entry: delivered late
    _close_event(5, '2027-01-15T07:00:00Z')        # and twice
    assert NI.new_cards(st, [5], ping, now=lambda: t[0] + 60) == [] and pings == [5]


def test_a_close_in_another_repo_does_not_end_a_platform_entry():  # class 4
    from tangentswarm import boardcache
    pings, ping = _pinger()
    st = alerts.state()
    NI.new_cards(st, [], ping)
    NI.new_cards(st, [5], ping)
    boardcache.apply_event('issues', {'action': 'closed', 'repository': {'full_name': 'tangentcode/tangentswarm'},
                                      'issue': {'number': 5, 'closed_at': '2099-01-01T00:00:00Z'}})
    assert NI.closed('tangentcode/tangentswarm', 5, at=4e9) is False
    assert NI.new_cards(st, [5], ping) == [] and pings == [5]


def test_the_worker_tool_queues_a_needs_input_report_for_its_own_pr_only(wt, monkeypatch):  # noqa: F811
    head = run(wt, 'rev-parse', 'HEAD')
    sent = []
    monkeypatch.setattr(W, 'gate', lambda: G(head))
    accept = lambda *a, **k: sent.append((a, k)) or {'ok': True, 'queued': 'r1', 'next': 'end your turn now'}  # noqa: E731
    out = W.do_needs_input(wt, 8, 'Q?', accept=accept, window_of=lambda n: 'mn-7-feat')
    assert out == {'posted': False, 'why': '#8 is not your PR; yours is #7'} and sent == []
    out = W.do_needs_input(wt, 7, 'Blue or red?', accept=accept, window_of=lambda n: 'mn-7-feat')
    assert out['posted'] and out['queued'] == 'r1'
    assert sent == [(('needs-input', 7, 'mn-7-feat'), {'question': 'Blue or red?', 'agent': 'needs_input tool',
                                                       'worktree': str(wt)})]  # tangentswarm #453


def test_the_queued_report_is_the_spool_op_agent_report_runs(monkeypatch):
    from tangentswarm import agent_report
    out = agent_report.accept('needs-input', 7, 'mn-7-feat', question='Blue or red?', agent='needs_input tool')
    assert out['ok'] and out['queued']
    req = __import__('json').loads(next(spool.SPOOL.glob('*.req.json')).read_text())
    assert req['op'] == 'report' and req['state'] == 'needs-input' and req['question'] == 'Blue or red?'


def test_the_spool_runs_needs_input_for_the_daemon(monkeypatch):
    seen = []
    monkeypatch.setattr(W, 'do_needs_input', lambda cwd, pr, q: seen.append((str(cwd), pr, q)) or {'posted': True})
    assert spool.execute({'op': 'needs_input', 'cwd': '/w', 'pr': 7, 'question': 'Q?'}) == {'posted': True, 'ok': True}
    assert seen == [('/w', 7, 'Q?')]
    assert spool.submit('needs_input', '/w', pr=7, question='Q?')['queued']


def test_the_brief_says_to_report_the_question_not_ask_in_the_pane():
    text = launcher.brief_text(40, 'T', 'b', 51)
    assert "report_status(state='needs-input', pr=51" in text and 'needs_input(pr, question)' in text
    assert 'Never ask Michal in your pane' in text


def test_the_answer_on_the_ticket_reaches_the_resumed_claude():
    from test_webhook import Fake
    ex = Fake(col=board.IN_PROGRESS)
    ex.pr_of = lambda node: 7
    issue = {'comments': {'nodes': [
        {'author': {'login': 'tangentstorm'}, 'body': 'old note', 'createdAt': '1'},
        {'author': {'login': 'tangentstorm'}, 'body': stophook.QUESTION_MARK + '\nBlue or red?', 'createdAt': '2'},
        {'author': {'login': 'tangentstorm'}, 'body': 'Blue.', 'createdAt': '3'}]}}
    ex.full = {'comments': {'nodes': []}, 'commits': {'nodes': [{'commit': {'committedDate': '0'}}]},
               'closingIssuesReferences': {'nodes': [issue]}}
    ex.run(webhook.Action('answered', 0, 'x', dict(node='N')))
    assert ex.relays and 'Michal answered: Blue.' in ex.relays[0][1] and 'old note' not in ex.relays[0][1]


def balanced(q):
    depth = {'{': 0, '(': 0}
    for ch in q:
        if ch in '{(':
            depth[ch] += 1
        elif ch in '})':
            depth['{' if ch == '}' else '('] -= 1
            if min(depth.values()) < 0:
                return False
    return depth == {'{': 0, '(': 0}


def test_every_query_the_new_code_sends_is_balanced():
    """Codex on PR #51: the answer query had one closing brace too many."""
    from tangentswarm import watchdog
    for q in (webhook.ANSWERS_Q, watchdog.CLOSED_Q, watchdog.CODEX_Q.format(n=7)):
        assert balanced(q), q
    from test_webhook import Fake
    ex, sent = Fake(col=board.IN_PROGRESS), []
    ex._g['gql'] = lambda q, **v: sent.append(q) or {}
    ex.issue_answers(7)
    assert sent and all(balanced(q) for q in sent)


def test_a_failed_answer_read_still_resumes_the_worker():
    from test_webhook import Fake
    ex = Fake(col=board.IN_PROGRESS)
    ex.pr_of = lambda node: 7
    ex.full = {'comments': {'nodes': []}, 'commits': {'nodes': [{'commit': {'committedDate': '0'}}]}}
    real = ex._g['gql']

    def gql(q, **v):
        if 'closingIssuesReferences' in q:
            raise RuntimeError('GraphQL: parse error')
        return real(q, **v)
    ex._g['gql'] = gql
    ex.run(webhook.Action('answered', 0, 'x', dict(node='N')))
    assert ex.relays and ex.errors == [] and any('not read' in d for d in ex.done)


def _legacy_state(numbers):
    st = alerts.state()
    st.data['needs_input_seen'] = numbers
    st.save()
    return st


def test_a_close_that_empties_the_migrated_seen_file_is_kept():
    """Codex on PR #363: the old list must not come back once the seen file exists, even
    empty. Case 1: a close empties the file after the migration."""
    pings, ping = _pinger()
    st = _legacy_state([5])
    assert NI.new_cards(st, [5], ping) == []                 # migrated, no ping
    assert _close_event(5, '2027-01-15T08:00:00Z')
    assert NI.seen_path().read_text().strip() == '{}'
    assert NI.new_cards(alerts.state(), [5], ping) == [5]    # reopened: a new entry


def test_a_departure_that_empties_the_migrated_seen_file_is_kept():
    """Case 2: new_cards itself empties the file (the card is seen elsewhere)."""
    pings, ping = _pinger()
    st = _legacy_state([5])
    NI.new_cards(st, [], ping, elsewhere=[5])
    assert NI.new_cards(alerts.state(), [5], ping) == [5] and pings == [5]


def test_a_close_before_the_migration_is_kept():
    """Case 3: the close arrives before any seen file exists; the old list still has #5."""
    pings, ping = _pinger()
    _legacy_state([5, 6])
    assert NI.closed(NI.REPO, 5, at=1.0)                     # any close ends an old-list entry
    assert NI.new_cards(alerts.state(), [5, 6], ping) == [5] and pings == [5]


def test_an_unreadable_seen_file_falls_back_to_the_old_list():
    pings, ping = _pinger()
    st = _legacy_state([5])
    NI.seen_path().parent.mkdir(parents=True, exist_ok=True)
    NI.seen_path().write_text('{not json')
    assert NI.new_cards(st, [5, 6], ping) == [6] and pings == [6]
