package com.clearstream.android.ui

import com.clearstream.android.api.LibraryFile
import com.clearstream.android.api.LibraryItem
import com.clearstream.android.api.MediaItem
import com.clearstream.android.player.Point
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.currentTime
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** Day 10 Android fixes (docs/PLAY-NOW.md "Day 10: Android fixes"): D10-3 the title page after Back, D10-5 menu focus. */
@OptIn(ExperimentalCoroutinesApi::class)
class Day10TitleTest {
    private fun file(id: Long, position: Double = 0.0, playedAt: Double = 0.0) =
        LibraryFile(MediaItem(id = id, title = "f$id", relPath = "f$id.mkv", size = 1, mtime = 1.0, kind = "video"),
            position = position, duration = if (position > 0) 3600.0 else 0.0, playedAt = playedAt)

    private val shown = LibraryItem(key = "movie:1", kind = "movie", name = "Film", files = listOf(file(7)))
    private val now = 2_000_000.0

    @Test fun backDuringADiskStallShowsResumeAtOnce() = runTest {
        val unsent = mutableMapOf(7L to Point(1007.0, 3600.0, now - 2))
        val shows = mutableListOf<Pair<Long, LibraryItem>>()
        val fresh = shown.copy(files = listOf(file(7, 1007.0, now - 2)), resume = file(7, 1007.0, now - 2))
        var libraryAskedAt = -1L
        val page = launch {
            TitleRefresh.after(
                shown, saving = CompletableDeferred<Unit>(), // the closing save, held by the stalled disk
                unsent = { unsent }, offset = { 0.0 }, nowSec = { now },
                flush = { awaitCancellation() }, // the other unsent points: no answer either
                library = { libraryAskedAt = currentTime; delay(1_000); fresh },
                show = { shows += currentTime to it },
            )
        }
        testScheduler.runCurrent()
        assertEquals("the device's point goes on the page before anything is asked", 0L, shows.first().first)
        assertEquals(7L, shows.first().second.resume?.media?.id)
        assertEquals(1007.0, shows.first().second.resume!!.position, 0.0)
        testScheduler.advanceTimeBy(TitleRefresh.SAVE_WAIT_MS + TitleRefresh.UNSENT_WAIT_MS + 2_000)
        assertEquals("the unsent points' wait is bounded: the library is asked at 12 s, not after them",
            TitleRefresh.SAVE_WAIT_MS + TitleRefresh.UNSENT_WAIT_MS, libraryAskedAt)
        assertEquals("the library's answer says the same: nothing more to show", 1, shows.size)
        page.cancel()
    }

    @Test fun theLibrarysAnswerStillComesOverThePage() = runTest {
        val shows = mutableListOf<LibraryItem>()
        val fresh = shown.copy(files = listOf(file(7, 1500.0, now - 1)), resume = file(7, 1500.0, now - 1))
        TitleRefresh.after(
            shown, saving = null, unsent = { emptyMap() }, offset = { 0.0 }, nowSec = { now },
            flush = { error("nothing waiting: not asked") }, library = { fresh }, show = { shows += it },
        )
        assertEquals("nothing on the device: only the library's answer", listOf(fresh), shows)
        val none = mutableListOf<LibraryItem>()
        TitleRefresh.after(shown, null, { emptyMap() }, { 0.0 }, { now }, {}, { null }, { none += it })
        assertEquals("no answer and nothing new: the page stays", emptyList<LibraryItem>(), none)
        assertNull(shown.resume)
    }

    @Test fun aMenuStartsOnItsCheckedItem() {
        assertEquals("Español chosen: focus on it, not English", 1, MenuFocus.start(listOf(false, true, false)))
        assertEquals("nothing checked: the first", 0, MenuFocus.start(listOf(false, false)))
        assertEquals(0, MenuFocus.start(emptyList()))
    }
}
