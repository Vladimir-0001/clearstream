// Day 17, owner P0 (docs/FRONTEND-PERFORMANCE.md "Day 17: the iPhone app's return"): a recording showed the iPhone
// Home Screen app, a few seconds after leaving it, start again from nothing: 2 s of black, a grey skeleton, then
// Home. These run the app-shell service worker (app/static/sw.js) and app.js's relaunch code (paintSnapshot,
// settleSnapshot, keepHomeSnapshot, keepLastScreen, restoreLastScreen, registerShellWorker, and the real Continue
// watching code) on small fakes. The server side (/sw.js, the manifest, startup images):
// tests/test_d17_shell_worker.py. Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d17_relaunch.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('app/static/app.js', 'utf8');
const css = fs.readFileSync('app/static/styles.css', 'utf8');
const slice = (from, to) => {
  const start = source.indexOf(from), end = source.indexOf(to, start);
  assert.ok(start >= 0 && end > start, `${from} … ${to}`);
  return source.slice(start, end);
};

// ---------- the service worker ----------
const ORIGIN = 'https://nas.example.ts.net';
class FakeCache {
  constructor() { this.map = new Map(); this.puts = 0; }
  key(r) { return new URL(typeof r === 'string' ? r : r.url, ORIGIN).href; }
  async match(r) { const hit = this.map.get(this.key(r)); return hit ? hit.clone() : undefined; }
  async put(r, response) { this.puts++; this.map.set(this.key(r), response); }
}
class FakeStorage {
  constructor() { this.caches = new Map(); }
  async open(name) { if (!this.caches.has(name)) this.caches.set(name, new FakeCache()); return this.caches.get(name); }
  async keys() { return [...this.caches.keys()]; }
  async delete(name) { return this.caches.delete(name); }
}
const CSP = "default-src 'self'; script-src 'self'";
const page = (build, status = 200, csp = CSP) => new Response(`<html>${build}`, { status, headers: { ETag: `"${build}-br"`, 'Content-Security-Policy': csp } });
// A static file as app/assets.py answers it: the ETag names the version it is (whatever "?v=" asked for).
const file = (body = 'x', url = body) => new Response(body, { headers: { ETag: `"${new URL(url, ORIGIN).searchParams.get('v') || 'none'}-br"` } });
const ASSET_URLS = ['/static/app.js?v=a1', '/static/base.css?v=c1', '/static/vendor/hls.light.min.js?v=h1'];
function worker({ build = 'B1', fetch, store = new FakeStorage(), urls = ASSET_URLS, update = async () => {} } = {}) {
  // As app/assets.py ShellWorker fills the template in (tests/test_d17_shell_worker.py checks the server's side).
  const body = fs.readFileSync('app/static/sw.js', 'utf8').replace('"__BUILD__"', JSON.stringify(build))
    .replace('[/*__PRECACHE__*/]', JSON.stringify(['/', urls[0], urls[1]]))
    .replace('[/*__ASSETS__*/]', JSON.stringify(urls));
  const listeners = {}, calls = { fetch: [], init: [], skipWaiting: 0, update: 0, unregister: 0 };
  const self = {
    location: { origin: ORIGIN },
    addEventListener: (type, fn) => { listeners[type] = fn; },
    skipWaiting: async () => { calls.skipWaiting++; },
    registration: { update: async () => { calls.update++; return update(); }, unregister: async () => { calls.unregister++; return true; } },
  };
  const ctx = vm.createContext({ self, caches: store, URL, Response, Promise, setTimeout, console,
    fetch: (request, init) => { const url = typeof request === 'string' ? request : request.url; calls.fetch.push(url); calls.init.push(init); return fetch(url, init); } });
  vm.runInContext(body, ctx);
  const event = async (type, extra = {}) => {
    const waits = [];
    let responded = null;
    listeners[type]({ ...extra, waitUntil: (p) => waits.push(p), respondWith: (p) => { responded = p; } });
    const response = responded ? await responded : null;
    const at = Date.now();
    const settled = await Promise.allSettled(waits);
    return { response, responded: !!responded, settled, at };
  };
  const request = (path, mode = 'cors', method = 'GET') => ({ url: new URL(path, ORIGIN).href, method, mode });
  return { ctx, store, calls, event, request, shellRoute: (r) => ctx.shellRoute(r, ORIGIN) };
}
async function installed(w) {
  const { settled } = await w.event('install');
  assert.equal(settled[0].status, 'fulfilled', settled[0].reason?.message);
}

test('the worker answers only the page and this build\'s files: /api, media, HLS, the TV app and other builds pass through', async () => {
  const w = worker({ fetch: async () => file() });
  const cases = [
    [w.request('/', 'navigate'), 'shell'],
    [w.request('/?from=homescreen', 'navigate'), 'shell'],
    [w.request('/static/app.js?v=a1'), 'asset'],
    [w.request('/static/vendor/hls.light.min.js?v=h1'), 'asset'],
    [w.request('/', 'navigate', 'POST'), null],
    [w.request('/tv/', 'navigate'), null],
    [w.request('/static/app.js?v=old'), null],
    [w.request('/static/app.js'), null],
    [w.request('/static/manifest.webmanifest'), null],
    [w.request('/sw.js'), null],
    [w.request('/api/auth/session'), null],
    [w.request('/api/playback'), null],
    [w.request('/api/playback/42', 'cors', 'PUT'), null],
    [w.request('/api/media/42/hls?start=0.00&audio=0'), null],
    [w.request('/api/media/hls/abc123/seg-1.m4s'), null],
    [w.request('/api/media/42/stream'), null],
    [w.request('/api/media/42/thumbnail?v=1'), null],
    [w.request('/api/entertainment/art?u=x&w=828'), null],
    [{ url: 'https://images.metahub.space/poster/small/tt1/img', method: 'GET', mode: 'no-cors' }, null],
    [{ url: 'not a url', method: 'GET', mode: 'cors' }, null],
  ];
  for (const [request, want] of cases) assert.equal(w.shellRoute(request), want, `${request.method} ${request.url}`);
  // Passing through means not answering at all: the browser fetches it as if there were no worker.
  for (const [request] of cases.filter(([r, want]) => want === null && r.url.startsWith('http'))) {
    const { responded } = await w.event('fetch', { request });
    assert.equal(responded, false, request.url);
  }
  assert.deepEqual(w.calls.fetch, [], 'nothing it passes through is fetched by the worker');
  assert.equal(w.store.caches.size, 0, 'and nothing is stored');
});

test('install stores the whole shell of this build, or nothing (a failed file, another build on the server)', async () => {
  const ok = worker({ fetch: async (url) => (url === '/' ? page('B1') : file(url)) });
  await installed(ok);
  const cache = ok.store.caches.get('clearstream-shell-B1');
  assert.deepEqual([...cache.map.keys()].map((u) => u.replace(ORIGIN, '')).sort(), ['/', ...ASSET_URLS].sort(), 'the first screen and the lazy files (hls.js)');
  assert.equal(ok.calls.skipWaiting, 0, 'day 17 review fixes: a new build waits until the old build\'s page has gone');

  const broken = worker({ fetch: async (url) => (url === '/' ? page('B1') : url.includes('base.css') ? file('x') && new Response('', { status: 503 }) : file(url)) });
  const failed = await broken.event('install');
  assert.equal(failed.settled[0].status, 'rejected');
  assert.equal([...broken.store.caches.values()].reduce((n, c) => n + c.puts, 0), 0, 'no half-stored shell');
  assert.equal(broken.calls.skipWaiting, 0, 'the previous worker (or none) stays in charge');

  const midDeploy = worker({ fetch: async (url) => (url === '/' ? page('B2') : file(url)) });
  assert.equal((await midDeploy.event('install')).settled[0].status, 'rejected', '"/" is already another build');
  assert.equal([...midDeploy.store.caches.values()].reduce((n, c) => n + c.puts, 0), 0);
  // Day 17 review fixes: the server answers every "?v=" with its current file; a first-screen file of another version
  // (a deploy between the page and the file) fails the install too, and a lazy one is left to the network.
  const otherFile = worker({ fetch: async (url) => (url === '/' ? page('B1') : url.includes('app.js') ? file(url, '/x?v=a2') : file(url)) });
  assert.equal((await otherFile.event('install')).settled[0].status, 'rejected');
  assert.equal([...otherFile.store.caches.values()].reduce((n, c) => n + c.puts, 0), 0);
  const lazyOther = worker({ fetch: async (url) => (url === '/' ? page('B1') : url.includes('hls') ? file(url, '/x?v=h2') : file(url)) });
  await installed(lazyOther);
  assert.deepEqual([...lazyOther.store.caches.get('clearstream-shell-B1').map.keys()].map((u) => u.replace(ORIGIN, '')).sort(), ['/', ASSET_URLS[0], ASSET_URLS[1]].sort());
  const lazyDown = worker({ fetch: async (url) => (url === '/' ? page('B1') : url.includes('hls') ? Promise.reject(new TypeError('Load failed')) : file(url)) });
  await installed(lazyDown); // a lazy file that fails is fetched when first used: no reason to keep the old worker
});

test('a deploy while the old build\'s page is open: that page keeps its worker and every file of its build', async () => {
  // Day 17 review fixes (item 2): on a slow link the launch after a deploy runs the stored build B1 while B2 installs.
  // B2 used to take over at once and drop B1's cache, so B1's later hls.js went to the server, which sent B2's file.
  const store = new FakeStorage();
  const server = { build: 'B1' };
  // The server sends its current file for any "?v=": after the deploy, B2's (version "…2").
  const fetchAt = (url) => (url === '/' ? page(server.build) : file(`${server.build} ${url}`, server.build === 'B1' ? url : url.replace(/v=(\w)1$/, 'v=$12')));
  const b1 = worker({ store, fetch: async (url) => fetchAt(url) });
  await installed(b1);
  await b1.event('activate');
  server.build = 'B2';
  const B2_URLS = ['/static/app.js?v=a2', '/static/base.css?v=c1', '/static/vendor/hls.light.min.js?v=h2'];
  const b2 = worker({ build: 'B2', store, urls: B2_URLS, fetch: async (url) => fetchAt(url) });
  await installed(b2);
  assert.equal(b2.calls.skipWaiting, 0, 'B2 waits');
  assert.deepEqual(b2.calls.fetch.map((u) => u.replace(ORIGIN, '')).sort(), ['/', B2_URLS[0], B2_URLS[2]].sort(), 'base.css is unchanged: copied from B1\'s cache');
  assert.equal(await (await store.caches.get('clearstream-shell-B2').match(B2_URLS[1])).text(), `B1 ${B2_URLS[1]}`);
  assert.ok(store.caches.has('clearstream-shell-B1'), 'B1\'s files stay while B1\'s page is open');
  // The B1 page asks for its hls.js now (the first Play after the launch): B1's worker answers it from B1's cache.
  b1.calls.fetch = [];
  const hls = await b1.event('fetch', { request: b1.request(ASSET_URLS[2]) });
  assert.equal(await hls.response.text(), `B1 ${ASSET_URLS[2]}`);
  assert.deepEqual(b1.calls.fetch, [], 'nothing of B1 comes from the B2 server');
  // A B1 file the cache lacks still goes to the network, which answers with B2's: passed on, never stored as B1's.
  store.caches.get('clearstream-shell-B1').map.delete(new URL(ASSET_URLS[2], ORIGIN).href);
  const late = await b1.event('fetch', { request: b1.request(ASSET_URLS[2]) });
  assert.equal(await late.response.text(), `B2 ${new URL(ASSET_URLS[2], ORIGIN).href}`);
  assert.equal(await store.caches.get('clearstream-shell-B1').match(ASSET_URLS[2]), undefined);
  // The page has gone (iOS ended the app); the browser activates B2, which drops B1's cache.
  await b2.event('activate');
  assert.deepEqual(await store.keys(), ['clearstream-shell-B2']);
});

test('the stored page replays no stale policy: a same-build answer with another CSP replaces it (no nonce in it)', async () => {
  // Day 17 review fixes (item 3): the CSP carries no nonce (app/middleware.py: script-src 'self'), so a replayed one
  // never blocks a script; but its img-src follows the enabled sources and is fixed when the server starts.
  assert.doesNotMatch(fs.readFileSync('app/middleware.py', 'utf8'), /nonce/);
  const server = { csp: CSP };
  const w = worker({ fetch: async (url) => (url === '/' ? page('B1', 200, server.csp) : file(url)) });
  await installed(w);
  const cache = w.store.caches.get('clearstream-shell-B1');
  const puts = cache.puts;
  await w.event('fetch', { request: w.request('/', 'navigate') });
  assert.equal(cache.puts, puts, 'the same policy: nothing written');
  server.csp = `${CSP}; img-src 'self' https://image.example`;
  const launch = await w.event('fetch', { request: w.request('/', 'navigate') });
  assert.equal(launch.response.headers.get('Content-Security-Policy'), CSP, 'this launch: the stored page, at once');
  assert.equal(cache.puts, puts + 1);
  const next = await w.event('fetch', { request: w.request('/', 'navigate') });
  assert.equal(next.response.headers.get('Content-Security-Policy'), server.csp, 'the next launch: the current policy');
  assert.equal(await next.response.text(), '<html>B1');
});

test('activate drops older builds\' shells only; the greedy cache\'s film fragments stay', async () => {
  const store = new FakeStorage();
  for (const name of ['clearstream-shell-B0', 'clearstream-shell-B1', 'clearstream-frag:42-1-a-x', 'other']) await store.open(name);
  const w = worker({ store, fetch: async () => file() });
  await w.event('activate');
  assert.deepEqual((await store.keys()).sort(), ['clearstream-frag:42-1-a-x', 'clearstream-shell-B1', 'other']);
});

test('a launch gets the stored shell at once; a deploy reaches it on a good link; a slow or broken answer never does', async () => {
  const scenario = async (answer) => {
    const w = worker({ fetch: async (url, init) => (url === '/' && init?.cache === 'no-cache' && w.ready ? answer() : url === '/' ? page('B1') : file(url)) });
    await installed(w);
    w.ready = true;
    w.calls.fetch = [];
    const started = Date.now();
    const { response, at } = await w.event('fetch', { request: w.request('/', 'navigate') });
    return { body: await response.text(), took: at - started, updates: w.calls.update };
  };
  const later = (ms, make) => () => new Promise((resolve) => setTimeout(() => resolve(make()), ms));
  const same = await scenario(() => page('B1'));
  assert.deepEqual([same.body, same.updates], ['<html>B1', 0], 'same build: the stored shell');
  const deploy = await scenario(() => page('B2'));
  assert.deepEqual([deploy.body, deploy.updates], ['<html>B2', 1], 'a new build answered in time: it is used, and its worker installed');
  const slow = await scenario(later(400, () => page('B2')));
  assert.equal(slow.body, '<html>B1', 'the network was slower than FRESH_WAIT_MS: the stored shell');
  assert.ok(slow.took < 380, `answered after ${slow.took} ms, not after the network`);
  assert.equal(slow.updates, 1, 'the new build is still installed for the next launch');
  const down = await scenario(() => Promise.reject(new TypeError('Load failed')));
  assert.deepEqual([down.body, down.updates], ['<html>B1', 0], 'offline: the stored shell');
  const restarting = await scenario(() => page('B2', 502));
  assert.deepEqual([restarting.body, restarting.updates], ['<html>B1', 0], 'a 502 during a deploy never replaces the shell');
  const plain = await scenario(() => new Response('<html>no etag'));
  assert.equal(plain.body, '<html>B1', 'an answer that names no build is not taken for a new one');
});

test('a rollback past day 17: the worker finds no successor, unregisters and deletes its shells, never the film fragments', async () => {
  // Day 17 review fixes (docs/FRONTEND-PERFORMANCE.md "Rollback"): the day-16 server (2e5d8ef) has no /sw.js, so the
  // browser's update check fails and, by the spec, leaves this worker installed: it replayed B1 against B0 for good.
  const scenario = async ({ server = 'B0', worker: sw = () => new Response('not found', { status: 404 }), update = 'reject', delay = 0 } = {}) => {
    const store = new FakeStorage();
    await store.open('clearstream-frag:42-1-a-x');
    const net = { build: 'B1' };
    const w = worker({
      store,
      update: async () => { if (update === 'reject') throw new TypeError('Failed to update a ServiceWorker: bad HTTP response code (404)'); },
      fetch: async (url) => {
        if (url === '/sw.js') return sw();
        if (url !== '/') return file(url);
        const answer = () => page(net.build);
        return delay && net.build !== 'B1' ? new Promise((resolve) => setTimeout(() => resolve(answer()), delay)) : answer();
      },
    });
    await installed(w);
    await w.event('activate');
    net.build = server;
    w.calls.fetch = []; w.calls.init = [];
    const launch = await w.event('fetch', { request: w.request('/', 'navigate') });
    const probe = w.calls.fetch.indexOf('/sw.js');
    return { w, store, body: await launch.response.text(), probe: probe >= 0 ? w.calls.init[probe] : null };
  };
  const rolled = await scenario();
  assert.equal(rolled.body, '<html>B0', 'this launch: the server\'s own page (it answered within FRESH_WAIT_MS)');
  assert.deepEqual([rolled.w.calls.update, rolled.w.calls.unregister], [1, 1]);
  assert.equal(rolled.probe.cache, 'no-store', '/sw.js is asked past every cache');
  assert.deepEqual(await rolled.store.keys(), ['clearstream-frag:42-1-a-x'], 'the shells go; the greedy cache\'s fragments stay');
  rolled.w.calls.fetch = [];
  for (const path of ['/', ASSET_URLS[0]]) {
    const later = await rolled.w.event('fetch', { request: rolled.w.request(path, path === '/' ? 'navigate' : 'cors') });
    assert.equal(later.responded, false, `${path}: the network answers it, as with no worker`);
  }
  assert.deepEqual([rolled.w.calls.fetch, await rolled.store.keys()], [[], ['clearstream-frag:42-1-a-x']], 'and nothing is stored again');
  const gone = await scenario({ worker: () => new Response('', { status: 410 }) });
  assert.equal(gone.w.calls.unregister, 1, 'a 410 too');
  // Slow link (relayed tailnet): this launch is the stored B1, but the worker still goes before the next one.
  const slow = await scenario({ delay: 400 });
  assert.deepEqual([slow.body, slow.w.calls.unregister, await slow.store.keys()], ['<html>B1', 1, ['clearstream-frag:42-1-a-x']]);

  // Nothing proves the server has no successor: the worker stays and keeps serving.
  const keeps = async (s, why) => {
    assert.equal(s.w.calls.unregister, 0, why);
    assert.deepEqual((await s.store.keys()).sort(), ['clearstream-frag:42-1-a-x', 'clearstream-shell-B1'], why);
    const next = await s.w.event('fetch', { request: s.w.request(ASSET_URLS[0]) });
    assert.equal(next.responded, true, `${why}: still answering`);
  };
  const same = await scenario({ server: 'B1' });
  assert.deepEqual([same.w.calls.update, same.probe], [0, null], 'the same build: no update, no probe');
  await keeps(same, 'the same build');
  const deploy = await scenario({ server: 'B2', update: 'resolve' });
  assert.equal(deploy.probe, null, 'a forward deploy: the update found its successor');
  await keeps(deploy, 'a forward deploy');
  await keeps(await scenario({ worker: () => Promise.reject(new TypeError('Load failed')) }), 'the update and /sw.js both failed on the network');
  await keeps(await scenario({ worker: () => new Response('', { status: 502 }) }), 'a 502 while the NAS restarts');
  const bad = await scenario({ worker: () => new Response('self.x = ;', { status: 200 }) });
  await keeps(bad, 'a successor that failed to install (it exists)');
});

test('with nothing stored the page comes from the network; a stored file is never fetched again; a lazy one is stored once', async () => {
  // hls.js failed at install (a lazy file that failed is fetched when first used).
  const w = worker({ fetch: async (url) => (url.endsWith('/') ? page('B1') : url.includes('hls') && !w.installed ? Promise.reject(new TypeError('Load failed')) : file(`body of ${url}`, url)) });
  const first = await w.event('fetch', { request: w.request('/', 'navigate') });
  assert.equal(await first.response.text(), '<html>B1');
  await installed(w);
  w.installed = true;
  w.calls.fetch = [];
  const app = await w.event('fetch', { request: w.request(ASSET_URLS[0]) });
  assert.equal(await app.response.text(), `body of ${ASSET_URLS[0]}`);
  assert.deepEqual(w.calls.fetch, [], 'app.js came from the cache');
  const hls = w.request(ASSET_URLS[2]);
  await w.event('fetch', { request: hls });
  await w.event('fetch', { request: hls });
  assert.deepEqual(w.calls.fetch.map((u) => u.replace(ORIGIN, '')), [ASSET_URLS[2]], 'hls.js fetched once, then stored');
});

// ---------- app.js: the remembered Home, the left page, registration ----------
class El {
  constructor(id = '', cls = '') {
    this.id = id; this.children = []; this.hidden = false; this.inert = false; this.dataset = {}; this.attrs = {};
    this.listeners = {}; this.parent = null; this.style = {};
    const set = new Set(cls.split(' ').filter(Boolean));
    this.classList = { add: (...c) => c.forEach((x) => set.add(x)), remove: (...c) => c.forEach((x) => set.delete(x)), contains: (c) => set.has(c), set };
  }
  get className() { return [...this.classList.set].join(' '); }
  get textContent() { return this.children.map((c) => (typeof c === 'string' ? c : c.textContent)).join(''); }
  set textContent(v) { this.children = [String(v)]; }
  append(...kids) { kids.flat().filter((k) => k != null && k !== false).forEach((k) => { if (k instanceof El) k.parent = this; this.children.push(k); }); }
  replaceChildren(...kids) { this.children = []; this.append(...kids); }
  after(el) { const list = this.parent.children; list.splice(list.indexOf(this) + 1, 0, el); el.parent = this.parent; }
  remove() { if (this.parent) this.parent.children = this.parent.children.filter((c) => c !== this); this.removed = true; }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return this.attrs[k]; }
  removeAttribute(k) { delete this.attrs[k]; }
  addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
  contains() { return false; }
  focus() {}
  all(cls) {
    const found = [];
    for (const c of this.children) if (c instanceof El) {
      if (c.classList.contains(cls) || c.tag === cls) found.push(c);
      found.push(...c.all(cls));
    }
    return found;
  }
  querySelector(sel) { return this.all(sel.replace(/^\./, ''))[0] || null; }
  async press() { for (const fn of this.listeners.click || []) await fn(); }
}
class Store {
  constructor() { this.map = new Map(); }
  getItem(k) { return this.map.has(k) ? this.map.get(k) : null; }
  setItem(k, v) { this.map.set(k, String(v)); }
  removeItem(k) { this.map.delete(k); }
}
const NOW = Date.parse('2026-11-24T07:42:00Z');
const media = (id, name) => ({ id, title: name, kind: 'video', mime: 'video/mp4', size: 1, mtime: 1, rel_path: name, has_poster: false, browser_playable: true });
// A film with 7 min left, as Home showed it, and the same point saved on the laptop since.
const larchmere = (position) => ({ media: media(7, '9 Larchmere Road.mp4'), position, duration: 6240, played_at: 900,
  display: { title: '9 Larchmere Road', subtitle: '2016', kind: 'movie', title_id: 'tt8100011' } });
const snapshot = (over = {}) => ({ v: 1, user: 'owner', at: NOW - 60000, hero: { id: 'tt8100018', kind: 'movie', title: 'Hollow Part Two' },
  continue: [larchmere(5820)], ups: [], picks: { for_you: [{ id: 'tt1', kind: 'movie', title: 'A Pick' }], personalized: true }, ...over });

// `warm`: a start again in the same session (boot.js's "warm" on <html>, day 29 round 9); false is a cold start.
function app({ inApp = true, hash = '', stored = {}, username = null, warm = true } = {}) {
  const ids = ['boot', 'appbar', 'tabbar', 'main', 'view-home', 'view-movies', 'continue-shelf', 'home-shelves', 'home-hero', 'login-error'];
  const els = Object.fromEntries(ids.map((id) => [`#${id}`, new El(id, id.startsWith('view-') ? `view ${id}` : '')]));
  els['#appbar'].hidden = els['#tabbar'].hidden = els['#view-home'].hidden = els['#view-movies'].hidden = true;
  els['#boot'].append(new El('', 'boot-bar'));
  const nav = ['home', 'movies'].map((n) => Object.assign(new El(), { dataset: { nav: n } }));
  const local = new Store(), session = new Store();
  for (const [k, v] of Object.entries(stored)) local.setItem(k, JSON.stringify(v));
  const calls = { feature: [], heroLoading: 0, player: [], replace: [], snapshots: [], register: [], auth: [], enter: 0, timers: [] };
  // Each type's first listener by name (keepLastScreen's), and all of them in `all` (the session check's retries).
  const listeners = { all: {} };
  const listen = (key) => (t, fn) => { (listeners.all[key + t] ||= []).push(fn); listeners[key + t] ??= fn; };
  const unlisten = (key) => (t, fn) => { listeners.all[key + t] = (listeners.all[key + t] || []).filter((f) => f !== fn); };
  const body = Object.assign(new El('body'), { dataset: {} });
  const ctx = vm.createContext({
    AbortController, // #508: every boot check has its own
    state: { csrf: null, username, view: null, homeOwner: undefined },
    location: { hash }, localStorage: local, sessionStorage: session, Date: { now: () => NOW },
    history: { state: null, replaceState(state, _t, url) { this.state = state; ctx.location.hash = url; calls.replace.push(url); } },
    window: { scrollY: 0, addEventListener: listen('window:'), removeEventListener: unlisten('window:') },
    document: { hidden: false, body, addEventListener: listen(''), removeEventListener: unlisten(''),
      documentElement: { classList: { contains: (c) => c === 'warm' && warm } } },
    hintContinue: () => {}, forgetNewEpisodes: () => {}, // day 32 (tests/d32_new_episodes_browser.cjs)
    launchDone: () => { calls.launched = (calls.launched || 0) + 1; },
    navigator: { onLine: true },
    // The session check's surroundings (startApp): the real ones are tested in their own files.
    identitySeq: 0, setIdentity() {}, heard() {}, owedWipe() {}, // r10 LOW 4: an owed sign-out (d41 r10 tests it); day 32 r3: startApp installs the identity itself, once its ticket holds (r7: heard notes it)
    refreshSession: async () => { const a = ctx.sessionAnswer; if (a instanceof Error) throw a; return a; },
    enterApp: () => { calls.enter++; },
    showAuth: (setup) => { calls.auth.push(setup); ctx.forgetHomeSnapshot(); }, // as the real one starts
    authMessage: (ex) => `message for ${ex.status}`,
    inAppShell: () => inApp, isSecureContext: true, console: { ...console, warn: () => {} }, URLSearchParams,
    $: (sel, root) => (root ? (sel === '.shelf-head h2' ? root.h2 : root.querySelector(sel)) : els[sel] ?? null),
    $$: (sel) => (sel === '.view' ? [els['#view-home'], els['#view-movies']] : sel === '[data-nav]' ? nav : []),
    h: (tag, attrs, ...kids) => { const el = new El('', attrs?.class || ''); el.tag = tag; el.attrs = { ...(attrs || {}) }; el.append(...kids); return el; },
    renderFeature: (title) => calls.feature.push(title),
    heroLoading: () => { calls.heroLoading++; },
    picksShelf: (label, titles) => Object.assign(new El('', 'shelf picks'), { label, titles }),
    shelf: (label, cards) => {
      const section = new El('', 'shelf'), head = new El('', 'shelf-head'), h2 = new El('', 'h2');
      h2.append(label); head.append(h2); section.append(head, ...cards);
      return Object.assign(section, { label, h2 });
    },
    SCROLL_PREFIX: 'clearstream.scroll.',
    sessionGeneration: 1, // day 41 r4: a card keeps its session's
    // The real Continue watching code (as tests/d16_upnext.cjs runs it).
    icon: (name) => new El('', `icon-${name}`),
    posterEl: () => new El('', 'poster'),
    artAttrs: (src) => ({ src }), // Day 38: the resume card asks for the title's art first
    cardMenu: () => ({ more: new El(), close: () => {} }),
    attachCardPreview: () => {},
    openPlayer: (item, card, _x, opts) => calls.player.push({ item, opts }),
    openTitle: () => {},
    fmtBytes: (n) => `${n} B`,
    toast: () => {}, setTimeout: (fn, ms) => calls.timers.push({ fn, ms }), clearTimeout: () => {},
    WIDE_CARD_SIZES: '340px', HOME_TTL: 60000, routeSignal: () => undefined,
    isAbort: (ex) => ex?.name === 'AbortError',
    api: async () => {},
    cachedApi: async (path) => { const a = ctx.answers[path]; if (a instanceof Error) throw a; return a; },
    answers: {},
  });
  vm.runInContext(slice('const ROUTES = {', '// Opening the sheet or player pushes'), ctx);
  vm.runInContext(slice('function episodeText(', '// The watch point'), ctx);
  vm.runInContext(slice('function libraryCard(', '// The player streams files directly'), ctx);
  vm.runInContext(slice('// ---------- the iPhone app\'s return', '// ---------- dialogs ----------'), ctx);
  return { ctx, els, nav, local, session, calls, listeners, body, stored: (k) => JSON.parse(local.getItem(k)),
    painted: () => vm.runInContext('bootPainted', ctx) };
}
const cards = (root) => root.all('card');
const meta = (card) => card.querySelector('.card-meta').textContent;

test('R9. a cold relaunch plays the launch over the remembered Home: it ends with the session check, at most 1.2 s', () => {
  const a = app({ stored: { 'clearstream.home-snapshot': snapshot() }, warm: false });
  assert.equal(a.painted(), 'owner', 'the remembered Home is painted beneath, as before');
  assert.ok(!a.els['#boot'].removed, 'before: the splash was taken away at once, so a cold start had no launch');
  const cap = a.calls.timers.find((t) => t.ms === 1200);
  assert.ok(cap, 'at most 1.2 s: a slow answer still shows Home');
  cap.fn();
  assert.equal(a.calls.launched, 1);
});

test('a relaunch paints the remembered Home at once, inert and saying "Updating…" until the server answers', () => {
  const a = app({ stored: { 'clearstream.home-snapshot': snapshot() } });
  // paintSnapshot ran as app.js was evaluated (bootPainted), before the session check is even asked for.
  assert.equal(a.painted(), 'owner');
  assert.ok(a.els['#boot'].removed, 'no splash, no skeleton (a warm start: the launch played already this session)');
  assert.deepEqual([a.els['#appbar'].hidden, a.els['#tabbar'].hidden, a.els['#view-home'].hidden, a.els['#view-movies'].hidden], [false, false, false, true]);
  assert.equal(a.nav[0].attrs['aria-current'], 'page');
  assert.deepEqual([a.els['#main'].inert, a.els['#appbar'].inert, a.els['#tabbar'].inert], [true, true, true], 'nothing can be pressed yet');
  assert.equal(a.calls.feature[0].title, 'Hollow Part Two');
  const shelf = a.els['#continue-shelf'];
  assert.ok(shelf.classList.contains('is-stale'), 'the row is marked as not yet the server\'s');
  assert.ok(a.els['#view-home'].classList.contains('is-snapshot'));
  assert.equal(shelf.children[0].label, 'Continue watching');
  assert.equal(shelf.children[0].querySelector('.snapshot-note').textContent, 'Updating…');
  assert.equal(meta(cards(shelf)[0]), '7 min left');
  assert.equal(a.els['#home-shelves'].children[0].label, 'For you');
  assert.equal(a.ctx.state.homeOwner, 'owner', 'loadHome keeps it for the same account');
  a.ctx.settleSnapshot('owner', 'owner');
  assert.deepEqual([a.els['#main'].inert, a.els['#appbar'].inert, a.els['#tabbar'].inert], [false, false, false]);
  assert.ok(shelf.classList.contains('is-stale'), 'still "Updating…" until /api/playback answers');
  // The state classes are drawn: dimmed times, a quiet note, hero buttons held back (My List's state isn't known).
  assert.match(css, /\.shelf-head \.snapshot-note \{[^}]+\}/);
  assert.match(css, /#continue-shelf\.is-stale \.card-meta, #continue-shelf\.is-stale \.resume-bar \{opacity:\.45\}/);
  assert.match(css, /\.view-home\.is-snapshot \.hero-actions, \.view-home\.is-snapshot \.hero-dismiss \{visibility:hidden\}/);
});

test('the remembered Home is never painted in a browser tab, for a link, when old, or over the page being restored', () => {
  const none = (opts) => { const a = app(opts); assert.equal(a.painted(), null); assert.ok(!a.els['#boot'].removed); };
  none({ inApp: false, stored: { 'clearstream.home-snapshot': snapshot() } });
  none({ hash: '#/title/movie/tt0133093', stored: { 'clearstream.home-snapshot': snapshot() } });
  none({ stored: { 'clearstream.home-snapshot': snapshot({ at: NOW - 3 * 86400000 - 1 }) } });
  none({ stored: { 'clearstream.home-snapshot': snapshot({ at: NOW + 60000 }) } });
  none({ stored: { 'clearstream.home-snapshot': snapshot({ v: 0 }) } });
  none({ stored: {} });
  const last = (hash, user = 'owner') => ({ user, at: NOW - 60000, hash, y: 0 });
  none({ stored: { 'clearstream.home-snapshot': snapshot(), 'clearstream.last-screen': last('#/movies?genre=Drama') } });
  none({ stored: { 'clearstream.home-snapshot': snapshot(), 'clearstream.last-screen': last('#/home?title=movie/603') } });
  none({ stored: { 'clearstream.home-snapshot': snapshot(), 'clearstream.last-screen': last('#/home', 'kid') } });
  const home = app({ stored: { 'clearstream.home-snapshot': snapshot(), 'clearstream.last-screen': last('#/home') } });
  assert.equal(home.painted(), 'owner');
});

test('another account, a signed-out start or no answer never sees the remembered Home', () => {
  for (const who of ['kid', null]) {
    const a = app({ stored: { 'clearstream.home-snapshot': snapshot() } });
    a.ctx.settleSnapshot('owner', who);
    assert.equal(a.els['#continue-shelf'].children.length, 0, String(who));
    assert.equal(a.els['#home-shelves'].children.length, 0);
    assert.ok(!a.els['#continue-shelf'].classList.contains('is-stale'));
    assert.ok(!a.els['#view-home'].classList.contains('is-snapshot'));
    assert.equal(a.calls.heroLoading, 1, 'the hero goes back to its placeholder');
    assert.equal(a.ctx.state.homeOwner, null, 'loadHome draws Home afresh');
    assert.equal(a.els['#main'].inert, false);
  }
  // The boot code (startApp, run below) settles it on every answer, and a sign-out (showAuth, also a 401) forgets it.
  assert.match(source, /\n\/\/ The session check \(startApp, with the iPhone app's return above\)\.\nstartApp\(\);\n/);
  assert.match(slice('function showAuth(', 'function authMessage'), /^function showAuth\(setup = false, name = null\) \{\n\s+clearResponses\(\);\n\s+forgetHomeSnapshot\(\);/);
  const a = app({ stored: { 'clearstream.home-snapshot': snapshot(), 'clearstream.last-screen': { user: 'owner', at: NOW, hash: '#/movies', y: 0 } } });
  a.ctx.forgetHomeSnapshot();
  assert.deepEqual([a.local.getItem('clearstream.home-snapshot'), a.local.getItem('clearstream.last-screen')], [null, null]);
});

test('hand-off: a point saved on the laptop meanwhile wins over the snapshot, on the card and when Play is pressed', async () => {
  // The phone remembered 9 Larchmere Road at 1:37:00 (7 min left); since then the laptop played on to 1:42:00.
  const a = app({ stored: { 'clearstream.home-snapshot': snapshot() } });
  const shelf = a.els['#continue-shelf'];
  shelf.isConnected = true;
  a.ctx.settleSnapshot('owner', 'owner');
  // A press before the server has answered: the player gets the file and the title, never the remembered position, so
  // openPlayer asks the server for the resume point (GET /api/playback/7) before anything plays.
  await cards(shelf)[0].press();
  assert.equal(a.calls.player.length, 1);
  assert.deepEqual(Object.keys(a.calls.player[0].opts), ['known']);
  assert.equal(a.calls.player[0].item.id, 7);
  assert.ok(!('position' in a.calls.player[0].item));
  const player = slice('async function openPlayer(', '// Only unacknowledged checkpoints survive locally');
  assert.match(player, /: takeWarmStart\(item\.id\);/, 'only the title page\'s own fresh asks (warmPlayback) stand in for it');
  // Lost place (docs/PHONE-REOPEN.md "Unknown place"): the warm answer, else the server's, through askSavedPoint.
  assert.match(player, /askSavedPoint\(warm\?\.progress\)/);
  assert.match(player, /first != null \? first : api\(`\/api\/playback\/\$\{item\.id\}`\)/);
  // The server answers Home's read: its point replaces the remembered one, the row is current, and it is remembered.
  Object.assign(a.ctx.state, { username: 'owner', csrf: 't' });
  a.ctx.answers['/api/playback'] = [larchmere(6120)];
  a.ctx.answers['/api/playback/next-up'] = [];
  const kept = [];
  a.ctx.keepHomeSnapshot = (part) => kept.push(part);
  await a.ctx.loadContinue();
  assert.equal(meta(cards(shelf)[0]), '2 min left', 'the laptop\'s point, not the snapshot\'s 7 min');
  assert.ok(!shelf.classList.contains('is-stale'));
  assert.equal(shelf.children[0].querySelector('.snapshot-note'), null, 'no "Updating…" on the server\'s row');
  assert.equal(kept.at(-1).continue[0].position, 6120);
});

test('a failed Home read takes the remembered row away; leaving Home keeps it marked for the next visit', async () => {
  const a = app({ stored: { 'clearstream.home-snapshot': snapshot() } });
  const shelf = a.els['#continue-shelf'];
  shelf.isConnected = true;
  const aborted = Object.assign(new Error('aborted'), { name: 'AbortError' });
  a.ctx.answers['/api/playback'] = aborted;
  a.ctx.answers['/api/playback/next-up'] = aborted;
  await a.ctx.loadContinue();
  assert.equal(cards(shelf).length, 1);
  assert.ok(shelf.classList.contains('is-stale'), 'still "Updating…": nothing claims it is current');
  a.ctx.answers['/api/playback'] = new Error('HTTP 502');
  await a.ctx.loadContinue();
  assert.equal(cards(shelf).length, 0, 'not confirmed: gone');
  assert.ok(!shelf.classList.contains('is-stale'));
  // loadHome: the server's hero and picks replace the remembered ones; a failure goes back to a cold start's states.
  const home = slice('async function loadHome(', '// "Ready to watch"');
  assert.match(home, /shelves\.replaceChildren\(\.\.\.rows\);[\s\S]{0,600}?\$\("#view-home"\)\.classList\.remove\("is-snapshot"\);\s+keepHomeSnapshot\(\{ hero: data\.hero \|\| null, picks: \{ for_you: data\.for_you\.slice\(0, SNAPSHOT_CARDS\)/);
  assert.match(home, /if \(\$\("#view-home"\)\.classList\.contains\("is-snapshot"\)\) \{\n[^\n]*\n\s+\$\("#view-home"\)\.classList\.remove\("is-snapshot"\);\n\s+shelves\.replaceChildren\(\);\n\s+heroLoading\(\);/);
});

test('the snapshot is kept per account and merged, in the app only', () => {
  const tab = app({ inApp: false, username: 'owner' });
  tab.ctx.keepHomeSnapshot({ hero: { title: 'X' } });
  assert.equal(tab.local.getItem('clearstream.home-snapshot'), null, 'a browser tab keeps nothing');
  const a = app({ username: 'owner' });
  a.ctx.keepHomeSnapshot({ hero: { title: 'X' } });
  a.ctx.keepHomeSnapshot({ continue: [larchmere(10)], ups: [] });
  const snap = a.stored('clearstream.home-snapshot');
  assert.deepEqual([snap.v, snap.user, snap.at, snap.hero.title, snap.continue[0].position], [1, 'owner', NOW, 'X', 10]);
  a.ctx.state.username = 'kid';
  a.ctx.keepHomeSnapshot({ continue: [] });
  assert.deepEqual(Object.keys(a.stored('clearstream.home-snapshot')).sort(), ['at', 'continue', 'user', 'v'], 'another account starts afresh');
  a.ctx.state.username = null;
  a.ctx.keepHomeSnapshot({ hero: { title: 'Y' } });
  assert.equal(a.stored('clearstream.home-snapshot').user, 'kid', 'no account, nothing written');
  // Bounded: loadContinue keeps at most SNAPSHOT_CARDS cards.
  assert.match(slice('async function loadContinue(', '// The player streams'), /keepHomeSnapshot\(\{ continue: data\.slice\(0, SNAPSHOT_CARDS\), ups: \(Array\.isArray\(ups\) \? ups : \[\]\)\.slice\(0, SNAPSHOT_CARDS\) \}\);/);
});

test('a return opens the page left within 30 minutes, at its scroll position, but never the player', () => {
  const a = app({ username: 'owner' });
  Object.assign(a.ctx.state, { csrf: 't', view: 'movies' });
  a.ctx.location.hash = '#/movies?genre=Drama&title=movie/603&watch=4512';
  a.ctx.window.scrollY = 912.4;
  a.ctx.document.hidden = true;
  a.listeners.visibilitychange();
  const last = a.stored('clearstream.last-screen');
  assert.deepEqual(last, { user: 'owner', at: NOW, hash: '#/movies?genre=Drama&title=movie/603', y: 912 });
  assert.equal(typeof a.listeners['window:pagehide'], 'function', 'also kept as the page goes away');

  a.ctx.location.hash = '';
  assert.equal(a.ctx.restoreLastScreen('owner'), true);
  assert.equal(a.ctx.location.hash, '#/movies?genre=Drama&title=movie/603');
  const entry = a.ctx.history.state.entry;
  assert.equal(a.session.getItem(`clearstream.scroll.${entry}`), '912', 'route() scrolls back there (restoreScroll)');

  const no = (hash, now = NOW, user = 'owner') => { a.ctx.location.hash = hash; return a.ctx.restoreLastScreen(user, now); };
  assert.equal(no('', NOW + 30 * 60000), false, 'over 30 minutes: Home');
  assert.equal(no('', NOW, 'kid'), false, 'another account: its own Home');
  assert.equal(no('#/title/movie/tt0133093'), false, 'a link the person followed wins');
  assert.equal(no('#/search?q=it'), false);
  const tab = app({ inApp: false, stored: { 'clearstream.last-screen': last } });
  assert.equal(tab.ctx.restoreLastScreen('owner'), false, 'a browser tab opens where its address says');
  Object.assign(tab.ctx.state, { csrf: 't', view: 'home', username: 'owner' });
  tab.ctx.keepLastScreen();
  assert.deepEqual(tab.stored('clearstream.last-screen'), last, 'and keeps nothing');
});

test('the service worker is registered in the app only, on a secure origin, never in the Expo web view', async () => {
  const registered = [];
  const nav = { serviceWorker: { register: async (...args) => { registered.push(args); return {}; } } };
  const a = app();
  await a.ctx.registerShellWorker(nav);
  assert.equal(JSON.stringify(registered), JSON.stringify([['/sw.js', { scope: '/', updateViaCache: 'none' }]]));
  assert.equal(app({ inApp: false }).ctx.registerShellWorker(nav), null);
  const insecure = app();
  insecure.ctx.isSecureContext = false;
  assert.equal(insecure.ctx.registerShellWorker(nav), null);
  const expo = app();
  expo.ctx.ReactNativeWebView = {};
  assert.equal(expo.ctx.registerShellWorker(nav), null);
  assert.equal(a.ctx.registerShellWorker({}), null, 'no service workers: nothing');
  const failing = { serviceWorker: { register: async () => { throw new Error('SecurityError'); } } };
  assert.equal(await a.ctx.registerShellWorker(failing), null, 'a refusal is only a warning');
  assert.match(source, /\(globalThis\.requestIdleCallback \|\| \(\(run\) => setTimeout\(run, 2000\)\)\)\(\(\) => registerShellWorker\(\)\);/);
});

test('a rollback past day 17, from the page: /sw.js answers 404, so the worker and its shells go (the film fragments stay)', async () => {
  // register() with the worker's own script resolves without asking the server (the spec's Register, step 6), so the
  // page asks for /sw.js itself (a 304 on a server that has it: tests/test_d17_shell_worker.py).
  const run = async ({ status, inApp = true, register = 'ok' } = {}) => {
    const a = app({ inApp });
    const seen = { fetch: [], unregister: 0, deleted: [] };
    const registration = { unregister: async () => { seen.unregister++; return true; } };
    const store = new FakeStorage();
    for (const name of ['clearstream-shell-B1', 'clearstream-frag:42-1-a-x']) await store.open(name);
    a.ctx.caches = { keys: () => store.keys(), delete: (name) => { seen.deleted.push(name); return store.delete(name); } };
    a.ctx.fetch = async (url, init) => {
      seen.fetch.push([url, init]);
      if (status === 'down') throw new TypeError('Load failed');
      return { status }; // a Response can't be made with a 304, and the page reads only the status
    };
    const nav = { serviceWorker: {
      register: async () => { if (register === 'ok') return registration; throw new TypeError('bad HTTP response code (404)'); },
      getRegistration: async () => registration,
    } };
    const result = await a.ctx.registerShellWorker(nav);
    return { result, seen, keys: await store.keys(), registration };
  };
  const rolled = await run({ status: 404 });
  assert.equal(rolled.result, null);
  assert.deepEqual(JSON.stringify(rolled.seen.fetch), JSON.stringify([['/sw.js', { credentials: 'same-origin', cache: 'no-cache' }]]));
  assert.equal(rolled.seen.unregister, 1);
  assert.deepEqual([rolled.seen.deleted, rolled.keys], [['clearstream-shell-B1'], ['clearstream-frag:42-1-a-x']]);
  assert.equal((await run({ status: 410 })).seen.unregister, 1, 'a 410 too');
  assert.equal((await run({ status: 404, register: 'fail' })).seen.unregister, 1, 'a refused register still finds the old registration');
  for (const [status, why] of [[200, 'the server has its worker'], [304, 'unchanged'], [502, 'the NAS restarting'], ['down', 'offline']]) {
    const kept = await run({ status });
    assert.equal(kept.result, kept.registration, why);
    assert.deepEqual([kept.seen.unregister, kept.seen.deleted], [0, []], why);
  }
  const tab = await run({ status: 404, inApp: false });
  assert.deepEqual([tab.result, tab.seen.fetch, tab.seen.unregister], [null, [], 0], 'a browser tab never registers, never asks');
});

test('a remembered Home this build can\'t draw is forgotten; it never stops app.js from starting', () => {
  // A card without its file (an older snapshot's shape, a damaged value): drawing it throws inside libraryCard.
  const a = app({ stored: { 'clearstream.home-snapshot': snapshot({ continue: [{ position: 5, duration: 10 }] }) } });
  assert.equal(a.painted(), null);
  assert.equal(a.local.getItem('clearstream.home-snapshot'), null, 'forgotten: the next start is a plain one');
  assert.deepEqual([a.els['#main'].inert, a.els['#appbar'].inert, a.els['#tabbar'].inert], [false, false, false]);
  assert.ok(!a.els['#view-home'].classList.contains('is-snapshot'));
  assert.ok(!a.els['#continue-shelf'].classList.contains('is-stale'));
  assert.equal(a.calls.heroLoading, 1);
});

// ---------- day 17 review fixes: the session check with no NAS to answer it ----------
const apiError = (status, body = null) => Object.assign(new Error(`HTTP ${status}`), { status, body });
const reachNote = (a) => a.body.children.find((c) => c instanceof El && c.classList.contains('reach-note')) || null;
// Day 18 (U18-9): an unreachable NAS is asked after 1 s, then every 2 s (REACH_FAST_MS); a busy one keeps 3, 6, 15, 30.
const reachTimers = (a) => a.calls.timers.filter((t) => [1000, 2000, 3000, 5000, 6000, 15000, 30000].includes(t.ms)).map((t) => t.ms);
const signedIn = { authenticated: true, username: 'owner', csrf_token: 't' };
const lastLeft = { user: 'owner', at: NOW - 60000, hash: '#/home', y: 640 };

test('offline at the start: the remembered Home stays, dimmed, with true words, and comes back once online', async () => {
  // Item 1: the cached shell loads with no network; the failed check used to show sign-in and forget this Home.
  const a = app({ stored: { 'clearstream.home-snapshot': snapshot(), 'clearstream.last-screen': lastLeft } });
  assert.equal(a.painted(), 'owner');
  a.ctx.navigator.onLine = false;
  a.ctx.sessionAnswer = apiError(0);
  await a.ctx.startApp();
  assert.deepEqual(a.calls.auth, [], 'no sign-in form for someone signed in');
  assert.ok(a.local.getItem('clearstream.home-snapshot') && a.local.getItem('clearstream.last-screen'), 'nothing forgotten');
  assert.deepEqual([a.els['#main'].inert, a.els['#appbar'].inert, a.els['#tabbar'].inert], [true, true, true], 'still the remembered Home: nothing pressable behind it');
  assert.ok(a.els['#continue-shelf'].classList.contains('is-stale'));
  const note = reachNote(a);
  assert.equal(note.attrs.role, 'alert');
  assert.deepEqual(note.children.map((c) => c.textContent), ['You’re offline.', 'Try again']);
  assert.equal(a.els['#continue-shelf'].querySelector('.snapshot-note').textContent, 'Not updated', 'not "Updating…": nothing is');
  assert.equal(a.calls.enter, 0);
  assert.deepEqual(reachTimers(a), [1000]);
  assert.equal(a.listeners.all['window:online'].length, 1);
  // Back online: asked again; the server's answer makes the remembered Home usable, as on a good start.
  a.ctx.navigator.onLine = true;
  a.ctx.sessionAnswer = signedIn;
  a.listeners.all['window:online'][0]();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(a.calls.enter, 1);
  assert.equal(reachNote(a), null, 'the words go with the trouble');
  assert.deepEqual([a.els['#main'].inert, a.els['#appbar'].inert, a.els['#tabbar'].inert], [false, false, false]);
  assert.equal(a.els['#continue-shelf'].querySelector('.snapshot-note').textContent, 'Updating…', 'now it is');
  assert.equal(a.ctx.location.hash, '#/home', 'and the left page is restored');
  assert.deepEqual([a.listeners.all['window:online'].length, a.listeners.all.visibilitychange.length], [0, 1], 'only keepLastScreen still listens');
});

test('a 502 while a deploy restarts the NAS: the splash says so, Try again asks again, and it keeps asking', async () => {
  const a = app(); // no remembered Home: the splash is up
  assert.equal(a.painted(), null);
  a.ctx.sessionAnswer = apiError(502);
  await a.ctx.startApp();
  assert.deepEqual(a.calls.auth, []);
  assert.equal(reachNote(a).children[0].textContent, 'Can’t reach your library.');
  assert.equal(a.els['#boot'].querySelector('.boot-bar').hidden, true, 'no loading bar while nothing is loading');
  // Try again: the button says what is happening while the check is out.
  let answer;
  a.ctx.refreshSession = () => new Promise((resolve, reject) => { answer = { resolve, reject }; });
  const button = reachNote(a).children[1];
  button.attrs.onclick();
  // Day 18 (U18-9): busy, with the label kept ("Trying…" changed the note's width), the spinner shown by styles.css.
  assert.deepEqual([button.textContent, button.attrs['aria-busy']], ['Try again', 'true']);
  const first = answer;
  button.attrs.onclick(); // a second press while it asks: no second check
  assert.equal(answer, first);
  answer.reject(apiError(503));
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual([button.textContent, button.attrs['aria-busy']], ['Try again', undefined]);
  // The press counted as asked again (no `again`), so the next step follows: 1 s, then 2 s.
  assert.deepEqual(reachTimers(a), [1000, 2000], 'and again later');
  // Hidden (the app left the screen): the timer doesn't ask; coming back on screen does.
  a.ctx.document.hidden = true;
  let asked = 0;
  a.ctx.refreshSession = async () => { asked++; return signedIn; };
  a.calls.timers.at(-1).fn();
  assert.equal(asked, 0);
  a.ctx.document.hidden = false;
  a.listeners.all.visibilitychange.at(-1)();
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual([asked, a.calls.enter, reachNote(a)], [1, 1, null]);
  // The words follow the answer.
  assert.equal(a.ctx.reachText(apiError(429)), 'Your library is busy.');
  assert.equal(a.ctx.reachText(apiError(0), { onLine: true }), 'Can’t reach your library.');
  assert.equal(a.ctx.reachText(apiError(500)), 'Your library couldn’t start the app.');
});

test('only a real "not signed in" answer shows sign-in and forgets the remembered Home', async () => {
  for (const answer of [apiError(401), { authenticated: false, setup_required: false }]) {
    const a = app({ stored: { 'clearstream.home-snapshot': snapshot(), 'clearstream.last-screen': lastLeft } });
    a.ctx.sessionAnswer = answer;
    await a.ctx.startApp();
    assert.deepEqual(a.calls.auth, [answer instanceof Error ? undefined : false]);
    assert.deepEqual([a.local.getItem('clearstream.home-snapshot'), a.local.getItem('clearstream.last-screen')], [null, null]);
    assert.equal(a.els['#continue-shelf'].children.length, 0, 'nobody\'s Home under the form');
    assert.equal(a.els['#main'].inert, false);
    assert.equal(reachNote(a), null);
    assert.equal(a.calls.enter, 0);
    if (answer instanceof Error) assert.equal(a.els['#login-error'].textContent, 'message for 401');
  }
});

test('openPlayer: QUIET_WORDS is set before anything that reads it can run (no temporal dead zone)', () => {
  // Item 4 (a read of openPlayer, unchanged): recover() and load() read QUIET_WORDS, a const declared late in the body.
  // They are const arrows defined after the body's only top-level await, and the first load() is called after the
  // declaration; nothing at the body's top level awaits in between, so no event or timer can run them earlier.
  const body = slice('async function openPlayer(', '// Day 15 (docs/IOS-PLAYBACK.md "Day 15: player", item 3)');
  const lines = body.split('\n');
  const at = (re) => lines.findIndex((l) => re.test(l));
  const declared = at(/^ {2}const QUIET_SAY_MS = 2500, QUIET_WORDS = /);
  const firstLoad = at(/^ {2}load\(resume\);/);
  const lastAwait = lines.findLastIndex((l, i) => i < declared && /^ {2}\S/.test(l) && /\bawait\b/.test(l));
  assert.ok(declared > 0 && firstLoad > declared, 'declared before the first load');
  for (const name of ['recover', 'load']) {
    const defined = at(new RegExp(`^ {2}const ${name} = (async )?\\(`));
    assert.ok(defined > lastAwait, `${name} is defined after the last top-level await`);
  }
  assert.ok(!lines.slice(0, declared).some((l) => /^ {2}(recover|load)\(/.test(l)), 'never called at the top level before it');
});

test('day 18, PT-59: a Continue answer landing after a sign-out, or another sign-in, is never remembered', async () => {
  // docs/SECURITY.md "Day 18": loadContinue kept its answer after the await with no look at who was signed in, and
  // showAuth kept state.username, so an /api/playback answer landing 2.5 s after a sign-out wrote that account's row
  // back into the remembered Home (2/2 in the pentest); the next launch on a shared phone painted it.
  const late = (a) => {
    let answer;
    a.ctx.cachedApi = (path) => (path === '/api/playback' ? new Promise((resolve) => { answer = resolve; }) : Promise.resolve([]));
    return (rows) => answer(rows);
  };
  // The real showAuth, with what it touches outside this harness stubbed.
  const signedOut = (a) => {
    const el = () => Object.assign(new El(), { value: '' });
    const own = a.ctx.$;
    Object.assign(a.ctx, { clearResponses: () => {}, stopDownloadsPolling: () => {}, closeMenu: () => {}, setChrome: () => {}, showLock: () => {},
      accountTiles: () => {}, // day 32: the sign-in page's remembered-account tiles
      route: () => {}, // day 27 (PT-92): showAuth ends with route(), which, signed out, only clears the address
      typeaheadForget: new Set(), // day 23 review (B1): the search boxes' sign-out hook
      $: (sel, root) => own(sel, root) ?? el() });
    Object.assign(a.ctx.state, { saved: new Map(), homeSeq: 0, accounts: [], browse: { seq: 0 }, library: { seq: 0 } });
    vm.runInContext(slice('function showAuth(', '// What the sign-in forms say'), a.ctx);
    a.ctx.showAuth();
  };
  const a = app({ username: 'owner' });
  a.els['#continue-shelf'].isConnected = true;
  a.ctx.state.csrf = 't1';
  const answer = late(a);
  const loading = a.ctx.loadContinue();
  signedOut(a);
  assert.deepEqual([a.ctx.state.csrf, a.ctx.state.username], [null, null], 'showAuth forgets who was signed in');
  answer([larchmere(5820)]);
  await loading;
  assert.equal(a.local.getItem('clearstream.home-snapshot'), null, 'nothing remembered for a signed-out start');
  assert.equal(a.els['#continue-shelf'].children.length, 0, 'nor drawn under the sign-in form');
  // Another account signed in before the old answer landed: its remembered Home doesn't get the old account's row.
  const b = app({ username: 'owner' });
  b.ctx.state.csrf = 't1';
  const answerB = late(b);
  const loadingB = b.ctx.loadContinue();
  Object.assign(b.ctx.state, { csrf: 't2', username: 'kid' });
  answerB([larchmere(5820)]);
  await loadingB;
  assert.equal(b.local.getItem('clearstream.home-snapshot'), null);
  // The same sign-in still current: kept, as before.
  const c = app({ username: 'owner' });
  c.ctx.state.csrf = 't1';
  const answerC = late(c);
  const loadingC = c.ctx.loadContinue();
  answerC([larchmere(5820)]);
  await loadingC;
  assert.equal(c.stored('clearstream.home-snapshot').continue[0].position, 5820);
});
