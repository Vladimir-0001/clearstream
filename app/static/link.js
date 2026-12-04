// Lean, day 31 (docs/FRONTEND-PERFORMANCE.md "Day 31: pay back and settle"): Link a TV (device-code sign-in,
// docs/DEVICE-SIGNIN.md), moved from app.js as it was. route() imports it when the page opens; a TV's code link opens
// it cold too, and app.js meanwhile shows the code from the link (or what was typed) and keeps the form from submitting,
// saying whether it was sent meanwhile (`sent`: asked now). app.js's helpers it uses come with the call; the code box
// and the form are wired on its first open.
let $, $$, api, h, icon, fmtAgo, state, focusWhenSettled, wired = false;
export default function link(app, code, sent) {
  ({ $, $$, api, h, icon, fmtAgo, state, focusWhenSettled } = app);
  if (!wired) {
    wired = true;
    $("#link-code").addEventListener("input", (e) => {
      const el = e.target, formatted = formatUserCode(el.value);
      if (el.value !== formatted) el.value = formatted;
    });
    $("#link-form").addEventListener("submit", (e) => {
      e.preventDefault();
      lookupLink();
    });
  }
  showLink(code, sent);
}
// "k7q4m2" -> "K7Q-4M2" while typing; only the code alphabet's characters are kept.
function formatUserCode(value) {
  const raw = String(value || "").toUpperCase().replace(/[^A-Z0-9]/g, "").slice(0, 6);
  return raw.length > 3 ? `${raw.slice(0, 3)}-${raw.slice(3)}` : raw;
}
let linkSeq = 0;
function showLink(code, sent) {
  const seq = ++linkSeq;
  const input = $("#link-code"), error = $("#link-error"), confirm = $("#link-confirm"), form = $("#link-form");
  form.hidden = false;
  confirm.hidden = true;
  error.textContent = "";
  input.value = formatUserCode(code);
  if (input.value.length === 7 || sent) lookupLink(seq);
  else focusWhenSettled(input);
}
async function lookupLink(seq = linkSeq) {
  const input = $("#link-code"), error = $("#link-error"), button = $("#link-form button[type=submit]");
  const code = formatUserCode(input.value);
  error.textContent = "";
  if (code.length !== 7) {
    error.textContent = "Enter the 6-character code shown on your TV.";
    return;
  }
  button.disabled = true;
  try {
    const req = await api("/api/auth/device/lookup", { method: "POST", json: { user_code: code } });
    if (seq !== linkSeq) return;
    linkConfirm(code, req);
  } catch (ex) {
    if (seq === linkSeq) error.textContent = ex.message;
  } finally {
    button.disabled = false;
  }
}
function linkConfirm(code, req) {
  const box = $("#link-confirm"), form = $("#link-form");
  const error = h("p", { class: "form-error", role: "alert" });
  const decide = async (approve) => {
    error.textContent = "";
    for (const b of $$("button", box)) b.disabled = true;
    try {
      await api(`/api/auth/device/${approve ? "approve" : "deny"}`, { method: "POST", json: { user_code: code } });
      linkDone(req, approve);
    } catch (ex) {
      error.textContent = ex.message;
      for (const b of $$("button", box)) b.disabled = false;
    }
  };
  const minutes = Math.max(1, Math.round(req.expires_in / 60));
  box.replaceChildren(
    h("span", { class: "link-icon" }, icon("tv")),
    h("h1", {}, "Sign in this device?"),
    h("p", { class: "link-device" }, h("strong", {}, req.client)),
    h("p", { class: "muted small" }, `Asked ${fmtAgo(req.requested_at).toLowerCase()}${req.client_ip ? ` from ${req.client_ip}` : ""} · code ${code} · expires in ${minutes} min`),
    h("p", { class: "muted" }, `It will be signed in as ${state.username}, with your list and progress, until you sign it out in Settings.`),
    h("p", { class: "link-warning" }, icon("shield"), h("span", {}, "Only approve a code that is on your own TV’s screen right now.")),
    error,
    h("div", { class: "modal-actions" },
      h("button", { class: "btn btn-secondary", type: "button", onclick: () => decide(false) }, "Deny"),
      h("button", { class: "btn btn-primary", type: "button", onclick: () => decide(true) }, "Sign in")),
  );
  form.hidden = true;
  box.hidden = false;
  focusWhenSettled($("button.btn-primary", box)); // after the page's own focus move, on a cold start too
}
function linkDone(req, approved) {
  const box = $("#link-confirm");
  box.replaceChildren(
    h("span", { class: `link-icon ${approved ? "is-ok" : ""}` }, icon(approved ? "check" : "x")),
    h("h1", {}, approved ? "Signed in" : "Declined"),
    h("p", { class: "muted" }, approved
      ? `${req.client} continues on its own in a few seconds.`
      : `${req.client} was not signed in.`),
    h("div", { class: "modal-actions" },
      h("button", { class: "btn btn-secondary", type: "button", onclick: () => { location.hash = "/link"; showLink(""); } }, "Link another"),
      h("a", { class: "btn btn-primary", href: "#/home" }, "Done")),
  );
}
