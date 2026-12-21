'use strict';
// Day 36 (docs/UI.md "Day 36: ratings"; docs/PARENTAL.md): the web client's half of age ratings and parental controls, in
// real Chrome (tests/sheet_browser.js: the whole app, every API answer canned). Assertions are on the rendered page, never
// on source text. The same scenes run in Chrome AND WebKit, at phone, desktop and TV sizes, with screenshots, by
// tests/d36_ratings_engines.py (the manual gate); this is the CI half (Chrome, no Playwright).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d36_ratings_browser.cjs. Skipped without Chrome or Chromium.
// R1  the title page: a rated title has a calm badge ("PG-13", the board's words as its label); an unrated one has none;
//     no console error or page error on the title page, Home, Movies, TV or My List
// R2  the idle screen: the big poster's badge only when the slide has a rating
// R3  the rating card: at the first frame, over neither the head nor the controls, never takes a click, gone in 4 s,
//     again after a pause of over 30 minutes (the clock is moved, not waited for), not for a short one; none when the
//     title is unrated (and the card's file is never fetched); reduced motion: no animation
// R4  Settings as the administrator: a level per member, saved on change; the PIN (digits only, set, removed); a limited
//     member sees only their own level, no controls
// R5  the switch prompt: "Password or PIN"; a wrong PIN and too many are said in the server's words
// R5b the administrator's tile (pin false): "Password" only
// R6  a ratings refusal (403) reads as the server wrote it, on a title page, Play and the list
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome, reply, text } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
// pragma: allowlist nextline secret
const WEBM = 'GkXfo59ChoEBQveBAULygQRC84EIQoKEd2VibUKHgQJChYECGFOAZwEAAAAAAAKIEU2bdLpNu4tTq4QVSalmU6yBoU27i1OrhBZUrmtTrIHGTbuMU6uEElTDZ1OsggEQTbuMU6uEHFO7a1OsggJy7AEAAAAAAABZAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAVSalmoCrXsYMPQkBNgIRMYXZmV0GETGF2ZkSJiECfQAAAAAAAFlSua8WuAQAAAAAAADzXgQFzxYgAAAAAAAAAAZyBACK1nIN1bmSGhVZfVlA4g4EBI+ODhAvrwgDgAQAAAAAAAAmwgSC6gRKagQISVMNn33NzAQAAAAAAAFVjwItjxYgAAAAAAAAAAWfIAQAAAAAAABhFo4dFTkNPREVSRIeLTGF2YyBsaWJ2cHhnyKJFo4hEVVJBVElPTkSHlDAwOjAwOjAyLjAwMDAwMDAwMAAAH0O2dUD454EAo6SBAACAMAIAnQEqIAASAABHCIWFiIWEiAICAAeQ88nA/v+rUICjlYEAyACxAQABEBAAGAAYWC/0AAhwAKOVgQGQALEBAAEQEAAYABhYL/QACHAAo5WBAlgAsQEAARAQABgAGFgv9AAIcACjlYEDIACxAQABEBAAGAAYWC/0AAhwAKOVgQPoALEBAAEQEAAYABhYL/QACHAAo5WBBLAAsQEAARAQABgAGFgv9AAIcACjlYEFeACxAQABEBAUYABhYL/QACHAAKOVgQZAALEBAAEQEAAYABhYL/QACHAAo5WBBwgAsQEAARAQABgAGFgv9AAIcAAcU7trkbuPs4EAt4r3gQHxggF08IED';
// The film is a 2 s black 32x18 WebM (as tests/d31_player_fill_browser.cjs); "src" of a /stream is swapped for it.
// The clock: Date.now() plus window.__skew, so "paused for over 30 minutes" needs no waiting. Console errors are page errors.
const PAGE = `(() => {
  const url = 'data:video/webm;base64,${WEBM}', d = Object.getOwnPropertyDescriptor(HTMLMediaElement.prototype, 'src');
  Object.defineProperty(HTMLMediaElement.prototype, 'src', { configurable: true, get() { return d.get.call(this); },
    set(v) { d.set.call(this, String(v).includes('/stream') ? url : v); } });
  window.__skew = 0;
  const now = Date.now;
  Date.now = () => now.call(Date) + window.__skew;
  const err = console.error;
  console.error = (...a) => { (window.__sbxErrors = window.__sbxErrors || []).push('console.error: ' + a.map(String).join(' ')); err.apply(console, a); };
})();`;
const AUTOPLAY = ['--autoplay-policy=no-user-gesture-required'];
const MOUSE = ['--blink-settings=primaryHoverType=2,availableHoverTypes=2,primaryPointerType=4,availablePointerTypes=4'];
const art = (c) => `data:image/svg+xml,${encodeURIComponent(`<svg xmlns="http://www.w3.org/2000/svg" width="300" height="450"><rect width="300" height="450" fill="${c}"/></svg>`)}`;
const film = (id, extra = {}) => ({ id, kind: 'movie', title: `Film ${id.slice(-3)}`, year: '2016', rating: '7.4', runtime: '120 min', description: 'A film.',
  poster: art('#2a2a30'), backdrop: art('#1a1a1c'), genres: ['Drama'], cast: [], directors: [], country: '', episodes: [], trailer: null, certification: '', descriptors: [], ...extra });
const RATED = film('tt1000001', { certification: 'PG-13', descriptors: ['language', 'violence'] });
const BARE = film('tt1000002');
const KIDS = film('tt1000003', { certification: 'G' });
const SHOW = film('tt1000004', { kind: 'series', certification: 'TV-MA', descriptors: ['language'] });
const CATALOG = { items: [RATED, BARE, KIDS, SHOW], has_more: false, total: 4, total_exact: true, errors: [], corrected: null };
const SESSION = { authenticated: true, setup_required: false, username: 'sbx-member', csrf_token: 'x', admin: false, ratings: 'all', accounts: [] };
const TITLES = Object.fromEntries([RATED, BARE, KIDS, SHOW].map((t) => [`/api/entertainment/title/${t.kind}/${t.id}`, t]));
const BASE = { ...TITLES, '/api/entertainment/recommendations': { hero: RATED, for_you: [RATED, BARE, KIDS], explore: [SHOW, BARE] },
  '/api/entertainment/catalog': CATALOG, '/api/entertainment/watchlist': [RATED, BARE] };
const MEDIA = { id: 42, title: 'Sandbox.Film.mkv', rel_path: 'Films/Sandbox.Film.mkv', kind: 'video', size: 2e9, mime: 'video/mp4', mtime: 1 };
const INFO = { mode: 'direct', reason: 'Plays as it is', duration: 5844, video: { codec: 'h264' }, convertible: true, audio: [{ codec: 'aac', channels: 2 }] };
const player = (display) => ({ '/api/media/42': MEDIA, '/api/media/42/playback-info': INFO, '/api/playback/42': { position: 0, duration: 0 },
  '/api/media/42/display': { title: 'Film', kind: 'movie', ...display } });

// b.open waits for a load event, which a change of hash alone never fires: leave the page first.
const again = async (b, hash) => { await b.send('Page.navigate', { url: 'about:blank' }); await wait(100); await b.open(hash); };

async function app(answers, { viewport = { width: 1280, height: 800 }, storage, args = [], mobile = false } = {}) {
  const b = await launch({ viewport, mobile, storage, args, answers: { '/api/auth/session': SESSION, ...BASE, ...answers } });
  await b.send('Page.addScriptToEvaluateOnNewDocument', { source: PAGE });
  return b;
}
const card = () => { const c = document.querySelector('.rating-card'); return c && { text: c.textContent, role: c.getAttribute('role'), events: getComputedStyle(c).pointerEvents,
  box: c.getBoundingClientRect().toJSON(), animation: getComputedStyle(c).animationName, parent: c.parentElement.className }; };
const boxes = () => ({ frame: document.querySelector('.player-frame').getBoundingClientRect().toJSON(),
  parts: [...document.querySelectorAll('.player-head > *, .player-controls, .player-center')].map((e) => ({ name: e.className, ...e.getBoundingClientRect().toJSON() }))
    .filter((r) => r.width && r.height) });
const overlap = (a, b) => a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom;
// The player waits for the viewer's Play; the test presses it the way a script can (the flag allows it without a gesture).
const start = async (b) => { await b.waitFor(() => document.querySelector('dialog[open] .player-stage video')?.readyState >= 2, { what: 'the film loaded' }); await b.evaluate(() => { const v = document.querySelector('dialog[open] .player-stage video'); v.loop = true; return v.play(); }); };
const play = (b) => b.waitFor(() => { const v = document.querySelector('dialog[open] .player-stage video'); return v && !v.paused && v.currentTime > 0; }, { what: 'the film playing' });

test('R1. the title page: a badge for a rated title with its words as the label, none for an unrated one; no errors on any page', { skip, timeout: 120000 }, async () => {
  const b = await app({});
  try {
    await b.open('#/title/movie/tt1000001');
    await b.waitFor(() => document.querySelector('#title-dialog[open] .meta-row'), { what: 'the title page' });
    const rated = await b.evaluate(() => [...document.querySelectorAll('#title-dialog .meta-row [role=img]')].map((e) => ({ text: e.textContent, label: e.title, css: getComputedStyle(e).borderTopStyle })));
    assert.deepEqual(rated.map((r) => [r.text, r.label, r.css]), [['PG-13', 'Rated PG-13: language, violence', 'solid']]);
    assert.equal(await b.evaluate(() => document.querySelector('#title-dialog .meta-row [role=img]').closest('.meta-row').textContent.includes('language')), false, 'the words are the label, not the row');
    await again(b, '#/title/movie/tt1000002');
    await b.waitFor(() => document.querySelector('#title-dialog[open] .meta-row'), { what: 'the unrated title page' });
    assert.equal(await b.evaluate(() => document.querySelectorAll('#title-dialog .meta-row [role=img]').length), 0, 'no badge, no words, for a title with no rating');
    for (const hash of ['#/home', '#/movies', '#/tv', '#/watchlist']) {
      await again(b, hash);
      await wait(700);
      assert.equal(await b.evaluate(() => document.querySelectorAll('.cert, .rating-card').length), 0, `${hash}: cards carry no badge`);
    }
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

test('R2. the idle screen: the big poster has the badge when the slide is rated, and nothing when it is not', { skip, timeout: 60000 }, async () => {
  const slide = (t, extra = {}) => ({ id: t.id, kind: 'movie', title: t.title, year: '2016', genres: ['Drama'], backdrop: `https://images.metahub.space/background/medium/${t.id}/img`, logo: null, poster: null, tint: '112233-445566-778899-aabbcc', description: 'A film.',
    rating: '7.0', why: 'popular', label: '#1 popular film', line: '', certification: '', ...extra });
  const b = await app({ '/api/entertainment/idle': { slides: [slide(RATED, { certification: 'PG-13' }), slide(BARE)] },
    '/api/entertainment/art': () => text(Buffer.from('<svg xmlns="http://www.w3.org/2000/svg" width="1920" height="1080"><rect width="1920" height="1080" fill="#223344"/></svg>'), 'image/svg+xml') },
  { viewport: { width: 1920, height: 1080 }, storage: { 'clearstream.idle': JSON.stringify({ seconds: 3, slide: 3000 }) }, args: MOUSE });
  try {
    await b.open('#/home');
    await b.waitFor(() => document.querySelector('.idle.is-on .idle-slide.is-on .idle-name'), { what: 'the first slide', timeout: 20000 });
    const first = await b.evaluate(() => { const c = document.querySelector('.idle-slide.is-on .idle-cert'); return c && { text: c.textContent, box: c.getBoundingClientRect().toJSON(),
      text2: document.querySelector('.idle-slide.is-on .idle-name').getBoundingClientRect().toJSON(), label: document.querySelector('.idle').getAttribute('aria-label') }; });
    assert.equal(first.text, 'PG-13');
    assert.match(first.label, /rated PG-13/);
    assert.ok(first.box.top > first.text2.bottom, 'under the name');
    await b.waitFor(() => document.querySelector('.idle-slide.is-on .idle-name')?.textContent === 'Film 002', { what: 'the second slide', timeout: 25000 });
    assert.equal(await b.evaluate(() => document.querySelectorAll('.idle-slide.is-on .idle-cert').length), 0, 'an unrated slide has no badge');
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

test('R3. the rating card: at the first frame, clear of the head and the controls, never in the way, gone in 4 s, again after 30 minutes paused', { skip, timeout: 120000 }, async () => {
  for (const [name, viewport, mobile] of [['phone', { width: 390, height: 844 }, true], ['desktop', { width: 1280, height: 800 }, false], ['tv', { width: 1920, height: 1080 }, false]]) {
    const b = await app(player({ certification: 'PG-13', descriptors: ['language', 'violence'] }), { viewport, mobile, args: AUTOPLAY });
    try {
      await b.open('#/watch/42');
      await start(b);
      const seen = await b.waitFor(card, { what: `${name}: the rating card`, timeout: 20000 });
      assert.equal(seen.text, 'PG-13language · violence');
      assert.equal(seen.role, 'status');
      assert.equal(seen.events, 'none', 'it takes no pointer');
      assert.equal(seen.parent, 'player-frame');
      const { frame, parts } = await b.evaluate(boxes);
      assert.ok(seen.box.left >= frame.left && seen.box.right <= frame.right && seen.box.top >= frame.top, `${name}: inside the player ${JSON.stringify(seen.box)}`);
      for (const part of parts) assert.equal(overlap(seen.box, part), false, `${name}: not over ${part.name}`);
      // A click at the card's own centre goes to what is under it: the card is never the target.
      assert.notEqual(await b.evaluate((x, y) => document.elementFromPoint(x, y)?.closest('.rating-card') != null, seen.box.x + 8, seen.box.y + 8), true);
      assert.equal(await b.evaluate(() => document.querySelector('dialog[open] .player-stage video').paused), false, 'the film plays while the card shows');
      await b.waitFor(() => !document.querySelector('.rating-card'), { what: `${name}: the card gone`, timeout: 8000 });
      // Paused 5 minutes: no card. Paused over 30: the card again.
      await b.evaluate(() => { const v = document.querySelector('dialog[open] .player-stage video'); v.currentTime = 0; v.play(); });
      await play(b);
      await b.evaluate(() => document.querySelector('dialog[open] .player-stage video').pause());
      await wait(150); // the pause event is heard before the clock moves
      await b.evaluate(() => { window.__skew += 5 * 60e3; });
      await b.evaluate(() => document.querySelector('dialog[open] .player-stage video').play());
      await play(b);
      await wait(600);
      assert.equal(await b.evaluate(card), null, `${name}: a short pause shows nothing`);
      await b.evaluate(() => document.querySelector('dialog[open] .player-stage video').pause());
      await wait(150);
      await b.evaluate(() => { window.__skew += 31 * 60e3; });
      await b.evaluate(() => document.querySelector('dialog[open] .player-stage video').play());
      assert.equal((await b.waitFor(card, { what: `${name}: the card after a long pause`, timeout: 8000 })).text, 'PG-13language · violence');
      await b.waitFor(() => !document.querySelector('.rating-card'), { what: 'gone again', timeout: 8000 });
      assert.deepEqual(await b.errors(), []);
    } finally { await b.close(); }
  }
});

test('R3b. no rating, no card (and no file); reduced motion gives no animation; a card that arrives after the film is already playing shows at once', { skip, timeout: 120000 }, async () => {
  let b = await app(player({}), { args: AUTOPLAY });
  try {
    await b.open('#/watch/42');
    await start(b);
    await play(b);
    await wait(1500);
    assert.equal(await b.evaluate(card), null);
    assert.equal(await b.evaluate(() => performance.getEntriesByType('resource').some((r) => /rating-card/.test(r.name))), false, 'the lazy file is never fetched for an unrated title');
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
  let release = () => {};
  const gate = new Promise((r) => { release = r; });
  b = await app({ ...player({}), '/api/media/42/display': () => gate.then(() => ({ title: 'Film', kind: 'movie', certification: 'R', descriptors: [] })) }, { args: AUTOPLAY });
  try {
    await b.send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-reduced-motion', value: 'reduce' }] });
    await b.open('#/watch/42');
    await start(b);
    await play(b);
    release();
    const seen = await b.waitFor(card, { what: 'the card for a film already playing', timeout: 8000 });
    assert.equal(seen.text, 'R');
    assert.equal(seen.animation, 'none', 'reduced motion: it appears and disappears, it does not fade');
    await b.waitFor(() => !document.querySelector('.rating-card'), { what: 'gone', timeout: 8000 });
  } finally { await b.close(); }
});

test('R4. Settings: the administrator sets a level per member and the PIN; a limited member sees only their own', { skip, timeout: 120000 }, async () => {
  const accounts = [{ username: 'sbx-admin', role: 'admin', ratings: 'all' }, { username: 'kid', role: 'member', ratings: 'kids' }, { username: 'mum', role: 'member', ratings: 'all' }];
  let pin = false;
  const asked = [];
  let b = await app({ '/api/auth/session': { ...SESSION, admin: true, username: 'sbx-admin' },
    '/api/admin/accounts': () => ({ accounts, ratings_pin: pin, ratings_source: false, errors: [], unattributed_downloads: 0 }),
    '/api/admin/accounts/kid': (r) => { asked.push(r); return reply(204); }, '/api/admin/ratings-pin': (r) => { asked.push(r); pin = !!r.body.pin; return reply(204); } });
  try {
    await b.open('#/system');
    await b.waitFor(() => document.querySelector('#ratings-kid'), { what: 'the ratings card', timeout: 20000 });
    const card = await b.evaluate(() => { const s = document.querySelector('#ratings-kid').closest('.panel'); return { text: s.textContent, kid: document.querySelector('#ratings-kid').value, mum: document.querySelector('#ratings-mum').value,
      options: [...document.querySelectorAll('#ratings-kid option')].map((o) => o.textContent), admin: !!document.querySelector('#ratings-sbx-admin'), label: s.querySelector('label[for=ratings-kid]').textContent }; });
    assert.deepEqual(card.options, ['Kids', 'Older kids', 'Teens', 'Everything']);
    assert.equal(card.kid, 'kids');
    assert.equal(card.mum, 'all');
    assert.equal(card.admin, false, 'the administrator has no level to set');
    assert.match(card.label, /kid · limited/, 'who is limited is in their row');
    assert.match(card.text, /Kids sees G and TV-Y; Older kids adds PG; Teens adds PG-13 and TV-14\. Titles with no rating are hidden from anyone with a limit\./);
    assert.match(card.text, /A PIN lets someone switch to a member on a device where a person with limits is signed in\. It never opens the administrator’s account\./);
    assert.match(card.text, /Ratings come from TMDB\. Turn it on in Settings → Connectors/);
    await b.evaluate(() => { const s = document.querySelector('#ratings-kid'); s.value = 'teens'; s.dispatchEvent(new Event('change', { bubbles: true })); });
    for (let i = 0; i < 100 && !asked.length; i++) await wait(50);
    assert.deepEqual(asked.map((r) => [r.method, r.body]), [['PATCH', { ratings: 'teens' }]]);
    // The PIN: letters are refused where it is typed; digits are saved; Remove appears.
    await b.click('#ratings-kid');
    await b.evaluate(() => document.querySelector('#ratings-kid').closest('.panel').querySelector('.device-buttons .btn').click());
    await b.waitFor(() => document.querySelector('dialog[open] #fd-pin'), { what: 'the PIN dialog' });
    assert.equal(await b.evaluate(() => document.querySelector('#fd-pin').getAttribute('inputmode')), 'numeric');
    await b.evaluate(() => { document.querySelector('#fd-pin').value = 'abc'; document.querySelector('dialog[open] form').requestSubmit(); });
    await b.waitFor(() => document.querySelector('#fd-pin-error')?.textContent === 'Use 6 to 8 digits.', { what: 'the digits-only message' });
    // Review M2: four digits are too few now
    await b.evaluate(() => { document.querySelector('#fd-pin-error').textContent = ''; document.querySelector('#fd-pin').value = '4821'; document.querySelector('dialog[open] form').requestSubmit(); });
    await b.waitFor(() => document.querySelector('#fd-pin-error')?.textContent === 'Use 6 to 8 digits.', { what: 'the six-digit message' });
    assert.equal(asked.length, 1, 'nothing was sent');
    await b.evaluate(() => { document.querySelector('#fd-pin').value = '482193'; document.querySelector('dialog[open] form').requestSubmit(); });
    await b.waitFor(() => [...document.querySelector('#ratings-kid').closest('.panel').querySelectorAll('.device-buttons .btn')].some((x) => x.textContent === 'Remove PIN'), { what: 'Remove PIN' });
    assert.deepEqual(asked.at(-1), { method: 'PUT', path: '/api/admin/ratings-pin', query: '', body: { pin: '482193' } });
    assert.equal(await b.evaluate(() => [...document.querySelector('#ratings-kid').closest('.panel').querySelectorAll('.device-buttons .btn')].map((x) => x.textContent).join('|')), 'Change PIN|Remove PIN');
    await b.evaluate(() => [...document.querySelector('#ratings-kid').closest('.panel').querySelectorAll('.device-buttons .btn')].find((x) => x.textContent === 'Remove PIN').click());
    await b.waitFor(() => document.querySelector('dialog[open] .btn-danger'), { what: 'the confirm' });
    await b.evaluate(() => document.querySelector('dialog[open] .btn-danger').click());
    await b.waitFor(() => [...document.querySelector('#ratings-kid').closest('.panel').querySelectorAll('.device-buttons .btn')].map((x) => x.textContent).join('|') === 'Set PIN', { what: 'back to Set PIN' });
    assert.deepEqual(asked.at(-1).body, { pin: null });
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
  b = await app({ '/api/auth/session': { ...SESSION, ratings: 'kids' } });
  try {
    await b.open('#/system');
    await b.waitFor(() => document.querySelector('#system-cards .panel-title'), { what: 'Settings', timeout: 20000 });
    const mine = await b.evaluate(() => [...document.querySelectorAll('#system-cards .panel')].find((p) => /Ratings/.test(p.querySelector('.panel-title').textContent))?.textContent ?? '');
    assert.match(mine, /Your ratings: Kids\. Ask a grown-up to change this\./);
    assert.equal(await b.evaluate(() => document.querySelectorAll('[id^=ratings-]').length + ([...document.querySelectorAll('#system-cards .panel')].find((p) => /Ratings/.test(p.querySelector('.panel-title').textContent))?.querySelectorAll('button, select, input').length ?? 0)), 0, 'no controls');
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
  b = await app({});
  try {
    await b.open('#/system');
    await b.waitFor(() => document.querySelector('#system-cards .panel-title'), { what: 'Settings', timeout: 20000 });
    assert.equal(await b.evaluate(() => [...document.querySelectorAll('#system-cards .panel-title')].some((t) => /Ratings/.test(t.textContent))), false, 'a member with no limit has no Ratings card');
  } finally { await b.close(); }
});

// R4b (day 38): the PIN row read "Set PIN null" for an administrator with no PIN: drawPin handed replaceChildren() a bare null
// for the missing Remove button, and the DOM prints a null as the text "null". The row's whole text, not just its buttons.
test('R4b. the PIN row reads "Set PIN" with no PIN, at first and after Remove; never "null"', { skip, timeout: 60000 }, async () => {
  let pin = false;
  const b = await app({ '/api/auth/session': { ...SESSION, admin: true, username: 'sbx-admin' },
    '/api/admin/accounts': () => ({ accounts: [{ username: 'sbx-admin', role: 'admin', ratings: 'all' }, { username: 'kid', role: 'member', ratings: 'kids' }],
      ratings_pin: pin, ratings_source: false, errors: [], unattributed_downloads: 0 }),
    '/api/admin/ratings-pin': (r) => { pin = !!r.body.pin; return reply(204); } }, { viewport: { width: 390, height: 844 }, mobile: true });
  const row = () => { const r = document.querySelector('#ratings-kid')?.closest('.panel')?.querySelector('.device-buttons');
    return r && { text: r.textContent, nodes: r.childNodes.length }; };
  try {
    await b.open('#/system');
    await b.evaluate(`window.__row = ${row}`);
    const first = await b.waitFor(() => window.__row(), { what: 'the PIN row', timeout: 20000 });
    assert.deepEqual(first, { text: 'Set PIN', nodes: 1 }, 'before: "Set PIN" + a "null" text node');
    assert.doesNotMatch(await b.evaluate(() => document.querySelector('#ratings-kid').closest('.panel').textContent), /\bnull\b/);
    await b.evaluate(() => document.querySelector('#ratings-kid').closest('.panel').querySelector('.device-buttons .btn').click());
    await b.waitFor(() => document.querySelector('dialog[open] #fd-pin'), { what: 'the PIN dialog' });
    await b.evaluate(() => { document.querySelector('#fd-pin').value = '482193'; document.querySelector('dialog[open] form').requestSubmit(); });
    assert.deepEqual(await b.waitFor(() => { const r = window.__row(); return r?.nodes === 2 ? r : null; }, { what: 'Change and Remove' }), { text: 'Change PINRemove PIN', nodes: 2 });
    await b.evaluate(() => [...document.querySelectorAll('.device-buttons .btn')].find((x) => x.textContent === 'Remove PIN').click());
    await b.waitFor(() => document.querySelector('dialog[open] .btn-danger'), { what: 'the confirm' });
    await b.evaluate(() => document.querySelector('dialog[open] .btn-danger').click());
    assert.deepEqual(await b.waitFor(() => { const r = window.__row(); return r?.text.startsWith('Set PIN') ? r : null; }, { what: 'back to Set PIN' }), { text: 'Set PIN', nodes: 1 });
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

test('R5. the switch prompt: password or PIN, and a wrong or too many in the server’s words', { skip, timeout: 60000 }, async () => {
  const sent = [];
  const answers = [reply(401, { detail: 'That PIN isn’t right', tries_left: 2 }), reply(401, { detail: 'That PIN isn’t right', tries_left: 5 }), reply(429, { detail: 'Too many wrong PINs. Try again later, or use the password.', retry_after: 60 })];
  const b = await app({ '/api/auth/session': { ...SESSION, ratings: 'kids', accounts: [{ username: 'mum', avatar: null, asks: true, pin: true }, { username: 'gran', avatar: null, asks: false }] },
    '/api/auth/switch': (r) => { sent.push(r.body); return answers[sent.length - 1] ?? reply(404, { detail: 'gone' }); } });
  try {
    await b.open('#/home');
    await b.click('.avatar-btn');
    await b.click('#menu-switch .menu-item[aria-label="Switch to mum"]');
    await b.waitFor(() => document.querySelector('dialog[open] #fd-password'), { what: 'the prompt' });
    const prompt = await b.evaluate(() => ({ title: document.querySelector('dialog[open] h2').textContent, text: document.querySelector('dialog[open] .muted').textContent,
      label: document.querySelector('dialog[open] label[for=fd-password]').textContent, type: document.querySelector('#fd-password').type, mode: document.querySelector('#fd-password').getAttribute('inputmode') }));
    assert.deepEqual(prompt, { title: 'Switch to mum', text: 'This needs a grown-up. Enter the password or PIN.', label: 'Password or PIN', type: 'password', mode: null });
    await b.evaluate(() => { document.querySelector('dialog[open] form').requestSubmit(); });
    await b.waitFor(() => document.querySelector('#fd-password-error')?.textContent === 'Enter the password or PIN.', { what: 'the empty message' });
    for (const [pin, said] of [['123400', 'That PIN isn’t right. 2 more tries before a pause.'], ['123500', 'That PIN isn’t right'], ['123600', 'Too many wrong PINs. Try again later, or use the password.']]) {
      await b.evaluate((v) => { document.querySelector('#fd-password').value = v; document.querySelector('dialog[open] form').requestSubmit(); }, pin);
      await b.waitFor((s) => document.querySelector('dialog[open] .form-error')?.textContent === s, { what: `"${said}"` }, said);
    }
    assert.deepEqual(sent.map((s) => s.password), ['123400', '123500', '123600']);
    assert.deepEqual(sent[0], { username: 'mum', password: '123400' });
  } finally { await b.close(); }
});

test('R5b. the administrator’s tile asks for the password only (a PIN never opens it)', { skip, timeout: 60000 }, async () => {
  const b = await app({ '/api/auth/session': { ...SESSION, ratings: 'kids', accounts: [{ username: 'admin', avatar: null, asks: true, pin: false }] } });
  try {
    await b.open('#/home');
    await b.click('.avatar-btn');
    await b.click('#menu-switch .menu-item[aria-label="Switch to admin"]');
    await b.waitFor(() => document.querySelector('dialog[open] #fd-password'), { what: 'the prompt' });
    const prompt = await b.evaluate(() => ({ text: document.querySelector('dialog[open] .muted').textContent, label: document.querySelector('dialog[open] label[for=fd-password]').textContent }));
    assert.deepEqual(prompt, { text: 'This account opens everything, so it asks for its password.', label: 'Password' });
  } finally { await b.close(); }
});

test('R6. a ratings refusal reads as the server wrote it: a title page, Play, Get & play, adding to the list', { skip, timeout: 90000 }, async () => {
  const said = 'This one is rated R. Ask a grown-up to change your ratings in Settings.';
  const refuse = reply(403, { detail: said });
  const heard = (b, ms = 10000) => b.waitFor((s) => [...document.querySelectorAll('[role=status], [role=alert], .toast')].some((e) => e.textContent.includes(s)) || document.body.textContent.includes(s), { what: `"${said}" on the page`, timeout: ms }, said);
  let b = await app({ '/api/auth/session': { ...SESSION, ratings: 'kids' }, '/api/entertainment/title/movie/tt1000001': refuse });
  try {
    await b.open('#/title/movie/tt1000001');
    await heard(b);
  } finally { await b.close(); }
  b = await app({ '/api/auth/session': { ...SESSION, ratings: 'kids' }, '/api/media/42': refuse });
  try {
    await b.open('#/watch/42');
    await heard(b);
  } finally { await b.close(); }
  // A file the list already shows, refused at the playback information: the player says it plainly (no error number).
  b = await app({ '/api/auth/session': { ...SESSION, ratings: 'kids' }, '/api/media/42': MEDIA, '/api/media/42/playback-info': refuse, '/api/playback/42': { position: 0, duration: 0 }, '/api/media/42/display': { title: 'Film', kind: 'movie' } });
  try {
    await b.open('#/watch/42');
    await heard(b);
  } finally { await b.close(); }
  // Adding to the list and Get & play, from the title page itself.
  b = await app({ '/api/auth/session': { ...SESSION, ratings: 'kids' }, '/api/entertainment/watchlist/movie/tt1000002': refuse, '/api/entertainment/play': refuse,
    '/api/entertainment/get': refuse, '/api/smartget': refuse });
  try {
    await b.open('#/title/movie/tt1000002');
    await b.waitFor(() => document.querySelector('#title-dialog[open] .meta-row'), { what: 'the title page' });
    const save = await b.evaluate(() => { const x = [...document.querySelectorAll('#title-dialog button')].find((y) => /My List/i.test(y.getAttribute('aria-label') || y.textContent)); if (x) x.click(); return !!x; });
    assert.ok(save, 'a My List button');
    await heard(b);
  } finally { await b.close(); }
  b = await app({ '/api/auth/session': { ...SESSION, ratings: 'kids' }, '/api/entertainment/releases/movie/tt1000002': refuse, '/api/entertainment/availability/movie/tt1000002': { local: [], downloads: [], library: [] } });
  try {
    await b.open('#/title/movie/tt1000002');
    await b.waitFor(() => document.querySelector('#title-dialog[open] .meta-row'), { what: 'the title page' });
    await b.evaluate(() => [...document.querySelectorAll('#title-dialog button')].find((y) => /Get & play/.test(y.textContent)).click());
    await b.waitFor(() => [...document.querySelectorAll('dialog[open] button')].find((y) => /I have the right/.test(y.textContent)), { what: 'the first-time rights prompt' });
    await b.evaluate(() => [...document.querySelectorAll('dialog[open] button')].find((y) => /I have the right/.test(y.textContent)).click());
    await heard(b);
  } finally { await b.close(); }
});
