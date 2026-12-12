'use strict';
// Day 37 lean (docs/FRONTEND-PERFORMANCE.md "Day 37: System lazy"): Settings' page lives in app/static/system.js, which
// app.js imports only when Settings opens (with the status and settings.js, at once). In real Chrome (tests/sheet_browser.js:
// the whole app, every API answer canned); assertions are on the rendered page, never on source text.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d37_system_lazy_browser.cjs. Skipped without Chrome or Chromium.
// L1  a start (Home) never fetches system.js; Settings opens, draws every group and works (a Player setting saves); a
//     revisit draws it again without fetching the file again; no console error or page error
// L2  a member's Settings: their own groups and About, no Server group
// L3  a slow network: while system.js is on its way the page shows its busy placeholders (never blank), then the page
// L4  system.js failing to load (a weak signal): "Couldn't load Settings" in plain words with Try again (never the
//     browser's "Failed to fetch dynamically imported module: https://…", a blank page or a throw), and Try again works
//     once the network is back (Chrome keeps a failed import's answer: the retry asks afresh). The review of #513.
// L5  a tab left open across an update: the new system.js throws with the old app.js's helpers; the plain card says a
//     reload mends it and its Try again reloads the page (day 37, #513 follow-up 1); the throw goes to console.warn
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { launch, chrome, reply, text } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const FILE = fs.readFileSync(path.join(process.env.CS_STATIC_DIR || path.join(__dirname, '..', 'app', 'static'), 'system.js'), 'utf8');
const ERRORS = `(() => {
  const err = console.error;
  window.__warned = [];
  console.warn = (...a) => window.__warned.push(a.map((x) => (x instanceof Error ? x.name : String(x))).join(' '));
  console.error = (...a) => { (window.__sbxErrors = window.__sbxErrors || []).push('console.error: ' + a.map(String).join(' ')); err.apply(console, a); };
})();`;
const STATUS = { version: 'test', storage: [{ name: 'downloads', device: 'd1', total_bytes: 1e12, free_bytes: 4e11, used_bytes: 6e11 }],
  min_free_bytes: 5e10, legal_notice: 'Index and seed responsibly.', index: { running: false, items: 0 }, sources: { checked: 0, failing: [] } };
const ADMIN = { authenticated: true, setup_required: false, username: 'sbx-admin', csrf_token: 'x', admin: true, accounts: [] };

// `hold`: ms system.js takes to arrive; `fail`: its status instead of the file; `file`: another system.js.
async function app({ admin = true, hold = 0, fail = 0, file = FILE } = {}) {
  const asked = { system: 0, fail, file };
  const b = await launch({ answers: {
    '/api/auth/session': admin ? ADMIN : { ...ADMIN, username: 'sbx-member', admin: false },
    '/api/system/status': STATUS, '/api/ready-ahead': { enabled: false, note: '' },
    '/static/system.js': async () => { asked.system++; if (hold) await wait(hold); return asked.fail ? reply(asked.fail, null) : text(asked.file, 'text/javascript'); },
  } });
  await b.send('Page.addScriptToEvaluateOnNewDocument', { source: ERRORS });
  return { b, asked };
}
const go = (b, hash) => b.evaluate((h) => { location.hash = h; }, hash);
const groups = () => [...document.querySelectorAll('#system-cards .settings-group-title')].map((x) => x.textContent);
const titles = () => [...document.querySelectorAll('#system-cards .panel-title')].map((x) => x.textContent);
const drawn = () => !!document.querySelector('#system-cards .settings-group') && document.querySelector('#system-cards').getAttribute('aria-busy') === 'false';

test('L1. a start never fetches system.js; Settings draws, works, and draws again on a revisit', { skip }, async () => {
  const { b, asked } = await app();
  try {
    await b.open('#/home');
    await wait(400);
    assert.equal(asked.system, 0, 'Home fetched Settings\' page');
    await go(b, '#/system');
    await b.waitFor(drawn, { what: 'Settings drawn' });
    assert.deepEqual(await b.evaluate(groups), ['Your account', 'Server', 'About']);
    const t = await b.evaluate(titles);
    for (const name of ['Player', 'Ready before you press Play', 'Storage', 'Library health', 'Clearstream']) assert.ok(t.includes(name), `${name} in ${t}`);
    assert.match(await b.evaluate(() => document.querySelector('#system-cards .volume small').textContent), /free of/);
    assert.match(await b.evaluate(() => document.querySelector('#system-cards').textContent), /Index and seed responsibly\./);
    // A Player setting saves (its change handler is system.js's code).
    await b.evaluate(() => { const s = document.querySelector('#greedy-mode'); s.value = 'on'; s.dispatchEvent(new Event('change')); });
    assert.equal(await b.evaluate(() => localStorage.getItem('clearstream.cache.mode')), 'on');
    await go(b, '#/home');
    await wait(300);
    await go(b, '#/system');
    await b.waitFor(drawn, { what: 'Settings drawn again' });
    assert.equal(await b.evaluate(() => document.querySelector('#greedy-mode').value), 'on', 'the revisit draws the saved setting');
    assert.equal(asked.system, 1, 'the revisit fetched system.js again');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('L2. a member\'s Settings: their groups and About, no Server group', { skip }, async () => {
  const { b } = await app({ admin: false });
  try {
    await b.open('#/system');
    await b.waitFor(drawn, { what: 'Settings drawn' });
    assert.deepEqual(await b.evaluate(groups), ['Your account', 'About']);
    assert.match(await b.evaluate(() => document.querySelector('#system-cards').textContent), /Only download and watch what you have the right to\./);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('L3. a slow network: the busy placeholders stand in while system.js comes, never a blank page', { skip }, async () => {
  const { b } = await app({ hold: 2500 });
  try {
    await b.open('#/system');
    await wait(800);
    const waiting = await b.evaluate(() => ({ busy: document.querySelector('#system-cards').getAttribute('aria-busy'),
      skeletons: document.querySelectorAll('#system-cards .panel.is-skeleton').length,
      height: document.querySelector('#system-cards').getBoundingClientRect().height }));
    assert.deepEqual({ busy: waiting.busy, skeletons: waiting.skeletons }, { busy: 'true', skeletons: 2 }, 'placeholders while it comes');
    assert.ok(waiting.height > 100, `the placeholders take room: ${waiting.height}`);
    await b.waitFor(drawn, { what: 'Settings drawn after the slow file' });
    assert.equal(await b.evaluate(() => document.querySelectorAll('#system-cards .is-skeleton').length), 0);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

// The error card's words, in plain language: what a family phone on a weak signal shows.
async function plainCard(b, words = /Check the connection to Clearstream, then try again\./) {
  const card = await b.waitFor(() => document.querySelector('#system-cards')?.textContent.includes('Couldn’t load Settings')
    && document.querySelector('#system-cards').textContent, { what: 'the error card' });
  assert.match(card, words);
  assert.doesNotMatch(card, /https?:|\/static\/|module|import|TypeError|is not a function|undefined/i, `the browser's words: ${card}`);
}

test('L4. system.js failing to load: a calm, plain "Couldn\'t load Settings" with Try again', { skip }, async () => {
  const { b, asked } = await app({ fail: 503 });
  try {
    await b.open('#/system');
    await plainCard(b);
    assert.ok(await b.evaluate(() => [...document.querySelectorAll('#system-cards button')].some((x) => /Try again/.test(x.textContent))));
    assert.equal(await b.evaluate(() => document.querySelector('#system-cards').getAttribute('aria-busy')), 'false');
    assert.deepEqual((await b.errors()).filter((e) => !/Failed to fetch dynamically imported module|503/.test(e)), []);
    asked.fail = 0; // the network is back
    await b.evaluate(() => [...document.querySelectorAll('#system-cards button')].find((x) => /Try again/.test(x.textContent)).click());
    await b.waitFor(drawn, { what: 'Settings drawn after Try again' });
    assert.deepEqual(await b.evaluate(groups), ['Your account', 'Server', 'About']);
  } finally {
    await b.close();
  }
});

test('L5. a tab left open across an update (the new system.js throws on the old helpers): a plain card, and Try again reloads', { skip }, async () => {
  const { b } = await app({ file: 'export default function draw(app) { app.aHelperThisTabLacks(); }\n' });
  try {
    await b.open('#/system');
    await plainCard(b, /^Couldn’t load SettingsClearstream was updated while this page was open\. Try again reloads it\.Try again$/);
    assert.equal(await b.evaluate(() => document.querySelector('#system-cards').getAttribute('aria-busy')), 'false');
    assert.deepEqual(await b.errors(), [], 'said on the page, not thrown');
    assert.deepEqual(await b.evaluate(() => window.__warned), ['Clearstream: Settings failed to draw TypeError'], 'the throw, in the console');
    await b.evaluate(() => { window.__beforeReload = true; });
    // #518 review: clicked after the evaluate returns, so the reload never drops its reply (1 in 13 under load before)
    await b.evaluate(() => setTimeout(() => [...document.querySelectorAll('#system-cards button')].find((x) => /Try again/.test(x.textContent)).click(), 0));
    await b.waitFor(() => !window.__beforeReload && document.querySelector('#system-cards')?.textContent.includes('Couldn’t load Settings'),
      { what: 'a reloaded page (the old one gone) with the card again' });
  } finally {
    await b.close();
  }
});
