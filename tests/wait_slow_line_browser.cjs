'use strict';
// Get & play texts pass, lead review of #1127 (docs/UI.md "Search and Get & play texts pass"): a bare spinner reads as
// frozen on a long wait, and at 8 s it said nothing for too long (docs/UI.md "Circles that keep turning"). A calm wait
// is the spinner alone for its first 1.5 s (`.prep-slow`'s animation delay); then one short line with the real step
// fades in at the normal text size, in space kept from the first draw so nothing moves.
// Trouble is words at once. The real web app in headless Chrome (tests/sheet_browser.js), every API answered here, with
// the page's animation clock stopped (CDP Animation.setPlaybackRate 0) until the test moves the line's fade to its end
// (`finish`), so the "before" is never a race with the 1.5 s.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/wait_slow_line_browser.cjs
// Fail-before: CS_STATIC_DIR=<the base tree's app/static> node --test tests/wait_slow_line_browser.cjs
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { launch, chrome } = require('./sheet_browser.js');

const skip = !chrome() && 'no Chrome or Chromium';
const ID = 'tt9000002';
const HASH = 'c'.repeat(40);
const TITLE = { id: ID, kind: 'movie', title: 'Sandbox Film', year: '2020', description: 'A synthetic film.', poster: null,
  backdrop: null, rating: '', runtime: '100 min', genres: [], cast: [], directors: [], country: '', popularity: 5,
  adult: false, trailer: null, episodes: [], disambiguator: null };
// A download going as it should (app/watch.py's availability row), or one stopped part-way that the disk guard holds
// (trouble; tests/d38_resting_wait.cjs's row).
const GOING = { phase: 'downloading', label: 'Downloading', dlspeed: 4e6, wait: { stage: 'downloading', connected: true, peers: 6, age: 40 } };
const HELD = { phase: 'paused', label: 'Paused', dlspeed: 0, wait: { stage: 'paused', connected: true, peers: 0, age: 40, held: 'disk' } };
const row = (as) => ({ hash: HASH, name: 'Sandbox.Film.2020.1080p.mkv', title: 'Sandbox Film', progress: 0.12, size: 2e9,
  season: null, seasons: [], episodes: [], stream: null, added_by: null, ...as });
const avail = (wait) => ({ local: [], downloads: [row(wait)], downloads_error: null, network: null, indexing: false,
  checked_at: 0, version: 'v1' });
const PRIMARY = '#title-dialog[open] .hero-actions .btn-primary';

const look = () => {
  const q = (sel) => document.querySelector(`#player-dialog[open] ${sel}`);
  const box = (n) => { const r = n?.getBoundingClientRect(); return r ? { x: r.x, y: r.y, w: r.width, h: r.height } : null; };
  // The spinner turns (a CSS transform), so its client box grows and shrinks as it spins; where it sits is its centre
  // and its laid-out size, which a turn leaves alone.
  const place = (n) => { const r = n?.getBoundingClientRect(); const c = (v) => Math.round(v * 10) / 10;
    return r ? { cx: c(r.x + r.width / 2), cy: c(r.y + r.height / 2), w: n.offsetWidth, h: n.offsetHeight } : null; };
  const slow = q('.prep-slow'), trouble = q('.prep-seen');
  return {
    slow: slow && { text: slow.textContent, opacity: getComputedStyle(slow).opacity, size: getComputedStyle(slow).fontSize,
      delay: getComputedStyle(slow).animationDelay, box: box(slow) },
    body: getComputedStyle(document.body).fontSize,
    heading: trouble && getComputedStyle(trouble).fontSize,
    trouble: trouble && !trouble.hidden && box(trouble).h > 0 ? trouble.textContent : '',
    spinner: place(q('.prep-body .player-spinner')),
    meter: box(q('.prep-meter')),
  };
};

async function wait(wait, fn) {
  const b = await launch({ viewport: { width: 390, height: 844 }, mobile: true,
    storage: { 'clearstream.rights.sbx-member': '1' },
    answers: { [`/api/entertainment/title/movie/${ID}`]: TITLE, [`/api/entertainment/availability/movie/${ID}`]: () => avail(wait),
      [`/api/torrents/${HASH}/resume`]: { ok: true } } });
  try {
    await b.send('Animation.enable');
    await b.send('Animation.setPlaybackRate', { playbackRate: 0 });
    await b.open(`#/title/movie/${ID}`);
    await b.waitFor((sel) => document.querySelector(sel) && !document.querySelector(sel).classList.contains('is-pending'),
      { what: 'the Play button' }, PRIMARY);
    await b.click(PRIMARY);
    await b.waitFor(() => !!document.querySelector('#player-dialog[open] .prep-slow'), { what: 'the wait' });
    await fn(b);
    assert.deepEqual(await b.errors(), [], 'no page errors');
  } finally {
    await b.close();
  }
}

test('a calm wait: spinner only for 1.5 s, then the real step fades in at the normal size, and nothing moves', { skip }, async () => {
  await wait(GOING, async (b) => {
    // The wait has settled on its step (the first availability answer), still before the 1.5 s.
    await b.waitFor(() => document.querySelector('#player-dialog[open] .prep-slow')?.textContent === 'Downloading the start',
      { what: 'the calm step' });
    const t0 = await b.evaluate(() => performance.now());
    await b.waitFor((t) => performance.now() > t + 1500, { what: 'a moment of the wait' }, t0);
    const before = await b.evaluate(look);
    assert.equal(before.slow.delay, '1.5s', 'the line waits 1.5 s');
    assert.equal(before.trouble, '', 'a calm wait shows no words of trouble');
    assert.equal(before.slow.opacity, '0', 'before 1.5 s: the spinner alone, the line is not seen');
    assert.ok(before.slow.box.h >= 16, `its space is kept from the first draw (${before.slow.box.h}px)`);
    await b.evaluate(() => document.getAnimations().filter((a) => a.animationName === 'prep-slow-in').forEach((a) => a.finish()));
    await b.waitFor(() => getComputedStyle(document.querySelector('#player-dialog[open] .prep-slow')).opacity === '1',
      { what: 'the line faded in' });
    const after = await b.evaluate(look);
    assert.equal(after.slow.text, 'Downloading the start', 'the real step, one short line');
    assert.equal(after.slow.size, after.body, 'the normal text size');
    assert.notEqual(after.slow.size, after.heading, 'not the big heading');
    assert.deepEqual(after.slow.box, before.slow.box, 'the line takes the space it already had');
    assert.deepEqual(after.spinner, before.spinner, 'the spinner does not move');
    assert.deepEqual(after.meter, before.meter, 'the bar does not move');
  });
});

test('trouble is words at once, before the 1.5 s; the calm line stays empty', { skip }, async () => {
  await wait(HELD, async (b) => {
    const seen = await b.waitFor(() => {
      const n = document.querySelector('#player-dialog[open] .prep-seen');
      return n && !n.hidden && n.textContent;
    }, { what: 'the trouble words' });
    assert.equal(seen, 'The library’s disk is full', 'shown at once, no 1.5 s wait');
    const now = await b.evaluate(look);
    assert.equal(now.slow.text, '', 'no calm step beside trouble');
  });
});
