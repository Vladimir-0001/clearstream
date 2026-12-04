// Settings → Devices → Connect your phone (docs/IPHONE-APP.md): this server's address as a QR code for the iPhone app's
// Scan QR. settings.js imports it on the button's press. The server draws the code (app/qr.py) and words it; only the
// address is in it, never a sign-in. The app's helpers it uses come with the call.
try {
  const sheet = new CSSStyleSheet();
  sheet.replaceSync(`.phone-qr{display:block;width:min(240px,70vw);margin:8px auto;border-radius:8px}
.phone-address{text-align:center;font-weight:600;overflow-wrap:anywhere}`);
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
} catch { /* an older browser: the plain layout */ }
export default async function phone({ h, api, toast }) {
  let body;
  try {
    body = await api(`/api/app/pair?address=${encodeURIComponent(location.origin)}`);
  } catch (ex) {
    return toast(ex.message, "error");
  }
  const n = body.modules.length, ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg"), path = document.createElementNS(ns, "path");
  // 4 modules of quiet zone around the code, light, as scanners need.
  svg.setAttribute("viewBox", `-4 -4 ${n + 8} ${n + 8}`);
  svg.setAttribute("class", "phone-qr");
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", `QR code of ${body.address}`);
  const back = document.createElementNS(ns, "rect");
  for (const [k, v] of Object.entries({ x: -4, y: -4, width: n + 8, height: n + 8, fill: "#fff" })) back.setAttribute(k, v);
  path.setAttribute("d", body.modules.map((row, y) => [...row].map((c, x) => (c === "1" ? `M${x} ${y}h1v1h-1z` : "")).join("")).join(""));
  svg.append(back, path);
  const close = h("button", { class: "btn btn-primary", type: "button", onclick: () => dialog.close() }, "Done");
  const dialog = h("dialog", { class: "modal" }, h("div", { class: "modal-body" }, h("h2", {}, body.title), svg,
    h("p", { class: "phone-address" }, body.address), h("ol", {}, ...body.steps.map((s) => h("li", {}, s))),
    h("p", { class: "muted small" }, body.note), h("div", { class: "modal-actions" }, close)));
  dialog.addEventListener("close", () => dialog.remove());
  document.body.append(dialog);
  dialog.showModal();
  close.focus();
}
