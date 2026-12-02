package com.clearstream.android.player

import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Day 12, apps team (docs/PLAY-NOW.md "Day 12: apps and the start limit"): the NAS's start limit (20 event-HLS starts
 * per sign-in in 10 s; the 21st `/hls` ask gets 429 with Retry-After). Android's openSession showed the error card on
 * a 429 (a stopped film), and each event seek outside the buffer was its own start. [StartPacer] is the rule both
 * PlaybackController.openSession (its 429 branch: `afterLimit`) and seekLater (`ask`, `next`) run; these tests drive
 * it as they do, on the coroutine test clock.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class Day12LimitTest {
    private fun TestScope.pacer() = StartPacer({ testScheduler.currentTime })

    /** openSession as the controller runs it: [answers] are the NAS's replies in turn (429 with a Retry-After, or 200). */
    private suspend fun TestScope.open(p: StartPacer, from: Double, answers: ArrayDeque<Double?>, asks: MutableList<Pair<Long, Double>>): Double? {
        var at = from
        while (true) {
            p.started()
            asks += testScheduler.currentTime to at
            if (answers.isEmpty()) return at // 200: the session at this spot
            at = p.afterLimit(answers.removeFirst(), at) ?: return null
        }
    }

    /** seekLater as the controller runs it: the newest target replaces the job on its way. */
    private class Seeks(val scope: TestScope, val p: StartPacer) {
        val starts = mutableListOf<Pair<Long, Double>>()
        private var job: Job? = null
        fun seek(t: Double) {
            p.ask(t)
            job?.cancel()
            job = scope.launch { p.next()?.let { starts += scope.testScheduler.currentTime to it } }
        }
    }

    private fun busiest(times: List<Long>) = times.maxOfOrNull { a -> times.count { it >= a && it < a + 10_000 } } ?: 0

    @Test fun aLimitedStartWaitsRetryAfterAndStartsTheNewestSpot() = runTest {
        val p = pacer()
        val asks = mutableListOf<Pair<Long, Double>>()
        var started: Double? = null
        launch { started = open(p, 600.0, ArrayDeque(listOf(3.0)), asks) } // 429 Retry-After 3, then 200
        advanceTimeBy(1000)
        p.ask(610.0) // the viewer moves on meanwhile
        advanceTimeBy(500)
        p.ask(640.0)
        advanceTimeBy(1400)
        assertEquals("nothing asked before Retry-After is over", 1, asks.size)
        advanceUntilIdle()
        // Was: the 429 threw into the error card ("This screen started the film 20 times…"), and nothing more.
        assertEquals(listOf(0L to 600.0, 3000L to 640.0), asks)
        assertEquals("plays at the newest spot, the one between dropped", 640.0, started!!, 0.0)
    }

    @Test fun withNoSeekTheSameSpotIsAskedAgainAndA429AgainWaitsAgain() = runTest {
        val p = pacer()
        val asks = mutableListOf<Pair<Long, Double>>()
        launch { open(p, 600.0, ArrayDeque(listOf(60.0, null, 1.0)), asks) }
        advanceUntilIdle()
        assertEquals("60 waits 10 s, none 2 s, 1 waits 1 s (and the 2 s spacing)", listOf(0L, 10_000L, 12_000L, 14_000L), asks.map { it.first })
        assertTrue(asks.all { it.second == 600.0 })
    }

    @Test fun aSeekDuringTheWaitAndTheWaitingLoadStartOnce() = runTest {
        val p = pacer()
        val asks = mutableListOf<Pair<Long, Double>>()
        val seeks = Seeks(this, p)
        launch { open(p, 600.0, ArrayDeque(listOf(4.0)), asks) } // a load outside loadJob (an audio change) got 429
        advanceTimeBy(500)
        seeks.seek(700.0) // its own grouped seek, in loadJob
        advanceUntilIdle()
        val after = asks.drop(1) + seeks.starts
        assertEquals("one start after the wait, not two", 1, after.size)
        assertEquals(4000L to 700.0, after.single())
    }

    @Test fun retryAfterIsBounded() {
        assertEquals(3000L, StartPacer.waitFor(3.0))
        assertEquals(10_000L, StartPacer.waitFor(60.0))
        assertEquals(1000L, StartPacer.waitFor(0.0))
        assertEquals(2000L, StartPacer.waitFor(null))
        assertEquals(2000L, StartPacer.waitFor(Double.NaN))
    }

    @Test fun thirtyRapidSeeksAndAHeldArrowAreOneStartAtTheFinalSpot() = runTest {
        val p = pacer()
        val seeks = Seeks(this, p)
        var t = 600.0
        repeat(30) { t += 10; seeks.seek(t); advanceTimeBy(100) } // was 30 `/hls` starts, one per press
        advanceUntilIdle()
        assertEquals(listOf(3600L to 900.0), seeks.starts)
        // A D-pad arrow held 10 s on the bare picture: a seekBy per key repeat (every 50 ms), 200 of them.
        repeat(200) { t += 10; seeks.seek(t); advanceTimeBy(50) }
        advanceUntilIdle()
        assertEquals(2, seeks.starts.size)
        assertEquals(t, seeks.starts.last().second, 0.0)
    }

    @Test fun pressesJustSlowerThanTheQuietAreSpacedToAtMostFiveStartsIn10s() = runTest {
        val p = pacer()
        val seeks = Seeks(this, p)
        var t = 600.0
        repeat(30) { t += 10; seeks.seek(t); advanceTimeBy(750) } // each past the 700 ms quiet: 30 starts without spacing
        advanceUntilIdle()
        val times = seeks.starts.map { it.first }
        assertTrue("busiest 10 s: ${busiest(times)}", busiest(times) <= 5)
        assertTrue("starts: ${seeks.starts.size}", seeks.starts.size <= 13)
        assertEquals("the final spot", 900.0, seeks.starts.last().second, 0.0)
    }

    @Test fun aSeekWaitsOutA429ThatCameBeforeIt() = runTest {
        val p = pacer()
        val seeks = Seeks(this, p)
        p.started()
        p.limited(5.0, 600.0) // the start at 600 got 429 (Retry-After 5); its job was then replaced by the seek's
        advanceTimeBy(1000)
        seeks.seek(650.0)
        advanceUntilIdle()
        assertEquals(listOf(5000L to 650.0), seeks.starts)
    }
}
