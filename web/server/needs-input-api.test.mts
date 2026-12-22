// @vitest-environment node
// tangentswarm #832: the checks of a reply request (needs-input-api.mts). The login, origin and
// content type checks are refuseWrite (merge-queue-api.test.mts).
import {describe, expect, it} from 'vitest'
import {readFileSync} from 'node:fs'
import {NIR_MAX_TEXT, NIR_TIMEOUT_MS, replyInput} from './needs-input-api.mts'

const ok = {repo: 'tangentcode/platform', pr: 1081, question_at: '2026-12-22T10:00:00.000Z', text: 'Take B.', id: '11111111-2222-4333-8444-555555555555'}
const ask = (v: object) => replyInput(JSON.stringify({...ok, ...v}))

describe('replyInput', () => {
  it('a PR and an issue', () => {
    expect(ask({})).toEqual({ref: 'tangentcode/platform#1081', json: JSON.stringify(ok)})
    const r = ask({pr: undefined, issue: 12, to: 'Backlog', extra: 'x'}) as {ref: string; json: string}
    expect(r.ref).toBe('tangentcode/platform#12')
    expect(JSON.parse(r.json)).toEqual({repo: ok.repo, issue: 12, question_at: ok.question_at, text: ok.text, id: ok.id, to: 'Backlog'})
  })
  it.each([
    ['a bad repo', {repo: '../x'}], ['no number', {pr: undefined}], ['a text number', {pr: '7'}], ['zero', {pr: 0}],
    ['both kinds', {issue: 3}], ['empty text', {text: ' \n'}], ['no text', {text: undefined}],
    ['a long text', {text: 'x'.repeat(NIR_MAX_TEXT + 1)}], ['a bad id', {id: 'abc'}], ['a bad time', {question_at: 'soon'}],
    ['a column on a PR', {to: 'Backlog'}], ['a column that is no text', {pr: undefined, issue: 3, to: 7}],
  ])('refuses %s', (_, v) => {
    expect(ask(v)).toMatchObject({status: 400})
  })
  it('refuses what is not a JSON object', () => {
    for (const t of ['{', '[]', 'null', '7']) expect(replyInput(t)).toMatchObject({status: 400})
  })
  it('agrees with the script: the text cap, and a run ends before its claim does', () => {
    const py = readFileSync(new URL('./needs_input_reply.py', import.meta.url), 'utf8')
    const num = (name: string) => Number(new RegExp(`^${name} = (\\d+)`, 'm').exec(py)![1])
    expect(num('MAX_TEXT')).toBe(NIR_MAX_TEXT)
    expect(NIR_TIMEOUT_MS).toBeLessThan(num('CLAIM_S') * 1000)
  })
})
