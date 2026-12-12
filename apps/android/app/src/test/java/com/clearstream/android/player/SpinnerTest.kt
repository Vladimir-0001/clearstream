package com.clearstream.android.player

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertSame
import org.junit.Test

/** Day 7: the spinner after a soundtrack change or "Skip ahead 1 minute" ends once the picture is back. */
class SpinnerTest {
    @Test fun aFrameOrAMovingPictureEndsAnyLoad() {
        // setAudio / skipDamage leave `loading` set; the old rule cleared it only for the first start (pressedAt).
        val switching = PlayerState(active = true, loading = true, audio = 1, note = "Your library stopped preparing the film at 0:41. Starting it again…")
        val shown = Spinner.shown(switching)
        assertFalse(shown.loading)
        assertEquals("the words have their own rule (encoderNote)", switching.note, shown.note)
        assertEquals(1, shown.audio)
        val playing = PlayerState(active = true, loading = false)
        assertSame("nothing to change: the same state", playing, Spinner.shown(playing))
    }
}
