'use strict';
// Day 42 (real-life walk, #129; docs/IOS-PLAYBACK.md "Day 42: a fading Close") in a real browser (headless Chrome at a
// 390x844 phone with touch; tests/sheet_browser.js). The film is a 60 s black 32x18 WebM, playing.
// Three seconds after the last touch the player's chrome sleeps: it stops taking taps at once, yet fades out over
// --base, longer on a busy phone. A tap on Close while it could still be seen met the picture, only woke the controls,
// and the player stayed open. The fade is slowed here (the DevTools animation rate) so the tap lands inside it.
// F1  Close tapped while it is still on the screen closes the player on that tap
// F2  the big Pause tapped while it is still on the screen pauses the film on that tap
// F3  once the chrome has faded away, a tap where Close sat only wakes the controls (as before, day 11)
// F4  a tap on the picture itself while the chrome is still fading keeps the controls up (it does not put them away)
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d42_player_fade_tap_browser.cjs. Skipped without Chrome or Chromium.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const MEDIA = { id: 42, title: 'Sandbox.Film.mkv', rel_path: 'Films/Sandbox.Film.mkv', kind: 'video', size: 2e9, mime: 'video/mp4', mtime: 1 };
const INFO = { mode: 'direct', reason: 'Plays as it is', duration: 60, video: { codec: 'h264' }, convertible: true, audio: [{ codec: 'aac', channels: 2 }] };
const WEBM = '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';
const streamScript = `(() => {
  const url = 'data:video/webm;base64,${WEBM}', d = Object.getOwnPropertyDescriptor(HTMLMediaElement.prototype, 'src');
  Object.defineProperty(HTMLMediaElement.prototype, 'src', { configurable: true, get() { return d.get.call(this); },
    set(v) { d.set.call(this, String(v).includes('/stream') ? url : v); } });
  window.__clicks = 0;
  document.addEventListener('click', () => { window.__clicks += 1; }, true);
})();`;

// The phone, its film playing and the chrome awake; `slow`: the fade's rate (0.05 makes the 220 ms fade 4.4 s).
async function phone({ slow = 1 } = {}) {
  const b = await launch({ viewport: { width: 390, height: 844 }, mobile: true, args: ['--autoplay-policy=no-user-gesture-required'],
    answers: { '/api/media/42': MEDIA, '/api/media/42/playback-info': INFO,
      '/api/playback/42': () => ({ position: 0, duration: 0, server_time: Date.now() / 1000 }) } });
  try {
    await b.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 });
    await b.send('Page.addScriptToEvaluateOnNewDocument', { source: streamScript });
    await b.send('Animation.enable', {});
    await b.send('Animation.setPlaybackRate', { playbackRate: slow });
    await b.open('#/watch/42');
    await b.waitFor(() => document.querySelector('dialog[open] .player-stage video')?.readyState >= 1, { what: 'metadata' });
    assert.equal(await b.evaluate(() => document.querySelector('#player-dialog video').play().then(() => 'playing', (e) => String(e))), 'playing');
    return b;
  } catch (e) {
    await b.close();
    throw e;
  }
}
// (each runs in the page as its own source)
const asleep = () => !document.querySelector('#player-dialog .player-stage').classList.contains('is-active');
const look = (sel) => {
  const d = document.querySelector('#player-dialog'), x = d.querySelector(sel), r = x.getBoundingClientRect();
  return { x: r.x + r.width / 2, y: r.y + r.height / 2, opacity: Number(getComputedStyle(x.closest('.player-head, .player-center')).opacity),
    takes: getComputedStyle(x).pointerEvents !== 'none', clicks: window.__clicks };
};
async function tap(b, { x, y }) {
  await b.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x, y }] });
  await b.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
}
// Sleeps the chrome (3 s untouched), then taps `sel` while what the screen shows of it passes `seen`; returns the look.
async function tapAsleep(b, sel, seen) {
  await b.waitFor(asleep, { what: 'the chrome to sleep', timeout: 8000 });
  await b.waitFor(seen, { what: 'the fade' }, sel);
  const at = await b.evaluate(look, sel);
  assert.equal(at.takes, false, 'the sleeping chrome takes no taps of its own (the tap meets the picture)');
  await tap(b, at);
  await b.waitFor((n) => window.__clicks > n, { what: "the tap's click" }, at.clicks);
  return at;
}
const fadingStill = (sel) => Number(getComputedStyle(document.querySelector('#player-dialog ' + sel).closest('.player-head, .player-center')).opacity) > 0.5;
const fadedAway = (sel) => getComputedStyle(document.querySelector('#player-dialog ' + sel).closest('.player-head, .player-center')).opacity === '0';

test('F1. Close tapped while it is still on the screen closes the player on that tap', { skip, timeout: 60000 }, async () => {
  const b = await phone({ slow: 0.05 });
  try {
    const at = await tapAsleep(b, '.player-back', fadingStill);
    assert.ok(at.opacity > 0.5, `Close was on the screen (opacity ${at.opacity})`);
    // Before: the tap only woke the controls, and the player stayed open.
    await b.waitFor(() => !document.querySelector('#player-dialog').open, { what: 'the player to close', timeout: 5000 });
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('F2. the big Pause tapped while it is still on the screen pauses the film on that tap', { skip, timeout: 60000 }, async () => {
  const b = await phone({ slow: 0.05 });
  try {
    const at = await tapAsleep(b, '.player-center .player-big', fadingStill);
    assert.ok(at.opacity > 0.5, `Pause was on the screen (opacity ${at.opacity})`);
    await b.waitFor(() => document.querySelector('#player-dialog video').paused, { what: 'the film to pause', timeout: 5000 });
    assert.equal(await b.evaluate(() => document.querySelector('#player-dialog').open), true, 'the player is still open');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('F3. once the chrome has faded away, a tap where Close sat only wakes the controls', { skip, timeout: 60000 }, async () => {
  const b = await phone();
  try {
    await tapAsleep(b, '.player-back', fadedAway);
    const after = await b.evaluate(() => ({ open: document.querySelector('#player-dialog').open,
      awake: document.querySelector('#player-dialog .player-stage').classList.contains('is-active'),
      playing: !document.querySelector('#player-dialog video').paused }));
    assert.deepEqual(after, { open: true, awake: true, playing: true }, 'the first tap on hidden chrome only wakes it');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('F4. a tap on the picture while the chrome is still fading keeps the controls up', { skip, timeout: 60000 }, async () => {
  const b = await phone({ slow: 0.05 });
  try {
    await b.waitFor(asleep, { what: 'the chrome to sleep', timeout: 8000 });
    await b.waitFor(fadingStill, { what: 'the fade' }, '.player-back');
    // The picture between the head and the centre buttons: nothing but the film is under the finger.
    const at = await b.evaluate(() => {
      const d = document.querySelector('#player-dialog'), head = d.querySelector('.player-head').getBoundingClientRect();
      const mid = d.querySelector('.player-center').getBoundingClientRect(), x = 40, y = (head.bottom + mid.top) / 2;
      return { x, y, under: document.elementFromPoint(x, y)?.tagName, clicks: window.__clicks };
    });
    assert.equal(at.under, 'VIDEO', 'the tap lands on the picture');
    await tap(b, at);
    await b.waitFor((n) => window.__clicks > n, { what: "the tap's click" }, at.clicks);
    const after = await b.evaluate(() => {
      const st = document.querySelector('#player-dialog .player-stage');
      return { open: document.querySelector('#player-dialog').open, awake: st.classList.contains('is-active'),
        dismissed: st.classList.contains('is-dismissed'), playing: !document.querySelector('#player-dialog video').paused };
    });
    // #949 R1: counting the fading tap as one on shown controls put them away (is-dismissed) on a picture tap.
    assert.deepEqual(after, { open: true, awake: true, dismissed: false, playing: true }, 'a picture tap only wakes the controls');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});
