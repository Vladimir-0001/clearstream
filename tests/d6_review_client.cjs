// Day-6 review fixes, client team (docs/IOS-PLAYBACK.md "Day 6 review fixes (client)"): the independent reviewer's
// findings 1 and 2 in the real openPlayer (tests/player_harness.js).
// Run: LANG=en_US.UTF-8 TZ=UTC node --test tests/d6_review_client.cjs
// V1  a resumed session (/stats 200 after an outage) while the element plays on from its buffer, or sits paused with
//     the picture ready: no `playing`/`canplay` comes, and "Reconnecting…" went on for good. It goes at once now
// V2  the buffer had run dry: the words go when the resumed session's first fragment arrives
// V3  a resume that delivered ends its outage: the next blip resumes again (it used to start a new session every
//     second blip); a resume that never delivers is still replaced at the next try
// B1  desktop Chrome, a film playing in a background tab, a decode error: the one free load at the spot plays on (it
//     used to wait paused: silence, no word); no re-encode, no report
// B2  a second failure there is the damage path at once (it used to wait for the page, silent)
// B3  the film was paused, or an iPhone (WebKit takes a hidden page's decoders): paused and parked as before
const { test } = require('node:test');
const assert = require('node:assert/strict');
const harness = require('./player_harness.js');

// ---------- V1-V3: a resumed session ends its own outage

// hls.js playing from a session at 10:00 (as tests/d6_followup_player.cjs R1-R3), then its connection fails.
// `watchdog`: run the stall watchdog (it reloads a picture whose time stands still, which these tests don't model).
async function outage({ watchdog = true } = {}) {
  const asked = [];
  const t = harness.player({ position: 600, watchdog, playlist: (url) => {
    if (/\/stats/.test(url)) asked.push(url);
    return { ok: true, status: 200 };
  } });
  t.asked = asked;
  await t.open();
  await t.answer();
  await t.plays(0);
  t.video().currentTime = 6;
  t.loads = [];
  t.client().startLoad = (at) => t.loads.push(at);
  t.fail = async () => {
    t.client().raise({ type: 'networkError', details: 'fragLoadError', fatal: true, frag: { start: 6 } });
    await t.flush();
  };
  return t;
}

test('V1. the element plays on from its buffer through the resume: "Reconnecting…" goes once /stats answers', async () => {
  const t = await outage();
  await t.keepsPlaying(6);
  await t.fail();
  assert.equal(t.note(), 'Reconnecting…');
  await t.advance(1500);
  assert.deepEqual(t.loads, [6], 'resumed (R1)');
  assert.equal(t.requests.length, 1);
  await t.keepsPlaying(9); // time moves, no `playing`: the element never stopped
  assert.equal(t.note(), '', 'no "Reconnecting…" over a film that plays');
  // Day 12, player 2: the film goes on playing (before, a picture frozen at 9 s for 120 s: the stall watchdog's reloads,
  // which these tests don't model, happened to leave no words at that second).
  for (let s = 0; s < 120; s++) { t.video().currentTime += 1; await t.advance(1000); }
  assert.equal(t.note(), '');
  assert.equal(t.card(), undefined);
});

test('V1. a paused viewer with the picture ready: the words go, and the film stays paused', async () => {
  const t = await outage();
  const v = t.video();
  v.paused = true;
  v.emit('pause');
  await t.keepsPlaying(6, { paused: true });
  await t.fail();
  await t.advance(1500);
  assert.deepEqual(t.loads, [6]);
  assert.equal(t.note(), '', 'no "Reconnecting…" over a paused film that is connected again');
  assert.equal(v.paused, true, 'the resume did not press play for them');
});

test('V2. the buffer had run dry (nothing ready): the words stay until the resumed session delivers', async () => {
  const t = await outage();
  t.video().readyState = 2;
  await t.fail();
  await t.advance(1500);
  assert.deepEqual(t.loads, [6]);
  assert.equal(t.note(), 'Reconnecting…', 'nothing has come yet');
  await t.fragLoaded(6);
  assert.equal(t.note(), '', 'its first fragment: connected again');
});

test('V3. a resume that delivered ends the outage: every blip resumes, none starts a conversion (probe 2)', async () => {
  const t = await outage({ watchdog: false });
  await t.keepsPlaying(6);
  for (let i = 0; i < 6; i++) {
    await t.fail();
    await t.advance(20000);
    await t.fragLoaded(6 + i * 20);
    await t.keepsPlaying(6 + (i + 1) * 20);
    assert.equal(t.requests.length, 1, `blip ${i + 1}: still the first session`);
    assert.equal(t.note(), '', `blip ${i + 1}: no words left over`);
    await t.advance(130000);
  }
  assert.equal(t.asked.length, 6, 'each blip asked the old session');
  assert.equal(t.loads.length, 6);
  assert.equal(t.card(), undefined);
});

test('V3. a resume that answers /stats but delivers nothing is still replaced at the next try', async () => {
  const t = await outage();
  await t.keepsPlaying(6);
  await t.fail();
  await t.advance(1500);
  assert.equal(t.note(), '', 'the buffer plays: no words');
  await t.fail(); // nothing arrived from the resumed session
  await t.advance(3000);
  assert.equal(t.asked.length, 1, 'not resumed a second time');
  assert.equal(t.requests.length, 2, 'a new session');
});

// ---------- B1-B3: a background tab on desktop Chrome

const SPOT = 1200;
function chrome(options = {}) {
  const t = harness.player({ info: { mode: 'remux' }, ...options });
  t.reports = [];
  const api = t.ctx.api;
  t.ctx.api = (url, opts = {}) => { if (/\/diagnostic$/.test(url)) t.reports.push(opts.json); return api(url, opts); };
  t.damage = () => t.reports.filter((r) => r.event === 'damaged');
  return t;
}
const fireDoc = async (t, name) => { for (const fn of t.docListeners.get(name) || []) fn({}); await t.flush(); };
const hide = async (t) => { t.document.hidden = true; t.document.visibilityState = 'hidden'; await fireDoc(t, 'visibilitychange'); };
const show = async (t) => { t.document.hidden = false; t.document.visibilityState = 'visible'; await fireDoc(t, 'visibilitychange'); };
const reencodes = (t) => t.requests.filter((r) => /force=true/.test(r.path)).length;

test('B1. a film playing in a background tab, a decode error: one load at the spot that plays on, no damage', async () => {
  const t = chrome();
  await t.open(); await t.answer(); await t.plays(SPOT);
  await hide(t);
  await t.advance(60000);
  await t.decodeError();
  assert.equal(t.requests.length, 2, 'one load');
  assert.equal(t.start(t.requests[1]), SPOT, 'at the same spot');
  assert.equal(reencodes(t), 0, 'same mode');
  assert.equal(t.note(), 'Loading this part again…');
  await t.answer();
  assert.equal(t.video().paused, false, 'someone may be listening: it plays on, not silence');
  assert.deepEqual(t.damage(), [], 'no damage report for a failure out of sight');
  assert.equal(t.card(), undefined);
});

test('B2. it fails again while still hidden: the damage path at once, not parked until the page is back', async () => {
  const t = chrome();
  await t.open(); await t.answer(); await t.plays(SPOT);
  await hide(t);
  await t.decodeError();
  await t.answer();
  await t.plays(0); // the free load played (in sight of nobody, with its sound)
  await t.decodeError();
  assert.equal(t.requests.length, 3, 'a repair now');
  assert.equal(reencodes(t), 1, 'the damage path: a re-encode from the spot');
  assert.match(t.note(), /^This copy is damaged at 20:00/);
  await t.answer();
  assert.equal(t.video().paused, false, 'the repair plays');
});

test('B3. the film was paused before the tab went: the load waits paused, and a second failure waits for the page', async () => {
  const t = chrome();
  await t.open(); await t.answer(); await t.plays(SPOT);
  const v = t.video();
  v.paused = true;
  v.emit('pause'); // the viewer's pause
  await hide(t);
  await t.decodeError();
  assert.equal(t.requests.length, 2);
  await t.answer();
  assert.equal(v.paused, true, 'paused, as they left it');
  await t.decodeError();
  assert.equal(t.requests.length, 2, 'parked: nothing more out of sight');
  await show(t);
  // Day 12, player 3: once the page is back, hls.js re-attaches the element on the same session (no new one).
  assert.equal(t.requests.length, 2, 'once the page is back: no new session');
  assert.equal(t.client().recovered, 1, 're-attached');
  assert.equal(reencodes(t), 0);
  assert.deepEqual(t.damage(), []);
});

test('B3. an iPhone (WebKit takes a hidden page\'s decoders) keeps the paused load even though it was playing', async () => {
  const t = chrome({ apple: true, context: { greedyWanted: () => true,
    greedyFeed: () => ({ name: 'f', stored: 0, position() {}, start() {}, destroy() {}, ranges: () => [] }) } });
  t.ctx.window.ManagedMediaSource = class {};
  await t.open(); await t.answer(); await t.plays(SPOT);
  await hide(t);
  await t.decodeError();
  assert.equal(t.requests.length, 2);
  await t.answer();
  assert.equal(t.video().paused, true, 'as day 6 (L1): nobody can be listening, iOS paused it');
});
