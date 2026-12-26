// Day 6 follow-up, player team (docs/IOS-PLAYBACK.md "Day 6 follow-up"): two of the user team's day-6 cases in the
// real openPlayer (tests/player_harness.js).
// Run: node --test tests/d6_followup_player.cjs (LANG=en_US.UTF-8 TZ=UTC, as CI).
// S1  U6-2: damaged sound mid-film (Chrome's "Failed to send audio packet"): the repair is the same (after #83's fresh try at the spot), its words say
//     it is the sound ("The sound is damaged around 0:58. Playing on…"), and once it plays the health place says so
// S2  hls.js's audio buffer refused it: the sound's words; the picture's buffer, or a video decode error: as before
// S3  the repair's conversion answers X-Clearstream-Audio silent: that note shows, not the damage one
// R1  U6-8: after an outage the old session still runs (/stats 200): hls.js loads from it again, no new conversion
// R2  /stats gone (404), no answer, or a resume that never plays: a new session as before; Apple's player unchanged
// R3  a resume that played: the next outage resumes again
const { test } = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const AUDIO_ERROR = 'PIPELINE_ERROR_DECODE: Failed to send audio packet for decoding: timestamp=58860000 duration=23219';
const decode = async (t, message) => {
  const v = t.video();
  v.error = { code: 3, message };
  v.paused = true;
  v.emit('error');
  await t.flush();
};
// The repair's load plays past its restart point, so the repair is over (the harness counts no frames).
const repaired = async (t) => {
  await t.plays(0);
  const v = t.video();
  v.currentTime = 5;
  v.emit('timeupdate');
  await t.flush();
};

// ---------- S1-S3: damaged sound

test('S1. U6-2: direct play, Chrome\'s audio decode error at 0:58: re-encoded as before, worded as the sound', async () => {
  const t = harness.player({ info: { mode: 'direct' }, position: 50 });
  await t.open();
  await t.plays(58.86);
  await decode(t, AUDIO_ERROR);
  assert.equal(t.requests.length, 0, '#83: first the same spot again in the element (a fresh decoder), nothing asked');
  assert.equal(t.note(), 'Loading this part again…');
  t.video().emit('loadedmetadata'); await t.flush();
  await decode(t, AUDIO_ERROR); // it fails there again: the repair
  assert.equal(t.requests.length, 1, 'the repair (the first conversion of a direct play)');
  assert.match(t.requests[0].path, /force=true/, 'the repair itself is kept: a forced re-encode');
  assert.ok(Math.abs(t.start(t.requests[0]) - 58.86) < 0.01);
  assert.equal(t.note(), 'The sound is damaged around 0:58. Playing on…', 'not "This copy is damaged"');
  await t.answer();
  await repaired(t);
  assert.equal(t.note(), 'The sound is damaged around 0:58', 'while the re-encode plays its silence, the reason shows');
  await t.advance(19000);
  assert.equal(t.note(), 'The sound is damaged around 0:58');
  await t.advance(2000);
  assert.equal(t.note(), '', 'gone after 20 s');
  assert.equal(t.card(), undefined);
});

test('S1. the picture\'s decode error keeps "This copy is damaged", and no sound note after it', async () => {
  const t = harness.player({ info: { mode: 'direct' }, position: 50 });
  await t.open();
  await t.plays(58.86);
  await decode(t, 'PIPELINE_ERROR_DECODE: video decode error');
  assert.equal(t.requests.length, 0, '#83: first the same spot again in the element (a fresh decoder), nothing asked');
  assert.equal(t.note(), 'Loading this part again…');
  t.video().emit('loadedmetadata'); await t.flush();
  await decode(t, 'PIPELINE_ERROR_DECODE: video decode error'); // it fails there again: the repair
  assert.equal(t.note(), 'This copy is damaged at 0:58. Re-encoding it to play past the damage…');
  await t.answer();
  await repaired(t);
  assert.equal(t.note(), '');
});

test('S2. hls.js: append errors from the audio buffer are the sound; from the audiovideo buffer, the copy', async () => {
  for (const [buffer, words] of [['audio', /^The sound is damaged around 10:0\d\. Playing on…$/], ['audiovideo', /^This copy is damaged at 10:0\d\. Re-encoding/]]) {
    const t = harness.player({ position: 600 });
    await t.open();
    await t.answer();
    await t.plays(0);
    t.video().currentTime = 4;
    const fails = async (start) => {
      for (let i = 0; i < 2; i++) {
        t.client().raise({ type: 'mediaError', details: 'bufferAppendError', fatal: false, sourceBufferName: buffer, frag: { start } });
        await t.flush();
      }
    };
    await fails(6);
    assert.equal(t.requests.length, 2, `${buffer}: #83, the same spot again first`);
    assert.doesNotMatch(t.requests[1].path, /force=true/);
    assert.doesNotMatch(t.note(), /damaged/);
    const s = t.start(t.requests[1]);
    await t.answer();
    await t.plays(0);
    t.video().currentTime = Math.max(0, 604 - s);
    await fails(606 - s); // the same fragment, on the reload's own timeline
    assert.equal(t.requests.length, 3, `${buffer}: the repair`);
    assert.match(t.requests[2].path, /force=true/);
    assert.match(t.note(), words, buffer);
  }
});

test('S2. hls.js attached, the element\'s MediaError names audio: the sound', async () => {
  const t = harness.player({ position: 600 });
  await t.open();
  await t.answer();
  await t.plays(0);
  t.video().currentTime = 8;
  await decode(t, AUDIO_ERROR);
  assert.doesNotMatch(t.requests[1].path, /force=true/, '#83: the same spot again first');
  const s = t.start(t.requests[1]);
  await t.answer();
  await t.plays(0);
  t.video().currentTime = 608 - s;
  await decode(t, AUDIO_ERROR);
  assert.match(t.requests[2].path, /force=true/);
  assert.equal(t.note(), 'The sound is damaged around 10:08. Playing on…');
});

test('S3. the repair\'s conversion says its sound is silent (X-Clearstream-Audio): that note, not the damage one', async () => {
  const t = harness.player({ info: { mode: 'direct' }, position: 50,
    playlist: (url) => ({ ok: true, status: 200, headers: /\/s0\//.test(url) ? { 'x-clearstream-audio': 'silent' } : {} }) });
  await t.open();
  await t.plays(58.86);
  await decode(t, AUDIO_ERROR);
  t.video().emit('loadedmetadata'); await t.flush(); // #83: the same spot again first
  await decode(t, AUDIO_ERROR);
  await t.answer();
  await repaired(t);
  assert.equal(t.note(), 'This copy’s sound couldn’t be read');
});

// ---------- R1-R3: a NAS that froze and came back

// hls.js playing from a session at 10:00, then its connection fails (a fatal network error, as after the NAS's freeze).
// `stats`: the old session's /stats answer ({ok, status, headers}) or an Error (no answer).
async function outage({ stats = { ok: true, status: 200 }, apple = false } = {}) {
  const asked = [];
  const t = harness.player({ position: 600, apple, watchdog: true, playlist: (url) => {
    if (/\/stats/.test(url)) {
      asked.push(url);
      if (stats instanceof Error) throw stats;
      return stats;
    }
    return { ok: true, status: 200 };
  } });
  t.asked = asked;
  await t.open();
  await t.answer();
  await t.plays(0);
  t.video().currentTime = 6;
  if (!apple) {
    t.loads = [];
    t.client().startLoad = (at) => t.loads.push(at);
  }
  t.fail = async () => {
    if (apple) {
      t.video().error = { code: 2, message: '' };
      t.video().emit('error');
    } else t.client().raise({ type: 'networkError', details: 'fragLoadError', fatal: true, frag: { start: 6 } });
    await t.flush();
  };
  return t;
}

test('R1. U6-8: the NAS answers again and the old session still runs: hls.js resumes it, no new conversion', async () => {
  const t = await outage();
  await t.fail();
  assert.equal(t.note(), 'Reconnecting…');
  await t.advance(1500);
  assert.equal(t.asked.length, 1, 'the old session asked first');
  assert.match(t.asked[0], /\/api\/media\/hls\/s0\/stats/);
  assert.equal(t.requests.length, 1, 'no new session');
  assert.deepEqual(t.loads, [6], 'hls.js loads again from where the film is');
  assert.equal(t.client().destroyed, false);
  await t.plays(6);
  assert.equal(t.note(), '', 'playing clears "Reconnecting…"');
});

test('R2. the old session is gone (404), or the NAS doesn\'t answer: a new session at the spot, as before', async () => {
  for (const stats of [{ ok: false, status: 404 }, new Error('offline')]) {
    const t = await outage({ stats });
    await t.fail();
    await t.advance(1500);
    assert.equal(t.asked.length, 1);
    assert.equal(t.requests.length, 2, `${stats.status ?? stats.message}: a new session`);
    assert.ok(Math.abs(t.start(t.requests[1]) - 606) < 0.01);
    assert.equal(t.loads.length, 0);
  }
});

test('R2. a resumed session that never plays: the next try is a new session (once per outage)', async () => {
  const t = await outage();
  await t.fail();
  await t.advance(1500);
  assert.equal(t.requests.length, 1);
  await t.fail(); // the same load fails again before any picture
  await t.advance(3000);
  assert.equal(t.requests.length, 2, 'not resumed a second time');
  assert.equal(t.asked.length, 1);
});

test('R2. Apple\'s own player: a new session as before (nothing to resume into)', async () => {
  const t = await outage({ apple: true });
  await t.fail();
  await t.advance(3000);
  assert.equal(t.requests.length, 2);
});

test('R3. a resume that played: the next outage resumes again', async () => {
  const t = await outage();
  await t.fail();
  await t.advance(1500);
  await t.plays(6);
  t.video().currentTime = 30;
  await t.fail();
  await t.advance(3000);
  assert.equal(t.requests.length, 1, 'still the first session');
  assert.deepEqual(t.loads, [6, 30]);
});
