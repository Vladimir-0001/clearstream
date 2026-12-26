// Before the stylesheets, so a network change that loses app.js or CSS can still offer a retry.
// A slow session, failed artwork or an optional script must never interrupt a working player.
(() => {
  let failed = false;
  window.addEventListener?.("error", ({target}) => {
    if (!failed && target.matches?.("[data-core]")) {
      failed = true;
      const show = () => {
        const dialog = document.getElementById("boot-retry");
        // Initial routing closes open dialogs when the module loads but a stylesheet failed.
        dialog.onclose = show;
        dialog.querySelector("button").onclick = () => location.reload();
        dialog.showModal();
      };
      if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", show);
      else show();
    }
  }, true);
  try {
    sessionStorage.csl ? document.documentElement.classList.add("warm") : (sessionStorage.csl = 1);
  } catch { /* storage off: it plays, as a cold start */ }

  // Prefetch only the session and a shared title while the app downloads (FRONTEND-PERFORMANCE.md).
  const stops = new Map(), responses = new Map();
  window.__boot = { at: Date.now(), responses, stops };
  const get = (path, stop) => {
    const t = stop && setTimeout(() => stop.abort(), 40000);
    if (stop) stops.set(path, stop);
    const done = () => { if (stop) { clearTimeout(t); stops.delete(path); } };
    const response = fetch(path, { headers: { Accept: "application/json" }, credentials: "same-origin", signal: stop?.signal });
    response?.then?.(done, done);
    responses.set(path, response);
  };
  get("/api/auth/session", typeof AbortController === "function" && new AbortController());
  try {
    const [path, query] = location.hash.split(/\?(.*)/);
    const title = path.match(/^#\/?title\/(.+)$/);
    const wanted = title ? decodeURIComponent(title[1]) : new URLSearchParams(query).get("title");
    const id = wanted?.match(/^(?:movie|series)\/(.+)$/)?.[1];
    if (id && encodeURIComponent(id) === id) get("/api/entertainment/title/" + wanted);
  } catch { /* An odd URL: app.js handles it. */ }
})();
