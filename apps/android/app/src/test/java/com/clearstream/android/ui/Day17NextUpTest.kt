package com.clearstream.android.ui

import com.clearstream.android.api.ContinueItem
import com.clearstream.android.api.Display
import com.clearstream.android.api.MediaItem
import com.clearstream.android.api.NextUp
import com.clearstream.android.api.Title
import kotlinx.serialization.builtins.ListSerializer
import kotlinx.serialization.json.Json
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * Day 17 apps, item 1 (docs/PLAY-NOW.md "Day 17: apps"): Home shows `GET /api/playback/next-up` (docs/EPISODES.md "Day
 * 16: the next episode in Continue watching"). After S2 E3 was watched to the end with S2 E4 not on the NAS, the web
 * showed "Next: S2 E4 · Not on your NAS yet"; the phone and the TV showed nothing. Now the row has that card, which opens
 * the show's title page; its second line says where to get it (the apps don't download, D15-7).
 */
class Day17NextUpTest {
    private val main = "src/main/java/com/clearstream/android"
    private val json = Json { ignoreUnknownKeys = true; coerceInputValues = true; explicitNulls = false } // ApiClient.json

    private fun media(id: Long) = MediaItem(id = id, title = "f$id.mkv", kind = "video", mime = "video/x-matroska", size = 1,
        mtime = 1.0, relPath = "f$id.mkv", hasPoster = false)

    private fun point(id: Long, at: Double, show: String? = null) = ContinueItem(media = media(id), position = 300.0,
        duration = 1500.0, playedAt = at, display = Display(title = show ?: "Film $id", kind = if (show != null) "series" else "movie",
            titleId = show?.let { "tt-$it" }))

    private fun upcoming(show: String, at: Double, state: String = "missing", status: String = "Not on your NAS yet") = NextUp(
        title = Title(id = "tt-$show", kind = "series", title = show), show = show, season = 2, episode = 4, state = state,
        words = "Next: S2 E4", statusWords = status, afterMediaId = 23, playedAt = at)

    // The server's answer (app/routers/playback.py NextUp), as the web reads it.
    private val body = """[{"title":{"id":"tt8100002","kind":"series","title":"Larkspur","year":"2018","description":"",
        "poster":null,"backdrop":"b.jpg","rating":"8.4","runtime":"30 min","genres":["Comedy"],"cast":[],"directors":[],
        "episodes":[]},"show":"Larkspur","season":2,"episode":4,"episode_title":"Naranja","state":"missing","progress":null,
        "released":"2019-04-21","words":"Next: S2 E4 · Naranja","status_words":"Not on your NAS yet","after_media_id":23,
        "played_at":1000.5,"display":{"title":"Larkspur","subtitle":"S2 E3 · Wolves","kind":"series","title_id":"tt8100002"}}]"""

    @Test fun theServersNextUpEntryParsesAndIsACardThatSaysWhereToGetIt() {
        val u = json.decodeFromString(ListSerializer(NextUp.serializer()), body).single()
        assertEquals(listOf("tt8100002", "Next: S2 E4 · Naranja", "missing"), listOf(u.title?.id, u.words, u.state))
        assertEquals(23L, u.afterMediaId)
        val home = HomeData(loading = false, continueWatching = listOf(point(7, 900.0)), nextUp = listOf(u))
        val cards = HomeTab.continueCards(home)
        // Before day 17 the row was the one film: the phone had no card for Larkspur at all.
        assertEquals("newest finish first", listOf("next-up:tt8100002", 7L), cards.map { it.key })
        assertEquals("Not on your NAS yet. Get it with Get & play in Clearstream on the web.", HomeTab.nextUpNote(u))
    }

    @Test fun theWordsSayOnlyWhatIsHappening() {
        assertEquals("Airs Mar 4, 2099", HomeTab.nextUpNote(upcoming("A", 1.0, "upcoming", "Airs Mar 4, 2099")))
        assertEquals("Air date unknown", HomeTab.nextUpNote(upcoming("A", 1.0, "unknown", "Air date unknown")))
        assertEquals("Still downloading: 40% so far. It plays here once it has finished.",
            HomeTab.nextUpNote(upcoming("A", 1.0, "downloading", "Still downloading: 40% so far")))
        assertEquals("Get it with Get & play in Clearstream on the web.", HomeTab.nextUpNote(upcoming("A", 1.0, "missing", "")))
    }

    @Test fun oneCardPerShowAndEntriesWithNoPageAreLeftOut() {
        val home = HomeData(loading = false,
            continueWatching = listOf(point(31, 2000.0, "Larkspur"), point(7, 900.0)),
            nextUp = listOf(upcoming("Larkspur", 1500.0), upcoming("Kestrelyn", 950.0), upcoming("Lost", 100.0).copy(title = null),
                upcoming("Dark", 50.0).copy(afterMediaId = 0)))
        // Larkspur is listed by its own point (a newer one wins, day 10); Kestrelyn goes between by when it finished.
        assertEquals(listOf(31L, "next-up:tt-Kestrelyn", 7L), HomeTab.continueCards(home).map { it.key })
    }

    @Test fun hideIdIsTheFinishedEpisodeForANextUpCardAndTheFileOtherwise() {
        val cards = HomeTab.continueCards(HomeData(loading = false, continueWatching = listOf(point(7, 900.0)),
            nextUp = listOf(upcoming("Larkspur", 1000.0))))
        assertEquals("the web's rule: DELETE after_media_id for a next-up card", listOf(23L, 7L), cards.map { it.hideId })
    }

    @Test fun nextUpCardsAloneMakeTheRowForFocusAndBack() {
        val home = HomeData(loading = false, nextUp = listOf(upcoming("Larkspur", 1000.0)), myList = emptyList())
        assertEquals("the first focus is on the row", 0, HomeTab.firstRow(home))
        val back = HomeTab.backFocus(home, HomeTab.Opened(HomeTab.CONTINUE, "next-up:tt-Larkspur"))
        assertEquals(HomeTab.Focus(0, 0), back)
        // The phone scrolls up to the row when it appears with only a next-up card (D14-8).
        assertEquals(0, HomeTab.scrollFor(false, HomeData(loading = false), home, 1, 0))
    }

    @Test fun homeAsksForNextUpAndItsCardOpensTheTitlePage() {
        val model = File("$main/ui/AppModel.kt").readText()
        assertTrue("asked beside /api/playback", "api.nextUp()" in model.substringAfter("fun refreshHome").substringBefore("fun toggleMyList"))
        val api = File("$main/api/ApiClient.kt").readText()
        assertTrue("\"/api/playback/next-up\"" in api)
        val screen = File("$main/ui/Screens.kt").readText().substringAfter("fun HomeScreen").substringBefore("fun LibraryItem.caption")
        assertTrue("HomeTab.continueCards(home)" in screen)
        val coming = screen.substringAfter("is HomeTab.ContinueCard.Coming").substringBefore("return@CardRow")
        assertTrue("it opens the title page", "model.openNextUp(u)" in coming)
        assertTrue("it plays nothing", "playContinue" !in coming && "model.play(" !in coming)
    }

    // ----- the family's path: the cards that play are as they were

    @Test fun regressionAPointFromAnotherScreenAndDay16sNextEpisodePlayAsBefore() {
        // S2 E4 played to 5:00 on the laptop (the hand-off) is the show's card and plays; the next-up list can't add a
        // second Larkspur card. Day 16's 0:00 card for an episode on the NAS keeps its words.
        val handoff = point(24, 3000.0, "Larkspur")
        val zero = point(44, 2500.0, "Mr Halfway").copy(position = 0.0, upNext = com.clearstream.android.api.UpNext(
            season = 2, episode = 4, state = "ready", words = "Next: S2 E4 · Naranja"))
        val cards = HomeTab.continueCards(HomeData(loading = false, continueWatching = listOf(handoff, zero),
            nextUp = listOf(upcoming("Larkspur", 2800.0))))
        assertEquals(listOf(24L, 44L), cards.map { it.key })
        assertTrue(cards.all { it is HomeTab.ContinueCard.Playing })
        assertEquals("20:00 left", HomeTab.continueCaption(handoff))
        assertEquals("Next: S2 E4 · Naranja", HomeTab.continueCaption(zero))
        val screen = File("$main/ui/Screens.kt").readText().substringAfter("val c = (card as HomeTab.ContinueCard.Playing).item")
            .substringBefore("item { LibraryRow")
        assertTrue("a point still plays at once", "model.playContinue(c)" in screen)
    }
}
