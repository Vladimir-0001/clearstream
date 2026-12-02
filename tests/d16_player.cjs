'use strict';
// Day 16, player (docs/IOS-PLAYBACK.md "Day 16: player"). The real openPlayer in the shared harness (tests/
// player_harness.js), on the virtual clock, with hls.js's fragment requests (t.fragment()) and an element whose
// play()/pause() fire their events as a browser's do (mediaEvents).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d16_player.cjs
// H1  (U15-5, the owner's P0) a link slower than the film: fewer, longer stops. A stop on a link measured slow is held
//     until a stretch is in (the buttons say "Pause", the words say why and how much is ready), then it plays on;
//     the viewer's Pause during it holds; Auto's step down still comes during it; a link that dies during it, or one
//     that keeps up, is not held; the save during the hold is the frame on screen (the hand-off's resume point)
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const range = (a, b) => ({ length: 1, start: () => a, end: () => b });
const low = (r) => /[?&]quality=low(&|$)/.test(r.path);
const SLOW = /^Your connection is slower than this film needs/;
const HOLD = /Building up (\d+) s so it stops less often: (\d+) s ready\./;
const playButton = (t) => t.elements.find((e) => e.tag === 'button' && /player-touch-hide/.test(e.attrs.class ?? ''));
const label = (t) => playButton(t).getAttribute('aria-label');
const press = async (t) => { playButton(t).emit('click', { detail: 1 }); await t.flush(); };

// A converted film (event HLS, desktop hls.js) at 10:00 with the stall watchdog. `convertible: false`: no lower quality,
// so the stops go on for as long as the test runs (as tests/d10_followup.cjs's F3). The saves are kept (`t.saves`).
async function slowPlayer(info = {}) {
  const t = harness.player({ watchdog: true, mediaEvents: true, position: 600, info: { mode: 'transcode', ...info }, limit: 7200,
    session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: +/start=([\d.]+)/.exec(r.path)[1], timeline: 'event',
      quality: low(r) ? 'low' : 'auto' }) });
  await t.open(); await t.answer();
  const api = t.ctx.api;
  t.saves = [];
  t.ctx.api = (url, opts = {}) => {
    if (opts.method === 'PUT' && /^\/api\/playback\//.test(url)) t.saves.push({ at: t.now(), ...(opts.json ?? {}) });
    return api(url, opts);
  };
  const v = t.video();
  v.readyState = 4; v.paused = false; v.emit('play'); v.emit('playing'); await t.flush();
  return t;
}

// hls.js as it is: 2 s fragments back to back over a link of `kbps`; the element plays what is buffered when it isn't
// paused, and a paused element stands still (the player's own hold pauses it). Day 16, player 3: the harness's shared
// model now (t.slowLink(), the same loop this file had), so tests/d16_player3.cjs runs the same link.
const streams = (t, opts) => t.slowLink(opts);

// ---------- H1 (U15-5): fewer, longer stops

test('H1. 350 kbit/s against a 1.1 Mbit/s film: a few long stops with stretches of ~12 s between (before: a 4 s stop every 2 s)', async () => {
  const t = await slowPlayer({ convertible: false });
  const run = await streams(t, { kbps: 350, bytes: 275_000, seconds: 150 });
  const stops = run.stops.slice(1); // the first one measures the link
  assert.ok(run.stops.length <= 7, `few stops in 150 s (before: ~25): ${run.stops.map((s) => s.toFixed(1)).join(', ')}`);
  assert.ok(stops.every((s) => s >= 10), `each stop builds a stretch: ${stops.map((s) => s.toFixed(1)).join(', ')}`);
  const stretches = run.plays.slice(2);
  assert.ok(stretches.length >= 2 && stretches.every((s) => s >= 8), `it plays on for 8 s or more each time: ${run.plays.map((s) => s.toFixed(1)).join(', ')}`);
  // The link carries a third of the film: about as much film is seen in the same time (nothing is lost by waiting).
  assert.ok(run.played >= 0.25 * run.seconds, `${run.played} s of film in ${run.seconds} s`);
});

test('H1. the held stop says why, with what is ready, and the buttons say "Pause" (it is playing as far as the viewer knows)', async () => {
  const t = await slowPlayer({ convertible: false });
  const seen = [];
  await streams(t, { kbps: 350, bytes: 275_000, seconds: 60, onTick: (u) => { if (HOLD.test(u.note())) seen.push({ note: u.note(), label: label(u), paused: u.video().paused }); } });
  assert.ok(seen.length > 0, 'the hold\'s words showed');
  for (const s of seen) {
    assert.match(s.note, SLOW, 'the slow words, with both speeds');
    assert.match(s.note, /\(\d+ kbit\/⁠s of 1\.1 Mbit\/⁠s\)/, `both speeds: ${s.note}`);
    assert.equal(s.label, 'Pause', 'the buttons: still playing as far as the viewer knows');
  }
  const [goal] = seen.map((s) => +HOLD.exec(s.note)[1]);
  assert.equal(goal, 8, '12 s of playing at a third of the film\'s rate needs 8 s in hand');
  const ready = seen.map((s) => +HOLD.exec(s.note)[2]);
  assert.ok(ready.at(-1) > ready[0], `what is ready moves: ${[...new Set(ready)].join(' → ')}`);
  assert.ok(seen.every((s) => s.paused), 'the element is held paused meanwhile');
});

test('H1. between held stops the words stay, without the wait, and never "Pause to let it load ahead" over a held stop', async () => {
  const t = await slowPlayer({ convertible: false });
  const run = await streams(t, { kbps: 350, bytes: 275_000, seconds: 90 });
  const first = run.notes.findIndex((n) => SLOW.test(n.note));
  const after = run.notes.slice(first);
  assert.ok(after.some((n) => HOLD.test(n.note)), 'held');
  assert.ok(after.some((n) => SLOW.test(n.note) && !HOLD.test(n.note) && !/Waiting for more/.test(n.note)), `while it plays: the slow words alone: ${after.map((n) => `${n.s}s "${n.note.slice(60, 120)}"`).join(' | ')}`);
  assert.ok(!after.some((n) => /Loading ahead while paused/.test(n.note)), 'the hold is no pause of the viewer\'s');
});

test('H1. the viewer\'s Pause during the held stop holds: it stays paused, the buttons say "Play", the hold\'s words go', async () => {
  const t = await slowPlayer({ convertible: false });
  await streams(t, { kbps: 350, bytes: 275_000, seconds: 60, until: (u) => HOLD.test(u.note()) });
  assert.match(t.note(), HOLD);
  await press(t);
  assert.equal(label(t), 'Play');
  const v = t.video();
  v.buffered = range(0, v.currentTime + 20); v.readyState = 4; v.emit('canplay');
  await t.advance(5000, { answer: false });
  assert.equal(v.paused, true, 'nothing plays unasked');
  assert.doesNotMatch(t.note(), HOLD, 'its words went');
  await press(t);
  assert.equal(v.paused, false, 'Play plays');
});

test('H1. where a lower quality helps (700 kbit/s against 2.2 Mbit/s), Auto\'s step down comes first, as before: no held stop before it', async () => {
  const t = await slowPlayer();
  const asked = t.requests.length;
  const run = await streams(t, { kbps: 700, bytes: 550_000, seconds: 120, until: (u) => u.requests.slice(asked).some(low) });
  assert.ok(t.requests.slice(asked).some(low), `a step down within 120 s (stops: ${run.stops.map((s) => s.toFixed(1)).join(', ')})`);
  assert.ok(run.seconds <= 60, `within a minute: ${run.seconds} s`);
  assert.ok(!run.notes.some((n) => HOLD.test(n.note)), 'no hold while the step down can still mend it');
});

test('H1. Lower picked during a held stop (350 kbit/s: Auto wouldn\'t step down): the switch\'s load plays; the hold was no pause of the viewer\'s', async () => {
  const t = await slowPlayer();
  const first = t.client();
  await streams(t, { kbps: 350, bytes: 275_000, seconds: 60, until: (u) => HOLD.test(u.note()) });
  assert.match(t.note(), HOLD, 'held (a lower quality wouldn\'t help at 350 kbit/s: Auto doesn\'t step down)');
  await t.choose('Quality', 'Lower');
  assert.ok(low(t.requests.at(-1)));
  await t.answer();
  let played = false;
  for (let s = 0; s < 25 && !played; s++) { await t.advance(1000, { answer: false }); played = t.client() !== first && !t.video().paused; }
  assert.ok(played, 'the lower quality loaded and plays, not held paused by the hold (playedPaused)');
});

test('H1. a link that dies during the held stop: it is let go within ~7 s (the stall rules take it from there), not held 30 s', async () => {
  const t = await slowPlayer({ convertible: false });
  let heldAt = null, letGo = null;
  await streams(t, { kbps: 350, bytes: 275_000, seconds: 70, dieAt: 30, onTick: (u) => {
    const s = (u.now() - (heldAt ?? u.now())) / 1000;
    if (heldAt === null && HOLD.test(u.note()) && u.elapsed() > 30_000) heldAt = u.now();
    if (heldAt !== null && letGo === null && !u.video().paused) letGo = s;
  } });
  assert.ok(heldAt !== null, 'held after the link died');
  assert.ok(letGo !== null && letGo <= 8, `let go after ${letGo} s`);
});

test('H1. guard: a link that keeps up (one short stop on a fast link) is not held', async () => {
  const t = await slowPlayer({ convertible: false });
  const run = await streams(t, { kbps: 4000, bytes: 275_000, seconds: 20, ahead: 0 });
  assert.ok(!run.notes.some((n) => HOLD.test(n.note)));
  assert.ok(run.stops.every((s) => s < 2), `short stops only: ${run.stops.join(', ')}`);
});

test('H1. hand-off: the point saved during a held stop is the frame on screen, never ahead of it (the next screen resumes there)', async () => {
  const t = await slowPlayer({ convertible: false });
  await streams(t, { kbps: 350, bytes: 275_000, seconds: 60, until: (u) => HOLD.test(u.note()) });
  const v = t.video(), shown = 600 + v.currentTime;
  await t.flush();
  const last = t.saves.at(-1);
  assert.ok(last, 'the hold\'s pause saved the point');
  assert.ok(Math.abs(last.position - shown) < 0.3, `saved ${last.position}, on screen ${shown}`);
  await t.advance(5000, { answer: false });
  assert.ok(t.saves.every((s) => s.position <= shown + 0.3), 'nothing saved past the frame while held');
});

// ---------- A1 (item 1c, U15-5's run q4): Auto picked on a link too slow for the film's own quality

// The viewer's Lower, played (the switch's load), then the lower quality over a link of `kbps` for `seconds`.
async function onLower(kbps, seconds) {
  const t = await slowPlayer();
  await t.choose('Quality', 'Lower');
  await t.answer(); // the lower quality's session
  await t.advance(1000, { answer: false }); // the switch (its fill finds nothing listed: at once)
  assert.ok(t.requests.some(low), 'Lower asked for the lower quality');
  const v = t.video();
  v.paused = false; v.readyState = 4; v.emit('playing'); await t.flush();
  await streams(t, { kbps, bytes: 275_000, seconds });
  return t;
}

test('A1. Auto picked while Lower plays on a 340 kbit/s link: the lower quality stays, no switch to the film\'s own (before: "Switching to the film’s own quality…", then 14 s stopped)', async () => {
  const t = await onLower(340, 40);
  const asked = t.requests.length;
  const menu = await t.choose('Quality', 'Auto');
  await t.advance(2000, { answer: false });
  assert.equal(t.requests.length, asked, 'no session of the film\'s own quality asked');
  assert.ok(menu.items.find((i) => i.label === 'Auto').checked, 'the menu shows Auto');
  const btn = t.elements.find((e) => e.tag === 'button' && String(e.attrs?.['aria-label'] ?? '').startsWith('Quality'));
  assert.equal(btn.getAttribute('aria-label'), 'Quality: Auto, playing lower for a slow connection');
  assert.doesNotMatch(t.note(), /film’s own quality…/);
});

test('A1. guard: Auto picked while Lower plays on a link that keeps up with it: the film\'s own quality is asked for, as before', async () => {
  const t = await onLower(4000, 20);
  const asked = t.requests.length;
  await t.choose('Quality', 'Auto');
  await t.flush();
  assert.equal(t.requests.length, asked + 1, 'the film\'s own quality asked for');
  assert.ok(!low(t.requests.at(-1)));
  assert.match(t.note(), /Switching to the film’s own quality…/);
});

// ---------- L1 (item 1b, U15-5's run q4): Lower on a slow link, the old stream's buffer kept

// tests/d15_gapless.cjs's fake NAS fetch (playlists as written, one-byte probes, fragments as bytes; `t.gate(url)` may
// hold a fragment) and the converted film playing at 10:03, with `ahead` s buffered past the playhead.
const sizeOf = (url) => 1000 + [...String(url)].reduce((n, c) => n + c.charCodeAt(0), 0);
const answerOf = (status, text = '', url = '') => ({ ok: status >= 200 && status < 300, status, headers: { get: () => null },
  text: async () => text, arrayBuffer: async () => new ArrayBuffer(sizeOf(url)) });
async function convertedSlow({ ahead = 14, kbps = 340 } = {}) {
  const nas = harness.fakeNas({ others: [] });
  const t = harness.player({ position: 600, info: { mode: 'transcode' }, nas });
  t.written = {};
  t.calls = [];
  t.ctx.fetch = async (url, opts = {}) => {
    const range = opts.headers?.Range ?? null;
    t.calls.push({ url, range, at: t.now(), signal: opts.signal ?? null });
    const id = /\/hls\/(s\d+)\//.exec(url)?.[1];
    if (/index\.m3u8/.test(url)) return answerOf(200, harness.playlists.event(t.written[id] ?? 600));
    if (/\/stats/.test(url)) return answerOf(200, '{}');
    if (range) return answerOf(206);
    const gate = await t.gate?.(url);
    return answerOf(typeof gate === 'number' ? gate : 200, '', url);
  };
  await t.open(); await t.answer();
  const v = t.video();
  Object.assign(v, { videoWidth: 1920, videoHeight: 1080, readyState: 4, seeking: false, buffered: range(0, 3 + ahead) });
  await t.plays(3);
  // The link as hls.js measured it on this stream: three 2 s fragments of 275 kB (1.1 Mbit/s of film) at `kbps`.
  const wire = (275_000 * 8) / kbps;
  for (let i = 0; i < 3; i++) {
    t.client().fire(t.Hls.Events.FRAG_LOADED, { frag: { start: 2 * i, duration: 2, sn: i, stats: { loaded: 275_000, loading: { start: 0, first: 100, end: 100 + wire } } } });
  }
  await t.flush();
  t.first = t.client();
  return t;
}
const playFor = async (t, ms, until = () => false) => {
  const v = t.video();
  for (let n = 0; n < ms / 10; n++) { v.currentTime += 0.01; const at = v.currentTime; await t.advance(10, { answer: false }); if (until()) return at; }
  return v.currentTime;
};
// Lower, granted; the new encoder has one fragment at first, so the fill looks again while the film plays on, until
// it holds the spot.
const lower = async (t) => {
  t.written.s1 = 2;
  await t.choose('Quality', 'Lower');
  assert.ok(low(t.requests.at(-1)));
  await t.answer();
  await playFor(t, 400);
  t.written.s1 = 600;
  await playFor(t, 400);
};
const segFetches = (t, id) => t.calls.filter((c) => !c.range && new RegExp(`/hls/${id}/seg`).test(c.url)).map((c) => c.url);

test('L1. Lower on a 340 kbit/s link with 14 s buffered: the old stream plays on to a fragment far enough ahead for its bytes, then switches there (before: at 2.5 s, its buffer thrown away, 8.8 s stopped)', async () => {
  const t = await convertedSlow();
  let release;
  t.gate = (url) => (/\/s1\/seg/.test(url) ? new Promise((r) => { release = r; }) : null);
  await lower(t);
  const asked = segFetches(t, 's1');
  assert.equal(asked.length, 1, `one fragment fetched: ${asked.join(', ')}`);
  const sn = +/seg(\d+)/.exec(asked[0])[1];
  const edge = 603 + 2 * sn - 3; // the new session starts at the ask's spot (603): fragment sn starts 2·sn s in
  assert.ok(2 * sn >= 9, `far enough ahead for ~2.3 Mbit at 340 kbit/s with margin (fragment ${sn}, ${2 * sn} s in)`);
  assert.ok(t.first.loads.stops >= 1, 'the old stream stopped loading (it would be thrown away at the switch)');
  await playFor(t, 3000);
  assert.equal(t.first.destroyed, false, 'no switch at GAPLESS_BYTES_MS: the old stream plays on (before: switched here)');
  release(); await t.flush();
  const at = await playFor(t, 12_000, () => t.first.destroyed);
  assert.equal(t.first.destroyed, true, 'switched');
  assert.ok(Math.abs(600 + at - (603 + 2 * sn)) < 0.06, `at the fragment's first frame (${(600 + at).toFixed(2)} vs ${603 + 2 * sn})`);
  assert.equal(t.client().config.startPosition.toFixed(2), (2 * sn + 0.01).toFixed(2), 'the new stream starts on that fragment');
  void edge;
});

test('L1. bytes that don\'t come by the edge: the switch comes there from where the film is, as before (no wait past the shared bound)', async () => {
  const t = await convertedSlow();
  t.gate = (url) => (/\/s1\/seg/.test(url) ? new Promise(() => {}) : null);
  const began = t.now();
  await lower(t);
  await playFor(t, 11_000, () => t.first.destroyed);
  assert.equal(t.first.destroyed, true, 'switched');
  assert.ok(t.now() - began <= 10_500 + 400, `within GAPLESS_BYTES_MS + GAPLESS_EDGE_MS and a look (${t.now() - began} ms)`);
});

test('L1. the switch dropped meanwhile (Auto picked back): the old stream loads on again', async () => {
  const t = await convertedSlow();
  t.gate = (url) => (/\/s1\/seg/.test(url) ? new Promise(() => {}) : null);
  await lower(t);
  assert.ok(t.first.loads.stops >= 1);
  const starts = t.first.loads.starts;
  await t.choose('Quality', 'Auto');
  await playFor(t, 1000);
  assert.equal(t.first.destroyed, false);
  assert.ok(t.first.loads.starts > starts, 'its loading started again');
});

test('L1. guard: a link that keeps up, or too little buffered to reach a far fragment: the day-15 edge (0.4–6.5 s ahead)', async () => {
  for (const opts of [{ kbps: 8000 }, { ahead: 4 }]) {
    const t = await convertedSlow(opts);
    await lower(t);
    const [first] = segFetches(t, 's1');
    const sn = +/seg(\d+)/.exec(first)[1];
    assert.ok(2 * sn - 0.4 <= 6.5 + 0.4, `${JSON.stringify(opts)}: fragment ${sn}`);
    assert.equal(t.first.loads.stops, 0, 'the old stream loads on');
  }
});

// ---------- S2 (U15-6, run c1): a paused reload during a seek's wait keeps the frame, not black

const bar = (t) => t.elements.find((e) => e.tag === 'input' && e.attrs?.type === 'range');
const seekTo = async (t, to) => { const b = bar(t); b.value = to; b.emit('input'); b.emit('change'); await t.flush(); };
const still = (t) => t.elements.find((e) => e.tag === 'canvas' && /player-still/.test(e.attrs.class ?? ''));
const seekFrame = (t) => t.elements.find((e) => /player-seekframe/.test(e.attrs?.class ?? ''));
// A converted film playing at 10:10 with 12 s buffered, a picture the page can draw, no thumbnails (trickplay.json
// still 202), and the element's classes kept (`is-landing` hides it). `poster`: the item has one.
async function drawable({ poster = false } = {}) {
  const nas = harness.fakeNas({ others: [] });
  const item = { id: 1, title: 'Sandbox Long MKV', kind: 'video', mtime: 7, has_poster: poster };
  const t = harness.player({ position: 600, info: { mode: 'transcode' }, watchdog: true, mediaEvents: true, nas, item });
  await t.open(); await t.answer();
  const v = t.video();
  Object.assign(v, { videoWidth: 1280, videoHeight: 720, readyState: 4, seeking: false, buffered: range(0, 12), seekable: range(0, 1100) });
  t.Element.prototype.getContext = function getContext() { return { drawImage() {}, getImageData: () => ({ data: [1, 2, 3, 255] }) }; };
  const stage = t.elements.find((e) => e.kids?.includes?.(v));
  Object.assign(stage, { clientWidth: 1280, clientHeight: 720 });
  const classes = new Set();
  v.classList = { add: (c) => classes.add(c), remove: (c) => classes.delete(c), toggle() {}, contains: (c) => classes.has(c) };
  t.landing = () => classes.has('is-landing');
  await t.fragLoaded(0, 6); await t.fragLoaded(6, 6);
  await t.plays(10);
  return { t, v };
}

test('S2. a far seek inside the session while the NAS hangs, Pause, then hls.js gives up: the reconnect\'s paused reload keeps the frame on screen until the new picture (before: 3.8 s of black)', async () => {
  const { t, v } = await drawable();
  await seekTo(t, 600 + 300);
  assert.equal(t.requests.length, 1, 'the element seeks in this session');
  assert.equal(still(t).hidden, false, 'the frame on screen is held as it was (the element shows the same frame while it seeks)');
  Object.assign(v, { seeking: true, readyState: 1 }); v.emit('seeking'); v.emit('waiting'); await t.flush();
  await t.advance(5000, { answer: false });
  playButton(t).emit('click', { detail: 1 }); await t.flush(); // the viewer's Pause
  assert.equal(v.paused, true);
  t.client().raise({ type: 'networkError', details: 'levelLoadTimeOut', fatal: true }); // hls.js gives up
  await t.advance(3000, { answer: false });
  assert.equal(t.requests.length, 2, 'the reconnect\'s new session, asked for');
  assert.equal(still(t).hidden, false, 'the frame stays over the reload (before: hidden, and the element hidden too: black)');
  assert.equal(t.landing(), false);
  await t.answer();
  Object.assign(v, { readyState: 1, seeking: true }); v.emit('loadedmetadata'); v.emit('seeking'); await t.flush();
  assert.equal(still(t).hidden, false, 'not yet: the new stream is placing itself');
  Object.assign(v, { readyState: 4, seeking: false }); v.emit('seeked'); v.emit('loadeddata'); await t.flush();
  assert.equal(still(t).hidden, true, 'the new stream\'s own frame, at the spot, replaces it');
  assert.equal(v.paused, true, 'nothing plays unasked');
});

test('S2. the seek lands: the held frame goes at `seeked` (the element shows the new spot)', async () => {
  const { t, v } = await drawable();
  await seekTo(t, 600 + 300);
  Object.assign(v, { seeking: true, readyState: 1 }); v.emit('seeking'); await t.flush();
  assert.equal(still(t).hidden, false);
  Object.assign(v, { seeking: false, readyState: 4, buffered: range(298, 306) }); v.emit('seeked'); await t.flush();
  assert.equal(still(t).hidden, true);
});

test('S2. guard: a seek inside the buffer lands at once and holds nothing', async () => {
  const { t } = await drawable();
  await seekTo(t, 600 + 11);
  assert.equal(still(t).hidden, true);
});

test('S2. a reload elsewhere with no scrub frame: the film\'s poster after 1 s, not black (and black without a poster, as before)', async () => {
  for (const poster of [true, false]) {
    const { t, v } = await drawable({ poster });
    v.readyState = 1; // the reload empties the element (the fake keeps its readyState across a load)
    await seekTo(t, 600 + 1200); // past what the session has written: a reload at the target
    await t.advance(500, { answer: false });
    assert.ok(t.requests.length >= 2 || t.pending().length >= 1, 'a reload');
    assert.equal(t.landing(), true, 'the element hidden until it shows the spot');
    assert.equal(seekFrame(t).hidden, true, 'not at once: a quick reload shows no other picture');
    await t.advance(700, { answer: false });
    if (poster) {
      assert.equal(seekFrame(t).hidden, false, 'the poster');
      assert.match(seekFrame(t).style.backgroundImage, /\/api\/media\/1\/poster\?v=7/);
      assert.equal(seekFrame(t).style.backgroundSize, 'contain');
      await t.answer();
      Object.assign(v, { readyState: 4, seeking: false, currentTime: 0.05 }); v.emit('loadeddata'); await t.flush();
      assert.equal(seekFrame(t).hidden, true, 'gone at the new stream\'s frame');
    } else {
      assert.equal(seekFrame(t).hidden, true, 'no poster: nothing else to show');
    }
  }
});

// ---------- T3 (U15-4): WebKit's Play waits for the start's seek; a mended seek is looked at once more

// A watch link opens paused at 8:20.24 in WebKit with hls.js (the iPhone app's shape: Apple's vendor, no native HLS):
// hls.js has its first fragments in and seeks the element to 0.051, still under way (day 15 player 2's `stuckStart`).
async function webkitStart({ buffered = range(0, 30), apple = true } = {}) {
  const nas = harness.fakeNas({ others: [] });
  const t = harness.player({ position: 500.24, info: { mode: 'transcode' }, watchdog: true, mediaEvents: true, nas,
    context: apple ? { navigator: { vendor: 'Apple Computer, Inc.', userAgent: 'WebKit test' } } : {} });
  t.Element.prototype.canPlayType = () => ''; // no native HLS: hls.js plays
  await t.open({ paused: true }); await t.answer();
  assert.ok(t.client(), 'hls.js');
  const v = t.video();
  Object.assign(v, { readyState: 1, seeking: true, currentTime: 0.051, buffered });
  v.emit('loadedmetadata'); v.emit('seeking'); await t.flush();
  return { t, v };
}
const lands = async (t, v) => { Object.assign(v, { seeking: false, readyState: 4 }); v.emit('seeked'); await t.flush(); };

test('T3. WebKit: Play pressed during the start\'s seek waits for its `seeked`, then plays (before: play() during the seek, which stuck 1 in 8)', async () => {
  const { t, v } = await webkitStart();
  let calls = 0;
  const play = v.play.bind(v);
  v.play = () => { calls++; return play(); };
  await press(t);
  assert.equal(calls, 0, 'no play() while the seek is under way');
  assert.equal(label(t), 'Pause', 'the buttons: the viewer\'s Play is taken');
  await t.advance(300, { answer: false });
  await lands(t, v);
  assert.equal(calls, 1, 'play() at `seeked`');
  assert.equal(v.paused, false);
});

test('T3. WebKit: Pause pressed while that Play waits: nothing plays when the seek lands', async () => {
  const { t, v } = await webkitStart();
  await press(t);
  await press(t);
  assert.equal(label(t), 'Play');
  await lands(t, v);
  await t.advance(2000, { answer: false });
  assert.equal(v.paused, true);
  // The same Pause, and the seek never lands: the load again at 8 s stays paused too (the watch link's wait is back).
  const u = await webkitStart();
  await press(u.t); await press(u.t);
  await u.t.advance(9000, { answer: false });
  assert.equal(u.t.requests.length, 2);
  await u.t.answer(); await u.t.advance(3000);
  assert.equal(u.v.paused, true, 'nothing plays unasked');
});

test('T3. WebKit: a start seek that never lands: nudged at 4 s, whose `seeked` plays; or started again at 8 s, playing (the viewer pressed Play)', async () => {
  const { t, v } = await webkitStart();
  await press(t);
  await t.advance(5000, { answer: false });
  assert.ok(Math.abs(v.currentTime - 0.151) < 1e-9, 'the nudge');
  await lands(t, v);
  assert.equal(v.paused, false, 'played at the nudge\'s `seeked`');
  const u = (await webkitStart()).t, w = u.video();
  await press(u);
  await u.advance(9000, { answer: false });
  assert.equal(u.requests.length, 2, 'the load again at 8 s');
  await u.answer(); await u.advance(500);
  assert.equal(w.paused, false, 'it plays: the viewer\'s Play, still waiting for `seeked`, is kept across the load again');
});

test('T3. guard: Chrome plays at once, as before; WebKit after the seek landed, at once too', async () => {
  const { t, v } = await webkitStart({ apple: false });
  await press(t);
  assert.equal(v.paused, false);
  const w = await webkitStart();
  await lands(w.t, w.v);
  await press(w.t);
  assert.equal(w.v.paused, false);
});

test('T3. a mended seek whose picture doesn\'t move after `playing`: nudged once more 1 s later (before: held 4 s until the frozen-picture nudge)', async () => {
  const { t, v } = await webkitStart();
  await press(t);
  await t.advance(5000, { answer: false }); // the nudge
  Object.assign(v, { seeking: false, readyState: 4 }); v.emit('seeked'); await t.flush(); // plays (`playing` from play())
  const at = v.currentTime;
  await t.advance(1100, { answer: false });
  assert.ok(Math.abs(v.currentTime - (at + 0.1)) < 1e-9, `nudged again (${at} → ${v.currentTime})`);
  // A picture that moves is left alone.
  const w = await webkitStart();
  await press(w.t);
  await w.t.advance(5000, { answer: false });
  Object.assign(w.v, { seeking: false, readyState: 4 }); w.v.emit('seeked'); await w.t.flush();
  w.v.currentTime += 0.5;
  const moved = w.v.currentTime;
  await w.t.advance(1100, { answer: false });
  assert.equal(w.v.currentTime, moved);
});
