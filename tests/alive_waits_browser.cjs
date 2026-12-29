'use strict';
// #335 part 2 (docs/UI.md "#335 part 2: every wait shows it is alive"): a press that waits on the server for more than
// a second shows something moving (or, under reduced motion, pulsing) until it lands, and nothing jumps when it does.
// The real web app in headless Chrome (tests/sheet_browser.js), every API answered here; the answers that matter are
// held, so the wait is as long as the test wants.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/alive_waits_browser.cjs. Skipped without Chrome or Chromium.
// A1  a one-tap account switch held by the server: a bar under the top bar moves (normal motion) or pulses (reduced
//     motion) from about 300 ms until the switch lands, then it is gone; a failed switch takes it away too. It never
//     runs past the top bar's column
// A2  an episode row's ▶ pressed while its lookup is held: on a laptop and on a phone it keeps its size and place to
//     the pixel, and its circle turns (slower under reduced motion) where the triangle was
// A3  search results: TV Shows answers at once, Movies is late past the page's hold (SEARCH_HOLD_MS). The show cards,
//     once drawn, stay where they are when Movies comes back empty (its skeletons go) or with films, on a laptop and a
//     phone (before: the Movies skeletons sat above them, so the cards moved by that group's height)
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome, reply } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const ME = { authenticated: true, setup_required: false, username: 'sbx-member', csrf_token: 'x', admin: false, avatar: '0:175',
  accounts: [{ username: 'sbx-anna', avatar: '5:270', asks: false }] };
const ANNA = { authenticated: true, setup_required: false, username: 'sbx-anna', csrf_token: 'anna-csrf', admin: false, avatar: '5:270',
  accounts: [{ username: 'sbx-member', avatar: '0:175', asks: false }] };
// The bar: the top bar's inner row's ::after, as drawn.
const bar = () => {
  const inner = document.querySelector('.appbar-inner'), s = getComputedStyle(inner, '::after');
  return { content: s.content, animation: s.animationName, width: parseFloat(s.width) || 0, height: parseFloat(s.height) || 0,
    column: inner.clientWidth, transform: s.transform };
};

for (const reduced of [false, true]) {
  test(`A1${reduced ? ' (reduced motion)' : ''}: a held account switch shows a ${reduced ? 'pulsing' : 'moving'} bar until it lands`, { skip, timeout: 30000 }, async () => {
    let release = null, fail = false;
    const answers = {
      '/api/auth/session': ME,
      '/api/auth/switch': () => new Promise((resolve) => { release = () => resolve(fail ? reply(409, { detail: 'Try again.' }) : ANNA); }),
    };
    const b = await launch({ answers });
    try {
      if (reduced) await b.send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-reduced-motion', value: 'reduce' }] });
      await b.open('#/home');
      await b.waitFor(() => !!document.querySelector('.avatar-btn .av'), { what: 'the picture' });
      assert.equal((await b.evaluate(bar)).content, 'none', 'no bar before a switch');
      await b.evaluate(() => document.querySelector('#menu-switch [aria-label="Switch to sbx-anna"]').click());
      await b.waitFor(() => true);
      await wait(reduced ? 700 : 1000); // the lift (320 ms, normal motion only), then past the bar's 300 ms delay
      const held = await b.evaluate(bar);
      assert.notEqual(held.content, 'none', 'something shows while the switch is held');
      assert.equal(held.animation, reduced ? 'still-pulse' : 'switch-slide');
      assert.ok(held.width > 20 && held.height >= 2, 'a visible bar: ' + JSON.stringify(held));
      // Its moving piece is drawn inside its own box, and the box is the column: nothing runs past the column's edge.
      assert.ok(held.width <= held.column + 1 && held.transform === 'none', 'the bar stays in its column: ' + JSON.stringify(held));
      assert.equal(await b.evaluate(() => document.querySelector('#menu-username')?.textContent), 'sbx-member', 'still held');
      release();
      await b.waitFor(() => document.querySelector('#menu-username')?.textContent === 'sbx-anna', { what: 'switched' });
      assert.equal((await b.evaluate(bar)).content, 'none', 'gone once the switch lands');
      // A switch that fails takes the bar away with its message.
      fail = true;
      await b.waitFor(() => !!document.querySelector('#menu-switch [aria-label="Switch to sbx-member"]'), { what: 'the other tile' });
      await b.evaluate(() => document.querySelector('#menu-switch [aria-label="Switch to sbx-member"]').click());
      await b.waitFor(() => document.body.classList.contains('is-switching-account'), { what: 'second switch held' });
      release();
      await b.waitFor(() => !document.body.classList.contains('is-switching-account'), { what: 'the bar gone after a failure' });
      assert.equal((await b.evaluate(bar)).content, 'none');
    } finally {
      await b.close();
    }
  });
}

const SHOW = { id: 'tt0000335', kind: 'series', title: 'Sandbox Show', year: '2020', description: '', poster: null, backdrop: null,
  rating: '', runtime: '', genres: [], cast: [], directors: [], country: '', popularity: 5, adult: false, trailer: null,
  disambiguator: null, episodes: [1, 2, 3].map((episode) => ({ season: 1, episode, title: `Part ${episode}`,
    released: '2020-01-20T00:00:00Z', overview: '', still: null })) };
const NOTHING = { local: [], downloads: [], downloads_error: null, network: null, indexing: false, checked_at: 0, version: 'v1' };
const FULL = { ...NOTHING, episodes: SHOW.episodes.map(({ season, episode }) => ({ season, episode, status: 'missing', owned: false })),
  summary: { total: 3, seasons: 1, available: 0, ready: 0, missing: 3, downloading: 0, upcoming: 0, unknown: 0, by_season: {} } };
// The second row's ▶, as drawn: its box and what turns inside it.
const row = () => {
  const btn = document.querySelector('#title-dialog[open] [data-ep="1:2"] [data-row="get"]') ??
    document.querySelectorAll('#title-dialog[open] [data-ep] [data-row="get"]')[1];
  const r = btn.getBoundingClientRect(), spin = btn.querySelector('.btn-spinner');
  return { x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height), busy: btn.getAttribute('aria-busy'),
    spin: spin ? { animation: getComputedStyle(spin).animationName, size: Math.round(spin.getBoundingClientRect().width) } : null };
};

for (const [where, viewport, mobile] of [['laptop', { width: 1280, height: 800 }, false], ['phone', { width: 390, height: 844 }, true]]) {
  for (const reduced of [false, true]) {
    test(`A2 (${where}${reduced ? ', reduced motion' : ''}): a pressed episode ▶ keeps its size and place while its circle turns`, { skip, timeout: 60000 }, async () => {
      const b = await launch({ viewport, mobile, timeout: 30000, answers: {
        [`/api/entertainment/title/series/${SHOW.id}`]: SHOW,
        [`/api/entertainment/availability/series/${SHOW.id}?library=true`]: { ...NOTHING, partial: true },
        [`/api/entertainment/availability/series/${SHOW.id}`]: FULL,
        [`/api/entertainment/releases/series/${SHOW.id}`]: () => new Promise(() => {}), // held: the lookup never ends here
      } });
      try {
        if (reduced) await b.send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-reduced-motion', value: 'reduce' }] });
        await b.open(`#/title/series/${SHOW.id}`);
        await b.waitFor(() => document.querySelectorAll('#title-dialog[open] [data-ep] [data-row="get"]').length === 3, { what: 'the rows' });
        await wait(800); // the sheet settled
        const before = await b.evaluate(row);
        assert.equal(before.busy, null);
        await b.evaluate(() => (document.querySelector('#title-dialog[open] [data-ep="1:2"] [data-row="get"]') ??
          document.querySelectorAll('#title-dialog[open] [data-ep] [data-row="get"]')[1]).click());
        await wait(1000);
        const held = await b.evaluate(row);
        assert.equal(held.busy, 'true', 'the press is under way');
        assert.deepEqual({ x: held.x, y: held.y, w: held.w, h: held.h }, { x: before.x, y: before.y, w: before.w, h: before.h },
          'the ▶ neither grows nor moves while busy');
        assert.equal(held.spin?.animation, 'player-spin', 'its circle turns: ' + JSON.stringify(held));
        assert.ok(held.spin.size >= 12, 'a circle you can see');
        await wait(3000); // past "Still working…"
        const later = await b.evaluate(row);
        assert.deepEqual({ x: later.x, y: later.y, w: later.w, h: later.h }, { x: before.x, y: before.y, w: before.w, h: before.h }, 'nor later');
      } finally {
        await b.close();
      }
    });
  }
}

const show = (id, title) => ({ id, kind: 'series', title, year: '2011', poster: null, description: '', genres: [] });
const film = (id, title) => ({ id, kind: 'movie', title, year: '2011', poster: null, description: '', genres: [] });
// After the cards' fade, ten frames still; the first show card's top.
async function still(b) {
  return b.evaluate(async () => {
    const at = () => document.querySelector('#search-results .search-group[aria-label="TV Shows"] .grid > button').getBoundingClientRect().top;
    for (let same = 0, last = at(); same < 10;) {
      await new Promise((r) => requestAnimationFrame(r));
      const now = at();
      same = now === last ? same + 1 : 0;
      last = now;
    }
    return Math.round(at());
  });
}
for (const [where, viewport, mobile] of [['laptop', { width: 1280, height: 800 }, false], ['phone', { width: 390, height: 844 }, true]]) {
  for (const films of [[], [film('tt0000901', 'Sandbox Harbor Film'), film('tt0000902', 'Sandbox Harbor Two')]]) {
    test(`A3 (${where}, Movies late with ${films.length ? 'films' : 'nothing'}): the show cards on screen do not move`, { skip, timeout: 60000 }, async () => {
      let release;
      const late = new Promise((r) => { release = r; });
      const b = await launch({ viewport, mobile, timeout: 30000, answers: {
        '/api/entertainment/catalog': async (req) => {
          if (new URLSearchParams(req.query).get('kind') === 'series') return { items: [show('tt0000801', 'Sandbox Harbor'), show('tt0000802', 'Sandbox Harbor Days')], corrected: null };
          await late;
          return { items: films, corrected: null };
        },
        '/api/library': { items: [], total: 0, page: 1, page_size: 24 },
        '/api/entertainment/episodes': { items: [] },
      } });
      try {
        await b.open('#/search?q=Sandbox%20Harbor');
        await b.waitFor(() => !!document.querySelector('#search-results .search-group[aria-label="TV Shows"] .grid > button'), { what: 'the show cards (after the hold)', timeout: 10000 });
        const before = await still(b);
        release();
        await b.waitFor((n) => {
          const movies = document.querySelector('#search-results .search-group[aria-label="Movies"]');
          return n ? !!movies.querySelector('.grid > button') : movies.hidden;
        }, { what: 'Movies answered' }, films.length);
        assert.equal(await still(b), before, 'the show cards stay where they were');
      } finally {
        await b.close();
      }
    });
  }
}
