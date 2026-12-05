import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { JSDOM } from "jsdom";
import {
  backScript,
  canReload,
  Origin,
  ROUTES,
  navigationPolicy,
  parseServersAsk,
  parseState,
  routeScript,
  trailerFrame,
  trustedPage,
  unreachable,
} from "../src/navigation";
import { bridgeScript } from "../src/bridge";
// Day 31: no server is written into the app (src/servers.ts); these stand for two saved servers.
const ORIGIN: Origin = "https://clearstream.example:8451";
const OTHER: Origin = "https://clearstream.example:21339";
const BRIDGE = bridgeScript(ORIGIN);
const BACK_SCRIPT = backScript(ORIGIN);
const fixture = readFileSync(
  process.env.CLEARVIEW_SITE_HTML ??
    new URL("../../app/static/index.html", import.meta.url),
  "utf8",
);
const tick = () => new Promise((resolve) => setTimeout(resolve, 30));
function page(url = ORIGIN + "/#/home", bridge = BRIDGE) {
  const dom = new JSDOM(fixture, { url, runScripts: "outside-only" });
  const messages: string[] = [];
  Object.assign(dom.window, {
    ReactNativeWebView: { postMessage: (data: string) => messages.push(data) },
  });
  dom.window.eval(bridge);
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
    navigationPolicy("https://clearstream.example:8452/", ORIGIN),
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
    "https://clearstream.example/",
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
  // Day 31: the bridge is built for the server the person saved, any origin; never for anything that isn't one.
  for (const bad of [
    'https://x.example/";alert(1)//',
    "javascript:alert(1)",
    "https://user:pw@x.example",
    "https://x.example/path",
    "",
  ])
    assert.throws(() => bridgeScript(bad as never), bad);
  assert.doesNotThrow(() => bridgeScript(OTHER));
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

test("guard: the page is the site's own mobile web UI; the bridge hides only the web dock (day 31: the injected 11-15 rules drifted from the web)", () => {
  const { dom, w } = page();
  const tabbar = w.document.getElementById("tabbar")!;
  // The mobile layout the site gives, including the room it reserves for its dock.
  const responsive = w.document.createElement("style");
  responsive.textContent =
    "#tabbar {display:grid} #main {padding-bottom:72px} .toasts {bottom:84px}"; // 3 rules
  w.document.head.append(responsive);
  tabbar.hidden = false;
  assert.equal(w.getComputedStyle(tabbar).display, "none");
  assert.equal(tabbar.style.getPropertyPriority("display"), "important");
  // Nothing else is restyled: the main padding, toasts, search, header and hero are the site's.
  assert.equal(
    w.getComputedStyle(w.document.getElementById("main")!).paddingBottom,
    "72px",
  );
  assert.equal(
    w.getComputedStyle(w.document.querySelector(".toasts")!).bottom,
    "84px",
  );
  const styled = [...w.document.querySelectorAll("[style]")].map((e) => e.id);
  assert.deepEqual(styled, ["tabbar"]);
  assert.equal(w.document.documentElement.style.length, 0);
  // No stylesheet gains a rule: the CSSOM-inserted MOBILE_RULES are gone for good.
  const rules = (d: Document) =>
    [...d.styleSheets].reduce((n, sheet) => n + sheet.cssRules.length, 0);
  const plain = new JSDOM(fixture, { url: ORIGIN + "/#/home" }).window.document;
  assert.equal(rules(w.document), rules(plain) + 3); // the three this test added itself
  dom.window.close();
});

test("reload cannot interrupt a dialog, but failed-page recovery remains possible", () => {
  assert.equal(canReload(false, false), true);
  assert.equal(canReload(true, false), false);
  assert.equal(canReload(true, true), true);
  assert.equal(canReload(false, true), true);
});

test("the account menu keeps every item the web has (Downloads, status, Settings, Sign out) and gains Servers", () => {
  const { dom, w, messages } = page();
  for (const selector of [
    "#appbar .primary-nav",
    '#account-menu a[href="#/downloads"]',
    "#account-menu .menu-status",
    '#appbar .appbar-actions > a[data-nav="downloads"]',
    '#account-menu a[href="#/connections"]',
    '#account-menu a[href="#/system"]',
    "#logout-btn",
  ]) {
    const element = w.document.querySelector(selector) as HTMLElement;
    assert.ok(element, selector);
    assert.equal(element.style.display, "", selector); // the bridge never touches it
  }
  const item = w.document.getElementById("menu-servers") as HTMLElement;
  assert.equal(item.className, "menu-item");
  assert.equal(item.textContent, "Servers");
  assert.equal(item.nextElementSibling?.id, "logout-btn");
  // It asks the shell for its servers sheet, and the shell hears only that.
  (w.document.getElementById("account-menu") as any).hidePopover = () => {};
  item.click();
  assert.equal(parseServersAsk(messages.at(-1)!, ORIGIN + "/", ORIGIN), true);
  for (const url of ["https://evil.example/", ORIGIN + "/static/app.js"])
    assert.equal(parseServersAsk(messages.at(-1)!, url, ORIGIN), false);
  for (const data of ["{", "null", '{"type":"state"}', "x".repeat(65)])
    assert.equal(parseServersAsk(data, ORIGIN + "/", ORIGIN), false, data);
  // A second server is named, so a beta is never mistaken for the main one; the text is text, never markup.
  const named = page(
    ORIGIN + "/#/home",
    bridgeScript(ORIGIN, 0, "<b>Beta</b>"),
  );
  assert.equal(
    named.w.document.getElementById("menu-servers")!.textContent,
    "Servers · <b>Beta</b>",
  );
  assert.equal(named.w.document.querySelectorAll("#menu-servers b").length, 0);
  // The label follows the saved servers without a reload; only text, and only of a sane length.
  const live = (named.w as any).__clearView.servers;
  live("Servers");
  assert.equal(
    named.w.document.getElementById("menu-servers")!.textContent,
    "Servers",
  );
  live("Servers · <i>Two</i>");
  assert.equal(named.w.document.querySelectorAll("#menu-servers i").length, 0);
  live("x".repeat(64));
  live({ evil: 1 });
  assert.equal(
    named.w.document.getElementById("menu-servers")!.textContent,
    "Servers · <i>Two</i>",
  );
  named.dom.window.close();
  dom.window.close();
});

test("the page is told the phone's bottom inset and adds only what its own env() lacks to the dock's room", () => {
  const { dom, w } = page();
  const root = w.document.documentElement;
  const sheet = w.document.createElement("style");
  sheet.textContent = ":root {--tabbar-h:72px}";
  w.document.head.append(sheet);
  Object.assign(w, {
    matchMedia: (q: string) => ({ matches: q.includes("767px") }),
  });
  // jsdom has no safe-area env(): the probe reads 0, so the whole native inset is missing.
  (w as any).__clearView.inset(34);
  assert.equal(root.style.getPropertyValue("--tabbar-h"), "calc(72px + 34px)");
  (w as any).__clearView.inset(0);
  assert.equal(root.style.getPropertyValue("--tabbar-h"), "");
  // Wider than a phone (an iPad): the site shows its header nav, no dock, and the room stays the site's.
  Object.assign(w, { matchMedia: () => ({ matches: false }) });
  (w as any).__clearView.inset(34);
  assert.equal(root.style.getPropertyValue("--tabbar-h"), "");
  for (const bad of [NaN, -5, 500, "34px"]) (w as any).__clearView.inset(bad);
  assert.equal(root.style.getPropertyValue("--tabbar-h"), "");
  assert.equal(w.document.querySelectorAll("body > div[style]").length, 0); // the probe leaves nothing
  dom.window.close();
});

test("the state tells the shell when the account menu covers the dock", async () => {
  const { dom, w, messages } = page();
  const menu = w.document.getElementById("account-menu")!;
  assert.equal(JSON.parse(messages.at(-1)!).menu, false);
  // jsdom has no :popover-open; a document that has it answers for the open menu.
  const query = w.document.querySelector.bind(w.document);
  (w.document as any).querySelector = (q: string) =>
    q === "[popover]:popover-open" ? menu : query(q);
  menu.dispatchEvent(new w.Event("toggle"));
  w.document.dispatchEvent(new w.Event("toggle"));
  await tick();
  assert.equal(parseState(messages.at(-1)!, ORIGIN + "/", ORIGIN)!.menu, true);
  dom.window.close();
});

test("the state says when the site's sign-in form is on show, and not while the session check runs", async () => {
  const { dom, w, messages } = page();
  const seen = () => parseState(messages.at(-1)!, ORIGIN + "/", ORIGIN)!;
  assert.equal(seen().signIn, false); // both forms hidden: the check is still running
  w.document.getElementById("view-login")!.hidden = false;
  await tick();
  assert.equal(seen().signIn, true);
  w.document.getElementById("view-login")!.hidden = true;
  w.document.getElementById("view-setup")!.hidden = false; // the first-run form counts too
  await tick();
  assert.equal(seen().signIn, true);
  assert.equal(
    parseState(
      JSON.stringify({ ...JSON.parse(messages.at(-1)!), signIn: "yes" }),
      ORIGIN + "/",
      ORIGIN,
    ),
    null,
  );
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

test("link classification and the origin guard follow the chosen server; the other one is external", () => {
  const good = JSON.stringify({
    type: "state",
    route: "home",
    canBack: false,
    modal: false,
    authenticated: true,
  });
  for (const [chosen, other] of [
    [OTHER, ORIGIN],
    [ORIGIN, OTHER],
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
    [OTHER, ORIGIN],
    [ORIGIN, OTHER],
  ] as const) {
    const wrong = open(other + "/#/home", bridgeScript(chosen));
    assert.equal(wrong.messages.length, 0);
    assert.equal((wrong.w as any).__clearView, undefined);
    wrong.dom.window.close();
  }
  // On Beta's page with Beta's bridge (the owner switched), Main's scripts do nothing; Beta's own do.
  const { dom, w, messages } = open(OTHER + "/#/home", bridgeScript(OTHER));
  assert.ok(messages.length > 0);
  w.eval(routeScript("library", ORIGIN));
  await tick();
  assert.equal(w.location.hash, "#/home");
  w.eval(routeScript("library", OTHER));
  await tick();
  assert.equal(w.location.hash, "#/library");
  w.eval(backScript(ORIGIN));
  await tick();
  await tick();
  assert.equal(w.location.hash, "#/library");
  w.eval(backScript(OTHER));
  await tick();
  await tick();
  assert.equal(w.location.hash, "#/home");
  dom.window.close();
});
test("a server that doesn't answer is named, with Try again, and the other saved server if there is one", () => {
  const main = { name: "Home", origin: ORIGIN },
    beta = { name: "Beta", origin: OTHER };
  assert.deepEqual(unreachable(beta, main), {
    title: "Can’t reach Beta",
    text: "Check that Tailscale is connected (if you use it) and the server is on, then try again.",
    action: "Try again",
    switchTo: main,
  });
  assert.equal(unreachable(main, null).switchTo, null);
});
