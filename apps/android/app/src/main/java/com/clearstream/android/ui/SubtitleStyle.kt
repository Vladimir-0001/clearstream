package com.clearstream.android.ui

/**
 * Day 28 (owner: "subtitles that don't look as gross"; docs/PLAY-NOW.md "Day 28: how subtitles look"). The player
 * never set a subtitle style, so Media3 took Android's own caption style, whose default is white text on solid black
 * boxes. Now the web player's and the TV app's look: white text with a black outline, no box, sized to the picture
 * and lifted off the bottom edge. A member who turned on Android's caption settings (Accessibility) keeps theirs.
 */
object SubtitleStyle {
    const val FOREGROUND = 0xFFFFFFFF.toInt()
    const val BACKGROUND = 0x00000000 // no box behind the words
    const val WINDOW = 0x00000000
    const val EDGE = 0xFF000000.toInt()

    /** Of the view's height: a touch larger than Media3's own 0.0533, for a TV across the room (round 2). */
    const val TEXT_SIZE = 0.058f

    /** Of the view's height, between the words and the bottom edge: above Media3's 0.08 (round 2). */
    const val BOTTOM = 0.09f

    /** Android's own caption settings win only when the member turned them on. */
    fun ours(systemCaptionsOn: Boolean): Boolean = !systemCaptionsOn
}
