// The iPhone app's own player (mobile/README.md "Native player"; app build 6 on). openPlayer starts the film as
// always (Play, Get & play's words, retries, the screens card); when its playlist is ready it hands the film to the
// app (app.js handOff) and closes. This module is the page's part from then on.
// - The app makes the film's server calls itself (mobile/src/server.ts: the watch point, still watching, the
//   session's end), since this page sleeps when the phone is locked or in Picture in Picture (the merge desk's review
//   of #418, S3). The page makes them only for an event marked `page` (the app's sign-in check failed): one owner.
// - The page keeps what only it knows and tells the app as it learns it (`meta`): the title from a late /display,
//   the next episode (the web player's rules: the catalog's, else the NAS's ready file, asked again near the end), its
//   credits (the end card's countdown, and the watched mark), the subtitles (windows of a track still being read).
// - The start is watched: the app must take the film within TAKE_MS and show its first frame within the web player's
//   own START_MIN_MS, else (or on the app's failure) the web player opens again at the point reached.
// Loaded only inside the app (globalThis.__clearView.play and the server's app_player), so a browser runs none of it.
// `o`: openPlayer's own names (its handOff passes them as they are, the fewest bytes in app.js).
const TAKE_MS = 3000, SAVE_MS = 5000, STATS_MS = 10000, NEXT_AGAIN_MS = 30000, SUBS_AGAIN_MS = 15000, COUNTDOWN_S = 15;
export default (o) => {
  const { $, api, openPlayer, pressPlay, sheetFor, rightsRemembered, watchPoint, upNextFrom, nextEpisodeAfter, state, item,
    session, app, boot, art, series } = o;
  const gone = o.shut(), offset = o.p.offset, duration = o.total(), clock = o.clockOffset, who = state.username;
  // The account that started it (#418 re-check S1): signed out or switched mid-film (the page doesn't reload), this
  // film is never saved, reopened or followed as the new one; the app's player is stopped.
  const mine = () => state.username === who;
  const opener = o.dialog._opener, poster = o.el.poster || art, foreign = o.listeningForeign();
  const wanted = o.serverProgress.tracks?.subtitle ?? o.stored(o.subKey());
  // The heading the web player showed (the catalog's name, or /display's), then that player closes: the app's plays.
  const known = { title: $("#player-title").textContent || item.title, subtitle: $("#player-sub").textContent };
  if (!gone) o.dialog.close();
  let n = o.upNext, at = o.at, done = false, taken = false, framed = false, owner = null, chain = Promise.resolve(), saved = 0;
  let said = 0, credits = null, guess, creditsAsked = false, countFrom = null, autoTried = false, nextAsked = Date.now();
  let subs = [], subTimer = 0, shift = 0, stopped = null; // stopped: what runs once the app says "stopped"
  const film = (t) => offset + t;
  const report = (event, extra) => api(`/api/media/${item.id}/diagnostic`, { method: "POST", json: { event, mode: "app",
    native: true, engine: "app", position: film(at), agent: (navigator.userAgent || "").slice(0, 160), ...extra } }).catch(() => {});

  // ----- the next episode and the end card, told to the app as they're learned
  const epShort = (e) => `S${e.season} E${e.episode}`;
  const card = () => (n ? upNextFrom(duration, credits, guess) : null); // film seconds, the web player's end card
  const meta = (extra = {}) => !done && app.tell({ type: "meta", ...extra, credits,
    next: n ? `${n.fetch ? "Get & play" : "Next episode"} ${epShort(n.ep)}` : null,
    nextAt: card() ? Math.max(0, card().at - offset) : null });
  // /display's next episode, when it is a file on the NAS that comes right after this one (readDisplayNext's rule).
  const ready = (named) => {
    const x = named?.next, s = named?.next_status;
    return x?.media_id > 0 && x.media_id !== item.id && x.season > 0 && Number.isFinite(x.episode)
      && (x.season > named.season || (x.season === named.season && x.episode > named.episode))
      && (!s || (s.state === "ready" && s.media_id === x.media_id && s.season === x.season && s.episode === x.episode))
      ? { show: x.title || named.title, media: { id: x.media_id, kind: "video", title: x.title || named.title },
        ep: { season: x.season, episode: x.episode, last: x.last, title: x.episode_title || "" } } : null;
  };
  // A /display answer that came after the hand-off (S1): its title (when the caller had none) and the next episode
  // (the catalog's for a show it knows, else the NAS's file), as the web player's applyNext would have shown them.
  o.display.then((named) => {
    if (done || !named) return;
    const learned = {};
    if (named.title && !o.headingKnown) {
      known.title = learned.title = named.title;
      known.subtitle = learned.sub = String(named.subtitle ?? "").replace(/^S(\d+) · E(\d+)(?=$|[ –-])/, "S$1 E$2");
    }
    const found = series && nextEpisodeAfter(series.title, series.season, series.episode);
    n ||= found ? { title: series.title, ep: found } : series ? null : ready(named);
    meta(learned);
  }, () => {});

  // ----- moving on: the app steps aside first (its last save and the session's end), then the page goes on
  const stopThen = (then) => {
    if (done) return;
    done = true;
    clearTimeout(subTimer);
    const timer = setTimeout(() => stopped?.(), TAKE_MS); // an app that never answers doesn't hold the page
    stopped = () => { clearTimeout(timer); stopped = null; then(); };
    app.tell({ type: "stop" });
    if (owner === "page") pageEnd();
  };
  const next = (auto) => {
    if (!n || (auto && (state.unattended >= 3 || (n.fetch && !rightsRemembered())))) return false;
    state.unattended = auto ? (state.unattended || 0) + 1 : 0;
    const last = n.ep.last > n.ep.episode ? `–${n.ep.last}` : "";
    const play = () => n.media ? openPlayer(n.media, opener, null, { known: { title: n.show, subtitle: epShort(n.ep) + last } })
      : pressPlay(sheetFor(n.title), { season: n.ep.season, episode: n.ep.episode }, opener);
    auto ? stopThen(play) : play();
    return true;
  };
  // The app's player couldn't take or play this copy: the web player opens it again at the point reached, with its
  // repairs (state.webPlay keeps this file there for the page's life).
  const back = (why) => {
    if (done) return;
    report("native_failed", { error: String(why || "").slice(0, 160) });
    const web = () => { if (!mine()) return; state.webPlay = item.id; openPlayer(item, opener, series, { known, art }); };
    if (!taken) return void (done = true, app.tell({ type: "stop" }), web()); // the app never had it
    stopThen(() => (owner === "page" ? pageSave(at).then(web) : web()));
  };

  // ----- the film's server calls, only for an event the app marked `page` (it couldn't make them)
  const pageSave = (t) => (chain = chain.then(() => {
    saved = Date.now();
    if (!duration || !framed || !mine()) return; // nothing before the first frame, nor without a length (writeCheckpoint)
    return api(`/api/playback/${item.id}`, { method: "PUT", keepalive: true,
      json: { position: watchPoint(film(t), duration, credits), duration, observed_at: (Date.now() + clock) / 1000 } }).catch(() => {});
  }));
  const pageEnd = () => session && api(`/api/media/hls/${session}`, { method: "DELETE", keepalive: true }).catch(() => {});

  // ----- subtitles: the web player's pick (autoSubs), asked from the playhead; a track still being read comes in
  // windows (S5: each window goes once, the app keeps and dedupes them), a whole track once, in place of them
  const cues = (track) => {
    clearTimeout(subTimer);
    if (!track || done) return;
    const ask = () => fetch(`/api/media/${item.id}/subtitles/${track.id}.vtt?at=${Math.max(0, film(at)).toFixed(1)}`,
      { credentials: "same-origin", cache: "no-store" })
      .then((r) => (r.ok ? r.text() : Promise.reject(r)))
      .then((text) => {
        if (done || o.sub !== track) return;
        const partial = text.includes("NOTE clearstream-partial");
        // `shift`: added to the app player's clock to read the cues (where the stream starts in the film, plus the
        // nudge kept with this track: the web player's showCue reads now() + subShift).
        app.tell({ type: "cues", id: String(track.id), vtt: text, shift: offset + shift, add: partial });
        if (partial) subTimer = setTimeout(ask, SUBS_AGAIN_MS);
      }, () => {});
    ask();
  };
  const pickSub = (list) => {
    const w = wanted;
    return w === "off" ? null
      : w?.language != null ? list.find((t) => t.id === w.id) || list.find((t) => (t.language === w.language || t.id === w.language) && !t.forced === !w.forced) || null
      : w ? list.find((t) => !t.forced && (t.language === w || t.id === w)) || list.find((t) => t.language === w) || null
      : list.find((t) => t.auto === "any" || t.auto === (foreign ? "other" : "same")) || null;
  };
  api(`/api/media/${item.id}/subtitles`).then((list) => {
    subs = (Array.isArray(list) ? list : []).filter((t) => !t.unavailable && !t.action);
    if (done || !subs.length) return;
    o.sub = pickSub(subs);
    shift = o.sub && wanted?.id === o.sub.id ? +wanted.shift || 0 : 0;
    app.tell({ type: "subs", list: subs.map((t) => ({ id: String(t.id), label: t.label })), on: o.sub ? String(o.sub.id) : null });
    cues(o.sub);
  }, () => {});

  // ----- what the app's player tells the page
  const heard = (e) => {
    if (!e || typeof e !== "object") return;
    if (e.type === "stopped") return stopped?.();
    if (done) return void (e.type === "taken" && app.tell({ type: "stop" })); // S2: taken after the web player opened
    if (!mine()) return void (done = true, clearTimeout(subTimer), app.tell({ type: "stop" }));
    if (Number.isFinite(e.t)) at = e.t;
    if (e.page) owner = "page";
    const t = film(at);
    if (e.type === "taken") taken = true;
    else if (e.type === "touch") state.unattended = 0; // someone is watching (the web player's `touched`)
    else if (e.type === "first" && !framed) {
      framed = true;
      // The start's timings, as the web player reports them (STREAMING.md "Day 13"): ask → answer, and ask → the
      // app's first frame, so the health page's per-device medians compare the two players on the same phone.
      if (boot.ask > 0) {
        const a = boot.answer > 0 ? Math.round(boot.answer - boot.ask) : null, p = Math.round(performance.now() - boot.ask);
        report("start", { start_answer_ms: a, start_playing_ms: p, reason: `app a${a ?? "-"} p${p}` });
      }
    } else if (e.type === "time") {
      if (owner === "page" && e.playing) {
        if (Date.now() - saved >= SAVE_MS) pageSave(at);
        if (session && Date.now() - said >= STATS_MS) {
          said = Date.now();
          api(`/api/media/hls/${session}/stats?playing=true`).catch(() => {});
        }
      }
      // The credits, once (the web player asks after a minute or in the last 10, when there is a next episode).
      if (n && !creditsAsked && (t > 60 || duration - t < 600)) {
        creditsAsked = true;
        api(`/api/media/${item.id}/credits`).then((r) => {
          if (!Number.isFinite(r?.start) && !Number.isFinite(r?.guess)) return;
          credits = Number.isFinite(r.start) ? r.start : null;
          guess = r.guess;
          meta();
        }, () => {});
      }
      // Near the end, the NAS asked again (nextAgain): an episode still downloading may have finished.
      if ((!n || n.fetch) && !series && duration - t < 600 && Date.now() - nextAsked >= NEXT_AGAIN_MS) {
        nextAsked = Date.now();
        api(`/api/media/${item.id}/display`).then((named) => { const r = ready(named); if (r && !done) { n = r; meta(); } }, () => {});
      }
      // The end card's countdown: COUNTDOWN_S s of playing into the credits, then the next one, once (render's rule).
      const c = card();
      if (c?.credits && t >= c.at && t < duration && e.playing) {
        countFrom ??= t;
        if (t - countFrom >= COUNTDOWN_S && !autoTried) autoTried = true, next(true);
      } else if (!c?.credits || t < c.at) countFrom = null, autoTried = false;
    } else if (e.type === "pause" || e.type === "seek") {
      if (owner === "page") pageSave(at);
      if (e.type === "seek" && o.sub) cues(o.sub); // a track still being read: the cues there now, not in 15 s
    } else if (e.type === "sub") {
      o.sub = subs.find((t) => String(t.id) === e.id) || null;
      shift = 0;
      api(`/api/playback/${item.id}/tracks`, { method: "PUT",
        json: { subtitle: o.sub ? { id: o.sub.id, language: o.sub.language || "", forced: !!o.sub.forced } : "off" } }).catch(() => {});
      cues(o.sub);
    } else if (e.type === "close" || e.type === "next") {
      done = true;
      clearTimeout(subTimer);
      if (owner === "page") pageSave(at), pageEnd();
      if (e.type === "next") next(false);
    } else if (e.type === "ended") {
      if (owner === "page") pageSave(at);
      // A real end with no credits card counted down (the web player's `ended` rule): the next one.
      if (n && duration > 120 && t >= duration - 5 && !autoTried) autoTried = true, next(true);
    } else if (e.type === "failed") back(e.error);
  };
  // Closed while this module loaded: nothing plays, and the session ends now rather than at the NAS's idle limit.
  if (gone) return void (done = true, pageEnd());
  const c = card();
  if (!app.play({ src: o.src, title: known.title, sub: known.subtitle, art: poster, at: o.at, paused: o.paused,
    next: n ? `${n.fetch ? "Get & play" : "Next episode"} ${epShort(n.ep)}` : null, nextAt: c ? Math.max(0, c.at - offset) : null,
    id: item.id, session: session || null, offset, duration, clock, credits }, heard)) return back("refused");
  // The start's watchdogs (S2): taken at once, the first frame within the web player's own start limit.
  setTimeout(() => taken || back("not taken"), TAKE_MS);
  if (!o.paused) setTimeout(() => framed || back("no first frame"), o.START_MIN_MS); // a watch link waits for its Play
};
