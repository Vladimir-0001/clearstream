// Day 8, player follow-up team (docs/IOS-PLAYBACK.md "Day 8 follow-up: loading while paused, ended films, the card's
// time"). The real openPlayer in the shared harness (tests/player_harness.js, with `t.fragment()`).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d8_followup.cjs
// P1  U8-1: on a link measured slower than the film, a pause keeps loading (up to hls.js's buffer cap) and says what
//     is ready; the wait's words say a pause loads ahead (hls.js only); a healthy link still stops 2 s into a pause;
//     no step down while paused
// E2  U8-4: a film that already ended starts no session and shows no card when its session is stopped or gone
// C3  U8-3: the 409 card's "when" is a clock time, not a relative time that froze
// W4  U8-6: the speeds never wrap between a number and its unit
const { test } = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');
const PinnedDate = require('./fixed_locale.js').pinnedDate(Date); // day 30: clock times as the page shows them

const buffered = (from, to) => ({ length: 1, start: () => from, end: () => to });
const SLOW = /^Your connection is slower than this film needs/;
const LOADING = /^Loading ahead while paused(?:…|: (\d+) s ready)$/; // day 17, player words (U17-6): no number under 5 s; was /^Loading ahead while paused: (\d+) s ready$/;
const low = (r) => /[?&]quality=low(&|$)/.test(r.path);
const answering = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`,
  start: +/start=([\d.]+)/.exec(r.path)[1], timeline: 'event', quality: low(r) ? 'low' : 'auto' });

// ---------- P1: loading while paused

// A converted film from 10:00 over hls.js (as tests/d8_player.cjs's slowPlayer). hls.js's stopLoad/startLoad are
// counted; a stop cancels the fragment on its way, and no new fragment is asked for until startLoad, as hls.js does.
async function slowPlayer(options = {}) {
  const t = harness.player({ watchdog: true, position: 600, session: answering, info: { mode: 'transcode' }, ...options });
  await t.open();
  await t.answer();
  await t.plays(0);
  const c = t.client();
  t.loads = { stops: 0, starts: 0, stopped: false, current: null };
  c.stopLoad = () => { t.loads.stops++; t.loads.stopped = true; t.loads.current?.cancel(); };
  c.startLoad = () => { t.loads.starts++; t.loads.stopped = false; };
  return t;
}
// hls.js loads the film's next 2 s fragments from `from` over a link of `kbps` (550 kB each: a 2.2 Mbit/s film) for
// `seconds`, one after another while it is loading; each one that lands extends the buffer. Returns where it reached.
async function link(t, from, seconds, { kbps = 400 } = {}) {
  const v = t.video(), end = t.now() + seconds * 1000;
  let to = from;
  while (t.now() < end) {
    if (!t.loads.stopped && (!t.loads.current || t.loads.current.state !== 'loading')) {
      if (t.loads.current?.state === 'loaded') { to += 2; v.buffered = buffered(0, to); }
      t.loads.current = t.fragment({ start: to, duration: 2, bytes: 550_000, headersMs: 200, kbps });
    }
    await t.advance(250);
  }
  if (t.loads.current?.state === 'loaded') { to += 2; v.buffered = buffered(0, to); t.loads.current = null; }
  return to;
}
// The picture waits at `at` with nothing buffered past it; `pause`: the viewer pauses there.
async function waits(t, at) {
  const v = t.video();
  v.currentTime = at;
  v.readyState = 2;
  v.buffered = buffered(0, at);
  v.emit('timeupdate');
  v.emit('waiting');
  await t.flush();
}
async function pause(t) {
  const v = t.video();
  v.paused = true;
  v.emit('pause');
  await t.flush();
}
async function play(t) {
  const v = t.video();
  v.paused = false;
  v.emit('play');
  await t.flush();
}

test('P1. 400 kbit/s, a 60 s pause during a wait: it goes on loading, says what is ready, and starts no session', async () => {
  const t = await slowPlayer();
  let to = await link(t, 0, 24); // two fragments: the link is measured (11 s each for 2 s of film)
  await waits(t, to);
  to = await link(t, to, 4);
  assert.match(t.note(), SLOW);
  assert.match(t.note(), / Pause to let it load ahead\.$/, 'hls.js: a pause loads ahead, so the words say so');
  await pause(t);
  await t.advance(1000);
  assert.equal(t.note(), '', 'the wait\'s words go at the pause (the watchdog\'s next look)');
  to = await link(t, to, 60);
  assert.equal(t.loads.stops, 0, 'never stopped loading (before: stopLoad 2 s into the pause)');
  assert.ok(to >= 4 + 10, `about 11 s of film loaded during the pause (reached ${to} s)`);
  const ready = LOADING.exec(t.note());
  assert.ok(ready, t.note());
  assert.ok(+ready[1] >= 8, `what is ready: ${ready[1]} s`);
  assert.equal(t.requests.length, 1, 'no new session, no step down, while paused');
  assert.doesNotMatch(t.note(), /lower quality|Reconnecting/);
  await play(t);
  assert.equal(t.note(), '', 'the words go on play');
  assert.equal(t.loads.starts, 0, 'it never stopped, so nothing to start again');
});

test('P1. a pause on a slow link stops at the buffer cap and says what it loaded; play starts loading again', async () => {
  const t = await slowPlayer();
  let to = await link(t, 0, 24);
  await waits(t, to);
  await pause(t);
  to = await link(t, to, 12);
  assert.match(t.note(), LOADING);
  const full = Math.floor(t.client().config.maxBufferLength) - 1; // hls.js's cap (day 23: the desktop's, set by the film's rate)
  t.video().buffered = buffered(0, t.video().currentTime + full); // as if hls.js had loaded up to its cap meanwhile
  await t.advance(3000);
  assert.equal(t.loads.stops, 1, 'full (hls.js\'s cap is 30 s): it stops, as before');
  assert.equal(t.note(), `Loaded ${full} s ahead`);
  await play(t);
  assert.equal(t.loads.starts, 1, 'loading again on play');
  assert.equal(t.note(), '');
});

// Apple's own player's words make no pause claim: tests/d8_player.cjs N2 asserts them exactly.
test('P1. guards: a healthy link still stops 2 s into a pause, with no words; so does a link that died', async () => {
  const t = await slowPlayer();
  await link(t, 0, 4, { kbps: 20000 }); // the link keeps up
  await pause(t);
  await t.advance(2500);
  assert.equal(t.loads.stops, 1, 'stopLoad, saving the NAS work');
  assert.equal(t.note(), '');
  // A slow link measured, then a dead one (no bytes for 6 s) during the pause: not slow any more, so it stops.
  const d = await slowPlayer();
  const at = await link(d, 0, 24);
  await waits(d, at);
  d.loads.current = d.fragment({ start: at, duration: 2, bytes: 550_000, headersMs: 200, kbps: 400, stallAt: 20_000 });
  await pause(d);
  await d.advance(12_000);
  assert.equal(d.loads.stops, 1, 'a dead link is no slow link');
  // Day 9 follow-up (U9-6): it had said "Loading ahead while paused", so the drop is said, never a blank.
  assert.equal(d.note(), 'The connection dropped; it will load again when you press play.'); // day 9 review (web, 4c)
});

// ---------- E2: an ended film

// A 30 s converted film (event session) played to its end; `answer`: the paused keep-alive's playlist probe.
async function endedPlayer(answer, { ended = true } = {}) {
  let probe = { ok: true, status: 200 };
  const t = harness.player({ session: answering, info: { mode: 'transcode', duration: 30 },
    intervals: (fn) => fn.toString().includes('probeSession'), playlist: (url) => (url.includes('/s0/') ? probe : { ok: true, status: 200 }) });
  await t.open();
  await t.answer();
  await t.plays(0);
  const v = t.video();
  v.currentTime = 30;
  v.paused = true;
  v.ended = ended;
  if (ended) v.emit('ended');
  v.emit('pause');
  await t.flush();
  probe = answer;
  return t;
}
const STOPPED = { ok: false, status: 404, headers: { 'x-clearstream-stopped': 'share' } };
const ACCOUNT_STOPPED = { ok: false, status: 404, headers: { 'x-clearstream-stopped': 'account' } };

test('E2. a film that ended: its stopped session starts nothing and shows no card (U8-4)', async () => {
  const t = await endedPlayer(STOPPED);
  await t.advance(31_000);
  assert.ok(t.fetched.some((u) => /index\.m3u8$/.test(u)), 'the keep-alive asked');
  assert.equal(t.requests.length, 1, 'no session at the end (before: hls?start=30.00, then the 409 card)');
  assert.equal(t.alert(), undefined, 'no card');
  assert.equal(t.note(), '');
});

test('E2. a film that ended: a session that is gone is not reconnected', async () => {
  const t = await endedPlayer({ ok: false, status: 404 });
  await t.advance(31_000);
  assert.equal(t.requests.length, 1);
  assert.doesNotMatch(t.note(), /Reconnecting/);
});

test('E2. guard: a paused film that has not ended is no ended film; day 50: the viewer\'s Pause waits for Play', async () => {
  // Day 3 (U3) started it again at once; day 50 (docs/IOS-PLAYBACK.md "Day 50: two screens") found that start stopped
  // a screen someone was watching. It says so quietly, no card, and Play starts its session.
  const t = await endedPlayer(ACCOUNT_STOPPED, { ended: false });
  await t.advance(31_000);
  assert.equal(t.requests.length, 1, 'nothing started without a tap');
  assert.match(t.note(), /Playing on another screen\. Press Play to watch here\./);
  assert.equal(t.card(), undefined, 'no card');
  t.video().paused = false;
  t.video().emit('play');
  await t.flush();
  assert.equal(t.requests.length, 2, 'Play starts it: its answer says why');
});

// ---------- C3: the 409 card's time

function refusedPlayer(taken) {
  const t = harness.player({ session: (r, i) => (i === 0 ? Object.assign(new Error('Your account is already playing on 2 other screens.'), { status: 409 }) : answering(r, i)) });
  const base = t.ctx.api;
  t.ctx.api = (url, opts = {}) => (url === '/api/media/screens/taken' ? Promise.resolve(taken)
    : url === '/api/media/screens/take-back' ? Promise.resolve(null) : base(url, opts));
  return t;
}
const WORDS = (when) => `Your other screen (Chrome on Android) took this screen's place ${when}: one account can play on 2 screens at once. Play here instead to stop it there, or watch here once one of your screens stops.`;

test('C3. the card says when by the clock, so it never reads "1 s ago" for minutes (U8-3)', async () => {
  for (const [when, ago] of [['1 s ago', 1.4], ['just now', 0.2], ['3 minutes ago', 200]]) {
    const t = refusedPlayer({ text: WORDS(when), holds: true, ago });
    await t.open(); await t.answer();
    // Day 11, player 3 (tests/d11_player3.cjs C2): a 2-digit hour, and "has had … since" for a screen that holds it.
    const clock = new PinnedDate(t.now() - ago * 1000).toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
    const said = WORDS('').replace("took this screen's place :", `has had this screen's place since ${clock}:`);
    assert.equal(t.card().text, said, when);
    assert.doesNotMatch(t.card().text, /ago|just now/);
    await t.advance(20_000);
    assert.equal(t.card().text, said, 'still true 20 s later');
  }
});

test('C3. guard: words of another shape, or no `ago` (an older server), stay as the server wrote them', async () => {
  for (const taken of [{ text: WORDS('1 s ago'), holds: true }, { text: 'Another screen took this one.', holds: true, ago: 3 }]) {
    const t = refusedPlayer(taken);
    await t.open(); await t.answer();
    assert.equal(t.card().text, taken.text);
  }
});

// ---------- W4: speeds that never wrap

test('W4. the slow-link words keep each speed\'s number and unit together (U8-6)', async () => {
  const t = await slowPlayer();
  const to = await link(t, 0, 24);
  await waits(t, to);
  await link(t, to, 4);
  const words = t.note();
  assert.match(words, /\(\d+ kbit\/⁠s of \d\.\d Mbit\/⁠s\)/, words);
  assert.doesNotMatch(words, /\d (?:k|M)bit/, 'no breakable space between a number and its unit');
});
