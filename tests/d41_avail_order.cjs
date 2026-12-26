'use strict';
// Day 41 round 3 (review of #625 r2; docs/STREAMING.md "Day 41: round 3"): the title sheet's availability answers land
// in the order they were asked. Round 2 counted Play's long poll (`wait`) as new as its landing and marked every ask
// still on its way as landed, so a plain ask that went out after it (with the close's 24 s save) was dropped and the
// long poll's older 10 s stayed. The long poll lives only inside Play's wait loop, so this runs the real
// refreshAvailability (app/static/app.js) in node's vm, as tests/d2_handoff.cjs does, with every answer held by hand.
// Run: node --test tests/d41_avail_order.cjs. AVAIL_SOURCE=<a base app.js> runs it on the base (L1 fails there).
// L1  A long poll asked first and answered first never drops the plain ask asked after it: the sheet ends on 24 s.
// L2  The other way round: a plain ask's 24 s, then an older long poll's 10 s landing late, is dropped.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const source = fs.readFileSync(process.env.AVAIL_SOURCE || 'app/static/app.js', 'utf8');
const DL = { hash: 'a'.repeat(40), phase: 'downloading', progress: 0.4 };
const answer = (position, version) => ({ local: [{ media: { id: 1 }, season: null, episodes: [], position, duration: 90 }], downloads: [DL], version });

function sheetWithHeldAnswers() {
  const asks = [];
  const sheet = { title: { kind: 'movie', id: 'tt1' }, tracked: new Set([DL.hash]), avail: answer(10, 'v1'), failed: false, listeners: new Set() };
  const ctx = vm.createContext({
    URLSearchParams, AbortController, state: { sheet }, $: () => ({ hidden: true }), toast() {}, refreshStatus() {}, loadFollowStatus() {},
    hevcParam: () => '', setTimeout: () => 0, clearTimeout() {}, document: { hidden: false },
    api: (path) => new Promise((resolve) => asks.push({ path, resolve })),
  });
  vm.runInContext(source.slice(source.indexOf('async function refreshAvailability('), source.indexOf('function localFor(')), ctx);
  const flush = async () => { for (let i = 0; i < 5; i++) await new Promise(setImmediate); };
  return { ctx, sheet, asks, flush };
}

test('L1: a long poll that lands first never drops the plain ask asked after it', async () => {
  const t = sheetWithHeldAnswers();
  const long = t.ctx.refreshAvailability(t.sheet, { quiet: true, wait: 1.1, plan: true });
  const plain = t.ctx.refreshAvailability(t.sheet);
  assert.equal(t.asks.length, 2);
  assert.ok(t.asks[0].path.includes('wait=') && !t.asks[1].path.includes('wait='), 'the first ask is the long poll, the second the plain one');
  t.asks[0].resolve(answer(10, 'v2')); // the long poll: the NAS answered before the close's save landed
  await t.flush();
  t.asks[1].resolve(answer(24, 'v3')); // the plain ask, asked after the save landed
  await Promise.all([long, plain]);
  assert.equal(t.sheet.avail.local[0].position, 24, `the sheet went back to ${t.sheet.avail.local[0].position} s (the long poll marked the later ask as landed)`);
});

test('L2: an older long poll landing after a newer plain ask is dropped', async () => {
  const t = sheetWithHeldAnswers();
  const long = t.ctx.refreshAvailability(t.sheet, { quiet: true, wait: 1.1, plan: true });
  const plain = t.ctx.refreshAvailability(t.sheet);
  t.asks[1].resolve(answer(24, 'v3'));
  await t.flush();
  t.asks[0].resolve(answer(10, 'v2'));
  await Promise.all([long, plain]);
  assert.equal(t.sheet.avail.local[0].position, 24);
});
