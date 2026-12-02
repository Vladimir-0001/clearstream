package com.clearstream.android.ui

import org.junit.Assert.assertEquals
import org.junit.Test

/** Day 11 (docs/PLAY-NOW.md "Day 11: apps", item 3): the TV's controls come back where the viewer was. */
class Day11FocusTest {
    private val restorable = setOf(ControlsFocus.PLAY, ControlsFocus.SCRUBBER, "Audio", "Subtitles")

    @Test fun afterAnAudioChangeTheControlsComeBackOnAudio() {
        // Español picked at 0 s; the film reloads and plays; the controls fade at 9 s; Down at 14 s brings them back.
        assertEquals("not Play: the next Select would pause the film", "Audio",
            ControlsFocus.back(seek = false, left = "Audio", leftAt = 9_000, now = 14_000, restorable = restorable))
        assertEquals("Subtitles", ControlsFocus.back(false, "Subtitles", 9_000, 14_000, restorable))
        assertEquals("the scrubber", ControlsFocus.SCRUBBER, ControlsFocus.back(false, ControlsFocus.SCRUBBER, 9_000, 14_000, restorable))
    }

    @Test fun laterOrFromAnotherControlTheyComeBackOnPlayAsBefore() {
        assertEquals(ControlsFocus.PLAY, ControlsFocus.back(false, "Audio", 0, ControlsFocus.KEEP_MS + 1, restorable))
        assertEquals("Speed can't be put back on", ControlsFocus.PLAY, ControlsFocus.back(false, "Speed", 0, 1_000, restorable))
        assertEquals("the first time", ControlsFocus.PLAY, ControlsFocus.back(false, null, 0, 1_000, restorable))
        assertEquals("a D-pad skip with the controls hidden: the scrubber, as before", ControlsFocus.SCRUBBER,
            ControlsFocus.back(seek = true, left = "Audio", leftAt = 0, now = 1_000, restorable = restorable))
    }
}
