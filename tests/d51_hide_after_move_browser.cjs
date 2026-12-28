'use strict';
// Day 51: Hide in a card's ⋯ menu is kept when the Home row moved just before the press. The day-48 aim (a press within
// MOVED_MS of a move counts for the card that was under the finger before it) took the menu's own item for a press on
// that old card: on a phone, Hide pressed right after the prompt's × opened a title (or "That row just changed"), no
// DELETE, no Undo tile. p0_continuity_dismiss caught it 13 times in 60 under load. Here the move is put in the app's own
// move record (state.moved) right before the press, dated a minute ahead so a slow PC can't age it out: the press always
// lands inside the window. Real Chrome, the whole web app, every API answer canned, a copy of app/static with one line
// appended (window.__d51 = the module's state and cardKey). D51_STATIC=<another app/static> runs it on another tree (fail-before).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d51_hide_after_move_browser.cjs
const { test, after } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const PHONE = { viewport: { width: 390, height: 844 }, mobile: true };

const SRC = process.env.D51_STATIC || path.join(__dirname, '..', 'app', 'static');
let staticDir = null;
const hooked = () => {
  if (staticDir) return staticDir;
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'cs-d51-'));
  fs.cpSync(SRC, dir, { recursive: true });
  fs.appendFileSync(path.join(dir, 'app.js'), '\n;window.__d51 = { state, cardKey };\n');
  return (staticDir = dir);
};
after(() => staticDir && fs.rmSync(staticDir, { recursive: true, force: true }));

const media = (id, name) => ({ id, title: name, kind: 'video', mime: 'video/mp4', size: 1e9, mtime: 1796680000, rel_path: `Synthetic/${name}`, has_poster: false, browser_playable: true });
const show = (id, name, tt, at) => ({ media_id: id, position: 900, duration: 3000, played_at: at, updated_at: at, media: media(id, `${name}.mp4`),
  display: { title: name, subtitle: 'S1 E1 · Pilot', kind: 'series', title_id: tt, season: 1, episode: 1, backdrop: null, poster: null } });
const HERO = { id: 'tt9000001', kind: 'movie', title: 'Film Alpha', year: '2024', description: '', poster: null, backdrop: null, genres: [], cast: [], directors: [], episodes: [], trailer: null };

// Two moves under the finger: a card that is gone since (the aim's toast path), and a card still on Home that is a
// button (Film Alpha in For you: the aim's click path, which opened that title before the fix).
for (const [name, was] of [['a card now gone', 'gone'], ['Film Alpha, still a button on Home', 'Film Alpha']]) {
  test(`phone: Hide pressed right after the row moved (${name} was under it) hides the card and offers Undo`, { skip }, async () => {
    let playback = [show(901, 'Show A', 'tt9000101', 1796680000), show(902, 'Show B', 'tt9000102', 1796670000)];
    const answers = {
      '/api/playback': () => playback,
      '/api/playback/next-up': [],
      '/api/playback/902': (req) => { if (req.method === 'DELETE') playback = playback.filter((p) => p.media_id !== 902); return {}; },
      '/api/entertainment/recommendations': { hero: HERO, for_you: [HERO], explore: [], personalized: true, stale: false },
    };
    const b = await launch({ ...PHONE, answers, staticDir: hooked(), timeout: 30000 });
    try {
      await b.open('#/home');
      const card = 'section.shelf[aria-label="Continue watching"] .card-wrap:has(.card[aria-label*="Show B"])';
      await b.waitFor((sel) => !!document.querySelector(`${sel} .card-more`), { what: 'Show B in Continue watching' }, card);
      await b.click(`${card} .card-more`);
      await b.waitFor(() => !!document.querySelector('.card-menu:not([hidden]) button'), { what: 'the ⋯ menu open' });
      // The row just moved: before it, another card covered the whole page.
      const key = await b.evaluate((was) => {
        const btn = was !== 'gone' && [...document.querySelectorAll('#view-home button.card')].find((c) => (c.ariaLabel || '').includes(was));
        const key = btn ? window.__d51.cardKey(btn) : was;
        window.__d51.state.moved = [{ at: performance.now() + 60000, cards: [{ key, row: null, sl: 0, x: 0, y: 0, w: 1e5, h: 1e6 }] }];
        return key;
      }, was);
      assert.ok(was === 'gone' || key !== was, 'Film Alpha is a button card on Home: ' + key);
      const before = b.requests.length;
      await b.click('.card-menu:not([hidden]) button');
      await b.waitFor(() => !!document.querySelector('section.shelf[aria-label="Continue watching"] .continue-hidden'), { what: 'the in-place Undo tile', timeout: 6000 });
      const deletes = b.requests.slice(before).filter((r) => r.method === 'DELETE');
      assert.deepEqual(deletes.map((r) => r.path), ['/api/playback/902'], 'Hide removed the card it belongs to');
      assert.equal(await b.evaluate(() => !!document.querySelector('#title-dialog[open]')), false, 'no title opened');
      assert.deepEqual(await b.errors(), []);
    } finally { await b.close(); }
  });
}
