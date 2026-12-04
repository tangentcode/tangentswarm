"""Fake Codex reads for the tests: the Codex bot login and a clean advance.codex_details answer.

The codex_reads fixture that uses them lives in conftest.py (tangentswarm #174): a fixture that
two test modules need is shared there, never imported by name from another test module.
"""

CODEX_BOT = {'login': 'chatgpt-codex-connector[bot]'}


def codex_read(n, head=None, **kw):
    """advance.codex_details of PR n: Codex clean on its head (the pulled f'{n:040d}')."""
    head = head or f'{n:040d}'
    d = {'number': n, 'isDraft': False, 'headRefOid': head, 'mergeable': 'MERGEABLE', 'body': '',
         'comments': {'nodes': [{'author': CODEX_BOT, 'body': f"Didn't find any major issues. Reviewed commit `{head[:10]}`"}]},
         'reviews': {'nodes': []}, 'reviewThreads': {'nodes': []}, 'closingIssuesReferences': {'nodes': []}}
    d.update(kw)
    return d
