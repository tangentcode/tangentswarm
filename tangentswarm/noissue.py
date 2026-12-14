"""tangentswarm #576: the PRs that need no closing issue.

A Dependabot bump has no issue: nobody filed one, and Dependabot writes the PR body again on
each rebase, so a closing line that somebody adds does not stay. Such a PR passes the
closing-link check (readymerge.closing_problem) with no closing issue. Every other step is
the normal flow: CI, the Codex round, the MinBot review and the merge script. A reader of the
closing issues (the blocked-by check, unblock-on-merge, the Backlog pick) gets an empty list
for it: nothing to block and nothing to unblock.

The author decides, never the title, the branch name or a label (anybody can set those).
GitHub gives the same account three names: `dependabot[bot]` (REST), `app/dependabot` (the gh
CLI) and `dependabot` with __typename Bot (GraphQL author{__typename login}). The bare login
counts only with __typename Bot.
"""
AUTHOR_FIELD = 'author{__typename login}'
LOGINS = ('dependabot[bot]', 'app/dependabot')
BOT_LOGIN = 'dependabot'
# the line of a worker brief that stands where the closing-link rule stands for other PRs
BRIEF_RULE = ("This is a Dependabot PR: it needs no closing link (tangentswarm #576). Do not add an issue "
              "or a closing line to the PR body: Dependabot writes the body again on a rebase.")


def exempt_author(author):
    """True when author (a GraphQL or REST author node, or a login) is Dependabot."""
    if isinstance(author, str):
        author = {'login': author}
    if not isinstance(author, dict):
        return False
    login = author.get('login')
    if not isinstance(login, str):
        return False
    login = login.lower()
    return login in LOGINS or (login == BOT_LOGIN and author.get('__typename') == 'Bot')


def exempt(pr):
    """True when PR read pr needs no closing issue (its author is Dependabot). A read without
    the author field is not exempt: the caller reads the author, or the normal rule holds."""
    return isinstance(pr, dict) and exempt_author(pr.get('author'))
