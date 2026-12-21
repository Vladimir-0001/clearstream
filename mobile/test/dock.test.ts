// Day 31 (the owner: "the mobile app sucks compared to even the web browser on phone … the bottom nav is now glued to the
// bottom instead of our floating bar … so many regressions from the webapp"). The app's page is the site's own mobile
// web UI, and its floating dock is drawn natively from the site's own markup and CSS. These tests read the site and fail
// the day the app's copy drifts from it, so a web redesign can't silently leave the app behind again.
import { test } from "node:test";
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import {
  DOCK,
  dockSurface,
  dockVisible,
  PLUG,
  selectedTab,
  serversLabel,
  serversPillVisible,
  TABS,
} from "../src/tabs";

const site = (name: string) =>
  readFileSync(
    new URL("../../app/static/" + name, import.meta.url),
    "utf8",
  ).replace(/\r/g, "");
const mobile = (name: string) =>
  readFileSync(new URL("../" + name, import.meta.url), "utf8");
const html = site("index.html");
const css = site("styles.css");
const base = site("base.css");

test("guard: the dock's tabs, order, labels and icons are the site's own #tabbar", () => {
  const nav = html.match(/<nav class="tabbar" id="tabbar"[\s\S]*?<\/nav>/)![0];
  const web = [
    ...nav.matchAll(
      /<a href="#\/(\w+)" data-nav="\w+"><svg class="icon" aria-hidden="true"><use href="#(i-\w+)" \/><\/svg><span>([^<]+)<\/span><\/a>/g,
    ),
  ].map(([, route, icon, title]) => ({ route, icon, title }));
  assert.equal(web.length, 5);
  assert.deepEqual(
    TABS.map(({ route, icon, title }) => ({ route, icon, title })),
    web,
  );
  for (const tab of TABS) {
    const symbol = html.match(
      new RegExp(`<symbol id="${tab.icon}"[^>]*>([\\s\\S]*?)</symbol>`),
    )![1];
    const drawn = [...symbol.matchAll(/<(path|rect)\s([^>]*?)\s*\/>/g)].map(
      ([, t, attrs]) => ({
        t,
        ...Object.fromEntries(
          [...attrs.matchAll(/(\w+)="([^"]*)"/g)].map((m) => [m[1], m[2]]),
        ),
      }),
    );
    assert.deepEqual(tab.prims, drawn, tab.icon);
  }
});

test("guard: the dock's shape, size and pill are the site's .tabbar at phone widths", () => {
  // The phone block: from `--tabbar-h:72px` to the next media query.
  const start = css.indexOf("--tabbar-h:72px;");
  assert.ok(start > 0, "the site's phone dock rules moved: update src/tabs.ts");
  assert.match(css.slice(0, start).split("@media").at(-1)!, /max-width: 767px/);
  const phone = css.slice(start, css.indexOf("\n@media", start));
  const rule = (selector: string) =>
    phone.match(
      new RegExp(selector.replace(/[.[\]()]/g, "\\$&") + "\\s*\\{([^}]*)\\}"),
    )![1];
  const dock = rule(".tabbar");
  const px = (text: string, property: string) =>
    Number(new RegExp(`${property}:\\s*([\\d.]+)px`).exec(text)![1]);
  assert.match(
    dock,
    /inset:auto 12px calc\(12px \+ env\(safe-area-inset-bottom\)\)/,
  );
  assert.equal(DOCK.side, 12);
  assert.equal(DOCK.float, 12);
  assert.match(dock, /height:calc\(var\(--tabbar-h\) - 12px\)/);
  assert.equal(DOCK.height, 72 - DOCK.float);
  assert.equal(DOCK.pad, px(dock, "padding"));
  assert.equal(DOCK.radius, px(dock, "border-radius"));
  assert.match(dock, /grid-template-columns:repeat\(5, 1fr\)/);
  assert.equal(TABS.length, 5);
  const pill = phone.match(/\.tabbar::before\s*\{([^}]*)\}/)![1];
  assert.equal(DOCK.pillRadius, px(pill, "border-radius"));
  assert.match(pill, /inset:6px auto 6px 6px/);
  assert.match(pill, /transition:transform 0\.25s/);
  assert.equal(DOCK.slide, 250);
  const link = rule(".tabbar a");
  assert.equal(DOCK.labelSize, px(link, "font-size"));
  assert.match(link, /font-weight:600/);
  assert.match(link, /gap:4px/);
  assert.equal(DOCK.iconSize, px(rule(".tabbar a .icon"), "width"));
  assert.match(
    rule('.tabbar a[aria-current="page"] .icon'),
    new RegExp(`stroke-width:${DOCK.selectedStrokeWidth}`),
  );
  assert.match(
    base.match(/\n\.icon\s*\{([^}]*)\}/)![1],
    new RegExp(`stroke-width:\\s*${DOCK.strokeWidth}`),
  );
  // The phone layout ends where the header nav begins.
  assert.equal(DOCK.breakpoint, 767 + 1);
  assert.match(phone, /\.primary-nav\s*\{\s*display:none;/);
  // The page keeps room for the dock: #main's padding, from the same variable the dock's height comes from.
  assert.match(
    css,
    /#main \{[^}]*padding-bottom:calc\(var\(--tabbar-h\) \+ env\(safe-area-inset-bottom\)\)/,
  );
});

test("the dock shows on a signed-in page and steps aside for whatever covers the web's own dock", () => {
  const page = {
    authenticated: true,
    modal: false,
    menu: false,
    player: false,
  };
  const clear = { keyboard: false, immersive: false, error: false };
  assert.equal(dockVisible(page, clear, 390), true);
  assert.equal(dockVisible(page, clear, 767), true);
  assert.equal(dockVisible(page, clear, 768), false); // iPad and wide: the site's header nav
  assert.equal(
    dockVisible({ ...page, authenticated: false }, clear, 390),
    false,
  );
  for (const cover of [{ modal: true }, { menu: true }, { player: true }])
    assert.equal(dockVisible({ ...page, ...cover }, clear, 390), false);
  for (const cover of [
    { keyboard: true },
    { immersive: true },
    { error: true },
  ])
    assert.equal(dockVisible(page, { ...clear, ...cover }, 390), false);
});

test("Home, Movies, TV Shows, My List and Library select their own tab; other pages select none", () => {
  assert.deepEqual(
    TABS.map((t) => selectedTab(t.route)),
    [0, 1, 2, 3, 4],
  );
  for (const route of [
    "downloads",
    "connections",
    "accounts",
    "system",
  ] as const)
    assert.equal(selectedTab(route), -1, route);
});

test("Liquid Glass only where iOS has it and the person has not asked for less; otherwise the web's solid dock", () => {
  const glass = dockSurface(true, false, false);
  assert.equal(glass.glass, true);
  assert.equal(glass.fill, null); // the material is the surface: no fill of ours
  for (const [available, reduce, contrast] of [
    [false, false, false], // before iOS 26, and Android
    [true, true, false], // Reduce Transparency
    [true, false, true], // Increase Contrast
  ] as const) {
    const solid = dockSurface(available, reduce, contrast);
    assert.equal(solid.glass, false);
    assert.ok(solid.fill);
  }
  // The plain fallback is the web's fill; the accessibility ones are opaque with a clear edge.
  assert.equal(dockSurface(false, false, false).fill, "rgba(33,29,25,0.95)");
  assert.equal(dockSurface(true, true, false).fill, "#211d19");
  assert.notEqual(
    dockSurface(true, false, true).border,
    dockSurface(false, false, false).border,
  );
  // The same values are checked against the rendered links, border and surface in tests/mix_home.cjs.
  const palette = JSON.parse(readFileSync(new URL("../../tests/mix_dock.json", import.meta.url), "utf8"));
  const luminance = (hex: string) => {
    const linear = (start: number) => {
      const c = Number.parseInt(hex.slice(start, start + 2), 16) / 255;
      return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
    };
    return 0.2126 * linear(1) + 0.7152 * linear(3) + 0.0722 * linear(5);
  };
  for (const [name, surface] of [
    ["fallback", dockSurface(false, false, false)],
    ["reduced", dockSurface(true, true, false)],
    ["contrast", dockSurface(true, false, true)],
  ] as const) {
    assert.deepEqual(surface, { glass: false, ...palette[name] });
    assert.ok(luminance(surface.active) > luminance(surface.inactive));
  }
  assert.ok(luminance(glass.active) > luminance(glass.inactive));
});

test("guard: the shell lets the page run to the edges, never rubber-bands, and leaves the page unstyled", () => {
  const shell = mobile("App.tsx");
  // The overscroll the owner reported: the whole page, fixed header included, pulled down to reveal the backdrop.
  assert.match(shell, /bounces=\{false\}/);
  assert.match(shell, /overScrollMode="never"/);
  assert.doesNotMatch(shell, /pullToRefreshEnabled/); // it forces the bounce back on
  // Top inset natively (the site's header has none); no bottom inset, so the page scrolls under the dock.
  // Day 34: unless the build sets EXPO_PUBLIC_GLASS_TOPBAR=1 (default off) on a portrait phone, when the web's glass bar pads itself.
  assert.match(
    shell,
    /edges=\{\s*immersive\s*\? \[\]\s*: glass\s*\? \["left", "right"\]\s*: \["top", "left", "right"\]\s*\}/,
  );
  assert.match(shell, /const GLASS_TOPBAR = process\.env\.EXPO_PUBLIC_GLASS_TOPBAR === "1"/);
  // One surface colour: the site's --bg, under the status bar, behind the page and on the error screen.
  assert.match(base, /--bg:\s*#0a0a0c/);
  assert.equal([...shell.matchAll(/#09090[0-9a-f]"/g)].length, 0);
  assert.match(shell, /const BG = "#0a0a0c"/);
  // Nothing in the shell draws web UI again: no second header, no Movies/TV segment, no native tabs of its own.
  for (const gone of [
    "segment",
    "headerButton",
    "wordmark",
    "swap-horizontal",
    "Browse",
  ])
    assert.ok(!shell.includes(gone), gone);
  // The 11-15 CSS overrides are gone for good, and nothing re-inserts rules into the site's stylesheet.
  assert.equal(
    existsSync(new URL("../src/presentation.ts", import.meta.url)),
    false,
  );
  const bridge = mobile("src/bridge.ts");
  for (const bad of [
    "insertRule",
    "MOBILE_RULES",
    "appendChild(style",
    "<style",
  ])
    assert.ok(!bridge.includes(bad), bad);
});

test("the dock is the real iOS material through expo-glass-effect, and the app asks iOS for nothing that turns it off", () => {
  const bar = mobile("src/TabBar.tsx");
  assert.match(bar, /from "expo-glass-effect"/);
  assert.match(bar, /useSurface\(\)/);
  const material = mobile("src/Glass.tsx");
  assert.match(material, /isLiquidGlassAvailable\(\)/);
  assert.match(material, /isReduceTransparencyEnabled/);
  assert.match(material, /isDarkerSystemColorsEnabled/);
  const app = JSON.parse(mobile("app.json")).expo;
  // UIDesignRequiresCompatibility would opt the whole app out of Liquid Glass.
  assert.equal(app.ios.infoPlist.UIDesignRequiresCompatibility, undefined);
  const pkg = JSON.parse(mobile("package.json"));
  assert.ok(pkg.dependencies["expo-glass-effect"]);
  assert.ok(pkg.dependencies["react-native-svg"]);
});

test("guard: the app has no native player, so iOS's own video controls can never show over the site's player", () => {
  // Day 31 (the owner: the native player "is gross and bulky"). Apple's controls sat under the app's own overlay in the
  // same corners: two control layers at once. The site's player plays every film in the page and is the only chrome.
  const files = [
    "App.tsx",
    "src/bridge.ts",
    "src/navigation.ts",
    "src/TabBar.tsx",
    "src/media.ts",
  ];
  for (const file of files)
    for (const bad of [
      "expo-video",
      "VideoView",
      "nativeControls",
      "NativePlayer",
      "parsePlayer",
    ])
      assert.ok(!mobile(file).includes(bad), `${file}: ${bad}`);
  for (const gone of ["src/NativePlayer.tsx", "src/player.ts", "src/server.ts"])
    assert.equal(existsSync(new URL("../" + gone, import.meta.url)), false);
  // The page is never offered a native player: with no __clearView.play the site plays the film itself.
  assert.doesNotMatch(
    mobile("src/bridge.ts"),
    /\bplay\s*\(|window\.__clearView\.play/,
  );
  const app = JSON.parse(mobile("app.json")).expo;
  assert.ok(
    !JSON.stringify(app.plugins).includes("expo-video"),
    "the expo-video config plugin",
  );
  assert.equal(
    JSON.parse(mobile("package.json")).dependencies["expo-video"],
    undefined,
  );
  // What the web player still needs from the app: sound with the app out of sight and with the ring switch on silent.
  assert.deepEqual(app.ios.infoPlist.UIBackgroundModes, ["audio"]);
  assert.match(mobile("App.tsx"), /setAudioModeAsync\(AUDIO_MODE\)/);
});

test("guard: a signed-out person always has a way to Servers (the account menu is signed-in only)", () => {
  const clear = {
    keyboard: false,
    immersive: false,
    error: false,
    loading: false,
  };
  // The account menu lives in the site's #appbar, hidden until sign-in, and the dock needs a signed-in page too.
  assert.match(html, /<header[^>]*id="appbar"[^>]*\bhidden\b/);
  // ...and the bridge reads the site's sign-in and first-run forms to know when the pill is needed.
  assert.match(html, /<section id="view-login" class="auth-view" hidden>/);
  assert.match(html, /<section id="view-setup" class="auth-view" hidden>/);
  assert.match(mobile("src/bridge.ts"), /\.auth-view:not\(\[hidden\]\)/);
  // Voice Control says what is written: the pill's accessible name is its visible label.
  assert.match(mobile("src/TabBar.tsx"), /accessibilityLabel=\{label\}/);
  const out = { authenticated: false, signIn: true };
  const checking = { authenticated: false, signIn: false }; // the session check is still running
  const authed = { authenticated: true, signIn: false };
  assert.equal(
    dockVisible(
      { ...out, modal: false, menu: false, player: false },
      clear,
      390,
    ),
    false,
  );
  // So the pill shows exactly when there is neither: signed out, with nothing covering it.
  assert.equal(serversPillVisible(out, clear), true);
  assert.equal(serversPillVisible(authed, { ...clear }), false);
  assert.equal(serversPillVisible({ ...authed, signIn: false }, clear), false);
  assert.equal(serversPillVisible(checking, clear), false); // no flash on a cold start
  for (const cover of [
    { keyboard: true },
    { immersive: true },
    { error: true }, // the error screen has its own Servers button
    { loading: true },
  ])
    assert.equal(serversPillVisible(out, { ...clear, ...cover }), false);
  // It is drawn, and wired to the same sheet as the account menu's item and the error screen's button.
  const shell = mobile("App.tsx");
  assert.match(shell, /<ServersPill[\s\S]*?onPress=\{onServers\}/);
  assert.match(shell, /serversPillVisible\(page,/);
  assert.match(mobile("src/TabBar.tsx"), /export function ServersPill/);
  // Its icon is the site's own plug, and its words the account item's.
  const plug = html.match(/<symbol id="i-plug"[^>]*>([\s\S]*?)<\/symbol>/)![1];
  assert.deepEqual(
    PLUG.map((p) => (p as { d: string }).d),
    [...plug.matchAll(/<path d="([^"]*)"/g)].map((m) => m[1]),
  );
  assert.equal(serversLabel(null), "Servers");
  assert.equal(serversLabel("Beta"), "Servers · Beta");
});
