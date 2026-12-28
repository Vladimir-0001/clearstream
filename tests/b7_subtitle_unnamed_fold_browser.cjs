// Batch 7 (the real-iPhone walk on production d66224383; docs/SUBTITLE-WARMUP.md "Batch 7: unnamed tracks"): a film whose
// file names none of its 45 text tracks (no language, no title) showed Off, English, then "Subtitles", "Subtitles 2" …
// "Subtitles 45". The real web app in headless Chrome (tests/sheet_browser.js) at phone size: those wait behind one
// "Unnamed (45)" line after the named languages, which opens in place; one alone is just shown; the track on is never
// folded away.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/b7_subtitle_unnamed_fold_browser.cjs. Skipped without Chrome or Chromium.
'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome, text } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const MEDIA = { id: 42, title: 'Sandbox.Film.mkv', rel_path: 'Films/Sandbox.Film.mkv', kind: 'video', size: 2e9, mime: 'video/mp4', mtime: 1 };
const INFO = { mode: 'direct', reason: 'Plays as it is', duration: 2600, video: { codec: 'h264' }, convertible: true, language: 'en',
  audio: [{ codec: 'aac', channels: 2, language: 'en' }], subtitle_streams: [], downloading: false };
const track = (id, language, label, more = {}) => ({ id, language, label, forced: false, default: false, ...more });
// What subtitles.menu() answers for such a file: the named tracks, then the unnamed ones, numbered by _distinct.
const unnamed = (n, from = 2) => Array.from({ length: n }, (_, i) =>
  track(`e${from + i}`, '', i ? `Subtitles ${i + 1}` : 'Subtitles', { unnamed: true }));
const LIST = [track('e0', 'en', 'English'), track('e1', 'fr', 'French'), ...unnamed(45)];

async function player(list, progress = { position: 0, duration: 0 }) {
  const b = await launch({ viewport: { width: 390, height: 844 }, mobile: true, answers: {
    '/api/media/42': MEDIA, '/api/media/42/playback-info': INFO, '/api/playback/42': progress,
    '/api/media/42/subtitles': list,
    '/api/media/42/subtitles/e8.vtt': text('WEBVTT\n\n00:00:00.000 --> 00:00:02.000\nA line\n', 'text/vtt') } });
  try {
    await b.open('#/watch/42');
    await b.waitFor(() => { const s = document.querySelector('#player-dialog .player-action[aria-label^="Subtitles"]'); return !!s && !s.hidden; },
      { what: 'the Subtitles button', timeout: 8000 });
    return b;
  } catch (e) {
    await b.close(); // a browser left open keeps node --test waiting
    throw e;
  }
}
// The menu's choice lines as shown (the rendered rows in order, timing and look lines left out).
const rows = () => [...document.querySelector('#player-dialog .player-menu[aria-label="Subtitles"]').children]
  .filter((n) => n.matches('button') && !n.matches('.player-sub-timing-btn, .player-sub-look-btn') && n.getClientRects().length)
  .map((n) => n.textContent.trim());
const openMenu = () => document.querySelector('#player-dialog .player-action[aria-label^="Subtitles"]').click();

test('45 unnamed tracks wait behind one line, after the named languages, and open in place', { skip }, async () => {
  const b = await player(LIST);
  try {
    await b.evaluate((f) => eval(f)(), `${openMenu}`);
    assert.deepEqual(await b.evaluate((f) => eval(f)(), `${rows}`), ['Off', 'English', 'French', 'Unnamed (45)']);
    await b.evaluate(() => [...document.querySelectorAll('#player-dialog .player-menu button')].find((n) => n.textContent === 'Unnamed (45)').click());
    const open = await b.evaluate((f) => eval(f)(), `${rows}`);
    assert.equal(open.length, 3 + 45, 'every unnamed track, the line gone');
    assert.deepEqual(open.slice(0, 5), ['Off', 'English', 'French', 'Subtitles', 'Subtitles 2']);
    assert.equal(await b.evaluate(() => !document.querySelector('#player-dialog .player-menu[aria-label="Subtitles"]').hidden), true,
      'the menu stays open');
    await b.evaluate(() => [...document.querySelectorAll('#player-dialog .player-menu button')].find((n) => n.textContent === 'Subtitles 7').click());
    await b.waitFor(() => document.querySelector('#player-dialog .player-action[aria-label^="Subtitles"]').getAttribute('aria-label')
      === 'Subtitles: Subtitles 7', { what: 'Subtitles 7 on', timeout: 8000 });
    await b.evaluate((f) => eval(f)(), `${openMenu}`);
    assert.ok((await b.evaluate((f) => eval(f)(), `${rows}`)).includes('Subtitles 7'), 'the picked one stays in sight');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('one unnamed track alone is just shown', { skip }, async () => {
  const b = await player([track('e0', 'en', 'English'), ...unnamed(1, 1)]);
  try {
    await b.evaluate((f) => eval(f)(), `${openMenu}`);
    assert.deepEqual(await b.evaluate((f) => eval(f)(), `${rows}`), ['Off', 'English', 'Subtitles']);
  } finally {
    await b.close();
  }
});

test('an unnamed track that is on (a hand-off) is never folded away', { skip }, async () => {
  const b = await player(LIST, { position: 0, duration: 0, tracks: { subtitle: { id: 'e30', language: '', forced: false } } });
  try {
    await b.waitFor(() => /Subtitles 29$/.test(document.querySelector('#player-dialog .player-action[aria-label^="Subtitles"]').getAttribute('aria-label')),
      { what: 'the handed-off track on', timeout: 8000 });
    await b.evaluate((f) => eval(f)(), `${openMenu}`);
    const shown = await b.evaluate((f) => eval(f)(), `${rows}`);
    assert.ok(shown.includes('Subtitles 29'), shown.join(' | '));
    assert.equal(await b.evaluate(() => document.querySelector('#player-dialog .player-menu [aria-checked="true"]')?.textContent), 'Subtitles 29');
  } finally {
    await b.close();
  }
});

