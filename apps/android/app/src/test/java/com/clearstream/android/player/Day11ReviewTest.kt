package com.clearstream.android.player

import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.common.util.Util
import com.clearstream.android.api.ApiException
import com.clearstream.android.api.Position
import com.clearstream.android.ui.PlayerNote
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.lang.reflect.Proxy

/** Day 11 review fixes, Android (docs/PLAY-NOW.md "Day 11 review fixes: Android"): review P2, D11-14, D11-15, D11-16. */
class Day11ReviewTest {
    private val now = 2_000_000.0
    private val account = "kid"

    // ----- Review P2: one file's failed check held back every other unsent point

    /** A device store with [points] and a server whose `GET /api/playback/ID` answers [answers] (or throws). */
    private class Device(points: List<Pair<Long, Point>>, val answers: Map<Long, () -> Position>) {
        val unsent = Unsent(MemoryPointStore())
        val saved = mutableListOf<Long>()
        val asked = mutableListOf<Long>()
        var saveFails: ApiException? = null

        init { points.forEach { (m, p) -> unsent.keep("kid", m, p) } }

        // As PlaybackController.sendUnsent wires it (clearToSend, savePosition, Unsent.sent).
        fun flush(playing: Long? = null): Int = runBlocking {
            UnsentFlush.flush(unsent.all("kid"), playing, 2_000_000.0,
                clear = { m, p -> UnsentFlush.clear(m, p) { asked += it; answers.getValue(it)() } },
                save = { m, _ -> saveFails?.let { throw it }; saved += m },
                forget = { m, p -> unsent.sent("kid", m, p) })
        }
    }

    private fun gone(): Position = throw ApiException(404, "Media not found")
    private fun broken(): Position = throw ApiException(500, "HTTP 500")
    private fun away(): Position = throw ApiException(0, "Can't reach your Clearstream server")

    @Test fun aDeletedFilesBlindPointNoLongerHoldsBackTheOthers() {
        // Oldest first: a blind point for a file deleted since, then two other files' ordinary unsent points.
        val device = Device(listOf(
            1L to Point(46.5, 1200.0, now - 3000, blind = true),
            2L to Point(300.0, 1200.0, now - 2000),
            3L to Point(800.0, 2400.0, now - 1000),
        ), mapOf(1L to ::gone))
        assertEquals("the other files' points go up (was 0: the 404 kept the point and stopped the flush)", 2, device.flush())
        assertEquals(listOf(2L, 3L), device.saved)
        assertNull("the deleted file's point is forgotten (404, as a refused save)", device.unsent.get(account, 1))
        assertTrue("nothing is left for the next flush", device.unsent.all(account).isEmpty())
        // 422 (not a point the server takes) is the same refusal.
        assertEquals(UnsentFlush.Clear.FORGET, UnsentFlush.check(Point(1.0, 10.0, now, blind = true), null, ApiException(422, "no")))
    }

    @Test fun aLasting500KeepsOnlyThatPointAndTheOthersStillGo() {
        val blind = Point(46.5, 1200.0, now - 3000, blind = true)
        val device = Device(listOf(1L to blind, 2L to Point(300.0, 1200.0, now - 2000)), mapOf(1L to ::broken))
        assertEquals("the other file's point goes (was 0 for as long as the 500 lasted)", 1, device.flush())
        assertEquals(listOf(2L), device.saved)
        assertEquals("the blind point is kept: unchecked, it may not overwrite the server's point", blind, device.unsent.get(account, 1))
        // The next flush asks again; once the server answers with no point further on, it goes.
        val healed = Device(listOf(1L to blind), mapOf(1L to { Position(0.0, 0.0, 0.0) }))
        assertEquals(1, healed.flush())
        assertEquals(listOf(1L), healed.saved)
    }

    @Test fun aServerNotThereStillStopsTheFlushAndGuardsStand() {
        // Unreachable (status 0): nothing else would go either, so it stops and keeps everything, as before.
        val device = Device(listOf(1L to Point(46.5, 1200.0, now - 3000, blind = true), 2L to Point(300.0, 1200.0, now - 2000)),
            mapOf(1L to ::away))
        assertEquals(0, device.flush())
        assertEquals("no save tried after the ask found no server", emptyList<Long>(), device.saved)
        assertEquals(2, device.unsent.all(account).size)
        // D11-2's rule stands: a blind point behind the server's resume point is forgotten, not sent.
        val behind = Device(listOf(1L to Point(46.5, 1200.0, now - 3000, blind = true)), mapOf(1L to { Position(271.586, 1200.0, now - 3600) }))
        assertEquals(0, behind.flush())
        assertTrue(behind.unsent.all(account).isEmpty())
        // An ordinary point asks nothing; the file playing is left to its own saves; a failed save still stops the flush.
        val plain = Device(listOf(5L to Point(10.0, 100.0, now - 20), 6L to Point(20.0, 100.0, now - 10)), emptyMap())
        assertEquals(1, plain.flush(playing = 5L))
        assertEquals(emptyList<Long>(), plain.asked)
        val failing = Device(listOf(5L to Point(10.0, 100.0, now - 20), 6L to Point(20.0, 100.0, now - 10)), emptyMap())
        failing.saveFails = ApiException(503, "busy")
        assertEquals(0, failing.flush())
        assertEquals(2, failing.unsent.all(account).size)
    }

    // ----- D11-14: the edge's words were hidden until a tap

    @Test fun theEdgesWordsShowWhileItIsPausedThereWithTheControlsFaded() {
        val words = EventEdge.words(230.0)
        assertEquals("Still downloading. You can watch up to 3:50.", words)
        // Device QA 4: the controls had faded while the film played (visible false), then the edge paused it.
        assertTrue("paused at the edge: the words show (was hidden until a tap)",
            PlayerNote.shows(words, error = null, busy = false, visible = false, playing = false))
        assertTrue("with them the controls, as before", PlayerNote.controlsDrawn(visible = false, error = null, playing = false, busy = false))
        // Unchanged: loading shows them; playing with the controls faded hides them; an error card hides them.
        assertTrue(PlayerNote.shows("Reconnecting…", null, busy = true, visible = false, playing = false))
        assertFalse(PlayerNote.shows(words, null, busy = false, visible = false, playing = true))
        assertTrue(PlayerNote.shows(words, null, busy = false, visible = true, playing = true))
        assertFalse(PlayerNote.shows(words, "Can't play", busy = false, visible = true, playing = false))
        assertFalse(PlayerNote.shows(null, null, busy = false, visible = true, playing = false))
    }

    // ----- D11-15: a fragment cut short near the moving edge restarted with "Reconnecting…"

    @Test fun aMalformedFragmentNearTheEdgeIsTheEdgeNotAReconnect() {
        // Device QA 4, 78600: "Invalid NAL length" at 225.962 (saves.jsonl 09:37:32; buffered to 227.04) with the edge at
        // 236.33 (playback-info 09:37:28). The plain rule's 10 s missed it by 0.37 s.
        val edge = 236.331
        assertFalse("the plain rule, as before", EventEdge.errorIsEdge(225.962, edge))
        assertTrue("a malformed fragment there is the edge", EventEdge.errorIsEdge(225.962, edge, malformed = true))
        assertTrue(EventEdge.malformed(PlaybackException.ERROR_CODE_PARSING_CONTAINER_MALFORMED))
        // Further back it is a damaged fragment, not the edge: the reconnect as before. Other errors keep the plain rule.
        assertFalse(EventEdge.errorIsEdge(215.0, edge, malformed = true))
        assertFalse(EventEdge.malformed(PlaybackException.ERROR_CODE_IO_NETWORK_CONNECTION_FAILED))
        assertFalse(EventEdge.malformed(PlaybackException.ERROR_CODE_IO_BAD_HTTP_STATUS))
        // No edge (the download done, as for 78610's second error at 265.96): a reconnect, which then played to 270.
        assertFalse(EventEdge.errorIsEdge(265.962, null, malformed = true))
        // Play there goes on at once: the download is already 10 s past the point.
        assertTrue(EventEdge.canGoOn(225.962, edge))
    }

    // ----- D11-16: after an outside stop, a black player where Play did nothing

    /** A player in [state] that records what is done to it. */
    private fun player(state: Int, calls: MutableList<String>): Player = Proxy.newProxyInstance(javaClass.classLoader, arrayOf(Player::class.java)) { _, m, _ ->
        when (m.name) {
            "getPlaybackState" -> state
            "isCommandAvailable" -> true
            "getPlayWhenReady" -> true
            else -> { calls += m.name; if (m.returnType == java.lang.Boolean.TYPE) false else null }
        }
    } as Player

    @Test fun playAfterAStopFromOutsideTheAppStartsAgainThere() {
        // The app's own Play: the stop kept playWhenReady true, so the toggle turned it false on an idle player.
        val before = Replay.press(ended = false, playWhenReady = true)
        assertFalse("day 11: no new load, and the press paused", before.again || before.play)
        val after = Replay.press(ended = false, playWhenReady = true, stoppedOutside = true)
        assertTrue("a new load from where it stopped", after.again)
        assertTrue("and it plays", after.play)
        assertFalse("not a replay from 0:00", after.fromStart)
        assertTrue("the end's Replay is unchanged", Replay.press(ended = true, playWhenReady = true).fromStart)

        // The session's stop (Android's system UI): it still stops the player, and the app is told.
        val calls = mutableListOf<String>()
        var told = 0
        SessionPlayer(player(Player.STATE_READY, calls), stopped = { told++ }) { false }.stop()
        assertEquals(listOf("stop"), calls)
        assertEquals(1, told)

        // The session's Play on the idle player (media3's own rule): the app starts again instead of re-preparing.
        val idle = mutableListOf<String>()
        var again = 0
        Util.handlePlayButtonAction(SessionPlayer(player(Player.STATE_IDLE, idle), playAfterStop = { again++; true }) { false })
        assertEquals(1, again)
        assertEquals("no prepare of the old item; play() plays the new load", listOf("play"), idle)
        // Idle for any other reason (the edge after an error, a failed load): the session's own way, as before.
        val other = mutableListOf<String>()
        Util.handlePlayButtonAction(SessionPlayer(player(Player.STATE_IDLE, other), playAfterStop = { false }) { false })
        assertEquals(listOf("prepare", "play"), other)
    }
}
