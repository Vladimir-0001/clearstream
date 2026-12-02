// Day 9, player follow-up team (docs/IOS-PLAYBACK.md "Day 9 follow-up: menus on phones, counting the wait, paused
// words, the audio track"). The real openPlayer in the shared harness (tests/player_harness.js).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d9_followup.cjs
// M1  U9-3: an open menu keeps the controls awake on a phone (no hover) until it is closed or a choice is made
// W2  U9-2: Auto's step down counts each wait whole on a measured slow link (short stops that come often), and still
//     never for a hidden page, a busy page, a pause or a dead link
// P3  U9-6: loading while paused keeps one line: "Loading ahead while paused" while it loads, then "Loaded N s ahead"
//     kept until play, with the drop said when the link died
// A4  U9-4: a soundtrack picked in an episode is kept for the show, by language and title, at Next and the next
//     viewing; an episode without it plays its own and says so
const { test } = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const buffered = (from, to) => ({ length: 1, start: () => from, end: () => to });
const low = (r) => /[?&]quality=low(&|$)/.test(r.path);
const audioOf = (r) => +/[?&]audio=(\d+)/.exec(r.path)[1];
const answering = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`,
  start: +/start=([\d.]+)/.exec(r.path)[1], timeline: 'event', quality: low(r) ? 'low' : 'auto' });

// ---------- M1: menus on a phone

// A phone: no hover (the harness has no matchMedia), and the controls' own 3 s sleep runs (hideChrome is not ignored).
// The stage's classes are kept so `is-active` (the controls shown) can be read.
async function phonePlayer() {
  const t = harness.player({ ignore: harness.IGNORED.filter((n) => n !== 'hideChrome'), info: { mode: 'transcode' },
    context: { onSteadyCard: () => false } });
  await t.open(); await t.answer(); await t.plays(0);
  const stage = t.elements.find((e) => e.kids?.includes(t.video()));
  const classes = new Set();
  stage.classList = { add: (...c) => c.forEach((x) => classes.add(x)), remove: (...c) => c.forEach((x) => classes.delete(x)),
    toggle: (c, on) => ((on ?? !classes.has(c)) ? classes.add(c) : classes.delete(c)), contains: (c) => classes.has(c) };
  t.awake = () => classes.has('is-active');
  t.button = (name) => t.elements.find((e) => e.tag === 'button' && e.attrs?.['aria-haspopup'] === 'menu'
    && String(e.attrs['aria-label'] ?? '').startsWith(name));
  // A tap on a control: the dialog's pointerdown (which wakes the controls), then the control's click.
  t.tap = async (node) => {
    t.dialog().emit('pointerdown', { target: node, pointerType: 'touch' });
    node.emit('click', { detail: 1 });
    await t.flush();
  };
  return t;
}

test('M1. mouse hovering the central transport keeps it awake; leaving lets it hide', async () => {
  const t = await phonePlayer();
  let hovered = true;
  t.ctx.matchMedia = () => ({ matches: true });
  const stage = t.elements.find(e => e.kids?.includes(t.video()));
  stage.parentNode = { closest: () => ({ querySelector: selector => hovered && selector.includes('.player-center:hover') ? stage : null }) };
  t.dialog().emit('pointermove', { target: stage, pointerType: 'mouse' });
  await t.advance(3100);
  assert.equal(t.awake(), true, 'the central button stays under the pointer');
  hovered = false;
  await t.advance(3100);
  assert.equal(t.awake(), false, 'leaving the controls restores normal auto-hide');
  assert.equal(t.video().paused, false, 'hovering never toggles playback');
});

test('M1. a phone: the Speed and Quality menus stay open, the controls with them, until a choice is made', async () => {
  const t = await phonePlayer();
  await t.tap(t.button('Playback speed'));
  assert.equal(t.menu('Playback speed').open, true);
  await t.advance(3100);
  assert.equal(t.menu('Playback speed').open, true, 'open after 3 s (before: the controls\' sleep closed it)');
  await t.advance(20_000);
  assert.equal(t.menu('Playback speed').open, true, 'and 20 s later, while someone reads it');
  assert.equal(t.awake(), true, 'the controls stay shown under it');
  // The choice closes the menu; the controls then sleep 3 s later, as before.
  t.menu('Playback speed').element.children.find((c) => c.textContent === '1.5x').emit('click', { detail: 1 });
  await t.flush();
  assert.equal(t.menu('Playback speed').open, false, 'a choice closes it');
  assert.equal(t.video().playbackRate, 1.5);
  await t.advance(3100);
  assert.equal(t.awake(), false, 'the controls sleep again 3 s after the choice');
  // Quality: the same, and closing it with its own button lets the controls sleep.
  await t.tap(t.button('Quality'));
  await t.advance(10_000);
  assert.equal(t.menu('Quality').open, true, 'the Quality menu too');
  await t.tap(t.button('Quality'));
  assert.equal(t.menu('Quality').open, false, 'its button closes it');
  await t.advance(3100);
  assert.equal(t.awake(), false, 'and the controls sleep 3 s later');
});

test('M1. guard: with no menu open the controls still sleep 3 s after a tap', async () => {
  const t = await phonePlayer();
  await t.tap(t.button('Playback speed'));
  await t.tap(t.button('Playback speed')); // opened and closed again
  assert.equal(t.awake(), true);
  await t.advance(2900);
  assert.equal(t.awake(), true);
  await t.advance(300);
  assert.equal(t.awake(), false);
});

// ---------- W2: counting the wait

// A converted film from 10:00 over hls.js, Auto (tests/d9_player.cjs's slowPlayer, with the harness's own clock).
async function autoPlayer() {
  const t = harness.player({ watchdog: true, position: 600, session: answering, info: { mode: 'transcode' }, limit: 7200 });
  await t.open(); await t.answer(); await t.plays(0);
  return t;
}
// hls.js as it is: it loads 2 s fragments back to back while the film plays (up to its 30 s buffer), and the picture
// plays what is buffered and waits when it runs out (`waiting`, then `playing` when the next fragment lands). For
// `seconds`, or until Auto asks for the lower quality; `ahead`: seconds already buffered at the start. Returns that
// ask, the stops' lengths (s, the one it asked in included) and the time taken.
async function streams(t, { kbps, bytes, seconds, from = 0, ahead = 0 }) {
  const v = t.video(), end = t.now() + seconds * 1000, asked = t.requests.length, began = t.now();
  let to = from + ahead, at = from, current = null, waiting = false, since = 0;
  const stops = [];
  const ask = () => t.requests.slice(asked).find(low) ?? null;
  v.readyState = 4;
  v.buffered = buffered(0, to);
  while (t.now() < end && !ask()) {
    if (current?.state === 'loaded') { to += 2; v.buffered = buffered(0, to); current = null; }
    if (!current && to - at < 30) current = t.fragment({ start: to, duration: 2, bytes, kbps, headersMs: 200 });
    if (at + 0.25 <= to) {
      if (waiting) { waiting = false; stops.push((t.now() - since) / 1000); v.readyState = 4; v.emit('playing'); }
      at += 0.25; v.currentTime = at; v.emit('timeupdate');
    } else if (!waiting) {
      waiting = true; since = t.now(); v.readyState = 2; v.emit('waiting');
    }
    await t.advance(250, { answer: false });
  }
  if (waiting) stops.push((t.now() - since) / 1000);
  return { request: ask(), stops, seconds: (t.now() - began) / 1000, at };
}

test('W2. 700 kbit/s against a 2.2 Mbit/s film, stops of about 5 s while hls.js loads on: Auto steps down at 15 s of them', async () => {
  // Day 12, player 2 (U12-2): was 350 kbit/s against 1.1 Mbit/s, the same stops; under ~585 kbit/s Auto no longer steps down.
  // ut9/slow350-nogpu.txt: 30 s from the buffer, then 4–6 s stops; no step down in 80 s, each stop counting ~2 s.
  const t = await autoPlayer();
  const run = await streams(t, { kbps: 700, bytes: 550_000, seconds: 180, ahead: 30 });
  const stopped = run.stops.reduce((n, s) => n + s, 0);
  const list = run.stops.map((s) => s.toFixed(1)).join(', ');
  assert.ok(run.request, `a step down (stops: ${list})`);
  assert.ok(run.stops.slice(0, -1).every((s) => s < 6), `short stops only: ${list}`);
  // Measured: stops of 0.75, 4.75, 4.75, 4.75 s, then the ask 2 s into the next (a stop under 1.5 s counts nothing).
  assert.ok(stopped <= 20, `at about 15 s of waiting: ${stopped.toFixed(1)} s in ${run.stops.length} stops (before: 37 s in 9)`);
  assert.equal(t.start(run.request), 600 + run.at, 'where the picture waits');
  assert.equal(t.note(), 'Your connection is slow. Switching to a lower quality…');
});

test('W2. the tools team\'s model, 1200 kbit/s against 2.2 Mbit/s (3.9 s stops): Auto steps down within a minute', async () => {
  const t = await autoPlayer();
  const r = await t.stepDown({ kbps: 1200, within: 300_000 });
  assert.ok(r.request, `a step down (before: none in 300 s, docs/SANDBOX.md "Day 9: the harness")`);
  assert.ok(r.seconds <= 60, `within ${r.seconds} s, after ${r.fragments} fragments`);
});

test('W2. guards: a hidden page, a busy page, a pause in a wait, a dead link count nothing; then the same link steps down', async () => {
  // Hidden: the same short stops for 2 minutes, nothing. Shown again: it counts afresh, and steps down.
  const hidden = await autoPlayer();
  hidden.document.hidden = true;
  assert.equal((await hidden.stepDown({ kbps: 1200, within: 120_000 })).request, null, 'a hidden page never steps down');
  hidden.document.hidden = false;
  const shown = await hidden.stepDown({ kbps: 1200, from: 300, within: 120_000 });
  assert.ok(shown.request && shown.seconds <= 60, 'shown again, the waits count');
  // Busy: one late watchdog tick. Day 10 follow-up (U10-3, docs/IOS-PLAYBACK.md "Day 10 follow-up"): what was measured
  // up to it doesn't count, and the step waits for the link measured afresh (3 fragments asked after it), no longer
  // for a whole minute.
  const busy = await autoPlayer();
  await busy.advance(2000);
  busy.timers.find((x) => x.every && x.fn.toString().includes('stuckSince')).due += 3000;
  const held = await busy.stepDown({ kbps: 1200, within: 15_000 });
  assert.equal(held.request, null, 'not on what was measured up to the late tick');
  const after = await busy.stepDown({ kbps: 1200, from: held.at, within: 120_000 });
  assert.ok(after.request, 'then it steps down');
  assert.ok(held.seconds + after.seconds < 55, `before a minute is up (${held.seconds + after.seconds} s)`);
  // A pause in a wait: the paused 40 s are not waiting.
  const paused = await autoPlayer();
  const first = await paused.stepDown({ kbps: 1200, within: 8_000 }); // about 7 s of short stops counted
  assert.equal(first.request, null);
  const v = paused.video();
  paused.fragment({ start: first.at, duration: 2, bytes: 550_000, kbps: 1200, headersMs: 200 });
  await paused.waits(first.at);
  await paused.advance(2000);
  v.paused = true; v.emit('pause');
  await paused.advance(40_000);
  v.paused = false; v.emit('play');
  await paused.advance(2000);
  assert.equal(paused.requests.filter(low).length, 0, 'a pause in a wait is not waiting');
  // A dead link mid-wait: a stop of 4 s on the slow link, then its fragment stops arriving for 40 s. The span ends at
  // the first look that measures no slow link (no bytes for 6 s), so the wait counts about 10 s, never 44.
  const dead = await autoPlayer();
  const before = await dead.stepDown({ kbps: 1200, within: 4_000 });
  assert.equal(before.request, null);
  dead.fragment({ start: before.at, duration: 2, bytes: 550_000, kbps: 1200, headersMs: 200, stallAt: 100_000 });
  await dead.waits(before.at);
  await dead.advance(40_000);
  assert.equal(dead.requests.filter(low).length, 0, 'a dead link is no slow link');
});

// ---------- P3: the words while paused

// A converted film from 10:00 over hls.js (the harness's stopLoad/startLoad model): two 2 s fragments at 400 kbit/s
// measure the link, then the picture waits for the third and the viewer pauses there.
async function pausedPlayer() {
  const t = harness.player({ watchdog: true, position: 600, session: answering, info: { mode: 'transcode' } });
  await t.open(); await t.answer(); await t.plays(0);
  const to = await t.loadAhead(0, 24, { kbps: 400 });
  await t.waits(to);
  const v = t.video();
  v.paused = true; v.emit('pause');
  await t.flush();
  // Every write of the status slot, in order.
  const node = t.$('#player-note'), base = node.replaceChildren;
  t.said = [];
  node.replaceChildren = function (...kids) { base.apply(this, kids); t.said.push(t.note()); };
  return { t, to };
}
// hls.js loads on while paused: 2 s fragments one after another at `kbps`, `gapMs` idle between two (hls.js's own
// pause between fragments), until stopLoad; from `dieAt` (ms of the clock) the link dies (the next fragment's body
// stops after 20 kB). Returns where the buffer reached.
async function loadsPaused(t, from, seconds, { kbps = 400, gapMs = 0, dieAt = Infinity } = {}) {
  const v = t.video(), c = t.client(), end = t.now() + seconds * 1000;
  let to = from, current = null, idleUntil = 0;
  while (t.now() < end) {
    if (current?.state === 'loaded') { to += 2; v.buffered = buffered(0, to); current = null; idleUntil = t.now() + gapMs; }
    if (!c.loads.stopped && !current && t.now() >= idleUntil) {
      current = t.fragment({ start: to, duration: 2, bytes: 550_000, headersMs: 200, kbps, ...(t.now() >= dieAt ? { stallAt: 20_000 } : {}) });
    }
    await t.advance(250);
  }
  return to;
}
const LOADING = /^Loading ahead while paused(?:…|: (\d+) s ready)$/; // day 17, player words (U17-6): no number under 5 s; was /^Loading ahead while paused: (\d+) s ready$/;

test('P3. 400 kbit/s with hls.js\'s pause between fragments: one line that only counts up while it loads', async () => {
  const { t, to } = await pausedPlayer();
  // 5.5 s idle after each fragment: a look in the gap sees nothing new (ut9/pause400.txt), never two in a row.
  await loadsPaused(t, to, 60, { gapMs: 5500 });
  assert.equal(t.client().loads.stops, 0, 'still loading');
  const said = t.said.filter(Boolean);
  assert.ok(said.length >= 2, said.join(' | '));
  assert.ok(said.every((w) => LOADING.test(w)), `only "Loading ahead while paused" while it loads (before: "Loaded 4 s ahead" between): ${said.join(' | ')}`);
  const counts = said.map((w) => +(LOADING.exec(w)[1] ?? 0)); // day 17, player words: "…" (no number) is under 5 s
  assert.deepEqual(counts, [...counts].sort((a, b) => a - b), 'never down');
});

test('P3. the link dies while paused: "Loaded N s ahead" and the drop, kept until play', async () => {
  const { t, to } = await pausedPlayer();
  await loadsPaused(t, to, 40);
  assert.match(t.note(), LOADING);
  await loadsPaused(t, to + 6, 20, { dieAt: t.now() });
  assert.equal(t.client().loads.stops, 1, 'nothing more came: it stopped');
  const words = /^Loaded (\d+) s ahead\. The connection dropped; it will load again when you press play\.$/.exec(t.note()); // day 9 review (web, 4c)
  assert.ok(words, `what it loaded, and the drop (before: blank): "${t.note()}"`);
  assert.ok(+words[1] >= 6, words[1]);
  const kept = t.note();
  await t.advance(60_000);
  assert.equal(t.note(), kept, 'kept while paused');
  const v = t.video();
  v.paused = false; v.emit('play');
  await t.flush();
  assert.equal(t.note(), '', 'gone on play');
  assert.equal(t.client().loads.starts, 1, 'loading again');
});

test('P3. guards: full on a link that keeps delivering says "Loaded 29 s ahead", no drop; hls.js idle claims no drop', async () => {
  const { t } = await pausedPlayer();
  await loadsPaused(t, 0, 8);
  const full = Math.floor(t.client().config.maxBufferLength) - 1; // hls.js's cap (day 23: the desktop's, set by the film's rate)
  t.video().buffered = buffered(0, t.video().currentTime + full); // as if hls.js had loaded up to its cap meanwhile
  await loadsPaused(t, 100, 6);
  assert.equal(t.client().loads.stops, 1);
  assert.equal(t.note(), `Loaded ${full} s ahead`);
  await t.advance(30_000);
  assert.equal(t.note(), `Loaded ${full} s ahead`, 'kept');
  const idle = (await pausedPlayer()).t;
  await loadsPaused(idle, 0, 8);
  const at = idle.video().currentTime;
  await loadsPaused(idle, at + 4, 20, { gapMs: 60_000 }); // the fragment on its way lands, then hls.js asks for nothing
  assert.equal(idle.client().loads.stops, 1);
  assert.match(idle.note(), /^Loaded \d+ s ahead$/, 'nothing on its way: no drop claimed');
});

// ---------- A4: the soundtrack kept for the show

const TRACKS = [
  { codec: 'aac', channels: 2, language: 'eng', title: 'English', default: true },
  { codec: 'aac', channels: 2, language: 'spa', title: 'Español', default: false },
];
const SHOW = { title: 'Mr Halfway', id: 'tt8100001', kind: 'series', episodes: [] };
// The show's player (nextEpisodeAfter lives outside the openPlayer slice; Next itself is not what these tests drive).
const showPlayer = () => harness.player({ info: { mode: 'remux', audio: TRACKS }, context: { nextEpisodeAfter: () => null } });
// Episode `episode` of the show (season 2), opened as Next or the show page opens it (pressPlay: the show is known),
// with these tracks; the player asks for its session. Returns that ask.
async function episode(t, episode, tracks, { series = { title: SHOW, season: 2, episode }, known = null } = {}) {
  t.info.audio = tracks;
  const asked = t.requests.length;
  t.ctx.openPlayer({ id: 1, title: `Mr Halfway S02E0${episode}`, kind: 'video', mtime: 1 }, null, series, { known });
  await t.flush();
  return t.requests[asked];
}

test('A4. Spanish picked in S2E1 plays at Next, in S2E3 at the next viewing, and in an episode whose tracks are in another order', async () => {
  const t = showPlayer();
  assert.equal(audioOf(await episode(t, 1, TRACKS)), 0, 'English, the file\'s default');
  await t.answer(); await t.plays(0);
  await t.choose('Audio track', 'Spanish · Stereo');
  assert.equal(audioOf(t.requests.at(-1)), 1, 'Spanish now');
  // Next (pressPlay opens S2E2 with the show).
  const next = await episode(t, 2, TRACKS);
  assert.equal(audioOf(next), 1, 'Next asks for Spanish (before: audio=0)');
  await t.answer(); await t.plays(0);
  assert.equal(t.elements.filter((e) => /^Audio track:/.test(e.attrs?.['aria-label'] ?? '')).at(-1).attrs['aria-label'], 'Audio track: Spanish · Stereo');
  // Continue watching, later (its heading is /display's: kind series), an episode that lists Spanish first.
  const swapped = [{ ...TRACKS[1] }, { ...TRACKS[0] }];
  const later = await episode(t, 3, swapped, { series: null, known: { kind: 'series', title: 'Mr Halfway', subtitle: 'S2 · E3' } });
  assert.equal(audioOf(later), 0, 'by language and title, not position: Spanish is track 0 here');
  // The library's Next of a show the catalog doesn't know (known: the show's name, "S2 · E4").
  const library = await episode(t, 4, [TRACKS[0], { ...TRACKS[1], title: null }], { series: null, known: { title: 'Mr Halfway', subtitle: 'S2 · E4' } });
  assert.equal(audioOf(library), 1, 'the same language with no title still counts');
});

test('A4. an episode without Spanish plays English and says so; the pick stays for the show; other shows and films keep their own', async () => {
  const t = showPlayer();
  await episode(t, 1, TRACKS);
  await t.answer(); await t.plays(0);
  await t.choose('Audio track', 'Spanish · Stereo');
  const english = [TRACKS[0], { ...TRACKS[0], language: 'eng', title: 'Commentary', default: false }];
  const missing = await episode(t, 2, english);
  assert.equal(audioOf(missing), 0, 'its own default, never the commentary');
  await t.answer();
  const v = t.elements.filter((e) => e.tag === 'video' && e.attrs.preload === 'auto').at(-1); // this player's picture
  v.paused = false; v.emit('playing'); v.emit('timeupdate');
  await t.flush();
  assert.equal(t.note(), 'This episode has no Spanish audio track. Playing English.');
  await t.advance(11_000);
  assert.equal(t.note(), '', 'for a few seconds');
  // A track with no language tag may be the Spanish one: its own default, and no claim (the apps' guard).
  const untagged = await episode(t, 2, [TRACKS[0], { codec: 'aac', channels: 2, default: false }]);
  assert.equal(audioOf(untagged), 0);
  await t.answer();
  const u = t.elements.filter((e) => e.tag === 'video' && e.attrs.preload === 'auto').at(-1);
  u.paused = false; u.emit('playing'); u.emit('timeupdate');
  await t.flush();
  assert.doesNotMatch(t.note(), /has no Spanish/, 'an untagged track: no "no Spanish" claim');
  assert.equal(audioOf(await episode(t, 3, TRACKS)), 1, 'kept for the show: S2E3 has Spanish again');
  // Another show, a film: their own defaults.
  assert.equal(audioOf(await episode(t, 1, TRACKS, { series: { title: { ...SHOW, title: 'Another Show', id: 'tt1' }, season: 1, episode: 1 } })), 0);
  assert.equal(audioOf(await episode(t, 1, TRACKS, { series: null, known: { title: 'Some Film', subtitle: '2017' } })), 0);
  // Another account on this device.
  t.ctx.state.username = 'someone-else';
  assert.equal(audioOf(await episode(t, 2, TRACKS)), 0, 'per account');
});
