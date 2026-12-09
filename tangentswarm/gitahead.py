"""Count the commits of a worktree that are not pushed (tangentswarm #451).

`git rev-list --count @{u}..HEAD` also counts every main commit that a local merge of
origin/main brought in. Those commits are already on origin/main, so they are not unpushed
work (platform #835 showed "83 unpushed" when about 3 were). Count only the commits that are
on neither the upstream branch nor origin/main. Local refs only: no fetch, no network.
"""

MAIN_REF = 'refs/remotes/origin/main'


def unpushed_args(main_ref=MAIN_REF):
    """git args that print the number of HEAD commits on neither @{u} nor main_ref.

    The command still fails when the branch has no upstream (@{u} cannot resolve), so callers
    keep their "no upstream" result. A missing main_ref is ignored (--ignore-missing): the
    count is then the plain @{u}..HEAD count."""
    return ('rev-list', '--count', '--ignore-missing', 'HEAD', '--not', '@{u}', main_ref)
