'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const thumbar = require('../src/lib/thumbar');

const ALL = ['play', 'pause', 'seekto', 'seekbackward', 'seekforward'];
const media = (state, actions = ALL) => JSON.stringify({ state, actions });

test('no buttons while nothing plays', () => {
  assert.deepEqual(thumbar.buttons(media('none')), []);
  assert.deepEqual(thumbar.buttons(null), []);
  assert.deepEqual(thumbar.buttons('{broken'), []);
  assert.deepEqual(thumbar.buttons(media('playing', [])), []); // a page that handles nothing
});

test('back, pause, forward while playing; Play while paused', () => {
  const playing = thumbar.buttons(media('playing'));
  assert.deepEqual(playing.map((b) => [b.id, b.tooltip, b.action, b.enabled]), [
    ['back', 'Back 10 seconds', 'seekbackward', true],
    ['pause', 'Pause', 'pause', true],
    ['forward', 'Forward 10 seconds', 'seekforward', true],
  ]);
  assert.deepEqual(thumbar.buttons(media('paused')).map((b) => b.id), ['back', 'play', 'forward']);
});

test('an action the page does not handle is greyed, not removed, so the row never jumps', () => {
  const list = thumbar.buttons(media('paused', ['play', 'pause']));
  assert.deepEqual(list.map((b) => [b.id, b.enabled]), [['back', false], ['play', true], ['forward', false]]);
  // Unknown states and actions are ignored, never passed on.
  assert.deepEqual(thumbar.parse(JSON.stringify({ state: 'buffering', actions: ['play', 'evil'] })), { state: 'none', actions: ['play'] });
});

test('the key changes only when the buttons do', () => {
  const a = thumbar.key(thumbar.buttons(media('playing')));
  assert.equal(thumbar.key(thumbar.buttons(media('playing', [...ALL].reverse()))), a);
  assert.notEqual(thumbar.key(thumbar.buttons(media('paused'))), a);
  assert.equal(thumbar.key([]), '');
});

test('a press reaches the page\'s handler with the details a browser passes', () => {
  assert.deepEqual(thumbar.details('seekbackward'), { action: 'seekbackward', seekOffset: 10 });
  assert.deepEqual(thumbar.details('pause'), { action: 'pause' });
  assert.equal(thumbar.details('seekto'), null);
  assert.equal(thumbar.details('nexttrack'), null);
});

test('the web player handles every action the taskbar sends, and reads seekOffset', () => {
  const js = fs.readFileSync(path.join(__dirname, '..', '..', '..', 'app', 'static', 'app.js'), 'utf8');
  for (const action of thumbar.ACTIONS) assert.match(js, new RegExp(`\\b${action}: `), action);
  assert.match(js, /seekbackward: \(\{ seekOffset \}\)/);
  assert.match(js, /mediaSession\.playbackState = shownPaused\(\) \? "paused" : "playing"/);
});

test('every taskbar icon exists at 1x, 1.5x and 2x', () => {
  const dir = path.join(__dirname, '..', 'src', 'assets');
  for (const name of ['play', 'pause', 'back', 'forward']) {
    for (const suffix of ['', '@1.5x', '@2x']) assert.ok(fs.existsSync(path.join(dir, `thumbar-${name}${suffix}.png`)), `${name}${suffix}`);
  }
});
