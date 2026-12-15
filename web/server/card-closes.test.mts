// @vitest-environment node
// tangentswarm #629: the issues a PR card closes, for the Table view.
import {readFileSync} from 'node:fs'
import {describe, expect, it} from 'vitest'
import {closedByOf, closesOf} from './card-closes.mts'

describe('closesOf', () => {
  it('lists owner/repo#n for each closing issue of a PR', () => {
    expect(closesOf({__typename: 'PullRequest', repository: {nameWithOwner: 'o/a'},
      closingIssuesReferences: {nodes: [{number: 5, repository: {nameWithOwner: 'o/a'}}, {number: 7, repository: {nameWithOwner: 'o/b'}}]}}))
      .toEqual(['o/a#5', 'o/b#7'])
  })

  it('uses the PR repo for a node with no repository, and drops bad and duplicate nodes', () => {
    expect(closesOf({__typename: 'PullRequest', repository: {nameWithOwner: 'o/a'},
      closingIssuesReferences: {nodes: [{number: 5}, null, {number: 'x'}, {number: 5, repository: {nameWithOwner: 'o/a'}}]}}))
      .toEqual(['o/a#5'])
  })

  it('gives an issue, a draft item, or a PR with no references an empty list', () => {
    expect(closesOf({__typename: 'Issue'})).toEqual([])
    expect(closesOf({__typename: 'DraftIssue'})).toEqual([])
    expect(closesOf({__typename: 'PullRequest', repository: {nameWithOwner: 'o/a'}})).toEqual([])
    expect(closesOf(null)).toEqual([])
  })
})

// tangentswarm #631: the open PRs that close an issue, from the issue side.
describe('closedByOf', () => {
  it('lists each closing PR of an issue with its ref, title, url and draft flag', () => {
    expect(closedByOf({__typename: 'Issue', closedByPullRequestsReferences: {nodes: [
      {number: 9, title: 't', url: 'https://github.com/o/b/pull/9', isDraft: true, repository: {nameWithOwner: 'o/b'}},
    ]}})).toEqual([{ref: 'o/b#9', title: 't', url: 'https://github.com/o/b/pull/9', draft: true}])
  })

  it('drops bad, duplicate and repo-less nodes, and a url that is not on github.com', () => {
    expect(closedByOf({__typename: 'Issue', closedByPullRequestsReferences: {nodes: [
      null, {number: 'x', repository: {nameWithOwner: 'o/b'}}, {number: 3},
      {number: 4, url: 'javascript:x', repository: {nameWithOwner: 'o/b'}},
      {number: 4, repository: {nameWithOwner: 'o/b'}},
    ]}})).toEqual([{ref: 'o/b#4', title: '', url: '', draft: false}])
  })

  it('gives a PR, a draft item or an issue with no references an empty list', () => {
    expect(closedByOf({__typename: 'PullRequest'})).toEqual([])
    expect(closedByOf({__typename: 'DraftIssue'})).toEqual([])
    expect(closedByOf({__typename: 'Issue'})).toEqual([])
    expect(closedByOf(null)).toEqual([])
  })

  it('is asked for in the board query, with the dates of the Table view', () => {
    const src = readFileSync(new URL('./server.mts', import.meta.url), 'utf8')
    const q = src.slice(src.indexOf('const BOARD_Q'), src.indexOf('`;', src.indexOf('const BOARD_Q')))
    expect(q).toMatch(/closedByPullRequestsReferences\(first:5, includeClosedPrs:false\)/)
    for (const f of ['createdAt', 'updatedAt', 'closedAt', 'mergedAt']) expect(q, f).toContain(f)
    expect(q).toMatch(/nodes\{id updatedAt/)   // the item time: its last move
  })
})
