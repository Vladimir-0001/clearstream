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
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.currentTime
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * Day 15 review fixes, next episode (docs/PLAY-NOW.md "Day 15 review fixes: next episode"), item 2: the title page's main
 * button waits for the server's word on the episode the viewer is up to (TitleMain.askAbout's `/display`) instead of
 * offering the list's answer (up to a minute old) for up to 2.5 s with TV focus already on it.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class Day15ReviewTest {
    private val ui = "src/main/java/com/clearstream/android/ui"

    private val played = 1795450000.0
    private fun media(id: Long) = MediaItem(id = id, title = "Show $id", kind = "video", size = 100, relPath = "Show/$id.mkv")
    private fun file(id: Long, season: Int, episode: Int, position: Double = 0.0, playedAt: Double = 0.0) =
        LibraryFile(media(id), season, listOf(episode), position = position, duration = 1500.0, playedAt = playedAt)
    private fun ep(season: Int, episode: Int, id: Long?, status: String = "ready") =
        InventoryEpisode(season = season, episode = episode, title = "Ep $episode", status = status, mediaIds = listOfNotNull(id))
    private fun show(vararg files: LibraryFile) = LibraryItem(key = "series:tt1", kind = "series", name = "Show",
        title = Title(id = "tt1", kind = "series", title = "Show"), files = files.toList())
    private fun catalog(vararg eps: InventoryEpisode) = SeriesEpisodes(title = Title(id = "tt1", kind = "series", title = "Show"),
        episodes = listOf(ep(1, 1, 11), ep(1, 2, 12), ep(1, 3, 13)) + eps)
    // S1 E1-E3 watched to their ends, E3 last. The list (a minute old) says S1 E4 is downloading; the server: ready.
    private val watched = arrayOf(file(11, 1, 1, 1500.0, played - 3000), file(12, 1, 2, 1500.0, played - 1500), file(13, 1, 3, 1500.0, played))
    private val ready = Display(title = "Show", season = 1, episode = 3, next = DisplayNext(21, 2, 1),
        nextStatus = NextStatus(1, 4, "Ep 4", "ready", 14, 1.0))

    @Test
    fun theButtonSaysCheckingUntilTheServersWordThenPlaysTheEpisodeItNames() {
        val item = show(*watched)
        val list = catalog(ep(1, 4, null, status = "downloading"))
        assertEquals("the page asks about S1 E4", 13L, TitleMain.askAbout(item, list))
        val before = TitleMain.pick(item, list)!!
        // What the button offered for up to 2.5 s before the answer (day 15): a quick press started S1 E1 over.
        // Day 16 (D15-7): the list's answer names S1 E4 now ("Start over S1 E1" on day 15), still held while asking.
        assertEquals("Next: S1 E4 · downloading", before.label)
        val waiting = TitleMain.held(before, checking = true)!!
        println("review item 2, list 'downloading' / server 'ready': '${waiting.label}' while asking, then " +
            "'${TitleMain.pick(item, list, after = ready)!!.label}' (day 15: '${before.label}' at once)")
        assertEquals("Checking…", waiting.label)
        assertNull("the list's words wait too", waiting.next)
        assertEquals("Play S1 E4", TitleMain.held(TitleMain.pick(item, list, after = ready), checking = false)!!.label)
        // Nothing asked (no answer to wait for): the button as it was.
        assertEquals(before, TitleMain.held(before, checking = false))
        assertNull(TitleMain.held(null, checking = true))
    }

    @Test
    fun anAnswerInTimeIsSaidBeforeTheButtonComesBack() = runTest {
        val events = mutableListOf<String>()
        TitleMain.hear(13L, { delay(800); ready }, said = { events += "said ${it?.nextStatus?.state} at $currentTime" },
            settled = { events += "settled at $currentTime" })
        assertEquals(listOf("said ready at 800", "settled at 800"), events)
    }

    @Test
    fun noAnswerByTheWaitFallsBackToTheListAndALateAnswerStillCounts() = runTest {
        val events = mutableListOf<String>()
        val job = launch {
            TitleMain.hear(13L, { delay(10_000); ready }, said = { events += "said ${it?.nextStatus?.state} at $currentTime" },
                settled = { events += "settled at $currentTime" })
        }
        advanceTimeBy(TitleMain.ASK_WAIT_MS + 1); runCurrent()
        assertEquals("the button comes back at the wait's end, on the list's answer", listOf("settled at ${TitleMain.ASK_WAIT_MS}"), events)
        job.join()
        assertEquals(listOf("settled at ${TitleMain.ASK_WAIT_MS}", "said ready at 10000"), events)
        // A failed ask: the list's answer stands, at once.
        val failed = mutableListOf<String>()
        TitleMain.hear(13L, { error("no route") }, said = { failed += "said $it" }, settled = { failed += "settled" })
        assertEquals(listOf("settled", "said null"), failed)
    }

    @Test
    fun thePageHoldsTheButtonFromTheFirstFrameItDrawsTheList() {
        val source = File("$ui/DetailScreen.kt").readText()
        val effect = source.substringAfter("LaunchedEffect(item.key) {").substringBefore("fun playFile(")
        // `checking` is set before `inventory`, with no suspension between: no frame draws the list's answer pressable.
        val ask = effect.indexOf("checking = ask != null")
        val inventory = effect.indexOf("inventory = list")
        assertTrue(effect, ask in 0 until inventory)
        assertFalse("nothing suspends between them", "model.api" in effect.substring(ask, inventory))
        assertTrue("TitleMain.hear(ask," in effect)
        val button = source.substringAfter("if (mainLabel != null) CsButton(").substringBefore("\n                    //")
        assertTrue(button, "enabled = !checking" in button)
        assertTrue("the label is the held one", "val mainLabel = shown?.label" in source)
        assertTrue("so are the words under it", "shown?.next?.let" in source)
    }
}
