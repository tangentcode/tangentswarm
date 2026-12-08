import { defineConfig } from 'vite';
import fs from 'node:fs';
import path from 'node:path';

// Served publicly under /status/ on swarm.tangentcode.com (nginx serves dist/), and at the
// site root from dist-root/ (npx vite build --base / --outDir dist-root --emptyOutDir).
// The frontend fetches /status/api/*, so both builds use the same API.

// nginx runs as www-data, so every built file must be world-readable whatever the umask of
// the shell that ran the build (a 077 umask once left dist-root at 600/700, and the site
// failed). After each build: directories 755, files 644.
function readablePermissions() {
  let outDir = 'dist';
  const walk = (dir) => {
    fs.chmodSync(dir, 0o755);
    for (const e of fs.readdirSync(dir, { withFileTypes: true })) {
      const p = path.join(dir, e.name);
      if (e.isDirectory()) walk(p);
      else if (e.isFile()) fs.chmodSync(p, 0o644);
    }
  };
  return {
    name: 'readable-permissions',
    apply: 'build',
    configResolved(config) { outDir = path.resolve(config.root, config.build.outDir); },
    closeBundle() { walk(outDir); },
  };
}

export default defineConfig({
  base: '/status/',
  build: { outDir: 'dist', emptyOutDir: true },
  plugins: [readablePermissions()],
});
