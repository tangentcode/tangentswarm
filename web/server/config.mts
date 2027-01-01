// Settings of the web/ server, read once at start from the tangentswarm config ([web] table)
// through dump_config.py (see webconfig.py). Environment variables win, so a second copy can
// run on another port for a test:
//   SWARM_WEB_PYTHON   the python that has tangentswarm's dependencies (default: python3)
//   STATUS_HOST, STATUS_PORT, STATUS_PARKED_DIR, STATUS_BOARDS_CACHE, SWARM_BOARD_SNAPSHOT
//   STATUS_LOAD_HISTORY   the file of the load samples of the past hour (#854)
//   STATUS_HOST_HISTORY   the file of the RAM and disk samples (#1044)
//   STATUS_WEB_ROOT    the directory that holds the served version.json (#528)
//   STATUS_SITE_PIN_FILE, STATUS_SITE_SECRET_FILE   the files of the cookie login (#554)
import { spawnSync } from 'node:child_process';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { validTz } from '../src/display-tz.ts';

const HERE = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', 'server');  // also when bundled

export const PYTHON = process.env.SWARM_WEB_PYTHON || process.env.STATUS_PYTHON || 'python3';

export interface WebConfig {
  host: string;
  port: number;
  parkedDir: string;
  claudeProjects: string;
  boardSnapshot: string;
  boardsCache: string;
  gqlLog: string;        // the swarm gql.log (#903); '' = no log
  loadHistory: string;   // the file of the load samples (#854); '' = memory only
  hostHistory: string;   // the file of the RAM and disk samples (#1044); '' = memory only
  loadPerCpu: number;    // the load per core that holds worker starts; 0 = not known
  webRoot: string;
  sitePinFile: string;
  siteSecretFile: string;
  siteSessionSec: number;
  displayTimezone: string;
}

export function loadConfig(env: NodeJS.ProcessEnv = process.env, run: typeof spawnSync = spawnSync): WebConfig {
  const r = run(PYTHON, [path.join(HERE, 'dump_config.py')], {
    encoding: 'utf8', timeout: 20000, stdio: ['ignore', 'pipe', 'pipe'], env: { ...env },
  });
  let cfg: Record<string, any>;
  try {
    cfg = JSON.parse(String(r.stdout || ''));
  } catch {
    throw new Error(`dump_config.py failed (exit ${r.status}): ${String(r.stderr || '').slice(-500)}`);
  }
  if (!cfg.ok) throw new Error(`web config: ${cfg.error}`);
  const port = Number(env.STATUS_PORT || cfg.port);
  if (!Number.isInteger(port) || port < 1 || port > 65535) throw new Error(`bad port: ${env.STATUS_PORT || cfg.port}`);
  const days = Number(cfg.site_session_days ?? 30);
  if (!Number.isFinite(days) || days < 1) throw new Error(`bad site_session_days: ${cfg.site_session_days}`);
  return {
    host: env.STATUS_HOST || cfg.host,
    port,
    parkedDir: env.STATUS_PARKED_DIR || cfg.parked_dir || '',
    claudeProjects: cfg.claude_projects,
    boardSnapshot: env.SWARM_BOARD_SNAPSHOT || cfg.board_snapshot,
    boardsCache: env.STATUS_BOARDS_CACHE || cfg.boards_cache,
    gqlLog: env.SWARM_GQL_LOG || cfg.gql_log || '',
    loadHistory: env.STATUS_LOAD_HISTORY || cfg.load_history || '',
    hostHistory: env.STATUS_HOST_HISTORY || cfg.host_history || '',
    loadPerCpu: Number(cfg.load_per_cpu) || 0,
    webRoot: env.STATUS_WEB_ROOT || cfg.web_root || '',
    sitePinFile: env.STATUS_SITE_PIN_FILE || cfg.site_pin_file || '',
    siteSecretFile: env.STATUS_SITE_SECRET_FILE || cfg.site_secret_file || '',
    siteSessionSec: Math.floor(days * 86400),
    displayTimezone: validTz(cfg.display_timezone),   // New York for a name that Node does not know
  };
}
