// Keeps the swarm drawing and the per-user panel state in the user's VFS folder (swarm/).
import type {IFs} from '/js/fs/IFs.mjs'
import {emptyPanelState, gsdFile, type PanelState} from './petri-layout.mjs'

export const BOARD_PATH = 'swarm/board.gsd'
export const PANEL_PATH = 'swarm/panel.json'

/** The files of one board (tangentswarm #216): board N keeps swarm/board-N.gsd and swarm/panel-N.json,
 *  so two boards on one page never share a drawing or a panel state. No board: the demo's own files. */
export const storePaths = (board?: number) => board == null ? {board: BOARD_PATH, panel: PANEL_PATH}
  : {board: `swarm/board-${board}.gsd`, panel: `swarm/panel-${board}.json`}

export class SwarmStore {
  private dirReady = false
  private lastBoard = ''
  readonly paths: {board: string, panel: string}
  constructor(private fs: IFs | null, board?: number) { this.paths = storePaths(board) }

  async panelState(): Promise<PanelState> {
    if (!this.fs) return emptyPanelState()
    try {
      if (!await this.fs.exists(this.paths.panel)) return emptyPanelState()
      const j = JSON.parse(await this.fs.rdFile(this.paths.panel))
      const ids = (v: unknown) => Array.isArray(v) ? v.filter(x => typeof x === 'string') : []
      return {open: ids(j?.open), shut: ids(j?.shut)}}
    catch (e) { console.warn(`swarm: panel state ${this.paths.panel} unreadable`, e); return emptyPanelState() }}

  async savePanelState(st: PanelState) { await this.write(this.paths.panel, JSON.stringify(st, null, 2), 'application/json') }

  /** Write the drawing only when it changed, so polling does not rewrite the file. */
  async saveBoard(body: string) {
    if (body === this.lastBoard) return
    if (await this.write(this.paths.board, gsdFile(body), 'text/html')) this.lastBoard = body}

  private async write(path: string, text: string, type: string): Promise<boolean> {
    if (!this.fs) return false
    try {
      if (!this.dirReady) {
        if (!await this.fs.exists('swarm')) await this.fs.mkDir('swarm')
        this.dirReady = true}
      await this.fs.wrFile(path, text, type)
      return true}
    catch (e) { console.warn(`swarm: could not save ${path}`, e); return false }}}
