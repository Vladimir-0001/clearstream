'use strict';
// Day 38 P0 (docs/PLAY-NOW.md "Day 38: never a dead end"): auto-play went to the next episode of a TV show, its card
// sat at 0%, and Play's wait said "This download is paused", with no reason and no button. The server now starts a
// resting download again itself (docs/SELF-HEALING.md "Day 38: resting downloads"), and the wait says so in calm words;
// only a download the disk guard holds says why it can't move ("not something you did").
// The real web app in headless Chrome (tests/sheet_browser.js), every API answered here.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d38_resting_wait.cjs
// Fail-before: CS_STATIC_DIR=<the base tree's app/static> node --test tests/d38_resting_wait.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const ID = 'tt0369339';
const HASH = 'a'.repeat(40);
const TITLE = { id: ID, kind: 'movie', title: 'Collateral', year: '2004', description: 'A cab driver.', poster: null,
  backdrop: null, rating: '', runtime: '120 min', genres: [], cast: [], directors: [], country: '', popularity: 5,
  adult: false, trailer: null, episodes: [], disambiguator: null };
// The server's row for a download stopped part-way (a restart, a pause), as app/watch.py availability sends it.
const row = (wait) => ({ hash: HASH, name: 'Collateral.2004.1080p.mkv', title: 'Collateral', phase: 'paused', label: 'Paused',
  progress: 0.3, dlspeed: 0, size: 2e9, season: null, seasons: [], episodes: [], stream: null, added_by: null,
  wait: { stage: 'paused', connected: true, peers: 0, age: 40, ...wait } });
const avail = (wait) => ({ local: [], downloads: [row(wait)], downloads_error: null, network: null, indexing: false,
  checked_at: 0, version: 'v1' });
const PRIMARY = '#title-dialog[open] .hero-actions .btn-primary';

async function waitScreen(wait) {
  const b = await launch({
    answers: {
      [`/api/entertainment/title/movie/${ID}`]: TITLE,
      [`/api/entertainment/availability/movie/${ID}`]: () => avail(wait),
      [`/api/torrents/${HASH}/resume`]: { ok: true },
    },
    storage: { 'clearstream.rights.sbx-member': '1' },
  });
  try {
    await b.open(`#/title/movie/${ID}`);
    await b.waitFor((sel) => document.querySelector(sel) && !document.querySelector(sel).classList.contains('is-pending'),
      { what: 'the Play button' }, PRIMARY);
    await b.click(PRIMARY);
    const caption = await b.waitFor(() => {
      const text = document.querySelector('#player-dialog[open] .prep-caption')?.textContent ?? '';
      return text && !/^Checking the download/.test(text) && text;
    }, { what: 'the wait’s words' });
    const detail = await b.evaluate(() => document.querySelector('#player-dialog[open] .prep-detail')?.textContent ?? '');
    return { caption, detail, errors: await b.errors(), resumed: b.requests.some((r) => r.path === `/api/torrents/${HASH}/resume`) };
  } finally {
    await b.close();
  }
}

test('Play on a resting download says it is starting it again, calmly, never a dead "paused" screen', { skip }, async () => {
  const seen = await waitScreen({});
  assert.equal(seen.caption, 'This download was resting. Starting it again…', 'before: "Resuming the download…", then "This download is paused" with no way on');
  assert.doesNotMatch(seen.caption + seen.detail, /paused|resume it/i);
  assert.ok(seen.resumed, 'Play starts it');
  assert.deepEqual(seen.errors, [], 'no page errors');
});

test('Play on a download the disk guard holds says why, and that it is not the viewer’s doing', { skip }, async () => {
  const seen = await waitScreen({ held: 'disk' });
  assert.equal(seen.caption, 'The library’s disk is full');
  assert.match(seen.detail, /not something you did/);
  assert.deepEqual(seen.errors, [], 'no page errors');
});
