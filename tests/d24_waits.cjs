'use strict';
// Day 24, the player team (docs/STREAMING.md "Day 24: one wait, one words table"). The real openPlayer in the shared
// harness (tests/player_harness.js) on the virtual clock.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d24_waits.cjs
// F1  U23-5: the iPhone app's feed on a held link (its download answered, then its bytes stop): words QUIET_SAY_MS
//     after nothing moved, as Chrome's nasWait says, and the wait's state is "nas" (before: 16.75 s of spinner alone,
//     until the 15 s rule's "Reconnecting…", which still comes as before)
// F2  guards: a slow link whose bytes keep moving says no such words; a held link while the picture still plays says
//     nothing
// K1  the download not known (unknownWait): a seek's new load takes its words away (before: they stayed over the new
//     load until the NAS answered); its state is "unknown", then the new load's
// T1  the words table: none of its words is written anywhere else in openPlayer, so a wording change is one line
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const harness = require('./player_harness.js');

const QUIET = 'Nothing is arriving. Waiting for the connection…';

// ---------- F: the greedy feed on a held link (sandbox wslow: `net slow 1500`, a 90 s hold 60 s in)

// The iPhone app at 5:00 with 30 s ahead, 6 s parts of 825 kB (1.1 Mbit/s) over 1.5 Mbit/s; the link holds from
// `dieAt` s (mid-body: the part's headers came, its bytes stop). Returns the run, when the picture stopped (s) and the
// wait's state at each note.
async function heldFeed({ dieAt = 4, kbps = 1500, seconds = 50 } = {}) {
  const { t, v } = await harness.greedyApp({ position: 300 });
  const began = t.now(), states = [];
  let stopAt = null;
  const run = await harness.greedyLink(t, { kbps, bytes: 825_000, ahead: 30, seconds, dieAt,
    onTick: () => {
      if (stopAt === null && v.readyState === 2) stopAt = (t.now() - began) / 1000;
      const s = t.ctx.state.player.waitState?.();
      if (states.at(-1)?.state !== s) states.push({ s: (t.now() - began) / 1000, state: s, note: t.note() });
    } });
  return { t, run, stopAt, states };
}

test('F1. U23-5: a held link on the iPhone app says so QUIET_SAY_MS after its bytes stopped, as Chrome does (before: 16.75 s of spinner alone)', async () => {
  const { run, stopAt, states } = await heldFeed();
  assert.ok(stopAt > 25 && stopAt < 35, `the buffer runs out: ${stopAt} s`);
  const words = run.notes.find((n) => n.s > stopAt && n.note);
  assert.ok(words, JSON.stringify(run.notes));
  assert.equal(words.note, QUIET, 'bytes that stopped on the wire: the connection\'s (nasWait\'s rule)');
  const after = words.s - stopAt;
  assert.ok(after <= 3.5, `words ${after.toFixed(2)} s after the stop (before: 16.75 s, the 15 s rule's)`);
  assert.ok(states.some((x) => x.state === 'nas' && x.note === QUIET), `the wait's state: ${JSON.stringify(states)}`);
  // The 15 s rule still reconnects, as before.
  assert.ok(run.notes.some((n) => n.s > stopAt + 15 && n.note === 'Reconnecting…'), JSON.stringify(run.notes));
});

test('F2. guards: a slow link whose bytes keep moving says no "Nothing is arriving"; a held link while the picture plays on says nothing', async () => {
  const slow = await heldFeed({ dieAt: null, kbps: 400, seconds: 90 });
  assert.ok(slow.stopAt !== null, 'the slow link stops the picture');
  assert.ok(!slow.run.notes.some((n) => n.note === QUIET), JSON.stringify(slow.run.notes));
  const playing = await heldFeed({ dieAt: 4, seconds: 20 }); // 30 s ahead: still playing at 20 s
  assert.equal(playing.stopAt, null);
  assert.ok(!playing.run.notes.some((n) => n.note), JSON.stringify(playing.run.notes));
});

// ---------- K: a seek while the download isn't known (tests/d22_player.cjs U1's world)

const LEVEL = 'hlsLevelLoaded';
const SLOW = 'Your library is slow to answer right now. Waiting for it…';
const range = (a, b) => ({ length: 1, start: () => a, end: () => b });
const bar = (t) => t.elements.find((e) => e.tag === 'input' && e.attrs?.type === 'range');
const seekTo = async (t, to) => { const b = bar(t); b.value = to; b.emit('input'); b.emit('change'); await t.flush(); };

test('K1. the download not known: a seek\'s new load takes the wait\'s words away (before: they stayed until the NAS answered)', async () => {
  const t = harness.player({ watchdog: true, mediaEvents: true, recordClasses: true, position: 20, limit: 7200,
    intervals: (fn) => /stuckSince|playback-info/.test(fn.toString()),
    info: { mode: 'remux', duration: 270, downloading: null, download_unknown: true } });
  t.Hls.Events.LEVEL_LOADED = LEVEL;
  const api = t.ctx.api;
  let opened = false;
  t.ctx.api = (url, opts = {}) => (opened && url.endsWith('/playback-info')
    ? Promise.resolve({ ...t.info, downloading: null, download_unknown: true }) : api(url, opts));
  await t.open(); await t.answer();
  opened = true;
  t.client()?.fire(LEVEL, { details: { live: true, edge: 100 } });
  const v = t.video();
  v.buffered = range(0, 100);
  v.readyState = 4;
  await t.plays(0);
  await t.advance(1000);
  v.currentTime = 80; // the stream ended here
  v.paused = true;
  v.emit('ended');
  await t.advance(1000);
  assert.equal(t.note(), SLOW);
  const held = t.ctx.state.player.waitState?.();
  await seekTo(t, 40);
  await t.advance(500);
  assert.equal(t.requests.length, 2, 'the seek\'s new session');
  assert.notEqual(t.note(), SLOW, 'its words were the load before\'s');
  assert.deepEqual([held, t.ctx.state.player.waitState()], ['unknown', 'playing'], 'the state, then the new load\'s');
});

// ---------- T: the words table

test('T1. the waits\' words table: none of its words is written anywhere else in openPlayer (a wording change is one line)', () => {
  const src = harness.between('const SAY = {', '\n  };\n');
  const say = vm.runInNewContext(`${harness.between('const SLOW_SAY = ', '\n')}\n(${src.slice('const SAY = '.length)}\n})`); // day 32: the calm sentences it starts with
  const words = [];
  for (const [state, reasons] of Object.entries(say)) {
    for (const [why, word] of Object.entries(reasons)) words.push([`${state}.${why}`, typeof word === 'function' ? word('{x}', '{y}') : word]);
  }
  assert.ok(words.length >= 20, `${words.length} words`);
  const app = harness.between('async function openPlayer(', '\n$("#reindex-library")').replace(src, '') // its code, not its comments
    .split('\n').filter((line) => !/^\s*\/\//.test(line)).map((line) => line.replace(/\s\/\/ .*$/, '')).join('\n');
  for (const [key, word] of words) {
    for (const part of word.split(/\{x\}|\{y\}/).filter((p) => p.length >= 8)) {
      assert.equal(app.split(part).length - 1, 0, `SAY.${key}: "${part}" is also written outside the table`);
    }
  }
});
