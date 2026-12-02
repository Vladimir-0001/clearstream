package com.clearstream.android.player

import com.clearstream.android.api.MediaItem
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Day 12 apps 2 (docs/PLAY-NOW.md "Day 12: apps 2 (device QA)"): device QA 2's Android findings.
 * D12-11 / D12-12: the download edge (EventEdge.step, waitAsk, goesOn, waitWords). D12-14: the end card (EndCard).
 */
class Day12DeviceTest {

    // ----- D12-11 / D12-12: the download edge, with the download moving

    /**
     * A film playing at 1x toward a download that moves [rate] s of film a second, ticked as PlaybackController's ticker
     * does (every 500 ms), each playback-info answered [latencyMs] later with the download's true edge then. [fresh]:
     * the day-12 rule (EventEdge.step, waitAsk, goesOn); else day 11's (ask every 10 s when 15 s short, pause at the figure
     * heard last, wait there for Play). Records where it paused, the figure its words said, and what the waiting words said.
     */
    private class Sim(val rate: Double, val edge0: Double, var at: Double, val fresh: Boolean, val latencyMs: Long = 300, val away: Boolean = false) {
        var t = 0L
        var figure: Double? = edge0
        var heardAt = 0L
        var askingSince: Long? = null
        var answerAt: Long? = null
        var atEdge = false
        var asks = 0
        var pausedAt: Double? = null
        var edgeThen: Double? = null // the true edge when it paused
        var saidThen: Double? = null // the figure the words said when it paused
        var wentOnAt: Long? = null
        var wentOnFigure: Double? = null
        var worstStale = 0.0 // waiting: the true edge minus the figure the words say, at worst
        var words: String? = null
        var said: Double? = null // the figure the words say

        fun trueEdge() = edge0 + rate * t / 1000.0

        private fun ask() {
            asks++
            askingSince = t
            answerAt = t + latencyMs
        }

        private fun heard() {
            figure = trueEdge()
            heardAt = t
            askingSince = null
            answerAt = null
            if (!atEdge) return
            // PlaybackController.askAtEdge (viewer = false)
            if (fresh && EventEdge.goesOn(at, figure, away)) {
                atEdge = false
                wentOnAt = t
                wentOnFigure = figure
                words = null
            } else { // day 11: only the one ask its pause made, its words said once more
                words = if (fresh) EventEdge.waitWords(figure!!) else EventEdge.words(figure!!)
                said = figure
            }
        }

        private fun stop() {
            atEdge = true
            pausedAt = at
            edgeThen = trueEdge()
            saidThen = figure
            words = if (fresh) EventEdge.waitWords(figure!!) else EventEdge.words(figure!!)
            said = figure
            if (!fresh) ask() // day 11: an ask at the pause, the words then said once more (QA: 3:08 → 3:15)
        }

        /** Runs [ms] of the clock in 100 ms steps; stops early once it went on by itself after pausing. */
        fun run(ms: Long) {
            val end = t + ms
            while (t < end) {
                t += 100
                if (!atEdge) at += 0.1
                if (answerAt != null && t >= answerAt!!) heard()
                if (t % 500 != 0L) continue
                if (!atEdge) {
                    if (fresh) {
                        when (EventEdge.step(at, figure, t - heardAt, askingSince?.let { t - it })) {
                            EventEdge.Step.ASK -> ask()
                            EventEdge.Step.STOP -> stop()
                            EventEdge.Step.PLAY -> Unit
                        }
                    } else {
                        if (EventEdge.askDue(at, figure) && askingSince == null && t - heardAt >= EventEdge.ASK_EVERY_MS) ask()
                        if (EventEdge.reached(at, figure)) stop()
                    }
                } else {
                    if (fresh && EventEdge.waitAsk(t - heardAt, askingSince?.let { t - it })) ask()
                    if (words != null && words!!.startsWith("Still downloading")) worstStale = maxOf(worstStale, trueEdge() - said!!)
                }
                if (wentOnAt != null) return
            }
        }
    }

    @Test fun theEdgeStopComesAtAFreshFigureNot8sEarly() {
        // Device QA 2 (edge-pack): paused at 186.67 with the edge at 194.4 and 7.3 s buffered: the figure was ~10 s old.
        // Here: the picture 40 s behind a download moving 0.75 s of film a second.
        val was = Sim(rate = 0.75, edge0 = 140.0, at = 100.0, fresh = false).apply { run(400_000) }
        assertNotNull(was.pausedAt)
        assertTrue("day 11 paused well short of the download (QA: 7.7 s): ${was.edgeThen!! - was.pausedAt!!}",
            was.edgeThen!! - was.pausedAt!! > 5.0)

        val now = Sim(rate = 0.75, edge0 = 140.0, at = 100.0, fresh = true).apply { run(400_000) }
        assertNotNull(now.pausedAt)
        val short = now.edgeThen!! - now.pausedAt!!
        // At most STOP_BEFORE plus the download's progress while the figure is fresh (2 s) and the answer comes (0.3 s).
        assertTrue("paused $short s short of the download", short <= EventEdge.STOP_BEFORE + 0.75 * 2.5 + 0.1)
        assertTrue("further than day 11", now.pausedAt!! > was.pausedAt!! + 3)
        // The words at the pause say how far the download really reaches (within the fresh figure's age).
        assertTrue(now.edgeThen!! - now.saidThen!! <= 0.75 * 2.5 + 0.1)
        assertTrue("and not more than it reaches", now.saidThen!! <= now.edgeThen!!)
        // Asks stay modest: one each 10 s, then closer together only as the picture closes in.
        assertTrue("asks: ${now.asks}", now.asks <= 25)
    }

    @Test fun step_pausesOnlyAtAFreshFigureAndAsksForOneOtherwise() {
        val edge = 188.67 // QA: the figure heard last; the film at 186.67
        assertEquals("heard 9 s ago: ask now, play on", EventEdge.Step.ASK, EventEdge.step(186.67, edge, 9_000, null))
        assertEquals("the answer on its way: play on", EventEdge.Step.PLAY, EventEdge.step(186.9, edge, 9_300, 300))
        assertEquals("fresh: pause there", EventEdge.Step.STOP, EventEdge.step(186.67, edge, 500, null))
        assertEquals("no answer within 5 s: the old figure stands", EventEdge.Step.STOP, EventEdge.step(191.0, edge, 14_000, 5_000))
        // The fresh answer: 194.4. Play on.
        assertEquals(EventEdge.Step.PLAY, EventEdge.step(187.0, 194.4, 100, null))
        // Short of the edge, as before: ask every 10 s once 15 s short.
        assertEquals(EventEdge.Step.ASK, EventEdge.step(180.0, 194.4, 10_000, null))
        assertEquals(EventEdge.Step.PLAY, EventEdge.step(180.0, 194.4, 9_000, null))
        assertEquals(EventEdge.Step.PLAY, EventEdge.step(170.0, 194.4, 60_000, null))
        assertEquals("no edge (downloaded)", EventEdge.Step.PLAY, EventEdge.step(5000.0, null, 60_000, null))
    }

    @Test fun waitingAtTheEdgeTheWordsStayFreshAndItGoesOnByItself() {
        // QA: paused at 3:06, "up to" unchanged for 65 s, and only Play went on. Here: the download moving 0.5 s a second.
        val sim = Sim(rate = 0.5, edge0 = 140.0, at = 100.0, fresh = true).apply { run(600_000) }
        val paused = sim.pausedAt!!
        assertNotNull("it went on by itself", sim.wentOnAt)
        assertTrue("once the download was 10 s past the pause", sim.wentOnFigure!! >= paused + EventEdge.START_BEFORE)
        // Never more than one ask's interval (10 s, plus the answer) of the download behind.
        assertTrue("words at worst ${sim.worstStale} s behind", sim.worstStale <= 0.5 * 10.5 + 0.1)
        // Day 11: no asks while waiting, so the words stood still for as long as it waited.
        val was = Sim(rate = 0.5, edge0 = 140.0, at = 100.0, fresh = false).apply { run(200_000) }
        assertTrue(was.atEdge)
        assertTrue("day 11's words fell 60 s of download behind", was.worstStale > 25.0)
    }

    @Test fun outOfSightItWaitsAndTheWordsSaySoHonestly() {
        val sim = Sim(rate = 0.5, edge0 = 140.0, at = 100.0, fresh = true, away = true).apply { run(300_000) }
        assertTrue("a paused film never starts playing in the background", sim.atEdge)
        assertFalse(EventEdge.goesOn(100.0, 200.0, away = true))
        assertTrue(EventEdge.goesOn(100.0, 110.5, away = false))
        assertFalse("10 s past it, not less (Play's own rule, canGoOn)", EventEdge.goesOn(100.0, 110.0, away = false))
        assertTrue("downloaded: on", EventEdge.goesOn(100.0, null, away = false))
        assertEquals("Still downloading. You can watch up to 3:15. It goes on by itself once more has downloaded.", EventEdge.waitWords(195.0))
        assertTrue(EventEdge.waitAsk(10_000, null))
        assertFalse(EventEdge.waitAsk(9_000, null))
        assertFalse("one ask at a time", EventEdge.waitAsk(20_000, 1_000))
    }

    // ----- D12-14: the end card's order, and one Next

    private val episode = PlayRequest(MediaItem(id = 1, title = "Mr Halfway S01E01", kind = "video"), "Mr Halfway",
        subtitle = "S1 E1 · The First Job", season = 1, episode = 1)
    private val next = NextUp(1, 2, "S1 E2", 2)

    @Test fun theEndCardReadsInItsVisualOrderAndShowsOneNext() {
        val end = PlayerState(active = true, request = episode, atEnd = true, next = next, duration = 1300.0, position = 1300.0)
        // QA: TalkBack read "Close, Watch again, Next Episode · S1 E2", then the bar's own "Next Episode".
        assertEquals(listOf(EndCard.Button.NEXT, EndCard.Button.AGAIN, EndCard.Button.CLOSE), EndCard.buttons(end))
        assertFalse("one Next while the card shows", EndCard.barNext(end))
        // A film: no Next anywhere.
        val film = end.copy(next = null)
        assertEquals(listOf(EndCard.Button.AGAIN, EndCard.Button.CLOSE), EndCard.buttons(film))
        assertFalse(EndCard.barNext(film))
        // Not at the end: the bar's Next Episode, as before.
        assertTrue(EndCard.barNext(end.copy(atEnd = false, position = 600.0)))
        assertTrue("an error card has the place: the bar's Next stays", EndCard.barNext(end.copy(error = "Can't play")))
    }
}
