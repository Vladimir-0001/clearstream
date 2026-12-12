package com.clearstream.android.player

import com.clearstream.android.api.ApiException
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Day 13 review fixes, Android (docs/PLAY-NOW.md "Day 13 review fixes: Android"): a session `/hls` gave is ended
 * exactly once whatever happens between its answer and the moment the controller holds it (SessionHandover).
 *
 * [Phone] is PlaybackController's session bookkeeping on the test clock, with the real StartPacer.owned and
 * SessionHandover. `/hls` answers [OPEN_MS] after it is asked; the playlist answers 503 ("Getting it ready…") for
 * [READY_MS]. [before]: day 13's code (2c4f780): `session = s` only once the playlist answered, and no check that the
 * load is still the newest one. Each test plays the same events on both and says what the NAS was left running.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class Day13ReviewTest {
    private class Phone(val scope: TestScope, val before: Boolean) {
        val opened = mutableListOf<String>()
        val deletes = mutableListOf<String>()
        var session: String? = null
        var feed = 0 // the greedy feed the session serves (a new load makes a new one)
        var errors = 0
        var playlistFails = false
        var readyMs = READY_MS // read when the playlist is asked
        private var loads = 0L
        private var viewing = 0L
        private var loadJob: Job? = null
        var recoverJob: Job? = null

        /** Sessions the NAS still runs (an ffmpeg each) that the phone will never DELETE unless it holds them. */
        val live get() = opened - deletes.toSet()

        private suspend fun hls(): String {
            delay(OPEN_MS)
            return "s${opened.size + 1}".also { opened += it }
        }

        private suspend fun playlist(): String {
            delay(readyMs)
            if (playlistFails) throw ApiException(503, "Your library is busy. Try again in a minute.")
            return "#EXTM3U"
        }

        private fun stopLater(s: String) {
            deletes += s
        }

        fun endSession() {
            feed++ // feed?.destroy(); feed = null
            session?.let(::stopLater)
            session = null
        }

        /** PlaybackController.load in VOD mode (openSession, playlistText, then `session = s`). */
        suspend fun load() {
            val mine = ++loads
            val v = viewing
            val current = { loads == mine && viewing == v }
            endSession()
            val s = StartPacer.owned({ hls() }, ::stopLater) // D13-5
            if (before) {
                playlist()
                session = s
                return
            }
            SessionHandover.prepare(s, current, ::stopLater) { s } ?: return // openSession
            SessionHandover.prepare(s, current, ::stopLater) { playlist() } ?: return
            session = s
        }

        private fun launchLoad() = scope.launch {
            try {
                load()
            } catch (e: ApiException) {
                errors++ // the error card
            }
        }

        fun play() {
            loadJob?.cancel()
            loadJob = launchLoad()
        }

        fun tryAgain() = play() // retry → recover: loadJob?.cancel(), then a new load

        /** setAudio: `scope.launch { runCatching { load(at, index) } }`, beside the load on its way, not replacing it. */
        fun audio() {
            scope.launch { runCatching { load() } }
        }

        /** Back (stopInternal): viewing++, loadJob and recoverJob cancelled, endSession. */
        fun back() {
            viewing++
            loadJob?.cancel()
            recoverJob?.cancel()
            endSession()
        }

        /** convertForDevice: recoverJob and loadJob cancelled, then a forced load. */
        fun convertForDevice() {
            recoverJob?.cancel()
            play()
        }

        /** rebaseSession: a new session for the same feed, handed to it once its playlist answers. */
        fun rebase() {
            val old = feed
            recoverJob = scope.launch {
                val s = if (before) hls() else StartPacer.owned({ hls() }, ::stopLater)
                if (before) {
                    playlist()
                    session = s
                    return@launch
                }
                SessionHandover.prepare(s, { feed == old }, ::stopLater) { playlist() } ?: return@launch
                session = s
            }
        }

        /** Each session ended at most once, the held one never, and the NAS runs only the one the phone holds. */
        fun assertClean() {
            assertEquals("no double DELETE: $deletes", deletes.distinct(), deletes)
            assertTrue("the held session ${session} was never ended: $deletes", session !in deletes)
            assertEquals("the NAS runs only what the phone holds", listOfNotNull(session), live)
        }
    }

    private fun TestScope.started(before: Boolean): Phone {
        val p = Phone(this, before)
        p.play()
        advanceTimeBy(OPEN_MS + 5_000) // `/hls` answered; the playlist is 5 s into "Getting it ready…"
        assertEquals(listOf("s1"), p.opened)
        assertNull("not held yet", p.session)
        return p
    }

    @Test fun aBackWhileItGetsReadyEndsItsSession() = runTest {
        val before = started(before = true)
        before.back()
        advanceUntilIdle()
        assertEquals("day 13: Back left the NAS running s1, with no DELETE", listOf("s1"), before.live)
        assertTrue(before.deletes.isEmpty())

        val now = started(before = false)
        now.back()
        advanceUntilIdle()
        assertEquals(listOf("s1"), now.deletes)
        now.assertClean()
        assertNull(now.session)
    }

    @Test fun tryAgainWhileItGetsReadyEndsOnlyTheOldSession() = runTest {
        val before = started(before = true)
        before.tryAgain()
        advanceUntilIdle()
        assertEquals("s2", before.session)
        assertEquals("day 13: s1 ran on beside s2", listOf("s1", "s2"), before.live)

        val now = started(before = false)
        now.tryAgain()
        advanceUntilIdle()
        assertEquals("the new load holds its own session", "s2", now.session)
        assertEquals("s1 ended once, s2 never", listOf("s1"), now.deletes)
        now.assertClean()
    }

    @Test fun anAudioChangeBesideTheLoadEndsTheLoadsSession() = runTest {
        // Audio starts its load beside the one on its way; the first one's playlist answers first and was held, then
        // the second's set its session over it: s1 lost with no DELETE.
        val before = started(before = true)
        before.audio()
        advanceUntilIdle()
        assertEquals("s2", before.session)
        assertEquals(listOf("s1", "s2"), before.live)

        val now = started(before = false)
        now.audio()
        advanceUntilIdle()
        assertEquals("s2", now.session)
        assertEquals(listOf("s1"), now.deletes)
        now.assertClean()
    }

    @Test fun anAudioChangeWhileHlsIsAskedEndsTheReplacedStart() = runTest {
        for (before in listOf(true, false)) {
            val p = Phone(this, before)
            p.play()
            advanceTimeBy(50) // `/hls` on its way
            p.audio()
            advanceUntilIdle()
            assertEquals("s2", p.session)
            if (before) assertEquals("day 13: s1 lost", listOf("s1", "s2"), p.live) else p.assertClean()
        }
    }

    @Test fun aPlaylistThatNeverComesEndsItsSessionWithTheCard() = runTest {
        val before = Phone(this, before = true).apply { playlistFails = true }
        before.play()
        advanceUntilIdle()
        assertEquals(1, before.errors)
        assertEquals("day 13: s1 ran on behind the error card", listOf("s1"), before.live)

        val now = Phone(this, before = false).apply { playlistFails = true }
        now.play()
        advanceUntilIdle()
        assertEquals(1, now.errors)
        assertEquals(listOf("s1"), now.deletes)
        now.assertClean()
        now.playlistFails = false
        now.tryAgain() // the card's Try again: a new session, and s1 is not ended twice
        advanceUntilIdle()
        assertEquals("s2", now.session)
        now.assertClean()
    }

    @Test fun aDecoderRetryDuringARenewalEndsTheRenewalsSession() = runTest {
        for (before in listOf(true, false)) {
            val p = Phone(this, before)
            p.play()
            advanceUntilIdle()
            assertEquals("s1", p.session)
            p.rebase() // the encoder stopped: a new session for the feed
            advanceTimeBy(OPEN_MS + 2_000) // s2's playlist is getting ready
            p.convertForDevice() // the device couldn't decode: recoverJob cancelled, a forced load
            advanceUntilIdle()
            assertEquals("s3", p.session)
            if (before) {
                assertEquals("day 13: the renewal's s2 ran on", listOf("s2", "s3"), p.live)
            } else {
                assertEquals(setOf("s1", "s2"), p.deletes.toSet())
                p.assertClean()
            }
        }
    }

    @Test fun aRenewalWhoseFeedWasReplacedNeverTakesTheNewerSession() = runTest {
        for (before in listOf(true, false)) {
            val p = Phone(this, before)
            p.play()
            advanceUntilIdle()
            p.rebase()
            advanceTimeBy(OPEN_MS + 2_000)
            p.readyMs = 1_000 // the audio load's playlist answers long before the renewal's
            p.audio() // a new load and feed, recoverJob left running
            advanceUntilIdle()
            if (before) {
                // The renewal's playlist came after the audio load's: it set s2 over s3 (the playing feed's session).
                assertEquals("s2", p.session)
                assertEquals("day 13: s3, the playing one, lost", listOf("s2", "s3"), p.live)
            } else {
                assertEquals("the audio load's session stays", "s3", p.session)
                assertEquals(setOf("s1", "s2"), p.deletes.toSet())
                p.assertClean()
            }
        }
    }

    companion object {
        const val OPEN_MS = 150L
        const val READY_MS = 30_000L
    }
}
