// Clearstream TV: the 10-foot app for LG webOS, Samsung Tizen and other TV browsers.
// Served from the Clearstream server's own origin (/tv/), so the session cookie, the CSRF header and the
// HLS playback tokens work exactly as in the web app. Plain ES2016 for Chromium 53 (see README).
(function () {
  "use strict";
  const CS = window.CS;
  const VERSION = "0.1.0";
  const app = document.getElementById("app");
  const params = parseQuery(location.search);
  const platform = params.launcher || CS.platformOf(navigator.userAgent, window);
  const LS = "cs-tv:";

  function parseQuery(q) {
    const out = {};
    q.replace(/^\?/, "").split("&").forEach((pair) => {
      if (!pair) return;
      const i = pair.indexOf("=");
      out[decodeURIComponent(i < 0 ? pair : pair.slice(0, i))] = i < 0 ? "" : decodeURIComponent(pair.slice(i + 1));
    });
    return out;
  }
  function lsGet(key, fallback) {
    try {
      const v = localStorage.getItem(LS + key);
      return v == null ? fallback : v;
    } catch (e) { return fallback; }
  }
  function lsSet(key, value) {
    try { if (value == null) localStorage.removeItem(LS + key); else localStorage.setItem(LS + key, value); } catch (e) { /* optional */ }
  }
  // Day 30 (the desk's review): the kept pictures of these names only.
  function keepPics(names) {
    try {
      for (let i = localStorage.length - 1; i >= 0; i--) {
        const k = localStorage.key(i);
        if (k && k.indexOf(LS + "pic:") === 0 && names.indexOf(k.slice((LS + "pic:").length)) < 0) localStorage.removeItem(k);
      }
    } catch (e) { /* optional */ }
  }
  // Every kept key that starts with `prefix` (day 9 review fixes: an account's soundtrack picks at sign-out).
  function lsForget(prefix) {
    try {
      for (let i = localStorage.length - 1; i >= 0; i--) {
        const k = localStorage.key(i);
        if (k && k.indexOf(LS + prefix) === 0) localStorage.removeItem(k);
      }
    } catch (e) { /* optional */ }
  }

  // ---------- DOM helpers (no inline style attributes: the server's CSP forbids them) ----------
  function h(tag, attrs) {
    const el = document.createElement(tag);
    const a = attrs || {};
    Object.keys(a).forEach((k) => {
      const v = a[k];
      if (v == null || v === false) return;
      if (k === "class") el.className = v;
      else if (k === "text") el.textContent = v;
      else if (k === "css") Object.keys(v).forEach((p) => { el.style[p] = v[p]; });
      else if (k === "on") Object.keys(v).forEach((ev) => el.addEventListener(ev, v[ev]));
      else if (k === "activate") el._activate = v;
      else el.setAttribute(k, v === true ? "" : v);
    });
    for (let i = 2; i < arguments.length; i++) add(el, arguments[i]);
    return el;
  }
  function add(el, child) {
    if (child == null || child === false) return;
    if (Array.isArray(child)) child.forEach((c) => add(el, c));
    else el.appendChild(typeof child === "string" || typeof child === "number" ? document.createTextNode(String(child)) : child);
  }
  function clear(el) {
    while (el.firstChild) el.removeChild(el.firstChild);
    return el;
  }
  function fill(el) {
    clear(el);
    for (let i = 1; i < arguments.length; i++) add(el, arguments[i]);
    return el;
  }
  const SVG = "http://www.w3.org/2000/svg";
  function icon(name, cls) {
    const svg = document.createElementNS(SVG, "svg");
    svg.setAttribute("class", "ico " + (cls || ""));
    svg.setAttribute("viewBox", "0 0 24 24");
    const use = document.createElementNS(SVG, "use");
    use.setAttributeNS("http://www.w3.org/1999/xlink", "xlink:href", "#i-" + name);
    svg.appendChild(use);
    return svg;
  }
  // Day 21 (U21-7): a link as a QR code (CS.qrCode, made on the TV; the link carries a sign-in code, so no outside
  // service draws it). Dark modules on a white card with the four-module quiet zone a phone's camera needs (tv.css .qr).
  function qrImage(text, label) {
    const m = text ? CS.qrCode(text) : null;
    if (!m) return null;
    const n = m.length + 8, svg = document.createElementNS(SVG, "svg");
    svg.setAttribute("class", "qr");
    svg.setAttribute("viewBox", "0 0 " + n + " " + n);
    svg.setAttribute("role", "img");
    svg.setAttribute("aria-label", label);
    const card = document.createElementNS(SVG, "rect");
    card.setAttribute("class", "qr-card");
    card.setAttribute("width", String(n));
    card.setAttribute("height", String(n));
    svg.appendChild(card);
    let d = "";
    m.forEach((row, y) => row.forEach((on, x) => { if (on) d += "M" + (x + 4) + " " + (y + 4) + "h1v1h-1z"; }));
    const dots = document.createElementNS(SVG, "path");
    dots.setAttribute("class", "qr-dots");
    dots.setAttribute("d", d);
    svg.appendChild(dots);
    return svg;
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
    if (!toastEl) { toastEl = h("div", { class: "toast" }); app.appendChild(toastEl); }
    toastEl.textContent = text;
    toastEl.className = "toast show" + (error ? " error" : "");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { toastEl.className = "toast"; }, 3500);
  }

  // ---------- server API ----------
  let csrf = "", username = "", me = {};
  // Every identity answer (the start's session, a sign-in, a switch, a code sign-in) comes through here. Day 30
  // (clearstream-nas/docs/UI.md "Day 30: the TV catches up"): it carries the account's subtitle look ("l-box", put on
  // <html data-sub> as the web does; tv.css sizes and backs the words by it) and its picture, which this TV keeps by
  // name for Who's watching. The web's rule (SECURITY.md): never another account's pick from the NAS, only what this
  // screen last saw.
  // The desk's review: signed out, nothing of the last person stays on screen (their look, their answer).
  function forgetAccount() {
    me = {};
    document.documentElement.setAttribute("data-sub", "");
  }
  function account(s) {
    me = s;
    csrf = s.csrf_token;
    username = s.username;
    document.documentElement.setAttribute("data-sub", s.subtitle_look || "");
    lsSet("pic:" + username, s.avatar);
  }
  function api(path, opts) {
    opts = opts || {};
    const method = opts.method || "GET";
    const headers = { Accept: "application/json" };
    if (method !== "GET") headers["X-CSRF-Token"] = csrf;
    let body;
    if (opts.json !== undefined) {
      headers["Content-Type"] = "application/json";
      body = JSON.stringify(opts.json);
    }
    // Day 10: `keepalive` (the park as the TV leaves the app) outlives the page's suspension.
    return fetch(path, { method, headers, body, credentials: "same-origin", keepalive: !!opts.keepalive }).then((res) => {
      if (res.status === 401 && !opts.noAuthRedirect) {
        signedOut();
        const e = new Error("Signed out");
        e.status = 401;
        throw e;
      }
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
    }, (err) => {
      const e = new Error("Can’t reach the Clearstream server.");
      e.status = 0;
      e.cause = err;
      throw e;
    });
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
    if (nav.current && nav.current !== el) nav.current.classList.remove("is-focus");
    nav.current = el;
    if (!el) return;
    el.classList.add("is-focus");
    const g = groupOf(el);
    if (g) nav.memory.set(g, el);
    // Containers that scroll (rails, row stacks, pages) follow the focus.
    let node = el;
    while (node && node !== app) {
      if (node._follow) node._follow(el);
      node = node.parentNode;
    }
    if (el._onfocus) el._onfocus();
  }
  function rectOf(el) {
    const r = el.getBoundingClientRect();
    return { left: r.left, top: r.top, width: r.width, height: r.height };
  }
  function move(dir) {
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
    const cands = focusables(along ? row : null).filter((el) => el !== cur).map((el) => ({ el, rect: rectOf(el) }));
    const pick = CS.pickNext(rectOf(cur), cands, dir);
    if (!pick) return false;
    let target = pick.el;
    // Coming back to a row puts the focus where it was in that row (as TV apps do).
    if (dir === "up" || dir === "down") {
      const g = groupOf(target);
      if (g && g !== groupOf(cur)) {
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
  function makePage(viewport, page, margin) {
    margin = margin || 140;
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
  const screens = {};
  const stack = [];
  let modal = null;
  const pointerHover = { armed: true, at: null }; // see the mouseover handler (day 10)
  function screen(name, def) {
    def.el = h("div", { class: "screen " + name });
    app.appendChild(def.el);
    screens[name] = def;
    return def;
  }
  function show(name, p, opts) {
    opts = opts || {};
    const prev = stack[stack.length - 1];
    if (prev) prev.focus = nav.current;
    if (opts.replace) stack.pop();
    if (opts.reset) stack.length = 0;
    stack.push({ name, params: p || {}, focus: null });
    pointerHover.armed = false; // the new page's first focus is its own, until the pointer moves (day 10)
    activateScreen(name, p || {}, true);
  }
  function activateScreen(name, p, fresh) {
    const boot = document.getElementById("boot");
    if (boot) boot.parentNode.removeChild(boot);
    Object.keys(screens).forEach((k) => screens[k].el.classList.toggle("active", k === name));
    const s = screens[name];
    nav.layer = s.el;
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
  // `said`: a second line under the text (day 8: why "Play here instead" didn't work).
  function openModal(title, text, buttons, said) {
    closeModal();
    const box = h("div", { class: "box" }, h("h2", { text: title }), text ? h("p", { text }) : null,
      said ? h("p", { class: "said", role: "status", text: said }) : null);
    const row = h("div", { class: "t-actions", "data-group": "" });
    buttons.forEach((b) => row.appendChild(f(h("div", { class: "btn" + (b.primary ? " primary" : "") }, b.label), () => {
      closeModal();
      b.run();
    })));
    box.appendChild(row);
    modal = { el: h("div", { class: "modal" }, box), prevLayer: nav.layer, prevFocus: nav.current };
    app.appendChild(modal.el);
    nav.layer = modal.el; // the modal is the layer the keys move in, its first button focused
    focus(focusables(modal.el)[0] || null);
  }
  function closeModal() {
    if (!modal) return;
    const m = modal;
    modal = null;
    m.el.parentNode.removeChild(m.el);
    nav.layer = m.prevLayer;
    focus(m.prevFocus);
  }
  // Day 26 (apps/android/README.md "Day 26"): the Android TV app is a WebView around this page; its bridge leaves the
  // app and asks for another address (there is no launcher page to go back to).
  const shell = platform === "android" && window.ClearstreamShell ? window.ClearstreamShell : null;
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
    openModal("Exit Clearstream?", "", buttons);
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
    toast("Close this tab to leave Clearstream.");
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
        s.onType(e.key);
        e.preventDefault();
      }
      return;
    }
    e.preventDefault();
    if (action === "digit" && s && s.onType) { s.onType(String((e.keyCode || e.which) - 48)); return; }
    if (s && s.onKey && s.onKey(action, e) === true) return;
    if (action === "back") { if (modal) closeModal(); else back(); return; }
    if (action === "up" || action === "down" || action === "left" || action === "right") { move(action); return; }
    // Channel up/down page through rows (three rows at a time) on screens with rows or grids.
    if (action === "pageup" || action === "pagedown") { for (let i = 0; i < 3; i++) move(action === "pageup" ? "up" : "down"); return; }
    if (action === "ok") activate(nav.current);
  });
  // Day 18 (clearstream-nas/docs/PLAY-NOW.md "Day 18: apps", item 1): a held OK on a Continue watching card opens its
  // menu (screens.home.onKey); OK then acts on its release instead of its press. Only once this TV has shown that it
  // sends releases (any key's `keyup`): one that sends none, and the first press after the app opens, keep OK acting on
  // the press, as before. `held`: the card an OK is held on, and the timer that opens its menu.
  const CONTINUE_UNDO_MS = 6000; // the web's: how long "Hidden … · OK: Undo" stays (screens.home.hide)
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
  // `gen` (day 20, Who's watching?): counts the people chosen on this TV, so an answer asked for the person before
  // (the library, Home's rows) is never drawn for the next one (forgetPerson).
  const lib = { items: [], byTitle: {}, byMedia: {}, loadedAt: 0, loading: null, gen: 0 };
  function loadLibrary(force) {
    if (!force && lib.loading) return lib.loading;
    if (!force && Date.now() - lib.loadedAt < 60000) return Promise.resolve(lib);
    const gen = lib.gen;
    lib.loading = CS.task(function* () {
      const items = [];
      for (let page = 1; page < 50; page++) {
        const data = yield api("/api/library?page_size=100&page=" + page);
        items.push.apply(items, data.items);
        if (items.length >= data.total || !data.items.length) break;
      }
      if (gen !== lib.gen) return lib; // another person was chosen meanwhile: theirs is loading
      lib.items = items;
      lib.byTitle = {};
      lib.byMedia = {};
      items.forEach((it) => {
        if (it.title && it.title.id) lib.byTitle[it.title.id] = it;
        it.files.forEach((file) => { lib.byMedia[file.media.id] = it; });
      });
      lib.loadedAt = Date.now();
      return lib;
    }).then((r) => { if (gen === lib.gen) lib.loading = null; return r; }, (e) => { if (gen === lib.gen) lib.loading = null; throw e; });
    return lib.loading;
  }
  function posterOf(entry) {
    if (entry.title && entry.title.poster) return entry.title.poster.replace("/poster/small/", "/poster/medium/");
    const file = entry.lib && entry.lib.files[0];
    if (file) return "/api/media/" + file.media.id + "/" + (file.media.has_poster ? "poster" : "thumbnail") + "?v=" + encodeURIComponent(file.media.mtime);
    return "";
  }
  // One shape for every card: a catalog title (maybe in the library), a library group, or a resume point.
  // Catalog text can arrive HTML-escaped; decode once where titles enter the app.
  function cleanTitle(t) {
    if (!t || t._clean) return t;
    const d = CS.decodeEntities;
    const out = Object.assign({}, t, { title: d(t.title), description: d(t.description),
      cast: (t.cast || []).map(d), directors: (t.directors || []).map(d), _clean: true });
    if (t.episodes) out.episodes = t.episodes.map((e) => Object.assign({}, e, { title: d(e.title), overview: d(e.overview) }));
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
    const el = h("div", { class: "meta" });
    const state = libState(entry);
    if (state === "ready") el.appendChild(h("span", { class: "pill good", text: "In your library" }));
    else if (state === "downloading") el.appendChild(h("span", { class: "pill coming", text: dlWord(entry.lib) }));
    else if (entry.title) el.appendChild(h("span", { class: "pill", text: "Not downloaded" }));
    if (rated) el.appendChild(h("span", { class: "cert", role: "img", "aria-label": ratedLabel(rated), text: rated.c }));
    const parts = metaLine(entry).concat(extra || []);
    parts.forEach((p, i) => {
      // Day 11 (U11-9): each part is one piece (tv.css `.meta .part`, nowrap): the line broke inside "7 episodes".
      // Day 12 (U12-5): the "·" belongs to the part before it, inside that piece, and the line breaks only at the space
      // after it, so a wrapped line ends with "·" and the next starts with a word. Day 11 broke before the "·", and
      // the second line started "· 7 episodes" (title page) or "· S2 · E2 · …" (Home).
      if (i) el.appendChild(document.createTextNode(" "));
      el.appendChild(h("span", { class: "part" }, String(p), i < parts.length - 1 ? h("span", { class: "sep", text: "·" }) : null));
    });
    return el;
  }

  // ---------- cards ----------
  function posterCard(entry, onActivate, badge) {
    const card = h("div", { class: "card" });
    const label = entry.name + (entry.year ? " (" + entry.year + ")" : "");
    card.setAttribute("aria-label", label);
    const fallback = h("div", { class: "fallback", text: entry.name });
    card.appendChild(fallback);
    const src = posterOf(entry);
    if (src) {
      const pic = img(null, "art");
      pic._src = src;
      card.appendChild(pic);
    }
    const state = libState(entry);
    if (badge !== false && state && entry.title) {
      // Day 28 round 2 (docs/UI.md): a check for a title that's here, not "In library" on every card; one on its
      // way still says how far.
      card.appendChild(h("div", { class: "badge " + (state === "ready" ? "local" : "coming"), text: state === "ready" ? "✓" : dlWord(entry.lib) }));
    }
    card._entry = entry;
    return f(card, onActivate || (() => openTitle(entry)));
  }
  // `pick` (day 20, CS.pickupOf): this card is the film another screen played lately: "From your iPhone · 4 min ago"
  // on it and "1:12:04 · OK continues here" under its name. OK plays it as any Continue card does.
  function continueCard(row, pick) {
    const d = row.display || {};
    const entry = { title: null, lib: lib.byMedia[row.media.id] || null, name: d.title || row.media.title, year: "", resume: row };
    if (entry.lib) entry.title = entry.lib.title;
    const card = h("div", { class: "card wide", "aria-label": "Continue " + entry.name });
    if (pick) return pickupCard(card, row, entry, pick);
    // Day 21 (U21-7): no name in the art's place: the caption says it, and while the art loaded the two overlapped
    // ("The Matrix" across "3:06 · OK continues here"). The same for the pick-up and next-episode cards.
    card.appendChild(h("div", { class: "fallback" }));
    const pic = img(null, "art");
    pic._src = d.backdrop || "/api/media/" + row.media.id + "/thumbnail?v=" + encodeURIComponent(row.media.mtime);
    card.appendChild(pic);
    // Day 12 (U12-4): minutes left rounded up, as the web's (app.js episodeSeen and its Continue card): 85.9 s left
    // read "1 min left" here and "2 min left" on the web.
    const left = Math.max(0, row.duration - row.position);
    // Day 16 (docs/EPISODES.md "Day 16: the next episode in Continue watching"): a show's next episode after one watched
    // to the end comes at 0:00 with the server's words ("Next: S2 E4 · Title"): no "min left" and no bar for it.
    const next = row.up_next && row.up_next.words ? row.up_next : null;
    const fresh = next && !(row.position > 0);
    const said = next ? [next.words, next.status_words].filter(Boolean).join(" · ") : (d.subtitle ? CS.episodeText(d.subtitle) : "");
    card.appendChild(h("div", { class: "caption" }, entry.name,
      h("span", { class: "sub", text: fresh ? said : (said ? said + " · " : "") + Math.max(1, Math.ceil(left / 60)) + " min left" })));
    if (!fresh) card.appendChild(h("div", { class: "progress" }, h("i", { css: { width: Math.min(100, 100 * row.position / row.duration) + "%" } })));
    card._entry = entry;
    // Netflix-like: Continue watching plays at once; Info (or the title) is one key away.
    return f(card, () => player.open({ media: row.media, group: entry.lib, display: d }));
  }
  function pickupCard(card, row, entry, pick) {
    const d = row.display || {}, said = CS.pickupWords(pick, Date.now());
    card.classList.add("pickup");
    card.setAttribute("aria-label", "Continue " + entry.name + " here. " + said);
    card.appendChild(h("div", { class: "fallback" }));
    const pic = img(null, "art");
    pic._src = d.backdrop || "/api/media/" + row.media.id + "/thumbnail?v=" + encodeURIComponent(row.media.mtime);
    card.appendChild(pic);
    const badge = h("div", { class: "badge pickup", text: said });
    card.appendChild(badge);
    card._pickupBadge = badge;
    const episode = d.kind === "series" && d.subtitle ? CS.episodeText(d.subtitle).split(" · ")[0] + " · " : ""; // "S2 E3"
    card.appendChild(h("div", { class: "caption" }, entry.name,
      h("span", { class: "sub", text: episode + CS.fmtTime(row.position) + " · OK continues here" })));
    card.appendChild(h("div", { class: "progress" }, h("i", { css: { width: Math.min(100, 100 * row.position / row.duration) + "%" } })));
    card._entry = entry;
    return f(card, () => player.open({ media: row.media, group: entry.lib, display: d }));
  }
  // Day 17 (clearstream-nas/docs/PLAY-NOW.md "Day 17: apps"): a show's next episode that isn't on the NAS for this
  // account (GET /api/playback/next-up): "Next: S2 E4 · Title" and where it is, the server's words. OK opens the title
  // page, whose button names the episode and says where to get it (D15-7); the card plays nothing itself. The hero says
  // how it gets here (CS.nextUpNote): the TV doesn't download.
  function nextUpCard(e) {
    const t = cleanTitle(e.title);
    const entry = { title: t, lib: lib.byTitle[t.id] || null, name: e.show || t.title, year: "", nextUp: e };
    const said = [e.words, e.status_words].filter(Boolean).join(" · ");
    const card = h("div", { class: "card wide next-up", "aria-label": entry.name + ", " + said });
    card.appendChild(h("div", { class: "fallback" }));
    const art = t.backdrop || (e.display && e.display.backdrop) || "";
    if (art) {
      const pic = img(null, "art");
      pic._src = art;
      card.appendChild(pic);
    }
    card.appendChild(h("div", { class: "caption" }, entry.name, h("span", { class: "sub", text: said })));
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
    { id: "mylist", label: "My List", icon: "bookmark" },
    { id: "settings", label: "Settings", icon: "settings" },
  ];
  function topbar(current) {
    const bar = h("nav", { class: "topbar", "data-group": "" }, h("img", { class: "wordmark", src: "img/wordmark.svg", alt: "Clearstream" }));
    TABS.forEach((t) => {
      const tab = f(h("div", { class: "tab" + (t.id === current ? " current" : "") }, icon(t.icon), t.label), () => openTab(t.id));
      tab.setAttribute("data-tab", t.id);
      bar.appendChild(tab);
    });
    const clock = h("div", { class: "clock" });
    const tickClock = () => {
      const d = new Date();
      const m = d.getMinutes();
      clock.textContent = d.getHours() + ":" + (m < 10 ? "0" + m : m);
    };
    tickClock();
    setInterval(tickClock, 30000);
    bar.appendChild(clock);
    return bar;
  }
  function openTab(id) {
    if (id === "home") {
      while (stack.length > 1) stack.pop();
      if (stack[0] && stack[0].name === "home") { activateScreen("home", {}, false); screens.home.resume(); focus(focusables(screens.home.el)[0]); return; }
      show("home", {}, { reset: true });
      return;
    }
    const top = stack[stack.length - 1];
    const opts = top && top.name !== "home" && ["grid", "search", "settings"].indexOf(top.name) >= 0 ? { replace: true } : {};
    if (id === "search") show("search", {}, opts);
    else if (id === "settings") show("settings", {}, opts);
    else show("grid", { tab: id }, opts);
  }
  function focusTab(root, id) {
    return root.querySelector('.tab[data-tab="' + id + '"]');
  }

  // ---------- home ----------
  screen("home", {
    show() {
      const el = this.el;
      this.hero = {
        bg: h("div", { class: "hero-bg" }), title: h("div", { class: "hero-title" }), meta: h("div", { class: "meta" }),
        desc: h("p", { class: "desc" }),
      };
      this.rows = h("div", { class: "rows" });
      this.viewport = h("div", { class: "rows-viewport" }, this.rows);
      fill(el,
        h("div", { class: "hero" }, this.hero.bg, h("div", { class: "hero-shade" }),
          h("div", { class: "hero-info" }, this.hero.title, this.hero.meta, this.hero.desc)),
        topbar("home"), this.viewport);
      this.rows._follow = (target) => {
        let row = target;
        while (row && row.parentNode !== this.rows) row = row.parentNode;
        const y = row ? row.offsetTop : 0;
        this.rows.style.transform = "translateY(" + -y + "px)";
        if (row) {
          loadImages(row);
          if (row.nextSibling) loadImages(row.nextSibling);
        }
      };
      this.hero.title.textContent = "Welcome back";
      this.load(true);
    },
    resume() { this.load(false); },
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
    // web hides it), then the card: "Hidden “Larkspur” · OK: Undo" in its place, with the focus, for CONTINUE_UNDO_MS (the
    // web's 6 s). A Hide the server refused says so and changes nothing (the next refresh would bring the card back).
    hide(card) {
      const self = this, r = card._row, name = card._entry.name;
      const id = r.next_up ? r.after_media_id : r.media.id;
      // Day 18 review (item 3): the row in the lists as they are now, by what the server hides: a Home refresh replaces
      // both lists while the server answers, and a next-up card's row is a copy (CS.continueRows), never in nextUps.
      const list = () => (r.next_up ? self.nextUps : self.resumeRows);
      const indexNow = () => {
        const l = list();
        for (let i = 0; i < l.length; i++) if (l[i] && (r.next_up ? l[i].after_media_id : l[i].media && l[i].media.id) === id) return i;
        return -1;
      };
      api("/api/playback/" + id, { method: "DELETE" }).then(() => {
        const at = indexNow();
        if (at >= 0) list().splice(at, 1); // a later draw (recommendations arriving) leaves it out too
        if (!self.rows.contains(card)) { // a refresh drew the rows again meanwhile: the card it drew for this row, if any
          const again = Array.from(self.rows.querySelectorAll(".card")).filter((c) => c._row && !!c._row.next_up === !!r.next_up &&
            (r.next_up ? c._row.after_media_id : c._row.media.id) === id)[0];
          if (!again) return;
          card = again;
        }
        // Day 19 (clearstream-nas/docs/PLAY-NOW.md "Day 19: apps", item 2): the Hide's Undo lives on the screen
        // (`self.undos`), not in the tile, so a Home redraw (a refresh, recommendations arriving) draws the tile again in
        // its place, with the focus it had (render). `pos`: its place in the row.
        const hd = { id, r, name, entry: card._entry, at, list, indexNow,
          pos: Array.prototype.indexOf.call(card.parentNode.childNodes, card), timer: 0, busy: false, tile: null };
        self.undos = (self.undos || []).concat([hd]);
        const tile = self.hiddenTile(hd);
        const had = nav.current === card;
        card.parentNode.replaceChild(tile, card);
        if (had) focus(tile);
        hd.timer = setTimeout(() => self.foldHidden(hd), CONTINUE_UNDO_MS - CONTINUE_FOLD_MS);
      }, (e) => toast("Couldn’t hide it: " + e.message, true));
    },
    // "Hidden “Larkspur” from Continue watching · OK: Undo" for the Hide `hd` (hide); OK restores it.
    hiddenTile(hd) {
      const self = this, name = hd.name;
      const tile = h("div", { class: "card wide hidden-tile", role: "status", "aria-label": "Hidden " + name + " from Continue watching. OK: Undo" },
        h("div", { class: "caption" }, "Hidden “" + name + "” from Continue watching", h("span", { class: "sub", text: "OK: Undo" })));
      tile._entry = hd.entry;
      tile._hidden = hd;
      hd.tile = tile;
      return f(tile, () => {
        if (hd.busy) return;
        hd.busy = true;
        clearTimeout(hd.timer);
        api("/api/playback/" + hd.id + "/restore", { method: "POST" }).then(() => {
          self.undos = (self.undos || []).filter((u) => u !== hd);
          if (hd.indexNow() < 0) hd.list().splice(Math.min(hd.at < 0 ? 0 : hd.at, hd.list().length), 0, hd.r);
          if (nav.current === hd.tile) focus(hd.tile); // render keeps the card of this name in this row (keepEntry)
          self.render(self.resumeRows, self.watchlist, self.recs || null);
        }, (e) => {
          hd.busy = false;
          hd.timer = setTimeout(() => self.foldHidden(hd), CONTINUE_UNDO_MS - CONTINUE_FOLD_MS);
          toast("Couldn’t bring it back: " + e.message, true);
        });
      });
    },
    // The Undo's time is up: the tile goes, and the focus to its neighbour (the row too, if it was the last card).
    // Day 19, apps 2 (U19-10): the cards behind it jumped 448 px left in one frame. Now it stops being a card at once
    // (no "f": the rail counts it no more, so it stays where it is, and the focus is on its neighbour), narrows to
    // nothing over CONTINUE_FOLD_MS while the row closes up (tv.css .folding), and then leaves the row.
    foldHidden(hd) {
      clearTimeout(hd.timer);
      if ((this.undos || []).indexOf(hd) < 0) return;
      this.undos = this.undos.filter((u) => u !== hd);
      const tile = hd.tile;
      if (!tile || !tile.parentNode || !this.rows.contains(tile)) return;
      const near = tile.nextSibling || tile.previousSibling;
      const had = nav.current === tile;
      if (!near) { // the row's last card: the row goes
        tile.parentNode.removeChild(tile);
        this.render(this.resumeRows, this.watchlist, this.recs || null);
        return;
      }
      tile.classList.remove("f", "is-focus");
      tile.classList.add("folding");
      const g = groupOf(tile);
      if (g && nav.memory.get(g) === tile) nav.memory.delete(g); // ▲/▼ back to the row never lands on it
      if (had) focus(near);
      setTimeout(() => { if (tile.parentNode) tile.parentNode.removeChild(tile); }, CONTINUE_FOLD_MS);
    },
    // Day 34: the film the TV's home row opened, once this person's Continue list is in (plays only what is in it).
    playPending(rows) {
      const p = pendingPlay;
      if (!p) return;
      pendingPlay = null;
      if (Date.now() - p.at > 60000 || player.active || modal) return;
      const row = (rows || []).filter((r) => r && r.media && r.media.id === p.id)[0];
      if (row) player.open({ media: row.media, group: lib.byMedia[row.media.id] || null, display: row.display || {} });
    },
    // Library rows first; recommendations (catalog lookups, slower) join when they arrive.
    load(first) {
      const self = this;
      const recs = this.recs && !first ? Promise.resolve(this.recs) : api("/api/entertainment/recommendations").catch(() => null);
      const gen = lib.gen; // day 20: rows asked for the person before a switch are never drawn
      this.playbackFailed = false; // day 34: an unanswered ask must not empty the TV's home row
      CS.task(function* () {
        const results = yield Promise.all([
          loadLibrary(!first).catch(() => null),
          api("/api/playback").catch(() => { self.playbackFailed = true; return []; }),
          api("/api/entertainment/watchlist").catch(() => []),
          // Day 17: next episodes not on the NAS; the server answers both from one lookup. An older server has no route.
          api("/api/playback/next-up").catch(() => []),
        ]);
        if (gen !== lib.gen) return;
        self.resumeRows = results[1] || [];
        self.answeredAt = Date.now(); // day 20: `saved_from.ago` counts from this answer (CS.pickupOf)
        self.watchlist = results[2] || [];
        self.nextUps = results[3] || [];
        self.render(self.resumeRows, self.watchlist, self.recs || null);
        self.playPending(self.resumeRows);
        const r = yield recs;
        if (gen !== lib.gen) return;
        if (r && r !== self.recs) {
          self.recs = r;
          self.render(self.resumeRows, self.watchlist, r);
        }
        if (first) setTimeout(() => api("/api/entertainment/recommendations").then((fresh) => { if (gen === lib.gen) self.recs = fresh; }, () => {}), 60000);
      }).catch((e) => toast(e.message, true));
    },
    render(resume, watchlist, recs) {
      const keepEntry = nav.current && nav.current._entry;
      const keepRow = nav.current && groupOf(nav.current) && groupOf(nav.current).getAttribute("data-row");
      const rows = [];
      const keepTile = nav.current && nav.current._hidden; // day 19: the Undo tile had the focus
      const undos = this.undos || [];
      const undone = (r) => undos.filter((u) => !!u.r.next_up === !!r.next_up && (r.next_up ? r.after_media_id : r.media && r.media.id) === u.id)[0];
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
        const cards = going.map((r) => {
          const card = r.next_up ? nextUpCard(r) : continueCard(r, pick && pick.row === r ? pick : null);
          if (card._pickupBadge) pickCard = card;
          card._row = r; // day 18: what its Hide hides (onKey)
          return card;
        });
        undos.slice().sort((a, b) => a.pos - b.pos).forEach((u) => cards.splice(Math.min(Math.max(0, u.pos), cards.length), 0, this.hiddenTile(u)));
        rows.push({ id: "continue", title: "Continue watching", cards: cards });
      }
      if (watchlist.length) rows.push({ id: "mylist", title: "My List", cards: watchlist.map((t) => posterCard(entryFromTitle(t))) });
      const recent = lib.items.filter((it) => it.kind !== "audio" && it.files.length).slice(0, 30);
      if (recent.length) rows.push({ id: "new", title: "New in your library", cards: recent.map((it) => posterCard(entryFromLib(it), null, false)) });
      const series = lib.items.filter((it) => it.kind === "series" && it.files.length);
      if (series.length) rows.push({ id: "series", title: "Series", cards: series.map((it) => posterCard(entryFromLib(it), null, false)) });
      const films = lib.items.filter((it) => it.kind === "movie" && it.files.length);
      if (films.length) rows.push({ id: "films", title: "Films", cards: films.map((it) => posterCard(entryFromLib(it), null, false)) });
      if (recs && recs.for_you && recs.for_you.length) rows.push({ id: "foryou", title: recs.personalized ? "Recommended for you" : "Popular", cards: recs.for_you.map((t) => posterCard(entryFromTitle(t))) });
      if (recs && recs.explore && recs.explore.length) rows.push({ id: "explore", title: "Something different", cards: recs.explore.map((t) => posterCard(entryFromTitle(t))) });
      clear(this.rows);
      if (!rows.length) {
        this.rows.appendChild(h("section", { class: "row" }, h("h2", { text: "Nothing here yet" }),
          h("p", { class: "empty-row", text: "Add films and series from your phone or computer." })));
      }
      // Day 11 (U11-6): when the focused card is gone (a film's Continue card once it is finished), the same title's
      // card in another row (New in your library, Films) keeps the focus, not the first card on the page.
      let refocus = null, sameTitle = null;
      rows.forEach((r) => {
        const rail = h("div", { class: "rail" }, r.cards);
        const section = h("section", { class: "row", "data-group": "", "data-row": r.id },
          h("h2", { text: r.title }), // day 28: no card count beside a row's name
          makeRail(h("div", { class: "rail-viewport" }, rail), rail));
        this.rows.appendChild(section);
        r.cards.forEach((c) => {
          c._onfocus = () => this.preview(c._entry);
          if (keepEntry && r.id === keepRow && c._entry.name === keepEntry.name) refocus = c;
          else if (keepEntry && !sameTitle && sameItem(c._entry.lib, keepEntry.lib)) sameTitle = c;
        });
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
          if (Date.now() - pick.at >= CS.PICKUP_MAX_MS) return self.render(self.resumeRows, self.watchlist, self.recs || null);
          pickCard._pickupBadge.textContent = CS.pickupWords(pick, Date.now());
        }, 30000);
      }
      const first = this.rows.firstChild;
      if (first) { loadImages(first); if (first.nextSibling) loadImages(first.nextSibling); }
      if (screens.home.el.classList.contains("active") && !modal) {
        focus(refocus || (nav.current && this.el.contains(nav.current) && visible(nav.current) ? nav.current : null) || sameTitle ||
          this.rows.querySelector(".f") || focusTab(this.el, "home"));
      }
    },
    preview(entry) {
      clearTimeout(this.heroTimer);
      this.heroTimer = setTimeout(() => {
        const t = entry.title || {};
        this.hero.title.textContent = entry.name;
        const extra = [];
        if (entry.resume && entry.resume.display && entry.resume.display.subtitle) extra.push(CS.episodeText(entry.resume.display.subtitle));
        if (entry.nextUp && entry.nextUp.words) extra.push(entry.nextUp.words); // day 17: "Next: S2 E4 · Title"
        // Day 18 (item 1) said "Hold OK for more" here; day 28 round 2 (docs/UI.md) takes it off the hero: a hint on
        // every Continue card read as clutter. Held OK still opens the menu.
        const meta = metaEl(entry, extra);
        this.hero.meta.parentNode.replaceChild(meta, this.hero.meta);
        this.hero.meta = meta;
        // Day 17: a next-up card says where its episode is and how it gets here, in place of the show's description.
        // Day 28 round 3 (docs/UI.md): Home's hero is the art, the name and its facts; only a next-up card's note
        // (where its episode is) is said here. The synopsis is the title page's.
        this.hero.desc.textContent = entry.nextUp ? CS.nextUpNote(entry.nextUp) : "";
        const back = (entry.resume && entry.resume.display && entry.resume.display.backdrop) || t.backdrop;
        const bg = this.hero.bg;
        bg.classList.remove("show");
        clear(bg);
        if (back) {
          const pic = h("img", { alt: "" });
          pic.onload = () => bg.classList.add("show");
          pic.src = back;
          bg.appendChild(pic);
        }
      }, 180);
    },
  });

  // ---------- grids: films, series, my list ----------
  const GRID_WATCHING_MAX = 12; // day 39: two rows of six at most
  screen("grid", {
    show(p) {
      const titles = { films: "Films", series: "Series", mylist: "My List" };
      this.tab = p.tab;
      const page = h("div", { class: "grid-page" }, h("h1", { text: titles[p.tab] }));
      const viewport = h("div", { class: "grid-viewport" }, page);
      makePage(viewport, page, 160);
      this.page = page;
      fill(this.el, topbar(p.tab), viewport);
      focus(focusTab(this.el, p.tab));
      this.load();
    },
    resume() { /* keep the list and the focus */ },
    load() {
      const self = this;
      CS.task(function* () {
        yield loadLibrary().catch(() => null);
        let entries, watching = [];
        if (self.tab === "mylist") entries = (yield api("/api/entertainment/watchlist")).map(entryFromTitle);
        else {
          const kind = self.tab === "films" ? "movie" : "series";
          entries = lib.items.filter((it) => it.kind === kind && it.files.length).map(entryFromLib)
            .sort((a, b) => a.name.localeCompare(b.name));
          // Day 39 (docs/TV-FINDING-AND-PLAYER.md): the ones the person has been watching lead, newest first, so a show
          // they're in the middle of is the first card, not somewhere down an A–Z wall; the full A–Z follows, complete.
          watching = watchingLib(kind).slice(0, GRID_WATCHING_MAX).map(entryFromLib);
        }
        const grid = h("div", { class: "cards-grid", "data-group": "" });
        if (watching.length) {
          grid.appendChild(h("div", { class: "section-label", text: "You’ve been watching" }));
          watching.forEach((e) => grid.appendChild(posterCard(e, null, false)));
          grid.appendChild(h("div", { class: "section-label", text: self.tab === "films" ? "All films A–Z" : "All series A–Z" }));
        }
        entries.forEach((e) => grid.appendChild(posterCard(e, null, self.tab === "mylist")));
        self.page.appendChild(entries.length ? grid : h("p", { class: "grid-note", text: self.tab === "mylist"
          ? "Your list is empty." // day 28 round 2: the title page's My List button says how
          : "None in your library yet." }));
        loadImages(self.page);
      }).catch((e) => toast(e.message, true));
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
  function makeOsk(opts) {
    let page = "abc";
    const root = h("div", { class: "osk", "data-group": "" });
    function key(label, value, cls, run) {
      return f(h("div", { class: "key " + (cls || "") }, label), run || (() => opts.type(value)));
    }
    function render() {
      const keep = nav.current && root.contains(nav.current) ? Array.from(root.querySelectorAll(".key")).indexOf(nav.current) : -1;
      clear(root);
      OSK_PAGES[page].forEach((chars) => {
        const row = h("div", { class: "osk-row" });
        chars.split("").forEach((c) => row.appendChild(key(c, c)));
        root.appendChild(row);
      });
      root.appendChild(h("div", { class: "osk-row" },
        key(page === "ABC" ? "abc" : "ABC", null, "wide" + (page === "ABC" ? " on" : ""), () => { page = page === "ABC" ? "abc" : "ABC"; render(); }),
        key(page === "sym" ? "abc" : "123 #+=", null, "wide" + (page === "sym" ? " on" : ""), () => { page = page === "sym" ? "abc" : "sym"; render(); }),
        key("Space", " ", "wide"),
        key(icon("arrow-left"), null, "", () => opts.erase())));
      root.appendChild(h("div", { class: "osk-row" },
        key("Clear", null, "wide", () => opts.clearAll()),
        key("@", "@"), key(".", "."),
        key(opts.doneLabel ? opts.doneLabel() : "Done", null, "xwide osk-done", () => opts.done())));
      if (keep >= 0) {
        const keys = root.querySelectorAll(".key");
        focus(keys[Math.min(keep, keys.length - 1)]);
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
    return api("/api/auth/login", { method: "POST", json: { username: user, password: password }, noAuthRedirect: true }).then((s) => {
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
    csrf = "";
    username = "";
    forgetAccount();
    homeRow.clear(); // day 34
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
        const value = h("span", { class: "value" });
        const el = f(h("div", { class: "field" }, h("span", { class: "label", text: label }), value), () => {
          self.editing = id;
          self.paint();
          focus(self.osk.querySelector(".key"));
        });
        el._value = value;
        return el;
      };
      this.fields = { user: field("user", "Username"), password: field("password", "Password") };
      this.showBox = f(h("div", { class: "check" }, h("span", { class: "box" }), "Show password"), () => { self.showPassword = !self.showPassword; self.paint(); });
      this.rememberBox = f(h("div", { class: "check" }, h("span", { class: "box" }), "Sign in automatically on this TV"), () => { self.remember = !self.remember; self.paint(); });
      this.error = h("div", { class: "form-error" });
      this.submitBtn = f(h("div", { class: "btn primary" }, "Sign in"), () => self.submit());
      this.native = h("input", { class: "native-input", type: "text", autocomplete: "off", autocapitalize: "off", spellcheck: "false" });
      this.native.addEventListener("input", () => { self.values[self.editing] = self.native.value; self.paint(); });
      this.native.addEventListener("blur", () => { self.native.classList.remove("show"); focus(self.fields[self.editing]); });
      const nativeBtn = f(h("div", { class: "btn" }, "Use the TV’s keyboard"), () => {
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
      this.device = h("div", { class: "device-code hidden" });
      fill(this.el, this.native, h("div", { class: "signin-wrap" },
        h("div", { class: "signin-left", "data-group": "" },
          h("img", { class: "wordmark", src: "img/wordmark.svg", alt: "Clearstream" }),
          h("h1", { text: "Sign in" }),
          h("p", { text: "Use your Clearstream account." }), // day 28: the keyboard beside it needs no instructions
          this.fields.user, this.fields.password, this.showBox, this.rememberBox,
          h("div", { class: "t-actions" }, this.submitBtn, nativeBtn), this.error),
        // Day 21 (U21-7): the phone's way in (now with a QR code) under the keyboard. Under the form it made the column
        // taller than the screen: the wordmark and the code were both cut off at 1920x1080.
        h("div", { class: "signin-right" }, this.osk, this.device)));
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
        fill(el._value, id === "password" && !this.showPassword ? new Array(v.length + 1).join("•") : v,
          this.editing === id ? h("span", { class: "caret" }) : null);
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
        const busy = h("span", { class: "device-busy" });
        // Day 21 (U21-7): with a QR code of the link and its code, as Add a person has.
        const qr = qrImage(d.verification_uri_complete, "QR code: scan it with your phone to sign in");
        fill(self.device, qr, h("div", { class: "code-words" },
          h("span", { text: (qr ? "Or scan this with your phone’s camera, or open " : "Or sign in on your phone: open ") + (d.verification_uri || location.origin + "/#link") + " and enter" }),
          h("b", { text: d.user_code }), busy));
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
    kept() {
      try { return JSON.parse(lsGet("who", "null")); } catch (e) { return null; }
    },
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
    lib.gen += 1;
    lib.items = [];
    lib.byTitle = {};
    lib.byMedia = {};
    lib.loadedAt = 0;
    lib.loading = null;
    const home = screens.home;
    ["recs", "resumeRows", "watchlist", "nextUps", "undos", "pickedFor"].forEach((k) => { home[k] = null; });
    home.answeredAt = 0;
    clearInterval(home.pickTimer);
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
    return h("div", { class: "avatar pic", css: { background: "radial-gradient(circle at 30% 18%," + hsl(0, 95, 80) + "," + hsl(0, 85, 58) + " 50%," + hsl(35, 80, 40) + ")" } },
      icon("face" + p[0]));
  }
  function personTile(tile, onPick) {
    // Day 21 (U21-7): the name in its display form ("Sbx member", not "sbx-member"); tile.name stays the account's.
    const shown = tile.add ? "Add a person" : CS.personName(tile.name);
    const el = f(h("div", { class: "person" + (tile.add ? " add" : ""), "aria-label": shown },
      tile.add ? h("div", { class: "avatar" }, icon("plus")) : avatar(tile.name),
      h("div", { class: "person-name", text: shown })), onPick);
    el._tile = tile;
    return el;
  }
  screen("whos", {
    show(p) {
      this.row = h("div", { class: "whos-row", "data-group": "" });
      fill(this.el, h("div", { class: "whos-wrap" },
        h("img", { class: "wordmark", src: "img/wordmark.svg", alt: "Clearstream" }),
        h("h1", { text: "Who’s watching?" }), this.row));
      this.paint(p.tiles);
    },
    // Back from Add a person: the list again (a person removed from their phone meanwhile is gone).
    resume() {
      const self = this;
      who.people().catch(() => null).then((listed) => {
        // The desk's review: a person taken off this TV (or whose account went) leaves no picture behind for a name
        // made again later. Only from a list the NAS gave: an unanswered ask forgets nothing.
        if (listed) keepPics((listed || []).filter((p) => p && p.name).map((p) => String(p.name)).concat(username ? [username] : []));
        self.paint(CS.whoTiles(listed, username, (who.kept() || {}).user));
      });
    },
    paint(t) {
      const self = this;
      const tiles = t.tiles.map((tile) => personTile(tile, () => self.pick(tile)));
      fill(this.row, tiles, personTile({ add: true }, () => show("whosadd", {})));
      focus(tiles[t.focus] || this.row.firstChild);
    },
    pick(tile) {
      const self = this;
      if (this.picking) return;
      if (tile.current && username === tile.name) { watchAs(me); return; }
      if (tile.asks) { show("whoskey", { tile }); return; } // day 36: a grown-up's key first
      this.picking = true;
      switchTo(tile).then((s) => {
        self.picking = false;
        watchAs(s);
      }, (e) => {
        self.picking = false;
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
      this.value = h("span", { class: "value" });
      this.error = h("div", { class: "form-error", role: "status" });
      this.showBox = f(h("div", { class: "check" }, h("span", { class: "box" }), "Show what I type"), () => { self.reveal = !self.reveal; self.paint(); });
      this.osk = makeOsk({
        type: (c) => self.onType(c),
        erase: () => { self.key = self.key.slice(0, -1); self.paint(); },
        clearAll: () => { self.key = ""; self.paint(); },
        doneLabel: () => "Switch",
        done: () => self.submit(),
      });
      fill(this.el, h("div", { class: "signin-wrap" },
        h("div", { class: "signin-left", "data-group": "" },
          h("img", { class: "wordmark", src: "img/wordmark.svg", alt: "Clearstream" }),
          h("h1", { text: "Enter the " + this.keyWords + " to switch" }),
          h("p", { text: "Switching to " + CS.personName(p.tile.name) + " needs a grown-up." }),
          h("div", { class: "field editing" }, h("span", { class: "label", text: this.keyWords === "password" ? "Password" : "Password or PIN" }), this.value),
          this.showBox, h("div", { class: "t-actions" }, f(h("div", { class: "btn" }, "Cancel"), () => back())), this.error),
        h("div", { class: "signin-right" }, this.osk)));
      this.paint();
      focus(this.osk.querySelector(".key"));
    },
    paint() {
      fill(this.value, this.reveal ? this.key : new Array(this.key.length + 1).join("•"), h("span", { class: "caret" }));
      this.showBox.classList.toggle("on", this.reveal);
    },
    onType(c) {
      this.key += c;
      this.error.textContent = "";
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
      this.error.textContent = "";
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
      this.code = h("div", { class: "whos-code" });
      this.note = h("p", { class: "whos-note", role: "status" });
      const cancel = f(h("div", { class: "btn" }, "Cancel"), () => back());
      fill(this.el, h("div", { class: "whos-wrap add" },
        h("img", { class: "wordmark", src: "img/wordmark.svg", alt: "Clearstream" }),
        h("h1", { text: "Add a person" }),
        h("p", { class: "whos-lead", text: "Each person links this TV once, with their own phone." }),
        this.code, this.note, h("div", { class: "t-actions", "data-group": "" }, cancel)));
      focus(cancel);
      this.start("");
    },
    hide() { this.cancelled = true; },
    start(said) {
      const self = this;
      this.note.textContent = said;
      fill(this.code, h("span", { text: "Getting a code…" }));
      api("/api/auth/device/start", { method: "POST", json: { client: "Clearstream TV (" + platform + ")" }, noAuthRedirect: true }).then((d) => {
        if (self.cancelled) return null;
        // Day 21 (U21-7): a QR code of the link with its code, so their phone's camera opens it; the address and the code
        // stay beside it for a phone that can't scan.
        const qr = qrImage(d.verification_uri_complete, "QR code: scan it with their phone to link this TV");
        fill(self.code, qr, h("div", { class: "code-words" },
          h("span", { text: (qr ? "Scan this with their phone’s camera, or open " : "On their phone, open ") + (d.verification_uri || location.origin + "/#link") + " and enter" }),
          h("b", { text: d.user_code })));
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
        if (!self.cancelled) fill(self.code, h("span", { text: e.status === 0 ? e.message : "This TV couldn’t get a code just now. Press Cancel and try again." }));
      });
    },
  });

  // A film plays for hours without a key: the player counts as use, so its end doesn't ask again.
  setInterval(() => { if (player.active) who.touch(); }, 60000);
  // The TV comes back to the front (webOS and Tizen keep the app when the TV is off): ask then, not at the next key.
  function whoBack() { if (!(document.hidden || document.webkitHidden) && who.due()) askWho(); }
  document.addEventListener("visibilitychange", whoBack);
  document.addEventListener("webkitvisibilitychange", whoBack);

  // ---------- search ----------
  screen("search", {
    show() {
      const self = this;
      this.query = "";
      this.box = h("div", { class: "search-box" });
      this.results = h("div", { class: "grid-page" });
      const right = h("div", { class: "search-right" }, this.results);
      makePage(right, this.results, 120);
      this.osk = makeOsk({
        type: (c) => self.set(self.query + c),
        erase: () => self.set(self.query.slice(0, -1)),
        clearAll: () => self.set(""),
        doneLabel: () => "Results",
        done: () => { const first = self.results.querySelector(".f"); if (first) focus(first); },
      });
      fill(this.el, topbar("search"), h("div", { class: "search-left" }, this.box, this.osk), right);
      this.set("");
      focus(this.osk.querySelector(".key"));
      loadLibrary().catch(() => null);
    },
    resume() {},
    onType(c) { this.set(this.query + c); },
    onKey(action) {
      if (action === "back" && this.query && this.osk.contains(nav.current)) { this.set(this.query.slice(0, -1)); return true; }
      return false;
    },
    set(q) {
      this.query = q;
      fill(this.box, q ? q : h("span", { class: "placeholder", text: "Search films and series" }), h("span", { class: "caret" }));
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
      clear(this.results);
      this.results._y = 0;
      this.results.style.transform = "";
      const grid = h("div", { class: "cards-grid", "data-group": "" });
      const section = (label, entries) => {
        if (!entries || !entries.length) return;
        grid.appendChild(h("div", { class: "section-label", text: label }));
        entries.forEach((e) => grid.appendChild(posterCard(e)));
      };
      section("You’ve been watching", groups.watching); // day 39
      if (groups.recent) section(recentLabel, groups.recent);
      if (groups.fixed) grid.appendChild(h("div", { class: "section-label fixed", text: groups.fixed }));
      section("In your library", groups.local);
      section("Still downloading", groups.coming); // day 26: your own plays now (title page), not only once finished
      section("Not downloaded yet: Get & play on its page", (groups.more || []).slice(0, 30)); // day 27
      if (!grid.firstChild) grid.appendChild(h("div", { class: "section-label", text: pending ? "Searching…" : "No matches. Try fewer letters." }));
      this.results.appendChild(grid);
      loadImages(this.results);
      if (keepFocus) focus(this.osk.querySelector(".key"));
    },
  });

  // ---------- title page ----------
  function openTitle(entry) {
    show("title", { entry });
  }
  // Day 27 (clearstream-nas/docs/GET-AND-PLAY.md "Day 27: Get & play on the TV"): the phone's rights question before a
  // title's first Get & play, asked once per account on this TV (the web keeps its answer per account and device).
  function getPlay(page, target) {
    const key = "rights:" + username;
    if (lsGet(key)) return page.get(target);
    openModal("Before your first new title", "Titles that aren’t in your library yet are fetched from the sources you connected when you press Get & play. Only play what you have the right to download. You won’t be asked again on this TV.",
      [{ label: "I have the right: Get & play", primary: true, run: () => { lsSet(key, 1); page.get(target); } }, { label: "Cancel", run: () => {} }]);
  }
  // `catalog`: the show's listed episodes (the title page's inventory), for CS.showTarget. Day 10 (U10-4): a show's
  // file is the episode its Play offers, as on the web; null when that episode isn't on this NAS.
  // Day 26 (P0, the owner's Hisense; clearstream-nas/docs/DOWNLOADS.md "Day 26: the TV plays a download"): a title whose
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
    const w = CS.waitingTarget(CS.showTarget(group.files, catalog), catalog, group.files, display, group.resume); // day 17 apps 2
    return (w && (w.file || (w.instead && w.instead.file))) || null;
  }
  // Where the player starts this file without a startAt: the newer of the server's point and this TV's unsent one
  // (P.open's rule: CS.pickProgress, then CS.resumePoint). `spot`: the saved point itself, which the button names
  // (day 11, U11-5: the web's number; the player starts a few seconds before it).
  function savedPoint(mediaId, server) {
    let local = null;
    try { local = JSON.parse(lsGet("resume:" + username + ":" + mediaId, "null")); } catch (e) { local = null; }
    const progress = CS.pickProgress(server, local, Date.now()).progress;
    return { at: CS.resumePoint(progress, progress && progress.duration), spot: (progress && progress.position) || 0 };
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
      this.stop(); // day 27: another title's Get & play wait ends here
      this.render();
      this.refresh();
    },
    resume() { this.refresh(true); },
    // Day 27: Get & play waits on this page, the wait's words in its note and Cancel as its one button; Back cancels too
    // (CS.letGo: the copy this press started is cancelled, or kept paused when some of it is on the NAS) and stays here,
    // Get & play focused again. Its opening in, the player opens over this page, on the file still downloading.
    get(target) {
      const self = this, entry = this.entry, t = entry.title;
      this.stop();
      // alive(): this press, on this page, for this person (a sign-out or another person ends it).
      const who = username, o = this.gp = { api, title: t, target, alive: () => self.gp === o && username === who,
        say: (words) => { self.said = words; if (self.gp === o) self.note.textContent = words; } };
      this.render();
      CS.getPlayRun(o).then((media) => {
        if (self.gp !== o) return;
        self.gp = null;
        if (media) self.said = "";
        self.render(); // before the player, which takes the focus
        if (media) player.open({ media, display: { title: t.title, kind: t.kind } });
      }, (e) => { if (self.gp === o) { self.gp = null; self.said = e.message; self.render(); } });
    },
    stop() { CS.letGo(this.gp); this.gp = null; this.said = ""; },
    onKey(action) {
      if (action !== "back" || !this.gp) return false;
      this.stop();
      this.render();
      return true;
    },
    refresh(quiet) {
      const self = this, entry = this.entry, t = entry.title;
      CS.task(function* () {
        yield loadLibrary(quiet).catch(() => null);
        if (t && lib.byTitle[t.id]) entry.lib = lib.byTitle[t.id];
        else if (entry.lib && entry.lib.key) entry.lib = lib.items.filter((it) => it.key === entry.lib.key)[0] || entry.lib;
        const jobs = [];
        let refused = ""; // day 36: a restricted person's refusal ("This one is rated R. Ask a grown-up…"), said as the server did
        if (t && t.id) jobs.push(api("/api/entertainment/title/" + t.kind + "/" + t.id).catch((e) => { if (e.status === 403) refused = e.message; return null; }));
        else jobs.push(Promise.resolve(null));
        if (t && t.kind === "series" && entry.lib) jobs.push(api("/api/library/series/" + t.id + "/episodes").catch(() => null));
        else jobs.push(Promise.resolve(null));
        jobs.push(api("/api/entertainment/watchlist").catch(() => []));
        // Day 9 follow-up (U9-9): the saved point of the file Play opens, as the player reads it (the server's, or this
        // TV's newer unsent one). The library list can be a minute old, and has no unsent point: the title offered
        // "Play" at 0:00 while Continue watching said "2 min left".
        // Asked alongside the rest with the inventory this page has (none on a fresh open: the files on disk stand
        // in), and asked again below when the show's own list picks another file (R10-1).
        const chosen = bestFile(entry.lib, self.inventory && self.inventory.episodes);
        jobs.push(chosen ? api("/api/playback/" + chosen.media.id).catch(() => null) : Promise.resolve(null));
        const r = yield Promise.all(jobs);
        if (self.entry !== entry) return;
        if (refused) { self.said = refused; toast(refused, true); }
        const inventory = r[1] && Object.assign({}, r[1], { episodes: (r[1].episodes || []).map((e) =>
          Object.assign({}, e, { title: CS.decodeEntities(e.title), overview: CS.decodeEntities(e.overview) })) });
        // Day 15 (D14-9): the next episode isn't on this TV's list of files: ask the server where it is (/display's
        // `next_status` for the file watched to the end), as Android does. Within /display's own 2.5 s bound.
        const target = entry.lib && entry.lib.kind === "series" ? CS.showTarget(entry.lib.files, inventory && inventory.episodes) : null;
        let display = null;
        // Day 17 apps 2 (docs/PLAY-NOW.md "Day 17: apps 2"): the library's resume already names that episode with the
        // server's word (`up_next`, CS.upNextStatus): no /display.
        // Day 18: not for the first episode Start over offers while the next one hasn't aired (target.upcoming).
        if (target && !target.file && target.after && !target.upcoming && !CS.upNextStatus(target, entry.lib.resume)) {
          display = yield api("/api/media/" + target.after.media.id + "/display").catch(() => null);
          if (self.entry !== entry) return;
        }
        const file = mainFile(entry.lib, inventory && inventory.episodes, display);
        let saved = r[3];
        if (file && (!chosen || chosen.media.id !== file.media.id)) {
          saved = yield api("/api/playback/" + file.media.id).catch(() => null);
          if (self.entry !== entry) return;
        }
        self.point = file && saved ? Object.assign({ media: file.media.id }, savedPoint(file.media.id, saved)) : null;
        if (r[0]) entry.title = cleanTitle(r[0]);
        self.inventory = inventory;
        self.afterLast = display; // D14-9
        self.saved = (r[2] || []).some((w) => entry.title && w.id === entry.title.id);
        self.ready = true;
        self.render();
        if (self.queued) { // OK was pressed on Play while it waited: act on what Play is now
          self.queued = false;
          if (self.primary) self.primary();
        }
        if (file && !quiet) {
          // Read the start of the file into the server's memory before Play (as the web app does).
          api("/api/media/" + file.media.id + "/warm", { method: "POST" }).catch(() => {});
          api("/api/media/" + file.media.id + "/health").then((hres) => {
            if (self.entry !== entry || !hres || ["bad", "unreadable", "warning"].indexOf(hres.status) < 0) return;
            const msg = (hres.issues || []).map((i) => i.message).filter(Boolean)[0] || "The library check found a problem with this copy.";
            self.note.className = "t-note " + (hres.status === "warning" ? "warn" : "bad");
            self.note.textContent = "Library health: " + msg;
          }).catch(() => {});
        }
      }).catch((e) => {
        toast(e.message, true);
        if (self.entry === entry && !self.ready) { self.ready = true; self.queued = false; self.render(); }
      });
    },
    render() {
      const self = this, entry = this.entry, t = entry.title || {}, group = entry.lib;
      const keepIndex = nav.current && this.el.contains(nav.current) ? focusables(this.el).indexOf(nav.current) : -1;
      const backdrop = h("div", { class: "backdrop" });
      if (t.backdrop) {
        const pic = h("img", { alt: "" });
        pic.onload = () => backdrop.classList.add("show");
        pic.src = t.backdrop.replace("/background/medium/", "/background/large/");
        pic.onerror = () => { pic.onerror = null; pic.src = t.backdrop; };
        backdrop.appendChild(pic);
      }
      const page = h("div", { class: "title-page" });
      const viewport = h("div", { class: "title-viewport" }, page);
      makePage(viewport, page, 120);
      const actions = h("div", { class: "t-actions", "data-group": "" });
      const catalog = this.inventory && this.inventory.episodes;
      const target = group && group.kind === "series" ? CS.showTarget(playable(group), catalog) : null;
      // D14-9: the next episode not on this TV's list, by the server's word (CS.waitingTarget); null when it is.
      const waiting = group && group.files.length ? CS.waitingTarget(target, catalog, group.files, this.afterLast, group.resume) : null;
      const file = mainFile(group, catalog, this.afterLast);
      const instead = waiting && !waiting.file && waiting.instead; // missing: Play offers the next one on the NAS
      const ahead = CS.airsNext(target, waiting); // day 18: the next episode hasn't aired
      this.note = h("div", { class: "t-note" });
      this.primary = null;
      // Day 27: not on this NAS, Get & play (a show from its first episode); `ep` the episode, or null for a film.
      const getBtn = (ep) => f(h("div", { class: "btn primary" }, icon("play"), "Get & play", ep ? h("span", { class: "sub", text: CS.episodeShort(ep) }) : null),
        this.primary = () => getPlay(self, ep));
      const first = !group && t.kind === "series" && (t.episodes || []).filter((e) => e.season > 0).sort((a, b) => a.season - b.season || a.episode - b.episode)[0];
      if (this.gp) {
        actions.appendChild(f(h("div", { class: "btn primary" }, "Cancel"), this.primary = () => { self.stop(); self.render(); }));
      } else if (!this.ready && (file || target || !group)) {
        // R10-1: which episode Play opens, and from where, waits for the show's own list and saved point (1-2 s).
        // A press meanwhile is kept and acted on when they arrive; nothing plays from a guess. Review: nor downloads: a
        // title not on the NAS (no group) drops it, so a button reading Play never starts a Get & play.
        actions.appendChild(f(h("div", { class: "btn primary pending" }, icon("play"), "Play", h("span", { class: "sub", text: "Loading…" })),
          () => { self.queued = !!group; }));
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
        const resumeAt = !startFile ? 0 : own ? this.point.at : CS.resumePoint({ position: startFile.position, duration: startFile.duration }, startFile.duration);
        const spot = resumeAt ? (own ? this.point.spot : startFile.position) : 0;
        const how = !startFile ? startLabel + " isn’t in your library yet. Download it from Clearstream on your phone or computer."
          : resumeAt ? "Resume plays " + startLabel + " from " + CS.fmtTime(spot) + "." : "Start over plays the show again from " + startLabel + ".";
        this.primary = () => toast(words.said);
        const main = h("div", { class: "btn primary disabled", "data-primary": "upcoming", "aria-disabled": "true" }, words.label);
        actions.appendChild(f(main, this.primary));
        if (start) {
          actions.appendChild(f(h("div", { class: "btn", "data-row": "start-over" }, icon(resumeAt ? "play" : "refresh"), resumeAt ? "Resume" : "Start over",
            resumeAt ? h("span", { class: "sub", text: startLabel }) : null),
            () => (startFile ? player.open(Object.assign({ media: startFile.media, group }, resumeAt ? {} : { startAt: 0 })) : toast(how))));
        }
        this.note.textContent = words.said + (start ? " " + how : "");
      } else if (!file && target) {
        // Day 10 (U10-4): the episode after the one watched last isn't on this NAS.
        // Day 15 (D14-9): the server's word decides the words: on its way (with how far), not aired, or not here.
        // Day 27: not here is the web sheet's Get & play of that episode; on its way or not aired, the button plays nothing.
        const heading = CS.episodeShort(target);
        const how = CS.waitingWords(waiting) || heading + " isn’t in your library yet. " + CS.GET_WAIT;
        const state = waiting && waiting.state;
        const sub = state === "downloading" ? "downloading" + (typeof waiting.progress === "number" && waiting.progress > 0 && waiting.progress < 1 ? " · " + Math.floor(waiting.progress * 100) + " %" : "")
          : state === "upcoming" ? "not aired yet" : null;
        this.primary = () => toast(how);
        actions.appendChild(sub ? f(h("div", { class: "btn primary" }, "Next: " + heading, h("span", { class: "sub", text: sub })),
          this.primary) : getBtn(target));
        this.note.textContent = how;
      } else if (file) {
        // The player's own rule (CS.resumePoint) decides Resume or Play; it starts a few seconds before the saved
        // point. Day 11 (U11-5): the button names the saved point, in the web sheet's form ("Resume S2 E2 · 0:54").
        // It named the start ("S2 · E2 · from 0:51"), so the web and the TV gave the same spot two numbers.
        const own = this.point && this.point.media === file.media.id;
        const resumeAt = own ? this.point.at : CS.resumePoint({ position: file.position, duration: file.duration }, file.duration);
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
        actions.appendChild(f(h("div", { class: "btn primary" }, icon("play"), resumeAt ? "Resume" : "Play",
          sub ? h("span", { class: "sub", text: sub }) : null),
          this.primary = () => player.open({ media: file.media, group })));
        if (resumeAt) actions.appendChild(f(h("div", { class: "btn" }, icon("refresh"), "Start over"), () => player.open({ media: file.media, group, startAt: 0 })));
        if (group.kind !== "series" && group.files.length > 1) {
          actions.appendChild(f(h("div", { class: "btn" }, "Versions", h("span", { class: "sub", text: String(group.files.length) })), () => self.versions()));
        }
      } else if (!group && t.id && (t.kind !== "series" || first)) {
        actions.appendChild(getBtn(first || null));
        this.note.textContent = "Not in your library yet. " + CS.GET_WAIT;
      } else {
        // Day 9 follow-up (U9-5): a library title still downloading said "Not in your library yet" under its own
        // "In your library" pill.
        // Day 26: not "Downloading … now": the download may be paused or stuck (another account's, whose state isn't said).
        // Day 27: a show not on the NAS whose catalog lists no episodes has nothing Get & play could ask for.
        this.note.textContent = libState(entry) === "downloading" ? "Its download hasn’t finished yet. It plays on this TV once it has."
          : t.id ? "Not in your library yet." : "This title has no playable file.";
      }
      if (this.said) this.note.textContent = this.said; // day 27: Get & play's words, while it waits and after it stopped
      if (t.id) {
        actions.appendChild(f(h("div", { class: "btn" }, icon(this.saved ? "check" : "plus"), this.saved ? "On My List" : "My List"), () => self.toggleList()));
      }
      const head = h("div", { class: "t-head" },
        h("h1", { text: entry.name || t.title }),
        // Day 12 (U12-5): the web's count, specials named apart ("6 episodes + 1 special"), not the files.
        metaEl({ title: t, lib: group, year: entry.year || t.year }, group ? [group.kind === "series" ? CS.episodeCount(CS.libraryEpisodes(group.files, this.inventory)) : ""].filter(Boolean) : [], ratedOf(t)),
        t.description ? h("p", { class: "desc", text: t.description }) : null,
        actions, this.note,
        t.cast && t.cast.length ? h("div", { class: "t-people", text: "With " + t.cast.slice(0, 4).join(", ") + (t.directors && t.directors.length ? " · Directed by " + t.directors.join(", ") : "") }) : null);
      page.appendChild(head);
      if (group && group.kind === "series") this.renderEpisodes(page, group, ahead || instead || target); // D15-6: the button's episode (day 18: the one that airs)
      fill(this.el, backdrop, h("div", { class: "shade" }), viewport);
      const items = focusables(this.el);
      focus(items[keepIndex >= 0 ? Math.min(keepIndex, items.length - 1) : 0] || null);
    },
    renderEpisodes(page, group, main) {
      const self = this;
      const local = CS.sortedEpisodes(group.files);
      const meta = (this.inventory && this.inventory.episodes) || [];
      const seasons = {};
      local.forEach((e) => { seasons[e.season] = true; });
      meta.forEach((e) => { if (e.season > 0) seasons[e.season] = true; });
      const list = Object.keys(seasons).map(Number).sort((a, b) => a - b);
      if (!list.length) return;
      // The season Play's episode is in (day 10). Day 16 (D15-6): of the episode the main button is about (`main`: S1 E4
      // on its way, or S2 E1 that plays instead of a missing S1 E4), on every draw until a chip is picked. The season
      // stuck at the first draw's, made before the show's own list came: from the files alone, S1 E3's next is S2 E1.
      this.season = CS.openingSeason(list, main, this.picked);
      const chips = h("div", { class: "seasons", "data-group": "" });
      list.forEach((s) => {
        const have = local.filter((e) => e.season === s).length;
        // Day 28 round 2: one line each (8 seasons wrapped "Season / 1"); a season with nothing here is dimmed, not
        // "· none here"; past 8 seasons a chip is "S9".
        const chip = f(h("div", { class: "chip" + (s === self.season ? " current" : "") + (have ? "" : " none") }, (list.length > 8 ? "S" : "Season ") + s), () => {
          self.season = s;
          self.picked = s;
          self.render();
          focus(self.el.querySelector(".chip.current"));
        });
        chips.appendChild(chip);
      });
      page.appendChild(chips);
      const rail = h("div", { class: "rail" });
      const byNumber = {};
      meta.filter((e) => e.season === this.season).forEach((e) => { byNumber[e.episode] = e; });
      local.filter((e) => e.season === this.season).forEach((e) => {
        byNumber[e.episode] = Object.assign({}, byNumber[e.episode] || { season: e.season, episode: e.episode, title: "" }, { local: e.file });
      });
      Object.keys(byNumber).map(Number).sort((a, b) => a - b).forEach((n) => {
        const e = byNumber[n];
        const fileHere = e.local || null;
        const thumb = h("div", { class: "thumb" }, h("span", { class: "num", text: "E" + n }));
        if (fileHere) {
          thumb.insertBefore(img("/api/media/" + fileHere.media.id + "/thumbnail?v=" + encodeURIComponent(fileHere.media.mtime), ""), thumb.firstChild);
          if (fileHere.position > 5 && fileHere.duration) {
            thumb.appendChild(h("div", { class: "progress" }, h("i", { css: { width: Math.min(100, 100 * fileHere.position / fileHere.duration) + "%" } })));
          }
        }
        const released = e.released ? new Date(e.released) : null;
        const sub = fileHere ? (e.overview || (fileHere.duration ? CS.fmtTime(fileHere.duration) : ""))
          : released && released > new Date() ? "Coming " + released.toDateString().slice(4) : "Not downloaded";
        const card = h("div", { class: "ep" + (fileHere ? "" : " missing") }, thumb,
          h("div", { class: "body" }, h("b", { text: n + ". " + (e.title || "Episode " + n) }), h("span", { text: sub })));
        // Day 27: an episode not here is its Get & play; one not aired yet says so.
        rail.appendChild(f(card, fileHere ? () => { self.stop(); player.open({ media: fileHere.media, group }); }
          : released && released > new Date() ? () => toast(sub + ".") : () => getPlay(self, { season: e.season, episode: n })));
      });
      page.appendChild(h("div", { class: "row ep-rail", "data-group": "" }, makeRail(h("div", { class: "rail-viewport" }, rail), rail)));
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
          legacy.queryUsageAndQuota((usage, quota) => resolve({ quota: quota, usage: usage, source: "webkitTemporaryStorage" }), () => resolve(null));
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
      times, status, buttons, playBtn, audioBtn, subsBtn, qualityBtn, nextBtn, centerIcon, spinner, noteEl, upnext, menuEl, endEl, ratingEl;
    let s = null; // the current playback
    let osdTimer = null, peekTimer = null, statusTimer = null, ratingTimer = null;
    let statusShown = { text: "", at: 0 }; // what the corner shows, and when it was written (renderStatus)
    const STATUS_EVERY_MS = 1000;
    const RATING_CARD_MS = 4000, RATING_AGAIN_MS = 30 * 60000; // day 36
    const acc = new CS.SeekAccumulator({
      onCommit: (t) => seekTo(t),
      onChange: () => renderBar(),
      holdFor: () => startHold(), // day 12: the start limit (startHold)
    });

    const CAP_ICONS = { "Audio": "music", "Subtitles": "subtitles", "Quality": "settings", "Start over": "refresh" };
    function build() {
      el = screens.player.el;
      video = h("video", { preload: "auto" });
      subsEl = h("div", { class: "subs" });
      titleEl = h("h1");
      subEl = h("div", { class: "sub" });
      osdTop = h("div", { class: "osd-top" }, titleEl, subEl);
      cachedEl = h("div");
      playedEl = h("div", { class: "played" });
      knob = h("div", { class: "knob" });
      targetEl = h("div", { class: "target hidden" });
      bubble = h("div", { class: "scrub-bubble hidden" });
      track = h("div", { class: "track" }, cachedEl, playedEl);
      // Day 9 follow-up (U9-8, a day-8 finding): the four OSD controls drawn as icons alone say what they are.
      scrub = f(h("div", { class: "scrub", "aria-label": "Playback position" }, track, knob, targetEl, bubble), () => {
        if (acc.target != null) acc.commit();
        else togglePlay();
      });
      scrub._move = (dir) => {
        if (dir === "left" || dir === "right") {
          acc.nudge(dir === "left" ? -1 : 1, now(), total(), P.repeat);
          return true;
        }
        return false;
      };
      times = h("div", { class: "times" });
      playBtn = f(h("div", { class: "osd-btn", "aria-label": "Pause" }, icon("pause")), togglePlay);
      const back10 = f(h("div", { class: "osd-btn", "aria-label": "Back 10 seconds" }, icon("back-10")), () => acc.nudge(-1, now(), total(), false));
      const fwd10 = f(h("div", { class: "osd-btn", "aria-label": "Forward 10 seconds" }, icon("fwd-10")), () => acc.nudge(1, now(), total(), false));
      // Day 39 (docs/TV-FINDING-AND-PLAYER.md, the owner on the projector: "the bottom gets very crowded"): Start over,
      // Audio, Subtitles and Quality are round icons whose name shows under the one with the focus (`.cap`, drawn
      // out of the row so nothing moves); Next episode keeps its words, last on the right.
      const capBtn = (cls, name, run) => f(h("div", { class: "osd-btn round" + cls, "aria-label": name }, icon(CAP_ICONS[name]), h("span", { class: "cap", text: name })), run);
      audioBtn = capBtn(" hidden", "Audio", () => openMenu("audio"));
      subsBtn = capBtn(" hidden", "Subtitles", () => openMenu("subs"));
      qualityBtn = capBtn(" hidden", "Quality", () => openMenu("quality")); // day 9
      const restartBtn = capBtn("", "Start over", () => seekTo(0));
      nextBtn = f(h("div", { class: "osd-btn next hidden" }, icon("skip-next"), h("span", { text: "Next episode" })), () => playNext());
      // Day 39: the download's words ("0:48 ahead on this TV") sit beside the clock, above the bar, not in the row.
      status = h("div", { class: "osd-status" });
      buttons = h("div", { class: "osd-buttons", "data-group": "", "data-along": "" }, playBtn, back10, fwd10, restartBtn, h("div", { class: "osd-gap" }),
        audioBtn, subsBtn, qualityBtn, nextBtn);
      osdBottom = h("div", { class: "osd-bottom" }, scrub, h("div", { class: "osd-meta" }, status, times), buttons);
      centerIcon = h("div", { class: "center-icon" }, icon("play"));
      spinner = h("div", { class: "spinner hidden" });
      ratingEl = h("div", { class: "rating-card hidden" }); // day 36: before the note (tv.css moves the note under it)
      noteEl = h("div", { class: "player-note hidden" });
      upnext = h("div", { class: "upnext hidden" });
      endEl = h("div", { class: "end-card hidden" }); // day 12: the end of a film (endCard)
      menuEl = h("div", { class: "menu hidden", "data-group": "" });
      fill(el, video, subsEl, osdTop, osdBottom, centerIcon, spinner, ratingEl, noteEl, upnext, endEl, menuEl);
      ["timeupdate", "seeked"].forEach((ev) => video.addEventListener(ev, () => { if (s) onTime(); }));
      video.addEventListener("playing", () => { if (s) onPlaying(); });
      video.addEventListener("waiting", () => { if (s) { spinner.classList.remove("hidden"); encoderDue(); } });
      // The viewer's pause ends the spinner (U6-1 sandbox run: a "waiting" just before the pause kept it turning over a
      // paused film with 2:36 held, as if stuck); a Play that finds no data says "waiting" again.
      // Day 7: a pause from outside the app (a webOS overlay, media keys) while the film plays is the viewer's too.
      video.addEventListener("pause", () => {
        if (!s) return;
        if (!s.pausedAt) s.pausedAt = Date.now(); // day 36: ratingDue
        if (CS.outsidePause({ own: s.ownPause, started: s.started, ended: video.ended, error: video.error })) s.viewerPaused = true;
        s.ownPause = false;
        if (s.viewerPaused) spinner.classList.add("hidden");
        paintPlay(); save(true); showOsd();
      });
      // The app plays only when the viewer hasn't paused (load, playIt), so a "play" with the pause kept is the system
      // resuming the element (after its overlay): the viewer's pause is over too.
      // A "play" also ends the app's own pause: a load right after it cancels the queued "pause" event (the media load
      // algorithm drops the element's queued events; Chrome probe, PLAY-NOW.md "Day 7: apps"), so `ownPause` can't
      // wait for that event to clear.
      video.addEventListener("play", () => { if (s) { s.viewerPaused = false; s.ownPause = false; paintPlay(); } });
      video.addEventListener("ended", () => { if (s) onEnded(); });
      video.addEventListener("error", () => { if (s && !s.hls) nativeError(); });
      // The playing heartbeat, and the TV's own player's or a stored film's way to hear it was stopped (day 3).
      const beat = CS.sessionBeat({
        session: () => (s && s.started ? s.session : null),
        playing: () => CS.playingNow(video),
        fetch: (url) => fetch(url, { credentials: "same-origin" }),
        onStopped: () => restartStopped(now()),
        onEnded: () => encoderEnded(null), // its encoder stopped (day 6): what is held plays first
        onAudio: (value) => { if (s) { s.sound = value; soundDue(); } }, // native VOD says the sound only here
      });
      setInterval(beat, CS.BEAT_MS);
      setInterval(linkWatch, 1000); // day 9: a slow link's words and the step down (linkWatch)
      // Day 10: leaving the app with the film paused parks its session (parkLeft); a pause while away parks it then.
      document.addEventListener("visibilitychange", visibility);
      document.addEventListener("webkitvisibilitychange", visibility); // older webOS and Tizen browsers
      video.addEventListener("pause", () => { if (s && pageHidden()) parkLeft(); });
      video.addEventListener("play", () => { if (s) loadBack(); });
      video.addEventListener("play", () => { if (s) replayDue(); }); // day 11: Replay is the film's 0:00
      // Day 12: a play, a seek or a new load takes the end card away, and the play button says Play or Pause again.
      ["play", "seeking", "emptied"].forEach((ev) => video.addEventListener(ev, () => { if (s) { endGone(); paintPlay(); } }));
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
    function pageHidden() { return !!(document.hidden || document.webkitHidden); }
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
    function visibility() {
      if (!s) return;
      if (pageHidden()) return parkLeft();
      s.parkedFor = null; // the next leave parks it again
      backAt = Date.now();
      loadBack();
    }

    // ----- helpers
    const total = () => (s && (s.info.duration || (s.progress && s.progress.duration))) || (video && isFinite(video.duration) ? video.duration : 0);
    // Where the film is. Day 12 (U12-1): until this load has reached its start (positionReady), where it starts
    // (loadStart): the element's 0:00 before hls.js gets there is no place in the film. A reconnect or a stop in that
    // window started the film again at 0:00 (recover(now()), restartStopped(now())), and a key moved from 0:00.
    const now = () => (s ? (s.positionReady ? s.offset + (video.currentTime || 0) : s.loadStart) : 0);
    function note(text) {
      if (!text) { noteEl.classList.add("hidden"); return; }
      noteEl.textContent = text;
      noteEl.classList.remove("hidden");
    }
    function paintPlay() {
      // Day 12: at a real end of this load, Play is Replay (replaying), and says so: "Watch again".
      const again = !!s && video.paused && replaying();
      fill(playBtn, icon(again ? "refresh" : video.paused ? "play" : "pause"));
      playBtn.setAttribute("aria-label", again ? "Watch again" : video.paused ? "Play" : "Pause");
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
    function pauseIt() { if (s) s.viewerPaused = true; video.pause(); flash("pause"); }
    // The app's own pause (a load, the damage card, the download limit): not the viewer's (CS.outsidePause).
    function pauseOwn() {
      if (s && !video.paused) s.ownPause = true;
      try { video.pause(); } catch (e) { /* detached */ }
    }
    function togglePlay() {
      if (video.paused) playIt(); else pauseIt();
    }
    function osdOn() { return el.classList.contains("osd-on"); }
    function showOsd(focusEl) {
      el.classList.add("osd-on");
      el.classList.remove("osd-peek");
      // The scrubber has the focus by default, so ◀/▶ always seek; ▼ reaches the buttons.
      if (!menuOpen() && (focusEl || !nav.current || !el.contains(nav.current) || upnext.contains(nav.current))) focus(focusEl || scrub);
      armOsd();
      renderStatus(true);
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
      const pos = Math.min(s && !s.positionReady ? s.loadStart : now(), d);
      playedEl.style.width = (100 * pos / d) + "%";
      knob.style.left = (1728 * pos / d) + "px";
      clear(cachedEl);
      if (s && s.feed) {
        s.feed.ranges().forEach((r) => {
          cachedEl.appendChild(h("div", { class: "cached", css: { left: (100 * r[0] / d) + "%", width: (100 * (r[1] - r[0]) / d) + "%" } }));
        });
      }
      times.textContent = CS.fmtTime(pos) + " / " + CS.fmtTime(d);
      if (acc.target != null) {
        const x = 1728 * acc.target / d;
        targetEl.style.left = x + "px";
        targetEl.classList.remove("hidden");
        bubble.style.left = Math.max(150, Math.min(1728 - 150, x)) + "px";
        const instant = s && s.feed && s.feed.has(acc.target);
        fill(bubble, CS.fmtTime(acc.target), h("span", { class: instant ? "instant" : "", text: instant ? "On this TV · instant" : (acc.target > pos ? "+" : "−") + CS.fmtTime(Math.abs(acc.target - pos)) }));
        bubble.classList.remove("hidden");
        peek();
      } else {
        targetEl.classList.add("hidden");
        bubble.classList.add("hidden");
      }
    }
    // Day 7 (user team U7-6): only what a family member reads. The size, "storage full, memory only" and the engine
    // ("275 MB · hls.js + greedy cache") were ours; the engine stays in Settings' "Last start", the feed's numbers in
    // window.__csTv. Without a download ahead the corner is empty.
    // Day 19, apps 2 (U19-9): the feed's onChange comes ~20 times a second while it downloads, and "0:06 ahead on this
    // TV" raced under the buttons. The words are written only when they change, and at most once a second
    // (STATUS_EVERY_MS; the 1 s refresh brings the last ones); `atOnce`: the OSD just came up, write them now.
    function renderStatus(atOnce) {
      if (!s) return;
      const feed = s.feed;
      const whole = s.episode ? "Whole episode on this TV" : "Whole film on this TV"; // day 9 follow-up (U9-8)
      const text = feed ? (feed.complete ? whole : CS.fmtTime(feed.aheadOf(now())) + " ahead on this TV") : "";
      if (text === statusShown.text || (!atOnce && Date.now() - statusShown.at < STATUS_EVERY_MS)) return;
      statusShown = { text, at: Date.now() };
      fill(status, text ? h("b", { text }) : null);
    }

    // ----- menus (audio, subtitles)
    function menuOpen() { return !menuEl.classList.contains("hidden"); }
    function openMenu(kind) {
      const items = [];
      if (kind === "audio") {
        s.info.audio.forEach((a, i) => items.push({ label: CS.audioLabel(a, i), on: i === s.audio, run: () => switchAudio(i) }));
      } else if (kind === "quality") {
        // Day 12: Lower greyed out, with the NAS's words under the menu, when it can never be given (lowRefused).
        ["auto", "low"].forEach((v) => items.push({ label: v === "low" ? "Lower" : "Auto", on: s.pick === v, off: v === "low" && !!lowRefusedNow(), run: () => pickQuality(v) }));
      } else {
        items.push({ label: "Off", on: !s.sub, run: () => selectSub(null, true) });
        (s.subtitles || []).forEach((t) => items.push({ label: t.label + (t.forced ? " (forced)" : ""), on: s.sub === t, run: () => selectSub(t, true) }));
      }
      fill(menuEl, h("h3", { text: kind === "audio" ? "Audio" : kind === "quality" ? "Quality" : "Subtitles" }));
      let current = null;
      items.forEach((it) => {
        // A greyed-out item can be reached (its words are under the menu) but OK on it does nothing (day 12).
        const row = f(h("div", { class: "menu-item" + (it.off ? " off" : ""), "aria-disabled": it.off ? "true" : null }, h("span", { class: "tick", text: it.on ? "✓" : "" }), it.label),
          () => { if (it.off) return; closeMenu(); it.run(); });
        if (it.on) current = row;
        menuEl.appendChild(row);
      });
      if (kind === "quality" && lowRefusedNow()) menuEl.appendChild(h("div", { class: "menu-note", text: lowRefusedNow() })); // day 12
      P.menuReturn = nav.current;
      menuEl.classList.remove("hidden");
      nav.layer = menuEl;
      focus(current || menuEl.querySelector(".f"));
      clearTimeout(osdTimer);
    }
    function closeMenu() {
      if (!menuOpen()) return;
      menuEl.classList.add("hidden");
      nav.layer = el;
      focus(P.menuReturn && el.contains(P.menuReturn) ? P.menuReturn : playBtn);
      armOsd();
    }

    // ----- open / close
    // The show's key for its kept soundtrack (day 9 follow-up), or null for a film: the caller's heading when it names
    // a series (Continue watching, the server's next), else the library's show.
    function audioShowKey(display, group) {
      const name = display && display.kind === "series" && display.title ? display.title : group && group.kind === "series" ? group.name : "";
      return name ? "audio:" + username + ":" + String(name).toLowerCase().replace(/\s+/g, " ").trim() : null;
    }
    P.open = function (o) {
      if (!el) build();
      if (s) teardown(false);
      // Day 26 (P0 review): a paused copy of the viewer's own (`resume`, the server's) is resumed first, as the phone's Play does
      const dl = ((o.group && o.group.downloading) || []).find((d) => d.resume && d.media.id === o.media.id);
      if (dl) api("/api/torrents/" + dl.resume + "/resume", { method: "POST" }).catch(() => {});
      const fromPlayer = currentScreen() === screens.player;
      show("player", {}, fromPlayer ? { replace: true } : {});
      const pressedAt = Date.now();
      const media = o.media;
      const display = o.display || {};
      const group = o.group || lib.byMedia[media.id] || null;
      s = {
        media, group, token: {}, seq: 0, offset: 0, audio: 0, engine: "", feed: null, hls: null, session: null,
        pressedAt, started: false, info: { audio: [], duration: 0 }, progress: null, clockOffset: 0,
        savedAt: 0, checkpointAt: 0, inFlight: false, pending: null, flushAfter: false, positionReady: false,
        cues: [], sub: null, subtitles: [], next: null, upnextShown: false, upnextDismissed: false, recoveries: [],
        loadStart: 0, encoderEnd: null, encoderStop: null, encoderTimer: null, listedTo: null, sound: "", soundNoted: "",
        viewerPaused: false, spotDue: null, ownPause: false, damageReported: {}, finished: null, // day 11: replayDue
        lowRefused: "", lowRefusedUntil: 0, slowShown: null, // day 12: the NAS's words for a Lower it can't give (CS.lowForGood), until when (follow-up); steady speeds
        // Day 9 (quality): the viewer's pick, this load asks `low`, Auto stepped down this viewing, its note said; the
        // link's measure (load), the slow seconds counted (slowTicks), the words showing, a busy page's last late tick.
        pick: "auto", low: false, stepped: false, steppedSaid: false, qualityNote: null,
        link: null, slowTicks: [], slowSaid: "", watchLate: -1e12, stillSince: 0, lastTime: -1,
        // Day 9 follow-up (U9-4, U9-8): the soundtrack the viewer chose in this run of episodes (CS.audioWant), carried by
        // Next; the words when this episode has none in that language; an episode (its words say "episode").
        audioWant: o.audio || null, audioNote: "", episode: !!o.episode || !!(group && group.kind === "series"),
        audioKey: audioShowKey(display, group), rated: ratedOf(display), ratingShown: false, pausedAt: 0, // day 36
      };
      clearTimeout(ratingTimer);
      ratingEl.className = "rating-card hidden";
      // As the web player (docs/IOS-PLAYBACK.md "Day 9 follow-up"): the pick is kept for the show, on this TV and per
      // account, so the next viewing of the same show starts in it too, not only Next.
      if (!s.audioWant && s.audioKey) { try { s.audioWant = JSON.parse(lsGet(s.audioKey, "null")); } catch (e) { s.audioWant = null; } }
      P.active = true;
      const ep = group ? CS.episodeOf(group.files.filter((x) => x.media.id === media.id)[0]) : null;
      titleEl.textContent = display.title || (group ? group.name : media.title);
      // Day 9 follow-up (U9-8): one form for an episode's heading, the server's ("S2 · E1 · Second Thoughts",
      // docs/EPISODES.md). The library's guess says "S2 · E1" until /display names it; it said "Season 2 · Episode 1".
      // Day 14: in the web sheet's form, "S2 E1 · Second Thoughts" (CS.episodeText).
      subEl.textContent = CS.episodeText(display.subtitle) || (ep ? CS.episodeShort(ep) : (group && group.year) || "");
      if (ep) s.episode = true;
      s.next = group && group.kind === "series" ? CS.nextEpisodeFile(group.files, media.id) : null;
      nextBtn.classList.toggle("hidden", !s.next);
      qualityBtn.classList.add("hidden"); // markQuality, once playback-info says the NAS can convert it
      hideUpnext();
      note(null);
      clear(subsEl);
      spinner.classList.remove("hidden");
      el.classList.remove("osd-peek");
      showOsd(scrub);
      paintPlay();
      renderBar();
      const cur = s;
      // Day 8: the server names the show's next episode on the NAS (/display `next`, docs/EPISODES.md "Day 8: server"),
      // matched by the catalog or not, never one still downloading. It wins over the library's guess above; an older
      // server, or none: the library's, as before.
      // Day 9: an answer that says `next: null` (none on the NAS, or the next one still downloading) is the server's
      // rule too, so the library's guess goes: it offered the episode the server left out on purpose.
      api("/api/media/" + media.id + "/display").then((d) => {
        if (cur === s && d && d.kind === "series") {
          cur.episode = true;
          if (!display.subtitle && d.subtitle) subEl.textContent = CS.episodeText(d.subtitle);
        }
        if (cur === s && ratedOf(d)) { s.rated = ratedOf(d); if (s.started) ratingDue(); } // day 36: the server's word wins
        const next = CS.nextFromDisplay(d && d.next, media.id, lib.byMedia);
        if (cur !== s || (!next && !CS.nextSaid(d))) return;
        s.next = next;
        nextBtn.classList.toggle("hidden", !next);
        if (!next && !upnext.classList.contains("hidden")) { hideUpnext(); if (upnext.contains(nav.current)) focus(playBtn); }
      }).catch(() => {});
      CS.task(function* () {
        const r = yield Promise.all([
          // Day 27 review (M1): `play`, the player's own ask: a file whose start isn't here resumes its paused download
          api("/api/media/" + media.id + "/playback-info?play=1").catch((e) => {
            if (e.status === 403) throw e; // day 36: a restricted person's refusal, in the server's words (the catch below)
            return { mode: "direct", audio: [], convertible: false };
          }),
          api("/api/playback/" + media.id).catch(() => ({ position: 0, duration: 0 })),
          cache.budget || !cache.store ? Promise.resolve() : setupCache().catch(() => null),
        ]);
        if (cur !== s) return;
        const info = r[0];
        let local = null;
        try { local = JSON.parse(lsGet("resume:" + username + ":" + media.id, "null")); } catch (e) { local = null; }
        const picked = CS.pickProgress(r[1], local, Date.now());
        s.info = info;
        s.progress = picked.progress;
        s.clockOffset = picked.offset;
        if (info.mode === "unreadable") { spinner.classList.add("hidden"); note(info.reason); return; }
        // Day 9 follow-up (U9-4): the language chosen in the last episode, when this one has it; else its default
        // track, saying so once it plays (audioDue). Day 28 round 2: what was picked in this very file on any screen
        // comes first (a hand-off or resume keeps its language; `tracks` from the NAS).
        s.tracks = (r[1] && r[1].tracks) || null;
        if (s.tracks && s.tracks.audio) s.audioWant = CS.audioWant(s.tracks.audio);
        const wanted = CS.pickAudio(info.audio, s.audioWant);
        // Day 28: else the account's language (`audio_pick`, app/language.py), not the file's default flag.
        s.audio = wanted >= 0 ? wanted : info.audio_pick != null ? info.audio_pick : Math.max(0, info.audio.findIndex((a) => a.default));
        if (s.audioWant && wanted < 0) s.audioNote = CS.audioMissing(info.audio, s.audioWant, s.audio);
        audioBtn.classList.toggle("hidden", info.audio.length < 2);
        // Day 12: a lower quality the NAS can never give this film (already small: `not_lower`) is greyed out from the
        // start with its words, so neither Lower nor Auto's step down asks for it.
        // Day 12 follow-up: `no_gpu` too (this NAS has no GPU it can use), now one of CS.lowForGood's codes.
        if (CS.lowForGood(info.low_code)) {
          s.lowRefused = typeof info.low_reason === "string" && info.low_reason ? info.low_reason : NO_LOWER_WORDS;
          s.lowRefusedUntil = Infinity;
        }
        markQuality();
        const start = o.startAt != null ? o.startAt : CS.resumePoint(s.progress, info.duration);
        if (info.downloading && info.downloading.playable_seconds) s.limit = info.downloading.playable_seconds;
        yield load(Math.min(start, s.limit ? Math.max(0, s.limit - 10) : start));
        loadSubtitles(cur);
        api("/api/media/" + media.id + "/health").then((hres) => {
          if (cur === s && hres && (hres.status === "bad" || hres.status === "unreadable")) {
            note("This copy has a problem: " + ((hres.issues || [])[0] || {}).message);
          }
        }).catch(() => {});
      }).catch((e) => { if (cur === s) { spinner.classList.add("hidden"); note(e.message || "This can’t be played right now."); } });
    };
    P.close = function (silent) {
      if (!s) return;
      teardown(true);
      P.active = false;
      if (!silent && currentScreen() === screens.player) back();
    };
    screens.player.hide = function () { if (s) { teardown(true); P.active = false; } };

    function teardown(saveFirst) {
      if (saveFirst) save(true);
      acc.reset();
      clearTimeout(osdTimer);
      clearTimeout(ratingTimer);
      if (ratingEl) ratingEl.className = "rating-card hidden";
      clearInterval(statusTimer);
      statusTimer = null; // day 19, apps 2: kept, the next film never started its refresh again (statusTimer ||)
      endGone(true); // day 12
      endHls();
      try { video.pause(); } catch (e) { /* detached */ }
      video.removeAttribute("src");
      try { video.load(); } catch (e) { /* ignore */ }
      closeMenu();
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

    // ----- loading a session
    function load(start) {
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
      s.spotDue = null; // a paused start waiting for the element to reach its point (readyPaused)
      s.loadStart = start;
      s.seeked = false; // day 12: no move of the viewer's in this load yet (seekTo, writeCheckpoint)
      endGone(); // day 12: a new load is no end
      s.link = { seq, frags: [], flight: null, netError: false }; // day 9: this load's slow-link measure
      s.stillSince = 0;
      slowGone();
      spinner.classList.remove("hidden");
      save(true);
      pauseOwn(); // first, while it may still play: an engine that fires "pause" on hls.js's detach then fires none
      endHls();
      video.removeAttribute("src");
      return CS.task(function* () {
        const mse = !!(window.Hls && window.Hls.isSupported && window.Hls.isSupported()) && lsGet("engine", "auto") !== "native";
        // Day 9: the lower quality is an event session. The server refuses native VOD's `low` for a film it copies
        // (its runs restart on every seek without the GPU check: docs/STREAMING.md "Day 8 review fixes (server B)"),
        // which is most films on a TV; event HLS checks for a free GPU session and plays the copy when there is none.
        const vod = !cur.info.downloading && !cur.low;
        const query = "start=" + start.toFixed(2) + "&audio=" + cur.audio + (vod ? "&native_vod=true" : "") + (cur.low ? "&quality=low" : "");
        let session;
        try {
          session = yield api("/api/media/" + cur.media.id + "/hls?" + query);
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
          spinner.classList.add("hidden");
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
        let text = "";
        const deadline = Date.now() + 90000;
        for (;;) {
          let res = null;
          try { res = yield fetch(session.playlist, { credentials: "same-origin" }); } catch (e) { res = null; }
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
              onChange: () => { if (cur === s && cur.feed === feed && osdOn()) { renderBar(); renderStatus(); } },
            });
            feed.start();
            window.__csTv = Object.assign(window.__csTv || {}, { feed: feed }); // diagnostics and tests
            // Depth comes from the feed (storage reads are instant), so hls.js keeps a small buffer in RAM.
            config = Object.assign(config, { maxBufferLength: 30, maxMaxBufferLength: 60, fLoader: CS.greedyLoader(feed, window.Hls.DefaultConfig.loader) });
          }
          cur.engine = greedy ? "hls.js + greedy cache" : "hls.js";
          const hls = cur.hls = new window.Hls(config);
          CS.firstReloadOnce(hls, window.Hls.Events); // day 24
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
            if (!data.fatal) return;
            if (data.type === window.Hls.ErrorTypes.NETWORK_ERROR) playOnThenRecover(cur, seq, hls);
            else if (data.type === window.Hls.ErrorTypes.MEDIA_ERROR && !cur.mediaRecovered) { cur.mediaRecovered = true; hls.recoverMediaError(); }
            else if (!cur.triedNative && video.canPlayType("application/vnd.apple.mpegurl")) {
              cur.triedNative = true;
              lsSet("engine", "native");
              recover(now(), "Switching to the TV’s own player…");
            } else { spinner.classList.add("hidden"); note("This video can’t be played on this TV."); }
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
            if (link && frag) link.flight = { frag: frag, at: Date.now(), mark: "", movedAt: Date.now(), duration: frag.duration };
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
              spinner.classList.add("hidden");
              if (cur.retryNote && noteEl.textContent === cur.retryNote) note(null);
              showOsd(playBtn);
            });
          });
        } else {
          cur.engine = "TV’s own HLS player";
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
              spinner.classList.add("hidden");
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
      spinner.classList.add("hidden");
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
    // Day 8 (docs/PLAY-NOW.md "Day 8: apps"; the web player's card, "Day 7: screens"): the screen limit's 409 was a dead
    // end here, the same answer for 10 minutes. The server names the screen that took this one's place and when
    // (/screens/taken), and "Play here instead" takes it back (/screens/take-back; that screen then shows this card).
    // Only the viewer's press asks for it: a reconnect, a restart for another screen or a reload never does, so two
    // screens never take turns by themselves. An older server, or no record: the 409's own words, as before.
    function screensTaken(cur, seq, start, refused) {
      spinner.classList.add("hidden");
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
      spinner.classList.remove("hidden");
      note(null);
      const again = () => {
        if (cur !== s || seq !== cur.seq) return;
        cur.viewerPaused = false; // "Play here": it plays
        load(start);
      };
      api("/api/media/screens/take-back", { method: "POST" }).then(again, (failure) => {
        if (failure && failure.status === 409) return again();
        if (cur !== s || seq !== cur.seq) return;
        spinner.classList.add("hidden");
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
    // player's repair chain (re-encode, skips) is not repeated here. A file still downloading only starts again (its
    // encoder waits on pieces); near the film's end nothing is done: it ends there.
    const ENCODER_AGAIN = 30, ENCODER_SKIP = 60;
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
      if (!s) return;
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
      const at = s.positionReady ? now() : s.loadStart, end = total(), stop = e.spot != null ? e.spot : at;
      if (s.started && end && at >= end - Math.max(10, end * 0.02)) return false;
      if (s.info.downloading) { recover(at, encoderWords(stop)); return true; }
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
      cur.damagedAt = spot;
      reportDamage(cur, spot, refused); // before endHls: the report names the engine that played it
      pauseOwn();
      endHls();
      spinner.classList.add("hidden");
      note("This copy is damaged around " + CS.fmtTime(spot) + ".");
      const end = total(), past = spot + ENCODER_SKIP, buttons = [];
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
        mode: cur.info.mode || "", native: !cur.hls, engine: cur.hls ? "mse" : "native", greedy: !!cur.feed, position: spot,
        agent: ("Clearstream TV " + VERSION + " (" + platform + ") " + navigator.userAgent).slice(0, 160),
      });
      if (!body || cur.damageReported[body.damaged_at]) return;
      cur.damageReported[body.damaged_at] = true;
      api("/api/media/" + cur.media.id + "/diagnostic", { method: "POST", json: body }).catch(() => {});
    }
    function recover(at, text) {
      if (!s) return;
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
          load(at).catch((e) => { if (cur === s) { spinner.classList.add("hidden"); note(e.message || "This can’t be played right now."); } });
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
        load(cur.limitedSpot).catch((e) => { if (cur === s) { spinner.classList.add("hidden"); note(e.message || "This can’t be played right now."); } });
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
    // Day 27 (lean): the single-use ones are written where they are used: SLOW_SAY_MS 1500, STEP_WINDOW_MS 60000,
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
      qualityBtn.classList.toggle("hidden", !qualityCan());
      qualityBtn.classList.toggle("on", !!s.low);
      fill(qualityBtn, icon("settings"), h("span", { class: "cap", text: s.low ? "Quality (Lower)" : "Quality" }));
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
        first = loading.first > 0 ? t - ((typeof performance !== "undefined" && performance.now ? performance.now() : Date.now()) - loading.first) : 0;
        loaded = stats.loaded || 0;
      }
      return { duration: f.duration, arriving: first ? t - first : 0, loaded: loaded, moving: first > 0 && t - f.movedAt < CS.ARRIVING_MS,
        asked: t - f.at, netError: link.netError };
    }
    function slowGone() {
      if (s) s.slowShown = null; // day 12: a new stall starts again from the measure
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
      if (!still) { s.stillSince = 0; slowGone(); return; }
      if (!s.stillSince) s.stillSince = prev || t;
      if (heldAhead() < 0.5) slowSay(t - s.stillSince);
    }
    function slowSay(stuck) {
      if (stuck < 1500 || s.info.downloading || s.encoderEnd || !s.link) return slowGone();
      if (!noteEl.classList.contains("hidden") && noteEl.textContent && noteEl.textContent !== s.slowSaid) return; // another note has the place
      // Day 12 apps 2 (D12-16): "needs" is the film's own average for a film the NAS copies (CS.slowNeed).
      const copy = (s.info.mode === "remux" || s.info.mode === "direct") && !s.low;
      const slow = CS.slowNeed(CS.slowLink(s.link.frags, flightNow(s.link)), copy ? CS.filmRate(s.media.size, s.info.duration) : 0);
      if (!slow) return slowGone();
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
      spinner.classList.add("hidden");
      // Played on from a paused start, once at its start (day 12: 'playing' alone isn't there yet: `reached`).
      if (s.spotDue != null && reached(s.spotDue)) { s.spotDue = null; s.positionReady = true; }
      // Every note ends when the picture plays, except the `replaced` one, which keeps its 12 s through a short stall
      // (sandbox run: a stall 6 s in cleared it).
      if (!holding()) note(null);
      if (s.replaced) { // "Started here. Playback on your other screen (…) was stopped…"
        const text = s.replaced;
        s.replaced = null;
        hold(text, 12000);
      }
      qualityDue(); // day 9: "Playing a lower quality…", or why the NAS couldn't
      ratingDue();
      if (!s.started) {
        s.started = true;
        const ms = Date.now() - s.pressedAt;
        const metrics = { pressToPicture: ms, engine: s.engine, greedy: !!s.feed, media: s.media.id, at: Date.now() };
        window.__csTv = Object.assign(window.__csTv || {}, { last: metrics, feed: s.feed });
        lsSet("lastStart", JSON.stringify(metrics));
        api("/api/media/" + s.media.id + "/diagnostic", { method: "POST", json: {
          event: "start", mode: s.info.mode || "", native: !s.hls, engine: s.hls ? "mse" : "native", greedy: !!s.feed,
          cached_fragments: s.feed ? s.feed.stored : null, position: now(),
          agent: ("Clearstream TV " + VERSION + " (" + platform + ") " + navigator.userAgent).slice(0, 160),
        } }).catch(() => {});
        armOsd();
      }
      soundDue();
      audioDue();
      statusTimer = statusTimer || setInterval(() => { if (s && osdOn()) renderStatus(); }, STATUS_EVERY_MS);
    }
    // Day 36 (docs/PARENTAL.md "The lock on switching people"): the film's rating, top left for 4 s at the first picture of a viewing and
    // again when it plays on after a pause of more than 30 minutes. Not focusable, nothing waits on it, nothing for an
    // unrated film. Called as the picture plays and when /display answers (which can be after the first picture).
    function ratingDue() {
      if (video.paused) return;
      const long = !!s.pausedAt && Date.now() - s.pausedAt > RATING_AGAIN_MS;
      s.pausedAt = 0;
      if (!s.rated || (s.ratingShown && !long)) return;
      s.ratingShown = true;
      fill(ratingEl, h("b", { class: "cert", text: s.rated.c }), s.rated.w.length ? h("span", { class: "words", text: s.rated.w.join(" · ") }) : null);
      ratingEl.setAttribute("aria-label", ratedLabel(s.rated));
      ratingEl.className = "rating-card";
      clearTimeout(ratingTimer);
      ratingTimer = setTimeout(() => {
        ratingEl.className = "rating-card out";
        ratingTimer = setTimeout(() => { ratingEl.className = "rating-card hidden"; }, 600);
      }, RATING_CARD_MS);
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
      if (CS.playingNow(video)) { spinner.classList.add("hidden"); slowGone(); } // the picture moves: a "waiting" with no "playing" is over
      const t = now();
      if (s.feed) s.feed.position(t);
      // Played on well past where its encoder stopped (day 6): a later stop is a new spot.
      if (s.encoderStop && s.positionReady && !video.paused && t > s.encoderStop.at + ENCODER_AGAIN) s.encoderStop = null;
      renderBar();
      if (s.sub) subsEl.textContent = CS.cueAt(s.cues, t);
      if (!replaying()) save(false); // day 11: back at this load's 0:00 after its end is no place to resume
      const d = total();
      // Day 19 (clearstream-nas/docs/PLAY-NOW.md "Day 19: apps", item 3): where the closing credits start, asked once
      // near the end (the web's ask; the server samples the file's end once and keeps it), so Up next and the end's
      // save (writeCheckpoint) come at the credits when the server knows them (CS.upNextDue), else as before.
      if (s.next && s.creditsAt === undefined && d > 0 && d - t < CS.CREDITS_ASK_LEFT) {
        const cur = s;
        cur.creditsAt = null;
        api("/api/media/" + cur.media.id + "/credits").then((r) => {
          if (cur === s && r && typeof r.start === "number" && isFinite(r.start)) cur.creditsAt = r.start;
        }, () => {});
      }
      if (s.next && CS.upNextDue(t, d, s.creditsAt) && !s.upnextShown && !s.upnextDismissed && !video.paused) showUpnext();
      if (s.limit && t > s.limit - 2) { pauseOwn(); note("Still downloading. You can watch up to " + CS.fmtTime(s.limit) + "."); }
    }
    function onEnded() {
      const d = total();
      if (d && now() >= d - Math.max(10, d * 0.02)) s.finished = s.seq; // a real end of this load: Play is Replay
      save(true);
      if (s.next && !s.upnextDismissed) playNext();
      else if (!s.next) closeAtEnd();
      else endCard(); // day 12: the credits were watched to the end
    }
    // Day 12 (docs/PLAY-NOW.md "Day 12: apps"; the web player's end card, docs/IOS-PLAYBACK.md "Day 11 follow-up"
    // item 3). The TV stays at the end only for an episode whose Up next was dismissed to watch the credits. There it
    // sat at its last frame with a Play button, and nothing said that it had ended. Now, at a real end of this load
    // (`s.finished`, not a stream that stopped short), a card in the middle says so and offers Watch again (the play
    // button's own press: Replay from the film's 0:00, day 11), the next episode, and Close; the play button says
    // "Watch again" too (paintPlay). A play, a seek or a new load takes the card away.
    function endCard() {
      if (!s || s.finished !== s.seq) return;
      const again = f(h("div", { class: "btn" }, icon("refresh"), h("span", { text: "Watch again" })), () => { endGone(); watchAgain(); });
      const go = s.next ? f(h("div", { class: "btn primary" }, icon("skip-next"), h("span", { text: "Next episode" })), () => playNext()) : null;
      const shut = f(h("div", { class: "btn" }, h("span", { text: "Close" })), () => P.close());
      fill(endEl, h("div", { class: "label", text: s.episode ? "End of this episode" : "End of this film" }),
        h("h3", { text: s.next ? "Next: " + nextLabel() : titleEl.textContent }),
        h("div", { class: "t-actions", "data-group": "" }, go, again, shut));
      hideUpnext();
      endEl.classList.remove("hidden");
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
      s.viewerPaused = false;
      if (replaying() && s.offset > 0) { replayDue(); flash("play"); return; }
      s.finished = null;
      s.seeked = true;
      playIt();
    }
    function endGone(closing) {
      if (endEl.classList.contains("hidden")) return;
      const had = endEl.contains(nav.current);
      endEl.classList.add("hidden");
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
      if (!s) return;
      const d = total();
      t = Math.max(0, Math.min(d ? d - 1 : t, t));
      if (s.limit) t = Math.min(t, Math.max(0, s.limit - 10));
      s.upnextShown = false;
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

    // ----- audio and subtitles
    function switchAudio(i) {
      if (!s || i === s.audio) return;
      s.audio = i;
      s.audioWant = CS.audioWant(s.info.audio[i]); // day 9 follow-up: Next plays the next episode in it too
      s.audioNote = "";
      if (s.audioKey) lsSet(s.audioKey, JSON.stringify(s.audioWant));
      lsSet("audioLang", (s.info.audio[i] || {}).language || "");
      const a = s.info.audio[i] || {};
      keepTracks(s, { audio: { language: a.language || "", title: a.title || "" } });
      load(now());
    }
    // Day 28 round 2: a pick is kept by the NAS for this file, so the next screen's hand-off or resume keeps it.
    function keepTracks(cur, json) {
      api("/api/playback/" + cur.media.id + "/tracks", { method: "PUT", json: json }).catch(() => {});
    }
    function loadSubtitles(cur) {
      api("/api/media/" + cur.media.id + "/subtitles").then((all) => {
        const list = CS.textSubtitles(all); // picture subtitles can't be drawn as text: never offered
        if (cur !== s || !list.length) return;
        s.subtitles = list;
        subsBtn.classList.remove("hidden");
        // Day 28: a pick is kept for its show only (never carried to another title); else the server's rule.
        const kept = (s.tracks && s.tracks.subtitle) || (s.audioKey ? lsGet(s.audioKey + ":subs", "") : "");
        const match = kept ? CS.rememberedSubtitle(list, kept)
          : CS.autoSubtitle(list, (s.info.audio[s.audio] || {}).language, s.info.language);
        if (match) selectSub(match, false);
      }).catch(() => {});
    }
    function selectSub(track, remember) {
      if (!s) return;
      const cur = s;
      s.sub = track;
      s.cues = [];
      subsEl.textContent = "";
      if (remember) {
        const kept = track ? JSON.stringify({ language: track.language || track.id, forced: !!track.forced }) : "off";
        if (s.audioKey) lsSet(s.audioKey + ":subs", kept);
        keepTracks(cur, { subtitle: track ? { id: track.id, language: track.language || "", forced: !!track.forced } : kept });
      }
      if (!track) return;
      fetch("/api/media/" + cur.media.id + "/subtitles/" + track.id + ".vtt", { credentials: "same-origin" })
        .then((r) => { if (!r.ok) throw new Error(r.status); return r.text(); })
        .then((text) => { if (cur === s && s.sub === track) s.cues = CS.parseVtt(text); })
        .catch(() => { if (cur === s) { s.sub = null; toast("Those subtitles couldn’t be loaded.", true); } });
    }

    // ----- next episode
    function nextLabel() {
      const n = s.next;
      return CS.episodeText(n.display && n.display.subtitle) || CS.episodeShort(n); // the heading's own form (day 9 follow-up; day 14: "S1 E3")
    }
    function hideUpnext() {
      upnext.classList.add("hidden");
      el.classList.remove("upnext-on");
    }
    function showUpnext() {
      s.upnextShown = true;
      const go = f(h("div", { class: "btn primary" }, h("div", { class: "fill" }), h("span", { text: "Next episode" })), playNext);
      const credits = f(h("div", { class: "btn" }, h("span", { text: "Watch credits" })), () => {
        s.upnextDismissed = true;
        hideUpnext();
        focus(playBtn);
      });
      fill(upnext, h("div", { class: "label", text: "Up next" }), h("h3", { text: nextLabel() }), h("div", { class: "t-actions", "data-group": "" }, go, credits));
      upnext.classList.remove("hidden");
      el.classList.add("upnext-on"); // day 39: tv.css lifts the card over the controls and hides their Next episode
      focus(go);
      const fillEl = go.querySelector(".fill");
      const started = Date.now();
      const cur = s;
      const tickUp = () => {
        if (cur !== s || upnext.classList.contains("hidden")) return;
        const p = Math.min(1, (Date.now() - started) / 10000);
        fillEl.style.width = (100 * p) + "%";
        if (p >= 1) playNext();
        else setTimeout(tickUp, 100);
      };
      tickUp();
    }
    function playNext() {
      if (!s || !s.next) return;
      const next = s.next, group = next.display ? next.group : s.group; // the server's (day 8): its own show's
      save(true);
      P.open({ media: next.file.media, group, display: next.display, startAt: 0, audio: s.audioWant, episode: true });
    }

    // ----- progress (server first, local checkpoint while a write is pending)
    function writeCheckpoint(force) {
      const end = total();
      if (!s || !s.positionReady || !end || (!force && Date.now() - s.checkpointAt < 1000)) return;
      // Day 12 (U12-1): never 0:00 over the point this load started from unless the viewer went there (seekTo). A
      // ready position at the element's 0:00 is one it hasn't reached yet (a recovery, a detach), not the viewer's.
      // Day 18 (item 3): once the Up next card is due, the episode's end (CS.watchPoint), as the web player's at the credits.
      const at = CS.watchPoint(now(), end, !!s.next, s.creditsAt); // day 19: at the server's credits when it has them
      if (at < 1 && s.loadStart >= 1 && !s.seeked) return;
      s.checkpointAt = Date.now();
      s.pending = { position: at, duration: end, updated_at: (Date.now() + s.clockOffset) / 1000 };
      lsSet("resume:" + username + ":" + s.media.id, JSON.stringify(s.pending));
    }
    function flush(cur) {
      if (cur.inFlight || !cur.pending) return Promise.resolve();
      const snap = cur.pending;
      cur.pending = null;
      const key = "resume:" + username + ":" + cur.media.id;
      // Back used to send one point up to three times (day 5, TV harness): the close's save, the pause it causes,
      // and a save already in flight. A point the server already has (within 0.5 s) isn't sent again; a failed
      // one is, since `sent` moves only on success.
      const last = cur.sent;
      if (last && Math.abs(last.position - snap.position) < 0.5 && last.duration === snap.duration) {
        if (lsGet(key, "") === JSON.stringify(snap)) lsSet(key, null);
        return Promise.resolve();
      }
      cur.inFlight = true;
      cur.savedAt = Date.now();
      return api("/api/playback/" + cur.media.id, { method: "PUT", json: { position: snap.position, duration: snap.duration, observed_at: snap.updated_at } })
        .then(() => { cur.sent = snap; if (lsGet(key, "") === JSON.stringify(snap)) lsSet(key, null); }, () => { if (!cur.pending) cur.pending = snap; })
        .then(() => {
          cur.inFlight = false;
          if (cur.flushAfter) { cur.flushAfter = false; return flush(cur); }
          return undefined;
        });
    }
    function save(force) {
      if (!s) return;
      const cur = s;
      writeCheckpoint(force);
      if (cur.inFlight) { cur.flushAfter = cur.flushAfter || force; return; }
      if (!force && Date.now() - cur.savedAt < 15000) return;
      flush(cur);
    }

    // ----- remote control
    screens.player.onKey = function (action, e) {
      if (!s) return action !== "back";
      P.repeat = keys.repeat; // day 24: also a repeat whose `repeat` is false (CS.PressGate)
      if (menuOpen()) {
        if (action === "back" || action === "left") { closeMenu(); return true; }
        return false; // up/down/ok inside the menu
      }
      if (!upnext.classList.contains("hidden") && upnext.contains(nav.current)) {
        if (action === "back") { s.upnextDismissed = true; hideUpnext(); focus(playBtn); return true; }
        if (action === "left" || action === "right" || action === "ok") return false;
      }
      if (!endEl.classList.contains("hidden") && endEl.contains(nav.current)) { // day 12: the end card's buttons
        if (action === "left" || action === "right" || action === "ok") return false;
      }
      switch (action) {
        case "play": playIt(); peek(); return true;
        case "pause": pauseIt(); return true;
        case "playpause": togglePlay(); return true;
        case "stop": P.close(); return true;
        case "ff": acc.nudge(1, now(), total(), P.repeat); return true;
        case "rw": acc.nudge(-1, now(), total(), P.repeat); return true;
        case "next": if (s.next) playNext(); return true;
        case "back": P.close(); return true;
        case "left": case "right":
          if (!osdOn()) { acc.nudge(action === "left" ? -1 : 1, now(), total(), P.repeat); return true; }
          armOsd();
          return false;
        case "up": case "down":
          if (!osdOn()) { showOsd(action === "down" ? playBtn : scrub); return true; }
          armOsd();
          return false;
        case "ok":
          if (!osdOn()) { togglePlay(); showOsd(scrub); return true; }
          armOsd();
          return false;
        case "info": if (osdOn()) hideOsd(); else showOsd(); return true;
        default: return false;
      }
    };
    return P;
  })();

  // ---------- settings ----------
  screen("settings", {
    show() {
      const page = h("div", { class: "grid-page settings-page" }, h("h1", { text: "Settings" }), this.body = h("div", { class: "settings-list" }));
      const viewport = h("div", { class: "grid-viewport" }, page);
      makePage(viewport, page, 160);
      fill(this.el, topbar("settings"), viewport);
      focus(focusTab(this.el, "settings"));
      this.paint();
    },
    resume() { this.paint(); },
    paint() {
      const self = this;
      CS.task(function* () {
        yield setupCache().catch(() => null);
        const keep = nav.current && self.body.contains(nav.current) ? focusables(self.body).indexOf(nav.current) : -1;
        const used = cache.store ? cache.store.usage() : 0;
        const films = cache.store ? Object.keys(cache.store.index).length : 0;
        const choice = lsGet("budget", "auto");
        const choices = h("div", { class: "choices", "data-group": "" });
        [["auto", "Automatic"], ["0.5", "0.5 GB"], ["1", "1 GB"], ["2", "2 GB"], ["4", "4 GB"], ["8", "8 GB"]].forEach((c) => {
          choices.appendChild(f(h("div", { class: "chip" + (choice === c[0] ? " current" : "") }, c[1]), () => {
            lsSet("budget", c[0]);
            cache.budget = 0;
            self.paint();
          }));
        });
        let last = null;
        try { last = JSON.parse(lsGet("lastStart", "null")); } catch (e) { last = null; }
        const greedy = greedyOn();
        fill(self.body,
          h("h2", { text: "Account" }),
          // Day 21 (U21-6): the person in words; the NAS's address is in About (it read "127.0.0.1:20289" here). Day 30:
          // with their picture.
          h("div", { class: "setting static" }, username && avatar(username), "Signed in as " + (CS.personName(username) || "…")),
          // Day 20: Who's watching? from here too (someone else sits down before the TV asks by itself).
          f(h("div", { class: "setting" }, icon("user"), " Switch person", h("span", { class: "sub", text: "Who’s watching?" })), () => askWho()),
          f(h("div", { class: "setting" }, icon("logout"), " Sign out", h("span", { class: "sub", text: "Takes " + (CS.personName(username) || "you") + " off this TV" })), () => {
            lsSet("cred", null);
            // Day 9 review fixes (apps): the shows this account picked a soundtrack for (audio:<user>:<show>, the
            // day-9 follow-up) said what it watched to whoever signs in next; the web forgets its own at sign-out too.
            if (username) lsForget("audio:" + username + ":");
            lsSet("pic:" + username, null); // day 30: and the picture it kept for them
            // Day 20: the session ends, so the list drops this person; anyone else on this TV is asked for.
            api("/api/auth/logout", { method: "POST", noAuthRedirect: true }).catch(() => {}).then(() => {
              forgetPerson();
              csrf = "";
              username = "";
              forgetAccount();
              who.chose(null);
              return askWho();
            }).then((asked) => { if (!asked) show("signin", {}, { reset: true }); });
          }),
          // Day 21 (U21-6): plain words; "greedy cache" was the team's name for it.
          h("h2", { text: "Video saved on this TV" }),
          f(h("div", { class: "setting" }, "Download ahead while watching", h("span", { class: "sub", text: greedy ? "On" : "Off" })), () => {
            lsSet("greedy", greedy ? "off" : "on");
            self.paint();
          }),
          h("div", { class: "setting static" }, "Space for downloaded video", h("span", { class: "sub", text: CS.fmtBytes(cache.budget) + (choice === "auto" ? " (automatic)" : "") })),
          choices,
          h("div", { class: "setting static" }, "On this TV now", h("span", { class: "sub", text: CS.fmtBytes(used) + " in " + films + (films === 1 ? " film" : " films") })),
          f(h("div", { class: "setting" }, icon("trash"), " Clear downloaded video"), () => {
            if (!cache.store) return;
            cache.store.clear().then(() => { toast("Downloaded video cleared."); self.paint(); });
          }),
          h("h2", { text: "Playback" }),
          f(h("div", { class: "setting" }, "Player", h("span", { class: "sub", text: lsGet("engine", "auto") === "native" ? "TV’s own player" : "Clearstream" })), () => { // day 28: not the library's name
            lsSet("engine", lsGet("engine", "auto") === "native" ? "auto" : "native");
            self.paint();
          }),
          h("div", { class: "setting static" }, "Last start", h("span", { class: "sub", text: last ? (last.pressToPicture / 1000).toFixed(2) + " s from Play to picture · " + last.engine : "—" })),
          h("h2", { text: "About" }),
          h("div", { class: "setting static" }, "Clearstream TV " + VERSION, h("span", { class: "sub", text: platform + " · " + (navigator.userAgent.match(/Chrome\/[\d.]+/) || [""])[0] })),
          h("div", { class: "setting static" }, "Your NAS", h("span", { class: "sub", text: location.host })));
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
  const idle = (function () {
    const IDLE_MS = 45000;
    let last = Date.now(), running = false, timer = 0, assets = null;
    function use() { last = Date.now(); }
    ["keydown", "mousemove", "mousedown", "wheel"].forEach((type) => document.addEventListener(type, use, true));
    function may() {
      const top = stack[stack.length - 1];
      return !!username && !running && !!top && top.name === "home" && !modal && !player.active && !who.asking &&
        !who.due() && !document.hidden;
    }
    function load() {
      if (assets) return assets;
      assets = new Promise((resolve, reject) => {
        const css = h("link", { rel: "stylesheet", href: "/static/idle.css" });
        const js = h("script", { src: "/static/idle.js" });
        js.onload = () => resolve(window.ClearstreamIdle);
        js.onerror = () => { assets = null; reject(new Error("idle.js")); };
        document.head.appendChild(css);
        document.head.appendChild(js);
      });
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
    return { tick };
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
        bootMessage("Can’t reach the Clearstream server at " + location.host + ". Trying again…");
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
      bootMessage("Finish setting up Clearstream in a web browser first, then come back.");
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
