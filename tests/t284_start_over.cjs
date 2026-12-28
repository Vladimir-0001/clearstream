'use strict';
// #284 (docs/STREAMING.md "#284: Start over clears the old place at once"): the player's "Resumed at 10:00 · Start over"
// press saves 0:00 marked start_over, so the NAS writes it at once; a drag to 0:00 sends no mark (its guard stays).
// Round 1 (desk): direct play and the iPhone app's greedy HLS seek without saving their target, so the press's save
// is made by the click there; one case per path. The real openPlayer in the shared harness. Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/t284_start_over.cjs
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

async function resumedAt600() {
  const t = harness.player({ position: 600, info: { mode: 'remux' } });
  t.puts = [];
  const base = t.ctx.api;
  t.ctx.api = (url, opts = {}) => {
    if (opts.method === 'PUT' && url === '/api/playback/1') t.puts.push({ ...opts.json });
    return base(url, opts);
  };
  await t.open(); await t.answer(); await t.plays(600);
  await t.advance(6000);
  return t;
}

test('Start over saves 0:00 marked start_over; the saves before and after it carry no mark', async () => {
  const t = await resumedAt600();
  const before = t.puts.length;
  assert.ok(before > 0 && t.puts.every((p) => !('start_over' in p)), 'playing at 10:00 saved, unmarked');
  t.elements.find((e) => e.tag === 'button' && e.textContent === 'Start over').emit('click');
  await t.flush();
  const press = t.puts.slice(before);
  const marked = press.filter((p) => p.start_over === true);
  assert.equal(marked.length, 1, 'the press saved 0:00 once, marked as the choice it is');
  assert.equal(marked[0].position, 0);
  assert.ok(press.every((p) => p === marked[0] || !('start_over' in p)), 'nothing else marked');
  t.video().emit('seeked'); await t.plays(0); await t.advance(6000); await t.keepsPlaying(12);
  const after = t.puts.slice(before + press.length);
  assert.ok(after.length > 0, 'played on and saved again');
  assert.ok(after.every((p) => !('start_over' in p)), 'only the press is marked');
});

test('guard: a drag to 0:00 sends no mark (the NAS keeps the place for a fall)', async () => {
  const t = await resumedAt600();
  const before = t.puts.length;
  const bar = t.elements.find((e) => e.attrs?.['aria-label'] === 'Seek');
  bar.value = 0; bar.emit('change');
  await t.flush();
  const drag = t.puts.slice(before);
  assert.ok(drag.some((p) => p.position === 0), 'the drag saved 0:00');
  assert.ok(drag.every((p) => !('start_over' in p)), 'unmarked');
});

// Round 1: the press on each path sends exactly one 0:00 save marked start_over, and the next saves carry no mark.
function pressSavesMarked(t, puts) {
  const before = puts.length;
  t.elements.find((e) => e.tag === 'button' && e.textContent === 'Start over').emit('click');
  return before;
}
async function afterPress(t, puts, v, before) {
  await t.flush();
  v.emit('seeking'); v.emit('seeked'); await t.flush(); // the element's own events for the jump to 0:00
  const press = puts.slice(before);
  const marked = press.filter((p) => p.start_over === true);
  assert.equal(marked.length, 1, `the press saved 0:00 once, marked (saves: ${JSON.stringify(press.map((p) => [p.position, p.start_over ?? null]))})`);
  assert.equal(marked[0].position, 0);
  assert.ok(press.every((p) => p === marked[0] || !('start_over' in p)), 'nothing else marked');
  await t.advance(16000);
  assert.ok(puts.slice(before).every((p) => p === marked[0] || !('start_over' in p)), 'later saves unmarked');
}

test('round 1: the iPhone app (greedy HLS) press saves 0:00 marked start_over', async () => {
  const { t, v } = await harness.greedyApp({ position: 600, info: { duration: 3000 } });
  await t.advance(6000);
  const before = pressSavesMarked(t, t.saves);
  await afterPress(t, t.saves, v, before);
});

test('round 1: direct play: the press saves 0:00 marked start_over', async () => {
  const t = harness.player({ position: 600, info: { mode: 'direct' } });
  t.puts = [];
  const base = t.ctx.api;
  t.ctx.api = (url, opts = {}) => {
    if (opts.method === 'PUT' && url === '/api/playback/1') t.puts.push({ ...opts.json });
    return base(url, opts);
  };
  await t.open(); await t.answer(); await t.plays(600);
  await t.advance(6000);
  const before = pressSavesMarked(t, t.puts);
  await afterPress(t, t.puts, t.video(), before);
});
