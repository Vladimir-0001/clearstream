'use strict';
// Riptide 25 (docs/GET-AND-PLAY.md "Pause source"). The real openPlayer in the shared harness, its element firing its
// own play/pause events (mediaEvents). The `resume` report says what paused the film (`paused_by`), so a phone's
// pause right after a return from the lock screen shows apart from the viewer's own Pause in production's log.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/r25_pause_source.cjs
// P1  the player's Pause button: "button"
// P2  the element paused by the browser (WebKit, Apple's fullscreen controls; no call of the page's): "system"
// P3  the element paused while the page is out of sight: "hidden"
// P4  the page's own pause() during the start: the start report says "hold"; a clean start says null
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

// The start report comes from the start's audio check, which the harness ignores unless asked (as tests/d22_player.cjs N1).
const ignore = harness.IGNORED.filter((n) => n !== 'audioCheck');
const CHROME = { vendor: 'Google Inc.', userAgent: 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/142.0 Safari/537.36' };

// The film plays (hls.js, 200 s buffered), its reports kept in `t.posts`.
async function film() {
  const t = harness.player({ position: 600, info: { mode: 'remux', duration: 5400 }, mediaEvents: true, ignore,
    context: { navigator: CHROME } });
  t.posts = [];
  const base = t.ctx.api;
  t.ctx.api = (url, opts = {}) => {
    if (opts.method === 'POST' && url.endsWith('/diagnostic')) t.posts.push(opts.json);
    return base(url, opts);
  };
  await t.open(); await t.answer();
  const v = t.video();
  Object.assign(v, { readyState: 4, seeking: false, buffered: { length: 1, start: () => 0, end: () => 200 } });
  await t.plays(10);
  // The browser's own pause: the element's, not the page's el.pause (the player counts its own calls there).
  t.systemPause = async () => { Object.getPrototypeOf(v).pause.call(v); await t.flush(); };
  t.button = async (label) => {
    const btn = t.elements.find((e) => e.tag === 'button' && !e.hidden && t.labelOf(e) === label);
    assert.ok(btn, `a ${label} button (${t.buttons()})`);
    btn.emit('click', { target: btn });
    await t.flush();
  };
  // Play after a 20 s pause; the picture moves on; the resume report.
  t.resumes = async () => {
    await t.advance(20_000);
    t.posts.length = 0;
    await t.button('Play');
    v.currentTime += 0.5;
    await t.advance(200);
    const reports = t.posts.filter((x) => x.event === 'resume');
    assert.equal(reports.length, 1, `one resume report: ${JSON.stringify(t.posts)}`);
    return reports[0];
  };
  return t;
}

test('P1. the player\'s Pause button: paused_by "button"', async () => {
  const t = await film();
  await t.button('Pause');
  assert.equal(t.video().paused, true);
  assert.equal((await t.resumes()).paused_by, 'button');
});

test('P2. a pause by the browser, with no press: paused_by "system"', async () => {
  const t = await film();
  await t.systemPause();
  assert.equal((await t.resumes()).paused_by, 'system', 'before: no source');
  // The next pause is read on its own: the viewer's Pause after it says "button".
  await t.button('Pause');
  assert.equal((await t.resumes()).paused_by, 'button');
  await t.systemPause();
  assert.equal((await t.resumes()).paused_by, 'system', 'a press before the play is not counted again');
});

test('P3. a pause while the page is out of sight: paused_by "hidden"', async () => {
  const t = await film();
  t.ctx.document.hidden = true;
  await t.systemPause();
  t.ctx.document.hidden = false;
  assert.equal((await t.resumes()).paused_by, 'hidden');
});

test('P4. the start report: null on a clean start; "hold" for the page\'s own pause before the picture', async () => {
  const clean = await film();
  const run = (t) => { t.video().currentTime = 10.3; t.video().emit('timeupdate'); }; // #252: the report waits for the clock
  run(clean);
  await clean.advance(7000);
  const [start] = clean.posts.filter((x) => x.event === 'start');
  assert.ok(start, `a start report: ${JSON.stringify(clean.posts)}`);
  assert.equal(start.paused_by, null);
  const held = harness.player({ position: 600, info: { mode: 'remux', duration: 5400 }, mediaEvents: true, ignore,
    context: { navigator: CHROME } });
  held.posts = [];
  const base = held.ctx.api;
  held.ctx.api = (url, opts = {}) => {
    if (opts.method === 'POST' && url.endsWith('/diagnostic')) held.posts.push(opts.json);
    return base(url, opts);
  };
  await held.open(); await held.answer();
  const v = held.video();
  Object.assign(v, { readyState: 4, seeking: false, buffered: { length: 1, start: () => 0, end: () => 200 } });
  v.paused = false;
  v.pause(); // the page's own (the wrapper the player put on its element), before the first frame
  await held.flush();
  await held.plays(10);
  run(held);
  await held.advance(7000);
  const [report] = held.posts.filter((x) => x.event === 'start');
  assert.ok(report, `a start report: ${JSON.stringify(held.posts)}`);
  assert.equal(report.paused_by, 'hold');
});
