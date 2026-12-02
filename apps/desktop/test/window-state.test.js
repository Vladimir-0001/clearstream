'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const w = require('../src/lib/window-state');
const primary = { workArea: { x: 0, y: 0, width: 1920, height: 1040 } };
const right = { workArea: { x: 1920, y: 0, width: 2560, height: 1400 } };

test('first run: default size, centred on the primary display', () => {
  assert.deepEqual(w.restore(undefined, [primary]), { width: 1280, height: 800, maximized: false, fullscreen: false, x: 320, y: 120 });
});
test('a saved window on a second display is restored there', () => {
  const r = w.restore({ x: 2100, y: 50, width: 1600, height: 900, maximized: true }, [primary, right]);
  assert.deepEqual(r, { x: 2100, y: 50, width: 1600, height: 900, maximized: true, fullscreen: false });
});
test('a window left on an unplugged display comes back to the primary one', () => {
  const r = w.restore({ x: 2100, y: 50, width: 1600, height: 900 }, [primary]);
  assert.equal(r.x, 160);
  assert.equal(r.y, 70);
});
test('sizes are clamped to the minimum and to the display', () => {
  assert.deepEqual([w.restore({ width: 100, height: 50 }, [primary]).width, w.restore({ width: 100, height: 50 }, [primary]).height], [640, 400]);
  assert.equal(w.restore({ width: 5000, height: 3000 }, [primary]).width, 1920);
  assert.equal(w.restore({ width: 'big', height: null }, [primary]).width, 1280);
});
test('capture keeps normal bounds and flags', () => {
  assert.deepEqual(w.capture({ x: 1, y: 2, width: 3, height: 4 }, { maximized: true }), { x: 1, y: 2, width: 3, height: 4, maximized: true, fullscreen: false });
});
