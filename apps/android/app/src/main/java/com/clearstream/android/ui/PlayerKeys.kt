package com.clearstream.android.ui

/**
 * Day 11 Android fixes (D11-4, docs/PLAY-NOW.md "Day 11: Android fixes (device QA)"): the TV remote on a paused film.
 * Paused, the controls stay drawn whatever the viewer does (PlayerScreen draws them while `!playing`), but Back still
 * "hid" them: the first Back only took focus off them, and closing took three. After Home while playing and coming
 * back, the film was paused under drawn controls with the remote on the bare picture, so Right skipped 10 s instead of
 * moving along the controls.
 *
 * [paused]: the controls are drawn because the film is paused (not loading). [visible]: the player counts them as up,
 * with the remote on them.
 */
object PlayerKeys {
    enum class Back { HIDE, FOCUS_PLAY, CLOSE }

    /**
     * Back with no error card. Playing: the first Back hides the controls, the next closes, as before. Paused, the
     * controls can't go: with the remote on them Back closes; with the remote off them (after a Home, say) Back puts it
     * back on Play first.
     */
    fun back(visible: Boolean, paused: Boolean): Back = when {
        paused && !visible -> Back.FOCUS_PLAY
        paused -> Back.CLOSE
        visible -> Back.HIDE
        else -> Back.CLOSE
    }

    /**
     * A D-pad arrow with the remote on the picture: true skips 10 s (Left, Right) or shows the controls (Up, Down) as
     * before; false: the controls are drawn (paused), so the arrow puts the remote on them instead of skipping unseen.
     */
    fun arrowSkips(paused: Boolean): Boolean = !paused
}
