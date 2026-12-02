package com.clearstream.android.player

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * Day 17 apps, item 3 (docs/PLAY-NOW.md "Day 17: apps"; D16b-1 in "Day 16: Android follow-ups"): Up next's hand-over
 * stopped and emptied the player, media3 1.5.1 took the notification away for an idle or empty player, and the system
 * UI's late answer to that removal stopped the next episode. Day 16 ignored that stop (Handover.staleStop, kept as a
 * backstop). Now the notification stays through the hand-over, so the system UI has no removal to answer.
 */
class Day17HandoverTest {
    private val main = "src/main/java/com/clearstream/android"

    /**
     * The notification as media3 keeps it, driven the way PlaybackService drives it: an update shows the player's item,
     * or takes the notification away when the player is idle or empty (shouldShowNotification), unless the hold says
     * wait; then the service asks again when the hold runs out.
     */
    private class Notification(val hold: (Boolean) -> Long?) {
        var shown = true
        var removals = 0
        var recheckAt: Long? = null
        fun update(now: Long, idleOrEmpty: Boolean) {
            val wait = hold(idleOrEmpty)
            if (wait != null) { recheckAt = now + wait; return }
            recheckAt = null
            if (idleOrEmpty && shown) { shown = false; removals++ } else if (!idleOrEmpty) shown = true
        }
    }

    @Test fun theNotificationStaysThroughUpNextsHandOver() {
        // The evidence's timeline (D16b-1): play() stops and empties the player at 0 (Up next), load stops it again at
        // 600, the next source is set at 1800, and its first frame comes at 3189.
        var heldAt: Long? = null
        var now = 0L
        val n = Notification { Handover.holdNotification(heldAt, now, it) }
        val day16 = Notification { null }
        heldAt = 0
        n.update(now, idleOrEmpty = true); day16.update(now, idleOrEmpty = true)
        now = 600; heldAt = 600
        n.update(now, idleOrEmpty = true); day16.update(now, idleOrEmpty = true)
        now = 1_800; heldAt = null // setSource
        n.update(now, idleOrEmpty = false); day16.update(now, idleOrEmpty = false)
        println("Day 17: notification removals during Up next's hand-over: ${n.removals} (day 16: ${day16.removals})")
        assertEquals("day 16 took it away: the system UI's late stop followed", 1, day16.removals)
        assertEquals("no removal, so no late stop to answer it", 0, n.removals)
        assertTrue(n.shown)
    }

    @Test fun theHoldIsBoundedAndOnlyHoldsARemoval() {
        assertEquals("asks again when the hold runs out", Handover.HOLD_MS - 100, Handover.holdNotification(0, 100, showsNothing = true))
        assertNull("past the hold: a hand-over that never set its source lets it go",
            Handover.holdNotification(0, Handover.HOLD_MS + 1, showsNothing = true))
        assertNull("an update that shows the new item never waits", Handover.holdNotification(0, 100, showsNothing = false))
        assertNull("no hand-over (Back, a real Stop): it goes at once", Handover.holdNotification(null, 100, showsNothing = true))
        assertNull("a clock before the hold is no hold", Handover.holdNotification(1_000, 500, showsNothing = true))
        assertTrue("the evidence's 1.4 s to the picture fits, with an event session's start", Handover.HOLD_MS in 5_000L..20_000L)
    }

    @Test fun aLoadThatNeverSetsItsSourceLetsTheNotificationGo() {
        // An error card or a load that gave up: the service asks again at the end of the hold, and the idle player's
        // notification goes then, as it did at once before day 17.
        var now = 0L
        val n = Notification { Handover.holdNotification(0, now, it) }
        n.update(now, idleOrEmpty = true)
        assertTrue(n.shown)
        now = n.recheckAt!!
        n.update(now, idleOrEmpty = true)
        assertFalse(n.shown)
        assertEquals(1, n.removals)
    }

    @Test fun theControllerHoldsFromItsOwnStopUntilTheSourceIsSet() {
        val c = File("$main/player/PlaybackController.kt").readText()
        val play = c.substringAfter("fun play(request: PlayRequest) {").substringBefore("pressedAt =")
        assertTrue("a viewing handing over holds it after stopInternal", Regex("""stopInternal\(save = true\)\s+if \(handover\) heldAt =""").containsMatchIn(play))
        val load = c.substringAfter("private suspend fun load(").substringBefore("endSession()")
        assertTrue("each load's own stop holds it", load.indexOf("heldAt = changedAt") in 0 until load.indexOf("player.stop()"))
        val source = c.substringAfter("private fun setSource(").substringBefore("refresh()")
        assertTrue("the new source ends the hold", source.indexOf("heldAt = null") > source.indexOf("player.prepare()"))
        val stop = c.substringAfter("private fun stopInternal(save: Boolean): Job? {").substringBefore("return saved")
        assertTrue("a real stop ends it", "heldAt = null" in stop)
        val service = File("$main/player/PlaybackService.kt").readText()
        val update = service.substringAfter("override fun onUpdateNotification(").substringBefore("override fun onTaskRemoved")
        assertTrue(update, "graph.playback.notificationHold(player.playbackState == Player.STATE_IDLE || player.currentTimeline.isEmpty)" in update)
        assertTrue("it asks again when the hold runs out", "postDelayed" in update)
        assertTrue("otherwise media3's own update", "super.onUpdateNotification(session, startInForegroundRequired)" in update)
    }

    @Test fun day16sStaleStopRuleStaysAsTheBackstop() {
        assertTrue(Handover.staleStop(0, 1_389, false, 2_794))
        val session = File("$main/player/SessionPlayer.kt").readText()
        assertTrue("if (staleStop()) return" in session.substringAfter("override fun stop()"))
    }
}
