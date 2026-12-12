'use strict';
// Day 14, player (docs/IOS-PLAYBACK.md "Day 14: player"). The real openPlayer in the shared harness.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d14_player.cjs
// W1  a quality switch still filling, and the pick is what plays (Lower, then Auto; Auto, then Lower): the switch is
//     dropped (its session ended), its words go, and nothing new is asked
// H2  paused when the trouble began, then Play during "Reconnecting…" (or a 429's wait): the reload plays
// L3  "Loading…" from the start of a reload that waits (the ask, the playlist's listing), kept across a seek burst
// F4  a fresh session's first playlist that lists 4 s past the start asked for ends the listing (no second ask), as the
//     NAS measures it (the ask rounds the start to 0.01 s); the screens card's "signed in N minutes ago" is a clock time
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const low = (r) => /[?&]quality=low(&|$)/.test(r.path);
const SWITCHING = 'Switching to a lower quality…';
const OWN = 'Switching to the film’s own quality…';

// An event playlist of `seconds` written in 2 s fragments.
const eventList = (seconds) => ['#EXTM3U', '#EXT-X-VERSION:7', '#EXT-X-PLAYLIST-TYPE:EVENT', '#EXT-X-MAP:URI="init.mp4"',
  ...Array.from({ length: Math.floor(seconds / 2) }, (_, i) => `#EXTINF:2.000000,\nseg${String(i).padStart(5, '0')}.m4s`), ''].join('\n');

// The page's fetch, routed: `route(url)` -> { status, text } (default: an empty playlist, which lists nothing).
function fetches(t, route) {
  const calls = [];
  t.ctx.fetch = async (url, opts = {}) => {
    calls.push({ url, range: opts.headers?.Range ?? null });
    const r = (await route(url, opts)) ?? (/\/stats/.test(url) ? { status: 404 } : { status: 200, text: '#EXTM3U\n' });
    const status = r.status ?? 200;
    return { ok: status >= 200 && status < 300, status, headers: { get: (k) => r.headers?.[k.toLowerCase()] ?? null }, text: async () => r.text ?? '' };
  };
  return calls;
}
function spy(t) {
  const calls = [], api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => { calls.push({ url, method: opts.method || 'GET' }); return api(url, opts); };
  return calls;
}
const deletes = (calls) => calls.filter((c) => c.method === 'DELETE').map((c) => c.url);
const listings = (calls, i) => calls.filter((c) => c.url === `/api/media/hls/s${i}/index.m3u8`).length;
const bar = (t) => t.elements.find((e) => e.tag === 'input' && e.attrs?.type === 'range');
const seekTo = async (t, to) => { const b = bar(t); b.value = to; b.emit('input'); b.emit('change'); await t.flush(); };
const qualityLabel = (t) => t.menu('Quality').items.find((i) => i.checked)?.label;

// A converted film (event HLS, desktop hls.js) playing at 10:03; the NAS grants the lower quality. `written[i]`: the
// seconds session i's playlist lists (default 600: it holds every spot).
async function converted({ written = {} } = {}) {
  const t = harness.player({ position: 600, info: { mode: 'transcode' },
    session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: t.start(r), timeline: 'event', quality: low(r) ? 'low' : 'auto' }) });
  t.written = written;
  t.fetches = fetches(t, (url) => {
    const m = /\/hls\/s(\d+)\/index\.m3u8/.exec(url);
    return m ? { text: eventList(t.written[m[1]] ?? 600) } : null;
  });
  t.api = spy(t);
  await t.open(); await t.answer();
  const v = t.video();
  Object.assign(v, { videoWidth: 1920, videoHeight: 1080, readyState: 4, seeking: false });
  await t.plays(3);
  t.Element.prototype.getContext = function getContext() { return { drawImage() {}, getImageData: () => ({ data: [1, 2, 3, 255] }) }; };
  Object.assign(t.elements.find((e) => e.kids?.includes?.(v)), { clientWidth: 1280, clientHeight: 720 });
  t.first = t.client();
  return t;
}

// ---------- W1: a pick that is what plays drops the switch still filling

test('W1. Lower, then Auto while Lower fills: no new session of the film\'s own quality, no "Switching…" (before: both)', async () => {
  const t = await converted({ written: { 1: 2 } }); // the lower quality's encoder has one fragment so far
  await t.choose('Quality', 'Lower'); await t.answer(); await t.advance(600);
  assert.equal(t.note(), SWITCHING);
  const held = t.holdFetch(/\/s1\/index/); // the NAS holds the next look (the harness's held fetch, day 15)
  await t.advance(300);
  await t.choose('Quality', 'Auto'); await t.flush();
  assert.equal(t.requests.length, 2, 'before: a third ask, for the film\'s own quality, which already plays');
  assert.equal(t.note(), '', `before: "${OWN}" over the film already playing at it`);
  assert.deepEqual(deletes(t.api), ['/api/media/hls/s1'], 'the lower quality\'s session is ended at once, not when the held look returns');
  assert.equal(held.waiting(), 1, 'the look is still held');
  await held.release({ status: 200, text: eventList(2) });
  await t.advance(12_000);
  assert.deepEqual(deletes(t.api), ['/api/media/hls/s1'], 'and once');
  assert.equal(t.first.destroyed, false, 'the film plays on, as it was');
  assert.equal(t.clients.length, 1);
  assert.equal(t.video().paused, false);
  assert.equal(qualityLabel(t), 'Auto');
  assert.equal(t.labelOf(t.elements.find((e) => e.tag === 'button' && /^Quality/.test(t.labelOf(e)))), 'Quality: Auto', 'not "playing lower"');
});

test('W1. Auto before the lower quality\'s session even answered: that answer is ended when it comes, nothing plays it', async () => {
  const t = await converted({ written: { 1: 2 } });
  await t.choose('Quality', 'Lower');
  assert.equal(t.requests.length, 2);
  await t.choose('Quality', 'Auto'); await t.flush();
  assert.equal(t.requests.length, 2);
  assert.equal(t.note(), '');
  await t.answer(); await t.advance(1000);
  assert.ok(deletes(t.api).includes('/api/media/hls/s1'));
  assert.equal(t.clients.length, 1, 'the film\'s own stream plays on');
});

test('W1. Auto from Lower, then Lower again while the film\'s own quality fills: the lower stream plays on, no new ask', async () => {
  const t = await converted();
  await t.choose('Quality', 'Lower'); await t.answer(); await t.plays(0.1);
  const lower = t.client();
  t.written[2] = 2;
  await t.choose('Quality', 'Auto'); await t.answer(); await t.advance(300);
  assert.equal(t.note(), OWN);
  await t.choose('Quality', 'Lower'); await t.flush();
  assert.equal(t.requests.length, 3, 'before: a fourth ask, for the lower quality, which already plays');
  assert.equal(t.note(), '');
  await t.advance(12_000);
  assert.ok(deletes(t.api).includes('/api/media/hls/s2'));
  assert.equal(lower.destroyed, false);
  assert.equal(qualityLabel(t), 'Lower');
});

test('W1. guard: Auto after the lower quality came is a switch as before (true words, its own session)', async () => {
  const t = await converted();
  await t.choose('Quality', 'Lower'); await t.answer(); await t.plays(0.1);
  t.written[2] = 2;
  await t.choose('Quality', 'Auto');
  assert.equal(t.requests.length, 3);
  assert.ok(!low(t.requests[2]));
  assert.equal(t.note(), OWN);
});

test('W1. a switch\'s ask (and the ask-first Lower\'s) says warm=true, so the NAS doesn\'t stop the stream playing here; a load doesn\'t', async () => {
  const warm = (r) => /[?&]warm=true(&|$)/.test(r.path);
  const t = await converted();
  await t.choose('Quality', 'Lower');
  assert.ok(warm(t.requests[1]), 'the switch\'s ask');
  assert.ok(!warm(t.requests[0]), 'not the first load');
  await t.answer(); await t.plays(0.1);
  await seekTo(t, 1500);
  assert.ok(!warm(t.requests.at(-1)), 'not a seek\'s load');
  const c = harness.player({ position: 600, info: { mode: 'remux' },
    session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: c.start(r), timeline: 'event', quality: low(r) ? 'low' : 'auto' }) });
  await c.open(); await c.answer(); await c.plays(3);
  await c.choose('Quality', 'Lower');
  assert.ok(low(c.requests[1]) && warm(c.requests[1]), 'a copied film\'s ask-first Lower');
});

// ---------- H2: Play pressed during the wait ends the pause from when the trouble began

// A converted film paused at 10:10 loses its session (a fragment's 404, /stats 404): the restart waits ("Reconnecting…").
async function lostPaused() {
  const t = harness.player({ position: 600, info: { mode: 'transcode' },
    playlist: (url) => (/\/stats/.test(url) ? { ok: false, status: 404 } : { ok: true, status: 200 }) });
  await t.open(); await t.answer(); await t.plays(10);
  const v = t.video();
  v.pause(); v.emit('pause'); await t.flush(); // the viewer's Pause, before the trouble
  t.first = t.client();
  t.first.raise({ type: 'networkError', details: 'fragLoadError', fatal: true, frag: { start: 30, duration: 2 }, response: { code: 404 } });
  await t.flush();
  return { t, v };
}

test('H2. paused when the stream was lost, then Play during "Reconnecting…": the film comes back playing (before: paused)', async () => {
  const { t, v } = await lostPaused();
  assert.equal(t.requests.length, 1, 'the reconnect waits');
  v.play(); v.emit('play'); await t.flush(); // the viewer's Play
  for (let i = 0; i < 40 && t.requests.length < 2; i++) await t.advance(250);
  assert.equal(t.requests.length, 2, 'the reconnect came');
  Object.assign(v, { readyState: 4, seeking: false, currentTime: 0, buffered: { length: 0 } });
  await t.fragLoaded(0, 2); await t.fragLoaded(2, 2); await t.advance(11_000);
  assert.equal(v.paused, false, 'before: it came back paused, the Play forgotten');
});

test('H2. guard: paused, and no Play since: the reconnect stays paused (nothing plays unasked)', async () => {
  const { t, v } = await lostPaused();
  for (let i = 0; i < 40 && t.requests.length < 2; i++) await t.advance(250);
  assert.equal(t.requests.length, 2);
  await t.advance(25_000);
  assert.equal(v.paused, true);
});

test('H2. guard: paused, Play, then Pause again during the wait: paused (the state at the ask)', async () => {
  const { t, v } = await lostPaused();
  v.play(); v.emit('play'); await t.flush();
  v.pause(); v.emit('pause'); await t.flush();
  for (let i = 0; i < 40 && t.requests.length < 2; i++) await t.advance(250);
  await t.advance(25_000);
  assert.equal(v.paused, true);
});

test('H2. a 429\'s wait the same: paused at the seek, Play during the wait, and the film plays once it asks (before: paused)', async () => {
  const slow = Object.assign(new Error('This screen started the film 20 times in a few seconds. Try again in 3 seconds.'), { status: 429, retryAfter: 3 });
  const t = harness.player({ position: 600, info: { mode: 'transcode' },
    session: (r, i) => (i === 1 ? slow : { session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: t.start(r), timeline: 'event' }) });
  await t.open(); await t.answer(); await t.plays(10);
  const v = t.video();
  v.pause(); v.emit('pause'); await t.flush();
  await seekTo(t, 1500); await t.answer();
  assert.equal(t.note(), 'Your library asked this screen to slow down. Going on in a moment…');
  v.play(); v.emit('play'); await t.flush();
  await t.advance(3500);
  assert.equal(t.requests.length, 3, 'asked again after the wait');
  assert.equal(v.paused, false, 'before: the load was held paused');
});

// ---------- L3: every wait of a reload has words

test('L3. a seek while playing says "Loading…" from the press: through the ask and the playlist\'s listing (before: the spinner alone)', async () => {
  const t = harness.player({ position: 600, info: { mode: 'transcode' } });
  let written = 2;
  const calls = fetches(t, (url) => (/\/s1\/index\.m3u8/.test(url) ? { text: eventList(written) } : null));
  await t.open(); await t.answer(); await t.plays(10);
  const first = t.client();
  await seekTo(t, 1500);
  assert.equal(t.note(), 'Loading…', 'during the session ask');
  await t.answer(); await t.advance(900);
  assert.equal(t.client(), first, 'still listing');
  assert.ok(listings(calls, 1) >= 3);
  assert.equal(t.note(), 'Loading…', 'during the listing (listFirst)');
  written = 4;
  await t.advance(300);
  assert.notEqual(t.client(), first);
  assert.equal(t.note(), 'Loading…', 'the refill wait: the same words');
  await t.fragLoaded(0, 2); await t.fragLoaded(2, 2); await t.plays(0.1);
  assert.equal(t.note(), '');
});

test('L3. a seek burst keeps "Loading…" between its waits (before: the earlier wait cleared it before the next said its own)', async () => {
  const t = harness.player({ position: 600, info: { mode: 'transcode' } });
  await t.open(); await t.answer(); await t.plays(10);
  const key = () => t.dialog().emit('keydown', { key: 'ArrowRight', target: t.dialog() });
  key(); await t.flush(); await t.answer();
  assert.equal(t.clients.length, 2, 'the first press\'s stream, in its refill wait');
  assert.equal(t.note(), 'Loading…');
  const words = t.$('#player-note').shown;
  await t.advance(150);
  key(); await t.flush();
  const seen = [];
  for (let i = 0; i < 30 && t.clients.length < 3; i++) { await t.advance(50); seen.push(t.note()); }
  assert.equal(t.clients.length, 3, 'the burst\'s last spot loaded');
  assert.deepEqual([...new Set(seen)], ['Loading…'], 'never without words on the way');
  assert.equal(t.$('#player-note').shown, words, 'the same words, not set again');
  const v = t.video();
  Object.assign(v, { readyState: 4, seeking: false, currentTime: 0, buffered: { length: 0 } });
  await t.fragLoaded(0, 2); await t.fragLoaded(2, 2); await t.plays(0.1);
  assert.equal(t.note(), '');
});

test('L3. Pause during the listing: the words go, and nothing plays (true words, nothing unasked)', async () => {
  const t = harness.player({ position: 600, info: { mode: 'transcode' } });
  let written = 2;
  fetches(t, (url) => (/\/s1\/index\.m3u8/.test(url) ? { text: eventList(written) } : null));
  await t.open(); await t.answer(); await t.plays(10);
  await seekTo(t, 1500); await t.answer(); await t.advance(600);
  assert.equal(t.note(), 'Loading…');
  const big = t.elements.find((e) => e.tag === 'button' && /player-big/.test(e.attrs.class ?? ''));
  big.emit('click', { detail: 1 }); await t.flush();
  written = 4;
  await t.advance(600);
  assert.equal(t.clients.length, 2, 'its stream is there, paused');
  assert.equal(t.note(), '');
  await t.fragLoaded(0, 2); await t.fragLoaded(2, 2); await t.advance(11_000);
  assert.equal(t.video().paused, true);
});

test('L3. guard: a seek while paused says nothing new (its frame shows at once)', async () => {
  const t = harness.player({ position: 600, info: { mode: 'transcode' } });
  await t.open(); await t.answer(); await t.plays(10);
  const v = t.video();
  v.pause(); v.emit('pause'); await t.flush();
  await seekTo(t, 1500);
  assert.equal(t.note(), '');
});

// ---------- F4: a fresh session's first playlist ends the listing; the card's clock time

test('F4. a fresh session whose first playlist lists 4 s past the start asked for: hls.js at once, one playlist ask (before: listed again until a third fragment)', async () => {
  const t = harness.player({ position: 600, info: { mode: 'transcode' } });
  const calls = fetches(t, (url) => (/\/s1\/index\.m3u8/.test(url) ? { text: eventList(4) } : null)); // the NAS's 4 s
  await t.open(); await t.answer(); await t.plays(10);
  const first = t.client();
  await seekTo(t, 1500.004); // asked as start=1500.00 (sessionQuery), which the NAS holds the playlist for
  assert.equal(t.start(t.requests[1]), 1500);
  await t.answer();
  assert.notEqual(t.client(), first, 'before: 4.000 s listed read as short of 4.004 s, so it was asked again every 300 ms');
  assert.equal(listings(calls, 1), 1, 'the first answer is enough');
});

test('F4. guard: an answer the NAS held only 1.5 s (2 s listed past the start) is still listed until 4 s', async () => {
  const t = harness.player({ position: 600, info: { mode: 'transcode' } });
  let written = 2;
  const calls = fetches(t, (url) => (/\/s1\/index\.m3u8/.test(url) ? { text: eventList(written) } : null));
  await t.open(); await t.answer(); await t.plays(10);
  const first = t.client();
  await seekTo(t, 1500); await t.answer(); await t.advance(600);
  assert.equal(t.client(), first);
  assert.ok(listings(calls, 1) >= 2);
  written = 4;
  await t.advance(300);
  assert.notEqual(t.client(), first);
});

test('F4. guard: a session answered before (the switch\'s, played where the film is now) is listed from that spot', async () => {
  const t = await converted({ written: { 1: 8 } });
  const v = t.video();
  await t.choose('Quality', 'Lower'); await t.answer();
  assert.equal(t.first.destroyed, true, 'switched at once: 8 s listed past 603');
  assert.equal(t.client().config.startPosition.toFixed(2), '0.00');
  assert.equal(v.paused, false);
});

// The first start answers 409 (the account's screen limit); /screens/taken answers `answers` in turn (the last one
// again after that). The clock moves to 03:13:20 UTC first (tests/d12_player2.cjs C2).
function refused(answers) {
  const t = harness.player({ limit: 30_000, session: (r, i) => (i === 0 ? Object.assign(new Error('Your account is already playing on 2 other screens.'), { status: 409 })
    : { session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: t.start(r), timeline: 'event' }) });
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
const CARD = (when) => `Your other screen (Chrome on Linux, ${when}) took this screen's place 1 minute ago: ${LIMIT}. ` +
  'Play here instead to stop it there, or watch here once one of your screens stops.';

test('F4. the screens card says when the other screen signed in as a clock time, as the rest of the card (before: "signed in 5 minutes ago")', async () => {
  const t = refused([{ text: CARD('signed in 5 minutes ago'), holds: true, ago: 60 }]);
  await t.advance(5 * 3600_000);
  await t.open(); await t.answer();
  assert.equal(t.card().text, `Your other screen (Chrome on Linux, signed in at ${clock(t, 330)}) has had this screen's place since ` +
    `${clock(t, 60)}: ${LIMIT}. Play here instead to stop it there, or watch here once one of your screens stops.`);
  const s = refused([{ text: CARD('signed in 45 s ago'), holds: false, ago: 30 }]);
  await s.advance(5 * 3600_000);
  await s.open(); await s.answer();
  assert.match(s.card().text, new RegExp(`signed in at ${clock(s, 45)}\\) took this screen's place at ${clock(s, 30)}:`));
});

test('F4. the card asked again as the NAS\'s minute moves on keeps the same clock time (an alert reads each change out)', async () => {
  // Signed in 5 min 25 s before the card: "5 minutes ago" for 35 s more, then "6 minutes ago".
  const t = refused([{ text: CARD('signed in 5 minutes ago'), holds: true, ago: 60 }, { text: CARD('signed in 5 minutes ago'), holds: true, ago: 72 },
    { text: CARD('signed in 5 minutes ago'), holds: true, ago: 84 }, { text: CARD('signed in 6 minutes ago'), holds: true, ago: 96 }]);
  await t.advance(5 * 3600_000 + 15_000); // 03:13:35: the estimate is 03:08:05; "6 minutes ago" alone would say 03:07:41
  await t.open(); await t.answer();
  const card = t.alert().kids.find((k) => k.tag === 'p');
  const first = card.kids[0], words = t.card().text;
  assert.match(words, new RegExp(`signed in at ${clock(t, 330)}\\)`));
  await t.advance(36_000);
  assert.equal(t.asked.length, 4, 'asked again three times');
  assert.equal(t.card().text, words);
  assert.equal(card.kids[0], first);
});

test('F4. guard: hours and days, and a card with no such words, stay as the NAS wrote them', async () => {
  for (const when of ['signed in 2 hours ago', 'signed in 3 days ago', 'playing Mr Halfway S2 · E2']) {
    const t = refused([{ text: CARD(when), holds: true, ago: 60 }]);
    await t.advance(5 * 3600_000);
    await t.open(); await t.answer();
    assert.match(t.card().text, new RegExp(`\\(Chrome on Linux, ${when}\\) has had`));
  }
});
