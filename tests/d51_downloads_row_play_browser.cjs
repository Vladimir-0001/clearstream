'use strict';
// Day 51 (bugfinder #322; docs/DOWNLOADS.md "Day 51: Play in the row"): on the Downloads page a running download whose
// opening was already here had only Pause and Delete, while the show sheet's row for the same episode offered Play.
// The whole web app in headless Chrome at phone size (tests/sheet_browser.js), every answer canned, an 8 s clip as the
// stream; nothing leaves the machine.
// R1  A ready unfinished row offers Play (a tap of 44 px or more) and its press shows moving pictures from that copy;
//     the row still downloading without its opening offers none, and the ready row's status line keeps its width.
// R2  The row's name is a 44 px tap that opens its title's page.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d51_downloads_row_play_browser.cjs. Skipped without Chrome or ffmpeg.
// On the base (CS_STATIC_DIR=<base>/app/static) both fail: no Play on the ready row, and the name is plain text.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { execFileSync, spawnSync } = require('node:child_process');
const { launch, chrome, text } = require('./sheet_browser.js');

const skip = (!chrome() && 'no Chrome or Chromium') ||
  (spawnSync('ffmpeg', ['-version'], { stdio: 'ignore' }).status !== 0 && 'no ffmpeg');
const ID = 'tt0000511';
const FILM = { id: ID, kind: 'movie', title: 'Sandbox Film', year: '2024', description: 'A test film.', poster: null,
  backdrop: null, genres: [], cast: [], directors: [] };
const stream = '/api/media/511/stream';

let clip;
function media() {
  clip ??= execFileSync('ffmpeg', ['-v', 'error', '-nostdin', '-f', 'lavfi', '-i', 'testsrc2=s=160x90:r=12',
    '-t', '8', '-an', '-c:v', 'libvpx', '-threads', '1', '-deadline', 'realtime', '-f', 'webm', 'pipe:1']);
  return { id: 511, title: 'Sandbox Film', rel_path: 'Sandbox Film', kind: 'video', mime: 'video/webm', size: clip.length };
}

const torrent = (hash, name, extra = {}) => ({
  hash: hash.repeat(40), name, title: name, group: name, state: 'downloading', progress: 0.12, size: 1e9, dlspeed: 2e6,
  eta: 600, ratio: 0, num_seeds: 3, num_leechs: 1, paused: false, added_by: 'you', can_manage: true, media_id: null,
  files: 0, added_on: 0, page: null, ready_id: null, ...extra,
});

function fixture() {
  const m = media();
  return {
    '/api/torrents': { transfer: { dl_info_speed: 0, up_info_speed: 0 }, removed: [], torrents: [
      torrent('a', 'Sandbox Film (2024)', { ready_id: 511, page: { kind: 'movie', id: ID, title: FILM.title, year: '2024', poster: null } }),
      torrent('b', 'Other Film (2023)', { progress: 0.01 }),
    ] },
    [`/api/entertainment/title/movie/${ID}`]: FILM,
    [`/api/follows/${ID}`]: { following: false },
    '/api/media/511': m,
    '/api/media/511/display': { kind: 'movie', title_id: ID, title: FILM.title, subtitle: '2024' },
    '/api/media/511/playback-info': { mode: 'direct', duration: 8, video: { codec: 'vp8' }, audio: [], convertible: false },
    '/api/media/511/subtitles': [],
    '/api/playback/511': () => ({ position: 0, duration: 8, server_time: Date.now() / 1000 }),
    [stream]: () => text(clip, m.mime),
  };
}

const row = (c) => `#torrent-list .torrent[data-hash="${c.repeat(40)}"]`;
const box = (b, sel) => b.evaluate((s) => {
  const el = document.querySelector(s);
  if (!el || el.hidden || !el.getClientRects().length) return null;
  const r = el.getBoundingClientRect();
  return { w: Math.round(r.width), h: Math.round(r.height) };
}, sel);
async function page(b) {
  await b.open('#/downloads');
  await b.waitFor((s) => document.querySelector(s), { what: 'the two rows' }, row('b'));
}

test('R1. a ready unfinished row offers Play (≥44 px) and it plays; a row without its opening offers none', { skip, timeout: 120000 }, async (t) => {
  const b = await launch({ viewport: { width: 390, height: 844 }, mobile: true, answers: fixture(), timeout: 20000 });
  try {
    await page(b);
    const play = `${row('a')} [data-act=play]`;
    const size = await box(b, play);
    assert.ok(size, 'Play on the ready row (before: only Pause and Delete)');
    t.diagnostic(`Play: ${size.w}×${size.h} px`);
    assert.ok(size.w >= 44 && size.h >= 44, `a 44 px tap: ${size.w}×${size.h}`);
    assert.equal(await box(b, `${row('b')} [data-act=play]`), null, 'no Play before the opening is here');
    const meta = await box(b, `${row('a')} .torrent-meta`);
    assert.ok(meta.w >= 300, `the status line keeps the row's width, not a narrow column beside Play: ${meta.w} px`);
    const press = Date.now();
    await b.click(play);
    const f = await b.waitFor(() => {
      const video = document.querySelector('#player-dialog[open] video');
      if (!video || video.paused) return false;
      return new Promise((resolve) => {
        let first;
        const sample = (_, frame) => {
          first ??= frame;
          if (frame.mediaTime - first.mediaTime < 1) video.requestVideoFrameCallback(sample);
          else resolve({ first, last: frame, src: new URL(video.currentSrc).pathname });
        };
        video.requestVideoFrameCallback(sample);
      });
    }, { what: 'one second of advancing video frames', timeout: 20000 });
    t.diagnostic(`press → a second of pictures: ${Date.now() - press} ms`);
    assert.ok(f.last.presentedFrames > f.first.presentedFrames);
    assert.equal(f.src, stream);
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

test('R2. the row’s name is a 44 px tap that opens its title’s page', { skip, timeout: 120000 }, async (t) => {
  const b = await launch({ viewport: { width: 390, height: 844 }, mobile: true, answers: fixture(), timeout: 20000 });
  try {
    await page(b);
    const name = `${row('a')} [data-act=page]`;
    const size = await box(b, name);
    assert.ok(size, 'the name opens the page (before: plain text)');
    t.diagnostic(`name: ${size.w}×${size.h} px`);
    assert.ok(size.h >= 44, `a 44 px tap: ${size.w}×${size.h}`);
    assert.equal(await box(b, `${row('b')} [data-act=page]`), null, 'a row with no known title keeps its plain name');
    await b.click(name);
    await b.waitFor(() => /Sandbox Film/.test(document.querySelector('#title-dialog[open]')?.textContent ?? ''),
      { what: 'the film’s page' });
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});
