"""tangentswarm #708: a Cursor cloud start that Cursor refuses for billing ("Your prepaid
balance is used up") is not retried in the cloud on each pass (platform #1042 and #1148 had
939 refused starts in two days). The PR falls back to a local Claude worker, new cloud picks
wait for a hold, and one alert goes out. A temporary error (5xx, timeout) is still retried.
No network: the Cursor API, gh and the alert are fakes."""
import io
import json
import urllib.error

import pytest

from tangentswarm import cursor_api, cursor_workers as CW, launcher as L, runners, slots, spool

from test_cursor_workers import Fake, labels_sh

REAL_BRIEF_TEXT = L.brief_text
REFUSED = ('POST /v0/agents: HTTP 400: {"error":"Your prepaid balance is used up. Add funds or '
           'enable auto top-up in your billing settings to keep going."}')


class Refusing(Fake):
    def __init__(self, error):
        super().__init__()
        self.error = error

    def launch(self, prompt, pr_url, model=None):
        self.calls.append(('launch', prompt, pr_url))
        raise self.error


def http_error(code, body):
    def opener(req, timeout):
        raise urllib.error.HTTPError(req.full_url, code, 'no', {}, io.BytesIO(body.encode()))
    return cursor_api.Client(key='k' * 40, base='https://cursor.test', opener=opener)


def unstarted(pr=601, **kw):
    slots.unstarted_add(pr, **dict(dict(branch='fix-it', issue=412, cloud=True, agent='cursor',
                                        brief='/b/601.txt', setup='done'), **kw))


def start(pr, alerts, client, now=100.0, fail=None):
    def alert(text, key, p):
        if fail:
            raise fail
        alerts.append((text, key, p))
        return True
    return CW.start(pr, 'fix-it', 412, None, client=client, sh=labels_sh([]), now=now, alert=alert)


@pytest.fixture(autouse=True)
def no_brief_text(monkeypatch):
    from tangentswarm import launcher
    monkeypatch.setattr(launcher, 'brief_text', lambda *a, **k: 'Task #412: x\n')
    monkeypatch.setattr(CW, 'MODEL', None)


# -- the client tells a billing refusal from a temporary error -------------------------------

@pytest.mark.parametrize('code,body', [
    (400, '{"error":"Your prepaid balance is used up. Add funds or enable auto top-up."}'),
    (402, '{"error":"payment"}'),
    (403, '{"error":"Monthly quota exceeded for this team"}'),
    (400, '{"error":"Billing is not set up for this account"}'),
])
def test_a_billing_refusal_is_a_billing_error(code, body):
    with pytest.raises(cursor_api.BillingError) as e:
        http_error(code, body).launch('do it', 'https://github.com/x/y/pull/1')
    assert f'HTTP {code}' in str(e.value) and isinstance(e.value, cursor_api.CursorError)


@pytest.mark.parametrize('code,body', [
    (500, '{"error":"internal"}'), (503, 'billing service down'), (429, 'quota: too many requests'),
    (400, '{"error":"bad prompt"}'), (401, 'bad key'),
])
def test_a_temporary_or_other_error_is_not_a_billing_error(code, body):
    with pytest.raises(cursor_api.CursorError) as e:
        http_error(code, body).launch('do it', 'https://github.com/x/y/pull/1')
    assert not isinstance(e.value, cursor_api.BillingError)


def test_a_timeout_is_not_a_billing_error():
    def opener(req, timeout):
        raise urllib.error.URLError('timed out')
    with pytest.raises(cursor_api.CursorError) as e:
        cursor_api.Client(key='k' * 40, base='https://cursor.test', opener=opener).launch('x', 'u')
    assert not isinstance(e.value, cursor_api.BillingError)


# -- the start ---------------------------------------------------------------------------

def test_a_billing_refusal_falls_back_to_a_local_worker_and_is_not_requeued_in_the_cloud():
    from test_advance import CascadeGate
    from tangentswarm import advance as A
    unstarted(601)
    alerts = []
    note = start(601, alerts, Refusing(cursor_api.BillingError(REFUSED)))  # no raise: nothing to retry
    assert 'local Claude worker' in note and 'Alert sent' in note
    rec = slots.load()['unstarted']['601']
    assert 'cloud' not in rec and rec['agent'] == 'claude' and rec['setup'] == 'pending' and rec['queued'] == 0
    assert 'prepaid balance' in rec['cloud_refused']
    assert slots.load()['cursor'] == {}
    # the next pass: no cloud start is queued; a local worker start is, within the Claude cap
    out = []
    left = A.Cascade(g=CascadeGate(), dry_run=False, out=out.append).retry_starts(slots.load()['unstarted'], 1)
    reqs = [json.loads(p.read_text()) for p in spool.SPOOL.glob('*.req.json')]
    assert [(r['pr'], r.get('cloud')) for r in reqs] == [(601, None)] and left == 0
    assert out and 'cloud' not in out[0]


def test_a_temporary_error_still_retries_the_cloud_start():
    from test_advance import CascadeGate
    from tangentswarm import advance as A
    unstarted(601)
    alerts = []
    with pytest.raises(cursor_api.CursorError):
        start(601, alerts, Refusing(cursor_api.CursorError('POST /v0/agents: HTTP 503: busy')))
    rec = slots.load()['unstarted']['601']
    assert rec['cloud'] is True and rec['agent'] == 'cursor' and 'cloud_refused' not in rec
    assert alerts == [] and slots.load()['cursor_hold'] == {}
    A.Cascade(g=CascadeGate(), dry_run=False, out=[].append).retry_starts(slots.load()['unstarted'], 0)
    reqs = [json.loads(p.read_text()) for p in spool.SPOOL.glob('*.req.json')]
    assert [(r['pr'], r.get('cloud')) for r in reqs] == [(601, True)]


def test_one_alert_per_hold_not_per_retry_or_pr(monkeypatch):
    monkeypatch.setattr(CW, 'BILLING_HOLD', 50)
    unstarted(601)
    unstarted(602, branch='other', issue=413)
    alerts = []
    start(601, alerts, Refusing(cursor_api.BillingError(REFUSED)), now=100.0)
    start(601, alerts, Refusing(cursor_api.BillingError(REFUSED)), now=101.0)  # a duplicate start request
    start(602, alerts, Refusing(cursor_api.BillingError(REFUSED)), now=102.0)
    assert len(alerts) == 1
    text, key, pr = alerts[0]
    assert pr == 601 and key == f'cursor-billing:{CW.REPO}@100' and 'prepaid balance' in text
    hold = slots.load()['cursor_hold']
    assert hold['prs'] == [601, 602] and hold['at'] == 100.0 and hold['alerted'] == 100.0


def test_a_new_hold_after_the_old_one_ends_alerts_again(monkeypatch):
    monkeypatch.setattr(CW, 'BILLING_HOLD', 50)
    unstarted(601)
    unstarted(602, branch='other', issue=413)
    alerts = []
    start(601, alerts, Refusing(cursor_api.BillingError(REFUSED)), now=100.0)
    start(602, alerts, Refusing(cursor_api.BillingError(REFUSED)), now=200.0)
    assert [k for _, k, _ in alerts] == [f'cursor-billing:{CW.REPO}@100', f'cursor-billing:{CW.REPO}@200']


def test_a_failed_alert_is_not_recorded_and_the_next_refusal_sends_it():
    unstarted(601)
    unstarted(602, branch='other', issue=413)
    alerts = []
    note = start(601, alerts, Refusing(cursor_api.BillingError(REFUSED)), fail=OSError('webhook down'))
    assert 'alert was not sent' in note and 'alerted' not in slots.load()['cursor_hold']
    assert 'cloud' not in slots.load()['unstarted']['601']  # the fallback holds without the alert
    start(602, alerts, Refusing(cursor_api.BillingError(REFUSED)), now=101.0)
    assert len(alerts) == 1 and slots.load()['cursor_hold']['alerted'] == 101.0


def test_a_record_that_went_meanwhile_is_not_made_again():
    # the PR closed (or a local start took it) between the read and the refusal
    alerts = []
    note = CW.billing_refused(601, 'fix-it', REFUSED, now=100.0, alert=lambda *a: alerts.append(a))
    assert '601' not in slots.load()['unstarted'] and 'No cloud start record' in note


def test_a_local_record_is_left_as_it_is():
    unstarted(601, cloud=False, agent='claude', setup='done', brief='/b/601.txt')
    CW.billing_refused(601, 'fix-it', REFUSED, now=100.0, alert=lambda *a: True)
    rec = slots.load()['unstarted']['601']
    assert rec['setup'] == 'done' and 'cloud_refused' not in rec


# -- the hold stops new cloud picks ------------------------------------------------------

def test_no_cloud_pick_during_a_billing_hold(monkeypatch):
    monkeypatch.setattr(CW, 'BILLING_HOLD', 50)
    issues = [{'number': 412, 'labels': ['fast-track']}]
    st = slots.load()
    assert CW.cloud_picks(issues, st, ok=True, flying=[]) == issues
    st['cursor_hold'] = {'at': 100.0}
    assert CW.cloud_picks(issues, st, ok=True, flying=[], now=120.0) == []
    assert CW.cloud_picks(issues, st, ok=True, flying=[], now=151.0) == issues  # the hold ended
    st['cursor_hold'] = {'at': 'junk'}  # a damaged record never stops the picks
    assert CW.cloud_picks(issues, st, ok=True, flying=[], now=120.0) == issues


def test_an_older_state_file_with_no_hold_loads():
    slots.save({'unstarted': {'601': {'branch': 'fix-it', 'cloud': True}}})
    st = slots.load()
    assert st['cursor_hold'] == {} and CW.held(st) is None


# -- the local start gets the local brief --------------------------------------------------

def test_the_local_setup_rewrites_the_cloud_brief_of_the_same_task(tmp_path, monkeypatch):
    from test_launcher import Run, gate
    from tangentswarm import brief
    monkeypatch.setattr(L, 'brief_text', REAL_BRIEF_TEXT)
    monkeypatch.setattr(brief, 'BRIEF_DIR', tmp_path / 'briefs')
    monkeypatch.setattr(brief, 'write_brief', lambda n, **k: None)
    lz = L.Launcher(g=gate(), run=Run(), git_dir=tmp_path)
    path, _ = lz.brief(412, 'Fix it', 'fix-it', 601, cloud=True)
    assert runners.CLOUD_DONE in path.read_text()
    path2, note = lz.brief(412, 'Fix it', 'fix-it', 601, cloud=False)
    assert path2 == path and path.read_text() == REAL_BRIEF_TEXT(412, 'Fix it', 'fix-it', 601, runner=runners.LOCAL)
    assert 'moved the cloud brief of this task' in note
    assert len(list((tmp_path / 'briefs').glob('601.txt.stale-*'))) == 1
    _, note = lz.brief(412, 'Fix it', 'fix-it', 601, cloud=False)  # the same kind again: kept
    assert note == f'brief {path}' and len(list((tmp_path / 'briefs').glob('601.txt.stale-*'))) == 1
