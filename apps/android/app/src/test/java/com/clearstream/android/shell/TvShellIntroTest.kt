package com.clearstream.android.shell

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * Day 40 (README "Day 40: the Static intro on Android TV"): the TV shell draws the native Static intro over the loading
 * page on a cold launch only, and anything that matters more ends it at once.
 */
class TvShellIntroTest {
    private val server = "http://192.168.1.12:8002"
    private val main = ShellIntro.ACTION_MAIN

    @Test
    fun aColdLaunchFromTheLauncherPlaysIt() {
        assertTrue(ShellIntro.wanted(firstCreate = true, action = main, hasData = false, server = server, animatorScale = 1f))
        assertTrue(ShellIntro.wanted(true, main, false, server, 0.5f))
    }

    @Test
    fun warmReturnsLinksThePromptAndReducedMotionDoNot() {
        assertFalse("a restored activity is not a cold launch", ShellIntro.wanted(false, main, false, server, 1f))
        assertFalse("a home-row link plays its film", ShellIntro.wanted(true, "android.intent.action.VIEW", true, server, 1f))
        assertFalse("any link", ShellIntro.wanted(true, main, true, server, 1f))
        assertFalse("no intent action", ShellIntro.wanted(true, null, false, server, 1f))
        assertFalse("the address prompt shows first", ShellIntro.wanted(true, main, false, "", 1f))
        assertFalse("Remove animations", ShellIntro.wanted(true, main, false, server, 0f))
    }

    private val source = File("src/main/java/com/clearstream/android/shell/TvShellActivity.kt").readText()

    private fun body(signature: String): String {
        val start = source.indexOf(signature)
        assertTrue("$signature is in TvShellActivity", start >= 0)
        return source.substring(start, source.indexOf("\n    }\n", start).takeIf { it > 0 } ?: source.length)
    }

    @Test
    fun theIntroIsTheSharedStaticIntroAddedAfterThePageStartsLoading() {
        val create = body("override fun onCreate(")
        assertTrue(create.contains("StaticIntro(this)"))
        assertTrue("the page load starts first", create.indexOf("open(saved)") in 0 until create.indexOf("StaticIntro(this)"))
        assertTrue(create.contains("ShellIntro.wanted(savedInstanceState == null"))
        assertTrue(create.contains("ANIMATOR_DURATION_SCALE"))
    }

    @Test
    fun keysTouchesLinksErrorsThePromptFilmsAndLeavingEndIt() {
        for (signature in listOf(
            "override fun dispatchKeyEvent(", // every remote key, Back too
            "override fun onUserInteraction(", // touch
            "override fun onNewIntent(", // a home-row link while open
            "private fun fail(", "private fun showFailure(", "private fun showPrompt(",
            "override fun onRenderProcessGone(",
            "override fun onShowCustomView(", "fun planeLoad(", // playback is never hidden
            "override fun onStop(", "override fun onDestroy(",
        )) {
            assertTrue("$signature ends the intro", body(signature).contains("endIntro()"))
        }
        val key = body("override fun dispatchKeyEvent(")
        assertEquals("the key still reaches the page", 1, Regex("endIntro\\(\\)").findAll(key).count())
        assertTrue(key.indexOf("endIntro()") < key.indexOf("val w = web"))
    }

    @Test
    fun theTvPageIsToldOnlyOnTheTvRoute() {
        val bridge = body("private inner class Bridge")
        assertTrue(Regex("""@JavascriptInterface\s+fun drawsIntro\(\): Boolean = ShellAddress\.onTvPage\(pageUrl, server\)""")
            .containsMatchIn(source))
        assertTrue(bridge.isNotEmpty())
        assertTrue(ShellAddress.onTvPage(ShellAddress.appUrl(server), server))
        assertFalse(ShellAddress.onTvPage("$server/", server))
    }

    @Test
    fun theTvSplashIsTheIntrosBlackWithNoIcon() {
        val manifest = File("src/main/AndroidManifest.xml").readText()
        val tv = manifest.substringAfter("android:name=\".shell.TvShellActivity\"").substringBefore(">")
        assertTrue(tv.contains("android:theme=\"@style/Theme.Clearstream.TvShell\""))
        val v31 = File("src/main/res/values-v31/themes.xml").readText()
        assertTrue(v31.contains("<item name=\"android:windowSplashScreenAnimatedIcon\">@android:color/transparent</item>"))
        assertTrue(v31.contains("<item name=\"android:windowSplashScreenBackground\">@color/intro_ink</item>"))
        assertTrue(File("src/main/res/values/themes.xml").readText().contains("<color name=\"intro_ink\">#060609</color>"))
        val drawn = File("src/main/java/com/clearstream/android/StaticIntro.kt").readText()
        assertTrue("StaticIntro paints the same black", drawn.contains("drawColor(0xff060609"))
    }
}
