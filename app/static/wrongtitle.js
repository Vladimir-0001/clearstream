// "Wrong title?", loaded when an administrator opens it: the right film or show for library files whose name was read
// as another one (docs/EPISODES.md "Wrong title?"). It changes how files are listed, never the files.
const url = "/api/title-pick";
const css = new CSSStyleSheet();
css.replaceSync(`
.wrong-title form,.wrong-title .hit{display:flex;gap:8px;align-items:center}
.wrong-title input,.wrong-title select{min-width:0;width:100%;padding:9px;font-size:1rem}
.wrong-title p{margin:0;overflow-wrap:anywhere}.wrong-title .btn{flex:none}
.wrong-title .hits{display:grid;gap:4px;max-height:22rem;overflow:auto}
.wrong-title .hit{width:100%;padding:6px;border:0;border-radius:10px;background:none;color:inherit;font:inherit;text-align:left;cursor:pointer}
.wrong-title .hit:hover,.wrong-title .hit:focus-visible{background:var(--line)}
.wrong-title .hit .poster{flex:none;width:44px;border-radius:6px}
.wrong-title small{display:block;color:var(--text-2)}
`);
document.adoptedStyleSheets = [...document.adoptedStyleSheets, css];
const kinds = { movie: "Film", series: "Show" };
const named = t => `“${t.title}”${t.year ? ` (${String(t.year).slice(0, 4)})` : ""}`;

// `ids`: the page's library files. `search(kind, words)`: the catalog's titles. `changed()`: what the page had read
// about these files is out of date. `open(title)`: that title's own page.
export default async function wrongTitle(body, { h, api, posterEl, search, ids, changed, open }) {
  const button = (text, onclick, cls = "btn-secondary") =>
    h("button", { class: "btn btn-sm " + cls, type: "button", onclick }, text);
  const say = h("p", { class: "muted small", role: "status" });
  const what = h("div", { class: "artwork-mark-body" });
  let groups, at = 0, busy = false, seq = 0;
  const chosen = () => at < groups.length ? [groups[at]] : groups;

  async function save(work, done) {
    if (busy) return;
    busy = true;
    say.textContent = "Saving…";
    try {
      const { groups: now } = await work(chosen().map(g => g.id));
      groups = groups.map(g => now.find(n => n.id === g.id) ?? g);
      changed();
      draw();
      say.textContent = done;
      what.querySelector("button")?.focus(); // the pressed button is gone
    } catch (ex) {
      say.textContent = ex.message;
    } finally { busy = false; }
  }
  const pick = t => save(some => api(url, { method: "PUT", json: { ids: some, ...t && { kind: t.kind, id: t.id } } }),
    t ? "Changed for everyone." : "Changed for everyone. Its own name shows now.");
  const undo = () => save(some => api(url + "/undo", { method: "POST", json: { ids: some } }), "Back to what the file name says.");

  function draw() {
    seq++;
    const now = chosen(), one = now[0], fixed = now.every(g => g.pick) && one.pick;
    const same = now.every(g => g.pick?.id === one.pick?.id);
    const about = now.length > 1 ? `All ${now.length} of them` : one.files > 1
      ? `${one.files} episodes in “${one.folder}”` : `“${one.file}”`;
    what.replaceChildren(...fixed ? [
      h("p", { class: "small" }, about, !same ? " have a title you chose." : fixed.id ? ` now ${now.length > 1 || one.files > 1 ? "show" : "shows"} as ${named(fixed)}.`
        : " can’t be matched to a title, so the file’s own name shows."),
      h("div", { class: "artwork-mark-actions" }, same && fixed.id ? button("Open it", () => open(fixed)) : null, button("Undo", undo)),
    ] : finder(now, one, about));
  }
  function finder(now, one, about) {
    const hits = h("div", { class: "hits" });
    const words = h("input", { type: "search", "aria-label": "Film or show", value: one.name, maxlength: 100, enterkeyhint: "search" });
    const find = async () => {
      const q = words.value.trim(), mine = ++seq;
      if (!q) return;
      hits.replaceChildren(h("p", { class: "muted small" }, "Searching…"));
      const order = one.kind === "series" ? ["series", "movie"] : ["movie", "series"];
      const answers = await Promise.allSettled(order.map(kind => search(kind, q)));
      if (mine !== seq) return;
      const found = answers.flatMap(a => a.value?.items.slice(0, 6) ?? []);
      hits.replaceChildren(...found.length ? found.map(t => h("button", { class: "hit", type: "button", onclick: () => pick(t) },
        posterEl(t.title, t.poster, t.kind, null),
        h("span", {}, t.title, h("small", {}, [kinds[t.kind], String(t.year || "").slice(0, 4)].filter(Boolean).join(" · ")))))
        : [h("p", { class: "muted small" }, answers.some(a => a.reason) ? "The catalog can’t be reached right now. Try again shortly."
          : "Nothing found. Try fewer words.")]);
    };
    find();
    return [
      h("p", { class: "muted small" }, about, ". Pick the right title and everyone sees it. The file itself isn’t changed."),
      h("form", { onsubmit: e => { e.preventDefault(); find(); } }, words, h("button", { class: "btn btn-sm btn-secondary" }, "Search")),
      hits,
      h("div", { class: "artwork-mark-actions" }, button("None of these", () => pick(null))),
    ];
  }

  body.replaceChildren(h("p", { class: "muted small" }, "Loading…"));
  try {
    ({ groups } = await api(`${url}?ids=${ids.slice(0, 1000)}`));
  } catch (ex) {
    return body.replaceChildren(h("p", { class: "muted small" }, ex.message),
      button("Try again", () => wrongTitle(body, { h, api, posterEl, search, ids, changed, open })));
  }
  body.replaceChildren(...groups.length > 1 ? [h("select", { "aria-label": "Which files?", onchange: e => { at = +e.target.value; say.textContent = ""; draw(); } },
    groups.map((g, i) => h("option", { value: i }, g.files > 1 ? `${g.folder} (${g.files} episodes)` : g.file)),
    h("option", { value: groups.length }, `All ${groups.length} of them`))] : [], what, say);
  draw();
}
