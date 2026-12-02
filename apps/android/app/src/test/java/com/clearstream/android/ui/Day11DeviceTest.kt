package com.clearstream.android.ui

import com.clearstream.android.api.ContinueItem
import com.clearstream.android.api.LibraryFile
import com.clearstream.android.api.LibraryItem
import com.clearstream.android.api.MediaItem
import com.clearstream.android.api.Position
import com.clearstream.android.player.MemoryPointStore
import com.clearstream.android.player.Point
import com.clearstream.android.player.StartPoint
import com.clearstream.android.player.Unsent
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** Day 11 Android fixes (docs/PLAY-NOW.md "Day 11: Android fixes (device QA)"): D11-1 to D11-4 from the emulators. */
@OptIn(ExperimentalCoroutinesApi::class)
class Day11DeviceTest {
    private fun media(id: Long) = MediaItem(id = id, title = "f$id", relPath = "f$id.mkv", size = 1, mtime = 1.0, kind = "video")
    private val now = 2_000_000.0

    /** The server's save rule (`routers/playback.py` `save`): the row changes when the stamp is at least its `updated_at`. */
    private class Row(var position: Double, var duration: Double, var updatedAt: Double) {
        fun save(point: Point, observedAt: Double?, now: Double) {
            val stamp = minOf(observedAt ?: now, now)
            if (stamp >= updatedAt) { position = point.position; duration = point.duration; updatedAt = stamp }
        }
        val answer get() = Position(position, duration, updatedAt)
    }

    // ----- D11-2: Continue watching when the opening request fails

    @Test fun aRefusedOpeningRequestStartsAtTheCardsPoint() {
        // The card said "15:28 left" (271.586 of 1200); GET /api/playback/ID answered 500.
        val card = Position(271.586, 1200.0)
        val start = StartPoint.pick(startAt = null, server = null, heard = false, local = null, known = card, offset = 0.0, nowSec = now)
        assertEquals("not 0:00", 271.586, start.at, 0.0)
        assertFalse("the card gave a point: its saves are ordinary", start.blind)
        // The server answered: its point, not the card's (it may be newer).
        val heard = StartPoint.pick(null, Position(300.0, 1200.0, now - 5), heard = true, local = null, known = card, offset = 0.0, nowSec = now)
        assertEquals(300.0, heard.at, 0.0)
        // The request's own point (From the beginning, Replay) still wins.
        assertEquals(0.0, StartPoint.pick(0.0, null, false, null, card, 0.0, now).at, 0.0)
        // This device's newer unsent point still wins over the card's.
        assertEquals(400.0, StartPoint.pick(null, null, false, Point(400.0, 1200.0, now - 3), card, 0.0, now).at, 0.0)
    }

    @Test fun aBlindStartsSaveDoesntOverwriteTheServersPointItNeverSaw() {
        // No card point (a link, Next) and no answer: 0:00, and the viewing is blind.
        val start = StartPoint.pick(null, null, heard = false, local = null, known = null, offset = 0.0, nowSec = now)
        assertEquals(0.0, start.at, 0.0)
        assertTrue(start.blind)
        val row = Row(271.586, 1200.0, now - 3600)
        val pause = Point(46.525, 1200.0, now, blind = true)
        // PlaybackController.clearToSend: the server's point is asked first; behind it, the save isn't sent.
        if (StartPoint.overwrites(row.answer, pause)) row.save(pause, observedAt = now, now = now)
        assertEquals("the pause save left the server's point alone", 271.586, row.position, 0.0)
        // Kept on the device meanwhile, it doesn't win the next start or the title page either.
        assertEquals(271.586, Unsent.newer(row.answer, pause, 0.0, now)!!.position, 0.0)
        // Played on past the server's point, it goes, as when the server has no point to resume from.
        val later = Point(300.0, 1200.0, now + 300, blind = true)
        assertTrue(StartPoint.overwrites(row.answer, later))
        assertTrue(StartPoint.overwrites(Position(0.0, 0.0, 0.0), pause))
        assertTrue("an ordinary point always may", StartPoint.overwrites(row.answer, pause.copy(blind = false)))
    }

    @Test fun aBlindPointSurvivesTheDeviceStoreAndKeepsTheNextStartBlind() {
        val unsent = Unsent(MemoryPointStore())
        unsent.keep("ann", 7, Point(46.525, 1200.0, now, blind = true))
        unsent.keep("ann", 8, Point(10.0, 1200.0, now))
        assertEquals(true, unsent.get("ann", 7)!!.blind)
        assertEquals(false, unsent.get("ann", 8)!!.blind)
        // Still refused: it starts from the device's blind point, and its saves are still checked.
        val again = StartPoint.pick(null, null, heard = false, local = unsent.get("ann", 7), known = null, offset = 0.0, nowSec = now + 60)
        assertEquals(46.525, again.at, 0.0)
        assertTrue(again.blind)
    }

    // ----- D11-1: the title page after Back while the server was frozen

    @Test fun theClosingPointStaysOverALibraryAnswerReadBeforeTheSave() = runTest {
        val shown = LibraryItem(key = "movie:1", kind = "movie", name = "Film", files = listOf(LibraryFile(media(7), position = 40.0, duration = 1200.0, playedAt = now - 600)))
        val unsent = mutableMapOf(7L to Point(146.655, 1200.0, now - 30))
        val saving = CompletableDeferred<Unit>()
        val shows = mutableListOf<LibraryItem>()
        val page = launch {
            TitleRefresh.after(
                shown, saving, unsent = { unsent.toMap() }, offset = { 0.0 }, nowSec = { now },
                flush = {},
                // The library read the row before the held saves were written: the old point (a peek: "Play").
                library = { shown },
                show = { shows += it },
            )
        }
        testScheduler.runCurrent()
        assertEquals(146.655, shows.last().resume!!.position, 0.0)
        // The server wakes: the closing save gets 204 and its point leaves the device's store, then the library answers.
        unsent.clear()
        saving.complete(Unit)
        testScheduler.advanceUntilIdle()
        page.join()
        assertEquals("Resume at 146.655, not \"Play\"", 146.655, shows.last().resume?.position ?: 0.0, 0.0)
    }

    @Test fun aLibraryThatReadTheRowAfterTheSaveOrANewerPointStillWins() = runTest {
        val shown = LibraryItem(key = "movie:1", kind = "movie", name = "Film", files = listOf(LibraryFile(media(7), position = 40.0, duration = 1200.0, playedAt = now - 600)))
        val closing = Point(146.655, 1200.0, now - 30)
        val another = LibraryFile(media(7), position = 800.0, duration = 1200.0, playedAt = now - 10) // another screen, since
        val shows = mutableListOf<LibraryItem>()
        val unsent = mutableMapOf(7L to closing)
        TitleRefresh.after(shown, null, { unsent.also { if (shows.isNotEmpty()) it.clear() }.toMap() }, { 0.0 }, { now }, {},
            { shown.copy(files = listOf(another), resume = another) }, { shows += it })
        assertEquals(800.0, shows.last().resume!!.position, 0.0)
        assertEquals(mapOf(7L to closing), TitleRefresh.newest(mapOf(7L to closing.copy(at = now - 90)), mapOf(7L to closing)))
    }

    // ----- D11-3: TV Home

    private fun cont(id: Long) = ContinueItem(media(id), 300.0, 1200.0)
    private fun lib(id: Long) = LibraryItem(key = "movie:$id", kind = "movie", name = "F$id")

    @Test fun theHomeTabAsksForHomeAgain() {
        assertEquals(listOf(Screen.Home) to true, HomeTab.go(Screen.Home))
        assertEquals(listOf(Screen.Home, Screen.Search) to false, HomeTab.go(Screen.Search))
        assertEquals(listOf(Screen.Home, Screen.Settings) to false, HomeTab.go(Screen.Settings))
    }

    @Test fun continueWatchingAppearingScrollsTheListBackUpToIt() {
        val before = HomeData(loading = false, recent = listOf(lib(1)))
        assertEquals("Recently added had the first focus", 2, HomeTab.firstRow(before))
        val after = before.copy(continueWatching = listOf(cont(7)))
        // The list showed Recently added first (item 2): back up to Continue watching, above the screen.
        assertEquals(0, HomeTab.scrollTo(after, firstVisible = 2))
        assertNull("already in view: no scroll", HomeTab.scrollTo(after, firstVisible = 0))
        assertEquals("after the error line", 1, HomeTab.scrollTo(after.copy(error = "Can't reach"), firstVisible = 3))
        assertEquals("My List first", 1, HomeTab.firstRow(before.copy(myList = listOf(lib(2)))))
    }

    // ----- D11-4: TV player, paused

    @Test fun pausedBackClosesOrPutsTheRemoteBackOnPlay() {
        assertEquals("paused, remote on the controls: one Back closes", PlayerKeys.Back.CLOSE, PlayerKeys.back(visible = true, paused = true))
        assertEquals("paused, remote off them: back on Play", PlayerKeys.Back.FOCUS_PLAY, PlayerKeys.back(visible = false, paused = true))
        assertEquals("playing: the first Back hides them, as before", PlayerKeys.Back.HIDE, PlayerKeys.back(visible = true, paused = false))
        assertEquals(PlayerKeys.Back.CLOSE, PlayerKeys.back(visible = false, paused = false))
    }

    @Test fun pausedRightMovesToTheControlsInsteadOfSkipping() {
        assertFalse("back from Home, paused under drawn controls: Right goes to them", PlayerKeys.arrowSkips(paused = true))
        assertTrue("playing with the controls hidden: Right skips 10 s, as before", PlayerKeys.arrowSkips(paused = false))
    }
}
