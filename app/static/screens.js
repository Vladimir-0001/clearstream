const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const within = (p, ms) => Promise.race([p, wait(ms).then(() => { throw Object.assign(new Error("timeout"), { status: 0 }); })]);

export function names(screens) {
  const all = {}, seen = {};
  screens.forEach((s) => { all[s.name] = (all[s.name] || 0) + 1; });
  return screens.map((s) => (all[s.name] > 1 ? `${s.name} ${(seen[s.name] = (seen[s.name] || 0) + 1)}` : s.name));
}

export function said(e, who) {
  const s = e?.status;
  return s === 409 ? `${who} didn't take it. It may be playing something else now, or need a press there.`
    : s === 404 ? `${who} isn't open any more.`
    : s === 504 ? `${who} didn't answer. Try again.`
    : s === 0 ? "Can't reach Static right now."
    : "That didn't work. Try again.";
}

const clock = (t) => {
  const s = Math.max(0, Math.floor(t)) || 0, m = Math.floor(s / 60), p = (n) => String(n).padStart(2, "0");
  return m >= 60 ? `${Math.floor(m / 60)}:${p(m % 60)}:${p(s % 60)}` : `${m}:${p(s % 60)}`;
};

export default async function start({ h, api, toast, state, openPlayer, icon }) {
  const doc = document, byId = (id) => doc.getElementById(id);
  const closeMenu = () => { try { const m = byId("account-menu"); if (m?.matches(":popover-open")) m.hidePopover(); } catch {} };
  const css = h("link", { rel: "stylesheet", href: "/static/screens.css" });
  await new Promise((r) => { css.addEventListener("load", r); css.addEventListener("error", r); setTimeout(r, 4000); doc.head.append(css); });
  if (!window.ClearstreamScreens) await import("/static/screens-listen.js").catch(() => {});
  if (!window.ClearstreamScreens) return null;

  const pb = state.screenButton = h("button", { id: "player-screens", class: "player-menu-item", type: "button",
    role: "menuitem", "aria-haspopup": "dialog", hidden: true }, icon("cast"), "Cast to screen");
  doc.querySelector(".player-advanced")?.append(pb);
  const show = (on) => { pb.hidden = !on; byId("menu-screens").hidden = !on; };
  const ask = (path, opts) => api(path, opts).then((r) => {
    if (path === "/api/screens" && r && typeof r === "object") show(true);
    return r;
  }, (e) => {
    if (path === "/api/screens" && (e?.status === 404 || e?.status === 405)) show(false);
    throw e;
  });
  const gen = () => `${state.generation}:${state.username || ""}`;
  const signedIn = () => !!(state.csrf && state.username);
  const playing = () => (state.player?.item ? state.player : null);

  // A toggle may only cancel a seek. Require a paused element.
  const pause = (p) => {
    if (p.pause) p.pause();
    else if (!p.el.paused) p.toggle();
    if (!p.el.paused) p.el.pause();
    return p.el.paused;
  };
  let transferring = false;
  const listener = window.ClearstreamScreens({
    tv: false,
    api: ask,
    gen,
    idle: () => signedIn() && !state.player && !doc.querySelector("dialog[open]"),
    player: () => {
      const p = playing();
      return p && signedIn() ? {
        s: p, media: p.item.id, now: p.here, paused: p.el.paused,
        pauseIt: () => pause(p),
        playIt: () => { if (p.el.paused) p.toggle(); return wait(900).then(() => state.player === p && !p.el.paused); },
        seekTo: (t) => p.seek(t),
      } : null;
    },
    open: ({ media, startAt }) => {
      if (doc.querySelector(".idle")) window.dispatchEvent(new Event("pointerdown"));
      openPlayer(media, null, null, { at: startAt });
    },
  });
  const send = (body) => within(listener.send(body), 9000);

  let open = null;
  const HANDOFF_MS = 15000; // a film sent to a screen: its row says Connecting… until it plays, at most this long
  function picker(opener, handoff = null) {
    if (open || !signedIn()) return;
    closeMenu();
    const g = gen(), titles = new Map(), busy = new Set();
    let screens = [], drawn, sent = handoff, remote, seq = 0, timer, late = null, lost = "";
    // #244 r1: the hand-off ends on its own clock, so a failing list never leaves Connecting… up
    const deadline = sent && setTimeout(() => { if (mine() && sent) draw(); }, Math.max(0, sent.at + HANDOFF_MS - Date.now()));
    const list = h("ul", { id: "screens-list", class: "screens-list" });
    const status = h("p", { id: "screens-status", class: "screens-status muted", role: "status", "aria-live": "polite" });
    const empty = h("p", { class: "screens-empty muted", hidden: true },
      "Open Static on another device with this profile. Leave it on Home.");
    const dlg = h("dialog", { id: "screens-dialog", class: "modal screens", "aria-labelledby": "screens-title" },
      h("div", { class: "modal-body" },
        h("h2", { id: "screens-title" }, playing() ? "Cast to screen" : "Your screens"),
        playing() ? h("div", { class: "screen-source" }, icon("cast"),
          h("span", {}, "Move playback at ", h("strong", {}, clock(playing().here())))) : null,
        h("button", { class: "icon-btn dialog-close", type: "button", "aria-label": "Close", onclick: () => dlg.close() }, icon("x")),
        list, empty, status));
    const mine = () => open === dlg && gen() === g;
    const say = (words, bad) => { if (mine()) status.textContent = words; else if (words && gen() === g) toast(words, bad ? "error" : "info"); };
    const title = (id) => {
      if (!titles.has(id)) titles.set(id, within(api(`/api/media/${id}`), 4000).then((m) => m?.title || "", () => { titles.delete(id); return ""; }));
      return titles.get(id);
    };

    function button(s, act, label, words, primary) {
      return h("button", { class: `btn btn-sm ${primary ? "btn-primary" : "btn-secondary"}`, type: "button", "data-act": act,
        "aria-label": words ? null : `${label}: ${s.label}`, "aria-disabled": busy.has(s.id) ? "true" : null, onclick: () => command(s, act) },
      words ? label : icon(act === "pause" ? "pause" : act === "resume" ? "play" : act === "back" ? "back-10" : "fwd-10"));
    }
    // #244: the row is the one place that says what a screen does, from its last report. A screen just handed a film
    // reports it paused while it loads it, so until it says playing (or HANDOFF_MS passes) its row still says Connecting….
    const connecting = (s) => s.media ? sent?.id === s.id && s.media === sent.media && s.paused : busy.has(s.id) || sent?.id === s.id;
    function row(s) {
      const device = icon(/iphone|ipad|phone|mobile|tablet/i.test(s.name) ? "handset" : "display");
      const joining = connecting(s);
      const identity = h("span", { class: "screen-info" }, h("strong", { class: "screen-name" }, s.label),
        h("span", { class: "screen-now" }, joining ? "Connecting…"
          : s.media ? `${s.paused ? "Paused" : "Playing"} · ${s.title || "A film"} · ${clock(s.position)}` : "Ready to play"));
      const attrs = { class: "screen-row", "data-screen": s.id, "aria-busy": busy.has(s.id) ? "true" : null };
      if (!s.media && playing()) {
        return h("li", attrs, h("button", { class: "screen-pick", type: "button", "data-act": "open",
          "aria-label": `Move playback to ${s.label}`, "aria-disabled": transferring ? "true" : null,
          onclick: () => command(s, "open") }, device, identity, icon("chevron-right")));
      }
      const acts = [];
      if (s.media && s.play && !joining) {
        acts.push(s.paused ? button(s, "resume", "Resume") : button(s, "pause", "Pause"),
          button(s, "back", "Back 10 seconds"), button(s, "forward", "Forward 10 seconds"));
        if (!state.player) acts.push(button(s, "here", "Play here", true, true));
      }
      return h("li", attrs, h("div", { class: "screen-meta" }, device, identity),
        acts.length ? h("div", { class: "screen-acts" }, acts) : null);
    }
    function draw() {
      const labels = names(screens);
      screens.forEach((s, i) => { s.label = labels[i]; });
      if (sent) { // #244: no sentence repeats the row; a line only when the screen never took the film
        const s = screens.find((x) => x.id === sent.id), there = s?.media === sent.media;
        if (s && status.textContent === `Connecting to ${sent.label}…`) say(""); // its row says it now
        if (there && !s.paused) sent = null;
        else if (Date.now() - sent.at >= HANDOFF_MS) {
          if (!there && !lost) say((late = { id: sent.id, media: sent.media, words: `${sent.label} hasn't started it.` }).words);
          sent = null;
        }
      }
      if (late && screens.find((x) => x.id === late.id)?.media === late.media) { // started after all
        if (status.textContent === late.words) say("");
        late = null;
      }
      const model = JSON.stringify([screens, [...busy], sent?.id, !!state.player, !!playing(), !!lost]);
      if (model === drawn) return;
      drawn = model;
      const at = doc.activeElement, id = list.contains(at) ? at.closest("[data-screen]")?.dataset.screen : null;
      const act = at?.dataset?.act, twin = { pause: "resume", resume: "pause" }[act];
      list.replaceChildren(...screens.map(row));
      empty.hidden = screens.length > 0 || !!lost;
      if (id) {
        const r = [...list.children].find((x) => x.dataset.screen === id);
        const b = r && [...r.querySelectorAll("button")];
        (b?.find((x) => x.dataset.act === act) || b?.find((x) => x.dataset.act === twin) || b?.[0] || dlg.querySelector(".dialog-close")).focus();
      }
    }
    async function refresh() {
      const n = ++seq;
      clearTimeout(timer);
      if (!mine()) return void (open === dlg && dlg.close());
      try {
        const r = await send({ action: "list" });
        const got = Array.isArray(r?.screens) ? r.screens.filter((s) => s && /^[0-9a-f]{32}$/.test(s.id)) : [];
        got.sort((a, b) => String(a.name).localeCompare(String(b.name)) || (a.id < b.id ? -1 : 1));
        await Promise.all(got.map(async (s) => { if (s.media) s.title = await title(s.media); }));
        if (n !== seq) return;
        if (!mine()) return void (open === dlg && dlg.close());
        screens = got;
        if (lost && status.textContent === lost) say("");
        lost = "";
        draw();
      } catch (e) {
        if (n !== seq || !mine()) return;
        // #244 r1: a failed list says so, rows or not; the next good list clears it
        if (!lost || status.textContent === lost || !status.textContent) say(lost = said(e, "Static"));
      }
      if (n === seq && open === dlg) timer = setTimeout(refresh, 4000);
    }
    async function command(s, act) {
      if (busy.has(s.id) || !mine() || transferring) return;
      const moving = act === "open" || act === "here";
      if (moving) transferring = true;
      busy.add(s.id);
      draw();
      const name = s.label, p = playing();
      const hold = () => { if (gen() === g && state.player === p && !p.el.paused) p.el.pause(); };
      try {
        if (act === "open") {
          if (!p) return;
          p.el.addEventListener?.("play", hold);
          if (!pause(p)) return say("Pause this device before switching screens.", true);
          say(`Connecting to ${name}…`);
          const r = await send({ action: "open", target: s.id, media: p.item.id, position: p.here(), play: null });
          if (gen() !== g || state.player !== p || !pd.open) return;
          if (r?.ok !== true) throw new Error();
          if (mine() && dlg.open) remote = { id: s.id, media: p.item.id, label: name, at: Date.now() };
          else say(`Sent to ${name}.`);
          pd.close();
        } else if (act === "here") {
          const r = await send({ action: "pause", target: s.id, media: s.media, play: s.play });
          if (!r?.ok) throw new Error();
          const item = await within(api(`/api/media/${s.media}`), 6000);
          if (!mine() || state.player) return;
          dlg.close();
          openPlayer(item, opener?.isConnected ? opener : null, null, { at: r?.position ?? s.position });
        } else {
          await send({ action: act, target: s.id, media: s.media, play: s.play });
          say(""); // #244: the row's redraw below says Paused or Playing and the new clock
        }
      } catch (e) {
        say(said(e, name) + (act === "open" && state.player === p ? " Paused here." : ""), true);
      } finally {
        if (act === "open") p?.el.removeEventListener?.("play", hold);
        if (moving) transferring = false;
        busy.delete(s.id);
        if (open === dlg) { drawn = ""; refresh(); }
      }
    }

    dlg.addEventListener("keydown", (e) => e.stopPropagation()); // the player's own keys stay out of it
    dlg.addEventListener("click", (e) => { if (e.target === dlg) dlg.close(); });
    dlg.addEventListener("close", () => {
      clearTimeout(timer);
      clearTimeout(deadline);
      seq++;
      open = null;
      dlg.remove();
      if (remote && gen() === g && !state.player) picker(doc.querySelector(".avatar-btn"), remote);
      else if (opener?.isConnected) opener.focus();
    });
    const pd = byId("player-dialog"), frame = state.player && pd?.open ? pd.querySelector(".player-frame") : null;
    if (frame) pd.addEventListener("close", () => open === dlg && dlg.close(), { once: true });
    (frame || doc.body).append(dlg);
    open = dlg;
    say(handoff ? `Connecting to ${handoff.label}…` : "Looking for your screens…");
    dlg.showModal();
    refresh().then(() => { if (mine() && status.textContent === "Looking for your screens…") say(""); });
  }

  // #245 (docs/SCREENS-CLIENT.md "Send to your TV"): one tap on a title sheet starts the film on the person's own idle TV
  // at the same place as this phone. The server says which TVs are near (app/routers/screens.py _place); a phone away
  // from home, or one it can't place, hears none and gets no chip. The list is read ahead (Static's start, a press
  // anywhere, coming back to the page) so the sheet decides before its row is drawn: a late answer never adds a chip
  // under a finger, it counts for the next sheet.
  let near = null, looked = 0, looking = false;
  const SEEN = 3e5; // ms an answer stands for the next sheet; past it the sheet shows no chip
  const look = () => {
    if (looking || !signedIn() || doc.hidden || Date.now() - looked < 15000) return;
    looking = true;
    const g = gen();
    send({ action: "list" }).then((r) => {
      const got = (Array.isArray(r?.screens) ? r.screens : []).filter((s) => s && /^[0-9a-f]{32}$/.test(s.id));
      got.sort((a, b) => String(a.name).localeCompare(String(b.name)) || (a.id < b.id ? -1 : 1));
      const labels = names(got);
      near = { g, at: Date.now(), tvs: got.map((s, i) => ({ id: s.id, name: s.name, label: labels[i], ok: s.near === true && s.tv === true && !s.media }))
        .filter((s) => s.ok) };
    }, () => { near = null; }).finally(() => { looking = false; looked = Date.now(); });
  };
  const LAST = "static.sendTo";
  const nearTv = () => {
    if (!near || near.g !== gen() || Date.now() - near.at > SEEN || !near.tvs.length) return null;
    let last = null;
    try { last = localStorage.getItem(LAST); } catch {}
    return near.tvs.find((s) => s.name === last) || near.tvs[0];
  };
  async function sendTo(b) {
    const tv = b._tv, what = b._what;
    if (!what || b.getAttribute("aria-busy") === "true" || !signedIn()) return;
    const g = gen();
    // The sheet's own quiet line under the row (Play's hint), whichever drawing of it is on the page now.
    const line = (words) => {
      const p = b.closest(".title-headline")?.querySelector(".play-hint");
      if (p && gen() === g) { p.textContent = words; p.hidden = !words; }
    };
    b.setAttribute("aria-busy", "true");
    b.replaceChildren(h("span", { class: "btn-spinner", "aria-hidden": "true" }), h("span", { class: "send-name" }, tv.label));
    line("");
    const slow = setTimeout(() => line(`Connecting to ${tv.label}…`), 3000);
    try {
      // The TV says no when it's busy by now (the server's 409): that answer is the last word, said in the same line.
      const r = await send({ action: "open", target: tv.id, media: what.media, position: what.at, play: null });
      if (gen() !== g) return;
      if (r?.ok !== true) throw Object.assign(new Error("declined"), { status: 409 });
      try { localStorage.setItem(LAST, tv.name); } catch {}
      line("");
      picker(b, { id: tv.id, media: what.media, label: tv.label, at: Date.now() }); // its remote: Pause, ±10 s
    } catch (e) {
      line(said(e, tv.label));
    } finally {
      clearTimeout(slow);
      b.removeAttribute("aria-busy");
      b.replaceChildren(icon("cast"), h("span", { class: "send-name" }, tv.label));
    }
  }
  // app.js's title sheet: chip() once per sheet, before its row is drawn (null: none for this sheet); ready(chip, what)
  // each time Play knows what it plays ({media, at} of the library's copy, or null: the chip keeps its place, unseen).
  state.sendChip = {
    chip: () => {
      const tv = nearTv();
      if (!tv) return null;
      const b = h("button", { class: "btn btn-secondary send-chip is-off", type: "button", title: `Play on ${tv.label}`,
        "aria-label": `Play on ${tv.label}` }, icon("cast"), h("span", { class: "send-name" }, tv.label));
      b._tv = tv;
      b._what = null;
      b.addEventListener("click", () => sendTo(b));
      return b;
    },
    ready: (b, what) => {
      if (!b) return;
      b._what = what && what.media > 0 ? { media: what.media, at: what.at > 0 ? what.at : 0 } : null;
      b.classList.toggle("is-off", !b._what);
    },
  };
  doc.addEventListener("pointerdown", look, { capture: true, passive: true });
  doc.addEventListener("visibilitychange", look);

  byId("menu-screens")?.addEventListener("click", () => picker(doc.querySelector(".avatar-btn")));
  pb.addEventListener("click", () => {
    const options = pb.closest(".player-controls")?.querySelector('.player-options [aria-expanded="true"]');
    options?.click();
    picker(options || pb);
  });
  look();
  return { listener, picker, close: () => open?.close() };
}
