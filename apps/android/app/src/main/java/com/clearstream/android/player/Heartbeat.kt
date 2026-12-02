package com.clearstream.android.player

import com.clearstream.android.api.HlsSession
import com.clearstream.android.api.SessionBeat

/**
 * Day 9 Android fixes (D9-2, docs/PLAY-NOW.md "Day 9: Android fixes"): after a server restart, a film already saved
 * whole on the device kept its dead session. The heartbeat got 404 every 10 s, read it as nothing to say, and only a
 * fragment ask renews a session, so the server stopped counting this screen (a third screen could then start). A
 * heartbeat's plain 404 ([SessionBeat.gone]) now opens a new session at the current point for a greedy feed
 * (PlaybackController.renewQuietly); the stopped-for-another-screen and encoder 404s keep their own ways.
 */
object Heartbeat {
    fun renews(beat: SessionBeat, mode: Mode, feed: Boolean, refused: Boolean): Boolean =
        beat.gone && beat.stopped == null && beat.ended == null && mode == Mode.VOD && feed && !refused

    /** A quiet renewal that failed with [status] is asked again at the next heartbeat: unreachable or busy. */
    fun askAgain(status: Int): Boolean = status == 0 || status == 503

    /**
     * Day 10 Android fixes (D10-4): what a quiet renewal says. Nothing, unless the new session stopped another of the
     * account's screens: then the server's `replaced` words ("Started here. Playback on your other screen (…) was
     * stopped: …"), as any start says them. Before, the renewal stopped that screen with no word here. Day 14: its
     * "started 50 s ago" as a clock time, "started at 03:10" ([ScreensCard.replacedWords]), as the screens card says.
     */
    fun renewalNote(opened: HlsSession, nowMs: Long = System.currentTimeMillis(), h24: Boolean = false,
                    zone: java.util.TimeZone = java.util.TimeZone.getDefault(), locale: java.util.Locale = java.util.Locale.getDefault()): String? =
        opened.replaced?.takeIf { it.isNotBlank() }?.let { ScreensCard.replacedWords(it, nowMs, h24, zone, locale) }
}
