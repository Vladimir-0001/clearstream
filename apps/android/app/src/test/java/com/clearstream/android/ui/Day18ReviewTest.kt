package com.clearstream.android.ui

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * Day 18 review fixes, TV and apps team (docs/PLAY-NOW.md "Day 18 review fixes: apps"), item 2: before a load's first
 * frame, ten quiet seconds said "Nothing is arriving from your library. Waiting for the connection…", where a transcode
 * warming up or a torrent opening (the link fine) looks the same to the app. [WaitWatch] `starting`.
 */
class Day18ReviewTest {
    private val ui = "src/main/java/com/clearstream/android/ui"

    /** One sample a second for [seconds], nothing arriving (a few kB of the app's own asks), the buffered end still. */
    private fun quietWait(seconds: Int, handover: Boolean, starting: Boolean): List<String?> {
        val watch = WaitWatch()
        return (0..seconds).map { s -> watch.sample(1_000_000L + s * 1000L, 5_000_000L + s * 2_000L, 0, handover, starting) }
    }

    @Test fun aQuietStartNeverClaimsTheConnection() {
        val said = quietWait(15, handover = false, starting = true)
        assertTrue("nothing before 10 s", said.take(10).all { it == null })
        assertEquals(WaitWatch.STARTING, said[12])
        assertNotEquals("before the review fix: the web's lost-connection words", WaitWatch.QUIET, said[12])
        assertTrue(said.none { it?.contains("connection") == true })
    }

    @Test fun midFilmAQuietNasStillSaysNothingIsArriving() {
        // The picture played, then stopped (buffering): the day-18 words, as the web's.
        assertEquals(WaitWatch.QUIET, quietWait(12, handover = false, starting = false)[11])
    }

    @Test fun aHandOverKeepsItsWordsStartingOrNot() {
        // QA's frozen NAS at an Up next hand-over (the new episode is loading): not a bare spinner.
        assertEquals(WaitWatch.NEXT_QUIET, quietWait(12, handover = true, starting = true)[11])
        assertTrue(!WaitWatch.NEXT_QUIET.contains("connection"))
    }

    @Test fun bytesArrivingWhileStartingSayNothing() {
        val watch = WaitWatch()
        var said: String? = "x"
        for (s in 0..15) said = watch.sample(s * 1000L, s * 200_000L, 0, false, true)
        assertNull("a slow start with bytes arriving: the spinner alone", said)
    }

    @Test fun playerScreenSaysWhetherTheLoadHasItsFirstFrame() {
        val src = File("$ui/PlayerScreen.kt").readText()
        assertTrue(src.contains("controller.player.bufferedPosition, handover, starting = state.loading)"))
    }
}
