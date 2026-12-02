package com.clearstream.android.player

import com.clearstream.android.api.Downloading
import com.clearstream.android.api.PlaybackInfo
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Test

/**
 * Day 27 review (M1, docs/DOWNLOADS.md "Day 27: every Play resumes"): Android's prefetch is a look, asked without
 * `play`. A press uses its answer only when the file can start; a prefetched "start isn't here" is asked again with
 * `play`, so the NAS resumes the paused download for the press and never for the look.
 */
class Day27PlayPathsTest {
    @Test fun aPrefetchedStartThatIsntHereIsAskedAgainByThePress() {
        assertNull(PrefetchedInfo.usable(PlaybackInfo(mode = "unreadable", reason = "The start of this file is still downloading.")))
        assertNull(PrefetchedInfo.usable(null))
    }

    @Test fun aPrefetchedAnswerThatCanStartIsThePressesOwn() {
        val downloading = PlaybackInfo(mode = "remux", convertible = true, downloading = Downloading(fraction = 0.4))
        assertSame(downloading, PrefetchedInfo.usable(downloading))
        val finished = PlaybackInfo(mode = "direct")
        assertSame(finished, PrefetchedInfo.usable(finished))
    }
}
