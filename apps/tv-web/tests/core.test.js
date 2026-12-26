"use strict";
// node --test tests/ : logic of the TV app without a browser.
const test = require("node:test");
const assert = require("node:assert/strict");
const CS = require("../www/js/core.js");

const tick = () => new Promise((r) => setImmediate(r));
async function until(fn, ms = 2000) {
  const end = Date.now() + ms;
  while (!fn()) {
    if (Date.now() > end) throw new Error("timed out waiting");
    await tick();
  }
}

test("remote keys: webOS, Tizen, keyboard; Backspace edits while typing", () => {
  assert.equal(CS.keyAction({ keyCode: 461 }), "back");
  assert.equal(CS.keyAction({ keyCode: 10009 }), "back");
  assert.equal(CS.keyAction({ keyCode: 27 }), "back");
  assert.equal(CS.keyAction({ keyCode: 8 }), "back");
  assert.equal(CS.keyAction({ keyCode: 8 }, true), null);
  assert.equal(CS.keyAction({ keyCode: 415 }), "play");
  assert.equal(CS.keyAction({ keyCode: 19 }), "pause");
  assert.equal(CS.keyAction({ keyCode: 10252 }), "playpause");
  assert.equal(CS.keyAction({ keyCode: 417 }), "ff");
  assert.equal(CS.keyAction({ keyCode: 412 }), "rw");
  assert.equal(CS.keyAction({ keyCode: 0, key: "ArrowLeft" }), "left");
  assert.equal(CS.keyAction({ keyCode: 53 }), "digit");
  assert.equal(CS.platformOf("Mozilla/5.0 (Web0S; Linux/SmartTV) Chrome/53", {}), "webos");
  assert.equal(CS.platformOf("Mozilla/5.0 (SMART-TV; Linux; Tizen 5.0)", {}), "tizen");
  assert.equal(CS.platformOf("Mozilla/5.0 (X11; Linux) Chrome/120", {}), "browser");
});

test("spatial navigation picks the aligned neighbour, not the diagonal one", () => {
  const from = { left: 100, top: 100, width: 200, height: 300 };
  const below = { id: "below", rect: { left: 120, top: 500, width: 200, height: 300 } };
  const diag = { id: "diag", rect: { left: 400, top: 450, width: 200, height: 300 } };
  const right = { id: "right", rect: { left: 330, top: 100, width: 200, height: 300 } };
  const farRight = { id: "far", rect: { left: 560, top: 100, width: 200, height: 300 } };
  assert.equal(CS.pickNext(from, [below, diag, right, farRight], "down").id, "below");
  assert.equal(CS.pickNext(from, [below, diag, right, farRight], "right").id, "right");
  assert.equal(CS.pickNext(from, [below, diag, right], "left"), null);
  assert.equal(CS.pickNext(from, [below, diag, right], "up"), null);
  // A short next row (one card far left) wins over an aligned card two rows down.
  const card = { left: 620, top: 100, width: 236, height: 354 };
  const shortRow = { id: "short", rect: { left: 96, top: 540, width: 236, height: 354 } };
  const twoDown = { id: "two", rect: { left: 620, top: 980, width: 236, height: 354 } };
  assert.equal(CS.pickNext(card, [twoDown, shortRow], "down").id, "short");
});

test("left/right never jumps up or down into another row (day 39 D-pad sweep)", () => {
  // The last card of a short row, a tab above it and a card in the next row down: Right has nowhere beside it to
  // go, so it stays put (null) instead of climbing to the tab or dropping into the row below.
  const last = { left: 96, top: 400, width: 236, height: 354 };
  const tab = { id: "tab", rect: { left: 400, top: 40, width: 160, height: 60 } };
  const nextRow = { id: "next", rect: { left: 360, top: 800, width: 236, height: 354 } };
  assert.equal(CS.pickNext(last, [tab, nextRow], "right"), null);
  assert.equal(CS.pickNext(last, [tab, nextRow], "left"), null);
  // A neighbour that overlaps only partly (a keyboard beside a results grid) is still beside it, and the nearest wins.
  const key = { left: 600, top: 300, width: 80, height: 80 };
  const result = { id: "result", rect: { left: 900, top: 250, width: 236, height: 354 } };
  const far = { id: "far", rect: { left: 1200, top: 250, width: 236, height: 354 } };
  assert.equal(CS.pickNext(key, [far, result, tab], "right").id, "result");
  // Up/Down still cross between rows.
  assert.equal(CS.pickNext(last, [tab, nextRow], "down").id, "next");
});

test("rail keeps focus at the left edge without sliding past the end", () => {
  assert.equal(CS.railOffset(0, 300, 10, 1800), 0);
  assert.equal(CS.railOffset(3, 300, 10, 1800), 900);
  assert.equal(CS.railOffset(9, 300, 10, 1800), 1200);
  assert.equal(CS.railOffset(4, 300, 3, 1800), 0);
});

// Day 27 (lean): core.js's normalizeServer went; the launcher has its own (launcher/launcher.js `normalize`), and the
// app never called this one.

test("formatting", () => {
  assert.equal(CS.fmtTime(0), "0:00");
  assert.equal(CS.fmtTime(65.9), "1:05");
  assert.equal(CS.fmtTime(3725), "1:02:05");
  assert.equal(CS.fmtBytes(1.5 * CS.GB), "1.5 GB");
  assert.equal(CS.fmtBytes(200 * CS.MB), "200 MB");
  assert.equal(CS.audioLabel({ language: "fra", channels: 6 }, 0), "French · 5.1");
  assert.equal(CS.audioLabel({ title: "Director's commentary", channels: 2 }, 1), "Commentary · Stereo");
  assert.equal(CS.decodeEntities("Judith O&apos;Dea &amp; Karl &#8212; &#x41;&unknown;"), "Judith O'Dea & Karl \u2014 A&unknown;");
});

test("resume: newer local checkpoint wins on the server's clock; finished titles start over", () => {
  const now = 1_700_000_000_000;
  const server = { position: 100, duration: 1000, updated_at: now / 1000 - 600, server_time: now / 1000 + 30 };
  const local = { position: 300, duration: 1000, updated_at: now / 1000 - 60 };
  assert.equal(CS.pickProgress(server, local, now).source, "local");
  assert.equal(CS.pickProgress(server, { ...local, updated_at: now / 1000 - 9 * 86400 }, now).source, "server");
  assert.equal(CS.pickProgress(server, { ...local, updated_at: now / 1000 + 3600 }, now).source, "server");
  assert.equal(CS.pickProgress(server, null, now).offset, 30000);
  assert.equal(CS.resumePoint({ position: 300, duration: 1000 }), 297);
  assert.equal(CS.resumePoint({ position: 980, duration: 1000 }), 0);
  assert.equal(CS.resumePoint({ position: 2, duration: 1000 }), 0);
});

test("next episode: server match or file name, skipping specials and gaps", () => {
  const f = (id, rel, season = null, episodes = []) => ({ media: { id, rel_path: rel, size: 1 }, season, episodes });
  const files = [
    f(1, "Show/Season 1/Show.S01E01.mkv"),
    f(3, "Show/Season 1/Show.S01E03.mkv"),
    f(2, "Show/Season 1/Show.S01E02.mkv"),
    f(9, "Show/Specials/Show.S00E01.mkv"),
    f(5, "Show/Season 2/Show.2x01.mkv"),
    f(7, "x.mkv", 2, [2]),
  ];
  assert.equal(CS.nextEpisodeFile(files, 1).file.media.id, 2);
  assert.equal(CS.nextEpisodeFile(files, 2).file.media.id, 3);
  assert.equal(CS.nextEpisodeFile(files, 3).file.media.id, 5);
  assert.equal(CS.nextEpisodeFile(files, 5).file.media.id, 7);
  assert.equal(CS.nextEpisodeFile(files, 7), null);
  assert.equal(CS.nextEpisodeFile(files, 9), null); // day 27: groupOfMedia went (the app uses lib.byMedia)
});

test("seek accumulator: quick presses become one seek, held keys accelerate", () => {
  const commits = [];
  let pending = null;
  const acc = new CS.SeekAccumulator({ onCommit: (t) => commits.push(t), schedule: (fn) => (pending = fn), cancel: () => {} });
  acc.nudge(1, 100, 1000);
  acc.nudge(1, 100, 1000);
  acc.nudge(-1, 100, 1000);
  assert.equal(acc.target, 110);
  pending();
  assert.deepEqual(commits, [110]);
  for (let i = 0; i < 20; i++) acc.nudge(1, 0, 10000, i > 0);
  assert.equal(acc.target, 10 * 5 + 30 * 10 + 60 * 5);
  acc.commit();
  acc.nudge(-1, 5, 1000);
  assert.equal(acc.target, 0);
  acc.nudge(1, 0, 15);
  acc.nudge(1, 0, 15);
  assert.equal(acc.target, 14);
});

const PLAYLIST = ["#EXTM3U", "#EXT-X-VERSION:7", "#EXT-X-PLAYLIST-TYPE:VOD", "#EXT-X-TARGETDURATION:4"];
for (let i = 0; i < 10; i++) {
  PLAYLIST.push(`#EXT-X-MAP:URI="init${String(i).padStart(5, "0")}.mp4?playback_token=t"`);
  PLAYLIST.push("#EXTINF:3.000,", `seg${String(i).padStart(5, "0")}.m4s?playback_token=t`);
}
PLAYLIST.push("#EXT-X-ENDLIST");
const TEXT = PLAYLIST.join("\n");
const URL0 = "http://tv.test/api/media/hls/abc/index.m3u8?playback_token=t";

function fakeServer(opts = {}) {
  const log = [];
  const fetcher = (url, signal) => {
    log.push(url);
    const m = /\/(init|seg)(\d{5})/.exec(url);
    if (opts.respond) {
      const r = opts.respond(url, log.length);
      if (r) return r;
    }
    if (opts.hang && opts.hang(url)) {
      return new Promise((_, reject) => { signal.onabort = () => reject(Object.assign(new Error("aborted"), { status: 0 })); });
    }
    const size = m[1] === "init" ? 10 : 1000;
    return Promise.resolve({ status: 200, retryAfter: null, data: new Uint8Array(size).fill(+m[2]).buffer });
  };
  return { log, fetcher };
}

test("playlist plan, stable names and segment lookup", () => {
  const segs = CS.parseVodPlaylist(TEXT, URL0);
  assert.equal(segs.length, 10);
  assert.equal(segs[2].media, "http://tv.test/api/media/hls/abc/seg00002.m4s?playback_token=t");
  assert.equal(segs[2].init, "http://tv.test/api/media/hls/abc/init00002.mp4?playback_token=t");
  assert.equal(segs[3].start, 9);
  const a = CS.greedyName({ id: 4, mtime: 12.6 }, "a0", TEXT);
  const b = CS.greedyName({ id: 4, mtime: 12.6 }, "a0", TEXT.replace(/playback_token=t/g, "playback_token=zz"));
  assert.equal(a, b, "a new session (new token) keeps the same cache");
  assert.notEqual(a, CS.greedyName({ id: 4, mtime: 12.6 }, "a1", TEXT));
  assert.equal(CS.segmentAt(segs, 10.5), 3);
  assert.equal(CS.resolveUrl("/x/y", "http://h:1/a/b?c"), "http://h:1/x/y");
});

test("budget: auto takes up to 2 GB within 60% of the offer; tiny offers mean memory only", () => {
  const GB = CS.GB;
  assert.equal(CS.chooseBudget({ choice: "auto", quota: 10 * GB, usage: 0 }), 2 * GB);
  assert.equal(CS.chooseBudget({ choice: "auto", quota: 2 * GB, usage: 0 }), Math.floor(1.2 * GB));
  assert.equal(CS.chooseBudget({ choice: 4, quota: 3 * GB, usage: 1 * GB, ours: 1 * GB }), Math.floor(2.7 * GB));
  assert.equal(CS.chooseBudget({ choice: "auto", quota: 100 * CS.MB, usage: 0 }), 0);
  assert.equal(CS.chooseBudget({ choice: 1 }), GB);
  assert.equal(CS.memoryBudget(4, false), 320 * CS.MB);
  assert.equal(CS.memoryBudget(undefined, false), 128 * CS.MB);
});

test("feed downloads everything in order, one at a time, into storage; reopen fetches nothing", async () => {
  const store = new CS.MemoryStore();
  const srv = fakeServer();
  let inflight = 0, maxInflight = 0;
  const fetcher = (u, s) => {
    inflight++; maxInflight = Math.max(maxInflight, inflight);
    return srv.fetcher(u, s).then((r) => { inflight--; return r; });
  };
  const feed = CS.createFeed({ playlist: URL0, text: TEXT, name: "film", store, fetcher });
  feed.start();
  await until(() => feed.complete);
  assert.equal(maxInflight, 1);
  const order = srv.log.map((u) => /(init|seg)(\d{5})/.exec(u)).map((m) => m[1] + +m[2]);
  assert.deepEqual(order.slice(0, 4), ["init0", "seg0", "init1", "seg1"]);
  assert.deepEqual(feed.ranges(), [[0, 30]]);
  feed.destroy();

  const again = fakeServer();
  const reopened = CS.createFeed({ playlist: URL0, text: TEXT, name: "film", store, fetcher: again.fetcher });
  reopened.start();
  const data = await reopened.get(7, "media");
  assert.equal(new Uint8Array(data)[0], 7);
  assert.equal(again.log.length, 0);
  assert.ok(reopened.complete);
  reopened.destroy();
});

test("a resumed film is collected ahead first, then the beginning", async () => {
  const srv = fakeServer();
  const feed = CS.createFeed({ playlist: URL0, text: TEXT, name: "resume", store: new CS.MemoryStore(), fetcher: srv.fetcher });
  feed.position(16); // resume at 0:16 = fragment 5
  feed.start();
  await until(() => feed.complete);
  const order = srv.log.filter((u) => /seg/.test(u)).map((u) => +/seg(\d{5})/.exec(u)[1]);
  assert.deepEqual(order, [5, 6, 7, 8, 9, 0, 1, 2, 3, 4]);
  feed.destroy();
});

test("a seek aborts the prefetch in flight and fetches the target next", async () => {
  const srv = fakeServer({ hang: (u) => /seg00001/.test(u) });
  const feed = CS.createFeed({ playlist: URL0, text: TEXT, name: "s", store: new CS.MemoryStore(), fetcher: srv.fetcher });
  feed.start();
  await until(() => srv.log.some((u) => /seg00001/.test(u)));
  const got = await feed.get(8, "media", {});
  assert.equal(new Uint8Array(got)[0], 8);
  const after = srv.log.slice(srv.log.findIndex((u) => /seg00001/.test(u)) + 1);
  assert.match(after[0], /init00008/);
  assert.equal(feed.stats.aborted, 1);
  feed.destroy();
});

test("503 is retried after Retry-After; 404 calls onDead once and fails waiters", async () => {
  let n = 0;
  const waits = [];
  const srv = fakeServer({ respond: (u) => (/seg00000/.test(u) && n++ === 0 ? Promise.resolve({ status: 503, retryAfter: "2" }) : null) });
  const feed = CS.createFeed({ playlist: URL0, text: TEXT, name: "r", store: new CS.MemoryStore(), fetcher: srv.fetcher,
    wait: (ms) => { waits.push(ms); return Promise.resolve(); } });
  const first = await feed.get(0, "media", {});
  assert.equal(new Uint8Array(first)[0], 0);
  assert.deepEqual(waits, [2000]);
  feed.destroy();

  let dead = 0;
  const gone = fakeServer({ respond: (u) => (/seg00002/.test(u) ? Promise.resolve({ status: 404 }) : null) });
  const f2 = CS.createFeed({ playlist: URL0, text: TEXT, name: "d", store: new CS.MemoryStore(), fetcher: gone.fetcher,
    onDead: () => dead++ });
  await assert.rejects(f2.get(2, "media", {}), (e) => e.status === 404);
  assert.equal(dead, 1);
  f2.destroy();
});

test("day 3 signals: a stopped session's 404 is told apart from a plain one, from every kind of answer", () => {
  const fetched = (status, header) => ({ status, headers: new Map(header ? [["X-Clearstream-Stopped", header]] : []) });
  assert.equal(CS.stoppedBy(fetched(404, "account")), "account");
  assert.equal(CS.stoppedBy(fetched(404, "share")), "share");
  assert.equal(CS.stoppedBy(fetched(404)), "", "plain end (deploy, reaper) or a server before day 3");
  assert.equal(CS.stoppedBy(fetched(200, "account")), "");
  const xhr = { status: 404, getResponseHeader: (n) => (n === "X-Clearstream-Stopped" ? "account" : null) };
  assert.equal(CS.stoppedBy(xhr), "account", "hls.js's networkDetails");
  assert.equal(CS.stoppedBy({ status: 404, stopped: null }), "", "xhrFetch without the header");
  assert.equal(CS.stoppedBy({ status: 404, stopped: "share" }), "share");
  assert.equal(CS.stoppedBy(null), "");
  const v = { paused: false, seeking: false, ended: false, readyState: 4 };
  assert.ok(CS.playingNow(v));
  assert.ok(!CS.playingNow(Object.assign({}, v, { paused: true })));
  assert.ok(!CS.playingNow(Object.assign({}, v, { readyState: 2 })), "waiting for data");
  assert.ok(!CS.playingNow(Object.assign({}, v, { seeking: true })));
});

test("day 3 signals: the feed passes the stopped header to onDead; a plain 404 keeps the old path", async () => {
  for (const [stopped, want] of [["account", "account"], [null, ""]]) {
    const seen = [];
    const srv = fakeServer({ respond: (u) => (/seg00001/.test(u) ? Promise.resolve({ status: 404, stopped }) : null) });
    const feed = CS.createFeed({ playlist: URL0, text: TEXT, name: "x" + want, store: new CS.MemoryStore(), fetcher: srv.fetcher,
      onDead: (ex) => seen.push(ex) });
    await assert.rejects(feed.get(1, "media", {}), (e) => e.status === 404);
    assert.equal(seen.length, 1);
    assert.equal(seen[0].stopped, want);
    feed.destroy();
  }
});

test("day 3 signals: the heartbeat asks with playing=1 only while the picture moves, and reports a stopped session", async () => {
  const asked = [];
  let answer = { status: 200, headers: new Map() }, session = "abc", playing = false, stoppedWhy = null;
  const beat = CS.sessionBeat({
    session: () => session, playing: () => playing, onStopped: (why) => { stoppedWhy = why; },
    fetch: (url) => { asked.push(url); return typeof answer === "function" ? answer() : Promise.resolve(answer); },
  });
  assert.equal(await beat(), false);
  assert.equal(asked.length, 0, "paused or buffering: nothing asked");
  playing = true;
  assert.equal(await beat(), false);
  assert.deepEqual(asked, ["/api/media/hls/abc/stats?playing=1"]);
  answer = { status: 404, headers: new Map() };
  assert.equal(await beat(), false, "a plain 404 is left to the player's own path");
  assert.equal(stoppedWhy, null);
  answer = { status: 404, headers: new Map([["X-Clearstream-Stopped", "account"]]) };
  assert.equal(await beat(), true);
  assert.equal(stoppedWhy, "account");
  // The answer for a session this TV has already left is ignored.
  stoppedWhy = null;
  answer = () => { session = "next"; return Promise.resolve({ status: 404, headers: new Map([["X-Clearstream-Stopped", "account"]]) }); };
  assert.equal(await beat(), false);
  assert.equal(stoppedWhy, null);
  // One at a time; an unreachable server changes nothing.
  let release;
  answer = () => new Promise((r) => { release = r; });
  const first = beat();
  assert.equal(await beat(), false);
  const count = asked.length;
  release({ status: 200, headers: new Map() });
  await first;
  answer = () => Promise.reject(new Error("offline"));
  assert.equal(await beat(), false);
  assert.equal(asked.length, count + 1);
  session = null;
  assert.equal(await beat(), false);
  assert.equal(asked.length, count + 1, "no session, nothing asked");
});

test("network drops are retried with backoff and never surface to the player", async () => {
  let fails = 3;
  const srv = fakeServer({ respond: (u) => (/seg00000/.test(u) && fails-- > 0 ? Promise.reject(new Error("net")) : null) });
  const waits = [];
  const feed = CS.createFeed({ playlist: URL0, text: TEXT, name: "n", fetcher: srv.fetcher, store: new CS.MemoryStore(),
    wait: (ms) => { waits.push(ms); return Promise.resolve(); } });
  const d = await feed.get(0, "media", {});
  assert.equal(new Uint8Array(d)[0], 0);
  assert.deepEqual(waits, [500, 1000, 2000]);
  feed.destroy();
});

test("space: older films are evicted first; then a run ahead in memory that follows the playhead", async () => {
  const store = new CS.MemoryStore();
  await store.put("old", 0, new ArrayBuffer(10), new ArrayBuffer(3000));
  store.index.old.used = 1;
  const srv = fakeServer();
  const feed = CS.createFeed({ playlist: URL0, text: TEXT, name: "new", store, fetcher: srv.fetcher, budget: () => 5050,
    memoryCap: 2500 });
  feed.start();
  await until(() => feed.full);
  assert.equal(store.index.old, undefined, "the least recently watched film went first");
  assert.equal(feed.stored, 5);
  await until(() => srv.log.length >= 14);
  await new Promise((r) => setTimeout(r, 30));
  const fetched = srv.log.length;
  assert.ok(fetched < 20, "memory-only run ahead stops before the end: " + fetched);
  feed.position(25); // playback moved on: the run ahead follows it (fragment 7 is behind it now)
  await until(() => srv.log.some((u) => /seg00009/.test(u)));
  assert.ok(!srv.log.some((u) => /seg00007/.test(u)));
  feed.destroy();
});

test("quota errors stop storing without stopping playback", async () => {
  const store = new CS.MemoryStore(2100);
  const srv = fakeServer();
  const feed = CS.createFeed({ playlist: URL0, text: TEXT, name: "q", store, fetcher: srv.fetcher, memoryCap: 1e9 });
  feed.start();
  await until(() => feed.full);
  assert.equal(feed.stored, 2);
  const late = await feed.get(9, "media", {});
  assert.equal(new Uint8Array(late)[0], 9);
  feed.destroy();
});

test("hls.js loader serves from the feed and releases its place on abort", async () => {
  const srv = fakeServer({ hang: (u) => /seg00004/.test(u) });
  const feed = CS.createFeed({ playlist: URL0, text: TEXT, name: "l", store: new CS.MemoryStore(), fetcher: srv.fetcher });
  function Base() { this.stats = { loading: {}, aborted: false }; }
  Base.prototype.load = () => { throw new Error("playlists only"); };
  Base.prototype.abort = () => {};
  Base.prototype.destroy = () => {};
  const Loader = CS.greedyLoader(feed, Base);
  const ok = new Loader({});
  const result = await new Promise((resolve, reject) => ok.load({ url: "http://tv.test/api/media/hls/abc/seg00002.m4s?playback_token=t" }, {},
    { onSuccess: (r) => resolve(r), onError: reject }));
  assert.equal(new Uint8Array(result.data)[0], 2);
  const stuck = new Loader({});
  let aborted = false, errored = false;
  stuck.load({ url: "http://tv.test/api/media/hls/abc/seg00004.m4s" }, {}, { onSuccess: () => {}, onError: () => (errored = true), onAbort: () => (aborted = true) });
  await tick();
  stuck.abort();
  await tick();
  assert.ok(aborted);
  assert.ok(!errored);
  feed.destroy();
});

test("subtitles: WebVTT cues", () => {
  const cues = CS.parseVtt("WEBVTT\n\n1\n00:00:01.000 --> 00:00:03.500\n<i>Hello</i>\nthere\n\n00:01:00,000 --> 00:01:02,000\nLater");
  assert.equal(cues.length, 2);
  assert.equal(CS.cueAt(cues, 2), "Hello\nthere");
  assert.equal(cues[1].start, 60);
  assert.equal(CS.cueAt(cues, 10), "");
});

test("subtitles: picture tracks are never offered or picked from a remembered choice", () => {
  // What /api/media/{id}/subtitles answers since round 3: picture subtitles listed with `unavailable`, no language.
  const list = [
    { id: "e0", language: "eng", label: "English" },
    { id: "i3", language: null, label: "English – picture subtitles", unavailable: "picture subtitles" },
    { id: "x1", language: "fre", label: "French" },
  ];
  assert.deepEqual(CS.textSubtitles(list).map((t) => t.id), ["e0", "x1"]);
  assert.deepEqual(CS.textSubtitles(null), []);
  assert.equal(CS.rememberedSubtitle(list, "i3"), null); // remembered before the server marked it unavailable
  assert.equal(CS.rememberedSubtitle(list, "fre").id, "x1");
  assert.equal(CS.rememberedSubtitle(list, "e0").id, "e0");
  assert.equal(CS.rememberedSubtitle(list, "off"), null);
  assert.equal(CS.rememberedSubtitle([list[1]], "i3"), null);
});

test("bug #26: \"Get English subtitles\" is listed but never picked by itself", () => {
  // What the server lists for a file with no English yet (tests/test_d38_get_subtitles.py PRESS), and the picks base TV
  // apps kept after a press: {"id": "find"} for the file and {"language": "find"} for the show.
  const press = { id: "find", language: "", forced: false, default: false, action: "find", label: "Get English subtitles", auto: "any" };
  const list = [press, { id: "x1", language: "fre", label: "French" }];
  assert.deepEqual(CS.textSubtitles(list).map((t) => t.id), ["find", "x1"], "the menu still offers the press");
  assert.equal(CS.rememberedSubtitle(list, { id: "find", language: "", forced: false }), null);
  assert.equal(CS.rememberedSubtitle(list, JSON.stringify({ language: "find", forced: false })), null);
  assert.equal(CS.rememberedSubtitle(list, "find"), null);
  assert.equal(CS.rememberedSubtitle(list, { id: "s9", language: "", forced: false }), null, "no blank-language match");
  assert.equal(CS.autoSubtitle(list, "spa", "en"), null, "the server's auto pick never lands on an action");
  assert.equal(CS.autoSubtitle([press], "eng", "en"), null);
});

test("round 3: a hand-off brings back the track, not just its language (Signs & Songs vs Full)", () => {
  const list = [
    { id: "e0", language: "en", forced: true, label: "English Signs & Songs" },
    { id: "e1", language: "en", forced: false, label: "English Full" },
  ];
  assert.equal(CS.rememberedSubtitle(list, { id: "e1", language: "en", forced: false }).id, "e1", "by id");
  assert.equal(CS.rememberedSubtitle(list, { id: "s9", language: "en", forced: false }).id, "e1", "the id gone: language and kind");
  assert.equal(CS.rememberedSubtitle(list, { id: "s9", language: "en", forced: true }).id, "e0");
  assert.equal(CS.rememberedSubtitle([list[0]], { id: "s9", language: "en", forced: false }), null, "never by language alone");
  assert.equal(CS.rememberedSubtitle(list, JSON.stringify({ language: "en", forced: true })).id, "e0", "show keeps forced intent");
  assert.equal(CS.rememberedSubtitle(list, JSON.stringify({ language: "en", forced: false })).id, "e1");
  assert.equal(CS.rememberedSubtitle([list[1]], JSON.stringify({ language: "en", forced: true })), null, "no wrong kind");
  assert.equal(CS.rememberedSubtitle(list, "en").id, "e1", "a show's language pick: the full track first, as the web");
});

test("day 28: with no pick kept for the show, the server's pick for the soundtrack playing", () => {
  // /api/media/{id}/subtitles marks app/language.py's picks for the account's language (here English).
  const list = [
    { id: "e0", language: "en", forced: true, auto: "same", label: "English (Forced)" },
    { id: "e1", language: "en", auto: "other", label: "English" },
    { id: "e2", language: "es", label: "Spanish" },
  ];
  assert.equal(CS.autoSubtitle(list, "eng", "en").id, "e0", "English audio: only the forced track");
  assert.equal(CS.autoSubtitle(list, "spa", "en").id, "e1", "Spanish audio: the full English track");
  assert.equal(CS.autoSubtitle(list, "und", "en").id, "e0", "an unknown soundtrack is not called foreign");
  assert.equal(CS.autoSubtitle([list[2]], "spa", "en"), null, "nothing marked: nothing comes on");
  assert.equal(CS.autoSubtitle([{ id: "s0", auto: "any" }], "fre", "en").id, "s0");
});

test("device sign-in polling (proposed API) ends on approval, denial or expiry", async () => {
  const replies = [{ status: 428 }, { status: 428 }, { status: 200, body: { authenticated: true, csrf_token: "c" } }];
  const r = await CS.pollDeviceLogin(() => Promise.resolve(replies.shift()), "dc", { wait: () => Promise.resolve() });
  assert.equal(r.status, "ok");
  const d = await CS.pollDeviceLogin(() => Promise.resolve({ status: 403 }), "dc", { wait: () => Promise.resolve() });
  assert.equal(d.status, "denied");
  let t = 0;
  const e = await CS.pollDeviceLogin(() => Promise.resolve({ status: 428 }), "dc",
    { wait: () => Promise.resolve(), now: () => (t += 100000), expiresIn: 300 });
  assert.equal(e.status, "expired");
});
