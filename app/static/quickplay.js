// Batch C: Desktop Quick-Play Command Palette (/ or Cmd+K / Ctrl+K).
// Lazy-loaded on first trigger so startup downloads zero extra bytes.
let styled = false;
function ensureStyles() {
  if (styled) return;
  styled = true;
  try {
    const sheet = new CSSStyleSheet();
    sheet.replaceSync(`
.qp-dialog{width:min(620px,calc(100vw - 32px));max-height:min(76vh,620px);margin:min(12vh,96px) auto auto;padding:0;border:1px solid rgb(255 255 255 / 0.16);border-radius:18px;background:rgb(18 19 24 / 0.92);color:var(--text);box-shadow:0 32px 90px rgb(0 0 0 / 0.72),inset 0 1px 0 rgb(255 255 255 / 0.08);overflow:hidden}
@supports (backdrop-filter:blur(1px)){.qp-dialog{background:rgb(18 19 24 / 0.82);backdrop-filter:blur(28px) saturate(1.4);-webkit-backdrop-filter:blur(28px) saturate(1.4)}}
.qp-dialog::backdrop{background:rgb(6 7 10 / 0.64);backdrop-filter:blur(4px)}
.qp-dialog[open]{display:flex;flex-direction:column;animation:pop-in var(--base) var(--ease)}
.qp-head{display:flex;align-items:center;gap:12px;padding:14px 16px;border-bottom:1px solid var(--line)}
.qp-head>.icon{width:20px;height:20px;flex:none;color:var(--accent)}
.qp-input{flex:1;min-width:0;min-height:36px;padding:0;border:0;background:transparent;color:var(--text);font-size:1.05rem;font-weight:500;outline:none}
.qp-input:focus-visible{outline:none}
.qp-input::placeholder{color:var(--text-3)}
.qp-esc{padding:3px 8px;border:1px solid var(--line-strong);border-radius:6px;background:rgb(255 255 255 / 0.05);color:var(--text-3);font-size:11px;font-weight:600;letter-spacing:0.03em}
.qp-list{flex:1;overflow-y:auto;padding:8px}
.qp-group{padding:10px 10px 4px;color:var(--text-3);font-size:11px;font-weight:650;letter-spacing:0.07em;text-transform:uppercase}
.qp-row{display:flex;align-items:center;gap:12px;width:100%;padding:8px 10px;border:0;border-radius:10px;background:transparent;color:var(--text);text-align:left;cursor:pointer;transition:background-color 100ms var(--ease)}
.qp-row[aria-selected="true"],.qp-row:hover{background:rgb(255 255 255 / 0.08)}
.qp-row[aria-selected="true"]{box-shadow:inset 0 0 0 1px rgb(56 189 248 / 0.28)}
.qp-poster{flex:none;width:32px;height:48px;border-radius:6px;overflow:hidden;background:var(--surface-2);display:grid;place-items:center;color:var(--text-3)}
.qp-poster img{width:100%;height:100%;object-fit:cover}
.qp-poster .icon{width:16px;height:16px}
.qp-body{flex:1;min-width:0;display:grid;gap:2px}
.qp-title{font-size:var(--fs-base);font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.qp-meta{color:var(--text-3);font-size:var(--fs-xs);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.qp-badge{display:inline-flex;align-items:center;gap:5px;padding:4px 10px;border-radius:999px;background:var(--accent-soft);border:1px solid rgb(56 189 248 / 0.3);color:var(--brand-aqua);font-size:11px;font-weight:650;white-space:nowrap}
.qp-badge .icon{width:11px;height:11px}
.qp-badge.is-catalog{background:rgb(255 255 255 / 0.06);border-color:var(--line);color:var(--text-2)}
.qp-info{flex:none;width:32px;height:32px;display:grid;place-items:center;border:0;border-radius:8px;background:transparent;color:var(--text-3)}
.qp-info:hover{background:rgb(255 255 255 / 0.1);color:var(--text)}
.qp-info .icon{width:15px;height:15px}
.qp-empty{padding:28px 16px;text-align:center;color:var(--text-3);font-size:var(--fs-sm)}
.qp-foot{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:12px;padding:10px 16px;border-top:1px solid var(--line);background:rgb(10 11 14 / 0.45);color:var(--text-3);font-size:11px}
.qp-keys{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
.qp-keys kbd{padding:1px 6px;border:1px solid var(--line-strong);border-radius:5px;background:rgb(255 255 255 / 0.06);color:var(--text-2);font-family:inherit;font-size:10px;font-weight:600}
`);
    document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
  } catch { /* fallback */ }
}

let dialog = null;

export function openQuickPlay(app) {
  ensureStyles();
  const { h, icon, cachedApi, openPlayer, openTitle, collectionOpen, libraryTarget, epShort, fmtClock, kindName, state, submitSearch } = app;
  if (!state.csrf || !state.username) return;
  if (dialog?.open) {
    dialog.querySelector(".qp-input")?.focus();
    return;
  }
  if (!dialog) {
    dialog = h("dialog", { id: "quickplay-dialog", class: "qp-dialog", "aria-label": "Quick Play" });
    document.body.append(dialog);
  }

  // busy: the rows on screen are not this search's yet, so Enter waits for them (queued) rather than act on old rows.
  let seq = 0, active = 0, entries = [], timer = null, ctrl = null, libCache = null, busy = true, queued = null;

  const input = h("input", {
    class: "qp-input",
    type: "search",
    role: "combobox",
    placeholder: "Play from your library or search catalog…",
    autocomplete: "off",
    spellcheck: "false",
    "aria-label": "Quick Play search",
    "aria-autocomplete": "list",
    "aria-controls": "quickplay-list",
    "aria-expanded": "true",
  });
  const list = h("div", { id: "quickplay-list", class: "qp-list", role: "listbox", "aria-label": "Quick Play matches" });
  const closeBtn = h("button", { class: "qp-esc", type: "button", onclick: () => dialog.close() }, "Esc");
  const head = h("div", { class: "qp-head" }, icon("search"), input, closeBtn);
  const foot = h("div", { class: "qp-foot" },
    h("div", { class: "qp-keys" },
      h("span", {}, h("kbd", {}, "Enter"), " Play ready / Open"),
      h("span", {}, h("kbd", {}, "Shift+Enter"), " Details"),
      h("span", {}, h("kbd", {}, "↑"), " ", h("kbd", {}, "↓"), " Move"),
    ),
    h("span", {}, "Quick Play"),
  );
  dialog.replaceChildren(head, list, foot);


  const playReady = (group, opener) => {
    // Bug #61: the show's Play episode as its page has it; not on disk (or not aired), its page decides.
    const pick = group.kind === "series" ? libraryTarget(group) : null;
    if (pick?.ahead || (pick?.at && !pick.file && group.title)) return collectionOpen(group, opener);
    const file = pick?.file || group.resume || group.files?.find((m) => m.season > 0) || group.files?.[0];
    if (!file?.media) return collectionOpen(group, opener);
    const known = group.title ? {
      title: group.title.title || group.name,
      subtitle: file.season ? epShort(file.season, file.episodes?.[0] ?? 1) : String(group.year || "").slice(0, 4),
      backdrop: group.title.backdrop || null,
      poster: group.title.poster || null,
      kind: group.kind,
      title_id: group.title.id,
    } : null;
    dialog.close();
    openPlayer(file.media, null, null, { known });
  };

  const openDetails = (entry) => {
    dialog.close();
    if (entry.type === "library") collectionOpen(entry.group, null);
    else if (entry.type === "catalog") openTitle(entry.item, null);
    else if (entry.type === "search") submitSearch(entry.q);
  };

  const activate = (entry, detailsOnly = false) => {
    if (!entry) return;
    if (detailsOnly) return openDetails(entry);
    if (entry.type === "library" && entry.group.files?.length) return playReady(entry.group, null);
    openDetails(entry);
  };

  const setActive = (idx) => {
    const rows = [...list.querySelectorAll(".qp-row")];
    if (!rows.length) { active = -1; input.removeAttribute("aria-activedescendant"); return; }
    active = (idx + rows.length) % rows.length;
    rows.forEach((r, i) => r.setAttribute("aria-selected", String(i === active)));
    if (rows[active]?.id) input.setAttribute("aria-activedescendant", rows[active].id);
    rows[active]?.scrollIntoView({ block: "nearest" });
  };

  const posterBox = (url, kind) => {
    const fb = () => icon(kind === "series" ? "tv" : "film");
    const box = h("span", { class: "qp-poster" });
    // Day 38 (docs/ARTWORK.md): a catalog poster through the NAS, never its own site.
    const safe = !url ? null : /^\/api\/media\/\d+\/poster/i.test(url) ? url
      : /^https?:\/\//i.test(url) ? `/api/entertainment/art?${new URLSearchParams({ u: url, w: 185 })}` : null;
    if (safe) {
      const img = h("img", { src: safe, alt: "", loading: "lazy" });
      img.addEventListener("error", () => box.replaceChildren(fb()), { once: true });
      box.append(img);
    } else box.append(fb());
    return box;
  };

  // failed: the library could not be asked (null items), said calmly, never a blank or a forever "Loading".
  const renderRows = (q, libMatches, catMatches, loadingCat, failed) => {
    entries = [];
    const nodes = [];
    if (libMatches.length) {
      nodes.push(h("div", { class: "qp-group" }, q ? "In your library · Instant Play" : "Ready in your library"));
      for (const group of libMatches.slice(0, 6)) {
        const idx = entries.length;
        const entry = { type: "library", group };
        entries.push(entry);
        const pick = group.kind === "series" ? libraryTarget(group) : null; // bug #61: the episode its page plays
        const file = pick?.file || group.resume || group.files?.[0];
        const resume = group.resume && group.resume.position > 0 && group.resume.duration > 0;
        const left = resume ? `${Math.max(1, Math.ceil((group.resume.duration - group.resume.position) / 60))}m left` : null;
        const ep = pick?.ahead ? null : pick?.at ? epShort(pick.at.season, pick.at.episode) : file?.season ? epShort(file.season, file.episodes?.[0] ?? 1) : null;
        const meta = [kindName(group.kind), String(group.year || "").slice(0, 4), ep, left || (resume ? fmtClock(group.resume.position) : null)].filter(Boolean).join(" · ");
        const rawPoster = group.title?.poster || (group.files?.[0]?.media?.has_poster ? `/api/media/${group.files[0].media.id}/poster` : null);
        const poster = posterBox(rawPoster, group.kind);
        const infoBtn = h("button", {
          class: "qp-info",
          type: "button",
          "aria-label": `Details for ${group.name}`,
          title: "Open details (Shift+Enter)",
          onclick: (e) => { e.stopPropagation(); openDetails(entry); },
        }, icon("info"));
        const row = h("div", {
          id: `qp-opt-${idx}`,
          class: "qp-row",
          role: "option",
          tabindex: "-1",
          "aria-selected": String(idx === 0),
          onclick: () => activate(entry, false),
          onpointerenter: () => setActive(idx),
        },
        poster,
        h("span", { class: "qp-body" }, h("span", { class: "qp-title" }, group.name), meta ? h("span", { class: "qp-meta" }, meta) : null),
        h("span", { class: "qp-badge" }, icon("play"), resume ? "Resume" : "Play"),
        infoBtn);
        nodes.push(row);
      }
    }

    const ownedKeys = new Set(libMatches.map((g) => g.title ? `${g.title.kind}/${g.title.id}` : ""));
    const filteredCat = catMatches.filter((it) => !ownedKeys.has(`${it.kind}/${it.id}`)).slice(0, 6);
    if (filteredCat.length) {
      nodes.push(h("div", { class: "qp-group" }, "Catalog"));
      for (const item of filteredCat) {
        const idx = entries.length;
        const entry = { type: "catalog", item };
        entries.push(entry);
        const meta = [item.kind === "series" ? "TV show" : "Movie", String(item.year || "").slice(0, 4), item.rating ? `${item.rating}` : null].filter(Boolean).join(" · ");
        const poster = posterBox(item.poster, item.kind);
        const row = h("div", {
          id: `qp-opt-${idx}`,
          class: "qp-row",
          role: "option",
          tabindex: "-1",
          "aria-selected": String(idx === 0),
          onclick: () => activate(entry, false),
          onpointerenter: () => setActive(idx),
        },
        poster,
        h("span", { class: "qp-body" }, h("span", { class: "qp-title" }, item.title), meta ? h("span", { class: "qp-meta" }, meta) : null),
        h("span", { class: "qp-badge is-catalog" }, "Open"));
        nodes.push(row);
      }
    } else if (q.length >= 2 && loadingCat) {
      nodes.push(h("div", { class: "qp-group" }, "Catalog · Searching…"));
    }

    if (q.length >= 2) {
      const idx = entries.length;
      const entry = { type: "search", q };
      entries.push(entry);
      nodes.push(h("div", {
        id: `qp-opt-${idx}`,
        class: "qp-row",
        role: "option",
        tabindex: "-1",
        "aria-selected": String(idx === 0),
        onclick: () => activate(entry, false),
        onpointerenter: () => setActive(idx),
      },
      h("span", { class: "qp-poster" }, icon("search")),
      h("span", { class: "qp-body" }, h("span", { class: "qp-title" }, `See all results for “${q}”`)),
      h("span", { class: "qp-badge is-catalog" }, "Search")));
    }

    if (failed) nodes.unshift(h("p", { class: "qp-empty" }, "Couldn’t reach your library just now. Try again in a moment."));
    else if (!nodes.length) nodes.push(h("p", { class: "qp-empty" }, q ? "No matches yet. Keep typing or press Enter to search." : "Nothing ready to play yet."));
    list.replaceChildren(...nodes);
    active = entries.length ? 0 : -1;
    if (active >= 0) input.setAttribute("aria-activedescendant", "qp-opt-0");
    else input.removeAttribute("aria-activedescendant");
  };

  // Resumable items first, then newest added.
  const ready = (items) => (items || []).filter((g) => g.files?.length)
    .sort((a, b) => (b.resume ? 1 : 0) - (a.resume ? 1 : 0) || (b.mtime || 0) - (a.mtime || 0));
  // null when the library couldn't be asked; only an answer is kept.
  const loadLibraryPool = async () => {
    if (libCache?.user === state.username && Date.now() - libCache.at < 30000) return libCache.items;
    const data = await cachedApi("/api/library?page_size=48", 30000).catch(() => null);
    if (!data?.items) return null;
    libCache = { user: state.username, at: Date.now(), items: ready(data.items) };
    return libCache.items;
  };
  // Day 37 audit: a typed name searches the whole library on the server (docs/UI.md C1), not the newest 48.
  const searchLibrary = async (q, signal) => {
    const data = await cachedApi(`/api/library?${new URLSearchParams({ q, page_size: 48, typing: 1 })}`, 30000, { signal }).catch(() => null);
    return data?.items ? ready(data.items) : null;
  };
  const hold = () => {
    busy = true;
    active = -1;
    input.removeAttribute("aria-activedescendant");
    const rows = list.querySelectorAll(".qp-row");
    rows.forEach((r) => r.setAttribute("aria-selected", "false"));
    if (!rows.length) list.replaceChildren(h("p", { class: "qp-empty" }, "Searching your library…"));
  };

  // Round 2 (M1, M2): the library and the catalog are asked together; nothing is drawn before the library answers,
  // so a catalog "Open" never stands in for an owned film, and a queued Enter acts on this search's own first row.
  const run = async () => {
    const mySeq = ++seq;
    const q = input.value.trim();
    ctrl?.abort();
    ctrl = new AbortController();
    const signal = ctrl.signal;
    let lib, cat = q.length < 2 ? [] : null;
    const draw = () => {
      if (mySeq !== seq || !dialog.open || lib === undefined) return;
      renderRows(q, (lib || []).filter((g) => q || (!g.adult && !g.title?.adult)), cat || [], !cat, !lib);
      busy = false;
      const go = queued;
      queued = null;
      if (go) activate(entries[0], go === "shift");
    };
    (q ? searchLibrary(q, signal) : loadLibraryPool()).then((found) => { lib = found; draw(); });
    if (cat) return;
    // Fast local suggest first, then full catalog search in parallel.
    const [sug, mov, ser] = await Promise.all([
      cachedApi(`/api/entertainment/suggest?${new URLSearchParams({ q })}`, 30000, { signal }).catch(() => null),
      cachedApi(`/api/entertainment/catalog?${new URLSearchParams({ kind: "movie", q, genre: "", skip: "0", sort: "default", suggest: "1" })}`, 300000, { signal }).catch(() => null),
      cachedApi(`/api/entertainment/catalog?${new URLSearchParams({ kind: "series", q, genre: "", skip: "0", sort: "default", suggest: "1" })}`, 300000, { signal }).catch(() => null),
    ]);
    const seen = new Set();
    cat = [];
    for (const item of [...(sug?.movie || []), ...(sug?.series || []), ...(mov?.items || []), ...(ser?.items || [])]) {
      const k = `${item.kind}/${item.id}`;
      if (!seen.has(k)) { seen.add(k); cat.push(item); }
    }
    draw();
  };

  input.addEventListener("input", () => {
    clearTimeout(timer);
    hold();
    timer = setTimeout(run, 120);
  });
  dialog.onkeydown = (e) => {
    if (e.key === "Escape") { e.preventDefault(); dialog.close(); return; }
    if (e.key === "ArrowDown") { e.preventDefault(); setActive(active + 1); }
    else if (e.key === "ArrowUp") { e.preventDefault(); setActive(active - 1); }
    else if (e.key === "Enter" && busy) { e.preventDefault(); queued = e.shiftKey ? "shift" : "enter"; }
    else if (e.key === "Enter" && active >= 0 && entries[active]) {
      e.preventDefault();
      activate(entries[active], e.shiftKey);
    }
  };
  dialog.onclick = (e) => { if (e.target === dialog) dialog.close(); };
  // "close" fires a task after close(): a quick Escape then "/" reopens first, and that late event must not
  // empty the new palette. One handler per opening (onclose), and only while the dialog is really closed.
  dialog.onclose = () => {
    if (dialog.open) return;
    clearTimeout(timer);
    ctrl?.abort();
    list.replaceChildren();
    input.value = "";
  };

  dialog.showModal();
  input.focus();
  hold();
  run();
}
