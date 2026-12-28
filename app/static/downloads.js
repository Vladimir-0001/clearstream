// Downloads' rows, their Play/Pause/Delete, removal notes and the magnet form (day 47 lean, docs/FRONTEND-PERFORMANCE.md
// "Day 47: lazy Downloads"). app.js's updateDownloads imports this file beside the list's first read: app code never
// imports it on a start, Home or the player (a fresh worker install fetches it once, as every versioned file). The code
// is app.js's as it was; app.js's helpers come with the call, once per page.
let h, $, $$, api, state, icon, toast, plural, setText, setAttr, artSrc, fmtBytes, fmtSpeed, timeLeft, openTitle,
  openPlayer, pressing, removedDismissed, loadDownloads, spaceButton;
const STATE_LABEL = {
  downloading: "Downloading",
  forcedDL: "Downloading",
  metaDL: "Getting file details",
  forcedMetaDL: "Getting file details",
  stalledDL: "Waiting for sources",
  queuedDL: "Waiting its turn", // day 22 (day 21 Remaining): queued behind other downloads
  checkingDL: "Checking",
  allocating: "Preparing disk space",
  uploading: "Seeding",
  forcedUP: "Seeding",
  stalledUP: "Seeding (idle)",
  queuedUP: "Queued (seed)",
  checkingUP: "Checking",
  pausedDL: "Paused",
  pausedUP: "Completed",
  stoppedDL: "Paused",
  stoppedUP: "Completed",
  error: "Error",
  missingFiles: "Missing files",
  moving: "Moving",
  checkingResumeData: "Checking",
};
// Day 21 (PT-71, docs/SECURITY.md "Day 21: PT-71"): the viewer's own magnets the server removed in the last 24 h because
// they never found their details (`removed`: title, removed_at, the server's words; never a hash). One quiet line each
// under the list, with Find another copy and a dismiss. A dismiss lasts this visit only (nothing is stored, so nothing
// outlives a sign-out); the server stops listing it after a day. Drawn only when what it says changes (the 3 s poll).
const showRemoved = (list, removed) => {
  const key = (r) => `${r.removed_at}\n${r.title}`;
  const shown = removed.filter((r) => !removedDismissed.has(key(r)));
  const said = shown.map(key).join("\n");
  let box = list._removed;
  if (box && box.getAttribute("data-said") === said) return;
  if (!box) {
    box = list._removed = h("ul", { class: "downloads-removed", "aria-label": "Removed downloads" });
    list.parentElement?.insertBefore(box, list); // day 22 (U22-6): above the list; under it, it read as Finished
  }
  box.setAttribute("data-said", said);
  box.hidden = !shown.length;
  box.replaceChildren(...shown.map((r) => {
    const dismiss = h("button", { class: "icon-btn", type: "button", "aria-label": `Dismiss the note about ${r.title || "a download"}`, title: "Dismiss" }, icon("x"));
    dismiss.addEventListener("click", () => {
      removedDismissed.add(key(r));
      const next = dismiss.closest("li")?.nextElementSibling?.querySelector("button");
      showRemoved(list, removed);
      next?.focus();
    });
    // Day 21 review fix 5: a magnet that never had a name comes as the server's placeholder (torrents.py, "A download"):
    // nothing to search for, so no Find another copy (it searched for "A download").
    const named = !!r.title && r.title !== "A download";
    const q = named ? r.title.replace(/\s*\((?:19|20)\d\d\)$|\s·.*$/, "") : "";
    return h("li", { class: "removed-row" }, h("p", {}, h("strong", {}, r.title || "A download"), `: ${r.message}`),
      named ? h("a", { class: "btn btn-quiet btn-sm", href: `#/search?q=${encodeURIComponent(q)}` }, "Find another copy") : null, dismiss);
  }));
};
// Rows are keyed by hash and updated in place, and only a row that is out of place moves, so keyboard and
// VoiceOver focus survive the poll (round-2 audit: replaceChildren re-inserted every row every 3 s). Active
// downloads come first; with both kinds present each gets a heading (Not finished, Finished: round 12, "4 paused" sat
// over "Active 4").
function renderTorrents(list, torrents) {
  const existing = new Map($$(".torrent[data-hash]", list).map((el) => [el.dataset.hash, el]));
  const headings = new Map($$(".torrent-section", list).map((el) => [el.dataset.section, el]));
  const active = torrents.filter((t) => t.progress < 1), finished = torrents.filter((t) => t.progress >= 1);
  const heading = (key, label, count) => {
    const el = headings.get(key) ?? h("li", { class: "torrent-section", dataset: { section: key } }, h("h2", {}, label, " ", h("span", { class: "torrent-section-count" })));
    setText($(".torrent-section-count", el), String(count));
    return el;
  };
  const row = (t) => {
    const el = existing.get(t.hash) ?? buildTorrentRow(t.hash);
    updateTorrentRow(el, t);
    return el;
  };
  // Round 13 (docs/DOWNLOADS.md "Round 13: one row per title"): copies of one title (the server's `group`: a film
  // grabbed twice, a season's episodes) are one row, its name and count, opening onto each copy's own row (its
  // progress and actions as before, still keyed by hash, so focus survives the poll).
  const groups = new Map($$(".torrent-group[data-group]", list).map((el) => [el.dataset.group, el]));
  const lay = (section, items) => {
    const by = new Map();
    for (const t of items) {
      const k = `${section}:${t.group || t.hash}`;
      by.set(k, [...(by.get(k) ?? []), t]);
    }
    return [...by].map(([k, ts]) => {
      if (ts.length < 2) return row(ts[0]);
      const el = groups.get(k) ?? h("li", { class: "torrent-group", dataset: { group: k } },
        h("details", {}, h("summary", {},
          h("span", { class: "torrent-thumb torrent-group-thumb", "aria-hidden": "true" }, icon("tv")),
          h("strong", {}),
          h("span", { class: "torrent-group-count" }),
          h("span", { class: "torrent-group-chevron", "aria-hidden": "true" }, icon("chevron-right"))),
        h("ul", { class: "torrent-list" })));
      setText($("strong", el), ts[0].group);
      setText($(".torrent-group-count", el), String(ts.length));
      const gPoster = ts.find((x) => x.poster)?.poster || "";
      const gThumb = $(".torrent-group-thumb", el);
      if (gThumb && gThumb.dataset.src !== gPoster) {
        gThumb.dataset.src = gPoster;
        if (gPoster) {
          const img = h("img", { src: artSrc(gPoster), alt: "", loading: "lazy", decoding: "async" });
          img.addEventListener("error", () => gThumb.replaceChildren(icon("tv")), { once: true });
          gThumb.replaceChildren(img);
        } else gThumb.replaceChildren(icon("tv"));
      }
      $("summary", el).setAttribute("aria-label", `${ts[0].group}, ${plural(ts.length, "download")}`);
      const inner = $("ul", el), rows = ts.map(row);
      for (const c of [...inner.children]) if (!rows.includes(c)) c.remove();
      rows.forEach((r, i) => { if (inner.children[i] !== r) inner.insertBefore(r, inner.children[i] ?? null); });
      return el;
    });
  };
  const split = active.length && finished.length;
  const wanted = [
    ...(split ? [heading("active", "Not finished", active.length)] : []), ...lay("active", active),
    ...(split ? [heading("finished", "Finished", finished.length)] : []), ...lay("finished", finished),
  ];
  const keep = new Set(wanted);
  for (const el of [...list.children]) if (!keep.has(el)) el.remove(); // skeletons, the empty state, gone rows
  wanted.forEach((el, i) => {
    if (list.children[i] !== el) list.insertBefore(el, list.children[i] ?? null);
  });
}
function buildTorrentRow(hash) {
  const row = h(
    "li",
    { class: "torrent", dataset: { hash } },
    h(
      "div",
      { class: "torrent-head" },
      h("span", { class: "torrent-thumb", "aria-hidden": "true" }, icon("film")),
      h("div", { class: "torrent-title" }, h("h3", { class: "torrent-name" }), h("p", { class: "torrent-release", hidden: true })),
      h(
        "div",
        { class: "torrent-actions" },
        // updateTorrentRow, which always follows, decides which of these show.
        h("button", { class: "btn btn-primary btn-sm", type: "button", dataset: { act: "play" } }, icon("play"), h("span", {}, "Play")),
        h("a", { class: "btn btn-secondary btn-sm", dataset: { act: "library" } }, "Open"),
        h("button", { class: "icon-btn", type: "button", dataset: { act: "toggle" } }),
        // Seeding is an admin detail: it lives in "⋯", not as a text button that crushed the title on a phone.
        h("div", { class: "torrent-more" },
          h("button", { class: "icon-btn", type: "button", dataset: { act: "more" }, "aria-haspopup": "menu", "aria-expanded": "false" }, icon("more")),
          h("div", { class: "torrent-menu", role: "menu", hidden: true },
            h("button", { type: "button", role: "menuitem", dataset: { act: "seed" } }))),
        h("button", { class: "icon-btn", type: "button", dataset: { act: "delete" } }, icon("trash")),
      ),
    ),
    h(
      "div",
      {
        class: "progress",
        role: "progressbar",
        "aria-valuemin": "0",
        "aria-valuemax": "100",
      },
      h("div", { class: "progress-fill" }),
    ),
    // Fixed slots, filled in place by updateTorrentRow (rebuilding them each poll lost focus and VoiceOver's place).
    h("div", { class: "torrent-meta" },
      h("span", { class: "status-chip" }), h("span", { class: "torrent-size" }), h("span", { class: "torrent-speed" }),
      h("span", { class: "torrent-stats" }), h("span", { class: "added-by" }, icon("user"), h("span", { class: "added-by-name" }))),
    // Day 30: one plain sentence and one thing to do (PRODUCT.md); removing it stays the row's own trash icon.
    h("div", { class: "torrent-stuck", hidden: true },
      h("p", {}, "Waiting for a source."), // the desk's review of #357: a member's magnet is removed at 30 min, so no "we'll keep trying"
      h("div", { class: "torrent-stuck-actions" },
        h("a", { class: "btn btn-secondary btn-sm", dataset: { act: "another" } }, "Find another copy"))),
  );
  const more = $(".torrent-more", row), menu = $(".torrent-menu", row), opener = $("[data-act=more]", row);
  const closeMenu = (refocus) => {
    if (menu.hidden) return;
    menu.hidden = true;
    opener.setAttribute("aria-expanded", "false");
    if (refocus) opener.focus();
  };
  more.addEventListener("focusout", (e) => { if (!more.contains(e.relatedTarget)) closeMenu(false); });
  more.addEventListener("keydown", (e) => { if (e.key === "Escape" && !menu.hidden) { e.stopPropagation(); closeMenu(true); } });
  row.addEventListener("click", (e) => {
    const act = e.target.closest("[data-act]")?.dataset.act;
    if (act === "more") {
      menu.hidden = !menu.hidden;
      opener.setAttribute("aria-expanded", String(!menu.hidden));
      if (!menu.hidden) menu.firstElementChild.focus();
    }
    if (act === "toggle") togglePause(row);
    if (act === "seed") { closeMenu(true); togglePause(row); }
    if (act === "delete") confirmDelete(row);
    if (act === "play") playDownload(row, e.target.closest("[data-act]"));
    if (act === "page" && row.titlePage) openTitle(row.titlePage, e.target.closest("[data-act]"));
  });
  return row;
}

// Members see what they care about: the title, how far along it is, and Play once it's in the library.
// Release names, seeds, peers, ratio and seeding controls are admin details (live audit 2026-11-17). Day 30 (DOWNLOADS.md
// "Day 30: Downloads in family words"): the administrator's too only behind Advanced, off by default; account names also.
function updateTorrentRow(row, t) {
  const adv = state.admin && state.advanced, done = t.progress >= 1;
  const name = t.title || t.name;
  // Pause, resume and remove are for whoever added it, and the admin: the server says which (may_manage).
  const manage = !!t.can_manage;
  row.dataset.paused = String(t.paused);
  row.dataset.done = String(done);
  row.dataset.name = name;
  row.dataset.manage = String(manage);
  // Bugfinder #322 (DOWNLOADS.md "Day 51: Play in the row"): an unfinished copy whose opening is here plays, as the
  // show sheet's row does: the server's `ready_id` is the sheet's own readiness (partial.stream_option), never a guess.
  const ready = !done && t.ready_id != null && !state.bad?.has(t.ready_id);
  row.dataset.media = (done ? t.media_id : ready ? t.ready_id : t.media_id) ?? "";
  const pct = Math.round(t.progress * 1000) / 10;
  const isErr = t.state === "error" || t.state === "missingFiles";
  // Stuck (server is_stuck: nobody sharing it, 3 min after adding, or 30 min since a part-downloaded one last moved):
  // the server's `t.label` says "Not available" instead of "Waiting for sources". Day 26: `t.label` is the server's
  // words for a row whose state would mislead, as "Ready to play" for a ready-ahead opening (nobody pressed pause).
  const stuck = !!t.stuck && !done;
  // Day 22 (U22-6): nothing arriving is the chip's one state ("Waiting for sources", or "Getting file details"), never
  // "Downloading" beside "Waiting for sources" at 0 B/s, and the speed slot doesn't say it again.
  const idle = !done && !t.paused && !stuck && timeLeft(t) === "Waiting for sources";
  // Day 30: a finished row's words are the server's label ("Ready to play", "Adding to your library").
  const label = t.label ?? (idle && /^(downloading|forcedDL)$/.test(t.state) ? "Waiting for sources" : STATE_LABEL[t.state] ?? t.state);
  const tone = isErr ? "error" : done ? "done" : t.paused || stuck ? "paused" : "active";
  // The name opens its title's page (#322) when the server names one (`t.page`); otherwise it stays plain text.
  const nameEl = $(".torrent-name", row), linked = t.page ? "1" : "";
  row.titlePage = t.page || null;
  if (nameEl.dataset.linked !== linked) {
    nameEl.dataset.linked = linked;
    nameEl.replaceChildren();
    if (t.page) nameEl.append(h("button", { class: "torrent-link", type: "button", dataset: { act: "page" } }));
  }
  setText(t.page ? nameEl.firstElementChild : nameEl, name);
  const thumb = $(".torrent-thumb", row), posterUrl = t.poster || "";
  if (thumb && thumb.dataset.src !== posterUrl) {
    thumb.dataset.src = posterUrl;
    const fb = () => icon(t.files > 1 ? "tv" : "film");
    if (posterUrl) {
      const img = h("img", { src: artSrc(posterUrl), alt: "", loading: "lazy", decoding: "async" });
      img.addEventListener("error", () => thumb.replaceChildren(fb()), { once: true });
      thumb.replaceChildren(img);
    } else thumb.replaceChildren(fb());
  }
  const release = $(".torrent-release", row);
  release.hidden = !adv || name === t.name;
  setText(release, t.name);
  const chip = $(".status-chip", row);
  setText(chip, label);
  if (chip.className !== `status-chip is-${tone}`) chip.className = `status-chip is-${tone}`;
  // Before file details arrive the size is 0: "0% of 0 B" says nothing, so the size waits for them. Day 20 (U20-7):
  // bytes are the administrator's (disk space); a member reads how far, "27%", and nothing once it is in the library.
  const size = $(".torrent-size", row);
  size.hidden = !t.size || (done && !adv);
  setText(size, adv ? (done ? fmtBytes(t.size) : `${pct}% of ${fmtBytes(t.size)}`) : `${Math.floor(t.progress * 100)}% saved`);
  const speed = $(".torrent-speed", row), speedText = !done && !t.paused && !stuck ? [t.dlspeed ? fmtSpeed(t.dlspeed) : null, idle ? null : timeLeft(t)].filter(Boolean).join(" · ") : "";
  speed.hidden = !speedText;
  setText(speed, speedText);
  // Admin swarm numbers: while downloading, and while seeding; a finished row that isn't seeding just says so.
  const stats = $(".torrent-stats", row), seedState = done ? SEED_LABEL[t.state] : null;
  const statsText = !adv ? "" : done && seedState !== "Seeding" && seedState !== "Seeding (idle)" && seedState !== "Queued to seed" ? seedState ?? ""
    : [seedState, `${t.num_seeds} seeds · ${t.num_leechs} peers`, done ? `ratio ${t.ratio}` : null].filter(Boolean).join(" · ");
  stats.hidden = !statsText;
  setText(stats, statsText);
  const owner = $(".added-by", row);
  const by = t.added_by === "you" ? "Added by you" : adv && t.added_by;
  owner.hidden = !by;
  setText($(".added-by-name", row), by || "");
  const bar = $(".progress", row);
  setAttr(bar, "aria-valuenow", String(pct));
  setAttr(bar, "aria-label", `${name}: ${pct}%`);
  if (bar.className !== `progress is-${tone}`) bar.className = `progress is-${tone}`;
  bar.firstElementChild.style.width = `${pct}%`;
  const help = $(".torrent-stuck", row);
  help.hidden = !stuck;
  const another = $("[data-act=another]", row);
  another.onclick = t.retry ? () => { openTitle(t.retry, another, false, t.retry); return false; } : null;
  another.href = `#/search?q=${encodeURIComponent(name.replace(/\s*\((?:19|20)\d\d\)$|\s·.*$/, ""))}`;
  // Finished: Play the file, or open a pack in the Library; unfinished: Play once its opening is here (#322). Never a
  // "resume" arrow that only means seeding.
  const play = $("[data-act=play]", row), library = $("[data-act=library]", row);
  play.hidden = !((done && t.media_id) || ready);
  setAttr(play, "aria-label", `Play ${name}`);
  library.hidden = !(done && t.files > 1);
  library.href = `#/library?q=${encodeURIComponent(t.title || t.name)}`;
  // Pause/resume while downloading. A finished download only uploads: that choice is the admin's, in "⋯".
  const toggle = $("[data-act=toggle]", row);
  toggle.hidden = !manage || done;
  const look = String(t.paused);
  if (toggle.dataset.look !== look) {
    toggle.dataset.look = look;
    toggle.replaceChildren(icon(t.paused ? "play" : "pause"));
  }
  setAttr(toggle, "aria-label", `${t.paused ? "Resume" : "Pause"} ${name}`);
  const more = $("[data-act=more]", row);
  more.hidden = !(manage && done && adv);
  setAttr(more, "aria-label", `More for ${name}`);
  setText($("[data-act=seed]", row), t.paused ? "Resume seeding" : "Stop seeding");
  const remove = $("[data-act=delete]", row);
  remove.hidden = !manage;
  setAttr(remove, "aria-label", `Remove ${name}`);
  // On a phone the actions take their own row under the title; an empty one would leave a gap.
  $(".torrent-actions", row).hidden = play.hidden && library.hidden && toggle.hidden && more.hidden && remove.hidden;
  // Day 20 (U20-7): icons only (pause, remove) stay beside the title on a phone; their own row left the card half empty.
  // #322: a running row's Play takes the actions' own line under the title ("wrap"); the finished rows' status-line
  // layout ("false") squeezed its longer status into a narrow column.
  row.dataset.iconActions = play.hidden && library.hidden ? "true" : done ? "false" : "wrap";
}
// Admin detail for a finished download: whether it is still uploading to others.
const SEED_LABEL = {
  uploading: "Seeding",
  forcedUP: "Seeding",
  stalledUP: "Seeding (idle)",
  queuedUP: "Queued to seed",
  pausedUP: "Not seeding",
  stoppedUP: "Not seeding",
};

function playDownload(row, btn) {
  pressing(btn, async () => {
    try {
      // #322: a paused unfinished copy resumes first, as the sheet's Play does (pressPlay's resume), so the rest arrives
      // while it plays. Anyone may resume an unfinished one (POST /resume), a copy the viewer only joined too (#1194 r1).
      if (row.dataset.done !== "true" && row.dataset.paused === "true")
        await api(`/api/torrents/${row.dataset.hash}/resume`, { method: "POST" }).catch(() => {});
      openPlayer(await api(`/api/media/${row.dataset.media}`), btn);
    } catch (ex) {
      toast(ex.message, "error");
    }
  });
}

async function togglePause(row) {
  const paused = row.dataset.paused === "true", seeding = row.dataset.done === "true";
  try {
    await api(
      `/api/torrents/${row.dataset.hash}/${paused ? "resume" : "pause"}`,
      { method: "POST" },
    );
    toast(seeding ? (paused ? "Seeding resumed." : "Seeding stopped.") : paused ? "Resumed." : "Paused.");
    loadDownloads(false);
  } catch (ex) {
    toast(ex.message, "error");
  }
}

function confirmDelete(row) {
  const dlg = $("#confirm-dialog");
  dlg._opener = $("[data-act=delete]", row);
  $("#confirm-text").textContent =
    `“${row.dataset.name}” will be removed from the download client.`;
  $("#confirm-files").checked = false;
  // A finished download's files are the shared library's: only the administrator may delete them.
  $("#confirm-files").closest("label").hidden = !state.admin && row.dataset.done === "true";
  dlg.returnValue = "";
  dlg.showModal();
  dlg.addEventListener(
    "close",
    async () => {
      if (dlg.returnValue !== "ok") return;
      const files = $("#confirm-files").checked;
      try {
        await api(`/api/torrents/${row.dataset.hash}?delete_files=${files}`, {
          method: "DELETE",
        });
        toast(files ? "Removed with files." : "Removed (files kept).");
        loadDownloads(false);
      } catch (ex) {
        toast(ex.message, "error");
      }
    },
    { once: true },
  );
}
async function addTorrent(e) {
  e.preventDefault();
  const err = $("#add-error");
  err.textContent = "";
  const magnet = $("#add-magnet").value.trim();
  const file = $("#add-file").files[0];
  const attest = $("#add-attest").checked;
  if (!magnet && !file) {
    err.textContent = "Paste a magnet link or choose a .torrent file.";
    return;
  }
  if (magnet && file) {
    err.textContent = "Add either a magnet link or a file, not both.";
    return;
  }
  if (!attest) {
    err.textContent =
      "Confirm you have the right to download this first.";
    $("#add-attest").focus();
    return;
  }
  if (file?.size > 2 * 1024 * 1024) {
    err.textContent = "That file is larger than 2 MB.";
    return;
  }
  const btn = $("button[type=submit]", e.target);
  btn.disabled = true;
  try {
    let res;
    if (magnet)
      res = await api("/api/torrents/magnet", {
        method: "POST",
        json: { magnet, attest_rights: true },
      });
    else {
      const fd = new FormData();
      fd.append("file", file);
      fd.append("attest_rights", "true");
      res = await api("/api/torrents/file", { method: "POST", form: fd });
    }
    // joined: it was already here (someone's download, or a library file's), so nothing new was added.
    toast(res.joined ? `${res.name ? `“${res.name}”` : "That torrent"} is already here.`
      : `Added ${res.name ? `“${res.name}”` : "torrent"}.`);
    e.target.reset();
    loadDownloads(false);
  } catch (ex) {
    err.replaceChildren(ex.message, " ", spaceButton?.(ex) ?? "");
  } finally {
    btn.disabled = false;
  }
}

export default function downloads(helpers) {
  ({ h, $, $$, api, state, icon, toast, plural, setText, setAttr, artSrc, fmtBytes, fmtSpeed, timeLeft, openTitle,
    openPlayer, pressing, removedDismissed, loadDownloads, spaceButton } = helpers);
  $("#add-form").addEventListener("submit", addTorrent);
  return { showRemoved, renderTorrents };
}
