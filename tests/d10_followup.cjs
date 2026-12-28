'use strict';
// Day 10, player follow-up team (docs/IOS-PLAYBACK.md "Day 10 follow-up: Next without a copy, coming back, the
// step-down, seek saves"). The real pressPlay (its own vm context, as tests/press_play.cjs) and the real openPlayer in
// the shared harness (tests/player_harness.js).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d10_followup.cjs
// F1  U10-1: Next to an episode that isn't on the NAS looks for a copy, starts it and plays it (it stopped at "Asking
//     your sources for a copy…" for good); with no copy it says so; a press whose player closed first still does nothing
// F2  U10-2: an event session that ended while the page was away (the paused player's overdue probe): the leave's
//     words, never "Reconnecting…", and a new session at the same spot, paused
// F3  U10-3: one stall episode, one line (the slow words stay through the 2 s plays between stops, without "Waiting
//     for more…"); a late tick no longer holds the step down for a minute; never "The film stopped arriving here"
//     just after a fragment landed
// F4  U10-6: a seek outside the buffer saves its target at once (playing or paused), not 15 s later
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { clockLimit } = require('./virtual_clock.js');
const harness = require('./player_harness.js');

const SOURCE = fs.readFileSync(path.join(__dirname, '..', 'app', 'static', 'app.js'), 'utf8');

// ---------- F1: Next without a copy (pressPlay with the player's guard)

const PRESS = SOURCE.slice(SOURCE.indexOf('// ---------- press play ----------'), SOURCE.indexOf('\nfunction renderTitle('));
const node = (tag = 'div', props = {}, ...children) => ({
  tag, props, children, textContent: '', handlers: {}, classList: { add() {}, remove() {} },
  replaceChildren(...c) { this.children = c; }, addEventListener(name, fn) { this.handlers[name] = fn; },
  showModal() { this.open = true; }, close() { this.open = false; this.handlers.close?.(); }, remove() {},
});
const text = (n) => (typeof n === 'string' ? n : n ? [n.textContent || '', ...(n.children ?? []).map(text)].join('') : '');

// The player's Next (playNext): the player is open with its own token; pressPlay gets `guard`, the old player's check.
function nextPress({ releases, ready = { id: 42 } }) {
  const calls = [], played = [];
  let clock = 0;
  const later = clockLimit();
  const dialog = { open: true, showModal() { this.open = true; }, close() { this.open = false; } };
  const slot = node();
  const nodes = { '#player-dialog': dialog, '#player-title': node(), '#player-sub': node(), '#player-slot': slot, '#player-note': node() };
  const title = { kind: 'series', id: 'tt8100001', title: 'Mr Halfway', episodes: [{ season: 1, episode: 4, title: 'In Good Faith' }] };
  const sheet = { key: 'series/tt8100001', title, avail: { local: [], downloads: [] }, tracked: new Set() };
  const oldToken = {};
  const state = { username: 'ana', sheet, playerToken: oldToken, player: { destroy() { calls.push('destroy old player'); } } };
  const context = vm.createContext({
    state, URLSearchParams, navigator: {}, toast() {}, console: { warn() {} },
    presentPlayer: (d) => d.showModal(),
    document: { hidden: false, body: { append: (d) => { Promise.resolve().then(() => d.children[0].handlers.submit({ preventDefault() {} })); } } },
    Date: { now: () => clock },
    setTimeout: (fn, ms) => { clock += ms; later(fn, clock); return 0; },
    localStorage: { getItem: () => null, setItem() {} },
    responses: new Map(),
    releaseUrl: () => '/api/entertainment/releases/series/tt8100001?season=1&episode=4',
    epShort: (s, e) => `S${s} E${e}`, fmtSpeed: (n) => `${n} B/s`, fmtBytes: (n) => `${n} B`,
    h: node, icon: () => node(), $: (sel) => nodes[sel] ?? null, stopCardPreview() {}, preloadPlayerEngine() {},
    openPlayer: (item) => { played.push(item.id); },
    localFor: (avail) => avail?.local[0] ?? null,
    downloadFor: (avail) => avail?.downloads[0] ?? null,
    // The copy's opening is here once it was added.
    refreshAvailability: async (s) => {
      const added = calls.some((c) => c.startsWith('POST /api/torrents/from-result'));
      s.avail = { local: [], downloads: added ? [{ hash: 'a'.repeat(40), phase: 'downloading', progress: 0.05,
        season: 1, seasons: [1], episodes: [4], stream: { ready: true, media: ready } }] : [] };
    },
    api: async (url, opts = {}) => {
      calls.push(`${opts.method ?? 'GET'} ${url}`);
      if (url.includes('/releases/')) return releases;
      if (url === '/api/torrents/from-result') return { info_hash: 'a'.repeat(40) };
      return null;
    },
  });
  vm.runInContext(PRESS, context);
  const guard = () => state.playerToken === oldToken && dialog.open; // playNext's
  return { context, calls, played, sheet, dialog, state, guard, slot };
}
const release = (t) => ({ title: t, provider: 'catalog_index', torrent_url: `tok-${t}`, availability: { level: 'good' } });

test('F1. Next to S1 E4 (not on the NAS): the release lookup, one copy added, and it plays (before: stuck asking)', async () => {
  const t = nextPress({ releases: { complete: true, sources: 1, choices: [{ recommended: true, release: release('S01E04'), alternates: [] }] } });
  await t.context.pressPlay(t.sheet, { season: 1, episode: 4 }, null, undefined, t.guard);
  assert.ok(t.calls.some((c) => c.includes('/api/entertainment/releases/')), `the lookup went out (calls: ${t.calls.join(' | ')})`);
  assert.equal(t.calls.filter((c) => c.startsWith('POST /api/torrents/from-result')).length, 1, 'one copy started');
  assert.deepEqual(t.played, [42], 'and it plays');
});

test('F1. Next to an episode no source has: honest words, never the endless "Asking your sources for a copy…"', async () => {
  const t = nextPress({ releases: { complete: true, sources: 1, choices: [] } });
  await t.context.pressPlay(t.sheet, { season: 2, episode: 4 }, null, undefined, t.guard);
  const shown = text(t.slot);
  // Texts pass (batch 6): one short line, the rest behind "Details".
  assert.equal(shown, 'Not available right now.DetailsNone of your sources can supply this one right now. Try again later.');
  assert.doesNotMatch(shown, /Asking your sources/);
  assert.deepEqual(t.played, []);
});

test('F1. guard kept: a Next whose player was closed before the press took over does nothing', async () => {
  const t = nextPress({ releases: { complete: true, sources: 1, choices: [{ recommended: true, release: release('S01E04'), alternates: [] }] } });
  t.dialog.open = false; // the viewer closed the player while the show's availability was asked
  await t.context.pressPlay(t.sheet, { season: 1, episode: 4 }, null, undefined, t.guard);
  assert.deepEqual(t.calls, [], 'no lookup, no copy');
  assert.deepEqual(t.played, []);
});

// ---------- F2: back after an event session ended while away

const SPOT = 600;
const fireDoc = async (t, name) => { for (const fn of t.docListeners.get(name) || []) fn({}); await t.flush(); };
const hide = async (t) => { t.document.hidden = true; t.document.visibilityState = 'hidden'; await fireDoc(t, 'visibilitychange'); };
const show = async (t) => { t.document.hidden = false; t.document.visibilityState = 'visible'; await fireDoc(t, 'visibilitychange'); };
const pauses = async (t) => { const v = t.video(); v.paused = true; v.emit('pause'); await t.flush(); };

test('F2. paused, away, the overdue probe finds the event session gone: "Loading this part again…", not "Reconnecting…"', async () => {
  // ut10/away-phone2.txt: the probe's 404 came while the page was still away; back, "Reconnecting…" showed.
  let gone = false;
  const t = harness.player({ position: SPOT, intervals: (fn) => fn.toString().includes('probeSession'),
    playlist: (url) => (gone && url.includes('/s0/') ? { ok: false, status: 404 } : { ok: true, status: 200 }) });
  await t.open(); await t.answer(); await t.plays(18);
  await pauses(t);
  await hide(t);
  gone = true; // the NAS's 75 s rule ended it
  await t.advance(31_000, { answer: false }); // the 30 s probe, out of sight
  assert.equal(t.requests.length, 2, 'a new session asked for at once, out of sight');
  assert.equal(t.start(t.requests[1]), SPOT + 18, 'at the same spot');
  assert.equal(t.note(), 'Loading this part again…', 'the leave\'s words (before: "Reconnecting…")');
  await show(t);
  assert.doesNotMatch(t.note(), /Reconnecting/, 'back on the page');
  await t.answer();
  assert.equal(t.video().paused, true, 'paused, as the viewer left it');
});

test('F2. guard: a session gone while the viewer watches the page still says "Reconnecting…"', async () => {
  let gone = false;
  const t = harness.player({ position: SPOT, intervals: (fn) => fn.toString().includes('probeSession'),
    playlist: (url) => (gone && url.includes('/s0/') ? { ok: false, status: 404 } : { ok: true, status: 200 }) });
  await t.open(); await t.answer(); await t.plays(18);
  await pauses(t);
  gone = true;
  await t.advance(31_000, { answer: false });
  assert.equal(t.note(), 'Reconnecting…');
});

// ---------- F3: the step-down and its words

const answering = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: +/start=([\d.]+)/.exec(r.path)[1], timeline: 'event' });
const low = (r) => /[?&]quality=low(&|$)/.test(r.path);
const buffered = (from, to) => ({ length: 1, start: () => from, end: () => to });
async function autoPlayer(info = {}) {
  const t = harness.player({ watchdog: true, position: 600, session: answering, info: { mode: 'transcode', ...info }, limit: 7200 });
  await t.open(); await t.answer(); await t.plays(0);
  return t;
}
// hls.js as it is (tests/d9_followup.cjs's `streams`): 2 s fragments back to back, the picture plays what is buffered
// and waits when it runs out. Records each change of the status line (`notes`). `freezeAt`: the page's timers stop for
// `freezeMs` at that second (the loaded host of the user team's run), by moving the watchdog's next look.
async function streams(t, { kbps, bytes, seconds, ahead = 0, freezeAt = null, freezeMs = 0 }) {
  const v = t.video(), end = t.now() + seconds * 1000, asked = t.requests.length, began = t.now();
  let to = ahead, at = 0, current = null, waiting = false, since = 0, frozen = false;
  const stops = [], notes = [];
  const ask = () => t.requests.slice(asked).find(low) ?? null;
  v.readyState = 4;
  v.buffered = buffered(0, to);
  while (t.now() < end && !ask()) {
    if (freezeAt !== null && !frozen && t.now() - began >= freezeAt * 1000) {
      frozen = true;
      t.timers.find((x) => x.every && x.fn.toString().includes('stuckSince')).due += freezeMs;
    }
    if (current?.state === 'loaded') { to += 2; v.buffered = buffered(0, to); current = null; }
    if (!current && to - at < 30) current = t.fragment({ start: to, duration: 2, bytes, kbps, headersMs: 200 });
    if (at + 0.25 <= to) {
      if (waiting) { waiting = false; stops.push((t.now() - since) / 1000); v.readyState = 4; v.emit('playing'); }
      at += 0.25; v.currentTime = at; v.emit('timeupdate');
    } else if (!waiting) {
      waiting = true; since = t.now(); v.readyState = 2; v.emit('waiting');
    }
    await t.advance(250, { answer: false });
    if (notes.at(-1)?.note !== t.note()) notes.push({ s: (t.now() - began) / 1000, note: t.note() });
  }
  return { request: ask(), stops, notes, seconds: (t.now() - began) / 1000 };
}
const SLOW = /^Your connection is slower than this film needs/;

test('F3. 350 kbit/s, 2 s plays between 4–5 s stops: the slow words stay up through the plays (before: gone at each)', async () => {
  const t = await autoPlayer({ convertible: false }); // no lower quality: the words alone, for a minute
  const run = await streams(t, { kbps: 350, bytes: 275_000, seconds: 70 });
  const first = run.notes.findIndex((n) => SLOW.test(n.note));
  assert.ok(first >= 0, 'the words came');
  const after = run.notes.slice(first);
  assert.ok(run.stops.length >= 6, `stop-start (${run.stops.length} stops)`);
  assert.ok(after.every((n) => SLOW.test(n.note)), `never blank between stops: ${after.map((n) => `${n.s}s "${n.note.slice(0, 50)}…"`).join(' | ')}`);
  assert.ok(after.some((n) => !/Waiting for more/.test(n.note)), 'while it plays: no "Waiting for more…"');
  assert.ok(after.some((n) => /Waiting for more/.test(n.note)), 'while it waits: "Waiting for more…"');
});

test('F3. the words go after 10 s of playing without a stop, and at a pause', async () => {
  const t = await autoPlayer({ convertible: false });
  await streams(t, { kbps: 350, bytes: 275_000, seconds: 40 });
  assert.match(t.note(), SLOW);
  const v = t.video();
  v.buffered = buffered(0, 600); v.readyState = 4; v.emit('playing');
  for (let s = 0; s < 9; s++) { v.currentTime += 1; await t.advance(1000, { answer: false }); }
  assert.match(t.note(), SLOW, 'still one episode at 9 s');
  for (let s = 0; s < 2; s++) { v.currentTime += 1; await t.advance(1000, { answer: false }); }
  assert.equal(t.note(), '', 'gone after 10 s of playing');
  const u = await autoPlayer({ convertible: false });
  await streams(u, { kbps: 350, bytes: 275_000, seconds: 40 });
  u.video().paused = true; u.video().emit('pause');
  await u.advance(1000, { answer: false });
  assert.doesNotMatch(u.note(), SLOW, 'a pause ends it');
});

test('F3. a 30 s freeze of the page, then 700 kbit/s stops: Auto steps down within 40 s of it (before: a minute after)', async () => {
  // Day 12, player 2 (U12-2): was 350 kbit/s against 1.1 Mbit/s, the same stops; under ~585 kbit/s Auto no longer steps down.
  // ut10/slow-desktop-350.txt + the NAS's log: the page froze 36 s, and the step came exactly 60 s after it.
  const t = await autoPlayer();
  const run = await streams(t, { kbps: 700, bytes: 550_000, seconds: 180, ahead: 4, freezeAt: 10, freezeMs: 30_000 });
  assert.ok(run.request, `a step down (stops: ${run.stops.map((s) => s.toFixed(1)).join(', ')})`);
  const since = run.seconds - 40; // the freeze ended at about 40 s
  assert.ok(since <= 40, `${since.toFixed(1)} s after the freeze (before: over 60 s)`);
  assert.ok(since >= 10, `not on what was measured across it (${since.toFixed(1)} s)`);
});

test('F3. at the 15 s rule, a fragment that landed a moment ago is no "The film stopped arriving here"', async () => {
  const t = await autoPlayer({ convertible: false });
  // 4 s buffered, then a fragment over a link so slow it takes 16 s; it lands just before the 15 s rule looks.
  const v = t.video();
  v.buffered = buffered(0, 4); v.readyState = 4;
  for (let s = 0; s < 4; s++) { v.currentTime = s + 1; await t.advance(1000, { answer: false }); }
  const f = t.fragment({ start: 4, duration: 2, bytes: 275_000, kbps: 140, headersMs: 200 });
  await t.waits(4);
  let said = '';
  for (let s = 0; s < 20 && !said; s++) {
    await t.advance(1000, { answer: false });
    if (/stopped arriving/.test(t.note())) said = t.note();
  }
  assert.equal(f.state, 'loaded');
  assert.equal(said, '', 'never "The film stopped arriving here" while the bytes came');
  assert.equal(t.requests.length, 1, 'no new session');
});

// ---------- F4: a seek's new spot is saved at once

function saver(info = {}) {
  const t = harness.player({ position: 544, session: answering, info: { mode: 'transcode', duration: 1200, ...info } });
  t.puts = [];
  const base = t.ctx.api;
  t.ctx.api = (url, opts = {}) => {
    if (opts.method === 'PUT' && url === '/api/playback/1') t.puts.push({ at: t.elapsed(), position: opts.json.position });
    return base(url, opts);
  };
  return t;
}
const seekBar = (t) => t.elements.find((e) => e.attrs?.['aria-label'] === 'Seek');

test('F4. a seek back from 9:04 to 1:40 (outside the buffer): 1:40 is saved at once (before: 9:04 for up to 15 s)', async () => {
  const t = saver();
  await t.open(); await t.answer(); await t.plays(0); // 9:04
  await t.advance(1000);
  const before = t.puts.length;
  const bar = seekBar(t);
  bar.value = 100; bar.emit('change');
  await t.flush();
  assert.equal(t.requests.length, 2, 'a new session at 1:40');
  const after = t.puts.slice(before);
  assert.equal(after.at(-1)?.position, 100, `the NAS's last word is 1:40 (saves: ${JSON.stringify(after)})`);
  assert.ok(after.at(-1).at - t.puts[before - 1].at <= 1000, 'at once');
});

test('F4. paused: the new spot is saved too, before Play (before: never until it played)', async () => {
  const t = saver();
  await t.open(); await t.answer(); await t.plays(0);
  t.video().paused = true; t.video().emit('pause');
  await t.flush();
  const bar = seekBar(t);
  bar.value = 100; bar.emit('change');
  await t.flush();
  assert.equal(t.puts.at(-1).position, 100);
});

test('F4. guard: a seek inside the buffer saves at `seeked`, as before', async () => {
  const t = saver();
  await t.open(); await t.answer(); await t.plays(0);
  const v = t.video();
  v.seekable = buffered(0, 40);
  const bar = seekBar(t);
  bar.value = 564; bar.emit('change'); // 20 s on, inside the session
  await t.flush();
  assert.equal(t.requests.length, 1, 'no new session');
  v.emit('seeked');
  await t.flush();
  assert.equal(t.puts.at(-1).position, 564);
});
