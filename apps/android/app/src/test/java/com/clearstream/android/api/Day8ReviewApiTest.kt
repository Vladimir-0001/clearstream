package com.clearstream.android.api

import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.fail
import org.junit.Before
import org.junit.Test

/**
 * Day-8 review, apps (docs/PLAY-NOW.md "Day 8 review fixes (apps)"): "Play here instead" keeps the sign-in the card was
 * about. The server keeps the place for that sign-in (`transcode.take_back`), so a quiet new sign-in got 409.
 */
class Day8ReviewApiTest {
    private lateinit var server: MockWebServer
    private lateinit var api: ApiClient
    private var reauths = 0

    @Before fun setUp() {
        server = MockWebServer()
        server.start()
        api = ApiClient(server.url("/").toString(), MemoryCookieStore())
        reauths = 0
        api.reauthenticate = { reauths++; api.login("viewer", "pw"); true }
    }

    @After fun tearDown() = server.shutdown()

    private fun json(body: String, code: Int = 200) =
        MockResponse().setResponseCode(code).setHeader("Content-Type", "application/json").setBody(body)

    private fun session(csrf: String) =
        json("""{"authenticated":true,"setup_required":false,"username":"viewer","csrf_token":"$csrf","admin":false}""")

    private val signedOut = json("""{"authenticated":false,"setup_required":false}""")
    private val csrf403 = json("""{"detail":"Missing or invalid CSRF token"}""", 403)

    @Test fun aStaleTokenIsRefreshedForTheSameSignIn() = runBlocking {
        api.csrf = "from-an-older-session"
        server.enqueue(csrf403)
        server.enqueue(session("csrf-2"))
        server.enqueue(MockResponse().setResponseCode(204))
        api.takeBack()
        assertEquals("no new sign-in", 0, reauths)
        assertEquals("from-an-older-session", server.takeRequest().getHeader("X-CSRF-Token"))
        assertEquals("/api/auth/session", server.takeRequest().path)
        val again = server.takeRequest()
        assertEquals("/api/media/screens/take-back", again.path)
        assertEquals("csrf-2", again.getHeader("X-CSRF-Token"))
    }

    @Test fun noTokenYetIsRefreshedToo() = runBlocking {
        // The app started offline: checkSession's session() failed, so the first POST went without a token.
        server.enqueue(csrf403)
        server.enqueue(session("csrf-1"))
        server.enqueue(MockResponse().setResponseCode(204))
        api.takeBack()
        assertEquals(0, reauths)
        assertEquals(null, server.takeRequest().getHeader("X-CSRF-Token"))
        server.takeRequest()
        assertEquals("csrf-1", server.takeRequest().getHeader("X-CSRF-Token"))
    }

    @Test fun anEndedSignInIsA401AndNoNewSignIn() = runBlocking {
        server.enqueue(json("""{"detail":"Authentication required"}""", 401))
        server.enqueue(csrf403)
        server.enqueue(signedOut)
        for (case in listOf("expired cookie", "403, and the session ask says signed out")) {
            try {
                api.takeBack()
                fail(case)
            } catch (e: ApiException) {
                assertEquals(case, 401, e.status)
            }
        }
        assertEquals(0, reauths)
        assertEquals(3, server.requestCount)
    }

    @Test fun otherPostsRefreshTheTokenAndStillSignInAgainWhenSignedOut() = runBlocking {
        server.enqueue(csrf403)
        server.enqueue(session("csrf-2"))
        server.enqueue(MockResponse().setResponseCode(204))
        api.savePosition(12, 61.5, 3600.0)
        assertEquals("a stale token costs no new sign-in", 0, reauths)
        repeat(3) { server.takeRequest() }
        server.enqueue(csrf403)
        server.enqueue(signedOut)
        server.enqueue(session("csrf-3")) // the login
        server.enqueue(MockResponse().setResponseCode(204))
        api.savePosition(12, 62.5, 3600.0)
        assertEquals("signed out: sign in again, as before", 1, reauths)
        assertEquals("/api/playback/12", server.takeRequest().path)
        assertEquals("/api/auth/session", server.takeRequest().path)
        assertEquals("/api/auth/login", server.takeRequest().path)
        assertEquals("csrf-3", server.takeRequest().getHeader("X-CSRF-Token"))
    }
}
