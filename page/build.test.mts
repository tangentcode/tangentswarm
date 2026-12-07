// Tests that a production build emits the static page in the docroot layout: index.html plus hashed assets/.
import {describe, it, expect} from 'vitest'
import {mkdtempSync, readdirSync, readFileSync, rmSync} from 'node:fs'
import {tmpdir} from 'node:os'
import {join, resolve} from 'node:path'
import {build} from 'vite'

const root = resolve(import.meta.dirname, '..')

describe('swarm page production build', () => {
  it('writes index.html and hashed JS and CSS under assets/', async () => {
    const out = mkdtempSync(join(tmpdir(), 'swarm-page-'))
    try {
      await build({configFile: resolve(root, 'vite.config.mjs'), logLevel: 'silent', build: {outDir: out}})
      expect(readdirSync(out).sort()).toEqual(['assets', 'index.html'])
      const assets = readdirSync(join(out, 'assets'))
      const html = readFileSync(join(out, 'index.html'), 'utf8')
      const js = html.match(/<script type="module" crossorigin src="\/assets\/(swarm-[\w-]{8}\.js)">/)?.[1]
      const css = html.match(/<link rel="stylesheet" crossorigin href="\/assets\/([\w-]+-[\w-]{8}\.css)">/)?.[1]
      expect(js).toBeTruthy()
      expect(css).toBeTruthy()
      expect(assets).toContain(js)
      expect(assets).toContain(css)
      expect(html).not.toMatch(/swarm\.mjs|\/gs\/|\/js\//)}
    finally { rmSync(out, {recursive: true, force: true}) }}, 120000)})
