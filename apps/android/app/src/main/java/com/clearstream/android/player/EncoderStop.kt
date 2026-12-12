package com.clearstream.android.player

import com.clearstream.android.api.DamageReport
import kotlin.math.abs
import kotlin.math.floor

/**
 * Day 6 (docs/PLAY-NOW.md "Day 6"): day 5's server ends a session whose encoder stopped with an error after writing
 * part of the film (a damaged spot, a killed or out-of-memory ffmpeg) and says so: 404 with `X-Clearstream-Ended:
 * encoder`. As the web player: what is held plays first, then the film starts again once at the spot, saying what
 * happened, never "Reconnecting…". A second stop within [AGAIN] s of film of the first is the copy. One stop is not
 * damage (a killed encoder is no damaged file); the web player's repair chain (re-encode, skips) is not repeated here.
 */
object EncoderStop {
    /** Seconds of film between two stops that make them one damaged spot (the web player's ENCODER_AGAIN). */
    const val AGAIN = 30.0

    /** How far the damage card's way out skips. */
    const val SKIP = 60.0

    enum class Act { NONE, RESTART, DAMAGED }

    /**
     * [stop]: where the encoder stopped; [at]: where the film is; [last]: where the last stop was (null when none, or
     * for a file still downloading, which only starts again: its encoder waits on pieces). Near the film's end
     * nothing is done: it ends there.
     */
    fun decide(stop: Double, at: Double, last: Double?, duration: Double): Act = when {
        duration > 0 && at >= duration - maxOf(10.0, duration * 0.02) -> Act.NONE
        last != null && abs(stop - last) < AGAIN -> Act.DAMAGED
        else -> Act.RESTART
    }

    fun words(stop: Double) = "Your library stopped preparing the film at ${clock(stop)}. Starting it again…"

    fun damaged(spot: Double) = "This copy is damaged around ${clock(spot)}."

    fun damagedDetail(spot: Double) = "${damaged(spot)} Your library stopped preparing the film there twice."

    /**
     * Day-6 review 3 (docs/PLAY-NOW.md "Day 6 review fixes (client)"): the start again after a stop at [last] was
     * refused by `/hls` with 422 (openSession has already tried the forced conversion): the server can't convert
     * the film from that spot, so the copy is damaged there. It used to say "Can't play this right now", or on the
     * greedy feed "Reconnecting…" for two minutes and then blame Tailscale. [last] null: no stop is being restarted,
     * and a 422 is the start's own error.
     */
    fun refused(status: Int, last: Double?): Boolean = last != null && status == 422

    /** The card's words for [refused]: one stop, and a restart the NAS can't convert (never "twice"). */
    fun refusedDetail(spot: Double) = "${damaged(spot)} Your library stopped preparing the film there, and can't convert it from that point."

    /** What a failed renewal of the greedy feed's session (`rebaseSession`) does next. */
    enum class Rebase { RETRY, DAMAGED, CARD, STOPPED }

    /**
     * Day 7 (day-6 review limit): [status] of the failed `/hls` or playlist ask while the greedy feed renews its
     * session; [last] as in [refused]. A stop being restarted and refused is [Rebase.DAMAGED]. Unreachable (0), busy
     * (5xx) or "too many requests" (429, 408) retry as "Reconnecting…". Any other answer came from a server that is
     * there (422: it can't play this copy from here; 409: the screen limit; 404: the file is gone), so it is
     * [Rebase.CARD], the plain error card at once. It used to reconnect for 120 s and then say "Can't reach your
     * Clearstream server. Check Tailscale", which was untrue.
     *
     * Day-7 review: only `/hls`'s 404 says the file is gone. [playlist]: the new session's playlist ask failed, and
     * its 404 is that session ending: stopped for another screen ([stopped], its `X-Clearstream-Stopped`), which is
     * [Rebase.STOPPED] (start again at once, as restartStopped: the start's answer shows), or reaped, a new session
     * ([Rebase.RETRY]).
     */
    fun rebase(status: Int, last: Double?, playlist: Boolean = false, stopped: Boolean = false): Rebase = when {
        refused(status, last) -> Rebase.DAMAGED
        playlist && status == 404 -> if (stopped) Rebase.STOPPED else Rebase.RETRY
        status == 0 || status >= 500 || status == 429 || status == 408 -> Rebase.RETRY
        else -> Rebase.CARD
    }

    /** The card's words for a 422 with no stop being restarted: the NAS can't play this copy from [at]. */
    fun cantPlayFrom(at: Double) = "Your library can't play this copy from ${clock(at)}."

    /**
     * Day 7: the damage card's report to library health, as the web player's and the TV app's: the card's [spot] in
     * whole seconds (the clock it shows), trigger "encoder", and whether it stopped twice or the start again was
     * [refused]. [mode] is the server's playback mode, [agent] cut to the 160 characters the server logs.
     */
    fun report(spot: Double, refused: Boolean, mode: String, greedy: Boolean, agent: String) = DamageReport(
        event = "damaged", damagedAt = floor(maxOf(0.0, spot)).toInt(), trigger = "encoder",
        reason = if (refused) "encoder_refused" else "encoder_twice", mode = mode, native = true, engine = "exoplayer",
        greedy = greedy, position = spot, agent = agent.take(160),
    )

    /** Where "Skip ahead 1 minute" goes, or null when that is within the film's last 10 s. */
    fun skipTo(spot: Double, duration: Double): Double? = (spot + SKIP).takeIf { duration <= 0 || it < duration - 10 }
}

/**
 * The conversion couldn't read this copy's sound (day 5's server, transcode AUDIO_STAGES): the `/hls` answer's or
 * `/stats`' `audio`. The web player's words; null for anything else (a readable soundtrack, an older server).
 */
fun soundNote(value: String?): String? = when (value) {
    "silent" -> "This copy’s sound couldn’t be read"
    "other" -> "This soundtrack couldn’t be read. Playing another one"
    else -> null
}
