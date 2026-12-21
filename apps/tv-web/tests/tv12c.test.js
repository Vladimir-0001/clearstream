// Day 12, apps 2 (clearstream-nas/docs/PLAY-NOW.md "Day 12: apps 2 (device QA)"): device QA 2's TV findings.
// D12-16: at 350 kbit/s the TV showed only its spinner for 25.7 s before the first frame (the slow words came only at
// the first stop after the picture), and that stop said the film needs 1.5 Mbit/s when it averages 1.08 Mbit/s.
// D12-15: the greyed-out Lower took the white look of a working item when the remote was on it.
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { tv, film } = require("./tv_harness.js");
const CS = require("../www/js/core.js");

const SEG = 4;
const VOD = "#EXTM3U\n#EXT-X-PLAYLIST-TYPE:VOD\n#EXT-X-TARGETDURATION:4\n" + Array.from({ length: 400 }, (_, i) => {
  const n = String(i).padStart(5, "0");
  return `#EXT-X-MAP:URI="init${n}.mp4?playback_token=t"\n#EXTINF:4.000000,\nseg${n}.m4s?playback_token=t\n`;
}).join("") + "#EXT-X-ENDLIST\n";
const FRAG_BITS = 2.2e6; // the fragments near the start: heavier than the film's average
const AVERAGE = 1.08e6, LENGTH = 1200.4; // Sandbox Long MKV Film: 20 minutes, 1.08 Mbit/s on average (QA)
const SMALL = "This film is already small. A lower quality wouldn't load any faster.";

const sessions = (r, i) => {
  const start = +/start=([\d.]+)/.exec(r.query)[1];
  const base = { session: `s${i}`, playlist: `/api/media/hls/s${i}/index.m3u8` };
  if (/quality=low/.test(r.query)) return { ...base, quality: "low", timeline: "event", start };
  return /native_vod=true/.test(r.query) ? { ...base, start: 0, timeline: "vod", quality: "auto" } : { ...base, start, timeline: "event", quality: "auto" };
};
const playlist = () => ({ status: 200, body: VOD });
// The greedy feed's fetches over a link of `kbit` kbit/s (quality9.test.js's link): headers 50 ms after the ask, then
// the bytes at that rate, a progress event each second.
function link(t, kbit) {
  t.ctx.CS.xhrFetch = (url, signal, progress) => new Promise((resolve) => {
    const bytes = /seg\d{5}\.m4s/.test(url) ? (FRAG_BITS * SEG) / 8 : 800;
    t.ctx.setTimeout(() => {
      const ms = Math.ceil((bytes * 8) / kbit), from = t.now();
      if (progress) progress(0);
      const tick = () => {
        const done = t.now() - from >= ms;
        if (progress) progress(Math.min(bytes, Math.round(((t.now() - from) * kbit) / 8)));
        if (done) resolve({ status: 200, data: { byteLength: bytes, slice() { return this; } } });
        else t.ctx.setTimeout(tick, Math.min(1000, ms - (t.now() - from)));
      };
      t.ctx.setTimeout(tick, Math.min(1000, ms));
    }, 50);
  });
}
// The film, its file `AVERAGE` bit/s over `LENGTH` s; `mode` as playback-info says (remux: the NAS copies it).
function sized(mode, info = {}) {
  const f = film(1, "Sandbox Long MKV Film");
  f.files[0].media.size = Math.round((AVERAGE * LENGTH) / 8);
  return { library: [f], position: 600, session: sessions, playlist,
    info: { mode, duration: LENGTH, audio: [{ language: "eng", default: true }], convertible: true, downloading: null, ...info } };
}
const lowAsks = (t) => t.sessions.filter((r) => /quality=low/.test(r.query));
const SLOW = "Your connection is slower than this film needs";
const FIRST = "Starting as soon as enough has loaded…", WAIT = "Waiting for more… Pause to let it load ahead.";
// The words with the link's measure (about 300 kbit/s here: the first second of a fragment reads low) of the film's 1.1.
const WORDS = (end) => new RegExp("^" + SLOW + " \\([23]\\d0\\skbit/\u2060s of 1\\.1\\sMbit/\u2060s\\)\\. " + end.replace(/[.…]/g, (c) => "\\" + c) + "$");

// ----- D12-16: the first frame's wait

test("D12-16: a long wait for the first frame says the link is slow, with the film's average as what it needs", async () => {
  const t = await tv(sized("remux"));
  link(t, 350);
  await t.open(1);
  await t.answer();
  await t.manifest(); // asked to play; no picture yet (the first 4 s fragment takes 25 s at 350 kbit/s)
  await t.advance(3000, { answer: false });
  assert.equal(t.note(), "", "not measured slow yet: under 4 s on its way");
  assert.ok(t.spinner());
  await t.advance(3000, { answer: false });
  // Was: the spinner alone for the whole 25 s.
  assert.match(t.note(), WORDS(FIRST), "the film's 1.08 Mbit/s, not its first fragments'");
  assert.ok(t.spinner(), "the spinner stays with the words");
  await t.advance(25000, { answer: false });
  assert.match(t.note(), WORDS(FIRST));
  assert.equal(lowAsks(t).length, 0, "words only: no step down before a first picture");
  await t.plays(600);
  assert.equal(t.note(), "", "the words go with the first frame");
});

test("D12-16: a conversion has no file average to go by: the words without speeds until a fragment finished", async () => {
  const t = await tv(sized("transcode"));
  link(t, 350);
  await t.open(1);
  await t.answer();
  await t.manifest();
  await t.advance(6000, { answer: false });
  assert.equal(t.note(), SLOW + ". " + FIRST);
});

test("D12-16: a viewer's pause before the first frame claims nothing", async () => {
  const t = await tv(sized("remux"));
  link(t, 350);
  await t.open(1);
  await t.answer();
  await t.manifest();
  t.video().pause();
  await t.advance(10000, { answer: false });
  assert.equal(t.note(), "");
});

test("D12-16: a stop after the picture says the film's average (1.1 Mbit/s), not its last fragments' 2.2", async () => {
  const t = await tv(sized("remux", { low_code: "not_lower", low_reason: SMALL })); // no step down: the words stay
  link(t, 350);
  await t.open(1);
  await t.answer();
  await t.manifest();
  await t.plays(600);
  t.video().readyState = 2;
  t.video().emit("waiting");
  await t.advance(6000, { answer: false });
  assert.match(t.note(), WORDS(WAIT));
  await t.advance(25000, { answer: false }); // the first fragment finished: 2.2 Mbit/s of film on the wire
  assert.match(t.note(), WORDS(WAIT),
    "was \"of 2.2 Mbit/s\": the first fragments are heavier than the film");
});

test("D12-16 core: filmRate and slowNeed", () => {
  assert.equal(CS.filmRate(162054000, 1200.4), 1.08e6);
  assert.equal(CS.filmRate(0, 1200), 0);
  assert.equal(CS.filmRate(1000, 0), 0);
  assert.equal(CS.slowNeed(null, 1e6), null, "a link that keeps up stays one");
  assert.deepEqual(CS.slowNeed({ have: 350e3, need: 1.5e6 }, 1.08e6), { have: 350e3, need: 1.08e6 }, "QA: 1.5 → the film's 1.08");
  assert.deepEqual(CS.slowNeed({ have: 350e3, need: 0 }, 1.08e6), { have: 350e3, need: 1.08e6 }, "before a fragment finished");
  // A file with sound tracks that don't play is bigger than what plays: the fragments' smaller figure stands.
  assert.deepEqual(CS.slowNeed({ have: 350e3, need: 0.9e6 }, 3e6), { have: 350e3, need: 0.9e6 });
  assert.deepEqual(CS.slowNeed({ have: 350e3, need: 1.5e6 }, 0), { have: 350e3, need: 1.5e6 }, "no average: as before");
});

// ----- D12-15: a focused greyed-out item still looks greyed out

// tv.css's own rules that style an element with exactly these classes (single compound class selectors), in cascade
// order: the winning value of each property, with :root's variables filled in.
function computed(classes) {
  const css = fs.readFileSync(path.join(__dirname, "..", "www", "css", "tv.css"), "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
  const vars = {};
  // Home and the profile picker have local inks. Neither is an ancestor of the player.
  const root = css.match(/:root\s*\{([^}]*)\}/)[1];
  for (const m of root.matchAll(/(--[\w-]+):\s*([^;]+);/g)) vars[m[1]] = m[2].trim();
  const won = {};
  let order = 0;
  for (const rule of css.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    order += 1;
    for (const sel of rule[1].split(",").map((x) => x.trim())) {
      if (!/^(\.[\w-]+)+$/.test(sel)) continue;
      const need = sel.slice(1).split(".");
      if (!need.every((c) => classes.includes(c))) continue;
      for (const decl of rule[2].split(";")) {
        const at = decl.indexOf(":");
        if (at < 0) continue;
        const prop = decl.slice(0, at).trim(), value = decl.slice(at + 1).trim().replace(/var\((--[\w-]+)\)/g, (_, v) => vars[v]);
        const key = prop === "background-color" ? "background" : prop;
        const rank = [need.length, order];
        if (!won[key] || rank[0] > won[key].rank[0] || (rank[0] === won[key].rank[0] && rank[1] >= won[key].rank[1])) won[key] = { value, rank };
      }
    }
  }
  return Object.fromEntries(Object.entries(won).map(([k, v]) => [k, v.value]));
}
function luminance(hex) {
  const n = parseInt(hex.slice(1), 16), c = [n >> 16, (n >> 8) & 255, n & 255].map((x) => {
    const v = x / 255;
    return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2];
}
const contrast = (a, b) => { const [x, y] = [luminance(a), luminance(b)].sort((p, q) => q - p); return (x + 0.05) / (y + 0.05); };

test("D12-15: the remote on the greyed-out Lower: it still looks greyed out, readable, with the focus ring", async () => {
  const t = await tv(sized("remux", { low_code: "not_lower", low_reason: SMALL }));
  link(t, 350);
  await t.open(1);
  await t.answer();
  await t.manifest();
  await t.plays(600);
  await t.key("down");
  t.H.nav.current = t.H.screens.player.el.querySelector(".osd-buttons").children.find((b) => /^Quality/.test(b.textContent));
  await t.key("ok");
  const items = t.H.screens.player.el.querySelector(".menu").querySelectorAll(".menu-item");
  assert.equal(items[0].classList.contains("is-focus"), true, "on Auto, the one on");
  await t.key("right"); // the harness lays siblings out left to right: the next item
  const lower = items[1];
  assert.equal(lower.classList.contains("is-focus"), true, "the remote is on Lower");
  assert.equal(lower.classList.contains("off"), true);
  const classes = ["menu-item", "off", "f", "is-focus"].filter((c) => lower.classList.contains(c));
  const focused = computed(classes), resting = computed(["menu-item", "off", "f"]), working = computed(["menu-item", "f", "is-focus"]);
  // Was: the white fill and dark ink of a working item (.menu-item.f.is-focus won over .menu-item.off).
  assert.notEqual(focused.background, working.background, "not the white fill of a working item");
  assert.equal(focused.color, resting.color, "the grey words of the greyed-out item");
  assert.ok(contrast(focused.color, focused.background) >= 4.5, "readable: " + contrast(focused.color, focused.background).toFixed(1));
  assert.match(computed(["f", "is-focus"])["box-shadow"], /0 0 0 6px #ffffff/, "the focus ring shows where the remote is");
  // A working item focused keeps its look.
  assert.equal(working.background, "#f4f4f7");
  assert.equal(working.color, "#0b0b0f");
});
