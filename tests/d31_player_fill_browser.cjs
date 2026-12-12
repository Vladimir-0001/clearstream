'use strict';
// Day 31 in a real browser (headless Chrome at phone sizes with touch; tests/sheet_browser.js). The geometry the harness
// test (d31_player_fill.cjs) cannot see: what Fill does to the picture's real size, a real two-finger pinch, and the
// app bar that turned solid. The film is a 2 s black 32×18 WebM (16:9), as tests/d29_pip.cjs uses.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d31_player_fill_browser.cjs. Skipped without Chrome or Chromium.
// B1  Sideways on a phone (844×390) Fill makes the picture cover the whole stage (its width, 844, and more than its
//     height); Fit is the letterbox again; the head and the controls stay where they were.
// B2  A real pinch (two touch points) out fills and in fits, and the page itself never zooms.
// B3  Portrait phone, and a desktop: no Fill button.
// B4  The app bar is solid once content is under it (the ghost "Get & play" buttons above CLEARSTREAM, owner's screenshot):
//     on a portrait phone the glass bar's near-opaque ::before band (day 37: B4 read the bar's own colour, none there).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const MEDIA = { id: 42, title: 'Sandbox.Film.mkv', rel_path: 'Films/Sandbox.Film.mkv', kind: 'video', size: 2e9, mime: 'video/mp4', mtime: 1 };
const INFO = { mode: 'direct', reason: 'Plays as it is', duration: 5844, video: { codec: 'h264' }, convertible: true, audio: [{ codec: 'aac', channels: 2 }] };
// pragma: allowlist nextline secret
const WEBM = 'GkXfo59ChoEBQveBAULygQRC84EIQoKEd2VibUKHgQJChYECGFOAZwEAAAAAAAKIEU2bdLpNu4tTq4QVSalmU6yBoU27i1OrhBZUrmtTrIHGTbuMU6uEElTDZ1OsggEQTbuMU6uEHFO7a1OsggJy7AEAAAAAAABZAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAVSalmoCrXsYMPQkBNgIRMYXZmV0GETGF2ZkSJiECfQAAAAAAAFlSua8WuAQAAAAAAADzXgQFzxYgAAAAAAAAAAZyBACK1nIN1bmSGhVZfVlA4g4EBI+ODhAvrwgDgAQAAAAAAAAmwgSC6gRKagQISVMNn33NzAQAAAAAAAFVjwItjxYgAAAAAAAAAAWfIAQAAAAAAABhFo4dFTkNPREVSRIeLTGF2YyBsaWJ2cHhnyKJFo4hEVVJBVElPTkSHlDAwOjAwOjAyLjAwMDAwMDAwMAAAH0O2dUD454EAo6SBAACAMAIAnQEqIAASAABHCIWFiIWEiAICAAeQ88nA/v+rUICjlYEAyACxAQABEBAAGAAYWC/0AAhwAKOVgQGQALEBAAEQEAAYABhYL/QACHAAo5WBAlgAsQEAARAQABgAGFgv9AAIcACjlYEDIACxAQABEBAAGAAYWC/0AAhwAKOVgQPoALEBAAEQEAAYABhYL/QACHAAo5WBBLAAsQEAARAQABgAGFgv9AAIcACjlYEFeACxAQABEBAUYABhYL/QACHAAKOVgQZAALEBAAEQEAAYABhYL/QACHAAo5WBBwgAsQEAARAQABgAGFgv9AAIcAAcU7trkbuPs4EAt4r3gQHxggF08IED';
const FILE = `(() => {
  const url = 'data:video/webm;base64,${WEBM}', d = Object.getOwnPropertyDescriptor(HTMLMediaElement.prototype, 'src');
  Object.defineProperty(HTMLMediaElement.prototype, 'src', { configurable: true, get() { return d.get.call(this); },
    set(v) { d.set.call(this, String(v).includes('/stream') ? url : v); } });
})();`;

async function phone(viewport, { touch = true } = {}) {
  const b = await launch({ viewport, mobile: touch, answers: {
    '/api/media/42': MEDIA, '/api/media/42/playback-info': INFO, '/api/playback/42': { position: 0, duration: 0 } } });
  try {
    if (touch) await b.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 });
    await b.send('Page.addScriptToEvaluateOnNewDocument', { source: FILE });
    await b.open('#/watch/42');
    await b.waitFor(() => document.querySelector('dialog[open] .player-stage video')?.readyState >= 1, { what: 'metadata' });
    await b.evaluate(() => localStorage.removeItem('clearstream.player.fill'));
    return b;
  } catch (e) {
    await b.close();
    throw e;
  }
}
// (each runs in the page as its own source, so none calls another)
const shown = () => {
  const x = [...document.querySelectorAll('.player-controls .icon-btn')].find((y) => /^(Fill screen|Fit to screen)$/.test(y.getAttribute('aria-label') ?? ''));
  return !!x && !x.hidden && x.getBoundingClientRect().width > 0;
};
const buttonAt = () => {
  const r = [...document.querySelectorAll('.player-controls .icon-btn')].find((y) => /^(Fill screen|Fit to screen)$/.test(y.getAttribute('aria-label') ?? '')).getBoundingClientRect();
  return { x: r.x + r.width / 2, y: r.y + r.height / 2 };
};
const buttonLabel = () => [...document.querySelectorAll('.player-controls .icon-btn')].find((y) => /^(Fill screen|Fit to screen)$/.test(y.getAttribute('aria-label') ?? '')).getAttribute('aria-label');
// The picture as the viewer sees it: the video's box (scaled by Fill) and the film's 16:9 letterboxed inside it.
const picture = () => {
  const v = document.querySelector('.player-stage video'), r = v.getBoundingClientRect(), film = v.videoWidth / v.videoHeight;
  const w = Math.min(r.width, r.height * film), h = w / film;
  return { w, h, stageW: innerWidth, stageH: innerHeight, scale: visualViewport.scale, filled: document.querySelector('.player-stage').classList.contains('is-fill') };
};
const parts = () => ({ head: document.querySelector('.player-head').getBoundingClientRect().toJSON(),
  controls: document.querySelector('.player-controls').getBoundingClientRect().toJSON() });
const tap = async (b, { x, y }) => {
  await b.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x, y }] });
  await wait(50);
  await b.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
  await wait(400);
};
// Two real fingers: start `from` px apart, end `to` apart, in steps.
const pinch = async (b, from, to) => {
  const at = (s) => [{ x: 422 - s / 2, y: 195, id: 1 }, { x: 422 + s / 2, y: 195, id: 2 }];
  await b.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: at(from) });
  for (let i = 1; i <= 6; i++) { await b.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: at(from + ((to - from) * i) / 6) }); await wait(30); }
  await b.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
  await wait(400);
};

test('B1. sideways on a phone, Fill covers the whole stage and Fit is the letterbox again', { skip }, async () => {
  const b = await phone({ width: 844, height: 390 });
  try {
    await b.waitFor(shown, { what: 'the Fill button', timeout: 3000 });
    const fit = await b.evaluate(picture), before = await b.evaluate(parts);
    assert.equal(fit.filled, false);
    assert.ok(fit.w < 700 && Math.abs(fit.h - 390) < 2, `Fit: 390 high, ${fit.w.toFixed(0)} wide, with bars at the sides`);
    await tap(b, await b.evaluate(buttonAt));
    const fill = await b.evaluate(picture);
    assert.equal(fill.filled, true);
    assert.ok(Math.abs(fill.w - 844) < 2 && fill.h >= 390, `Fill: ${fill.w.toFixed(0)}×${fill.h.toFixed(0)} covers 844×390`);
    assert.deepEqual(await b.evaluate(parts), before, 'the head and the controls did not move');
    assert.equal(await b.evaluate(buttonLabel), 'Fit to screen');
    assert.equal(await b.evaluate(() => localStorage.getItem('clearstream.player.fill')), '1');
    await tap(b, await b.evaluate(buttonAt));
    const back = await b.evaluate(picture);
    assert.equal(back.filled, false);
    assert.ok(Math.abs(back.w - fit.w) < 2, 'Fit again');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('B2. a real two-finger pinch out fills, pinch in fits, and the page never zooms', { skip }, async () => {
  const b = await phone({ width: 844, height: 390 });
  try {
    await b.waitFor(shown, { what: 'the Fill button', timeout: 3000 });
    assert.equal(await b.evaluate(() => getComputedStyle(document.querySelector('.player-stage')).touchAction), 'pan-x pan-y', 'the stage forbids the browser\'s own pinch-zoom');
    await pinch(b, 80, 240);
    let p = await b.evaluate(picture);
    assert.equal(p.filled, true, 'pinch out fills');
    assert.equal(p.scale, 1, 'the page did not zoom');
    await pinch(b, 240, 80);
    p = await b.evaluate(picture);
    assert.equal(p.filled, false, 'pinch in fits');
    assert.equal(p.scale, 1);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('B3. no Fill button on a portrait phone or a desktop', { skip }, async () => {
  for (const [name, viewport, touch] of [['portrait phone', { width: 390, height: 844 }, true], ['desktop', { width: 1280, height: 800 }, false]]) {
    const b = await phone(viewport, { touch });
    try {
      await wait(500);
      assert.equal(await b.evaluate(shown), false, `${name}: no button`);
      assert.equal((await b.evaluate(picture)).filled, false);
    } finally {
      await b.close();
    }
  }
});

// Day 37 (lean team): B4 failed on every base since the glass top bar (docs/UI.md "Glass top bar", round 3): on a
// portrait phone the bar's own background is `none`, its tint is `::after` and the band once content is under it is
// `::before`, so the bar's backgroundColor (what B4 read) is transparent by design. B4 now checks that band on a phone
// and the bar's own colour on a desktop, where the day-31 rule still paints it.
const bar = () => {
  const el = document.getElementById('appbar'), own = getComputedStyle(el), before = getComputedStyle(el, '::before');
  return { own: own.backgroundColor, tint: getComputedStyle(el, '::after').backgroundImage,
    band: { visible: before.visibility === 'visible' && +before.opacity === 1, image: before.backgroundImage } };
};
const firstAlpha = (image) => { const m = /rgba?\((\d+), (\d+), (\d+)(?:, ([\d.]+))?\)/.exec(image); return m ? +(m[4] ?? 1) : NaN; };

test('B4. the app bar is solid once content is under it', { skip }, async () => {
  const b = await launch({ viewport: { width: 390, height: 844 }, mobile: true });
  try {
    await b.open('#/');
    const top = await b.evaluate(bar);
    await b.evaluate(() => document.getElementById('appbar').classList.add('is-scrolled'));
    await wait(500); // the band's opacity transition
    const scrolled = await b.evaluate(bar);
    assert.equal(top.own, 'rgba(0, 0, 0, 0)', 'a portrait phone draws the bar in its layers, not its own background');
    assert.match(top.tint, /^linear-gradient\(rgba\(10, 10, 12, 0\.9\)/, `at the top, the tint: ${top.tint}`);
    assert.equal(top.band.visible, false, 'at the top the hero shows through: no band');
    assert.equal(scrolled.band.visible, true, 'scrolled, the band is shown');
    assert.ok(firstAlpha(scrolled.band.image) >= 0.97, `scrolled, the band is near-opaque so rows dissolve: ${scrolled.band.image}`);
  } finally {
    await b.close();
  }
  const d = await launch({ viewport: { width: 1280, height: 800 } });
  try {
    await d.open('#/');
    const top = await d.evaluate(bar);
    await d.evaluate(() => document.getElementById('appbar').classList.add('is-scrolled'));
    await wait(500); // its background transition
    const scrolled = await d.evaluate(bar);
    assert.match(top.own, /^rgba\(10, 10, 12, 0\.9\d*\)$/, `a desktop's bar at the top is the translucent bar: ${top.own}`);
    assert.equal(scrolled.own, 'rgb(10, 10, 12)', 'scrolled it is solid, so nothing shows through');
  } finally {
    await d.close();
  }
});
