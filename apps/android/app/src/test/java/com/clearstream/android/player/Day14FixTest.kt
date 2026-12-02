package com.clearstream.android.player

import androidx.media3.exoplayer.hls.playlist.HlsPlaylistTracker
import com.clearstream.android.api.ContinueItem
import com.clearstream.android.api.Downloading
import com.clearstream.android.api.MediaItem
import com.clearstream.android.api.Position
import com.clearstream.android.ui.CardPoint
import com.clearstream.android.ui.ContinueRefresh
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.Json
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Day 14, Android fixes team (docs/PLAY-NOW.md "Day 14: Android fixes (device QA)"): device QA's D14-3 (a stuck playlist
 * near the download edge took "Reconnecting…", and the reconnect swallowed a Back 10 press), D14-5 (presses that didn't
 * move the target started sessions), D14-1 (a prefetched point beat the card's newer one), D14-2 (the downloading page's
 * stale Resume, and a point past 95 % of a downloading file restarting at 0:00) and D14-4 (the end card's Right).
 * Each test prints or asserts the day-13 behaviour beside the new one where it can be replayed.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class Day14FixTest {
    // ----- D14-3: a stuck playlist on a downloading file is the edge

    private val edge = 262.3 // QA's download edge (tv-logcat: "at the download edge 262.3")

    @Test
    fun stuckPlaylistIsFoundInTheCauses() {
        val stuck = HlsPlaylistTracker.PlaylistStuckException(android.net.Uri.parse("http://nas/api/media/hls/s/index.m3u8"))
        assertTrue(EventEdge.stuck(RuntimeException("Source error", stuck))) // ExoPlaybackException's shape
        assertTrue(EventEdge.stuck(stuck))
        assertFalse(EventEdge.stuck(RuntimeException("Source error", java.io.IOException("reset"))))
        assertFalse(EventEdge.stuck(null))
    }

    @Test
    fun stuckPlaylistAfterABack10PressIsTheEdgeNotReconnecting() {
        // QA: the press moved the picture to 250 s; the old rule (errorIsEdge) said no, so "Reconnecting…" and a session.
        val at = 250.0
        assertFalse("day 13: not the edge", EventEdge.errorIsEdge(at, edge))
        // Now: the same session plays on from 250 s (no new session, no "Reconnecting…").
        assertEquals(EventEdge.Err.PLAY_ON, EventEdge.onError(at, edge, malformed = false, stuck = true, seeking = false, playOnAgoMs = null))
        // A seek pending: its own load replaces the player (D13-6), stuck or not.
        assertEquals(EventEdge.Err.SEEK_GOES_ON, EventEdge.onError(at, edge, malformed = false, stuck = true, seeking = true, playOnAgoMs = null))
        // Again within 10 s: that is the edge itself, the pause with its words, not a loop of reloads.
        assertEquals(EventEdge.Err.STOP, EventEdge.onError(255.0, edge, malformed = false, stuck = true, seeking = false, playOnAgoMs = 4_000))
        assertEquals(EventEdge.Err.PLAY_ON, EventEdge.onError(250.0, edge, malformed = false, stuck = true, seeking = false, playOnAgoMs = 12_000))
        // At the edge by the old rule: the pause, as before.
        assertEquals(EventEdge.Err.STOP, EventEdge.onError(258.0, edge, malformed = false, stuck = true, seeking = false, playOnAgoMs = null))
        assertEquals(EventEdge.Err.STOP, EventEdge.onError(258.0, edge, malformed = false, stuck = false, seeking = false, playOnAgoMs = null))
        // Unchanged: another error short of the edge, and any error of a file that isn't downloading.
        assertEquals(EventEdge.Err.NOT_EDGE, EventEdge.onError(at, edge, malformed = false, stuck = false, seeking = false, playOnAgoMs = null))
        assertEquals(EventEdge.Err.NOT_EDGE, EventEdge.onError(at, null, malformed = false, stuck = true, seeking = false, playOnAgoMs = null))
    }

    /**
     * The controller's seek and reconnect paths on the test clock, for any reconnect (a stuck playlist no longer takes
     * one; a lost connection still does). [before]: day 13: a press goes to the player's buffer when no seek is pending
     * and the target is under its buffered position, even with the player stopped by the error; the reconnect loads the
     * spot it was given. Now: StartPacer.inBuffer (not an idle player) and recover's `pacer.target ?: at`.
     */
    private class Reconnect(val scope: TestScope, val before: Boolean) {
        val p = StartPacer({ scope.testScheduler.currentTime })
        var position = 260.9 // QA's edge pause (PUT 260.954)
        var idle = false
        var buffered = 262_300L
        val starts = mutableListOf<Double>()
        private var job: Job? = null

        fun error() {
            idle = true // ExoPlayer stopped by the error: it holds nothing
            buffered = (position * 1000).toLong()
            val spot = if (before) position else p.target ?: position
            job?.cancel()
            job = scope.launch { delay(1000); load(spot) } // recover's first backoff
        }

        private suspend fun load(asked: Double) {
            val at = p.take() ?: asked
            starts += at
            delay(200) // /hls and the new source
            p.landed()
            position = at
            idle = false
            buffered = ((at + 12) * 1000).toLong()
        }

        fun press(seconds: Double) {
            val t = (p.base(position) + seconds).coerceAtLeast(0.0)
            if (!before && !p.moves(t)) return
            val inBuffer = if (before) p.target == null && t >= 0 && t * 1000 <= buffered
            else StartPacer.inBuffer(t, buffered, pending = p.target != null, idle = idle)
            if (inBuffer) {
                position = t // player.seekTo: a dead player's seek, when idle
                return
            }
            p.ask(t) // seekLater
            job?.cancel()
            job = scope.launch { val at = p.next() ?: return@launch; load(at) }
        }
    }

    private fun TestScope.backThreeTimes(r: Reconnect): Double {
        r.press(-10.0) // in the buffer: 250.9
        advanceTimeBy(100)
        r.error() // within a second of the press (QA: 4 of 4)
        advanceTimeBy(250)
        r.press(-10.0)
        advanceTimeBy(250)
        r.press(-10.0)
        advanceUntilIdle()
        return r.position
    }

    @Test
    fun aReconnectNeverSwallowsAPendingSeek() = runTest {
        val old = Reconnect(this, before = true)
        val oldEnd = backThreeTimes(old)
        val now = Reconnect(this, before = false)
        val nowEnd = backThreeTimes(now)
        println("D14-3 three Back 10 from 260.9: day 13 landed ${"%.1f".format(oldEnd)} starts=${old.starts}; now ${"%.1f".format(nowEnd)} starts=${now.starts}")
        assertEquals("day 13: the reconnect loaded the old spot", 250.9, oldEnd, 0.01)
        assertEquals(230.9, nowEnd, 0.01)
        assertEquals(listOf(230.9), now.starts.map { Math.round(it * 10) / 10.0 }) // one start, at the newest spot
    }

    @Test
    fun aDeadPlayerNeverTakesAPressInItsBuffer() {
        assertTrue(StartPacer.inBuffer(240.0, 262_000, pending = false, idle = false))
        assertFalse(StartPacer.inBuffer(240.0, 262_000, pending = false, idle = true))
        assertFalse(StartPacer.inBuffer(240.0, 262_000, pending = true, idle = false))
        assertFalse(StartPacer.inBuffer(-1.0, 262_000, pending = false, idle = false))
        assertFalse(StartPacer.inBuffer(263.0, 262_000, pending = false, idle = false))
    }

    // ----- D14-5: a press that doesn't move the target starts nothing

    @Test
    fun pressesAtZeroStartNothingMore() = runTest {
        // A start at 0:00 on its way takes 1.5 s; four more left presses 0.78 s apart (QA: /hls?start=0.00 four more times).
        fun run(before: Boolean): List<Double> {
            val p = StartPacer({ testScheduler.currentTime })
            val starts = mutableListOf<Double>()
            var job: Job? = null
            var landed = false
            fun press(t: Double) {
                if (p.target == null && landed) return // in the landed load's buffer: player.seekTo, no start (both days)
                if (!before && !p.moves(t)) return
                p.ask(t)
                job?.cancel()
                job = launch {
                    val at = p.next() ?: return@launch
                    starts += at
                    delay(1500)
                    p.landed()
                    landed = true
                }
            }
            press(0.0)
            testScheduler.advanceTimeBy(800) // the start went
            repeat(4) {
                press((p.base(0.0) - 10).coerceAtLeast(0.0))
                testScheduler.advanceTimeBy(780)
            }
            testScheduler.advanceUntilIdle()
            return starts
        }
        val old = run(before = true)
        val now = run(before = false)
        println("D14-5 presses at 0:00: day 13 starts=$old; now starts=$now")
        assertTrue("day 13 started again", old.size > 1)
        assertEquals(listOf(0.0), now)
        val p = StartPacer({ 0L })
        assertTrue(p.moves(0.0)) // nothing pending: any seek moves
        p.ask(0.0)
        assertFalse(p.moves(0.0))
        assertFalse(p.moves(0.04))
        assertTrue(p.moves(10.0))
    }

    // ----- D14-1: the card's point carries its time

    private val film = MediaItem(id = 78613, title = "Sandbox Film", kind = "video", size = 9)

    @Test
    fun theCardsNewerPointBeatsAnOlderPrefetch() {
        val now = 1_795_460_100.0
        val prefetched = Position(131.32, 270.0, updatedAt = now - 60) // the title page's, 47 s before the press
        val card = ContinueItem(film, position = 235.0, duration = 270.0, playedAt = now - 20) // "0:35 left"
        val day13 = OpeningPoint.server(prefetched, Position(card.position, card.duration), 0.0, now)
        val day14 = OpeningPoint.server(prefetched, CardPoint.of(card), 0.0, now)
        println("D14-1 card 235 vs prefetch 131.32: day 13 started ${day13?.position}; now ${day14?.position}")
        assertEquals(131.32, day13!!.position, 0.0)
        assertEquals(235.0, day14!!.position, 0.0)
        // Another screen's newer save still wins over the card.
        assertEquals(240.0, OpeningPoint.server(Position(240.0, 270.0, now - 5), CardPoint.of(card), 0.0, now)!!.position, 0.0)
        // The launcher's row: Home's card for that file, when it has one.
        assertEquals(now - 20, CardPoint.of(78613, listOf(card))!!.updatedAt, 0.0)
        assertNull(CardPoint.of(1, listOf(card)))
    }

    @Test
    fun continueWatchingReadsPlayedAt() {
        val json = Json { ignoreUnknownKeys = true; coerceInputValues = true; explicitNulls = false }
        val body = """[{"media":{"id":78613,"title":"F","kind":"video"},"position":235.0,"duration":270.0,"played_at":1795460080.5}]"""
        val items = json.decodeFromString(kotlinx.serialization.builtins.ListSerializer(ContinueItem.serializer()), body)
        assertEquals(1795460080.5, items.single().playedAt, 0.0)
        val older = json.decodeFromString(ContinueItem.serializer(), """{"media":{"id":1,"title":"F","kind":"video"},"position":1.0,"duration":2.0}""")
        assertEquals(0.0, older.playedAt, 0.0)
    }

    @Test
    fun aPrefetchedPointIsUsedOnlyWhileYoung() {
        assertFalse("QA's 47 s old prefetch", OpeningPoint.prefetchUsable(47_000))
        assertFalse(OpeningPoint.prefetchUsable(10_000))
        assertTrue(OpeningPoint.prefetchUsable(3_000))
    }

    // ----- D14-2: a point past 95 % of a downloading file; the page's Continue watching asked again

    @Test
    fun aPointAtTheDownloadEdgePast95PercentResumes() {
        val saved = Position(261.205, 270.0, 0.0) // QA: 96.7 %, the edge's pause saved
        val downloading = Downloading(fraction = 0.5, playableSeconds = edge)
        val day13 = StartPoint.pick(null, saved, heard = true, local = null, known = null, offset = 0.0, nowSec = 0.0)
        assertEquals("day 13: counted as finished", 0.0, day13.at, 0.0)
        val at = EventEdge.resumeAt(day13.at, day13.saved, downloading, asked = null)
        assertEquals(261.205, at, 0.0)
        assertEquals(252.3, EventEdge.startAt(at, edge), 1e-9) // 10 s short of the edge, as any start there
        // The download moved on meanwhile: still its point, not 0:00.
        assertEquals(261.205, EventEdge.resumeAt(0.0, saved, Downloading(0.95, 267.0), null), 0.0)
        // Finished as before: the download reaches the end, or is done, or the viewer asked for 0:00.
        assertEquals(0.0, EventEdge.resumeAt(0.0, saved, Downloading(0.99, 269.0), null), 0.0)
        assertEquals(0.0, EventEdge.resumeAt(0.0, saved, null, null), 0.0)
        assertEquals(0.0, EventEdge.resumeAt(0.0, saved, downloading, asked = 0.0), 0.0)
        assertEquals(0.0, EventEdge.resumeAt(0.0, Position(3.0, 270.0), downloading, null), 0.0)
        // A point that resumes anyway is left as it is.
        assertEquals(120.0, EventEdge.resumeAt(120.0, Position(120.0, 270.0), downloading, null), 0.0)
    }

    @Test
    fun thePagesContinueWatchingIsAskedAfterTheClosingSave() = runTest {
        val log = mutableListOf<String>()
        val saving = launch { delay(3_000); log += "save" }
        var shown: List<ContinueItem>? = null
        val fresh = listOf(ContinueItem(film, 250.0, 270.0, playedAt = 1.0))
        ContinueRefresh.after(saving, unsent = { true }, flush = { log += "flush" }, fetch = { log += "fetch"; fresh }, show = { shown = it })
        assertEquals(listOf("save", "flush", "fetch"), log)
        assertEquals(fresh, shown)
        // A failed ask leaves the list as it was.
        var kept = true
        ContinueRefresh.after(null, unsent = { false }, flush = { log += "flush2" }, fetch = { null }, show = { kept = false })
        assertTrue(kept)
        assertFalse("flush2" in log)
    }

    // ----- D14-4: the end card's Right stays within the card

    @Test
    fun rightAndLeftMoveWithinTheEndCard() {
        val film = listOf(EndCard.Button.AGAIN, EndCard.Button.CLOSE)
        assertEquals(EndCard.Button.CLOSE, EndCard.right(film, EndCard.Button.AGAIN)) // QA: went to Replay under the card
        assertNull(EndCard.right(film, EndCard.Button.CLOSE)) // stays on Close
        assertNull(EndCard.left(film, EndCard.Button.AGAIN))
        assertEquals(EndCard.Button.AGAIN, EndCard.left(film, EndCard.Button.CLOSE))
        val episode = listOf(EndCard.Button.NEXT, EndCard.Button.AGAIN, EndCard.Button.CLOSE)
        assertEquals(EndCard.Button.AGAIN, EndCard.right(episode, EndCard.Button.NEXT))
        assertEquals(EndCard.Button.CLOSE, EndCard.right(episode, EndCard.Button.AGAIN))
        assertEquals(EndCard.Button.NEXT, EndCard.left(episode, EndCard.Button.AGAIN))
        assertNull(EndCard.right(film, EndCard.Button.NEXT)) // not on the card
    }
}
