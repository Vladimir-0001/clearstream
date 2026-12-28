// Frontend-perf (round 2 audit): boot prefetch, Home data caching, toasts and artwork sizing.
// Run: node --test tests/*.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('app/static/app.js', 'utf8');
const bootSource = fs.readFileSync('app/static/boot.js', 'utf8');
const html = fs.readFileSync('app/static/index.html', 'utf8');
const slice = (from, to) => source.slice(source.indexOf(from), source.indexOf(to));

function runBoot(hash) {
  const fetched = [];
  const ctx = vm.createContext({
    URLSearchParams, decodeURIComponent, encodeURIComponent, Date, Map,
    location: { hash },
    fetch: (path, opts) => { fetched.push({ path, opts }); return Promise.resolve({ path }); },
  });
  ctx.window = ctx;
  vm.runInContext(bootSource, ctx);
  return { ctx, fetched: fetched.map((f) => f.path), opts: fetched.map((f) => f.opts) };
}

test('boot.js starts the session check and a linked title at the same path app.js will ask for', () => {
  const ctx = vm.createContext({ URLSearchParams, decodeURIComponent, Object });
  vm.runInContext(slice('const ROUTES = {', 'const hashFor'), ctx);
  vm.runInContext('const titleUrl = (t) => `/api/entertainment/title/${t.kind}/${t.id}`;', ctx);
  const appPath = (hash) => {
    const wanted = ctx.parseHash(hash).params.get('title');
    const [, kind, id] = (wanted || '').match(/^(movie|series)\/(.+)$/) || [];
    return kind ? vm.runInContext(`titleUrl(${JSON.stringify({ kind, id })})`, ctx) : null;
  };
  for (const hash of ['#/title/movie/tt8100019', '#/movies?genre=Drama&title=movie/603', '#/home?title=series%2Ftt0475784&watch=12',
    '#/title/series/tt%2F1', '#title/movie/tt1', '#/watch/4512', '#/title/movie/..%2F..%2Fauth%2Fdevices', '#/home?title=movie/tmdb:603', '', '#/library', '#/home?title=person/1', '#/title/%E0%A4%A']) {
    const { fetched, opts } = runBoot(hash);
    assert.equal(fetched[0], '/api/auth/session', hash);
    assert.equal(opts[0].credentials, 'same-origin');
    const expected = appPath(hash), id = expected?.split('/').slice(5).join('/');
    // A plain id is prefetched at app.js's exact path; one that would need encoding is not prefetched at all.
    assert.equal(fetched[1] ?? null, expected && encodeURIComponent(id) === id ? expected : null, hash);
    assert.ok(fetched.length <= 2);
  }
});

test('the shell runs boot.js first: before the stylesheets (which would hold a classic script) and app.js', () => {
  const boot = html.indexOf('<script src="/static/boot.js"></script>');
  assert.ok(boot > 0);
  assert.ok(boot < html.indexOf('<link rel="stylesheet"'));
  assert.ok(boot < html.indexOf('<script type="module" src="/static/app.js'));
});

function apiContext(boot) {
  const calls = [];
  const ctx = vm.createContext({
    __boot: boot, Date, DOMException, console: { warn() {} },
    state: { csrf: null }, showAuth: () => calls.push('showAuth'),
    fetch: (path) => { calls.push(path); return Promise.resolve({ status: 200, ok: true, json: async () => ({ fresh: path }), headers: new Map() }); },
  });
  vm.runInContext(slice('class ApiError', '// One controller per rendered page'), ctx);
  return { ctx, calls };
}

test('api() answers the first GET for a prefetched path from boot.js, once, and only within 15 s', async () => {
  const prefetched = { status: 200, ok: true, json: async () => ({ prefetched: true }), headers: new Map() };
  const boot = { at: Date.now(), responses: new Map([['/api/auth/session', Promise.resolve(prefetched)]]) };
  const { ctx, calls } = apiContext(boot);
  assert.deepEqual({ ...(await ctx.api('/api/auth/session')) }, { prefetched: true });
  assert.deepEqual(calls, [], 'no second session request');
  assert.deepEqual({ ...(await ctx.api('/api/auth/session')) }, { fresh: '/api/auth/session' }, 'used once');
  boot.responses.set('/api/x', Promise.resolve(prefetched));
  await ctx.api('/api/x', { method: 'POST' });
  assert.equal(boot.responses.has('/api/x'), true, 'writes never take a prefetched GET');
  boot.at = Date.now() - 16000;
  assert.deepEqual({ ...(await ctx.api('/api/x')) }, { fresh: '/api/x' }, 'a stale prefetch is dropped');
  assert.equal(boot.responses.has('/api/x'), false);
});

test('signing in or out drops boot prefetches', () => {
  assert.match(slice('function clearResponses()', 'function cachedApi('), /globalThis\.__boot\?\.responses\.clear\(\)/);
});

// Day 35 P0 (docs/UI.md "Day 35: the dock survives toasts"): on a page the host is never an open popover (the iPhone
// app hid its dock for one), so a toast there changes no top layer at all; in a modal it stays shown between toasts.
test('the toast host stays in the top layer between toasts in a dialog, and never enters it on a page', () => {
  const calls = [];
  const body = { name: 'body', isConnected: true, open: true, append(child) { child.parentElement = this; calls.push('move'); } };
  const sheet = { name: 'sheet', isConnected: true, open: true, append(child) { child.parentElement = this; calls.push('move'); } };
  const host = {
    parentElement: body, childElementCount: 1, shown: false,
    showPopover() { this.shown = true; calls.push('show'); },
    hidePopover() { this.shown = false; calls.push('hide'); },
    matches() { return this.shown; },
  };
  const ctx = vm.createContext({ $: () => host, document: { body } });
  vm.runInContext(slice('const openModals =', 'new MutationObserver('), ctx);
  ctx.placeToasts();
  host.childElementCount = 0; // the toast left
  ctx.placeToasts();
  host.childElementCount = 1; // the next toast
  ctx.placeToasts();
  assert.deepEqual(calls, [], 'on a page: no top-layer change, no open popover');
  vm.runInContext('openModals.push(globalThis.sheet)', Object.assign(ctx, { sheet }));
  ctx.placeToasts();
  host.childElementCount = 0;
  ctx.placeToasts();
  host.childElementCount = 1;
  ctx.placeToasts();
  assert.deepEqual(calls, ['move', 'show'], 'in a dialog: one show; no top-layer toggling per toast');
  sheet.open = false; // the sheet closed with the toast up
  ctx.placeToasts();
  assert.deepEqual(calls, ['move', 'show', 'hide', 'move'], 'back on the page: closed, in <body>, still showing as a plain layer');
  assert.equal(host.shown, false);
});

test('toast Dismiss and Undo have 44 px hit areas on touch', () => {
  const css = fs.readFileSync('app/static/styles.css', 'utf8');
  const block = css.slice(css.indexOf('@media (pointer: coarse) {\n  .toast-close,'));
  assert.match(block, /\.toast-close::before,\n\s+\.toast-action::before \{\n\s+content:\s*"";\n\s+position:\s*absolute;\n\s+inset:\s*-8px;/);
  // 28 px buttons + 2 x 8 px = 44 px.
  assert.match(css, /\.toast-close \{[^}]*width:\s*28px;[^}]*height:\s*28px;/);
});

test('Home reads are cached for a minute, tied to the page signal, and forgotten by writes that change them', async () => {
  const { ctx, calls } = apiContext(undefined);
  await ctx.cachedApi('/api/playback', 60000);
  await ctx.cachedApi('/api/playback', 60000);
  assert.deepEqual(calls, ['/api/playback'], 'a revisit within a minute asks nothing');
  await ctx.api('/api/media/4/warm', { method: 'POST' });
  await ctx.cachedApi('/api/playback', 60000);
  assert.equal(calls.filter((c) => c === '/api/playback').length, 1, 'unrelated writes keep it');
  for (const write of ['/api/playback/4', '/api/entertainment/recommendations/dismiss/movie/tt1', '/api/follows/tt2', '/api/entertainment/watchlist/movie/tt1']) {
    await ctx.api(write, { method: 'PUT' });
    await ctx.cachedApi('/api/playback', 60000);
  }
  assert.equal(calls.filter((c) => c === '/api/playback').length, 5, 'each related write forgets it');
  const home = slice('async function loadHome(', '// "Ready to watch"');
  assert.match(home, /cachedApi\("\/api\/entertainment\/recommendations", HOME_TTL, \{ signal: routeSignal\(\) \}\)/);
  // Day 40: the hero also stays for the same title in a new answer (kind:id); the cached answer still compares by identity.
  assert.match(home, /const sameHero = [^;]*data === state\.homeShown/);
  for (const [fn, path] of [['loadContinue', '/api/playback'], ['loadNewEpisodes', '/api/follows/new?group=show']]) {
    const start = source.indexOf(`async function ${fn}(`), body = source.slice(start, source.indexOf('\n}\n', start));
    assert.ok(body.includes(`cachedApi("${path}", HOME_TTL, { signal: routeSignal() })`), fn);
    assert.ok(body.includes('if (isAbort(ex)) return;'), fn);
  }
});

test('Continue watching keeps its row when the answer is unchanged', async () => {
  let answer = [{ media: { id: 1 } }];
  const root = { isConnected: true, renders: 0, replaceChildren() { this.renders++; }, classList: { remove() {} } };
  const ctx = vm.createContext({ $: () => root, cachedApi: async () => answer, routeSignal: () => null, HOME_TTL: 60000,
    hintContinue: () => {}, // day 32 (tests/d32_new_episodes_browser.cjs)
    whenFree: (draw) => draw(), // day 48: no press is down (tests/d48_home_keep_tap_browser.cjs holds one)
    keepHomeSnapshot: () => {}, SNAPSHOT_CARDS: 12, // day 17 (tests/d17_relaunch.cjs)
    state: { csrf: 'signed-in' }, // day 18 (PT-59): loadContinue keeps only its own sign-in's answer
    isAbort: () => false, shelf: () => ({}), continueCard: () => ({}),
    continueLead: () => null, rememberShelf() {}, // 4b: no point with a position here (docs/STREAMING.md)
    continueCards: (data) => data.map(() => ({})) }); // day 16: the cards, with next-up entries (tests/d16_upnext.cjs)
  const start = source.indexOf('async function loadContinue(');
  vm.runInContext(source.slice(start, source.indexOf('\n}\n', start) + 3), ctx);
  await ctx.loadContinue(); await ctx.loadContinue();
  assert.equal(root.renders, 1);
  answer = [];
  await ctx.loadContinue();
  assert.equal(root.renders, 2);
});

test('artwork sizes are capped at 2x density: a 3x phone picks the 828 px backdrop, not 1280', () => {
  const ctx = vm.createContext({ URL, URLSearchParams, devicePixelRatio: 3 });
  vm.runInContext(slice('const ART_WIDTHS', 'const WIDE_CARD_SIZES'), ctx);
  assert.equal(ctx.capSizes('100vw', 3), 'calc(100vw * 0.667)');
  assert.equal(ctx.capSizes('(max-width: 600px) 75vw, 340px', 3), '(max-width: 600px) calc(75vw * 0.667), calc(340px * 0.667)');
  assert.equal(ctx.capSizes('(max-width: 700px) 100vw, min(1000px, 100vw - 32px)', 3),
    '(max-width: 700px) calc(100vw * 0.667), calc(min(1000px, 100vw - 32px) * 0.667)');
  for (const dpr of [1, 2]) assert.equal(ctx.capSizes('100vw', dpr), '100vw');
  assert.equal(ctx.capSizes(null, 3), null);
  assert.equal(ctx.artAttrs('https://images.metahub.space/background/medium/tt1/img', '100vw').sizes, 'calc(100vw * 0.667)');
});

function checkDockFilters(css) {
  const values = [];
  const clean = css.replace(/\/\*[\s\S]*?\*\//g, '');
  for (const [, selector, body] of clean.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    if (!/\.tabbar\b/.test(selector)) continue;
    const declarations = [...body.matchAll(/(?:^|;)\s*(?:-webkit-)?backdrop-filter\s*:\s*([^;]*)/gi)];
    if (declarations.length) values.push(declarations.map(([, value]) => value.trim().toLowerCase()));
  }
  // The support rule comes first. The accessibility override can only turn the filter off.
  assert.deepEqual(values, [['blur(20px) saturate(1.5)'], ['none']], 'one active dock filter followed by one off override');
}

test('the dock guard catches a second filter in the off rule or a spaced property', () => {
  const live = '.tabbar { backdrop-filter:blur(20px) saturate(1.5); }';
  const off = '.tabbar { backdrop-filter:none; }';
  for (const prefix of ['', '-webkit-']) {
    const extra = prefix + 'backdrop-filter:blur(3px);';
    assert.throws(() => checkDockFilters(live + off.replace('}', extra + '}')), /one active dock filter/);
    assert.throws(() => checkDockFilters(live + off + '.tabbar {' + extra.replace(':', ' :') + '}'), /one active dock filter/);
  }
});

test('the app bar and tab bar scroll without backdrop-filter; the hero placeholder reserves the phone hero minimum; the fade is short', () => {
  const css = fs.readFileSync('app/static/styles.css', 'utf8');
  const rules = (selector) => [...css.matchAll(new RegExp(`(^|\\n)\\s*${selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')} \\{([^}]*)\\}`, 'g'))].map((m) => m[2]);
  // Day 29 round 8 (the owner's floating dock; UI.md "Day 29: round 8"): the phone dock may blur, its small area only,
  // inside @supports with a near-solid fill outside it; the full-width app bar still may not (its 2.6x cost).
  for (const selector of ['.appbar', '.tabbar']) {
    const found = rules(selector);
    assert.ok(found.length, selector);
    for (const body of found) assert.ok(!/^\s*(-webkit-)?backdrop-filter:/m.test(body) || selector === '.tabbar', selector);
  }
  assert.ok(rules('.hero-art').some((body) => /transition:\s*opacity 200ms/.test(body)));
  // Day 34 (the glass top bar, UI.md "Day 34: the glass top bar"): the one exception is the `.appbar::before` layer, which is
  // hidden until the page scrolls (tests/d29_ui_r8.cjs D pins that it is the only one and where it lives).
  for (const [, selector, body] of css.matchAll(/([^{}]+)\{([^{}]*)\}/g))
    if (/\.appbar\b/.test(selector) && selector.replace(/\/\*[\s\S]*?\*\//g, '').trim() !== '.appbar::before') assert.ok(!/^\s*(-webkit-)?backdrop-filter:/m.test(body), selector);
  checkDockFilters(css);
  assert.match(css, /@supports \(backdrop-filter: blur\(1px\)\) \{\n\s+\.tabbar \{/, 'only where blur is supported');
  // Day 29 round 6 (docs/UI.md): the phone hero has one fixed height, loading or loaded, so the rows never move (CLS).
  const phone = /@media \(max-width: 767px\) \{[\s\S]*?\n {2}\.hero \{([^}]*)\}/.exec(css);
  assert.match(phone?.[1] ?? '', /\n\s+height:\s*clamp\(/, 'the phone hero has a fixed height');
  assert.ok(!/\.hero\.is-loading \{[^}]*height/.test(css), 'no height of its own while loading');
});
