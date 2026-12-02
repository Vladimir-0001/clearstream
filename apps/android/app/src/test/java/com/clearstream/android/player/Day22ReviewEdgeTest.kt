package com.clearstream.android.player

import com.clearstream.android.api.Downloading
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Day 22 review fix A2 (docs/PLAY-NOW.md "Day 22: Who's watching? on Android TV and Roku", "Review fixes"): a first
 * playback-info that says `download_unknown` with no download figures played as a finished film, with no limit, and
 * nothing asked again, so a damaged film never got its card either. It now asks every 10 s until an answer knows.
 */
class Day22ReviewEdgeTest {
    @Test fun whileUnknownItAsksEveryTenSeconds() {
        assertTrue(EventEdge.unknownAsk(true, heardAgoMs = 10_000, askingMs = null))
        assertFalse(EventEdge.unknownAsk(true, heardAgoMs = 9_999, askingMs = null))
        assertFalse("one ask at a time", EventEdge.unknownAsk(true, heardAgoMs = 30_000, askingMs = 1_000))
        assertFalse("known: no asks of its own", EventEdge.unknownAsk(false, heardAgoMs = 60_000, askingMs = null))
    }

    @Test fun anUnknownStartGetsItsLimitOnceAnAnswerKnows() {
        // The start: unknown, no figures. A VOD load, no edge (before: and so it stayed).
        var edge = EventEdge.next(null, null, unknown = true)
        assertNull(edge)
        assertFalse("nothing to hold to yet", EventEdge.holds(event = false, openedUnknown = true, edge = edge))
        // 10 s on, the NAS knows: still downloading, playable to 300 s.
        edge = EventEdge.next(edge, Downloading(0.3, 300.0), unknown = false)
        assertEquals(300.0, edge!!, 0.0)
        assertTrue("held to the download's edge now", EventEdge.holds(event = false, openedUnknown = true, edge = edge))
        assertEquals("and paused at it", EventEdge.Step.STOP, EventEdge.step(298.5, edge, heardAgoMs = 500, askingMs = null))
        // A file played directly keeps its day-11 rule; an event load holds as before.
        assertFalse(EventEdge.holds(event = false, openedUnknown = false, edge = 300.0))
        assertTrue(EventEdge.holds(event = true, openedUnknown = false, edge = null))
    }

    @Test fun anEncoderStopIsADownloadsOnlyWhileThatIsSo() {
        assertTrue("unknown: never damaged", EventEdge.stopIsDownload(event = false, unknown = true, openedUnknown = true, edge = null))
        assertFalse("known finished after an unknown start: the damage rule runs, so the card comes",
            EventEdge.stopIsDownload(event = false, unknown = false, openedUnknown = true, edge = null))
        assertTrue("known downloading after an unknown start: a restart",
            EventEdge.stopIsDownload(event = false, unknown = false, openedUnknown = true, edge = 300.0))
        assertFalse("a finished film, known from the start", EventEdge.stopIsDownload(false, false, false, null))
        assertTrue(EventEdge.stopIsDownload(event = true, unknown = false, openedUnknown = false, edge = null))
    }
}
