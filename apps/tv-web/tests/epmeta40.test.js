'use strict';
// Day 40 P0 (README "Day 40: every episode has its picture and its synopsis"; the owner: "10foot ui no thumbnails on
// episodes you don't have downloaded and or no synopsis"). A show's episode rail drew a picture only for an episode on
// the NAS and put "Not downloaded" where the synopsis goes, though the show's list carries each episode's `still` and
// `overview`. Here the real app (www/) runs in headless Chrome at 1920x1080 against a fake server
// (../../../tests/sheet_browser.js), is driven with the remote's keys only, and every episode card is read as drawn.
// Run: node --test tests/epmeta40.test.js. Skipped without Chrome or Chromium (CHROME=path to choose one).
// TV_WWW: another tree's www/ (the code before this change, to see it fail there). TV_SHOTS: a folder for screenshots.
// M1  A season partly here: the episodes not here show the catalog's still (asked of this server) and their synopsis;
//     the ones here keep their own frame and show theirs too; one with no still gets the placeholder, not a bare box
// M2  A season with nothing here: every episode its still and synopsis, one not aired says when, with its synopsis
// M3  A still that fails to load leaves the placeholder, never an empty box
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const zlib = require('node:zlib');
const { launch, chrome, reply, text } = require('../../../tests/sheet_browser.js');

const WWW = path.resolve(process.env.TV_WWW || path.join(__dirname, '..', 'www'));
const SHOTS = process.env.TV_SHOTS || '';
const skip = !chrome() && 'no Chrome or Chromium';
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const USER = 'sbx-member';
const ID = 'tt4000001';

// A real PNG (16x9, one colour) so an <img> loads with a natural width, as a still or a frame does.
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
const STILL = (s, e) => `https://image.tmdb.org/t/p/w300/still-s${s}e${e}.jpg`;
const BACKDROP = 'https://image.tmdb.org/t/p/w1280/backdrop.jpg';
const DAY = 86400000;
const iso = (ms) => new Date(ms).toISOString().slice(0, 10);
const OVERVIEW = (s, e) => `Season ${s}, episode ${e}: the crew finds what the storm left on the shore.`;
// S1: E1, E2 here, E3 not here with a still, E4 not here and the catalog has no still for it.
// S2: nothing here; E1, E2 aired with stills, E3 airs in 30 days (a still and a synopsis already).
// S3: nothing here; E1's still fails to load.
const EPISODES = [
  ...[1, 2, 3, 4].map((e) => ({ season: 1, episode: e, title: `Shore ${e}`, released: '2024-01-0' + e, overview: OVERVIEW(1, e), still: e === 4 ? null : STILL(1, e) })),
  ...[1, 2, 3].map((e) => ({ season: 2, episode: e, title: `Tide ${e}`, released: e === 3 ? iso(Date.now() + 30 * DAY) : '2025-02-0' + e, overview: OVERVIEW(2, e), still: STILL(2, e) })),
  { season: 3, episode: 1, title: 'Broken', released: '2025-09-01', overview: OVERVIEW(3, 1), still: 'https://image.tmdb.org/t/p/w300/broken.jpg' },
];
const NAME = 'Storm Shore';
const files = [1, 2].map((e) => ({ season: 1, episodes: [e], position: e === 1 ? 600 : 0, duration: 2580,
  media: { id: 700 + e, title: `${NAME} S01E0${e}`, kind: 'video', rel_path: `Shows/${NAME}/S01E0${e}.mkv`, size: 1, mtime: 1 } }));
const SHOW = { kind: 'series', name: NAME, year: '2024', title: { id: ID, kind: 'series', title: NAME }, files };
const TITLE = { id: ID, kind: 'series', title: NAME, year: '2024', description: 'A coastal town after the storm.', backdrop: BACKDROP,
  poster: null, genres: [], cast: [], directors: [], episodes: EPISODES };
const status = (ep) => (ep.season === 1 && ep.episode <= 2 ? 'ready' : new Date(ep.released) > new Date() ? 'upcoming' : 'missing');
const INVENTORY = { title: TITLE, episodes: EPISODES.map((ep) => ({ ...ep, status: status(ep), media_ids: status(ep) === 'ready' ? [700 + ep.episode] : [] })),
  summary: { ready: 2, missing: 4, downloading: 0, upcoming: 1, unknown: 0, total: 8, specials_ready: 0, seasons: 3, complete: false }, downloads_error: null };
const answers = {
  '/api/auth/session': { authenticated: true, setup_required: false, username: USER, csrf_token: 'x', admin: false },
  '/api/library': { items: [SHOW], total: 1, page: 1, page_size: 100 },
  [`/api/entertainment/title/series/${ID}`]: TITLE,
  [`/api/library/series/${ID}/episodes`]: INVENTORY,
  '/api/entertainment/art': (req) => (/broken/.test(decodeURIComponent(req.query)) ? reply(404, { detail: 'Not found' }) : text(png([40, 120, 160]), 'image/png')),
  '/api/media/701/thumbnail': text(png([160, 90, 40]), 'image/png'),
  '/api/media/702/thumbnail': text(png([160, 90, 40]), 'image/png'),
  '/api/playback/701': { position: 600, duration: 2580 },
  '/api/playback/702': { position: 0, duration: 2580 },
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
// placeholder, and the lines under its title that are on screen (where it is, its synopsis).
function cards() {
  return [...document.querySelectorAll('.screen.active .ep')].map((c) => {
    const pics = [...c.querySelectorAll('.thumb > img')].filter((i) => !i.classList.contains('hidden') && i.complete && i.naturalWidth > 0);
    const ph = c.querySelector('.thumb .ph');
    const shown = (el) => !!el && getComputedStyle(el).display !== 'none' && el.getBoundingClientRect().height > 0;
    // Each line under the title that is on screen (laid out, not clipped to nothing), whatever it is called.
    const syn = [...c.querySelectorAll('.body > *')].filter((el) => el.tagName !== 'B' && shown(el)).map((el) => el.textContent.trim()).filter(Boolean);
    return { title: c.querySelector('.body b')?.textContent || '', missing: c.classList.contains('missing'),
      pic: pics[0] ? decodeURIComponent(pics[0].getAttribute('src')) : null, placeholder: shown(ph),
      text: syn };
  });
}
async function start() {
  const b = await launch({ answers, viewport: { width: 1920, height: 1080 }, staticDir: WWW,
    storage: { 'cs-tv:who': JSON.stringify({ user: USER, at: Date.now() }) } });
  await b.send('Page.navigate', { url: 'http://clearstream.test/static/index.html' });
  await b.waitFor(() => document.querySelector('.screen.active .is-focus'), { what: 'Home with the focus' });
  await wait(600);
  // Series tab, its one show, its page.
  await press(b, 'ArrowUp', 7);
  const order = ['home', 'search', 'films', 'series', 'mylist', 'settings'];
  for (let i = 0; i < 10; i++) {
    const at = await b.evaluate(() => document.querySelector('.screen.active .is-focus')?.getAttribute('data-tab') || null);
    if (at === 'series') break;
    await press(b, !at || order.indexOf(at) < order.indexOf('series') ? 'ArrowRight' : 'ArrowLeft');
  }
  await press(b, 'Enter');
  await b.waitFor(() => document.querySelector('.screen.active .cards-grid .card'), { what: 'the series grid' });
  await press(b, 'ArrowDown');
  await press(b, 'Enter');
  await b.waitFor(() => document.querySelectorAll('.screen.active .ep').length >= 4, { what: 'the episode rail' });
  await wait(800);
  return b;
}
// Down from the page's buttons to the season chips, then right to the season wanted and OK.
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

test('M1. A season partly here: every episode its picture (or the placeholder) and its synopsis', { skip }, async () => {
  const b = await start();
  try {
    await b.waitFor(() => [...document.querySelectorAll('.screen.active .ep .thumb > img')].every((i) => i.complete), { what: 'pictures settled' });
    const list = await b.evaluate(cards);
    await shot(b, 'm1-season1.png');
    for (const e of [1, 2]) {
      const c = find(list, `${e}. Shore ${e}`);
      assert.equal(c.missing, false);
      assert.match(c.pic || '', new RegExp(`/api/media/70${e}/thumbnail`), `S1 E${e} is here: its own frame`);
      assert.ok(c.text.includes(OVERVIEW(1, e)), `S1 E${e}: its synopsis (${JSON.stringify(c.text)})`);
    }
    const e3 = find(list, '3. Shore 3');
    assert.equal(e3.missing, true);
    assert.ok(e3.pic, 'S1 E3, not here, has a picture');
    assert.ok(e3.pic.startsWith('/api/entertainment/art?u=') && e3.pic.includes(STILL(1, 3)),
      `S1 E3's picture is the catalog's still, asked of this server: ${e3.pic}`);
    assert.ok(e3.text.includes(OVERVIEW(1, 3)), `S1 E3: its synopsis (${JSON.stringify(e3.text)})`);
    assert.ok(e3.text.includes('Not downloaded'), 'S1 E3 still says it is not here');
    const e4 = find(list, '4. Shore 4');
    assert.equal(e4.pic, null, 'S1 E4 has no still of its own: no picture asked for it');
    assert.ok(e4.placeholder, 'S1 E4, no still in the catalog: the placeholder, not a bare box');
    assert.ok(e4.text.includes(OVERVIEW(1, 4)), `S1 E4: its synopsis (${JSON.stringify(e4.text)})`);
    await noErrors(b);
  } finally { await b.close(); }
});

test('M2. A season with nothing here: every episode its still and synopsis; one not aired says when', { skip }, async () => {
  const b = await start();
  try {
    await season(b, 2);
    await b.waitFor(() => [...document.querySelectorAll('.screen.active .ep .thumb > img')].every((i) => i.complete), { what: 'pictures settled' });
    const list = await b.evaluate(cards);
    // The rail itself, focused on its first card, for the screenshot.
    await press(b, 'ArrowDown');
    await shot(b, 'm2-season2.png');
    for (const e of [1, 2, 3]) {
      const c = find(list, `${e}. Tide ${e}`);
      assert.ok(c.pic && c.pic.includes(STILL(2, e)), `S2 E${e}: the catalog's still (${c.pic})`);
      assert.ok(c.text.includes(OVERVIEW(2, e)), `S2 E${e}: its synopsis (${JSON.stringify(c.text)})`);
    }
    assert.ok(find(list, '3. Tide 3').text.some((t) => /^Coming /.test(t)), 'S2 E3, not aired: says when');
    await noErrors(b);
  } finally { await b.close(); }
});

test('M3. A still that fails to load leaves the placeholder, never an empty box', { skip }, async () => {
  const b = await start();
  try {
    await season(b, 3);
    await b.waitFor(() => !!document.querySelector('.screen.active .ep .thumb .ph'), { what: 'the placeholder', timeout: 5000 }).catch(() => null);
    const c = find(await b.evaluate(cards), '1. Broken');
    assert.ok(c.placeholder, 'S3 E1, its still failed: the placeholder');
    assert.ok(c.text.includes(OVERVIEW(3, 1)), `S3 E1: its synopsis (${JSON.stringify(c.text)})`);
    await noErrors(b);
  } finally { await b.close(); }
});
