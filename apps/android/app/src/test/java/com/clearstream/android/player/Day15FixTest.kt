package com.clearstream.android.player

import com.clearstream.android.api.ContinueItem
import com.clearstream.android.api.LibraryFile
import com.clearstream.android.api.LibraryItem
import com.clearstream.android.api.MediaItem
import com.clearstream.android.ui.EndCardKeys
import com.clearstream.android.ui.PlayerKeys
import com.clearstream.android.ui.TitleMain
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Day 15, Android fixes team (docs/PLAY-NOW.md "Day 15: Android fixes (device QA)"): device QA's D15-3 (the end card's
 * Right still went to Replay under it, and Right on the seek bar there seeked), D15-2 (the downloading page said "Play"
 * for a point past 95 % that Play resumes) and D15-1 (three Back 10 presses 0.8 s apart made two `/hls` starts on the TV).
 * Each test asserts or prints the day-14 behaviour beside the new one.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class Day15FixTest {
    // ----- D15-3: the stage lets the end card's arrows through

    /** The day-14 stage rule (c55008d): with the controls hidden, paused puts the remote on the controls, else skips. */
    private fun day14(paused: Boolean) = if (PlayerKeys.arrowSkips(paused)) EndCardKeys.Arrow.SKIP else EndCardKeys.Arrow.CONTROLS

    /**
     * Where Right from Watch again lands, modelled on Compose's order: the key goes to the focused button (which takes no
     * arrow), then up to the stage; only if the stage leaves it does focus move by the card's own Right (EndCard.right).
     */
    private fun rightFromWatchAgain(stage: EndCardKeys.Arrow): String = when (stage) {
        EndCardKeys.Arrow.CONTROLS -> "Replay under the card" // focusPlay: the controls' Play button, Replay at the end
        EndCardKeys.Arrow.SKIP -> "a 10 s skip"
        EndCardKeys.Arrow.CARD -> "Watch again" // the card's first button
        EndCardKeys.Arrow.PASS -> EndCard.right(listOf(EndCard.Button.AGAIN, EndCard.Button.CLOSE), EndCard.Button.AGAIN)!!.name
    }

    @Test
    fun rightFromWatchAgainReachesClose() {
        // QA: a film's end, paused, controls hidden, the remote on Watch again (not on the stage).
        val before = rightFromWatchAgain(day14(paused = true))
        val now = rightFromWatchAgain(EndCardKeys.arrow(paused = true, endCard = true, onStage = false))
        println("D15-3 Right from Watch again: day 14 went to $before; now $now")
        assertEquals("Replay under the card", before)
        assertEquals("CLOSE", now)
    }

    @Test
    fun anArrowAtTheEndCardNeverSkipsNorLeavesTheCard() {
        for (paused in listOf(true, false)) for (onStage in listOf(true, false)) {
            val a = EndCardKeys.arrow(paused, endCard = true, onStage = onStage)
            assertNotEquals(EndCardKeys.Arrow.SKIP, a)
            assertNotEquals(EndCardKeys.Arrow.CONTROLS, a)
            // From the bare picture the remote goes to the card; from its buttons the arrow passes on.
            assertEquals(if (onStage) EndCardKeys.Arrow.CARD else EndCardKeys.Arrow.PASS, a)
        }
        // The seek bar's Left and Right: no seek at the end card (QA: Right there seeked to 54.1 s and played on).
        assertFalse(EndCardKeys.barSeeks(endCard = true))
        assertTrue(EndCardKeys.barSeeks(endCard = false))
        // Without the card, D11-4 as before: paused puts the remote on the controls, playing skips.
        assertEquals(EndCardKeys.Arrow.CONTROLS, EndCardKeys.arrow(paused = true, endCard = false, onStage = true))
        assertEquals(EndCardKeys.Arrow.SKIP, EndCardKeys.arrow(paused = false, endCard = false, onStage = true))
    }

    // ----- D15-2: the downloading page's label follows the downloading start rule

    private val film = MediaItem(id = 78613, title = "Sandbox Film", kind = "video", size = 9)

    /** A title still downloading: no file listed, its part on Continue watching at [position] of 270 s. */
    private fun downloadingPage(position: Double) =
        TitleMain.pick(LibraryItem(key = "movie:78613", kind = "movie", name = "Sandbox Film"), null,
            listOf(ContinueItem(film, position = position, duration = 270.0, playedAt = 1.0)))!!

    @Test
    fun theDownloadingPageSaysResumeWherePlayResumes() {
        val main = downloadingPage(261.205) // QA: the edge's pause, 96.7 %
        println("D15-2 downloading page at 96.7 %: day 14 said \"Play\" (resumePoint ${resumePoint(261.205, 270.0)}); now \"${main.label}\"")
        assertEquals(0.0, resumePoint(261.205, 270.0), 0.0) // day 14's label rule: no resume, so "Play" and no From the beginning
        assertEquals("Resume · ${clock(270.0 - 261.205)} left", main.label)
        assertTrue("From the beginning shows", main.resumes)
        // The player starts it there (EventEdge.resumeAt, the day-14 rule): the label and the start agree.
        assertEquals(261.205, TitleMain.resumesAt(main.file!!, downloading = true), 0.0)
        // Unchanged: a point under 5 s plays from the start; a downloaded file keeps the 95 % rule (the player's too).
        assertEquals("Play", downloadingPage(3.0).label)
        val done = LibraryFile(film, position = 261.205, duration = 270.0)
        val downloaded = TitleMain.pick(LibraryItem(key = "movie:78613", kind = "movie", name = "F", files = listOf(done), resume = done), null)!!
        assertEquals("Play", downloaded.label)
        assertFalse(downloaded.resumes)
        assertEquals(0.0, TitleMain.resumesAt(done, downloading = false), 0.0)
        // A part-watched point says Resume either way.
        assertEquals("Resume · 2:30 left", downloadingPage(120.0).label)
    }

    // ----- D15-1: a burst of presses waits longer on the TV

    /**
     * The controller's event seek path on the test clock: every press is [StartPacer.pressed]; one in the player's
     * buffer starts nothing, the others ask ([StartPacer.ask]) and a load takes the newest spot ([StartPacer.next]).
     * Returns the starts and when each went (ms).
     */
    private class Presses(val scope: TestScope, burstQuietMs: Long) {
        val p = StartPacer({ scope.testScheduler.currentTime }, burstQuietMs = burstQuietMs)
        val starts = mutableListOf<Pair<Double, Long>>()
        private var job: Job? = null

        fun press(t: Double, inBuffer: Boolean) {
            p.pressed()
            if (inBuffer) return // player.seekTo
            p.ask(t)
            job?.cancel()
            job = scope.launch {
                val at = p.next() ?: return@launch
                starts += at to scope.testScheduler.currentTime
                delay(300) // /hls and the new source
                p.landed()
            }
        }
    }

    /**
     * QA t1d: Back 10 three times 0.8 s apart from the edge's pause at 260.9; the first stays in the buffer. The starts'
     * times count from the first press.
     */
    private fun TestScope.threeBack10(burstQuietMs: Long): List<Pair<Double, Long>> {
        val t0 = testScheduler.currentTime
        val r = Presses(this, burstQuietMs)
        r.press(250.9, inBuffer = true)
        testScheduler.advanceTimeBy(800)
        r.press(240.9, inBuffer = false)
        testScheduler.advanceTimeBy(800)
        r.press(230.9, inBuffer = false)
        testScheduler.advanceUntilIdle()
        return r.starts.map { (at, t) -> at to t - t0 }
    }

    @Test
    fun threeBack10PressesMakeOneStartOnTheTv() = runTest {
        val before = threeBack10(StartPacer.QUIET_MS) // day 14 (and the phone): 0.7 s for every press
        val tv = threeBack10(StartPacer.BURST_QUIET_MS)
        println("D15-1 three Back 10 0.8 s apart: day 14 starts=$before; TV now starts=$tv")
        assertEquals(listOf(240.9, 230.9), before.map { it.first })
        assertEquals(listOf(230.9), tv.map { it.first })
        assertEquals(1600L + StartPacer.BURST_QUIET_MS, tv.single().second) // 1.2 s after the last press
    }

    @Test
    fun aSinglePressStaysFast() = runTest {
        val r = Presses(this, StartPacer.BURST_QUIET_MS)
        r.press(200.0, inBuffer = false)
        testScheduler.advanceUntilIdle()
        assertEquals(listOf(200.0 to StartPacer.QUIET_MS), r.starts) // 0.7 s, as before
        // A press 1.5 s after the last one is a press of its own: 0.7 s again (after the 2 s gap from the last start).
        testScheduler.advanceTimeBy(5_000)
        val t0 = testScheduler.currentTime
        r.press(190.0, inBuffer = false)
        testScheduler.advanceUntilIdle()
        assertEquals(t0 + StartPacer.QUIET_MS, r.starts.last().second)
        // A held key (repeats 50 ms apart, all outside the buffer): still one start, at the last spot.
        val held = Presses(this, StartPacer.BURST_QUIET_MS)
        repeat(20) { i -> held.press(300.0 - 10 * i, inBuffer = false); testScheduler.advanceTimeBy(50) }
        testScheduler.advanceUntilIdle()
        assertEquals(listOf(110.0), held.starts.map { it.first })
        // reset forgets the burst: a new viewing's first press is fast.
        val p = StartPacer({ testScheduler.currentTime }, burstQuietMs = StartPacer.BURST_QUIET_MS)
        p.pressed(); p.pressed(); p.reset(); p.pressed(); p.ask(1.0)
        assertEquals(StartPacer.QUIET_MS, p.waitMs())
    }
}
