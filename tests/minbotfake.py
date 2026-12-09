"""tangentswarm #154: a fake advance.codex_details read for the shared MinBot check.

The codex_reads fixture that uses it lives in conftest.py. A test module turns it on with
pytestmark = pytest.mark.usefixtures('codex_reads'). No test module imports a fixture by
name from another test module: that import line is where merges conflict."""

CODEX_BOT = {'login': 'chatgpt-codex-connector[bot]'}


def codex_read(n, head=None, **kw):
    """advance.codex_details of PR n: Codex clean on its head (the pulled f'{n:040d}')."""
    head = head or f'{n:040d}'
    d = {'number': n, 'isDraft': False, 'headRefOid': head, 'mergeable': 'MERGEABLE', 'body': '',
         'comments': {'nodes': [{'author': CODEX_BOT, 'body': f"Didn't find any major issues. Reviewed commit `{head[:10]}`"}]},
         'reviews': {'nodes': []}, 'reviewThreads': {'nodes': []},
         'closingIssuesReferences': {'nodes': [{'number': 900 + n}]}}  # tangentswarm #467: it closes an issue
    d.update(kw)
    return d
