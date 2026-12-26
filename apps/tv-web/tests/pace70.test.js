"use strict";
// Bugfinder #70 (apps/tv-web/README.md "Bugfinder #70: the save-ahead paces itself"). Run: node --test tests/pace70.test.js
// The TV's save-ahead asked ~440-540 reads a minute (one init and one media part per fragment) and was refused (429)
// by the server's per-sign-in "read" limit (600 a minute, sliding), so the same person's subtitles, Next and library
// asks shared a full bucket. A refusal failed the fragment and the feed asked for the next one at once (no
// Retry-After), leaving holes it fetched again later.
// P1  save-ahead + a press every 5 s against a 600/min limit: no press is refused, no fragment is refused, and the
//     save-ahead still runs far ahead of the picture
// P2  a lower limit than the feed's pace: every refusal is honoured (nothing asked before Retry-After), the pace drops
//     below the limit, and no fragment is skipped
// P3  what the player waits for goes first: it is fetched at once while the save-ahead rests, and a refused
//     fragment the player waits for is asked again after Retry-After instead of failing the player
// Simulated time: every read takes READ_MS on the clock, waits move the clock, the server is a sliding-window limiter
// like app/ratelimit.py (refused hits are not counted; Retry-After = oldest + window - now + 1 s, at least 1 s).
const test = require("node:test");
const assert = require("node:assert/strict");
const CS = require("../www/js/core.js");

const tick = () => new Promise((r) => setImmediate(r));
async function until(fn, ms = 20000) {
  const end = Date.now() + ms;
  while (!fn()) {
    if (Date.now() > end) throw new Error("timed out waiting");
    await tick();
  }
}

const N = 1500;
const PLAYLIST = ["#EXTM3U", "#EXT-X-VERSION:7", "#EXT-X-PLAYLIST-TYPE:VOD", "#EXT-X-TARGETDURATION:4"];
for (let i = 0; i < N; i++) {
  PLAYLIST.push(`#EXT-X-MAP:URI="init${String(i).padStart(5, "0")}.mp4?playback_token=t"`);
  PLAYLIST.push("#EXTINF:4.000,", `seg${String(i).padStart(5, "0")}.m4s?playback_token=t`);
}
PLAYLIST.push("#EXT-X-ENDLIST");
const TEXT = PLAYLIST.join("\n");
const URL0 = "http://tv.test/api/media/hls/abc/index.m3u8?playback_token=t";
const READ_MS = 90; // a fast LAN: 666 reads a minute if nothing paces them (production saw ~440-540)

function limiter(clock, perMinute) {
  const hits = [];
  return {
    hit(at) {
      while (hits.length && hits[0] <= at - 60000) hits.shift();
      if (hits.length >= perMinute) return { ok: false, retryAfter: String(Math.max(1, Math.floor((hits[0] + 60000 - at) / 1000) + 1)) };
      hits.push(at);
      return { ok: true };
    },
  };
}

// The NAS: fragments through `limit`, a press (subtitles, Next, library) every 5 s through the same bucket.
function world({ perMinute = 600, endAt = 240000, pressEvery = 5000 } = {}) {
  const w = { clock: 0, log: [], refusedFeed: [], presses: 0, refusedPresses: 0, nextPress: pressEvery };
  const bucket = limiter(w, perMinute);
  w.now = () => w.clock;
  w.wait = (ms) => { w.clock += ms; return Promise.resolve(); };
  w.fetcher = (url, signal) => {
    if (w.clock >= endAt) { // the run is over: hold the pump still
      return new Promise((_, reject) => { signal.onabort = () => reject(Object.assign(new Error("aborted"), { status: 0 })); });
    }
    while (pressEvery && w.nextPress <= w.clock) {
      w.presses++;
      if (!bucket.hit(w.nextPress).ok) w.refusedPresses++;
      w.nextPress += pressEvery;
    }
    const at = w.clock;
    w.clock += READ_MS;
    const m = /\/(init|seg)(\d{5})/.exec(url);
    w.log.push({ at, kind: m[1], i: +m[2] });
    const answer = bucket.hit(at);
    if (!answer.ok) {
      w.refusedFeed.push({ at, retryAfter: +answer.retryAfter });
      return Promise.resolve({ status: 429, retryAfter: answer.retryAfter, data: null });
    }
    return Promise.resolve({ status: 200, retryAfter: null, data: new Uint8Array(m[1] === "init" ? 10 : 100).fill(+m[2] % 256).buffer });
  };
  return w;
}
const pacerFor = (w) => (typeof CS.createPacer === "function" ? CS.createPacer({ now: w.now }) : undefined);

test("P1. save-ahead and a press every 5 s against 600 a minute: nothing refused, still far ahead", async () => {
  const w = world();
  const feed = CS.createFeed({ playlist: URL0, text: TEXT, name: "p1", store: new CS.MemoryStore(), fetcher: w.fetcher,
    wait: w.wait, pacer: pacerFor(w) });
  feed.start();
  await until(() => w.clock >= 240000);
  assert.equal(w.refusedPresses, 0, `${w.refusedPresses} of ${w.presses} presses refused while the save-ahead ran`);
  assert.equal(w.refusedFeed.length, 0, "the save-ahead stays under the limit");
  // Still far ahead of a picture that moves 4 s a fragment: at least 6x real time over the 4 minutes.
  assert.ok(feed.stats.fetched >= 360, `only ${feed.stats.fetched} fragments in 4 min`);
  feed.destroy();
});

test("P2. a lower limit: every refusal is honoured, the pace settles under it, no fragment is skipped", async () => {
  const w = world({ perMinute: 100, pressEvery: 0 });
  const feed = CS.createFeed({ playlist: URL0, text: TEXT, name: "p2", store: new CS.MemoryStore(), fetcher: w.fetcher,
    wait: w.wait, pacer: pacerFor(w) });
  feed.start();
  await until(() => w.clock >= 240000);
  for (const refused of w.refusedFeed) {
    const next = w.log.find((r) => r.at > refused.at);
    assert.ok(!next || next.at >= refused.at + refused.retryAfter * 1000 - 1,
      `asked again ${next && next.at - refused.at} ms after a refusal with Retry-After ${refused.retryAfter} s`);
  }
  assert.ok(w.refusedFeed.length <= 4, `${w.refusedFeed.length} refusals: it keeps hammering`);
  assert.equal(w.refusedFeed.filter((r) => r.at >= 120000).length, 0, "settled under the limit after the first minutes");
  // In order, without holes: every fragment fetched is the next one.
  const media = w.log.filter((r) => r.kind === "seg");
  const firsts = [];
  media.forEach((r) => { if (!firsts.includes(r.i)) firsts.push(r.i); });
  assert.deepEqual(firsts, firsts.map((_, k) => k), "no fragment skipped and fetched again later");
  feed.destroy();
});

test("P3. what the player waits for goes first, and a refused one it waits for is asked again, not failed", async () => {
  const rests = [];
  const w = world({ pressEvery: 0, endAt: Infinity });
  const pacer = pacerFor(w);
  const feed = CS.createFeed({ playlist: URL0, text: TEXT, name: "p3", store: new CS.MemoryStore(), fetcher: w.fetcher,
    pacer: pacer || undefined,
    // The save-ahead's rest never ends by itself here; a retry's wait moves the clock.
    wait: (ms) => { rests.push(ms); if (ms <= 10000) { w.clock += ms; return Promise.resolve(); } return new Promise(() => {}); } });
  if (pacer) for (let k = 0; k < 600; k++) pacer.note(); // a full minute of reads already made
  feed.start();
  await tick();
  const got = feed.get(700, "media", {});
  assert.equal(new Uint8Array(await got)[0], 700 % 256, "the player's fragment, while the save-ahead rests");
  assert.ok(w.log.some((r) => r.i === 700), "fetched at once");

  // The player's next fragment is refused once: asked again after Retry-After, the player never sees the 429.
  const w2 = world({ pressEvery: 0, endAt: Infinity });
  let once = true;
  const waits = [];
  const fetcher = (url, signal) => {
    if (once && /seg00003/.test(url)) { once = false; return Promise.resolve({ status: 429, retryAfter: "2", data: null }); }
    return w2.fetcher(url, signal);
  };
  const f2 = CS.createFeed({ playlist: URL0, text: TEXT, name: "p3b", store: new CS.MemoryStore(), fetcher,
    pacer: pacerFor(w2), wait: (ms) => { waits.push(ms); w2.clock += ms; return Promise.resolve(); } });
  const third = await f2.get(3, "media", {});
  assert.equal(new Uint8Array(third)[0], 3);
  assert.ok(waits.includes(2000), "Retry-After honoured");
  feed.destroy();
  f2.destroy();
});

// Round 1 review (#861): the pacer's clock. A TV whose clock NTP pulls back an hour mid-film must not stop the save-ahead
// for that hour (reads stamped "in the future" never pruned, a rest an hour away).
test("P4. a clock stepped back: the default clock is monotonic, and a stepped injected clock rests at most 61 s", async () => {
  // The default: Date.now steps back 1 h after a refusal; the rest is still the refusal's own 30 s.
  const realNow = Date.now;
  let shift = 0;
  Date.now = () => realNow() + shift;
  try {
    const pacer = CS.createPacer();
    for (let k = 0; k < 300; k++) pacer.note();
    pacer.refused(30000);
    shift = -3600000;
    const rest = pacer.restMs(2);
    assert.ok(rest > 29000 && rest <= 30000, `rest ${rest} ms after a 30 s refusal and a 1 h step back`);
  } finally {
    Date.now = realNow;
  }
  // An injected clock that steps back: stamps in its future are dropped, and no rest is longer than 61 s.
  let clock = 3600000;
  const pacer = CS.createPacer({ now: () => clock });
  for (let k = 0; k < 300; k++) pacer.note();
  pacer.refused(30000);
  clock -= 3600000;
  assert.ok(pacer.restMs(2) <= 61000, `rest ${pacer.restMs(2)} ms after the step back`);
  clock += 61000;
  assert.equal(pacer.restMs(2), 0, "the save-ahead goes again within 61 s of the step");
});

test("P5. one lockout lowers the pace once: the player's fragment refused again during the rest", () => {
  let clock = 0;
  const pacer = CS.createPacer({ now: () => clock });
  for (let k = 0; k < 300; k++) pacer.note();
  pacer.refused(60000);
  assert.equal(pacer.pace, 200);
  for (let k = 0; k < 5; k++) { clock += 10000; pacer.note(); pacer.refused(60000); } // retried every 10 s, refused each time
  assert.equal(pacer.pace, 200, "refusals during the rest only extend it");
  clock += 61000;
  pacer.note();
  pacer.refused(2000); // a new lockout after the rest ended
  assert.ok(pacer.pace < 200, `a later lockout lowers it again (${pacer.pace})`);
});
