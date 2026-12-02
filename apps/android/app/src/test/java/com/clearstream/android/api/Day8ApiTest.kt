package com.clearstream.android.api

import com.clearstream.android.player.Starts
import com.clearstream.android.ui.SignInError
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.fail
import org.junit.Before
import org.junit.Test

/** Day 8, apps team (docs/PLAY-NOW.md "Day 8: apps"): the screen routes, the start report, sign-in's disk 503. */
class Day8ApiTest {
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

    private val loginOk = """{"authenticated":true,"setup_required":false,"username":"viewer","csrf_token":"csrf-1","admin":false}"""
    private val taken = "Your other screen (Chrome on Linux) took this screen's place 2 minutes ago: one account can play on 2 " +
        "screens at once. Play here instead to stop it there, or watch here once one of your screens stops."

    @Test fun theScreenThatTookThisOnesPlaceIsTheCardsWordsOrNothing() = runBlocking {
        server.enqueue(json("""{"text":"$taken","holds":true,"ago":121.4}"""))
        server.enqueue(json("""{"text":null}"""))
        server.enqueue(json("""{"detail":"Not Found"}""", 404)) // an older server
        server.enqueue(json("""{"detail":"Your NAS had a problem."}""", 500))
        val first = api.screenTaken()
        assertEquals(taken, first?.text)
        assertEquals(true, first?.holds)
        assertEquals("/api/media/screens/taken", server.takeRequest().path)
        assertNull("none recorded", api.screenTaken())
        assertNull("an older server", api.screenTaken())
        assertNull("a failed ask never throws", api.screenTaken())
    }

    @Test fun playHereInsteadIsACsrfPostAnd409SaysNoScreenHoldsThePlace() = runBlocking {
        server.enqueue(json(loginOk))
        server.enqueue(MockResponse().setResponseCode(204))
        server.enqueue(json("""{"detail":"No other screen of yours took this screen's place"}""", 409))
        api.login("viewer", "pw")
        api.takeBack()
        server.takeRequest()
        val post = server.takeRequest()
        assertEquals("POST", post.method)
        assertEquals("/api/media/screens/take-back", post.path)
        assertEquals("csrf-1", post.getHeader("X-CSRF-Token"))
        try {
            api.takeBack()
            fail()
        } catch (e: ApiException) {
            assertEquals(409, e.status)
        }
    }

    @Test fun theStartReportIsAPostTheServersModelAccepts() = runBlocking {
        server.enqueue(json(loginOk))
        server.enqueue(MockResponse().setResponseCode(204))
        server.enqueue(MockResponse().setResponseCode(429))
        api.login("viewer", "pw")
        api.reportStart(9, Starts.report("transcode", true, 12, 61.25, 2, "Clearstream Android 0.1 (Google sdk) Android 14"))
        server.takeRequest()
        val post = server.takeRequest()
        assertEquals("/api/media/9/diagnostic", post.path)
        assertEquals("csrf-1", post.getHeader("X-CSRF-Token"))
        assertEquals(
            """{"event":"start","mode":"transcode","native":true,"engine":"exoplayer","greedy":true,"cached_fragments":12,""" +
                """"position":61.25,"audio_tracks":2,"agent":"Clearstream Android 0.1 (Google sdk) Android 14"}""",
            post.body.readUtf8(),
        )
        api.reportStart(9, Starts.report("", false, 0, 0.0, 1, "")) // a 429 never throws
        assertEquals(
            "no fragment count without the greedy feed: left out, not null",
            """{"event":"start","mode":"","native":true,"engine":"exoplayer","greedy":false,"position":0.0,"audio_tracks":1,"agent":""}""",
            server.takeRequest().body.readUtf8(),
        )
    }

    @Test fun signInsDisk503ShowsTheServersWordsAndEndsAtThatAddress() = runBlocking {
        server.enqueue(json("""{"detail":"Your NAS is busy writing to its disk. Try again in a moment.","reason":"disk","retry_after":5,"request_id":"r1"}""", 503)
            .addHeader("Retry-After", "5"))
        try {
            api.login("viewer", "pw")
            fail()
        } catch (e: ApiException) {
            assertEquals(503, e.status)
            assertEquals("Your NAS is busy writing to its disk. Try again in a moment.", SignInError.words(e.status, e.message))
        }
    }
}
