package com.clearstream.android.ui

import android.view.KeyEvent as AndroidKey
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File

/**
 * Day 24, TV team (docs/PLAY-NOW.md "Day 24: a held OK acts once"): family promise 6, a key never does something many
 * times. In the player a held Play/Pause took every repeat as a press and flipped the pause each time.
 */
class Day24HeldKeyTest {
    private val main = "src/main/java/com/clearstream/android"

    @Test fun aHeldPlayPausePlayOrPauseActsOnce() {
        for (key in listOf(AndroidKey.KEYCODE_MEDIA_PLAY_PAUSE, AndroidKey.KEYCODE_SPACE, AndroidKey.KEYCODE_MEDIA_PLAY,
            AndroidKey.KEYCODE_MEDIA_PAUSE, AndroidKey.KEYCODE_MEDIA_NEXT)) {
            assertFalse("the press itself acts: $key", MediaKeys.repeatEaten(key, 0))
            assertTrue("its repeats are eaten: $key", MediaKeys.repeatEaten(key, 1))
            assertTrue(MediaKeys.repeatEaten(key, 12))
        }
    }

    @Test fun heldSeekAndArrowsStillRepeat() {
        for (key in listOf(AndroidKey.KEYCODE_MEDIA_FAST_FORWARD, AndroidKey.KEYCODE_MEDIA_REWIND, AndroidKey.KEYCODE_DPAD_LEFT,
            AndroidKey.KEYCODE_DPAD_RIGHT, AndroidKey.KEYCODE_DPAD_UP, AndroidKey.KEYCODE_DPAD_DOWN)) {
            assertFalse("$key repeats", MediaKeys.repeatEaten(key, 5))
        }
    }

    @Test fun thePlayerEatsTheRepeatsBeforeItsMediaKeys() {
        val screen = File("$main/ui/PlayerScreen.kt").readText()
        val keys = screen.substringAfter(".onPreviewKeyEvent { e ->").substringBefore(".focusRequester(stage)")
        val eaten = "if (MediaKeys.repeatEaten(e.nativeKeyEvent.keyCode, e.nativeKeyEvent.repeatCount)) return@onPreviewKeyEvent true"
        assertTrue(keys, eaten in keys)
        assertTrue("before the media keys act", keys.indexOf(eaten) < keys.indexOf("AndroidKey.KEYCODE_MEDIA_PLAY_PAUSE, AndroidKey.KEYCODE_SPACE ->"))
        assertTrue("after the key-up test, so a release still passes on", keys.indexOf("if (e.type != KeyEventType.KeyDown) return@onPreviewKeyEvent false") < keys.indexOf(eaten))
    }
}
