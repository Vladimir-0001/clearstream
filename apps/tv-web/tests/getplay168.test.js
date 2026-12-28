// Owner bug #168 (clearstream-nas/docs/GET-AND-PLAY.md "December 26: the TV wait reacts like the web's"): a TV press
// waited about 60 s on one copy whose opening was held, and the viewer gave up. The web's Play wait starts a copy
// alongside a held or slow one; the TV's waited on its single copy until it was ready or the server called it an error.
// Now the TV's wait follows the web's rules, and a fake (#997) is let go with the web's words.
// Step limits and string/count asserts only: node's assert renders a failing DOM element of the fake page (25 December:
// that render grew past 30 GB).
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, reply } = require("./tv_harness.js");

const MATRIX = { id: "tt0133093", title: "The Matrix", kind: "movie", year: "1999", backdrop: "/art/matrix.jpg" };
const HASH_A = "a".repeat(40), HASH_B = "b".repeat(40), HASH_C = "c".repeat(40);
const rel = (title, hash) => ({ title, provider: "local", torrent_url: null, magnet_url: "magnet:?xt=urn:btih:" + hash,
  availability: { level: "good" }, quality: { resolution: 1080 }, member_label: "Full HD 1080p" });
const RELEASES = { complete: true, sources: 2, choices: [], play_now: true,
  play_order: [rel("Matrix.A", HASH_A), rel("Matrix.B", HASH_B), rel("Matrix.C", HASH_C)] };
const FILM = { id: 900, title: "The Matrix (1999)", kind: "video", rel_path: "The Matrix (1999)", size: 2e9 };
const KIB = 1024;
const FAKE = "That copy was a fake.";
// An availability row: downloading at `speed` B/s, its opening `opening`% in, `held` when it hasn't grown for 30 s.
const row = (hash, speed, { held = false, opening = 10, ready = false, phase = "downloading" } = {}) => ({ hash, phase,
  label: "Downloading", progress: speed ? 0.01 : 0, dlspeed: speed, stream: { media: FILM, ready, fraction: speed ? 0.01 : 0, opening, held } });
const fake = (status, message) => Object.assign(new Error(message), { status });

// The Matrix's page on a TV whose rights question was answered. `rows(hashes, at)`: the availability answer's
// downloads for the hashes asked, `at` ms after the press. `adds`: the from-result answers in turn.
async function press({ rows, adds = [{ info_hash: HASH_A }, { info_hash: HASH_B }, { info_hash: HASH_C }], fakes = () => [] }) {
  let added = 0, at0 = null;
  const torrents = {};
  for (const h of [HASH_A, HASH_B, HASH_C]) for (const v of ["cancel", "keep", "resume"]) torrents[`/api/torrents/${h}/${v}`] = reply(204, null);
  const t = await tv({
    media: [FILM.id], info: { duration: 8160, downloading: { fraction: 0.05, playable_seconds: 300 } },
    answers: {
      "/api/entertainment/title/movie/tt0133093": MATRIX,
      "/api/entertainment/releases/movie/tt0133093": RELEASES,
      "/api/torrents/from-result": () => {
        const a = adds[Math.min(added++, adds.length - 1)];
        return a instanceof Error ? reply(a.status, { detail: a.message }) : { joined: false, ...a };
      },
      "/api/entertainment/availability/movie/tt0133093": (r) => {
        const hashes = (/hashes=([^&]*)/.exec(r.query) || [])[1].split(","), at = r.at - at0;
        return { downloads: rows(hashes, at).filter((d) => hashes.includes(d.hash)), local: [], fakes: fakes(hashes, at) };
      },
      ...torrents,
    },
  });
  t.storage.set("cs-tv:rights:viewer", "1");
  t.H.show("title", { entry: { title: MATRIX, lib: null, name: "The Matrix", year: "1999" } });
  await t.flush();
  at0 = t.requests.length ? t.requests.at(-1).at : 0;
  await t.key("ok");
  return t;
}
const page = (t) => t.H.screens.title.el;
const note = (t) => page(t).querySelector(".t-note").textContent;
const buttons = (t) => page(t).querySelector(".t-actions").children.map((b) => b.textContent);
const asked = (t, re) => t.requests.filter((r) => re.test(r.path));
const added = (t) => asked(t, /from-result$/).map((r) => r.body.title);
const sent = (t, hash, verb) => asked(t, new RegExp(`/torrents/${hash}/${verb}$`)).length;
// Moves the clock `ms` on in poll-sized steps, stopping early if the wait spun.
async function wait(t, ms) {
  for (let left = ms; left > 0; left -= 1100) {
    await t.advance(Math.min(1100, left));
    assert.ok(t.requests.length < 400, `the press made ${t.requests.length} asks: a wait spun`);
  }
}

test("#168: a copy still slow after 45 s gets one copy alongside it; the first ready plays and the slow one is let go", async () => {
  const t = await press({ rows: (h, at) => [row(HASH_A, 100 * KIB), row(HASH_B, 2048 * KIB, { ready: at >= 52000, opening: 30 })] });
  await wait(t, 44000);
  assert.deepEqual(added(t), ["Matrix.A"], "a slow copy is kept for 45 s");
  await wait(t, 2200);
  assert.deepEqual(added(t), ["Matrix.A", "Matrix.B"], "was one copy for good: the TV never started another");
  assert.equal(note(t), "This copy is slow, so another is starting alongside it…");
  assert.ok(asked(t, /\/availability\//).some((r) => r.query.includes(`hashes=${HASH_A},${HASH_B}`)), "one ask for both");
  await wait(t, 4400);
  assert.equal(note(t), "Downloading · 30% of the opening.", "the words of the copy furthest into its opening");
  assert.equal(added(t).length, 2, "one copy alongside, once");
  await wait(t, 4400);
  assert.equal(t.screen(), "player");
  assert.equal(sent(t, HASH_A, "keep"), 1, "the slow copy, some of it here: paused and kept");
  assert.equal(sent(t, HASH_B, "cancel") + sent(t, HASH_B, "keep"), 0, "the copy that plays stays");
});

test("#168: a held copy (its opening hasn't grown for 30 s) gets a copy alongside however fast it is", async () => {
  const t = await press({ rows: () => [row(HASH_A, 4096 * KIB, { held: true, opening: 60 })] });
  await wait(t, 1100);
  assert.deepEqual(added(t), ["Matrix.A", "Matrix.B"]);
  assert.equal(note(t), "This copy is stuck, so another is starting alongside it…");
  assert.equal(sent(t, HASH_A, "cancel") + sent(t, HASH_A, "keep"), 0, "a moving copy is kept");
});

test("#168: when the copy alongside is slow too, the third takes the slower one's place", async () => {
  const t = await press({ rows: () => [row(HASH_A, 100 * KIB), row(HASH_B, 50 * KIB)] });
  await wait(t, 46200);
  assert.deepEqual(added(t), ["Matrix.A", "Matrix.B"]);
  await wait(t, 46200);
  assert.deepEqual(added(t), ["Matrix.A", "Matrix.B", "Matrix.C"], "was two slow copies kept for good");
  assert.equal(note(t), "This copy is slow, so another is starting in its place…");
  assert.equal(sent(t, HASH_B, "keep"), 1, "the slower one is let go (kept, with its data)");
  assert.equal(sent(t, HASH_A, "keep") + sent(t, HASH_A, "cancel"), 0);
  await wait(t, 60000);
  assert.equal(added(t).length, 3, "no copy beyond the press's three");
});

test("#168: nothing arriving after 45 s: the copy is replaced only when a replacement starts", async () => {
  const t = await press({ rows: () => [row(HASH_A, 0, { phase: "stalled" }), row(HASH_B, 0, { phase: "stalled" }), row(HASH_C, 0, { phase: "stalled" })] });
  await wait(t, 46200);
  assert.deepEqual(added(t), ["Matrix.A", "Matrix.B"]);
  assert.equal(sent(t, HASH_A, "cancel"), 1, "nothing of it here: cancelled");
  assert.equal(note(t), "Nothing of this copy is arriving, so another is starting…");
  await wait(t, 46200);
  assert.deepEqual(added(t), ["Matrix.A", "Matrix.B", "Matrix.C"]);
  await wait(t, 60000);
  assert.equal(sent(t, HASH_C, "cancel"), 0, "the last copy is kept: there is no replacement");
  assert.equal(t.screen(), "title");
  assert.equal(note(t), "Downloading · 10% of the opening.");
});

test("#997 on the TV: an add refused as a fake says so and tries the next copy", async () => {
  const t = await press({ adds: [fake(409, FAKE), { info_hash: HASH_B }], rows: () => [row(HASH_B, 2048 * KIB)] });
  assert.equal(note(t), "That copy was a fake. Trying the next one.");
  assert.deepEqual(added(t), ["Matrix.A", "Matrix.B"]);
  await wait(t, 4400);
  assert.equal(note(t), "Downloading · 10% of the opening.");
});

test("#997 on the TV: when every copy tried was a fake, the wait says so and ends", async () => {
  const t = await press({ adds: [fake(409, FAKE)], rows: () => [] });
  await wait(t, 1100);
  assert.deepEqual(added(t), ["Matrix.A", "Matrix.B", "Matrix.C"]);
  assert.equal(note(t), "The only copies out there are fakes.");
  assert.deepEqual(buttons(t), ["Get & play", "My List"]);
  const mixed = await press({ adds: [fake(409, FAKE), fake(409, "This name is already in your downloads.")], rows: () => [] });
  await wait(mixed, 1100);
  assert.equal(note(mixed), "This name is already in your downloads.", "not every copy was a fake: the last refusal's words");
});

test("#997 on the TV: a copy the wait names a fake is let go and the next one tried", async () => {
  const t = await press({ rows: () => [row(HASH_A, 0, { phase: "stalled" }), row(HASH_B, 2048 * KIB)], fakes: (h) => h.filter((x) => x === HASH_A) });
  assert.equal(sent(t, HASH_A, "cancel"), 1);
  assert.deepEqual(added(t), ["Matrix.A", "Matrix.B"]);
  assert.equal(note(t), "That copy was a fake. Trying the next one.");
  await wait(t, 4400);
  assert.equal(note(t), "Downloading · 10% of the opening.");
});
