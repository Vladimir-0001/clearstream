package com.clearstream.android.player

import android.net.Uri
import androidx.media3.common.C
import androidx.media3.datasource.DataSpec
import androidx.media3.exoplayer.source.LoadEventInfo
import androidx.media3.exoplayer.source.MediaLoadData
import androidx.media3.exoplayer.upstream.DefaultLoadErrorHandlingPolicy
import androidx.media3.exoplayer.upstream.LoadErrorHandlingPolicy
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.IOException

/**
 * Day 23 (docs/PLAY-NOW.md "Day 23: Get & play on Android" item 3, docs/STREAMING.md "Day 22: P0"): a NAS back while the
 * buffer plays is asked again within 2 s, by Media3's own loads (event HLS: Get & play's path, a file still downloading)
 * and by the greedy feed. Media3's own delays were 0, 1, 2, 3, 4, 5, 5… s; the feed's 0.5 s doubling to 8 s.
 */
@androidx.annotation.OptIn(markerClass = [androidx.media3.common.util.UnstableApi::class])
class Day23PlayThroughTest {
    // No android.net.Uri in a JVM test (and the policy reads only the error and its count): the load's own facts are empty.
    private val empty: LoadEventInfo = LoadEventInfo::class.java.getConstructor(Long::class.javaPrimitiveType, DataSpec::class.java,
        Uri::class.java, Map::class.java, Long::class.javaPrimitiveType, Long::class.javaPrimitiveType, Long::class.javaPrimitiveType)
        .newInstance(0L, null, null, emptyMap<String, List<String>>(), 0L, 0L, 0L)
    private fun info(errors: Int, e: IOException = IOException("connection reset")) =
        LoadErrorHandlingPolicy.LoadErrorInfo(empty, MediaLoadData(C.DATA_TYPE_MEDIA), e, errors)

    @Test fun mediaLoadsAreAskedAgainWithinTwoSeconds() {
        val before = DefaultLoadErrorHandlingPolicy()
        val now = PlayThrough.Policy()
        val old = (1..8).map { before.getRetryDelayMsFor(info(it)) }
        val new = (1..8).map { now.getRetryDelayMsFor(info(it)) }
        assertEquals("Media3 1.5.1's own delays (the 5 s gaps the day-22 P0 named)", listOf(0L, 1000, 2000, 3000, 4000, 5000, 5000, 5000), old)
        assertEquals(listOf(0L, 1000, 2000, 2000, 2000, 2000, 2000, 2000), new)
        assertEquals("the retries before an error may end a dry load stay Media3's", before.getMinimumLoadableRetryCount(C.DATA_TYPE_MEDIA),
            now.getMinimumLoadableRetryCount(C.DATA_TYPE_MEDIA))
    }

    @Test fun whatMedia3NeverRetriesStaysThatWay() {
        assertEquals(C.TIME_UNSET, PlayThrough.retryDelay(C.TIME_UNSET))
        assertEquals(C.TIME_UNSET, PlayThrough.Policy().getRetryDelayMsFor(info(1, java.io.FileNotFoundException("gone"))))
    }

    @Test fun theFeedAsksAgainWithinTwoSeconds() {
        assertEquals(listOf(500L, 1000, 2000, 2000, 2000, 2000, 2000, 2000), (0..7).map(PlayThrough::feedBackoff))
        assertTrue((0..50).all { PlayThrough.feedBackoff(it) <= PlayThrough.MAX_GAP_MS })
    }
}
