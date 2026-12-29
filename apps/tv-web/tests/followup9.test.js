// Day 9 follow-up, apps team (clearstream-nas/docs/PLAY-NOW.md "Day 9 follow-up: apps"): the day-9 user team's TV
// findings.
// - U9-5: search said "Not downloaded yet" over cards badged "In library", and a 50 % download was "In library".
// - U9-4: a soundtrack chosen in one episode was gone in the next (the TV kept the track's place, not its language).
// - U9-8: two heading forms, "Whole film" for an episode, a stale clock at Next and on the screen-limit card, and four
//   OSD controls with no words.
// - U9-9: the title page offered "Play" from 0:00 while a saved point existed.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, film, series, reply } = require("./tv_harness.js");
const CS = require("../www/js/core.js");

// ----- U9-5: search's heads and badges

const MATRIX = { id: "tt0133093", title: "The Matrix", kind: "movie", year: "1999" };
const RESURRECTIONS = { id: "tt10838180", title: "The Matrix Resurrections", kind: "movie", year: "2021" };
const SHOW = { id: "tt8100001", title: "Mr Halfway", kind: "series", year: "2018" };
// The library lists a title whose every file is still downloading with no files (routers/library.py).
const downloading = { kind: "movie", name: "The Matrix", year: "1999", title: MATRIX, files: [] };
const show = Object.assign(series(11, 2, "Mr Halfway"), { title: SHOW });
const catalog = (req) => {
  const movie = /kind=movie/.test(req.query), q = decodeURIComponent(/q=([^&]*)/.exec(req.query)[1]);
  return { items: /matrix/.test(q) ? (movie ? [MATRIX, RESURRECTIONS] : []) : /halfway/.test(q) ? (movie ? [] : [SHOW]) : [] };
};

// The results as [head, [[card, badge or null], …]], in screen order.
function results(t) {
  const out = [];
  for (const el of t.H.screens.search.results.querySelector(".cards-grid").children) {
    if (el.classList.contains("section-label")) out.push([el.textContent, []]);
    else out[out.length - 1][1].push([el.getAttribute("aria-label"), el.querySelector(".badge") ? el.querySelector(".badge").textContent : null]);
  }
  return out;
}
async function search(t, q) {
  t.H.show("search");
  t.H.screens.search.set(q);
  await t.advance(400);
}

test("U9-5: a title still downloading is under Downloading with its own badge, never 'In library'", async () => {
  const t = await tv({ library: [downloading, show], answers: { "/api/entertainment/catalog": catalog } });
  await search(t, "matrix");
  assert.deepEqual(results(t), [
    ["Still downloading", [["The Matrix (1999)", "Downloading"]]], // day 26: your own plays now (p0tv26.test.js)
    ["Not downloaded yet: Get & play on its page", [["The Matrix Resurrections (2021)", null]]], // day 27
  ]);
});

test("U9-5: a catalog hit the library holds goes under 'In your library', not 'Not downloaded yet'", async () => {
  const t = await tv({ library: [downloading, show], answers: { "/api/entertainment/catalog": catalog } });
  await search(t, "mr halfway s"); // longer than the library's name: only the catalog's hit matches
  assert.deepEqual(results(t), [["In your library", [["Mr Halfway (2018)", "✓"]]]]); // day 28: a check, not "In library"
});

test("U9-5: the title page of a download says Downloading, and offers no Play", async () => {
  const t = await tv({ library: [downloading] });
  t.H.show("title", { entry: { title: MATRIX, lib: downloading, name: "The Matrix", year: "1999" } });
  await t.flush();
  const page = t.H.screens.title.el;
  assert.equal(page.querySelector(".pill").textContent, "Downloading");
  // Day 26: one this account may not play yet (no `downloading`); "Downloading … now" was untrue of a paused or stuck one.
  assert.equal(page.querySelector(".t-note").textContent, "Its download hasn’t finished yet. It plays on this TV once it has.");
  assert.deepEqual(page.querySelectorAll(".btn").map((b) => b.textContent), ["My List"]);
});

// ----- U9-9: the title page's Resume

const buttons = (t) => t.H.screens.title.el.querySelector(".t-actions").children.map((b) => b.textContent);
async function title(t, group) {
  t.H.show("title", { entry: { title: group.title, lib: group, name: group.name, year: group.year } });
  await t.flush();
}

test("U9-9: a saved point the library list doesn't have yet gives Resume and Start over, and Resume starts there", async () => {
  // The library list says nothing was watched (it is read once a minute); the server has 2:00 of 4:00.
  const t = await tv({ library: [film(1)], position: 120, info: { duration: 240 } });
  await title(t, t.H.lib.items[0]);
  // Day 11 (U11-5): the button names the saved point, as the web does; the player starts 3 s before it (context).
  assert.deepEqual(buttons(t), ["Resumefrom 2:00", "Start over", "My List"]);
  t.H.nav.current = t.H.screens.title.el.querySelector(".t-actions").children[0];
  await t.key("ok");
  assert.match(t.sessions.at(-1).query, /^start=117\.00&/, "3 s before where the title page said");
});

test("U9-9: this TV's unsent point counts, as in the player; no point is Play from the start", async () => {
  const t = await tv({ library: [film(1)], position: 0, info: { duration: 240 } });
  t.storage.set("cs-tv:resume:viewer:1", JSON.stringify({ position: 200, duration: 240, updated_at: t.now() / 1000 - 10 }));
  await title(t, t.H.lib.items[0]);
  assert.deepEqual(buttons(t), ["Resumefrom 3:20", "Start over", "My List"]); // day 11: the saved point
  t.storage.delete("cs-tv:resume:viewer:1");
  await title(t, t.H.lib.items[0]);
  assert.deepEqual(buttons(t), ["Play", "My List"]);
});

// ----- U9-4: the chosen soundtrack goes on to the next episode

const ENG = { language: "eng", title: "English" }, SPA = { language: "spa", title: "Español" };
const info = (audio) => ({ mode: "remux", duration: 1300, audio, convertible: true, downloading: null });
const vod = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: "vod" });
const audioBtn = (t) => t.H.screens.player.el.querySelector(".osd-buttons").children.find((b) => /^Audio/.test(b.textContent));

async function chooseAudio(t, label) {
  t.H.nav.current = audioBtn(t);
  await t.key("ok");
  const items = t.H.screens.player.el.querySelector(".menu").querySelectorAll(".menu-item");
  t.H.nav.current = items.find((m) => m.textContent.replace("✓", "") === label);
  await t.key("ok");
}
async function toTheEnd(t) {
  await t.answer();
  await t.manifest();
  await t.plays(1280); // Up next
  await t.advance(10500); // it plays the next one on its own
}

test("U9-4: Spanish chosen in E1 plays in E2 where it is another track, and E3 without it says so", async () => {
  const t = await tv({ library: [series(11, 3)], session: vod, answers: {
    "/api/media/11/playback-info": info([{ ...ENG, default: true }, SPA]),
    "/api/media/12/playback-info": info([SPA, { ...ENG, default: true }]), // the other order: by language, not place
    "/api/media/13/playback-info": info([{ ...ENG, default: true }]),
  } });
  await t.open(11, { startAt: 0 });
  await t.answer();
  await t.manifest();
  await t.plays(5);
  await chooseAudio(t, "Spanish");
  assert.match(t.sessions.at(-1).query, /&audio=1&/);
  await toTheEnd(t);
  assert.match(t.sessions.at(-1).path, /\/12\/hls$/);
  assert.match(t.sessions.at(-1).query, /&audio=0&/, "E2's Spanish track");
  await toTheEnd(t);
  assert.match(t.sessions.at(-1).path, /\/13\/hls$/);
  assert.match(t.sessions.at(-1).query, /&audio=0&/, "E3's only track");
  await t.answer();
  await t.manifest();
  await t.plays(0);
  assert.equal(t.note(), "This episode has no Spanish audio track. Playing English.");
  await t.advance(10500);
  assert.equal(t.note(), "", "said for 10 s");
  // As the web player: kept for the show on this TV, so E2 opened again later starts in Spanish too.
  await t.key("back");
  await t.open(12, { startAt: 0 });
  assert.match(t.sessions.at(-1).query, /&audio=0&/, "E2's Spanish track again");
  assert.equal(t.storage.get("cs-tv:audio:viewer:sandbox show"), JSON.stringify({ language: "es", title: "Español" }));
});

// Day 9 review fixes (apps): the shows an account kept a soundtrack for were never forgotten at sign-out, so whoever
// signed in next on this TV could read what it watched. Its own keys go; another account's and the TV's settings stay.
test("U9-4: Sign out forgets this account's soundtrack picks, and nothing else", async () => {
  const t = await tv({ library: [film(1)] });
  t.storage.set("cs-tv:audio:viewer:sandbox show", JSON.stringify({ language: "es", title: "Español" }));
  t.storage.set("cs-tv:audio:viewer:mr halfway", JSON.stringify({ language: "fr", title: "" }));
  t.storage.set("cs-tv:audio:viewer2:sandbox show", JSON.stringify({ language: "de", title: "" }));
  t.storage.set("cs-tv:resume:viewer:1", "{}");
  t.storage.set("cs-tv:engine", "native");
  t.H.show("settings");
  await t.flush();
  t.H.nav.current = t.H.screens.settings.el.querySelector(".me");
  await t.key("ok"); // #338: the picture's panel carries Sign out
  t.H.nav.current = t.document.body.querySelector(".me-menu").querySelectorAll(".menu-item").find((el) => /Sign out/.test(el.textContent));
  await t.key("ok");
  assert.deepEqual([...t.storage.keys()].sort(), ["cs-tv:audio:viewer2:sandbox show", "cs-tv:engine", "cs-tv:resume:viewer:1"]);
  assert.equal(t.requests.filter((r) => r.path === "/api/auth/logout").length, 1);
});

test("U9-4 core: the web player's rule (language and title, never a commentary for a language); audioMissing claims only what it knows", () => {
  const want = CS.audioWant({ language: "spa", title: "Español" });
  assert.deepEqual(want, { language: "es", title: "Español" });
  assert.equal(CS.pickAudio([{ language: "eng" }, { language: "es", title: "Commentary" }, { language: "spa" }], want), 2);
  assert.equal(CS.pickAudio([{ language: "spa", title: "Latino" }, { language: "spa", title: "Español" }], want), 1, "the same title first");
  assert.equal(CS.pickAudio([{ language: "spa", title: "A" }, { language: "spa", title: "B", default: true }], want), 1, "else the default");
  assert.equal(CS.pickAudio([{ language: "eng" }], want), -1);
  assert.equal(CS.pickAudio([{ language: "eng" }], null), -1, "nothing chosen: the caller's default");
  assert.equal(CS.pickAudio([{ language: "" , title: "Director" }, { title: "Director's cut mix" }], { language: "", title: "Director" }), 0);
  assert.equal(CS.audioMissing([{ language: "eng" }], want, 0), "This episode has no Spanish audio track. Playing English.");
  assert.equal(CS.audioMissing([{ language: "eng" }, { language: "und" }], want, 0), "", "an unnamed track may be Spanish");
  assert.equal(CS.pickAudio([{ language: "en-US" }, { language: "es-419" }], want), 1, "a region is the same language");
  assert.equal(CS.pickAudio([{ language: "spa", title: "Commentary 2" }], CS.audioWant({ language: "spa", title: "Commentary" })), -1,
    "a commentary only by its title");
});

// ----- U9-8: the player's words

test("U9-8: one heading form, Up next in it, and the next episode's heading from the server", async () => {
  const t = await tv({ library: [series(11, 3)], info: { duration: 1300, mode: "remux" }, session: vod, answers: {
    "/api/media/11/display": { title: "Sandbox Show", subtitle: "S1 · E1 · Pilot", kind: "series" },
  } });
  await t.open(11, { startAt: 0 });
  assert.equal(t.subtitle(), "S1 E1 · Pilot", "the server's heading replaces the library's \"S1 E1\" (day 14: in its form)");
  await t.answer();
  await t.manifest();
  await t.plays(1280);
  assert.match(t.upnext(), /^Up nextS1 E2Next episode/);
});

test("U9-8: Next clears the last episode's clock until the new one's length is known", async () => {
  let release = null;
  const t = await tv({ library: [series(11, 2)], session: vod, answers: {
    "/api/media/11/playback-info": info([ENG]),
    "/api/media/12/playback-info": () => new Promise((resolve) => { release = resolve; }),
  } });
  const times = () => t.H.screens.player.el.querySelector(".times").textContent;
  await t.open(11, { startAt: 0 });
  await t.answer();
  await t.manifest();
  await t.plays(165);
  assert.equal(times(), "2:45 / 21:40");
  await t.key("next");
  assert.equal(times(), "", "not E1's 2:45 / 21:40");
  release(reply(200, info([ENG])));
  await t.flush();
});

test("U9-8: the screen-limit card's clock says where the film stopped, not 0:00", async () => {
  const t = await tv({ library: [film(1)], answers: { "/api/media/screens/taken": { text: "Your other screen took this screen's place.", holds: true, ago: 1 } },
    session: (r, i) => (i === 0 ? { session: "s0", playlist: "/api/media/hls/s0/index.m3u8", start: 0, timeline: "vod" }
      : Object.assign(new Error("Your account is already playing on 2 other screens."), { status: 409 })) });
  await t.open(1, { startAt: 0 });
  await t.answer();
  await t.manifest();
  await t.plays(256);
  t.client().raise({ fatal: false, type: t.Hls.ErrorTypes.NETWORK_ERROR, details: "levelLoadError",
    networkDetails: { status: 404, getResponseHeader: (k) => (k.toLowerCase() === "x-clearstream-stopped" ? "account" : null) } });
  await t.flush();
  await t.answer(); // the start again: refused
  assert.ok(t.document.body.querySelector(".modal"), "the card shows");
  const v = t.video();
  Object.assign(v, { currentTime: 0, paused: true }); // the element after its load, as a browser's
  v.emit("timeupdate");
  await t.flush();
  assert.equal(t.H.screens.player.el.querySelector(".times").textContent, "4:16 / 1:34:17");
});

test("U9-8: the OSD's icon controls have words, and Play/Pause follows the film", async () => {
  const t = await tv({ library: [film(1)] });
  await t.open(1, { startAt: 0 });
  await t.answer();
  await t.manifest();
  await t.plays(10);
  const el = t.H.screens.player.el;
  const named = (n) => el.querySelector(".osd-buttons").children.find((b) => /^(Pause|Play|Back 10|Forward 10)/.test(b.getAttribute("aria-label") || "") && b.getAttribute("aria-label").startsWith(n));
  const [play, back10, fwd10] = [named("Pause"), named("Back"), named("Forward")];
  assert.equal(el.querySelector(".scrub").getAttribute("aria-label"), "Playback position");
  assert.deepEqual([play, back10, fwd10].map((b) => b.getAttribute("aria-label")), ["Pause", "Back 10 seconds", "Forward 10 seconds"]);
  await t.key("pause");
  assert.equal(play.getAttribute("aria-label"), "Play");
});

// Since 12-25: stored whole is good news, so it says nothing.
test("U9-8, owner 12-25: an episode or a film stored whole says nothing beside the clock", async () => {
  const SEGS = 3;
  const VOD = "#EXTM3U\n#EXT-X-PLAYLIST-TYPE:VOD\n#EXT-X-TARGETDURATION:4\n" + Array.from({ length: SEGS }, (_, i) =>
    `#EXT-X-MAP:URI="init${i}.mp4?playback_token=t"\n#EXTINF:4.000000,\nseg${i}.m4s?playback_token=t\n`).join("") + "#EXT-X-ENDLIST\n";
  for (const [library, id, words] of [[[series(11, 2)], 11, "Whole episode on this TV"], [[film(1)], 1, "Whole film on this TV"]]) {
    const t = await tv({ library, info: { duration: 12, mode: "remux" }, session: vod, playlist: () => ({ status: 200, body: VOD }) });
    Object.assign(t.H.cache, { store: new t.ctx.CS.MemoryStore(1e9), budget: 1e9 }); // stored whole, not memory only
    t.ctx.CS.xhrFetch = () => Promise.resolve({ status: 200, data: { byteLength: 100, slice() { return this; } } });
    await t.open(id, { startAt: 0 });
    await t.answer();
    await t.manifest();
    await t.plays(1);
    await t.advance(2100);
    await t.key("info"); // the OSD (it hid after 5 s of playing)
    if (!t.H.screens.player.el.classList.contains("osd-on")) await t.key("info");
    assert.ok(t.H.screens.player.el.querySelector(".osd-status") === null, "no corner");
    assert.ok(!String(t.H.screens.player.el.textContent).includes(words), `no '${words}'`);
  }
});
