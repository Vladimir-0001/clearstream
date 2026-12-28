// Day 31: the first-run guide (docs/SETUP.md "The first-run setup"). From `docker compose up` to watching, no
// terminal. app.js imports this only when the session says `firstrun` (a new install's administrator) or Settings'
// "Run setup again" asks, so no start downloads it. The words are the server's (/api/firstrun); this file lays them
// out. Closed (×, Esc) it opens again at the next start; "Skip setup" and the last page's button end it.
try {
  const sheet = new CSSStyleSheet();
  sheet.replaceSync(`.firstrun-modal{width:min(560px,calc(100vw - 24px))}.firstrun{display:grid;gap:16px}
.firstrun h2{margin:0;outline:none}.firstrun-step{margin:0;color:var(--text-3);font-size:var(--fs-xs);font-weight:600;letter-spacing:.08em;text-transform:uppercase}
.firstrun-rows{display:grid;gap:8px;margin:0;padding:0;list-style:none}
.firstrun-row{display:grid;gap:6px;padding:12px 14px;border:1px solid var(--line);border-left:3px solid var(--line);border-radius:var(--radius);background:var(--surface)}
.firstrun-row.is-ok{border-left-color:var(--success,#34d399)}.firstrun-row.is-look{border-left-color:var(--warning)}.firstrun-row.is-broken{border-left-color:var(--danger)}
.firstrun-row p{margin:0;color:var(--text-2);font-size:var(--fs-sm)}
.firstrun-foot{display:flex;flex-wrap:wrap;align-items:center;gap:8px}.firstrun-foot .firstrun-next{margin-left:auto}
.firstrun select{max-width:24rem}.firstrun details{display:grid;gap:8px}.firstrun summary{cursor:pointer;font-weight:600}
.firstrun-form{display:grid;gap:8px;margin-top:8px}.firstrun-form input,.firstrun-form textarea{width:100%}`);
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
} catch { /* an older browser: the plain layout */ }

// A library folder as the library scan last saw it (read only: the review of #394), and how its row is marked.
const FOLDER = { ready: "ok", reading: "look", empty: "look", held: "look", missing: "broken" };

export default async function firstRun({ h, api, toast, state, setIdentity, languageName, focusWhenSettled }, again) {
  if (again) await api("/api/firstrun/again", { method: "POST" }); // Settings' "Run setup again": open next start too
  let data = await api("/api/firstrun"), at = 0;
  const body = h("div", { class: "modal-body firstrun" });
  const dialog = h("dialog", { class: "modal firstrun-modal", "aria-labelledby": "firstrun-title" }, body);
  dialog.addEventListener("close", () => dialog.remove());
  const end = async (search) => {
    try { await api("/api/firstrun/done", { method: "POST" }); } catch (ex) { toast(ex.message, "error"); }
    dialog.close();
    if (!search) return;
    if (data.free) { location.hash = "#/"; return; } // Home, where the free films are: they play with nothing set up
    if (data.own) { location.hash = "#/library"; return; } // nothing can be fetched yet: these films play
    // On Search with the cursor in its box (the page's on a phone, the bar's wider), after route()'s own focus move
    // (focusWhenSettled, docs/UI.md "Day 31: focus once the page has settled"): app.js's hashchange runs route() first.
    const box = () => focusWhenSettled(["#search-page-q", "#global-q"].map((id) => document.querySelector(id)).find((b) => b?.offsetParent));
    if (location.hash === "#/search") return box();
    addEventListener("hashchange", box, { once: true });
    location.hash = "#/search";
  };
  // A part of the guide that lives on its own card: Settings, the guide closed (it opens again next time).
  const settings = (label) => h("a", { class: "btn btn-secondary btn-sm", href: "#/system", onclick: () => dialog.close() }, label);
  // Day 32 (docs/SOURCES.md): "Where films come from". Each change is a call of its own (Connections' routes); the page
  // is then read again, so what it shows is the server's.
  const redo = async (call, said) => {
    try { await call(); data = await api("/api/firstrun"); draw(); if (said) toast(said); } catch (ex) { toast(ex.message, "error"); }
  };
  const field = (label, attrs) => h("label", { class: "field" }, h("span", {}, label), h(attrs.rows ? "textarea" : "input", attrs));
  const addIndexer = () => {
    const name = field("Name", { value: "My indexer", maxlength: "100" }), url = field("Feed address (Torznab)", { type: "url", placeholder: "https://rackett.example.com/api/v2.0/indexers/all/results/torznab/api" }),
      key = field("API key", { type: "password", autocomplete: "off" }), said = h("p", { class: "muted small", role: "status" });
    const v = (f) => f.lastChild.value.trim(), body = () => ({ url: v(url), api_key: key.lastChild.value });
    const test = async () => { said.textContent = "Testing…"; try { said.textContent = (await api("/api/catalogs/test", { method: "POST", json: body() })).words; } catch (ex) { said.textContent = ex.message; } };
    return h("form", { class: "firstrun-form", onsubmit: (e) => { e.preventDefault(); redo(() => api("/api/catalogs", { method: "PUT", json: { id: `catalog_${Date.now().toString(36)}`, name: v(name) || "My indexer", ...body() } }), "Indexer added."); } },
      h("p", { class: "muted small" }, "No indexer yet? Rackett is Static’s companion search source: one Torznab address for all your torrent sites. ", h("a", { href: "https://github.com/Vladimir-0001/rackett#quick-start", target: "_blank", rel: "noopener" }, "Set up Rackett")), name, url, key, said, h("div", { class: "firstrun-foot" }, h("button", { class: "btn btn-secondary btn-sm", type: "button", onclick: test }, "Test"), h("button", { class: "btn btn-primary btn-sm" }, "Add indexer")));
  };
  const addList = () => {
    const list = field("Magnet links, one per line", { rows: "4", placeholder: "magnet:?xt=urn:btih:…" });
    return h("form", { class: "firstrun-form", onsubmit: (e) => { e.preventDefault(); redo(() => api("/api/catalogs", { method: "PUT", json: { id: `catalog_${Date.now().toString(36)}`, name: "My magnet list", magnets: list.lastChild.value.split(/\r?\n/).map((m) => m.trim()).filter(Boolean) } }), "Magnet list added."); } },
      list, h("button", { class: "btn btn-primary btn-sm" }, "Add the list"));
  };
  const row = (status, title, words, ...more) => h("li", { class: `firstrun-row is-${status}` },
    h("strong", {}, title), words ? h("p", {}, words) : null, ...more);
  // Another drive for the films (docs/SETUP.md), while nothing is downloaded yet: the server's list, its words, one
  // button each. Static starts again with the drive, so the page waits for it.
  const drives = () => {
    const list = h("ul", { class: "firstrun-rows" }), said = h("p", { class: "muted small", role: "status" });
    const again = h("button", { class: "btn btn-secondary btn-sm", type: "button", onclick: () => look() }, "Look again");
    const box = h("section", { class: "firstrun" }, h("p", { class: "muted" }, "New films go to this computer’s own disk. To keep them on another drive, choose it now, before the first download. Films already on it join your library, and nothing on it is changed."),
      list, said, h("div", { class: "firstrun-foot" }, again));
    const busy = (on) => box.querySelectorAll("button").forEach((b) => { b.disabled = on; });
    const pick = (d) => h("div", { class: "firstrun-foot" }, h("button", { class: "btn btn-primary btn-sm", type: "button", "aria-label": `Use the drive ${d.name}`, onclick: () => use(d) }, "Use this drive"));
    const look = async () => {
      busy(true);
      said.textContent = "Looking for drives…";
      try {
        const v = await api("/api/admin/drives"), found = [...(v.connected ? [{ name: v.connected, id: null, words: "Connected, but Static doesn’t keep films on it yet." }] : []), ...(v.drives || [])];
        list.replaceChildren(...found.map((d) => row("ok", d.name, d.words, pick(d))), ...(v.others || []).map((d) => row("off", d.name, d.words)));
        said.textContent = v.ended ? v.ended : v.because ? `Static can’t use another drive here: ${v.because}.` : found.length ? "" : "No drive that Static can use is plugged in. Plug one in, then press Look again.";
      } catch (ex) { said.textContent = ex.message; }
      busy(false);
    };
    const use = async (d) => {
      busy(true);
      said.textContent = `Connecting ${d.name}. This can take a minute.`;
      try { await api("/api/admin/drives", { method: "POST", json: { id: d.id } }); } catch (ex) { said.textContent = ex.message; return busy(false); }
      said.textContent = `${d.name} is connected. Static is starting again with it…`;
      for (let i = 0; i < 60 && dialog.open; i++) {
        await new Promise((done) => setTimeout(done, 2000));
        try {
          const now = await api("/api/firstrun");
          if (now.drives) continue; // the old one, about to stop
          data = now;
          if (box.isConnected) { draw(); body.querySelector("h2").focus(); }
          return toast(`New films go to the drive ${d.name}.`);
        } catch { /* not back yet */ }
      }
      said.textContent = "Static is taking long to start. Reload this page in a minute.";
    };
    look();
    return box;
  };
  const pages = {
    account: () => {
      const pick = h("select", { "aria-label": "Films, shows and subtitles in" },
        ...(state.languages || []).map((code) => h("option", { value: code, selected: code === state.language }, languageName(code))));
      pick.addEventListener("change", async () => {
        // r4 review MED E: the answer is a whole session; a switch since voids it (settings.js ours()).
        const gen = state.generation, who = state.username, mine = () => gen === state.generation && who === state.username;
        try { const s = await api("/api/auth/language", { method: "PUT", json: { language: pick.value } }); if (mine()) setIdentity(s); } catch (ex) { if (mine()) toast(ex.message, "error"); }
      });
      return [pick];
    },
    library: () => [h("ul", { class: "firstrun-rows" }, ...data.libraries.map((f) => row(FOLDER[f.state] ?? "look", f.name, f.words))),
      data.library_note ? h("p", { class: "muted small" }, data.library_note) : null, data.drives ? drives() : null],
    sources: () => [h("ul", { class: "firstrun-rows" }, ...data.sources.map((c) => row(c.local ? (c.words ? "off" : "ok") : c.on ? "ok" : "off", c.name, c.words,
        c.public ? h("div", { class: "firstrun-foot" }, h("button", { class: `btn btn-sm ${c.on ? "btn-quiet" : "btn-primary"}`, type: "button",
          onclick: () => redo(() => api(`/api/sources/public/${encodeURIComponent(c.id)}`, { method: "PUT", json: { on: !c.on } }), c.on ? "Turned off." : "Kept: search any film and press Get & play.") },
          c.on ? "Turn off" : "Keep this source")) : null))),
      h("details", {}, h("summary", {}, "Add your own indexer (Rackett, Jackett, Prowlarr)"), addIndexer()),
      h("details", {}, h("summary", {}, "Add a magnet list"), addList())],
    downloads: () => [h("ul", { class: "firstrun-rows" }, row(data.downloads.state, data.downloads.name, data.downloads.words),
      data.vpn ? row(data.vpn.state, data.vpn.name, data.vpn.words) : null), settings("VPN in Connectors")],
    outside: () => [h("ul", { class: "firstrun-rows" }, ...data.outside.map((r) => row(r.state, r.name, r.words))),
      h("div", { class: "firstrun-foot" }, settings("Set up in Connectors"),
        h("button", { class: "btn btn-quiet btn-sm", type: "button", onclick: () => go(1) }, "Only at home"))],
    keys: () => [h("ul", { class: "firstrun-rows" }, ...data.keys.map((k) => row(k.ready ? "ok" : "off", k.label, k.ready ? k.use : `${k.use}. ${k.without}`))),
      settings("Add keys in Connectors")],
    ready: () => [h("ul", { class: "firstrun-rows" },
      ...data.libraries.map((f) => row(FOLDER[f.state] ?? "look", f.name, f.words)),
      data.grab ? row(data.grab.state, "Sources", data.grab.words) : null,
      row(data.downloads.state, data.downloads.name, data.downloads.words),
      data.vpn ? row(data.vpn.state, data.vpn.name, data.vpn.words) : null,
      ...data.outside.map((r) => row(r.state, r.name, r.words)))],
  };
  const go = async (by) => {
    at = Math.max(0, Math.min(data.steps.length - 1, at + by));
    // The last page is a health check: everything read again as it is now.
    if (data.steps[at].id === "ready") try { data = await api("/api/firstrun"); } catch { /* the last readings */ }
    draw();
    body.querySelector("h2").focus();
  };
  const draw = () => {
    const step = data.steps[at], last = at === data.steps.length - 1;
    body.replaceChildren(
      h("p", { class: "firstrun-step" }, `Step ${at + 1} of ${data.steps.length}`),
      h("h2", { id: "firstrun-title", tabindex: "-1" }, step.title),
      h("p", { class: "muted" }, step.text),
      ...pages[step.id]().filter(Boolean), // replaceChildren, unlike h, prints a null (round 2's bare "null")
      h("div", { class: "firstrun-foot" },
        at ? h("button", { class: "btn btn-secondary", type: "button", onclick: () => go(-1) }, "Back") : null,
        last ? null : h("button", { class: "btn btn-quiet", type: "button", onclick: () => end(false) }, "Skip setup"),
        h("button", { class: "btn btn-primary firstrun-next", type: "button", onclick: () => (last ? end(true) : go(1)) },
          last ? (data.free ? "Watch a free film" : data.own ? "Play your files" : "Find something to watch") : "Next")));
  };
  draw();
  document.body.append(dialog);
  dialog.showModal();
  body.querySelector("h2").focus();
}
