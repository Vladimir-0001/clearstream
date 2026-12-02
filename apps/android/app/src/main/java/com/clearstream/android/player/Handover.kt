package com.clearstream.android.player

import androidx.media3.common.Player

/**
 * Day 16 (D16b-1, docs/PLAY-NOW.md "Day 16: Android follow-ups"): a stale stop from outside the app during a hand-over.
 *
 * Up next autoplayed from S1 E3 into S1 E4 (still downloading) on the phone. 1.4 s after S1 E4's first frame Android's
 * system UI stopped the media session (`callingPackage:com.android.systemui … MediaSessionRecord:stop`), and S1 E4 sat
 * paused at 0:00 with "Stopped outside the app". The log just before: "Not dismissing … because it was removed by the
 * system", and the system UI's media panel ran 2.7 s late (`Slow dispatch took 2683ms`). Each new source stops the
 * ExoPlayer first (PlaybackController.load, and `clearMediaItems` on a new viewing), which takes the notification away
 * for a moment; the system UI's late answer to that removal is a stop that lands on the next item. Day 11's D11-16
 * (1.2 s after a first frame, also after "removed by the system") was very likely the same stop.
 *
 * Now a session stop is ignored ([staleStop]) within [ECHO_MS] of the app's own stop for the new source, and within
 * [QUIET_MS] of its first frame, unless the viewer pressed something since (the app's controls, or the session's
 * Play/Pause). A real stop from outside (a paused notification dismissed: its Pause was a press) still stops, as day 11
 * made it.
 *
 * Day 16 review (docs/PLAY-NOW.md "Day 16 review fixes"): the first rule ignored every stop for up to 20 s while the new
 * source waited for its picture (a slow first frame, or Get & play still downloading). The press that started it came
 * before `load` took the press count, so a car's or headset's real Stop then did nothing. Now the wait before the
 * picture is [ECHO_MS] from the app's own stop, never longer, and the controller ignores one stop per hand-over (the
 * system UI's single late one): a second Stop is always real.
 */
object Handover {
    /** How long after the new source's first frame a session stop is still the old one's (evidence: 1.4 s, D11-16 1.2 s). */
    const val QUIET_MS = 3_000L

    /**
     * How long after the app's own stop (`load`'s `player.stop()`) a session stop can be the system UI's late answer to
     * it, picture or not (evidence: 2.8 s after the change, the system UI's media panel 2.7 s late).
     */
    const val ECHO_MS = 4_000L

    /**
     * Is a session stop at [now] stale? [changedAt]: when the app last set a new source (elapsed ms; null: none this
     * viewing, or its one stale stop already ignored); [frameAt]: that source's first frame (null: not yet);
     * [pressedSince]: the viewer pressed something since.
     */
    fun staleStop(changedAt: Long?, frameAt: Long?, pressedSince: Boolean, now: Long): Boolean = when {
        changedAt == null || pressedSince -> false
        now - changedAt in 0..ECHO_MS -> true
        else -> frameAt != null && now - frameAt in 0..QUIET_MS
    }

    /**
     * Day 17 (docs/PLAY-NOW.md "Day 17: apps", item 3): the stale stop's source. media3 1.5.1's notification manager
     * shows the notification only while the session's player has items and isn't idle (`shouldShowNotification`), and
     * takes it away otherwise (`stopForeground(true)`). Up next's hand-over stops and empties the player
     * (PlaybackController.play's stopInternal) and each load stops it again, so for the seconds until the next source is
     * in place the notification went, and the system UI's late answer to that removal was D16b-1's stop.
     *
     * Now PlaybackService keeps the notification as it is while the app hands over: from the app's own stop for a new
     * source until that source is set ([heldAt]: elapsed ms; null: no hand-over), at most [HOLD_MS]. Returns how long to
     * wait before asking again (the service asks then), or null: update now. Only an update that would take the
     * notification away waits ([showsNothing]: the player is idle or has no items); one that shows the new item never
     * does. A real stop (Back, the session's Stop) ends the hold, so its notification goes at once, as before.
     */
    fun holdNotification(heldAt: Long?, now: Long, showsNothing: Boolean): Long? {
        if (heldAt == null || !showsNothing) return null
        val left = HOLD_MS - (now - heldAt)
        return left.takeIf { it > 0 && now >= heldAt }
    }

    /**
     * The longest the old notification stays while the next source is on its way. The evidence's hand-over took 1.4 s
     * from the load to the first frame; an event session can wait some seconds for the NAS. Past this, a hand-over that
     * never set its source (an error card, a load that gave up, or one still waiting for the NAS) lets the notification
     * go, as before day 17, and the system UI's late stop for that removal is stale again ([holdRanOut]).
     */
    const val HOLD_MS = 15_000L

    /**
     * Day 17 review (docs/PLAY-NOW.md "Day 17 review fixes: Android", item 1): did the hold just run out, so this update
     * takes the notification away mid hand-over? Before day 17 the removal came at the hand-over itself, inside
     * [ECHO_MS] of the app's own stop, and the system UI's late stop for it was stale. A next source slower than
     * [HOLD_MS] (device QA's frozen NAS: 22–26 s to the first frame) moved the removal 15 s later, so that late stop was
     * real and cancelled the load (OutsideStop.CANCEL_LOAD): "Stopped outside the app" instead of the next episode. The
     * controller then marks the removal as the hand-over's stop (`changedAt` = now, the presses then), so [staleStop]
     * ignores the system UI's one answer to it; a press since, or a second Stop, is real as before.
     */
    fun holdRanOut(heldAt: Long?, now: Long, showsNothing: Boolean): Boolean =
        heldAt != null && showsNothing && now - heldAt >= HOLD_MS

    /**
     * Day 17 (D17-1, docs/PLAY-NOW.md "Day 17: Android player"): what a session stop that isn't stale ([staleStop]) does.
     * Device QA froze the NAS, tapped a Continue card and sent the media Stop key 6 s later, before any picture: day 11's
     * `sessionStopped` returned early while a load was on its way ("that load prepares the player anyway"), so the stop
     * was dropped, and when the NAS came back the film started (first frame 22.5 s / 26.4 s) and played on. 2 of 2.
     * Now a stop during a load ([onItsWay]: a start, Up next's next episode, a reconnect, a seek's reload) cancels it
     * ([CANCEL_LOAD]) and the player stays stopped with day 11's words. Nothing happens with no viewing, a player that
     * isn't idle (the stop didn't stop it), or at the download edge, where Play keeps the edge's rule (as day 11).
     */
    enum class OutsideStop { NONE, STOP, CANCEL_LOAD }

    fun outsideStop(active: Boolean, idle: Boolean, atEdge: Boolean, onItsWay: Boolean): OutsideStop = when {
        !active || !idle || atEdge -> OutsideStop.NONE
        onItsWay -> OutsideStop.CANCEL_LOAD
        else -> OutsideStop.STOP
    }

    /**
     * D17-1: a playWhenReady change the system made (audio focus lost to a call, headphones out), whose pause a load on
     * its way keeps (PlaybackController.pausedWhileLoading). A USER_REQUEST is the app's own `togglePlay` (or the
     * session's Pause, told through SessionPlayer.pause instead).
     */
    fun systemPause(reason: Int): Boolean =
        reason == Player.PLAY_WHEN_READY_CHANGE_REASON_AUDIO_FOCUS_LOSS || reason == Player.PLAY_WHEN_READY_CHANGE_REASON_AUDIO_BECOMING_NOISY

    /**
     * D17-1: where Play goes on after a stop from outside. [loadAt]: where this viewing's last load was to start (null:
     * no load yet, the start was still asking for its playback info: null, the viewing starts again from its own
     * point); [loadPending]: that load's source wasn't set yet, so the player's [position] isn't the film's (0 on a
     * first start, the old item's on a reload): the load's spot. Otherwise the player's position, as day 11.
     */
    fun againAt(loadAt: Double?, loadPending: Boolean, position: Double): Double? = when {
        loadAt == null -> null
        loadPending -> loadAt
        else -> position
    }
}
