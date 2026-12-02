package com.clearstream.android.ui

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** D9-1 (docs/PLAY-NOW.md "Day 9: Android fixes"): an open menu keeps the controls up while the film plays. */
class ControlsHideTest {
    @Test fun anOpenMenuKeepsTheControlsUpFor25sFromTheLastTouch() {
        assertEquals("playing, no menu: 3 s, as before", 3_000L, ControlsHide.after(playing = true, menuOpen = false, scrubbing = false))
        assertEquals("playing, a menu open: up to 25 s (the web player's rule)", 25_000L,
            ControlsHide.after(playing = true, menuOpen = true, scrubbing = false))
        assertNull("paused: they stay", ControlsHide.after(playing = false, menuOpen = false, scrubbing = false))
        assertNull("paused with a menu open: until it closes", ControlsHide.after(playing = false, menuOpen = true, scrubbing = false))
        assertNull("the scrubber held: they stay", ControlsHide.after(playing = true, menuOpen = true, scrubbing = true))
    }
}
