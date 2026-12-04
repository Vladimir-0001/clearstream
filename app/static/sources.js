// Lean, day 31 (docs/FRONTEND-PERFORMANCE.md "Day 31: pay back and settle"): the administrator's Connections page
// (sources, catalogs and a source search), moved from app.js as it was: only the administrator opens it, so a start
// doesn't download it (as accounts.js). app.js's helpers it uses come with the call; its buttons and forms are wired
// on its first open. The file pickers' "Choose file" dress stays in app.js (Downloads' torrent file uses it too).
let api, emptyState, formDialog, h, healthStatus, icon, plural, renderReleaseResults, report, skeletonRows, sourceHealthText, state, timeEl, toast, $, $$, wired = false;
export default function sources(app) {
  ({ api, emptyState, formDialog, h, healthStatus, icon, plural, renderReleaseResults, report, skeletonRows, sourceHealthText, state, timeEl, toast, $, $$ } = app);
  if (!wired) {
    wired = true;
    wire();
  }
  showCatalogs().catch((ex) => report($("#catalog-sources"), "Couldn’t load connections", ex.message, showCatalogs));
  loadProviders();
  adultSwitch();
}
// docs/FAMILY-SAFE.md: "Show adult results", off unless the administrator turns it on; members never see them.
async function adultSwitch() {
  const d = await api("/api/admin/family").catch(() => null);
  if (!d) return;
  const box = h("input", { type: "checkbox", checked: d.show_adult, onchange: () => api("/api/admin/family", { method: "PUT", json: { show_adult: box.checked } }).catch((ex) => { box.checked = !box.checked; toast(ex.message, "error"); }) });
  $("#adult-switch")?.remove();
  $("#source-search-form").before(h("div", { id: "adult-switch" }, h("label", { class: "check" }, box, h("span", {}, "Show adult results")), h("p", { class: "muted small" }, d.words)));
}
function wire() {
  // Connections are setup, not the home screen.
  $("#catalog-mode").addEventListener("change", () => {
    const list = $("#catalog-mode").value === "list";
    $("#index-fields").hidden = list;
    $("#list-fields").hidden = !list;
  });
  $("#catalog-refresh").addEventListener("click", () =>
    showCatalogs().catch((ex) => {
      $("#catalog-error").textContent = ex.message;
    }),
  );
  $("#catalog-file").addEventListener("change", async (e) => {
    const file = e.target.files[0];
    if (!file) return;
    if (file.size > 4 * 1024 * 1024) {
      $("#catalog-error").textContent = "Choose a text file smaller than 4 MB.";
      return;
    }
    try {
      $("#catalog-list").value = await file.text();
    } catch {
      $("#catalog-error").textContent = "Couldn’t read that file.";
    }
  });
  $("#catalog-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const button = $("button[type=submit]", e.target);
    button.disabled = true;
    button.textContent = "Connecting…";
    $("#catalog-error").textContent = "";
    try {
      const list = $("#catalog-mode").value === "list",
        url = list ? "" : $("#catalog-url").value.trim(),
        magnets = list
          ? $("#catalog-list")
              .value.split(/\r?\n/)
              .map((v) => v.trim())
              .filter(Boolean)
          : [];
      // The rules are stated next to each field; say which one isn't met instead of a browser bubble.
      const problem = (field, text) => { $(field).focus(); return new Error(text); };
      if (!$("#catalog-name").value.trim()) throw problem("#catalog-name", "Give the source a name.");
      if (!list && !url) throw problem("#catalog-url", "Enter the indexer’s feed address.");
      if (!list && !/^https?:\/\/[^\s/?#]+[^\s?#]*$/i.test(url))
        throw problem("#catalog-url", "Enter the feed address as http://… or https://…, without anything after “?”.");
      if (list && !magnets.length) throw problem("#catalog-list", "Paste magnet links or import a text file.");
      await api("/api/catalogs", {
        method: "PUT",
        json: {
          id:
            "catalog_" +
              Date.now().toString(36) +
              Math.random().toString(36).slice(2),
          name: $("#catalog-name").value.trim(),
          url,
          api_key: $("#catalog-key").value,
          magnets,
        },
      });
      e.target.reset();
      $("#index-fields").hidden = false;
      $("#list-fields").hidden = true;
      await showCatalogs();
      await loadProviders();
      toast("Source connected. Find releases from any movie or show.");
    } catch (ex) {
      $("#catalog-error").textContent = ex.message;
    } finally {
      button.disabled = false;
      button.textContent = "Connect source";
    }
  });
  // Day 32 (docs/SOURCES.md): Test the indexer before connecting it (one small search on the server, nothing saved).
  const said = h("p", { class: "hint", role: "status" });
  $("#index-fields").append(h("div", { class: "field" }, h("button", { class: "btn btn-secondary btn-sm", type: "button", onclick: async () => {
    said.textContent = "Testing…";
    try { said.textContent = (await api("/api/catalogs/test", { method: "POST", json: { url: $("#catalog-url").value.trim(), api_key: $("#catalog-key").value } })).words; } catch (ex) { said.textContent = ex.message; }
  } }, "Test"), said));
  $("#source-search-form").addEventListener("submit", (e) => {
    e.preventDefault();
    state.sourcePage = 1;
    searchSources();
  });
  $("#source-prev").addEventListener("click", () => {
    state.sourcePage--;
    searchSources();
  });
  $("#source-next").addEventListener("click", () => {
    state.sourcePage++;
    searchSources();
  });

}
async function loadProviders() {
  try {
    const rows = await api("/api/providers"),
      select = $("#filter-provider");
    select.replaceChildren(
      h("option", { value: "all" }, "All sources"),
      ...rows
        .filter((p) => p.enabled)
        .map((p) => h("option", { value: p.id }, p.name)),
    );
  } catch {
    /* Search reports connection errors. */
  }
}
async function showCatalogs() {
  const root = $("#catalog-sources");
  if (!root.children.length) skeletonRows(root, 2);
  const rows = await api("/api/catalogs");
  root.setAttribute("aria-busy", "false");
  root.replaceChildren();
  if (!rows.length) {
    emptyState(root, {
      icon: "plug",
      title: "No sources yet",
      text: "Add an indexer (Jackett or Prowlarr) or a magnet list to find releases from any title.",
    });
    return;
  }
  // Day 32: the bundled public-domain sources first, each kept or turned off with one click (PUT /api/sources/public).
  rows.sort((a, b) => !!b.public - !!a.public).forEach((c) => {
    if (c.public) return root.append(h("div", { class: "source" }, h("span", { class: "source-icon" }, icon("film")),
      h("div", { class: "source-text" }, h("h3", {}, c.name), h("p", { class: "source-status" }, h("span", { class: `status-dot ${c.on ? "is-ok" : ""}` }),
        h("span", {}, `Public domain · ${c.on ? "on" : "off"} · ${c.words}`))),
      h("button", { class: `btn btn-sm ${c.on ? "btn-quiet" : "btn-primary"}`, type: "button", onclick: async () => {
        try { await api(`/api/sources/public/${encodeURIComponent(c.id)}`, { method: "PUT", json: { on: !c.on } }); await showCatalogs(); await loadProviders(); } catch (ex) { toast(ex.message, "error"); }
      } }, c.on ? "Turn off" : "Keep this source")));
    // The local index (docs/LOCAL-INDEX.md) is set by CLEARSTREAM_LOCAL_INDEX_URL: shown with its health, never removed here.
    const remove = c.local ? null : h(
      "button",
      {
        class: "btn btn-quiet btn-sm",
        type: "button",
        "aria-label": `Remove ${c.name}`,
      },
      "Remove",
    );
    // The API key isn't sent back, so a removal can't be undone: confirm instead.
    remove?.addEventListener("click", () => formDialog({
      title: `Remove ${c.name}?`,
      text: "Titles stop finding releases from this source. Downloads and files already on the NAS stay.",
      action: "Remove",
      busy: "Removing…",
      danger: true,
      submit: async () => {
        await api(`/api/catalogs/${encodeURIComponent(c.id)}`, { method: "DELETE" });
        toast(`Removed ${c.name}. Your files are unchanged.`);
        await showCatalogs().catch(() => {});
        await loadProviders();
      },
    }));
    // Health is the outcome of the source's last real searches; nothing is probed just to fill this in. The
    // header badge reads the same model (provider health() on the server) and says "not answering" alike.
    const health = c.health ?? {};
    const failing = health.failing ?? [];
    const status = !c.url ? `${plural(c.items, "link")}` : sourceHealthText(health);
    const tone = { ok: failing.length || health.slow?.length ? "is-warn" : "is-ok", slow: "is-warn", failing: "is-warn", down: "is-bad" }[healthStatus(health)] ?? "";
    root.append(
      h(
        "div",
        { class: "source" },
        h("span", { class: "source-icon" }, icon(c.url ? "server" : "plug")),
        h(
          "div",
          { class: "source-text" },
          h("h3", {}, c.name),
          h(
            "p",
            { class: "source-status" },
            h("span", { class: `status-dot ${tone}` }),
            h("span", {}, `${c.local ? "Local index, asked first" : c.url ? "Indexer" : "Magnet list"} · ${status}`,
              c.url && health.checked_at ? [" · ", timeEl(health.checked_at)] : null,
              c.words ? ` · ${c.words}` : c.local && ["slow", "failing", "down"].includes(healthStatus(health))
                ? ` · lookups don’t wait more than ${c.budget_seconds ?? 2} s for it, then use your other sources` : null),
          ),
        ),
        remove,
      ),
    );
  });
}
async function searchSources() {
  const box = $("#source-results"),
    seq = ++state.sourceSeq;
  skeletonRows(box, 4);
  $("#source-pager").hidden = true;
  try {
    const url = `/api/search?${new URLSearchParams({ q: $("#source-q").value.trim(), provider: $("#filter-provider").value, page: String(state.sourcePage), page_size: "24" })}`;
    const data = await api(url);
    if (seq !== state.sourceSeq) return;
    renderReleaseResults(box, data, url, () => seq === state.sourceSeq);
    $("#source-pager").hidden = state.sourcePage === 1 && !data.has_more;
    $("#source-prev").disabled = state.sourcePage === 1;
    $("#source-next").disabled = !data.has_more;
    $("#source-page").textContent = `Page ${state.sourcePage}`;
  } catch (ex) {
    if (seq === state.sourceSeq)
      report(
        box,
        ex.status === 503 ? "No sources connected" : "Search failed",
        ex.status === 503
          ? "Add an indexer or import a magnet list above."
          : ex.message,
      );
  }
}
