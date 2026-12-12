// The rating card (day 36; docs/UI.md "Day 36: ratings"). Lazy: app.js imports it only when /display names a rating, after
// the player has started, so it never touches the first frame. A small card at the player's top left, under the back
// button, with the board's own mark and its words, for 4 s: when the film first plays, and again when it plays after
// being paused for more than 30 minutes. It never takes a click, a focus or a place in the controls, and playback never
// waits for it. Media events don't bubble, so the dialog listens in the capture phase, for whichever <video> is in it.
// Its few rules are adopted as a constructable sheet (the page's CSP allows no inline <style>); without one it stays away.
const SHOWN_MS = 4000, PAUSED_MS = 30 * 60 * 1000;
let sheet;
try {
  sheet = new CSSStyleSheet();
  sheet.replaceSync(".rating-card{position:absolute;z-index:2;left:max(16px,env(safe-area-inset-left));max-width:min(70%,320px);padding:8px 12px;"
    + "border:1px solid rgb(255 255 255/.28);border-radius:8px;background:rgb(10 10 12/.72);color:#fff;pointer-events:none;"
    + "animation:rating-card 4s linear forwards}.rating-card strong{display:block;font-size:1.375rem;line-height:1.2;letter-spacing:.02em}"
    + ".rating-card span{display:block;margin-top:2px;font-size:.8125rem;color:rgb(255 255 255/.75)}"
    + "@keyframes rating-card{0%{opacity:0}6%,88%{opacity:1}100%{opacity:0}}"
    + "@media (prefers-reduced-motion:reduce){.rating-card{animation:none}}");
} catch { sheet = null; /* an older browser: no card */ }

export default function ratingCard(dialog, { certification, descriptors }, shut) {
  if (!sheet || !certification) return;
  if (!document.adoptedStyleSheets.includes(sheet)) document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
  const frame = dialog.querySelector(".player-frame") || dialog;
  let started = false, pausedAt = 0, card = null, timer = 0;
  const hide = () => { clearTimeout(timer); card?.remove(); card = null; };
  const show = () => {
    hide();
    card = document.createElement("div");
    card.className = "rating-card";
    card.setAttribute("role", "status");
    const mark = document.createElement("strong");
    mark.textContent = certification;
    card.append(mark);
    if (descriptors?.length) {
      const words = document.createElement("span");
      words.textContent = descriptors.join(" · ");
      card.append(words);
    }
    // Under the back button and the title, wherever the head puts them.
    const head = frame.querySelector(".player-head .player-back") || frame.querySelector(".player-head");
    const below = head ? head.getBoundingClientRect().bottom - frame.getBoundingClientRect().top + 8 : 72;
    card.style.top = `${Math.max(below, 56)}px`;
    frame.append(card);
    timer = setTimeout(hide, SHOWN_MS);
  };
  const off = () => {
    hide();
    for (const type of ["playing", "pause"]) dialog.removeEventListener(type, on, true);
    dialog.removeEventListener("close", off);
  };
  function on(e) {
    if (shut()) return off(); // this player was closed, or another took its place
    if (e.type === "pause") {
      if (!pausedAt && !e.target.ended) pausedAt = Date.now();
      return;
    }
    const long = pausedAt && Date.now() - pausedAt > PAUSED_MS;
    pausedAt = 0;
    if (!started || long) show();
    started = true;
  }
  for (const type of ["playing", "pause"]) dialog.addEventListener(type, on, true);
  dialog.addEventListener("close", off);
  // Already playing when the name arrives: the first frame was before this; show it now.
  const video = dialog.querySelector("video");
  if (video && !video.paused && !video.ended && video.readyState > 2) on({ type: "playing", target: video });
}
