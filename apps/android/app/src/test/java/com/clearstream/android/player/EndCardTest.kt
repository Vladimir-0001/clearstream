package com.clearstream.android.player

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class EndCardTest {
    @Test fun unattendedPlaybackStopsAtAnHourOrTheExistingEpisodeLimit() {
        assertFalse(EndCard.confirmNext(3_599_999L, 2))
        assertTrue(EndCard.confirmNext(3_600_000L, 0))
        assertTrue(EndCard.confirmNext(1L, 3))
        assertEquals("Still watching?", EndCard.heading(PlayerState(confirmNext = true)))
        assertEquals("End of this film", EndCard.heading(PlayerState()))
    }
}
