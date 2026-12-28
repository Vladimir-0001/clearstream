// #80 (README "#80: a film playing through a release"): a release (an app restart) forgets every session. A TV playing
// a stored film through its feed (greedy) heard it at the feed's next fragment, a plain 404, and reloaded under
// "Reconnecting…" (a new hls.js, the picture stopped), with a minute held; or, the feed holding everything, at the
// playing beat's second 404 (20 s), a reload under "Picking it up again where you are…". The whole TV app runs here
// (tests/tv_harness.js): the feed now waits while the session's /stats is asked once, and a forgotten session is picked
// up under the playing picture: a fresh session (the same ask: sign-in and access checked again), the feed going on
// with its fragments, hls.js never reloaded.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, film, reply } = require("./tv_harness.js");

const BEAT = 10000;
// #70's pacer (core.js createPacer, on this harness's clock: its vm has no performance.now) lets the save-ahead make 300
// reads a minute. At the fake's 20 ms a read it uses them all by ~6 s and rests ~54 s. A home LAN's ~4 MB fragment takes
// ~0.25 s a read, as LAN here: the save-ahead is still fetching when the tests that pass it release the session. A release
// during the rest is heard by the beat's second 404 instead ("the save-ahead resting at the release", after them).
const LAN = 250;
const lost = () => reply(404, { detail: "Not Found" }); // no X-Clearstream-Stopped/-Ended: the server doesn't know it
const vod = (count, seconds = 4) => "#EXTM3U\n#EXT-X-PLAYLIST-TYPE:VOD\n#EXT-X-TARGETDURATION:4\n" + Array.from({ length: count }, (_, i) => {
  const n = String(i).padStart(5, "0");
  return `#EXT-X-MAP:URI="init${n}.mp4?playback_token=t"\n#EXTINF:${seconds.toFixed(6)},\nseg${n}.m4s?playback_token=t\n`;
}).join("") + "#EXT-X-ENDLIST\n";
const sessions = (refuse) => (r, i) => (refuse && refuse(i) ? Object.assign(new Error("You no longer have access to this title."), { status: 403 })
  : { session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: "vod", quality: "auto" });

// Init segments as the NAS's encoder writes them (ftyp + moov, one H.264 track): `copy` (the file's own stream) or
// `convert` (a transcode: another profile, level and parameter sets). btrt (the bitrate box) differs by session, as a
// fresh run's does, and must not count. `unreadable`: bytes with no moov (the encoding can't be told).
const be32 = (n) => [(n >>> 24) & 255, (n >>> 16) & 255, (n >>> 8) & 255, n & 255];
const ascii = (text) => Array.from(text, (c) => c.charCodeAt(0));
const zeros = (n) => new Array(n).fill(0);
const box = (type, ...parts) => { const body = parts.flat(Infinity); return [...be32(8 + body.length), ...ascii(type), ...body]; };
const AVCC = {
  copy: [1, 0x64, 0, 0x28, 0xff, 0xe1, 0, 4, 0x67, 0x64, 0, 0x28, 1, 0, 2, 0x68, 0xee],
  convert: [1, 0x4d, 0, 0x29, 0xff, 0xe1, 0, 4, 0x67, 0x4d, 0, 0x29, 1, 0, 2, 0x68, 0xce],
};
function initSegment(encoding, session) {
  if (encoding === "unreadable") return new Uint8Array(64).buffer;
  const avc1 = box("avc1", zeros(24), 7, 128, 4, 56, zeros(50), box("avcC", AVCC[encoding]), box("btrt", zeros(4), be32(4e6 + session), be32(3e6 + session)));
  return Uint8Array.from([...box("ftyp", ascii("isom"), 0, 0, 2, 0), ...box("moov", box("trak", box("mdia",
    box("hdlr", zeros(8), ascii("vide"), zeros(12), 0),
    box("minf", box("stbl", box("stsd", zeros(4), be32(1), avc1))))))]).buffer;
}

// The TV playing film 1 at `at` through its feed. `gone`: the sessions the NAS forgot (their fragments and /stats
// answer a plain 404). `fragment(url)`: the feed's fragment answer instead ({status, stopped?}) or null. `stats(id)`:
// /stats's answer instead. `plans`: each session's playlist (default: 400 fragments of 4 s). `encoding(id)`: how that
// session's encoder wrote its fragments (initSegment; default "copy" for every one). `latency`: ms a fragment read takes.
async function playing({ at = 300, count = 400, plans = [], fragment = null, stats = null, ms = 4000, goneFirst = false, refuse = null, more = {},
  encoding = () => "copy", latency = 20, playlist = null } = {}) {
  const gone = new Set(goneFirst ? ["s0"] : []), fetched = [];
  const answers = { ...more };
  for (let i = 0; i < 4; i++) {
    answers[`/api/media/hls/s${i}/stats`] = () => {
      const own = stats && stats(`s${i}`);
      if (own === "throw") throw new TypeError("Failed to fetch");
      if (own !== undefined && own !== null) return own;
      return gone.has(`s${i}`) ? lost() : { audio: "" };
    };
  }
  const t = await tv({ library: [film(1)], position: at, session: sessions(refuse), answers,
    playlist: (url, n) => (playlist && playlist(url, n)) || { status: 200, body: plans[+/\/s(\d+)\//.exec(url)[1]] || vod(count) } });
  t.gone = gone;
  t.fetched = fetched;
  t.ctx.CS.xhrFetch = (url) => new Promise((resolve) => {
    const id = /\/hls\/(s\d+)\//.exec(url)[1];
    fetched.push(String(url));
    t.ctx.setTimeout(() => {
      const own = fragment && fragment(String(url));
      if (own) return resolve(own);
      if (gone.has(id)) return resolve({ status: 404, stopped: null, ended: null });
      if (/\/init\d{5}\.mp4/.test(url)) return resolve({ status: 200, data: initSegment(encoding(id), +id.slice(1)) });
      resolve({ status: 200, data: { byteLength: 1000, slice() { return this; } } });
    }, latency);
  });
  await t.open(1);
  await t.answer();
  await t.manifest();
  await t.plays(at);
  await t.advance(ms);
  t.hlsBefore = t.clients.length;
  t.feed = t.ctx.__csTv.feed;
  t.asked0 = t.requests.length;
  return t;
}
const since = (t, re) => t.requests.slice(t.asked0).filter((r) => re.test(r.url));
const deletes = (t, id) => since(t, new RegExp(`^/api/media/hls/${id}$`)).filter((r) => r.method === "DELETE");
async function playOn(t, ms) {
  const v = t.video();
  for (let i = 0; i < ms; i += 250) {
    if (!v.paused) { v.currentTime += 0.25; v.emit("timeupdate"); }
    await t.advance(250);
  }
}

test("#80: the feed's 404 after a release picks the film up under the playing picture: no reload, no words, the feed goes on (before: \"Reconnecting…\" and a new hls.js)", async () => {
  const t = await playing();
  assert.ok(t.feed.aheadOf(300) > 30, `the feed holds a run ahead: ${t.feed.aheadOf(300)} s`);
  assert.equal(t.sessions.length, 1);
  t.gone.add("s0");
  await playOn(t, 3000);
  assert.equal(since(t, /^\/api\/media\/hls\/s0\/stats$/).length, 1, "the session asked once (/stats, not the beat's)");
  assert.equal(t.sessions.length, 2, "one fresh session");
  assert.match(t.sessions[1].query, /^start=30[0-3]\.\d\d&audio=0&native_vod=true&keep=1$/, "where the picture is, the same whole-film ask");
  assert.equal(t.clients.length, t.hlsBefore, "hls.js never reloaded: the picture played on");
  assert.equal(t.ctx.__csTv.feed, t.feed, "the same feed");
  assert.equal(t.feed.lost, false);
  assert.equal(t.note(), "", "no words: nothing stopped");
  assert.equal(t.video().paused, false);
  assert.ok(t.fetched.some((u) => /\/hls\/s1\/seg\d{5}\.m4s/.test(u)), "the feed fetches the fresh session's fragments");
  assert.deepEqual(deletes(t, "s0"), [], "the forgotten session gets no DELETE");
  // The fresh session is the one the beat follows now.
  await playOn(t, 2 * BEAT);
  assert.ok(since(t, /^\/api\/media\/hls\/s1\/stats\?playing=1$/).length >= 1, "the beat asks the fresh session");
  assert.equal(t.sessions.length, 2, "nothing more started");
  assert.equal(t.clients.length, t.hlsBefore);
});

test("#80: the feed holding the whole film, the beat's second 404 picks it up the same way (before: a reload under \"Picking it up again…\")", async () => {
  const t = await playing({ at: 30, count: 30, ms: 6000 });
  const segs = () => t.fetched.filter((u) => /seg/.test(u)).length, held = segs();
  assert.ok(t.feed.aheadOf(30) > 80, `the feed holds the rest of the film: ${t.feed.aheadOf(30)} s`);
  await t.advance(2000);
  assert.equal(segs(), held, "everything held: the feed fetches nothing more, so only the beat can hear the release");
  t.gone.add("s0");
  await playOn(t, 2 * BEAT + 500);
  assert.equal(t.sessions.length, 2, "one fresh session");
  assert.match(t.sessions[1].query, /&native_vod=true&keep=1$/);
  assert.equal(t.clients.length, t.hlsBefore, "hls.js never reloaded");
  assert.equal(t.note(), "");
  assert.deepEqual(deletes(t, "s0"), []);
});

test("#80 guard: another screen's stop (the stopped header on the feed's 404) restarts as on day 3, never picked up", async () => {
  let stop = false;
  const t = await playing({ fragment: (url) => (stop && url.includes("/s0/") ? { status: 404, stopped: "screens", ended: null } : null) });
  stop = true; // the stopped session's fragments only: the restart's own session plays
  await playOn(t, 3000);
  assert.equal(since(t, /^\/api\/media\/hls\/s0\/stats$/).length, 0, "a stop needs no question");
  assert.equal(t.sessions.length, 2, "started again at once (restartStopped)");
  assert.ok(t.clients.length > t.hlsBefore, "a new load, as before");
});

test("#80 guard: no answer from /stats (the NAS not back yet) is not a lost session: \"Reconnecting…\" as before", async () => {
  const t = await playing({ stats: (id) => (id === "s0" ? "throw" : null) });
  t.gone.add("s0");
  await playOn(t, 1000);
  assert.equal(since(t, /^\/api\/media\/hls\/s0\/stats$/).length, 1);
  assert.equal(t.note(), "Reconnecting…");
  assert.equal(t.sessions.length, 1, "no pick-up started");
});

test("#80 guard: the session still known (/stats 200) is no release: \"Reconnecting…\" as before", async () => {
  const t = await playing({ stats: (id) => (id === "s0" ? { audio: "" } : null) });
  t.gone.add("s0"); // its fragments 404, its /stats answers
  await playOn(t, 1000);
  assert.equal(t.note(), "Reconnecting…");
  assert.equal(t.sessions.length, 1, "no pick-up started");
});

test("#80 guard: paused, a forgotten session starts nothing under the picture: the reload in calm words", async () => {
  const t = await playing();
  t.video().pause();
  await t.flush();
  t.gone.add("s0");
  await t.advance(3000);
  assert.ok(t.clients.length > t.hlsBefore, "a reload, not a pick-up under a paused picture");
  assert.notEqual(t.note(), "Reconnecting…");
});

test("#80 guard: little held (the first fragment 404s), the reload as on day 41, not a pick-up", async () => {
  const t = await playing({ goneFirst: true, ms: 1000 });
  assert.ok(t.clients.length > t.hlsBefore || t.sessions.length > 1, "a reload: nothing held to play on");
});

test("#80 guard: a fresh session with another fragment plan is given back and the film reloads", async () => {
  const t = await playing({ plans: [undefined, vod(399)] });
  t.gone.add("s0");
  await playOn(t, 3000);
  assert.equal(deletes(t, "s1").length, 1, "the fresh session given back (DELETE)");
  assert.ok(t.clients.length > t.hlsBefore, "the reload as on day 41");
  assert.equal(t.sessions.length, 3);
});

test("#80 guard: the fresh session refused (a 403 now: access taken away) plays nothing more: the reload hears it", async () => {
  const t = await playing({ refuse: (i) => i >= 1 });
  t.gone.add("s0");
  await playOn(t, 3000);
  assert.ok(t.sessions.length >= 3, `the pick-up refused, then the reload's own ask: ${t.sessions.length}`);
  assert.equal(t.feed.lost, true, "the old feed never resumed");
  assert.ok(!t.fetched.some((u) => /\/hls\/s[12]\//.test(u)), "no fragment of a refused session");
});

// Subtitles through the pick-up (the owner watches with them on). The viewer's kept track (/api/playback's
// tracks.subtitle) on from the start: a whole .vtt (a text track, "s1") and an embedded track ("e2"), answered as the NAS
// cuts one it is still reading (NOTE clearstream-partial / clearstream-covers around the place). Lines every 0.05 s, "tX"
// centred on X s (X ± 0.025), so a shown line reads the caption clock to 0.025 s and a step never lands on a boundary. The pick-up keeps the element and its hls.js (the feed
// swaps its fragments' addresses), so the TV's clock never leaves the film's place: measured at every 0.25 s step.
const STEP = 0.05;
const vttClock = (sec) => new Date(Math.round(sec * 1000)).toISOString().slice(11, 23);
const lines = (from, to) => {
  const out = [];
  for (let k = Math.ceil(from / STEP); k * STEP < to; k++) {
    out.push(`${vttClock(Math.max(0, (k - 0.5) * STEP))} --> ${vttClock((k + 0.5) * STEP)}\nt${(k * STEP).toFixed(2)}`);
  }
  return out;
};
const TRACKS = {
  vtt: { id: "s1", language: "en", forced: false, label: "English", body: () => ["WEBVTT", ...lines(0, 420)].join("\n\n") + "\n\n" },
  embedded: { id: "e2", language: "en", forced: false, label: "English (embedded)", body: () => ["WEBVTT", "NOTE clearstream-partial",
    "NOTE clearstream-covers 240.000 420.000", ...lines(240, 420)].join("\n\n") + "\n\n" },
};
const words = (t) => t.H.screens.player.el.querySelector(".subs").textContent;
function sampled(t, seen) {
  const at = t.video().currentTime, text = words(t), m = /^t(\d+\.\d\d)$/.exec(text);
  seen.push({ at, text, off: m ? Number(m[1]) - at : null });
}
async function watch(t, ms, seen) {
  const v = t.video();
  for (let i = 0; i < ms; i += 250) {
    if (!v.paused) { v.currentTime += 0.25; v.emit("timeupdate"); }
    await t.advance(250);
    sampled(t, seen);
  }
}
for (const kind of ["vtt", "embedded"]) {
  test(`#80 subtitles (${kind}): on through the pick-up, the same track, on time within 0.1 s at every step, never blank`, async () => {
    const { body, ...track } = TRACKS[kind];
    const file = new RegExp(`^/api/media/1/subtitles/${track.id}\\.vtt`);
    const t = await playing({ latency: LAN, more: {
      "/api/playback/1": { position: 300, duration: 5657.12, updated_at: 0, tracks: { subtitle: track } },
      "/api/media/1/subtitles": [track],
      [`/api/media/1/subtitles/${track.id}.vtt`]: () => reply(200, body()),
    } });
    const before = [], after = [];
    await watch(t, 3000, before);
    assert.equal(t.asked(file).length, 1, "the kept track loaded once");
    t.gone.add("s0");
    await watch(t, 8000, after);
    assert.equal(t.sessions.length, 2, "picked up: one fresh session");
    assert.equal(t.clients.length, t.hlsBefore, "hls.js never reloaded");
    for (const x of [...before, ...after]) {
      assert.notEqual(x.off, null, `words at every step (at ${x.at.toFixed(2)} s: ${JSON.stringify(x.text)})`);
      assert.ok(Math.abs(x.off) <= 0.1, `on time within 0.1 s: at ${x.at.toFixed(2)} s it showed ${x.text}`);
    }
    assert.equal(t.asked(file).length, 1, "the same track's lines kept: never asked again, never another track");
    assert.equal(t.asked(/\/api\/playback\/1\/tracks/).filter((r) => r.method === "PUT" || r.method === "POST").length, 0,
      "the kept pick never changed");
  });
}

// The save-ahead resting at the release (#70: its minute's 300 reads used, at the fake's 20 ms a read): nothing it asks
// can hear the release, so the beat does, as with the whole film held: its second 404, ~13 s later here (at most two
// beats). Resting means a minute's run is held (~600 s here), and what the player waits for never rests, so the picture
// and the words play on through the wait; the pacer is not bypassed for it.
test("#80 + #70: the save-ahead resting at the release: the beat's second 404 picks it up, the picture and the words on throughout", async () => {
  const { body, ...track } = TRACKS.vtt;
  const file = new RegExp(`^/api/media/1/subtitles/${track.id}\\.vtt`);
  const t = await playing({ more: {
    "/api/playback/1": { position: 300, duration: 5657.12, updated_at: 0, tracks: { subtitle: track } },
    "/api/media/1/subtitles": [track],
    [`/api/media/1/subtitles/${track.id}.vtt`]: () => reply(200, body()),
  } });
  const seen = [];
  await watch(t, 3000, seen);
  const held = t.fetched.length;
  await watch(t, 500, seen);
  assert.equal(t.fetched.length, held, "resting: the save-ahead asks nothing");
  assert.ok(t.feed.aheadOf(t.video().currentTime) > 300, `a minute's run held: ${t.feed.aheadOf(t.video().currentTime)} s`);
  t.gone.add("s0");
  await watch(t, 2000, seen);
  assert.equal(t.fetched.length, held, "still resting: no fragment asked, so no 404 from the feed");
  assert.equal(t.sessions.length, 1);
  await watch(t, 2 * BEAT, seen);
  assert.equal(since(t, /^\/api\/media\/hls\/s0\/stats\?playing=1$/).length, 2, "the beat's two 404s");
  assert.equal(t.sessions.length, 2, "picked up: one fresh session");
  assert.match(t.sessions[1].query, /&native_vod=true&keep=1$/, "the same whole-film ask");
  assert.equal(t.clients.length, t.hlsBefore, "hls.js never reloaded");
  assert.equal(t.note(), "", "no words: nothing stopped");
  assert.equal(t.video().paused, false);
  assert.deepEqual(deletes(t, "s0"), [], "the forgotten session gets no DELETE");
  for (const x of seen) {
    assert.ok(x.off !== null && Math.abs(x.off) <= 0.1, `words on time at every step: at ${x.at.toFixed(2)} s it showed ${JSON.stringify(x.text)}`);
  }
  assert.equal(t.asked(file).length, 1, "the same track kept");
});

// #876 review: a release can change how the film is encoded (the GPU's session limit, copy now converted, app/gpu.py),
// and the feed swapping its fragments under the same hls.js would feed it another decoder's bytes. The pick-up compares
// the fresh session's init with the held one first; another encoding, or one that can't be told, gives the session back
// and reloads where the picture is, with the same subtitles.
for (const [name, fresh] of [["copy → transcode", "convert"], ["can't be told", "unreadable"]]) {
  test(`#876 review: the fresh session's encoding (${name}) isn't the held one: given back, the reload at the same place with the same subtitles`, async () => {
    const { body, ...track } = TRACKS.vtt;
    const file = new RegExp(`^/api/media/1/subtitles/${track.id}\\.vtt`);
    const t = await playing({ latency: LAN, encoding: (id) => (id === "s0" ? "copy" : fresh), more: {
      "/api/playback/1": { position: 300, duration: 5657.12, updated_at: 0, tracks: { subtitle: track } },
      "/api/media/1/subtitles": [track],
      [`/api/media/1/subtitles/${track.id}.vtt`]: () => reply(200, body()),
    } });
    const before = [];
    await watch(t, 3000, before);
    assert.ok(before.every((x) => x.off !== null && Math.abs(x.off) <= 0.1), "words on time before the release");
    t.gone.add("s0");
    await playOn(t, 3000);
    const at = t.video().currentTime;
    assert.ok(t.fetched.some((u) => /\/hls\/s1\/init\d{5}\.mp4/.test(u)), "the fresh session's init asked first");
    assert.ok(!t.fetched.some((u) => /\/hls\/s1\/seg/.test(u)), "none of its fragments fed under the playing picture");
    assert.equal(deletes(t, "s1").length, 1, "the fresh session given back (DELETE)");
    assert.ok(t.clients.length > t.hlsBefore, "the normal reload (a new hls.js), not the swap");
    assert.equal(t.sessions.length, 3, "the reload's own ask: sign-in and access checked again");
    assert.equal(t.sessions[2].query, `start=${at.toFixed(2)}&audio=0&native_vod=true&keep=1`, "at the same place");
    await t.manifest();
    await t.plays(at);
    const after = [];
    await watch(t, 3000, after);
    for (const x of after) {
      assert.ok(x.off !== null && Math.abs(x.off) <= 0.1, `the same words on time after the reload: at ${x.at.toFixed(2)} s it showed ${x.text}`);
    }
    assert.equal(t.asked(file).length, 1, "the same track kept: never another one");
    assert.equal(t.asked(/\/api\/playback\/1\/tracks/).filter((r) => r.method === "PUT" || r.method === "POST").length, 0,
      "the kept pick never changed");
  });
}

// #894 review (the desk's R1): the web says "Picking it up again…" with 8 s held or less (day 34's quiet rule: more plays on
// through the switch); the TV said nothing at any amount. A TV holding a few seconds when the fresh session's playlist
// answers 503 (a NAS still starting) froze with no words until the pick-up gave up (20 s). `short`: the feed holds the
// playing fragment and the next only (8 s from 5:00): the rest are on their way when the release answers them 404.
function short() {
  let release;
  const released = new Promise((r) => { release = r; });
  const fragment = (url) => {
    const m = /\/s0\/seg(\d{5})/.exec(url);
    return m && +m[1] > 76 ? released.then(() => ({ status: 404, stopped: null, ended: null })) : null;
  };
  return { fragment, release };
}
const fresh = (t) => since(t, /^\/api\/media\/hls\/s1\/index\.m3u8/);
const busy = (asks) => (url, n) => (/\/s1\//.test(url) && n < 1 + asks ? { status: 503, body: "" } : null);

test("#894 review: 8 s held or less, the fresh playlist answering 503: \"Picking it up again…\" while it waits, gone once it plays on", async () => {
  const { fragment, release } = short();
  const t = await playing({ fragment, playlist: busy(5) });
  await playOn(t, 1000);
  const held = t.feed.aheadOf(t.video().currentTime);
  assert.ok(held > 3 && held <= 8, `a few seconds held: ${held} s`);
  t.gone.add("s0");
  release();
  const seen = [];
  for (let i = 0; i < 12; i++) { await playOn(t, 500); seen.push(t.note()); }
  assert.equal(t.sessions.length, 2, "picked up: one fresh session");
  assert.ok(fresh(t).length >= 5, `the fresh playlist asked through its 503s: ${fresh(t).length}`);
  assert.equal(seen[0], "Picking it up again where you are…", `the words while the playlist answers 503: ${JSON.stringify(seen)}`);
  assert.equal(t.clients.length, t.hlsBefore, "hls.js never reloaded");
  assert.equal(t.note(), "", `the words gone once it plays on: ${JSON.stringify(seen)}`);
  assert.equal(t.video().paused, false);
});

test("#894 review guard: more than 8 s held, the same 503s: no words at any step (day 34's quiet rule)", async () => {
  const t = await playing({ playlist: busy(5) });
  assert.ok(t.feed.aheadOf(300) > 8);
  t.gone.add("s0");
  const seen = [];
  for (let i = 0; i < 12; i++) { await playOn(t, 500); seen.push(t.note()); }
  assert.equal(t.sessions.length, 2, "picked up");
  assert.ok(fresh(t).length >= 5, `the fresh playlist asked through its 503s: ${fresh(t).length}`);
  assert.deepEqual(seen.filter(Boolean), [], "no words");
});

test("#894 review nit: an empty 200 playlist is asked again a second later, as a 503 (before: at once, in a tight loop)", async () => {
  const t = await playing({ playlist: (url, n) => (/\/s1\//.test(url) && n < 4 ? { status: 200, body: "" } : null) });
  t.gone.add("s0");
  let first = null;
  for (let i = 0; i < 40 && !first; i++) { await playOn(t, 250); if (fresh(t).length) first = i; }
  assert.notEqual(first, null, "the fresh playlist asked");
  assert.ok(fresh(t).length <= 2, `one ask now, the next a second later: ${fresh(t).length} at once`);
  await playOn(t, 5000);
  assert.equal(t.sessions.length, 2, "picked up");
  assert.equal(t.clients.length, t.hlsBefore, "hls.js never reloaded");
  assert.equal(t.note(), "");
});

// #937 review M1: more than 8 s held starts quietly, but the run can end before the fresh playlist answers (503s for
// 20 s): the picture stopped under the spinner with no words for 12 s or more, until the give-up reload said them. The
// harness picture never runs out, so the test says "waiting" by hand, as the element does when its run ends.
test("#937 review M1: more than 8 s held and the fresh playlist slow, the picture waiting: \"Picking it up again…\" at once, gone once it plays on", async () => {
  const t = await playing({ playlist: busy(15) });
  assert.ok(t.feed.aheadOf(300) > 8);
  t.video().emit("waiting");
  await playOn(t, 250);
  assert.equal(t.note(), "", "a wait with no pick-up running says nothing new");
  t.gone.add("s0");
  for (let i = 0; i < 40 && t.sessions.length < 2; i++) await playOn(t, 250);
  assert.equal(t.sessions.length, 2, "the pick-up started");
  await playOn(t, 3000);
  assert.equal(t.note(), "", "quiet while the picture plays on (day 34's rule)");
  t.video().emit("waiting"); // the run ran out under the 503s
  await t.advance(250);
  assert.equal(t.note(), "Picking it up again where you are…", "the words once the picture waits");
  await playOn(t, 5000);
  assert.equal(t.note(), "Picking it up again where you are…", "still said while the playlist answers 503");
  for (let i = 0; i < 60 && t.note(); i++) await playOn(t, 250);
  assert.equal(t.sessions.length, 2, "picked up, no reload's session");
  assert.equal(t.clients.length, t.hlsBefore, "hls.js never reloaded");
  assert.equal(t.note(), "", "the words gone once it plays on");
});

// #937 review M1-r2: note(null) only hides the note, so its text stayed "Picking it up again…" after the picture played.
// The waiting branch checked the text alone, so a second wait in the same pick-up (or a later pick-up) said nothing.
test("#937 review M1-r2: the picture waits, plays, then waits again while the fresh playlist still answers 503: the words come back", async () => {
  const t = await playing({ playlist: busy(15) });
  assert.ok(t.feed.aheadOf(300) > 8);
  t.gone.add("s0");
  for (let i = 0; i < 40 && t.sessions.length < 2; i++) await playOn(t, 250);
  assert.equal(t.sessions.length, 2, "the pick-up started");
  await playOn(t, 1000);
  t.video().emit("waiting");
  await t.advance(250);
  assert.equal(t.note(), "Picking it up again where you are…", "the words at the first wait");
  t.video().emit("playing");
  await playOn(t, 250);
  assert.equal(t.note(), "", "gone while it plays");
  t.video().emit("waiting"); // still under the 503s
  await t.advance(250);
  assert.equal(t.note(), "Picking it up again where you are…", "the words again at the second wait (before: silent)");
  for (let i = 0; i < 80 && t.note(); i++) await playOn(t, 250);
  assert.equal(t.sessions.length, 2, "picked up, no reload's session");
  assert.equal(t.clients.length, t.hlsBefore, "hls.js never reloaded");
  assert.equal(t.note(), "", "the words gone once it plays on");
});

// #937 review S1: fetch has no timeout, so a start ask or a playlist ask that never answered kept the pick-up waiting
// for ever: no reload, no words. One timer around the whole pick-up (PICK_UP_MAX_MS, 25 s) gives up into the reload.
for (const [what, more, answer] of [
  ["the fresh session's start", {}, false],
  ["the fresh playlist", { "/api/media/hls/s1/index.m3u8": () => new Promise(() => {}) }, true],
]) {
  test(`#937 review S1: ${what} never answering: the pick-up gives up within 25 s into the reload, in its words`, async () => {
    const t = await playing({ more });
    t.gone.add("s0");
    const v = t.video();
    let picked = null;
    for (let i = 0; i < 160; i++) {
      if (!v.paused) { v.currentTime += 0.25; v.emit("timeupdate"); }
      await t.advance(250, { answer }); // false: no session ask answered (the playing one was, in playing())
      if (picked === null && t.sessions.length >= 2) picked = i;
      if (t.sessions.length >= 3) break;
    }
    assert.notEqual(picked, null, "the pick-up started");
    assert.equal(t.sessions.length, 3, `given up into the reload's fresh ask (before: waiting for ever with ${t.sessions.length - 1} asks)`);
    assert.equal(t.note(), "Picking it up again where you are…", "the reload's calm words");
  });
}

// #894 review: no test checked that subtitles turned off stay off through a pick-up (many people keep them on; some
// turn them off). The viewer's kept choice is off ("off" in /api/playback's tracks.subtitle) with a track there to pick.
test("#894 review: subtitles turned off stay off through the pick-up: no words, no track asked, the choice unchanged", async () => {
  const { body, ...track } = TRACKS.vtt;
  const file = new RegExp(`^/api/media/1/subtitles/${track.id}\\.vtt`);
  const t = await playing({ latency: LAN, more: {
    "/api/playback/1": { position: 300, duration: 5657.12, updated_at: 0, tracks: { subtitle: "off" } },
    "/api/media/1/subtitles": [track],
    [`/api/media/1/subtitles/${track.id}.vtt`]: () => reply(200, body()),
  } });
  const seen = [];
  await watch(t, 3000, seen);
  t.gone.add("s0");
  await watch(t, 8000, seen);
  assert.equal(t.sessions.length, 2, "picked up: one fresh session");
  assert.equal(t.clients.length, t.hlsBefore, "hls.js never reloaded");
  assert.deepEqual(seen.filter((x) => x.text).map((x) => `${x.at.toFixed(2)}: ${x.text}`), [], "no words at any step");
  assert.equal(t.asked(file).length, 0, "no track asked");
  assert.equal(t.asked(/\/api\/playback\/1\/tracks/).filter((r) => r.method === "PUT" || r.method === "POST").length, 0,
    "the kept choice never changed");
});
