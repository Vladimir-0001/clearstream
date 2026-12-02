import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { JSDOM } from "jsdom";
import {
  backScript,
  canReload,
  ChoiceStore,
  DEFAULT_SERVER,
  loadServer,
  Origin,
  ROUTES,
  SERVERS,
  navigationPolicy,
  parseState,
  routeScript,
  saveServer,
  trailerFrame,
  serverBadge,
  trustedPage,
  unreachable,
} from "../src/navigation";
import { bridgeScript } from "../src/bridge";
// The tests below run against the default server (Main); the server tests at the end cover both.
const ORIGIN: Origin = SERVERS[DEFAULT_SERVER];
const BRIDGE = bridgeScript(ORIGIN);
const BACK_SCRIPT = backScript(ORIGIN);
const fixture = readFileSync(
  process.env.CLEARVIEW_SITE_HTML ??
    new URL("../../app/static/index.html", import.meta.url),
  "utf8",
);
const tick = () => new Promise((resolve) => setTimeout(resolve, 30));
function page(url = ORIGIN + "/#/home") {
  const dom = new JSDOM(fixture, { url, runScripts: "outside-only" });
  const messages: string[] = [];
  Object.assign(dom.window, {
    ReactNativeWebView: { postMessage: (data: string) => messages.push(data) },
  });
  dom.window.eval(BRIDGE);
  return { dom, messages, w: dom.window };
}
test("native destinations correspond to existing site navigation", () => {
  for (const route of ROUTES)
    assert.ok(fixture.includes(`href="#/${route}"`), route);
});
test("only exact HTTPS origin is internal; external HTTPS requires separate confirmation", () => {
  assert.equal(navigationPolicy(ORIGIN + "/#/library", ORIGIN), "internal");
  assert.equal(
    navigationPolicy("https://example.com/trailer", ORIGIN),
    "external",
  );
  for (const url of [
    "javascript:alert(1)",
    "file:///etc/passwd",
    "data:text/html,hi",
    "intent://hello",
    "http://example.com",
    "https://user:pass@example.com",
    "not a url",
  ])
    assert.equal(navigationPolicy(url, ORIGIN), "block", url);
  assert.equal(navigationPolicy(ORIGIN + ".evil.com", ORIGIN), "block");
  assert.equal(
    navigationPolicy(
      "https://nas.example.ts.net:8452/",
      ORIGIN,
    ),
    "external",
  );
});
test("day 28: the site's trailer player may load as a frame; no other outside frame may", () => {
  assert.equal(
    trailerFrame(
      "https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ?autoplay=1&playsinline=1",
    ),
    true,
  );
  for (const url of [
    "https://www.youtube.com/embed/dQw4w9WgXcQ",
    "https://www.youtube-nocookie.com/watch?v=dQw4w9WgXcQ",
    "https://www.youtube-nocookie.com.evil.com/embed/x",
    "http://www.youtube-nocookie.com/embed/x",
    "https://user@www.youtube-nocookie.com/embed/x",
    "not a url",
  ])
    assert.equal(trailerFrame(url), false, url);
});
test("bridge rejects untrusted messages and never accepts a navigation command", () => {
  const good = JSON.stringify({
    type: "state",
    route: "library",
    canBack: true,
    modal: false,
    authenticated: true,
  });
  assert.ok(parseState(good, ORIGIN + "/", ORIGIN));
  for (const url of [
    "https://evil.example/",
    ORIGIN + "/static/app.js",
    "https://nas.example.ts.net/",
  ])
    assert.equal(parseState(good, url, ORIGIN), null);
  for (const data of [
    "null",
    "{",
    "x".repeat(513),
    JSON.stringify({ type: "navigate", url: "https://evil.example" }),
    good.replace("library", "javascript:alert(1)"),
    good.replace("true", '"true"'),
    good.replace('"modal"', '"player":"yes","modal"'),
    good.replace('"modal"', '"landscape":1,"modal"'),
  ])
    assert.equal(parseState(data, ORIGIN + "/", ORIGIN), null);
  assert.equal(parseState(good, ORIGIN + "/", ORIGIN)!.player, false);
  assert.equal(
    parseState(
      good.replace('"modal"', '"player":true,"modal"'),
      ORIGIN + "/",
      ORIGIN,
    )!.player,
    true,
  );
  assert.throws(() => routeScript('home";alert(1)' as never, ORIGIN));
  assert.throws(() => routeScript("home", 'x";alert(1)' as never));
  assert.throws(() => backScript('x";alert(1)' as never));
  assert.throws(() => bridgeScript("https://evil.example" as never));
});
test("single document route bridge preserves session and returns through hash history", async () => {
  const { dom, w, messages } = page();
  w.document.cookie = "fixture-session=retained; Secure";
  w.document.getElementById("appbar")!.hidden = false;
  for (const route of [
    "movies",
    "series",
    "library",
    "watchlist",
    "downloads",
  ] as const) {
    w.eval(routeScript(route, ORIGIN));
    await tick();
    assert.equal(w.location.hash, "#/" + route);
  }
  w.eval(BACK_SCRIPT);
  await tick();
  await tick();
  assert.equal(w.location.hash, "#/watchlist");
  assert.equal(w.document.cookie, "fixture-session=retained");
  assert.equal(JSON.parse(messages.at(-1)!).route, "watchlist");
  assert.equal(
    w.document.querySelectorAll("#clear-view-native-style").length,
    0,
  );
  w.eval(BRIDGE);
  assert.equal(
    w.document.querySelectorAll("#clear-view-native-style").length,
    0,
  );
  dom.window.close();
});
test("back closes a modal before navigating and honors cancellation protection", async () => {
  const { dom, w } = page();
  const d = w.document.getElementById("confirm-dialog") as HTMLDialogElement;
  d.setAttribute("open", "");
  d.close = () => {
    d.removeAttribute("open");
  };
  w.eval(routeScript("downloads", ORIGIN));
  await tick();
  assert.equal(w.location.hash, "#/home");
  const prevent = (e: Event) => e.preventDefault();
  d.addEventListener("cancel", prevent);
  w.eval(BACK_SCRIPT);
  assert.ok(d.hasAttribute("open"));
  d.removeEventListener("cancel", prevent);
  w.eval(BACK_SCRIPT);
  assert.equal(d.hasAttribute("open"), false);
  assert.equal(w.location.hash, "#/home");
  dom.window.close();
});
test("bridge reports the open player so the shell can go full-bleed", async () => {
  const { dom, w, messages } = page();
  const player = w.document.getElementById("player-dialog")!;
  const confirm = w.document.getElementById("confirm-dialog")!;
  confirm.setAttribute("open", "");
  await tick();
  let state = parseState(messages.at(-1)!, ORIGIN + "/", ORIGIN)!;
  assert.equal(state.modal, true);
  assert.equal(state.player, false);
  confirm.removeAttribute("open");
  player.setAttribute("open", "");
  await tick();
  state = parseState(messages.at(-1)!, ORIGIN + "/", ORIGIN)!;
  assert.equal(state.modal, true);
  assert.equal(state.player, true);
  assert.equal(state.landscape, false); // nothing playing yet
  const slot = w.document.getElementById("player-slot")!;
  slot.innerHTML = '<div class="player-stage is-audio"></div>';
  await tick();
  assert.equal(
    parseState(messages.at(-1)!, ORIGIN + "/", ORIGIN)!.landscape,
    false,
  );
  slot.innerHTML = '<div class="player-stage"></div>';
  await tick();
  assert.equal(
    parseState(messages.at(-1)!, ORIGIN + "/", ORIGIN)!.landscape,
    true,
  );
  player.removeAttribute("open");
  await tick();
  assert.equal(
    parseState(messages.at(-1)!, ORIGIN + "/", ORIGIN)!.player,
    false,
  );
  dom.window.close();
});
test("bridge never runs on external or non-app documents", () => {
  for (const url of ["https://example.com/", ORIGIN + "/api/media/1"]) {
    const { dom, w, messages } = page(url);
    assert.equal(messages.length, 0);
    assert.equal(w.document.getElementById("clear-view-native-style"), null);
    dom.window.close();
  }
});
test("selecting a previous tab adds a real history entry, then back returns to the last tab", async () => {
  const { dom, w, messages } = page();
  w.eval(routeScript("movies", ORIGIN));
  await tick();
  w.eval(routeScript("home", ORIGIN));
  await tick();
  assert.equal(JSON.parse(messages.at(-1)!).canBack, true);
  w.eval(BACK_SCRIPT);
  await tick();
  await tick();
  assert.equal(w.location.hash, "#/movies");
  w.eval(BACK_SCRIPT);
  await tick();
  await tick();
  assert.equal(w.location.hash, "#/home");
  assert.equal(JSON.parse(messages.at(-1)!).canBack, false);
  dom.window.close();
});

test("native shell suppresses mobile web tabs even after login unhides them", () => {
  const { dom, w } = page();
  const tabbar = w.document.getElementById("tabbar")!;
  // Reproduce the mobile layout before injection, including its reserved gap.
  const responsive = w.document.createElement("style");
  responsive.textContent =
    "#tabbar {display:flex} #main {padding-bottom:64px} .toasts {bottom:76px}";
  w.document.head.append(responsive);
  tabbar.hidden = false;
  assert.equal(w.getComputedStyle(tabbar).display, "none");
  assert.equal(
    w.getComputedStyle(w.document.getElementById("main")!).paddingBottom,
    "16px",
  );
  dom.window.close();
});

test("reload cannot interrupt a dialog, but failed-page recovery remains possible", () => {
  assert.equal(canReload(false, false), true);
  assert.equal(canReload(true, false), false);
  assert.equal(canReload(true, true), true);
  assert.equal(canReload(false, true), true);
});

test("native menu cleanup does not inject CSP-blocked style text and preserves account actions", () => {
  const { dom, w } = page();
  assert.equal(w.document.getElementById("clear-view-native-style"), null);
  for (const selector of [
    "#tabbar",
    "#appbar .primary-nav",
    '#account-menu a[href="#/downloads"]',
    "#account-menu .menu-status",
  ]) {
    const element = w.document.querySelector(selector) as HTMLElement;
    element.hidden = false;
    assert.equal(element.style.getPropertyPriority("display"), "important");
    assert.equal(w.getComputedStyle(element).display, "none", selector);
  }
  assert.notEqual(
    w.getComputedStyle(w.document.getElementById("global-search")!).display,
    "none",
  );
  for (const selector of [
    '#account-menu a[href="#/connections"]',
    '#account-menu a[href="#/system"]',
    "#logout-btn",
  ]) {
    // The site itself shows Connections to the administrator only (data-admin hidden).
    const element = w.document.querySelector(selector) as HTMLElement;
    element.hidden = false;
    assert.notEqual(w.getComputedStyle(element).display, "none", selector);
  }
  dom.window.close();
});

test("external back and forward reconcile history without creating phantom entries", async () => {
  const { dom, w, messages } = page();
  w.eval(routeScript("movies", ORIGIN));
  await tick();
  w.history.back();
  await tick();
  await tick();
  assert.equal(w.location.hash, "#/home");
  assert.equal(JSON.parse(messages.at(-1)!).canBack, false);
  w.history.forward();
  await tick();
  await tick();
  assert.equal(w.location.hash, "#/movies");
  assert.equal(JSON.parse(messages.at(-1)!).canBack, true);
  w.eval(BACK_SCRIPT);
  await tick();
  await tick();
  w.eval(routeScript("library", ORIGIN));
  await tick();
  w.eval(BACK_SCRIPT);
  await tick();
  await tick();
  assert.equal(w.location.hash, "#/home");
  assert.equal(JSON.parse(messages.at(-1)!).canBack, false);
  dom.window.close();
});

test("native category switching retains encoded search text, other sections clear it", async () => {
  const q = 'Dune & "space"';
  const { dom, w } = page(ORIGIN + "/#/movies?q=" + encodeURIComponent(q));
  w.eval(routeScript("series", ORIGIN));
  await tick();
  assert.equal(w.location.hash.split("?")[0], "#/series");
  assert.equal(new URLSearchParams(w.location.hash.split("?")[1]).get("q"), q);
  w.eval(routeScript("movies", ORIGIN));
  await tick();
  assert.equal(new URLSearchParams(w.location.hash.split("?")[1]).get("q"), q);
  w.eval(routeScript("library", ORIGIN));
  await tick();
  assert.equal(w.location.hash, "#/library");
  dom.window.close();
});

// README "Main by default; Beta for checks we ask for". A fake of App.tsx's file-backed store:
// `disk` outlives a store, as the documents folder outlives an app restart.
function fileStore(disk: { text: string | null }, fail = false): ChoiceStore {
  return {
    read() {
      if (fail) throw new Error("unreadable");
      return disk.text;
    },
    write(value: string) {
      if (fail) throw new Error("unwritable");
      disk.text = value;
    },
  };
}
test("the shell opens Main by default, and on a missing or damaged choice", () => {
  assert.equal(DEFAULT_SERVER, "main");
  assert.equal(
    SERVERS.main,
    "https://nas.example.ts.net:8451",
  );
  assert.equal(
    SERVERS.beta,
    "https://nas.example.ts.net:21339",
  );
  assert.equal(loadServer(fileStore({ text: null })), "main");
  for (const text of ["", "test", "BETA", '"beta"', SERVERS.beta])
    assert.equal(loadServer(fileStore({ text })), "main", text);
  assert.equal(loadServer(fileStore({ text: "beta" }, true)), "main");
});
test("a saved choice of Beta survives a restart, and so does switching back", () => {
  const disk = { text: null as string | null };
  saveServer(fileStore(disk), "beta");
  assert.equal(loadServer(fileStore(disk)), "beta"); // a new store: the app restarted
  assert.equal(loadServer(fileStore({ text: "beta\n" })), "beta");
  saveServer(fileStore(disk), "main");
  assert.equal(loadServer(fileStore(disk)), "main");
  assert.doesNotThrow(() => saveServer(fileStore(disk, true), "beta"));
});
test("only Beta is labelled in the shell; Main shows no label", () => {
  assert.equal(serverBadge("beta"), "Beta");
  assert.equal(serverBadge("main"), null);
});
test("link classification and the origin guard follow the chosen server; the other one is external", () => {
  const good = JSON.stringify({
    type: "state",
    route: "home",
    canBack: false,
    modal: false,
    authenticated: true,
  });
  for (const [chosen, other] of [
    [SERVERS.beta, SERVERS.main],
    [SERVERS.main, SERVERS.beta],
  ] as const) {
    assert.equal(navigationPolicy(chosen + "/#/library", chosen), "internal");
    assert.equal(navigationPolicy(other + "/#/library", chosen), "external");
    assert.equal(navigationPolicy(other + "/api/media/1", chosen), "external");
    assert.equal(trustedPage(chosen + "/", chosen), true);
    assert.equal(trustedPage(other + "/", chosen), false);
    assert.ok(parseState(good, chosen + "/", chosen));
    assert.equal(parseState(good, other + "/", chosen), null);
  }
});
test("the bridge and the injected navigate/back scripts act only on the chosen server", async () => {
  const open = (url: string, bridge: string) => {
    const dom = new JSDOM(fixture, { url, runScripts: "outside-only" });
    const messages: string[] = [];
    Object.assign(dom.window, {
      ReactNativeWebView: { postMessage: (d: string) => messages.push(d) },
    });
    dom.window.eval(bridge);
    return { dom, messages, w: dom.window };
  };
  // A bridge built for one server stays silent on the other.
  for (const [chosen, other] of [
    [SERVERS.beta, SERVERS.main],
    [SERVERS.main, SERVERS.beta],
  ] as const) {
    const wrong = open(other + "/#/home", bridgeScript(chosen));
    assert.equal(wrong.messages.length, 0);
    assert.equal((wrong.w as any).__clearView, undefined);
    wrong.dom.window.close();
  }
  // On Beta's page with Beta's bridge (the owner switched), Main's scripts do nothing; Beta's own do.
  const { dom, w, messages } = open(
    SERVERS.beta + "/#/home",
    bridgeScript(SERVERS.beta),
  );
  assert.ok(messages.length > 0);
  w.eval(routeScript("library", SERVERS.main));
  await tick();
  assert.equal(w.location.hash, "#/home");
  w.eval(routeScript("library", SERVERS.beta));
  await tick();
  assert.equal(w.location.hash, "#/library");
  w.eval(backScript(SERVERS.main));
  await tick();
  await tick();
  assert.equal(w.location.hash, "#/library");
  w.eval(backScript(SERVERS.beta));
  await tick();
  await tick();
  assert.equal(w.location.hash, "#/home");
  dom.window.close();
});
test("when beta doesn't answer, the page says so in one sentence with one way out", () => {
  assert.deepEqual(unreachable("beta"), {
    title: "Beta isn’t answering.",
    text: null,
    action: "Open Main",
    switchTo: "main",
  });
  const main = unreachable("main");
  assert.equal(main.switchTo, null);
  assert.equal(main.action, "Try again");
});
