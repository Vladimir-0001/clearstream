// Static · Off Air. Only draw from elapsed time. No network, audio or player state.
(function () {
  "use strict";
  function frames() {
    const logo = new Path2D("M2 68h29c2 9 12 13 31 13 17 0 26-3 26-10 0-6-7-8-21-10L36 57Q21 55 13 50h82c14 4 22 11 22 22 0 19-21 28-56 28C23 100 4 89 2 68ZM9 45Q2 39 2 30C2 11 22 0 57 0c36 0 55 11 57 31H86c-2-8-12-12-30-12-16 0-25 3-25 10 0 5 6 7 19 9l33 4 15 3ZM150 2h118v22h-45v74h-28V24h-45ZM274 98 328 2h35l54 96h-31l-10-19h-62l-10 19Zm51-39h41l-21-38ZM423 2h118v22h-45v74h-28V24h-45ZM579 2h28v96h-28ZM760 38h-29c-3-10-14-16-30-16-21 0-34 10-34 28s13 28 34 28c16 0 27-6 30-16h29c-4 25-26 38-60 38-38 0-62-19-62-50S662 0 700 0c34 0 56 13 60 38Z");
    const ink = "#fffaf1";
    const bars = [ink, "#f2c476", "#8fd5a4", "#88c8ed", "#ff887b"];
    // One small sheet of analogue snow. Slide the sampling window rather than generating pixels every frame.
    const noise = document.createElement("canvas");
    noise.width = 512;
    noise.height = 288;
    const n = noise.getContext("2d");
    const pixels = n.createImageData(512, 288);
    let seed = 318;
    function rand() {
      seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
      return seed / 4294967296;
    }
    for (let i = 0; i < pixels.data.length; i += 4) {
      pixels.data[i] = pixels.data[i + 1] = pixels.data[i + 2] = 255;
      pixels.data[i + 3] = rand() * 255;
    }
    n.putImageData(pixels, 0, 0);
    function ease(x) {
      x = Math.max(0, Math.min(1, x));
      return x * x * (3 - 2 * x);
    }
    return function draw(c, w, h, t) {
      const unit = Math.min(w * .68, h * .76) / 760;
      const snap = ease((t - .52) / .31);
      const lock = ease((t - .73) / .44);
      const fade = 1 - ease((t - 1.61) / .35);
      const open = ease(t / .28);
      const width = w / unit, height = h / unit;
      seed = 104729 + Math.floor(t * 27);
      c.save();
      c.translate(w / 2, h / 2);
      c.scale(unit, unit);
      function rect(x, y, a, b, color, alpha) {
        c.globalAlpha = alpha;
        c.fillStyle = color;
        c.fillRect(x, y, a, b);
      }
      function halo(x, y, a, b, color, alpha) {
        c.save();
        c.translate(x, y);
        c.scale(a, b);
        const g = c.createRadialGradient(0, 0, 0, 0, 0, 1);
        g.addColorStop(0, color);
        g.addColorStop(1, "rgba(0,0,0,0)");
        rect(-1, -1, 2, 2, g, alpha);
        c.restore();
      }
      function snow(x, y, a, b, alpha) {
        c.globalAlpha = alpha;
        c.imageSmoothingEnabled = false;
        c.drawImage(noise, rand() * 96, rand() * 48, 410, 230, x, y, a, b);
      }
      rect(-width / 2, -height / 2, width, height, "#060609", 1);
      halo(-180, 0, 1040, 640, "#396f82", .21 * open);
      halo(250, 0, 730, 500, "#9d5442", .17 * open);
      const signal = 1 - lock;
      const line = ease(t / .15) * (1 - ease((t - .78) / .3));
      halo(0, 0, 620, 65, "#9adfff", .35 * line);
      // Five phosphor columns roll into the rounded screen, then draw out into a scan line.
      if (t < .87) {
        const a = (105 + 334 * snap) * ease(t / .15);
        const b = 2 + 78 * ease((t - .1) / .24) * (1 - snap);
        bars.forEach(function (color, i) {
          const x = (i - 2) * a * .4;
          halo(x, 0, a * .65, b * 3 + 24, color, .36 * line);
        });
        c.save();
        c.beginPath();
        c.moveTo(-a, 0);
        for (let i = 0; i < 4; i++) {
          c.bezierCurveTo(-a, -b * .95, -a * .95, -b, 0, -b);
          c.transform(0, b / (a || 1), -a / b, 0, 0, 0);
        }
        c.clip();
        bars.forEach(function (color, i) {
          const rise = ease((t - .1 - [2, 0, 3, 1, 4][i] * .035) / .2);
          const size = b * (.05 + .95 * rise);
          rect(-a + i * a * .4, -size, a * .4 + .6, 2 * size, color, .96);
        });
        rect(-a, b * .46, 2 * a, b * .54, "#080910", .78 * (1 - snap));
        rect(-a * .4, b * .46, a * .4, b * .54, ink, .8 * (1 - snap));
        snow(-a, -b, a * 2, b * 2, .33 * signal);
        for (let y = -78; y < 80; y += 4) rect(-a, y, 2 * a, 1.6, "#010109", .32);
        c.restore();
      }
      for (let j = 0; j < 58 && signal > 0; j++) {
        const drift = 1 - lock;
        const x = (rand() - .5) * (330 + snap * 950);
        const y = (rand() - .5) * (210 - snap * 70) * open;
        rect(x, y, 2 + rand() ** 5 * 142, .5 + rand() * 1.9, bars[j % 5], rand() * .58 * drift * open);
      }
      // A deflected scan resolves into the actual wordmark, with colour separation only during acquisition.
      if (t > .72) {
        const z = 1 + .065 * (1 - ease((t - .77) / .8));
        c.save();
        c.scale(z, z);
        c.translate(-380, -50);
        const reveal = ease((t - .72) / .34);
        const slices = lock < 1 ? 19 : 1;
        for (let j = 0; j < slices; j++) {
          const y = j * 100 / slices;
          if (Math.abs(y + 50 / slices - 50) > reveal * 51) continue;
          c.save();
          c.beginPath();
          c.rect(-125, y, 1010, 100 / slices + .45);
          c.clip();
          c.translate((rand() - .5) * 118 * signal, 0);
          function print(color, offset, alpha) {
            c.save();
            c.translate(offset, 0);
            c.fillStyle = color;
            c.globalAlpha = alpha;
            c.fill(logo, "evenodd");
            c.restore();
          }
          if (signal) {
            print(bars[3], -27 * signal, .87);
            print(bars[4], 27 * signal, .86);
          }
          print(ink, 0, .78 + .22 * lock);
          c.restore();
        }
        c.restore();
      }
      snow(-width / 2, -height / 2, width, height, .022 + .064 * line);
      rect(-width / 2, -height / 2, width, height, "#0a0a0c", 1 - fade);
      c.restore();
    };
  }
  // Mount a cold launch only. The session check, routing, sign-in and first paint run independently.
  const tv = location.pathname.indexOf("/tv/") === 0;
  const root = document.documentElement;
  if (document.hidden || root.classList.contains("warm") ||
      (location.hash && !/^#\/?(?:home)?$/.test(location.hash)) || /[?&](play|link|title)=/.test(location.search) ||
      !window.Path2D || !window.matchMedia || performance.now() > 1800) return;
  // The Android TV shell draws this intro natively while the page loads (apps/android README "Day 40").
  if (tv) try { if (window.ClearstreamShell.drawsIntro() === true) return; } catch (_) {}
  const still = matchMedia("(prefers-reduced-motion: reduce)");
  try {
    const key = tv ? "staticTVIntro" : "staticIntro";
    if (sessionStorage.getItem(key)) return;
    sessionStorage.setItem(key, "1");
  } catch (_) { return; }
  if (still.matches) return;

  const canvas = document.createElement("canvas");
  const events = ["pointerdown", "touchstart", "keydown", "wheel", "pagehide", "visibilitychange", "hashchange"];
  let stopped = false, frame, timer;
  function finish() {
    stopped = true;
    clearTimeout(timer);
    cancelAnimationFrame(frame);
    canvas.remove();
    events.forEach(function (type) { window.removeEventListener(type, finish, true); });
    window.removeEventListener("load", start);
    document.removeEventListener("DOMContentLoaded", start);
  }
  function start() {
    if (stopped || document.hidden || still.matches || !document.body) return finish();
    try {
      const ctx = canvas.getContext("2d");
      if (!ctx) return finish();
      // Mobile browsers can fire resize for the initial viewport right after mount.
      // Only stop when the size we actually drew for has changed.
      const width = innerWidth, height = innerHeight;
      const scale = Math.min(window.devicePixelRatio || 1, 1536 / Math.max(width, height));
      const w = canvas.width = Math.max(1, Math.round(width * scale));
      const h = canvas.height = Math.max(1, Math.round(height * scale));
      canvas.setAttribute("aria-hidden", "true");
      canvas.style.cssText = "position:fixed;left:0;top:0;width:100%;height:100%;z-index:2147483646;pointer-events:none";
      const draw = frames();
      const begin = performance.now();
      let last = -100;
      function tick() {
        const now = performance.now(), t = (now - begin) / 1000;
        if (stopped || t >= 1.96 || still.matches || document.hidden || width !== innerWidth || height !== innerHeight) return finish();
        frame = requestAnimationFrame(tick);
        if (now - last < 30) return;
        last = now;
        try {
          draw(ctx, w, h, t);
          if (t > 1.61) canvas.style.opacity = String((1.96 - t) / .35);
        } catch (_) { finish(); }
      }
      document.body.appendChild(canvas);
      tick();
    } catch (_) { finish(); }
  }
  events.forEach(function (type) { window.addEventListener(type, finish, {capture:true, passive:true}); });
  timer = setTimeout(finish, 3800);
  // The iPhone shell holds its launch image over the page until the WebView has loaded.
  if (window.ReactNativeWebView && document.readyState !== "complete") window.addEventListener("load", start);
  else if (document.body) start();
  else document.addEventListener("DOMContentLoaded", start);
})();
