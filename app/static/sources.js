// Lean, day 31 (docs/FRONTEND-PERFORMANCE.md "Day 31: pay back and settle"): the administrator's Connections page
// (sources, catalogs and a source search), moved from app.js as it was: only the administrator opens it, so a start
// doesn't download it (as accounts.js). app.js's helpers it uses come with the call; its buttons and forms are wired
// on its first open. The file pickers' "Choose file" dress stays in app.js (Downloads' torrent file uses it too).
let api, emptyState, formDialog, h, healthStatus, icon, plural, renderReleaseResults, report, skeletonRows, sourceHealthText, state, streamReleaseResults, timeEl, toast, $, $$, wired = false;
try {
  const sheet = new CSSStyleSheet();
  sheet.replaceSync(`.sh{margin-top:8px;padding-top:8px;border-top:1px solid var(--line);overflow-x:auto}
.sh p{margin:0 0 6px;color:var(--text-3);font-size:var(--fs-xs)}
.sh table{width:100%;border-collapse:collapse;font-size:var(--fs-xs);color:var(--text-2)}
.sh th,.sh td{padding:4px 8px 4px 0;text-align:left;vertical-align:top;white-space:nowrap}
.sh th{color:var(--text-3);font-weight:500;border-bottom:1px solid var(--line)}
.sh .status-dot{display:inline-block;width:6px;height:6px;margin-right:6px;vertical-align:middle;box-shadow:none}
.sh small{display:block;max-width:260px;white-space:normal;color:var(--text-3);margin-top:2px}`);
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
} catch { /* an older browser: the plain layout */ }

const fmtMs = (ms) => ms == null ? "—" : ms >= 1000 ? `${(ms / 1000).toFixed(1)} s` : `${ms} ms`;
function sourceHealthBlock(sh) {
  if (!sh || sh.offered === false) return null;
  const rows = sh.sources ?? [];
  const note = sh.error ? `Health check failed (${sh.error})${sh.unreachable ? " · alert active" : ""}`
    : sh.checked_at ? ["Sources · checked ", timeEl(sh.checked_at)] : null;
  if (!rows.length && !note) return null;
  const stateOf = (s) => !s.enabled ? ["Off", ""]
    : s.failing ? [`Failing (${s.consecutive_failures})`, "is-bad"]
    : s.consecutive_failures > 0 ? [`Trouble (${s.consecutive_failures})`, "is-warn"]
    : s.status === "healthy" ? ["Healthy", "is-ok"]
    : [s.status === "untested" ? "Untested" : s.status, s.status === "degraded" ? "is-warn" : ""];
  return h("div", { class: "sh" },
    note ? h("p", {}, ...(Array.isArray(note) ? note : [note])) : null,
    rows.length ? h("table", { "aria-label": "Indexer source health" },
      h("thead", {}, h("tr", {}, ...["Source", "Status", "Latency", "Last OK", "Results"].map((t) => h("th", {}, t)))),
      h("tbody", {}, ...rows.map((s) => {
        const [word, dot] = stateOf(s);
        return h("tr", { class: s.failing ? "is-failing" : "" },
          h("td", {}, h("span", { class: `status-dot ${dot}` }), s.name),
          h("td", {}, word, s.last_error && (s.failing || s.consecutive_failures > 0) ? h("small", {}, s.last_error) : null),
          h("td", {}, fmtMs(s.median_latency_ms ?? s.latency_ms)),
          h("td", {}, s.last_success ? timeEl(s.last_success) : "—"),
          h("td", {}, s.last_results ?? "—"),
        );
      })),
    ) : null,
  );
}
export default function sources(app) {
  ({ api, emptyState, formDialog, h, healthStatus, icon, plural, renderReleaseResults, report, skeletonRows, sourceHealthText, state, streamReleaseResults, timeEl, toast, $, $$ } = app);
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
  // docs/SOURCES.md "Rackett": the recommended indexer in one calm line under the feed address (here, so a start's
  // index.html carries none of it). Any Torznab feed still works.
  $("#catalog-url-hint").after(h("small", { class: "hint", id: "catalog-rackett" }, "No indexer yet? Rackett is Static’s companion search source: one Torznab address for all your torrent sites. ",
    h("a", { href: "https://github.com/Vladimir-0001/rackett#quick-start", target: "_blank", rel: "noopener" }, "Set up Rackett")));
  $("#catalog-url").setAttribute("aria-describedby", "catalog-url-hint catalog-rackett");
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
      text: "Add an indexer (Rackett, Jackett or Prowlarr) or a magnet list to find releases from any title.",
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
    const sh = c.source_health;
    const shBad = sh?.offered !== false && (sh?.unreachable || sh?.sources?.some((s) => s.failing));
    const status = !c.url ? `${plural(c.items, "link")}` : sourceHealthText(health);
    const tone = { ok: failing.length || health.slow?.length || shBad ? "is-warn" : "is-ok", slow: "is-warn", failing: "is-warn", down: "is-bad" }[healthStatus(health)] ?? (shBad ? "is-warn" : "");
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
          sourceHealthBlock(sh),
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
    const params = new URLSearchParams({ q: $("#source-q").value.trim(), provider: $("#filter-provider").value, page: String(state.sourcePage), page_size: "24" });
    // #163: rows as each source answers; an older server without the streamed search answers once, as before.
    let data = await streamReleaseResults(box, params, () => seq === state.sourceSeq);
    if (seq !== state.sourceSeq) return;
    if (data === false) {
      const url = `/api/search?${params}`;
      data = await api(url);
      if (seq !== state.sourceSeq) return;
      renderReleaseResults(box, data, url, () => seq === state.sourceSeq);
    }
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
