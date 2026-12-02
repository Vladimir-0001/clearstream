package com.clearstream.android.player

import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.luminance
import com.clearstream.android.ui.Brand
import com.clearstream.android.ui.buttonColors
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * Day 17 review fixes, Android (docs/PLAY-NOW.md "Day 17 review fixes: Android").
 *
 * Item 1 (the binge path): day 17 holds the notification through Up next's hand-over for up to Handover.HOLD_MS, then
 * lets it go. With a next source slower than that (device QA's frozen NAS: 22–26 s to the first frame) the removal came
 * 15 s after the app's own stop, past Handover.ECHO_MS, so the system UI's late stop for it was real and cancelled the
 * load: "Stopped outside the app" instead of the next episode. Now the removal at the hold's end marks the hand-over's
 * stop again (Handover.holdRanOut). Items 2 and 3: the disabled main button's words, and WideCard's empty track.
 */
class Day17ReviewTest {
    private val main = "src/main/java/com/clearstream/android"

    /**
     * Up next's hand-over on a plain clock, wired as PlaybackController and PlaybackService wire it: play() holds the
     * notification, load marks the hand-over (`changedAt`, the presses) and holds it again, setSource ends the hold; the
     * service's update shows the item, holds, or takes the notification away (idle or empty), and asks again when the
     * hold runs out; the session's stop goes through Handover.staleStop and Handover.outsideStop. [review]: with the
     * day-17 review's [notificationHold] (false: day 17 as it was).
     */
    private class HandOver(val review: Boolean) {
        var now = 0L
        var heldAt: Long? = null
        var changedAt: Long? = null
        var changedPresses = 0
        var presses = 0
        var loading = false
        var idle = true
        var played = false
        var note: String? = null
        var shown = true
        var removals = mutableListOf<Long>()
        var recheckAt: Long? = null
        var ignored = 0

        fun notificationHold(showsNothing: Boolean): Long? {
            if (review && Handover.holdRanOut(heldAt, now, showsNothing)) {
                heldAt = null
                changedAt = now
                changedPresses = presses
                return null
            }
            return Handover.holdNotification(heldAt, now, showsNothing)
        }

        fun update() {
            val wait = notificationHold(idle)
            if (wait != null) { recheckAt = now + wait; return }
            recheckAt = null
            if (idle && shown) { shown = false; removals += now } else if (!idle) shown = true
        }

        /** The clock moves to [t]; the service's re-ask runs on its way. */
        fun at(t: Long) {
            recheckAt?.takeIf { it <= t }?.let { now = it; update() }
            now = t
        }

        fun upNext() { heldAt = now; changedAt = null; idle = true; loading = true; update() }
        fun load() { changedAt = now; changedPresses = presses; heldAt = changedAt; idle = true; update() }
        fun setSource() { if (!loading) return; heldAt = null; loading = false; idle = false; played = true; update() }
        fun press() { presses++ }

        fun sessionStop() {
            if (Handover.staleStop(changedAt, null, presses != changedPresses, now)) { changedAt = null; ignored++; return }
            idle = true
            when (Handover.outsideStop(active = true, idle = true, atEdge = false, onItsWay = loading)) {
                Handover.OutsideStop.CANCEL_LOAD -> { loading = false; heldAt = null; note = PlaybackController.OUTSIDE_STOP }
                Handover.OutsideStop.STOP -> note = PlaybackController.OUTSIDE_STOP
                Handover.OutsideStop.NONE -> {}
            }
            update()
        }
    }

    /**
     * Up next at 0, its load at 600, the next source [loadMs] after that. The system UI answers each removal with a stop
     * 2.7 s later (the evidence's media panel ran 2.7 s late).
     */
    private fun upNext(review: Boolean, loadMs: Long, beforeAnswer: HandOver.() -> Unit = {}): HandOver {
        val h = HandOver(review)
        h.upNext()
        h.at(600); h.load()
        h.at(600 + loadMs - 1)
        h.removals.firstOrNull()?.let { removed ->
            h.beforeAnswer()
            h.at(removed + 2_700); h.sessionStop()
        }
        h.at(600 + loadMs); h.setSource()
        return h
    }

    @Test fun upNextWithA20sLoadStillPlaysTheNextEpisode() {
        val before = upNext(review = false, loadMs = 20_000)
        val now = upNext(review = true, loadMs = 20_000)
        println("Day 17 review item 1: a 20 s next source: day 17 removed the notification at ${before.removals}, " +
            "played ${before.played}, words '${before.note}'; now removed at ${now.removals}, played ${now.played}, " +
            "stops ignored ${now.ignored}")
        assertEquals("the hold ran out at 15.6 s and the notification went", listOf(15_600L), before.removals)
        assertFalse("day 17: the system UI's late stop cancelled the load", before.played)
        assertEquals(PlaybackController.OUTSIDE_STOP, before.note)
        assertEquals("the removal still happens (a hand-over can't hold forever)", listOf(15_600L), now.removals)
        assertEquals("its late stop is the hand-over's", 1, now.ignored)
        assertTrue("the next episode plays", now.played)
        assertNull(now.note)
        assertTrue(now.shown)
    }

    @Test fun theEvidencesFastHandOverIsUnchanged() {
        // D16b-1's 1.2 s next source and an event session's few seconds: no removal, nothing to answer, it plays.
        for (ms in listOf(1_200L, 8_000L, 14_000L)) {
            val h = upNext(review = true, loadMs = ms)
            assertEquals(emptyList<Long>(), h.removals)
            assertTrue(h.played)
            assertNull(h.note)
        }
    }

    @Test fun aSecondStopAfterTheRemovalIsReal() {
        // The system UI's late stop is ignored, then a second Stop (a car's, a headset's) comes before the picture.
        val again = HandOver(review = true)
        again.upNext(); again.at(600); again.load()
        again.at(15_600 + 2_700); again.sessionStop()
        assertEquals(1, again.ignored)
        again.at(19_000); again.sessionStop()
        again.at(20_600); again.setSource()
        assertFalse("the second Stop stops it", again.played)
        assertEquals(PlaybackController.OUTSIDE_STOP, again.note)
    }

    @Test fun aPressAfterTheRemovalMakesTheStopReal() {
        // The viewer pressed the session's Pause after the notification went: their Stop is a real one.
        val h = upNext(review = true, loadMs = 20_000) { at(16_500); press() }
        assertEquals(0, h.ignored)
        assertFalse(h.played)
        assertEquals(PlaybackController.OUTSIDE_STOP, h.note)
    }

    @Test fun aStopDuringTheHoldIsRealAndTheNotificationGoesAtOnce() {
        // The held notification's Stop, or Bluetooth's, 11.4 s into the load: real (past ECHO_MS), the load is cancelled,
        // the hold ends, and the notification goes then, with no new stale window.
        val h = HandOver(review = true)
        h.upNext(); h.at(600); h.load()
        h.at(12_000); h.sessionStop()
        assertEquals(0, h.ignored)
        assertEquals(listOf(12_000L), h.removals)
        assertEquals(PlaybackController.OUTSIDE_STOP, h.note)
        assertEquals("no re-arm: the hold had ended", 600L, h.changedAt)
        h.at(20_600); h.setSource()
        assertFalse(h.played)
    }

    @Test fun aStopPastTheRemovalsWindowIsReal() {
        val h = HandOver(review = true)
        h.upNext(); h.at(600); h.load()
        h.at(15_600 + Handover.ECHO_MS + 1); h.sessionStop()
        assertEquals(listOf(15_600L), h.removals)
        assertEquals(0, h.ignored)
        assertEquals(PlaybackController.OUTSIDE_STOP, h.note)
    }

    @Test fun theRule() {
        assertFalse(Handover.holdRanOut(null, 20_000, showsNothing = true))
        assertFalse("an update showing the item", Handover.holdRanOut(0, 20_000, showsNothing = false))
        assertFalse("still holding", Handover.holdRanOut(0, Handover.HOLD_MS - 1, showsNothing = true))
        assertTrue(Handover.holdRanOut(0, Handover.HOLD_MS, showsNothing = true))
        assertNull("the hold and its end agree", Handover.holdNotification(0, Handover.HOLD_MS, showsNothing = true))
    }

    @Test fun theControllerReArmsOnceWhenTheHoldRunsOut() {
        val c = File("$main/player/PlaybackController.kt").readText()
        val hold = c.substringAfter("fun notificationHold(showsNothing: Boolean): Long? {").substringBefore("\n    }\n")
        val ran = hold.substringAfter("if (Handover.holdRanOut(heldAt, now, showsNothing)) {").substringBefore("return null")
        assertTrue(hold, "heldAt = null" in ran)
        assertTrue(hold, "changedAt = now" in ran)
        assertTrue(hold, "changedPresses = presses" in ran)
        assertTrue(hold, "return Handover.holdNotification(heldAt, now, showsNothing)" in hold)
        val service = File("$main/player/PlaybackService.kt").readText()
        assertTrue("graph.playback.notificationHold(" in service.substringAfter("override fun onUpdateNotification("))
    }

    @Test fun handoversKDocSitsOnItsFunction() {
        val h = File("$main/player/Handover.kt").readText()
        val beforeAgain = h.substringBefore("fun againAt(").substringAfterLast("*/")
        assertTrue("againAt's KDoc is right above it", beforeAgain.isBlank())
        assertTrue("D17-1: where Play goes on" in h.substringBefore("fun againAt(").substringAfterLast("/**"))
        val pauseDocs = h.substringAfter("fun outsideStop(").substringBefore("fun systemPause(")
        assertEquals("systemPause has one KDoc", 1, Regex("""/\*\*""").findAll(pauseDocs).count())
        val againDocs = h.substringAfter("fun systemPause(").substringBefore("fun againAt(")
        assertEquals(1, Regex("""/\*\*""").findAll(againDocs).count())
    }

    private fun contrast(a: Color, b: Color): Double {
        val (hi, lo) = listOf(a.luminance(), b.luminance()).sortedDescending()
        return (hi + 0.05) / (lo + 0.05)
    }

    @Test fun theDisabledMainButtonIsReadable() {
        // D17b-1: day 17 kept the gradient (Aqua to Sky) with grey words on a disabled main button.
        val old = minOf(contrast(Brand.Muted, Brand.Aqua), contrast(Brand.Muted, Brand.Sky))
        println("D17b-1: disabled main button words: day 17 ${"%.1f".format(old)}:1 on the gradient; " +
            "now ${"%.1f".format(contrast(Brand.Text, Brand.Raised))}:1")
        assertTrue(old < 3.0)
        for (focused in listOf(false, true)) {
            val (surface, words) = buttonColors(primary = true, focused = focused, enabled = false)
            assertEquals("a neutral surface, focused (TV) or not", Brand.Raised, surface)
            assertTrue("full-contrast words", contrast(words, surface!!) >= 7.0)
            // The focus ring is Brand.Gradient: it shows on the neutral surface (it didn't on the gradient).
            assertTrue(contrast(Brand.Aqua, surface) >= 3.0 && contrast(Brand.Sky, surface) >= 3.0)
        }
        // Enabled buttons as before: primary on the gradient, focused white, the rest raised.
        assertEquals(null to Brand.Ink, buttonColors(primary = true, focused = false, enabled = true))
        assertEquals(null to Brand.Ink, buttonColors(primary = true, focused = true, enabled = true))
        assertEquals(Brand.Text to Brand.Ink, buttonColors(primary = false, focused = true, enabled = true))
        assertEquals(Brand.Raised to Brand.Text, buttonColors(primary = false, focused = false, enabled = true))
        val ui = File("$main/ui/Components.kt").readText()
        val button = ui.substringAfter("fun CsButton(").substringBefore("@Composable")
        assertTrue(button, "buttonColors(primary, focused, enabled)" in button)
        assertTrue("a disabled press plays nothing", "onClick = { if (enabled) onClick() }" in button)
        val detail = File("$main/ui/DetailScreen.kt").readText()
        assertTrue("the title page's main button is still disabled while it waits",
            "enabled = !checking && main?.waits != true" in detail)
    }

    @Test fun wideCardsDrawATrackOnlyWithProgress() {
        // D17b-2: next-up cards (progress 0) and day 16's 0:00 next episode drew an empty track.
        val ui = File("$main/ui/Components.kt").readText()
        val card = ui.substringAfter("fun WideCard(").substringBefore("@Composable")
        assertTrue(card, "if (progress > 0f) ProgressLine(progress" in card)
        val screens = File("$main/ui/Screens.kt").readText()
        assertTrue("a next-up card has no progress", "progress = 0f," in screens.substringAfter("ContinueCard.Coming"))
        assertTrue("a resume point still shows its bar", "progress = (c.position / c.duration).toFloat()" in screens)
        // The rule with the cards' values: 0:00, a duration not known yet (NaN), and a resume point.
        assertFalse((0.0 / 1500.0).toFloat() > 0f)
        assertFalse(Double.NaN.toFloat() > 0f) // 0 / 0
        assertTrue((300.0 / 1500.0).toFloat() > 0f)
    }
}
