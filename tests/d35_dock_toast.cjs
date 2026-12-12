'use strict';
// Day 35 P0 (docs/UI.md "Day 35: the dock survives toasts"). The owner, 2026-12-07 06:03Z, on the iPhone app: "weird bottom
// liquid glass nav at the bottom when something is added to my list and is exited when the toast is still active". Their
// recording: My List → a title → toggle My List → close the title while the toast shows → the dock is gone, and stays gone
// on Home after the toast ends.
//
// The app hides the web's dock and draws its own (src/TabBar.tsx); it hides that one whenever the page reports a modal
// or a menu, and "menu" is any open popover (mobile/src/bridge.ts menuOpen). The toast host is a popover the web kept
// open after its first toast, so back on a page the app saw a menu forever. This renders the real web app at phone
// width in real Chrome, with the app's real bridge script (read from mobile/src/bridge.ts) injected as the app injects
// it, and walks the owner's exact sequence; it asserts on the bridge's own state messages, on the web dock's geometry
// and hit-testing in a plain browser, and that the toast stays readable above the dock. WebKit: tests/d35_dock_toast_engines.py.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d35_dock_toast.cjs   (CS_STATIC_DIR=<other app/static> for a before-run)
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { launch, chrome, ORIGIN } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const PHONE = { viewport: { width: 390, height: 844 }, mobile: true };
const svg = (c) => `data:image/svg+xml,${encodeURIComponent(`<svg xmlns="http://www.w3.org/2000/svg" width="300" height="450"><rect width="300" height="450" fill="${c}"/></svg>`)}`;
const show = (n, kind = 'series') => ({ id: `tt100000${n}`, kind, title: `Show ${n}`, year: '2022', rating: '8.0', runtime: '49 min',
  description: 'A show.', poster: svg('#335'), backdrop: null, genres: ['Drama'], cast: [], directors: [], country: '', episodes: [], trailer: null });
const A = show(1), B = show(2, 'movie');

function answers() {
  const saved = new Map([[A.id, { ...A, added_at: 1000 }], [B.id, { ...B, added_at: 900 }]]);
  const out = {
    '/api/entertainment/watchlist': () => [...saved.values()],
    '/api/entertainment/recommendations': { hero: null, for_you: [A, B], explore: [], personalized: true, stale: false },
  };
  for (const t of [A, B]) {
    out[`/api/entertainment/title/${t.kind}/${t.id}`] = t;
    out[`/api/entertainment/watchlist/${t.kind}/${t.id}`] = (req) => {
      if (req.method === 'DELETE') saved.delete(t.id); else saved.set(t.id, { ...t, added_at: 2000 });
      return { ok: true };
    };
  }
  return out;
}

const bridge = () => require('./app_bridge.js').bridge(ORIGIN);

// mobile/src/tabs.ts dockVisible, for a phone with no keyboard, error or immersive cover.
const dockShows = (s) => !!(s && s.authenticated && !s.modal && !s.menu && !s.player);
test('guard: the app still hides its dock for exactly a modal, a menu or the player', () => {
  const tabs = fs.readFileSync(path.join(__dirname, '..', 'mobile', 'src', 'tabs.ts'), 'utf8');
  assert.match(tabs, /page\.authenticated &&\s+!page\.modal &&\s+!page\.menu &&\s+!page\.player &&/);
  assert.match(fs.readFileSync(path.join(__dirname, '..', 'mobile', 'src', 'bridge.ts'), 'utf8'), /menu:menuOpen\(\)/);
});

async function inApp(b) {
  await b.evaluate(() => { window.__msgs = []; window.ReactNativeWebView = { postMessage: (m) => window.__msgs.push(JSON.parse(m)) }; });
  await b.evaluate(bridge());
}
const appState = (b) => b.evaluate(() => window.__msgs.filter((m) => m.type === 'state').at(-1) ?? null);
const waitDock = (b, what) => b.waitFor(() => { const s = window.__msgs.filter((m) => m.type === 'state').at(-1);
  return s && s.authenticated && !s.modal && !s.menu && !s.player; }, { what, timeout: 5000 }).catch(() => null);

async function toggleInSheet(b) {
  await b.waitFor(() => document.querySelectorAll('#view-watchlist .card').length === 2, { what: 'My List with two titles' });
  await b.click('#view-watchlist .card');
  await b.waitFor(() => !!document.querySelector('#title-dialog[open] button[data-watch]'), { what: 'the title sheet' });
  // Under load (the full guard, ~6) a real click aimed at the preview's button could land as the details' redraw replaced
  // it, and no toast came (#479's gate: 16 s). Found and pressed in the page in one step: the button that is there now,
  // whichever render drew it.
  await b.evaluate(() => document.querySelector('#title-dialog[open] button[data-watch]').click());
  await b.waitFor(() => /from My List/.test(document.querySelector('.toast')?.textContent ?? ''), { what: 'the My List toast' });
}

// The toast on a page: inside the viewport and clear of the dock's room, so the dock never sits under it.
const toastPlace = (b) => b.evaluate(() => {
  const t = document.querySelector('.toast:not(.is-leaving)');
  if (!t) return null;
  const r = t.getBoundingClientRect(), room = parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--tabbar-h')) || 0;
  return { visible: r.height > 0 && getComputedStyle(t).visibility === 'visible', bottom: Math.round(r.bottom), top: Math.round(r.top),
    clear: Math.round(innerHeight - r.bottom) >= room, inside: r.top >= 0 && r.bottom <= innerHeight,
    hit: document.elementFromPoint(r.x + 30, r.y + r.height / 2)?.closest('.toast') === t };
});

for (const [how, close] of [
  ['×', (b) => b.click('#title-dialog[open] [data-close]')],
  ['Back', (b) => b.evaluate(() => window.__clearView.back())],
]) {
  test(`app: closing the title by ${how} while the My List toast shows keeps the dock, after the toast and on Home`, { skip }, async () => {
    const b = await launch({ ...PHONE, answers: answers(), timeout: 30000 });
    try {
      await b.open('#/watchlist');
      await inApp(b);
      assert.ok(dockShows(await appState(b)), 'the dock shows on My List to start');
      await toggleInSheet(b);
      assert.equal((await appState(b)).modal, true, 'the sheet covers the dock (right)');
      await close(b);
      await b.waitFor(() => !document.querySelector('#title-dialog[open]'), { what: 'the sheet closed' });
      const back = await waitDock(b, 'the dock back with the toast still showing');
      const s = await appState(b);
      assert.ok(back, `the app's dock is hidden after the sheet closed: the bridge reports ${JSON.stringify({ modal: s.modal, menu: s.menu })}` +
        ` (open popover: ${await b.evaluate(() => document.querySelector('[popover]:popover-open')?.id ?? 'none')})`);
      const place = await toastPlace(b);
      assert.ok(place?.visible && place.inside && place.clear && place.hit, `the toast stays readable and tappable above the dock: ${JSON.stringify(place)}`);
      // Undo on the page: a new toast on a page (no sheet) must not take the dock either.
      await b.click('.toast:not(.is-leaving) .toast-action');
      await b.waitFor(() => /to My List/.test(document.querySelector('.toast:not(.is-leaving)')?.textContent ?? ''), { what: 'the Undo’s toast' });
      assert.ok(await waitDock(b, 'the dock with a toast on a page'), 'a toast on a page hides the app’s dock');
      // The pointer off the toast (a held toast never ends: hovering it keeps Undo in reach).
      await b.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: 200, y: 300 });
      await b.waitFor(() => !document.querySelector('.toast'), { what: 'the toasts to end', timeout: 15000 });
      assert.ok(dockShows(await appState(b)), 'the dock after the toast ended');
      await b.evaluate(() => window.__clearView.navigate('home'));
      await b.waitFor(() => document.body.dataset.view === 'home', { what: 'Home' });
      assert.ok(await waitDock(b, 'the dock on Home'), 'the dock on Home');
      assert.deepEqual(await b.errors(), []);
    } finally {
      await b.close();
    }
  });
}

test('mobile web: the web dock stays drawn and takes taps after closing the title with the toast up', { skip }, async () => {
  const b = await launch({ ...PHONE, answers: answers(), timeout: 30000 });
  try {
    await b.open('#/watchlist');
    await toggleInSheet(b);
    await b.click('#title-dialog[open] [data-close]');
    await b.waitFor(() => !document.querySelector('#title-dialog[open]'), { what: 'the sheet closed' });
    // A real condition, not a moment: the dock drawn, its Home tab the element under a finger, no popover left open.
    const probe = () => {
      const t = document.querySelector('#tabbar'), r = t.getBoundingClientRect(), home = t.querySelector('[data-nav=home]').getBoundingClientRect();
      return { shown: getComputedStyle(t).display !== 'none' && r.height > 0 && r.bottom <= innerHeight,
        hit: document.elementFromPoint(home.x + home.width / 2, home.y + home.height / 2)?.closest('[data-nav]')?.dataset.nav ?? null,
        popover: document.querySelector('[popover]:popover-open')?.id ?? null };
    };
    const ready = await b.waitFor(`(() => { const d = (${probe})(); return d.shown && d.hit === 'home' && !d.popover; })()`,
      { what: 'the web dock drawn and hit-testable, no popover open', timeout: 10000 }).catch(() => false);
    assert.ok(ready, `the web dock after the close: ${JSON.stringify(await b.evaluate(probe))}`);
    const place = await toastPlace(b);
    assert.ok(place?.visible && place.inside && place.clear && place.hit, `the toast above the dock: ${JSON.stringify(place)}`);
    await b.click('#tabbar [data-nav=home]');
    await b.waitFor(() => document.body.dataset.view === 'home', { what: 'Home from the dock' });
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('a toast inside the sheet still shows above it (the host in the top layer while a modal is open)', { skip }, async () => {
  const b = await launch({ ...PHONE, answers: answers(), timeout: 30000 });
  try {
    await b.open('#/watchlist');
    await toggleInSheet(b);
    const r = await b.evaluate(() => {
      const host = document.querySelector('#toasts'), t = host.querySelector('.toast'), box = t.getBoundingClientRect();
      return { inSheet: host.parentElement.id, open: host.matches(':popover-open'),
        hit: document.elementFromPoint(box.x + 30, box.y + box.height / 2)?.closest('.toast') === t };
    });
    assert.deepEqual(r, { inSheet: 'title-dialog', open: true, hit: true });
  } finally {
    await b.close();
  }
});
