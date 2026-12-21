'use strict';
// Day 41 (docs/IOS-PLAYBACK.md "Day 41: a lost session picks itself up"). The real openPlayer in the shared harness
// (tests/player_harness.js) on the virtual clock, as Apple's own HLS player (Safari, the iPhone's browser).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d41_player.cjs
// L1  a deploy's restart forgets the playing film's session: its 10 s /stats check answers a plain 404. Two in a row
//     (20 s) pick the film up where it is, in the calm words, with no DELETE (before: nothing until Safari's buffer ran
//     dry, then the stall's "Reconnecting…"; the TV played 9 minutes on a lost session on 12-12)
// L2  guards: one plain 404 between good answers starts nothing; a paused film asks nothing and starts nothing; another
//     screen's stop (the stopped header) still restarts at once as on day 3
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const PICK_UP = 'Playback stopped. Picking it up again where you are…';
const CHECK = 10000; // STOPPED_CHECK_MS
const vodList = (seconds) => ['#EXTM3U', '#EXT-X-VERSION:7', '#EXT-X-PLAYLIST-TYPE:VOD', '#EXT-X-MAP:URI="init.mp4"',
  ...Array.from({ length: Math.floor(seconds / 2) }, (_, i) => `#EXTINF:2.000000,\nseg${String(i).padStart(5, '0')}.m4s`), '#EXT-X-ENDLIST', ''].join('\n');

// A copied film on Safari's own player, playing at 6:40. `t.gone`: sessions the NAS no longer knows (their /stats
// answers a plain 404); `t.stopped`: sessions another screen stopped (404 with the stopped header).
// `keepalive`: the 30 s playlist probe runs too (a paused film's; off by default, as every other test here).
async function playing({ keepalive = false } = {}) {
  const t = harness.player({ apple: true, position: 400, info: { mode: 'remux' }, watchdog: false,
    intervals: (fn) => fn.toString().includes('playing=1') || (keepalive && fn.toString().includes('probeSession()')),
    session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: 'vod' }) });
  t.gone = new Set();
  t.stopped = new Set();
  t.asked = [];
  t.ctx.fetch = async (url) => {
    t.asked.push(String(url));
    const m = /\/hls\/(s\d+)\/(index\.m3u8|stats)/.exec(url);
    const stopped = m && t.stopped.has(m[1]), status = m && (t.gone.has(m[1]) || stopped) ? 404 : 200;
    const head = stopped ? { 'x-clearstream-stopped': 'account' } : {};
    return { ok: status === 200, status, headers: { get: (k) => head[String(k).toLowerCase()] ?? null },
      text: async () => (m?.[2] === 'index.m3u8' ? vodList(5658) : '{}'), json: async () => ({}), arrayBuffer: async () => new ArrayBuffer(1) };
  };
  const api = t.ctx.api;
  t.deletes = [];
  t.ctx.api = (url, opts = {}) => {
    if (opts.method === 'DELETE') t.deletes.push(url);
    return api(url, opts);
  };
  await t.open(); await t.answer();
  const v = t.video();
  Object.assign(v, { videoWidth: 1920, videoHeight: 1080, readyState: 4, seeking: false });
  await t.plays(400);
  v.buffered = { length: 1, start: () => 0, end: () => 460 };
  t.notes = [];
  return t;
}
// The film plays on from Safari's buffer for `seconds` (only its clock moves), keeping every status line shown.
const playOn = async (t, seconds, step = 500) => {
  const v = t.video();
  for (let ms = 0; ms < seconds * 1000; ms += step) {
    if (t.video() !== v || v.paused) break;
    v.currentTime += step / 1000; v.emit('timeupdate');
    await t.advance(step);
    if (t.notes.at(-1) !== t.note()) t.notes.push(t.note());
  }
};
const checks = (t, s) => t.asked.filter((u) => u.startsWith(`/api/media/hls/${s}/stats`)).length;

test('L1. a restart forgets the playing film\'s session: two plain 404s in a row from the 10 s check pick it up where it is, calmly, with no DELETE (before: nothing until the buffer ran dry)', async () => {
  const t = await playing();
  const v = t.video();
  await playOn(t, 11);
  assert.equal(checks(t, 's0'), 1, 'the playing check asks every 10 s');
  t.gone.add('s0');
  await playOn(t, 10);
  assert.equal(checks(t, 's0'), 2);
  assert.equal(t.requests.length, 1, 'one plain 404 could be a NAS still starting: the film plays on');
  assert.equal(t.note(), '');
  await playOn(t, 10);
  assert.equal(checks(t, 's0'), 3);
  assert.equal(t.requests.length, 2, `the second in a row: a new session: ${t.requests.map((r) => r.path)}`);
  const at = t.start(t.requests[1]);
  assert.ok(at >= 429 && at <= 431, `from where the film is (6:40 + 30 s played): ${t.requests[1].path}`);
  assert.match(t.requests[1].path, /[?&]warm=true(&|$)/, 'as a switch: the film plays on meanwhile');
  assert.equal(t.note(), PICK_UP, 'and it says what is happening, calmly');
  assert.equal(v.paused, false, 'the film plays on from its buffer meanwhile');
  await t.answer();
  await playOn(t, 3);
  await t.plays(t.video().currentTime);
  assert.equal(t.note(), '', 'gone once the picture plays');
  assert.deepEqual(t.deletes, [], 'no DELETE for a session the NAS already forgot');
  assert.ok(!t.notes.some((n) => /Reconnecting|Lost the connection|Nothing is arriving/.test(n.all ?? n)), JSON.stringify(t.notes));
  await playOn(t, 30);
  assert.equal(t.requests.length, 2, 'once: the new session answers');
  assert.ok(checks(t, 's1') >= 2, 'the check follows the new session');
  assert.equal(checks(t, 's0'), 3, 'the lost one is asked nothing more');
});

test('L2. guard: one plain 404 between good answers starts nothing', async () => {
  const t = await playing();
  for (let i = 0; i < 3; i++) {
    t.gone.add('s0'); await playOn(t, 10);
    t.gone.delete('s0'); await playOn(t, 10);
  }
  assert.ok(checks(t, 's0') >= 6);
  assert.equal(t.requests.length, 1, 'the count starts again after every good answer');
  assert.equal(t.note(), '');
});

test('L2. guard: paused, the check asks nothing and starts nothing', async () => {
  const t = await playing();
  t.gone.add('s0');
  t.video().pause(); t.video().emit('pause'); await t.flush();
  const asked = checks(t, 's0');
  await t.advance(60000);
  assert.equal(checks(t, 's0'), asked, 'paused: no playing check');
  assert.equal(t.requests.length, 1);
});

test('L2. guard: another screen\'s stop still restarts at once (day 3), not as a lost session', async () => {
  const t = await playing();
  t.stopped.add('s0');
  await playOn(t, 11);
  assert.equal(t.requests.length, 2, 'the first stopped 404 restarts');
  assert.notEqual(t.note(), PICK_UP);
});

// Review (#624, desk P1): the second plain 404 landing during a seek forgot the session and waited for a `play` event,
// which a clean seek never fires (only seeked/playing): the check and the pick-up stayed dead (30 s in the desk's run).
test('L3. a lost session found during a seek is picked up when the seek lands', async () => {
  const t = await playing();
  const v = t.video();
  await playOn(t, 11);
  t.gone.add('s0');
  await playOn(t, 10);
  assert.equal(checks(t, 's0'), 2, 'one plain 404');
  v.seeking = true; v.currentTime = 900; v.emit('seeking');
  await t.advance(10000);
  assert.equal(checks(t, 's0'), 3, 'the second, during the seek');
  v.seeking = false; v.emit('seeked'); v.emit('playing');
  await playOn(t, 30);
  assert.equal(t.requests.length, 2, `picked up after the seek: ${t.requests.map((r) => r.path)}`);
  const at = t.start(t.requests[1]);
  assert.ok(at >= 900 && at <= 935, `from where the seek landed: ${t.requests[1].path}`);
});

// Review (#624, desk P2): "in a row" counted only good answers as a break; 404, 503, 404 picked up on a busy NAS.
test('L2. guard: a 503 between two plain 404s starts the count again', async () => {
  const t = await playing();
  const fetch = t.ctx.fetch;
  let busy = false;
  t.ctx.fetch = async (url) => (busy && /\/stats/.test(url)
    ? (t.asked.push(String(url)), { ok: false, status: 503, headers: { get: () => null }, json: async () => ({}), text: async () => '{}' })
    : fetch(url));
  await playOn(t, 11);
  t.gone.add('s0');
  await playOn(t, 10);
  busy = true; await playOn(t, 10); busy = false;
  await playOn(t, 10);
  assert.equal(checks(t, 's0'), 4);
  assert.equal(t.requests.length, 1, '404, 503, 404 is not two in a row');
});

// Review (#624 round 2, desk P2): a long seek saw 404, 404 (the session parked for the seek's end), then a good answer
// or a busy 503 that started the count again, but the parked session stayed. `seeked` then counted a 404 nobody saw,
// and the next single plain 404 picked the film up. Whenever the count starts again, the parked one goes with it.
for (const answer of [200, 503]) {
  test(`L3. guard: 404, 404, ${answer} during a long seek, then one plain 404 starts nothing`, async () => {
    const t = await playing();
    const v = t.video();
    const fetch = t.ctx.fetch;
    let busy = false;
    t.ctx.fetch = async (url) => (busy && /\/stats/.test(url)
      ? (t.asked.push(String(url)), { ok: false, status: 503, headers: { get: () => null }, json: async () => ({}), text: async () => '{}' })
      : fetch(url));
    await playOn(t, 11);
    t.gone.add('s0');
    await playOn(t, 10);
    v.seeking = true; v.currentTime = 900; v.emit('seeking');
    await t.advance(10000);
    assert.equal(checks(t, 's0'), 3, '404, 404: the second during the seek');
    t.gone.delete('s0'); busy = answer === 503;
    await t.advance(10000);
    assert.equal(checks(t, 's0'), 4, `then ${answer}, still seeking`);
    busy = false;
    v.seeking = false; v.emit('seeked'); v.emit('playing');
    await t.flush?.();
    assert.equal(t.requests.length, 1, 'the seek landing counts nothing');
    t.gone.add('s0');
    await playOn(t, 10);
    assert.equal(checks(t, 's0'), 5, 'one plain 404 after the seek');
    assert.equal(t.requests.length, 1, `one 404 is not two in a row: ${t.requests.map((r) => r.path)}`);
    await playOn(t, 10);
    assert.equal(t.requests.length, 2, 'the second in a row picks it up');
  });
}

// Review (#624 round 3, desk P2): the same parked session outlived the playlist probe's good answer too (a paused
// film's 30 s keepalive, or the page coming back): 404, 404 during a seek, a pause, the probe's 200, then the seek
// landing counted a 404 nobody saw. Every place the count starts again clears the parked one with it.
test('L3. guard: 404, 404 during a seek, a good playlist probe while paused, then one plain 404 starts nothing', async () => {
  const t = await playing({ keepalive: true });
  const v = t.video();
  await playOn(t, 11);
  t.gone.add('s0');
  await playOn(t, 10);
  v.seeking = true; v.currentTime = 900; v.emit('seeking');
  await t.advance(10000);
  assert.equal(checks(t, 's0'), 3, '404, 404: the second during the seek');
  t.gone.delete('s0');
  v.pause(); v.emit('pause'); await t.flush();
  const probes = () => t.asked.filter((u) => u.startsWith('/api/media/hls/s0/index.m3u8')).length, before = probes();
  await t.advance(30000);
  assert.ok(probes() > before, 'the paused film\'s playlist probe answered 200');
  v.paused = false; v.emit('play'); v.emit('playing');
  v.seeking = false; v.emit('seeked'); v.emit('playing');
  await t.flush();
  assert.equal(t.requests.length, 1, 'the seek landing counts nothing');
  t.gone.add('s0');
  const at = checks(t, 's0');
  await playOn(t, 10);
  assert.equal(checks(t, 's0'), at + 1, 'one plain 404 after the seek');
  assert.equal(t.requests.length, 1, `one 404 is not two in a row: ${t.requests.map((r) => r.path)}`);
  await playOn(t, 10);
  assert.equal(t.requests.length, 2, 'two fresh 404s in a row still pick it up');
});
