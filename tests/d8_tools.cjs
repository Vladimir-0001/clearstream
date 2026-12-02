// Day 8, tools team (docs/SANDBOX.md "Day 8"): the shared harness's timer sorter and its hls.js fragment model.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d8_tools.cjs
// T1  the timer sorter: a retry is a retry by what it does; an innocent new timer no longer takes a retry's place
// F1  fragments as hls.js 1.6 loads them: headers, bytes over time, a stalled body, its timeouts and retries
// F2  the real openPlayer on that model: a slow body is a slow link; a NAS that never answers is not
const { test } = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

// ---------- T1: the timer sorter

// The callbacks openPlayer hands setTimeout, as it writes them (app/static/app.js).
const BACKOFF = () => { const seqAt = 1, loadSeq = 1, at = 0, hold = false; if (seqAt !== loadSeq) return; load(at, hold); }; // eslint-disable-line no-undef
const SLOW_DOWN = function slowDownWait() { if (ok) load(at, hold); }; // eslint-disable-line no-undef
const GUARD = function fragmentGuardWait() { base.load(context, config, watched); }; // eslint-disable-line no-undef
const HEADING = function headingFallback() {};
const NOTE_CLEARS = () => { if (statuses.screens === words) setStatus('screens', null); }; // eslint-disable-line no-undef
const COPY_LABEL = () => { statsCopy.textContent = 'Copy'; }; // eslint-disable-line no-undef
let nativeResolve;
new Promise((resolve) => { nativeResolve = resolve; }); // the ask loop's pause: setTimeout(resolve, pause)

test('T1. a timer is a retry by what it does: the backoff, the ask loop\'s pause, slow-down, the fragment guard', () => {
  const kinds = [BACKOFF, nativeResolve, SLOW_DOWN, GUARD, HEADING, NOTE_CLEARS, COPY_LABEL].map(harness.timerKind);
  assert.deepEqual(kinds, ['retry', 'retry', 'retry', 'retry', 'other', 'other', 'other']);
});

test('T1. an innocent new timer: the old rule ran it as retries[0]; the sorter keeps it apart', () => {
  const sequence = [[NOTE_CLEARS, 12000], [HEADING, 4000], [BACKOFF, 2000], [nativeResolve, 700], [COPY_LABEL, 1500]];
  // Before (each harness's own rule): anything not named was a retry.
  const old = [];
  const oldSet = (fn) => (harness.IGNORED.includes(fn.name) ? 0 : old.push(fn), 0);
  for (const [fn, ms] of sequence) oldSet(fn, ms);
  assert.equal(old[0], NOTE_CLEARS, 'before: the note that clears itself stood where the test expects the retry');
  assert.equal(old.length, 5);
  // After: only the two retries, in order; the rest kept apart, named lists as each harness gives them.
  const retries = [], ui = [];
  const sorter = harness.timerSorter({ retries, named: { headingFallback: ui } });
  for (const [fn, ms] of sequence) assert.equal(sorter.setTimeout(fn, ms), 0);
  assert.deepEqual(retries, [BACKOFF, nativeResolve]);
  assert.deepEqual(ui, [HEADING]);
  assert.deepEqual(sorter.other, [NOTE_CLEARS, COPY_LABEL]);
  // d3_sessions' form: { fn, ms }, and a step that runs every waiting timer (the rest join its list).
  const all = [];
  const timed = harness.timerSorter({ retries: all, other: all, withMs: true, named: harness.UNUSED_TIMERS });
  for (const [fn, ms] of sequence) timed.setTimeout(fn, ms);
  assert.deepEqual(all.map((x) => x.ms), [12000, 2000, 700, 1500], 'headingFallback is never run');
});

// ---------- F1: the fragment model on its own

// A virtual clock and a bare fake hls.js client: just the model, no player.
function bare(config = {}) {
  let clock = 0, id = 0;
  const timers = [], events = [];
  const clients = [];
  const Hls = harness.hlsClass(clients);
  const client = new Hls(config);
  for (const name of [Hls.Events.FRAG_LOADING, Hls.Events.FRAG_LOADED, Hls.Events.ERROR]) {
    client.on(name, (event, data) => events.push({ at: clock, event, data, loaded: data.frag?.stats?.loaded,
      stats: data.frag?.stats, details: data.details, fatal: data.fatal }));
  }
  const schedule = (fn, ms) => timers.push({ id: ++id, fn, due: clock + (ms ?? 0) });
  const t = { client: () => client, Hls };
  const advance = (ms) => {
    const end = clock + ms;
    for (;;) {
      timers.sort((a, b) => a.due - b.due || a.id - b.id);
      if (!timers.length || timers[0].due > end) break;
      const next = timers.shift();
      clock = Math.max(clock, next.due);
      next.fn();
    }
    clock = end;
  };
  const load = (opts) => harness.fragmentLoad(t, schedule, () => harness.PERF_ORIGIN + clock, opts);
  return { load, advance, events, client, now: () => clock, kinds: () => events.map((e) => e.event + (e.details ? `:${e.details}` : '') + (e.fatal ? ':fatal' : '')) };
}

test('F1. headers after headersMs, then bytes at the link\'s rate, then FRAG_LOADED with hls.js\'s stats', () => {
  const b = bare();
  const f = b.load({ start: 12, duration: 6, bytes: 1_500_000, headersMs: 400, kbps: 2000 }); // 2 Mbit/s: 6 s of body
  assert.deepEqual(b.kinds(), ['hlsFragLoading']);
  const stats = f.frag.stats;
  assert.deepEqual([stats.loaded, stats.loading.start, stats.loading.first], [0, harness.PERF_ORIGIN, 0]);
  b.advance(399);
  assert.equal(stats.loading.first, 0, 'no headers yet');
  b.advance(1);
  assert.equal(stats.loading.first, harness.PERF_ORIGIN + 400, 'the answer\'s headers');
  b.advance(3000);
  assert.equal(stats.loaded, 750_000, 'half the body after 3 s at 2 Mbit/s');
  b.advance(3000);
  assert.deepEqual(b.kinds(), ['hlsFragLoading', 'hlsFragLoaded']);
  assert.deepEqual([stats.loaded, stats.total, stats.loading.end - stats.loading.start], [1_500_000, 1_500_000, 6400]);
  assert.equal(f.state, 'loaded');
  assert.equal(b.events[1].at, 6400);
});

test('F1. a body that stops (stallAt): bytes hold still, nothing loads, and hls.js times out at maxLoadTimeMs', () => {
  const b = bare({ fragLoadPolicy: { default: { maxLoadTimeMs: 20000 } } }); // the player's config wins over hls.js's
  const f = b.load({ bytes: 1_000_000, kbps: 1000, stallAt: 300_000, headersMs: 100 });
  b.advance(5000);
  const first = f.frag.stats;
  assert.equal(first.loaded, 300_000);
  b.advance(10000);
  assert.equal(first.loaded, 300_000, 'held: a link that died mid-body');
  b.advance(5000);
  assert.deepEqual(b.kinds(), ['hlsFragLoading', 'hlsError:fragLoadTimeOut', 'hlsFragLoading']);
  assert.ok(first.aborted && f.frag.stats !== first && f.frag.stats.loaded === 0, 'a new attempt is new stats');
  assert.equal(b.events[1].at, 20000);
});

test('F1. a NAS that never answers: a timeout at 10 s, four retries at once, then a fatal one (hls.js 1.6 defaults)', () => {
  const b = bare();
  const f = b.load({ headersMs: Infinity });
  b.advance(49_999);
  assert.equal(f.attempts, 5);
  assert.equal(b.kinds().filter((k) => k === 'hlsError:fragLoadTimeOut').length, 4);
  b.advance(1);
  assert.equal(b.kinds().at(-1), 'hlsError:fragLoadTimeOut:fatal');
  assert.equal(f.state, 'failed');
  assert.deepEqual(b.events.filter((e) => e.event === 'hlsError').map((e) => e.at), [10000, 20000, 30000, 40000, 50000]);
});

test('F1. an HTTP error: fragLoadError after its headers, retried with hls.js\'s backoff (1, 2, 4, 8, 8, 8 s), then fatal', () => {
  const b = bare();
  b.load({ status: 503, headersMs: 50 });
  b.advance(60_000);
  const errors = b.events.filter((e) => e.event === 'hlsError');
  assert.equal(errors.length, 7);
  assert.deepEqual(errors.map((e) => e.at), [50, 1100, 3150, 7200, 15250, 23300, 31350]);
  assert.ok(errors.at(-1).fatal && errors.slice(0, -1).every((e) => !e.fatal));
  assert.equal(errors[0].data.response.code, 503);
});

// ---------- F2: the real openPlayer on the model

const SLOW = /^Your connection is slower than this film needs/;
const buffered = (from, to) => ({ length: 1, start: () => from, end: () => to });

async function playing() {
  const t = harness.player({ watchdog: true, position: 600, info: { mode: 'transcode' }, context: { responses: new Map(), HEALTH_URL: '/api/health' } });
  await t.open();
  await t.answer();
  await t.plays(0);
  return t;
}
// The picture waits at `at` with nothing buffered past it (readyState 2, not paused).
async function waits(t, at) {
  const v = t.video();
  v.currentTime = at;
  v.readyState = 2;
  v.buffered = buffered(0, at);
  v.emit('timeupdate');
  v.emit('waiting');
  await t.flush();
}

test('F2. a 6 s fragment whose body arrives at 1 Mbit/s: the wait is a slow link, said within seconds', async () => {
  const t = await playing();
  t.fragment({ start: 0, duration: 6, bytes: 1_650_000, headersMs: 300, kbps: 1000 }); // a 2.2 Mbit/s film
  await waits(t, 0.5);
  await t.advance(4000);
  // Day 19, player 3 (U19-6): the stop's next part is said meanwhile ("Loading the next part… N %"), never slow yet.
  assert.match(t.note(), /^(|Loading the next part… \d+ % of it is in\.)$/, 'not yet: arriving for less than its film');
  await t.advance(4000);
  assert.match(t.note(), SLOW);
  assert.equal(t.requests.length, 1, 'waited for, not dropped for a new session');
});

test('F2. a NAS that never sends headers: hls.js times out and retries; never called a slow link', async () => {
  const t = await playing();
  const f = t.fragment({ start: 0, duration: 6, headersMs: Infinity });
  await waits(t, 0.5);
  for (let s = 0; s < 14; s++) {
    await t.advance(1000);
    assert.doesNotMatch(t.note(), SLOW, `at ${s + 1} s`);
  }
  assert.ok(f.timeouts >= 1 && f.attempts >= 2, 'hls.js timed out at 10 s and asked again (a new attempt)');
});
