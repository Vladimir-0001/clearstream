// Day 16, owner P0 (clearstream-nas/docs/EPISODES.md "Day 16: the next episode in Continue watching"): after S2 E3 was
// watched to the end, the server lists the show's next episode in GET /api/playback at 0:00 with `up_next` ("Next: S2 E4
// · Title"). The TV's Continue card says those words, with no "min left" and no bar; any other card is as before.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv } = require("./tv_harness.js");

const n2 = (x) => String(x).padStart(2, "0");
const media = (id, season, episode) => ({ id, title: "Mr Halfway S" + n2(season) + "E" + n2(episode), kind: "video", size: 1,
  mtime: 1, rel_path: "Mr Halfway (2018)/Season " + n2(season) + "/Mr Halfway S" + n2(season) + "E" + n2(episode) + ".mkv" });
const NEXT = { media: media(24, 2, 4), position: 0, duration: 1500, played_at: 500,
  display: { title: "Mr Halfway", kind: "series", subtitle: "S2 E4 · Hard Rain" },
  up_next: { season: 2, episode: 4, state: "ready", words: "Next: S2 E4 · Hard Rain", status_words: "" } };
const card = (t) => t.H.screens.home.el.querySelectorAll(".card").filter((c) => /^Continue/.test(c.getAttribute("aria-label")))[0];

test("owner P0: the next episode's card says \"Next: S2 E4 · Title\", no \"min left\", no bar", async () => {
  const t = await tv({ library: [], answers: { "/api/playback": [NEXT] } });
  const shown = card(t);
  assert.ok(shown, "the show's card (before day 16 the server listed nothing)");
  assert.equal(shown.querySelector(".sub").textContent, "Next: S2 E4 · Hard Rain", "was \"S2 E4 · Hard Rain · 25 min left\"");
  assert.equal(shown.querySelector(".progress"), null, "nothing of it was watched");
});

test("a next episode with its own point, and an ordinary card, keep \"min left\" and the bar", async () => {
  const own = { ...NEXT, position: 300 };
  const plain = { ...NEXT, media: media(23, 2, 3), position: 1200, up_next: undefined, display: { ...NEXT.display, subtitle: "S2 E3 · Wolves" } };
  const t = await tv({ library: [], answers: { "/api/playback": [own] } });
  assert.equal(card(t).querySelector(".sub").textContent, "Next: S2 E4 · Hard Rain · 20 min left");
  assert.ok(card(t).querySelector(".progress"));
  const u = await tv({ library: [], answers: { "/api/playback": [plain] } });
  assert.equal(card(u).querySelector(".sub").textContent, "S2 E3 · Wolves · 5 min left");
  assert.ok(card(u).querySelector(".progress"));
});
