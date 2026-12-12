// Day 28 (owner: "we have good native YouTube trailers, just make them play in app"; docs/SECURITY.md "Day 28: trailers
// in the app"). Before, Trailer was a link that left the app for YouTube in a new tab. Now it opens YouTube's
// privacy-enhanced player over the sheet, and every way out removes the frame, which stops it.
// The whole real web app in headless Chrome (tests/sheet_browser.js). The harness refuses every request that isn't the
// app's own, so the player's frame never reaches YouTube here: these tests check the overlay, not YouTube.
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d28_trailer.cjs. The browser tests skip without Chrome or Chromium.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { launch, chrome } = require('./sheet_browser.js');

const source = fs.readFileSync(path.join(__dirname, '..', 'app', 'static', 'app.js'), 'utf8');
const skip = !chrome() && 'no Chrome or Chromium';
const ID = 'tt0369339';
const YT = 'dQw4w9WgXcQ';
const TITLE = { id: ID, kind: 'movie', title: 'Collateral', year: '2004', description: 'A cab driver.', poster: null,
  backdrop: null, rating: '', runtime: '', genres: [], cast: [], directors: [], country: '', popularity: 5, adult: false,
  trailer: `https://www.youtube.com/watch?v=${YT}`, episodes: [], disambiguator: null };
const ANSWERS = {
  [`/api/entertainment/title/movie/${ID}`]: TITLE,
  [`/api/entertainment/availability/movie/${ID}`]: { local: [], downloads: [], downloads_error: null, indexing: false,
    checked_at: 0 },
};
const TRAILER = '#title-dialog[open] .hero-actions > :last-child'; // a film's: Get & play, Watch later, Trailer
const shown = () => {
  const d = document.querySelector('dialog.trailer[open]'), f = d?.querySelector('iframe');
  return d && { src: f?.src ?? null, allow: f?.allow, referrer: f?.getAttribute('referrerpolicy'), sandbox: f?.getAttribute('sandbox'),
    link: d.querySelector('a')?.href, target: d.querySelector('a')?.target, frames: document.querySelectorAll('iframe').length,
    focus: document.activeElement?.closest('dialog')?.className, sheet: document.querySelector('#title-dialog').open };
};
// Gone, focus back on Trailer, and back on the sheet's own history entry (no trailer entry is left for Back to land on).
const gone = () => !document.querySelector('dialog.trailer') && !document.querySelector('iframe') &&
  document.querySelector('#title-dialog').open && document.activeElement?.textContent.trim() === 'Trailer' &&
  history.state?.overlay !== 'trailer';

test('the player address: YouTube’s privacy-enhanced embed of the server’s video, autoplaying inline', () => {
  const start = source.indexOf('const trailerSrc ='), end = source.indexOf('function openTrailer(', start);
  assert.ok(start >= 0 && end > start, 'trailerSrc (before day 28 the trailer was a plain link to youtube.com)');
  const ctx = vm.createContext({ location: { origin: 'http://clearstream.test' }, encodeURIComponent });
  vm.runInContext(`${source.slice(start, end)}; this.trailerSrc = trailerSrc;`, ctx);
  assert.equal(ctx.trailerSrc(`https://www.youtube.com/watch?v=${YT}`),
    `https://www.youtube-nocookie.com/embed/${YT}?autoplay=1&playsinline=1&rel=0&modestbranding=1&enablejsapi=1` +
    "&origin=http%3A%2F%2Fclearstream.test");
  // Anything else stays on its own host, which the page's CSP refuses to frame (tests/test_d28_trailers.py).
  assert.equal(new URL(ctx.trailerSrc('https://example.com/x')).host, 'example.com');
});

test('Trailer plays in the app; ×, Esc, a tap outside and Back each remove the player and keep the sheet', { skip },
  async () => {
    const b = await launch({ answers: ANSWERS });
    try {
      await b.open(`#/title/movie/${ID}`);
      await b.waitFor(() => !!document.querySelector('#title-dialog[open] .hero-actions'), { what: 'the sheet' });
      assert.equal(await b.evaluate(() => document.querySelectorAll('iframe').length), 0, 'no frame before a tap');
      assert.equal(await b.evaluate((sel) => document.querySelector(sel).textContent.trim(), TRAILER), 'Trailer');
      const open = async () => {
        await b.click(TRAILER);
        return b.waitFor(shown, { what: 'the trailer over the sheet (before day 28: a new tab on YouTube)' });
      };
      const got = await open();
      assert.deepEqual(got, {
        src: `https://www.youtube-nocookie.com/embed/${YT}?autoplay=1&playsinline=1&rel=0&modestbranding=1&enablejsapi=1&origin=http%3A%2F%2Fclearstream.test`,
        allow: 'autoplay; encrypted-media; picture-in-picture; fullscreen', referrer: 'strict-origin-when-cross-origin',
        sandbox: 'allow-scripts allow-same-origin allow-presentation allow-popups',
        link: TITLE.trailer, target: '_blank', // the fallback: YouTube itself, when the player is blocked or fails
        frames: 1, focus: 'modal trailer', sheet: true,
      });
      const hash = await b.evaluate(() => location.hash);
      // Keyboard and remote: the focus starts on ×, then Tab reaches the player and the fallback link.
      assert.deepEqual((await b.tab(2)).map((f) => f.tag), ['iframe', 'a']);
      await b.tab(2, { shift: true });

      await b.click('dialog.trailer[open] [aria-label="Close"]');
      await b.waitFor(gone, { what: '× removing the player, focus back on Trailer' });

      await open();
      await b.key('Escape');
      await b.waitFor(gone, { what: 'Esc removing the player' });

      await open();
      for (const type of ['mousePressed', 'mouseReleased']) // the dim around the player
        await b.send('Input.dispatchMouseEvent', { type, x: 4, y: 4, button: 'left', clickCount: 1 });
      await b.waitFor(gone, { what: 'a tap outside removing the player' });

      await open();
      await b.evaluate(() => history.back());
      await b.waitFor(gone, { what: 'Back removing the player and leaving the sheet' });
      assert.equal(await b.evaluate(() => location.hash), hash, 'Back closed only the trailer');
      assert.deepEqual(await b.errors(), []);
    } finally {
      await b.close();
    }
  });
