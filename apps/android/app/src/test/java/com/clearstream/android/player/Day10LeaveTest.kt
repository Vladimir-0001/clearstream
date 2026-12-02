package com.clearstream.android.player

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** Day 10 (docs/PLAY-NOW.md "Day 10: apps"): leaving the app with the film paused parks its session. */
class Day10LeaveTest {
    @Test fun onlyAPausedNativeVodSessionIsParkedAndOnceALeave() {
        assertTrue(Leave.parks(Mode.VOD, "s1", "vod", parkedFor = null, playWhenReady = false))
        assertFalse("playing on in the background: a session in use", Leave.parks(Mode.VOD, "s1", "vod", null, playWhenReady = true))
        assertFalse("an event session can't be revived", Leave.parks(Mode.EVENT, "s1", null, null, playWhenReady = false))
        assertFalse("a VOD ask the NAS answered with an event timeline", Leave.parks(Mode.VOD, "s1", "event", null, playWhenReady = false))
        assertFalse("a file played as it is has no session", Leave.parks(Mode.DIRECT, null, null, null, playWhenReady = false))
        assertFalse("parked already this leave", Leave.parks(Mode.VOD, "s1", "vod", parkedFor = "s1", playWhenReady = false))
        assertTrue("a new session since the last park", Leave.parks(Mode.VOD, "s2", "vod", parkedFor = "s1", playWhenReady = false))
    }

    // The web player's day-9 rule: within 5 s of coming back, a reconnect is the leave's, not a lost connection.
    @Test fun aReconnectJustAfterComingBackSaysTheLeavesWords() {
        assertEquals("Loading this part again…", Leave.words("Reconnecting…", backAt = 10_000, now = 10_400))
        assertEquals("Loading this part again…", Leave.words("Reconnecting…", backAt = 10_000, now = 14_999))
        assertEquals("a real outage later", "Reconnecting…", Leave.words("Reconnecting…", backAt = 10_000, now = 15_000))
        assertEquals("never left", "Reconnecting…", Leave.words("Reconnecting…", backAt = null, now = 15_000))
        assertEquals("other words stay", "Getting it ready…", Leave.words("Getting it ready…", backAt = 10_000, now = 10_400))
    }
}
