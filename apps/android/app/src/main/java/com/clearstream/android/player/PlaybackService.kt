package com.clearstream.android.player

import android.app.PendingIntent
import android.content.Intent
import android.os.Handler
import android.os.Looper
import androidx.annotation.OptIn
import androidx.media3.common.Player
import androidx.media3.common.util.UnstableApi
import androidx.media3.session.MediaSession
import androidx.media3.session.MediaSessionService
import com.clearstream.android.MainActivity
import com.clearstream.android.graph

/**
 * Keeps playing with the screen off or the app in the background, and publishes the media session: lock
 * screen and notification controls, headset and Bluetooth buttons, Android TV / Fire TV remote media keys.
 */
@OptIn(UnstableApi::class)
class PlaybackService : MediaSessionService() {
    private var session: MediaSession? = null

    override fun onCreate() {
        super.onCreate()
        val open = PendingIntent.getActivity(
            this, 0, Intent(this, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        // D11-7b: the session's Play at the end replays from the film's 0:00 (SessionPlayer), as the app's own Play does.
        val playback = graph.playback
        // Day 11 review (D11-16): a stop from outside the app is told to it, and Play after it starts again there.
        // Day 16 (D16b-1): a stop the system UI sends during the app's own hand-over is ignored (Handover).
        val player = SessionPlayer(playback.player, stopped = { playback.sessionStopped() },
            playAfterStop = { playback.sessionPlayAfterStop() }, staleStop = { playback.sessionStopIsStale() },
            pressed = { playback.touch() }, paused = { playback.pausedWhileLoading() }, // D17-1
            replayAtEnd = { playback.sessionPlayAtEnd() })
        session = MediaSession.Builder(this, player).setSessionActivity(open).build()
    }

    override fun onGetSession(controllerInfo: MediaSession.ControllerInfo): MediaSession? = session

    private val recheck = Handler(Looper.getMainLooper())

    /**
     * Day 17 (Handover.holdNotification): during the app's own hand-over (Up next, a reload) the player is idle or empty
     * for a moment, and media3 took the notification away; the system UI's late answer to that was D16b-1's stop. Such an
     * update now waits until the next source is set (its own update shows it) or the hold runs out (asked again then).
     * Day 17 review: a removal when the hold runs out marks the hand-over's stop again (Handover.holdRanOut).
     */
    override fun onUpdateNotification(session: MediaSession, startInForegroundRequired: Boolean) {
        val player = session.player
        val wait = graph.playback.notificationHold(player.playbackState == Player.STATE_IDLE || player.currentTimeline.isEmpty)
        recheck.removeCallbacksAndMessages(null)
        if (wait != null) {
            recheck.postDelayed({ if (this.session === session) onUpdateNotification(session, false) }, wait + 50)
            return
        }
        super.onUpdateNotification(session, startInForegroundRequired)
    }

    override fun onTaskRemoved(rootIntent: Intent?) {
        // Swiped away from recents while paused: stop, so no notification lingers.
        val player = session?.player
        if (player == null || !player.playWhenReady || player.mediaItemCount == 0) {
            graph.playback.stop()
            stopSelf()
        }
    }

    override fun onDestroy() {
        recheck.removeCallbacksAndMessages(null)
        session?.release()
        session = null
        super.onDestroy()
    }
}
