'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const c = require('../src/lib/cache-defaults');
const GB = 1024 ** 3;
const store = (init = {}) => {
  const m = new Map(Object.entries(init));
  return { getItem: (k) => (m.has(k) ? m.get(k) : null), setItem: (k, v) => m.set(k, String(v)), m };
};

test('budget: the largest Settings option within a third of the free disk', () => {
  assert.equal(c.budgetFor(500 * GB), 32);
  assert.equal(c.budgetFor(96 * GB), 32);
  assert.equal(c.budgetFor(95 * GB), 16);
  assert.equal(c.budgetFor(48 * GB), 16);
  assert.equal(c.budgetFor(16 * GB), 4);
  assert.equal(c.budgetFor(2 * GB), 1);
  assert.equal(c.budgetFor(undefined), 1);
  for (const gb of [1, 7, 30, 70, 200]) assert.ok(c.BUDGET_OPTIONS.includes(c.budgetFor(gb * GB)));
});
test('first visit: budget set; mode left on "auto" when the page sees the installed app', () => {
  const s = store();
  const changed = c.apply(s, { freeBytes: 100 * GB, standaloneDetected: true });
  assert.deepEqual(changed, { [c.KEYS.budget]: '32', [c.KEYS.applied]: '1' });
  assert.equal(s.getItem(c.KEYS.mode), null);
});
test('first visit without standalone detection: mode forced on', () => {
  const s = store();
  c.apply(s, { freeBytes: 50 * GB, standaloneDetected: false });
  assert.equal(s.getItem(c.KEYS.mode), 'on');
  assert.equal(s.getItem(c.KEYS.budget), '16');
});
test('choices the viewer already made are kept', () => {
  const s = store({ [c.KEYS.mode]: 'off', [c.KEYS.budget]: '2' });
  c.apply(s, { freeBytes: 500 * GB, standaloneDetected: false });
  assert.equal(s.getItem(c.KEYS.mode), 'off');
  assert.equal(s.getItem(c.KEYS.budget), '2');
});
test('applied once: later changes under Settings stick', () => {
  const s = store();
  c.apply(s, { freeBytes: 500 * GB, standaloneDetected: true });
  s.setItem(c.KEYS.budget, '8');
  s.m.delete(c.KEYS.mode);
  assert.deepEqual(c.apply(s, { freeBytes: 500 * GB, standaloneDetected: false }), {});
  assert.equal(s.getItem(c.KEYS.budget), '8');
  assert.equal(s.getItem(c.KEYS.mode), null);
});
test.skip('the keys are the ones the web player reads', () => {
  const read = (f) => require('node:fs').readFileSync(require('node:path').join(__dirname, '../../../app/static', f), 'utf8');
  const app = read('app.js');
  assert.match(app, /mode: "clearstream\.cache\.mode"/);
  assert.match(app, /budget: "clearstream\.cache\.budgetGb"/);
  assert.match(app, /display-mode: standalone/);
  // Settings → Player's budget choices live in system.js (Settings' lazy page, since the #508 lean): the desktop picks
  // its default from the same list.
  assert.ok(read('system.js').includes(`[${c.BUDGET_OPTIONS.join(', ')}].map((gb) => h("option"`), 'Settings budget options');
});
