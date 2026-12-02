'use strict';
// Day 13 review fixes: web (docs/IOS-PLAYBACK.md "Day 13 review fixes: web"). The day-13 quality switch (warmSwitch in
// the real openPlayer, shared harness) against a fake NAS that applies the NAS's own account rules.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d13_review_web.cjs
// V1  on a whole-film (VOD) timeline a seek during the switch's fill moves only the element: the new session plays from
//     the new spot (probed there), with no DELETE and no second start (before: ended, and a cold load asked again)
// V2  the account's share is full (a TV and this screen): the switch's start stops this screen's own playing session.
//     The new session plays at once, or at its answer (before: "Reconnecting…", the new session ended, a third start)
// V3  a Lower refused after the start stopped this screen's own session answers with the film's own (copy) session:
//     it plays, and the refusal is still said (before: ended, and "plays on" while nothing played)
// V4  the one-byte probe's 503 or 404 is "not yet" (before: any answer switched)
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

// Day 14: the fake NAS is the harness's (tests/player_harness.js fakeNas, built from this file's): its words and
// playlists too.
const BUSY = harness.NAS_WORDS.busy;
const eventList = harness.playlists.event;
const vodList = () => harness.playlists.vod(5657.12, '?playback_token=T');
const deferred = () => { let resolve; const promise = new Promise((r) => { resolve = r; }); return { promise, resolve }; };

// ---------- the fake NAS: harness.fakeNas (the account's share and its own-session replacement, the start limit,
// `lowRefused` at the last step, the probe's status). player({ nas }) routes the session asks and the page's fetch
// through it: t.nas, t.calls.
function spy(t) {
  const calls = [], api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => { calls.push({ url, method: opts.method || 'GET' }); return api(url, opts); };
  return calls;
}
const deletes = (calls) => calls.filter((c) => c.method === 'DELETE').map((c) => c.url);

// A converted film on desktop event HLS, playing at 10:03, on the fake NAS. `written[id]`: the seconds session id's
// playlist lists (default 600).
async function eventFilm(nasOptions = {}) {
  const nas = harness.fakeNas({ ...nasOptions, text: (id) => eventList(t.written[id] ?? 600) });
  const t = harness.player({ position: 600, info: { mode: 'transcode' }, nas });
  t.written = {};
  t.api = spy(t);
  await t.open(); await t.answer();
  const v = t.video();
  Object.assign(v, { videoWidth: 1920, videoHeight: 1080, readyState: 4, seeking: false });
  await t.plays(3);
  t.Element.prototype.getContext = function getContext() { return { drawImage() {}, getImageData: () => ({ data: [1, 2, 3, 255] }) }; };
  t.first = t.client();
  return t;
}
// hls.js's next fragment of the playing session, answered as the NAS says: its 404 is hls.js's fatal network error.
const nextFragment = async (t, id = 's0') => {
  const code = t.nas.status(id).status;
  if (code !== 404) return false;
  t.first.raise({ type: 'networkError', details: 'fragLoadError', fatal: true, frag: { start: 4, duration: 2 }, response: { code } });
  await t.flush();
  return true;
};

// The iPhone app (the greedy feed on a whole-film VOD timeline) at 9:14.8, on the fake NAS. `probe(url)`: a fragment's
// one-byte answer. `t.feeds`: the options each greedyFeed was made with (its onDead).
const SPOT = 554.8;
async function greedyFilm({ probe, ...nasOptions } = {}) {
  const nas = harness.fakeNas({ ...nasOptions, timeline: 'vod', token: '?playback_token=T', text: () => vodList(), probe });
  const feeds = [];
  const feed = { name: 'clearstream-frag:1', stored: 0, position() {}, start() {}, destroy() {}, ranges: () => [] };
  const t = harness.player({ apple: true, position: SPOT, info: { mode: 'transcode', audio: [{ codec: 'aac', channels: 6, default: true }] },
    nas, context: { greedyWanted: () => true, greedyFeed: (opts) => { feeds.push(opts); return feed; } } });
  t.ctx.window.ManagedMediaSource = class {};
  Object.assign(t, { feeds });
  t.api = spy(t);
  await t.open(); await t.answer(); await t.plays(SPOT);
  t.first = t.client();
  return t;
}
const seekTo = async (t, to) => {
  const bar = t.elements.find((e) => e.tag === 'input' && e.attrs?.type === 'range');
  bar.value = to; bar.emit('input'); bar.emit('change'); await t.flush();
};

// ---------- V1: a seek on a whole-film timeline during the fill

test('V1. iPhone app: a seek while the lower quality is probed moves only the element; the probe goes again at the new spot and that session plays there (before: ended, cold load, one more start)', async () => {
  const probes = new Map();
  const t = await greedyFilm({ probe: (url) => { if (!probes.has(url)) probes.set(url, deferred()); return probes.get(url).promise; } });
  await t.choose('Quality', 'Lower'); await t.answer(); await t.advance(500);
  const first = [...probes.keys()];
  assert.deepEqual(first, ['/api/media/hls/s1/seg00092.m4s?playback_token=T'], 'probed where the film is (552–558 s)');
  await seekTo(t, 1500);
  assert.equal(t.video().currentTime, 1500, 'the greedy feed\'s seek: only the element moves');
  assert.equal(t.requests.length, 2, 'no load: still the switch');
  probes.get(first[0]).resolve(206);
  await t.flush(); await t.flush();
  assert.equal(t.first.destroyed, false, 'the fragment written is not where the film is: not yet');
  assert.ok(probes.has('/api/media/hls/s1/seg00250.m4s?playback_token=T'), 'probed again at 1500 s');
  probes.get('/api/media/hls/s1/seg00250.m4s?playback_token=T').resolve(206);
  await t.flush(); await t.flush();
  assert.equal(t.first.destroyed, true, 'switched');
  assert.equal(t.requests.length, 2, `before: a third start at ${t.requests.slice(2).map((r) => t.start(r)).join(', ')}`);
  assert.deepEqual(deletes(t.api).filter((u) => /\/s1$/.test(u)), [], 'the new session was not ended');
  assert.equal(t.client().config.startPosition, 1500, 'it plays from the new spot');
});

test('V1. iPhone app: a seek before the switch\'s answer is probed at the new spot; the switch plays the session there with no second ask', async () => {
  const t = await greedyFilm();
  await t.choose('Quality', 'Lower');
  await seekTo(t, 2400);
  await t.answer(); await t.advance(500);
  assert.equal(t.first.destroyed, true);
  assert.equal(t.requests.length, 2, 'before: the session asked at 554.8 was ended and 2400 asked for afresh');
  assert.ok(t.calls.some((c) => c.range && /seg00400\.m4s/.test(c.url)), 'the probe was at 2400 s');
  assert.equal(t.client().config.startPosition, 2400);
});

// ---------- V2: the switch's own start stops this screen's playing session

test('V2. desktop: at the account\'s share, the Lower start stops this screen\'s own session; the new session plays at once (before: "Reconnecting…", a third start)', async () => {
  const t = await eventFilm();
  t.written.s1 = 2; // the new encoder has one fragment so far
  await t.choose('Quality', 'Lower'); await t.answer();
  assert.deepEqual(t.nas.log, ['stopped s0 (own)'], 'the NAS\'s own rule: this screen\'s own session gives way');
  await t.advance(300);
  assert.equal(t.first.destroyed, false, 'filling');
  assert.ok(await nextFragment(t), 'the playing session\'s next fragment: 404');
  assert.equal(t.first.destroyed, true, 'at once: the switch (before: "Reconnecting…" and a wait)');
  t.written.s1 = 8; // its playlist is listed first (a restart's rule), until it holds 4 s
  await t.advance(3000);
  assert.equal(t.requests.length, 2, `before: a third start (${t.requests.length} asks)`);
  assert.deepEqual(deletes(t.api).filter((u) => /\/s1$/.test(u)), [], 'the new session was not ended');
  assert.notEqual(t.client(), t.first, 'switched');
  assert.match(t.client().source, /\/s1\//, 'to the new session');
  assert.notEqual(t.note(), 'Reconnecting…');
});

test('V2. iPhone app: the greedy feed\'s 404 while the probe waits plays the new session at once', async () => {
  const probe = deferred();
  const t = await greedyFilm({ probe: () => probe.promise });
  await t.choose('Quality', 'Lower'); await t.answer(); await t.advance(500);
  assert.deepEqual(t.nas.log, ['stopped s0 (own)']);
  assert.equal(t.first.destroyed, false);
  t.feeds[0].onDead({ status: 404 }); // the feed's next fragment of s0
  await t.flush(); await t.flush();
  await t.advance(3000);
  assert.equal(t.requests.length, 2, 'before: the recover ended s1 and started a third');
  assert.equal(t.first.destroyed, true);
  assert.match(t.feeds.at(-1).playlist, /\/s1\//);
  probe.resolve(206);
  await t.flush(); await t.flush();
  assert.deepEqual(deletes(t.api).filter((u) => /\/s1$/.test(u)), [], 'the probe\'s late answer does not end the session that plays');
});

test('V2. the playing session dies before the switch\'s answer: nothing else is started, and the answer plays as it comes', async () => {
  const t = await eventFilm();
  t.written.s1 = 2;
  await t.choose('Quality', 'Lower');
  t.nas.start('web', 's1', { wantLow: true, onlyLow: true }); // the NAS's start runs (and stops s0) before it answers
  assert.ok(await nextFragment(t));
  await t.advance(5000, { answer: false });
  assert.equal(t.requests.length, 2, 'before: the recover asked for a third session meanwhile');
  assert.equal(t.client(), t.first, 'waiting for the answer');
  t.written.s1 = 8;
  await t.answer(); await t.advance(300);
  assert.notEqual(t.client(), t.first);
  assert.match(t.client().source, /\/s1\//);
});

// ---------- V3: a refusal that comes with a session

test('V3. a Lower refused after its start stopped this screen\'s own session: the copy session it answers plays, and the refusal is said (before: ended, "plays on", a reconnect)', async () => {
  const t = await eventFilm({ lowRefused: true });
  await t.choose('Quality', 'Lower'); await t.answer();
  assert.deepEqual(t.nas.log, ['stopped s0 (own)']);
  await t.advance(300);
  assert.deepEqual(deletes(t.api).filter((u) => /\/s1$/.test(u)), [], 'before: the answer\'s session was ended');
  assert.notEqual(t.client(), t.first, 'it plays');
  assert.match(t.client().source, /\/s1\//);
  assert.equal(t.note(), 'Loading…', 'a new stream: the restart\'s refill wait, with its words');
  await t.fragLoaded(0, 2); await t.fragLoaded(2, 2); await t.plays(0.1);
  assert.equal(t.note(), BUSY, 'then the refusal is said');
  assert.equal(t.menu('Quality').items.find((i) => i.checked)?.label, 'Auto');
  assert.equal(t.requests.length, 2);
});

test('V3. guard: a refusal with nothing started (this screen\'s session runs) still leaves the film playing as it is', async () => {
  const t = await eventFilm({ lowRefused: true, others: [] });
  await t.choose('Quality', 'Lower'); await t.answer(); await t.advance(2000);
  assert.deepEqual(t.nas.log, []);
  assert.equal(t.client(), t.first);
  assert.equal(t.note(), BUSY);
  assert.equal(t.requests.length, 2);
});

// ---------- V4: the probe's status

test('V4. iPhone app: the probe\'s 503 (the NAS\'s wait timed out) or 404 is "not yet"; the switch comes at its 206 (before: at once)', async () => {
  const answers = [503, 404, 206];
  const t = await greedyFilm({ others: [], probe: () => answers.shift() ?? 206 });
  await t.choose('Quality', 'Lower'); await t.answer(); await t.flush();
  assert.equal(t.first.destroyed, false, 'before: the 503 switched before the fragment was written');
  await t.advance(300);
  assert.equal(t.first.destroyed, false, 'the 404: not yet');
  await t.advance(300);
  assert.equal(t.first.destroyed, true, 'the 206: switched');
  assert.equal(t.requests.length, 2);
});

test('V4. a probe that never gets a 2xx switches at WARM_MAX_MS all the same', async () => {
  const t = await greedyFilm({ others: [], probe: () => 503 });
  await t.choose('Quality', 'Lower'); await t.answer();
  await t.advance(9000);
  assert.equal(t.first.destroyed, false);
  await t.advance(1500);
  assert.equal(t.first.destroyed, true, 'at most 10 s');
  assert.equal(t.requests.length, 2);
});
