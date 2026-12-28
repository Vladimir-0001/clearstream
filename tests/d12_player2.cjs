'use strict';
// Day 12, player 2 (docs/IOS-PLAYBACK.md "Day 12: player 2"). The real openPlayer in the shared harness.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d12_player2.cjs
// U1  U12-2: on a link measured under half of what the NAS's lower quality carries (~1.17 Mbit/s), Auto doesn't step
//     down (a converted film) or ask (a copied film): the slow words say why. A link that half or more still steps or
//     asks; the viewer's own Lower is theirs
// C2  U12-6: the too-many-screens card asks the NAS again while it shows, and takes the quiet words when they come;
//     it stops asking when the card goes. The "started N s ago" of the note after Play here instead is a clock time,
//     as the card's
// R3  P0 next step 2: after a mid-film restart (the stream was lost), the new stream plays once it holds two fragments
//     or 4 s, not on its first one (the sandbox: one 2 s fragment, then a 1.8 s stall), under the held frame
// L4  P0 next step 6: a seek that reloads elsewhere keeps the picture hidden (the scrub frame or black over it) until
//     the new stream shows the spot, so its keyframe up to a fragment back never flashes
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const answering = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`,
  start: +/start=([\d.]+)/.exec(r.path)[1], timeline: 'event' });
const low = (r) => /[?&]quality=low(&|$)/.test(r.path);
const NBSP = String.fromCharCode(0xa0), WJ = String.fromCharCode(0x2060); // mbps(): "1.2 Mbit/s" with a no-break space and a word joiner
const NO_HELP = `A lower quality needs about 1.2${NBSP}Mbit/${WJ}s, so it would keep stopping too.`;

// ---------- U1: no step down that can't help

// A film from 10:00, playing, with the stall watchdog: `mode` transcode (the NAS converts it: one-step Lower) or remux
// (it copies it: Lower asks first). Every low ask is granted.
async function film(mode) {
  const t = harness.player({ watchdog: true, position: 600, limit: 7200, info: { mode },
    session: (r, i) => ({ ...answering(r, i), quality: low(r) ? 'low' : 'auto' }) });
  await t.open(); await t.answer(); await t.plays(0);
  return t;
}
// Every status line the player showed (setStatus writes #player-note).
function notes(t) {
  const seen = [];
  t.watchNote(() => { const s = t.note(); if (s && seen.at(-1) !== s) seen.push(s); }); // the facts after the calm sentence, as the tests read them
  return seen;
}

test('U1. a converted film on a 350 kbit/s link: no step down, and the slow words say why (before: 10–12 s of black)', async () => {
  const t = await film('transcode');
  const said = notes(t);
  const run = await t.stepDown({ kbps: 350, within: 240_000 });
  assert.equal(run.request, null, `before: a quality=low reload after ${run.seconds} s`);
  assert.equal(t.requests.length, 1, 'nothing restarted');
  assert.ok(!said.some((s) => /Switching to a lower quality/.test(s)), said.join(' | '));
  const why = said.filter((s) => s.includes(NO_HELP));
  assert.ok(why.length, `the reason said: ${said.join(' | ')}`);
  // Day 16, player 3: the second stop is now held (its first measured slow counts), so the reason may come with the
  // hold's words (docs/IOS-PLAYBACK.md "Day 16: player 3").
  // Day 19, player 3 (U19-4): the hold says the part on its way too ("The next part is N % in.").
  // Calm player (docs/CALM.md): the hold's "Building up N s…" (P85) moved from the sentence into these facts (Playback stats).
  assert.match(why[0], /^Your connection is slower than this film needs \(3\d0.kbit\/.s of 2\.2.Mbit\/.s\)\. (?:Building up \d+ s so it stops less often: \d+ s ready\. )?(?:Waiting for more… |The next part is \d+ % in\. )?A lower quality/);
  assert.ok(!said.slice(0, said.indexOf(why[0])).some((s) => s.includes(NO_HELP)) && said.some((s) => !s.includes(NO_HELP) && /slower than this film/.test(s)),
    'the first stops have the plain words: the reason comes when the step would have');
});

test('U1. a copied film on a 350 kbit/s link: no ask either (before: "Asking your NAS…" for a quality that can\'t help)', async () => {
  const t = await film('remux');
  const said = notes(t);
  const run = await t.stepDown({ kbps: 350, within: 240_000 });
  assert.equal(run.request, null, `before: a quality=low ask after ${run.seconds} s`);
  assert.ok(!said.some((s) => /Asking your NAS/.test(s)));
  assert.ok(said.some((s) => s.includes(NO_HELP)));
});

test('U1. guard: a link at half of the lower quality or more (800 kbit/s) still steps down, or asks first for a copy', async () => {
  const converted = await film('transcode');
  const run = await converted.stepDown({ kbps: 800, within: 240_000 });
  assert.ok(run.request, 'the converted film stepped down');
  assert.match(run.request.path, /only_low=true/, 'one step, asked while the film plays on (day 13, warmSwitch)');
  const copied = await film('remux');
  const ask = await copied.stepDown({ kbps: 800, within: 240_000 });
  assert.ok(ask.request, 'the copied film asked');
  assert.match(ask.request.path, /only_low=true/, 'the day-11 ask-first path');
});

test('U1. guard: the viewer\'s own Lower on a slow link is theirs: it loads the lower quality', async () => {
  const t = await film('transcode');
  await t.stepDown({ kbps: 350, within: 30_000 });
  await t.choose('Quality', 'Lower');
  assert.ok(low(t.requests.at(-1)), 'the pick reloads at the lower quality');
});

// ---------- C2: the screens card asks again while it shows; the note's clock time

// The first start answers 409 (the account's screen limit); /screens/taken answers `answers` in turn (the last one
// again after that). The clock moves to 03:13:20 UTC first, so times read "03:1x".
function refused(answers) {
  const t = harness.player({ limit: 30_000, session: (r, i) => (i === 0 ? Object.assign(new Error('Your account is already playing on 2 other screens.'), { status: 409 }) : answering(r, i)) });
  const base = t.ctx.api;
  t.asked = [];
  let n = 0;
  t.ctx.api = (url, opts = {}) => {
    if (url === '/api/media/screens/taken') { t.asked.push(t.now()); return Promise.resolve(answers[Math.min(n++, answers.length - 1)]); }
    return url === '/api/media/screens/take-back' ? Promise.resolve(null) : base(url, opts);
  };
  return t;
}
// Day 30: the expected clock time as the page's (the harness's pinned Date: en-US, UTC; fixed_locale.js) shows it
const PinnedDate = require('./fixed_locale.js').pinnedDate(Date);
const clock = (t, ago) => new PinnedDate(t.now() - ago * 1000).toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
const LIMIT = 'one account can play on 2 screens at once';
const PLAYING = "Your other screen (Chrome on Linux, playing Mr Halfway S2 · E2) took this screen's place 1 minute ago: " +
  `${LIMIT}. Play here instead to stop it there, or watch here once one of your screens stops.`;
const QUIET = "Your other screen (Chrome on Linux, was playing Mr Halfway S2 · E2) took this screen's place 1 minute ago: " +
  `${LIMIT}. Your NAS hasn't heard from it for 30 s. Play here instead to watch here.`;

test('C2. a card already showing asks the NAS again, and the quiet words replace "playing… stop it there" (before: never)', async () => {
  const t = refused([{ text: PLAYING, holds: true, ago: 60 }, { text: PLAYING, holds: true, ago: 72 },
    { text: QUIET, holds: true, ago: 84, quiet: 30 }]);
  await t.advance(5 * 3600_000);
  await t.open(); await t.answer();
  const since = clock(t, 60);
  assert.match(t.card().text, /, playing Mr Halfway .* has had this screen's place since 03:12[^:]*: .* stop it there/);
  const card = t.alert().kids.find((k) => k.tag === 'p');
  const first = card.kids[0];
  await t.advance(12_000);
  assert.equal(t.asked.length, 2, 'asked again 12 s later');
  assert.equal(card.kids[0], first, 'the same words are not set again (the card is an alert)');
  await t.advance(12_000);
  assert.equal(t.asked.length, 3);
  assert.equal(t.card().text, `Your other screen (Chrome on Linux, was playing Mr Halfway S2 · E2) has had this screen's place since ${since}: ` +
    `${LIMIT}. Your NAS hasn't heard from it since ${clock(t, 30)}. Play here instead to watch here.`);
  assert.deepEqual(t.card().buttons, ['Play here instead', 'Close']);
});

test('C2. it stops asking when the card goes (closed), and an answer with no words keeps the card\'s', async () => {
  const t = refused([{ text: PLAYING, holds: true, ago: 60 }, { text: null }]);
  await t.advance(5 * 3600_000);
  await t.open(); await t.answer();
  const words = t.card().text;
  await t.advance(30_000);
  assert.equal(t.asked.length, 3);
  assert.equal(t.card().text, words, 'no words: the card keeps its own');
  t.dialog().close();
  await t.advance(60_000);
  assert.equal(t.asked.length, 3, 'no ask after the card went');
});

test('C2. guard: it stops once Play here instead started the film here (a new player)', async () => {
  const t = refused([{ text: PLAYING, holds: true, ago: 60 }]);
  await t.open(); await t.answer();
  const here = t.elements.find((e) => e.tag === 'button' && t.text(e) === 'Play here instead');
  here.attrs.onclick();
  await t.flush();
  const asked = t.asked.length;
  await t.advance(60_000);
  assert.equal(t.asked.length, asked, 'the new start asks nothing of the card');
});

// The start after Play here instead stops the other screen; its note named it with the server's relative words.
async function replacedNote(replaced) {
  const t = harness.player({ session: (r, i) => ({ ...answering(r, i), replaced }) });
  await t.advance(5 * 3600_000);
  await t.open(); await t.answer(); await t.plays(0);
  return t;
}
const NOTE = (when) => `Started here. Playback on your other screen (Chrome on Linux, ${when}) was stopped: ${LIMIT}.`;

test('C2. the note after Play here instead says when that screen started as a clock time, as the card does', async () => {
  let t = await replacedNote(NOTE('started 50 s ago'));
  assert.equal(t.note(), NOTE(`started at ${clock(t, 50)}`), 'before: "started 50 s ago"');
  assert.match(t.note(), /started at 03:12[^)]*\)/);
  t = await replacedNote(NOTE('started 12 minutes ago'));
  assert.equal(t.note(), NOTE(`started at ${clock(t, 750)}`), 'the middle of the server\'s rounded-down minute');
  t = await replacedNote(NOTE('signed in just now'));
  assert.equal(t.note(), NOTE(`signed in at ${clock(t, 0)}`));
});

test('C2. guard: hours, days and other words stay as the server wrote them', async () => {
  for (const words of [NOTE('started 3 hours ago'), NOTE('signed in 2 days ago'),
    `Started here. A film idle for 53 s on another of your screens was stopped: ${LIMIT}.`]) {
    const t = await replacedNote(words);
    assert.equal(t.note(), words);
  }
});

// ---------- R3: a restart mid-film plays once the new stream holds a little

// A converted film from 10:00 whose session is lost at 10:10 (hls.js's fatal fragment error; the NAS's /stats then
// says 404, as during a deploy's restart), reloaded by recover. Returns once the new session is answered and its
// hls.js made, with nothing of it loaded yet.
async function restarted({ paused = false } = {}) {
  const t = harness.player({ position: 600, info: { mode: 'transcode' },
    playlist: (url) => (/\/stats/.test(url) ? { ok: false, status: 404 } : { ok: true, status: 200 }) });
  await t.open(); await t.answer(); await t.plays(10);
  const v = t.video();
  if (paused) { v.pause(); v.emit('pause'); await t.flush(); }
  const first = t.client();
  first.raise({ type: 'networkError', details: 'fragLoadError', fatal: true, frag: { start: 30, duration: 2 }, response: { code: 404 } });
  await t.flush();
  for (let i = 0; i < 40 && t.client() === first; i++) await t.advance(250);
  assert.equal(t.requests.length, 2, 'one reload');
  assert.notEqual(t.client(), first, 'a new hls.js for the new session');
  Object.assign(v, { readyState: 4, seeking: false, currentTime: 0, buffered: { length: 0 } });
  return { t, v };
}
// hls.js's FRAG_LOADED for this load, at `start` (its timeline), as the element's buffer then reaches.
const fragIn = async (t, v, start, duration = 2) => {
  v.buffered = { length: 1, start: () => 0, end: () => start + duration };
  await t.fragLoaded(start, duration);
};

test('R3. after a restart mid-film the new stream plays once two fragments are in, not on its first (before: at once)', async () => {
  const { t, v } = await restarted();
  assert.equal(v.paused, true, 'before: el.play() at once, so the first 2 s fragment played and the stream stalled');
  await fragIn(t, v, 0);
  await t.advance(1000);
  assert.equal(v.paused, true, 'one fragment (2 s) is not enough');
  assert.equal(t.note(), 'Reconnecting…', 'the words already there stay, true: it is still getting the film back');
  await fragIn(t, v, 2);
  await t.advance(250);
  assert.equal(v.paused, false, 'two fragments in: it plays');
});

test('R3. one long fragment (4 s buffered) is enough, and a stream that brings nothing plays after 10 s, as before', async () => {
  let { t, v } = await restarted();
  await fragIn(t, v, 0, 4);
  await t.advance(250);
  assert.equal(v.paused, false, '4 s ahead');
  ({ t, v } = await restarted());
  await t.advance(9500);
  assert.equal(v.paused, true);
  await t.advance(750);
  assert.equal(v.paused, false, 'at most 10 s: a slow link plays what it has');
});

test('R3. guard: the viewer\'s Play meanwhile plays at once; a paused film\'s restart stays paused', async () => {
  let { t, v } = await restarted();
  const plays = [];
  const play = v.play.bind(v);
  v.play = () => { plays.push(t.now()); return play(); };
  v.play(); // the viewer's press
  await fragIn(t, v, 0); await fragIn(t, v, 2);
  await t.advance(1000);
  assert.equal(plays.length, 1, 'the wait ended with the viewer\'s play: no second play()');
  ({ t, v } = await restarted({ paused: true }));
  await fragIn(t, v, 0); await fragIn(t, v, 2);
  await t.advance(11_000);
  assert.equal(v.paused, true, 'nothing plays unasked');
});

test('R3. a seek elsewhere while playing waits for two fragments too (day 13: tests/d13_player.cjs R3)', async () => {
  const t = harness.player({ position: 600, info: { mode: 'transcode' } });
  await t.open(); await t.answer(); await t.plays(10);
  const v = t.video();
  const bar = t.elements.find((e) => e.tag === 'input' && e.attrs?.type === 'range');
  bar.value = 1500; bar.emit('input'); bar.emit('change'); await t.flush();
  await t.answer();
  assert.equal(v.paused, true, 'day 12: played at once, then stopped at 2.03 s');
  await fragIn(t, v, 0); await fragIn(t, v, 2);
  assert.equal(v.paused, false, 'two fragments in: it plays');
});

// ---------- L4: a reload elsewhere keeps the picture hidden until it shows the spot

function landingClass(v) {
  const on = new Set();
  v.classList = { add: (c) => on.add(c), remove: (c) => on.delete(c), toggle: (c, f) => ((f ?? !on.has(c)) ? on.add(c) : on.delete(c)), contains: (c) => on.has(c) };
  return on;
}
// A copied film playing at 10:10 (no scrub thumbnails), seeked to 25:00: the NAS's copy starts at the keyframe
// before (24:58.6), so hls.js places the element 1.4 s into the new stream.
async function seekedAway({ tiles = false } = {}) {
  const t = harness.player({ position: 600, info: { mode: 'remux' },
    session: (r, i) => ({ ...answering(r, i), start: i === 0 ? 600 : 1498.6 }) });
  if (tiles) {
    const api = t.ctx.api;
    t.ctx.api = (url, opts) => (url.endsWith('/trickplay.json') ? Promise.resolve({ interval: 10, width: 320, height: 180, columns: 5, rows: 5, count: 600,
      sheets: Array.from({ length: 24 }, (_, i) => `/s/${i}.jpg`) }) : api(url, opts));
  }
  await t.open(); await t.answer();
  const v = t.video();
  Object.assign(v, { videoWidth: 1920, videoHeight: 1080, readyState: 4, seeking: false });
  await t.plays(10);
  v.emit('loadeddata'); await t.flush();
  Object.assign(t.elements.find((e) => e.kids?.includes?.(v)), { clientWidth: 1280, clientHeight: 720 });
  const on = landingClass(v);
  const bar = t.elements.find((e) => e.tag === 'input' && e.attrs?.type === 'range');
  bar.value = 1500; bar.emit('input'); bar.emit('change'); await t.flush();
  await t.answer();
  const frame = t.elements.find((e) => e.attrs?.class === 'player-seekframe');
  return { t, v, on, frame };
}

test('L4. a seek elsewhere with no thumbnail: the new stream\'s keyframe never shows; the picture comes at the spot', async () => {
  const { t, v, on } = await seekedAway();
  assert.ok(on.has('is-landing'), 'before: the element showed whatever it decoded first');
  // The new stream's first frame: its keyframe at 24:58.6 (the element at 0), before hls.js's seek to 1.4 s.
  Object.assign(v, { readyState: 4, currentTime: 0, seeking: false });
  v.emit('loadeddata'); await t.flush();
  assert.ok(on.has('is-landing'), 'the keyframe 1.4 s before the spot stays hidden');
  Object.assign(v, { seeking: true }); v.emit('seeking'); await t.flush();
  v.emit('playing'); await t.flush();
  assert.ok(on.has('is-landing'), 'not while it seeks');
  Object.assign(v, { seeking: false, currentTime: 1.4 }); v.emit('seeked'); await t.flush();
  assert.ok(!on.has('is-landing'), 'at the spot: shown');
});

test('L4. with a thumbnail, the scrub frame stays until the spot (before: it went at loadeddata, over the keyframe)', async () => {
  const { t, v, on, frame } = await seekedAway({ tiles: true });
  assert.equal(frame.hidden, false, 'the scrub frame of 25:00');
  Object.assign(v, { readyState: 4, currentTime: 0, seeking: false });
  v.emit('loadeddata'); await t.flush();
  assert.equal(frame.hidden, false, 'before: hidden here, and the keyframe showed');
  assert.ok(on.has('is-landing'));
  Object.assign(v, { currentTime: 1.4 }); v.emit('timeupdate'); await t.flush();
  assert.equal(frame.hidden, true);
  assert.ok(!on.has('is-landing'));
});

test('L4. guard: a stream that never reaches the spot still shows 1.5 s after its first frame', async () => {
  const { t, v, on } = await seekedAway();
  Object.assign(v, { readyState: 4, currentTime: 0, seeking: false });
  v.emit('loadeddata'); await t.flush();
  await t.advance(1400);
  assert.ok(on.has('is-landing'));
  await t.advance(200);
  assert.ok(!on.has('is-landing'), 'never hidden for good');
});

test('L4. guard: a reload where the picture is (Lower on a converted film) keeps the held frame, never hidden', async () => {
  // Day 13: the NAS grants it (an answer without `quality: 'low'` is a refusal, which now leaves the film playing).
  const t = harness.player({ position: 600, info: { mode: 'transcode' }, session: (r, i) => ({ ...answering(r, i), quality: low(r) ? 'low' : 'auto' }) });
  t.Element.prototype.getContext = function getContext() { return { drawImage() {}, getImageData: () => ({ data: [1, 2, 3, 255] }) }; };
  await t.open(); await t.answer();
  const v = t.video();
  Object.assign(v, { videoWidth: 1920, videoHeight: 1080, readyState: 4, seeking: false });
  await t.plays(3);
  Object.assign(t.elements.find((e) => e.kids?.includes?.(v)), { clientWidth: 1280, clientHeight: 720 });
  const on = landingClass(v);
  await t.choose('Quality', 'Lower');
  await t.answer(); // day 13: the switch comes once the answer's stream holds the spot (warmSwitch)
  assert.ok(low(t.requests.at(-1)));
  assert.equal(t.elements.find((e) => e.attrs?.class === 'player-still').hidden, false, 'the frame on screen holds');
  assert.ok(!on.has('is-landing'), 'and the element isn\'t hidden under it');
});
