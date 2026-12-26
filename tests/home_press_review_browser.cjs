'use strict';
// Day 47 R1 review of #803 (docs/HOME-PRESS.md "One press"): a press on Resume while Home's own answers land.
// Home loads with a resume the NAS hasn't seen yet (this browser's, for another film, 520): Home writes it back
// (PUT /api/playback/520) and re-reads Continue. The press goes down on Resume (510) before that write answers. Then,
// with the press still down, the write answers, Continue's re-read answers, the library answers and the hero paints.
// Only then is the press let go of, through Chrome's own input pipeline (trusted events, the browser's own click).
//   - same film (mouse and touch): the press's own Resume is the node still under it; its click starts 510 once.
//   - a re-read that puts 520 first (the press's film is no longer Continue's lead): nothing starts, 510 or 520.
//   - either way the latest Continue (the re-read) is drawn right after the press ends.
//   - a blur during the press ends it: its click starts nothing.
// The review's own probe waited for Continue to be replaced under the pointer before the release; now that replacement
// waits for the press, so these wait for the answers themselves (the network, then two frames), not for the redraw.
// Headless Chrome blurs its window ~3 s after a load with no one there; focus emulation keeps the page focused, so
// the only blur is the test's own.
// Run: nice -n 19 node --test tests/home_press_review_browser.cjs   (CS_STATIC_DIR=<tree>/app/static to run on a base)
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const film = (id, title) => ({
  media: { id, kind: 'video', title, mtime: 1, has_poster: false }, position: 600, duration: 2400, played_at: 1797900000,
  display: { kind: 'movie', title },
});
const HARBOUR = film(510, 'Sandbox Harbour'), PIER = film(520, 'Another Film');
const EMPTY = { items: [], total: 0, page: 1, page_size: 48 };
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
function held(fallback) {
  const asks = [];
  return { answer: () => new Promise((r) => asks.push(r)), asked: () => asks.length, release: () => asks.shift()?.(fallback), all: () => asks.splice(0).forEach((r) => r(fallback)) };
}
// R1 finding 6: the test's Chrome goes when its signal aborts (a step that never settles), not only in its finally.
async function browse(t, options) {
  const b = await launch(options);
  if (t.signal.aborted) await b.close();
  else t.signal.addEventListener('abort', () => b.close(), { once: true });
  await b.send('Emulation.setFocusEmulationEnabled', { enabled: true });
  return b;
}
// `lead`: what Continue's re-read (after the write) answers.
async function home(t, { touch, lead }) {
  let written = false;
  const write = held({}), library = held(EMPTY);
  const answers = {
    '/api/playback/520': (q) => (q.method === 'PUT' ? write.answer().then((r) => { written = true; return r; }) : { server_time: Date.now() / 1000 }),
    '/api/playback': () => (written ? lead : [HARBOUR]),
    '/api/entertainment/recommendations': { hero: null, for_you: [], explore: [] },
    '/api/library?page_size=48': library.answer,
  };
  const storage = { 'clearstream:resume:sbx-member:520': JSON.stringify({ position: 600, duration: 2400, updated_at: 1797900500 }) };
  const b = await browse(t, { answers, storage, ...(touch && { viewport: { width: 390, height: 844 }, mobile: true }) });
  if (touch) await b.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 5 });
  const press = (type, at) => (touch
    ? b.send('Input.dispatchTouchEvent', { type: type ? 'touchStart' : 'touchEnd', touchPoints: type ? [{ x: at.x, y: at.y }] : [] })
    : b.send('Input.dispatchMouseEvent', { type: type ? 'mousePressed' : 'mouseReleased', x: at.x, y: at.y, button: 'left', buttons: type ? 1 : 0, clickCount: 1 }));
  return { b, write, library, down: (at) => press(true, at), up: (at) => press(false, at), done: () => { write.all(); library.all(); } };
}
// Resume (510) still, over a loading hero, with the write out; its node, and a log of the press's events.
const settle = (b) => b.waitFor(async () => {
  const el = document.querySelector('#continue-shelf button[aria-label="Resume Sandbox Harbour"]');
  if (!el || el.closest('.view').getAnimations().some((a) => a.pending || a.playState === 'running')) return false;
  if (!document.querySelector('#home-hero.is-loading')) return false;
  const box = el.getBoundingClientRect(), x = box.x + box.width / 2, y = box.y + box.height / 2;
  for (let i = 0; i < 2; i++) {
    await new Promise(requestAnimationFrame);
    if (el.getBoundingClientRect().y !== box.y || !el.contains(document.elementFromPoint(x, y))) return false;
  }
  window.orig = el;
  window.seen = [];
  for (const type of ['pointerdown', 'pointerup', 'pointercancel', 'click']) addEventListener(type, (e) => window.seen.push(type), true);
  return { x, y };
}, { what: 'a still Resume over a loading hero' });
// `n` answers from `part` are in (resource timing), then two frames.
const answered = (b, part, n) => b.waitFor(async (part, n) => {
  if (performance.getEntriesByType('resource').filter((e) => e.name.endsWith(part) && e.responseEnd > 0).length < n) return false;
  await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
  return true;
}, { what: `${n} answers from ${part}` }, part, n);
const look = (b, at) => b.evaluate((x, y) => {
  const lead = document.querySelector('.continuity-play');
  return {
    same: lead === window.orig, under: !!window.orig.isConnected && window.orig.contains(document.elementFromPoint(x, y)),
    lead: lead?.getAttribute('aria-label'), painted: !document.querySelector('#home-hero').classList.contains('is-loading'),
    seen: window.seen, open: !!document.querySelector('#player-dialog')?.open,
  };
}, at.x, at.y);
const starts = (b) => b.requests.filter((q) => q.path.endsWith('/playback-info')).map((q) => q.path);

// The press goes down, then every answer lands and the hero paints; `meanwhile` runs before the release.
async function acrossTheAnswers(h, meanwhile = async () => {}) {
  const { b } = h;
  await b.open('#/home');
  const at = await settle(b);
  assert.equal(h.write.asked(), 1, 'the write is out before the press');
  const reads = b.requests.filter((q) => q.method === 'GET' && q.path === '/api/playback').length;
  await h.down(at);
  h.write.release();
  await answered(b, '/api/playback/520', 1);
  await answered(b, '/api/playback', reads + 1);
  h.library.release();
  await answered(b, '/api/library?page_size=48', 1);
  await meanwhile(at);
  const during = await look(b, at);
  await h.up(at);
  await wait(400);
  return { at, during, after: await look(b, at) };
}
// While the press was down: every answer landed and the hero painted, and the press's own Resume stayed under it.
function heldNode(r) {
  assert.equal(r.during.painted, true, 'the hero paints its answer during the press');
  assert.equal(r.during.same, true, 'Continue keeps the pressed Resume until the press ends');
  assert.equal(r.during.under, true, 'and it is still under the press');
  assert.equal(r.during.open, false, 'nothing opens before the release');
}

for (const touch of [false, true]) {
  const how = touch ? 'touch' : 'mouse';
  test(`${how}: same film: the write and every answer land during the press; its click starts 510 once`, { skip, timeout: 60000 }, async (t) => {
    const h = await home(t, { touch, lead: [HARBOUR, PIER] });
    try {
      const r = await acrossTheAnswers(h);
      heldNode(r);
      assert.deepEqual(r.after.seen, ['pointerdown', 'pointerup', 'click'], 'one press, one click');
      assert.deepEqual(starts(h.b), ['/api/media/510/playback-info'], 'one start, of the film pressed');
      assert.equal(r.after.open, true, 'the player opened');
      assert.equal(r.after.same, false, 'the re-read is drawn right after the press');
    } finally {
      h.done();
      await h.b.close();
    }
  });
  test(`${how}: the re-read puts another film first during the press: its click starts nothing`, { skip, timeout: 60000 }, async (t) => {
    const h = await home(t, { touch, lead: [PIER, HARBOUR] });
    try {
      const r = await acrossTheAnswers(h);
      heldNode(r);
      assert.equal(r.during.lead, 'Resume Sandbox Harbour', 'the press\'s Resume, not the re-read\'s, is under it');
      assert.deepEqual(starts(h.b), [], 'neither 510 nor 520 starts');
      assert.equal(r.after.open, false, 'no player');
      assert.equal(r.after.lead, 'Resume Another Film', 'the latest Continue is drawn right after the press');
    } finally {
      h.done();
      await h.b.close();
    }
  });
}

test('mouse: a blur during the press ends it: its click starts nothing, and the held Continue is drawn', { skip, timeout: 60000 }, async (t) => {
  const h = await home(t, { touch: false, lead: [HARBOUR, PIER] });
  try {
    const r = await acrossTheAnswers(h, () => h.b.evaluate(() => window.dispatchEvent(new FocusEvent('blur'))));
    assert.equal(r.during.painted, true);
    assert.equal(r.during.same, false, 'the blur let go of the held Continue at once');
    assert.deepEqual(starts(h.b), [], 'nothing starts');
    assert.equal(r.after.open, false);
  } finally {
    h.done();
    await h.b.close();
  }
});
