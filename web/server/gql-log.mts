// The GraphQL meter of this server (tangentswarm #903). The board queries use the gh login of
// the user, so each answer gives one line in the swarm gql.log, with the credential 'user' in
// the last field: the format of tangentswarm/gqlmeter.py (_write). No GitHub call is added.
import fs from 'node:fs';
import path from 'node:path';

export interface RateLimit { cost?: number; remaining?: number; resetAt?: string }

export const PROG = 'swarm-web';
const isoSec = (ms: number) => new Date(ms).toISOString().replace(/\.\d+Z$/, 'Z');

export function gqlLine(name: string, rl: RateLimit, now = Date.now(), pid = process.pid): string {
  return [isoSec(now), PROG, name, rl.cost ?? '', rl.remaining ?? '', rl.resetAt ?? '', pid, '', 'user'].join('\t') + '\n';
}

// The counter that a rate-limit answer names in its headers: no points left until its reset.
// null when the headers name no used-up GraphQL counter (a secondary limit).
export function usedUp(headers: { get(name: string): string | null }): RateLimit | null {
  const reset = Number(headers.get('x-ratelimit-reset'));
  const resource = headers.get('x-ratelimit-resource');
  if (headers.get('x-ratelimit-remaining') !== '0' || !(reset > 0) || (resource && resource !== 'graphql')) return null;
  return { cost: 0, remaining: 0, resetAt: isoSec(reset * 1000) };
}

// Never throws: the meter must not break a board read.
export function logGql(file: string, name: string, rl: RateLimit | null | undefined): void {
  if (!file || !rl) return;
  try {
    fs.mkdirSync(path.dirname(file), { recursive: true });
    fs.appendFileSync(file, gqlLine(name, rl));
  } catch { /* the log is best effort */ }
}
