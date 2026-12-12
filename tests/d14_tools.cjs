'use strict';
// Day 14 tools (docs/SANDBOX.md "Day 14", 3): the harness's shared fake NAS (player_harness.js `fakeNas`, from the
// day-13 review-fix team's in tests/d13_review_web.cjs), with the NAS's own account rules.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d14_tools.cjs
// N1  the rules, against app/transcode.py and app/routers/media.py: the account's share (ACCOUNT_STREAMS) and its
//     own-session replacement, another screen's stop and its header; the start limit (20 event starts per sign-in per
//     10 s, 40 per account), its 429 with the route's own words and RateLimiter's Retry-After; VOD starts not counted;
//     only_low refused with nothing started, or with a fallback session when the start stopped this screen's own; the
//     probe's status, and a stopped session's 404
// N2  player({ nas }) with the real openPlayer: the asks and the page's fetch go to the NAS; at a start limit of 2, the
//     third quick start gets the NAS's 429, the player waits its Retry-After and the next ask plays
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const harness = require('./player_harness.js');

const APP = path.join(__dirname, '..', 'app');
const read = (name) => fs.readFileSync(path.join(APP, name), 'utf8');
const constant = (text, name) => Number(new RegExp(`^${name} = ([\\d.]+)`, 'm').exec(text)?.[1]);
const ask = (q = '') => ({ path: `/api/media/1/hls?start=600${q}` });

// ---------- N1: the rules

test('N1. the harness NAS\'s numbers are the app\'s own (ACCOUNT_STREAMS, the start limit, its window and the account factor)', () => {
  const media = read('routers/media.py'), transcode = read('transcode.py');
  assert.equal(harness.ACCOUNT_STREAMS, constant(transcode, 'ACCOUNT_STREAMS'));
  assert.equal(harness.HLS_STARTS_PER_WINDOW, constant(media, 'HLS_STARTS_PER_WINDOW'));
  assert.equal(harness.HLS_START_WINDOW, constant(media, 'HLS_START_WINDOW'));
  assert.equal(harness.HLS_ACCOUNT_FACTOR, constant(media, 'HLS_ACCOUNT_FACTOR'));
  // The 429s' words, as the route's f-strings put them together (a change of words there fails here).
  const screen = /f"(This screen started the film \{HLS_STARTS_PER_WINDOW\} times in a few seconds\. Try again )"\s*f"(in \{retry\} seconds\.)"/.exec(media);
  const account = /f"(This account's screens started films \{account_limit\} times in a few seconds\. Try again )"\s*f"(in \{retry\} seconds\.)"/.exec(media);
  assert.ok(screen && account, 'media.py hls_session still has both 429 f-strings');
  assert.equal(harness.NAS_WORDS.screen(20, 7), (screen[1] + screen[2]).replace('{HLS_STARTS_PER_WINDOW}', '20').replace('{retry}', '7'));
  assert.equal(harness.NAS_WORDS.account(40, 3), (account[1] + account[2]).replace('{account_limit}', '40').replace('{retry}', '3'));
});

test('N1. at the account\'s share a start stops this screen\'s own oldest session (404, no header); with none of its own, another screen\'s (404 + X-Clearstream-Stopped)', () => {
  const nas = harness.fakeNas({ others: ['tv'] });
  assert.deepEqual(nas.start('web', 's0'), { quality: 'auto' });
  assert.deepEqual(nas.log, [], 'two of two: room yet');
  nas.start('web', 's1');
  assert.deepEqual(nas.log, ['stopped s0 (own)']);
  assert.deepEqual(nas.status('s0'), { status: 404, headers: {} });
  assert.deepEqual(nas.status('s1'), { status: 200 });
  assert.deepEqual(nas.status('other-tv'), { status: 200 }, 'the TV plays on');
  const other = harness.fakeNas({ others: ['tv', 'phone'] });
  other.start('web', 's0');
  assert.deepEqual(other.log, ['stopped other-tv (account)'], 'the oldest of the others');
  assert.deepEqual(other.status('other-tv'), { status: 404, headers: { 'x-clearstream-stopped': 'account' } });
  assert.deepEqual(other.status('nope'), { status: 404 });
  assert.equal(other.start('web', 's0'), other.sessions.get('s0').answer, 'the same ask again: the same answer');
});

test('N1. the start limit: 20 starts per screen in 10 s, then 429 with RateLimiter\'s Retry-After; a refused ask isn\'t counted; the window moves on', () => {
  let now = 1_000_000;
  const nas = harness.fakeNas({ others: [], now: () => now });
  for (let i = 0; i < 20; i++) { assert.equal(nas.start('web', `s${i}`).limited, undefined, `start ${i + 1}`); now += 100; }
  // 2000 ms after the first start: the oldest leaves the window at +10 s, so 8 s more, plus one (int(...) + 1).
  const got = nas.start('web', 's20').limited;
  assert.deepEqual(got, { status: 429, retryAfter: 9, detail: harness.NAS_WORDS.screen(20, 9) });
  assert.equal(nas.sessions.has('s20'), false, 'nothing started');
  now += 7900; // 9.9 s after the first: still full
  assert.equal(nas.start('web', 's21').limited.retryAfter, 1);
  now += 100; // 10 s after the first: it left the window
  assert.equal(nas.start('web', 's22').limited, undefined);
  assert.equal(nas.limited.length, 2, 'the two 429s are kept for the test (nas.limited)');
});

test('N1. the account starts at most 40 per 10 s over all its screens; a screen\'s own 429 comes first and the account\'s keeps the screen\'s count', () => {
  const nas = harness.fakeNas({ others: [], cap: 99, now: () => 5000 });
  for (let i = 0; i < 20; i++) nas.start('a', `a${i}`);
  for (let i = 0; i < 20; i++) nas.start('b', `b${i}`);
  assert.equal(nas.start('a', 'a20').limited.detail, harness.NAS_WORDS.screen(20, 11), 'a: its own limit first (int(10 s) + 1, as RateLimiter)');
  const refused = nas.start('c', 'c0').limited;
  assert.deepEqual(refused, { status: 429, retryAfter: 11, detail: harness.NAS_WORDS.account(40, 11) });
  for (let i = 1; i < 20; i++) nas.start('c', `c${i}`);
  assert.equal(nas.start('c', 'c20').limited.detail, harness.NAS_WORDS.screen(20, 11),
    'c\'s refused asks stayed in its own count (as hls_session: the sign-in\'s hit is kept)');
});

test('N1. native VOD starts aren\'t counted (no event session): 30 quick starts all play', () => {
  const nas = harness.fakeNas({ others: [], cap: 99, timeline: 'vod', now: () => 0 });
  for (let i = 0; i < 30; i++) assert.equal(nas.start('web', `s${i}`).limited, undefined);
  assert.equal(nas.start('web', 'e0', { vod: false }).limited, undefined, 'an event start beside them still has its 20');
});

test('N1. only_low refused at the last step: nothing started while this screen\'s session runs; a fallback session when the start stopped it', () => {
  const quiet = harness.fakeNas({ others: [], lowRefused: true });
  quiet.start('web', 's0');
  const nothing = quiet.start('web', 's1', { wantLow: true, onlyLow: true });
  assert.equal(nothing.nothing, true);
  assert.equal(nothing.quality_code, 'busy');
  assert.equal(quiet.sessions.has('s1'), false);
  const full = harness.fakeNas({ others: ['tv'], lowRefused: true });
  full.start('web', 's0');
  const fallback = full.start('web', 's1', { wantLow: true, onlyLow: true });
  assert.deepEqual(full.log, ['stopped s0 (own)']);
  assert.deepEqual(fallback, { quality: 'auto', quality_reason: harness.NAS_WORDS.busy, quality_code: 'busy' });
  assert.equal(full.sessions.has('s1'), true, 'the copy runs: the player\'s own session is gone');
  const older = harness.fakeNas({ others: [], lowRefused: true });
  older.start('web', 's0');
  assert.equal(older.start('web', 's1', { wantLow: true }).nothing, undefined, 'without only_low: the copy, as an older client gets it');
});

test('N1. the page\'s fetch through the NAS: playlists, the probe\'s own status (206, 503, 404) and a stopped session\'s 404', async () => {
  const answers = [503, 206];
  const t = harness.player({ apple: true, info: { mode: 'transcode' },
    nas: harness.fakeNas({ others: ['tv'], timeline: 'vod', token: '?playback_token=T', probe: () => answers.shift() ?? 404 }) });
  const f = (url, headers) => t.ctx.fetch(url, { headers });
  t.nas.start('web', 's0', {});
  const list = await f('/api/media/hls/s0/index.m3u8?playback_token=T');
  assert.equal(list.status, 200);
  assert.match(await list.text(), /#EXT-X-PLAYLIST-TYPE:VOD[\s\S]*seg00000\.m4s\?playback_token=T[\s\S]*#EXT-X-ENDLIST/);
  for (const want of [503, 206, 404]) {
    const r = await f('/api/media/hls/s0/seg00010.m4s?playback_token=T', { Range: 'bytes=0-0' });
    assert.equal(r.status, want);
    assert.equal(r.ok, want === 206);
  }
  t.nas.start('web', 's1', {}); // the share is full (the TV and s0): s0 gives way
  const gone = await f('/api/media/hls/s0/seg00010.m4s?playback_token=T', { Range: 'bytes=0-0' });
  assert.equal(gone.status, 404, 'a stopped session\'s probe is its 404, whatever probe() says');
  assert.equal((await f('/api/media/hls/s0/index.m3u8?playback_token=T')).status, 404);
  assert.deepEqual(t.calls.map((c) => c.range), [null, 'bytes=0-0', 'bytes=0-0', 'bytes=0-0', 'bytes=0-0', null]);
});

// ---------- N2: player({ nas }) with the real openPlayer

const key = (t, k) => t.dialog().emit('keydown', { key: k, target: t.dialog() });
const SLOW = 'Your library asked this screen to slow down. Going on in a moment…';

test('N2. player({ nas }): the open is the NAS\'s session (event HLS at the saved point), its playlist the NAS\'s', async () => {
  const t = harness.player({ position: 600, info: { mode: 'transcode' }, nas: harness.fakeNas({ others: ['tv'] }) });
  await t.open(); await t.answer();
  assert.equal(t.requests.length, 1);
  assert.match(t.client().source, /\/api\/media\/hls\/s0\/index\.m3u8$/);
  assert.deepEqual([...t.nas.sessions.keys()], ['other-tv', 's0']);
  assert.equal(t.nas.now(), t.now(), 'the NAS keeps the harness\'s virtual clock');
  assert.ok(Array.isArray(t.calls));
});

test('N2. at a start limit of 2, the third quick start gets the NAS\'s 429: the player says so, waits its Retry-After, then plays', async () => {
  const t = harness.player({ position: 600, info: { mode: 'transcode' }, nas: harness.fakeNas({ others: [], startLimit: 2 }) });
  await t.open(); await t.answer(); await t.plays(0);
  key(t, 'ArrowRight'); await t.flush();
  await t.advance(2000);
  assert.equal(t.requests.length, 2, 'the seek: the second start');
  assert.equal(t.nas.limited.length, 0);
  await t.plays(0);
  key(t, 'ArrowRight'); await t.flush();
  await t.advance(1000);
  assert.equal(t.requests.length, 3);
  assert.equal(t.nas.limited.length, 1, 'the NAS refused the third');
  const wait = t.nas.limited[0].retryAfter;
  assert.ok(wait >= 1 && wait <= 10, `Retry-After ${wait}`);
  assert.equal(t.note(), SLOW);
  await t.advance(wait * 1000 + 500);
  assert.equal(t.requests.length, 4, 'asked again once the wait was over');
  assert.equal(t.nas.limited.length, 1, 'and the window had room by then');
  assert.equal(t.alert(), undefined, 'no card');
  assert.match(t.client().source, /\/s3\//, 'the fourth ask\'s session plays');
});
