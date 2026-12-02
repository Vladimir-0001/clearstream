// Clearstream TV launcher (the packaged .ipk/.wgt). The TV app itself is served by the Clearstream server
// at /tv/: loading it from the server's origin is what makes the server's login cookie (SameSite=Strict)
// and CSRF header work. This page remembers the address, checks the server answers, and opens the app.
// Plain ES2016 for Chromium 53.
(function () {
  "use strict";
  const KEY = "cs-launcher:server";
  const app = document.getElementById("app");
  const $ = (id) => document.getElementById(id);
  const platform = window.tizen || /Tizen/i.test(navigator.userAgent) ? "tizen" : "webos";
  let value = "";
  let focusEl = null;

  function get(k) { try { return localStorage.getItem(k) || ""; } catch (e) { return ""; } }
  function set(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* ignore */ } }
  function normalize(text) {
    let s = String(text || "").trim();
    if (!s) return "";
    if (!/^https?:\/\//i.test(s)) s = "http://" + s;
    s = s.replace(/\/+$/, "").replace(/\/tv$/i, "");
    return /^https?:\/\/[^\/\s?#]+(\/[^\s?#]*)?$/i.test(s) ? s : "";
  }
  function fit() {
    const s = Math.min(window.innerWidth / 1920, window.innerHeight / 1080) || 1;
    app.style.transform = "scale(" + s + ")";
  }
  function exitApp() {
    try { if (window.tizen && tizen.application) { tizen.application.getCurrentApplication().exit(); return; } } catch (e) { /* not Tizen */ }
    try { if (window.webOSSystem && webOSSystem.close) { webOSSystem.close(); return; } } catch (e) { /* older webOS */ }
    window.close();
  }

  // Back here from the app: its "Change server", or its Exit where the platform gave the page no exit API.
  // Offer both, Exit first (one press).
  let returning = false;
  try {
    returning = sessionStorage.getItem("cs-launched") === "1";
    sessionStorage.removeItem("cs-launched");
  } catch (e) { /* ignore */ }

  // Reachability: an image from the TV app's folder. A fetch would need CORS; an <img> does not.
  function probe(server, timeoutMs) {
    return new Promise((resolve) => {
      const img = new Image();
      const timer = setTimeout(() => { img.src = ""; resolve(false); }, timeoutMs);
      img.onload = () => { clearTimeout(timer); resolve(true); };
      img.onerror = () => { clearTimeout(timer); resolve(false); };
      img.src = server + "/tv/img/mark.svg?probe=" + Date.now();
    });
  }
  function open(server) {
    $("status").textContent = "Connecting to " + server.replace(/^https?:\/\//, "") + "…";
    $("status").classList.remove("hidden");
    $("error").textContent = "";
    return probe(server, 8000).then((ok) => {
      if (!ok) {
        showForm("Can’t reach Clearstream at " + server.replace(/^https?:\/\//, "") +
          ". Check the address, that the computer is on, and that the TV app is enabled on the server (/tv/).");
        $("retry").classList.remove("hidden");
        return;
      }
      set(KEY, server);
      try { sessionStorage.setItem("cs-launched", "1"); } catch (e) { /* ignore */ }
      location.href = server + "/tv/?launcher=" + platform;
    });
  }

  // ----- the address form (digits from the remote, the keys below, or a keyboard)
  const ROWS = ["1234567890", "abcdefghij", "klmnopqrst", "uvwxyz.:-/"];
  function key(label, run, cls) {
    const el = document.createElement("div");
    el.className = "key f " + (cls || "");
    el.textContent = label;
    el._run = run;
    return el;
  }
  function buildKeys() {
    const keys = $("keys");
    ROWS.forEach((chars) => {
      const row = document.createElement("div");
      row.className = "krow";
      chars.split("").forEach((c) => row.appendChild(key(c, () => type(c))));
      keys.appendChild(row);
    });
    const last = document.createElement("div");
    last.className = "krow";
    last.appendChild(key("Delete", () => { value = value.slice(0, -1); paint(); }, "wide"));
    last.appendChild(key("Clear", () => { value = ""; paint(); }, "wide"));
    last.appendChild(key(":8000", () => type(":8000"), "wide"));
    last.appendChild(key("https://", () => { value = "https://" + value.replace(/^https?:\/\//, ""); paint(); }, "wide"));
    keys.appendChild(last);
    $("connect")._run = () => {
      const server = normalize(value);
      if (!server) { $("error").textContent = "Enter an address like 192.168.1.20:8000."; return; }
      open(server);
    };
    $("retry")._run = () => $("connect")._run();
  }
  function type(c) { value += c; $("error").textContent = ""; paint(); }
  function paint() { $("value").textContent = value; }
  function showForm(error) {
    $("status").classList.add("hidden");
    $("form").classList.remove("hidden");
    $("error").textContent = error || "";
    if (!focusEl) focus(document.querySelector(".key"));
  }
  function focus(el) {
    if (focusEl) focusEl.classList.remove("is-focus");
    focusEl = el;
    if (el) el.classList.add("is-focus");
  }
  function move(dir) {
    if (!focusEl) return focus(document.querySelector(".f"));
    const r = focusEl.getBoundingClientRect(), fx = r.left + r.width / 2, fy = r.top + r.height / 2;
    let best = null, bestScore = Infinity;
    Array.from(document.querySelectorAll(".f")).forEach((el) => {
      if (el === focusEl || !el.offsetParent) return;
      const c = el.getBoundingClientRect(), cx = c.left + c.width / 2, cy = c.top + c.height / 2;
      const dx = cx - fx, dy = cy - fy;
      const main = dir === "left" ? -dx : dir === "right" ? dx : dir === "up" ? -dy : dy;
      const cross = dir === "left" || dir === "right" ? Math.abs(dy) : Math.abs(dx);
      if (main <= 1) return;
      const score = main + cross * 2;
      if (score < bestScore) { bestScore = score; best = el; }
    });
    if (best) focus(best);
  }
  const CODES = { 37: "left", 38: "up", 39: "right", 40: "down", 13: "ok", 461: "back", 10009: "back", 27: "back", 8: "back" };
  document.addEventListener("keydown", (e) => {
    const code = e.keyCode || e.which;
    if (code >= 48 && code <= 57) { type(String(code - 48)); e.preventDefault(); return; }
    if (code === 190 || code === 110) { type("."); e.preventDefault(); return; }
    const action = CODES[code];
    if (!action) {
      if (e.key && e.key.length === 1) { type(e.key); e.preventDefault(); }
      return;
    }
    e.preventDefault();
    if (action === "back") {
      if (value && !$("form").classList.contains("hidden")) { value = value.slice(0, -1); paint(); } else exitApp();
    } else if (action === "ok") { if (focusEl && focusEl._run) focusEl._run(); } else move(action);
  });
  document.addEventListener("click", (e) => {
    let el = e.target;
    while (el && !(el.classList && el.classList.contains("f"))) el = el.parentNode;
    if (el && el._run) { focus(el); el._run(); }
  });
  if (window.tizen && tizen.tvinputdevice) {
    ["0", "1", "2", "3", "4", "5", "6", "7", "8", "9"].forEach((k) => { try { tizen.tvinputdevice.registerKey(k); } catch (e) { /* ignore */ } });
  }

  window.addEventListener("resize", fit);
  fit();
  buildKeys();
  const saved = get(KEY);
  value = saved.replace(/^http:\/\//, "");
  paint();
  $("exit")._run = exitApp;
  if (returning) {
    $("exit").classList.remove("hidden");
    showForm("");
    focus($("exit"));
  } else if (saved) open(saved);
  else showForm("");
  window.__launcher = { normalize: normalize };
})();
