// P0 (2026-11-21), a film's start on a phone: a "Reconnecting… Download file" chip, a long "Loading <the release's
// file name> subtitles…" line and a big "This copy has a problem: 3 decoding errors…" banner at once, before the film
// had started. docs/IOS-PLAYBACK.md, "Phone player start (2026-11-21)". Runs the real openPlayer with a native-HLS
// element (the mobile_player.cjs pattern).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const source = fs.readFileSync('app/static/app.js', 'utf8');
const RELEASE = 'Quiet.Lodger.2026.1080p.WEBRip.x265.10bit';
const DAMAGED = { status: 'bad', issues: [{ code: 'decode_errors', severity: 'bad', at_seconds: 566.4,
  message: '3 decoding errors in short samples at 9:26, 47:09, 1:24:51; the picture or sound may glitch there' }] };

// `admin`: bugfinder #273, the damage marks and notes are the administrator's only.
function setup({ info = {}, subtitles = null, health = null, storage = new Map(), app = false, admin = false } = {}) {
  const elements = [], nodes = new Map(), requests = [], uiTimers = [], asked = [];
  class Element {
    constructor(tag, attrs = {}) {
      this.tag = tag; this.attrs = { ...attrs }; this.listeners = new Map(); this.kids = [];
      this.paused = true; this.currentTime = 0; this.duration = NaN; this.seekable = this.buffered = { length: 0 };
      const classes = new Set(String(attrs.class || '').split(' ').filter(Boolean));
      this.classList = { add: c => classes.add(c), remove: c => classes.delete(c), toggle: (c, on) => (on ?? !classes.has(c)) ? classes.add(c) : classes.delete(c), contains: c => classes.has(c) };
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
    removeAttribute(name) { delete this.attrs[name]; }
    set src(value) { this.attrs.src = value; }
    get src() { return this.attrs.src || ''; }
    replaceChildren(...kids) { this.shown = kids; }
    get children() { return (this.shown ?? this.kids ?? []).filter(child => child instanceof Element); }
    get lastChild() { return this.kids.at(-1); }
    append() {}
    showModal() { this.open = true; }
    canPlayType(type) { return type.includes('mpegurl') ? 'probably' : ''; }
    play() { this.paused = false; return Promise.resolve(); }
    pause() { this.paused = true; }
    load() {}
    focus() {}
  }
  const $ = selector => {
    if (!nodes.has(selector)) nodes.set(selector, new Element('div'));
    return nodes.get(selector);
  };
  const noop = { addEventListener() {}, removeEventListener() {} };
  const api = (path) => {
    asked.push(path);
    if (path.endsWith('/subtitles') && subtitles) return Promise.resolve(subtitles);
    if (path.endsWith('/health')) return health ? Promise.resolve(health) : Promise.reject(new Error('none'));
    if (path.split('?')[0].endsWith('/playback-info')) return Promise.resolve({ mode: 'transcode', duration: 6000, audio: [], convertible: true, ...info });
    if (path === '/api/playback/1') return Promise.resolve({ position: 0, duration: 6000, updated_at: 0, server_time: Date.now() / 1000 });
    if (path.startsWith('/api/media/1/hls?')) return new Promise((resolve, reject) => requests.push({ resolve, reject }));
    return Promise.resolve(null);
  };
  const ctx = vm.createContext({ state: { player: null, username: 'viewer', admin }, $, api, document: { hidden: false, createElement: tag => new Element(tag), ...noop },
    localStorage: { getItem: k => storage.get(k) ?? null, setItem: (k, v) => storage.set(k, v), removeItem: k => storage.delete(k) },
    navigator: { vendor: 'Apple Computer, Inc.', language: 'en-US' }, Image: class { addEventListener() {} },
    h: (tag, attrs, ...kids) => {
      const el = new Element(tag, attrs); el.kids = kids.flat();
      for (const [k, v] of Object.entries(attrs || {})) if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
      return el;
    },
    icon: name => ({ icon: name }), toast() {}, stopCardPreview() {}, presentPlayer: d => d.showModal(), autoPip: () => false, takeWarmStart: () => null,
    greedyWanted: () => false, greedyPref: (_k, f) => f, greedyPrefSet() {}, greedyKeys: {}, showOverlay() {},
    setInterval() {}, clearInterval() {}, clearTimeout() {}, window: { ...noop },
    setTimeout: fn => (uiTimers.push(fn), 0),
    // Subtitle answers never arrive here (the loading words are what is tested); playlists answer at once.
    fetch: (url) => /\.vtt(\?|$)/.test(String(url)) ? new Promise(() => {})
      : Promise.resolve({ ok: true, status: 200, text: async () => '', arrayBuffer: async () => new ArrayBuffer(0) }),
  });
  if (app) ctx.ReactNativeWebView = { postMessage() {} };
  vm.runInContext(source.slice(source.indexOf('function fmtClock('), source.indexOf('function sheetFor(')), ctx);
  vm.runInContext(source.slice(source.indexOf('const languageNames = '), source.indexOf('// ---------- home ----------')), ctx);
  vm.runInContext(source.slice(source.indexOf('function trickplayTile('), source.indexOf('function presentPlayer(')), ctx);
  vm.runInContext(source.slice(source.indexOf('async function openPlayer('), source.indexOf('\n$("#reindex-library")')), ctx);
  const flush = async () => { for (let i = 0; i < 4; i++) await new Promise(setImmediate); };
  const media = () => elements.find(el => el.tag === 'video' && el.attrs.playsinline);
  const text = node => node == null ? '' : typeof node === 'string' ? node : node.icon ? '' : node.textContent ?? (node.kids || []).map(text).join('');
  return {
    ctx, flush, requests, asked, storage, media, uiTimers,
    open: async () => { await ctx.openPlayer({ id: 1, title: 'Quiet Lodger', kind: 'video' }); await flush(); },
    respond: async (i = 0) => { requests[i].resolve({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0 }); await flush(); media()?.emit('loadedmetadata'); },
    // What the status slot (#player-note) shows: its words, and whether it offers "Download file".
    status: () => ($('#player-note').shown || []).map(text).join(' ').trim(),
    statusNodes: () => $('#player-note').shown || [],
    noteEl: () => $('#player-note'),
    subsLine: () => ((elements.find(el => el.attrs.class === 'player-subs')?.shown) || []).map(text).join('|'),
    menu: () => elements.filter(el => el.attrs.role === 'menuitemradio' && typeof el._value !== 'number' && typeof el._value !== 'string').map(text), // day 8: not Quality's
    find: pred => elements.filter(pred).at(-1),
    ticks: () => elements.find(el => el.attrs.class === 'player-health-marks')?.shown || [],
    play: async (at = 0) => { const v = media(); v.paused = false; v.currentTime = at; v.emit('loadeddata'); v.emit('playing'); await flush(); },
    at: async (time) => { const v = media(); v.currentTime = time; v.emit('timeupdate'); await flush(); },
  };
}

test('the start shows one status: never a subtitle line or a health banner beside "Preparing playback…"', async () => {
  const t = setup({ info: { audio: [{ codec: 'aac', channels: 2, language: 'kor', default: true }], subtitle_streams: [] },
    subtitles: [{ id: 's0', language: 'en', forced: false, default: false, label: RELEASE }], health: DAMAGED });
  await t.open(); await t.respond(0);
  assert.equal(t.status(), 'Preparing playback…');
  assert.equal(t.subsLine(), '', 'no "Loading … subtitles…" line during the start');
  t.uiTimers.filter(fn => fn.name === 'deferredFallback').forEach(fn => fn()); await t.flush(); // the 15 s fallback
  assert.equal(t.status(), 'Preparing playback…', 'the health check does not take over the start (was "This copy has a problem…")');
  t.uiTimers.filter(fn => fn.name === 'slowStart').forEach(fn => fn());
  assert.equal(t.status(), 'Taking longer than usual…');
});

test('a retry before the first frame is "Trying again…", never "Reconnecting…", and offers no download', async () => {
  const t = setup();
  await t.open();
  t.requests[0].reject(Object.assign(new Error('offline'), { status: 0 })); await t.flush();
  assert.equal(t.status(), 'Trying again…');
  assert.ok(!t.statusNodes().some(n => n.tag === 'a'), 'no Download file link during a start');
  const busy = setup();
  await busy.open();
  busy.requests[0].reject(Object.assign(new Error('busy'), { status: 503 })); await busy.flush();
  assert.equal(busy.status(), 'Your library is busy with other films. Starting in a moment…', 'a real server fact keeps its words');
  // Day-2 review fix: this screen's own first start still under way (transcode.account_room) is no other film.
  const own = setup();
  await own.open();
  own.requests[0].reject(Object.assign(new Error('This screen is still starting the film it asked for a moment ago; try again in a moment'), { status: 503 })); await own.flush();
  assert.equal(own.status(), 'Starting in a moment…');
});

test('"Reconnecting…" shows only while a played film reconnects, and clears when it plays again', async () => {
  for (const app of [false, true]) {
    const t = setup({ app });
    await t.open(); await t.respond(0); await t.play(30);
    assert.equal(t.status(), '', 'playing: nothing to say');
    const v = t.media(); v.error = { code: 2 }; v.emit('error'); await t.flush(); // MEDIA_ERR_NETWORK
    assert.match(t.status(), /^Reconnecting…/);
    const link = t.statusNodes().find(n => n.tag === 'a');
    // Day 4 (user team U4-6): never beside "Reconnecting…", a NAS this device can't reach can't send the file either
    // (it stays beside a damaged copy's notes, tests/d3_player_errors.cjs).
    assert.equal(link, undefined, app ? 'the iPhone app cannot save a film' : 'no Download file while reconnecting');
    v.emit('playing'); await t.flush();
    assert.equal(t.status(), '', 'cleared once the picture plays again');
  }
});

// Day 28: the labels as the server sends them for those files (app/subtitles.py `_label` never takes a release name,
// `_distinct` numbers repeats; tests/test_subtitles.py, test_subtitle_labels.py); the page shows them as they are.
test('subtitle labels are languages, never the release name, in the menu and the loading words', async () => {
  const t = setup({ info: { subtitle_streams: [] }, subtitles: [
    { id: 's0', language: '', forced: false, default: false, label: 'Subtitles' },
    { id: 's1', language: 'pt', forced: false, default: false, label: 'Portuguese' },
    { id: 's2', language: 'en', forced: false, default: false, label: 'English' },
    { id: 's3', language: 'en', forced: false, default: false, label: 'English 2' },
  ] });
  await t.open(); await t.respond(0);
  assert.deepEqual(t.menu(), ['Off', 'Subtitles', 'Portuguese', 'English', 'English 2']);
  assert.ok(!t.menu().some(l => l.includes('Mommy')));
  // Pressing an English track: the button says it is loading; once the film plays, the line names the language only.
  t.find(el => el.attrs.role === 'menuitemradio' && el._value?.id === 's2').emit('click');
  const button = t.find(el => el.attrs['aria-haspopup'] === 'menu' && el.kids?.some(k => k?.icon === 'subtitles'));
  assert.equal(button.kids.at(-1).textContent, 'Subtitles loading…');
  await t.play(5);
  assert.equal(t.subsLine(), 'Loading English subtitles…');
});

test('a damaged copy: marks on the timeline, a small note only near a mark, and × remembers it for this film', async () => {
  const storage = new Map();
  const t = setup({ health: DAMAGED, storage, admin: true });
  await t.open(); await t.respond(0); await t.play(0);
  assert.equal(t.status(), '', 'nothing at the start');
  assert.equal(t.ticks().length, 3, 'one faint mark per damaged sample');
  await t.at(47 * 60 + 9 - 15); // 15 s before 47:09
  assert.equal(t.status(), 'This copy may glitch briefly at 47:09');
  assert.ok(t.noteEl().classList.contains('is-steady'), 'readable while the controls are hidden');
  await t.at(47 * 60 + 9 + 30);
  assert.equal(t.status(), '', 'gone once past it');
  await t.at(9 * 60 + 20);
  assert.equal(t.status(), 'This copy may glitch briefly at 9:26');
  t.statusNodes().find(n => n.attrs?.class === 'player-note-dismiss').emit('click'); await t.flush();
  assert.equal(t.status(), '');
  assert.equal(storage.get('clearstream.player.health-dismissed:1'), '1');
  await t.at(84 * 60 + 45);
  assert.equal(t.status(), '', 'dismissed: no more notes for this film');
  const again = setup({ health: DAMAGED, storage, admin: true });
  await again.open(); await again.respond(0); await again.play(0); await again.at(9 * 60 + 20);
  assert.equal(again.status(), '', 'remembered on this device');
  assert.equal(again.ticks().length, 3, 'the marks stay');
  // Bugfinder #273 (real-life tester: "This copy has a problem…" made a viewer think the TV was broken): anyone else
  // plays the copy as a film, with no marks and no notes.
  const member = setup({ health: DAMAGED });
  await member.open(); await member.respond(0); await member.play(0);
  assert.equal(member.ticks().length, 0, 'no marks');
  await member.at(47 * 60 + 9 - 15);
  assert.equal(member.status(), '', 'no note near a damaged spot');
});

test('healthMarks reads the damaged times, never a length, and words them plainly', () => {
  const ctx = vm.createContext({});
  vm.runInContext(source.slice(source.indexOf('function fmtClock('), source.indexOf('function sheetFor(')), ctx);
  vm.runInContext(source.slice(source.indexOf('const languageNames = '), source.indexOf('// ---------- home ----------')), ctx);
  vm.runInContext(source.slice(source.indexOf('function trickplayTile('), source.indexOf('function presentPlayer(')), ctx);
  assert.deepEqual(JSON.parse(JSON.stringify(ctx.healthMarks(DAMAGED))).map(m => [m.at, m.words]), [
    [566, 'This copy may glitch briefly at 9:26'], [2829, 'This copy may glitch briefly at 47:09'], [5091, 'This copy may glitch briefly at 1:24:51']]);
  const stops = ctx.healthMarks({ status: 'bad', issues: [
    { code: 'audio_ends', severity: 'bad', at_seconds: 4800, message: 'Audio stops at 1:20:00 of 1:34:17' },
    { code: 'no_audio', severity: 'bad', message: 'There is no sound in this file' }] });
  assert.deepEqual(JSON.parse(JSON.stringify(stops)), [{ at: 4800, words: 'The sound in this copy stops at 1:20:00' }]);
  assert.deepEqual(JSON.parse(JSON.stringify(ctx.healthMarks({ status: 'warning', issues: DAMAGED.issues }))), [], 'a warning is not shown in the player');
  // Day 28: the subtitle menu's labels are the server's alone (app/subtitles.py `_label`; tests/test_subtitle_labels.py).
  assert.equal(ctx.subtitleLabels, undefined);
});

test('in the iPhone app a dead end offers no download and its words offer none', async () => {
  const t = setup({ app: true, info: { mode: 'direct', convertible: false } });
  await t.open();
  const v = t.media(); v.error = { code: 4 }; v.emit('error'); await t.flush();
  const panel = t.find(el => el.attrs.class === 'player-error');
  const words = panel.kids.map(k => (k?.kids || []).filter(x => typeof x === 'string').join('')).join(' | ');
  assert.match(words, /This app can’t play this format/);
  assert.doesNotMatch(words, /[Dd]ownload/);
  const actions = panel.kids.find(k => k?.attrs?.class === 'player-error-actions');
  assert.ok(!actions.kids.some(k => k?.tag === 'a'), 'no Download file button');
  const browser = setup({ info: { mode: 'direct', convertible: false } });
  await browser.open();
  browser.media().error = { code: 4 }; browser.media().emit('error'); await browser.flush();
  const kept = browser.find(el => el.attrs.class === 'player-error').kids.find(k => k?.attrs?.class === 'player-error-actions');
  assert.ok(kept.kids.some(k => k?.tag === 'a'), 'a browser keeps Download file');
});
