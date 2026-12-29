// #297 on the TV (clearstream-nas/docs/GET-AND-PLAY.md "December 28: the TV offers the quicker copy"): the web's slow
// Play wait offers the quick lower copy in one tap ("Taking a while — try 1080p"); the TV waited on with Cancel alone.
// Now the TV's slow wait shows that button beside Cancel: the focus stays on Cancel, one Right reaches it, it never
// starts by itself, and the wait goes on when it is ignored.
// Step limits and string/count asserts only: node's assert renders a failing DOM element of the fake page.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, reply } = require("./tv_harness.js");

const FILMT = { id: "tt7000297", title: "Sandbox Film", kind: "movie", year: "2020" };
const HASH_A = "a".repeat(40), HASH_B = "b".repeat(40), HASH_Q = "e".repeat(40);
const rel = (title, hash, tier) => ({ title, provider: "local", torrent_url: null, magnet_url: "magnet:?xt=urn:btih:" + hash,
  availability: { level: "good" }, tier, member_label: tier === "2160" ? "4K Ultra HD" : "Full HD 1080p" });
const QUICK = rel("Sandbox.1080p", HASH_Q, "1080");
const RELEASES = (quick) => ({ complete: true, sources: 2, choices: [], play_now: true,
  play_order: [rel("Sandbox.2160p.A", HASH_A, "2160"), rel("Sandbox.2160p.B", HASH_B, "2160"), QUICK],
  ...(quick ? { play_quick: quick } : {}) });
const FILM = { id: 901, title: "Sandbox Film (2020)", kind: "video", rel_path: "Sandbox Film (2020)", size: 40e9 };
const KIB = 1024;
const HASHES = { "Sandbox.2160p.A": HASH_A, "Sandbox.2160p.B": HASH_B, "Sandbox.1080p": HASH_Q };
const row = (hash, speed, { ready = false, opening = 5 } = {}) => ({ hash, phase: "downloading", label: "Downloading",
  progress: 0.01, dlspeed: speed, stream: { media: FILM, ready, fraction: 0.001, opening, held: false, need_bytes: 4e9 } });

async function press({ rows, quick = QUICK, addQuick = null }) {
  let at0 = null;
  const torrents = {};
  for (const h of Object.values(HASHES)) for (const v of ["cancel", "keep", "resume"]) torrents[`/api/torrents/${h}/${v}`] = reply(204, null);
  const t = await tv({
    media: [FILM.id], info: { duration: 8160, downloading: { fraction: 0.05, playable_seconds: 300 } },
    answers: {
      "/api/entertainment/title/movie/tt7000297": FILMT,
      "/api/entertainment/releases/movie/tt7000297": RELEASES(quick),
      "/api/torrents/from-result": (r) => (addQuick && r.body.title === QUICK.title ? addQuick : { joined: false, info_hash: HASHES[r.body.title] }),
      "/api/entertainment/availability/movie/tt7000297": (r) => {
        const hashes = (/hashes=([^&]*)/.exec(r.query) || [])[1].split(","), at = r.at - at0;
        return { downloads: rows(hashes, at).filter((d) => hashes.includes(d.hash)), local: [], fakes: [] };
      },
      ...torrents,
    },
  });
  t.storage.set("cs-tv:rights:viewer", "1");
  t.H.show("title", { entry: { title: FILMT, lib: null, name: "Sandbox Film", year: "2020" } });
  await t.flush();
  at0 = t.requests.length ? t.requests.at(-1).at : 0;
  await t.key("ok");
  return t;
}
const page = (t) => t.H.screens.title.el;
const note = (t) => page(t).querySelector(".t-note").textContent;
const buttons = (t) => page(t).querySelector(".t-actions").children.map((b) => b.textContent);
const focused = (t) => (t.focused() || { text: "" }).text;
const asked = (t, re) => t.requests.filter((r) => re.test(r.path));
const added = (t) => asked(t, /from-result$/).map((r) => r.body.title);
const sent = (t, hash, verb) => asked(t, new RegExp(`/torrents/${hash}/${verb}$`)).length;
async function wait(t, ms) {
  for (let left = ms; left > 0; left -= 1100) {
    await t.advance(Math.min(1100, left));
    assert.ok(t.requests.length < 600, `the press made ${t.requests.length} asks: a wait spun`);
  }
}
const OFFER = "Taking a while — try 1080p";
// Both 4K copies crawl; the quick copy moves fast but is not ready yet.
const slowRows = () => () => [row(HASH_A, 100 * KIB), row(HASH_B, 90 * KIB), row(HASH_Q, 3000 * KIB, { opening: 40 })];

test("#297 TV: a slow wait offers the quicker copy beside Cancel; the focus stays on Cancel, one Right reaches it", async () => {
  const t = await press({ rows: slowRows() });
  assert.deepEqual(buttons(t), ["Cancel", "My List"], "no offer at the start");
  await wait(t, 30000);
  assert.deepEqual(buttons(t), ["Cancel", "My List"], "no offer before 45 s");
  await wait(t, 17600);
  assert.deepEqual(buttons(t), ["Cancel", OFFER, "My List"], "the offer names the quality it plays");
  assert.equal(focused(t), "Cancel", "the focus stays on Cancel: a stray OK never takes the lower copy");
  assert.deepEqual(added(t), ["Sandbox.2160p.A", "Sandbox.2160p.B"], "the automatic copy alongside stays in Play's order, never the offered one");
  await t.key("right");
  assert.equal(focused(t), OFFER, "one Right reaches it");
  await t.key("ok");
  await t.flush();
  assert.deepEqual(added(t), ["Sandbox.2160p.A", "Sandbox.2160p.B", "Sandbox.1080p"], "OK starts the quick copy at once");
  assert.equal(note(t), "Trying a quicker copy…");
  assert.equal(sent(t, HASH_A, "keep") + sent(t, HASH_A, "cancel"), 1, "the slow copies are let go");
  assert.equal(sent(t, HASH_B, "keep") + sent(t, HASH_B, "cancel"), 1);
  assert.deepEqual(buttons(t), ["Cancel", "My List"], "the offer is gone once taken");
  assert.equal(focused(t), "Cancel", "the focus goes back to Cancel");
});

test("#297 TV: an ignored offer never starts by itself and the wait goes on", async () => {
  const t = await press({ rows: slowRows() });
  await wait(t, 48000);
  assert.deepEqual(buttons(t), ["Cancel", OFFER, "My List"]);
  await wait(t, 120000);
  assert.ok(!added(t).includes("Sandbox.1080p"), `the quick copy never starts unasked (added ${added(t).join(", ")})`);
  assert.equal(t.screen(), "title", "still waiting");
  assert.equal(focused(t), "Cancel");
  assert.match(note(t), /Downloading/, "the wait's words go on");
});

test("#297 TV: no offer without the server's quick copy, nor when the wait is coming along", async () => {
  const none = await press({ rows: slowRows(), quick: null });
  await wait(none, 60000);
  assert.deepEqual(buttons(none), ["Cancel", "My List"], "no play_quick: Cancel alone");
  // Fast with its opening near (under 30 s at its speed): not slow, so no offer.
  const fast = await press({ rows: () => [{ ...row(HASH_A, 4096 * KIB), stream: { ...row(HASH_A, 0).stream, need_bytes: 50e6 } }] });
  await wait(fast, 60000);
  assert.deepEqual(buttons(fast), ["Cancel", "My List"], "a copy coming along: no offer");
});

test("#297 TV: a tier without words offers \"a quicker copy\"", async () => {
  const t = await press({ rows: slowRows(), quick: { ...QUICK, tier: "unknown" } });
  await wait(t, 48000);
  assert.deepEqual(buttons(t), ["Cancel", "Taking a while — try a quicker copy", "My List"]);
});

// #1195 r1 (desk): only the copy alongside a slow one skips the offered copy. A replacement takes Play's order as it is,
// so the press never ends "no copy" with the quick copy untried (it played before #297 on the TV, too).
test("#1195 r1: when both 4K copies fail, the replacement plays the quick copy", async () => {
  const dead = (hash) => ({ ...row(hash, 0), phase: "error", label: "Nobody is sharing this copy right now" });
  const t = await press({ rows: () => [dead(HASH_A), dead(HASH_B), row(HASH_Q, 3000 * KIB, { ready: true })] });
  await wait(t, 12000);
  assert.deepEqual(added(t), ["Sandbox.2160p.A", "Sandbox.2160p.B", "Sandbox.1080p"], "the errors' replacements reach the quick copy");
  assert.equal(t.screen(), "player", "was: \"Nobody is sharing\" and no play");
});

test("#1195 r1: a quick second OK after the take never cancels it; Cancel works again after the hold", async () => {
  const t = await press({ rows: slowRows() });
  await wait(t, 47600);
  await t.key("right");
  await t.key("ok");
  await t.flush();
  assert.equal(focused(t), "Cancel");
  await t.key("ok");
  await t.flush();
  assert.equal(note(t), "Trying a quicker copy…", "the second OK is held: the quick copy is still waited on");
  assert.equal(sent(t, HASH_Q, "keep") + sent(t, HASH_Q, "cancel"), 0, "the copy just taken is not let go");
  await t.advance(1600);
  await t.key("ok");
  await t.flush();
  assert.equal(sent(t, HASH_Q, "keep") + sent(t, HASH_Q, "cancel"), 1, "after the hold, OK on Cancel cancels");
});

test("#1195 r1: a quick copy that can't be added says so; the wait goes on", async () => {
  const t = await press({ rows: slowRows(), addQuick: reply(507, { detail: "The NAS is full." }) });
  await wait(t, 47600);
  await t.key("right");
  await t.key("ok");
  await t.flush();
  assert.match(note(t), /^The quicker copy didn't start: The NAS is full\./, "was: the button went, nothing said");
  assert.deepEqual(buttons(t), ["Cancel", "My List"], "tried once: no offer again");
  assert.equal(sent(t, HASH_A, "keep") + sent(t, HASH_A, "cancel"), 0, "the copies waited on are kept");
  await wait(t, 6000);
  assert.equal(t.screen(), "title", "still waiting");
});
