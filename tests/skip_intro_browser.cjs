'use strict';
// Skip Intro (docs/SKIP-INTRO.md) in a real browser (headless Chrome; tests/sheet_browser.js). The film is the 180 s
// black WebM of tests/d32_player_ui_browser.cjs (keyframes every 9 s); the server's marker is stubbed: 20 s to 50 s.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/skip_intro_browser.cjs. Skipped without Chrome or Chromium.
// S1  Phone, touch (portrait 390x844 and landscape 932x430): away before the opening, shown inside it, clear of the
//     scrubber and the time readout, never moves the film on its own, a tap lands where the opening ends and the
//     button goes; a seek back into the opening shows it again, a seek out hides it.
// S2  Desktop, keyboard: Tab reaches it, Enter lands at the end, focus is back on the stage, so Space still pauses.
// S3  No confident opening (null) or an old server (404): no button and no error, at any time.
// S4  Phone, touch, the film PLAYING with the controls hidden (the real iPhone, 12-24): one tap on the button skips.
//     It is a steady card like Up next: the tap neither wakes the controls (which slid it up from under the finger)
//     nor is swallowed as the tap that only shows them. S1 taps while paused, controls up, and never saw it.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const MEDIA = { id: 42, title: 'Fixture.S01E01.mkv', rel_path: 'TV/Fixture/Fixture.S01E01.mkv', kind: 'video', size: 2e9, mime: 'video/mp4', mtime: 1 };
const INFO = { mode: 'direct', reason: 'Plays as it is', duration: 180, video: { codec: 'h264' }, convertible: true, audio: [{ codec: 'aac', channels: 2 }] };
// ffmpeg -f lavfi -i color=black:s=32x32:r=1/9 -t 180 -an -c:v libvpx -threads 1 -g 1 -bitexact episode.webm
const EPISODE = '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';
const streamScript = `(() => {
  const url = 'data:video/webm;base64,${EPISODE}', d = Object.getOwnPropertyDescriptor(HTMLMediaElement.prototype, 'src');
  Object.defineProperty(HTMLMediaElement.prototype, 'src', { configurable: true, get() { return d.get.call(this); },
    set(v) { d.set.call(this, String(v).includes('/stream') ? url : v); } });
})();`;
const INTRO = { start: 20, end: 50 };

// `intro`: the server's answer (a 200 with that JSON, null included); left out (`'intro' in opts` false) the marker
// is INTRO; `OLD` = an old server without the route (the harness's 404).
const OLD = Symbol('old server');
async function open(viewport, opts = {}) {
  const { touch } = opts, intro = 'intro' in opts ? opts.intro : INTRO;
  const b = await launch({ viewport, mobile: touch, answers: {
    '/api/media/42': MEDIA, '/api/media/42/playback-info': INFO,
    '/api/media/42/display': { title: 'Fixture', kind: 'series', season: 1, episode: 1, subtitle: 'S1 E1' },
    '/api/media/42/subtitles': [],
    '/api/playback/42': () => ({ position: 0, duration: 0, server_time: Date.now() / 1000 }),
    ...(intro === OLD ? {} : { '/api/media/42/intro': () => intro }) } });
  try {
    if (touch) await b.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 });
    await b.send('Page.addScriptToEvaluateOnNewDocument', { source: streamScript });
    await b.open('#/watch/42');
    await b.waitFor(() => document.querySelector('dialog[open] .player-stage video')?.readyState >= 1, { what: 'metadata' });
    return b;
  } catch (e) {
    await b.close();
    throw e;
  }
}

// Paused, at a place the viewer chose: the player's own timeupdate decides what shows.
const at = (b, s) => b.evaluate(async (s) => {
  const v = document.querySelector('.player-stage video');
  v.pause();
  v.currentTime = s;
  await new Promise(r => v.addEventListener('seeked', r, { once: true }));
}, s);
const shown = () => {
  const el = document.querySelector('.player-skipintro');
  if (!el || el.hidden || getComputedStyle(el).visibility !== 'visible' || getComputedStyle(el).pointerEvents === 'none') return false;
  const r = el.getBoundingClientRect(), x = r.x + r.width / 2, y = r.y + r.height / 2;
  return r.width >= 44 && r.height >= 44 && el.contains(document.elementFromPoint(x, y)) && { x, y, label: el.textContent.trim() };
};
// Nothing the viewer taps to seek sits under the button: the scrub row and the time readout, whichever are visible.
const overlaps = () => {
  const r = document.querySelector('.player-skipintro').getBoundingClientRect();
  return [...document.querySelectorAll('.player-scrub, .player-time')].filter((el) => {
    const o = el.getBoundingClientRect();
    return o.width > 0 && o.height > 0 && r.left < o.right && o.left < r.right && r.top < o.bottom && o.top < r.bottom;
  }).map((el) => el.className);
};
const away = () => !document.querySelector('.player-skipintro:not([hidden])');
const clock = () => document.querySelector('.player-stage video').currentTime;

for (const [name, viewport] of [['portrait', { width: 390, height: 844 }], ['landscape', { width: 932, height: 430 }]]) {
test(`S1 phone ${name}: shows inside the opening only, clear of the scrubber, a tap lands at its end`, { skip }, async () => {
  const b = await open(viewport, { touch: true });
  try {
    await at(b, 10);
    await wait(300);
    assert.ok(await b.evaluate(away), 'no button before the opening');
    await at(b, 25);
    const point = await b.waitFor(shown, { what: 'Skip Intro inside the opening' });
    assert.equal(point.label, 'Skip Intro');
    assert.ok(await b.evaluate(() => !!document.querySelector('.player-scrub')?.getBoundingClientRect().width), 'the scrubber is on screen');
    assert.deepEqual(await b.evaluate(overlaps), [], 'clear of the scrubber and the time readout');
    await wait(1500);
    assert.equal(await b.evaluate(clock), 25, 'the film never moves on its own');
    await b.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [point] });
    await wait(50);
    await b.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
    await b.waitFor(() => Math.abs(document.querySelector('.player-stage video').currentTime - 50) < 0.5, { what: 'landed at 50 s' });
    await b.waitFor(away, { what: 'button gone after the opening' });
    await at(b, 30);
    await b.waitFor(shown, { what: 'shown again after a seek back in' });
    await at(b, 49.5);
    await b.waitFor(away, { what: 'gone in the opening\'s last second' });
    await at(b, 60);
    await wait(300);
    assert.ok(await b.evaluate(away), 'no button after the opening');
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});
}

for (const [name, viewport] of [['portrait', { width: 390, height: 844 }], ['landscape', { width: 932, height: 430 }]]) {
test(`S4 phone ${name}: playing with the controls hidden, one tap on the button skips`, { skip }, async () => {
  const b = await open(viewport, { touch: true });
  try {
    await b.evaluate(async () => {
      const v = document.querySelector('.player-stage video');
      v.muted = true;
      v.currentTime = 25;
      await new Promise(r => v.addEventListener('seeked', r, { once: true }));
      await v.play();
    });
    // The controls' own 3 s idle clock puts them away while it plays: the tap starts from what a viewer sees.
    await b.waitFor(() => {
      const st = document.querySelector('.player-stage'), v = st.querySelector('video');
      return !v.paused && !st.matches('.is-active, .is-paused, .is-loading');
    }, { what: 'playing with the controls hidden', timeout: 10000 });
    // The pill slides down to the corner as the controls go (220 ms): aim at where it rests, as a viewer would.
    await wait(400);
    const point = await b.waitFor(shown, { what: 'Skip Intro while it plays' });
    assert.ok(await b.evaluate(() => document.querySelector('.player-stage video').currentTime < 45), 'still inside the opening');
    await b.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [point] });
    await wait(120); // a finger's tap, long enough for a bar sliding up to move the button out from under it
    await b.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
    await b.waitFor(() => document.querySelector('.player-stage video').currentTime >= 49.5,
      { what: 'one tap landed at the opening\'s end', timeout: 3000 });
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});
}

test('S2 desktop keyboard: Tab reaches it, Enter lands at the end, Space still pauses', { skip }, async () => {
  const b = await open({ width: 1440, height: 900 }, { touch: false });
  try {
    await at(b, 25);
    await b.waitFor(shown, { what: 'Skip Intro inside the opening' });
    let reached = false;
    for (let i = 0; i < 40 && !reached; i++) {
      await b.key('Tab');
      reached = await b.evaluate(() => document.activeElement?.classList.contains('player-skipintro'));
    }
    assert.ok(reached, 'Tab reaches Skip Intro');
    await b.key('Enter');
    await b.waitFor(() => Math.abs(document.querySelector('.player-stage video').currentTime - 50) < 0.5, { what: 'landed at 50 s' });
    await b.waitFor(away, { what: 'button gone' });
    assert.ok(await b.evaluate(() => document.querySelector('.player-stage').contains(document.activeElement)), 'focus stays in the player');
    const before = await b.evaluate(() => document.querySelector('.player-stage video').paused);
    await b.key(' ');
    await b.waitFor((was) => document.querySelector('.player-stage video').paused !== was, { what: 'Space toggles play' }, before);
    assert.deepEqual(await b.errors(), []);
  } finally { await b.close(); }
});

for (const [name, intro] of [['null', null], ['an old server', OLD]]) {
  test('S3 no confident opening (' + name + '): no button, no error', { skip }, async () => {
    const b = await open({ width: 390, height: 844 }, { touch: true, intro });
    try {
      for (const s of [0, 25, 45, 60]) {
        await at(b, s);
        await wait(300);
        assert.ok(await b.evaluate(away), 'no button at ' + s + ' s');
      }
      assert.ok(await b.evaluate(() => !!document.querySelector('.player-stage video')));
      assert.deepEqual(await b.errors(), []);
    } finally { await b.close(); }
  });
}
