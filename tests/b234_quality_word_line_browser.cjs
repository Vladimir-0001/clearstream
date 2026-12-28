'use strict';
// Bug 234 (docs/PICTURE.md): on a real episode the player's second line reads "S1 E5 • Flawless" on ONE line at phone
// widths, and a long episode name shortens ("…") before the word does. Real Chrome, the real player opened the way
// Continue watching and links open it (/display names the episode), a 4K picture, measured boxes.
// Before: the heading wrapped, so an episode line wider than the row pushed the word down onto a line of its own.
// Also: a short episode name keeps the word right after it (no gap), and the word never runs into the Lock button.
// B234_STATIC=<another app/static> runs the same cases on another tree (the fail-before run on the base).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/b234_quality_word_line_browser.cjs
const { test, after } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const SRC = process.env.B234_STATIC || null;
let staticDir = null;
const tree = () => {
  if (!SRC) return undefined;
  if (!staticDir) { staticDir = fs.mkdtempSync(path.join(os.tmpdir(), 'cs-b234-')); fs.cpSync(SRC, staticDir, { recursive: true }); }
  return staticDir;
};
after(() => staticDir && fs.rmSync(staticDir, { recursive: true, force: true }));

const LONG = 'The Night The Keeper Stopped Counting Ships Along The Northern Shore';
const MEDIA = { id: 55, title: 'e.mp4', kind: 'video', mime: 'video/mp4', size: 1e9, mtime: 1e9, rel_path: 'e.mp4', has_poster: false, browser_playable: true };
const answers = (name) => ({
  '/api/media/55/playback-info': { audio: [{ index: 1, language: 'eng' }], language: 'en', subtitle_streams: [], downloading: false },
  '/api/media/55/subtitles': [],
  '/api/media/55/hls': () => new Promise(() => {}), // never answers: the test sets the picture size itself
  '/api/playback/55': { position: 0, duration: 0 },
  '/api/media/55': MEDIA,
  '/api/media/55/display': { title: 'Sandbox Show', subtitle: `S1 · E5 · ${name}`, kind: 'series', title_id: 'tt0000044', season: 1, episode: 5 },
});

// The episode line, the word and the Lock button, as drawn.
function measure() {
  const box = (n) => { const r = n.getBoundingClientRect(); return { left: r.left, right: r.right, top: r.top, bottom: r.bottom, width: r.width }; };
  const sub = document.querySelector('#player-sub'), word = document.querySelector('#player-quality'), lock = document.querySelector('#player-dialog .player-lock');
  // The word's tap area reaches 10px past its letters (margin -10px, padding 10px); `ink` is the drawn word alone.
  const w = box(word), cs = getComputedStyle(word), pad = (k) => parseFloat(cs[`padding${k}`]);
  const ink = { left: w.left + pad('Left'), right: w.right - pad('Right'), top: w.top + pad('Top'), bottom: w.bottom - pad('Bottom') };
  return { sub: box(sub), word: w, ink, lock: box(lock), subText: sub.textContent, wordText: word.textContent,
    subCut: sub.scrollWidth > sub.clientWidth + 0.5, wordCut: word.scrollWidth > word.clientWidth + 0.5, vw: innerWidth };
}

async function look(width, height, name) {
  const b = await launch({ answers: answers(name), viewport: { width, height }, mobile: true, staticDir: tree(), timeout: 30000 });
  try {
    await b.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 });
    await b.open('#/watch/55'); // the player as Continue watching opens it: /display names the episode
    await b.waitFor(() => document.querySelector('#player-dialog[open] #player-sub')?.textContent.startsWith('S1 E5'), { what: 'the episode line' });
    // A 4K picture: the word reads Flawless (quality-rating.js).
    await b.evaluate(() => { const v = document.querySelector('#player-dialog video'); Object.defineProperty(v, 'videoWidth', { value: 3840, configurable: true });
      Object.defineProperty(v, 'videoHeight', { value: 2160, configurable: true }); v.dispatchEvent(new Event('loadedmetadata')); return true; });
    await b.waitFor(() => { const q = document.querySelector('#player-quality'); return q && !q.hidden && q.textContent; }, { what: 'the word' });
    return await b.evaluate((f) => eval(`(${f})`)(), `${measure}`);
  } finally { await b.close(); }
}

const r = (x) => Math.round(x);
for (const [width, height] of [[390, 844], [320, 640]]) {
  test(`phone ${width}: a long episode name shortens, "S1 E5 • Flawless" stays on one line`, { skip }, async () => {
    const m = await look(width, height, LONG);
    assert.equal(m.wordText, 'Flawless');
    assert.ok(m.subText.startsWith('S1 E5'), m.subText);
    assert.ok(Math.abs(m.ink.bottom - m.sub.bottom) <= 4 && m.ink.top < m.sub.bottom && m.sub.top < m.ink.bottom,
      `the word sits on the episode line (episode ${r(m.sub.top)}-${r(m.sub.bottom)}, word ${r(m.ink.top)}-${r(m.ink.bottom)})`);
    assert.ok(m.ink.left >= m.sub.right - 0.5, `the word follows the episode line (episode ends ${r(m.sub.right)}, word starts ${r(m.ink.left)})`);
    assert.ok(!m.wordCut, 'the word is whole');
    assert.ok(m.subCut, 'the long episode name ends in "…"');
    const i = m.ink, apart = i.right <= m.lock.left + 0.5 || i.bottom <= m.lock.top + 0.5 || m.lock.bottom <= i.top + 0.5;
    assert.ok(apart && i.right <= m.vw, `the word stays clear of the Lock button and the screen edge (word ${r(i.left)}-${r(i.right)} x ${r(i.top)}-${r(i.bottom)}, Lock ${r(m.lock.left)} x ${r(m.lock.top)}-${r(m.lock.bottom)}, screen ${m.vw})`);
  });
  test(`phone ${width}: a short episode name keeps the word right after it`, { skip }, async () => {
    const m = await look(width, height, 'Pilot');
    assert.equal(m.wordText, 'Flawless');
    assert.equal(m.subText, 'S1 E5 · Pilot');
    assert.ok(!m.subCut && !m.wordCut, 'nothing shortened');
    assert.ok(Math.abs(m.ink.bottom - m.sub.bottom) <= 4, `one line (episode ${r(m.sub.top)}-${r(m.sub.bottom)}, word ${r(m.ink.top)}-${r(m.ink.bottom)})`);
    assert.ok(m.ink.left - m.sub.right <= 8, `no gap before the word (episode ends ${r(m.sub.right)}, word starts ${r(m.ink.left)})`);
  });
}
