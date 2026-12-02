package com.clearstream.android.ui

import com.clearstream.android.api.LibraryFile
import com.clearstream.android.api.LibraryItem
import com.clearstream.android.api.MediaItem
import com.clearstream.android.player.Point
import com.clearstream.android.player.Saves
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.currentTime
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Day 10 review fixes (docs/PLAY-NOW.md "Day 10 review fixes"): R10-2 the title page's Resume rule, R10-3 search's
 * whole-library fetch, R10-4 a save stamped before the server's clock was known.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class Day10ReviewTest {
    // ----- R10-2: CONTINUE_SHARE (routers/playback.py `continuing_at`: min(120, duration * 0.1) <= position < 95 %)

    @Test fun continuingIsTheServersDay10Rule() {
        assertTrue("0:43 of a 3-minute episode: Resume on the server and the web", TitleRefresh.continuing(43.0, 180.0))
        assertFalse("0:10 of 3:00 is a peek (under 10 %)", TitleRefresh.continuing(10.0, 180.0))
        assertTrue("exactly 10 %", TitleRefresh.continuing(18.0, 180.0))
        assertFalse("1:59 of 25 min: under two minutes", TitleRefresh.continuing(119.0, 1500.0))
        assertTrue(TitleRefresh.continuing(120.0, 1500.0))
        assertFalse("the last 5 %", TitleRefresh.continuing(171.0, 180.0))
        assertFalse("no duration", TitleRefresh.continuing(43.0, 0.0))
    }

    @Test fun anUnsentPointInAShortEpisodeResumesOnTheTitlePage() {
        val media = MediaItem(id = 21, title = "S02E01", relPath = "S02E01.mkv", size = 1, mtime = 1.0, kind = "video")
        val shown = LibraryItem(key = "series:1", kind = "series", name = "Mr Halfway",
            files = listOf(LibraryFile(media, position = 0.0, duration = 180.0, playedAt = 0.0)))
        val now = 2_000_000.0
        val page = TitleRefresh.item(shown, null, mapOf(21L to Point(43.0, 180.0, now - 5)), 0.0, now)
        // Was null: 43 s was under the two-minute rule, so the page offered "Play" where the web said Resume.
        assertEquals(21L, page.resume?.media?.id)
        assertEquals(43.0, page.resume!!.position, 0.0)
    }

    // ----- R10-3: one whole-library load a visit, which a keystroke doesn't cancel

    @Test fun aKeystrokeDoesntRestartTheWholeLibraryLoad() = runTest {
        var loads = 0
        var pages = 0
        val whole = SharedLoad(backgroundScope) {
            loads++
            repeat(49) { delay(100); pages++ } // 49 pages, 100 ms each
            listOf("Mr Halfway")
        }
        val first = launch { whole.get() } // "mr halfway s"
        testScheduler.advanceTimeBy(2_000)
        first.cancel() // the next keystroke cancels this search
        val got = whole.get() // "mr halfway se" (the test waits as the search does; virtual time runs on)
        assertEquals("one load, not one per keystroke", 1, loads)
        assertEquals("49 pages asked in all (was 20 + 49: page 1 again)", 49, pages)
        assertEquals(listOf("Mr Halfway"), got)
        assertEquals("done at 4.9 s, as if nobody had typed", 4_900L, currentTime)
        assertEquals(listOf("Mr Halfway"), whole.get())
        assertEquals("kept for the visit", 1, loads)
    }

    @Test fun aFailedWholeLibraryLoadIsAskedAgain() = runTest {
        var loads = 0
        val whole = SharedLoad(backgroundScope) { loads++; if (loads == 1) error("the NAS didn't answer") else listOf(1) }
        assertNull(whole.get())
        assertEquals(listOf(1), whole.get())
        assertEquals(2, loads)
    }

    // ----- R10-4: a save before any `server_time` arrived

    /** The server's rule (`routers/playback.py` `save`): stamped `min(observed_at or now, now)`, kept if not older. */
    private class FakeServer(var position: Double, var updatedAt: Double) {
        fun run(point: Point, observedAt: Double?, now: Double) {
            val stamp = minOf(observedAt ?: now, now)
            if (stamp >= updatedAt) { position = point.position; updatedAt = stamp }
        }
    }

    @Test fun aLiveSaveFromADeviceWhoseClockIsBehindIsntLostBeforeTheClockIsKnown() {
        val serverNow = 2_000_000.0
        val deviceNow = serverNow - 600 // this phone's clock is 10 minutes behind
        // The row: another screen saved 5 minutes ago. The opening GET failed, so no server_time came.
        val point = Point(1500.0, 3600.0, deviceNow)
        val before = FakeServer(900.0, serverNow - 300)
        before.run(point, Saves.observedAt(point, 0.0), serverNow) // day 10: the offset was 0 until learnt
        assertEquals("day 10: stamped 10 minutes ago, older than the row: the save was lost", 900.0, before.position, 0.0)
        val after = FakeServer(900.0, serverNow - 300)
        after.run(point, Saves.observedAt(point, null, deviceNow), serverNow)
        assertEquals("the server stamps a fresh save as it runs it", 1500.0, after.position, 0.0)
    }

    @Test fun anOldUnsentPointKeepsTheDevicesClockAndALearntOffsetIsUsed() {
        val deviceNow = 2_000_000.0
        val old = Point(800.0, 3600.0, deviceNow - 3_600) // seen an hour ago, unsent
        assertEquals("not 'now': it mustn't win over a newer point another screen saved since",
            deviceNow - 3_600, Saves.observedAt(old, null, deviceNow)!!, 0.0)
        assertNull("a fresh point, offset unknown: the server stamps it", Saves.observedAt(Point(5.0, 60.0, deviceNow - 30), null, deviceNow))
        assertEquals("the offset learnt: as day 10", deviceNow - 30 + 600, Saves.observedAt(Point(5.0, 60.0, deviceNow - 30), 600.0, deviceNow)!!, 0.0)
    }
}
