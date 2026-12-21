package com.clearstream.android.shell

import java.util.Locale

/**
 * Day 38: the pure rules of the native video plane (README "Day 38: the native video plane"). Kept free of Android
 * classes so they run as plain unit tests.
 *
 * Why the plane exists: Chromium (the WebView) takes a decoder's largest height as
 * getSupportedHeightsFor(supportedWidths.upper).upper and skips decoders below the stream's height. On weak TVs that
 * number is tiny (the Nebula's OMX.MS.AVC.Decoder: 544 at width 4096), so 1080p falls to the software decoder and
 * stalls every few seconds, while the same hardware plays 1080p for a native player (isSizeSupported 1920x1080).
 */
object PlaneRules {
    /** Heights the plane asks the hardware about, largest first. */
    val SIZES = listOf(3840 to 2160, 1920 to 1080, 1280 to 720)

    /** Chromium's view: the largest height any hardware AVC decoder offers at its widest width (0 = none). */
    fun webHeight(heightsAtWidest: List<Int>): Int = heightsAtWidest.maxOrNull() ?: 0

    /** A native player's view: the largest of [SIZES] some hardware decoder plays at 30 fps (0 = none). */
    fun hwHeight(plays: (width: Int, height: Int) -> Boolean): Int = SIZES.firstOrNull { (w, h) -> plays(w, h) }?.second ?: 0

    /** What the page reads from planeCaps() (tv-web core.js planeWanted decides). */
    fun capsJson(web: Int, hw: Int): String = "{\"web\":$web,\"hw\":$hw}"

    /** A Media3 PlaybackException code as an HTML MediaError code: 2 network, 3 decode, 4 not supported. */
    fun mediaError(code: Int): Int = when (code) {
        in 3000..3999 -> 4 // the playlist or a segment could not be parsed
        in 4000..4999 -> 3 // the decoder failed
        else -> 2 // IO and everything else: the page's network retry is the right answer
    }

    /** One report to the page: window.__csPlane({c, ev, t, d, p, e, r, b, err}); d = -1 while unknown. */
    fun report(cmd: Int, events: List<String>, t: Double, d: Double, paused: Boolean, ended: Boolean, ready: Int, buffered: Double, err: Int): String {
        val ev = events.joinToString(",") { "\"$it\"" }
        val json = "{\"c\":$cmd,\"ev\":[$ev],\"t\":${n(t)},\"d\":${n(d)},\"p\":$paused,\"e\":$ended,\"r\":$ready,\"b\":${n(buffered)},\"err\":$err}"
        return "window.__csPlane&&window.__csPlane($json)"
    }

    /** The `Referer` the plane's requests carry: the playlist's origin with a bare path (null for anything else). */
    fun referer(url: String): String? {
        val u = runCatching { java.net.URI(url) }.getOrNull() ?: return null
        val scheme = u.scheme?.lowercase()
        if (scheme != "http" && scheme != "https") return null
        if (u.rawUserInfo != null) return null
        val authority = u.rawAuthority ?: return null
        return "$scheme://$authority/"
    }

    private fun n(v: Double) = if (v.isFinite()) String.format(Locale.ROOT, "%.3f", v) else "-1"
}
