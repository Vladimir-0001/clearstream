package com.clearstream.android.player

/**
 * Day 10 (docs/PLAY-NOW.md "Day 10: apps"; the web player's day-9 rule, docs/IOS-PLAYBACK.md "Day 9: closing without
 * saying goodbye"): leaving the app with the film paused. The NAS held the session, its place among the account's
 * screens, its encoder and any GPU `low` until its 75 s park. Now the app parks it as it goes (`POST …/park`), and its
 * next request for the session revives it under the same id.
 */
object Leave {
    /** How long after coming back a reconnect is the leave's, not a lost connection (the web's `LEFT_GRACE_MS`). */
    const val GRACE_MS = 5_000L

    /** The leave's words (the web's `LEFT_WORDS`). */
    const val WORDS = "Loading this part again…"

    private const val RECONNECTING = "Reconnecting…"

    /**
     * Park the session as the app leaves? Only a native-VOD session ([timeline] "vod": the NAS can revive one; an event
     * session can't be, and its own 75 s rule ends it), only with the film paused (a film playing on in the background
     * is a session in use; Picture in Picture never gets here: PlaybackController.left), and once a leave
     * ([parkedFor]: the session this leave parked).
     */
    fun parks(mode: Mode, session: String?, timeline: String?, parkedFor: String?, playWhenReady: Boolean): Boolean =
        mode == Mode.VOD && session != null && timeline == "vod" && parkedFor != session && !playWhenReady

    /**
     * The words for [text] at [now]: within [GRACE_MS] of coming back ([backAt], elapsed-realtime ms; null before any
     * return), "Reconnecting…" is the leave's: the session ended because the app was away, not because the
     * connection was lost. A real outage later still says "Reconnecting…".
     */
    fun words(text: String, backAt: Long?, now: Long): String =
        if (text == RECONNECTING && backAt != null && now - backAt in 0 until GRACE_MS) WORDS else text
}
