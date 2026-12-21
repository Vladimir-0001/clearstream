// Settings → Library caretaker (day 31; docs/LIBRARY-CARETAKER.md), the administrator's alone: settings.js imports this
// file only when it draws the Server group, so a start and a member's page never load it (its API answers members 403).
// The owner: "it should be easly customized in settings but not necessary for simple use". One switch, the quiet hours
// in a line and what it did lately with Undo; everything else behind two closed disclosures.
const ORDER_WORDS = { complete: "Complete file", quality: "Higher quality", language: "Your language", picture: "More picture", smaller: "Smaller file" };
const PREFER_WORDS = { balanced: "Balanced", smaller: "Prefer smaller files", seeders: "Prefer more sources", quality: "Prefer best quality" };
const offset = () => Math.round(-new Date().getTimezoneOffset() / 60);
const clock = (utc) => new Date(Date.UTC(2000, 0, 1, utc)).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
try {
  const sheet = new CSSStyleSheet();
  sheet.replaceSync(`.care-row{display:flex;gap:10px;align-items:center;padding:8px 0;border-top:1px solid rgba(255,255,255,.08)}
.care-row>div{flex:1;min-width:0}.care-row small{display:block;opacity:.7}.care details{margin-top:12px}
.care summary{cursor:pointer;padding:6px 0}.care-order{list-style:none;padding:0;margin:4px 0 10px}
.care-order li{display:flex;align-items:center;gap:8px;padding:3px 0}.care-order li span{flex:1}
.care h4{margin:14px 0 2px;font-size:.9rem}.care .field{display:flex;flex-wrap:wrap;align-items:center;gap:8px}
.care .field>span{flex-basis:100%}.care .field select{width:auto;min-width:8em}`);
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
} catch { /* an older browser: the plain layout */ }

export default function caretakerPanel({ h, api, panel, toast }) {
  const box = h("div", { class: "care" }, h("div", { class: "sk sk-line sk-mid" }));
  const send = async (json, words) => {
    try {
      draw(await api("/api/caretaker", { method: "PUT", json }));
      if (words) toast(words, "success");
    } catch (ex) { toast(ex.message, "error"); }
  };
  const check = (on, words, onchange) => h("label", { class: "check" }, h("input", { type: "checkbox", checked: on, onchange }), h("span", {}, words));
  // Changing the quiet hours or a preference leaves the same suggestion in place. Recheck after a move.
  let suggestion;
  function redraw(c) {
    suggestion = null;
    draw(c);
  }
  function spaceReview() {
    const refresh = () => api("/api/caretaker").then(redraw, () => toast("Check your library again.", "error"));
    const suggestion = h("div");
    api("/api/caretaker/library?summary=true").then(({ count, size }) => {
      if (!count || !suggestion.isConnected) return;
      const gb = size < 1e6 ? "less than 1 MB" : size >= 1e9 ? `${+(size / 1e9).toFixed(1)} GB` : `${Math.round(size / 1e6)} MB`;
      suggestion.append(h("div", { class: "care-row" }, h("div", {}, h("strong", {}, "Free up " + gb),
        h("small", {}, `${count} ${count === 1 ? "title" : "titles"} nobody has watched in 6 months`)),
        h("button", { type: "button", class: "btn btn-secondary btn-sm",
          onclick: () => import("/static/library-use.js").then(m => suggestion.isConnected && m.default({ h, api, changed: refresh }, true),
            () => toast("Couldn’t open your library.", "error")) }, "Review")));
    }, () => {});
    return suggestion;
  }
  const draw = (c) => {
    const s = c.settings, q = c.quiet, open = [...box.querySelectorAll("details")].map((d) => d.open);
    // The NAS runs on UTC: the first visit tells it the household's clock, so the default 03:00 is 03:00 here
    if (s.utc_offset !== -new Date().getTimezoneOffset()) send({ utc_offset: -new Date().getTimezoneOffset() }); // and after a clock change
    const hours = `${clock(q.start)}–${clock((q.start + q.hours) % 24)}`;
    const line = q.override ? `Maintenance runs ${hours}, your hours.`
      : q.learned ? `Usually quiet ${hours}; maintenance runs then.` : `Learning when your household is quiet. Until then, maintenance runs ${hours}.`;
    // Undo, and (round 2, B1) Tidy again: a file put back stays put until the administrator lets the caretaker look again
    const act = (a, text, path, words) => {
      const b = h("button", { class: "btn btn-quiet btn-sm", type: "button", "aria-label": `${text}: ${a.label}` }, text);
      b.onclick = () => { b.disabled = true; api(`/api/caretaker/${path}/${a.id}`, { method: "POST" }).then((c) => { redraw(c); toast(words, "success"); }, (ex) => { toast(ex.message, "error"); api("/api/caretaker").then(draw, () => { b.disabled = false; }); }); }; // round 5 (S-B): redrawn, so "Moving it back…" has no button; round 6: the button again if that fails
      return b;
    };
    const rows = c.lately.map((a) => h("div", { class: "care-row" }, h("div", {}, h("strong", {}, a.label),
      h("small", {}, a.said)), // the server's words (caretaker.SAID)
      a.undo && act(a, "Undo", "undo", `${a.label} is back in your library.`), a.again && act(a, "Tidy again", "again", "Saved.")));
    // Quiet hours: the learned ones, or the administrator's own, chosen in this screen's local time and kept in UTC
    const own = h("input", { type: "checkbox", checked: q.override });
    const from = h("select", { "aria-label": "Quiet from" }, Array.from({ length: 24 }, (_, i) => h("option", { value: i, selected: (q.start + offset() + 24) % 24 === i }, clock((i - offset() + 24) % 24))));
    const len = h("select", { "aria-label": "Quiet for" }, [2, 3, 4, 5, 6, 8].map((n) => h("option", { value: n, selected: q.hours === n }, `${n} hours`)));
    const quiet = () => send({ quiet: own.checked ? { start: (+from.value - offset() + 24) % 24, hours: +len.value } : null }, "Quiet hours saved.");
    own.addEventListener("change", quiet);
    from.addEventListener("change", () => own.checked && quiet());
    len.addEventListener("change", () => own.checked && quiet());
    const keep = h("select", { "aria-label": "Keep removed copies" }, [3, 7, 14, 30, 60].map((n) => h("option", { value: n, selected: s.keep_days === n }, `${n} days`)));
    keep.addEventListener("change", () => send({ keep_days: +keep.value }, "Saved."));
    const order = h("ol", { class: "care-order" }, s.order.map((name, i) => h("li", {}, h("span", {}, `${i + 1}. ${ORDER_WORDS[name]}`),
      i ? h("button", { class: "btn btn-quiet btn-sm", type: "button", "aria-label": `Move ${ORDER_WORDS[name]} up`, onclick: () => {
        const next = [...s.order];
        [next[i - 1], next[i]] = [next[i], next[i - 1]];
        send({ order: next });
      } }, "Move up") : null)));
    const prefer = h("select", { "aria-label": "Get & play picks" }, c.choices.prefer.map((p) => h("option", { value: p, selected: s.prefer === p }, PREFER_WORDS[p])));
    prefer.addEventListener("change", () => send({ prefer: prefer.value }, `${PREFER_WORDS[prefer.value]}.`));
    box.replaceChildren(
      suggestion ??= spaceReview(),
      check(s.enabled, "Look after the library by itself", (e) => send({ enabled: e.target.checked }, e.target.checked ? "Library caretaker on." : "Library caretaker off.")),
      h("p", { class: "muted small" }, s.enabled ? line : "Off: nothing is fixed or removed by itself."),
      // Round 5 (the lead): the first quiet night only looks; what it would do, in the server's words
      c.preview ? h("details", {}, h("summary", {}, c.preview.title), h("ul", {}, c.preview.items.map((t) => h("li", { class: "small" }, t))),
        h("p", { class: "muted small" }, c.preview.note)) : "", // replaceChildren prints a null
      h("h4", {}, "What it did lately"),
      ...(rows.length ? rows : [h("p", { class: "muted small" }, "Nothing yet. It works while your household is quiet.")]),
      h("p", { class: "muted small" }, c.summary), // the server's words (caretaker.space)
      h("details", { open: open[0] }, h("summary", {}, "Customize"),
        h("label", { class: "check" }, own, h("span", {}, "Use my own quiet hours")),
        h("div", { class: "field" }, h("span", {}, "From"), from, len),
        h("label", { class: "field" }, h("span", {}, "Keep removed copies for"), keep),
        h("p", { class: "small" }, "Which copy to keep"), order,
        check(s.auto_fix, "Fix files that skip or jump", (e) => send({ auto_fix: e.target.checked }, "Saved.")),
        check(s.auto_dedupe, "Remove extra copies", (e) => send({ auto_dedupe: e.target.checked }, "Saved."))),
      h("details", { open: open[1] }, h("summary", {}, "Get & play preferences"),
        h("label", { class: "field" }, h("span", {}, "Which copy Get & play downloads for everyone"), prefer),
        check(s.prefer_language, `Prefer copies in ${new Intl.DisplayNames([], { type: "language" }).of(c.language) ?? c.language}`, (e) => send({ prefer_language: e.target.checked }, "Saved."))),
    );
  };
  api("/api/caretaker").then(draw, () => box.replaceChildren(h("p", { class: "muted small" }, "The library caretaker is unavailable right now.")));
  return panel("check", "Library caretaker", box);
}
