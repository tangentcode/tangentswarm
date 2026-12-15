// @vitest-environment node
// tangentswarm #629: the issues a PR card closes, for the Table view.
import {describe, expect, it} from 'vitest'
import {closesOf} from './card-closes.mts'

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
