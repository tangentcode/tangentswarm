"""tangentswarm #201: a stalled active fast-track ticket does not hold the place with no end.
No network: every notice goes to a fake send."""
from tangentswarm import board, stall, promoted as P

T0 = 1_000_000.0
STALL = board.FT_STALL


def pr(n, col, labels=(), closes=(), head='a'):
    return dict(number=n, kind='PullRequest', state='OPEN', col=col, labels=list(labels), head=head,
                closes=[dict(number=c, labels=['fast-track']) for c in closes])


def issue(n, col, labels=('fast-track',)):
    return dict(number=n, kind='Issue', state='OPEN', col=col, labels=list(labels), closes=[])


def state(path):
    return board._ft_load(path)


def test_a_stalled_active_ticket_gives_the_place_to_the_next_and_michal_is_told(tmp_path):
    """platform #646 sat in Auto Review for four days while #657 waited."""
    p = tmp_path / 'ft.json'
    items = [issue(639, board.ACTIVE), pr(646, board.AUTO_REVIEW, closes=[639]),
             pr(657, board.IN_PROGRESS, ['fast-track'])]
    assert board.update_active(items, p, now=T0) == (639, None)
    assert board.update_active(items, p, now=T0 + STALL - 1) == (639, 639)  # not yet
    assert state(p)['untold'] == []
    assert board.update_active(items, p, now=T0 + STALL) == (657, 639)
    [n] = state(p)['untold']
    assert n['pr'] == 639 and 'Fast-track #639 is stalled' in n['text'] and 'Auto Review' in n['text']
    assert 'goes to #657' in n['text'] and '2 h 0 min' in n['text']
    # the stalled ticket does not take the place back while its cards do not move
    items[2]['head'] = 'b'  # #657 gets a push
    assert board.update_active(items, p, now=T0 + 3 * STALL) == (657, 657)
    assert len(state(p)['untold']) == 1


def test_a_card_move_or_a_push_frees_a_stalled_ticket_but_it_does_not_take_over(tmp_path):
    p = tmp_path / 'ft.json'
    stuck = pr(646, board.AUTO_REVIEW, ['fast-track'], head='a')
    nxt = pr(657, board.IN_PROGRESS, ['fast-track'])
    board.update_active([stuck, nxt], p, now=T0)
    assert board.update_active([stuck, nxt], p, now=T0 + STALL)[0] == 657
    assert '646' in state(p)['stalled']
    stuck['head'] = 'b'  # a push
    assert board.update_active([stuck, nxt], p, now=T0 + STALL + 1)[0] == 657  # sticky
    assert state(p)['stalled'] == {}
    nxt['col'] = board.HUMAN_REVIEW  # #657 releases the place: #646 is a candidate again
    assert board.update_active([stuck, nxt], p, now=T0 + STALL + 2)[0] == 646


def test_a_card_move_or_a_push_restarts_the_clock(tmp_path):
    p = tmp_path / 'ft.json'
    a = pr(646, board.IN_PROGRESS, ['fast-track'], head='a')
    b = pr(657, board.IN_PROGRESS, ['fast-track'])
    board.update_active([a, b], p, now=T0)
    a['head'] = 'b'
    assert board.update_active([a, b], p, now=T0 + STALL - 10)[0] == 646
    a['col'] = board.AUTO_REVIEW
    assert board.update_active([a, b], p, now=T0 + 2 * STALL - 20)[0] == 646
    assert board.update_active([a, b], p, now=T0 + 3 * STALL)[0] == 657


def test_an_issue_card_counts_its_pr_moves_as_progress(tmp_path):
    """The issue card stays in Active while its PR moves: the PR's moves are the progress."""
    p = tmp_path / 'ft.json'
    i, x = issue(639, board.ACTIVE), pr(646, board.IN_PROGRESS, closes=[639])
    other = issue(700, board.BACKLOG)
    board.update_active([i, x, other], p, now=T0)
    x['col'] = board.AUTO_REVIEW
    assert board.update_active([i, x, other], p, now=T0 + STALL - 1)[0] == 639
    assert board.update_active([i, x, other], p, now=T0 + STALL + 10)[0] == 639


def test_no_clock_before_the_work_starts(tmp_path):
    """A ticket that waits in Backlog for a launch is not stalled: only In Progress on counts."""
    p = tmp_path / 'ft.json'
    items = [issue(639, board.ACTIVE), issue(700, board.BACKLOG)]
    board.update_active(items, p, now=T0)
    assert board.update_active(items, p, now=T0 + 10 * STALL)[0] == 639
    assert state(p)['untold'] == []


def test_with_no_other_candidate_it_keeps_the_place_and_michal_is_told_once(tmp_path):
    p = tmp_path / 'ft.json'
    a = pr(646, board.AUTO_REVIEW, ['fast-track'])
    board.update_active([a], p, now=T0)
    assert board.update_active([a], p, now=T0 + STALL)[0] == 646
    assert board.update_active([a], p, now=T0 + 2 * STALL)[0] == 646
    [n] = state(p)['untold']
    assert 'keeps the place' in n['text']
    b = pr(657, board.IN_PROGRESS, ['fast-track'])  # a new candidate: now it is released
    assert board.update_active([a, b], p, now=T0 + 2 * STALL + 1)[0] == 657
    assert [x['pr'] for x in state(p)['untold']] == [646, 646] and 'goes to #657' in state(p)['untold'][1]['text']


def test_a_stalled_ticket_that_leaves_the_board_is_forgotten(tmp_path):
    p = tmp_path / 'ft.json'
    a, b = pr(646, board.AUTO_REVIEW, ['fast-track']), pr(657, board.IN_PROGRESS, ['fast-track'])
    board.update_active([a, b], p, now=T0)
    board.update_active([a, b], p, now=T0 + STALL)
    assert '646' in state(p)['stalled']
    board.update_active([b], p, now=T0 + STALL + 1)  # #646 lost the label or was canceled
    assert state(p)['stalled'] == {}


def test_an_old_state_file_starts_the_clock_now(tmp_path):
    p = tmp_path / 'ft.json'
    p.write_text('{"active": 646, "candidates": [646, 657]}')
    items = [pr(646, board.AUTO_REVIEW, ['fast-track']), pr(657, board.IN_PROGRESS, ['fast-track'])]
    assert board.update_active(items, p, now=T0) == (646, 646)
    assert state(p)['since'] == T0


def test_ft_tell_keeps_a_notice_that_was_not_delivered(tmp_path):
    p = tmp_path / 'ft.json'
    a, b = pr(646, board.AUTO_REVIEW, ['fast-track']), pr(657, board.IN_PROGRESS, ['fast-track'])
    board.update_active([a, b], p, now=T0)
    board.update_active([a, b], p, now=T0 + STALL)
    assert board.ft_tell(lambda text, key, pr: False, p) == []
    assert len(state(p)['untold']) == 1

    def boom(text, key, pr):
        raise OSError('down')
    assert board.ft_tell(boom, p) == []
    sent = []
    texts = board.ft_tell(lambda text, key, pr: sent.append((key, pr)) or True, p)
    assert len(texts) == 1 and sent == [(f'ft-stall:646:{T0:.0f}', 646)]
    assert state(p)['untold'] == []


def test_stall_send_uses_the_webhook_or_wakes_swarmbot(monkeypatch):
    woke = []
    ok, note = stall.send('t', 'k', pr=5, kind='fast-track-stall',
                          wake=lambda text, key, pr=None, kind=None, now=None: woke.append((key, kind)) or True)
    assert ok and woke == [('fast-track-stall:k', 'fast-track-stall')] and 'swarmbot woken' in note
    stall.STALL_URL_FILE.write_text('https://example.invalid/stall\n')
    seen = []
    ok, _ = stall.send('t', 'k', pr=5, kind='fast-track-stall', post=lambda payload, **kw: seen.append(payload) or True)
    assert ok and seen[0]['kind'] == 'fast-track-stall' and seen[0]['pr'] == 5
    assert stall.send('t', 'k', post=lambda payload, **kw: False)[0] is False
    assert not stall._load()  # send keeps no dedupe state of the cascade stall


def test_read_columns_only_queues_and_a_push_is_seen(tmp_path):
    """Codex on PR #224: reading the columns never sends a notice (it runs before a refill and
    inside the serial lock); it only keeps the state. read_board passes each PR head."""
    from boardfake import answer
    p = tmp_path / 'ft.json'
    a = pr(646, board.AUTO_REVIEW, ['fast-track'], head='h1')
    b = pr(657, board.IN_PROGRESS, ['fast-track'])
    board.update_active([a, b], p, now=T0)
    board.update_active([a, b], p, now=T0 + STALL)
    P.read_columns(lambda q, **v: answer([]), ft_state=p)
    assert len(state(p)['untold']) == 1
    item = {'id': 'I1', 'fieldValueByName': {'name': 'x', 'optionId': board.OPTION[board.AUTO_REVIEW]},
            'content': {'__typename': 'PullRequest', 'number': 1, 'state': 'OPEN', 'headRefOid': 'h9',
                        'repository': {'nameWithOwner': P.REPO}}}
    _, ft = P.read_board(lambda q, **v: answer([item]), max_age=0)
    assert ft[0]['head'] == 'h9'


def test_tell_stalls_sends_in_its_own_thread_one_sender_at_a_time(tmp_path, monkeypatch):
    import threading
    p = tmp_path / 'ft.json'
    a, b = pr(646, board.AUTO_REVIEW, ['fast-track']), pr(657, board.IN_PROGRESS, ['fast-track'])
    board.update_active([a, b], p, now=T0)
    assert P.tell_stalls(ft_state=p) is None  # nothing queued: no thread
    board.update_active([a, b], p, now=T0 + STALL)
    gate, told = threading.Event(), []

    def slow(text, key, n):
        gate.wait(5)
        return told.append(n) or True
    t = P.tell_stalls(tell=slow, ft_state=p)
    assert t is not None and t.daemon
    assert P.tell_stalls(tell=slow, ft_state=p) is None  # the first sender still runs
    gate.set()
    t.join(5)
    assert told == [646] and state(p)['untold'] == []


def test_the_daemon_loop_sends_after_the_pass(monkeypatch):
    calls = []
    monkeypatch.setattr(P, 'tell_stalls', lambda: calls.append('tell'))
    monkeypatch.setattr(P, 'start_spool_thread', lambda p: None)
    monkeypatch.setattr(P, 'WATCH', False)
    monkeypatch.setattr(P.signal, 'signal', lambda *a: None)

    class Once:
        dry = False

        def once(self, retry=False):
            calls.append('pass')
            if calls.count('pass') > 1:
                raise KeyboardInterrupt
            return 'idle'
    try:
        P.run(Once(), poll=0)
    except KeyboardInterrupt:
        pass
    assert calls[:2] == ['pass', 'tell']
