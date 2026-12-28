'use strict';
// The player's top row WITH the picture word (docs/CALM.md "The top row", docs/PICTURE.md): the Episodes and lock buttons
// stay top right, the word ("Flawless") stays whole on the episode line, and the episode name is what gives way.
// The word shares the episode line's row, so that row wants line + gap + word; when that is wider than the room beside
// "Episodes" in words, the button becomes the Episodes icon before the name is shortened. At 320 the line may read only
// "S1 E5 • Flawless". The word arrives after the heading is placed (loadedmetadata), so the row is placed again then.
// Real Chrome; the fake DOM of the node tests has no layout. Synthetic show.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/player_head_word_browser.cjs. Skipped without Chrome or Chromium.
// W1  390 and 320, a long name: both buttons top right, the word whole on the episode line and clear of Episodes, the name "…"
// W2  390, names from short to long: the name is never shortened while the button still says "Episodes" in words
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome, reply } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const MEDIA = { id: 42, title: 'Sandbox.Show.S01E05.mkv', rel_path: 'Shows/Sandbox Show/Sandbox.Show.S01E05.mkv', kind: 'video', size: 2e9, mime: 'video/x-matroska', mtime: 1 };
const INFO = { mode: 'remux', reason: 'Plays after a remux', duration: 2844, video: { codec: 'h264' }, convertible: true, audio: [{ codec: 'aac', channels: 2 }] };
const LONG = 'S1 · E5 · The Night Everything Went Very Quiet Again';
const NAMES = ['Pilot', 'The Harbour', 'The Quiet Harbour', 'The Keeper Stops Counting', 'The Keeper Stopped Counting Ships', LONG.slice(10)];

const head = () => {
  const box = (n) => { const r = n.getBoundingClientRect(); return { left: r.left, top: r.top, right: r.right, bottom: r.bottom }; };
  const episodes = [...document.querySelectorAll('.player-head button')].find((x) => x.getAttribute('aria-label') === 'Episodes');
  const sub = document.querySelector('#player-sub'), word = document.querySelector('#player-quality');
  // The word's tap area reaches past its letters (negative margin, padding); `ink` is the drawn word alone.
  const w = box(word), cs = getComputedStyle(word), pad = (k) => parseFloat(cs[`padding${k}`]);
  const ink = { left: w.left + pad('Left'), right: w.right - pad('Right'), top: w.top + pad('Top'), bottom: w.bottom - pad('Bottom') };
  return { heading: box(document.querySelector('.player-heading')), sub: box(sub), lock: box(document.querySelector('.player-lock')),
    episodes: box(episodes), words: episodes.textContent, icon: episodes.querySelector('use')?.getAttribute('href') ?? '', ink,
    subText: sub.textContent, wordText: word.textContent, cut: sub.scrollWidth > sub.clientWidth + 0.5,
    wordCut: word.scrollWidth > word.clientWidth + 0.5, width: innerWidth };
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
    // Then a 4K picture: the word reads Flawless (quality-rating.js), after the row was first placed.
    await b.evaluate(() => { const v = document.querySelector('#player-dialog video'); Object.defineProperty(v, 'videoWidth', { value: 3840, configurable: true });
      Object.defineProperty(v, 'videoHeight', { value: 2160, configurable: true }); v.dispatchEvent(new Event('loadedmetadata')); return true; });
    await b.waitFor(() => { const q = document.querySelector('#player-quality'); return q && !q.hidden && q.textContent; }, { what: 'the word', timeout: 15000 });
    await b.waitFor(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => r(true)))), { what: 'layout', timeout: 5000 });
    const got = await b.evaluate(head);
    assert.deepEqual(await b.errors(), []);
    return got;
  } finally {
    release();
    await b.close();
  }
}

const r = (x) => Math.round(x);
const topRow = (g) => {
  const at = JSON.stringify(g);
  for (const name of ['episodes', 'lock']) {
    assert.ok(g[name].top < g.sub.top, `${name} sits in the heading's row, not under it: ${at}`);
    assert.ok(g[name].right <= g.width && g[name].left > g.width / 2, `${name} at the right: ${at}`);
  }
  assert.ok(g.episodes.right <= g.lock.left, `Episodes before the lock: ${at}`);
  assert.ok(g.heading.right <= g.episodes.left, `the heading stops before the buttons: ${at}`);
  assert.equal(g.wordText, 'Flawless');
  assert.ok(!g.wordCut, `the word is whole: ${at}`);
  assert.ok(g.ink.top < g.sub.bottom && g.sub.top < g.ink.bottom && g.ink.left >= g.sub.right - 0.5,
    `the word follows the episode line on its row (episode ${r(g.sub.left)}-${r(g.sub.right)} x ${r(g.sub.top)}-${r(g.sub.bottom)}, word ${r(g.ink.left)}-${r(g.ink.right)} x ${r(g.ink.top)}-${r(g.ink.bottom)})`);
  assert.ok(g.ink.right <= g.episodes.left + 0.5, `the word stays clear of Episodes (word ends ${r(g.ink.right)}, Episodes starts ${r(g.episodes.left)})`);
};

test('W1. a long name with the word: buttons top right at 390 and 320, "S1 E5 • Flawless" whole, the name ends in "…"', { skip, timeout: 90000 }, async () => {
  for (const width of [390, 320]) {
    const g = await row(width, LONG);
    topRow(g);
    assert.ok(g.subText.startsWith('S1 E5'), g.subText);
    assert.ok(g.cut, `the long name gives up the room: ${JSON.stringify(g)}`);
    assert.equal(g.icon, '#i-episodes', 'the stacked-cards Episodes icon, never the TV');
  }
});

test('W2. 390, short to long names: the name is never shortened while Episodes is still in words', { skip, timeout: 180000 }, async () => {
  for (const name of NAMES) {
    const g = await row(390, `S1 · E5 · ${name}`);
    topRow(g);
    assert.ok(!(g.cut && g.words === 'Episodes'), `the button turns into the icon before the name gives way (${name.length} letters): ${JSON.stringify(g)}`);
  }
});
