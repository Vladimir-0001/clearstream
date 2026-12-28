// #185 (clearstream-nas/docs/STREAMING.md "#185: a TV's leftover stream"): a TV app that crashed or lost power mid-film
// never ended its stream; the encode ran on, unwatched, to the server's 75 s idle limit and slowed the next Play. The TV
// now sends its own random id (X-Clearstream-Client-Id) on each stream start, so the server ends a stream this TV left
// at its next Play (transcode.is_ghost). Random and per TV, never per person; one for the page's lifetime when storage
// is blocked. Asserts on primitives only (an assert on a fake-DOM element once rendered 31 GB).
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { tv, film, series } = require("./tv_harness.js");

const ID = /^[A-Za-z0-9_-]{8,64}$/;
const KEY = "cs-tv:client-id";
const HEADER = "X-Clearstream-Client-Id";
const vod = (r, i) => ({ session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8`, start: 0, timeline: "vod" });
const PEOPLE = { people: [{ id: 4, name: "ana", current: false }, { id: 7, name: "viewer", current: true }] };
const me = (over = {}) => ({ authenticated: true, username: "viewer", csrf_token: "csrf-test", ...over });

// A localStorage over a Map of our own (a reload: the same Map, a new page), or one that refuses everything.
const kept = (map) => ({
  getItem: (k) => (map.has(k) ? map.get(k) : null), setItem: (k, v) => map.set(k, String(v)),
  removeItem: (k) => map.delete(k), key: (i) => [...map.keys()][i] ?? null, get length() { return map.size; },
});
const refuse = () => { throw Object.assign(new Error("SecurityError"), { name: "SecurityError" }); };
const blocked = { getItem: refuse, setItem: refuse, removeItem: refuse, key: refuse, get length() { return refuse(); } };

const starts = (t) => t.requests.filter((r) => r.method === "GET" && /^\/api\/media\/\d+\/hls$/.test(r.path));
const ids = (t) => starts(t).map((r) => r.headers[HEADER] ?? "");
const deletes = (t) => t.requests.filter((r) => r.method === "DELETE" && /^\/api\/media\/hls\/s\d+$/.test(r.path));

async function playing(options = {}) {
  const t = await tv({ library: [film(1), film(2)], session: vod, ...options });
  await t.open(1);
  await t.answer();
  await t.manifest();
  await t.plays(40);
  return t;
}
async function again(t, id) {
  await t.key("back");
  await t.flush();
  await t.open(id);
  await t.answer();
  await t.manifest();
  await t.plays(20);
}

test("#185: a stream start says which TV asks, with an id kept under cs-tv:client-id; nothing else carries it", async () => {
  const t = await playing();
  assert.equal(starts(t).length, 1);
  const id = ids(t)[0];
  assert.match(id, ID, "the server's own pattern (anything else is dropped)");
  assert.equal(t.storage.get(KEY), id);
  const others = t.requests.filter((r) => !/^\/api\/media\/\d+\/hls$/.test(r.path) && r.headers[HEADER] !== undefined);
  assert.equal(others.length, 0, "only a stream start names the TV");
});

test("#185: the id survives a reload of the page, and two TVs of one account have two ids", async () => {
  const shelf = new Map();
  const a = await playing({ globals: { localStorage: kept(shelf) } });
  shelf.set("cs-tv:who", JSON.stringify({ user: "viewer", at: 0 }));
  const b = await playing({ globals: { localStorage: kept(shelf) } }); // the same TV, the page loaded again
  assert.equal(ids(b)[0], ids(a)[0]);
  const other = await playing(); // another TV: its own storage
  assert.match(ids(other)[0], ID);
  assert.notEqual(ids(other)[0], ids(a)[0], "neither TV's Play ends the other's film");
});

test("#185: storage blocked: one id for the page's lifetime, the same on the next Play", async () => {
  const t = await playing({ globals: { localStorage: blocked } });
  await again(t, 2);
  assert.equal(starts(t).length, 2);
  const [first, second] = ids(t);
  assert.match(first, ID);
  assert.equal(second, first);
  const u = await playing({ globals: { localStorage: blocked } });
  assert.notEqual(ids(u)[0], first, "a new page is a new id (random, not derived)");
});

test("#185: a switch of profile keeps the TV's id: it is the TV's, never the person's", async () => {
  const shelf = new Map([[KEY, "tv-seededclientid01"]]);
  const t = await tv({ library: [film(1)], session: vod, who: null, globals: { localStorage: kept(shelf) }, answers: {
    "/api/auth/session": me(), "/api/auth/tv/people": PEOPLE,
    "/api/auth/tv/switch": () => me({ username: "ana", csrf_token: "csrf-ana" }),
  } });
  assert.equal(t.screen(), "whos");
  await t.key("left");
  await t.key("ok");
  assert.equal(t.screen(), "home");
  assert.equal(t.requests.filter((r) => r.path === "/api/auth/tv/switch").length, 1, "ana was switched to");
  await t.open(1);
  await t.answer();
  assert.deepEqual(ids(t), ["tv-seededclientid01"]);
  assert.equal(shelf.get(KEY), "tv-seededclientid01");
});

test("#185: Back-and-Play ends its own session before the next start, so the id never cuts a stream in use", async () => {
  const t = await playing();
  await again(t, 2);
  await again(t, 1);
  assert.equal(starts(t).length, 3);
  assert.equal(new Set(ids(t)).size, 1, "one TV, one id");
  // Every start after the first comes after the TV's own DELETE of the session before it: the server's supersede
  // (same id) only ever finds a session this TV already left.
  const order = t.requests.map((r, i) => ({ r, i }));
  const startAt = order.filter(({ r }) => starts(t).includes(r)).map(({ i }) => i);
  const deleteAt = order.filter(({ r }) => deletes(t).includes(r)).map(({ r, i }) => [r.path, i]);
  for (let n = 1; n < startAt.length; n++) {
    const ended = deleteAt.some(([p, i]) => p === `/api/media/hls/s${n - 1}` && i < startAt[n]);
    assert.equal(ended, true, `session s${n - 1} ended by the TV before start ${n}`);
  }
});

test("#185: Next (Up next at the end) ends the episode's session before it starts the next one", async () => {
  const t = await tv({ library: [series(11, 3)], info: { duration: 1300, mode: "remux" }, session: vod,
    answers: { "/api/media/11/display": { title: "Sandbox Show", subtitle: "S1 · E1", kind: "series",
      next: { media_id: 12, season: 1, episode: 2, last: 3, title: "Sandbox Show", subtitle: "S1 · E2" } } } });
  await t.open(11, { startAt: 0 });
  await t.answer();
  await t.manifest();
  await t.plays(1280);
  await t.advance(10500);
  assert.equal(starts(t).length, 2);
  assert.equal(starts(t)[1].path, "/api/media/12/hls");
  assert.equal(new Set(ids(t)).size, 1);
  const second = t.requests.indexOf(starts(t)[1]);
  const ended = t.requests.findIndex((r) => r.method === "DELETE" && r.path === "/api/media/hls/s0");
  assert.equal(ended >= 0 && ended < second, true, "E1's session ended by the TV before E2's start");
});

test("#185: resume after Home asks no new start, so nothing is superseded", async () => {
  const t = await playing();
  await t.key("pause");
  const hide = async (hidden) => {
    t.document.hidden = hidden;
    for (const fn of t.document.listeners.get("visibilitychange") || []) fn({});
    await t.flush();
  };
  await hide(true);
  await t.advance(30000);
  await hide(false);
  await t.key("play");
  await t.flush();
  assert.equal(starts(t).length, 1, "the parked session revives on its next fetch; no /hls start");
  assert.equal(deletes(t).length, 0);
});

test("#185 r2: every start carries a rising number (X-Clearstream-Start), still rising after the clock goes back", async () => {
  const ahead = Date.now() + 3600e3; // a later number already sent: the clock since set back an hour
  const shelf = new Map([["cs-tv:start-number", String(ahead)]]);
  const t = await playing({ globals: { localStorage: kept(shelf) } });
  await again(t, 2);
  await again(t, 1);
  const numbers = starts(t).map((r) => r.headers["X-Clearstream-Start"] ?? "");
  assert.equal(numbers.length, 3);
  assert.ok(numbers.every((n) => /^[0-9]{1,16}$/.test(n)), "the server's own pattern");
  assert.ok(Number(numbers[0]) > ahead && Number(numbers[1]) > Number(numbers[0])
    && Number(numbers[2]) > Number(numbers[1]), "each above the last, and above the one kept");
  assert.equal(shelf.get("cs-tv:start-number"), numbers[2]);
  const others = t.requests.filter((r) => !/^\/api\/media\/\d+\/hls$/.test(r.path)
    && r.headers["X-Clearstream-Start"] !== undefined);
  assert.equal(others.length, 0, "only a stream start carries it");
});
