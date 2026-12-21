package com.clearstream.android.shell

import android.media.MediaCodecInfo
import android.media.MediaCodecList
import android.os.Build

/** Day 38: what the TV's hardware AVC decoders offer, as Chromium reads them and as a native player does (PlaneRules). */
object VideoCaps {
    @Volatile private var cached: String? = null

    fun json(): String = cached ?: probe().also { cached = it }

    private fun probe(): String = try {
        val decoders = MediaCodecList(MediaCodecList.REGULAR_CODECS).codecInfos.filter { info ->
            !info.isEncoder && hardware(info) && info.supportedTypes.any { it.equals("video/avc", ignoreCase = true) }
        }.mapNotNull { info -> runCatching { info.getCapabilitiesForType("video/avc").videoCapabilities }.getOrNull() }
        val web = PlaneRules.webHeight(decoders.mapNotNull { v ->
            runCatching { v.getSupportedHeightsFor(v.supportedWidths.upper).upper }.getOrNull()
        })
        val hw = PlaneRules.hwHeight { w, h ->
            decoders.any { v -> runCatching { v.isSizeSupported(w, h) && v.areSizeAndRateSupported(w, h, 30.0) }.getOrDefault(false) }
        }
        PlaneRules.capsJson(web, hw)
    } catch (_: Throwable) {
        PlaneRules.capsJson(0, 0) // no answer: the page keeps the WebView's own player
    }

    private fun hardware(info: MediaCodecInfo): Boolean =
        if (Build.VERSION.SDK_INT >= 29) info.isHardwareAccelerated
        else !info.name.startsWith("OMX.google.", true) && !info.name.startsWith("c2.android.", true)
}
