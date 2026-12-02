package com.clearstream.android.player

import com.clearstream.android.api.PlaybackInfo

/**
 * Day 27 review (M1, docs/DOWNLOADS.md "Day 27: every Play resumes"): [PlaybackController.prefetch] is a look. It asks
 * playback-info without `play` from a title page or Home's first Continue watching card, so the NAS never resumes a
 * paused download for it. Play may use that answer as its own, unless it said the file's start isn't on the NAS yet
 * ("unreadable"). Then the press asks again with `play`, which resumes the paused download the file belongs to (and
 * the start may have arrived since the look).
 */
object PrefetchedInfo {
    /** The prefetched answer the press may use as its own, or null: ask again, with `play`. */
    fun usable(prefetched: PlaybackInfo?): PlaybackInfo? = prefetched?.takeIf { it.mode != "unreadable" }
}
