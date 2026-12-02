package com.clearstream.android.api

import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/** Day 9 Android fixes (docs/PLAY-NOW.md "Day 9: Android fixes"): the heartbeat's gone session, an unsent point's time. */
class Day9AndroidApiTest {
    private lateinit var server: MockWebServer
    private lateinit var api: ApiClient

    @Before fun setUp() {
        server = MockWebServer()
        server.start()
        api = ApiClient(server.url("/").toString(), MemoryCookieStore())
    }

    @After fun tearDown() = server.shutdown()

    private fun json(body: String, code: Int = 200) =
        MockResponse().setResponseCode(code).setHeader("Content-Type", "application/json").setBody(body)

    // D9-2: a restarted server answers the heartbeat with a plain 404. It read as nothing to say, as unreachable does.
    @Test fun aPlain404OnTheHeartbeatIsASessionGoneAndNothingElseIs() = runBlocking {
        val ended = """{"detail":"Playback session has ended"}"""
        server.enqueue(json(ended, 404))
        server.enqueue(json(ended, 404).addHeader("X-Clearstream-Stopped", "account"))
        server.enqueue(json(ended, 404).addHeader("X-Clearstream-Ended", "encoder"))
        server.enqueue(json("""{"timeline":"vod","encoder":"copy"}"""))
        server.enqueue(json("""{"detail":"Your NAS had a problem."}""", 500))
        assertEquals(SessionBeat(gone = true), api.sessionBeat("abc", playing = true))
        assertEquals("another screen: its own way, not a renewal", SessionBeat(stopped = "account"), api.sessionBeat("abc", playing = true))
        assertEquals("its encoder stopped: the loads' way", SessionBeat(ended = "encoder"), api.sessionBeat("abc", playing = true))
        assertFalse("running", api.sessionBeat("abc", playing = true).gone)
        assertFalse("a 500 isn't a gone session", api.sessionBeat("abc", playing = true).gone)
        server.shutdown()
        assertFalse("unreachable isn't either", api.sessionBeat("abc", playing = true).gone)
    }

    // D9-3: an unsent point goes up with the time it was seen; a live save still says nothing (the server's now).
    @Test fun anUnsentPointCarriesItsObservedTimeAndTheServerSaysItsClock() = runBlocking {
        server.enqueue(MockResponse().setResponseCode(204))
        server.enqueue(MockResponse().setResponseCode(204))
        server.enqueue(json("""{"position":61.5,"duration":3600,"updated_at":1763800000.5,"server_time":1763800100.25}"""))
        api.savePosition(12, 61.5, 3600.0)
        api.savePosition(12, 900.0, 3600.0, observedAt = 1763800050.5)
        val p = api.position(12)
        assertEquals("""{"position":61.5,"duration":3600.0}""", server.takeRequest().body.readUtf8())
        assertEquals("""{"position":900.0,"duration":3600.0,"observed_at":1.7638000505E9}""", server.takeRequest().body.readUtf8())
        assertEquals(1763800100.25, p.serverTime, 0.0)
        assertTrue(p.updatedAt > 0)
    }
}
