package com.clearstream.android.player

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** Day 11 (docs/PLAY-NOW.md "Day 11: apps", item 1): Replay is the film's 0:00, the web player's day-10 rule. */
class Day11ReplayTest {
    @Test fun playAtTheEndReplaysAndPlays() {
        // ExoPlayer keeps playWhenReady true at its end. Day 10 seeked to 0:00 and flipped it: paused at 0:00.
        assertEquals("at the end: from the film's 0:00, playing",
            Replay.Press(fromStart = true, play = true), Replay.press(ended = true, playWhenReady = true))
        assertEquals("elsewhere Play and Pause toggle, as before",
            Replay.Press(fromStart = false, play = false), Replay.press(ended = false, playWhenReady = true))
        assertEquals(Replay.Press(fromStart = false, play = true), Replay.press(ended = false, playWhenReady = false))
    }

    @Test fun aRealEndIsWithinTenSecondsOrTwoPercentOfTheFilmsEnd() {
        assertTrue(Replay.realEnd(1291.0, 1300.0))
        assertTrue("26 s is 2 % of 21:40", Replay.realEnd(1275.0, 1300.0))
        assertFalse("the stream stopped earlier: no Replay", Replay.realEnd(1270.0, 1300.0))
        assertTrue("10 s for a short one", Replay.realEnd(171.0, 180.0))
        assertFalse(Replay.realEnd(160.0, 180.0))
        assertFalse("no length known", Replay.realEnd(10.0, 0.0))
    }
}
