// Smart Auto-get (day 32; docs/FOLLOW-SHOWS.md "Smart Auto-get"). Lazy: app.js imports it when a series sheet opens, and
// settings.js imports it (Settings' two panels below), so a start never loads it. Per account and show, nothing shared.
let plain = false;
try {
  const sheet = new CSSStyleSheet();
  sheet.replaceSync(".smart-row{margin:0 0 16px}.smart-row .small{margin:4px 0 0}.smart-ask{display:flex;flex-wrap:wrap;gap:8px;margin-top:8px}.smart-line{font-weight:600}.smart-stack{display:grid}.smart-stack>*{grid-area:1/1}.smart-ghost{visibility:hidden}.smart-stack [data-g]::before{content:attr(data-g)}");
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
} catch { plain = true; /* an older browser: the plain layout, without the hidden drawings below */ }

// Day 33 (real-person user team): the sheet has one Auto-get, in one voice. The button is "Auto-get" (new episodes when
// they air); this tick is "Auto-get as I watch" (what comes next, while you watch). The question is two short lines.
const WORDS = "Also gets the next episodes, and the next season near its end. Only for you.";
const RIGHTS = "Only for shows you have the right to download.";
const ACCOUNT = "/api/smart-get";
const OFF = "Switched off. Downloads already started keep running; remove them in Downloads.";
// Redraw a box and keep the keyboard where it was (a replaced control would drop it to the page).
const redraw = (box, ...kids) => { const had = box.contains(document.activeElement); box.replaceChildren(...kids); if (had) box.querySelector("input,button")?.focus(); };

// The account's own yes and its Yes / Not now buttons; ``ask`` draws the rights line and the two buttons.
const buttons = (h, yes, no, labels = ["Yes", "Not now"]) => h("div", { class: "smart-ask" },
  h("button", { class: "btn btn-primary btn-sm", type: "button", onclick: (e) => { e.target.disabled = true; yes(); } }, labels[0]),
  h("button", { class: "btn btn-secondary btn-sm", type: "button", onclick: no }, labels[1]));

// The title sheet's row: the one question an account is asked, then "Auto-get as I watch" and the one line it may say.
export default function row(box, { h, api, toast, sheet }) {
  const url = `${ACCOUNT}/${sheet.title.id}`;
  let s;
  const fail = (ex) => { toast(ex.message, "error"); draw(s); };
  const done = (next) => { draw(next); if (!next.on) toast(OFF); };
  const load = (first) => api(url).then(draw, first ? () => box.remove() : fail);
  const draw = (next, asking) => {
    s = next;
    box.hidden = !s.available;
    if (!s.account && !s.asked) {
      redraw(box,
        h("p", {}, "Auto-get the shows you watch?"),
        h("p", { class: "muted small" }, "Gets what comes next, overnight. " + RIGHTS),
        buttons(h, () => api(ACCOUNT, { method: "PUT", json: { on: true, attest_rights: true } }).then(() => load(), fail),
          () => api(ACCOUNT, { method: "PUT", json: { on: false } }).then(() => draw({ ...s, asked: true }), fail)));
      return;
    }
    const put = (on, attest) => api(url, { method: "PUT", json: { on, attest_rights: attest } }).then(on ? draw : done, fail);
    const input = h("input", { type: "checkbox", checked: s.on, onchange: () => (input.checked && !s.account ? draw(s, true) : put(input.checked)) });
    redraw(box,
      h("label", { class: "check" }, input, h("span", {}, "Auto-get as I watch")),
      asking ? h("div", {}, h("p", { class: "muted small" }, RIGHTS), buttons(h, () => put(true, true), () => draw(s), ["Turn on", "Cancel"]))
        : h("p", { class: "muted small" }, s.note || WORDS),
      s.line && !asking ? h("p", { class: "small smart-line", role: "status" }, s.line) : "");
    // Day 38: ready-ahead's once-only offer (binge.js), never beside the question above
    if (s.binge && !box.binge) box.binge = import("/static/binge.js").then((m) => m.default(box, { h, api, toast }));
  };
  load(true);
}

// Settings' two panels take the room of their tallest drawing from the start, by layout, not a fixed height: the words
// wrap differently in each browser, and a 16.5rem guess moved Library health 18 px in the CI's Chromium (S10,
// docs/WEB-RED-REPAIRS.md). Every text a box may show shares one grid cell; those not shown are drawn hidden, their
// words from CSS (data-g), so the page's text, a screen reader and the tests see only the shown one. Until the answer
// (and when it fails) the whole drawing is there hidden, as a div, a select without a name and an inert switch.
const texts = (h, shown, ...all) => plain ? shown : h("div", { class: "smart-stack" }, shown,
  ...all.map((t) => h("p", { class: "muted small smart-ghost", "aria-hidden": "true", "data-g": t })));
const shape = (h, name, words, field, ...more) => plain ? h("div", {}, ...more) : h("div", { class: "smart-stack" },
  h("div", { class: "smart-ghost", "aria-hidden": "true", inert: true },
    h("div", { class: "check check-switch" }, h("span", { "data-g": name }), h("input", { type: "checkbox", role: "switch", disabled: true })),
    texts(h, "", ...words), field), ...more);
const ready = (box) => box.removeAttribute("aria-busy");

// Settings → Auto-get shows: the account's switch for every show it watches.
const MINE = "Fetches the next episodes and seasons of shows you’re into. ", EACH = "Each show also has its own switch.";
export function account({ h, api, toast }) {
  const ghost = (...more) => shape(h, "Auto-get the shows I watch", [MINE + RIGHTS, MINE + EACH], null, ...more);
  const box = h("div", { class: "smart-row", "aria-busy": "true" }, ghost());
  let s;
  const draw = (next, asking) => {
    s = next;
    ready(box);
    if (!s.available) return box.replaceChildren(ghost(h("p", { class: "muted small" }, "Smart Auto-get is off for this household.")));
    const input = h("input", { type: "checkbox", role: "switch", checked: s.on, onchange: () => (input.checked ? draw(s, true) : put(false)) });
    redraw(box,
      h("label", { class: "check check-switch" }, h("span", {}, "Auto-get the shows I watch"), input),
      texts(h, h("p", { class: "muted small" }, MINE + (asking ? RIGHTS : EACH)), MINE + RIGHTS, MINE + EACH),
      asking ? buttons(h, () => put(true, true), () => draw(s), ["Turn on", "Cancel"]) : "");
  };
  const put = (on, attest) => api(ACCOUNT, { method: "PUT", json: { on, attest_rights: attest } }).then((n) => { draw(n); if (!on) toast(OFF); }, (ex) => { toast(ex.message, "error"); draw(s); });
  api(ACCOUNT).then(draw, () => { ready(box); box.replaceChildren(ghost(h("p", { class: "muted small" }, "Unavailable right now."))); });
  return box;
}

// Settings → Server: the household's switch and each person's nightly share.
const ON = "When someone is into a show, the next episodes and the next season are fetched for them, each person’s own watching only, and big ones in the quiet hours. Each show has its own switch.";
const NONE = "Off: nothing is fetched from what people watch.", NIGHT = "Downloads a night, for each person, at most";
export function admin({ h, api, panel, toast }) {
  // The share's ghost label is a span with the label look (base.css "label, .label"), so only the drawn one is a label.
  const ghost = (...more) => shape(h, "Smart Auto-get", [ON, NONE],
    h("div", { class: "field" }, h("span", { class: "label", "data-g": NIGHT }), h("select", { disabled: true }, h("option", {}))), ...more);
  const body = h("div", {}, ghost(h("div", { class: "sk sk-line sk-mid" })));
  const send = (json) => api("/api/admin/smart-get", { method: "PUT", json }).then(draw, (ex) => toast(ex.message, "error"));
  const draw = (c) => {
    ready(box);
    const night = h("select", { "aria-label": "Downloads a night for each person" }, [...new Set([0, 1, 2, 3, 6, 10, 20, c.per_night])].sort((x, y) => x - y).map((n) => h("option", { value: n, selected: c.per_night === n }, n)));
    night.disabled = !c.enabled;
    night.addEventListener("change", () => send({ enabled: c.enabled, per_night: +night.value }));
    const on = h("input", { type: "checkbox", role: "switch", checked: c.enabled, onchange: () => send({ enabled: on.checked, per_night: c.per_night }) });
    body.replaceChildren(
      h("label", { class: "check check-switch" }, h("span", {}, "Smart Auto-get"), on),
      texts(h, h("p", { class: "muted small" }, c.enabled ? ON : NONE), ON, NONE),
      h("label", { class: "field" }, h("span", {}, NIGHT), night));
  };
  api("/api/admin/smart-get").then(draw, () => { ready(box); body.replaceChildren(ghost(h("p", { class: "muted small" }, "Unavailable right now."))); });
  const box = panel("download", "Smart Auto-get", body);
  box.setAttribute("aria-busy", "true");
  return box;
}
