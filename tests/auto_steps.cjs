// #256, the player side of the quality steps away from home (docs/STREAMING.md "Automatic quality steps"). The real
// openPlayer in the shared harness (tests/player_harness.js), over hls.js, a converted film from 10:00.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/auto_steps.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const buffered = (from, to) => ({ length: 1, start: () => from, end: () => to });
const RATES = { '720': 3250000, '1080': 6440000 };
// Bytes in one 2 s piece: the film's own at 8 Mbit/s (1080's 6.44 is too close to it: 720 is the only step), a big
// film's own at 12 Mbit/s (both steps), and each step at its rate.
const OWN = 2000000, BIG = 3000000, P720 = 812500, P1080 = 1610000;
const LINE = 'clearstream.player.line';
const quality = (r) => /[?&]quality=([^&]+)/.exec(r.path)?.[1] ?? null;
const has = (r, key) => new RegExp(`[?&]${key}(=|&|$)`).test(r.path);
const answering = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`,
  start: +/start=([\d.]+)/.exec(r.path)[1], timeline: 'event', quality: quality(r) ?? 'auto' });

async function stepPlayer({ info = {}, session = answering, playlist, before = null } = {}) {
  const perf = { now: () => 0 };
  const t = harness.player({ watchdog: true, position: 600, session, playlist,
    info: { mode: 'transcode', auto_steps: true, step_rates: RATES, rates: { auto: 12000000 }, ...info },
    context: { responses: new Map(), HEALTH_URL: '/api/health', performance: perf } });
  t.Hls.Events.FRAG_LOADING = 'hlsFragLoading';
  t.Hls.Events.LEVEL_LOADED = 'hlsLevelLoaded';
  perf.now = () => 100000 + t.elapsed();
  t.perf = perf;
  const api = t.ctx.api;
  t.reports = [];
  t.ctx.api = (url, opts = {}) => {
    if (/\/diagnostic$/.test(url)) t.reports.push(opts.json);
    return api(url, opts);
  };
  t.qualityReports = () => t.reports.filter((r) => r.event === 'quality').map(({ quality: q, reason }) => `${q}:${reason}`);
  t.label = () => t.elements.find((e) => e.tag === 'button' && /^Quality/.test(e.attrs?.['aria-label'] ?? ''))?.attrs['aria-label'];
  t.pick = async (value) => {
    t.elements.find((e) => e.attrs?.role === 'menuitemradio' && e._value === value).emit('click');
    await t.flush();
  };
  before?.(t);
  await t.open(); await t.answer(); await t.plays(0);
  return t;
}
// The film plays `seconds` from `from` on this load. Its 2 s pieces of `bytes` come one after another on the wire at
// `mbit` (a piece's `wait` for the converter before its first byte), never more than one per 2 s: the feed keeps
// `ahead` seconds buffered. Ends early when the player asks for a new session; returns the seconds played.
async function plays(t, from, seconds, { mbit, bytes, ahead = 30, wait = 0 } = {}) {
  const v = t.video(), asked = t.requests.length, wire = (bytes * 8 * 1000) / (mbit * 1e6), each = Math.max(2000, wire + wait);
  let next = t.perf.now() + each, piece = 0;
  v.readyState = 4;
  for (let s = 0; s < seconds; s++) {
    if (t.requests.length > asked) return s;
    while (t.perf.now() >= next) {
      t.client().fire('hlsFragLoaded', { frag: { start: from + ahead + 2 * piece++, duration: 2,
        stats: { loaded: bytes, loading: { start: next - wire - wait, first: next - wire, end: next } } } });
      next += each;
    }
    v.currentTime = from + s + 1;
    v.buffered = buffered(0, from + s + 1 + ahead);
    await t.advance(1000);
  }
  return seconds;
}
// Down on a 5 Mbit/s line under the 8 Mbit/s film: the warm 720 ask at the spot. Returns the seconds played to it.
async function down(t, opts = {}) {
  const played = await plays(t, 0, 40, { mbit: 5, bytes: OWN, ahead: 4, ...opts });
  assert.equal(t.requests.length, 2, 'stepped');
  return played;
}

test('a 5 Mbit/s line under an 8 Mbit/s film: 720 before the picture stops, warm, at the spot, the one-word tag only', async () => {
  const t = await stepPlayer();
  const played = await down(t);
  const ask = t.requests[1];
  assert.equal(quality(ask), '720');
  assert.ok(has(ask, 'only_low') && has(ask, 'warm'), ask.path);
  assert.equal(t.start(ask), 600 + played, 'where the picture is');
  assert.equal(t.note(), '', 'no words: the tag says it');
  assert.equal(t.label(), 'Quality: Auto, playing 720p');
  assert.equal(t.elements.find((e) => e.textContent === 'Quality: 720p') !== undefined, true, 'the tag in the menu');
  assert.deepEqual(t.qualityReports(), ['stepped_down:step_720_slow_link']);
  assert.equal(JSON.parse(t.storage.get(LINE)).kbps > 0, true, 'only a rate and a time are kept');
  assert.deepEqual(Object.keys(JSON.parse(t.storage.get(LINE))).sort(), ['at', 'kbps']);
});

test('a line that recovered goes back up one step at a time: 720, 1080, then the film\'s own', async () => {
  const t = await stepPlayer();
  await plays(t, 0, 40, { mbit: 5, bytes: BIG, ahead: 4 });
  assert.equal(quality(t.requests[1]), '720', 'a 12 Mbit/s film on 5 Mbit/s: 720 (1080 does not fit)');
  await t.plays(0);
  let played = await plays(t, 0, 175, { mbit: 20, bytes: P720 });
  assert.equal(t.requests.length, 2, 'not before 3 minutes');
  played = await plays(t, 175, 20, { mbit: 20, bytes: P720 });
  assert.equal(t.requests.length, 3);
  assert.equal(quality(t.requests[2]), '1080', 'one step up');
  assert.ok(has(t.requests[2], 'only_low'));
  assert.equal(t.label(), 'Quality: Auto, playing 1080p');
  await t.plays(0);
  await plays(t, 0, 200, { mbit: 40, bytes: P1080 });
  assert.equal(t.requests.length, 4);
  assert.equal(quality(t.requests[3]), null, 'the film\'s own quality');
  assert.equal(t.label(), 'Quality: Auto');
  assert.deepEqual(t.qualityReports(), ['stepped_down:step_720_slow_link', 'stepped_up:step_1080_healthy_link',
    'stepped_up:step_auto_healthy_link']);
});

test('going up never reads pieces that waited on the converter, small ones, or a borderline line', async () => {
  for (const [why, opts] of [['converter', { mbit: 20, bytes: P720, wait: 2500 }], ['small', { mbit: 20, bytes: 200000 }],
    ['borderline 1.3x', { mbit: 1.3 * 6.44 * 0.95, bytes: P720 }]]) {
    const t = await stepPlayer();
    await plays(t, 0, 40, { mbit: 5, bytes: BIG, ahead: 4 });
    await t.plays(0);
    await plays(t, 0, 400, opts);
    assert.equal(t.requests.length, 2, `${why}: stays at 720`);
  }
});

test('overlapping pieces: the line is the bytes over their union of wall time, not each piece\'s own time', async () => {
  const t = await stepPlayer();
  const v = t.video();
  v.readyState = 4;
  for (let s = 0; s < 60; s++) {
    if (s % 6 === 0) { // three 8 Mbit/s pieces at once, each 3.2 s on the wire: 15 Mbit/s together
      const end = t.perf.now();
      for (let k = 0; k < 3; k++) {
        t.client().fire('hlsFragLoaded', { frag: { start: s + k * 2 + 4, duration: 2,
          stats: { loaded: OWN, loading: { start: end - 3250, first: end - 3200, end } } } });
      }
    }
    v.currentTime = s + 1; v.buffered = buffered(0, s + 5);
    await t.advance(1000);
  }
  assert.equal(t.requests.length, 1, 'no step: the line carries the film');
});

test('down stays possible within 60 s of an up and after the last allowed up; then no more ups', async () => {
  const t = await stepPlayer();
  await down(t);
  await t.plays(0);
  await plays(t, 0, 200, { mbit: 30, bytes: P720 });
  assert.equal(t.requests.length, 3, 'up to the film\'s own');
  await t.plays(0);
  const quick = await plays(t, 0, 50, { mbit: 5, bytes: OWN, ahead: 4 });
  assert.equal(t.requests.length, 4, 'down again');
  assert.ok(quick < 60, `within 60 s of the up: ${quick} s`);
  assert.equal(quality(t.requests[3]), '720');
  await t.plays(0);
  await plays(t, 0, 400, { mbit: 40, bytes: P720 });
  assert.equal(t.requests.length, 4, 'down, up, down: no more ups');
});

test('a refused step keeps the session that plays: no words, no reload, no more steps this viewing', async () => {
  const session = (r, i) => (quality(r) === '720' ? { quality: 'auto', quality_code: 'uplink_busy', quality_reason: 'Busy.' } : answering(r, i));
  const t = await stepPlayer({ session });
  await down(t);
  await t.flush();
  assert.equal(t.note(), '');
  assert.equal(t.label(), 'Quality: Auto');
  assert.deepEqual(t.qualityReports(), ['low_failed:step_720_uplink_busy']);
  await plays(t, 40, 120, { mbit: 5, bytes: OWN, ahead: 20 });
  assert.equal(t.requests.length, 2, 'the film plays on; no more steps');
});

test('a step whose start fails (500) keeps the session that plays', async () => {
  const session = (r, i) => {
    if (quality(r) === '720') return Object.assign(new Error('no'), { status: 500 });
    return answering(r, i);
  };
  const t = await stepPlayer({ session });
  await down(t);
  await t.flush();
  assert.equal(t.note(), '');
  assert.equal(t.label(), 'Quality: Auto');
  assert.deepEqual(t.qualityReports(), ['low_failed:step_720_start_failed']);
  await plays(t, 40, 60, { mbit: 5, bytes: OWN, ahead: 20 });
  assert.equal(t.requests.length, 2);
});

test('1080 answered with 720 holds 720, and asks no more ups', async () => {
  const session = (r, i) => (quality(r) === '1080' ? { ...answering(r, i), quality: '720', quality_code: 'uplink_busy' } : answering(r, i));
  const t = await stepPlayer({ session });
  await plays(t, 0, 40, { mbit: 8, bytes: BIG, ahead: 4 });
  assert.equal(quality(t.requests[1]), '1080', 'a 12 Mbit/s film on 8 Mbit/s: 1080');
  await t.plays(0);
  assert.equal(t.label(), 'Quality: Auto, playing 720p');
  await plays(t, 0, 400, { mbit: 40, bytes: P720 });
  assert.equal(t.requests.length, 2, 'final for this start');
});

test('the setting off on the NAS (auto_steps false), or no step rates: never a step ask', async () => {
  for (const info of [{ auto_steps: false }, { step_rates: null }]) {
    const t = await stepPlayer({ info });
    await plays(t, 0, 60, { mbit: 5, bytes: OWN, ahead: 4 });
    assert.ok(t.requests.every((r) => !['720', '1080'].includes(quality(r))), JSON.stringify(info));
  }
});

test('a fast line (home): 0 step asks in 10 minutes', async () => {
  const t = await stepPlayer();
  await plays(t, 0, 600, { mbit: 80, bytes: OWN });
  assert.equal(t.requests.length, 1);
  assert.deepEqual(t.qualityReports(), []);
});

test('a slow line measured in the last 3 hours: the next start asks 720; an older one, the film\'s own', async () => {
  const fresh = await stepPlayer({ before: (t) => t.storage.set(LINE, JSON.stringify({ kbps: 5000, at: t.now() - 3600000 })) });
  assert.equal(quality(fresh.requests[0]), '720');
  assert.ok(!has(fresh.requests[0], 'only_low'), 'a start: a refusal plays the film\'s own');
  assert.equal(fresh.label(), 'Quality: Auto, playing 720p');
  assert.deepEqual(fresh.qualityReports(), ['stepped_down:step_720_stored_line']);
  const stale = await stepPlayer({ before: (t) => t.storage.set(LINE, JSON.stringify({ kbps: 5000, at: t.now() - 4 * 3600000 })) });
  assert.equal(quality(stale.requests[0]), null);
  const fast = await stepPlayer({ before: (t) => t.storage.set(LINE, JSON.stringify({ kbps: 50000, at: t.now() })) });
  assert.equal(quality(fast.requests[0]), null, 'a line that carries the film');
  const junk = await stepPlayer({ before: (t) => t.storage.set(LINE, '{nope') });
  assert.equal(quality(junk.requests[0]), null);
});

test('720 playing on a line that still can\'t carry the film keeps the slow record; one good for the film clears it', async () => {
  const t = await stepPlayer();
  await down(t);
  assert.equal(JSON.parse(t.storage.get(LINE)).kbps, 5000);
  await t.plays(0);
  await plays(t, 0, 60, { mbit: 5.15, bytes: P720 });
  assert.equal(t.requests.length, 2, 'no other step');
  assert.equal(JSON.parse(t.storage.get(LINE))?.kbps, 5000, '1.58x 720\'s own rate, but under the film\'s: the record holds');
  await plays(t, 60, 60, { mbit: 20, bytes: P720 });
  assert.equal(t.requests.length, 2, 'not up before 3 minutes');
  assert.equal(t.storage.get(LINE) ?? null, null, 'a line good for the film itself clears it');
});

test('a stored start the NAS answers with the film\'s own: reported as a refused step, no more steps', async () => {
  const t = await stepPlayer({ session: (r, i) => ({ ...answering(r, i), quality: 'auto' }),
    before: (x) => x.storage.set(LINE, JSON.stringify({ kbps: 5000, at: x.now() })) });
  assert.equal(quality(t.requests[0]), '720');
  assert.equal(t.label(), 'Quality: Auto');
  assert.deepEqual(t.qualityReports(), ['low_failed:step_720_refused']);
  await plays(t, 0, 40, { mbit: 5, bytes: OWN, ahead: 4 });
  assert.equal(t.requests.length, 1, 'steps off for this viewing');
});

test('a stored start on a line that is good now goes up after 30 s, not 3 minutes', async () => {
  const t = await stepPlayer({ before: (x) => x.storage.set(LINE, JSON.stringify({ kbps: 5000, at: x.now() })) });
  const played = await plays(t, 0, 120, { mbit: 40, bytes: P720 });
  assert.equal(t.requests.length, 2);
  assert.ok(played >= 59 && played <= 62, `60 s since the switch: ${played} s`);
});

test('the viewer\'s pick wins: Lower from 720 is Lower, and Auto never steps over it', async () => {
  const t = await stepPlayer();
  await down(t);
  await t.plays(0);
  await t.pick('low');
  const ask = t.requests.at(-1);
  assert.equal(quality(ask), 'low');
  assert.equal(t.label().startsWith('Quality: Lower'), true, t.label());
  await t.answer().catch(() => {}); await t.plays(0).catch(() => {});
  const n = t.requests.length;
  await plays(t, 0, 400, { mbit: 40, bytes: 275000 });
  assert.equal(t.requests.length, n, 'no step while Lower is picked');
});

// A start with no record on this device (lead point b): decided during the start itself, from its first pieces. A copy
// over hls.js from 5:00 at 5 Mbit/s, a film that needs ~12 Mbit/s. The step is asked first (only_low), as Lower's is.
async function slowStart(stepAnswer) {
  const t = harness.player({ watchdog: true, mediaEvents: true, position: 300, limit: 7200,
    info: { mode: 'remux', convertible: true, duration: 7200, rates: { auto: null, low: 1170000 }, auto_steps: true, step_rates: RATES },
    session: (r, i) => (quality(r) === '720' ? stepAnswer(r, i) : { ...answering(r, i), start: t.start(r) }) });
  const api = t.ctx.api;
  t.reports = []; t.ended = [];
  t.ctx.api = (url, opts = {}) => {
    if (/\/diagnostic$/.test(url)) t.reports.push(opts.json);
    if (opts.method === 'DELETE') t.ended.push(url.split('/').at(-1));
    return api(url, opts);
  };
  t.qualityReports = () => t.reports.filter((r) => r.event === 'quality').map(({ quality: q, reason }) => `${q}:${reason}`);
  t.label = () => t.elements.find((e) => e.tag === 'button' && /^Quality/.test(e.attrs?.['aria-label'] ?? ''))?.attrs['aria-label'];
  await t.open(); await t.answer();
  const asked = t.requests.length;
  const run = await t.slowLink({ kbps: 5000, bytes: BIG, seconds: 8, until: (u) => u.requests.length > asked });
  const ask = t.requests[asked];
  assert.equal(ask && quality(ask), '720', `asked: ${t.requests.slice(asked).map((r) => r.path)}`);
  assert.ok(has(ask, 'only_low') && !has(ask, 'fast_start'), `asked first, nothing started if refused: ${ask.path}`);
  assert.ok(run.seconds <= 5, `within 5 s: ${run.seconds} s`);
  await t.answer(); await t.flush();
  return { t, asked };
}

test('no record: a 5 Mbit/s start under a 12 Mbit/s film asks 720 first, before the first frame, and plays it', async () => {
  const { t } = await slowStart(answering);
  assert.equal(t.label(), 'Quality: Auto, playing 720p');
  assert.ok(['', 'Preparing playback…'].includes(t.note()), `no words of its own (the start's): ${t.note()}`);
  assert.ok(t.ended.includes('s0'), `the start's own session ends once 720 plays: ${t.ended}`);
  assert.deepEqual(t.qualityReports(), ['stepped_down:step_720_slow_start']);
});

test('no record: 720 refused at the start: the start goes on at the film\'s quality, no words, no reload', async () => {
  const { t, asked } = await slowStart(() => ({ quality: 'auto', quality_code: 'gpu_busy', quality_reason: 'Busy.' }));
  assert.ok(['', 'Preparing playback…'].includes(t.note()), `no words of its own (the start's): ${t.note()}`);
  assert.equal(t.label(), 'Quality: Auto');
  assert.deepEqual(t.ended, [], 'the start\'s own session plays on');
  assert.deepEqual(t.qualityReports(), ['low_failed:step_720_gpu_busy']);
  const later = t.requests.slice(asked + 1);
  assert.ok(later.every((r) => quality(r) === 'low' && has(r, 'only_low')), `only Lower's own ask may follow: ${later.map((r) => r.path)}`);
});
