package com.clearstream.android.player

import com.clearstream.android.api.ApiException
import com.clearstream.android.api.HlsSession
import com.clearstream.android.api.InventoryEpisode
import com.clearstream.android.api.LibraryFile
import com.clearstream.android.api.LibraryItem
import com.clearstream.android.api.MediaItem
import com.clearstream.android.api.SeriesEpisodes
import com.clearstream.android.api.Title
import com.clearstream.android.ui.TitleMain
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.currentTime
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.util.Locale
import java.util.TimeZone

/**
 * Day 14 apps, Android (docs/PLAY-NOW.md "Day 14: apps"): Audio and Subtitles replace the load on its way (item 1); a
 * show the catalog knows offers the episode after the one finished (item 2); a quiet renewal's or a start's note says
 * the stopped screen's time as a clock time (item 2); one episode label, "S1 E3" (item 4).
 */
@OptIn(ExperimentalCoroutinesApi::class)
class Day14AppsTest {
    // ----- Item 1: setAudio / setSubtitle through loadJob

    /**
     * PlaybackController's load bookkeeping on the test clock (as Day13ReviewTest's), with the real StartPacer.owned and
     * SessionHandover. `/hls` answers [OPEN_MS] after it is asked; the playlist answers [READY_MS] later ("Getting it
     * ready…"). [before]: day 13's setAudio, `scope.launch { load() }` beside the load on its way. Now: `replaceLoad`,
     * which cancels loadJob first. [endedAt]: when each session's DELETE went, in test-clock ms.
     */
    private class Phone(val scope: TestScope, val before: Boolean) {
        val opened = mutableListOf<String>()
        val endedAt = linkedMapOf<String, Long>()
        var session: String? = null
        private var loads = 0L
        private var loadJob: Job? = null

        val live get() = opened - endedAt.keys

        private suspend fun hls(): String {
            delay(OPEN_MS)
            return "s${opened.size + 1}".also { opened += it }
        }

        private fun stopLater(s: String) {
            assertFalse("no double DELETE of $s", s in endedAt)
            endedAt[s] = scope.currentTime
        }

        private fun endSession() {
            session?.let(::stopLater)
            session = null
        }

        /** PlaybackController.load in VOD mode: openSession, then playlistText, then `session = s`. */
        private suspend fun load() {
            val mine = ++loads
            val current = { loads == mine }
            endSession()
            val s = StartPacer.owned({ hls() }, ::stopLater)
            SessionHandover.prepare(s, current, ::stopLater) { s } ?: return
            SessionHandover.prepare(s, current, ::stopLater) { delay(READY_MS); "#EXTM3U" } ?: return
            session = s
        }

        private fun launchLoad() = scope.launch {
            try {
                load()
            } catch (e: ApiException) {
                // the error card
            }
        }

        fun play() {
            loadJob?.cancel()
            loadJob = launchLoad()
        }

        /** setAudio / setSubtitle's reload: beside the load on its way (day 13), or replacing it (day 14). */
        fun audio() {
            if (before) scope.launch { runCatching { load() } } else play()
        }
    }

    @Test fun anAudioChangeWhileThePlaylistGetsReadyEndsTheReplacedSessionAtOnce() = runTest {
        for (before in listOf(true, false)) {
            val p = Phone(this, before)
            p.play()
            advanceTimeBy(OPEN_MS + 5_000) // `/hls` answered: s1's playlist is 5 s into "Getting it ready…"
            val changedAt = currentTime
            p.audio()
            advanceTimeBy(1) // the change's own frame: nothing else has happened yet
            if (before) {
                assertTrue("day 13: s1 still running beside the new load", "s1" !in p.endedAt)
            } else {
                assertEquals("s1 ended the moment Audio changed", changedAt, p.endedAt["s1"])
            }
            advanceUntilIdle()
            assertEquals("the new load holds its own session", "s2", p.session)
            assertEquals("the NAS runs only it", listOf("s2"), p.live)
            val waited = p.endedAt.getValue("s1") - changedAt
            if (before) assertEquals("day 13: s1 ran on until its playlist answered", READY_MS - 5_000, waited)
            else assertEquals(0L, waited)
        }
    }

    @Test fun twoAudioChangesInARowLeaveOneSessionAndNoWait() = runTest {
        for (before in listOf(true, false)) {
            val p = Phone(this, before)
            p.play()
            advanceUntilIdle()
            assertEquals("s1", p.session)
            p.audio() // English → French: s1 ended at once by load's endSession (both ways), s2 asked
            advanceTimeBy(OPEN_MS + 2_000) // s2's playlist getting ready
            val second = currentTime
            p.audio() // French → German before s2 played
            advanceUntilIdle()
            assertEquals("s3", p.session)
            assertEquals(listOf("s3"), p.live)
            val waited = p.endedAt.getValue("s2") - second
            if (before) assertEquals("day 13: s2 ran on until its playlist answered, for nothing", READY_MS - 2_000, waited)
            else assertEquals("s2 ended with the second change", 0L, waited)
        }
    }

    @Test fun setAudioReloadsThroughLoadJobSetSubtitleOnlySelects() {
        // The wiring the model above stands for: Audio reloads through replaceLoad (loadJob), never a load of its own.
        // Day 24 P0 (Day24SubtitleTest): Subtitles reloads nothing; it changes the track selection only.
        val source = File("src/main/java/com/clearstream/android/player/PlaybackController.kt").readText()
        val audio = source.substringAfter("fun setAudio(index: Int) {").substringBefore("\n    }\n")
        val subtitle = source.substringAfter("fun setSubtitle(id: String?) {").substringBefore("\n    }\n")
        assertTrue("setAudio reloads through replaceLoad", "replaceLoad(" in audio)
        assertFalse("setAudio starts no load beside loadJob", "scope.launch" in audio)
        for (load in listOf("replaceLoad(", "setSource(", "scope.launch", "load(")) assertFalse("setSubtitle: no $load", load in subtitle)
        assertTrue("setSubtitle switches the selection", "SubtitleSwitch.switch(" in subtitle)
        val replace = source.substringAfter("private fun replaceLoad(").substringBefore("\n    }\n")
        assertTrue("replaceLoad cancels the load on its way first", replace.indexOf("loadJob?.cancel()") in 0 until replace.indexOf("loadJob = scope.launch"))
    }

    // ----- Item 2: a show the catalog knows offers the next unwatched episode

    private val played = 1795450000.0
    private fun media(id: Long) = MediaItem(id = id, title = "Show $id", kind = "video", size = 100, relPath = "Show/$id.mkv")
    private fun file(id: Long, season: Int, episode: Int, position: Double = 0.0, playedAt: Double = 0.0, hidden: Boolean = false) =
        LibraryFile(media(id), season, listOf(episode), position = position, duration = 1500.0, playedAt = playedAt, hidden = hidden)
    private fun ep(season: Int, episode: Int, id: Long?, status: String = "ready") =
        InventoryEpisode(season = season, episode = episode, title = "Ep $episode", status = status, mediaIds = listOfNotNull(id))
    private val catalog = SeriesEpisodes(title = Title(id = "tt1", kind = "series", title = "Show"),
        episodes = listOf(ep(0, 1, 90), ep(1, 1, 11), ep(1, 2, 12), ep(1, 3, 13), ep(2, 1, 21)))
    private fun show(vararg files: LibraryFile) = LibraryItem(key = "series:tt1", kind = "series", name = "Show",
        title = Title(id = "tt1", kind = "series", title = "Show"), files = files.toList())
    private val all = arrayOf(file(90, 0, 1), file(11, 1, 1), file(12, 1, 2), file(13, 1, 3), file(21, 2, 1))

    @Test fun aCataloguedShowOffersTheEpisodeAfterTheOneWatchedToItsEnd() {
        // Was "Play S1 E1": the first ready episode, whatever had been watched.
        val e1Done = all.copyOf().also { it[1] = file(11, 1, 1, 1500.0, played) }
        val main = TitleMain.pick(show(*e1Done), catalog)!!
        assertEquals("Play S1 E2", main.label)
        assertEquals(12L, main.file!!.media.id)
        assertEquals(ep(1, 2, 12), main.episode)
        // Across a season, and by where the viewer was last (played_at), as the web's primaryTarget.
        val s1Done = all.copyOf().also { it[3] = file(13, 1, 3, 1499.0, played); it[1] = file(11, 1, 1, 300.0, played - 900, hidden = true) }
        assertEquals("Play S2 E1", TitleMain.pick(show(*s1Done), catalog)!!.label)
        // A part-watched episode not hidden is where they are (the library's `resume` says so too, normally).
        val partway = all.copyOf().also { it[2] = file(12, 1, 2, 300.0, played) }
        assertEquals("Resume S1 E2 · 20:00 left", TitleMain.pick(show(*partway), catalog)!!.label)
        // No play times (an older server): the one after the furthest finished.
        val old = all.copyOf().also { it[1] = file(11, 1, 1, 1500.0); it[2] = file(12, 1, 2, 1500.0) }
        assertEquals("Play S1 E3", TitleMain.pick(show(*old), catalog)!!.label)
    }

    @Test fun nothingToOfferNextFallsBackToTheFirstReadyEpisode() {
        // Never watched, the last episode finished (start over), a special watched, or the next one not ready.
        assertEquals("Play S1 E1", TitleMain.pick(show(*all), catalog)!!.label)
        val lastDone = all.copyOf().also { it[4] = file(21, 2, 1, 1500.0, played) }
        assertEquals("Play S1 E1", TitleMain.pick(show(*lastDone), catalog)!!.label)
        val special = all.copyOf().also { it[0] = file(90, 0, 1, 1500.0, played) }
        assertEquals("Play S1 E1", TitleMain.pick(show(*special), catalog)!!.label)
        val downloading = catalog.copy(episodes = catalog.episodes.map { if (it.season == 1 && it.episode == 2) it.copy(status = "downloading") else it })
        val e1Done = all.copyOf().also { it[1] = file(11, 1, 1, 1500.0, played) }
        assertNull(TitleMain.catalogNext(show(*e1Done), downloading))
        // Day 14 review (P3) said "Start over S1 E1"; day 16 (D15-7, Day16AppsTest) names the episode on its way.
        assertEquals("Next: S1 E2 · downloading", TitleMain.pick(show(*e1Done), downloading)!!.label)
        // The next episode's file not on this page (asked for when pressed): the episode, with no file.
        val elsewhere = TitleMain.pick(show(file(11, 1, 1, 1500.0, played)), catalog)!!
        assertEquals("Play S1 E2", elsewhere.label)
        assertNull(elsewhere.file)
        assertEquals(ep(1, 2, 12), elsewhere.episode)
    }

    // ----- Item 2: the renewal's and the start's note as a clock time

    private val utc = TimeZone.getTimeZone("UTC")
    private val nowMs = 1795435155000L // 2026-11-23 11:59:15 UTC

    @Test fun aRenewalsNoteSaysTheStoppedScreensTimeAsAClockTime() {
        val words = { told: String -> "Started here. Playback on your other screen (Chrome on Linux, $told) was stopped: one account can play on 2 screens at once." }
        val note = { told: String, h24: Boolean -> Heartbeat.renewalNote(HlsSession("s", "/p.m3u8", replaced = words(told)), nowMs, h24, utc, Locale.US) }
        // Was the server's "started 50 s ago", shown as it was, beside the screens card's clock times.
        assertEquals(words("started at 11:58 AM"), note("started 50 s ago", false))
        assertEquals(words("started at 11:58"), note("started 50 s ago", true))
        // "N minutes ago" is N to N+1 minutes: the middle of that minute (the card's rule, D13-17).
        assertEquals(words("signed in at 11:56"), note("signed in 2 minutes ago", true))
        assertEquals(words("started at 11:59"), note("started just now", true))
        // Hours stay; words with no time stay; nothing stopped is still quiet.
        assertEquals(words("signed in 2 hours ago"), note("signed in 2 hours ago", true))
        val idle = "Started here. A film idle for over a minute on another of your screens was stopped: one account can play on 2 screens at once."
        assertEquals(idle, Heartbeat.renewalNote(HlsSession("s", "/p.m3u8", replaced = idle), nowMs, true, utc, Locale.US))
        assertNull(Heartbeat.renewalNote(HlsSession("s", "/p.m3u8"), nowMs, true, utc, Locale.US))
        assertNull(Heartbeat.renewalNote(HlsSession("s", "/p.m3u8", replaced = " "), nowMs, true, utc, Locale.US))
    }

    // ----- Item 4: one episode label

    @Test fun oneEpisodeLabelTheTitlePagesSOneEThree() {
        // Continue watching and the player's heading took the server's "S1 · E3 · Pilot"; the title page said "S1 E3 · …".
        assertEquals("S1 E3 · Pilot", episodeText("S1 · E3 · Pilot"))
        assertEquals("S12 E10", episodeText("S12 · E10"))
        assertEquals("S2 E1 · Part 1 · E2", episodeText("S2 · E1 · Part 1 · E2"))
        for (same in listOf("Pilot", "2018", "Season 1 · Episode 1", "S1 · E3x", "")) assertEquals(same, episodeText(same))
        assertNull(episodeText(null))
        // The same form the title page builds for the same episode (TitleMain.pick's label, DetailScreen.playFile).
        val label = TitleMain.pick(show(file(11, 1, 1)), catalog.copy(episodes = listOf(ep(1, 1, 11))))!!.label
        assertEquals("Play S1 E1", label)
        assertTrue(label.endsWith(episodeText("S1 · E1")!!))
    }

    companion object {
        const val OPEN_MS = 150L
        const val READY_MS = 30_000L
    }
}
