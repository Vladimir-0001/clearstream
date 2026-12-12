package com.clearstream.android.player

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** Day 6: what the player does when a session's encoder stopped, and the sound note's words. */
class EncoderStopTest {
    @Test fun aFirstStopStartsAgainAndASecondNearItIsTheCopy() {
        assertEquals(EncoderStop.Act.RESTART, EncoderStop.decide(stop = 51.0, at = 45.8, last = null, duration = 5657.0))
        assertEquals(EncoderStop.Act.DAMAGED, EncoderStop.decide(stop = 53.0, at = 50.0, last = 51.0, duration = 5657.0))
        assertEquals(EncoderStop.Act.DAMAGED, EncoderStop.decide(stop = 40.0, at = 40.0, last = 51.0, duration = 5657.0))
        // 30 s of film or more from the last stop: a new spot.
        assertEquals(EncoderStop.Act.RESTART, EncoderStop.decide(stop = 81.0, at = 80.0, last = 51.0, duration = 5657.0))
        assertEquals(EncoderStop.Act.RESTART, EncoderStop.decide(stop = 95.0, at = 85.0, last = 51.0, duration = 5657.0))
    }

    @Test fun nearTheEndNothingIsDone() {
        // max(10 s, 2 % of the film) before the end: it ends there.
        assertEquals(EncoderStop.Act.NONE, EncoderStop.decide(stop = 5600.0, at = 5545.0, last = null, duration = 5657.0))
        assertEquals(EncoderStop.Act.RESTART, EncoderStop.decide(stop = 5500.0, at = 5500.0, last = null, duration = 5657.0))
        assertEquals(EncoderStop.Act.NONE, EncoderStop.decide(stop = 595.0, at = 591.0, last = 590.0, duration = 600.0))
        assertEquals(EncoderStop.Act.RESTART, EncoderStop.decide(stop = 40.0, at = 40.0, last = null, duration = 0.0)) // length unknown
    }

    @Test fun theWords() {
        assertEquals("Your library stopped preparing the film at 0:39. Starting it again…", EncoderStop.words(39.94))
        assertEquals("Your library stopped preparing the film at 1:02:03. Starting it again…", EncoderStop.words(3723.0))
        assertEquals("This copy is damaged around 0:53.", EncoderStop.damaged(53.2))
        assertEquals("This copy is damaged around 0:53. Your library stopped preparing the film there twice.", EncoderStop.damagedDetail(53.2))
    }

    @Test fun aRestartTheNasCantConvertIsTheCopyInItsOwnWords() {
        // Review 3: `/hls` answered 422 to the start again after a stop (the forced conversion tried already).
        assertEquals(true, EncoderStop.refused(422, last = 51.0))
        assertEquals(false, EncoderStop.refused(422, last = null)) // no stop being restarted: the start's own error
        assertEquals(false, EncoderStop.refused(0, last = 51.0)) // unreachable: reconnecting is right
        assertEquals(false, EncoderStop.refused(503, last = 51.0))
        assertEquals(
            "This copy is damaged around 0:51. Your library stopped preparing the film there, and can't convert it from that point.",
            EncoderStop.refusedDetail(51.0),
        )
    }

    @Test fun aRenewalTheServerRefusesIsThePlainCardNotTailscale() {
        // Day 7: the greedy feed renews its session (a server restart) and `/hls` answers 422 with no stop pending.
        assertEquals(EncoderStop.Rebase.CARD, EncoderStop.rebase(422, last = null))
        assertEquals(EncoderStop.Rebase.CARD, EncoderStop.rebase(409, last = null)) // the screen limit: its own words
        assertEquals(EncoderStop.Rebase.CARD, EncoderStop.rebase(404, last = null))
        assertEquals(EncoderStop.Rebase.DAMAGED, EncoderStop.rebase(422, last = 51.0)) // review 3, unchanged
        // Unreachable, busy, or asked to wait: reconnecting is the truth.
        for (status in listOf(0, 500, 502, 503, 429, 408)) {
            assertEquals("status $status", EncoderStop.Rebase.RETRY, EncoderStop.rebase(status, last = null))
            assertEquals("status $status with a stop", EncoderStop.Rebase.RETRY, EncoderStop.rebase(status, last = 51.0))
        }
        assertEquals("Your library can't play this copy from 1:02:03.", EncoderStop.cantPlayFrom(3723.4))
    }

    @Test fun aRenewedSessionsPlaylist404IsThatSessionEndingNotTheFileGone() {
        // Day-7 review: the new session's playlist answered 404. Stopped for another screen: start again at once.
        assertEquals(EncoderStop.Rebase.STOPPED, EncoderStop.rebase(404, last = null, playlist = true, stopped = true))
        assertEquals(EncoderStop.Rebase.STOPPED, EncoderStop.rebase(404, last = 51.0, playlist = true, stopped = true))
        // Reaped (no header): a new session, as for an unreachable server.
        assertEquals(EncoderStop.Rebase.RETRY, EncoderStop.rebase(404, last = null, playlist = true))
        // `/hls`'s own 404 is still the file gone; a playlist's other answers keep their rules.
        assertEquals(EncoderStop.Rebase.CARD, EncoderStop.rebase(404, last = null, playlist = false, stopped = true))
        assertEquals(EncoderStop.Rebase.RETRY, EncoderStop.rebase(503, last = null, playlist = true))
        assertEquals(EncoderStop.Rebase.CARD, EncoderStop.rebase(403, last = null, playlist = true))
    }

    @Test fun theDamageCardsReportNamesTheSpotItShows() {
        // Day 7: as the web player's reportDamaged and the TV app's: whole seconds, the encoder as the trigger.
        val r = EncoderStop.report(53.9, refused = false, mode = "transcode", greedy = true, agent = "x".repeat(300))
        assertEquals("damaged", r.event)
        assertEquals(53, r.damagedAt)
        assertEquals("encoder", r.trigger)
        assertEquals("encoder_twice", r.reason)
        assertEquals(160, r.agent.length)
        assertEquals("encoder_refused", EncoderStop.report(51.0, refused = true, mode = "", greedy = false, agent = "").reason)
    }

    @Test fun theWayOutSkipsAMinuteUnlessThatIsTheEnd() {
        assertEquals(113.0, EncoderStop.skipTo(53.0, 5657.0)!!, 0.0)
        assertEquals(113.0, EncoderStop.skipTo(53.0, 0.0)!!, 0.0)
        assertNull(EncoderStop.skipTo(5600.0, 5657.0))
    }

    @Test fun theSoundNote() {
        assertEquals("This copy’s sound couldn’t be read", soundNote("silent"))
        assertEquals("This soundtrack couldn’t be read. Playing another one", soundNote("other"))
        assertNull(soundNote(null))
        assertNull(soundNote("decode"))
    }
}
