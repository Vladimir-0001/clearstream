package com.clearstream.android.player

import com.clearstream.android.api.ApiException
import com.clearstream.android.api.InventoryEpisode
import com.clearstream.android.api.LibraryFile
import com.clearstream.android.api.LibraryItem
import com.clearstream.android.api.MediaItem
import com.clearstream.android.api.Position
import com.clearstream.android.api.SeriesEpisodes
import com.clearstream.android.api.StartReport
import com.clearstream.android.api.Title
import com.clearstream.android.ui.TitleMain
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Day 13, apps team (docs/PLAY-NOW.md "Day 13: apps"): one ask for the server's point per Back (D12-10), the decoder
 * retry and the real mode in the start report (D12-13), the next episode on its way (D12-17), and the screens card
 * asking again while it shows (the web player's U12-6).
 */
@OptIn(ExperimentalCoroutinesApi::class)
class Day13AppsTest {
    // ----- D12-10: one ask per Back

    /** The asks one Back made for file 13 with a blind point, in device QA 2's order (12:32:18.573 – .865). */
    private suspend fun aBack(points: PointAsk, at: (Long) -> Unit) {
        val blind = Point(150.0, 1300.0, 1.0, blind = true)
        at(0); UnsentFlush.clear(13, blind) { points.get(it) } // the pause's save
        at(50); UnsentFlush.clear(13, blind) { points.get(it) } // the closing save, which replaced it
        at(63); UnsentFlush.clear(13, blind) { points.get(it) } // the title page's flush of unsent points
        at(292); runCatching { points.get(13) } // the title page's prefetch
    }

    @Test fun oneBackAsksTheServersPointOnceNotFourTimes() = runTest {
        var clock = 0L
        val asks = mutableListOf<Long>()
        val points = PointAsk({ clock }) { asks += clock; throw ApiException(500, "Internal Server Error") }
        aBack(points) { clock = it }
        // Was 4 (one per caller; QA's log: .573, .623, .636, .865).
        assertEquals("one ask for the Back", listOf(0L), asks)
    }

    @Test fun theSharedFailureKeepsTheBlindPointAsEachAskDid() = runTest {
        val points = PointAsk({ 0L }) { throw ApiException(500, "Internal Server Error") }
        val blind = Point(150.0, 1300.0, 1.0, blind = true)
        repeat(3) { assertEquals(UnsentFlush.Clear.KEEP, UnsentFlush.clear(13, blind) { points.get(it) }) }
        val gone = PointAsk({ 0L }) { throw ApiException(0, "unreachable") }
        assertEquals(UnsentFlush.Clear.UNREACHABLE, UnsentFlush.clear(13, blind) { gone.get(it) })
    }

    @Test fun anAskOnItsWayIsWaitedForAndAnAnswerServesForFiveSeconds() = runTest {
        val asks = mutableListOf<Long>()
        val points = PointAsk({ testScheduler.currentTime }) { asks += testScheduler.currentTime; delay(400); Position(431.6, 1300.0) }
        val got = (1..3).map { async { points.get(13) } }.awaitAll()
        assertEquals("three callers at once: one ask", 1, asks.size)
        assertTrue(got.all { it.position == 431.6 })
        advanceTimeBy(4_000)
        points.get(13)
        assertEquals("4 s after the answer: still shared", 1, asks.size)
        advanceTimeBy(1_500)
        points.get(13)
        assertEquals("past 5 s (the viewing's 10 s saves): asked afresh", 2, asks.size)
        points.get(14)
        assertEquals("another file: its own ask", 3, asks.size)
    }

    @Test fun aSaveTheServerTookDropsTheSharedAnswer() = runTest {
        var asks = 0
        val points = PointAsk({ 0L }) { asks++; Position(100.0 + asks, 1300.0) }
        assertEquals(101.0, points.get(13).position, 0.0)
        points.changed(13) // the closing save went through: the server's point moved
        assertEquals("the page's prefetch then asks again", 102.0, points.get(13).position, 0.0)
        assertEquals(2, asks)
    }

    @Test fun aCancelledAskerLeavesTheOthersToAskForThemselves() = runTest {
        var asks = 0
        val points = PointAsk({ testScheduler.currentTime }) { asks++; delay(1_000); Position(7.0, 10.0) }
        val first = launch { runCatching { points.get(13) } }
        advanceTimeBy(100)
        val second = async { points.get(13) }
        advanceTimeBy(100)
        first.cancel() // its viewing closed
        assertEquals(7.0, second.await().position, 0.0)
        assertEquals("the waiting caller asked again", 2, asks)
    }

    // ----- D12-13: the start report says the decoder retry and the mode that plays

    @Test fun aForcedSessionIsReportedAsTheConversionAndTheRetrySaysWhy() {
        // Was: mode "remux" (playback-info's plan) while the conversion played, and nothing about the retry.
        assertEquals("transcode", Starts.mode("remux", forced = true))
        assertEquals("remux", Starts.mode("remux", forced = false))
        assertEquals("direct", Starts.mode("direct", forced = true))
        val r = Starts.report(Starts.mode("remux", true), greedy = true, stored = 2, position = 61.0, audioTracks = 1,
            agent = "Clearstream Android", retried = "ERROR_CODE_DECODING_FAILED")
        assertEquals("transcode", r.mode)
        assertEquals("decoder_retry", r.reason)
        assertEquals("ERROR_CODE_DECODING_FAILED", r.error)
        val json = kotlinx.serialization.json.Json { ignoreUnknownKeys = true; coerceInputValues = true; explicitNulls = false } // ApiClient.json
        assertEquals(
            """{"event":"start","mode":"transcode","native":true,"engine":"exoplayer","greedy":true,"cached_fragments":2,""" +
                """"position":61.0,"audio_tracks":1,"agent":"Clearstream Android","reason":"decoder_retry","error":"ERROR_CODE_DECODING_FAILED"}""",
            json.encodeToString(StartReport.serializer(), r),
        )
        val plain = Starts.report("remux", greedy = false, stored = null, position = 0.0, audioTracks = 1, agent = "")
        assertNull("a plain start says no reason", plain.reason)
        assertTrue("and sends neither field", !json.encodeToString(StartReport.serializer(), plain).contains("reason"))
    }

    // ----- D12-17: the next episode on its way

    private fun file(id: Long, s: Int?, e: Int?) =
        LibraryFile(MediaItem(id = id, title = "Ep", kind = "video", relPath = "Show.S01E0$e.mp4"), s, listOfNotNull(e))
    private val e1 = file(1, 1, 1)
    // QA 2's "Sandbox Seeded Show": no catalog match, E1 ready, E2 still downloading (in file_count, not in files).
    private val uncatalogued = LibraryItem(key = "series:1", kind = "series", name = "Sandbox Seeded Show", files = listOf(e1), fileCount = 2)

    @Test fun anUncataloguedShowSaysItsFilesStillDownloading() {
        // Was: the page listed only E1 and said nothing.
        assertEquals(1, TitleMain.moreDownloading(uncatalogued, null))
        assertEquals("1 more file of this show is still downloading to your library. It plays here once finished.",
            TitleMain.moreWords(1))
        assertEquals("2 more files of this show are still downloading to your library. They play here once finished.",
            TitleMain.moreWords(2))
        assertEquals("all there", 0, TitleMain.moreDownloading(uncatalogued.copy(fileCount = 1), null))
        assertEquals("nothing to play yet: D11-11's own note", 0, TitleMain.moreDownloading(uncatalogued.copy(files = emptyList()), null))
        assertEquals("a film's versions", 0, TitleMain.moreDownloading(uncatalogued.copy(kind = "movie"), null))
    }

    @Test fun theEndCardOfTheLastReadyEpisodeSaysTheNextIsOnItsWay() {
        assertEquals(TitleMain.moreWords(1), TitleMain.onItsWay(uncatalogued, null, e1, null))
        val two = uncatalogued.copy(files = listOf(e1, file(2, 1, 2)), fileCount = 3)
        assertNull("not the last ready file: Next Episode covers it", TitleMain.onItsWay(two, null, e1, null))
        // A show the catalog knows: the episode by name.
        val ep = { n: Int, status: String -> InventoryEpisode(1, n, status = status, mediaIds = if (status == "ready") listOf(n.toLong()) else emptyList()) }
        val inv = SeriesEpisodes(Title(id = "s1", kind = "series", title = "Show"), listOf(ep(1, "ready"), ep(2, "downloading"), ep(3, "missing")))
        val known = uncatalogued.copy(title = Title(id = "s1", kind = "series", title = "Show"))
        assertEquals("S1 E2 is still downloading to your library. It plays here once finished.", TitleMain.onItsWay(known, inv, e1, inv.episodes[0]))
        assertNull("the next one is missing: nothing on its way", TitleMain.onItsWay(known, inv, file(2, 1, 2), inv.episodes[1]))
        assertNull("a film", TitleMain.onItsWay(known.copy(kind = "movie"), inv, e1, null))

        val request = PlayRequest(e1.media, "Show", "S1 E1", season = 1, episode = 1, onItsWay = TitleMain.onItsWay(uncatalogued, null, e1, null))
        val end = PlayerState(active = true, request = request, atEnd = true, duration = 600.0, position = 600.0)
        assertEquals(TitleMain.moreWords(1), EndCard.onItsWay(end))
        assertNull("once the server names a next episode, the card offers it instead",
            EndCard.onItsWay(end.copy(next = NextUp(1, 2, "", 2))))
    }

    // ----- U12-6: the screens card asks again while it shows

    private val words = "Your other screen (Roku) has had this screen's place since 03:10: one account can play on 2 screens at once."
    private val card = PlayerState(active = true, error = words, takeBack = words)

    @Test fun newWordsReplaceTheCardsOnlyWhenTheyDiffer() {
        val quiet = words.replace("at once.", "at once. Your NAS hasn't heard from it since 03:12.")
        val next = ScreensCard.refreshed(card, quiet)!!
        assertEquals(quiet, next.error)
        assertTrue("still the card (Play here instead)", ScreensCard.shows(next))
        assertNull("the same words: not set again", ScreensCard.refreshed(card, words))
        assertNull("no words, or no answer: kept", ScreensCard.refreshed(card, null))
        assertNull("the card went", ScreensCard.refreshed(card.copy(error = null), quiet))
        val failed = card.copy(said = "That didn't work. Try again.")
        assertEquals("a failed take-back's words stay", "That didn't work. Try again.", ScreensCard.refreshed(failed, quiet)!!.said)
    }

    @Test fun theCardAsksEvery12sWhileItShowsAndStopsWhenItGoes() = runTest {
        var showing = true
        val asked = mutableListOf<Long>()
        val job = launch { ScreensCard.askAgain({ showing }, { asked += testScheduler.currentTime; "w" }) {} }
        advanceTimeBy(11_000)
        assertEquals("not before 12 s", 0, asked.size)
        advanceTimeBy(26_000)
        assertEquals(listOf(12_000L, 24_000L, 36_000L), asked)
        showing = false // Play here instead
        advanceTimeBy(60_000)
        assertEquals(3, asked.size)
        assertTrue("and it ended", job.isCompleted)
    }
}
