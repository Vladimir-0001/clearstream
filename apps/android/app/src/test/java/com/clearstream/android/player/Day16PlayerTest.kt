package com.clearstream.android.player

import com.clearstream.android.api.ApiClient
import com.clearstream.android.api.ContinueItem
import com.clearstream.android.api.Display
import com.clearstream.android.api.DisplayNext
import com.clearstream.android.api.LibraryFile
import com.clearstream.android.api.LibraryItem
import com.clearstream.android.api.MediaItem
import com.clearstream.android.api.MemoryCookieStore
import com.clearstream.android.api.NextStatus
import com.clearstream.android.api.Title
import com.clearstream.android.ui.TitleMain
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * Day 16, Android player team (docs/PLAY-NOW.md "Day 16: Android player"): the day-16 device QA findings.
 * - D16-1: Up next read only `next`: with S1 E4 downloading and playable (`media_id`) and S2 E1 on the NAS, the countdown
 *   said "Next Episode · S2 E1" and autoplayed it, skipping S1 E4 (phone and TV).
 * - D16-2: S1 E4 missing, S2 E1 on the NAS: the end card flashed and S2 E1 autoplayed; S2 E4 missing with nothing after
 *   it: "End of this episode" alone.
 * - D16-7(a): the title page's main button was enabled for ~0.25 s before the episode list came.
 */
class Day16PlayerTest {
    private val json = ApiClient("https://nas", MemoryCookieStore()).json
    private val main = "src/main/java/com/clearstream/android"

    // S1 E3 (id 19) plays; S2 E1 (id 9) is the next file on the NAS, which `next` names in every case below.
    private val s2e1 = DisplayNext(9, 2, 1, 1, "Mr Halfway", "S2 · E1 · Who's There")
    private fun shown(state: String, mediaId: Long? = null, progress: Double? = null, next: DisplayNext? = s2e1) =
        Display(title = "Mr Halfway", kind = "series", season = 1, episode = 3, next = next,
            nextStatus = NextStatus(1, 4, "Four", state, mediaId, progress))
    private val e3 = PlayRequest(MediaItem(19, "Mr Halfway", "video"), "Mr Halfway", "S1 E3", season = 1, episode = 3)
    private fun playing(word: NextWord?, duration: Double = 270.0, position: Double = 255.0) =
        PlayerState(active = true, request = e3, duration = duration, position = position, next = word?.next, nextWords = word?.words)

    // ----- D16-1: a playable download is Next, countdown and autoplay included, with its progress

    @Test fun aPlayableDownloadIsTheNextEpisodeNotTheNextFileOnTheNas() {
        // The server's answer as device QA's proxy logged it (pack S1 E3 end, S1 E4 40 % and playable).
        val d = json.decodeFromString(Display.serializer(),
            """{"title":"Mr Halfway","kind":"series","title_id":"tt8100001","season":1,"episode":3,
               "next":{"media_id":9,"season":2,"episode":1,"last":1,"title":"Mr Halfway","subtitle":"S2 · E1 · Who's There"},
               "next_status":{"season":1,"episode":4,"title":"Four","state":"downloading","media_id":20,"progress":0.4,"released":"2018-10-04"}}""")
        val word = statusNext(d, 19)!!
        println("D16-1 S1 E4 downloading 40 %, playable: Next ${word.next}, words \"${word.words}\" (day 15: Next S2 E1, no words)")
        assertEquals(NextUp(1, 4, "Four", 20, downloading = true), word.next)
        assertEquals("S1 E4 · Four · still downloading… 40% so far", word.words)
        // The countdown and the end card offer it, and nothing else: one Next, the one the card names.
        val state = playing(word, position = 255.0)
        assertTrue(EndCard.nextCard(state, 15.0))
        assertFalse("words alone are for a next episode that can't play", EndCard.waitCard(state, 15.0))
        val end = state.copy(position = 270.0, ended = true, atEnd = true)
        assertEquals(listOf(EndCard.Button.NEXT, EndCard.Button.AGAIN, EndCard.Button.CLOSE), EndCard.buttons(end))
        assertEquals("the end card says how far it is, beside its Next", word.words, EndCard.onItsWay(end))
        // No progress said (none known): the words claim none.
        assertEquals("S1 E4 · Four · still downloading…", statusNext(shown("downloading", 20), 19)!!.words)
        assertEquals("S1 E4 · still downloading… 7% so far",
            statusNext(shown("downloading", 20, 0.07).copy(nextStatus = NextStatus(1, 4, "", "downloading", 20, 0.07)), 19)!!.words)
    }

    @Test fun aDownloadThisAccountCantPlayIsWordsAloneWithNoAutoplayPastIt() {
        val word = statusNext(shown("downloading", mediaId = null, progress = 0.4), 19)!!
        assertNull("no Next: S2 E1 isn't offered past it", word.next)
        assertEquals("S1 E4 is still downloading to your library… 40% so far. It plays here once finished.", word.words)
        val state = playing(word)
        assertFalse("no countdown", EndCard.nextCard(state, 15.0))
        assertTrue("its words in the countdown's place", EndCard.waitCard(state, 15.0))
        assertEquals(listOf(EndCard.Button.AGAIN, EndCard.Button.CLOSE), EndCard.buttons(state.copy(atEnd = true)))
        assertFalse("the bar's Next too", EndCard.barNext(state))
        // A `media_id` naming this very file is no Next either.
        assertNull(statusNext(shown("downloading", mediaId = 19), 19)!!.next)
    }

    // ----- D16-2: a missing episode stops the countdown, at any length, and says how to get it

    @Test fun aMissingEpisodeIsNeverAutoplayedPastAndIsSaidAtAnyLength() {
        val word = statusNext(shown("missing"), 19)!!
        assertNull("S2 E1 is on the NAS, but S1 E4 comes first", word.next)
        assertEquals("S1 E4 isn't in your library yet. Get it with Get & play in Static on the web.", word.words)
        // Device QA's 20 s episode: no countdown card (the 120 s rule stays), but the end card says it.
        val short = playing(word, duration = 20.0, position = 20.0).copy(ended = true, atEnd = true)
        println("D16-2 20 s episode, S1 E4 missing: end card \"${EndCard.onItsWay(short)}\" buttons ${EndCard.buttons(short)}")
        assertTrue(EndCard.shows(short))
        assertEquals(word.words, EndCard.onItsWay(short))
        assertEquals(listOf(EndCard.Button.AGAIN, EndCard.Button.CLOSE), EndCard.buttons(short))
        assertFalse(EndCard.waitCard(playing(word, duration = 20.0, position = 5.0), 15.0))
        // A long one: its words in the last 20 s, never with a countdown; gone once the end card shows.
        val long = playing(word, duration = 1500.0, position = 1490.0)
        assertTrue(EndCard.waitCard(long, 10.0))
        assertFalse(EndCard.waitCard(long, 25.0))
        assertFalse(EndCard.waitCard(long.copy(atEnd = true), 0.0))
        assertFalse(EndCard.nextCard(long, 10.0))
        // S2 E3 -> S2 E4 missing, nothing after it (`next` null): the end card says it too, not "End of this episode" alone.
        val last = statusNext(shown("missing", next = null).copy(season = 2, nextStatus = NextStatus(2, 4, "", "missing")), 19)!!
        assertEquals("S2 E4 isn't in your library yet. Get it with Get & play in Static on the web.", last.words)
    }

    @Test fun readyNotAiredAndOlderServersKeepTheServersNext() {
        // The family's binge path: S1 E4 on the NAS plays next as before (`next`; next_status adds nothing).
        assertNull(statusNext(shown("ready", 20, 1.0, next = DisplayNext(20, 1, 4, 4, "Mr Halfway", "S1 · E4 · Four")), 19))
        assertEquals(NextUp(1, 4, "Four", 20), serverNext(DisplayNext(20, 1, 4, 4, "Mr Halfway", "S1 · E4 · Four"), 19))
        assertNull("not aired yet: as before", statusNext(shown("upcoming"), 19))
        assertNull("no air date: as before", statusNext(shown("unknown"), 19))
        assertNull("the show's last episode", statusNext(Display(title = "X", next = null), 19))
        val older = json.decodeFromString(Display.serializer(), """{"title":"Larkspur","next":{"media_id":13,"season":1,"episode":4}}""")
        assertNull("an older server (no next_status): its next", statusNext(older, 12))
        assertNull("no answer", statusNext(null, 12))
    }

    @Test fun theControllerAsksNextStatusFirstAndAutoplaysOnlyANext() {
        val source = File("$main/player/PlaybackController.kt").readText()
        val find = source.substringAfter("private suspend fun findNext(").substringBefore("fun playNext(")
        assertTrue(find, find.indexOf("statusNext(shown, request.media.id)") in 0 until find.indexOf("serverNext(shown?.next"))
        assertTrue(find, "it.copy(next = word.next, nextWords = word.words)" in find)
        assertTrue("a ready next clears the old words", "it.copy(next = next, nextWords = null)" in find)
        val ended = source.substringAfter("private fun onEnded()").substringBefore("// ----- Stopping")
        assertTrue(ended, "val automatic = s.next != null && graph.settings.autoplayNext" in ended)
        assertTrue(ended, "(request.onItsWay != null || s.nextWords != null)" in ended)
        assertTrue(source, "nextAgainTick(at)" in source.substringAfter("private fun startTicker()").substringBefore("private fun saveSoon("))
        val screen = File("$main/ui/PlayerScreen.kt").readText()
        assertTrue(screen, "if (EndCard.waitCard(state, left)) state.nextWords?.let" in screen)
        assertTrue(screen, "state.nextWords?.takeIf { next.downloading }" in screen)
    }

    @Test fun theWordsAreAskedAgainAsTheEndNears() {
        val waiting = playing(statusNext(shown("downloading", null, 0.4), 19))
        assertTrue(EndCard.asksAgain(waiting, 45.0, 30_000))
        assertFalse("not yet 30 s since the last ask", EndCard.asksAgain(waiting, 45.0, 29_000))
        assertFalse("too early", EndCard.asksAgain(waiting, 80.0, 60_000))
        assertFalse("at the end, onEnded asks", EndCard.asksAgain(waiting.copy(atEnd = true), 0.0, 60_000))
        assertFalse("no words, nothing to ask", EndCard.asksAgain(playing(null), 45.0, 60_000))
        assertTrue("a playable download's progress too", EndCard.asksAgain(playing(statusNext(shown("downloading", 20, 0.4), 19)), 30.0, 30_000))
    }

    // ----- D16-3: the TV skip was the sound device's clock; the player now says when the film outruns the wall

    @Test fun theClockCheckSaysWhenTheFilmRunsFasterThanTheWall() {
        // Device QA, run 2 on the TV emulator: 158.0 at the first frame, 176.8 ten seconds later (no jump, no sound error).
        val clock = ClockCheck(windowMs = 10_000)
        assertNull("the first tick starts the window", clock.tick(0, 158.0, playing = true, speed = 1f))
        assertNull(clock.tick(5_000, 167.4, playing = true, speed = 1f))
        val rate = clock.tick(10_000, 176.8, playing = true, speed = 1f)!!
        println("D16-3 clock rate on the TV emulator's skip: ${"%.2f".format(rate)} (fast from ${ClockCheck.FAST})")
        assertTrue(rate >= ClockCheck.FAST)
        // A normal run (run 1: 22 s of film in 23 s), and Speed 1.5 played at 1.5: not fast.
        assertEquals(1.0, clock.tick(20_000, 186.8, playing = true, speed = 1f)!!, 0.001)
        val faster = ClockCheck(windowMs = 5_000)
        faster.tick(0, 0.0, playing = true, speed = 1.5f)
        assertEquals(1.0, faster.tick(5_000, 7.5, playing = true, speed = 1.5f)!!, 0.001)
        // A pause or a jump (a seek: onPositionDiscontinuity) starts it again: a 10 s skip ahead is no clock.
        faster.tick(6_000, 9.0, playing = false, speed = 1.5f)
        assertNull(faster.tick(7_000, 9.0, playing = true, speed = 1f))
        faster.reset()
        assertNull(faster.tick(8_000, 20.0, playing = true, speed = 1f))
        assertEquals(1.0, faster.tick(13_000, 25.0, playing = true, speed = 1f)!!, 0.001)
        val source = File("$main/player/PlaybackController.kt").readText()
        assertTrue("addAnalyticsListener(PlayLog)" in source)
        assertTrue("PlayLog.tick(SystemClock.elapsedRealtime(), at, player.isPlaying, player.playbackParameters.speed)" in source)
        assertTrue("clock.reset()" in File("$main/player/PlayLog.kt").readText().substringAfter("fun onPositionDiscontinuity("))
    }

    // ----- D16-7(a): the main button waits for the episode list too

    private fun media(id: Long) = MediaItem(id = id, title = "Show $id", kind = "video", size = 100, relPath = "Show/$id.mkv")
    private fun file(id: Long, episode: Int, position: Double = 0.0) = LibraryFile(media(id), 1, listOf(episode), position = position, duration = 1500.0)
    private val show = LibraryItem(key = "series:tt1", kind = "series", name = "Show", title = Title(id = "tt1", kind = "series", title = "Show"),
        files = listOf(file(11, 1, 1500.0), file(12, 2)))

    @Test fun theMainButtonWaitsForTheEpisodeListUnlessItResumes() {
        assertTrue(TitleMain.waitsForList(show, emptyList()))
        val before = TitleMain.held(TitleMain.pick(show, null), checking = TitleMain.waitsForList(show, emptyList()))
        println("D16-7 before the episode list: \"${before?.label}\" (day 15: \"${TitleMain.pick(show, null)?.label}\", enabled)")
        assertEquals(TitleMain.CHECKING, before?.label)
        // The hand-off's Resume needs no list: one press, at once (Continue watching -> title page -> Resume).
        val resuming = show.copy(resume = file(12, 2, 600.0))
        assertFalse(TitleMain.waitsForList(resuming, emptyList()))
        assertTrue(TitleMain.pick(resuming, null)!!.label.startsWith("Resume"))
        val part = ContinueItem(media(13), 300.0, 1500.0, Display(title = "Show", titleId = "tt1", season = 1, episode = 3))
        assertFalse("a part from Continue watching", TitleMain.waitsForList(show.copy(files = emptyList()), listOf(part)))
        assertFalse("a film", TitleMain.waitsForList(show.copy(kind = "movie"), emptyList()))
        assertFalse("a show the catalog doesn't know (no list asked)", TitleMain.waitsForList(show.copy(title = null), emptyList()))
        val page = File("$main/ui/DetailScreen.kt").readText()
        // From the first frame (the day-15 hold's `checking`, set again with the list in one go: Day15ReviewTest).
        assertTrue(page, "var checking by remember(item.key) { mutableStateOf(TitleMain.waitsForList(item, model.home.continueWatching)) }" in page)
        assertTrue(page, "TitleMain.held(main, checking)" in page)
        assertTrue(page, "enabled = !checking && main?.waits != true" in page)
    }
}
