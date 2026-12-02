package com.clearstream.android.ui

import com.clearstream.android.api.ApiException
import com.clearstream.android.api.ContinueItem
import com.clearstream.android.api.Display
import com.clearstream.android.api.DisplayNext
import com.clearstream.android.api.InventoryEpisode
import com.clearstream.android.api.LibraryFile
import com.clearstream.android.api.LibraryItem
import com.clearstream.android.api.MediaItem
import com.clearstream.android.api.NextStatus
import com.clearstream.android.api.NextUp
import com.clearstream.android.api.SeriesEpisodes
import com.clearstream.android.api.Title
import com.clearstream.android.api.UpNext
import com.clearstream.android.player.clock
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.Json
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import java.io.File

/**
 * Day 17 apps 2 (docs/PLAY-NOW.md "Day 17: apps 2"). The server's day-17 Library `resume` names a show's next episode at
 * 0:00 after a finish, with `up_next` (docs/EPISODES.md "Day 17: the Library's resume names the next episode").
 * - Item 1: TitleMain.pick dropped the "still downloading" words whenever a resume was given, so S2 E4 still downloading
 *   (and playable) said nothing under "Play S2 E4".
 * - Item 2: the title page names the episode from `up_next` itself, with no /display ("Checking…") on the way.
 * - Item 3: the phone's long-press Hide on a Continue watching card, with Undo.
 */
class Day17AppsTest {
    private val ui = "src/main/java/com/clearstream/android/ui"
    private val json = Json { ignoreUnknownKeys = true; coerceInputValues = true; explicitNulls = false } // ApiClient.json

    // ----- Larkspur: S2 E2 and S2 E3 watched to their ends (E3 last); S2 E4 still downloading to this account (id 24)

    private val played = 1795450000.0
    private fun media(id: Long) = MediaItem(id = id, title = "Larkspur $id", kind = "video", size = 100, relPath = "Larkspur/$id.mkv")
    private fun file(id: Long, season: Int?, episode: Int?, position: Double = 0.0, playedAt: Double = 0.0, upNext: UpNext? = null) =
        LibraryFile(media(id), season, listOfNotNull(episode), position = position, duration = 1500.0, playedAt = playedAt, upNext = upNext)
    private fun ep(season: Int, episode: Int, id: Long?, status: String = "ready") =
        InventoryEpisode(season = season, episode = episode, title = "Ep $episode", status = status, mediaIds = listOfNotNull(id))
    private val watched = listOf(file(21, 2, 1, 1500.0, played - 3000), file(22, 2, 2, 1500.0, played - 1500), file(23, 2, 3, 1500.0, played))
    private fun show(resume: LibraryFile?) = LibraryItem(key = "series:tt8100002", kind = "series", name = "Larkspur",
        title = Title(id = "tt8100002", kind = "series", title = "Larkspur"), files = watched, resume = resume)
    private fun catalog(s2e4: String) = SeriesEpisodes(title = Title(id = "tt8100002", kind = "series", title = "Larkspur"),
        episodes = listOf(ep(2, 1, 21), ep(2, 2, 22), ep(2, 3, 23), ep(2, 4, null, status = s2e4), ep(2, 5, null, status = "missing")))
    private fun upNext(state: String, progress: Double? = null) = UpNext(season = 2, episode = 4, state = state,
        words = "Next: S2 E4 · Naranja", statusWords = if (state == "downloading") "Still downloading: 40% so far" else "", progress = progress)
    private val downloadingNext = file(24, 2, 4, 0.0, 0.0, upNext("downloading", 0.4))

    // The server's day-17 answer for the show (app/routers/library.py resume_target: a `downloading` entry, plus up_next).
    private val body = """{"key":"series:tt8100002","kind":"series","name":"Larkspur","files":[],"file_count":4,
        "resume":{"media":{"id":24,"title":"Larkspur S02E04.mkv","kind":"video","size":100,"rel_path":"Larkspur/S02E04.mkv"},
        "season":2,"episodes":[4],"progress":0.4,"position":0,"duration":1500,"hidden":false,"played_at":1795450000.0,
        "added_by":"","up_next":{"season":2,"episode":4,"state":"downloading","progress":0.4,"released":"2019-04-21",
        "episode_title":"Naranja","words":"Next: S2 E4 · Naranja","status_words":"Still downloading: 40% so far"}}}"""

    @Test fun theLibrarysResumeCarriesUpNext() {
        val item = json.decodeFromString(LibraryItem.serializer(), body)
        assertEquals(24L, item.resume?.media?.id)
        assertEquals(UpNext(2, 4, "downloading", "Next: S2 E4 · Naranja", "Still downloading: 40% so far", 0.4), item.resume?.upNext)
        // An older server's resume (no up_next) reads as before.
        assertNull(json.decodeFromString(LibraryItem.serializer(), body.replace(Regex(""","up_next":\{[^}]*}"""), "")).resume?.upNext)
    }

    // ----- item 1: the 0:00 next episode still downloading keeps its words

    @Test fun theNextEpisodeStillDownloadingKeepsItsWordsUnderPlay() {
        val main = TitleMain.pick(show(downloadingNext), catalog("downloading"))!!
        println("D17b-1 S2 E4 downloading as the library's resume: '${main.label}' / '${main.next}' (day 17 morning: no words)")
        assertEquals("Play S2 E4", main.label)
        assertEquals("Play opens the resume (the download this account may play)", 24L, main.file?.media?.id)
        assertEquals("S2 E4 is still downloading to your library (40\u00a0%). You can watch what has downloaded so far.", main.next)
        assertFalse(main.resumes)
        assertFalse(main.waits)
        assertEquals("the episode for the player's subtitle and the season tabs", 4, main.episode?.episode)
    }

    @Test fun aFresherServerWordOnTheSameEpisodeWins() {
        // /display (when asked anyway) says it has finished: nothing to say.
        val ready = Display(season = 2, episode = 3, next = DisplayNext(24, 2, 4), nextStatus = NextStatus(2, 4, "Naranja", "ready", 24))
        assertNull(TitleMain.pick(show(downloadingNext), catalog("downloading"), after = ready)!!.next)
        // ... or how far it has come.
        val further = Display(season = 2, episode = 3, nextStatus = NextStatus(2, 4, "Naranja", "downloading", 24, 0.7))
        assertEquals("S2 E4 is still downloading to your library (70\u00a0%). You can watch what has downloaded so far.",
            TitleMain.pick(show(downloadingNext), catalog("downloading"), after = further)!!.next)
        // A ready next episode at 0:00 has nothing to say.
        assertNull(TitleMain.pick(show(file(24, 2, 4, upNext = upNext("ready"))), catalog("ready"))!!.next)
    }

    @Test fun guardANextEpisodeThatCantPlayHereStillNamesItAndSaysWhy() {
        // Another account's download: the server names no file (resume None), as before day 17.
        val said = Display(season = 2, episode = 3, nextStatus = NextStatus(2, 4, "Naranja", "downloading", null, 0.4))
        val main = TitleMain.pick(show(null), catalog("downloading"), after = said)!!
        assertEquals("Next: S2 E4 · downloading · 40\u00a0%", main.label)
        assertTrue(main.waits)
        assertEquals("S2 E4 is still downloading to your library (40\u00a0%). It plays here once finished.", main.next)
    }

    // ----- item 2: "Play S2 E4" straight from up_next, no /display

    @Test fun thePageNamesTheEpisodeFromUpNextWithoutAskingDisplay() {
        val item = show(downloadingNext)
        // Before the episode list (the first frame, and the warm-up): the name is already there.
        assertEquals("Play S2 E4", TitleMain.pick(item, null)!!.label)
        assertFalse("no Checking… wait for the list", TitleMain.waitsForList(item, emptyList()))
        assertNull("the library already carries the server's word: no /display", TitleMain.askAbout(item, catalog("downloading")))
        // A resume file with no numbers of its own (a show grouped by name) still says the episode.
        val bare = show(LibraryFile(media(24), null, emptyList(), 0.0, 1500.0, upNext = upNext("ready")))
        assertEquals("Play S2 E4", TitleMain.pick(bare, null)!!.label)
        // Without up_next (an older server) the page still asks, as on day 16.
        assertEquals(23L, TitleMain.askAbout(show(null), catalog("downloading")))
    }

    @Test fun regressionTheHandOffPointResumesAsBefore() {
        // The family's path: S2 E4 played to 5:00 on the laptop; the phone's library resume is its own point, no up_next.
        val main = TitleMain.pick(show(file(24, 2, 4, 300.0, played + 600)), catalog("ready").let { c ->
            c.copy(episodes = c.episodes.map { if (it.episode == 4) it.copy(mediaIds = listOf(24)) else it }) })!!
        assertEquals("Resume S2 E4 · ${clock(1200.0)} left", main.label)
        assertTrue(main.resumes)
        assertNull(main.next)
        assertFalse(TitleMain.waitsForList(show(file(24, 2, 4, 300.0, played + 600)), emptyList()))
    }

    // ----- item 3: Hide on the phone's long press, with Undo

    private fun point(id: Long, at: Double, show: String) = ContinueItem(media = media(id), position = 300.0, duration = 1500.0,
        playedAt = at, display = Display(title = show, kind = "series", titleId = "tt-$show"))
    private val coming = NextUp(title = Title(id = "tt-Dark", kind = "series", title = "Dark"), show = "Dark", season = 1,
        episode = 4, state = "missing", words = "Next: S1 E4", afterMediaId = 33, playedAt = 800.0)
    private val home = HomeData(loading = false, continueWatching = listOf(point(7, 900.0, "Larkspur"), point(8, 700.0, "Lost")),
        nextUp = listOf(coming))

    @Test fun hideSendsTheCardsIdFirstThenTheCardGoesAndUndoBringsItBack() = runBlocking {
        var shown = home
        val sent = mutableListOf<String>()
        val cards = HomeTab.continueCards(shown)
        assertEquals(listOf(7L, "next-up:tt-Dark", 8L), cards.map { it.key })
        val h = HomeTab.hide(cards[0], { shown }, { shown = it }, { sent.add("DELETE $it"); assertEquals("server first", home, shown) })
        assertEquals(listOf("next-up:tt-Dark", 8L), HomeTab.continueCards(shown).map { it.key })
        assertEquals("Hidden “Larkspur” from Continue watching", HomeTab.hiddenWords(h))
        // A next-up card hides the episode watched to the end (the web's rule).
        val n = HomeTab.hide(HomeTab.continueCards(shown)[0], { shown }, { shown = it }, { sent.add("DELETE $it") })
        assertEquals(listOf("DELETE 7", "DELETE 33"), sent)
        assertEquals(listOf(8L), HomeTab.continueCards(shown).map { it.key })
        // Undo: restore, then the card is back where it was.
        HomeTab.undo(h, { shown }, { shown = it }, { sent.add("restore $it") })
        HomeTab.undo(n, { shown }, { shown = it }, { sent.add("restore $it") })
        assertEquals(listOf("DELETE 7", "DELETE 33", "restore 7", "restore 33"), sent)
        assertEquals(home, shown)
        // A refresh that listed it again meanwhile: not twice.
        assertEquals(home, HomeTab.restored(home, h))
    }

    @Test fun aHideTheServerRefusedChangesNothingOnScreen() = runBlocking {
        var shown = home
        try {
            HomeTab.hide(HomeTab.continueCards(shown)[0], { shown }, { shown = it }, { throw ApiException(503, "The disk is busy") })
            fail("the error reaches the caller")
        } catch (e: ApiException) {
            assertEquals("Couldn't hide it: The disk is busy", HomeTab.hideFailed(e.message))
        }
        assertEquals("the UI never says Hidden for a card the server kept", home, shown)
    }

    @Test fun thePhonesLongPressOpensTheMenuAndTheTvKeepsTheTitlePage() {
        val screens = File("$ui/Screens.kt").readText()
        val row = screens.substringAfter("CardRow(HomeTab.CONTINUE").substringBefore("val noContinue")
        // Day 18 (item 1): the TV's long OK opens the same menu (its title page is the menu's second item; Day18AppsTest).
        assertTrue(row, "val longPress: () -> Unit = { menuFor = card.key }" in row)
        assertEquals("both kinds of card take it", 2, Regex("onLongClick = longPress").findAll(row).count())
        assertTrue(row, "model.hideContinue(card)" in row)
        assertTrue("the Undo bar", "HideBar(note, { model.undoHide(it) }" in screens)
        val model = File("$ui/AppModel.kt").readText()
        assertTrue("api.dismissContinue(it)" in model && "api.restoreContinue(it)" in model)
        val api = File("src/main/java/com/clearstream/android/api/ApiClient.kt").readText()
        assertTrue("request(\"POST\", \"/api/playback/\$mediaId/restore\", null)" in api)
    }
}
