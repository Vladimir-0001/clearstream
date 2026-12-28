// Day 20, Pick up here (docs/EPISODES.md "Day 20: Pick up here"; the owner's pick, docs/ROADMAP.md item 1, option A on a
// laptop): when another screen of this account saved the newest point in Continue watching less than 30 minutes ago and
// the film isn't finished, Home opens with it as the hero: "From your iPhone · 4 min ago", how far, Continue here
// (one press; the player asks the server for the point) and Not now (the normal hero; remembered per account). These run
// app.js's pick-up code (pickupFrom, pickUp, renderPickup, pickupGone) and the real loadHome on small fakes. The server's
// side (`saved_from`): tests/test_d20_pickup.py. The TV's (option B): apps/tv-web/tests/pickup20.test.js.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d20_pickup.cjs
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

class El {
  constructor(tag = 'div', cls = '') {
    this.tag = tag; this.children = []; this.dataset = {}; this.attrs = {}; this.listeners = {}; this.parent = null;
    this.style = {}; this.isConnected = true; this.focused = 0;
    this.set = new Set(cls.split(' ').filter(Boolean));
    const set = this.set;
    this.classList = { add: (...c) => c.forEach((x) => set.add(x)), remove: (...c) => c.forEach((x) => set.delete(x)), contains: (c) => set.has(c),
      toggle: (c, on) => (on ? set.add(c) : set.delete(c)) };
  }
  get className() { return [...this.set].join(' '); }
  set className(v) { this.set.clear(); String(v).split(' ').filter(Boolean).forEach((c) => this.set.add(c)); }
  get textContent() { return this.children.map((c) => (typeof c === 'string' ? c : c.textContent)).join(''); }
  set textContent(v) { this.children = [String(v)]; }
  append(...kids) { kids.flat().filter((k) => k != null && k !== false).forEach((k) => { if (k instanceof El) k.parent = this; this.children.push(k); }); }
  replaceChildren(...kids) { this.children = []; this.append(...kids); }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return this.attrs[k]; }
  addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
  focus() { this.focused++; }
  all(cls) {
    const found = [];
    for (const c of this.children) if (c instanceof El) {
      if (c.set.has(cls) || c.tag === cls) found.push(c);
      found.push(...c.all(cls));
    }
    return found;
  }
  querySelector(sel) { return this.all(sel.split(' ').at(-1).replace(/^\./, ''))[0] || null; }
  async press() { for (const fn of this.listeners.click || []) await fn(); }
}
class Store {
  constructor() { this.map = new Map(); }
  getItem(k) { return this.map.has(k) ? this.map.get(k) : null; }
  setItem(k, v) { this.map.set(k, String(v)); }
  removeItem(k) { this.map.delete(k); }
}

const NOW = Date.parse('2026-11-25T21:30:00Z');
const media = (id, title) => ({ id, title, kind: 'video', mime: 'video/x-matroska', size: 1, mtime: 1 });
// Dune: Part Two at 1:12:04 of 2:46:00, saved by the iPhone 4 minutes before this answer, as the owner's mockup shows it.
const dune = (over = {}) => ({ media: media(7, 'Dune.Part.Two.2024.mkv'), position: 4324, duration: 9960, played_at: NOW / 1000 - 240,
  display: { title: 'Dune: Part Two', subtitle: '2024', kind: 'movie', title_id: 'tt15239678', backdrop: 'https://image.tmdb.org/dune2.jpg' },
  saved_from: { screen: 'iPhone', here: false, ago: 240 }, ...over });
const larkspur = (over = {}) => ({ media: media(9, 'Larkspur.S02E03.mkv'), position: 600, duration: 1800, played_at: NOW / 1000 - 600,
  display: { title: 'Larkspur', subtitle: 'S2 E3 · rory/lena', kind: 'series', title_id: 'tt8100002' },
  saved_from: { screen: 'Windows PC', here: true, ago: 600 }, ...over });
const HERO = { id: 'tt0133093', kind: 'movie', title: 'The Matrix' };

function app({ wide = true, username = 'owner', stored = {} } = {}) {
  const hero = new El('section', 'hero is-loading'), shelves = new El('div'), home = new El('div', 'view-home');
  const els = { '#home-hero': hero, '#home-shelves': shelves, '#view-home': home };
  const local = new Store();
  for (const [k, v] of Object.entries(stored)) local.setItem(k, JSON.stringify(v));
  const calls = { feature: [], library: 0, loading: 0, player: [], timers: [], asks: [], later: [] };
  const ctx = vm.createContext({
    state: { username, csrf: 't', view: 'home', homeSeq: 0, homeOwner: username, homeShown: undefined, saved: new Map() },
    localStorage: local, Date: { now: () => ctx.now }, now: NOW, JSON, Math, Number, String, Array, Promise, URLSearchParams, encodeURIComponent,
    matchMedia: (q) => ({ matches: wide && q === '(min-width: 768px) and (hover: hover)' }),
    $: (sel, root) => (root ? root.querySelector(sel) : els[sel] ?? null),
    h: (tag, attrs, ...kids) => { const el = new El(tag, attrs?.class || ''); el.attrs = { ...(attrs || {}) }; el.append(...kids); return el; },
    icon: (name) => new El('svg', `icon-${name}`),
    artAttrs: (url) => ({ src: url }),
    openPlayer: (item, opener, series, opts) => calls.player.push({ item, opener, series, opts }),
    renderFeature: (title) => { hero.classList.remove('is-loading'); calls.feature.push(title); },
    heroLoading: () => { calls.loading++; hero.className = 'hero is-loading'; },
    setInterval: (fn, ms) => { calls.timers.push({ fn, ms }); return calls.timers.length; }, clearInterval: () => {},
    // Day 20 review: the one-shot re-ask (pickupLater); a cleared one is marked, never run.
    setTimeout: (fn, ms) => { calls.later.push({ fn, ms }); return calls.later.length; },
    clearTimeout: (id) => { if (calls.later[id - 1]) calls.later[id - 1].cleared = true; },
    HOME_TTL: 60000, routeSignal: () => undefined,
    responses: new Map(),
    answers: {},
    cachedApi: async (path) => {
      calls.asks.push(path);
      const a = await ctx.answers[path];
      if (a instanceof Error) throw a;
      if (!ctx.responses.has(path)) ctx.responses.set(path, { data: a, at: ctx.now });
      return a;
    },
    // loadHome's surroundings: the real ones are tested in their own files.
    loadContinue: () => {}, loadNewEpisodes: () => {}, keepHomeSnapshot: () => {}, refreshSaved: async () => {},
    readyToWatch: () => {}, picksShelf: (label) => Object.assign(new El('section', 'shelf'), { label }), shelf: () => new El('section', 'shelf'),
    discoveryCard: () => new El(), report: () => {}, toast: () => {}, api: async () => ({}),
    // Day 47: no press is down here, so the hero's fold draws at once (home_press_stable_browser.cjs holds a press).
    homePress: () => (draw) => draw?.(),
    // Day 48: nor is any press held, so a late answer's rows draw at once (d48_home_keep_tap_browser.cjs holds one).
    whenFree: (draw) => draw(), free: async () => {},
  });
  vm.runInContext('function readStored(key) { try { return JSON.parse(localStorage.getItem(key) || "null"); } catch { return null; } }', ctx);
  vm.runInContext(slice('function fmtClock(', 'function sheetFor('), ctx);
  vm.runInContext(slice('async function loadHome(', '// "Ready to watch"'), ctx);
  vm.runInContext(slice('async function featureFromLibrary(', 'function renderFeature('), ctx);
  vm.runInContext(slice('// ---------- Day 20: Pick up here', '// ---------- browse ----------'), ctx);
  const fromLibrary = ctx.featureFromLibrary;
  ctx.featureFromLibrary = () => { calls.library++; };
  return { ctx, hero, local, calls, fromLibrary, current: () => true };
}
const words = (hero) => hero.querySelector('.pickup-where')?.textContent;

test('the phone\'s point 4 min ago is the laptop\'s hero: true words, how far, Continue here and Not now', async () => {
  const a = app();
  a.ctx.answers['/api/playback'] = [dune(), larkspur()];
  assert.equal(await a.ctx.pickUp(a.current), true);
  const { hero } = a;
  assert.ok(hero.classList.contains('is-pickup') && !hero.classList.contains('is-loading'));
  assert.equal(words(hero), 'From your iPhone · 4 min ago', 'paused or left there: never "Playing on"');
  assert.equal(hero.querySelector('.hero-title').textContent, 'Dune: Part Two');
  assert.equal(hero.querySelector('.pickup-progress').textContent, '1:12:04 · 1h 34m left');
  assert.equal(hero.querySelector('.pickup-bar').children[0].style.width, `${(100 * 4324) / 9960}%`);
  assert.equal(hero.querySelector('.hero-art').attrs.src, 'https://image.tmdb.org/dune2.jpg', 'the film\'s own backdrop');
  assert.equal(hero.querySelector('.pickup-episode'), null, 'a film has no episode line');
  const [go, later] = hero.querySelector('.hero-actions').children;
  assert.equal(go.textContent, 'Continue here');
  assert.equal(go.attrs['aria-label'], 'Continue Dune: Part Two here, from 1:12:04');
  assert.equal(later.textContent, 'Not now');
});

test('Continue here is one press, and the point comes from the server (a point saved meanwhile wins)', async () => {
  const a = app();
  a.ctx.answers['/api/playback'] = [dune()];
  await a.ctx.pickUp(a.current);
  const go = a.hero.querySelector('pickup-go');
  await go.press();
  assert.equal(a.calls.player.length, 1);
  const { item, opener, series, opts } = a.calls.player[0];
  assert.equal(item.id, 7);
  assert.ok(!('position' in item), 'the file, never the remembered point');
  assert.equal(opener, go);
  assert.equal(series, null);
  assert.deepEqual(Object.keys(opts), ['known'], 'as a Continue card opens it (tests/d17_relaunch.cjs)');
  assert.equal(opts.known.title, 'Dune: Part Two');
  // openPlayer's own ask for the point (unchanged by day 20) is what makes the press land at the right second.
  const player = slice('async function openPlayer(', '// Only unacknowledged checkpoints survive locally');
  // Lost place (docs/PHONE-REOPEN.md "Unknown place"): the warm answer, else the server's, through askSavedPoint.
  assert.match(player, /askSavedPoint\(warm\?\.progress\)/);
  assert.match(player, /first != null \? first : api\(`\/api\/playback\/\$\{item\.id\}`\)/);
});

test('only when it\'s true: never this screen\'s own point, a finished film, a next episode, an old point or no screen', () => {
  const a = app();
  const pick = (data, received = NOW) => a.ctx.pickupFrom(data, received);
  assert.equal(pick([dune()]).item.media.id, 7);
  assert.equal(pick([dune()]).at, NOW - 240000);
  assert.equal(pick([dune({ saved_from: { screen: 'iPhone', here: true, ago: 240 } })]), null, 'this screen saved it');
  assert.equal(pick([larkspur(), dune()]), null, 'this screen played something since: it is the fresher one');
  assert.equal(pick([dune({ position: 9462 })]), null, 'at 95 %: finished');
  assert.equal(pick([dune({ position: 0 })]), null);
  assert.equal(pick([dune({ up_next: { words: 'Next: S2 E4' } })]), null, 'a next episode: nothing of it was played');
  assert.equal(pick([dune({ saved_from: null })]), null, 'a point from before day 20');
  assert.equal(pick([dune({ saved_from: undefined })]), null, 'an older server');
  assert.equal(pick([dune({ saved_from: { screen: 'iPhone', here: false, ago: 30 * 60 } })]), null, '30 minutes: too old');
  assert.ok(pick([dune({ saved_from: { screen: 'iPhone', here: false, ago: 29 * 60 } })]));
  assert.equal(pick([dune({ saved_from: { screen: 'iPhone', here: false, ago: 29 * 60 } })], NOW - 120000), null, 'a cached answer counts its age');
  assert.equal(pick([]), null);
  assert.equal(pick(null), null);
});

test('an unnamed screen and the minutes: "another screen", "just now", and the words count on while Home is open', async () => {
  const a = app();
  a.ctx.answers['/api/playback'] = [dune({ saved_from: { screen: '', here: false, ago: 40 } })];
  await a.ctx.pickUp(a.current);
  assert.equal(words(a.hero), 'From another screen · just now');
  const tick = a.calls.timers.at(-1);
  assert.equal(tick.ms, 30000);
  a.ctx.now = NOW + 5 * 60000;
  tick.fn();
  assert.equal(words(a.hero), 'From another screen · 5 min ago');
  // Past 30 minutes from the save, it isn't offered any more: the normal hero comes back.
  a.ctx.state.homeShown = { hero: HERO };
  a.ctx.now = NOW + 30 * 60000;
  tick.fn();
  assert.ok(!a.hero.classList.contains('is-pickup'));
  assert.deepEqual(a.calls.feature, [HERO]);
});

// Day 20 review (docs/ROADMAP.md "Lead decisions"): never while the phone may still be playing it. A playing screen
// saves every 5-15 s, so a point under PICKUP_QUIET_MS (30 s) old may still be moving there.
test('never while that screen may still be playing: under 30 s it waits, then asks the server afresh', async () => {
  const a = app();
  const pick = (ago, received = NOW) => a.ctx.pickupFrom([dune({ saved_from: { screen: 'iPhone', here: false, ago } })], received);
  assert.equal(vm.runInContext('PICKUP_QUIET_MS', a.ctx), 30000);
  assert.equal(pick(5), null, 'saved 5 s ago: the phone may still be playing it (was "Playing on your iPhone")');
  assert.equal(pick(29.9), null);
  assert.ok(pick(30), '30 s still: paused or left there');
  assert.equal(pick(20, NOW - 40000), null, 'an answer cached while the point moved is never aged into a pick-up');
  // The phone still plays: Home shows the normal hero and asks again once the point could have been still for 30 s.
  a.ctx.answers['/api/playback'] = [dune({ played_at: NOW / 1000 - 5, saved_from: { screen: 'iPhone', here: false, ago: 5 } })];
  assert.equal(await a.ctx.pickUp(a.current), false);
  assert.ok(!a.hero.classList.contains('is-pickup'), 'no "Continue here" over a film that may still be playing there');
  assert.equal(a.calls.later.length, 1);
  assert.equal(a.calls.later[0].ms, 26000, 'the 25 s left, and a second for the save in flight');
  // It saved again meanwhile (still playing): still nothing, and another wait. The cached answer is never just aged.
  a.ctx.now = NOW + 26000;
  a.ctx.answers['/api/playback'] = [dune({ played_at: NOW / 1000 + 21, saved_from: { screen: 'iPhone', here: false, ago: 5 } })];
  a.calls.later[0].fn();
  await new Promise((r) => setImmediate(r));
  assert.equal(a.calls.asks.filter((p) => p === '/api/playback').length, 2, 'asked the server again');
  assert.ok(!a.hero.classList.contains('is-pickup'));
  assert.equal(a.calls.later.length, 2);
  // Paused there: the next answer's point is 30 s still, and the pick-up is the hero.
  a.ctx.now = NOW + 52000;
  a.ctx.answers['/api/playback'] = [dune({ played_at: NOW / 1000 + 21, saved_from: { screen: 'iPhone', here: false, ago: 31 } })];
  a.calls.later[1].fn();
  await new Promise((r) => setImmediate(r));
  assert.ok(a.hero.classList.contains('is-pickup'));
  assert.equal(words(a.hero), 'From your iPhone · just now');
  // Home again 40 s later, within the read's minute: the cached answer saw the point moving, so no pick-up from it,
  // and the server is asked at once instead.
  const back = app();
  back.ctx.answers['/api/playback'] = [dune({ saved_from: { screen: 'iPhone', here: false, ago: 3 } })];
  await back.ctx.pickUp(back.current);
  back.ctx.now = NOW + 40000;
  assert.equal(await back.ctx.pickUp(back.current), false, 'was the pick-up, from an answer 40 s old');
  assert.equal(back.calls.asks.length, 2);
  assert.equal(back.calls.later.at(-1).ms, 1000);
  assert.ok(back.calls.later[0].cleared, 'one wait at a time');
  // No wait for what would never be a pick-up (this screen's own point, a finished film), on a phone, or off Home.
  const own = app();
  own.ctx.answers['/api/playback'] = [dune({ saved_from: { screen: 'Windows PC', here: true, ago: 2 } })];
  await own.ctx.pickUp(own.current);
  assert.equal(own.calls.later.length, 0);
  const phone = app({ wide: false });
  phone.ctx.answers['/api/playback'] = [dune({ saved_from: { screen: 'iPhone', here: false, ago: 5 } })];
  await phone.ctx.pickUp(phone.current);
  assert.equal(phone.calls.later.length, 0);
  const left = app();
  let here = true;
  left.ctx.answers['/api/playback'] = [dune({ saved_from: { screen: 'iPhone', here: false, ago: 5 } })];
  await left.ctx.pickUp(() => here);
  here = false;
  left.calls.later[0].fn();
  assert.equal(left.calls.asks.length, 1, 'Home left meanwhile: nothing asked');
});

test('a show\'s episode names the episode; "min left" under an hour', async () => {
  const a = app();
  a.ctx.answers['/api/playback'] = [larkspur({ saved_from: { screen: 'Samsung TV', here: false, ago: 90 } })];
  await a.ctx.pickUp(a.current);
  assert.equal(words(a.hero), 'From your Samsung TV · 1 min ago');
  assert.equal(a.hero.querySelector('.pickup-episode').textContent, 'S2 E3 · rory/lena');
  assert.equal(a.hero.querySelector('.pickup-progress').textContent, '10:00 · 20m left');
  assert.equal(a.hero.querySelector('.hero-art').attrs.src, '/api/media/9/thumbnail?v=1', 'no catalog art: the file\'s own frame');
});

test('Not now brings the normal hero back and is remembered for that film, per account, until a later sitting', async () => {
  const a = app();
  a.ctx.state.homeShown = { hero: HERO };
  a.ctx.answers['/api/playback'] = [dune()];
  await a.ctx.pickUp(a.current);
  await a.hero.querySelector('pickup-later').press();
  assert.ok(!a.hero.classList.contains('is-pickup'));
  assert.deepEqual(a.calls.feature, [HERO], 'the picks\' hero');
  const kept = JSON.parse(a.local.getItem('clearstream.pickup-not-now'));
  assert.deepEqual(kept, { user: 'owner', id: 7, at: NOW / 1000 - 240 });
  // Home again: not offered (the phone saved on 10 minutes more meanwhile: the same sitting).
  a.ctx.responses.clear();
  a.ctx.answers['/api/playback'] = [dune({ played_at: NOW / 1000 - 30, saved_from: { screen: 'iPhone', here: false, ago: 30 } })];
  assert.equal(await a.ctx.pickUp(a.current), false);
  assert.ok(!a.hero.classList.contains('is-pickup'));
  // Another film is offered; and another account on this laptop never reads this one's Not now.
  assert.ok(a.ctx.pickupFrom([dune({ media: media(8, 'Arrival.mkv') })], NOW));
  assert.ok(a.ctx.pickupFrom([dune()], NOW, NOW, 'kid'));
  // A sitting more than 30 minutes after the point dismissed is offered again.
  assert.ok(a.ctx.pickupFrom([dune({ played_at: NOW / 1000 - 240 + 1801 })], NOW));
  // A sign-out forgets it (showAuth calls forgetHomeSnapshot first).
  assert.match(slice('function forgetHomeSnapshot(', '// The page the person is on'), /localStorage\.removeItem\("clearstream\.pickup-not-now"\)/);
  assert.match(slice('const PICKUP_KEY', '\n'), /"clearstream\.pickup-not-now"/);
});

test('phones and tablets stay quiet; a pick-up no longer true goes when Home asks again', async () => {
  const phone = app({ wide: false });
  phone.ctx.answers['/api/playback'] = [dune()];
  assert.equal(await phone.ctx.pickUp(phone.current), false);
  assert.ok(!phone.hero.classList.contains('is-pickup'));
  assert.ok(phone.hero.classList.contains('is-loading'), 'the hero is left to loadHome');
  // The laptop played it on since: its own point now, so the pick-up goes; with no picks' hero yet, the placeholder.
  const a = app();
  a.ctx.answers['/api/playback'] = [dune()];
  await a.ctx.pickUp(a.current);
  a.ctx.responses.clear();
  a.ctx.answers['/api/playback'] = [dune({ saved_from: { screen: 'Windows PC', here: true, ago: 2 } })];
  await a.ctx.pickUp(a.current);
  assert.ok(!a.hero.classList.contains('is-pickup'));
  assert.equal(a.calls.loading, 1);
  // A failed read leaves the hero as it is (Continue watching says what failed).
  const b = app();
  b.ctx.answers['/api/playback'] = new Error('HTTP 502');
  assert.equal(await b.ctx.pickUp(b.current), false);
  // A Home left meanwhile draws nothing.
  const c = app();
  c.ctx.answers['/api/playback'] = [dune()];
  assert.equal(await c.ctx.pickUp(() => false), false);
  assert.ok(!c.hero.classList.contains('is-pickup'));
});

test('loadHome: the picks\' hero never draws over a pick-up, and a pick-up that comes later replaces it', async () => {
  const recs = { hero: HERO, for_you: [], explore: [], personalized: true };
  // The pick-up first (the usual order: /api/playback is a local read), then the picks.
  const a = app();
  let answer;
  a.ctx.answers['/api/entertainment/recommendations'] = new Promise((resolve) => { answer = resolve; });
  a.ctx.answers['/api/playback'] = [dune()];
  const home = a.ctx.loadHome();
  await new Promise((r) => setImmediate(r));
  assert.ok(a.hero.classList.contains('is-pickup'));
  assert.ok(a.calls.asks.includes('/api/playback'), 'asked with Home');
  answer(recs);
  await home;
  assert.ok(a.hero.classList.contains('is-pickup'), 'still the pick-up');
  assert.deepEqual(a.calls.feature, [], 'the picks\' hero was not drawn over it');
  assert.equal(a.ctx.state.homeShown, recs, 'kept for Not now');
  await a.hero.querySelector('pickup-later').press();
  assert.deepEqual(a.calls.feature, [HERO]);
  // The picks first, then the pick-up: it takes the hero.
  const b = app();
  let played;
  b.ctx.answers['/api/entertainment/recommendations'] = recs;
  b.ctx.answers['/api/playback'] = new Promise((resolve) => { played = resolve; });
  await b.ctx.loadHome();
  assert.deepEqual(b.calls.feature, [HERO]);
  played([dune()]);
  await new Promise((r) => setImmediate(r));
  assert.ok(b.hero.classList.contains('is-pickup'));
  assert.equal(words(b.hero), 'From your iPhone · 4 min ago');
});

test('the pick-up is drawn in the brand\'s tokens, never periwinkle', () => {
  for (const cls of ['#home-hero.is-pickup .pickup-where', '.hero.is-pickup .pickup-progress', '.hero.is-pickup .pickup-bar span']) {
    assert.ok(css.includes(`${cls} {`), cls);
  }
  const block = css.slice(css.indexOf('/* Day 20, Pick up here'));
  assert.match(block, /color:\s*var\(--brand-aqua\)/);
  assert.match(block, /background:\s*var\(--brand-gradient\)/);
  assert.doesNotMatch(block.slice(0, block.indexOf('.hero.is-pickup .pickup-bar span')), /#8b9bff/i);
  // The pick-up isn't remembered in the iPhone app's Home snapshot (only the server's answer draws it).
  assert.doesNotMatch(slice('// ---------- Day 20: Pick up here', '// ---------- browse ----------'), /keepHomeSnapshot|SNAPSHOT_KEY/);
});

test('no pick: the hero is one of the free shelf\'s first three when the library has them, else any title', async () => {
  const a = app(), film = (id) => ({ title: { id, title: id, poster: '/p' } }), drawn = new Set();
  a.ctx.answers['/api/library?page_size=48'] = { items: ['dark', 'dim', 'bunny', 'spring', 'grey'].map(film) };
  a.ctx.cachedApi = async () => a.ctx.answers['/api/library?page_size=48'];
  a.ctx.renderFeature = (t) => drawn.add(t.id);
  const draw = async (homeShown) => { drawn.clear(); a.ctx.state.homeShown = homeShown; for (let i = 0; i < 200; i++) await a.fromLibrary(a.current); return [...drawn].sort(); };
  assert.deepEqual(await draw({ free: { films: ['bunny', 'spring', 'sintel', 'dark'].map((id) => ({ id })) } }), ['bunny', 'spring']);
  assert.deepEqual(await draw({}), ['bunny', 'dark', 'dim', 'grey', 'spring']);
});
