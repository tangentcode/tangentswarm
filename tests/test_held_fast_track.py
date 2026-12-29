"""tangentswarm #958: a held fast-track launch, or a fix for a red main, takes the next free start.
On 2026-12-29 the load held #952, the fast-track fix for red main. No network: every read, count,
host state and launch is a fake."""
import pytest

from tangentswarm import board, launches, p6cap, p6merge as M, tslaunch as L

TS, METH = 'tangentcode/tangentswarm', 'tangentcode/methodology'
B6 = board.for_repo(TS)
RED = 'Main red: test_x fails'
MB = 1024 ** 2


def host(starts):
    """A host whose load admits exactly this many starts, with ample memory (#321: from the config)."""
    top = p6cap.LOAD_PER_CPU * 4
    load = top - p6cap.LOAD_PER_START * (starts + 0.5) if starts else top + 1
    return lambda: dict(current=None, high=None, max=None, cpus=4, load=[load] * 3,
                        avail=launches.AVAIL_MIN + 100 * p6cap.WORKER_MB * MB)


@pytest.fixture(autouse=True)
def knobs(monkeypatch):
    monkeypatch.setattr(p6cap, 'LIVE_TARGET', 10)
    monkeypatch.setattr(p6cap, 'LOAD_PER_CPU', 1.5)
    monkeypatch.setattr(p6cap, 'LOAD_PER_START', 1.0)


def hold(repo, n, title='plain', at=1.0, labels=(), **kw):
    L.hold(repo, n, title, now=at, pick=L.pick_fields(
        {'title': title, 'labels': {'nodes': [{'name': x} for x in labels]}}), **kw)


def retry(starts, **kw):
    sent = []
    L.retry_held(live=lambda: 0, flying=set, out=lambda s: None, host=host(starts),
                 submit=lambda op, cwd, **k: sent.append((k['repo'], k['issue'])) or {'queued': 'r'}, **kw)
    return sent


def issue(n, repo=TS, title='plain', labels=()):
    return dict(repo=repo, number=n, title=title, labels=list(labels), ft=board.starts_first(labels, title))


def pull(starts, issues, **kw):
    launched = []
    res = M.backlog_pull(B6, gql=None, live=lambda: 0, host=host(starts), backlog=lambda: list(issues),
                         launch=lambda i: launched.append((i['repo'], i['number'])), **kw)
    return launched, res


# -- the held queue ---------------------------------------------------------------------------

def test_a_normal_then_a_fast_track_launch_are_held_and_the_free_slot_goes_to_the_fast_track_one():
    hold(TS, 10, at=1.0)
    hold(TS, 952, at=2.0, labels=['fast-track'])
    assert retry(0) == []  # the load holds both
    assert retry(1) == [(TS, 952)]
    assert retry(1) == [(TS, 10)]  # the normal one is kept, and starts next


def test_a_main_red_fix_with_no_label_goes_before_a_normal_launch():
    hold(TS, 10, at=1.0)
    hold(TS, 952, RED, at=2.0)
    assert retry(1) == [(TS, 952)]


def test_a_main_red_record_held_by_the_old_code_goes_first():
    """Existing state: before #958 a record kept ft false for a main-red fix."""
    L.hold(TS, 10, 'plain', now=1.0, pick={'labels': [], 'ft': False})
    L.hold(TS, 952, RED, now=2.0, pick={'labels': ['bug'], 'ft': False})
    assert retry(1) == [(TS, 952)]


def test_the_title_read_now_wins_over_the_title_kept_at_the_hold():
    hold(TS, 10, at=1.0)
    hold(TS, 952, RED, at=2.0)
    hold(TS, 960, at=3.0)

    def gql(q):
        assert 'title labels' in q
        titles = {10: 'plain', 952: 'Not that any more', 960: RED}
        return {f'i{i}': {'issue': {'title': titles[r['issue']]}} for i, r in enumerate(L.held().values())}
    assert retry(1, fresh=lambda recs: L.read_pick(recs, gql=gql)) == [(TS, 960)]


def test_the_launch_reads_the_title():
    assert L.ITEM_Q.count('{state title ') == 2  # an issue, and a PR (a rework start)


@pytest.mark.parametrize('title, red', [
    (RED, True), ('main red - x', True), ('Main is red: x', True), ('Red main: x', True), ('main-red: x', True),
    ('Held launches: fast-track and main-red fixes go first', False), ('PRs merge onto a red main', False),
    ('Main reducer: x', False), ('Main red-hot path: x', False), ('Main red button is too big', False), ('', False), (None, False)])
def test_only_a_title_that_starts_with_main_red_is_a_main_red_fix(title, red):
    assert board.is_main_red(title) is red


# -- the Backlog pull and the held queue share the free starts ----------------------------------

def test_the_pull_leaves_the_one_free_start_to_a_held_fast_track_launch():
    hold(TS, 952, labels=['fast-track'])
    launched, res = pull(1, [issue(5)])
    assert launched == [] and res['ran'] and f'before {TS}#5' in res['note']
    assert retry(1) == [(TS, 952)]


def test_the_pull_still_fills_the_starts_that_the_held_launches_do_not_take():
    hold(TS, 952, labels=['fast-track'])
    assert pull(2, [issue(5), issue(6)])[0] == [(TS, 5)]


def test_a_fast_track_backlog_issue_goes_before_a_held_normal_launch():
    hold(TS, 5)
    assert pull(1, [issue(952, labels=['fast-track']), issue(960)])[0] == [(TS, 952)]


def test_a_main_red_backlog_issue_is_first_in_the_pull():
    recs = {str(n): {'id': str(n), 'fieldValueByName': {'name': board.BACKLOG}, 'content': {
        '__typename': 'Issue', 'number': n, 'state': 'OPEN', 'title': t, 'repository': {'nameWithOwner': TS}}}
        for n, t in ((5, 'plain'), (952, RED))}
    assert [i['number'] for i in M._backlog_rows(recs, B6, False)] == [952, 5]


def test_a_held_launch_that_waits_for_its_retry_time_takes_no_start():
    hold(TS, 952, labels=['fast-track'], not_before=9e12)
    assert pull(1, [issue(5)])[0] == [(TS, 5)]


def test_a_slow_track_issue_waits_for_every_held_launch():
    hold(TS, 900)
    assert pull(1, [issue(5, labels=['slow-track'])])[0] == []


def test_the_worker_cap_counts_a_held_launch_only_once(monkeypatch):
    monkeypatch.setattr(p6cap, 'LIVE_TARGET', 3)
    hold(TS, 952, labels=['fast-track'])
    assert pull(5, [issue(5), issue(6), issue(7)])[0] == [(TS, 5), (TS, 6)]


def test_the_same_number_in_two_repos_is_two_launches():
    hold(METH, 5, labels=['fast-track'])
    assert pull(1, [issue(5)])[0] == []
    assert pull(2, [issue(5)])[0] == [(TS, 5)]


def test_a_launch_held_while_the_backlog_is_read_counts():
    """Stale state: the held queue is read again right before the picks."""
    def backlog():
        hold(TS, 952, labels=['fast-track'])
        return [issue(5)]
    launched = []
    M.backlog_pull(B6, gql=None, live=lambda: 0, host=host(1), backlog=backlog, launch=launched.append)
    assert launched == []


def test_a_held_queue_that_cannot_be_read_pulls_nothing(monkeypatch):
    def boom(*a, **kw):
        raise OSError('gone')
    monkeypatch.setattr(L, 'held_waiting', boom)
    launched, res = pull(1, [issue(5)])
    assert launched == [] and not res['ran'] and 'held launches' in res['note']


# -- Codex on PR #963: the priority of a held launch is read again before it is compared --------

def gql_of(nodes, asked=None):
    """A fake gql for read_pick: nodes {number: node}, by the numbers in the query."""
    import re

    def gql(q):
        if asked is not None:
            asked.append(q)
        return {f'i{i}': {'issue': nodes.get(int(n))}
                for i, n in re.findall(r'i(\d+): repository.*?number:(\d+)', q)}
    return gql


FT = {'title': 'plain', 'labels': {'nodes': [{'name': 'fast-track'}]}}


def pull_fresh(starts, issues, gql):
    launched = []
    res = M.backlog_pull(B6, gql=gql, live=lambda: 0, host=host(starts), backlog=lambda: list(issues),
                         launch=lambda i: launched.append((i['repo'], i['number'])))
    return launched, res


@pytest.mark.parametrize('node', [FT, {'title': RED}])
@pytest.mark.parametrize('kind', [None, L.PR])
def test_the_pull_sees_a_label_or_title_changed_after_the_hold(node, kind):
    hold(TS, 952, kind=kind)
    launched, res = pull_fresh(1, [issue(5)], gql_of({952: node}))
    assert launched == [] and f'before {TS}#5' in res['note']


@pytest.mark.parametrize('label', ['fast-track', 'slow-track'])
def test_the_pull_sees_a_label_change_that_puts_the_held_launch_last(label):
    was, now = (['fast-track'], []) if label == 'fast-track' else ([], ['slow-track'])
    hold(TS, 4 if now else 952, labels=was)
    node = {'title': 'plain', 'labels': {'nodes': [{'name': x} for x in now]}}
    assert pull_fresh(1, [issue(5)], gql_of({952: node, 4: node}))[0] == [(TS, 5)]


def test_a_failed_read_in_the_pull_uses_the_kept_fields_and_says_so():
    def boom(q):
        raise RuntimeError('rate limited')
    hold(TS, 952, labels=['fast-track'])
    launched, res = pull_fresh(1, [issue(5)], boom)
    assert launched == [] and 'kept labels' in res['note']


def test_the_counts_are_read_after_the_held_labels():
    """Stale state: a worker that starts during the label read takes its slot."""
    workers = [0]

    def gql(q):
        workers[0] = p6cap.LIVE_TARGET
        return {}
    hold(TS, 952)
    launched = []
    M.backlog_pull(B6, gql=gql, live=lambda: workers[0], host=host(5), backlog=lambda: [issue(5)],
                   launch=launched.append)
    assert launched == []


def test_the_pull_reads_no_labels_with_nothing_held():
    asked = []
    assert pull_fresh(1, [issue(5)], gql_of({}, asked))[0] == [(TS, 5)] and asked == []


def test_the_drain_reads_a_held_pr_launch_again():
    hold(TS, 10, at=1.0)
    hold(TS, 40, at=2.0, kind=L.PR, brief='/b.md')
    asked = []
    gql = gql_of({10: {'title': 'plain'}, 40: FT}, asked)
    assert retry(1, fresh=lambda recs: L.read_pick(recs, gql=gql)) == [(TS, 40)]
    assert 'issue:issue(number:10)' in asked[0] and 'issue:pullRequest(number:40)' in asked[1]


def test_a_failed_pr_read_keeps_the_read_of_the_issues():
    def gql(q):
        if 'pullRequest' in q:
            raise RuntimeError('gone')
        return gql_of({10: FT})(q)
    hold(TS, 10)
    hold(TS, 40, kind=L.PR)
    got = L.read_pick(list(L.held().items()), gql=gql)
    assert set(got) == {f'{TS}#10'} and got[f'{TS}#10']['ft']
