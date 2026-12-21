'use strict';
// Day 9 review fixes, web player (docs/IOS-PLAYBACK.md "Day 9 review fixes (web)"). The real openPlayer in the shared
// harness (tests/player_harness.js), and the real greedy feed and loader (app.js's greedy block, as greedy_cache.cjs).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d9_review_web.cjs
// R1  a show's kept soundtrack on an episode that plays directly: a remux in that track (the file itself played its
//     default under a menu that said the kept one); a file the NAS can't convert plays its default and says so
// R2  X-Clearstream-Quality: auto on the greedy path and Apple's player: the feed stops at it (one 422 asked for 40
//     fragments a second) and backs off on other failures; the loader hands hls.js the headers; the session asks
//     (askSession, the paused probe, the playing check) go on at the film's own quality
// R3  parking: the greedy app's loading stops while parked and starts again on coming back or play; a held load made
//     out of sight is parked too; a load that never played is no viewer's pause (Apple's player came back paused)
// R4  small truths: an open menu keeps the controls over a playing film for 25 s, not for ever; a kept soundtrack
//     needs a language or a title, and a commentary is one in other languages; sign-out forgets the kept ones; the
//     paused drop's words say what play does
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const harness = require('./player_harness.js');

const SOURCE = fs.readFileSync(path.join(__dirname, '..', 'app', 'static', 'app.js'), 'utf8');
const audioOf = (r) => +/[?&]audio=(\d+)/.exec(r.path)[1];
const low = (r) => /[?&]quality=low(&|$)/.test(r.path);
const LOW_STOPPED = /^Your library stopped preparing the lower quality at (\d+:\d\d)\. Going on at the film’s own quality…$/;
const headersOf = (map) => ({ get: (k) => map[k.toLowerCase()] ?? null });

// ---------- R1: the kept soundtrack on a file that plays directly

const TRACKS = [
  { codec: 'aac', channels: 2, language: 'eng', title: 'English', default: true },
  { codec: 'aac', channels: 2, language: 'spa', title: 'Español', default: false },
];
const SHOW = { title: 'Mr Halfway', id: 'tt8100001', kind: 'series', episodes: [] };
const KEY = 'clearstream.player.audio:viewer:mrhalfway';
const audioLabel = (t) => t.elements.filter((e) => /^Audio track:/.test(e.attrs?.['aria-label'] ?? '')).at(-1)?.attrs['aria-label'];
function directEpisode(info = {}) {
  const t = harness.player({ info: { mode: 'direct', audio: TRACKS, ...info }, context: { nextEpisodeAfter: () => null } });
  t.storage.set(KEY, JSON.stringify({ language: 'spa', title: 'Español', commentary: false }));
  t.ctx.openPlayer({ id: 1, title: 'Mr Halfway S02E02', kind: 'video', mtime: 1 }, null, { title: SHOW, season: 2, episode: 2 }, {});
  return t;
}

test('R1. a kept Spanish on an episode that plays directly: a remux in Spanish, and the menu says what plays', async () => {
  const t = directEpisode();
  await t.flush();
  assert.equal(t.requests.length, 1, `a session in that track (before: the file itself, its English): src ${t.video().src}`);
  assert.equal(audioOf(t.requests[0]), 1);
  assert.equal(audioLabel(t), 'Audio track: Spanish · Stereo');
  await t.answer(); await t.plays(0);
  assert.doesNotMatch(t.note(), /Spanish/, 'nothing to say: it plays Spanish');
});

test('R1. a file the NAS can\'t convert plays its own English, the menu says English, and a note says why', async () => {
  const t = directEpisode({ convertible: false });
  await t.flush();
  assert.equal(t.requests.length, 0);
  assert.equal(t.video().src, '/api/media/1/stream', 'the file itself');
  assert.equal(audioLabel(t), 'Audio track: English · Stereo', 'before: "Spanish" over English');
  await t.plays(0);
  assert.equal(t.note(), 'Your library can’t switch this episode to Spanish. Playing English.');
  assert.ok(JSON.parse(t.storage.get(KEY)).language === 'spa', 'the pick stays for the show');
});

test('R1. guards: the default kept, or nothing kept, plays the file itself as before', async () => {
  for (const kept of [{ language: 'eng', title: 'English' }, null]) {
    const t = harness.player({ info: { mode: 'direct', audio: TRACKS }, context: { nextEpisodeAfter: () => null } });
    if (kept) t.storage.set(KEY, JSON.stringify(kept));
    t.ctx.openPlayer({ id: 1, title: 'Mr Halfway S02E02', kind: 'video', mtime: 1 }, null, { title: SHOW, season: 2, episode: 2 }, {});
    await t.flush();
    assert.equal(t.requests.length, 0, JSON.stringify(kept));
    assert.equal(t.video().src, '/api/media/1/stream');
  }
});

// ---------- R2: X-Clearstream-Quality: auto on the greedy feed and loader

const greedyBlock = SOURCE.slice(SOURCE.indexOf('const greedyKeys'), SOURCE.indexOf('// The player is a full-viewport dialog'));
function greedy() {
  const storage = new Map();
  const ctx = vm.createContext({
    localStorage: { getItem: (k) => storage.get(k) ?? null, setItem: (k, v) => storage.set(k, String(v)), removeItem: (k) => storage.delete(k) },
    URL, Response, AbortController, Promise, Math, JSON, Date, Set, Map, Error, Number,
    location: { href: 'https://nas.test/' }, navigator: { userAgent: 'test', storage: {} }, document: { addEventListener() {} },
    performance: { now: () => Date.now() }, setTimeout,
  });
  vm.runInContext(`${greedyBlock}; this.api = { greedyFeed, greedyLoader, FeedError };`, ctx);
  return ctx.api;
}
function playlist(n) {
  const lines = ['#EXTM3U', '#EXT-X-PLAYLIST-TYPE:VOD'];
  for (let i = 0; i < n; i++) {
    const id = String(i).padStart(5, '0');
    lines.push(`#EXT-X-MAP:URI="init${id}.mp4?playback_token=t"`, '#EXTINF:6.000000,', `seg${id}.m4s?playback_token=t`);
  }
  return { url: '/api/media/hls/abc/index.m3u8?playback_token=t', text: [...lines, '#EXT-X-ENDLIST'].join('\n') };
}
const answer = (status, headers = {}) => ({ ok: status < 300, status, headers: headersOf(headers),
  arrayBuffer: async () => new ArrayBuffer(8) });

test('R2. the feed: a 422 with X-Clearstream-Quality: auto ends it there (one ask, not 40 a second), and says so', async () => {
  const api = greedy();
  const { url, text } = playlist(1200);
  const asked = [], dead = [];
  const feed = api.greedyFeed({ playlist: url, text, name: 'n', store: null,
    fetcher: async (u) => { asked.push(u); await new Promise((r) => setTimeout(r, 20)); return answer(422, { 'x-clearstream-quality': 'auto' }); },
    onDead: (ex) => dead.push(ex), wait: (ms) => new Promise((r) => setTimeout(r, ms)) });
  feed.position(600);
  feed.start();
  await new Promise((r) => setTimeout(r, 500));
  assert.equal(asked.length, 1, `asks in 500 ms (reviewer's probe on 461d1d3: 48 in 1 s): ${asked.length}`);
  assert.equal(dead.length, 1, 'the player hears it at once (a fragment fetched ahead: no loader waits for it)');
  assert.equal(dead[0].status, 422);
  assert.equal(dead[0].headers.get('X-Clearstream-Quality'), 'auto');
  await assert.rejects(feed.get(150, 'media'), (ex) => ex.status === 422 && ex.headers.get('x-clearstream-quality') === 'auto',
    'a later ask gets the same answer');
  feed.destroy();
});

test('R2. the feed: other failures wait before the next fragment, longer each time in a row, or the Retry-After', async () => {
  const api = greedy();
  const { url, text } = playlist(40);
  for (const [status, headers, expected] of [[500, {}, [1000, 2000, 4000, 8000, 8000]], [429, { 'retry-after': '3' }, [3000, 3000, 3000, 3000, 3000]]]) {
    const waits = [];
    let n = 0, feed = null;
    feed = api.greedyFeed({ playlist: url, text, name: 'n', store: null,
      fetcher: async () => { if (++n >= 6) feed.destroy(); return answer(status, headers); },
      wait: (ms) => { waits.push(ms); return Promise.resolve(); } });
    feed.start();
    for (let i = 0; i < 50 && n < 6; i++) await new Promise(setImmediate);
    assert.deepEqual(waits.slice(0, 5), expected, `${status} (before: no wait at all, the next fragment at once)`);
  }
});

test('R2. the loader hands hls.js the answer\'s headers (networkDetails), except a 404\'s (onDead asks the server)', async () => {
  const api = greedy();
  class Base { constructor() { this.stats = { loading: {} }; } abort() {} destroy() {} }
  const errors = [];
  for (const [status, headers] of [[422, { 'x-clearstream-quality': 'auto' }], [429, { 'retry-after': '4' }], [404, { 'x-clearstream-quality': 'auto' }]]) {
    const feed = { get: () => Promise.reject(new api.FeedError(`Fragment failed (${status})`, status, headersOf(headers))), release() {} };
    const Loader = api.greedyLoader(feed, Base);
    new Loader({}).load({ url: '/api/media/hls/abc/seg00003.m4s?playback_token=t' }, {},
      { onError: (error, context, details) => errors.push({ code: error.code, details }) });
  }
  await new Promise(setImmediate);
  assert.equal(errors[0].code, 422);
  assert.equal(errors[0].details?.getResponseHeader('X-Clearstream-Quality'), 'auto', 'before: null');
  assert.equal(errors[0].details.status, 422);
  assert.equal(errors[1].details?.getResponseHeader('retry-after'), '4', 'the guard reads a 429\'s Retry-After');
  assert.equal(errors[2].details, null);
});

test('R2. the feed: held, it fetches nothing (not even a waiting request); let go, it goes on', async () => {
  const api = greedy();
  const { url, text } = playlist(20);
  const asked = [];
  let release = null;
  const feed = api.greedyFeed({ playlist: url, text, name: 'n', store: null,
    fetcher: (u, { signal }) => { asked.push(u.split('?')[0].split('/').pop()); return new Promise((resolve, reject) => {
      release = () => resolve(answer(200));
      signal.addEventListener('abort', () => reject(new Error('aborted')));
    }); },
    wait: () => Promise.resolve() });
  feed.start();
  await new Promise(setImmediate);
  assert.deepEqual(asked, ['init00000.mp4']);
  feed.hold(true); // the fragment on its way is dropped
  const waiting = feed.get(5, 'media');
  for (let i = 0; i < 10; i++) await new Promise(setImmediate);
  assert.deepEqual(asked, ['init00000.mp4'], 'nothing while held');
  feed.hold(false);
  for (let i = 0; i < 10; i++) { await new Promise(setImmediate); release?.(); }
  assert.equal(asked[1], 'init00005.mp4', 'the waiting request first');
  assert.ok((await waiting).byteLength > 0);
  feed.destroy();
});

// ---------- R2: the session asks (Apple's own player, native VOD at the lower quality)

const vod = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8?playback_token=t${i}`,
  start: +/start=([\d.]+)/.exec(r.path)[1], timeline: 'vod', quality: low(r) ? 'low' : 'auto' });
const GPU_GONE = { ok: false, status: 404, headers: { 'x-clearstream-quality': 'auto' } };
// Safari's own player at 10:00 of a converted film, the viewer's Lower chosen and playing; `gone(url)`: the NAS's
// answer to the page's own fetches (the probe's playlist, /stats) once `t.gone` is set.
async function appleLow(gone, options = {}) {
  const t = harness.player({ apple: true, position: 600, session: vod, info: { mode: 'transcode' },
    playlist: (url) => (t.gone ? gone(url) : { ok: true, status: 200 }), ...options });
  t.pick = async (value) => {
    t.elements.find((e) => e.attrs?.role === 'menuitemradio' && e._value === value).emit('click');
    await t.flush();
  };
  await t.open(); await t.answer(); await t.plays(0);
  await t.pick('low');
  assert.ok(low(t.requests.at(-1)), 'the lower quality asked for');
  await t.answer(); await t.plays(0);
  return t;
}

test('R2. Apple\'s player: the playing check\'s /stats 404 with only X-Clearstream-Quality: auto plays the film\'s own quality there', async () => {
  const t = await appleLow((url) => (/\/stats/.test(url) ? GPU_GONE : { ok: true, status: 200 }),
    { intervals: (fn) => fn.toString().includes('stoppedAsked') });
  const asked = t.requests.length;
  t.video().currentTime = 30; t.video().readyState = 4;
  t.gone = true;
  await t.advance(11_000, { answer: false });
  assert.equal(t.requests.length, asked + 1, 'a new session (before: nothing, until Safari gave up)');
  assert.ok(!low(t.requests.at(-1)), t.requests.at(-1).path);
  assert.equal(t.start(t.requests.at(-1)), 630);
  assert.equal(LOW_STOPPED.exec(t.note())?.[1], '10:30');
});

test('R2. Apple\'s player: the paused probe\'s playlist 404 with the header, and a network error\'s /stats ask, the same', async () => {
  const paused = await appleLow(() => GPU_GONE, { intervals: (fn) => fn.toString().includes('probeSession') });
  const v = paused.video();
  v.currentTime = 20; v.paused = true; v.emit('pause');
  await paused.flush();
  const asked = paused.requests.length;
  paused.gone = true;
  await paused.advance(31_000, { answer: false });
  assert.equal(paused.requests.length, asked + 1, 'before: "Reconnecting…", then the lower quality asked for again');
  assert.ok(!low(paused.requests.at(-1)));
  assert.match(paused.note(), LOW_STOPPED);
  assert.doesNotMatch(paused.note(), /Reconnecting/);

  const lost = await appleLow(() => GPU_GONE);
  lost.video().currentTime = 40;
  lost.gone = true;
  const before = lost.requests.length;
  lost.video().error = { code: 2 };
  lost.video().emit('error');
  await lost.flush();
  assert.equal(lost.requests.length, before + 1);
  assert.ok(!low(lost.requests.at(-1)), 'before: a reconnect at the lower quality');
  assert.match(lost.note(), LOW_STOPPED);
});

// ---------- R3: parking

const SPOT = 600;
const vodSession = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8?playback_token=t${i}`, start: 0, timeline: 'vod' });
function leaving(t) {
  t.calls = [];
  const api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => { t.calls.push({ url, method: opts.method ?? 'GET' }); return api(url, opts); };
  t.parks = () => t.calls.filter((c) => /\/park$/.test(c.url)).map((c) => c.url);
  return t;
}
const fireDoc = async (t, name) => { for (const fn of t.docListeners.get(name) || []) fn({}); await t.flush(); };
const hide = async (t) => { t.document.hidden = true; t.document.visibilityState = 'hidden'; await fireDoc(t, 'visibilitychange'); };
const show = async (t) => { t.document.hidden = false; t.document.visibilityState = 'visible'; await fireDoc(t, 'visibilitychange'); };
const pauses = async (t) => { const v = t.video(); v.paused = true; v.emit('pause'); await t.flush(); };

test('R3. the greedy iPhone app parked: its feed and hls.js stop loading first, and load again on coming back and on play', async () => {
  const held = [];
  const feed = { name: 'clearstream-frag:1', stored: 0, complete: false, position() {}, start() {}, destroy() {}, ranges: () => [],
    hold: (on) => held.push(on) };
  const t = leaving(harness.player({ apple: true, position: SPOT, session: vodSession,
    context: { greedyWanted: () => true, greedyFeed: () => feed } }));
  t.ctx.window.ManagedMediaSource = class {};
  await t.open(); await t.answer(); await t.plays(SPOT);
  await pauses(t);
  await hide(t);
  assert.deepEqual(t.parks(), ['/api/media/hls/s0/park']);
  assert.deepEqual(held, [true], 'before: it downloaded on, and its next fragment revived the session at once');
  assert.equal(t.client().loads.stops, 1, 'hls.js too (its 900 s hidden buffer asks the feed)');
  await show(t);
  assert.deepEqual(held, [true, false], 'back: loading again');
  assert.equal(t.client().loads.starts, 1);
  // Played from the lock screen without coming back: loading again too.
  await pauses(t);
  await hide(t);
  assert.deepEqual(held, [true, false, true]);
  const v = t.video(); v.paused = false; v.emit('play');
  await t.flush();
  assert.deepEqual(held, [true, false, true, false]);
  // A film it has all of: nothing to stop.
  feed.complete = true;
  await show(t); await pauses(t); await hide(t);
  assert.equal(held.length, 4);
  assert.equal(t.parks().length, 3);
});

test('R3. a load made out of sight and held paused (the device took the decoders) is parked too', async () => {
  const t = leaving(harness.player({ apple: true, position: SPOT, session: vodSession }));
  await t.open(); await t.answer(); await t.plays(SPOT);
  await pauses(t);
  await hide(t);
  assert.deepEqual(t.parks(), ['/api/media/hls/s0/park']);
  await t.decodeError(); // out of sight: the device's (leftFailed), loaded again paused, as a new session
  await t.answer();
  assert.equal(t.requests.length, 2);
  const v = t.video();
  v.emit('loadedmetadata');
  await t.flush();
  assert.deepEqual(t.parks(), ['/api/media/hls/s0/park', '/api/media/hls/s1/park'], 'before: s1 held its places out of sight');
  assert.equal(v.paused, true);
});

test('R3. Apple\'s player on a flapping link: a load that never played is no viewer\'s pause, so the film comes back playing', async () => {
  let offline = false;
  const t = harness.player({ apple: true, position: SPOT,
    playlist: () => { if (offline) throw new TypeError('Failed to fetch'); return { ok: true, status: 200 }; },
    session: (r, i) => (offline ? Object.assign(new Error('network'), { status: 0 }) : vodSession(r, i)) });
  await t.open(); await t.answer(); await t.plays(10);
  const lose = async () => { const v = t.video(); v.error = { code: 2 }; v.emit('error'); v.error = null; await t.flush(); };
  await lose(); // the link drops while it plays
  await t.advance(3000);
  assert.equal(t.requests.length, 2);
  // The link is back for a moment: the new session's playlist is read (its position in place, at loadedmetadata),
  // but its play never started (the element stays paused: nothing came to play), and the link drops again.
  const v = t.video();
  v.paused = true;
  let plays = 0;
  const play = v.play.bind(v);
  v.play = () => { plays += 1; return play(); };
  v.emit('loadedmetadata');
  await t.flush();
  await lose();
  await t.advance(20000); // and is back
  assert.equal(t.requests.length, 3);
  assert.ok(plays >= 1, 'the next load plays (before: held paused, as if the viewer had paused it)');
  assert.equal(v.paused, false, 'the film plays on: the viewer never paused it');
});

// ---------- R4: small truths

// A phone: no hover, and the controls' own 3 s sleep runs.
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
  t.tap = async (node) => {
    t.dialog().emit('pointerdown', { target: node, pointerType: 'touch' });
    node.emit('click', { detail: 1 });
    await t.flush();
  };
  return t;
}

test('R4. an open menu over a playing film keeps the controls about 25 s, not for ever; paused, until it is closed', async () => {
  const t = await phonePlayer();
  await t.tap(t.button('Playback speed'));
  await t.advance(23_000);
  assert.equal(t.menu('Playback speed').open, true, 'still read (d9_followup M1)');
  await t.advance(10_000);
  assert.equal(t.menu('Playback speed').open, false, 'closed with the controls (before: open over the film for ever)');
  assert.equal(t.awake(), false);
  // A tap meanwhile starts the time again.
  await t.tap(t.button('Playback speed'));
  await t.advance(20_000);
  t.dialog().emit('pointermove', { target: t.video(), pointerType: 'touch' });
  await t.advance(20_000);
  assert.equal(t.menu('Playback speed').open, true, 'a move 20 s in: 25 s more');
  // Paused: as long as it is open.
  const paused = await phonePlayer();
  const v = paused.video(); v.paused = true; v.emit('pause');
  await paused.tap(paused.button('Playback speed'));
  await paused.advance(120_000);
  assert.equal(paused.menu('Playback speed').open, true);
  assert.equal(paused.awake(), true);
});

test('R4. a kept soundtrack: a commentary in other languages is never the nearest; a pick with no language or title is not kept', async () => {
  const showPlayer = (tracks) => {
    const t = harness.player({ info: { mode: 'remux', audio: tracks }, context: { nextEpisodeAfter: () => null } });
    return t;
  };
  const episode = async (t, tracks) => {
    t.info.audio = tracks;
    const asked = t.requests.length;
    t.ctx.openPlayer({ id: 1, title: 'Mr Halfway S02E03', kind: 'video', mtime: 1 }, null, { title: SHOW, season: 2, episode: 3 }, {});
    await t.flush();
    return t.requests[asked];
  };
  for (const title of ['Kommentar', 'Commentaire du réalisateur', 'Comentario del director', 'Commento', 'Komentarz']) {
    const t = showPlayer(TRACKS);
    t.storage.set(KEY, JSON.stringify({ language: 'ger', title: 'Deutsch', commentary: false }));
    const tracks = [TRACKS[0], { codec: 'aac', channels: 2, language: 'ger', title, default: false },
      { codec: 'aac', channels: 2, language: 'ger', title: 'Stereo', default: false }];
    assert.equal(audioOf(await episode(t, tracks)), 2, `${title}: the German soundtrack, not its commentary (before: track 1)`);
  }
  // A track with neither: nothing to find it by in the next episode. The earlier pick goes too.
  const untagged = [TRACKS[0], { codec: 'aac', channels: 2, default: false }];
  const t = showPlayer(untagged);
  t.storage.set(KEY, JSON.stringify({ language: 'spa', title: 'Español', commentary: false }));
  await episode(t, untagged);
  await t.answer(); await t.plays(0);
  const untaggedChoice = t.menu('Audio track').element.children.find(child => child._value === 1);
  assert.ok(untaggedChoice, 'the untagged second soundtrack, excluding navigation controls');
  await t.choose('Audio track', untaggedChoice.textContent);
  assert.equal(t.storage.get(KEY), undefined, `before: ${t.storage.get(KEY)}`);
  // An old stored pick with neither is ignored (it matched the first untitled, untagged track).
  t.storage.set(KEY, JSON.stringify({ language: null, title: null, commentary: false }));
  assert.equal(audioOf(await episode(t, untagged)), 0);
});

test('R4. sign-out forgets this account\'s kept soundtracks on this device, and only them', () => {
  const at = SOURCE.indexOf('function forgetAudioPicks(');
  assert.ok(at > 0, 'app.js has forgetAudioPicks');
  const fn = SOURCE.slice(at, SOURCE.indexOf('\nasync function signOut(', at));
  const signOut = SOURCE.slice(SOURCE.indexOf('async function signOut('), SOURCE.indexOf('$("#logout-btn")'));
  // Day 41 round 6: for the account it signed out (taken before the await; a 401 meanwhile may have changed state.username).
  assert.match(signOut, /\buser = state\.username[,;][\s\S]*forgetAudioPicks\(user\)/, 'signOut calls it');
  const keys = new Map([[KEY, '1'], ['clearstream.player.audio:viewer:other', '1'], ['clearstream.player.audio:someone:mrhalfway', '1'], ['clearstream.cache.budgetGb', '2']]);
  const localStorage = { get length() { return keys.size; }, key: (i) => [...keys.keys()][i] ?? null, removeItem: (k) => keys.delete(k) };
  const ctx = vm.createContext({ localStorage });
  vm.runInContext(`${fn}; this.forget = forgetAudioPicks;`, ctx);
  ctx.forget('viewer');
  assert.deepEqual([...keys.keys()], ['clearstream.player.audio:someone:mrhalfway', 'clearstream.cache.budgetGb']);
});

test('R4. the paused drop\'s words say what play does (the loading stopped; before: "the film will go on when it\'s back")', () => {
  const at = SOURCE.indexOf('const PAUSE_DROPPED = ');
  const words = /const PAUSE_DROPPED = "([^"]+)"/.exec(SOURCE.slice(at, at + 200))[1];
  assert.equal(words, '. The connection dropped; it will load again when you press play.');
  // The branch that says it stops the loading, and play starts it again (engineIdle's `resume`).
  const idle = SOURCE.slice(SOURCE.indexOf('const engineIdle = '), SOURCE.indexOf('const opts = { signal: engineEvents.signal };'));
  assert.match(idle, /PAUSE_DROPPED[\s\S]*client\.stopLoad\(\)/);
  assert.match(idle, /const resume = [\s\S]*client\.startLoad\(-1\)/);
});
