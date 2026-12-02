package com.clearstream.android.player

import androidx.media3.common.Player
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.lang.reflect.Proxy

/**
 * Day 17 Android player (D17-1, docs/PLAY-NOW.md "Day 17: Android player"). Device QA froze the NAS (`restart --pause
 * 20/25`), tapped a Continue card and sent KEYCODE_MEDIA_STOP 6 s later, with no picture yet. Android delivered it to the
 * app's session both times; the app logged nothing, and when the NAS came back the film started (first frame 22.5 s /
 * 26.4 s) and played on. Cause: day 11's `sessionStopped` returned early while `loadJob` was active, and that load then
 * set the source and played. Now the stop cancels the load and the player stays stopped with day 11's words, except the
 * day-16 stale stop at a hand-over (Handover.staleStop: once, within ECHO_MS of the app's own stop or QUIET_MS of the
 * first frame). A Pause during a load was lost the same way: setSource played a new viewing whatever the player had.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class Day17PlayerTest {
    private val main = "src/main/java/com/clearstream/android"

    /**
     * The controller's start and stop paths on the test clock, wired as PlaybackController wires them: play() →
     * playback info → load (marks the hand-over, `loadPending`) → `/hls` → setSource (PauseKept). [day11]: the old
     * `sessionStopped`, which left a load on its way alone.
     */
    private class Model(val test: TestScope, val day11: Boolean = false) {
        var loadJob: Job? = null
        var active = false
        var idle = true
        var playWhenReady = true
        var freshStart = false
        var loadAt: Double? = null
        var loadPending = false
        var changedAt: Long? = null
        var frameAt: Long? = null
        var presses = 0
        var changedPresses = 0
        var stoppedOutside = false
        var note: String? = null
        val sources = mutableListOf<Pair<Double, Boolean>>() // each setSource: its spot, and whether it plays
        val restarts = mutableListOf<Double?>() // each Play after an outside stop: where it went on (null: a new start)
        private fun now() = test.testScheduler.currentTime

        /** [info] answers the playback info, [hls] the session; [handover]: a viewing was on (Up next). */
        fun play(spot: Double, info: CompletableDeferred<Unit>, hls: CompletableDeferred<Unit>) {
            loadJob?.cancel()
            changedAt = null // stopInternal
            loadPending = false
            idle = true
            active = true
            loadAt = null
            freshStart = true
            note = null
            loadJob = test.launch {
                info.await()
                load(spot, hls)
            }
        }

        private suspend fun load(at: Double, hls: CompletableDeferred<Unit>) {
            loadAt = at
            loadPending = true
            changedAt = now()
            changedPresses = presses
            frameAt = null
            idle = true // player.stop()
            hls.await()
            playWhenReady = PauseKept.playWhenReady(freshStart, playWhenReady)
            sources += at to playWhenReady
            loadPending = false
            idle = false
            freshStart = false
        }

        fun frame() { if (frameAt == null) frameAt = now() }

        fun staleStop(): Boolean {
            val stale = active && Handover.staleStop(changedAt, frameAt, presses != changedPresses, now())
            if (stale) changedAt = null
            return stale
        }

        fun sessionStopped() {
            val onItsWay = loadJob?.isActive == true
            if (day11) {
                if (!active || !idle || onItsWay) return
            } else {
                val act = Handover.outsideStop(active, idle, atEdge = false, onItsWay = onItsWay)
                if (act == Handover.OutsideStop.NONE) return
                if (act == Handover.OutsideStop.CANCEL_LOAD) loadJob?.cancel()
            }
            stoppedOutside = true
            note = PlaybackController.OUTSIDE_STOP
        }

        /**
         * ExoPlayer's setPlayWhenReady: its listener (Events.onPlayWhenReadyChanged) hears only a change. [reason]:
         * USER_REQUEST for the app's togglePlay and the session's Pause; AUDIO_FOCUS_LOSS / BECOMING_NOISY for the system.
         */
        fun changed(to: Boolean, reason: Int) {
            if (playWhenReady == to) return
            playWhenReady = to
            if (!to && Handover.systemPause(reason)) pausedWhileLoading()
        }

        fun pausedWhileLoading() {
            if (day11) return
            if (loadJob?.isActive != true || !freshStart) return
            freshStart = false
        }

        /** The app's or the session's Play after the outside stop (playAgain). */
        fun playAgain(position: Double, hls: CompletableDeferred<Unit>) {
            stoppedOutside = false
            note = null
            val at = Handover.againAt(loadAt, loadPending, position)
            restarts += at
            if (at == null) return play(0.0, CompletableDeferred(Unit), hls)
            freshStart = true
            loadJob = test.launch { load(at, hls) }
        }

        /** The player the media session drives (SessionPlayer over the ExoPlayer). */
        fun session(): SessionPlayer {
            val exo = Proxy.newProxyInstance(javaClass.classLoader, arrayOf(Player::class.java)) { _, m, _ ->
                when (m.name) {
                    "getPlaybackState" -> if (idle) Player.STATE_IDLE else Player.STATE_READY
                    "getPlayWhenReady" -> playWhenReady
                    "isCommandAvailable" -> true
                    "stop" -> { idle = true; null }
                    "pause" -> { changed(false, Player.PLAY_WHEN_READY_CHANGE_REASON_USER_REQUEST); null }
                    "play" -> { playWhenReady = true; null }
                    else -> if (m.returnType == java.lang.Boolean.TYPE) false else null
                }
            } as Player
            return SessionPlayer(exo, stopped = { sessionStopped() }, staleStop = { staleStop() },
                pressed = { presses++ }, paused = { pausedWhileLoading() }) { false }
        }
    }

    /** QA's repro: the NAS frozen, a Continue card at 100 s, the Stop key 6 s later; the NAS back at 22.5 s. */
    private fun TestScope.slowStart(model: Model, infoFrozen: Boolean): Model {
        val nas = CompletableDeferred<Unit>()
        model.play(100.0, if (infoFrozen) nas else CompletableDeferred(Unit), nas)
        runCurrent()
        val session = model.session()
        advanceTimeBy(6_000)
        session.stop()
        advanceTimeBy(16_500)
        nas.complete(Unit)
        advanceUntilIdle()
        return model
    }

    @Test fun aStopDuringASlowFirstLoadCancelsItAndStaysStopped() = runTest {
        // Frozen while asking for the playback info (no load yet), and frozen at `/hls` (the load began, prefetched info).
        for (infoFrozen in listOf(true, false)) {
            val before = slowStart(Model(this, day11 = true), infoFrozen)
            val now = slowStart(Model(this), infoFrozen)
            println("D17-1 (info frozen: $infoFrozen): a Stop 6 s into a frozen start: day 11 sources ${before.sources}, " +
                "words ${before.note}; now sources ${now.sources}, words '${now.note}'")
            assertEquals("day 11: the film started when the NAS came back", listOf(100.0 to true), before.sources)
            assertNull("day 11: nothing said", before.note)
            assertEquals("the stop is kept: no source, nothing plays", emptyList<Pair<Double, Boolean>>(), now.sources)
            assertEquals(PlaybackController.OUTSIDE_STOP, now.note)
            assertTrue(now.stoppedOutside)
            assertFalse(now.loadJob!!.isActive)
        }
    }

    @Test fun playAfterAStopDuringALoadGoesOnFromThatLoadsSpot() = runTest {
        // Stopped at /hls: Play opens the load's 100 s, not the stopped player's 0:00.
        val m = slowStart(Model(this), infoFrozen = false)
        m.playAgain(position = 0.0, hls = CompletableDeferred(Unit))
        advanceUntilIdle()
        assertEquals(listOf<Double?>(100.0), m.restarts)
        assertEquals(listOf(100.0 to true), m.sources)
        // Stopped before any load (the playback info frozen): Play starts the viewing again, from its own point.
        val first = slowStart(Model(this), infoFrozen = true)
        first.playAgain(position = 0.0, hls = CompletableDeferred(Unit))
        advanceUntilIdle()
        assertEquals(listOf<Double?>(null), first.restarts)
        assertEquals(1, first.sources.size)
        assertTrue("it plays", first.sources.single().second)
        // The rule itself.
        assertNull(Handover.againAt(loadAt = null, loadPending = false, position = 0.0))
        assertEquals(100.0, Handover.againAt(100.0, loadPending = true, position = 0.0))
        assertEquals("day 11's case (stopped after the picture): the player's position", 812.5, Handover.againAt(100.0, false, 812.5))
    }

    @Test fun upNextSurvivesTheSystemUisStaleStopOnceAndASecondStopIsReal() = runTest {
        // The binge path (D16b-1's numbers): Up next's load at 0, the next episode's /hls answers at 1.8 s; the system
        // UI's late stop at 1.4 s, before the source is set (a downloading episode: the picture is slow).
        val m = Model(this)
        val hls = CompletableDeferred<Unit>()
        m.play(0.0, CompletableDeferred(Unit), hls)
        runCurrent()
        val session = m.session()
        advanceTimeBy(1_400)
        session.stop()
        assertTrue("ignored: the load goes on", m.loadJob!!.isActive)
        assertNull(m.note)
        advanceTimeBy(400)
        hls.complete(Unit)
        advanceTimeBy(1_389)
        m.frame()
        assertEquals("the next episode plays", listOf(0.0 to true), m.sources)
        // The viewer's own Stop 1 s later, inside the quiet time: real (one stale stop per hand-over).
        advanceTimeBy(1_000)
        session.stop()
        assertEquals(PlaybackController.OUTSIDE_STOP, m.note)
        assertTrue(m.idle)
    }

    @Test fun aSecondStopDuringAHandOverLoadCancelsIt() = runTest {
        // Both stops before the next episode's source: the first is the system UI's (ignored), the second cancels.
        val m = Model(this)
        val hls = CompletableDeferred<Unit>()
        m.play(0.0, CompletableDeferred(Unit), hls)
        runCurrent()
        val session = m.session()
        advanceTimeBy(1_000)
        session.stop()
        assertTrue(m.loadJob!!.isActive)
        advanceTimeBy(1_000)
        session.stop()
        assertFalse("the second Stop cancels the load", m.loadJob!!.isActive)
        hls.complete(Unit)
        advanceUntilIdle()
        assertEquals(emptyList<Pair<Double, Boolean>>(), m.sources)
        assertEquals(PlaybackController.OUTSIDE_STOP, m.note)
    }

    @Test fun aPauseDuringALoadIsKept() = runTest {
        for (pausedBefore in listOf(false, true)) {
            // The session's Pause 3 s into a frozen start; the player playing before (a new viewing), or already paused
            // (the last viewing ended paused: no playWhenReady change, so only SessionPlayer.pause tells the controller).
            for (day11 in listOf(true, false)) {
                val m = Model(this, day11)
                m.playWhenReady = !pausedBefore
                val hls = CompletableDeferred<Unit>()
                m.play(100.0, CompletableDeferred(Unit), hls)
                runCurrent()
                advanceTimeBy(3_000)
                m.session().pause()
                hls.complete(Unit)
                advanceUntilIdle()
                println("D17-1: a Pause during a load (paused before: $pausedBefore): day 11=$day11 → plays ${m.sources.single().second}")
                assertEquals("day 11 started it anyway; now it stays paused", day11, m.sources.single().second)
            }
        }
        // Headphones out (or a call) during the load: kept too.
        val noisy = Model(this)
        val wait = CompletableDeferred<Unit>()
        noisy.play(100.0, CompletableDeferred(Unit), wait)
        runCurrent()
        noisy.changed(false, Player.PLAY_WHEN_READY_CHANGE_REASON_AUDIO_BECOMING_NOISY)
        wait.complete(Unit)
        advanceUntilIdle()
        assertEquals(listOf(100.0 to false), noisy.sources)
        // Regression: the app's own button shows Play while loading (nothing plays yet). Its press flips playWhenReady
        // (togglePlay), which must not turn into a kept pause: the film still starts, as before.
        val tapped = Model(this)
        val slow = CompletableDeferred<Unit>()
        tapped.play(100.0, CompletableDeferred(Unit), slow)
        runCurrent()
        tapped.changed(!tapped.playWhenReady, Player.PLAY_WHEN_READY_CHANGE_REASON_USER_REQUEST)
        slow.complete(Unit)
        advanceUntilIdle()
        assertEquals("the on-screen Play while loading still plays", listOf(100.0 to true), tapped.sources)
        // A load with no pause still plays (Get & play, a Continue card, Up next).
        val m = Model(this)
        val hls = CompletableDeferred<Unit>(Unit)
        m.play(100.0, CompletableDeferred(Unit), hls)
        advanceUntilIdle()
        assertEquals(listOf(100.0 to true), m.sources)
    }

    @Test fun theRuleForAStopFromOutside() {
        assertEquals(Handover.OutsideStop.CANCEL_LOAD, Handover.outsideStop(active = true, idle = true, atEdge = false, onItsWay = true))
        assertEquals("day 11's case", Handover.OutsideStop.STOP, Handover.outsideStop(true, true, false, false))
        assertEquals("no viewing", Handover.OutsideStop.NONE, Handover.outsideStop(false, true, false, true))
        assertEquals("the stop didn't stop the player", Handover.OutsideStop.NONE, Handover.outsideStop(true, false, false, false))
        assertEquals("the download edge keeps its rule", Handover.OutsideStop.NONE, Handover.outsideStop(true, true, true, false))
    }

    @Test fun theControllerIsWiredToTheRules() {
        val c = File("$main/player/PlaybackController.kt").readText()
        val stopped = c.substringAfter("fun sessionStopped() {").substringBefore("\n    }\n")
        assertFalse("no early return for a load on its way", "loadJob?.isActive == true) return" in stopped)
        assertTrue(stopped, "val onItsWay = loadJob?.isActive == true || recoverJob?.isActive == true" in stopped)
        assertTrue(stopped, "Handover.outsideStop(_state.value.active, player.playbackState == Player.STATE_IDLE, atEdge, onItsWay)" in stopped)
        val cancel = stopped.substringAfter("if (act == Handover.OutsideStop.CANCEL_LOAD) {").substringBefore("} else {")
        assertTrue(cancel, "loadJob?.cancel()" in cancel && "recoverJob?.cancel()" in cancel && "heldAt = null" in cancel)
        assertTrue("the words", "note = OUTSIDE_STOP" in stopped)
        val again = c.substringAfter("private fun playAgain() {").substringBefore("loadJob = scope.launch")
        assertTrue(again, "Handover.againAt(loadAt, loadPending, position())" in again)
        assertTrue(again, "play(request.copy(autoplayed = 0))" in again)
        val load = c.substringAfter("private suspend fun load(").substringBefore("endSession()")
        assertTrue("pending from the load's start", load.indexOf("loadPending = true") in 0 until load.indexOf("player.stop()"))
        val source = c.substringAfter("private fun setSource(").substringBefore("refresh()")
        assertTrue("set with the source", source.indexOf("loadPending = false") > source.indexOf("player.prepare()"))
        assertTrue("Back ends it", "loadPending = false" in c.substringAfter("private fun stopInternal(").substringBefore("return saved"))
        // The pause: the player's listener (the system's pauses only) and the session's Pause.
        assertTrue("if (!playWhenReady && Handover.systemPause(reason)) pausedWhileLoading()" in c.substringAfter("override fun onPlayWhenReadyChanged("))
        assertTrue(Handover.systemPause(Player.PLAY_WHEN_READY_CHANGE_REASON_AUDIO_FOCUS_LOSS))
        assertTrue(Handover.systemPause(Player.PLAY_WHEN_READY_CHANGE_REASON_AUDIO_BECOMING_NOISY))
        assertFalse("the app's togglePlay", Handover.systemPause(Player.PLAY_WHEN_READY_CHANGE_REASON_USER_REQUEST))
        val paused = c.substringAfter("fun pausedWhileLoading() {").substringBefore("\n    }\n")
        assertTrue(paused, "if (loadJob?.isActive != true || !freshStart) return" in paused && "freshStart = false" in paused)
        val session = File("$main/player/SessionPlayer.kt").readText().substringAfter("override fun pause() {").substringBefore("\n    }\n")
        assertTrue(session, session.indexOf("paused()") > session.indexOf("super.pause()"))
        val service = File("$main/player/PlaybackService.kt").readText()
        assertTrue(service, "paused = { playback.pausedWhileLoading() }" in service)
        assertTrue("day 16's press stays", "pressed = { playback.touch() }" in service)
    }
}
