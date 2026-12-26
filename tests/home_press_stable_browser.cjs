'use strict';
// Day 47 (docs/HOME-PRESS.md): one press on Home is one activation. Home's library read (the hero's fallback when the
// NAS has no hero) answered empty between a Resume's press and its release: the hero folded 496 -> 88 px, Resume moved
// up 408 px under the pointer, the release landed on <main> and no player opened. Now a press on Home locks the hero's
// box until the press ends (its click, its cancel): the answer lands and the hero paints during the press, but its
// height holds, so the target under the pointer stays put. Nothing else waits: another answer lands during the press,
// and a draw for an account that is gone never comes.
// Each test holds the real library answer until the press is down, lets it arrive (the fetch completes), then releases.
// Mouse and touch go through Chrome's own input pipeline (CDP Input.*): trusted events, the browser's own click.
// Run: nice -n 19 node --test tests/home_press_stable_browser.cjs   (CS_STATIC_DIR=<tree>/app/static to run on a base)
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { launch, chrome } = require('./sheet_browser.js');

// Browserless hosts only (CI has no Chromium); the desktop runs every case, none skipped.
const skip = !chrome() && 'no Chrome or Chromium';
// R1 finding 6: a step that never settles (b.open on a page that never loads) outlived the test's timeout and never reached
// its finally, leaving Chrome and its profile behind. A test's signal aborts at its timeout: its Chrome goes then (close
// is safe to call twice, so the finally's own close still runs if the step settles later).
async function browse(t, options) {
  const b = await launch(options);
  if (t.signal.aborted) await b.close();
  else t.signal.addEventListener('abort', () => b.close(), { once: true });
  return b;
}
const LABEL = 'Resume Sandbox Harbour';
const PLAYBACK = [{
  media: { id: 510, kind: 'video', title: 'Sandbox Harbour', mtime: 1, has_poster: false },
  position: 600, duration: 2400, played_at: 1797900000,
  display: { kind: 'movie', title: 'Sandbox Harbour' },
}];
const EMPTY = { items: [], total: 0, page: 1, page_size: 48 };
const page = (title, page_size) => ({ items: [{ kind: 'movie', mtime: 1, resume: null, files: [{ id: 611 }], title }], total: 1, page: 1, page_size });

// An answer the test lets go of: each request waits until release(i, body).
function held(fallback) {
  const asks = [];
  return {
    answer: () => new Promise((r) => asks.push(r)), asked: () => asks.length,
    release: (i = 0, body = fallback) => asks[i]?.(body), all: () => asks.forEach((r) => r(fallback)),
  };
}
function nas(extra = {}) {
  // The hero's fallback: held, then empty (no titles), which folds the hero away.
  const library = held(EMPTY);
  const answers = {
    '/api/playback': PLAYBACK,
    '/api/entertainment/recommendations': { hero: null, for_you: [], explore: [] },
    '/api/library?page_size=48': library.answer,
    ...extra,
  };
  return { answers, library };
}
const until = async (fn, what) => {
  for (let i = 0; i < 300 && !fn(); i++) await wait(50);
  assert.ok(fn(), what);
};

// Resume's centre once it stopped moving (Home's entrance animation done, two equal frames), and a log of the events.
const settle = (b) => b.waitFor(async (label) => {
  const el = document.querySelector(`#continue-shelf button[aria-label="${label}"]`);
  if (!el || el.closest('.view').getAnimations().some((a) => a.pending || a.playState === 'running')) return false;
  if (!document.querySelector('#home-hero.is-loading')) return false; // the hero still waits for the library
  const box = el.getBoundingClientRect(), x = box.x + box.width / 2, y = box.y + box.height / 2;
  for (let i = 0; i < 2; i++) {
    await new Promise(requestAnimationFrame);
    if (el.getBoundingClientRect().y !== box.y || !el.contains(document.elementFromPoint(x, y))) return false;
  }
  window.seen = [];
  for (const type of ['pointerdown', 'pointerup', 'pointercancel', 'click']) {
    addEventListener(type, (e) => window.seen.push({ type, id: e.pointerId, t: performance.now(), trusted: e.isTrusted, resume: el.contains(e.target) }), true);
  }
  // When the hero paints, when its box folds (its height, not a class), and every title it ever drew.
  const hero = document.querySelector('#home-hero'), h = hero.getBoundingClientRect().height;
  window.heroes = [];
  new MutationObserver(() => {
    if (!hero.classList.contains('is-loading')) window.heroes.push(hero.textContent);
  }).observe(hero, { attributes: true, childList: true, subtree: true });
  new ResizeObserver(() => { if (hero.getBoundingClientRect().height < h - 1) window.folded ??= performance.now(); }).observe(hero);
  return { x, y, hero: h, top: el.parentElement.getBoundingClientRect().y }; // its row: the button's own press styling scales it
}, { what: 'a still Resume over a loading hero' }, LABEL);

// The `n`th library answer has arrived (resource timing has it) and two frames went by.
const arrived = (b, n = 1) => b.waitFor(async (n) => {
  const done = performance.getEntriesByType('resource').filter((e) => e.name.includes('/api/library?page_size=48') && e.responseEnd > 0);
  if (done.length < n) return false;
  await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
  return true;
}, { what: 'the library answer' }, n);

const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const where = (b, x, y) => b.evaluate((label, x, y) => {
  const el = document.querySelector(`#continue-shelf button[aria-label="${label}"]`);
  return {
    top: el?.parentElement.getBoundingClientRect().y, under: !!el?.contains(document.elementFromPoint(x, y)),
    hero: document.querySelector('#home-hero').getBoundingClientRect().height,
    painted: !document.querySelector('#home-hero').classList.contains('is-loading'),
  };
}, LABEL, x, y);
const starts = (b) => b.requests.filter((q) => q.path.endsWith('/playback-info')).length;
// The press's listeners still out, from the browser's own listener lists: homeDown's end on the window, and pressWatch's
// (its track, done and hidden) on the document.
async function watchers(b) {
  const ours = [];
  for (const [expression, mark] of [['window', /p\.dead = end/], ['document', /down\.(delete|size)|lost\(\)/]]) {
    const { result } = await b.send('Runtime.evaluate', { expression, objectGroup: 'press' });
    const { listeners } = await b.send('DOMDebugger.getEventListeners', { objectId: result.objectId });
    ours.push(...listeners.filter((l) => mark.test(l.handler?.description || '')).map((l) => l.type));
  }
  await b.send('Runtime.releaseObjectGroup', { objectGroup: 'press' });
  return ours;
}
const PRESS = ['blur', 'click', 'hashchange', 'pageshow', 'pointercancel', 'visibilitychange'];

async function pressAcrossTheAnswer(b, server, down, up, meanwhile = async () => {}) {
  const at = await settle(b);
  assert.ok(server.library.asked(), 'the library read is out before the press');
  await down(at);
  server.library.release();
  await arrived(b);
  await meanwhile();
  const during = await where(b, at.x, at.y);
  const pressed = await watchers(b);
  await up(at);
  await b.waitFor(() => window.folded, { what: 'the hero folding once the press is over' });
  await wait(300);
  const seen = await b.evaluate(() => ({ seen: window.seen, folded: window.folded, open: !!document.querySelector('#player-dialog')?.open }));
  return { at, during, pressed, ...seen };
}

// One press, one click, all on Resume, from the same pointer; the hero folds right after the click, not at a 4 s cap.
function onePress(r, what) {
  assert.deepEqual(r.seen.map((e) => e.type), ['pointerdown', 'pointerup', 'click'], `one ${what}, one click`);
  assert.ok(r.seen.every((e) => e.trusted && e.resume), `every event on Resume: ${JSON.stringify(r.seen)}`);
  assert.equal(new Set(r.seen.map((e) => e.id)).size, 1, `the click is the press's own pointer: ${JSON.stringify(r.seen)}`);
  const click = r.seen[2].t;
  assert.ok(r.folded >= click && r.folded - click < 1000, `the hero folds right after the click (${Math.round(r.folded - click)} ms)`);
  assert.ok(r.open, `the player opened from the one ${what}`);
}
// The answer landed and the hero painted while the press was down, but its box held, so nothing under the pointer moved.
function heldBox(r, what) {
  assert.equal(r.during.top, r.at.top, `Resume stays where the ${what} found it while it is down`);
  assert.ok(r.during.under, `Resume is still under the ${what}`);
  assert.equal(r.during.painted, true, `the hero paints the answer during the ${what}`);
  assert.equal(r.during.hero, r.at.hero, `the hero keeps its box until the ${what} ends`);
}

test('mouse: Resume pressed before the library answers, released after: the press opens the player', { skip, timeout: 60000 }, async (t) => {
  // Home's other library read (the "Your library" row, below Resume) is held too, and lands while the press is down.
  const ready = held(page({ kind: 'movie', id: 612, title: 'Quiet Pier' }, 24));
  const server = nas({ '/api/library?page_size=24': ready.answer });
  const b = await browse(t, { answers: server.answers });
  try {
    await b.open('#/home');
    const mouse = (type) => (at) => b.send('Input.dispatchMouseEvent', { type, x: at.x, y: at.y, button: 'left', buttons: type === 'mousePressed' ? 1 : 0, clickCount: 1 });
    const r = await pressAcrossTheAnswer(b, server, mouse('mousePressed'), mouse('mouseReleased'), async () => {
      await until(() => ready.asked(), 'the library row is asked for');
      ready.release();
      await b.waitFor(() => document.querySelector('#home-shelves .shelf-ready')?.textContent.includes('Quiet Pier'), { what: 'another answer drawn while the press is down' });
    });
    heldBox(r, 'press');
    onePress(r, 'press');
    assert.equal(starts(b), 1, 'one start');
    assert.deepEqual(r.pressed.sort(), PRESS, 'the press is watched only while it is down');
    assert.deepEqual(await watchers(b), [], 'and every listener goes with its click');
  } finally {
    server.library.all();
    ready.all();
    await b.close();
  }
});

test('touch: a tap on Resume across the library answer opens the player once', { skip, timeout: 60000 }, async (t) => {
  const server = nas();
  const b = await browse(t, { answers: server.answers, viewport: { width: 390, height: 844 }, mobile: true });
  try {
    await b.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 });
    await b.open('#/home');
    const finger = (type) => (at) => b.send('Input.dispatchTouchEvent', { type, touchPoints: type === 'touchEnd' ? [] : [{ x: at.x, y: at.y }] });
    const r = await pressAcrossTheAnswer(b, server, finger('touchStart'), finger('touchEnd'));
    heldBox(r, 'tap');
    onePress(r, 'tap');
    assert.equal(starts(b), 1, 'one start');
    assert.deepEqual(await watchers(b), [], 'the tap let go of every listener');
  } finally {
    server.library.all();
    await b.close();
  }
});

test('touch: a finger that scrolls instead lets the answer land at once, and starts nothing', { skip, timeout: 60000 }, async (t) => {
  const server = nas();
  const b = await browse(t, { answers: server.answers, viewport: { width: 390, height: 844 }, mobile: true });
  try {
    await b.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 });
    await b.open('#/home');
    const at = await settle(b);
    await b.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x: at.x, y: at.y }] });
    server.library.release();
    await arrived(b);
    for (let dy = 10; dy <= 120; dy += 10) {
      await b.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ x: at.x, y: at.y - dy }] });
      await wait(16);
    }
    // The browser took the finger for a scroll (pointercancel): the hero folds while the finger is still down.
    await b.waitFor(() => window.folded, { what: 'the hero folding during the scroll' });
    const scrolled = await b.evaluate(() => scrollY);
    await b.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
    await wait(300);
    const y1 = await b.evaluate(() => scrollY);
    await wait(500);
    const r = await b.evaluate(() => ({ y: scrollY, types: window.seen.map((e) => e.type), open: !!document.querySelector('#player-dialog')?.open }));
    assert.ok(scrolled > 0, `the page scrolled with the finger (${scrolled})`);
    assert.equal(r.y, y1, 'and stays where the scroll left it');
    assert.deepEqual(r.types, ['pointerdown', 'pointercancel'], 'the scroll is the browser\'s: cancelled, no click');
    assert.equal(r.open, false, 'a scroll starts nothing');
    assert.equal(starts(b), 0);
  } finally {
    server.library.all();
    await b.close();
  }
});

test('mouse: an account switch while Resume is held: the last account\'s waiting hero never draws', { skip, timeout: 60000 }, async (t) => {
  let who = 'sbx-member';
  const server = nas({
    '/api/auth/session': () => ({ authenticated: true, setup_required: false, username: who, csrf_token: 'x', admin: false }),
    '/api/playback': () => (who === 'sbx-member' ? PLAYBACK : []),
  });
  const b = await browse(t, { answers: server.answers });
  try {
    await b.open('#/home');
    const at = await settle(b);
    await b.send('Input.dispatchMouseEvent', { type: 'mousePressed', x: at.x, y: at.y, button: 'left', buttons: 1, clickCount: 1 });
    // This account's answer lands during the press, with a title: its hero waits for the press to end.
    server.library.release(0, page({ kind: 'movie', id: 77, title: 'Stale Lighthouse', backdrop: '/static/icons/none.jpg' }, 48));
    await arrived(b);
    const during = await where(b, at.x, at.y);
    // Then another tab switches this browser to another account (the app's own cross-tab word), the press still down.
    who = 'sbx-other';
    await b.evaluate(() => new BroadcastChannel('clearstream-client-id').postMessage({ switched: true }));
    await until(() => server.library.asked() === 2, 'the next account asks for its own hero');
    await b.evaluate(() => { window.heroes = []; });
    await b.send('Input.dispatchMouseEvent', { type: 'mouseReleased', x: at.x, y: at.y, button: 'left', buttons: 0, clickCount: 1 });
    // Resume went with the last account, so this release clicks nothing: the press is let go of at its 4 s cap.
    await wait(4500);
    const held = await b.evaluate(() => document.querySelector('#home-hero').classList.contains('is-loading'));
    server.library.release(1);
    await b.waitFor(() => document.querySelector('#home-hero.is-empty'), { what: 'the next account\'s hero' });
    const r = await b.evaluate(() => ({ heroes: window.heroes }));
    assert.equal(during.hero, at.hero, 'the hero keeps its box while the press is down');
    assert.equal(held, true, 'the next account\'s hero waits for its own answer');
    assert.ok(!r.heroes.some((t) => t.includes('Stale Lighthouse')), `the last account's title never draws for the next: ${JSON.stringify(r.heroes)}`);
    assert.equal(starts(b), 0, 'nothing starts');
  } finally {
    server.library.all();
    await b.close();
  }
});

// The lead's early order: the press begins while Home still waits for its picks, so Home hasn't asked for the library
// yet. The picks then come with no hero, and the library answers at once, empty. The fold still waits for the tap.
async function earlyPress(b, picks, down) {
  const at = await settle(b);
  await down(at);
  assert.equal(b.requests.filter((q) => q.path.includes('/api/library?page_size=48')).length, 0, 'no library read before the press');
  picks.release();
  await arrived(b);
  return at;
}

test('touch: a tap that starts before the picks answer (no hero, an empty library at once) opens the player once', { skip, timeout: 60000 }, async (t) => {
  const picks = held({ hero: null, for_you: [], explore: [] });
  const server = nas({ '/api/entertainment/recommendations': picks.answer, '/api/library?page_size=48': EMPTY });
  const b = await browse(t, { answers: server.answers, viewport: { width: 390, height: 844 }, mobile: true });
  try {
    await b.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 });
    await b.open('#/home');
    const finger = (type) => (at) => b.send('Input.dispatchTouchEvent', { type, touchPoints: type === 'touchEnd' ? [] : [{ x: at.x, y: at.y }] });
    const at = await earlyPress(b, picks, finger('touchStart'));
    const during = await where(b, at.x, at.y);
    await finger('touchEnd')(at);
    await b.waitFor(() => window.folded, { what: 'the hero folding once the tap is over' });
    await wait(300);
    const r = { at, during, ...await b.evaluate(() => ({ seen: window.seen, folded: window.folded, open: !!document.querySelector('#player-dialog')?.open })) };
    heldBox(r, 'tap');
    onePress(r, 'tap');
    assert.equal(starts(b), 1, 'one start');
    assert.deepEqual(await watchers(b), [], 'the press watch let go of every listener');
  } finally {
    picks.all();
    await b.close();
  }
});

test('mouse: leaving Home with a press down lets go of the watch, and the gone Home never draws', { skip, timeout: 60000 }, async (t) => {
  const picks = held({ hero: null, for_you: [], explore: [] });
  const server = nas({ '/api/entertainment/recommendations': picks.answer, '/api/library?page_size=48': EMPTY });
  const b = await browse(t, { answers: server.answers });
  try {
    await b.open('#/home');
    const at = await settle(b);
    await b.send('Input.dispatchMouseEvent', { type: 'mousePressed', x: at.x, y: at.y, button: 'left', buttons: 1, clickCount: 1 });
    const watching = await watchers(b);
    await b.evaluate(() => { location.hash = '#/library'; });
    await b.waitFor(() => document.querySelector('#view-library:not([hidden])'), { what: 'the library page' });
    const left = await watchers(b);
    picks.release();
    await b.send('Input.dispatchMouseEvent', { type: 'mouseReleased', x: at.x, y: at.y, button: 'left', buttons: 0, clickCount: 1 });
    await wait(300);
    const r = await b.evaluate(() => ({ heroes: window.heroes, hero: document.querySelector('#home-hero').className }));
    assert.deepEqual(watching.sort(), PRESS, `the press is watched while it is down: ${watching}`);
    assert.deepEqual(left, [], 'the watch is let go of the moment Home is left, before any release');
    assert.deepEqual(await watchers(b), [], 'and nothing comes back after it');
    assert.deepEqual(r.heroes, [], `the left Home draws nothing: ${r.hero}`);
  } finally {
    picks.all();
    await b.close();
  }
});

// pressWatch itself (app.js), with a document of its own: two pointers end one by one (a pointerup or a pointercancel),
// a press elsewhere holds nothing, a lost lift goes at the 4 s cap or a hidden page, and on every path its one
// AbortController takes every listener with it (this document drops a listener when its signal aborts, as a browser does).
test('pressWatch: presses end one by one; listeners are let go of on every path', () => {
  const src = fs.readFileSync(path.join(__dirname, '../app/static/app.js'), 'utf8');
  const code = src.slice(src.indexOf('function pressWatch('), src.indexOf('// Day 47 R2 (docs/HOME-PRESS.md "One press")'));
  const make = () => {
    const list = [], timers = [];
    const document = {
      hidden: false,
      addEventListener: (type, fn, o) => {
        if (o?.signal?.aborted) return;
        list.push({ type, fn, capture: o === true || !!o?.capture });
        o?.signal?.addEventListener('abort', () => document.removeEventListener(type, fn, o), { once: true });
      },
      removeEventListener: (type, fn, o) => {
        const i = list.findIndex((l) => l.type === type && l.fn === fn && l.capture === (o === true || !!o?.capture));
        if (i >= 0) list.splice(i, 1);
      },
    };
    const fire = (type, e = {}) => [...list.filter((l) => l.type === type && l.capture), ...list.filter((l) => l.type === type && !l.capture)]
      .forEach((l) => l.fn({ type, ...e }));
    const ctx = vm.createContext({ document, AbortController, setTimeout: (fn) => timers.push(fn), clearTimeout() {} });
    vm.runInContext(`${code}; this.pressWatch = pressWatch;`, ctx);
    return { ctx, list, fire, timers, document };
  };
  let w = make(), drawn = 0;
  let after = w.ctx.pressWatch(() => true);
  w.fire('pointerdown', { pointerId: 1 });
  after(() => drawn++);
  assert.equal(drawn, 0, 'waits while the press is down');
  w.fire('pointerup', { pointerId: 1 });
  assert.deepEqual([drawn, w.list.length], [1, 0], 'its lift ends it; nothing left listening');
  w.fire('pointerdown', { pointerId: 3 });
  w.fire('pointerup', { pointerId: 3 });
  assert.equal(drawn, 1, 'drawn once only');

  w = make(); drawn = 0;
  after = w.ctx.pressWatch(() => true);
  w.fire('pointerdown', { pointerId: 1 });
  w.fire('pointerdown', { pointerId: 2 });
  after(() => drawn++);
  w.fire('pointerup', { pointerId: 1 });
  assert.equal(drawn, 0, 'the second pointer is still down');
  w.fire('pointercancel', { pointerId: 2 });
  assert.deepEqual([drawn, w.list.length], [1, 0], 'the last one ends it');

  w = make(); drawn = 0;
  after = w.ctx.pressWatch(() => false);
  w.fire('pointerdown', { pointerId: 1 });
  after(() => drawn++);
  assert.deepEqual([drawn, w.list.length], [1, 0], 'a press elsewhere holds nothing');

  w = make(); drawn = 0;
  after = w.ctx.pressWatch(() => true);
  w.fire('pointerdown', { pointerId: 1 });
  after(() => drawn++);
  assert.ok(w.list.length > 0, 'after() with a press down waits for it...');
  w.timers[0]();
  assert.deepEqual([drawn, w.list.length], [1, 0], '... and is let go of at the cap');
  w.fire('pointerup', { pointerId: 1 });
  assert.equal(drawn, 1, 'a late lift draws nothing more');

  w = make(); drawn = 0;
  after = w.ctx.pressWatch(() => true);
  w.fire('pointerdown', { pointerId: 1 });
  after(() => drawn++);
  w.document.hidden = true;
  w.fire('visibilitychange');
  assert.deepEqual([drawn, w.list.length], [1, 0], 'a hidden page lets go of the press');
  w.timers[0]();
  assert.equal(drawn, 1, 'the cap after it draws nothing more');
});
