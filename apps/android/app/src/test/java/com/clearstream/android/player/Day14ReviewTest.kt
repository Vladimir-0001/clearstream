package com.clearstream.android.player

import com.clearstream.android.api.InventoryEpisode
import com.clearstream.android.api.LibraryFile
import com.clearstream.android.api.LibraryItem
import com.clearstream.android.api.MediaItem
import com.clearstream.android.api.SeriesEpisodes
import com.clearstream.android.api.Title
import com.clearstream.android.ui.TitleMain
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * Day 14 review fixes, Android (docs/PLAY-NOW.md "Day 14 review fixes: Android"): the independent client review's P2
 * (a second stuck playlist within 10 s froze the picture short of the edge), P3 (Audio or Subtitles during a seek's load
 * jumped the picture back) and P3 (the title page offered "Play S1 E1" while the next episode was still downloading).
 */
class Day14ReviewTest {
    // ----- P2: a repeated stuck playlist is the edge only when the picture hasn't moved

    private val edge = 262.0 // the review's scenario: a stalled download with its edge at 262 s

    /**
     * The controller's onPlayerError → EventEdge.onError → playOnAfterStuck loop on a clock in ms. [spots]: the controller
     * passes where the last play-on put the picture (day 14 review); day 14 passed only the time since it.
     */
    private class Loop(val spots: Boolean) {
        var now = 0L
        var at = 0.0
        var playOnAt: Long? = null
        var playOnSpot: Double? = null
        val steps = mutableListOf<EventEdge.Err>()

        fun stuck(): EventEdge.Err {
            val err = EventEdge.onError(at, edge = 262.0, malformed = false, stuck = true, seeking = false,
                playOnAgoMs = playOnAt?.let { now - it }, playOnSpot = if (spots) playOnSpot else null)
            if (err == EventEdge.Err.PLAY_ON) {
                playOnAt = now
                playOnSpot = at
            }
            steps += err
            return err
        }

        fun watch(ms: Long) {
            now += ms
            at += ms / 1000.0
        }
    }

    private fun scenario(l: Loop): List<EventEdge.Err> {
        l.at = 260.0 // playing toward the edge
        l.at -= 10 // Back 10: 250, in the buffer
        l.stuck() // ExoPlayer: the playlist stopped growing → play on at 250
        l.watch(8_000) // 258
        l.at -= 10 // Back 10 again: 248, in the buffer
        l.stuck() // the same error, 8 s after the play-on
        return l.steps
    }

    @Test
    fun aSecondStuckPlaylistAfterTheViewerMovedBackPlaysOn() {
        val old = scenario(Loop(spots = false))
        val now = scenario(Loop(spots = true))
        println("P2 Back 10 / 8 s / Back 10 with the edge at 262: day 14 $old; now $now")
        assertEquals("day 14: frozen 14 s short of the edge", listOf(EventEdge.Err.PLAY_ON, EventEdge.Err.STOP), old)
        assertEquals(listOf(EventEdge.Err.PLAY_ON, EventEdge.Err.PLAY_ON), now)
    }

    @Test
    fun aPlayOnThatHeldNothingIsTheEdgeAndNearTheEdgeItPausesAsBefore() {
        // The picture still where the last play-on put it (within 1 s): that play-on held nothing, so no loop.
        assertEquals(EventEdge.Err.STOP, EventEdge.onError(250.4, edge, malformed = false, stuck = true, seeking = false, playOnAgoMs = 7_000, playOnSpot = 250.0))
        // Moved since: plays on again, however soon.
        assertEquals(EventEdge.Err.PLAY_ON, EventEdge.onError(248.0, edge, malformed = false, stuck = true, seeking = false, playOnAgoMs = 7_000, playOnSpot = 250.0))
        assertEquals(EventEdge.Err.PLAY_ON, EventEdge.onError(240.0, edge, malformed = false, stuck = true, seeking = false, playOnAgoMs = 2_000, playOnSpot = 250.0))
        // Still, but the last play-on long ago: plays on (once in 10 s at most: never a tight loop).
        assertEquals(EventEdge.Err.PLAY_ON, EventEdge.onError(250.2, edge, malformed = false, stuck = true, seeking = false, playOnAgoMs = 12_000, playOnSpot = 250.0))
        // Near the edge (within 10 s of it): the pause, whatever the play-on.
        assertEquals(EventEdge.Err.STOP, EventEdge.onError(257.0, edge, malformed = false, stuck = true, seeking = false, playOnAgoMs = 7_000, playOnSpot = 250.0))
        assertEquals(EventEdge.Err.STOP, EventEdge.onError(257.0, edge, malformed = false, stuck = true, seeking = false, playOnAgoMs = null))
        // A seek pending, another error short of it, and no spot known (the clock alone, as day 14): unchanged.
        assertEquals(EventEdge.Err.SEEK_GOES_ON, EventEdge.onError(248.0, edge, malformed = false, stuck = true, seeking = true, playOnAgoMs = 7_000, playOnSpot = 250.0))
        assertEquals(EventEdge.Err.NOT_EDGE, EventEdge.onError(248.0, edge, malformed = false, stuck = false, seeking = false, playOnAgoMs = 7_000, playOnSpot = 250.0))
        assertEquals(EventEdge.Err.STOP, EventEdge.onError(248.0, edge, malformed = false, stuck = true, seeking = false, playOnAgoMs = 7_000))
    }

    @Test
    fun theControllerPassesAndKeepsThePlayOnSpot() {
        val source = File("src/main/java/com/clearstream/android/player/PlaybackController.kt").readText()
        val error = source.substringAfter("override fun onPlayerError(").substringBefore("EventEdge.Err.SEEK_GOES_ON")
        assertTrue("onPlayerError passes the spot", "playOnSpot = playOnSpot" in error)
        val playOn = source.substringAfter("private fun playOnAfterStuck(at: Double) {").substringBefore("\n    }\n")
        assertTrue("playOnAfterStuck keeps where it put the picture", "playOnSpot = at" in playOn)
        val start = source.substringAfter("playOnAt = null // D14-3\n").substringBefore("\n")
        assertTrue("a new viewing forgets it", "playOnSpot = null" in start)
    }

    // ----- P3: Audio or Subtitles during a seek's load reload at the seek's target

    @Test
    fun anAudioChangeDuringASeeksLoadReloadsAtTheTarget() {
        var clock = 0L
        val p = StartPacer({ clock })
        val stopped = 241.9 // the stopped player's position while the seek's load opens its session
        p.ask(120.0) // a seek outside the buffer
        clock += 800
        assertEquals(120.0, p.take()!!, 0.0) // the seek's load took it: on its way, nothing wanted
        // replaceLoad cancels that load; the new load's pacer.take() finds nothing, so it starts where it was asked.
        assertNull(p.take())
        val day14 = stopped // position()
        val now = p.base(stopped) // seekBase()
        println("P3 Audio during a seek to 120 from 241.9: day 14 reloaded at $day14; now $now")
        assertEquals(120.0, now, 0.0)
        // No seek pending: the picture's own position, as before.
        p.landed()
        assertEquals(stopped, p.base(stopped), 0.0)
    }

    @Test
    fun setAudioReloadsFromTheSeekBaseSetSubtitleTakesNoReloadSpot() {
        val source = File("src/main/java/com/clearstream/android/player/PlaybackController.kt").readText()
        val audio = source.substringAfter("fun setAudio(index: Int) {").substringBefore("\n    }\n")
        val subtitle = source.substringAfter("fun setSubtitle(id: String?) {").substringBefore("\n    }\n")
        assertTrue("setAudio reloads from seekBase()", "val at = seekBase()" in audio)
        assertFalse("setAudio never from position() alone", "val at = position()" in audio)
        // Day 24 P0: Subtitles reloads nothing, so it takes no spot to reload from (Day24SubtitleTest).
        assertFalse("setSubtitle takes no reload spot", "seekBase()" in subtitle || "val at = position()" in subtitle)
    }

    // ----- P3: the title page's button while the next episode is on its way

    private val played = 1795450000.0
    private fun media(id: Long) = MediaItem(id = id, title = "Show $id", kind = "video", size = 100, relPath = "Show/$id.mkv")
    private fun file(id: Long, season: Int, episode: Int, position: Double = 0.0, playedAt: Double = 0.0) =
        LibraryFile(media(id), season, listOf(episode), position = position, duration = 1500.0, playedAt = playedAt)
    private fun ep(season: Int, episode: Int, id: Long?, status: String = "ready", released: String = "") =
        InventoryEpisode(season = season, episode = episode, title = "Ep $episode", status = status, mediaIds = listOfNotNull(id), released = released)
    private fun show(vararg files: LibraryFile) = LibraryItem(key = "series:tt1", kind = "series", name = "Show",
        title = Title(id = "tt1", kind = "series", title = "Show"), files = files.toList())
    private fun catalog(e4: InventoryEpisode) = SeriesEpisodes(title = Title(id = "tt1", kind = "series", title = "Show"),
        episodes = listOf(ep(1, 1, 11), ep(1, 2, 12), ep(1, 3, 13), e4))
    // S1 E1-E3 watched to their ends, E3 last.
    private val watched = arrayOf(file(11, 1, 1, 1500.0, played - 3000), file(12, 1, 2, 1500.0, played - 1500), file(13, 1, 3, 1500.0, played))

    @Test
    fun theNextEpisodeOnItsWayIsSaidAndTheButtonStartsOver() {
        val downloading = TitleMain.pick(show(*watched), catalog(ep(1, 4, null, status = "downloading")))!!
        println("P3 E1-E3 watched, E4 downloading: '${downloading.label}' / ${downloading.next}")
        // Day 14: "Play S1 E1", with nothing said: read as the next one to watch.
        // Day 16 (D15-7): the button names S1 E4 and plays nothing (it said "Start over S1 E1"), as the TV page's.
        assertEquals("Next: S1 E4 · downloading", downloading.label)
        assertNull(downloading.file)
        assertEquals("S1 E4 is still downloading to your library. It plays here once finished.", downloading.next)
        val missing = TitleMain.pick(show(*watched), catalog(ep(1, 4, null, status = "missing")))!!
        assertEquals("Next: S1 E4 · not downloaded", missing.label)
        assertEquals("S1 E4 isn't in your library yet. Get it with Get & play in Clearstream on the web.", missing.next)
        val upcoming = TitleMain.pick(show(*watched), catalog(ep(1, 4, null, status = "upcoming", released = "2026-12-01T00:00:00")))!!
        // Day 18 (item 2): the date in the web's words, and what the button beside it does (Day18AppsTest pins the day).
        assertEquals("S1 E4 hasn't aired yet: it airs on Dec 1, 2026. Start over plays the show again from S1 E1.",
            TitleMain.pick(show(*watched), catalog(ep(1, 4, null, status = "upcoming", released = "2026-12-01T00:00:00")),
                today = TitleMain.epochDay(2026, 11, 24))!!.next)
        assertTrue(upcoming.next!!.startsWith("S1 E4 hasn't aired yet"))
    }

    @Test
    fun theOtherButtonsAreAsBefore() {
        // E4 ready: its Play, no words.
        val ready = TitleMain.pick(show(*watched, file(14, 1, 4)), catalog(ep(1, 4, 14)))!!
        assertEquals("Play S1 E4", ready.label)
        assertNull(ready.next)
        // The last episode finished (the web's start over) and a show never watched: "Play S1 E1" as before, no words.
        val allDone = TitleMain.pick(show(*watched, file(14, 1, 4, 1500.0, played + 100)), catalog(ep(1, 4, 14)))!!
        assertEquals("Play S1 E1", allDone.label)
        assertNull(allDone.next)
        val fresh = TitleMain.pick(show(file(11, 1, 1), file(12, 1, 2)), catalog(ep(1, 4, null, status = "downloading")))!!
        assertEquals("Play S1 E1", fresh.label)
        assertNull(fresh.next)
        // A part-watched episode resumes, whatever comes next.
        val partway = TitleMain.pick(show(watched[0], watched[1], file(13, 1, 3, 300.0, played)), catalog(ep(1, 4, null, status = "downloading")))!!
        assertEquals("Resume S1 E3 · 20:00 left", partway.label)
        assertNull(partway.next)
        // catalogNext is unchanged: null while the next one can't play.
        assertNull(TitleMain.catalogNext(show(*watched), catalog(ep(1, 4, null, status = "downloading"))))
        assertEquals(ep(1, 4, null, status = "downloading"), TitleMain.catalogTarget(show(*watched), catalog(ep(1, 4, null, status = "downloading"))))
    }
}
