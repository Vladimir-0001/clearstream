package com.clearstream.android.shell

import android.view.KeyEvent
import com.clearstream.android.BuildConfig
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test
import java.io.File

/** Day 26 (README "Day 26: the TV app is the web TV app"): the Android TV entry is a WebView shell around SERVER/tv/. */
class TvShellTest {
    // ----- the address prompt

    @Test
    fun firstLaunchUsesOnlyTheBuildsSuggestionAndAChangeOffersTheOneInUse() {
        // #154: public TV builds and debug (lab) copies start empty; only the household release suggests the server
        val expected = if (BuildConfig.PUBLIC_TV || BuildConfig.DEBUG) "" else "http://192.168.1.12:8002"
        assertEquals(expected, ShellAddress.suggestion(""))
        assertEquals(expected, ShellAddress.SUGGESTION)
        assertEquals("https://nas.tail.ts.net", ShellAddress.suggestion("https://nas.tail.ts.net"))
    }

    @Test
    fun anAddressIsTypedTheWayTheSamsungLauncherTakesIt() {
        assertEquals("http://192.168.1.12:8002", ShellAddress.normalize("192.168.1.12:8002"))
        assertEquals("http://192.168.1.12:8002", ShellAddress.normalize("  http://192.168.1.12:8002/  "))
        assertEquals("the app's own /tv/ is the shell's to add", "http://192.168.1.12:8002", ShellAddress.normalize("192.168.1.12:8002/tv/"))
        assertEquals("http://192.168.1.12:8002", ShellAddress.normalize("192.168.1.12:8002/TV"))
        assertEquals("https://nas.tail.ts.net", ShellAddress.normalize("https://nas.tail.ts.net"))
        assertEquals("http://nas.local:8002/clearstream", ShellAddress.normalize("nas.local:8002/clearstream"))
        assertNull(ShellAddress.normalize(""))
        assertNull(ShellAddress.normalize("   "))
        assertNull("a space is a typo, not an address", ShellAddress.normalize("192.168.1.12 8002"))
        assertNull(ShellAddress.normalize("http://"))
        assertNull(ShellAddress.normalize("192.168.1.12:8002/?x=1"))
    }

    @Test
    fun anAddressIsKeptAsTheWebViewReportsUrlsSoItsPagesAreTheServers() {
        // Review of #146: "Nas.Local:8002" loaded, but the WebView's canonical URL never matched it, and the watchdog
        // blanked a working page as "isn't answering"
        assertEquals("http://nas.local:8002", ShellAddress.normalize("Nas.Local:8002"))
        assertEquals("http://192.168.1.12:8002", ShellAddress.normalize("HTTP://192.168.1.12:8002"))
        assertEquals("http://nas.local", ShellAddress.normalize("http://nas.local:80"))
        assertEquals("https://nas.tail.ts.net/x", ShellAddress.normalize("https://nas.tail.ts.net:443/x"))
        assertEquals("http://nas.local:8080", ShellAddress.normalize("nas.local:8080"))
        assertEquals("the path keeps its case", "http://h:1/Clearstream", ShellAddress.normalize("H:1/Clearstream"))
        assertTrue(ShellAddress.onServer("http://nas.local:8002/tv/?launcher=android", ShellAddress.normalize("Nas.Local:8002")!!))
        assertNull("userinfo is another origin", ShellAddress.normalize("http://192.168.1.12:8002@evil.test"))
    }

    @Test
    fun theShellOpensTheServersTvAppAsTheAndroidLauncher() {
        assertEquals("http://192.168.1.12:8002/tv/?launcher=android", ShellAddress.appUrl("http://192.168.1.12:8002"))
    }

    @Test
    fun onlyTheServersOwnPagesLoadAndMayCallTheBridge() {
        val s = "http://192.168.1.12:8002"
        assertTrue(ShellAddress.onServer("http://192.168.1.12:8002/tv/?launcher=android", s))
        assertTrue(ShellAddress.onServer("http://192.168.1.12:8002", s))
        assertFalse("another port that starts the same", ShellAddress.onServer("http://192.168.1.12:80021/tv/", s))
        assertFalse(ShellAddress.onServer("http://192.168.1.12:8002.evil.test/tv/", s))
        assertFalse(ShellAddress.onServer("https://example.com/", s))
        assertFalse(ShellAddress.onServer("about:blank", s))
        assertFalse(ShellAddress.onServer(null, s))
        assertFalse("no address yet: nothing is the server", ShellAddress.onServer("http://192.168.1.12:8002/tv/", ""))
    }

    @Test
    fun aServerThatDoesntAnswerGetsOnePlainLineWithNoAddress() {
        assertEquals("Static isn't answering. Check that your server is on, then retry.", ShellAddress.NOT_ANSWERING)
        assertEquals("Static stopped on this TV. Retry.", ShellAddress.STOPPED)
        // The family sees these over the player and Home: no address, no scheme, no port (bugfinder list #9).
        for (line in listOf(ShellAddress.NOT_ANSWERING, ShellAddress.STOPPED)) {
            assertFalse(line, Regex("""\d+\.\d+\.\d+\.\d+|:\d{2,5}\b|https?://|\.local\b|\.ts\.net""").containsMatchIn(line))
        }
    }

    @Test
    fun theServersDeviceListNamesTheShellAnAndroidTv() {
        val ua = ShellAddress.userAgent("Mozilla/5.0 (Linux; Android 11; HU55A6100F Build/RTT2.211108.001; wv) Chrome/157.0.8103.50", "0.1.0")
        assertTrue("the WebView's own agent stays first: sites see Chrome", ua.startsWith("Mozilla/5.0 (Linux; Android 11;"))
        // app/security.py client_name: "Android" plus "; TV)" is "Chrome on Android TV".
        assertTrue(ua.contains("Android") && ua.contains("; TV)"))
        assertTrue(ua.endsWith("ClearstreamTV/0.1.0 (Android; TV)"))
    }

    // ----- a load that shows, fails or hangs

    @Test
    fun theAddressIsRememberedOnlyOnceThePageShowed() {
        val l = ShellLoad(timeoutMs = 20_000)
        l.start(0)
        assertTrue("committed: remember the address", l.shown())
        assertFalse("onPageFinished after onPageCommitVisible remembers nothing again", l.shown())
        assertEquals(ShellLoad.State.SHOWN, l.state)
    }

    @Test
    fun aFailedLoadSaysSoOnceAndNeverShowsAfterwards() {
        val l = ShellLoad()
        l.start(0)
        assertTrue(l.failed())
        assertFalse("a second error for the same load is the same line", l.failed())
        assertFalse("the error page's onPageFinished doesn't remember a wrong address", l.shown())
    }

    @Test
    fun aMainFrameFailureAfterThePageShowedSaysSoToo() {
        val l = ShellLoad()
        l.start(0)
        l.shown()
        assertTrue("the server went away and the page reloaded", l.failed())
    }

    @Test
    fun aLoadThatHangsIsOverdueAfter20sAndOnlyWhileLoading() {
        val l = ShellLoad(timeoutMs = 20_000)
        assertFalse("nothing loading", l.overdue(99_999))
        l.start(1_000)
        assertFalse(l.overdue(20_999))
        assertTrue(l.overdue(21_000))
        l.shown()
        assertFalse("shown: never overdue", l.overdue(60_000))
        l.reset()
        assertFalse("the prompt is up (reset): a late error from the old page says nothing", l.failed())
    }

    // ----- the renderer ended for memory

    @Test
    fun aRendererEndedForMemoryReloadsThePageThreeTimesInTwoMinutesThenSaysSo() {
        val r = Revivals(max = 3, windowMs = 120_000)
        assertTrue(r.gone(0))
        assertTrue(r.gone(10_000))
        assertTrue(r.gone(20_000))
        assertFalse("a fourth in two minutes: stop and say so, not a reload loop", r.gone(30_000))
        assertTrue("the first one is two minutes old: a reload again", r.gone(120_000))
        r.clear()
        assertTrue(r.gone(121_000))
        assertTrue(r.gone(121_001))
        assertTrue(r.gone(121_002))
    }

    // ----- remote keys

    @Test
    fun backGoesToThePageFirstAsEscape() {
        val back = ShellKeys.forPage(KeyEvent.KEYCODE_BACK)
        assertEquals(ShellKeys.PageKey("Escape", 27), back)
        val js = ShellKeys.script(back!!, down = true, repeat = false)
        // Without tv-web on the page the script answers false, and the shell leaves itself.
        assertTrue(js.startsWith("(function(){if(!window.CS)return false;"))
        assertTrue(js.endsWith("return true})()"))
        assertTrue(js.contains("new KeyboardEvent(\"keydown\",{key:\"Escape\",code:\"Escape\",keyCode:27,which:27,repeat:false,"))
        assertTrue("tv-web listens on document", js.contains("bubbles:true"))
        val up = ShellKeys.script(back, down = false, repeat = false)
        assertTrue("its release too: tv-web's held-key gate needs it", up.contains("new KeyboardEvent(\"keyup\""))
        assertTrue("a held Back says so, and acts once", ShellKeys.script(back, down = true, repeat = true).contains("repeat:true"))
    }

    @Test
    fun dpadOkAndDigitsStayTheWebViewsOwnKeyEvents() {
        for (code in listOf(KeyEvent.KEYCODE_DPAD_UP, KeyEvent.KEYCODE_DPAD_DOWN, KeyEvent.KEYCODE_DPAD_LEFT, KeyEvent.KEYCODE_DPAD_RIGHT,
            KeyEvent.KEYCODE_DPAD_CENTER, KeyEvent.KEYCODE_ENTER, KeyEvent.KEYCODE_0, KeyEvent.KEYCODE_9, KeyEvent.KEYCODE_DEL,
            KeyEvent.KEYCODE_VOLUME_UP, KeyEvent.KEYCODE_HOME)) {
            assertNull("key $code", ShellKeys.forPage(code))
        }
    }

    /** Android key → the action tv-web must take (apps/tv-web/www/js/core.js KEY_CODES / KEY_NAMES). */
    private val media = mapOf(
        KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE to "playpause", KeyEvent.KEYCODE_MEDIA_PLAY to "play", KeyEvent.KEYCODE_MEDIA_PAUSE to "pause",
        KeyEvent.KEYCODE_MEDIA_STOP to "stop", KeyEvent.KEYCODE_MEDIA_FAST_FORWARD to "ff", KeyEvent.KEYCODE_MEDIA_REWIND to "rw",
        KeyEvent.KEYCODE_MEDIA_SKIP_FORWARD to "ff", KeyEvent.KEYCODE_MEDIA_SKIP_BACKWARD to "rw",
        KeyEvent.KEYCODE_MEDIA_NEXT to "next", KeyEvent.KEYCODE_MEDIA_PREVIOUS to "prev",
        KeyEvent.KEYCODE_CHANNEL_UP to "pageup", KeyEvent.KEYCODE_CHANNEL_DOWN to "pagedown", KeyEvent.KEYCODE_INFO to "info",
        KeyEvent.KEYCODE_PROG_RED to "red", KeyEvent.KEYCODE_PROG_BLUE to "blue", KeyEvent.KEYCODE_BACK to "back",
    )

    @Test
    fun everyMediaKeyIsForwardedAsAKeyTvWebHandles() {
        val codes = mapOf(179 to "playpause", 415 to "play", 19 to "pause", 413 to "stop", 417 to "ff", 412 to "rw", 176 to "next",
            177 to "prev", 33 to "pageup", 34 to "pagedown", 457 to "info", 403 to "red", 406 to "blue", 27 to "back")
        for ((android, action) in media) {
            val k = assertNotNullAndGet(ShellKeys.forPage(android), "android key $android")
            assertEquals("android key $android", action, codes[k.code])
        }
    }

    /** The same mapping read from tv-web's own table, so a change on either side fails here (skipped where tv-web isn't checked out). */
    @Test
    fun theMediaKeysMatchTvWebsKeyTable() {
        val core = File("../../tv-web/www/js/core.js")
        assumeTrue("apps/tv-web is beside apps/android", core.isFile)
        val text = core.readText()
        val table = Regex("const KEY_CODES = \\{(.*?)\\};", RegexOption.DOT_MATCHES_ALL).find(text)!!.groupValues[1]
        val codes = Regex("(\\d+): \"(\\w+)\"").findAll(table).associate { it.groupValues[1].toInt() to it.groupValues[2] }
        val names = Regex("const KEY_NAMES = \\{(.*?)\\};", RegexOption.DOT_MATCHES_ALL).find(text)!!.groupValues[1]
        val byName = Regex("(\\w+): \"(\\w+)\"").findAll(names).associate { it.groupValues[1] to it.groupValues[2] }
        for ((android, action) in media) {
            val k = ShellKeys.forPage(android)!!
            assertEquals("tv-web KEY_CODES[${k.code}] for android key $android", action, codes[k.code])
            byName[k.key]?.let { assertEquals("tv-web KEY_NAMES.${k.key}", action, it) }
        }
    }

    private fun <T> assertNotNullAndGet(v: T?, what: String): T {
        assertNotNull(what, v)
        return v!!
    }

    // ----- the TV's launcher opens the shell; the phone's stays native

    @Test
    fun theTvLauncherOpensTheShellAndThePhoneLauncherTheNativeApp() {
        val manifest = File("src/main/AndroidManifest.xml").readText()
        val activities = Regex("<activity(.*?)</activity>", RegexOption.DOT_MATCHES_ALL).findAll(manifest).map { it.groupValues[1] }.toList()
        val shell = activities.single { it.contains("android:name=\".shell.TvShellActivity\"") }
        val native = activities.single { it.contains("android:name=\".MainActivity\"") }
        assertTrue(shell.contains("android.intent.category.LEANBACK_LAUNCHER"))
        assertFalse(shell.contains("android.intent.category.LAUNCHER\""))
        assertTrue(native.contains("android.intent.category.LAUNCHER\""))
        assertFalse("the native app is no longer the TV's", native.contains("LEANBACK_LAUNCHER"))
        assertTrue("a keyboard or an HDMI mode change never reloads the page mid-film", shell.contains("keyboard|keyboardHidden|navigation|uiMode"))
    }

}
