'use strict';
// The calm status line in real Chrome (docs/CALM.md; it replaced day 32's Details control). The fake DOM of the node
// tests has no layout, so this is the render test: the whole app, real CSS, real touch.
// The start's session ask is held back (a library slow to answer, before the first frame): at 20 s it is late, the page
// asks /healthz, which answers, and the player says "Still getting it ready…" with its facts kept for Playback stats.
// The ask goes again; /healthz now answers with an error, and Playback stats' "Waiting" row follows.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d32_player_details_browser.cjs. Skipped without Chrome or Chromium.
// C1  a normal start: no sentence on screen (still in the live region), one word under the spinner, in Inter
// C2  late: the same quiet word in the same spot, "Still starting" (no pill); the sentence stays for a screen reader
// C3  two taps (Options, Playback stats) show the facts as "Waiting"; the next facts land there; no tap reaches the picture
// (one page for all three: the first words come at 20 s)
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome, reply } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const MEDIA = { id: 42, title: 'Sandbox.Film.mkv', rel_path: 'Films/Sandbox.Film.mkv', kind: 'video', size: 2e9, mime: 'video/x-matroska', mtime: 1 };
const INFO = { mode: 'remux', reason: 'Plays after a remux', duration: 5844, video: { codec: 'h264' }, convertible: true, audio: [{ codec: 'aac', channels: 2 }] };
// What the page counts: a tap that reached the picture (the video's click calls toggle, play or pause). Not play() and
// pause() themselves: the late ask goes again by itself, and that reload pauses the element (app.js load()).
const COUNT = `(() => {
  window.__sbxToggles = 0;
  window.addEventListener('click', (e) => { if (e.target instanceof HTMLVideoElement) window.__sbxToggles++; }, true);
})();`;

const state = () => {
  const note = document.querySelector('#player-note'), word = document.querySelector('.player-word'), spin = document.querySelector('.player-spinner');
  if (!note || !word) return null;
  const box = (e) => { const r = e.getBoundingClientRect(); return { top: r.top, bottom: r.bottom, w: r.width, h: r.height }; };
  const rows = [...document.querySelectorAll('.player-stats-list dt')].map((dt) => [dt.textContent, dt.nextElementSibling?.textContent ?? '']);
  return {
    text: note.textContent, quiet: note.classList.contains('is-quiet'), live: note.getAttribute('aria-live'), note: box(note),
    clip: getComputedStyle(note).clipPath, word: getComputedStyle(word).display === 'none' ? '' : word.textContent,
    wordBox: box(word), wordFont: getComputedStyle(word).fontFamily, spin: spin && box(spin),
    details: !!document.querySelector('.player-more'), facts: [...document.querySelectorAll('.player-facts')].some((f) => !f.hidden && f.getClientRects().length),
    waiting: rows.find(([k]) => k === 'Waiting')?.[1] ?? '', toggles: window.__sbxToggles };
};

test('C. the calm status line: a quiet start, a late start in one line, the facts two taps away', { skip, timeout: 120000 }, async () => {
  let release = () => {};
  const gate = new Promise((r) => { release = r; });
  let healthy = true;
  const b = await launch({ viewport: { width: 390, height: 844 }, mobile: true, answers: {
    '/api/media/42': MEDIA, '/api/media/42/playback-info': INFO, '/api/playback/42': { position: 0, duration: 0 },
    '/healthz': () => (healthy ? { ok: true } : reply(503, { detail: 'down' })),
    '/api/media/42/hls': () => gate.then(() => reply(503, { detail: 'busy' })) } });
  try {
    await b.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 });
    await b.send('Page.addScriptToEvaluateOnNewDocument', { source: COUNT });
    await b.open('#/watch/42');

    // C1: the start
    await b.waitFor(() => document.querySelector('.player-word')?.textContent, { what: 'the word under the spinner', timeout: 15000 });
    const start = await b.evaluate(state);
    assert.ok(start.quiet, `no sentence on screen: ${start.text}`);
    assert.ok(start.note.w <= 1 && start.note.h <= 1 && /inset\(50%\)/.test(start.clip), `visually hidden, not display:none: ${JSON.stringify(start.note)} ${start.clip}`);
    assert.ok(start.text.length > 5, 'the sentence is still in the page for a screen reader');
    assert.equal(start.live, 'polite');
    assert.equal(start.word, 'Starting');
    assert.match(start.wordFont, /^"?Inter/);
    assert.ok(start.spin && start.wordBox.top >= start.spin.bottom, `the word sits under the spinner: ${JSON.stringify([start.spin, start.wordBox])}`);

    // C2: late (20 s)
    await b.waitFor(() => /Still getting it ready/.test(document.querySelector('#player-note')?.textContent ?? ''), { what: 'the late sentence', timeout: 40000 });
    healthy = false; // the next time the ask is late the library answers with an error
    const late = await b.evaluate(state);
    assert.ok(late.quiet, `late: still quiet, no pill: ${late.text}`);
    assert.ok(late.note.w <= 1 && late.note.h <= 1, `the sentence is off screen: ${JSON.stringify(late.note)}`);
    assert.match(late.text, /Still getting it ready/, 'the sentence is still in the page for a screen reader');
    assert.equal(late.word, 'Still starting');
    assert.ok(Math.abs(late.wordBox.top - start.wordBox.top) < 1, `the same spot as "Starting": ${JSON.stringify([start.wordBox, late.wordBox])}`);
    assert.equal(late.details, false, 'no Details button');
    assert.equal(late.facts, false, 'no numbers on screen');

    // C3: two taps to the facts
    const tap = async (selector) => {
      const r = await b.evaluate((s) => { const x = document.querySelector(s).getBoundingClientRect(); return { w: x.width, h: x.height, x: x.x + x.width / 2, y: x.y + x.height / 2 }; }, selector);
      assert.ok(r.w >= 44 && r.h >= 44, `${selector}: the target is ${r.w} × ${r.h}`);
      await b.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x: r.x, y: r.y }] });
      await wait(50);
      await b.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
      await wait(400);
    };
    await b.evaluate(() => { [...document.querySelectorAll('.player-action')].find((x) => /Options/.test(x.textContent))?.setAttribute('data-sbx', 'options'); });
    await tap('[data-sbx="options"]');
    await b.evaluate(() => { [...document.querySelectorAll('.player-advanced .player-menu-item')].find((x) => /Playback stats/.test(x.textContent))?.setAttribute('data-sbx', 'stats'); });
    await tap('[data-sbx="stats"]');
    await b.waitFor(() => [...document.querySelectorAll('.player-stats-list dt')].some((dt) => dt.textContent === 'Waiting'), { what: 'the Waiting row', timeout: 10000 });
    const opened = await b.evaluate(state);
    assert.match(opened.waiting, /library|answer/i, opened.waiting);
    assert.equal(opened.toggles, late.toggles, 'the taps landed on the menu, not on the picture behind it');

    await b.waitFor((f) => { const dt = [...document.querySelectorAll('.player-stats-list dt')].find((x) => x.textContent === 'Waiting'); return dt && dt.nextElementSibling.textContent !== f; },
      { what: 'the next facts (the ask going late again)', timeout: 60000 }, opened.waiting);
    const after = await b.evaluate(state);
    assert.ok(after.quiet && after.word === 'Still starting', `still the quiet word: ${after.word} ${after.text}`);
    assert.notEqual(after.waiting, opened.waiting);
    assert.ok(!/pick up where you were/.test(after.text), `before the first frame: ${after.text}`);
    assert.deepEqual(await b.errors(), []);
  } finally {
    release();
    await b.close();
  }
});
