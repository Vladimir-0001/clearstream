'use strict';
// The player's top row in real Chrome (docs/CALM.md "The top row"): the Episodes and lock buttons always stay top
// right, and the heading gives up the room, ending in "…". Before, a long episode name pushed both buttons into a
// second row under the heading. The fake DOM of the node tests has no layout, so this is the render test. Synthetic show.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/player_head_browser.cjs. Skipped without Chrome or Chromium.
// H1  390 and 320 wide, a long episode name: both buttons in the heading's row, right; the heading stops before them,
//     and the Episodes icon (stacked cards, never the TV) wears the lock's circle, size, colour and line weight (they read as one set)
// H2  a short name at 390: the same row, and the button still says "Episodes" in words
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome, reply } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const MEDIA = { id: 42, title: 'Sandbox.Show.S01E05.mkv', rel_path: 'Shows/Sandbox Show/Sandbox.Show.S01E05.mkv', kind: 'video', size: 2e9, mime: 'video/x-matroska', mtime: 1 };
const INFO = { mode: 'remux', reason: 'Plays after a remux', duration: 2844, video: { codec: 'h264' }, convertible: true, audio: [{ codec: 'aac', channels: 2 }] };
const LONG = 'S1 · E5 · The Night Everything Went Very Quiet Again';

const head = () => {
  const box = (n) => { const r = n.getBoundingClientRect(); return { left: r.left, top: r.top, right: r.right, bottom: r.bottom }; };
  const episodes = [...document.querySelectorAll('.player-head button')].find((x) => x.getAttribute('aria-label') === 'Episodes');
  const sub = document.querySelector('#player-sub');
  const look = (n) => { const c = getComputedStyle(n), i = getComputedStyle(n.querySelector('svg') ?? n);
    return [c.width, c.height, c.borderTopWidth, c.borderTopColor, c.borderRadius, c.backgroundColor, c.color, i.width, i.strokeWidth].join(' '); };
  return { heading: box(document.querySelector('.player-heading')), sub: box(sub), lock: box(document.querySelector('.player-lock')),
    episodes: box(episodes), words: episodes.textContent, icon: episodes.querySelector('use')?.getAttribute('href') ?? '', name: episodes.getAttribute('aria-label'),
    looks: [look(episodes), look(document.querySelector('.player-lock'))], cut: sub.scrollWidth > sub.clientWidth, width: innerWidth };
};

async function row(width, subtitle) {
  let release = () => {};
  const gate = new Promise((r) => { release = r; });
  const display = { title: 'Sandbox Show', subtitle, kind: 'series', season: 1, episode: 5, title_id: 7 };
  const b = await launch({ viewport: { width, height: 844 }, mobile: true, answers: {
    '/api/media/42': MEDIA, '/api/media/42/playback-info': INFO, '/api/media/42/display': display,
    '/api/playback/42': { position: 0, duration: 0 }, '/healthz': { ok: true },
    '/api/media/42/hls': () => gate.then(() => reply(503, { detail: 'busy' })) } });
  try {
    await b.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 }); // a phone: the lock shows
    await b.open('#/watch/42');
    await b.waitFor(() => document.querySelector('#player-sub')?.textContent.includes('E5')
      && [...document.querySelectorAll('.player-head button')].some((x) => x.getAttribute('aria-label') === 'Episodes' && !x.hidden),
    { what: 'the episode heading and Episodes', timeout: 15000 });
    await b.waitFor(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r(true)))), { what: 'layout', timeout: 5000 });
    const got = await b.evaluate(head);
    assert.deepEqual(await b.errors(), []);
    return got;
  } finally {
    release();
    await b.close();
  }
}

const topRow = (g) => {
  const at = JSON.stringify(g);
  for (const name of ['episodes', 'lock']) {
    assert.ok(g[name].top < g.sub.top, `${name} sits in the heading's row, not under it: ${at}`);
    assert.ok(g[name].right <= g.width && g[name].left > g.width / 2, `${name} at the right: ${at}`);
  }
  assert.ok(g.episodes.right <= g.lock.left, `Episodes before the lock: ${at}`);
  assert.ok(g.heading.right <= g.episodes.left, `the heading stops before the buttons: ${at}`);
};

test('H1. a long episode name: the Episodes icon and lock stay top right at 390 and 320; the name ends in "…"', { skip, timeout: 90000 }, async () => {
  for (const width of [390, 320]) {
    const g = await row(width, LONG);
    topRow(g);
    assert.ok(g.cut, `the long name gives up the room: ${JSON.stringify(g)}`);
    assert.equal(g.words, '', `the button is an icon: ${JSON.stringify(g)}`);
    assert.equal(g.icon, '#i-episodes', 'the stacked-cards Episodes icon, never the TV (that one means send to a TV)');
    assert.equal(g.name, 'Episodes', 'screen readers still hear Episodes');
    assert.equal(g.looks[0], g.looks[1], 'the Episodes icon looks like the lock');
  }
});

test('H2. a short episode name at 390: the same row, Episodes in words', { skip, timeout: 60000 }, async () => {
  const g = await row(390, 'S1 · E5 · Pilot');
  topRow(g);
  assert.equal(g.words, 'Episodes');
  assert.equal(g.cut, false);
});
