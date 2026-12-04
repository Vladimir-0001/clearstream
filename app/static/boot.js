// Boot prefetch (docs/FRONTEND-PERFORMANCE.md). A tiny classic script loaded `async` beside app.js, so the session
// check, and the title of a shared "#/…?title=" link, start while the 350 KB app downloads and evaluates instead of
// after it (0.8–1.2 s on a phone). app.js takes these responses once, by exact path, through takePrefetch() in api();
// when this file arrives late or a path differs, app.js just fetches as before. Same-origin file: no CSP change.
(() => {
  // Day 29 round 9 (docs/UI.md): the launch animation plays once a session; a reload or a return in it starts warm.
  try {
    sessionStorage.csl ? document.documentElement.classList.add("warm") : (sessionStorage.csl = 1);
  } catch { /* storage off: it plays, as a cold start */ }
  const get = (path) => {
    const response = fetch(path, { headers: { Accept: "application/json" }, credentials: "same-origin" });
    response.catch(() => {}); // An unused failure isn't an unhandled rejection; app.js still sees it if it takes it.
    return response;
  };
  const boot = (window.__boot = { at: Date.now(), responses: new Map() });
  boot.responses.set("/api/auth/session", get("/api/auth/session"));
  // The title the URL asks for, worked out exactly as parseHash() and syncOverlays() in app.js do.
  try {
    const path = location.hash.replace(/^#\/?/, ""), cut = path.indexOf("?");
    const raw = cut < 0 ? path : path.slice(0, cut);
    const params = new URLSearchParams(cut < 0 ? "" : path.slice(cut + 1));
    const [, overlay, value] = raw.match(/^(title|watch)\/(.+)$/) || [];
    let wanted = params.get("title");
    if (overlay === "title") {
      try { wanted = decodeURIComponent(value); } catch { wanted = value; }
    }
    const [, kind, id] = (wanted || "").match(/^(movie|series)\/(.+)$/) || [];
    // Only a plain id ("tt8100019", "tmdb:603"): a crafted link can't point the prefetch at another API path, and an
    // id that would need encoding is left to app.js (security review, round 2).
    if (kind && encodeURIComponent(id) === id) {
      const url = `/api/entertainment/title/${kind}/${id}`;
      boot.responses.set(url, get(url));
    }
  } catch { /* An odd URL: app.js handles it. */ }
})();
