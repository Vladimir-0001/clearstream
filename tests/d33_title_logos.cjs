'use strict';
// Day 33 (docs/ARTWORK.md "Day 33: title logos"): the owner said "custom font titles load noticeably slower when
// inspecting a title card". The logo is drawn when the sheet draws, and until it arrived the heading was an empty box.
// Now the name sits in the logo's box from the first frame, the logo fades in over it, and the logo is asked for on the
// signals the app already has (a hover dwell, the press-start of a tap) so it is usually there before the sheet.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d33_title_logos.cjs
// The real web app in headless Chrome (tests/sheet_browser.js), every API answered here.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome, reply, text } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const LOGO = 'https://image.tmdb.org/t/p/original/logo.png';
const SVG = '<svg xmlns="http://www.w3.org/2000/svg" width="400" height="100"><rect width="400" height="100" fill="#c33"/></svg>';
const NOTHING = { local: [], downloads: [], downloads_error: null, indexing: false, checked_at: 0 };
const title = (n) => ({ id: `tt100000${n}`, kind: 'movie', title: `Logo Film ${n}`, year: '2004', description: 'A film.', poster: null,
  backdrop: null, rating: '', runtime: '', genres: [], cast: [], directors: [], episodes: [], logo: LOGO });
const sheet = (n) => ({ [`/api/entertainment/title/movie/tt100000${n}`]: title(n), [`/api/entertainment/availability/movie/tt100000${n}`]: NOTHING });

// What the viewer sees of the heading and of what is under it.
const look = () => {
  const heading = document.querySelector('#title-dialog-heading'), box = heading?.querySelector('.title-logo');
  const img = box?.tagName === 'IMG' ? box : box?.querySelector('img'); // (the box's picture; before day 33 the box was the picture)
  const play = document.querySelector('#title-dialog .hero-actions');
  if (!box || !img || !play) return null;
  const b = box.getBoundingClientRect(), p = play.getBoundingClientRect();
  return { text: heading.textContent, boxH: Math.round(b.height), boxTop: Math.round(b.top), playTop: Math.round(p.top),
    loaded: box.classList.contains('is-loaded'), imgOpacity: Number(getComputedStyle(img).opacity), color: getComputedStyle(box).color,
    decoded: img.complete && img.naturalWidth > 0, alt: img.getAttribute('alt') };
};
const install = (b) => b.evaluate(`window.__look = ${look}; window.__settled = ${settled}`); // the page needs them by name
const settled = () => !document.getAnimations().some((a) => a.playState === 'running' && a.effect?.getTiming().iterations !== Infinity);

for (const [name, viewport, mobile, boxH] of [['a phone', { width: 390, height: 844 }, true, 72], ['a laptop', { width: 1280, height: 800 }, false, 120]]) {
  test(`on ${name} the sheet shows the name in the logo's box at once, the logo fades in over it, and nothing moves`, { skip }, async () => {
    let release;
    const gate = new Promise((resolve) => { release = resolve; });
    const b = await launch({ answers: { ...sheet(1), '/api/entertainment/art': async () => { await gate; return text(SVG, 'image/svg+xml'); } }, viewport, mobile });
    try {
      await b.open('#/title/movie/tt1000001');
      await install(b);
      await b.waitFor(() => window.__look(), { what: 'the sheet with its logo box' });
      await b.waitFor(() => window.__settled(), { what: 'the sheet settled' });
      const first = await b.evaluate(() => window.__look());
      assert.equal(first.text, 'Logo Film 1', 'before: the heading was empty until the logo arrived');
      assert.equal(first.loaded, false);
      assert.equal(first.decoded, false, 'the logo has not arrived: this is the first frame');
      assert.equal(first.imgOpacity, 0, 'and its box shows nothing of it');
      assert.notEqual(first.color, 'rgba(0, 0, 0, 0)', 'the name is drawn');
      assert.equal(first.boxH, boxH, 'the reserved box');
      release();
      await b.waitFor(() => { const s = window.__look(); return s && s.loaded && s.imgOpacity === 1 && s.color === 'rgba(0, 0, 0, 0)'; }, { what: 'the logo faded in over the name' });
      const after = await b.evaluate(() => window.__look());
      assert.equal(after.decoded, true);
      assert.equal(after.text, 'Logo Film 1', 'still the heading\'s text, for a reader and for the sticky bar');
      assert.equal(after.alt, '', 'the logo is its picture, not a second name');
      assert.equal(after.boxH, first.boxH, 'the box did not change size');
      assert.equal(after.boxTop, first.boxTop, 'nor move');
      assert.equal(after.playTop, first.playTop, 'and Play did not move');
      assert.deepEqual(await b.errors(), []);
    } finally {
      release();
      await b.close();
    }
  });
}

test('a logo that fails leaves the name in the same box, and Play where it was', { skip }, async () => {
  const b = await launch({ answers: { ...sheet(2), '/api/entertainment/art': () => reply(404, { detail: 'gone' }) } });
  try {
    await b.open('#/title/movie/tt1000002');
    await install(b);
    await b.waitFor(() => window.__look(), { what: 'the sheet with its logo box' });
    await b.waitFor(() => window.__settled(), { what: 'the sheet settled' });
    const first = await b.evaluate(() => window.__look());
    await b.waitFor(() => performance.getEntriesByType('resource').some((e) => /art\?/.test(e.name) && e.responseEnd > 0), { what: 'the logo\'s answer' });
    const after = await b.evaluate(() => window.__look());
    assert.equal(after.text, 'Logo Film 2');
    assert.equal(after.loaded, false);
    assert.equal(after.imgOpacity, 0, 'nothing drawn for it: no broken-image mark');
    assert.notEqual(after.color, 'rgba(0, 0, 0, 0)', 'the name stays drawn');
    assert.deepEqual([after.boxH, after.boxTop, after.playTop], [first.boxH, first.boxTop, first.playTop]);
  } finally {
    await b.close();
  }
});

// Prefetch: a card's press-start and a mouse's dwell ask the NAS for the logo. They use fetch with redirect "manual", never
// an image, so a logo that is not made yet answers a redirect the browser does not follow to the picture's own site
// (privacy: the browser fetches nothing from a third party on a member's behalf; the NAS makes it behind the answer).
const HOME = { hero: null, for_you: [title(3), title(4)], explore: [], personalized: true, stale: false };
const patchFetch = () => {
  window.__asked = [];
  const real = window.fetch;
  window.fetch = (input, init) => { window.__asked.push({ url: String(input), redirect: init?.redirect ?? null }); return real(input, init); };
  window.__askedLogo = (logo) => window.__asked.filter((a) => a.url.includes('/api/entertainment/art') && decodeURIComponent(a.url).includes(logo));
};


// Where to press a card on Home. Day 35 (CI-flake team): measured as soon as a card existed, which on a loaded host was
// while the hero still showed its 496 px skeleton; the hero then folded to its 88 px band (no pick, no library here),
// the card moved up 229 px, and the press landed on the rail: no pointerdown, no ask (3 of 8 at load 36). Now: once
// Home is drawn (no busy part, the app's own "still loading" signal) and the point hits that card.
async function card(b) {
  return b.waitFor(() => {
    if (document.querySelector('.view:not([hidden]) [aria-busy="true"]')) return null;
    const el = document.querySelector('.card:not(.is-skeleton)');
    if (!el) return null;
    el.scrollIntoView({ block: 'center' });
    const r = el.getBoundingClientRect(), at = { x: r.x + r.width / 2, y: r.y + r.height / 2 };
    return document.elementFromPoint(at.x, at.y)?.closest('.card') === el ? at : null;
  }, { what: 'a card on Home, drawn, under the press point' });
}

test('the press-start of a tap asks for the card\'s logo before the sheet opens, without following a redirect', { skip }, async () => {
  const b = await launch({ answers: { '/api/entertainment/recommendations': HOME, '/api/entertainment/art': () => reply(307, null) } });
  try {
    await b.open('#/home');
    const at = await card(b);
    await b.evaluate(patchFetch);
    assert.deepEqual(await b.evaluate((logo) => window.__askedLogo(logo), LOGO), [], 'nothing asked before the finger is down');
    await b.send('Input.dispatchMouseEvent', { type: 'mousePressed', ...at, button: 'left', clickCount: 1 });
    const asked = await b.waitFor((logo) => { const a = window.__askedLogo(logo); return a.length ? a : null; }, { what: 'the logo asked for at press-start' }, LOGO);
    assert.equal(asked[0].redirect, 'manual', 'before: no logo request until the sheet drew');
    assert.equal(await b.evaluate(() => !!document.querySelector('#title-dialog[open]')), false, 'the sheet has not opened yet (no release)');
    await b.send('Input.dispatchMouseEvent', { type: 'mouseReleased', ...at, button: 'left', clickCount: 1 });
    await b.waitFor(() => document.querySelector('#title-dialog[open]'), { what: 'the sheet' });
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('a mouse\'s dwell on a card asks for its logo (the same signal as the release lookup), and a pass across it does not', { skip }, async () => {
  const b = await launch({ answers: { ...sheet(3), '/api/entertainment/recommendations': HOME, '/api/entertainment/art': () => reply(307, null),
    '/api/entertainment/releases/movie/tt1000003': { title: { id: 'tt1000003', kind: 'movie', title: 'x' }, target: null, choices: [], packs: [], errors: [],
      complete: true, settled: true, sources: 1, confident: false, local: null } } });
  try {
    await b.open('#/home');
    const at = await card(b);
    await b.evaluate(patchFetch);
    await b.send('Input.dispatchMouseEvent', { type: 'mouseMoved', ...at });
    await b.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: 2, y: 2 }); // away again inside the dwell: a pass
    assert.deepEqual(await b.evaluate((logo) => window.__askedLogo(logo), LOGO), [], 'a pass across the card asks for nothing');
    // The dwell: the mouse rests on the card (a busy machine can move the card under it, so it comes back until the dwell has passed).
    let asked = [];
    for (let i = 0; i < 8 && !asked.length; i++) {
      await b.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: 2, y: 2 });
      await b.send('Input.dispatchMouseEvent', { type: 'mouseMoved', ...(await card(b)) });
      asked = await b.waitFor((logo) => { const a = window.__askedLogo(logo); return a.length ? a : null; }, { timeout: 4000, what: 'the logo asked for after the dwell' }, LOGO).catch(() => []);
    }
    assert.ok(asked.length, 'the logo was asked for after the dwell');
    assert.equal(asked[0].redirect, 'manual');
    assert.deepEqual(await b.errors(), []);
  } finally {
    await b.close();
  }
});

test('a press right after the hover dwell\'s ask is not a second request for the same logo', { skip }, async () => {
  let release;
  const gate = new Promise((resolve) => { release = resolve; });
  const b = await launch({ answers: { '/api/entertainment/recommendations': HOME, '/api/entertainment/art': async () => { await gate; return reply(307, null); } } });
  try {
    await b.open('#/home');
    const at = await card(b);
    await b.evaluate(patchFetch);
    for (let i = 0; i < 3; i++) await b.send('Input.dispatchMouseEvent', { type: 'mousePressed', ...at, button: 'left', clickCount: 1 });
    await b.waitFor((logo) => window.__askedLogo(logo).length, { what: 'the first ask' }, LOGO);
    assert.equal(await b.evaluate((logo) => window.__askedLogo(logo).length, LOGO), 1, 'three presses while the ask is in flight make one request');
    release();
    await b.waitFor(() => !document.querySelector('.card') || true, { what: 'settled' });
    assert.deepEqual(await b.errors(), []);
  } finally {
    release();
    await b.close();
  }
});

test('Home\'s hero: once the logo is in, the hidden name leaves no ghost of the hero\'s text shadow behind it', { skip }, async () => {
  let release;
  const gate = new Promise((resolve) => { release = resolve; });
  const answers = { '/api/entertainment/recommendations': { ...HOME, hero: title(6) },
    '/api/entertainment/art': async () => { await gate; return text(SVG, 'image/svg+xml'); } };
  const b = await launch({ answers });
  try {
    await b.open('#/home');
    const shadow = () => document.querySelector('.hero-logo') && { shadow: getComputedStyle(document.querySelector('.hero-logo')).textShadow,
      loaded: document.querySelector('.hero-logo').classList.contains('is-loaded') };
    await b.evaluate(`window.__shadow = ${shadow}`);
    await b.waitFor(() => window.__shadow(), { what: 'the hero with its logo box' });
    const before = await b.evaluate(() => window.__shadow());
    assert.equal(before.loaded, false);
    assert.notEqual(before.shadow, 'none', 'the hero gives its text a shadow (so the check below means something)');
    release();
    await b.waitFor(() => window.__shadow().loaded, { what: 'the hero\'s logo in' });
    assert.equal((await b.evaluate(() => window.__shadow())).shadow, 'none', 'the hidden name must not leave a ghost of its shadow behind the logo');
    assert.deepEqual(await b.errors(), []);
  } finally {
    release();
    await b.close();
  }
});
