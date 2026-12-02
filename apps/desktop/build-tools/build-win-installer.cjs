'use strict';
// npm run dist:win-installer: the per-user NSIS installer (Clearstream-Setup-<version>.exe).
// On Windows this is plain electron-builder. On Linux it puts wine-shim/ first on PATH, so electron-builder's one
// Wine step (writing out the uninstaller) runs its own Wine-free UninstallerReader instead (see wine-shim/wine).
// Extra arguments pass through, e.g. --config.directories.output=/dev/shm/out.
const { spawnSync } = require('node:child_process');
const path = require('node:path');

const env = { ...process.env };
if (process.platform !== 'win32') {
  // The stand-in is a node script: this node first on PATH too, for its #! line.
  env.PATH = [path.join(__dirname, 'wine-shim'), path.dirname(process.execPath), env.PATH].join(path.delimiter);
  env.USE_SYSTEM_WINE = 'true';
}
const cli = require.resolve('electron-builder/cli.js', { paths: [path.join(__dirname, '..')] });
const run = spawnSync(process.execPath, [cli, '--win', 'nsis', '--x64', ...process.argv.slice(2)], { stdio: 'inherit', env, cwd: path.join(__dirname, '..') });
process.exit(run.status ?? 1);
