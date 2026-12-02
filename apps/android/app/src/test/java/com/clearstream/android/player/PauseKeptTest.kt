package com.clearstream.android.player

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** U6-1 (day 6): a reload keeps the viewer's pause; only a new viewing or the viewer's own "go on" plays by itself. */
class PauseKeptTest {
    @Test fun aReloadKeepsAPauseAndANewViewingPlays() {
        assertFalse("paused, the server restarts: still paused", PauseKept.playWhenReady(fresh = false, current = false))
        assertTrue("playing, a reconnect: plays on", PauseKept.playWhenReady(fresh = false, current = true))
        assertTrue("a new film after a paused one plays", PauseKept.playWhenReady(fresh = true, current = false))
    }

    @Test fun readyAndPausedSaysSoInsteadOfItsLoadingWords() {
        assertEquals("Ready. Paused at 3:17.", PauseKept.readyNote("Reconnecting…", 197.93))
        assertEquals("Ready. Paused at 0:41.", PauseKept.readyNote(EncoderStop.words(41.0), 41.0))
        assertNull("nothing was said: nothing to say", PauseKept.readyNote(null, 197.93))
    }
}
