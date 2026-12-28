// Bug #3 (docs/SUBTITLE-LIVE-FIT.md): a found track the NAS is still fitting answers "X-Subtitle-Timing: fitting V";
// the player asks again every 30 s, and a new V replaces the lines held. A nudge made before the fit landed follows the
// fit's move at the playhead; one made after is the viewer's. Off, another track and closing the player end the asks,
// so no late answer lands in the wrong track. Harness: tests/subtitles_stored_probe.cjs.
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
  t.ctx = ctx;
  return t;
}

const found = { id: 'fen', language: 'en', forced: false, default: false, label: 'English' };
const french = { id: 'e1', language: 'fr', forced: false, default: false, label: 'French' };
const PLAN = { subtitle_streams: [] };
const clock = s => `00:00:${String(Math.floor(s)).padStart(2, '0')}.${String(Math.round((s % 1) * 1000)).padStart(3, '0')}`;
// Lines "Line 1".."Line 5" at 10 s, 20 s, … (5 s each), moved by `by` seconds: a fit moves every line alike here.
const vtt = (by = 0) => 'WEBVTT\n\n' + [1, 2, 3, 4, 5].map(n => `${clock(n * 10 + by)} --> ${clock(n * 10 + 5 + by)}\nLine ${n}\n`).join('\n');
const answer = (body, timing) => ({ body, headers: { 'X-Subtitle-Timing': timing } });
const fitted = t => t.timers.filter(x => x.name === 'subtitlesFitted');
const item = (t, word) => t.menu().find(el => el.kids.join('') === word);
const fire = async (timer, t) => { await timer.fn(); await t.flush(8); };
const fen = t => t.vttUrls.filter(url => url.includes('/fen.vtt'));
const shifts = t => t.puts.filter(([, body]) => body?.subtitle?.id === 'fen').map(([, body]) => body.subtitle.shift);

test('a fitting track is asked again after 30 s, and a new version replaces the lines held (no nudge: none saved)', async () => {
  const t = setup({ subtitles: [found], plan: PLAN, vtts: [answer(vtt(), 'fitting v1'), answer(vtt(2), 'settled v2')] });
  await t.playFrom(21);
  t.press('fen');
  await t.flush(8);
  assert.deepEqual(t.shown(), ['Line 2'], 'the found lines as they came');
  assert.equal(fitted(t).length, 1);
  assert.equal(fitted(t)[0].ms, 30000);
  const putsBefore = shifts(t).length;
  await fire(fitted(t)[0], t);
  assert.equal(fen(t).length, 2, 'asked again');
  assert.deepEqual(t.shown(), [], 'the fit moved Line 2 to 22 s: the old 20 s line is gone, not mixed in');
  t.media().currentTime = 23;
  t.media().emit('timeupdate');
  await t.flush(4);
  assert.deepEqual(t.shown(), ['Line 2'], 'shown at its fitted time');
  assert.equal(shifts(t).length, putsBefore, 'no nudge to move, nothing saved');
  assert.equal(fitted(t).length, 1, 'settled: no more asks');
});

test('a nudge made before the fit landed follows the fit at the playhead, and is saved', async () => {
  const t = setup({ subtitles: [found], plan: PLAN, vtts: [answer(vtt(), 'fitting v1'), answer(vtt(2), 'settled v2')] });
  await t.playFrom(19.2);
  t.press('fen');
  await t.flush(8);
  item(t, 'Earlier').onclick();
  item(t, 'Earlier').onclick(); // 1 s earlier: Line 2 (20 s) shows from 19 s
  assert.deepEqual(t.shown(), ['Line 2']);
  assert.deepEqual(shifts(t).at(-1), 1);
  await fire(fitted(t)[0], t);
  assert.deepEqual(shifts(t).at(-1), 3, 'the fit moved the lines 2 s later; the nudge takes that move');
  assert.deepEqual(t.shown(), ['Line 2'], 'the line the viewer lined up stays on screen');
});

test('a nudge made after the fit landed is the viewer\'s and stays', async () => {
  const t = setup({ subtitles: [found], plan: PLAN,
    vtts: [answer(vtt(), 'fitting v1'), answer(vtt(2), 'fitting v2'), answer(vtt(2), 'settled v2')] });
  await t.playFrom(21);
  t.press('fen');
  await t.flush(8);
  await fire(fitted(t)[0], t); // the fit lands (v2), still marked fitting
  item(t, 'Earlier').onclick();
  assert.deepEqual(shifts(t).at(-1), 0.5);
  await fire(fitted(t).at(-1), t); // the same version again: nothing replaced, the nudge untouched
  assert.equal(fen(t).length, 3);
  assert.deepEqual(shifts(t).at(-1), 0.5);
  assert.equal(fitted(t).length, 2, 'settled: no more asks');
});

test('two lines or fewer to match: a nudge made before the fit is left as it is', async () => {
  const sparse = by => `WEBVTT\n\n${clock(20 + by)} --> ${clock(25 + by)}\nOnly line\n`;
  const t = setup({ subtitles: [found], plan: PLAN, vtts: [answer(sparse(0), 'fitting v1'), answer(sparse(2), 'settled v2')] });
  await t.playFrom(19.6);
  t.press('fen');
  await t.flush(8);
  item(t, 'Earlier').onclick();
  await fire(fitted(t)[0], t);
  assert.deepEqual(shifts(t).at(-1), 0.5, 'one match is no measure: a wrong nudge is worse than none');
});

for (const [name, leave] of [
  ['Off', async t => { item(t, 'Off').emit('click'); await t.flush(4); }],
  ['another track', async t => { t.press('e1'); await t.flush(8); }],
  ['closing the player (Next opens a new one)', async t => { t.ctx.state.player.destroy(true); await t.flush(4); }],
]) {
  test(`${name} mid-fit: the pending ask never fetches or swaps lines in`, async () => {
    const t = setup({ subtitles: [found, french], plan: PLAN,
      vtts: [answer(vtt(), 'fitting v1'), 'WEBVTT\n\n00:00:20.000 --> 00:00:25.000\nLigne\n', answer(vtt(2), 'settled v2')] });
    await t.playFrom(21);
    t.press('fen');
    await t.flush(8);
    const stale = fitted(t)[0];
    await leave(t);
    const before = t.shown();
    await fire(stale, t);
    assert.equal(fen(t).length, 1, 'not asked again');
    assert.deepEqual(t.shown(), before, 'nothing swapped in');
    assert.equal(fitted(t).length, 1, 'no new asks');
  });
}

test('settled on the first answer: never asked again for the fit', async () => {
  const t = setup({ subtitles: [found], plan: PLAN, vtts: [answer(vtt(), 'settled v1')] });
  await t.playFrom(21);
  t.press('fen');
  await t.flush(8);
  assert.equal(fitted(t).length, 0);
  assert.deepEqual(t.shown(), ['Line 2']);
});

test('an answer without the header (an older server) behaves as before', async () => {
  const t = setup({ subtitles: [found], plan: PLAN, vtts: [vtt()] });
  await t.playFrom(21);
  t.press('fen');
  await t.flush(8);
  assert.equal(fitted(t).length, 0);
  assert.deepEqual(t.shown(), ['Line 2']);
});
