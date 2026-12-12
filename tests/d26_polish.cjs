// Day 26, polish team (docs/BRAND.md "Day 26: polish"; user team F5): Playwright's Chromium, which has no H.264, was
// told "This file couldn’t be converted. Your library tried, but couldn’t turn it into something this browser plays."
// The NAS had converted it; the browser couldn't play the result. A browser with no H.264 at all now hears that it
// can't play this format, and what to do. Run: node --test tests/d26_polish.cjs (LANG=en_US.UTF-8 TZ=UTC, as CI).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { player } = require('./player_harness.js');

// The film's start refused outright (hls.js's bufferAddCodecError, as in that run), at its own format and again
// once re-encoded: the dead end.
async function deadEnd(h264) {
  const t = player();
  if (!h264) t.Element.prototype.canPlayType = (type) => (type.includes('mpegurl') ? 'probably' : '');
  await t.open();
  await t.answer();
  for (let i = 0; i < 2; i++) t.client().raise({ fatal: true, type: 'mediaError', details: 'bufferAddCodecError' });
  await t.answer();
  assert.match(t.requests.at(-1).path, /force=true/, 're-encoded first');
  for (let i = 0; i < 6 && !t.card(); i++) { // the re-encode is given its own recoveries first
    t.client().raise({ fatal: true, type: 'mediaError', details: 'bufferAddCodecError' });
    await t.answer();
  }
  return t.card();
}

test('F5: a browser with no H.264 hears that it can’t play the format, not that the NAS failed', async () => {
  const card = await deadEnd(false);
  assert.equal(card.title, 'This browser can’t play this format', 'before day 26: “This file couldn’t be converted”');
  assert.equal(card.text, 'Try another browser, or download the file to play it in another app.');
});

test('F5: a browser that plays H.264 still hears that the NAS couldn’t convert it', async () => {
  const card = await deadEnd(true);
  assert.equal(card.title, 'This file couldn’t be converted');
  assert.equal(card.text, 'Your library tried, but couldn’t turn it into something this browser plays. Try again, or download the file to play it in another app.');
});
