package com.clearstream.android.api

import com.clearstream.android.greedy.Abort
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Before
import org.junit.Test

class ApiClientTest {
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

    @Test fun loginKeepsTheCookieAndSendsCsrfOnWrites() = runBlocking {
        server.enqueue(json(loginOk).addHeader("Set-Cookie", "cs_session=abc; Path=/; HttpOnly; Max-Age=3600"))
        server.enqueue(MockResponse().setResponseCode(204))
        val info = api.login("viewer", "pw")
        assertEquals("viewer", info.username)
        api.savePosition(12, 61.5, 3600.0)
        val loginReq = server.takeRequest()
        assertEquals("/api/auth/login", loginReq.path)
        assertTrue(loginReq.body.readUtf8().contains("\"username\":\"viewer\""))
        val put = server.takeRequest()
        assertEquals("PUT", put.method)
        assertEquals("/api/playback/12", put.path)
        assertEquals("csrf-1", put.getHeader("X-CSRF-Token"))
        assertEquals("cs_session=abc", put.getHeader("Cookie"))
        assertEquals("""{"position":61.5,"duration":3600.0}""", put.body.readUtf8())
    }

    @Test fun anExpiredSessionSignsInAgainAndRetriesOnce() = runBlocking {
        var reauths = 0
        api.reauthenticate = { reauths++; api.login("viewer", "pw"); true }
        server.enqueue(json("""{"detail":"Not authenticated"}""", 401))
        server.enqueue(json(loginOk))
        server.enqueue(json("""[]"""))
        assertEquals(emptyList<ContinueItem>(), api.continueWatching())
        assertEquals(1, reauths)
        assertEquals("/api/playback", server.takeRequest().path)
        assertEquals("/api/auth/login", server.takeRequest().path)
        assertEquals("/api/playback", server.takeRequest().path)
    }

    @Test fun onlyThePlayersPlaybackInfoSaysPlay() = runBlocking {
        // Day 27 review (M1): a prefetch is a look and never says `play`; the player's ask (a press) does, so the NAS
        // resumes a paused download whose start isn't here only for a press.
        repeat(3) { server.enqueue(json("""{"mode":"unreadable","still_downloading":true}""")) }
        api.playbackInfo(9, hevc = false)
        api.playbackInfo(9, hevc = true, play = true)
        api.playbackInfo(9, hevc = false, play = true)
        assertEquals("/api/media/9/playback-info", server.takeRequest().path)
        assertEquals("/api/media/9/playback-info?hevc=true&play=1", server.takeRequest().path)
        assertEquals("/api/media/9/playback-info?play=1", server.takeRequest().path)
    }

    @Test fun hlsSessionAsksForTheFullTimelineAndReportsBusy() = runBlocking {
        server.enqueue(json("""{"session":"s1","playlist":"/api/media/hls/s1/index.m3u8?playback_token=t","start":0.0,"timeline":"vod","duration":480.0}"""))
        server.enqueue(json("""{"detail":"busy"}""", 503).addHeader("Retry-After", "5"))
        val session = api.hlsSession(9, 125.0, 1, hevc = true, force = false)
        assertEquals("vod", session.timeline)
        val path = server.takeRequest().path!!
        assertTrue(path, path.startsWith("/api/media/9/hls?start=125.00&audio=1&hevc=true&native_vod=true"))
        try {
            api.hlsSession(9, 0.0, 0, hevc = false, force = false)
            fail()
        } catch (e: ApiException) {
            assertEquals(503, e.status)
            assertEquals(5.0, e.retryAfterSeconds!!, 0.0)
            assertEquals("busy", e.message)
        }
    }

    @Test fun aPlaylist404CarriesTheStoppedReason() = runBlocking {
        // Day-7 review: the greedy feed's renewal tells a session stopped for another screen from a reaped one.
        server.enqueue(MockResponse().setResponseCode(404).addHeader("X-Clearstream-Stopped", "account"))
        server.enqueue(MockResponse().setResponseCode(404))
        for (expected in listOf("account", null)) {
            try {
                api.text("/api/media/hls/s1/index.m3u8")
                fail()
            } catch (e: ApiException) {
                assertEquals(404, e.status)
                assertEquals(expected, e.stopped)
            }
        }
    }

    @Test fun theDamageReportIsAPostTheServersModelAccepts() = runBlocking {
        // Day 7: every field the server's PlaybackDiagnostic needs for `damaged` is sent (the Json drops defaults).
        server.enqueue(json(loginOk))
        server.enqueue(MockResponse().setResponseCode(204))
        api.login("viewer", "pw")
        api.reportDamaged(9, DamageReport("damaged", 53, "encoder", "encoder_twice", "transcode", true, "exoplayer", false, 53.9, "Clearstream Android"))
        server.takeRequest()
        val post = server.takeRequest()
        assertEquals("POST", post.method)
        assertEquals("/api/media/9/diagnostic", post.path)
        assertEquals("csrf-1", post.getHeader("X-CSRF-Token"))
        assertEquals(
            """{"event":"damaged","damaged_at":53,"trigger":"encoder","reason":"encoder_twice","mode":"transcode","native":true,""" +
                """"engine":"exoplayer","greedy":false,"position":53.9,"agent":"Clearstream Android"}""",
            post.body.readUtf8(),
        )
        server.enqueue(MockResponse().setResponseCode(429))
        api.reportDamaged(9, DamageReport("damaged", 53, "encoder", "encoder_twice", "", true, "exoplayer", false, 53.0, "")) // never throws
    }

    @Test fun parsesLibraryAndContinueRowsIgnoringUnknownFields() = runBlocking {
        server.enqueue(json("""{"items":[{"key":"movie:tt0063350","kind":"movie","name":"Night of the Living Dead","year":"1968",
            "title":{"id":"tt0063350","kind":"movie","title":"Night of the Living Dead","poster":"https://img/p.jpg","episodes":[],"extra":1},
            "files":[{"media":{"id":3,"title":"Night","kind":"video","mime":"video/x-matroska","size":10,"mtime":1.5,"rel_path":"a.mkv","has_poster":false,"browser_playable":false},
            "season":null,"episodes":[],"position":0,"duration":0,"hidden":false,"added_by":null}],"file_count":1,"size":10,"mtime":1.5,
            "summary":{"ready":0,"missing":0,"downloading":0,"upcoming":0,"unknown":0,"total":0,"seasons":0,"complete":false},
            "seasons":[],"metadata_available":true,"resume":null,"added_by":[]}],"total":1,"stats":{},"errors":[]}"""))
        val page = api.library(kind = "movie")
        assertEquals(1, page.total)
        assertEquals("https://img/p.jpg", page.items[0].poster)
        assertEquals(3L, page.items[0].files[0].media.id)
        assertNull(page.items[0].resume)
        assertEquals("/api/library?kind=movie&sort=recent&page=1&page_size=48", server.takeRequest().path)
    }

    @Test fun theHeartbeatSaysPlayingAndReadsTheStoppedHeader() = runBlocking {
        val ended = """{"detail":"Playback session has ended"}"""
        server.enqueue(json("""{"encoder":"copy"}"""))
        server.enqueue(json(ended, 404).addHeader("X-Clearstream-Stopped", "account"))
        server.enqueue(json(ended, 404)) // a plain end, or a server before day 3
        assertNull(api.sessionStopped("abc", playing = true))
        assertEquals("account", api.sessionStopped("abc", playing = true))
        assertNull(api.sessionStopped("abc", playing = false))
        assertEquals("/api/media/hls/abc/stats?playing=1", server.takeRequest().path)
        assertEquals("/api/media/hls/abc/stats?playing=1", server.takeRequest().path)
        assertEquals("/api/media/hls/abc/stats", server.takeRequest().path)
        server.shutdown()
        assertNull(api.sessionStopped("abc", playing = true)) // unreachable: nothing to say, never throws
    }

    @Test fun theHeartbeatReadsTheEncodersStopAndTheSound() = runBlocking {
        val ended = """{"detail":"Playback session has ended"}"""
        server.enqueue(json(ended, 404).addHeader("X-Clearstream-Ended", "encoder"))
        server.enqueue(json("""{"timeline":"vod","encoder":"libx264","audio":"silent","streams":1}"""))
        server.enqueue(json("""{"timeline":"vod","encoder":"copy","audio":null}"""))
        server.enqueue(json("""{"timeline":"event"}""")) // an older server: no audio at all
        server.enqueue(json(ended, 404).addHeader("X-Clearstream-Stopped", "share"))
        assertEquals(SessionBeat(ended = "encoder"), api.sessionBeat("abc", playing = true))
        assertEquals(SessionBeat(audio = "silent"), api.sessionBeat("abc", playing = true))
        assertEquals(SessionBeat(), api.sessionBeat("abc", playing = true))
        assertEquals(SessionBeat(), api.sessionBeat("abc", playing = true))
        assertEquals(SessionBeat(stopped = "share"), api.sessionBeat("abc", playing = true))
        server.shutdown()
        assertEquals(SessionBeat(), api.sessionBeat("abc", playing = true)) // unreachable: never throws
    }

    @Test fun fragmentsCarryTheEncodersStopAndAStartItsSound() = runBlocking {
        server.enqueue(MockResponse().setResponseCode(404).addHeader("X-Clearstream-Ended", "encoder"))
        server.enqueue(MockResponse().setResponseCode(404))
        server.enqueue(json("""{"session":"s9","playlist":"/api/media/hls/s9/index.m3u8","start":30.0,"audio":"other"}"""))
        server.enqueue(json("""{"session":"s8","playlist":"/api/media/hls/s8/index.m3u8"}"""))
        val seg = server.url("/api/media/hls/a/seg00001.m4s").toString()
        val first = api.fetcher.get(seg, Abort())
        assertEquals("encoder", first.ended)
        assertNull(first.stopped)
        assertNull(api.fetcher.get(seg, Abort()).ended)
        assertEquals("other", api.hlsSession(5, 30.0, 0, hevc = false, force = false, vod = false).audio)
        assertNull(api.hlsSession(5, 0.0, 0, hevc = false, force = false).audio)
    }

    @Test fun fragmentsCarryTheStoppedReasonAndAStartItsReplacedNote() = runBlocking {
        server.enqueue(MockResponse().setResponseCode(404).addHeader("X-Clearstream-Stopped", "share"))
        server.enqueue(MockResponse().setResponseCode(404))
        server.enqueue(json("""{"session":"s9","playlist":"/api/media/hls/s9/index.m3u8","timeline":"vod",
            "replaced":"Started here. Playback on your other screen (Chrome on Linux) was stopped."}"""))
        server.enqueue(json("""{"session":"s8","playlist":"/api/media/hls/s8/index.m3u8"}"""))
        val seg = server.url("/api/media/hls/a/seg00001.m4s").toString()
        assertEquals("share", api.fetcher.get(seg, Abort()).stopped)
        assertNull(api.fetcher.get(seg, Abort()).stopped)
        assertEquals("Started here. Playback on your other screen (Chrome on Linux) was stopped.",
            api.hlsSession(5, 0.0, 0, hevc = false, force = false).replaced)
        assertNull(api.hlsSession(5, 0.0, 0, hevc = false, force = false).replaced)
    }

    @Test fun unreachableServerIsStatusZero() = runBlocking {
        server.shutdown()
        try {
            api.session()
            fail()
        } catch (e: ApiException) {
            assertEquals(0, e.status)
        }
    }

    @Test fun serverAddressesAreNormalised() {
        assertEquals("https://nas.tail.ts.net:8450", ApiClient.normalizeBase(" nas.tail.ts.net:8450/ "))
        assertEquals("http://100.64.0.10:8000", ApiClient.normalizeBase("http://100.64.0.10:8000"))
        assertEquals(listOf("https://nas", "http://nas"), ApiClient.candidates("nas"))
        assertEquals(listOf("http://nas:8000"), ApiClient.candidates("http://nas:8000/"))
    }
}
