// The calm player (docs/CALM.md): on a normal start the status line is out of sight (still read out by screen readers)
// and one word sits under the spinner, "Starting" or "Slow connection"; a line shows only when something is wrong; the
// numbers behind a stall go to Playback stats' "Waiting" row instead of a Details button.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/calm_player_status.cjs
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const harness = require('./player_harness.js');

const read = (f) => fs.readFileSync(path.join(__dirname, '..', f), 'utf8');
const app = read('app/static/app.js'), css = read('app/static/styles.css'), page = read('app/static/index.html');
const word = (t) => t.elements.find((e) => (e.attrs?.class ?? '') === 'player-word' && !e.removed);

test('a normal start: the line is out of sight but still read out, and the one word under the spinner is "Starting"', async () => {
  const t = harness.player({ recordClasses: true });
  await t.open();
  assert.equal(t.say(), 'Preparing playback…', 'the words are still there for a screen reader');
  assert.equal(t.quiet(), true, 'no sentence on screen');
  assert.equal(t.word(), 'Starting');
  assert.equal(word(t).getAttribute('aria-hidden'), 'true', 'the status line already says it; the word is not read twice');
  assert.match(page, /<p id="player-note" class="player-note" aria-live="polite"><\/p>/, 'the line stays a live region');

  await t.answer();
  const v = t.video();
  v.readyState = 4; v.paused = false; v.emit('play'); v.emit('playing'); await t.flush();
  assert.equal(t.word(), '', 'playing: no word');
  assert.equal(t.quiet(), false);
});

test('a line measured slow: the word says "Slow connection" from 3 s (the line still says it in full, out of sight)', async () => {
  const t = harness.player({ recordClasses: true, info: { mode: 'direct', index_bytes: 4_202_323 }, ignore: harness.IGNORED.filter((n) => n !== 'slowStart') });
  vm.runInContext('if (typeof line === "object") { line.got = 250000; line.ms = 800; }', t.ctx); // 2.5 Mbit/s, as d29_slow_start
  await t.open();
  assert.equal(t.word(), 'Starting');
  await t.advance(3500, { answer: false });
  assert.equal(t.say(), 'Starting on a slow connection…');
  assert.equal(t.quiet(), true);
  assert.equal(t.word(), 'Slow connection');
});

test('something wrong while playing: the calm sentence shows, no word, and its numbers are kept for Playback stats', async () => {
  const low = (r) => /[?&]quality=low(&|$)/.test(r.path);
  const t = harness.player({ watchdog: true, mediaEvents: true, recordClasses: true, position: 600, info: { mode: 'transcode', convertible: false }, limit: 7200,
    session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: +/start=([\d.]+)/.exec(r.path)[1], timeline: 'event', quality: low(r) ? 'low' : 'auto' }) });
  await t.open(); await t.answer();
  const v = t.video();
  v.readyState = 4; v.paused = false; v.emit('play'); v.emit('playing'); await t.flush();
  let seen = null;
  await t.slowLink({ kbps: 350, bytes: 275_000, seconds: 60, onTick: (u) => { if (!seen && /slower than this film needs/.test(u.note())) seen = { ...u.noteParts(), word: u.word() }; } });
  assert.ok(seen, 'the slow-link words came');
  assert.equal(seen.quiet, false, 'something is wrong: the line shows');
  assert.match(seen.sentence, /^Slow connection — it’ll keep going in a moment\./);
  assert.ok(seen.factsHidden, 'no numbers on screen');
  assert.match(seen.more, /^Your connection is slower than this film needs/);
  assert.equal(seen.word, '', 'the word belongs to the start spinner only');
});

test('Playback stats carries the facts as "Waiting", right after "Why", and only while there are some', () => {
  const src = read('app/static/player-stats.js').replace('export default function statsRows', 'function statsRows');
  const ctx = vm.createContext({});
  vm.runInContext(`${src}; this.statsRows = statsRows;`, ctx);
  const el = { buffered: { length: 0 }, currentTime: 0, videoWidth: 0, paused: false, readyState: 4, playbackRate: 1, getVideoPlaybackQuality: () => null };
  const base = { $: () => ({ textContent: 'Film', src: '/static/app.js?v=1' }), item: { id: 1 }, info: { reason: 'Copied', audio: [] }, p: { mode: 'remux', audio: 0 },
    tally: { frags: [], server: null, error: [], stalls: 0, loads: 1 }, el, stage: { clientWidth: 390, clientHeight: 844 }, hlsClient: null, hlsSession: null, feed: null,
    total: () => 0, now: () => 0, qualityCan: () => false, inPip: () => false, canPip: () => false, hevc: false, nativeHls: false,
    mbps: (n) => `${n}`, fmtBytes: (n) => `${n}`, fmtClock: (n) => `${n}`, healthLine: () => '', STATS_MODES: {}, STATS_ENCODERS: {}, STATS_READY: [] };
  const labels = (rows) => rows.filter(Boolean).map((r) => r[0]);
  let rows = [];
  try { rows = ctx.statsRows({ ...base, waiting: 'Your connection is slower than this film needs (350 kbit/s of 1.1 Mbit/s)' }); } catch (e) { assert.fail(`statsRows threw: ${e.message}`); }
  const at = labels(rows).indexOf('Waiting');
  assert.equal(labels(rows)[at - 1], 'Why');
  assert.match(rows.filter(Boolean)[at][1], /slower than this film needs/);
  assert.ok(!labels(ctx.statsRows({ ...base, waiting: '' })).includes('Waiting'), 'nothing waiting: no row');
  assert.match(app, /statsRows = \(\) => formatStats\(\{[^}]*waiting: waitFacts/, 'the player hands its waiting facts in');
});

test('the loud lines stay loud: each start/reconnect line that is a problem matches LOUD, and the Details button is gone', () => {
  const loud = new RegExp(/const LOUD = \/(.+)\/;/.exec(app)[1]);
  for (const words of ['That copy won’t play. Getting a fresh one…', 'Playback stopped. Press Play to go on from 1:02.', 'Playing on another screen. Press Play to watch here.'])
    assert.ok(loud.test(words), words);
  for (const prefix of ['That copy won’t play', 'Your library couldn’t start the lower', 'Your library stopped preparing the lower', 'Playback stopped. Press Play'])
    assert.ok(app.includes(prefix), `LOUD names a real line: ${prefix}`);
  // "We're handling it" lines may be quiet: none of them is LOUD.
  for (const words of ['Reconnecting…', 'Loading this part again…', 'Still loading this part…', 'Loading…', 'Switching to a lower quality…'])
    assert.ok(!loud.test(words), `quiet: ${words}`);
  assert.match(app, /h\("a", \{ href: `\$\{direct\}\?download=1`, download: "" \}, "Download file"\)\], \{ loud: true \}\)/, 'Download file is an action: it shows');
  assert.ok(!/player-more/.test(app + css), 'no Details button');
});

test('the quiet line is hidden visually, never with display:none (screen readers still hear it); the word is Inter, small and grey', () => {
  const rule = (sel) => { const i = css.indexOf(`${sel} {`); assert.ok(i >= 0, sel); return css.slice(i, css.indexOf('}', i)); };
  const quiet = rule('.player-note.is-quiet');
  assert.match(quiet, /clip-path:\s*inset\(50%\)/);
  assert.doesNotMatch(quiet, /display:\s*none|visibility:\s*hidden/);
  const w = rule('.player-word');
  assert.doesNotMatch(w, /font-family/, 'inherits Inter');
  assert.match(w, /var\(--fs-sm\)/);
  assert.match(css, /\.player-stage\.is-loading:not\([^)]*\) \.player-word:not\(:empty\) \{\s*display:\s*block;\s*\}/);
});

// 12-27 (docs/CALM.md "Starting"): the person already pressed Play, so while it starts the centre is the ring alone
// (no big Play triangle that reads as "press again"), the buttons say Pause, and -10/+10 are out of sight.
const stageOf = (t) => t.elements.filter((e) => t.classesOf(e).includes('player-stage')).at(-1);
const playLabels = (t) => t.elements.filter((e) => e.tag === 'button' && /player-touch-hide|player-big/.test(e.attrs?.class ?? '')
  && /^(Play|Pause)$/.test(t.labelOf(e))).map((e) => t.labelOf(e));
const refuse = () => Promise.reject(Object.assign(new Error('The request is not allowed by the user agent.'), { name: 'NotAllowedError' }));

test('starting: the stage is is-starting, both play buttons say Pause, and the first frame ends it', async () => {
  const t = harness.player({ recordClasses: true });
  await t.open();
  assert.ok(t.classesOf(stageOf(t)).includes('is-starting'), t.classesOf(stageOf(t)).join(' '));
  assert.deepEqual([...new Set(playLabels(t))], ['Pause'], 'it follows what the person wants, not the paused flag');
  await t.answer();
  const v = t.video();
  v.readyState = 4; v.paused = false; v.emit('play'); v.emit('playing'); await t.flush();
  assert.ok(!t.classesOf(stageOf(t)).includes('is-starting'), 'playing: the start is over');
  assert.deepEqual([...new Set(playLabels(t))], ['Pause']);
});

test('starting, the browser refuses to play: the big Play comes back (a tap is really needed)', async () => {
  const t = harness.player({ recordClasses: true });
  await t.open();
  t.video().play = refuse;
  await t.answer(); await t.advance(500, { answer: false });
  const c = t.classesOf(stageOf(t));
  assert.ok(!c.includes('is-starting') && c.includes('is-paused'), c.join(' '));
  assert.ok(playLabels(t).includes('Play'), playLabels(t).join(', '));
});

test('starting, the person presses Pause: it holds paused and Play comes back; their Play starts again, spinner alone', async () => {
  const t = harness.player({ recordClasses: true, mediaEvents: true });
  await t.open();
  const big = t.elements.find((e) => e.tag === 'button' && /player-big/.test(e.attrs?.class ?? '') && t.labelOf(e) === 'Pause');
  assert.ok(big, 'the big button');
  big.emit('click'); await t.flush();
  await t.answer(); await t.advance(1500, { answer: false });
  const c = t.classesOf(stageOf(t));
  assert.ok(!c.includes('is-starting') && c.includes('is-paused'), c.join(' '));
  assert.ok(playLabels(t).every((l) => l === 'Play'), playLabels(t).join(', '));
  const v = t.video();
  assert.equal(v.paused, true, 'held');

  // Calm r2 (desk): Play again before the first frame. Before: the centre button and ±10 came back for the rest of
  // the load (no is-starting); now it is a start again: the spinner alone and the word "Starting".
  let plays = 0;
  const play = v.play;
  v.play = function () { plays++; return play.apply(this, arguments); };
  big.emit('click'); await t.flush(); await t.advance(500, { answer: false });
  const again = t.classesOf(stageOf(t));
  assert.ok(plays >= 1, 'play() called');
  assert.equal(v.paused, false, 'playing again');
  assert.ok(again.includes('is-starting') && !again.includes('is-paused'), again.join(' '));
  assert.equal(t.word(), 'Starting');

  // The first frame ends it as any start's does.
  v.readyState = 4; v.emit('playing'); await t.flush();
  assert.ok(!t.classesOf(stageOf(t)).includes('is-starting'), 'playing: the start is over');
});

test('a late start ("Still getting it ready…") stays the same quiet word in the same spot: "Still starting"', async () => {
  const t = harness.player({ watchdog: true, mediaEvents: true, recordClasses: true, position: 0, limit: 7200, info: { mode: 'remux', duration: 3000 } });
  await t.open();
  let seen = null;
  for (let i = 0; i < 90 && !seen; i++) {
    await t.advance(500, { answer: false });
    if (/Still getting it ready/.test(t.say())) seen = { quiet: t.quiet(), word: t.word() };
  }
  assert.ok(seen, 'the late words came');
  assert.equal(seen.quiet, true, 'no pill: the line stays out of sight (screen readers still hear it)');
  assert.equal(seen.word, 'Still starting');
});

test('the CSS: the centre is hidden while starting and loading, ±10 while starting, and four tools share one phone row', () => {
  assert.match(css, /\.player-stage\.is-starting\.is-loading:not\(\.is-error, \.is-audio\) \.player-center \{ visibility:hidden; \}/);
  assert.match(css, /\.player-stage\.is-starting:not\(\.is-error\) \.player-skip \{ visibility:hidden; \}/);
  assert.match(css, /\.player-options > \* \{ flex:1 0 22%; min-width:0; align-self:end; \}/, 'four at 22% fit one row');
  assert.match(css, /\.player-options:has\(> :nth-child\(5 of :not\(\[hidden\]\)\)\) > \* \{ flex-basis:30%; \}/, 'five or more wrap');
  assert.equal((app.match(/ player-skip"/g) || []).length, 4, 'the four skip buttons carry player-skip');
});

// Calm player, lead 12-27: a resumed start showed the dot at the far left (0:00) while it started, because the element
// reads 0:00 until a load has put the playhead in place. The bar and clock show the saved place from the first moment.
test('a resumed start: the seek bar shows the saved place (10:00) while it starts, not 0:00', async () => {
  const t = harness.player({ recordClasses: true, position: 600, info: { duration: 5844 } });
  await t.open();
  const bar = t.elements.find((e) => e.attrs?.['aria-label'] === 'Seek');
  assert.equal(t.word(), 'Starting', 'still starting: nothing has played yet');
  assert.equal(Number(bar.value), 600, 'the dot sits at the saved place');
  assert.equal(Number(bar.max), 5844);
});

// 12-27 (lead): a line that asks the person to do something stays on screen under calm. Paused, the session gone:
// "Playback stopped. Press Play to go on from 7:34." shows, and the note is not is-quiet (tests/d19_player.cjs T1).
const keepalives = (fn, ms) => ms === 30000 || fn.toString().includes('stuckSince') || fn.toString().includes('playing=1');
test('a line that asks for Play shows: paused with the session gone, "Playback stopped. Press Play…" is on screen', async () => {
  const { t, v } = await harness.greedyApp({ position: 454, intervals: keepalives, watchdog: false });
  v.paused = true; v.emit('pause'); await t.flush();
  t.nas.end('s0', 'delete');
  await t.advance(5 * 60_000);
  assert.equal(t.say(), 'Playback stopped. Press Play to go on from 7:34.');
  assert.equal(t.quiet(), false, 'it asks for a tap: never is-quiet');
});

// #1083 (two screens): paused, another screen of the account took the session; the phone says so and waits for Play.
// Its line asks for a tap, so it shows. Runs once #1083's ELSEWHERE_WORDS is in app.js (either landing order).
const fire = async (t, name) => { for (const fn of t.docListeners.get(name) || []) fn({}); await t.flush(); };
test('a line that asks for Play shows: another screen took the session, "Playing on another screen…" is on screen', { skip: !app.includes('ELSEWHERE_WORDS') && 'needs #1083 (two screens)' }, async () => {
  const SPOT = 554.8;
  const t = harness.player({ apple: true, recordClasses: true, position: SPOT, info: { mode: 'remux', audio: [{ codec: 'aac', channels: 6, default: true }] },
    session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8?playback_token=T${i}`, start: 0, timeline: 'vod' }) });
  t.Element.prototype.getContext = function getContext() { return { drawImage: () => {}, getImageData: () => ({ data: [1, 2, 3, 255] }) }; };
  t.ctx.fetch = async () => ({ ok: true, status: 200, headers: { get: () => null }, text: async () => '#EXTM3U\n' });
  await t.open(); await t.answer(); await t.plays(SPOT);
  const v = t.video();
  Object.assign(v, { videoWidth: 1920, videoHeight: 1080, readyState: 4, seeking: false });
  t.document.hidden = true; await fire(t, 'visibilitychange');
  await t.advance(600);
  v.pause(); v.emit('pause'); await t.flush(); // iOS's own pause
  t.ctx.fetch = async () => ({ ok: false, status: 404, headers: { get: (k) => (/x-clearstream-stopped/i.test(k) ? 'account' : null) }, text: async () => '' });
  await t.advance(60000);
  t.document.hidden = false; await fire(t, 'visibilitychange');
  await t.flush(); await t.advance(1000);
  assert.equal(t.say(), 'Playing on another screen. Press Play to watch here.');
  assert.equal(t.quiet(), false, 'it asks for a tap: never is-quiet');
});

// #1116 r1 (desk): a Play pressed after a Pause in the start that the browser then refuses (NotAllowedError) or
// that gives up (the press watch, #246) is a paused film: the stage leaves `is-starting` (±10 back, the buttons say
// Play), so one tap plays.
test('starting, Pause then a Play the browser refuses: paused, the buttons say Play, ±10 back, one tap tries again', async () => {
  const t = harness.player({ recordClasses: true, mediaEvents: true, intervals: (fn) => fn.toString().includes('pressWatch !== w') });
  const proto = t.Element.prototype, real = proto.play, ctl = { play: null };
  proto.play = function play() { return ctl.play ? ctl.play.call(this) : real.call(this); };
  await t.open();
  const big = t.elements.find((e) => e.tag === 'button' && /player-big/.test(e.attrs?.class ?? '') && t.labelOf(e) === 'Pause');
  big.emit('click'); await t.flush();
  await t.answer(); await t.advance(1500, { answer: false });
  const v = t.video();
  v.readyState = 4;
  assert.equal(v.paused, true, 'held by the Pause');
  ctl.play = () => { v.paused = false; v.emit('play'); return refuse().catch((e) => { v.paused = true; v.emit('pause'); throw e; }); };
  big.emit('click'); await t.flush(); await t.advance(1000, { answer: false });
  const c = t.classesOf(stageOf(t));
  assert.equal(v.paused, true);
  assert.ok(!c.includes('is-starting') && c.includes('is-paused'), c.join(' '));
  assert.ok(playLabels(t).every((l) => l === 'Play'), playLabels(t).join(', '));
  assert.equal(t.document.activeElement?.attrs?.class, 'icon-btn player-big', 'the big Play has focus: one tap');
});

test('starting, Pause, then a play that is paused again at once (#231): the next Play is a calm start again', async () => {
  const t = harness.player({ recordClasses: true, mediaEvents: true });
  await t.open();
  const big = t.elements.find((e) => e.tag === 'button' && /player-big/.test(e.attrs?.class ?? '') && t.labelOf(e) === 'Pause');
  big.emit('click'); await t.flush();
  await t.answer(); await t.advance(1500, { answer: false });
  const v = t.video();
  assert.equal(v.paused, true, 'held');
  // #231's long back-jump listener (registered first) pauses a `play` nobody pressed: the stage stays paused, no spinner.
  v.emit('play'); await t.flush();
  assert.ok(!t.classesOf(stageOf(t)).includes('is-starting'), 'no spinner on a paused stage');
  // Their Play: a start again, the spinner alone (before: the plain spinner, centre button and ±10 back).
  big.emit('click'); await t.flush(); await t.advance(500, { answer: false });
  const again = t.classesOf(stageOf(t));
  assert.equal(v.paused, false, 'playing again');
  assert.ok(again.includes('is-starting') && !again.includes('is-paused'), again.join(' '));
  v.readyState = 4; v.emit('playing'); await t.flush();
  assert.ok(!t.classesOf(stageOf(t)).includes('is-starting'), 'playing: the start is over');
});
