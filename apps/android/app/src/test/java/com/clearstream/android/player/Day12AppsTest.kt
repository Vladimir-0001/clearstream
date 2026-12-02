package com.clearstream.android.player

import androidx.media3.common.PlaybackException
import com.clearstream.android.api.LibraryFile
import com.clearstream.android.api.LibraryItem
import com.clearstream.android.api.MediaItem
import com.clearstream.android.api.ScreenTaken
import com.clearstream.android.ui.TitleMain
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.Locale
import java.util.TimeZone

/**
 * Day 12, apps team (docs/PLAY-NOW.md "Day 12: apps"): the screens card's clock time, the end card, the H.264
 * conversion after a decoder failure (D11-10), and a title still downloading (D11-11).
 */
class Day12AppsTest {
    private val utc = TimeZone.getTimeZone("UTC")
    private val now = 1795403620000L // 2026-11-23 03:13:40 UTC
    private val three = "Your other screen (Roku) took this screen's place 3 minutes ago: one account can play on 2 screens " +
        "at once. Play here instead to stop it there, or watch here once one of your screens stops."
    private val quiet = "Your other screen (Chrome on Linux, was playing Mr Halfway S2 · E2) took this screen's place just now: " +
        "one account can play on 2 screens at once. Your NAS hasn't heard from it for 25 s. Play here instead to watch here."

    private fun words(taken: ScreenTaken, h24: Boolean = true) = ScreensCard.words(taken, now, h24, utc, Locale.US)

    @Test fun theCardSaysAClockTimeWithA2DigitHourNotAFilmsSpot() {
        assertEquals(three.replace("took this screen's place 3 minutes ago", "has had this screen's place since 03:10"),
            words(ScreenTaken(three, holds = true, ago = 200.0)))
        assertEquals("one that stopped: took it at", three.replace("3 minutes ago", "at 03:10"), words(ScreenTaken(three, holds = false, ago = 200.0)))
        assertEquals("a 12-hour device", three.replace("3 minutes ago", "at 03:10 AM"), words(ScreenTaken(three, holds = false, ago = 200.0), h24 = false))
    }

    @Test fun theQuietScreensWordsSaySinceWhen() {
        // U11-4: "for 25 s" was true only when the card was asked for. 85 s before 03:13:40 is 03:12.
        assertEquals(
            quiet.replace("took this screen's place just now", "has had this screen's place since 03:13").replace("for 25 s", "since 03:12"),
            words(ScreenTaken(quiet, holds = true, ago = 0.4, quiet = 85.2)),
        )
    }

    @Test fun anOlderServerOrOtherWordsStayAsWritten() {
        assertEquals("no ago", three, words(ScreenTaken(three, holds = true)))
        assertEquals("Something else 3 minutes ago: x.", words(ScreenTaken("Something else 3 minutes ago: x.", holds = true, ago = 200.0)))
        assertEquals("", words(ScreenTaken(null, ago = 1.0)))
    }

    @Test fun aDecoderFailureAsksForTheConversionOnceAndNeverForADirectFile() {
        val decode = PlaybackException.ERROR_CODE_DECODING_FAILED
        assertTrue("D11-10: HEVC this phone can't decode", DecoderRetry.converts(decode, Mode.VOD, forced = false))
        assertTrue("a file still downloading too", DecoderRetry.converts(decode, Mode.EVENT, forced = false))
        assertTrue(DecoderRetry.converts(PlaybackException.ERROR_CODE_DECODER_INIT_FAILED, Mode.VOD, forced = false))
        assertTrue(DecoderRetry.converts(PlaybackException.ERROR_CODE_DECODING_FORMAT_UNSUPPORTED, Mode.VOD, forced = false))
        assertFalse("once: already converted this viewing", DecoderRetry.converts(decode, Mode.VOD, forced = true))
        assertFalse("a file played directly can't be converted", DecoderRetry.converts(decode, Mode.DIRECT, forced = false))
        assertFalse("a network failure stays the network path",
            DecoderRetry.converts(PlaybackException.ERROR_CODE_IO_NETWORK_CONNECTION_FAILED, Mode.VOD, forced = false))
        assertFalse(DecoderRetry.converts(PlaybackException.ERROR_CODE_IO_BAD_HTTP_STATUS, Mode.VOD, forced = false))
    }

    private val film = PlayRequest(MediaItem(id = 1, title = "Film", kind = "video"), "Sandbox Long MKV Film")
    private val episode = film.copy(title = "Mr Halfway", subtitle = "S2 E2", season = 2, episode = 2)

    @Test fun theEndCardShowsAtARealEndUntilThePlayerLeavesIt() {
        val end = PlayerState(active = true, request = film, atEnd = true, duration = 1200.0, position = 1200.0)
        assertTrue(EndCard.shows(end))
        assertEquals("End of this film", EndCard.heading(end))
        assertEquals("End of this episode", EndCard.heading(end.copy(request = episode)))
        assertEquals("Watch again", EndCard.playLabel(end))
        assertEquals("Play", EndCard.playLabel(end.copy(atEnd = false)))
        assertEquals("Pause", EndCard.playLabel(end.copy(atEnd = false, playing = true)))
        assertFalse("an error card has the place", EndCard.shows(end.copy(error = "Can't reach your Clearstream server.")))
        assertFalse("a stream that stopped short is no end", EndCard.shows(end.copy(atEnd = false)))
        assertTrue("still ended", EndCard.still(atEnd = true, playbackEnded = true))
        assertFalse("a seek or Replay left the ended state", EndCard.still(atEnd = true, playbackEnded = false))
        assertFalse(EndCard.still(atEnd = false, playbackEnded = true))
    }

    @Test fun theLast20sCardGivesWayToTheEndCard() {
        val next = NextUp(2, 3, "Next", 99)
        val near = PlayerState(active = true, request = episode, next = next, duration = 1500.0, position = 1490.0)
        assertTrue(EndCard.nextCard(near, 10.0))
        assertFalse(EndCard.nextCard(near.copy(atEnd = true, position = 1500.0), 0.0))
    }

    @Test fun aTitleStillDownloadingSaysSoAndOffersNoPlay() {
        val downloading = LibraryItem(key = "movie:tt0133093", kind = "movie", name = "The Matrix", fileCount = 1)
        assertTrue(TitleMain.downloading(downloading))
        assertNull("nothing to play yet", TitleMain.pick(downloading, null))
        // Day 13 (D13-2): the words with no part to play (Day13FixTest has the rest).
        assertEquals("Downloading to your library now. Play shows here once it has finished.", TitleMain.downloadingWords(playable = false))
        val ready = downloading.copy(files = listOf(LibraryFile(MediaItem(id = 7, title = "The Matrix", kind = "video", size = 9))))
        assertFalse(TitleMain.downloading(ready))
        assertEquals("Play", TitleMain.pick(ready, null)?.label)
    }
}
