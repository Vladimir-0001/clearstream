// A card the server has not tinted yet (docs/UI.md "Day 34: a glow that always answers"): on the first hover, focus or
// press, its own poster is read once through the same-origin art route (the poster itself is cross-origin, so a canvas
// on it is tainted), shrunk to 8x12, and given the four colours the server would give it (app/arttint.py: tint_from_pixels,
// glow, calm). Until then, or if the poster cannot be read, the card shows the neutral glow it was built with.
const have = new Map(), failed = new Map(); // poster url -> tint (a promise) / when it could not be read, for this page's life
const hls = (h, l, s) => {
  const q = l < 0.5 ? l * (1 + s) : l + s - l * s, p = 2 * l - q;
  return [h + 1 / 3, h, h - 1 / 3].map((t) => { t = (t + 1) % 1; return t < 1 / 6 ? p + (q - p) * 6 * t : t < 0.5 ? q : t < 2 / 3 ? p + (q - p) * (2 / 3 - t) * 6 : p; });
};
const hex = (rgb) => rgb.map((c) => Math.round(c).toString(16).padStart(2, "0")).join("");
function glow(rgb) {
  const [r, g, b] = rgb.map((c) => c / 255), mx = Math.max(r, g, b), mn = Math.min(r, g, b), d = mx - mn, sat = mx ? d / mx : 0;
  const hue = d ? ((mx === r ? ((g - b) / d + 6) % 6 : mx === g ? (b - r) / d + 2 : (r - g) / d + 4) / 6) : 0;
  const colour = Math.min(1, Math.max(0, (sat - 0.03) / 0.45)) * Math.min(1, mx / 0.12);
  const light = (0.2 + 0.36 * mx ** 0.5) * (0.62 + 0.38 * Math.max(colour, mx ** 2));
  return hls(hue, light, 0.75 * colour * Math.min(1, Math.max(0.7, mx / 0.2))).map((c) => c * 255);
}
function calm(rgb) {
  const [r, g, b] = rgb.map((c) => c / 255), mx = Math.max(r, g, b), mn = Math.min(r, g, b), l = (mx + mn) / 2;
  const s = mx === mn ? 0 : (mx - mn) / (l <= 0.5 ? mx + mn : 2 - mx - mn);
  const w = Math.min(1, Math.max(0, (0.36 - l) / 0.14)) * Math.min(1, Math.max(0, 1 - (s - 0.08) / 0.14));
  return rgb.map((c, i) => c + ([140, 133, 125][i] - c) * w);
}
async function read(url) {
  for (let tries = 0; tries < 4; tries++) {
    const res = await fetch(`/api/entertainment/art?${new URLSearchParams({ u: url, w: 185 })}`, { redirect: "manual" }).catch(() => null);
    if (res?.ok) { // a miss answers a redirect to the host while it is made: ask again a little later
      const bitmap = await createImageBitmap(await res.blob()); // whole: WebKit ignores resize options
      const cv = document.createElement("canvas");
      cv.width = 8;
      cv.height = 12;
      const cx = cv.getContext("2d", { willReadFrequently: true });
      cx.imageSmoothingQuality = "high";
      cx.drawImage(bitmap, 0, 0, 8, 12); // the canvas does the shrinking
      bitmap.close();
      const px = cx.getImageData(0, 0, 8, 12).data, sum = [0, 1, 2, 3].map(() => [0, 0, 0, 0]);
      for (let y = 0; y < 12; y++) for (let x = 0; x < 8; x++) {
        if (x && x < 7 && y && y < 11) continue; // the edge cells of each quarter
        const q = sum[(y >= 6 ? 2 : 0) + (x >= 4 ? 1 : 0)], at = (y * 8 + x) * 4;
        for (let i = 0; i < 3; i++) q[i] += px[at + i];
        q[3]++;
      }
      return sum.map((q) => hex(calm(glow([q[0] / q[3], q[1] / q[3], q[2] / q[3]])))).join("-");
    }
    if (res?.type !== "opaqueredirect") return "";
    await new Promise((done) => setTimeout(done, 1500 * (tries + 1)));
  }
  return "";
}
export async function sample(card, title) {
  if (!/^https?:/i.test(title.poster ?? "") || failed.get(title.poster) > Date.now() - 6e5) return; // an unreadable one is not asked again for 10 minutes
  if (!have.has(title.poster)) have.set(title.poster, read(title.poster).catch(() => ""));
  const tint = await have.get(title.poster);
  if (!tint) {
    have.delete(title.poster);
    failed.set(title.poster, Date.now());
  }
  else if (card.isConnected) tint.split("-").forEach((c, i) => card.style.setProperty(`--c${i}`, `#${c}`));
}
