// Subtitles that fail, picture-only tracks and seeks during an ask (docs/IOS-PLAYBACK.md, "Instant subtitles",
// round 3). Runs the real openPlayer with a native-HLS media element, as tests/mobile_player.cjs does, and keeps
// every timer with its delay instead of running it.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function setup({ subtitles = [], vtts = [], language = 'en-US', audio = 'eng' } = {}) {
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
  const storage = new Map();
  const localStorage = { getItem: key => storage.get(key) ?? null, setItem: (key, value) => storage.set(key, value), removeItem: key => storage.delete(key) };
  const api = (path, options = {}) => {
    asked.push(path);
    if (path.endsWith('/subtitles')) return Promise.resolve(subtitles);
    if (path.split('?')[0].endsWith('/playback-info'))
      return Promise.resolve({ mode: 'transcode', duration: 3000, convertible: true,
        audio: [{ codec: 'aac', channels: 2, language: audio, default: true }] });
    if (path === '/api/playback/1' && options.method !== 'PUT') return Promise.resolve({ position: 0, duration: 3000, updated_at: 0, server_time: Date.now() / 1000 });
    if (path.startsWith('/api/media/1/hls?')) return new Promise((resolve, reject) => requests.push({ resolve, reject }));
    return Promise.resolve(null);
  };
  const ctx = vm.createContext({ state: { player: null, username: 'viewer' }, $, api, document, localStorage,
    navigator: { vendor: 'Apple Computer, Inc.', language }, Image: class { addEventListener() {} },
    h: (tag, attrs, ...kids) => Object.assign(new Element(tag, attrs), { kids: kids.flat() }),
    icon() {}, toast: message => toasts.push(message), stopCardPreview() {}, presentPlayer: dialog => dialog.showModal(),
    autoPip: () => false, takeWarmStart: () => null, greedyWanted: () => false, greedyPref: (_key, fallback) => fallback,
    greedyPrefSet() {}, greedyKeys: {}, fmtClock: String, setInterval() {}, clearInterval() {},
    setTimeout: (fn, ms) => timers.push({ fn, ms, name: fn.name }), clearTimeout() {}, window,
    fetch: async (url) => {
      if (/\.vtt(\?|$)/.test(String(url))) {
        vttUrls.push(String(url));
        const next = vtts.shift() ?? 'WEBVTT\n';
        const body = await next;
        if (body && body.status) return { ok: false, status: body.status, json: async () => body.json, text: async () => '' };
        return { ok: true, text: async () => body };
      }
      return { ok: true, arrayBuffer: async () => new ArrayBuffer(0), text: async () => '' };
    } });
  ctx.showOverlay = () => {};
  const source = fs.readFileSync('app/static/app.js', 'utf8');
  vm.runInContext(source.slice(source.indexOf('const languageNames = '), source.indexOf('// ---------- home ----------')), ctx);
  vm.runInContext(source.slice(source.indexOf('function trickplayTile('), source.indexOf('function presentPlayer(')), ctx);
  vm.runInContext(source.slice(source.indexOf('async function openPlayer('), source.indexOf('\n$("#reindex-library")')), ctx);
  const flush = async (n = 3) => { for (let i = 0; i < n; i++) await new Promise(setImmediate); };
  const media = () => elements.find(el => el.tag === 'video' && el.attrs.playsinline);
  const t = { vttUrls, toasts, timers, elements, flush, media,
    // Open, start, and play from `time` (the first frame loads the track list).
    async playFrom(time) {
      ctx.openPlayer({ id: 1, title: 'Test film', kind: 'video', has_poster: true });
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
  return t;
}

// Day 28: `auto` as the server marks it for an English account (app/language.py): on under another soundtrack.
const english = [{ id: 'e0', language: 'en', forced: false, default: false, label: 'English', auto: 'other' }];
const clock = s => new Date(s * 1000).toISOString().slice(11, 23);
const partial = (notes, covers, cues) => 'WEBVTT\n\nNOTE clearstream-partial\n\n' + notes.map(n => `${n}\n\n`).join('')
  + covers.map(([a, b]) => `NOTE clearstream-covers ${a.toFixed(3)} ${b.toFixed(3)}\n\n`).join('')
  + cues.map(([a, b, text]) => `${clock(a)} --> ${clock(b)}\n${text}`).join('\n\n') + '\n';
const UNREADABLE = 'NOTE clearstream-failed These subtitles couldn’t be read from this file';

test('a track whose cues cannot be read says so once and turns off, instead of "Loading…" and an ask every 1.5 s', async () => {
  const t = setup({ subtitles: english, vtts: [partial([UNREADABLE], [], [])] });
  await t.playFrom(600);
  t.press('e0'); await t.flush();
  assert.deepEqual(t.toasts, ['These subtitles couldn’t be read from this file.']);
  assert.deepEqual(t.shown(), [], 'off, no notice left in the picture');
  assert.equal(t.again().length, 0, 'and no further asks');
  t.media().currentTime = 1200; t.media().emit('seeked'); t.media().emit('timeupdate'); await t.flush();
  assert.equal(t.vttUrls.length, 1);
});

test('a place that cannot be read keeps the cues held elsewhere, says so once and waits 15 s before asking again', async () => {
  const t = setup({ subtitles: english, vtts: [partial([], [[100, 340]], [[101, 103, 'Near']]), partial([UNREADABLE], [[100, 340]], [[101, 103, 'Near']]),
    partial([UNREADABLE], [[100, 340]], [[101, 103, 'Near']])] });
  await t.playFrom(101.5);
  t.press('e0'); await t.flush();
  assert.deepEqual(t.shown(), ['Near']);
  t.media().currentTime = 900; t.media().emit('seeked'); await t.flush();
  assert.equal(t.vttUrls.length, 2);
  assert.deepEqual(t.toasts, ['These subtitles couldn’t be read from this file.']);
  assert.deepEqual(t.shown(), [], 'no "Loading English subtitles…" that never ends');
  assert.equal(t.again().at(-1).ms, 15000, 'asked again in 15 s, not 1.5 s');
  t.media().emit('timeupdate'); t.media().emit('seeked'); await t.flush();
  assert.equal(t.vttUrls.length, 2, 'seeks and time updates meanwhile ask for nothing');
  t.again().at(-1).fn(); await t.flush();
  assert.equal(t.vttUrls.length, 3);
  assert.equal(t.toasts.length, 1, 'said once per track');
  t.media().currentTime = 102; t.media().emit('timeupdate'); await t.flush();
  assert.deepEqual(t.shown(), ['Near'], 'the cues held stay on');
});

test('when the whole track will not follow, the player stops its 15 s asks and asks only as the playhead moves on', async () => {
  const t = setup({ subtitles: english, vtts: [partial(['NOTE clearstream-windows-only'], [[592, 832]], [[600, 603, 'Here']]),
    partial(['NOTE clearstream-windows-only'], [[832, 1072]], [[840, 842, 'Later']])] });
  await t.playFrom(600.5);
  t.press('e0'); await t.flush();
  assert.deepEqual(t.shown(), ['Here']);
  assert.equal(t.again().length, 0, 'no 15 s poll for a whole track that is not coming');
  assert.deepEqual(t.toasts, [], 'the viewer still has subtitles: nothing to say');
  t.media().currentTime = 810; t.media().emit('seeked'); await t.flush();
  assert.deepEqual(t.vttUrls.slice(1), ['/api/media/1/subtitles/e0.vtt?at=810.0'], 'near the end of what is held, it asks');
});

test('a first ask the server refuses says why, in its words', async () => {
  const t = setup({ subtitles: english, vtts: [{ status: 422, json: { detail: 'These subtitles took too long to read' } }] });
  await t.playFrom(50);
  t.press('e0'); await t.flush();
  assert.deepEqual(t.toasts, ['These subtitles took too long to read.']);
});

test('an answer for a place the viewer has seeked away from is followed by an ask for the new place at once', async () => {
  let release;
  const first = new Promise(resolve => { release = resolve; });
  const t = setup({ subtitles: english, vtts: [first, partial([], [[1992, 2232]], [[2000, 2002, 'Far']])] });
  await t.playFrom(100);
  t.press('e0'); await t.flush();
  t.media().currentTime = 2000; t.media().emit('seeked'); await t.flush();
  release(partial([], [[100, 340]], [[101, 103, 'Near']])); await t.flush();
  assert.equal(t.again().at(-1).ms, 0, 'not 1.5 s later');
  t.again().at(-1).fn(); await t.flush();
  assert.deepEqual(t.vttUrls.slice(1), ['/api/media/1/subtitles/e0.vtt?at=2000.0']);
  assert.deepEqual(t.shown(), ['Far']);
  assert.equal(t.again().at(-1).ms, 15000, 'then the usual 15 s for the rest');
});

test('picture subtitles are listed greyed out, never chosen or asked for; a film with only those still has the button', async () => {
  const pictures = [{ id: 'i0', language: '', forced: false, default: false, label: 'English – picture subtitles, can’t be shown', unavailable: 'picture subtitles, can’t be shown' }];
  const t = setup({ subtitles: pictures, language: 'en-US', audio: 'kor' });
  await t.playFrom(10);
  const items = t.menu();
  assert.deepEqual(items.map(el => el.kids.join('')), ['Off', 'English – picture subtitles, can’t be shown']);
  assert.equal(items[1].attrs.disabled, true);
  assert.notEqual(items[1].attrs.role, 'menuitemradio');
  const button = t.elements.find(el => el.kids?.some?.(k => k?.kids?.includes?.('Subtitles')));
  assert.equal(button.hidden, false, 'the Subtitles button shows, so the menu can say why');
  assert.equal(t.vttUrls.length, 0, 'nothing comes on by itself, even under a Korean soundtrack');
  const mixed = setup({ subtitles: [...english, ...pictures], language: 'en-US', audio: 'kor' });
  await mixed.playFrom(10); await mixed.flush();
  assert.deepEqual(mixed.vttUrls.map(u => u.split('?')[0]), ['/api/media/1/subtitles/e0.vtt'], 'the text track comes on');
});
