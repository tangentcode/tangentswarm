// Finds the platform checkout that supplies GameSketchLib (/gs) and the VFS (/js/fs) to the swarm page.
import {existsSync} from 'node:fs'
import {resolve} from 'node:path'

/** Files a usable platform checkout has: the GameSketchLib entry and the VFS interface. */
export const MARKERS = ['web/gs/main.ts', 'web/js/fs/IFs.mts']

/** The platform checkout: $PLATFORM_DIR, else ../platform next to this repo. Throws if it lacks GameSketchLib or the VFS. */
export function platformDir(repoRoot, env = process.env) {
  const dir = resolve(repoRoot, env.PLATFORM_DIR || '../platform')
  const missing = MARKERS.filter(m => !existsSync(resolve(dir, m)))
  if (missing.length)
    throw new Error(`swarm page: no platform checkout at ${dir} (missing ${missing.join(', ')}). Set PLATFORM_DIR to a platform checkout.`)
  return dir}

/** Import aliases: /js/swarm is ours; /gs, /js and the other web roots come from the platform checkout. */
export function webAliases(repoRoot, platform) {
  const ours = [{find: /^\/js\/swarm\//, replacement: resolve(repoRoot, 'web/js/swarm') + '/'}]
  const theirs = ['ap', 'gs', 'jp', 'js', 'tc', 'tp', 'ui'].map(d =>
    ({find: new RegExp(`^/${d}/`), replacement: resolve(platform, 'web', d) + '/'}))
  return [...ours, ...theirs]}
