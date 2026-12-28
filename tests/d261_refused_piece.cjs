'use strict';
// #261 (bugfinder; docs/STREAMING.md "#261: a refused piece"): the player asked a refused piece (422 without
// X-Clearstream-Quality: auto) again for ever. hls.js never retries a 4xx, so each refusal was a lost connection, a
// new session played up to the same piece, and the session that played reset the lost count: an endless loop.
// The real greedy feed and loader (app.js's greedy block, as d9_review_web.cjs) and the real openPlayer (the harness).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d261_refused_piece.cjs
// F  the feed: a refused piece is asked again (1 s, 2 s) while its loader waits; after 3 in a row the session ends
//    there as a 404, with the piece on the error; one that comes on the second ask plays; one fetched ahead moves on
// L  the loader marks the piece the feed gave up on (`refused`), with or without the answer's headers
// P  the player: the first session refused at a place reconnects; a later session refused at the same place stops on
//    the short card with Try again (no more sessions); refused elsewhere, it reconnects. Both the greedy feed and
//    hls.js's own loader.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const harness = require('./player_harness.js');

const SOURCE = fs.readFileSync(path.join(__dirname, '..', 'app', 'static', 'app.js'), 'utf8');
const headersOf = (map) => ({ get: (k) => map[k.toLowerCase()] ?? null });
const greedyBlock = SOURCE.slice(SOURCE.indexOf('const greedyKeys'), SOURCE.indexOf('// The player is a full-viewport dialog'));
function greedy() {
  const storage = new Map();
  const ctx = vm.createContext({
    localStorage: { getItem: (k) => storage.get(k) ?? null, setItem: (k, v) => storage.set(k, String(v)), removeItem: (k) => storage.delete(k) },
    URL, Response, AbortController, Promise, Math, JSON, Date, Set, Map, Error, Number,
    location: { href: 'https://nas.test/' }, navigator: { userAgent: 'test', storage: {} }, document: { addEventListener() {} },
    performance: { now: () => Date.now() }, setTimeout,
  });
  vm.runInContext(`${greedyBlock}; this.api = { greedyFeed, greedyLoader, FeedError, REFUSALS };`, ctx);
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
const answer = (status, headers = {}) => ({ ok: status < 300, status, headers: headersOf(headers),
  arrayBuffer: async () => new ArrayBuffer(8) });
const nameOf = (u) => u.split('?')[0].split('/').pop();
const settled = (promise) => { const s = { done: false }; promise.then((v) => Object.assign(s, { done: true, value: v }), (e) => Object.assign(s, { done: true, error: e })); return s; };
const turns = async (n = 30) => { for (let i = 0; i < n; i++) await new Promise(setImmediate); };

// A feed whose piece `bad` is refused `refusals` times (then answers), everything else answers.
function refusingFeed({ bad = 5, refusals = Infinity, options = {} } = {}) {
  const api = greedy();
  const { url, text } = playlist(20);
  const asked = [], waits = [], dead = [];
  let refused = 0;
  const feed = api.greedyFeed({ playlist: url, text, name: 'n', store: null,
    fetcher: async (u) => {
      const name = nameOf(u);
      asked.push(name);
      if (name === `seg${String(bad).padStart(5, '0')}.m4s` && refused < refusals) { refused += 1; return answer(422); }
      return answer(200);
    },
    onDead: (ex) => dead.push(ex), wait: (ms) => { waits.push(ms); return Promise.resolve(); }, ...options });
  return { api, feed, asked, waits, dead, segAsks: (i) => asked.filter((n) => n === `seg${String(i).padStart(5, '0')}.m4s`).length };
}

// ---------- F: the feed

test('F. a refused piece its loader waits for is asked 3 times (1 s, then 2 s apart), then the session ends there with the piece', async () => {
  const f = refusingFeed();
  assert.equal(f.api.REFUSALS, 3);
  f.feed.position(5);
  const got = settled(f.feed.get(5, 'media'));
  f.feed.start();
  await turns();
  assert.equal(f.segAsks(5), 3, `before: once, then a lost connection and a new session, for ever (${f.segAsks(5)})`);
  assert.deepEqual(f.waits.slice(0, 2), [1000, 2000]);
  assert.equal(got.done, true);
  assert.equal(got.error?.status, 422);
  assert.deepEqual({ ...got.error.piece }, { i: 5, start: 30, duration: 6 });
  assert.equal(f.dead.length, 1, 'the player hears it once (its onDead)');
  assert.equal(f.dead[0].piece.i, 5);
  await assert.rejects(f.feed.get(7, 'media'), (ex) => ex.status === 422, 'the session is over: later asks get its answer too');
  f.feed.destroy();
});

test('F. a refused piece that comes on the second ask plays; its loader never hears of the refusal', async () => {
  const f = refusingFeed({ refusals: 1 });
  f.feed.position(5);
  const got = settled(f.feed.get(5, 'media'));
  f.feed.start();
  await turns();
  assert.equal(f.segAsks(5), 2);
  assert.equal(got.done, true);
  assert.equal(got.error, undefined);
  assert.ok(got.value.byteLength > 0);
  assert.equal(f.dead.length, 0);
  f.feed.destroy();
});

test('F. the player\'s own rule (a place refused before) ends it at the first refusal', async () => {
  const pieces = [];
  const f = refusingFeed({ options: { refusedEnough: (piece, n) => { pieces.push({ ...piece, n }); return true; } } });
  f.feed.position(5);
  const got = settled(f.feed.get(5, 'media'));
  f.feed.start();
  await turns();
  assert.equal(f.segAsks(5), 1);
  assert.deepEqual(pieces, [{ i: 5, start: 30, duration: 6, n: 1 }]);
  assert.equal(got.error?.piece?.i, 5);
  assert.equal(f.dead.length, 1);
  f.feed.destroy();
});

test('F. a refused piece fetched ahead (no loader waits) moves on, as before, and a 422 with Quality: auto still ends it at once', async () => {
  const f = refusingFeed({ bad: 2 });
  f.feed.start();
  await turns();
  assert.equal(f.segAsks(2), 1, 'nobody waits for it: not asked again yet');
  assert.ok(f.segAsks(3) >= 1, 'the pump went on to the next piece');
  assert.equal(f.dead.length, 0);
  f.feed.destroy();
  const api = greedy();
  const { url, text } = playlist(20);
  const dead = [];
  const auto = api.greedyFeed({ playlist: url, text, name: 'n', store: null, wait: () => Promise.resolve(),
    fetcher: async () => answer(422, { 'x-clearstream-quality': 'auto' }), onDead: (ex) => dead.push(ex) });
  auto.start();
  await turns();
  assert.equal(dead.length, 1);
  assert.equal(dead[0].piece, undefined, 'the GPU\'s answer, not a refused piece');
  auto.destroy();
});

// ---------- L: the loader

test('L. the loader marks the piece the feed gave up on, with or without the answer\'s headers', async () => {
  const api = greedy();
  class Base { constructor() { this.stats = { loading: {} }; } abort() {} destroy() {} }
  const errors = [];
  for (const headers of [headersOf({}), null]) {
    const error = Object.assign(new api.FeedError('Fragment failed (422)', 422, headers), { piece: { i: 3, start: 18, duration: 6 } });
    const feed = { get: () => Promise.reject(error), release() {} };
    const Loader = api.greedyLoader(feed, Base);
    new Loader({}).load({ url: '/api/media/hls/abc/seg00003.m4s?playback_token=t' }, {},
      { onError: (e, context, details) => errors.push({ code: e.code, details }) });
  }
  await turns(3);
  for (const e of errors) {
    assert.equal(e.code, 422);
    assert.equal(e.details?.refused?.i, 3);
    assert.equal(e.details.getResponseHeader('retry-after'), null);
  }
});

// ---------- P: the player

const SPOT = 600;
const vodSession = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8?playback_token=t${i}`, start: 0, timeline: 'vod' });
const refusedFrag = async (t, start, duration = 6) => {
  t.client().raise({ type: 'networkError', details: 'fragLoadError', fatal: true, frag: { start, duration },
    response: { code: 422, text: '' }, error: new Error('fragLoadError') });
  await t.flush();
};
const SHORT_CARD = { title: 'Your library stopped sending the film' };
// A refusal ends the outage's tries in steps: the session's /stats still answers, so hls.js asks it again first
// (resumeOrLoad); refused again, the next try is a new session. Refused until one starts (or a card), at most 4 times.
const refuseToNewSession = async (t, start) => {
  const n = t.requests.length;
  let tries = 0;
  while (tries < 4 && t.requests.length === n && !t.card()) {
    tries++;
    await refusedFrag(t, start);
    for (let s = 0; s < 40 && t.requests.length === n && !t.card(); s++) await t.advance(250);
  }
  return tries;
};

test('P. hls.js\'s own loader: refused at 11:00 → a new session; refused there again → the short card with Try again, no more sessions', async () => {
  const t = harness.player({ position: SPOT, session: vodSession });
  await t.open(); await t.answer(); await t.plays(SPOT);
  await refuseToNewSession(t, 660);
  assert.equal(t.requests.length, 2, 'the first session refused: a new session there, as before');
  assert.ok(!t.card());
  await t.plays(652); // the new session plays up to the place
  await refusedFrag(t, 660);
  const card = t.card();
  assert.equal(card?.title, SHORT_CARD.title, 'before: "Reconnecting…" and a third session, for ever');
  assert.ok(card.buttons.includes('Try again'), card.buttons.join(', '));
  await t.advance(60000);
  assert.equal(t.requests.length, 2, 'no more sessions');
});

test('P. hls.js\'s own loader: a later session refused at another place reconnects (only the same place stops)', async () => {
  const t = harness.player({ position: SPOT, session: vodSession });
  await t.open(); await t.answer(); await t.plays(SPOT);
  await refuseToNewSession(t, 660);
  await t.plays(700);
  await refuseToNewSession(t, 900);
  assert.ok(!t.card());
  assert.equal(t.requests.length, 3);
});

// The greedy feed (the iPhone app): its options per session (refusedEnough, onDead). REFUSALS lives outside the
// player's slice of app.js, so the harness gets it as the feed's other names (greedyFeed).
async function greedyPlayer() {
  const feeds = [];
  const t = harness.player({ apple: true, position: SPOT, session: vodSession,
    context: { REFUSALS: 3, greedyWanted: () => true, greedyFeed: (opts) => { feeds.push(opts);
      return { name: `clearstream-frag:${feeds.length}`, stored: 0, complete: false, position() {}, start() {}, destroy() {}, hold() {}, ranges: () => [] }; } } });
  t.ctx.window.ManagedMediaSource = class {};
  await t.open(); await t.answer(); await t.plays(SPOT);
  return Object.assign(t, { feeds });
}
const refusedError = (start, duration = 6) => Object.assign(new Error('Fragment failed (422)'),
  { status: 422, headers: headersOf({}), piece: { i: Math.round(start / 6), start, duration } });

test('P. the greedy feed: 3 refusals end the first session (a new one there); the same place refused in it stops at once on the short card', async () => {
  const t = await greedyPlayer();
  const first = t.feeds[0];
  assert.equal(first.refusedEnough({ i: 110, start: 660, duration: 6 }, 2), false);
  assert.equal(first.refusedEnough({ i: 110, start: 660, duration: 6 }, 3), true);
  first.onDead(refusedError(660));
  await t.flush();
  await t.advance(20000);
  assert.equal(t.requests.length, 2, 'a new session there');
  assert.ok(!t.card());
  await t.plays(652);
  const second = t.feeds.at(-1);
  assert.notEqual(second, first);
  assert.equal(second.refusedEnough({ i: 110, start: 660, duration: 6 }, 1), true, 'the same place: given up on at its first refusal');
  assert.equal(second.refusedEnough({ i: 150, start: 900, duration: 6 }, 1), false, 'another place keeps its 3');
  second.onDead(refusedError(660));
  await t.flush();
  assert.equal(t.card()?.title, SHORT_CARD.title);
  assert.ok(t.card().buttons.includes('Try again'));
  await t.advance(60000);
  assert.equal(t.requests.length, 2, 'no more sessions');
});
