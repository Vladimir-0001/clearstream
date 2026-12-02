'use strict';
// Day 13 tools team (docs/SANDBOX.md "Day 13: the harness"): the shared player harness (tests/player_harness.js).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d13_tools.cjs
// H1  player({ mediaEvents: true }): the video's play()/pause() fire play, playing|waiting, timeupdate and pause as a
//     browser does (as tasks; nothing for a pause() of a paused element or a play() of a playing one), and play()'s
//     promise resolves at `playing` or is rejected by a pause() first (AbortError). Off by default (a guard).
// H2  in the real openPlayer: the viewer's Pause reaches the player through the element's own pause event, with
//     nothing fired by hand: the spot is saved (before: no save until the test fired `pause` itself).
// H3  restarting()/restarted(), the day-12 review team's restart stopped at "session asked, not answered", now in the
//     harness, the same with or without mediaEvents.
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const flush = async () => { for (let i = 0; i < 6; i++) await new Promise(setImmediate); };
const playButtons = (t) => t.elements.filter((e) => e.tag === 'button' && /(^| )(player-big|player-touch-hide)( |$)/.test(e.attrs.class)
  && ['Play', 'Pause', 'Watch again'].includes(e.getAttribute('aria-label')));
const labels = (t) => playButtons(t).map((b) => b.getAttribute('aria-label'));

// A bare element of the harness's kind, its events recorded in order.
function element(mediaEvents) {
  const elements = [];
  const { document } = harness.fakeDocument();
  const Element = harness.elementClass(document, elements, { mediaEvents });
  const v = new Element('video');
  const heard = [];
  for (const name of ['play', 'playing', 'waiting', 'timeupdate', 'pause']) v.addEventListener(name, () => heard.push(name));
  return { v, heard };
}

// ---------- H1: the element's own events

test('H1. play() on a paused element: paused false at once, then play and playing (ready) as tasks; the promise resolves', async () => {
  const { v, heard } = element(true);
  v.readyState = 4;
  let done = false;
  const p = v.play().then(() => { done = true; });
  assert.equal(v.paused, false, 'paused turns false at once');
  assert.deepEqual(heard, [], 'the events are tasks: nothing fires inside play()');
  await flush();
  await p;
  assert.deepEqual(heard, ['play', 'playing']);
  assert.equal(done, true);
  assert.deepEqual(v.dispatched, ['play', 'playing']);
});

test('H1. play() before the data is there: play and waiting; the promise waits for playing (a test\'s emit counts)', async () => {
  const { v, heard } = element(true);
  let done = false;
  v.play().then(() => { done = true; });
  await flush();
  assert.deepEqual(heard, ['play', 'waiting']);
  assert.equal(done, false, 'not resolved before playing');
  v.emit('playing'); // as t.plays() does
  await flush();
  assert.equal(done, true);
});

test('H1. pause() on a playing element: timeupdate then pause; a pending play() is rejected with AbortError', async () => {
  const { v, heard } = element(true);
  const p = v.play(); // readyState 0: waits for playing
  await flush();
  heard.length = 0;
  v.pause();
  assert.equal(v.paused, true);
  await assert.rejects(p, (e) => e.name === 'AbortError');
  await flush();
  assert.deepEqual(heard, ['timeupdate', 'pause']);
});

test('H1. nothing fires for pause() of a paused element or play() of a playing one (a browser fires nothing)', async () => {
  const { v, heard } = element(true);
  v.pause();
  await flush();
  assert.deepEqual(heard, [], 'pause() of a paused element');
  v.readyState = 4;
  await v.play();
  await flush();
  heard.length = 0;
  await v.play();
  await flush();
  assert.deepEqual(heard, [], 'play() of a playing element');
});

test('H1. guard: without mediaEvents play()/pause() only set paused, as every test before day 13 expects', async () => {
  const { v, heard } = element(false);
  await v.play();
  assert.equal(v.paused, false);
  v.pause();
  await flush();
  assert.equal(v.paused, true);
  assert.deepEqual(heard, []);
  assert.deepEqual(v.dispatched, []);
});

// ---------- H2: the real player hears its element

// The player's resume saves (PUT /api/playback/ID) as the harness's api answers them.
function savesOf(t) {
  const real = t.ctx.api, puts = [];
  t.ctx.api = (url, opts = {}) => {
    if (opts.method === 'PUT' && url.startsWith('/api/playback/')) puts.push({ url, ...opts.json });
    return real(url, opts);
  };
  return puts;
}

test('H2. in openPlayer, the viewer\'s Pause saves the spot through the element\'s own pause event (before: no save)', async () => {
  const t = harness.player({ info: { mode: 'transcode' }, mediaEvents: true });
  assert.equal(t.mediaEvents, true);
  const puts = savesOf(t);
  await t.open(); await t.answer(); await t.plays(5);
  const v = t.video();
  v.readyState = 4;
  assert.deepEqual(labels(t), ['Pause', 'Pause']);
  const before = puts.length;
  playButtons(t)[0].emit('click', { detail: 1 });
  await t.flush();
  assert.equal(v.paused, true);
  assert.deepEqual(labels(t), ['Play', 'Play']);
  assert.equal(puts.length, before + 1, 'the pause event\'s save(true) went out');
  assert.equal(Math.round(puts.at(-1).position), 5, 'at the spot on screen');
  playButtons(t)[0].emit('click', { detail: 1 });
  await t.flush();
  assert.equal(v.paused, false);
  assert.deepEqual(labels(t), ['Pause', 'Pause']);
  assert.deepEqual(v.dispatched.slice(-4), ['timeupdate', 'pause', 'play', 'playing'], 'what the element fired itself');
});

test('H2. guard: without mediaEvents the same Pause saves nothing until the test fires pause by hand, as before', async () => {
  const t = harness.player({ info: { mode: 'transcode' } });
  const puts = savesOf(t);
  await t.open(); await t.answer(); await t.plays(5);
  const before = puts.length;
  playButtons(t)[0].emit('click', { detail: 1 });
  await t.flush();
  assert.equal(t.video().paused, true);
  assert.equal(puts.length, before, 'no event, no save');
  t.video().emit('pause');
  await t.flush();
  assert.equal(puts.length, before + 1);
});

// ---------- H3: restarting() / restarted() in the harness

for (const mediaEvents of [false, true]) {
  test(`H3. restarting() stops with the new session asked and not answered (mediaEvents ${mediaEvents})`, async () => {
    assert.equal(typeof harness.restarting, 'function', 'tests/player_harness.js exports restarting');
    const { t, v, first, answered } = await harness.restarting({ mediaEvents });
    assert.equal(t.requests.length, 2);
    assert.equal(t.pending().length, 1);
    assert.equal(v.paused, true, 'the load detached the element');
    assert.notEqual(t.client(), undefined);
    assert.equal(first, t.clients[0]);
    assert.deepEqual(labels(t), ['Pause', 'Pause'], 'the film is playing to the viewer during the ask');
    if (mediaEvents) assert.ok(v.dispatched.includes('pause'), 'the element fired the detach\'s pause itself');
    assert.equal(await answered(), v);
    assert.equal(t.pending().length, 0);
    assert.equal(v.readyState, 4);
  });
}

test('H3. restarted() is restarting() answered; paused: true keeps the viewer\'s pause; other options reach player()', async () => {
  const r = await harness.restarted({ paused: true, item: { id: 7, title: 'Sandbox Other', kind: 'video', mtime: 1 } });
  assert.equal(r.t.pending().length, 0);
  assert.ok(r.t.requests.every((q) => q.path.startsWith('/api/media/7/hls?')), 'item reached player()');
  assert.deepEqual(labels(r.t), ['Play', 'Play'], 'a paused viewer\'s restart reads Play');
});
