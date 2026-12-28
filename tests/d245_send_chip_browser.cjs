'use strict';
// #245 (docs/SCREENS-CLIENT.md "Send to your TV"), in real Chrome at a phone's size (tests/sheet_browser.js), the page
// drawn for real: the title sheet's one-tap chip for the person's own TV here.
// L1  Nothing moves: the chip is decided before the row is drawn and sits last in it, unseen until Play has a copy.
//     Its showing is visibility only: Play, My List and Trailer keep their places when it shows, at 390 and 320 px, and
//     Play keeps its place from the first draw to the library's answer. (The answer itself reflows the second line on the
//     base already: "Find another copy" joins it before My List. That is not the chip's and is left as it is here.)
// L2  A long TV name is cut with an ellipsis inside the chip; the row and the page never scroll sideways.
// L3  Away from home (the server says the TV isn't near): no chip at all, the row as it was.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d245_send_chip_browser.cjs. Skipped without Chrome or Chromium.
// CS_SEND_SHOTS=<dir> also saves the sheet at each width.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const SHOTS = process.env.CS_SEND_SHOTS || '';
const ID = 'tt7000245';
const TV_ID = 'a'.repeat(32);
const LONG = 'The very long living room television by the window';
const MEDIA = { id: 1, title: 'Fixture.Film.mkv', rel_path: 'Films/Fixture.Film.mkv', kind: 'video', size: 2e9, mime: 'video/x-matroska',
  mtime: 1, has_poster: false, browser_playable: true };
const TITLE = { id: ID, kind: 'movie', title: 'Fixture Film', year: '2020', description: 'A test pattern.', poster: null, backdrop: null,
  rating: '', runtime: '2 h', genres: [], cast: [], directors: [], country: '', popularity: 5, adult: false,
  trailer: 'https://www.youtube.com/watch?v=xxxxxxxxxxx', episodes: [], disambiguator: null };
const AVAIL = { local: [{ media: MEDIA, season: null, episodes: [], position: 754.5, duration: 7200, played_at: 1, added_by: null }],
  downloads: [], downloads_error: null, network: null, indexing: false, checked_at: 0, version: 'v1' };

// The NAS: one TV of this person's, near or away; the sheet's library answer held until the test lets it go.
function nas(near) {
  const gate = {};
  gate.until = new Promise((resolve) => { gate.go = resolve; });
  let lists = 0, listed;
  const first = new Promise((resolve) => { listed = resolve; });
  const answers = {
    '/api/screens': (req) => {
      const action = req.body?.action;
      if (action === 'list') {
        lists++;
        listed();
        return { self: 'b'.repeat(32), screens: [{ id: TV_ID, name: LONG, tv: true, near, media: null, position: 0, paused: true, play: null }] };
      }
      // listen: the server's own wait, then nothing for this screen
      if (action === 'listen') return new Promise((r) => setTimeout(() => r({}), 12000));
      return {};
    },
    [`/api/entertainment/title/movie/${ID}`]: TITLE,
    [`/api/entertainment/availability/movie/${ID}`]: () => gate.until.then(() => AVAIL),
    '/api/media/1': MEDIA,
  };
  return { answers, gate, first, lists: () => lists };
}

// Home first: screens.js starts about 9 s after the page and reads the list; then the sheet, by its hash (no reload).
async function sheet(width, near) {
  const n = nas(near);
  const b = await launch({ viewport: { width, height: 844 }, mobile: true, answers: n.answers, timeout: 60000,
    storage: { 'clearstream.rights.sbx-member': '1' } });
  await b.open('#/home');
  await b.waitFor(() => document.querySelector('link[href="/static/screens.css"]'), { what: 'screens.js', timeout: 20000 });
  await Promise.race([n.first, new Promise((r) => setTimeout(r, 10000))]);
  assert.ok(n.lists() >= 1, 'screens.js read the list');
  // The page has the list's answer in hand (its timing entry is written once the body is in), then two frames for it to land.
  await b.waitFor(() => performance.getEntriesByType('resource').some((e) => /\/api\/screens$/.test(e.name) && e.responseEnd > 0),
    { what: 'the list answered' });
  await frames(b);
  await b.evaluate((id) => { location.hash = `#/title/movie/${id}`; }, ID);
  await b.waitFor(() => document.querySelector('#title-dialog[open] .hero-actions'), { what: 'the sheet' });
  return { b, n };
}

// Two painted frames in the page: whatever the last answer set has been drawn.
const frames = (b) => b.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r(true)))));

// Every control in the row (Play's own button inside its slot), where it is now, once the sheet has stopped moving.
const row = async (b) => {
  await b.waitFor(() => !document.getAnimations().some((a) => a.playState === 'running' && a.effect?.target?.closest?.('#title-dialog')),
    { what: 'the sheet to settle' });
  return b.evaluate(() => [...document.querySelectorAll('#title-dialog .hero-actions > *')]
    .flatMap((el) => (getComputedStyle(el).display === 'contents' ? [...el.children] : [el])).map((el) => {
      const r = el.getBoundingClientRect();
      return { cls: el.className, label: (el.getAttribute('aria-label') || el.textContent || '').trim().replace(/\s+/g, ' ').slice(0, 40),
        x: Math.round(r.x * 2) / 2, y: Math.round(r.y * 2) / 2, w: Math.round(r.width * 2) / 2, h: Math.round(r.height * 2) / 2 };
    }));
};
const only = (cs) => cs.map(({ x, y, w, h }) => ({ x, y, w, h }));

async function shot(b, name) {
  if (!SHOTS) return;
  fs.mkdirSync(SHOTS, { recursive: true });
  const { data } = await b.send('Page.captureScreenshot', { format: 'png' });
  fs.writeFileSync(path.join(SHOTS, `${name}.png`), Buffer.from(data, 'base64'));
}

for (const width of [390, 320]) {
  test(`#245 L1+L2 at ${width} px: the chip shows last in the row, nothing moves, a long name is cut`, { skip, timeout: 90000 }, async () => {
    const { b, n } = await sheet(width, true);
    try {
      await b.waitFor(() => document.querySelector('#title-dialog .hero-actions .send-chip.is-off'), { what: 'the unseen chip' });
      const before = await row(b);
      assert.ok(before.at(-1).cls.includes('send-chip'), 'the chip is last in the row: ' + JSON.stringify(before.map((c) => c.cls)));
      assert.ok(before.some((c) => /Trailer/.test(c.label)), 'Trailer is in the row');
      n.gate.go();
      await b.waitFor(() => document.querySelector('#title-dialog .hero-actions .send-chip:not(.is-off)'), { what: 'the chip shown' });
      await frames(b);
      const after = await row(b);
      assert.deepEqual(only(after.slice(0, 1)), only(before.slice(0, 1)), 'Play keeps its place: ' + JSON.stringify([before[0], after[0]]));
      assert.ok(after.at(-1).cls.includes('send-chip'), 'still last');
      // The chip unseen and seen again: the same row, to the half pixel.
      await b.evaluate(() => document.querySelector('#title-dialog .send-chip').classList.add('is-off'));
      const hidden = await row(b);
      await b.evaluate(() => document.querySelector('#title-dialog .send-chip').classList.remove('is-off'));
      assert.deepEqual(only(hidden), only(after), 'showing the chip moves nothing');
      assert.deepEqual(only(await row(b)), only(after));
      const fit = await b.evaluate(() => {
        const chip = document.querySelector('#title-dialog .send-chip'), name = chip.querySelector('.send-name');
        const r = chip.getBoundingClientRect();
        return { right: r.right, vw: innerWidth, cut: name.scrollWidth > name.clientWidth, ellipsis: getComputedStyle(name).textOverflow,
          label: chip.getAttribute('aria-label'), scroll: document.scrollingElement.scrollWidth,
          dialogScroll: document.querySelector('#title-dialog').scrollWidth - document.querySelector('#title-dialog').clientWidth };
      });
      assert.ok(fit.right <= fit.vw + 0.5, `the chip ends inside the screen: ${fit.right} > ${fit.vw}`);
      assert.equal(fit.cut, true, 'the long name is cut');
      assert.equal(fit.ellipsis, 'ellipsis');
      assert.equal(fit.label, `Play on ${'The very long living room television by the window'}`, 'the full name stays in its label');
      assert.ok(fit.scroll <= fit.vw, 'the page never scrolls sideways');
      assert.ok(fit.dialogScroll <= 0, 'the sheet never scrolls sideways');
      await shot(b, `d245-near-${width}`);
      assert.deepEqual(await b.errors(), []);
    } finally { await b.close(); }
  });
}

test('#245 L3 at 390 px: away from home there is no chip', { skip, timeout: 90000 }, async () => {
  const { b, n } = await sheet(390, false);
  try {
    n.gate.go();
    await b.waitFor(() => document.querySelector('#title-dialog .hero-actions')?.textContent.includes('Trailer'), { what: 'the row' });
    // The library's answer drawn (Play says Resume): the row is final, the chip would be in it by now.
    await b.waitFor(() => document.querySelector('#title-dialog .hero-actions')?.textContent.includes('Resume'), { what: 'the answer drawn' });
    await frames(b);
    assert.equal(await b.evaluate(() => document.querySelectorAll('.send-chip').length), 0);
    await shot(b, 'd245-away-390');
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});
