// Chooses the live Swarm status API, or the labelled demo data when that API does not answer.
import type {SwarmSource} from './swarm-api.mjs'

export async function pickSource(live: SwarmSource, demo: () => SwarmSource, forceDemo = false):
    Promise<{source: SwarmSource, demo: string}> {
  const note = 'Demo data: actions change only this page.'
  if (forceDemo) return {source: demo(), demo: `${note} (?fixture is set.)`}
  try { await live.load(); return {source: live, demo: ''} }
  catch (e) {
    return {source: demo(), demo: `${note} The Swarm status API (tangentswarm#24) did not answer: ${(e as Error).message ?? e}`}}}
