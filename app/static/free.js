// Day 32 (docs/FREE-FILMS.md): free films, the ones a fresh install can play before anything is downloaded.
// app.js imports this only when the server's Home or availability answer carries `free` (a new install with the
// feature on), so every other install never downloads it. Its words and licences are the server's (app/freefilms.py);
// this file lays out Home's shelf and keeps Play's wait calm while a film is fetched over HTTPS.
try {
  const sheet = new CSSStyleSheet();
  sheet.replaceSync(".free-note{margin:-.25rem 0 .75rem;font-size:.875rem}.free-note a{color:inherit}");
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
} catch { /* an older browser: the shelf's own look */ }

const mb = (n) => `${Math.round(n / 1048576)} MB`;
const WORDS = "Getting the film from the Internet Archive…";

// Home's shelf: each card says "Free" on its poster and its licence under it; the line below the heading says where
// the films come from, with the archive's own page.
export function freeShelf(data, { shelf, titleCard, h }) {
  const row = shelf(data.title, data.films.map((f) => titleCard({ ...f, ribbon: f.state === "ready" ? "Ready to play" : "Free" })));
  row.classList.add("free-shelf");
  // The source is named once: its name in the server's own sentence is the link.
  const [before, after = ""] = data.text.split(data.source_name || "Internet Archive");
  const note = h("p", { class: "muted free-note" }, before, h("a", { href: data.source_url, target: "_blank", rel: "noopener" }, data.source_name || "Internet Archive"), after);
  const head = row.querySelector(".shelf-head");
  head ? head.after(note) : row.prepend(note);
  return row;
}

// Play's wait for a free film: ask for it, show how far it is, and say when it is in the library. True when it
// is; false after it said why not (`fail`: words, and a Try again) or when the viewer closed the player.
export async function fetchFree(offer, { say, fail, alive, api }) {
  say(WORDS, { calm: true, words: [`Free · ${offer.licence}`, mb(offer.size)] }); // a fetch going as it should (#1127)
  try {
    let s = await api(`/api/free/${offer.id}/fetch`, { method: "POST" });
    while (s.state === "fetching") {
      say(WORDS, { calm: true, pct: s.pct, words: [`Free · ${offer.licence}`, `${s.pct}% of ${mb(offer.size)}`] });
      await new Promise((resolve) => setTimeout(resolve, 1000));
      if (!alive()) return false;
      s = await api(`/api/free/${offer.id}`);
    }
    if (s.state === "ready") return true;
    if (alive()) fail(s.words || "The film couldn’t be fetched just now. Try again.", true);
  } catch (ex) {
    if (alive()) fail(ex.message, true, null, ex);
  }
  return false;
}
