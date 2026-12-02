package com.clearstream.android.ui

import com.clearstream.android.api.InventoryEpisode
import com.clearstream.android.api.LibraryFile
import com.clearstream.android.api.LibraryItem
import com.clearstream.android.api.MediaItem
import com.clearstream.android.api.Position
import com.clearstream.android.api.SeriesEpisodes
import com.clearstream.android.api.Title
import com.clearstream.android.player.OpeningPoint
import com.clearstream.android.player.Point
import com.clearstream.android.player.StartPoint
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Day 11 Android resume point (docs/PLAY-NOW.md "Day 11: Android resume point"): D11-13, Resume after a server freeze
 * started at the title page's prefetched (older) point, and D11-14, a title removed from Continue watching said "Play"
 * and resumed. Numbers from device QA 3 (`scratchpad/devqa11c/saves.jsonl`, 09:10:25–09:11:31, Long MKV 78593).
 */
@OptIn(ExperimentalCoroutinesApi::class)
class Day11ResumeTest {
    private val duration = 1200.4299999999996
    private val media = MediaItem(id = 78593, title = "Long", relPath = "long.mkv", size = 9, mtime = 1.0, kind = "video")
    private val now = 1795425089.75 // Resume pressed (09:11:29.751)
    private val offset = 0.0

    /** What `PlaybackController.start` does with the saved point it was given (the request has no `startAt`). */
    private fun begin(answer: Position?, known: Position?, local: Point? = null) =
        StartPoint.pick(null, OpeningPoint.server(answer, known, offset, now), heard = answer != null, local = local,
            known = known, offset = offset, nowSec = now)

    /** `DetailScreen.playFile`'s `known` for a file on the page. */
    private fun known(f: LibraryFile) = Position(f.position, f.duration, f.playedAt).takeIf { f.duration > 0 }

    // ----- D11-13: the prefetched point after a freeze

    @Test fun resumeAfterAFreezeStartsAtThePagesNewerPointNotThePrefetchedOne() = runTest {
        // The title page's prefetch (GET /api/playback/78593 at 09:10:34) was held through the freeze and answered
        // 383.862 before the held saves were written (09:11:05.149 vs the 431.619 save's .155).
        val early = Position(383.862, duration, 1795425019.8245385)
        // Meanwhile the page (TitleRefresh.after) put the closing point over the library's equally old answer.
        val shown = LibraryItem(key = "movie:1", kind = "movie", name = "Long",
            files = listOf(LibraryFile(media, position = 383.862, duration = duration, playedAt = 1795425019.8245385)))
        val closing = Point(431.619, duration, 1795425034.6625385)
        var store = mapOf(78593L to closing) // the device's unsent points: the closing save, until its 204
        var page = shown
        TitleRefresh.after(shown, saving = null, unsent = { store }, offset = { offset }, nowSec = { now },
            flush = { store = emptyMap() }, library = { shown }, show = { page = it })
        val file = page.files.single()
        assertEquals("the page says 12:48 left", "12:48", com.clearstream.android.player.clock(file.duration - file.position))
        // The closing save's 204 has emptied the device's store: only the page's point says 431.619.
        val start = begin(early, known(file))
        assertEquals("not hls?start=383.86", 431.619, start.at, 0.001)
        assertEquals(431.619, start.saved!!.position, 0.001)
        assertFalse(start.blind)
    }

    @Test fun aPrefetchedPointNewerThanThePagesStillWins() {
        // Another screen saved 900 after the page drew its 431.619: the prefetch saw it, and it wins.
        val page = Position(431.619, duration, 1795425034.66)
        assertEquals(900.0, begin(Position(900.0, duration, 1795425060.0), page).at, 0.0)
        // The same time: the server's answer (it is the server's own point).
        assertEquals(383.862, begin(Position(383.862, duration, 1795425034.66), page).at, 0.0)
        // A card's point carries no time (Continue watching): a heard answer wins, as D11-2 left it.
        assertEquals(383.862, begin(Position(383.862, duration, 1795425019.82), Position(431.619, duration)).at, 0.0)
        // A page point stamped in the future (a clock set wrong) or over a week old doesn't win.
        assertEquals(383.862, begin(Position(383.862, duration, 1795425019.82), Position(431.619, duration, now + 600)).at, 0.0)
        // With no answer the page's point stands in, as before (D11-2).
        assertEquals(431.619, begin(null, page).at, 0.0)
        // The device's own newer unsent point still wins over both.
        assertEquals(500.0, begin(Position(383.862, duration, 1795425019.82), page, Point(500.0, duration, now - 2)).at, 0.0)
    }

    // ----- D11-14: the title page's main button says what it does

    private fun film(position: Double, hidden: Boolean, playedAt: Double = now - 600) =
        LibraryFile(media, position = position, duration = duration, hidden = hidden, playedAt = playedAt)

    @Test fun aTitleRemovedFromContinueWatchingSaysResumeWhenPlayResumes() {
        // Removed from Continue watching at 396.999: the library gives no `resume`, and the button said "Play" while
        // the player opened hls?start=397.00.
        val hidden = LibraryItem(key = "movie:1", kind = "movie", name = "Long", files = listOf(film(396.999, hidden = true)), resume = null)
        val main = TitleMain.pick(hidden, null)!!
        assertEquals("Resume · 13:23 left", main.label)
        assertTrue(main.resumes)
        assertEquals(78593L, main.file!!.media.id)
        // A film never watched, or watched to its end, still says Play (the player starts it at 0:00).
        assertEquals("Play", TitleMain.pick(hidden.copy(files = listOf(film(0.0, false, 0.0))), null)!!.label)
        assertEquals("Play", TitleMain.pick(hidden.copy(files = listOf(film(1190.0, false))), null)!!.label)
        // A peek (past 5 s, under Continue watching's two minutes): the player resumes it, so the button says so.
        assertEquals("Resume · 19:20 left", TitleMain.pick(hidden.copy(files = listOf(film(40.0, false))), null)!!.label)
        // Continue watching's own resume is unchanged.
        val listed = film(396.999, hidden = false)
        assertEquals("Resume · 13:23 left", TitleMain.pick(hidden.copy(files = listOf(listed), resume = listed), null)!!.label)
    }

    @Test fun aHiddenEpisodeSaysResumeAndAnUnwatchedOneSaysPlay() {
        val ep = InventoryEpisode(season = 1, episode = 1, status = "ready", mediaIds = listOf(78593))
        val inventory = SeriesEpisodes(title = Title(id = "s1", kind = "series", title = "Show"), episodes = listOf(ep))
        val show = LibraryItem(key = "series:s1", kind = "series", name = "Show",
            files = listOf(film(396.999, hidden = true).copy(season = 1, episodes = listOf(1))))
        val main = TitleMain.pick(show, inventory)!!
        assertEquals("Resume S1 E1 · 13:23 left", main.label)
        assertEquals(ep, main.episode)
        assertEquals("Play S1 E1", TitleMain.pick(show.copy(files = listOf(film(0.0, false, 0.0).copy(season = 1, episodes = listOf(1)))), inventory)!!.label)
        // The episode's file not on the page (asked for when pressed): the page knows no point, so "Play".
        val elsewhere = TitleMain.pick(show.copy(files = emptyList()), inventory)!!
        assertEquals("Play S1 E1", elsewhere.label)
        assertNull(elsewhere.file)
        assertFalse(elsewhere.resumes)
    }

    @Test fun continueWatchingsThirtySecondRuleIsKept() {
        // A hidden title watched on for 20 s stays out of Continue watching (the server's 30 s rule, as TitleRefresh
        // applies it), and the page's button still tells the truth about it.
        val shown = LibraryItem(key = "movie:1", kind = "movie", name = "Long", files = listOf(film(396.999, hidden = true)))
        val page = TitleRefresh.item(shown, null, mapOf(78593L to Point(416.999, duration, now - 1)), offset, now)
        assertTrue(page.files.single().hidden)
        assertNull(page.resume)
        assertEquals("Resume · 13:03 left", TitleMain.pick(page, null)!!.label)
    }
}
