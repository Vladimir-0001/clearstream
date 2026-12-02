'use strict';
// Day 27, Play's requests (docs/STREAMING.md "Day 27: Play's requests and Chrome's request scheduler").
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d27_play_priority.cjs
// Chrome's ResourceScheduler holds requests below MEDIUM priority while the page has others in flight: at a 3G
// estimate, delayable + 3 x the rest >= 8, over HTTP/1.1 and HTTP/2 alike. The gate's net logs had hls.js held 4.4 s
// and 18.1 s, and a direct play's first /stream 3.4-7.1 s, behind the posters. tests/e2e/play_priority.py shows the
// hold in a real Chrome (no browser in CI); these run app.js's real functions in a vm:
// H  ensureHls inserts hls.js at high priority, set before the script goes into the page (when Chrome picks it);
// A  presentPlayer stops the page's pictures still on their way (their src and srcset taken away: that cancels a
//    request), never one already in or the player's own, and the player's close asks for them again where they are
//    still on the page.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const SOURCE = fs.readFileSync(path.join(__dirname, '..', 'app', 'static', 'app.js'), 'utf8');
const between = (from, to) => {
  const at = SOURCE.indexOf(from);
  assert.ok(at >= 0, `app.js has ${from}`);
  const end = SOURCE.indexOf(to, at);
  assert.ok(end > at, `app.js has ${to} after ${from}`);
  return SOURCE.slice(at, end);
};

test('H: hls.js is asked for at high priority, chosen before the script is in the page', async () => {
  const inserted = [];
  const context = vm.createContext({
    Error, Promise,
    window: {},
    document: {
      createElement: (tag) => ({ tag }),
      head: { append: (el) => inserted.push({ src: el.src, fetchPriority: el.fetchPriority, el }) },
    },
  });
  vm.runInContext(`${between('let hlsLibrary;', '\nconst GENRES')}\nthis.ensureHls = ensureHls;`, context);
  const loading = context.ensureHls();
  assert.equal(inserted.length, 1, 'one script');
  assert.equal(inserted[0].src, '/static/vendor/hls.light.min.js');
  assert.equal(inserted[0].fetchPriority, 'high', 'high priority when it went into the page');
  context.window.Hls = { isSupported: () => true };
  inserted[0].el.onload();
  assert.equal(await loading, context.window.Hls);
});

// A picture as the page has them: attributes, `complete`, and where it is.
function picture({ src, srcset = null, complete = false, inPlayer = false }) {
  const attrs = { src, ...(srcset ? { srcset } : {}) };
  return {
    attrs, complete, isConnected: true,
    getAttribute: (name) => (name in attrs ? attrs[name] : null),
    removeAttribute: (name) => { delete attrs[name]; },
    set src(value) { attrs.src = String(value); },
    set srcset(value) { attrs.srcset = String(value); },
    closest: (selector) => (selector === '#player-dialog' && inPlayer ? {} : null),
  };
}

function page(images) {
  const calls = [];
  const dialog = { showModal: () => calls.push('showModal') };
  const context = vm.createContext({
    document: { images },
    artImages: new Set(),
    window: { scrollY: 120, scrollTo() {} },
    parseHash: () => ({ params: new Map([['watch', '7']]) }),
    showOverlay() {},
    coverSheet: (covered) => calls.push(`coverSheet ${covered}`),
  });
  vm.runInContext(`${between('function presentPlayer(dialog)', '\n// frontend-perf (round 4)')}
    this.presentPlayer = presentPlayer; this.holdArt = holdArt;`, context);
  return { context, dialog, calls };
}

test('A: the pictures on their way stop while the player is open and come back when it closes', () => {
  const poster = picture({ src: 'https://images.metahub.space/poster/small/tt0133093/img' });
  const art = picture({ src: '/api/entertainment/art?w=1280', srcset: '/api/entertainment/art?w=640 640w, /api/entertainment/art?w=1280 1280w' });
  const shown = picture({ src: 'https://images.metahub.space/poster/small/tt0234215/img', complete: true });
  const prep = picture({ src: '/api/entertainment/art?w=1280&prep', inPlayer: true });
  const gone = picture({ src: 'https://images.metahub.space/poster/small/tt0242653/img' });
  const { context, dialog, calls } = page([poster, art, shown, prep, gone]);

  context.presentPlayer(dialog);
  assert.deepEqual(calls, ['coverSheet true', 'showModal'], 'held before the player shows (and asks for its film)');
  assert.deepEqual(poster.attrs, {}, 'a poster on its way: no src (its request is cancelled)');
  assert.deepEqual(art.attrs, {}, 'srcset too, or the browser would pick a width from it and ask again');
  assert.equal(shown.attrs.src, 'https://images.metahub.space/poster/small/tt0234215/img', 'a poster already in stays');
  assert.equal(prep.attrs.src, '/api/entertainment/art?w=1280&prep', "the player's own picture stays");

  gone.isConnected = false; // the page behind redrew while the film played
  context.holdArt(false); // the player's close (the next test checks it calls this)
  assert.deepEqual(poster.attrs, { src: 'https://images.metahub.space/poster/small/tt0133093/img' });
  assert.deepEqual(art.attrs, { srcset: '/api/entertainment/art?w=640 640w, /api/entertainment/art?w=1280 1280w', src: '/api/entertainment/art?w=1280' });
  assert.deepEqual(gone.attrs, {}, 'a picture no longer on the page is not asked for again');

  context.holdArt(false); // a second close asks for nothing twice
  assert.deepEqual(gone.attrs, {});
  context.presentPlayer(dialog); // the next film: what is still on its way stops again
  assert.deepEqual(poster.attrs, {});
});

test("A: the player's close asks for the held pictures again", () => {
  const player = between('if (dialog.id === "player-dialog") {\n      state.playerHandoff = false;', 'if (!dialog.open) coverSheet(false);');
  assert.match(player, /\bholdArt\(false\);/, 'the player-dialog branch of the close');
});
