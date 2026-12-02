package com.clearstream.android.player

import androidx.media3.common.Player
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.lang.reflect.Proxy

/**
 * Day 16 review fixes, web and Android team (docs/PLAY-NOW.md "Day 16 review fixes"):
 * - D16b-1's rule ignored every session stop for up to 20 s while a new source waited for its first frame (a slow
 *   picture, or Get & play still downloading). The press that started it came before `load` took the press count, so
 *   a car's or headset's real Stop then did nothing. Now a stop is stale only within [Handover.ECHO_MS] of the app's
 *   own stop or [Handover.QUIET_MS] of the first frame, and one per hand-over.
 * - HomeTab.backFocus relies on HomeScreen keeping one list item for every row, even an empty one.
 */
class Day16ReviewTest {
    private val main = "src/main/java/com/clearstream/android"

    /** The controller's use of the rule (sessionStopIsStale): a stop ignored ends the hand-over (changedAt = null). */
    private class Controller(var changedAt: Long?, var frameAt: Long? = null, var pressed: Boolean = false) {
        fun stop(now: Long): Boolean {
            val stale = Handover.staleStop(changedAt, frameAt, pressed, now)
            if (stale) changedAt = null
            return stale
        }
    }

    @Test fun aRealStopWhileTheNextEpisodeWaitsForItsPictureStops() {
        // Get & play's episode still downloading: no first frame yet 6 s after the load. A car's Stop then.
        val before = 6_000L in 0..20_000L // day 16's WAIT_MS: on its way, so ignored
        val now = Handover.staleStop(changedAt = 0, frameAt = null, pressedSince = false, now = 6_000)
        println("Day 16 review: a car's Stop 6 s into a load with no picture yet: stale=$now (day 16's rule: $before)")
        assertTrue(before)
        assertFalse("a real Stop before a slow picture stops", now)
        assertFalse("never 20 s of deaf Stop keys", Handover.staleStop(0, null, false, 19_000))
        assertFalse(Handover.staleStop(0, null, false, Handover.ECHO_MS + 1))
        assertTrue("the window before the picture is short", Handover.ECHO_MS <= 5_000L)
    }

    @Test fun theSystemUisLateStopIsStillIgnoredWithOrWithoutAPicture() {
        // The binge path's evidence (device QA, D16b-1): load at 0, first frame 1389 ms, the system UI's stop at 2794 ms.
        assertTrue(Handover.staleStop(0, 1_389, false, 2_794))
        // The same stop when the picture is slower than it (Get & play downloading): 2.8 s after the app's own stop.
        assertTrue("the system UI's stop before a slow picture", Handover.staleStop(0, null, false, 2_794))
        // Day 11's D11-16: 1.2 s after a first frame that came late (7 s into the load).
        assertTrue(Handover.staleStop(0, 7_000, false, 8_200))
        assertFalse(Handover.staleStop(0, 7_000, false, 7_000 + Handover.QUIET_MS + 1))
        // A press since the load makes any stop real, as day 16 had it.
        assertFalse(Handover.staleStop(0, null, true, 1_000))
    }

    @Test fun oneStopIsIgnoredPerHandOverASecondStopIsReal() {
        // A real Stop right after the episode changes (within ECHO_MS) is taken for the system UI's: the second one stops.
        val c = Controller(changedAt = 0)
        assertTrue("the first stop inside the window", c.stop(1_000))
        assertFalse("pressed again: a real stop", c.stop(1_800))
        // The stale stop ignored, then the viewer's real Stop within the quiet time after the picture: it stops.
        val d = Controller(changedAt = 0, frameAt = 1_389)
        assertTrue(d.stop(2_794))
        assertFalse(d.stop(3_500))
        // The controller does this: an ignored stop ends the hand-over.
        val controller = File("$main/player/PlaybackController.kt").readText()
        val ask = controller.substringAfter("fun sessionStopIsStale(): Boolean {").substringBefore("return stale")
        assertTrue(ask, "Handover.staleStop(changedAt, changedFrameAt, presses != changedPresses, now)" in ask)
        assertTrue(ask, "changedAt = null" in ask.substringAfter("if (stale) {"))
    }

    /** A player in [state] that records what is done to it (as Day16bTest's). */
    private fun player(state: Int, calls: MutableList<String>): Player = Proxy.newProxyInstance(javaClass.classLoader, arrayOf(Player::class.java)) { _, m, _ ->
        when (m.name) {
            "getPlaybackState" -> state
            "isCommandAvailable" -> true
            "getPlayWhenReady" -> true
            else -> { calls += m.name; if (m.returnType == java.lang.Boolean.TYPE) false else null }
        }
    } as Player

    @Test fun theSessionPlayerStopsOnARealStopDuringASlowLoadAndPlaysOnThroughTheStaleOne() {
        // The binge path end to end through SessionPlayer: Up next into a downloading episode, no picture for 8 s.
        var clock = 0L
        val c = Controller(changedAt = 0)
        val calls = mutableListOf<String>()
        var told = 0
        val session = SessionPlayer(player(Player.STATE_BUFFERING, calls), stopped = { told++ }, staleStop = { c.stop(clock) }) { false }
        clock = 2_794 // the system UI's late stop: the episode plays on
        session.stop()
        assertEquals(emptyList<String>(), calls)
        assertEquals(0, told)
        clock = 8_000 // the viewer's car Stop, still before the picture: it stops, and the app says so (day 11)
        session.stop()
        assertEquals(listOf("stop"), calls)
        assertEquals(1, told)
    }

    @Test fun homeKeepsOneListItemPerRowForBackFocus() {
        val home = File("$main/ui/HomeTab.kt").readText()
        assertTrue("backFocus says why", "must keep" in home.substringAfter("Day 16 review").substringBefore("fun backFocus("))
        // Screens.kt's HomeScreen: every row is an item of its own, never drawn only when it has cards.
        val screen = File("$main/ui/Screens.kt").readText().substringAfter("LazyColumn(state = list").substringBefore("if (tv) item")
        for (row in listOf("HomeTab.CONTINUE", "HomeTab.MY_LIST", "HomeTab.RECENT", "HomeTab.FILMS", "HomeTab.SERIES")) {
            assertTrue(row, row in screen)
        }
        assertFalse("no row left out when empty", Regex("""if \(home\.(continueWatching|myList|recent|movies|series)\.isNotEmpty\(\)\) item""").containsMatchIn(screen))
    }
}
