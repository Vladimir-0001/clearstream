package com.clearstream.android.player

import com.clearstream.android.api.InventoryEpisode
import com.clearstream.android.greedy.GreedyDataSource
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ContinuityTest {
    private fun ep(s: Int, e: Int, status: String = "ready", id: Long = (s * 100 + e).toLong()) =
        InventoryEpisode(s, e, "E$e", status = status, mediaIds = if (status == "ready") listOf(id) else emptyList())

    @Test fun resumeOnlyBetweenFiveSecondsAndNinetyFivePercent() {
        assertEquals(0.0, resumePoint(3.0, 3600.0), 0.0)
        assertEquals(600.0, resumePoint(600.0, 3600.0), 0.0)
        assertEquals(0.0, resumePoint(3500.0, 3600.0), 0.0)
        assertEquals(0.0, resumePoint(10.0, 0.0), 0.0)
    }

    @Test fun nextEpisodeIsTheNextAiredRegularEpisodeWhenInTheLibrary() {
        val list = listOf(ep(0, 1), ep(1, 1), ep(1, 2), ep(1, 3, "missing"), ep(2, 1), ep(2, 2, "upcoming"))
        assertEquals(102L, nextEpisode(list, 1, 1)!!.mediaIds.first())
        assertNull(nextEpisode(list, 1, 2)) // S1E3 is missing: not skipped over silently
        assertEquals(201L, nextEpisode(listOf(ep(1, 1), ep(2, 1)), 1, 1)!!.mediaIds.first()) // across seasons
        assertNull(nextEpisode(list, 2, 1)) // only an unaired one is left
    }

    @Test fun remainingTimeClock() {
        assertEquals("-4:05", clock(245.0, negative = true))
        assertEquals("1:02:03", clock(3723.0))
        assertEquals("0:00", clock(-3.0))
    }

    @Test fun playerPlaylistDeclaresIndependentFragmentsOnce() {
        val text = "#EXTM3U\n#EXT-X-VERSION:7\n#EXTINF:6.0,\nseg00000.m4s\n#EXT-X-ENDLIST\n"
        val out = GreedyDataSource.playerPlaylist(text)
        assertTrue(out.startsWith("#EXTM3U\n#EXT-X-INDEPENDENT-SEGMENTS\n#EXT-X-VERSION:7"))
        assertEquals(out, GreedyDataSource.playerPlaylist(out))
    }
}
