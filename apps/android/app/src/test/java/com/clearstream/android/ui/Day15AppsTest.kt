package com.clearstream.android.ui

import com.clearstream.android.api.ContinueItem
import com.clearstream.android.api.Display
import com.clearstream.android.api.DisplayNext
import com.clearstream.android.api.InventoryEpisode
import com.clearstream.android.api.LibraryFile
import com.clearstream.android.api.LibraryItem
import com.clearstream.android.api.MediaItem
import com.clearstream.android.api.NextStatus
import com.clearstream.android.api.SeriesEpisodes
import com.clearstream.android.api.Title
import kotlinx.serialization.json.Json
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * Day 15, apps team (docs/PLAY-NOW.md "Day 15: apps"): the day-14 device QA 2 findings on Android.
 * - D14-8: the phone's Home hid a Continue watching row that appeared on a refresh (HomeTab.scrollTo ran only on the TV).
 * - D14-9: one next-episode rule with the server's `next_status`: S1 E4 aired but missing, S2 E1 on the NAS. The server's
 *   `next` was S2 E1; Android said "Start over S1 E1".
 * - D14-10: the title page warmed and prefetched the largest file, not the main button's.
 * - D14-11: the stopped-screen band covered the heading's episode line while the controls showed.
 */
class Day15AppsTest {
    private val ui = "src/main/java/com/clearstream/android/ui"

    // ----- D14-8: the phone's Home scrolls up to a Continue watching row that just appeared

    private fun media(id: Long, size: Long = 100) = MediaItem(id = id, title = "Show $id", kind = "video", size = size, relPath = "Show/$id.mkv")
    private fun cont(id: Long) = ContinueItem(media(id), 300.0, 1200.0)
    private fun lib(id: Long) = LibraryItem(key = "movie:$id", kind = "movie", name = "F$id")

    @Test
    fun aContinueRowThatAppearsScrollsThePhoneUpToIt() {
        // Back to Home: the old rows (no Continue watching), so My List (item 1) is the list's first visible item.
        val before = HomeData(loading = false, myList = listOf(lib(2)), recent = listOf(lib(3)))
        val after = before.copy(continueWatching = listOf(cont(7)))
        val phone = HomeTab.scrollFor(tv = false, before = before, home = after, firstVisible = 1, offset = 0)
        println("D14-8 phone, Continue watching appeared over My List at the top: scroll to $phone (day 14: none)")
        assertEquals(0, phone)
        // Recently added at the top (no My List either): the same.
        val bare = HomeData(loading = false, recent = listOf(lib(3)))
        assertEquals(0, HomeTab.scrollFor(false, bare, bare.copy(continueWatching = listOf(cont(7))), firstVisible = 2, offset = 0))
        // A phone scrolled down by hand stays: further down, or part-way into a row.
        assertNull(HomeTab.scrollFor(false, before, after, firstVisible = 3, offset = 0))
        assertNull(HomeTab.scrollFor(false, before, after, firstVisible = 1, offset = 120))
        // The row was already there, or nothing appeared: no scroll. The first rows the page drew: nothing to compare.
        assertNull(HomeTab.scrollFor(false, after, after, firstVisible = 1, offset = 0))
        assertNull(HomeTab.scrollFor(false, before, before, firstVisible = 1, offset = 0))
        assertNull(HomeTab.scrollFor(false, null, after, firstVisible = 1, offset = 0))
        // Already in view: no scroll.
        assertNull(HomeTab.scrollFor(false, before, after, firstVisible = 0, offset = 0))
        // The TV keeps D11-3's rule.
        assertEquals(0, HomeTab.scrollFor(true, null, after, firstVisible = 2, offset = 300))
        assertNull(HomeTab.scrollFor(true, null, after, firstVisible = 0, offset = 0))
    }

    @Test
    fun homeScreenRunsTheScrollRuleOnThePhoneToo() {
        val source = File("$ui/Screens.kt").readText()
        val effect = source.substringAfter("fun HomeScreen(model: AppModel) {").substringBefore("when {")
        assertFalse("day 14: the scroll ran only on the TV", "if (tv && !home.loading)" in effect)
        assertTrue(effect, "HomeTab.scrollFor(tv, shown.value, home, list.firstVisibleItemIndex, list.firstVisibleItemScrollOffset)" in effect)
        assertTrue("the first focus is still the TV's alone", "if (tv) {" in effect)
    }

    // ----- D14-9: one next-episode rule with the server's next_status

    private val played = 1795450000.0
    private fun file(id: Long, season: Int, episode: Int, position: Double = 0.0, playedAt: Double = 0.0, size: Long = 100) =
        LibraryFile(media(id, size), season, listOf(episode), position = position, duration = 1500.0, playedAt = playedAt)
    private fun ep(season: Int, episode: Int, id: Long?, status: String = "ready") =
        InventoryEpisode(season = season, episode = episode, title = "Ep $episode", status = status, mediaIds = listOfNotNull(id))
    private fun show(vararg files: LibraryFile) = LibraryItem(key = "series:tt1", kind = "series", name = "Show",
        title = Title(id = "tt1", kind = "series", title = "Show"), files = files.toList())
    private fun catalog(vararg eps: InventoryEpisode) = SeriesEpisodes(title = Title(id = "tt1", kind = "series", title = "Show"),
        episodes = listOf(ep(1, 1, 11), ep(1, 2, 12), ep(1, 3, 13)) + eps)
    // S1 E1-E3 watched to their ends, E3 last; S2 E1 on the NAS, never played.
    private val watched = arrayOf(file(11, 1, 1, 1500.0, played - 3000), file(12, 1, 2, 1500.0, played - 1500), file(13, 1, 3, 1500.0, played))
    private val s2e1 = file(21, 2, 1)
    private fun display(state: String, mediaId: Long? = null, progress: Double? = null, next: DisplayNext? = DisplayNext(21, 2, 1)) =
        Display(title = "Show", season = 1, episode = 3, next = next, nextStatus = NextStatus(1, 4, "Ep 4", state, mediaId, progress))

    @Test
    fun aMissingEpisodeIsSaidAndTheNextOneOnTheNasPlays() {
        val item = show(*watched, s2e1)
        val list = catalog(ep(1, 4, null, status = "missing"), ep(2, 1, 21))
        assertEquals("the page asks the server about the episode after S1 E3", 13L, TitleMain.askAbout(item, list))
        val main = TitleMain.pick(item, list, after = display("missing"))!!
        println("D14-9 S1 E4 missing, S2 E1 here: '${main.label}' / ${main.next} (day 14: 'Start over S1 E1')")
        assertEquals("Play S2 E1", main.label)
        assertEquals(21L, main.file!!.media.id)
        assertEquals("S1 E4 isn't in your library yet, so Play starts S2 E1, the next one you have.", main.next)
        // Without the server's answer (an older server, a timeout) the page's list says the same.
        assertEquals("Play S2 E1", TitleMain.pick(item, list)!!.label)
        // S2 E1 not on the page's list yet (a minute old): the server's `next` names it; Play asks for its file.
        val fromServer = TitleMain.pick(show(*watched), catalog(ep(1, 4, null, status = "missing")), after = display("missing"))!!
        assertEquals("Play S2 E1", fromServer.label)
        assertNull(fromServer.file)
        assertEquals(listOf(21L), fromServer.episode!!.mediaIds)
        // Nothing after it on the NAS: day 14's "Start over S1 E1" and words. Day 16 (D15-7): the button names it and
        // plays nothing, as the TV page's (Day16AppsTest).
        val alone = TitleMain.pick(show(*watched), catalog(ep(1, 4, null, status = "missing")), after = display("missing", next = null))!!
        assertEquals("Next: S1 E4 · not downloaded", alone.label)
        assertTrue(alone.waits)
        assertEquals("S1 E4 isn't in your library yet. Get it with Get & play in Clearstream on the web.", alone.next)
    }

    @Test
    fun theServersWordDecidesDownloadingAndReady() {
        val item = show(*watched, s2e1)
        // On its way: Start over, and how far (the page's list can't say).
        val coming = TitleMain.pick(item, catalog(ep(1, 4, null, status = "downloading"), ep(2, 1, 21)), after = display("downloading", progress = 0.4))!!
        println("D14-9 S1 E4 downloading 40 %: '${coming.label}' / ${coming.next}")
        assertEquals("day 16 (D15-7): named, plays nothing", "Next: S1 E4 · downloading · 40 %", coming.label)
        assertTrue(coming.waits)
        assertEquals("S1 E4 is still downloading to your library (40 %). It plays here once finished.", coming.next)
        // The page's list (a minute old) says missing, the server says downloading: the server's word.
        val newer = TitleMain.pick(item, catalog(ep(1, 4, null, status = "missing"), ep(2, 1, 21)), after = display("downloading", progress = 0.97))!!
        assertEquals("S2 E1 would skip an episode about to arrive", "Next: S1 E4 · downloading · 97 %", newer.label)
        // Ready by the server's word, with its file: Play S1 E4.
        val ready = TitleMain.pick(item, catalog(ep(1, 4, null, status = "downloading"), ep(2, 1, 21)), after = display("ready", mediaId = 14, progress = 1.0))!!
        assertEquals("Play S1 E4", ready.label)
        assertEquals(listOf(14L), ready.episode!!.mediaIds)
        assertNull(ready.next)
        // An answer about another episode isn't taken for this one.
        val other = Display(next = DisplayNext(21, 2, 1), nextStatus = NextStatus(1, 5, "", "ready", 15, 1.0))
        assertEquals("Play S2 E1", TitleMain.pick(item, catalog(ep(1, 4, null, status = "missing"), ep(2, 1, 21)), after = other)!!.label)
        // Nothing to ask: the target is ready on the page, or a part-watched episode resumes.
        assertNull(TitleMain.askAbout(show(*watched, file(14, 1, 4)), catalog(ep(1, 4, 14))))
        assertNull(TitleMain.askAbout(show(watched[0], file(12, 1, 2, 300.0, played)), catalog(ep(1, 4, null, status = "missing"))))
    }

    @Test
    fun nextStatusDecodesFromTheServersAnswer() {
        val json = Json { ignoreUnknownKeys = true; coerceInputValues = true; explicitNulls = false }
        val body = """{"title":"Show","subtitle":"S1 · E3","kind":"series","season":1,"episode":3,
            "next":{"media_id":21,"season":2,"episode":1,"last":1,"title":"Show","subtitle":"S2 · E1"},
            "next_status":{"season":1,"episode":4,"title":null,"state":"downloading","media_id":null,"progress":0.4,"released":"2018-09-25"}}"""
        val d = json.decodeFromString(Display.serializer(), body)
        assertEquals(NextStatus(1, 4, "", "downloading", null, 0.4, "2018-09-25"), d.nextStatus)
        assertNull("an older server: no next_status", json.decodeFromString(Display.serializer(), """{"title":"Show"}""").nextStatus)
    }

    // ----- D14-10: the page warms the main button's file

    @Test
    fun thePageWarmsTheButtonsFile() {
        // E1 is the largest file; the button plays E4 (E1-E3 watched).
        val item = show(file(11, 1, 1, 1500.0, played - 3000, size = 900), watched[1], watched[2], file(14, 1, 4), s2e1)
        val main = TitleMain.pick(item, catalog(ep(1, 4, 14), ep(2, 1, 21)))!!
        val day14 = (item.resume ?: item.files.maxByOrNull { it.media.size })?.media?.id
        println("D14-10 button '${main.label}': warms ${TitleMain.warmId(main)} (day 14 warmed $day14, the largest file)")
        assertEquals("Play S1 E4", main.label)
        assertEquals(14L, TitleMain.warmId(main))
        assertEquals(11L, day14)
        // A button whose file isn't on the page: its episode's file.
        assertEquals(21L, TitleMain.warmId(TitleMain.pick(show(*watched), catalog(ep(1, 4, null, status = "missing")), after = display("missing"))))
        // A film or a point to resume is warmed before the episode list comes; a show's next episode after it.
        assertTrue(TitleMain.warmsBeforeList(lib(1), emptyList()))
        assertFalse(TitleMain.warmsBeforeList(item, emptyList()))
        assertTrue(TitleMain.warmsBeforeList(item.copy(resume = watched[2]), emptyList()))
        val source = File("$ui/DetailScreen.kt").readText()
        val effect = source.substringAfter("LaunchedEffect(item.key) {").substringBefore("fun playFile(")
        assertFalse("day 14 warmed the largest file", "maxByOrNull { it.media.size })?.media" in effect)
        assertTrue(effect, "warm(TitleMain.pick(item, list, model.home.continueWatching, afterLast))" in effect)
        assertTrue(effect, "TitleMain.warmId(main)" in effect)
    }

    // ----- D14-11: the stopped-screen band starts under the heading

    @Test
    fun theStoppedScreenBandStartsUnderTheHeading() {
        // The heading: 12 dp padding, then the 44 dp Back button or two 24 sp lines (title, episode), then 12 dp.
        val phoneHeading = 12 + maxOf(44, 2 * 24) + 12
        val top = PlayerNote.noticeTopDp(tv = false)
        println("D14-11 band top: phone $top dp (heading ends at $phoneHeading dp; day 14: 40 dp), TV ${PlayerNote.noticeTopDp(true)} dp")
        assertTrue("under the phone's heading: $top", top > phoneHeading)
        assertTrue("under the TV's heading (26 sp + 18 sp lines)", PlayerNote.noticeTopDp(tv = true) > 12 + 2 * 26 + 12)
        assertTrue("larger text moves it further down", PlayerNote.noticeTopDp(false, fontScale = 1.3f) > top)
        val source = File("$ui/PlayerScreen.kt").readText()
        val notice = source.substringAfter("// \"Started here.").substringBefore("AnimatedVisibility(")
        assertFalse("day 14: 40 dp down, across the episode line", "padding(top = 40.dp" in notice)
        assertTrue(notice, "PlayerNote.noticeTopDp(tv, LocalDensity.current.fontScale)" in notice)
    }
}
