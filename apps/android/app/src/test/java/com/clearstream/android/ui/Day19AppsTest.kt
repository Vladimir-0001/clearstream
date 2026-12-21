package com.clearstream.android.ui

import com.clearstream.android.api.ApiClient
import com.clearstream.android.api.ContinueItem
import com.clearstream.android.api.Display
import com.clearstream.android.api.MediaItem
import com.clearstream.android.api.MemoryCookieStore
import com.clearstream.android.api.Reach
import com.clearstream.android.player.EndCard
import com.clearstream.android.player.PlayerState
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.util.concurrent.TimeUnit
import com.clearstream.android.player.NextUp as PlayerNext

/**
 * Day 19 apps (docs/PLAY-NOW.md "Day 19: apps"):
 * - item 1: a quiet start asks the NAS's `/healthz` and says what is true ([WaitWatch], [ApiClient.healthz]);
 * - item 2: the Hide bar's Undo lasts its 6 s from the Hide, across Home drawn again, and a refresh keeps the card hidden
 *   ([HomeTab.undoLeft], [HomeTab.keepHidden], [TvHide.keepsFocus]);
 * - item 3: Up next and the end's save at the server's credits ([EndCard.upNextLeft], [ApiClient.credits]);
 * - item 4: the long-press menu focuses Hide on touch too, without pressing it (`ContinueMenu`).
 */
class Day19AppsTest {
    private val main = "src/main/java/com/clearstream/android"
    private fun source(path: String) = File("$main/$path").readText()

    // ----- item 1: the start-up words

    /** A quiet start sampled once a second for [seconds]; the probe answers [answers] in turn as [WaitWatch.probeDue] asks. */
    private fun quietStart(seconds: Int, answers: List<Reach>, handover: Boolean = false, starting: Boolean = true): Pair<List<String?>, List<Int>> {
        val watch = WaitWatch()
        val asked = mutableListOf<Int>()
        val left = answers.toMutableList()
        val said = (0..seconds).map { s ->
            val at = 1_000_000L + s * 1000L
            val words = watch.sample(at, 5_000_000L + s * 2_000L, 0, handover, starting)
            if (watch.probeDue(at, starting)) {
                asked += s
                left.removeFirstOrNull()?.let { watch.heard(it) } // answered within the second
            }
            words
        }
        return said to asked
    }

    @Test fun item1AnAnsweringNasSaysItIsPreparingTheFilm() {
        val (said, asked) = quietStart(15, List(3) { Reach.OK })
        assertEquals("asked 2 s before the words, then every 5 s", listOf(8, 13), asked)
        assertTrue(said.take(10).all { it == null })
        assertEquals("before day 19: \"Still starting. Nothing has arrived…\"", WaitWatch.STARTING_OK, said[10])
        assertTrue(said.none { it?.contains("connection") == true })
    }

    @Test fun item1AnUnreachableNasSaysSo() {
        assertEquals(WaitWatch.UNREACHABLE, quietStart(12, listOf(Reach.DOWN)).first[11])
        assertEquals("another answer (a proxy's 502): the NAS isn't answering", WaitWatch.NAS_DOWN, quietStart(12, listOf(Reach.NAS)).first[11])
        // One late answer alone claims nothing (a busy NAS can be slow once); two in a row: it isn't answering.
        val (late, _) = quietStart(15, listOf(Reach.LATE, Reach.LATE))
        assertEquals(WaitWatch.STARTING, late[11])
        assertEquals("the second, asked at 13 s", WaitWatch.NAS_DOWN, late[14])
        // It answers again: the words follow the newest answer.
        assertEquals(WaitWatch.STARTING_OK, quietStart(15, listOf(Reach.DOWN, Reach.OK)).first[14])
    }

    @Test fun item1GuardsMidFilmAHandOverAndBytesArriving() {
        val (mid, asked) = quietStart(15, listOf(Reach.OK), starting = false)
        assertEquals("after the first frame: no probe, day 18's words", emptyList<Int>(), asked)
        assertEquals(WaitWatch.QUIET, mid[12])
        assertEquals("a hand-over that answers keeps its own words", WaitWatch.NEXT_QUIET, quietStart(12, listOf(Reach.OK), handover = true).first[11])
        assertEquals(WaitWatch.UNREACHABLE, quietStart(12, listOf(Reach.DOWN), handover = true).first[11])
        val watch = WaitWatch()
        var said: String? = "x"
        for (s in 0..15) {
            said = watch.sample(s * 1000L, s * 200_000L, 0, false, true)
            if (watch.probeDue(s * 1000L, true)) watch.heard(Reach.DOWN)
        }
        assertNull("bytes arriving: the spinner alone, whatever the probe", said)
    }

    @Test fun item1HealthzAnswersAllFourWays() = runBlocking {
        val server = MockWebServer()
        server.start()
        val api = ApiClient(server.url("/").toString(), MemoryCookieStore())
        server.enqueue(MockResponse().setBody("""{"status":"ok"}"""))
        assertEquals(Reach.OK, api.healthz())
        assertEquals("/healthz", server.takeRequest().path)
        server.enqueue(MockResponse().setResponseCode(502))
        assertEquals(Reach.NAS, api.healthz())
        server.enqueue(MockResponse().setBody("{}").setHeadersDelay(3, TimeUnit.SECONDS))
        val t0 = System.nanoTime()
        assertEquals(Reach.LATE, api.healthz(timeoutMs = 300))
        assertTrue("the short limit holds", (System.nanoTime() - t0) / 1_000_000 < 2_500)
        server.shutdown()
        assertEquals(Reach.DOWN, api.healthz(timeoutMs = 1000))
    }

    @Test fun item1PlayerScreenAsksTheProbeWhileItStarts() {
        val src = source("ui/PlayerScreen.kt")
        assertTrue(src.contains("if (watch.probeDue(now, state.loading)) launch { watch.heard(model.api.healthz()) }"))
        assertEquals("the web's PROBE_MS", 3_000L, ApiClient.HEALTHZ_MS)
    }

    // ----- item 2: the Hide bar across Home drawn again

    private fun media(id: Long) = MediaItem(id = id, title = "f$id.mkv", kind = "video", size = 100, mtime = 1.0, relPath = "f$id.mkv")
    private fun point(id: Long, at: Double) = ContinueItem(media = media(id), position = 300.0, duration = 1500.0, playedAt = at,
        display = Display(title = "Film $id", kind = "movie"))
    private val larkspur = HomeTab.Hidden(HomeTab.ContinueCard.Playing(point(31, 2000.0)), "Larkspur", 0)

    @Test fun item2TheUndoLastsSixSecondsFromTheHideNotFromEachDrawing() {
        val note = HomeTab.HideNote(HomeTab.hiddenWords(larkspur), larkspur, at = 1_000_000L)
        assertEquals(6_000L, HomeTab.undoLeft(note, 1_000_000L))
        assertEquals("Home drawn again 2.5 s later: what's left", 3_500L, HomeTab.undoLeft(note, 1_002_500L))
        assertEquals(0L, HomeTab.undoLeft(note, 1_006_000L))
        assertEquals("back from a film minutes later: no bar", 0L, HomeTab.undoLeft(note, 1_300_000L))
        assertTrue(TvHide.keepsFocus(note, 1_002_500L))
        assertFalse("before day 19: an old Hide's bar took the TV's focus from the card Back returns to", TvHide.keepsFocus(note, 1_300_000L))
        assertTrue("a note made now still has its 6 s", TvHide.keepsFocus(HomeTab.HideNote(HomeTab.hiddenWords(larkspur), larkspur)))
    }

    @Test fun item2ARefreshKeepsTheHiddenCardHidden() {
        val note = HomeTab.HideNote(HomeTab.hiddenWords(larkspur), larkspur, at = 1_000_000L)
        // A refresh asked before the DELETE reached the server still lists Larkspur.
        val stale = HomeData(loading = false, continueWatching = listOf(point(31, 2000.0), point(7, 900.0), point(8, 800.0)))
        val kept = HomeTab.keepHidden(stale, note, 1_002_000L)
        assertEquals("before day 19: [31, 7, 8] under \"Hidden “Larkspur”\"", listOf(7L, 8L), HomeTab.continueCards(kept).map { it.key })
        // Guards: once the Undo's time is up (or with no Undo) the server's list is drawn as it is; others never change.
        assertEquals(listOf(31L, 7L, 8L), HomeTab.continueCards(HomeTab.keepHidden(stale, note, 1_007_000L)).map { it.key })
        assertEquals(listOf(31L, 7L, 8L), HomeTab.continueCards(HomeTab.keepHidden(stale, HomeTab.HideNote("Couldn't hide it."), 1_002_000L)).map { it.key })
        assertEquals(listOf(31L, 7L, 8L), HomeTab.continueCards(HomeTab.keepHidden(stale, null, 1_002_000L)).map { it.key })
        // Undo after it: Larkspur back where it was (day 17's restore).
        assertEquals(listOf(31L, 7L, 8L), HomeTab.continueCards(HomeTab.restored(kept, larkspur)).map { it.key })
    }

    @Test fun item2HomeDrawsTheBarForTheTimeLeft() {
        val screens = source("ui/Screens.kt")
        val home = screens.substringAfter("fun HomeScreen(").substringBefore("private fun HideBar(")
        assertTrue(home.contains("model.hideNote?.takeIf { HomeTab.undoLeft(it, System.currentTimeMillis()) > 0 }?.let { note ->"))
        val bar = screens.substringAfter("private fun HideBar(").substringBefore("private fun ContinueMenu(")
        assertTrue(bar.contains("delay(HomeTab.undoLeft(note, System.currentTimeMillis()))"))
        assertFalse("before day 19: 6 s again at every drawing", bar.contains("delay(HomeTab.HIDE_UNDO_MS)"))
        val model = source("ui/AppModel.kt").substringAfter("fun refreshHome(").substringBefore("fun toggleMyList(")
        assertTrue(model.contains("home = HomeTab.keepHidden(HomeData(") && model.contains("), hideNote, System.currentTimeMillis())"))
    }

    // ----- item 3: Up next at the server's credits

    private val ep = PlayerState(active = true, duration = 1300.0, next = PlayerNext(1, 2, "S1 E2", 12))

    @Test fun item3TheCardAndTheSaveComeAtTheCredits() {
        val credits = ep.copy(creditsAt = 1180.0)
        assertTrue("110 s left, in the credits: before day 19 no card", EndCard.nextCard(credits, 110.0))
        assertFalse("before them", EndCard.nextCard(credits, 125.0))
        assertEquals("a close in the credits saves the end", 1300.0, EndCard.watchPoint(credits, 1190.0, 1300.0), 0.0)
        assertEquals(1170.0, EndCard.watchPoint(credits, 1170.0, 1300.0), 0.0)
        assertEquals(120.0, EndCard.upNextLeft(1300.0, 1180.0), 0.0)
    }

    @Test fun item3GuardsNoCreditsImplausibleCreditsAndTheHandOff() {
        // None found, not asked yet, an older server: day 18's last 20 s.
        assertFalse(EndCard.nextCard(ep, 110.0))
        assertTrue(EndCard.nextCard(ep, 15.0))
        assertEquals(1190.0, EndCard.watchPoint(ep, 1190.0, 1300.0), 0.0)
        assertEquals(1300.0, EndCard.watchPoint(ep, 1290.0, 1300.0), 0.0)
        // The web's rule: 10–600 s before the end, not under 85 %, episodes over 120 s.
        assertFalse("5 s left", EndCard.creditsUsable(1300.0, 1295.0))
        assertFalse("under the 85 % floor", EndCard.creditsUsable(1300.0, 1000.0))
        assertFalse("over 600 s before the end", EndCard.creditsUsable(6000.0, 5300.0))
        assertFalse("a short file", EndCard.creditsUsable(100.0, 90.0))
        assertFalse(EndCard.creditsUsable(1300.0, Double.NaN))
        assertEquals(20.0, EndCard.upNextLeft(1300.0, 1000.0), 0.0)
        // The hand-off point mid-episode, and no next episode, save as watched.
        assertEquals(600.0, EndCard.watchPoint(ep.copy(creditsAt = 1180.0), 600.0, 1300.0), 0.0)
        assertEquals(1190.0, EndCard.watchPoint(ep.copy(creditsAt = 1180.0, next = null), 1190.0, 1300.0), 0.0)
    }

    @Test fun item3TheCreditsAreAskedOnceNearTheEnd() = runBlocking {
        assertFalse("mid-episode: the NAS samples the file's end on the first ask", EndCard.asksCredits(ep, 600.0))
        assertTrue(EndCard.asksCredits(ep, 700.0))
        assertFalse("no next episode", EndCard.asksCredits(ep.copy(next = null), 1200.0))
        val c = source("player/PlaybackController.kt")
        // Native credits (docs/NATIVE-CREDITS.md): asked again until a terminal answer; NativeCreditsTest has the rule.
        assertTrue(c.contains("if (!EndCard.asksCreditsNow(s, at, creditsDone, asking, creditsAsks, creditsAskedAt, now)) return"))
        assertTrue("from the ticker", c.contains("nextAgainTick(at)\n                creditsTick(at)"))
        assertTrue("a new viewing asks again", c.contains("creditsViewing++\n        creditsDone = false\n        creditsAsks = 0"))
        val server = MockWebServer()
        server.start()
        val api = ApiClient(server.url("/").toString(), MemoryCookieStore())
        server.enqueue(MockResponse().setHeader("Content-Type", "application/json").setBody("""{"start":1180.5,"duration":1300.0}"""))
        assertEquals(1180.5, api.credits(11)!!, 0.0)
        assertEquals("/api/media/11/credits", server.takeRequest().path)
        server.enqueue(MockResponse().setBody("""{"start":null}"""))
        assertNull(api.credits(11))
        server.enqueue(MockResponse().setResponseCode(404).setBody("""{"detail":"Not Found"}"""))
        assertNull("an older server", api.credits(11))
        server.shutdown()
    }

    @Test fun item3WatchCreditsPutsTheCardAway() {
        val src = source("ui/PlayerScreen.kt")
        assertTrue(src.contains("if (EndCard.nextCard(state, left) && !creditsWatched)"))
        assertTrue(src.contains("onCredits = { creditsWatched = true; poke() }"))
    }

    // ----- item 4: the long-press menu by touch

    @Test fun item4TheMenuFocusesHideOnEveryDeviceAndNeverPressesIt() {
        val menu = source("ui/Screens.kt").substringAfter("private fun ContinueMenu(").substringBefore("internal object TvHide")
        val ask = "LaunchedEffect(Unit) { delay(50); runCatching { firstItem.requestFocus() } }"
        assertTrue(ask in menu)
        assertFalse("before day 19: the TV only (touch opened it with nothing focused)", "if (tv) $ask" in menu)
        assertTrue("Hide is the item focused", "Text(HomeTab.HIDE) }, onClick = { close(); hide() }, modifier = Modifier.focusRequester(firstItem)" in menu)
        assertEquals("hide() only from the item's click", 1, Regex("hide\\(\\)").findAll(menu.substringAfter("DropdownMenu(")).count())
        assertTrue("OwnPress still drops a held OK's release", "Modifier.ownOkPress()" in menu)
    }
}
