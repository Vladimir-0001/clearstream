package com.clearstream.android.player

import androidx.annotation.OptIn
import androidx.media3.common.ForwardingPlayer
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi

/**
 * D11-7b (docs/PLAY-NOW.md "Day 11: Android event loads"): the player the media session (notification, lock screen,
 * headset, the TV remote's media keys) drives.
 *
 * The session's Play runs media3's `Util.handlePlayButtonAction`: with the player at its end (`STATE_ENDED`) it calls
 * `seekToDefaultPosition()`, then `play()`. On an event load (a file still downloading) that is a live window's
 * default position, 6 s from its newest fragment: the 12 s window of an episode resumed near its end put the player
 * 6 s in, so day 11's guess from the position (`Replay.reload`: back under 500 ms) never fired, and the film went
 * buffering, then error, and came back at 4:24 of 4:30. Now the default-position seek made in the ended state is the
 * moment to replay: [replayAtEnd] (PlaybackController.sessionPlayAtEnd) loads the film's 0:00 and answers true, and the
 * seek is skipped; `play()` then plays the replay. Any other seek, and Play anywhere else, pass through as before.
 */
@OptIn(UnstableApi::class)
class SessionPlayer(
    player: Player,
    private val stopped: () -> Unit = {},
    private val playAfterStop: () -> Boolean = { false },
    private val staleStop: () -> Boolean = { false },
    private val pressed: () -> Unit = {},
    private val paused: () -> Unit = {},
    private val replayAtEnd: () -> Boolean,
) : ForwardingPlayer(player) {
    override fun seekToDefaultPosition() {
        if (playbackState == Player.STATE_ENDED && replayAtEnd()) return
        super.seekToDefaultPosition()
    }

    /**
     * Day 11 review (D11-16, docs/PLAY-NOW.md "Day 11 review fixes: Android"): a stop from outside the app. On the
     * phone, Android's system UI stopped the session 1.2 s after the first frame (`MediaSessionRecord:stop` from
     * com.android.systemui). The player went idle under the app, which still thought it was paused: a black picture,
     * and Play only set `playWhenReady`, which an idle player ignores. The stop still happens (the notification can go),
     * and the app is told ([stopped], PlaybackController.sessionStopped): it says so, and its Play starts again there.
     */
    override fun stop() {
        // Day 16 (D16b-1, Handover): a stop that lands during the app's own hand-over is the old item's, and is ignored.
        if (staleStop()) return
        super.stop()
        stopped()
    }

    /** D16b-1: the session's Play and Pause are the viewer's presses (Handover: a stop after one is a real one). */
    override fun play() {
        pressed()
        super.play()
    }

    override fun pause() {
        pressed()
        super.pause()
        // Day 17 (D17-1): told even when the player was paused already (no playWhenReady change for its listener), so a
        // load on its way keeps the pause (PlaybackController.pausedWhileLoading).
        paused()
    }

    /**
     * D11-16: the session's Play on an idle player (media3's `Util.handlePlayButtonAction`) prepares the old item again.
     * After an outside stop the app's own way runs instead ([playAfterStop], PlaybackController.sessionPlayAfterStop:
     * a new load from where it stopped), and `play()` then plays it. Any other prepare passes through.
     */
    override fun prepare() {
        if (playbackState == Player.STATE_IDLE && playAfterStop()) return
        super.prepare()
    }
}
