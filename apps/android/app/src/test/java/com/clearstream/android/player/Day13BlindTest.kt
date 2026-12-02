package com.clearstream.android.player

import com.clearstream.android.api.LibraryFile
import com.clearstream.android.api.LibraryItem
import com.clearstream.android.api.MediaItem
import com.clearstream.android.api.Position
import com.clearstream.android.api.ScreenTaken
import com.clearstream.android.ui.TitleMain
import com.clearstream.android.ui.TitleRefresh
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.Locale
import java.util.TimeZone

/**
 * Day 13 blind points (docs/PLAY-NOW.md "Day 13: blind points"), from device QA 2 (`scratchpad/devqa13b`): a blind
 * point lost its blindness on the next start from the title page (D13-14), a show the catalog doesn't know offered
 * the finished episode again (D13-16), and the screens card mixed a relative and a clock time (D13-17).
 */
class Day13BlindTest {
    // ----- D13-14: the page's point is this device's own blind point (i1d-requests.txt, 16:54:27)

    private val duration = 270.0
    private val now = 1795452867.043 // the second start's GET /api/playback/78612 (500)
    private val offset = 0.0
    private val film = MediaItem(id = 78612, title = "Never played", kind = "video", size = 9, relPath = "never.mp4")
    private val blind = Point(22.83, duration, now - 27, blind = true) // the first, blind, viewing's last point

    /** The title page after Back: TitleRefresh puts the device's unsent point over the never-played file. */
    private fun page(): LibraryFile {
        val shown = LibraryItem(key = "movie:78612", kind = "movie", name = "Never played", files = listOf(LibraryFile(film)))
        return TitleRefresh.item(shown, null, mapOf(78612L to blind), offset, now).files.single()
    }

    /** `DetailScreen.playFile`'s `known` for that file. */
    private fun known(f: LibraryFile) = Position(f.position, f.duration, f.playedAt).takeIf { f.duration > 0 }

    @Test fun aStartFromThePagesOwnBlindPointIsStillBlind() {
        val known = known(page())!!
        assertEquals("the page shows the blind point", 22.83, known.position, 0.0)
        val start = StartPoint.pick(null, null, heard = false, local = blind, known = known, offset = offset, nowSec = now)
        assertEquals("it starts there, as before", 22.83, start.at, 0.0)
        assertTrue("its saves are checked against the server's point first (D11-2)", start.blind)
        // The page's point carrying the blind point's own stamp (as the page did before): still this device's point.
        val stamped = Position(blind.position, blind.duration, blind.at + offset)
        assertTrue(StartPoint.pick(null, null, heard = false, local = blind, known = stamped, offset = offset, nowSec = now).blind)
    }

    @Test fun aHeardAnswerFurtherOnBeatsThePagesBlindPoint() {
        // As PlaybackController.start asks it: the page's point goes over a heard answer it is newer than (D11-13,
        // OpeningPoint). The page's copy of a blind point beat another screen's 200 s, unblind, so it was PUT unchecked.
        val known = known(page())!!
        assertEquals("the page keeps the file's own played_at for a blind point", 0.0, known.updatedAt, 0.0)
        val answer = Position(200.0, duration, now - 600)
        val start = StartPoint.pick(null, OpeningPoint.server(answer, known, offset, now), heard = true, local = blind,
            known = known, offset = offset, nowSec = now)
        assertEquals(200.0, start.at, 0.0)
        assertFalse(start.blind)
        // An answer behind the blind point (the server had nothing to resume): the device's point, as before.
        val nothing = Position(0.0, 0.0, 0.0)
        assertEquals(22.83, StartPoint.pick(null, OpeningPoint.server(nothing, known, offset, now), heard = true, local = blind,
            known = known, offset = offset, nowSec = now).at, 0.0)
    }

    @Test fun resumeOnThePageStillFollowsTheBlindPointsTime() {
        // E1 part-watched yesterday on the server, E2 watched blind just now: Resume is E2, as before.
        val e1 = LibraryFile(film.copy(id = 1), season = 1, episodes = listOf(1), position = 100.0, duration = duration, playedAt = now - 86400)
        val e2 = LibraryFile(film.copy(id = 2), season = 1, episodes = listOf(2))
        val shown = LibraryItem(key = "series:1", kind = "series", name = "Show", files = listOf(e1, e2))
        val item = TitleRefresh.item(shown, null, mapOf(2L to blind.copy(position = 150.0)), offset, now)
        assertEquals(2L, item.resume!!.media.id)
        assertEquals(150.0, item.resume!!.position, 0.0)
    }

    @Test fun aHeardServerPointStillWinsAndOtherPagePointsStayOrdinary() {
        val known = known(page())!!
        // Another screen's further-on point, heard: it wins over the blind point, and the viewing isn't blind.
        val further = Position(200.0, duration, now - 600)
        val heard = StartPoint.pick(null, further, heard = true, local = blind, known = known, offset = offset, nowSec = now)
        assertEquals(200.0, heard.at, 0.0)
        assertFalse(heard.blind)
        // A page point that is the server's (the library's own point, not this device's) stands in as before, unblind.
        val server = Position(120.0, duration, now - 3600)
        assertFalse(StartPoint.pick(null, null, heard = false, local = blind, known = server, offset = offset, nowSec = now).blind)
        // The device's point not blind (its start knew the server's point): the page's copy of it isn't either.
        val ordinary = blind.copy(blind = false)
        assertFalse(StartPoint.pick(null, null, heard = false, local = ordinary, known = known, offset = offset, nowSec = now).blind)
        // No page point and nothing on the device: blind, as D11-2 left it.
        assertTrue(StartPoint.pick(null, null, heard = false, local = null, known = null, offset = offset, nowSec = now).blind)
    }

    // ----- D13-16: the next episode of a show the catalog doesn't know (i3c-page-after.png)

    private val played = 1795452500.0
    private fun ep(id: Long, episode: Int, position: Double = 0.0, playedAt: Double = 0.0, season: Int = 1, hidden: Boolean = false) =
        LibraryFile(MediaItem(id = id, title = "E$episode", kind = "video", size = 5_000, relPath = "Show/S01E0$episode.mkv"),
            season = season, episodes = listOf(episode), position = position, duration = duration, playedAt = playedAt, hidden = hidden)

    private fun show(vararg files: LibraryFile) = LibraryItem(key = "series:78604", kind = "series", name = "Show", files = files.toList())

    @Test fun aShowTheCatalogDoesntKnowOffersTheEpisodeAfterTheOneWatchedToItsEnd() {
        // QA: E1 watched to its end (270/270), E2 listed, every seeded episode the same size: "Play S1 E1".
        val main = TitleMain.pick(show(ep(78604, 1, 270.0, played), ep(78605, 2)), null)!!
        assertEquals("Play S1 E2", main.label)
        assertEquals(78605L, main.file!!.media.id)
        // The order is the files' S/E numbers, not the library's order.
        assertEquals("Play S1 E2", TitleMain.pick(show(ep(78606, 3), ep(78605, 2), ep(78604, 1, 270.0, played)), null)!!.label)
        // Where the viewer was last (played_at), as the web's primaryTarget: E3 finished after E1 was left part-way.
        assertEquals("Play S2 E1", TitleMain.pick(show(ep(78604, 1, 150.0, played - 900, hidden = true), ep(78606, 3, 270.0, played),
            ep(78607, 1, season = 2)), null)!!.label)
        // The last episode watched to its end: start over at the first.
        assertEquals("Play S1 E1", TitleMain.pick(show(ep(78604, 1, 270.0, played - 900), ep(78605, 2, 266.0, played)), null)!!.label)
        // Never watched: the first episode.
        assertEquals("Play S1 E1", TitleMain.pick(show(ep(78605, 2), ep(78604, 1)), null)!!.label)
        // Answers without play times (an older server): the first part-watched episode, else the one after the furthest finished.
        assertEquals("Resume S1 E2 · 2:30 left", TitleMain.pick(show(ep(78604, 1, 270.0), ep(78605, 2, 120.0), ep(78606, 3)), null)!!.label)
        assertEquals("Play S1 E3", TitleMain.pick(show(ep(78604, 1, 270.0), ep(78605, 2, 270.0), ep(78606, 3)), null)!!.label)
    }

    @Test fun filmsAndFilesWithoutEpisodeNumbersStillTakeTheLargestFile() {
        val small = LibraryFile(MediaItem(id = 1, title = "a", kind = "video", size = 10), position = 270.0, duration = duration, playedAt = played)
        val large = LibraryFile(MediaItem(id = 2, title = "b", kind = "video", size = 20))
        assertEquals(2L, TitleMain.pick(LibraryItem(key = "movie:1", kind = "movie", name = "Film", files = listOf(small, large)), null)!!.file!!.media.id)
        assertEquals(2L, TitleMain.pick(show(small, large), null)!!.file!!.media.id)
    }

    // ----- D13-17: the screens card says clock times throughout

    private val utc = TimeZone.getTimeZone("UTC")
    private val nowMs = 1795435155000L // 2026-11-23 11:59:15 UTC
    private fun text(told: String) = "Your other screen (Browser, $told) took this screen's place 1 minute ago: one account can play on 2 " +
        "screens at once. It has stopped since. Play here instead to watch here."
    private fun words(told: String, ago: Double = 75.0) = ScreensCard.words(ScreenTaken(text(told), holds = false, ago = ago), nowMs, false, utc, Locale.US)

    @Test fun theCardSaysWhenTheOtherScreenSignedInAsAClockTimeToo() {
        // QA: "(Browser, signed in 1 minute ago) took this screen's place at 11:58 AM". "N minutes ago" is N to N+1
        // minutes (the server rounds down): the middle of that minute, 90 s before 11:59:15, is 11:57.
        assertEquals("Your other screen (Browser, signed in at 11:57 AM) took this screen's place at 11:58 AM: one account can play on 2 " +
            "screens at once. It has stopped since. Play here instead to watch here.", words("signed in 1 minute ago"))
        assertTrue(words("signed in 16 s ago").startsWith("Your other screen (Browser, signed in at 11:58 AM) took"))
        assertTrue(words("signed in just now").startsWith("Your other screen (Browser, signed in at 11:59 AM) took"))
        // Hours and days stay as written: a clock with minutes can't say them (the web's replacedWords rule).
        assertTrue(words("signed in 2 hours ago").startsWith("Your other screen (Browser, signed in 2 hours ago) took"))
        // What it plays has no time to rewrite.
        assertTrue(words("was playing Show S1 · E2").startsWith("Your other screen (Browser, was playing Show S1 · E2) took"))
    }

    @Test fun theSignInsClockMovingWithinItsMinuteDoesntChangeTheCard() {
        // The card asks again every 12 s; "1 minute ago" then "2 minutes ago" can move the middle-of-the-minute guess
        // by a minute. Same screen, same place taken: the card keeps its words (and isn't read out again).
        val shown = words("signed in 1 minute ago")
        val card = PlayerState(active = true, error = shown, takeBack = shown)
        assertNull(ScreensCard.refreshed(card, words("signed in 2 minutes ago")))
        // A different place taken (another time) is new words, as before.
        val other = words("signed in 2 minutes ago", ago = 400.0)
        assertEquals(other, ScreensCard.refreshed(card, other)!!.error)
    }
}
