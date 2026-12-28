// The administrator's Accounts page and its activity log (lean, day 31; docs/FRONTEND-PERFORMANCE.md "Day 31: lean").
// Moved here from app.js as they were: only the administrator opens the page, so a start, and a member's Settings,
// never download them (as connectors.js). The app's own helpers they use come with the call; the page's two buttons
// are wired on its first open.
// The page's own rules, moved from styles.css with it (as settings.js's): the cards, the activity log, the details.
try {
  const sheet = new CSSStyleSheet();
  sheet.replaceSync(`.account-list{display:grid;grid-template-columns:repeat(auto-fill,minmax(340px,1fr));gap:16px;margin-bottom:24px}.account{display:grid;gap:16px}.account.is-disabled{opacity:0.7}.account-head{display:flex;align-items:center;gap:12px}.account-avatar{display:grid;place-items:center;flex:none;width:40px;height:40px;border-radius:50%;background:var(--accent-soft);color:var(--accent);font-weight:700}.account-name{display:grid;flex:1;min-width:0}.account-name strong{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.account-name small{color:var(--text-3);font-size:var(--fs-xs)}.account-stats{display:grid;grid-template-columns:repeat(3,1fr);gap:12px 8px}.account-stat{display:grid}.account-stat strong{font-size:var(--fs-lg);font-variant-numeric:tabular-nums}.account-stat span{color:var(--text-3);font-size:var(--fs-xs)}.account-actions{display:grid;grid-template-columns:repeat(auto-fill,minmax(124px,1fr));gap:8px}.account-actions>.btn{justify-content:center;min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.btn-ghost-danger{border-color:transparent;background:transparent;color:var(--danger)}.btn-ghost-danger:hover:not(:disabled){background:var(--danger-soft)}#accounts-notice:not(:empty){margin-bottom:12px}.activity-list{display:grid;gap:0;margin:12px 0 0;padding:0;list-style:none}.activity-list li{display:grid;grid-template-columns:96px 1fr;gap:12px;padding:10px 0;border-top:1px solid var(--line);font-size:var(--fs-sm)}.activity-list li:first-child{border-top:0}.activity-list time{color:var(--text-3);font-size:var(--fs-xs);padding-top:2px}.activity-target{color:var(--text-2);overflow-wrap:anywhere}.modal-wide{width:min(640px,calc(100vw - 32px))}.account-detail h3{margin:6px 0 8px;font-size:var(--fs-sm);color:var(--text-2);text-transform:uppercase;letter-spacing:0.06em}.account-rows{display:grid;margin:0;padding:0;list-style:none;max-height:220px;overflow-y:auto}.account-rows li{display:grid;gap:2px;padding:8px 0;border-top:1px solid var(--line)}.account-rows li:first-child{border-top:0}.account-rows span{overflow-wrap:anywhere;font-size:var(--fs-sm)}.account-rows small{color:var(--text-3);font-size:var(--fs-xs)}@media (max-width:640px){.account-list{grid-template-columns:1fr}.activity-list li{grid-template-columns:1fr;gap:2px}}.activity-more{justify-self:start;margin-top:12px}
@media (pointer:coarse){.account .account-actions>.btn,.account .btn-sm{min-height:44px}}`);
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
} catch { /* an older browser: the plain layout */ }
let h, api, toast, state, $, timeEl, tag, fmtBytes, formDialog, report, wired = false;
export default function accounts(app) {
  ({ h, api, toast, state, $, timeEl, tag, fmtBytes, formDialog, report } = app);
  if (!wired) {
    wired = true;
    $("#activity-more").addEventListener("click", moreActivity);
    $("#account-add").addEventListener("click", addAccount);
  }
  return loadAccounts();
}
function fmtHours(seconds) {
  return seconds < 3600 ? `${Math.round(seconds / 60)} min` : `${(seconds / 3600).toFixed(seconds < 36000 ? 1 : 0)} h`;
}
// The activity log in words: "<who> <what>". `t` is the server's readable title; empty when it isn't known
// (an old entry, or a download whose name was never recorded), so no info hash or id ever shows.
const ACTIVITY = {
  "add-download": (t) => `added ${t || "a download"}`,
  "remove-download": (t) => `removed ${t || "a download"} from the download list (files kept)`,
  "ready-ahead-added": (t) => `fetched the ready-to-play start${t ? ` of ${t}` : " of a title"}`,
  "ready-ahead-cycled": (t) => `fetched and later cleared the ready-to-play start${t ? ` of ${t}` : " of a title"}`,
  "login-slowed": (t) => `slowed sign-in to ${t} from new devices after many wrong passwords`,
  "ratings-pin-slowed": () => "slowed switching on shared screens after many wrong PINs",
  "delete-download": (t) => `deleted ${t || "a download"} and its files`,
  "cancel-download": (t) => `cancelled ${t || "a download"}`,
  "kept-download": (t) => `closed Play and kept the start of ${t || "a download"} (paused, 30 min)`,
  "expire-download": (t) => `left ${t || "a download"} unplayed for 30 min after closing Play; it was removed`,
  // Day 21 (PT-71, docs/SECURITY.md "Day 21: PT-71"): logged under the member who added it; nothing had been written.
  "expire-magnet": (t) => `added ${t || "a download"}, which never found its details in 30 min; it was removed`,
  "ready-ahead-removed": (t) => `cleared the ready-to-play start${t ? ` of ${t}` : " of a title"}`,
  "follow-stalled-removed": (t) => `dropped a stalled episode download${t ? ` (${t})` : ""}`,
  "create-account": (t) => `created the account ${t}`,
  "reset-password": (t) => `reset the password for ${t}`,
  "disable-account": (t) => `disabled ${t}`,
  "enable-account": (t) => `enabled ${t}`,
  "sign-out-account": (t) => `signed ${t} out everywhere`,
  "delete-account": (t) => `deleted the account ${t}`,
  "save-source": (t) => `saved the source ${t}`,
  "remove-source": (t) => (t ? `removed the source ${t}` : "removed a source"),
};
const ACTIVITY_PAGE = 30;
function activityItem(e) {
  const phrase = (ACTIVITY[e.action] ?? ((t) => `${e.action.replace(/-/g, " ")} ${t}`))(e.title ?? "");
  // Automatic follow-ups are logged under "follow"; name the feature instead of a pseudo-user. Ready-ahead
  // clean-ups are logged under the account they ran for, which made the admin look responsible for most of the
  // log (live audit 2026-11-17): they read "Automatic", and say for whom.
  // Ready-ahead fetches (round-2 audit: 14 of 60 entries read "admin added …") are automatic too; the server
  // flags them and folds a fetch with its later clean-up into one "ready-ahead-cycled" entry.
  const automatic = e.action.startsWith("ready-ahead-");
  const who = e.username === "follow" ? "Auto-get" : e.username === "security" ? "Sign-in protection"
    : automatic ? "Automatic" : e.username || "Someone";
  const raw = e.action.endsWith("-download") && e.target && e.target !== e.title && !/^[0-9a-f]{40,64}$/i.test(e.target);
  return h("li", { class: automatic ? "is-automatic" : null }, timeEl(e.created_at),
    h("span", { title: raw ? e.target : null }, h("strong", {}, who), " ",
      h("span", { class: "activity-target" }, phrase, automatic && e.username ? ` for ${e.username}` : "")));
}
const PASSWORD_FIELDS = [
  { name: "password", label: "Password", type: "password", autocomplete: "new-password", hint: "At least 12 characters. A few unrelated words work well.",
    check: (v) => (v.length < 12 ? `Use at least 12 characters (${v.length} so far).` : v.length > 1024 ? "Use at most 1,024 characters." : "") },
  { name: "confirm", label: "Repeat password", type: "password", autocomplete: "new-password",
    check: (v, all) => (!v ? "Type the password again." : v !== all.password ? "The passwords don’t match." : "") },
];
async function accountAction(username, method, path, json, message) {
  await api(`/api/admin/accounts/${encodeURIComponent(username)}${path}`, { method, json });
  toast(message);
  loadAccounts();
}
// A card button that says what it's doing until the change lands (the cards then refresh).
function pendingAction(label, work) {
  return async (e) => {
    const button = e.currentTarget, idle = button.textContent;
    button.disabled = true;
    button.textContent = label;
    try {
      await work();
    } catch (ex) {
      toast(ex.message, "error");
      button.disabled = false;
      button.textContent = idle;
    }
  };
}
function accountCard(a) {
  const online = a.last_seen_at && Date.now() / 1000 - a.last_seen_at < 300;
  const stat = (value, label) => h("div", { class: "account-stat" }, h("strong", {}, value), h("span", {}, label));
  const member = a.role === "member";
  const btn = (label, onclick, cls = "btn-secondary") => h("button", { class: `btn ${cls} btn-sm`, type: "button", onclick }, label);
  const name = a.username;
  return h("article", { class: `panel account ${a.disabled ? "is-disabled" : ""}` },
    h("div", { class: "account-head" },
      h("span", { class: "account-avatar", "aria-hidden": "true" }, name.slice(0, 1).toUpperCase()),
      h("div", { class: "account-name" }, h("strong", {}, name),
        h("small", {}, a.disabled ? "Disabled" : online ? "Online now" : ["Last seen ", timeEl(a.last_seen_at, { inline: true })])),
      tag(a.role === "admin" ? "Admin" : "Member", a.role === "admin" ? "is-accent" : ""),
      a.disabled ? tag("Disabled", "is-warn") : null),
    h("div", { class: "account-stats" },
      state.playerOnly ? null : stat(String(a.downloads.count), a.downloads.size ? `downloads · ${fmtBytes(a.downloads.size)}` : "downloads"),
      stat(String(a.in_progress), "watching"),
      stat(String(a.finished), "finished"),
      stat(fmtHours(a.watched_seconds), "watched"),
      stat(String(a.watchlist), "on list"),
      // Each browser or TV sign-in is a session; one person can have several on one device.
      stat(String(a.sessions), a.sessions === 1 ? "session" : "sessions")),
    h("div", { class: "account-actions" },
      btn("Details", () => openAccount(name)),
      member ? btn("Reset password", () => formDialog({ title: `Reset password for ${name}`,
        text: "They’re signed out everywhere and sign in with the new password from now on.", fields: PASSWORD_FIELDS,
        action: "Reset password", busy: "Resetting…",
        submit: (v) => accountAction(name, "PATCH", "", { password: v.password }, "Password reset. They’ve been signed out.") })) : null,
      member && a.sessions ? btn("Sign out", pendingAction("Signing out…", () => accountAction(name, "POST", "/sign-out", undefined, `${name} signed out.`))) : null,
      member && a.disabled ? btn("Enable", pendingAction("Enabling…", () => accountAction(name, "PATCH", "", { disabled: false }, `${name} enabled.`))) : null,
      member && !a.disabled ? btn("Disable", () => formDialog({ title: `Disable ${name}?`,
        text: `They’re signed out everywhere and can’t sign in until you enable the account again. Their list${state.playerOnly ? " and progress" : ", progress and downloads"} are kept.`,
        action: "Disable", busy: "Disabling…", danger: true,
        submit: () => accountAction(name, "PATCH", "", { disabled: true }, `${name} disabled.`) })) : null,
      member ? btn("Delete", () => formDialog({ title: `Delete ${name}?`, text: `Their list and progress are removed.${state.playerOnly ? "" : " Their downloads stay in the library and remain attributed to them."}`,
        action: "Delete", busy: "Deleting…", danger: true, submit: () => accountAction(name, "DELETE", "", undefined, `${name} deleted.`) }), "btn-ghost-danger") : null));
}
async function loadAccounts() {
  if (!state.admin) {
    location.hash = "/home";
    return;
  }
  const list = $("#accounts-list"), feed = $("#activity-list");
  if (!list.children.length)
    list.replaceChildren(...Array.from({ length: 2 }, () => h("div", { class: "panel is-skeleton", "aria-hidden": "true" },
      h("div", { class: "sk sk-line sk-short" }), h("div", { class: "sk sk-line" }))));
  try {
    const [data, events] = await Promise.all([api("/api/admin/accounts"), api(`/api/admin/activity?limit=${ACTIVITY_PAGE}`)]);
    if (state.view !== "accounts") return;
    list.setAttribute("aria-busy", "false");
    list.replaceChildren(...data.accounts.map(accountCard));
    $("#accounts-notice").textContent = [...data.errors,
      data.unattributed_downloads ? `${data.unattributed_downloads} ${data.unattributed_downloads === 1 ? "download was" : "downloads were"} added before Static recorded who added them, so ${data.unattributed_downloads === 1 ? "it shows" : "they show"} no name.` : ""].filter(Boolean).join(" ");
    feed.dataset.count = String(events.length);
    feed.replaceChildren(...(events.length ? events.map(activityItem) : [h("li", { class: "muted small" }, "No activity yet.")]));
    $("#activity-more").hidden = events.length < ACTIVITY_PAGE;
  } catch (ex) {
    report(list, "Couldn’t load accounts", ex.message, loadAccounts);
  }
}
async function moreActivity(e) {
  const button = e.currentTarget, feed = $("#activity-list");
  button.disabled = true;
  button.textContent = "Loading…";
  try {
    const events = await api(`/api/admin/activity?limit=${ACTIVITY_PAGE}&offset=${Number(feed.dataset.count) || 0}`);
    feed.dataset.count = String((Number(feed.dataset.count) || 0) + events.length);
    feed.append(...events.map(activityItem));
    button.hidden = events.length < ACTIVITY_PAGE;
  } catch (ex) {
    toast(ex.message, "error");
  } finally {
    button.disabled = false;
    button.textContent = "Load more";
  }
}
function addAccount() {
  return formDialog({
  title: "Add account",
  text: "They get their own list and progress, and share your library.",
  fields: [{ name: "username", label: "Username", maxlength: 128, autocomplete: "off", hint: "Letters, numbers and . _ @ - only; no spaces.",
    check: (v) => (!v.trim() ? "Enter a username." : !/^[A-Za-z0-9._@-]+$/.test(v.trim()) ? "Use only letters, numbers and . _ @ -" : "") },
  ...PASSWORD_FIELDS],
  action: "Create account",
  busy: "Creating…",
  submit: async (v) => {
    await api("/api/admin/accounts", { method: "POST", json: { username: v.username.trim(), password: v.password } });
    toast(`Created ${v.username.trim()}.`);
    loadAccounts();
  },
  });
}
async function openAccount(username) {
  const body = h("div", { class: "modal-body account-detail" }, h("h2", {}, username), h("div", { class: "sk sk-line" }));
  const dialog = h("dialog", { class: "modal modal-wide" }, body);
  dialog.addEventListener("close", () => dialog.remove());
  dialog.addEventListener("click", (e) => { if (e.target === dialog) dialog.close(); });
  document.body.append(dialog);
  dialog.showModal();
  const section = (label, rows, empty) => h("section", {}, h("h3", {}, label),
    rows.length ? h("ul", { class: "account-rows" }, ...rows) : h("p", { class: "muted small" }, empty));
  const meta = (...parts) => h("small", {}, ...parts.filter(Boolean).flatMap((p, i) => (i ? [" · ", p] : [p])));
  try {
    const d = await api(`/api/admin/accounts/${encodeURIComponent(username)}`);
    body.replaceChildren(h("h2", {}, username),
      ...(state.playerOnly ? [] : [section("Downloads", d.downloads.map((x) => h("li", {}, h("span", { title: x.name || null }, x.title || "Unnamed download"),
        meta(timeEl(x.created_at), x.in_client ? (x.progress >= 1 ? fmtBytes(x.size) : `${Math.round(x.progress * 100)}% of ${fmtBytes(x.size)}`) : "No longer in downloads"))), "No downloads.")]),
      section("Watching", d.watching.map((w) => h("li", {}, h("span", {}, w.title),
        meta(w.duration ? `${Math.min(100, Math.round((100 * w.position) / w.duration))}%` : null, timeEl(w.updated_at)))), "Nothing watched yet."),
      section("My List", d.watchlist.map((t) => h("li", {}, h("span", {}, t.title || t.title_id), meta(timeEl(t.added_at)))), "Empty."),
      h("div", { class: "modal-actions" }, h("button", { class: "btn btn-secondary", type: "button", onclick: () => dialog.close() }, "Close")));
  } catch (ex) {
    body.append(h("p", { class: "form-error" }, ex.message));
  }
}
