// #380: the TV's Get & play add and the web's carry the same fields for the same press. The TV's left out `play: true`,
// so the server never force-started its copy in the add (day 27b) or gave it #336's early backup copy: the TV was
// slower than the website for the same press. The web's side is its own addRelease (app/static/app.js), run here as
// its Play wait calls it; the TV's is a real press on the TV app.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { tv, reply } = require("./tv_harness.js");

const WEB = fs.readFileSync(path.join(__dirname, "..", "..", "..", "app", "static", "app.js"), "utf8");
function webAdd() {
  const from = WEB.indexOf("function addRelease("), to = WEB.indexOf("\nfunction ", from + 1);
  assert.ok(from >= 0 && to > from, "the web's addRelease");
  const sent = [];
  const ctx = vm.createContext({ api: (url, opts) => { sent.push({ url, method: opts.method, body: JSON.parse(JSON.stringify(opts.json)) }); return Promise.resolve({}); } });
  vm.runInContext(WEB.slice(from, to) + "\nthis.addRelease = addRelease;", ctx);
  return { add: ctx.addRelease, sent };
}

const HASH = "a".repeat(40);
const FILM = { id: "tt0000380", title: "Sample Film", kind: "movie", year: "2020" };
const rows = {
  link: { title: "Sample.Film.2020.1080p", provider: "catalog_index", torrent_url: "tok-1", magnet_url: null,
    availability: { level: "good" }, quality: { resolution: 1080 }, seeders: 40, member_label: "Full HD 1080p" },
  magnet: { title: "Sample.Film.2020.720p", provider: "local", torrent_url: null, magnet_url: "magnet:?xt=urn:btih:" + HASH,
    availability: { level: "good" }, quality: { resolution: 720 }, seeders: 40, member_label: "HD 720p" },
};

async function tvAdd(r) {
  const t = await tv({ answers: {
    "/api/entertainment/title/movie/tt0000380": FILM,
    "/api/entertainment/releases/movie/tt0000380": { complete: true, sources: 1, choices: [], play_now: true, play_order: [r] },
    "/api/torrents/from-result": { info_hash: HASH, joined: false },
    [`/api/torrents/${HASH}/cancel`]: reply(204, null),
    "/api/entertainment/availability/movie/tt0000380": { local: [], downloads: [] } } });
  t.storage.set("cs-tv:rights:viewer", "1");
  t.H.show("title", { entry: { title: FILM, lib: null, name: FILM.title, year: FILM.year } });
  for (let i = 0; i < 4; i++) await t.flush();
  await t.key("ok");
  await t.flush();
  const adds = t.requests.filter((q) => q.path === "/api/torrents/from-result");
  assert.equal(adds.length, 1);
  return { url: adds[0].path, method: adds[0].method, body: adds[0].body };
}

test("#380: the web's Play wait adds its copy with play (the call this test compares against)", () => {
  assert.ok(WEB.includes("const res = await addRelease(r, true);"), "pressPlay's startNext: addRelease(r, true)");
});

for (const [name, r] of Object.entries(rows)) {
  test(`#380: the TV's Get & play add sends what the web's Play add sends (${name})`, async () => {
    const web = webAdd();
    await web.add(r, true);
    const got = await tvAdd(r);
    assert.deepEqual(got, web.sent[0], "before: the TV's body had no play: true");
    assert.equal(got.body.play, true);
  });
}
