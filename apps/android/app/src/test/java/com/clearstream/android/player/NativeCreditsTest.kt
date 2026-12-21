package com.clearstream.android.player

import com.clearstream.android.api.ApiClient
import com.clearstream.android.api.Credits
import com.clearstream.android.api.MemoryCookieStore
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.SocketPolicy
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * Native credits (docs/NATIVE-CREDITS.md): the first episode of a Get & play has no credits marker when it's asked
 * while the file is still downloading or the one request drops. Day 19 asked once per file and kept the miss; these
 * pin the retry rule ([EndCard.asksCreditsNow]), the terminal answer ([EndCard.creditsTerminal]) and the controller's
 * wiring (one ask at a time, late answers dropped).
 */
class NativeCreditsTest {
    private val ep = PlayerState(active = true, duration = 1300.0, next = NextUp(1, 2, "S1 E2", 12))

    /**
     * The controller's ticker in miniature: playback from [from] to the end at 1x, a tick every 500 ms, each ask answered
     * [replyMs] later by [answers] in turn (then the last one again). Returns the asks' (position, ms) and the marker.
     */
    private fun play(answers: List<Credits?>, from: Double = 600.0, replyMs: Long = 2_000): Pair<List<Pair<Double, Long>>, Double?> {
        val asks = mutableListOf<Pair<Double, Long>>()
        var done = false
        var lastAsk: Long? = null
        var pendingUntil: Long? = null
        var pending: Credits? = null
        var marker: Double? = null
        var ms = 0L
        var at = from
        while (at <= ep.duration) {
            if (pendingUntil != null && ms >= pendingUntil) {
                pendingUntil = null
                if (EndCard.creditsTerminal(pending)) {
                    done = true
                    marker = pending?.start?.takeIf { it.isFinite() }
                }
            }
            if (EndCard.asksCreditsNow(ep, at, done, pendingUntil != null, asks.size, lastAsk, ms)) {
                pending = answers[minOf(asks.size, answers.size - 1)]
                asks += at to ms
                lastAsk = ms
                pendingUntil = ms + replyMs
            }
            ms += 500
            at += 0.5
        }
        return asks to marker
    }

    private val notYet = Credits(start = null) // the server's `{"start": null}`: still downloading, probe busy
    private val found = Credits(start = 1180.5, duration = 1300.0)

    @Test fun reproDay19KeptTheFirstMissForTheWholeFile() {
        // Day 19's rule was "asksCredits, once per file": the first answer was the only one.
        val day19 = (600..1300).count { EndCard.asksCredits(ep, it.toDouble()) }
        assertTrue("the window itself is open for ~660 s", day19 > 600)
        // Now: the download finishes a few minutes on; the third ask gets the marker, and the card comes at the credits.
        val (asks, marker) = play(listOf(notYet, null, found))
        assertEquals(3, asks.size)
        assertEquals(1180.5, marker!!, 0.0)
        assertEquals(119.5, EndCard.upNextLeft(1300.0, marker), 0.0)
    }

    @Test fun retriesAreAMinuteApartOneAtATimeAndStopBeforeTheEnd() {
        val (asks, marker) = play(listOf(notYet), replyMs = 90_000) // every answer late (the read timeout) and empty
        assertNull(marker)
        assertTrue("a few asks, not one per tick", asks.size in 2..EndCard.CREDITS_MAX_ASKS)
        assertEquals("the first ask at 660 s left", 640.0, asks.first().first, 0.0)
        asks.zipWithNext().forEach { (a, b) ->
            assertTrue("a minute apart", b.second - a.second >= EndCard.CREDITS_RETRY_MS)
            assertTrue("never two on their way", b.second - a.second >= 90_000)
        }
        asks.drop(1).forEach { assertTrue("none in the last 20 s", ep.duration - it.first > EndCard.CREDITS_STOP_LEFT) }
        val (quick, _) = play(listOf(notYet))
        assertEquals("the cap", EndCard.CREDITS_MAX_ASKS, quick.size)
        quick.drop(1).forEach { assertTrue(ep.duration - it.first > EndCard.CREDITS_STOP_LEFT) }
    }

    @Test fun aTerminalAnswerStopsTheAsks() {
        val (asks, marker) = play(listOf(found, notYet))
        assertEquals(1, asks.size)
        assertEquals(1180.5, marker!!, 0.0)
        // The server's verdict of none found (a `guess` key, with or without a value) is terminal too: day 18's last
        // 20 s, no more asks.
        val (none, noMarker) = play(listOf(notYet, Credits(start = null, duration = 1300.0, guess = 1270.0, verdict = true)))
        assertEquals(2, none.size)
        assertNull(noMarker)
        assertEquals(EndCard.UP_NEXT_LEFT, EndCard.upNextLeft(1300.0, noMarker), 0.0)
        val (short, _) = play(listOf(Credits(start = null, duration = 200.0, verdict = true)))
        assertEquals(1, short.size)
        // A failed read of the file (a duration, no verdict) is asked again, like a file still downloading.
        val (failedRead, later) = play(listOf(Credits(start = null, duration = 1300.0), found))
        assertEquals(2, failedRead.size)
        assertEquals(1180.5, later!!, 0.0)
    }

    @Test fun theTerminalRule() {
        assertTrue(EndCard.creditsTerminal(found))
        assertTrue(EndCard.creditsTerminal(Credits(start = null, duration = 1300.0, guess = 1270.0, verdict = true)))
        assertTrue("a short file: \"guess\": null", EndCard.creditsTerminal(Credits(start = null, duration = 200.0, verdict = true)))
        assertFalse("a failed read", EndCard.creditsTerminal(Credits(start = null, duration = 1300.0)))
        assertFalse("still downloading", EndCard.creditsTerminal(notYet))
        assertFalse("no answer", EndCard.creditsTerminal(null))
        assertFalse(EndCard.creditsTerminal(Credits(start = Double.NaN)))
    }

    @Test fun theUserAndAutoplayRulesAreDay19s() {
        val now = 1_000_000L
        assertFalse("no next episode: never asked", EndCard.asksCreditsNow(ep.copy(next = null), 1200.0, false, false, 0, null, now))
        assertFalse("at the end", EndCard.asksCreditsNow(ep.copy(atEnd = true), 1290.0, false, false, 0, null, now))
        assertFalse("mid-episode", EndCard.asksCreditsNow(ep, 600.0, false, false, 0, null, now))
        assertFalse("on its way", EndCard.asksCreditsNow(ep, 1000.0, false, true, 1, now - 120_000, now))
        assertFalse("done", EndCard.asksCreditsNow(ep, 1000.0, true, false, 1, now - 120_000, now))
        assertTrue("a first ask in the last 20 s, as day 19", EndCard.asksCreditsNow(ep, 1290.0, false, false, 0, null, now))
        assertFalse("but no retry there", EndCard.asksCreditsNow(ep, 1290.0, false, false, 1, now - 120_000, now))
        assertFalse("59 s on", EndCard.asksCreditsNow(ep, 1000.0, false, false, 1, now - 59_000, now))
        assertTrue("60 s on", EndCard.asksCreditsNow(ep, 1000.0, false, false, 1, now - 60_000, now))
        // The card's own rule is untouched: Next at the credits, or the last 20 s.
        assertTrue(EndCard.nextCard(ep.copy(creditsAt = 1180.0), 110.0))
        assertFalse(EndCard.nextCard(ep, 110.0))
    }

    @Test fun theAnswerOverTheWire() = runBlocking {
        val server = MockWebServer()
        server.start()
        val api = ApiClient(server.url("/").toString(), MemoryCookieStore())
        fun json(body: String) = MockResponse().setHeader("Content-Type", "application/json").setBody(body)
        server.enqueue(json("""{"start":null}"""))
        assertFalse("not known yet", EndCard.creditsTerminal(api.creditsAnswer(11)))
        assertEquals("/api/media/11/credits", server.takeRequest().path)
        server.enqueue(json("""{"start":null,"duration":1300.0,"guess":1270.0}"""))
        assertTrue("none found", EndCard.creditsTerminal(api.creditsAnswer(11)))
        server.enqueue(json("""{"start":null,"duration":200.0,"guess":null}"""))
        assertTrue("none found, no guess", EndCard.creditsTerminal(api.creditsAnswer(11)))
        server.enqueue(json("""{"start":null,"duration":1300.0}"""))
        assertFalse("a failed read: asked again", EndCard.creditsTerminal(api.creditsAnswer(11)))
        server.enqueue(json("""{"start":1180.5,"duration":1300.0}"""))
        assertEquals(1180.5, api.creditsAnswer(11)!!.start!!, 0.0)
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AT_START))
        assertNull("a dropped request", api.creditsAnswer(11))
        server.enqueue(MockResponse().setResponseCode(500))
        assertNull(api.creditsAnswer(11))
        server.shutdown()
    }

    @Test fun theControllerAsksOneAtATimeAndDropsLateAnswers() {
        val c = File("src/main/java/com/clearstream/android/player/PlaybackController.kt").readText()
        val tick = c.substringAfter("private fun creditsTick(at: Double) {").substringBefore("\n    }\n")
        assertTrue(tick.contains("val asking = creditsJob?.isActive == true"))
        assertTrue(tick.contains("val viewing = creditsViewing"))
        assertTrue("a late answer", tick.contains("if (viewing != creditsViewing || _state.value.request?.media?.id != id) return@launch"))
        assertTrue(tick.contains("if (!EndCard.creditsTerminal(answer)) return@launch"))
        assertFalse("day 19's once-per-file mark is gone", Regex("\\bcreditsAsked\\b").containsMatchIn(c))
        val play = c.substringAfter("fun play(request: PlayRequest").substringBefore("loadJob = scope.launch")
        assertTrue("a new viewing cancels the old ask", play.contains("creditsJob?.cancel()\n        creditsJob = null\n        creditsViewing++"))
    }
}
