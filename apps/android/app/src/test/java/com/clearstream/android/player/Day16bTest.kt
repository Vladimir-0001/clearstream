package com.clearstream.android.player

import androidx.media3.common.Player
import androidx.media3.common.util.Util
import com.clearstream.android.api.ContinueItem
import com.clearstream.android.api.LibraryItem
import com.clearstream.android.api.MediaItem
import com.clearstream.android.ui.HomeData
import com.clearstream.android.ui.HomeTab
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.lang.reflect.Proxy

/**
 * Day 16 mid-day, Android + next_status team (docs/PLAY-NOW.md "Day 16: Android follow-ups"):
 * - D16b-1: 1.4 s after Up next autoplayed into S1 E4, Android's system UI stopped the media session (a late answer to
 *   the old item's notification going away), and S1 E4 sat paused at 0:00 with "Stopped outside the app".
 * - TV focus: Back from a title page focused the first Continue watching card, so the next OK replayed Paper club.
 * (D16b-2, `next_status.media_id`, is the server's: tests/test_d16b_server.py.)
 */
class Day16bTest {
    private val main = "src/main/java/com/clearstream/android"

    // ----- D16b-1: a stale stop from outside the app during a hand-over

    /** A player in [state] that records what is done to it (as Day11ReviewTest's). */
    private fun player(state: Int, calls: MutableList<String>): Player = Proxy.newProxyInstance(javaClass.classLoader, arrayOf(Player::class.java)) { _, m, _ ->
        when (m.name) {
            "getPlaybackState" -> state
            "isCommandAvailable" -> true
            "getPlayWhenReady" -> true
            else -> { calls += m.name; if (m.returnType == java.lang.Boolean.TYPE) false else null }
        }
    } as Player

    @Test fun aStopDuringTheHandOverIsIgnoredAndARealOneStillStops() {
        // Device QA's phone (logcat): S1 E4's load was set at 21:01:55.63, its first frame at 21:01:57.019, the system
        // UI's stop at 21:01:58.424: 1405 ms after the first frame, no press in between.
        val changed = 0L
        val frame = 1_389L
        val stop = frame + 1_405L
        val stale = Handover.staleStop(changed, frame, pressedSince = false, now = stop)
        println("D16b-1 system UI stop 1405 ms after S1 E4's first frame: stale=$stale (day 16 QA: stopped, paused at 0:00)")
        assertTrue(stale)
        assertTrue("day 11's D11-16 (1.2 s after a first frame) too", Handover.staleStop(changed, frame, false, frame + 1_200))
        assertTrue("on its way, before its picture", Handover.staleStop(changed, null, false, 900))
        // A real stop from outside still stops: after the quiet time, after any press, or with no load of the app's.
        assertFalse(Handover.staleStop(changed, frame, false, frame + Handover.QUIET_MS + 1))
        assertFalse("the viewer pressed something since (a Pause, then the notification dismissed)",
            Handover.staleStop(changed, frame, pressedSince = true, now = stop))
        assertFalse("no load of this viewing", Handover.staleStop(null, null, false, stop))
        assertFalse("a load that never showed a picture isn't on its way for ever",
            Handover.staleStop(changed, null, false, Handover.ECHO_MS + 1)) // day 16 review: was 20 s (Day16ReviewTest)
    }

    @Test fun theSessionPlayerSkipsAStaleStopAndPassesARealOne() {
        // Stale: the player is not stopped and the app is not told; the new item plays on.
        val calls = mutableListOf<String>()
        var told = 0
        SessionPlayer(player(Player.STATE_READY, calls), stopped = { told++ }, staleStop = { true }) { false }.stop()
        assertEquals("day 16 QA: the stop reached the player", emptyList<String>(), calls)
        assertEquals(0, told)
        // Real: as day 11 (D11-16) made it, the player stops and the app says so.
        val real = mutableListOf<String>()
        SessionPlayer(player(Player.STATE_READY, real), stopped = { told++ }, staleStop = { false }) { false }.stop()
        assertEquals(listOf("stop"), real)
        assertEquals(1, told)
        // The session's Play and Pause are presses (a stop after one is real), and still reach the player.
        var presses = 0
        val keys = mutableListOf<String>()
        val session = SessionPlayer(player(Player.STATE_READY, keys), pressed = { presses++ }) { false }
        session.pause()
        session.play()
        assertEquals(2, presses)
        assertEquals(listOf("pause", "play"), keys)
        // D11-16's recovery is unchanged: the session's Play on an idle player after a real stop starts again.
        val idle = mutableListOf<String>()
        var again = 0
        Util.handlePlayButtonAction(SessionPlayer(player(Player.STATE_IDLE, idle), playAfterStop = { again++; true }) { false })
        assertEquals(1, again)
        assertEquals(listOf("play"), idle)
    }

    @Test fun theControllerMarksEachNewSourceAndTheServiceAsksIt() {
        val controller = File("$main/player/PlaybackController.kt").readText()
        val load = controller.substringAfter("private suspend fun load(asked: Double, audio: Int) {").substringBefore("player.stop()")
        assertTrue("every new source marks the hand-over before it stops the old one", "changedAt = SystemClock.elapsedRealtime()" in load)
        assertTrue("with the presses then", "changedPresses = presses" in load)
        assertTrue(controller.substringAfter("override fun onRenderedFirstFrame() {").substringBefore("if (pressedAt > 0)")
            .contains("changedFrameAt = SystemClock.elapsedRealtime()"))
        val touch = controller.substringAfter("fun touch() {").substringBefore("}")
        assertTrue("a viewer press resets the episode count", "unattended = 0" in touch)
        val counter = controller.substringAfter("private var unattended").substringBefore("private var presses")
        assertTrue("only a reset counts as a press during hand-over", "if (value == 0) presses++" in counter)
        assertTrue("Handover.staleStop(changedAt, changedFrameAt, presses != changedPresses, now)" in controller)
        val service = File("$main/player/PlaybackService.kt").readText()
        assertTrue(service, "staleStop = { playback.sessionStopIsStale() }" in service)
        assertTrue(service, "pressed = { playback.touch() }" in service)
    }

    // ----- TV: Back focuses the card that was pressed

    private fun library(key: String) = LibraryItem(key = key, kind = "series", name = key)
    private fun cw(id: Long) = ContinueItem(MediaItem(id, "Film $id", "video"), 600.0, 7_000.0)

    @Test fun backFocusesTheCardThatWasPressedNotTheFirstContinueWatchingCard() {
        // Device QA's TV: Paper club first in Continue watching; Mr Halfway opened from Recently added.
        val home = HomeData(loading = false, continueWatching = listOf(cw(78636), cw(78608)),
            recent = listOf(library("film:paper-club"), library("series:tt8100001"), library("film:sita")))
        val back = HomeTab.backFocus(home, HomeTab.Opened(HomeTab.RECENT, "series:tt8100001"))
        println("TV Back from Mr Halfway's page: focus $back (day 16 QA: the first Continue watching card, Paper club)")
        assertEquals(HomeTab.Focus(item = 2, card = 1), back)
        // The error line is the list's first item when it shows.
        assertEquals(HomeTab.Focus(3, 1), HomeTab.backFocus(home.copy(error = "offline"), HomeTab.Opened(HomeTab.RECENT, "series:tt8100001")))
        // A Continue watching card played and moved to the front: that card, at its new place.
        val played = home.copy(continueWatching = listOf(cw(78608), cw(78636)))
        assertEquals(HomeTab.Focus(0, 0), HomeTab.backFocus(played, HomeTab.Opened(HomeTab.CONTINUE, 78608L)))
        // Its row by name: the same title in another row isn't the card pressed.
        assertNull(HomeTab.backFocus(home, HomeTab.Opened(HomeTab.SERIES, "series:tt8100001")))
        // Gone (watched to its end, removed) or nothing pressed (the Home tab): the first focus, as before.
        assertNull(HomeTab.backFocus(home, HomeTab.Opened(HomeTab.CONTINUE, 99L)))
        assertNull(HomeTab.backFocus(home, null))
    }

    @Test fun homeWiresTheBackFocus() {
        val screens = File("$main/ui/Screens.kt").readText()
        val homeScreen = screens.substringAfter("fun HomeScreen(model: AppModel) {").substringBefore("fun LibraryItem.caption()")
        assertTrue("falls back to the first focus", "if (target == null || runCatching { pressed.requestFocus() }.isFailure) runCatching { first.requestFocus() }" in homeScreen)
        assertTrue("the row is scrolled into view first", "target?.let { runCatching { list.scrollToItem(it.item) } }" in homeScreen)
        for (row in listOf("HomeTab.CONTINUE", "HomeTab.MY_LIST", "HomeTab.RECENT", "HomeTab.FILMS", "HomeTab.SERIES")) {
            assertTrue(row, "pressedIn($row)" in homeScreen)
        }
        assertTrue("a Continue watching play remembers its card", "model.homeOpened = HomeTab.Opened(HomeTab.CONTINUE, c.media.id); model.playContinue(c)" in homeScreen)
        assertTrue("a title page opened from a row remembers its card", "model.homeOpened = HomeTab.Opened(title, item.key); model.open(Screen.Detail(item))" in screens)
        val row = File("$main/ui/Components.kt").readText().substringAfter("fun <T> CardRow(").substringBefore("fun Loading(")
        assertTrue(row, "focus.focusRequester(pressed)" in row)
        assertTrue("the card is brought into the row's view", "row.scrollToItem(pressedAt)" in row)
        val model = File("$main/ui/AppModel.kt").readText()
        assertTrue("the Home tab opens on the first card", "homeOpened = null" in model.substringAfter("fun tab(screen: Screen) {").substringBefore("fun back()"))
    }
}
