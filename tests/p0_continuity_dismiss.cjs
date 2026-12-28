'use strict';
// P0: "Pick up where you left off" × dismiss is ephemeral, never destructive. Verifies both fast Node VM behavior and
// real headless Chrome (desktop 1440x900 + phone 390x844):
//   1. Clicking or activating × hides the prompt immediately, fires ZERO DELETE /api/playback/* requests,
//      shows ZERO removal toasts, reveals the title in the Continue watching shelf below (un-deduplicated),
//      and moves focus cleanly instead of stranding it on <body>.
//   2. Cross-account isolation: showAuth() clears both in-memory and sessionStorage dismissal state, and
//      dismissals are strictly scoped to state.username.
//   3. Fresh prompt recovery: watching to a new position/timestamp or starting a new session lets the
//      prompt reappear naturally.
//   4. Explicit Hide from Continue watching (··· overflow menu / card remove) on Continue watching cards
//      continues to call DELETE /api/playback/:id with Undo as before.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/p0_continuity_dismiss.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const DESKTOP = { viewport: { width: 1440, height: 900 } };
const PHONE = { viewport: { width: 390, height: 844 }, mobile: true };
const svg = (c) => `data:image/svg+xml,${encodeURIComponent(`<svg xmlns="http://www.w3.org/2000/svg" width="320" height="180"><rect width="320" height="180" fill="${c}"/></svg>`)}`;

const source = fs.readFileSync('app/static/app.js', 'utf8');
const slice = (from, to) => {
  const start = source.indexOf(from), end = source.indexOf(to, start);
  assert.ok(start >= 0 && end > start, `${from} … ${to}`);
  return source.slice(start, end);
};

// ---------- Synthetic fixtures (no real show or account names) ----------
const HERO_TITLE = {
  id: 'tt9000001', kind: 'movie', title: 'Film Alpha', year: '2024', rating: '7.9', runtime: '104 min',
  description: 'Synthetic hero film.', poster: svg('#1b2a38'), backdrop: svg('#101922'),
  genres: ['Drama'], cast: [], directors: [], country: 'US', episodes: [], trailer: null,
};
const mediaItem = (id, title) => ({
  id, title, kind: 'video', mime: 'video/mp4', size: 1e9, mtime: 1796680000,
  rel_path: `Synthetic/${title}`, has_poster: false, browser_playable: true,
});
const SHOW_A_EP = (pos = 900, at = 1796680000) => ({
  media_id: 901, position: pos, duration: 3000, played_at: at, updated_at: at,
  media: mediaItem(901, 'Show.A.S01E01.mp4'),
  display: { title: 'Show A', subtitle: 'S1 E1 · Pilot', kind: 'series', title_id: 'tt9000101', season: 1, episode: 1, backdrop: svg('#162634'), poster: svg('#162634') },
});
const FILM_B = (pos = 1200, at = 1796675000) => ({
  media_id: 902, position: pos, duration: 5400, played_at: at, updated_at: at,
  media: mediaItem(902, 'Film.Beta.mp4'),
  display: { title: 'Film Beta', subtitle: '2023', kind: 'movie', title_id: 'tt9000102', backdrop: svg('#24201a'), poster: svg('#24201a') },
});

// ---------- 1. Fast Node VM tests ----------
class FakeStore {
  constructor() { this.map = new Map(); }
  getItem(k) { return this.map.has(k) ? this.map.get(k) : null; }
  setItem(k, v) { this.map.set(k, String(v)); }
  removeItem(k) { this.map.delete(k); }
}
class FakeEl {
  constructor(tag, attrs = {}) {
    this.tag = tag; this.attrs = { ...attrs }; this.dataset = { ...(attrs.dataset || {}) };
    this.children = []; this.style = {}; this.listeners = {};
    this.classList = { add: () => {}, remove: () => {}, contains: () => false };
  }
  get className() { return this.attrs.class || ''; }
  get ariaLabel() { return this.attrs['aria-label'] || ''; }
  get textContent() { return this.children.map((c) => (typeof c === 'string' ? c : c.textContent)).join(''); }
  set textContent(v) { this.children = [String(v)]; }
  append(...kids) { kids.flat().filter((k) => k != null && k !== false).forEach((k) => { if (k instanceof FakeEl) k.parent = this; this.children.push(k); }); }
  replaceChildren(...kids) { this.children = []; this.append(...kids); }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return this.attrs[k] ?? null; }
  addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
  remove() { if (this.parent) this.parent.children = this.parent.children.filter((c) => c !== this); }
  contains(el) { return el === this || this.children.some((c) => c instanceof FakeEl && c.contains(el)); }
  closest(sel) {
    const cls = sel.replace(/^\./, '');
    for (let cur = this; cur; cur = cur.parent) if (cur.className.split(' ').includes(cls)) return cur;
    return null;
  }
  matches(sel) { return sel.includes('button') && this.tag === 'button'; }
  focus() { this._doc && (this._doc.activeElement = this); }
  all(cls) {
    const found = [];
    for (const c of this.children) if (c instanceof FakeEl) {
      if (c.className.split(' ').includes(cls)) found.push(c);
      found.push(...c.all(cls));
    }
    return found;
  }
  querySelector(sel) { return this.all(sel.replace(/^\./, ''))[0] || null; }
  async press() { for (const fn of this.listeners.click || []) await fn(); }
}

function makeVm({ username = 'acct-a', session = new FakeStore() } = {}) {
  const calls = { api: [], toasts: [] };
  const answers = { '/api/playback': [], '/api/playback/next-up': [] };
  const doc = { activeElement: null, body: { dataset: {} }, title: '' };
  const shelfRoot = new FakeEl('div', { id: 'continue-shelf' });
  shelfRoot.isConnected = true;
  shelfRoot._doc = doc;
  const noopEl = () => new Proxy({ value: '', dataset: {}, classList: { add() {}, remove() {}, contains: () => false } }, {
    get: (t, k) => (k in t ? t[k] : () => {}),
  });
  const ctx = vm.createContext({
    Map, Set, Promise, Date, URLSearchParams,
    sessionGeneration: 1, pending: new Map(), // day 41 r4: a card and a sign-in keep to their session
    state: { csrf: 'tok-a', username, saved: new Map(), follows: new Map(), tracked: new Map(), homeSeq: 0, browse: { seq: 0 }, library: { seq: 0 }, accounts: [], continuityDismissed: null },
    sessionStorage: session,
    localStorage: new FakeStore(),
    h: (tag, attrs, ...kids) => { const el = new FakeEl(tag, attrs || {}); el._doc = doc; el.append(...kids); return el; },
    icon: (name) => new FakeEl('svg', { class: `icon-${name}` }),
    posterEl: () => new FakeEl('div', { class: 'poster' }),
    artAttrs: (src) => ({ src }), // Day 38: the resume card asks for the title's art first
    cardMenu: () => ({ more: new FakeEl('button'), close: () => {} }),
    attachCardPreview: () => {},
    openPlayer: () => {},
    openTitle: () => {},
    fmtBytes: (n) => `${n} B`,
    toast: (msg, kind) => calls.toasts.push({ msg, kind }),
    setTimeout: () => 0, clearTimeout: () => {},
    document: doc,
    location: { hash: '', pathname: '/' },
    history: { state: null, replaceState() {} },
    WIDE_CARD_SIZES: '340px', HOME_TTL: 60000, SNAPSHOT_CARDS: 12,
    hintContinue: () => {}, keepHomeSnapshot: () => {}, routeSignal: () => undefined,
    isAbort: (ex) => ex?.name === 'AbortError',
    api: async (path, opts = {}) => { calls.api.push(`${opts.method || 'GET'} ${path}`); },
    cachedApi: async (path) => answers[path],
    responses: new Map(),
    shelf: (label, cards) => { const el = new FakeEl('section', { class: 'shelf' }); el.label = label; el.append(...cards); return el; },
    $: (sel, root) => (root ? root.querySelector(sel) : sel === '#continue-shelf' ? shelfRoot : noopEl()),
    $$: (sel, root) => (root ? root.all(sel.replace(/^\./, '')) : []),
    clearResponses: () => {}, forgetHomeSnapshot: () => { try { session.removeItem('clearstream.continuity-dismissed'); } catch {} },
    forgetNewEpisodes: () => {}, typeaheadForget: new Set(), stopDownloadsPolling: () => {},
    closeMenu: () => {}, setChrome: () => {}, showLock: () => {}, accountTiles: () => {}, route: () => {},
  });
  ctx.globalThis = ctx;
  vm.runInContext(slice('function showAuth(', '// What the sign-in forms say'), ctx);
  vm.runInContext(slice('function episodeText(', '// The watch point'), ctx);
  vm.runInContext(slice('function libraryCard(', '// The player streams files directly'), ctx);
  // Day 48 (#202): loadContinue's draw goes through the app's own whenFree (held only while a press is down; none here),
  // the real code, not a stand-in: a stand-in hid that this file's page lacked it (CI run 3364).
  vm.runInContext(slice('const cardKey = (c)', "// Day 48 (the desk's c-shift case)"), ctx);
  vm.runInContext(slice('function whenFree(', '// Before the session check'), ctx);
  vm.runInContext(slice('const pressEnd = ', 'function pressDown('), ctx);
  return { ctx, shelfRoot, answers, calls, session, doc };
}

test('VM: clicking × on Pick up where you left off is ephemeral (zero DELETE, zero toast, reveals title in Continue watching)', async () => {
  const vmEnv = makeVm();
  vmEnv.answers['/api/playback'] = [SHOW_A_EP(), FILM_B()];
  await vmEnv.ctx.loadContinue();

  const surface = vmEnv.shelfRoot.querySelector('.continuity-surface');
  assert.ok(surface, 'continuity surface rendered initially');
  const hideBtn = surface.querySelector('.continuity-hide');
  assert.equal(hideBtn.getAttribute('aria-label'), 'Dismiss', 'calm non-destructive aria-label');
  assert.equal(hideBtn.getAttribute('title'), 'Hide for now', 'calm non-destructive title');
  assert.doesNotMatch(hideBtn.getAttribute('aria-label'), /Continue watching|Remove|Delete/i);

  // Initially deduplicated: only Film Beta is inside the Continue watching shelf.
  const initialShelfTitles = vmEnv.shelfRoot.querySelector('.shelf').all('card-title').map((n) => n.textContent);
  assert.deepEqual(initialShelfTitles, ['Film Beta']);

  // Activate × while focused.
  hideBtn.focus();
  await hideBtn.press();

  assert.deepEqual(vmEnv.calls.api, [], 'zero DELETE or mutation API calls on ephemeral dismiss');
  assert.deepEqual(vmEnv.calls.toasts, [], 'zero destructive removal toast on ephemeral dismiss');
  assert.equal(vmEnv.shelfRoot.querySelector('.continuity-surface'), null, 'continuity surface hidden immediately');

  // Show A drops cleanly into the Continue watching shelf right below!
  const afterShelfTitles = vmEnv.shelfRoot.querySelector('.shelf').all('card-title').map((n) => n.textContent);
  assert.deepEqual(afterShelfTitles, ['Show A', 'Film Beta'], 'dismissed lead is revealed in Continue watching');
  assert.ok(vmEnv.shelfRoot.contains(vmEnv.doc.activeElement), 'focus moved cleanly onto Continue watching card');
  assert.equal(vmEnv.doc.activeElement.querySelector('.card-title')?.textContent, 'Show A');
});

test('VM: a sole item held behind a press is drawn when the press ends, even after another held draw throws', async () => {
  const env = makeVm();
  env.answers['/api/playback'] = [SHOW_A_EP(900, 1796680000)];
  // A press is down whose node a redraw already took away: every late draw waits for its end (pressDown/whenFree).
  const p = env.ctx.state.tap = { who: env.ctx.sessionGeneration + env.ctx.state.username, target: { isConnected: false }, waits: [] };
  env.ctx.whenFree(() => { throw new Error('another row broke'); });
  await env.ctx.loadContinue();
  assert.equal(env.shelfRoot.querySelector('.continuity-surface'), null, 'held while the press is down');
  vm.runInContext('pressEnd', env.ctx)(new AbortController(), p, null)({ type: 'click' }); // (a const: not on ctx)
  assert.ok(env.shelfRoot.querySelector('.continuity-surface'), 'the sole item is drawn at the press end');
  assert.deepEqual(p.waits, '', 'nothing is left waiting');
});

test('VM: sole Continue Watching item never vanishes on × dismiss, and cross-account isolation + fresh progress work', async () => {
  const sharedSession = new FakeStore();
  const a = makeVm({ username: 'acct-a', session: sharedSession });
  a.answers['/api/playback'] = [SHOW_A_EP(900, 1796680000)];
  await a.ctx.loadContinue();
  assert.ok(a.shelfRoot.querySelector('.continuity-surface'), 'sole item shown in continuity surface');
  assert.equal(a.shelfRoot.querySelector('.shelf'), null, 'shelf deduplicated when only item is lead');

  await a.shelfRoot.querySelector('.continuity-hide').press();
  assert.deepEqual(a.calls.api, [], 'zero API mutations');
  assert.equal(a.shelfRoot.querySelector('.continuity-surface'), null, 'prompt dismissed');
  assert.deepEqual(a.shelfRoot.querySelector('.shelf').all('card-title').map((n) => n.textContent), ['Show A'], 'sole item drops into Continue watching shelf instead of vanishing');

  // Watching further (new position/timestamp) lets a fresh prompt appear cleanly.
  a.answers['/api/playback'] = [SHOW_A_EP(1500, 1796680900)];
  await a.ctx.loadContinue();
  assert.ok(a.shelfRoot.querySelector('.continuity-surface'), 'new watch progress brings back fresh resume prompt');

  // Dismiss again, then sign out via showAuth() -> dismissal cleared from state AND sessionStorage.
  await a.shelfRoot.querySelector('.continuity-hide').press();
  assert.ok(sharedSession.getItem('clearstream.continuity-dismissed'), 'dismissal persisted in sessionStorage for current session');
  a.ctx.showAuth();
  assert.equal(a.ctx.state.continuityDismissed, null, 'showAuth clears in-memory dismissal');
  assert.equal(sharedSession.getItem('clearstream.continuity-dismissed'), null, 'showAuth clears sessionStorage dismissal');

  // Even without showAuth(), Account A's sessionStorage record never leaks to Account B.
  sharedSession.setItem('clearstream.continuity-dismissed', JSON.stringify({ user: 'acct-a', key: '901:1796680900:1796680900:1500' }));
  const b = makeVm({ username: 'acct-b', session: sharedSession });
  b.answers['/api/playback'] = [SHOW_A_EP(1500, 1796680900)];
  await b.ctx.loadContinue();
  assert.ok(b.shelfRoot.querySelector('.continuity-surface'), 'Account A dismissal must never leak to Account B');
});

test('VM: sessionStorage SecurityError/QuotaExceededError, corrupt JSON, setIdentity scrub, and forgetHomeSnapshot sync', async () => {
  // 1. Throwing sessionStorage falls back cleanly to in-memory dismissal and never throws on showAuth/forgetHomeSnapshot.
  const brokenStore = {
    getItem() { throw Object.assign(new Error('SecurityError'), { name: 'SecurityError' }); },
    setItem() { throw Object.assign(new Error('QuotaExceededError'), { name: 'QuotaExceededError' }); },
    removeItem() { throw Object.assign(new Error('SecurityError'), { name: 'SecurityError' }); },
  };
  const env = makeVm({ username: 'acct-a', session: brokenStore });
  vm.runInContext(slice('let lastScreenTimer = 0;\nfunction forgetHomeSnapshot(', '// The page the person is on'), env.ctx);
  env.answers['/api/playback'] = [SHOW_A_EP(900, 1796680000)];
  await env.ctx.loadContinue();
  assert.ok(env.shelfRoot.querySelector('.continuity-surface'));
  await env.shelfRoot.querySelector('.continuity-hide').press();
  assert.equal(env.shelfRoot.querySelector('.continuity-surface'), null, 'in-memory dismissal still works when sessionStorage throws');
  assert.ok(env.ctx.state.continuityDismissed, 'in-memory record populated');
  env.ctx.forgetHomeSnapshot();
  assert.equal(env.ctx.state.continuityDismissed, null, 'forgetHomeSnapshot clears in-memory dismissal too');

  // 2. Corrupt JSON in sessionStorage ("{", "123") never throws and does not suppress the prompt.
  for (const bad of ['{', '123', 'null', '[]']) {
    const store = new FakeStore();
    store.setItem('clearstream.continuity-dismissed', bad);
    const c = makeVm({ username: 'acct-a', session: store });
    c.answers['/api/playback'] = [SHOW_A_EP(900, 1796680000)];
    await c.ctx.loadContinue();
    assert.ok(c.shelfRoot.querySelector('.continuity-surface'), `corrupt sessionStorage (${bad}) must not break or suppress prompt`);
  }

  // 3. setIdentity scrubs foreign or corrupt sessionStorage records on account change, while preserving same-account reload.
  const store = new FakeStore();
  const recA = JSON.stringify({ user: 'acct-a', key: '901:1796680000:1796680000:900' });
  store.setItem('clearstream.continuity-dismissed', recA);
  const sEnv = makeVm({ username: null, session: store });
  sEnv.ctx.document.documentElement = { dataset: {} };
  sEnv.ctx.avatar = () => new FakeEl('span');
  sEnv.ctx.accountTiles = () => {};
  vm.runInContext(slice('function setIdentity(', 'function accountTiles('), sEnv.ctx);
  // Same-account reload (state.username null -> 'acct-a'): preserves acct-a's record.
  sEnv.ctx.setIdentity({ username: 'acct-a', csrf_token: 'tok-a', admin: false, accounts: [] });
  assert.equal(store.getItem('clearstream.continuity-dismissed'), recA, 'same-account reload keeps dismissal');
  // Multi-tab switch to acct-b: scrubs acct-a's sessionStorage record and resets state.continuityDismissed.
  sEnv.ctx.state.continuityDismissed = { user: 'acct-a', key: 'x' };
  sEnv.ctx.setIdentity({ username: 'acct-b', csrf_token: 'tok-b', admin: false, accounts: [] });
  assert.equal(sEnv.ctx.state.continuityDismissed, null, 'setIdentity resets in-memory dismissal on account change');
  assert.equal(store.getItem('clearstream.continuity-dismissed'), null, 'setIdentity scrubs foreign account sessionStorage');
  // Corrupt JSON scrubbed on account change too.
  store.setItem('clearstream.continuity-dismissed', '{');
  sEnv.ctx.setIdentity({ username: 'acct-a', csrf_token: 'tok-a', admin: false, accounts: [] });
  assert.equal(store.getItem('clearstream.continuity-dismissed'), null, 'setIdentity scrubs corrupt JSON');
});

// ---------- 2. Real headless Chrome: Desktop (1440x900) ----------
test('Chrome desktop (1440x900): × ephemerally dismisses prompt, reveals title in Continue watching, preserves focus, isolates accounts, and keeps explicit Remove working', { skip }, async () => {
  let user = 'acct-a';
  let playback = [SHOW_A_EP(900, 1796680000), FILM_B(1200, 1796675000)];
  const answers = {
    '/api/auth/session': () => ({
      authenticated: true, setup_required: false, username: user, csrf_token: `tok-${user}`, admin: false,
      accounts: [{ username: user === 'acct-a' ? 'acct-b' : 'acct-a', avatar: '1:215', asks: false }],
    }),
    '/api/auth/switch': (req) => {
      user = req.body?.username || 'acct-b';
      return {
        authenticated: true, setup_required: false, username: user, csrf_token: `tok-${user}`, admin: false,
        accounts: [{ username: user === 'acct-a' ? 'acct-b' : 'acct-a', avatar: '0:175', asks: false }],
      };
    },
    '/api/playback': () => playback,
    '/api/playback/next-up': [],
    '/api/playback/901': (req) => {
      if (req.method === 'DELETE') playback = playback.filter((p) => p.media.id !== 901);
      return {};
    },
    '/api/entertainment/recommendations': { hero: HERO_TITLE, for_you: [HERO_TITLE], explore: [], personalized: true, stale: false },
  };

  const b = await launch({ ...DESKTOP, answers });
  try {
    await b.open('#/home');
    await b.waitFor(() => document.querySelector('#continue-shelf .continuity-surface'), { what: 'continuity surface on desktop' });

    const before = await b.evaluate(() => ({
      eyebrow: document.querySelector('.continuity-eyebrow')?.textContent?.trim(),
      title: document.querySelector('.continuity-title')?.textContent?.trim(),
      hideAria: document.querySelector('.continuity-hide')?.getAttribute('aria-label'),
      hideTitle: document.querySelector('.continuity-hide')?.getAttribute('title'),
      shelfTitles: [...document.querySelectorAll('section.shelf[aria-label="Continue watching"] .card-title')].map((el) => el.textContent.trim()),
    }));
    assert.equal(before.eyebrow, 'Pick up where you left off');
    assert.equal(before.title, 'Show A');
    assert.equal(before.hideAria, 'Dismiss');
    assert.equal(before.hideTitle, 'Hide for now');
    assert.deepEqual(before.shelfTitles, ['Film Beta'], 'Show A deduplicated from shelf while shown in prompt');

    // Keyboard activation (focus × -> Enter): prompt vanishes, ZERO DELETE requests, ZERO toast, Show A revealed in shelf, focus moves cleanly.
    const reqsBefore = b.requests.length;
    await b.announcements({ clear: true });
    await b.evaluate(() => document.querySelector('#continue-shelf .continuity-hide').focus());
    await b.key('Enter');
    await b.waitFor(() => !document.querySelector('#continue-shelf .continuity-surface')
      && document.querySelectorAll('section.shelf[aria-label="Continue watching"] .card').length === 2, { what: 'prompt dismissed and title revealed in Continue watching' });

    const newReqs = b.requests.slice(reqsBefore);
    assert.equal(newReqs.filter((r) => r.method === 'DELETE' || r.path.startsWith('/api/playback')).length, 0,
      `expected zero playback mutations on × dismiss, got ${JSON.stringify(newReqs)}`);
    const toasts = await b.evaluate(() => [...document.querySelectorAll('.toast')].map((t) => t.textContent.trim()));
    assert.deepEqual(toasts, [], 'no removal toast shown on ephemeral × dismiss');
    const live = (await b.announcements()).map((a) => a.text).filter(Boolean);
    assert.ok(!live.some((t) => /Hidden|Removed|Continue watching/i.test(t)), `unexpected live announcement: ${JSON.stringify(live)}`);

    const after = await b.evaluate(() => ({
      shelfTitles: [...document.querySelectorAll('section.shelf[aria-label="Continue watching"] .card-title')].map((el) => el.textContent.trim()),
      activeTag: document.activeElement?.tagName?.toLowerCase(),
      activeLabel: document.activeElement?.getAttribute?.('aria-label') || '',
      isBody: document.activeElement === document.body,
    }));
    assert.deepEqual(after.shelfTitles, ['Show A', 'Film Beta'], 'Show A revealed as first card in Continue watching');
    assert.equal(after.isBody, false, 'focus must not be stranded on <body>');
    assert.match(after.activeLabel, /Resume Show A/, `focus moved to Show A card, got ${JSON.stringify(after)}`);

    // Same-session reload keeps the prompt dismissed for the same item/position.
    await b.send('Page.navigate', { url: 'about:blank' });
    await b.open('#/home');
    await b.waitFor(() => document.querySelectorAll('section.shelf[aria-label="Continue watching"] .card').length === 2, { what: 'dismissal persists in same tab session' });
    assert.equal(await b.evaluate(() => !!document.querySelector('#continue-shelf .continuity-surface')), false, 'still dismissed in same session');

    // Switch account to acct-b via account menu -> dismissal cleared, acct-b sees the prompt cleanly!
    await b.click('.avatar-btn');
    await b.waitFor(() => document.querySelector('#account-menu').matches(':popover-open'), { what: 'account menu open' });
    await b.click('#account-menu button[aria-label="Switch to acct-b"]');
    await b.waitFor(() => document.querySelector('#home-hero:not(.is-loading) h1')
      && document.querySelector('#continue-shelf .continuity-surface'), { what: 'acct-b sees fresh continuity surface' });
    assert.equal(await b.evaluate(() => sessionStorage.getItem('clearstream.continuity-dismissed')), null, 'sessionStorage cleared on account switch');

    // Watch updated progress: dismiss on acct-b, then advance Show A progress -> fresh prompt reappears.
    await b.click('#continue-shelf .continuity-hide');
    await b.waitFor(() => !document.querySelector('#continue-shelf .continuity-surface'), { what: 'acct-b dismissed prompt' });
    // Simulate multi-tab account switch (server cookie changed to acct-a in another tab) + reload -> setIdentity scrubs acct-b's sessionStorage!
    user = 'acct-a';
    await b.send('Page.navigate', { url: 'about:blank' });
    await b.open('#/home');
    await b.waitFor(() => document.querySelector('#home-hero:not(.is-loading) h1')
      && document.querySelector('#continue-shelf .continuity-surface'), { what: 'multi-tab switch + reload shows fresh prompt for acct-a' });
    assert.equal(await b.evaluate(() => sessionStorage.getItem('clearstream.continuity-dismissed')), null, 'setIdentity scrubbed stale acct-b dismissal on reload');

    // Dismiss on acct-a, then advance Show A progress -> fresh prompt reappears.
    await b.click('#continue-shelf .continuity-hide');
    await b.waitFor(() => !document.querySelector('#continue-shelf .continuity-surface'), { what: 'acct-a dismissed prompt' });
    playback = [SHOW_A_EP(1600, 1796681000), FILM_B(1200, 1796675000)];
    await b.send('Page.navigate', { url: 'about:blank' });
    await b.open('#/home');
    await b.waitFor(() => document.querySelector('#home-hero:not(.is-loading) h1')
      && document.querySelector('#continue-shelf .continuity-surface'), { what: 'updated progress restores fresh prompt' });

    // Explicit removal via Continue watching card (dismiss prompt first so Show A is in shelf, then click card's explicit remove control).
    await b.click('#continue-shelf .continuity-hide');
    await b.waitFor(() => !document.querySelector('#continue-shelf .continuity-surface')
      && document.querySelectorAll('section.shelf[aria-label="Continue watching"] .card').length === 2, { what: 'Show A in shelf for explicit hide' });
    const beforeDelete = b.requests.length;
    await b.evaluate(() => document.querySelector('section.shelf[aria-label="Continue watching"] .continue-wrap .card-remove').click());
    await b.waitFor(() => document.querySelector('section.shelf[aria-label="Continue watching"] .continue-hidden'), { what: 'Undo tile after explicit hide' });
    const deletes = b.requests.slice(beforeDelete).filter((r) => r.method === 'DELETE' && r.path === '/api/playback/901');
    assert.equal(deletes.length, 1, 'explicit Continue watching hide still fires DELETE /api/playback/901');

    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('Chrome desktop (1440x900): empty #continue-shelf redraw while focused moves focus cleanly to hero action without TypeError', { skip }, async () => {
  let playback = [SHOW_A_EP(900, 1796680000)];
  const answers = {
    '/api/playback': () => playback,
    '/api/playback/next-up': [],
    '/api/playback/901': { position: 900, duration: 3000, updated_at: 1796680000 },
    '/api/media/901/playback-info': { direct: true, duration: 3000, video: { width: 1920, height: 1080, codec: 'h264' }, audio: [] },
    '/api/media/901/subtitles': [],
    '/api/entertainment/recommendations': { hero: HERO_TITLE, for_you: [HERO_TITLE], explore: [], personalized: true, stale: false },
  };
  const b = await launch({ ...DESKTOP, answers });
  try {
    await b.open('#/home');
    await b.waitFor(() => document.querySelector('#home-hero:not(.is-loading) .hero-actions .btn')
      && document.querySelector('#continue-shelf .continuity-play'), { what: 'hero and continuity surface ready' });

    // Focus inside #continue-shelf -> open player -> playback empties (finished/removed elsewhere) -> close player -> shelf redraws empty while focused.
    await b.evaluate(() => document.querySelector('#continue-shelf .continuity-play').focus());
    await b.key('Enter');
    await b.waitFor(() => document.querySelector('#player-dialog[open]'), { what: 'player open' });
    playback = [];
    await b.evaluate(() => { const real = Date.now; Date.now = () => real() + 120000; });
    await b.key('Escape');
    await b.waitFor(() => !document.querySelector('#player-dialog[open]')
      && document.querySelector('#continue-shelf').children.length === 0, { what: 'player closed and continue-shelf redrawn empty' });

    const landed = await b.evaluate(() => ({
      isHeroBtn: document.activeElement === document.querySelector('#home-hero .hero-actions .btn'),
      isBody: document.activeElement === document.body,
      activeText: document.activeElement?.textContent?.trim() || '',
    }));
    assert.equal(landed.isBody, false, `focus must not strand on <body>: ${JSON.stringify(landed)}`);
    assert.equal(landed.isHeroBtn, true, `focus must land on #home-hero .hero-actions .btn, got ${JSON.stringify(landed)}`);
    assert.deepEqual(await b.errors(), [], 'zero TypeError or page errors when #continue-shelf redraws empty while focused');
  } finally {
    await b.close();
  }
});

// ---------- 3. Real headless Chrome: Phone (390x844) ----------
test('Chrome phone (390x844): × hides prompt cleanly without deleting sole item; ··· overflow menu still hides from Continue watching', { skip }, async () => {
  let playback = [SHOW_A_EP(900, 1796680000)];
  const answers = {
    '/api/playback': () => playback,
    '/api/playback/next-up': [],
    '/api/playback/901': (req) => {
      if (req.method === 'DELETE') playback = [];
      return {};
    },
    '/api/entertainment/recommendations': { hero: HERO_TITLE, for_you: [HERO_TITLE], explore: [], personalized: true, stale: false },
  };

  const b = await launch({ ...PHONE, answers });
  try {
    await b.open('#/home');
    await b.waitFor(() => document.querySelector('#home-hero:not(.is-loading) h1')
      && document.querySelector('#continue-shelf .continuity-surface'), { what: 'continuity surface on phone' });

    const btnBox = await b.evaluate(() => {
      const r = document.querySelector('#continue-shelf .continuity-hide').getBoundingClientRect();
      return { w: Math.round(r.width), h: Math.round(r.height) };
    });
    assert.ok(btnBox.w >= 36 && btnBox.h >= 36, `dismiss button tappable: ${JSON.stringify(btnBox)}`);

    const reqsBefore = b.requests.length;
    await b.click('#continue-shelf .continuity-hide');
    await b.waitFor(() => !document.querySelector('#continue-shelf .continuity-surface')
      && document.querySelectorAll('section.shelf[aria-label="Continue watching"] .card').length === 1, { what: 'sole item revealed in Continue watching on phone' });

    const deletesAfterDismiss = b.requests.slice(reqsBefore).filter((r) => r.method === 'DELETE');
    assert.equal(deletesAfterDismiss.length, 0, 'zero DELETE requests on phone × tap');

    // Explicit ··· overflow menu -> "Hide from Continue watching" still works 100% on phone!
    await b.click('section.shelf[aria-label="Continue watching"] .card-more');
    await b.waitFor(() => document.querySelector('.card-menu:not([hidden]) button'), { what: 'overflow menu open on phone' });
    const reqsBeforeExplicit = b.requests.length;
    await b.click('.card-menu:not([hidden]) button');
    await b.waitFor(() => document.querySelector('section.shelf[aria-label="Continue watching"] .continue-hidden'), { what: 'in-place Undo tile on phone' });
    const explicitDeletes = b.requests.slice(reqsBeforeExplicit).filter((r) => r.method === 'DELETE' && r.path === '/api/playback/901');
    assert.equal(explicitDeletes.length, 1, '··· overflow menu still fires DELETE /api/playback/901');

    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});
