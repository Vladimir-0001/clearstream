import { test } from "node:test";
import assert from "node:assert/strict";
import { Origin } from "../src/navigation";
import { Film } from "../src/player";
import {
  Answer,
  FilmServer,
  PAUSED_MS,
  PLAYING_MS,
  SAVE_MS,
} from "../src/server";

// The film's server calls while Apple's player plays (src/server.ts; the merge desk's review of #418, S3/S4, N3-N5).
const ORIGIN: Origin = "https://clearstream.example:8451";
const FILM: Film = {
  src: ORIGIN + "/api/media/hls/s0/index.m3u8?playback_token=tok",
  title: "A Film",
  sub: "",
  art: null,
  at: 600,
  paused: false,
  next: null,
  nextAt: null,
  id: 7,
  session: "s0",
  offset: 0,
  duration: 2820,
  clock: -1500,
  credits: null,
};
type Call = { url: string; init: Record<string, any> };
// A fake NAS answer: its status and JSON body, or an Error for no answer at all.
type Reply = { ok?: boolean; status?: number; body?: unknown } | Error;
const flush = async () => {
  for (let i = 0; i < 10; i++) await new Promise(setImmediate);
};

function nas(answers: Record<string, (call: Call) => Reply> = {}) {
  const calls: Call[] = [];
  let clock = 1_000_000;
  const toPage: number[] = [];
  let gone = 0;
  const fetcher = async (
    url: string,
    init: Record<string, any> = {},
  ): Promise<Answer> => {
    const call = { url, init };
    calls.push(call);
    const key = Object.keys(answers).find((k) =>
      k.startsWith("PUT ")
        ? init.method === "PUT" && url.includes(k.slice(4))
        : url.includes(k),
    );
    const out = key ? answers[key](call) : null;
    if (out instanceof Error) throw out;
    const ok = out?.ok ?? true;
    return {
      ok,
      status: out?.status ?? (ok ? 200 : 500),
      json: async () => (out as any)?.body ?? {},
    };
  };
  const server = (film: Film = FILM) =>
    new FilmServer(
      ORIGIN,
      film,
      fetcher,
      (t) => toPage.push(t),
      () => gone++,
      () => clock,
    );
  return {
    calls,
    toPage,
    gone: () => gone,
    tick: (ms: number) => (clock += ms),
    server,
    of: (part: string, method = "GET") =>
      calls.filter(
        (c) => c.url.includes(part) && (c.init.method ?? "GET") === method,
      ),
  };
}
const SIGNED_IN = {
  "/api/auth/session": () => ({
    body: { authenticated: true, csrf_token: "csrf-1" },
  }),
};

test("S3: the app makes the calls once the server knows its cookie, with the session's CSRF token and nothing in the URL", async () => {
  const n = nas(SIGNED_IN);
  const s = n.server();
  await s.start();
  assert.equal(s.owner, "app");
  assert.equal(
    n.calls[0].init.credentials,
    "include",
    "the web view's shared cookie",
  );
  s.first();
  await s.save(1200);
  const put = n.of("/api/playback/7", "PUT")[0];
  assert.equal(put.url, ORIGIN + "/api/playback/7");
  assert.equal(put.init.headers["X-CSRF-Token"], "csrf-1");
  assert.deepEqual(JSON.parse(put.init.body), {
    position: 1200,
    duration: 2820,
    observed_at: (1_000_000 - 1500) / 1000,
  });
});

test("S3: no cookie reaching the app (or no answer), and the page makes the calls; a refused save moves them to the page", async () => {
  for (const answers of [
    { "/api/auth/session": () => ({ body: { authenticated: false } }) },
    { "/api/auth/session": () => ({ ok: false, status: 401 }) },
    { "/api/auth/session": () => new Error("offline") },
  ]) {
    const n = nas(answers);
    const s = n.server();
    await s.start();
    assert.equal(s.owner, "page");
    s.first();
    assert.equal(
      await s.save(100),
      false,
      "the app saves nothing: the page does",
    );
    s.tick(100, true);
    assert.equal(
      n.of("/api/playback/7", "PUT").length + n.of("/stats").length,
      0,
    );
  }
  const n = nas({
    ...SIGNED_IN,
    "PUT /api/playback/7": () => ({ ok: false, status: 403 }),
  });
  const s = n.server();
  await s.start();
  s.first();
  await s.save(321);
  assert.equal(s.owner, "page");
  assert.deepEqual(
    n.toPage,
    [321],
    "the refused point goes to the page at once",
  );
});

test("N3: nothing is saved before the first frame (the resume point is placed by then), nor without a length", async () => {
  const n = nas(SIGNED_IN);
  const s = n.server();
  await s.start();
  assert.equal(await s.save(5), false);
  s.tick(5, true);
  await flush();
  assert.equal(n.of("/api/playback/7", "PUT").length, 0);
  const none = nas(SIGNED_IN).server({ ...FILM, duration: 0 });
  await none.start();
  none.first();
  assert.equal(await none.save(5), false);
});

test("the web player's cadence: a save every 5 s while playing, still watching every 10 s playing and S4: every 30 s paused", async () => {
  const n = nas(SIGNED_IN);
  const s = n.server();
  await s.start();
  s.first();
  s.tick(10, true);
  await flush();
  assert.equal(n.of("/api/playback/7", "PUT").length, 1);
  assert.equal(n.of("/api/media/hls/s0/stats?playing=true").length, 1);
  n.tick(SAVE_MS - 1);
  s.tick(14, true);
  await flush();
  assert.equal(n.of("/api/playback/7", "PUT").length, 1, "not within 5 s");
  n.tick(1);
  s.tick(15, true);
  await flush();
  assert.equal(n.of("/api/playback/7", "PUT").length, 2);
  n.tick(PLAYING_MS);
  s.tick(25, true);
  await flush();
  assert.equal(n.of("/stats?playing=true").length, 2);
  // Paused: no saves, but the converted session hears from the app every 30 s (its 75 s idle limit).
  const puts = n.of("/api/playback/7", "PUT").length;
  for (let i = 0; i < 3; i++) {
    n.tick(PLAYING_MS);
    s.tick(25, false);
  }
  await flush();
  assert.equal(n.of("/api/playback/7", "PUT").length, puts);
  assert.equal(n.of("/stats?playing=false").length, 1, "once in 30 s");
  n.tick(PAUSED_MS);
  s.tick(25, false);
  await flush();
  assert.equal(n.of("/stats?playing=false").length, 2);
});

test("N5: a session another screen took (or the server ended) is said to the page; N4: a failed save goes again", async () => {
  let fail = true;
  const n = nas({
    ...SIGNED_IN,
    "/stats": () => ({ ok: false, status: 404 }),
    "PUT /api/playback/7": () => (fail ? new Error("offline") : {}),
  });
  const s = n.server();
  await s.start();
  s.first();
  s.tick(10, true);
  await flush();
  assert.equal(n.gone(), 1);
  assert.equal(s.pending, 10, "kept for the next tick");
  fail = false;
  n.tick(1000);
  s.tick(11, false); // even paused: the point not yet saved goes
  await flush();
  const puts = n.of("/api/playback/7", "PUT");
  assert.equal(puts.length, 2);
  assert.equal(JSON.parse(puts[1].init.body).position, 10);
  assert.equal(s.pending, null);
});

test("close: the last save, then the session's end, once, in that order (saves never overtake each other)", async () => {
  let release: () => void = () => {};
  const slow = new Promise<void>((r) => (release = r));
  const order: string[] = [];
  const n = nas({
    ...SIGNED_IN,
    "PUT /api/playback/7": (c) => {
      order.push(`put ${JSON.parse(c.init.body).position}`);
      return {};
    },
    "/api/media/hls/s0": (c) => {
      if (c.init.method === "DELETE") order.push("delete");
      return {};
    },
  });
  const s = n.server();
  await s.start();
  s.first();
  const first = s.save(100);
  const done = s.end(150);
  await Promise.all([first, done]);
  await s.end(160);
  release();
  await slow;
  assert.deepEqual(order, ["put 100", "put 150", "delete"]);
  assert.equal(
    n.of("/api/media/hls/s0", "DELETE")[0].init.headers["X-CSRF-Token"],
    "csrf-1",
  );
  s.tick(200, true);
  await flush();
  assert.equal(
    n.of("/api/playback/7", "PUT").length,
    2,
    "nothing after the end",
  );
});

test("S6: closing in the credits saves the film as watched", async () => {
  const n = nas(SIGNED_IN);
  const s = n.server();
  await s.start();
  s.first();
  s.credits = 2700;
  await s.end(2750);
  assert.equal(
    JSON.parse(n.of("/api/playback/7", "PUT")[0].init.body).position,
    2820,
  );
});

test("a direct file has no session: saves only, no still-watching or DELETE", async () => {
  const n = nas(SIGNED_IN);
  const s = n.server({ ...FILM, session: null });
  await s.start();
  s.first();
  s.tick(10, true);
  await s.end(20);
  assert.equal(
    n.of("/stats").length + n.of("/api/media/hls/", "DELETE").length,
    0,
  );
  assert.equal(n.of("/api/playback/7", "PUT").length, 2);
});
