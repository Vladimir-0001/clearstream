package com.clearstream.android.shell

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * PT-89 (pentest cycle 33, docs/SECURITY.md "PT-89: the TV shell's bridge answers the TV page only"): the bridge is
 * reachable from every frame of the page shown, and each method only checked that the page was on the server. The main
 * site at SERVER/ frames a YouTube trailer, so the bridge answered code running in that frame. Now it answers only the
 * TV page, SERVER/tv/, whose CSP frames nothing.
 */
class Pt89BridgeTest {
    private val server = "http://192.168.1.12:8002"

    @Test
    fun theTvPageMayCallTheBridge() {
        assertTrue(ShellAddress.onTvPage(ShellAddress.appUrl(server), server))
        assertTrue(ShellAddress.onTvPage(ShellAddress.appUrl(server, 42L), server))
        assertTrue(ShellAddress.onTvPage("$server/tv", server))
        assertTrue(ShellAddress.onTvPage("$server/tv/#/title/1", server))
        assertTrue(ShellAddress.onTvPage("$server/tv?launcher=android", server))
    }

    @Test
    fun theMainSiteAndItsTrailerPagesMayNot() {
        for (url in listOf(server, "$server/", "$server/?title=tt0133093", "$server/#/title/1", "$server/api/media",
            "$server/tvx", "$server/tv.html", "$server/other/tv/", "$server/tv/../", "$server/tv/%2e%2e/",
            "$server/tv/..\\", "https://www.youtube-nocookie.com/tv/", "http://192.168.1.12:80020/tv/", null)) {
            assertFalse(url.toString(), ShellAddress.onTvPage(url, server))
        }
        assertFalse("no server chosen yet", ShellAddress.onTvPage("$server/tv/", ""))
    }

    @Test
    fun everyBridgeMethodChecksTheTvPage() {
        val source = File("src/main/java/com/clearstream/android/shell/TvShellActivity.kt").readText()
        val bridge = source.substringAfter("private inner class Bridge").substringBefore("\n    }\n")
        val methods = Regex("""@JavascriptInterface\s+fun (\w+)""").findAll(bridge).map { it.groupValues[1] }.toList()
        assertTrue(methods.toString(), methods.containsAll(listOf("exit", "planeCaps", "planeLoad", "changeServer")))
        val bodies = bridge.split("@JavascriptInterface").drop(1)
        assertEquals(methods.size, bodies.size)
        for ((name, body) in methods.zip(bodies)) {
            val gated = body.contains("onPage {") || body.contains("ShellAddress.onTvPage(")
            assertTrue("$name answers without checking the TV page", gated)
            val firstCheck = Regex("""ShellAddress\.(onServer|onTvPage)\((web\?\.url|page|pageUrl),""").find(body)
            if (firstCheck != null) assertEquals("$name checks the page with onServer", "onTvPage", firstCheck.groupValues[1])
        }
        assertTrue("onPage gates on the TV page", Regex("""fun onPage\(run: \(\) -> Unit\) \{\s+main\.post \{ if \(ShellAddress\.onTvPage\(web\?\.url, server\)\)""").containsMatchIn(bridge))
        assertTrue("planeCaps answers off the main thread: it reads the volatile page address", source.contains("@Volatile private var pageUrl"))
    }
}
