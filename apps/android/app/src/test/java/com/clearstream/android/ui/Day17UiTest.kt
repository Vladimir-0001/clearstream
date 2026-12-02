package com.clearstream.android.ui

import com.clearstream.android.player.PauseKept
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * Day 17 Android UI (docs/PLAY-NOW.md "Day 17: Android UI"). Device QA's run C: the NAS frozen, a media Pause key 4.4 s
 * after the tap, and the film played when the NAS answered. The player screen takes the key-down itself and chose by
 * `state.playing`, which is false while loading, so the Pause was swallowed. The TV's Home button and closing picture in
 * picture paused the ExoPlayer the same way during a load (a USER_REQUEST), and the load's setSource played anyway.
 */
class Day17UiTest {
    private val main = "src/main/java/com/clearstream/android"

    /**
     * The controller's load, as PlaybackController runs it: play() marks a fresh start, the load's setSource plays by
     * PauseKept, and pausedWhileLoading clears the fresh start while the load is on its way. [old]: the day-16 screen
     * (`if (state.playing) togglePlay()`), before MediaKeys.
     */
    private class Load(var playWhenReady: Boolean = true, val old: Boolean = false) {
        var onItsWay = false
        var freshStart = false
        var playing = false
        val sources = mutableListOf<Boolean>() // each setSource: whether it plays

        fun start() { onItsWay = true; freshStart = true; playing = false }

        fun answer() {
            playWhenReady = PauseKept.playWhenReady(freshStart, playWhenReady)
            sources += playWhenReady
            onItsWay = false
            freshStart = false
            playing = playWhenReady
        }

        fun pausedWhileLoading() { if (onItsWay && freshStart) freshStart = false }

        fun togglePlay() { playWhenReady = !playWhenReady }

        /** The screen's media key while [loading] (PlayerScreen's onMediaKey). */
        fun key(key: MediaKeys.Key) {
            if (old) {
                if (key == MediaKeys.Key.PAUSE && playing) togglePlay()
                if (key == MediaKeys.Key.PLAY && !playing) togglePlay()
                return
            }
            when (MediaKeys.action(key, playing, loading = onItsWay)) {
                MediaKeys.Action.TOGGLE -> togglePlay()
                MediaKeys.Action.KEEP_PAUSED -> { playWhenReady = false; pausedWhileLoading() }
                MediaKeys.Action.RESUME -> playWhenReady = true
                MediaKeys.Action.NONE -> Unit
            }
        }
    }

    @Test fun aPauseKeyDuringALoadIsKept() {
        for (pausedBefore in listOf(false, true)) for (old in listOf(true, false)) {
            val l = Load(playWhenReady = !pausedBefore, old = old)
            l.start()
            l.key(MediaKeys.Key.PAUSE)
            l.answer()
            println("Day 17 UI: a Pause key during a load (paused before: $pausedBefore): day 16=$old → plays ${l.sources.single()}")
            assertEquals("day 16 swallowed it and the film started; now it stays paused", old, l.sources.single())
        }
    }

    @Test fun aPlayKeyDuringALoadLetsItPlay() {
        // No pause: Play changes nothing and the load plays (Get & play, a Continue card, Up next's next episode).
        val l = Load()
        l.start()
        l.key(MediaKeys.Key.PLAY)
        l.answer()
        assertEquals(listOf(true), l.sources)
        // Paused before this viewing: the load still plays (a new viewing), as before.
        val before = Load(playWhenReady = false)
        before.start()
        before.key(MediaKeys.Key.PLAY)
        before.answer()
        assertEquals(listOf(true), before.sources)
        // Pause then Play during the same load: the viewer's last word wins, so it plays.
        val again = Load()
        again.start()
        again.key(MediaKeys.Key.PAUSE)
        again.key(MediaKeys.Key.PLAY)
        again.answer()
        assertEquals(listOf(true), again.sources)
        // Regression (the binge path): a load with no key at all still plays.
        val binge = Load()
        binge.start()
        binge.answer()
        assertEquals(listOf(true), binge.sources)
    }

    @Test fun theRuleForTheMediaKeys() {
        val pause = MediaKeys.Key.PAUSE
        val play = MediaKeys.Key.PLAY
        assertEquals(MediaKeys.Action.KEEP_PAUSED, MediaKeys.action(pause, playing = false, loading = true))
        assertEquals(MediaKeys.Action.RESUME, MediaKeys.action(play, playing = false, loading = true))
        // Not loading: day 16's rule, unchanged.
        assertEquals(MediaKeys.Action.TOGGLE, MediaKeys.action(pause, playing = true, loading = false))
        assertEquals(MediaKeys.Action.NONE, MediaKeys.action(pause, playing = false, loading = false))
        assertEquals(MediaKeys.Action.TOGGLE, MediaKeys.action(play, playing = false, loading = false))
        assertEquals(MediaKeys.Action.NONE, MediaKeys.action(play, playing = true, loading = false))
        // Up next's load begins while the last episode's frames may still be playing: Pause keeps, Play leaves it.
        assertEquals(MediaKeys.Action.KEEP_PAUSED, MediaKeys.action(pause, playing = true, loading = true))
        assertEquals(MediaKeys.Action.RESUME, MediaKeys.action(play, playing = true, loading = true))
    }

    @Test fun theScreenAndTheActivityAreWiredToTheRule() {
        val screen = File("$main/ui/PlayerScreen.kt").readText()
        val keys = screen.substringAfter(".onPreviewKeyEvent { e ->").substringBefore(".focusRequester(stage)")
        assertTrue(keys, "AndroidKey.KEYCODE_MEDIA_PLAY -> { onMediaKey(MediaKeys.Key.PLAY); true }" in keys)
        assertTrue(keys, "AndroidKey.KEYCODE_MEDIA_PAUSE -> { onMediaKey(MediaKeys.Key.PAUSE); true }" in keys)
        assertFalse("no choice by `playing` alone", "if (state.playing) controller.togglePlay()" in keys)
        val on = screen.substringAfter("val onMediaKey: (MediaKeys.Key) -> Unit = { key ->").substringBefore("\n    }\n")
        assertTrue(on, "MediaKeys.action(key, state.playing, state.loading)" in on)
        assertTrue(on, "MediaKeys.Action.KEEP_PAUSED -> { controller.player.pause(); controller.pausedWhileLoading() }" in on)
        assertTrue(on, "MediaKeys.Action.RESUME -> controller.player.play()" in on)
        assertTrue(on, "MediaKeys.Action.TOGGLE -> controller.togglePlay()" in on)
        // Play/Pause and Space toggle as before.
        assertTrue("AndroidKey.KEYCODE_MEDIA_PLAY_PAUSE, AndroidKey.KEYCODE_SPACE -> { controller.togglePlay(); poke(); true }" in keys)

        val activity = File("$main/MainActivity.kt").readText()
        val stop = activity.substringAfter("override fun onStop() {").substringBefore("\n    }\n")
        val home = stop.substringAfter("if (graph.isTv && !isChangingConfigurations) {").substringBefore("}")
        assertTrue("the TV's Home: $home", home.indexOf("graph.playback.pausedWhileLoading()") > home.indexOf("graph.playback.player.pause()"))
        assertTrue("left() still follows", stop.indexOf("graph.playback.left(") > stop.indexOf("graph.playback.pausedWhileLoading()"))
        val pip = activity.substringAfter("override fun onPictureInPictureModeChanged(").substringBefore("\n    }\n")
        assertTrue("closing PiP: $pip", pip.indexOf("graph.playback.pausedWhileLoading()") > pip.indexOf("graph.playback.player.pause()"))
    }
}
