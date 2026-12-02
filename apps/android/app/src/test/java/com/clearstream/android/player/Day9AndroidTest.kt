package com.clearstream.android.player

import com.clearstream.android.api.Position
import com.clearstream.android.api.SessionBeat
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** Day 9 Android fixes (docs/PLAY-NOW.md "Day 9: Android fixes"): D9-2 the gone session, D9-3 unsent progress. */
class Day9AndroidTest {
    @Test fun aGoneSessionIsRenewedForAFeedOnly() {
        val gone = SessionBeat(gone = true)
        assertTrue("a film playing from the feed renews", Heartbeat.renews(gone, Mode.VOD, feed = true, refused = false))
        assertFalse("running: nothing to do", Heartbeat.renews(SessionBeat(), Mode.VOD, feed = true, refused = false))
        assertFalse("another screen: restartStopped's way", Heartbeat.renews(SessionBeat(stopped = "account"), Mode.VOD, feed = true, refused = false))
        assertFalse("its encoder stopped: the loads' way", Heartbeat.renews(SessionBeat(ended = "encoder"), Mode.VOD, feed = true, refused = false))
        assertFalse("an event session: ExoPlayer's own loads meet the 404", Heartbeat.renews(gone, Mode.EVENT, feed = false, refused = false))
        assertFalse("refused once this viewing: no ask every heartbeat", Heartbeat.renews(gone, Mode.VOD, feed = true, refused = true))
        assertTrue("unreachable and busy ask again", Heartbeat.askAgain(0) && Heartbeat.askAgain(503))
        assertFalse("the screen limit doesn't", Heartbeat.askAgain(409))
    }

    @Test fun unsentPointsAreKeptPerAccountAndFileUntilSent() {
        val unsent = Unsent(MemoryPointStore())
        val first = Point(600.0, 3600.0, 1000.0)
        val later = Point(700.0, 3600.0, 1100.0)
        unsent.keep("viewer", 12, first)
        unsent.keep("other", 12, Point(5.0, 3600.0, 900.0))
        unsent.keep("viewer", 13, Point(30.0, 1800.0, 950.0))
        assertEquals(first, unsent.get("viewer", 12))
        assertEquals("oldest first, this account's only", listOf(13L, 12L), unsent.all("viewer").map { it.first })
        unsent.keep("viewer", 12, later)
        unsent.sent("viewer", 12, first)
        assertEquals("an older send doesn't forget a newer point", later, unsent.get("viewer", 12))
        unsent.sent("viewer", 12, later)
        assertNull(unsent.get("viewer", 12))
        assertEquals(Point(5.0, 3600.0, 900.0), unsent.get("other", 12))
    }

    @Test fun theNewerPointWinsAsOnTheTvApp() {
        val local = Point(900.0, 3600.0, 2_000_000.0)
        val now = 2_000_100.0
        assertEquals("the server didn't answer: the device's", Position(900.0, 3600.0, 2_000_000.0), Unsent.newer(null, local, 0.0, now))
        assertEquals("newer than the server's", 900.0, Unsent.newer(Position(60.0, 3600.0, 1_999_000.0), local, 0.0, now)!!.position, 0.0)
        val server = Position(1200.0, 3600.0, 2_000_050.0)
        assertEquals("another screen saved since: the server's", server, Unsent.newer(server, local, 0.0, now))
        assertEquals("in the server's clock: 100 s ahead makes the device's newer", 900.0,
            Unsent.newer(server, local, 100.0, now)!!.position, 0.0)
        assertEquals("from the future (a clock set wrong): the server's", server, Unsent.newer(server, local.copy(at = now + 600), 0.0, now))
        assertEquals("over a week old: the server's", server, Unsent.newer(server, local.copy(at = now - 8 * 86400), 0.0, now))
        assertEquals("nothing kept: the server's", server, Unsent.newer(server, null, 0.0, now))
        assertTrue("unreachable, busy, signed out, a body cut off by a frozen server (400): kept",
            listOf(0, 400, 401, 403, 429, 500, 503).all(Unsent::keepAfter))
        assertFalse("a refusal (the file gone, not a point it takes): not kept", Unsent.keepAfter(404) || Unsent.keepAfter(422))
        assertTrue("a week on, a kept point is no longer sent", Unsent.stale(local.copy(at = now - 8 * 86400), now))
        assertFalse(Unsent.stale(local, now))
    }
}
