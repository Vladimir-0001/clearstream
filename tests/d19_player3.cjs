'use strict';
// Day 19, player 3 (docs/IOS-PLAYBACK.md "Day 19: player 3"). The real openPlayer in the shared harness
// (tests/player_harness.js) on the virtual clock: desktop hls.js on event HLS, as the user team's ra-chrome and
// rc2-chrome runs.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d19_player3.cjs
// G1  U19-1: a deploy's restart while the film plays: the first plain 404 asks the session's /stats once; gone, the
//     film is picked up where it is while its buffer plays on (no freeze, no "Nothing is arriving…", no
//     "Reconnecting…"), with true words; running, nothing changes; the saved points stay the frame (the family's path)
// N3  U19-6: a stop at the buffer's end while the next part arrives on a link that keeps up says so (with its share)
// G2  U19-2: back on a tab whose session ended meanwhile, Play pressed during the reconnect's wait: the reconnect is
//     kept (before: dropped, the buffer played out and the picture froze on the gone session)
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const PICK_UP = 'Playback stopped. Picking it up again where you are…';
const QUIET = /Lost the connection|Nothing is arriving/; // the quiet-link words (day 32: the sentence and its facts)
const warm = (r) => /[?&]warm=true(&|$)/.test(r.path);

// An event playlist of `seconds` written in 2 s fragments (tests/d13_player.cjs's).
const eventList = (seconds) => ['#EXTM3U', '#EXT-X-VERSION:7', '#EXT-X-PLAYLIST-TYPE:EVENT', '#EXT-X-MAP:URI="init.mp4"',
  ...Array.from({ length: Math.floor(seconds / 2) }, (_, i) => `#EXTINF:2.000000,\nseg${String(i).padStart(5, '0')}.m4s`), ''].join('\n');

const fireDoc = async (t, name) => { for (const fn of t.docListeners.get(name) || []) fn({}); await t.flush(); };
const hide = async (t) => { t.document.hidden = true; t.document.visibilityState = 'hidden'; await fireDoc(t, 'visibilitychange'); };
const show = async (t) => { t.document.hidden = false; t.document.visibilityState = 'visible'; await fireDoc(t, 'visibilitychange'); };

// A copied film (remux, event HLS, desktop hls.js) playing at 6:43 with 30 s buffered. `t.gone`: sessions the NAS no
// longer knows (their playlist and /stats answer 404, as after a restart). `t.notes`: every status line shown.
async function playing({ intervals = () => false } = {}) {
  const t = harness.player({ position: 400, info: { mode: 'remux' }, intervals, watchdog: false,
    session: (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: t.start(r), timeline: 'event' }) });
  t.gone = new Set();
  t.asked = [];
  t.ctx.fetch = async (url) => {
    t.asked.push(String(url));
    const m = /\/hls\/(s\d+)\/(index\.m3u8|stats)/.exec(url);
    const status = m && t.gone.has(m[1]) ? 404 : 200;
    return { ok: status === 200, status, headers: { get: () => null }, text: async () => (m?.[2] === 'index.m3u8' ? eventList(600) : '{}'),
      json: async () => ({}) };
  };
  const api = t.ctx.api;
  t.saves = [];
  t.deletes = [];
  t.ctx.api = (url, opts = {}) => {
    if (opts.method === 'PUT' && /^\/api\/playback\//.test(url)) t.saves.push({ at: t.now(), ...(opts.json ?? {}) });
    if (opts.method === 'DELETE') t.deletes.push(url);
    return api(url, opts);
  };
  await t.open(); await t.answer();
  const v = t.video();
  Object.assign(v, { videoWidth: 1920, videoHeight: 1080, readyState: 4, seeking: false });
  await t.plays(3);
  v.buffered = { length: 1, start: () => 0, end: () => 33 };
  t.first = t.client();
  t.notes = [];
  t.look = () => { if (t.notes.at(-1) !== t.note()) t.notes.push(t.note()); };
  return t;
}
// hls.js's error for a gone session's fragment (non-fatal: it retries) or playlist (`fatal`).
const gone404 = (t, { fatal = false, frag = { start: 34, duration: 2, sn: 17 } } = {}) => {
  t.first.raise({ type: t.Hls.ErrorTypes.NETWORK_ERROR, details: frag ? 'fragLoadError' : 'levelLoadError', fatal, frag: frag ?? undefined,
    response: { code: 404, text: 'Not Found' } });
  return t.flush();
};
// The film plays on from its buffer for `seconds` (the element fires no `playing`: only its clock moves).
const playOn = async (t, seconds, step = 250) => {
  const v = t.video();
  for (let ms = 0; ms < seconds * 1000; ms += step) {
    if (t.video() !== v || v.paused) break;
    v.currentTime += step / 1000; v.emit('timeupdate');
    await t.advance(step);
    t.look();
  }
};
const statsAsks = (t, s = 's0') => t.asked.filter((u) => new RegExp(`/hls/${s}/stats`).test(u)).length;

// ---------- G1: U19-1, a restart under a playing film

test('G1. a fragment 404 after a restart: /stats asked once, then the film is picked up where it is while its buffer plays on, with true words (before: hls.js retried for ~40 s, then a 19 s freeze)', async () => {
  const t = await playing();
  const v = t.video();
  await playOn(t, 2); // 405.0
  t.gone.add('s0');
  await gone404(t);
  assert.equal(statsAsks(t), 1, 'the session asked once');
  assert.equal(t.requests.length, 2, `a new session asked at once: ${t.requests.map((r) => r.path)}`);
  assert.ok(warm(t.requests[1]), 'as a switch: the film plays on meanwhile');
  assert.ok(Math.abs(t.start(t.requests[1]) - 405) < 0.3, `at the frame: ${t.requests[1].path}`);
  assert.equal(t.first.destroyed, false, 'the playing stream is not thrown away');
  assert.equal(v.paused, false);
  assert.equal(t.note(), PICK_UP, 'and it says what is happening');
  await t.answer();
  await playOn(t, 1);
  assert.equal(t.first.destroyed, true, 'switched to the new session');
  assert.equal(t.requests.length, 2, 'no second ask');
  assert.deepEqual(t.deletes, [], 'no DELETE for a session the NAS already forgot');
  const here = t.start(t.requests[1]) + t.client().config.startPosition;
  assert.ok(here >= 405 && here < 407, `from where the film is, never back: ${here}`);
  await t.plays(t.client().config.startPosition + 0.1);
  t.look();
  assert.equal(t.note(), '');
  assert.ok(!t.notes.some((n) => QUIET.test(n.all) || /Reconnecting/.test(n.all)), `never blamed the connection: ${JSON.stringify(t.notes)}`);
});

test('G1. the gone session\'s fatal playlist 404 during the pick-up: no "Reconnecting…", no second session, its loading stops; the buffer plays on', async () => {
  const t = await playing();
  await playOn(t, 1);
  t.gone.add('s0');
  const holds = t.holdFetch(/\/hls\/s1\/index\.m3u8/); // the new session's playlist not in yet
  await gone404(t);
  await t.answer();
  await gone404(t, { fatal: true, frag: null });
  assert.equal(t.first.loads.stopped, true, 'the gone session is asked nothing more');
  await playOn(t, 3);
  assert.equal(t.requests.length, 2, `one new session: ${t.requests.map((r) => r.path)}`);
  assert.equal(t.note(), PICK_UP);
  assert.equal(t.video().paused, false, 'the film plays on from its buffer');
  holds.release(); holds.stop();
  await playOn(t, 1);
  assert.equal(t.first.destroyed, true, 'switched once the new session holds the spot');
  assert.ok(!t.notes.some((n) => QUIET.test(n.all) || /Reconnecting/.test(n.all)), JSON.stringify(t.notes));
});

test('G1. the fatal 404 first, /stats still on its way: the buffer plays first (day 18), then the pick-up, one session', async () => {
  const t = await playing();
  await playOn(t, 1);
  t.gone.add('s0');
  const stats = t.holdFetch(/\/hls\/s0\/stats/);
  await gone404(t, { fatal: true, frag: null });
  await playOn(t, 1);
  assert.equal(t.requests.length, 1, 'nothing asked while /stats is out and the buffer plays');
  assert.doesNotMatch(t.note(), /Reconnecting/);
  stats.release(); stats.stop();
  await t.flush();
  assert.equal(t.requests.length, 2, 'gone: picked up');
  assert.ok(warm(t.requests[1]));
  assert.equal(t.note(), PICK_UP);
  await t.answer(); await playOn(t, 1);
  assert.equal(t.first.destroyed, true);
  await playOn(t, 30);
  assert.equal(t.requests.length, 2, `no reconnect after the buffer: ${t.requests.map((r) => r.path)}`);
  assert.ok(!t.notes.some((n) => QUIET.test(n.all) || /Reconnecting/.test(n.all)), JSON.stringify(t.notes));
});

test('G1. a 404 while the session still runs (/stats 200): nothing changes, and it is asked once per session', async () => {
  const t = await playing();
  await playOn(t, 1);
  await gone404(t);
  await gone404(t);
  await playOn(t, 2);
  assert.equal(statsAsks(t), 1, 'asked once');
  assert.equal(t.requests.length, 1, 'no new session');
  assert.equal(t.first.destroyed, false);
  assert.equal(t.note(), '');
});

test('G1. the family\'s path: every point saved through the pick-up is the frame on screen, never ahead or back', async () => {
  const t = await playing();
  await playOn(t, 4);
  t.gone.add('s0');
  await gone404(t);
  await t.answer();
  await playOn(t, 1);
  const s1 = t.start(t.requests[1]);
  await t.plays(t.client().config.startPosition + 0.05);
  for (let i = 0; i < 24; i++) { t.video().currentTime += 0.5; t.video().emit('timeupdate'); await t.advance(500); }
  const frame = s1 + t.video().currentTime;
  const saved = t.saves.map((s) => s.position).filter((x) => typeof x === 'number');
  assert.ok(saved.length >= 2, `saves: ${saved}`);
  assert.ok(saved.every((x, i) => i === 0 || x >= saved[i - 1] - 0.01), `never back: ${saved}`);
  assert.ok(saved.every((x) => x <= frame + 0.01), `never ahead of the frame (${frame}): ${saved}`);
});

test('G1. with under 3 s buffered, a gone session reconnects at once (the reload with its refill wait), not after hls.js\'s retries', async () => {
  const t = await playing();
  const v = t.video();
  v.buffered = { length: 1, start: () => 0, end: () => 4.5 }; // 1.5 s ahead of 3.0
  t.gone.add('s0');
  await gone404(t);
  assert.equal(t.note(), 'Reconnecting…');
  await t.advance(1100, { answer: false });
  assert.equal(t.requests.length, 2, `reconnected: ${t.requests.map((r) => r.path)}`);
  assert.ok(!warm(t.requests[1]), 'a plain reload: too little to switch under');
  assert.ok(Math.abs(t.start(t.requests[1]) - 403) < 0.1, t.requests[1].path);
  assert.deepEqual(t.deletes, []);
});

test('G1. before the first frame a 404 keeps its rule (a failed start), and nothing is asked', async () => {
  const t = harness.player({ position: 400, info: { mode: 'remux' } });
  const asked = [];
  t.ctx.fetch = async (url) => {
    asked.push(url);
    const status = /stats/.test(url) ? 404 : 200;
    return { ok: status === 200, status, headers: { get: () => null }, text: async () => eventList(600) };
  };
  await t.open(); await t.answer();
  t.client().raise({ type: t.Hls.ErrorTypes.NETWORK_ERROR, details: 'fragLoadError', fatal: false, frag: { start: 0, duration: 2 }, response: { code: 404 } });
  await t.flush();
  assert.deepEqual(asked.filter((u) => /stats/.test(u)), []);
  assert.equal(t.requests.length, 1);
});

// ---------- N3: U19-6, a stop at the buffer's end while the next part arrives on a link that keeps up

// Playing at 6:43 with `ahead` s buffered; the next 6 s part (525 KB) is asked for and comes at `kbps`. The element
// plays what it has, waits at the buffer's end, and plays again once the part lands. Returns the status lines.
async function nextPart({ kbps = 900, ahead = 1.2, pauseAt = null } = {}) {
  const t = await playing({ intervals: (fn, ms) => ms === 1000 });
  const v = t.video();
  let end = 3 + ahead;
  v.buffered = { length: 1, start: () => 0, end: () => end };
  const part = t.fragment({ start: end, duration: 6, bytes: 525_000, kbps, headersMs: 100 });
  const notes = [];
  for (let ms = 0; ms < 12_000; ms += 250) {
    if (pauseAt !== null && ms === pauseAt) { v.paused = true; v.emit('pause'); }
    if (part.state === 'loaded' && end < 3 + ahead + 6) { end += 6; if (!v.paused) { v.readyState = 4; v.emit('playing'); } }
    if (!v.paused && v.currentTime + 0.25 <= end) { v.currentTime += 0.25; v.emit('timeupdate'); }
    else if (!v.paused && v.readyState !== 2) { v.readyState = 2; v.emit('waiting'); }
    await t.advance(250);
    if (notes.at(-1)?.note !== t.note()) notes.push({ s: ms / 1000, note: t.note() });
  }
  return { t, notes, part };
}
const NEXT = /^Loading the next part… (\d+) % of it is in\.$/;

test('N3. a stop at the buffer\'s end while the next part arrives on a link that keeps up says so, with a share that only goes up, and goes when it plays (before: no words for 3.6–4.0 s)', async () => {
  const { notes, part } = await nextPart();
  assert.equal(part.state, 'loaded');
  const said = notes.filter((n) => NEXT.test(n.note));
  assert.ok(said.length >= 1, `said while it waited: ${JSON.stringify(notes)}`);
  assert.ok(said[0].s <= 1.2 + 2.6, `within ~2.5 s of the stop (1.2 s in): ${said[0].s}`);
  const shares = said.map((n) => +NEXT.exec(n.note)[1]);
  assert.ok(shares.every((x, i) => i === 0 || x >= shares[i - 1]) && shares.every((x) => x <= 99), `shares: ${shares}`);
  assert.equal(notes.at(-1).note, '', 'gone once the part is in and the film plays');
});

test('N3. guards: a paused film says nothing of it, and a link measured slow keeps its own words (never "Loading the next part")', async () => {
  const paused = await nextPart({ pauseAt: 2000 });
  assert.ok(!paused.notes.slice(1).some((n) => /next part/.test(n.note) && n.s > 2.25), JSON.stringify(paused.notes));
  const slow = await nextPart({ kbps: 300 }); // 525 KB of 6 s film at 300 kbit/s: 14 s, measured slow once past 6 s
  assert.ok(!slow.notes.some((n) => /next part/.test(n.note) && n.s > 7.5), `measured slow: its words, not these: ${JSON.stringify(slow.notes)}`);
});

// ---------- H4: U19-4, the hold's count on 6 s parts

const HOLD = /Building up (\d+) s so it stops less often: (\d+) s ready\./, SHARE = /The next part is (\d+) % in\./; // day 32: the count is visible, the part on its way behind Details

test('H4. a slow hold on 6 s parts at 350 kbit/s: the part on its way is said with the count, so the words never stand still for long, and its share only goes up within a part (before: "5 s ready" for ~12 s)', async () => {
  const t = await playing({ intervals: (fn, ms) => ms === 1000 });
  t.video().buffered = { length: 1, start: () => 0, end: () => 3 };
  const run = await t.slowLink({ kbps: 350, bytes: 510_000, duration: 6, seconds: 120 });
  const held = run.notes.map((n, i) => ({ ...n, until: run.notes[i + 1]?.s ?? run.seconds, m: HOLD.exec(n.note), share: SHARE.exec(n.note)?.[1] })).filter((n) => n.m);
  assert.ok(held.length >= 3, `a hold came: ${JSON.stringify(run.notes.map((n) => n.note))}`);
  const longest = Math.max(...held.map((n) => n.until - n.s));
  assert.ok(longest <= 2.5, `the hold's words stood still at most ${longest} s: ${JSON.stringify(held.map((n) => [n.s, n.m[2], n.share]))}`);
  assert.ok(held.some((n) => n.share !== undefined), 'the part on its way is said');
  for (let i = 1; i < held.length; i++) {
    const [a, b] = [held[i - 1], held[i]];
    if (a.m[2] === b.m[2] && a.share !== undefined && b.share !== undefined && b.s - a.until < 0.01) {
      assert.ok(+b.share >= +a.share, `never down within a part: ${a.share} → ${b.share} at ${b.s} s`);
    }
  }
  assert.ok(held.every((n) => +n.share <= 99 || n.share === undefined));
});

// ---------- G2: U19-2, Play during the reconnect's wait after the session ended

test('G2. back on a tab whose session ended while it was away, Play inside the wait: the reconnect goes on, under the playing film (before: dropped, then a freeze on the gone session)', async () => {
  const t = await playing();
  const v = t.video();
  await playOn(t, 2);
  v.paused = true; v.emit('pause'); await t.flush();
  await hide(t);
  t.gone.add('s0'); // the deploy's restart, or the reaper, while away
  await t.advance(100_000, { answer: false });
  const before = t.requests.length;
  await show(t); // the return's probe: 404, a reconnect waits
  assert.equal(t.requests.length, before, 'the wait first');
  await t.advance(260, { answer: false });
  v.paused = false; v.emit('play'); v.emit('playing'); await t.flush(); // Play 0.26 s after the return: the buffer plays
  await playOn(t, 1.5);
  assert.equal(t.requests.length, before + 1, `the reconnect was kept: ${t.requests.map((r) => r.path)}`);
  const r = t.requests.at(-1);
  assert.ok(warm(r), 'under the playing film');
  assert.ok(t.start(r) >= 405 && t.start(r) < 407.5, `where the film got to: ${r.path}`);
  assert.equal(t.note(), PICK_UP);
  await t.answer(); await playOn(t, 1);
  assert.equal(t.first.destroyed, true, 'on the new session');
  assert.deepEqual(t.deletes, []);
});

test('G2. the same, with under 3 s buffered: Play inside the wait still reconnects (a plain reload where the film got to)', async () => {
  const t = await playing();
  const v = t.video();
  await playOn(t, 2);
  v.buffered = { length: 1, start: () => 0, end: () => 6.5 };
  v.paused = true; v.emit('pause'); await t.flush();
  await hide(t);
  t.gone.add('s0');
  await t.advance(100_000, { answer: false });
  const before = t.requests.length;
  await show(t);
  await t.advance(260, { answer: false });
  v.paused = false; v.emit('play'); v.emit('playing'); await t.flush();
  await playOn(t, 1);
  assert.equal(t.requests.length, before + 1, `the reconnect was kept: ${t.requests.map((r) => r.path)}`);
  const r = t.requests.at(-1);
  assert.ok(!warm(r));
  assert.ok(t.start(r) >= 405 && t.start(r) < 406.5, `where the film got to: ${r.path}`);
});

test('G2. the same return with Play after the reconnect: the paused reload, held paused at the frame, as before', async () => {
  const t = await playing();
  const v = t.video();
  await playOn(t, 2);
  v.paused = true; v.emit('pause'); await t.flush();
  await hide(t);
  t.gone.add('s0');
  await t.advance(100_000, { answer: false });
  const before = t.requests.length;
  await show(t);
  await t.advance(1500, { answer: false });
  assert.equal(t.requests.length, before + 1, 'reconnected while paused');
  const r = t.requests.at(-1);
  assert.ok(!warm(r), 'a plain reload (nothing plays to switch under)');
  assert.ok(Math.abs(t.start(r) - 405) < 0.1, r.path);
  await t.answer();
  assert.equal(t.video().paused, true, 'held paused');
});

// ---------- Day 19 review fixes (docs/IOS-PLAYBACK.md "Day 19: review fixes")

test('R2. one gone session, one pick-up: Pause, the fatal 404 (a reconnect waits), Play, then /stats says gone (goneAsk picks it up): the reconnect\'s wait ends without a second pick-up (before: two new sessions, the first ended at once)', async () => {
  for (const fragFirst of [false, true]) {
    const t = await playing();
    const v = t.video();
    await playOn(t, 1);
    t.gone.add('s0');
    const stats = t.holdFetch(/\/hls\/s0\/stats/);
    if (fragFirst) await gone404(t); // a fragment's 404 first: /stats asked (held)
    v.paused = true; v.emit('pause'); await t.flush();
    await gone404(t, { fatal: true, frag: null }); // paused: no playing on, the reconnect waits 1 s
    t.look();
    await t.advance(200, { answer: false });
    v.paused = false; v.emit('play'); v.emit('playing'); await t.flush();
    v.currentTime += 0.25; v.emit('timeupdate'); await t.advance(250, { answer: false });
    stats.release(); stats.stop(); await t.flush(); t.look(); // gone: picked up
    for (let ms = 0; ms < 2000; ms += 250) { v.currentTime += 0.25; v.emit('timeupdate'); await t.advance(250, { answer: false }); t.look(); }
    assert.equal(t.requests.length, 2, `one new session (${fragFirst ? 'fragment' : 'playlist'} 404 first): ${t.requests.map((r) => r.path)}`);
    assert.ok(warm(t.requests[1]), 'under the playing film');
    assert.equal(t.note(), PICK_UP);
    await t.answer(); await playOn(t, 1);
    assert.equal(t.first.destroyed, true, 'switched to it');
    assert.deepEqual(t.deletes, [], 'nothing started and ended for nothing');
    await playOn(t, 20);
    assert.equal(t.requests.length, 2, 'and nothing after');
    assert.ok(!t.notes.slice(1).some((n) => QUIET.test(n.all)), JSON.stringify(t.notes));
  }
});

// A long part (30 s of film, 2.8 MB) asked for at the buffer's end and arriving at `kbps` (900 keeps up with its
// 747 kbit/s need, so the link is never measured slow; in ~25 s), `stallAt`: its bytes stop there. The stop lasts past
// the watchdog's 15 s. Returns the status lines, each with when it showed.
async function longPart({ kbps = 900, stallAt = null, seconds = 32 } = {}) {
  const t = await playing({ intervals: (fn, ms) => ms === 1000 });
  const v = t.video();
  let end = 4.2;
  v.buffered = { length: 1, start: () => 0, end: () => end };
  const part = t.fragment({ start: end, duration: 30, bytes: 2_800_000, kbps, headersMs: 100, stallAt });
  const notes = [];
  for (let ms = 0; ms < seconds * 1000; ms += 250) {
    if (part.state === 'loaded' && end < 34.2) { end += 30; v.readyState = 4; v.emit('playing'); }
    if (v.currentTime + 0.25 <= end) { v.currentTime += 0.25; v.emit('timeupdate'); }
    else if (v.readyState !== 2) { v.readyState = 2; v.emit('waiting'); }
    await t.advance(250, { answer: false });
    if (notes.at(-1)?.note !== t.note()) notes.push({ s: (ms + 250) / 1000, note: t.note() });
  }
  return { t, notes, part };
}

test('R3. a stop past 15 s while the next part still arrives: "Loading the next part… N %" goes on counting, one step a second (before: frozen 4 s at the 15 s look, 67 → 83 %), and still goes once its bytes stop', async () => {
  const { notes, part } = await longPart();
  assert.equal(part.state, 'loaded');
  const said = notes.filter((n) => NEXT.test(n.note)).map((n) => ({ ...n, share: +NEXT.exec(n.note)[1] }));
  const late = said.filter((n) => n.s > 1.2 + 18);
  assert.ok(late.length >= 3, `still counting after 15 s of the stop: ${JSON.stringify(said.map((n) => [n.s, n.share]))}`);
  const stood = Math.max(...said.map((n, i) => (said[i + 1]?.s ?? n.s) - n.s));
  assert.ok(stood <= 2.5, `the words never stood still for long while its bytes came: ${stood} s`);
  assert.ok(Math.max(...said.map((n) => n.share)) >= 90, 'up to near the whole part');
  assert.ok(said.every((n, i) => i === 0 || n.share >= said[i - 1].share), 'never down');
  assert.equal(notes.at(-1).note, '', 'gone once it plays');

  const dead = await longPart({ stallAt: 2_300_000 }); // the bytes stop ~20 s into the stop
  const last = dead.notes.at(-1);
  assert.doesNotMatch(last.note, /next part/, `no part claimed on its way once nothing arrives: ${JSON.stringify(dead.notes)}`);
});
