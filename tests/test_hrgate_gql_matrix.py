"""tangentswarm #713: the `blocked` reads with a gql whose first parameter is named q.

hr-gate defines `def gql(q, **v)`, and the sanity check passes that gql to
blocked.label_findings. blocked.search_all passed the search string as q=..., so each sanity run
raised "gql() got multiple values for argument 'q'". The search variable is now $search, and the
readysweep wrappers take q positional-only. The rows run on both boards. No network."""
import pytest

from tangentswarm import blocked as B, readysweep
from test_blocked import Hub, PTW, TS, _opens


def hr_gate_style(hub):
    """The signature of ~/bin/hr-gate's gql: q is NOT positional-only."""
    def gql(q, **v):
        return hub.gql(q, **v)
    return gql


# (board repo: Project 4 / Project 6, the `blocked` items, the rule rows the sanity check expects)
STATE_MATRIX = [
    (PTW, (), []),
    (PTW, ((920, 'PullRequest'),), [(B.RULE_PR, PTW, 920)]),
    (TS, (), []),
    (TS, ((920, 'PullRequest'),), [(B.RULE_PR, TS, 920)]),
]


@pytest.mark.parametrize('repo,items,want', STATE_MATRIX)
def test_label_findings_with_the_hr_gate_gql(repo, items, want):
    h = Hub()
    for n, kind in items:
        h.add(repo, n, kind=kind, labels=['blocked'])
    rows = B.label_findings(hr_gate_style(h), repos=[repo], open_of=_opens(h))
    assert [(r['rule'], r['repo'], r['n']) for r in rows] == want
    assert f'repo:{repo}' in h.search


@pytest.mark.parametrize('repo', [PTW, TS])
def test_the_blocked_sweep_with_the_hr_gate_gql(repo):
    h = Hub()
    assert B.sweep(gql=hr_gate_style(h), sh=h.sh, repos=[repo], wake=lambda *a, **k: None) == []
    assert f'repo:{repo}' in h.search


def test_search_all_does_not_pass_q():
    seen = []

    def gql(q, **v):
        seen.append(v)
        return {'search': {'nodes': []}}
    assert B.search_all(gql, B.LABELED_Q, 'is:open label:blocked') == []
    assert seen == [{'search': 'is:open label:blocked'}]


@pytest.mark.parametrize('query', [B.SEARCH_Q, B.LABELED_Q])
def test_the_search_queries_have_no_variable_named_q(query):
    assert '$q:' not in query and '$q,' not in query and '$q)' not in query
    assert '$search:String!' in query


@pytest.mark.parametrize('cls', [readysweep.Sweep, readysweep.Backfill])
def test_the_readysweep_wrappers_take_a_variable_named_q(cls):
    seen = []
    w = cls.__new__(cls)
    w._gql = lambda q, /, **v: seen.append((q, v)) or {}
    assert w.gql('query($q:String!){x}', q='is:open') == {}
    assert seen == [('query($q:String!){x}', {'q': 'is:open'})]
