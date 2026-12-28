// @vitest-environment node
// tangentswarm #896: the transcript that /status/api/transcript reads for a window or parked row.
import {describe, expect, it} from 'vitest'
import {projectName, transcriptRef} from './transcript-ref.mts'

const SID = '0123abcd-0123-4567-89ab-0123456789ab'
const OLD = '11111111-0123-4567-89ab-0123456789ab'

describe('transcriptRef', () => {
  it('reads the transcript that the snapshot offers, not the sub-directory of the shell', () => {
    expect(transcriptRef({worktree: '/v/x/web', transcript_cwd: '/v/x', transcript_session: SID}))
      .toEqual({worktree: '/v/x', session: SID})
    expect(transcriptRef({worktree: '/v/x', session: OLD, transcript_cwd: '/v/x', transcript_session: SID}).session).toBe(SID)
  })

  it('falls back to the worktree and the recorded session', () => {
    expect(transcriptRef({worktree: '/v/x', session: OLD})).toEqual({worktree: '/v/x', session: OLD})
    expect(transcriptRef({worktree: '/v/x', transcript_cwd: '', transcript_session: ''})).toEqual({worktree: '/v/x', session: ''})
    expect(transcriptRef({})).toEqual({worktree: '', session: ''})
  })
})

describe('projectName', () => {
  it('names the project directory as Claude does, also for "_"', () => {
    expect(projectName('/home/u/ver/platform.min48-storage_plans')).toBe('-home-u-ver-platform-min48-storage-plans')
  })
})
