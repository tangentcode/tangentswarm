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

// The open PRs that close an issue card (tangentswarm #631): closedByPullRequestsReferences of
// the issue. It links a PR that is on no loaded board, or whose own closingIssuesReferences is
// not in the cache. Each is {ref: "owner/repo#n", title, url, draft}.
type PrNode = {
  number?: unknown; title?: unknown; url?: unknown; isDraft?: unknown;
  repository?: { nameWithOwner?: unknown } | null;
} | null;
type IssueContent = {
  __typename?: string;
  closedByPullRequestsReferences?: { nodes?: PrNode[] | null } | null;
};
export type ClosedBy = { ref: string; title: string; url: string; draft: boolean };

export function closedByOf(c: IssueContent | null | undefined): ClosedBy[] {
  if (!c || c.__typename !== 'Issue') return [];
  const out: ClosedBy[] = [];
  for (const n of c.closedByPullRequestsReferences?.nodes || []) {
    if (!n || !Number.isInteger(n.number)) continue;
    const repo = typeof n.repository?.nameWithOwner === 'string' ? n.repository.nameWithOwner : '';
    if (!repo) continue;
    const ref = `${repo}#${n.number}`;
    if (out.some((x) => x.ref === ref)) continue;
    const url = typeof n.url === 'string' && /^https:\/\/github\.com\//.test(n.url) ? n.url : '';
    out.push({ ref, title: typeof n.title === 'string' ? n.title : '', url, draft: n.isDraft === true });
  }
  return out;
}
