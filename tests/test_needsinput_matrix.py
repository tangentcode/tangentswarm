"""The state matrix of the Needs Input routing (tangentswarm #187, the #243 rule: watchdog.py
changed). Each row runs the real watchdog needs_input_pass on a board snapshot, through the
real needsinput.route and read_question, with a fake GraphQL read, owner POST and alert.
No network.

Cells the change cannot reach: the head of Ready (unlabeled or human-review), Staging and
Human Review fill (the pass reads only the Needs Input column), and the Project 4 / 6 staging
flags (the pass reads only the platform board's cards)."""
import pytest

from tangentswarm import alerts, board, boardcache, needsinput as NI, stophook, watchdog as WD

P, P6 = boardcache.REPO, 'tangentcode/tangentswarm'
BOT = {'name': 'MinBot', 'board': None, 'url_file': None, 'key_file': None, 'default': False}


def item(n, col, repo=P, kind='PullRequest'):
    return {'content': {'__typename': kind, 'repository': {'nameWithOwner': repo}, 'state': 'OPEN', 'number': n,
                        'title': f'T{n}'},
            'fieldValueByName': {'name': col}}


def snap(*items):
    return {'prs': [i for i in items if i['content']['__typename'] == 'PullRequest'],
            'issues': [i for i in items if i['content']['__typename'] == 'Issue']}


def comment(body, at, login='tangentstorm'):
    return {'id': f'C-{at}', 'author': {'login': login}, 'body': body, 'createdAt': at}


class World:
    def __init__(self, monkeypatch, owner, asked, answered):
        self.posts, self.alerts, self.t = [], [], 1_765_000_000.0
        self.asked, self.answered = asked, answered
        monkeypatch.setattr(NI, 'owner', lambda repo: BOT if owner else None)
        monkeypatch.setattr(alerts, 'bot_post', lambda payload, bot: self.posts.append(payload) or True)
        monkeypatch.setattr(NI, 'clock', lambda: self.t)
        self.wd = WD.Watchdog.__new__(WD.Watchdog)
        self.wd.dry, self.wd.st, self.wd._g = False, alerts.state(), {'gql': self.gql}
        self.wd.alert = lambda text, key, pr=None, st=None: self.alerts.append(text) or True

    def gql(self, q, owner, name, n):
        from datetime import datetime, timezone
        iso = lambda t: datetime.fromtimestamp(t, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')  # noqa: E731
        cs = []
        if self.asked:
            cs.append(comment(stophook.QUESTION_MARK + f'\nQuestion on #{n}?', iso(self.t - 5)))
        if self.answered:
            cs.append(comment('Red.', iso(self.t), login='minbot[bot]'))
        node = {'__typename': 'PullRequest', 'comments': {'nodes': cs},
                'closingIssuesReferences': {'nodes': [{'number': 40, 'comments': {'nodes': []}}]}}
        return {'repository': {'issueOrPullRequest': node}}

    def pass_(self, s):
        return self.wd.needs_input_pass(s)


NI_ = board.NEEDS_INPUT


# cell: (the cards on the board, owner bot set, question comment posted, answered at 15 min)
#   -> (owner wakes, escalations)
@pytest.mark.parametrize('cell, items, owner, asked, answered, wakes, escalations', [
    ('Needs Input empty', [item(1, board.IN_PROGRESS)], True, True, False, 0, 0),
    ('Needs Input partly full: one card', [item(7, NI_), item(1, board.IN_PROGRESS)], True, True, False, 1, 1),
    ('Needs Input full: three cards', [item(7, NI_), item(8, NI_), item(9, NI_)], True, True, False, 3, 3),
    ('an issue card in Needs Input', [item(7, NI_, kind='Issue')], True, True, False, 1, 1),
    ('a card in Ready, not Needs Input', [item(7, board.READY)], True, True, False, 0, 0),
    ('a card in Auto Review', [item(7, board.AUTO_REVIEW)], True, True, False, 0, 0),
    ('Project 6 card in Needs Input (not this board)', [item(7, NI_, repo=P6)], True, True, False, 0, 0),
    ('owner bot off (no config)', [item(7, NI_)], False, True, False, 0, 1),
    ('no question comment yet, then the wait ends', [item(7, NI_)], True, False, False, 1, 1),
    ('answered before 15 min', [item(7, NI_)], True, True, True, 1, 0),
])
def test_needs_input_routing_matrix(monkeypatch, cell, items, owner, asked, answered, wakes, escalations):
    w = World(monkeypatch, owner, asked, False)
    w.pass_(snap())                               # the first look: an empty column
    w.pass_(snap(*items))
    w.t += NI.TEXT_WAIT
    w.pass_(snap(*items))
    assert len(w.posts) == wakes, cell
    assert all(p['priority'] == 'high' and p['repo'] == P for p in w.posts), cell
    if asked:
        assert all(p['question'].startswith('Question on #') for p in w.posts), cell
    w.answered = answered
    w.t += NI.ESCALATE_AFTER
    w.pass_(snap(*items))
    w.t += 3600
    w.pass_(snap(*items))
    pings = [a for a in w.alerts if a.startswith('Needs Input: #')]  # the entry ping of #40, unchanged
    assert len(pings) == sum(1 for i in items if i['content']['repository']['nameWithOwner'] == P
                             and i['fieldValueByName']['name'] == NI_), cell
    who = 'For Michal' if owner else 'For minbot'  # tangentswarm #909: with no wake URL it goes to minbot by swarmbot
    assert len([a for a in w.alerts if a.startswith(who)]) == escalations, cell
    assert len(w.alerts) == len(pings) + escalations, cell


@pytest.mark.parametrize('cell, dry', [('dry run', True), ('live run', False)])
def test_dry_run_flag_matrix(monkeypatch, cell, dry):
    w = World(monkeypatch, True, True, False)
    w.wd.dry = dry
    w.pass_(snap())
    w.pass_(snap(item(7, NI_)))
    assert len(w.posts) == (0 if dry else 1), cell
