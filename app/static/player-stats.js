// Formatting only, loaded on the first request for playback stats. Values are sampled on every tick.
export default function statsRows({ $, item, info, p, tally, el, stage, hlsClient, hlsSession, feed, total, now, qualityCan, inPip, canPip,
    hevc, nativeHls, mbps, fmtBytes, fmtClock, healthLine, STATS_MODES, STATS_ENCODERS, STATS_READY, waiting }) {
  const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
  // Seconds buffered behind and ahead of the playhead, in the range that holds it.
  const bufferAround = (t) => {
    for (let i = 0; i < el.buffered.length; i++)
      if (t >= el.buffered.start(i) - 0.25 && t <= el.buffered.end(i)) return [Math.max(0, t - el.buffered.start(i)), el.buffered.end(i) - t];
    return [0, 0];
  };
  const v = info.video, a = info.audio[p.audio], s = tally.server, q = el.getVideoPlaybackQuality?.(),
    delivery = p.mode === "direct" ? "the file" : hlsClient ? (p.greedy ? "hls.js, greedy" : "hls.js")
      : hlsSession ? "Apple’s HLS player" : "MP4",
    [behind, ahead] = bufferAround(el.currentTime || 0),
    frag = tally.frags.at(-1),
    saved = feed && total() ? feed.ranges().reduce((sum, [from, to]) => sum + Math.max(0, to - from), 0) : 0,
    d = info.downloading;
  return [
    ["Title", `${$("#player-title").textContent} (#${item.id})`],
    ["Playback", `${STATS_MODES[p.mode] || p.mode}${p.force ? ", forced re-encode" : ""}, via ${delivery}`],
    ["Why", p.force ? "This browser refused the copy" : info.reason],
    waiting && ["Waiting", waiting], // the status line's facts (docs/CALM.md): the numbers behind a stall
    qualityCan() && ["Quality", p.low ? (p.pick === "low" ? "Lower" : "Lower, slow link") : "Auto"], // day 8
    v && ["Video", [v.codec, v.pix_fmt, v.width && `${v.width}×${v.height}`].filter(Boolean).join(" · ")],
    a && ["Audio", [a.codec, a.channels && `${a.channels} ch`, a.language, a.title].filter(Boolean).join(" · ")],
    ["Encoder", p.mode === "direct" ? "None"
      : s ? `${STATS_ENCODERS[s.encoder] || s.encoder || "Starting"} · ${s.timeline === "vod" ? "whole-film timeline" : "live timeline"}`
      : p.mode === "transcode" || p.force ? "Converting" : "Copying"],
    el.videoWidth && ["Picture", `${el.videoWidth}×${el.videoHeight}${tally.fps ? ` · ${tally.fps.toFixed(tally.fps < 10 ? 1 : 0)} fps` : ""}`],
    ["Screen", `${stage.clientWidth}×${stage.clientHeight} at ${globalThis.devicePixelRatio || 1}x`],
    q && ["Frames", `${q.droppedVideoFrames} dropped of ${q.totalVideoFrames}${q.totalVideoFrames ? ` (${((100 * q.droppedVideoFrames) / q.totalVideoFrames).toFixed(2)}%)` : ""}`],
    ["Bitrate", tally.bitrate ? mbps(tally.bitrate)
      : p.mode === "direct" && total() && item.size ? `${mbps((item.size * 8) / total())} average` : "Measuring…"],
    hlsClient && !p.greedy && Number.isFinite(hlsClient.bandwidthEstimate) && ["Network", `${mbps(hlsClient.bandwidthEstimate)} estimated`],
    ["Copy", d ? `${Math.round(d.fraction * 100)}% · ${d.holder}` : "In your library"],
    ["PiP", inPip() ? "On" : canPip() ? "Offered" : "No"],
    frag && ["Last fragment", `${fmtBytes(frag.bytes)} in ${Math.round(frag.ms)} ms${frag.duration ? ` (${frag.duration.toFixed(1)} s)` : ""}`],
    ["Buffer", `${ahead.toFixed(1)} s ahead · ${behind.toFixed(1)} s behind`],
    feed && ["Saved on device", `${fmtClock(saved)} of ${fmtClock(total())}`],
    s && ["Server", `${plural(s.ahead, "segment")} ready ahead (${s.ahead * s.segment_seconds} s)${s.running ? (s.paused ? ", resting" : "")
      : s.exit === 0 ? ", encoder finished" : s.exit == null ? "" : `, encoder stopped (exit ${s.exit})`}`],
    ["Position", `${fmtClock(now())} of ${fmtClock(total())} · ${el.playbackRate}x${p.offset ? ` · starts at ${fmtClock(p.offset)}` : ""}`],
    ["State", `${el.paused ? "Paused" : "Playing"} · ${STATS_READY[el.readyState] || el.readyState} · ${plural(tally.stalls, "stall")} · ${plural(tally.loads, "load")}`],
    tally.error[0] && ["Errors", tally.error.join(" · ")],
    p.health && ["This copy", healthLine(p.health)], // the library health check (never a banner at the start)
    hlsSession && ["Session", hlsSession.slice(0, 8)],
    ["Device", [hevc && "HEVC", nativeHls && "native HLS", globalThis.ManagedMediaSource ? "ManagedMediaSource" : globalThis.MediaSource && "MediaSource",
      globalThis.ReactNativeWebView && "iPhone app"].filter(Boolean).join(" · ") || "Basic video only"],
    ["Version", $('script[src*="app.js"]')?.src.split("v=")[1]],
  ].filter(Boolean);
}
