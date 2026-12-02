// Play on a title that isn't downloaded, against a simulated server with recorded timings (docs/PLAY-NOW.md
// "Client"): how long the lookup, the wait for the opening and the hand-off to the player take on the clock.
// Run: node --test tests/playnow_timeline.cjs. PLAYNOW_SOURCE=<an older app.js> runs the same timeline on that
// build (how the doc's "before" numbers were taken); the assertions are the "after" targets.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const { clockLimit } = require('./virtual_clock.js');
const source = fs.readFileSync(process.env.PLAYNOW_SOURCE || 'app/static/app.js', 'utf8');
const block = source.slice(source.indexOf('// ---------- press play ----------'), source.indexOf('\nfunction renderTitle('));

const MB = 1024 * 1024;
const node = (tag = 'div', props = {}, ...children) => ({
  tag, props, children, textContent: children.length === 1 && typeof children[0] === 'string' ? children[0] : '', handlers: {},
  classList: { add() {}, remove() {} },
  replaceChildren(...c) { this.children = c; }, addEventListener(name, fn) { this.handlers[name] = fn; },
});

// Timings from the production log of 2026-11-21 (13:07, a member's Get & play from the local index): availability
// answers in ~13 ms, the add in 25-150 ms, polls arrived every ~2.08 s. RTT 80 ms is the owner's iPhone
// (docs/PLAYBACK-LATENCY.md). qBittorrent's reads are cached for 1 s (qbit.py, partial.PIECES_TTL).
function run({
  rtt = 80, searchAt = 0, localAt = 900, doneAt = 12000, addMs = 150, metaAfter = 2500, readyAfter = 8000,
  size = 2000 * MB, dlspeed = 4 * MB, release = { title: 'A', provider: 'catalog_local_index', magnet_url: 'magnet:?xt=urn:btih:' + 'a'.repeat(40), availability: { level: 'good' }, member_label: 'Full HD 1080p' },
} = {}) {
  let clock = 0;
  const later = clockLimit();
  const log = [];
  const t = { addedAt: null, openAt: null, opened: null, hlsAt: null, polls: 0, lookups: 0, statuses: [], meters: [] };
  const dialog = { open: false, showModal() { this.open = true; }, close() { this.open = false; } };
  const nodes = { '#player-dialog': dialog, '#player-title': node(), '#player-sub': node(), '#player-slot': node(), '#player-note': node() };
  const title = { kind: 'movie', id: 'tt1', title: 'Film', episodes: [], backdrop: '/art/backdrop.jpg' };
  const sheet = { key: 'movie/tt1', title, avail: { local: [], downloads: [] }, tracked: new Set(), listeners: new Set() };
  const state = { username: 'ana', sheet, playerToken: null, player: null };
  let cache = null; // qBittorrent's 1 s read cache: [fetchedAt, row]
  const row = (at) => {
    const age = at - t.addedAt;
    // `wait`: the facts the page's status is made of (watch.wait_facts, docs/PLAY-NOW.md "Honest status").
    const wait = { stage: age < metaAfter ? 'metadata' : 'downloading', connected: true, peers: 4, seeds: 4, age: Math.round(age / 1000) };
    if (age < metaAfter) return { hash: 'a'.repeat(40), phase: 'preparing', label: 'Getting file details', progress: 0, dlspeed: 0, seeds: 0, stream: null, wait };
    const head = Math.min(size, ((age - metaAfter) / (readyAfter - metaAfter)) * 24 * MB);
    return { hash: 'a'.repeat(40), phase: 'downloading', progress: head / size, dlspeed, seeds: 0, wait,
      stream: { media: { id: 9, size, kind: 'video' }, fraction: head / size, ready: age >= readyAfter, need_bytes: 24 * MB,
        opening: age >= readyAfter ? 100 : Math.min(99, Math.floor(head * 100 / (24 * MB))) } }; // (day 28: the server's)
  };
  const snapshot = () => ({
    complete: clock >= doneAt, settled: clock >= localAt, sources: 2, errors: [],
    choices: clock >= localAt ? [{ recommended: true, release, alternates: [] }] : [],
  });
  const api = async (path, opts = {}) => {
    log.push([clock, `${opts.method ?? 'GET'} ${path}`]);
    if (path.includes('/releases/')) {
      t.lookups++;
      const wait = Number(new URL(path, 'http://x').searchParams.get('wait') ?? 30) * 1000;
      clock += rtt / 2;
      clock += Math.max(0, Math.min(wait, doneAt - clock)); // the server holds until every source is done, or `wait`
      const answer = snapshot();
      clock += rtt / 2 + 5;
      return answer;
    }
    if (path === '/api/torrents/from-result') {
      clock += rtt / 2 + addMs;
      t.addedAt = clock;
      clock += rtt / 2;
      return { info_hash: 'a'.repeat(40), joined: false };
    }
    if (path.startsWith('/api/entertainment/availability/')) {
      t.polls++;
      clock += rtt / 2 + 13;
      if (!cache || clock - cache[0] >= 1000) cache = [clock, row(clock)];
      const answer = { local: [], downloads: [cache[1]] };
      clock += rtt / 2;
      return answer;
    }
    return null; // cancel / resume / warm: fire and forget, off the clock
  };
  const context = vm.createContext({
    state, api, URLSearchParams, URL, navigator: { vendor: '' }, toast() {}, console: { warn: (...a) => process.env.PLAYNOW_DEBUG && console.error(...a) },
    presentPlayer: d => d.showModal(),
    document: { hidden: false, body: { append() {} }, createElement: () => ({ canPlayType: () => '' }) },
    Date: { now: () => clock },
    setTimeout: (fn, ms) => { clock += ms ?? 0; later(fn, clock); return 0; },
    localStorage: { getItem: () => '1', setItem() {} },
    responses: new Map(),
    releaseUrl: () => '/api/entertainment/releases/movie/tt1?',
    epShort: (s, e) => `S${s} · E${e}`, fmtSpeed: n => `${(n / MB).toFixed(1)} MB/s`, fmtBytes: n => `${n} B`,
    h: node, icon: () => node(), $: sel => nodes[sel] ?? null, stopCardPreview() {},
    greedyWanted: () => false,
    ensureHls: () => { t.hlsAt ??= clock; return Promise.resolve({}); },
    openPlayer: (item, opener, series, options) => { t.openAt = clock; t.opened = { item, options }; },
    localFor: () => null,
    downloadFor: avail => avail?.downloads.find(d => d.phase !== 'ready') ?? null,
    refreshAvailability: async s => {
      s.avail = await api('/api/entertainment/availability/movie/tt1?hashes=' + [...s.tracked].join(','));
      const slot = nodes['#player-slot'].children[0];
      const body = slot?.children.at(-1);
      // What the viewer sees after each answer: the status line, and the bar when it is shown.
      const caption = body?.children?.find(c => c?.props?.role === 'status');
      if (caption) t.statuses.push(caption.textContent);
      const meter = body?.children?.find(c => c?.tag === 'progress');
      if (meter && meter.hidden === false) t.meters.push(meter.value);
    },
  });
  vm.runInContext(block, context);
  return { context, sheet, t, log, start: () => { clock = searchAt; return context.pressPlay(sheet, null, null); }, now: () => clock };
}

// Average over openings that arrive at every moment of a poll cycle (ready 6-14 s after the add, every 10 ms).
async function sweep(options = {}) {
  const lags = [], totals = [], polls = [];
  for (let readyAfter = 6000; readyAfter < 14000; readyAfter += 10) {
    const r = run({ ...options, readyAfter });
    await r.start();
    lags.push(r.t.openAt - (r.t.addedAt + readyAfter));
    totals.push(r.t.openAt - (options.searchAt ?? 0));
    polls.push(r.t.polls);
  }
  const mean = xs => xs.reduce((a, b) => a + b, 0) / xs.length;
  return { lag: mean(lags), worst: Math.max(...lags), total: mean(totals), polls: mean(polls) };
}

test('the player opens about 0.6 s after the opening arrives on the NAS (was 1.1 s on average, 2.1 s at worst)', async () => {
  const s = await sweep();
  if (process.env.PLAYNOW_REPORT) console.log('ready -> openPlayer', s);
  assert.ok(s.lag < 700, `mean ${s.lag.toFixed(0)} ms`);
  assert.ok(s.worst < 1300, `worst ${s.worst.toFixed(0)} ms`);
  // The NAS reuses qBittorrent's answers for 1 s, so about one ask a second: no more asks than that is worth.
  assert.ok(s.polls < 15, `${s.polls} availability asks`);
});

test('asks are spaced from one ask to the next, just over the NAS’s 1 s reuse, and back to 2 s after a minute', () => {
  const r = run();
  assert.equal(r.context.playPollMs(0), 1100);
  assert.equal(r.context.playPollMs(59000), 1100);
  assert.equal(r.context.playPollMs(61000), 2000);
});

test('a lookup the title sheet already started is used at once, not after the server holds 1.5 s', async () => {
  // The sheet opened 3 s before Play: the local index answered (settled), a public source still searches.
  const r = run({ searchAt: 3000, localAt: 900, doneAt: 15000 });
  await r.start();
  const added = r.log.find(([, what]) => what === 'POST /api/torrents/from-result')[0];
  if (process.env.PLAYNOW_REPORT) console.log('press -> add (lookup in flight)', added - 3000);
  assert.ok(added - 3000 < 200, `${added - 3000} ms from Play to the add`);
});

test('a cold lookup starts the copy within about 0.5 s of the local answer (was 1.5 s after the press at best)', async () => {
  const r = run({ localAt: 900, doneAt: 12000 });
  await r.start();
  const added = r.log.find(([, what]) => what === 'POST /api/torrents/from-result')[0];
  if (process.env.PLAYNOW_REPORT) console.log('press -> add (cold)', added, 'lookups', r.t.lookups);
  assert.ok(added < 1500, `${added} ms`);
  assert.ok(r.t.lookups <= 4, `${r.t.lookups} lookups`);
});

test('press to player in all: about 2 s sooner when the sheet had started the lookup, 0.85 s cold', async () => {
  // Openings arriving 6-14 s after the add; press at 3 s into a lookup the sheet started (local answer at 0.9 s, a
  // public source until 15 s), or a cold press (local answer at 0.9 s, every source done at 12 s).
  const warm = await sweep({ searchAt: 3000, doneAt: 15000 }), cold = await sweep();
  if (process.env.PLAYNOW_REPORT) console.log('press -> openPlayer, mean', { warm: warm.total, cold: cold.total });
  assert.ok(warm.total < 11200, `in flight: ${warm.total.toFixed(0)} ms`); // was 12,878
  assert.ok(cold.total < 12300, `cold: ${cold.total.toFixed(0)} ms`); // was 12,878
});

test('the wait says what it is doing, with the opening as a percentage, and hands off its artwork and name', async () => {
  const r = run({ readyAfter: 8000 });
  await r.start();
  const steps = r.t.statuses.filter((s, i, all) => s !== all[i - 1]);
  assert.deepEqual(steps.slice(0, 3), ['Starting the download…', 'Getting the file’s details from people sharing it…', 'Downloading the start…']);
  assert.ok(r.t.meters.length >= 5 && r.t.meters.every((v, i, all) => i === 0 || v >= all[i - 1]), `${r.t.meters}`);
  assert.ok(r.t.meters.some(v => v > 0 && v < 100));
  // The player keeps the artwork until its first frame and starts on the catalog name, never the file's.
  assert.equal(r.t.opened.options.art, '/art/backdrop.jpg');
  assert.equal(r.t.opened.options.known.title, 'Film');
  // hls.js is fetched while the opening downloads, not after it.
  assert.ok(r.t.hlsAt !== null && r.t.hlsAt < r.t.addedAt, `hls.js at ${r.t.hlsAt}`);
});
