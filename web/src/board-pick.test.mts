// @vitest-environment node
// tangentswarm #637: Ctrl-click (Cmd-click) on the board tabs picks many boards.
import {describe, expect, it} from 'vitest'
import {ALL_PICK, asPick, clickPick, normalizePick, pickHas, readPickParam, startPick, tabOn, writePickParam} from './board-pick.ts'

const MN = 'tangentcode/4', METH = 'tangentcode/6', BEX = 'tangentcode/9'
const KEYS = [MN, METH, BEX]

describe('a plain click', () => {
  it.each([
    ['a board from all', ALL_PICK, MN, [MN]],
    ['a board from many', [MN, METH], BEX, [BEX]],
    ['the picked board again', [MN], MN, [MN]],
    ['a board from none', [], METH, [METH]],
    ['All boards from one', [MN], ALL_PICK, ALL_PICK],
    ['All boards from none', [], ALL_PICK, ALL_PICK],
  ])('%s shows only that one', (_n, pick, key, want) => {
    expect(clickPick(pick as any, key as string, false, KEYS)).toEqual(want)
  })
})

describe('a Ctrl-click or Cmd-click', () => {
  it.each([
    ['adds a second board', [MN], METH, [MN, METH]],
    ['removes a picked board', [MN, METH], MN, [METH]],
    ['removes the last board: an empty pick', [MN], MN, []],
    ['removes a board from all: the others stay', ALL_PICK, METH, [MN, BEX]],
    ['adds a board to none', [], BEX, [BEX]],
    ['adds the last missing board: all', [MN, METH], BEX, ALL_PICK],
    ['on All boards when all are on: none', ALL_PICK, ALL_PICK, []],
    ['on All boards when some are on: all', [MN], ALL_PICK, ALL_PICK],
    ['on All boards when none are on: all', [], ALL_PICK, ALL_PICK],
  ])('%s', (_n, pick, key, want) => {
    expect(clickPick(pick as any, key as string, true, KEYS)).toEqual(want)
  })

  it('can turn every board off one by one, to an empty pick', () => {
    let p = clickPick(ALL_PICK, MN, true, KEYS)
    p = clickPick(p, METH, true, KEYS)
    p = clickPick(p, BEX, true, KEYS)
    expect(p).toEqual([])
    for (const k of KEYS) expect(pickHas(p, k)).toBe(false)
  })

  it('drops a key of a board that is gone before it toggles', () => {
    expect(clickPick(['tangentcode/99', MN], METH, true, KEYS)).toEqual([MN, METH])
  })
})

describe('the lit tabs', () => {
  it('lights All boards only for all, and each picked board', () => {
    expect(tabOn(ALL_PICK, ALL_PICK)).toBe(true)
    expect(tabOn(ALL_PICK, MN)).toBe(false)
    expect(tabOn([MN, BEX], MN)).toBe(true)
    expect(tabOn([MN, BEX], BEX)).toBe(true)
    expect(tabOn([MN, BEX], METH)).toBe(false)
    expect(tabOn([MN, BEX], ALL_PICK)).toBe(false)
    expect(KEYS.some((k) => tabOn([], k)) || tabOn([], ALL_PICK)).toBe(false)
  })
})

describe('normalizePick', () => {
  it.each([
    ['every board picked is all', [BEX, MN, METH], ALL_PICK],
    ['an unknown key is dropped', [MN, 'x/1'], [MN]],
    ['only unknown keys: all, as a gone single pick did', ['x/1'], ALL_PICK],
    ['an empty pick stays empty', [], []],
    ['all stays all', ALL_PICK, ALL_PICK],
  ])('%s', (_n, pick, want) => {
    expect(normalizePick(pick as any, KEYS)).toEqual(want)
  })
})

describe('asPick', () => {
  it('reads the old single key, a list and junk', () => {
    expect(asPick(MN)).toEqual([MN])
    expect(asPick('all')).toBe(ALL_PICK)
    expect(asPick(undefined)).toBe(ALL_PICK)
    expect(asPick(7)).toBe(ALL_PICK)
    expect(asPick([MN, MN, 3, '', METH])).toEqual([MN, METH])
  })
})

describe('the URL parameter', () => {
  it.each([
    ['no parameter: none stored', '', null],
    ['other parameters only', '?x=1', null],
    ['empty: no board', '?boards=', []],
    ['two boards', '?boards=tangentcode/4,tangentcode/6', [MN, METH]],
    ['encoded', '?boards=tangentcode%2F4%2Ctangentcode%2F9', [MN, BEX]],
  ])('reads %s', (_n, search, want) => {
    expect(readPickParam(search)).toEqual(want)
  })

  it.each([
    ['all removes it', '?boards=tangentcode/4', ALL_PICK, ''],
    ['all keeps the other parameters', '?x=1&boards=a/1', ALL_PICK, '?x=1'],
    ['a list', '', [MN, METH], '?boards=tangentcode/4,tangentcode/6'],
    ['none', '?x=1', [], '?x=1&boards='],
  ])('writes %s', (_n, search, pick, want) => {
    expect(writePickParam(search, pick as any)).toBe(want)
  })

  it('round-trips every pick', () => {
    for (const p of [[MN], [MN, BEX], []]) expect(readPickParam(writePickParam('?x=1', p))).toEqual(p)
    expect(readPickParam(writePickParam('?x=1', ALL_PICK))).toBeNull()
  })
})

// #640 Codex: the start selection goes into the URL, so a second reload keeps it.
describe('startPick', () => {
  it.each([
    ['an old saved single board, no parameter: into the URL', '', MN, [MN], '?boards=tangentcode/4'],
    ['an old saved board, other parameters kept', '?x=1', METH, [METH], '?x=1&boards=tangentcode/6'],
    ['the URL wins over the saved board', '?boards=tangentcode/9', MN, [BEX], '?boards=tangentcode/9'],
    ['an empty pick in the URL stays empty', '?boards=', MN, [], '?boards='],
    ['nothing saved and no parameter: all, no parameter', '', undefined, ALL_PICK, ''],
    ['a saved all: no parameter', '?x=1', 'all', ALL_PICK, '?x=1'],
  ])('%s', (_n, search, legacy, pick, url) => {
    const s = startPick(search as string, legacy)
    expect(s.pick).toEqual(pick)
    expect(s.search).toBe(url)
  })

  it('a second start from the written URL, with no saved state, keeps the old saved board', () => {
    const first = startPick('', MN)
    expect(startPick(first.search, undefined).pick).toEqual([MN])
  })
})
