// Static TV channels (bugfinder #257, clearstream-nas/docs/CHANNELS.md): put a channel on and something from the
// person's own library is already playing; Up/Down (or Channel +/-) flips, Back leaves. Every item starts at its
// beginning; a channel flipped back to carries on where it was left (kept on this TV only); nothing plays twice in an
// evening. The hard promise: a channel never touches the person's place. This player sends no place, no track pick
// and no finish (no PUT /api/playback at all); the server's channel mark (app/channels.py) is the backstop.
// Old TV browsers (Chromium 53): ES2016 only (strip23.test.js). Loaded before app.js, which calls mount(kit).
(function (root) {
  "use strict";
  const MIN_TITLES = 3, MIN_FILES = 6, TAG_MS = 3000, START_MS = 45000, STALL_MS = 25000, MISSES = 8;
  // Titles that roll on with no key pressed before the channel asks "Still watching?" (as the player's autoplay).
  const ROLLS = 2;
  // Batch 8 (docs/CHANNELS.md "The next title, ready"): AHEAD_S before a title ends, the server starts the one next
  // title of this channel (``/hls?channel=1&ahead=1``), so a converted film also follows with no long black. One title,
  // only while this channel plays, never when "Still watching?" comes next; let go (DELETE) on a flip, a leave, or
  // PRE_MS unused. POLL_MS: how often a start asks whether its first playlist is there.
  const AHEAD_S = 20, PRE_MS = 60000, POLL_MS = 250;
  const genre = (it, name) => !!(it.title && it.title.genres || []).some((g) => String(g).toLowerCase().indexOf(name) >= 0);
  // Mixed first: the one to sit down to. The rest by what a family library holds most of.
  const CHANNELS = [
    { id: "mixed", name: "Mixed", has: () => true, titles: 1, files: 3 },
    { id: "comedy", name: "Comedy", has: (it) => genre(it, "comedy") && !genre(it, "animation") },
    { id: "drama", name: "Drama", has: (it) => genre(it, "drama") },
    { id: "animation", name: "Animation", has: (it) => genre(it, "animation") },
    { id: "movies", name: "Movies", has: (it) => it.kind === "movie" },
  ];

  const videoFiles = (it) => (it.files || []).filter((f) => f.media && (!f.media.kind || f.media.kind === "video"));
  // The channels this library fills: a channel with too little in it is not shown.
  function lineup(items) {
    const usable = (items || []).filter((it) => (it.kind === "movie" || it.kind === "series") && videoFiles(it).length);
    return CHANNELS.map((c) => {
      const members = usable.filter(c.has);
      const files = members.reduce((n, it) => n + videoFiles(it).length, 0);
      return members.length >= (c.titles || MIN_TITLES) && files >= (c.files || MIN_FILES) ? { id: c.id, name: c.name, items: members } : null;
    }).filter(Boolean);
  }
  // The evening a moment belongs to: it ends at 5 in the morning.
  function evening(now) {
    const d = new Date(now - 5 * 3600 * 1000);
    return d.getFullYear() + "-" + (d.getMonth() + 1) + "-" + d.getDate();
  }
  function weighted(list, weight, rand) {
    const ws = list.map(weight), sum = ws.reduce((a, b) => a + b, 0);
    let r = rand() * sum;
    for (let i = 0; i < list.length; i++) { r -= ws[i]; if (r < 0) return list[i]; }
    return list[list.length - 1];
  }
  const order = (f) => (Number(f.season) || 0) * 10000 + (Number((f.episodes || [])[0]) || 0);
  const newest = (it) => videoFiles(it).reduce((m, f) => Math.max(m, Number(f.media.mtime) || 0), 0);
  // A file a browser plays as it is (MP4/WebM): a lean only, the server's playback-info says what converts.
  const plain = (f) => !!(f.media && f.media.browser_playable);
  // Something on this channel not played this evening (`skip`: played or dead), leaning to newer: the titles added
  // last, and a show's later episodes; and to files that play without conversion. Null when nothing is left.
  function pick(channel, skip, rand) {
    rand = rand || Math.random;
    const left = channel.items.map((it) => ({ it, files: videoFiles(it).filter((f) => !skip[f.media.id]) })).filter((c) => c.files.length);
    if (!left.length) return null;
    left.sort((a, b) => newest(a.it) - newest(b.it));
    const n = left.length;
    const chosen = weighted(left, (c) => (1 + 2 * left.indexOf(c) / Math.max(1, n - 1)) * (c.files.some(plain) ? 3 : 1), rand);
    const eps = chosen.files.slice().sort((a, b) => order(a) - order(b));
    const m = eps.length;
    const file = weighted(eps, (f) => { const k = eps.indexOf(f) / Math.max(1, m - 1); return (1 + 4 * k * k) * (plain(f) ? 3 : 1); }, rand);
    return { item: chosen.it, file, mid: file.media.id, t: 0 };
  }
  function label(item, file) {
    const name = item.name || (file.media && file.media.title) || "";
    const ep = (file.episodes || [])[0];
    return item.kind === "series" && file.season != null && ep != null ? name + " · S" + file.season + " E" + ep : name;
  }

  function mount(kit) {
    const H = kit.h, div = kit.div;
    // Its look is css/channels.css: the CSP (style-src 'self') drops a style element made here.
    const video = H("video", { playsinline: "" });
    const tagName = H("b"), tagTitle = H("span"), note = div({ class: "ch-note" });
    // "Still watching?" is read from a couch: big and white over the last title's picture, dimmed (css/channels.css).
    const askPic = H("img", { class: "ch-back", alt: "" });
    askPic.onerror = () => { askPic.removeAttribute("src"); };
    // Small up/down marks at the tag's edge say "flip" without words; they come and go with the tag.
    const tag = div({ class: "ch-tag" }, tagName, tagTitle, div({ class: "ch-flip", "aria-hidden": "true" }, H("i"), H("i")));
    const st = { on: false, list: [], idx: 0, seq: 0, cur: null, data: null, misses: 0, gen: 0, timer: 0, tagTimer: 0, touched: 0, saved: 0, bad: {},
      key: "", away: false, rolls: 0, asking: false, pre: null, lastMid: 0 };

    // The key is the person's at load(): a sign-out or a 401 mid-channel (another session) must not write this
    // evening under someone else's name or none (keep() checks the session too). Sign-out removes it (app.js).
    function load() {
      st.key = kit.user() ? "channels:" + kit.user() : "";
      const d = (st.key && kit.lsJson(st.key)) || {};
      const ev = evening(Date.now());
      st.data = d.ev === ev ? { ev, played: d.played || [], at: d.at || {}, last: d.last } : { ev, played: [], at: {}, last: d.last };
    }
    function keep() {
      st.saved = Date.now();
      if (st.key && st.key === "channels:" + kit.user() && kit.gen() === st.gen) kit.lsSet(st.key, JSON.stringify(st.data));
    }
    function skipped() {
      const s = Object.assign({}, st.bad);
      st.data.played.forEach((mid) => { s[mid] = true; });
      return s;
    }
    function say(text) {
      note.textContent = text || "";
      note.classList.remove("ask");
      askPic.classList.remove("on");
    }
    // The question over the picture of what just played: its backdrop when the library has one, else its own frame.
    function askLook(mid) {
      const item = mid && kit.lib.byMedia[mid];
      const file = item && videoFiles(item).filter((f) => f.media.id === mid)[0];
      const url = item && item.title && item.title.backdrop && kit.art ? kit.art(item.title.backdrop, 1920)
        : file ? "/api/media/" + mid + "/thumbnail?v=" + encodeURIComponent(file.media.mtime || "") : "";
      say("");
      if (url) { askPic.src = url; askPic.classList.add("on"); }
      note.classList.add("ask");
      note.appendChild(H("b", null, "Still watching?"));
      note.appendChild(H("span", null, "Press OK to carry on."));
    }
    function showTag(title) {
      const ch = st.list[st.idx];
      tagName.textContent = ch ? ch.name : "";
      tagTitle.textContent = title || "";
      tag.classList.add("on");
      clearTimeout(st.tagTimer);
      st.tagTimer = setTimeout(() => tag.classList.remove("on"), TAG_MS);
    }

    // Let go of what plays: its stream session too (DELETE, as the player's endHls), so it holds no slot.
    function drop() {
      st.seq++;
      const cur = st.cur;
      st.cur = null;
      if (!cur) return;
      if (cur.hls) { try { cur.hls.destroy(); } catch (e) { /* gone */ } }
      try { video.pause(); } catch (e) { /* gone */ }
      video.removeAttribute("src");
      try { video.load(); } catch (e) { /* gone */ }
      if (cur.session) kit.api("/api/media/hls/" + cur.session, { method: "DELETE" }).catch(() => {});
    }
    function dropPre() {
      const pre = st.pre;
      st.pre = null;
      if (pre && pre.session) kit.api("/api/media/hls/" + pre.session, { method: "DELETE" }).catch(() => {});
    }
    // The next title, on the server ahead: its stream started, its playlist read and its first fragment made (a
    // one-byte ask, which the server counts as no play). Refused (no free room: it never stops a stream), it is
    // simply not ready, and the title starts as any flip does.
    // The playlist's fragment holding second `at` (its first when 0).
    function fragAt(text, at) {
      let end = 0;
      let last = "";
      for (const l of text.split("\n")) {
        const m = /^#EXTINF:([\d.]+)/.exec(l);
        if (m) { end += parseFloat(m[1]); continue; }
        if (!l || l[0] === "#") continue;
        last = l;
        if (end > at) return l;
      }
      return last;
    }
    function prestart(cur) {
      cur.pre = true;
      const p = pick(cur.ch, skipped()) || pick(cur.ch, st.bad);
      if (!p || p.mid === cur.mid) return;
      const pre = st.pre = { ch: cur.ch, mid: p.mid, session: null, playlist: "", made: Date.now() };
      const live = () => st.on && st.pre === pre;
      CS.task(function* () {
        const info = yield kit.api("/api/media/" + p.mid + "/playback-info?channel=1");
        if (!live() || !info || info.mode === "unreadable" || info.downloading) return;
        // a server from before batch 8 never says "opening" and doesn't know ahead=1: at the account's two streams it
        // would stop this screen's own playing stream for it. The next title then starts at the end as before.
        if (typeof info.opening !== "number") return;
        pre.at = info.opening > 0 ? info.opening : 0; // a black opening: from its first real picture
        const s = yield kit.api("/api/media/" + p.mid + "/hls?start=" + pre.at.toFixed(2) + "&audio=0&native_vod=true&channel=1&ahead=1");
        if (!live() || s.timeline !== "vod") { kit.api("/api/media/hls/" + s.session, { method: "DELETE" }).catch(() => {}); return; }
        pre.session = s.session;
        pre.playlist = s.playlist; // usable from here: its first fragment is made on the first ask
        const res = yield fetch(s.playlist, { credentials: "same-origin" });
        if (!live() || !res.ok) return;
        const first = fragAt(yield res.text(), pre.at);
        if (first) yield fetch(s.playlist.replace(/[^/?]*(\?.*)?$/, "") + first, { credentials: "same-origin", headers: { Range: "bytes=0-0" } });
      }).catch(() => {});
    }
    function here() {
      if (!st.cur || !st.cur.started) return;
      const at = st.data.at[st.cur.ch.id];
      if (at && at.mid === st.cur.mid) at.t = Math.max(0, (st.cur.offset || 0) + (video.currentTime || 0));
    }
    function stop() {
      if (!st.on) return;
      here();
      drop();
      dropPre();
      st.on = false;
      clearInterval(st.timer);
      if (st.data) keep();
    }

    function tune(i) {
      here();
      drop();
      dropPre();
      st.idx = (i + st.list.length) % st.list.length;
      const ch = st.list[st.idx];
      st.data.last = ch.id;
      const at = st.data.at[ch.id];
      if (at && !st.bad[at.mid]) return start(ch, at.mid, at.t);
      next(ch);
    }
    function next(ch) {
      const p = pick(ch, skipped()) || pick(ch, st.bad); // all played this evening: play again rather than nothing
      if (!p) { delete st.data.at[ch.id]; showTag(""); say("Nothing on here right now."); return; }
      start(ch, p.mid, 0);
    }
    // One item on this channel, at `t` (0, or where this channel was left). Failures skip on quietly.
    function start(ch, mid, t, tries, pre) {
      drop();
      say("");
      st.asking = false;
      const seq = st.seq;
      const item = kit.lib.byMedia[mid];
      const file = item && videoFiles(item).filter((f) => f.media.id === mid)[0];
      if (!file) { st.bad[mid] = true; delete st.data.at[ch.id]; return next(ch); }
      const cur = st.cur = { ch, mid, offset: 0, session: null, hls: null, started: false, since: Date.now(), last: -1, moved: Date.now(), tries: tries || 0 };
      if (st.data.played.indexOf(mid) < 0) st.data.played.push(mid);
      if (st.data.played.length > 400) st.data.played.splice(0, st.data.played.length - 400);
      st.data.at[ch.id] = { mid, t };
      keep();
      showTag(label(item, file));
      const live = () => st.on && seq === st.seq && st.cur === cur;
      if (pre) { cur.session = pre.session; cur.vod = true; return attach(cur, pre.playlist, pre.at || 0); } // ready on the server: no asks
      CS.task(function* () {
        const info = yield kit.api("/api/media/" + mid + "/playback-info?channel=1");
        if (!live()) return;
        if (!info || info.mode === "unreadable" || info.downloading) return dead(cur);
        if (!t && info.opening > 0) t = info.opening; // a black opening: begin at the first real picture
        const s = yield kit.api("/api/media/" + mid + "/hls?start=" + t.toFixed(2) + "&audio=0&native_vod=true&channel=1");
        if (!live()) { kit.api("/api/media/hls/" + s.session, { method: "DELETE" }).catch(() => {}); return; }
        cur.session = s.session;
        cur.vod = s.timeline === "vod";
        cur.offset = cur.vod ? 0 : (isFinite(s.start) ? s.start : t);
        const deadline = Date.now() + START_MS;
        for (;;) {
          let res = null;
          try { res = yield fetch(s.playlist, { credentials: "same-origin" }); } catch (e) { /* offline: as a 503 */ }
          if (!live()) return;
          if (res && res.ok) break;
          if (res && res.status !== 503 && res.status !== 0) return dead(cur);
          if (Date.now() > deadline) return dead(cur);
          yield CS.delay(POLL_MS);
        }
        attach(cur, s.playlist, Math.max(0, t - cur.offset));
      }).catch((e) => {
        if (!live()) return;
        if (e && e.status === 409) { drop(); say(e.message || "Every stream of this account is in use."); return; }
        if (e && (e.status === 0 || e.status === 503 || e.status === 429)) return again(cur, 5000);
        dead(cur);
      });
    }
    // Small buffers and one video: little memory on a cheap stick, and no greedy loading that starves another viewer.
    function attach(cur, playlist, at) {
      cur.attached = Date.now();
      const mse = !!(root.Hls && root.Hls.isSupported && root.Hls.isSupported());
      if (mse) {
        const hls = cur.hls = new root.Hls({ enableWorker: false, startPosition: at, maxBufferLength: 12, maxBufferSize: 20 * 1000 * 1000,
          backBufferLength: 0, fragLoadingMaxRetry: 4, manifestLoadingMaxRetry: 2 });
        hls.on(root.Hls.Events.MANIFEST_PARSED, () => { if (st.cur === cur) video.play().catch(() => {}); });
        hls.on(root.Hls.Events.ERROR, (ev, d) => { if (d && d.fatal && st.cur === cur) again(cur, 1000); });
        hls.loadSource(playlist);
        hls.attachMedia(video);
      } else {
        video.src = playlist;
        video.addEventListener("loadedmetadata", function seek() {
          video.removeEventListener("loadedmetadata", seek);
          if (st.cur !== cur) return;
          if (at > 1) video.currentTime = at;
          video.play().catch(() => {});
        });
      }
    }
    // A lost stream (a restart, the network): once more where it was, quietly; a second loss skips on.
    function again(cur, ms) {
      if (st.cur !== cur) return;
      const t = cur.started ? cur.offset + (video.currentTime || 0) : (st.data.at[cur.ch.id] || {}).t || 0;
      if (cur.tries >= 2) return dead(cur);
      drop();
      const seq = st.seq;
      setTimeout(() => { if (st.on && st.seq === seq) start(cur.ch, cur.mid, t, cur.tries + 1); }, ms);
    }
    function dead(cur) {
      if (st.cur !== cur) return;
      st.bad[cur.mid] = true;
      delete st.data.at[cur.ch.id];
      if (++st.misses > MISSES) { drop(); say("Nothing plays right now."); return; }
      next(cur.ch);
    }
    video.addEventListener("playing", () => {
      const cur = st.cur;
      if (!cur || cur.started) return;
      cur.started = true;
      st.misses = 0;
      // The tag's 3 s count from the picture, not the press: a slow start must not fade it before anyone sees it.
      if (tag.classList.contains("on")) {
        clearTimeout(st.tagTimer);
        st.tagTimer = setTimeout(() => tag.classList.remove("on"), TAG_MS);
      }
      warmNeighbours();
    });
    video.addEventListener("ended", () => {
      const cur = st.cur;
      if (!cur) return;
      delete st.data.at[cur.ch.id];
      // Nobody has pressed a key for a while (asleep, or the TV left on): ask, as the player does, rather than play
      // title after title all night. OK or Play carries on; Up/Down flips as usual.
      if (st.rolls >= ROLLS) { ask(); return; }
      st.rolls++;
      const pre = st.pre;
      st.pre = null;
      if (pre && pre.ch === cur.ch && pre.playlist && !st.bad[pre.mid]) return start(cur.ch, pre.mid, 0, 0, pre);
      if (pre && pre.session) kit.api("/api/media/hls/" + pre.session, { method: "DELETE" }).catch(() => {});
      next(cur.ch);
    });
    // st.lastMid: what played last, kept across a trip to the back so a question that comes back keeps its picture.
    function ask() { if (st.cur) st.lastMid = st.cur.mid; drop(); dropPre(); st.asking = true; showTag(""); askLook(st.lastMid); }
    // The neighbours are ready in a light way: their next pick chosen and its playback-info asked (no flags: it
    // neither marks nor starts anything), no stream, no second video. A pick the server would convert, or that is
    // still downloading, gets one other pick asked about, taken only if that one plays as it is: a flip starts
    // faster on a whole file that needs no conversion. At most two light asks per neighbour.
    const heavy = (info) => !info || info.mode === "transcode" || info.mode === "unreadable" || !!info.downloading;
    function warmNeighbours() {
      [st.idx + 1, st.idx - 1].forEach((i) => {
        const ch = st.list[(i + st.list.length) % st.list.length];
        if (!ch || ch === st.list[st.idx] || st.data.at[ch.id]) return;
        const p = pick(ch, skipped());
        if (!p) return;
        st.data.at[ch.id] = { mid: p.mid, t: 0 };
        const still = (mid) => st.on && !(st.cur && st.cur.ch === ch) && st.data.at[ch.id] && st.data.at[ch.id].mid === mid && !st.data.at[ch.id].t;
        kit.api("/api/media/" + p.mid + "/playback-info").then((info) => {
          if (!heavy(info) || !still(p.mid)) return;
          const skip = skipped();
          skip[p.mid] = true;
          const q = pick(ch, skip);
          if (!q) return;
          return kit.api("/api/media/" + q.mid + "/playback-info").then((other) => {
            if (heavy(other) || !still(p.mid)) return;
            st.data.at[ch.id] = { mid: q.mid, t: 0 };
            keep();
          });
        }).catch(() => {});
      });
    }
    function tick() {
      if (!st.on) return;
      if (kit.gen() !== st.gen || !el().classList.contains("active")) { stop(); return; }
      const now = Date.now(), cur = st.cur;
      if (!st.asking && now - st.touched > 60000) { st.touched = now; kit.who.touch(); } // in use, as the player is
      if (!cur) return;
      // a load that never starts (no manifest, no picture): once more, then skip on
      if (!cur.started) { if (cur.attached && now - cur.attached > START_MS) again(cur, 0); return; }
      if (st.pre && now - st.pre.made > PRE_MS) dropPre(); // made, then not played (paused near the end): let go
      if (video.paused) return;
      if (video.currentTime !== cur.last) { cur.last = video.currentTime; cur.moved = now; }
      else if (now - cur.moved > STALL_MS) { again(cur, 0); return; } // a picture that stopped moving
      if (now - st.saved > 30000) { here(); keep(); }
      const left = (video.duration || 0) - (video.currentTime || 0);
      // only on a whole-film (native VOD) playlist: a growing one is "near its end" in the middle of the film
      if (cur.vod && !cur.pre && !st.pre && st.rolls < ROLLS && isFinite(left) && left > 0 && left <= AHEAD_S) prestart(cur);
    }

    // Leave and return: a TV turned off (webOS/Tizen keep the page running) or an app sent to the back (Android
    // pauses the video) stops the channel: the spot is kept (here/keep) and the stream session let go (drop). Back
    // in front with Channels still on screen, it tunes the same channel at that spot, after Who's watching? if asked.
    // A return is not a key: it keeps the titles-without-a-key count, and a "Still watching?" that was up stays up
    // with nothing playing (a display that hides the page to save power must not start a picture by itself).
    const hidden = () => !!(document.hidden || document.webkitHidden);
    function away() {
      if (hidden()) { if (st.on) { stop(); st.away = true; } return; }
      if (!st.away) return;
      if (!el().classList.contains("active") || kit.gen() !== st.gen) { st.away = false; return; }
      if (kit.busy()) { setTimeout(away, 1000); return; }
      st.away = false;
      open({ rolls: st.rolls, asking: st.asking });
    }
    document.addEventListener("visibilitychange", away);
    document.addEventListener("webkitvisibilitychange", away);
    function leave() { st.away = false; stop(); }

    // `back`: a return from the back (away), carrying the count and the question; a show by a key starts afresh.
    function open(back) {
      stop();
      st.rolls = back ? back.rolls : 0;
      st.asking = false;
      kit.add(def.el, video);
      kit.add(def.el, askPic);
      kit.add(def.el, tag);
      kit.add(def.el, note);
      say("");
      st.on = true;
      st.gen = kit.gen();
      st.misses = 0;
      st.bad = {};
      st.touched = Date.now();
      st.timer = setInterval(tick, 2000);
      load();
      kit.loadLibrary().then(() => {
        if (!st.on) return;
        st.list = lineup(kit.lib.items);
        if (!st.list.length) { say("Channels fill up as your library grows."); return; }
        const last = st.list.map((c) => c.id).indexOf(st.data.last);
        if (back && back.asking) { st.idx = last < 0 ? 0 : last; ask(); return; }
        tune(last < 0 ? 0 : last);
      }).catch(() => { if (st.on) say("Can’t reach the server."); });
    }
    const def = kit.screen("channels", {
      show() { open(null); },
      hide: leave,
      left: leave, // any other screen shown (a tab, the player, sign-in): stop at once, sound included
      resume() { if (!st.on) def.show(); },
      onKey(action) {
        if (!st.on) return false;
        st.rolls = 0;
        if (st.asking && (action === "ok" || action === "play" || action === "playpause")) { if (st.list.length) next(st.list[st.idx]); return true; }
        if (action === "up" || action === "pageup") { if (st.list.length) tune(st.idx + 1); return true; }
        if (action === "down" || action === "pagedown") { if (st.list.length) tune(st.idx - 1); return true; }
        if (action === "ok" || action === "info") { if (st.cur) showTag(tagTitle.textContent); return true; }
        if (action === "play" || action === "pause" || action === "playpause") {
          if (video.paused) video.play().catch(() => {}); else video.pause();
          return true;
        }
        // Left/Right do nothing on a channel (it's TV: no seeking); Back leaves (back() hides: stop).
        return action !== "back";
      },
    });
    const el = () => def.el;

    // Static Play: a title sent from a phone beats a channel. While one plays the TV counts as free (idle, no
    // player), and the send stops the channel, goes Home and plays as usual, its place saved normally.
    const tv = root.ClearstreamTv && root.ClearstreamTv.screens;
    const watching = () => st.on && el().classList.contains("active") && !kit.busy();
    if (tv) {
      root.ClearstreamTv.screens = Object.assign({}, tv, {
        idle: () => tv.idle() || watching(),
        player: () => (watching() ? null : tv.player()),
        open: function () {
          if (watching()) { stop(); kit.openTab("home"); }
          return tv.open.apply(null, arguments);
        },
      });
    }
    return { stop, state: st };
  }

  root.ClearstreamChannels = { CHANNELS, lineup, pick, evening, label, mount };
})(window);
