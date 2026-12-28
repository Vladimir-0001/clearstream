'use strict';
// Day 47, #204 (docs/STREAMING.md "Day 47: the place through an engine restart"). The proof run of Dec 26 (live image):
// the download engine left under a playing copy that was still downloading; hls.js's recoverMediaError emptied the
// element (0:00, readyState 0) and the page saved 0:00 over the film's place. The NAS kept it (204) and the saved point
// stayed 0:00 for ~94 s, so a person who left then would start over. The real openPlayer in the shared harness.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d47_keep_place.cjs
// A  emptied under a playing film: nothing below the place is saved; the re-attached element goes back to the place
// B  a re-attach that reads 0:00 while ready: still nothing below the place until playback is back there
// C  the person seeks to 0:05 during the hold: 0:05 is saved at once (their choice)
// D  Start over (the seek bar to 0:00) during the hold: 0:00 is saved
// E  a stalled reload during the hold loads at the place, never at 0:00
// F  a finished copy, the engine gone: the emptied element waits (not paused) at 0:00 with what was fed before; the
//    stall watchdog loads again at the place, never "This copy is damaged at 0:00" (proof run r2: re-encoded from 0)
const { test } = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const SPOT = 22;
const ENDED = () => ({ type: 'mediaError', details: 'bufferAppendError', fatal: false, sourceBufferName: 'video',
  error: new Error('video SourceBuffer error. MediaSource readyState: ended'), frag: { start: SPOT + 4, duration: 4 },
  errorAction: { action: 5, flags: 0, resolved: true } });

const seekBar = (t) => t.elements.find((e) => e.attrs?.['aria-label'] === 'Seek');

async function playing(info = { mode: 'remux', duration: 5400, downloading: { fraction: 0.5, playable_seconds: 2700 } }) {
  const t = harness.player({ watchdog: true, info });
  t.puts = [];
  await t.open();
  const api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => {
    if (opts.method === 'PUT' && /^\/api\/playback\//.test(url)) t.puts.push({ at: t.elapsed(), position: opts.json.position });
    return api(url, opts);
  };
  await t.answer();
  const v = t.video();
  v.readyState = 4; v.duration = 5400; // a playing element has its data (the fake starts at HAVE_NOTHING)
  await t.plays(0);
  for (let s = 1; s <= SPOT; s++) { v.currentTime = s; v.emit('timeupdate'); await t.advance(1000); }
  await t.flush();
  return t;
}

// recoverMediaError: detached and attached again (paused at 0:00, readyState 0), `emptied`, then the ticks the proof
// saw before the PUT: a timeupdate and a pause on the emptied element, and 6 s of the page's own clock.
async function emptied(t) {
  const v = Object.assign(t.video(), { paused: true, currentTime: 0, readyState: 0, duration: NaN });
  t.client().raise(ENDED());
  await t.flush();
  v.emit('emptied'); v.emit('timeupdate'); v.emit('pause');
  await t.flush();
  await t.advance(6000);
}
// The element is attached again at 0:00 with its length known (hls.js re-attached it; nothing sought yet).
async function attached(t) {
  const v = t.video();
  v.readyState = 4; v.duration = 5400; v.currentTime = 0;
  v.emit('loadedmetadata');
  await t.flush();
}

const below = (t, from) => t.puts.slice(from).filter((x) => x.position < SPOT - 1);

test('A. emptied under a playing film: nothing below the place is saved, and the re-attached element goes back there (before: 0:00 saved over 0:22)', async () => {
  const t = await playing();
  const from = t.puts.length;
  assert.ok(t.puts.some((x) => x.position >= SPOT - 6), `the place was saved while playing: ${JSON.stringify(t.puts)}`);
  await emptied(t);
  assert.deepEqual(below(t, from), [], `no save below the place while emptied: ${JSON.stringify(t.puts.slice(from))}`);
  await attached(t);
  assert.ok(Math.abs(t.video().currentTime - SPOT) <= 1, `sent back to the place: ${t.video().currentTime}`);
  const v = t.video();
  v.paused = false; v.emit('playing');
  for (let s = SPOT + 1; s <= SPOT + 8; s++) { v.currentTime = s; v.emit('timeupdate'); await t.advance(1000); }
  assert.deepEqual(below(t, from), [], `still nothing below: ${JSON.stringify(t.puts.slice(from))}`);
  assert.ok(t.puts.slice(from).some((x) => x.position >= SPOT), `saves go on from the place: ${JSON.stringify(t.puts.slice(from))}`);
});

test('B. a re-attach that reads 0:00 while ready: nothing below the place is saved until playback is back there', async () => {
  const t = await playing();
  const from = t.puts.length;
  await emptied(t);
  const v = t.video();
  v.readyState = 4; v.duration = NaN; v.currentTime = 0; // its length not known yet: no seek back from loadedmetadata
  v.emit('loadedmetadata'); v.paused = false; v.emit('playing');
  for (let s = 1; s <= 8; s++) { v.currentTime = s; v.emit('timeupdate'); await t.advance(1000); }
  v.emit('pause'); await t.flush(); await t.advance(6000);
  assert.deepEqual(below(t, from), [], `no save below the place: ${JSON.stringify(t.puts.slice(from))}`);
});

test('C. the person seeks to 0:05 during the hold: 0:05 is saved at once', async () => {
  const t = await playing();
  await emptied(t);
  await attached(t);
  const from = t.puts.length;
  const bar = seekBar(t);
  bar.value = 5; bar.emit('input'); bar.emit('change');
  await t.flush(); await t.advance(1000);
  assert.ok(t.puts.slice(from).some((x) => Math.abs(x.position - 5) <= 1), `0:05 saved: ${JSON.stringify(t.puts.slice(from))}`);
});

test('D. Start over during the hold (the seek bar to 0:00): 0:00 is saved', async () => {
  const t = await playing();
  await emptied(t);
  await attached(t);
  const from = t.puts.length;
  const bar = seekBar(t);
  bar.value = 0; bar.emit('input'); bar.emit('change');
  await t.flush(); await t.advance(1000);
  assert.ok(t.puts.slice(from).some((x) => x.position < 1), `0:00 saved: ${JSON.stringify(t.puts.slice(from))}`);
});

test('E. the element never comes back: the stall watchdog loads again at the place, never at 0:00', async () => {
  const t = await playing();
  t.video().play = () => Promise.resolve(); // nothing plays
  const from = t.puts.length;
  await emptied(t);
  await t.advance(30000);
  const loads = t.requests.slice(1);
  assert.ok(loads.length >= 1, 'it loads again');
  for (const r of loads) assert.ok(t.start(r) >= SPOT - 1, `a load at the place, not 0:00: ${t.start(r)}`);
  assert.deepEqual(below(t, from), [], `no save below the place: ${JSON.stringify(t.puts.slice(from))}`);
});

test('F. a finished copy with the engine gone: the emptied element waiting at 0:00 loads again at the place, never "damaged at 0:00"', async () => {
  const t = await playing({ mode: 'remux', duration: 5400 });
  for (let i = 0; i < 6; i++) t.client().fire(t.Hls.Events.FRAG_LOADED, { frag: { start: 4 * i + 4, duration: 4, sn: i + 1 } });
  await t.flush();
  const from = t.puts.length, v = t.video();
  v.play = () => Promise.resolve(); // nothing plays: the engine is away
  t.client().raise(ENDED());
  await t.flush();
  Object.assign(v, { paused: false, currentTime: 0, readyState: 0, duration: NaN, buffered: { length: 0 } }); // waiting, emptied
  v.emit('emptied'); v.emit('waiting');
  await t.flush();
  let words = '';
  t.watchNote(() => { words += ` ${t.all()}`; });
  await t.advance(20000);
  assert.doesNotMatch(words, /damaged/, `no damage words: ${words}`);
  const loads = t.requests.slice(1);
  assert.ok(loads.length >= 1, 'it loads again');
  for (const r of loads) assert.ok(t.start(r) >= SPOT - 1, `a load at the place, not 0:00: ${t.start(r)}`);
  assert.deepEqual(below(t, from), [], `no save below the place: ${JSON.stringify(t.puts.slice(from))}`);
});
