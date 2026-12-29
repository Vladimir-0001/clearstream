// Bugfinder #257, TV channels (clearstream-nas/docs/CHANNELS.md), run on the whole TV app (tv_harness.js): a channel
// plays from the person's own library at once, Up/Down flips, Back leaves, and it never sends a place, a track pick or
// a finish (no PUT at all), so a lost server mark (a restart, a direct file, the mark's end) still writes nothing.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, film, series, reply } = require("./tv_harness.js");

const genres = (it, g, mtime) => {
  it.title = Object.assign({}, it.title, { genres: g });
  it.files.forEach((f, i) => { f.media.mtime = mtime + i; });
  return it;
};
// Mixed and Comedy fill up; Drama (two titles) is too thin to show.
const LIBRARY = () => [
  genres(series(100, 4, "Show A"), ["Comedy"], 1000), genres(series(110, 4, "Show B"), ["Comedy"], 2000),
  genres(film(120, "Film C"), ["Comedy"], 3000), genres(film(200, "Film D"), ["Drama"], 500), genres(film(201, "Film E"), ["Drama"], 600),
];
const page = (t) => t.H.screens.channels.el;
const video = (t) => page(t).querySelector("video");
const hlsAsks = (t) => t.requests.filter((r) => /^\/api\/media\/\d+\/hls$/.test(r.path));
const midOf = (r) => +/\/media\/(\d+)\//.exec(r.path)[1];
const noPlace = (t) => {
  assert.deepEqual(t.requests.filter((r) => r.method === "PUT").map((r) => r.path), [], "a channel sends no place and no picks");
};
// The picture runs with the clock from `at` (seconds of this load).
function runs(t, at = 0) {
  const v = video(t), from = t.now();
  Object.defineProperty(v, "currentTime", { configurable: true, get: () => at + (t.now() - from) / 1000, set() {} });
  v.paused = false;
  v.emit("playing");
  return t.flush();
}
async function channels(t) {
  t.H.show("channels", {});
  await t.advance(10);
  await t.answer();
  await t.advance(10);
  await t.client().fire(t.Hls.Events.MANIFEST_PARSED, {});
  await runs(t);
}

test("the Channels tab sits in the TV's own menu", async () => {
  const t = await tv({ library: LIBRARY() });
  const tabs = t.H.screens.home.el.querySelectorAll(".tab").map((el) => el.textContent);
  assert.ok(tabs.includes("Channels"), tabs.join(", "));
  assert.ok(tabs.indexOf("Channels") > tabs.indexOf("Series") && tabs.indexOf("Channels") < tabs.indexOf("My List"));
});

test("batch 8: Channels is off by default; its line in Settings shows the tab in every row at once, and hides it again", async () => {
  const t = await tv({ library: LIBRARY() });
  const tab = (name) => t.H.screens[name].el.querySelectorAll(".tab").find((el) => el.getAttribute("data-tab") === "channels");
  const row = () => t.H.screens.settings.el.querySelectorAll(".setting").find((el) => /^Channels/.test(el.textContent));
  assert.ok(tab("home").classList.contains("hidden"), "off on a new TV: not in the row");
  t.H.show("settings", {});
  await t.advance(10);
  assert.ok(tab("settings").classList.contains("hidden"));
  assert.equal(row().textContent, "ChannelsOff");
  t.H.nav.current = row();
  await t.key("ok");
  await t.advance(10);
  assert.equal(row().textContent, "ChannelsOn");
  assert.equal(t.storage.get("cs-tv:channels-tab"), "on", "kept on this TV");
  assert.ok(!tab("settings").classList.contains("hidden"), "this row at once");
  assert.ok(!tab("home").classList.contains("hidden"), "and Home's row, drawn before");
  t.H.nav.current = row();
  await t.key("ok");
  await t.advance(10);
  assert.ok(tab("home").classList.contains("hidden") && tab("settings").classList.contains("hidden"));
  assert.equal(t.storage.has("cs-tv:channels-tab"), false);
});

test("the tab's icon is an outline like its six neighbours (a screen with up/down marks), not a filled Play", () => {
  const fs = require("node:fs"), path = require("node:path"), www = path.join(__dirname, "..", "www");
  const app = fs.readFileSync(path.join(www, "js", "app.js"), "utf8"), html = fs.readFileSync(path.join(www, "index.html"), "utf8");
  const name = /\{ id: "channels", label: "Channels", icon: "([\w-]+)" \}/.exec(app)[1];
  assert.ok(!["play", "tv"].includes(name), name);
  const sym = new RegExp('<symbol id="i-' + name + '"[^>]*>(.*?)</symbol>').exec(html);
  assert.ok(sym, "its symbol is in index.html");
  assert.doesNotMatch(sym[1], /fill=/, "strokes only, like the other tabs");
});

test("its look comes from a file, because the TV page's CSP (style-src 'self') drops a <style> a script makes", () => {
  const fs = require("node:fs"), path = require("node:path"), www = path.join(__dirname, "..", "www");
  for (const name of fs.readdirSync(path.join(www, "js")).filter((n) => n.endsWith(".js"))) {
    const src = fs.readFileSync(path.join(www, "js", name), "utf8");
    assert.doesNotMatch(src, /createElement\(\s*["']style["']|\bh\(\s*["']style["']|<style/i, name);
  }
  const html = fs.readFileSync(path.join(www, "index.html"), "utf8");
  assert.match(html, /<link rel="stylesheet" href="css\/tv\.css">\s*<link rel="stylesheet" href="css\/channels\.css">/);
  const css = fs.readFileSync(path.join(www, "css", "channels.css"), "utf8");
  for (const rule of [".channels video", ".ch-tag", ".ch-tag.on", ".ch-note", ".ch-flip"]) assert.ok(css.includes(rule + " {"), rule);
  assert.match(css, /\.ch-tag \{[^}]*opacity: 0/);
});

test("a channel puts something on from its beginning, names it briefly, and never sends a place", async () => {
  const t = await tv({ library: LIBRARY(), limit: 8 * 3600 });
  await channels(t);
  const [ask] = hlsAsks(t);
  assert.match(ask.query, /^start=0\.00&audio=0&native_vod=true&channel=1$/);
  assert.equal(t.asked(/playback-info\?channel=1$/).length, 1, "the server marks it as a channel play");
  const tag = page(t).querySelector(".ch-tag");
  assert.ok(tag.classList.contains("on"));
  assert.match(tag.textContent, /^Mixed/);
  const marks = tag.querySelector(".ch-flip");
  assert.ok(marks && marks.getAttribute("aria-hidden") === "true", "small up/down marks sit in the tag, wordless");
  assert.equal(marks.querySelectorAll("i").length, 2);
  assert.equal(marks.textContent, "", "no words, no glyphs");
  await t.advance(4000);
  assert.ok(!tag.classList.contains("on"), "then nothing on screen");
  // Lost mark 3: past the mark's six hours, still nothing is sent.
  await t.advance(6.5 * 3600 * 1000);
  noPlace(t);
  assert.equal(hlsAsks(t).length, 1, "one stream all along: no restarts on a picture that runs");
});

test("on a slow start the name tag waits for the picture, then stays 3 s", async () => {
  const t = await tv({ library: LIBRARY() });
  t.H.show("channels", {});
  await t.advance(10);
  await t.answer();
  await t.advance(10);
  await t.client().fire(t.Hls.Events.MANIFEST_PARSED, {});
  const tag = page(t).querySelector(".ch-tag");
  await t.advance(2600);
  assert.ok(tag.classList.contains("on"), "still there while the picture is on its way");
  await runs(t);
  await t.advance(2500);
  assert.ok(tag.classList.contains("on"), "readable for a while once the picture shows");
  await t.advance(1000);
  assert.ok(!tag.classList.contains("on"), "then nothing on screen");
});

test("lost mark 1: a server restart mid-channel picks up at the same second, still sending no place", async () => {
  const t = await tv({ library: LIBRARY() });
  await channels(t);
  await t.advance(600 * 1000);
  t.client().raise({ fatal: true, type: "networkError", details: "fragLoadError" });
  await t.advance(2000);
  const again = hlsAsks(t)[1];
  assert.ok(again, "asked again");
  assert.equal(midOf(again), midOf(hlsAsks(t)[0]), "the same thing");
  assert.match(again.query, /start=60[01]\.\d\d&.*channel=1/, "at the same second, marked again");
  noPlace(t);
});

test("lost mark 2: a file the TV can play directly still goes the channel's way and sends no place", async () => {
  const t = await tv({ library: LIBRARY(), info: { mode: "direct" } });
  await channels(t);
  await t.advance(120 * 1000);
  assert.match(hlsAsks(t)[0].query, /channel=1/);
  noPlace(t);
});

test("the end starts the next thing on that channel from its beginning, never one played this evening", async () => {
  const t = await tv({ library: LIBRARY() });
  await channels(t);
  const seen = [midOf(hlsAsks(t)[0])];
  for (let i = 0; i < 5; i++) {
    await t.key("info"); // someone is there: no "Still watching?"
    video(t).emit("ended");
    await t.advance(10);
    await t.answer();
    await t.advance(10);
    await t.client().fire(t.Hls.Events.MANIFEST_PARSED, {});
    await runs(t);
    const ask = hlsAsks(t)[seen.length];
    assert.match(ask.query, /^start=0\.00/);
    seen.push(midOf(ask));
  }
  assert.equal(new Set(seen).size, seen.length, `no repeats: ${seen}`);
  assert.equal(t.requests.filter((r) => r.method === "DELETE").length, 5, "each ended stream let go");
  noPlace(t);
});

test("flipping away and back carries on where that channel was left; Back leaves and lets the stream go", async () => {
  const t = await tv({ library: LIBRARY() });
  await channels(t);
  const first = midOf(hlsAsks(t)[0]);
  await t.advance(300 * 1000);
  await t.key("up");
  await t.advance(10);
  assert.match(page(t).querySelector(".ch-tag").textContent, /^Comedy/);
  await t.answer();
  await t.advance(10);
  await t.client().fire(t.Hls.Events.MANIFEST_PARSED, {});
  await runs(t);
  await t.advance(60 * 1000);
  await t.key("down");
  await t.advance(10);
  const back = hlsAsks(t)[2];
  assert.equal(midOf(back), first, "the same title");
  assert.match(back.query, /^start=30[01]\.\d\d/, "the same second");
  await t.answer();
  await t.key("back");
  await t.advance(10);
  assert.equal(t.screen(), "home");
  assert.equal(t.requests.filter((r) => r.method === "DELETE").length, 3);
  assert.equal(t.client().destroyed, true);
  const kept = JSON.parse(t.storage.get("cs-tv:channels:viewer"));
  assert.equal(kept.last, "mixed", "kept on this TV only");
  noPlace(t);
});

test("a title sent from a phone beats a channel: it stops, and the title plays as usual, its place saved", async () => {
  const t = await tv({ library: LIBRARY() });
  await channels(t);
  const tvScreens = t.ctx.ClearstreamTv.screens;
  assert.equal(tvScreens.idle(), true, "a channel counts as a free TV");
  assert.equal(tvScreens.player(), null);
  const sent = t.H.lib.byMedia[201].files[0].media;
  assert.notEqual(tvScreens.open({ media: sent, startAt: 40 }), false);
  await t.advance(10);
  assert.equal(t.screen(), "player");
  assert.equal(t.H.stack.map((e) => e.name).join(","), "home,player", "the channel left to Home first");
  assert.equal(t.requests.filter((r) => r.method === "DELETE").length, 1, "the channel's stream let go");
  assert.equal(t.asked(/\/media\/201\/playback-info\?play=1/).length, 1, "a normal Play: the server's mark is cleared");
  await t.answer();
  await t.manifest();
  await t.plays(40);
  await t.advance(60 * 1000);
  assert.ok(t.saves().some((r) => r.path === "/api/playback/201"), "the sent title saves its place normally");
  assert.ok(!hlsAsks(t).slice(1).some((r) => /channel=1/.test(r.query)));
});

test("dead files skip on quietly; an empty library has one calm line", async () => {
  const t = await tv({ library: LIBRARY(), answers: { "/api/media/120/playback-info": reply(404, { detail: "gone" }),
    "/api/media/100/playback-info": reply(404, { detail: "gone" }), "/api/media/111/playback-info": reply(404, { detail: "gone" }) } });
  t.H.show("channels", {});
  await t.advance(10);
  await t.answer();
  assert.equal(hlsAsks(t).length, 1, "something plays");
  assert.ok(![100, 111, 120].includes(midOf(hlsAsks(t)[0])));
  assert.equal(page(t).querySelector(".ch-note").textContent, "");

  const empty = await tv({ library: [] });
  empty.H.show("channels", {});
  await empty.advance(10);
  assert.equal(empty.H.screens.channels.el.querySelector(".ch-note").textContent, "Channels fill up as your library grows.");
  assert.equal(hlsAsks(empty).length, 0);
});

test("a load that never shows a picture tries once more at most, then skips on quietly", async () => {
  const t = await tv({ library: LIBRARY() });
  t.H.show("channels", {});
  await t.advance(10);
  await t.answer();
  for (let i = 0; i < 3; i++) await t.advance(50 * 1000);
  const mids = hlsAsks(t).map(midOf);
  assert.ok(mids.length >= 4, `asked ${mids}`);
  assert.deepEqual(mids.slice(0, 3), [mids[0], mids[0], mids[0]], "the same thing, again, twice");
  assert.notEqual(mids[3], mids[0], "then the next one");
  assert.equal(page(t).querySelector(".ch-note").textContent, "", "quietly");
  noPlace(t);
});

test("the lineup hides thin channels, and picks lean to newer titles and later episodes", async () => {
  const t = await tv({ library: [] });
  const C = t.ctx.ClearstreamChannels;
  assert.deepEqual([...C.lineup(LIBRARY()).map((c) => c.id)], ["mixed", "comedy"]);
  assert.deepEqual([...C.lineup([film(1, "A")]).map((c) => c.id)], [], "one film is too little for any channel");
  let seed = 7;
  const rand = () => { seed = (seed * 1103515245 + 12345) % 2147483648; return seed / 2147483648; };
  const comedy = C.lineup(LIBRARY())[1];
  const count = {};
  for (let i = 0; i < 3000; i++) { const p = C.pick(comedy, {}, rand); count[p.mid] = (count[p.mid] || 0) + 1; }
  assert.ok(count[120] > (count[110] + count[111] + count[112] + count[113]) / 2, "the newest title most");
  assert.ok(count[113] > 2 * count[110], "a show's later episodes over its first");
  assert.equal(C.pick(comedy, { 100: 1, 101: 1, 102: 1, 103: 1, 110: 1, 111: 1, 112: 1, 113: 1, 120: 1 }, rand), null);
  assert.equal(C.evening(Date.UTC(2026, 0, 2, 3) + new Date().getTimezoneOffset() * 60000), "2026-1-1", "3 a.m. is last evening");
});

test("picks lean to files that play as they are, and a neighbour swaps a pick the server would convert", async () => {
  const t0 = await tv({ library: [] });
  const C = t0.ctx.ClearstreamChannels;
  let seed = 11;
  const rand = () => { seed = (seed * 1103515245 + 12345) % 2147483648; return seed / 2147483648; };
  const lib = [film(300, "P"), film(301, "Q"), film(302, "R")].map((it) => genres(it, ["Comedy"], 100));
  lib[1].files[0].media.browser_playable = true;
  const count = {};
  for (let i = 0; i < 3000; i++) { const p = C.pick(C.lineup(lib)[0], {}, rand); count[p.mid] = (count[p.mid] || 0) + 1; }
  assert.ok(count[301] > 2 * count[300] && count[301] > 2 * count[302], JSON.stringify(count));

  // Picks go oldest-first with Math.random() = 0: Mixed plays Film D (200); Comedy's next pick is Show A's first
  // episode (100), which converts, so its second episode (101) is asked about and, as it plays as it is, taken.
  const plainInfo = { mode: "direct", duration: 1200, audio: [{ language: "eng", default: true }], convertible: true, downloading: null };
  for (const [answers, want] of [[{ "/api/media/101/playback-info": plainInfo }, 101], [{}, 100]]) {
    const t = await tv({ library: LIBRARY(), answers });
    require("node:vm").runInContext("Math.random = () => 0", t.ctx);
    await channels(t);
    assert.equal(midOf(hlsAsks(t)[0]), 200);
    await t.advance(10);
    const infos = t.requests.filter((r) => /playback-info$/.test(r.path) && !/channel=1/.test(r.query)).map(midOf);
    assert.deepEqual(infos, [100, 101], "two light asks at most, no stream");
    assert.equal(hlsAsks(t).length, 1);
    await t.key("up");
    await t.advance(10);
    assert.equal(midOf(hlsAsks(t)[1]), want, want === 101 ? "the one that plays as it is" : "both convert: the first pick stays");
    noPlace(t);
  }
});

async function setHidden(t, hidden) {
  t.document.hidden = hidden;
  for (const fn of t.document.listeners.get("visibilitychange") || []) fn({});
  await t.flush();
}
const deletes = (t) => t.requests.filter((r) => r.method === "DELETE");

test("round 1 (B1): a TV turned off or an app sent to the back stops the channel and lets its stream go", async () => {
  const t = await tv({ library: LIBRARY(), limit: 10 * 3600 });
  await channels(t);
  const first = hlsAsks(t)[0], session = deletes(t).length;
  await t.advance(400 * 1000);
  await setHidden(t, true);
  assert.equal(deletes(t).length, session + 1, "the stream session let go");
  assert.match(deletes(t).slice(-1)[0].path, /^\/api\/media\/hls\/\S+$/);
  assert.equal(video(t).getAttribute("src"), null, "no picture loading in the dark");
  await t.advance(10 * 60 * 1000); // ten minutes in the back: nothing new starts
  assert.equal(hlsAsks(t).length, 1, "no title after title out of sight");
  await setHidden(t, false);
  await t.advance(10);
  const back = hlsAsks(t)[1];
  assert.ok(back, "back in front: tuned again");
  assert.equal(midOf(back), midOf(first), "the same title");
  assert.match(back.query, /^start=40[01]\.\d\d&.*channel=1$/, "at the second it was left");
  assert.equal(t.asked(new RegExp("/media/" + midOf(first) + "/playback-info\\?channel=1$")).length, 2);
  noPlace(t);

  // A TV off all night: no stream meanwhile, and on again it asks Who's watching? (the TV's 30-minute rule), with
  // no channel carrying on under the question or after it.
  await t.client().fire(t.Hls.Events.MANIFEST_PARSED, {});
  await runs(t);
  const held = deletes(t).length;
  await setHidden(t, true);
  assert.equal(deletes(t).length, held + 1);
  await t.advance(8 * 3600 * 1000);
  assert.equal(hlsAsks(t).length, 2, "no title after title with the TV off");
  await setHidden(t, false);
  await t.advance(3000);
  assert.equal(t.screen(), "whos");
  assert.equal(hlsAsks(t).length, 2);
  assert.equal(video(t).getAttribute("src"), null);
  noPlace(t);
});

test("round 1 (B1): back in front waits for Who's watching? and doesn't come back once Channels was left", async () => {
  const t = await tv({ library: LIBRARY() });
  await channels(t);
  await setHidden(t, true);
  t.H.who.asking = true; // Who's watching? is up
  await setHidden(t, false);
  await t.advance(3000);
  assert.equal(hlsAsks(t).length, 1, "nothing starts under the question");
  t.H.who.asking = null;
  await t.advance(1100);
  assert.equal(hlsAsks(t).length, 2, "then the channel again");

  const u = await tv({ library: LIBRARY() });
  await channels(u);
  await setHidden(u, true);
  await u.key("back");
  await setHidden(u, false);
  await u.advance(3000);
  assert.equal(u.screen(), "home");
  assert.equal(hlsAsks(u).length, 1, "Home stays Home");
});

test("round 1 (B1): after two titles with no key pressed it asks \"Still watching?\"; OK carries on", async () => {
  const t = await tv({ library: LIBRARY(), limit: 5 * 3600 });
  await channels(t);
  for (let i = 0; i < 2; i++) {
    video(t).emit("ended");
    await t.advance(10);
    await t.answer();
    await t.advance(10);
    await t.client().fire(t.Hls.Events.MANIFEST_PARSED, {});
    await runs(t);
  }
  assert.equal(hlsAsks(t).length, 3);
  video(t).emit("ended");
  await t.advance(10);
  assert.equal(hlsAsks(t).length, 3, "the third roll waits for someone");
  assert.equal(deletes(t).length, 3, "and holds no stream meanwhile");
  assert.match(page(t).querySelector(".ch-note").textContent, /^Still watching\?/);
  await t.advance(25 * 60 * 1000);
  assert.equal(hlsAsks(t).length, 3, "however long it waits");
  await t.key("ok");
  await t.advance(10);
  assert.equal(hlsAsks(t).length, 4, "OK: the next one");
  assert.match(hlsAsks(t)[3].query, /^start=0\.00/);
  assert.equal(page(t).querySelector(".ch-note").textContent, "");
  noPlace(t);
});

test("round 1 (N1): Sign out takes the channels' evening off this TV; a 401 mid-channel writes it under no name", async () => {
  const t = await tv({ library: LIBRARY() });
  await channels(t);
  assert.ok(t.storage.get("cs-tv:channels:viewer"));
  t.H.show("settings");
  await t.flush();
  t.H.nav.current = t.H.screens.settings.el.querySelector(".me");
  await t.key("ok"); // #338: the picture's panel carries Sign out
  t.H.nav.current = t.document.body.querySelector(".me-menu").querySelectorAll(".menu-item").find((el) => /Sign out/.test(el.textContent));
  await t.key("ok");
  await t.advance(5000);
  assert.equal(t.storage.get("cs-tv:channels:viewer"), undefined);
  assert.equal(t.storage.get("cs-tv:channels:"), undefined);

  const u = await tv({ library: LIBRARY() });
  await channels(u);
  u.storage.delete("cs-tv:channels:viewer");
  await setHidden(u, true); // an old session's write path: stop() → keep()
  await setHidden(u, false);
  await u.advance(10);
  assert.ok(u.storage.get("cs-tv:channels:viewer"), "the same person: kept as usual");
  const v = await tv({ library: LIBRARY(), answers: { "/api/media/200/playback-info": reply(401, {}) } });
  require("node:vm").runInContext("Math.random = () => 0", v.ctx);
  v.H.show("channels", {});
  await v.advance(10);
  await v.answer();
  await v.advance(5000);
  assert.equal(v.storage.get("cs-tv:channels:"), undefined, "nothing kept under an empty name");
  assert.deepEqual([...v.storage.keys()].filter((k) => /^cs-tv:channels:/.test(k) && k !== "cs-tv:channels:viewer"), []);
});

test("round 1 (N2): any other screen stops the channel at once, sound and stream", async () => {
  for (const go of [(t) => t.H.show("settings"), (t) => t.H.show("home", {}, { reset: true }), (t) => t.H.show("signin", {}, { reset: true })]) {
    const t = await tv({ library: LIBRARY() });
    await channels(t);
    go(t);
    await t.flush();
    assert.equal(deletes(t).length, 1, "let go before the next tick");
    assert.equal(video(t).getAttribute("src"), null);
    assert.equal(t.client().destroyed, true);
  }
});

test("round 1 (N6): a title sent from a phone while a channel is still loading or flipping beats it too", async () => {
  for (const at of ["loading", "flipping"]) {
    const t = await tv({ library: LIBRARY() });
    t.H.show("channels", {});
    await t.advance(10);
    if (at === "flipping") {
      await t.answer();
      await t.advance(10);
      await t.client().fire(t.Hls.Events.MANIFEST_PARSED, {});
      await runs(t);
      await t.key("up");
      await t.advance(10);
    }
    const sent = t.H.lib.byMedia[201].files[0].media;
    assert.notEqual(t.ctx.ClearstreamTv.screens.open({ media: sent, startAt: 0 }), false, at);
    await t.advance(10);
    assert.equal(t.screen(), "player", at);
    await t.answer();
    await t.advance(10);
    const last = hlsAsks(t).slice(-1)[0];
    assert.equal(midOf(last), 201, at + ": the last stream is the sent one's");
    assert.doesNotMatch(last.query, /channel=1/, at);
    assert.equal(t.screen(), "player", at + ": no channel load comes back over it");
  }
});

// Round 2 (#1147 review notes): a return from the back is not a key, and four guards with their own test.
async function rolls(t, n) {
  for (let i = 0; i < n; i++) {
    video(t).emit("ended");
    await t.advance(10);
    await t.answer();
    await t.advance(10);
    await t.client().fire(t.Hls.Events.MANIFEST_PARSED, {});
    await runs(t);
  }
}
const whoAt = (t) => JSON.parse(t.storage.get("cs-tv:who")).at;

test("round 2 (note 3): back in front at \"Still watching?\", the question stays up and nothing plays until a key", async () => {
  const t = await tv({ library: LIBRARY(), limit: 5 * 3600 });
  await channels(t);
  await rolls(t, 2);
  video(t).emit("ended");
  await t.advance(10);
  assert.match(page(t).querySelector(".ch-note").textContent, /^Still watching\?/);
  const asks = hlsAsks(t).length, infos = t.asked(/playback-info\?channel=1$/).length;
  await setHidden(t, true); // the TV dims or the app goes to the back
  await t.advance(60 * 1000);
  await setHidden(t, false); // and wakes, with nobody at it
  await t.advance(60 * 1000);
  assert.equal(hlsAsks(t).length, asks, "no stream starts by itself");
  assert.equal(t.asked(/playback-info\?channel=1$/).length, infos, "not even its first ask");
  assert.equal(video(t).getAttribute("src"), null, "no picture, no sound");
  assert.match(page(t).querySelector(".ch-note").textContent, /^Still watching\?/, "the question is still up");
  await t.key("ok");
  await t.advance(10);
  assert.equal(hlsAsks(t).length, asks + 1, "a key: the next one plays");
  assert.match(hlsAsks(t).slice(-1)[0].query, /^start=0\.00/);
  assert.equal(page(t).querySelector(".ch-note").textContent, "");
  noPlace(t);
});

test("round 2 (note 3): a return keeps the count of titles without a key, so it doesn't give two more", async () => {
  const t = await tv({ library: LIBRARY(), limit: 5 * 3600 });
  await channels(t);
  await rolls(t, 1); // one title rolled on by itself
  await setHidden(t, true);
  await setHidden(t, false);
  await t.advance(10);
  await t.client().fire(t.Hls.Events.MANIFEST_PARSED, {});
  await runs(t, 30); // the same title, from where it was left
  await rolls(t, 1); // the second one
  const asks = hlsAsks(t).length;
  video(t).emit("ended");
  await t.advance(10);
  assert.equal(hlsAsks(t).length, asks, "the third waits, return or not");
  assert.match(page(t).querySelector(".ch-note").textContent, /^Still watching\?/);
});

test("round 2 (note 2): a stream that answers after a flip is let go at once, not left holding a slot", async () => {
  const t = await tv({ library: LIBRARY() });
  const held = async (n) => { for (let i = 0; i < 50 && t.pending().length < n; i++) await t.advance(10, { answer: false }); };
  t.H.show("channels", {});
  await held(1);
  assert.equal(t.pending().length, 1, "the first channel's stream is asked for");
  await t.key("up"); // flipped before it answered
  await held(2);
  assert.equal(t.pending().length, 2);
  assert.equal(deletes(t).length, 0);
  await t.answer(); // both answer now: the first one late
  assert.deepEqual(deletes(t).map((r) => r.path), ["/api/media/hls/s0"], "the late one let go, the new one kept");
});

test("round 2 (note 2): \"Still watching?\" doesn't count as the TV in use, so Who's watching? can still come", async () => {
  const t = await tv({ library: LIBRARY(), limit: 5 * 3600 });
  await channels(t);
  await rolls(t, 2);
  video(t).emit("ended");
  await t.advance(10);
  assert.match(page(t).querySelector(".ch-note").textContent, /^Still watching\?/);
  const at = whoAt(t);
  await t.advance(10 * 60 * 1000);
  assert.equal(whoAt(t), at, "ten minutes at the question: the TV's last use stays where it was");
});

test("round 2 (note 2): a channel writes nothing once the sign-in has changed, not even when it stops", async () => {
  const t = await tv({ library: LIBRARY() });
  await channels(t);
  t.storage.delete("cs-tv:channels:viewer"); // as Sign out does
  t.H.setUser("other"); // a new sign-in, under the channel still on screen
  await t.advance(3000); // the next tick sees it and stops: here() and keep()
  assert.equal(video(t).getAttribute("src"), null, "stopped");
  assert.equal(t.storage.get("cs-tv:channels:viewer"), undefined, "the last person's evening is not written back");
  assert.equal(t.storage.get("cs-tv:channels:other"), undefined, "nor put under the new name");
});

// Batch 8 (docs/CHANNELS.md "The next title, ready"): AHEAD_S before the end the server starts the one next title
// (channel=1&ahead=1) and makes its first fragment with a one-byte ask; at the end it plays with no new asks.
const VOD = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8?playback_token=k`, start: 0, timeline: "vod" });
const FRAGS = () => ({ status: 200, body: '#EXTM3U\n#EXT-X-MAP:URI="init00000.mp4?playback_token=k"\n#EXTINF:6,\nseg00000.m4s?playback_token=k\n' });
const lasts = (t, s) => Object.defineProperty(video(t), "duration", { configurable: true, get: () => s });
const aheads = (t) => hlsAsks(t).filter((r) => /&ahead=1$/.test(r.query));
const NEW = { opening: 0 }; // a channel's playback-info since batch 8 always says where the title opens
async function nearEnd(t, at = 85) {
  lasts(t, 100);
  await runs(t, at);
  await t.advance(2100);
  await t.answer();
  await t.advance(10);
}

test("batch 8: 20 s before the end the next title is started on the server and its first fragment made", async () => {
  const t = await tv({ library: LIBRARY(), session: VOD, playlist: FRAGS, info: NEW });
  await channels(t);
  lasts(t, 100);
  await runs(t, 50);
  await t.advance(4100);
  assert.equal(aheads(t).length, 0, "50 s left: nothing yet");
  await nearEnd(t);
  const [pre] = aheads(t);
  assert.ok(pre, "started ahead");
  assert.match(pre.query, /^start=0\.00&audio=0&native_vod=true&channel=1&ahead=1$/);
  assert.notEqual(midOf(pre), midOf(hlsAsks(t)[0]), "the next title, not this one");
  const probe = t.requests.find((r) => r.headers && r.headers.Range === "bytes=0-0");
  assert.ok(probe, "a one-byte ask makes its first fragment");
  assert.equal(probe.path, "/api/media/hls/s1/seg00000.m4s");
  assert.equal(probe.query, "playback_token=k", "the playlist's own token");
  await t.advance(6000);
  assert.equal(aheads(t).length, 1, "only one, once");
  noPlace(t);
});

test("batch 8: an older server (no opening in its answer) is never asked for a title ahead, the next one still plays", async () => {
  // A server from before batch 8 doesn't know ahead=1: it takes the ask for a second stream of this screen and, at its
  // account's two streams, stops the one playing about 20 s before its end.
  const t = await tv({ library: LIBRARY(), session: VOD, playlist: FRAGS });
  await channels(t);
  await nearEnd(t);
  assert.equal(aheads(t).length, 0, "nothing started ahead");
  assert.equal(t.requests.filter((r) => r.headers && r.headers.Range === "bytes=0-0").length, 0, "nor warmed");
  assert.equal(deletes(t).length, 0, "the playing stream kept");
  video(t).emit("ended");
  await t.advance(10);
  assert.equal(hlsAsks(t).length, 2, "at the end the next title starts as before");
  assert.doesNotMatch(hlsAsks(t)[1].query, /ahead/);
});

test("batch 8: at the end the title made ahead plays, with no new ask and its stream kept", async () => {
  const t = await tv({ library: LIBRARY(), session: VOD, playlist: FRAGS, info: NEW });
  await channels(t);
  await nearEnd(t);
  const asked = hlsAsks(t).length, info = t.asked(/playback-info\?channel=1$/).length;
  video(t).emit("ended");
  await t.advance(10);
  assert.equal(hlsAsks(t).length, asked, "no new stream asked");
  assert.equal(t.asked(/playback-info\?channel=1$/).length, info, "nor its info again");
  assert.deepEqual(deletes(t).map((r) => r.path), ["/api/media/hls/s0"], "the ended one let go, the next one kept");
  assert.equal(t.client().source, "/api/media/hls/s1/index.m3u8?playback_token=k", "the picture loads the ready stream");
});

test("batch 8: a flip, a leave or a minute paused near the end lets the next title go", async () => {
  const flip = await tv({ library: LIBRARY(), session: VOD, playlist: FRAGS, info: NEW });
  await channels(flip);
  await nearEnd(flip);
  await flip.key("up");
  await flip.advance(10);
  assert.ok(deletes(flip).some((r) => r.path === "/api/media/hls/s1"), "flipped: let go");

  const leave = await tv({ library: LIBRARY(), session: VOD, playlist: FRAGS, info: NEW });
  await channels(leave);
  await nearEnd(leave);
  leave.H.show("home", {});
  await leave.advance(10);
  assert.ok(deletes(leave).some((r) => r.path === "/api/media/hls/s1"), "left: let go");

  const paused = await tv({ library: LIBRARY(), session: VOD, playlist: FRAGS, info: NEW });
  await channels(paused);
  await nearEnd(paused);
  video(paused).paused = true;
  await paused.advance(30000);
  assert.ok(!deletes(paused).some((r) => r.path === "/api/media/hls/s1"), "30 s paused: still ready");
  await paused.advance(32000);
  assert.ok(deletes(paused).some((r) => r.path === "/api/media/hls/s1"), "a minute unused: let go");
});

test("batch 8: none before \"Still watching?\", and none off a whole-file stream", async () => {
  const t = await tv({ library: LIBRARY(), session: VOD, playlist: FRAGS, info: NEW });
  await channels(t);
  await rolls(t, 2); // the next end asks
  await nearEnd(t);
  assert.equal(aheads(t).length, 0, "the question comes next: nothing started for it");

  // the next title answered as an event (growing) stream, not a whole-film one: no use ahead
  const EVENT = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: "event" });
  const ev = await tv({ library: LIBRARY(), session: (r, i) => (i ? EVENT(r, i) : VOD(r, i)), playlist: FRAGS, info: NEW });
  await channels(ev);
  await nearEnd(ev);
  assert.equal(aheads(ev).length, 1);
  assert.ok(deletes(ev).some((r) => r.path === "/api/media/hls/s1"), "not a ready vod stream: let go at once");
  video(ev).emit("ended");
  await ev.advance(10);
  assert.equal(hlsAsks(ev).length, 3, "it starts as any flip does");

  // round-1 review: the title playing is itself an event stream from 0: its playlist grows, so "20 s left" can be the
  // middle of the film. Nothing is started ahead for it.
  const grow = await tv({ library: LIBRARY(), info: NEW });
  await channels(grow);
  await nearEnd(grow);
  assert.equal(aheads(grow).length, 0, "a growing playlist: never ahead");
});

test("batch 8: \"Still watching?\" is big words over the picture of what just played, dimmed; OK clears it", async () => {
  const lib = LIBRARY();
  lib[2].title.backdrop = "https://art.example/backdrop/c.jpg"; // Film C (120) has a catalog backdrop
  const t = await tv({ library: lib });
  await channels(t);
  await rolls(t, 2);
  const last = midOf(hlsAsks(t)[2]);
  video(t).emit("ended");
  await t.advance(10);
  const note = page(t).querySelector(".ch-note"), pic = page(t).querySelector(".ch-back");
  assert.ok(note.classList.contains("ask"));
  assert.equal(note.querySelector("b").textContent, "Still watching?");
  assert.equal(note.querySelector("span").textContent, "Press OK to carry on.");
  assert.ok(pic.classList.contains("on"));
  const want = last === 120 ? "/api/entertainment/art?u=" + encodeURIComponent("https://art.example/backdrop/c.jpg") + "&w=1920"
    : "/api/media/" + last + "/thumbnail?v=";
  assert.ok(String(pic.src).startsWith(want), pic.src + " for " + last);
  await t.key("ok");
  await t.advance(10);
  assert.ok(!note.classList.contains("ask") && !pic.classList.contains("on"), "the question and its picture go");
  const fs = require("node:fs"), path = require("node:path");
  const css = fs.readFileSync(path.join(__dirname, "..", "www", "css", "channels.css"), "utf8");
  assert.match(css, /\.ch-note\.ask b \{[^}]*font-size: (\d{2,})px/);
  assert.ok(+/\.ch-note\.ask b \{[^}]*font-size: (\d+)px/.exec(css)[1] >= 72, "readable from a couch");
  assert.match(css, /\.ch-back\.on \{ opacity: \.[1-4]\d?; \}/, "dimmed well below the words");
});

test("batch 8: a title that opens on black begins at its first real picture, the one made ahead too", async () => {
  const two = () => ({ status: 200, body: '#EXTM3U\n#EXT-X-MAP:URI="init00000.mp4?playback_token=k"\n#EXTINF:6,\nseg00000.m4s?playback_token=k\n#EXTINF:6,\nseg00001.m4s?playback_token=k\n' });
  const t = await tv({ library: LIBRARY(), session: VOD, playlist: two, info: { opening: 7.25 } });
  await channels(t);
  assert.match(hlsAsks(t)[0].query, /^start=7\.25&audio=0&native_vod=true&channel=1$/, "the stream starts there");
  assert.equal(t.clients[0].config.startPosition, 7.25, "and so does the picture");
  await nearEnd(t);
  const [pre] = aheads(t);
  assert.match(pre.query, /^start=7\.25&.*&ahead=1$/);
  const probe = t.requests.find((r) => r.headers && r.headers.Range === "bytes=0-0");
  assert.equal(probe.path, "/api/media/hls/s1/seg00001.m4s", "its warm-up makes the fragment it opens on");
  video(t).emit("ended");
  await t.advance(10);
  assert.equal(t.client().config.startPosition, 7.25, "the ready title plays from its first picture");

  const kept = await tv({ library: LIBRARY(), session: VOD, playlist: two, info: { opening: 7.25 } });
  await channels(kept);
  await runs(kept, 40);
  await kept.key("up");
  await kept.advance(10);
  await kept.answer();
  await kept.advance(10);
  await kept.key("down");
  await kept.advance(10);
  await kept.answer();
  await kept.advance(10);
  assert.match(hlsAsks(kept).slice(-1)[0].query, /^start=40\.\d\d/, "a channel left mid-way goes back there, not to the opening");
});
