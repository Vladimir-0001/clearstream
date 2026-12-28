// Loaded only on an administrator's request. No household answer is stored or put in the Home/Library cache.
const url = "/api/caretaker/library";
const bytes = n => n < 1e6 ? "Under 1 MB" : n >= 1e9 ? `${+(n / 1e9).toFixed(1)} GB` : `${Math.round(n / 1e6)} MB`;
const age = row => row.last == null ? Infinity : Math.max(0, Math.floor(Date.now() / 86400000) - row.last);
const people = n => n === 1 ? "1 person" : n + " people";
function when(r) {
  const d = age(r);
  return d < 1 ? "today" : d === 1 ? "yesterday" : d < 61 ? d + " days ago" : Math.floor(d / 30.44) + " months ago";
}
function words(r) {
  if (r.active) return "In use now";
  if (r.partway && age(r) >= 183 && r.last != null) return people(r.partway) + " started it · last watched " + when(r);
  if (r.partway) return people(r.partway) + (r.partway === 1 ? " is" : " are") + " partway through";
  if (r.next) return "Next episode for someone";
  if (r.listed) return "On someone’s list";
  if (r.downloading) return "Downloading";
  if (r.last == null) return "Nobody has started it";
  return (r.finished ? "Finished by " + people(r.finished) + " · last" : "Last") + " watched " + when(r);
}
const files = r => r.children ? r.children.flatMap(files) : [r];
const css = new CSSStyleSheet();
css.replaceSync(`
.prune{width:min(740px,96vw);max-width:none;max-height:90vh;max-height:90dvh;border-radius:20px;overflow:hidden}
.prune[open]{display:flex;flex-direction:column}
.prune header,.prune footer,.prune .tools,.prune .row,.prune .range{display:flex;align-items:center;gap:10px}
.prune header,.prune footer{padding:14px clamp(12px,3vw,24px);justify-content:space-between}
.prune h2{font-size:1.24rem;margin:0}.prune main{overflow:auto;overscroll-behavior:contain;padding:0 clamp(12px,3vw,24px)}
.prune .tools,.prune .range{flex-wrap:wrap;padding-bottom:12px}
.prune select,.prune input[type=search]{min-width:0;width:auto;flex:1 1 auto;padding:9px;font-size:1rem}
.prune .tools input{flex-basis:100%}.prune .row{align-items:flex-start;padding:12px 0;border-top:1px solid var(--line);overflow-wrap:anywhere}
.prune .row>div,.prune details{flex:1;min-width:0}.prune summary{cursor:pointer}
.prune small{display:block;color:var(--text-2);font-weight:400;line-height:1.5}
.prune input[type=checkbox]{accent-color:var(--accent);width:21px;height:21px;flex:none;cursor:pointer}
.prune .branch{padding-left:clamp(6px,2vw,18px)}.prune .branch .row{font-size:.94rem}
.prune footer{border-top:1px solid var(--line)}.prune footer span{font-size:.9rem}
.prune input[type=checkbox]:disabled{opacity:.32;cursor:not-allowed}
.prune select{padding-right:26px;background-position:right 5px center}
.prune .range select{flex:0 0 auto;min-width:60px}.prune .range{padding-top:8px}.prune button{flex:none}
.prune summary::marker{color:var(--accent)}.prune .tools select{max-width:100%}
`);
document.adoptedStyleSheets = [...document.adoptedStyleSheets, css];

export default function manage({ h, api, changed, full }, suggested = false) {
  if (document.querySelector(".prune")) return;
  const button = (text, onclick, cls = "btn-quiet") => h("button", { class: "btn btn-sm " + cls, type: "button", onclick }, text);
  const heading = h("h2", {}, suggested ? "Free up space" : "Manage library");
  const body = h("main", {}, "Checking your library…"), footer = h("footer");
  const dialog = h("dialog", { class: "prune", "aria-label": heading.textContent },
    h("header", {}, heading, button("Done", () => dialog.close())), body, footer);
  let dirty = false;
  dialog.onclose = () => { dialog.remove(); if (dirty) changed(); };
  document.body.append(dialog);
  dialog.showModal();
  const select = (label, options, onchange) => h("select", { "aria-label": label, onchange },
    options.map(([value, text]) => h("option", { value }, text)));
  const load = async (message = "") => {
    footer.replaceChildren();
    let data;
    try { data = await api(url); }
    catch { body.replaceChildren("Couldn’t check your library.", button("Try again", () => load())); return; }
    if (!dialog.open) return;
    const chosen = new Set(), controls = new Map();
    const note = h("p", { class: "muted small", role: "status" }, message || (full && (data.enabled
      ? `Space is freed ${data.keep_days} days after you set a title aside. To free some now, remove a download in Downloads.`
      : "The caretaker is off, so setting a title aside frees nothing until you turn it on. To free space now, remove a download in Downloads.")) || "");
    const count = h("span", { "aria-live": "polite" });
    const clear = button("Clear", () => { chosen.clear(); update(); });
    const review = button("Review", () => confirmPicks(), "btn-primary review");
    const list = h("div");
    function update() {
      for (const [box, rows] of controls) {
        const n = rows.filter(r => chosen.has(r)).length;
        box.checked = n > 0 && n === rows.length;
        box.indeterminate = n > 0 && !box.checked;
      }
      count.textContent = chosen.size + " selected" + (chosen.size ? " · " + bytes([...chosen].reduce((n, r) => n + r.size, 0)) : "");
      clear.hidden = review.disabled = !chosen.size;
    }
    function range(rows) {
      const nums = [...new Set(rows.flatMap(r => [r.episode, r.end ?? r.episode]).filter(Boolean))].sort((a, b) => a - b);
      if (nums.length < 2) return null;
      const options = nums.map(n => [n, n]);
      const from = select("From episode", options, () => { if (+to.value < +from.value) to.value = from.value; });
      const to = select("To episode", options, () => { if (+to.value < +from.value) from.value = to.value; });
      to.value = String(nums.at(-1));
      return h("div", { class: "range" }, from, "to", to, button("Select range", () => {
        rows.filter(r => r.pick && r.episode >= +from.value && (r.end ?? r.episode) <= +to.value).forEach(r => chosen.add(r));
        update();
      }, "btn-secondary range-pick"));
    }
    function draw(r) {
      const eligible = files(r).filter(f => f.pick);
      const box = h("input", { type: "checkbox", "aria-label": "Select " + r.name, disabled: !eligible.length,
        onchange: () => { eligible.forEach(f => box.checked ? chosen.add(f) : chosen.delete(f)); update(); } });
      controls.set(box, eligible);
      const line = [h("strong", {}, r.name), h("small", {}, bytes(r.size) + " · " + words(r) +
        (r.sharing ? " · Sharing" : "") + (r.pack ? " · Part of a season download" : !eligible.length && !r.in_use ? " · Keeping this copy" : ""))];
      if (!r.children) return h("div", { class: "row" }, box, h("div", {}, line));
      const branch = h("div", { class: "branch" });
      const detail = h("details", { ontoggle: () => {
        if (!detail.open || branch.childNodes.length) return;
        const pick = range(r.children);
        if (pick) branch.append(pick);
        branch.append(...r.children.map(draw));
        update();
      } }, h("summary", {}, line), branch);
      return h("div", { class: "row" }, box, detail);
    }
    const search = h("input", { type: "search", placeholder: "Search your library", "aria-label": "Search titles", oninput: filter });
    const sort = select("Sort titles", [["size", "Largest first"], ["old", "Oldest watch first"], ["new", "Last watched"], ["use", "In use first"], ["name", "Title"]], filter);
    const use = select("In use", [["all", "All titles"], ["yes", "In use"], ["no", "Not in use"]], filter);
    const size = select("Minimum size", [[0, "Any size"], [1, "1 GB or more"], [5, "5 GB or more"], [10, "10 GB or more"]], filter);
    const last = select("Last watched by anyone", [[0, "Any time"], [30, "Over a month ago"], [183, "Over 6 months ago"], ["never", "Never watched"]], filter);
    const tools = h("div", { class: "tools" }, search, sort, use, size, last);
    function filter() {
      controls.clear();
      const rows = data.titles.filter(r => (!suggested || r.suggested) && r.name.toLowerCase().includes(search.value.trim().toLowerCase())
        && (use.value === "all" || Boolean(r.in_use) === (use.value === "yes")) && r.size >= +size.value * 1e9
        && (last.value === "never" ? r.last == null : age(r) >= +last.value));
      rows.sort((a, b) => ({ size: b.size - a.size, old: age(b) - age(a), new: age(a) - age(b),
        use: Number(!!b.in_use) - Number(!!a.in_use) })[sort.value] || a.name.localeCompare(b.name));
      list.replaceChildren(...rows.map(r => draw(r)));
      if (!rows.length) list.textContent = suggested ? "No suggestions match." : "No titles match.";
      update();
    }
    const held = h("div");
    if (data.held.length) held.append(h("details", {}, h("summary", {}, "Set aside (" + data.held.length + ")"),
      data.held.map(r => h("div", { class: "row" }, h("div", {}, r.label), button("Undo", async e => {
        e.currentTarget.disabled = true;
        try { await api("/api/caretaker/undo/" + r.id, { method: "POST" }); dirty = true; await load("Back in your library."); }
        catch { await load("Couldn’t put it back. Try again in a moment."); }
      })))));
    function show() {
      body.replaceChildren(held, note, tools, list);
      footer.replaceChildren(count, clear, review);
      filter();
    }
    function confirmPicks() {
      const picks = [];
      function collect(r, prefix = "") {
        if (r.children) r.children.forEach(c => collect(c, prefix + r.name + " · "));
        else if (chosen.has(r)) picks.push({ ...r, label: prefix + r.name });
      }
      data.titles.forEach(t => collect(t));
      body.replaceChildren(h("p", {}, data.enabled ? `Undo is available for ${data.keep_days} days. Space is freed after that.`
        : "The caretaker is off. Set-aside copies keep taking up space until you turn it on."),
        ...(picks.some(r => r.sharing) ? [h("p", {}, "Copies marked Sharing stop being shared when their space is freed.")] : []),
        ...picks.map(r => h("div", { class: "row" }, h("div", {}, r.label + (r.sharing ? " · Sharing" : "")), bytes(r.size))));
      body.scrollTop = 0;
      footer.replaceChildren(button("Back", show), button("Set aside " + picks.length, async () => {
        footer.replaceChildren();
        let done = 0, moving = 0, skipped = 0;
        for (const r of picks) {
          if (!dialog.open) break;
          body.textContent = "Setting aside " + r.label + "…";
          try {
            const result = await api(url, { method: "POST", json: { pick: r.pick, suggested } });
            dirty = true;
            if (result.moving) moving++; else done++;
          } catch { skipped++; }
        }
        if (dialog.open) await load(`Set aside ${done}.` + (moving ? ` Still moving ${moving}.` : "") + (skipped ? ` Couldn’t set aside ${skipped}. Check again.` : ""));
      }, "btn-primary confirm"));
    }
    show();
  };
  load();
}
