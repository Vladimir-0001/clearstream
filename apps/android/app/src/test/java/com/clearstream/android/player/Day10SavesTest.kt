package com.clearstream.android.player

import com.clearstream.android.api.HlsSession
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** Day 10 Android fixes (docs/PLAY-NOW.md "Day 10: Android fixes"): D10-1 the saves' order, D10-4 the renewal's words. */
@OptIn(ExperimentalCoroutinesApi::class)
class Day10SavesTest {
    /**
     * The server's rule (`routers/playback.py` `save`): a save is stamped `min(observed_at or now, now)` when the server
     * runs it, and replaces the row only when that stamp is at least the row's `updated_at`.
     */
    private class FakeServer {
        var position = 0.0
        var updatedAt = 0.0
        fun run(point: Point, observedAt: Double?, now: Double) {
            val stamp = minOf(observedAt ?: now, now)
            if (stamp >= updatedAt) { position = point.position; updatedAt = stamp }
        }
    }

    /** A frozen server: it holds every request it gets until [wake], then runs them newest first (any order can happen). */
    private class Frozen(val server: FakeServer, val offset: Double) {
        val held = mutableListOf<Pair<Save, CompletableDeferred<Unit>>>()
        var inFlightMax = 0
        private var inFlight = 0
        suspend fun send(save: Save) {
            val answered = CompletableDeferred<Unit>()
            held += save to answered
            inFlight++
            inFlightMax = maxOf(inFlightMax, inFlight)
            answered.await()
            inFlight--
        }
        fun wake(now: Double) {
            val batch = held.toList()
            held.clear()
            for ((save, answered) in batch.reversed()) {
                server.run(save.point, Saves.observedAt(save.point, offset), now)
                answered.complete(Unit)
            }
        }
    }

    /** One save per seek, a second apart; each goes out (or waits) before the next seek, as on the device. */
    private fun TestScope.seeks(line: SaveLine, positions: List<Double>, firstAt: Double) =
        positions.mapIndexed { i, p -> line.offer(Save("viewer", 12, Point(p, 3600.0, firstAt + i))).also { runCurrent() } }

    @Test fun savesHeldByAFrozenServerEndOnTheNewestPoint() = runTest {
        val server = FakeServer()
        val frozen = Frozen(server, offset = 30.0)
        val line = SaveLine(backgroundScope) { frozen.send(it) }
        // The TV's run: nine saves (seeks and the close) while the server is frozen, the newest last (1007).
        val points = listOf(1064.46, 1054.0, 1044.0, 1034.0, 1024.0, 1014.0, 1004.0, 994.0, 1007.0)
        val jobs = seeks(line, points, firstAt = 2_000_000.0)
        runCurrent()
        assertEquals("one save on its way, the rest waiting", 1, frozen.held.size)
        assertEquals("the newest replaced the seven between", 1, line.waitingCount)
        frozen.wake(now = 2_000_100.0) // the held one lands
        runCurrent()
        assertEquals("then only the newest goes", 1, frozen.held.size)
        assertEquals(1007.0, frozen.held.single().first.point.position, 0.0)
        frozen.wake(now = 2_000_101.0)
        runCurrent()
        assertEquals(1007.0, server.position, 0.0)
        assertEquals("stamped when it was seen, in the server's clock", 2_000_008.0 + 30.0, server.updatedAt, 0.0)
        assertEquals(1, frozen.inFlightMax)
        assertTrue("every save's job is done once a point at least as new has its answer", jobs.all { it.isCompleted })
    }

    @Test fun aSaveTheServerRunsLateDoesntWinOverANewerOne() {
        // A request the server held and ran after a newer one (a client that gave up waiting and sent the next).
        val server = FakeServer()
        server.run(Point(1007.0, 3600.0, 2_000_008.0), Saves.observedAt(Point(1007.0, 3600.0, 2_000_008.0), 30.0), now = 2_000_100.0)
        server.run(Point(1064.46, 3600.0, 2_000_000.0), Saves.observedAt(Point(1064.46, 3600.0, 2_000_000.0), 30.0), now = 2_000_101.0)
        assertEquals("observed_at on every save: the newer point stays", 1007.0, server.position, 0.0)
        assertNull("a clock that makes no sense: the server stamps it", Saves.observedAt(Point(5.0, 60.0, 100.0), -200.0))
    }

    @Test fun anotherFilesPointNeverReplacesThisFilesClosingSave() = runTest {
        val frozen = Frozen(FakeServer(), offset = 0.0)
        val line = SaveLine(backgroundScope) { frozen.send(it) }
        line.offer(Save("viewer", 12, Point(500.0, 3600.0, 1000.0)))
        val closing = line.offer(Save("viewer", 12, Point(900.0, 3600.0, 1001.0)))
        line.offer(Save("viewer", 13, Point(3.0, 1800.0, 1002.0))) // the next episode's first save
        runCurrent()
        assertFalse(closing.isCompleted)
        repeat(3) { frozen.wake(now = 2000.0); runCurrent() }
        assertTrue(closing.isCompleted)
        assertTrue(frozen.held.isEmpty())
        assertEquals("nothing left waiting", 0, line.waitingCount)
    }

    @Test fun aSaveThatThrowsDoesntStopTheLine() = runTest {
        val sent = mutableListOf<Double>()
        val line = SaveLine(backgroundScope) { if (it.point.position == 1.0) error("boom") else sent += it.point.position }
        line.offer(Save("viewer", 12, Point(1.0, 60.0, 1.0)))
        runCurrent()
        val next = line.offer(Save("viewer", 12, Point(2.0, 60.0, 2.0)))
        runCurrent()
        assertEquals(listOf(2.0), sent)
        assertTrue(next.isCompleted)
    }

    @Test fun aQuietRenewalThatStoppedAnotherScreenSaysSo() {
        val words = "Started here. Playback on your other screen (Chrome on Linux) was stopped: one account can play on 2 screens at once."
        assertEquals(words, Heartbeat.renewalNote(HlsSession("s", "/p.m3u8", replaced = words)))
        assertNull("nothing stopped: quiet, as before", Heartbeat.renewalNote(HlsSession("s", "/p.m3u8")))
        assertNull(Heartbeat.renewalNote(HlsSession("s", "/p.m3u8", replaced = " ")))
    }
}
