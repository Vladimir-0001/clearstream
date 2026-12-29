'use strict';
// #331 (docs/UI.md "#331: a sheet that holds still"): a person opens a show's sheet, scrolls down to an episode and
// reaches for its button; then the episode lookup and the Auto-get answer land. Before, the Auto-get row under the
// episodes went away (or emptied), the sheet got shorter, the browser pulled the scrolled sheet up, and the button
// slid ~90 px under the finger (the press hit the row above). Now no pressable thing in view moves more than a few px.
// The whole web app in headless Chrome (tests/sheet_browser.js), every answer canned and the two late ones held until
// the person has scrolled; nothing leaves the machine. Phone width and desktop width; Auto-get removed (its answer
// fails) and Auto-get hidden (off for this household).
// The person's own change is not held: at the end of a long season 1, picking the short season 2 shows season 2's rows
// (round 1 of #1224: the hold kept the old place, so the sheet showed only blank room).
// A press inside the sheet that the close cut short (Back before the finger came up, released outside) is not still
// held when the sheet opens again (round 2 of #1224: the reopened sheet jumped ~160 px when the lookup landed).
// A window that only gets shorter frees the room it kept (round 2 nit).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/sheet_still_browser.cjs. Skipped without Chrome.
// On f1288fd3b (CS_STATIC_DIR=<base>/app/static) every case fails: the buttons in view move ~90-120 px.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome, reply } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const ID = 'tt0000331';
const EPS = 8;
const ep = (n) => ({ season: 1, episode: n, title: `Episode ${n}`, released: '2024-01-01', overview: '' });
const SHOW = { id: ID, kind: 'series', title: 'Sandbox Show', year: '2024', description: 'A test show.', poster: null,
  backdrop: null, genres: [], cast: [], directors: [], episodes: Array.from({ length: EPS }, (_, i) => ep(i + 1)) };
const A = { title: 'Sandbox.Show.S01E01.1080p-A', provider: 'catalog_index', provider_name: 'Test indexer', torrent_url: 'tok-a',
  key: 'a'.repeat(40), tier_label: '1080p', member_label: '1080p', size_bytes: 1.36e9, quality: { resolution: 1080 },
  availability: { level: 'good', label: '14 sharing' }, compat: { level: 'browser' }, confidence: {}, play_rank: 0 };

// `smart`: what Auto-get's answer is once it lands (a reply, or a body). Both late answers wait for `land()`.
function fixture(smart, show = SHOW) {
  let land;
  const landed = new Promise((r) => { land = r; });
  const lookup = (n) => ({ title: { id: ID, kind: 'series', title: SHOW.title }, target: { season: 1, episode: n, label: `S01E0${n}` },
    choices: [{ recommended: true, label: '1080p', tier: '1080', release: A, alternates: [] }],
    packs: [], errors: [], excluded: {}, queries: [], complete: true, settled: true, sources: 1, confident: false, local: null });
  const answers = {
    [`/api/entertainment/title/series/${ID}`]: show,
    [`/api/follows/${ID}`]: { following: false },
    [`/api/entertainment/releases/series/${ID}`]: async (req) => { await landed; return lookup(Number(new URLSearchParams(req.query).get('episode'))); },
    [`/api/smart-get/${ID}`]: async () => { await landed; return smart; },
    [`/api/entertainment/availability/series/${ID}`]: (req) => {
      if (new URLSearchParams(req.query).has('library')) return { local: [], downloads: [], partial: true };
      return { partial: false, local: [], downloads: [], downloads_error: null, network: null, indexing: false, checked_at: 0,
        version: 'v0', episodes: show.episodes.map((e) => ({ ...e, status: 'missing', media_ids: [] })),
        summary: { seasons: new Set(show.episodes.map((e) => e.season)).size, ready: 0, specials_ready: 0, missing: show.episodes.length,
          downloading: 0, upcoming: 0, unknown: 0, total: show.episodes.length, complete: false } };
    },
  };
  return { answers, land: () => land() };
}

// Every pressable thing in the sheet's view, by where it is: an episode row's buttons by the row and their order, the
// others by their order in the sheet. Centres, in px from the view's top.
const inView = (b) => b.evaluate(() => {
  const dlg = document.querySelector('#title-dialog[open]'), view = dlg.getBoundingClientRect(), out = {}, n = {};
  for (const el of dlg.querySelectorAll('button, a[href], input, select, [role=button]')) {
    const r = el.getBoundingClientRect();
    if (!r.height || r.bottom <= view.top || r.top >= view.bottom || el.closest('.sheet-bar')) continue;
    const row = el.closest('[data-ep]')?.dataset.ep ?? 'sheet';
    n[row] = (n[row] ?? 0) + 1;
    out[`${row}#${n[row]}`] = Math.round(r.top + r.height / 2 - view.top);
  }
  return out;
});
const frames = (b, k = 3) => b.evaluate((k) => new Promise((done) => { const f = (i) => (i ? requestAnimationFrame(() => f(i - 1)) : done()); f(k); }), k);

for (const [size, viewport, mobile] of [['phone', { width: 390, height: 844 }, true], ['desktop', { width: 1280, height: 800 }, false]]) {
  for (const [how, smart] of [['Auto-get’s answer fails', reply(500, { detail: 'down' })], ['Auto-get is off here', { available: false }]]) {
    test(`a scrolled ${size} sheet holds still when the lookup lands (${how})`, { skip, timeout: 60000 }, async (t) => {
      const { answers, land } = fixture(smart);
      const b = await launch({ viewport, mobile, answers, timeout: 20000 });
      try {
        await b.open(`#/title/series/${ID}`);
        await b.waitFor((n) => document.querySelector(`#title-dialog[open] [data-ep="1:${n}"]`), { what: 'the episode rows' }, EPS);
        await frames(b);
        // The person scrolls to the end of the sheet (the last episodes, Auto-get's place under them) and stops.
        await b.evaluate(() => { const d = document.querySelector('#title-dialog'); d.scrollTop = d.scrollHeight; });
        await frames(b);
        const before = await inView(b), top = await b.evaluate(() => document.querySelector('#title-dialog').scrollTop);
        assert.ok(top > 0, 'the sheet scrolls');
        assert.ok(Object.keys(before).some((k) => k.startsWith('1:')), `an episode's button is in view: ${JSON.stringify(before)}`);
        land();
        await b.waitFor(() => !document.querySelector('#title-dialog .smart-row:not([hidden])'), { what: 'Auto-get’s row gone or hidden' });
        await b.waitFor(() => !document.querySelector('#title-dialog [data-ep] [aria-busy=true]'), { what: 'the lookup landed' });
        await frames(b, 6);
        const after = await inView(b);
        const moved = Object.keys(before).filter((k) => k in after).map((k) => [k, after[k] - before[k]]);
        t.diagnostic(`scrollTop ${top}; moved ${JSON.stringify(moved)}`);
        assert.ok(moved.length, `the buttons in view are still there: ${JSON.stringify({ before, after })}`);
        const far = moved.filter(([, d]) => Math.abs(d) > 4);
        assert.deepEqual(far, [], 'no pressable thing in view moves more than 4 px');
        assert.deepEqual(await b.errors(), []);
      } finally { await b.close(); }
    });
  }
}

// Two seasons: 20 episodes, then 5.
const TWO = { ...SHOW, episodes: [...Array.from({ length: 20 }, (_, i) => ({ ...ep(i + 1) })),
  ...Array.from({ length: 5 }, (_, i) => ({ ...ep(i + 1), season: 2 }))] };
for (const [size, viewport, mobile] of [['phone', { width: 390, height: 844 }, true], ['desktop', { width: 1280, height: 800 }, false]]) {
  test(`${size}: at the end of a long season, picking a short one shows its episodes (the person's own change is not held)`, { skip, timeout: 60000 }, async () => {
    const { answers, land } = fixture({ available: false }, TWO);
    land();
    const b = await launch({ viewport, mobile, answers, timeout: 20000 });
    try {
      await b.open(`#/title/series/${ID}`);
      await b.waitFor(() => document.querySelector('#title-dialog[open] [data-ep="1:20"]'), { what: 'season 1\'s rows' });
      await b.waitFor(() => !document.querySelector('#title-dialog [data-ep] [aria-busy=true]'), { what: 'the lookup landed' });
      await frames(b);
      await b.evaluate(() => { const d = document.querySelector('#title-dialog'); d.scrollTop = d.scrollHeight; });
      await frames(b);
      await b.evaluate(() => {
        const pick = document.querySelector('#title-dialog .episode-toolbar select');
        pick.value = '2';
        pick.dispatchEvent(new Event('change', { bubbles: true }));
      });
      await b.waitFor(() => document.querySelector('#title-dialog [data-ep="2:5"]'), { what: 'season 2\'s rows' });
      await frames(b, 6);
      const seen = await b.evaluate(() => {
        const dlg = document.querySelector('#title-dialog'), view = dlg.getBoundingClientRect();
        return [...dlg.querySelectorAll('[data-ep]')].filter((el) => {
          const r = el.getBoundingClientRect();
          return r.height && r.bottom > view.top && r.top < view.bottom;
        }).map((el) => el.dataset.ep);
      });
      assert.ok(seen.length, 'an episode row is in view after the pick');
      assert.deepEqual(await b.errors(), []);
    } finally { await b.close(); }
  });
}

test('desktop: a press the close cut short does not count as held when the sheet opens again', { skip, timeout: 60000 }, async (t) => {
  const { answers, land } = fixture(reply(500, { detail: 'down' }));
  const b = await launch({ viewport: { width: 1280, height: 800 }, answers, timeout: 20000 });
  try {
    await b.open('#/home');
    await b.evaluate((id) => { location.hash = `#/title/series/${id}`; }, ID);
    await b.waitFor(() => document.querySelector('#title-dialog[open] [data-ep="1:1"]'), { what: 'the sheet' });
    // A finger goes down inside the sheet, Back closes it, and the finger comes up outside it.
    await b.evaluate(() => document.querySelector('#title-dialog').dispatchEvent(new PointerEvent('pointerdown', { bubbles: true })));
    await b.evaluate(() => history.back());
    await b.waitFor(() => !document.querySelector('#title-dialog[open]'), { what: 'the sheet closed' });
    await b.evaluate(() => document.body.dispatchEvent(new PointerEvent('pointerup', { bubbles: true })));
    await b.evaluate((id) => { location.hash = `#/title/series/${id}`; }, ID);
    await b.waitFor((n) => document.querySelector(`#title-dialog[open] [data-ep="1:${n}"]`), { what: 'the sheet again' }, EPS);
    await b.evaluate(() => new Promise((r) => setTimeout(r, 1100))); // past the time a press of theirs still counts
    await b.evaluate(() => { const d = document.querySelector('#title-dialog'); d.scrollTop = d.scrollHeight; });
    await frames(b);
    const before = await inView(b), top = await b.evaluate(() => document.querySelector('#title-dialog').scrollTop);
    land();
    await b.waitFor(() => !document.querySelector('#title-dialog .smart-row:not([hidden])'), { what: 'Auto-get’s row gone' });
    await b.waitFor(() => !document.querySelector('#title-dialog [data-ep] [aria-busy=true]'), { what: 'the lookup landed' });
    await frames(b, 6);
    const after = await inView(b), now = await b.evaluate(() => document.querySelector('#title-dialog').scrollTop);
    t.diagnostic(`scrollTop ${top} -> ${now}`);
    const far = Object.keys(before).filter((k) => k in after && Math.abs(after[k] - before[k]) > 4);
    assert.ok(Object.keys(before).some((k) => k in after), 'the buttons in view are still there');
    assert.deepEqual(far, [], `no pressable thing in view moves more than 4 px: ${JSON.stringify({ before, after })}`);
  } finally { await b.close(); }
});

test('desktop: a window that only gets shorter frees the room the sheet kept', { skip, timeout: 60000 }, async () => {
  const { answers, land } = fixture(reply(500, { detail: 'down' }));
  const b = await launch({ viewport: { width: 1280, height: 800 }, answers, timeout: 20000 });
  try {
    await b.open(`#/title/series/${ID}`);
    await b.waitFor((n) => document.querySelector(`#title-dialog[open] [data-ep="1:${n}"]`), { what: 'the episode rows' }, EPS);
    await frames(b);
    await b.evaluate(() => { const d = document.querySelector('#title-dialog'); d.scrollTop = d.scrollHeight; });
    await frames(b);
    land();
    await b.waitFor(() => !document.querySelector('#title-dialog [data-ep] [aria-busy=true]'), { what: 'the lookup landed' });
    await frames(b, 6);
    const kept = await b.evaluate(() => document.querySelector('#title-dialog .sheet-hold')?.offsetHeight ?? 0);
    assert.ok(kept > 0, `the sheet kept room for the place (${kept} px)`);
    await b.send('Emulation.setDeviceMetricsOverride', { width: 1280, height: 620, deviceScaleFactor: 1, mobile: false });
    await b.waitFor(() => !(document.querySelector('#title-dialog .sheet-hold')?.offsetHeight), { what: 'the kept room freed' });
  } finally { await b.close(); }
});
