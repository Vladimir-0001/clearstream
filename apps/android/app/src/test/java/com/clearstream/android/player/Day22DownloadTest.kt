package com.clearstream.android.player

import com.clearstream.android.api.Downloading
import com.clearstream.android.api.PlaybackInfo
import kotlinx.serialization.json.Json
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Day 22 (docs/PLAY-NOW.md "Day 22: Who's watching? on Android TV and Roku", item 3): playback-info's day-21 flags
 * (docs/STREAMING.md "Day 21"). `download_unknown`: the NAS couldn't ask its download client, which is not "finished";
 * `downloading.speed` / `.arriving`: the web's words at the download's edge.
 */
class Day22DownloadTest {
    private val json = Json { ignoreUnknownKeys = true; coerceInputValues = true; explicitNulls = false }

    @Test fun theFlagsAreRead() {
        val frozen = json.decodeFromString(PlaybackInfo.serializer(),
            """{"mode":"hls","convertible":true,"download_unknown":true,"downloading":{"fraction":0.2999,"playable_seconds":215.96,"speed":null,"arriving":null}}""")
        assertTrue(frozen.downloadUnknown)
        assertEquals(215.96, frozen.downloading!!.playableSeconds!!, 0.0)
        assertNull(frozen.downloading!!.speed)
        val moving = json.decodeFromString(PlaybackInfo.serializer(),
            """{"mode":"hls","downloading":{"fraction":0.3,"playable_seconds":218.0,"speed":204797,"arriving":true}}""")
        assertFalse("an older NAS, or one that knows", moving.downloadUnknown)
        assertEquals(204797.0, moving.downloading!!.speed!!, 0.0)
        assertEquals(true, moving.downloading!!.arriving)
    }

    @Test fun notKnownIsNotFinished() {
        // Before: an answer without `downloading` (qBittorrent didn't answer, nothing remembered) ended the edge, so the
        // film played on as finished into what isn't on disk.
        assertEquals(266.0, EventEdge.next(266.0, null, unknown = true)!!, 0.0)
        assertEquals("a remembered download's old figure never moves the edge", 266.0,
            EventEdge.next(266.0, Downloading(0.3, 215.0), unknown = true)!!, 0.0)
        assertNull("a NAS that knows it finished", EventEdge.next(266.0, null))
        assertEquals(270.0, EventEdge.next(266.0, Downloading(0.99, 270.0))!!, 0.0)
    }

    @Test fun theWaitWordsSayWhatTheNasSays() {
        val start = "Still downloading. You can watch up to 4:27."
        val end = " It goes on by itself once more has downloaded."
        assertEquals("$start Your library is slow to answer right now.$end", EventEdge.waitWords(267.0, Downloading(0.3, 267.0, 0.0, false), unknown = true))
        assertEquals("$start The next part is still on its way.$end", EventEdge.waitWords(267.0, Downloading(0.3, 267.0, 850_000.0, false)))
        assertEquals("a slow piece holds the start while pieces land", "$start The next part is still on its way.$end",
            EventEdge.waitWords(267.0, Downloading(0.3, 267.0, 0.0, true)))
        assertEquals("$start Nothing is arriving right now.$end", EventEdge.waitWords(267.0, Downloading(0.3, 267.0, 0.0, null)))
        assertEquals("an older NAS: the day-12 words", "$start$end", EventEdge.waitWords(267.0, Downloading(0.3, 267.0)))
        assertEquals("$start$end", EventEdge.waitWords(267.0))
        assertTrue("still the edge's own words (EventEdge.edgeWords)", EventEdge.edgeWords(EventEdge.waitWords(267.0, null, true)))
        for (w in listOf(EventEdge.waitWords(267.0, null, true), EventEdge.waitWords(267.0, Downloading(0.3, 267.0, 0.0, false)))) {
            assertFalse(w, w.contains("damaged", ignoreCase = true))
        }
    }
}
