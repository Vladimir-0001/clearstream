// The track list asked for at once when the playback plan says the server kept the file's subtitle streams
// (docs/IOS-PLAYBACK.md, "Instant subtitles", round 4): the list then costs no ffprobe, so the Subtitles menu is
// ready before the first frame. Same harness as tests/subtitles_failures.cjs (the real openPlayer, timers kept).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function setup({ subtitles = [], vtts = [], language = 'en-US', audio = 'eng', plan = {}, progress = {}, kept = {}, series = null } = {}) {
  const asked = [], vttUrls = [], toasts = [], elements = [], nodes = new Map(), requests = [], timers = [];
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
    removeAttribute(name) { delete this.attrs[name]; }
    set src(value) { this.attrs.src = value; }
    get src() { return this.attrs.src || ''; }
    replaceChildren(...kids) { this.shown = kids; }
    get children() { return (this.shown ?? this.kids ?? []).filter(child => child instanceof Element); }
    get lastChild() { return this.kids?.at(-1); }
    append() {}
    showModal() { this.open = true; }
    canPlayType(type) { return type.includes('mpegurl') ? 'probably' : ''; }
    play() { this.paused = false; return Promise.resolve(); }
    pause() { this.paused = true; }
    load() { this.currentTime = 0; }
    focus() {}
  }
  const $ = selector => {
    if (!nodes.has(selector)) nodes.set(selector, new Element('div'));
    return nodes.get(selector);
  };
  const document = { hidden: false, createElement: tag => new Element(tag) };
  const window = { MediaMetadata: class { constructor(data) { Object.assign(this, data); } } };
  for (const target of [document, window]) { target.addEventListener = () => {}; target.removeEventListener = () => {}; }
  const storage = new Map(Object.entries(kept)); // day 30 round 4: what this device remembered before
  const localStorage = { getItem: key => storage.get(key) ?? null, setItem: (key, value) => storage.set(key, value), removeItem: key => storage.delete(key) };
  const puts = [];  // day 30: what the player saves (the subtitle pick with its nudge)
  const api = (path, options = {}) => {
    asked.push(path);
    if (options.method === 'PUT') puts.push([path, options.json]);
    if (path.endsWith('/subtitles')) return Promise.resolve(typeof subtitles === 'function' ? subtitles() : subtitles);
    if (path.split('?')[0].endsWith('/playback-info'))
      return Promise.resolve({ mode: 'transcode', duration: 3000, convertible: true,
        audio: [{ codec: 'aac', channels: 2, language: audio, default: true }], ...plan });
    if (path === '/api/playback/1' && options.method !== 'PUT') return Promise.resolve({ position: 0, duration: 3000, updated_at: 0, server_time: Date.now() / 1000, ...progress });
    if (path.startsWith('/api/media/1/hls?')) return new Promise((resolve, reject) => requests.push({ resolve, reject }));
    return Promise.resolve(null);
  };
  const ctx = vm.createContext({ state: { player: null, username: 'viewer' }, $, api, document, localStorage,
    navigator: { vendor: 'Apple Computer, Inc.', language }, Image: class { addEventListener() {} },
    h: (tag, attrs, ...kids) => Object.assign(new Element(tag, attrs), { kids: kids.flat() }),
    icon() {}, toast: message => (toasts.push(message), { remove() {} }), stopCardPreview() {}, presentPlayer: dialog => dialog.showModal(),
    autoPip: () => false, takeWarmStart: () => null, greedyWanted: () => false, greedyPref: (_key, fallback) => fallback,
    greedyPrefSet() {}, greedyKeys: {}, fmtClock: String, setInterval() {}, clearInterval() {},
    setTimeout: (fn, ms) => timers.push({ fn, ms, name: fn.name }), clearTimeout() {}, window,
    fetch: async (url) => {
      if (/\.vtt(\?|$)/.test(String(url))) {
        vttUrls.push(String(url));
        const next = vtts.shift() ?? 'WEBVTT\n';
        const body = await next;
        if (body && body.status) return { ok: false, status: body.status, json: async () => body.json, text: async () => '' };
        // day 38: { body, headers } answers too (a Get subtitles press names the track it found)
        const headers = { get: name => (body && body.headers && body.headers[name]) ?? null };
        return { ok: true, headers, text: async () => (body && body.body !== undefined ? body.body : body) };
      }
      return { ok: true, arrayBuffer: async () => new ArrayBuffer(0), text: async () => '' };
    } });
  ctx.showOverlay = () => {};
  ctx.nextEpisodeAfter = () => null; // day 38: an episode's player asks the catalog for Next
  const source = fs.readFileSync('app/static/app.js', 'utf8');
  vm.runInContext(source.slice(source.indexOf('const languageNames = '), source.indexOf('// ---------- home ----------')), ctx);
  vm.runInContext(source.slice(source.indexOf('function trickplayTile('), source.indexOf('function presentPlayer(')), ctx);
  vm.runInContext(source.slice(source.indexOf('async function openPlayer('), source.indexOf('\n$("#reindex-library")')), ctx);
  const flush = async (n = 3) => { for (let i = 0; i < n; i++) await new Promise(setImmediate); };
  const media = () => elements.find(el => el.tag === 'video' && el.attrs.playsinline);
  const t = { asked, vttUrls, toasts, timers, elements, flush, media, requests, puts,
    // Open, start, and play from `time` (the first frame loads the track list).
    async playFrom(time) {
      ctx.openPlayer({ id: 1, title: 'Test film', kind: 'video', has_poster: true }, undefined, series);
      await flush();
      requests[0].resolve({ session: 's0', playlist: '/api/media/hls/s0/index.m3u8', start: 0 });
      await flush();
      media().emit('loadedmetadata');
      const v = media();
      v.paused = false; v.seeking = false; v.ended = false; v.currentTime = time;
      v.emit('loadeddata'); v.emit('playing'); await flush();
    },
    press: id => elements.filter(el => el.attrs.role === 'menuitemradio' && el._value?.id === id).at(-1).emit('click'),
    again: () => timers.filter(x => x.name === 'subtitlesAgain'),
    shown: () => (elements.filter(el => el.attrs.class === 'player-subs').at(-1)?.shown || []).map(el => el.kids.join('')),
    menu: () => elements.filter(el => el.attrs.class === 'player-menu' && el.shown?.[0]?.kids?.[0] === 'Off').at(-1)?.shown || [] };
  t.openPlayer = (...args) => ctx.openPlayer(...args);
  t.storage = storage;
  return t;
}

const english = [{ id: 'e0', language: 'en', forced: false, default: false, label: 'English' }];
const LIST = '/api/media/1/subtitles';
const button = t => t.elements.find(el => el.kids?.some?.(k => k?.kids?.includes?.('Subtitles')));

// Opened and the session asked for, but no frame yet.
async function open(t) {
  t.openPlayer({ id: 1, title: 'Test film', kind: 'video', has_poster: true });
  await t.flush();
}

test('a plan that carries the subtitle streams has the track list asked at once, the menu ready before the first frame', async () => {
  const t = setup({ subtitles: english, plan: { subtitle_streams: [{ index: 2, codec_type: 'subtitle', codec_name: 'subrip' }] } });
  await open(t);
  assert.ok(t.asked.includes(LIST), 'asked before the first frame');
  assert.equal(button(t).hidden, false, 'the Subtitles button is there already');
  // day 30: the Earlier/Later nudge follows the text tracks (docs/PLAY-NOW.md "Day 30: found subtitles in time")
  // Round 10 area 9: and the link to the subtitle look in Settings (tests/d30_subtitle_look.cjs).
  // Round 11 area 12: the timing in words and Reset, the look opening in the player (tests/d30_r11_area12.cjs).
  assert.deepEqual(t.menu().map(el => el.kids.join('')), ['Off', 'English', 'Timing: in sync', 'Earlier', 'Later', 'Reset', 'Subtitle look…']);
  assert.equal(t.vttUrls.length, 0, 'nothing comes on by itself under an English soundtrack');
  t.requests[0].resolve({ session: 's0', playlist: '/api/media/hls/s0/index.m3u8', start: 0 });
  await t.flush();
  const v = t.media();
  v.emit('loadedmetadata'); v.paused = false; v.currentTime = 5; v.emit('loadeddata'); v.emit('playing'); await t.flush();
  assert.equal(t.asked.filter(p => p === LIST).length, 1, 'asked once');
});

test('an empty list of streams (a file without embedded subtitles) still asks at once: sidecar files may be there', async () => {
  const t = setup({ subtitles: [{ id: 's0', language: 'en', forced: false, default: false, label: 'English' }], plan: { subtitle_streams: [] } });
  await open(t);
  assert.ok(t.asked.includes(LIST));
});

test('a plan without them (a server or stored plan from before) keeps the list for after the first frame', async () => {
  const t = setup({ subtitles: english });
  await open(t);
  assert.ok(!t.asked.includes(LIST), 'not before the first frame: it may cost an ffprobe of the film');
  t.requests[0].resolve({ session: 's0', playlist: '/api/media/hls/s0/index.m3u8', start: 0 });
  await t.flush();
  const v = t.media();
  v.emit('loadedmetadata'); v.paused = false; v.currentTime = 5; v.emit('loadeddata'); v.emit('playing'); await t.flush();
  assert.equal(t.asked.filter(p => p === LIST).length, 1, 'after it');
});

test('a file still downloading keeps the list for after the first frame, even with the streams in the plan', async () => {
  // Review of round 4: its list is read off the downloading file itself (a direct ffprobe) at playback start.
  const t = setup({ subtitles: english, plan: { subtitle_streams: [{ index: 2, codec_type: 'subtitle', codec_name: 'subrip' }],
    downloading: { playable_seconds: 600 } } });
  await open(t);
  assert.ok(!t.asked.includes(LIST), 'not before the first frame');
});

// Day 30 (owner: "opensub isn't syncing properly"; docs/PLAY-NOW.md "Day 30: found subtitles in time"): the menu's
// Earlier and Later move the lines half a second at a time, and the nudge is kept with this file's pick on the server.
test('Earlier and Later move the lines half a second at a time and keep the nudge with the pick', async () => {
  const t = setup({ subtitles: english, vtts: ['WEBVTT\n\n00:00:10.000 --> 00:00:12.000\nA line\n'],
    plan: { subtitle_streams: [{ index: 2, codec_type: 'subtitle', codec_name: 'subrip' }] } });
  await t.playFrom(9.6);
  t.press('e0');
  await t.flush(6);
  assert.deepEqual(t.shown(), [], 'at 9.6 s the 10 s line is not on yet');
  const item = word => t.menu().find(el => el.kids.join('') === word);
  item('Earlier').onclick();
  assert.deepEqual(t.shown(), ['A line'], 'half a second earlier: on at 9.5 s');
  assert.equal(t.toasts.at(-1), 'Subtitles 0.5 s earlier'); // round 11 area 12: in words (it read "+0.5 s")
  assert.deepEqual(JSON.parse(JSON.stringify(t.puts.at(-1)[1].subtitle)), { id: 'e0', language: 'en', forced: false,
    default: false, label: 'English', shift: 0.5 });
  item('Later').onclick();
  item('Later').onclick();
  assert.deepEqual(t.shown(), [], 'half a second later than the file: off again');
  assert.equal(t.toasts.at(-1), 'Subtitles 0.5 s later'); // round 11 area 12: Later read "-0.5 s"
  assert.equal(t.puts.at(-1)[1].subtitle.shift, -0.5);
});

test('the nudge kept for this file comes back on the next open', async () => {
  const t = setup({ subtitles: english, vtts: ['WEBVTT\n\n00:00:10.000 --> 00:00:12.000\nA line\n'],
    plan: { subtitle_streams: [{ index: 2, codec_type: 'subtitle', codec_name: 'subrip' }] },
    progress: { tracks: { subtitle: { id: 'e0', language: 'en', forced: false, shift: 1 } } } });
  await t.playFrom(9.1);
  await t.flush(6);
  assert.deepEqual(t.shown(), ['A line'], 'the kept pick comes on by itself, a second early');
});

// Round 4 (the desk's BLOCKER): "Get English subtitles" (day 38: every account's; it was the administrator's "Find") is an action. Nothing but a press may
// ask for it: not the warm-ahead of the language this device chose last, not a remembered pick, not a hand-off.
const findEntry = { id: 'find', language: '', forced: false, default: false, action: 'find', label: 'Get English subtitles' };

test('Find is never asked by itself: not warmed for a remembered "en", not picked from a kept "find" or "en"', async () => {
  for (const progress of [{}, { tracks: { subtitle: { id: 'find', language: 'en', forced: false } } },
    { tracks: { subtitle: { id: 'e9', language: 'en', forced: false } } }]) {
    const t = setup({ subtitles: [findEntry], progress, kept: { 'clearstream.player.subtitles.last': 'en' },
      plan: { subtitle_streams: [] } });
    await t.playFrom(30);
    await t.flush(8);
    for (const timer of t.timers.splice(0)) if (timer.ms <= 5000) timer.fn();
    await t.flush(8);
    assert.deepEqual(t.vttUrls.filter((url) => url.includes('/find.vtt')), [], JSON.stringify(progress));
    assert.deepEqual(t.menu().map((el) => el.kids.join('')), ['Off', 'Get English subtitles'], 'no nudge for an action');
  }
});

test('a press on Find asks for it once and never saves "find" as the pick', async () => {
  const t = setup({ subtitles: [findEntry], vtts: ['WEBVTT\n\n00:00:31.000 --> 00:00:33.000\nFound\n'],
    plan: { subtitle_streams: [] } });
  await t.playFrom(30);
  t.press('find');
  await t.flush(8);
  assert.equal(t.vttUrls.filter((url) => url.includes('/find.vtt?at=')).length, 1);
  assert.ok(!t.vttUrls.some((url) => url.includes('ahead=1')));
  assert.deepEqual(t.puts.filter(([path, body]) => path.endsWith('/tracks') && body.subtitle?.id === 'find'), []);
});

test('the nudge stays with its track, is saved with the pick and stops at 30 s', async () => {
  const two = [...english, { id: 'e1', language: 'fr', forced: false, default: false, label: 'French' }];
  const t = setup({ subtitles: two, vtts: ['WEBVTT\n\n00:00:10.000 --> 00:00:12.000\nA line\n', 'WEBVTT\n'],
    plan: { subtitle_streams: [{ index: 2, codec_type: 'subtitle', codec_name: 'subrip' }] } });
  await t.playFrom(5);
  t.press('e0');
  await t.flush(6);
  const item = (word) => t.menu().find((el) => el.kids.join('') === word);
  for (let i = 0; i < 70; i++) item('Earlier').onclick();
  assert.equal(t.toasts.at(-1), 'Subtitles 30 s earlier', 'clamped: a pick past ±30 s would be refused');
  assert.equal(t.puts.at(-1)[1].subtitle.shift, 30);
  t.press('e1');
  await t.flush(6);
  const saved = t.puts.filter(([path]) => path.endsWith('/tracks')).at(-1)[1].subtitle;
  assert.equal(saved.id, 'e1');
  assert.equal(saved.shift, undefined, 'another track starts on its own time (no nudge kept)');
});

// Day 38 (owner P0: "put back get subtitles", "that shows nothing"): a file with no text tracks, only pictures,
// rendered from the list the server gives every account (tests/test_d38_get_subtitles.py checks the list itself
// for an administrator and a member): the press is an enabled entry, not a greyed line.
const pictureOnly = { id: 'i2', language: 'en', forced: false, default: false, label: 'English – shown as pictures',
  unavailable: 'Picture subtitles can’t be shown' };

test('day 38: a picture-only file’s menu has an enabled Get English subtitles press', async () => {
  const t = setup({ subtitles: [pictureOnly, findEntry], plan: { subtitle_streams: [] } });
  await t.playFrom(30);
  await t.flush(8);
  const entries = t.menu().map((el) => [el.kids.join(''), !!el.disabled]);
  assert.deepEqual(entries.slice(0, 3), [['Off', false], ['Get English subtitles', false],
    ['English – shown as pictures', true]]);
  const press = t.menu().find((el) => el.kids.join('') === 'Get English subtitles');
  assert.equal(press.attrs.role, 'menuitemradio', 'pressable like a track');
});

test('day 38: a press says Getting…, then becomes English: marked, remembered for the show and the next episode', async () => {
  let found = false;
  const fen = { id: 'fen', language: 'en', forced: false, default: false, label: 'English' };
  const t = setup({ subtitles: () => (found ? [pictureOnly, fen] : [pictureOnly, findEntry]),
    vtts: [new Promise((resolve) => setImmediate(() => {
      found = true;
      resolve({ body: 'WEBVTT\n\n00:00:31.000 --> 00:00:33.000\nFound\n', headers: { 'X-Subtitle-Track': 'fen' } });
    }))],
    series: { title: { title: 'Show', kind: 'series' }, season: 1, episode: 1 }, plan: { subtitle_streams: [] } });
  await t.playFrom(30);
  await t.flush(4);
  t.press('find');
  assert.deepEqual(t.shown(), ['Getting English subtitles…'], 'said while it is found');
  await t.flush(12);
  t.media().currentTime = 31.5;
  t.media().emit('timeupdate');
  await t.flush(4);
  assert.deepEqual(t.shown(), ['Found']);
  assert.equal(t.vttUrls.filter((url) => url.includes('/find.vtt?at=')).length, 1, 'asked once');
  assert.ok(!t.vttUrls.some((url) => url.includes('/fen.vtt')), 'what the press brought is kept, not asked again');
  const marked = t.menu().find((el) => el._value?.id === 'fen');
  assert.ok(marked, 'the menu lists the found track');
  const showKey = [...t.storage.keys()].find((key) => key.includes('subtitles') && key.endsWith(':show'));
  assert.ok(showKey, `the show's pick is kept (${[...t.storage.keys()]})`);
  assert.deepEqual(JSON.parse(t.storage.get(showKey)), { language: 'en', forced: false });
  assert.equal(t.storage.get('clearstream.player.subtitles.last'), 'en');
  assert.deepEqual(t.puts.filter(([path, body]) => path.endsWith('/tracks') && body.subtitle?.id === 'find'), []);
});

test('day 38: a press the server refuses says its words and turns subtitles off', async () => {
  const t = setup({ subtitles: [pictureOnly, findEntry], plan: { subtitle_streams: [] },
    vtts: [{ status: 422, json: { detail: 'No English subtitles found for this file.' } }] });
  await t.playFrom(30);
  t.press('find');
  await t.flush(8);
  assert.equal(t.toasts.at(-1), 'No English subtitles found for this file.');
  assert.deepEqual(t.shown(), []);
});
