// The track list asked for at once when the playback plan says the server kept the file's subtitle streams
// (docs/IOS-PLAYBACK.md, "Instant subtitles", round 4): the list then costs no ffprobe, so the Subtitles menu is
// ready before the first frame. Same harness as tests/subtitles_failures.cjs (the real openPlayer, timers kept).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function setup({ subtitles = [], vtts = [], language = 'en-US', audio = 'eng', plan = {}, progress = {}, kept = {}, series = null, display = null, known = null, warm = null, recover = null, subsOff = false } = {}) {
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
    get lastElementChild() { return this.children.at(-1); }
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
  const localStorage = { key: i => [...storage.keys()][i], get length() { return storage.size; },
    getItem: key => storage.get(key) ?? null, setItem: (key, value) => storage.set(key, value), removeItem: key => storage.delete(key) };
  const puts = [];  // day 30: what the player saves (the subtitle pick with its nudge)
  const api = (path, options = {}) => {
    asked.push(path);
    if (options.method === 'PUT') puts.push([path, options.json]);
    if (path.endsWith('/display')) return Promise.resolve(typeof display === 'function' ? display() : display);
    if (path === '/api/media/screens/taken') return Promise.resolve({ text: 'Other screen' });
    if (recover === 'Try again' && path.split('?')[0].endsWith('/playback-info')) {
      recover = null;
      return Promise.reject({ status: 503 });
    }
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
    icon() {}, signedWords: String, toast: message => (toasts.push(message), { remove() {} }), stopCardPreview() {}, presentPlayer: dialog => dialog.showModal(),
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
  const media = () => elements.findLast(el => el.tag === 'video' && el.attrs.playsinline);
  const t = { asked, vttUrls, toasts, timers, elements, flush, media, requests, puts,
    // Open, start, and play from `time` (the first frame loads the track list).
    async playFrom(time) {
      const action = recover;
      const file = { id: 1, title: 'Test film', kind: 'video', has_poster: true };
      if (warm) {
        ctx.primeVideo = () => {};
        ctx.localFor = () => ({ media: file });
        vm.runInContext(source.slice(source.indexOf('async function pressPlay('), source.indexOf('function artworkControl(')), ctx);
        ctx.pressPlay({ title: { title: 'Film', kind: 'movie', title_id: 'tt8' }, avail: { plans: { 1: warm } } });
      } else ctx.openPlayer(file, undefined, series, { subsOff, known });
      await flush();
      if (action) {
        if (action === 'Play here instead') {
          requests[0].reject({ status: 409, message: 'Other screen' });
          await flush();
        }
        const button = elements.find(el => el.tag === 'button' && el.kids?.includes(action));
        assert.ok(button, action);
        button.onclick();
        await flush(6);
      }
      requests.at(-1).resolve({ session: 's0', playlist: '/api/media/hls/s0/index.m3u8', start: 0 });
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
  assert.deepEqual(t.menu().map(el => el.textContent || el.kids.join('')), ['Off', 'English', 'Timing: in sync', 'Earlier', 'Later', 'Reset', 'Subtitle look…']);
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

// Day 30 (docs/PLAY-NOW.md "Day 30: found subtitles in time"): the menu's Earlier and Later move the lines half a
// second at a time, and the nudge is kept with this file's pick on the server.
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

// Day 38: a file with no text tracks, only pictures, rendered from the list the server gives every account
// (tests/test_d38_get_subtitles.py checks the list itself for an administrator and a member): the press is an enabled
// entry, not a greyed line.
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

test('a saved uncertain subtitle warns once on the first line, never on prefetch or Off', async () => {
  for (const state of ['unconfirmed', 'confirmed', 'off']) {
    const track = { ...english[0], id: 'fen', label: 'English (may appear too early or too late)',
      timing_unverified: state !== 'confirmed', warning: state !== 'confirmed' ? 'Subtitles may appear too early or too late.' : '' };
    const t = setup({ subtitles: [track], vtts: ['WEBVTT\n\n00:00:10.000 --> 00:00:12.000\nLine\n'],
      progress: { tracks: { subtitle: state === 'off' ? 'off' : { ...track, shift: 1 } } },
      kept: { 'clearstream.player.subtitles.last': 'en' } });
    await t.playFrom(8);
    await t.flush(6);
    assert.deepEqual(t.toasts, []);
    const v = t.media();
    for (const time of [9.1, 9.2, 9.3]) { v.currentTime = time; v.emit('timeupdate'); }
    await t.flush();
    assert.deepEqual(t.shown(), state === 'off' ? [] : ['Line']);
    assert.deepEqual(t.toasts, state === 'unconfirmed' ? ['Subtitles may appear too early or too late.'] : []);
    assert.equal(t.puts.filter(([path]) => path.endsWith('/tracks')).length, 0);
    if (state === 'unconfirmed') {
      const row = t.menu().find(el => el._value?.id === 'fen');
      assert.equal(row.getAttribute('aria-checked'), 'true');
      assert.match(row.kids.join(''), /may appear too early or too late/);
      assert.ok(t.menu().some(el => el.textContent === 'Timing: 1 s earlier'));
    }
  }
});

test('auto selection prefers the matching movie track and leaves the old nudge on its file', async () => {
  const found = { ...english[0], id: 'fen', timing_unverified: true, prefer: 'e1', label: 'English (may appear too early or too late)' };
  const t = setup({ subtitles: [found, { ...english[0], label: 'Signs & Songs' }, { ...english[0], id: 'e1' }], vtts: ['WEBVTT\n\n00:00:10.000 --> 00:00:10.500\nLine\n'],
    progress: { tracks: { subtitle: { ...found, shift: 1 } } } });
  await t.playFrom(10.1);
  await t.flush(6);
  assert.deepEqual(t.shown(), ['Line']);
  assert.deepEqual(t.toasts, []);
  assert.equal(t.menu().find(el => el._value?.id === 'e1').getAttribute('aria-checked'), 'true');
  assert.equal(t.menu().find(el => el._value?.id === 'fen').getAttribute('aria-checked'), 'false');
  assert.ok(!t.vttUrls.some(url => /\/(fen|e0)\.vtt/.test(url)));
  assert.ok(!t.puts.some(([path]) => path.endsWith('/tracks')));
});

test('Off selected on one episode survives an older per-file pick on the next', async () => {
  const series = { title: { title: 'Show', kind: 'series' }, season: 1, episode: 1 };
  const first = setup({ series, subtitles: english, progress: { tracks: { subtitle: english[0] } } });
  await first.playFrom(10);
  first.menu()[0].emit('click');
  await first.flush();
  assert.equal(first.puts.find(([url]) => url.endsWith('/tracks'))[1].subtitle, 'off');
  const fen = { ...english[0], id: 'fen', prefer: 'e0' };
  const next = setup({ series: { ...series, episode: 2 }, kept: Object.fromEntries(first.storage),
    subtitles: [fen, ...english], progress: { tracks: { subtitle: fen } } });
  await next.playFrom(10);
  await next.flush(6);
  assert.equal(next.menu()[0].getAttribute('aria-checked'), 'true');
  assert.ok(!next.vttUrls.some(url => !url.includes('ahead=1')));
  assert.ok(!next.puts.some(([path]) => path.endsWith('/tracks')));
});

test('Get subtitles warns on the first displayed line even with the new list still pending', async () => {
  let release, calls = 0;
  const list = new Promise(resolve => { release = resolve; });
  const warning = 'Subtitles may appear too early or too late.';
  const t = setup({ subtitles: () => calls++ ? list : [findEntry], plan: { subtitle_streams: [] },
    vtts: [{ body: 'WEBVTT\n\n00:00:10.000 --> 00:00:12.000\nFound\n',
      headers: { 'X-Subtitle-Track': 'fen', 'X-Subtitle-Warning': warning } }] });
  await t.playFrom(10.1);
  t.press('find');
  await t.flush(8);
  assert.deepEqual(t.shown(), ['Found']);
  assert.deepEqual(t.toasts, [warning]);
  t.media().currentTime = 13;
  t.media().emit('timeupdate');
  release([{ ...english[0], id: 'fen', warning }]);
  await t.flush(6);
  assert.deepEqual(t.toasts, [warning]);
});

const savedDownload = { ...english[0], id: 'fen', prefer: 'e0' };
const line = 'WEBVTT\n\n00:00:10.000 --> 00:00:12.000\nLine\n';
const withDownload = () => ({ progress: { tracks: { subtitle: savedDownload } },
  subtitles: [savedDownload, ...english], vtts: [line] });

for (const recover of ['Try again', 'Play here instead']) {
  test('inherited Off survives ' + recover, async () => {
    const t = setup({ ...withDownload(), recover, subsOff: true });
    await t.playFrom(10.1);
    await t.flush(6);
    assert.deepEqual(t.vttUrls, []);
    assert.deepEqual(t.shown(), []);
    assert.equal(t.menu()[0].getAttribute('aria-checked'), 'true');
    assert.ok(!t.puts.some(([path]) => path.endsWith('/tracks')));
  });
}

for (const manual of [false, true]) {
  test('a late show name respects ' + (manual ? 'a manual pick' : 'show Off'), async () => {
    let identify;
    const display = new Promise(resolve => { identify = resolve; });
    const kept = { 'clearstream.player.subtitles:viewer:show': JSON.stringify('off') };
    const t = setup({ ...withDownload(), display, kept });
    await t.playFrom(10.1);
    await t.flush();
    assert.deepEqual(t.vttUrls, [], "no automatic request while the show is unknown");
    if (manual) t.press('e0');
    identify({ title: 'Show', kind: 'series', title_id: 'tt7', subtitle: 'S1 E2' });
    await t.flush(6);
    assert.deepEqual(t.shown(), manual ? ['Line'] : []);
    assert.equal(t.menu()[0].getAttribute('aria-checked'), String(!manual));
    assert.equal(t.puts.filter(([path]) => path.endsWith('/tracks')).length, Number(manual));
  });
}

test('adopting Find cannot overwrite another screen’s newer Off with a second PUT', async () => {
  let release, found = false;
  const pending = new Promise(resolve => { release = resolve; });
  const t = setup({ subtitles: () => found ? [savedDownload] : [findEntry], vtts: [pending] });
  await t.playFrom(10.1);
  t.press('find');
  await t.flush();
  // The server guarded the write while Find ran. Its successful body still names fen.
  found = true;
  release({ body: line, headers: { 'X-Subtitle-Track': 'fen' } });
  await t.flush(8);
  assert.deepEqual(t.shown(), ['Line']);
  assert.equal(t.menu().find(row => row._value?.id === 'fen').getAttribute('aria-checked'), 'true');
  assert.deepEqual(t.puts.filter(([path]) => path.endsWith('/tracks')), []);
});

test('batch 7: Off picked while Get is finding is numbered after the press, so the NAS keeps Off', async () => {
  const t = setup({ subtitles: [findEntry], vtts: [new Promise(() => {})], plan: { subtitle_streams: [] } });
  await t.playFrom(30);
  t.press('find');
  await t.flush();
  const asked = new URL(t.vttUrls.find(url => url.includes('/find.vtt?')), 'http://nas');
  const screen = asked.searchParams.get('screen'), pick = Number(asked.searchParams.get('pick'));
  assert.match(screen, /^[A-Za-z0-9_-]{8,40}$/);
  assert.ok(pick >= 1, asked.search);
  t.menu().find(el => el.kids.join('') === 'Off').emit('click');
  await t.flush();
  const off = t.puts.filter(([path, body]) => path.endsWith('/tracks') && body.subtitle === 'off');
  assert.equal(off.length, 1);
  assert.equal(off[0][1].screen, screen, 'the same page name');
  assert.ok(off[0][1].pick > pick, 'Off is numbered after the press');
});

test('the filename fallback never grants permission to draw over show Off', async () => {
  let identify;
  const display = new Promise(resolve => { identify = resolve; });
  const t = setup({ ...withDownload(), display,
    kept: { 'clearstream.player.subtitles:viewer:show': JSON.stringify('off') } });
  await t.playFrom(10.1);
  assert.deepEqual(t.vttUrls, []);
  t.timers.find(timer => timer.name === 'headingFallback').fn();
  await t.flush();
  assert.deepEqual(t.shown(), []);
  assert.deepEqual(t.vttUrls, []);
  identify({ title: 'Show', kind: 'series', title_id: 'tt7', subtitle: 'S1 E2' });
  await t.flush();
  assert.deepEqual(t.shown(), []);
  assert.ok(!t.puts.some(([path]) => path.endsWith('/tracks')));
});

test('late confirmation of the same show keeps the timing on the preferred track', async () => {
  let identify;
  const display = new Promise(resolve => { identify = resolve; });
  const series = { title: { title: 'Show', kind: 'series' }, season: 1, episode: 2 };
  const t = setup({ ...withDownload(), display, series });
  await t.playFrom(9.6);
  const earlier = () => t.menu().find(el => el.kids.includes('Earlier')).onclick();
  earlier();
  assert.deepEqual(t.shown(), ['Line']);
  assert.equal(t.puts.at(-1)[1].subtitle.shift, .5);
  identify({ title: 'Show', kind: 'series', title_id: 'tt7', subtitle: 'S1 E2' });
  await t.flush();
  t.media().currentTime = 9.7;
  t.media().emit('timeupdate');
  assert.deepEqual(t.shown(), ['Line']);
  earlier();
  assert.equal(t.puts.at(-1)[1].subtitle.shift, 1);
});

test('automatic captions start when a stalled lookup names a film', async () => {
  let identify;
  const display = new Promise(resolve => { identify = resolve; });
  const t = setup({ ...withDownload(), display, kept: { 'clearstream.player.subtitles:viewer:other': JSON.stringify('off') } });
  await t.playFrom(10.1);
  t.timers.find(timer => timer.name === 'headingFallback').fn();
  await t.flush();
  assert.deepEqual(t.shown(), []);
  identify({ title: 'Film', kind: 'movie', title_id: 'tt8' });
  await t.flush();
  assert.deepEqual(t.shown(), ['Line']);
});

const showKey = 'clearstream.player.subtitles:viewer:show';
const off = JSON.stringify('off');
const show = { title: 'Show', kind: 'series', title_id: 'tt7', subtitle: 'S1 E2' };
for (const blocked of [false, true]) {
  test('first manual saved ID keeps its shift before identification, possible Off ' + blocked, async () => {
    let resolve;
    const display = new Promise(r => { resolve = r; });
    const t = setup({ subtitles: english, progress: { tracks: { subtitle: { ...english[0], shift: .5 } } },
      display, kept: blocked ? { [showKey]: off } : {}, vtts: [line] });
    await t.playFrom(9.6);
    t.timers.find(timer => timer.name === 'headingFallback').fn();
    t.press('e0');
    await t.flush();
    assert.equal(t.puts.at(-1)[1].subtitle.shift, .5);
    assert.deepEqual(t.shown(), ['Line']);
    resolve(show);
    await t.flush();
    t.media().currentTime = 9.7;
    t.media().emit('timeupdate');
    assert.deepEqual(t.shown(), ['Line']);
    t.menu()[0].emit('click');
    t.press('e0');
    assert.equal(t.puts.at(-1)[1].subtitle.shift || 0, 0);
  });
}

for (const pick of ['off', 'fen']) {
  test('manual ' + pick + ' writes only the identified show, never stale Continue', async () => {
    let resolve;
    const display = new Promise(r => { resolve = r; });
    const t = setup({ ...withDownload(), display, known: { ...show, title: 'Old' },
      kept: pick === 'fen' ? { [showKey]: off } : {} });
    await t.playFrom(10.1);
    if (pick === 'off') t.menu()[0].emit('click');
    else t.press(pick);
    await t.flush();
    const writes = () => t.puts.filter(([url]) => url.endsWith('/tracks'));
    assert.equal(writes().length, 1);
    assert.equal(writes()[0][1].subtitle.id || writes()[0][1].subtitle, pick);
    assert.equal(t.storage.has(showKey.replace(':show', ':old')), false);
    resolve(show);
    await t.flush();
    assert.equal(t.storage.get(showKey), pick === 'off' ? off : JSON.stringify({ language: 'en', forced: false }));
    assert.equal(writes().length, 1);
    assert.deepEqual(t.shown(), pick === 'off' ? [] : ['Line']);
  });
}

for (const failed of [false, true]) {
  test('Get & play draws the opening line despite ' + (failed ? '503' : 'slow display'), async () => {
    let resolve, reject;
    const display = new Promise((yes, no) => { resolve = yes; reject = no; });
    const warm = { info: { mode: 'transcode', audio: [], duration: 3000, downloading: { playable_seconds: 300 } },
      progress: withDownload().progress };
    const t = setup({ ...withDownload(), display, warm, kept: failed ? { [showKey]: off } : {} });
    await t.playFrom(10.1);
    if (failed) reject({ status: 503 });
    await t.flush();
    assert.equal(t.requests.length, 1);
    assert.deepEqual(t.shown(), ['Line']);
    t.media().currentTime = 12.2;
    resolve({ title: 'Film', kind: 'movie', title_id: 'tt8' });
    t.media().emit('timeupdate');
    await t.flush();
    assert.equal(t.vttUrls.length, 1);
  });
}

for (const blocked of [true, false]) {
  test('unnamed web play after a 503, possible Off ' + blocked, async () => {
    let reject;
    const display = new Promise((_, no) => { reject = no; });
    const t = setup({ ...withDownload(), display, kept: { [blocked ? showKey : showKey.replace('viewer', 'other')]: off } });
    await t.playFrom(10.1);
    reject({ status: 503 });
    await t.flush();
    assert.deepEqual(t.shown(), blocked ? [] : ['Line']);
    assert.equal(t.vttUrls.length, Number(!blocked));
    if (blocked) {
      t.press('e0');
      await t.flush();
      assert.deepEqual(t.shown(), ['Line']);
      assert.equal(t.storage.get(showKey), off);
    }
  });
}

test('pending show writes only the latest choice and resets the nudge on a real switch', async () => {
  let resolve;
  const display = new Promise(r => { resolve = r; });
  const t = setup({ ...withDownload(), progress: { tracks: { subtitle: { ...savedDownload, shift: .5 } } },
    display, kept: { [showKey]: off } });
  await t.playFrom(9.6);
  t.press('fen');
  assert.equal(t.puts.at(-1)[1].subtitle.shift, .5);
  t.press('e0');
  assert.equal(t.puts.at(-1)[1].subtitle.shift || 0, 0);
  t.menu()[0].emit('click');
  resolve(show);
  await t.flush();
  assert.equal(t.storage.get(showKey), off);
  assert.deepEqual(t.shown(), []);
  assert.equal(t.puts.filter(([url]) => url.endsWith('/tracks')).length, 3);
});

for (const adjust of [false, true]) {
  test('late show dialogue replaces only untouched signs, adjusted ' + adjust, async () => {
    let identify;
    const display = new Promise(r => { identify = r; });
    const t = setup({ display, kept: { [showKey]: JSON.stringify({ language: 'en', forced: false }) },
      subtitles: [{ ...english[0], forced: true, auto: 'same' }, { ...english[0], id: 'e1', auto: 'other' }],
      vtts: [line, line.replace('Line', 'Dialogue')] });
    await t.playFrom(adjust ? 9.6 : 10.1);
    const earlier = () => t.menu().find(row => row.kids.includes('Earlier')).onclick();
    if (adjust) earlier();
    assert.deepEqual(t.shown(), ['Line']);
    identify(show);
    await t.flush();
    t.media().currentTime += .1;
    t.media().emit('timeupdate');
    assert.deepEqual(t.shown(), [adjust ? 'Line' : 'Dialogue']);
    if (adjust) {
      earlier();
      assert.equal(t.puts.at(-1)[1].subtitle.id, 'e0');
      assert.equal(t.puts.at(-1)[1].subtitle.shift, 1);
    }
  });
}

for (const outcome of ['retry', 'late', 'manual']) {
  test('a possible Off gets bounded recovery and a way to choose subtitles, ' + outcome, async () => {
    let calls = 0, identify;
    const t = setup({ ...withDownload(), kept: { [showKey.replace(':show', ':other')]: off }, display() {
      calls++;
      if (calls === 1 && outcome === 'late') return new Promise(r => { identify = r; });
      if (calls === 2 && outcome === 'retry') return show;
      return Promise.reject({ status: 503 });
    } });
    await t.playFrom(10.1);
    assert.equal(t.vttUrls.length, 0);
    for (let i = 0; i < 5; i++) {
      const timer = t.timers.filter(z => z.name === 'subtitleIdentity')[i];
      if (!timer) break;
      timer.fn();
      await t.flush();
    }
    assert.equal(calls, outcome === 'retry' ? 2 : 3);
    if (outcome === 'retry') assert.deepEqual(t.toasts, []);
    else {
      assert.deepEqual(t.toasts, ['Open Subtitles to choose a track.']);
      assert.equal(t.vttUrls.length, 0);
      if (identify) identify(show);
      else t.press('e0');
      await t.flush();
    }
    assert.deepEqual(t.shown(), ['Line']);
  });
}

for (const manual of [false, true]) {
  test('a confirmed show Off stays quiet unless the viewer chose a track, manual ' + manual, async () => {
    let calls = 0;
    const t = setup({ ...withDownload(), kept: { [showKey]: off }, display() {
      return ++calls === 1 ? Promise.reject({ status: 503 }) : show;
    } });
    await t.playFrom(10.1);
    if (manual) { t.press('e0'); await t.flush(); }
    for (const timer of t.timers.filter(z => z.name === 'subtitleIdentity')) {
      timer.fn();
      await t.flush();
    }
    assert.deepEqual(t.toasts, []);
    assert.equal(t.vttUrls.length, Number(manual));
    assert.deepEqual(t.shown(), manual ? ['Line'] : []);
    assert.equal(calls, manual ? 1 : 2);
  });
}

// Both answers are HTTP 200. Only the catalog answer identifies the series.
const filenameShow = { ...show, title: 'Salt and Pepper', title_id: null };
const matchedShow = { ...show, title: 'Salt & Pepper', title_id: 'tt7' };
const realKey = showKey.replace(':show', ':saltpepper');
const guessedKey = showKey.replace(':show', ':saltandpepper');
for (const originalFirst of [false, true]) {
  for (const manual of [false, true]) {
    test('filename cannot authorize captions or receive Off, original first ' + originalFirst + ', manual ' + manual, async () => {
      const replies = [];
      const t = setup({ ...withDownload(), display: () => new Promise(r => replies.push(r)),
        kept: { [manual ? showKey : realKey]: off } });
      await t.playFrom(10.1);
      t.timers.find(z => z.name === 'subtitleIdentity').fn();
      await t.flush();
      assert.equal(replies.length, 2);
      replies[originalFirst ? 0 : 1](filenameShow);
      await t.flush();
      if (manual) t.menu()[0].emit('click');
      await t.flush();
      assert.equal(t.storage.has(guessedKey), false, 'filename received a show write');
      assert.deepEqual(t.shown(), [], 'filename was allowed to draw over Off');
      replies[originalFirst ? 1 : 0](matchedShow);
      await t.flush();
      assert.equal(t.storage.get(realKey), off);
      assert.deepEqual(t.shown(), []);
      assert.equal(t.vttUrls.length, 0);
    });
  }
}
for (const retry of [false, true]) {
  test('audio selection uses the same confirmed key as captions, retry ' + retry, async () => {
    let calls = 0;
    const t = setup({ ...withDownload(), kept: { [showKey]: off },
      known: { ...show, title: 'Old' }, plan: { audio: [{ language: 'eng', default: true }, { language: 'spa' }] },
      display: () => ++calls === 1 && retry ? Promise.reject({ status: 503 }) : matchedShow });
    await t.playFrom(10.1);
    if (retry) {
      t.timers.find(z => z.name === 'subtitleIdentity').fn();
      await t.flush();
    }
    assert.deepEqual(t.shown(), ['Line']);
    t.elements.find(e => e.attrs['aria-label'] === 'Audio track').children.find(e => e._value === 1).emit('click');
    await t.flush();
    assert.equal(t.puts.filter(([, body]) => body.audio?.language === 'spa').length, 1);
    assert.equal(t.storage.has('clearstream.player.audio:viewer:old'), false, 'wrote the stale Continue key');
    assert.equal(JSON.parse(t.storage.get('clearstream.player.audio:viewer:saltpepper')).language, 'spa');
  });
}

test('catalog first, late filename cannot take the show write', async () => {
  const replies = [];
  const t = setup({ ...withDownload(), display: () => new Promise(r => replies.push(r)), kept: { [showKey]: off } });
  await t.playFrom(10.1);
  t.timers.find(z => z.name === 'subtitleIdentity').fn();
  await t.flush();
  replies[1](matchedShow);
  await t.flush();
  assert.deepEqual(t.shown(), ['Line']);
  replies[0](filenameShow);
  await t.flush();
  t.menu()[0].emit('click');
  assert.equal(t.storage.has(guessedKey), false);
  assert.equal(t.storage.get(realKey), off);
});

test('filename only keeps bounded recovery and the manual prompt', async () => {
  let calls = 0;
  const t = setup({ ...withDownload(), display: () => { calls++; return filenameShow; }, kept: { [realKey]: off } });
  await t.playFrom(10.1);
  for (const timer of t.timers.filter(z => z.name === 'subtitleIdentity')) {
    timer.fn();
    await t.flush();
  }
  assert.equal(t.vttUrls.length, 0);
  assert.equal(calls, 3);
  assert.deepEqual(t.toasts, ['Open Subtitles to choose a track.']);
});

for (const source of ['Continue', 'filename', 'file', 'catalog']) {
  test('initial soundtrack and subtitle Off use separate evidence on ' + source, async () => {
    let identify;
    const waiting = new Promise(r => { identify = r; });
    const options = withDownload();
    if (source === 'file') options.progress.tracks.audio = { language: 'eng', title: 'English' };
    const t = setup({ ...options,
      known: source === 'filename' ? filenameShow : { kind: 'series', title: 'Salt and Pepper', subtitle: 'S2 · E3' },
      display: source === 'catalog' ? matchedShow : waiting,
      plan: { audio: [{ language: 'spa', title: 'Español' }, { language: 'eng', title: 'English', default: true }] },
      kept: { [realKey]: off, 'clearstream.player.audio:viewer:saltandpepper': JSON.stringify({ language: 'spa', title: 'Español' }) },
    });
    await t.playFrom(10.1);
    const first = t.asked.find(url => url.includes('/hls?'));
    assert.match(first, source === 'Continue' ? /[?&]audio=0(&|$)/ : /[?&]audio=1(&|$)/);
    assert.deepEqual(t.vttUrls, [], 'the soundtrack hint must never authorize subtitles');
    identify(matchedShow);
    await t.flush();
    assert.deepEqual(t.shown(), []);
    assert.deepEqual(t.vttUrls, []);
    assert.equal(t.requests.length, 1, 'confirmation must not restart the stream');
    assert.equal(t.storage.has(guessedKey), false);
  });
}

test('a manual soundtrack change during Continue saves the file without writing to the opening name', async () => {
  const t = setup({ ...withDownload(), known: show, display: new Promise(() => {}),
    kept: { [realKey]: off }, plan: { audio: [{ language: 'eng', default: true }, { language: 'spa' }] } });
  await t.playFrom(10.1);
  t.elements.find(e => e.attrs['aria-label'] === 'Audio track').children.find(e => e._value === 1).emit('click');
  await t.flush();
  assert.equal(t.puts.filter(([, body]) => body.audio?.language === 'spa').length, 1);
  assert.equal(t.storage.has('clearstream.player.audio:viewer:show'), false);
  assert.deepEqual(t.vttUrls, []);
});
