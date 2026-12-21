package com.clearstream.android.shell

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** Day 38 (README "Day 38: the native video plane"): the rules behind the shell's native video plane. */
class PlaneRulesTest {
    @Test
    fun theNebulasDecoderReads544ToTheWebViewAnd1080ToANativePlayer() {
        // OMX.MS.AVC.Decoder: getSupportedHeightsFor(4096).upper = 544, isSizeSupported(1920, 1080) = true.
        assertEquals(544, PlaneRules.webHeight(listOf(544)))
        assertEquals(1080, PlaneRules.hwHeight { w, h -> w * h <= 1920 * 1088 })
        assertEquals("{\"web\":544,\"hw\":1080}", PlaneRules.capsJson(544, 1080))
    }

    @Test
    fun noHardwareDecoderReadsZeroSoThePageKeepsItsOwnPlayer() {
        assertEquals(0, PlaneRules.webHeight(emptyList()))
        assertEquals(0, PlaneRules.hwHeight { _, _ -> false })
        assertEquals(2160, PlaneRules.hwHeight { _, _ -> true })
        assertEquals(2160, PlaneRules.webHeight(listOf(1088, 2160)))
    }

    @Test
    fun playerErrorsMapToTheMediaErrorThePageAlreadyHandles() {
        assertEquals(2, PlaneRules.mediaError(2001)) // network connection failed
        assertEquals(2, PlaneRules.mediaError(2004)) // bad HTTP status
        assertEquals(4, PlaneRules.mediaError(3002)) // malformed playlist
        assertEquals(3, PlaneRules.mediaError(4003)) // decoding failed
        assertEquals(2, PlaneRules.mediaError(1000)) // unspecified
    }

    @Test
    fun aReportIsOneGuardedCallWithAnUnknownDurationAsMinusOne() {
        val js = PlaneRules.report(7, listOf("loadedmetadata", "durationchange"), 12.5, Double.NaN, true, false, 1, 20.0, 0)
        assertTrue(js.startsWith("window.__csPlane&&window.__csPlane({"))
        assertTrue(js, js.contains("\"c\":7,\"ev\":[\"loadedmetadata\",\"durationchange\"],\"t\":12.500,\"d\":-1,\"p\":true,\"e\":false,\"r\":1,\"b\":20.000,\"err\":0"))
    }

    @Test
    fun theRefererIsThePlaylistsOriginSoThePlainHttpLanGuardSeesThePage() {
        // Day 38 review: a downloading film's event playlist has no playback token; without this Referer the LAN
        // address's guard (app/middleware.py _unproven_on_plain_http) answered ExoPlayer's Mozilla/ request with 403.
        assertEquals("http://192.168.1.12:8002/", PlaneRules.referer("http://192.168.1.12:8002/api/media/hls/abc/index.m3u8"))
        assertEquals("https://tv.example.ts.net/", PlaneRules.referer("https://tv.example.ts.net/api/media/hls/a/index.m3u8?playback_token=x"))
        assertEquals(null, PlaneRules.referer("file:///sdcard/x.m3u8"))
        assertEquals(null, PlaneRules.referer("http://user@192.168.1.12:8002/x"))
        assertEquals(null, PlaneRules.referer("not a url"))
    }
}
