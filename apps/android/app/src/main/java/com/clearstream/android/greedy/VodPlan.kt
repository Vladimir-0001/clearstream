package com.clearstream.android.greedy

import java.net.URI
import kotlin.math.roundToLong

/** One fragment of the server's full-timeline VOD playlist (`app/vod.py`): its own init section and media. */
data class Fragment(
    val index: Int,
    val init: String,
    val media: String,
    val start: Double,
    val duration: Double,
) {
    val end: Double get() = start + duration
}

/**
 * The fragment plan of a VOD session. The server cuts the same file the same way in every session, so the
 * plan (and so the stored fragments) outlives sessions, tokens, server restarts and app restarts.
 */
class VodPlan(val fragments: List<Fragment>, val text: String) {
    val size: Int get() = fragments.size
    val duration: Double get() = fragments.lastOrNull()?.end ?: 0.0

    /** Index of the fragment that plays at [seconds] (the last one past the end). */
    fun indexAt(seconds: Double): Int {
        if (fragments.isEmpty()) return -1
        var lo = 0
        var hi = fragments.size - 1
        while (lo < hi) {
            val mid = (lo + hi) / 2
            if (seconds < fragments[mid].end) hi = mid else lo = mid + 1
        }
        return lo
    }

    /** Stored indices as merged time ranges in seconds, for the scrubber's lighter band. */
    fun ranges(indices: Collection<Int>): List<ClosedFloatingPointRange<Double>> {
        val out = mutableListOf<ClosedFloatingPointRange<Double>>()
        for (i in indices.filter { it in fragments.indices }.sorted()) {
            val f = fragments[i]
            val last = out.lastOrNull()
            if (last != null && kotlin.math.abs(last.endInclusive - f.start) < 0.01) {
                out[out.size - 1] = last.start..f.end
            } else {
                out += f.start..f.end
            }
        }
        return out
    }

    /** Same plan: same fragment durations, so a new session's fragments line up with stored ones. */
    fun samePlanAs(other: VodPlan): Boolean = planHash(text) == planHash(other.text)

    companion object {
        fun parse(text: String, playlistUrl: String): VodPlan {
            val base = URI(playlistUrl)
            val out = mutableListOf<Fragment>()
            var init: String? = null
            var duration: Double? = null
            var start = 0.0
            for (raw in text.lineSequence()) {
                val line = raw.trim()
                when {
                    line.startsWith("#EXT-X-MAP:") -> {
                        val uri = Regex("URI=\"([^\"]+)\"").find(line)?.groupValues?.get(1) ?: ""
                        init = base.resolve(uri).toString()
                    }
                    line.startsWith("#EXTINF:") ->
                        duration = line.removePrefix("#EXTINF:").substringBefore(',').trim().toDoubleOrNull()
                    line.isNotEmpty() && !line.startsWith("#") && duration != null -> {
                        val media = base.resolve(line).toString()
                        out += Fragment(out.size, init ?: media, media, start, duration)
                        start += duration
                        duration = null
                    }
                }
            }
            return VodPlan(out, text)
        }
    }
}

/**
 * FNV-1a over the playlist's EXTINF values joined by commas, in base 36: the same hash the web player uses
 * (`greedyName` in app/static/app.js), so both describe a fragment plan the same way.
 */
fun planHash(playlist: String): String {
    val plan = Regex("#EXTINF:([\\d.]+)").findAll(playlist).joinToString(",") { it.groupValues[1] }
    var hash = 0x811c9dc5.toInt()
    for (ch in plan) hash = (hash xor ch.code) * 0x01000193
    return java.lang.Long.toString(hash.toLong() and 0xffffffffL, 36)
}

/**
 * Cache key for one film's fragments: media id + file mtime + session parameters (audio track, HEVC, forced
 * conversion) + plan hash. A new file version or another audio track never reuses the wrong fragments.
 */
fun filmKey(mediaId: Long, mtime: Double, params: String, playlist: String): String =
    "$mediaId-${mtime.roundToLong()}-$params-${planHash(playlist)}"

/**
 * Session parameters part of the cache key, as the web player spells them (`a0`, `a1h`, `a0f`). Day 25: [audio] null
 * is a session with every soundtrack (`aall`): its fragments are the same whichever one plays.
 */
fun sessionParams(audio: Int?, hevc: Boolean, force: Boolean): String =
    "a${audio ?: "all"}${if (hevc) "h" else ""}${if (force) "f" else ""}"

/** Which fragment and part a session URL names: `.../init00012.mp4?...` or `.../seg00012.m4s?...`. */
data class FragmentRef(val index: Int, val init: Boolean)

private val FRAGMENT_PATH = Regex("/(init|seg)(\\d{5})\\.(mp4|m4s)$")

fun fragmentRef(url: String): FragmentRef? {
    val path = runCatching { URI(url).path }.getOrNull() ?: return null
    val m = FRAGMENT_PATH.find(path) ?: return null
    val init = m.groupValues[1] == "init"
    if (init != (m.groupValues[3] == "mp4")) return null
    return FragmentRef(m.groupValues[2].toInt(), init)
}
