// Settings, day 30 (docs/UI.md "Day 30: Settings, one language"): the "Language & subtitles" card and the page's index.
// app.js imports this file when Settings opens (with the status, and draws the page once both are in), so a start
// never downloads it, and Settings' own rules live here, not in styles.css (perf-budget.json). The owner, day 28: "i
// should be able to set an account language that everything attempts to default to"; "more robust subtitles that
// don't look as gross".
// The subtitle look is the account's, kept by the NAS beside its language (app/language.py LOOK): app.js puts it on
// <html data-sub>, and styles.css sizes and backs the player's words from it, so this card's preview is the player's
// own words, at the size they will be on this screen.
const LOOKS = [
  ["Size", [["s", "Small"], ["m", "Medium"], ["l", "Large"]]],
  ["Background", [["none", "None"], ["shadow", "Shadow"], ["box", "Box"]]],
];
try {
  const sheet = new CSSStyleSheet();
  // Settings' groups and Library health's spots and checks (moved from styles.css, day 30), the index, the look; the
  // storage bars and the Devices card's rows and buttons (lean, day 31); the picture's faces (round 12: 40 px a face on
  // a desktop, in a menu that widens for them; on a phone still 8 a row, 44.5 px at 390 wide with no gap (their clear
  // 2 px ring parts them), 6 a row under 390; they were 25 and 38).
  sheet.replaceSync(`#avatar-pick{display:grid;grid-template-columns:repeat(8,1fr);gap:6px;padding:8px 4px}
#avatar-pick button{aspect-ratio:1;padding:0;border:2px solid transparent;border-radius:28%;background:none}#avatar-pick [aria-checked=true]{border-color:var(--text)}
@media (min-width:768px){.menu.is-picking{width:396px}}@media (max-width:767px){#avatar-pick{gap:0;margin:0 -4px;padding:8px 0}}
@media (max-width:389px){#avatar-pick{grid-template-columns:repeat(6,1fr);gap:6px}}
.follow-list{display:grid;gap:4px}.follow-row{display:grid;grid-template-columns:40px minmax(0,1fr);align-items:center;gap:4px 12px;padding:10px 0;border-top:1px solid var(--line)}
.follow-row:first-child{border-top:0}.follow-row>.poster{width:40px;border-radius:var(--radius-sm)}.follow-row>.poster .poster-fallback span{display:none}
.follow-row-text{display:grid;gap:2px;min-width:0}.follow-name{padding:0;border:0;background:none;color:var(--text);font:inherit;font-weight:600;text-align:left;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.follow-name:hover{text-decoration:underline}.follow-row-actions{grid-column:2;display:flex;flex-wrap:wrap;align-items:center;gap:8px}.follow-row-actions .chip{min-height:32px;padding:0 12px}
.follow-row-actions .select-sm select{min-width:0}.follow-row-actions .icon-btn{width:36px;height:36px;margin-left:auto}
.settings-groups{display:grid;gap:32px}.settings-group{display:grid;gap:14px}
.settings-group-title,.settings-index p{margin:0;color:var(--text-3);font-size:var(--fs-xs);font-weight:600;letter-spacing:.08em;text-transform:uppercase}
#system-cards .settings-group>.cards{grid-template-columns:minmax(0,1fr);max-width:760px}
#system-cards .panel{scroll-margin-top:calc(var(--appbar-h) + 16px)}
.health-list{display:grid;gap:8px}.health-row{flex-wrap:wrap}.health-actions{display:flex;flex-wrap:wrap;gap:6px;width:100%;padding-left:36px}
.health-list details>*{margin-top:8px}
.health-spots{display:grid;gap:6px;width:100%;margin:0;padding:0 0 0 36px;list-style:none}
.health-spot{display:flex;flex-wrap:wrap;align-items:center;gap:4px 12px;padding:8px 10px;border-left:3px solid var(--line);border-radius:var(--radius);background:var(--surface)}
.health-spot.is-confirmed{border-left-color:var(--warning)}.health-spot>div:not(.health-actions){display:grid;flex:1;gap:2px;min-width:12em}
.health-spot>.health-actions{width:auto;padding-left:0}
.health-progress{width:100%;margin:0;padding-left:36px;color:var(--text-2);font-size:var(--fs-xs)}.health-progress-time{font-variant-numeric:tabular-nums}
.settings-index{display:grid;gap:14px;padding:12px 8px;border:1px solid var(--line);border-radius:var(--radius-lg)}
.settings-index div{display:grid;gap:4px}.settings-index p{padding-left:12px}#account-language{max-width:24rem}
.settings-index ul{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:2px 8px;margin:0;padding:0;list-style:none}
.settings-index button{width:100%;min-height:44px;padding:0 12px;border:0;border-radius:var(--radius-sm);background:none;color:var(--text-2);font:inherit;text-align:left;cursor:pointer}
.settings-index button:hover,.settings-index button:focus-visible{background:var(--surface-2);color:var(--text)}
@media (min-width:900px){.has-index{grid-template-columns:200px minmax(0,1fr);gap:0 40px;align-items:start}.has-index>*{grid-column:2;margin-bottom:32px}
.has-index>.settings-index{grid-area:1/1/span 9;position:sticky;top:calc(var(--appbar-h) + 16px);padding:0;border:0}.settings-index ul{grid-template-columns:1fr}
#system-cards.has-index .settings-group>.cards{max-width:880px}}
.sub-head{margin:6px 0 -4px;font-size:var(--fs-sm);font-weight:600}
.sub-look{display:flex;flex-wrap:wrap;gap:12px 24px}.sub-look fieldset{display:flex;gap:4px;margin:0;padding:0;border:0}
.sub-look legend{float:left;margin:0 8px 0 0;line-height:40px;color:var(--text-2)}
.sub-look label{position:relative}.sub-look input{position:absolute;opacity:0}
.sub-look span{display:block;min-width:44px;padding:0 14px;border-radius:999px;background:var(--surface-2);line-height:40px;text-align:center;cursor:pointer}
.sub-look input:checked+span{background:var(--text);color:var(--bg)}.sub-look input:focus-visible+span{outline:2px solid var(--accent);outline-offset:2px}
.sub-preview{position:relative;height:clamp(96px,16vh,150px);border-radius:var(--radius);background:linear-gradient(160deg,#d8dee4,#7d8b97 45%,#141b24);overflow:hidden}
.sub-preview .player-subs{bottom:10px!important}.player-menu .sub-look{display:grid;gap:4px;padding:0 6px}
.volume{display:grid;gap:8px}.volume-head{display:flex;justify-content:space-between;gap:12px;font-size:var(--fs-base);font-weight:550}
.volume-head small{color:var(--text-3);font-weight:450;font-variant-numeric:tabular-nums}.device-buttons{display:flex;flex-wrap:wrap;gap:8px}
.device-list{display:grid;gap:8px}.device-row{display:flex;flex-wrap:wrap;align-items:center;gap:4px 12px;padding:10px 12px;border:1px solid var(--line);border-radius:var(--radius);background:var(--surface)}.device-row>.icon{flex:none;color:var(--text-2)}.device-row>div{display:grid;flex:1 1 160px;gap:2px;min-width:0}.device-row strong{display:flex;flex-wrap:wrap;align-items:center;gap:8px;font-size:var(--fs-sm);font-weight:600;overflow-wrap:break-word}.device-row small{color:var(--text-2);font-size:var(--fs-xs)}.device-count{white-space:nowrap}.device-this{padding:1px 8px;border-radius:999px;background:color-mix(in srgb,#38bdf8 20%,transparent);color:#7dd3fc;font-size:var(--fs-xs);font-weight:600}.device-link{justify-self:start}`);
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
} catch { /* an older browser: the plain layout */ }

const parts = (look) => (look || "m-shadow").split("-");

// The account menu's picture opens "Choose your picture" (day 30 P0, docs/UI.md): every face in every colour, saved at
// once. Round 11 area 14 (UX pass 2: 32 Tab stops): one radio group, one Tab stop, the arrows move (app.js's menu
// keydown); and here, not in app.js, since only a press on the picture needs it.
// Round 12 (UX pass 2 area 17): each face says what it is ("Teal, laughing"; was "Teal face 2"); before a first pick
// the face nearest the picture made from the name is the checked one (that picture's own colour isn't among these);
// a pick says "Picture saved" quietly under the faces.
const HUES = [["Red", 0], ["Orange", 28], ["Yellow", 50], ["Green", 130], ["Teal", 175], ["Blue", 215], ["Purple", 270], ["Pink", 320]];
const FACES = ["smiling", "laughing", "winking", "surprised"];
export function pickAvatar(app, open = document.querySelector("#avatar-pick").hidden, saved = "") {
  const { h, api, toast, state, setIdentity, avatar } = app, grid = document.querySelector("#avatar-pick");
  const note = document.querySelector("#avatar-saved") || grid.after(h("p", { id: "avatar-saved", class: "muted small", role: "status" })) || grid.nextSibling;
  grid.hidden = note.hidden = !open;
  grid.parentElement.classList.toggle("is-picking", open); // the menu widens for the faces (a class, not :has(): no
  if (!open) return; // style check on every change of the page, the player's included)
  note.textContent = saved;
  // The picture shown now (app.js avatar: "#i-face<n>" and its --hue), as "face:hue", its hue the nearest of HUES'.
  const now = document.querySelector("#menu-avatar .av"), at = +now?.style.getPropertyValue("--hue");
  const near = (x) => Math.min(Math.abs(x - at), 360 - Math.abs(x - at));
  const mine = state.avatar || `${now?.querySelector("use")?.getAttribute("href").slice(-1)}:${HUES.reduce((a, b) => near(b[1]) < near(a[1]) ? b : a)[1]}`;
  grid.replaceChildren(...HUES.flatMap(([word, hue]) => FACES.map((look, face) => h("button", {
    type: "button", role: "radio", tabindex: -1, "aria-label": `${word}, ${look}`, "aria-checked": String(mine === `${face}:${hue}`),
    onclick: async () => {
      try { setIdentity(await api("/api/auth/avatar", { method: "PUT", json: { avatar: `${face}:${hue}` } })); pickAvatar(app, true, "Picture saved"); } catch (ex) { toast(ex.message); }
    },
  }, avatar("", `${face}:${hue}`)))));
  const on = grid.querySelector('[aria-checked="true"]') || grid.firstChild;
  on.tabIndex = 0;
  on.focus();
  // Day 30 P0 review: the arrows move within it (a row is 8 faces, 6 on a phone under 390 px), so a remote needs no 32 Tabs; up off
  // its top row is the picture; down off its bottom row goes on to the menu's own keys (its first item).
  grid.onkeydown = (e) => {
    const row = getComputedStyle(grid).gridTemplateColumns.split(" ").length;
    const pick = [...grid.children], to = pick.indexOf(e.target) + ({ ArrowLeft: -1, ArrowRight: 1, ArrowUp: -row, ArrowDown: row }[e.key] ?? NaN);
    if (pick[to] || e.key === "ArrowUp") {
      e.preventDefault();
      e.stopPropagation();
      (pick[to] || document.querySelector("#menu-avatar")).focus();
    }
  };
}

// The look's two choices, applied at once and kept by the account. Round 11 area 12: the player's Subtitles menu shows
// them too (`tag` keeps its radio groups apart from this card's), so changing the look no longer leaves the film.
// `busy`: held with them while one is sent (the language select).
export function look({ h, api, toast, state, setIdentity }, busy = [], tag = "sub") {
  const box = h("div", { class: "sub-look" }, LOOKS.map(([name, options], i) => h("fieldset", {},
    h("legend", {}, name), options.map(([value, label]) => h("label", {},
      h("input", { type: "radio", name: `${tag}-${name}`, value, checked: parts(state.subtitleLook)[i] === value }),
      h("span", {}, label))))));
  // One change at a time (the desk's review of #354: a look tapped while a language was on its way could undo it); a
  // look alone sends no language, so an account that follows the household's keeps following it.
  const inputs = () => [...busy, ...box.querySelectorAll("input")];
  box.send = async (json, undo) => {
    // The desk's review of #374: disabling the focused radio drops focus to <body>, so the player's look took one
    // arrow key per open; the focus goes back where it was.
    const had = document.activeElement;
    for (const el of inputs()) el.disabled = true;
    try { setIdentity(await api("/api/auth/language", { method: "PUT", json })); }
    catch (ex) { undo(); toast(ex.message, "error"); }
    finally {
      for (const el of inputs()) el.disabled = false;
      if (had && box.contains(had) && had.isConnected) had.focus();
    }
  };
  box.addEventListener("change", () => {
    const was = state.subtitleLook, chosen = [...box.querySelectorAll("input:checked")].map((r) => r.value).join("-");
    document.documentElement.dataset.sub = chosen; // the preview (and a player) at once
    box.send({ subtitle_look: chosen }, () => {
      document.documentElement.dataset.sub = was;
      box.querySelectorAll("fieldset").forEach((set, i) => { for (const r of set.querySelectorAll("input")) r.checked = parts(was)[i] === r.value; });
    });
  });
  return box;
}

// The card, first under Your account. `state`, `setIdentity`: app.js's own; the language and look are sent together,
// as /api/auth/language takes them.
export function language(app) {
  const { h, panel, state, languageName } = app;
  const lang = h("select", { id: "account-language" }, state.languages
    .map((code) => h("option", { value: code, selected: state.language === code }, languageName(code))));
  const box = look(app, [lang]);
  lang.addEventListener("change", () => box.send({ language: lang.value }, () => { lang.value = state.language; }));
  return panel("subtitles", "Language & subtitles",
    h("label", { class: "field" }, h("span", {}, "Films, shows and subtitles in"), lang),
    h("p", { class: "muted small" }, "Audio and subtitles start in this language when a copy has it. You can still change them while watching."),
    h("h4", { class: "sub-head" }, "Subtitle look"),
    box,
    h("div", { class: "sub-preview", "aria-hidden": "true" },
      h("div", { class: "player-subs" }, h("span", {}, "This is how subtitles will look."))));
}

// The administrator's Health card (day 30; docs/OPERATIONS.md "Health page: the host helper"), in place of Services:
// health.js, loaded only here, so a member never downloads it. `s`: /api/system/status. Day 31 (the merge desk, #377 on
// #379 and #401): the Library caretaker card follows (caretaker.js), and while files are held "Forget them" (#401).
export function health(app, s) {
  const { h, api, panel, toast } = app;
  const box = h("div", { class: "panel sk", "data-title": "Health" });
  import("/static/health.js").then((m) => box.replaceWith(m.default(app, s)),
    () => box.replaceWith(panel("server", "Health", h("p", { class: "muted small" }, "Couldn’t load. Reload the page."))));
  const care = h("div", { class: "panel sk", "data-title": "Library caretaker" });
  import("/static/caretaker.js").then((m) => care.replaceWith(m.default({ h, api, panel, toast })), () => care.remove());
  return [box, forget(app, s), care].filter(Boolean);
}

// #401: the administrator's word lets held files go, only for held files on a drive that's there, after a confirmation
// naming the count; the server removes exactly what this page showed (forget_token) or nothing.
function forget({ h, api, panel }, s) {
  const n = s.index?.forget;
  if (!(n > 0)) return null;
  const b = h("button", { class: "btn btn-quiet btn-sm", type: "button", onclick: async () => {
    if (!confirm(`Forget ${n} missing file${n > 1 ? "s" : ""} and everyone's places in them? This can't be undone.`)) return;
    b.disabled = true;
    try {
      await api("/api/library/forget", { method: "POST", json: { token: s.index.forget_token, count: n } });
      return b.replaceWith(`${n} forgotten`);
    } catch (ex) { b.textContent = ex.status === 409 ? ex.message : "Try again"; } // the server's words, shown
    b.disabled = false;
  } }, "Forget them");
  return panel("server", "Missing files", h("p", { class: "muted small" }, s.index.note || ""), b);
}

// The index: every card by its title, one press away. A jump, so no page of its own and no extra Back step; the
// heading takes the focus. A card still loading (Connectors) is named by its placeholder's data-title and found again
// by its title when pressed.
export function index(h, root) {
  const jump = (group, name) => {
    const title = [...root.querySelectorAll(".panel-title")].find((t) => t.textContent === name);
    (title ?? group).scrollIntoView({ block: "start" });
    if (title) { title.tabIndex = -1; title.focus({ preventScroll: true }); }
  };
  root.prepend(h("nav", { class: "settings-index", "aria-label": "Settings sections" },
    [...root.querySelectorAll(".settings-group")].map((group) => h("div", {},
      h("p", {}, group.querySelector("h2").textContent),
      h("ul", {}, [...group.querySelector(".cards").children].map((card) => {
        const name = card.querySelector(".panel-title")?.textContent || card.dataset.title;
        return name ? h("li", {}, h("button", { type: "button", onclick: () => jump(group, name) }, name)) : null;
      }))))));
  root.classList.add("has-index");
}

// Settings: this account's signed-in browsers and TVs, each with Sign out.
// Day 21 (U21-8; docs/BRAND.md "Day 21: feels bought, round 2"): one row per browser or TV, not per sign-in (a family
// that signs in again collected 14 rows of "Chrome on Windows" and "Clearstream app on iPhone"). Sign-ins with the same
// name and kind are one row, newest use first, with how many; this device's own sign-in stays its own row, first.
// Day 21 review fix 2 (docs/BRAND.md "Day 21: review fixes"; ROADMAP.md "Lead decisions"): a TV (`kind: "device"`)
// is never grouped: two TVs named "Clearstream TV (tizen)" were one row whose Sign out signed both out.
function deviceGroups(rows) {
  const groups = new Map();
  for (const d of [...rows].sort((a, b) => (b.current - a.current) || (b.last_seen_at - a.last_seen_at))) {
    const key = d.current ? "this" : d.kind === "device" ? `device\n${d.id}` : `${d.kind}\n${d.client}`;
    if (!groups.has(key)) groups.set(key, { rows: [] });
    groups.get(key).rows.push(d);
  }
  return [...groups.values()];
}
function devicesPanel() {
  const list = h("div", { class: "device-list" }, h("div", { class: "sk sk-line sk-mid" }));
  const others = h("button", { class: "btn btn-secondary btn-sm", type: "button", hidden: true }, "Sign out everywhere else");
  others.addEventListener("click", () => {
    const count = Number(others.dataset.count);
    formDialog({
      title: "Sign out everywhere else?",
      // Day 21 (U21-8): the list groups sign-ins, so these count sign-ins, which is what the server signs out.
      text: `Every other browser and TV signed in to your account will need to sign in again (${count} ${count === 1 ? "sign-in" : "sign-ins"}). You stay signed in here.`,
      action: "Sign out others",
      busy: "Signing out…",
      submit: async () => {
        const { signed_out: n } = await api("/api/auth/devices/sign-out-others", { method: "POST" });
        toast(n ? `Signed out ${n} other ${n === 1 ? "sign-in" : "sign-ins"}.` : "Nothing else was signed in.");
        show();
      },
    });
  });
  const show = async () => {
    try {
      const rows = await api("/api/auth/devices");
      others.dataset.count = String(rows.filter((d) => !d.current).length);
      others.hidden = others.dataset.count === "0";
      list.replaceChildren(...deviceGroups(rows).map((g) => {
        const d = g.rows[0], n = g.rows.length;
        const signIns = (k, older = false) => `${k} ${older ? "older " : ""}${k === 1 ? "sign-in" : "sign-ins"}`;
        // Day 21 (U21-8): a group's Sign out says how many it signs out. Signs out `ends` (all of them, or the older
        // ones); throws the first error when none went.
        const end = async (ends, button) => {
          button.disabled = true;
          const done = await Promise.all(ends.map((r) => api(`/api/auth/devices/${r.id}`, { method: "DELETE" }).then(() => null, (ex) => ex)));
          const failed = done.filter(Boolean), k = ends.length, older = k < n;
          if (failed.length === k) { button.disabled = false; throw failed[0]; }
          toast(failed.length ? `${k - failed.length} of ${signIns(k)} of ${d.client} signed out. ${failed[0].message}`
            : older ? `Signed out ${signIns(k, true)} of ${d.client}. The newest stays signed in.`
              : n > 1 ? `${d.client} signed out (${signIns(n)}).` : `${d.client} signed out.`, failed.length ? "error" : undefined);
          show();
        };
        // Day 21 review fix 2: one Sign out for a group of browsers signed out every one of them with no question (two
        // "Chrome on Windows" laptops are one row). A group's main action now ends only its older sign-ins, keeping the
        // newest; all of them takes a confirmation that names the count.
        const out = h("button", { class: "btn btn-quiet btn-sm", type: "button", "aria-label": n > 1 ? `Sign out ${signIns(n - 1, true)} of ${d.client}, keeping the newest` : `Sign out ${d.client}` },
          n > 1 ? `Sign out ${signIns(n - 1, true)}` : "Sign out");
        out.addEventListener("click", () => (d.current ? signOut()
          : end(n > 1 ? g.rows.slice(1) : g.rows, out).catch((ex) => toast(ex.message, "error"))));
        const all = n > 1 ? h("button", { class: "btn btn-quiet btn-sm", type: "button", "aria-label": `Sign out all ${signIns(n)} of ${d.client}` }, "Sign out all") : null;
        all?.addEventListener("click", () => formDialog({
          title: `Sign out all ${signIns(n)} of ${d.client}?`,
          text: "Each will need to sign in again, including the one used most recently.", // day 22 (U22-5): not "Every browser"
          action: "Sign out all",
          busy: "Signing out…",
          submit: () => end(g.rows, all), // none went: its error shows in the dialog
        }));
        return h("div", { class: "device-row" }, icon(d.kind === "device" ? "tv" : "user"),
          h("div", {}, h("strong", {}, d.client, d.current ? h("span", { class: "device-this" }, "This device") : null),
            h("small", {}, d.current ? ["Signed in ", timeEl(d.created_at, { inline: true })]
              : ["Last used ", timeEl(d.last_seen_at, { inline: true }), ...(n > 1 ? [" · ", h("span", { class: "device-count" }, `${n} sign-ins`)] : [" · signed in ", timeEl(d.created_at, { inline: true })])])),
          out, all);
      }));
    } catch {
      list.replaceChildren(h("p", { class: "muted small" }, "Signed-in devices are unavailable right now."));
    }
  };
  show();
  // Day 28: no paragraph on how to link; the Link a TV page says it where it's needed. Connect your phone (phone.js,
  // docs/IPHONE-APP.md) shows this server's address as a code for the iPhone app; not inside that app, which has it.
  const phone = globalThis.ReactNativeWebView ? null
    : h("button", { class: "btn btn-secondary btn-sm", type: "button" }, icon("plug"), "Connect your phone");
  phone?.addEventListener("click", () => import("/static/phone.js").then((m) => m.default({ h, api, toast }),
    () => toast("Couldn't open that. Try again.", "error")));
  return panel("tv", "Devices",
    h("div", { class: "device-buttons" },
      h("a", { class: "btn btn-secondary btn-sm device-link", href: "#/link" }, icon("tv"), "Link a TV"), phone, others),
    list);
}
// Round 11 (areas 11-14's byte payment, docs/UI.md "Round 11"): the Devices card moved here from app.js as it was, since
// only Settings draws it; a start downloads about 1 KB less. The app's own helpers it uses come with the call.
let h, api, panel, toast, formDialog, signOut, timeEl, icon;
export function devices(app) {
  ({ h, api, panel, toast, formDialog, signOut, timeEl, icon } = app);
  return devicesPanel();
}

// Round 12 (UX pass 2 area 15's byte payment, docs/UI.md "Round 12"): the "Auto-get shows" card (was "Followed shows")
// moved here from app.js as it was, its rules from styles.css; the app's helpers come with the call.
export function follows(app) {
  const { h, api, panel, refreshFollows } = app, box = h("div", { class: "follow-list" }, h("div", { class: "sk sk-line sk-mid" }));
  const show = async () => {
    try {
      const [list, fresh] = await Promise.all([refreshFollows(), api("/api/follows/new").catch(() => [])]);
      box.replaceChildren(...(list.length
        ? list.map((f) => followRow(app, f, fresh.filter((n) => n.title_id === f.title_id).length, show))
        : [h("p", { class: "muted small" }, "None yet. Choose Auto-get on a show.")]));
    } catch {
      box.replaceChildren(h("p", { class: "muted small" }, "Auto-get shows are unavailable right now."));
    }
  };
  show();
  return panel("bell", "Auto-get shows", h("p", { class: "muted small" }, "New episodes download as they air."), box);
}
function followRow({ h, toast, icon, posterEl, openTitle, saveFollow, unfollow, qualityPicker, sizePicker, followDay }, f, fresh, refresh) {
  const title = { kind: "series", id: f.title_id, title: f.title, poster: f.poster, year: "", description: "", genres: [], cast: [], directors: [], episodes: [] };
  const name = h("button", { class: "follow-name", type: "button", onclick: () => openTitle(title, name) }, f.title);
  const c = f.counts ?? {};
  const facts = [
    fresh ? `${fresh} new` : null,
    c.queued ? `${c.queued} downloading` : null,
    c.waiting ? `${c.waiting} waiting for a copy` : null,
    f.backfill ? "getting missing episodes" : `since ${followDay(f)}`,
  ].filter(Boolean).join(" · ");
  const save = async (changes) => { await saveFollow(title, changes); refresh(); };
  const stop = h("button", { class: "icon-btn", type: "button", "aria-label": `Stop auto-get for ${f.title}`, title: "Stop auto-get" }, icon("x"));
  stop.addEventListener("click", async () => {
    stop.disabled = true;
    try { await unfollow(title, refresh); refresh(); } catch (ex) { stop.disabled = false; toast(ex.message, "error"); }
  });
  return h("div", { class: "follow-row" },
    posterEl(f.title, f.poster, "series"),
    h("div", { class: "follow-row-text" }, name, h("small", { class: "muted" }, facts)),
    h("div", { class: "follow-row-actions" }, qualityPicker(f, save), sizePicker(f, save), stop));
}
