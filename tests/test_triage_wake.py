"""tangentswarm #616 (platform #930, #903): a new issue in Triage without the human-review label
wakes its board's manager bot to triage it. Before, only a comment on an existing issue woke
anyone, so a new issue sat in Triage until a hand approval or the 24-hour sitting scan.

Classes checked (AGENTS.md): 1 (the issue and its card are read again before the wake),
3 (a failed POST marks nothing, so the next event tries again), 4 (the once-key names the repo)
and 5 (the issue event and the board event of one issue wake the bot once)."""
import pytest

from tangentswarm import alerts, board, webhook as W

P4 = W.REPO
P6 = 'tangentcode/tangentswarm'


def b6():
    return board.for_repo(P6)


def added(b, to=board.TRIAGE, frm=None, kind='Issue', field=None):
    """A projects_v2_item Status edit; frm None: the card was added to the board in to."""
    return {'action': 'edited', 'sender': {'login': 'someone'},
            'projects_v2_item': {'content_node_id': 'I_x', 'project_node_id': b.id, 'content_type': kind},
            'changes': {'field_value': {'field_node_id': field or b.status_field,
                                        'from': {'id': b.option[frm], 'name': frm} if frm else None,
                                        'to': {'id': b.option[to], 'name': to}}}}


class Ex(W.Executor):
    """An executor with a fake issue read, a fake card read and a fake bot POST."""
    def __init__(self, gh, posts, post_ok=True):
        super().__init__(g={'gql': gh.gql, 'project_id': lambda: 'P', 'STATUS_FIELD': 'F'},
                         sh=gh.sh, wake_post=lambda payload: self.wakes.append(payload))
        self.gh, self.wakes = gh, []
        self.grace_sleep = lambda s: None
        self.triage_tell = lambda *a, **kw: alerts.tell_methbot(
            *a, post=lambda p: posts.append(p) or post_ok, **kw)

    def card(self, n):
        return self.gh.cards.get((self.repo, n), (None, None))

    def card_direct(self, n, repo=None):
        return self.gh.cards.get((repo or self.repo, n), (None, None))

    def pr_of(self, node):
        repo, n, kind = self.gh.nodes[node]
        self.repo, self.node_kind = repo, kind
        self.board_ = board.for_repo(repo)
        return n


class Gh:
    """The issues and cards of a fake GitHub. move: what the card holds after the Triage move."""
    def __init__(self):
        self.issues, self.cards, self.nodes, self.calls = {}, {}, {}, []

    def issue(self, repo, n, labels=(), state='OPEN', col=None):
        self.issues[(repo, n)] = {'state': state, 'labels': {'nodes': [{'name': x} for x in labels]}}
        if col:
            self.cards[(repo, n)] = ('ITEM', col)
        self.nodes['I_x'] = (repo, n, 'Issue')

    def gql(self, q, **v):
        if q == W.TRIAGE_ISSUE_Q:
            return {'repository': {'issue': self.issues.get((f"{v['owner']}/{v['name']}", v['n']))}}
        raise AssertionError(f'unexpected query {q[:80]}')

    def sh(self, argv):
        self.calls.append(argv)
        if argv[:3] == ['gh', 'project', 'item-add']:
            return '{"id": "NEW"}'
        if argv[:3] == ['gh', 'project', 'item-edit']:  # the move to Triage
            n = next(k for k, v in self.nodes.items())
            repo, num, _ = self.nodes[n]
            self.cards[(repo, num)] = ('NEW', board.TRIAGE)
        return ''


def opened(repo, n):
    return W.Action('card', n, args=dict(what='issue', repo=repo))


# -- classify -----------------------------------------------------------------------------

def test_a_new_issue_event_is_a_card_action_and_a_board_add_into_triage_is_a_triage_action():
    assert [a.kind for a in W.classify('issues', {'action': 'opened', 'repository': {'full_name': P4},
                                                   'issue': {'number': 930}})] == ['card']
    for b in (board.DEFAULT, b6()):
        acts = W.project_move(added(b))
        assert [a.kind for a in acts if a.kind == 'triage'] == ['triage']
        t = next(a for a in acts if a.kind == 'triage')
        assert t.args == {'node': 'I_x', 'board': b.number}


@pytest.mark.parametrize('payload', [
    added(board.DEFAULT, frm=board.BACKLOG),                  # a move back to Triage: not a new card
    added(board.DEFAULT, to=board.BACKLOG),                   # added in Backlog: the fill's
    added(board.DEFAULT, kind='PullRequest'),                 # a PR card
    added(board.DEFAULT, kind='DraftIssue'),                  # a draft issue has no repo
    added(board.DEFAULT, field='PVTSSF_other'),               # another field
])
def test_no_triage_action_for_other_card_events(payload):
    assert 'triage' not in [a.kind for a in W.project_move(payload)]


# -- the wake -------------------------------------------------------------------------------

@pytest.mark.parametrize('repo, name', [(P4, 'minbot'), (P6, 'MethBot')])
def test_a_new_untagged_issue_moved_to_triage_wakes_the_board_manager(repo, name, monkeypatch):
    monkeypatch.setattr(W, 'NEW_ISSUE_GRACE', 0)
    gh, posts = Gh(), []
    gh.issue(repo, 930, labels=('fast-track',))
    ex = Ex(gh, posts)
    ex.run(opened(repo, 930))
    assert ex.errors == [] and ex.wakes == []
    assert [(p['kind'], p['repo'], p['pr'], p['issue']) for p in posts] == [('triage', repo, 930, 930)]
    assert 'Triage' in posts[0]['reason'] and f'{repo}/issues/930' in posts[0]['reason']
    assert any(f'{name} woken to triage it' in d for d in ex.done)
    assert posts[0]['reason'].endswith(W.NOTE_RULE) and W.NOTE_MARK in W.NOTE_RULE  # tangentswarm #1024


@pytest.mark.parametrize('col', [board.TRIAGE, board.BACKLOG])
def test_a_card_a_bot_filed_already_wakes_only_in_triage(col):
    gh, posts = Gh(), []
    gh.issue(P4, 931, col=col)
    ex = Ex(gh, posts)
    ex.run(opened(P4, 931))
    assert len(posts) == (1 if col == board.TRIAGE else 0) and ex.wakes == [] and ex.errors == []


def test_a_card_added_to_the_board_in_triage_wakes_the_manager():
    gh, posts = Gh(), []
    gh.issue(P6, 77, col=board.TRIAGE)
    ex = Ex(gh, posts)
    for a in W.project_move(added(b6())):
        if a.kind == 'triage':
            ex.run(a)
    assert [(p['repo'], p['pr']) for p in posts] == [(P6, 77)] and ex.errors == []


@pytest.mark.parametrize('labels, state, col, why', [
    (('human-review',), 'OPEN', board.TRIAGE, 'human-review issue'),
    ((), 'CLOSED', board.TRIAGE, 'not open'),
    ((), 'OPEN', board.BACKLOG, 'the card is in'),             # approved before the wake (class 1)
])
def test_no_manager_wake_for_a_tagged_closed_or_moved_issue(labels, state, col, why):
    gh, posts = Gh(), []
    gh.issue(P4, 903, labels=labels, state=state, col=col)
    ex = Ex(gh, posts)
    ex.triage_wake(903, 'opened')
    assert posts == [] and ex.wakes == [] and any(why in d for d in ex.done)


def test_the_card_is_read_again_right_before_the_wake():
    """Class 1: the event saw Triage, but the manager approved the card before the wake."""
    gh, posts = Gh(), []
    gh.issue(P4, 904, col=board.TRIAGE)
    ex = Ex(gh, posts)
    gh.cards[(P4, 904)] = ('ITEM', board.BACKLOG)
    ex.run(W.Action('triage', 0, args=dict(node='I_x', board=board.DEFAULT.number)))
    assert posts == [] and ex.wakes == []


def test_the_issue_event_and_the_board_event_wake_the_manager_once(monkeypatch):
    """Class 5: the opened event and the card's add (and a redelivery) are one wake."""
    monkeypatch.setattr(W, 'NEW_ISSUE_GRACE', 0)
    gh, posts = Gh(), []
    gh.issue(P4, 905)
    Ex(gh, posts).run(opened(P4, 905))
    Ex(gh, posts).run(W.Action('triage', 0, args=dict(node='I_x', board=board.DEFAULT.number)))
    Ex(gh, posts).run(opened(P4, 905))
    assert len(posts) == 1


def test_a_failed_post_marks_nothing_and_swarmbot_gets_the_handoff():
    """Class 3: no wake is recorded as sent; the next event tries the bot again."""
    gh, posts = Gh(), []
    gh.issue(P4, 906, col=board.TRIAGE)
    ex = Ex(gh, posts, post_ok=False)
    ex.triage_wake(906, 'opened')
    assert len(posts) == 1 and len(ex.wakes) == 1 and ex.wakes[0]['why'].startswith('TRIAGE handoff')
    assert 'POST to minbot failed' in ex.wakes[0]['why']
    ex2 = Ex(gh, posts)
    ex2.triage_wake(906, 'opened')
    assert len(posts) == 2 and ex2.wakes == [] and any('woken to triage it' in d for d in ex2.done)


def test_the_same_issue_number_in_two_repos_wakes_twice():
    """Class 4: the once-key names the repo."""
    gh, posts = Gh(), []
    gh.issue(P4, 42, col=board.TRIAGE)
    gh.issue(P6, 42, col=board.TRIAGE)
    for repo in (P4, P6):
        ex = Ex(gh, posts)
        ex.repo, ex.board_ = repo, board.for_repo(repo)
        ex.triage_wake(42, 'opened')
    assert [(p['repo'], p['pr']) for p in posts] == [(P4, 42), (P6, 42)]


def test_a_board_with_no_manager_bot_hands_off_to_swarmbot(monkeypatch):
    monkeypatch.setattr(alerts, 'exception_bot', lambda repo: None)
    gh, posts = Gh(), []
    gh.issue(P4, 907, col=board.TRIAGE)
    ex = Ex(gh, posts)
    ex.triage_wake(907, 'opened')
    assert posts == [] and len(ex.wakes) == 1 and 'no board manager bot' in ex.wakes[0]['why']


def test_an_unreadable_issue_wakes_nobody():
    gh, posts = Gh(), []
    ex = Ex(gh, posts)
    ex.triage_wake(908, 'opened')
    assert posts == [] and ex.wakes == [] and any('cannot be read' in d for d in ex.done)


def test_the_triage_kind_needs_a_reason_and_is_sent_once_per_repo_and_issue():
    posts = []
    post = lambda p: posts.append(p) or True  # noqa: E731
    bot = {'name': 'b', 'url_file': None}
    assert alerts.tell_methbot('triage', P4, 1, reason='', post=post, bot=bot) == 'triage needs the reason'
    assert alerts.tell_methbot('triage', P4, 1, reason='r', post=post, bot=bot) is True
    assert alerts.tell_methbot('triage', P4, 1, reason='r', post=post, bot=bot) == 'already sent'
    assert len(posts) == 1 and 'head' not in posts[0]
