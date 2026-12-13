// The served build of the status page (tangentswarm #528): the sha in <web root>/version.json.
// The deploy (tangentswarm/webdeploy.py) writes that file into each release and then points
// the web root at the release, so this file changes when a new build is served.
//
// readVersion(root) is the body of the "version" push topic: {"ok":true,"sha":"<sha>"}, or
// {"ok":false,"sha":""} when there is no readable version.json (a test copy, a first run).
// It reads the file again on each call, so it never holds an old sha.
import fs from 'node:fs';
import path from 'node:path';

export const SHA_RE = /^[0-9a-f]{7,64}$/;

export const NO_VERSION = '{"ok":false,"sha":""}';

export async function readVersion(root: string, readFile: (p: string) => Promise<string> = (p) => fs.promises.readFile(p, 'utf8')): Promise<string> {
  if (!root) return NO_VERSION;
  let sha: unknown;
  try {
    sha = JSON.parse(await readFile(path.join(root, 'version.json'))).sha;
  } catch {
    return NO_VERSION;
  }
  if (typeof sha !== 'string' || !SHA_RE.test(sha)) return NO_VERSION;
  return JSON.stringify({ ok: true, sha });
}
