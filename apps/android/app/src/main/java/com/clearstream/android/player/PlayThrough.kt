package com.clearstream.android.player

import androidx.media3.common.C
import androidx.media3.common.util.UnstableApi
import androidx.media3.exoplayer.upstream.DefaultLoadErrorHandlingPolicy
import androidx.media3.exoplayer.upstream.LoadErrorHandlingPolicy

/**
 * Day 23 (docs/STREAMING.md "Day 22: P0", docs/PLAY-NOW.md "Day 23: Get & play on Android" item 3): buffered film plays
 * through a NAS drop, and a NAS that is back is asked again within [MAX_GAP_MS]. Media3 already plays its buffer: a load
 * error reaches [androidx.media3.common.Player.Listener.onPlayerError] only once a renderer has nothing left to play
 * (ExoPlayerImplInternal.doSomeWork, 1.5.1). What it didn't do is ask again soon: its retries come 0, 1, 2, 3, 4, then
 * every 5 s, and the greedy feed's after a dropped connection 0.5 s doubling to 8 s, so a NAS back mid-buffer waited up to
 * 5-8 s for its next ask, the web's hls.js problem the day-22 P0 fixed with 1 s then 2 s.
 */
object PlayThrough {
    const val MAX_GAP_MS = 2_000L

    /** The greedy feed's wait after its [attempt]-th dropped connection in a row: 0.5 s, 1 s, then every 2 s. */
    fun feedBackoff(attempt: Int): Long = minOf(MAX_GAP_MS, 500L shl minOf(attempt, 5))

    /** Media3's own delay ([default], ms or [C.TIME_UNSET] for "don't retry") with the gap capped at [MAX_GAP_MS]. */
    fun retryDelay(default: Long): Long = if (default == C.TIME_UNSET) C.TIME_UNSET else minOf(default, MAX_GAP_MS)

    /**
     * Media3's default policy, with [retryDelay]. The retry count before an error may end the load stays Media3's (3), so
     * a film whose buffer has run dry still meets its error, and the reconnect, as soon as before.
     */
    @androidx.annotation.OptIn(markerClass = [UnstableApi::class])
    class Policy : DefaultLoadErrorHandlingPolicy() {
        override fun getRetryDelayMsFor(loadErrorInfo: LoadErrorHandlingPolicy.LoadErrorInfo): Long =
            retryDelay(super.getRetryDelayMsFor(loadErrorInfo))
    }
}
