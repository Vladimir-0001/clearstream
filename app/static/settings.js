// Settings, day 30 (docs/UI.md "Day 30: Settings, one language"): the "Language & subtitles" card and the page's index.
// app.js imports this file when Settings opens (with the status, and draws the page once both are in), so a start
// never downloads it, and Settings' own rules live here, not in styles.css (perf-budget.json). The subtitle look is
// the account's, kept by the NAS beside its language (app/language.py LOOK): app.js puts it on <html data-sub>, and
// styles.css sizes and backs the player's words from it, so this card's preview is the player's own words, at the
// size they will be on this screen.
// Smart Auto-get's two Settings panels come with this file, not after it: app.js's loadSystem waits for smartReady as
// for this file, so each panel takes the room of its tallest drawing from the start (smart.js) and nothing below moves
// when they answer (S10 in tests/d32_smart_sheet_browser.cjs). If smart.js doesn't load, the panels are left out.
// The player-only page (app/playeronly.py) has no Auto-get, and the server doesn't give it the file.
let smart = null;
const pageHas = (name) => globalThis.document?.documentElement?.dataset?.[name] !== undefined;
const playerOnly = pageHas("playerOnly");
export const smartReady = playerOnly ? Promise.resolve() : import("/static/smart.js").then((m) => { smart = m; }, () => {});

const LOOKS = [
  ["Size", [["s", "Small"], ["m", "Medium"], ["l", "Large"]]],
  ["Background", [["none", "None"], ["shadow", "Shadow"], ["box", "Box"]]],
];
try {
  const sheet = new CSSStyleSheet();
  // Settings' groups and Library health's spots and checks (moved from styles.css, day 30), the index, the look; the
  // storage bars and the Devices card's rows and buttons (lean, day 31); the 2-part picture picker (12 unique icons
  // tinted with the active hue + 8 distinct colour swatches below — zero repeated icons).
  sheet.replaceSync(`#avatar-pick:not([hidden]){display:grid;gap:10px;padding:8px 4px}
.avatar-faces{display:grid;grid-template-columns:repeat(6,1fr);gap:8px;justify-items:center}
.avatar-faces button{width:100%;aspect-ratio:1;padding:2px;border:2px solid transparent;border-radius:30%;background:none;cursor:pointer}
.avatar-faces [aria-checked=true]{border-color:var(--text)}
.avatar-colors{display:grid;grid-template-columns:repeat(8,1fr);gap:4px;padding-top:10px;border-top:1px solid var(--line)}
.avatar-swatch{display:grid;place-items:center;min-width:0;min-height:36px;padding:0;border:0;border-radius:999px;background:none;cursor:pointer}
.avatar-swatch::before{content:"";width:24px;height:24px;border-radius:50%;border:2px solid rgb(255 255 255 / 0.16);background:radial-gradient(circle at 32% 28%,hsl(var(--hue) 86% 70%),hsl(var(--hue) 74% 48%));transition:transform var(--fast) var(--ease),box-shadow var(--fast) var(--ease)}
.avatar-swatch[aria-checked=true]::before{border-color:var(--bg);box-shadow:0 0 0 2px var(--text);transform:scale(1.12)}
@media (hover:hover){.avatar-faces button:hover{border-color:var(--line-strong)}.avatar-faces [aria-checked=true]:hover{border-color:var(--text)}.avatar-swatch:hover::before{transform:scale(1.1)}}
#avatar-saved{margin:0;padding:0 6px}#avatar-saved:not(:empty){padding-bottom:4px}
@media (min-width:768px){.menu.is-picking{width:364px}}
@media (max-width:767px){.avatar-faces{gap:6px}.avatar-colors{gap:0}.avatar-swatch{min-height:44px}.avatar-swatch::before{width:26px;height:26px}}
@media (max-width:389px){.avatar-faces{grid-template-columns:repeat(4,1fr);gap:8px}.avatar-faces button{max-width:58px}}
.follow-list{display:grid;gap:4px}.follow-row{display:grid;grid-template-columns:40px minmax(0,1fr);align-items:center;gap:4px 12px;padding:10px 0;border-top:1px solid var(--line)}
.follow-row:first-child{border-top:0}.follow-row>.poster{width:40px;border-radius:var(--radius-sm)}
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
.settings-index{display:flex;gap:8px;overflow-x:auto;scrollbar-width:none;padding:2px 0 6px;margin:-4px 0 4px}
.settings-index::-webkit-scrollbar{display:none}
.settings-index div{display:contents}
.settings-index p{display:none}#account-language{max-width:24rem}
.settings-index ul{display:contents;margin:0;padding:0;list-style:none}
.settings-index li{flex:none}
.settings-index button{min-height:36px;padding:0 14px;border:1px solid var(--line);border-radius:999px;background:var(--surface);color:var(--text-2);font:inherit;font-size:var(--fs-sm);font-weight:550;white-space:nowrap;cursor:pointer;transition:background-color var(--fast) var(--ease),color var(--fast) var(--ease),border-color var(--fast) var(--ease)}
@media (pointer:coarse){.settings-index button{min-height:44px}}
.settings-index button:focus-visible{background:var(--surface-2);color:var(--text)}
@media (hover:hover){.settings-index button:hover{background:var(--surface-2);color:var(--text)}}
.settings-index button[aria-current="true"]{background:var(--accent-soft);border-color:rgb(56 189 248 / 0.35);color:var(--text);font-weight:600}
@media (min-width:900px){#view-system .page-header,#view-system .system-foot,#system-cards.has-index{max-width:1100px;margin-inline:auto}.has-index{grid-template-columns:210px minmax(0,1fr);gap:0 44px;align-items:start}.has-index>*{grid-column:2;margin-bottom:32px}
.has-index>.settings-index{grid-area:1/1/span 9;position:sticky;top:calc(var(--appbar-h) + 16px);display:grid;gap:18px;overflow:visible;padding:0;margin:0;border:0}
.has-index>.settings-index div{display:grid;gap:4px}.has-index>.settings-index p{display:block;padding-left:12px}
.has-index>.settings-index ul{display:grid;grid-template-columns:1fr;gap:2px}
.has-index>.settings-index button{width:100%;min-height:40px;padding:0 12px;border:0;border-radius:var(--radius-sm);background:none;text-align:left}
.has-index>.settings-index button:focus-visible{background:var(--surface-2)}
@media (hover:hover){.has-index>.settings-index button:hover{background:var(--surface-2)}}
.has-index>.settings-index button[aria-current="true"]{background:var(--accent-soft);color:var(--text);font-weight:600}
#system-cards.has-index .settings-group>.cards{max-width:820px}}
.sub-head{margin:6px 0 -4px;font-size:var(--fs-sm);font-weight:600}
.sub-look{display:flex;flex-wrap:wrap;gap:12px 24px}.sub-look fieldset{display:flex;gap:4px;margin:0;padding:0;border:0}
.sub-look legend{float:left;margin:0 8px 0 0;line-height:40px;color:var(--text-2)}
.sub-look label{position:relative}.sub-look input{position:absolute;opacity:0}
.sub-look span{display:block;min-width:44px;padding:0 14px;border-radius:999px;background:var(--surface-2);line-height:40px;text-align:center;cursor:pointer}
.sub-look input:checked+span{background:var(--text);color:var(--bg)}.sub-look input:focus-visible+span{outline:2px solid var(--accent);outline-offset:2px}
.sub-preview{position:relative;height:clamp(108px,16vh,156px);padding-bottom:12px;border-radius:var(--radius);background:linear-gradient(160deg,#d8dee4,#7d8b97 45%,#141b24);overflow:hidden}
.sub-preview .player-subs{bottom:16px!important}.player-menu .sub-look{display:grid;gap:4px;padding:0 6px}
.volume{display:grid;gap:8px}.volume-head{display:flex;justify-content:space-between;gap:12px;font-size:var(--fs-base);font-weight:550}
.volume-head small{color:var(--text-3);font-weight:450;font-variant-numeric:tabular-nums}.device-buttons{display:flex;flex-wrap:wrap;gap:8px}
.device-list{display:grid;gap:8px}.device-row{display:flex;flex-wrap:wrap;align-items:center;gap:4px 12px;padding:10px 12px;border:1px solid var(--line);border-radius:var(--radius);background:var(--surface)}.device-row>.icon{flex:none;color:var(--text-2)}.device-row>div{display:grid;flex:1 1 160px;gap:2px;min-width:0}.device-row strong{display:flex;flex-wrap:wrap;align-items:center;gap:8px;font-size:var(--fs-sm);font-weight:600;overflow-wrap:break-word}.device-row small{color:var(--text-2);font-size:var(--fs-xs)}.device-count{white-space:nowrap}.device-this{padding:1px 8px;border-radius:999px;background:color-mix(in srgb,#38bdf8 20%,transparent);color:#7dd3fc;font-size:var(--fs-xs);font-weight:600}.device-link{justify-self:start}`);
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
} catch { /* an older browser: the plain layout */ }

const parts = (look) => (look || "m-shadow").split("-");

// The account menu's picture opens "Choose your picture" (day 30 P0, docs/UI.md): 12 unique icons tinted with the
// current colour plus 8 colour swatches below (zero repeated icons), saved at once. Each group is a radiogroup with
// one Tab stop (roving tabindex) and arrow keys move across icons and into/across colours.
const HUES = [["Red", 0], ["Orange", 28], ["Gold", 50], ["Green", 130], ["Teal", 175], ["Blue", 215], ["Purple", 270], ["Pink", 320]];
const FACES = ["Smiling", "Laughing", "Winking", "Surprised", "Star", "Cat", "Rocket", "Film", "Headphones", "Crown", "Moon", "Lightning"];
let avatarSaveSeq = 0;
export function pickAvatar(app, open = document.querySelector("#avatar-pick").hidden, saved = "", focusGroup = "face") {
  const { h, api, toast, state, setIdentity, avatar } = app, box = document.querySelector("#avatar-pick"), menu = box.parentElement;
  const note = document.querySelector("#avatar-saved") || box.after(h("p", { id: "avatar-saved", class: "muted small", role: "status" })) || box.nextSibling;
  if (menu && !menu._avatarClose) {
    menu._avatarClose = 1;
    menu.addEventListener("toggle", (e) => { if (e.newState === "closed") pickAvatar(app, false); });
  }
  box.hidden = note.hidden = !open;
  menu.classList.toggle("is-picking", open); // the menu widens for the picker (a class, not :has(): no
  if (!open) return; // style check on every change of the page, the player's included)
  note.textContent = saved;
  // Current "face:hue" (from state.avatar or the drawn #menu-avatar), snapping hue to the nearest of HUES.
  const now = document.querySelector("#menu-avatar .av"), at = +now?.style.getPropertyValue("--hue") || 0;
  const parsed = /^(?:[0-9]|1[01]):\d{1,3}$/.test(state.avatar)
    ? state.avatar.split(":").map(Number)
    : [+(now?.querySelector("use")?.getAttribute("href")?.slice(7) || 0), at];
  const curFace = parsed[0];
  const near = (x) => Math.min(Math.abs(x - parsed[1]), 360 - Math.abs(x - parsed[1]));
  const curHue = HUES.reduce((a, b) => near(b[1]) < near(a[1]) ? b : a)[1];
  let wantFace = curFace, wantHue = curHue;
  const menuOpen = () => { try { return menu?.matches(":popover-open") ?? true; } catch { return true; } };
  const save = async (face, hue, group, pressed) => {
    wantFace = face; wantHue = hue;
    const seq = ++avatarSaveSeq, who = state.username;
    // #335 part 2 PR B (docs/UI.md): the pressed face or colour pulses until the picture is saved (a redraw replaces it).
    for (const b of box.querySelectorAll(".is-waiting")) b.classList.remove("is-waiting");
    pressed?.classList.add("is-waiting");
    try {
      const res = await api("/api/auth/avatar", { method: "PUT", json: { avatar: `${face}:${hue}` } });
      if (seq !== avatarSaveSeq || state.username !== who) return;
      setIdentity(res);
      pressed?.classList.remove("is-waiting");
      if (!box.hidden && menuOpen()) pickAvatar(app, true, "Picture saved", group);
    } catch (ex) {
      if (seq !== avatarSaveSeq || state.username !== who) return;
      pressed?.classList.remove("is-waiting");
      wantFace = curFace; wantHue = curHue;
      toast(ex.message, "error");
    }
  };
  const facesEl = h("div", { class: "avatar-faces", role: "radiogroup", "aria-label": "Icon" },
    FACES.map((look, face) => h("button", {
      type: "button", role: "radio", tabindex: face === curFace ? 0 : -1,
      "aria-label": look, "aria-checked": String(face === curFace),
      onclick: (e) => save(face, wantHue, "face", e.currentTarget),
    }, avatar("", `${face}:${curHue}`))));
  const colorsEl = h("div", { class: "avatar-colors", role: "radiogroup", "aria-label": "Color" },
    HUES.map(([word, hue]) => {
      const btn = h("button", {
        type: "button", role: "radio", class: "avatar-swatch", tabindex: hue === curHue ? 0 : -1,
        "aria-label": word, "aria-checked": String(hue === curHue),
        onclick: (e) => save(wantFace, hue, "color", e.currentTarget),
      });
      btn.style.setProperty("--hue", hue);
      return btn;
    }));
  box.replaceChildren(facesEl, colorsEl);
  const targetGroup = focusGroup === "color" ? colorsEl : facesEl;
  (targetGroup.querySelector('[aria-checked="true"]') || targetGroup.firstChild).focus();
  const focusRadio = (group, btn) => {
    for (const el of group.children) el.tabIndex = el === btn ? 0 : -1;
    btn.focus();
  };
  // Arrow keys move across the icon grid (6 cols, 4 on narrow phones) and into/across the 8 colour swatches:
  // Up off the top row of icons focuses #menu-avatar; Down off the bottom row enters colours; Up from colours returns
  // to the bottom row of icons; Down from colours lets #account-menu handle the next menu item.
  box.onkeydown = (e) => {
    const faces = [...facesEl.children], colors = [...colorsEl.children];
    const fi = faces.indexOf(e.target), ci = colors.indexOf(e.target);
    const cols = getComputedStyle(facesEl).gridTemplateColumns.split(" ").length;
    if (fi >= 0) {
      if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
        e.preventDefault(); e.stopPropagation();
        const to = fi + (e.key === "ArrowLeft" ? -1 : 1);
        if (faces[to]) focusRadio(facesEl, faces[to]);
      } else if (e.key === "ArrowUp") {
        e.preventDefault(); e.stopPropagation();
        if (fi - cols >= 0) focusRadio(facesEl, faces[fi - cols]);
        else document.querySelector("#menu-avatar").focus();
      } else if (e.key === "ArrowDown") {
        e.preventDefault(); e.stopPropagation();
        if (fi + cols < faces.length) focusRadio(facesEl, faces[fi + cols]);
        else {
          const j = Math.min(colors.length - 1, Math.round((fi % cols) * (colors.length - 1) / Math.max(1, cols - 1)));
          focusRadio(colorsEl, colors[j]);
        }
      }
    } else if (ci >= 0) {
      if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
        e.preventDefault(); e.stopPropagation();
        const to = ci + (e.key === "ArrowLeft" ? -1 : 1);
        if (colors[to]) focusRadio(colorsEl, colors[to]);
      } else if (e.key === "ArrowUp") {
        e.preventDefault(); e.stopPropagation();
        const col = Math.min(cols - 1, Math.round(ci * (cols - 1) / Math.max(1, colors.length - 1)));
        const bottomStart = faces.length - ((faces.length % cols) || cols);
        focusRadio(facesEl, faces[Math.min(faces.length - 1, bottomStart + col)]);
      }
    }
  };
}

// The look's two choices, applied at once and kept by the account. Round 11 area 12: the player's Subtitles menu shows
// them too (`tag` keeps its radio groups apart from this card's), so changing the look no longer leaves the film.
// `busy`: held with them while one is sent (the language select).
// Day 32 r4 review (MED E, LOW F; docs/SECURITY.md "Day 32 r5"): an answer belongs to the account that asked. A switch
// since (it bumps the session generation) or another name voids it: its identity, toast and redraw are dropped.
export function ours(state) {
  const gen = state.generation, who = state.username;
  return () => gen === state.generation && who === state.username;
}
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
    box.classList.add("is-waiting"); // #335 part 2 PR B (docs/UI.md): a line moves under the choices until it is saved
    const mine = ours(state); // the answer is the full session of the cookie that sent it: never another account's
    try { const s = await api("/api/auth/language", { method: "PUT", json }); if (mine()) setIdentity(s); }
    catch (ex) { if (mine()) { undo(); toast(ex.message, "error"); } }
    finally {
      for (const el of inputs()) el.disabled = false;
      box.classList.remove("is-waiting");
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

// Day 35 (docs/IDLE.md): the idle screen's switch, for this device. It writes the "clearstream.idle" record app.js reads
// at every idle tick, so a change applies at once.
export function idle({ h, panel, toast }) {
  const key = "clearstream.idle", read = () => { try { return JSON.parse(localStorage.getItem(key)) || {}; } catch { return {}; } };
  const box = h("input", { type: "checkbox", role: "switch", id: "idle-screen-toggle", checked: !read().off });
  box.addEventListener("change", () => {
    try { localStorage.setItem(key, JSON.stringify({ ...read(), off: box.checked ? undefined : true })); }
    catch { box.checked = !box.checked; toast("This browser can’t save settings."); }
  });
  return panel("sparkle", "Idle screen",
    h("label", { class: "check check-switch" }, h("span", {}, "Show posters when Home is left alone"), box),
    h("p", { class: "muted small" }, "Left alone for a while, Home eases into big posters. Any key, tap or mouse move brings it back. This device only."));
}

// Day 36 (docs/PARENTAL.md; docs/UI.md "Day 36: ratings"): who sees what. The administrator sets each member's level and the
// household PIN (a grown-up's key to a member's tile on a device where someone with a limit is signed in); a member with a
// limit sees only theirs, with no controls. Levels are the server's words (app/ratings.py); nothing is kept on this device.
const LEVELS = [["kids", "Kids"], ["older", "Older kids"], ["teens", "Teens"], ["all", "Everything"]];
export function ratings({ h, api, panel, toast, state, formDialog }) {
  if (!state.admin) {
    const own = LEVELS.find(([value]) => value === state.ratings);
    return own && own[0] !== "all" ? panel("lock", "Ratings", h("p", {}, `Your ratings: ${own[1]}. Ask a grown-up to change this.`)) : null;
  }
  const list = h("div", { class: "device-list" }, h("div", { class: "sk sk-line sk-mid" })), pin = h("div", { class: "device-buttons" });
  const row = (a) => {
    const level = () => a.ratings || "all", name = h("span", {}, a.username);
    const pick = h("select", { id: `ratings-${a.username}` }, LEVELS.map(([value, label]) => h("option", { value, selected: level() === value }, label)));
    const note = () => { name.textContent = level() === "all" ? a.username : `${a.username} · limited`; };
    note();
    pick.addEventListener("change", async () => {
      pick.disabled = true;
      pick.classList.add("is-waiting"); // #335 part 2 PR B: shows only while disabled (styles.css)
      const mine = ours(state); // a member's level is the administrator's to see, never the next account's
      try {
        await api(`/api/admin/accounts/${encodeURIComponent(a.username)}`, { method: "PATCH", json: { ratings: pick.value } });
        a.ratings = pick.value;
        if (mine()) toast(`${a.username} now sees ${LEVELS.find(([value]) => value === pick.value)[1].toLowerCase()}.`);
      } catch (ex) {
        pick.value = level();
        if (mine()) toast(ex.message, "error");
      } finally {
        pick.disabled = false;
        note();
      }
    });
    return h("label", { class: "field", for: pick.id }, name, pick);
  };
  // replaceChildren() prints a null as the text "null" ("Set PIN null", day 38): the missing Remove button is left out.
  const drawPin = (set) => {
    pin.replaceChildren(...[
      h("button", { class: "btn btn-secondary btn-sm", type: "button", onclick: () => formDialog({
        title: set ? "Change the PIN" : "Set a PIN", text: "Six to eight digits. A grown-up uses it to switch to a member's account.",
        fields: [{ name: "pin", label: "PIN", type: "password", autocomplete: "off", inputmode: "numeric", maxlength: 8,
          check: (v) => (/^\d{6,8}$/.test(v) ? "" : "Use 6 to 8 digits.") }],
        action: set ? "Change PIN" : "Set PIN", busy: "Saving…",
        submit: async ({ pin: value }) => { const mine = ours(state); await api("/api/admin/ratings-pin", { method: "PUT", json: { pin: value } }); if (mine()) { drawPin(true); toast("PIN saved."); } },
      }) }, set ? "Change PIN" : "Set PIN"),
      set ? h("button", { class: "btn btn-quiet btn-sm", type: "button", onclick: () => formDialog({
        title: "Remove the PIN?", text: "Only the administrator's password will open a member's account on a device where someone with a limit is signed in.",
        action: "Remove PIN", busy: "Removing…", danger: true,
        submit: async () => { const mine = ours(state); await api("/api/admin/ratings-pin", { method: "PUT", json: { pin: null } }); if (mine()) { drawPin(false); toast("PIN removed."); } },
      }) }, "Remove PIN") : null].filter(Boolean));
  };
  api("/api/admin/accounts").then((data) => {
    const members = data.accounts.filter((a) => a.role === "member");
    list.replaceChildren(...(members.length ? members.map(row) : [h("p", { class: "muted small" }, "No one else has an account yet.")]));
    drawPin(!!data.ratings_pin);
    if (data.ratings_source === false && members.some((a) => a.ratings && a.ratings !== "all")) {
      list.after(h("p", { class: "muted small" }, playerOnly ? "This server has no ratings yet, so people with a limit will see nothing." : "Ratings come from TMDB. Turn it on in Settings → Connectors, or people with a limit will see nothing yet."));
    }
  }).catch((ex) => list.replaceChildren(h("p", { class: "muted small" }, ex.message)));
  return panel("lock", "Ratings",
    h("p", { class: "muted small" }, "Kids sees G and TV-Y; Older kids adds PG; Teens adds PG-13 and TV-14. Titles with no rating are hidden from anyone with a limit."),
    list,
    h("p", { class: "muted small" }, "A PIN lets someone switch to a member on a device where a person with limits is signed in. It never opens the administrator’s account."),
    pin);
}

// The administrator's Health card (day 30; docs/OPERATIONS.md "Health page: the host helper"), in place of Services:
// health.js, loaded only here, so a member never downloads it. `s`: /api/system/status. Day 31 (the merge desk, #377 on
// #379 and #401): the Library caretaker card follows (caretaker.js), and while files are held "Forget them" (#401).
export function health(app, s) {
  const { h, api, panel, toast } = app;
  if (playerOnly) return [panel("server", "Your server", h("p", { class: "muted small" }, "To look after the server, open it in a web browser.")), forget(app, s)].filter(Boolean);
  const box = h("div", { class: "panel sk", "data-title": "Health" });
  import("/static/health.js").then((m) => box.replaceWith(m.default(app, s)),
    () => box.replaceWith(panel("server", "Health", h("p", { class: "muted small" }, "Couldn’t load. Reload the page."))));
  const care = h("div", { class: "panel sk", "data-title": "Library caretaker" });
  import("/static/caretaker.js").then((m) => care.replaceWith(m.default({ h, api, panel, toast })), () => care.remove());
  return [box, forget(app, s), care, smart?.admin({ h, api, panel, toast })].filter(Boolean);
}

// #401: the administrator's word lets held files go, only for held files on a drive that's there, after a confirmation
// naming the count; the server removes exactly what this page showed (forget_token) or nothing.
const places = (n, p) => (!p ? "Nobody has a place in " + (n > 1 ? "them." : "it.")
  : n === 1 ? "Someone has a place in it, and that goes too."
    : `${p === n ? "All" : p} of them ${p === 1 ? "has" : "have"} someone's place, and ${p === 1 ? "that goes" : "those places go"} too.`);
function forget({ h, api, panel }, s) {
  const n = s.index?.forget;
  if (!(n > 0)) return null;
  const b = h("button", { class: "btn btn-quiet btn-sm", type: "button", onclick: async () => {
    if (!confirm(`Forget ${n} missing file${n > 1 ? "s" : ""}? ${places(n, s.index.forget_places)} This can't be undone.`)) return;
    b.disabled = true;
    b.classList.add("is-waiting"); // #335 part 2 PR B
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
  root._tocStop?.();
  const buttons = [];
  const mark = (active) => buttons.forEach((b) => (b === active ? b.setAttribute("aria-current", "true") : b.removeAttribute?.("aria-current")));
  let lockUntil = 0, raf = 0;
  const jump = (group, name, btn) => {
    const title = [...root.querySelectorAll(".panel-title")].find((t) => t.textContent === name);
    lockUntil = Date.now() + 700;
    mark(btn);
    (title ?? group).scrollIntoView({ block: "start", behavior: "smooth" });
    if (title) { title.tabIndex = -1; title.focus({ preventScroll: true }); }
  };
  const nav = h("nav", { class: "settings-index", "aria-label": "Settings sections" },
    [...root.querySelectorAll(".settings-group")].map((group) => h("div", {},
      h("p", {}, group.querySelector("h2").textContent),
      h("ul", {}, [...group.querySelector(".cards").children].map((card) => {
        const name = card.querySelector(".panel-title")?.textContent || card.dataset.title;
        if (!name) return null;
        const btn = h("button", { type: "button", dataset: { section: name }, onclick: () => jump(group, name, btn) }, name);
        buttons.push(btn);
        return h("li", {}, btn);
      })))));
  root.prepend(nav);
  root.classList.add("has-index");
  if (buttons[0]) mark(buttons[0]);
  if (typeof globalThis.addEventListener === "function" && buttons.length > 1) {
    const stop = () => {
      globalThis.removeEventListener("scroll", onScroll);
      if (raf) { globalThis.cancelAnimationFrame?.(raf); raf = 0; }
      if (root._tocStop === stop) root._tocStop = null;
    };
    const sync = () => {
      raf = 0;
      if (!nav.isConnected) return stop();
      if (root.hidden || root.closest?.("[hidden]")) return;
      if (Date.now() < lockUntil) return;
      const y = globalThis.scrollY || 0;
      if (y <= 8) return mark(buttons[0]);
      const doc = globalThis.document?.documentElement;
      if (doc && globalThis.innerHeight && y + globalThis.innerHeight >= doc.scrollHeight - 4) return mark(buttons.at(-1));
      const titles = new Map();
      for (const t of root.querySelectorAll(".panel-title")) titles.set(t.textContent, t);
      let chosen = buttons[0];
      for (const b of buttons) {
        const top = titles.get(b.dataset.section)?.getBoundingClientRect?.().top;
        if (typeof top === "number" && top <= 112) chosen = b;
      }
      mark(chosen);
    };
    const onScroll = () => {
      if (!nav.isConnected) return stop();
      if (root.hidden || root.closest?.("[hidden]")) return;
      if (!raf) raf = globalThis.requestAnimationFrame?.(sync) || 0;
    };
    root._tocStop = stop;
    globalThis.addEventListener("scroll", onScroll, { passive: true });
  }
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
  // Connect your phone (phone.js, docs/IPHONE-APP.md) shows this server's address as a code for the iPhone app; not
  // inside that app, which has it.
  const phone = globalThis.ReactNativeWebView ? null
    : h("button", { class: "btn btn-secondary btn-sm", type: "button" }, icon("plug"), "Connect your phone");
  phone?.addEventListener("click", () => import("/static/phone.js").then((m) => m.default({ h, api, toast }),
    () => toast("Couldn't open that. Try again.", "error")));
  // The public demo's accounts can't link or sign out anything (app/demo.py refuses both), so it never asks for the
  // list: the card is Connect your phone in a browser, and no card in the app.
  if (pageHas("demo")) return phone && panel("tv", "Devices", h("div", { class: "device-buttons" }, phone));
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
        const mine = ours(state);
        const { signed_out: n } = await api("/api/auth/devices/sign-out-others", { method: "POST" });
        if (!mine()) return;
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
          button.classList.add("is-waiting"); // #335 part 2 PR B
          const mine = ours(state);
          const done = await Promise.all(ends.map((r) => api(`/api/auth/devices/${r.id}`, { method: "DELETE" }).then(() => null, (ex) => ex)));
          if (!mine()) return; // the next account's Settings is another page: this row and its list are gone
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
  // Day 28: no paragraph on how to link; the Link a TV page says it where it's needed.
  return panel("tv", "Devices",
    h("div", { class: "device-buttons" },
      h("a", { class: "btn btn-secondary btn-sm device-link", href: "#/link" }, icon("tv"), "Link a TV"), phone, others),
    list);
}
// Round 11 (areas 11-14's byte payment, docs/UI.md "Round 11"): the Devices card moved here from app.js as it was, since
// only Settings draws it; a start downloads about 1 KB less. The app's own helpers it uses come with the call.
let h, api, panel, toast, formDialog, signOut, timeEl, icon, state;
export function devices(app) {
  ({ h, api, panel, toast, formDialog, signOut, timeEl, icon, state } = app);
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
  // smart.js (day 32): the account's own switch for the shows it watches.
  return panel("bell", "Auto-get shows", h("p", { class: "muted small" }, "New episodes download as they air."), box, smart?.account(app));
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
    stop.classList.add("is-waiting"); // #335 part 2 PR B
    try { await unfollow(title, refresh); refresh(); } catch (ex) { stop.disabled = false; toast(ex.message, "error"); }
  });
  return h("div", { class: "follow-row" },
    posterEl(f.title, f.poster, "series"),
    h("div", { class: "follow-row-text" }, name, h("small", { class: "muted" }, facts)),
    h("div", { class: "follow-row-actions" }, qualityPicker(f, save), sizePicker(f, save), stop));
}

// Day 39 (docs/OPERATIONS.md "Report a problem"): the administrator's "Report a problem" in About; report.js, loaded on
// the press, copies the report and opens a new issue with it filled in. The tab opens first: Safari forgets the press
// after a wait.
export function report({ h, api, toast }) {
  return h("button", { class: "btn btn-secondary btn-sm", type: "button", onclick: () => {
    const tab = window.open("about:blank", "_blank");
    return import("/static/report.js").then((m) => m.default({ api, toast }, tab), (ex) => { tab?.close(); toast(ex.message, "error"); });
  } }, "Report a problem");
}
