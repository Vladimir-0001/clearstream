'use strict';
// Day 15 tools (docs/SANDBOX.md "Day 15", 4): the harness's fake NAS, the day-14 tools team's list of gaps, and a page
// fetch the test can hold open (the day-14 web review-fix team's wish: "the harness fetch answers instantly").
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d15_tools.cjs
// F1  t.holdFetch(match): matching fetches wait until release (an answer of the test's, or the fetch underneath),
//     fail, or their signal's abort (an AbortError at once); the rest go on; `once`; `stop`
// N3  lowRefused: 'plan': only_low is answered before the start limit (not counted, nothing started or stopped); without
//     only_low the copy starts with the refusal's words
// N4  reused copies (PT-39): a repeat refused low from the same screen and keys gets the same copy (same start, no
//     stop, not counted) while it runs and reaches the start; another audio track, a far start or a stopped copy start
//     a new one
// N5  parked sessions: POST …/park parks a native-VOD session (no place held), its next request revives it when the
//     account has room, else a plain 404 and it stays parked; an event session is left as it is; DELETE stops it
// N6  player({ nas }) with the real openPlayer: the player's DELETE and park reach the NAS (an iPhone leaving paused
//     parks; coming back revives), and the player's own fetch can be held (d14_player's W1 uses it too)
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const harness = require('./player_harness.js');

const MEDIA = fs.readFileSync(path.join(__dirname, '..', 'app', 'routers', 'media.py'), 'utf8');
const LOW = { wantLow: true };

// ---------- F1: a held fetch

test('F1. t.holdFetch: matching fetches wait until release; the rest answer at once; release() without an answer asks the fetch underneath', async () => {
  const t = harness.player({ playlist: (url) => ({ ok: true, status: /stats/.test(url) ? 404 : 200 }) });
  const held = t.holdFetch(/index\.m3u8/);
  let got = null;
  t.ctx.fetch('/api/media/hls/s0/index.m3u8').then((r) => { got = r; });
  const other = await t.ctx.fetch('/api/media/hls/s0/stats');
  assert.equal(other.status, 404, 'not held: the fetch underneath answers');
  await t.flush();
  assert.equal(got, null, 'before: answered at once');
  assert.equal(held.waiting(), 1);
  assert.deepEqual(held.held.map((h) => h.url), ['/api/media/hls/s0/index.m3u8']);
  assert.equal(await held.release(), 1);
  assert.equal(got.status, 200, 'the fetch underneath answered it once let go');
  assert.equal(await got.text(), '#EXTM3U\n');
  let mine = null;
  t.ctx.fetch('/api/media/hls/s0/index.m3u8').then((r) => { mine = r; });
  await held.release({ status: 503, text: 'busy', headers: { 'Retry-After': '1' } });
  assert.equal(mine.status, 503);
  assert.equal(mine.ok, false);
  assert.equal(mine.headers.get('retry-after'), '1');
  assert.equal(await mine.text(), 'busy');
});

test('F1. a held fetch: fail() rejects it as a dropped connection; its signal\'s abort rejects it at once with an AbortError; once and stop', async () => {
  const t = harness.player();
  const held = t.holdFetch((url) => url.includes('/seg'));
  const dropped = t.ctx.fetch('/api/media/hls/s0/seg00001.m4s').then(() => 'answered', (e) => `${e.name}: ${e.message}`);
  await held.fail();
  assert.equal(await dropped, 'TypeError: Failed to fetch');
  const controller = new AbortController();
  const aborted = t.ctx.fetch('/api/media/hls/s0/seg00002.m4s', { signal: controller.signal }).then(() => 'answered', (e) => e.name);
  controller.abort();
  assert.equal(await aborted, 'AbortError');
  assert.equal(held.held.at(-1).aborted, true);
  assert.equal(held.waiting(), 0, 'an aborted fetch is no longer held');
  const already = new AbortController();
  already.abort();
  assert.equal(await t.ctx.fetch('/api/media/hls/s0/seg00003.m4s', { signal: already.signal }).catch((e) => e.name), 'AbortError');
  held.stop();
  assert.equal((await t.ctx.fetch('/api/media/hls/s0/seg00004.m4s')).status, 200, 'stopped: answered at once');
  const one = t.holdFetch(/seg/, { once: true });
  const first = t.ctx.fetch('/api/media/hls/s0/seg00005.m4s');
  assert.equal((await t.ctx.fetch('/api/media/hls/s0/seg00006.m4s')).status, 200, 'once: only the next one is held');
  assert.equal(one.waiting(), 1);
  await one.release({ status: 410 });
  assert.equal((await first).status, 410);
});

// ---------- N3: a low refused at the plan stage

test('N3. the route answers a plan-stage only_low refusal before the start limit (media.py: `if only_low and refused: return got` comes first)', () => {
  const refusal = MEDIA.indexOf('if only_low and refused:\n        return got');
  const limit = MEDIA.indexOf('hls_start_limiter(state).hit(');
  const reuse = MEDIA.indexOf('again = _refused_copy(copy_key');
  assert.ok(refusal > 0 && limit > 0 && reuse > 0, 'media.py _hls_start still has all three');
  assert.ok(refusal < reuse && reuse < limit, 'the refusal, then the reused copy, then the start limit');
  assert.match(MEDIA, /^REUSE_AHEAD_SECONDS = 30\.0/m);
  assert.equal(harness.REUSE_AHEAD_SECONDS, 30);
});

test('N3. lowRefused: "plan": only_low starts nothing, stops nothing and isn\'t counted; the start limit is still whole after it', () => {
  const nas = harness.fakeNas({ others: ['tv'], lowRefused: 'plan', startLimit: 2, now: () => 0 });
  nas.start('web', 's0');
  for (let i = 1; i <= 5; i++) {
    const got = nas.start('web', `s${i}`, { ...LOW, onlyLow: true });
    assert.deepEqual(got, { quality: 'auto', quality_reason: harness.NAS_WORDS.busy, quality_code: 'busy', nothing: true });
  }
  assert.equal(nas.sessions.has('s1'), false, 'nothing started');
  assert.equal(nas.status('s0').status, 200, 'nothing stopped (before: the account\'s share stopped s0 for a refusal)');
  assert.equal(nas.status('other-tv').status, 200);
  assert.equal(nas.limited.length, 0);
  assert.equal(nas.start('web', 's6').limited, undefined, 'before: 429 here, the refusals had used the limit');
  assert.equal(nas.start('web', 's7').limited?.status, 429, 'two starts, then the limit');
});

test('N3. lowRefused: "plan" without only_low: the copy starts (counted, the account\'s share applies) with the refusal\'s own words', () => {
  const nas = harness.fakeNas({ others: ['tv'], lowRefused: 'plan', lowCode: 'kept', lowWords: 'The last converter is kept.' });
  nas.start('web', 's0');
  const got = nas.start('web', 's1', { ...LOW, at: 600 });
  assert.deepEqual(got, { quality: 'auto', quality_reason: 'The last converter is kept.', quality_code: 'kept' });
  assert.deepEqual(nas.log, ['stopped s0 (own)'], 'a start like any other: its own session gave way');
  assert.equal(nas.status('s1').status, 200);
});

// ---------- N4: reused copies

test('N4. a repeat refused low from the same screen and keys gets its copy again: the same session and start, nothing stopped, not counted', () => {
  let now = 0;
  const nas = harness.fakeNas({ others: ['tv'], lowRefused: 'plan', startLimit: 2, now: () => now });
  nas.start('web', 's0', { ...LOW, at: 600 });
  assert.equal(nas.copies.get('web|0|false'), 's0');
  for (let i = 1; i <= 4; i++) {
    now += 100;
    const got = nas.start('web', `s${i}`, { ...LOW, at: 600 + 60 * i });
    assert.equal(got.reused, 's0', `ask ${i}: before, a new copy each time`);
    assert.equal(got.start, 600);
    assert.equal(got.quality_code, 'busy');
  }
  assert.deepEqual(nas.log, ['reused s0 for s1', 'reused s0 for s2', 'reused s0 for s3', 'reused s0 for s4']);
  assert.equal(nas.limited.length, 0, 'not counted: before, the third ask got 429');
  assert.equal(nas.status('other-tv').status, 200, 'the TV plays on');
});

test('N4. no reuse for another audio track, a start past the copy\'s reach, a stopped copy, another screen, or a last-step refusal\'s repeat', () => {
  const nas = harness.fakeNas({ others: [], cap: 9, lowRefused: 'plan', reach: 100, now: () => 0 });
  nas.start('web', 's0', { ...LOW, at: 600 });
  assert.equal(nas.start('web', 's1', { ...LOW, at: 600, audio: 1 }).reused, undefined, 'another track: its own copy');
  assert.equal(nas.start('web', 's2', { ...LOW, at: 729 }).reused, 's0', 'within 100 s listed + 30 s ahead');
  assert.equal(nas.start('web', 's3', { ...LOW, at: 730 }).reused, undefined, 'past it: a new copy');
  assert.equal(nas.start('web', 's4', { ...LOW, at: 599 }).reused, undefined, 'before the copy\'s start');
  assert.equal(nas.start('tv', 's5', { ...LOW, at: 610 }).reused, undefined, 'another screen');
  nas.end('s4', 'delete');
  assert.equal(nas.start('web', 's6', { ...LOW, at: 600 }).reused, undefined, 'the newest copy (s4) was deleted');
  const last = harness.fakeNas({ others: [], lowRefused: true });
  last.start('web', 's0', LOW);
  assert.equal(last.start('web', 's1', LOW).reused, undefined, 'the app reuses only on a plan-stage refusal');
});

// ---------- N5: parked sessions

test('N5. a parked native-VOD session holds no place; its next request revives it when the account has room', () => {
  const nas = harness.fakeNas({ others: ['tv'], timeline: 'vod' });
  nas.start('web', 's0');
  nas.end('s0', 'park');
  assert.deepEqual(nas.parked(), ['s0']);
  nas.start('phone', 'p0');
  assert.deepEqual(nas.log, ['parked s0'], 'before: the phone\'s start stopped the TV or s0; a parked session holds no place');
  assert.deepEqual(nas.status('s0'), { status: 404, headers: {} }, 'no room to come back: the plain 404 of an ended session');
  assert.deepEqual(nas.parked(), ['s0'], 'it stays parked');
  nas.end('p0', 'delete');
  assert.deepEqual(nas.status('s0'), { status: 200 }, 'room again: revived');
  assert.deepEqual(nas.log.slice(-3), ['not revived s0 (no room)', 'deleted p0', 'revived s0']);
  assert.deepEqual(nas.parked(), []);
});

test('N5. an event session\'s park is left as it is (hls_park); DELETE stops a session for good, parked or not', () => {
  const nas = harness.fakeNas({ others: [] });
  nas.start('web', 's0');
  nas.end('s0', 'park');
  assert.deepEqual(nas.parked(), [], 'event HLS can\'t be revived: not parked');
  assert.equal(nas.status('s0').status, 200);
  const vod = harness.fakeNas({ others: [], timeline: 'vod' });
  vod.start('web', 's0');
  vod.end('s0', 'park');
  vod.end('s0', 'delete');
  assert.deepEqual(vod.status('s0'), { status: 404, headers: {} });
  assert.deepEqual(vod.log, ['parked s0', 'deleted s0']);
});

// ---------- N6: the real openPlayer on the NAS

const fireDoc = async (t, name) => { for (const fn of t.docListeners.get(name) || []) fn({}); await t.flush(); };

test('N6. an iPhone leaving with the film paused parks its session on the NAS (its place free for the TV); coming back revives it', async () => {
  const feed = { name: 'clearstream-frag:1', stored: 0, position() {}, start() {}, destroy() {}, ranges: () => [] };
  const nas = harness.fakeNas({ others: ['tv'], timeline: 'vod', token: '?playback_token=T' });
  const t = harness.player({ apple: true, position: 600, nas, intervals: (fn) => fn.toString().includes('probeSession'),
    context: { greedyWanted: () => true, greedyFeed: () => feed } });
  t.ctx.window.ManagedMediaSource = class {};
  await t.open(); await t.answer(); await t.plays(600);
  const v = t.video();
  v.paused = true; v.emit('pause'); await t.flush();
  t.document.hidden = true; t.document.visibilityState = 'hidden'; await fireDoc(t, 'visibilitychange');
  assert.deepEqual(nas.parked(), ['s0'], 'before: the park went nowhere (the harness api answered null)');
  nas.start('tv2', 'x0');
  assert.ok(!nas.log.some((l) => l.startsWith('stopped')), `nobody stopped for the second TV: ${nas.log}`);
  nas.end('x0', 'delete');
  t.document.hidden = false; t.document.visibilityState = 'visible'; await fireDoc(t, 'visibilitychange');
  await t.advance(2000);
  assert.ok(nas.log.includes('revived s0'), `the player's next ask revived it: ${nas.log}`);
});

test('N6. the player\'s DELETE reaches the NAS: closing the page ends its session there (pagehide, not kept)', async () => {
  const nas = harness.fakeNas({ others: [] });
  const t = harness.player({ position: 600, info: { mode: 'transcode' }, nas });
  const win = new Map();
  t.ctx.window.addEventListener = (name, fn) => win.set(name, [...(win.get(name) || []), fn]);
  await t.open(); await t.answer(); await t.plays(603);
  for (const fn of win.get('pagehide') || []) fn({ persisted: false });
  await t.flush();
  assert.ok(nas.log.includes('deleted s0'), `before: the NAS never heard the DELETE: ${nas.log}`);
  assert.deepEqual(nas.status('s0'), { status: 404, headers: {} });
});
