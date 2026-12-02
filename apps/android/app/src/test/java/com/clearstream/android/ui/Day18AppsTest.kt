package com.clearstream.android.ui

import com.clearstream.android.api.ContinueItem
import com.clearstream.android.api.Display
import com.clearstream.android.api.InventoryEpisode
import com.clearstream.android.api.LibraryFile
import com.clearstream.android.api.LibraryItem
import com.clearstream.android.api.MediaItem
import com.clearstream.android.api.NextStatus
import com.clearstream.android.api.NextUp
import com.clearstream.android.api.SeriesEpisodes
import com.clearstream.android.api.Title
import com.clearstream.android.player.EndCard
import com.clearstream.android.player.PlayerState
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import com.clearstream.android.player.NextUp as PlayerNext

/**
 * Day 18 apps (docs/PLAY-NOW.md "Day 18: apps"):
 * - item 1: the TV's long OK on a Continue watching card opens the phone's menu (Hide, the title page), with Undo focused.
 * - item 2: the title page's main button says when the next episode airs and plays nothing; Start over is beside it.
 * - item 3: a close in the Up next card saves the episode's end (the web player's watchPoint), never before 85 %.
 * - item 4: Continue watching by `played_at`, as the web's continueCards (a show's point always beat its next-up entry).
 */
class Day18AppsTest {
    private val main = "src/main/java/com/clearstream/android"
    private fun media(id: Long) = MediaItem(id = id, title = "f$id.mkv", kind = "video", mime = "video/x-matroska", size = 100,
        mtime = 1.0, relPath = "Show/f$id.mkv", hasPoster = false)

    // ----- item 4

    private fun point(id: Long, at: Double, show: String? = null) = ContinueItem(media = media(id), position = 300.0,
        duration = 1500.0, playedAt = at, display = Display(title = show ?: "Film $id", kind = if (show != null) "series" else "movie",
            titleId = show?.let { "tt-$it" }))
    private fun coming(show: String, at: Double, after: Long = 23) = NextUp(title = Title(id = "tt-$show", kind = "series", title = show),
        show = show, season = 2, episode = 4, state = "missing", words = "Next: S2 E4", afterMediaId = after, playedAt = at)

    @Test fun item4AShowsLaterFinishBeatsItsOldPartWatchedPoint() {
        // S1 E5 left part-watched long ago (500); S2 E3 watched to the end later (1000), S2 E4 not on the NAS; a film at 900.
        val home = HomeData(loading = false, continueWatching = listOf(point(7, 900.0), point(15, 500.0, "Mr Halfway")),
            nextUp = listOf(coming("Mr Halfway", 1000.0)))
        assertEquals("before day 18: [7, 15]", listOf("next-up:tt-Mr Halfway", 7L), HomeTab.continueCards(home).map { it.key })
    }

    @Test fun item4TheNewerPointStillWinsAndTiesKeepTheServersOrder() {
        // The hand-off: S2 E4 played on the laptop after the finish is the show's card, and plays.
        val handoff = HomeData(loading = false, continueWatching = listOf(point(24, 3000.0, "Larkspur"), point(7, 900.0)),
            nextUp = listOf(coming("Larkspur", 2800.0), coming("Dark", 2000.0, after = 33)))
        val cards = HomeTab.continueCards(handoff)
        assertEquals(listOf(24L, "next-up:tt-Dark", 7L), cards.map { it.key })
        assertTrue(cards[0] is HomeTab.ContinueCard.Playing)
        val ties = HomeData(loading = false, continueWatching = listOf(point(1, 1000.0), point(2, 1000.0)), nextUp = listOf(coming("Q", 1000.0)))
        assertEquals("points first, in the server's order", listOf(1L, 2L, "next-up:tt-Q"), HomeTab.continueCards(ties).map { it.key })
    }

    // ----- item 3

    private val withNext = PlayerState(active = true, duration = 1500.0, next = PlayerNext(1, 2, "S1 E2", 12))

    @Test fun item3ACloseInTheUpNextCardSavesTheEnd() {
        assertEquals("before day 18: 1490.0, left for the server to move", 1500.0, EndCard.watchPoint(withNext, 1490.0, 1500.0), 0.0)
        assertTrue("the card's own time", EndCard.nextCard(withNext, 10.0))
        // Guards: before the card, mid-episode (the hand-off), no next episode, a short file, under the 85 % floor.
        assertEquals(1460.0, EndCard.watchPoint(withNext, 1460.0, 1500.0), 0.0)
        assertEquals(600.0, EndCard.watchPoint(withNext, 600.0, 1500.0), 0.0)
        assertEquals(1490.0, EndCard.watchPoint(withNext.copy(next = null), 1490.0, 1500.0), 0.0)
        assertEquals(110.0, EndCard.watchPoint(withNext, 110.0, 120.0), 0.0)
        assertEquals("125 of 130 s: 96 %, in the card", 130.0, EndCard.watchPoint(withNext, 125.0, 130.0), 0.0)
        assertEquals("never past the end", 1500.0, EndCard.watchPoint(withNext.copy(next = null), 1600.0, 1500.0), 0.0)
    }

    @Test fun item3BothSavesUseIt() {
        val c = File("$main/player/PlaybackController.kt").readText()
        val soon = c.substringAfter("private fun saveSoon(force: Boolean)").substringBefore("private fun account()")
        assertTrue(soon, "val at = EndCard.watchPoint(_state.value, position(), total)" in soon)
        val stop = c.substringAfter("private fun stopInternal(save: Boolean)").substringBefore("loadJob?.cancel()")
        assertTrue(stop, "val at = EndCard.watchPoint(_state.value, position(), total)" in stop)
    }

    // ----- item 2

    private val played = 1795450000.0
    private val today = TitleMain.epochDay(2026, 11, 24)
    private fun file(id: Long, season: Int, episode: Int, position: Double = 1500.0, playedAt: Double = 0.0) =
        LibraryFile(media(id), season, listOf(episode), position = position, duration = 1500.0, playedAt = playedAt)
    private fun ep(season: Int, episode: Int, id: Long?, status: String = "ready", released: String = "2018-09-25") =
        InventoryEpisode(season = season, episode = episode, title = "Ep $episode", status = status, mediaIds = listOfNotNull(id), released = released)
    private fun show(vararg files: LibraryFile) = LibraryItem(key = "series:tt1", kind = "series", name = "Show",
        title = Title(id = "tt1", kind = "series", title = "Show"), files = files.toList())
    private fun catalog(s2e5: InventoryEpisode) = SeriesEpisodes(title = Title(id = "tt1", kind = "series", title = "Show"),
        episodes = listOf(ep(1, 1, 11), ep(1, 2, 12), ep(2, 1, 21), ep(2, 2, 22), s2e5))
    // S1 E1-E2 and S2 E1-E2 watched to the end, S2 E2 last.
    private val watched = arrayOf(file(11, 1, 1, playedAt = played - 400), file(12, 1, 2, playedAt = played - 300),
        file(21, 2, 1, playedAt = played - 200), file(22, 2, 2, playedAt = played))

    @Test fun item2TheNextEpisodeAirsLaterTheMainButtonSaysWhenAndPlaysNothing() {
        val m = TitleMain.pick(show(*watched), catalog(ep(2, 3, null, status = "upcoming", released = "2099-03-04")), today = today)!!
        assertEquals("before day 18: Start over S1 E1, enabled", "S2 E3 airs Mar 4, 2099", m.label)
        assertTrue("disabled: it plays nothing", m.waits)
        assertNull(m.file)
        assertEquals("S2 E3 hasn't aired yet: it airs on Mar 4, 2099. Start over plays the show again from S1 E1.", m.next)
        val start = m.start!!
        assertEquals(listOf("Start over", 11L, false), listOf(start.label, start.file?.media?.id, start.resumes))
        // The page draws it beside the main button, and its press plays S1 E1 from its start.
        val page = File("$main/ui/DetailScreen.kt").readText().substringAfter("fun DetailScreen(").substringBefore("object TitleMain")
        assertTrue(page, "main?.start?.takeIf { !checking }?.let { s ->" in page)
        assertTrue(page, "playFile(s.file, startAt = if (s.resumes) null else 0.0, episode = s.episode)" in page)
        assertTrue("the main button is disabled while it waits", "enabled = !checking && main?.waits != true" in page)
        // The season shown is the one that airs.
        assertEquals(2, TitleSeason.opening(null, m, null, listOf(1, 2)))
    }

    @Test fun item2TheServersWordAndItsDateAndAPartWatchedFirstEpisode() {
        // The page's list says nothing of a date; the server's next_status says upcoming, tomorrow.
        val said = Display(title = "Show", season = 2, episode = 2,
            nextStatus = NextStatus(2, 3, "Ep 3", "upcoming", null, null, released = "2026-11-25"))
        val m = TitleMain.pick(show(*watched), catalog(ep(2, 3, null, status = "missing", released = "")), after = said, today = today)!!
        assertEquals("S2 E3 airs tomorrow", m.label)
        // S1 E1 part-watched: "Resume S1 E1" beside it, from its point.
        val part = watched.copyOf().also { it[0] = file(11, 1, 1, position = 400.0, playedAt = played - 400) }
        val r = TitleMain.pick(show(*part), catalog(ep(2, 3, null, status = "upcoming", released = "2026-11-27")), today = today)!!
        assertEquals("S2 E3 airs in 3 days", r.label)
        assertEquals(listOf("Resume S1 E1", true), listOf(r.start?.label, r.start?.resumes))
        assertEquals("S2 E3 hasn't aired yet: it airs in 3 days. Resume plays S1 E1 from 6:40.", r.next)
    }

    @Test fun item2GuardsAReadyNextEpisodeAndAnEpisodeInProgressAreAsBefore() {
        val ready = TitleMain.pick(show(*watched, file(23, 2, 3, position = 0.0)), catalog(ep(2, 3, 23)), today = today)!!
        assertEquals("Play S2 E3", ready.label)
        assertNull(ready.start)
        assertFalse(ready.waits)
        // The hand-off's point: S2 E2 at 5:00 resumes, whatever comes next.
        val going = watched.copyOf().also { it[3] = file(22, 2, 2, position = 300.0, playedAt = played) }
        val r = TitleMain.pick(show(*going), catalog(ep(2, 3, null, status = "upcoming", released = "2099-03-04")), today = today)!!
        assertEquals("Resume S2 E2 · 20:00 left", r.label)
        assertNull(r.start)
    }

    @Test fun item2TheWordsByDate() {
        val w = { released: String -> TitleMain.airs(2, 5, released, today) }
        assertEquals(TitleMain.Airs("S2 E5 airs today", "S2 E5 hasn't aired yet: it airs today."), w("2026-11-24"))
        assertEquals("S2 E5 airs Jan 2, 2027", w("2027-01-02T00:00:00").label)
        assertEquals("S2 E5 hasn't aired yet", w("").label)
        assertEquals("a date gone by: no date said", "S2 E5 hasn't aired yet", w("2026-11-01").label)
        assertEquals(0L, TitleMain.epochDay(1970, 1, 1))
        assertEquals(20416L, TitleMain.epochDay(2025, 11, 24))
    }

    // ----- item 1

    @Test fun item1TheTvsLongOkOpensTheMenuWithHideAndUndoTakesTheFocus() {
        val screens = File("$main/ui/Screens.kt").readText()
        val row = screens.substringAfter("CardRow(HomeTab.CONTINUE").substringBefore("val noContinue")
        assertTrue("one long press for the phone and the TV (it opened the title page on the TV)", "val longPress: () -> Unit = { menuFor = card.key }" in row)
        assertFalse("if (tv) ({ page?.invoke() })" in row)
        val menu = screens.substringAfter("private fun ContinueMenu(").substringBefore("private fun HomeRows(")
        // Day 19 (item 4): on every device now, touch too (Day19AppsTest).
        assertTrue("the TV's focus goes into the menu", "LaunchedEffect(Unit) { delay(50); runCatching { firstItem.requestFocus() } }" in menu)
        assertTrue("Hide is its first item", "Text(HomeTab.HIDE) }, onClick = { close(); hide() }, modifier = Modifier.focusRequester(firstItem)" in menu)
        assertTrue("and the title page its second", "HomeTab.TITLE_PAGE" in menu)
        val bar = screens.substringAfter("private fun HideBar(").substringBefore("private fun ContinueMenu(")
        assertTrue("Undo takes the TV's focus", "if (refocus != null && note.undo != null) runCatching { undoFocus.requestFocus() }" in bar)
        // Day 18 Android TV (D18-2 device check): before done(), which removes the bar and cancelled the later refocus.
        assertTrue("then the first card, not nowhere", "if (undoFocused && refocus != null) refocus()\n        done()" in bar)
        assertTrue("refocus only on the TV", "refocus = if (tv) ({ runCatching { first.requestFocus() } }) else null" in screens)
        // The Hide itself is day 17's (the server first, then the row; Undo restores), the same on the TV.
        assertTrue("model.hideContinue(card)" in row)
    }
}
