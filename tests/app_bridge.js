// The iPhone app's injected bridge (bridgeScript in mobile/src/bridge.ts) as the app builds it, for browser tests that
// run the web app the way the app does (tests/d35_dock_toast.cjs, tests/d35_dock_toast_engines.py). bridge.ts is
// TypeScript; its script is one template literal, evaluated here with the app's values.
//   node -e "process.stdout.write(require('./tests/app_bridge.js').bridge('http://clearstream.test'))"
'use strict';
const fs = require('node:fs');
const path = require('node:path');

const MOBILE = path.join(__dirname, '..', 'mobile', 'src');
const INTERPOLATIONS = ['JSON.stringify(Number(bottomInset) || 0)', 'JSON.stringify(Number(topInset) || 0)', 'JSON.stringify(ROUTES)',
  'JSON.stringify(origin)', 'JSON.stringify(serversLabel(badge))'];

function bridge(origin, { bottomInset = 34, topInset = 0 } = {}) {
  const src = fs.readFileSync(path.join(MOBILE, 'bridge.ts'), 'utf8');
  const nav = fs.readFileSync(path.join(MOBILE, 'navigation.ts'), 'utf8');
  const routes = JSON.parse(/export const ROUTES = (\[[^\]]*\])/.exec(nav)[1].replace(/,\s*\]/, ']'));
  const start = src.indexOf('return `(() => {') + 'return '.length;
  const literal = src.slice(start, src.indexOf('})();true;`;', start) + '})();true;`'.length);
  const used = [...literal.matchAll(/\$\{([^}]*)\}/g)].map((m) => m[1]).sort();
  if (JSON.stringify(used) !== JSON.stringify(INTERPOLATIONS)) throw new Error(`bridge.ts changed its interpolations (${used.join(', ')}): update tests/app_bridge.js`);
  return new Function('origin', 'ROUTES', 'bottomInset', 'topInset', 'badge', 'serversLabel', `return ${literal};`)(
    origin, routes, bottomInset, topInset, null, () => 'Servers');
}

module.exports = { bridge };
