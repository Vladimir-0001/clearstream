// Bug 234: one small word for the picture a screen shows now ("S1 E5 • Flawless"), modelled on a music
// app's "Lossless" tag after the artist. Shared by the web app, the Home Screen app and the TV app (Chrome 53: ES2016 only, no
// async, no optional chaining, no object spread, no DOM). The TV page loads it as /static/quality-rating.js.
//
// The word comes from the picture's size: 4K = Flawless, 1440p and 1080p = Good, 720p = Low, 480p and under =
// Bad. Width or height, whichever is larger in class, so a letterboxed 1920x800 film is still 1080p. HDR and Dolby
// Vision are named in the details, never lift the word. Unknown size = no word ("").
//
// The word is size only. Bit rate is shown in the details sheet (Mbps) but never changes the word: frame checks on
// 12-26 found the lowest-rate 1080p files were clean flat animation, so a rate alone calls the wrong files Low. See
// docs/PICTURE.md ("The picture word") before trying a rate again: it needs a real picture-quality measure.
(function (root) {
  "use strict";
  var WORDS = ["Flawless", "Good", "Low", "Bad"];
  var SIZE_NAMES = { 2160: "4K", 1440: "1440p", 1080: "1080p", 720: "720p", 480: "480p", 0: "SD" };
  var REASONS = {
    connection: "Smaller to suit your connection",
    server: "This server can't make a smaller version",
    chosen: "You chose Lower",
  };

  function num(x) {
    var n = typeof x === "string" ? parseFloat(x) : x;
    return typeof n === "number" && isFinite(n) && n > 0 ? n : 0;
  }

  // The size class of a width x height picture: 2160, 1440, 1080, 720, 480, or 0 under 480p (and 0 when unknown).
  function sizeClass(width, height) {
    var w = num(width), h = num(height);
    if (!w && !h) return 0;
    var hc = h >= 1800 ? 2160 : h >= 1260 ? 1440 : h >= 900 ? 1080 : h >= 600 ? 720 : h >= 400 ? 480 : 0;
    var wc = w >= 3200 ? 2160 : w >= 2240 ? 1440 : w >= 1600 ? 1080 : w >= 1100 ? 720 : w >= 700 ? 480 : 0;
    return Math.max(hc, wc);
  }

  function sizeTier(cls) {
    return cls === 2160 ? 0 : cls >= 1080 ? 1 : cls === 720 ? 2 : 3;
  }

  function hdrName(video) {
    if (video.dovi) return "Dolby Vision";
    return video.transfer === "smpte2084" || video.transfer === "arib-std-b67" || video.hdr === true ? "HDR" : "";
  }

  // rate({width, height, bit_rate | mbps, transfer, dovi}) -> {word, tier, top, size, hdr, mbps}.
  // Takes a server plan's video object as it is, or what a player reports for the picture it shows now.
  // word: "Flawless" | "Good" | "Low" | "Bad" | "" (unknown). tier: 0 best .. 3, -1 unknown. top: word === "Flawless".
  function rate(video) {
    var v = video && typeof video === "object" ? video : {};
    var cls = sizeClass(v.width, v.height);
    var known = !!(num(v.width) || num(v.height));
    var tier = known ? sizeTier(cls) : -1;
    var mbps = num(v.mbps) || num(v.bit_rate) / 1e6;
    return {
      word: tier < 0 ? "" : WORDS[tier],
      tier: tier,
      top: tier === 0,
      size: known ? SIZE_NAMES[cls] : "",
      hdr: hdrName(v),
      mbps: mbps ? Math.round(mbps * 10) / 10 : 0,
    };
  }

  // #330 (docs/PICTURE.md "The picture word"): the title line's word when the viewer chose Lower: a picture they asked
  // to be smaller is Low, not Bad. A Bad picture nobody chose still says Bad; the details sheet keeps the plain scale.
  function titleWord(r, chosen) {
    if (!r || !r.word) return "";
    return chosen && r.tier === 3 ? WORDS[2] : r.word;
  }

  // One line of the details sheet: "Flawless · 4K HDR · 18 Mbps". Parts that are unknown are left out.
  function line(r) {
    if (!r || !r.word) return "";
    var parts = [r.word];
    var size = [r.size, r.hdr].filter(Boolean).join(" ");
    if (size) parts.push(size);
    if (r.mbps) parts.push((r.mbps >= 10 ? Math.round(r.mbps) : r.mbps) + " Mbps");
    return parts.join(" · ");
  }

  // The sentence under the two lines when the player shows less than the server has; "" when they match or unknown.
  function reason(server, player, why) {
    if (!server || !player || !server.word || !player.word || player.tier <= server.tier) return "";
    return REASONS[why] || "";
  }

  var api = { rate: rate, line: line, reason: reason, titleWord: titleWord, sizeClass: sizeClass, WORDS: WORDS, REASONS: REASONS };
  root.CSQuality = api;
  if (typeof module === "object" && module.exports) module.exports = api;
})(typeof window !== "undefined" ? window : this);
