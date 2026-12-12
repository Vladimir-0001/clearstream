'use strict';
// Day 32 review round 2 (S3): the status line's Details control, in real Chrome (tests/sheet_browser.js). A status with
// facts is a calm sentence, a real button and the facts behind it. The fake DOM of the node tests has no focus and no
// closest(), so this is the render test: the whole app, the real keyboard.
// The start's session ask is held back (a library slow to answer, before the first frame): at 20 s it is late, the page
// asks /healthz, which answers, and the player says "Still getting it ready…" with the numbers behind Details. The
// ask goes again; /healthz now answers with an error, and the same nodes carry the next facts.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d32_player_details_browser.cjs. Skipped without Chrome or Chromium.
// D1  Tab reaches Details; Space opens the facts instead of pausing the film; Enter closes them
// D2  its tap target is at least 44 px; a touch tap opens the facts and does not pause the film
// D3  the facts open, focus on the button: the next facts (the ask going late again) land under the same button, the
//     facts stay open and the focus stays
// (one page for all three: the first words come at 20 s)
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome, reply } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const MEDIA = { id: 42, title: 'Sandbox.Film.mkv', rel_path: 'Films/Sandbox.Film.mkv', kind: 'video', size: 2e9, mime: 'video/x-matroska', mtime: 1 };
const INFO = { mode: 'remux', reason: 'Plays after a remux', duration: 5844, video: { codec: 'h264' }, convertible: true, audio: [{ codec: 'aac', channels: 2 }] };
// What the page counts: the film asked to play or pause (a Space that reached the shortcuts would call toggle).
const COUNT = `(() => {
  window.__sbxToggles = 0;
  for (const m of ['play', 'pause']) {
    const f = HTMLMediaElement.prototype[m];
    HTMLMediaElement.prototype[m] = function () { window.__sbxToggles++; return f.apply(this, arguments); };
  }
})();`;

const state = () => document.querySelector('#player-note') && ({
  say: document.querySelector('#player-note > span').textContent,
  open: document.querySelector('.player-more').getAttribute('aria-expanded'),
  facts: document.querySelector('.player-facts').hidden ? '' : document.querySelector('.player-facts').textContent,
  toggles: window.__sbxToggles,
  onButton: document.activeElement === document.querySelector('.player-more') });

test('D. the Details control: keyboard, touch target and tap, and focus through a status update', { skip, timeout: 120000 }, async () => {
  let release = () => {};
  const gate = new Promise((r) => { release = r; });
  let healthy = true;
  const b = await launch({ viewport: { width: 390, height: 844 }, mobile: true, answers: {
    '/api/media/42': MEDIA, '/api/media/42/playback-info': INFO, '/api/playback/42': { position: 0, duration: 0 },
    '/healthz': () => (healthy ? { ok: true } : reply(503, { detail: 'down' })),
    '/api/media/42/hls': () => gate.then(() => reply(503, { detail: 'busy' })) } });
  try {
    await b.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 });
    await b.send('Page.addScriptToEvaluateOnNewDocument', { source: COUNT });
    await b.open('#/watch/42');
    await b.waitFor(() => document.querySelector('#player-dialog #player-note .player-more'), { what: 'the status with Details', timeout: 40000 });
    healthy = false; // the next time the ask is late the library answers with an error
    const before = await b.evaluate(state);
    assert.equal(before.say, 'Still getting it ready…', 'before the first frame: nothing to "pick up"');
    assert.equal(before.facts, '', 'the facts are behind Details');

    // D1: the keyboard
    let at = null;
    for (let i = 0; i < 40 && at?.name !== 'Details'; i++) at = (await b.tab(1))[0];
    assert.equal(at?.name, 'Details', 'Tab reaches it');
    await b.key('Space');
    await wait(150);
    const opened = await b.evaluate(state);
    assert.equal(opened.open, 'true');
    assert.match(opened.facts, /library|answer/i, opened.facts);
    assert.equal(opened.toggles, before.toggles, 'Space opened the facts and did not play or pause the film');
    await b.key('Enter');
    await wait(150);
    const closed = await b.evaluate(state);
    assert.equal(closed.open, 'false');
    assert.equal(closed.facts, '');
    assert.equal(closed.toggles, before.toggles, 'nor did Enter');

    // D2: touch
    const r = await b.evaluate(() => { const x = document.querySelector('.player-more').getBoundingClientRect(); return { w: x.width, h: x.height, x: x.x + x.width / 2, y: x.y + x.height / 2 }; });
    assert.ok(r.w >= 44 && r.h >= 44, `the target is ${r.w} × ${r.h}`);
    await b.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x: r.x, y: r.y }] });
    await wait(50);
    await b.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
    await wait(400);
    const tapped = await b.evaluate(state);
    assert.equal(tapped.open, 'true', 'the tap opened the facts');
    assert.equal(tapped.toggles, before.toggles, 'the tap did not play or pause the film');

    // D3: the next facts, under the same button
    await b.evaluate(() => { window.__btn = document.querySelector('.player-more'); document.querySelector('.player-more').focus(); });
    const was = (await b.evaluate(state)).facts;
    await b.waitFor((f) => document.querySelector('.player-facts')?.textContent !== f, { what: 'the next facts (the ask going late again)', timeout: 60000 }, was);
    await wait(200);
    const after = await b.evaluate(() => ({ same: document.querySelector('.player-more') === window.__btn, say: document.querySelector('#player-note > span').textContent,
      facts: document.querySelector('.player-facts').textContent, open: window.__btn.getAttribute('aria-expanded'),
      focused: document.activeElement === window.__btn, shown: !document.querySelector('.player-facts').hidden }));
    assert.ok(after.same, 'the same button (not rebuilt)');
    assert.equal(after.open, 'true');
    assert.ok(after.shown, 'the facts stay open');
    assert.ok(after.focused, 'the focus stays on the button');
    assert.notEqual(after.facts, was);
    assert.ok(!/pick up where you were/.test(after.say), `before the first frame: ${after.say}`);
    assert.deepEqual(await b.errors(), []);
  } finally {
    release();
    await b.close();
  }
});
