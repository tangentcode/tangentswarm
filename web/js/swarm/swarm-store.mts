// Keeps the swarm drawing and the per-user panel state in the user's VFS folder (swarm/).
import type {IFs} from '/js/fs/IFs.mjs'
import {emptyPanelState, gsdFile, type PanelState} from './petri-layout.mjs'

export const BOARD_PATH = 'swarm/board.gsd'
export const PANEL_PATH = 'swarm/panel.json'

export class SwarmStore {
  private dirReady = false
  private lastBoard = ''
  constructor(private fs: IFs | null) {}

  async panelState(): Promise<PanelState> {
    if (!this.fs) return emptyPanelState()
    try {
      if (!await this.fs.exists(PANEL_PATH)) return emptyPanelState()
      const j = JSON.parse(await this.fs.rdFile(PANEL_PATH))
      const ids = (v: unknown) => Array.isArray(v) ? v.filter(x => typeof x === 'string') : []
      return {open: ids(j?.open), shut: ids(j?.shut)}}
    catch (e) { console.warn('swarm: panel state unreadable', e); return emptyPanelState() }}

  async savePanelState(st: PanelState) { await this.write(PANEL_PATH, JSON.stringify(st, null, 2), 'application/json') }

  /** Write the drawing only when it changed, so polling does not rewrite the file. */
  async saveBoard(body: string) {
    if (body === this.lastBoard) return
    if (await this.write(BOARD_PATH, gsdFile(body), 'text/html')) this.lastBoard = body}

  private async write(path: string, text: string, type: string): Promise<boolean> {
    if (!this.fs) return false
    try {
      if (!this.dirReady) {
        if (!await this.fs.exists('swarm')) await this.fs.mkDir('swarm')
        this.dirReady = true}
      await this.fs.wrFile(path, text, type)
      return true}
    catch (e) { console.warn(`swarm: could not save ${path}`, e); return false }}}
