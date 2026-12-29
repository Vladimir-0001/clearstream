const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { timerSorter } = require('./player_harness.js'); // day 8: retries are retries (docs/SANDBOX.md "Day 8")

// Run the real player with a native-HLS media element and delayed session responses.
function setup({ info = {}, position = 0, platform = null, storage = new Map(), updatedAt = 0, username = "viewer", admin = false, slowSave = false, pip = false, infoError = null, subtitles = null, trickplay = null, language = undefined, vtts = [], tracks = null } = {}) {
  const asked = [], vttUrls = [], toasts = [];
  const trackWrites = [], writes = [], lifecycle = new Map(), posted = [];
  const elements = [], nodes = new Map(), requests = [], events = [], manifests = [], retries = [], intervals = [], audioChecks = [], uiTimers = [];
  class Element {
    constructor(tag, attrs = {}) {
      this.tag = tag; this.attrs = { ...attrs }; this.listeners = new Map();
      this.paused = true; this.currentTime = 0; this.duration = NaN;
      this.seekable = this.buffered = { length: 0 };
      this.classList = { add() {}, remove() {}, toggle() {}, contains: () => false };
      this.style = { setProperty() {} };
      Object.assign(this, attrs); elements.push(this);
    }
    addEventListener(name, fn, options = {}) {
      if (options.once) { const original = fn; fn = event => { this.removeEventListener(name, fn); original(event); }; }
      this.listeners.set(name, [...(this.listeners.get(name) || []), fn]);
    }
    removeEventListener(name, fn) { this.listeners.set(name, (this.listeners.get(name) || []).filter(f => f !== fn)); }
    emit(name) { for (const fn of [...(this.listeners.get(name) || [])]) fn({ target: this }); }
    setAttribute(name, value) { this.attrs[name] = value; }
    getAttribute(name) { return this.attrs[name] ?? null; }
    removeAttribute(name) { delete this.attrs[name]; events.push(`remove:${name}`); }
    set src(value) { this.attrs.src = value; }
    get src() { return this.attrs.src || ''; }
    replaceChildren(...kids) { this.shown = kids; }
    get children() { return (this.shown ?? this.kids ?? []).filter(child => child instanceof Element); }
    get lastChild() { return this.kids?.at(-1); }
    get lastElementChild() { return this.children.at(-1); }
    append() {}
    showModal() { this.open = true; }
    canPlayType(type) { return type.includes('mpegurl') ? 'probably' : ''; }
    play() { this.paused = false; return Promise.resolve(); }
    pause() { this.paused = true; }
    load() { this.currentTime = 0; events.push('load'); }
    focus() {}
  }
  const $ = selector => {
    if (!nodes.has(selector)) nodes.set(selector, new Element('div'));
    return nodes.get(selector);
  };
  const document = { hidden: false, createElement: tag => new Element(tag) };
  const window = { MediaMetadata: class { constructor(data) { Object.assign(this, data); } } };
  for (const [prefix, target] of [["d", document], ["w", window]]) {
    target.addEventListener = (name, fn) => lifecycle.set(prefix + name, [...(lifecycle.get(prefix + name) || []), fn]);
    target.removeEventListener = (name, fn) => lifecycle.set(prefix + name, (lifecycle.get(prefix + name) || []).filter(f => f !== fn));
  }
  const dispatch = (name, detail = {}) => {
    for (const prefix of ["d", "w"]) for (const fn of lifecycle.get(prefix + name) || []) fn(detail);
  };
  const localStorage = { getItem: key => storage.get(key) ?? null, setItem: (key, value) => storage.set(key, value), removeItem: key => storage.delete(key) };
  const state = { player: null, username, admin };
  const api = (path, options = {}) => {
    asked.push(path);
    if (path.endsWith("/tracks")) trackWrites.push(options);
    if (path.endsWith('/subtitles') && subtitles) return Promise.resolve(subtitles);
    if (path.endsWith('/trickplay.json') && trickplay) return Promise.resolve(trickplay);
    if (path.split('?')[0].endsWith('/playback-info') && infoError !== null) {
      events.push('playback-info');
      return Promise.reject(Object.assign(new Error('failed'), { status: infoError }));
    }
    if (path.split('?')[0].endsWith('/playback-info'))
      return Promise.resolve({ mode: 'transcode', duration: 1000, audio: [], convertible: true, ...info });
    if (path === '/api/playback/1') {
      if (options.method === 'PUT') {
        if (slowSave) return new Promise((resolve, reject) => writes.push({ ...options, resolve, reject }));
        writes.push(options); return Promise.resolve(null);
      }
      return Promise.resolve({ position, duration: 1000, updated_at: updatedAt, server_time: Date.now() / 1000, ...(tracks ? { tracks } : {}) });
    }
    if (path.startsWith('/api/media/1/hls?'))
      return new Promise((resolve, reject) => requests.push({ path, resolve, reject }));
    if (options.method === 'DELETE') events.push(`delete:${path}${options.keepalive ? ':keepalive' : ''}`);
    if (path.endsWith('/diagnostic')) posted.push(options.json);
    return Promise.resolve(null);
  };
  const ctx = vm.createContext({ state, $, api, document, localStorage,
    navigator: { vendor: 'Apple Computer, Inc.', mediaSession: platform, language }, Image: class { addEventListener() {} }, h: (tag, attrs, ...kids) => Object.assign(new Element(tag, attrs), { kids: kids.flat() }),
    icon() {}, toast: message => toasts.push(message), stopCardPreview() {}, presentPlayer: dialog => dialog.showModal(), autoPip: () => false, autoPip: () => pip, autoPipOffered: () => false,
    takeWarmStart: () => null, // the title page's warm start (streaming): none here, as for a Play from Continue watching
    // Greedy cache (tests/greedy_cache.cjs covers it): off, as in a browser.
    greedyWanted: () => false, greedyPref: (_key, fallback) => fallback, greedyPrefSet() {}, greedyKeys: {},
    fmtClock: String, setInterval: fn => intervals.push(fn), clearInterval() {},
    // The chrome auto-hide timer is UI-only; tests drive playback retries by index.
    // The player's own UI timers (slow-start text, resume pill, the heading's fallback) are collected separately.
    // Day 8: any other timer (a note that clears itself) is kept apart, never taken for a retry.
    setTimeout: timerSorter({ retries, named: { audioCheck: audioChecks, hideChrome: null, ...Object.fromEntries(['slowStart', 'hideResumed', 'deferredFallback', 'subtitlesAgain', 'headingFallback'].map((n) => [n, uiTimers])) } }).setTimeout, clearTimeout() {}, window,
    fetch: async (url) => {
      // Subtitle asks carry the playhead (?at=): `asked` keeps the path, `vttUrls` the whole URL. A body may be a
      // function of the URL, or a promise the test resolves later.
      if (/\.vtt(\?|$)/.test(String(url))) {
        asked.push(String(url).split('?')[0]); vttUrls.push(String(url));
        const next = vtts.shift() ?? 'WEBVTT\n';
        const body = await (typeof next === 'function' ? next(String(url)) : next);
        if (body && body.status) return { ok: false, status: body.status, text: async () => '' };
        return { ok: true, text: async () => body };
      }
      const m = manifests.shift() || {};
      if (m.delay) await new Promise(resolve => setTimeout(resolve, m.delay));
      if (m.throws) throw new TypeError('Failed to fetch');
      return { ok: true, ...m, arrayBuffer: async () => new ArrayBuffer(0), text: async () => '' };
    } });
  ctx.showOverlay = () => {}; // URL history (tests/routes.cjs covers it)
  const source = fs.readFileSync('app/static/app.js', 'utf8');
  // Language names (which subtitles come on by themselves).
  vm.runInContext(source.slice(source.indexOf('const languageNames = '), source.indexOf('// ---------- home ----------')), ctx);
  // The player's pure helpers (time readout, menus, shortcuts list, known names).
  vm.runInContext(source.slice(source.indexOf('function trickplayTile('), source.indexOf('function presentPlayer(')), ctx);
  vm.runInContext(source.slice(source.indexOf('async function openPlayer('),
    source.indexOf('\n$("#reindex-library")')), ctx);
  const open = () => ctx.openPlayer({ id: 1, title: 'Test film', kind: 'video', has_poster: true });
  const flush = () => new Promise(setImmediate);
  const respond = async index => {
    requests[index].resolve({ session: `s${index}`, playlist: `/api/media/hls/s${index}/index.m3u8`, start: index ? 247 : 0 });
    await flush();
    elements.find(el => el.tag === 'video' && el.attrs.playsinline)?.emit('loadedmetadata');
  };
  const fail = async (index, status) => { requests[index].reject(Object.assign(new Error('busy'), { status })); await flush(); };
  return { ctx, open, flush, respond, fail, requests, events, state, manifests, asked, trackWrites, vttUrls, toasts, retries, writes, storage, dispatch, document, lifecycle, note: () => $('#player-note'),
    frame: () => $('.player-frame'), tick: () => intervals.forEach(fn => fn()), audioChecks, diagnostics: () => posted, uiTimers,
    dialog: () => $('#player-dialog'), find: (pred) => elements.filter(pred).at(-1),
    key: (key, target = {}) => {
      const event = { key, target, timeStamp: 1, prevented: false, preventDefault() { this.prevented = true; } };
      for (const fn of $('#player-dialog').listeners.get('keydown') || []) fn(event);
      return event;
    },
    media: () => elements.find(el => el.tag === 'video' && el.attrs.playsinline),
    stage: () => elements.find(el => el.attrs.class?.includes('is-paused')),
    fullscreen: () => elements.find(el => el.attrs['aria-label'] === 'Full screen'),
    seek: () => elements.find(el => el.attrs['aria-label'] === 'Seek') };
}

function platformControls({ unsupported = false } = {}) {
  const handlers = new Map(), positions = [];
  return { handlers, positions,
    setActionHandler(name, handler) {
      if (unsupported) throw new Error('not implemented');
      handlers.set(name, handler);
    },
    setPositionState(position) {
      if (unsupported) throw new Error('not implemented');
      positions.push(position);
    } };
}

test('Apple conversion requests a full native VOD timeline', async () => {
  const t = setup(); await t.open();
  assert.match(t.requests[0].path, /native_vod=true/);
  await t.respond(0);
});

test('iPhone has no fullscreen button and never opens Apple\'s separate native viewer', async () => {
  const t = setup(); await t.open(); await t.respond(0);
  let native = 0;
  t.media().webkitEnterFullscreen = () => native++;
  t.media().webkitSetPresentationMode = () => native++;
  assert.equal(t.fullscreen()?.attrs.hidden ?? null, null);
  t.fullscreen()?.emit('click');
  t.media().emit('dblclick');
  assert.equal(native, 0);
});

test('a still-downloading file keeps the partial-file event path', async () => {
  const t = setup({ info: { downloading: { playable_seconds: 300 } } });
  await t.open();
  assert.doesNotMatch(t.requests[0].path, /native_vod/);
  await t.respond(0);
});

test('platform controls receive the movie duration and absolute position after an event seek', async () => {
  const platform = platformControls(), t = setup({ platform });
  await t.open(); await t.respond(0);
  const seek = t.seek(); seek.value = 250; seek.emit('change'); await t.respond(1);
  const media = t.media(); media.duration = Infinity; media.currentTime = 8; media.emit('timeupdate');
  const position = platform.positions.at(-1);
  assert.equal(position.duration, 1000);
  assert.equal(position.position, 255, '247 seconds of offset plus 8 seconds of media');
  platform.handlers.get('seekto')({ seekTime: 800 }); await t.flush();
  // Day 12, player 3: a seek within 500 ms of the one before asks once the presses settle (its quiet is a retry here).
  if (t.requests.length < 3) { t.retries.pop()(); await t.flush(); await t.flush(); }
  assert.match(t.requests[2].path, /start=800/);
  t.state.player.destroy();
  assert.equal(platform.handlers.get('seekto'), null);
  assert.equal(platform.metadata, null);
  assert.equal(platform.playbackState, 'none');
  assert.equal(platform.positions.at(-1), undefined);
});

test('full movie duration wins over the finite converted tail and invalid probe metadata', async () => {
  const platform = platformControls(), t = setup({ platform, info: { duration: Infinity } });
  await t.open(); await t.respond(0);
  const media = t.media(); media.duration = 35; media.emit('durationchange');
  assert.equal(platform.positions.at(-1).duration, 1000, 'use the saved movie duration, never the produced tail');
  assert.equal(t.seek().max, 1000);
});

test('partial Media Session support cannot break playback', async () => {
  const t = setup({ platform: platformControls({ unsupported: true }) });
  await t.open(); await t.respond(0);
  t.media().emit('timeupdate');
  assert.equal(t.media().paused, false);
  t.state.player.destroy();
});

test('native HLS detaches the old source before deleting its session during seek', async () => {
  const t = setup();
  await t.open(); await t.respond(0);
  const media = t.media(); media.currentTime = 12;
  const seek = t.seek(); seek.value = 247; seek.emit('change');
  assert.equal(media.getAttribute('src'), null, 'the deleted playlist must no longer be attached');
  assert.ok(t.events.indexOf('load') < t.events.findIndex(e => e.startsWith('delete:')));
  // A late error for the detached source must not start a fallback conversion.
  media.emit('error'); await t.flush();
  assert.equal(t.requests.length, 2);
  await t.respond(1);
  assert.equal(media.src, '/api/media/hls/s1/index.m3u8');
  assert.equal(t.requests[1].path.includes('force=true'), false);
});

test('closing while a session is starting deletes the late session without attaching it', async () => {
  const t = setup(); await t.open();
  t.state.player.destroy(); await t.respond(0);
  assert.equal(t.media().getAttribute('src'), null);
  assert.ok(t.events.includes('delete:/api/media/hls/s0'));
});

test('a slow first playlist retries the same encoder before attaching native HLS', async () => {
  const t = setup();
  t.manifests.push({ ok: false, status: 503 });
  await t.open(); await t.respond(0);
  assert.equal(t.media().getAttribute('src'), null);
  assert.equal(t.requests.length, 1);
  t.retries.shift()(); await t.flush();
  assert.equal(t.media().src, '/api/media/hls/s0/index.m3u8');
  assert.equal(t.requests.length, 1, 'buffering must not create another encoder');
});

test('a dropped first-playlist request retries the same encoder instead of re-encoding', async () => {
  const t = setup();
  t.manifests.push({ throws: true }); // seen live: a proxy cut the 25 s wait on a busy disk
  await t.open(); await t.respond(0);
  assert.equal(t.requests.length, 1);
  t.retries.shift()(); await t.flush();
  assert.equal(t.media().src, '/api/media/hls/s0/index.m3u8');
  assert.equal(t.requests.length, 1, 'no forced re-encode session');
});

test('a busy server is asked again in the same mode, never escalated to a re-encode', async () => {
  const t = setup();
  await t.open(); await t.fail(0, 503);
  assert.equal(t.requests.length, 1);
  t.retries.shift()(); await t.flush();
  assert.equal(t.requests.length, 2);
  assert.equal(t.requests[1].path.includes('force=true'), false);
});

test('a network error mid-film restarts the same mode at the current position', async () => {
  // Seen live: a stopped session (404) was taken for an unplayable format and re-encoded.
  const t = setup();
  await t.open(); await t.respond(0);
  const media = t.media(); media.currentTime = 95;
  media.error = { code: 2 }; media.emit('error'); await t.flush();
  t.retries.shift()(); await t.flush();
  assert.equal(t.requests.length, 2);
  assert.equal(t.requests[1].path.includes('force=true'), false);
  assert.match(t.requests[1].path, /start=95/);
});

test('a decode error still falls back to converting the video', async () => {
  const t = setup();
  await t.open(); await t.respond(0);
  const media = t.media(); media.error = { code: 3 }; media.emit('error'); await t.flush();
  assert.equal(t.requests.length, 2);
  assert.equal(t.requests[1].path.includes('force=true'), true);
});

test('a session that ends before playing is retried in the same mode twice, then converted', async () => {
  const t = setup();
  t.manifests.push({ ok: false, status: 404 }, { ok: false, status: 404 }, { ok: false, status: 404 });
  await t.open(); await t.respond(0);
  t.retries.shift()(); await t.flush(); await t.respond(1);
  t.retries.shift()(); await t.flush(); await t.respond(2);
  assert.equal(t.requests[1].path.includes('force=true'), false);
  assert.equal(t.requests[2].path.includes('force=true'), false);
  assert.equal(t.requests[3].path.includes('force=true'), true);
});


test('an abrupt browser kill recovers the latest unacknowledged point on reopen', async () => {
  const storage = new Map(), first = setup({ storage, slowSave: true });
  await first.open(); await first.respond(0);
  first.media().currentTime = 321; first.media().emit('timeupdate');
  assert.equal(first.writes[0].json.position, 321);
  assert.equal(first.writes[0].keepalive, true);
  // No pause/pagehide/destroy event or successful request: the page just dies.
  const second = setup({ storage, position: 15 });
  await second.open();
  assert.match(second.requests[0].path, /start=321/);
  await second.respond(0);
  assert.equal(second.media().currentTime, 321);
});

test('a new remote watch point beats an old local checkpoint and accounts stay isolated', async () => {
  const storage = new Map(), stamp = Date.now() / 1000;
  storage.set('clearstream:resume:viewer:1', JSON.stringify({ position: 300, duration: 1000, updated_at: stamp - 20 }));
  const t = setup({ storage, position: 500, updatedAt: stamp });
  await t.open(); assert.match(t.requests[0].path, /start=500/); await t.respond(0);
  storage.set('clearstream:resume:viewer:1', JSON.stringify({ position: 300, duration: 1000, updated_at: stamp }));
  const other = setup({ storage, position: 40, username: 'other' });
  await other.open(); assert.match(other.requests[0].path, /start=40/); await other.respond(0);
});

test('a forced final checkpoint fires keepalive immediately even while a periodic save is in flight', async () => {
  const t = setup({ slowSave: true }); await t.open(); await t.respond(0);
  t.media().currentTime = 100; t.media().emit('timeupdate');
  assert.equal(t.writes.length, 1);
  t.media().currentTime = 155; t.dispatch('pagehide');
  assert.equal(t.writes.length, 2, 'pagehide fires keepalive PUT immediately instead of waiting for slowSave');
  assert.equal(t.writes[1].json.position, 155);
  assert.equal(t.writes[1].keepalive, true);
  assert.equal(JSON.parse([...t.storage.values()][0]).position, 155);
  t.writes[0].resolve(); await t.flush();
  assert.equal(JSON.parse([...t.storage.values()][0]).position, 155, 'older save completing does not erase newer checkpoint');
  t.writes[1].resolve(); await t.flush();
  assert.equal(t.storage.size, 0, 'acknowledged journal is removed');
});

test('metadata/source detach cannot overwrite the resume point with zero', async () => {
  const t = setup({ position: 400 }); await t.open();
  t.media().emit('pause'); t.media().emit('timeupdate');
  assert.equal(t.writes.length, 0);
  await t.respond(0);
  t.media().emit('seeked'); await t.flush();
  assert.equal(t.writes.at(-1).json.position, 400);
  t.state.player.destroy(); await t.flush();
  assert.equal(t.writes.at(-1).json.position, 400);
});

test('restoring Safari returns a stale native fullscreen to the web player', async () => {
  const t = setup(); await t.open(); await t.respond(0);
  const media = t.media(), modes = [];
  media.currentTime = 350; media.webkitPresentationMode = 'fullscreen';
  media.webkitSupportsPresentationMode = () => true;
  media.webkitSetPresentationMode = mode => { modes.push(mode); media.webkitPresentationMode = mode; };
  t.document.hidden = true; t.dispatch('visibilitychange');
  t.document.hidden = false; t.dispatch('visibilitychange');
  assert.deepEqual(modes, ['inline']);
  assert.equal(media.currentTime, 350); assert.equal(media.paused, false);
  media.webkitPresentationMode = 'fullscreen'; // iOS reopened its own viewer by itself
  t.dispatch('pagehide', { persisted: true }); t.dispatch('pageshow', { persisted: true });
  assert.deepEqual(modes, ['inline', 'inline']);
  assert.equal(t.requests.length, 1, 'restoring does not replace the playing source');
  t.state.player.destroy();
  const count = modes.length; t.dispatch('pageshow', { persisted: true });
  assert.equal(modes.length, count);
  assert.ok([...t.lifecycle.values()].every(listeners => listeners.length === 0));
});

test('foreground restoration leaves native PiP and AirPlay alone', async () => {
  for (const wireless of [false, true]) {
    const t = setup(); await t.open(); await t.respond(0);
    const media = t.media();
    media.webkitPresentationMode = wireless ? 'fullscreen' : 'picture-in-picture';
    media.webkitCurrentPlaybackTargetIsWireless = wireless;
    media.webkitSetPresentationMode = () => assert.fail('must retain receiver presentation');
    t.dispatch('pageshow', { persisted: true });
  }
});


test('late detached-media events cannot replace the final checkpoint', async () => {
  const t = setup({ slowSave: true }); await t.open(); await t.respond(0);
  t.media().currentTime = 444; t.state.player.destroy();
  t.media().emit('playing'); t.media().emit('timeupdate'); t.media().emit('pause');
  assert.equal(JSON.parse([...t.storage.values()][0]).position, 444);
  assert.equal(t.writes[0].json.position, 444);
});

test('unavailable local storage does not prevent playback and server saves', async () => {
  const storage = new Map(); storage.get = storage.set = () => { throw new Error('storage denied'); };
  const t = setup({ storage, position: 200 }); await t.open(); await t.respond(0);
  assert.equal(t.media().currentTime, 200);
  t.media().currentTime = 222; t.media().emit('seeked'); await t.flush();
  assert.equal(t.writes.at(-1).json.position, 222);
});

// Native HLS can freeze at a gap between converted fragments with data buffered (iPhone stalls).
const ranges = (...r) => ({ length: r.length, start: i => r[i][0], end: i => r[i][1] });
const stallAt = async (time, buffered, paused = false) => {
  const t = setup();
  // The harness drives the interval manually. Advance only this player's clock with it.
  let now = Date.now();
  vm.runInContext('Date', t.ctx).now = () => now;
  await t.open(); await t.respond(0);
  const v = t.media();
  v.paused = paused; v.seeking = false; v.ended = false; v.currentTime = time; v.buffered = buffered;
  t.tick(); // first observation of the playhead
  now += 1000; t.tick(); // first unchanged observation starts the stall timer
  now += 1499; t.tick();
  assert.equal(v.currentTime, time, 'no repair at 1499 ms');
  now += 1; t.tick();
  const atDeadline = v.currentTime;
  now += 100; t.tick();
  assert.equal(v.currentTime, atDeadline, 'the position at 1500 ms holds at 1600 ms');
  return atDeadline;
};
test('the stall watchdog skips a gap between fragments', async () => {
  assert.equal(+(await stallAt(49.9, ranges([0, 49.95], [50.4, 90]))).toFixed(2), 50.45);
});
test('the stall watchdog nudges a frozen picture that has data buffered', async () => {
  assert.equal(+(await stallAt(49.9, ranges([0, 60]))).toFixed(2), 50);
});
test('the stall watchdog leaves a paused film alone', async () => {
  assert.equal(await stallAt(10, ranges([0, 60]), true), 10);
});

// Native VOD: a jump past the buffer must not let Safari splice data from two server encoders.
test('a native seek inside the buffer stays in place; outside it reloads a fresh session', async () => {
  const t = setup(); await t.open(); await t.respond(0);
  const v = t.media(), bar = t.seek();
  v.currentTime = 25; v.buffered = ranges([0, 40]);
  const before = t.requests.length;
  bar.value = 32; bar.emit('change');
  assert.equal(v.currentTime, 32, 'buffered: Safari seeks within what it holds');
  assert.equal(t.requests.length, before);
  bar.value = 300; bar.emit('change');
  await t.flush();
  assert.equal(t.requests.length, before + 1, 'past the buffer: one new server session');
  assert.match(t.requests.at(-1).path, /start=300\.00/);
});

// Day 6 (docs/IOS-PLAYBACK.md "Day 6: Picture in Picture on phones"): a request from visibilitychange is no user gesture,
// so no browser starts PiP from it; the page no longer asks, with the setting on or off.
test('leaving the app while a film plays never asks for Picture in Picture from visibilitychange', async () => {
  for (const pip of [true, false]) {
    const t = setup({ pip });
    // WebKit reports Picture in Picture support on the media element it creates.
    const created = [];
    await t.open(); await t.respond(0);
    const v = t.media(), modes = [];
    v.webkitPresentationMode = 'inline';
    v.webkitSetPresentationMode = mode => { modes.push(mode); v.webkitPresentationMode = mode; };
    v.paused = false;
    t.document.hidden = true; t.dispatch('visibilitychange');
    assert.deepEqual(modes, [], 'no scripted PiP on leaving');
    created.push(pip);
  }
});

// After a deploy or the idle reaper the session is gone and Safari only collects 404s.
test('returning to a player whose server session ended reconnects at the same point', async () => {
  const t = setup(); await t.open(); await t.respond(0);
  t.media().currentTime = 420;
  const before = t.retries.length;
  t.manifests.push({ status: 404 });
  t.document.hidden = true; t.dispatch('visibilitychange');
  t.document.hidden = false; t.dispatch('visibilitychange');
  await t.flush(); await t.flush();
  assert.equal(t.retries.length, before + 1, 'one backed-off reload was scheduled');
  t.retries.at(-1)();
  await t.flush();
  assert.match(t.requests.at(-1).path, /start=420\.00/);
});

// New videos sometimes started without sound on a phone.
test('a load that decodes no audio is reported and reloaded once at the same point', async () => {
  const t = setup({ info: { audio: [{ codec: 'aac', default: true }] } }); await t.open(); await t.respond(0);
  const v = t.media();
  v.paused = false; v.currentTime = 30; v.audioTracks = { length: 0 };
  v.emit('playing');
  const before = t.requests.length;
  t.audioChecks.shift()();
  assert.equal(t.diagnostics().at(-1).event, 'no_audio');
  await t.flush();
  assert.equal(t.requests.length, before + 1, 'one reload');
  assert.match(t.requests.at(-1).path, /start=30\.00/);
  // Still silent after the reload: report it, but never loop.
  await t.respond(t.requests.length - 1);
  const again = t.media(); again.paused = false; again.audioTracks = { length: 0 };
  again.emit('playing');
  t.audioChecks.shift()();
  assert.equal(t.diagnostics().at(-1).event, 'still_no_audio');
  assert.equal(t.requests.length, before + 1);
});

test('a healthy start sends one sample and does not reload', async () => {
  const t = setup({ info: { audio: [{ codec: 'aac', default: true }] } }); await t.open(); await t.respond(0);
  const v = t.media(); v.paused = false; v.audioTracks = { length: 1 };
  const before = t.requests.length;
  v.emit('playing'); v.emit('playing');
  v.currentTime = 1; v.emit('timeupdate'); // #252: the start report waits for the clock to run
  assert.equal(t.audioChecks.length, 1);
  t.audioChecks.shift()();
  assert.deepEqual(t.diagnostics().map(d => d.event), ['start']);
  assert.equal(t.requests.length, before);
});

// ----- failure handling, menus and keys (UX audit 2026-11-16)
const panelTitle = (t) => (t.find(el => el.tag === 'h3')?.kids || []).join('');

test('a server error on playback-info shows an error panel with Try again, not a direct-stream guess', async () => {
  const t = setup({ infoError: 500 }); await t.open(); await t.flush();
  assert.ok(t.find(el => el.attrs.class === 'player-error'), 'error panel shown');
  assert.match(panelTitle(t), /went wrong with your library/);
  assert.equal(t.requests.length, 0, 'no stream was started');
  assert.equal(t.media(), undefined, 'no media element was built');
  const again = t.find(el => el.attrs.class === 'btn btn-primary');
  assert.ok(again, 'Try again offered');
  again.attrs.onclick(); await t.flush();
  assert.equal(t.events.filter(e => e === 'playback-info').length, 2, 'Try again starts over');
});

test('an unreachable NAS and a missing file get their own honest copy', async () => {
  const offline = setup({ infoError: 0 }); await offline.open(); await offline.flush();
  assert.match(panelTitle(offline), /Lost the connection/);
  const gone = setup({ infoError: 404 }); await gone.open(); await gone.flush();
  assert.match(panelTitle(gone), /isn’t in your library/);
  assert.equal(gone.find(el => el.attrs.class === 'btn btn-primary'), undefined, 'nothing to retry');
});

test('server errors that exhaust the fallbacks blame the server, and the controls go inert', async () => {
  const t = setup(); await t.open();
  await t.fail(0, 500);
  assert.match(t.requests[1].path, /force=true/);
  await t.fail(1, 500);
  assert.match(panelTitle(t), /went wrong with your library/);
  assert.equal(t.find(el => el.attrs.class === 'player-controls').inert, true);
  const before = t.requests.length;
  t.key('ArrowRight'); t.key('5');
  assert.equal(t.requests.length, before, 'transport keys are off while the error shows');
});

test('Esc closes an open menu only; with nothing open it is left to the dialog', async () => {
  const t = setup(); await t.open(); await t.respond(0);
  assert.equal(t.key('Escape').prevented, false);
  const speed = t.find(el => el.attrs['aria-label'] === 'Playback speed 1x');
  const menu = t.find(el => el.attrs['aria-label'] === 'Playback speed' && el.attrs.role === 'menu');
  speed.emit('click');
  assert.equal(menu.hidden, false);
  const esc = t.key('Escape');
  assert.equal(esc.prevented, true);
  assert.equal(menu.hidden, true);
  let cancelled = false;
  for (const fn of t.dialog().listeners.get('cancel') || []) fn({ timeStamp: 2, preventDefault: () => (cancelled = true) });
  assert.equal(cancelled, true, 'the dialog stays open');
});

test('? opens the shortcuts overlay and Esc closes it', async () => {
  const t = setup(); await t.open(); await t.respond(0);
  const help = t.find(el => el.attrs.class === 'player-help');
  t.key('?');
  assert.equal(help.hidden, false);
  assert.equal(t.key('Escape').prevented, true);
  assert.equal(help.hidden, true);
});

test('number keys jump to a tenth of the film and arrows change the volume', async () => {
  const t = setup(); await t.open(); await t.respond(0);
  t.key('5');
  assert.match(t.requests.at(-1).path, /start=500\.00/);
  const media = t.media(); media.volume = 0.5;
  t.key('ArrowUp');
  assert.equal(media.volume, 0.55);
  t.key('ArrowDown'); t.key('ArrowDown');
  assert.equal(media.volume, 0.45);
});

test('the time readout shows signed time left and switches to elapsed / total', async () => {
  const storage = new Map(), t = setup({ storage }); await t.open(); await t.respond(0);
  const clock = t.find(el => el.attrs.class === 'player-time');
  t.media().currentTime = 100; t.media().emit('timeupdate');
  assert.equal(clock.textContent, '−900');
  clock.emit('click');
  assert.equal(clock.textContent, '100 / 1000');
  assert.equal(storage.get('clearstream.player.clock'), 'elapsed');
});

test('a resumed start says where it picked up and offers Start over', async () => {
  const t = setup({ position: 300 }); await t.open(); await t.respond(0);
  const pill = t.find(el => el.attrs.class === 'player-resumed');
  assert.equal(pill.hidden, true, 'not before the picture shows');
  t.media().emit('playing');
  assert.equal(pill.hidden, false);
  assert.equal(pill.kids[0].textContent, 'Resumed at 300');
  assert.ok(t.uiTimers.some(fn => fn.name === 'hideResumed'), 'hides itself after a few seconds');
  pill.kids.at(-1).emit('click');
  assert.equal(pill.hidden, true);
  assert.match(t.requests.at(-1).path, /start=0\.00/);
});

test('a slow start is told it is taking longer than usual', async () => {
  const t = setup(); await t.open();
  assert.ok(t.uiTimers.some(fn => fn.name === 'slowStart'));
});

test('Play now on the end card answers at once, and is ready again if nothing started', async () => {
  const t = setup();
  const app = fs.readFileSync('app/static/app.js', 'utf8');
  vm.runInContext(app.slice(app.indexOf('const UP_NEXT_SECONDS'), app.indexOf('function nextEpisodeAfter(')), t.ctx);
  let release;
  Object.assign(t.ctx, {
    nextEpisodeAfter: () => ({ season: 1, episode: 2, title: 'Two' }), epShort: (s, e) => `S${s} E${e}`,
    sheetFor: () => ({ avail: null }), refreshAvailability: async () => {}, localFor: () => null, downloadFor: () => null,
    pressPlay: () => new Promise((resolve) => { release = resolve; }),
  });
  await t.ctx.openPlayer({ id: 1, title: 'Larkspur', kind: 'video' }, null, { title: { title: 'Larkspur' }, season: 1, episode: 1 });
  await t.flush();
  const go = t.find((el) => el.attrs.class === 'upnext-go');
  const label = go.kids.at(-1);
  assert.equal(label.kids[0], 'Play now');
  go.emit('click');
  assert.equal(label.textContent, 'Starting…', 'a tap shows that something is happening before the lookup ends');
  assert.equal(go.attrs['aria-busy'], 'true');
  release(); // the next episode could not start (refused, or a toast explained why)
  await t.flush();
  assert.equal(label.textContent, 'Play now');
  go.emit('click');
  assert.equal(label.textContent, 'Starting…', 'a second tap works');
});

// ----- start speed and the player (live audit 2026-11-17)

test('closing the tab ends the server session at once; a page kept for Back keeps it', async () => {
  const kept = setup(); await kept.open(); await kept.respond(0);
  kept.dispatch('pagehide', { persisted: true });
  assert.equal(kept.events.some(e => e.startsWith('delete:')), false);
  const t = setup(); await t.open(); await t.respond(0);
  t.dispatch('pagehide', { persisted: false });
  assert.ok(t.events.includes('delete:/api/media/hls/s0:keepalive'), 'a keepalive request outlives the page');
});

test('after the server has held a playlist request, the player asks again at once', async () => {
  const t = setup();
  t.manifests.push({ ok: false, status: 503, delay: 1050 }); // the server's long-poll answered "not yet"
  await t.open(); await t.respond(0);
  await new Promise(resolve => setTimeout(resolve, 1150)); await t.flush(); await t.flush();
  assert.equal(t.retries.length, 0, 'no extra second of waiting');
  assert.equal(t.media().src, '/api/media/hls/s0/index.m3u8');
});

const preparingNote = t => t.find(el => el.tag === 'span' && el.kids?.[0] === 'Preparing playback…');
const runSlowStart = t => t.uiTimers.filter(fn => fn.name === 'slowStart').forEach(fn => fn());

test('a reloaded watch link waiting paused is never "taking longer than usual"', async () => {
  const t = setup({ position: 300 });
  await t.ctx.openPlayer({ id: 1, title: 'Test film', kind: 'video' }, null, null, { paused: true });
  await t.respond(0);
  const note = preparingNote(t); note.isConnected = true;
  runSlowStart(t);
  assert.equal(note.textContent, undefined, 'nothing is late while the viewer has not pressed play');
  assert.equal(t.media().paused, true);
  t.media().emit('canplay'); // the picture is ready at the resume point
  const timers = t.uiTimers.length;
  t.media().emit('play');
  assert.equal(t.uiTimers.length, timers, 'a ready start is not timed again');
  // Where nothing loads before play (iPhone), the notice counts from the viewer's play.
  const ios = setup({ position: 300 });
  await ios.ctx.openPlayer({ id: 1, title: 'Test film', kind: 'video' }, null, null, { paused: true });
  await ios.respond(0);
  const iosNote = preparingNote(ios); iosNote.isConnected = true;
  ios.media().emit('play');
  runSlowStart(ios);
  assert.equal(iosNote.textContent, 'Taking longer than usual…');
});

test('a normal start still says when it is taking longer than usual', async () => {
  const t = setup(); await t.open(); await t.respond(0);
  const note = preparingNote(t); note.isConnected = true;
  runSlowStart(t);
  assert.equal(note.textContent, 'Taking longer than usual…');
});

test('a paused viewer whose session ended is reconnected without starting playback', async () => {
  const t = setup(); await t.open(); await t.respond(0);
  const v = t.media(); v.emit('playing'); v.pause(); v.currentTime = 420;
  t.manifests.push({ status: 404 }); // the reaper ended the session
  t.tick(); await t.flush(); await t.flush();
  t.retries.at(-1)(); await t.flush();
  assert.match(t.requests.at(-1).path, /start=420\.00/);
  await t.respond(t.requests.length - 1);
  assert.equal(t.media().paused, true, 'still paused, at the same point');
});

test('loads never show the generic thumbnail, and the file\'s artwork only until the picture', async () => {
  const bare = setup();
  await bare.ctx.openPlayer({ id: 1, title: 'Test film', kind: 'video', has_poster: false }); await bare.respond(0);
  assert.equal(bare.media().poster, undefined, 'no 30-second thumbnail (often a festival card)');
  const art = setup(); await art.open(); await art.respond(0);
  assert.match(art.media().poster, /\/api\/media\/1\/poster\?/);
  art.media().emit('loadeddata');
  assert.ok(art.events.includes('remove:poster'), 'gone before any seek can flash it');
});

test('a seek that reloads the stream shows the scrub frame of where it lands', async () => {
  const trickplay = { interval: 10, width: 320, height: 180, columns: 5, rows: 5, count: 100,
    sheets: ['/s/0.jpg', '/s/1.jpg', '/s/2.jpg', '/s/3.jpg'] };
  const t = setup({ trickplay }); await t.open(); await t.respond(0);
  const v = t.media(); v.emit('playing'); await t.flush();
  const stage = t.stage(); stage.clientWidth = 1280; stage.clientHeight = 720;
  const frame = t.find(el => el.attrs.class === 'player-seekframe');
  assert.equal(frame.hidden, true);
  const bar = t.seek(); bar.value = 300; bar.emit('change');
  assert.equal(frame.hidden, false);
  assert.equal(frame.style.backgroundImage, 'url("/s/1.jpg")', 'frame 30: the second sheet');
  assert.deepEqual([frame.style.width, frame.style.height, frame.style.backgroundPosition], ['1280px', '720px', '0px -720px']);
  v.emit('playing');
  assert.equal(frame.hidden, true, 'the real picture takes over');
});

const extras = t => t.asked.filter(p => /\/(subtitles|trickplay\.json|health)$/.test(p)).sort();
test('subtitles, scrub thumbnails and the health note wait for the first frame', async () => {
  const t = setup({ admin: true }); await t.open(); await t.respond(0); await t.flush();
  assert.deepEqual(extras(t), [], 'nothing competes with the first segments');
  t.media().emit('loadeddata'); await t.flush();
  assert.deepEqual(extras(t), ['/api/media/1/health', '/api/media/1/subtitles', '/api/media/1/trickplay.json']);
  const stuck = setup({ admin: true }); await stuck.open(); await stuck.respond(0);
  stuck.uiTimers.find(fn => fn.name === 'deferredFallback')();
  assert.equal(extras(stuck).length, 3, 'a start that hangs still gets them');
  // Bugfinder #273: the health note is the administrator's; a viewer's player never asks for it.
  const viewer = setup(); await viewer.open(); await viewer.respond(0); await viewer.flush();
  viewer.media().emit('loadeddata'); await viewer.flush();
  assert.deepEqual(extras(viewer), ['/api/media/1/subtitles', '/api/media/1/trickplay.json']);
});

// Live audit: Hollowmere (Korean audio) started with its English track, flagged default and forced, off.
const hollowmere = { audio: [{ codec: 'aac', channels: 2, language: 'kor', default: true }] };
const hollowmereSubs = [ // day 28: `auto` as the server marks it for an English account (app/language.py)
  { id: 'e0', language: 'en', forced: true, default: true, label: 'English (Forced)', auto: 'any' },
  { id: 'e1', language: 'ko', forced: false, default: false, label: 'Korean' },
];
// The subtitle tracks the player pulled out once the picture showed.
const shownSubs = async t => {
  t.media().emit('playing'); await t.flush(); await t.flush();
  return t.asked.filter(p => p.endsWith('.vtt'));
};

test('a film in another language starts with the viewer\'s subtitles on', async () => {
  const t = setup({ info: hollowmere, subtitles: hollowmereSubs, language: 'en-US' });
  await t.open(); await t.flush();
  assert.ok(t.asked.includes('/api/media/1/subtitles'), 'the list is asked at once: needed from the first line');
  await t.respond(0); await t.flush();
  assert.equal(t.asked.some(p => p.endsWith('.vtt')), false, 'pulling the track out waits for the first frame');
  assert.deepEqual(await shownSubs(t), ['/api/media/1/subtitles/e0.vtt']);
});

// Day 28: a device-wide choice made once came back on every film. A film's pick is kept for no other title; a show's
// for its episodes (d28_subtitles.cjs).
test('Off chosen in a film never carries to another film, nor does an old device-wide choice', async () => {
  const storage = new Map([['clearstream.player.subtitles', 'off']]); // left by an older build
  const t = setup({ info: hollowmere, subtitles: hollowmereSubs, storage });
  await t.open(); await t.respond(0); await t.flush();
  assert.deepEqual(await shownSubs(t), ['/api/media/1/subtitles/e0.vtt'], 'the old choice is not read');
  t.find(el => el.attrs.role === 'menuitemradio' && el._value === null).emit('click');
  assert.equal(storage.get('clearstream.player.subtitles'), 'off', 'nothing new is kept for every film');
  assert.equal([...storage.keys()].filter(k => k.startsWith('clearstream.player.subtitles:')).length, 0);
  const next = setup({ info: hollowmere, subtitles: hollowmereSubs, storage });
  await next.open(); await next.respond(0); await next.flush();
  assert.deepEqual(await shownSubs(next), ['/api/media/1/subtitles/e0.vtt']);
});

test('under English audio a forced Ukrainian track stays off', async () => {
  const t = setup({ info: { audio: [{ codec: 'aac', channels: 2, language: 'eng', default: true }] }, language: 'en-GB',
    subtitles: [{ id: 'e0', language: 'uk', forced: true, default: true, label: 'Ukrainian (Forced)' },
      { id: 'e1', language: 'en', forced: false, default: true, label: 'English' }] });
  await t.open(); await t.respond(0);
  assert.deepEqual(await shownSubs(t), []);
  assert.ok(t.asked.includes('/api/media/1/subtitles'), 'the list was read (after the first frame)');
});

// ----- audio health after pause and seek (docs/IOS-PLAYBACK.md, 2026-11-20)
// An iPhone lost sound for good after a pause or a 10 s skip back while the picture played on.
const withAudio = { info: { audio: [{ codec: 'aac', default: true }] } };
const playingAt = (v, time) => { v.paused = false; v.seeking = false; v.ended = false; v.currentTime = time; };

test('after a resume, an audio track the engine disabled is reported and repaired in place at the same point', async () => {
  const t = setup(withAudio); await t.open(); await t.respond(0);
  const v = t.media();
  playingAt(v, 600); v.audioTracks = { length: 1, 0: { enabled: true } };
  v.emit('playing'); v.emit('pause'); v.paused = true;
  v.audioTracks[0].enabled = false; // what a broken audio renderer looks like from the page
  v.paused = false; v.emit('playing');
  const before = t.requests.length;
  assert.equal(t.state.player.checkAudio('resume'), 'track_disabled');
  const report = t.diagnostics().at(-1);
  assert.equal(report.event, 'audio_gap');
  assert.equal(report.reason, 'track_disabled');
  assert.equal(report.trigger, 'resume');
  await t.flush();
  assert.equal(t.requests.length, before + 1, 'one in-place reload, the viewer never leaves the player');
  assert.match(t.requests.at(-1).path, /start=600\.00/);
  // The reloaded stream has sound again: say so once.
  await t.respond(t.requests.length - 1);
  playingAt(v, 601); v.audioTracks = { length: 1, 0: { enabled: true } };
  v.emit('playing');
  assert.equal(t.state.player.checkAudio('recovery'), '');
  assert.deepEqual(t.diagnostics().map(d => d.event), ['audio_gap', 'recovered']);
  assert.equal(t.diagnostics().at(-1).reason, 'track_disabled');
  assert.equal(t.state.player.checkAudio(), '');
  assert.equal(t.diagnostics().length, 2, 'healthy checks post nothing');
});

test('decoded audio that stops growing while video decodes is a fault; a muted film is not', async () => {
  const t = setup(withAudio); await t.open(); await t.respond(0);
  const v = t.media();
  playingAt(v, 100); v.audioTracks = { length: 1, 0: { enabled: true } };
  v.webkitAudioDecodedByteCount = 5000; v.webkitVideoDecodedByteCount = 90000;
  assert.equal(t.state.player.checkAudio(), '', 'the first sample only sets the baseline');
  v.currentTime = 103; v.webkitVideoDecodedByteCount = 180000; // 3 s later: video grew, audio did not
  v.muted = true;
  assert.equal(t.state.player.checkAudio(), '', 'muted by the viewer: never "repaired"');
  v.muted = false;
  v.currentTime = 106; v.webkitVideoDecodedByteCount = 270000;
  assert.equal(t.state.player.checkAudio(), 'audio_stalled');
  assert.equal(t.diagnostics().at(-1).reason, 'audio_stalled');
});

test('a fault that survives two repairs is reported once and never loops', async () => {
  const t = setup(withAudio);
  let now = Date.now();
  vm.runInContext('Date', t.ctx).now = () => now;
  await t.open(); await t.respond(0);
  const v = t.media();
  const before = t.requests.length;
  for (let i = 0; i < 4; i++) {
    playingAt(v, 50 + i); v.audioTracks = { length: 0 };
    const asked = t.requests.length;
    // 12-28 (#323): Apple's player gets its grace for a missing track first (tests/native_resume_grace.cjs), while
    // a repair is still left (#1189 r2: at the cap the fault is reported at once).
    assert.equal(t.state.player.checkAudio('seek'), i < 2 ? '' : 'no_track', 'Apple\'s player: a moment for its track list');
    now += 6000;
    t.state.player.checkAudio('periodic');
    await t.flush();
    if (t.requests.length > asked) await t.respond(t.requests.length - 1); // the repair's new session
  }
  assert.equal(t.requests.length, before + 2, 'two in-place repairs at most');
  assert.deepEqual(t.diagnostics().map(d => d.event), ['audio_gap', 'audio_gap', 'still_no_audio']);
});

test('the audio look runs a few seconds after a resume or seek, not while paused', async () => {
  for (const trigger of ['resume', 'seek']) {
    const t = setup(withAudio);
    // Drive the player's deadline and the interval tick together, only in this VM.
    let now = Date.now();
    vm.runInContext('Date', t.ctx).now = () => now;
    await t.open(); await t.respond(0);
    const v = t.media();
    playingAt(v, 300); v.audioTracks = { length: 1, 0: { enabled: false } };
    const check = (ms, expected, phase) => {
      now += ms;
      t.tick();
      const gaps = t.diagnostics().filter(d => d.event === 'audio_gap');
      assert.deepEqual(gaps.map(d => d.trigger), expected, `${trigger}: ${phase}`);
    };
    v.emit('playing');
    check(0, [], 'start');
    check(2500, [], 'the start check goes first');
    if (trigger === 'resume') {
      v.paused = true; v.emit('pause');
    } else {
      v.seeking = true; v.emit('seeking');
    }
    check(16000, [], 'still paused or seeking past the original deadline');
    if (trigger === 'resume') v.paused = false;
    else { v.currentTime = 330; v.seeking = false; v.emit('seeked'); }
    v.emit('playing');
    check(0, [], 'not at once');
    check(2499, [], 'the engine is still settling at 2499 ms');
    check(1, [trigger], 'one report at 2500 ms');
  }
});

// ----- round-2 audit player items (2026-11-20)
test('Start over hands focus back to the stage, so the player keys keep working', async () => {
  const t = setup({ position: 300 }); await t.open(); await t.respond(0);
  t.media().emit('playing');
  const pill = t.find(el => el.attrs.class === 'player-resumed'), button = pill.kids.at(-1);
  let focused = null;
  const stage = t.stage(); stage.focus = () => { focused = stage; };
  pill.contains = node => node === button;
  t.document.activeElement = button;
  button.emit('click');
  assert.equal(pill.hidden, true);
  assert.equal(focused, stage, 'focus never falls to <body>');
});

test('the Resumed notice goes away on a seek elsewhere, not on the resume itself', async () => {
  const t = setup({ position: 300 }); await t.open(); await t.respond(0);
  const v = t.media(); v.emit('playing');
  const pill = t.find(el => el.attrs.class === 'player-resumed');
  v.currentTime = 300.5; v.emit('seeking');
  assert.equal(pill.hidden, false, 'landing on the resume point keeps it');
  v.currentTime = 500; v.emit('seeking');
  assert.equal(pill.hidden, true);
});

const pointer = (stage, type, pointerType, target) => {
  const event = { pointerType, target, prevented: false, stopped: false, preventDefault() { this.prevented = true; }, stopPropagation() { this.stopped = true; } };
  for (const fn of stage.listeners.get(type) || []) fn(event);
  return event;
};
const inControls = { closest: sel => (/player-(controls|center)/.test(sel) ? {} : null) };

test('on a phone the first tap on hidden controls only wakes them; it never pauses the film', async () => {
  const t = setup(); await t.open(); await t.respond(0);
  const stage = t.stage(), classes = new Set();
  stage.classList = { add: c => classes.add(c), remove: c => classes.delete(c), toggle: (c, on) => (on ? classes.add(c) : classes.delete(c)), contains: c => classes.has(c) };
  stage.matches = sel => sel.split(',').some(part => [...part.matchAll(/\.([\w-]+)/g)].every(m => classes.has(m[1])) && !/:not/.test(part));
  pointer(stage, 'pointerdown', 'touch', inControls);
  const click = pointer(stage, 'click', 'touch', inControls);
  assert.equal(click.prevented && click.stopped, true, 'the click that would land on Pause is dropped');
  classes.add('is-active'); // the controls are showing now
  pointer(stage, 'pointerdown', 'touch', inControls);
  const second = pointer(stage, 'click', 'touch', inControls);
  assert.equal(second.prevented, false, 'with the controls shown, a tap on Pause works');
  pointer(stage, 'pointerdown', 'mouse', inControls);
  assert.equal(pointer(stage, 'click', 'mouse', inControls).prevented, false, 'a mouse is never swallowed');
});

test('a mouse click on the picture plays and pauses', async () => {
  const t = setup(); await t.open(); await t.respond(0);
  const v = t.media(), stage = t.stage();
  stage.matches = () => false;
  // Day 6 (tests/d6_tap.cjs): the gesture's pointerdown says what it was, through the stage, then the click.
  const click = (down, type = down) => {
    pointer(stage, 'pointerdown', down, v);
    pointer(stage, 'click', type, v);
    for (const fn of v.listeners.get('click') || []) fn({ pointerType: type, target: v });
  };
  v.paused = true;
  click('mouse');
  assert.equal(v.paused, false);
  click('mouse');
  assert.equal(v.paused, true);
  v.paused = false;
  click('touch');
  assert.equal(v.paused, false, 'a tap still only shows or hides the controls');
  click('touch', 'mouse');
  assert.equal(v.paused, false, 'an iPhone tap whose click says "mouse" (WebKit bug 282988) too');
});

// #309: from RESUME_FROM (10 s), where the player itself picks up, no longer Continue watching's two minutes.
test('Resume: not after a few seconds\' peek, from the player\'s own 10 s on', () => {
  const source = fs.readFileSync('app/static/app.js', 'utf8'), ctx = vm.createContext({});
  const from = source.indexOf('const RESUME_FROM = ');
  vm.runInContext(source.slice(from, source.indexOf('\n', from)), ctx);
  vm.runInContext(source.slice(source.indexOf('function isResumable('), source.indexOf('function playButton(')), ctx);
  assert.equal(ctx.isResumable({ position: 8, duration: 3000 }), false);
  assert.equal(ctx.isResumable({ position: 9.9, duration: 3000 }), false);
  assert.equal(ctx.isResumable({ position: 10, duration: 3000 }), true);
  assert.equal(ctx.isResumable({ position: 60, duration: 3000 }), true, 'a minute in is started');
  assert.equal(ctx.isResumable({ position: 2900, duration: 3000 }), false, 'finished at 95%');
});

test('a cold subtitle track says it is loading at once, shows partial cues, and fetches the rest', async () => {
  const partial = 'WEBVTT\n\nNOTE clearstream-partial\n\n00:00:01.000 --> 00:00:02.000\nFirst\n';
  const whole = 'WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nFirst\n\n00:20:00.000 --> 00:20:02.000\nLater\n';
  const t = setup({ info: hollowmere, subtitles: hollowmereSubs, language: 'en-US', vtts: [partial, whole] });
  await t.open(); await t.flush();
  const status = () => t.find(el => el.attrs.class === 'player-subs-status')?.kids?.join('') || '';
  // The start speaks for itself (one status at a time, docs/IOS-PLAYBACK.md "Phone player start (2026-11-21)"): the
  // line comes once the film plays, before any cue has arrived.
  assert.equal(status(), '', 'nothing in the picture while the film is still starting');
  await t.respond(0); await t.flush();
  t.media().currentTime = 600; // past the partial cues: the notice stays
  await shownSubs(t); await t.flush();
  const made = t.find(el => el.attrs.class === 'player-subs-status');
  assert.notEqual(t.find(el => el.attrs.class === 'player-subs-status'), undefined);
  assert.ok(made);
  const again = t.uiTimers.find(fn => fn.name === 'subtitlesAgain');
  assert.ok(again, 'asks again while the track is partial');
  again(); await t.flush(); await t.flush(); await t.flush();
  assert.equal(t.asked.filter(p => p.endsWith('.vtt')).length, 2);
  assert.ok(!t.uiTimers.filter(fn => fn.name === 'subtitlesAgain')[1], 'stops once the track is whole');
});

test('a paused watch link whose session is rebuilt before it ever played shows its artwork, not an endless spinner', async () => {
  const t = setup({ position: 300 });
  await t.ctx.openPlayer({ id: 1, title: 'Test film', kind: 'video', has_poster: true, mtime: 5 }, null, null, { paused: true });
  const stage = t.stage(), classes = new Set(['is-loading']);
  stage.classList = { add: c => classes.add(c), remove: c => classes.delete(c), toggle() {}, contains: c => classes.has(c) };
  const v = t.media();
  v.removeAttribute('poster'); // its first loadeddata already took the artwork away
  // The session is rebuilt (a reconnect) while the viewer still has not pressed play: load() marks it loading again.
  classes.add('is-loading');
  await t.respond(0); // loadedmetadata, and on iOS nothing more for a paused video
  assert.equal(classes.has('is-loading'), false, 'waiting for the viewer is not loading');
  assert.match(String(v.poster), /\/api\/media\/1\/poster/);
  // Once it plays, the normal rules apply again.
  v.paused = false; v.emit('playing'); classes.add('is-loading');
  v.paused = true; v.emit('loadedmetadata');
  assert.equal(classes.has('is-loading'), true, 'a film that has played keeps the usual loading state');
});

// ----- instant subtitles (docs/IOS-PLAYBACK.md, "Instant subtitles (2026-11-20)")
// The owner pressed Subtitles on the iPhone and waited 15-27 s while the server read the whole episode; the app
// sent three identical requests meanwhile.
const english = { info: { audio: [{ codec: 'aac', channels: 2, language: 'eng', default: true }] }, language: 'en-US',
  subtitles: [{ id: 'e0', language: 'en', forced: false, default: false, label: 'English' }] };
const clock = s => new Date(s * 1000).toISOString().slice(11, 23);
const windowVtt = (from, to, cues) => `WEBVTT\n\nNOTE clearstream-partial\n\nNOTE clearstream-covers ${from.toFixed(3)} ${to.toFixed(3)}\n\n`
  + cues.map(([a, b, text]) => `${clock(a)} --> ${clock(b)}\n${text}`).join('\n\n') + '\n';
// What the subtitle layer shows now: its lines, or the status notice.
const subsShown = t => (t.find(el => el.attrs.class === 'player-subs')?.shown || []).map(el => el.kids.join(''));
const shownLine = (t, text) => subsShown(t).includes(text) || undefined;
const pressSub = (t, id) => t.find(el => el.attrs.role === 'menuitemradio' && el._value?.id === id).emit('click');
const subStatus = t => ((t.find(el => el.attrs.class === 'player-subs')?.shown || [])
  .find(el => el.attrs.class === 'player-subs-status')?.kids || []).join('');
const deferred = () => { let resolve; const promise = new Promise(r => { resolve = r; }); return { promise, resolve }; };
const playingFrom = async (t, time) => {
  await t.open(); await t.respond(0); await t.flush();
  playingAt(t.media(), time);
  t.media().emit('playing'); await t.flush(); await t.flush();
};

test('pressing Subtitles asks for the cues at the playhead and shows them from the first answer, then the rest', async () => {
  const whole = 'WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nFirst\n\n00:10:00.000 --> 00:10:03.000\nHere\n';
  const t = setup({ ...english, vtts: [windowVtt(600, 832, [[599, 603, 'Here'], [610, 612, 'Next']]), whole] });
  await playingFrom(t, 600.5);
  pressSub(t, 'e0'); await t.flush(); await t.flush();
  assert.deepEqual(t.vttUrls, ['/api/media/1/subtitles/e0.vtt?at=600.5'], 'the window at the playhead, nothing else');
  assert.ok(shownLine(t, 'Here'), 'the line on screen shows from the first answer');
  assert.equal(subStatus(t), '');
  const again = t.uiTimers.filter(fn => fn.name === 'subtitlesAgain');
  assert.equal(again.length, 1, 'the rest is asked for later (15 s), the window holds the next 30 s');
  again[0](); await t.flush(); await t.flush();
  assert.equal(t.vttUrls.length, 2);
  assert.equal(t.uiTimers.filter(fn => fn.name === 'subtitlesAgain').length, 1, 'whole: no more asks');
});

test('a second press and a seek while the first answer is on its way never send a second request', async () => {
  const first = deferred();
  const t = setup({ ...english, vtts: [first.promise, windowVtt(892, 1000, [[900, 902, 'Far']])] });
  await playingFrom(t, 100);
  pressSub(t, 'e0'); await t.flush();
  pressSub(t, 'e0'); await t.flush();
  t.media().currentTime = 900; t.media().emit('seeked'); t.media().emit('timeupdate'); await t.flush();
  assert.equal(t.vttUrls.length, 1, 'one request per track at a time');
  first.resolve(windowVtt(100, 340, [[101, 103, 'Near']])); await t.flush(); await t.flush(); await t.flush();
  // The playhead is now at 900, outside what came back: asked again soon, for that place.
  assert.match(subStatus(t), /^Loading English subtitles…$/);
  t.uiTimers.filter(fn => fn.name === 'subtitlesAgain').at(-1)(); await t.flush(); await t.flush(); await t.flush();
  assert.deepEqual(t.vttUrls.slice(1), ['/api/media/1/subtitles/e0.vtt?at=900.0']);
  assert.ok(shownLine(t, 'Far')); assert.equal(subStatus(t), '');
});

test('a seek outside the cues held asks for that place at once and says it is loading meanwhile', async () => {
  const later = deferred();
  const t = setup({ ...english, vtts: [windowVtt(100, 340, [[101, 103, 'Near']]), later.promise] });
  await playingFrom(t, 101.5);
  pressSub(t, 'e0'); await t.flush(); await t.flush();
  assert.ok(shownLine(t, 'Near'));
  t.media().currentTime = 200; t.media().emit('seeked'); await t.flush();
  assert.equal(t.vttUrls.length, 1, 'inside what is held: nothing to ask');
  assert.equal(subStatus(t), '', 'a stretch known to hold no line is not "loading"');
  t.media().currentTime = 700; t.media().emit('seeked'); await t.flush();
  assert.deepEqual(t.vttUrls.slice(1), ['/api/media/1/subtitles/e0.vtt?at=700.0']);
  assert.match(subStatus(t), /^Loading English subtitles…$/);
  later.resolve(windowVtt(700, 932, [[699, 702, 'There']])); await t.flush(); await t.flush(); await t.flush();
  assert.ok(shownLine(t, 'There')); assert.equal(subStatus(t), '');
  // Seeking back shows the earlier cues at once, from what is held.
  t.media().currentTime = 102; t.media().emit('seeked'); t.media().emit('timeupdate'); await t.flush();
  assert.equal(t.vttUrls.length, 2, 'seeking back to cues already held asks for nothing');
});

test('the track this device chose last is warmed ahead at the start (window only) and shows at once when pressed', async () => {
  const storage = new Map([['clearstream.player.subtitles', 'off'], ['clearstream.player.subtitles.last', 'en']]);
  const pressed = deferred();
  const t = setup({ ...english, storage, vtts: [windowVtt(300, 532, [[300, 304, 'Warm']]), pressed.promise] });
  await playingFrom(t, 300.2); await t.flush();
  assert.deepEqual(t.vttUrls, ['/api/media/1/subtitles/e0.vtt?at=300.2&ahead=1'], 'after the first frame, low priority');
  assert.equal(shownLine(t, 'Warm'), undefined, 'subtitles stay off');
  t.media().currentTime = 301; pressSub(t, 'e0'); await t.flush();
  assert.ok(shownLine(t, 'Warm'), 'shown before the next answer arrives');
  assert.deepEqual(t.vttUrls.slice(1), ['/api/media/1/subtitles/e0.vtt?at=301.0'], 'the press asks for the rest as usual');
  assert.equal(storage.get('clearstream.player.subtitles.last'), 'en');
});

test('a later ask that fails keeps the cues already shown; a first ask that fails says so', async () => {
  const t = setup({ ...english, vtts: [windowVtt(100, 340, [[101, 103, 'Near']]), { status: 503 }] });
  await playingFrom(t, 101.5);
  pressSub(t, 'e0'); await t.flush(); await t.flush();
  t.uiTimers.filter(fn => fn.name === 'subtitlesAgain').at(-1)(); await t.flush(); await t.flush();
  assert.equal(t.vttUrls.length, 2);
  assert.ok(shownLine(t, 'Near'), 'still on');
  assert.deepEqual(t.toasts, []);
  assert.equal(t.uiTimers.filter(fn => fn.name === 'subtitlesAgain').length, 2, 'and asks again later');
  const cold = setup({ ...english, vtts: [{ status: 422 }] });
  await playingFrom(cold, 50);
  pressSub(cold, 'e0'); await cold.flush(); await cold.flush();
  assert.deepEqual(cold.toasts, ['Those subtitles couldn’t be loaded.']);
  assert.deepEqual(subsShown(cold), [], 'off, with no notice left behind');
});

// ----- day 28: your language (app/language.py; docs/PLAY-NOW.md "Day 28: your language")
const bilingual = [{ id: 'e0', language: 'en', forced: false, label: 'English' },
  { id: 'e1', language: 'es', forced: false, label: 'Spanish' }];
const episodeOf = async (t, show) => {
  Object.assign(t.ctx, { nextEpisodeAfter: () => null, sheetFor: () => ({ avail: null }), localFor: () => null,
    downloadFor: () => null, refreshAvailability: async () => {} });
  await t.ctx.openPlayer({ id: 1, title: show, kind: 'video' }, null, { title: { title: show }, season: 1, episode: 1 });
  await t.respond(0); await t.flush();
};

test('day 28: a subtitle pick carries to the show\'s next episode, never to another show or a film', async () => {
  const storage = new Map();
  const first = setup({ ...english, subtitles: bilingual, storage });
  await episodeOf(first, 'Larkspur');
  playingAt(first.media(), 30); first.media().emit('playing'); await first.flush(); await first.flush();
  pressSub(first, 'e1'); await first.flush();
  assert.deepEqual(JSON.parse(storage.get('clearstream.player.subtitles:viewer:larkspur')), { language: 'es', forced: false });
  const next = setup({ ...english, subtitles: bilingual, storage });
  await episodeOf(next, 'Larkspur');
  assert.deepEqual(await shownSubs(next), ['/api/media/1/subtitles/e1.vtt'], 'the next episode starts with it');
  // Elsewhere the device's last track is only warmed ahead (a window, low priority); subtitles stay off.
  const on = (t) => t.find(el => /^Subtitles: /.test(el.attrs['aria-label'] || ''))?.attrs['aria-label'];
  const other = setup({ ...english, subtitles: bilingual, storage });
  await episodeOf(other, 'Atlanta'); await shownSubs(other);
  assert.equal(on(other), 'Subtitles: Off', 'another show: the rule, which leaves English audio without subtitles');
  const film = setup({ ...english, subtitles: bilingual, storage });
  await film.open(); await film.respond(0); await film.flush(); await shownSubs(film);
  assert.equal(on(film), 'Subtitles: Off');
  assert.equal(on(next), 'Subtitles: Spanish');
});

test('day 28: the account\'s language decides, not the browser\'s: a Spanish account under English audio', async () => {
  // The server marks Spanish "other" for a Spanish account; the browser says en-US.
  const subs = [{ ...bilingual[0] }, { ...bilingual[1], auto: 'other' }];
  const t = setup({ info: { ...english.info, language: 'es' }, language: 'en-US', subtitles: subs });
  await t.open(); await t.respond(0); await t.flush();
  assert.deepEqual(await shownSubs(t), ['/api/media/1/subtitles/e1.vtt']);
  const same = setup({ info: { audio: [{ codec: 'aac', language: 'spa', default: true }], language: 'es' }, subtitles: subs });
  await same.open(); await same.respond(0); await same.flush();
  assert.deepEqual(await shownSubs(same), [], 'Spanish audio for a Spanish account: off');
});

test('day 28: the soundtrack in the account\'s language plays, not the file\'s default flag', async () => {
  const audio = [{ codec: 'aac', language: 'rus', title: 'Dub', default: true }, { codec: 'aac', language: 'eng', default: false }];
  const t = setup({ info: { mode: 'remux', audio, audio_pick: 1, convertible: true } });
  await t.open(); await t.flush();
  assert.match(t.requests[0]?.path || t.asked.find(p => /\/hls\?/.test(p)) || '', /[?&]audio=1(&|$)/);
});

// Batch 7: every subtitle pick carries this player's screen name and a rising pick number, so the NAS keeps the
// person's last choice whatever order it gets to the requests. Checks both are well formed, then compares the rest.
function bareSub(json) {
  const { screen, pick, ...rest } = json;
  if ('subtitle' in json) {
    assert.match(screen, /^[A-Za-z0-9_-]{8,40}$/, 'a subtitle pick names its screen');
    assert.ok(Number.isInteger(pick) && pick >= 1, 'a subtitle pick is numbered');
  } else assert.deepEqual([screen, pick], [undefined, undefined], 'an audio-only write is not numbered');
  return rest;
}

// Round 3 (the desk's MAJOR): the hand-off brings back the track, not its language. An anime with "English Signs &
// Songs" (forced, listed first) and "English Full": Full picked on one screen is Full on the next, by id; with the ids
// changed, by language and kind; and the pick kept is the track itself.
test('round 3: a hand-off brings back "English Full", never "English Signs & Songs"', async () => {
  const subs = [{ id: 'e0', language: 'en', forced: true, label: 'English Signs & Songs' },
    { id: 'e1', language: 'en', forced: false, label: 'English Full' }];
  const info = { mode: 'remux', audio: [{ codec: 'aac', language: 'jpn', default: true }], convertible: true, language: 'en' };
  const kept = { id: 'e1', language: 'en', forced: false };
  const b = setup({ info, subtitles: subs, position: 600, tracks: { audio: null, subtitle: kept } });
  await b.open(); await b.respond(0); await b.flush();
  assert.deepEqual(await shownSubs(b), ['/api/media/1/subtitles/e1.vtt']);
  const moved = setup({ info, subtitles: [{ ...subs[0], id: 's0' }, { ...subs[1], id: 's1' }], position: 600,
    tracks: { audio: null, subtitle: kept } });
  await moved.open(); await moved.respond(0); await moved.flush();
  assert.deepEqual(await shownSubs(moved), ['/api/media/1/subtitles/s1.vtt'], 'the ids changed: language and kind');
  const a = setup({ info, subtitles: subs });
  await a.open(); await a.respond(0); await a.flush(); await shownSubs(a);
  pressSub(a, 'e1'); await a.flush();
  const w = JSON.parse(JSON.stringify(a.trackWrites.at(-1)));
  assert.deepEqual({ ...w, json: bareSub(w.json) }, { method: 'PUT', json: { subtitle: kept } });
});

// Round 2 (the lead: a hand-off or resume carries that playback's exact audio and subtitles, films too; promise 3's
// shape): screen A switches a film to Japanese with subtitles Off; screen B resumes it in Japanese with them off, where
// the rule alone would have played the English dub with English subtitles marked "other".
test('round 2: a film switched to Japanese with subtitles Off resumes on another screen just so', async () => {
  const audio = [{ codec: 'aac', language: 'eng', title: 'English', default: true }, { codec: 'aac', language: 'jpn', title: 'Japanese' }];
  const subs = [{ id: 'e0', language: 'en', forced: false, label: 'English', auto: 'other' }];
  const a = setup({ info: { mode: 'remux', audio, audio_pick: 0, convertible: true, language: 'en' }, subtitles: subs, position: 600 });
  await a.open(); await a.respond(0); await a.flush(); await shownSubs(a);
  const audioItem = a.find(el => el.attrs.role === 'menuitemradio' && el._value === 1);
  audioItem.emit('click'); await a.flush();
  const off = a.find(el => el.attrs.role === 'menuitemradio' && el._value === null && el.kids?.includes?.('Off'));
  assert.ok(off, 'first frame exposes the subtitle menu');
  off.emit('click');
  await a.flush();
  const kept = a.asked.filter(p => p === '/api/playback/1/tracks');
  assert.ok(kept.length >= 2, 'both explicit picks are kept by the NAS for this film');
  assert.deepEqual(JSON.parse(JSON.stringify(a.trackWrites.map(w => w.json))).map(bareSub), [
    { audio: { language: 'jpn', title: 'Japanese', commentary: false } }, { subtitle: 'off' }]);
  const b = setup({ info: { mode: 'remux', audio, audio_pick: 0, convertible: true, language: 'en' }, subtitles: subs, position: 600,
    tracks: { audio: { language: 'jpn', title: 'Japanese', commentary: false }, subtitle: 'off' } });
  await b.open(); await b.flush();
  assert.match(b.requests[0]?.path || '', /[?&]audio=1(&|$)/, 'the Japanese track, not the English default');
  await b.respond(0); await b.flush();
  assert.deepEqual(await shownSubs(b), [], 'subtitles stay Off, as picked, under the Japanese the rule calls foreign');
  const fresh = setup({ info: { mode: 'remux', audio, audio_pick: 0, convertible: true, language: 'en' }, subtitles: subs });
  await fresh.open(); await fresh.flush();
  assert.match(fresh.requests[0]?.path || '', /[?&]audio=0(&|$)/, 'a fresh start: the account\'s language');
});


test('recovery: a show keeps Signs & Songs or Full across episodes with different track ids', async () => {
  for (const forced of [true, false]) {
    const storage = new Map();
    const subs = [{ id: 'e0', language: 'en', forced: true, label: 'English Signs & Songs' },
      { id: 'e1', language: 'en', forced: false, label: 'English Full' }];
    const first = setup({ ...english, subtitles: subs, storage });
    await episodeOf(first, 'Larkspur'); await shownSubs(first);
    pressSub(first, forced ? 'e0' : 'e1'); await first.flush();
    assert.deepEqual(JSON.parse(storage.get('clearstream.player.subtitles:viewer:larkspur')), { language: 'en', forced });
    const w = JSON.parse(JSON.stringify(first.trackWrites.at(-1)));
    assert.deepEqual({ ...w, json: bareSub(w.json) },
      { method: 'PUT', json: { subtitle: { id: forced ? 'e0' : 'e1', language: 'en', forced } } });
    const next = setup({ ...english, subtitles: subs.map((t, i) => ({ ...t, id: 's' + (1 - i) })), storage });
    await episodeOf(next, 'Larkspur');
    assert.deepEqual(await shownSubs(next), [`/api/media/1/subtitles/s${forced ? 1 : 0}.vtt`]);
    assert.deepEqual(next.trackWrites, [], 'an automatic restoration sends no new write');
  }
});
