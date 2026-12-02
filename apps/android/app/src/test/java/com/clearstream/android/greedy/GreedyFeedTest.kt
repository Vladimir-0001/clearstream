package com.clearstream.android.greedy

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import java.io.IOException
import java.io.InterruptedIOException
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Semaphore
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

/** A fake NAS: serves `<session>/seg00003.m4s` as bytes naming the fragment, and records request order. */
private class FakeServer(var session: String = "s1") : Fetcher {
    val requests = CopyOnWriteArrayList<String>()
    val inFlight = AtomicInteger()
    var maxInFlight = 0
    @Volatile var delayMs = 0L
    @Volatile var gate: Semaphore? = null
    val script = HashMap<String, MutableList<Int>>() // fragment name -> status codes to answer first
    @Volatile var dropConnections = 0
    @Volatile var stopped: String? = null // X-Clearstream-Stopped on the old session's 404s (day 3)
    @Volatile var ended: String? = null // X-Clearstream-Ended on them (day 6)
    @Volatile var wroteUpTo = Int.MAX_VALUE // fragments past this one were never written: 404 (day 6)

    override fun get(url: String, abort: Abort): HttpResult {
        val now = inFlight.incrementAndGet()
        synchronized(this) { maxInFlight = maxOf(maxInFlight, now) }
        try {
            val name = url.substringAfterLast('/').substringBefore('?')
            requests += name
            gate?.let { g -> while (!g.tryAcquire(10, TimeUnit.MILLISECONDS)) if (abort.aborted) throw IOException("cancelled") }
            if (delayMs > 0) abort.sleep(delayMs)
            if (abort.aborted) throw IOException("cancelled")
            if (dropConnections > 0) { dropConnections--; throw IOException("connection reset") }
            synchronized(script) { script[name]?.let { if (it.isNotEmpty()) return HttpResult(it.removeAt(0), null, 0.01) } }
            if (!url.contains("/$session/")) return HttpResult(404, null, stopped = stopped, ended = ended)
            if (name.startsWith("seg") && name.substring(3, 8).toInt() > wroteUpTo) return HttpResult(404, null, ended = ended)
            return HttpResult(200, name.toByteArray())
        } finally {
            inFlight.decrementAndGet()
        }
    }
}

class GreedyFeedTest {
    private fun plan(count: Int, session: String = "s1"): VodPlan =
        VodPlan.parse(playlist("T", List(count) { 6.0 }), "https://nas/api/media/hls/$session/index.m3u8?playback_token=T")

    private fun awaitTrue(timeoutMs: Long = 5000, check: () -> Boolean) {
        val until = System.currentTimeMillis() + timeoutMs
        while (!check()) {
            if (System.currentTimeMillis() > until) fail("timed out")
            Thread.sleep(5)
        }
    }

    private fun mediaOrder(server: FakeServer) = server.requests.filter { it.startsWith("seg") }.map { it.substring(3, 8).toInt() }

    @Test fun downloadsEveryFragmentInOrderOneAtATimeIntoStorage() {
        val server = FakeServer()
        val store = MemoryStore(1 shl 30)
        val feed = GreedyFeed(plan(20), "film", "Film", store, server)
        feed.start()
        awaitTrue { feed.complete }
        assertEquals((0 until 20).toList(), mediaOrder(server))
        assertEquals(1, server.maxInFlight)
        // init section then media for each fragment
        assertEquals(listOf("init00000.mp4", "seg00000.m4s", "init00001.mp4"), server.requests.take(3))
        assertEquals(20, store.stored("film").size)
        assertArrayEquals("seg00007.m4s".toByteArray(), feed.get(7, init = false))
        feed.destroy()
    }

    @Test fun reopeningServesStoredFragmentsWithoutTheNetwork() {
        val store = MemoryStore(1 shl 30)
        val first = GreedyFeed(plan(8), "film", "Film", store, FakeServer())
        first.start()
        awaitTrue { first.complete }
        first.destroy()
        val server = FakeServer(session = "s2")
        val again = GreedyFeed(plan(8, "s2"), "film", "Film", store, server)
        again.start()
        for (i in 0 until 8) assertArrayEquals("init%05d.mp4".format(i).toByteArray(), again.get(i, init = true))
        Thread.sleep(50)
        assertEquals(emptyList<String>(), server.requests.toList())
        assertTrue(again.complete)
        again.destroy()
    }

    @Test fun aSeekDropsThePrefetchAndFetchesTheTargetNext() {
        val server = FakeServer().apply { delayMs = 30 }
        val feed = GreedyFeed(plan(100), "film", "Film", MemoryStore(1 shl 30), server)
        feed.start()
        awaitTrue { mediaOrder(server).size >= 3 }
        val bytes = feed.get(60, init = false)
        assertArrayEquals("seg00060.m4s".toByteArray(), bytes)
        val order = mediaOrder(server)
        val at = order.indexOf(60)
        assertTrue("target fetched within one fragment of the seek: $order", at in 3..5)
        // then it continues from the new playhead, in order
        awaitTrue { mediaOrder(server).size > at + 3 }
        assertEquals(listOf(61, 62, 63), mediaOrder(server).subList(at + 1, at + 4))
        assertEquals(1, server.maxInFlight)
        feed.destroy()
    }

    @Test fun retriesBusyAndDroppedConnectionsWithoutFailingTheLoad() {
        val server = FakeServer().apply {
            script["seg00000.m4s"] = mutableListOf(503, 503)
            dropConnections = 2
        }
        val feed = GreedyFeed(plan(3), "film", "Film", MemoryStore(1 shl 30), server, backoff = { 5L })
        feed.start()
        assertArrayEquals("seg00000.m4s".toByteArray(), feed.get(0, init = false))
        assertEquals(3, server.requests.count { it == "seg00000.m4s" })
        feed.destroy()
    }

    @Test fun anEndedSessionPausesUntilANewSessionWithTheSamePlanArrives() {
        val server = FakeServer()
        val deaths = AtomicInteger()
        val feed = GreedyFeed(plan(10), "film", "Film", MemoryStore(1 shl 30), server, object : GreedyFeed.Listener {
            override fun onDead() { deaths.incrementAndGet() }
        })
        server.gate = Semaphore(0)
        feed.start()
        server.gate!!.release(6) // three fragments
        awaitTrue { feed.storedCount == 3 }
        server.session = "s2" // the server restarted: the old session's URLs answer 404
        val held = server.gate!!
        server.gate = null
        held.release(100)
        val result = arrayOfNulls<ByteArray>(1)
        val done = CountDownLatch(1)
        Thread { result[0] = feed.get(5, init = false); done.countDown() }.start()
        awaitTrue { deaths.get() == 1 }
        assertTrue(feed.isDead)
        assertFalse(done.await(100, TimeUnit.MILLISECONDS)) // the player waits; it is not failed
        assertFalse(feed.rebase(plan(11, "s2"))) // a different plan is refused
        assertTrue(feed.rebase(plan(10, "s2")))
        assertTrue(done.await(2, TimeUnit.SECONDS))
        assertArrayEquals("seg00005.m4s".toByteArray(), result[0])
        awaitTrue { feed.complete }
        assertEquals(1, deaths.get())
        feed.destroy()
    }

    @Test fun aSessionStoppedForAnotherScreenSaysSoBeforeOnDeadAndAPlainEndDoesNot() {
        for (why in listOf("account", null)) {
            val server = FakeServer().apply { session = "s2"; stopped = why } // s1 was stopped
            val seen = CopyOnWriteArrayList<String?>()
            lateinit var feed: GreedyFeed
            feed = GreedyFeed(plan(10), "film", "Film", MemoryStore(1 shl 30), server, object : GreedyFeed.Listener {
                override fun onDead() { seen += feed.stoppedBy }
            })
            feed.start()
            awaitTrue { seen.size == 1 }
            assertEquals(why, seen[0])
            assertTrue(feed.rebase(plan(10, "s2")))
            assertEquals(null, feed.stoppedBy) // a new session: its own story
            feed.destroy()
        }
    }

    @Test fun anEncoderThatStoppedSaysWhereBeforeOnDeadAndRebaseClearsIt() {
        val server = FakeServer().apply { ended = "encoder"; wroteUpTo = 3 } // fragments 0-3 written, then it stopped
        val seen = CopyOnWriteArrayList<Pair<String?, Double?>>()
        lateinit var feed: GreedyFeed
        feed = GreedyFeed(plan(10), "film", "Film", MemoryStore(1 shl 30), server, object : GreedyFeed.Listener {
            override fun onDead() { seen += feed.endedBy to feed.endedAt }
        })
        feed.start()
        awaitTrue { seen.size == 1 }
        assertEquals("encoder" to 24.0, seen[0]) // fragment 4 (6 s each) is where it stopped
        assertEquals(null, feed.stoppedBy) // not another screen's stop
        assertEquals(setOf(0, 1, 2, 3), feed.storedIndices()) // what it wrote is kept, to play on from
        server.wroteUpTo = Int.MAX_VALUE
        server.session = "s2"
        assertTrue(feed.rebase(plan(10, "s2")))
        assertEquals(null, feed.endedBy)
        assertEquals(null, feed.endedAt)
        awaitTrue { feed.complete }
        assertEquals(1, seen.size)
        feed.destroy()
    }

    @Test fun aPlainEndOrAnotherScreensStopSaysNoEncoderStop() {
        for (why in listOf("account", null)) {
            val server = FakeServer().apply { session = "s2"; stopped = why }
            val seen = CopyOnWriteArrayList<Pair<String?, Double?>>()
            lateinit var feed: GreedyFeed
            feed = GreedyFeed(plan(10), "film", "Film", MemoryStore(1 shl 30), server, object : GreedyFeed.Listener {
                override fun onDead() { seen += feed.endedBy to feed.endedAt }
            })
            feed.start()
            awaitTrue { seen.size == 1 }
            assertEquals(null to null, seen[0])
            feed.destroy()
        }
    }

    @Test fun aCancelledLoadGivesUpItsPlace() {
        val server = FakeServer().apply { gate = Semaphore(0) }
        val feed = GreedyFeed(plan(10), "film", "Film", MemoryStore(1 shl 30), server)
        feed.start()
        val error = arrayOfNulls<Throwable>(1)
        val loader = Thread { try { feed.get(8, init = true) } catch (t: Throwable) { error[0] = t } }
        loader.start()
        Thread.sleep(50)
        loader.interrupt()
        loader.join(2000)
        assertTrue(error[0] is InterruptedIOException)
        feed.destroy()
    }

    @Test fun olderFilmsAreEvictedFirstThenTheFeedKeepsAShortRunInMemory() {
        // Each fragment is 26 bytes (init + media names); budget fits 10 fragments.
        var clock = 0L
        val store = MemoryStore(260) { clock++ }
        val old = GreedyFeed(plan(4), "old", "Old", store, FakeServer())
        old.start(); awaitTrue { old.complete }; old.destroy()
        val server = FakeServer()
        val feed = GreedyFeed(plan(50), "new", "New", store, server, memoryCap = 6L * 1024 * 1024 * 3)
        feed.start()
        awaitTrue { feed.storageFull }
        assertEquals(emptySet<Int>(), store.stored("old")) // the old film went first, whole
        assertEquals(10, store.stored("new").size)
        Thread.sleep(100)
        // Full: only a short run ahead of the playhead stays in memory, not the whole film.
        val fetched = mediaOrder(server).size
        assertTrue("fetched $fetched", fetched in 10..13)
        feed.position(100.0) // playback moved on: it follows
        awaitTrue { mediaOrder(server).contains(17) }
        feed.destroy()
    }

    // Day 10 (docs/PLAY-NOW.md "Day 10: apps"): parked as the app left with the film paused. A fragment request out of
    // sight would revive the session at once (an encoder restart and the screen's place taken again, for nothing).
    @Test fun aHeldFeedAsksNothingDropsItsFetchWithoutDyingAndGoesOnWhenLetGo() {
        val server = FakeServer().apply { delayMs = 40 }
        var deaths = 0
        val feed = GreedyFeed(plan(50), "film", "Film", MemoryStore(1 shl 30), server, object : GreedyFeed.Listener {
            override fun onDead() { deaths++ }
        })
        feed.start()
        awaitTrue { mediaOrder(server).size >= 2 }
        feed.hold(true)
        Thread.sleep(60) // the fetch on its way is dropped
        val asked = server.requests.size
        // A load that waits while held (ExoPlayer buffering a paused film) waits: nothing goes out.
        var got: ByteArray? = null
        val loader = Thread { got = feed.get(30, init = false) }.apply { start() }
        Thread.sleep(250)
        assertEquals("nothing asked while held", asked, server.requests.size)
        assertEquals(null, got)
        assertFalse("dropping its fetch is no dead session", feed.isDead)
        assertEquals(0, deaths)
        assertTrue(feed.isHeld)
        feed.hold(false)
        loader.join(5000)
        assertArrayEquals("seg00030.m4s".toByteArray(), got)
        awaitTrue { mediaOrder(server).contains(31) } // and on from there
        assertEquals(1, server.maxInFlight)
        feed.destroy()
    }
}
