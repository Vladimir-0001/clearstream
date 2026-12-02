package com.clearstream.android.ui

import com.clearstream.android.api.LibraryFile

/**
 * Day 16 (D15-6, docs/PLAY-NOW.md "Day 16: apps"): the season the title page's episodes open on. The page took the
 * library's resume (Continue watching's), else the first season. With nothing to resume (S2 E2 watched to its end, so
 * the button says "Play S2 E3"), or with the button on S2 E1 because S1 E4 is missing, the tabs opened on Season 1
 * while the button named another season's episode. Now: the
 * season the viewer picked ([picked]), else the season of the episode the main button is about ([TitleMain.Main]'s
 * episode or file: what it plays, or the episode it names while that one is on its way), else the resume's, else the
 * first. [seasons]: the page's seasons in order.
 */
object TitleSeason {
    fun opening(picked: Int?, main: TitleMain.Main?, resume: LibraryFile?, seasons: List<Int>): Int? {
        picked?.takeIf { it in seasons }?.let { return it }
        val about = main?.episode?.season ?: main?.file?.season ?: resume?.season
        return about?.takeIf { it in seasons } ?: seasons.firstOrNull()
    }
}
