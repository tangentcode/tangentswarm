// The issues that a PR card closes (tangentswarm #629, the Table view): "owner/repo#n" for each
// node of closingIssuesReferences. A node with no repository is an issue of the PR's own repo.
// The same shape comes from the board query of server.mts and from the Project 4 snapshot
// (tangentswarm/boardcache.py).

type Node = { number?: unknown; repository?: { nameWithOwner?: unknown } | null } | null;
type Content = {
  __typename?: string;
  repository?: { nameWithOwner?: unknown } | null;
  closingIssuesReferences?: { nodes?: Node[] | null } | null;
};

export function closesOf(c: Content | null | undefined): string[] {
  if (!c || c.__typename !== 'PullRequest') return [];
  const own = typeof c.repository?.nameWithOwner === 'string' ? c.repository.nameWithOwner : '';
  const out: string[] = [];
  for (const n of c.closingIssuesReferences?.nodes || []) {
    if (!n || !Number.isInteger(n.number)) continue;
    const repo = typeof n.repository?.nameWithOwner === 'string' ? n.repository.nameWithOwner : own;
    if (!repo) continue;
    const key = `${repo}#${n.number}`;
    if (!out.includes(key)) out.push(key);
  }
  return out;
}
