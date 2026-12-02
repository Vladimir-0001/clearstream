package com.clearstream.android.player

import android.util.Log
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.media3.exoplayer.analytics.AnalyticsListener

/**
 * Day 16 (D16-3, docs/PLAY-NOW.md "Day 16: Android player"): what moved the picture, in logcat (tag `CSPlay`). Device
 * QA saw a 9.4 s forward skip on the TV emulator with nothing in the log to say whether the player seeked, the stream's
 * timestamps jumped, or the sound's clock ran ahead. Each line is one event, cheap enough to keep: a position jump
 * ([Player.DISCONTINUITY_REASON_SEEK] and the others), a sound sink error (an unexpected timestamp jump in the sound
 * is one), a sound underrun, and dropped video frames.
 */
@UnstableApi
object PlayLog : AnalyticsListener {
    const val TAG = "CSPlay"

    /** The film's clock against the wall's, while it plays ([ClockCheck]); a jump starts it again. */
    val clock = ClockCheck()

    override fun onPositionDiscontinuity(eventTime: AnalyticsListener.EventTime, oldPosition: Player.PositionInfo,
                                         newPosition: Player.PositionInfo, reason: Int) {
        clock.reset()
        Log.i(TAG, "jump reason=$reason from=${oldPosition.positionMs} to=${newPosition.positionMs}")
    }

    /** The player's tick ([PlaybackController]): says so when the film ran faster than the wall ([ClockCheck.FAST]). */
    fun tick(nowMs: Long, position: Double, playing: Boolean, speed: Float) {
        val rate = clock.tick(nowMs, position, playing, speed) ?: return
        if (rate >= ClockCheck.FAST) Log.i(TAG, "clock rate=${"%.2f".format(java.util.Locale.ROOT, rate)} over ${clock.windowMs} ms to at=${(position * 1000).toLong()}")
    }

    override fun onAudioSinkError(eventTime: AnalyticsListener.EventTime, audioSinkError: Exception) {
        Log.i(TAG, "sound sink at=${eventTime.currentPlaybackPositionMs}: $audioSinkError")
    }

    override fun onAudioUnderrun(eventTime: AnalyticsListener.EventTime, bufferSize: Int, bufferSizeMs: Long, elapsedSinceLastFeedMs: Long) {
        Log.i(TAG, "sound underrun at=${eventTime.currentPlaybackPositionMs} buffer=${bufferSizeMs}ms fed ${elapsedSinceLastFeedMs}ms ago")
    }

    override fun onDroppedVideoFrames(eventTime: AnalyticsListener.EventTime, droppedFrames: Int, elapsedMs: Long) {
        Log.i(TAG, "dropped $droppedFrames frames in ${elapsedMs}ms at=${eventTime.currentPlaybackPositionMs}")
    }
}

/**
 * D16-3: how fast the film's position moved against the wall's clock, once per [windowMs] of playing (film seconds per
 * wall second, at speed 1). Device QA's skip on the TV emulator was the sound device taking 22 s of sound in 11.6 s
 * (ExoPlayer's clock follows the sound, and the picture dropped frames to keep up): about 1.9, with no jump and no sound
 * error to show for it. Not playing, or a jump ([reset]), starts the window again.
 */
class ClockCheck(val windowMs: Long = 5_000) {
    private var fromMs = 0L
    private var fromAt = Double.NaN

    fun reset() {
        fromAt = Double.NaN
    }

    /** The rate over the window just ended, else null (still in it, or not playing). */
    fun tick(nowMs: Long, position: Double, playing: Boolean, speed: Float): Double? {
        if (!playing || speed <= 0f || fromAt.isNaN()) {
            fromMs = nowMs
            fromAt = if (playing) position else Double.NaN
            return null
        }
        val wall = nowMs - fromMs
        if (wall < windowMs) return null
        val rate = (position - fromAt) * 1000 / wall / speed
        fromMs = nowMs
        fromAt = position
        return rate
    }

    companion object {
        /** A rate this far over 1 is said in logcat (device QA's emulator: 1.88 over 10 s). */
        const val FAST = 1.3
    }
}
