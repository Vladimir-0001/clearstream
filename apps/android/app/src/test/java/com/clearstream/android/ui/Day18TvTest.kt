package com.clearstream.android.ui

import com.clearstream.android.api.ContinueItem
import com.clearstream.android.api.MediaItem
import com.clearstream.android.player.PlayRequest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * Day 18, Android TV (docs/PLAY-NOW.md "Day 18: Android TV").
 * - D18-1: a held OK on a Continue watching card played it instead of opening its menu (Compose's combinedClickable has no
 *   key long-press; it clicks on the release). [LongOk] in Focusable.
 * - D18-2: after a TV Hide, the focus left Undo for the next card ~100 ms later, and Down never reached Undo. [TvHide].
 * - Item 3: a frozen NAS showed a bare spinner for 25 s. [WaitWatch].
 */
class Day18TvTest {
    private val ui = "src/main/java/com/clearstream/android/ui"
    private fun source(name: String) = File("$ui/$name").readText()

    // ----- D18-1: a real remote's key events, as Android sends them for a press held [holdMs]

    /** KeyDown (repeat 0); KeyDowns repeat 1, 2… from [REPEAT_START_MS] every [REPEAT_EVERY_MS] (the first flagged long-press); KeyUp. */
    private fun press(holdMs: Long): List<Triple<Boolean, Int, Boolean>> {
        val events = mutableListOf(Triple(true, 0, false))
        var at = REPEAT_START_MS
        var repeat = 1
        while (at < holdMs) {
            events += Triple(true, repeat, repeat == 1)
            repeat++
            at += REPEAT_EVERY_MS
        }
        events += Triple(false, 0, false)
        return events
    }

    private fun run(ok: LongOk, events: List<Triple<Boolean, Int, Boolean>>) = events.map { (down, repeat, long) -> ok.key(down, repeat, long) }

    @Test fun aHeldOkOpensTheMenuOnceAndNeverPlays() {
        val acts = run(LongOk(), press(1000)) // device QA's `adb shell hid` hold: 1000 ms
        assertTrue("a 1 s hold repeats", acts.size > 3)
        assertEquals("the long press, once", 1, acts.count { it == LongOk.Act.LONG })
        assertEquals("no click: the held OK played the film (D18-1)", 0, acts.count { it == LongOk.Act.CLICK })
        assertEquals("the long press comes on the first repeat", LongOk.Act.LONG, acts[1])
        assertEquals("the release after it does nothing", LongOk.Act.NONE, acts.last())
    }

    @Test fun aShortOkStillPlaysOnItsRelease() {
        // The family's path: OK on a Continue watching card plays it (QA's 80 ms tap).
        val acts = run(LongOk(), press(80))
        assertEquals(listOf(LongOk.Act.NONE, LongOk.Act.CLICK), acts)
    }

    @Test fun aPressAfterAHoldClicksAgain() {
        val ok = LongOk()
        run(ok, press(1000))
        assertEquals(LongOk.Act.CLICK, run(ok, press(80)).last())
        assertEquals(1, run(ok, press(600)).count { it == LongOk.Act.LONG })
        assertEquals(LongOk.Act.CLICK, run(ok, press(120)).last())
    }

    @Test fun aRepeatWithoutTheLongPressFlagIsStillTheLongPress() {
        val ok = LongOk()
        assertEquals(LongOk.Act.NONE, ok.key(true, 0, false))
        assertEquals(LongOk.Act.LONG, ok.key(true, 1, false))
        assertEquals(LongOk.Act.NONE, ok.key(true, 2, false))
        assertEquals(LongOk.Act.NONE, ok.key(false, 0, false))
    }

    @Test fun aPressThatStartedElsewhereDoesNothingHere() {
        // The focus came to this card mid-press: its repeats and release were another card's (or the menu's) press.
        val ok = LongOk()
        assertEquals(LongOk.Act.NONE, ok.key(true, 5, true))
        assertEquals(LongOk.Act.NONE, ok.key(false, 0, false))
        assertEquals(LongOk.Act.NONE, ok.key(false, 0, false))
        // A cancelled release (the system took the key) doesn't click either.
        assertEquals(LongOk.Act.NONE, ok.key(true, 0, false))
        assertEquals(LongOk.Act.NONE, ok.key(false, 0, false, canceled = true))
    }

    @Test fun theMenuIgnoresTheHoldThatOpenedIt() {
        // Device check: the menu took the focus mid-hold; its Hide took the leftover repeats and release as a press.
        val card = LongOk()
        val menu = OwnPress()
        var open = false
        var hid = 0
        for ((down, repeat, long) in press(1000)) {
            if (!open) { if (card.key(down, repeat, long) == LongOk.Act.LONG) open = true; continue }
            if (menu.lets(down, repeat) && !down) hid++ // the item's clickable clicks on a release it was let see
        }
        assertTrue("the hold opened the menu", open)
        assertEquals("and hid nothing on release", 0, hid)
        // The next OK in the menu is the viewer's: its release reaches Hide.
        assertTrue(menu.lets(true, 0))
        assertTrue(menu.lets(true, 1)) // held on the item: still the item's own press
        assertTrue(menu.lets(false, 0))
        assertFalse("a stray release after it", menu.lets(false, 0))
        assertTrue(source("Screens.kt").contains("DropdownMenu(expanded = open, onDismissRequest = close, modifier = Modifier.ownOkPress())"))
    }

    @Test fun focusableTakesOkItselfOnlyWithALongPress() {
        val src = source("Components.kt")
        val focusable = src.substringAfter("fun Focusable(").substringBefore("private val NoBrush")
        assertTrue("only cards with a long press handle OK themselves", focusable.contains("if (onLongClick != null) Modifier.onPreviewKeyEvent"))
        assertTrue("before the clickable, so its release-click never runs",
            focusable.indexOf("onPreviewKeyEvent") < focusable.indexOf(".combinedClickable("))
        for (k in listOf("Key.DirectionCenter", "Key.Enter", "Key.NumPadEnter")) assertTrue(k, focusable.contains(k))
        assertTrue("repeat count and long-press flag", focusable.contains("n.repeatCount, n.isLongPress"))
        // Buttons keep Compose's clickable: CsButton has no long press.
        val button = src.substringAfter("fun CsButton(").substringBefore("internal fun buttonColors")
        assertFalse(button.contains("onLongClick"))
        // The Continue card's OK still plays it, and its long press opens the menu.
        val rows = source("Screens.kt").substringAfter("private fun HomeRows(")
        assertTrue(rows.contains("onClick = { model.homeOpened = HomeTab.Opened(HomeTab.CONTINUE, c.media.id); model.playContinue(c) }"))
        assertTrue(rows.contains("onLongClick = longPress"))
    }

    // ----- D18-2: Undo keeps the focus after a TV Hide

    private val hidden = HomeTab.Hidden(
        HomeTab.ContinueCard.Playing(ContinueItem(MediaItem(1, "Sandbox HEVC Film", "video"), 300.0, 1500.0)), "Sandbox HEVC Film", 300)

    @Test fun theBarWithUndoKeepsTheFocus() {
        assertFalse(TvHide.keepsFocus(null))
        assertFalse("a failed Hide's words have no Undo: the rows' focus as before", TvHide.keepsFocus(HomeTab.HideNote(HomeTab.hideFailed("offline"))))
        assertTrue(TvHide.keepsFocus(HomeTab.HideNote(HomeTab.hiddenWords(hidden), hidden)))
    }

    @Test fun downReachesUndoFromTheRowWithHomesFirstCard() {
        assertEquals(HomeTab.CONTINUE, TvHide.undoRow(continueEmpty = false, myListEmpty = false))
        assertEquals("the last Continue card hidden: My List takes the first focus", HomeTab.MY_LIST, TvHide.undoRow(true, false))
        assertEquals(HomeTab.RECENT, TvHide.undoRow(true, true))
    }

    @Test fun homeRowsLeavesUndosFocusAlone() {
        val src = source("Screens.kt")
        val rows = src.substringAfter("private fun HomeRows(").substringBefore("fun LibraryItem.caption()")
        val effect = rows.substringAfter("LaunchedEffect(home.loading, home.recent.size, home.continueWatching.size").substringBefore("val pressedIn")
        val guard = effect.indexOf("if (TvHide.keepsFocus(model.hideNote)) return@LaunchedEffect")
        assertTrue("the focus move waits for the bar (D18-2)", guard > 0)
        assertTrue("after the 100 ms wait, before any focus move", effect.indexOf("delay(100)") in 0 until guard &&
            guard < effect.indexOf("first.requestFocus()"))
        // One Undo requester: the one HideBar focuses is the one the rows' Down goes to.
        val home = src.substringAfter("fun HomeScreen(").substringBefore("private fun HideBar(")
        assertTrue(home.contains("HomeRows(model, first, undoFocus.takeIf { tv && TvHide.keepsFocus(model.hideNote) })"))
        assertTrue(home.contains("undoFocus = undoFocus, upTo = first.takeIf { tv }"))
        val bar = src.substringAfter("private fun HideBar(").substringBefore("private fun ContinueMenu(")
        assertTrue(bar.contains("undoFocus: FocusRequester"))
        assertTrue(bar.contains("focusProperties { up = upTo }"))
        assertTrue("Undo still gives the focus back to Home's first card", bar.contains("undo(h); refocus?.invoke()"))
        // The bar's time up with Undo focused: the refocus comes before done(), which removes the bar and cancels its effect.
        val timeUp = bar.substringAfter("delay(HomeTab.undoLeft(note, System.currentTimeMillis()))").substringBefore("Row(") // day 19
        val done = timeUp.lastIndexOf("done()") // the call (the comment above it names it too)
        assertTrue(timeUp.indexOf("if (undoFocused && refocus != null) refocus()") in 0 until done)
        assertFalse("nothing may follow done() in the effect", timeUp.substring(done).contains("refocus"))
        // Every row stays one list item (HomeTab.backFocus counts them): the Down routes wrap inside the items.
        for (row in listOf("HomeTab.CONTINUE", "HomeTab.MY_LIST", "HomeTab.RECENT")) assertTrue(row, rows.contains("item { Box(toUndo($row))"))
    }

    // ----- Item 3: words over a long wait (WaitWatch)

    /** One sample a second for [seconds]; [rxPerS]: bytes the app receives a second; [bufferPerS]: buffered ms gained a second. */
    private fun wait(seconds: Int, handover: Boolean, rxPerS: Long = 0, bufferPerS: Long = 0, rxStart: Long = 5_000_000): List<String?> {
        val watch = WaitWatch()
        return (0..seconds).map { s -> watch.sample(1_000_000L + s * 1000L, if (rxStart < 0) -1 else rxStart + s * rxPerS, 40_000 + s * bufferPerS, handover) }
    }

    @Test fun aFrozenNasAtAHandOverSaysSoAfterTenSeconds() {
        // QA u2: E3's first frame 25.8 s after the hand-over, the NAS frozen (docker pause): nothing arrived.
        val said = wait(25, handover = true)
        assertTrue("nothing before 10 s", said.take(10).all { it == null })
        assertEquals(WaitWatch.NEXT_QUIET, said[10])
        assertEquals(WaitWatch.NEXT_QUIET, said[25])
    }

    @Test fun aFrozenNasMidFilmSaysNothingIsArriving() {
        val said = wait(15, handover = false)
        assertNull(said[9])
        assertEquals("the web's words", "Nothing is arriving from your library. Waiting for the connection…", said[12])
    }

    @Test fun bytesArrivingNeverClaimNothingIsArriving() {
        // A slow link: 200 kB a second reach the app, the buffered end not yet moving (one big fragment on its way).
        assertTrue(wait(20, handover = false, rxPerS = 200_000).all { it == null })
        assertEquals(WaitWatch.NEXT, wait(20, handover = true, rxPerS = 200_000)[15])
        // The buffer growing is arriving too, whatever the byte count says.
        assertTrue(wait(20, handover = false, bufferPerS = 500).all { it == null })
        // A few kB a second (the app's own asks and saves) is still nothing arriving.
        assertEquals(WaitWatch.QUIET, wait(20, handover = false, rxPerS = 2_000)[12])
    }

    @Test fun unknownByteCountsFallBackToTheBuffer() {
        assertEquals(WaitWatch.QUIET, wait(12, handover = false, rxStart = -1)[11])
        assertTrue(wait(12, handover = false, rxStart = -1, bufferPerS = 300).all { it == null })
    }

    @Test fun theWordsGoWhenBytesComeBack() {
        val watch = WaitWatch()
        var said: String? = null
        for (s in 0..12) said = watch.sample(s * 1000L, 1_000_000, 0, false)
        assertEquals(WaitWatch.QUIET, said)
        for (s in 13..14) said = watch.sample(s * 1000L, 1_000_000 + (s - 12) * 300_000L, 0, false)
        assertNull("300 kB arrived in the last 10 s", said)
    }

    @Test fun aNormalHandOverShowsTheSpinnerAlone() {
        // Binge path: QA's normal E2 -> E3 hand-over had its first frame in 1.1–2.7 s: no words at all.
        assertTrue(wait(3, handover = true).all { it == null })
    }

    @Test fun aHandOverIsAnotherEpisodeOfTheSameShow() {
        fun ep(id: Long, series: String? = "tt8100001") = PlayRequest(MediaItem(id, "Mr Halfway", "video"), "Mr Halfway", seriesId = series)
        assertTrue(WaitWatch.handover(ep(18), ep(19)))
        assertFalse("the same episode again (an audio change, a retry)", WaitWatch.handover(ep(18), ep(18)))
        assertFalse("another show", WaitWatch.handover(ep(18), ep(19, "tt8100002")))
        assertFalse("films", WaitWatch.handover(ep(1, null), ep(2, null)))
        assertFalse("the first load", WaitWatch.handover(null, ep(18)))
    }

    @Test fun playerScreenShowsTheWordsOnlyWithoutTheControllersOwn() {
        val src = source("PlayerScreen.kt")
        assertTrue(src.contains("(state.note ?: waitSaid?.takeIf { busy })?.takeIf { PlayerNote.shows("))
        assertTrue("one watch per wait, restarted for a new source", src.contains("LaunchedEffect(waiting, state.request) {"))
        assertTrue(src.contains("val waiting = (state.loading || state.buffering) && state.error == null"))
        assertTrue("a later wait in the new episode is its own", src.contains("if (state.playing && !waiting) handover = false"))
    }

    private companion object {
        const val REPEAT_START_MS = 400L // Android's key repeat timeout (ViewConfiguration.getKeyRepeatTimeout)
        const val REPEAT_EVERY_MS = 50L // its key repeat delay
    }
}
