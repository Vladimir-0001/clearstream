"use strict";
// Day 34 (docs/IDLE.md): the idle screen's engine, shared by the web app and the TV app. A classic script in ES2016 (the
// TVs run Chromium 53), loaded only when a screen goes idle. It draws; the host decides when (a tiny timer of its own,
// so nothing of this file loads or runs until the screen is idle) and what a press
// of OK does (onOpen). One slide at a time, full-bleed art, a slow crossfade and a few percent of drift, one quiet
// label. Nothing plays, nothing flashes. Any key, a mouse move or a touch ends it and is eaten, so Home is exactly as it
// was; OK opens the slide's title.
(function (root) {
  var HEX = /^[0-9a-f]{6}(-[0-9a-f]{6}){3}$/;
  var WAKE = ["keydown", "mousedown", "touchstart", "wheel", "pointerdown"];
  var MOVE_PX = 8; // a mouse resting on a table jitters; a hand moving it does not

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }
  // Catalog images go through the server's resizer. Fails closed: a path on this origin ("/x", not "//host") is used
  // as is; anything else (//host, data:, javascript:) is no art ("").
  function art(url, width) {
    if (/^https?:/i.test(url)) return "/api/entertainment/art?u=" + encodeURIComponent(url) + "&w=" + width;
    return /^\/(?![\/\\])/.test(url) ? url : "";
  }
  function reduced() {
    try { return !!(root.matchMedia && root.matchMedia("(prefers-reduced-motion: reduce)").matches); } catch (e) { return false; }
  }
  // "rrggbb-rrggbb-rrggbb-rrggbb" (the server's tint) as four "r, g, b" strings, or null for anything else: the colours
  // reach a style, so only that exact shape is ever used (the CSP forbids an inline style; this is setProperty).
  function corners(tint) {
    if (typeof tint !== "string" || !HEX.test(tint)) return null;
    return tint.split("-").map(function (hex) {
      return [0, 2, 4].map(function (i) { return parseInt(hex.substr(i, 2), 16); }).join(", ");
    });
  }

  // opts: slides [{id,kind,title,year,genres,backdrop,logo,tint,why,label,line}], onOpen(slide), onEnd(), slideMs, fadeMs.
  function create(opts) {
    var still = reduced();
    var slideMs = (opts.slideMs || 12000) * (still ? 1.5 : 1);
    var fadeMs = still ? 600 : (opts.fadeMs || 2400);
    var list = (opts.slides || []).slice();
    var rootEl = el("div", "idle" + (still ? " is-still" : ""));
    var layers = [], shown = -1, cursor = 0, timer = 0, active = false, from = null, ended = false;
    rootEl.setAttribute("role", "img");
    rootEl.setAttribute("aria-label", "Clearstream is resting. Press any key to come back.");
    rootEl.style.setProperty("--idle-fade", fadeMs + "ms");
    rootEl.style.setProperty("--idle-drift", Math.round(slideMs + fadeMs * 2) + "ms");
    var brand = el("img", "idle-brand"); brand.alt = ""; brand.src = "/static/brand/wordmark.svg";
    rootEl.appendChild(brand);

    // One slide's layer, drawn off screen. `done(ok)` once its art has arrived (or failed: the slide is then dropped).
    function build(slide, index, done) {
      var layer = el("div", "idle-slide" + (index % 2 ? " is-b" : ""));
      layer.appendChild(el("div", "idle-ground"));
      var rgb = corners(slide.tint);
      if (rgb) rgb.forEach(function (c, i) { layer.style.setProperty("--r" + i, c); });
      var pic = el("img", "idle-art"); pic.alt = ""; pic.decoding = "async";
      var settled = false;
      function finish(ok) { if (!settled) { settled = true; done(ok ? layer : null); } }
      pic.onload = function () { finish(true); };
      pic.onerror = function () { finish(false); };
      setTimeout(function () { finish(pic.complete && pic.naturalWidth > 0); }, 8000);
      var src = art(slide.backdrop, 1920);
      if (src) pic.src = src; else finish(false);
      layer.appendChild(pic);
      layer.appendChild(el("div", "idle-veil"));
      var text = el("div", "idle-text");
      text.appendChild(el("p", "idle-why", slide.label || ""));
      var name = el("h2", "idle-name", slide.title);
      if (slide.logo) {
        var logo = el("img", "idle-logo"); logo.alt = "";
        logo.onload = function () { name.className = "idle-name has-logo"; name.textContent = ""; name.appendChild(logo); };
        var mark = art(slide.logo, 1280);
        if (mark) logo.src = mark; // a logo that fails (or has no usable address) leaves the name
      }
      text.appendChild(name);
      var meta = slide.line || [(slide.genres || []).join(" · "), slide.year].filter(Boolean).join(" · ");
      if (meta || slide.certification) {
        var line = el("p", "idle-line", meta);
        // Day 36: the board's own mark, only when the title has one (a string, shown as text).
        if (slide.certification) line.insertBefore(el("span", "idle-cert", slide.certification), line.firstChild);
        text.appendChild(line);
      }
      layer.appendChild(text);
      return layer;
    }

    function preload(slide) { var src = slide && art(slide.backdrop, 1920); if (src) new Image().src = src; }
    // Show list[cursor]; a slide whose art fails is dropped. With no slide left the screen simply ends.
    function next(first) {
      if (!active) return;
      if (!list.length) return stop(null);
      cursor = cursor % list.length;
      var slide = list[cursor], index = ++shown;
      build(slide, index, function (layer) {
        if (!active) return;
        if (!layer) { list.splice(cursor, 1); return next(first); }
        rootEl.appendChild(layer);
        rootEl.dataset.slide = String(cursor);
        rootEl.dataset.why = slide.why || "";
        rootEl.dataset.title = slide.id;
        rootEl.setAttribute("aria-label", (slide.label ? slide.label + ": " : "") + slide.title + (slide.certification ? ", rated " + slide.certification : "") + ". Press OK to open it, or any other key to come back.");
        rootEl._slide = slide;
        // Two frames: the layer must be in the page at opacity 0 before it fades in, or it appears at once.
        root.requestAnimationFrame(function () { root.requestAnimationFrame(function () {
          if (!active) return;
          var old = layers.shift();
          layer.classList.add("is-on", "is-run");
          layers.push(layer);
          if (first) rootEl.classList.add("is-on");
          if (old) {
            old.classList.remove("is-on");
            setTimeout(function () { if (old.parentNode) old.parentNode.removeChild(old); }, fadeMs + 300);
          }
        }); });
        cursor += 1;
        preload(list[cursor % list.length]);
        if (list.length > 1) timer = setTimeout(function () { next(false); }, slideMs);
      });
    }

    function onKey(e) {
      if (!active) return;
      e.stopPropagation(); e.preventDefault();
      var open = e.type === "keydown" && (e.key === "Enter" || e.keyCode === 13) && rootEl._slide;
      stop(open ? rootEl._slide : null);
    }
    var lastPos = null;
    function onMove(e) {
      if (!active) return;
      var pos = { x: e.screenX, y: e.screenY };
      if (lastPos == null) { lastPos = pos; return; }
      if (Math.abs(pos.x - lastPos.x) + Math.abs(pos.y - lastPos.y) >= MOVE_PX) { e.stopPropagation(); stop(null); }
    }
    function onPress(e) { if (active) { e.stopPropagation(); e.preventDefault(); stop(null); } }
    // The key's other half: a Space or Enter released over a focused button would click it after the wake.
    function eatKeyUp(e) { if (e.type === "keyup") { e.stopPropagation(); e.preventDefault(); root.removeEventListener("keyup", eatKeyUp, true); } }
    function onHidden() { if (document.hidden) stop(null); }

    function stop(open) {
      if (!active) return;
      active = false;
      clearTimeout(timer);
      WAKE.forEach(function (type) { root.removeEventListener(type, type === "keydown" ? onKey : onPress, true); });
      root.removeEventListener("mousemove", onMove, true);
      document.removeEventListener("visibilitychange", onHidden);
      root.addEventListener("keyup", eatKeyUp, true);
      setTimeout(function () { root.removeEventListener("keyup", eatKeyUp, true); }, 1500);
      rootEl.classList.add("is-leaving");
      setTimeout(function () { if (rootEl.parentNode) rootEl.parentNode.removeChild(rootEl); }, 450);
      finishUp(open);
    }
    function finishUp(open) {
      if (ended) return;
      ended = true;
      if (opts.onEnd) opts.onEnd();
      if (open && opts.onOpen) opts.onOpen(open);
    }

    return {
      el: rootEl,
      start: function () {
        if (active || ended || list.length < 1) return false;
        active = true;
        from = document.activeElement;
        document.body.appendChild(rootEl);
        WAKE.forEach(function (type) { root.addEventListener(type, type === "keydown" ? onKey : onPress, true); });
        root.addEventListener("mousemove", onMove, true);
        document.addEventListener("visibilitychange", onHidden);
        next(true);
        return true;
      },
      stop: function () { stop(null); },
      get active() { return active; },
      get focused() { return from; },
    };
  }

  root.ClearstreamIdle = { create: create, corners: corners, art: art };
})(window);
