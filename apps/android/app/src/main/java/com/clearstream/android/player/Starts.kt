package com.clearstream.android.player

import com.clearstream.android.api.StartReport

/**
 * Day 8 (docs/PLAY-NOW.md "Day 8: apps"): the "start" diagnostic, sent at a viewing's first picture as the web player,
 * the TV and the Roku send theirs (`POST /api/media/{id}/diagnostic`, the server's PlaybackDiagnostic), so Android's
 * starts are counted with theirs. ExoPlayer is the engine ("exoplayer", as the damage report names it).
 */
object Starts {
    /**
     * [retried]: Day 13 (D12-13, docs/PLAY-NOW.md "Day 13: apps" item 3): the decoder failure's code name when this
     * start is the NAS's conversion asked for after it ([DecoderRetry]). The report then says so (`reason`
     * "decoder_retry", `error` the code), so the server's log tells the retry from a plain start.
     */
    fun report(mode: String, greedy: Boolean, stored: Int?, position: Double, audioTracks: Int, agent: String,
               retried: String? = null) = StartReport(
        event = "start", mode = mode.take(32), native = true, engine = "exoplayer", greedy = greedy,
        cachedFragments = stored?.takeIf { greedy }, position = maxOf(0.0, position), audioTracks = audioTracks,
        agent = agent.take(160), reason = RETRY_REASON.takeIf { retried != null }, error = retried?.take(160),
    )

    const val RETRY_REASON = "decoder_retry"

    /**
     * D12-13: the mode that plays. playback-info's `mode` is the NAS's plan for the file ("remux": its video copied),
     * but a session asked with `force` (the decoder retry, or after a 422 for the copy) is the NAS's conversion of
     * video and sound (`transcode.FORCED`). The server's log said `diag_mode=remux` while a conversion played.
     */
    fun mode(planned: String, forced: Boolean): String = if (forced && planned != "direct") "transcode" else planned
}
