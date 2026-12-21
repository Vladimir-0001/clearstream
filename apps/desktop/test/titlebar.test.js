'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const titlebar = require('../src/lib/titlebar');

const REPO = path.join(__dirname, '..', '..', '..');
const read = (p) => fs.readFileSync(path.join(REPO, p), 'utf8');

test('Windows gets Clearstream\'s own bar with the Windows buttons on it; macOS and Linux keep their frames', () => {
  const win = titlebar.windowOptions('win32', {});
  assert.equal(win.titleBarStyle, 'hidden');
  assert.deepEqual(win.titleBarOverlay, { color: '#00000000', symbolColor: '#f5f5f7', height: 32 });
  assert.deepEqual(titlebar.windowOptions('darwin', {}), {});
  assert.deepEqual(titlebar.windowOptions('linux', {}), {});
  // The escape hatch and the test switch.
  assert.deepEqual(titlebar.windowOptions('win32', { CLEARSTREAM_TITLEBAR: 'native' }), {});
  assert.equal(titlebar.windowOptions('linux', { CLEARSTREAM_TITLEBAR: 'Overlay' }).titleBarStyle, 'hidden');
});

test.skip('the page stylesheet names elements the web app really has', () => {
  const html = read('app/static/index.html');
  for (const needle of ['class="appbar" id="appbar"', 'class="appbar-inner"', 'class="player-head"', '<dialog id="player-dialog" class="player"']) {
    assert.ok(html.includes(needle), needle);
  }
  const css = read('app/static/styles.css');
  // The hidden-controls state is copied from styles.css: if the web changes it, this fails instead of the
  // player's top bar dragging the window while it is invisible.
  assert.ok(css.includes(`${titlebar.PLAYER_CHROME_HIDDEN} :is(.player-head`), 'player hidden-chrome selector');
  assert.ok(titlebar.PAGE_CSS.includes(`${titlebar.PLAYER_CHROME_HIDDEN} .player-head { -webkit-app-region: no-drag; app-region: no-drag; }`),
    'the invisible header also releases the drag region during seamless quality switches');
  assert.match(read('app/static/base.css'), /--content-max:/);
  assert.match(read('app/static/base.css'), /--gutter:/);
});

test('the page stylesheet drags from the bar, keeps controls clickable and clears Windows\' buttons', () => {
  const css = titlebar.PAGE_CSS;
  assert.match(css, /\.appbar \{ -webkit-app-region: drag; app-region: drag; \}/);
  for (const el of ['a', 'button', 'input', '[popover]']) assert.ok(css.includes(el), el);
  assert.match(css, /\.appbar :is\([^)]*\) \{ -webkit-app-region: no-drag/);
  // Buttons' width from the overlay's own variables; 0 when they aren't shown (full screen).
  assert.match(css, /env\(titlebar-area-x, 0px\)/);
  assert.match(css, /env\(titlebar-area-width, 100vw\)/);
  assert.match(css, /\.appbar-inner \{\s*padding-right: max\(var\(--gutter\)/);
  assert.match(css, /dialog\[open\] \{ -webkit-app-region: no-drag/);
  // Balanced braces: one bad rule would drop the rest of the sheet.
  assert.equal((css.match(/\{/g) || []).length, (css.match(/\}/g) || []).length);
});

test('a lone Alt opens the menu; Alt+key, a held Alt and Ctrl+Alt do not', () => {
  const tap = titlebar.altTap();
  const down = (key, extra = {}) => tap({ type: 'keyDown', key, ...extra });
  const up = (key) => tap({ type: 'keyUp', key });
  assert.equal(down('Alt'), false);
  assert.equal(up('Alt'), true);
  down('Alt'); down('ArrowLeft', { alt: true });
  assert.equal(up('Alt'), false);
  down('Alt'); down('Alt', { isAutoRepeat: true });
  assert.equal(up('Alt'), false);
  down('Alt', { control: true });
  assert.equal(up('Alt'), false);
  assert.equal(up('Alt'), false); // a release without a press
});
