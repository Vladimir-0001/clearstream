package com.clearstream.android.player

import com.clearstream.android.api.ApiClient
import com.clearstream.android.api.ApiException
import com.clearstream.android.api.MemoryCookieStore
import com.clearstream.android.api.Position
import com.clearstream.android.api.Reach
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.currentTime
import kotlinx.coroutines.test.runTest
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.SocketPolicy
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.net.SocketTimeoutException

/**
 * Day 19 Android fixes (docs/PLAY-NOW.md "Day 19: Android fixes"), from device QA 19:
 * - D19-1: `/healthz` on a connection the NAS had closed said "Can't reach your NAS" every other probe;
 * - D19-2: a NAS frozen at an episode's end: no words behind the end card, and the hand-over given up past 90 s;
 * - D19-3: a hand-over's 503 (qBittorrent timed out across the freeze) went straight to the error card;
 * - D19-7: Play after a pause went on from this device's point while another screen had played on.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class Day19FixTest {
    // ----- D19-1: a fresh connection for every probe

    @Test fun d19_1AProbeNeverReusesAConnectionTheNasClosed() = runBlocking {
        val server = MockWebServer()
        server.start()
        val api = ApiClient(server.url("/").toString(), MemoryCookieStore())
        // uvicorn closes an idle keep-alive connection after 5 s, the probes' own spacing: each answer, then the close.
        repeat(6) { server.enqueue(MockResponse().setBody("""{"status":"ok"}""").setSocketPolicy(SocketPolicy.DISCONNECT_AT_END)) }
        val said = (1..6).map { api.healthz(timeoutMs = 2_000) }
        assertEquals("before the fix: OK, DOWN, OK, DOWN… (the pooled connection, closed)", List(6) { Reach.OK }, said)
        assertEquals(6, server.requestCount)
        server.shutdown()
    }

    @Test fun d19_1TheProbeStillTellsDownFromUp() = runBlocking {
        val server = MockWebServer()
        server.start()
        val api = ApiClient(server.url("/").toString(), MemoryCookieStore())
        server.enqueue(MockResponse().setBody("{}"))
        assertEquals(Reach.OK, api.healthz())
        server.enqueue(MockResponse().setResponseCode(502))
        assertEquals("another answer (a proxy's 502)", Reach.NAS, api.healthz())
        server.shutdown()
        assertEquals("the NAS gone: still DOWN", Reach.DOWN, api.healthz(timeoutMs = 1_000))
    }

    // ----- D19-2: the next episode's ask at the end of an episode

    private fun source(path: String) = File("src/main/java/com/clearstream/android/$path").readText()
    private val ep = PlayerState(active = true, duration = 1300.0, position = 1300.0, atEnd = true,
        next = NextUp(2, 4, "Lowlands", 25))

    @Test fun d19_2AFailedAskIsAskedAgainUntilTheNasAnswers() {
        assertEquals("a freeze past the 90 s read timeout (the client's status 0)", NextFetch.RETRY_MS,
            NextFetch.again(ApiException(0, "Can't reach your Static server (timeout)")))
        assertEquals("a body read that timed out", NextFetch.RETRY_MS, NextFetch.again(SocketTimeoutException("timeout")))
        assertEquals("a busy 503's own wait", 5_000L, NextFetch.again(ApiException(503, "busy", retryAfterSeconds = 5.0)))
        assertEquals("capped", 10_000L, NextFetch.again(ApiException(429, "slow down", retryAfterSeconds = 60.0)))
        assertNull("the file gone: no endless asks", NextFetch.again(ApiException(404, "Not Found")))
        assertNull(NextFetch.again(IllegalStateException("bad answer")))
        // The words say what is true: no answer is no answer; an error answer is a busy NAS.
        assertEquals("Waiting for the next episode. Your library hasn’t answered yet…", NextFetch.after(ApiException(0, "x")))
        assertEquals(NextFetch.BUSY, NextFetch.after(ApiException(503, "x")))
        assertEquals("Waiting for the next episode…", NextFetch.WAITING)
    }

    // Day 19 review fixes (docs/PLAY-NOW.md "Day 19: review fixes"): playNext's loop is NextFetch.ask, run here on the
    // test's virtual clock (it used to be checked only as source text).
    private class Card(var mine: Boolean = true) {
        val said = mutableListOf<String?>()
        var asks = 0
        suspend fun <T : Any> ask(fetch: suspend () -> T): T? =
            NextFetch.ask({ asks++; fetch() }, { mine }, { said += it }, now = { clock() })
        var clock: () -> Long = { 0L }
    }

    @Test fun d19_2TheAskGoesOnUntilTheNasAnswersAndSaysWhy() = runTest {
        val card = Card().apply { clock = { currentTime } }
        val got = card.ask { if (card.asks <= 3) throw ApiException(0, "Can't reach your Static server (timeout)"); "S2 E4" }
        assertEquals("S2 E4", got)
        assertEquals("three failed asks, 3 s apart, then the answer", 4, card.asks)
        assertEquals(9_000L, currentTime)
        assertEquals("no answer is said as no answer; the answer clears the words",
            listOf(null, NextFetch.NO_ANSWER, NextFetch.NO_ANSWER, NextFetch.NO_ANSWER, null), card.said)
        val slow = Card()
        assertEquals("S2 E4", slow.ask { delay(2_000); "S2 E4" })
        assertEquals("a slow answer: waiting words after 1.5 s", listOf(null, NextFetch.WAITING, null), slow.said)
        val quick = Card()
        quick.ask { delay(500); "S2 E4" }
        assertEquals("a normal answer says nothing", listOf<String?>(null, null), quick.said)
    }

    @Test fun d19_2ABusyNasAllNightIsAskedForTenMinutesThenTheCardSaysSo() = runTest {
        // The reviewer's case: a TV left on the end card overnight, the NAS answering 500. Before: every 3 s until morning.
        val card = Card().apply { clock = { currentTime } }
        val got = card.ask<String> {
            if (card.asks > 1_000) throw AssertionError("still asking after ${currentTime / 60_000} minutes")
            throw ApiException(500, "Internal Server Error")
        }
        assertNull(got)
        assertEquals("10 minutes of asks, 3 s apart", 201, card.asks)
        assertEquals(NextFetch.GIVE_UP_MS, currentTime)
        assertTrue(card.said.contains(NextFetch.BUSY))
        assertEquals("honest last words: nothing is asking any more", NextFetch.GAVE_UP, card.said.last())
        // The card's Next still works by hand: its own ask clears those words first, and plays on an answer.
        val again = card.ask { "S2 E4" }
        assertEquals("S2 E4", again)
        assertEquals(listOf<String?>(null, null), card.said.takeLast(2))
        val stuck = ep.copy(nextWait = NextFetch.GAVE_UP)
        assertTrue(EndCard.buttons(stuck).contains(EndCard.Button.NEXT))
        assertTrue(NextFetch.GAVE_UP.contains("Next Episode")) // the card's button and the bar's
        // A NAS that never answers (each ask hanging to the 90 s read timeout): no ask starts after the 10 minutes.
        val frozen = Card().apply { clock = { currentTime } }
        val start = currentTime
        frozen.ask<String> { delay(90_000); throw ApiException(0, "timeout") }
        assertEquals("asks at 0, 93 s … 558 s", 7, frozen.asks)
        assertEquals(648_000L, currentTime - start)
        assertEquals(NextFetch.GAVE_UP, frozen.said.last())
    }

    @Test fun d19_2TheAskEndsWhenTheFileIsGoneOrTheViewerLeftOrActed() = runTest {
        val gone = Card()
        assertNull(gone.ask<String> { throw ApiException(404, "Not Found") })
        assertEquals("the file gone: one ask", 1, gone.asks)
        // Bugfinder (12-26, Hisense check): before, a gone file left the end card silent (said null) and Next did nothing.
        assertEquals("the file gone is said in one plain line", listOf(null, NextFetch.MISSING), gone.said)
        assertEquals("The next episode's file is missing.", NextFetch.MISSING)
        val stuck = ep.copy(nextWait = NextFetch.MISSING)
        assertEquals("the end card stays usable", listOf(EndCard.Button.NEXT, EndCard.Button.AGAIN, EndCard.Button.CLOSE), EndCard.buttons(stuck))
        assertTrue("its words show on the end card", EndCard.shows(stuck))
        // Next again asks again (the file may be back): its own ask first clears the words.
        assertEquals("S2 E4", gone.ask { "S2 E4" })
        assertEquals(listOf<String?>(null, null), gone.said.takeLast(2))
        // A 404 while the viewer already left says nothing.
        val goneLeft = Card()
        assertNull(goneLeft.ask<String> { goneLeft.mine = false; throw ApiException(404, "Not Found") })
        assertEquals(listOf<String?>(null), goneLeft.said)
        assertFalse("a 500 is not a missing file", NextFetch.missing(ApiException(500, "x")))
        assertFalse("no answer is not a missing file", NextFetch.missing(ApiException(0, "timeout")))
        // Close or another film: no longer this viewing. Nothing more is asked or said.
        val left = Card()
        assertNull(left.ask<String> { if (left.asks == 2) left.mine = false; throw ApiException(503, "busy") })
        assertEquals(2, left.asks)
        assertEquals(listOf(null, NextFetch.BUSY), left.said)
        // Watch again (togglePlay's cancelNext) and Close (stopInternal) cancel the job.
        val acted = Card()
        val job = launch { acted.ask<String> { throw ApiException(0, "timeout") } }
        advanceTimeBy(10_000)
        val asked = acted.asks
        job.cancel()
        advanceTimeBy(60 * 60_000)
        assertEquals("cancelled: no more asks", asked, acted.asks)
    }

    @Test fun d19_2PlayNextUsesTheAskAndTheViewerCanStopIt() {
        val c = source("player/PlaybackController.kt")
        val next = c.substringAfter("fun playNext(").substringBefore("private fun onEnded()")
        assertTrue(next.contains("NextFetch.ask(") && next.contains("mine = mine,") && next.contains("now = SystemClock::elapsedRealtime"))
        assertTrue("an answer for a viewing the viewer left starts nothing", next.contains("if (!mine()) return@launch"))
        assertTrue("Watch again clears words left after the asks stopped",
            next.contains("if (nextJob?.isActive != true && _state.value.nextWait == null) return"))
        val toggle = c.substringAfter("fun togglePlay() {").substringBefore("private fun playOnAfterPause()")
        assertTrue("Watch again drops the hand-over", toggle.contains("cancelNext()"))
        val stop = c.substringAfter("private fun stopInternal(").substringBefore("private fun endSession()")
        assertTrue("Close ends the asks", stop.contains("nextJob?.cancel()"))
        // Autoplay respects the idle prompt. An explicit Next still uses the manual path.
        val ended = c.substringAfter("private fun onEnded()").substringBefore("// ----- Stopping")
        assertTrue("val ask = automatic && EndCard.confirmNext(SystemClock.elapsedRealtime() - lastInputMs, unattended)" in ended)
        assertTrue("if (automatic && !ask) playNext(autoplayed = true)" in ended)
        assertTrue("autoplayed = if (autoplayed) unattended + 1 else 0" in next)
        val screen = source("ui/PlayerScreen.kt")
        assertTrue(screen.contains("CsButton(\"Next Episode · S\${n.season} E\${n.episode}\", { controller.playNext() }"))
        assertTrue(screen.contains("onNext = { controller.playNext() }"))
    }

    @Test fun d19_2TheEndCardSaysItWaits() {
        val screen = source("ui/PlayerScreen.kt")
        val card = screen.substringAfter("if (EndCard.shows(state)) {").substringBefore("Row(horizontalArrangement")
        assertTrue("before the fix: the card had no words while the ask hung", card.contains("state.nextWait?.let { words ->"))
        val waiting = ep.copy(nextWait = NextFetch.WAITING)
        assertTrue(EndCard.shows(waiting))
        assertEquals("its Next stays: the viewer can press it again", listOf(EndCard.Button.NEXT, EndCard.Button.AGAIN, EndCard.Button.CLOSE), EndCard.buttons(waiting))
        assertFalse("on the end card, not in the corner", EndCard.fetching(waiting))
        val before = waiting.copy(atEnd = false, position = 1290.0)
        assertTrue("Next pressed before the end: in the Up next card's place", EndCard.fetching(before))
        assertFalse("the Up next card gives way to them", EndCard.nextCard(before, 10.0))
        assertTrue(EndCard.nextCard(before.copy(nextWait = null), 10.0))
        assertTrue(screen.contains("if (EndCard.fetching(state)) state.nextWait?.let { words ->"))
        assertFalse("nothing asked: no words", EndCard.fetching(ep.copy(atEnd = false)))
    }

    // ----- D19-3: a hand-over's playback info that failed with a busy NAS

    @Test fun d19_3AHandOverAsksAgainBeforeTheErrorCard() = runBlocking {
        val server = MockWebServer()
        server.start()
        val api = ApiClient(server.url("/").toString(), MemoryCookieStore())
        server.enqueue(MockResponse().setResponseCode(503).setHeader("Retry-After", "4")
            .setBody("""{"detail":"qBittorrent didn't answer in time (it may be busy). Try again in a moment."}"""))
        val e = runCatching { api.playbackInfo(25, false) }.exceptionOrNull()!!
        server.shutdown()
        assertEquals("device QA's 503: asked again, Retry-After apart", 4_000L, HandoverInfo.again(e, handover = true, tries = 1))
        assertEquals(NextFetch.RETRY_MS, HandoverInfo.again(ApiException(0, "timeout"), handover = true, tries = 1))
        assertEquals(NextFetch.RETRY_MS, HandoverInfo.again(SocketTimeoutException(), handover = true, tries = HandoverInfo.TRIES))
        assertNull("a few times, then the card", HandoverInfo.again(e, handover = true, tries = HandoverInfo.TRIES + 1))
        assertNull("a viewer's own start: the card at once, Try again is theirs", HandoverInfo.again(e, handover = false, tries = 1))
        assertNull("a refusal is not retried", HandoverInfo.again(ApiException(404, "gone"), handover = true, tries = 1))
        assertNull(HandoverInfo.again(ApiException(500, "bug"), handover = true, tries = 1))
        val c = source("player/PlaybackController.kt")
        assertTrue(c.contains("start(request, handover)") && c.contains("val info = handoverInfo(infoCall, id, handover)"))
        assertFalse("before the fix", c.contains("val info = infoCall.await()"))
    }

    // ----- D19-7: Play after a pause, another screen having played on

    @Test fun d19_7AHandOffBackIsNotPulledBack() {
        // The phone paused at 63.1 (device clock 1000 s, server clock +3 s); the web played on and saved 72.9 at 1018.
        val pausedAt = 1000.0
        val web = Position(position = 72.9, duration = 1500.0, updatedAt = 1018.0 + 3, serverTime = 1030.0 + 3)
        assertEquals("before the fix: on from 63.1, then saves pulled the point back", 72.9,
            PlayOn.from(web, pausedAt, offset = 3.0, here = 63.1, duration = 1500.0)!!, 0.0)
        // The phone's own pause save is no other screen's point.
        val own = Position(63.1, 1500.0, updatedAt = 1000.4 + 3)
        assertNull(PlayOn.from(own, pausedAt, 3.0, 63.1, 1500.0))
        assertNull("no answer: on from here, as before", PlayOn.from(null, pausedAt, 3.0, 63.1, 1500.0))
        assertNull("an older point", PlayOn.from(web.copy(updatedAt = 900.0), pausedAt, 3.0, 63.1, 1500.0))
        assertNull("the same spot", PlayOn.from(web.copy(position = 64.0), pausedAt, 3.0, 63.1, 1500.0))
        assertNull("finished elsewhere: Play goes on here", PlayOn.from(web.copy(position = 1500.0), pausedAt, 3.0, 63.1, 1500.0))
        assertNull("another copy's point", PlayOn.from(web.copy(duration = 2700.0), pausedAt, 3.0, 63.1, 1500.0))
        assertEquals("a point another screen saved behind this one wins too (newer wins)", 40.0,
            PlayOn.from(web.copy(position = 40.0), pausedAt, 3.0, 63.1, 1500.0)!!, 0.0)
    }

    @Test fun d19_7PlayAsksTheServerAfterALongPauseOnly() {
        val c = source("player/PlaybackController.kt")
        val toggle = c.substringAfter("fun togglePlay() {").substringBefore("/** D11-16: the player was stopped")
        assertTrue(toggle.contains("SystemClock.elapsedRealtime() - paused >= PlayOn.ASK_AFTER_MS) return playOnAfterPause()"))
        assertTrue("Replay and a play after an outside stop are not asked", toggle.contains("press.play && !press.again && !press.fromStart && paused != null"))
        assertTrue("a pause, not a wait, nor a load on its way", toggle.contains("pausedAt?.takeIf { !player.playWhenReady && !_state.value.loading }"))
        assertTrue("stamped when it stopped, as the pause's save is",
            c.contains("pausedAt = if (isPlaying) null else pausedAt ?: SystemClock.elapsedRealtime().also { pausedSec = nowSec() }\n            if (!isPlaying) saveSoon(force = true)"))
        assertTrue(toggle.contains("kotlinx.coroutines.withTimeoutOrNull(PlayOn.ASK_MS)"))
        assertTrue(toggle.contains("PlayOn.from(server, pausedSec, clockOffset, here, total)?.let { to ->") && toggle.contains("seekTo(to)"))
        assertTrue("then it plays, answer or none", toggle.substringAfter("seekTo(to)").contains("player.playWhenReady = true"))
        assertEquals(5_000L, PlayOn.ASK_AFTER_MS)
    }
}
