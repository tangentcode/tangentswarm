"""tangentswarm #707: a Blocked card's rework worker frees its slot; a stuck worker is told again
to its board's bot while it stays stuck; a failed alert is tried again."""
import pytest

from tangentswarm import alerts, board, slots, stall, stuck

from test_slots import claude

T0 = 1000  # a start time; 0 reads as "not set"
NOT_READY = '%376: never reached an empty prompt (the user may be typing); nothing sent'


# -- a Blocked card's rework worker (#1081) ----------------------------------------------------

def test_park_ready_flags_a_blocked_rework_worker_and_clears_the_flag_when_it_leaves(monkeypatch):
    slots.save({'rework': {'1081': dict(worktree='/w/1081'), '9': dict(worktree='/w/9')}})
    prs = {1081: dict(state='OPEN', col=board.BLOCKED), 9: dict(state='OPEN', col=board.IN_PROGRESS)}
    out = []
    slots.park_ready(prs, {}, out=out.append, claudes=[])
    st = slots.load()
    assert st['rework']['1081']['blocked'] is True and 'blocked' not in st['rework']['9']
    assert any('#1081 is in Blocked' in l for l in out)
    cl = [claude(1, '/w/1081', 'b', 's1', pane='%884'), claude(2, '/w/9', 'b9', 's2', pane='%9')]
    assert [k for k, _ in slots.rework_holders(st, cl)] == ['9']
    # the same pass again changes nothing (idempotent)
    out.clear()
    slots.park_ready(prs, {}, out=out.append, claudes=[])
    assert not any('Blocked' in l for l in out)
    # the card left Blocked: it holds its slot again
    prs[1081]['col'] = board.IN_PROGRESS
    slots.park_ready(prs, {}, out=out.append, claudes=[])
    st = slots.load()
    assert 'blocked' not in st['rework']['1081']
    assert sorted(k for k, _ in slots.rework_holders(st, cl)) == ['1081', '9']


def test_a_dry_park_does_not_flag_and_a_pr_not_on_the_read_keeps_its_flag():
    slots.save({'rework': {'1081': dict(worktree='/w/1081', blocked=True), '5': dict(worktree='/w/5')}})
    prs = {5: dict(state='OPEN', col=board.BLOCKED), 1081: dict(state='OPEN', col=board.BLOCKED)}
    slots.park_ready(prs, {}, dry=True, out=lambda s: None, claudes=[])
    assert 'blocked' not in slots.load()['rework']['5']  # dry: nothing written
    assert slots.mark_blocked({5: dict(state='OPEN', col=board.IN_PROGRESS)}, out=lambda s: None) == []
    assert slots.load()['rework']['1081']['blocked'] is True  # 1081 not in this read: kept


def test_report_counts_only_the_held_slots(monkeypatch):
    slots.save({'rework': {'1': dict(worktree='/w/1'), '2': dict(worktree='/w/2', blocked=True)},
                'stuck': {'3': dict(pane='%3')}})
    slots.save(dict(slots.load(), rework=dict(slots.load()['rework'], **{'3': dict(worktree='/w/3')})))
    cl = [claude(1, '/w/1', 'b1', 's1', pane='%1'), claude(2, '/w/2', 'b2', 's2', pane='%2'),
          claude(3, '/w/3', 'b3', 's3', pane='%3')]
    monkeypatch.setattr(slots, 'running', lambda: cl)
    out = []
    slots.report(out=out.append)
    assert any(f'3 rework, 1/{slots.REWORK_SLOTS} rework slots held' in l for l in out), out


# -- stuck.check: the board's bot, and told again -----------------------------------------------

@pytest.fixture
def sent():
    out = []

    def send(text, k, pr=None, now=None, kind='stall'):
        out.append(dict(text=text, key=k, pr=pr, kind=kind))
        return send.ok, 'sent'
    send.out, send.ok = out, True
    return send


def test_a_stuck_worker_is_told_again_after_the_realert_time(monkeypatch, sent):
    monkeypatch.setattr(stuck, 'STUCK_REALERT', 3600)
    after = stuck.STUCK_AFTER
    stuck.check(7, f'not ready: {NOT_READY}', now=T0, send=sent)
    assert stuck.check(7, f'not ready: {NOT_READY}', now=T0 + after, send=sent)
    assert len(sent.out) == 1
    stuck.check(7, f'not ready: {NOT_READY}', now=T0 + after + stuck.STUCK_REALERT - 1, send=sent)
    assert len(sent.out) == 1  # not yet
    stuck.check(7, f'not ready: {NOT_READY}', now=T0 + after + stuck.STUCK_REALERT, send=sent)
    assert len(sent.out) == 2 and sent.out[1]['text'].startswith('Still stuck after')
    assert sent.out[1]['key'] != sent.out[0]['key']
    stuck.check(7, f'not ready: {NOT_READY}', now=T0 + after + stuck.STUCK_REALERT + 60, send=sent)
    assert len(sent.out) == 2  # once per STUCK_REALERT


def test_a_failed_realert_is_tried_again_and_keeps_the_first_told(monkeypatch, sent):
    monkeypatch.setattr(stuck, 'STUCK_REALERT', 3600)
    after = stuck.STUCK_AFTER
    stuck.check(7, f'not ready: {NOT_READY}', now=T0, send=sent)
    stuck.check(7, f'not ready: {NOT_READY}', now=T0 + after, send=sent)
    sent.ok = False
    stuck.check(7, f'not ready: {NOT_READY}', now=T0 + after + stuck.STUCK_REALERT, send=sent)
    rec = stuck.load()['7']
    assert rec['told'] is True and rec['told_at'] == T0 + after  # the failure recorded no success
    sent.ok = True
    stuck.check(7, f'not ready: {NOT_READY}', now=T0 + after + stuck.STUCK_REALERT + 1, send=sent)
    assert len(sent.out) == 3 and stuck.load()['7']['told_at'] == T0 + after + stuck.STUCK_REALERT + 1


def test_an_older_record_with_no_told_at_is_told_again(monkeypatch, sent):
    """The records of #1081, #1103 and #1109: told once on Dec 18, no told_at."""
    monkeypatch.setattr(stuck, 'STUCK_REALERT', 3600)
    stuck._save({'1081': {'since': T0, 'told': True, 'note': 'swarmbot woken'}})
    stuck.check(1081, f'not ready: {NOT_READY}', now=T0 + stuck.STUCK_REALERT, send=sent)
    assert len(sent.out) == 1 and sent.out[0]['text'].startswith('Still stuck after 1 h')


def test_stuck_check_sends_to_the_boards_bot(monkeypatch):
    b = board.Board(8, 'PVT', 'F', board.DEFAULT.option, ['o/r'], False, merge='script')
    monkeypatch.setattr(board, 'BOARDS', [b])
    posts = []
    monkeypatch.setattr(alerts, 'bot_post', lambda payload, bot: posts.append(bot['name']) or True)
    stuck.check(7, f'not ready: {NOT_READY}', now=T0, repo='o/r')
    assert stuck.check(7, f'not ready: {NOT_READY}', now=T0 + stuck.STUCK_AFTER, repo='o/r')
    assert posts == ['MethBot'] and stuck.load()['7']['told'] is True


def test_a_failed_bot_post_is_not_marked_told(monkeypatch):
    b = board.Board(8, 'PVT', 'F', board.DEFAULT.option, ['o/r'], False, merge='script')
    monkeypatch.setattr(board, 'BOARDS', [b])
    monkeypatch.setattr(alerts, 'bot_post', lambda payload, bot: False)
    ok, note = stall.send('t', 'k', pr=7, kind='stuck', repo='o/r')
    assert ok is False and 'MethBot failed' in note
    stuck.check(7, f'not ready: {NOT_READY}', now=T0, repo='o/r')
    stuck.check(7, f'not ready: {NOT_READY}', now=T0 + stuck.STUCK_AFTER, repo='o/r')
    assert stuck.load()['7']['told'] is False


# -- slots.stuck_followup: the input-not-empty stuck records ------------------------------------

def stuck_state(t, **rec):
    slots.save({'stuck': {'1103': dict(dict(pane='%905', window='mn-1103-x', why='input not empty',
                                            at='2026-12-18 18:44 ET', since=t), **rec)}})


LIVE = [claude(1, '/w/1103', 'b', 's', pane='%905')]


def test_followup_tells_a_still_stuck_worker_again_once_per_period(monkeypatch):
    monkeypatch.setattr(slots, 'STUCK_REALERT', 3600)
    told = []
    send = lambda text, key, pr=None: told.append((text, key, pr)) or True  # noqa: E731
    stuck_state(T0, told_at=T0)
    assert slots.stuck_followup(out=lambda s: None, now=T0 + slots.STUCK_REALERT - 1, claudes=LIVE, send=send) == []
    assert slots.stuck_followup(out=lambda s: None, now=T0 + slots.STUCK_REALERT, claudes=LIVE, send=send) == ['1103']
    assert told[0][2] == 1103 and 'still stuck after 1 h' in told[0][0]
    assert slots.load()['stuck']['1103']['told_at'] == T0 + slots.STUCK_REALERT
    # a second pass right after (or a second cascade) does not send it again
    assert slots.stuck_followup(out=lambda s: None, now=T0 + slots.STUCK_REALERT + 5, claudes=LIVE, send=send) == []
    assert len(told) == 1


def test_followup_gives_the_claim_back_when_the_send_fails(monkeypatch):
    monkeypatch.setattr(slots, 'STUCK_REALERT', 3600)
    stuck_state(T0)  # no told_at: an older record
    out = []
    assert slots.stuck_followup(out=out.append, now=T0 + slots.STUCK_REALERT, claudes=LIVE,
                                send=lambda *a, **k: 'POST failed') == []
    assert 'told_at' not in slots.load()['stuck']['1103'] and 'the next pass tries again' in out[-1]

    def boom(*a, **k):
        raise OSError('down')
    assert slots.stuck_followup(out=out.append, now=T0 + slots.STUCK_REALERT, claudes=LIVE, send=boom) == []
    assert 'told_at' not in slots.load()['stuck']['1103']
    assert slots.stuck_followup(out=out.append, now=T0 + slots.STUCK_REALERT, claudes=LIVE,
                                send=lambda *a, **k: True) == ['1103']


def test_followup_skips_a_gone_claude_a_closed_pr_and_a_dry_run(monkeypatch):
    monkeypatch.setattr(slots, 'STUCK_REALERT', 3600)
    stuck_state(T0)
    no = lambda *a, **k: pytest.fail('sent')  # noqa: E731
    t = T0 + slots.STUCK_REALERT
    assert slots.stuck_followup(out=lambda s: None, now=t, claudes=[], send=no) == []
    assert slots.stuck_followup(out=lambda s: None, now=t, claudes=LIVE, send=no,
                                prs={1103: dict(state='MERGED')}) == []
    out = []
    assert slots.stuck_followup(out=out.append, now=t, claudes=LIVE, send=no, dry=True) == []
    assert out and out[0].startswith('stuck: would tell again')


def test_followup_reads_the_at_stamp_of_an_older_record(monkeypatch):
    monkeypatch.setattr(slots, 'STUCK_REALERT', 3600)
    slots.save({'stuck': {'1081': dict(pane='%884', window='mn-1081', why='x', at='2026-12-18 01:26 ET')}})
    at = slots._et_epoch('2026-12-18 01:26 ET')
    assert at is not None
    cl = [claude(1, '/w/1081', 'b', 's', pane='%884')]
    told = []
    send = lambda text, key, pr=None: told.append(text) or True  # noqa: E731
    assert slots.stuck_followup(out=lambda s: None, now=at + slots.STUCK_REALERT - 1, claudes=cl, send=send) == []
    assert slots.stuck_followup(out=lambda s: None, now=at + 37 * 3600, claudes=cl, send=send) == ['1081']
    assert 'still stuck after 37 h' in told[0]


def test_clear_and_retry_records_told_at_only_after_a_delivered_alert():
    calls = iter(['its prompt is not empty: x', 'its prompt is not empty: y'])
    why = slots.clear_and_retry(7, '%5', 'mn-7', lambda: next(calls), lambda: None, out=lambda s: None,
                                owner=lambda text, key, pr=None: 'POST failed')
    assert why and 'told_at' not in slots.load()['stuck']['7'] and slots.load()['stuck']['7']['since']
    slots.unstick(7)
    calls = iter(['its prompt is not empty: x', 'its prompt is not empty: y'])
    slots.clear_and_retry(7, '%5', 'mn-7', lambda: next(calls), lambda: None, out=lambda s: None,
                          owner=lambda text, key, pr=None: True)
    rec = slots.load()['stuck']['7']
    assert rec['told_at'] == rec['since']


def test_stuck_alert_wakes_swarmbot_on_the_platform_board_and_the_bot_elsewhere(monkeypatch):
    woke = []
    monkeypatch.setattr(alerts, 'alert', lambda text, key, pr=None: woke.append(key) or True)
    monkeypatch.setattr(alerts, 'stall_bot', lambda repo: None)
    assert slots.stuck_alert('t', 'stuck:7:%5', pr=7) is True and woke == ['stuck:7:%5']
    monkeypatch.setattr(alerts, 'stall_bot', lambda repo: {'name': 'stallbot'})
    monkeypatch.setattr(stall, 'send', lambda text, key, pr=None, kind=None, repo=None: (False, 'POST failed'))
    assert slots.stuck_alert('t', 'stuck:7:%5', pr=7) == 'POST failed' and woke == ['stuck:7:%5']


# -- Codex on PR #715: a Project 6 worker's stuck alert goes to its own board's bot ----------

@pytest.mark.parametrize('key,repo,pr', [
    ('7', slots.REPO, 7), ('#7', slots.REPO, 7), ('tangentcode/methodology#7', 'tangentcode/methodology', 7),
    ('o/r#12', 'o/r', 12), ('junk', slots.REPO, None)])
def test_stuck_key_reads_the_repo_and_the_number(key, repo, pr):
    assert slots.stuck_key(key) == (repo, pr)


def route(monkeypatch):
    seen = []
    monkeypatch.setattr(slots, 'stuck_alert', lambda text, key, pr=None, repo=slots.REPO:
                        seen.append((repo, pr, key)) or True)
    return seen


def test_clear_and_retry_routes_a_project6_worker_to_its_repo(monkeypatch):
    seen = route(monkeypatch)
    calls = iter(['its prompt is not empty: x', 'its prompt is not empty: y'])
    slots.clear_and_retry('tangentcode/methodology#7', '%5', '%5', lambda: next(calls), lambda: None,
                          out=lambda s: None)
    assert seen == [('tangentcode/methodology', 7, 'stuck:tangentcode/methodology#7:%5')]
    calls = iter(['its prompt is not empty: x', 'its prompt is not empty: y'])
    slots.clear_and_retry(8, '%6', 'mn-8', lambda: next(calls), lambda: None, out=lambda s: None)
    assert seen[-1][:2] == (slots.REPO, 8)  # a bare number: the platform board


def test_followup_routes_a_project6_key_to_its_repo_and_ignores_the_platform_read(monkeypatch):
    monkeypatch.setattr(slots, 'STUCK_REALERT', 3600)
    seen = route(monkeypatch)
    slots.save({'stuck': {'o/r#7': dict(pane='%7', window='w', why='x', since=T0),
                          '7': dict(pane='%8', window='w', why='x', since=T0)}})
    cl = [claude(1, '/w/a', 'b', 's', pane='%7'), claude(2, '/w/b', 'b', 's', pane='%8')]
    # the platform read has #7 closed: only the platform #7 is skipped, not o/r#7
    got = slots.stuck_followup(out=lambda s: None, now=T0 + slots.STUCK_REALERT, claudes=cl,
                               prs={7: dict(state='MERGED')})
    assert got == ['o/r#7'] and [s[:2] for s in seen] == [('o/r', 7)]


# -- Codex on PR #715: every stuck event row names its repo ----------------------------------

def events(monkeypatch):
    from tangentswarm import eventdb
    rows = []
    monkeypatch.setattr(eventdb, 'log_event', lambda event, **kw: rows.append(dict(kw, event=event)))
    return rows


def test_the_stuck_event_rows_name_the_repo(monkeypatch):
    monkeypatch.setattr(slots, 'STUCK_REALERT', 3600)
    rows = events(monkeypatch)
    route(monkeypatch)
    calls = iter(['its prompt is not empty: x', 'its prompt is not empty: y'])
    slots.clear_and_retry('o/r#7', '%5', '%5', lambda: next(calls), lambda: None, out=lambda s: None)
    calls = iter(['its prompt is not empty: x', 'its prompt is not empty: y'])
    slots.clear_and_retry(8, '%6', 'mn-8', lambda: next(calls), lambda: None, out=lambda s: None)
    assert [(r['repo'], r['pr']) for r in rows if r['event'] == 'stuck'] == [('o/r', 7), (slots.REPO, 8)]
    rows.clear()
    with slots.update() as st:
        st['stuck']['o/r#7']['told_at'] = T0
    got = slots.stuck_followup(out=lambda s: None, now=T0 + slots.STUCK_REALERT,
                               claudes=[claude(1, '/w', 'b', 's', pane='%5')])
    assert got == ['o/r#7'] and [(r['repo'], r['pr']) for r in rows] == [('o/r', 7)]


def test_stuck_check_and_stall_send_rows_name_the_repo(monkeypatch, sent):
    rows = events(monkeypatch)
    stuck.check(7, f'not ready: {NOT_READY}', now=T0, send=sent)
    stuck.check(7, f'not ready: {NOT_READY}', now=T0 + stuck.STUCK_AFTER, send=sent)
    assert [r['repo'] for r in rows] == [stuck.REPO]
    recs = []
    monkeypatch.setattr(alerts, 'record', lambda kind, text, **kw: recs.append(kw.get('repo')))
    monkeypatch.setattr(alerts, 'stall_bot', lambda repo: None)
    assert stall.wake_now('t', 'k', pr=7, post=lambda payload: True, repo='o/r') is True
    assert stall.send('t', 'k', pr=7, repo='o/r', wake=lambda *a, **k: recs.append(k.get('repo')) or True)[0]
    assert recs == ['o/r', 'o/r']
