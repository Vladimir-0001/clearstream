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

/** Day 10 (docs/PLAY-NOW.md "Day 10: apps"): the app names itself at sign-in (D9-7), and parks a session as it leaves. */
class Day10ApiTest {
    private lateinit var server: MockWebServer
    private lateinit var api: ApiClient

    @Before fun setUp() {
        server = MockWebServer()
        server.start()
        api = ApiClient(server.url("/").toString(), MemoryCookieStore(), userAgent = ApiClient.agentFor("0.1.0", "15", "Pixel 6"))
    }

    @After fun tearDown() = server.shutdown()

    private fun json(body: String, code: Int = 200) =
        MockResponse().setResponseCode(code).setHeader("Content-Type", "application/json").setBody(body)

    private val loginOk = """{"authenticated":true,"setup_required":false,"username":"viewer","csrf_token":"csrf-1","admin":false}"""

    // D9-7: the server saved this app's sign-in as kind "browser", named "Browser" (OkHttp's agent names no system),
    // and other screens said so. It reads `app` from the body and the system from the User-Agent (app/routers/auth.py).
    @Test fun theSignInSaysItIsTheAppAndEveryRequestNamesAndroid() = runBlocking {
        server.enqueue(json(loginOk))
        server.enqueue(json("[]"))
        api.login("viewer", "pw")
        api.continueWatching()
        val login = server.takeRequest()
        assertEquals("""{"username":"viewer","password":"pw","app":true}""", login.body.readUtf8())
        val agent = login.getHeader("User-Agent")!!
        assertEquals("Clearstream-Android/0.1.0 (Android 15; Pixel 6)", agent)
        assertTrue("the server's client_name finds the system", "Android" in agent)
        assertFalse("not a browser: the plain-http Origin check is for browsers", agent.startsWith("Mozilla/"))
        assertFalse("never an Apple engine (transcode.apple_client)", listOf("iPhone", "iPad", "Macintosh").any { it in agent })
        assertEquals(agent, server.takeRequest().getHeader("User-Agent"))
    }

    @Test fun theAgentWithoutAReleaseOrModelStillNamesAndroid() {
        assertEquals("Clearstream-Android/0 (Android)", ApiClient.agentFor("0", "", ""))
        assertEquals("Clearstream-Android/0.1.0 (Android 11; ADT-3; TV)", ApiClient.agentFor("0.1.0", "11", " ADT-3 ", tv = true))
    }

    // A request that names its own agent (ExoPlayer's data source) keeps it.
    @Test fun aRequestWithItsOwnAgentKeepsIt() {
        server.enqueue(MockResponse().setResponseCode(200))
        api.http.newCall(okhttp3.Request.Builder().url(server.url("/x")).header("User-Agent", "ExoPlayerLib/1.5.1").build()).execute().close()
        assertEquals("ExoPlayerLib/1.5.1", server.takeRequest().getHeader("User-Agent"))
    }

    // Day 10: `POST /api/media/hls/{id}/park` is a CSRF write; a failure (unreachable, signed out) is never thrown, and
    // never signs in again.
    @Test fun parkIsACsrfPostThatNeverThrowsOrSignsInAgain() = runBlocking {
        var reauths = 0
        api.reauthenticate = { reauths++; true }
        server.enqueue(json(loginOk))
        server.enqueue(MockResponse().setResponseCode(204))
        server.enqueue(json("""{"detail":"Not authenticated"}""", 401))
        api.login("viewer", "pw")
        api.parkHls("abc123")
        api.parkHls("abc123")
        server.takeRequest()
        val park = server.takeRequest()
        assertEquals("POST", park.method)
        assertEquals("/api/media/hls/abc123/park", park.path)
        assertEquals("csrf-1", park.getHeader("X-CSRF-Token"))
        assertEquals(0, reauths)
        server.shutdown()
        api.parkHls("abc123") // unreachable: nothing thrown
    }
}
