// Day 7, player follow-up team (docs/IOS-PLAYBACK.md "Day 7 follow-up: slow links, the stopped time, Next for any
// show"). The real openPlayer in the shared harness (tests/player_harness.js); Settings → Player's PiP line from its
// own source slice.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d7_followup.cjs
// L1  U7-1: waiting on a link measured slower than the film says so, with both speeds, and the words go when it plays;
//     a fast link's wait, a full buffer (a main-thread stall), Apple's player say nothing; at 15 s a fragment still
//     arriving slowly is waited for, not dropped for a new session
// E1  U7-4: the encoder-stopped words name where the picture stopped and the film starts again, not the listed edge
// X1  U7-8: a show the catalog doesn't match gets Next episode from the library's own season/episode numbers
// P1  U7-2: Settings → Player's PiP line: a Home Screen app on iPhone/iPad says why and what to do; desktop says "tab"
//     as its checkbox does
const { test } = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const harness = require('./player_harness.js');

const buffered = (from, to) => ({ length: 1, start: () => from, end: () => to });
const STOPPED_ARRIVING = 'The film stopped arriving here. Trying again…';
const SLOW = /^Your connection is slower than this film needs/;

// ---------- L1: a slow link

// A converted film from 10:00 playing over hls.js; `perf`: the page's performance clock (hls.js's stats timebase).
async function slowPlayer({ apple = false, info = {} } = {}) {
  const perf = { now: () => 0 };
  const t = harness.player({ watchdog: true, apple, position: 600, info: { mode: 'transcode', ...info }, context: { responses: new Map(), HEALTH_URL: '/api/health', performance: perf } });
  t.Hls.Events.FRAG_LOADING = 'hlsFragLoading';
  perf.now = () => 100000 + t.elapsed(); // hls.js's clock: well past 0 (a 0 reads as "not yet")
  t.perf = perf;
  await t.open();
  await t.answer();
  await t.plays(0);
  return t;
}
// hls.js delivered 2 s fragments from `from` to `to`, each `bytes` long, `wireMs` from first byte to last.
async function delivered(t, from, to, { bytes = 550000, wireMs = 12000 } = {}) {
  for (let at = from; at < to; at += 2) {
    const end = t.perf.now();
    t.client().fire('hlsFragLoaded', { frag: { start: at, duration: 2, stats: { loaded: bytes, loading: { start: end - wireMs - 50, first: end - wireMs, end } } } });
  }
  await t.flush();
}
// The picture plays to `at` and waits there with `ahead` seconds buffered past it (readyState 2, not paused).
async function waits(t, at, ahead = 0) {
  const v = t.video();
  v.currentTime = at;
  v.readyState = 2;
  v.buffered = buffered(0, at + ahead);
  v.emit('timeupdate');
  v.emit('waiting');
  await t.flush();
}

test('L1. 350 kbit/s, a 2.2 Mbit/s film: the wait says the connection is slower, with both speeds; it goes when the film plays', async () => {
  const t = await slowPlayer();
  await delivered(t, 0, 4); // 2 s of film every 12 s on the wire
  await waits(t, 4);
  await t.advance(1000);
  assert.equal(t.note(), '', 'not at once: a wait under SLOW_SAY_MS says nothing');
  await t.advance(3000);
  // Day 8 follow-up (tests/d8_followup.cjs): speeds that never wrap, and the pause hint (hls.js loads while paused).
  // Day 11 follow-up (U11-7): the speed shows rounded to 10 kbit/s (367 then), so the noise doesn't rewrite it.
  assert.equal(t.note(), 'Your connection is slower than this film needs (370 kbit/⁠s of 2.2 Mbit/⁠s). Waiting for more… Pause to let it load ahead.');
  assert.doesNotMatch(t.note(), /damaged|Reconnecting/);
  const said = t.note();
  assert.equal(t.requests.length, 1, 'no new session');
  // The fragment lands and the film plays: day 10 follow-up (U10-3, docs/IOS-PLAYBACK.md "Day 10 follow-up"): one
  // stall episode, one line. It stays while the film plays between stops, without "Waiting for more…".
  await delivered(t, 4, 6);
  await t.plays(4.2);
  assert.equal(t.note(), said.replace(' Waiting for more…', ''));
  // The next wait says it again; the clock moving alone (no `playing`) also clears it.
  await waits(t, 6);
  await t.advance(4000); // the watchdog's look each second: a wait is SLOW_SAY_MS old by the fourth
  assert.match(t.note(), SLOW);
  const v = t.video();
  v.currentTime = 6.5;
  await t.advance(1000);
  assert.doesNotMatch(t.note(), /Waiting for more/, 'moving again: not waiting (day 10 follow-up)');
  for (let s = 0; s < 10; s++) { v.currentTime += 1; await t.advance(1000); }
  assert.equal(t.note(), '', 'gone after 10 s of playing without a stop (day 10 follow-up)');
});

test('L1. the first wait after the link drops: the fragment on its way has been arriving longer than its film', async () => {
  const t = await slowPlayer();
  await delivered(t, 0, 4, { wireMs: 300 }); // fast so far
  // The next one started arriving at 0 and has 140 kB in after 5 s (224 kbit/s).
  const frag = { start: 4, duration: 2, stats: { loaded: 0, loading: { start: t.perf.now() - 10, first: t.perf.now() } } };
  t.client().fire('hlsFragLoading', { frag });
  await waits(t, 4);
  await t.advance(1000);
  frag.stats.loaded = 140000;
  await t.advance(4000);
  assert.match(t.note(), /^Your connection is slower than this film needs \(\d+ kbit\/⁠s of 2\.2 Mbit\/⁠s\)\. Waiting for more… Pause to let it load ahead\.$/);
});

test('L1. guards: a fast link waiting (the NAS still preparing) and a full buffer (a main-thread stall) say nothing', async () => {
  const t = await slowPlayer();
  await delivered(t, 0, 4, { wireMs: 250 });
  await waits(t, 4);
  await t.advance(5000);
  assert.equal(t.note(), '', 'the link keeps up: not the connection');
  const u = await slowPlayer();
  await delivered(u, 0, 34); // slow fragments, but 30 s already buffered: hls.js's bufferStalledError on a busy page
  await waits(u, 4, 30);
  await u.advance(5000);
  assert.equal(u.note(), '', 'never from a stall with data buffered');
});

test('L1. at 15 s a fragment still arriving slowly is waited for: no "The film stopped arriving here", no new session', async () => {
  const t = await slowPlayer({ info: { convertible: false } }); // day 8: no lower quality to step down to (tests/d8_player.cjs Q1)
  await delivered(t, 0, 4);
  const frag = { start: 4, duration: 2, stats: { loaded: 1000, loading: { start: t.perf.now() - 10, first: t.perf.now() } } };
  t.client().fire('hlsFragLoading', { frag });
  await waits(t, 4);
  for (let s = 0; s < 30; s++) { frag.stats.loaded += 40000; await t.advance(1000); }
  assert.equal(t.requests.length, 1, 'the same session');
  assert.match(t.note(), SLOW);
  assert.notEqual(t.note(), STOPPED_ARRIVING);
  // Past SEEK_MAX_MS of one fragment the old rule applies again.
  for (let s = 0; s < 50; s++) { frag.stats.loaded += 40000; await t.advance(1000); }
  assert.equal(t.requests.length, 2, 'given up after a minute on one fragment');
});

test('L1. guard: Apple\'s own player shows no fragments, so nothing is claimed', async () => {
  const t = await slowPlayer({ apple: true });
  await waits(t, 4);
  await t.advance(5000);
  assert.doesNotMatch(t.note(), SLOW);
});

// ---------- E1: the encoder-stopped time

const ENDED = { status: 404, getResponseHeader: (k) => (k.toLowerCase() === 'x-clearstream-ended' ? 'encoder' : null) };
const RESTART = /^Your library stopped preparing the film at (\d+:\d\d)\. Starting it again…/;

function encoderPlayer() {
  const t = harness.player({ watchdog: true, position: 300, context: { responses: new Map(), HEALTH_URL: '/api/health' } });
  t.Hls.Events.LEVEL_LOADED = 'hlsLevelLoaded';
  return t;
}

test('E1. the sandbox\'s kill-encoder: listed to 6:12, held to 5:42: the words say 5:42, where it starts again', async () => {
  const t = encoderPlayer();
  await t.open();
  await t.answer();
  await t.plays(10); // 5:10
  t.client().fire('hlsLevelLoaded', { details: { live: true, edge: 72, fragments: [{ start: 70, duration: 2 }] } });
  const v = t.video();
  v.readyState = 4;
  v.buffered = buffered(0, 42.03);
  t.client().raise({ type: 'networkError', details: 'levelLoadError', fatal: true, response: { code: 404 }, networkDetails: ENDED });
  await t.flush();
  for (let at = 11; at <= 41; at += 1) { v.currentTime = at; v.emit('timeupdate'); await t.advance(1000); }
  assert.equal(t.requests.length, 1, 'plays what it holds first');
  v.currentTime = 42.03;
  await t.advance(1000);
  assert.equal(t.requests.length, 2);
  assert.ok(Math.abs(t.start(t.requests[1]) - 342.03) < 0.01, 'starts again at 5:42');
  assert.equal(RESTART.exec(t.note())?.[1], '5:42', t.note());
});

test('E1. a fragment it never wrote, nothing more held: the words name where the film is and starts again', async () => {
  const t = encoderPlayer();
  await t.open();
  await t.answer();
  await t.plays(20); // 5:20
  t.video().buffered = buffered(0, 20.2);
  t.client().raise({ type: 'networkError', details: 'fragLoadError', fatal: false, frag: { start: 40, duration: 2 }, response: { code: 404 }, networkDetails: ENDED });
  await t.flush();
  assert.equal(t.start(t.requests[1]), 320);
  assert.equal(RESTART.exec(t.note())?.[1], '5:20');
});

// ---------- X1: Next for a show the catalog doesn't know

const showFiles = (...files) => files.map(([id, season, episodes]) => ({ media: { id, title: `Sandbox.Show.S0${season}E0${episodes[0]}.mkv`, kind: 'video', mtime: 1 }, season, episodes }));

function showPlayer({ display, files, item = { id: 11, title: 'Sandbox.Show.S01E01.mkv', kind: 'video', mtime: 1 } }) {
  const asked = [];
  const t = harness.player({ item, context: {
    epShort: (s, e) => `S${s} E${e}`,
    titleUrl: (x) => `/api/entertainment/title/${x.kind}/${x.id}`,
    cachedApi: async (url) => {
      asked.push(url);
      if (url.startsWith('/api/library?')) return { items: [{ key: 'series:11', kind: 'series', name: 'Sandbox Show', title: null, files }] };
      return null;
    },
  } });
  t.asked = asked;
  vm.runInContext(harness.between('const UP_NEXT_SECONDS', 'function nextEpisodeAfter('), t.ctx); // the end card's timing
  const api = t.ctx.api;
  t.ctx.api = (url, opts) => (url.endsWith('/display') ? Promise.resolve(display) : api(url, opts));
  t.nextBtn = () => t.elements.find((e) => e.tag === 'button' && e.kids?.some((k) => harness.text(k) === 'Next episode'));
  return t;
}
const unmatched = (season, episode) => ({ title: 'Sandbox Show', subtitle: `S${season} · E${episode}`, kind: 'series', title_id: null, season, episode });

test('X1. an unmatched show\'s E1: Next episode is the library\'s E2, and plays it', async () => {
  const t = showPlayer({ display: unmatched(1, 1), files: showFiles([11, 1, [1]], [12, 1, [2]], [13, 1, [3]]) });
  await t.open();
  await t.answer();
  await t.plays(30);
  assert.ok(t.asked.some((u) => /^\/api\/library\?kind=series&q=Sandbox%20Show/.test(u)), 'the library asked by the show\'s name');
  const next = t.nextBtn();
  assert.equal(next.hidden, false, 'Next episode offered');
  assert.equal(next.attrs['aria-label'], 'Next episode: S1 E2');
  const opened = [];
  t.ctx.openPlayer = (media, opener, series, opts) => { opened.push({ media, series, opts }); };
  next.emit('click');
  await t.flush();
  assert.equal(opened.length, 1);
  assert.equal(opened[0].media.id, 12);
  assert.deepEqual({ ...opened[0].opts.known }, { title: 'Sandbox Show', subtitle: 'S1 E2' }); // round 13: one episode form (was "S1 · E2")
});

test('X1. episode order, not the list\'s: past a two-episode file, over a special, into the next season; none after the last', async () => {
  const files = showFiles([21, 2, [1]], [14, 1, [4]], [11, 1, [1, 2]], [30, 0, [1]], [13, 1, [3]]);
  const t = showPlayer({ display: unmatched(1, 2), files }); // the E1–E2 file: /display names its last
  await t.open(); await t.answer(); await t.plays(30);
  assert.equal(t.nextBtn().attrs['aria-label'], 'Next episode: S1 E3');
  const u = showPlayer({ display: unmatched(1, 4), files, item: { id: 14, title: 'Sandbox.Show.S01E04.mkv', kind: 'video', mtime: 1 } });
  await u.open(); await u.answer(); await u.plays(30);
  assert.equal(u.nextBtn().attrs['aria-label'], 'Next episode: S2 E1');
  const w = showPlayer({ display: unmatched(2, 1), files, item: { id: 21, title: 'Sandbox.Show.S02E01.mkv', kind: 'video', mtime: 1 } });
  await w.open(); await w.answer(); await w.plays(30);
  assert.equal(w.nextBtn().hidden, true, 'the last episode on the NAS: no Next');
});

test('X1. at the end the next library file plays by itself (on the NAS by definition), at most 3 times unattended', async () => {
  const t = showPlayer({ display: unmatched(1, 1), files: showFiles([11, 1, [1]], [12, 1, [2]]) });
  await t.open(); await t.answer(); await t.plays(30);
  const opened = [];
  t.ctx.openPlayer = (media) => { opened.push(media.id); };
  t.ctx.state.unattended = 0;
  const v = t.video();
  v.currentTime = 5656;
  v.emit('ended');
  await t.flush();
  assert.deepEqual(opened, [12]);
  assert.equal(t.ctx.state.unattended, 1);
});

test('X1. guard: a catalog show still takes Next from the catalog (no library ask)', async () => {
  const t = showPlayer({ display: { ...unmatched(1, 1), title_id: 'tt1' }, files: [] });
  await t.open(); await t.answer(); await t.plays(30);
  assert.ok(!t.asked.some((u) => u.startsWith('/api/library?')));
  assert.ok(t.asked.includes('/api/entertainment/title/series/tt1'));
});

// ---------- P1: Settings → Player's Picture in Picture line

const fs = require('node:fs');
const SYSTEM = fs.readFileSync('app/static/system.js', 'utf8'); // day 37 lean: Settings' page's own file
const PIP_SOURCE = harness.between('function autoPipOffered(', '// ----- Greedy cache.') + harness.between('function pipSettingsHelp(', '\n}\n', SYSTEM) + '\n}';
function pipLine({ vendor = 'Apple Computer, Inc.', userAgent, standalone, displayStandalone = false, maxTouchPoints = 5, chrome = false, rn = false }) {
  const mediaSession = { setActionHandler: (name) => { if (!chrome || name !== 'enterpictureinpicture') throw new TypeError('unknown action'); } };
  const ctx = vm.createContext({
    navigator: { vendor, userAgent, standalone, maxTouchPoints, mediaSession },
    matchMedia: (q) => ({ matches: displayStandalone && q.includes('display-mode: standalone') }),
    ...(rn ? { ReactNativeWebView: {} } : {}),
  });
  vm.runInContext(PIP_SOURCE, ctx);
  return vm.runInContext('pipSettingsHelp()', ctx);
}
const IPHONE = 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.5 Mobile/15E148 Safari/604.1';
const IPAD = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.5 Safari/605.1.15';
const BUTTON = ''; // day 28: was "Picture in Picture starts from its button in the player, where this device offers it."

test('P1. an iPhone Home Screen app: why there is no PiP, and to open Safari', () => {
  assert.equal(pipLine({ userAgent: IPHONE, standalone: true }), 'Picture in Picture doesn’t work in a Home Screen app on iPhone. Open Clearstream in Safari to use it.');
  assert.equal(pipLine({ userAgent: IPAD, standalone: undefined, displayStandalone: true }), 'Picture in Picture doesn’t work in a Home Screen app on iPad. Open Clearstream in Safari to use it.');
});

// Day 28 (docs/UI.md): only the Home Screen line is left; everywhere else the PiP button or Chrome's checkbox
// speaks for itself, and Settings draws no empty paragraph.
test('P1. guards: Safari on iPhone, the iPhone app\'s web view, a Mac and Android get no line', () => {
  assert.equal(pipLine({ userAgent: IPHONE, standalone: false }), BUTTON);
  assert.equal(pipLine({ userAgent: IPHONE, standalone: true, rn: true }), BUTTON);
  assert.equal(pipLine({ userAgent: IPAD, standalone: false, displayStandalone: true, maxTouchPoints: 0 }), BUTTON);
  assert.equal(pipLine({ vendor: 'Google Inc.', userAgent: 'Mozilla/5.0 (Linux; Android 15) Mobile Chrome/142', standalone: undefined, displayStandalone: true }), BUTTON);
});

test('P1. desktop Chrome: its checkbox says "tab" and no line repeats it; Settings draws the line only when there is one', () => {
  const line = pipLine({ vendor: 'Google Inc.', userAgent: 'Mozilla/5.0 (X11; Linux x86_64) Chrome/142', chrome: true });
  assert.equal(line, '');
  const settings = harness.between('export default function draw(', '\n}\n', SYSTEM);
  assert.match(settings, /Keep playing in Picture in Picture when I switch tabs/);
  assert.match(settings, /pipSettingsHelp\(\) \? h\("p", \{ class: "muted small" \}, pipSettingsHelp\(\)\) : null/);
});
