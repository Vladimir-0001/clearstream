// Bugfinder #44 (docs/SUBTITLE-WARMUP.md "Bugfinder #44: the list of a file that is still downloading"): on a brand-new episode the
// player's one ask for the track list got 503 (Retry-After 1) and the whole viewing had no Subtitles menu. The real
// web app in headless Chrome (tests/sheet_browser.js) at phone size: the list answers 503 first, and the player asks
// again by itself after the Retry-After (never sooner than 2, 4, 6, 8 s: R1); a request with no answer at all is asked
// again too (R1); it stops when the player closes, after 4 re-asks, and on a 404.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d44_subtitle_list_retry_browser.cjs. Skipped without Chrome or Chromium.
'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome, reply, failed } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const MEDIA = { id: 42, title: 'Sandbox.Show.S01E02.mkv', rel_path: 'Shows/Sandbox.Show.S01E02.mkv', kind: 'video', size: 2e9, mime: 'video/mp4', mtime: 1 };
const INFO = { mode: 'direct', reason: 'Plays as it is', duration: 2600, video: { codec: 'h264' }, convertible: true, language: 'en',
  audio: [{ codec: 'aac', channels: 2, language: 'en' }],
  // The plan carries the file's streams, so the player asks for the list at once (the stub video never plays a frame).
  subtitle_streams: [], downloading: false };
const LIST = [{ id: 's0', label: 'English', language: 'en' }];
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// `answers(n)`: the n-th list ask's answer (0 first). Returns the browser and the asks' times (ms since the first).
async function player(answers) {
  const at = [];
  const b = await launch({ viewport: { width: 390, height: 844 }, mobile: true, answers: {
    '/api/media/42': MEDIA, '/api/media/42/playback-info': INFO,
    '/api/playback/42': { position: 0, duration: 0 },
    '/api/media/42/subtitles': () => { at.push(Date.now()); return answers(at.length - 1); } } });
  try {
    await b.open('#/watch/42');
    await b.waitFor(() => !!document.querySelector('dialog[open] .player-stage video'), { what: 'the player' });
    return { b, at };
  } catch (e) {
    await b.close(); // a browser left open keeps node --test waiting
    throw e;
  }
}
const busy = (after) => reply(503, { detail: 'Media changed' }, [{ name: 'Retry-After', value: String(after) }]);
const shown = () => { const s = document.querySelector('#player-dialog .player-action[aria-label^="Subtitles"]'); return !!s && !s.hidden; };

test('a 503 first, the list second: the Subtitles menu comes, after the Retry-After', { skip }, async () => {
  const { b, at } = await player((n) => (n === 0 ? busy(1) : LIST));
  try {
    await b.waitFor((f) => eval(f)(), { what: 'the Subtitles button', timeout: 8000 }, `${shown}`);
    assert.equal(at.length, 2, 'one re-ask');
    assert.ok(at[1] - at[0] >= 1950, `asked again ${at[1] - at[0]} ms later: the Retry-After, but at least 2 s`);
    await sleep(2500);
    assert.equal(at.length, 2, 'no more asks once the list is there');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('no answer, then list: a dropped request is asked again and the Subtitles menu comes', { skip }, async () => {
  // R1: api() makes a failed fetch ApiError(0) (no TypeError reaches the player), so a network drop at stream start
  // left the whole viewing without the menu.
  const { b, at } = await player((n) => (n === 0 ? failed() : LIST));
  try {
    await b.waitFor((f) => eval(f)(), { what: 'the Subtitles button', timeout: 8000 }, `${shown}`);
    assert.equal(at.length, 2, 'one re-ask after no answer');
    assert.ok(at[1] - at[0] >= 1950, `asked again ${at[1] - at[0]} ms later`);
    await sleep(2500);
    assert.equal(at.length, 2, 'no more asks once the list is there');
  } finally {
    await b.close();
  }
});

test('the player closed while it waits: it never asks again', { skip }, async () => {
  const { b, at } = await player(() => busy(2));
  try {
    for (let i = 0; i < 50 && at.length < 1; i++) await sleep(100);
    assert.equal(at.length, 1);
    // The player's own Close (history.back() would leave the page: #/watch/42 is the first entry).
    await b.evaluate(() => document.querySelector('#player-dialog .player-back').click());
    await b.waitFor(() => !document.querySelector('dialog[open] .player-stage'), { what: 'the player closed' });
    await sleep(3000);
    assert.equal(at.length, 1, 'no ask after the player closed');
  } finally {
    await b.close();
  }
});

test('bounded: a list that stays busy is asked 5 times in all, spread past a 15 s stall, then left', { skip, timeout: 60000 }, async () => {
  const { b, at } = await player(() => busy(1));
  try {
    for (let i = 0; i < 260 && at.length < 5; i++) await sleep(100); // waits of 2, 4, 6, 8 s: the last ask ~20 s in
    assert.equal(at.length, 5, 'the first ask and 4 re-asks');
    assert.ok(at[4] - at[0] >= 15000, `the last re-ask ${at[4] - at[0]} ms after the first, past a 15 s stall`);
    await sleep(9000);
    assert.equal(at.length, 5, 'then left');
    assert.equal(await b.evaluate((f) => eval(f)(), `${shown}`), false);
  } finally {
    await b.close();
  }
});

test('a 404 is an answer, never asked again', { skip }, async () => {
  const { b, at } = await player(() => reply(404, { detail: 'Not found' }));
  try {
    for (let i = 0; i < 50 && at.length < 1; i++) await sleep(100);
    await sleep(3000);
    assert.equal(at.length, 1);
  } finally {
    await b.close();
  }
});
