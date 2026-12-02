// The app-shell service worker (day 17; docs/FRONTEND-PERFORMANCE.md "Day 17: the iPhone app's return").
// iOS ends a Home Screen web app soon after it leaves the screen, and every return was a cold start over the network:
// about 2 s of black, then a grey skeleton (the owner's recording, 2026-11-24). This worker keeps the shell (index.html,
// the stylesheets, boot.js, app.js, the Latin font) of one build in Cache Storage, so a return paints at once.
//
// This file is a template: app/main.py serves it at /sw.js (scope "/") with this build's id and URLs filled in
// (app/assets.py ShellWorker), so every deploy is a different worker and the browser's own update check finds it.
// app.js registers it only in the Home Screen app (registerShellWorker).
//
// Rules (tests/d17_relaunch.cjs):
// - Only GET requests to this origin for the page "/" and for this build's versioned /static files (exact "?v=" URL).
//   Everything else (/api, media, HLS, the TV app, thumbnails, other builds' files) never reaches the cache: the
//   worker doesn't answer it and the browser fetches it as if there were no worker. Nothing signed-in is stored: the
//   shell is the same file for everyone.
// - The page: the cached shell, unless the network says within FRESH_WAIT_MS that a newer build is live (its ETag
//   names another build); then that answer is used, so a deploy reaches the next launch on a good link. A slow, failed
//   or error answer never replaces the cached shell. A newer build also asks the browser to install its worker.
//   On a slow link (a relayed tailnet often takes longer than FRESH_WAIT_MS) that launch runs the stored build and
//   the new one arrives a launch later. A same-build answer whose CSP differs (a source added, then a restart) replaces
//   the stored page, so its headers are current from the next launch (day 17 review fixes).
// - A file: the cache, else the network (stored once fetched, only when the server sent the version asked for: it
//   answers every "?v=" with its current file, which after a deploy is another build's).
// - Install fetches the first screen's files first and stores nothing unless every one came back and is this build
//   (the page's ETag, each file's version), so a half-stored shell never exists; a failed install leaves the previous
//   worker (or none) in charge. Then it keeps this build's other files too (hls.js, the rarer fonts; one that fails
//   is fetched when first used), so a page of this build never has to ask the network for one after a newer build is
//   live. A file an older build's cache holds under the same URL is copied from there, not fetched.
// - A new worker waits (no skipWaiting) until no page of the old build is open, as the browser does by default: the
//   old page keeps its worker and every file of its build, never a mix of two builds (day 17 review fixes). On the
//   iPhone that is the next launch after iOS ended the app. Activating drops older builds' caches.
// - A rollback past day 17 (docs/FRONTEND-PERFORMANCE.md "Rollback"): that server has no /sw.js, and a failed update
//   check leaves this worker installed for good, replaying this build against the older server. So when "/" names
//   another build and the update fails, the worker asks for /sw.js itself; a 404 or 410 means no successor exists:
//   it unregisters, deletes the shell caches (never the greedy feed's "clearstream-frag:" ones) and stops answering,
//   so the page and its files come from the network. A network error proves nothing: it keeps serving.
const BUILD = "__BUILD__";
const PRECACHE = [/*__PRECACHE__*/];
const ASSETS = [/*__ASSETS__*/];
const PREFIX = "clearstream-shell-";
const CACHE = PREFIX + BUILD;
const FRESH_WAIT_MS = 200;
let retired = false; // unregistered after a rollback: answer nothing, store nothing

// The update after "/" named another build failed. A server with no /sw.js (before day 17) has no successor to
// install: take this worker and its shells away. Any other answer (or none) leaves it in charge.
async function retireIfOrphaned() {
  const answer = await fetch("/sw.js", { credentials: "same-origin", cache: "no-store" }).catch(() => null);
  if (answer?.status !== 404 && answer?.status !== 410) return false;
  retired = true;
  await self.registration.unregister().catch(() => {});
  const names = await caches.keys().catch(() => []);
  await Promise.all(names.filter((name) => name.startsWith(PREFIX)).map((name) => caches.delete(name).catch(() => {})));
  return true;
}

// Which rule a request falls under: "shell", "asset" or null (not this worker's).
function shellRoute(request, origin = self.location.origin) {
  if (request.method !== "GET") return null;
  let url;
  try {
    url = new URL(request.url);
  } catch {
    return null;
  }
  if (url.origin !== origin) return null;
  if (request.mode === "navigate") return url.pathname === "/" ? "shell" : null;
  return ASSETS.includes(url.pathname + url.search) ? "asset" : null;
}
// The build an answer for "/" belongs to: its ETag without the encoding ("<build>-br", "<build>-gzip", "<build>").
function buildOf(response) {
  return (response?.headers.get("ETag") || "").replace(/^W\//, "").replace(/"/g, "").replace(/-(br|gzip)$/, "");
}
const usable = (response) => !!response && response.ok && !response.redirected && response.type !== "opaque";
// True when a file's answer is the version its "?v=" asked for (app/assets.py: the ETag is "<version>[-br|-gzip]").
const isVersion = (response, url) => buildOf(response) === new URL(url, self.location.origin).searchParams.get("v");
// An older build's stored copy of a file (the "?v=" URL names its content, so the same URL is the same file).
async function olderCopy(url) {
  for (const name of await caches.keys()) {
    if (!name.startsWith(PREFIX) || name === CACHE) continue;
    const hit = await (await caches.open(name)).match(url, { ignoreVary: true });
    if (hit) return hit;
  }
  return null;
}

self.addEventListener("install", (event) => {
  event.waitUntil((async () => {
    const answers = await Promise.all(PRECACHE.map(async (path) => {
      const response = (path !== "/" && (await olderCopy(path))) ||
        (await fetch(path, { credentials: "same-origin", cache: path === "/" ? "no-cache" : "default" }));
      if (!usable(response)) throw new Error(`shell: ${path} answered ${response.status}`);
      if (path === "/" && buildOf(response) !== BUILD) throw new Error(`shell: "/" is build ${buildOf(response)}`);
      if (path !== "/" && !isVersion(response, path)) throw new Error(`shell: ${path} is version ${buildOf(response)}`);
      return [path, response];
    }));
    const cache = await caches.open(CACHE);
    await Promise.all(answers.map(([path, response]) => cache.put(path, response)));
    await Promise.all(ASSETS.filter((url) => !PRECACHE.includes(url)).map(async (url) => {
      try {
        const response = (await olderCopy(url)) || (await fetch(url, { credentials: "same-origin" }));
        if (usable(response) && isVersion(response, url)) await cache.put(url, response);
      } catch { /* fetched when first used */ }
    }));
  })());
});

self.addEventListener("activate", (event) => {
  event.waitUntil(caches.keys().then((names) =>
    Promise.all(names.filter((name) => name.startsWith(PREFIX) && name !== CACHE).map((name) => caches.delete(name)))));
});

self.addEventListener("fetch", (event) => {
  if (retired) return;
  const route = shellRoute(event.request);
  if (route === "shell") event.respondWith(shell(event));
  else if (route === "asset") event.respondWith(asset(event));
});

async function shell(event) {
  const cache = await caches.open(CACHE).catch(() => null);
  const cached = await cache?.match("/", { ignoreVary: true }).catch(() => null);
  if (!cached) return fetch(event.request);
  const fresh = fetch("/", { credentials: "same-origin", cache: "no-cache" })
    .then((response) => (usable(response) && buildOf(response) ? response : null), () => null);
  event.waitUntil(fresh.then((response) => {
    if (response && buildOf(response) !== BUILD) return self.registration.update().catch(() => retireIfOrphaned());
    // The same build, under a policy the stored page doesn't carry (the CSP's image hosts follow the enabled sources
    // and are fixed when the server starts): store this answer, so the next launch replays current headers.
    const policy = (r) => r?.headers.get("Content-Security-Policy") || "";
    if (response && policy(response) !== policy(cached)) return cache.put("/", response).catch(() => {});
  }));
  const quick = await Promise.race([fresh, new Promise((resolve) => setTimeout(resolve, FRESH_WAIT_MS, null))]);
  return quick && buildOf(quick) !== BUILD ? quick : cached;
}

async function asset(event) {
  const cache = await caches.open(CACHE).catch(() => null);
  const cached = await cache?.match(event.request, { ignoreVary: true }).catch(() => null);
  if (cached) return cached;
  const response = await fetch(event.request);
  if (cache && usable(response) && isVersion(response, event.request.url)) event.waitUntil(cache.put(event.request, response.clone()).catch(() => {}));
  return response;
}
