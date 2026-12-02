package com.clearstream.android.ui

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** Day 28 (docs/PLAY-NOW.md "Day 28: how subtitles look"): no black box behind the words, an outline instead. */
class Day28SubtitleStyleTest {
    @Test fun whiteWordsWithABlackOutlineAndNoBox() {
        assertEquals("white words", 0xFFFFFFFF.toInt(), SubtitleStyle.FOREGROUND)
        assertEquals("no box behind them (Android's default caption style draws a solid black one)", 0, SubtitleStyle.BACKGROUND ushr 24)
        assertEquals("no window either", 0, SubtitleStyle.WINDOW ushr 24)
        assertEquals("a black edge", 0xFF000000.toInt(), SubtitleStyle.EDGE)
        assertTrue("larger than Media3's default 0.0533, not smaller (round 2)", SubtitleStyle.TEXT_SIZE in 0.055f..0.062f)
        assertTrue("higher than Media3's default 0.08 (round 2)", SubtitleStyle.BOTTOM > 0.08f)
    }

    @Test fun aMembersOwnCaptionSettingsWin() {
        assertTrue(SubtitleStyle.ours(systemCaptionsOn = false))
        assertFalse("Accessibility's caption style, turned on by the member, is kept", SubtitleStyle.ours(systemCaptionsOn = true))
    }
}
