'use strict';
// Day 15, player (docs/IOS-PLAYBACK.md "Day 15: player"). The real openPlayer in the shared harness, with its fakeNas.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d15_player.cjs
// R1  the refill wait (refillThenPlay: a seek, a restart) counts media fragments only, never hls.js's init section
// N2  /display's next_status: an episode after this one still downloading, or not on the NAS, is said in words on the
//     Up next card and the end card (with the download's progress, asked again as the card nears); "ready" (or none)
//     keeps today's Next (review fixes: a download playable now keeps Play now; a missing one is a tap's Get & play)
// L3  "S1 E3" on the web: the player's heading (the server's "S1 · E3 · …" converted), New episodes and Continue
//     watching cards
// G4  the greedy feed (the iPhone app): a fetch with no answer for 4 s while the picture waits says "Your NAS is taking
//     a while to answer…" (feed.asking(), its fetch age); a dropped link says "Nothing is arriving from your NAS.
//     Waiting for the connection…"
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const harness = require('./player_harness.js');

const source = fs.readFileSync(path.join(__dirname, '..', 'app', 'static', 'app.js'), 'utf8');
const SLOW_ANSWER = 'Your library is slow to answer. Still loading…';
const QUIET = 'Nothing is arriving. Waiting for the connection…';
const byClass = (t, name) => t.elements.find((e) => String(e.attrs?.class ?? '').split(/\s+/).includes(name));

// ---------- R1: the refill wait counts media fragments only

// hls.js's FRAG_LOADED for a load's init section (hls.js 1.6 reports it as a fragment whose `sn` is "initSegment").
const initLoaded = async (t) => {
  t.client().fire(t.Hls.Events.FRAG_LOADED, { frag: { sn: 'initSegment', start: 0, duration: 0, stats: { loaded: 900, loading: { start: 0, end: 50 } } } });
  await t.flush();
};

// A converted film playing at 10:10 on event HLS, through the fake NAS; the viewer seeks to 25:00 while it plays.
async function seeked(to = 1500) {
  const t = harness.player({ position: 600, info: { mode: 'transcode' }, nas: harness.fakeNas({ others: [] }) });
  await t.open(); await t.answer(); await t.plays(10);
  const v = t.video();
  const bar = t.elements.find((e) => e.tag === 'input' && e.attrs?.type === 'range');
  bar.value = to; bar.emit('input'); bar.emit('change'); await t.flush();
  for (let i = 0; i < 20 && t.clients.length < 2; i++) await t.advance(300);
  assert.equal(t.clients.length, 2, 'the seek\'s new stream');
  Object.assign(v, { readyState: 4, seeking: false, currentTime: 0, buffered: { length: 0 } });
  return { t, v };
}

test('R1. a seek\'s wait: the init section and one 2 s fragment are not "two fragments"; it plays at the second media fragment', async () => {
  const { t, v } = await seeked();
  assert.equal(v.paused, true, 'the wait');
  await initLoaded(t);
  await t.fragLoaded(0, 2);
  await t.advance(1000);
  assert.equal(v.paused, true, 'before: the init section counted, so it played on one 2 s fragment and stopped at 2 s');
  await t.fragLoaded(2, 2);
  assert.equal(v.paused, false, 'at the second media fragment, at once');
});

test('R1. a restart\'s wait (a lost session) counts the same way; its 10 s cap still plays what it has', async () => {
  const { t, v } = await harness.restarted();
  await initLoaded(t);
  await t.fragLoaded(0, 2);
  await t.advance(500);
  assert.equal(v.paused, true, 'before: played here');
  await t.fragLoaded(2, 2);
  await t.advance(250);
  assert.equal(v.paused, false);
  const { t: s, v: sv } = await harness.restarted();
  await initLoaded(s); await s.fragLoaded(0, 2);
  await s.advance(10_500);
  assert.equal(sv.paused, false, 'REFILL_MAX_MS: a slow encoder plays what it has, as before');
});

test('R1. guard: the start-stall clock (fedAt) and the watchdog\'s "delivered" count media fragments too', async () => {
  const { t } = await seeked();
  await initLoaded(t);
  // The player's own bookkeeping is internal; what shows is that one init section alone is not a delivery: the
  // wait goes on, with its words.
  await t.advance(2000);
  assert.equal(t.video().paused, true);
  assert.equal(t.note(), 'Loading…');
});

// ---------- N2: next_status on the Up next card and the end card

// Episode S1 E3 of Mr Halfway (30 min), playing from 0:00. `status(n)`: /display's next_status at its n-th ask.
// `library`: a show the catalog doesn't know (Next comes from its files: E3 and E5 on the NAS, E4 downloading).
async function episode({ status = () => undefined, library = false, saved = null, vttStatus } = {}) {
  const played = [], opened = [];
  const t = harness.player({ saved, position: 0, info: { mode: 'remux', duration: 1800 }, nas: harness.fakeNas({ others: [] }), context: {
    nextEpisodeAfter: () => ({ season: 1, episode: 4, title: 'Four', released: '2018-04-01' }), epShort: (s, e) => `S${s} E${e}`,
    sheetFor: () => ({ avail: {} }), refreshAvailability: async () => {}, localFor: () => ({ media: { id: 4 } }), downloadFor: () => null,
    pressPlay: async (...a) => { played.push(a); },
    cachedApi: async () => ({ items: [{ name: 'Mr Halfway', title: null, files: [
      { media: { id: 1, rel_path: 'Mr Halfway/S01E03.mkv' }, season: 1, episodes: [3] },
      { media: { id: 5, rel_path: 'Mr Halfway/S01E05.mkv' }, season: 1, episodes: [5] }] }] }) } });
  vm.runInContext(harness.between('const UP_NEXT_SECONDS', 'function nextEpisodeAfter('), t.ctx); // the card's timing
  t.displayAsks = 0;
  const api = t.ctx.api, fetch = t.ctx.fetch;
  t.vttRequests = 0;
  t.ctx.fetch = async (url, opts) => {
    if (!vttStatus || !String(url).includes('/e0.vtt')) return fetch(url, opts);
    t.vttRequests++;
    return { ok: vttStatus === 200, status: vttStatus, headers: { get: () => null },
      json: async () => ({ detail: 'Track unavailable' }), text: async () => 'WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nLine\n' };
  };
  t.ctx.api = (url, opts) => {
    if (vttStatus && url.endsWith('/subtitles')) return Promise.resolve([{ id: 'e0', label: 'English', language: 'en' }]);
    // Credits found 20 s from the end (12-23: without them the card never covers the story, tests/d15_review_next.cjs).
    if (url.endsWith('/credits')) return Promise.resolve({ start: 1780 });
    if (!url.endsWith('/display')) return api(url, opts);
    t.displayAsks += 1;
    return Promise.resolve({ title: 'Mr Halfway', subtitle: 'S1 · E3 · Three', kind: 'series', title_id: library ? null : 'tt7', season: 1,
      episode: 3, next_status: status(t.displayAsks) });
  };
  const realOpen = t.ctx.openPlayer;
  // Day 15 review: the next episode's open is recorded, not run (the fake NAS has no other file to answer for).
  t.ctx.openPlayer = (...a) => (a[0]?.id === 1 && !opened.length ? realOpen(...a) : void opened.push(a));
  t.played = played; t.opened = opened;
  const series = library ? null : { title: { title: 'Mr Halfway', episodes: [] }, season: 1, episode: 3 };
  t.ctx.openPlayer({ id: 1, title: 'Mr Halfway S01E03', kind: 'video', mtime: 1 }, null, series, {});
  await t.flush(); await t.answer(); await t.plays(0);
  t.card = () => ({ shown: !byClass(t, 'player-upnext').hidden, title: byClass(t, 'upnext-title').textContent,
    go: !byClass(t, 'upnext-go').hidden });
  // The film reaches its last 10 s (the card, over the credits found 20 s from the end).
  t.credits = async (at = 1790) => { const v = t.video(); v.currentTime = at; v.emit('timeupdate'); await t.flush(); };
  t.endNext = () => { const n = byClass(t, 'player-end-next'); return !n || n.hidden ? null : n.textContent; }; // none before day 15
  return t;
}
const downloading = (progress = 0.4) => ({ season: 1, episode: 4, title: 'Four', state: 'downloading', media_id: 4, progress, released: '2018-04-01' });
const missing = { season: 1, episode: 4, title: 'Four', state: 'missing', media_id: null, progress: null, released: '2018-04-01' };
const ready = { season: 1, episode: 4, title: 'Four', state: 'ready', media_id: 4, progress: 1, released: '2018-04-01' };

// Day 15 review fixes (next episode, item 1): a download this account may play now (media_id) keeps Play now, the
// countdown and the end's move on, with its progress beside its name (tests/d15_review_next.cjs has the rest).
test('N2. S1 E4 still downloading (playable now): the Up next card says so with its progress, and Play now stays', async () => {
  const t = await episode({ status: () => downloading(0.4) });
  await t.credits();
  assert.deepEqual(t.card(), { shown: true, title: 'S1 E4 · Four · still downloading… 40% so far', go: true },
    'day 15: words only, no Play now');
  assert.ok(t.buttons().includes('Next episode: S1 E4 · Four'), `the Next episode button (${t.buttons().join(' · ')})`);
  await t.toEnd();
  assert.equal(t.played.length, 1, 'the end moves on to S1 E4 (pressPlay streams the download), as before day 15');
});

test('N2. S1 E4 not on the NAS: "S1 E4 isn’t in your library yet", on the card and at the end; only a tap fetches it', async () => {
  const t = await episode({ status: () => missing });
  await t.credits();
  assert.deepEqual(t.card(), { shown: true, title: 'S1 E4 isn’t in your library yet', go: true }, 'day 15: no tap at all');
  await t.toEnd();
  assert.equal(t.played.length, 0, 'nothing is fetched by itself');
  assert.equal(t.endNext(), 'S1 E4 isn’t in your library yet');
  // Keep watching still hides the card (the viewer's tap), and the words stay true at the end.
  const stay = byClass(t, 'upnext-stay');
  assert.equal(t.text(stay), 'Keep watching');
});

test('N2. ready, or no next_status (an older server): today\'s Next, Play now and the end\'s move on', async () => {
  for (const status of [() => ready, () => undefined, () => null]) {
    const t = await episode({ status });
    await t.credits();
    assert.deepEqual(t.card(), { shown: true, title: 'S1 E4 · Four', go: true });
    assert.equal(t.endNext(), null);
    await t.toEnd();
    assert.equal(t.played.length, 1, 'the end moves on to S1 E4 as before');
  }
});

test('N2. the progress is asked again as the card nears (at most every 30 s), and a download that finished offers Next', async () => {
  // Day 15 review: another account's download (no media_id: words alone), so nothing moves on before it finishes.
  const hidden = (progress) => ({ ...downloading(progress), media_id: null });
  const t = await episode({ status: (n) => (n === 1 ? hidden(0.4) : n === 2 ? hidden(0.85) : ready) });
  await t.credits(1700);
  assert.equal(t.displayAsks, 1, 'not again within 30 s of the first ask');
  await t.advance(31_000);
  await t.credits(1755); // 25 s before the card
  assert.equal(t.displayAsks, 2);
  await t.credits(1790);
  assert.equal(t.card().title, 'S1 E4 is still downloading to your library… 85% so far', 'today\'s progress');
  await t.credits(1791);
  assert.equal(t.displayAsks, 2, 'one ask per 30 s');
  await t.advance(31_000);
  await t.toEnd();
  assert.equal(t.displayAsks, 3, 'the end asks again');
  assert.equal(t.endNext(), null, 'finished: no words');
  assert.deepEqual(t.card(), { shown: false, title: 'S1 E4 · Four', go: true });
  assert.ok(t.buttons().includes('Next episode: S1 E4 · Four') || t.elements.some((e) => e.getAttribute?.('aria-label') === 'Next episode: S1 E4 · Four' && !e.hidden),
    'Next is offered again; nothing played by itself');
  assert.equal(t.played.length, 0);
});

test('N2. a show the catalog doesn\'t know: E4 downloading is said, never E5 offered in its place', async () => {
  const before = await episode({ library: true });
  await before.credits();
  assert.equal(before.card().title, 'S1 E5', 'without next_status: the next file on the NAS, as before');
  const t = await episode({ library: true, status: () => downloading(0.1) });
  await t.credits();
  assert.deepEqual(t.card(), { shown: true, title: 'S1 E4 · Four · still downloading… 10% so far', go: true },
    'before: "S1 E5" (the next file on the NAS), skipping E4');
  await t.toEnd();
  // Day 15 review (item 1): playable now (media_id 4), so the end opens S1 E4's file, never S1 E5.
  assert.deepEqual(t.opened.map((a) => a[0].id), [4], 'before day 15: the end opened S1 E5 by itself');
});

for (const library of [false, true]) {
  test('server Off follows Next through ' + (library ? 'the local file' : 'the catalog'), async () => {
    const saved = { position: 0, duration: 1800, updated_at: 0, tracks: { subtitle: 'off' } };
    const t = await episode({ saved, library, status: () => library ? downloading() : ready });
    await t.credits();
    await t.toEnd();
    assert.equal(library ? t.opened[0][3].subsOff : t.played[0][6], true);
  });
}

// ---------- L3: "S1 E3" labels

test('L3. episodeText: a leading "S1 · E3" becomes "S1 E3"; anything else stays', () => {
  const ctx = vm.createContext({});
  vm.runInContext(harness.between('function episodeText(', '// The watch point the player saves'), ctx);
  const cases = [['S1 · E3 · Pilot', 'S1 E3 · Pilot'], ['S1 · E3', 'S1 E3'], ['S1 · E3–4', 'S1 E3–4'], ['S10 · E12 · Part 1 · Part 2', 'S10 E12 · Part 1 · Part 2'],
    ['S1 E3 · Pilot', 'S1 E3 · Pilot'], ['1922', '1922'], ['', ''], [null, ''], [undefined, ''], ['S1 · E3x', 'S1 · E3x']];
  for (const [given, shown] of cases) assert.equal(ctx.episodeText(given), shown, String(given));
});

test('L3. the player\'s heading: the server\'s "S1 · E3 · Three" shows as "S1 E3 · Three"; the caller\'s show and known heading too', async () => {
  const t = await episode({ status: () => ready });
  assert.equal(t.$('#player-sub').textContent, 'S1 E3 · Three', 'before: "S1 · E3 · Three" (the server\'s form)');
  const shown = [];
  for (const [series, known] of [[{ title: { title: 'Larkspur', episodes: [{ season: 2, episode: 5, title: 'Rory/Lena' }] }, season: 2, episode: 5 }, null],
    [null, { title: 'Larkspur', subtitle: 'S2 · E1' }]]) {
    const u = harness.player({ context: { epShort: (s, e) => `S${s} E${e}`, nextEpisodeAfter: () => null } });
    const api = u.ctx.api;
    u.ctx.api = (url, opts) => (url.endsWith('/display') ? new Promise(() => {}) : api(url, opts)); // never answers
    u.ctx.openPlayer({ id: 1, title: 'Larkspur S02E05', kind: 'video', mtime: 1 }, null, series, { known });
    await u.flush();
    shown.push(u.$('#player-sub').textContent);
  }
  assert.deepEqual(shown, ['S2 E5 · Rory/Lena', 'S2 E1'], 'before: "S2 · E5 · Rory/Lena" and "S2 · E1"');
});

// The home cards, cut from app.js and run with small fakes.
function cards() {
  const made = [];
  const node = (tag, attrs = {}, ...kids) => {
    const n = { tag, attrs, kids: kids.flat().filter((k) => k !== null && k !== undefined), style: {},
      append(...more) { n.kids.push(...more); }, addEventListener() {}, classList: { add() {} } };
    made.push(n);
    return n;
  };
  const ctx = vm.createContext({ h: node, icon: () => null, posterEl: () => node('div'), attachCardPreview() {}, openPlayer() {},
    WIDE_CARD_SIZES: '', fmtBytes: () => '1 GB', Math, String, encodeURIComponent });
  vm.runInContext(harness.between('const epShort = ', '\n'), ctx);
  vm.runInContext(harness.between('function episodeText(', '// The watch point the player saves'), ctx);
  vm.runInContext(harness.between('function newEpisodeCard(', '// ---------- cards and rows'), ctx); // round 12: followRow is settings.js's
  vm.runInContext(harness.between('function libraryCard(', '// Hiding keeps the resume point'), ctx);
  const meta = (card) => card.kids.find((k) => k.attrs?.class === 'card-body').kids.find((k) => k.attrs?.class === 'card-meta').kids.join('');
  return { ctx, meta };
}

test('L3. New episodes and Continue watching cards say "S1 E3", as the TV and Android apps do', () => {
  const { ctx, meta } = cards();
  // Day 32: the server words a New episodes card (one per show, FollowService.new_shows): "S1 E3 · title" for one episode.
  const fresh = ctx.newEpisodeCard({ title: 'Larkspur', title_id: 'tt1', season: 1, episode: 3, episode_title: 'Make the Unwilling Willing', words: 'S1 E3 · Make the Unwilling Willing', media: { id: 3, mtime: 1 } });
  assert.equal(meta(fresh), 'S1 E3 · Make the Unwilling Willing', 'before: "S1 · E3 · Make the Unwilling Willing"');
  assert.equal(fresh.attrs['aria-label'], 'Open Larkspur, S1 E3 · Make the Unwilling Willing');
  const resume = { position: 600, duration: 1800, display: { title: 'Larkspur', subtitle: 'S1 · E3 · Make the Unwilling Willing', kind: 'series' } };
  const going = ctx.libraryCard({ id: 3, kind: 'video', mtime: 1, title: 'Larkspur.S01E03.mkv' }, resume);
  assert.equal(meta(going), 'S1 E3 · Make the Unwilling Willing · 20 min left', 'before: the server\'s "S1 · E3 · …"');
  assert.equal(going.attrs['aria-label'], 'Resume Larkspur, S1 E3 · Make the Unwilling Willing');
  const day15 = ctx.libraryCard({ id: 3, kind: 'video', mtime: 1, title: 'x' }, { ...resume, display: { ...resume.display, subtitle: 'S1 E3' } });
  assert.equal(meta(day15), 'S1 E3 · 20 min left', 'the day-15 server\'s own "S1 E3" as it is');
  const film = ctx.libraryCard({ id: 9, kind: 'video', mtime: 1, title: 'Kilnfire' }, { position: 600, duration: 6000, display: { title: 'Kilnfire', subtitle: '1995', kind: 'movie' } });
  assert.equal(meta(film), '90 min left', 'a film: no episode, as before');
});

// ---------- G4: the greedy feed's words

// The real feed, cut from app.js, on a clock the test moves (greedy_cache.cjs's harness, smaller).
function realFeed() {
  let clock = 1_700_000_000_000;
  class FakeDate extends Date { constructor(...a) { super(...(a.length ? a : [clock])); } static now() { return clock; } }
  const block = source.slice(source.indexOf('const greedyKeys'), source.indexOf('// The player is a full-viewport dialog'));
  const storage = new Map();
  const ctx = vm.createContext({
    localStorage: { getItem: (k) => storage.get(k) ?? null, setItem: (k, v) => storage.set(k, String(v)), removeItem: (k) => storage.delete(k) },
    URL, Response, AbortController, Promise, Math, JSON, Date: FakeDate, Set, Map, Error, Number,
    location: { href: 'https://nas.test/' }, navigator: { userAgent: 'test-agent' }, document: { addEventListener() {} },
    performance: { now: () => clock }, setTimeout, clearTimeout,
  });
  ctx.globalThis = ctx;
  vm.runInContext(`${block}; this.api = { greedyFeed };`, ctx);
  const lines = ['#EXTM3U', '#EXT-X-PLAYLIST-TYPE:VOD'];
  for (let i = 0; i < 4; i++) {
    const id = String(i).padStart(5, '0');
    lines.push(`#EXT-X-MAP:URI="init${id}.mp4?playback_token=T"`, '#EXTINF:6.000000,', `seg${id}.m4s?playback_token=T`);
  }
  const asks = [];
  const fetcher = (url) => new Promise((resolve, reject) => asks.push({ url, resolve, reject }));
  const feed = ctx.api.greedyFeed({ playlist: '/api/media/hls/s0/index.m3u8?playback_token=T', text: [...lines, '#EXT-X-ENDLIST'].join('\n'),
    name: 'n', store: null, fetcher, wait: () => new Promise(() => {}) });
  const answer = (bytes = 10) => asks.shift().resolve({ ok: true, status: 200, headers: { get: () => null }, arrayBuffer: async () => new Uint8Array(bytes).buffer });
  const flush = async () => { for (let i = 0; i < 6; i++) await new Promise(setImmediate); };
  return { feed, asks, answer, flush, move: (ms) => { clock += ms; } };
}

test('G4. feed.asking(): the age of a fetch with no answer yet while a loader waits; 0 once it answers, and for a fetch ahead nobody waits for', async () => {
  const f = realFeed();
  assert.equal(typeof f.feed.asking, 'function', 'before: the feed had no fetch age');
  f.feed.start(); await f.flush();
  assert.equal(f.asks.length, 1, 'fragment 0\'s init section asked for');
  f.move(5000);
  assert.equal(f.feed.asking(), 0, 'nobody waits for it yet: a fetch ahead says nothing');
  const got = f.feed.get(0, 'init'); await f.flush();
  assert.equal(f.feed.asking(), 5000, 'the picture waits: the fetch has had no answer for 5 s');
  f.answer(); await f.flush();
  assert.equal((await got).byteLength, 10, 'init waiter resolves immediately on init arrival (Slice B P1-16)');
  assert.ok(f.asks[0] && /seg00000/.test(f.asks[0].url), 'then the fragment\'s media, its own fresh fetch');
  const media = f.feed.get(0, 'media'); await f.flush();
  assert.equal(f.feed.asking(), 0, 'its headers came; the media was asked for just now');
  f.move(1000);
  assert.equal(f.feed.asking(), 1000, 'the media loader waits on the in-flight segment');
  f.answer(1000); await f.flush();
  assert.equal((await media).byteLength, 1000);
  assert.equal(f.feed.asking(), 0, 'delivered: nobody waits, and the next fetch ahead says nothing');
  f.move(9000);
  assert.equal(f.feed.asking(), 0);
  f.feed.destroy();
  assert.equal(f.feed.asking(), 0);
});

// The Home Screen app's greedy path over the fake NAS (a whole-film timeline), playing at 10:00 with 10 s delivered.
// The feed is faked (d8_player's greedyPlayer): `hang` is when its fetch on its way was asked for (null: none waits).
async function greedyPlayer() {
  const made = [];
  const perf = { now: () => 0 };
  const t = harness.player({ watchdog: true, position: 600, nas: harness.fakeNas({ others: [], timeline: 'vod' }),
    context: { greedyWanted: () => true, responses: new Map(), HEALTH_URL: '/api/health', performance: perf,
      greedyFeed: (options) => {
        const feed = { name: 'n', stored: 0, position() {}, start() {}, destroy() {}, ranges: () => [], options,
          asking: () => (t.hang === null ? 0 : t.now() - t.hang) };
        made.push(feed);
        return feed;
      } } });
  t.hang = null;
  t.Hls.Events.FRAG_LOADING = 'hlsFragLoading';
  perf.now = () => 100000 + t.elapsed();
  t.perf = perf;
  let down = false;
  const route = t.ctx.fetch;
  t.ctx.fetch = async (url, opts) => { if (down && /seg\d+/.test(url)) throw new TypeError('Load failed'); return route(url, opts); };
  await t.open(); await t.answer();
  assert.equal(made.length, 1, 'the greedy feed');
  t.feed = () => made.at(-1);
  t.down = (value) => { down = value; };
  t.fetchFrag = (i) => t.feed().options.fetcher(`/api/media/hls/s0/seg${String(i).padStart(5, '0')}.m4s`, { signal: { aborted: false } });
  await t.plays(600);
  for (let at = 600; at < 610; at += 2) {
    const end = t.perf.now();
    t.client().fire('hlsFragLoaded', { frag: { start: at, duration: 2, stats: { loaded: 550000, loading: { start: end - 350, first: end - 300, end } } } });
  }
  await t.flush();
  t.waits = async (at) => {
    const v = t.video();
    Object.assign(v, { currentTime: at, readyState: 2, buffered: { length: 1, start: () => 0, end: () => at } });
    v.emit('timeupdate'); v.emit('waiting'); await t.flush();
  };
  return t;
}

test('G4. the NAS holds the fragment\'s request: "Your NAS is taking a while to answer…" at 4 s with no answer, gone when it answers', async () => {
  const t = await greedyPlayer();
  t.hang = t.now();
  await t.waits(610);
  await t.advance(3000);
  assert.equal(t.note(), '', 'under 4 s: the NAS\'s normal write wait, no words');
  await t.advance(1500);
  assert.equal(t.note(), SLOW_ANSWER, 'before: nothing at all until the 15 s rule');
  t.hang = null; // its headers came
  await t.advance(1000);
  assert.equal(t.note(), '', 'the NAS answered: the words go');
  assert.equal(t.requests.length, 1, 'no new session for a slow answer');
});

test('G4. a seek inside the feed\'s timeline that waits on a held fetch says so at 4 s too (before: "Still loading this part…" at 15 s)', async () => {
  const t = await greedyPlayer();
  const v = t.video();
  const bar = t.elements.find((e) => e.tag === 'input' && e.attrs?.type === 'range');
  bar.value = 1500; bar.emit('input'); bar.emit('change'); await t.flush();
  assert.equal(t.requests.length, 1, 'the feed\'s own timeline: no new session');
  t.hang = t.now();
  Object.assign(v, { seeking: true, readyState: 1 }); v.emit('seeking'); await t.flush();
  // hls.js asks the feed's loader for the fragment at the spot (FRAG_LOADING); the feed's fetch for it hangs.
  t.client().fire('hlsFragLoading', { frag: { start: 1500, duration: 6, sn: 250, stats: { loaded: 0, loading: { start: t.perf.now(), first: 0, end: 0 } } } });
  await t.flush();
  await t.advance(3000);
  assert.equal(t.note(), 'Loading…', 'under 4 s: the seek\'s own word (day 18, player 2: U18-4; before: nothing)');
  await t.advance(2000);
  assert.equal(t.note(), SLOW_ANSWER, 'before: nothing until "Still loading this part…" at 15 s (sandbox pl15 g1: 16.8 s)');
  await t.advance(12_000);
  assert.equal(t.note(), SLOW_ANSWER, 'kept, not replaced by the seek\'s 15 s words');
  t.hang = null;
  Object.assign(v, { seeking: false, readyState: 4, currentTime: 1500 }); v.emit('seeked'); v.emit('playing'); await t.flush();
  for (let s = 1; s <= 2; s++) { v.currentTime = 1500 + s; v.emit('timeupdate'); await t.advance(1000); }
  assert.equal(t.note(), '', 'landed and playing: the words go');
});

test('G4. a dropped link (the fetch rejects): "Nothing is arriving. Waiting for the connection…", gone at the next answer', async () => {
  const t = await greedyPlayer();
  t.down(true);
  await t.fetchFrag(102).catch(() => {});
  await t.waits(610);
  await t.advance(4000);
  assert.equal(t.note(), QUIET, 'before: "Reconnecting…", while nothing reconnects until the 15 s rule');
  t.down(false);
  await t.fetchFrag(102);
  assert.equal(t.note(), '', 'the NAS answered');
});

test('G4. guards: a hang while the film plays from its buffer says nothing; at 15 s the stopped stream reconnects as before', async () => {
  const t = await greedyPlayer();
  t.hang = t.now();
  const v = t.video();
  v.readyState = 4;
  v.buffered = { length: 1, start: () => 0, end: () => 640 };
  for (let s = 1; s <= 6; s++) { v.currentTime = 610 + s; v.emit('timeupdate'); await t.advance(1000); }
  assert.equal(t.note(), '', 'the picture moves: a fetch ahead taking its time is nobody\'s business');
  await t.waits(616);
  await t.advance(5000);
  assert.equal(t.note(), SLOW_ANSWER, 'the picture waits on it now');
  for (let s = 0; s < 12; s++) await t.advance(1000);
  assert.equal(t.note(), 'The film stopped arriving here. Trying again…', 'the 15 s rule takes over, as before');
});

for (const library of [true, false]) {
  for (const vttStatus of [200, 503]) {
    test('a manual subtitle request never implies Off on Next, library ' + library + ', VTT ' + vttStatus, async () => {
      const t = await episode({ library, vttStatus, status: () => library ? downloading() : ready });
      t.elements.find(el => el._value?.id === 'e0').emit('click');
      await t.flush();
      assert.equal(t.vttRequests, 1);
      await t.credits();
      await t.toEnd();
      assert.equal(library ? t.opened[0][3].subsOff : t.played[0][6], false);
    });
  }
}
