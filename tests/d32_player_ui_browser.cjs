'use strict';
// Day 32 (user team P2-3, P2-4) in a real browser (headless Chrome at phone sizes with touch; tests/sheet_browser.js).
// The player's controls on a portrait phone, and the Fit / Fill choice across a reload. The film is a 2 s black WebM.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d32_player_ui_browser.cjs. Skipped without Chrome or Chromium.
// A1  Portrait phone: the Options popover opens clear of the time and the scrubber (it sat on top of both).
// A2  Sound's visible label and its accessible name are the same words, and both say Unmute while muted.
// F1  Sideways on a phone, Fill survives a reload (localStorage clearstream.player.fill); so does Fit.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const MEDIA = { id: 42, title: 'Sandbox.Film.mkv', rel_path: 'Films/Sandbox.Film.mkv', kind: 'video', size: 2e9, mime: 'video/mp4', mtime: 1 };
const INFO = { mode: 'direct', reason: 'Plays as it is', duration: 5844, video: { codec: 'h264' }, convertible: true, audio: [{ codec: 'aac', channels: 2 }] };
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
const fillShown = () => {
  const x = [...document.querySelectorAll('.player-controls .icon-btn')].find((y) => /^(Fill screen|Fit to screen)$/.test(y.getAttribute('aria-label') ?? ''));
  return !!x && !x.hidden && x.getBoundingClientRect().width > 0;
};
const fillBtn = () => {
  const r = [...document.querySelectorAll('.player-controls .icon-btn')].find((y) => /^(Fill screen|Fit to screen)$/.test(y.getAttribute('aria-label') ?? '')).getBoundingClientRect();
  return { x: r.x + r.width / 2, y: r.y + r.height / 2 };
};
const isFilled = () => document.querySelector('.player-stage').classList.contains('is-fill');
const tap = async (b, { x, y }) => {
  await b.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x, y }] });
  await wait(50);
  await b.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
  await wait(400);
};
const reload = async (b) => {
  await b.send('Page.reload', {});
  await wait(300);
  await b.waitFor(() => document.querySelector('dialog[open] .player-stage video')?.readyState >= 1, { what: 'metadata after the reload' });
};

test('A1. portrait phone: the Options popover sits clear of the time and the scrubber', { skip }, async () => {
  const b = await phone({ width: 390, height: 844 });
  try {
    await b.evaluate(() => document.querySelector('.player-controls [aria-haspopup="menu"]').click());
    await wait(300);
    const r = await b.evaluate(() => {
      const box = (s) => document.querySelector(s).getBoundingClientRect().toJSON();
      const menu = [...document.querySelectorAll('.player-menu')].find((m) => !m.hidden);
      return { menu: menu && menu.getBoundingClientRect().toJSON(), scrub: box('.player-scrub'), time: box('.player-time'), seek: box('.player-seek') };
    });
    assert.ok(r.menu, 'the popover opened');
    for (const part of ['scrub', 'time', 'seek'])
      assert.ok(r.menu.bottom <= r[part].top + 1, `popover bottom ${r.menu.bottom} is above the ${part} (top ${r[part].top})`);
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('A2. Sound: the visible label and the accessible name are the same words, and both follow muting', { skip }, async () => {
  const b = await phone({ width: 390, height: 844 });
  try {
    const names = () => b.evaluate(() => {
      const x = document.querySelector('.player-sound .icon-btn');
      return { name: x.getAttribute('aria-label'), shown: getComputedStyle(x, '::after').content.replace(/^"|"$/g, '') };
    });
    const before = await names();
    assert.equal(before.name, before.shown, 'label in name');
    assert.equal(before.name, 'Mute');
    await b.evaluate(() => document.querySelector('.player-sound .icon-btn').click());
    await wait(300);
    const after = await names();
    assert.deepEqual(after, { name: 'Unmute', shown: 'Unmute' });
  } finally {
    await b.close();
  }
});

test('F1. sideways on a phone, the Fit / Fill choice is still there after a reload', { skip }, async () => {
  const b = await phone({ width: 844, height: 390 });
  try {
    await b.waitFor(fillShown, { what: 'the Fill button', timeout: 3000 });
    await tap(b, await b.evaluate(fillBtn));
    assert.equal(await b.evaluate(isFilled), true, 'filled');
    await reload(b);
    await b.waitFor(fillShown, { what: 'the Fill button after the reload', timeout: 3000 });
    assert.equal(await b.evaluate(isFilled), true, 'Fill is still on after a reload');
    await tap(b, await b.evaluate(fillBtn));
    assert.equal(await b.evaluate(isFilled), false, 'fitted');
    await reload(b);
    await b.waitFor(fillShown, { what: 'the Fill button after the second reload', timeout: 3000 });
    assert.equal(await b.evaluate(isFilled), false, 'Fit is still on after a reload');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});
