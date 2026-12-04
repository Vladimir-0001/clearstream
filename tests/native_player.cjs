// The iPhone app's own player (mobile/README.md "Native player"; app/static/native.js, app.js openPlayer's handOff).
// Inside the app (build 6 on: the bridge has __clearView.play, and the server's app_player is on) the page still
// starts the film, then hands its source to the app's player and closes. The app makes the film's server calls
// (mobile/src/server.ts); native.js tells it what the page learns later and watches the start (the merge desk's
// review of #418: S1-S6, N2).
'use strict';
const { test, afterEach, mock } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { pathToFileURL } = require('node:url');
const { player } = require('./player_harness.js');

const NATIVE = pathToFileURL(path.join(__dirname, '..', 'app', 'static', 'native.js')).href;
const APP_JS = fs.readFileSync(path.join(__dirname, '..', 'app', 'static', 'app.js'), 'utf8');
const START_MIN_MS = +/START_MIN_MS = (\d+)/.exec(APP_JS)[1];

const realNow = Date.now, realFetch = globalThis.fetch;
afterEach(() => { Date.now = realNow; globalThis.fetch = realFetch; mock.timers.reset(); });
const lastVideo = (t) => t.elements.filter((e) => e.tag === 'video' && e.attrs.preload === 'auto').at(-1);

// The app's bridge as the page sees it (mobile/src/bridge.ts): play() hands a film over and keeps the listener.
function fakeApp({ accepts = true } = {}) {
  const app = { films: [], told: [], heard: null };
  app.play = (film, listener) => { app.films.push(film); app.heard = listener; return accepts; };
  app.tell = (o) => { app.told.push(o); return true; };
  app.metas = () => app.told.filter((o) => o.type === 'meta');
  return app;
}

async function handed({ session = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8?playback_token=tok`, start: 0, timeline: 'vod', duration: 5657.12 }),
  app = fakeApp(), display = null, late = false, credits = null, open = {}, subtitles = [], vtt = () => 'WEBVTT\n', appPlayer = true, take = true, nativeJs = null } = {}) {
  const calls = [], fetched = [];
  try { mock.timers.enable({ apis: ['setTimeout'] }); } catch { /* a second player in the same test */ } // native.js's timers
  const t = player({ apple: true, session, imports: { '/static/native.js': nativeJs ?? await import(NATIVE) },
    context: { __clearView: app, pressPlay: (...a) => calls.push({ url: 'pressPlay', a }), sheetFor: (title) => ({ title }), nextEpisodeAfter: () => null, epShort: (s, e) => `S${s} E${e}` } });
  t.ctx.state.appPlayer = appPlayer; // the server's app_player (setIdentity)
  // The end card's rule, outside the player's slice.
  vm.runInContext(APP_JS.slice(APP_JS.indexOf('const UP_NEXT_SECONDS'), APP_JS.indexOf('function nextEpisodeAfter(')), t.ctx);
  // native.js is a module of the page's own realm: it reads the page's clock and fetch, here the harness's.
  Date.now = () => t.now();
  globalThis.fetch = async (url, opts) => {
    fetched.push(String(url));
    const m = /\/subtitles\/(\w+)\.vtt/.exec(url);
    return m ? { ok: true, text: async () => vtt(m[1], fetched.length) } : t.ctx.fetch(url, opts);
  };
  let releaseDisplay;
  const shown = late ? new Promise((resolve) => { releaseDisplay = () => resolve(display); }) : Promise.resolve(display);
  const base = t.ctx.api;
  t.ctx.api = (url, opts = {}) => {
    calls.push({ url, method: opts.method || 'GET', json: opts.json });
    if (url === '/api/media/1/display') return display ? shown : base(url, opts);
    if (url === '/api/media/1/subtitles') return Promise.resolve(subtitles);
    if (url === '/api/media/1/credits') return Promise.resolve(credits);
    if (url.startsWith('/api/media/2/playback-info')) return base('/api/media/1/playback-info', opts);
    if (url === '/api/playback/2') return base('/api/playback/1', opts);
    if (url.startsWith('/api/media/2/hls?')) return Promise.resolve({ session: 'n0', playlist: '/api/media/hls/n0/index.m3u8?playback_token=t2', start: 0, timeline: 'vod' });
    return base(url, opts);
  };
  // The page's own close handler (app.js "dialogs"): the player's destroy runs on close.
  t.dialog().addEventListener('close', () => { t.ctx.state.playerToken = null; t.ctx.state.player?.destroy(); t.ctx.state.player = null; });
  await t.open(open);
  await t.answer();
  await t.flush();
  if (take && app?.heard) app.heard({ type: 'taken' }); // the app took the film (NativePlayer, at once)
  const server = () => calls.filter((c) => (c.url === '/api/playback/1' && c.method === 'PUT') || c.url.startsWith('/api/media/hls/'));
  return { t, app, calls, fetched, server, releaseDisplay, puts: () => calls.filter((c) => c.url === '/api/playback/1' && c.method === 'PUT') };
}

test('inside the app, the ready playlist goes to the app\'s player with what its server calls need; the web player closes', async () => {
  const { t, app, calls } = await handed();
  assert.equal(app.films.length, 1, 'the film was handed to the app');
  const film = app.films[0];
  assert.equal(film.src, '/api/media/hls/s0/index.m3u8?playback_token=tok', 'the playlist with its own playback token, nothing added');
  assert.deepEqual([film.id, film.session, film.offset, film.duration, film.at, film.paused], [1, 's0', 0, 5657.12, 0, false]);
  assert.equal(t.dialog().open, false, 'the web player closed');
  assert.ok(!t.video()?.src, 'Safari\'s <video> was never given the film');
  assert.ok(!calls.some((c) => c.method === 'DELETE'), 'the session the app plays was not ended');
});

test('S3: while the app makes the film\'s server calls, the page makes none (one owner)', async () => {
  const { t, app, server } = await handed();
  app.heard({ type: 'first' });
  for (const s of [100, 110, 120]) { app.heard({ type: 'time', t: s, playing: true }); await t.advance(10000); }
  app.heard({ type: 'pause', t: 121 });
  app.heard({ type: 'seek', t: 300 });
  app.heard({ type: 'close', t: 301 });
  await t.flush();
  assert.deepEqual(server(), [], 'no PUT, no /stats, no DELETE from the page');
});

test('S3: when the app says it can\'t (its events marked `page`), the page saves (5 s, pause, close), asks /stats and ends the session', async () => {
  const { t, app, puts, calls } = await handed();
  app.heard({ type: 'time', t: 5, playing: true, page: true });
  await t.flush();
  assert.equal(puts().length, 0, 'N3: nothing saved before the first frame');
  app.heard({ type: 'first' });
  await t.advance(5000);
  app.heard({ type: 'time', t: 100, playing: true, page: true });
  await t.flush();
  assert.equal(puts().at(-1)?.json.position, 100);
  app.heard({ type: 'time', t: 101, playing: true, page: true });
  await t.flush();
  assert.equal(puts().length, 1, 'not again within 5 s');
  app.heard({ type: 'pause', t: 107, page: true });
  await t.flush();
  assert.equal(puts().at(-1).json.position, 107);
  assert.ok(calls.some((c) => c.url === '/api/media/hls/s0/stats?playing=true'));
  app.heard({ type: 'close', t: 108, page: true });
  await t.flush();
  assert.equal(puts().at(-1).json.position, 108);
  assert.ok(calls.some((c) => c.url === '/api/media/hls/s0' && c.method === 'DELETE'));
});

test('the start\'s timings reach the NAS as the web player\'s do, marked as the app\'s engine, once', async () => {
  const { t, app, calls } = await handed();
  app.heard({ type: 'first' });
  app.heard({ type: 'first' });
  await t.flush();
  const starts = calls.filter((c) => c.url === '/api/media/1/diagnostic' && c.json?.event === 'start');
  assert.equal(starts.length, 1);
  assert.equal(starts[0].json.engine, 'app');
  assert.ok(Number.isInteger(starts[0].json.start_playing_ms));
});

test('S1: a /display answer after the hand-off reaches the app: the title, and the next episode, which then plays on', async () => {
  const display = { title: 'Show', subtitle: 'S1 · E1', season: 1, episode: 1,
    next: { media_id: 2, season: 1, episode: 2, title: 'Show' }, next_status: { state: 'ready', media_id: 2, season: 1, episode: 2 } };
  const { t, app, calls, releaseDisplay } = await handed({ display, late: true });
  assert.equal(app.films[0].next, null, 'handed over before /display answered');
  releaseDisplay();
  await t.flush();
  const meta = app.metas().at(-1);
  assert.equal(meta?.title, 'Show');
  assert.equal(meta?.sub, 'S1 E1');
  assert.equal(meta?.next, 'Next episode S1 E2');
  app.heard({ type: 'first' });
  app.heard({ type: 'ended', t: 5656 });
  await t.flush();
  assert.ok(app.told.some((o) => o.type === 'stop'), 'the app steps aside first');
  assert.ok(!calls.some((c) => c.url.startsWith('/api/media/2/')), 'the next one waits for the app\'s last save');
  app.heard({ type: 'stopped' });
  await t.flush();
  assert.equal(app.films.length, 2, 'the next file started on the page and was handed over in turn');
  assert.equal(app.films[1].src, '/api/media/hls/n0/index.m3u8?playback_token=t2');
});

test('S6: the credits reach the app, and the end card counts down 15 s of playing into them, as the web player does', async () => {
  const display = { title: 'Show', subtitle: 'S1 · E1', season: 1, episode: 1,
    next: { media_id: 2, season: 1, episode: 2, title: 'Show' }, next_status: { state: 'ready', media_id: 2, season: 1, episode: 2 } };
  const { t, app } = await handed({ display, credits: { start: 5300 } });
  app.heard({ type: 'first' });
  app.heard({ type: 'time', t: 70, playing: true });
  await t.flush();
  const meta = app.metas().at(-1);
  assert.equal(meta.credits, 5300, 'the app\'s watch point counts closing in the credits as watched');
  assert.equal(meta.nextAt, 5300, 'Next shows from the credits');
  app.heard({ type: 'time', t: 5301, playing: true });
  app.heard({ type: 'time', t: 5310, playing: true });
  await t.flush();
  assert.ok(!app.told.some((o) => o.type === 'stop'), 'not before 15 s');
  app.heard({ type: 'time', t: 5317, playing: true });
  await t.flush();
  assert.ok(app.told.some((o) => o.type === 'stop'), 'after 15 s of credits, on to the next');
});

test('S6: a touch in the app\'s player starts the autoplay count again', async () => {
  const { t, app } = await handed();
  t.ctx.state.unattended = 3;
  app.heard({ type: 'touch' });
  assert.equal(t.ctx.state.unattended, 0);
});

test('S2: an app that never takes the film, or never shows its first frame, gives it back to the web player', async () => {
  const { t, app } = await handed({ take: false });
  mock.timers.tick(3000);
  await t.flush();
  assert.equal(t.ctx.state.webPlay, 1, 'not taken within 3 s');
  assert.equal(t.dialog().open, true, 'the web player opened again');
  const second = await handed();
  mock.timers.tick(START_MIN_MS);
  await second.t.flush();
  assert.ok(second.app.told.some((o) => o.type === 'stop'), 'no first frame within the web player\'s own start limit');
  second.app.heard({ type: 'stopped' });
  await second.t.flush();
  assert.equal(second.t.ctx.state.webPlay, 1);
  await second.t.answer();
  await second.t.flush();
  assert.match(String(lastVideo(second.t)?.src), /\/api\/media\/hls\/s1\/index\.m3u8/, 'Safari plays it');
  assert.equal(app.films.length, 1);
});

test('S2: a copy the app can\'t play comes back to the web player after the app\'s last save', async () => {
  const { t, app, calls } = await handed();
  app.heard({ type: 'first' });
  app.heard({ type: 'failed', t: 42, error: 'The operation could not be completed' });
  await t.flush();
  assert.ok(app.told.some((o) => o.type === 'stop'));
  assert.ok(calls.some((c) => c.url === '/api/media/1/diagnostic' && c.json?.event === 'native_failed'));
  assert.equal(t.dialog().open, false, 'waits for the app\'s "stopped" (its save and the session\'s end)');
  app.heard({ type: 'stopped' });
  await t.flush();
  assert.equal(t.ctx.state.webPlay, 1);
  assert.equal(t.dialog().open, true, 'the web player opened again');
  await t.answer();
  await t.flush();
  assert.equal(app.films.length, 1, 'never handed to the app again');
  assert.match(String(lastVideo(t)?.src), /\/api\/media\/hls\/s1\/index\.m3u8/);
});

test('S2: native.js failing to run gives the film to the web player, not a dead end', async () => {
  const { t, app } = await handed({ nativeJs: { default: () => { throw new Error('boom'); } } });
  await t.answer();
  await t.flush();
  assert.equal(app.films.length, 0);
  assert.equal(t.ctx.state.webPlay, 1);
  assert.match(String(lastVideo(t)?.src), /index\.m3u8/, 'Safari plays it');
});

test('S5: a track still being read goes to the app a window at a time (never the whole of it again), a seek asks at once', async () => {
  const subtitles = [{ id: 'en', label: 'English', language: 'en', auto: 'any' }, { id: 'es', label: 'Spanish', language: 'es' }];
  const vtt = (id, n) => `WEBVTT\n\nNOTE clearstream-partial\n\n00:00:0${n % 10}.000 --> 00:00:0${n % 10}.500\nline ${n}`;
  const { t, app, calls, fetched } = await handed({ subtitles, vtt });
  await t.flush();
  assert.deepEqual(app.told.find((o) => o.type === 'subs'), { type: 'subs', list: [{ id: 'en', label: 'English' }, { id: 'es', label: 'Spanish' }], on: 'en' });
  mock.timers.tick(15000);
  await t.flush();
  const sent = app.told.filter((o) => o.type === 'cues');
  assert.equal(sent.length, 2);
  assert.ok(sent.every((o) => o.add === true && (o.vtt.match(/-->/g) || []).length === 1), 'each message one window, added to what the app holds');
  const asked = fetched.filter((u) => u.includes('/subtitles/en.vtt')).length;
  app.heard({ type: 'seek', t: 1200 });
  await t.flush();
  assert.equal(fetched.filter((u) => u.includes('/subtitles/en.vtt')).length, asked + 1);
  assert.ok(fetched.at(-1).includes('at=1200.0'));
  app.heard({ type: 'sub', id: 'es' });
  await t.flush();
  assert.equal(calls.find((c) => c.url === '/api/playback/1/tracks')?.json.subtitle.id, 'es');
});

test('N2: with the server\'s app_player off, the app\'s build plays in the web player (and keeps greedy)', async () => {
  const { t, app } = await handed({ appPlayer: false });
  assert.equal(app.films.length, 0);
  assert.equal(t.dialog().open, true);
  assert.match(String(t.video()?.src), /index\.m3u8/);
});

test('guard: a browser (no app bridge) plays in the web player as before', async () => {
  const { t, app } = await handed({ app: null });
  assert.equal(app, null);
  assert.equal(t.dialog().open, true);
  assert.match(String(t.video()?.src), /index\.m3u8/);
});

test('greedy (the app\'s hls.js cache) stays off only when the app has its own player and the server allows it', () => {
  const at = APP_JS.indexOf('function greedyWanted(');
  const fn = APP_JS.slice(at, APP_JS.indexOf('\n}\n', at) + 2);
  const run = (bridge, appPlayer = true) => vm.runInNewContext(`${fn}; greedyWanted()`, {
    greedyPref: (k, d) => d, greedyKeys: {}, navigator: { userAgent: 'x' }, inAppShell: () => true, __clearView: bridge, state: { appPlayer } });
  assert.equal(run({ play() {} }), false);
  assert.equal(run({}), true);
  assert.equal(run({ play() {} }, false), true, 'N2: the switch off brings greedy back');
});

test('N7 (guard): a Get & play film\'s outside artwork reaches the app through the server\'s own art route', async () => {
  const { app } = await handed({ open: { art: 'https://images.example/backdrop.jpg' } });
  assert.match(app.films[0].art, /^\/api\/entertainment\/art\?u=https%3A%2F%2Fimages\.example%2Fbackdrop\.jpg/);
});

test('#418 re-check S1: signed out or switched mid-film, the page never saves, reopens or follows it as the new account', async () => {
  const { t, app, puts } = await handed();
  app.heard({ type: 'first' });
  await t.advance(5000);
  t.ctx.state.username = t.ctx.state.username === 'someone-else' ? 'another' : 'someone-else'; // B signed in (no reload)
  app.heard({ type: 'pause', t: 900, page: true }); // the app's save was refused (B's cookie, A's token)
  await t.flush();
  assert.equal(puts().length, 0, 'A\'s watch point never lands in B\'s Continue watching');
  assert.ok(app.told.some((o) => o.type === 'stop'), 'the app\'s player is stopped');
  app.heard({ type: 'failed', error: 'stats 404' }); // another account's session
  await t.flush();
  assert.notEqual(t.ctx.state.webPlay, 1, 'A\'s film never reopens in the web player as B');
  assert.equal(t.dialog().open, false);
});

test('#418 re-check S2: an app that takes the film after the web player opened is told to stop at once', async () => {
  const { t, app } = await handed({ take: false });
  mock.timers.tick(3000);
  await t.flush();
  assert.equal(t.dialog().open, true, 'the web player opened again');
  const stops = app.told.filter((o) => o.type === 'stop').length;
  app.heard({ type: 'taken' }); // late: two players would play
  assert.equal(app.told.filter((o) => o.type === 'stop').length, stops + 1);
});

test('#418 re-check B1: the app\'s end-card floor is the web player\'s (the mobile suite reads only the app\'s files)', () => {
  const ts = fs.readFileSync(path.join(__dirname, '..', 'mobile', 'src', 'player.ts'), 'utf8');
  assert.equal(+/UP_NEXT_FLOOR = ([\d.]+)/.exec(ts)[1], +/const UP_NEXT_FLOOR = ([\d.]+)/.exec(APP_JS)[1]);
});
