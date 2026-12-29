'use strict';
// Day 40 (README "Day 40: a show not in the library lists its episodes"). A show found in Search that isn't on this NAS
// opened on its title page with Get & play and no episodes at all: the rail was drawn only for a library show. The web
// lists that show's seasons and episodes from the title's own `episodes` (each with its still and synopsis), and the
// owner browses that way. Here the real app (www/) runs in headless Chrome at 1920x1080 against a fake server
// (../../../tests/sheet_browser.js), driven with the remote's keys only: Search, the show's name typed, its card, OK.
// Run: node --test tests/libless40.test.js. Skipped without Chrome or Chromium (CHROME=path to choose one).
// TV_WWW: another tree's www/ (the code before this change, to see it fail there). TV_SHOTS: a folder for screenshots.
// L1  The page lists its seasons (no specials chip) and opens on Get & play's season: every episode its still (or the
//     placeholder) and its synopsis; nothing dimmed and no "Not downloaded" on every card, since nothing of it is here
// L2  Another season: one not aired says when; OK on an aired episode is that episode's Get & play
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const zlib = require('node:zlib');
const { launch, chrome, text, reply } = require('../../../tests/sheet_browser.js');

const WWW = path.resolve(process.env.TV_WWW || path.join(__dirname, '..', 'www'));
const SHOTS = process.env.TV_SHOTS || '';
const skip = !chrome() && 'no Chrome or Chromium';
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const USER = 'sbx-member';
const ID = 'tt4100001';

// A real PNG (16x9, one colour) so an <img> loads with a natural width, as a still does.
function png(rgb) {
  const crcTable = Array.from({ length: 256 }, (_, n) => { let c = n; for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1; return c >>> 0; });
  const crc = (buf) => { let c = 0xffffffff; for (const b of buf) c = crcTable[(c ^ b) & 0xff] ^ (c >>> 8); return (c ^ 0xffffffff) >>> 0; };
  const chunk = (type, data) => {
    const len = Buffer.alloc(4); len.writeUInt32BE(data.length);
    const body = Buffer.concat([Buffer.from(type), data]);
    const sum = Buffer.alloc(4); sum.writeUInt32BE(crc(body));
    return Buffer.concat([len, body, sum]);
  };
  const w = 16, hgt = 9, ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(w, 0); ihdr.writeUInt32BE(hgt, 4); ihdr[8] = 8; ihdr[9] = 2;
  const rows = Buffer.concat(Array.from({ length: hgt }, () => Buffer.from([0, ...Array.from({ length: w }, () => rgb).flat()])));
  return Buffer.concat([Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]), chunk('IHDR', ihdr), chunk('IDAT', zlib.deflateSync(rows)), chunk('IEND', Buffer.alloc(0))]);
}
const STILL = (s, e) => `https://image.tmdb.org/t/p/w300/far-s${s}e${e}.jpg`;
const DAY = 86400000;
const iso = (ms) => new Date(ms).toISOString().slice(0, 10);
const OVERVIEW = (s, e) => `Season ${s}, episode ${e}: the lighthouse keeper hears the bell again.`;
// S0: a special (no chip of its own). S1: E1, E2 with stills, E3 the catalog has no still for.
// S2: E1, E2 aired, E3 airs in 30 days (a still and a synopsis already).
const EPISODES = [
  { season: 0, episode: 1, title: 'Behind the bell', released: '2023-12-01', overview: 'A special.', still: STILL(0, 1) },
  ...[1, 2, 3].map((e) => ({ season: 1, episode: e, title: `Bell ${e}`, released: '2024-03-0' + e, overview: OVERVIEW(1, e), still: e === 3 ? null : STILL(1, e) })),
  ...[1, 2, 3].map((e) => ({ season: 2, episode: e, title: `Fog ${e}`, released: e === 3 ? iso(Date.now() + 30 * DAY) : '2025-04-0' + e, overview: OVERVIEW(2, e), still: STILL(2, e) })),
];
const NAME = 'Far Light';
const HIT = { id: ID, kind: 'series', title: NAME, year: '2024', poster: null };
const TITLE = { id: ID, kind: 'series', title: NAME, year: '2024', description: 'A keeper alone on a rock.', backdrop: 'https://image.tmdb.org/t/p/w1280/far.jpg',
  poster: null, genres: [], cast: [], directors: [], episodes: EPISODES };
// The library holds one film, and not this show.
const FILM = { kind: 'movie', name: 'Other Film', year: '2020', title: { id: 'tt4100999', kind: 'movie', title: 'Other Film' },
  files: [{ media: { id: 901, title: 'Other Film', kind: 'video', rel_path: 'Films/Other Film.mp4', size: 1, mtime: 1 } }] };
const answers = {
  '/api/auth/session': { authenticated: true, setup_required: false, username: USER, csrf_token: 'x', admin: false },
  '/api/library': { items: [FILM], total: 1, page: 1, page_size: 100 },
  '/api/entertainment/watchlist': [],
  '/api/entertainment/catalog': (req) => ({ items: /kind=series/.test(req.query) && /q=far/i.test(req.query) ? [HIT] : [] }),
  [`/api/entertainment/title/series/${ID}`]: TITLE,
  '/api/entertainment/art': text(png([40, 120, 160]), 'image/png'),
};

async function press(b, k, n = 1) {
  for (let i = 0; i < n; i++) await b.key(k);
  await wait(450);
}
async function shot(b, name) {
  if (!SHOTS) return;
  const { data } = await b.send('Page.captureScreenshot', { format: 'png' });
  fs.mkdirSync(SHOTS, { recursive: true });
  fs.writeFileSync(path.join(SHOTS, name), Buffer.from(data, 'base64'));
}
// Every episode card on screen as drawn: its picture (a loaded <img> that is shown, and what it was asked from), a
// placeholder, whether it is dimmed, and the lines under its title that are on screen (where it is, its synopsis).
function cards() {
  return [...document.querySelectorAll('.screen.active .ep')].map((c) => {
    const pics = [...c.querySelectorAll('.thumb > img')].filter((i) => !i.classList.contains('hidden') && i.complete && i.naturalWidth > 0);
    const ph = c.querySelector('.thumb .ph');
    const shown = (el) => !!el && getComputedStyle(el).display !== 'none' && el.getBoundingClientRect().height > 0;
    const syn = [...c.querySelectorAll('.body > *')].filter((el) => el.tagName !== 'B' && shown(el)).map((el) => el.textContent.trim()).filter(Boolean);
    const thumb = c.querySelector('.thumb > img, .thumb .ph');
    return { title: c.querySelector('.body b')?.textContent || '', pic: pics[0] ? decodeURIComponent(pics[0].getAttribute('src')) : null,
      placeholder: shown(ph), text: syn, opacity: thumb ? Number(getComputedStyle(thumb).opacity) : null };
  });
}
function chips() {
  return [...document.querySelectorAll('.screen.active .seasons .chip')].map((c) => ({ text: c.textContent.trim(),
    current: c.classList.contains('current'), opacity: Number(getComputedStyle(c).opacity) }));
}
// Home, Search, the show's name typed on the remote's keys, right from the keyboard to its card, OK.
async function start(more = {}) {
  const b = await launch({ answers: { ...answers, ...more }, viewport: { width: 1920, height: 1080 }, staticDir: WWW,
    storage: { 'cs-tv:who': JSON.stringify({ user: USER, at: Date.now() }) } });
  await b.send('Page.navigate', { url: 'http://clearstream.test/static/index.html' });
  await b.waitFor(() => document.querySelector('.screen.active .is-focus'), { what: 'Home with the focus' });
  await wait(600);
  await press(b, 'ArrowUp', 7);
  const order = ['home', 'search', 'films', 'series', 'mylist', 'settings'];
  for (let i = 0; i < 10; i++) {
    const at = await b.evaluate(() => document.querySelector('.screen.active .is-focus')?.getAttribute('data-tab') || null);
    if (at === 'search') break;
    await press(b, !at || order.indexOf(at) < order.indexOf('search') ? 'ArrowRight' : 'ArrowLeft');
  }
  await press(b, 'Enter');
  for (const c of 'far') await b.key(c);
  await b.waitFor((n) => [...document.querySelectorAll('.screen.active .card')].some((c) => c.textContent.includes(n)), { what: 'the show in Search' }, NAME);
  await wait(400);
  for (let i = 0; i < 10; i++) {
    if (await b.evaluate((n) => (document.querySelector('.screen.active .card.is-focus')?.textContent || '').includes(n), NAME)) break;
    await press(b, 'ArrowRight');
  }
  await press(b, 'Enter');
  await b.waitFor((n) => (document.querySelector('.screen.active .t-head h1')?.textContent || '') === n, { what: 'its title page' }, NAME);
  await b.waitFor(() => !document.querySelector('.screen.active .btn.primary.pending'), { what: 'the page ready (Get & play, not Loading)' });
  await wait(800);
  return b;
}
async function season(b, n) {
  for (let i = 0; i < 6; i++) {
    if (await b.evaluate(() => !!document.querySelector('.screen.active .chip.is-focus'))) break;
    await press(b, 'ArrowDown');
  }
  for (let i = 0; i < 6; i++) {
    const at = await b.evaluate(() => document.querySelector('.screen.active .chip.is-focus')?.textContent || '');
    if (at.trim() === 'Season ' + n) break;
    await press(b, 'ArrowRight');
  }
  await press(b, 'Enter');
  await b.waitFor((t) => (document.querySelector('.screen.active .chip.current')?.textContent || '').trim() === t, { what: `season ${n}` }, 'Season ' + n);
  await wait(800);
}
function find(list, title) {
  const c = list.find((x) => x.title.startsWith(title));
  assert.ok(c, `a card for "${title}" among ${JSON.stringify(list.map((x) => x.title))}`);
  return c;
}
async function noErrors(b) {
  assert.deepEqual(await b.errors(), [], 'no page errors or console.error');
}
const settled = () => [...document.querySelectorAll('.screen.active .ep .thumb > img')].every((i) => i.complete);

test('L1. A show not in the library lists its seasons and episodes: each its still or placeholder and its synopsis', { skip }, async () => {
  const b = await start();
  try {
    const rail = await b.evaluate(() => document.querySelectorAll('.screen.active .ep').length);
    await shot(b, 'l1-page.png');
    assert.ok(rail >= 3, `the page lists the show's episodes (episode cards drawn: ${rail})`);
    const seasons = await b.evaluate(chips);
    assert.deepEqual(seasons.map((c) => c.text), ['Season 1', 'Season 2'], 'one chip a season, the specials none');
    assert.equal(seasons.find((c) => c.current)?.text, 'Season 1', "it opens on Get & play's season (S1 E1)");
    assert.ok(seasons.every((c) => c.opacity === 1), `no season dimmed when nothing of the show is here (${JSON.stringify(seasons)})`);
    await b.waitFor(settled, { what: 'pictures settled' });
    const list = await b.evaluate(cards);
    for (const e of [1, 2]) {
      const c = find(list, `${e}. Bell ${e}`);
      assert.ok(c.pic && c.pic.startsWith('/api/entertainment/art?u=') && c.pic.includes(STILL(1, e)), `S1 E${e}: the catalog's still, asked of this server (${c.pic})`);
      assert.ok(c.text.includes(OVERVIEW(1, e)), `S1 E${e}: its synopsis (${JSON.stringify(c.text)})`);
    }
    const e3 = find(list, '3. Bell 3');
    assert.ok(e3.placeholder, 'S1 E3, no still in the catalog: the placeholder');
    assert.ok(e3.text.includes(OVERVIEW(1, 3)), `S1 E3: its synopsis (${JSON.stringify(e3.text)})`);
    assert.deepEqual(list.filter((c) => /Not downloaded|Get & play/.test(c.text)).map((c) => c.title), [],
      'no "Not downloaded" on every card of a show with nothing here (the web\'s day 37 rule)');
    assert.ok(list.every((c) => c.opacity === 1), `no card dimmed (${JSON.stringify(list.map((c) => c.opacity))})`);
    await press(b, 'ArrowDown', 2);
    await shot(b, 'l1-rail.png');
    await noErrors(b);
  } finally { await b.close(); }
});

test('L2. Another season: one not aired says when; OK on an aired episode is its Get & play', { skip }, async () => {
  const b = await start();
  try {
    await b.waitFor(() => document.querySelectorAll('.screen.active .ep').length >= 3, { what: 'the episode rail', timeout: 3000 });
    await season(b, 2);
    await b.waitFor(settled, { what: 'pictures settled' });
    const list = await b.evaluate(cards);
    for (const e of [1, 2, 3]) {
      const c = find(list, `${e}. Fog ${e}`);
      assert.ok(c.pic && c.pic.includes(STILL(2, e)), `S2 E${e}: the catalog's still (${c.pic})`);
      assert.ok(c.text.includes(OVERVIEW(2, e)), `S2 E${e}: its synopsis (${JSON.stringify(c.text)})`);
    }
    assert.ok(find(list, '3. Fog 3').text.some((t) => /^Coming /.test(t)), 'S2 E3, not aired: says when');
    await noErrors(b);
    // Down to the rail (its first card, S2 E1), OK: the rights note once, then that episode's Get & play.
    for (let i = 0; i < 4; i++) {
      if (await b.evaluate(() => !!document.querySelector('.screen.active .ep.is-focus'))) break;
      await press(b, 'ArrowDown');
    }
    assert.match(await b.evaluate(() => document.querySelector('.screen.active .ep.is-focus .body b')?.textContent || ''), /^1\. Fog 1/);
    await press(b, 'Enter');
    await b.waitFor(() => /Before your first new title/.test(document.body.textContent), { what: 'the rights note' });
    await press(b, 'ArrowLeft'); // #325: it opens on Cancel; the accept is to its left
    await press(b, 'Enter');
    const asked = async () => b.requests.some((r) => r.path === `/api/entertainment/releases/series/${ID}` && /season=2&episode=1&/.test(r.query));
    for (let i = 0; i < 40 && !(await asked()); i++) await wait(100);
    assert.ok(await asked(), `S2 E1's Get & play asks for that episode (${JSON.stringify(b.requests.filter((r) => /releases/.test(r.path)))})`);
  } finally { await b.close(); }
});

// L3. Bugfinder #325 (docs/notes/tv/325-box-keeps-the-focus.md; the real-life tester on a TV, Dec 28): the
// rights question opened with the remote's focus still on Get & play behind it, so OK pressed Get & play again and the
// question went round twice. A late answer redraws the page behind the box (here My List's add, refused after a slow
// server) and the redraw put the focus back on the page's first button. Now the box keeps the focus, Cancel (the safe
// choice) first, and the focus returns to the page's Get & play when the box closes.
test('L3. The rights question keeps the focus, Cancel first, while a late answer redraws the page behind it', { skip }, async () => {
  let answer;
  const held = new Promise((r) => { answer = r; });
  const b = await start({ [`/api/entertainment/watchlist/series/${ID}`]: async () => { await held; return reply(409, { detail: 'Not now.' }); } });
  const focused = () => [...document.querySelectorAll('.is-focus')].map((el) => ({ text: el.textContent.trim(), inBox: !!el.closest('.modal') }));
  const box = () => document.querySelector('.modal')?.textContent || '';
  try {
    const first = await b.evaluate(focused);
    assert.equal(first.length, 1);
    assert.match(first[0].text, /^Get & play/);
    await press(b, 'ArrowRight');
    assert.deepEqual(await b.evaluate(focused), [{ text: 'My List', inBox: false }]);
    await press(b, 'Enter'); // the add waits on the server
    await press(b, 'ArrowLeft');
    await press(b, 'Enter');
    await b.waitFor((re) => new RegExp(re).test(document.querySelector('.modal')?.textContent || ''), { what: 'the rights question' }, '^Before your first new title');
    assert.deepEqual(await b.evaluate(focused), [{ text: 'Cancel', inBox: true }], 'the focus is in the box, on the safe choice');
    answer(); // My List's refusal comes back: the page behind the box is drawn again ("On My List" back to "My List")
    await b.waitFor(() => !/On My List/.test(document.querySelector('.screen.active .t-actions')?.textContent || ''), { what: 'the redraw behind the box' });
    await wait(300);
    assert.deepEqual(await b.evaluate(focused), [{ text: 'Cancel', inBox: true }], 'was [Get & play, not in the box]: the redraw took the focus');
    await press(b, 'Enter'); // Cancel
    assert.equal(await b.evaluate(box), '', 'Cancel closed it');
    const back = await b.evaluate(focused);
    assert.equal(back.length, 1);
    assert.match(back[0].text, /^Get & play/, "the focus is back on the redrawn page's Get & play");
    assert.ok(!b.requests.some((r) => /from-result|\/releases\/series\/.*order=true/.test(r.path + '?' + r.query)), 'Cancel got nothing');
    await press(b, 'Enter'); // asked again (Cancel isn't an answer); the accept is one Left away
    await b.waitFor(() => /Before your first new title/.test(document.querySelector('.modal')?.textContent || ''), { what: 'the rights question again' });
    await press(b, 'ArrowLeft');
    assert.deepEqual(await b.evaluate(focused), [{ text: 'I have the right: Get & play', inBox: true }]);
    await noErrors(b);
  } finally { await b.close(); }
});
