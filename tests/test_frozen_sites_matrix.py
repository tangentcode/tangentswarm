"""tangentswarm #1055, the state matrix of Promoter.deploy_lag with [staging] frozen_sites.

The check reads the served .deploy-sha files and origin work. It reads no column, no label, no
board and no feature flag, so the reachable cells are: each site frozen or not, and behind or not.
"""
import itertools
import subprocess

import pytest

from tangentswarm import promoted as P

W, OLD = 'w' * 40, 'o' * 40
KEYS = ('ceo', 'ptw')
SUBSETS = [(), ('ceo',), ('ptw',), ('ceo', 'ptw')]
STATE_MATRIX = [(frozen, behind, [k for k in behind if k not in frozen])
                for frozen, behind in itertools.product(SUBSETS, SUBSETS)]


@pytest.mark.parametrize('frozen,behind,named', STATE_MATRIX)
def test_only_an_unfrozen_site_that_is_behind_wakes(cfg, frozen, behind, named):
    cfg('[staging]\nsites = { ceo = "ceo.example", ptw = "ptw.example" }\n'
        f'frozen_sites = [{", ".join(chr(34) + k + chr(34) for k in frozen)}]\n')
    p = P.Promoter(g={
        'origin_url': lambda: 'url',
        'sh': lambda *a, check=True: subprocess.CompletedProcess(a, 0, f'{W}\trefs/heads/work\n', ''),
        'served_all': lambda: [(k, f'{k}.example', OLD if k in behind else W, None) for k in KEYS]})
    wakes = []

    def wake(n, why, key=None, source=''):
        wakes.append(why)
        return 'woke'
    p.deploy_lag(now=1000, wake=wake)
    got = p.deploy_lag(now=1000 + P.DEPLOY_LAG + P.LAG_EVERY, wake=wake)
    assert [k for k, _, _ in got] == named
    assert len(wakes) == bool(named)
    assert [k for k in KEYS if wakes and f'{k}.example' in wakes[0]] == named
