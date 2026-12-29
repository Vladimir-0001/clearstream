// Clearstream TV: logic without the DOM (keys, spatial navigation, the greedy feed, resume and next
// episode). Plain ES2016 so it runs unchanged on Chromium 53 (webOS 4, Tizen 4) and in node --test.
// No async/await (Chromium 55), no object spread, no optional chaining: `task()` runs generators instead.
(function (root, factory) {
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.CS = factory();
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  const MB = 1024 * 1024, GB = 1024 * MB;

  // ---------- generators as async functions ----------
  // task(function* () { const x = yield promise; ... }) returns a promise, like an async function.
  function task(gen, self) {
    return new Promise((resolve, reject) => {
      const it = gen.call(self);
      function step(method, arg) {
        let r;
        try { r = it[method](arg); } catch (e) { reject(e); return; }
        if (r.done) { resolve(r.value); return; }
        Promise.resolve(r.value).then((v) => step("next", v), (e) => step("throw", e));
      }
      step("next");
    });
  }
  const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

  // ---------- remote keys ----------
  // webOS: Back 461. Tizen: Back 10009 and media keys in the 10xxx range (after tizen.tvinputdevice.registerKey).
  // Keyboards and other TV browsers: Escape / Backspace. Codes are matched before `key` names because old
  // TV browsers report key "Unidentified".
  const KEY_CODES = {
    37: "left", 38: "up", 39: "right", 40: "down", 13: "ok", 29443: "ok", 65376: "ok",
    461: "back", 10009: "back", 27: "back", 8: "back",
    415: "play", 19: "pause", 10252: "playpause", 179: "playpause", 413: "stop", 178: "stop",
    417: "ff", 412: "rw", 228: "ff", 227: "rw",
    10233: "next", 10232: "prev", 176: "next", 177: "prev",
    33: "pageup", 34: "pagedown", 427: "pageup", 428: "pagedown",
    403: "red", 404: "green", 405: "yellow", 406: "blue", 457: "info",
  };
  const KEY_NAMES = {
    ArrowLeft: "left", ArrowUp: "up", ArrowRight: "right", ArrowDown: "down", Enter: "ok", Escape: "back",
    GoBack: "back", BrowserBack: "back", MediaPlay: "play", MediaPause: "pause", MediaPlayPause: "playpause",
    MediaStop: "stop", MediaFastForward: "ff", MediaRewind: "rw", MediaTrackNext: "next",
    MediaTrackPrevious: "prev", PageUp: "pageup", PageDown: "pagedown",
  };
  // `typing`: a text field has focus, so Backspace edits instead of going back.
  function keyAction(e, typing) {
    const code = e.keyCode || e.which || 0;
    if (typing && code === 8) return null;
    if (code >= 48 && code <= 57 && !e.ctrlKey && !e.altKey) return "digit";
    return KEY_CODES[code] || KEY_NAMES[e.key] || null;
  }
  // Day 24 (docs/PLAY-NOW.md "Day 24: a held OK acts once"): these act once per press; arrows, channel, ff/rw and
  // digits repeat while held.
  const ONCE_KEYS = { ok: 1, back: 1, play: 1, pause: 1, playpause: 1, stop: 1, next: 1, prev: 1, info: 1, red: 1, green: 1, yellow: 1, blue: 1 };
  // press(): true for a held key's repeat: it says so (`repeat`), or this TV sends releases and this key had none
  // since its last keydown, under 750 ms ago (PRESS_GAP_MS: longer than a remote's first repeat takes, so a release
  // lost costs one press at most; some webOS and Tizen remotes repeat with `repeat` false).
  function PressGate(now) { this.now = now || Date.now; this.upSeen = false; this.key = null; this.at = 0; }
  PressGate.prototype.press = function (action, repeat) {
    const t = this.now(), held = !!repeat || (this.upSeen && action !== null && this.key === action && t - this.at < 750);
    this.key = action;
    this.at = t;
    return held;
  };
  PressGate.prototype.release = function (action) {
    this.upSeen = true;
    if (this.key === action) this.key = null;
  };
  // Media keys Tizen delivers only after registration (Back and arrows always arrive).
  const TIZEN_KEYS = ["MediaPlayPause", "MediaPlay", "MediaPause", "MediaStop", "MediaFastForward",
    "MediaRewind", "MediaTrackNext", "MediaTrackPrevious", "ColorF0Red", "ColorF1Green", "ColorF2Yellow",
    "ColorF3Blue", "ChannelUp", "ChannelDown", "Info", "0", "1", "2", "3", "4", "5", "6", "7", "8", "9"];

  function platformOf(ua, win) {
    win = win || {};
    if (win.tizen || /Tizen/i.test(ua)) return "tizen";
    if (win.webOSSystem || win.PalmSystem || /Web0S|webOS|NetCast/i.test(ua)) return "webos";
    return "browser";
  }

  // ---------- spatial navigation ----------
  // Picks the element to focus when moving `dir` from rect `from`. Candidates must lie in that direction;
  // the score favours the nearest one along the axis and punishes sideways offset twice as much, so a
  // card directly below wins over a closer one diagonally. Rects: {left, top, width, height}.
  // Up/down only consider the nearest band of candidates (the next row), so a short row is never
  // skipped for a better-aligned card two rows away.
  // Left/right only consider candidates beside `from` (their heights overlap): past the end of a row the focus stays
  // put instead of jumping up or down into another row (day 39 D-pad sweep, docs/TV-FINDING-AND-PLAYER.md).
  function pickNext(from, candidates, dir) {
    const fx = from.left + from.width / 2, fy = from.top + from.height / 2;
    if (dir === "up" || dir === "down") {
      let nearest = Infinity;
      const gaps = candidates.map((c) => {
        const r = c.rect;
        const centre = dir === "up" ? fy - (r.top + r.height / 2) : (r.top + r.height / 2) - fy;
        const gap = centre <= 1 ? Infinity : Math.max(0, dir === "up" ? from.top - (r.top + r.height) : r.top - (from.top + from.height));
        if (gap < nearest) nearest = gap;
        return gap;
      });
      if (nearest === Infinity) return null;
      const band = Math.max(40, from.height * 0.5);
      candidates = candidates.filter((c, i) => gaps[i] <= nearest + band);
    }
    let best = null, bestScore = Infinity;
    for (let i = 0; i < candidates.length; i++) {
      const c = candidates[i], r = c.rect;
      const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
      let main, cross, overlap;
      if (dir === "left" || dir === "right") {
        main = dir === "left" ? from.left - (r.left + r.width) : r.left - (from.left + from.width);
        const centre = dir === "left" ? fx - cx : cx - fx;
        if (centre <= 1) continue;
        main = Math.max(0, main);
        overlap = Math.min(from.top + from.height, r.top + r.height) - Math.max(from.top, r.top);
        if (overlap <= 0) continue;
        cross = 0;
      } else {
        main = dir === "up" ? from.top - (r.top + r.height) : r.top - (from.top + from.height);
        const centre = dir === "up" ? fy - cy : cy - fy;
        if (centre <= 1) continue;
        main = Math.max(0, main);
        overlap = Math.min(from.left + from.width, r.left + r.width) - Math.max(from.left, r.left);
        cross = overlap > 0 ? Math.abs(cx - fx) * 0.25 : Math.abs(cx - fx);
      }
      const score = main + cross * 2;
      if (score < bestScore) { bestScore = score; best = c; }
    }
    return best;
  }

  // Horizontal rail: keep the focused card at the left edge (as Netflix's TV app does) without
  // sliding past the last card. Returns the rail's translateX offset (positive pixels).
  function railOffset(index, step, count, visible) {
    const max = Math.max(0, count * step - visible);
    return Math.max(0, Math.min(index * step, max));
  }

  // ---------- formatting ----------
  function fmtTime(seconds) {
    seconds = Math.max(0, Math.floor(seconds || 0));
    const h = Math.floor(seconds / 3600), m = Math.floor((seconds % 3600) / 60), s = seconds % 60;
    const ss = s < 10 ? "0" + s : String(s);
    if (h) return h + ":" + (m < 10 ? "0" + m : m) + ":" + ss;
    return m + ":" + ss;
  }
  function fmtBytes(n) {
    if (!n || n < 0) return "0 MB";
    if (n >= GB) return (n / GB).toFixed(n >= 10 * GB ? 0 : 1) + " GB";
    return Math.round(n / MB) + " MB";
  }
  const ISO639 = { eng: "en", swe: "sv", rus: "ru", fre: "fr", fra: "fr", ger: "de", deu: "de", ita: "it",
    spa: "es", jpn: "ja", kor: "ko", chi: "zh", zho: "zh", por: "pt", pol: "pl", dut: "nl", nld: "nl",
    dan: "da", nor: "no", fin: "fi", tur: "tr", hin: "hi", ara: "ar", cze: "cs", ces: "cs", hun: "hu",
    gre: "el", ell: "el", heb: "he" };
  const LANGS = { en: "English", sv: "Swedish", ru: "Russian", fr: "French", de: "German", it: "Italian",
    es: "Spanish", ja: "Japanese", ko: "Korean", zh: "Chinese", pt: "Portuguese", pl: "Polish", nl: "Dutch",
    da: "Danish", no: "Norwegian", fi: "Finnish", tr: "Turkish", hi: "Hindi", ar: "Arabic", cs: "Czech",
    hu: "Hungarian", el: "Greek", he: "Hebrew" };
  function languageName(code) {
    const c = (code || "").toLowerCase();
    const tag = ISO639[c] || c;
    if (!tag || tag === "und") return "";
    return LANGS[tag] || code;
  }
  // "French · 5.1", not "fra · AC3 · 6ch".
  function audioLabel(a, i) {
    const layout = { 1: "Mono", 2: "Stereo", 3: "2.1", 4: "4.0", 5: "5.0", 6: "5.1", 7: "6.1", 8: "7.1" }[a.channels] ||
      (a.channels ? a.channels + " ch" : "");
    const name = /comment/i.test(a.title || "") ? "Commentary" : (languageName(a.language) || a.title || "Track " + (i + 1));
    return [name, layout].filter(Boolean).join(" · ");
  }

  // Day 9 follow-up (U9-4; docs/PLAY-NOW.md "Day 9 follow-up: apps"): the soundtrack the viewer chose goes on to the
  // next episode by what it is (language, then title), never by its place: track 1 of one episode can be another
  // language in the next. `want` is audioWant(track) of the chosen one.
  function languageTag(code) {
    const c = String(code || "").split(/[-_]/)[0].toLowerCase(); // "en-US" is English, as the web player's sameLanguage
    const tag = ISO639[c] || c;
    return tag === "und" ? "" : tag;
  }
  function audioWant(track) {
    if (!track) return null;
    return { language: languageTag(track.language), title: String(track.title || "") };
  }
  // The index of the track that answers `want` in `tracks`, or -1: the web player's rule (app.js openPlayer `audioFor`,
  // docs/IOS-PLAYBACK.md "Day 9 follow-up"). The same language and title first. A commentary, or a pick with no
  // language, matches only so (a track with no language, by its title). Else the same language, never a commentary,
  // its default track first.
  function pickAudio(tracks, want) {
    if (!want || !tracks || !tracks.length) return -1;
    const lower = (text) => String(text || "").trim().toLowerCase();
    const same = (t) => (want.language ? languageTag(t.language) === want.language : !languageTag(t.language));
    for (let i = 0; i < tracks.length; i++) if (same(tracks[i]) && lower(tracks[i].title) === lower(want.title)) return i;
    if (/comment/i.test(want.title) || !want.language) return -1;
    const near = [];
    tracks.forEach((t, i) => { if (same(t) && !/comment/i.test(t.title || "")) near.push(i); });
    const byDefault = near.filter((i) => tracks[i].default);
    return byDefault.length ? byDefault[0] : near.length ? near[0] : -1;
  }
  // What the viewer reads when the next episode has no track in the chosen language (pickAudio said -1) and plays
  // `index` instead: the web player's words. Nothing when the track playing is in that language anyway, and nothing
  // when a track names no language: it may be the one wanted, so nothing is claimed.
  function audioMissing(tracks, want, index) {
    if (!want || !want.language || !tracks || !tracks.length) return "";
    if (tracks.some((t) => !languageTag(t.language))) return "";
    if (tracks[index] && languageTag(tracks[index].language) === want.language) return "";
    const playing = tracks[index] ? languageName(tracks[index].language) : "";
    return "This episode has no " + languageName(want.language) + " audio track. Playing " + (playing || "its own soundtrack") + ".";
  }

  // Catalog text sometimes arrives HTML-escaped ("O&apos;Dea"); it is shown with textContent, so decode.
  const ENTITIES = { amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: "\u00a0" };
  function decodeEntities(text) {
    return String(text == null ? "" : text).replace(/&(#x[0-9a-f]+|#\d+|[a-z]+);/gi, (m, e) => {
      if (e.charAt(0) === "#") {
        const code = e.charAt(1).toLowerCase() === "x" ? parseInt(e.slice(2), 16) : parseInt(e.slice(1), 10);
        return code > 0 && code < 0x110000 ? String.fromCodePoint(code) : m;
      }
      return Object.prototype.hasOwnProperty.call(ENTITIES, e.toLowerCase()) ? ENTITIES[e.toLowerCase()] : m;
    });
  }

  // ---------- resume ----------
  // The newer of the server's position and an unsent local checkpoint, judged on the server's clock.
  function pickProgress(server, local, nowMs) {
    server = server || { position: 0, duration: 0, updated_at: 0 };
    const offset = server.server_time ? server.server_time * 1000 - nowMs : 0;
    const serverNow = (nowMs + offset) / 1000;
    if (local && local.deviceTime) local = Object.assign({}, local, { updated_at: local.updated_at + offset / 1000 });
    if (local && isFinite(local.position) && local.position >= 0 && isFinite(local.duration) && local.duration > 0 &&
        local.position <= local.duration && isFinite(local.updated_at) && local.updated_at > (server.updated_at || 0) &&
        local.updated_at <= serverNow + 60 && local.updated_at > serverNow - 7 * 86400) {
      return { progress: local, offset, source: "local" };
    }
    return { progress: server, offset, source: "server" };
  }
  // Where Play starts: the saved point unless the title is (nearly) finished or barely started.
  function resumePoint(progress, duration) {
    const total = duration || (progress && progress.duration) || 0;
    const pos = (progress && progress.position) || 0;
    if (!total || pos < 5 || pos >= total * 0.95) return 0;
    return Math.max(0, pos - 3); // a few seconds of context
  }
  // Day 18 (clearstream-nas/docs/PLAY-NOW.md "Day 18: apps", item 3): the player's Up next card, the last UP_NEXT_LEFT
  // seconds of an episode over UP_NEXT_MIN with a next one (onTime), and the point it saves. Once that card is due the
  // episode is watched: the save is its end, as the web player's watchPoint at the credits, so a close in the card counts
  // as finished without the server moving the point (docs/EPISODES.md "Day 17: finished at the credits"). Never before
  // FINISH_FLOOR of the runtime (the server's floor), so a short episode isn't finished at 75 %.
  const UP_NEXT_LEFT = 25, UP_NEXT_MIN = 60, FINISH_FLOOR = 0.85;
  // Day 19 (clearstream-nas/docs/PLAY-NOW.md "Day 19: apps", item 3): where the server found the closing credits
  // (GET /api/media/ID/credits `start`, asked once CREDITS_ASK_LEFT before the end), the card comes there instead, by
  // the web's rule (app.js upNextFrom; the server's playback.py CREDITS_MIN_LEFT/CREDITS_MAX_LEFT, UP_NEXT_MIN_RUNTIME):
  // an episode over 120 s whose credits start 10 to 600 s before its end and not before FINISH_FLOOR. Anything else
  // (none found, not asked yet, an older server): day 18's last UP_NEXT_LEFT seconds.
  const CREDITS_ASK_LEFT = 660;
  function creditsUsable(end, creditsAt) {
    return typeof creditsAt === "number" && isFinite(creditsAt) && end > 120 && creditsAt <= end - 10 &&
      end - creditsAt <= 600 && creditsAt >= end * FINISH_FLOOR;
  }
  function upNextDue(t, end, creditsAt) {
    if (creditsUsable(end, creditsAt)) return t >= creditsAt;
    return end > UP_NEXT_MIN && end - t < UP_NEXT_LEFT;
  }
  function watchPoint(t, end, next, creditsAt) {
    const at = Math.min(t, end);
    return next && upNextDue(at, end, creditsAt) && at >= end * FINISH_FLOOR ? end : at;
  }

  // ---------- episodes ----------
  const EPISODE = /(?:^|[^a-z0-9])s(\d{1,2})[ ._-]*e(\d{1,3})|(?:^|[^0-9])(\d{1,2})x(\d{2,3})(?:[^0-9]|$)/i;
  // Season and episode of a library file: the server's match when it has metadata, else the file name.
  function episodeOf(file) {
    if (file && file.season != null && file.episodes && file.episodes.length) {
      return { season: file.season, episode: file.episodes[0] };
    }
    const path = file && file.media ? (file.media.rel_path || file.media.title || "") : "";
    const name = path.split("/").pop();
    const m = EPISODE.exec(name);
    if (!m) return null;
    return m[1] ? { season: +m[1], episode: +m[2] } : { season: +m[3], episode: +m[4] };
  }
  // An episode's heading ("S2 E1", then " · its title" when /display names it; day 9 follow-up). Day 14 (docs/PLAY-NOW.md
  // "Day 14: apps" item 4): one form for an episode everywhere on the TV and on Android, the web sheet's "S2 E1"
  // (app.js epShort). Continue watching and the player said the server's "S2 · E1 · …", the title page "S2 E1 · …".
  // Day 27 (lean): that heading is episodeShort (below) itself; its one-line alias episodeHeading went.
  // Day 14: the server's `display.subtitle` ("S2 · E1 · Second Thoughts") in that form: "S2 E1 · Second Thoughts". Only
  // a leading "S<n> · E<n>" changes; a film's words, a title alone or no words stay as they are.
  function episodeText(text) {
    return typeof text === "string" ? text.replace(/^S(\d+) · E(\d+)(?=$| )/, "S$1 E$2") : text;
  }
  // Day 11 (U11-5; docs/PLAY-NOW.md "Day 11: TV page"): the title page's main button in the web sheet's form
  // (app.js renderPrimary, docs/EPISODES.md "Day 10"): "S2 E2", then " · 0:54", the saved point floored as fmtClock
  // does. A film has no episode: "from 1:02:05". The TV said "S2 · E2 · from 0:51", its player's start.
  function episodeShort(ep) {
    return "S" + ep.season + " E" + ep.episode;
  }
  function resumeLabel(label, position) {
    if (!(position > 0)) return label || "";
    return label ? label + " · " + fmtTime(position) : "from " + fmtTime(position);
  }
  // Day 12 (U12-5; docs/PLAY-NOW.md "Day 12: TV page"): a show's episodes on disk in the web's words (app.js
  // episodeCount and libraryEpisodes, docs/EPISODES.md): specials named apart, "6 episodes + 1 special". The TV
  // counted files ("7 episodes", the special and a second copy included). `inventory`: the show's list
  // (/api/library/series/ID/episodes); its `summary` counts once it's in, else the files' distinct episodes.
  function episodeCount(count) {
    const episodes = (count && count.episodes) || 0, specials = (count && count.specials) || 0;
    const many = (n, one, more) => n + " " + (n === 1 ? one : more);
    return [episodes || !specials ? many(episodes, "episode", "episodes") : null, specials ? many(specials, "special", "specials") : null]
      .filter(Boolean).join(" + ");
  }
  function libraryEpisodes(files, inventory) {
    const sum = inventory && inventory.summary;
    if (sum && typeof sum.ready === "number") return { episodes: sum.ready, specials: sum.specials_ready || 0 };
    const regular = {}, special = {};
    (files || []).forEach((f) => {
      const ep = episodeOf(f);
      if (!ep) return;
      const numbers = f.season != null && f.episodes && f.episodes.length ? f.episodes : [ep.episode];
      numbers.forEach((n) => { (ep.season > 0 ? regular : ep.season === 0 ? special : {})[ep.season + ":" + n] = true; });
    });
    return { episodes: Object.keys(regular).length, specials: Object.keys(special).length };
  }
  function sortedEpisodes(files) {
    const out = [];
    (files || []).forEach((f) => {
      const ep = episodeOf(f);
      if (ep && ep.season > 0) out.push({ file: f, season: ep.season, episode: ep.episode });
    });
    out.sort((a, b) => a.season - b.season || a.episode - b.episode || a.file.media.size - b.file.media.size);
    return out;
  }
  // The library file of the episode after the one in `mediaId`, or null.
  function nextEpisodeFile(files, mediaId) {
    const list = sortedEpisodes(files);
    let at = -1;
    for (let i = 0; i < list.length; i++) if (list[i].file.media.id === mediaId) at = i;
    if (at < 0) return null;
    const cur = list[at];
    for (let i = at + 1; i < list.length; i++) {
      const e = list[i];
      if (e.season > cur.season || (e.season === cur.season && e.episode > cur.episode)) return e;
    }
    return null;
  }
  // Day 8: the server's next episode on the NAS (/display `next`: {media_id, season, episode, last, title, subtitle};
  // docs/EPISODES.md "Day 8: server") in nextEpisodeFile's shape, with the library's own file when the TV has it, and
  // the heading for the player (`display`). Null for none, an older server, or this same file.
  function nextFromDisplay(next, mediaId, byMedia) {
    if (!next || typeof next !== "object" || !next.media_id || next.media_id === mediaId || !(next.season > 0)) return null;
    const group = byMedia && byMedia[next.media_id];
    const known = group ? (group.files || []).filter((f) => f.media.id === next.media_id)[0] : null;
    return {
      file: known || { media: { id: next.media_id, title: next.title || "", kind: "video" } }, group: group || null,
      season: next.season, episode: next.episode, display: { title: next.title || "", subtitle: next.subtitle || "" },
    };
  }
  // Day 9 (clearstream-nas/docs/PLAY-NOW.md "Day 9: apps"): did /display say `next` at all (an episode or null)? Then
  // the server's rule decides and the library's guess goes. An older server sends no `next`: the guess stays.
  function nextSaid(display) {
    return !!display && typeof display === "object" && Object.prototype.hasOwnProperty.call(display, "next");
  }
  // Day 41 (apps/tv-web/README.md "Day 41: a missing next episode"): the library's guess at the next episode, only when
  // it is the very next one: the same season's following episode (after a double episode's last), or the next
  // season's first. nextEpisodeFile took the next file on the list, so S2 E3 went on to S2 E7 when E4-E6 weren't there.
  // Day 41 round 2: `catalog`, the show's listed episodes ({season, episode}) when known: the next season's first only
  // once this season has no later episode listed (S2 E3 went on to S3 E1 with S2 E4 listed but not on the NAS).
  function nextInOrder(files, mediaId, catalog) {
    const list = sortedEpisodes(files);
    let at = -1;
    for (let i = 0; i < list.length; i++) if (list[i].file.media.id === mediaId) at = i;
    if (at < 0) return null;
    const cur = list[at], eps = cur.file.episodes || [];
    const last = eps.length ? Math.max.apply(null, eps) : cur.episode;
    for (let i = at + 1; i < list.length; i++) {
      const e = list[i];
      if (e.season === cur.season && e.episode <= last) continue; // another copy of this episode
      if (e.season === cur.season && e.episode === last + 1) return e;
      const later = (catalog || []).some((c) => c && Number(c.season) === cur.season && Number(c.episode) > last);
      if (e.season === cur.season + 1 && e.episode === 1 && !later) return e;
      return null;
    }
    return null;
  }
  // Day 41: what follows this episode, from /display (`d`). `next` is the next finished file on the NAS, which skips
  // episodes that aren't there; `next_status` (docs/EPISODES.md) is the real next episode and where it is. The player
  // plays on (`next`) only into the real next one when it is ready; else `gap` says which one is missing, downloading or
  // not aired yet, whether Get & play can fetch it (`fetch`), and the later episode on the NAS (`skip`), which plays
  // only when the viewer picks it. An older server without next_status: `next` as before.
  function nextOrGap(d, mediaId, byMedia) {
    const skip = nextFromDisplay(d && d.next, mediaId, byMedia);
    const ns = d && d.next_status;
    if (!ns || typeof ns !== "object" || !(ns.season > 0) || !(ns.episode > 0)) return { next: skip, gap: null };
    const same = !!skip && skip.season === ns.season && skip.episode === ns.episode;
    if ((ns.state === "ready" || ns.state === "unknown") && same) return { next: skip, gap: null };
    if (ns.state === "ready" && ns.media_id && ns.media_id !== mediaId) {
      const sub = "S" + ns.season + " · E" + ns.episode + (ns.title ? " · " + ns.title : "");
      return { next: nextFromDisplay({ media_id: ns.media_id, season: ns.season, episode: ns.episode, title: d.title || "", subtitle: sub }, mediaId, byMedia), gap: null };
    }
    if (["missing", "downloading", "upcoming"].indexOf(ns.state) < 0) return { next: null, gap: null };
    return { next: null, gap: { season: ns.season, episode: ns.episode, title: ns.title || "", state: ns.state,
      progress: typeof ns.progress === "number" ? ns.progress : null, fetch: ns.state === "missing" && !!d.title_id && !ns.no_vpn, noVpn: ns.no_vpn || "",
      titleId: d.title_id || null, show: d.title || "", skip: skip } };
  }
  // Day 41: the gap's words on the player's Up next and end card.
  function gapWords(g) {
    if (!g) return "";
    const name = episodeShort(g);
    if (g.state === "downloading") {
      const pct = typeof g.progress === "number" && g.progress > 0 && g.progress < 1 ? " · " + Math.floor(g.progress * 100) + " %" : "";
      return name + " is still downloading" + pct + ". It plays here once it has finished.";
    }
    if (g.state === "upcoming") return name + " hasn’t aired yet.";
    return name + " isn’t in your library yet." + (g.fetch ? " Get & play plays it while it downloads." : g.noVpn ? " " + g.noVpn : "");
  }
  // Day 41 (apps/tv-web/README.md "Day 41: Back shows what was just watched"): `left`, the point the player saved as it
  // closed ({user, id, title_id, series, position, duration, played_at, at, media, display}). The library and
  // /api/playback asked on Back can predate that save (asked alongside its PUT, or answered 429 on a busy server): the
  // title page offered "Resume S2 E1" just after S2 E2, and Home's Continue kept S2 E1. For LEFT_MS it stands in for them.
  const LEFT_MS = 10 * 60000;
  function leftFresh(left, user, nowMs) {
    return !!(left && left.user === user && left.id != null && left.duration > 0 && (nowMs || Date.now()) - left.at < LEFT_MS) ? left : null;
  }
  // A library group with the just-left file's point on it (a copy; the library's own objects stay as listed).
  function withLeft(group, left) {
    if (!group || !left) return group;
    const fix = (f) => (f && f.media && f.media.id === left.id && left.played_at >= (f.played_at || 0)
      ? Object.assign({}, f, { position: left.position, duration: left.duration, played_at: left.played_at }) : f);
    const files = (group.files || []).map(fix), downloading = group.downloading ? group.downloading.map(fix) : group.downloading;
    if (!files.some((f, i) => f !== group.files[i]) && !(downloading || []).some((f, i) => f !== group.downloading[i])) return group;
    const out = Object.assign({}, group, { files });
    if (group.downloading) out.downloading = downloading;
    if (group.resume) out.resume = fix(group.resume);
    return out;
  }
  // Bugfinder #326 (docs/TV-LAB.md "#326: a file that's gone isn't the next one you have"): a show's files without
  // the ones the server said are gone (its 404 "File is missing" on the page's warm or the player's start; `gone(id)`
  // true). The library list can name a file that has left the disk, and the title page offered it: "S1 E29, the next
  // one you have", then "isn't on the server". The same group when none of its files is gone.
  function withoutGone(group, gone) {
    if (!group || !gone) return group;
    const keep = (f) => !(f && f.media && gone(f.media.id));
    const files = group.files || [], downloading = group.downloading || [];
    const res = group.resume && group.resume.media && gone(group.resume.media.id);
    if (files.every(keep) && downloading.every(keep) && !res) return group;
    const out = Object.assign({}, group, { files: files.filter(keep) });
    if (group.downloading) out.downloading = downloading.filter(keep);
    if (res) out.resume = null;
    return out;
  }
  // Continue watching's rows (/api/playback) with the just-left point: its own row updated, or a new one (newest, so
  // CS.continueRows keeps it over the show's older episode). Finished (95 %) or barely started (under 5 s): its row goes.
  // Day 41 round 2: a left the viewer hid from Continue watching (left.hidden, set by Home's Hide) never comes back,
  // and the same show's older episodes in a stale answer go (S1 E1 still listed after S1 E2 was finished: E1 stayed).
  function rowsWithLeft(rows, left) {
    rows = (rows || []).slice();
    if (!left) return rows;
    const i = rows.findIndex((r) => r && r.media && r.media.id === left.id);
    const had = i >= 0 ? rows[i] : null;
    if (had && (had.played_at || 0) > left.played_at) return rows;
    if (left.series && left.title_id != null && left.position >= 5) { // round 3: a peek at E2 keeps E1
      rows = rows.filter((r) => !(r && r.media && r.media.id !== left.id && r.display && r.display.title_id === left.title_id &&
        (r.played_at || 0) < left.played_at));
    }
    const at = rows.findIndex((r) => r && r.media && r.media.id === left.id);
    if (at >= 0) rows.splice(at, 1);
    if (left.hidden || left.position < 5 || left.position >= left.duration * 0.95) return rows;
    rows.unshift(Object.assign({}, had || { media: left.media, display: left.display || {} },
      { position: left.position, duration: left.duration, played_at: left.played_at, updated_at: left.played_at }));
    return rows;
  }
  // Day 10 (U10-4, clearstream-nas/docs/EPISODES.md "Day 10: resuming a show"): which episode a show's Play offers,
  // by the web title sheet's rule (app.js primaryTarget). The episode played last (`played_at` from /api/library):
  // part-watched, resume it; watched to the end, the aired episode after it (the whole show watched: S1 E1). A peek
  // (under RESUME_FROM, 10 s, the web's isResumable; the players pick up from 5 s; #309 took 2 minutes / 10 % away, as a
  // minute into E10 Play still offered E1), a part-watched episode hidden from Continue watching and a special don't
  // count. The title page offered "Play S1 · E1" (the library's `resume`, else the first file) after
  // the viewer had watched S2 E1 to 0:43. `catalog`: the show's listed episodes ({season, episode, released}), or
  // none for a show the catalog doesn't know (the files on disk then stand in). Returns {season, episode, file,
  // resume}: `file` the library file of that episode (null: not on this NAS), `resume` true for a part-watched one.
  const RESUME_FROM = 10; // the web's isResumable (app.js); resumePoint picks up from 5 s
  function showTarget(files, catalog, nowMs) {
    const done = (f) => f.duration > 0 && f.position >= f.duration * 0.95;
    const started = (f) => f.duration > 0 && f.position >= RESUME_FROM && f.position < f.duration * 0.95;
    const local = sortedEpisodes(files);
    const listed = (catalog || []).filter((e) => e.season > 0).map((e) => ({ season: e.season, episode: e.episode, released: e.released }));
    const order = (listed.length ? listed : local.map((e) => ({ season: e.season, episode: e.episode })))
      .sort((a, b) => a.season - b.season || a.episode - b.episode);
    const lastOf = (f) => (f.episodes && f.episodes.length ? f.episodes[f.episodes.length - 1] : episodeOf(f).episode);
    const fileFor = (s, e) => {
      for (let i = 0; i < local.length; i++) {
        const f = local[i].file;
        if (local[i].season === s && (local[i].episode === e || (f.episodes && f.episodes.indexOf(e) >= 0))) return f;
      }
      return null;
    };
    const pick = (s, e, resume) => ({ season: s, episode: e, file: fileFor(s, e), resume: !!resume });
    if (!order.length) return null;
    let last = null;
    local.forEach((e) => {
      const f = e.file;
      if (f.played_at > 0 && (done(f) || (started(f) && !f.hidden)) && (!last || f.played_at > last.file.played_at)) last = e;
    });
    if (last && !done(last.file)) return pick(last.season, last.episode, true);
    if (last) {
      const end = lastOf(last.file);
      const next = order.filter((x) => x.season > last.season || (x.season === last.season && x.episode > end))[0];
      // Day 18: a next episode already on this TV's list has aired, whatever the catalog's date says (a time zone).
      const aired = next && (!next.released || new Date(next.released).getTime() <= (nowMs || Date.now()) || !!fileFor(next.season, next.episode));
      // Day 15 (D14-9): `after`, the file watched to the end, whose /display `next_status` speaks for this one.
      // Day 18 (item 2): `start`, the show's first episode, Start over's when the server says this one hasn't aired.
      if (aired) return Object.assign(pick(next.season, next.episode, false), { after: last.file, start: pick(order[0].season, order[0].episode, false) });
      // Day 18 (item 2): not aired yet. Play starts over (the first episode, as before), and `upcoming` names the next one
      // for the title page's "S2 E5 airs Mar 4, 2099" (airsNext).
      if (next) return Object.assign(pick(order[0].season, order[0].episode, false), { after: last.file,
        upcoming: { season: next.season, episode: next.episode, released: next.released || "" } });
    }
    return pick(order[0].season, order[0].episode, false);
  }
  // Day 18 (clearstream-nas/docs/PLAY-NOW.md "Day 18: apps", item 2; the web's U17-10, docs/IOS-PLAYBACK.md "Day 17: web"):
  // the episode after the one watched to the end when it hasn't aired, {season, episode, released, start}, else null.
  // `target`: showTarget's; `waiting`: waitingTarget's. By the web's rule: the catalog's future air date (showTarget's
  // `upcoming`), or the server's word "upcoming" on showTarget's own episode (/display `next_status`, the library's
  // `up_next`; waitingTarget). `start`: the show's first episode ({season, episode, file}), Start over's. The big button
  // said "Play S1 E1" there, so one stray OK restarted the show.
  function airsNext(target, waiting) {
    if (!target || !target.after) return null;
    if (target.upcoming) return Object.assign({}, target.upcoming, { start: target });
    if (waiting && waiting.state === "upcoming" && !waiting.file) {
      return { season: waiting.season, episode: waiting.episode, released: waiting.released || "", start: target.start || null };
    }
    return null;
  }
  // Day 18 (item 2): airsNext's episode in the web's words (app.js renderPrimary with fmtDay): `label` for the main button
  // ("S2 E5 airs tomorrow", "S2 E5 airs Mar 4, 2099", "S2 E5 hasn’t aired yet" with no date, or a date already gone by),
  // `said` for the line under it ("S2 E5 hasn’t aired yet: it airs on Mar 4, 2099.").
  function airsWords(up, nowMs) {
    const name = episodeShort(up);
    const d = new Date(up.released || "");
    let day = "";
    if (up.released && !isNaN(d.getTime())) {
      const now = new Date(nowMs || Date.now());
      const diff = Math.round((Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate()) - Date.UTC(now.getFullYear(), now.getMonth(), now.getDate())) / 86400000);
      day = diff === 0 ? "today" : diff === 1 ? "tomorrow" : diff > 1 && diff < 7 ? "in " + diff + " days"
        : diff >= 7 ? "on " + "JanFebMarAprMayJunJulAugSepOctNovDec".substr(d.getUTCMonth() * 3, 3) + " " + d.getUTCDate() + ", " + d.getUTCFullYear() : "";
    }
    return { label: day ? name + " airs " + day.replace(/^on /, "") : name + " hasn’t aired yet",
      said: name + " hasn’t aired yet" + (day ? ": it airs " + day : "") + "." };
  }
  // Day 15 (D14-9, clearstream-nas/docs/PLAY-NOW.md "Day 15: apps"): one next-episode rule with the server. showTarget's
  // episode isn't on this TV's list of files (`target.file` null). The server's /display for the file watched to the end
  // (`display`, of `target.after`) says where it is: `next_status` {season, episode, state, media_id, progress, released}
  // (docs/STREAMING.md "Day 14: server" item 2). Without that answer (an older server, a timeout) the show's own list
  // (`catalog`, whose `status` comes from the same server rule) stands in. Returns null when `target` has a file, else
  // {season, episode, state, progress, released, file, instead}:
  // - "ready": `file`, the episode's file (the library list can be a minute old): Play opens it;
  // - "downloading": nothing to play; `progress` 0-1 when the server said it ("on its way"). Day 16 (D15-7): `file`
  //   when the server gave a `media_id` this account may play now;
  // - "missing" (or "unknown", no air date): not on the NAS. `instead`: the next one that is ({season, episode, file}:
  //   the first listed episode after it with a file here, else the server's `next`), so Play offers S2 E1 where it named
  //   S1 E4 and played nothing (the server's `next` was S2 E1 and Android started S1 E1 over);
  // - "upcoming": not aired yet.
  // Day 17 apps 2: `resume`, the show's library resume; its `up_next` speaks when /display hasn't (upNextStatus).
  // Bugfinder #326: `gone(id)`, a file the server said is gone (withoutGone): never the episode's file nor `instead`.
  function waitingTarget(target, catalog, files, display, resume, gone) {
    if (!target || target.file || target.resume) return null;
    const same = (e) => e && e.season === target.season && e.episode === target.episode;
    const said = display && same(display.next_status) ? display.next_status : upNextStatus(target, resume);
    const listed = (catalog || []).filter(same)[0] || null;
    const state = (said && said.state) || (listed && listed.status) || "missing";
    const local = sortedEpisodes(files);
    const there_ = (id) => !(gone && gone(id)); // #326
    const byId = (id) => {
      for (let i = 0; i < local.length; i++) if (local[i].file.media.id === id) return local[i].file;
      return resume && resume.media && resume.media.id === id ? resume : null; // day 17 apps 2: a download, with its point
    };
    const out = { season: target.season, episode: target.episode, state, file: null, instead: null,
      progress: said && typeof said.progress === "number" ? said.progress : null,
      released: (said && said.released) || (listed && listed.released) || "", noVpn: (said && said.no_vpn) || "" };
    if (state === "ready") {
      const id = [said && said.media_id].concat((listed && listed.media_ids) || []).filter((x) => x && there_(x))[0];
      out.file = id ? byId(id) || { media: { id, title: (said && said.title) || "", kind: "video" }, season: target.season, episodes: [target.episode] } : null;
      if (!out.file) out.state = "missing";
    }
    // Day 16 (D15-7, clearstream-nas/docs/PLAY-NOW.md "Day 16: apps"): on its way, with a file this account may play now
    // (the server's `media_id`; the show's list never has one for a download): Play opens it and plays what has arrived,
    // as the web's Up next does (the player's own limit, "You can watch up to …"). It named S1 E4 and played nothing.
    if (state === "downloading" && said && said.media_id && there_(said.media_id)) {
      out.file = byId(said.media_id) || { media: { id: said.media_id, title: said.title || "", kind: "video" }, season: target.season, episodes: [target.episode] };
    }
    if (out.state === "missing" || out.state === "unknown") {
      const later = (e) => e.season > target.season || (e.season === target.season && e.episode > target.episode);
      const there = local.filter((e) => later(e) && there_(e.file.media.id))[0];
      const next = display && display.next && display.next.media_id && there_(display.next.media_id) && later(display.next) ? display.next : null;
      if (there) out.instead = { season: there.season, episode: there.episode, file: there.file };
      else if (next) out.instead = { season: next.season, episode: next.episode,
        file: byId(next.media_id) || { media: { id: next.media_id, title: next.title || "", kind: "video" }, season: next.season, episodes: [next.episode] } };
    }
    return out;
  }
  // Day 17 apps 2 (clearstream-nas/docs/PLAY-NOW.md "Day 17: apps 2"): after a finish the library's `resume` for a show is
  // its next episode at 0:00 with the server's `up_next` (docs/EPISODES.md "Day 17: the Library's resume names the next
  // episode"), the card Home lists ("Next: S2 E4"). When it names showTarget's episode, it is the server's word on it, as
  // /display's `next_status` is, and a file this account may play now (the server names no one else's download): Play
  // opens it, and the page needs no /display. Returns that word in next_status's shape, else null.
  function upNextStatus(target, resume) {
    const u = resume && resume.up_next;
    if (!target || target.file || target.resume || !u || !resume.media || u.season !== target.season || u.episode !== target.episode) return null;
    return { season: u.season, episode: u.episode, title: u.episode_title || "", state: u.state || "ready", media_id: resume.media.id,
      progress: typeof u.progress === "number" ? u.progress : null, released: u.released || "" };
  }
  // D14-9: the words under the title page's button for waitingTarget's answer (`w`), on the TV ("on this TV").
  function waitingWords(w) {
    if (!w || w.state === "ready") return "";
    const name = episodeShort(w);
    if (w.state === "downloading") {
      const pct = typeof w.progress === "number" && w.progress > 0 && w.progress < 1 ? " (" + Math.floor(w.progress * 100) + " %)" : "";
      // Day 16 (D15-7): Play opens it now (`file`): what has arrived plays.
      if (w.file) return name + " is still downloading to your library" + pct + ". You can watch what has downloaded so far.";
      return name + " is on its way to your library" + pct + ". It plays on this TV once it has finished.";
    }
    if (w.state === "upcoming") return name + " hasn’t aired yet" + (w.released ? " (" + String(w.released).slice(0, 10) + ")" : "") + ".";
    if (w.instead) return name + " isn’t in your library yet, so Play starts " + episodeShort(w.instead) + ", the next one you have.";
    return name + " isn’t in your library yet. " + (w.noVpn || GET_WAIT); // day 27: the main button is its Get & play
  }
  // No VPN was ever set up, so nothing can fetch a title and no Get & play is offered (docs/NEWCOMER-TEST.md, finding 3).
  // The server says it (`no_vpn`), in these words where it names an episode.
  const NO_VPN = "Downloads are off until a VPN is set up.";
  const GET_WAIT = "Get & play plays it while it downloads, as soon as its opening is in."; // the web's GET_WAIT, for a TV
  // Day 16 (D15-6, clearstream-nas/docs/PLAY-NOW.md "Day 16: apps"): the season the title page's episodes open on. The
  // one the viewer picked, else the season of the episode the main button is about (`main`: showTarget's, or the next
  // one on the NAS it plays instead), else the first. `seasons`: the page's seasons in order.
  function openingSeason(seasons, main, picked) {
    if (picked != null && seasons.indexOf(picked) >= 0) return picked;
    if (main && seasons.indexOf(main.season) >= 0) return main.season;
    return seasons.length ? seasons[0] : null;
  }
  // Day 17 (clearstream-nas/docs/PLAY-NOW.md "Day 17: apps"): Continue watching with GET /api/playback/next-up (a show's
  // next episode after one watched to the end that isn't on the NAS for this account; docs/EPISODES.md "Day 16"). The
  // server's points stay in its order (newest first, one per show); each next-up entry goes in by when its episode before
  // ended (`played_at`), a show listed once, as the web's continueCards. An entry with no catalog title (no page to open)
  // or no finished episode is left out. Next-up entries come back with `next_up: true`.
  // Day 18 (clearstream-nas/docs/PLAY-NOW.md "Day 18: apps", item 4): the newer of a show's point and its next-up entry
  // is its card, as on the web (continueCards sorts both lists by `played_at`, then keeps a show's first). A show's point
  // always won before, so an episode left part-watched long ago hid the next one after a later finish.
  function continueRows(resume, ups) {
    const entries = (Array.isArray(ups) ? ups : []).filter((e) => e && e.title && e.title.id && e.after_media_id)
      .map((e) => Object.assign({ next_up: true }, e));
    // A stable sort on every TV browser (older engines' Array.sort isn't): equal times keep the server's order, points
    // before entries, as the web's.
    const all = (resume || []).filter(Boolean).concat(entries).map((r, i) => ({ r, i }))
      .sort((a, b) => (b.r.played_at || 0) - (a.r.played_at || 0) || a.i - b.i).map((x) => x.r);
    const shows = {};
    return all.filter((r) => {
      const show = r.next_up ? r.title.id : r.display && r.display.kind === "series" && r.display.title_id;
      if (!show) return true;
      if (shows[show]) return false;
      shows[show] = true;
      return true;
    });
  }
  // Day 39 (docs/TV-FINDING-AND-PLAYER.md): finding on the TV. A name as search compares it: lower case, accents off,
  // anything not a letter or digit a space ("Mr. Robot" is "mr robot", so typing "mr robot" finds it).
  function nameWords(text) {
    let s = String(text == null ? "" : text).toLowerCase();
    if (s.normalize) s = s.normalize("NFD").replace(/[\u0300-\u036f]/g, "");
    return s.replace(/[^a-z0-9]+/g, " ").trim();
  }
  // How well `name` answers what was typed: 0 it starts so (also after a leading "the", "a" or "an"), 1 a word in it
  // starts so, 2 it holds it somewhere, 3 it does with the spaces left out ("spiderman" for "Spider-Man"), -1 no match.
  // A name or a typed text of no letters or digits (another script) is matched as typed, as before day 39.
  function nameRank(name, typed) {
    const q = nameWords(typed), n = nameWords(name);
    if (!q || !n) return String(name || "").toLowerCase().indexOf(String(typed || "").trim().toLowerCase()) >= 0 ? 2 : -1;
    if (n.indexOf(q) === 0 || n.replace(/^(the|a|an) /, "").indexOf(q) === 0) return 0;
    if ((" " + n).indexOf(" " + q) >= 0) return 1;
    if (n.indexOf(q) >= 0) return 2;
    if (n.replace(/ /g, "").indexOf(q.replace(/ /g, "")) >= 0) return 3;
    return String(name || "").toLowerCase().indexOf(String(typed).trim().toLowerCase()) >= 0 ? 2 : -1;
  }
  // TV team December 26 (docs/TV-FINDING-AND-PLAYER.md "Easier on your phone"): whether `devices` (GET /api/auth/devices) holds a
  // phone this person used in the last 30 days: a browser or the app on an iPhone or Android phone ("Safari on iPhone",
  // "Browser on Android"), not a code-linked TV ("device"), an Android TV, or the session asking.
  function usedPhoneLately(devices, nowMs) {
    const since = nowMs / 1000 - 30 * 86400;
    return (Array.isArray(devices) ? devices : []).some((d) => !!d && !d.current && d.kind !== "device"
      && / on (iPhone|Android)$/.test(String(d.client || "")) && Number(d.last_seen_at) >= since);
  }
  // The matches of `list` for `typed`, best first: by nameRank, then the ones in `watching` (what the person has been
  // watching, newest first) before the rest, then `list`'s own order (a stable sort on every TV browser).
  function rankByName(list, typed, nameOf, watching) {
    const w = Array.isArray(watching) ? watching : [];
    const at = (x) => { const i = w.indexOf(x); return i < 0 ? w.length : i; };
    return (list || []).map((x, i) => ({ x, i, r: nameRank(nameOf(x), typed), w: at(x) })).filter((o) => o.r >= 0)
      .sort((a, b) => a.r - b.r || a.w - b.w || a.i - b.i).map((o) => o.x);
  }
  // The library titles behind Continue watching (`rows`: continueRows' list, newest first), each once, in that order.
  // `libOf(row)`: the row's library item or null (a next-up row's show, a resume row's file's title).
  function watchingItems(rows, libOf) {
    const out = [];
    (rows || []).forEach((r) => {
      const it = r ? libOf(r) : null;
      if (it && out.indexOf(it) < 0) out.push(it);
    });
    return out;
  }
  // Day 34 (docs/TV-HOME-SCREENS.md): what the Android TV shell puts on the TV's own home screen ("Continue watching").
  // `rows`: continueRows' list. Only a film or episode with a saved point (5 s in, not 95 % through: the shell's own
  // rule) goes; a next-episode entry has no point to resume and stays off. Art only as a public http(s) address: the
  // launcher fetches it without our cookie, so a server-relative or cookie-gated picture is left out (the shell shows
  // none, never a broken one). Newest first, at most WATCH_NEXT_MAX. {v:1, items:[...]} as one JSON string.
  const WATCH_NEXT_MAX = 10;
  function watchNextJson(rows) {
    const items = [];
    (Array.isArray(rows) ? rows : []).forEach((r) => {
      if (items.length >= WATCH_NEXT_MAX || !r || r.next_up || !r.media || !(r.media.id > 0)) return;
      const position = Number(r.position), duration = Number(r.duration);
      if (!(duration > 0) || !(position >= 5) || position >= duration * 0.95) return;
      const d = r.display || {};
      const title = String(d.title || r.media.title || "").trim();
      if (!title) return;
      const art = [d.backdrop, d.poster].filter((u) => typeof u === "string" && /^https?:\/\/[^\s]+$/.test(u))[0] || null;
      const sub = d.subtitle ? String(episodeText(d.subtitle)) : "";
      items.push({ id: r.media.id, title: title, subtitle: sub || null, poster: art, position: position, duration: duration, episode: d.kind === "series" });
    });
    return JSON.stringify({ v: 1, items: items });
  }
  // The media id on the shell's deep link (/tv/?launcher=android&play=ID), or null.
  function playParam(value) {
    return /^[1-9][0-9]{0,15}$/.test(String(value == null ? "" : value)) ? Number(value) : null;
  }
  // Day 17: what a next-up card says under "Next: S2 E4 · Title" on the TV: where the episode is (the server's words) and
  // how it gets here, when there is a way: a missing episode says where Get & play is (day 27: its page, on this TV),
  // another account's download that it plays here once finished, an episode not aired yet only its date.
  function nextUpNote(e) {
    if (!e) return "";
    const said = String(e.status_words || "").trim();
    const how = e.state === "missing" ? e.no_vpn || "Get & play it from its page."
      : e.state === "downloading" ? "It plays on this TV once it has finished." : "";
    if (!how) return said;
    return said ? said + ". " + how : how;
  }

  // ---------- Get & play (day 27; clearstream-nas/docs/GET-AND-PLAY.md "Day 27: Get & play on the TV") ----------
  // Nothing to start. One sentence that is true whether the sources failed or answered without it (the web tells those
  // apart; a TV viewer can do the same about both: try later); an episode only in a season pack needs the phone's chooser.
  function noCopyWords(found) {
    // Bugfinder #280: "Get another copy" left out the copy that won't play (`skipped`), and nothing else is out there.
    return found.skipped && !(found.play_order || []).length && !(found.packs || []).length ? "No other copy found right now."
      : (found.packs || []).length ? "This episode is only in a pack. Choose it in Static on your phone."
      : "No copy found right now. Try again later.";
  }
  // The wait in the server's own words for this download (the row's `label`, #153: "Getting file details", "Waiting for
  // sources", "Downloading"…), and how much of what "ready" waits for is in (the stream's `opening`, partial.opening_share
  // since day 28: null until the file's probe settles the opening, so no number then). Before qBittorrent lists the add,
  // the web's "Starting the download…".
  function getPlayWords(d) {
    if (d && d.phase === "ready") return "Checking your library…"; // the web's words for a finished copy (getPlayRun)
    const pct = d && d.stream && d.stream.opening;
    return d ? (d.label || "Downloading") + (pct != null ? " · " + pct + "% of the opening" : "") + "." : "Starting the download…";
  }
  // Stop waiting on the copies this press started (`o.copies`, or `c` alone; never one it joined): one with something
  // on the NAS is paused and kept (/keep: the server removes it after 30 min unless Play is pressed again), else
  // cancelled (the web's letGo). Back on the TV's wait, a copy the server calls an error, and a press on another title
  // end here.
  function letGo(o, c) {
    if (!o) return;
    for (const x of c ? [c] : o.copies || []) {
      if (x.mine) o.api("/api/torrents/" + x.mine + (x.has ? "/keep" : "/cancel"), { method: "POST" }).catch(() => {});
      x.mine = null;
    }
    o.copies = c ? (o.copies || []).filter((x) => x !== c) : [];
  }
  // Owner bug #168 (docs/GET-AND-PLAY.md "December 26: the TV wait reacts like the web's"): the web's Play wait rules
  // (app.js PLAY_SWAP_AFTER, PLAY_MIN_RATE). After 45 s, a copy that is held (its opening hasn't grown for 30 s) or
  // slower than 400 KiB/s gets one copy alongside it, once; when that one is slow too, the third takes the slower one's
  // place. A copy with nothing arriving after 45 s is replaced only when a replacement starts. The first ready copy
  // plays and the others are let go. A fake (#997: the add's 409 "That copy was a fake.", or the wait's `fakes`) is let
  // go and the next copy is tried.
  const PLAY_SWAP_AFTER = 45000, PLAY_MIN_RATE = 400 * 1024, FAKE = "That copy was a fake.";
  // #297 on the TV (docs/GET-AND-PLAY.md "December 28: the TV offers the quicker copy"): the web's words for the
  // quick lower copy's button (app.js QUICK_TIER_WORDS), naming the quality it plays.
  const QUICK_TIER_WORDS = { 1080: "1080p", 720: "720p", sd: "SD" };
  // Seconds until a copy's opening is in at its speed (the web's openingLeft); 0 when unknown.
  const openingLeft = (d) => (d.dlspeed > 0 && d.stream && d.stream.need_bytes && d.stream.media
    ? Math.max(0, d.stream.need_bytes - (d.stream.fraction || 0) * d.stream.media.size) / d.dlspeed : 0);
  // One Get & play press (the web's pressPlay, without its version chooser: TV slice 1). `o`: api,
  // title ({kind, id}), target ({season, episode} for an episode, else null), alive() (false once the viewer went
  // back), say(words). The release lookup's `order=true` answer lists the copies in the web's Play order (`play_order`:
  // the Recommended one first, app/routers/entertainment.py play_order) and says when the first may be taken before
  // every source has answered (`play_now`: well shared and quick to start, the web's releaseChoices rule; else the
  // lookup waits for every source, at most the web's 25 s). It adds that copy and says the server's words for it every
  // 1.1 s (the web's PLAY_POLL_MS) until its opening is in; a copy the server calls an error is let go and the next
  // one (by name, of the web's 3 at most) is tried.
  // December 25 (docs/GET-AND-PLAY.md "December 25: a TV press is raced"): the wait asks as the web's Play wait does
  // (`plan=true`), so the server races a slow copy (app/race.py) as the phone's: a winner stands in under this hash.
  // Resolves to the file to play (its download still going) or null, after `say` said why (nothing to play) or went back.
  // Day 41 (README "Day 41"): a dropped connection (no status: Wi-Fi's ERR_NETWORK_CHANGED) is asked again quietly
  // #297 on the TV: the server's `play_quick` (the web's quick lower copy) is offered once the wait is slow (the web's
  // rule: 45 s in and no copy fast with its opening under 30 s away): `o.offer` = {words, title} and `o.onOffer()`
  // (the page shows a second button beside Cancel). It starts only on `o.take()` (that button): the copies waited on
  // are let go, kept with their data. Ignored, the wait goes on; no automatic pick ever takes it.
  // after 1 s, the wait's own words kept; only a second drop in a row says api's words ("Can’t reach the Clearstream
  // server.") and asks again every 2 s. The release lookup gives up on drops at its 25 s end; a release lookup that
  // fails with a status rejects with the server's words.
  // Day 41 round 2: a busy NAS (a status) is asked for the download's state again at most GET_MISS_MAX times in a row,
  // after the 429's Retry-After (1..300 s; 2 s without one). The words said stay on the page.
  const GET_MISS_MAX = 5;
  function busyWaitMs(e) {
    const secs = e && e.status === 429 ? parseFloat(e.retryAfter) : NaN;
    return 1000 * (isFinite(secs) ? Math.min(300, Math.max(1, secs)) : 2);
  }
  const READY_WAIT_MS = 60000; // getPlayRun: a finished copy's file not in the library by then ends the press
  function getPlayRun(o) {
    const api = o.api, t = o.title, ep = o.target, alive = o.alive, say = o.say, tried = {};
    const q = "/" + t.kind + "/" + t.id + "?" + (ep ? "season=" + ep.season + "&episode=" + ep.episode + "&" : "");
    // Bugfinder #280: `o.skip`, the library paths of copies that won't play; the server leaves their releases out.
    const skip = (o.skip || []).filter(Boolean).slice(-4).map((p) => "&skip=" + encodeURIComponent(p)).join("");
    const ask = (wait) => api("/api/entertainment/releases" + q + "play=true&order=true&wait=" + wait + skip);
    // One call, its dropped connections asked again (above) while alive() and before `until`; else the error.
    function* again(call, until) {
      for (let n = 0; ; n++) {
        try { return yield call(); } catch (e) {
          if (e.status || !alive() || (until && Date.now() >= until)) throw e;
          if (n) say(e.message);
          yield delay(n ? 2000 : 1000);
          // Review (#624): gone back (or another person) during the wait, or past the end: nothing more is asked.
          if (!alive() || (until && Date.now() >= until)) throw e;
        }
      }
    }
    return task(function* () {
      say("Asking your sources for a copy…");
      const end = Date.now() + 25000;
      let found = yield* again(() => ask(1.5), end), left = 3, said = ""; // left: copies this press may still start
      while (alive() && !found.complete && !found.play_now && Date.now() < end) found = yield* again(() => ask(4), end);
      // top (day 28): the highest share of the opening the wait said; it never goes back. fakes: adds and waits that
      // were fakes. quiet: the wait's own words stay up until then (a copy alongside, a fake).
      let top = 0, missed = 0, fakes = 0, quiet = 0, jump = false, wake = null, waitFrom = 0;
      o.copies = [];
      const quick = !o.anyway && found.play_quick && found.play_quick.title ? found.play_quick : null;
      const offer = (on) => { o.offer = on || null; if (o.onOffer) o.onOffer(); };
      o.take = () => { if (o.offer && alive()) { jump = true; if (wake) wake(); } };
      const tell = (words) => { say(words); quiet = Date.now() + 3300; };
      const none = () => (fakes && fakes === Object.keys(tried).length ? "The only copies out there are fakes." : said || noCopyWords(found));
      // Adds the next copy of Play's order this press hasn't tried: its wait, or null when none is left.
      // `pick`: the quick copy the viewer took (#297); else Play's order. `alongside`: the copy started beside a slow
      // one, which skips the offered quick copy (that one is the viewer's to take); a replacement (an error, a fake,
      // nothing arriving) and the first start take Play's order as it is, so a press never ends "no copy" with the
      // quick copy untried (#1195 r1).
      function* startNext(pick, alongside) {
        while (alive()) {
          const r = pick && !tried[pick.title] ? pick : pick ? null
            : ((o.anyway ? found.play_anyway : found.play_order) || []).filter((x) => !tried[x.title] && !(alongside && quick && x.title === quick.title))[0];
          if (!r || !left) return null;
          tried[r.title] = 1;
          left--;
          let res;
          try {
            // `play: true`, as the web's Play add (app.js addRelease(r, true)): Get & play's own add, force-started in the
            // add and, when its link isn't in hand, given #336's early backup copy. The TV's add left it out (#380), so
            // a TV press started later than the same press on the website (apps/tv-web/tests/addbody380.test.js).
            res = yield* again(() => api("/api/torrents/from-result", { method: "POST",
              json: { provider: r.provider, torrent_url: r.torrent_url, magnet_url: r.torrent_url ? null : r.magnet_url, title: r.title, attest_rights: true, play: true } }));
          } catch (e) {
            // Gone back while unanswered: tried again on the next lap's alive(). Else (a name already in use, PT-60's
            // 409; a fake, #997's 409; the magnet cap's 429; a full NAS's 507) the server's words, and the next copy.
            said = e.message;
            if (!e.status) { delete tried[r.title]; left++; } else if (e.status === 409 && e.message === FAKE) { fakes++; tell(FAKE + " Trying the next one."); }
            continue;
          }
          const hash = String(res.info_hash).toLowerCase();
          if (o.copies.some((c) => c.hash === hash)) continue; // the same download under another name: already waited on
          // someone's download (or one already here) is waited on, never cancelled
          const c = { hash, mine: res.joined ? null : hash, has: false, slow: false, start: Date.now() };
          o.copies.push(c);
          return c;
        }
        return null;
      }
      // Still only in cinemas (docs/GET-AND-PLAY.md): every WEB/BluRay copy was pushed down, so the press takes none by
      // itself; it says why, and the title page offers "Get & play anyway" (o.anyway: those copies, one press).
      if (!o.anyway && !(found.play_order || []).length && (found.play_anyway || []).length && found.cinema) {
        o.cinema = true;
        say(found.cinema.title + ". " + found.cinema.note);
        return null;
      }
      if (!(yield* startNext()) && alive()) { say(none()); return null; }
      waitFrom = Date.now();
      while (alive() && o.copies.length) {
        if (jump) { // #297: the viewer took the quick copy: it starts now and the copies waited on are let go
          jump = false;
          const before = o.copies.slice();
          offer(null);
          if (yield* startNext(quick)) {
            for (const x of before) letGo(o, x);
            tell("Trying a quicker copy…");
          } else if (alive()) tell("The quicker copy didn't start" + (said ? ": " + said : ".")); // #1195 r1: never silent
          if (!alive()) break;
        }
        let got;
        try {
          got = yield* again(() => api("/api/entertainment/availability" + q + "plan=true&hashes=" + o.copies.map((c) => c.hash).join(",")));
        } catch (e) { // a busy NAS (a status): asked again (a sign-out ends alive())
          if (!alive()) break; // review (#624): gone back during again's wait: a gone press says nothing
          // Day 41 round 2: a 429's Retry-After is honored and the asks in a row are capped. An unattended Get & play
          // (the end of an episode with nobody pressing) reached this loop and asked a busy NAS 61 times in 120 s.
          say(e.message);
          if (++missed >= GET_MISS_MAX) { letGo(o); return null; } // round 3: its keep/cancel too
          yield delay(busyWaitMs(e));
          continue;
        }
        missed = 0;
        if (!alive()) break;
        const row = (h) => (got.downloads || []).filter((x) => x.hash === h)[0];
        let shown; // the row whose words are said: the one furthest into its opening
        for (const c of o.copies.slice()) {
          if (!alive()) break;
          const d = row(c.hash), age = Date.now() - c.start;
          // A paused or fetched-ahead download is resumed so the rest arrives (the web's `watch`). Review: before its
          // opening is in, too: a copy Back kept paused, pressed again, never got ready (asked each poll while it reads so).
          if (d && (d.phase === "paused" || d.ahead)) api("/api/torrents/" + c.hash + "/resume", { method: "POST" }).catch(() => {});
          // Review: kept once it had data, so a poll that misses the row never turns Back's pause into a cancel
          c.has = c.has || (!!d && (d.progress > 0 || d.dlspeed > 0 || (!!d.stream && d.stream.fraction > 0)));
          if (d && d.stream && d.stream.ready) {
            c.mine = null;
            letGo(o); // the other copies
            return d.stream.media;
          }
          // A copy already complete when a poll first sees it (a small file, a fast source, a finished download this
          // press joined) has no stream row: its file is in the library (`media_ids`, listed in `local` once indexed).
          // That file plays, the asked episode's when a pack names several. Before, the wait said "Downloaded." and
          // never played. Until listed it is never taken for a stalled copy; not listed after READY_WAIT_MS, the press
          // ends with words, the finished copy kept.
          if (d && d.phase === "ready") {
            const ids = d.media_ids || [], here = (got.local || []).filter((l) => l.media && ids.indexOf(l.media.id) >= 0
              && (!ep || (l.season === ep.season && (l.episodes || []).indexOf(ep.episode) >= 0)))[0];
            c.mine = null; // finished: never cancelled from here on
            c.slow = false; // nor the slow copy a copy alongside takes the place of (#1240 r1)
            if (here) { letGo(o); return here.media; }
            c.readyAt = c.readyAt || Date.now();
            if (Date.now() - c.readyAt >= READY_WAIT_MS) {
              o.copies = o.copies.filter((x) => x !== c);
              said = "It’s downloaded, but your library doesn’t list it yet. Try again in a minute.";
              continue;
            }
            shown = d; // nothing more arrives on purpose: never swapped or let go as a stalled copy
            continue;
          }
          if ((got.fakes || []).includes(c.hash)) {
            fakes++;
            said = FAKE;
            letGo(o, c);
            tell(FAKE + " Trying the next one.");
            yield* startNext();
            continue;
          }
          if (d && d.phase === "error") { said = d.label; letGo(o, c); yield* startNext(); continue; }
          const held = !!d && !!d.stream && !!d.stream.held;
          if (held || (age >= PLAY_SWAP_AFTER && !(d && d.dlspeed >= PLAY_MIN_RATE))) {
            if (d && (d.dlspeed > 0 || (d.wait && d.wait.stage === "downloading"))) {
              // Slow (or held) but moving: kept, with one copy alongside it, once. When the copy alongside is slow
              // too, the third takes the slower one's place (the web's day 27b); that one is let go.
              const other = o.copies.filter((x) => x !== c)[0], od = other && row(other.hash);
              const swap = other && other.slow && od && ((od.stream && od.stream.held) || od.dlspeed < PLAY_MIN_RATE)
                ? (od.dlspeed < d.dlspeed ? other : c) : null;
              if (!c.slow && (!other || swap)) {
                c.slow = true;
                if (yield* startNext(null, true)) {
                  tell("This copy is " + (held ? "stuck" : "slow") + ", so another is starting " + (swap ? "in its place…" : "alongside it…"));
                  if (swap) letGo(o, swap);
                }
              }
            } else if (yield* startNext()) { // nothing arriving: replaced only when a replacement starts
              letGo(o, c);
              tell("Nothing of this copy is arriving, so another is starting…");
              continue;
            }
          }
          if (d && o.copies.includes(c) && (!shown || ((d.stream && d.stream.opening) || 0) > ((shown.stream && shown.stream.opening) || 0))) shown = d;
        }
        if (!alive()) break;
        if (!o.copies.length) { say(none()); return null; }
        // #297: offered once, when slow (the web's rule), while the quick copy may still start; gone when it may not.
        const lead = o.copies.map((c) => row(c.hash)).filter(Boolean).sort((a, b) => (b.dlspeed || 0) - (a.dlspeed || 0))[0];
        // #1240 r1: never while a finished copy waits for the library; taking it would let that copy go
        const may = !!quick && !tried[quick.title] && left > 0 && !o.copies.some((c) => c.readyAt);
        if (!may && o.offer) offer(null);
        else if (may && !o.offer && Date.now() - waitFrom >= PLAY_SWAP_AFTER
          && !(lead && lead.dlspeed >= PLAY_MIN_RATE && openingLeft(lead) <= 30)) {
          offer({ title: quick.title, words: "Taking a while — try " + (QUICK_TIER_WORDS[quick.tier] || "a quicker copy") });
        }
        if (shown && shown.stream && (shown.stream.opening != null || top)) shown.stream.opening = top = Math.max(top, shown.stream.opening || 0);
        if (Date.now() >= quiet) say(getPlayWords(shown));
        yield new Promise((done) => { wake = done; delay(1100).then(done); }); // a take (#297) wakes it at once
        wake = null;
      }
      letGo(o); // went back while a copy was being added or waited on
      return null;
    });
  }
  // Day 20, Pick up here (clearstream-nas/docs/EPISODES.md "Day 20: Pick up here"; option B, for TVs): no banner;
  // when another screen of this account saved the newest point in Continue watching less than PICKUP_MAX_MS ago and
  // the film isn't finished, that first card says "From your iPhone · 4 min ago" and has the focus, and OK continues
  // it (the player asks the server for the point, as every Continue card). Only from the server's `saved_from` (GET
  // /api/playback), never for this TV's own point (`here`), a next episode or a finished film. `rows`: continueRows'
  // list (newest first), `nowMs` when it was answered. {row, at: when it was saved} or null.
  const PICKUP_MAX_MS = 30 * 60000, PICKUP_QUIET_MS = 30000;
  function pickupOf(rows, nowMs) {
    const row = rows && rows[0], from = row && row.saved_from;
    if (!row || row.next_up || !row.media || !from || from.here !== false || row.up_next || !(row.duration > 0)) return null;
    if (!(row.position > 0 && row.position < row.duration * 0.95)) return null;
    const ago = Math.max(0, (Number(from.ago) || 0) * 1000);
    // Day 20 review fix (as the web's pickupFrom): a point saved under PICKUP_QUIET_MS ago may be from a screen that
    // is still playing (it saves every 5–15 s); offering it would play the film on two screens. A missed badge, never
    // a false one.
    return ago >= PICKUP_QUIET_MS && ago < PICKUP_MAX_MS ? { row, at: nowMs - ago } : null;
  }
  // "From your iPhone · 4 min ago" ("another screen" when the server can't name it; "just now" under a minute).
  function pickupWords(pick, nowMs) {
    const screen = pick.row.saved_from.screen, min = Math.floor((nowMs - pick.at) / 60000);
    return "From " + (screen ? "your " + screen : "another screen") + " · " + (min < 1 ? "just now" : min + " min ago");
  }
  // #110 (clearstream-nas/docs/EPISODES.md "#110: Go back to where I fell asleep"): the server's `fell_asleep`
  // ({media_id, position, ago, season, episode}) as "Go back to 9:14 PM · E3": this TV's own clock (21:14 where the
  // TV says so), only the episode once it's a day or more ago. `nowMs`: Date.now().
  function goBackWords(spot, nowMs) {
    const ep = spot && spot.episode === Math.floor(spot.episode) && spot.episode > 0 ? "E" + spot.episode : "";
    let when = "";
    if (spot && spot.ago >= 0 && spot.ago < 86400) {
      const d = new Date(nowMs - spot.ago * 1000);
      try {
        when = d.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
      } catch (e) { // an engine without Intl's options: a 24-hour "21:14" by hand (clockAt)
        when = d.getHours() + ":" + (d.getMinutes() < 10 ? "0" : "") + d.getMinutes();
      }
    }
    const parts = [when, ep].filter(Boolean);
    return parts.length ? "Go back to " + parts.join(" · ") : "Go back";
  }
  // ---------- Day 20, Who's watching? (clearstream-nas/docs/PLAY-NOW.md "Day 20: Who's watching?") ----------
  // A shared living-room TV asks who is watching when it opens, or is used again, after WHO_IDLE_MS unused (never in
  // the player). `kept`: what the TV remembers, {user, at: its last use}. A clock that went back more than a minute
  // (a TV that lost its time) asks too.
  const WHO_IDLE_MS = 30 * 60000;
  function whoIdle(kept, nowMs) {
    const at = kept ? Number(kept.at) || 0 : 0;
    return !kept || nowMs - at >= WHO_IDLE_MS || at - nowMs > 60000;
  }
  // The person chosen on this TV is still watching: the same account, used within WHO_IDLE_MS. Only then does Home
  // offer a pick-up ("From your iPhone"): a shared TV never offers someone else's film as yours.
  function whoStillHere(kept, user, nowMs) {
    return !!user && !!kept && kept.user === user && !whoIdle(kept, nowMs);
  }
  // The tiles: the server's people (GET /api/auth/tv/people, in the order they linked the TV), and the account signed
  // in now when the server doesn't list it (a password sign-in, which never joins). `focus`: the last person chosen
  // here, else the one signed in now, else the first. {tiles: [{id, name, current}], focus}
  function whoTiles(people, signedIn, last) {
    const tiles = (people || []).filter((p) => p && p.name).map((p) => {
      const tile = { id: p.id, name: String(p.name), current: !!p.current };
      if (p.asks) tile.asks = true; // day 36: switching to them asks for the PIN or the administrator's password
      if (p.asks && p.pin) tile.pin = true; // the PIN can answer (never the administrator's tile)
      return tile;
    });
    const named = (n) => tiles.map((t) => t.name).indexOf(n);
    if (signedIn && !tiles.some((t) => t.current) && named(signedIn) < 0) tiles.push({ id: null, name: signedIn, current: true });
    let focus = last ? named(last) : -1;
    if (focus < 0) focus = tiles.map((t) => t.current).indexOf(true);
    return { tiles, focus: Math.max(0, focus) };
  }
  // Day 30 (clearstream-nas/docs/UI.md "Day 30: the TV catches up"): a person's picture as the web draws it (app.js
  // avatar), [face 0-3, hue]: the one the account chose ("face:hue"), else one made from its name. It was a letter.
  function faceOf(name, pick) {
    if (/^[0-3]:\d{1,3}$/.test(pick)) return pick.split(":").map(Number);
    let x = 0;
    for (const ch of name) x = (x * 31 + ch.charCodeAt(0)) % 360;
    return [name.length % 4, x];
  }
  // Day 21 (U21-7): a person's name as the TV shows it, "Sbx member" for "sbx-member" and "Quill" for "quill". The
  // account name stays what is sent and matched; only the words on the screen change.
  function personName(name) {
    const s = String(name || "").replace(/[-_.]+/g, " ").replace(/\s+/g, " ").trim();
    return s ? s.charAt(0).toUpperCase() + s.slice(1) : "";
  }
  // ---------- seeking ----------
  // Remote presses add up into one seek: five quick presses of → are one +50 s seek, not five. A seek
  // far from the server's newest fragment restarts its encoder, so fewer seeks matter. Held keys
  // (auto-repeat) speed up: 10 s steps, then 30 s, then 60 s.
  // Day 12 (docs/PLAY-NOW.md "Day 12: apps and the start limit"): `opts.holdFor()`, the ms a seek must still wait
  // beyond the quiet (the app's spacing between event-HLS starts and the NAS's Retry-After): the target stays on the
  // bar and the newest one goes once the hold is over.
  // Day 27 (lean): a class (always made with `new`), its methods as before.
  class SeekAccumulator {
    constructor(opts) {
      this.commitAfter = opts.commitAfter || 700;
      this.holdFor = opts.holdFor || (() => 0);
      this.onCommit = opts.onCommit;
      this.onChange = opts.onChange || (() => {});
      this.now = opts.now || (() => Date.now());
      this.schedule = opts.schedule || ((fn, ms) => setTimeout(fn, ms));
      this.cancel = opts.cancel || ((t) => clearTimeout(t));
      this.target = null;
      this.repeats = 0;
      this.timer = null;
    }
    step(repeat) {
      this.repeats = repeat ? this.repeats + 1 : 0;
      return this.repeats > 14 ? 60 : this.repeats > 4 ? 30 : 10;
    }
    // `from`: the current position when no seek is pending; `duration` bounds the target.
    nudge(direction, from, duration, repeat) {
      const base = this.target == null ? from : this.target;
      const max = duration > 1 ? duration - 1 : Infinity;
      this.target = Math.max(0, Math.min(max, base + direction * this.step(repeat)));
      this.onChange(this.target);
      this.arm();
      return this.target;
    }
    set(target) {
      this.target = target;
      this.onChange(target);
      this.arm();
    }
    arm() {
      if (this.timer != null) this.cancel(this.timer);
      this.timer = this.schedule(() => this.commit(), Math.max(this.commitAfter, this.holdFor() || 0));
    }
    commit() {
      if (this.timer != null) this.cancel(this.timer);
      this.timer = null;
      const t = this.target;
      this.target = null;
      this.repeats = 0;
      if (t != null) this.onCommit(t);
      return t;
    }
    reset() {
      if (this.timer != null) this.cancel(this.timer);
      this.timer = null;
      this.target = null;
      this.repeats = 0;
    }
  }
  // Day 12: the NAS's start limit (docs/STREAMING.md "Day 12 follow-up: server" item 4) answers a 21st event-HLS start
  // in 10 s with 429 and Retry-After (when its oldest start leaves the window, at most 11 s). The wait before asking
  // again, in ms: Retry-After within 1..10 s (a TV must never sit out a broken header), 2 s without one.
  function limitWaitMs(retryAfter) {
    const secs = parseFloat(retryAfter);
    return 1000 * Math.min(10, Math.max(1, isFinite(secs) ? secs : 2));
  }

  // Bugfinder #70 (apps/tv-web/README.md "Bugfinder #70: the save-ahead paces itself"). The NAS lets one
  // sign-in make 600 reads a minute (a 60 s sliding window, app/ratelimit.py "read"), and the save-ahead makes two per
  // fragment (an init and a media part). Unpaced on a fast LAN it filled the bucket, so the same person's subtitles,
  // Next and library asks were refused too. The pacer keeps the save-ahead's reads in any 60 s under `perMinute` (half
  // the limit by default); it counts refused reads too, so it never trails the NAS's own count. A refusal rests the
  // whole of Retry-After and lowers the pace to two thirds of what the window held when it came (`floor` at least),
  // so it settles under whatever limit this NAS has; refusals during that rest (the player's own fragment, retried) lower
  // it no further. Five quiet minutes restore it. What the player waits for is never held back by it. Its clock is
  // monotonic (performance.now, as greedyLoader's): a TV clock stepped back by NTP must not stop the save-ahead for the
  // size of the step. With an injected or wall clock that steps back, stamps from the "future" are dropped and a rest
  // is never longer than one refusal can ask for (61 s).
  const PACE_PER_MINUTE = 300, PACE_FLOOR = 60, PACE_WINDOW_MS = 60000, PACE_RESTORE_MS = 300000, PACE_REST_MAX_MS = 61000;
  // A refusal's rest in ms: all of Retry-After (the server refuses everything until then), 1..61 s, 2 s without one.
  function restAfterMs(retryAfter) {
    const secs = parseFloat(retryAfter);
    return Math.min(PACE_REST_MAX_MS, 1000 * Math.max(1, isFinite(secs) ? secs : 2));
  }
  function createPacer(o) {
    o = o || {};
    const mono = typeof performance !== "undefined" && typeof performance.now === "function";
    const now = o.now || (mono ? () => performance.now() : Date.now);
    const top = o.perMinute || PACE_PER_MINUTE, floor = o.floor || PACE_FLOOR;
    const reads = [];
    let pace = top, restUntil = 0, refusedAt = -Infinity;
    function prune(t) {
      while (reads.length && reads[reads.length - 1] > t) reads.pop(); // the clock stepped back
      while (reads.length && reads[0] <= t - PACE_WINDOW_MS) reads.shift();
      if (restUntil > t + PACE_REST_MAX_MS) restUntil = t + PACE_REST_MAX_MS;
      if (refusedAt > t) refusedAt = t;
    }
    return {
      note() { const t = now(); prune(t); reads.push(t); },
      // How long the save-ahead rests before its next `need` reads (0: go now).
      restMs(need) {
        const t = now();
        need = need || 2;
        prune(t);
        if (t < restUntil) return restUntil - t;
        if (pace < top && t - refusedAt >= PACE_RESTORE_MS) pace = top;
        const over = reads.length + need - pace;
        return over > 0 ? Math.max(1, reads[Math.min(over, reads.length) - 1] + PACE_WINDOW_MS - t) : 0;
      },
      refused(ms) {
        const t = now();
        prune(t);
        // One lockout lowers the pace once: a refusal while already resting (the player's fragment, asked again every
        // ≤10 s) only extends the rest.
        if (t >= restUntil) pace = Math.max(floor, Math.min(Math.round(pace * 2 / 3), Math.round(reads.length * 2 / 3)));
        restUntil = Math.max(restUntil, t + ms);
        refusedAt = t;
      },
      get pace() { return pace; },
    };
  }
  // One per TV: every feed (an episode and the next one's head start) shares the same sign-in's bucket.
  const sharedPacer = createPacer();

  // ---------- greedy cache: plan and naming ----------
  function resolveUrl(rel, base) {
    if (/^[a-z]+:/i.test(rel)) return rel;
    if (typeof URL === "function") {
      try { return new URL(rel, base).href; } catch (e) { /* fall through */ }
    }
    if (rel.charAt(0) === "/") return base.replace(/^([a-z]+:\/\/[^\/]+).*$/i, "$1") + rel;
    return base.replace(/[^\/]*([?#].*)?$/, "") + rel;
  }
  function parseVodPlaylist(text, url) {
    const segments = [];
    let init = null, duration = null, start = 0;
    String(text).split("\n").forEach((raw) => {
      const line = raw.trim();
      if (line.indexOf("#EXT-X-MAP:") === 0) {
        const m = /URI="([^"]+)"/.exec(line);
        init = m ? resolveUrl(m[1], url) : null;
      } else if (line.indexOf("#EXTINF:") === 0) duration = parseFloat(line.slice(8));
      else if (line && line.charAt(0) !== "#" && duration != null) {
        segments.push({ init, media: resolveUrl(line, url), start, duration });
        start += duration;
        duration = null;
      }
    });
    return segments;
  }
  // #876 review (README "#80: a film playing through a release"): what a fragment's init (ftyp + moov) says about the
  // film's encoding, one entry per track: its handler ("vide", "soun") and sample description (the codec, the picture
  // size or the sound's layout, the codec's own setup: avcC, hvcC, esds…), its bitrate note (btrt) left out. The same
  // text for two inits: they decode alike. null when it can't be read (no moov, a cut or odd box).
  function initEncoding(data) {
    let u8;
    try {
      u8 = ArrayBuffer.isView(data) ? new Uint8Array(data.buffer, data.byteOffset, data.byteLength) : new Uint8Array(data);
    } catch (e) {
      return null;
    }
    const u32 = (o) => u8[o] * 16777216 + (u8[o + 1] << 16) + (u8[o + 2] << 8) + u8[o + 3];
    const hex = (from, to) => {
      let out = "";
      for (let o = from; o < to; o++) out += (u8[o] < 16 ? "0" : "") + u8[o].toString(16);
      return out;
    };
    function boxes(from, to) {
      const out = [];
      for (let o = from; o + 8 <= to;) {
        let size = u32(o), body = o + 8;
        if (size === 1) {
          if (o + 16 > to || u32(o + 8)) return out;
          size = u32(o + 12);
          body = o + 16;
        } else if (size === 0) size = to - o;
        if (size < body - o || o + size > to) return out;
        out.push({ type: String.fromCharCode(u8[o + 4], u8[o + 5], u8[o + 6], u8[o + 7]), start: o, body, end: o + size });
        o += size;
      }
      return out;
    }
    const child = (box, type) => (box ? boxes(box.body, box.end).filter((b) => b.type === type)[0] || null : null);
    const moov = boxes(0, u8.length).filter((b) => b.type === "moov")[0];
    if (!moov) return null;
    const tracks = boxes(moov.body, moov.end).filter((b) => b.type === "trak").map((trak) => {
      const mdia = child(trak, "mdia"), hdlr = child(mdia, "hdlr");
      const stsd = child(child(child(mdia, "minf"), "stbl"), "stsd");
      if (!hdlr || hdlr.body + 12 > hdlr.end || !stsd) return null;
      const handler = String.fromCharCode(u8[hdlr.body + 8], u8[hdlr.body + 9], u8[hdlr.body + 10], u8[hdlr.body + 11]);
      const entry = boxes(stsd.body + 8, stsd.end)[0];
      if (!entry) return null;
      // A sample entry's fixed part before its own boxes: 78 bytes for a picture, 28 for sound (version 0).
      const fixed = handler === "vide" ? 78 : handler === "soun" ? 28 : entry.end - entry.body;
      const inner = Math.min(entry.end, entry.body + fixed);
      const own = boxes(inner, entry.end).filter((b) => b.type !== "btrt").map((b) => hex(b.start, b.end)).join("");
      return handler + ":" + entry.type + ":" + hex(entry.body, inner) + ":" + own;
    });
    return tracks.length && tracks.every(Boolean) ? tracks.join("|") : null;
  }
  // A film's cache name: the file, its audio choice and the server's fragment plan (the same for every
  // session of the same file), so stored fragments survive reloads, server restarts and app restarts.
  function greedyName(item, params, playlistText) {
    const plan = [], re = /#EXTINF:([\d.]+)/g;
    let m;
    while ((m = re.exec(playlistText))) plan.push(m[1]);
    const s = plan.join(",");
    let hash = 0x811c9dc5;
    for (let i = 0; i < s.length; i++) hash = Math.imul(hash ^ s.charCodeAt(i), 0x01000193) >>> 0;
    return "cs-tv:" + item.id + "-" + Math.round(+item.mtime || 0) + "-" + params + "-" + hash.toString(36);
  }
  function segmentAt(segments, seconds) {
    for (let i = 0; i < segments.length; i++) if (seconds < segments[i].start + segments[i].duration) return i;
    return segments.length ? segments.length - 1 : -1;
  }

  // How much this TV may keep. "auto": up to 2 GB, never more than 60% of what the browser offers after
  // other sites' data. A chosen size is honoured up to 90% of the offer. Unknown quota: trust the
  // choice and let QuotaExceededError stop the feed. Under 128 MB is not worth storing: memory only.
  function chooseBudget(o) {
    const choice = o.choice == null || o.choice === "auto" ? null : +o.choice * GB;
    const offer = o.quota ? Math.max(0, o.quota - Math.max(0, (o.usage || 0) - (o.ours || 0))) : null;
    let budget;
    if (offer == null) budget = choice == null ? 2 * GB : choice;
    else if (choice == null) budget = Math.min(2 * GB, offer * 0.6);
    else budget = Math.min(choice, offer * 0.9);
    return budget < 128 * MB ? 0 : Math.floor(budget);
  }
  // Memory for fragments when nothing can be stored (or as the hot set in front of storage).
  function memoryBudget(deviceMemoryGb, storing) {
    if (storing) return 48 * MB;
    const gb = deviceMemoryGb || 1;
    return gb >= 4 ? 320 * MB : gb >= 2 ? 192 * MB : 128 * MB;
  }

  // ---------- greedy cache: storage ----------
  // In-memory store with the same interface as IdbStore (tests, and TVs without IndexedDB).
  // Day 27 (lean): a class (ES2015, as MemoryStore was always made with `new`), its methods as before.
  class MemoryStore {
    constructor(limitBytes) {
      this.limit = limitBytes || Infinity;
      this.index = {};
      this.frags = {};
    }
    open() { return Promise.resolve(); }
    films() { return Promise.resolve(this.index); }
    usage() {
      let n = 0;
      Object.keys(this.index).forEach((k) => { n += this.index[k].bytes || 0; });
      return n;
    }
    touch(name, title) {
      const e = this.index[name] || (this.index[name] = { bytes: 0, used: 0, title: "", have: [] });
      e.used = Date.now();
      if (title) e.title = title;
      return Promise.resolve(e);
    }
    put(name, i, init, media) {
      const bytes = init.byteLength + media.byteLength;
      if (this.usage() + bytes > this.limit) {
        const err = new Error("Quota exceeded");
        err.name = "QuotaExceededError";
        return Promise.reject(err);
      }
      const e = this.index[name] || (this.index[name] = { bytes: 0, used: Date.now(), title: "", have: [] });
      this.frags[name + "#" + i] = { init, media };
      if (e.have.indexOf(i) < 0) { e.have.push(i); e.bytes += bytes; }
      return Promise.resolve();
    }
    get(name, i) {
      return Promise.resolve(this.frags[name + "#" + i] || null);
    }
    drop(name) {
      delete this.index[name];
      Object.keys(this.frags).forEach((k) => { if (k.indexOf(name + "#") === 0) delete this.frags[k]; });
      return Promise.resolve();
    }
    clear() {
      this.index = {};
      this.frags = {};
      return Promise.resolve();
    }
  }

  // IndexedDB store. Cache Storage would need a secure context, and a TV usually reaches the server
  // over plain http on the LAN; IndexedDB works on both. One record per fragment (init + media), and a
  // film record listing which fragments it holds, written in the same transaction.
  function IdbStore(idb, dbName) {
    this.idb = idb;
    this.dbName = dbName || "clearstream-tv-cache";
    this.db = null;
    this.index = {};
    this.opening = null;
  }
  function req(r) {
    return new Promise((resolve, reject) => {
      r.onsuccess = () => resolve(r.result);
      r.onerror = () => reject(r.error);
    });
  }
  function done(tx) {
    return new Promise((resolve, reject) => {
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
      tx.onabort = () => reject(tx.error || new Error("Transaction aborted"));
    });
  }
  // Day 27 (lean): its methods in one object (method shorthand), as before.
  Object.assign(IdbStore.prototype, {
  open() {
    if (this.opening) return this.opening;
    this.opening = task(function* () {
      const open = this.idb.open(this.dbName, 1);
      open.onupgradeneeded = () => {
        const db = open.result;
        if (!db.objectStoreNames.contains("frags")) db.createObjectStore("frags");
        if (!db.objectStoreNames.contains("films")) db.createObjectStore("films");
      };
      this.db = yield req(open);
      const tx = this.db.transaction("films", "readonly");
      const cursor = tx.objectStore("films").openCursor();
      const index = {};
      yield new Promise((resolve, reject) => {
        cursor.onsuccess = () => {
          const c = cursor.result;
          if (!c) return resolve();
          index[c.key] = c.value;
          c.continue();
        };
        cursor.onerror = () => reject(cursor.error);
      });
      this.index = index;
    }, this);
    return this.opening;
  },
  films() { return this.open().then(() => this.index); },
  usage: MemoryStore.prototype.usage,
  touch(name, title) {
    return this.open().then(() => {
      const e = this.index[name] || { bytes: 0, used: 0, title: "", have: [] };
      e.used = Date.now();
      if (title) e.title = title;
      this.index[name] = e;
      const tx = this.db.transaction("films", "readwrite");
      tx.objectStore("films").put(e, name);
      return done(tx).then(() => e);
    });
  },
  put(name, i, init, media) {
    return this.open().then(() => {
      const old = this.index[name] || { bytes: 0, used: Date.now(), title: "", have: [] };
      if (old.have.indexOf(i) >= 0) return undefined;
      const e = { bytes: old.bytes + init.byteLength + media.byteLength, used: old.used, title: old.title,
        have: old.have.concat([i]) };
      const tx = this.db.transaction(["frags", "films"], "readwrite");
      tx.objectStore("frags").put({ init, media }, name + "#" + i);
      tx.objectStore("films").put(e, name);
      return done(tx).then(() => { this.index[name] = e; });
    });
  },
  get(name, i) {
    return this.open().then(() => req(this.db.transaction("frags", "readonly").objectStore("frags").get(name + "#" + i)))
      .then((v) => v || null);
  },
  drop(name) {
    return this.open().then(() => {
      const tx = this.db.transaction(["frags", "films"], "readwrite");
      tx.objectStore("frags").delete(IDBKeyRange.bound(name + "#", name + "#￿"));
      tx.objectStore("films").delete(name);
      delete this.index[name];
      return done(tx);
    });
  },
  clear() {
    return this.open().then(() => {
      const tx = this.db.transaction(["frags", "films"], "readwrite");
      tx.objectStore("frags").clear();
      tx.objectStore("films").clear();
      this.index = {};
      return done(tx);
    });
  },
  });

  // ---------- greedy cache: the feed ----------
  function FeedError(message, status) {
    const e = new Error(message);
    e.status = status || 0;
    return e;
  }

  // ---------- another screen took this session (day 3, PT-3) ----------
  // A session the server stopped for another screen still answers 404, now with X-Clearstream-Stopped: "account"
  // (another screen of this account started) or "share" (another account needed this conversion). `r`: a fetch
  // Response, the XMLHttpRequest hls.js reports, or the feed fetcher's result ({status, stopped}). "" for anything
  // else, and always on servers before day 3 (no header): those keep the old "Reconnecting…" path.
  function stoppedBy(r) {
    if (!r || r.status !== 404) return "";
    let why = null;
    try {
      if (r.stopped !== undefined) why = r.stopped;
      else if (r.headers && typeof r.headers.get === "function") why = r.headers.get("X-Clearstream-Stopped");
      else if (typeof r.getResponseHeader === "function") why = r.getResponseHeader("X-Clearstream-Stopped");
    } catch (e) { why = null; }
    return why ? String(why) : "";
  }
  // Day 6 (day 5's server signal, docs/PLAY-NOW.md "Day 6"): the session's encoder stopped with an error after writing
  // part of the film (ffmpeg failing at a damaged spot, killed, out of memory). Its playlist, /stats and any fragment
  // it never wrote answer 404 with X-Clearstream-Ended: "encoder", a header of its own, so a client that reads only
  // X-Clearstream-Stopped keeps its reconnect path. `r` as stoppedBy (the feed fetcher's result carries `ended`). ""
  // for anything else, and always on servers before day 5.
  function endedBy(r) {
    if (!r || r.status !== 404) return "";
    let why = null;
    try {
      if (r.ended !== undefined) why = r.ended;
      else if (r.headers && typeof r.headers.get === "function") why = r.headers.get("X-Clearstream-Ended");
      else if (typeof r.getResponseHeader === "function") why = r.getResponseHeader("X-Clearstream-Ended");
    } catch (e) { why = null; }
    return why ? String(why) : "";
  }
  // The conversion couldn't read this copy's sound (day 5, transcode AUDIO_STAGES): the /hls answer's `audio`, the
  // playlist's X-Clearstream-Audio or /stats' `audio` says "other" (it plays the file's next soundtrack) or "silent".
  // The words the web player shows; "" for anything else (a readable soundtrack, an older server).
  const SOUND_NOTES = { silent: "This copy’s sound couldn’t be read", other: "This soundtrack couldn’t be read. Playing another one" };
  function soundNote(value) {
    return Object.prototype.hasOwnProperty.call(SOUND_NOTES, String(value)) ? SOUND_NOTES[value] : "";
  }
  // Day 7 (docs/PLAY-NOW.md "Day 7: apps"): the element paused, and the app didn't (`own`: load, the damage card,
  // the download limit), while the film had started: a webOS or Tizen overlay, the system's media keys, a headset.
  // That pause is the viewer's, as the remote's is, so a reload after it stays paused. The element also fires
  // "pause" when the film ends, which is no viewer's pause, and nothing counts before the picture first played.
  function outsidePause(o) {
    return !o.own && !!o.started && !o.ended && !o.error;
  }
  // Day 7: the damage card's report to library health, as the web player's reportDamaged: POST
  // /api/media/{id}/diagnostic with this body (the server's PlaybackDiagnostic). `spot` in whole seconds, the clock the
  // card shows; trigger "encoder": its encoder stopped there (twice, or once and the start again was refused). The
  // server keeps the spot (health.report_played) and the title page warns before Play. null for no usable spot.
  function damageReport(spot, refused, base) {
    if (typeof spot !== "number" || !isFinite(spot) || spot < 0) return null;
    return Object.assign({}, base || {}, {
      event: "damaged", damaged_at: Math.floor(spot), trigger: "encoder",
      reason: refused ? "encoder_refused" : "encoder_twice",
    });
  }
  // ---------- a slow link (day 9; clearstream-nas/docs/PLAY-NOW.md "Day 9: apps") ----------
  // The web player's day-7 measure (docs/IOS-PLAYBACK.md "Day 7 follow-up"), for the TV's fragments. `frags`: this
  // load's finished media fragments, newest last, { bytes, wire (ms from the answer's headers to its last byte: the
  // NAS's wait before it answers is not the connection's), duration (s of film) }. `flight`: the fragment on its way,
  // or null: { duration, arriving (ms since its headers, 0 before them), loaded (bytes), moving (its bytes moved within
  // ARRIVING_MS), asked (ms since it was asked for), netError (a fetch in this load got no answer) }.
  // Returns { have, need } in bit/s (`need` 0 before a fragment finished), or null when the link keeps up, or when a
  // fragment asked for isn't arriving at all: headers in and no bytes for ARRIVING_MS (the link died mid-body), or no
  // headers after ARRIVING_MS or after a network error. That is a dead link or a NAS that isn't answering, not a slow
  // link. A slow link is: the last SLOW_FRAGS fragments took longer on the wire than the film they carry, or the one
  // on its way has been arriving for longer than its film.
  const SLOW_FRAGS = 3, ARRIVING_MS = 6000;
  function slowLink(frags, flight) {
    const recent = (frags || []).filter((f) => f.wire > 0 && f.bytes > 0 && f.duration > 0).slice(-SLOW_FRAGS);
    let bytes = 0, wire = 0, film = 0;
    recent.forEach((f) => { bytes += f.bytes; wire += f.wire; film += f.duration; });
    const need = film > 0 ? (bytes * 8) / film : 0;
    if (flight) {
      if (!flight.moving && (flight.arriving > 0 || flight.netError || flight.asked >= ARRIVING_MS)) return null;
      if (flight.moving && flight.duration > 0 && flight.arriving > flight.duration * 1000) {
        return { have: ((flight.loaded || 0) * 8 * 1000) / flight.arriving, need };
      }
    }
    return film > 0 && wire > film * 1000 ? { have: (bytes * 8 * 1000) / wire, need } : null;
  }
  // A speed as the web player writes it, with no-break spaces: "338 kbit/s", "1.9 Mbit/s".
  function mbps(bits) {
    return bits >= 1e6 ? (bits / 1e6).toFixed(1) + " Mbit/⁠s" : Math.round(bits / 1e3) + " kbit/⁠s";
  }

  // Day 12 (clearstream-nas/docs/PLAY-NOW.md "Day 12: apps"; the web player's U11-7, docs/IOS-PLAYBACK.md "Day 11
  // follow-up" item 2): the slow words were written again every second with the measure's noise (349, 361, 364,
  // 370 kbit/s). A speed now shows rounded (to 10 kbit/s, or 0.1 Mbit/s from 1 Mbit/s up, as mbps writes it) and
  // changes only when the measure moves more than 15 % (SLOW_STEADY) from what shows, so it stays within 15 % of the
  // truth. `shown`: what the words show now (0: nothing yet, a new stall).
  function steadyRate(shown, bits) {
    if (shown > 0 && Math.abs(bits - shown) <= shown * 0.15) return shown;
    return bits >= 1e6 ? Math.round(bits / 1e5) * 1e5 : Math.max(1e4, Math.round(bits / 1e4) * 1e4);
  }
  // The two speeds the slow words show, kept steady against `shown` ({have, need}, or null for a new stall). The
  // shown "have" never reaches the shown "need": a kept figure that would is measured afresh, and equal figures show
  // no speeds (`text` ""). Returns { have, need, text }: the figures to keep, and " (350 kbit/s of 1.1 Mbit/s)".
  function slowSpeeds(shown, slow) {
    if (!slow || !(slow.need > slow.have)) return { have: 0, need: 0, text: "" };
    const was = shown || { have: 0, need: 0 };
    const next = { have: steadyRate(was.have, slow.have), need: steadyRate(was.need, slow.need) };
    if (next.have >= next.need) next.have = steadyRate(0, slow.have);
    next.text = next.need > next.have ? " (" + mbps(next.have) + " of " + mbps(next.need) + ")" : "";
    return next;
  }

  // Day 12 apps 2 (D12-16; clearstream-nas/docs/PLAY-NOW.md "Day 12: apps 2 (device QA)"): the "needs" figure. Device
  // QA 2 at 350 kbit/s: the first stop said the film needs 1.5 Mbit/s (its first three fragments: a start is heavier)
  // while the film averages 1.08. A film the NAS copies (`mode` remux or direct, not the lower quality) is played at the
  // file's own rate: its size over its length (`filmRate`). `slowNeed` puts that into slowLink's answer: the smaller of
  // the two (a file with extra sound tracks is bigger than what plays, so the fragments' figure caps it), or the file's
  // alone before a fragment has finished (the first frame's wait: slowLink's `need` is 0 then). `rate` 0: as it was.
  function filmRate(size, duration) { return size > 0 && duration > 0 ? (size * 8) / duration : 0; }
  function slowNeed(slow, rate) {
    if (!slow || !(rate > 0)) return slow;
    return { have: slow.have, need: slow.need > 0 ? Math.min(slow.need, rate) : rate };
  }

  // Day 13 (clearstream-nas/docs/PLAY-NOW.md "Day 13: apps" item 2; the web player's day-12 U12-2 `lowHelps`,
  // docs/IOS-PLAYBACK.md "Day 12: player 2" item 1): the NAS's lower quality carries up to about LOW_MOST_BPS (the
  // server's transcode.LOW_MOST_BPS: the 1 Mbit/s video cap, 128 kbit/s of sound and the boxes; 1.13–1.17 Mbit/s
  // measured). On a link measured under LOW_HELPS of that, the lower quality would stop as often, so Auto doesn't step
  // down and the slow words say why (LOW_NO_HELP_WORDS). No speed measured (`have` 0 or none) decides nothing.
  const LOW_MOST_BPS = 1170000, LOW_HELPS = 0.5;
  const LOW_NO_HELP_WORDS = "A lower quality needs about " + mbps(LOW_MOST_BPS) + ", so it would keep stopping too.";
  function lowHelps(slow) { return !(slow && slow.have > 0) || slow.have >= LOW_HELPS * LOW_MOST_BPS; }

  // Day 12 (docs/PLAY-NOW.md "Day 12: apps"; the web player's takenWords, docs/IOS-PLAYBACK.md "Day 11: player 3"
  // items 2 and 3): the screens card showed the server's "took this screen's place 3 minutes ago" and "Your NAS hasn't
  // heard from it for 25 s" as they were. Both were true only when the card was asked for, and the card can stay up
  // for minutes. The "when" becomes this TV's clock time with a 2-digit hour ("03:10", "03:10 AM": never a film's
  // "3:10"), from the answer's `ago` and `quiet`, which never go stale: a screen that still holds the place "has had
  // this screen's place since 03:10", one that stopped "took this screen's place at 03:10", and the quiet one "Your NAS
  // hasn't heard from it since 03:09". Words of another shape, or no `ago` (an older server), stay as written.
  // `nowMs`: this TV's clock (Date.now()).
  function clockAt(nowMs, ago) {
    const d = new Date(nowMs - ago * 1000);
    try {
      return d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
    } catch (e) { // an engine without Intl's options: a 24-hour "03:10" by hand
      return (d.getHours() < 10 ? "0" : "") + d.getHours() + ":" + (d.getMinutes() < 10 ? "0" : "") + d.getMinutes();
    }
  }
  function takenWords(taken, nowMs) {
    const text = taken && typeof taken.text === "string" ? taken.text : "";
    const ago = taken && typeof taken.ago === "number" && isFinite(taken.ago) && taken.ago >= 0 ? taken.ago : null;
    const m = ago != null ? /(took this screen's place )(just now|\d+ s ago|\d+ (?:minute|hour|day)s? ago)(?=:)/.exec(text) : null;
    if (!m) return text;
    const when = taken.holds ? "has had this screen's place since " + clockAt(nowMs, ago) : m[1] + "at " + clockAt(nowMs, ago);
    const said = text.slice(0, m.index) + when + text.slice(m.index + m[0].length);
    const quiet = typeof taken.quiet === "number" && isFinite(taken.quiet) && taken.quiet >= 0 ? taken.quiet : null;
    const q = quiet != null ? /(Your NAS hasn't heard from it )for (?:\d+ s|\d+ (?:minute|hour|day)s?|under a minute)(?=\.)/.exec(said) : null;
    return q ? said.slice(0, q.index) + q[1] + "since " + clockAt(nowMs, quiet) + said.slice(q.index + q[0].length) : said;
  }

  // Day 12 (docs/PLAY-NOW.md "Day 12: apps"; the web player's day-11 player 3 item 1): the NAS says which refusal of
  // a lower quality it is. playback-info's `low_code` (with `low_reason`) and a session answer's `quality_code`. These
  // can't change in a viewing of this film (it is already small, has no picture to convert, or can't be a native-VOD
  // lower quality), so Lower is greyed out with the NAS's words before any ask, and Auto never steps down. Any other
  // code (busy, kept, parked, no_gpu, gpu_failed, an unknown one) is temporary: the refusal is handled as before.
  // Day 12 follow-up (docs/PLAY-NOW.md "Day 12: apps", follow-up note; docs/STREAMING.md "Day 12: server" item 4): the
  // web player's table (LOW_REFUSED_FOR), in ms. The GPU refusal is now one of three: `no_gpu` (this NAS has no GPU it
  // can use while its server runs) holds for the viewing like `not_lower`; `gpu_off` (switched off after failed
  // starts, checked again in 10 minutes) and `gpu_failed` (the GPU couldn't convert this film) for the NAS's own 10
  // minutes; `gpu_busy`, busy, kept, parked or an unknown code are temporary (0: Lower stays on offer).
  const LOW_HOLD_MS = { not_lower: Infinity, no_picture: Infinity, no_vod: Infinity, no_gpu: Infinity, gpu_off: 600000, gpu_failed: 600000 };
  function lowHoldMs(code) { return typeof code === "string" && LOW_HOLD_MS.hasOwnProperty(code) ? LOW_HOLD_MS[code] : 0; }
  function lowForGood(code) { return lowHoldMs(code) === Infinity; }

  // The picture is actually moving: not paused, seeking, ended or waiting for data.
  function playingNow(video) {
    return !!video && !video.paused && !video.seeking && !video.ended && video.readyState >= 3;
  }
  const BEAT_MS = 10000;
  // The playing heartbeat (day 3 review): while the picture moves, GET /api/media/hls/{id}/stats?playing=1 every
  // BEAT_MS, so the server counts this TV as watching even when its fragments come from storage (a third screen
  // then stops a paused one, not this). Its 404 also says when another screen took the session, which a TV's own
  // player or a feed holding the film shows nothing of until its buffer runs out. Returns beat(): call it every
  // BEAT_MS. o.session() → the session id or null; o.playing() → bool; o.fetch(url) → Promise<Response>;
  // o.onStopped(why). An old server ignores `playing=1` and answers a stopped session's 404 with no header.
  // Day 6: o.onEnded(why) for a session whose encoder stopped (endedBy), and o.onAudio(value) with a running session's
  // /stats `audio` ("other"/"silent"; native VOD says it only there: its playlist is static). Both optional.
  // Day 41 (README "Day 41: a lost session picks itself up"): a plain 404, no header, is a session the server no longer
  // knows at all (a restart or a deploy forgets every session; the 12-12 Nebula played a stored film 9 minutes on a
  // session the NAS had lost, 55 such 404s ignored). GONE_BEATS of them in a row for the same session call
  // o.onGone(id), optional: the app opens a fresh session where the picture is. Any other answer starts the count again.
  const GONE_BEATS = 2;
  // 12-28 (docs/STREAMING.md "12-28: a frozen page's player lets go"): the NAS no longer counts a bare playlist read as
  // watching after 4 minutes, and a paused TV's player only reads its playlist. o.kept() → bool, optional: while the
  // picture is paused and kept() says so (the app shown, an event session), every KEEP_BEATS beat (the first at once)
  // asks /stats without playing=1, a sign of life with its answer left alone, so a real pause keeps its session.
  const KEEP_BEATS = 3;
  function sessionBeat(o) {
    let busy = false, goneId = null, gone = 0, still = 0;
    return function beat() {
      const id = o.session();
      if (!id || busy) return Promise.resolve(false);
      if (!o.playing()) {
        if (!o.kept || !o.kept() || still++ % KEEP_BEATS) return Promise.resolve(false);
        busy = true;
        const done = () => { busy = false; return false; };
        return o.fetch("/api/media/hls/" + encodeURIComponent(id) + "/stats").then(done, done);
      }
      still = 0;
      busy = true;
      return o.fetch("/api/media/hls/" + encodeURIComponent(id) + "/stats?playing=1").then((r) => {
        busy = false;
        if (o.session() !== id) return false;
        const why = stoppedBy(r);
        if (why) { o.onStopped(why); return true; }
        const ended = endedBy(r);
        if (ended) { if (o.onEnded) o.onEnded(ended); return true; }
        if (r && r.status === 404) {
          // Review (#624): asked while the picture moved, answered after a pause (or a seek, or its end): counts for
          // nothing, the count kept, so the next beat after play decides.
          if (!o.playing()) return false;
          gone = goneId === id ? gone + 1 : 1;
          goneId = id;
          if (gone < GONE_BEATS || !o.onGone) return false;
          gone = 0;
          o.onGone(id);
          return true;
        }
        goneId = null;
        gone = 0;
        if (!r || !r.ok || !o.onAudio || typeof r.json !== "function") return false;
        return Promise.resolve(r.json()).then((stats) => {
          if (stats && stats.audio && o.session() === id) o.onAudio(String(stats.audio));
          return false;
        }, () => false);
      }, () => { busy = false; return false; });
    };
  }
  // Downloads one session's fragments ahead of the player, as fast as the server and the link allow,
  // ONE AT A TIME AND IN ORDER (the server treats a request far from its newest fragment as a seek and
  // restarts its encoder). `get(i, kind)` returns a fragment's init or media part: from memory or
  // storage when it is there, otherwise next in line. Ported from the web app (docs/GREEDY-CACHE.md),
  // with a pluggable store (IndexedDB on TVs) and an abortable XHR fetcher (fetch cannot be aborted
  // before Chromium 66).
  //   o.fetcher(url, signal) → Promise<{status, retryAfter, data: ArrayBuffer}>; rejects on network failure.
  //   o.budget() → bytes this TV may keep in total; o.store → MemoryStore/IdbStore or null (memory only).
  function createFeed(o) {
    const segments = o.segments || parseVodPlaylist(o.text, o.playlist);
    const store = o.store || null, name = o.name, fetcher = o.fetcher, wait = o.wait || delay;
    const pacer = o.pacer || sharedPacer;
    const onChange = o.onChange || (() => {}), onDead = o.onDead || (() => {}), onLost = o.onLost || null;
    const budget = o.budget || (() => Infinity);
    const have = new Set(), hot = new Map(), waiters = new Map();
    const memCap = o.memoryCap || (store ? 48 : 192) * MB;
    const stats = { fetched: 0, fetchedBytes: 0, storedBytes: 0, fromStore: 0, fromMemory: 0, aborted: 0, refused: 0 };
    let full = !store, destroyed = false, dead = false, playhead = 0, pumping = false, hotBytes = 0,
      current = -1, signal = null, wake = null, held = false, lost = null;

    const ready = !store ? Promise.resolve() : task(function* () {
      try {
        yield store.open();
        const index = yield store.films();
        const entry = index[name];
        if (entry) entry.have.forEach((i) => have.add(i));
        yield store.touch(name, o.title || "");
        if (have.size) onChange();
      } catch (e) {
        full = true;
      }
    });

    // Over the memory cap, drop first what storage also holds, then what is behind the playhead, then the
    // farthest ahead, but never `keep` (the fragment just fetched: dropping it would fetch it again).
    function evictHot(keep) {
      while (hotBytes > memCap && hot.size > 1) {
        let victim = -1;
        hot.forEach((_, i) => { if (i !== keep && have.has(i) && (victim < 0 || i < victim)) victim = i; });
        if (victim < 0) hot.forEach((_, i) => { if (i !== keep && i < playhead && (victim < 0 || i < victim)) victim = i; });
        if (victim < 0) hot.forEach((_, i) => { if (i !== keep && i > victim) victim = i; });
        if (victim < 0) return;
        const entry = hot.get(victim);
        hot.delete(victim);
        hotBytes -= entry.init.byteLength + entry.media.byteLength;
      }
    }
    function remember(i, init, media) {
      if (hot.has(i)) return;
      hot.set(i, { init, media });
      hotBytes += init.byteLength + media.byteLength;
      evictHot(i);
    }
    function nextIndex() {
      // Day 10 (the web feed's day-9 `hold`): parked as the TV left the app with the film paused. Not even a waiting
      // request: any fragment request revives the session on the NAS.
      if (held || lost) return -1; // #80: lost, nothing until resume() or fail()
      // The newest request first: after a seek, that is where the player waits.
      const asked = Array.from(waiters.keys()).reverse();
      for (let k = 0; k < asked.length; k++) if (!have.has(asked[k]) && !hot.has(asked[k])) return asked[k];
      if (dead) return -1;
      let aheadBytes = 0;
      for (let i = playhead; i < segments.length; i++) {
        if (have.has(i)) continue;
        const h = hot.get(i);
        if (h) { aheadBytes += h.init.byteLength + h.media.byteLength; continue; }
        // Nothing (more) can be stored: keep a run ahead in memory only.
        if (full && aheadBytes >= memCap * 0.75) return -1;
        return i;
      }
      // Everything ahead is stored: collect the part before the playhead too (a resumed film), so a
      // later rewatch or seek back is local. One restart of the server's encoder, then in order again.
      if (!full) for (let i = 0; i < playhead; i++) if (!have.has(i) && !hot.has(i)) return i;
      return -1;
    }
    function settle(i, result, error) {
      (waiters.get(i) || []).forEach((w) => {
        if (error) w.reject(error);
        else w.resolve((w.kind === "init" ? result.init : result.media).slice(0));
      });
      waiters.delete(i);
    }
    function download(url, sig, i) {
      return task(function* () {
        for (let attempt = 0; ; attempt++) {
          if (destroyed || sig.aborted) throw FeedError("aborted");
          let res = null;
          try {
            pacer.note();
            res = yield fetcher(url, sig);
          } catch (e) {
            if (destroyed || sig.aborted) throw FeedError("aborted");
            yield wait(Math.min(8000, 500 * Math.pow(2, attempt))); // the link dropped: try again
            continue;
          }
          if (res.status >= 200 && res.status < 300) return res.data;
          if (res.status === 404) {
            const ended = FeedError("Playback session has ended", 404);
            ended.stopped = stoppedBy(res); // another screen took it: onDead(error) starts again at once
            ended.ended = endedBy(res); // its encoder stopped (day 6): onDead(error) plays what is held, then once more
            throw ended;
          }
          if (res.status === 503 || res.status === 502 || res.status === 504) {
            const after = parseFloat(res.retryAfter);
            yield wait(isFinite(after) ? Math.min(10, after) * 1000 : 1000); // still preparing
            continue;
          }
          if (res.status === 429) {
            // #70: refused by the read limit. The save-ahead rests all of Retry-After (in pump, where a press wakes
            // it); a fragment the player waits for is asked again after Retry-After capped at 10 s, never failed.
            pacer.refused(restAfterMs(res.retryAfter));
            if (!waiters.has(i)) throw FeedError("refused", 429);
            yield wait(limitWaitMs(res.retryAfter));
            continue;
          }
          throw FeedError("Fragment failed (" + res.status + ")", res.status);
        }
      });
    }
    function room(need) {
      return task(function* () {
        const index = yield store.films(), cap = budget();
        let total = 0;
        Object.keys(index).forEach((k) => { total += index[k].bytes || 0; });
        if (total + need <= cap) return true;
        const others = Object.keys(index).filter((k) => k !== name)
          .sort((a, b) => (index[a].used || 0) - (index[b].used || 0));
        for (let k = 0; k < others.length && total + need > cap; k++) {
          total -= index[others[k]].bytes || 0;
          yield store.drop(others[k]);
        }
        return total + need <= cap;
      });
    }
    function pump() {
      if (pumping) return;
      pumping = true;
      task(function* () {
        yield ready;
        while (!destroyed) {
          const i = nextIndex();
          if (i < 0) {
            yield new Promise((resolve) => { wake = resolve; });
            wake = null;
            continue;
          }
          // #70: the save-ahead keeps under the read limit; what the player waits for goes at once.
          const rest = waiters.has(i) ? 0 : pacer.restMs(2);
          if (rest > 0) {
            yield Promise.race([wait(rest), new Promise((resolve) => { wake = resolve; })]);
            wake = null;
            continue;
          }
          current = i;
          const sig = signal = { aborted: false, onabort: null };
          try {
            const init = yield download(segments[i].init, sig, i);
            const media = yield download(segments[i].media, sig, i);
            stats.fetched += 1;
            stats.fetchedBytes += init.byteLength + media.byteLength;
            remember(i, init, media);
            settle(i, { init, media });
            if (store && !full) {
              const bytes = init.byteLength + media.byteLength;
              if (yield room(bytes)) {
                try {
                  yield store.put(name, i, init, media);
                  have.add(i);
                  stats.storedBytes += bytes;
                } catch (e) {
                  full = true; // the browser's quota: stop growing, keep a run ahead in memory
                }
              } else full = true;
            }
            onChange();
          } catch (ex) {
            if (destroyed) break;
            if (ex.status === 404 && !ex.stopped && !ex.ended && onLost) {
              lost = ex; // #80: a plain 404, the session maybe forgotten by a restart: its waiters wait
              onLost(ex);
            } else if (ex.status === 404) {
              dead = true;
              settle(i, null, ex);
              Array.from(waiters.keys()).forEach((w) => settle(w, null, ex));
              onDead(ex);
            } else if (ex.status === 429 && ex.message === "refused") {
              stats.refused += 1; // #70: not a hole; asked again after the rest
            } else if (ex.message !== "aborted") {
              settle(i, null, ex); // the player's loader reports it; the pump moves on
              if (!waiters.size) playhead = Math.max(playhead, i + 1);
            } else stats.aborted += 1;
          } finally {
            current = -1;
            signal = null;
          }
        }
      }).then(() => { pumping = false; }, () => { pumping = false; });
    }
    function poke() {
      if (wake) wake();
      pump();
    }
    function read(i, kind) {
      const entry = hot.get(i);
      if (entry) {
        stats.fromMemory += 1;
        return Promise.resolve((kind === "init" ? entry.init : entry.media).slice(0));
      }
      if (store && have.has(i)) {
        return store.get(name, i).then((rec) => {
          if (rec) {
            stats.fromStore += 1;
            return kind === "init" ? rec.init : rec.media;
          }
          have.delete(i); // cleared by the browser
          return null;
        }, () => null);
      }
      return Promise.resolve(null);
    }
    function abortCurrent() {
      if (signal && !signal.aborted) {
        signal.aborted = true;
        if (signal.onabort) signal.onabort();
      }
    }

    return {
      segments,
      name,
      stats,
      get(i, kind, token) {
        if (destroyed) return Promise.reject(FeedError("aborted"));
        if (i < 0 || i >= segments.length) return Promise.reject(FeedError("No such fragment", 404));
        return ready.then(() => read(i, kind)).then((stored) => {
          if (stored) {
            playhead = i;
            poke();
            return stored;
          }
          if (dead) throw FeedError("Playback session has ended", 404);
          // A request far from the fragment in flight is a seek: stop prefetching there and fetch this.
          if (current >= 0 && current !== i && (i < current || i > current + 3)) abortCurrent();
          playhead = i;
          const promise = new Promise((resolve, reject) => {
            const list = waiters.get(i) || [];
            waiters.delete(i); // re-inserted as the newest request
            waiters.set(i, list.concat([{ kind, resolve, reject, token }]));
          });
          poke();
          return promise;
        });
      },
      // A loader that gave up (hls.js aborts loads on a seek) no longer holds its fragment's place.
      release(token) {
        Array.from(waiters.entries()).forEach((pair) => {
          const rest = pair[1].filter((w) => w.token !== token);
          pair[1].forEach((w) => { if (w.token === token) w.reject(FeedError("aborted")); });
          if (rest.length) waiters.set(pair[0], rest);
          else waiters.delete(pair[0]);
        });
      },
      position(seconds) {
        const i = segmentAt(segments, seconds);
        if (i >= 0 && i !== playhead) {
          playhead = i;
          evictHot();
          poke();
        }
      },
      ranges() {
        const out = [];
        for (let i = 0; i < segments.length; i++) {
          if (!have.has(i) && !hot.has(i)) continue;
          const s = segments[i], last = out[out.length - 1];
          if (last && Math.abs(last[1] - s.start) < 0.01) last[1] = s.start + s.duration;
          else out.push([s.start, s.start + s.duration]);
        }
        return out;
      },
      // Seconds from `seconds` onward that are already on the TV or in memory.
      aheadOf(seconds) {
        let i = segmentAt(segments, seconds), total = 0;
        if (i < 0) return 0;
        for (; i < segments.length && (have.has(i) || hot.has(i)); i++) total += segments[i].duration;
        return total;
      },
      has(seconds) {
        const i = segmentAt(segments, seconds);
        return i >= 0 && (have.has(i) || hot.has(i));
      },
      get complete() { return segments.length > 0 && segments.every((_, i) => have.has(i)); },
      get stored() { return have.size; },
      get full() { return full; },
      get hotBytes() { return hotBytes; },
      ready,
      start: poke,
      // Day 10 (clearstream-nas/docs/PLAY-NOW.md "Day 10: apps"): parked (the player left with the film paused): fetch
      // nothing, so no request revives the session out of sight; the fragment on its way is dropped and asked again
      // later. `hold(false)` goes on.
      hold(on) {
        held = !!on;
        if (held) abortCurrent();
        else poke();
      },
      get held() { return held; },
      // #80 (README "#80: a film playing through a release"): o.onLost(error), optional, hears a plain 404 (no stopped
      // or ended header) instead of onDead: the feed then fetches nothing and its waiting fragments wait, so the
      // picture plays on what is held while the app asks. `resume(text, url)` goes on with a new session's playlist
      // (the same fragment plan, or false and nothing changes): its fragments from now on, what is held kept.
      // `fail(error)` is the 404 as before: dead, the waiters refused, onDead(error).
      get lost() { return !!lost; },
      resume(text, url) {
        if (destroyed || dead) return false;
        const fresh = parseVodPlaylist(text, url);
        if (fresh.length !== segments.length || fresh.some((f, i) => Math.abs(f.duration - segments[i].duration) > 0.0005)) return false;
        fresh.forEach((f, i) => { segments[i].init = f.init; segments[i].media = f.media; });
        lost = null;
        poke();
        return true;
      },
      // #876 review: whether a new session's fragments decode like those held, before `resume`: the new session's
      // init for the fragment at `seconds` (its first) against the init of the last fragment held from there (what the
      // picture plays into). After a release the new session can encode otherwise (the copy now converted, the GPU's
      // session limit sending it to the processor). Promise<boolean>: false when they differ or either can't be read
      // (in `ms`), and the app reloads.
      sameEncoding(text, url, seconds, ms) {
        if (destroyed || dead) return Promise.resolve(false);
        const fresh = parseVodPlaylist(text, url), j = segmentAt(fresh, seconds);
        let i = segmentAt(segments, seconds), last = -1;
        for (; i >= 0 && i < segments.length && (have.has(i) || hot.has(i)); i++) last = i;
        if (last < 0 || j < 0 || !fresh[j].init) return Promise.resolve(false);
        const sig = { aborted: false };
        delay(ms || 20000).then(() => { sig.aborted = true; if (sig.onabort) sig.onabort(); });
        return Promise.all([read(last, "init"), download(fresh[j].init, sig)]).then((two) => {
          sig.aborted = true;
          const held = initEncoding(two[0]);
          return !!held && held === initEncoding(two[1]);
        }, () => { sig.aborted = true; return false; });
      },
      fail(error) {
        if (!lost || destroyed) return;
        const ex = error || lost;
        lost = null;
        dead = true;
        Array.from(waiters.keys()).forEach((w) => settle(w, null, ex));
        onDead(ex);
      },
      destroy() {
        destroyed = true;
        abortCurrent();
        Array.from(waiters.keys()).forEach((i) => settle(i, null, FeedError("aborted")));
        hot.clear();
        hotBytes = 0;
        if (wake) wake();
      },
    };
  }

  // Day 24 (docs/STREAMING.md "Day 24: the stall at an episode's start"), as the web player's: hls.js 1.6.13 schedules a
  // manifest that is a live playlist one reload out, then its level's load adds another (the first reload two target
  // durations late: 20 s on a 10 s copied GOP). Unscheduled at the manifest, the level's load counts once.
  function firstReloadOnce(hls, Events) {
    hls.on(Events.MANIFEST_LOADED, (_event, data) => ((data && data.levels) || []).forEach((level) => {
      if (level.details && level.details.live) level.details.requestScheduled = -1;
    }));
  }

  // Day 47 (docs/TV-EDGE-REPLAY.md), as the web player's: when the download stops, the listing (an EVENT playlist)
  // stays still and the playhead waits just past its last segment. hls.js 1.6.13 then calls synchronizeToLiveEdge on
  // every reload and, the element not having enough data, seeks back a sync count of segments; the picture replays the
  // last seconds every few seconds. Inside one target duration past the end of a still EVENT listing, skip that seek.
  function holdEdgeReplay(hls) {
    const sc = hls && hls.streamController, sync = sc && sc.synchronizeToLiveEdge;
    if (typeof sync !== "function") return;
    sc.synchronizeToLiveEdge = function (details) {
      const at = this.media && this.media.currentTime;
      if (details && details.type === "EVENT" && at > details.edge && at < details.edge + details.targetduration) return;
      return sync.call(this, details);
    };
  }

  // hls.js fragment loader backed by a feed. Playlists still use hls.js's own loader.
  function greedyLoader(feed, Base) {
    function GreedyLoader(config) {
      this.base = new Base(config);
      this.stats = this.base.stats;
      this.context = null;
      this.live = false;
      this.callbacks = null;
    }
    GreedyLoader.prototype.load = function (context, config, callbacks) {
      const m = /\/(init|seg)(\d{5})\.(?:mp4|m4s)(?:\?|$)/.exec(context.url);
      if (!m) return this.base.load(context, config, callbacks);
      this.context = context;
      this.callbacks = callbacks;
      const stats = this.stats, live = (this.live = {});
      const now = () => (typeof performance !== "undefined" ? performance.now() : Date.now());
      stats.loading.start = now();
      feed.get(+m[2], m[1] === "init" ? "init" : "media", live).then((data) => {
        if (this.live !== live) return;
        const t = now();
        stats.loading.first = stats.loading.first || t;
        stats.loading.end = t;
        stats.loaded = stats.total = data.byteLength;
        this.live = false;
        callbacks.onSuccess({ url: context.url, data }, stats, context, null);
      }, (error) => {
        if (this.live !== live || error.message === "aborted") return;
        this.live = false;
        callbacks.onError({ code: error.status || 0, text: error.message }, context, null, stats);
      });
    };
    GreedyLoader.prototype.abort = function () {
      if (this.live) {
        feed.release(this.live);
        this.live = false;
        this.stats.aborted = true;
        if (this.callbacks && this.callbacks.onAbort) this.callbacks.onAbort(this.stats, this.context, null);
      }
      this.base.abort();
    };
    GreedyLoader.prototype.destroy = function () {
      if (this.live) feed.release(this.live);
      this.live = false;
      this.callbacks = null;
      this.base.destroy();
    };
    GreedyLoader.prototype.getCacheAge = function () { return null; };
    GreedyLoader.prototype.getResponseHeader = function () { return null; };
    return GreedyLoader;
  }

  // Abortable binary GET for the feed (XMLHttpRequest: fetch has no abort before Chromium 66).
  // Day 9: `progress(loaded)`, optional, hears the answer's headers (0) and each progress event's byte count, for the
  // slow-link measure (slowLink).
  function xhrFetch(url, signal, progress) {
    return new Promise((resolve, reject) => {
      const x = new XMLHttpRequest();
      x.open("GET", url, true);
      x.responseType = "arraybuffer";
      x.withCredentials = true;
      if (progress) {
        x.onreadystatechange = () => { if (x.readyState === 2) progress(0); };
        x.onprogress = (e) => progress(e.loaded || 0);
      }
      x.onload = () => resolve({ status: x.status, retryAfter: x.getResponseHeader("Retry-After"),
        stopped: x.getResponseHeader("X-Clearstream-Stopped"), ended: x.getResponseHeader("X-Clearstream-Ended"),
        data: x.response });
      x.onerror = () => reject(FeedError("Network error", 0));
      x.ontimeout = () => reject(FeedError("Timed out", 0));
      x.onabort = () => reject(FeedError("aborted"));
      x.timeout = 60000;
      if (signal) signal.onabort = () => x.abort();
      x.send();
    });
  }

  // ---------- subtitles ----------
  function parseVtt(text) {
    const cues = [];
    const stamp = s => s.replace(",", ".").split(":").reduce((t, n) => t * 60 + parseFloat(n), 0);
    String(text).replace(/\r/g, "").split(/\n\n+/).forEach((block) => {
      const lines = block.split("\n");
      for (let i = 0; i < lines.length; i++) {
        const m = /^\s*([\d:.,]+)\s+-->\s+([\d:.,]+)/.exec(lines[i]);
        if (m) {
          const body = lines.slice(i + 1).join("\n").replace(/<[^>]+>/g, "").trim();
          if (body) cues.push({ start: stamp(m[1]), end: stamp(m[2]), text: body });
          break;
        }
      }
    });
    return cues;
  }
  // Bug #3 (docs/SUBTITLE-LIVE-FIT.md): the nudge after a fit lands under one made before it, so the lines at the
  // playhead stay where the viewer put them. The fit's move there is the median of (new start - old start) over lines
  // whose words are said once within 3 min of t (caption clock) on both sides; the nudge takes it, in half seconds
  // within +-30 s as the server keeps it. No nudge, or under two lines to match: the nudge is left as it is (a wrong
  // one is worse than none). Positive shift = earlier, as drawSubs reads it.
  function refitShift(before, after, t, shift) {
    if (!shift) return shift;
    const near = (list) => {
      const once = new Map();
      list.forEach((c) => { if (c.end > t - 180 && c.start < t + 180) once.set(c.text, once.has(c.text) ? null : c); });
      return once;
    };
    const a = near(before), b = near(after), moves = [];
    a.forEach((c, text) => { if (c && b.get(text)) moves.push(b.get(text).start - c.start); });
    if (moves.length < 2) return shift;
    moves.sort((x, y) => x - y);
    return Math.max(-30, Math.min(30, Math.round((shift + moves[moves.length >> 1]) * 2) / 2)) || 0;
  }
  // The server lists picture subtitles (PGS/VobSub, ids like "i3") with `unavailable` set and no language: they
  // can't be shown as text, so the TV never offers them, and a choice remembered as one is ignored.
  function textSubtitles(list) {
    return (Array.isArray(list) ? list : []).filter((t) => t && !t.unavailable);
  }
  // Round 3 (the desk's MAJOR): a track kept for this file ({ id, language, forced }) comes back by its id, else by its
  // language and kind, never by its language alone ("English Full" is not "English Signs & Songs"); a language alone
  // (a show's pick) takes the full track before a forced one, as the web player does.
  // Bug #26: an action ("Get English subtitles", id "find") is never chosen by itself, only pressed.
  const pickable = list => textSubtitles(list).filter(t => !t.action);
  function rememberedSubtitle(list, wanted) {
    try { wanted = JSON.parse(wanted); } catch (e) { /* a server object or legacy language */ }
    if (!wanted || wanted === "off") return null;
    const first = fn => pickable(list).find(fn) || null;
    if (typeof wanted === "object") return first((t) => t.id === wanted.id) || first((t) => (t.language === wanted.language || t.id === wanted.language) && !t.forced === !wanted.forced);
    return first((t) => t.id === wanted) || first((t) => t.language === wanted && !t.forced) || first((t) => t.language === wanted);
  }
  // Day 28 (app/language.py): with no pick kept for the show, the server's: `auto` "same" under audio in the account's
  // language (a forced track), "other" under another language, "any" under both.
  function autoSubtitle(list, audio, mine) {
    const a = languageTag(audio), m = languageTag(mine), want = a && m && a !== m ? "other" : "same";
    return pickable(list).find(t => t.auto === "any" || t.auto === want) || null;
  }
  function cueAt(cues, t, clock) {
    const out = [];
    let next = Infinity;
    for (const {start, end, text} of cues) {
      if (start > t) next = Math.min(next, start);
      else if (end >= t) {
        out.push(text);
        next = Math.min(next, end + 0.001);
      }
    }
    if (clock) clock.nextCue = next;
    return out.join("\n");
  }

  // ---------- QR code (day 21, U21-7: Add a person and the sign-in screen) ----------
  // The link a phone opens, drawn on the TV, so nobody types a URL on a phone from across the room. Made here, never by
  // an outside service (the link carries a sign-in code). Byte mode, error correction M, versions 1-10 (up to 213
  // bytes; the link with its code is about 60), the mask with the lowest penalty, as ISO/IEC 18004 says. Returns the
  // modules as rows of booleans (true = dark), without the quiet zone, or null for a text too long.
  const QR_ECC_M = [0, 10, 16, 26, 18, 24, 16, 18, 22, 22, 26]; // error-correction codewords per block, by version
  const QR_BLOCKS_M = [0, 1, 1, 1, 2, 2, 4, 4, 4, 5, 5];
  function qrRawModules(ver) {
    let n = (16 * ver + 128) * ver + 64;
    if (ver >= 2) {
      const align = Math.floor(ver / 7) + 2;
      n -= (25 * align - 10) * align - 55;
      if (ver >= 7) n -= 36;
    }
    return n;
  }
  function qrAlignments(ver) {
    if (ver === 1) return [];
    const count = Math.floor(ver / 7) + 2, size = ver * 4 + 17;
    const step = Math.ceil((ver * 4 + 4) / (count * 2 - 2)) * 2;
    const out = [6];
    for (let pos = size - 7; out.length < count; pos -= step) out.splice(1, 0, pos);
    return out;
  }
  function qrMul(x, y) { // GF(2^8) modulo x^8 + x^4 + x^3 + x^2 + 1
    let z = 0;
    for (let i = 7; i >= 0; i--) {
      z = (z << 1) ^ ((z >>> 7) * 0x11d);
      z ^= ((y >>> i) & 1) * x;
    }
    return z;
  }
  function qrEcc(data, degree) {
    const div = [];
    for (let i = 0; i < degree - 1; i++) div.push(0);
    div.push(1);
    let root = 1;
    for (let i = 0; i < degree; i++) {
      for (let j = 0; j < div.length; j++) {
        div[j] = qrMul(div[j], root);
        if (j + 1 < div.length) div[j] ^= div[j + 1];
      }
      root = qrMul(root, 2);
    }
    const out = div.map(() => 0);
    data.forEach((b) => {
      const factor = b ^ out.shift();
      out.push(0);
      div.forEach((c, i) => { out[i] ^= qrMul(c, factor); });
    });
    return out;
  }
  function qrBytes(text) { // UTF-8, without TextEncoder (older TV engines may not have it)
    const s = unescape(encodeURIComponent(String(text)));
    const out = [];
    for (let i = 0; i < s.length; i++) out.push(s.charCodeAt(i));
    return out;
  }
  function qrCode(text) {
    const bytes = qrBytes(text);
    let ver = 1;
    const capacity = (v) => Math.floor(qrRawModules(v) / 8) - QR_ECC_M[v] * QR_BLOCKS_M[v];
    while (ver <= 10 && 4 + (ver < 10 ? 8 : 16) + 8 * bytes.length > capacity(ver) * 8) ver++;
    if (ver > 10) return null;
    // The data: mode 0100 (bytes), the count, the bytes, a terminator, then the pad bytes 0xEC 0x11.
    const bits = [];
    const put = (value, len) => { for (let i = len - 1; i >= 0; i--) bits.push((value >>> i) & 1); };
    put(4, 4);
    put(bytes.length, ver < 10 ? 8 : 16);
    bytes.forEach((b) => put(b, 8));
    const room = capacity(ver) * 8;
    put(0, Math.min(4, room - bits.length));
    put(0, (8 - (bits.length % 8)) % 8);
    for (let pad = 0xec; bits.length < room; pad ^= 0xec ^ 0x11) put(pad, 8);
    const data = [];
    for (let i = 0; i < bits.length; i += 8) {
      let b = 0;
      for (let j = 0; j < 8; j++) b = (b << 1) | bits[i + j];
      data.push(b);
    }
    // Blocks, each with its error correction, then interleaved column by column.
    const raw = Math.floor(qrRawModules(ver) / 8), blocks = QR_BLOCKS_M[ver], eccLen = QR_ECC_M[ver];
    const short = blocks - (raw % blocks), shortLen = Math.floor(raw / blocks);
    const parts = [];
    for (let i = 0, k = 0; i < blocks; i++) {
      const len = shortLen - eccLen + (i < short ? 0 : 1);
      const dat = data.slice(k, k + len);
      k += len;
      parts.push({ dat, ecc: qrEcc(dat, eccLen) });
    }
    const words = [];
    for (let i = 0; i <= shortLen - eccLen; i++) parts.forEach((p) => { if (i < p.dat.length) words.push(p.dat[i]); });
    for (let i = 0; i < eccLen; i++) parts.forEach((p) => words.push(p.ecc[i]));
    // The grid: finders, timing, alignment, the dark module and the reserved format and version areas first.
    const size = ver * 4 + 17, dark = [], fixed = [];
    for (let y = 0; y < size; y++) { dark.push([]); fixed.push([]); for (let x = 0; x < size; x++) { dark[y].push(false); fixed[y].push(false); } }
    const set = (x, y, on) => { dark[y][x] = on; fixed[y][x] = true; };
    for (let i = 0; i < size; i++) { set(6, i, i % 2 === 0); set(i, 6, i % 2 === 0); }
    [[3, 3], [size - 4, 3], [3, size - 4]].forEach((c) => {
      for (let dy = -4; dy <= 4; dy++) for (let dx = -4; dx <= 4; dx++) {
        const x = c[0] + dx, y = c[1] + dy, d = Math.max(Math.abs(dx), Math.abs(dy));
        if (x >= 0 && x < size && y >= 0 && y < size) set(x, y, d !== 2 && d !== 4);
      }
    });
    const al = qrAlignments(ver);
    al.forEach((ay, i) => al.forEach((ax, j) => {
      if ((i === 0 && j === 0) || (i === 0 && j === al.length - 1) || (i === al.length - 1 && j === 0)) return;
      for (let dy = -2; dy <= 2; dy++) for (let dx = -2; dx <= 2; dx++) set(ax + dx, ay + dy, Math.max(Math.abs(dx), Math.abs(dy)) !== 1);
    }));
    const format = (mask) => { // error correction M (00) and the mask, BCH(15,5), XOR 0x5412
      let rem = mask;
      for (let i = 0; i < 10; i++) rem = (rem << 1) ^ ((rem >>> 9) * 0x537);
      const f = ((mask << 10) | rem) ^ 0x5412;
      for (let i = 0; i <= 5; i++) set(8, i, ((f >>> i) & 1) === 1);
      set(8, 7, ((f >>> 6) & 1) === 1);
      set(8, 8, ((f >>> 7) & 1) === 1);
      set(7, 8, ((f >>> 8) & 1) === 1);
      for (let i = 9; i < 15; i++) set(14 - i, 8, ((f >>> i) & 1) === 1);
      for (let i = 0; i < 8; i++) set(size - 1 - i, 8, ((f >>> i) & 1) === 1);
      for (let i = 8; i < 15; i++) set(8, size - 15 + i, ((f >>> i) & 1) === 1);
      set(8, size - 8, true);
    };
    format(0);
    if (ver >= 7) {
      let rem = ver;
      for (let i = 0; i < 12; i++) rem = (rem << 1) ^ ((rem >>> 11) * 0x1f25);
      const v = (ver << 12) | rem;
      for (let i = 0; i < 18; i++) {
        const on = ((v >>> i) & 1) === 1, a = size - 11 + (i % 3), b = Math.floor(i / 3);
        set(a, b, on);
        set(b, a, on);
      }
    }
    // The codewords, two columns at a time, upwards then downwards, from the bottom right.
    let bit = 0;
    for (let right = size - 1; right >= 1; right -= 2) {
      if (right === 6) right = 5;
      for (let vert = 0; vert < size; vert++) for (let j = 0; j < 2; j++) {
        const x = right - j, up = ((right + 1) & 2) === 0, y = up ? size - 1 - vert : vert;
        if (fixed[y][x] || bit >= words.length * 8) continue;
        dark[y][x] = ((words[bit >>> 3] >>> (7 - (bit & 7))) & 1) === 1;
        bit++;
      }
    }
    const MASKS = [(x, y) => (x + y) % 2 === 0, (x, y) => y % 2 === 0, (x) => x % 3 === 0, (x, y) => (x + y) % 3 === 0,
      (x, y) => (Math.floor(x / 3) + Math.floor(y / 2)) % 2 === 0, (x, y) => ((x * y) % 2) + ((x * y) % 3) === 0,
      (x, y) => (((x * y) % 2) + ((x * y) % 3)) % 2 === 0, (x, y) => (((x + y) % 2) + ((x * y) % 3)) % 2 === 0];
    const apply = (m) => { for (let y = 0; y < size; y++) for (let x = 0; x < size; x++) if (!fixed[y][x] && MASKS[m](x, y)) dark[y][x] = !dark[y][x]; };
    const penalty = () => {
      let score = 0, total = 0;
      const line = (get) => {
        for (let a = 0; a < size; a++) {
          let run = 1, s = "";
          for (let b = 0; b < size; b++) {
            const on = get(a, b);
            s += on ? "1" : "0";
            if (b > 0 && on === get(a, b - 1)) { run++; if (run === 5) score += 3; else if (run > 5) score++; } else run = 1;
          }
          s = "0000" + s + "0000";
          for (let i = s.indexOf("1011101"); i >= 0; i = s.indexOf("1011101", i + 1)) {
            if (s.substr(i - 4, 4) === "0000" || s.substr(i + 7, 4) === "0000") score += 40;
          }
        }
      };
      line((y, x) => dark[y][x]);
      line((x, y) => dark[y][x]);
      for (let y = 0; y < size; y++) for (let x = 0; x < size; x++) {
        if (dark[y][x]) total++;
        if (x < size - 1 && y < size - 1 && dark[y][x] === dark[y][x + 1] && dark[y][x] === dark[y + 1][x] && dark[y][x] === dark[y + 1][x + 1]) score += 3;
      }
      return score + Math.floor(Math.abs(total * 20 - size * size * 10) / (size * size)) * 10;
    };
    let best = 0, low = Infinity;
    for (let m = 0; m < 8; m++) {
      apply(m);
      format(m);
      const p = penalty();
      if (p < low) { low = p; best = m; }
      apply(m); // XOR again: back to unmasked
    }
    apply(best);
    format(best);
    return dark;
  }

  // ---------- device sign-in (proposed server API; see README "Server requests") ----------
  // Polls until the phone approves the code. `post(path, body)` → Promise<{status, body}>.
  // Day 8: `opts.onBusy(busy)` after every poll that goes on: true while the server answers 503 with reason "disk" (its
  // session write waited out a disk stall, day 7; the approval is kept for the next poll), else false.
  function pollDeviceLogin(post, deviceCode, opts) {
    opts = opts || {};
    const wait = opts.wait || delay, interval = (opts.interval || 3) * 1000, deadline = (opts.now || Date.now)() +
      (opts.expiresIn || 600) * 1000;
    return task(function* () {
      while ((opts.now || Date.now)() < deadline) {
        if (opts.cancelled && opts.cancelled()) return { status: "cancelled" };
        const res = yield post("/api/auth/device/poll", { device_code: deviceCode });
        if (res.status === 200 && res.body && res.body.authenticated) return { status: "ok", session: res.body };
        if (res.status === 410 || res.status === 404) return { status: "expired" };
        if (res.status === 403) return { status: "denied" };
        if (opts.onBusy) opts.onBusy(res.status === 503 && !!res.body && res.body.reason === "disk");
        yield wait(interval);
      }
      return { status: "expired" };
    });
  }

  // ----- Day 38: the Android player under the page (clearstream-nas/apps/android/README.md "Day 38: the native
  // video plane"; docs/STREAMING.md "Day 38"). Android's WebView (Chromium) takes a hardware decoder only for a
  // stream no taller than that decoder's height AT ITS WIDEST width; a TV chip that says "4096 wide, then 544 high"
  // (the Nebula P1i's OMX.MS.AVC.Decoder) sends 1080p to the software decoder, which stalls every few seconds. Android's
  // own player asks the decoder about 1920×1080 itself and gets the hardware. The shell reports both views
  // (ClearstreamShell.planeCaps(): {web, hw}, the tallest AVC height each would hardware-decode); the page then plays
  // through the shell's player, drawn under a see-through page, when the WebView can't but the decoder can.
  // pref: the Settings choice ("off": never; "on": whenever the shell has one; anything else: the rule).
  function planeWanted(caps, pref) {
    if (!caps || pref === "off" || !(caps.hw > 0)) return false;
    return pref === "on" || (caps.web < 1080 && caps.hw >= 1080);
  }
  // Makes the page's own <video> element `el` drive the shell's player: its fields and methods are own properties over
  // the element's (paused, currentTime, duration, ended, seeking, readyState, buffered, error, src, play, pause, load,
  // removeAttribute, canPlayType), so the player, its listeners and playingNow() work unchanged. The element never
  // gets a source. Every command carries a number the shell echoes (`c`); a report older than the newest command
  // keeps its position and paused out (a seek or pause the shell hasn't run yet must not jump back), and one from
  // before the newest load or stop counts for nothing. `fire(name)` dispatches an event on the element; `shown(bool)`
  // hears when the shell's picture starts (a source) and ends. Returns { receive(report), stop(), detach() } — receive
  // gets the shell's report: { c, ev: [names], t, d, p, e, r, b, err }; detach gives the element its own fields back.
  function nativePlane(el, bridge, fire, shown) {
    let cmd = 0, since = 0, src = "", st = null;
    const fresh = () => ({ t: 0, d: NaN, p: true, e: false, r: 0, b: 0, err: null, seeking: false });
    st = fresh();
    const next = () => (cmd += 1);
    const keep = (name) => names.push([name, Object.getOwnPropertyDescriptor(el, name)]);
    const own = (name, get, set) => { keep(name); Object.defineProperty(el, name, { configurable: true, get, set }); };
    const value = (name, fn) => { keep(name); Object.defineProperty(el, name, { configurable: true, writable: true, value: fn }); };
    const plainRemove = el.removeAttribute, names = [];
    const show = (on) => { if (shown) shown(on); };
    function stop() {
      if (!src) return;
      src = ""; st = fresh(); since = next();
      bridge.planeStop(since);
      show(false);
    }
    own("paused", () => st.p);
    own("ended", () => st.e);
    own("seeking", () => st.seeking);
    own("readyState", () => st.r);
    own("duration", () => st.d);
    own("error", () => st.err);
    own("buffered", () => (st.b > st.t ? { length: 1, start: () => st.t, end: () => st.b } : { length: 0, start: () => 0, end: () => 0 }));
    own("currentTime", () => st.t, (v) => {
      v = Math.max(0, Number(v) || 0);
      st.t = v; st.e = false;
      if (!src) return;
      st.seeking = true;
      bridge.planeSeek(v, next());
      fire("seeking");
    });
    own("src", () => src, (v) => {
      v = String(v || "");
      if (!v) return stop();
      src = v; st = fresh(); since = next();
      bridge.planeLoad(v, 0, since);
      show(true);
    });
    value("removeAttribute", function (name) {
      if (name === "src") stop();
      return plainRemove.call(el, name);
    });
    value("load", () => { if (!src) st = fresh(); });
    value("canPlayType", (type) => (/mpegurl|mp4/i.test(type) ? "maybe" : ""));
    value("play", () => {
      if (!src) return Promise.resolve();
      const was = st.p;
      st.p = false; st.e = false;
      bridge.planePlay(next());
      if (was) fire("play");
      return Promise.resolve();
    });
    value("pause", () => {
      if (!src || st.p) return;
      st.p = true;
      bridge.planePause(next());
      fire("pause");
    });
    function receive(m) {
      if (!m || !src || !(m.c >= since)) return; // before the newest load or stop: another film's
      const current = m.c >= cmd;
      st.d = m.d >= 0 ? m.d : NaN;
      st.r = m.r | 0;
      st.b = Number(m.b) || 0;
      if (m.err) st.err = { code: m.err };
      const was = st.p;
      if (current) {
        st.t = Number(m.t) || 0;
        st.p = !!m.p;
      }
      const evs = (m.ev || []).filter((n) => current || (n !== "seeked" && n !== "timeupdate"));
      if (current && evs.indexOf("seeked") >= 0) st.seeking = false;
      if (current && m.e) st.e = st.p = true; // as the element: `ended` already reads true at its "pause"
      if (st.p !== was) fire(st.p ? "pause" : "play");
      evs.forEach((n) => fire(n));
      return current; // the caller may redraw a paused frame only when we accepted its clock
    }
    function detach() { names.forEach((n) => { if (n[1]) Object.defineProperty(el, n[0], n[1]); else delete el[n[0]]; }); }
    return { receive, stop, detach };
  }

  // ----- scrub thumbnails (day 40; clearstream-nas/docs/TRICKPLAY.md "What each client changes"). The server's index
  // (GET /api/media/{id}/trickplay.json, 200 only: a 202 is "not drawn yet" and the bubble stays as it was) holds a
  // frame every `interval` s, `width`×`height`, in sheets of `columns`×`rows`. trickplayTile is the web player's maths
  // (app/static/app.js trickplayTile): frame round(t / interval), drawn `width` px wide, for a CSS background.
  function trickplayUsable(tp) {
    return !!tp && tp.count > 0 && tp.interval > 0 && tp.width > 0 && tp.height > 0 && tp.columns > 0 && tp.rows > 0 &&
      Array.isArray(tp.sheets) && tp.sheets.length > 0;
  }
  function trickplayTile(tp, t, width) {
    if (!trickplayUsable(tp) || !isFinite(t)) return null;
    const index = Math.min(tp.count - 1, Math.max(0, Math.round(t / tp.interval)));
    const per = tp.columns * tp.rows, sheet = Math.floor(index / per), cell = index % per;
    const k = width / tp.width, w = tp.width * k, ht = tp.height * k;
    const px = (n) => Math.round(n * 100) / 100 + "px";
    return tp.sheets[sheet] ? {
      url: tp.sheets[sheet], index, sheet,
      size: px(tp.columns * w) + " " + px(tp.rows * ht),
      position: px(-(cell % tp.columns) * w) + " " + px(-Math.floor(cell / tp.columns) * ht),
    } : null;
  }
  // The sheets the bubble may draw: each loads once through `makeImage()` (an Image); `ready(url)` says its picture is
  // in (the bubble then draws it as a background from the browser's cache: the server sends them immutable), and
  // `onReady(url)` is called then. At most `keep` are held (a 1600×900 sheet is ~5.8 MB decoded; the TVs have 1-2 GB),
  // the oldest asked let go first.
  function TrickplaySheets(makeImage, onReady, keep) {
    let held = []; // [{url, img, ready}], oldest first
    const find = (url) => held.filter((x) => x.url === url)[0];
    const drop = (x) => { x.img.onload = x.img.onerror = null; };
    return {
      get held() { return held; },
      want(url) {
        let got = find(url);
        if (got) held.splice(held.indexOf(got), 1);
        else {
          let img = null;
          try { img = makeImage(); } catch (e) { /* no Image: no pictures */ }
          if (!url || !img) return;
          got = { url, img, ready: false };
          img.onload = () => { got.ready = true; drop(got); if (find(url) === got) onReady(url); };
          img.onerror = () => drop(got);
          img.src = url;
        }
        held.push(got);
        while (held.length > (keep || 3)) drop(held.shift());
      },
      ready: (url) => !!(find(url) || {}).ready,
      clear() { held.forEach(drop); held = []; },
    };
  }

  // Day 27 (lean): shorthand properties (ES2015, inside compat.test.js's ES2016), 263 served bytes fewer than `MB: MB`.
  return {
    MB, GB, task, delay, keyAction, ONCE_KEYS, PressGate, TIZEN_KEYS, platformOf,
    pickNext, railOffset, fmtTime, fmtBytes, languageName,
    audioLabel, audioWant, pickAudio, audioMissing, decodeEntities, pickProgress, resumePoint,
    upNextDue, watchPoint, airsNext, airsWords, // day 18
    creditsUsable, CREDITS_ASK_LEFT, // day 19
    episodeOf, episodeShort, episodeText, resumeLabel, episodeCount, libraryEpisodes, sortedEpisodes, nextEpisodeFile, nextFromDisplay,
    nextInOrder, nextOrGap, gapWords, leftFresh, withLeft, rowsWithLeft, LEFT_MS, // day 41
    withoutGone, // bugfinder #326
    showTarget, waitingTarget, waitingWords, // day 15 (D14-9)
    upNextStatus, // day 17 apps 2
    openingSeason, // day 16 (D15-6)
    continueRows, nextUpNote, // day 17
    nameWords, nameRank, rankByName, watchingItems, // day 39: finding on the TV
    usedPhoneLately, // TV team December 26: Search's phone line
    watchNextJson, playParam, WATCH_NEXT_MAX, // day 34: the TV's own home screen
    pickupOf, pickupWords, PICKUP_MAX_MS, // day 20
    goBackWords, // #110
    WHO_IDLE_MS, whoIdle, whoStillHere, whoTiles, faceOf, // day 20: Who's watching? (day 30: faceOf)
    personName, qrCode, // day 21
    SeekAccumulator, limitWaitMs, parseVodPlaylist, initEncoding, greedyName, segmentAt,
    createPacer, restAfterMs, // #70
    chooseBudget, memoryBudget, MemoryStore, IdbStore,
    createFeed, greedyLoader, firstReloadOnce, holdEdgeReplay, xhrFetch, parseVtt, refitShift, cueAt,
    textSubtitles, rememberedSubtitle, autoSubtitle,
    pollDeviceLogin, resolveUrl, stoppedBy, playingNow,
    BEAT_MS, GONE_BEATS, KEEP_BEATS, sessionBeat, endedBy, soundNote,
    outsidePause, damageReport,
    slowLink, mbps, nextSaid, SLOW_FRAGS, ARRIVING_MS,
    steadyRate, slowSpeeds, filmRate, slowNeed, takenWords, lowForGood, lowHoldMs, // day 12
    lowHelps, LOW_MOST_BPS, LOW_NO_HELP_WORDS, // day 13
    GET_WAIT, NO_VPN, GET_MISS_MAX, getPlayWords, noCopyWords, letGo, getPlayRun, // day 27: Get & play
    planeWanted, nativePlane, // day 38: the Android player under the page
    trickplayUsable, trickplayTile, TrickplaySheets, // day 40: scrub thumbnails
  };
});
