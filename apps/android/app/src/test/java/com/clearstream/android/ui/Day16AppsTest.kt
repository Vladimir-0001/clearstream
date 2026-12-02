package com.clearstream.android.ui

import com.clearstream.android.api.Display
import com.clearstream.android.api.DisplayNext
import com.clearstream.android.api.InventoryEpisode
import com.clearstream.android.api.LibraryFile
import com.clearstream.android.api.LibraryItem
import com.clearstream.android.api.MediaItem
import com.clearstream.android.api.NextStatus
import com.clearstream.android.api.SeriesEpisodes
import com.clearstream.android.api.Title
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * Day 16, apps team (docs/PLAY-NOW.md "Day 16: apps"): the day-15 device QA findings on Android.
 * - D15-5 (phone): a new Continue watching card came in at the front, but the row kept its sideways scroll on the old
 *   card (a keyed LazyRow follows its first visible card), so the new card sat off the left edge.
 * - D15-6: the season tabs opened on the resume's season, else Season 1, not on the main button's episode's season.
 * - D15-7: with the next episode still downloading, Android said "Start over S1 E1" while the TV page named S1 E4, and
 *   neither played a download the server says this account may play now (the web's Up next does).
 */
class Day16AppsTest {
    private val ui = "src/main/java/com/clearstream/android/ui"

    // ----- D15-5: a card that comes in at the front of a row at its start shows

    @Test
    fun aNewCardAtTheFrontOfARowAtItsStartShows() {
        val before = listOf<Any>(77L) // the row showed one card, "Sandbox HEVC Film", at its start
        val now = listOf<Any>(13L, 77L) // "Mr Halfway S1 E3" came in at the front
        // The row's state followed the old card's key (index 1, offset 0), or hasn't yet (index 0).
        val followed = HomeTab.rowScroll(before, now, firstVisible = 1, offset = 0)
        println("D15-5 new Continue watching card at the front: scroll to $followed (day 15: none, the old card stayed first)")
        assertEquals(0, followed)
        assertEquals(0, HomeTab.rowScroll(before, now, firstVisible = 0, offset = 0))
        // Two new cards: the old one is third.
        assertEquals(0, HomeTab.rowScroll(listOf(5L, 6L), listOf(1L, 2L, 5L, 6L), firstVisible = 2, offset = 0))
        // A row scrolled sideways by hand stays: further along, or part-way into a card.
        assertNull(HomeTab.rowScroll(listOf(5L, 6L, 7L), listOf(1L, 5L, 6L, 7L), firstVisible = 2, offset = 0))
        assertNull(HomeTab.rowScroll(before, now, firstVisible = 1, offset = 40))
        // Nothing came in front, the old first card is gone (the row keeps its place: the new first shows), or the first
        // cards the row drew: nothing to do.
        assertNull(HomeTab.rowScroll(now, listOf<Any>(13L, 77L, 90L), firstVisible = 0, offset = 0))
        assertNull(HomeTab.rowScroll(before, listOf<Any>(13L), firstVisible = 0, offset = 0))
        assertNull(HomeTab.rowScroll(null, now, firstVisible = 0, offset = 0))
        assertNull(HomeTab.rowScroll(before, emptyList(), firstVisible = 0, offset = 0))
    }

    @Test
    fun everyCardRowRunsTheRule() {
        val source = File("$ui/Components.kt").readText()
        val row = source.substringAfter("fun <T> CardRow(").substringBefore("fun Loading(")
        assertTrue(row, "LazyRow(\n            state = row," in row)
        assertTrue(row, "LaunchedEffect(keys) {" in row)
        assertTrue(row, "HomeTab.rowScroll(shown.value, keys, row.firstVisibleItemIndex, row.firstVisibleItemScrollOffset)" in row)
        assertTrue("the keys stay (they keep each card's state)", "items(items.size, key = { key(items[it]) })" in row)
    }

    // ----- shows: S1 E1-E3 watched to their ends (E3 last), S2 E1 on the NAS, S3 listed

    private val played = 1795450000.0
    private fun media(id: Long) = MediaItem(id = id, title = "Show $id", kind = "video", size = 100, relPath = "Show/$id.mkv")
    private fun file(id: Long, season: Int, episode: Int, position: Double = 0.0, playedAt: Double = 0.0) =
        LibraryFile(media(id), season, listOf(episode), position = position, duration = 1500.0, playedAt = playedAt)
    private fun ep(season: Int, episode: Int, id: Long?, status: String = "ready", released: String = "") =
        InventoryEpisode(season = season, episode = episode, title = "Ep $episode", status = status, mediaIds = listOfNotNull(id), released = released)
    private fun show(vararg files: LibraryFile, resume: LibraryFile? = null) = LibraryItem(key = "series:tt1", kind = "series", name = "Show",
        title = Title(id = "tt1", kind = "series", title = "Show"), files = files.toList(), resume = resume)
    private fun catalog(vararg eps: InventoryEpisode) = SeriesEpisodes(title = Title(id = "tt1", kind = "series", title = "Show"),
        episodes = listOf(ep(1, 1, 11), ep(1, 2, 12), ep(1, 3, 13)) + eps + listOf(ep(3, 1, null, status = "missing")))
    private val watched = arrayOf(file(11, 1, 1, 1500.0, played - 3000), file(12, 1, 2, 1500.0, played - 1500), file(13, 1, 3, 1500.0, played))
    private val s2e1 = file(21, 2, 1)
    private fun display(state: String, mediaId: Long? = null, progress: Double? = null, next: DisplayNext? = DisplayNext(21, 2, 1)) =
        Display(title = "Show", season = 1, episode = 3, next = next, nextStatus = NextStatus(1, 4, "Ep 4", state, mediaId, progress))
    private fun seasons(list: SeriesEpisodes) = list.episodes.map { it.season }.filter { it > 0 }.distinct().sorted()

    // ----- D15-6: the season tabs open on the main button's season

    @Test
    fun theTabsOpenOnTheSeasonOfTheEpisodeTheButtonIsAbout() {
        // S2 E1 watched to its end, nothing to resume (Continue watching drops it): "Play S2 E2", Season 2.
        val s2 = catalog(ep(1, 4, 14), ep(2, 1, 21), ep(2, 2, 22))
        val item = show(*watched, file(14, 1, 4, 1500.0, played + 10), file(21, 2, 1, 1500.0, played + 20), file(22, 2, 2))
        val main = TitleMain.pick(item, s2)!!
        assertEquals("Play S2 E2", main.label)
        val opened = TitleSeason.opening(null, main, item.resume, seasons(s2))
        println("D15-6 button '${main.label}': tabs open on Season $opened (day 15: Season 1, the first)")
        assertEquals(2, opened)
        // S1 E4 missing, Play starts S2 E1: Season 2.
        val missing = catalog(ep(1, 4, null, status = "missing"), ep(2, 1, 21))
        val instead = TitleMain.pick(show(*watched, s2e1), missing, after = display("missing"))!!
        assertEquals("Play S2 E1", instead.label)
        assertEquals(2, TitleSeason.opening(null, instead, null, seasons(missing)))
        // S1 E4 on its way, named by the button: Season 1.
        val coming = catalog(ep(1, 4, null, status = "downloading"), ep(2, 1, 21))
        assertEquals(1, TitleSeason.opening(null, TitleMain.pick(show(*watched, s2e1), coming, after = display("downloading"))!!, null, seasons(coming)))
        // A tab the viewer picked stays; a resume still opens on its season; nothing at all: the first.
        assertEquals(3, TitleSeason.opening(3, main, null, seasons(s2)))
        assertEquals(2, TitleSeason.opening(null, null, file(21, 2, 1, 300.0), listOf(1, 2)))
        assertEquals(1, TitleSeason.opening(null, null, null, listOf(1, 2)))
        assertNull(TitleSeason.opening(null, null, null, emptyList()))
    }

    @Test
    fun thePageUsesTheRule() {
        val source = File("$ui/DetailScreen.kt").readText()
        assertTrue("val shownSeason = TitleSeason.opening(season, main, resume, seasons)" in source)
        assertFalse("day 15: the resume's season, else the first", "season ?: resume?.season ?: seasons.firstOrNull()" in source)
        assertTrue("a tab press is the viewer's pick", "Focusable(onClick = { season = s }" in source)
    }

    // ----- D15-7: the next episode still downloading

    @Test
    fun aDownloadThisAccountMayPlayNowPlaysWhatHasArrived() {
        val item = show(*watched, s2e1)
        val list = catalog(ep(1, 4, null, status = "downloading"), ep(2, 1, 21))
        val now = TitleMain.pick(item, list, after = display("downloading", mediaId = 14, progress = 0.4))!!
        println("D15-7 S1 E4 downloading 40 %, playable now: '${now.label}' / ${now.next} (day 15: 'Start over S1 E1')")
        assertEquals("Play S1 E4", now.label)
        assertFalse(now.waits)
        assertNull("the library lists no file for a download: Play asks for it", now.file)
        assertEquals(listOf(14L), now.episode!!.mediaIds)
        assertEquals("S1 E4 is still downloading to your library (40 %). You can watch what has downloaded so far.", now.next)
        assertEquals("the page warms S1 E4's file", 14L, TitleMain.warmId(now))
        // While the server's word is on its way, the hold still says "Checking…" (day 15 review fix, unchanged).
        assertEquals("Checking…", TitleMain.held(TitleMain.pick(item, list), checking = true)!!.label)
    }

    @Test
    fun nothingToPlayOfItNamesItAndPlaysNothing() {
        val item = show(*watched, s2e1)
        val list = catalog(ep(1, 4, null, status = "downloading"), ep(2, 1, 21))
        // Another account's download (no media_id), or no answer (the list never has one for a download).
        val hidden = TitleMain.pick(item, list, after = display("downloading", progress = 0.4))!!
        println("D15-7 S1 E4 downloading, not playable: '${hidden.label}' / ${hidden.next} (day 15: 'Start over S1 E1')")
        assertEquals("Next: S1 E4 · downloading · 40 %", hidden.label)
        assertTrue(hidden.waits)
        assertNull(hidden.file)
        assertNull("nothing warmed", TitleMain.warmId(hidden))
        assertEquals("S1 E4 is still downloading to your library (40 %). It plays here once finished.", hidden.next)
        assertEquals("Next: S1 E4 · downloading", TitleMain.pick(item, list)!!.label)
        // Missing with nothing after it on the NAS: named, with how to get it.
        val alone = TitleMain.pick(show(*watched), catalog(ep(1, 4, null, status = "missing")), after = display("missing", next = null))!!
        assertEquals("Next: S1 E4 · not downloaded", alone.label)
        assertEquals("S1 E4 isn't in your library yet. Get it with Get & play in Clearstream on the web.", alone.next)
        // The page disables such a button (TV focus still lands on it), and the hold stays as it was.
        val source = File("$ui/DetailScreen.kt").readText()
        val button = source.substringAfter("if (mainLabel != null) CsButton(").substringBefore("\n                    //")
        assertTrue(button, "enabled = !checking && main?.waits != true" in button)
    }

    @Test
    fun theOtherNextEpisodeCasesStayAsTheyWere() {
        val item = show(*watched, s2e1)
        // Missing, S2 E1 on the NAS: day 15's "Play S2 E1".
        val missing = TitleMain.pick(item, catalog(ep(1, 4, null, status = "missing"), ep(2, 1, 21)), after = display("missing"))!!
        assertEquals("Play S2 E1", missing.label)
        assertEquals(21L, missing.file!!.media.id)
        // Ready by the server's word: Play S1 E4 (Up next's next episode).
        val ready = TitleMain.pick(item, catalog(ep(1, 4, null, status = "downloading"), ep(2, 1, 21)), after = display("ready", mediaId = 14, progress = 1.0))!!
        assertEquals("Play S1 E4", ready.label)
        assertNull(ready.next)
        // Not aired yet: day 18 (item 2) says when, plays nothing, and Start over S1 E1 is beside it (day 14's was the main).
        val upcoming = TitleMain.pick(show(*watched), catalog(ep(1, 4, null, status = "upcoming", released = "2026-12-01T00:00:00")),
            today = TitleMain.epochDay(2026, 11, 24))!!
        assertEquals("S1 E4 airs Dec 1, 2026", upcoming.label)
        assertTrue(upcoming.waits)
        assertEquals(11L, upcoming.start?.file?.media?.id)
        // A point to resume (the hand-off's resume point): Resume, whatever comes next.
        val point = file(21, 2, 1, 300.0, played + 50)
        val resumed = TitleMain.pick(show(*watched, point, resume = point), catalog(ep(1, 4, null, status = "downloading"), ep(2, 1, 21)),
            after = display("downloading", progress = 0.4))!!
        assertEquals("Resume S2 E1 · 20:00 left", resumed.label)
        assertFalse(resumed.waits)
        assertNull(resumed.next)
    }
}
