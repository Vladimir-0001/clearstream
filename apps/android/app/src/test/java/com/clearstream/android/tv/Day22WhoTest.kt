package com.clearstream.android.tv

import com.clearstream.android.api.ApiClient
import com.clearstream.android.api.ApiException
import com.clearstream.android.api.DeviceSession
import com.clearstream.android.api.MemoryCookieStore
import com.clearstream.android.api.TvPerson
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Before
import org.junit.Test

/**
 * Day 22 (docs/PLAY-NOW.md "Day 22: Who's watching? on Android TV and Roku"): Who's watching? on Android TV, the TV web
 * app's rules (apps/tv-web/tests/whos20.test.js "the core rules") and the calls it makes.
 */
class Day22WhoTest {
    private val t0 = 1_800_000_000_000L
    private val min = 60_000L

    @Test fun asksAfterThirtyMinutesUnusedOrAClockThatWentBack() {
        assertTrue("nobody chosen", Who.idle(null, t0))
        assertFalse("29 minutes keeps the person", Who.idle(Who.Kept("ana", t0), t0 + 29 * min))
        assertTrue("30 minutes asks", Who.idle(Who.Kept("ana", t0), t0 + 30 * min))
        assertTrue("a clock that went back more than a minute", Who.idle(Who.Kept("ana", t0), t0 - 2 * min))
        assertFalse(Who.idle(Who.Kept("ana", t0), t0 - 30_000))
        assertTrue(Who.stillHere(Who.Kept("ana", t0), "ana", t0 + 5 * min))
        assertFalse("another account signed in", Who.stillHere(Who.Kept("ana", t0), "sam", t0 + 5 * min))
        assertFalse(Who.stillHere(Who.Kept("ana", t0), null, t0))
    }

    @Test fun tilesInLinkOrderTheLastPersonFocused() {
        val people = listOf(TvPerson(4, "ana", false), TvPerson(9, "sam", true))
        assertEquals(Who.Tiles(listOf(Who.Tile(4, "ana", false), Who.Tile(9, "sam", true)), 0), Who.tiles(people, "sam", "ana"))
        assertEquals("else the one signed in now", 1, Who.tiles(people, "sam", null).focus)
        assertEquals("a last person gone: the one signed in now", 1, Who.tiles(people, "sam", "kim").focus)
        // A password sign-in never joins the jar: it is offered as itself, last, and has the focus.
        val pw = Who.tiles(listOf(TvPerson(4, "ana", false)), "dad", null)
        assertEquals(listOf(Who.Tile(4, "ana", false), Who.Tile(null, "dad", true)), pw.tiles)
        assertEquals(1, pw.focus)
        assertEquals("nobody: no tiles (the sign-in form's case)", emptyList<Who.Tile>(), Who.tiles(null, null, "ana").tiles)
        assertEquals("an older server without the list offers whoever is signed in", listOf(Who.Tile(null, "ana", true)),
            Who.tiles(null, "ana", "ana").tiles)
        assertEquals("unnamed entries are left out", 1, Who.tiles(listOf(TvPerson(1, ""), TvPerson(2, "kim")), null, null).tiles.size)
    }

    @Test fun namesAsTheTvShowsThem() {
        assertEquals("Sbx member", Who.personName("sbx-member"))
        assertEquals("Quill", Who.personName("quill"))
        assertEquals("A", Who.initialOf("ana"))
        assertEquals("É", Who.initialOf("élodie"))
        assertEquals("K", Who.initialOf("__kim"))
        assertEquals("?", Who.initialOf(""))
        assertEquals("Ana isn’t on this TV any more.", Who.goneWords("ana"))
        assertEquals("Takes Sbx member off this TV", Who.signOutWords("sbx-member"))
        assertEquals("Takes you off this TV", Who.signOutWords(""))
    }

    @Test fun useIsWrittenOnlyOnceSomebodyWasChosenAndAtMostEveryFifteenSeconds() {
        var kept: Who.Kept? = null
        var writes = 0
        val memory = WhoMemory({ kept }, { kept = it; writes++ })
        memory.touch("ana", t0)
        assertNull("a key before anybody was chosen chooses nobody", kept)
        memory.chose("ana", t0)
        memory.touch("ana", t0 + 10_000)
        assertEquals(t0, kept!!.at)
        memory.touch("ana", t0 + 16_000)
        assertEquals(t0 + 16_000, kept!!.at)
        assertEquals(2, writes)
        memory.chose(null, t0)
        assertNull("signed out: nobody", kept)
    }

    @Test fun theWakingKeyIsEatenWholeHeldOrNot() {
        val ok = 23
        val wake = WakeKey()
        wake.woke(ok) // OK's KeyDown woke the TV (Who's watching? goes up)
        assertTrue("its repeats", wake.eats(ok, keyDown = true, repeat = 1))
        assertTrue(wake.eats(ok, keyDown = true, repeat = 2))
        assertFalse("another key is the person's", wake.eats(20, keyDown = true, repeat = 0))
        assertTrue("its release doesn't pick the focused tile", wake.eats(ok, keyDown = false, repeat = 0))
        assertFalse("the next OK is the person's own", wake.eats(ok, keyDown = true, repeat = 0))
        assertFalse(wake.eats(ok, keyDown = false, repeat = 0))
        // A held arrow woke it: the repeats don't run along the tiles.
        wake.woke(22)
        assertTrue(wake.eats(22, keyDown = true, repeat = 5))
        assertTrue(wake.eats(22, keyDown = false, repeat = 0))
        assertFalse(wake.eats(22, keyDown = true, repeat = 1))
    }

    @Test fun thePasswordSignsInAgainOnlyAsItsOwnAccount() {
        assertTrue(Who.samePerson("Dad", "dad"))
        assertFalse("the TV is watching as someone else", Who.samePerson("dad", "ana"))
        assertTrue("saved before day 22", Who.samePerson(null, "dad"))
    }

    private fun answers(vararg a: DeviceLink.Answer): suspend () -> DeviceLink.Answer {
        val left = ArrayDeque(a.toList())
        return { left.removeFirst() }
    }

    @Test fun pollWaitsForThePhoneAndSaysTheBusyDisk() = runBlocking {
        var clock = 0L
        val busy = mutableListOf<Boolean>()
        val session = DeviceSession(true, "ana", "c")
        val r = DeviceLink.poll(answers(DeviceLink.Answer(428), DeviceLink.Answer(503, reason = "disk"), DeviceLink.Answer(429),
            DeviceLink.Answer(200, session)), 3, 600, { false }, { busy += it }, { clock }, { clock += it })
        assertEquals(DeviceLink.Result.Ok(session), r)
        assertEquals(listOf(false, true, false), busy)
        assertEquals(9_000L, clock)
        assertEquals(DeviceLink.Result.Denied, DeviceLink.poll(answers(DeviceLink.Answer(403)), 3, 600, { false }, now = { 0 }, wait = {}))
        assertEquals(DeviceLink.Result.Expired, DeviceLink.poll(answers(DeviceLink.Answer(410)), 3, 600, { false }, now = { 0 }, wait = {}))
        clock = 0
        assertEquals("the code's ten minutes run out", DeviceLink.Result.Expired,
            DeviceLink.poll({ DeviceLink.Answer(428) }, 3, 6, { false }, now = { clock }, wait = { clock += it }))
        assertEquals(DeviceLink.Result.Cancelled, DeviceLink.poll({ DeviceLink.Answer(428) }, 3, 600, { true }, now = { 0 }, wait = {}))
    }
}

/** Day 22: the calls Who's watching? makes, against a stand-in server. */
class Day22WhoApiTest {
    private lateinit var server: MockWebServer
    private lateinit var api: ApiClient
    private var reauths = 0

    @Before fun setUp() {
        server = MockWebServer()
        server.start()
        api = ApiClient(server.url("/").toString(), MemoryCookieStore())
        api.reauthenticate = { reauths++; true }
    }

    @After fun tearDown() = server.shutdown()

    private fun json(body: String, code: Int = 200) =
        MockResponse().setResponseCode(code).setHeader("Content-Type", "application/json").setBody(body)

    @Test fun theListAndTheSwitchKeepTheJarAndNeverSignInWithAPassword() = runBlocking {
        server.enqueue(json("""{"people":[{"id":4,"name":"ana","current":false},{"id":9,"name":"sam","current":true}]}""")
            .addHeader("Set-Cookie", "cs_tv=tokA.tokS; Path=/api/auth/tv; HttpOnly; Max-Age=15552000"))
        server.enqueue(json("""{"authenticated":true,"username":"ana","csrf_token":"c-ana","admin":false}""")
            .addHeader("Set-Cookie", "cs_session=tokA; Path=/; HttpOnly; Max-Age=7776000"))
        server.enqueue(json("[]"))
        server.enqueue(json("""{"detail":"That person isn't on this TV any more."}""", 404))
        assertEquals(listOf(TvPerson(4, "ana", false), TvPerson(9, "sam", true)), api.tvPeople())
        assertEquals("ana", api.tvSwitch(4).username)
        assertEquals("c-ana", api.csrf)
        api.continueWatching()
        try { api.tvSwitch(7); fail("404") } catch (e: ApiException) { assertEquals(404, e.status) }
        assertEquals("a gone person is never the password's account", 0, reauths)
        assertEquals("/api/auth/tv/people", server.takeRequest().path)
        val sw = server.takeRequest()
        assertEquals("/api/auth/tv/switch", sw.path)
        assertEquals("""{"id":4}""", sw.body.readUtf8())
        assertEquals("the jar goes only to /api/auth/tv", "cs_tv=tokA.tokS", sw.getHeader("Cookie"))
        assertEquals("cs_session=tokA", server.takeRequest().getHeader("Cookie"))
    }

    @Test fun signOutTakesOnlyThisPersonOffTheTv() = runBlocking {
        server.enqueue(json("""{"people":[]}""").addHeader("Set-Cookie", "cs_tv=tokA.tokS; Path=/api/auth/tv; HttpOnly; Max-Age=15552000")
            .addHeader("Set-Cookie", "cs_session=tokS; Path=/; HttpOnly; Max-Age=7776000"))
        server.enqueue(MockResponse().setResponseCode(204))
        server.enqueue(json("""{"people":[{"id":4,"name":"ana"}]}"""))
        api.tvPeople()
        api.logoutPerson()
        api.tvPeople()
        server.takeRequest()
        assertEquals("/api/auth/logout", server.takeRequest().path)
        assertEquals("the jar stays, the session cookie goes", "cs_tv=tokA.tokS", server.takeRequest().getHeader("Cookie"))
    }

    @Test fun aCodeSignInPollsAndTakesTheSessionCookie() = runBlocking {
        server.enqueue(json("""{"device_code":"dc","user_code":"K7Q-4M2","verification_uri":"https://nas/#link","verification_uri_complete":"https://nas/#link?code=K7Q-4M2","interval":3,"expires_in":600}"""))
        server.enqueue(json("""{"detail":"Waiting","status":"pending"}""", 428))
        server.enqueue(json("""{"detail":"Your NAS is busy","reason":"disk"}""", 503).addHeader("Retry-After", "2"))
        server.enqueue(json("""{"authenticated":true,"username":"kim","csrf_token":"c-kim","admin":false,"expires_at":1.0}""")
            .addHeader("Set-Cookie", "cs_session=tokK; Path=/; HttpOnly; Max-Age=7776000"))
        server.enqueue(json("[]"))
        val d = api.deviceStart("Clearstream TV (Android TV)")
        assertEquals("K7Q-4M2", d.userCode)
        assertEquals(DeviceLink.Answer(428), api.devicePoll(d.deviceCode))
        assertEquals(DeviceLink.Answer(503, reason = "disk"), api.devicePoll(d.deviceCode))
        assertEquals("kim", api.devicePoll(d.deviceCode).session?.username)
        assertEquals("c-kim", api.csrf)
        api.continueWatching()
        assertEquals(0, reauths)
        assertEquals("""{"client":"Clearstream TV (Android TV)"}""", server.takeRequest().body.readUtf8())
        assertEquals("""{"device_code":"dc"}""", server.takeRequest().body.readUtf8())
        server.takeRequest(); server.takeRequest()
        assertEquals("cs_session=tokK", server.takeRequest().getHeader("Cookie"))
    }
}
