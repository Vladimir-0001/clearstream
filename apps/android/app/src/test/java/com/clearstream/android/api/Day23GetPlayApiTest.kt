package com.clearstream.android.api

import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test

/**
 * Day 23 (docs/PLAY-NOW.md "Day 23: Get & play on Android"): the web's Get & play routes as the app sends them. The
 * device run found the add refused with 422: kotlinx-serialization leaves a property's default out of the body, so a
 * default `attest_rights = true` was never sent, and the server's own default (false) refused the add.
 */
class Day23GetPlayApiTest {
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

    @Test fun theAddAttestsTheRightsAndSendsTheMagnetOnlyWithoutATorrentLink() = runBlocking {
        server.enqueue(json("""{"ok":true,"info_hash":"ABCDEF0123456789ABCDEF0123456789ABCDEF01","name":"n","joined":false}""", 201))
        server.enqueue(json("""{"ok":true,"info_hash":"abcdef0123456789abcdef0123456789abcdef01","joined":true}""", 201))
        val got = api.fromResult(Release(title = "A.1998.1080p", provider = "bitmagnet", magnetUrl = "magnet:?xt=urn:btih:abc"))
        assertEquals("ABCDEF0123456789ABCDEF0123456789ABCDEF01", got.infoHash)
        val add = server.takeRequest()
        assertEquals("/api/torrents/from-result", add.path)
        val body = add.body.readUtf8()
        assertTrue(body, body.contains("\"attest_rights\":true"))
        assertTrue(body, body.contains("\"magnet_url\":\"magnet:?xt=urn:btih:abc\""))
        assertTrue(api.fromResult(Release(title = "B", provider = "p", torrentUrl = "https://x/b.torrent", magnetUrl = "magnet:?b")).joined)
        val second = server.takeRequest().body.readUtf8()
        assertTrue("a .torrent link goes alone, as the web sends it: $second", second.contains("\"torrent_url\":\"https://x/b.torrent\"") && !second.contains("magnet"))
    }

    @Test fun theLookupAndTheWaitAskAsTheWebDoes() = runBlocking {
        server.enqueue(json("""{"choices":[],"complete":true,"sources":1}"""))
        server.enqueue(json("""{"local":[],"downloads":[],"version":"v1"}"""))
        server.enqueue(json("""{"local":[],"downloads":[],"version":"v2"}"""))
        api.releases("series", "tt1", 2, 5, 0.5)
        assertEquals("/api/entertainment/releases/series/tt1?season=2&episode=5&wait=0.5&play=true", server.takeRequest().path)
        api.availability("movie", "tt2")
        assertEquals("/api/entertainment/availability/movie/tt2?", server.takeRequest().path)
        assertEquals("v2", api.availability("movie", "tt2", linkedSetOf("a".repeat(40)), 1.1, "v1").version)
        // Owner bug, 25 December: a press's wait without `plan=true` armed no race, so a dead copy was never replaced.
        assertEquals("/api/entertainment/availability/movie/tt2?hashes=${"a".repeat(40)}&wait=1.1&since=v1&plan=true", server.takeRequest().path)
    }

    @Test fun readyAheadAttestsTooWhenTurnedOn() = runBlocking {
        server.enqueue(MockResponse().setResponseCode(200).setBody("{}"))
        api.setReadyAhead(true)
        val put = server.takeRequest()
        assertEquals("PUT", put.method)
        assertEquals("""{"enabled":true,"attest_rights":true}""", put.body.readUtf8())
    }

    @Test fun theLookupReadsTheServersOrderAndWhatOnlyTheChooserOffers() = runBlocking {
        // The client's own decoder: play_rank as a number, null, or (an older server) absent; manual_only alike (#760).
        server.enqueue(json("""{"choices":[{"tier":"1080p","recommended":true,"release":{"title":"a","torrent_url":"x","play_rank":0,
            "manual_only":null},"alternates":[{"title":"b","torrent_url":"x","play_rank":null,"manual_only":"Polish audio"},
            {"title":"c","torrent_url":"x"}]}],"sources":1,"complete":true}"""))
        val c = api.releases("movie", "tt1", null, null, 0.0).choices.single()
        assertEquals(listOf(0, null, null), (listOf(c.release) + c.alternates).map { it.playRank })
        assertEquals(listOf(null, "Polish audio", null), (listOf(c.release) + c.alternates).map { it.manualOnly })
    }
}
