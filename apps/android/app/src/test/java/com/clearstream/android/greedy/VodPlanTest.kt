package com.clearstream.android.greedy

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

fun playlist(token: String, durations: List<Double>): String = buildString {
    append("#EXTM3U\n#EXT-X-VERSION:7\n#EXT-X-PLAYLIST-TYPE:VOD\n#EXT-X-TARGETDURATION:7\n#EXT-X-MEDIA-SEQUENCE:0\n")
    append("#EXT-X-START:TIME-OFFSET=0.000000,PRECISE=YES\n")
    durations.forEachIndexed { i, d ->
        append("#EXT-X-MAP:URI=\"init%05d.mp4?playback_token=$token\"\n".format(i))
        append("#EXTINF:%.6f,\n".format(java.util.Locale.ROOT, d))
        append("seg%05d.m4s?playback_token=$token\n".format(i))
    }
    append("#EXT-X-ENDLIST\n")
}

class VodPlanTest {
    private val url = "https://nas.example.ts.net:8450/api/media/hls/abc123/index.m3u8?playback_token=T1"

    @Test fun parsesFragmentsWithTheirOwnInitSections() {
        val plan = VodPlan.parse(playlist("T1", listOf(6.006, 5.994, 3.25)), url)
        assertEquals(3, plan.size)
        assertEquals("https://nas.example.ts.net:8450/api/media/hls/abc123/init00001.mp4?playback_token=T1", plan.fragments[1].init)
        assertEquals("https://nas.example.ts.net:8450/api/media/hls/abc123/seg00002.m4s?playback_token=T1", plan.fragments[2].media)
        assertEquals(12.0, plan.fragments[2].start, 1e-9)
        assertEquals(15.25, plan.duration, 1e-9)
    }

    @Test fun planHashMatchesTheWebPlayer() {
        // Value computed with greedyName's FNV-1a in app/static/app.js for the same playlist.
        assertEquals("8i85tk", planHash(playlist("T1", listOf(6.006, 5.994, 3.25))))
    }

    @Test fun cacheKeyIgnoresSessionAndTokenButNotPlanOrParams() {
        val a = playlist("T1", listOf(6.0, 6.0, 2.5))
        val b = playlist("ANOTHER", listOf(6.0, 6.0, 2.5))
        val c = playlist("T1", listOf(6.0, 6.0, 2.6))
        assertEquals(filmKey(7, 1700000000.4, "a0", a), filmKey(7, 1700000000.4, "a0", b))
        assertTrue(filmKey(7, 1700000000.4, "a0", a) != filmKey(7, 1700000000.4, "a0", c))
        assertTrue(filmKey(7, 1700000000.4, "a0", a) != filmKey(7, 1700000000.4, "a1", a))
        assertTrue(filmKey(7, 1700000000.4, "a0", a) != filmKey(7, 1700000099.0, "a0", a))
        assertEquals("7-1700000000-a0-", filmKey(7, 1700000000.4, "a0", a).substringBeforeLast('-') + "-")
        assertEquals("a1hf", sessionParams(1, hevc = true, force = true))
        assertEquals("a0", sessionParams(0, hevc = false, force = false))
    }

    @Test fun samePlanAcrossSessions() {
        val one = VodPlan.parse(playlist("T1", listOf(6.0, 6.0)), url)
        val two = VodPlan.parse(playlist("T2", listOf(6.0, 6.0)), url.replace("abc123", "def456"))
        val other = VodPlan.parse(playlist("T2", listOf(6.0, 5.0)), url)
        assertTrue(one.samePlanAs(two))
        assertFalse(one.samePlanAs(other))
    }

    @Test fun indexAtAndRanges() {
        val plan = VodPlan.parse(playlist("T", listOf(6.0, 6.0, 6.0, 6.0)), url)
        assertEquals(0, plan.indexAt(0.0))
        assertEquals(1, plan.indexAt(6.0))
        assertEquals(2, plan.indexAt(17.9))
        assertEquals(3, plan.indexAt(1000.0))
        assertEquals(listOf(0.0..12.0, 18.0..24.0), plan.ranges(listOf(3, 0, 1)))
    }

    @Test fun fragmentRefs() {
        assertEquals(FragmentRef(12, true), fragmentRef("https://h/api/media/hls/x/init00012.mp4?playback_token=a"))
        assertEquals(FragmentRef(3, false), fragmentRef("https://h/api/media/hls/x/seg00003.m4s"))
        assertNull(fragmentRef("https://h/api/media/hls/x/index.m3u8?playback_token=a"))
        assertNull(fragmentRef("https://h/api/media/hls/x/seg00003.mp4"))
    }

    @Test fun evictionTakesLeastRecentlyWatchedOtherFilmsWhole() {
        val films = listOf(FilmUsage("old", 300, 1), FilmUsage("mid", 300, 2), FilmUsage("now", 300, 3))
        assertEquals(emptyList<String>(), evictionPlan(films, "now", 100, 1000))
        assertEquals(listOf("old"), evictionPlan(films, "now", 200, 1000))
        assertEquals(listOf("old", "mid"), evictionPlan(films, "now", 500, 1000))
        assertNull(evictionPlan(films, "now", 800, 1000)) // the active film alone would not fit
    }
}
