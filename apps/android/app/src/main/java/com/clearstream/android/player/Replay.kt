package com.clearstream.android.player

/**
 * Day 11 (docs/PLAY-NOW.md "Day 11: apps"): Replay is the film's 0:00, the web player's day-10 rule
 * (docs/IOS-PLAYBACK.md "Day 10: player" item 1).
 *
 * - Play at the end ([PlaybackController.togglePlay]) seeked to 0:00 and then flipped `playWhenReady`. ExoPlayer keeps
 *   `playWhenReady` true at its end, so the flip paused the replay at 0:00, and a second press was needed.
 * - The media session's play (notification, lock screen, a headset) seeks ExoPlayer to its own 0:00. On an event load
 *   (a file still downloading) that is where the load began, not the film's 0:00, and the first save then wrote that
 *   point back as the place to resume. D11-7b: that play is caught in the ended state ([SessionPlayer]); day 11's guess
 *   from the position (`reload`: back under 500 ms) never fired on a device, where the seek landed 6 s in.
 */
object Replay {
    /** endedEarly's bound, as the web player: an end within max(10 s, 2 %) of the film's end is a real one. */
    fun realEnd(at: Double, total: Double): Boolean = total > 0 && at >= total - maxOf(10.0, total * 0.02)

    /**
     * What Play does: seek to the film's 0:00 first ([fromStart]), and the player's new `playWhenReady` ([play]).
     * [again] (day 11 review, D11-16): a new load from where the player was stopped, playing.
     */
    data class Press(val fromStart: Boolean, val play: Boolean, val again: Boolean = false)

    /**
     * At the end ([ended]), Play replays and plays; elsewhere it toggles, as before. D11-16: after a stop from outside
     * the app ([stoppedOutside]: the player idle, PlaybackController.sessionStopped) it starts again there and plays.
     * The toggle alone set `playWhenReady`, which an idle player ignores: Play did nothing, and the first press even
     * turned it false (the stop keeps it true).
     */
    fun press(ended: Boolean, playWhenReady: Boolean, stoppedOutside: Boolean = false): Press = when {
        stoppedOutside -> Press(fromStart = false, play = true, again = true)
        ended -> Press(fromStart = true, play = true)
        else -> Press(fromStart = false, play = !playWhenReady)
    }
}
