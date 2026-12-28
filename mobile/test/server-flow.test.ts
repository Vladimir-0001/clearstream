// Render App, Shell, ServersSheet and ConnectScreen with host elements instead of native modules.
import assert from "node:assert/strict";
import { runInNewContext } from "node:vm";
import { registerHooks } from "node:module";
import { test, type TestContext } from "node:test";
import React from "react";
import type { ReactTestRenderer, ReactTestInstance } from "react-test-renderer";

const modules: Record<string, string> = {
  "react-native": `
    const listen = () => ({ remove() {} });
    module.exports = {
      Easing:{linear:x=>x},
      Animated:{
        View:"Signal",Image:"SignalImage",
        Value:class {interpolate(spec){return spec}},
        timing:(_value,options)=>({
          start:finish=>{globalThis.signalRun={options,finish}},
          stop:()=>{globalThis.signalRun=null}
        }),
      },
      Image:"Image", ActivityIndicator:"ActivityIndicator", KeyboardAvoidingView:"KeyboardAvoidingView",
      Pressable:"Pressable", ScrollView:"ScrollView", Text:"Text", TextInput:"TextInput", View:"View",
      Modal: ({visible,children}) => visible ? children : null,
      Platform:{OS:"ios"}, StyleSheet:{create:x=>x}, useWindowDimensions:()=>({width:390,height:844}),
      Alert:{alert:(_,__,buttons)=>buttons.find(b=>b.style==="destructive").onPress()},
      AppState:{currentState:"active",addEventListener:listen}, BackHandler:{addEventListener:listen},
      AccessibilityInfo:{
        isReduceMotionEnabled:async()=>false, isScreenReaderEnabled:async()=>false,
        isReduceTransparencyEnabled:async()=>false,
        isDarkerSystemColorsEnabled:async()=>false,
        addEventListener:(name,fn)=>{
          const set=(globalThis.glassListeners[name] ??= new Set());
          set.add(fn);
          return {remove:()=>set.delete(fn)};
        }
      },
      Keyboard:{addListener:listen}
    };`,
  "react-native-safe-area-context": `module.exports={SafeAreaView:"SafeAreaView",SafeAreaProvider:"Provider",useSafeAreaInsets:()=>({bottom:34,top:47})}`,
  "expo-audio": "exports.setAudioModeAsync=async()=>{}",
  "expo-file-system":
    "module.exports={Paths:{},File:class {create(){} writeSync(){} }}",
  "expo-camera":
    "module.exports={CameraView:'CameraView',useCameraPermissions:()=>[{granted:true}]}",
  "expo-status-bar": "exports.StatusBar='StatusBar'",
  "expo-screen-orientation": "exports.unlockAsync=async()=>{}",
  "expo-splash-screen":
    "exports.preventAutoHideAsync=exports.hideAsync=async()=>{}",
  "@expo/vector-icons/Ionicons": "module.exports='Icon'",
  "react-native-webview": "exports.WebView='WebView'",
  "expo-glass-effect":
    "module.exports={GlassView:'GlassView',isLiquidGlassAvailable:()=>true}",
  "../assets/wordmark.png": "module.exports=42",
  expo: "exports.requireOptionalNativeModule=()=>null",
  "react-native-svg":
    "module.exports={__esModule:true,default:'Svg',Path:'Path',Defs:'Defs',RadialGradient:'RadialGradient',Rect:'Rect',Stop:'Stop'}",
  "./src/TabBar": "module.exports={TabBar:'TabBar',ServersPill:'ServersPill'}",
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
const glassListeners: Record<string, Set<(value: boolean) => void>> = {};
Object.assign(globalThis, {
  glassListeners,
  IS_REACT_ACT_ENVIRONMENT: true,
  IS_REACT_NATIVE_TEST_ENVIRONMENT: true,
});
const origin = "https://home.example";
process.env.EXPO_PUBLIC_DEFAULT_SERVERS = JSON.stringify([
  { name: "Home", url: origin },
]);
const { act, create } =
  require("react-test-renderer") as typeof import("react-test-renderer");
const App = require("../App").default as typeof import("../App").default;

async function render(t: TestContext, open = true) {
  const errors = t.mock.method(console, "error");
  let tree!: ReactTestRenderer;
  await act(async () => {
    tree = create(React.createElement(App));
  });
  t.after(async () => {
    await act(async () => tree.unmount());
    assert.equal(errors.mock.callCount(), 0);
  });
  const web = () => tree.root.findByType("WebView" as React.ElementType);
  const press = async (label: string) => {
    const text = tree.root.findByProps({ children: label });
    let button: ReactTestInstance | null = text;
    while (button && !button.props.onPress) button = button.parent;
    assert.ok(button, label);
    await act(async () => {
      button.props.onPress();
    });
  };
  if (open)
    await act(async () =>
      web().props.onMessage({
        nativeEvent: { url: origin + "/", data: '{"type":"servers"}' },
      }),
    );
  return { tree, web, press };
}

test("Cancel keeps the exact same WebView and ignores a late successful hello", async (t) => {
  const { tree, web, press } = await render(t);
  const original = web();
  const reply = Promise.withResolvers<Response>();
  const request = t.mock.method(globalThis, "fetch", () => reply.promise);
  await press("Add a server");
  await act(async () =>
    tree.root
      .findByProps({ accessibilityLabel: "Server address" })
      .props.onChangeText("new.example"),
  );
  await press("Connect");
  assert.equal(request.mock.callCount(), 1);
  await press("Cancel");
  await act(async () => {
    reply.resolve(Response.json({ app: "clearstream" }));
  });
  assert.equal(web().props.source.uri, origin + "/#/home");
  assert.ok(web() === original, "preserve the mounted page and its history");
  assert.ok(request.mock.calls[0].arguments[1]?.signal?.aborted);
});

test("a burst of QR callbacks connects only once and opens only the first server", async (t) => {
  const { tree, web, press } = await render(t);
  const request = t.mock.method(globalThis, "fetch", async () =>
    Response.json({ app: "clearstream" }),
  );
  await press("Add a server");
  await press("Scan QR");
  const scanned = tree.root.findByType("CameraView" as React.ElementType).props
    .onBarcodeScanned;
  await act(async () => {
    scanned({ data: "https://first.example" });
    scanned({ data: "https://second.example" });
  });
  assert.equal(request.mock.callCount(), 1);
  assert.equal(web().props.source.uri, "https://first.example/#/home");
});

test("removing the final server and reconnecting leaves the sheet closed", async (t) => {
  const { tree, web, press } = await render(t);
  t.mock.method(globalThis, "fetch", async () =>
    Response.json({ app: "clearstream" }),
  );
  await act(async () =>
    tree.root
      .findByProps({ accessibilityLabel: "Remove Home" })
      .props.onPress(),
  );
  await act(async () =>
    tree.root
      .findByProps({ accessibilityLabel: "Server address" })
      .props.onChangeText("new.example"),
  );
  await press("Connect");
  assert.equal(web().props.source.uri, "https://new.example/#/home");
  assert.equal(
    tree.root.findAllByProps({ children: "Add a server" }).length,
    0,
  );
});

const signal = (tree: ReactTestRenderer) =>
  tree.root.findAllByProps({ testID: "cold-signal" });
function revealIcon(tree: ReactTestRenderer) {
  return act(async () => {
    tree.root.findByProps({ testID: "launch-mark" }).props.onLoad();
  });
}

// The Animated stub returns interpolate()'s spec: read each one at a point of the clock.
type Spec = { inputRange: number[]; outputRange: number[] };
const isSpec = (x: unknown): x is Spec =>
  !!x && typeof x === "object" && Array.isArray((x as Spec).inputRange);
function sample(value: unknown, t: number): unknown {
  if (isSpec(value)) {
    const { inputRange: i, outputRange: o } = value;
    if (t <= i[0]) return o[0];
    for (let k = 1; k < i.length; k++)
      if (t <= i[k])
        return (
          o[k - 1] + ((o[k] - o[k - 1]) * (t - i[k - 1])) / (i[k] - i[k - 1])
        );
    return o[o.length - 1];
  }
  if (Array.isArray(value)) return value.map((v) => sample(v, t));
  if (value && typeof value === "object")
    return Object.fromEntries(
      Object.entries(value).map(([k, v]) => [k, sample(v, t)]),
    );
  return value;
}
const flat = (style: unknown): Record<string, any> =>
  Array.isArray(style)
    ? Object.assign({}, ...style.flat(Infinity).filter(Boolean))
    : ((style ?? {}) as Record<string, any>);

test("cold launch animates before the first server response and the same page loads underneath", async (t) => {
  const hide = t.mock.method(require("expo-splash-screen"), "hideAsync");
  const { tree, web } = await render(t, false);
  const original = web();
  assert.equal(signal(tree)[0].props.pointerEvents, "none");
  assert.equal(signal(tree)[0].props.accessibilityElementsHidden, true);
  assert.equal(
    tree.root.findAllByProps({ children: "Connecting to Home…" }).length,
    0,
  );
  await revealIcon(tree);
  assert.equal(hide.mock.callCount(), 1);
  const run = (globalThis as any).signalRun;
  assert.equal(run.options.useNativeDriver, true);
  assert.ok(run.options.duration < 2000);
  await act(async () => web().props.onLoadEnd());
  assert.equal(signal(tree).length, 1);
  await act(async () => run.finish({ finished: true }));
  assert.equal(signal(tree).length, 0);
  await act(async () =>
    web().props.onLoadStart({ nativeEvent: { url: origin + "/" } }),
  );
  assert.equal(signal(tree).length, 0);
  assert.equal(web(), original);
});

test("the first frame is the system launch image, then it settles onto the waiting mark", async (t) => {
  const { LAUNCH_WIDTH, LAUNCH_DARK, LAUNCH_MS } =
    require("../src/LaunchSignal") as typeof import("../src/LaunchSignal");
  const config = require("../app.json").expo;
  const [, splash] = config.plugins.find(
    (p: unknown) => Array.isArray(p) && p[0] === "expo-splash-screen",
  );
  // iOS launches on the warm white wordmark, the size and colour the first JS frame draws.
  assert.equal(splash.image, "./assets/wordmark.png");
  assert.equal(splash.imageWidth, LAUNCH_WIDTH);
  assert.equal(splash.resizeMode, "contain");
  assert.equal(splash.backgroundColor, LAUNCH_DARK);
  assert.equal(config.splash, undefined);
  assert.equal(config.ios.splash, undefined);
  assert.equal(config.icon, "./assets/icon.png");
  // A new launch image is native: a new binary with a new runtime, never an update to 1.0.5.
  assert.equal(config.version, "1.0.6");
  assert.deepEqual(config.runtimeVersion, { policy: "appVersion" });

  const { tree } = await render(t, false);
  const stage = signal(tree)[0];
  const nodes = stage.findAll((n) => typeof n.type === "string");
  // No App Store artwork, no feathered box: only the wordmark.
  assert.ok(
    nodes.every((n) => n.props.source === undefined || n.props.source === 42),
  );
  assert.equal(flat(sample(stage.props.style, 0)).backgroundColor, LAUNCH_DARK);
  assert.equal(flat(sample(stage.props.style, 0)).opacity, 1);
  const main = tree.root.findByProps({ testID: "launch-mark" });
  assert.deepEqual(flat(main.props.style), {
    width: LAUNCH_WIDTH,
    height: LAUNCH_WIDTH * (66 / 501),
  });
  // Every animated layer starts exactly on the launch image: full mark, hidden fringes and scan line, no transform.
  for (const node of nodes) {
    const style = flat(sample(node.props.style, 0));
    const overlay = !!style.tintColor || style.height === 1.5;
    if (style.opacity !== undefined)
      assert.equal(style.opacity, overlay ? 0 : 1);
    if (overlay) continue;
    for (const step of style.transform ?? [])
      for (const [key, value] of Object.entries(step))
        assert.equal(value, /scale/.test(key) ? 1 : 0, key);
  }
  // It ends where Shell's loading view draws the waiting mark (390 x 844, 47 pt status band).
  const holder = main.parent!.parent!;
  const [move, grow] = flat(sample(holder.props.style, 1)).transform;
  assert.equal(move.translateY, 47 / 2);
  assert.ok(Math.abs(grow.scale * LAUNCH_WIDTH - 390 * 0.68) < 1e-9);
  assert.equal(flat(sample(stage.props.style, 1)).opacity, 0);
  for (const node of nodes) {
    const style = flat(sample(node.props.style, 1));
    if (style.tintColor) assert.equal(style.opacity, 0);
  }
  await revealIcon(tree);
  assert.equal((globalThis as any).signalRun.options.duration, LAUNCH_MS);
  assert.ok(
    LAUNCH_MS < 1950,
    "the motion finishes before the release deadline",
  );
});

test("a cached page does not drop the system image before the local artwork loads", async (t) => {
  const hide = t.mock.method(require("expo-splash-screen"), "hideAsync");
  const { tree, web } = await render(t, false);
  await act(async () => web().props.onLoadEnd());
  assert.equal(hide.mock.callCount(), 0);
  await revealIcon(tree);
  assert.equal(hide.mock.callCount(), 1);
  assert.equal(signal(tree).length, 1);
});

test("only the selected server's main page skips its second launch sequence", async (t) => {
  const { web } = await render(t, false);
  const props = web().props;
  assert.equal(
    props.injectedJavaScriptBeforeContentLoadedForMainFrameOnly,
    true,
  );
  const script = props.injectedJavaScriptBeforeContentLoaded;
  for (const url of [
    origin + "/#/home",
    origin + "/tv/",
    "https://other.example/",
  ]) {
    const sessionStorage = new Map<string, string>();
    runInNewContext(script, {
      location: new URL(url),
      sessionStorage: { setItem: sessionStorage.set.bind(sessionStorage) },
    });
    assert.deepEqual(
      [...sessionStorage],
      url === origin + "/#/home"
        ? [
            ["staticIntro", "1"],
            ["csl", "1"],
          ]
        : [],
    );
  }
  assert.doesNotThrow(() =>
    runInNewContext(script, { location: new URL(origin) }),
  );
});

for (const skip of ["isReduceMotionEnabled", "isScreenReaderEnabled"]) {
  test(skip + " keeps launch still", async (t) => {
    t.mock.method(
      require("react-native").AccessibilityInfo,
      skip,
      async () => true,
    );
    const { tree } = await render(t, false);
    assert.equal(signal(tree).length, 0);
  });
}

for (const event of [
  "touch",
  "reduceMotionChanged",
  "error",
  "background",
  "deadline",
]) {
  test("launch releases immediately on " + event, async (t) => {
    t.mock.timers.enable({ apis: ["setTimeout"] });
    const listeners = new Set<(state: string) => void>();
    if (event === "background") {
      t.mock.method(
        require("react-native").AppState,
        "addEventListener",
        (_: string, fn: (state: string) => void) => {
          listeners.add(fn);
          return { remove: () => listeners.delete(fn) };
        },
      );
    }
    const { tree, web } = await render(t, false);
    const original = web();
    await revealIcon(tree);
    assert.equal(signal(tree).length, 1);
    await act(async () => {
      if (event === "touch")
        tree.root
          .find((node) => !!node.props.onTouchStart)
          .props.onTouchStart();
      if (event === "error") web().props.onError();
      if (event === "reduceMotionChanged")
        for (const notify of glassListeners[event]) notify(true);
      if (event === "background") for (const fn of listeners) fn("background");
      if (event === "deadline") t.mock.timers.tick(1950);
    });
    assert.equal(signal(tree).length, 0);
    assert.equal(web(), original);
    assert.equal((globalThis as any).signalRun, null);
    if (event === "error")
      assert.ok(tree.root.findByProps({ children: "Can’t reach Home" }));
  });
}

test("a slow server gives way to a named wait with a working switcher, then the original timeout", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const splash = t.mock.method(require("expo-splash-screen"), "hideAsync");
  const { tree, web, press } = await render(t, false);
  const original = web();
  assert.equal(splash.mock.callCount(), 0);
  await act(async () => {
    t.mock.timers.tick(2000);
  });
  assert.equal(splash.mock.callCount(), 1);
  assert.ok(tree.root.findByProps({ children: "Connecting to Home…" }));
  await press("Servers");
  await press("Done");
  assert.ok(web() === original);
  await act(async () => {
    t.mock.timers.tick(23000);
  });
  assert.ok(tree.root.findByProps({ children: "Can’t reach Home" }));
  await press("Try again");
  await act(async () => web().props.onLoadEnd());
  await act(async () => {
    t.mock.timers.tick(25000);
  });
  assert.equal(
    tree.root.findAllByProps({ children: "Connecting to Home…" }).length,
    0,
  );
  assert.equal(
    tree.root.findAllByProps({ children: "Can’t reach Home" }).length,
    0,
  );
});

test("a page that couldn't open comes back by itself, and never reloads in a loop", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout", "Date"], now: 1_000_000 });
  const { tree, web } = await render(t, false);
  const down = () =>
    tree.root.findAllByProps({ children: "Can’t reach Home" }).length > 0;
  const pass = (ms: number) => act(async () => t.mock.timers.tick(ms));
  const fail = () => act(async () => web().props.onError());
  let server = false;
  const asked = t.mock.method(globalThis, "fetch", async () => {
    if (!server) throw new TypeError("Network request failed");
    return Response.json({ app: "clearstream", version: "1" });
  });
  let page = web();
  await fail();
  assert.ok(down());
  await pass(5_000);
  assert.equal(asked.mock.callCount(), 1);
  assert.ok(down(), "the page stays as it is while the server is away");
  server = true;
  await pass(5_000);
  assert.ok(!down());
  assert.notEqual(web(), page, "a new page, not the failed one");
  // The server answers but its page fails again: one more try only after a minute.
  page = web();
  await fail();
  for (let i = 0; i < 11; i++) await pass(5_000);
  assert.ok(down());
  assert.equal(web(), page);
  await pass(5_000);
  assert.ok(!down());
  // Away and back within that minute: that's a new recovery, so it opens at once.
  await fail();
  server = false;
  await pass(5_000);
  server = true;
  await pass(5_000);
  assert.ok(!down());
});

test("a trusted interactive page wins over slow assets and the startup timeout", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const { web, tree } = await render(t, false);
  await act(async () =>
    web().props.onMessage({
      nativeEvent: {
        url: origin + "/",
        data: JSON.stringify({
          type: "state",
          route: "movies",
          authenticated: true,
          modal: false,
          canBack: false,
        }),
      },
    }),
  );
  await act(async () => {
    t.mock.timers.tick(25000);
  });
  assert.equal(
    tree.root.findAllByProps({ children: "Can’t reach Home" }).length,
    0,
  );
  assert.equal(
    tree.root.findAllByProps({ children: "Connecting to Home…" }).length,
    0,
  );
});

test("a temporary connection error is actionable and leaves the old page in place", async (t) => {
  const { tree, web, press } = await render(t);
  const original = web();
  t.mock.method(
    globalThis,
    "fetch",
    async () => new Response(null, { status: 503 }),
  );
  await press("Add a server");
  await act(async () =>
    tree.root
      .findByProps({ accessibilityLabel: "Server address" })
      .props.onChangeText("new.example"),
  );
  await press("Connect");
  assert.ok(
    tree.root.findByProps({
      children: "Can’t connect right now. Try again in a moment.",
    }),
  );
  await press("Cancel");
  assert.ok(web() === original);
});

test("Static actions share dark glass and respond to both accessibility settings", async (t) => {
  const { tree, press } = await render(t);
  const glass = () => tree.root.findAllByType("GlassView" as React.ElementType);
  assert.ok(glass().length >= 2);
  for (const node of glass()) {
    assert.equal(node.props.colorScheme, "dark");
    assert.equal(node.props.glassEffectStyle, "regular");
  }
  await press("Add a server");
  assert.ok(tree.root.findByProps({ accessibilityLabel: "Static" }));
  for (const name of [
    "reduceTransparencyChanged",
    "darkerSystemColorsChanged",
  ]) {
    await act(async () => glassListeners[name].forEach((fn) => fn(true)));
    assert.equal(glass().length, 0);
    await act(async () => glassListeners[name].forEach((fn) => fn(false)));
    assert.ok(glass().length > 0);
  }
  await press("Scan QR");
  assert.ok(tree.root.findByType("CameraView" as React.ElementType));
  await act(async () =>
    tree.root
      .findByProps({ accessibilityLabel: "Cancel scan" })
      .props.onPress(),
  );
  assert.equal(
    tree.root.findAllByType("CameraView" as React.ElementType).length,
    0,
  );
});
