// Settings → Health (day 30; docs/OPERATIONS.md "Health page: the host helper"), the administrator's alone: one plain
// answer, one row per part with its measured state and since when, and a single "Fix it" where one exists. settings.js
// imports this file only for the administrator's Settings, so a start never downloads it and app.js doesn't grow. The
// owner: "be able to be admined by a moron by simply clicking restart when needed".
// A restart that would stop someone's film asks first, with how many are watching (never who or what: the server's
// 409, rules card 9): Cancel or Restart anyway.
try {
  const sheet = new CSSStyleSheet();
  sheet.replaceSync(`.hp-head{display:flex;gap:14px;align-items:center;margin:2px 0 6px}.hp-head .status-dot{width:14px;height:14px}
.hp-head strong{display:block;font-size:var(--fs-md)}.hp-head p{margin:2px 0 0}
.hp-parts{margin:8px 0 0;padding:0;list-style:none}
.hp-part{display:grid;grid-template-columns:auto minmax(0,1fr) auto;gap:2px 12px;align-items:center;padding:12px 0;border-top:1px solid var(--line)}
.hp-part>.status-dot{align-self:start;margin-top:7px}.hp-part>div{display:grid;gap:2px;min-width:0;overflow-wrap:anywhere}.hp-part small{color:var(--text-3)}
.hp-part.is-broken>div>span{color:var(--danger)}.hp-part .btn{min-height:40px}
.hp-fixes{margin:12px 0 0}.hp-fixes ol{display:grid;gap:6px;margin:8px 0 0;padding:0;list-style:none;font-size:var(--fs-sm)}
.hp-foot{display:flex;flex-wrap:wrap;gap:8px 14px;align-items:center;margin-top:14px}
@media (max-width:520px){.hp-part{grid-template-columns:auto minmax(0,1fr)}.hp-part .btn{grid-column:2;justify-self:start;margin-top:6px}}`);
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
} catch { /* an older browser: the plain layout */ }

const DOT = { ok: "is-ok", look: "is-warn", broken: "is-bad" };
const clock = (at) => new Date(at * 1000).toLocaleString([], Date.now() / 1000 - at > 72e3
  ? { weekday: "short", hour: "numeric", minute: "2-digit" } : { hour: "numeric", minute: "2-digit" });

export default function healthPanel({ h, api, panel, toast, timeEl, formDialog }, s) {
  const body = h("div", { "aria-live": "polite" }, h("div", { class: "sk sk-line sk-mid" }), h("div", { class: "sk sk-line" }));
  const again = h("button", { class: "btn btn-secondary btn-sm", type: "button" }, "Check again");
  const checked = h("small", { class: "muted" });
  // The Services card's library facts, kept (it was the only place they showed).
  const library = s?.index ? h("small", { class: "muted" }, `Library: ${s.index.items} files${s.index.running ? ", scanning" : ""}${s.index.note ? " · " + s.index.note : ""}`) : null;
  const card = panel("server", "Health", body, h("div", { class: "hp-foot" }, again, checked, library));
  let timer = 0;

  const fix = async (part, btn) => {
    btn.disabled = true;
    const send = (confirm) => api("/api/admin/health/fix", { method: "POST", json: { action: part.fix, confirm } });
    try {
      let done;
      try {
        done = await send(false);
      } catch (ex) {
        if (ex.status !== 409 || !ex.body?.confirm) throw ex;
        // The server asks first (someone is watching, or the VPN stack, B1): what stops, then Cancel or Restart anyway.
        done = await formDialog({ title: `Restart ${part.name[0].toLowerCase()}${part.name.slice(1)}?`, text: ex.message, action: "Restart anyway",
          busy: "Restarting…", danger: true, submit: () => send(true) });
        if (!done) return;
      }
      toast(done.words);
      [20, 60].forEach((sec) => setTimeout(() => card.isConnected && load(), sec * 1e3));
    } catch (ex) {
      toast(ex.status === 429 ? `Too many fixes in a few minutes. Try again in ${ex.retryAfter || 60} s.` : ex.message);
    } finally {
      btn.disabled = false;
    }
  };

  const row = (p, events) => {
    const healed = events.find((e) => e.automatic && e.part === p.id && Date.now() / 1000 - e.at < 86400);
    // Day 31 (disk tier 2): "Can free up to 4.2 GB · Clean up", the helper’s dry run (day 37: an upper bound)
    const label = p.fix === "clean-up" ? "Clean up" : p.fix === "prune-build-cache" ? "Free up space" : p.state === "ok" ? "Restart" : "Fix it";
    const btn = p.fix ? h("button", { class: `btn btn-sm ${p.state === "ok" ? "btn-quiet" : "btn-primary"}`, type: "button",
      "aria-label": `${label}: ${p.name}` }, label) : null;
    btn?.addEventListener("click", () => fix(p, btn));
    return h("li", { class: `hp-part is-${p.state}` }, h("span", { class: `status-dot ${DOT[p.state] ?? ""}` }),
      h("div", {}, h("strong", {}, p.name), h("small", {}, p.what), h("span", {}, p.words),
        p.since && p.state === "ok" ? h("small", {}, "Since ", timeEl(p.since)) : null,
        p.frees ? h("small", {}, `Can free up to ${(p.frees / 2 ** 30).toFixed(1)} GB`) : null,
        healed ? h("small", {}, `Fixed itself at ${clock(healed.at)}: ${healed.words}`) : null),
      btn);
  };

  const draw = (r) => {
    const fixes = r.events.length ? h("details", { class: "hp-fixes" }, h("summary", {}, `Recent fixes (${r.events.length})`),
      h("ol", {}, ...r.events.map((e) => h("li", {}, h("strong", {}, `${e.automatic ? (e.ok ? "Fixed itself" : "Tried to fix itself") : "Fixed by you"} at ${clock(e.at)}`),
        `: ${e.words}${e.why && e.why !== "done" ? ` (${e.why})` : ""}`)))) : null;
    body.replaceChildren(...[ // (replaceChildren, unlike h, writes a null as "null")
      h("div", { class: "hp-head" }, h("span", { class: `status-dot ${DOT[r.overall]}` }),
        h("div", {}, h("strong", {}, r.headline), r.detail ? h("p", { class: "muted small" }, r.detail) : null)),
      r.helper ? null : h("p", { class: "muted small" }, "Some parts can’t be checked and Fix it is off: that needs the host helper, a small optional service on the server machine (docs/OPERATIONS.md)."),
      r.watching ? h("p", { class: "muted small" }, r.watching === 1 ? "1 person is watching now." : `${r.watching} people are watching now.`) : null,
      h("ul", { class: "hp-parts" }, ...r.parts.map((p) => row(p, r.events))),
      fixes].filter(Boolean));
    checked.replaceChildren("Checked ", timeEl(r.checked_at));
  };

  let started = false;
  async function load(fresh = false) {
    clearTimeout(timer);
    if (started && !card.isConnected) return; // Settings closed: no more checks
    started = true;
    // Every 30 s while it is on screen (Settings open, the tab in front).
    if (fresh || !document.hidden) try {
      draw(await api(`/api/admin/health${fresh ? "?fresh=true" : ""}`));
    } catch (ex) {
      if (fresh) toast(ex.status === 429 ? "Checked a moment ago. Try again shortly." : ex.message);
      else checked.textContent = "Couldn’t check just now. Trying again…";
    }
    timer = setTimeout(load, 3e4);
  }
  again.addEventListener("click", async () => {
    again.disabled = true;
    again.textContent = "Checking…";
    await load(true);
    again.disabled = false;
    again.textContent = "Check again";
  });
  load();
  return card;
}
