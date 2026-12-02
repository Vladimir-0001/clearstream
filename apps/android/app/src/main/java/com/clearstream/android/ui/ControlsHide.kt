package com.clearstream.android.ui

/**
 * Day 9 Android fixes (D9-1, docs/PLAY-NOW.md "Day 9: Android fixes"): when the player's controls fade. They faded
 * 3 s after the last touch even with the Audio, Subtitles or Speed menu open (opening one didn't count as a touch, and
 * the D-pad inside a menu's popup never reached the player), so on the emulators the menu closed under the finger and
 * the tap meant for an item landed on the bare picture. The web player's day-9 rule (app.js `MENU_AWAKE_MS`): an open
 * menu keeps them up while the film plays, at most [MENU_MS] from the last touch, and a touch (or a D-pad move inside
 * the menu) starts that count again; paused, loading or scrubbing, they stay as before.
 */
object ControlsHide {
    const val QUIET_MS = 3_000L
    const val MENU_MS = 25_000L

    /** Milliseconds after the last touch the controls fade, or null: they stay (paused, or the scrubber held). */
    fun after(playing: Boolean, menuOpen: Boolean, scrubbing: Boolean): Long? = when {
        !playing || scrubbing -> null
        menuOpen -> MENU_MS
        else -> QUIET_MS
    }
}

/**
 * Day 11 review fixes (D11-14, docs/PLAY-NOW.md "Day 11 review fixes: Android"): when the player's words show over the
 * picture. They showed only while loading or while a touch kept the controls up ([visible]), and [visible] stays false
 * once the controls faded while the film played. At the download edge the film paused with the controls faded: the
 * controls came back (paused, they are drawn), but "Still downloading. You can watch up to 3:50." stayed hidden until a
 * tap. The words now show whenever the controls are drawn ([controlsDrawn]: paused and not loading), and while loading,
 * as before; an error card hides them.
 */
object PlayerNote {
    /** The controls are drawn: shown by a touch, an error card, or the film paused and not loading. */
    fun controlsDrawn(visible: Boolean, error: String?, playing: Boolean, busy: Boolean): Boolean =
        visible || error != null || (!playing && !busy)

    fun shows(note: String?, error: String?, busy: Boolean, visible: Boolean, playing: Boolean): Boolean =
        note != null && error == null && (busy || controlsDrawn(visible, error, playing, busy))

    /**
     * Day 15 (D14-11, docs/PLAY-NOW.md "Day 15: apps"): the top of the "Started here. Playback on your other screen …
     * was stopped" band (PlayerScreen's `notice`), in dp below the safe area. It sat 40 dp down, across the heading's
     * second line ("S1 E3 · Plain Sight") whenever the controls showed. It now starts under the heading:
     * [HEADING_PAD] around a row of the back button ([BACK_DP], phone) or the title and episode lines ([lineSp] each,
     * Material's 24 sp body line; scaled by the device's [fontScale]), then [GAP_DP]. The same place with the controls
     * hidden, so the band doesn't jump as they fade.
     */
    fun noticeTopDp(tv: Boolean, fontScale: Float = 1f): Int {
        val lines = (2 * lineSp(tv) * fontScale).toInt() + 1
        return HEADING_PAD * 2 + maxOf(if (tv) 0 else BACK_DP, lines) + GAP_DP
    }

    const val HEADING_PAD = 12 // the heading row's padding (PlayerScreen Controls: `.padding(12.dp)`)
    const val BACK_DP = 44 // the phone's round Back button
    const val GAP_DP = 8
    /** One heading line's height: the title (26 sp TV, 18 sp phone) is taller than Material's 24 sp line on the TV. */
    fun lineSp(tv: Boolean): Int = if (tv) 32 else 24
}

/**
 * Day 10 Android fixes (D10-5, docs/PLAY-NOW.md "Day 10: Android fixes"): where the remote starts in an open menu. On
 * the TV, with Español chosen, reopening Audio put focus on English (the first item), so Select picked English again.
 * Focus now starts on the checked item, as a TV's own menus do; nothing checked, on the first.
 */
object MenuFocus {
    fun start(checked: List<Boolean>): Int = checked.indexOf(true).coerceAtLeast(0)

    /** Tries ([TRY_MS] apart) while the popup's window takes focus and settles on its first item. */
    const val TRIES = 10
    const val TRY_MS = 50L
}

/**
 * Day 11 (docs/PLAY-NOW.md "Day 11: apps"; day 10's Next steps 4): where focus goes when the TV's controls come back.
 * After an Audio change reloaded the film, the controls faded 3 s after the picture came back, and the next key brought
 * them back on Play, always Play, so the Select meant for Audio paused the film. They now come back on the control the
 * viewer was on when they went ([left]), if that was within [KEEP_MS]; later, or from a control the remote can't be put
 * back on (Speed, Next), on Play as before. A D-pad skip with them hidden still brings them back on the scrubber.
 */
object ControlsFocus {
    const val PLAY = "Play"
    const val SCRUBBER = "Scrubber"

    /** How long after the controls went they come back where the viewer was. */
    const val KEEP_MS = 30_000L

    /**
     * The control to focus: [seek] (the controls came back for a D-pad skip) the scrubber; else [left], the control that
     * had focus when they went at [leftAt] (ms), if it is one of [restorable] and [now] is within [KEEP_MS]; else Play.
     */
    fun back(seek: Boolean, left: String?, leftAt: Long, now: Long, restorable: Set<String>): String = when {
        seek -> SCRUBBER
        left != null && left in restorable && now - leftAt <= KEEP_MS -> left
        else -> PLAY
    }
}
