'use strict';
// clearstream:// links. clearstream://library opens a view; clearstream://movies?q=alien searches.
// clearstream://connect?server=https://nas.example.ts.net asks to switch servers (the app confirms).

const VIEWS = new Set(['home', 'movies', 'series', 'watchlist', 'library', 'downloads', 'connections', 'system', 'accounts']);

function parse(link) {
  let u;
  try { u = new URL(String(link)); } catch { return null; }
  if (u.protocol !== 'clearstream:') return null;
  // clearstream://library → host "library"; clearstream:library → pathname "library".
  const name = (u.hostname || u.pathname.replace(/^\/+/, '').split('/')[0] || 'home').toLowerCase();
  if (name === 'connect') {
    const server = u.searchParams.get('server');
    return server ? { type: 'connect', server } : null;
  }
  if (!VIEWS.has(name)) return null;
  const q = u.searchParams.get('q');
  const hash = `#/${name}${q && (name === 'movies' || name === 'series') ? `?q=${encodeURIComponent(q)}` : ''}`;
  return { type: 'view', hash };
}

// The deep link among a second instance's command line arguments.
function fromArgv(argv) {
  return (argv ?? []).find((a) => typeof a === 'string' && a.toLowerCase().startsWith('clearstream:')) ?? null;
}

module.exports = { parse, fromArgv, VIEWS };
