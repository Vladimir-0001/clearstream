package com.clearstream.android.player

import com.clearstream.android.api.MediaItem
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** Day 9 (docs/PLAY-NOW.md "Day 9: apps"): Try again after a refused first start starts at the refused load's point. */
class RetryTest {
    private val film = PlayRequest(MediaItem(7, "Film", "video"), "Film")
    private val busy = "Your library is busy. Try again in a minute."

    @Test fun aRefusedFirstStartTriesAgainWhereItAsked() {
        // The viewing resumed at 1:10:00; its first /hls ask was refused, so the player never moved (position 0).
        val card = Retry.mark(ScreensCard.card(PlayerState(request = film), busy, takeBack = false, at = 4200.0), 4200.0)
        assertEquals("the refused load's point, not 0:00", 4200.0, Retry.at(card, position = 0.0)!!, 0.0)
        // The screen limit's card: Try again and Play here instead start at the same point.
        val words = "Your other screen (Roku) took this screen's place 1 s ago: …"
        val limit = Retry.mark(ScreensCard.card(PlayerState(request = film), words, takeBack = true, at = 4200.0), 4200.0)
        assertEquals(limit.takeBackAt, Retry.at(limit, 0.0)!!, 0.0)
    }

    @Test fun theMarkBelongsToItsOwnCard() {
        val card = Retry.mark(ScreensCard.card(PlayerState(request = film), busy, takeBack = false, at = 4200.0), 4200.0)
        // A later error set without a load's point (e.g. "Playback keeps failing") is its own card: the player's place.
        val later = card.copy(error = "Playback keeps failing (x). Try again, or play it in the web app.")
        assertEquals(4310.0, Retry.at(later, position = 4310.0)!!, 0.0)
        assertEquals("cleared: no card, the position", 12.0, Retry.at(card.copy(error = null), 12.0)!!, 0.0)
    }

    @Test fun aStartThatFailedBeforeAnyLoadResumesAsTheFirstPress() {
        // playback-info failed: no load, no point. Try again keeps the request's own start; null asks the saved point
        // (it was 0.0 before day 9, which restarted a resumed film from the beginning).
        val card = Retry.mark(ScreensCard.card(PlayerState(request = film), "Can't reach your NAS.", takeBack = false, at = 0.0), null)
        assertNull(card.retryAt)
        assertNull("the saved point", Retry.at(card, 0.0))
        assertEquals(30.0, Retry.at(card.copy(request = film.copy(startAt = 30.0)), 0.0)!!, 0.0)
    }
}
