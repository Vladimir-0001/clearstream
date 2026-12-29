'use strict';
// Riptide Neon v2 Slice 4: Native VOD Greedy Exact-Start Resume (docs/STREAMING.md).
//
// Verifies:
// - S4-U1: hls.js greedy Native VOD starts (desktop & iOS ManagedMediaSource) send native_vod=true&exact_start=1
//   and never send fast_start=1.
// - S4-U2: Apple native Safari AVPlayer (<video src="...m3u8"> — greedy off, greedy unsupported without MediaSource,
//   or downloading) and non-greedy Event-HLS clients NEVER send exact_start=1 (preserving START_BACK for Safari).
// - S4-U3: When an iOS greedy hls.js start fails before first frame and falls back to native Safari AVPlayer, the
//   native reload drops exact_start=1.
// - S4-U4: Mid-film quality switches (askLower & warmSwitch) pass exact_start=1 ONLY on greedy hls.js Native VOD,
//   never on Apple native Safari AVPlayer.
//
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d36_neon_v2_slice4.cjs
const test = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

test('S4-U1. hls.js greedy Native VOD (desktop & iOS ManagedMediaSource) sends native_vod=true&exact_start=1 without fast_start', async () => {
  // Desktop Chrome with greedy cache ON.
  const desk = harness.player({
    position: 60,
    info: { mode: 'remux', convertible: true, downloading: false, duration: 600 },
    nas: harness.fakeNas({ others: [], timeline: 'vod' }),
    context: {
      greedyWanted: () => true,
      greedyFeed: (options) => (desk.feed = { name: 'n', stored: 0, options, position() {}, start() {}, destroy() {}, ranges: () => [] }),
    },
  });
  await desk.open();
  await desk.answer();
  const deskUrl = desk.requests[0].path;
  assert.ok(/[?&]native_vod=true(&|$)/.test(deskUrl), `desktop greedy uses native_vod (${deskUrl})`);
  assert.ok(/[?&]exact_start=1(&|$)/.test(deskUrl), `desktop greedy opts into exact_start=1 (${deskUrl})`);
  assert.ok(!/[?&]fast_start=/.test(deskUrl), `desktop greedy omits fast_start (${deskUrl})`);
  assert.equal(desk.clients.length, 1, 'desktop greedy runs hls.js');

  // iOS WKWebView / Safari with ManagedMediaSource + greedy ON.
  const { t: ios } = await harness.greedyApp({ position: 120, played: false });
  const iosUrl = ios.requests[0].path;
  assert.ok(/[?&]native_vod=true(&|$)/.test(iosUrl), `iOS greedy uses native_vod (${iosUrl})`);
  assert.ok(/[?&]exact_start=1(&|$)/.test(iosUrl), `iOS greedy opts into exact_start=1 (${iosUrl})`);
  assert.ok(!/[?&]fast_start=/.test(iosUrl), `iOS greedy omits fast_start (${iosUrl})`);
  assert.equal(ios.clients.length, 1, 'iOS greedy runs hls.js');
});

test('S4-U2. Apple native Safari AVPlayer and non-greedy Event-HLS NEVER send exact_start=1', async () => {
  // Apple native Safari with greedy OFF (standard <video src="...m3u8">): MUST keep START_BACK (3 since 12-28).
  const safari = harness.player({
    apple: true,
    position: 120,
    info: { mode: 'remux', convertible: true, downloading: false, duration: 600 },
  });
  await safari.open();
  await safari.answer();
  const safariUrl = safari.requests[0].path;
  assert.ok(/[?&]native_vod=true(&|$)/.test(safariUrl), `Safari uses native_vod (${safariUrl})`);
  assert.ok(!/[?&]exact_start=/.test(safariUrl), `Safari AVPlayer MUST NOT send exact_start (${safariUrl})`);
  assert.equal(safari.clients.length, 0, 'Safari uses native <video>, not hls.js');

  // Apple Safari with greedy wanted, but Hls.isSupported() === false -> falls back to native Safari <video src>.
  const noMms = harness.player({
    apple: true,
    position: 120,
    info: { mode: 'remux', convertible: true, downloading: false, duration: 600 },
    context: {
      greedyWanted: () => true,
      ensureHls: () => Promise.resolve({ isSupported: () => false }),
    },
  });
  await noMms.open();
  await noMms.answer();
  const noMmsUrl = noMms.requests[0].path;
  assert.ok(/[?&]native_vod=true(&|$)/.test(noMmsUrl), `unsupported MMS falls back to native_vod (${noMmsUrl})`);
  assert.ok(!/[?&]exact_start=/.test(noMmsUrl), `unsupported MMS native fallback MUST NOT send exact_start (${noMmsUrl})`);

  // Apple native Safari downloading (Event-HLS): no native_vod, no exact_start, no fast_start.
  const safariDl = harness.player({
    apple: true,
    position: 60,
    info: { mode: 'remux', convertible: true, downloading: { playable_seconds: 120 }, duration: 600 },
  });
  await safariDl.open();
  await safariDl.answer();
  const safariDlUrl = safariDl.requests[0].path;
  assert.ok(!/[?&]exact_start=/.test(safariDlUrl), `Safari downloading omits exact_start (${safariDlUrl})`);
  assert.ok(!/[?&]native_vod=/.test(safariDlUrl), `Safari downloading is Event-HLS (${safariDlUrl})`);

  // Desktop Chrome Event-HLS (greedy OFF): fast_start=1, NEVER exact_start=1.
  const ev = harness.player({
    position: 60,
    info: { mode: 'transcode', convertible: true, downloading: false, duration: 600 },
  });
  await ev.open();
  await ev.answer();
  const evUrl = ev.requests[0].path;
  assert.ok(/[?&]fast_start=1(&|$)/.test(evUrl), `Event-HLS keeps fast_start=1 (${evUrl})`);
  assert.ok(!/[?&]exact_start=/.test(evUrl), `Event-HLS omits exact_start (${evUrl})`);
});

test('S4-U3. Greedy start failure falling back to Apple native Safari drops exact_start=1 on native reload', async () => {
  const { t } = await harness.greedyApp({ position: 120, played: false });
  assert.ok(/[?&]exact_start=1(&|$)/.test(t.requests[0].path), 'initial greedy attempt sends exact_start=1');

  // Fatal non-network hls.js error before first frame forces p.greedy = false and reloads native Safari AVPlayer.
  t.client().raise({ type: 'mediaError', details: 'bufferAddCodecError', fatal: true });
  await t.flush();
  assert.equal(t.requests.length, 2, 'fallback triggers a fresh native Safari session ask');
  const retryUrl = t.requests[1].path;
  assert.ok(/[?&]native_vod=true(&|$)/.test(retryUrl), `native fallback stays on native_vod (${retryUrl})`);
  assert.ok(!/[?&]exact_start=/.test(retryUrl), `native Safari fallback MUST drop exact_start (${retryUrl})`);
});

test('S4-U4. askLower and warmSwitch pass exact_start=1 ONLY on greedy hls.js, never on Apple native Safari', async () => {
  // 1a. Greedy hls.js playing a VOD copy (mode: 'remux'): picking Lower calls askLower() with exact_start=1.
  const { t: greedyCopy } = await harness.greedyApp({ position: 120, played: true, watchdog: false, info: { mode: 'remux' } });
  const lowLabel1 = greedyCopy.menu('Quality')?.items.find((i) => /Lower/i.test(i.label))?.label;
  assert.ok(lowLabel1, 'Quality menu has Lower option');
  await greedyCopy.choose('Quality', lowLabel1);
  assert.equal(greedyCopy.requests.length, 2, 'greedy askLower sent request #2');
  const askLowerUrl = greedyCopy.requests[1].path;
  assert.ok(/[?&]native_vod=true(&|$)/.test(askLowerUrl), `greedy askLower uses native_vod (${askLowerUrl})`);
  assert.ok(/[?&]quality=low(&|$)/.test(askLowerUrl), `greedy askLower asks low (${askLowerUrl})`);
  assert.ok(/[?&]only_low=true(&|$)/.test(askLowerUrl), `greedy askLower asks only_low (${askLowerUrl})`);
  assert.ok(/[?&]warm=true(&|$)/.test(askLowerUrl), `greedy askLower is warm (${askLowerUrl})`);
  assert.ok(/[?&]exact_start=1(&|$)/.test(askLowerUrl), `greedy askLower opts into exact_start=1 (${askLowerUrl})`);

  // 1b. Greedy hls.js playing a VOD transcode (mode: 'transcode'): picking Lower calls warmSwitch() directly with exact_start=1.
  const { t: greedyTrans } = await harness.greedyApp({ position: 120, played: true, watchdog: false, info: { mode: 'transcode' } });
  const lowLabel2 = greedyTrans.menu('Quality')?.items.find((i) => /Lower/i.test(i.label))?.label;
  assert.ok(lowLabel2, 'Quality menu has Lower option');
  await greedyTrans.choose('Quality', lowLabel2);
  assert.equal(greedyTrans.requests.length, 2, 'greedy warmSwitch sent request #2');
  const warmUrl = greedyTrans.requests[1].path;
  assert.ok(/[?&]native_vod=true(&|$)/.test(warmUrl), `greedy warmSwitch uses native_vod (${warmUrl})`);
  assert.ok(/[?&]quality=low(&|$)/.test(warmUrl), `greedy warmSwitch asks low (${warmUrl})`);
  assert.ok(/[?&]warm=true(&|$)/.test(warmUrl), `greedy warmSwitch is warm (${warmUrl})`);
  assert.ok(/[?&]exact_start=1(&|$)/.test(warmUrl), `greedy warmSwitch opts into exact_start=1 (${warmUrl})`);

  // 2a. Apple native Safari AVPlayer (greedy OFF) on VOD copy: askLower() MUST omit exact_start.
  const safariCopy = harness.player({
    apple: true,
    watchdog: false,
    position: 120,
    mediaEvents: true,
    info: { mode: 'remux', convertible: true, downloading: false, duration: 600 },
    nas: harness.fakeNas({ others: [], timeline: 'vod' }),
  });
  await safariCopy.open();
  await safariCopy.answer();
  safariCopy.video().currentTime = 120;
  safariCopy.video().emit('loadedmetadata');
  await safariCopy.plays(120);
  const safariLow1 = safariCopy.menu('Quality')?.items.find((i) => /Lower/i.test(i.label))?.label;
  assert.ok(safariLow1, 'Safari Quality menu has Lower option');
  await safariCopy.choose('Quality', safariLow1);
  assert.equal(safariCopy.requests.length, 2, 'Safari askLower sent request #2');
  const safariAskLowerUrl = safariCopy.requests[1].path;
  assert.ok(/[?&]native_vod=true(&|$)/.test(safariAskLowerUrl), `Safari askLower uses native_vod (${safariAskLowerUrl})`);
  assert.ok(/[?&]warm=true(&|$)/.test(safariAskLowerUrl), `Safari askLower is warm (${safariAskLowerUrl})`);
  assert.ok(!/[?&]exact_start=/.test(safariAskLowerUrl), `Safari askLower MUST NOT send exact_start (${safariAskLowerUrl})`);

  // 2b. Apple native Safari AVPlayer (greedy OFF) on VOD transcode: warmSwitch() MUST omit exact_start.
  const safariTrans = harness.player({
    apple: true,
    watchdog: false,
    position: 120,
    mediaEvents: true,
    info: { mode: 'transcode', convertible: true, downloading: false, duration: 600 },
    nas: harness.fakeNas({ others: [], timeline: 'vod' }),
  });
  await safariTrans.open();
  await safariTrans.answer();
  safariTrans.video().currentTime = 120;
  safariTrans.video().emit('loadedmetadata');
  await safariTrans.plays(120);
  const safariLow2 = safariTrans.menu('Quality')?.items.find((i) => /Lower/i.test(i.label))?.label;
  assert.ok(safariLow2, 'Safari Quality menu has Lower option');
  await safariTrans.choose('Quality', safariLow2);
  assert.equal(safariTrans.requests.length, 2, 'Safari warmSwitch sent request #2');
  const safariWarmUrl = safariTrans.requests[1].path;
  assert.ok(/[?&]native_vod=true(&|$)/.test(safariWarmUrl), `Safari warmSwitch uses native_vod (${safariWarmUrl})`);
  assert.ok(/[?&]warm=true(&|$)/.test(safariWarmUrl), `Safari warmSwitch is warm (${safariWarmUrl})`);
  assert.ok(!/[?&]exact_start=/.test(safariWarmUrl), `Safari warmSwitch MUST NOT send exact_start (${safariWarmUrl})`);
});
