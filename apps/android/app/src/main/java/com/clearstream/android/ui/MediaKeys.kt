package com.clearstream.android.ui

/**
 * Day 17 Android UI (docs/PLAY-NOW.md "Day 17: Android UI"): the media Play and Pause keys with the app in front. The
 * player screen takes their key-down itself (only the key-up reaches the media session), and it chose by `playing`,
 * which is false while a load is on its way: a Pause key during a load was swallowed and the film started when the NAS
 * answered (device QA's run C, docs/PLAY-NOW.md "Day 17: Android player").
 */
object MediaKeys {
    enum class Key { PLAY, PAUSE }

    /**
     * TOGGLE: the app's togglePlay, as before. KEEP_PAUSED: pause the player and keep it paused once the load sets its
     * source (PlaybackController.pausedWhileLoading). RESUME: the player's own play, which undoes a pause kept during
     * this load and otherwise changes nothing (the load plays anyway). NONE: already as asked.
     */
    enum class Action { TOGGLE, KEEP_PAUSED, RESUME, NONE }

    /**
     * Day 24 (docs/PLAY-NOW.md "Day 24: a held OK acts once"): a held Play/Pause (or Space), Play, Pause or Next acts
     * once; its repeats (repeatCount > 0) are eaten. Held, Play/Pause flipped the pause on every repeat. Fast-forward
     * and Rewind keep repeating: 10 s each.
     */
    fun repeatEaten(keyCode: Int, repeat: Int): Boolean = repeat > 0 && keyCode in ONCE

    private val ONCE = setOf(
        android.view.KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE, android.view.KeyEvent.KEYCODE_SPACE, android.view.KeyEvent.KEYCODE_MEDIA_PLAY,
        android.view.KeyEvent.KEYCODE_MEDIA_PAUSE, android.view.KeyEvent.KEYCODE_MEDIA_NEXT,
    )

    fun action(key: Key, playing: Boolean, loading: Boolean): Action = when (key) {
        Key.PAUSE -> when {
            loading -> Action.KEEP_PAUSED
            playing -> Action.TOGGLE
            else -> Action.NONE
        }
        Key.PLAY -> when {
            loading -> Action.RESUME
            playing -> Action.NONE
            else -> Action.TOGGLE
        }
    }
}
