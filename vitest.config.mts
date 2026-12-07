// Vitest config for the swarm page client tests.
import {defineConfig} from 'vitest/config'
import {platformDir, webAliases} from './page/platform-dir.mjs'

const root = import.meta.dirname

export default defineConfig({
  test: {
    include: ['web/**/*.test.mts', 'page/**/*.test.mts'],
    environment: 'happy-dom',
    testTimeout: 60000},
  server: {fs: {allow: [root, platformDir(root)]}},
  resolve: {
    extensions: ['.mts', '.mjs', '.js', '.ts', '.json'],
    alias: webAliases(root, platformDir(root))}})
