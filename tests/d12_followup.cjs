'use strict';
// Day 12, clients follow-up (docs/IOS-PLAYBACK.md "Day 12 follow-up"). The server team's day-12 answers
// (docs/STREAMING.md "Day 12: server" items 3 and 4) in the web player, and the hover prefetch for a show.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d12_followup.cjs
// O1  the ask-first Lower (the viewer's, and Auto's while a session plays) sends `only_low=true`; a refusal then comes
//     with no session: nothing to DELETE and no /stats ask, the film plays on. A grant plays as before
// G2  `no_gpu` holds Lower greyed out for the whole viewing (and playback-info's `low_code: "no_gpu"` greys it before
//     any ask), `gpu_off` for 10 minutes, `gpu_busy` the 2 minutes
// W4  a show card's hover prefetch asks for the episode the sheet's button would play (primaryTarget on the library's
//     quick answer), and nothing when it is on the NAS (before: always the first aired episode, S1 E1)
// O1 and G2 run the real openPlayer in the shared harness (tests/player_harness.js); W4 runs app.js's real
// warmOnIntent, warmReleases, cachedApi, primaryTarget, localFor, downloadFor and isResumable in a vm.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const harness = require('./player_harness.js');

const answering = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`,
  start: +/start=([\d.]+)/.exec(r.path)[1], timeline: 'event' });
const low = (r) => /[?&]quality=low(&|$)/.test(r.path);
const onlyLow = (r) => /[?&]only_low=true(&|$)/.test(r.path);
// transcode.LOW_GPU_BUSY, LOW_GPU_OFF, LOW_NO_GPU (day 12).
const GPU_BUSY = "A lower quality of this film needs the graphics card, and it's in use for other films right now. This one keeps the original quality.";
const GPU_OFF = "A lower quality of this film needs the graphics card, which isn't available right now. This one keeps the original quality.";
const NO_GPU = 'A lower quality of this film needs a graphics card, and your library has none it can use. This one keeps the original quality.';
const lowerItem = (t) => t.elements.find((e) => e.attrs?.role === 'menuitemradio' && e._value === 'low');
const qualityNote = (t) => t.elements.find((e) => e.attrs?.id === 'player-quality-note');
const checked = (t) => t.menu('Quality').items.find((i) => i.checked)?.label;
function spy(t) {
  const calls = [], api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => { calls.push({ url, method: opts.method || 'GET' }); return api(url, opts); };
  return calls;
}
const deletes = (calls) => calls.filter((c) => c.method === 'DELETE').map((c) => c.url);
const stats = (t) => t.fetched.filter((u) => u.endsWith('/stats'));

// The day-12 NAS (media.hls_session): a refused `low` with only_low answers with no session; without it (an older
// player) the copy's session, as before. `refuse`: the refusal's fields (null: granted).
const nas = (refuse) => (r, i) => {
  if (!low(r) || !refuse) return { ...answering(r, i), quality: low(r) ? 'low' : 'auto' };
  return onlyLow(r) ? { quality: 'auto', ...refuse } : { ...answering(r, i), quality: 'auto', ...refuse };
};
// A film the NAS copies (remux), from 10:00, playing.
async function copied({ info = {}, refuse = { quality_reason: NO_GPU, quality_code: 'no_gpu' }, watchdog = false, mode = 'remux' } = {}) {
  const t = harness.player({ watchdog, position: 600, limit: 7200, info: { mode, ...info }, session: nas(refuse) });
  await t.open(); await t.answer(); await t.plays(0);
  return t;
}
const pause = async (t) => { const v = t.video(); v.paused = true; v.emit('pause'); await t.flush(); };

// ---------- O1: only_low

test('O1. the viewer\'s Lower on a copied film asks with only_low; the refusal starts nothing to end, and the film plays on', async () => {
  const t = await copied({ refuse: { quality_reason: GPU_BUSY, quality_code: 'gpu_busy' } });
  const calls = spy(t);
  const before = t.client();
  await t.choose('Quality', 'Lower');
  const ask = t.requests.find(low);
  assert.ok(onlyLow(ask), `before: ${ask.path} (a refusal started a copy session, which the player then ended)`);
  await t.answer(); await t.flush();
  assert.equal(t.note(), GPU_BUSY, 'the NAS\'s words at once');
  assert.deepEqual(deletes(calls), [], 'no session came, so none is ended');
  assert.deepEqual(stats(t), [], 'nothing was stopped for the account\'s limit either: no /stats ask');
  assert.equal(t.client(), before, 'the same hls.js and buffer');
  assert.equal(before.destroyed, false);
  assert.equal(t.requests.length, 2, 'no restart');
  assert.equal(lowerItem(t).disabled, true, 'Lower greyed out');
  assert.equal(checked(t), 'Auto');
});

test('O1. Auto\'s ask-first step down sends only_low too; its refusal keeps the session playing', async () => {
  const t = await copied({ watchdog: true, refuse: { quality_reason: GPU_BUSY, quality_code: 'gpu_busy' } });
  const calls = spy(t);
  const before = t.client();
  const run = await t.stepDown({ kbps: 700 });
  assert.ok(run.request, 'Auto asked');
  assert.ok(onlyLow(run.request), `before: ${run.request.path}`);
  await t.answer(); await t.flush();
  assert.deepEqual(deletes(calls), []);
  assert.deepEqual(stats(t), []);
  assert.equal(t.client(), before);
  assert.equal(t.note(), GPU_BUSY);
});

test('O1. guard: a grant under only_low plays from its session where the film is, paused if paused; the old session goes', async () => {
  const t = await copied({ refuse: null });
  const calls = spy(t);
  await t.choose('Quality', 'Lower');
  assert.ok(onlyLow(t.requests.find(low)));
  await t.advance(3000, { answer: false });
  await pause(t);
  await t.answer();
  assert.equal(t.requests.length, 2, 'played from the answer (no second ask)');
  assert.equal(t.video().paused, true, 'the day-11 review rule: loaded paused');
  assert.deepEqual(deletes(calls), ['/api/media/hls/s0']);
  await t.plays(0);
  assert.equal(checked(t), 'Lower');
});

test('O1. guard: a seek while the NAS answers drops a grant (its session ended); a refusal\'s none has nothing to end', async () => {
  for (const refuse of [null, { quality_reason: GPU_BUSY, quality_code: 'gpu_busy' }]) {
    const t = await copied({ refuse });
    const calls = spy(t);
    const v = t.video(), before = t.client();
    await t.choose('Quality', 'Lower');
    v.currentTime = 40; v.emit('seeking'); v.emit('seeked');
    await t.advance(1000, { answer: false });
    await t.answer(); await t.flush();
    assert.equal(t.client(), before, 'nothing restarted');
    assert.deepEqual(deletes(calls), refuse ? [] : ['/api/media/hls/s1']);
    assert.equal(t.requests.length, 2);
  }
});

test('O1. guard: an older NAS ignores only_low and answers a refusal with the copy\'s session: that one is ended, as before', async () => {
  const t = harness.player({ position: 600, info: { mode: 'remux' },
    session: (r, i) => ({ ...answering(r, i), quality: 'auto', ...(low(r) ? { quality_reason: GPU_OFF } : {}) }) });
  await t.open(); await t.answer(); await t.plays(0);
  const calls = spy(t);
  await t.choose('Quality', 'Lower');
  await t.answer(); await t.flush();
  assert.deepEqual(deletes(calls), ['/api/media/hls/s1']);
  assert.deepEqual(stats(t), ['/api/media/hls/s0/stats'], 'the account-limit check, as before');
  assert.equal(t.requests.length, 2);
});

test('O1. guard: the one-step paths send no only_low (a film the NAS converts; the first load)', async () => {
  const t = harness.player({ position: 600, info: { mode: 'transcode' }, session: (r, i) => ({ ...answering(r, i), quality: low(r) ? 'low' : 'auto' }) });
  await t.open(); await t.answer(); await t.plays(0);
  await t.choose('Quality', 'Lower');
  assert.equal(t.requests.filter(low).length, 1);
  assert.equal(t.requests.slice(0, 1).filter(onlyLow).length, 0, 'a load that needs a session must get one');
  // Day 13: the Lower is asked for while the film plays on (warmSwitch), so a refusal needs no session either.
  assert.equal(t.requests.slice(1).filter(onlyLow).length, 1);
});

// ---------- G2: no_gpu, gpu_off, gpu_busy

test('G2. playback-info says no_gpu: Lower is greyed out with its words before any ask, for the whole viewing', async () => {
  const t = await copied({ info: { low_code: 'no_gpu', low_reason: NO_GPU } });
  assert.equal(lowerItem(t).disabled, true, 'before: on offer, and its press asked for a refusal known in advance');
  assert.equal(qualityNote(t)?.textContent, NO_GPU);
  await t.choose('Quality', 'Lower');
  assert.equal(t.requests.filter(low).length, 0, 'a press asks nothing');
  await t.advance(30 * 60_000);
  assert.equal(lowerItem(t).disabled, true, 'not 2 minutes: the whole viewing');
});

test('G2. playback-info says no_gpu: Auto never steps down on a slow link', async () => {
  const t = await copied({ watchdog: true, info: { low_code: 'no_gpu', low_reason: NO_GPU } });
  const run = await t.stepDown({ kbps: 700, within: 240_000 });
  assert.equal(run.request, null, `no quality=low ask in ${run.seconds} s of a 700 kbit/s link`);
});

test('G2. an answer\'s no_gpu holds for the viewing, gpu_off for 10 minutes, gpu_busy for 2', async () => {
  for (const [code, words, back] of [['no_gpu', NO_GPU, null], ['gpu_off', GPU_OFF, 600_000], ['gpu_busy', GPU_BUSY, 120_000]]) {
    const t = await copied({ refuse: { quality_reason: words, quality_code: code } });
    await t.choose('Quality', 'Lower');
    await t.answer(); await t.flush();
    assert.equal(lowerItem(t).disabled, true, code);
    assert.equal(qualityNote(t).textContent, words);
    await t.advance(back ? back - 1000 : 20 * 60_000);
    assert.equal(lowerItem(t).disabled, true, `${code}: greyed out just before its time`);
    await t.advance(back ? 2000 : 20 * 60_000);
    assert.equal(!!lowerItem(t).disabled, !back, back ? `${code}: on offer after ${back / 60_000} minutes` : `${code}: for the whole viewing (before: 2 minutes)`);
  }
});

test('G2. guard: no_gpu greys Lower out only while the NAS copies the film (a film it converts has its CPU Lower)', async () => {
  const t = harness.player({ position: 600, info: { mode: 'transcode', low_code: 'no_gpu', low_reason: NO_GPU },
    session: (r, i) => ({ ...answering(r, i), quality: low(r) ? 'low' : 'auto' }) });
  await t.open(); await t.answer(); await t.plays(0);
  assert.ok(!lowerItem(t).disabled, 'on offer');
});

// ---------- W4: the hover prefetch for a show

const SOURCE = fs.readFileSync(path.join(__dirname, '..', 'app', 'static', 'app.js'), 'utf8');
const between = (from, to) => {
  const at = SOURCE.indexOf(from);
  assert.ok(at >= 0, `app.js has ${from}`);
  const end = SOURCE.indexOf(to, at);
  assert.ok(end > at, `app.js has ${to} after ${from}`);
  return SOURCE.slice(at, end);
};
// The sandbox's show: two seasons of six episodes, all aired.
const show = { kind: 'series', id: 'tt9001', title: 'Sandbox Show', episodes: [] };
for (let s = 1; s <= 2; s++) for (let e = 1; e <= 6; e++) show.episodes.push({ season: s, episode: e, released: '2020-01-01' });
const copy = (id, s, e, position, played_at, duration = 180) => ({ media: { id, browser_playable: true, size: 1 },
  season: s, episodes: [e], position, duration, played_at, hidden: false });

function hover(local) {
  const calls = [], timers = [];
  const ctx = vm.createContext({ URLSearchParams, Promise, Map, Set, Date, state: {}, document: { hidden: false }, navigator: {},
    setTimeout: (fn) => { timers.push(fn); return timers.length; }, clearTimeout() {},
    api: async (url) => {
      calls.push(url);
      if (url.includes('/title/')) return show;
      if (url.includes('/availability/')) return local === null ? Promise.reject(new Error('down')) : { local, downloads: [], partial: true };
      return {};
    } });
  vm.runInContext(`${between('const responses =', '\nasync function api(')}
    ${between('const titleUrl =', 'const GENRES =')}
    ${between('function localFor(', '// "Resume" / "Stopped at"')}
    ${between('const RESUME_FROM = ', '\n')}
    ${between('function isResumable(', '// An episode row\'s watch state')}
    ${between('function primaryTarget(', '// The aired episode after')}`, ctx);
  const handlers = {};
  ctx.warmOnIntent({ isConnected: true, addEventListener: (name, fn) => { handlers[name] = fn; } }, { kind: 'series', id: 'tt9001' });
  const dwell = async () => {
    handlers.pointerenter({ type: 'pointerenter', pointerType: 'mouse' });
    timers.splice(0).forEach((fn) => fn());
    for (let i = 0; i < 8; i++) await new Promise(setImmediate);
  };
  return { calls, dwell, releases: () => calls.filter((u) => u.includes('/releases/')) };
}

test('W4. a show you\'re part-way through (S2 E2 on the NAS): a dwell on its card asks the release index nothing', async () => {
  const h = hover([copy(22, 2, 2, 54, 1000)]);
  await h.dwell();
  assert.deepEqual(h.releases(), [], 'before: releases/series/tt9001?season=1&episode=1&wait=0&prefetch=true');
  assert.ok(h.calls.includes('/api/entertainment/availability/series/tt9001?library=true'), h.calls.join(' '));
});

test('W4. S2 E2 watched, S2 E3 not on the NAS: the prefetch is for S2 E3, the episode the sheet\'s Get & play fetches', async () => {
  const h = hover([copy(22, 2, 2, 180, 1000)]);
  await h.dwell();
  assert.deepEqual(h.releases(), ['/api/entertainment/releases/series/tt9001?season=2&episode=3&wait=0&prefetch=true'], 'before: S1 E1');
  await h.dwell();
  assert.equal(h.calls.filter((u) => u.includes('/availability/')).length, 1, 'a second dwell within a minute asks the library nothing');
  assert.equal(h.releases().length, 1, 'nor the index (5 minutes, as before)');
});

test('W4. guard: a show you have nothing of is prefetched at S1 E1, as before; a library that fails prefetches nothing', async () => {
  const h = hover([]);
  await h.dwell();
  assert.deepEqual(h.releases(), ['/api/entertainment/releases/series/tt9001?season=1&episode=1&wait=0&prefetch=true']);
  const down = hover(null);
  await down.dwell();
  assert.deepEqual(down.releases(), [], 'speculative: the sheet asks for itself');
});
