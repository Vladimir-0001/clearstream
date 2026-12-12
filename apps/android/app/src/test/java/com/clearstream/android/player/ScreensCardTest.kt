package com.clearstream.android.player

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** Day 8 (docs/PLAY-NOW.md "Day 8: apps"): "Play here instead" on the screen limit's card. */
class ScreensCardTest {
    @Test fun onlyTheScreenLimitAsksWhichScreenTookThePlace() {
        assertTrue(ScreensCard.asks(409, "Your account is already playing on 2 other screens."))
        assertFalse("another account's conversion: no screen of this account", ScreensCard.asks(409,
            "The NAS converts 2 films at once, and other accounts are using both. Try again when one finishes."))
        assertFalse("the same, in the server's current words (round 4: \"library\", not \"NAS\")", ScreensCard.asks(409,
            "Your library converts 2 films at once, and other accounts are using both. Try again when one finishes."))
        assertFalse(ScreensCard.asks(503, "busy"))
        assertFalse(ScreensCard.asks(422, "can't convert"))
    }

    @Test fun aFailedTakeBackSaysWhyAnd409StartsAnyway() {
        assertNull("no screen holds this one's place now: start", ScreensCard.failed(409, "No other screen of yours took this screen's place"))
        assertEquals("Can't reach your library. Check your connection, then try again.", ScreensCard.failed(0, "Can't reach your Clearstream server (timeout)"))
        assertEquals("Your NAS had a problem.", ScreensCard.failed(500, "Your NAS had a problem."))
        assertEquals("That didn't work. Try again.", ScreensCard.failed(502, "HTTP 502"))
        assertEquals("That didn't work. Try again.", ScreensCard.failed(500, null))
    }

    @Test fun theCardShowsOnlyForTheErrorItBelongsTo() {
        val words = "Your other screen (Chrome on Linux) took this screen's place 1 s ago: …"
        assertTrue(ScreensCard.shows(PlayerState(error = words, takeBack = words)))
        assertFalse("a later error is its own card", ScreensCard.shows(PlayerState(error = "Playback keeps failing (x).", takeBack = words)))
        assertFalse(ScreensCard.shows(PlayerState(error = null, takeBack = words)))
        assertFalse(ScreensCard.shows(PlayerState(error = words)))
    }

    @Test fun playHereInsteadStartsWhereTheRefusedAskWanted() {
        // Day-8 review: the viewing loaded at 0:00; at 1:10:00 the greedy feed's renewal was refused by the screen limit.
        val words = "Your other screen (Roku) took this screen's place 1 s ago: …"
        val playing = PlayerState(position = 4200.0)
        val card = ScreensCard.card(playing, words, takeBack = true, at = 4200.0)
        assertTrue(ScreensCard.shows(card))
        assertEquals("the renewal's point, not the first load's", 4200.0, card.takeBackAt, 0.0)
        val later = ScreensCard.card(card, "Playback keeps failing (x).", takeBack = false, at = 10.0)
        assertFalse(ScreensCard.shows(later))
        assertEquals("a plain error keeps the card's point", 4200.0, later.takeBackAt, 0.0)
        val again = ScreensCard.card(later.copy(said = "That didn't work. Try again.", takingBack = true), words, takeBack = true, at = 0.0)
        assertEquals(0.0, again.takeBackAt, 0.0)
        assertNull("a new card has no old reason", again.said)
        assertFalse(again.takingBack)
    }

    @Test fun aSignInThatEndedCantTakeThePlaceBack() {
        // Day-8 review: the take-back keeps the card's sign-in (ApiClient.takeBack). A new one has no place to take back.
        val ended = "This screen's sign-in has ended, so it can't take its place back. Press Back, then play the film again."
        assertEquals(ended, ScreensCard.failed(401, "Authentication required"))
        assertEquals("That didn't work. Try again.", ScreensCard.failed(403, "Missing or invalid CSRF token"))
    }

    @Test fun theStartReportNamesExoPlayerAndCutsItsText() {
        val r = Starts.report("x".repeat(40), greedy = false, stored = 30, position = -1.0, audioTracks = 3, agent = "a".repeat(200))
        assertEquals("start", r.event)
        assertEquals("exoplayer", r.engine)
        assertEquals(32, r.mode.length)
        assertNull("only the greedy feed stores fragments", r.cachedFragments)
        assertEquals(0.0, r.position, 0.0)
        assertEquals(160, r.agent.length)
    }
}
