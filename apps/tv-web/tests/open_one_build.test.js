// TV open speed (clearstream-nas/docs/notes/tv/open-one-build.md): Home waits for the whole library, asked 100 titles a
// page. Page 1 builds it on the server and the later pages are answered from that build, so they are asked together
// as soon as page 1 says how many there are, not each after the one before.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, film } = require("./tv_harness.js");

const N = 250;
const films = Array.from({ length: N }, (_, i) => film(1000 + i, "Film " + i, { title: { id: "tt9" + String(i).padStart(6, "0"), title: "Film " + i } }));

test("a library of 250: pages 2 and 3 are asked together once page 1 answers, and every title arrives once", async () => {
  const held = [];
  const t = await tv({ library: [], answers: {
    "/api/library": (r) => {
      const page = +new URLSearchParams(r.query).get("page"), size = +new URLSearchParams(r.query).get("page_size");
      const body = { items: films.slice((page - 1) * size, page * size), total: N };
      return page === 1 ? body : new Promise((done) => held.push(() => done(body)));
    } } });
  await t.flush();
  const asked = () => t.requests.filter((r) => r.path === "/api/library").map((r) => +new URLSearchParams(r.query).get("page"));
  assert.deepEqual(asked(), [1, 2, 3], "page 3 asked while page 2 is still unanswered (before: one after another)");
  held.forEach((go) => go());
  await t.flush();
  await t.flush();
  assert.equal(Object.keys(t.H.lib.byMedia).length, N, "every title in the library");
  assert.deepEqual(asked(), [1, 2, 3], "nothing asked twice");
});

test("a library that fits on page 1 asks once", async () => {
  const t = await tv({ library: films.slice(0, 40) });
  await t.flush();
  assert.equal(t.requests.filter((r) => r.path === "/api/library").length, 1);
  assert.equal(Object.keys(t.H.lib.byMedia).length, 40);
});
