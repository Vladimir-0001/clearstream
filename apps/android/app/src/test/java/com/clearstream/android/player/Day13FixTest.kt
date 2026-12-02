package com.clearstream.android.player

import com.clearstream.android.api.ContinueItem
import com.clearstream.android.api.Display
import com.clearstream.android.api.LibraryItem
import com.clearstream.android.api.MediaItem
import com.clearstream.android.api.Title
import com.clearstream.android.ui.TitleMain
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Day 13, Android fixes team (docs/PLAY-NOW.md "Day 13: Android fixes (device QA)"): device QA's D13-5 (presses counted
 * from the stopped player; a replaced start's session never ended), D13-6 (the edge's pause during a grouped seek),
 * D13-2 (the downloading title page's words and Play) and D13-3 (the end card's place for a screen reader).
 */
@OptIn(ExperimentalCoroutinesApi::class)
class Day13FixTest {
    // ----- D13-5: the seek's base, and a start replaced on its way

    /**
     * The TV's scrubber and the controller on the test clock. The old player stopped at [FROZEN] (QA: 241.94 s) once the
     * first start took its spot, and stays there until a load lands. The ticker refreshes the state every 500 ms
     * (`refresh`). A start's `/hls` answer comes [OPEN_MS] after it is sent; a press in between replaces its load
     * (`loadJob.cancel()`). [before]: day 12's code: the scrubber's press counts from `state.position`, which `refresh`
     * set to the newest spot not yet taken, else the player's position, and openSession's start is cancelled with its
     * load. Now: both count from `StartPacer.base`, and the start is `StartPacer.owned`.
     */
    private class Remote(val scope: TestScope, val before: Boolean) {
        val p = StartPacer({ scope.testScheduler.currentTime })
        var position = FROZEN
        var shown = FROZEN // state.position
        val starts = mutableListOf<Double>()
        val ended = mutableListOf<Double>()
        var landed: Double? = null
        private var job: Job? = null
        private val ticker = scope.launch {
            delay(250)
            while (true) {
                refresh()
                delay(500)
            }
        }

        fun refresh() {
            shown = if (before) p.wanted ?: position else p.base(position)
        }

        fun press(seconds: Double) {
            val t = ((if (before) shown else p.base(position)) + seconds).coerceIn(0.0, 269.0)
            p.ask(t) // seekTo → seekLater
            job?.cancel()
            job = scope.launch {
                val at = p.next() ?: return@launch
                val open: suspend () -> Double = { starts += at; delay(OPEN_MS); at }
                val s = if (before) open() else StartPacer.owned(open) { ended += it }
                p.landed()
                position = s
                landed = s
            }
            refresh()
        }

        fun stop() = ticker.cancel()
    }

    private fun TestScope.burst(remote: Remote) {
        repeat(30) { // QA's D burst: 30 left presses, 0.78 s apart
            remote.press(-10.0)
            advanceTimeBy(780)
        }
        advanceTimeBy(5_000)
        remote.stop()
        advanceUntilIdle()
    }

    @Test fun pressesAddToTheSeekPendingUntilItLandsAndTheFilmGoesTo0() = runTest {
        // Before: a tick between a start taking its spot and the next press set state.position to the stopped
        // player's 241.94, and the presses went on from there. QA's starts went 211.94 → … → 91.94 → 211.95.
        val before = Remote(this, before = true)
        burst(before)
        assertTrue("a start went back up: ${before.starts}", before.starts.zipWithNext().any { (a, b) -> b > a })
        assertTrue("landed far from 0:00 (QA 2:12): ${before.landed}", before.landed!! > 100.0)
        assertTrue("no replaced start was ended", before.ended.isEmpty())

        val now = Remote(this, before = false)
        burst(now)
        assertTrue("no start went back up: ${now.starts}", now.starts.zipWithNext().all { (a, b) -> b <= a })
        assertEquals("30 presses of 10 s from 241.94: 0:00", 0.0, now.landed!!, 0.0)
        assertNull("nothing pending once it landed", now.p.target)
        assertEquals("each replaced start's session ended, the landed one kept", now.starts.dropLast(1), now.ended)
        println("D13-5 before: starts ${before.starts} landed ${before.landed}; now: starts ${now.starts} landed ${now.landed}")
    }

    @Test fun theTargetIsTheSpotOnItsWayUntilItLands() = runTest {
        val p = StartPacer({ testScheduler.currentTime })
        assertEquals(241.94, p.base(241.94), 0.0)
        p.ask(211.94)
        assertEquals(211.94, p.base(241.94), 0.0)
        assertEquals(211.94, p.take()!!, 0.0)
        assertNull(p.wanted)
        assertEquals("taken, not landed: still the base", 211.94, p.base(241.94), 0.0)
        p.ask(201.94)
        assertEquals("the newest spot asked wins", 201.94, p.target!!, 0.0)
        p.take()
        p.landed()
        assertNull(p.target)
        assertEquals(195.0, p.base(195.0), 0.0)
        p.ask(100.0)
        p.take()
        p.reset()
        assertNull("a new viewing", p.target)
    }

    @Test fun aStartReplacedOnItsWayEndsItsSessionAndAKeptOneIsNot() = runTest {
        val ended = mutableListOf<String>()
        var got: String? = null
        val replaced = launch { got = StartPacer.owned({ delay(150); "s1" }) { ended += it } }
        advanceTimeBy(80) // the next press, 80 ms after the start
        replaced.cancel()
        advanceUntilIdle()
        assertNull("the replaced load goes no further", got)
        // Was: the answer was dropped with the load, and the session ran on with no DELETE.
        assertEquals(listOf("s1"), ended)

        launch { got = StartPacer.owned({ delay(150); "s2" }) { ended += it } }
        advanceUntilIdle()
        assertEquals("s2", got)
        assertEquals(listOf("s1"), ended)
    }

    // ----- D13-6: the edge during a grouped seek

    @Test fun noEdgeCheckWhileASeekIsPending() {
        // The old spot's picture 1.5 s from the edge, the figure just heard: a pause, as before.
        assertEquals(EventEdge.Step.STOP, EventEdge.step(258.5, 260.0, 500, null))
        // A seek pending (StartPacer.target): it plays on; the seek's load replaces it. Was a pause that cancelled the seek.
        assertEquals(EventEdge.Step.PLAY, EventEdge.step(258.5, 260.0, 500, null, seeking = true))
        assertEquals(EventEdge.Step.PLAY, EventEdge.step(258.5, 260.0, 30_000, 6_000, seeking = true))
        assertEquals(EventEdge.Step.PLAY, EventEdge.step(250.0, 260.0, 30_000, null, seeking = true))
    }

    @Test fun theEdgesWordsGoWithTheEdgeAndItsPauseDoesNotCarryOver() {
        val edgeWords = EventEdge.waitWords(267.0)
        assertTrue(EventEdge.edgeWords(edgeWords))
        assertTrue(EventEdge.edgeWords(EventEdge.words(267.0)))
        assertFalse(EventEdge.edgeWords("Reconnecting…"))
        assertFalse(EventEdge.edgeWords(null))
        // Before: the seek's load kept the edge's pause and words, and once ready the words became
        // "Ready. Paused at 0:00." (PauseKept.readyNote) under a film no one had paused.
        assertEquals("Ready. Paused at 0:00.", PauseKept.readyNote(edgeWords, 0.0))
        assertNull(EventEdge.leaveWords(edgeWords))
        assertNull("no words left to turn into a pause's", PauseKept.readyNote(EventEdge.leaveWords(edgeWords), 0.0))
        assertEquals("a load's own words stay", "Reconnecting…", EventEdge.leaveWords("Reconnecting…"))
        assertEquals(StartPacer.SLOW_DOWN, EventEdge.leaveWords(StartPacer.SLOW_DOWN))
        // Leaving the edge's pause plays; any other load keeps the viewer's pause (PauseKept), as before.
        assertTrue(EventEdge.leavePlays(fromEdge = true, fresh = false))
        assertFalse(EventEdge.leavePlays(fromEdge = false, fresh = false))
        assertTrue(EventEdge.leavePlays(fromEdge = false, fresh = true))
    }

    // ----- D13-2: the downloading title page

    private val film11 = MediaItem(id = 11, title = "Sandbox Seeded Film 49611", kind = "video", size = 9)
    private val downloading = LibraryItem(key = "movie:11", kind = "movie", name = "Sandbox Seeded Film 49611", year = "2025", fileCount = 1)

    @Test fun aDownloadingTitleOffersThePartContinueWatchingPlays() {
        val card = ContinueItem(film11, position = 130.0, duration = 270.0)
        // Before: no Play, and "It plays here once it has finished." while Continue watching played it at once.
        assertNull(TitleMain.pick(downloading, null))
        val main = TitleMain.pick(downloading, null, listOf(card))!!
        assertEquals("Resume · 2:20 left", main.label)
        assertEquals(11L, main.file!!.media.id)
        assertEquals(130.0, main.file!!.position, 0.0)
        assertTrue(main.resumes)
        assertEquals("Still downloading to your library. You can watch what has downloaded so far.", TitleMain.downloadingWords(playable = true))
        // Another film's card is not this one's.
        val other = ContinueItem(film11.copy(id = 12), position = 130.0, duration = 270.0)
        assertNull(TitleMain.pick(downloading, null, listOf(other)))
        assertEquals("Downloading to your library now. Play shows here once it has finished.", TitleMain.downloadingWords(playable = false))
    }

    @Test fun aCatalogTitleMatchesByItsIdAndAListedFileIsUnchanged() {
        val title = Title(id = "tt0133093", kind = "movie", title = "The Matrix")
        val item = LibraryItem(key = "movie:tt0133093", kind = "movie", name = "The Matrix", title = title, fileCount = 1)
        val card = ContinueItem(film11.copy(id = 40), 600.0, 8160.0, Display(title = "The Matrix", titleId = "tt0133093"))
        assertEquals(40L, TitleMain.continuingPart(item, listOf(card))?.media?.id)
        assertNull("a title-less key doesn't match a catalog title's card",
            TitleMain.continuingPart(downloading, listOf(card.copy(media = film11.copy(id = 99)))))
        // A title with a file listed: the page's own rules, the card not asked.
        val ready = item.copy(files = listOf(com.clearstream.android.api.LibraryFile(film11.copy(id = 41))))
        assertNull(TitleMain.continuingPart(ready, listOf(card)))
        assertEquals(41L, TitleMain.pick(ready, null, listOf(card))!!.file!!.media.id)
    }

    // ----- D13-3: the end card first for a screen reader

    @Test fun theEndCardIsReadBeforeTheControls() {
        // Every control keeps Compose's default traversalIndex, 0; the card's group is read first while it shows.
        assertTrue(EndCard.TRAVERSAL < 0f)
    }

    private companion object {
        const val FROZEN = 241.94
        const val OPEN_MS = 150L
    }
}
