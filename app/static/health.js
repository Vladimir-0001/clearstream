// Settings → Health: docs/UI.md "Health: only what was checked".
try {
  const sheet = new CSSStyleSheet();
  sheet.replaceSync(`.hp-head{display:flex;gap:14px;align-items:center;margin:2px 0 6px}.hp-head .status-dot{width:14px;height:14px}
.hp-head strong{display:block;font-size:var(--fs-md)}.hp-head p{margin:2px 0 0}
.hp-parts{margin:8px 0 0;padding:0;list-style:none}
.hp-part{display:grid;grid-template-columns:auto minmax(0,1fr) auto;gap:2px 12px;align-items:center;padding:12px 0;border-top:1px solid var(--line)}
.hp-part>.status-dot{align-self:start;margin-top:7px}.hp-part>div{display:grid;gap:2px;min-width:0;overflow-wrap:anywhere}.hp-part small{color:var(--text-3)}
.hp-part.is-broken>div>span{color:var(--danger)}.hp-part .btn{min-height:40px}.hp-stale .btn{display:none}.hp-stale .status-dot{filter:grayscale(1)}
.hp-fixes{margin:12px 0 0}.hp-fixes ol{display:grid;gap:6px;margin:8px 0 0;padding:0;list-style:none;font-size:var(--fs-sm)}
.hp-foot{display:flex;flex-wrap:wrap;gap:8px 14px;align-items:center;margin-top:14px}
@media (max-width:520px){.hp-part{grid-template-columns:auto minmax(0,1fr)}.hp-part .btn{grid-column:2;justify-self:start;margin-top:6px}}`);
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
} catch { /* the plain layout */ }

const DOT = { ok: "is-ok", look: "is-warn", broken: "is-bad" };
const clock = (at) => +at ? new Date(at * 1000).toLocaleString([], Date.now() / 1000 - at > 72e3
  ? { weekday: "short", hour: "numeric", minute: "2-digit" } : { hour: "numeric", minute: "2-digit" }) : "an unknown time";
const said = (e) => `${e.automatic ? "By itself" : "From Settings"}, ${e.words} at ${clock(e.at)}`;
const ran = (e) => e.ok ? "It ran." : `It failed${e.why ? ` (${e.why.replace(/^failed \((.*)\)$/, "$1")})` : ""}.`;

export default function healthPanel({ h, api, panel, toast, timeEl, formDialog }, s) {
  const body = h("div", { "aria-live": "polite" }, h("div", { class: "sk sk-line sk-mid" }), h("div", { class: "sk sk-line" }));
  const again = h("button", { class: "btn btn-secondary btn-sm", type: "button" }, "Check again");
  const checked = h("small", { class: "muted" });
  const library = s?.index ? h("small", { class: "muted" }, `Library: ${s.index.items} files${s.index.running ? ", scanning" : ""}${s.index.note ? " · " + s.index.note : ""}`) : null;
  const card = panel("server", "Health", body, h("div", { class: "hp-foot" }, again, checked, library));
  let timer = 0, asked = 0, settled = 0, last = 0;

  const fix = async (part, btn) => {
    btn.disabled = true;
    const send = (confirm) => api("/api/admin/health/fix", { method: "POST", json: { action: part.fix, confirm } });
    try {
      let done;
      try {
        done = await send(false);
      } catch (ex) {
        if (ex.status !== 409 || !ex.body?.confirm) throw ex;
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

  const row = (p, ev, t) => {
    const e = ev.find((e) => e.part === p.id && t - e.at < 86400), note = e && (p.state !== "ok" || e.ok);
    const label = p.fix === "clean-up" ? "Clean up" : p.fix === "prune-build-cache" ? "Free up space" : p.state === "ok" ? "Restart" : "Fix it";
    const btn = p.fix ? h("button", { class: `btn btn-sm ${p.state === "ok" ? "btn-quiet" : "btn-primary"}`, type: "button",
      "aria-label": `${label}: ${p.name}` }, label) : null;
    btn?.addEventListener("click", () => fix(p, btn));
    return h("li", { class: `hp-part is-${p.state}` }, h("span", { class: `status-dot ${DOT[p.state] ?? ""}` }),
      h("div", {}, h("strong", {}, p.name), h("small", {}, p.what), h("span", {}, p.words),
        p.since && p.state === "ok" ? h("small", {}, "Since ", timeEl(p.since)) : null,
        p.frees ? h("small", {}, `Can free up to ${(p.frees / 2 ** 30).toFixed(1)} GB`) : null,
        note ? h("small", {}, `${said(e)}. ${ran(e)}`) : null),
      btn);
  };

  const draw = (r) => {
    const t = r.checked_at || Date.now() / 1000, parts = r.parts || [], main = parts.filter((p) => p.counts !== false);
    const ev = [...r.events || []].sort((a, b) => (+b.at || 0) - (+a.at || 0)), rows = parts.map((p) => row(p, ev, t));
    const ok = r.overall === "ok", unread = ok && main.filter((p) => p.state === "unknown").length;
    const apart = parts.filter((p) => ok && p.counts === false && p.state !== "ok").map((p) => `${p.name}: ${p.words}`).join(" ");
    const detail = unread || apart ? `${unread ? `${unread} of ${main.length} parts couldn’t be checked. ` : ""}${apart}` : r.detail;
    const tried = ev.length ? h("details", { class: "hp-fixes" }, h("summary", {}, `What was tried (${ev.length})`),
      h("ol", {}, ...ev.map((e) => h("li", {}, h("strong", {}, said(e)), `${e.ok && e.why && e.why !== "done" ? ` (${e.why})` : ""}. ${ran(e)}`)))) : null;
    body.className = "";
    body.replaceChildren(...[
      h("div", { class: "hp-head" }, h("span", { class: `status-dot ${unread ? "" : DOT[r.overall] ?? ""}` }),
        h("div", {}, h("strong", {}, detail !== r.detail ? "No problems found in the main version" : r.headline),
          detail ? h("p", { class: "muted small" }, detail) : null)),
      r.helper ? null : h("p", { class: "muted small" }, "Fix it is off without the host helper (docs/OPERATIONS.md)."),
      r.watching ? h("p", { class: "muted small" }, `${r.watching} ${r.watching > 1 ? "people are" : "person is"} watching now.`) : null,
      h("ul", { class: "hp-parts" }, ...rows),
      tried].filter(Boolean));
    checked.replaceChildren("Checked ", timeEl(last = t));
  };

  let started = false;
  async function load(fresh = false) {
    clearTimeout(timer);
    if (started && !card.isConnected) return;
    started = true;
    const n = ++asked;
    if (fresh || !document.hidden) try {
      const r = await api(`/api/admin/health${fresh ? "?fresh=true" : ""}`);
      if (n > settled && !(r.checked_at < last)) { settled = n; draw(r); }
    } catch (ex) {
      if (fresh) toast(ex.status === 429 ? "Checked a moment ago. Try again shortly." : ex.message);
      if (n > settled && !(ex.status === 429 && last)) {
        settled = n;
        if (last) body.className = "hp-stale";
        checked.replaceChildren("Couldn’t check just now. ", ...last ? ["Last checked ", timeEl(last), "."] : ["Trying again…"]);
      }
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
