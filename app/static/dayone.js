// Day 32 (docs/SOURCES.md "Home on a new install"): Home's hero while this install can't grab yet (no working source,
// or downloads off). The stranger walkthrough of day 31 found Home pushing Get & play on titles a fresh install could
// never fetch. app.js imports this only when the server's Home answer carries `setup`; its words and links are the
// server's (app/grab.py hero), this file lays them out in the hero's own place and classes.
try {
  const sheet = new CSSStyleSheet();
  sheet.replaceSync(`
    .hero.is-setup{min-height:auto;height:auto;background:var(--grain) 0 0/var(--grain-size),radial-gradient(at 0 0,#195361,transparent 70%)}
    .hero.is-setup .hero-desc{display:block;max-width:48ch}
    .hero.is-setup .hero-actions .btn{flex-basis:auto}
    @media(max-width:767px){.hero.is-setup{padding-top:32px}}
  `);
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
} catch { /* an older browser: the hero's own look */ }

export default function dayOne(h, setup) {
  const hero = document.querySelector("#home-hero");
  if (!hero) return;
  hero.className = "hero is-setup";
  hero.setAttribute("aria-busy", "false");
  hero.replaceChildren(h("div", { class: "hero-content" },
    h("h1", { class: "hero-title" }, setup.title),
    h("p", { class: "hero-desc" }, setup.text),
    h("div", { class: "hero-actions" }, ...setup.actions.map((a, i) =>
      h("a", { class: `btn ${i ? "btn-secondary" : "btn-primary"}`, href: a.href }, a.label)))));
}
