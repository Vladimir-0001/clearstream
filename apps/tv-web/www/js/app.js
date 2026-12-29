// Clearstream TV: the 10-foot app for LG webOS, Samsung Tizen and other TV browsers.
// Served from the Clearstream server's own origin (/tv/), so the session cookie, the CSRF header and the
// HLS playback tokens work exactly as in the web app. Plain ES2016 for Chromium 53 (see README).
(function () {
  "use strict";
  const CS = window.CS;
  const VERSION = "0.1.0";
  const app = document.getElementById("app");
  const params = {};
  for (const pair of location.search.slice(1).split("&")) {
    const [name, ...value] = pair.split("=");
    params[decodeURIComponent(name)] = decodeURIComponent(value.join("="));
  }
  const platform = params.launcher || CS.platformOf(navigator.userAgent, window);
  const LS = "cs-tv:";

  function lsGet(key, fallback) {
    try {
      const v = localStorage.getItem(LS + key);
      return v == null ? fallback : v;
    } catch (e) { return fallback; }
  }
  function lsJson(key) {
    try { return JSON.parse(lsGet(key, "null")); } catch (e) { return null; }
  }
  function lsSet(key, value) {
    try { if (value == null) localStorage.removeItem(LS + key); else localStorage.setItem(LS + key, value); return true; } catch (e) { /* optional */ }
  }
  // #185: this TV's own viewer id (X-Clearstream-Client-Id on its /hls starts), so its next Play ends a stream it left
  // running (a crash, a pulled plug) at once, for any film, instead of the server's 75 s idle limit
  // (transcode.is_ghost). Random, per TV and never per person: a switch of profile keeps it. Kept in localStorage; when
  // storage is blocked, one for this page's lifetime. Two TVs of one account have two ids, so neither stops the other.
  let deviceId = "";
  function newClientId() {
    const c = window.crypto;
    if (c && c.getRandomValues) {
      try {
        const b = c.getRandomValues(new Uint8Array(16));
        let hex = "tv-";
        for (let i = 0; i < b.length; i++) hex += (b[i] < 16 ? "0" : "") + b[i].toString(16);
        return hex;
      } catch (e) { /* the fallback below */ }
    }
    let r = "tv-";
    while (r.length < 35) r += Math.floor(Math.random() * 36).toString(36);
    return r;
  }
  function clientId() {
    if (deviceId) return deviceId;
    const kept = lsGet("client-id", "");
    if (/^[A-Za-z0-9_-]{8,64}$/.test(kept)) return (deviceId = kept);
    deviceId = newClientId();
    lsSet("client-id", deviceId);
    return deviceId;
  }
  // #185 r2: each start's number (X-Clearstream-Start), rising per TV: the server refuses a start once a newer one from
  // this TV came in (transcode.fence_start), so film A left with Back while its start was slow can't end film B. The
  // clock's milliseconds, never below the last one sent (kept, so a clock set back still rises).
  let lastStart = 0;
  function nextStart() {
    const kept = Number(lsGet("start-number", "0")) || 0;
    lastStart = Math.max(Date.now(), lastStart + 1, kept + 1);
    lsSet("start-number", String(lastStart));
    return lastStart;
  }
  // Visit this namespace backwards so a caller can remove a matching key.
  function lsSome(prefix, visit) {
    try {
      for (let i = localStorage.length; i--;) {
        const k = localStorage.key(i);
        if (k.startsWith(LS + prefix) && visit(k)) return true;
      }
    } catch (e) { return true; } // cannot rule out a saved Off
  }

  // ---------- DOM helpers (no inline style attributes: the server's CSP forbids them) ----------
  function h(tag, attrs, ...kids) {
    const el = document.createElement(tag);
    const a = typeof attrs === "string" ? { class: attrs } : attrs || {};
    Object.keys(a).forEach((k) => {
      const v = a[k];
      if (v == null || v === false) return;
      if (k === "class") el.className = v;
      else if (k === "css") Object.assign(el.style, v);
      else if (k === "on") Object.keys(v).forEach((ev) => el.addEventListener(ev, v[ev]));
      else el.setAttribute(k, v === true ? "" : v);
    });
    add(el, kids);
    return el;
  }
  const div = h.bind(null, "div"), span = h.bind(null, "span");
  function add(el, child) {
    if (child == null || child === false) return;
    if (Array.isArray(child)) child.forEach((c) => add(el, c));
    else el.appendChild(child.nodeType ? child : document.createTextNode(child));
  }
  function clear(el) {
    el.textContent = "";
    return el;
  }
  function fill(el, ...kids) {
    clear(el);
    add(el, kids);
    return el;
  }
  const SVG = "http://www.w3.org/2000/svg";
  // h() for SVG: every attribute set as given.
  function sv(tag, attrs, ...kids) {
    const el = document.createElementNS(SVG, tag);
    Object.keys(attrs).forEach((k) => el.setAttribute(k, attrs[k]));
    add(el, kids);
    return el;
  }
  function icon(name, cls) {
    const use = sv("use", {});
    use.setAttributeNS("http://www.w3.org/1999/xlink", "xlink:href", "#i-" + name);
    return sv("svg", { class: "ico " + (cls || ""), viewBox: "0 0 24 24" }, use);
  }
  // #335 (docs/notes/tv/335-waits-you-can-see.md): the small moving sign on a wait. It is drawn at once but shows
  // only after 1 s (tv.css .wait), so a quick answer never flashes it, and it goes with whatever holds it. Three dots
  // that pulse by opacity and scale only (cheap on a TV stick); with reduced motion they still change, in steps.
  function waitSign() { return span({ class: "wait", "aria-hidden": "true" }, h("i"), h("i"), h("i")); }
  // #335: the places of cards still on their way (a row's, a grid's): grey cards that pulse after 1 s, never focusable,
  // so a remote can't land on one and nothing it rests on is replaced under it.
  function placeholders(n) {
    const out = [];
    for (let i = 0; i < n; i++) out.push(div({ class: "skel", "aria-hidden": "true" }));
    return out;
  }
  // Day 21 (U21-7): a link as a QR code (CS.qrCode, made on the TV; the link carries a sign-in code, so no outside
  // service draws it). Dark modules on a white card with the four-module quiet zone a phone's camera needs (tv.css .qr).
  function qrImage(text, label) {
    const m = text ? CS.qrCode(text) : null;
    if (!m) return null;
    const n = m.length + 8;
    let d = "";
    m.forEach((row, y) => row.forEach((on, x) => { if (on) d += "M" + (x + 4) + " " + (y + 4) + "h1v1h-1z"; }));
    return sv("svg", { class: "qr", viewBox: "0 0 " + n + " " + n, role: "img", "aria-label": label },
      sv("rect", { class: "qr-card", width: n, height: n }), sv("path", { class: "qr-dots", d }));
  }
  // Day 38 (the owner: the TV talks to the LAN only; docs/ARTWORK.md "Day 38"): a catalog picture is always asked of
  // this server, which serves its WebP or streams the original through; the TV never contacts the picture's own site.
  function art(url, w) {
    return /^https?:/i.test(url || "") ? "/api/entertainment/art?u=" + encodeURIComponent(url) + "&w=" + w : url;
  }
  function img(src, cls, onFail) {
    const el = h("img", { class: cls || "art", alt: "" });
    el.onload = () => el.classList.add("loaded");
    el.onerror = () => { el.classList.add("hidden"); if (onFail) onFail(); };
    if (src) el.src = src;
    return el;
  }

  // ---------- scale to the screen (webOS/Tizen may report 1280x720 or 1920x1080) ----------
  function fit() {
    const s = Math.min(window.innerWidth / 1920, window.innerHeight / 1080) || 1;
    app.style.transform = "scale(" + s + ")";
    app.style.left = Math.max(0, (window.innerWidth - 1920 * s) / 2) + "px";
    app.style.top = Math.max(0, (window.innerHeight - 1080 * s) / 2) + "px";
  }
  window.addEventListener("resize", fit);
  fit();

  // ---------- toast ----------
  let toastEl = null, toastTimer = null;
  function toast(text, error) {
    if (!toastEl) { toastEl = div("toast"); add(app, toastEl); }
    toastEl.textContent = text;
    toastEl.className = "toast show" + (error ? " error" : "");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { toastEl.className = "toast"; }, 3500);
  }

  // The exit message owns only its own toast. A later error or a new film always wins.
  let exitSave = null;
  function clearExitSave() {
    if (!exitSave) return;
    clearTimeout(exitSave.timer);
    if (exitSave.toast === toastTimer) toastEl.className = "toast";
    exitSave = null;
  }
  function exitPending() {
    if (!exitSave) return false;
    if (lsGet(exitSave.key, "") === exitSave.raw) return true;
    clearExitSave();
    return false;
  }
  window.addEventListener("storage", exitPending);

  // ---------- server API ----------
  // Each session reply is a credential version. Keep its token in one place so
  // choosing the current profile and sending a request always use the same one.
  // A token refresh replaces me without ending this viewer's playback generation.
  let username = "", me = {}, sessionGeneration = 0, refreshes = 0;
  // Every identity answer (the start's session, a sign-in, a switch, a code sign-in) comes through here. Day 30
  // (clearstream-nas/docs/UI.md "Day 30: the TV catches up"): it carries the account's subtitle look ("l-box", put on
  // <html data-sub> as the web does; tv.css sizes and backs the words by it) and its picture, which this TV keeps by
  // name for Who's watching. The web's rule (SECURITY.md): never another account's pick from the NAS, only what this
  // screen last saw.
  // The desk's review: signed out, nothing of the last person stays on screen (their look, their answer).
  function forgetAccount() {
    newSession();
    me = {};
    username = "";
    document.documentElement.setAttribute("data-sub", "");
    redrawMe(); // #338
  }
  // Day 41 round 2: whose rows this TV holds (Home's, the library, the point just watched). A sign-in as anyone else
  // forgets them first (forgetPerson); the sign-in form after a session ended went straight to account() and showed
  // the last person's Continue row and My List to the next one while the server answered 429.
  let heldFor = "";
  function account(s) {
    if (heldFor && s.username !== heldFor) forgetPerson();
    if (s.username !== username || s.csrf_token !== me.csrf_token) newSession(); // #626's rule
    heldFor = s.username;
    me = s;
    username = s.username;
    document.documentElement.setAttribute("data-sub", s.subtitle_look || "");
    if (vpn.gen !== sessionGeneration) askVpn();
    lsSet("pic:" + username, s.avatar);
    redrawMe(); // #338: the row's picture is this person's
  }
  // Round 5 (docs/STREAMING.md "Day 41: round 5"): one session generation, #626's sessionGeneration, started anew by a
  // sign-in as someone else or with a new CSRF token (account) and by every sign-out (forgetAccount). A request belongs
  // to the one it was asked in (`opts.gen`: a queued write's, a press's). Asked or answered in another, it never
  // settles, its failures too: nothing of the last person is drawn or followed up, no write goes out with the next
  // one's token, and a late 401 never ends the next session. What waited on the last one starts again empty, its busy
  // flags too (round 6: a pick held across the 401 never answers, so Who's watching takes the next pick), and #626's
  // exit notice goes (clearExitSave).
  function newSession() {
    sessionGeneration = ++refreshes;
    clearExitSave();
    lib.loading = who.asking = screens.title.gp = screens.title.queued = screens.whos.picking = screens.whoskey.busy = null;
  }
  const never = () => new Promise(() => {});
  // Batch 7: this page numbers its subtitle picks, a Get press too, under a random name; the NAS keeps each screen's
  // newest, so a press still finding never overwrites an Off picked after it. No clock is read.
  const SCREEN = (Math.random().toString(36).slice(2) + Math.random().toString(36).slice(2) + "00000000").slice(0, 16);
  let subPicks = 0;
  const subOrder = () => ({ screen: SCREEN, pick: ++subPicks });
  // Whether nothing here can be fetched, as no VPN was ever set up (docs/NEWCOMER-TEST.md, finding 3): then no Get & play
  // is offered or warmed. Asked once as a person signs in, never waited for; a title page asks again while it is so (the
  // buttons come back once a VPN is there) and at most every 10 minutes otherwise. No answer, or an older server: as before.
  // `ok` is when the server last answered (#96's card asks again when it never has, or not in 10 minutes).
  const vpn = { off: false, at: 0, ok: 0, gen: -1 };
  // Bugfinder #326 (docs/TV-LAB.md "#326: a file that's gone isn't the next one you have"): the files the server said
  // are gone (404 "File is missing" on a title page's warm or the player's start), by media id, with when. A show's page
  // leaves them out (CS.withoutGone) for half an hour, then trusts the library's list again (a fresh copy may be back).
  const goneFiles = new Map(), GONE_MS = 30 * 60000;
  function isGone(id) {
    const at = goneFiles.get(id);
    if (at != null && Date.now() - at < GONE_MS) return true;
    goneFiles.delete(id);
    return false;
  }
  // A show's files as its page offers them: with the point just watched (day 41) and without the gone ones (#326).
  function pageGroup(g) {
    const out = CS.withLeft(g, CS.leftFresh(player.left, username));
    return out && out.kind === "series" ? CS.withoutGone(out, isGone) : out;
  }
  function askVpn() {
    if (vpn.gen !== sessionGeneration) { vpn.off = false; vpn.ok = 0; }
    vpn.gen = sessionGeneration;
    vpn.at = Date.now();
    return api("/api/system/status").then((r) => {
      vpn.ok = Date.now();
      const off = !!(r && r.no_vpn), page = screens.title;
      if (off === vpn.off) return;
      vpn.off = off;
      if (off) warm.leave();
      if (currentScreen() === page && page.ready && !page.gp) page.render();
    }).catch(() => null);
  }
  // Round 9 (WEB-UX.md): token refreshes can overlap and answer in either order. One counter numbers every refresh
  // and every new session generation (account, forgetAccount), so a refresh may install its answer only while it is
  // the newest of all of them: a later refresh, sign-in, switch or sign-out wins. A refresh keeps the generation.
  // Run it with yield* inside a CS.task. A refused or failed read installs nothing and never rejects. The server
  // sends a username only with a signed-in session and its token (auth.py session_info), so the username match
  // also refuses a signed-out answer.
  function* refreshToken() {
    const n = ++refreshes, s = yield api("/api/auth/session").catch(() => null);
    if (n === refreshes && s && s.username === username && s.csrf_token !== me.csrf_token) me = s;
  }
  // #227: a start's own asks (`opts.start`: the player's start, its `asks`), oldest first, each kept until its whole
  // answer is read or it fails. A library that stops answering mid-start leaves fetch with no answer and no error (a
  // paused server keeps the connection open, before or after the headers), so the start's asks just hang; the player
  // reads how long the oldest of them has waited (waitedFor) and says so instead of a silent spinner. Only the asks a
  // start waits on are passed (round 1 review): an optional one (/display's next episode) held says nothing.
  function waitedFor(start) {
    return start.asks && start.asks.length ? Date.now() - start.asks[0].at : 0;
  }
  function api(path, opts) {
    opts = opts || {};
    const gen = opts.gen || sessionGeneration, ours = (f) => (v) => (gen === sessionGeneration ? f(v) : never());
    if (gen !== sessionGeneration) return never();
    const credential = me, method = opts.method || "GET";
    const headers = { Accept: "application/json" };
    if (method !== "GET") headers["X-CSRF-Token"] = credential.csrf_token || "";
    if (opts.device) { // #185: a stream start says which TV asks, and (r2) its number
      headers["X-Clearstream-Client-Id"] = clientId();
      headers["X-Clearstream-Start"] = String(nextStart());
    }
    let body;
    if (opts.json !== undefined) {
      headers["Content-Type"] = "application/json";
      body = JSON.stringify(opts.json);
    }
    // Day 10: `keepalive` (the park as the TV leaves the app) outlives the page's suspension.
    const answer = fetch(path, { method, headers, body, credentials: "same-origin", keepalive: !!opts.keepalive }).then(ours((res) => {
      // #626: a 401 to a token a refresh has since replaced ends nothing.
      if (res.status === 401 && !opts.noAuthRedirect && credential === me) signedOut();
      if (!res.ok) {
        return res.text().then((text) => {
          let detail = text;
          try { detail = JSON.parse(text).detail || text; } catch (e) { /* plain text */ }
          const e = new Error(typeof detail === "string" ? detail : "Request failed (" + res.status + ")");
          e.status = res.status;
          e.retryAfter = res.headers && res.headers.get ? res.headers.get("Retry-After") : null; // day 12: the start limit's 429
          throw e;
        });
      }
      if (res.status === 204) return null;
      return res.json();
    }), (err) => {
      const e = new Error("Can’t reach the Static server.");
      e.status = 0;
      e.cause = err;
      throw e;
    });
    if (opts.start) {
      const asks = opts.start.asks || (opts.start.asks = []), ask = { at: Date.now() };
      const done = () => { const i = asks.indexOf(ask); if (i >= 0) asks.splice(i, 1); };
      asks.push(ask);
      answer.then(done, done); // #227 round 1: the body read (json/text) or the failure ends it, not the headers
    }
    return answer.then(ours((v) => v), ours((e) => { throw e; }));
  }

  // Device sign-in asks every 3 s for up to 10 minutes, and "not yet" is the usual answer. The server says it with a
  // 428, which Chromium prints in red ("Failed to load resource … 428") for every poll: about 200 lines per sign-in
  // that bury real errors (round 5b QA). Nothing here logs it; the line is the browser's, so the request asks for the
  // same answer as a 200 {status: "pending"} (`quiet_pending`, docs/WEB-UX.md; the server's poll route has to honour
  // it, until then it ignores the field and keeps answering 428). pollDeviceLogin waits on either.
  function devicePollPost(path, body) {
    return fetch(path, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(Object.assign({ quiet_pending: true }, body)) })
      .then((r) => r.json().catch(() => null).then((b) => ({ status: r.status, body: b })));
  }

  // ---------- focus and spatial navigation ----------
  const nav = {
    layer: null,
    current: null,
    memory: new WeakMap(),
    // Day 42 (#128, apps/tv-web/README.md "Day 42: a late row never moves the remote"): Home's row the focus is in
    // (data-row) and when it came in, counted with the rows' arrivals (seq).
    rowIn: null, rowInAt: 0, seq: 0,
  };
  function visible(el) {
    if (!el || !el.offsetParent) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  }
  function groupOf(el) {
    while (el && el !== nav.layer) {
      if (el.hasAttribute && el.hasAttribute("data-group")) return el;
      el = el.parentNode;
    }
    return null;
  }
  function focusables(root) {
    return Array.from((root || nav.layer || app).querySelectorAll(".f")).filter(visible);
  }
  function focus(el) {
    // A dialog keeps the remote (bugfinder 12-28 and #325; docs/notes/tv/dialog-keeps-the-remote.md): a page that asks
    // for the focus under an open dialog (a late answer redrawing it, a page shown in the same moment as its dialog: Get
    // another copy's rights question) only changes where the dialog's Back returns to. Before, the page took the focus
    // while the dialog kept the keys, and OK pressed the page's Resume under "I have the right: Get & play".
    // A page redrawn empty under it (focus(null)) leaves the dialog's button lit.
    if (modal && (!el || !modal.el.contains(el))) { if (el) modal.prevFocus = el; return; }
    const from = nav.current;
    if (from && from !== el) from.classList.remove("is-focus");
    nav.current = el;
    warm.focused(el); // day 40: a card the focus rests on is warmed
    if (!el) return;
    el.classList.add("is-focus");
    const g = groupOf(el);
    if (g) nav.memory.set(g, el);
    const rowId = g && g.getAttribute("data-row"); // day 42: a redraw's same row (a new element) is no new arrival
    if (rowId && rowId !== nav.rowIn) { nav.rowIn = rowId; nav.rowInAt = ++nav.seq; }
    // Containers that scroll (rails, row stacks, pages) follow the focus.
    let node = el;
    while (node && node !== app) {
      if (node._follow) node._follow(el);
      node = node.parentNode;
    }
    if (el._onfocus) el._onfocus(from); // `from`: where the focus was (Cancel's hold, #380 r1)
  }
  // #300 r2: a focusable can ask to hear that a press moved the focus off it (`_off`: Home's Undo tile, hiddenTile).
  function move(dir) {
    const cur = nav.current, moved = moveOnce(dir);
    if (cur && cur._off && nav.current !== cur) cur._off();
    return moved;
  }
  function moveOnce(dir) {
    const cur = nav.current;
    if (cur && cur._move && cur._move(dir) === true) return true;
    if (!cur || !nav.layer.contains(cur) || !visible(cur)) {
      focus(focusables()[0] || null);
      return true;
    }
    // Day 26 (F6): Left and Right look only along a row of cards; past its end the focus stays put.
    // Day 39 P0: the player's control row too (data-along). Its gap left the scrub bar nearer to Start over than
    // Subtitles was, so Right went up to it and nothing past the gap could be reached (docs/TV-FINDING-AND-PLAYER.md).
    const row = groupOf(cur), along = (dir === "left" || dir === "right") && row
      && (row.classList.contains("row") || row.hasAttribute("data-along"));
    // Day 42 (#128): Home keeps the focused row at the top, so a row above it is off the screen. One that came after the
    // focus came into this row (a late Continue watching) was never seen: Up passes over it, to where the screen said.
    const unseen = dir === "up" && row && row.getAttribute("data-row") === nav.rowIn
      ? (el) => { const g = groupOf(el); return !!g && g !== row && g._arrived > nav.rowInAt; } : () => false;
    // Day 44: a group can say where a press from inside it goes (`_leave`: true moved, false stays, undefined the usual
    // nearest pick). TV search's keyboard and results do (docs/TV-FINDING-AND-PLAYER.md "Day 44: the keyboard's foot").
    const went = row && row._leave ? row._leave(cur, dir) : undefined;
    if (went !== undefined) return went;
    const cands = focusables(along ? row : null).filter((el) => el !== cur && !unseen(el))
      .map((el) => ({ el, rect: el.getBoundingClientRect() }));
    const pick = CS.pickNext(cur.getBoundingClientRect(), cands, dir);
    if (!pick) return false;
    let target = pick.el;
    // Coming back to a row puts the focus where it was in that row (as TV apps do).
    if (dir === "up" || dir === "down") {
      const g = groupOf(target);
      if (g && g !== row) {
        const remembered = nav.memory.get(g);
        if (remembered && g.contains(remembered) && visible(remembered)) target = remembered;
      }
    }
    focus(target);
    return true;
  }
  function activate(el) {
    if (el && el._activate) el._activate();
  }
  // #335: what a focusable is on its page ("primary", "list", "season 2"), so a redraw can put the focus back on it.
  function keyed(el, k) { el._k = k; return el; }
  function f(el, onActivate) {
    el.classList.add("f");
    if (onActivate) el._activate = onActivate;
    return el;
  }

  // Horizontal rail: focused card at the left edge.
  function makeRail(viewport, rail) {
    rail._follow = (el) => {
      const items = Array.from(rail.children).filter((c) => c.classList.contains("f"));
      const index = items.indexOf(el);
      if (index < 0) return;
      const step = el.offsetWidth + 28;
      const offset = CS.railOffset(index, step, items.length, 1920 - 96 - 96);
      rail.style.transform = "translateX(" + -offset + "px)";
    };
    return viewport;
  }
  // Vertical page: keep the focused element inside the viewport with a margin.
  function makePage(viewport, page, margin = 140) {
    page._y = 0;
    page._follow = (el) => {
      let top = 0, y = page._y; // top: el's offset within the page
      for (let x = el; x && x !== page; x = x.offsetParent) top += x.offsetTop;
      const height = el.offsetHeight, vh = viewport.offsetHeight;
      if (top - y < margin) y = Math.max(0, top - margin);
      else if (top + height - y > vh - margin) y = top + height - vh + margin;
      if (top < vh * 0.6) y = 0;
      page._y = y;
      page.style.transform = "translateY(" + -y + "px)";
    };
  }

  // ---------- screens and history ----------
  // Older TV browsers can block text while fetching a font. Start in the system face,
  // then adopt Inter only at a screen boundary, never during a read.
  let displayReady = false;
  if (document.fonts && document.fonts.load) {
    document.fonts.load("700 1em Inter").then((faces) => {
      displayReady = faces.length > 0;
    }).catch(() => { /* The system font remains available offline. */ });
  }
  const screens = {};
  const stack = [];
  let modal = null;
  const pointerHover = { armed: true, at: null }; // see the mouseover handler (day 10)
  function screen(name, def) {
    def.el = div({ class: "screen " + name });
    add(app, def.el);
    screens[name] = def;
    return def;
  }
  function show(name, p, opts) {
    opts = opts || {};
    const prev = stack[stack.length - 1];
    if (prev) prev.focus = modal ? modal.prevFocus : nav.current; // Back returns to the page's own place, not a dialog's button
    if (opts.replace) stack.pop();
    if (opts.reset) stack.length = 0;
    stack.push({ name, params: p || {}, focus: null });
    pointerHover.armed = false; // the new page's first focus is its own, until the pointer moves (day 10)
    activateScreen(name, p || {}, true);
  }
  function activateScreen(name, p, fresh) {
    const boot = document.getElementById("boot");
    if (boot) boot.parentNode.removeChild(boot);
    // A dialog belongs to the page it opened on: another page closes it (never drawn over a player, with its keys). One
    // the new page opens as it shows (getPlay after show) comes after this.
    if (modal && !screens[name].el.classList.contains("active")) {
      const m = modal;
      modal = null;
      if (m.el.parentNode) m.el.parentNode.removeChild(m.el);
    }
    Object.keys(screens).forEach((k) => {
      const was = screens[k].el.classList.contains("active");
      screens[k].el.classList.toggle("active", k === name);
      if (was && k !== name && screens[k].left) screens[k].left(); // #257: a channel stops the moment it's left
    });
    const s = screens[name];
    if (displayReady) app.classList.add("display-ready");
    nav.layer = s.el;
    warm.screen(name); // day 40: a title page left lets its unpressed warm go
    if (fresh) s.show(p);
  }
  function back() {
    if (stack.length <= 1) {
      confirmExit();
      return;
    }
    const leaving = stack.pop();
    if (screens[leaving.name].hide) screens[leaving.name].hide();
    const entry = stack[stack.length - 1];
    const s = screens[entry.name];
    activateScreen(entry.name, entry.params, false);
    if (s.resume) s.resume(entry.params);
    focus(entry.focus && s.el.contains(entry.focus) && visible(entry.focus) ? entry.focus : focusables(s.el)[0]);
  }
  function currentScreen() {
    const top = stack[stack.length - 1];
    return top ? screens[top.name] : null;
  }

  // ---------- modal dialogs ----------
  // `said`: a second line under the text (day 8: why "Play here instead" didn't work). `onBack`: what Back does after
  // closing it (lost place, README "Unknown place": Back on its card leaves the player, as Close does).
  function openModal(title, text, buttons, said, onBack) {
    closeModal();
    const box = div("box", h("h2", null, title), text ? h("p", null, text) : null,
      said ? h("p", { class: "said", role: "status" }, said) : null);
    const row = div({ class: "t-actions", "data-group": "" });
    buttons.forEach((b) => add(row, f(div({ class: "btn" + (b.primary ? " primary" : "") }, b.label), () => {
      closeModal();
      b.run();
    })));
    add(box, row);
    modal = { el: div("modal", box), prevLayer: nav.layer, prevFocus: nav.current, onBack };
    add(app, modal.el);
    nav.layer = modal.el; // the modal is the layer the keys move in, its first button focused (#325: or its `focus` one)
    const all = focusables(modal.el), first = buttons.findIndex((b) => b.focus);
    focus(all[first >= 0 ? first : 0] || null);
    if (player.active) player.covered(); // Skip Intro hides under the card (docs/SKIP-INTRO.md)
  }
  function closeModal() {
    if (!modal) return;
    const m = modal;
    modal = null;
    m.el.parentNode.removeChild(m.el);
    nav.layer = m.prevLayer;
    focus(m.prevFocus);
    if (player.active) player.covered();
  }
  // Day 26 (apps/android/README.md "Day 26"): the Android TV app is a WebView around this page; its bridge leaves the
  // app and asks for another address (there is no launcher page to go back to).
  const shell = platform === "android" && window.ClearstreamShell ? window.ClearstreamShell : null;
  // Day 38 (apps/android/README.md "Day 38: the native video plane"): what this TV's decoders play in the WebView and
  // in the shell's own player ({web, hw}: the tallest AVC height each hardware-decodes); null on an older APK.
  const planeCaps = (function () {
    try { return shell && shell.planeCaps ? JSON.parse(shell.planeCaps()) : null; } catch (e) { return null; }
  })();
  const planeOn = () => CS.planeWanted(planeCaps, lsGet("plane", "auto"));
  // Day 34 (docs/TV-HOME-SCREENS.md): the shell shows this person's Continue watching on the TV's own home screen. Only
  // when the shell has the calls (an older APK has not), one write when the list changed, and cleared the moment the
  // TV stops being this person's (switch, sign-out, Who's watching?). The row is device-wide (docs/TV-HOME-ROW-PROBES.md).
  const homeRow = {
    last: "",
    publish(rows) {
      if (!shell || typeof shell.publishContinue !== "function" || !username) return;
      const json = CS.watchNextJson(rows);
      if (json === this.last) return;
      this.last = json;
      try { shell.publishContinue(json); } catch (e) { this.last = ""; }
    },
    clear() {
      this.last = "";
      if (!shell || typeof shell.clearContinue !== "function") return;
      try { shell.clearContinue(); } catch (e) { /* the row is the shell's */ }
    },
  };
  // A press on that row opens /tv/?launcher=android&play=ID (or ClearstreamTv.play(ID) when the page is open): it plays
  // when that film is in this person's Continue list, else nothing (Home shows what is there). Dropped after a minute.
  let pendingPlay = CS.playParam(params.play) ? { id: CS.playParam(params.play), at: Date.now() } : null;
  window.ClearstreamTv = {
    play(id) {
      const n = CS.playParam(id);
      if (!n) return false;
      pendingPlay = { id: n, at: Date.now() };
      const top = stack[stack.length - 1];
      if (!username || !top || ["whos", "whosadd", "signin"].indexOf(top.name) >= 0) return true; // the next Home plays it
      if (who.due()) { askWho(); return true; }
      if (player.active) player.close(true);
      show("home", {}, { reset: true });
      return true;
    },
  };
  function confirmExit() {
    const buttons = [{ label: "Exit", primary: true, run: exitApp }];
    // The packaged launcher is the previous page: going back to it offers another server address.
    if (shell) buttons.push({ label: "Change server", run: () => shell.changeServer() });
    else if (params.launcher) buttons.push({ label: "Change server", run: () => history.back() });
    buttons.push({ label: "Cancel", run: () => {} });
    openModal("Exit Static?", "", buttons);
  }
  function exitApp() {
    if (shell) { shell.exit(); return; }
    try {
      if (window.tizen && tizen.application) { tizen.application.getCurrentApplication().exit(); return; }
    } catch (e) { /* not a Tizen app context */ }
    if (platform === "webos" || window.webOSSystem || window.PalmSystem) {
      try { if (window.webOSSystem && webOSSystem.close) webOSSystem.close(); else window.close(); } catch (e) { /* fall through */ }
    }
    // Still here: the launcher (previous page) offers Exit with one press.
    if (params.launcher) { setTimeout(() => history.back(), 300); return; }
    toast("Close this tab to leave Static.");
  }

  // ---------- keys ----------
  document.addEventListener("keydown", (e) => {
    document.body.classList.remove("pointer");
    const a = document.activeElement, typing = !!a && (a.tagName === "INPUT" || a.tagName === "TEXTAREA"); // typing now
    const action = CS.keyAction(e, typing);
    // Day 24 (PLAY-NOW.md "Day 24: a held OK acts once"): a held OK, Back or media key acts once; its repeats pressed
    // Play/Pause 11 times in 1.5 s, and ran a card's OK on into its title's Play.
    keys.repeat = keys.gate.press(action, e.repeat);
    if (keys.repeat && CS.ONCE_KEYS[action]) { e.preventDefault(); return; }
    // Day 20: a TV left longer than CS.WHO_IDLE_MS asks Who's watching? first (never in the player); this key only
    // wakes it, so nothing happens as the person who was watching before.
    if (who.due()) { e.preventDefault(); askWho(); return; }
    who.touch();
    if (typing) {
      if (action === "ok" || action === "back" || action === "up" || action === "down") {
        document.activeElement.blur();
        e.preventDefault();
      }
      return;
    }
    // Day 18 review (PLAY-NOW.md "Day 18 review fixes: apps", item 1): the OK held to open a card's menu keeps
    // repeating; those repeats would press the menu's first button (Resume). They change nothing until OK is let go, or
    // another key shows it was (a lost release costs one press, never a play).
    if (keys.menuPress) {
      if (action === "ok") { e.preventDefault(); return; }
      keys.menuPress = false;
    }
    const s = modal ? null : currentScreen();
    if (!action) {
      if (s && s.onType && e.key && e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey) {
        // TV team December 26: a letter typed on a real keyboard (USB, Bluetooth, a remote's own): this TV has one, so Search stops
        // pointing at the phone. A remote's number keys come as "digit" below and never count.
        if (/[a-z]/i.test(e.key) && lsGet("keyboard", "") !== "1") lsSet("keyboard", "1"); // written once, not on every letter
        s.onType(e.key);
        e.preventDefault();
      }
      return;
    }
    e.preventDefault();
    if (action === "digit" && s && s.onType) { s.onType(String((e.keyCode || e.which) - 48)); return; }
    if (s && s.onKey && s.onKey(action, e) === true) return;
    if (action === "back") {
      if (!modal) back();
      else { const after = modal.onBack; closeModal(); if (after) after(); }
      return;
    }
    if (action === "up" || action === "down" || action === "left" || action === "right") { move(action); return; }
    // Channel up/down page through rows (three rows at a time) on screens with rows or grids.
    if (action === "pageup" || action === "pagedown") { for (let i = 0; i < 3; i++) move(action === "pageup" ? "up" : "down"); return; }
    if (action === "ok") activate(nav.current);
  });
  // Day 18 (clearstream-nas/docs/PLAY-NOW.md "Day 18: apps", item 1): a held OK on a Continue watching card opens its
  // menu (screens.home.onKey); OK then acts on its release instead of its press. Only once this TV has shown that it
  // sends releases (any key's `keyup`): one that sends none, and the first press after the app opens, keep OK acting on
  // the press, as before. `held`: the card an OK is held on, and the timer that opens its menu.
  const TAKE_HOLD_MS = 1500; // #1195 r1: Cancel ignores OK this long after the quicker copy is taken (screens.title.quickBtn)
  const CONTINUE_FOLD_MS = 250; // day 19, apps 2: its last part, the tile narrowing away (foldHidden; tv.css .folding)
  // `menuPress`: the held OK that opened a menu, until its release (keydown above). `gate`: day 24's (CS.PressGate);
  // `repeat`: whether the last keydown was a held key's repeat (the player's seek speeds up on it).
  const keys = { gate: new CS.PressGate(), repeat: false, held: null, menuPress: false };
  document.addEventListener("keyup", (e) => {
    const held = keys.held, action = CS.keyAction(e, false);
    keys.gate.release(action);
    if (action === "ok") keys.menuPress = false;
    if (!held || action !== "ok") return;
    keys.held = null;
    clearTimeout(held.timer);
    if (nav.current === held.el && !modal) activate(held.el); // a short press: what OK always did
  });
  // LG's Magic Remote (and a mouse) point and click.
  // Day 10 (user team, TV title page at 720p): a card clicked with the Magic Remote opened the title page under the
  // still pointer, and the episode card drawn there took the focus (mouseover) from Play, scrolling the show's name off
  // the top. A page opened by show() follows the pointer again only once it has moved.
  app.addEventListener("mousemove", (e) => {
    document.body.classList.add("pointer");
    const at = pointerHover.at;
    if (!at || at.x !== e.clientX || at.y !== e.clientY) pointerHover.armed = true;
    pointerHover.at = { x: e.clientX, y: e.clientY };
  });
  // Day 20 review: a click, a press or the wheel is use too, as a key is (keydown above): after CS.WHO_IDLE_MS it only
  // asks Who's watching?, so a click on a Continue card never plays as the person who was watching before. True: asked.
  function pointerWho() {
    if (who.due()) { askWho(); return true; }
    who.touch();
    return false;
  }
  app.addEventListener("mousedown", (e) => { pointerHover.at = { x: e.clientX, y: e.clientY }; pointerWho(); });
  app.addEventListener("mouseover", (e) => {
    if (!document.body.classList.contains("pointer") || !pointerHover.armed) return;
    let el = e.target;
    while (el && el !== app && !(el.classList && el.classList.contains("f"))) el = el.parentNode;
    if (el && el !== app && nav.layer && nav.layer.contains(el)) focus(el);
  });
  app.addEventListener("click", (e) => {
    if (pointerWho()) return;
    let el = e.target;
    while (el && el !== app && !(el.classList && el.classList.contains("f"))) el = el.parentNode;
    if (el && el !== app && nav.layer && nav.layer.contains(el)) { focus(el); activate(el); }
  });
  app.addEventListener("wheel", (e) => { if (!pointerWho()) move(e.deltaY > 0 ? "down" : "up"); });

  if (window.tizen && tizen.tvinputdevice) {
    CS.TIZEN_KEYS.forEach((k) => { try { tizen.tvinputdevice.registerKey(k); } catch (e) { /* unsupported key */ } });
  }

  // ---------- library and catalog data ----------
  // An answer asked for the person before (the library, Home's rows) is never drawn for the next one (sessionGeneration).
  const lib = { items: [], byTitle: {}, byMedia: {}, loadedAt: 0, loading: null };
  function loadLibrary(force) {
    if (!force && lib.loading) return lib.loading;
    if (!force && Date.now() - lib.loadedAt < 60000) return Promise.resolve(lib);
    const gen = sessionGeneration;
    lib.loading = CS.task(function* () {
      // Page 1 builds the library; the server answers the rest from that build (docs/notes/tv/open-one-build.md),
      // so they are asked together, not one after another.
      const ask = (page) => api("/api/library?page_size=100&page=" + page);
      const first = yield ask(1), items = first.items.slice(), more = [], per = first.items.length;
      const pages = per && per < first.total ? Math.min(49, Math.ceil(first.total / per)) : 1;
      for (let page = 2; page <= pages; page++) more.push(ask(page));
      (yield Promise.all(more)).forEach((data) => { items.push.apply(items, data.items); });
      if (gen !== sessionGeneration) return lib; // another person was chosen meanwhile: theirs is loading
      lib.items = items;
      lib.byTitle = {};
      lib.byMedia = {};
      items.forEach((it) => {
        if (it.title && it.title.id) lib.byTitle[it.title.id] = it;
        it.files.forEach((file) => { lib.byMedia[file.media.id] = it; });
      });
      lib.loadedAt = Date.now();
      return lib;
    }).then((r) => { lib.loading = null; return r; }, (e) => { lib.loading = null; throw e; });
    return lib.loading;
  }
  function posterOf(entry) {
    if (entry.title && entry.title.poster) return art(entry.title.poster.replace("/poster/small/", "/poster/medium/"), 342);
    const file = entry.lib && entry.lib.files[0];
    if (file) return "/api/media/" + file.media.id + "/" + (file.media.has_poster ? "poster" : "thumbnail") + "?v=" + encodeURIComponent(file.media.mtime);
    return "";
  }
  // One shape for every card: a catalog title (maybe in the library), a library group, or a resume point.
  // Catalog text can arrive HTML-escaped; decode once where titles enter the app.
  function cleanEpisode(e) {
    return Object.assign({}, e, { title: CS.decodeEntities(e.title), overview: CS.decodeEntities(e.overview) });
  }
  function cleanTitle(t) {
    if (!t || t._clean) return t;
    const d = CS.decodeEntities;
    const out = Object.assign({}, t, { title: d(t.title), description: d(t.description),
      cast: (t.cast || []).map(d), directors: (t.directors || []).map(d), _clean: true });
    if (t.episodes) out.episodes = t.episodes.map(cleanEpisode);
    return out;
  }
  function entryFromTitle(t) {
    t = cleanTitle(t);
    return { title: t, lib: lib.byTitle[t.id] || null, name: t.title, year: t.year };
  }
  function entryFromLib(it) {
    const t = cleanTitle(it.title);
    return { title: t, lib: it, name: t ? t.title : it.name, year: it.year };
  }
  // The same library title, also across a library reload (new objects, the same server `key`; day 11, U11-6).
  function sameItem(a, b) {
    return !!a && !!b && (a === b || (a.key != null && a.key === b.key));
  }
  function libKind(kind) { return lib.items.filter((it) => it.kind === kind && it.files.length); }
  function metaLine(entry) {
    const t = entry.title || {};
    const parts = [];
    if (entry.year || t.year) parts.push(entry.year || t.year);
    if (t.runtime) parts.push(t.runtime);
    if (t.genres && t.genres.length) parts.push(t.genres.slice(0, 3).join(", "));
    if (t.rating) parts.push("★ " + t.rating);
    return parts;
  }
  // Day 9 follow-up (U9-5; docs/PLAY-NOW.md "Day 9 follow-up: apps"): where a title stands, as the web app's search
  // splits it (app.js librarySplit, day 8): "ready", a library title with a file that plays; "downloading", a library
  // title whose files are all still downloading (the library lists it with no files); "", not in the library. The
  // TV called a 50 % download "In library" (The Matrix), under "Not downloaded yet".
  function libState(entry) {
    if (!entry || !entry.lib) return "";
    return entry.lib.files && entry.lib.files.length ? "ready" : "downloading";
  }
  // Day 39 (docs/TV-FINDING-AND-PLAYER.md): the library titles the person has been watching, newest first, from Home's
  // Continue watching (the lists Home last had; none before Home answered); `kind` "movie" or "series" keeps that kind.
  function watchingLib(kind) {
    const home = screens.home;
    const rows = home && (home.resumeRows || home.nextUps) ? CS.continueRows(home.resumeRows || [], home.nextUps) : [];
    const libOf = (r) => (r.next_up ? lib.byTitle[r.title.id] : (r.media && lib.byMedia[r.media.id]) || (r.display && lib.byTitle[r.display.title_id])) || null;
    return CS.watchingItems(rows, libOf).filter((it) => it.files.length && (!kind || it.kind === kind));
  }
  // Day 26: a download's word for this account, the server's (library.download_label: "Ready to play", "Paused", …).
  function dlWord(lib) { return ((lib.downloading || [])[0] || {}).label || "Downloading"; }
  // Day 36 (docs/PARENTAL.md): the board's rating, as the server gave it ("PG-13"), words and all in the label read aloud,
  // never in the row; none when the title is unrated (true words or no words). `ratedOf` is also the player card's.
  function ratedOf(d) {
    return d && typeof d.certification === "string" && d.certification ? { c: d.certification, w: Array.isArray(d.descriptors) ? d.descriptors : [] } : null;
  }
  function ratedLabel(r) { return "Rated " + r.c + (r.w.length ? ": " + r.w.join(", ") : ""); }
  function metaEl(entry, extra, rated) {
    const el = div("meta");
    const state = libState(entry);
    if (state === "ready") add(el, span("pill good", "In your library"));
    else if (state === "downloading") add(el, span("pill coming", dlWord(entry.lib)));
    // #309 (12-28): a title not here no longer says "Not downloaded". "Not in your library" when nothing can fetch it
    // (no VPN); else no pill: on Home OK opens its page, not Get & play, and on its page the button says Get & play.
    else if (entry.title && vpn.off) add(el, span("pill", "Not in your library"));
    if (rated) add(el, span({ class: "cert", role: "img", "aria-label": ratedLabel(rated) }, rated.c));
    const parts = metaLine(entry).concat(extra || []);
    parts.forEach((p, i) => {
      // Day 11 (U11-9): each part is one piece (tv.css `.meta .part`, nowrap): the line broke inside "7 episodes".
      // Day 12 (U12-5): the "·" belongs to the part before it, inside that piece, and the line breaks only at the space
      // after it, so a wrapped line ends with "·" and the next starts with a word. Day 11 broke before the "·", and
      // the second line started "· 7 episodes" (title page) or "· S2 · E2 · …" (Home).
      if (i) add(el, document.createTextNode(" "));
      add(el, span("part", String(p), i < parts.length - 1 ? span("sep", "·") : null));
    });
    return el;
  }

  // ---------- cards ----------
  // `named`: a card of a grid (search results, Films / Series), the only place tv.css shows its name tag.
  function posterCard(entry, onActivate, badge, named) {
    const card = div({ class: "card", "aria-label": entry.name + (entry.year ? " (" + entry.year + ")" : "") }, div("fallback", entry.name));
    const src = posterOf(entry);
    if (src) {
      const pic = img(null, "art");
      pic._src = src;
      add(card, pic);
      // 12-26 (docs/TV-FINDING-AND-PLAYER.md, "A focused poster says its name"): a poster's art often carries no name
      // or one too small to read from the sofa, and a grid has no hero to say it. tv.css shows this only on the
      // focused card of a grid, once its art has drawn (a card without art already prints its name). The card's
      // label reads the name aloud, so this is hidden from assistive technology. Rails (Home) never show it, so they
      // don't get the extra elements on a low-end stick.
      if (named) add(card, div({ class: "name-tag", "aria-hidden": "true" }, span("n", entry.name), entry.year ? span("year", String(entry.year)) : null));
    }
    const state = libState(entry);
    if (badge !== false && state && entry.title) {
      // Day 28 round 2 (docs/UI.md): a check for a title that's here, not "In library" on every card; one on its
      // way still says how far.
      add(card, div("badge " + (state === "ready" ? "local" : "coming"), state === "ready" ? "✓" : dlWord(entry.lib)));
    }
    card._entry = entry;
    return f(card, onActivate || (() => openTitle(entry)));
  }
  // One confirmed show key for both audio and subtitles. Undefined is pending, null is a film.
  function audioShowKey(d, kind = d.kind) {
    if (d.title) return kind === "series" ? "audio:" + username + ":" + d.title.toLowerCase().replace(/\s+/g, " ").trim() : null;
  }
  // `pick` (day 20, CS.pickupOf): this card is the film another screen played lately: "From your iPhone · 4 min ago"
  // on it and "1:12:04 · OK continues here" under its name. OK plays it as any Continue card does.
  function continueCard(row, pick) {
    const d = row.display || {}, group = lib.byMedia[row.media.id] || null;
    const entry = { title: group && group.title, lib: group, name: d.title || row.media.title, year: "", resume: row };
    const card = div({ class: "card wide", "aria-label": "Continue " + entry.name });
    // Day 21 (U21-7): no name in the art's place: the caption says it, and while the art loaded the two overlapped
    // ("The Matrix" across "3:06 · OK continues here"). The same for the pick-up and next-episode cards.
    add(card, div("fallback"));
    const pic = img(null, "art");
    pic._src = art(d.backdrop, 828) || "/api/media/" + row.media.id + "/thumbnail?v=" + encodeURIComponent(row.media.mtime);
    add(card, pic);
    const next = row.up_next || {}, fresh = !pick && next.words && !(row.position > 0);
    let sub;
    if (pick) {
      const said = CS.pickupWords(pick, Date.now());
      card.classList.add("pickup");
      card.setAttribute("aria-label", "Continue " + entry.name + " here. " + said);
      card._pickupBadge = div("badge pickup", said);
      add(card, card._pickupBadge);
      const episode = d.kind === "series" && d.subtitle ? CS.episodeText(d.subtitle).split(" · ")[0] + " · " : "";
      sub = span("sub", episode + CS.fmtTime(row.position) + " · OK continues here");
    } else {
      // A next episode at 0:00 has the server's words and no time left or progress bar.
      const left = Math.max(1, Math.ceil(row.duration - row.position));
      const parts = next.words ? [next.words, next.status_words] : [d.subtitle && CS.episodeText(d.subtitle)];
      if (!fresh) parts.push(left < 60 ? left + " sec left" : Math.ceil(left / 60) + " min left");
      // Keep remaining time visible even when the episode title is ellipsized.
      // Day 42 round 2: no CC ✓ here. A Continue item says nothing of which file it is the evidence for, and the pill
      // wrapped this line to two (26 → 53 px). The title page's episode rail carries it.
      sub = next.words || !parts[0] ? span("sub", parts.filter(Boolean).join(" · "))
        : span("sub timed", span(null, parts[0]), span(null, " · " + parts[1]));
    }
    add(card, div("caption", entry.name, sub));
    if (!fresh) add(card, div("progress", h("i", { css: { width: Math.min(100, 100 * row.position / row.duration) + "%" } })));
    card._entry = entry;
    // Lost place (README "Unknown place"): the place this card shows, the NAS's own word, if the player's ask fails.
    return f(card, () => player.open({ media: row.media, group: entry.lib, display: d,
      seen: { position: row.position || 0, duration: row.duration || 0, updated_at: row.played_at || 0 } }));
  }
  // #110 (clearstream-nas/docs/EPISODES.md "#110: Go back to where I fell asleep"): the show played on by itself and
  // the chain ended with nobody there: one wide card after the show's, "Go back to 9:14 PM · E3". OK plays that
  // episode from there (startAt) and the offer ends; Hide has nothing to hide (no _row).
  function goBackCard(row) {
    const spot = row.fell_asleep, d = row.display || {}, id = spot.media_id, group = lib.byMedia[id] || null;
    const said = CS.goBackWords(spot, Date.now()), name = d.title || row.media.title;
    const card = div({ class: "card wide go-back", "aria-label": name + ". " + said });
    add(card, div("fallback"));
    const pic = img(null, "art");
    pic._src = art(d.backdrop, 828) || "/api/media/" + id + "/thumbnail";
    add(card, pic);
    add(card, div("caption", name, span("sub", said)));
    // The hero on focus says what OK does here: this card's episode and its clock, never the show card's Resume line.
    const ep = Number.isInteger(spot.season) && Number.isInteger(spot.episode) && spot.episode > 0
      ? CS.episodeShort(spot) : "";
    card._entry = { title: group && group.title, lib: group, name, year: "",
      goBack: { point: CS.goBackWords(Object.assign({}, spot, { episode: null }), Date.now()), episode: ep } };
    // #380: a file not on this TV's library list is asked for first: the card's line has the wait sign meanwhile, and
    // OK again asks nothing more (it opened the player twice). On the card pressed (`this`): Home's redraw keeps the
    // card it drew first and hands it this draw's OK.
    return f(card, function () {
      const el = this || card;
      if (el._asking) return;
      const file = group && group.files.find((x) => x.media.id === id), sub = el.querySelector(".sub");
      const sign = !file && sub ? waitSign() : null;
      if (sign) { add(sub, sign); el._asking = true; }
      const done = () => { el._asking = false; if (sign) sign.remove(); };
      (file ? Promise.resolve(file.media) : api("/api/media/" + id)).then((media) => {
        done();
        player.open({ media, group, startAt: spot.position });
        api("/api/playback/fell-asleep", { method: "DELETE" }).catch(() => {});
      }, (e) => { done(); toast(e.status === 404 ? "Not available any more." : e.message, true); });
    });
  }
  // Day 17 (clearstream-nas/docs/PLAY-NOW.md "Day 17: apps"): a show's next episode that isn't on the NAS for this
  // account (GET /api/playback/next-up): "Next: S2 E4 · Title" and where it is, the server's words. OK opens the title
  // page, whose button names the episode and says where to get it (D15-7); the card plays nothing itself. The hero says
  // how it gets here (CS.nextUpNote): the TV doesn't download.
  function nextUpCard(e) {
    const t = cleanTitle(e.title);
    const entry = { title: t, lib: lib.byTitle[t.id] || null, name: e.show || t.title, year: "", nextUp: e };
    const said = [e.words, e.status_words].filter(Boolean).join(" · ");
    const card = div({ class: "card wide next-up", "aria-label": entry.name + ", " + said });
    add(card, div("fallback"));
    const back = t.backdrop || (e.display && e.display.backdrop) || "";
    if (back) {
      const pic = img(null, "art");
      pic._src = art(back, 828);
      add(card, pic);
    }
    add(card, div("caption", entry.name, span("sub", said)));
    card._entry = entry;
    return f(card, () => openTitle(entry));
  }
  function loadImages(root) {
    Array.from(root.querySelectorAll("img.art")).forEach((el) => {
      if (el._src && !el.getAttribute("src")) el.src = el._src;
    });
  }

  // ---------- top bar ----------
  const TABS = [
    { id: "home", label: "Home", icon: "home" },
    { id: "search", label: "Search", icon: "search" },
    { id: "films", label: "Films", icon: "film" },
    { id: "series", label: "Series", icon: "tv" },
    { id: "channels", label: "Channels", icon: "channels" }, // #257: www/js/channels.js
    { id: "mylist", label: "My List", icon: "bookmark" },
  ];
  // #338: Settings left the row, so the row stays uncrowded. It lives behind the person's picture at the row's
  // right end, by the clock (apps/tv-web/README.md "#338: Settings behind the picture"), as on the web (the avatar menu).
  // #257 batch 8 (docs/CHANNELS.md "Off by default"): Channels is in every row but shows only once it is On in Settings,
  // per TV; turning it on or off shows or hides it in the rows already drawn (Home's is drawn once).
  function channelsOn() { return lsGet("channels-tab", "off") === "on"; }
  function showChannelsTab() {
    app.querySelectorAll(".tab").forEach((el) => {
      if (el.getAttribute("data-tab") !== "channels") return;
      if (channelsOn() || el.classList.contains("current")) el.classList.remove("hidden"); else el.classList.add("hidden");
    });
  }
  function topbar(current) {
    const bar = h("nav", { class: "topbar", "data-group": "" }, h("img", { class: "wordmark", src: "img/wordmark.svg", alt: "Static" }));
    TABS.forEach((t) => {
      const off = t.id === "channels" && t.id !== current && !channelsOn();
      add(bar, f(div({ class: "tab" + (t.id === current ? " current" : "") + (off ? " hidden" : ""), "data-tab": t.id }, icon(t.icon), t.label), () => openTab(t.id)));
    });
    const clock = div("clock");
    const tickClock = () => {
      const d = new Date();
      const m = d.getMinutes();
      clock.textContent = d.getHours() + ":" + (m < 10 ? "0" + m : m);
    };
    tickClock();
    setInterval(tickClock, 30000);
    add(bar, clock);
    add(bar, meButton(current === "settings"));
    return bar;
  }
  // #338: the picture alone; its name shows under it only while it has the focus (nothing in the row moves). Nobody chosen
  // yet (a page drawn before Who's watching? answers): a plain person mark, and the panel has no Sign out.
  function meButton(current) {
    const name = username ? CS.personName(username) : "";
    return f(div({ class: "me" + (current ? " current" : ""), "data-tab": "me", "aria-label": name || "Settings" },
      username ? avatar(username) : div("avatar pic none", icon("user")),
      span("me-name", name || "Settings")), openMe);
  }
  // Home's row is drawn once: a switch or a sign-out draws every row's picture again for whoever is on this TV now.
  function redrawMe() {
    app.querySelectorAll(".me").forEach((old) => {
      const el = meButton(old.classList.contains("current"));
      old.parentNode.replaceChild(el, old);
      if (nav.current === old) focus(el);
      if (modal && modal.prevFocus === old) modal.prevFocus = el; // a re-sign-in under the open panel: Back lands on the new one
    });
  }
  // OK on the picture: a small panel under it. Settings first (and focused), Sign out last, so a held key never lands on
  // it (a held OK acts once, ONCE_KEYS). Back closes it and the focus is on the picture again (closeModal).
  function openMe() {
    closeModal();
    const items = [{ id: "settings", icon: "settings", label: "Settings", run: () => openTab("settings") },
      { id: "switch", icon: "user", label: "Switch person", run: () => askWho() }];
    if (username) items.push({ id: "signout", icon: "logout", label: "Sign out", run: signOut });
    const list = div({ class: "me-menu", role: "menu", "data-group": "" });
    items.forEach((it) => add(list, f(div({ class: "menu-item", "data-item": it.id, role: "menuitem" }, icon(it.icon), it.label), () => {
      closeModal();
      it.run();
    })));
    modal = { el: div("modal me-panel", list), prevLayer: nav.layer, prevFocus: nav.current, onBack: null };
    add(app, modal.el);
    nav.layer = modal.el;
    focus(focusables(modal.el)[0] || null);
  }
  function openTab(id) {
    if (id === "home") {
      while (stack.length > 1) stack.pop();
      if (stack[0] && stack[0].name === "home") { activateScreen("home", {}, false); screens.home.resume(); focus(focusables(screens.home.el)[0]); return; }
      show("home", {}, { reset: true });
      return;
    }
    const top = stack[stack.length - 1];
    const opts = top && ["grid", "search", "settings", "channels"].indexOf(top.name) >= 0 ? { replace: true } : {};
    if (id === "search") show("search", {}, opts);
    else if (id === "settings") show("settings", {}, opts);
    else if (id === "channels") show("channels", {}, opts);
    else show("grid", { tab: id }, opts);
  }
  function focusTab(root, id) {
    return root.querySelector('.tab[data-tab="' + id + '"]');
  }

  // A row can contain different films with the same name, or several files of a show.
  function libraryRow(row) { return row === "new" || row === "series" || row === "films"; }
  function homeKey(entry, row) {
    if (entry.resume && entry.resume.media) return "m:" + entry.resume.media.id;
    if (!libraryRow(row) && entry.title && entry.title.id) return "t:" + entry.title.id;
    return entry.lib && entry.lib.key != null ? "l:" + entry.lib.key : "";
  }

  // ---------- home ----------
  screen("home", {
    show() {
      const el = this.el;
      this.hero = {
        bg: div("hero-bg"), shade: div("hero-shade"), point: div("resume-point"),
        title: div("hero-title"), meta: div("meta"), desc: h("p", "desc"),
      };
      this.rows = div("rows");
      this.viewport = div("rows-viewport", this.rows);
      fill(el,
        div("hero", this.hero.bg, this.hero.shade,
          div("hero-info", this.hero.point, this.hero.title, this.hero.meta, this.hero.desc)),
        topbar("home"), this.viewport);
      this.rows._follow = (target) => {
        let row = target;
        while (row && row.parentNode !== this.rows) row = row.parentNode;
        const y = row ? row.offsetTop : 0;
        // Day 42 (#128): the same row moved by one drawn above it (a late Continue watching) stays put, with no slide.
        const id = row && row.getAttribute("data-row"), still = !!id && id === this.rows._at;
        this.rows._at = id;
        if (still) this.rows.style.transition = "none";
        this.rows.style.transform = "translateY(" + -y + "px)";
        if (still) { void this.rows.offsetHeight; this.rows.style.transition = ""; }
        if (row) {
          loadImages(row);
          if (row.nextSibling) loadImages(row.nextSibling);
        }
      };
      this.hero.title.textContent = "Welcome back";
      this.libWaiting = true;
      add(this.rows, this.waitRows()); // #335: the rows' places at once; they fill in as the answers come
      this.load(true);
    },
    // Day 41 (README "Day 41: Back shows what was just watched"): Continue watching shows the episode just left at once
    // (CS.rowsWithLeft), before the asks below come back (a busy server's library took 14 s on beta).
    resume() {
      const self = this, left = CS.leftFresh(player.left, username), gen = sessionGeneration;
      // After back() has put the focus back on the card it left (so render keeps it, or the same title's other card).
      if (left && this.answeredAt) Promise.resolve().then(() => {
        if (gen !== sessionGeneration || currentScreen() !== self) return;
        self.resumeRows = CS.rowsWithLeft(self.resumeRows, left);
        self.render();
      });
      this.load(false);
    },
    // Day 18 (clearstream-nas/docs/PLAY-NOW.md "Day 18: apps", item 1): Hide on a Continue watching card, as the phone's
    // long press and the web's ×. A remote has no long press of its own: Info, or OK held for 600 ms (keys.held),
    // opens a small menu on the card: its own action first (Resume, Play, or the title page: a key release this TV lost
    // only ever shows the menu, never hides), then Hide, then Cancel.
    onKey(action) {
      const card = nav.current;
      if (!card || !card._row || !this.el.contains(card)) return false;
      if (action === "info") { this.cardMenu(card); return true; }
      if (action !== "ok" || !keys.gate.upSeen) return false;
      if (!keys.held) { // the press; its repeats while held change nothing
        keys.held = { el: card, timer: setTimeout(() => {
          if (!keys.held || keys.held.el !== card) return;
          keys.held = null;
          if (nav.current === card && !modal) { keys.menuPress = true; this.cardMenu(card); }
        }, 600) };
      }
      return true;
    },
    cardMenu(card) {
      const r = card._row, name = card._entry.name;
      const own = r.next_up ? "Go to title page" : r.position > 0 ? "Resume" : "Play";
      openModal(name, "", [
        { label: own, primary: true, run: () => activate(card) },
        { label: "Hide from Continue watching", run: () => this.hide(card) },
        { label: "Cancel", run: () => {} },
      ]);
    },
    // The server first (DELETE /api/playback/ID: the file, or for a next-up card the episode watched to the end, as the
    // web hides it), then the card: "Hidden “Larkspur” · OK: Undo" in its place, with the focus, until a press moves the
    // focus off it (#300 r2: no timer; foldHidden). A Hide the server refused says so and changes nothing (the next
    // refresh would bring the card back).
    hide(card) {
      const self = this, r = card._row, name = card._entry.name, gen = sessionGeneration; // round 3: answers for another person do nothing
      const id = r.next_up ? r.after_media_id : r.media.id;
      // Day 18 review (item 3): the row in the lists as they are now, by what the server hides: a Home refresh replaces
      // both lists while the server answers, and a next-up card's row is a copy (CS.continueRows), never in nextUps.
      const list = () => (r.next_up ? self.nextUps : self.resumeRows);
      const indexNow = () => list().findIndex(x => x && (r.next_up ? x.after_media_id : x.media && x.media.id) === id);
      api("/api/playback/" + id, { method: "DELETE" }).then(() => {
        const at = indexNow();
        if (at >= 0) list().splice(at, 1); // a later draw (recommendations arriving) leaves it out too
        if (player.left && player.left.id === id) player.left.hidden = true; // round 2: CS.rowsWithLeft won't bring it back
        if (!self.rows.contains(card)) { // a refresh drew the rows again meanwhile: the card it drew for this row, if any
          const again = Array.from(self.rows.querySelectorAll(".card")).find(c => c._row && !!c._row.next_up === !!r.next_up &&
            (r.next_up ? c._row.after_media_id : c._row.media.id) === id);
          if (!again) return;
          card = again;
        }
        // Day 19 (clearstream-nas/docs/PLAY-NOW.md "Day 19: apps", item 2): the Hide's Undo lives on the screen
        // (`self.undos`), not in the tile, so a Home redraw (a refresh, recommendations arriving) draws the tile again in
        // its place, with the focus it had (render). `pos`: its place in the row (a tile still narrowing away isn't one).
        const hd = { id, r, name, gen, entry: card._entry, at, list, indexNow,
          pos: Array.prototype.filter.call(card.parentNode.childNodes, (c) => !c.classList.contains("folding")).indexOf(card),
          busy: false, tile: null };
        self.undos = (self.undos || []).concat([hd]);
        const tile = self.hiddenTile(hd);
        const had = nav.current === card;
        card.parentNode.replaceChild(tile, card);
        if (had) focus(tile);
        // #1241 r1: answered after Home was left (another film opened meanwhile): no Undo there; the row closes up unseen.
        if (currentScreen() !== self) self.dropHidden();
      }, (e) => toast("Couldn’t hide it: " + e.message, true));
    },
    // "Hidden “Larkspur” from Continue watching · OK: Undo" for the Hide `hd` (hide); OK restores it.
    hiddenTile(hd) {
      const self = this, name = hd.name;
      const tile = div({ class: "card wide hidden-tile", role: "status", "aria-label": "Hidden " + name + " from Continue watching. OK: Undo" },
        div("caption", "Hidden “" + name + "” from Continue watching", span("sub", "OK: Undo")));
      tile._entry = hd.entry;
      tile._hidden = hd;
      tile._off = () => self.foldHidden(hd); // #300 r2: a press took the focus off it (move)
      hd.tile = tile;
      return f(tile, () => {
        if (hd.busy) return;
        hd.busy = true;
        api("/api/playback/" + hd.id + "/restore", { method: "POST", gen: hd.gen }).then(() => {
          self.undos = (self.undos || []).filter((u) => u !== hd);
          if (player.left && player.left.id === hd.id) player.left.hidden = false;
          if (hd.indexNow() < 0) hd.list().splice(Math.min(hd.at < 0 ? 0 : hd.at, hd.list().length), 0, hd.r);
          if (nav.current === hd.tile) focus(hd.tile); // render keeps the card of this name in this row (keepEntry)
          self.render();
        }, (e) => {
          hd.busy = false;
          toast("Couldn’t bring it back: " + e.message, true);
        });
      });
    },
    // #300 r2 (12-28: the row still moved after a Hide, with no key pressed): the tile used to fold away 6 s after
    // the Hide by itself, so a different film slid under the focus with no key pressed, and an OK pressed then opened
    // it instead of Undo. Now nothing under the focus moves without a press: the tile stays, Undo with it, until a
    // press moves the focus off it (its `_off`, from move). That press closes the gap: the focus is already where the
    // press went, the tile stops being a card at once (no "f": the rail counts it no more) and narrows to nothing over
    // CONTINUE_FOLD_MS (tv.css .folding, day 19's U19-10: never a jump), and the rail follows the focus without the
    // tile in the same frame. A Right from the tile: the rail stays, the next film slides into the tile's place under
    // the focus as the tile narrows, one step as any Right. Left: the cards right of the tile close up. Up or Down: the
    // row closes up behind the person, and coming back lands on the film now in the tile's place. The row's only card:
    // the row goes. Leaving Home takes the tiles with it (dropHidden). The Hide was saved when it was pressed.
    foldHidden(hd) {
      if ((this.undos || []).indexOf(hd) < 0) return;
      this.undos = this.undos.filter((u) => u !== hd);
      const tile = hd.tile;
      if (!tile || !tile.parentNode || !this.rows.contains(tile)) return;
      const kids = Array.prototype.filter.call(tile.parentNode.childNodes, (c) => c === tile || c.classList.contains("f"));
      const at = kids.indexOf(tile), next = kids[at + 1] || kids[at - 1]; // the film that takes the tile's place
      if (!next) { // the row's only card: the row goes
        tile.parentNode.removeChild(tile);
        this.render();
        return;
      }
      const rail = tile.parentNode, g = groupOf(tile);
      tile.classList.remove("f", "is-focus");
      tile.classList.add("folding");
      if (g && nav.memory.get(g) === tile) nav.memory.set(g, next); // back to the row: the film in the tile's place
      if (rail._follow) rail._follow(nav.current && nav.current.parentNode === rail ? nav.current : next);
      setTimeout(() => { if (tile.parentNode) tile.parentNode.removeChild(tile); }, CONTINUE_FOLD_MS);
    },
    // #300 r2: Home left (a title page, the player, search, settings) with an Undo tile on it: the tile goes, unseen,
    // and the place Back comes back to is the film now in its place.
    dropHidden() {
      const undos = this.undos || [];
      if (!undos.length) return;
      this.undos = [];
      const entry = stack.find((s) => s.name === "home");
      undos.forEach((hd) => {
        const tile = hd.tile;
        if (!tile || !tile.parentNode) return;
        const next = [tile.nextSibling, tile.previousSibling].find((c) => c && c.classList.contains("f"));
        if (entry && entry.focus === tile) entry.focus = next || null;
        if (nav.current === tile) nav.current = null;
        const g = groupOf(tile);
        if (g && nav.memory.get(g) === tile) { if (next) nav.memory.set(g, next); else nav.memory.delete(g); }
        tile.parentNode.removeChild(tile);
      });
    },
    left() { this.dropHidden(); },
    // Day 34: the film the TV's home row opened, once this person's Continue list is in (plays only what is in it).
    // #335: the grey places of the library's rows (two rows, no heading words), the first with the wait sign.
    waitRows() {
      return [waitSign(), "\u00a0"].map((head) => h("section", { class: "row waiting", "aria-hidden": "true" },
        h("h2", null, head), div("rail-viewport", div("rail", placeholders(7)))));
    },
    playPending(rows) {
      const p = pendingPlay;
      if (!p) return;
      pendingPlay = null;
      if (Date.now() - p.at > 60000 || player.active || modal) return;
      const row = (rows || []).find(r => r && r.media && r.media.id === p.id);
      if (row) player.open({ media: row.media, group: lib.byMedia[row.media.id] || null, display: row.display || {} });
    },
    // Library rows first; recommendations (catalog lookups, slower) join when they arrive.
    load(first) {
      const self = this;
      const recs = this.recs && !first ? Promise.resolve(this.recs) : api("/api/entertainment/recommendations").catch(() => null);
      const gen = sessionGeneration, seq = this.seq = (this.seq || 0) + 1; // day 20: rows asked for the person before a switch are never drawn
      // (round 3: nor an older load's answer over a newer one: `seq`)
      CS.task(function* () {
        // Day 41: back on Home (not its first load), the rows are drawn once these answer, not after the library too.
        // #335 (docs/notes/tv/335-waits-you-can-see.md): the first load too. Its rows come in place, top down: what these answer
        // first, the library's rows into the grey places below them (waitRows) when it answers.
        const library = loadLibrary(!first).catch(() => null);
        if (first) self.libWaiting = true;
        const [playback, watchlist, nextUps] = yield Promise.all([
          api("/api/playback").catch(() => null), // day 34: unanswered, the TV's home row is kept (round 4: this load's own)
          api("/api/entertainment/watchlist").catch(() => null), // day 41: unanswered (429): My List stays as shown
          // Day 17: next episodes not on the NAS; the server answers both from one lookup. An older server has no route.
          api("/api/playback/next-up").catch(() => []),
        ]);
        if (seq !== self.seq) return; // (round 4: another session's asks never answer: api)
        self.playbackFailed = !playback;
        // Day 41: the point the player saved as it closed, when this list was asked alongside its PUT; an unanswered
        // ask (429) keeps the rows shown.
        self.resumeRows = CS.rowsWithLeft(self.playbackFailed ? self.resumeRows : playback || [], CS.leftFresh(player.left, username));
        self.answeredAt = Date.now(); // day 20: `saved_from.ago` counts from this answer (CS.pickupOf)
        self.watchlist = watchlist || self.watchlist || [];
        self.nextUps = nextUps || [];
        self.render();
        if (!first) self.playPending(self.resumeRows);
        // Day 41: the library's word joins when it comes (the cards' pages); #335: on the first load, its rows too.
        yield library;
        if (seq !== self.seq) return;
        self.libWaiting = false;
        self.render();
        if (first) self.playPending(self.resumeRows); // the home-screen row's press opens with its library group
        // Round 4: the refresh is this session's (gen): set out before a newer load can end this one.
        if (first) setTimeout(() => api("/api/entertainment/recommendations", { gen }).then((fresh) => { self.recs = fresh; }, () => {}), 60000);
        const r = yield recs;
        if (seq !== self.seq) return; // round 4: an older load's recommendations never replace a newer one's
        if (r && r !== self.recs) {
          self.recs = r;
          self.render(self.resumeRows, self.watchlist, r);
        }
      }).catch((e) => toast(e.message, true));
    },
    render(resume = this.resumeRows, watchlist = this.watchlist, recs = this.recs || null) {
      // A late row can replace the card behind details. Keep the stack's return address on the new rail.
      const saved = currentScreen() !== this && stack[0] && stack[0].name === "home" && stack[0];
      // #1241 r1: under an open dialog (Back on Home: "Exit Static?"), the place to keep is the one its Back returns to.
      const current = saved ? saved.focus : modal && modal.el.contains(nav.current) ? modal.prevFocus : nav.current;
      const keepEntry = current && current._entry;
      const group = current && groupOf(current);
      const keepRow = group && group.getAttribute("data-row");
      const rows = [];
      const keepTile = current && current._hidden; // day 19: the Undo tile had the focus
      const undos = this.undos || [];
      const undone = r => undos.some(u => !!u.r.next_up === !!r.next_up && (r.next_up ? r.after_media_id : r.media && r.media.id) === u.id);
      // Day 19 (item 2): an Undo still offered keeps its tile, in its place; a list that still has its row (asked
      // before the Hide) shows the tile there instead of the card.
      const going = CS.continueRows(resume, this.nextUps).filter((r) => !undone(r)); // day 17: with the next episodes not on the NAS
      if (!this.playbackFailed && this.answeredAt) homeRow.publish(going); // day 34: the TV's own home screen
      // Day 20, Pick up here (CS.pickupOf): the first card, when another screen played it lately (and not past
      // PICKUP_MAX_MS since: the badge's minutes count on while Home is open, and then the card is an ordinary one).
      clearInterval(this.pickTimer);
      // Day 20, Who's watching?: only once a person is chosen on this TV, and only theirs (the session is theirs).
      const picked = this.answeredAt && who.here() ? CS.pickupOf(going, this.answeredAt) : null;
      const pick = picked && Date.now() - picked.at < CS.PICKUP_MAX_MS ? picked : null;
      let pickCard = null;
      if (going.length || undos.length) {
        const cards = [];
        going.forEach((r) => {
          const card = r.next_up ? nextUpCard(r) : continueCard(r, pick && pick.row === r ? pick : null);
          if (card._pickupBadge) pickCard = card;
          card._row = r; // day 18: what its Hide hides (onKey)
          cards.push(card);
          // #110: after the show's card, so a Hide of that card (whose offer the server drops) keeps its Undo's index
          if (!r.next_up && r.fell_asleep && Number.isInteger(r.fell_asleep.media_id)) cards.push(goBackCard(r));
        });
        undos.slice().sort((a, b) => a.pos - b.pos).forEach((u) => cards.splice(Math.min(Math.max(0, u.pos), cards.length), 0, this.hiddenTile(u)));
        rows.push({ id: "continue", title: "Continue watching", cards });
      }
      const row = (id, title, items, card = (t) => posterCard(entryFromTitle(t))) => {
        if (items && items.length) rows.push({ id, title, cards: items.map(card) });
      };
      const mine = (it) => posterCard(entryFromLib(it), null, false);
      row("mylist", "My List", watchlist);
      row("new", "New in your library", lib.items.filter((it) => it.kind !== "audio" && it.files.length).slice(0, 30), mine);
      row("series", "Series", libKind("series"), mine);
      row("films", "Films", libKind("movie"), mine);
      if (recs) {
        row("foryou", recs.personalized ? "Recommended for you" : "Popular", recs.for_you);
        row("explore", "Something different", recs.explore);
      }
      // Bug 161: a redraw keeps what is already on the screen. Up to three redraws follow one exit from the player
      // (the library, the lists, recommendations), and each one used to replace every card: each poster went back to
      // its name and faded in again (img.art waits at opacity 0 until it loads). Now a row keeps its section (its rail,
      // its place along the row) and a card whose markup and art are unchanged keeps its node and its loaded picture;
      // only what changed is drawn again. Pick-up cards (a ticking badge) and Undo tiles are always drawn again.
      const spareOf = (c) => !c._pickupBadge && !c._hidden;
      const old = new Map();
      Array.from(this.rows.children).forEach((s) => {
        const id = s.getAttribute("data-row");
        if (id && !old.has(id)) old.set(id, s);
        else this.rows.removeChild(s); // "Nothing here yet"
      });
      const placeIn = (parent, nodes) => {
        nodes.forEach((n, i) => { if (parent.children[i] !== n) parent.insertBefore(n, parent.children[i] || null); });
        while (parent.children.length > nodes.length) parent.removeChild(parent.lastChild);
      };
      const sections = rows.map((r) => {
        r.cards.forEach((c) => {
          if (spareOf(c)) c._sig = c.outerHTML + "|" + Array.from(c.querySelectorAll("img.art")).map((p) => p._src || "").join("|");
        });
        let section = old.get(r.id);
        old.delete(r.id);
        if (!section) {
          const rail = div("rail", r.cards);
          section = h("section", { class: "row", "data-group": "", "data-row": r.id },
            h("h2", null, r.title), // day 28: no card count beside a row's name
            makeRail(div("rail-viewport", rail), rail));
          section._arrived = ++nav.seq; // day 42 (#128): a row new to this drawing comes now; a kept one keeps its time
          return section;
        }
        const title = section.querySelector("h2"), rail = section.querySelector(".rail");
        if (title.textContent !== r.title) title.textContent = r.title;
        const spare = new Map();
        Array.from(rail.children).forEach((c) => {
          if (!c._sig || !spareOf(c)) return;
          if (!spare.has(c._sig)) spare.set(c._sig, []);
          spare.get(c._sig).push(c);
        });
        r.cards = r.cards.map((c) => {
          const kept = c._sig && spare.has(c._sig) && spare.get(c._sig).shift();
          if (!kept) return c;
          ["_entry", "_row", "_activate", "_sig"].forEach((k) => { kept[k] = c[k]; }); // this draw's entry, row and OK
          return kept;
        });
        placeIn(rail, r.cards);
        return section;
      });
      placeIn(this.rows, sections);
      if (this.libWaiting) add(this.rows, this.waitRows()); // #335: below what has come, until the library answers
      else if (!rows.length) {
        add(this.rows, h("section", "row", h("h2", null, "Nothing here yet"),
          h("p", "empty-row", "Add films and series from your phone or computer.")));
      }
      // Day 11 (U11-6): when the focused card is gone (a film's Continue card once it is finished), the same title's
      // card in another row (New in your library, Films) keeps the focus, not the first card on the page.
      let refocus = null, sameTitle = null;
      rows.forEach((r) => {
        const key = keepEntry && r.id === keepRow && homeKey(keepEntry, r.id);
        let named = null, matches = 0;
        r.cards.forEach((c) => {
          c._onfocus = () => this.preview(c._entry);
          if (!keepEntry || !c._entry) return;
          if (key && homeKey(c._entry, r.id) === key) refocus = c;
          if (r.id === keepRow && c._entry.name === keepEntry.name) { named = c; matches++; }
          if (!sameTitle && sameItem(c._entry.lib, keepEntry.lib)) sameTitle = c;
        });
        if (!refocus && r.id === keepRow && libraryRow(r.id) && keepEntry && keepEntry.lib) {
          // A catalog match can rename the group. A shared file identifies it only if one card owns it.
          const ids = new Set(keepEntry.lib.files.map((file) => file.media.id));
          const shared = r.cards.filter((c) => c._entry.lib.files.some((file) => ids.has(file.media.id)));
          if (shared.length === 1) refocus = shared[0];
        }
        if (!refocus && matches === 1 && (!key || !homeKey(named._entry, r.id))) refocus = named;
      });
      if (keepTile && keepTile.tile && this.rows.contains(keepTile.tile)) refocus = keepTile.tile;
      if (pickCard) {
        // Focused once per pick-up (its film and point), unless the viewer is already on a card: never taken from them.
        const key = pick.row.media.id + "@" + pick.row.played_at;
        if (this.pickedFor !== key && !keepEntry && !keepTile) refocus = pickCard;
        this.pickedFor = key;
        const self = this;
        this.pickTimer = setInterval(() => {
          if (!self.rows.contains(pickCard)) return clearInterval(self.pickTimer);
          if (Date.now() - pick.at >= CS.PICKUP_MAX_MS) return self.render();
          pickCard._pickupBadge.textContent = CS.pickupWords(pick, Date.now());
        }, 30000);
      }
      const first = this.rows.firstChild;
      if (first) { loadImages(first); if (first.nextSibling) loadImages(first.nextSibling); }
      if (saved && keepEntry) saved.focus = refocus || sameTitle || current;
      if (screens.home.el.classList.contains("active") && !modal) {
        // #335: while the library's rows are still on their way, the first card (not the Home tab) takes the focus
        // when it comes; nothing a late answer brings ever moves a focus the person already has.
        focus(refocus || (nav.current && this.el.contains(nav.current) && visible(nav.current) ? nav.current : null) || sameTitle ||
          this.rows.querySelector(".f") || (this.libWaiting ? null : focusTab(this.el, "home")));
      } else if (modal && !saved && current && !this.el.contains(current)) {
        // #1241 r1: this redraw replaced the place the dialog's Back returns to (an Undo tile drawn again): Back lands on
        // its new card, so a Right from there moves on from it, not from the page's first card.
        const to = refocus || sameTitle || this.rows.querySelector(".f");
        if (to) modal.prevFocus = to;
      }
    },
    preview(entry) {
      clearTimeout(this.heroTimer);
      this.heroTimer = setTimeout(() => {
        const t = entry.title || {};
        const r = entry.resume;
        const back1 = entry.goBack; // #110: a Go back card's own place, not a resume point
        this.hero.point.textContent = back1 ? back1.point : CS.resumePoint(r) ? "Resume at " + CS.fmtTime(r.position) : "";
        // Use the poster's existing corner colour. A new focus always clears the previous tint.
        this.hero.shade.style.color = typeof t.tint === "string" && /^[0-9a-f]{6}(-[0-9a-f]{6}){3}$/i.test(t.tint)
          ? "#" + t.tint.slice(0, 6) : "";
        this.hero.title.textContent = entry.name;
        this.hero.title.classList.toggle("long", entry.name.length > 18 || !!entry.nextUp);
        const extra = [];
        if (entry.resume && entry.resume.display && entry.resume.display.subtitle) extra.push(CS.episodeText(entry.resume.display.subtitle));
        if (entry.nextUp && entry.nextUp.words) extra.push(entry.nextUp.words); // day 17: "Next: S2 E4 · Title"
        if (back1 && back1.episode) extra.push(back1.episode);
        // Day 18 (item 1) said "Hold OK for more" here; day 28 round 2 (docs/UI.md) takes it off the hero: a hint on
        // every Continue card read as clutter. Held OK still opens the menu.
        const meta = metaEl(entry, extra);
        this.hero.meta.parentNode.replaceChild(meta, this.hero.meta);
        this.hero.meta = meta;
        // Day 17: a next-up card says where its episode is and how it gets here, in place of the show's description.
        // Day 28 round 3 (docs/UI.md): Home's hero is the art, the name and its facts; only a next-up card's note
        // (where its episode is) is said here. The synopsis is the title page's.
        this.hero.desc.textContent = entry.nextUp ? CS.nextUpNote(entry.nextUp) : "";
        const back = (r && r.display && r.display.backdrop) || t.backdrop;
        const source = back || t.poster || (r && r.display && r.display.poster);
        const bg = this.hero.bg, url = source ? art(source, back ? 1280 : 828) : "", shown = bg.firstChild;
        // Bug 161: the same picture again (a redraw focusing the same card) stays up; it faded out and in.
        if (url && shown && shown._url === url && shown.className === (back ? "" : "portrait")) return;
        bg.classList.remove("show");
        clear(bg);
        if (source) {
          const pic = h("img", { alt: "", class: back ? "" : "portrait" });
          pic.onload = () => { if (pic.parentNode === bg) bg.classList.add("show"); };
          pic._url = url;
          pic.src = url;
          add(bg, pic);
        }
      }, 180);
    },
  });

  // ---------- grids: films, series, my list ----------
  screen("grid", {
    show(p) {
      const titles = { films: "Films", series: "Series", mylist: "My List" };
      this.tab = p.tab;
      const page = div("grid-page", h("h1", null, titles[p.tab]));
      const viewport = div("grid-viewport", page);
      makePage(viewport, page, 160);
      this.page = page;
      fill(this.el, topbar(p.tab), viewport);
      focus(focusTab(this.el, p.tab));
      this.load();
    },
    resume() { /* keep the list and the focus */ },
    load() {
      const self = this;
      // #335: the grid's places at once (two rows of grey cards and the wait sign), replaced by the grid in their place.
      const waiting = div({ class: "cards-grid waiting", "aria-hidden": "true" }, div("section-label", waitSign()), placeholders(12));
      add(this.page, waiting);
      const unwait = () => { if (waiting.parentNode) waiting.parentNode.removeChild(waiting); };
      CS.task(function* () {
        yield loadLibrary().catch(() => null);
        let entries, watching = [];
        if (self.tab === "mylist") entries = (yield api("/api/entertainment/watchlist")).map(entryFromTitle);
        else {
          const kind = self.tab === "films" ? "movie" : "series";
          entries = libKind(kind).map(entryFromLib)
            .sort((a, b) => a.name.localeCompare(b.name));
          // Day 39 (docs/TV-FINDING-AND-PLAYER.md): the ones the person has been watching lead, newest first, so a show
          // they're in the middle of is the first card, not somewhere down an A–Z wall; the full A–Z follows, complete.
          watching = watchingLib(kind).slice(0, 12).map(entryFromLib); // two rows of six
        }
        const grid = div({ class: "cards-grid", "data-group": "" });
        if (watching.length) {
          add(grid, div("section-label", "You’ve been watching"));
          watching.forEach((e) => add(grid, posterCard(e, null, false, true)));
          add(grid, div("section-label", self.tab === "films" ? "All films A–Z" : "All series A–Z"));
        }
        entries.forEach((e) => add(grid, posterCard(e, null, self.tab === "mylist", true)));
        unwait();
        add(self.page, entries.length ? grid : h("p", "grid-note", self.tab === "mylist"
          ? "Your list is empty." // day 28 round 2: the title page's My List button says how
          : "None in your library yet."));
        loadImages(self.page);
      }).catch((e) => { unwait(); toast(e.message, true); });
    },
  });

  // ---------- on-screen keyboard ----------
  // Alphabetical, 7 keys a row (TV keyboards are alphabetical: a remote has no touch typing), with the
  // remote's number keys and any USB/Bluetooth keyboard typing straight into the field as well.
  const OSK_PAGES = {
    abc: ["abcdefg", "hijklmn", "opqrstu", "vwxyz-_"],
    ABC: ["ABCDEFG", "HIJKLMN", "OPQRSTU", "VWXYZ-_"],
    sym: ["1234567", "890!@#$", "%&*()+=", "?/:;'\".,"],
  };
  // TV team December 26 (docs/TV-FINDING-AND-PLAYER.md "A calmer Search keyboard"): a title search needs only letters, digits and
  // Space. Search compares names without case, marks or punctuation (CS.nameWords), so "Spider-Man" is found by
  // "spider man" or "spiderman" and no key here is ever missing for a title. The sign-in keyboard keeps everything.
  const OSK_SEARCH = { abc: ["abcdefg", "hijklmn", "opqrstu", "vwxyz"], sym: ["1234567", "890"] };
  function makeOsk(opts) {
    const pages = opts.search ? OSK_SEARCH : OSK_PAGES;
    let page = "abc";
    const root = div({ class: "osk", "data-group": "" });
    function key(label, value, cls, run, id) {
      const el = f(div({ class: "key " + (cls || "") }, label), run || (() => opts.type(value)));
      el._oskId = id || null;
      return el;
    }
    function render() {
      // The remote stays on the key it was on: the same control (the Search pages differ in length), else the same place.
      const keep = Array.from(root.querySelectorAll(".key")).indexOf(nav.current), keepId = keep >= 0 && nav.current._oskId;
      clear(root);
      pages[page].forEach((chars) => {
        const row = div("osk-row");
        chars.split("").forEach((c) => add(row, key(c, c)));
        add(root, row);
      });
      const symbols = key(page === "sym" ? "abc" : (opts.search ? "123" : "123 #+="), null, "wide" + (page === "sym" ? " on" : ""),
        () => { page = page === "sym" ? "abc" : "sym"; render(); }, "sym");
      const space = key("Space", " ", "wide", null, "space"), erase = key(icon("arrow-left"), null, "", () => opts.erase(), "erase");
      const clearKey = key("Clear", null, "wide", () => opts.clearAll(), "clear");
      const done = key(opts.doneLabel ? opts.doneLabel() : "Done", null, "xwide osk-done", () => opts.done(), "done");
      if (opts.search) {
        add(root, div("osk-row", symbols, space, erase));
        add(root, div("osk-row", clearKey, done));
      } else {
        add(root, div("osk-row",
          key(page === "ABC" ? "abc" : "ABC", null, "wide" + (page === "ABC" ? " on" : ""), () => { page = page === "ABC" ? "abc" : "ABC"; render(); }, "case"),
          symbols, space, erase));
        add(root, div("osk-row", clearKey, key("@", "@"), key(".", "."), done));
      }
      if (keep >= 0) {
        const keys = Array.from(root.querySelectorAll(".key"));
        focus((keepId && keys.find((k) => k._oskId === keepId)) || keys[Math.min(keep, keys.length - 1)]);
      }
    }
    render();
    root._render = render;
    return root;
  }

  // ---------- sign-in ----------
  // The last account that signed in on this TV, or nothing. Never a default name: production's admin is called
  // "admin", and pre-filling it steered family members' wrong passwords onto that account (QA 2026-11-21).
  // (Day 27: it is lsGet("user", ""), read where the sign-in screen opens.)
  function remembered() {
    try { return JSON.parse(atob(lsGet("cred", "") || "")) || null; } catch (e) { return null; }
  }
  function signIn(user, password, remember) {
    return api("/api/auth/login", { method: "POST", json: { username: user, password }, noAuthRedirect: true }).then((s) => {
      account(s);
      who.chose(username); // day 20: whoever types their password is the one watching
      lsSet("user", user);
      // Opt-in: lets the TV sign itself in again when the 12-hour session ends (README: security trade-off).
      lsSet("cred", remember ? btoa(JSON.stringify({ u: user, p: password })) : null);
      return s;
    });
  }
  let signingOut = false;
  function signedOut() {
    if (signingOut) return;
    signingOut = true;
    if (player.active) player.close(true);
    const done = () => { signingOut = false; };
    // Day 20: this person's TV session ended (they took the TV off in Settings → Devices, a password reset, 90 days
    // unused). Whoever else linked this TV is still on Who's watching; with nobody, the sign-in as before.
    forgetAccount();
    forgetPerson(); // day 41 round 2: an ended session keeps nothing of the person (homeRow too, day 34)
    heldFor = "";
    askWho().then((asked) => {
      const cred = asked ? null : remembered();
      if (asked) done();
      else if (cred) {
        signIn(cred.u, cred.p, true).then(() => { done(); show("home", {}, { reset: true }); }, () => { done(); show("signin", {}, { reset: true }); });
      } else {
        done();
        show("signin", {}, { reset: true });
      }
    });
  }
  screen("signin", {
    show() {
      const self = this;
      this.values = { user: lsGet("user", ""), password: "" };
      this.editing = this.values.user ? "password" : "user";
      this.showPassword = false;
      this.remember = lsGet("cred", "") !== "";
      const field = (id, label) => {
        const value = span("value");
        const el = f(div("field", span("label", label), value), () => {
          self.editing = id;
          self.paint();
          focus(self.osk.querySelector(".key"));
        });
        el._value = value;
        return el;
      };
      this.fields = { user: field("user", "Username"), password: field("password", "Password") };
      this.showBox = f(div("check", span("box"), "Show password"), () => { self.showPassword = !self.showPassword; self.paint(); });
      this.rememberBox = f(div("check", span("box"), "Sign in automatically on this TV"), () => { self.remember = !self.remember; self.paint(); });
      this.error = div("form-error");
      this.submitBtn = f(div("btn primary", "Sign in"), () => self.submit());
      this.native = h("input", { class: "native-input", type: "text", autocomplete: "off", autocapitalize: "off", spellcheck: "false" });
      this.native.addEventListener("input", () => { self.values[self.editing] = self.native.value; self.paint(); });
      this.native.addEventListener("blur", () => { self.native.classList.remove("show"); focus(self.fields[self.editing]); });
      const nativeBtn = f(div("btn", "Use the TV’s keyboard"), () => {
        self.native.type = self.editing === "password" && !self.showPassword ? "password" : "text";
        self.native.value = self.values[self.editing];
        self.native.classList.add("show");
        self.native.focus();
      });
      this.osk = makeOsk({
        type: (c) => self.type(c),
        erase: () => { self.values[self.editing] = self.values[self.editing].slice(0, -1); self.paint(); },
        clearAll: () => { self.values[self.editing] = ""; self.paint(); },
        doneLabel: () => (self.editing === "user" ? "Next" : "Sign in"),
        done: () => {
          if (self.editing === "user") { self.editing = "password"; self.paint(); } else self.submit();
        },
      });
      this.device = div("device-code hidden");
      fill(this.el, this.native, div("signin-wrap",
        div({ class: "signin-left", "data-group": "" },
          h("img", { class: "wordmark", src: "img/wordmark.svg", alt: "Static" }),
          h("h1", null, "Sign in"),
          h("p", null, "Use your Static account."), // day 28: the keyboard beside it needs no instructions
          this.fields.user, this.fields.password, this.showBox, this.rememberBox,
          div("t-actions", this.submitBtn, nativeBtn), this.error),
        // Day 21 (U21-7): the phone's way in (now with a QR code) under the keyboard. Under the form it made the column
        // taller than the screen: the wordmark and the code were both cut off at 1920x1080.
        div("signin-right", this.osk, this.device)));
      this.paint();
      focus(this.osk.querySelector(".key"));
      this.tryDeviceLogin();
    },
    hide() { this.deviceCancelled = true; },
    paint() {
      ["user", "password"].forEach((id) => {
        const el = this.fields[id];
        const v = this.values[id];
        el.classList.toggle("editing", this.editing === id);
        fill(el._value, id === "password" && !this.showPassword ? "•".repeat(v.length) : v,
          this.editing === id ? span("caret") : null);
      });
      this.showBox.classList.toggle("on", this.showPassword);
      this.rememberBox.classList.toggle("on", this.remember);
      const done = this.osk.querySelector(".osk-done");
      if (done) done.textContent = this.editing === "user" ? "Next" : "Sign in";
    },
    type(c) {
      this.values[this.editing] += c;
      this.error.textContent = "";
      this.paint();
    },
    onType(c) { this.type(c); },
    onKey(action) {
      if (action === "back" && (this.values.password || this.values.user)) {
        // Back erases first (like the TV's own keyboards); on an empty form it leaves.
        this.values[this.editing] = this.values[this.editing].slice(0, -1);
        this.paint();
        return true;
      }
      return false;
    },
    submit() {
      const self = this;
      if (!this.values.user || !this.values.password) {
        this.error.textContent = !this.values.user ? "Enter your username." : "Enter your password.";
        return;
      }
      this.error.textContent = "Signing in…";
      signIn(this.values.user, this.values.password, this.remember).then(() => {
        self.deviceCancelled = true;
        show("home", {}, { reset: true });
      }, (e) => {
        self.error.textContent = e.status === 401 ? "That username and password didn’t match." : e.message;
      });
    },
    // Proposed server API (README "Server requests"): sign in by approving a short code on the phone.
    // Hidden until the server offers it.
    tryDeviceLogin() {
      const self = this;
      this.deviceCancelled = false;
      api("/api/auth/device/start", { method: "POST", json: { client: "Clearstream TV (" + platform + ")" }, noAuthRedirect: true }).then((d) => {
        if (!d || !d.user_code || self.deviceCancelled) return;
        // Day 8: a poll the server answers 503 "disk" (a disk stall held the session write; day 7) said nothing, and the
        // TV seemed to ignore the phone's approval for up to half a minute. It keeps polling (the approval waits for
        // the next poll), and says why it is slow until a poll gets another answer.
        const busy = span("device-busy");
        // Day 21 (U21-7): with a QR code of the link and its code, as Add a person has.
        const qr = qrImage(d.verification_uri_complete, "QR code: scan it with your phone to sign in");
        fill(self.device, qr, div("code-words",
          span(null, (qr ? "Or scan this with your phone’s camera, or open " : "Or sign in on your phone: open ") + (d.verification_uri || location.origin + "/#link") + " and enter"),
          h("b", null, d.user_code), busy));
        self.device.classList.toggle("has-qr", !!qr);
        self.device.classList.remove("hidden");
        const onBusy = (on) => { busy.textContent = on ? "Your library is busy writing to its disk. This TV keeps checking…" : ""; };
        return CS.pollDeviceLogin(devicePollPost, d.device_code, { interval: d.interval, expiresIn: d.expires_in, cancelled: () => self.deviceCancelled, onBusy })
          .then((r) => {
            if (r.status !== "ok") { self.device.classList.add("hidden"); return; }
            return linked(r.session);
          });
      }).catch(() => { /* the server has no device sign-in yet */ });
    },
  });

  // ---------- who's watching? ----------
  // Day 20 (clearstream-nas/docs/PLAY-NOW.md "Day 20: Who's watching?"; the owner's decision for a shared living-room
  // TV). Each person links this TV once with their own phone (Add a person: the code sign-in). The server keeps their
  // TV sessions in an HttpOnly cookie this page never reads (GET /api/auth/tv/people lists them, POST
  // /api/auth/tv/switch makes one the TV's session), so no password is typed here and one person's session never
  // reads another's. The TV remembers who it is watching as ("cs-tv:who": {user, at: the TV's last use}) and asks again
  // when it opens or is used after CS.WHO_IDLE_MS unused, never in the player. Home offers a pick-up only once a person
  // is chosen (who.here).
  const who = {
    asking: null,
    kept() { return lsJson("who"); },
    chose(user) { lsSet("who", user ? JSON.stringify({ user, at: Date.now() }) : null); },
    // The TV is in use: a key, or the player open (every minute). Written at most every 15 s.
    touch() {
      const kept = this.kept();
      if (kept && username && Date.now() - (Number(kept.at) || 0) > 15000) this.chose(username);
    },
    here() { return CS.whoStillHere(this.kept(), username, Date.now()); },
    // Time to ask again: someone was chosen, and the TV has been left longer than CS.WHO_IDLE_MS since.
    due() {
      const top = stack[stack.length - 1];
      return !!username && !!this.kept() && !player.active && !modal && !!top &&
        ["whos", "whosadd", "whoskey", "signin"].indexOf(top.name) < 0 && CS.whoIdle(this.kept(), Date.now());
    },
    people() {
      return api("/api/auth/tv/people", { noAuthRedirect: true }).then((r) => (r && r.people) || []);
    },
  };
  // Who's watching?, when this TV has anyone to offer: resolves true when it is shown, false when nobody linked it
  // and nobody is signed in (the sign-in screen's case). An older server without the list offers whoever is signed in.
  function askWho() {
    if (who.asking) return who.asking;
    who.asking = who.people().catch(() => null).then((listed) => {
      who.asking = null;
      const t = CS.whoTiles(listed, username, (who.kept() || {}).user);
      if (!t.tiles.length) return false;
      homeRow.clear(); // day 34: nobody is chosen until they pick; the row must not show the last person's film meanwhile
      show("whos", { tiles: t }, { reset: true });
      return true;
    });
    return who.asking;
  }
  // What this TV held for the person before (Home's rows, the library as their account sees it): never shown to the
  // next one.
  function forgetPerson() {
    homeRow.clear(); // day 34: the TV's home row was the last person's
    // Round 4: nor the hero's preview still to come, an Info box, or the focus on a card of theirs.
    closeModal(); // (it focuses the card it opened from: a preview of theirs, cleared next)
    clearTimeout(screens.home.heroTimer);
    focus(null);
    lib.items = [];
    lib.byTitle = {};
    lib.byMedia = {};
    lib.loadedAt = 0;
    lib.loading = null;
    const home = screens.home;
    ["recs", "resumeRows", "watchlist", "nextUps", "undos", "pickedFor"].forEach((k) => { home[k] = null; });
    home.answeredAt = 0;
    clearInterval(home.pickTimer);
    if (home.rows) clear(home.rows); // round 3: not on screen while Who's watching is asked
    player.left = null; // day 41: the last person's just-watched point
    screens.title.savedFor = screens.title.inventoryFor = null;
  }
  function watchAs(session) {
    if (session.username !== username) forgetPerson();
    account(session);
    lsSet("user", username);
    who.chose(username);
    show("home", {}, { reset: true });
  }
  // A code sign-in went through (the sign-in screen, or Add a person): the list keeps the new person on this TV.
  function linked(session) {
    if (session.username !== username) forgetPerson();
    account(session);
    return who.people().catch(() => null).then(() => watchAs(session));
  }
  // Day 30: a person's picture, the web's (its face on a glossy tile of its colour; CS.faceOf).
  function avatar(name) {
    const p = CS.faceOf(name, lsGet("pic:" + name)), hsl = (d, s, l) => "hsl(" + (p[1] + d) + "," + s + "%," + l + "%)";
    return div({ class: "avatar pic", css: { background: "radial-gradient(circle at 30% 18%," + hsl(0, 95, 80) + "," + hsl(0, 85, 58) + " 50%," + hsl(35, 80, 40) + ")" } },
      icon("face" + p[0]));
  }
  function personTile(tile, onPick) {
    // Day 21 (U21-7): the name in its display form ("Sbx member", not "sbx-member"); tile.name stays the account's.
    const shown = tile.add ? "Add a person" : CS.personName(tile.name);
    const el = f(div({ class: "person" + (tile.add ? " add" : ""), "aria-label": shown },
      tile.add ? div("avatar", icon("plus")) : avatar(tile.name),
      div("person-name", shown)), onPick);
    el._tile = tile;
    return el;
  }
  screen("whos", {
    show(p) {
      this.row = div({ class: "whos-row", "data-group": "" });
      fill(this.el, div("whos-wrap",
        h("img", { class: "wordmark", src: "img/wordmark.svg", alt: "Static" }),
        h("h1", null, "Who’s watching?"), this.row));
      this.paint(p.tiles);
    },
    // Back from Add a person: the list again (a person removed from their phone meanwhile is gone).
    resume() {
      const self = this;
      who.people().catch(() => null).then((listed) => {
        // The desk's review: a person taken off this TV (or whose account went) leaves no picture behind for a name
        // made again later. Only from a list the NAS gave: an unanswered ask forgets nothing.
        if (listed) lsSome("pic:", k => {
          const name = k.slice(LS.length + 4);
          if (name !== username && !listed.some(p => p && p.name === name)) localStorage.removeItem(k);
        });
        self.paint(CS.whoTiles(listed, username, (who.kept() || {}).user));
      });
    },
    paint(t) {
      const self = this;
      const tiles = t.tiles.map((tile) => { const el = personTile(tile, () => self.pick(tile, el)); return el; });
      fill(this.row, tiles, personTile({ add: true }, () => show("whosadd", {})));
      focus(tiles[t.focus] || this.row.firstChild);
    },
    pick(tile, el) {
      const self = this;
      if (this.picking) return;
      if (tile.current && username === tile.name) { watchAs(me); return; }
      if (tile.asks) { show("whoskey", { tile }); return; } // day 36: a grown-up's key first
      this.picking = true;
      const sign = waitSign(); // #335: the switch is on its way, under the picture pressed
      add(el, sign);
      const done = () => { if (sign.parentNode) sign.parentNode.removeChild(sign); };
      switchTo(tile).then((s) => {
        self.picking = false;
        done();
        watchAs(s);
      }, (e) => {
        self.picking = false;
        done();
        toast(e.status === 404 ? CS.personName(tile.name) + " isn’t on this TV any more." : e.message, true);
        self.resume();
      });
    },
  });
  function switchTo(tile, key) {
    return api("/api/auth/tv/switch", { method: "POST", json: key ? { id: tile.id, password: key } : { id: tile.id }, noAuthRedirect: true });
  }
  // Day 36 (docs/PARENTAL.md "The lock on switching people"): a person whose tile asks (`asks`: someone with ratings is on this TV) needs the
  // household PIN (6 to 8 digits) or the administrator's password before the switch. The sign-in's keyboard, one field,
  // the number keys; the server's words for a wrong key (401), a refusal (403) and too many tries (429).
  screen("whoskey", {
    show(p) {
      const self = this;
      this.tile = p.tile;
      this.keyWords = p.tile.pin ? "password or PIN" : "password"; // the administrator's tile takes the password only
      this.key = "";
      this.reveal = false;
      this.value = span("value");
      this.error = div({ class: "form-error", role: "status" });
      this.showBox = f(div("check", span("box"), "Show what I type"), () => { self.reveal = !self.reveal; self.paint(); });
      this.osk = makeOsk({
        type: (c) => self.onType(c),
        erase: () => { self.key = self.key.slice(0, -1); self.paint(); },
        clearAll: () => { self.key = ""; self.paint(); },
        doneLabel: () => "Switch",
        done: () => self.submit(),
      });
      fill(this.el, div("signin-wrap",
        div({ class: "signin-left", "data-group": "" },
          h("img", { class: "wordmark", src: "img/wordmark.svg", alt: "Static" }),
          h("h1", null, "Enter the " + this.keyWords + " to switch"),
          h("p", null, "Switching to " + CS.personName(p.tile.name) + " needs a grown-up."),
          div("field editing", span("label", this.keyWords === "password" ? "Password" : "Password or PIN"), this.value),
          this.showBox, div("t-actions", f(div("btn", "Cancel"), () => back())), this.error),
        div("signin-right", this.osk)));
      this.paint();
      focus(this.osk.querySelector(".key"));
    },
    paint() {
      fill(this.value, this.reveal ? this.key : "•".repeat(this.key.length), span("caret"));
      this.showBox.classList.toggle("on", this.reveal);
    },
    onType(c) {
      this.key += c;
      if (!this.busy) this.error.textContent = ""; // #1241 r1: the wait sign stays while the key is being checked
      this.paint();
    },
    // Back erases first, as at the sign-in; on an empty field it leaves.
    onKey(action) {
      if (action !== "back" || !this.key) return false;
      this.key = this.key.slice(0, -1);
      this.paint();
      return true;
    },
    submit() {
      const self = this, tile = this.tile;
      if (this.busy) return;
      if (!this.key) { this.error.textContent = "Enter the " + this.keyWords + "."; return; }
      this.busy = true;
      fill(this.error, waitSign()); // #335: the key is being checked; the server's words or the next screen replace it
      switchTo(tile, this.key).then((s) => {
        self.busy = false;
        watchAs(s);
      }, (e) => {
        self.busy = false;
        if (e.status === 404) { toast(CS.personName(tile.name) + " isn’t on this TV any more.", true); back(); return; }
        self.error.textContent = e.message; // 401 (wrong), 403 (a grown-up must enter it), 429 (too many): the server's own words
        if (e.status === 401 || e.status === 429) { self.key = ""; self.paint(); }
      });
    },
  });
  // Add a person: the code sign-in, approved on that person's own phone. Back (or Cancel) returns to Who's watching.
  screen("whosadd", {
    show() {
      this.cancelled = false;
      this.code = div("whos-code");
      this.note = h("p", { class: "whos-note", role: "status" });
      const cancel = f(div("btn", "Cancel"), () => back());
      fill(this.el, div("whos-wrap add",
        h("img", { class: "wordmark", src: "img/wordmark.svg", alt: "Static" }),
        h("h1", null, "Add a person"),
        h("p", "whos-lead", "Each person links this TV once, with their own phone."),
        this.code, this.note, div({ class: "t-actions", "data-group": "" }, cancel)));
      focus(cancel);
      this.start("");
    },
    hide() { this.cancelled = true; },
    start(said) {
      const self = this;
      this.note.textContent = said;
      fill(this.code, span(null, "Getting a code…"));
      api("/api/auth/device/start", { method: "POST", json: { client: "Clearstream TV (" + platform + ")" }, noAuthRedirect: true }).then((d) => {
        if (self.cancelled) return null;
        // Day 21 (U21-7): a QR code of the link with its code, so their phone's camera opens it; the address and the code
        // stay beside it for a phone that can't scan.
        const qr = qrImage(d.verification_uri_complete, "QR code: scan it with their phone to link this TV");
        fill(self.code, qr, div("code-words",
          span(null, (qr ? "Scan this with their phone’s camera, or open " : "On their phone, open ") + (d.verification_uri || location.origin + "/#link") + " and enter"),
          h("b", null, d.user_code)));
        self.code.classList.toggle("has-qr", !!qr);
        const onBusy = (on) => { self.note.textContent = on ? "Your library is busy writing to its disk. This TV keeps checking…" : said; };
        return CS.pollDeviceLogin(devicePollPost, d.device_code, { interval: d.interval, expiresIn: d.expires_in, cancelled: () => self.cancelled, onBusy })
          .then((r) => {
            if (self.cancelled || r.status === "cancelled") return null;
            if (r.status === "ok") return linked(r.session);
            // A code lasts 10 minutes; a declined one is spent. A new one, saying why.
            return self.start(r.status === "denied" ? "The phone said no. Here is a new code." : "");
          });
      }, (e) => {
        if (!self.cancelled) fill(self.code, span(null, e.status === 0 ? e.message : "This TV couldn’t get a code just now. Press Cancel and try again."));
      });
    },
  });

  // A film plays for hours without a key: the player counts as use, so its end doesn't ask again.
  setInterval(() => { if (player.active) who.touch(); }, 60000);
  // The TV comes back to the front (webOS and Tizen keep the app when the TV is off): ask then, not at the next key.
  function pageHidden() { return document.hidden || document.webkitHidden; }
  function whoBack() { if (!pageHidden() && who.due()) askWho(); }
  document.addEventListener("visibilitychange", whoBack);
  document.addEventListener("webkitvisibilitychange", whoBack);

  // ---------- search ----------
  // TV team December 26: whether the person on the TV used Static on a phone in the last 30 days (their signed-in devices). Asked
  // once a Search opens, never before it shows; an answer is kept 5 minutes for that person. Any failure is "no".
  let phoneSeen = null;
  function phoneLately() {
    const user = username, now = Date.now();
    if (phoneSeen && phoneSeen.user === user && now - phoneSeen.at < 5 * 60 * 1000) return Promise.resolve(phoneSeen.yes);
    return api("/api/auth/devices", { noAuthRedirect: true }).then((list) => {
      const yes = CS.usedPhoneLately(list, Date.now());
      if (user === username) phoneSeen = { user, at: now, yes };
      return user === username && yes;
    }, () => false);
  }
  screen("search", {
    show() {
      const self = this;
      this.query = "";
      this.box = div("search-box");
      this.results = div("grid-page");
      const right = div("search-right", this.results);
      makePage(right, this.results, 120);
      // TV team December 26 (docs/TV-FINDING-AND-PLAYER.md "Easier on your phone"): one quiet line under the box for a person who
      // used Static on a phone in the last 30 days, while nothing is typed and this TV has no real keyboard. Its room is
      // kept either way, so the keyboard never moves when it comes or goes.
      this.hint = div("search-hint", "Easier on your phone");
      this.typed = false;
      this.osk = makeOsk({
        search: true,
        type: (c) => self.set(self.query + c),
        erase: () => self.set(self.query.slice(0, -1)),
        clearAll: () => self.set(""),
        doneLabel: () => "Results",
        done: () => { const first = self.results.querySelector(".f"); if (first) focus(first); },
      });
      // Day 44 (docs/TV-FINDING-AND-PLAYER.md "Day 44: the keyboard's foot"): the keyboard's foot sits level with the
      // results' second row, so the nearest pick for Down from it passed over "In your library". Down inside the keyboard
      // stays in it; past its last row it goes to the first result row's first card, and Up from that row or Left from
      // that card comes back to the key. With no results yet the focus stays put (nothing moves it when they arrive).
      // Right from a key with nothing level with it on the right (one short row of results) goes there too.
      this.cameFrom = null;
      this.osk._leave = (cur, dir) => {
        self.cameFrom = null;
        if (dir !== "down" && dir !== "right") return undefined;
        const near = (root) => CS.pickNext(cur.getBoundingClientRect(), focusables(root).filter((el) => el !== cur)
          .map((el) => ({ el, rect: el.getBoundingClientRect() })), dir);
        const next = dir === "down" ? near(self.osk) : near(null);
        if (next) { focus(next.el); return true; }
        const first = self.results.querySelector(".f");
        if (!first || !visible(first)) return false;
        self.cameFrom = cur;
        focus(first);
        return true;
      };
      fill(this.el, topbar("search"), div("search-left", this.box, this.hint, this.osk), right);
      this.set("");
      focus(this.osk.querySelector(".key"));
      loadLibrary().catch(() => null);
      phoneLately().then((yes) => { if (yes && self.hint && !self.typed && lsGet("keyboard", "") !== "1") self.hint.classList.add("on"); });
    },
    resume() {},
    onType(c) { this.set(this.query + c); },
    onKey(action) {
      if (action === "back" && this.query && this.osk.contains(nav.current)) { this.set(this.query.slice(0, -1)); return true; }
      return false;
    },
    set(q) {
      this.query = q;
      if (q) { this.typed = true; if (this.hint) this.hint.classList.remove("on"); }
      fill(this.box, q ? q : span("placeholder", "Search films and series"), span("caret"));
      clearTimeout(this.timer);
      this.timer = setTimeout(() => this.run(q), 350);
    },
    run(q) {
      const self = this, token = (this.token = {});
      CS.task(function* () {
        if (!q.trim()) {
          yield loadLibrary().catch(() => null);
          if (token !== self.token) return;
          // Day 39 (docs/TV-FINDING-AND-PLAYER.md): before a letter is typed, what the person has been watching (one row),
          // then what is new.
          const watching = watchingLib().slice(0, 6);
          self.paint({ watching: watching.map(entryFromLib),
            recent: lib.items.filter((it) => it.files.length && watching.indexOf(it) < 0).slice(0, 18).map(entryFromLib) }, "Recently added");
          return;
        }
        yield loadLibrary().catch(() => null);
        // Day 39 (docs/TV-FINDING-AND-PLAYER.md): best match first (a name that starts so before one that only holds the
        // letters; "mr robot" finds "Mr. Robot"), what the person has been watching first among equals.
        const named = CS.rankByName(lib.items, q, (it) => it.name, watchingLib()).map(entryFromLib);
        const byState = (list, state) => list.filter((e) => libState(e) === state);
        if (token === self.token) self.paint({ local: byState(named, "ready"), coming: byState(named, "downloading") }, null, true);
        const both = yield Promise.all([
          api("/api/entertainment/catalog?kind=movie&q=" + encodeURIComponent(q.trim())).catch(() => ({ items: [] })),
          api("/api/entertainment/catalog?kind=series&q=" + encodeURIComponent(q.trim())).catch(() => ({ items: [] })),
        ]);
        if (token !== self.token) return;
        const seen = {};
        named.forEach((e) => { if (e.title) seen[e.title.id] = true; });
        const hits = both[0].items.concat(both[1].items).filter((t) => !seen[t.id]).map(entryFromTitle);
        // Day 9 follow-up (U9-5): a catalog hit the library holds goes under its library head. "mr halfway s" didn't
        // match the library's name "Mr Halfway", so its catalog card said "In library" under "Not downloaded yet".
        // Day 30 (clearstream-nas/docs/UI.md "Day 30: the TV catches up"): the catalog answered a name close to the one
        // typed (its `corrected`), said once above the groups as on the web.
        const fixed = hits.length && (both[0].corrected || both[1].corrected);
        self.paint({ fixed: fixed && "Showing results for “" + fixed + "”", local: byState(named, "ready").concat(byState(hits, "ready")),
          coming: byState(named, "downloading").concat(byState(hits, "downloading")), more: byState(hits, "") }, null, false);
      }).catch((e) => toast(e.message, true));
    },
    // Three heads that each say what is true of every card under them: "In your library" (plays now), "Still downloading"
    // (in the library, not finished) and "Not downloaded yet" (day 9 follow-up, U9-5).
    paint(groups, recentLabel, pending) {
      const keepFocus = nav.current && this.results.contains(nav.current);
      // Day 44 (clearstream-nas/docs/UI.md "Day 44: nothing you aim at moves"): the catalog's answer redraws the grid
      // under a remote resting on one of your own titles; the focus stays on that title, so OK opens what was aimed at
      // (it went to the keyboard, and OK typed a letter).
      const aimed = keepFocus && nav.current._entry;
      const same = (e) => !!e && !!aimed && ((!!e.title && !!aimed.title && e.title.id === aimed.title.id) || sameItem(e.lib, aimed.lib));
      // #335 (docs/notes/tv/335-waits-you-can-see.md): the catalog's answer keeps the cards already drawn for the same entries (the
      // library's, painted while it was asked): the card under the focus is the same card, its picture and place kept.
      const drawn = new Map();
      this.results.querySelectorAll(".card").forEach((c) => { if (c._entry) drawn.set(c._entry, c); });
      clear(this.results);
      this.results._y = 0;
      this.results.style.transform = "";
      const grid = div({ class: "cards-grid", "data-group": "" }), self = this;
      grid._leave = (cur, dir) => { // day 44: back to the key Down came from (search's show)
        const from = self.cameFrom, first = grid.querySelector(".f");
        if (!from || !first || !self.osk.contains(from) || !visible(from)) return undefined;
        // Centres, not tops: tv.css scales the focused card 1.08, so its top sits 12 px above its row's.
        const mid = (el) => { const r = el.getBoundingClientRect(); return r.top + r.height / 2; };
        const topRow = Math.abs(mid(cur) - mid(first)) < 2;
        if (!((dir === "up" && topRow) || (dir === "left" && cur === first))) return undefined;
        self.cameFrom = null;
        focus(from);
        return true;
      };
      const section = (label, entries) => {
        if (!entries || !entries.length) return;
        add(grid, div("section-label", label));
        entries.forEach((e) => {
          const kept = drawn.get(e);
          drawn.delete(e);
          add(grid, kept || posterCard(e, null, undefined, true));
        });
      };
      section("You’ve been watching", groups.watching); // day 39
      if (groups.recent) section(recentLabel, groups.recent);
      if (groups.fixed) add(grid, div("section-label fixed", groups.fixed));
      section("In your library", groups.local);
      section("Still downloading", groups.coming); // day 26: your own plays now (title page), not only once finished
      section(vpn.off ? "Not in your library" : "Not downloaded yet: Get & play on its page", (groups.more || []).slice(0, 30)); // day 27
      if (!grid.firstChild) add(grid, div("section-label", pending ? "Searching…" : "No matches. Try fewer letters.", pending ? waitSign() : null));
      // #335: your own titles came first; the catalog is still being asked: the moving sign where its cards will go.
      else if (pending) add(grid, div({ class: "section-label waiting", "aria-hidden": "true" }, waitSign()));
      add(this.results, grid);
      loadImages(this.results);
      if (keepFocus) focus(Array.from(grid.querySelectorAll(".card")).filter((c) => same(c._entry))[0] || this.osk.querySelector(".key"));
    },
  });

  // ---------- title page ----------
  function openTitle(entry) {
    if (vpn.off || Date.now() - vpn.at > 10 * 60000) askVpn();
    show("title", { entry });
  }
  // Day 27 (clearstream-nas/docs/GET-AND-PLAY.md "Day 27: Get & play on the TV"): the phone's rights question before a
  // title's first Get & play, asked once per account on this TV (the web keeps its answer per account and device).
  // #325: it opens on Cancel, the safe choice; the accept is one Left away.
  function getPlay(page, target, extra) {
    if (vpn.off) return toast(CS.NO_VPN);
    const key = "rights:" + username;
    if (lsGet(key)) return page.get(target, extra);
    openModal("Before your first new title", "Titles that aren’t in your library yet are fetched from the sources you connected when you press Get & play. Only play what you have the right to download. You won’t be asked again on this TV.",
      [{ label: "I have the right: Get & play", primary: true, run: () => { lsSet(key, 1); page.get(target, extra); } }, { label: "Cancel", focus: true, run: () => {} }]);
  }
  // `catalog`: the show's listed episodes (the title page's inventory), for CS.showTarget. Day 10 (U10-4): a show's
  // file is the episode its Play offers, as on the web; null when that episode isn't on this NAS.
  // Day 26 (P0, a Hisense TV; clearstream-nas/docs/DOWNLOADS.md "Day 26: the TV plays a download"): a title whose
  // files are all still downloading plays what has arrived, as the phone's Play does. The server lists the ones this
  // account may play now in `downloading`; the TV read only `files`, so it showed "Downloading" and no Play.
  function playable(group) { return group.files.length ? group.files : group.downloading || []; }
  function bestFile(group, catalog) {
    const files = group ? playable(group) : [];
    if (!files.length) return null;
    const target = group.kind === "series" ? CS.showTarget(files, catalog) : null;
    if (target) return target.file;
    if (group.resume) return group.resume;
    if (group.kind === "series") {
      const eps = CS.sortedEpisodes(files);
      return eps.length ? eps[0].file : files[0];
    }
    return files.slice().sort((a, b) => b.media.size - a.media.size)[0];
  }
  // Day 15 (D14-9, docs/PLAY-NOW.md "Day 15: apps"): the file Play opens. bestFile, else, when a show's next episode
  // isn't on this TV's list, what CS.waitingTarget makes of the server's word on it (`display`: /display of the file
  // watched to the end): its file when the server says it's ready, or the next one on the NAS when it's missing.
  function mainFile(group, catalog, display) {
    const file = bestFile(group, catalog);
    if (file || !group || group.kind !== "series") return file;
    const w = CS.waitingTarget(CS.showTarget(group.files, catalog), catalog, group.files, display, group.resume, isGone); // day 17 apps 2; #326
    return (w && (w.file || (w.instead && w.instead.file))) || null;
  }
  // Where the player starts this file without a startAt: the newer of the server's point and this TV's unsent one
  // (P.open's rule: CS.pickProgress, then CS.resumePoint). `spot`: the saved point itself, which the button names
  // (day 11, U11-5: the web's number; the player starts a few seconds before it).
  function savedPoint(mediaId, server) {
    const progress = pickPoint(mediaId, server).progress;
    return { p: progress, at: CS.resumePoint(progress), spot: (progress && progress.position) || 0,
      updated_at: (progress && progress.updated_at) || 0 };
  }
  // CS.pickProgress over the server's answer (`server`, null when it failed) and this TV's own word: its unsent point,
  // and (day 41) the point the player saved as it closed (sent, so no longer in local storage). Day 41 round 2: the
  // player's own open read only local storage, so after the close's PUT and a failed GET the page said "Resume 5:15"
  // and the player started at 0:00. An unanswered ask has no server_time: the clock the close saved by (left.offset)
  // stands in, so a TV clock 5 minutes behind the server doesn't read its own point as from the future.
  function pickPoint(mediaId, server) {
    let local = lsJson("resume:" + username + ":" + mediaId);
    const left = CS.leftFresh(player.left, username);
    if (left && left.id === mediaId && (!local || left.played_at > local.updated_at)) {
      local = { position: left.position, duration: left.duration, updated_at: left.played_at };
    }
    if (left && (!server || !server.server_time)) {
      server = Object.assign({ position: 0, duration: 0, updated_at: 0 }, server || {}, { server_time: (Date.now() + (left.offset || 0)) / 1000 });
    }
    return CS.pickProgress(server, local, Date.now());
  }
  screen("title", {
    show(p) {
      this.entry = p.entry;
      this.season = null;
      this.picked = null; // D15-6 (day 16): a season chip the viewer chose on this page
      this.point = null;
      // Day 10 review (R10-1): the inventory and the "ready" flag belong to the show on screen. The previous show's
      // episode list fed CS.showTarget for this one until the refresh came back: Play named the wrong episode (or
      // "Next: S1 · E7 not downloaded") and, focused, acted on it; the saved point was asked for the wrong file.
      this.inventory = null;
      this.afterLast = null; // D14-9: /display of the file watched to the end, for this show only (R10-1)
      this.ready = false; // the refresh hasn't come back for this show: Play waits for it (see render)
      this.queued = false;
      warm.leave(); // day 40: another title's warm ends here
      this.stop(); // day 27: another title's Get & play wait ends here
      this.render();
      this.refresh();
    },
    hide() { this.queued = false; }, // Back withdraws a Play pressed while this title was pending.
    resume() { this.refresh(true); },
    // Day 27: Get & play waits on this page, the wait's words in its note and Cancel as its one button; Back cancels too
    // (CS.letGo: the copy this press started is cancelled, or kept paused when some of it is on the NAS) and stays here,
    // Get & play focused again. Its opening in, the player opens over this page, on the file still downloading.
    // Day 41: `extra.unattended`, the episodes played on with no key pressed, for the player's cap (the player's getGap).
    get(target, extra) {
      const self = this, entry = this.entry, t = entry.title, unattended = (extra && extra.unattended) || 0;
      this.stop();
      // #380: Get & play turns into Cancel under the focus; a quick second OK never cancels it. Only that button: a press
      // on an episode's card leaves the focus there, and a Cancel reached from it by Up and Left cancels at once (r1).
      this.took = nav.current && nav.current._k === "primary" ? Date.now() : 0;
      this.queued = false; // #380 r2: a Play pressed while the page loaded is this press now, never a later Cancel
      warm.pressed(); // day 40: the copy this page warmed is Get & play's now, not let go on leaving
      // alive(): this press, on this page, for this person (a sign-out or another person ends it).
      // Still only in cinemas (docs/GET-AND-PLAY.md): `extra.anyway`, the one press that may take a pushed-down copy.
      const gen = sessionGeneration, o = this.gp = { api: (p, q) => api(p, Object.assign({ gen }, q)), title: t, target, alive: () => self.gp === o,
        anyway: !!(extra && extra.anyway), skip: extra && extra.skip, // #280: copies that won't play (getMissing)
        say: (words) => {
          self.said = words;
          if (self.gp !== o) return;
          // #335: only the words change; the wait sign beside them (render) keeps moving, never restarted.
          const w = self.note.querySelector(".said");
          if (w) w.textContent = words; else self.note.textContent = words;
          // #380: the episode's own card says them too (the note can be off screen above the episodes).
          if (self.epSaid) self.epSaid.textContent = words;
        },
        onOffer: () => { if (self.gp === o) self.quick(o); } };
      this.gpEp = target ? { season: target.season, episode: target.episode } : null; // #380: the card it is about
      // #380: started first, so the first drawing already has the wait's first words ("Asking your sources…").
      const run = CS.getPlayRun(o);
      this.render();
      run.then((media) => {
        if (self.gp !== o) return;
        self.gp = null;
        if (media) self.said = "";
        else self.miss = !!self.said; // #155: nothing to play, the last words stay big under the button
        self.cinema = !media && !!o.cinema; // the button reads "Get & play anyway" for one press
        self.render(); // before the player, which takes the focus
        // Bugfinder #96: a fresh copy of a file gone from the server plays from where that one was (`extra.at`).
        // The catalog title carries the asked episode and the copies left out (#280), so a fresh copy that won't play
        // either offers Get another copy again, without it (docs/notes/tv/ready-copy-plays.md).
        const catalog = target ? Object.assign({}, t, { season: target.season, episode: target.episode }) : t;
        if (media) player.open(Object.assign({ media, catalog, unattended, subsOff: extra && extra.subsOff, chain: extra && extra.chain,
          skipped: extra && extra.skip }, extra && extra.at != null ? { startAt: extra.at } : {}));
      }, (e) => { if (self.gp === o) { self.gp = null; self.said = e.message; self.miss = !!e.message; self.render(); } });
    },
    stop() { CS.letGo(this.gp); this.gp = null; this.said = ""; this.miss = false; this.cinema = false; this.gpEp = null; },
    isGetting(season, episode) { return !!this.gpEp && this.gpEp.season === season && this.gpEp.episode === episode; }, // #380
    // #297 on the TV (docs/GET-AND-PLAY.md "December 28: the TV offers the quicker copy"): the slow wait's second
    // button, beside Cancel ("Taking a while — try 1080p"; CS.getPlayRun's `o.offer`). Put in or taken out without a
    // redraw, so the focus stays where it is (on Cancel: a stray OK never takes it); one Right reaches it. OK starts
    // that copy (`o.take`) and the focus goes back to Cancel, which ignores OK for TAKE_HOLD_MS (#1195 r1: a quick
    // second OK never cancels the copy just taken).
    quickBtn(o) {
      const self = this, btn = f(div("btn", o.offer.words), () => { const here = nav.current === btn; if (here && self.cancelBtn) focus(self.cancelBtn); self.took = here ? Date.now() : 0; o.take(); });
      return (this.offerBtn = btn);
    },
    quick(o) {
      const old = this.offerBtn, cancel = this.cancelBtn;
      if (old && old.isConnected && !o.offer) {
        if (nav.current === old && cancel && cancel.isConnected) focus(cancel);
        old.remove();
        this.offerBtn = null;
      } else if (o.offer && !(old && old.isConnected) && cancel && cancel.isConnected) cancel.parentNode.insertBefore(this.quickBtn(o), cancel.nextSibling);
    },
    onKey(action) {
      if (action !== "back" || !this.gp) return false;
      this.stop();
      this.render();
      return true;
    },
    refresh(quiet) {
      const self = this, entry = this.entry, t = entry.title, me = self.seq = [];
      // Day 42 round 2: the CC ✓ (renderEpisodes) is evidence of this page's last answer; until the new one, none. The
      // pills go now (Back from the player, where Off was just chosen), and a failed ask (429) brings none back.
      // Round 3: the newest refresh owns the page (me): an older one for the same page whose answers land after it
      // (Back twice, the first held, the second a 429) stops at every wait, and so brings back no CC ✓ or point.
      self.cc = null;
      self.el.querySelectorAll(".cc").forEach(x => x.remove());
      CS.task(function* () {
        yield loadLibrary(quiet).catch(() => null);
        if (t && lib.byTitle[t.id]) entry.lib = lib.byTitle[t.id];
        else if (entry.lib && entry.lib.key) entry.lib = lib.items.find(it => it.key === entry.lib.key) || entry.lib;
        // Day 41: the episode just watched, over a library that can still say the one before it (entry.lib stays the
        // library's own object: Home's focus and the player's "own page" find it by identity).
        const group = pageGroup(entry.lib); // #326: without a file the server said is gone
        let refused = ""; // day 36: a restricted person's refusal ("This one is rated R. Ask a grown-up…"), said as the server did
        // Day 9 follow-up (U9-9): the saved point of the file Play opens, as the player reads it (the server's, or this
        // TV's newer unsent one). The library list can be a minute old, and has no unsent point: the title offered
        // "Play" at 0:00 while Continue watching said "2 min left".
        // Asked alongside the rest with the inventory this page has (none on a fresh open: the files on disk stand
        // in), and asked again below when the show's own list picks another file (R10-1).
        const chosen = bestFile(group, self.inventory && self.inventory.episodes);
        const before = self.point;
        const r = yield Promise.all([
          t && t.id ? api("/api/entertainment/title/" + t.kind + "/" + t.id).catch((e) => { if (e.status === 403) refused = e.message; return null; }) : null,
          t && t.kind === "series" && entry.lib ? api("/api/library/series/" + t.id + "/episodes").catch(() => null) : null,
          // Day 41: an unanswered ask (429 on a busy server) is no answer: My List stays as this page last knew it.
          api("/api/entertainment/watchlist").catch(() => null),
          chosen ? api("/api/playback/" + chosen.media.id).catch(() => null) : null,
        ]);
        if (self.seq !== me || self.entry !== entry) return;
        if (refused) { self.said = refused; toast(refused, true); }
        const inventory = r[1] && Object.assign({}, r[1], { episodes: (r[1].episodes || []).map(cleanEpisode) });
        // Day 15 (D14-9): the next episode isn't on this TV's list of files: ask the server where it is (/display's
        // `next_status` for the file watched to the end), as Android does. Within /display's own 2.5 s bound.
        const target = group && group.kind === "series" ? CS.showTarget(group.files, inventory && inventory.episodes) : null;
        let display = null;
        // Day 17 apps 2 (docs/PLAY-NOW.md "Day 17: apps 2"): the library's resume already names that episode with the
        // server's word (`up_next`, CS.upNextStatus): no /display.
        // Day 18: not for the first episode Start over offers while the next one hasn't aired (target.upcoming).
        if (target && !target.file && target.after && !target.upcoming && !CS.upNextStatus(target, group.resume)) {
          display = yield api("/api/media/" + target.after.media.id + "/display").catch(() => null);
          if (self.seq !== me || self.entry !== entry) return;
        }
        const file = mainFile(group, inventory && inventory.episodes, display);
        let saved = r[3];
        if (file && (!chosen || chosen.media.id !== file.media.id)) {
          saved = yield api("/api/playback/" + file.media.id).catch(() => null);
          if (self.seq !== me || self.entry !== entry) return;
        }
        // Day 41: no answer for the point (429): the one this TV knows (the close's, CS.leftFresh), else the one shown.
        // Round 2: never an older point over a newer one shown (a 10:00 from the phone, then a 429: not the close's 5:15).
        const left = CS.leftFresh(player.left, username);
        const kept = file && before && before.media === file.media.id ? before : null;
        const mine = file && left && left.id === file.media.id ? Object.assign({ media: file.media.id }, savedPoint(file.media.id, null)) : null;
        if (file && saved) self.point = Object.assign({ media: file.media.id }, savedPoint(file.media.id, saved));
        else self.point = kept && (!mine || kept.updated_at >= mine.updated_at) ? kept : mine;
        if (r[0]) entry.title = cleanTitle(r[0]);
        if (inventory || !r[1] && self.inventoryFor !== (t && t.id)) self.inventory = inventory; // day 41: kept on a failed ask
        self.cc = inventory;
        self.inventoryFor = t && t.id;
        self.afterLast = display; // D14-9
        const id = entry.title && entry.title.id, list = r[2] || (self.savedFor !== id && screens.home.watchlist) || null;
        if (list) self.saved = list.some((w) => w.id === id);
        else if (self.savedFor !== id) self.saved = false;
        self.savedFor = id;
        self.ready = true;
        self.render();
        // Day 40: Get & play's copy asked for while the page is read; before a press queued below, which then owns it.
        if (!quiet) warm.title(self);
        if (self.queued) { // OK was pressed on Play while it waited: act on what Play is now
          const asked = self.queued;
          self.queued = false;
          // #380 r2: never on Cancel. An episode's Get & play pressed meanwhile drops the queue (get); this is the guard.
          if (self.primary && !self.gp && currentScreen() === self && (asked === true || group)) self.primary();
        }
        if (file && !quiet) {
          // Read the start of the file into the server's memory before Play (as the web app does). Day 40: from where
          // Play starts (its resume point), as a Continue card's warm does.
          const at = self.point && self.point.media === file.media.id ? Math.floor(self.point.at) : 0;
          api("/api/media/" + file.media.id + "/warm" + (at ? "?at=" + at : ""), { method: "POST" }).catch((e) => {
            // Bugfinder #326: the server says the file Play would open is gone ("File is missing"). A show's page asks
            // again without it, so Play offers the next one that is here, or Get & play, before anyone presses it.
            // Only the server's own words: a plain 404 (an older server without the route) says nothing about the file.
            if (!e || e.status !== 404 || !/File is missing/.test(e.message || "") || group.kind !== "series") return;
            goneFiles.set(file.media.id, Date.now());
            if (self.seq === me && self.entry === entry && currentScreen() === self) self.refresh(true);
          });
          // Bugfinder #273 (README "December 27: the check's words are the administrator's"): no Library health line
          // here for anyone; the check's own words are on the web's Library health page.
        }
      }).catch((e) => {
        toast(e.message, true);
        if (self.seq === me && !self.ready && self.entry === entry) { self.ready = true; self.queued = false; self.render(); }
      });
    },
    render() {
      const self = this, entry = this.entry, t = entry.title || {}, group = entry.lib;
      const shown = pageGroup(group); // day 41: with the point just watched; #326: without a gone file
      // #325: under an open dialog the place to keep is the one its Back returns to, not the dialog's button.
      const under = modal && modal.el.contains(nav.current) ? modal.prevFocus : nav.current;
      const keepIndex = focusables(this.el).indexOf(under);
      // #335 (docs/notes/tv/335-waits-you-can-see.md): the late answer keeps the focus on the same button, chip or episode (`_k`),
      // not on whatever now stands at its index (My List became Start over when Resume came with the saved point).
      const keepKey = keepIndex >= 0 ? under._k : null;
      // Bug 161: a redraw (the refresh after Back from the player) keeps the backdrop and the episode pictures it
      // already shows, by address: a new backdrop faded in again and each new picture was blank until it decoded.
      const url = t.backdrop ? art(t.backdrop.replace("/background/medium/", "/background/large/"), 1920) : "";
      let backdrop = this.el.querySelector(".backdrop");
      this.keptPics = new Map();
      this.el.querySelectorAll(".ep .thumb > img").forEach((p) => {
        if (p.complete && p.naturalWidth && !this.keptPics.has(p.getAttribute("src"))) this.keptPics.set(p.getAttribute("src"), p);
      });
      if (!backdrop || !url || backdrop._url !== url) {
        backdrop = div("backdrop");
        if (url) {
          const pic = h("img", { alt: "" });
          pic.onload = () => backdrop.classList.add("show");
          pic.src = url;
          pic.onerror = () => { pic.onerror = null; pic.src = art(t.backdrop, 1920); };
          add(backdrop, pic);
          backdrop._url = url;
        }
      }
      const page = div("title-page");
      const viewport = div("title-viewport", page);
      makePage(viewport, page, 120);
      const actions = div({ class: "t-actions", "data-group": "" });
      const catalog = this.inventory && this.inventory.episodes;
      const target = group && group.kind === "series" ? CS.showTarget(playable(shown), catalog) : null;
      // D14-9: the next episode not on this TV's list, by the server's word (CS.waitingTarget); null when it is.
      const waiting = group && group.files.length ? CS.waitingTarget(target, catalog, shown.files, this.afterLast, shown.resume, isGone) : null;
      if (waiting && vpn.off) waiting.noVpn = CS.NO_VPN;
      const off = vpn.off || !!(waiting && waiting.noVpn); // nothing can fetch it: words, no Get & play
      const file = mainFile(shown, catalog, this.afterLast);
      const instead = waiting && !waiting.file && waiting.instead; // missing: Play offers the next one on the NAS
      const ahead = CS.airsNext(target, waiting); // day 18: the next episode hasn't aired
      this.note = div("t-note");
      this.primary = null;
      this.getting = null; // day 40: what Get & play would get (warm.title)
      // Day 27: not on this NAS, Get & play (a show from its first episode); `ep` the episode, or null for a film.
      const getBtn = (ep) => {
        this.getting = { ep };
        const anyway = this.cinema && !ep; // still only in cinemas: one press may take a pushed-down copy
        return f(div("btn primary", icon("play"), anyway ? "Get & play anyway" : "Get & play", ep ? span("sub", CS.episodeShort(ep)) : null),
          this.primary = () => getPlay(self, ep, anyway ? { anyway: true } : undefined));
      };
      const first = !group && t.kind === "series" && (t.episodes || []).filter((e) => e.season > 0).sort((a, b) => a.season - b.season || a.episode - b.episode)[0];
      if (this.gp) {
        add(actions, this.cancelBtn = keyed(f(div("btn primary", "Cancel"), this.primary = () => { if (Date.now() - (self.took || 0) < TAKE_HOLD_MS) return; self.stop(); self.render(); }), "primary"));
        // #380 r1/r2: the hold is for a Cancel that came under the focus (from the button it replaced, or its redraw).
        // Arriving from anything else (a key, the Magic Remote's pointer) is a deliberate move: OK cancels at once.
        this.cancelBtn._onfocus = (from) => { if (!from || from._k !== "primary") self.took = 0; };
        if (this.gp.offer) add(actions, keyed(this.quickBtn(this.gp), "quicker")); // #297: the quicker copy, beside Cancel
      } else if (!this.ready && (file || target || !group)) {
        // R10-1: which episode Play opens, and from where, waits for the show's own list and saved point (1-2 s).
        // A press meanwhile is kept and acted on when they arrive; nothing plays from a guess. Review: nor downloads: a
        // title not on the NAS (no group) drops it, so a button reading Play never starts a Get & play.
        add(actions, keyed(f(div("btn primary pending", icon("play"), "Play", span("sub", "Loading…", waitSign())),
          // #1241 r1: a page drawn before the library said whether it has the title (a My List film) keeps the press too,
          // then plays it only if it is on the NAS (ready, below).
          () => { self.queued = group ? true : "owned"; }), "primary"));
      } else if (ahead) {
        // Day 18 (clearstream-nas/docs/PLAY-NOW.md "Day 18: apps", item 2; the web's U17-10): the episode after the one
        // watched to the end hasn't aired. The big button said "Play S1 E1", so one stray OK restarted the show. It now
        // says when the next one airs and plays nothing (dimmed; it keeps the first focus, so a stray OK says the words
        // again rather than starting anything). Start over (or "Resume S1 E1" when S1 E1 is part-watched) is the
        // deliberate way back, beside it. S1 E1 not on this TV: that press says so, as the "Next:" button does.
        const words = CS.airsWords(ahead, Date.now());
        const start = ahead.start, startFile = start && start.file;
        const startLabel = start ? CS.episodeShort(start) : "";
        const own = startFile && this.point && this.point.media === startFile.media.id;
        const resumeAt = !startFile ? 0 : own ? this.point.at : CS.resumePoint(startFile);
        const spot = resumeAt ? (own ? this.point.spot : startFile.position) : 0;
        const how = !startFile ? startLabel + " isn’t in your library yet. Download it from Static on your phone or computer."
          : resumeAt ? "Resume plays " + startLabel + " from " + CS.fmtTime(spot) + "." : "Start over plays the show again from " + startLabel + ".";
        this.primary = () => toast(words.said);
        const main = div({ class: "btn primary disabled", "data-primary": "upcoming", "aria-disabled": "true" }, words.label);
        add(actions, keyed(f(main, this.primary), "primary"));
        if (start) {
          add(actions, f(div({ class: "btn", "data-row": "start-over" }, icon(resumeAt ? "play" : "refresh"), resumeAt ? "Resume" : "Start over",
            resumeAt ? span("sub", startLabel) : null),
            () => (startFile ? player.open(Object.assign({ media: startFile.media, group }, resumeAt ? {} : { startAt: 0 })) : toast(how))));
        }
        this.note.textContent = words.said + (start ? " " + how : "");
      } else if (!file && target) {
        // Day 10 (U10-4): the episode after the one watched last isn't on this NAS.
        // Day 15 (D14-9): the server's word decides the words: on its way (with how far), not aired, or not here.
        // Day 27: not here is the web sheet's Get & play of that episode; on its way or not aired, the button plays nothing.
        const heading = CS.episodeShort(target);
        const how = CS.waitingWords(waiting) || heading + " isn’t in your library yet. " + (off ? CS.NO_VPN : CS.GET_WAIT);
        const state = waiting && waiting.state;
        const sub = state === "downloading" ? "downloading" + (typeof waiting.progress === "number" && waiting.progress > 0 && waiting.progress < 1 ? " · " + Math.floor(waiting.progress * 100) + " %" : "")
          : state === "upcoming" ? "not aired yet" : off ? "not in your library" : null;
        this.primary = () => toast(how);
        add(actions, keyed(sub ? f(div("btn primary", "Next: " + heading, span("sub", sub)),
          this.primary) : getBtn(target), "primary"));
        this.note.textContent = how;
      } else if (file) {
        // The player's own rule (CS.resumePoint) decides Resume or Play; it starts a few seconds before the saved
        // point. Day 11 (U11-5): the button names the saved point, in the web sheet's form ("Resume S2 E2 · 0:54").
        // It named the start ("S2 · E2 · from 0:51"), so the web and the TV gave the same spot two numbers.
        const own = this.point && this.point.media === file.media.id;
        const resumeAt = own ? this.point.at : CS.resumePoint(file);
        const spot = resumeAt ? (own ? this.point.spot : file.position) : 0;
        // "S1 E1", the web sheet's form in the main button (day 11, U11-5)
        const ep = instead || target || (group.kind === "series" && CS.episodeOf(file)), epLabel = ep ? CS.episodeShort(ep) : "";
        if (instead) this.note.textContent = CS.waitingWords(waiting); // D14-9: "S1 E4 isn't in your library yet, so Play starts S2 E1…"
        // D15-7 (day 16): S1 E4 still downloading, and the server says it plays now: Play opens it; say how far.
        else if (waiting && waiting.state === "downloading") this.note.textContent = CS.waitingWords(waiting);
        // Day 26: still downloading, in the server's words for this account ("Ready to play": a ready-ahead opening).
        else if (!group.files.length) this.note.textContent = file.label === "Ready to play" ? "Ready to play." : (file.label || "Downloading")
          + (file.progress > 0 && file.progress < 1 ? " · " + Math.floor(file.progress * 100) + " %" : "") + ". You can watch what has downloaded so far.";
        const sub = CS.resumeLabel(epLabel, spot);
        add(actions, keyed(f(div("btn primary", icon("play"), resumeAt ? "Resume" : "Play",
          sub ? span("sub", sub) : null),
          this.primary = () => player.open({ media: file.media, group,
            seen: resumeAt && { position: spot, duration: file.duration, updated_at: own && this.point.updated_at } })), "primary")); // round 4: the point named
        if (resumeAt) add(actions, keyed(f(div("btn", icon("refresh"), "Start over"), () => player.open({ media: file.media, group, startAt: 0 })), "start"));
        if (group.kind !== "series" && group.files.length > 1) {
          add(actions, keyed(f(div("btn", "Versions", span("sub", String(group.files.length))), () => self.versions()), "versions"));
        }
      } else if (!group && t.id && (t.kind !== "series" || first)) {
        if (!off) add(actions, keyed(getBtn(first || null), "primary"));
        this.note.textContent = "Not in your library yet. " + (off ? CS.NO_VPN : CS.GET_WAIT);
      } else {
        // Day 9 follow-up (U9-5): a library title still downloading said "Not in your library yet" under its own
        // "In your library" pill.
        // Day 26: not "Downloading … now": the download may be paused or stuck (another account's, whose state isn't said).
        // Day 27: a show not on the NAS whose catalog lists no episodes has nothing Get & play could ask for.
        this.note.textContent = libState(entry) === "downloading" ? "Its download hasn’t finished yet. It plays on this TV once it has."
          : t.id ? "Not in your library yet." : "This title has no playable file.";
      }
      if (this.said) this.note.textContent = this.said; // day 27: Get & play's words, while it waits and after it stopped
      // #335: Get & play's wait ("Asking your sources for a copy…" can stand 25 s) has the moving sign beside its words.
      if (this.gp) fill(this.note, span("said", this.note.textContent), waitSign());
      // Bugfinder #155 (README "December 25: no copy found, read from the sofa"): a Get & play that found nothing to play
      // said so in the small grey note; its answer is big, bright and boxed, and read out (role=status), until a new press.
      if (this.said && this.miss) { this.note.className = "t-note miss"; this.note.setAttribute("role", "status"); }
      if (t.id) {
        add(actions, keyed(f(div("btn", icon(this.saved ? "check" : "plus"), this.saved ? "On My List" : "My List"), () => self.toggleList()), "list"));
      }
      const head = div("t-head",
        h("h1", null, entry.name || t.title),
        // Day 12 (U12-5): the web's count, specials named apart ("6 episodes + 1 special"), not the files.
        metaEl({ title: t, lib: group, year: entry.year || t.year }, group ? [group.kind === "series" ? CS.episodeCount(CS.libraryEpisodes(group.files, this.inventory)) : ""].filter(Boolean) : [], ratedOf(t)),
        t.description ? h("p", "desc", t.description)
          // #335: a library title has no description until the title's answer: its place is kept (four grey lines, a
          // usual description's length), so the buttons under it stay about where they are when it arrives.
          : !this.ready && t.id ? div({ class: "desc desc-wait", "aria-hidden": "true" }, h("i"), h("i"), h("i"), h("i")) : null,
        actions, this.note,
        t.cast && t.cast.length ? div("t-people", "With " + t.cast.slice(0, 4).join(", ") + (t.directors && t.directors.length ? " · Directed by " + t.directors.join(", ") : "")) : null);
      add(page, head);
      if (group && group.kind === "series") this.renderEpisodes(page, shown, ahead || instead || target); // D15-6: the button's episode (day 18: the one that airs)
      // Day 40 (README "Day 40: a show not in the library lists its episodes"): one not here has its rail too, from the
      // show's own list (`episodes` in the title it just fetched, so once ready), opening on Get & play's season.
      else if (!group && t.kind === "series" && this.ready) this.renderEpisodes(page, null, first);
      fill(this.el, backdrop, div("shade"), viewport);
      if (currentScreen() !== this) return; // A late title reply after Back must not clear Home's focus.
      const items = focusables(this.el);
      focus((keepKey && items.find((x) => x._k === keepKey)) || items[keepIndex >= 0 ? Math.min(keepIndex, items.length - 1) : 0] || null);
    },
    renderEpisodes(page, group, main) {
      const self = this, t = this.entry.title || {};
      const local = CS.sortedEpisodes(group ? group.files : []);
      this.epSaid = null; // #380: the words on the card of the episode being fetched (o.say)
      // The library's list (with what is here); without it, the catalog's (the title's `episodes`), as the web's list.
      const meta = this.inventory && this.inventory.episodes || t.episodes || [];
      // Day 40: nothing of the show here: no chip dimmed, no card dimmed, no "Not downloaded" on every card (the web's
      // day 37 rule: it says nothing that is true of the whole show on each row).
      const none = !local.length;
      const seasons = new Set(local.map(e => e.season));
      for (const e of meta) if (e.season > 0) seasons.add(e.season);
      const list = Array.from(seasons).sort((a, b) => a - b);
      if (!list.length) return;
      // The season Play's episode is in (day 10). Day 16 (D15-6): of the episode the main button is about (`main`: S1 E4
      // on its way, or S2 E1 that plays instead of a missing S1 E4), on every draw until a chip is picked. The season
      // stuck at the first draw's, made before the show's own list came: from the files alone, S1 E3's next is S2 E1.
      this.season = CS.openingSeason(list, main, this.picked);
      const chips = div({ class: "seasons", "data-group": "" });
      list.forEach((s) => {
        const have = local.some(e => e.season === s);
        // Day 28 round 2: one line each (8 seasons wrapped "Season / 1"); a season with nothing here is dimmed, not
        // "· none here"; past 8 seasons a chip is "S9".
        const chip = keyed(f(div({ class: "chip" + (s === self.season ? " current" : "") + (have || none ? "" : " none") }, (list.length > 8 ? "S" : "Season ") + s), () => {
          self.season = self.picked = s;
          self.render();
          focus(self.el.querySelector(".chip.current"));
        }), "season " + s);
        add(chips, chip);
      });
      add(page, chips);
      const rail = div("rail");
      const byNumber = {};
      for (const e of meta) if (e.season === this.season) byNumber[e.episode] = e;
      for (const {season, episode, file} of local) if (season === this.season) {
        byNumber[episode] = Object.assign({ season, episode, title: "" }, byNumber[episode], { local: file });
      }
      // Day 40 P0 (README "Day 40: every episode has its picture and its synopsis"). An episode not on the NAS showed
      // a bare "E3" and the words "Not downloaded" in place of its synopsis, though the show's list
      // (/api/library/series/ID/episodes) carries both: `still` (TMDB's picture, asked of this server, never of TMDB:
      // art()) and `overview`. As the web's list (app.js epThumb): the file's own frame when it is here, else the
      // catalog's still, else a calm placeholder, the show's backdrop dimmed under a film mark (also where a still
      // fails to load). Where it is says one quiet line, and the synopsis follows, two lines.
      const back = (this.entry.title && this.entry.title.backdrop) || "", unaired = (x) => x.released && new Date(x.released) > new Date();
      Object.keys(byNumber).map(Number).sort((a, b) => a - b).forEach((n) => {
        const e = byNumber[n];
        const fileHere = e.local || null;
        const thumb = div("thumb", span("num", "E" + n));
        const blank = () => {
          if (thumb.querySelector(".ph")) return;
          thumb.insertBefore(div("ph", back ? img(art(back, 480), "ph-bg") : null, icon("film", "ph-mark")), thumb.firstChild);
        };
        const pic = fileHere ? "/api/media/" + fileHere.media.id + "/thumbnail?v=" + encodeURIComponent(fileHere.media.mtime)
          : art(e.still, 480);
        const kept = pic && self.keptPics && self.keptPics.get(pic); // bug 161: already drawn and loaded
        if (kept) self.keptPics.delete(pic);
        if (pic) thumb.insertBefore(kept || img(pic, "", fileHere ? null : blank), thumb.firstChild);
        else blank();
        if (fileHere && fileHere.position > 5 && fileHere.duration) {
          add(thumb, div("progress", h("i", { css: { width: Math.min(100, 100 * fileHere.position / fileHere.duration) + "%" } })));
        }
        // Day 42 (docs/SUBTITLE-WARMUP.md), round 2: the owner's tiny CC ✓ beside the words. Only on this refresh's
        // answer (self.cc), for the one file Play opens (this row's media_ids exactly [its id]), subtitle_ready strictly
        // true, in a known two-letter language (not und, blank or any other type). And only while the kept pick (the
        // player's ":subs") under every name the player may key the show by (the library's raw title, the page's
        // decoded one) is none or exactly that language not forced: Off, another language, forced or unreadable hide it.
        const soon = unaired(e), l = e.subtitle_language, p = JSON.stringify({ language: l, forced: false });
        const where = fileHere ? (fileHere.duration ? CS.fmtTime(fileHere.duration) : "")
          : soon ? "Coming " + new Date(e.released).toDateString().slice(4) : none ? "" : vpn.off ? "Not in your library" : "Get & play";
        // #380 (a TV, 12-28: OK pressed 4 times in 8 s on an episode not here, and nothing on its card changed): the
        // episode Get & play is getting says so on its own card, the wait's words with its moving sign; the note
        // under the main button can be off screen above the episodes. A press that found nothing says why there.
        const mine = !fileHere && !soon && self.isGetting(e.season, n), getting = mine && !!self.gp;
        const card = div({ class: "ep" + (fileHere || none ? "" : " missing") + (getting ? " getting" : "") }, thumb,
          div("body", h("b", null, n + ". " + (e.title || "Episode " + n)),
            getting ? h("i", "where", waitSign(), self.epSaid = span("said", self.said))
            : mine && self.miss ? h("i", "where missed", self.said)
            : where ? h("i", "where", where, fileHere && self.cc && fileHere.media.id == e.media_ids && true === e.subtitle_ready &&
              l == /^[a-z]{2}$/.exec(l) && CS.languageName(l) != (l || "") && [self.entry.lib.title || t, t].every(n =>
              n.title && lsGet(audioShowKey(n, "series") + ":subs", p) == p)
              && span({ class: "cc", role: "img", "aria-label": "Subtitles ready" }, "CC ✓")) : null,
            e.overview ? span("syn", e.overview) : null));
        // Day 27: an episode not here is its Get & play; one not aired yet says so.
        add(rail, keyed(f(card, fileHere ? () => { self.stop(); player.open({ media: fileHere.media, group: self.entry.lib || group }); }
          // #380: OK again on the episode being fetched starts nothing again (it threw the press's copies and their race
          // away, and its 45 s clock started over); the wait goes on, and Cancel or Back ends it. Another one switches.
          : soon ? () => toast(where + ".") : () => { if (!(self.gp && self.isGetting(e.season, n))) getPlay(self, { season: e.season, episode: n }); }),
          "episode " + e.season + " " + n));
        // Day 40: the focus resting on an episode warms it (its resume point, or the local index's copy) and the next
        // one when that isn't here yet, the episode a binge goes to.
        const after = byNumber[n + 1];
        if (fileHere || (t.id && !soon)) card._warm = () => {
          if (fileHere) warm.file(fileHere.media.id, CS.resumePoint(fileHere));
          else warm.prefetch(t, { season: e.season, episode: n });
          if (fileHere && t.id && after && !after.local && !unaired(after)) warm.prefetch(t, { season: e.season, episode: n + 1 });
        };
      });
      add(page, div({ class: "row ep-rail", "data-group": "" }, makeRail(div("rail-viewport", rail), rail)));
    },
    versions() {
      const group = this.entry.lib;
      openModal("Choose a version", "", group.files.map((file) => ({
        label: (file.media.rel_path.split("/").pop() || file.media.title).slice(0, 38) + " · " + CS.fmtBytes(file.media.size),
        run: () => player.open({ media: file.media, group }),
      })).concat([{ label: "Cancel", run: () => {} }]));
    },
    toggleList() {
      const self = this, t = this.entry.title;
      const was = this.saved;
      this.saved = !was;
      this.render();
      api("/api/entertainment/watchlist/" + t.kind + "/" + t.id, { method: was ? "DELETE" : "PUT" }).then(() => {
        toast(was ? "Removed from My List." : "Added to My List.");
      }, (e) => {
        self.saved = was;
        self.render();
        toast(e.message, true);
      });
    },
  });

  // ---------- Day 40: TV warm-ups (apps/tv-web/README.md "Day 40: TV warm-ups") ----------
  // People at a TV read the synopsis and look around before they choose. A card the focus rests on (700 ms), an
  // episode it rests on (EP_DWELL) and the title page being read are each a warm-up, so Play starts from memory or a
  // copy already asked for. A library file: its resume point read into the server's memory (POST
  // /api/media/{id}/warm?at=). A title not on the NAS: the local index asked for it (releases?prefetch=true, never a
  // public source); the title page then asks Get & play's own lookup (play=true), which starts the copy Play would
  // take (app/greedy.py, one per account), re-asked every minute while it is read, and cancelled (DELETE
  // /api/entertainment/warm) when it is left without a press. That lookup waits for the rights answer: before it,
  // only the local index. Scrolling a rail never floods anything: a warm only after the focus rests, 2 at once, 12 a
  // minute, each the once per 5 min; none while signed out, in the player or with the page hidden.
  const warm = (function () {
    const EP_DWELL = 1000;
    const W = { timer: 0, live: 0, times: [], seen: {}, gen: 0, sheet: null };
    function quiet() { return !username || pageHidden() || player.active; }
    function ask(key, path, opts) {
      if (W.gen !== sessionGeneration) { W.gen = sessionGeneration; W.seen = {}; W.times = []; W.live = 0; } // round 5: an old one's in flight never settle
      const now = Date.now();
      W.times = W.times.filter((at) => now - at < 60000);
      if (quiet() || (W.seen[key] && now - W.seen[key] < 5 * 60000) || W.live >= 2 || W.times.length >= 12) return false;
      W.seen[key] = now;
      W.times.push(now);
      W.live++;
      const done = () => { W.live--; };
      (typeof path === "function" ? path() : api(path, opts)).then(done, done);
      return true;
    }
    function file(id, at) {
      at = Math.floor(at || 0);
      return ask("m:" + id + ":" + at, "/api/media/" + id + "/warm" + (at ? "?at=" + at : ""), { method: "POST" });
    }
    function releases(t, ep) {
      return "/api/entertainment/releases/" + t.kind + "/" + t.id + "?" + (ep ? "season=" + ep.season + "&episode=" + ep.episode + "&" : "");
    }
    function prefetch(t, ep) {
      if (vpn.off) return false;
      return ask("r:" + t.kind + ":" + t.id + (ep ? ":" + ep.season + ":" + ep.episode : ""), releases(t, ep) + "wait=0&prefetch=true");
    }
    function firstAired(t) {
      const now = Date.now();
      return (t.episodes || []).filter((e) => e.season > 0 && (!e.released || new Date(e.released).getTime() <= now))
        .sort((a, b) => a.season - b.season || a.episode - b.episode)[0] || null;
    }
    // What a card's warm is: the file Play or Continue opens, at its point; else the title's copy from the local index.
    function card(entry) {
      if (entry.resume) {
        const r = entry.resume;
        return () => file(r.media.id, CS.resumePoint(r));
      }
      const t = entry.title;
      // A show's next episode not on the NAS (Continue's next-up card): that episode, even with the show in the library.
      if (entry.nextUp && t && t.id) return () => prefetch(t, { season: entry.nextUp.season, episode: entry.nextUp.episode });
      const pick = entry.lib && bestFile(entry.lib, null);
      if (pick) return () => file(pick.media.id, 0); // Play's file from its start (a point it has is Continue's card)
      if (!t || !t.id || entry.lib) return null;
      if (t.kind !== "series") return () => prefetch(t, null);
      const first = firstAired(t);
      if (first) return () => prefetch(t, first);
      if (vpn.off) return null;
      // A show's card lists no episodes: its title (which the title page then has at once), then its first episode.
      return () => ask("t:" + t.id, () => api("/api/entertainment/title/series/" + t.id).then((full) => {
        const ep = full && firstAired(full);
        if (ep && !quiet()) prefetch(t, ep);
      }));
    }
    function focused(el) {
      clearTimeout(W.timer);
      const job = el && (el._warm || (el._entry && card(el._entry)));
      if (!job || quiet()) return;
      W.timer = setTimeout(() => { if (nav.current === el) job(); }, el._warm ? EP_DWELL : 700);
    }
    // The title page, once its refresh is in: Get & play's lookup for what its button would get (page.getting), kept
    // alive while it is read. Its rights answer not given yet: the local index only.
    function title(page) {
      leave();
      const t = page.entry.title, g = page.getting;
      if (!g || !t || !t.id || quiet()) return;
      const s = W.sheet = { entry: page.entry, who: username, pressed: !!page.gp, play: !!lsGet("rights:" + username), at: Date.now(), timer: 0 };
      const path = releases(t, g.ep) + (s.play ? "play=true&wait=0" : "wait=0&prefetch=true");
      api(path).catch(() => null);
      if (!s.play) return;
      s.timer = setInterval(() => {
        if (W.sheet !== s || Date.now() - s.at > 10 * 60000) { clearInterval(s.timer); return; }
        if (!quiet() && screens.title.el.classList.contains("active")) api(path).catch(() => null);
      }, 60000);
    }
    function pressed() { if (W.sheet) W.sheet.pressed = true; }
    // The title page left (another screen, another title, a sign-out): its copy let go unless Get & play was pressed.
    function leave() {
      const s = W.sheet;
      W.sheet = null;
      if (!s) return;
      clearInterval(s.timer);
      if (s.play && !s.pressed && s.who === username) api("/api/entertainment/warm", { method: "DELETE" }).catch(() => {});
    }
    function screen(name) {
      clearTimeout(W.timer);
      if (name !== "title") leave();
    }
    return { focused, file, prefetch, title, pressed, leave, screen, EP_DWELL };
  })();

  // ---------- greedy cache storage ----------
  const cache = { store: null, budget: 0, quota: null, usage: null, source: "" };
  function estimateStorage() {
    return new Promise((resolve) => {
      try {
        if (navigator.storage && navigator.storage.estimate) {
          navigator.storage.estimate().then((e) => resolve({ quota: e.quota, usage: e.usage, source: "StorageManager" }), () => resolve(null));
          return;
        }
        const legacy = navigator.webkitTemporaryStorage;
        if (legacy && legacy.queryUsageAndQuota) {
          legacy.queryUsageAndQuota((usage, quota) => resolve({ quota, usage, source: "webkitTemporaryStorage" }), () => resolve(null));
          return;
        }
      } catch (e) { /* unavailable */ }
      resolve(null);
    });
  }
  function setupCache() {
    return CS.task(function* () {
      if (!cache.store && window.indexedDB) {
        const store = new CS.IdbStore(window.indexedDB);
        try { yield store.open(); cache.store = store; } catch (e) { cache.store = null; }
      }
      const est = yield estimateStorage();
      cache.quota = est ? est.quota : null;
      cache.usage = est ? est.usage : null;
      cache.source = est ? est.source : "unknown";
      cache.budget = cache.store ? CS.chooseBudget({ choice: lsGet("budget", "auto"), quota: cache.quota, usage: cache.usage, ours: cache.store.usage() }) : 0;
      try { if (navigator.storage && navigator.storage.persist) navigator.storage.persist().catch(() => {}); } catch (e) { /* optional */ }
      window.__csTvCache = cache;
      return cache;
    });
  }
  function greedyOn() { return lsGet("greedy", "on") !== "off"; }

  // ---------- player ----------
  screen("player", { show() {} });
  const player = (function () {
    const P = { active: false };
    let el, video, subsEl, osdTop, osdBottom, titleEl, subEl, scrub, track, cachedEl, playedEl, knob, targetEl, bubble,
      times, buttons, playBtn, audioBtn, subsBtn, qualityBtn, episodesBtn, nextBtn, centerIcon, spinner, noteEl, upnext, menuEl, endEl, ratingEl, skipEl;
    // Count this episode provisionally. A resume or real input makes it partial.
    // Once the question is visible, navigation alone must never restart autoplay.
    function present() {
      keyAt = Date.now(); chain = 0;
      if (!s) return;
      s.unattended = 0; s.asked = false;
    }
    function asking() {
      return s.ask || (s.ask = s.unattended >= 2);
    }
    let s = null; // the current playback
    let keyAt = Date.now(), chain = 0; // #110: last key pressed in the player, and the autoplays since
    let plane = null; // day 38: the shell's player driving `video` (CS.nativePlane), while planeOn()
    // Day 38: the picture is the shell's, under the page; the page is see-through while it plays (tv.css "native-plane").
    function planeFor(on) {
      if (!on === !plane) return;
      if (plane) { plane.stop(); plane.detach(); plane = null; window.__csPlane = null; return; }
      plane = CS.nativePlane(video, shell, (name) => video.dispatchEvent(new Event(name)),
        (shown) => document.documentElement.classList.toggle("native-plane", shown));
      window.__csPlane = (report) => {
        if (!plane) return;
        const current = plane.receive(typeof report === "string" ? JSON.parse(report) : report);
        // Pause acknowledges the exact frame without another timeupdate.
        if (current && s && s.sub && video.paused) drawSubs();
      };
    }
    let osdTimer = null, peekTimer = null, ratingTimer = null, skipArmTimer = null;
    // Day 40: the seek bubble shows the frame it aims at, from the server's scrub thumbnails (docs/TRICKPLAY.md).
    // Asked once per viewing, 4000 ms after the picture first plays, so it never stands in front of a start, a seek
    // or a Get & play; a 202 (not drawn yet), a 404 or no answer leaves the bubble as it always was. THUMB_W fits the
    // 300 px bubble (tv.css .scrub-thumb).
    const THUMB_W = 288;
    const PLACE_SLACK = 0.5; // #204: s of slack between the held place and where playback is back (placeHeld)
    const sheets = new CS.TrickplaySheets(() => (typeof Image === "function" ? new Image() : null), () => {
      if (s && s.tp && acc.target != null) renderBar();
    }, 3);
    const acc = new CS.SeekAccumulator({
      onCommit: (t) => seekTo(t),
      onChange: () => renderBar(),
      holdFor: () => startHold(), // day 12: the start limit (startHold)
    });

    function horizontal(change) {
      return dir => {
        if (dir !== "left" && dir !== "right") return false;
        change(dir === "left" ? -1 : 1);
        return true;
      };
    }
    function hide(el, on = true) { el.classList.toggle("hidden", on); }
    function build() {
      el = screens.player.el;
      el.addEventListener("mousedown", present);
      video = h("video", { preload: "auto" });
      subsEl = div("subs");
      titleEl = h("h1");
      subEl = div("sub");
      osdTop = div("osd-top", titleEl, subEl);
      cachedEl = h("div");
      playedEl = div("played");
      knob = div("knob");
      targetEl = div("target hidden");
      bubble = div("scrub-bubble hidden");
      track = div("track", cachedEl, playedEl);
      // Day 9 follow-up (U9-8, a day-8 finding): the four OSD controls drawn as icons alone say what they are.
      scrub = f(div({ class: "scrub", "aria-label": "Playback position" }, track, knob, targetEl, bubble), () => {
        if (acc.target != null) acc.commit();
        else togglePlay();
      });
      const seekBy = horizontal(by => acc.nudge(by, now(), total(), P.repeat));
      // Subtitles first (docs/TV-FINDING-AND-PLAYER.md): Down from the bar with no place yet in the row lands on Play,
      // one Left of Subtitles, never on what sits under the bar's middle (Start over: one OK lost the person's place).
      scrub._move = (dir) => {
        const was = nav.memory.get(buttons);
        if (dir !== "down" || was && buttons.contains(was) && visible(was)) return seekBy(dir);
        focus(playBtn);
        return true;
      };
      times = div("times");
      playBtn = f(div({ class: "osd-btn", "aria-label": "Pause" }, icon("pause")), togglePlay);
      const back10 = f(div({ class: "osd-btn", "aria-label": "Back 10 seconds" }, icon("back-10")), () => acc.nudge(-1, now(), total(), false));
      const fwd10 = f(div({ class: "osd-btn", "aria-label": "Forward 10 seconds" }, icon("fwd-10")), () => acc.nudge(1, now(), total(), false));
      // Day 39 (docs/TV-FINDING-AND-PLAYER.md): Start over, Audio, Subtitles and Quality are round icons whose name
      // shows under the one with the focus (`.cap`, drawn out of the row so nothing moves); Next episode keeps its
      // words, last on the right.
      const capBtn = (name, glyph, run) => f(div({ class: "osd-btn round", "aria-label": name }, icon(glyph), span("cap", name)), run || (() => openMenu(name)));
      episodesBtn = capBtn("Episodes", "tv", openEpisodes);
      audioBtn = capBtn("Audio", "music");
      subsBtn = capBtn("Subtitles", "subtitles");
      qualityBtn = capBtn("Quality", "settings"); // day 9
      hide(audioBtn); // holdPlace shows it once a title's playback-info lists two languages
      const restartBtn = capBtn("Start over", "refresh", () => seekTo(0));
      nextBtn = f(div("osd-btn next hidden", icon("skip-next"), span(null, "Next episode")), nextPressed);
      // Subtitles first (docs/TV-FINDING-AND-PLAYER.md "Subtitles first", December 26): Subtitles is one Right from Play
      // (3 presses from a playing film, was 6 to 8), Audio next to it; Start over stays clear of Audio, so one press
      // too many never loses the person's place. Nothing in this group comes or goes while the row is in sight
      // (holdPlace).
      buttons = div({ class: "osd-buttons", "data-group": "", "data-along": "" }, playBtn, subsBtn, audioBtn, back10, fwd10, restartBtn,
        div("osd-gap"), episodesBtn, qualityBtn, nextBtn);
      osdBottom = div("osd-bottom", scrub, div("osd-meta", times), buttons);
      centerIcon = div("center-icon", icon("play"));
      spinner = div("spinner hidden");
      ratingEl = div("rating-card hidden"); // day 36: before the note (tv.css moves the note under it)
      noteEl = div("player-note hidden");
      upnext = div("upnext hidden");
      // Skip Intro (docs/SKIP-INTRO.md "Remote"): shown only inside the opening the server is sure of. It never
      // takes the D-pad focus and never moves on its own. With the controls hidden it is drawn selected and one OK
      // skips (1 s after it shows, so a pause already on its way still pauses); Up reaches it too.
      skipEl = f(div("skip-intro hidden", span(null, "Skip Intro")), () => skipIntro());
      endEl = div("end-card hidden"); // day 12: the end of a film (endCard)
      menuEl = div({ class: "menu hidden", "data-group": "" });
      menuEl._follow = row => { menuEl.scrollTop = row.offsetTop - 300; };
      el.addEventListener("click", (e) => {
        if (menuOpen() && !menuEl.contains(e.target)) { e.stopPropagation(); closeMenu(); }
      }, true);
      fill(el, video, subsEl, osdTop, osdBottom, centerIcon, spinner, ratingEl, noteEl, upnext, skipEl, endEl, menuEl);
      const on = (event, fn) => video.addEventListener(event, () => { if (s) fn(); });
      on("timeupdate", onTime);
      on("seeked", onTime);
      // #204: the element emptied under a film that had reached its place: hold the place (now()) and, once the
      // re-attached element knows its length, send it back there.
      on("emptied", () => {
        if (!s.positionReady || s.placeHold) return;
        const at = s.placeAt;
        if (typeof at === "number" && isFinite(at) && at > s.offset + (video.currentTime || 0) + PLACE_SLACK) s.placeHold = { at: at };
      });
      on("loadedmetadata", () => {
        const hold = s.placeHold, local = hold ? hold.at - s.offset : NaN;
        if (!hold || !s.positionReady || !(local > (video.currentTime || 0) + PLACE_SLACK) || !(local < video.duration)) return;
        try { video.currentTime = local; } catch (e) { /* a reload still goes there (now()) */ }
      });
      on("playing", () => { s.runs = true; onPlaying(); sampleSubs(); });
      on("seeking", () => { s.tailEnded = null; sampleSubs(); });
      on("ratechange", sampleSubs);
      on("waiting", () => {
        sampleSubs(); hide(spinner, false); encoderDue(); tailDue();
        // #937 review M1: a pick-up over more than PICK_UP_AHEAD_S_QUIET held starts quietly, but its run can still end
        // before the fresh playlist answers (503s for up to 20 s): the picture stopped under the spinner, with no words
        // until the give-up reload. The same words once the picture waits; they go when it plays (onPlaying). note(null)
        // only hides the note and keeps its text, so check it is shown too (M1-r2: a second wait said nothing).
        if (s.pickingUp && !holding() && (noteEl.classList.contains("hidden") || noteEl.textContent !== PICK_UP_WORDS)) {
          note(PICK_UP_WORDS); s.retryNote = PICK_UP_WORDS;
        }
      });
      // The viewer's pause ends the spinner (U6-1 sandbox run: a "waiting" just before the pause kept it turning over a
      // paused film with 2:36 held, as if stuck); a Play that finds no data says "waiting" again.
      // Day 7: a pause from outside the app (a webOS overlay, media keys) while the film plays is the viewer's too.
      on("pause", () => {
        if (plane) clearTimeout(subTimer); // keep the interpolated cue until the pause acknowledgement
        else sampleSubs();
        if (!s.pausedAt) s.pausedAt = Date.now(); // day 36: ratingDue
        const pressed = s.viewerPaused; // pauseIt says so before it pauses: the viewer's own remote
        if (CS.outsidePause({ own: s.ownPause, started: s.started, ended: video.ended, error: video.error })) s.viewerPaused = true;
        s.outsideAt = pressed ? 0 : s.viewerPaused ? Date.now() : s.outsideAt; // 12-26: playBack
        s.ownPause = false;
        if (s.viewerPaused) hide(spinner);
        s.runs = false; // day 47: whether the film plays, by its own events (the ended block below)
        paintPlay(); save(true); showOsd();
        if (pageHidden()) parkLeft();
      });
      // The app plays only when the viewer hasn't paused (load, playIt), so a "play" with the pause kept is the system
      // resuming the element (after its overlay): the viewer's pause is over too.
      // A "play" also ends the app's own pause: a load right after it cancels the queued "pause" event (the media load
      // algorithm drops the element's queued events; Chrome probe, PLAY-NOW.md "Day 7: apps"), so `ownPause` can't
      // wait for that event to clear.
      on("play", () => { s.viewerPaused = s.ownPause = false; s.outsideAt = 0; s.runs = true; paintPlay(); loadBack(); replayDue(); });
      on("ended", () => { if (s.tailEnded !== s.seq) onEnded(); }); // tailDue moved on already: never twice
      video.addEventListener("error", () => { if (!inactive() && !s.hls) nativeError(); });
      // The playing heartbeat, and the TV's own player's or a stored film's way to hear it was stopped (day 3).
      const beat = CS.sessionBeat({
        session: () => (s && s.started ? s.session : null),
        playing: () => CS.playingNow(video),
        // 12-28: a paused TV in sight keeps its event session (a native-VOD one parks and revives instead)
        kept: () => !!(s && s.started && s.session && s.vodSession !== s.session && !pageHidden()),
        fetch: (url) => fetch(url, { credentials: "same-origin" }),
        onStopped: () => restartStopped(now()),
        onEnded: () => encoderEnded(null), // its encoder stopped (day 6): what is held plays first
        onGone: sessionGone, // day 41: the NAS lost it (a restart): a fresh one where the picture is
        onAudio: (value) => { if (s) { s.sound = value; soundDue(); } }, // native VOD says the sound only here
      });
      setInterval(beat, CS.BEAT_MS);
      setInterval(linkWatch, 1000); // day 9: a slow link's words and the step down (linkWatch)
      // Day 10: leaving the app with the film paused parks its session (parkLeft); a pause while away parks it then.
      document.addEventListener("visibilitychange", visibility);
      document.addEventListener("webkitvisibilitychange", visibility); // older webOS and Tizen browsers
      // Day 12: a play, a seek or a new load takes the end card away, and the play button says Play or Pause again.
      ["play", "seeking", "emptied"].forEach(ev => on(ev, () => { endGone(); paintPlay(); }));
    }

    // ----- Replay (day 11; clearstream-nas/docs/PLAY-NOW.md "Day 11: apps"; the web player's day-10 rule,
    // docs/IOS-PLAYBACK.md "Day 10: player" item 1). The element's own replay goes back to its own 0:00, which on an
    // event session (a lower quality, a film still downloading) is where this load began (`s.offset`): an episode
    // resumed at 20:00, its credits watched to the end, replayed from 20:00, and its first save wrote 20:00 back as the
    // place to resume. `s.finished` marks a real end of this load (endedEarly's bound: within max(10 s, 2 %) of the
    // end); Play pressed there, with the element still ended or back at its own 0:00, loads the film's 0:00 with the
    // position not yet known, so no save writes this load's first point. A whole-film timeline (native VOD, the greedy
    // feed: offset 0) replays as it is. A move after the end (the bar, a key) plays from there.
    function replaying() { return s.finished === s.seq && (video.ended || (video.currentTime || 0) < 0.5); }
    function replayDue() {
      const replay = replaying();
      s.finished = null;
      if (replay && s.offset > 0) { s.positionReady = false; load(0); }
      // Day 12 review: on a whole-film timeline the element's 0:00 is the film's, and the viewer chose it (Replay), so
      // writeCheckpoint's U12-1 guard (no 0:00 over this load's start unless the viewer went there) lets it be saved.
      else if (replay) s.seeked = true;
    }

    // ----- leaving the app (day 10; clearstream-nas/docs/PLAY-NOW.md "Day 10: apps")
    // The web player's day-9 rule (docs/IOS-PLAYBACK.md "Day 9: closing without saying goodbye"). A TV whose viewer
    // pressed Home with the film paused said nothing to the NAS, which held the session, its place among the account's
    // screens, its encoder and any GPU `low` until its 75 s park. Now a native-VOD session is parked at once
    // (POST …/park, CSRF, `keepalive`); this TV's next request for it revives it under the same id, so coming back
    // plays on with nothing said. Not while it plays, not for event HLS (the NAS can't revive one; its own 75 s rule
    // ends it), once a leave (`parkedFor`). The feed and hls.js stop loading first, or their next fragment would revive
    // it at once, out of sight; they go on when the TV comes back or plays (loadBack).
    let backAt = -Infinity;
    function parkLeft() {
      const cur = s;
      if (!cur || !cur.session || cur.vodSession !== cur.session || cur.parkedFor === cur.session || !video.paused || !cur.positionReady) return;
      cur.parkedFor = cur.session;
      if (cur.hls && cur.hls.stopLoad) { cur.hls.stopLoad(); cur.loadHeld = cur.hls; }
      if (cur.feed && cur.feed.hold && !cur.feed.complete) { cur.feed.hold(true); cur.feedHeld = cur.feed; }
      api("/api/media/hls/" + encodeURIComponent(cur.session) + "/park", { method: "POST", keepalive: true, noAuthRedirect: true }).catch(() => {});
    }
    function loadBack() {
      const cur = s, feed = cur.feedHeld, hls = cur.loadHeld;
      cur.feedHeld = cur.loadHeld = null;
      if (feed && feed === cur.feed) feed.hold(false);
      if (hls && hls === cur.hls && hls.startLoad) hls.startLoad(-1);
    }
    // 12-26 (Hisense walk, docs/PLAY-NOW.md "Back to a playing film"): a film playing when the viewer pressed Home came
    // back paused for good. The Android shell pauses every <video> as it leaves (ShellKeys.PAUSE, its plane too), and
    // webOS or Tizen may pause a hidden page's film; that outside pause counted as the viewer's (outsidePause), so
    // nothing played it again. The iPhone's rule now: playing when you left = plays from the same second when you come
    // back; paused with the remote = stays paused; away over 30 minutes (the TV off, a long break), or the film at its
    // end = shown paused, no sudden sound. Playing at the leave means: still playing as the page hides, or paused from
    // outside (not the remote) within LEFT_PAUSE_MS before it. Web only, so the TV apps people have get it too.
    const LEFT_PAUSE_MS = 3000, LEFT_LONG_MS = 30 * 60000;
    function wentAway() {
      if (s.away) return; // the webkit twin of the same leave
      const at = Date.now();
      s.away = { at, playing: !video.paused || (!!s.outsideAt && at - s.outsideAt < LEFT_PAUSE_MS) };
    }
    function playBack() {
      const left = s.away;
      s.away = null;
      if (!left || !left.playing || !video.paused || !s.viewerPaused || !s.outsideAt) return; // stopped by the remote, or not stopped
      if (video.ended || s.finished === s.seq || s.walled) return; // the end, or the download wall: as it is
      if (Date.now() - left.at > LEFT_LONG_MS) { showOsd(); return; } // a long time away: paused, in sight
      playIt();
    }
    function visibility() {
      if (!s) return;
      if (pageHidden()) { wentAway(); return parkLeft(); }
      s.parkedFor = null; // the next leave parks it again
      backAt = Date.now();
      loadBack();
      playBack();
    }

    // ----- helpers
    const total = () => (s && (s.info.duration || (s.progress && s.progress.duration))) || (video && isFinite(video.duration) ? video.duration : 0);
    // Where the film is. Day 12 (U12-1): until this load has reached its start (positionReady), where it starts
    // (loadStart): the element's 0:00 before hls.js gets there is no place in the film. A reconnect or a stop in that
    // window started the film again at 0:00 (recover(now()), restartStopped(now())), and a key moved from 0:00.
    // Day 47, #204 (clearstream-nas/docs/STREAMING.md "Day 47: the place through an engine restart"): while the element
    // is emptied under a film that had its place (hls.js's recoverMediaError after the engine left), the place is the
    // one it had reached (placeHeld), not the re-attached element's 0:00: what saves, recovers or reloads reads it.
    const now = () => {
      if (!s) return 0;
      if (!s.positionReady) return s.loadStart;
      const held = placeHeld();
      return held !== null ? held : s.offset + (video.currentTime || 0);
    };
    // The held place until playback is back there (or the viewer moves: seekTo; or a load starts: load).
    function placeHeld() {
      const hold = s && s.placeHold;
      if (!hold) return null;
      if (video.readyState > 0 && !video.seeking && s.offset + (video.currentTime || 0) >= hold.at - PLACE_SLACK) {
        s.placeHold = null;
        return null;
      }
      return hold.at;
    }
    function note(text) {
      if (!text) { hide(noteEl); return; }
      noteEl.textContent = text;
      hide(noteEl, false);
    }
    function paintPlay() {
      // Day 12: at a real end of this load, Play is Replay (replaying), and says so: "Watch again".
      const again = !!s && video.paused && replaying();
      const playing = !video.paused || !!(s && s.askOut); // #249: asking to play shows Pause, as a press means
      fill(playBtn, icon(again ? "refresh" : playing ? "pause" : "play"));
      playBtn.setAttribute("aria-label", again ? "Watch again" : playing ? "Pause" : "Play");
    }
    function flash(name) {
      fill(centerIcon, icon(name));
      centerIcon.classList.add("show");
      clearTimeout(P.flashTimer);
      P.flashTimer = setTimeout(() => centerIcon.classList.remove("show"), 600);
    }
    // The viewer's own pause (U6-1, day 6; docs/PLAY-NOW.md "Day 6: a paused film stays paused after a restart"):
    // kept by every new session of this viewing (a reconnect, a restarted server, its encoder stopping, another
    // screen, a seek or soundtrack that starts one). Only the remote sets it: load() pauses the element itself.
    function playIt() { if (s) s.viewerPaused = false; video.play().catch(() => {}); flash("play"); }
    // #249: a Pause while Play's ask is out (playOn) drops that ask, so its answer or its 2 s end can't seek or play.
    function pauseIt() { if (s) { s.viewerPaused = true; s.playAsk = (s.playAsk || 0) + 1; s.askOut = false; } video.pause(); flash("pause"); paintPlay(); }
    // The app's own pause (a load, the damage card, the download limit): not the viewer's (CS.outsidePause).
    function pauseOwn() {
      if (s && !video.paused) s.ownPause = true;
      try { video.pause(); } catch (e) { /* detached */ }
    }
    // #249 (desk, #1107 r1): while Play's ask is out the film is still paused, but the toggle (the remote's play/pause key,
    // OK, the on-screen button) means Pause then: it drops the ask, so a second press never asks again and plays.
    function togglePlay() {
      if (video.paused && !(s && s.askOut)) playOn(); else pauseIt();
    }
    // #237 (Android's D19-7 PlayOn; docs/PLAY-NOW.md "Back on a paused film: the newest place"): Play after a pause of
    // 5 s or more asks the server's point first. Saved after this pause (and this screen's last save) by another
    // screen and somewhere else in the film: it goes on from there, so this TV's saves don't pull the place back.
    // No answer within 2 s: on from here, as before. A second press asks again (the first answer is dropped).
    const PLAY_ASK_AFTER_MS = 5000, PLAY_ASK_MS = 2000;
    function playOn() {
      const cur = s, paused = cur && cur.pausedAt;
      if (!cur || !video.paused || !paused || Date.now() - paused < PLAY_ASK_AFTER_MS || !cur.positionReady
        || cur.keepSaved || cur.walled || replaying()) return playIt();
      const here = now(), since = Math.max((paused + (cur.clockOffset || 0)) / 1000, cur.lastStamp || 0);
      const ask = cur.playAsk = (cur.playAsk || 0) + 1;
      let done = false;
      cur.askOut = true;
      paintPlay();
      const go = (there) => {
        if (done || cur !== s || cur.playAsk !== ask) return;
        done = true;
        cur.askOut = false;
        if (!video.paused) return paintPlay();
        const d = total(), to = there && there.position;
        if (typeof to === "number" && there.updated_at > since + 2 && to >= 0 && !(d && to >= d)
          && !(d && there.duration > 0 && Math.abs(there.duration - d) > 5) && Math.abs(to - here) >= 2) seekTo(to);
        playIt();
      };
      setTimeout(() => go(null), PLAY_ASK_MS);
      api("/api/playback/" + cur.media.id).then(go, () => go(null));
    }
    // Day 40 (owner P0, README "Day 40: the wall lifts"): a film still downloading at its open is capped at what was on
    // disk then (s.limit); the cap was never asked again, so a file that finished during play still walled on "Still
    // downloading" until a close and resume. While capped, ask playback-info every 10 s (as the web player does) and at
    // the wall: no `downloading` lifts the cap, more playable_seconds raises it, a quiet qBittorrent is no news. A
    // lifted wall (or one 10 s+ ahead) plays on unless the viewer paused; a small move keeps the wall, new words.
    function dlAsk(cur) {
      if (cur !== s || !cur.limit || cur.dlAsking) return;
      cur.dlAsking = true;
      api("/api/media/" + cur.media.id + "/playback-info").then((next) => {
        cur.dlAsking = false;
        const dl = next && next.downloading, to = dl ? dl.playable_seconds : 0;
        if (cur !== s || !cur.limit || !next || next.download_unknown || (dl && !(to > cur.limit))) return;
        cur.limit = to;
        cur.info.downloading = dl;
        if (!dl) { clearInterval(cur.dlTimer); cur.creditsWait -= 6e4; } // TV-CREDITS.md: a finished file's credits now
        if (!cur.walled) return;
        if (!to || to - 2 > now() + 10) { cur.walled = false; note(""); if (!cur.viewerPaused) playIt(); }
        else note(dlWords(to));
      }, () => { cur.dlAsking = false; });
    }
    function dlWords(t) { return "Still downloading. You can watch up to " + CS.fmtTime(t) + "."; }
    function osdOn() { return el.classList.contains("osd-on"); }
    function showOsd(focusEl) {
      el.classList.add("osd-on");
      el.classList.remove("osd-peek");
      if (s && s.tp) trickplayNear(now()); // day 40: the sheet around here, before ◀/▶ asks for it
      // The scrubber has the focus by default, so ◀/▶ always seek; ▼ reaches the buttons.
      if (!menuOpen() && (focusEl || !nav.current || !el.contains(nav.current) || upnext.contains(nav.current))) focus(focusEl || scrub);
      armOsd();
      paintArmed(); // Skip Intro: with the controls open, OK is the focused control's again
    }
    function armOsd() {
      clearTimeout(osdTimer);
      osdTimer = setTimeout(() => {
        if (s && !video.paused && !menuOpen() && acc.target == null) hideOsd();
      }, 5000);
    }
    function hideOsd() {
      el.classList.remove("osd-on");
      closeMenu();
      paintArmed();
      settleRow();
    }
    // Subtitles first: Audio (two languages or more) shows or goes only while the remote is not in the row (the row
    // hidden, or the cursor on the progress bar with no sheet open), so nothing slides under the remote. Subtitles never
    // goes: it keeps its place from the first moment, quiet until its list comes (subsFound, subsNone).
    function holdPlace(b, off) {
      b._off = off;
      if (!osdOn() || (!menuOpen() && !buttons.contains(nav.current))) settleRow();
    }
    function settleRow() {
      const b = audioBtn;
      if (b._off == null) return;
      if (b._off && nav.current === b) focus(scrub);
      hide(b, b._off);
      b._off = null;
    }
    function peek() {
      if (osdOn()) { armOsd(); return; }
      el.classList.add("osd-peek");
      clearTimeout(peekTimer);
      peekTimer = setTimeout(() => { if (acc.target == null) el.classList.remove("osd-peek"); }, 2500);
    }

    // ----- scrubber
    // Day 9 follow-up (U9-8): until a load plays (positionReady), the clock shows where it starts (loadStart), not the
    // element's 0:00 (the screen-limit card read "0:00 / 20:00" over a film stopped at 4:16). With no length known yet
    // it shows nothing: Next kept the last episode's "2:45 / 3:00" until the new one's length came.
    function renderBar() {
      const d = total();
      if (!d) {
        times.textContent = "";
        playedEl.style.width = "0%";
        knob.style.left = "0px";
        return;
      }
      const pos = Math.min(now(), d);
      playedEl.style.width = (100 * pos / d) + "%";
      knob.style.left = (1728 * pos / d) + "px";
      clear(cachedEl);
      // #153: an episode still downloading marks what has arrived (s.limit, playback-info's playable_seconds), the part
      // that plays; the wall's note says the same in words (dlWords). Gone once the download has finished (dlAsk).
      if (s && s.limit > 0) add(cachedEl, div({ class: "have", css: { left: "0%", width: (100 * Math.min(s.limit, d) / d) + "%" } }));
      if (s && s.feed) {
        s.feed.ranges().forEach((r) => {
          add(cachedEl, div({ class: "cached", css: { left: (100 * r[0] / d) + "%", width: (100 * (r[1] - r[0]) / d) + "%" } }));
        });
      }
      times.textContent = CS.fmtTime(pos) + " / " + CS.fmtTime(d);
      if (acc.target != null) {
        const x = 1728 * acc.target / d;
        targetEl.style.left = x + "px";
        hide(targetEl, false);
        bubble.style.left = Math.max(150, Math.min(1728 - 150, x)) + "px";
        const instant = s && s.feed && s.feed.has(acc.target);
        const thumb = trickplayThumb(acc.target, acc.target >= pos ? 1 : -1);
        bubble.classList.toggle("with-thumb", !!thumb);
        fill(bubble, thumb, CS.fmtTime(acc.target), span(instant ? "instant" : "", instant ? "On this TV · instant" : (acc.target > pos ? "+" : "−") + CS.fmtTime(Math.abs(acc.target - pos))));
        hide(bubble, false);
        peek();
      } else {
        hide(targetEl);
        hide(bubble);
        if (s) s.tpShown = null; // the next scrub doesn't start on this one's last frame
      }
    }
    // ----- scrub thumbnails (day 40). trickplayDue: the index, once per viewing, after the picture plays. Only a film
    // the NAS holds whole (a download still arriving has no thumbnails yet, as on the web player) and only while the
    // server draws them (playback-info's `trickplay`). A 401 here isn't a sign-out: the bubble just goes without.
    function trickplayDue() {
      const cur = s;
      if (!cur || cur.tpAsked || cur.media.kind !== "video" || cur.info.downloading || cur.info.trickplay === false) return;
      cur.tpAsked = true;
      setTimeout(() => {
        if (s !== cur) return;
        api("/api/media/" + cur.media.id + "/trickplay.json", { noAuthRedirect: true }).then((data) => {
          if (s !== cur || !CS.trickplayUsable(data)) return; // a 202 {status} is no index: nothing changes
          cur.tp = data;
          if (osdOn()) trickplayNear(acc.target != null ? acc.target : now());
        }).catch(() => {});
      }, 4000);
    }
    function trickplayNear(t) {
      const tile = CS.trickplayTile(s.tp, t, THUMB_W);
      if (tile) sheets.want(tile.url);
    }
    // The frame for `t`, with the next sheet the way the viewer moves (`dir`) loading behind it. Until a sheet is in,
    // the last frame drawn stays (the web player's rule), and with none drawn yet the bubble has no picture.
    function trickplayThumb(t, dir) {
      if (!s || !s.tp) return null;
      const tile = CS.trickplayTile(s.tp, t, THUMB_W);
      if (!tile) return null;
      sheets.want(tile.url);
      const ahead = s.tp.sheets[tile.sheet + dir];
      if (ahead) sheets.want(ahead);
      sheets.want(tile.url); // the one aimed at stays the newest held
      if (sheets.ready(tile.url)) s.tpShown = tile;
      const shown = s.tpShown;
      if (!shown) return null;
      return div({ class: "scrub-thumb", css: { backgroundImage: "url(\"" + shown.url + "\")", backgroundSize: shown.size, backgroundPosition: shown.position } });
    }
    // Since 12-25 normal play says nothing about how much is held ahead: the corner beside the clock that said
    // "0:48 ahead on this TV" or "Whole film on this TV" (days 7, 9, 19, 39) is gone, with its 1 s timer. The feed's
    // numbers stay in window.__csTv (feed.aheadOf), the engine in Settings' "Last start". Trouble is the slow line's
    // (SLOW_WORDS, linkWatch).

    // ----- open / close
    P.open = function (o) {
      clearExitSave();
      if (!el) build();
      if (s) teardown(false);
      // Day 26 (P0 review): a paused copy of the viewer's own (`resume`, the server's) is resumed first, as the phone's Play does
      const media = o.media, display = o.catalog || o.display || {}, group = o.group || lib.byMedia[media.id];
      const dl = (o.group && o.group.downloading || []).find(d => d.resume && d.media.id === media.id);
      if (dl) api("/api/torrents/" + dl.resume + "/resume", { method: "POST" }).catch(() => {});
      show("player", {}, currentScreen() === screens.player ? { replace: true } : {});
      // Optional notices, timers and pending writes start absent on each new player.
      s = {
        media, group, key: "resume:" + username + ":" + media.id, generation: sessionGeneration, keepSaved: !!o.keepSaved,
        seq: 0, offset: 0, audio: 0, engine: "", pressedAt: Date.now(), started: false, info: { audio: [], duration: 0 },
        clockOffset: 0, savedAt: 0, checkpointAt: 0, loadStart: 0, cues: [], recoveries: [], exits: 0, damageReported: {},
        pick: "auto", low: false, slowTicks: [], watchLate: -1e12, lastTime: -1,
        audioWant: o.audio || null, episode: o.episode || group && group.kind === "series",
        rated: ratedOf(display), pausedAt: 0,
        // Day 41: what Back's pages name (P.left), /display's last ask, the episodes played on with no key pressed.
        sub: null, subsOff: o.subsOff, subSeq: 0, listAsk: 0, listShown: 0,
        openDisplay: display, unattended: (o.unattended || 0) + 1, skipped: o.skipped || null,
      };
      // #110: an episode that played on by itself counts on from the last press (`o.chain`, playNext, getGap); one
      // opened by hand is the press.
      chain = o.chain || 0; if (!chain) keyAt = Date.now();
      clearTimeout(ratingTimer);
      ratingEl.className = "rating-card hidden";
      // As the web player (docs/IOS-PLAYBACK.md "Day 9 follow-up"): the pick is kept for the show, on this TV and per
      // account, so the next viewing of the same show starts in it too, not only Next.
      // Only a catalog match may name a show before /display. A filename
      // or Continue heading is provisional. Undefined waits, null means film.
      if (o.catalog) s.audioKey = audioShowKey(display);
      else if (!o.display && group && group.title) s.audioKey = audioShowKey(group.title, group.kind);
      P.active = true;
      const ep = group && group.kind === "series" && CS.episodeOf(group.files.find((x) => x.media.id === media.id));
      titleEl.textContent = display.title || (group ? group.name : media.title);
      // Day 9 follow-up (U9-8): one form for an episode's heading, the server's ("S2 · E1 · Second Thoughts",
      // docs/EPISODES.md). The library's guess says "S2 · E1" until /display names it; it said "Season 2 · Episode 1".
      // Day 14: in the web sheet's form, "S2 E1 · Second Thoughts" (CS.episodeText).
      subEl.textContent = CS.episodeText(display.subtitle) || (ep ? CS.episodeShort(ep) : (group && group.year) || "");
      hide(episodesBtn, !ep);
      // Day 41: only the very next episode (CS.nextInOrder): the next file on the list jumped S2 E3 to S2 E7.
      // Round 2: with the show's listed episodes when the title page has them (not past a season's missing last ones).
      const tp = screens.title, listed = group && group.title && tp.inventoryFor === group.title.id && (tp.inventory || tp.entry.title); // round 3: else the title's
      s.next = group && group.kind === "series" ? CS.nextInOrder(group.files, media.id, listed && listed.episodes) : null;
      hide(nextBtn, !s.next);
      hide(qualityBtn); // markQuality, once playback-info says the NAS can convert it (right of the gap: nothing on the left moves)
      // Subtitles first: Subtitles is there from the start, quiet until its list comes; Audio keeps the last title's place
      // until this one's languages are known (holdPlace).
      hide(subsBtn, false);
      subsBtn.classList.add("quiet");
      hideUpnext();
      hideSkip(); // Skip Intro: the last title's pill never carries over
      note(null);
      clear(subsEl);
      hide(spinner, false);
      el.classList.remove("osd-peek");
      showOsd(scrub);
      paintPlay();
      renderBar();
      const cur = s;
      askWatch(cur);
      // Day 8: the server names the show's next episode on the NAS (/display `next`, docs/EPISODES.md "Day 8: server"),
      // matched by the catalog or not, never one still downloading. It wins over the library's guess above; an older
      // server, or none: the library's, as before.
      // Day 9: an answer that says `next: null` (none on the NAS, or the next one still downloading) is the server's
      // rule too, so the library's guess goes: it offered the episode the server left out on purpose.
      askNext(cur);
      CS.task(function* () {
        const r = yield Promise.all([
          // Day 27 review (M1): `play`, the player's own ask: a file whose start isn't here resumes its paused download
          api("/api/media/" + media.id + "/playback-info?play=1", { start: cur }).catch((e) => {
            if (e.status === 403) throw e; // day 36: a restricted person's refusal, in the server's words (the catch below)
            return { mode: "direct", audio: [], convertible: false };
          }),
          // round 2: pickPoint's rule; round 3: the point Resume named (round 4: whose server_time is old, so not its clock)
          // Lost place (README "Unknown place"): with a place in hand (`seen`) a failed ask falls back to it at once, so the
          // film starts with no wait; with none it is asked up to three times. `keepSaved` (Play from the start) doesn't ask.
          // #837 round 1: a chosen start (`startAt`: Start over, Next and its countdown) needs no place: one plain ask, as
          // before, and a failure plays it anyway (the phone's #827 plays a chosen 0:00 and saves it).
          o.keepSaved ? null : o.seen ? api("/api/playback/" + media.id, { start: cur }).catch(() => o.seen)
            : o.startAt != null ? api("/api/playback/" + media.id, { start: cur }).catch(() => null) : askSaved(cur, media.id),
          cache.budget || !cache.store ? Promise.resolve() : setupCache().catch(() => null),
        ]);
        if (cur !== s || cur.generation !== sessionGeneration) return;
        const info = r[0], unknown = r[1] === UNKNOWN_PLACE;
        if (unknown) r[1] = null;
        const picked = pickPoint(media.id, r[1]);
        s.info = info;
        s.progress = picked.progress;
        s.clockOffset = picked.offset;
        s.deviceTime = !(r[1] && r[1].server_time) && !CS.leftFresh(P.left, username); // #626; day 41: left's clock stands in (pickPoint)
        // #273: a copy that can't play (`still_downloading: false`: it didn't finish downloading, or the check found
        // nothing to start) is one short sentence and Get another copy; a start still arriving keeps its words.
        if (info.mode === "unreadable" && info.still_downloading === false) { missingCard(cur, o.startAt != null ? o.startAt : CS.resumePoint(s.progress), true); return; }
        if (info.mode === "unreadable") { hide(spinner); note(info.reason); return; }
        // Still unknown, and this TV has no newer place of its own: say so, never start at 0:00 (which a close then saved
        // over the place). Nothing was loaded, so nothing is saved while the card shows.
        if (unknown && picked.source !== "local" && o.startAt == null) { lostPlace(cur, o); return; }
        // Day 9 follow-up (U9-4): the language chosen in the last episode, when this one has it; else its default
        // track, saying so once it plays (audioDue). Day 28 round 2: what was picked in this very file on any screen
        // comes first (a hand-off or resume keeps its language; `tracks` from the NAS).
        s.tracks = r[1] && r[1].tracks || {};
        if (s.tracks.audio) s.audioWant = CS.audioWant(s.tracks.audio);
        // Continue may have confirmed the show while the plan was loading.
        if (!s.audioWant && s.audioKey) s.audioWant = lsJson(s.audioKey);
        const wanted = CS.pickAudio(info.audio, s.audioWant);
        // Day 28: else the account's language (`audio_pick`, app/language.py), not the file's default flag.
        s.audio = wanted >= 0 ? wanted : info.audio_pick != null ? info.audio_pick : Math.max(0, info.audio.findIndex((a) => a.default));
        if (s.audioWant && wanted < 0) s.audioNote = CS.audioMissing(info.audio, s.audioWant, s.audio);
        s.audioKnown = true;
        holdPlace(audioBtn, info.audio.length < 2);
        if (menuOpen() && menuKind() === "Audio") reopenMenu("Audio");
        // Day 12: a lower quality the NAS can never give this film (already small: `not_lower`) is greyed out from the
        // start with its words, so neither Lower nor Auto's step down asks for it.
        // Day 12 follow-up: `no_gpu` too (this NAS has no GPU it can use), now one of CS.lowForGood's codes.
        if (CS.lowForGood(info.low_code)) {
          s.lowRefused = typeof info.low_reason === "string" && info.low_reason ? info.low_reason : NO_LOWER_WORDS;
          s.lowRefusedUntil = Infinity;
        }
        markQuality();
        const start = o.startAt != null ? o.startAt : CS.resumePoint(s.progress, info.duration);
        if (start > 0) s.unattended = 0;
        if (info.downloading && info.downloading.playable_seconds) {
          s.limit = info.downloading.playable_seconds;
          s.dlTimer = setInterval(() => dlAsk(cur), 10000); // day 40: the cap lifts when it finishes
        }
        yield load(Math.min(start, s.limit ? Math.max(0, s.limit - 10) : start));
        loadSubtitles(cur);
      }).catch((e) => { if (cur === s) { hide(spinner); note(e.message || "This can’t be played right now."); } });
    };
    // Lost place (README "Unknown place"; the phone's: docs/PHONE-REOPEN.md "Unknown place"). The saved place is never
    // guessed: a failed ask (a busy 503, a 500, a dropped connection) is tried twice more, after the wait a busy server
    // names (Retry-After) or a short pause (0.5 s, then 1 s), at most 2 s each. Then it is UNKNOWN_PLACE.
    const UNKNOWN_PLACE = { unknown: true };
    function askSaved(cur, id, tries) {
      tries = tries || 0;
      return api("/api/playback/" + id, { start: cur }).catch((e) => {
        if (tries >= 2 || cur !== s) return UNKNOWN_PLACE;
        const secs = parseFloat(e && e.retryAfter);
        const wait = Math.min(2000, secs > 0 ? secs * 1000 : 500 * (tries + 1));
        // #837 round 1: a player closed or replaced during the wait asks nothing more
        return new Promise((resolve) => setTimeout(resolve, wait)).then(() => (cur === s ? askSaved(cur, id, tries + 1) : UNKNOWN_PLACE));
      });
    }
    // The card the phone shows (#827), driven with the remote: its first button is focused; Back closes the player.
    // "Play from the start" plays with `keepSaved`: no ask, and nothing saved, so a viewing started blind can never
    // write over the place the NAS still holds.
    function lostPlace(cur, o) {
      hide(spinner);
      const again = (more) => { if (cur === s) P.open(Object.assign({}, o, more)); };
      const leave = () => { if (cur === s) P.close(); };
      openModal("Couldn’t find where you left off", "Your place is kept. Try again in a moment, or play from the start.", [
        { label: "Play from the start", primary: true, run: () => again({ startAt: 0, keepSaved: true }) },
        { label: "Try again", run: () => again({}) },
        { label: "Close", run: leave },
      ], null, leave);
    }
    // Bugfinder #96 (README "Day 52: a file that isn't on the server"): the file is gone from the server (its 404, "File
    // is missing; try re-indexing"), where the web and the phone fetch a fresh copy (app/static/app.js freshCopy). The
    // TV says so in plain words and offers Get & play for the same title (the episode for a show), from where this load
    // started. Nothing is fetched without the press (and the rights question on first use). When nothing can be fetched
    // (no VPN, or no catalog title to look up) one calm sentence and Back. A refused level or no copy found is said on
    // the title page Get & play opens, Back from there as always.
    // Bugfinder #273 (`bad`): a copy that is here but can't play gets the same card with one short sentence, "Your copy
    // won’t play", and Get another copy (the web's freshCopy), or Back alone without a VPN or a title to look up.
    // A player Get & play opened has the catalog title as its display: `id`, not /display's `title_id`, and the asked
    // episode; the file isn't on this TV's library list yet (docs/notes/tv/ready-copy-plays.md).
    function missingOf(cur) {
      const d = cur.openDisplay || {}, g = cur.group, gt = (g && g.title) || {};
      const file = g && (g.files || []).concat(g.downloading || []).find((x) => x.media && x.media.id === cur.media.id);
      const series = (g && g.kind === "series") || d.kind === "series" || gt.kind === "series";
      const id = d.title_id || gt.id || d.id, name = gt.title || d.title || (g && g.name) || cur.media.title || "This title";
      const season = d.season != null ? d.season : file && file.season, episode = d.episode != null ? d.episode : file && (file.episodes || [])[0];
      const num = (x) => x != null && x !== "" && +x >= 0; // not null: null >= 0 is true and read "S null E3"
      const target = series ? (num(season) && num(episode) ? { season, episode } : null) : null;
      return { name: series && target ? name + " S" + target.season + " E" + target.episode : name,
        title: id && (!series || target) ? { id, kind: series ? "series" : "movie", title: gt.title || d.title || name } : null, target };
    }
    function missingCard(cur, start, bad) {
      hide(spinner);
      const m = missingOf(cur), leave = () => { if (cur === s) P.close(); };
      const head = bad ? "Your copy won’t play" : "This isn’t on the server right now";
      const gone = bad ? "" : m.name + " isn’t on the server right now. ";
      if (!m.title || vpn.off) {
        openModal(head, gone + (vpn.off ? CS.NO_VPN : bad ? "" : "It may have been moved or removed."),
          [{ label: "Back", primary: true, run: leave }], null, leave);
        return;
      }
      openModal(head, bad ? "" : gone + "Get & play fetches a fresh copy and plays it from where you were.", [
        { label: bad ? "Get another copy" : "Get & play", primary: true,
          // #280 (PR #1130): Get another copy leaves the copy that won't play out of the lookup.
          run: () => { if (cur !== s) return; if (vpn.off) missingCard(cur, start, bad); else getMissing(m, start, bad ? (cur.skipped || []).concat(cur.media.rel_path) : null); } },
        { label: "Back", run: leave },
      ], null, leave);
      // The sign-in check may never have answered, or answered long ago: ask now, and if no VPN was ever set up, this card
      // says so in place of Get & play (the press checks too). getMissing opens the title page by show(), not openTitle().
      const card = modal;
      if (Date.now() - vpn.ok > 10 * 60000) askVpn().then(() => { if (vpn.off && modal === card && cur === s) missingCard(cur, start, bad); });
    }
    // As getGap: the title's page under the player when it is this title's, else in the player's place; then Get & play
    // with `at`, the point this load started from (the title page's get() hands it to the player as its startAt).
    // `skip` (bugfinder #280): the library paths of copies that won't play, left out of this Get & play's lookup.
    function getMissing(m, start, skip) {
      const group = s.group, subsOff = s.subsOff;
      const under = stack[stack.length - 2];
      const e = under && under.name === "title" && under.params.entry;
      if (e && ((e.title && e.title.id === m.title.id) || sameItem(e.lib, group)) && currentScreen() === screens.player) P.close();
      else {
        teardown(true);
        P.active = false;
        show("title", { entry: group ? entryFromLib(group) : { title: null, lib: null, name: m.title.title } }, { replace: true });
      }
      const page = screens.title, t = page.entry && page.entry.title;
      page.entry.title = Object.assign({}, t || {}, m.title, { title: (t && t.title) || m.title.title });
      getPlay(page, m.target, { subsOff, at: start, skip });
    }
    P.close = function (silent) {
      if (!s) return;
      teardown(true);
      P.active = false;
      if (!silent && currentScreen() === screens.player) back();
    };
    screens.player.hide = function () { if (s) { teardown(true); P.active = false; } };

    // Day 41 (README "Day 41: Back shows what was just watched"): the point this close saved, for the page Back shows
    // (CS.withLeft, CS.rowsWithLeft): asked as the PUT goes, its library and /api/playback can still say the last one.
    function leaving(cur) {
      const p = cur.last, d = Object.assign({}, cur.openDisplay || {}, cur.shown || {}), g = cur.group;
      if (!p) return;
      const series = d.kind === "series" || !!(g && g.kind === "series");
      if (!d.title_id && g && g.title) d.title_id = g.title.id;
      if (series) d.kind = "series";
      P.left = { user: username, id: cur.media.id, title_id: d.title_id || null, series, position: p.position, duration: p.duration,
        played_at: p.updated_at, at: Date.now(), offset: cur.clockOffset || 0, media: cur.media, display: d };
    }
    function teardown(saveFirst) {
      if (saveFirst) { save(true, true); if (s) leaving(s); }
      acc.reset();
      clearTimeout(osdTimer);
      clearTimeout(ratingTimer);
      if (ratingEl) ratingEl.className = "rating-card hidden";
      if (s) { clearInterval(s.dlTimer); clearTimeout(s.tailTimer); clearInterval(s.askTimer); } // day 40; #846 r3: the stall's clock too; #227
      endGone(true); // day 12
      endHls();
      try { video.pause(); } catch (e) { /* detached */ }
      video.removeAttribute("src");
      try { video.load(); } catch (e) { /* ignore */ }
      closeMenu();
      sheets.clear(); // day 40: the next film has its own
      clearTimeout(subTimer);
      hideSkip();
      s = null;
    }
    function endHls() {
      if (!s) return;
      if (s.feed) { s.feed.destroy(); s.feed = null; }
      if (s.hls) { s.hls.destroy(); s.hls = null; }
      if (s.session) {
        api("/api/media/hls/" + s.session, { method: "DELETE" }).catch(() => {});
        s.session = null;
      }
    }

    // #227 (bugfinder): with the library paused, a start sat on a silent spinner for as long as it stayed away: its asks
    // got no answer and no error, so "Reconnecting…" (a failed ask) never came. Once one of this start's own asks has
    // waited 5 s the player says the library is slow (the web player's sentence, app/static/app.js SAY.nas), at 20 s
    // that it waits for the library, and the words go as soon as the answer comes; the start then carries on by itself.
    // A normal start's asks answer in milliseconds, and a wait for the picture itself (no ask open) says nothing here.
    // Round 1 review: only the asks this start waits on count (playback-info, the saved place, the session; api's
    // `start`), each until its whole answer is read: a held /display (the next episode) or a held body both count right.
    // Any other words on screen (a reconnect, a busy server, a held note) win, and with no spinner (a card or question
    // waits on the person) it says nothing; it stops once the picture first plays.
    const ASK_SLOW_MS = 5000, ASK_DOWN_MS = 20000;
    const ASK_SLOW_WORDS = "Your library is slow to answer. Still loading…";
    const ASK_DOWN_WORDS = "Waiting for your library…"; // the lead, 12-27: fewer words
    function askWatch(cur) {
      cur.asks = cur.asks || [];
      clearInterval(cur.askTimer);
      cur.askTimer = setInterval(() => {
        if (cur !== s || cur.started || inactive()) { clearInterval(cur.askTimer); return; }
        const shown = noteEl.classList.contains("hidden") ? "" : noteEl.textContent;
        const mine = shown === ASK_SLOW_WORDS || shown === ASK_DOWN_WORDS;
        if ((shown && !mine) || holding()) return;
        if (spinner.classList.contains("hidden")) { if (mine) note(null); return; } // a card or question waits on the person
        const waited = waitedFor(cur);
        if (waited >= ASK_SLOW_MS) {
          const text = waited >= ASK_DOWN_MS ? ASK_DOWN_WORDS : ASK_SLOW_WORDS;
          if (shown !== text) { note(text); cur.retryNote = text; }
        } else if (mine) note(null);
      }, 1000);
    }

    // The third exit ends this viewing until Try again. Queued events can still have the same player.
    function inactive() { return !s || s.exits >= 3; }

    // ----- loading a session
    function load(start) {
      if (inactive()) return Promise.resolve();
      // Day 12: while the NAS's start limit holds (slowDown), a load only moves the spot the wait will load.
      if (s.limitedUntil && Date.now() < s.limitedUntil) {
        s.limitedSpot = s.loadStart = start;
        renderBar();
        return Promise.resolve();
      }
      s.limitedUntil = 0;
      s.startedAt = Date.now(); // startHold's spacing
      const cur = s;
      const seq = ++s.seq;
      s.positionReady = false;
      drawSubs();
      s.spotDue = null; // a paused start waiting for the element to reach its point (readyPaused)
      s.loadStart = start;
      s.placeHold = null; // #204: every load states its own start (a recovery's is now(): the held place)
      s.placeAt = start;
      s.seeked = false; // day 12: no move of the viewer's in this load yet (seekTo, writeCheckpoint)
      endGone(); // day 12: a new load is no end
      s.link = { seq, frags: [], flight: null, netError: false }; // day 9: this load's slow-link measure
      s.stillSince = 0;
      s.lowSince = 0;
      slowGone();
      hide(spinner, false);
      save(true);
      pauseOwn(); // first, while it may still play: an engine that fires "pause" on hls.js's detach then fires none
      endHls();
      video.removeAttribute("src");
      planeFor(planeOn());
      cur.plane = !!plane;
      return CS.task(function* () {
        const mse = !plane && !!(window.Hls && window.Hls.isSupported && window.Hls.isSupported()) && lsGet("engine", "auto") !== "native";
        // Day 9: the lower quality is an event session. The server refuses native VOD's `low` for a film it copies
        // (its runs restart on every seek without the GPU check: docs/STREAMING.md "Day 8 review fixes (server B)"),
        // which is most films on a TV; event HLS checks for a free GPU session and plays the copy when there is none.
        const vod = !cur.info.downloading && !cur.low;
        const query = "start=" + start.toFixed(2) + "&audio=" + cur.audio + (vod ? "&native_vod=true" : "") + (cur.low ? "&quality=low" : "") + "&keep=1"; // keep: 12-28, CS.sessionBeat's paused beat
        let session;
        try {
          session = yield api("/api/media/" + cur.media.id + "/hls?" + query, { device: true, start: cur });
        } catch (e) {
          if (cur !== s || seq !== cur.seq) return;
          if (e.status === 422 && lowFailed(cur, start)) return; // day 9: a lower quality that won't start
          if (e.status === 429) return slowDown(cur, start, e.retryAfter); // day 12: the start limit, not a stop
          if (e.status === 503 || e.status === 0) return recover(start, e.status === 503 ? "The server is busy with other films. Starting in a moment…" : "Reconnecting…");
          // Starting again after its encoder stopped (day 6), and the server can't convert that spot at all: the copy.
          if (e.status === 422 && cur.encoderStop && Math.abs(start - cur.encoderStop.at) < ENCODER_AGAIN) return encoderDamage(cur.encoderStop.at, true);
          // The screen limit (day 8): which screen took this one's place, and "Play here instead". Not another account's
          // conversion ("Your library converts 2 films at once…", "The NAS converts" before): no screen of this account to take back from.
          if (e.status === 409 && !/^(?:The NAS|Your library) converts \d+ films at once/.test(e.message || "")) { screensTaken(cur, seq, start, e.message); return; }
          if (e.status === 404) { // bugfinder #96: not on the server any more
            // #326: the show's page, back under it, no longer offers it. Only the server's own words, as on the warm:
            // "Media not found" also comes for a file still on disk (another account's download still arriving).
            if (/File is missing/.test(e.message || "")) goneFiles.set(cur.media.id, Date.now());
            return missingCard(cur, start);
          }
          hide(spinner);
          note(e.message || "This can’t be played right now.");
          return;
        }
        if (cur !== s || seq !== cur.seq) { api("/api/media/hls/" + session.session, { method: "DELETE" }).catch(() => {}); return; }
        cur.session = session.session;
        cur.vodSession = session.timeline === "vod" ? session.session : null; // day 10: one the NAS can park (parkLeft)
        qualityHeard(cur, seq, session); // day 9: what the NAS plays, not what was asked
        cur.replaced = session.replaced || null; // this start stopped another screen: said once the picture plays
        cur.sound = session.audio || ""; // "other"/"silent" (day 6): its sound couldn't be read, said once it plays
        cur.offset = session.timeline === "vod" ? 0 : (isFinite(session.start) ? session.start : start);
        const localStart = Math.max(0, start - cur.offset);
        // A busy disk can delay the first fragments: wait for the playlist here (503 = still preparing).
        let text;
        const deadline = Date.now() + 90000;
        while (cur === s && seq === cur.seq) {
          let res = null;
          try { res = yield fetch(session.playlist, { credentials: "same-origin" }); } catch (e) {}
          if (cur !== s || seq !== cur.seq) return;
          if (res && res.ok) {
            cur.sound = (res.headers && res.headers.get && res.headers.get("X-Clearstream-Audio")) || cur.sound;
            text = yield res.text();
            break;
          }
          if (CS.stoppedBy(res)) return restartStopped(start);
          // Day 9: a lower quality whose playlist never came (its encoder ended, a 500) is the film's own quality again.
          if (CS.endedBy(res)) return lowFailed(cur, start) || encoderEnded(null); // its encoder already stopped (day 6): nothing here to play
          if (res && res.status !== 503) return lowFailed(cur, start) || recover(start, "Reconnecting…");
          if (Date.now() > deadline) return recover(start, "The server is busy. Still getting it ready…");
          yield CS.delay(1000);
        }
        if (cur !== s || seq !== cur.seq) return;
        const greedy = mse && greedyOn() && session.timeline === "vod" && cur.media.kind === "video";
        if (mse) {
          let config = { enableWorker: false, startPosition: localStart, maxBufferLength: 20, maxBufferSize: 60 * 1000 * 1000,
            backBufferLength: 20, fragLoadingMaxRetry: 6, manifestLoadingMaxRetry: 4 };
          // Day 23 (docs/STREAMING.md "Day 23: Chrome plays through a NAS drop"): fragment retries at most 2 s apart,
          // 14 tries, as the web player's (fragLoadingMaxRetry alone keeps hls.js's 1, 2, 4, 8 s: a NAS back unasked 8 s),
          // and no answer (HTTP 0) retried with the TV online too (hls.js: only while navigator.onLine is false).
          const defaults = window.Hls.DefaultConfig || {};
          const policy = defaults.fragLoadPolicy && defaults.fragLoadPolicy.default;
          const lists = defaults.playlistLoadPolicy && defaults.playlistLoadPolicy.default;
          const unanswered = (retry, n, response) => !!response && response.code === 0 && n < retry.maxNumRetry;
          if (policy) config.fragLoadPolicy = { default: Object.assign({}, policy, {
            timeoutRetry: Object.assign({}, policy.timeoutRetry, { maxNumRetry: 6 }),
            errorRetry: { maxNumRetry: 14, retryDelayMs: 1000, maxRetryDelayMs: 2000,
              shouldRetry: (retry, n, timeout, response, would) => would || unanswered(retry, n, response) } }) };
          if (lists) config.playlistLoadPolicy = { default: Object.assign({}, lists, {
            errorRetry: { maxNumRetry: 14, retryDelayMs: 1000, maxRetryDelayMs: 2000,
              shouldRetry: (retry, n, timeout, response, would) => (response && response.code === 0 ? unanswered(retry, n, response)
                : would && n < lists.errorRetry.maxNumRetry) } }) }; // an answered error: as many tries as before
          if (greedy) {
            const name = CS.greedyName(cur.media, "a" + cur.audio, text);
            const playlistUrl = CS.resolveUrl(session.playlist, location.href);
            const storing = !!cache.store && cache.budget > 0;
            const feed = cur.feed = CS.createFeed({
              playlist: playlistUrl, text, name, title: titleEl.textContent,
              store: storing ? cache.store : null, fetcher: meterFetch(cur, seq), budget: () => cache.budget,
              memoryCap: CS.memoryBudget(navigator.deviceMemory, storing),
              onDead: (ex) => {
                if (cur !== s || cur.feed !== feed) return;
                if (ex && ex.stopped) restartStopped(now());
                else if (ex && ex.ended) encoderEnded(null); // day 6: what the feed holds plays first
                else recover(now(), "Reconnecting…");
              },
              onLost: (ex) => feedLost(cur, seq, feed, ex), // #80: a plain 404, maybe a release: asked before onDead
              onChange: () => { if (cur === s && cur.feed === feed && osdOn()) renderBar(); },
            });
            feed.start();
            window.__csTv = Object.assign(window.__csTv || {}, { feed }); // diagnostics and tests
            // Depth comes from the feed (storage reads are instant), so hls.js keeps a small buffer in RAM.
            config = Object.assign(config, { maxBufferLength: 30, maxMaxBufferLength: 60, fLoader: CS.greedyLoader(feed, window.Hls.DefaultConfig.loader) });
          }
          cur.engine = greedy ? "hls.js + greedy cache" : "hls.js";
          const hls = cur.hls = new window.Hls(config);
          CS.firstReloadOnce(hls, window.Hls.Events); // day 24
          CS.holdEdgeReplay(hls); // day 47
          hls.on(window.Hls.Events.ERROR, (_ev, data) => {
            if (cur !== s || seq !== cur.seq) return;
            // Day 9: a fetch that got no answer is a dead link or a NAS not answering, never a slow link (CS.slowLink).
            if (data.type === window.Hls.ErrorTypes.NETWORK_ERROR && cur.link && cur.link.seq === seq) cur.link.netError = true;
            if (CS.stoppedBy(data.networkDetails)) return restartStopped(now()); // no retries, no "Reconnecting…"
            if (CS.endedBy(data.networkDetails)) { // its encoder stopped (day 6): what arrived plays, then once more
              // As the web player: only a fragment it never wrote stops the loading; a playlist's 404 leaves hls.js
              // loading what that playlist listed. The spot is that fragment, or where the listing ended.
              if (data.frag && hls.stopLoad) hls.stopLoad();
              const frag = data.frag && isFinite(data.frag.start) && data.frag.start >= 0 ? cur.offset + data.frag.start : null;
              return encoderEnded(frag);
            }
            // Its encoder's stop is pending: the errors that follow (hls.js giving up on the playlist, the feed's dead
            // fragments) are that stop, not a lost connection. encoderDue acts where the picture runs out.
            // Day-6 review 5: but a fatal media error means what it holds won't play: the stop is due now (encoderDue
            // waited on that buffer for good otherwise, with a spinner and no words).
            if (cur.encoderEnd && cur.encoderEnd.seq === seq) {
              if (data.fatal && data.type === window.Hls.ErrorTypes.MEDIA_ERROR) { cur.encoderEnd.broken = true; encoderDue(); }
              return;
            }
            // Day 47 (clearstream-nas/docs/STREAMING.md "Day 47: engine restart mid-play"): the stream ended early under
            // a playing film (the download engine restarted) and hls.js refused the next append "MediaSource
            // readyState: ended". hls.js settles that itself before this listener (its onErrorOut, registered as hls.js
            // is made): recoverMediaError re-attaches the element, so it already reads paused here (no "pause" event:
            // the load algorithm), and its "emptied" comes next. `runs` says whether it was playing.
            // The web player sat on a still picture until Play. A film that was playing plays on; if it still won't
            // play 3 s later, this part loads again with words. One the viewer paused stays paused.
            if (!data.fatal && /readyState: ended/.test((data.error && data.error.message) || "")) {
              const fix = cur.endedFix;
              if (cur.runs && !cur.viewerPaused && !(fix && fix.seq === seq && Date.now() - fix.when < 2000)) {
                const mine = cur.endedFix = { seq: seq, when: Date.now(), timer: 0 }, at = Math.max(cur.seenAt || 0, now());
                const back = () => {
                  video.removeEventListener("emptied", back);
                  clearTimeout(mine.timer);
                  if (cur !== s || seq !== cur.seq || cur.viewerPaused) return;
                  video.play().catch(() => {});
                  mine.timer = setTimeout(() => {
                    if (cur === s && seq === cur.seq && !cur.viewerPaused && video.paused) recover(Math.max(at, now()), "Loading this part again…");
                  }, 3000);
                };
                video.addEventListener("emptied", back, { once: true });
                // hls.js stopped loading instead (no re-attach): it plays out what it holds, as before.
                mine.timer = setTimeout(() => video.removeEventListener("emptied", back), 2000);
              }
              return; // never the fatal paths below: nothing was refused for its bytes
            }
            if (!data.fatal) return;
            if (data.type === window.Hls.ErrorTypes.NETWORK_ERROR) playOnThenRecover(cur, seq, hls);
            else if (data.type === window.Hls.ErrorTypes.MEDIA_ERROR && !cur.mediaRecovered) { cur.mediaRecovered = true; hls.recoverMediaError(); }
            else if (!cur.triedNative && video.canPlayType("application/vnd.apple.mpegurl")) {
              cur.triedNative = true;
              lsSet("engine", "native");
              recover(now(), "Switching to the TV’s own player…");
            } else { hide(spinner); note("This video can’t be played on this TV."); }
          });
          // Where an event playlist's listing ends, in film time (day 6, as the web player's day-5 review): when the
          // next playlist ask says the encoder stopped, that is where it stopped.
          if (window.Hls.Events.LEVEL_LOADED) hls.on(window.Hls.Events.LEVEL_LOADED, (_ev, data) => {
            const details = data && data.details;
            const frags = details && details.fragments, last = frags && frags.length ? frags[frags.length - 1] : null;
            const edge = details && isFinite(details.edge) ? details.edge : last ? last.start + last.duration : NaN;
            if (cur === s && seq === cur.seq && details && details.live && isFinite(edge) && edge > 0) cur.listedTo = { seq, at: cur.offset + edge };
          });
          // Day 9: hls.js's own fragments, for the slow-link measure (CS.slowLink). With the greedy feed, hls.js's
          // fragments come from the feed's memory, so the feed's own fetches are measured instead (meterFetch).
          const linkOf = () => (cur === s && seq === cur.seq && cur.link && cur.link.seq === seq ? cur.link : null);
          if (!greedy && window.Hls.Events.FRAG_LOADING) hls.on(window.Hls.Events.FRAG_LOADING, (_ev, data) => {
            const link = linkOf(), frag = data && data.frag;
            if (link && frag) link.flight = { frag, at: Date.now(), mark: "", movedAt: Date.now(), duration: frag.duration };
          });
          if (!greedy && window.Hls.Events.FRAG_LOADED) hls.on(window.Hls.Events.FRAG_LOADED, (_ev, data) => {
            const link = linkOf(), frag = data && data.frag, stats = frag && frag.stats, loading = stats && stats.loading;
            if (!link || !frag) return;
            if (link.flight && link.flight.frag === frag) link.flight = null;
            link.netError = false; // the NAS answered
            // `wire`: from the answer's headers (hls.js's `loading.first`) to its last byte: the connection's part.
            if (loading && loading.end > 0) {
              link.frags.push({ bytes: stats.loaded || 0, wire: loading.end - (loading.first > 0 ? loading.first : loading.start), duration: frag.duration });
              if (link.frags.length > 20) link.frags.shift();
            }
          });
          hls.loadSource(session.playlist);
          hls.attachMedia(video);
          hls.on(window.Hls.Events.MANIFEST_PARSED, () => {
            if (cur !== s || seq !== cur.seq) return;
            if (cur.viewerPaused) return readyPaused(cur, localStart);
            arrived(cur, localStart); // day 12 (U12-1): hls.js gets to startPosition after this event
            video.play().catch(() => {
              // Ready but not allowed to start on its own: "Reconnecting…" would no longer be true.
              hide(spinner);
              if (cur.retryNote && noteEl.textContent === cur.retryNote) note(null);
              showOsd(playBtn);
            });
          });
        } else {
          cur.engine = plane ? "Android player" : "TV’s own HLS player";
          video.src = session.playlist;
          video.addEventListener("loadedmetadata", function once() {
            video.removeEventListener("loadedmetadata", once);
            if (cur !== s || seq !== cur.seq) return;
            if (localStart > 0) video.currentTime = localStart;
            if (cur.viewerPaused) return readyPaused(cur, localStart);
            arrived(cur, localStart);
            video.play().catch(() => {
              // As the hls.js branch (day-5 review F6): ready but not allowed to start on its own, so a reconnect's
              // words would no longer be true. The play button shows instead.
              hide(spinner);
              if (cur.retryNote && noteEl.textContent === cur.retryNote) note(null);
              showOsd(playBtn);
            });
          });
        }
      });
    }
    // A new session is ready and the viewer had paused (U6-1, day 6): it stays paused there, as the web player does.
    // Before, every load called play(), so a restarted server resumed a film the viewer had paused. A note of this
    // reload ("Reconnecting…", busy, its encoder stopped) would no longer be true: it says the film is ready and
    // paused, until the picture plays. The spinner goes, so nothing looks stuck. hls.js reaches the VOD timeline's
    // start a little after the manifest, so the point is saved only once the element is there (onTime): a Back in
    // between must not save 0:00.
    // Day 12 (U12-1; docs/PLAY-NOW.md "Day 12: TV page"): the same for a start that plays. MANIFEST_PARSED marked the
    // position known with the element still at its 0:00, so a Back 0.3 s after opening Continue watching saved 0:00
    // over 1:34 on native VOD (offset 0), and the episode left Continue watching. The position is known once the
    // element has reached its start (or passed it: `reached`), or the viewer moves (seekTo).
    function reached(localStart) { return (video.currentTime || 0) >= localStart - 3; }
    function arrived(cur, localStart) {
      if (reached(localStart)) cur.positionReady = true;
      else cur.spotDue = localStart;
    }
    function readyPaused(cur, localStart) {
      arrived(cur, localStart);
      drawSubs();
      hide(spinner);
      if (cur.retryNote && noteEl.textContent === cur.retryNote) note("Ready. Paused at " + CS.fmtTime(cur.loadStart) + ".");
      paintPlay();
      showOsd(playBtn);
    }
    // Another screen took this session's place (PT-3, day 3: X-Clearstream-Stopped on its 404). Not a network
    // problem, so no "Reconnecting…" and no backoff: start again at once, and the start's answer is what shows,
    // the server's reason (409: "Your account is already playing on 2 other screens… Playback here stopped when one
    // of them started…") or the film again when the account has room by then.
    // Once per load (day-4 review): hls.js reports the playlist's 404 and each fragment's, and the feed its own, so one
    // stop could start two sessions, the second stopping the first.
    function restartStopped(at) {
      if (!s || s.restartedSeq === s.seq) return;
      s.restartedSeq = s.seq;
      s.session = null; // already gone on the server: no DELETE for it
      load(at);
    }
    // Day 41 (README "Day 41: a lost session picks itself up"): the NAS no longer knows this session at all (its plain
    // 404s, CS.sessionBeat). A restart or a deploy forgets every session; a TV playing what it holds (a stored film, a
    // long run ahead) fetched nothing, so nothing failed, and it played on with no session: the NAS couldn't see the
    // watcher or hand the film to another screen, and the 12-12 Nebula ended on Home when its run did. Now a fresh
    // session starts where the picture is, in the web player's calm words (its pickUp), with the stored fragments
    // read again from storage (the feed's name is the film's, not the session's). Once per load, as restartStopped.
    // #80 (README "#80: a film playing through a release"): the stored film's feed (greedy) first picks the film up
    // under the picture (pickUp), when it plays with more than PICK_UP_AHEAD_S held; `reload` (or no pick-up) as above.
    function sessionGone(id, reload) {
      if (!s || s.session !== id || s.restartedSeq === s.seq) return;
      const cur = s, seq = s.seq, feed = s.feed;
      if (feed && !reload) {
        pickUp(cur, seq, feed).then((ok) => { if (!ok && cur === s && seq === cur.seq) sessionGone(id, true); });
        return;
      }
      s.restartedSeq = s.seq;
      s.session = null; // already gone on the server: no DELETE for it
      const text = "Picking it up again where you are…";
      note(text);
      s.retryNote = text; // the note goes once the picture plays (onPlaying)
      load(now());
    }
    // #80 (README "#80: a film playing through a release"): a release (an app restart) forgets every session. A TV
    // playing a stored film through its feed (greedy) heard it at the feed's next fragment, a plain 404, and reloaded
    // under "Reconnecting…" (the feed's onDead), or 20 s later at the playing beat's two 404s (sessionGone) when the
    // feed held everything: the picture stopped either way, with a minute held. Now the feed waits (its onLost) while
    // the session's /stats is asked once. Forgotten (a plain 404): a fresh session where the picture is (`pickUp`), its
    // ask checking sign-in and the person's access again, and the feed goes on with its fragments (feed.resume) under
    // the playing picture: hls.js asks the feed by fragment number, so it never sees the change. Another screen's stop
    // or an ended encoder (their headers): as before. No answer (the NAS not back yet), or the session still known:
    // the 404 as before (feed.fail, onDead, "Reconnecting…").
    function feedLost(cur, seq, feed, ex) {
      const id = cur.session;
      const fail = (why) => { if (why) Object.assign(ex, why); feed.fail(ex); };
      if (cur !== s || seq !== cur.seq || cur.feed !== feed || !id) return fail();
      fetch("/api/media/hls/" + encodeURIComponent(id) + "/stats", { credentials: "same-origin" }).then((r) => r, () => null).then((r) => {
        if (cur !== s || seq !== cur.seq || cur.feed !== feed || cur.session !== id) return fail();
        const stopped = CS.stoppedBy(r), ended = CS.endedBy(r);
        if (stopped || ended) return fail({ stopped, ended });
        if (!r || r.status !== 404) return fail(); // no answer, or it knows the session: not a release
        sessionGone(id); // the pick-up, or the reload
        if (feed.lost && !cur.pickingUp && cur === s && cur.feed === feed) fail(); // neither started: as before
      });
    }
    // Only over more than PICK_UP_AHEAD_S of the film held (the web player's: a new session's start takes ~0.3 s), the
    // picture playing. One at a time (the beat and the feed can both hear the same release). True once the feed plays
    // the new session's fragments; false leaves the feed as it was, the new session (if any) given back.
    const PICK_UP_AHEAD_S = 3, PICK_UP_AHEAD_S_QUIET = 8, PICK_UP_WORDS = "Picking it up again where you are…";
    // #937 review S1: the whole pick-up's longest wait (the fresh playlist's 20 s, plus the start and the encoding check).
    // An ask that never answers (no timeout on fetch) left it waiting for ever, with no reload; now it gives up then.
    const PICK_UP_MAX_MS = 25000;
    function pickUpHeld(feed, at) { // the feed's run too (heldAhead below is the element's alone)
      const b = video.buffered, t = video.currentTime || 0;
      let ahead = 0;
      for (let i = 0; b && i < b.length; i++) if (b.start(i) <= t + 0.1 && b.end(i) > t) ahead = b.end(i) - t;
      return Math.max(ahead, feed.aheadOf(at));
    }
    function pickUp(cur, seq, feed) {
      if (cur.pickingUp) return cur.pickingUp;
      let over = false; // past PICK_UP_MAX_MS: whatever answers later is given back
      const live = () => !over && cur === s && seq === cur.seq && cur.feed === feed;
      const giveBack = (session) => { if (session && session.session) api("/api/media/hls/" + session.session, { method: "DELETE" }).catch(() => {}); };
      let said = null;
      const task = CS.task(function* () {
        const at = now(), held = pickUpHeld(feed, at);
        if (!CS.playingNow(video) || held <= PICK_UP_AHEAD_S) return false;
        // #894 review: the web's rule (day 34): over PICK_UP_AHEAD_S_QUIET held the picture plays on through the pick-up,
        // so no words; with less, the run may end before the fresh playlist answers (a NAS still starting: 503s for
        // ~15 s), and a still picture with no words looked broken. The words say so, and go once it plays on.
        said = held > PICK_UP_AHEAD_S_QUIET ? null : PICK_UP_WORDS;
        if (said) { note(said); cur.retryNote = said; }
        let session;
        try {
          session = yield api("/api/media/" + cur.media.id + "/hls?start=" + at.toFixed(2) + "&audio=" + cur.audio + "&native_vod=true&keep=1", { device: true }); // keep: 12-28, #1171
        } catch (e) {
          return false; // refused (a 409, a 403 now) or no answer: the reload says why
        }
        if (!live() || session.timeline !== "vod") { giveBack(session); return false; }
        let text = null;
        const deadline = Date.now() + 20000;
        while (!text && live() && Date.now() < deadline) {
          let res = null;
          try { res = yield fetch(session.playlist, { credentials: "same-origin" }); } catch (e) {}
          if (res && res.ok) text = yield res.text();
          else if (res && res.status !== 503) break;
          if (!text) yield CS.delay(1000); // a 503, no answer, or an empty 200 (#894 review): asked again a second later
        }
        const url = CS.resolveUrl(session.playlist, location.href);
        // #876 review: its fragments must decode like those held (the encoding can change across a release: the GPU's
        // session limit, a copy now converted); otherwise, or not known, the reload at the same place.
        const same = !!text && live() && (yield feed.sameEncoding(text, url, at, Math.max(1000, deadline - Date.now())));
        if (!same || !live() || !feed.resume(text, url)) { giveBack(session); return false; }
        cur.session = cur.vodSession = session.session;
        // Played on: no "playing" event clears it (the words of either path: 8 s or less, or a wait over more).
        if (CS.playingNow(video) && cur.retryNote === PICK_UP_WORDS && noteEl.textContent === PICK_UP_WORDS) note(null);
        return true;
      });
      // One timer around the whole task (a race, not AbortController: old TVs). Its outcome settles in microtasks, before
      // any timer, so a pick-up that played on is never also given up.
      let timer = null;
      const capped = new Promise((resolve) => { timer = setTimeout(() => { over = true; resolve(false); }, PICK_UP_MAX_MS); });
      cur.pickingUp = Promise.race([task.then((ok) => ok, () => false), capped])
        .then((ok) => { clearTimeout(timer); cur.pickingUp = null; return ok; });
      return cur.pickingUp;
    }
    // Day 8 (docs/PLAY-NOW.md "Day 8: apps"; the web player's card, "Day 7: screens"): the screen limit's 409 was a dead
    // end here, the same answer for 10 minutes. The server names the screen that took this one's place and when
    // (/screens/taken), and "Play here instead" takes it back (/screens/take-back; that screen then shows this card).
    // Only the viewer's press asks for it: a reconnect, a restart for another screen or a reload never does, so two
    // screens never take turns by themselves. An older server, or no record: the 409's own words, as before.
    function screensTaken(cur, seq, start, refused) {
      hide(spinner);
      note(refused || "This can’t be played right now.");
      api("/api/media/screens/taken").catch(() => null).then((taken) => {
        if (cur !== s || seq !== cur.seq || !taken || !taken.text) return; // left, or another load since: nothing opens
        const text = CS.takenWords(taken, Date.now()); // day 12: a clock time ("since 03:10"), never a stale "1 s ago"
        note(text);
        screensCard(cur, seq, start, text, "");
      });
    }
    // Day 13 (docs/PLAY-NOW.md "Day 13: apps" item 2; the web player's day-12 U12-6 `takenAgain`, docs/IOS-PLAYBACK.md
    // "Day 12: player 2" item 2): the card showed the NAS's answer from when it came up, so a screen that went quiet or
    // stopped while it showed was still "playing… Play here instead to stop it there" minutes later. While this card
    // shows (the same modal, this viewing, no load since), the NAS is asked again every 12 s. New words
    // replace the old ones only when they differ (the quiet words, "It has stopped since"); an answer with no words or
    // no answer keeps them. A failed take-back reopens the card with the newest words.
    function screensCard(cur, seq, start, text, said) {
      const shown = { text };
      openModal("Playing on too many screens", text, [
        { label: "Play here instead", primary: true, run: () => takeBack(cur, seq, start, shown.text) },
        { label: "Back", run: () => { if (cur === s) P.close(); } },
      ], said);
      const card = modal, words = card.el.querySelector("p");
      const showing = () => !!words && modal === card && cur === s && seq === cur.seq;
      const again = () => setTimeout(() => {
        if (!showing()) return; // the card went
        api("/api/media/screens/taken").then((next) => {
          if (!showing()) return;
          const t = next && next.text ? CS.takenWords(next, Date.now()) : null;
          if (t && t !== shown.text) {
            if (noteEl.textContent === shown.text) note(t);
            shown.text = words.textContent = t;
          }
          again();
        }, again);
      }, 12000);
      again();
    }
    // One press, one ask: the card closes as it is pressed. The start goes ahead only while this viewing is still the
    // one open and nothing loaded since (Back while the NAS answered: nothing reopens). A 409 means no screen holds this
    // one's place any more, so the start goes ahead and shows its own answer. Any other failure says why, on the card.
    function takeBack(cur, seq, start, text) {
      if (cur !== s || seq !== cur.seq) return;
      hide(spinner, false);
      note(null);
      const again = () => {
        if (cur !== s || seq !== cur.seq) return;
        cur.viewerPaused = false; // "Play here": it plays
        load(start);
      };
      api("/api/media/screens/take-back", { method: "POST" }).then(again, (failure) => {
        if (failure && failure.status === 409) return again();
        if (cur !== s || seq !== cur.seq) return;
        hide(spinner);
        note(text);
        screensCard(cur, seq, start, text, failure && failure.status === 0
          ? "Can’t reach your library. Check the TV’s connection, then try again."
          : (failure && failure.status !== 401 && failure.message) || "That didn’t work. Try again.");
      });
    }
    // The TV's own player reports a dead session as a media error: ask the server whether another screen took it.
    function nativeError() {
      const cur = s, session = s.session, seq = s.seq, at = now();
      const still = () => cur === s && seq === cur.seq && cur.session === session;
      if (!session) return recover(at, "Reconnecting…");
      fetch("/api/media/hls/" + session + "/stats", { credentials: "same-origin" }).then((r) => {
        if (!still()) return;
        if (CS.stoppedBy(r)) restartStopped(at);
        else if (CS.endedBy(r)) encoderEnded(null); // day 6: the element's error is where the picture ran out
        else recover(at, "Reconnecting…");
      }, () => { if (still()) recover(at, "Reconnecting…"); });
    }
    // ----- its encoder stopped (day 6; docs/PLAY-NOW.md "Day 6")
    // Day 5's server ends a session whose encoder stopped with an error after writing part of the film (a damaged spot,
    // a killed or out-of-memory ffmpeg) and says so (CS.endedBy). Before, the TV said "Reconnecting…" though the network
    // was fine. As the web player: what this load holds plays first; where it runs out, the film starts again once, in
    // the same mode, saying what happened. Never "Reconnecting…". A second stop within ENCODER_AGAIN s of film of the
    // first, or a start there that the server can't convert (422), is the copy: "This copy is damaged around …", with a
    // way out (a minute further on, or Back). One stop is not damage (a killed encoder is no damaged file), and the web
    // player's repair chain (re-encode, skips) is not repeated here. A download gets two restarts between pictures;
    // near the film's end nothing is done: it ends there.
    const ENCODER_AGAIN = 30;
    const encoderWords = (at) => "Your library stopped preparing the film at " + CS.fmtTime(at) + ". Starting it again…";
    function heldAhead() {
      const b = video.buffered, t = video.currentTime || 0;
      let ahead = 0;
      for (let i = 0; b && i < b.length; i++) if (b.start(i) <= t + 0.05) ahead = Math.max(ahead, b.end(i) - t);
      return ahead;
    }
    // Day 22 P0 (clearstream-nas/docs/STREAMING.md "Day 22: P0 — play through a NAS drop"): hls.js gave up with film
    // still buffered. It plays on with no words while hls.js asks again quietly, backing off; a fragment that lands ends
    // the outage. Only a buffer run dry, a stop or a pause reconnects (before: "Reconnecting…" and a new session at once).
    function playOnThenRecover(cur, seq, hls) {
      if (cur.playOn && cur.playOn.seq === seq) return;
      if (video.paused || heldAhead() <= 0.5) return recover(now(), "Reconnecting…");
      const on = cur.playOn = { seq, retry: Date.now() + 2000, tries: 1, t: -1, movedAt: Date.now() };
      hls.on(window.Hls.Events.FRAG_LOADED, () => { if (cur.playOn === on) cur.playOn = null; });
      (function playOnLook() {
        if (cur !== s || seq !== cur.seq || cur.playOn !== on) return;
        const t = video.currentTime || 0;
        if (t > on.t + 0.05) { on.t = t; on.movedAt = Date.now(); }
        if (video.paused || heldAhead() <= 0.5 || Date.now() - on.movedAt > 1000) { cur.playOn = null; return recover(now(), "Reconnecting…"); }
        if (Date.now() >= on.retry && hls.startLoad) { on.retry = Date.now() + Math.min(5000, 2000 * Math.pow(2, on.tries++)); hls.startLoad(-1); }
        setTimeout(playOnLook, 250);
      })();
    }
    // `spot`: the film time of a fragment it never wrote, when known; else where this load's live playlist was listed
    // to; else (the TV's own player, the greedy feed) where the load runs out. The earliest known wins.
    function encoderEnded(spot) {
      if (inactive()) return;
      if (!s.encoderEnd || s.encoderEnd.seq !== s.seq) s.encoderEnd = { seq: s.seq, spot: null };
      const e = s.encoderEnd;
      const known = [e.spot, spot, s.listedTo && s.listedTo.seq === s.seq ? s.listedTo.at : null]
        .filter((x) => typeof x === "number" && isFinite(x));
      e.spot = known.length ? Math.min.apply(null, known) : null;
      encoderDue();
    }
    // True when it acted. Waits, looking every second, while this load still has half a second or more to play
    // (paused or not), or a seek that lands in what it holds.
    function encoderDue() {
      const e = s && s.encoderEnd;
      if (!e) return false;
      clearTimeout(s.encoderTimer);
      if (e.seq !== s.seq) { s.encoderEnd = null; return false; }
      const held = heldAhead();
      if (!e.broken && s.positionReady && !video.error && !video.ended && (held >= 0.5 || (video.seeking && held > 0))) {
        s.encoderTimer = setTimeout(encoderDue, 1000);
        return false;
      }
      s.encoderEnd = null;
      // `at`: where the film starts again; `stop`: where its encoder stopped (the words, and the ENCODER_AGAIN rule).
      const at = now(), end = total(), stop = e.spot != null ? e.spot : at;
      if (s.started && end && at >= end - Math.max(10, end * 0.02)) { tailDue(); return false; }
      if (s.info.downloading) {
        // Give a download two restarts between pictures. A failed read is no evidence of damage.
        s.exits++;
        if (!inactive()) recover(at, encoderWords(stop));
        else {
          const cur = s;
          cur.seq++;
          acc.reset();
          endHls();
          hide(spinner);
          note(null);
          openModal("Not ready to play yet", "", [
            { label: "Try again", primary: true, run: () => { if (cur === s) { s.exits = 0; load(at); } } },
            { label: "Back", run: () => { if (cur === s) P.close(); } },
          ]);
        }
        return true;
      }
      if (s.encoderStop && Math.abs(stop - s.encoderStop.at) < ENCODER_AGAIN) { encoderDamage(stop); return true; }
      s.encoderStop = { at: stop };
      note(encoderWords(stop));
      s.retryNote = noteEl.textContent; // a ready start the TV won't play by itself drops it (the play button shows)
      load(at);
      return true;
    }
    // `refused` (day-6 review 4): the start again after one stop answered 422, so the card says that, not "twice".
    function encoderDamage(spot, refused) {
      if (!s) return;
      const cur = s;
      cur.encoderStop = null;
      cur.encoderEnd = null;
      clearTimeout(cur.encoderTimer);
      cur.seq++; // nothing still on its way for this load starts the film again behind the card
      reportDamage(cur, spot, refused); // before endHls: the report names the engine that played it
      pauseOwn();
      endHls();
      hide(spinner);
      note("This copy is damaged around " + CS.fmtTime(spot) + ".");
      const end = total(), past = spot + 60, buttons = [];
      if (!end || past < end - 10) {
        buttons.push({ label: "Skip ahead 1 minute", primary: true, run: () => { if (cur === s) { note(null); cur.viewerPaused = false; load(past); } } }); // going on: it plays
      }
      buttons.push({ label: "Back", primary: !buttons.length, run: () => { if (cur === s) P.close(); } });
      openModal("This copy is damaged", "It’s damaged around " + CS.fmtTime(spot) + (refused
        ? ": your library stopped preparing the film there, and can’t convert it from that point."
        : ": your library stopped preparing the film there twice."), buttons);
    }
    // Day 7: the card's spot goes to library health, as the web player's reportDamaged, once a viewing for each spot.
    function reportDamage(cur, spot, refused) {
      const body = CS.damageReport(spot, refused, {
        mode: cur.info.mode || "", native: !cur.hls, engine: cur.hls ? "mse" : cur.plane ? "plane" : "native", greedy: !!cur.feed, position: spot,
        agent: ("Clearstream TV " + VERSION + " (" + platform + ") " + navigator.userAgent).slice(0, 160),
      });
      if (!body || cur.damageReported[body.damaged_at]) return;
      cur.damageReported[body.damaged_at] = true;
      api("/api/media/" + cur.media.id + "/diagnostic", { method: "POST", json: body }).catch(() => {});
    }
    function recover(at, text) {
      if (inactive()) return;
      const cur = s;
      // Day 10: within 5 s of coming back, a reconnect is the leave's (the session ended while the TV was away), not a
      // lost connection: the leave's words. A real outage later still says "Reconnecting…".
      if (text === "Reconnecting…" && Date.now() - backAt < 5000) text = "Loading this part again…";
      cur.recoveries = cur.recoveries.filter((t) => Date.now() - t < 120000);
      cur.recoveries.push(Date.now());
      note(text);
      cur.retryNote = text;
      const wait = Math.min(15000, 1000 * Math.pow(2, Math.max(0, cur.recoveries.length - 2)));
      const seq = cur.seq;
      // The note stays until the picture plays (onPlaying). The load's own words win (day 5, TV harness): a refusal
      // after a busy retry, a second "busy" or a stop must not be wiped when the load returns, which left a black
      // screen with no words.
      setTimeout(() => {
        if (cur === s && seq === cur.seq) {
          load(at).catch((e) => { if (cur === s) { hide(spinner); note(e.message || "This can’t be played right now."); } });
        }
      }, wait);
    }

    // ----- the NAS's start limit (day 12; clearstream-nas/docs/PLAY-NOW.md "Day 12: apps and the start limit")
    // The NAS starts at most 20 event-HLS sessions per sign-in in 10 s (docs/STREAMING.md "Day 12 follow-up: server"
    // item 4); the 21st ask gets 429 with Retry-After, and nothing was started or stopped. The TV showed the server's
    // sentence and stopped there: a held key or a fast run of presses ended the film. Now a 429 waits Retry-After
    // (CS.limitWaitMs: 1..10 s), saying so in the web player's words (its day-4 `slowDown`), and then loads the newest
    // spot asked meanwhile (a seek, a key, a quality or soundtrack change only move it: load's hold). Never counted as a
    // reconnect. Seeks that reload (event HLS) are also spaced 2 s apart (startHold): the accumulator keeps
    // the target on the bar and sends the newest, so even presses just slower than its quiet start at most ~5 times
    // in 10 s, not 14.
    const SLOW_DOWN_WORDS = "Your library asked this screen to slow down. Going on in a moment…";
    function slowDown(cur, start, retryAfter) {
      const wait = CS.limitWaitMs(retryAfter);
      cur.limitedUntil = Date.now() + wait;
      cur.limitedSpot = start;
      note(SLOW_DOWN_WORDS);
      cur.retryNote = SLOW_DOWN_WORDS; // gone once the picture plays (onPlaying), as a reconnect's words
      const seq = cur.seq;
      setTimeout(() => {
        if (cur !== s || seq !== cur.seq) return;
        cur.limitedUntil = 0;
        if (acc.target != null) { acc.commit(); return; } // presses still adding up: their target is the newest spot
        load(cur.limitedSpot).catch((e) => { if (cur === s) { hide(spinner); note(e.message || "This can’t be played right now."); } });
      }, wait);
    }
    // The ms a committed seek must still wait: the NAS's Retry-After while it holds, and 2 s since the last
    // start for a seek that starts one (not native VOD's whole-film timeline: its seeks start nothing).
    function startHold() {
      if (!s) return 0;
      const limited = s.limitedUntil ? s.limitedUntil - Date.now() : 0;
      const reloads = !(s.offset === 0 && (s.hls || video.src));
      const spaced = reloads && s.startedAt ? s.startedAt + 2000 - Date.now() : 0;
      return Math.max(0, limited, spaced);
    }

    // ----- quality and a slow link (day 9; docs/PLAY-NOW.md "Day 9: apps")
    // The web player's day-8 rule (docs/IOS-PLAYBACK.md "Day 8: player"), for the TV. On a link slower than the film,
    // the TV showed only its spinner, stop after stop, at the film's one quality. Now, once the picture has waited
    // SLOW_SAY_MS with nothing to play and the link is measured slower than the film (CS.slowLink: this load's
    // fragments, from the greedy feed's own fetches or hls.js's), the note says so with both speeds. After
    // STEP_SLOW_MS of such waiting within STEP_WINDOW_MS, Auto starts again once at the same spot with the NAS's lower
    // quality (`quality=low`, docs/STREAMING.md "Day 8: server"), saying so, and "Playing a lower quality because your
    // connection is slow" once it plays. Once a viewing: a later stop gets the words only. The Quality menu (Auto /
    // Lower) is the way back, and a way down by choice. Never claimed for a link that keeps up, a dead link or a NAS
    // that isn't answering (no claim from CS.slowLink), a stall with data held (heldAhead), the TV's own player (it
    // shows the app no fragments), a file still downloading, an encoder stop on its way, or a busy TV whose own
    // timers ran late (STEP_BUSY_MS: its measures were late too). The NAS's answer decides: its `quality` is what plays.
    // Day 27 (lean): the single-use ones are written where they are used: SLOW_SAY_MS 3000 (owner 12-25; was 1500), STEP_WINDOW_MS 60000,
    // STEP_SLOW_MS 15000, STEP_BUSY_MS 2500, QUALITY_NOTE_MS 10000, and the words of the quality menu (Auto, Lower),
    // the first wait (day 12 apps 2, D12-16: "Starting as soon as enough has loaded…") and the step down's note.
    const SLOW_WORDS = "Your connection is slower than this film needs", PAUSE_HINT = "Pause to let it load ahead.";
    const STEPPING_WORDS = "Your connection is slow. Switching to a lower quality…";
    const NO_LOWER_WORDS = "Your library couldn’t play this film at a lower quality just now";
    const LOW_FAILED_WORDS = "Your library couldn’t start the lower quality. Going on at the film’s own quality…";
    let watchLast = 0;
    function qualityCan() { return !!s && s.media.kind === "video" && !!s.info.convertible && !s.info.downloading; }
    // Day 12 follow-up: the NAS's words while its refusal holds (`s.lowRefusedUntil`: Infinity for the viewing, or the
    // end of `gpu_off`'s 10 minutes; CS.lowHoldMs), else "". The menu is drawn afresh at each open, so it follows.
    function lowRefusedNow() { return s && s.lowRefused && Date.now() < s.lowRefusedUntil ? s.lowRefused : ""; }
    function markQuality() {
      if (!s) return;
      hide(qualityBtn, !qualityCan());
      qualityBtn.classList.toggle("on", !!s.low);
      fill(qualityBtn, icon("settings"), span("cap", s.low ? "Quality (Lower)" : "Quality"));
      qualityBtn.setAttribute("aria-label", s.low ? "Quality (Lower)" : "Quality");
    }
    // Lower: the lower quality at the same spot, with no note (the viewer chose it). Auto: the film's own quality, and
    // Auto may step down once more after a fresh measure.
    function pickQuality(v) {
      if (!s || (v === "low" && lowRefusedNow())) return; // day 12: greyed out, nothing to ask
      const was = s.low;
      s.pick = v;
      s.stepped = false;
      s.slowTicks = [];
      s.low = v === "low";
      markQuality();
      if (s.low !== was) load(now());
    }
    // The NAS's answer to a session ask: `quality` is what this session plays. A lower quality asked for and not given
    // is not claimed: the film plays on as it is, the NAS's reason said once it plays, and Auto doesn't try again in
    // this viewing.
    function qualityHeard(cur, seq, session) {
      if (cur.low && session.quality !== "low") {
        cur.low = false;
        cur.stepped = true;
        cur.pick = "auto";
        const why = session.quality_reason;
        cur.qualityNote = { seq, text: typeof why === "string" && why ? why : NO_LOWER_WORDS };
        // Day 12: a refusal that can't change in this viewing (`quality_code`, CS.lowForGood) greys Lower out too, so
        // the viewer's next press doesn't restart the film for the same answer. Others: as before.
        // Day 12 follow-up: or for the time its code holds (`gpu_off`: 10 minutes; CS.lowHoldMs), `no_gpu` for good.
        const holdMs = CS.lowHoldMs(session.quality_code);
        if (holdMs > 0) {
          cur.lowRefused = cur.qualityNote.text;
          cur.lowRefusedUntil = Date.now() + holdMs;
        }
      } else if (cur.low && cur.stepped && cur.pick === "auto" && !cur.steppedSaid) {
        cur.steppedSaid = true; // once, for the load that stepped down (not again for each seek)
        cur.qualityNote = { seq, text: "Playing a lower quality because your connection is slow" };
      }
      markQuality();
    }
    function qualityDue() {
      const q = s && s.qualityNote;
      if (!q || q.seq !== s.seq || video.paused || holding()) return;
      s.qualityNote = null;
      hold(q.text, 10000);
    }
    // A lower quality that Auto asked for and that won't start (a 422, a playlist that never came) is no reason to
    // retry it or to call the film unplayable: the film's own quality at the same spot. `stepped` stays. True when it
    // acted.
    // Day 9 review fixes (apps, docs/PLAY-NOW.md): a Lower the viewer chose too, as the web player's day-9 rule. It
    // fell through to "This file couldn't be converted" with the picture stopped and the button still "Quality
    // (Lower)". Now the menu says Auto, since that is what plays, and Auto tries the lower quality no more in this
    // viewing (`stepped`).
    function lowFailed(cur, at) {
      if (cur !== s || !cur.low) return false;
      cur.low = false;
      cur.pick = "auto";
      cur.stepped = true;
      markQuality();
      note(LOW_FAILED_WORDS);
      cur.retryNote = LOW_FAILED_WORDS;
      load(at);
      return true;
    }
    // The greedy feed's fetcher (CS.xhrFetch), measured: each media fragment's headers-to-last-byte time.
    function meterFetch(cur, seq) {
      return (url, signal) => {
        const link = cur.link, m = /\/seg(\d{5})\.m4s(?:\?|$)/.exec(url);
        const seg = m && cur.feed ? cur.feed.segments[+m[1]] : null;
        if (!seg || !link || link.seq !== seq) return CS.xhrFetch(url, signal);
        const flight = link.flight = { at: Date.now(), first: 0, loaded: 0, movedAt: Date.now(), duration: seg.duration };
        return CS.xhrFetch(url, signal, (loaded) => {
          const t = Date.now();
          if (!flight.first) flight.first = t;
          flight.loaded = loaded;
          flight.movedAt = t;
        }).then((res) => {
          if (link.flight === flight) link.flight = null;
          link.netError = false; // the NAS answered
          if (res && res.status >= 200 && res.status < 300 && res.data) {
            link.frags.push({ bytes: res.data.byteLength, wire: Date.now() - (flight.first || flight.at), duration: seg.duration });
            if (link.frags.length > 20) link.frags.shift();
          }
          return res;
        }, (ex) => {
          if (link.flight === flight) link.flight = null;
          if (!signal || !signal.aborted) link.netError = true; // no answer: a dropped link, not a slow one
          throw ex;
        });
      };
    }
    // The fragment on its way, in CS.slowLink's terms. hls.js's own loader keeps its times on performance.now().
    function flightNow(link) {
      const f = link.flight, t = Date.now();
      if (!f) return null;
      let first = f.first, loaded = f.loaded;
      if (f.frag) {
        const stats = f.frag.stats || {}, loading = stats.loading || {};
        const mark = (loading.first || 0) + ":" + (stats.loaded || 0);
        if (mark !== f.mark) { f.mark = mark; f.movedAt = t; }
        first = loading.first > 0 ? t - (subClock() - loading.first) : 0;
        loaded = stats.loaded || 0;
      }
      return { duration: f.duration, arriving: first ? t - first : 0, loaded, moving: first > 0 && t - f.movedAt < CS.ARRIVING_MS,
        asked: t - f.at, netError: link.netError };
    }
    function slowGone() {
      if (s) { s.slowShown = null; s.movingSince = 0; } // day 12: a new stall starts again from the measure
      if (!s || !s.slowSaid) return;
      if (noteEl.textContent === s.slowSaid) note(null);
      s.slowSaid = "";
    }
    // Every second. The picture is stuck when it should play (started, ready, not paused or ended) and its time
    // didn't move since the last second. The words go when it moves, pauses or ends. Stuck with half a second or more
    // held ahead is not the link (a busy TV, or the element still taking the fragment that just came): the words
    // already showing stay, as the web player's do, but nothing is counted or newly claimed. In the sandbox at
    // 350 kbit/s the element waited up to 6 s with a 2 s fragment held, and the words came and went within a stop.
    function linkWatch() {
      const t = Date.now(), prev = watchLast;
      watchLast = t;
      if (!s) return;
      if (prev && t - prev > 2500) s.watchLate = t; // STEP_BUSY_MS
      const pos = video.currentTime || 0;
      // Day 12 apps 2 (D12-16): the first frame's wait too (not started yet, asked to play). At 350 kbit/s the TV showed
      // only its spinner for 25.7 s, and the words came at the first stop after the picture.
      const still = (s.started ? s.positionReady : true) && !video.paused && !video.ended && pos === s.lastTime;
      s.lastTime = pos;
      if (still) {
        s.movingSince = 0;
        if (!s.stillSince) s.stillSince = prev || t;
        if (heldAhead() < 0.5) slowSay(t - s.stillSince);
        return;
      }
      s.stillSince = 0;
      if (video.paused || video.ended) { s.lowSince = 0; return slowGone(); } // the viewer's pause, or the end: nothing to wait for
      const low = runningLow();
      if (low) { s.lowSince = s.lowSince || prev || t; if (t - s.lowSince >= 3000) sayLow(low); return; }
      s.lowSince = 0;
      if (!s.slowSaid) return;
      s.movingSince = s.movingSince || t;
      if (t - s.movingSince >= 5000) slowGone(); // clearly playing again
    }
    // Owner 12-25: say it before the picture stops too. Playing on a link measured slower than the film with under
    // 10 s ahead on this TV (the feed's, else what the element holds), and under 20 s while the line shows, so it
    // doesn't come and go around one number: the slow link's measure (CS.slowNeed), else null.
    function runningLow() {
      if (!s.started || !s.positionReady || s.info.downloading || s.encoderEnd || !s.link) return null;
      const ahead = s.feed ? (s.feed.complete ? Infinity : s.feed.aheadOf(now())) : heldAhead();
      if (ahead >= (s.slowSaid ? 20 : 10)) return null;
      return slowNeedNow();
    }
    function sayLow(slow) {
      if (!noteEl.classList.contains("hidden") && noteEl.textContent && noteEl.textContent !== s.slowSaid) return; // another note has the place
      s.slowShown = CS.slowSpeeds(s.slowShown, slow);
      s.slowSaid = SLOW_WORDS + s.slowShown.text + ". " + PAUSE_HINT;
      note(s.slowSaid);
    }
    // Day 12 apps 2 (D12-16): "needs" is the film's own average for a film the NAS copies (CS.slowNeed).
    function slowNeedNow() {
      const copy = (s.info.mode === "remux" || s.info.mode === "direct") && !s.low;
      return CS.slowNeed(CS.slowLink(s.link.frags, flightNow(s.link)), copy ? CS.filmRate(s.media.size, s.info.duration) : 0);
    }
    function slowSay(stuck) {
      if (s.info.downloading || s.encoderEnd || !s.link) return slowGone();
      // Owner 12-25: 3 s of real trouble first (SLOW_SAY_MS, was 1.5 s), and a short stop or a measure that wobbles
      // leaves the line as it is: it goes once the picture clearly plays again (linkWatch).
      if (stuck < 3000) return;
      if (!noteEl.classList.contains("hidden") && noteEl.textContent && noteEl.textContent !== s.slowSaid) return; // another note has the place
      const slow = slowNeedNow();
      if (!slow) return;
      if (!s.started) { // the first frame's wait: the words only (a step down waits for a picture, as before)
        s.slowShown = CS.slowSpeeds(s.slowShown, slow);
        s.slowSaid = SLOW_WORDS + s.slowShown.text + ". Starting as soon as enough has loaded…";
        return note(s.slowSaid);
      }
      const t = Date.now();
      s.slowTicks = s.slowTicks.filter((x) => t - x < 60000).concat([t]); // STEP_WINDOW_MS
      // Day 13 (the web player's U12-2, CS.lowHelps): on a link under about half of what the lower quality carries,
      // that quality would stop as often. No step down; once it would have come, the words say why.
      const due = stepDownDue(t);
      if (due && CS.lowHelps(slow)) return stepDown();
      // Day 12 (the web player's U11-7): steady figures, which change only when the measure moves more than 15 %.
      s.slowShown = CS.slowSpeeds(s.slowShown, slow);
      const speeds = s.slowShown.text;
      s.slowSaid = SLOW_WORDS + speeds + ". Waiting for more… " + (due ? CS.LOW_NO_HELP_WORDS + " " : "") + PAUSE_HINT;
      note(s.slowSaid);
    }
    function stepDownDue(t) {
      return s.pick === "auto" && !s.low && !s.stepped && !lowRefusedNow() && qualityCan() && t - s.watchLate >= 60000 // day 12: never for a Lower the NAS can't give
        && s.slowTicks.length * 1000 >= 15000; // STEP_WINDOW_MS, STEP_SLOW_MS
    }
    function stepDown() {
      s.stepped = true;
      s.low = true;
      s.steppedSaid = false;
      s.slowTicks = [];
      slowGone();
      markQuality();
      note(STEPPING_WORDS);
      s.retryNote = STEPPING_WORDS; // a ready start the TV won't play by itself drops it (the play button shows)
      load(now());
    }

    // ----- playing
    function onPlaying() {
      if (inactive()) return;
      s.exits = 0;
      hide(spinner);
      // Played on from a paused start, once at its start (day 12: 'playing' alone isn't there yet: `reached`).
      if (s.spotDue != null && reached(s.spotDue)) { s.spotDue = null; s.positionReady = true; }
      // Every note ends when the picture plays, except the `replaced` one, which keeps its 12 s through a short stall
      // (sandbox run: a stall 6 s in cleared it).
      // Owner 12-25: the slow line once the film has started stays until it clearly plays (linkWatch), no flicker.
      if (!holding() && !(s.started && s.slowSaid && noteEl.textContent === s.slowSaid)) { slowGone(); note(null); }
      if (s.replaced) { // "Started here. Playback on your other screen (…) was stopped…"
        const text = s.replaced;
        s.replaced = null;
        hold(text, 12000);
      }
      qualityDue(); // day 9: "Playing a lower quality…", or why the NAS couldn't
      ratingDue();
      if (!s.started) {
        s.started = true;
        clearInterval(s.askTimer); // #227: the start's ask watch ends with the first picture (no 1 s timer stays behind)
        const ms = Date.now() - s.pressedAt;
        const metrics = { pressToPicture: ms, engine: s.engine, greedy: !!s.feed, media: s.media.id, at: Date.now() };
        window.__csTv = Object.assign(window.__csTv || {}, { last: metrics, feed: s.feed });
        lsSet("lastStart", JSON.stringify(metrics));
        api("/api/media/" + s.media.id + "/diagnostic", { method: "POST", json: {
          event: "start", mode: s.info.mode || "", native: !s.hls, engine: s.hls ? "mse" : s.plane ? "plane" : "native", greedy: !!s.feed,
          cached_fragments: s.feed ? s.feed.stored : null, position: now(),
          agent: ("Clearstream TV " + VERSION + " (" + platform + ") " + navigator.userAgent).slice(0, 160),
        } }).catch(() => {});
        armOsd();
        trickplayDue(); // day 40
      }
      soundDue();
      audioDue();
    }
    // Day 36 (docs/PARENTAL.md "The lock on switching people"): the film's rating, top left for 4 s at the first picture of a viewing and
    // again when it plays on after a pause of more than 30 minutes. Not focusable, nothing waits on it, nothing for an
    // unrated film. Called as the picture plays and when /display answers (which can be after the first picture).
    function ratingDue() {
      if (video.paused) return;
      const long = !!s.pausedAt && Date.now() - s.pausedAt > 30 * 60000;
      s.pausedAt = 0;
      if (!s.rated || (s.ratingShown && !long)) return;
      s.ratingShown = true;
      fill(ratingEl, h("b", "cert", s.rated.c), s.rated.w.length ? span("words", s.rated.w.join(" · ")) : null);
      ratingEl.setAttribute("aria-label", ratedLabel(s.rated));
      ratingEl.className = "rating-card";
      clearTimeout(ratingTimer);
      ratingTimer = setTimeout(() => {
        ratingEl.className = "rating-card out";
        ratingTimer = setTimeout(() => { ratingEl.className = "rating-card hidden"; }, 600);
      }, 4000);
    }
    // A note that keeps its time through a short stall (`s.held`); when it ends, a sound note may follow.
    function holding() { return !!(s && s.held && Date.now() < s.held.until && noteEl.textContent === s.held.text); }
    function hold(text, ms) {
      const cur = s;
      cur.held = { text, until: Date.now() + ms };
      note(text);
      setTimeout(() => {
        if (noteEl.textContent === text) note(null);
        if (cur === s) { qualityDue(); soundDue(); audioDue(); }
      }, ms);
    }
    // Day 6: the server's conversion couldn't read this copy's sound and plays its next soundtrack or a silent one
    // (CS.soundNote: the /hls answer, the playlist's X-Clearstream-Audio, or /stats for native VOD). Said once a
    // viewing for each, for 10 s of the picture playing, after a held note (another screen stopped) has had its time.
    function soundDue() {
      if (!s || !s.sound || s.soundNoted === s.sound || !s.started || video.paused || holding()) return;
      const text = CS.soundNote(s.sound);
      if (!text) return;
      s.soundNoted = s.sound;
      hold(text, 10000);
    }
    // Day 9 follow-up (U9-4): "This episode has no Spanish soundtrack, so it plays in English.", once, for 10 s of the
    // picture playing, after a held note has had its time.
    function audioDue() {
      if (!s || !s.audioNote || !s.started || video.paused || holding()) return;
      const text = s.audioNote;
      s.audioNote = "";
      hold(text, 10000);
    }
    function onTime() {
      if (s.spotDue != null && reached(s.spotDue)) { s.spotDue = null; s.positionReady = true; }
      if (CS.playingNow(video)) hide(spinner); // the picture moves: a "waiting" with no "playing" is over (the slow line: linkWatch)
      const t = now();
      if (s.feed) s.feed.position(t);
      if (s.positionReady && !video.paused && video.currentTime > 0) s.seenAt = t; // day 47: a re-attach reads 0:00
      if (s.positionReady && !s.placeHold && !video.seeking && video.currentTime > 0) s.placeAt = t; // #204: the place
      // Played on well past where its encoder stopped (day 6): a later stop is a new spot.
      if (s.encoderStop && s.positionReady && !video.paused && t > s.encoderStop.at + ENCODER_AGAIN) s.encoderStop = null;
      renderBar();
      introAsk(s);
      paintSkip(t);
      sampleSubs();
      if (!replaying()) save(false); // day 11: back at this load's 0:00 after its end is no place to resume
      const d = total();
      // Day 19 (clearstream-nas/docs/PLAY-NOW.md "Day 19: apps", item 3): where the closing credits start, asked
      // near the end (the web's ask; the server samples the file's end once and keeps it), so Up next and the end's
      // save (writeCheckpoint) come at the credits when the server knows them (CS.upNextDue), else as before.
      // Owner P0 (clearstream-nas/docs/TV-CREDITS.md): a start or `guess` is final; anything else is asked again.
      // 12-23: the first ask comes at any point (a jump into the last 20 s too: the card needs the credits found).
      if ((s.next || s.gap) && d > 0 && d - t < CS.CREDITS_ASK_LEFT && (d - t > 20 || s.creditsWait === undefined) && !(Date.now() < s.creditsWait)) {
        const cur = s;
        cur.creditsWait = Infinity;
        api("/api/media/" + cur.media.id + "/credits").then((r) => {
          cur.creditsAt = r.start;
          // Day 51 (owner P0): `start` only when nothing follows the credits; `credits` still marks it watched.
          cur.creditsMark = typeof r.credits === "number" ? r.credits : r.start;
          // #103: the verdict is in (a start, or `guess` for none found) and no scene follows the credits: the last
          // UP_NEXT_TAIL seconds say what comes next (upnextDue).
          cur.creditsTail = (typeof r.start === "number" || "guess" in r) && !(typeof r.credits === "number" && r.start == null);
          if (s === cur) upnextDue(now(), total());
          if (r.start == null && !("guess" in r)) throw 0;
        }).catch(() => { cur.creditsWait = Date.now() + 6e4; });
      }
      // Day 41: the missing episode may be on its way by now (binge-ahead fetches it while this one plays): asked once more.
      if (s.gap && !s.nextAgain && d > 0 && d - t < CS.CREDITS_ASK_LEFT && Date.now() - s.nextAskedAt > 30000) { s.nextAgain = true; askNext(s); }
      // 12-23 (the web's rule, clearstream-nas/docs/EPISODES.md): over credits found, never earlier over the story;
      // #103: without them only the last UP_NEXT_TAIL seconds, its fill by the video's time, and the real end moves on (onEnded).
      upnextDue(t, d);
      if (s.upnextTail && !upnext.classList.contains("hidden")) paintTail(t, d);
      if (s.limit && t > s.limit - 2) {
        pauseOwn();
        s.walled = true;
        note(dlWords(s.limit));
        dlAsk(s); // day 40: ask now, the file may have finished since the last refresh
      }
    }
    // #103 (no Up next card on a show without credits marks; clearstream-nas/docs/EPISODES.md "#103: the last 10 s"):
    // with no credits found nothing said what came next and the end moved on unannounced. The card now shows for the
    // last UP_NEXT_TAIL seconds only (any sooner would cover the story), with Keep watching; its fill follows the video, and
    // only the real end (onEnded, tailDue) moves on, so a pause or a stall cuts nothing. Never over a scene after the
    // credits (day 51) or before the server's verdict.
    const UP_NEXT_TAIL = 10;
    function upnextDue(t, d) {
      if (!(s.next || s.gap) || s.upnextShown || s.upnextDismissed || video.paused) return;
      if (CS.creditsUsable(d, s.creditsAt)) { if (CS.upNextDue(t, d, s.creditsAt)) showUpnext(); }
      else if (s.creditsTail && d > 120 && d - t <= UP_NEXT_TAIL && t < d) showUpnext(false, true);
    }
    function paintTail(t, d) {
      const fillEl = upnext.querySelector(".fill");
      if (fillEl) fillEl.style.width = (canAdvance() ? Math.min(100, Math.max(0, 100 * (t - (d - UP_NEXT_TAIL)) / UP_NEXT_TAIL)) : 0) + "%";
    }
    // #846 round 2 (clearstream-nas/docs/EPISODES.md "12-23: no card over the story"): with no credits found an
    // episode moves on at its real end only, and encoderDue leaves the last max(10 s, 2%) to the video's "ended". An
    // encoder session with no ENDLIST, or a duration a few seconds past the stream, sends no "ended": the TV sat on the
    // last frame with the spinner (the old countdown moved on around d-15). Now a picture stalled in that tail, still
    // not moving TAIL_WAIT later at the same spot (no pause, seek, error or download on its way, nothing held ahead),
    // is the end. A rebuffer that recovers plays on; the late "ended" after it is not a second end (s.tailEnded).
    // Round 3: 2.5 s only in the last 10 s (a duration past the stream); earlier in the tail (up to a minute of a long
    // episode) a 3 s rebuffer at an encoder's live edge is no end, so the picture must stay still TAIL_LONG.
    const TAIL_WAIT = 2500, TAIL_LONG = 15000;
    function tailDue() {
      const cur = s;
      if (!cur || !(cur.next || cur.gap)) return;
      const seq = cur.seq, at = now(), end = total();
      const armed = cur.tailArmed;
      if (armed && armed.seq === seq && Math.abs(at - armed.at) < 0.5) return; // a repeat "waiting": keep the first clock
      clearTimeout(cur.tailTimer);
      cur.tailArmed = null;
      const stalled = () => s === cur && cur.seq === seq && cur.started && end > 0 && at >= end - Math.max(10, end * 0.02) &&
        cur.finished !== seq && cur.tailEnded !== seq && !cur.info.downloading && !cur.viewerPaused && !cur.walled &&
        !video.paused && !video.seeking && !video.ended && !video.error && !CS.playingNow(video) && heldAhead() < 0.5;
      if (!stalled()) return;
      cur.tailArmed = { seq, at };
      cur.tailTimer = setTimeout(() => {
        cur.tailArmed = null;
        if (!stalled() || Math.abs(now() - at) >= 0.5) return;
        cur.tailEnded = seq;
        hide(spinner);
        onEnded();
      }, end - at <= 10 ? TAIL_WAIT : TAIL_LONG);
    }
    function onEnded() {
      drawSubs();
      const d = total();
      if (d && now() >= d - Math.max(10, d * 0.02)) s.finished = s.seq; // a real end of this load: Play is Replay
      save(true);
      if (!s.upnextDismissed && canAdvance()) advance(); // day 41: the real next one, never a later one
      else if (s.next || (s.gap && s.finished === s.seq)) { endCard(); if (s.gap) askNext(s); } // day 12; day 41: the choice stays
      else closeAtEnd();
    }
    // Day 12 (docs/PLAY-NOW.md "Day 12: apps"; the web player's end card, docs/IOS-PLAYBACK.md "Day 11 follow-up"
    // item 3). The TV stays at the end only for an episode whose Up next was dismissed to watch the credits. There it
    // sat at its last frame with a Play button, and nothing said that it had ended. Now, at a real end of this load
    // (`s.finished`, not a stream that stopped short), a card in the middle says so and offers Watch again (the play
    // button's own press: Replay from the film's 0:00, day 11), the next episode, and Close; the play button says
    // "Watch again" too (paintPlay). A play, a seek or a new load takes the card away.
    function endCard() {
      if (!s || s.finished !== s.seq) return;
      const again = f(div("btn", icon("refresh"), span(null, "Watch again")), () => { endGone(); watchAgain(); });
      const shut = f(div("btn", span(null, "Close")), () => P.close());
      const go = nextCard(endEl, s.episode ? "End of this episode" : "End of this film", again, shut);
      hideUpnext();
      paintPlay();
      focus(go || again);
    }
    // Day 13 (docs/PLAY-NOW.md "Day 13: apps" item 1): Watch again runs the Replay path itself. As the play button's
    // press it relied on the element's "play" event to reach replayDue; an engine that leaves `paused` false at its end
    // fires none on play(), so on an event session it replayed from this load's own 0:00 (the resume point), not the
    // film's. On an event load it is now load(0) at once; on a whole-film timeline the element's own replay, marked as
    // the viewer's 0:00 (U12-1's guard). A "play" that does come later finds `s.finished` spent and does nothing.
    function watchAgain() {
      if (!s) return;
      s.ask = false;
      s.viewerPaused = false;
      if (replaying() && s.offset > 0) { replayDue(); flash("play"); return; }
      s.finished = null;
      s.seeked = true;
      playIt();
    }
    function endGone(closing) {
      if (endEl.classList.contains("hidden")) return;
      const had = endEl.contains(nav.current);
      hide(endEl);
      clear(endEl);
      if (had && s && !closing) focus(playBtn);
    }
    // Day 11 (U11-6; docs/PLAY-NOW.md "Day 11: TV page"): at the real end of a film (or a last episode) the focus goes
    // to the title just watched. Closing went back to where it was started: from Continue watching that was Home, whose
    // card for the film was gone (finished), so the focus fell on the first "New in your library" card. When the page
    // under the player isn't this title's own, its title page takes the player's place, with Play (from 0:00, the
    // day-10/11 Replay rule: a finished point is no place to resume) focused, as Roku's finished() does. Back from
    // there is Home, on the film's card (home render). An end before the credits (a stream that stopped) goes back.
    function closeAtEnd() {
      const real = s.finished === s.seq, group = s.group;
      const under = stack[stack.length - 2];
      const ownPage = under && under.name === "title" && under.params.entry && sameItem(under.params.entry.lib, group);
      if (!real || !group || !group.files.length || ownPage || currentScreen() !== screens.player) { P.close(); return; }
      teardown(true);
      P.active = false;
      show("title", { entry: entryFromLib(group) }, { replace: true });
    }
    function seekTo(t) {
      if (inactive()) return;
      s.placeHold = null; // #204: the viewer's own move ends a held place (Start over included)
      const d = total();
      t = Math.max(0, Math.min(d ? d - 1 : t, t));
      if (s.limit) t = Math.min(t, Math.max(0, s.limit - 10));
      s.ask = s.upnextShown = false;
      hideUpnext();
      if (s.offset === 0 && (s.hls || video.src)) {
        // Day 12: the viewer moved, so this is where the film is, start reached or not, 0:00 included (writeCheckpoint).
        s.seeked = true;
        if (s.spotDue != null) { s.spotDue = null; s.positionReady = true; }
        video.currentTime = t; // full-film timeline: hls.js asks the feed (instant when stored)
        if (s.feed) s.feed.position(t);
        save(true);
      } else load(t);
      peek();
      renderBar();
    }

    // ----- menus (audio, subtitles)
    function menuOpen() { return !menuEl.classList.contains("hidden"); }
    function openMenu(kind, refreshed) {
      fill(menuEl, h("h3", null, kind));
      let current;
      function option(label, on, run, off) {
        const row = f(div({ class: off ? "menu-item off" : "menu-item", "aria-disabled": off ? "true" : null },
          span("tick", on ? "✓" : ""), label), () => { if (!off) { present(); closeMenu(); run(); } });
        if (on) current = row;
        add(menuEl, row);
        return row;
      }
      if (kind === "Audio") {
        if (!s.audioKnown) option("Looking for audio tracks…", false, () => {}, true);
        s.info.audio.forEach((a, i) => option(CS.audioLabel(a, i), i === s.audio, () => switchAudio(i)));
      } else if (kind === "Quality") {
        const why = lowRefusedNow();
        option("Auto", s.pick === "auto", () => pickQuality("auto"));
        option("Lower", s.pick === "low", () => pickQuality("low"), why);
        if (why) add(menuEl, div("menu-note", why));
      } else {
        [null].concat(s.subtitles || []).forEach(t => { option(t ? t.label + (t.forced ? " (forced)" : "") : "Off",
          t === s.sub, () => selectSub(t))._sub = t ? t.id : "off"; });
        // Subtitles first: pressed before the list came, the sheet says what it waits for and fills in (reopenMenu);
        // a film with none says so plainly.
        if (!s.subtitles) add(menuEl, div("menu-note", s.subsNone || "Looking for subtitles…"));
        if (!refreshed) refreshSubs();
        if (s.sub && !subFind(s.sub)) {
          // One remote row. Left and right change timing, OK resets it.
          const step = f(div("menu-item"), () => adjust(0));
          const paint = () => { step.textContent = "‹ Earlier   " + -s.subShift + " s   Later ›"; };
          function adjust(by) {
            if (!s.sub || subFind(s.sub)) return;
            s.subShift = by && Math.max(-30, Math.min(30, s.subShift - by / 2));
            paint();
            drawSubs();
            saveSubtitle();
          }
          step._move = horizontal(adjust);
          paint();
          add(menuEl, step);
        }
      }
      showMenu(current);
    }
    function menuKind() { return menuEl.firstChild && menuEl.firstChild.tagName === "H3" ? menuEl.firstChild.textContent : ""; }
    // The open sheet drawn again with new rows; the cursor stays on its row (by track, else by place), not on the ticked one.
    function reopenMenu(kind) {
      const back = P.menuReturn, rows = () => Array.from(menuEl.querySelectorAll(".menu-item"));
      const at = nav.current, was = at && at._sub, place = rows().indexOf(at);
      openMenu(kind, true);
      P.menuReturn = back;
      const fresh = rows().filter((r) => !r.classList.contains("off"));
      const same = was && fresh.find(r => r._sub === was) || place >= 0 && fresh[Math.min(place, fresh.length - 1)];
      if (same) focus(same);
    }
    function showMenu(current) {
      P.menuReturn = nav.current;
      hide(menuEl, false);
      nav.layer = menuEl;
      focus(current || menuEl.querySelector(".f"));
      clearTimeout(osdTimer);
    }
    function openEpisodes() {
      const loading = f(div("menu-item", "Loading episodes…"));
      fill(menuEl, loading);
      showMenu(loading);
      const draw = () => {
        if (!menuOpen() || menuEl.firstChild !== loading) return;
        window.playerEpisodes({ api, menu: menuEl, f, focus, close: closeMenu, s, playNext, getGap, CS, noVpn: vpn.off,
          row: () => div({ class: "menu-item", css: { height: "96px", marginTop: "10px" } }),
          label: text => span({ css: { whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" } }, text) });
      };
      if (window.playerEpisodes) return draw();
      add(document.head, h("script", { src: "/static/episodes.js",
        on: { load: draw, error: () => { loading.textContent = "Episodes unavailable"; } } }));
    }
    function closeMenu() {
      if (!menuOpen()) return;
      hide(menuEl);
      clear(menuEl);
      nav.layer = el;
      focus(P.menuReturn && el.contains(P.menuReturn) ? P.menuReturn : playBtn);
      armOsd();
    }

    // ----- audio and subtitles
    function switchAudio(i) {
      if (!s || i === s.audio) return;
      s.audio = i;
      s.audioWant = CS.audioWant(s.info.audio[i]); // day 9 follow-up: Next plays the next episode in it too
      s.audioNote = "";
      if (s.audioKey) lsSet(s.audioKey, JSON.stringify(s.audioWant));
      const a = s.info.audio[i] || {}, language = a.language || "";
      lsSet("audioLang", language);
      keepTracks({ audio: { language, title: a.title || "" } });
      load(now());
    }
    // Day 28 round 2: a pick is kept by the NAS for this file, so the next screen's hand-off or resume keeps it.
    function keepTracks(json) {
      if (json.subtitle !== undefined) Object.assign(json, subOrder());
      api("/api/playback/" + s.media.id + "/tracks", { method: "PUT", json }).catch(() => {});
    }
    // HTML exposes a running media clock. The shell reports only four times a second:
    // interpolate at most one tick for captions alone, never for seeks or saves.
    let subTimer;
    const subClock = () => window.performance && performance.now ? performance.now() : Date.now();
    function sampleSubs() {
      if (!s) return;
      if (s.plane) s.sampleAt = subClock();
      if (s.sub) drawSubs();
    }
    // #189 (docs/TV-FINDING-AND-PLAYER.md "Subtitles say they are on"): a hard-of-hearing viewer picked Subtitles, the
    // menu closed, and nothing said they were on. The button is lit like Quality (Lower) while a track shows, its name
    // under the focus says "Subtitles on", and the viewer's own pick is said once in the player's note for 3 s, top left,
    // once it has really taken (the track read, a find found). Automatic picks say nothing; which track is on is unchanged.
    const SUBS_SAID_MS = 3000;
    function subsOn() { return !!(s && s.sub && !subFind(s.sub)); }
    function markSubs() {
      const on = subsOn(), cap = subsBtn.querySelector(".cap");
      if (subsBtn.classList.contains("on") === on) return;
      subsBtn.classList.toggle("on", on);
      if (cap) cap.textContent = on ? "Subtitles on" : "Subtitles";
    }
    function saySubs(cur, request) {
      if (cur !== s || request !== s.subSeq) return;
      markSubs();
      if (holding() && s.sub && s.held.text === s.sub.warning) return; // the track's own warning says more; it stays
      hold(subsOn() ? "Subtitles on" + (s.sub.label ? ": " + s.sub.label + (s.sub.forced ? " (forced)" : "") : "") : "Subtitles off", SUBS_SAID_MS);
    }
    function drawSubs() {
      clearTimeout(subTimer);
      markSubs();
      if (!s || !s.sub || !s.positionReady || video.ended || video.seeking || !s.cues.length) {
        subsEl.textContent = "";
        return;
      }
      const moving = CS.playingNow(video);
      const age = moving && s.plane && s.sampleAt != null ? Math.min(250, subClock() - s.sampleAt) : 0;
      const t = now() + s.subShift + age / 1000;
      const text = CS.cueAt(s.cues, t, s);
      if (text && s.sub.warning && !s.warnedSub) {
        s.warnedSub = true;
        hold(s.sub.warning, 4000);
      }
      if (subsEl.textContent !== text) subsEl.textContent = text;
      if (!moving) return;
      // Wake at the next start or end, including overlaps. Recheck the clock in case it stalled.
      const ms = (s.nextCue - t) * 1000 / (video.playbackRate || 1);
      if (ms <= (s.plane ? 250 - age : 1000)) subTimer = setTimeout(drawSubs, Math.max(8, Math.ceil(ms)));
    }
    // Bug #26 (README "Bug #26: Get English subtitles"): "Get English subtitles" is an action the server lists as a track
    // (id "find", `action: "find"`). Only a press runs it; it is never picked by itself and never kept as a pick. A pick
    // kept as "find" by an earlier TV app means the account's language, full track, so the next episode turns it on.
    const subFind = t => !!(t && t.action);
    function keptFind(kept) {
      let w = kept;
      try { w = JSON.parse(kept); } catch (e) { /* a server object or a plain language */ }
      return w === "find" || !!w && typeof w === "object" && (w.id === "find" || w.language === "find");
    }
    function autoSubs() {
      const key = s.audioKey && s.audioKey + ":subs";
      // Only the viewer locks the choice. A request number just orders VTT replies.
      if (key && s.showPick) lsSet(key, s.showPick);
      if (!s.tracks || s.manual || s.subsOff) return;
      const show = key && lsGet(key), kept = s.tracks.subtitle || show, list = s.subtitles && s.subtitles.filter(t => !subFind(t));
      s.subsOff = show === "off" || kept === "off";
      if (s.subsOff || !list) return;
      if (key === undefined && lsSome("audio:" + username + ":", k =>
        k.endsWith(":subs") && localStorage.getItem(k) === "off")) {
        const cur = s;
        for (let i = 1; i <= 3; i++) setTimeout(() => {
          if (cur === s && s.audioKey === undefined && !s.manual)
            i < 3 ? askNext(s) : toast("Open Subtitles to choose a track.");
        }, 2000 * i);
        return;
      }
      const tag = x => CS.audioWant({ language: x }).language, mine = tag(s.info.language);
      const match = !kept ? CS.autoSubtitle(list, (s.info.audio[s.audio] || {}).language, s.info.language)
        : keptFind(kept) ? mine && list.find(t => !t.forced && tag(t.language) === mine) || null
        : CS.rememberedSubtitle(list, kept);
      const pick = match && (list.find(t => t.id === match.prefer) || match);
      if (pick !== s.sub) selectSub(pick, false);
    }
    function loadSubtitles(cur) {
      if (cur !== s) return;
      autoSubs(); // Carry Off across Next even before the list.
      const asked = ++cur.listAsk;
      api("/api/media/" + cur.media.id + "/subtitles").then(all => {
        if (cur !== s || !newerList(asked)) return;
        const list = CS.textSubtitles(all);
        if (!list.length) return subsNone(NO_SUBS());
        subsFound(list);
        autoSubs();
      }).catch(e => {
        // Bugfinder #44 (docs/SUBTITLE-WARMUP.md): one busy answer (503, 429 or no answer) hid Subtitles for the whole
        // episode (the button shows only once a list arrives). Asked again after the Retry-After (at most 30 s), up
        // to 4 times, while this episode plays and no list has come; autoSubs keeps a track the viewer picked.
        const busy = e && (e.status === 503 || e.status === 429 || e.status === 0);
        if (cur !== s || s.subtitles) return;
        if (!busy || (cur.listTries || 0) >= 4) return subsNone(SUBS_AWAY);
        cur.listTries = (cur.listTries || 0) + 1;
        setTimeout(() => { if (cur === s && !s.subtitles) loadSubtitles(cur); }, 1000 * Math.min(30, +e.retryAfter || 2 * cur.listTries));
      });
    }
    // Bug #26: lists answer out of order (one asked as Subtitles opened can land after a press's own): only a list asked
    // after the one shown replaces it, so a late answer never brings "Get English subtitles" back over the track found.
    function newerList(asked) {
      if (asked < s.listShown) return false;
      s.listShown = asked;
      return true;
    }
    // Bug #26: the list again each time Subtitles opens, so a file found since the episode opened is offered.
    function refreshSubs() {
      const cur = s, asked = ++cur.listAsk;
      api("/api/media/" + cur.media.id + "/subtitles").then(all => {
        if (cur !== s || !newerList(asked)) return;
        const list = CS.textSubtitles(all), had = s.subtitles || [];
        if (!list.length) { if (!s.subtitles) subsNone(NO_SUBS()); return; }
        if (list.length === had.length && list.every((t, i) => t.id === had[i].id && t.label === had[i].label)) return;
        if (s.sub && !subFind(s.sub)) s.sub = list.find(t => t.id === s.sub.id) || s.sub;
        subsFound(list);
      }).catch(() => {});
    }
    // Subtitles first: the button's three states. Looking (quiet, the sheet says so), found (the list), none (quiet,
    // the sheet says so plainly). Each draws an open Subtitles sheet again in place.
    const NO_SUBS = () => "This " + (s.episode ? "episode" : "film") + " has no subtitles.";
    const SUBS_AWAY = "Subtitles aren’t available right now.";
    function subsFound(list) {
      s.subtitles = list;
      s.subsNone = "";
      subsBtn.classList.remove("quiet");
      if (menuOpen() && menuKind() === "Subtitles") reopenMenu("Subtitles");
    }
    function subsNone(words) {
      if (s.subtitles || s.subsNone === words) return;
      s.subsNone = words;
      if (menuOpen() && menuKind() === "Subtitles") reopenMenu("Subtitles");
    }
    function saveSubtitle(pick) {
      const t = s.sub;
      s.manual = true;
      if (subFind(t)) return; // bug #26: the track it finds is kept, never the press
      if (pick) {
        s.subsOff = !t;
        s.showPick = t ? JSON.stringify({ language: t.language || t.id, forced: !!t.forced }) : "off";
        autoSubs();
      }
      keepTracks({ subtitle: t ? { id: t.id, language: t.language || "", forced: !!t.forced, shift: s.subShift } : "off" });
    }
    function selectSub(t, remember = true) {
      const find = subFind(t);
      if (!s || find && !remember) return; // bug #26: only a press finds
      // Bug #26: a second press while one is finding waits for the first (its "Getting…" note stays up).
      if (find && s.finding && subFind(s.sub)) return;
      // A pick made while a press is finding takes over: its "Getting…" note goes now, not when that answer lands.
      if (s.finding && s.held === s.finding) { s.held = null; note(null); }
      s.finding = null;
      const cur = s, request = ++s.subSeq, saved = s.tracks.subtitle;
      const was = subFind(s.sub) ? [null, [], s.subShift] : [s.sub, s.cues, s.subShift];
      // The first pick may precede automatic selection.
      if (t !== s.sub) s.subShift = request === 1 && saved && t && saved.id === t.id && +saved.shift || 0;
      s.sub = t;
      s.cues = [];
      drawSubs();
      if (remember) saveSubtitle(true);
      // Off is said only when it hid a track that was showing; Off over a press still finding says nothing (bug #26).
      if (!t) { if (remember && was[0]) saySubs(cur, request); return; }
      const current = () => cur === s && request === s.subSeq;
      // Bug #26: a press asks with the playhead (the server runs a find only for one) and says it is looking.
      const looking = find && t.label.replace(/^(Get|Try|Use)\b/, w => ({ Get: "Getting", Try: "Trying", Use: "Using" })[w]) + "…";
      if (find) { hold(looking, 60000); cur.finding = cur.held; }
      // Only this press's own note: a late answer to an earlier press never hides a later one's. `done`: the press is
      // over (another may start); the found track's list may still be on its way.
      const mine = find && cur.finding;
      const unhold = (done) => {
        if (!mine || cur.finding !== mine) return;
        if (cur.held === mine) { cur.held = null; note(null); }
        if (done) cur.finding = null;
      };
      const base = "/api/media/" + cur.media.id + "/subtitles", order = find && subOrder();
      fetch(base + "/" + t.id + ".vtt" + (find ? "?at=" + Math.max(0, now() || 0).toFixed(1) + "&screen=" + order.screen + "&pick=" + order.pick : ""),
        { credentials: "same-origin" })
        .then(r => r.ok ? r.text().then(text => [text, r.headers.get("X-Subtitle-Track"), r.headers.get("X-Subtitle-Warning"),
          r.headers.get("X-Subtitle-Timing")])
          // A 4xx says why ("No English subtitles were found"): the viewer is told that, not a generic line.
          : r.json().then(j => r.status < 500 && j && j.detail, () => "").then(why => Promise.reject(why || "")))
        .then(([text, found, warning, timing]) => {
          if (!current()) return unhold(true);
          if (warning) t.warning = warning;
          s.cues = CS.parseVtt(text);
          drawSubs();
          fitWatch(current, base + "/" + (found || t.id) + ".vtt", timing);
          if (!find) { if (remember) saySubs(cur, request); return; }
          unhold(!found);
          if (!found) return;
          // The menu ticks the track it found and the pick kept is that track (id "fen", language "en"), never "find".
          const asked = ++cur.listAsk;
          const swap = (list) => {
            if (!current()) return;
            const fresh = newerList(asked);
            const real = (fresh && list || s.subtitles || []).find(x => x.id === found) || { id: found,
              language: found.slice(1), forced: false, label: t.label.replace(/^Get (.+) subtitles$/, "$1") };
            if (warning) real.warning = warning;
            if (fresh) s.subtitles = list || (s.subtitles || []).map(x => subFind(x) ? real : x);
            s.sub = real;
            unhold(true);
            saveSubtitle(true);
            drawSubs();
            saySubs(cur, request);
          };
          return api(base).then(all => swap(CS.textSubtitles(all)), () => swap(null));
        })
        .catch((why) => {
          unhold(true);
          if (!current()) return;
          // A press that found nothing puts back what was on; a track that couldn't be read is turned off.
          [s.sub, s.cues, s.subShift] = find ? was : [null, [], s.subShift];
          drawSubs();
          toast(typeof why === "string" && why ? why : "Those subtitles couldn’t be loaded.", true);
        });
    }

    // Bug #3 (docs/SUBTITLE-LIVE-FIT.md): a found track the NAS is still fitting to the soundtrack ("X-Subtitle-Timing:
    // fitting V") is asked again every 30 s for up to 45 min. A new V replaces s.cues, and a nudge made before it keeps
    // the lines where the viewer put them (CS.refitShift). Only while this pick is current(): Off, another track, Next
    // or leaving the player end it, so nothing lands in another track or episode.
    function fitWatch(current, url, timing, since = Date.now()) {
      const [state, v] = String(timing || "").split(" ");
      if (state !== "fitting" || Date.now() - since > 45 * 60000) return;
      setTimeout(function subtitlesFitted() {
        if (!current()) return;
        fetch(url, { credentials: "same-origin" })
          .then(r => r.ok ? r.text().then(text => [text, r.headers.get("X-Subtitle-Timing")]) : Promise.reject())
          .then(([text, next]) => {
            if (!current()) return;
            const fresh = String(next || "").split(" ")[1];
            if (fresh && fresh !== v) {
              const after = CS.parseVtt(text), shift = CS.refitShift(s.cues, after, now() + s.subShift, s.subShift);
              s.cues = after;
              if (shift !== s.subShift) { s.subShift = shift; saveSubtitle(); }
              drawSubs();
            }
            fitWatch(current, url, next, since);
          }, () => { if (current()) fitWatch(current, url, timing, since); });
      }, 30000);
    }

    // ----- next episode
    function nextLabel() {
      const n = s.next;
      return CS.episodeText(n.display && n.display.subtitle) || CS.episodeShort(n); // the heading's own form (day 9 follow-up; day 14: "S1 E3")
    }
    // ----- Skip Intro: asked once per load; an old server (404) or no marker means no button.
    function introAsk(cur) {
      if (cur.introAsked) return;
      cur.introAsked = true;
      api("/api/media/" + cur.media.id + "/intro").then((r) => {
        if (cur === s && r && Number.isFinite(r.start) && Number.isFinite(r.end) && r.start >= 0 && r.end - r.start >= 5) {
          cur.intro = { start: +r.start, end: +r.end };
          paintSkip(now());
        }
      }).catch(() => {});
    }
    function skipOn() { return !!skipEl && !skipEl.classList.contains("hidden"); }
    function hideSkip() {
      if (!skipEl) return;
      if (nav.current === skipEl) focus(scrub);
      hide(skipEl);
      paintArmed();
    }
    // Never over Up next, the end card, a menu or a card (an error panel: `modal`, the app's own layer).
    function paintSkip(t) {
      const iv = s && s.intro;
      const on = !!iv && t >= iv.start && t < iv.end - 1 && acc.target == null && !menuOpen() && !modal
        && upnext.classList.contains("hidden") && endEl.classList.contains("hidden");
      if (!on && skipOn() && nav.current === skipEl) focus(scrub);
      if (on && !skipOn()) { // it shows now: OK still pauses for SKIP_ARM_MS
        s.skipShownAt = Date.now();
        clearTimeout(skipArmTimer);
        skipArmTimer = setTimeout(paintArmed, SKIP_ARM_MS);
      }
      hide(skipEl, !on);
      paintArmed();
    }
    // One OK skips (12-24: as other TV apps do): the pill shows, the controls are hidden, no card is up, and it has
    // shown for SKIP_ARM_MS. Play/Pause, the arrows and Back keep their meaning.
    const SKIP_ARM_MS = 1000;
    function skipArmed() {
      return !!s && skipOn() && !osdOn() && !modal && Date.now() - s.skipShownAt >= SKIP_ARM_MS;
    }
    function paintArmed() { if (skipEl) skipEl.classList.toggle("armed", skipArmed()); }
    P.covered = () => { if (s) paintSkip(now()); }; // a card opened or closed over the player (openModal)
    function skipIntro() {
      if (!s || !s.intro) return;
      const end = s.intro.end;
      focus(scrub);
      hide(skipEl);
      paintArmed();
      seekTo(end);
    }
    function hideUpnext() {
      hide(upnext);
      el.classList.remove("upnext-on");
    }
    // `auto`: played on with no key pressed (the countdown, the end), counted for the Get & play cap (day 41).
    function playNext(auto, picked) {
      // A manual Episodes selection resumes like a title-page open. Next still starts at zero.
      const next = picked || (s && s.next);
      if (!s || !next) return;
      const group = next.display ? next.group : s.group; // the server's (day 8): its own show's
      save(true);
      P.open({ media: next.file.media, group, display: next.display, startAt: picked ? null : 0, audio: s.audioWant, episode: true, subsOff: s.subsOff,
        unattended: auto ? s.unattended : 0, chain: auto ? chain + 1 : 0 });
    }

    // ----- day 41: the real next episode isn't here (apps/tv-web/README.md "Day 41: a missing next episode")
    // /display's `next` is the next file on the NAS, which skips missing episodes: S2 E3 played on into S2 E7 with no
    // word. CS.nextOrGap keeps `next` for the real next episode only; else `gap` names it, and the card offers its
    // Get & play and, as a button only, the later episode on the NAS. A Get & play with no key pressed counts as one
    // more episode played on: after two full episodes without input the TV asks (nobody may be watching; each one downloads).
    function readNext(cur, d) {
      const ng = CS.nextOrGap(d, cur.media.id, lib.byMedia);
      if (!ng.next && !ng.gap && !CS.nextSaid(d)) return; // an older server's silence: the library's guess stays
      // Bugfinder #153 (apps/tv-web/README.md "December 25: a next episode that plays while it downloads"): one still
      // downloading that this account may play now (the series page's own answer, CS.waitingTarget's `file`: its Play
      // opens it, D15-7) is offered as Play, with that page's words; the card said it plays once it has finished.
      if (ng.gap && ng.gap.state === "downloading") {
        const g = ng.gap, w = CS.waitingTarget({ season: g.season, episode: g.episode }, null, (cur.group && cur.group.files) || [], d, null);
        if (w && w.file) {
          g.play = CS.nextFromDisplay({ media_id: w.file.media.id, season: g.season, episode: g.episode, title: d.title || "",
            subtitle: "S" + g.season + " · E" + g.episode + (g.title ? " · " + g.title : "") }, cur.media.id, lib.byMedia);
          g.words = CS.waitingWords(w);
        }
      }
      // Review: the skip's own episode is in the key (a refresh that moved it from E5 to E7 redraws the card), and an
      // unchanged gap keeps its object, so a running Get & play countdown (showGap's `s.gap !== g`) isn't stopped.
      const key = (x) => (x.next ? "n" + x.next.file.media.id : x.gap ? "g" + x.gap.state + x.gap.season + "." + x.gap.episode
        + (x.gap.skip ? "s" + x.gap.skip.file.media.id : "") + (x.gap.play ? "p" + x.gap.play.file.media.id : "") : "");
      const changed = key(cur) !== key(ng);
      if (!changed && cur.gap && ng.gap) ng.gap = Object.assign(cur.gap, ng.gap);
      cur.next = ng.next;
      cur.gap = ng.gap;
      hide(nextBtn, !ng.next && !ng.gap);
      if (!changed) return;
      if (!upnext.classList.contains("hidden")) {
        const had = upnext.contains(nav.current);
        hideUpnext();
        cur.upnextShown = false; // shown again, with the news, when due (onTime)
        if (had) focus(playBtn);
      }
      if (!endEl.classList.contains("hidden")) endCard();
    }
    function askNext(cur) {
      cur.nextAskedAt = Date.now();
      api("/api/media/" + cur.media.id + "/display").then(d => {
        if (cur !== s || !d) return;
        s.shown = d;
        if (d.kind === "series") {
          s.episode = true;
          if (d.episode != null && d.title_id) hide(episodesBtn, false);
          if (!s.openDisplay.subtitle && d.subtitle) subEl.textContent = CS.episodeText(d.subtitle);
        }
        if (d.title_id && s.audioKey === undefined) { s.audioKey = audioShowKey(d); autoSubs(); }
        if (ratedOf(d)) { s.rated = ratedOf(d); if (s.started) ratingDue(); }
        readNext(cur, d);
      }).catch(() => {});
    }
    function gapHead(g) { return CS.episodeShort(g) + (g.title ? " · " + g.title : ""); }
    function canAdvance() {
      return (s.next || (s.gap && s.gap.fetch && lsGet("rights:" + username))) && !asking();
    }
    function advance() { if (s.next) playNext(true); else getGap(true); }
    function nextPressed() {
      if (!s) return;
      if (s.next) playNext();
      else if (s.gap && upnext.classList.contains("hidden")) showUpnext(true);
    }
    // Use the same choices at the credits and at the actual end.
    function nextCard(box, label, ...actions) {
      const g = s.next ? null : s.gap, end = box === endEl;
      // #153: a downloading one that plays now: Play, focused (endCard, showUpnext); never counted down to (canAdvance).
      const go = g && g.play ? f(div("btn primary", end ? icon("play") : div("fill"), span(null, "Play " + CS.episodeShort(g))), playGap)
        : s.next || (g && g.fetch) ? f(div("btn primary", end ? !g && icon("skip-next") : div("fill"),
        span(null, g ? "Get & play " + CS.episodeShort(g) : "Next episode")), () => g ? getGap(false) : playNext()) : null;
      const skip = g && g.skip ? f(div("btn", span(null, "Skip to " + CS.episodeShort(g.skip))), skipGap) : null;
      const name = g ? gapHead(g) : s.next ? nextLabel() : "";
      if (s.ask) s.asked = true; // #110: the question is on screen; a key (present()) answers it
      fill(box, div("label", s.ask ? "Still watching?" : label), h("h3", null, name ? (end ? "Next: " : "") + name : titleEl.textContent),
        g && h("p", "words", g.words || CS.gapWords(g)), div({ class: "t-actions", "data-group": "" }, go, skip, ...actions));
      hide(box, false);
      hideSkip(); // Up next and the end card win at once, not on the next time event (paintSkip ran first this tick)
      return go;
    }
    // `early`: the viewer's Next before the end; its dismissal leaves the end's own card due.
    // `tail` (#103): the last UP_NEXT_TAIL seconds of an episode without credits found: still the story, so Keep
    // watching, and no clock of its own (paintTail fills it, the real end moves on).
    function showUpnext(early, tail) {
      const cur = s, g = s.next ? null : s.gap;
      if (!early) s.upnextShown = true;
      s.upnextEarly = !!early;
      s.upnextTail = !!tail;
      const stay = f(div("btn", span(null, early || tail ? "Keep watching" : "Watch credits")), () => {
        if (!early) s.upnextDismissed = true;
        hideUpnext();
        focus(playBtn);
      });
      const auto = !early && !tail && canAdvance();
      const get = nextCard(upnext, "Up next", stay);
      if (tail) paintTail(now(), total());
      el.classList.add("upnext-on");
      // The tail is still the story (the desk's #103 review): it never takes the focus, so OK keeps its meaning (pause,
      // the controls) and never starts the next episode by surprise; the end moves on, Next on the remote goes now.
      if (!menuOpen() && !tail) focus(get || stay);
      if (!get || !auto) return; // the countdown only for a Get & play this account has said yes to
      const fillEl = get.querySelector(".fill"), started = Date.now();
      const tickUp = () => {
        if (cur !== s || upnext.classList.contains("hidden") || (g && s.gap !== g)) return;
        const p = Math.min(1, (Date.now() - started) / 10000);
        fillEl.style.width = (100 * p) + "%";
        if (p >= 1) advance();
        else setTimeout(tickUp, 100);
      };
      tickUp();
    }
    function playGap() {
      if (!s || !s.gap || !s.gap.play) return;
      s.next = s.gap.play;
      playNext();
    }
    function skipGap() {
      if (!s || !s.gap || !s.gap.skip) return;
      s.next = s.gap.skip;
      playNext();
    }
    // Get & play of the missing episode on the show's own page (its wait, words and Cancel; day 27), as its episode
    // row's Get & play does: the page under the player when it is the show's, else in the player's place.
    function getGap(auto, g = s && s.gap) {
      if (!s || !g || !g.fetch) return;
      const group = lib.byTitle[g.titleId] || s.group, subsOff = s.subsOff;
      const unattended = auto ? s.unattended : 0, next = auto ? chain + 1 : 0; // #110: the chain, before the player closes
      save(true);
      const under = stack[stack.length - 2];
      const e = under && under.name === "title" && under.params.entry;
      if (e && ((e.title && e.title.id === g.titleId) || sameItem(e.lib, group)) && currentScreen() === screens.player) P.close();
      else {
        teardown(true);
        P.active = false;
        const entry = group ? entryFromLib(group) : { title: null, lib: null, name: g.show };
        show("title", { entry }, { replace: true });
      }
      const page = screens.title, t = page.entry && page.entry.title;
      // A library title may not say its kind; Get & play asks /releases/series/<id> (CS.getPlayRun).
      page.entry.title = Object.assign({}, t || {}, { id: g.titleId, kind: "series", title: (t && t.title) || g.show });
      getPlay(page, { season: g.season, episode: g.episode }, { unattended, subsOff, chain: next });
    }

    // ----- progress (server first, local checkpoint while a write is pending)
    function writeCheckpoint(force, exiting) {
      const end = total();
      if (!s || s.keepSaved || s.generation !== sessionGeneration || !s.positionReady || !end || (!force && Date.now() - s.checkpointAt < 1000)) return;
      // Day 12 (U12-1): never 0:00 over the point this load started from unless the viewer went there (seekTo). A
      // ready position at the element's 0:00 is one it hasn't reached yet (a recovery, a detach), not the viewer's.
      // Day 18 (item 3): once the Up next card is due, the episode's end (CS.watchPoint), as the web player's at the credits.
      const at = CS.watchPoint(now(), end, !!(s.next || s.gap), s.creditsMark); // day 19: at the server's credits when it has them
      if (at < 1 && s.loadStart >= 1 && !s.seeked) return;
      // #204: an emptied element (readyState 0) before its "emptied" event reads 0:00, below the place it had reached.
      if (video.readyState === 0 && !s.seeked && typeof s.placeAt === "number" && s.placeAt > now() + PLACE_SLACK) return;
      s.checkpointAt = Date.now();
      // Keep the original stamp when joining an uninterrupted pause. A return
      // to that position after a different PUT is a new observation.
      // Solid case 2 (12-28): one whose save failed and waits to go again (pending) too; Back stamped it anew.
      const previous = s.inFlight || s.pending || s.sent;
      if (previous && previous.position === at && previous.duration === end && !!(previous.awake && previous.awake.asked) === !!(s.asked && chain)
          && (previous.keyAt === keyAt || (!chain && previous.awake && !previous.awake.chain))) s.pending = previous; // #110: a press after autoplay is news
      else {
        s.lastStamp = Math.max((s.lastStamp || 0) + 0.001, (s.checkpointAt + s.clockOffset) / 1000);
        s.pending = { position: at, duration: end, updated_at: s.lastStamp };
        s.pending.awake = { ago: Math.max(0, Math.round((s.checkpointAt - keyAt) / 1000)), chain }; s.pending.keyAt = keyAt;
        if (s.asked && chain) s.pending.awake.asked = true; // #110: an unanswered "Still watching?" (app/asleep.py)
        if (s.deviceTime) s.pending.deviceTime = true;
      }
      s.last = s.pending; // day 41: P.left's point
      const key = s.key, raw = JSON.stringify(s.pending);
      s.stored = lsSet(key, raw);
      if (!s.stored || !exiting) return;
      clearExitSave();
      // Keep only the data needed for a reconnect, not the closed player's tracks or HLS.
      // A held pause and a reconnect must drain one exit point. The closed player never owns a
      // second copy to replay after the exit was already accepted, replaced or retired.
      s.exit = exitSave = { key, raw, generation: s.generation, media: s.media,
        pending: s.pending, sent: s.sent, waiting: s.inFlight === s.pending, owed: true };
      s.pending = null;
      exitSave.timer = setTimeout(() => {
        if (!exitPending() || s || (toastEl && toastEl.classList.contains("show"))) return;
        toast("Saved on this device");
        exitSave.toast = toastTimer;
      }, 800);
    }
    window.addEventListener("online", () => {
      if (!exitPending() || exitSave.waiting) return;
      if (exitSave.inFlight) exitSave.flushAfter = true;
      else flush(exitSave, true);
    });
    function confirmed(key, snap) {
      const raw = JSON.stringify(snap);
      if (exitSave && key === exitSave.key && raw === exitSave.raw) clearExitSave();
      if (lsGet(key, "") === raw) lsSet(key, null);
    }
    function flush(cur, deferred) {
      // The player owes one forced send even if a new title dismissed its notice.
      // A reconnect may already have taken that send while an older pause was pending.
      if (cur.exit) {
        if (!cur.exit.owed) return;
        cur.exit.waiting = false;
        cur.exit.sent = cur.sent;
        cur = cur.exit;
      }
      const snap = cur.pending, key = cur.key;
      // Every account change advances the generation, even a return to the same viewer.
      const owns = () => cur.generation === sessionGeneration;
      const current = () => {
        if (!owns()) return false;
        if (cur.raw) return cur === exitSave ? exitPending() : cur.owed && lsGet(key, "") === cur.raw;
        // Back without storage and Next may still owe one send after teardown.
        return (cur === s || deferred) && (!cur.stored || lsGet(key, "") === JSON.stringify(snap));
      };
      if (cur.inFlight || !snap || !current()) return;
      cur.pending = null;
      if (cur.sent === snap) {
        cur.owed = false;
        return confirmed(key, snap);
      }
      cur.inFlight = snap;
      cur.savedAt = Date.now();
      const path = "/api/playback/" + cur.media.id;
      CS.task(function* () {
        let at = snap.updated_at, uncalibrated = snap.deviceTime;
        try {
          for (let attempt = 0; attempt < 2; attempt++) {
            if ((deferred || attempt) && uncalibrated) {
              const point = yield api(path);
              if (!point.server_time || !current() || cur.pending) throw new Error();
              at += point.server_time - Date.now() / 1000;
              uncalibrated = false;
            }
            // Neither a clock read nor a token refresh acknowledges the point.
            // The exception for a closed player covers only its first forced PUT.
            deferred = false;
            cur.owed = false;
            cur.sent = null;
            const credential = me;
            try {
              yield api(path, { method: "PUT", json: { position: snap.position, duration: snap.duration, observed_at: at, awake: snap.awake } });
              if (owns()) {
                cur.sent = snap;
                confirmed(key, snap);
              }
              return;
            } catch (e) {
              if (e.status !== 403 || e.message !== "Missing or invalid CSRF token") throw e;
              if (attempt) throw new Error();
              // Progress can advance while the session read waits. refreshToken installs
              // a fresh credential on its own, unless another response already won. Every
              // generation change replaces me, so credential === me also means this save
              // still owns the session; current() rechecks it after the read.
              if (credential === me) yield* refreshToken();
              if (credential.csrf_token === me.csrf_token || !current() || cur.pending) throw new Error();
            }
          }
        } catch (e) {
          if (owns()) {
            if ([403, 404, 422].includes(e.status)) confirmed(key, snap);
            else if (!cur.pending && (cur === s || cur === exitSave || cur.owed)) cur.pending = snap;
          }
        } finally {
          cur.inFlight = false;
          if (cur.flushAfter) { cur.flushAfter = false; flush(cur, true); }
        }
      });
    }
    function save(force, exiting) {
      if (!s) return;
      const cur = s;
      writeCheckpoint(force, exiting);
      if (cur.inFlight) { cur.flushAfter = cur.flushAfter || force; return; }
      if (!force && Date.now() - cur.savedAt < 15000) return;
      flush(cur);
    }

    // ----- remote control
    screens.player.onKey = function (action, e) {
      if (!s) return action !== "back";
      P.repeat = keys.repeat; // day 24: also a repeat whose `repeat` is false (CS.PressGate)
      present();

      if (menuOpen()) {
        if (action === "back" || (action === "left" && !(nav.current && nav.current._move))) { closeMenu(); return true; }
        return false; // up/down/ok inside the menu
      }
      if (!upnext.classList.contains("hidden") && upnext.contains(nav.current)) {
        if (action === "back") { if (!s.upnextEarly) s.upnextDismissed = true; hideUpnext(); focus(playBtn); return true; }
        if (action === "left" || action === "right" || action === "ok") return false;
      }
      if (nav.current === skipEl) { // Skip Intro: OK skips; Back and arrows only return the focus (no seek)
        if (action === "ok") { skipIntro(); return true; }
        focus(scrub);
        if (["back", "up", "down", "left", "right"].includes(action)) return true;
        // media keys (Play/Pause, Stop, FF, Rewind, Next, Info) fall through and act as usual
      } else if (action === "ok" && skipArmed()) { // controls hidden, pill selected: one OK skips
        skipIntro();
        return true;
      } else if (action === "up" && skipOn() && (!osdOn() || nav.current === scrub)) {
        focus(skipEl);
        if (osdOn()) armOsd();
        return true;
      }
      if (!endEl.classList.contains("hidden") && endEl.contains(nav.current)) { // day 12: the end card's buttons
        if (action === "left" || action === "right" || action === "ok") return false;
      }
      switch (action) {
        case "play": playOn(); peek(); return true;
        case "pause": pauseIt(); return true;
        case "playpause": togglePlay(); return true;
        case "stop": case "back": P.close(); return true;
        case "ff": case "rw": acc.nudge(action === "ff" ? 1 : -1, now(), total(), P.repeat); return true;
        case "next": nextPressed(); return true;
        case "left": case "right": case "up": case "down": case "ok":
          if (osdOn()) { armOsd(); return false; }
          if (action === "ok") { togglePlay(); showOsd(scrub); }
          else if (action === "up" || action === "down") showOsd(action === "down" ? playBtn : scrub);
          else acc.nudge(action === "left" ? -1 : 1, now(), total(), P.repeat);
          return true;
        case "info": if (osdOn()) hideOsd(); else showOsd(); return true;
        default: return false;
      }
    };
    // Static Play (clearstream-nas/docs/SCREENS-CLIENT.md): this player, for /static/screens-listen.js.
    P.now = () => s && { s, media: s.media.id, now, paused: video.paused, pauseIt, playIt, seekTo };
    return P;
  })();

  // Sign out (#338: from the picture's panel; it was Settings' row).
  function signOut() {
    lsSet("cred", null);
    // Day 9 review fixes (apps): the shows this account picked a soundtrack for (audio:<user>:<show>, the
    // day-9 follow-up) said what it watched to whoever signs in next; the web forgets its own at sign-out too.
    if (username) lsSome("audio:" + username + ":", k => { localStorage.removeItem(k); });
    lsSet("pic:" + username, null); // day 30: and the picture it kept for them
    lsSet("channels:" + username, null); // #257: and the evening its channels kept (docs/CHANNELS.md)
    // Day 20: the session ends, so the list drops this person; anyone else on this TV is asked for.
    return api("/api/auth/logout", { method: "POST", noAuthRedirect: true }).catch(() => {}).then(() => {
      forgetPerson();
      forgetAccount();
      who.chose(null);
      return askWho();
    }).then((asked) => { if (!asked) show("signin", {}, { reset: true }); });
  }

  // ---------- settings ----------
  screen("settings", {
    show() {
      const page = div("grid-page settings-page", h("h1", null, "Settings"), this.body = div("settings-list"));
      const viewport = div("grid-viewport", page);
      makePage(viewport, page, 160);
      fill(this.el, topbar("settings"), viewport);
      focus(this.el.querySelector(".me")); // #338: where Settings was opened from, as its tab had the focus
      this.paint();
    },
    resume() { this.paint(); },
    paint() {
      const self = this;
      CS.task(function* () {
        yield setupCache().catch(() => null);
        const keep = focusables(self.body).indexOf(nav.current);
        const used = cache.store ? cache.store.usage() : 0;
        const films = cache.store ? Object.keys(cache.store.index).length : 0;
        const choice = lsGet("budget", "auto");
        const choices = div({ class: "choices", "data-group": "" });
        ["auto", "0.5", "1", "2", "4", "8"].forEach(c => {
          add(choices, f(div(choice === c ? "chip current" : "chip", c === "auto" ? "Automatic" : c + " GB"), () => {
            lsSet("budget", c);
            cache.budget = 0;
            self.paint();
          }));
        });
        const engineNow = () => (lsGet("engine", "auto") === "native" ? "native" : "auto");
        const engine = engineNow();
        const engines = div({ class: "choices", "data-group": "" });
        [["auto", "Static"], ["native", "TV’s own player"]].forEach(([c, words]) => {
          add(engines, f(div(engine === c ? "chip current" : "chip", words), () => {
            // #1192 r1: against what is saved now; a press before the redraw (a slow storage estimate) still counts
            if (c !== engineNow()) lsSet("engine", c);
            self.paint();
          }));
        });
        const last = lsJson("lastStart");
        const greedy = greedyOn();
        fill(self.body,
          h("h2", null, "Account"),
          // Day 21 (U21-6): the person in words; the NAS's address is in About (it read "127.0.0.1:20289" here). Day 30:
          // with their picture.
          div("setting static", username && avatar(username), "Signed in as " + (CS.personName(username) || "…")),
          // #338: Switch person and Sign out are the picture's panel now (openMe), not here twice.
          // Day 21 (U21-6): plain words; "greedy cache" was the team's name for it.
          h("h2", null, "Video saved on this TV"),
          f(div("setting", "Download ahead while watching", span("sub", greedy ? "On" : "Off")), () => {
            lsSet("greedy", greedy ? "off" : "on");
            self.paint();
          }),
          div("setting static", "Space for downloaded video", span("sub", CS.fmtBytes(cache.budget) + (choice === "auto" ? " (automatic)" : ""))),
          choices,
          div("setting static", "On this TV now", span("sub", CS.fmtBytes(used) + " in " + films + (films === 1 ? " film" : " films"))),
          f(div("setting", icon("trash"), " Clear downloaded video"), () => {
            if (!cache.store) return;
            cache.store.clear().then(() => { toast("Downloaded video cleared."); self.paint(); });
          }),
          h("h2", null, "Playback"),
          f(div("setting", "Channels", span("sub", channelsOn() ? "On" : "Off")), () => { // #257 batch 8: off by default
            lsSet("channels-tab", channelsOn() ? null : "on");
            showChannelsTab();
            self.paint();
          }),
          // Bugfinder #327: two plain choices, the current one marked, as the space above (OK on the row used to switch
          // at once, and Back can't take a switch back). Day 28: "Static", not the library's name.
          div("setting static", "Player"),
          engines,
          // Day 38: the shell's player where this TV has one (planeCaps); its own rule decides unless chosen here.
          planeCaps && planeCaps.hw > 0 ? f(div("setting", "Android player", span("sub", planeOn() ? "On" : "Off")), () => {
            const rule = CS.planeWanted(planeCaps, "auto");
            lsSet("plane", planeOn() === rule ? (rule ? "off" : "on") : "auto");
            self.paint();
          }) : null,
          div("setting static", "Last start", span("sub", last ? (last.pressToPicture / 1000).toFixed(2) + " s from Play to picture · " + last.engine : "—")),
          h("h2", null, "About"),
          div("setting static", "Static " + VERSION, span("sub", platform + " · " + (navigator.userAgent.match(/Chrome\/[\d.]+/) || [""])[0])),
          div("setting static", "Your NAS", span("sub", location.host)));
        if (keep >= 0) focus(focusables(self.body)[keep]);
      }).catch((e) => toast(e.message, true));
    },
  });

  // ---------- idle screen (day 34; clearstream-nas/docs/IDLE.md) ----------
  // Home left alone for IDLE_MS eases into the rotation of big backdrops, each with a quiet label of why it is there. The
  // drawing is /static/idle.js (the web app's own, loaded only now, so nothing of it runs or loads while the TV is in
  // use); the slides are the server's, per account. The first key wakes the TV on Home as it was and is not used for
  // anything else; OK opens the slide's title page, where Play or Resume is the focused button. A TV left past
  // CS.WHO_IDLE_MS then asks Who's watching? at the wake, as it would at any first key.
  // Home is what shows, nothing over it, Who's watching neither asking nor due: the idle screen and Static Play's open.
  function home() {
    const top = stack[stack.length - 1];
    return !!username && !!top && top.name === "home" && !modal && !player.active && !who.asking && !who.due() && !document.hidden;
  }
  (function () {
    const IDLE_MS = 45000;
    let last = Date.now(), running = false, timer = 0, assets = null;
    function use() { last = Date.now(); }
    ["keydown", "mousemove", "mousedown", "wheel"].forEach((type) => document.addEventListener(type, use, true));
    function may() { return !running && home(); }
    function load() {
      if (assets) return assets;
      assets = new Promise((resolve, reject) => add(document.head, [h("link", { rel: "stylesheet", href: "/static/idle.css" }),
        h("script", { src: "/static/idle.js", on: { load: () => resolve(window.ClearstreamIdle), error: () => { assets = null; reject(new Error("idle.js")); } } })]));
      return assets;
    }
    function arm(ms) { clearTimeout(timer); timer = setTimeout(tick, Math.max(1000, ms)); }
    function tick() {
      const wait = IDLE_MS - (Date.now() - last);
      if (wait > 500 || !may()) { arm(wait > 500 ? wait : IDLE_MS); return; }
      const began = last;
      Promise.all([api("/api/entertainment/idle"), load()]).then((got) => {
        const slides = (got[0] && got[0].slides) || [];
        // Someone pressed a key while it loaded, or Home is no longer what is showing: not now.
        if (last !== began || !may() || !slides.length) return;
        running = true;
        got[1].create({
          slides,
          onEnd: () => { running = false; use(); arm(IDLE_MS); if (who.due()) askWho(); },
          onOpen: (slide) => { if (!who.due()) openTitle(entryFromTitle(slide)); },
        }).start();
      }).catch(() => null).then(() => { if (!running) arm(IDLE_MS); });
    }
    arm(IDLE_MS);
    // Static Play (clearstream-nas/docs/SCREENS-CLIENT.md): another screen of this person opens a film here, on Home
    // (the idle screen ends), or pauses, resumes or moves the one playing; /static/screens-listen.js listens.
    window.ClearstreamTv.screens = { api, player: player.now, idle: home, gen: () => sessionGeneration, open: player.open };
    if (window.ClearstreamChannels) { // #257 (docs/CHANNELS.md): its own file; a send from a phone beats a channel
      window.ClearstreamChannels.mount({ api, lib, loadLibrary, screen, h, div, add, who, lsJson, lsSet, openTab, art,
        user: () => username, gen: () => sessionGeneration, busy: () => !!modal || !!who.asking || who.due() || document.hidden });
    }
  })();


  // ---------- boot ----------
  function bootMessage(text) {
    const m = document.getElementById("boot-msg");
    if (m) m.textContent = text;
  }
  CS.task(function* () {
    setupCache().catch(() => null);
    let session;
    for (let attempt = 0; ; attempt++) {
      try {
        session = yield api("/api/auth/session", { noAuthRedirect: true });
        break;
      } catch (e) {
        // 12-26 (README "December 26: no server address on the start screen", bugfinder list #9): the family reads
        // this line, and an address is plumbing; Settings → Your NAS still shows it to whoever sets the TV up.
        bootMessage("Static isn’t answering. Trying again…");
        yield CS.delay(Math.min(10000, 1000 * (attempt + 1)));
      }
    }
    if (session.authenticated) {
      account(session);
      // Day 20: the person chosen within CS.WHO_IDLE_MS is still watching: Home at once, as before (the list, in the
      // background, keeps a TV linked before day 20 on Who's watching). Otherwise ask who is.
      if (who.here()) {
        who.chose(username);
        show("home", {}, { reset: true });
        who.people().catch(() => null);
        return;
      }
    }
    if (yield askWho()) return;
    if (session.setup_required) {
      bootMessage("Finish setting up Static in a web browser first, then come back.");
      return;
    }
    const cred = remembered();
    if (cred) {
      try {
        yield signIn(cred.u, cred.p, true);
        show("home", {}, { reset: true });
        return;
      } catch (e) { /* changed password: ask */ }
    }
    show("signin", {}, { reset: true });
  });
})();
