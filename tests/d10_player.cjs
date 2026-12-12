'use strict';
// Day 10, player team (docs/IOS-PLAYBACK.md "Day 10: player"). The real openPlayer in the shared harness
// (tests/player_harness.js), and the real greedy feed (app.js's greedy block, as d9_review_web.cjs loads it).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d10_player.cjs
// P1  Replay is the film from its 0:00 (the owner): a film resumed at 10:00 and played to the end replays from 0:00,
//     with its session still there or gone, and saves its place from there; the file itself, a whole-film timeline,
//     a move after the end and Up next's own end are as before
// P2  device QA D9-8: the Subtitles button has a name a phone-width screen keeps; a tap where a hidden control sits
//     wakes the controls and leaves no control focused
// P3  a file the NAS can't convert: its other soundtracks are greyed out with the reason, and picking one asks nothing
// P4  the greedy feed: a seek ends the wait after a failure at once (a 429's wait and the next fragment's are kept)
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const harness = require('./player_harness.js');

const SOURCE = fs.readFileSync(path.join(__dirname, '..', 'app', 'static', 'app.js'), 'utf8');
const headersOf = (map) => ({ get: (k) => map[k.toLowerCase()] ?? null });
const answering = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`,
  start: +/start=([\d.]+)/.exec(r.path)[1], timeline: 'event' });
const GONE = { ok: false, status: 404 };

// ---------- P1: Replay from the film's 0:00

// A converted 700 s film resumed at 10:00 and played to its end; the paused probe's playlist answer is `probe`
// (GONE: the NAS ended the session at the end). `puts`: the progress saves (PUT /api/playback/1), in order.
async function finished({ probe = { ok: true, status: 200 }, position = 600, duration = 700, info = {}, session = answering, end } = {}) {
  let answer = { ok: true, status: 200 };
  const t = harness.player({ position, session, info: { mode: 'transcode', duration, ...info },
    intervals: (fn) => fn.toString().includes('probeSession'), playlist: (url) => (url.includes('/s0/') ? answer : { ok: true, status: 200 }) });
  t.puts = [];
  const base = t.ctx.api;
  t.ctx.api = (url, opts = {}) => {
    if (opts.method === 'PUT' && url === '/api/playback/1') t.puts.push(opts.json.position);
    return base(url, opts);
  };
  await t.open(); await t.answer(); await t.plays(0);
  await t.toEnd(end);
  answer = probe;
  await t.advance(31_000);
  return t;
}

test('P1. a film resumed at 10:00, played to the end, session still there: Play replays from the film\'s 0:00', async () => {
  const t = await finished();
  assert.equal(t.requests.length, 1, 'nothing at the end');
  await t.replay();
  assert.equal(t.requests.length, 2, 'a session for the replay (before: the element\'s own 0:00, which is 10:00 of the film)');
  assert.equal(t.start(t.requests[1]), 0, 'from the film\'s 0:00');
  await t.answer(); await t.plays(0);
  assert.equal(t.note(), '');
});

test('P1. the session gone at the end: Play still starts one at once, from 0:00 (also while it still reads "ended")', async () => {
  for (const reset of [true, false]) {
    const t = await finished({ probe: GONE });
    assert.equal(t.requests.length, 1, 'nothing at the end (U8-4)');
    await t.replay({ reset });
    assert.equal(t.requests.length, 2, `one session for the replay at once (reset ${reset})`);
    assert.equal(t.start(t.requests[1]), 0, `before: 600, this load's first point (reset ${reset})`);
    assert.doesNotMatch(t.note(), /Reconnecting|connection/i);
  }
});

test('P1. the replay saves its place from 0:00: nothing writes 10:00 back as the place to resume', async () => {
  const t = await finished();
  const before = t.puts.length;
  await t.replay();
  assert.ok(t.puts.slice(before).every((at) => at < 600), `saves after Play (before: 600 first): ${t.puts.slice(before)}`);
  await t.answer(); await t.plays(30);
  t.video().emit('pause');
  await t.flush();
  assert.equal(t.puts.at(-1), 30, 'the next save is where the replay is');
});

test('P1. guards: the file itself and a whole-film timeline replay as they are; a move after the end plays from there', async () => {
  const direct = harness.player({ position: 600, info: { mode: 'direct', duration: 700 } });
  await direct.open(); await direct.plays(600);
  direct.video().duration = 700;
  await direct.toEnd(700);
  await direct.replay();
  assert.equal(direct.requests.length, 0, 'the file itself: the element\'s 0:00 is the film\'s');
  const vod = await finished({ session: (r, i) => ({ ...answering(r, i), start: 0, timeline: 'vod' }), end: 700 });
  await vod.replay();
  assert.equal(vod.requests.length, 1, 'a whole-film timeline: its 0:00 is the film\'s, nothing to load');
  const moved = await finished({ probe: GONE });
  const v = moved.video();
  v.ended = false; v.currentTime = 12; v.paused = false;
  v.emit('play');
  await moved.flush();
  assert.equal(moved.start(moved.requests[1]), 612, 'moved back after the end, then played: from there');
  const early = await finished();
  early.video().emit('seeking');
  await early.flush();
  const before = early.requests.length;
  const e = early.video();
  e.ended = false; e.currentTime = 40; e.paused = false;
  e.emit('play');
  await early.flush();
  assert.equal(early.requests.length, before, 'a play away from the element\'s 0:00 is no Replay');
});

test('P1. guard: an end that isn\'t the film\'s (the stream stopped early) is no Replay', async () => {
  const t = harness.player({ position: 600, session: answering, info: { mode: 'transcode', duration: 700 } });
  await t.open(); await t.answer(); await t.plays(0);
  await t.toEnd(40); // 10:40 of 11:40
  assert.equal(t.start(t.requests.at(-1)), 640, 'endedEarly tries again from where it stopped, as before');
  await t.answer();
  const asked = t.requests.length;
  await t.replay();
  assert.equal(t.requests.length, asked, 'no load at 0:00');
});

// The end of an episode with a next one: Up next plays it (d7_followup.cjs X1's library show), resumed at 10:00.
test('P1. guard: Up next at the end still plays the next episode, and nothing replays', async () => {
  const files = [11, 12].map((id, i) => ({ media: { id, title: `Sandbox.Show.S01E0${i + 1}.mkv`, kind: 'video', mtime: 1 }, season: 1, episodes: [i + 1] }));
  const t = harness.player({ position: 600, session: answering, item: { id: 11, title: 'Sandbox.Show.S01E01.mkv', kind: 'video', mtime: 1 },
    context: {
      epShort: (s, e) => `S${s} E${e}`,
      titleUrl: (x) => `/api/entertainment/title/${x.kind}/${x.id}`,
      cachedApi: async (url) => (url.startsWith('/api/library?') ? { items: [{ key: 'series:11', kind: 'series', name: 'Sandbox Show', title: null, files }] } : null),
    } });
  vm.runInContext(harness.between('const UP_NEXT_SECONDS', 'function nextEpisodeAfter('), t.ctx);
  const api = t.ctx.api;
  t.ctx.api = (url, opts) => (url.endsWith('/display')
    ? Promise.resolve({ title: 'Sandbox Show', subtitle: 'S1 · E1', kind: 'series', title_id: null, season: 1, episode: 1 }) : api(url, opts));
  await t.open(); await t.answer(); await t.plays(30);
  const opened = [];
  t.ctx.openPlayer = (media) => { opened.push(media.id); };
  t.ctx.state.unattended = 0;
  await t.toEnd(t.info.duration - 600);
  assert.deepEqual(opened, [12], 'Up next played the next episode');
  assert.equal(t.requests.length, 1, 'no replay asked');
});

// ---------- P2: D9-8, the Subtitles button's name and taps on hidden controls

const SUBS = [{ id: 's1', language: 'eng', label: 'English', codec: 'subrip' }];
test('P2. the Subtitles button names itself and what is on (its word is hidden at phone width)', async () => {
  const t = harness.player({ info: { mode: 'direct' } });
  const base = t.ctx.api;
  t.ctx.api = (url, opts) => (url === '/api/media/1/subtitles' ? Promise.resolve(SUBS) : base(url, opts));
  await t.open(); await t.plays(0);
  const subs = t.elements.find((e) => e.tag === 'button' && e.kids?.some((k) => harness.text(k) === 'Subtitles'));
  assert.ok(subs && !subs.hidden, 'the Subtitles button is shown');
  assert.equal(subs.getAttribute('aria-label'), 'Subtitles: Off', 'before: no name of its own (a phone hid its word)');
  assert.equal(t.menu('Subtitles').items.find((i) => i.checked)?.label, 'Off');
  await t.choose('Subtitles', 'English');
  assert.equal(subs.getAttribute('aria-label'), 'Subtitles: English');
  await t.choose('Subtitles', 'Off');
  assert.equal(subs.getAttribute('aria-label'), 'Subtitles: Off');
});

// A tap as Chrome on a phone sends it: the pointerdown on the picture (the hidden controls take no pointer), then, with
// the controls shown by it, its mouse press and click on the button now under the finger.
// `shown`: the classes say the controls show (is-active, or is-loading from a `waiting`); `under`: what the pointerdown
// met (the button when the controls were drawn, else the picture); `lateMs`: the page busy that long before the click.
async function tapOn(t, button, { shown = false, under = shown ? 'button' : 'picture', lateMs = 0 } = {}) {
  const stage = t.elements.find((e) => String(e.attrs?.class ?? '').startsWith('player-stage') && e.listeners.has('pointerdown'));
  const controls = t.elements.find((e) => e.attrs?.class === 'player-controls');
  stage.matches = () => shown;
  controls.contains = (n) => n === button;
  const inBar = { closest: (s) => (s.includes('player-controls') ? controls : null) };
  const target = Object.assign(Object.create(button), inBar);
  stage.emit('pointerdown', { pointerType: 'touch', target: under === 'button' ? target : stage });
  if (lateMs) await t.advance(lateMs);
  const down = { target, prevented: false, preventDefault() { this.prevented = true; } };
  for (const fn of stage.listeners.get('mousedown') || []) fn(down);
  if (!down.prevented) button.focus(); // the browser's focus on a press it wasn't stopped from
  const click = { target, detail: 1, prevented: false, stopped: false,
    preventDefault() { this.prevented = true; }, stopPropagation() { this.stopped = true; } };
  for (const fn of stage.listeners.get('click') || []) { if (click.stopped) break; fn(click); }
  return { down, click, stage };
}

test('P2. a tap where a hidden control sits (Quality) only wakes the controls: no press, no focus left on it', async () => {
  const t = harness.player({ info: { mode: 'transcode' }, session: answering });
  await t.open(); await t.answer(); await t.plays(0);
  const quality = t.elements.find((e) => e.tag === 'button' && /^Quality/.test(e.attrs?.['aria-label'] ?? ''));
  const { down, click, stage } = await tapOn(t, quality);
  assert.ok(click.prevented && click.stopped, 'its click is dropped, as since round 2');
  assert.ok(down.prevented, 'before: the mouse press focused the invisible button');
  assert.notEqual(t.document.activeElement, quality, 'no hidden control keeps focus');
  assert.equal(t.document.activeElement, stage);
  assert.equal(t.menu('Quality').open, false);
});

test('P2. the click of a tap that met the picture drops, also a second late (busy page) or with is-loading just set', async () => {
  for (const how of [{ lateMs: 1500 }, { shown: true, under: 'picture' }]) {
    const t = harness.player({ info: { mode: 'transcode' }, session: answering });
    await t.open(); await t.answer(); await t.plays(0);
    const quality = t.elements.find((e) => e.tag === 'button' && /^Quality/.test(e.attrs?.['aria-label'] ?? ''));
    const { down, click } = await tapOn(t, quality, how);
    assert.ok(click.prevented && click.stopped, `${JSON.stringify(how)}: before, the hidden button took it (the real Chrome run opened Speed's menu)`);
    assert.ok(down.prevented);
    assert.notEqual(t.document.activeElement, quality);
  }
});

test('P2. guard: a tap on controls already shown presses the button as before', async () => {
  const t = harness.player({ info: { mode: 'transcode' }, session: answering });
  await t.open(); await t.answer(); await t.plays(0);
  const quality = t.elements.find((e) => e.tag === 'button' && /^Quality/.test(e.attrs?.['aria-label'] ?? ''));
  const { down, click } = await tapOn(t, quality, { shown: true });
  assert.ok(!down.prevented && !click.prevented && !click.stopped, 'the press and the click reach the button');
});

// ---------- P3: soundtracks on a file the NAS can't convert

const TRACKS = [
  { codec: 'aac', channels: 2, language: 'eng', title: 'English', default: true },
  { codec: 'aac', channels: 2, language: 'spa', title: 'Español', default: false },
];
const WHY = 'Your library can’t convert this file, so only its own soundtrack can play.';
test('P3. convertible false: the other soundtrack is greyed out with the reason, and picking it asks nothing', async () => {
  const t = harness.player({ info: { mode: 'direct', convertible: false, audio: TRACKS } });
  await t.open(); await t.plays(0);
  const menu = t.menu('Audio track');
  const [back, english, spanish, note] = menu.element.children;
  assert.equal(back.textContent, '← Options');
  assert.equal(english.textContent, 'English · Stereo');
  assert.equal(english.getAttribute('aria-checked'), 'true');
  assert.ok(!english.disabled);
  assert.equal(spanish.textContent, 'Spanish · Stereo');
  assert.equal(spanish.disabled, true, 'before: offered, and the NAS refused the remux it asked for');
  assert.equal(spanish.getAttribute('aria-disabled'), 'true');
  assert.equal(spanish.title, WHY);
  assert.equal(note?.textContent, WHY, 'a phone shows no tooltip: the reason is in the menu');
  assert.equal(note.getAttribute('aria-checked'), null, 'the line is no choice');
  spanish.emit('click', { detail: 1 }); // a disabled button gets no click in a browser; the pick refuses it anyway
  await t.flush();
  assert.equal(t.requests.length, 0, 'no session asked for a track the NAS can\'t make');
  assert.equal(t.video().src, '/api/media/1/stream');
});

test('P3. guard: a file the NAS can convert offers every track, and a pick plays it', async () => {
  const t = harness.player({ info: { mode: 'direct', audio: TRACKS } });
  await t.open(); await t.plays(0);
  assert.ok(t.menu('Audio track').element.children.every((c) => !c.disabled && c.tag === 'button'));
  assert.equal(t.menu('Audio track').element.children.filter(c => c.attrs.role === 'menuitemradio').length, 2);
  await t.choose('Audio track', 'Spanish · Stereo');
  assert.equal(t.requests.length, 1);
  assert.match(t.requests[0].path, /[?&]audio=1(&|$)/);
});

// ---------- P4: the greedy feed's wait after a failure, and a seek

const greedyBlock = SOURCE.slice(SOURCE.indexOf('const greedyKeys'), SOURCE.indexOf('// The player is a full-viewport dialog'));
function greedy() {
  const storage = new Map();
  const ctx = vm.createContext({
    localStorage: { getItem: (k) => storage.get(k) ?? null, setItem: (k, v) => storage.set(k, String(v)), removeItem: (k) => storage.delete(k) },
    URL, Response, AbortController, Promise, Math, JSON, Date, Set, Map, Error, Number,
    location: { href: 'https://nas.test/' }, navigator: { userAgent: 'test', storage: {} }, document: { addEventListener() {} },
    performance: { now: () => Date.now() }, setTimeout,
  });
  vm.runInContext(`${greedyBlock}; this.api = { greedyFeed, FeedError };`, ctx);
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
const ok = () => ({ ok: true, status: 200, headers: headersOf({}), arrayBuffer: async () => new ArrayBuffer(8) });
const settle = async (n = 20) => { for (let i = 0; i < n; i++) await new Promise(setImmediate); };

// A feed whose first fragment fails with `fail` (a status and headers, or 'network': the fetch throws); every later
// ask succeeds. Waits never end by themselves (`waits` keeps them): only an abort can cut one short.
function failingFeed(fail) {
  const api = greedy();
  const { url, text } = playlist(200);
  const asked = [], waits = [];
  let first = true;
  const feed = api.greedyFeed({ playlist: url, text, name: 'n', store: null,
    fetcher: async (u) => {
      asked.push(u.split('?')[0].split('/').pop());
      if (!first) return ok();
      first = false;
      if (fail === 'network') throw new TypeError('Failed to fetch');
      return { ok: false, status: fail.status, headers: headersOf(fail.headers ?? {}), arrayBuffer: async () => new ArrayBuffer(0) };
    },
    wait: (ms) => new Promise((resolve) => waits.push({ ms, resolve })) });
  return { feed, asked, waits };
}

test('P4. a 500 then a seek: the seek\'s fragment is asked for at once, not after the 1 s wait (nor 8 s later in a row)', async () => {
  const { feed, asked, waits } = failingFeed({ status: 500 });
  feed.start();
  await settle();
  assert.deepEqual(asked, ['init00000.mp4']);
  assert.equal(waits.at(-1)?.ms, 1000, 'the wait after a failure (day 9 review, 2a)');
  const seek = feed.get(100, 'init');
  await settle();
  assert.equal(asked[1], 'init00100.mp4', `before: nothing until the wait ended (asked: ${asked})`);
  assert.ok((await seek).byteLength > 0);
  feed.destroy();
});

test('P4. a dropped link or a 503 while preparing: a seek cuts that retry\'s wait short too', async () => {
  for (const fail of ['network', { status: 503, headers: { 'retry-after': '8' } }]) {
    const { feed, asked, waits } = failingFeed(fail);
    feed.start();
    await settle();
    assert.equal(waits.length, 1, JSON.stringify(fail));
    feed.get(100, 'init');
    await settle();
    assert.equal(asked[1], 'init00100.mp4', `${JSON.stringify(fail)}: at once (before: after the ${waits[0].ms} ms wait)`);
    feed.destroy();
  }
});

test('P4. guards: the next fragment (no seek) and a 429\'s Retry-After keep their wait', async () => {
  const near = failingFeed({ status: 500 });
  near.feed.start();
  await settle();
  near.feed.get(1, 'init'); // hls.js's next fragment: within 3 of the one that failed
  await settle();
  assert.deepEqual(near.asked, ['init00000.mp4'], 'the wait holds (the backoff exists for this)');
  near.waits.at(-1).resolve();
  await settle();
  assert.equal(near.asked[1], 'init00001.mp4', 'after the wait');
  near.feed.destroy();
  const limited = failingFeed({ status: 429, headers: { 'retry-after': '3' } });
  limited.feed.start();
  await settle();
  assert.equal(limited.waits.at(-1).ms, 3000);
  limited.feed.get(100, 'init');
  await settle();
  assert.deepEqual(limited.asked, ['init00000.mp4'], 'the NAS asked this account to wait 3 s: a seek waits too');
  limited.waits.at(-1).resolve();
  await settle();
  assert.equal(limited.asked[1], 'init00100.mp4', 'then the seek\'s fragment first');
  limited.feed.destroy();
});
