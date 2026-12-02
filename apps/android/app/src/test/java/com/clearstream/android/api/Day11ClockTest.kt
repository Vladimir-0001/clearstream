package com.clearstream.android.api

import com.clearstream.android.player.Point
import com.clearstream.android.player.Saves
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Before
import org.junit.Test
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.TimeZone

/** Day 11 (docs/PLAY-NOW.md "Day 11: apps", item 4): the server's clock from any answer's `Date` header. */
class Day11ClockTest {
    private lateinit var server: MockWebServer
    private lateinit var api: ApiClient

    @Before fun setUp() {
        server = MockWebServer()
        server.start()
        api = ApiClient(server.url("/").toString(), MemoryCookieStore())
    }

    @After fun tearDown() = server.shutdown()

    private fun httpDate(ms: Long) = SimpleDateFormat("EEE, dd MMM yyyy HH:mm:ss 'GMT'", Locale.US)
        .apply { timeZone = TimeZone.getTimeZone("UTC") }.format(Date(ms))

    private val session = """{"authenticated":true,"setup_required":false,"username":"viewer","csrf_token":"c","admin":false}"""

    /** The server's rule (`routers/playback.py` `save`): stamped `min(observed_at or now, now)`, kept if not older. */
    private class FakeServer(var position: Double, var updatedAt: Double) {
        fun run(point: Point, observedAt: Double?, now: Double) {
            val stamp = minOf(observedAt ?: now, now)
            if (stamp >= updatedAt) { position = point.position; updatedAt = stamp }
        }
    }

    @Test fun theFirstAnswerOfARunGivesTheServersClock() = runBlocking {
        assertNull("nothing heard yet", api.dateOffset)
        // This phone's clock is 10 minutes behind the server's.
        val serverMs = System.currentTimeMillis() + 600_000
        server.enqueue(MockResponse().setHeader("Content-Type", "application/json").setHeader("Date", httpDate(serverMs)).setBody(session))
        api.session()
        val offset = api.dateOffset
        assertNotNull(offset)
        assertEquals("within a second (the header's whole seconds, the round trip)", 600.0, offset!!, 1.0)
    }

    @Test fun aSaveBeforeAnyServerTimeIsStampedInTheServersClock() = runBlocking {
        val deviceNow = System.currentTimeMillis() / 1000.0
        val serverNow = deviceNow + 600 // this phone's clock is 10 minutes behind
        server.enqueue(MockResponse().setHeader("Content-Type", "application/json").setHeader("Date", httpDate((serverNow * 1000).toLong())).setBody(session))
        api.session() // signing in, Home: no GET /api/playback yet, so no server_time
        // The viewer's point at 25:00, seen now. The server holds the PUT for 20 s (a disk stall); meanwhile another
        // screen of the account saves 10:00 at +10 s. The held save then runs at +20 s.
        val point = Point(1500.0, 3600.0, deviceNow)
        val before = FakeServer(900.0, serverNow - 300)
        before.run(Point(600.0, 3600.0, 0.0), null, serverNow + 10) // the other screen
        before.run(point, Saves.observedAt(point, null, deviceNow), serverNow + 20) // R10-4: unstamped
        assertEquals("R10-4: stamped as it ran, the held save beat the newer one from the other screen", 1500.0, before.position, 0.0)
        val after = FakeServer(900.0, serverNow - 300)
        after.run(Point(600.0, 3600.0, 0.0), null, serverNow + 10)
        val stamp = Saves.observedAt(point, api.dateOffset, deviceNow)
        assertEquals("stamped when it was seen, in the server's clock", serverNow, stamp!!, 1.0)
        after.run(point, stamp, serverNow + 20)
        assertEquals("the newer point stands", 600.0, after.position, 0.0)
    }

    @Test fun onlyTheServersOwnAnswersSetTheClock() {
        val other = if (server.hostName == "127.0.0.1") "localhost" else "127.0.0.1"
        server.enqueue(MockResponse().setHeader("Date", httpDate(System.currentTimeMillis() + 3_600_000)))
        api.http.newCall(okhttp3.Request.Builder().url("http://$other:${server.port}/art.jpg").build()).execute().close()
        assertNull("another host's clock (artwork) isn't the server's", api.dateOffset)
    }

    @Test fun theDateArithmetic() {
        assertNull(ServerClock.fromDate(null, 0, 0))
        // The header said 1000 s (so the server's clock read 1000.0–1000.999); sent at 399.8 s, answered at 400.2 s.
        assertEquals(600.5, ServerClock.fromDate(1_000_000, 399_800, 400_200)!!, 1e-9)
    }
}
