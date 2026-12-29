'use strict';
// Day 21 review fixes, the clients team (docs/IOS-PLAYBACK.md and docs/BRAND.md "Day 21: review fixes").
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d21_reviewfix_clients.cjs
// R4  openPlayer: a first playback-info answer that doesn't know the download (`download_unknown`, no `downloading`:
//     qBittorrent didn't answer as Play opened) refreshes until an answer knows (before: played as a finished film,
//     never asked again, so no limit, no fill, no hold); an answer that knows it finished stops the asking
// R7  styles.css: the seek track's downloaded fill is plain rgb(), not color-mix() (without it, no track at all)
// Fixes 1, 2, 5 and 6 are tested in tests/d21_player2.cjs (P3) and tests/d21_polish.cjs (S, D, P).
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

const LEVEL = 'hlsLevelLoaded';
const range = (a, b) => ({ length: 1, start: () => a, end: () => b });
const bar = (t) => t.elements.find((e) => e.tag === 'input' && e.attrs?.type === 'range');

// A 4:30 film played by hls.js. The first answer says `download_unknown` with no `downloading`; each later
// playback-info answer is `w.answer()` (a new object, as over the network).
async function unknownAtOpen() {
  const t = harness.player({ watchdog: true, mediaEvents: true, position: 20, limit: 7200,
    intervals: (fn) => /stuckSince|playback-info/.test(fn.toString()),
    info: { mode: 'remux', duration: 270, downloading: null, download_unknown: true } });
  t.Hls.Events.LEVEL_LOADED = LEVEL;
  const w = { t, asks: 0, fills: [], answer: () => ({ ...t.info, downloading: null, download_unknown: true }) };
  const api = t.ctx.api;
  let opened = false;
  t.ctx.api = (url, opts = {}) => {
    if (opened && url.split('?')[0].endsWith('/playback-info')) { w.asks += 1; return Promise.resolve(w.answer()); }
    return api(url, opts);
  };
  await t.open(); await t.answer();
  opened = true;
  bar(t).style = { setProperty: (name, value) => { if (name === '--downloaded') w.fills.push(value); } };
  const v = t.video();
  t.client()?.fire(LEVEL, { details: { live: true, edge: 100 } });
  v.buffered = range(0, 100);
  v.readyState = 4;
  await t.plays(0);
  w.run = async (ms) => {
    for (let i = 0; i < ms / 250; i++) {
      if (!v.paused && v.currentTime + 0.25 <= 100) { v.currentTime += 0.25; v.emit('timeupdate'); }
      await t.advance(250);
    }
  };
  return w;
}

test('R4. a first answer with download_unknown refreshes until one knows: a download then gets its limit and fill (before: no refresh at all)', async () => {
  const w = await unknownAtOpen();
  await w.run(10500);
  assert.equal(w.asks, 1, 'it asks again at the 10 s refresh (before: never)');
  assert.ok(!/you can watch up to/.test(w.t.note()), 'nothing is said of a limit it does not know');
  // qBittorrent answers again: the film is still downloading, 2:14 of it in.
  w.answer = () => ({ ...w.t.info, download_unknown: undefined, downloading: { fraction: 134 / 270, playable_seconds: 134, speed: 400000, arriving: true } });
  await w.run(10000);
  assert.equal(w.asks, 2);
  // #309: far short of the limit, so no line under the picture (it read as a preview); the seek bar shows it.
  assert.doesNotMatch(w.t.note() || '', /you can watch up to/);
  assert.equal(w.fills.at(-1), `${(100 * 134 / 270).toFixed(2)}%`, 'the downloaded part on the seek bar');
  await w.run(10000);
  assert.equal(w.asks, 3, 'and it goes on refreshing as a download does');
});

test('R4. the family\'s path: a first unknown answer for a finished film asks until one knows, then stops; it plays on throughout', async () => {
  const w = await unknownAtOpen();
  await w.run(10500);
  assert.equal(w.asks, 1);
  w.answer = () => ({ ...w.t.info, download_unknown: undefined, downloading: null }); // known: not downloading (no `download_unknown`)
  await w.run(10000);
  assert.equal(w.asks, 2);
  await w.run(30000);
  assert.equal(w.asks, 2, 'known finished: no more asks');
  assert.ok(!/Still downloading/.test(w.t.note()), w.t.note());
  assert.equal(w.t.video().paused, false, 'it played on');
});

// ---------- R7: the seek bar's downloaded part needs no color-mix()

test('R7. the seek track\'s downloaded fill is plain rgb() (--brand-sky at 42%), so an engine without color-mix() still draws the track', () => {
  const css = require('node:fs').readFileSync('app/static/styles.css', 'utf8');
  const rule = /\.player-controls input\[type="range"\] \{([^}]*)\}/.exec(css)?.[1] ?? '';
  const fill = /--downloaded-fill:([^;]*);/.exec(rule)?.[1] ?? '';
  assert.ok(fill, 'the range rule sets --downloaded-fill');
  assert.doesNotMatch(fill, /color-mix\(/, 'before: color-mix(), and with it the whole track background invalid');
  // Day 22 (U22-7): the brand sky mixed 1:3 with white at 70% (the 42% sky vanished over a bright picture).
  assert.match(fill, /linear-gradient\(rgb\(205 238 253 \/ 0\.7\), rgb\(205 238 253 \/ 0\.7\)\) 0 \/ var\(--downloaded\) 100% no-repeat/);
  const sky = /--brand-sky:\s*#([0-9a-f]{6})/i.exec(require('node:fs').readFileSync('app/static/base.css', 'utf8'))?.[1];
  assert.deepEqual(sky && [0, 2, 4].map((i) => Math.floor((parseInt(sky.slice(i, i + 2), 16) + 3 * 255) / 4)), [205, 238, 253], 'the brand token, mixed 1:3 with white');
  // Both tracks still layer it (WebKit/Blink and Firefox).
  assert.match(css, /::-webkit-slider-runnable-track \{[^}]*var\(--downloaded-fill\)/);
  assert.match(css, /::-moz-range-track \{[^}]*var\(--downloaded-fill\)/);
});
