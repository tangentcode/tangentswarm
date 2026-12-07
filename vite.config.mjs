// Vite config for the swarm page: app/swarm is the page, dist/swarm is the static bundle for the docroot.
import {resolve} from 'node:path'
import {platformDir, webAliases} from './page/platform-dir.mjs'

const root = import.meta.dirname
const platform = platformDir(root)

export default {
  root: resolve(root, 'app/swarm'),
  publicDir: false,
  server: {port: 5000, strictPort: true, fs: {allow: [root, platform]}},
  build: {
    outDir: resolve(root, 'dist/swarm'),
    emptyOutDir: true,
    rollupOptions: {input: {swarm: resolve(root, 'app/swarm/index.html')}},
    target: 'esnext',
    minify: 'terser',
    terserOptions: {compress: {drop_console: true, drop_debugger: true, passes: 2}}},
  resolve: {
    extensions: ['.mts', '.mjs', '.js', '.ts', '.json'],
    alias: webAliases(root, platform)}}
