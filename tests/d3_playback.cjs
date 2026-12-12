// Day 3, playback (docs/PLAY-NOW.md "Day 3: start limits"): the web player's start ends, on the real openPlayer.
// Run: node --test tests/d3_playback.cjs (LANG=en_US.UTF-8 TZ=UTC, as CI).
// 1  hls.js's fatal network errors before the first frame: a library file is tried START_TRIES times in all, then
//    ends on "Couldn’t start playing" with Try again (it reconnected for ever); a file still downloading keeps trying
//    and says it is stuck, and why; after the first frame a network error still just reconnects.
// 2  a library file's playlist still "starting" (503) through START_TRIES 90 s deadlines ends on the card, saying how
//    long the NAS tried (it started over every 90 s for ever); a downloading file keeps trying.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

// The shared player harness (tests/player_harness.js; day 4, converted from this file's own copy of
// tests/d2_playweb.cjs's harness): the d2 `step`, sessions answered from 0 and the day-2 saved point (none).
function player({ downloading = null, playlist = () => ({ ok: true, status: 200 }) }) {
  return harness.player({
    info: { downloading }, playlist, item: { id: 1, title: 'Sandbox HEVC Film', kind: 'video', mtime: 1 },
    saved: { position: 0, duration: 0, updated_at: 0, server_time: 1_700_000_000 },
    session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: 'event' }),
  });
}

// A start whose playlist loads, then hls.js gives up on the stream before the first frame, each time.
async function failingStarts(t, data, starts = 6) {
  await t.open();
  for (let i = 0; i < starts * 4 && !t.alert(); i++) {
    await t.step();
    const client = t.client();
    if (client && !client.destroyed && !client.raised) {
      client.raised = true;
      client.raise({ fatal: true, type: 'networkError', ...data });
      await t.step();
    }
  }
}

test('1. hls.js network errors before the first frame of a library file end on the card with Try again (was: for ever)', async () => {
  const t = player({});
  await failingStarts(t, { details: 'fragLoadError', response: { code: 0, text: '' } });
  assert.ok(t.alert(), `no error card after ${t.requests.length} starts; the note said “${t.note()}”`);
  assert.deepEqual(t.card(), { title: 'Couldn’t start playing',
    text: 'This device couldn’t load the stream from your library. Check your connection (a VPN or a content filter can block it), then try again.',
    buttons: ['Try again', 'Close'] });
  assert.equal(t.requests.length, 3, 'three starts in all');
  assert.ok(!t.requests.some((r) => /force=true/.test(r.path)), 'converting can’t fix a stream that doesn’t load');
  assert.ok(t.clients.every((c) => c.destroyed), 'nothing left loading behind the card');
});

test('1. the card says what the NAS answered, or that it was too slow, as hls.js reported it', async () => {
  const gone = player({});
  await failingStarts(gone, { details: 'fragLoadError', response: { code: 404, text: 'Not Found' } });
  assert.equal(gone.card()?.text, 'Your library answered with an error (404) when this device asked for the film. Try again, or come back to it later.');
  const slow = player({});
  await failingStarts(slow, { details: 'fragLoadTimeOut' });
  assert.equal(slow.card()?.text, 'Your library took too long to send the start of the film. Try again, or come back to it later.');
});

test('1. a still-downloading file keeps the day-2 rule: it keeps trying and says it is stuck, and why', async () => {
  const t = player({ downloading: { playable_seconds: 600, fraction: 0.1 } });
  await failingStarts(t, { details: 'fragLoadTimeOut' }, 8);
  assert.equal(t.alert(), undefined, 'no dead end while the download is still coming');
  assert.ok(t.requests.length >= 5, `${t.requests.length} starts`);
  assert.match(t.note(), /^Stuck: your library is taking too long to send the stream \(\d+ tries\)\. Still trying…$/);
  const gone = player({ downloading: { playable_seconds: 600, fraction: 0.1 } });
  await failingStarts(gone, { details: 'fragLoadError', response: { code: 404 } }, 4);
  assert.match(gone.note(), /^Stuck: your library answers with error 404 \(\d+ tries\)\. Still trying…$/);
});

test('1. one start counts once, however many fatal errors its hls.js reports', async () => {
  const t = player({});
  await t.open();
  await t.step();
  for (let i = 0; i < 5; i++) t.client().raise({ fatal: true, type: 'networkError', details: 'fragLoadError', response: { code: 0 } });
  for (let i = 0; i < 6; i++) await t.step();
  assert.equal(t.alert(), undefined, 'one failed start is not three');
  assert.equal(t.requests.length, 2, 'started over once');
});

test('1. after the first frame a network error still just reconnects, however often', async () => {
  // Day 6 (U6-8): the old session is gone (its /stats 404), so each reconnect is a new session, not a resume.
  const t = player({ playlist: (url) => (/\/stats/.test(url) ? { ok: false, status: 404 } : { ok: true, status: 200 }) });
  await t.open();
  for (let i = 0; i < 12; i++) {
    await t.step();
    const client = t.client();
    if (client && !client.destroyed && !client.raised) {
      client.raised = true;
      t.video().emit('playing');
      client.raise({ fatal: true, type: 'networkError', details: 'fragLoadError', response: { code: 0 } });
    }
  }
  assert.equal(t.alert(), undefined);
  assert.ok(t.requests.length >= 4, `${t.requests.length} sessions: reconnected each time`);
});

test('2. a library file whose playlist stays “still starting” ends on the card after three 90 s deadlines (was: for ever)', async () => {
  const t = player({ playlist: () => ({ ok: false, status: 503 }) });
  await t.open();
  for (let i = 0; i < 600 && !t.alert(); i++) await t.step();
  assert.ok(t.alert(), `no card after ${Math.round(t.elapsed() / 1000)} s and ${t.requests.length} sessions`);
  assert.deepEqual(t.card(), { title: 'Couldn’t start playing',
    text: 'Your library spent over 4 minutes getting this film ready without sending its start. It may be busy; try again, or come back to it later.',
    buttons: ['Try again', 'Close'] });
  assert.equal(t.requests.length, 3, 'started over twice, the same mode');
  assert.ok(!t.requests.some((r) => /force=true/.test(r.path)));
  assert.ok(t.elapsed() >= 270000 && t.elapsed() < 300000, `${t.elapsed()} ms from the first ask`);
});

test('2. a still-downloading file keeps waiting through the deadlines, as before', async () => {
  const t = player({ downloading: { playable_seconds: 600, fraction: 0.1 }, playlist: () => ({ ok: false, status: 503 }) });
  await t.open();
  for (let i = 0; i < 600; i++) await t.step();
  assert.equal(t.alert(), undefined);
  assert.ok(t.requests.length >= 5, `${t.requests.length} sessions in ${Math.round(t.elapsed() / 1000)} s`);
  assert.equal(t.note(), 'Your library is busy. Still getting it ready…');
});
