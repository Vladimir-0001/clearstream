// The App Store version (README "The App Store version"): its own identity, no way to the family's app, and only
// servers that leave out everything that gets films.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { test, type TestContext } from "node:test";
import React from "react";
import type { ReactTestRenderer, ReactTestInstance } from "react-test-renderer";

const read = (path: string) =>
  readFileSync(new URL("../" + path, import.meta.url), "utf8");
import type { Origin } from "../src/servers";
type Json = Record<string, any>;
const app: Json = JSON.parse(read("app.json")).expo;
const eas: Json = JSON.parse(read("eas.json"));
const PROJECT = "00000000-0000-0000-0000-000000000000";
const ADDRESSES = {
  EXPO_PUBLIC_STORE_DEMO: "https://demo.example",
  EXPO_PUBLIC_STORE_GUIDE: "https://guide.example/setup",
  EXPO_PUBLIC_STORE_PRIVACY: "https://guide.example/privacy",
};
const STORE_ENV = { EXPO_PUBLIC_STATIC_VARIANT: "store", ...ADDRESSES };
const NAMES = [
  "EXPO_PUBLIC_STATIC_VARIANT",
  "EXPO_PUBLIC_DEFAULT_SERVERS",
  "EAS_BUILD",
  "EAS_BUILD_PROFILE",
  "EXPO_PUBLIC_SOMETHING_ELSE",
  "EXPO_PUBLIC_PROJECT_ROOT",
  ...Object.keys(ADDRESSES),
];
const factory: (input: { config: Json }) => Json = require("../app.config.js");

function configFor(env: Record<string, string>): Json {
  const before = Object.fromEntries(NAMES.map((n) => [n, process.env[n]]));
  const set = (values: Record<string, string | undefined>) => {
    for (const n of NAMES)
      if (values[n] === undefined) delete process.env[n];
      else process.env[n] = values[n];
  };
  set(env);
  try {
    return factory({ config: structuredClone(app) });
  } finally {
    set(before);
  }
}

test("the family's app is app.json byte for byte, whether the variant is unset or named", () => {
  const family: Record<string, string>[] = [
    {},
    { EXPO_PUBLIC_STATIC_VARIANT: "family" },
    { EAS_BUILD: "true", EAS_BUILD_PROFILE: "production" },
    { EAS_BUILD: "true", EAS_BUILD_PROFILE: "review" },
    {
      EXPO_PUBLIC_DEFAULT_SERVERS:
        '[{"name":"Home","url":"https://h.example"}]',
    },
  ];
  for (const env of family)
    assert.equal(JSON.stringify(configFor(env)), JSON.stringify(app));
  // What an installed family app needs to go on getting its updates.
  assert.equal(app.ios.bundleIdentifier, "net.clearstream.app");
  assert.equal(app.slug, "clear-view");
  assert.equal(app.updates.url, "https://u.expo.dev/" + PROJECT);
  assert.equal(app.extra.eas.projectId, PROJECT);
  assert.equal(eas.build.production.channel, "production");
});

test("the store app has its own identity and nothing of the family's", () => {
  const store = configFor(STORE_ENV);
  assert.notEqual(store.ios.bundleIdentifier, app.ios.bundleIdentifier);
  assert.equal(store.ios.supportsTablet, false);
  assert.notEqual(store.android.package, app.android.package);
  assert.notEqual(store.slug, app.slug);
  assert.deepEqual(store.updates, { enabled: false });
  const text = JSON.stringify(store);
  for (const theirs of [
    PROJECT,
    "u.expo.dev",
    app.ios.bundleIdentifier,
    app.android.package,
    app.slug,
  ])
    assert.ok(!text.includes(theirs), theirs);
  // The same app otherwise: its look, its permissions, sound out of sight.
  assert.deepEqual(store.plugins, app.plugins);
  assert.deepEqual(store.ios.infoPlist, app.ios.infoPlist);
});

test("a store build stops when it's given the family's servers, profile or half an address list", () => {
  const refuses = (extra: Record<string, string>, words: RegExp) =>
    assert.throws(() => configFor({ ...STORE_ENV, ...extra }), words);
  refuses(
    {
      EXPO_PUBLIC_DEFAULT_SERVERS:
        '[{"name":"Home","url":"https://h.example"}]',
    },
    /no built-in servers/,
  );
  refuses({ EAS_BUILD_PROFILE: "production" }, /can't build the store app/);
  refuses({ EXPO_PUBLIC_STORE_DEMO: "http://demo.example" }, /STORE_DEMO/);
  refuses({ EXPO_PUBLIC_SOMETHING_ELSE: "x" }, /SOMETHING_ELSE/);
  assert.ok(configFor({ EXPO_PUBLIC_SOMETHING_ELSE: "x" })); // the family's build is untouched
  assert.throws(
    () => configFor({ EXPO_PUBLIC_STATIC_VARIANT: "store", EAS_BUILD: "true" }),
    /STORE_DEMO/,
  );
  assert.throws(
    () => configFor({ EXPO_PUBLIC_STATIC_VARIANT: "Store" }),
    /"family" or "store"/,
  );
  assert.throws(
    () => configFor({ EAS_BUILD_PROFILE: "store" }),
    /can't build the family app/,
  );
  assert.ok(configFor({ ...STORE_ENV, EXPO_PUBLIC_DEFAULT_SERVERS: "[]" }));
  // Expo's bundler sets this one and reads the file again: refusing it stopped the first real store build.
  assert.ok(configFor({ ...STORE_ENV, EXPO_PUBLIC_PROJECT_ROOT: "/build" }));
});

test("no build profile mixes the two: the store's has its own channel, and no family profile names the store", () => {
  const variant = (p: Json) => p.env?.EXPO_PUBLIC_STATIC_VARIANT;
  for (const [name, p] of Object.entries<Json>(eas.build)) {
    assert.equal(variant(p) === "store", name === "store", name);
    if (name !== "store") {
      assert.notEqual(p.channel, "store");
      continue;
    }
    // "extends" would bring the family's channel and settings along unseen.
    assert.equal(p.extends, undefined);
    assert.equal(p.channel, "store");
    // EAS keeps the family's servers in "production".
    assert.equal(p.environment, "preview");
    assert.equal(p.env.EXPO_PUBLIC_DEFAULT_SERVERS, "[]");
    // What the cloud gets is a whole store app: it stops on a missing or unknown value.
    const cloud = { ...p.env, EAS_BUILD: "true", EAS_BUILD_PROFILE: name };
    assert.equal(
      configFor(cloud).ios.bundleIdentifier,
      "com.staticathome.player",
    );
  }
});

// Its screens, with host elements instead of native modules (as test/server-flow.test.ts does).
const modules: Record<string, string> = {
  "react-native": `
    module.exports = {
      Image:"Image", ActivityIndicator:"ActivityIndicator", KeyboardAvoidingView:"KeyboardAvoidingView",
      Pressable:"Pressable", ScrollView:"ScrollView", Text:"Text", TextInput:"TextInput", View:"View",
      Modal: ({visible,children}) => visible ? children : null,
      Platform:{OS:"ios"}, StyleSheet:{create:x=>x},
      Linking:{openURL:async url=>{globalThis.opened.push(url)}},
      AppState:{currentState:"active",addEventListener:(_,on)=>{
        globalThis.appStates.add(on); return {remove(){globalThis.appStates.delete(on)}};
      }},
      AccessibilityInfo:{
        isReduceTransparencyEnabled:async()=>false, isDarkerSystemColorsEnabled:async()=>false,
        addEventListener:()=>({remove(){}})
      }
    };`,
  "react-native-safe-area-context": `module.exports={SafeAreaView:"SafeAreaView"}`,
  "expo-camera":
    "module.exports={CameraView:'CameraView',useCameraPermissions:()=>[{granted:true}]}",
  "expo-splash-screen": "exports.hideAsync=async()=>{}",
  "@expo/vector-icons/Ionicons": "module.exports='Icon'",
  "expo-glass-effect":
    "module.exports={GlassView:'GlassView',isLiquidGlassAvailable:()=>true}",
  "../assets/wordmark.png": "module.exports=42",
};
registerHooks({
  resolve(name, ctx, next) {
    return Object.hasOwn(modules, name)
      ? { url: "stub:" + name, format: "commonjs", shortCircuit: true }
      : next(name, ctx);
  },
  load(url, ctx, next) {
    return url.startsWith("stub:")
      ? {
          source: modules[url.slice(5)],
          format: "commonjs",
          shortCircuit: true,
        }
      : next(url, ctx);
  },
});
const opened: string[] = [];
const appStates = new Set<(next: string) => void>();
Object.assign(globalThis, {
  opened,
  appStates,
  IS_REACT_ACT_ENVIRONMENT: true,
  IS_REACT_NATIVE_TEST_ENVIRONMENT: true,
});
Object.assign(process.env, STORE_ENV);
const { act, create } =
  require("react-test-renderer") as typeof import("react-test-renderer");
const { AGENT, checkStoreServer, justPassed, PROBLEMS, SAVED_PROBLEMS } =
  require("../src/store") as typeof import("../src/store");
const { Welcome, WELCOME_WORDS } =
  require("../src/Welcome") as typeof import("../src/Welcome");
const { StoreGate } =
  require("../src/StoreGate") as typeof import("../src/StoreGate");

const home = "https://home.example";
const hello = (more: Json = {}) =>
  Response.json({ app: "clearstream", version: "1", ...more });
const NEW = { player_only: true };

test("it opens only a server that says it leaves those parts out, and names itself when it asks", async () => {
  const agents: unknown[] = [];
  const ask = (reply: () => Response) =>
    checkStoreServer(home, async (_url, init) => {
      agents.push((init as RequestInit).headers);
      return reply();
    });
  assert.deepEqual(await ask(() => hello(NEW)), { ok: true, origin: home });
  const old = { ok: false, problem: "needs-update" };
  assert.deepEqual(await ask(() => hello()), old);
  assert.deepEqual(await ask(() => hello({ player_only: "yes" })), old);
  assert.deepEqual(
    await ask(() => new Response("<title>Static</title>", { status: 404 })),
    { ok: false, problem: "not-clearstream" },
  );
  assert.ok(agents.length >= 4);
  for (const headers of agents)
    assert.deepEqual(headers, { "User-Agent": AGENT });
  // What the server looks for (app/playeronly.py PRODUCT).
  const product = /^PRODUCT = b"([^"]+)"/m.exec(read("../app/playeronly.py"));
  assert.ok(product && AGENT.startsWith(product[1]));
});

async function render(t: TestContext, element: React.ReactElement) {
  const errors = t.mock.method(console, "error");
  let tree!: ReactTestRenderer;
  await act(async () => {
    tree = create(element);
  });
  t.after(async () => {
    await act(async () => tree.unmount());
    assert.equal(errors.mock.callCount(), 0);
  });
  const says = (words: string) =>
    tree.root
      .findAll((n) => n.type === ("Text" as any))
      .some((n) => n.props.children === words);
  const press = async (label: string) => {
    const text = tree.root.find(
      (n) => n.type === ("Text" as any) && n.props.children === label,
    );
    let button: ReactTestInstance | null = text;
    while (button && !button.props.onPress) button = button.parent;
    assert.ok(button, label);
    await act(async () => {
      button.props.onPress();
    });
  };
  return { tree, says, press };
}

test("the first screen says what Static is, and offers the demo, a server, the guide and privacy", async (t) => {
  const connected: unknown[] = [];
  const { says, press } = await render(
    t,
    React.createElement(Welcome, { onConnected: (s) => connected.push(s) }),
  );
  for (const words of [
    WELCOME_WORDS.title,
    WELCOME_WORDS.text,
    WELCOME_WORDS.demo,
    WELCOME_WORDS.connect,
  ])
    assert.ok(says(words), words);
  await press(WELCOME_WORDS.guide);
  await press(WELCOME_WORDS.privacy);
  assert.deepEqual(opened, [
    ADDRESSES.EXPO_PUBLIC_STORE_GUIDE,
    ADDRESSES.EXPO_PUBLIC_STORE_PRIVACY,
  ]);

  const fetch = t.mock.method(globalThis, "fetch", async () => {
    throw new TypeError("Network request failed");
  });
  await press(WELCOME_WORDS.demo);
  assert.ok(says(WELCOME_WORDS.offline));
  fetch.mock.mockImplementation(async () => new Response("", { status: 502 }));
  await press(WELCOME_WORDS.demo);
  assert.ok(says(WELCOME_WORDS.noDemo));
  assert.deepEqual(connected, []);
  fetch.mock.mockImplementation(async () => hello(NEW));
  await press(WELCOME_WORDS.demo);
  assert.deepEqual(connected, [
    { name: "Demo", origin: ADDRESSES.EXPO_PUBLIC_STORE_DEMO },
  ]);

  await press(WELCOME_WORDS.connect);
  assert.ok(says("Connect to Static"));
  await press("Cancel");
  assert.ok(!says("Connect to Static"));
});

test("a saved server is asked again before its page opens; an old one is never shown", async (t) => {
  let servers = 0;
  let stopped = 0;
  let reply = () => hello();
  t.mock.method(globalThis, "fetch", async () => reply());
  const { says, press } = await render(
    t,
    React.createElement(StoreGate, {
      server: { name: "Home", origin: home },
      onServers: () => servers++,
      onStop: () => stopped++,
      children: React.createElement("Text", null, "its page"),
    }),
  );
  assert.ok(!says("its page"));
  assert.ok(says("Can’t open Home"));
  assert.ok(says(PROBLEMS["needs-update"]));
  assert.equal(stopped, 1);
  await press("Servers");
  assert.equal(servers, 1);
  reply = () => hello(NEW);
  await press("Try again");
  assert.ok(says("its page"));
});

// A saved server's page in the store app, with the clock in the test's hands.
async function gate(t: TestContext, origin: string, first: () => Response) {
  t.mock.timers.enable({ apis: ["setTimeout", "Date"], now: 1_000_000 });
  const seen = { asked: 0, stopped: 0, reply: first };
  t.mock.method(globalThis, "fetch", async () => {
    seen.asked++;
    return seen.reply();
  });
  const { says, press } = await render(
    t,
    React.createElement(StoreGate, {
      server: { name: "Home", origin: origin as Origin },
      onServers: () => {},
      onStop: () => seen.stopped++,
      children: React.createElement("Text", null, "its page"),
    }),
  );
  const pass = (ms: number) => act(async () => t.mock.timers.tick(ms));
  const app = (next: string) =>
    act(async () => [...appStates].forEach((on) => on(next)));
  return { seen, says, press, pass, app };
}
const offline = () => {
  throw new TypeError("Network request failed");
};

test("no network: the page says so, asks again every 5 s, and opens by itself when the network is back", async (t) => {
  const { seen, says, pass } = await gate(t, "https://back.example", offline);
  assert.ok(says("Can’t open Home"));
  assert.ok(says(SAVED_PROBLEMS.unreachable));
  assert.equal(seen.asked, 1);
  await pass(4_999);
  assert.equal(seen.asked, 1);
  await pass(1);
  assert.equal(seen.asked, 2);
  assert.ok(says("Can’t open Home"), "it stays while it asks");
  seen.reply = () => hello(NEW);
  await pass(5_000);
  assert.ok(says("its page"));
  assert.equal(seen.stopped, 1);
  const { asked } = seen;
  await pass(60_000);
  assert.equal(seen.asked, asked, "nothing is asked once it's open");
});

test("no network: nothing is asked while the app is out of sight, and coming back asks at once", async (t) => {
  const { seen, says, pass, app } = await gate(
    t,
    "https://away.example",
    offline,
  );
  await app("inactive");
  await app("background");
  await pass(120_000);
  assert.equal(seen.asked, 1);
  seen.reply = () => hello(NEW);
  await app("active");
  assert.equal(seen.asked, 2);
  assert.ok(says("its page"));
});

test("a busy server gets 15 s; one that turns out old says so instead of opening", async (t) => {
  const { seen, says, pass } = await gate(
    t,
    "https://busy.example",
    () => new Response("", { status: 503 }),
  );
  assert.ok(says(SAVED_PROBLEMS.busy));
  await pass(14_999);
  assert.equal(seen.asked, 1);
  seen.reply = () => hello();
  await pass(1);
  assert.ok(says(PROBLEMS["needs-update"]));
  assert.ok(!says("its page"));
  seen.reply = () => hello(NEW);
  await pass(15_000);
  assert.ok(says("its page"), "and opens once it has been updated");
});

test("a server that was asked a moment ago isn't asked again before its page opens", async (t) => {
  t.mock.timers.enable({ apis: ["Date"], now: 1_000_000 });
  const old = "https://old.example" as Origin;
  await checkStoreServer(old, (async () => hello()) as typeof fetch);
  assert.equal(justPassed(old), false, "an old server never passed");
  const origin = "https://twice.example" as Origin;
  await checkStoreServer(origin, (async () => hello(NEW)) as typeof fetch);
  assert.equal(justPassed(old), false, "one server's answer isn't another's");
  t.mock.timers.setTime(1_009_999);
  assert.equal(justPassed(origin), true);
  t.mock.timers.setTime(1_010_000);
  assert.equal(justPassed(origin), false);
  t.mock.timers.reset();
  const { seen, says } = await gate(t, origin, offline);
  assert.ok(says("its page"));
  assert.equal(seen.asked, 0);
});
