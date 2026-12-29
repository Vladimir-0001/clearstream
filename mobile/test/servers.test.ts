// Day 31: the app works with anyone's Clearstream (README "Connect the app to your server", src/servers.ts).
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join } from "node:path";
import {
  addServer,
  checkServer,
  currentServer,
  defaultName,
  loadServers,
  normalizeAddress,
  parsePresets,
  PROBLEM_WORDS,
  removeServer,
  saveServers,
  scannedAddress,
  serverBadge,
  TextStore,
} from "../src/servers";

const A = "https://clearstream.example:8451";
const B = "https://clearstream.example:21339";
const PRESETS = JSON.stringify([
  { name: "Home", url: A + "/" },
  { name: "Beta", url: B },
]);
// A fake of App.tsx's file store: `disk` outlives a store, as the documents folder outlives a restart.
function store(disk: { text: string | null }, fail = false): TextStore {
  return {
    read() {
      if (fail) throw new Error("unreadable");
      return disk.text;
    },
    write(value) {
      if (fail) throw new Error("unwritable");
      disk.text = value;
    },
  };
}

test("an address as typed, pasted or scanned becomes the server's origin; anything else is refused", () => {
  const cases: [string, string | null][] = [
    ["https://Clearstream.Example:8451/#/home", A],
    ["  https://clearstream.example:8451/  ", A],
    ["clearstream.example:8451", A], // no scheme: https for a domain
    ["https://clearstream.example:443", "https://clearstream.example"],
    ["192.168.1.22:8080", "http://192.168.1.22:8080"], // a LAN address: http
    ["http://nas.local:8080/", "http://nas.local:8080"],
    ["nas:8080", "http://nas:8080"],
    ["localhost:8000", "http://localhost:8000"],
    ["https://user:pw@clearstream.example", null], // never store a password
    ["ftp://clearstream.example", null],
    ["javascript:alert(1)", null],
    ["not an address", null],
    ["", null],
  ];
  for (const [input, want] of cases)
    assert.equal(normalizeAddress(input), want, input);
  assert.equal(scannedAddress(A), A);
  assert.equal(
    defaultName("https://www.clearstream.example:8451"),
    "clearstream.example",
  );
});

test("presets come from the build's environment only; a broken value means none, never a crash", () => {
  assert.deepEqual(parsePresets(PRESETS), [
    { name: "Home", origin: A },
    { name: "Beta", origin: B },
  ]);
  assert.deepEqual(parsePresets(undefined), []);
  assert.deepEqual(parsePresets("{oops"), []);
  assert.deepEqual(parsePresets('{"name":"x"}'), []);
  assert.deepEqual(
    parsePresets(
      JSON.stringify([
        { url: A },
        { name: "dup", url: A },
        { url: "nope nope" },
      ]),
    ),
    [{ name: "clearstream.example", origin: A }],
  );
});

test("a build with no presets opens on the Connect screen (no server); the owner's opens straight in", () => {
  assert.equal(
    currentServer(
      loadServers(store({ text: null }), [], store({ text: null })),
    ),
    null,
  );
  const list = loadServers(
    store({ text: null }),
    parsePresets(PRESETS),
    store({ text: null }),
  );
  assert.equal(list.current, A);
  assert.equal(serverBadge(list), null, "the everyday server shows no word");
});

test("the old Main/Beta choice carries over once: a saved beta opens the preset named Beta", () => {
  const presets = parsePresets(PRESETS);
  assert.equal(
    loadServers(store({ text: null }), presets, store({ text: "beta\n" }))
      .current,
    B,
  );
  assert.equal(
    loadServers(store({ text: null }), presets, store({ text: "main" }))
      .current,
    A,
  );
  assert.equal(
    loadServers(store({ text: null }), presets, store({ text: "beta" }, true))
      .current,
    A,
  );
  assert.equal(
    serverBadge(
      loadServers(store({ text: null }), presets, store({ text: "beta" })),
    ),
    "Beta",
  );
});

test("servers added, switched and removed survive a restart; presets never come back once the list is saved", () => {
  const disk = { text: null as string | null };
  let list = loadServers(
    store(disk),
    parsePresets(PRESETS),
    store({ text: null }),
  );
  const lan = { name: "nas.local", origin: "http://nas.local:8080" };
  list = addServer(list, lan);
  assert.equal(list.current, lan.origin);
  assert.equal(
    addServer(list, lan).servers.length,
    3,
    "adding one twice keeps one",
  );
  list = removeServer(list, B);
  saveServers(store(disk), list);
  const again = loadServers(
    store(disk),
    parsePresets(PRESETS),
    store({ text: "beta" }),
  );
  assert.deepEqual(
    again.servers.map((s) => s.origin),
    [A, lan.origin],
  );
  assert.equal(again.current, lan.origin);
  assert.equal(
    removeServer(again, lan.origin).current,
    A,
    "removing the open one opens the first",
  );
  assert.equal(
    removeServer(removeServer(again, lan.origin), A).current,
    null,
    "none left: the Connect screen",
  );
  assert.doesNotThrow(() => saveServers(store(disk, true), again));
  disk.text = "{damaged";
  assert.equal(
    loadServers(store(disk), [], store({ text: null })).current,
    null,
  );
});

type Answer = { status: number; body: string; url?: string } | "down";
function fake(answers: Record<string, Answer>) {
  const asked: string[] = [];
  const fetchFn = async (url: string) => {
    asked.push(url);
    const a = answers[url] ?? { status: 404, body: "" };
    if (a === "down") throw new TypeError("Network request failed");
    return {
      ok: a.status < 300,
      status: a.status,
      url: a.url ?? url,
      text: async () => a.body,
    };
  };
  return { fetchFn, asked };
}

test("the server check accepts the hello and both generations of page title", async () => {
  const hello = JSON.stringify({ app: "clearstream", version: "1.0.0" });
  let f = fake({ [A + "/api/app/hello"]: { status: 200, body: hello } });
  assert.deepEqual(await checkServer(A, f.fetchFn), { ok: true, origin: A });
  assert.deepEqual(f.asked, [A + "/api/app/hello"]);

  f = fake({
    [A + "/"]: {
      status: 200,
      body: "<!doctype html><title>Clearstream</title>",
    },
  });
  assert.deepEqual(
    await checkServer(A, f.fetchFn),
    { ok: true, origin: A },
    "before the hello existed: a 404, then the page",
  );

  f = fake({ [A + "/"]: { status: 200, body: "<title>Static</title>" } });
  assert.deepEqual(await checkServer(A, f.fetchFn), { ok: true, origin: A });

  f = fake({ [A + "/"]: { status: 200, body: "<title>Router login</title>" } });
  assert.deepEqual(await checkServer(A, f.fetchFn), {
    ok: false,
    problem: "not-clearstream",
  });
  f = fake({
    [A + "/api/app/hello"]: { status: 200, body: '{"app":"jellyfin"}' },
  });
  assert.deepEqual(await checkServer(A, f.fetchFn), {
    ok: false,
    problem: "not-clearstream",
  });
  f = fake({ [A + "/api/app/hello"]: { status: 403, body: "" } });
  assert.deepEqual(await checkServer(A, f.fetchFn), {
    ok: false,
    problem: "not-clearstream",
  });
  f = fake({ [A + "/api/app/hello"]: "down" });
  assert.deepEqual(await checkServer(A, f.fetchFn), {
    ok: false,
    problem: "unreachable",
  });

  // http that ends on https (a redirect) is saved as where it ended.
  const plain = "http://clearstream.example";
  f = fake({
    [plain + "/api/app/hello"]: {
      status: 200,
      body: hello,
      url: "https://clearstream.example/api/app/hello",
    },
  });
  assert.deepEqual(await checkServer(plain, f.fetchFn), {
    ok: true,
    origin: "https://clearstream.example",
  });

  // A server that never answers is given up on, not waited for.
  const hang = (_: string, init: { signal: AbortSignal }) =>
    new Promise<never>((_, reject) =>
      init.signal.addEventListener("abort", () => reject(new Error("aborted"))),
    );
  assert.deepEqual(await checkServer(A, hang, 1000), {
    ok: false,
    problem: "unreachable",
  });
  assert.equal(
    PROBLEM_WORDS.unreachable,
    "Nothing answered at that address. Check the spelling first, then that the server is on and your phone is online.",
  );
  assert.equal(
    PROBLEM_WORDS["not-clearstream"],
    "That’s not a Static server.",
  );
});

test("no owner address is written into the app: its code, config and tests name none", () => {
  // The owner's servers reach their build from EXPO_PUBLIC_DEFAULT_SERVERS (EAS or a git-ignored .env.local).
  const root = new URL("..", import.meta.url).pathname;
  const files = ["App.tsx", "app.json", "eas.json", "package.json"];
  for (const dir of ["src", "test"])
    for (const f of readdirSync(join(root, dir)))
      if (statSync(join(root, dir, f)).isFile()) files.push(join(dir, f));
  for (const f of files) {
    const text = readFileSync(join(root, f), "utf8");
    assert.doesNotMatch(text, /\.ts\.net|tail[0-9a-f]{4,}/i, f);
  }
  assert.ok(
    readFileSync(join(root, ".gitignore"), "utf8")
      .split("\n")
      .includes(".env.*"),
  );
});

test("an explicitly empty saved list stays empty even with presets and a legacy Beta choice", () => {
  const disk = store({ text: null });
  const empty = { servers: [], current: null };
  saveServers(disk, empty);
  assert.deepEqual(
    loadServers(disk, parsePresets(PRESETS), store({ text: "beta" })),
    empty,
  );
});

test("temporary outages do not label a real library as the wrong kind of server", async () => {
  for (const status of [429, 502, 503]) {
    const f = fake({ [A + "/api/app/hello"]: { status, body: "" } });
    assert.deepEqual(await checkServer(A, f.fetchFn), {
      ok: false,
      problem: "busy",
    });
  }
});
