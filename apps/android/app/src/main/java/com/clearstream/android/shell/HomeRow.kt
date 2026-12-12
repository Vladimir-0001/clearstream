package com.clearstream.android.shell

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.doubleOrNull
import kotlinx.serialization.json.longOrNull

/*
 * Day 34 (docs/TV-HOME-SCREENS.md, README "Day 34"): the web TV app tells the shell what this person can continue
 * (`ClearstreamShell.publishContinue(json)`) and the shell mirrors it into the TV's Watch Next row. This file is the
 * contract's logic without Android classes, so JVM tests cover it (HomeRowTest). Everything the page sends is
 * untrusted input: it is validated here, never trusted.
 */

/** One film or episode to resume: what tv-web/www/js/core.js `watchNextJson` writes. */
data class HomeEntry(
    val id: Long, val title: String, val subtitle: String?, val poster: String?,
    val position: Double, val duration: Double, val episode: Boolean,
)

object HomeRow {
    const val MAX = 10
    private const val TITLE_MAX = 200

    /** What the page may publish: a list (maybe empty), or null when the text is not the v1 contract at all. */
    fun parse(text: String?): List<HomeEntry>? {
        if (text.isNullOrBlank() || text.length > 64 * 1024) return null
        val root = runCatching { Json.parseToJsonElement(text) }.getOrNull() as? JsonObject ?: return null
        if ((root["v"] as? JsonPrimitive)?.longOrNull != 1L) return null
        val items = root["items"] as? JsonArray ?: return null
        val seen = HashSet<Long>()
        val out = ArrayList<HomeEntry>()
        for (item in items) {
            val o = item as? JsonObject ?: continue
            val id = num(o["id"])?.longOrNull?.takeIf { it > 0 } ?: continue
            val title = text(o["title"])?.take(TITLE_MAX)?.takeIf { it.isNotBlank() } ?: continue
            val position = num(o["position"])?.doubleOrNull ?: continue
            val duration = num(o["duration"])?.doubleOrNull ?: continue
            // the same rule as tv/WatchNext.update: nothing to resume at the very start, nothing once finished
            if (!position.isFinite() || !duration.isFinite() || duration <= 0 || position < 5 || position >= duration * 0.95) continue
            if (!seen.add(id) || out.size >= MAX) continue
            out += HomeEntry(
                id, title, text(o["subtitle"])?.take(TITLE_MAX)?.takeIf { it.isNotBlank() }, poster(text(o["poster"])),
                position, duration, (o["episode"] as? JsonPrimitive)?.contentOrNull == "true",
            )
        }
        return out
    }

    /** A JSON number, not a string that reads as one. */
    private fun num(e: kotlinx.serialization.json.JsonElement?): JsonPrimitive? = (e as? JsonPrimitive)?.takeIf { !it.isString }

    private fun text(e: kotlinx.serialization.json.JsonElement?): String? =
        (e as? JsonPrimitive)?.takeIf { it.isString }?.content

    /** Art is fetched by the launcher with no cookie: only public http(s) pictures. */
    fun poster(url: String?): String? = url?.takeIf { it.length <= 2048 && Regex("^https?://[^\\s]+$", RegexOption.IGNORE_CASE).matches(it) }

    /** The Watch Next programs to delete: whatever the TV holds (internal provider id → row id) that is not wanted. */
    fun stale(existing: Map<String, Long>, wanted: List<HomeEntry>): List<Long> {
        val keep = wanted.map { it.id.toString() }.toSet()
        return existing.filterKeys { it !in keep }.values.toList()
    }

    /** `clearstream://tv/play/<media id>`, the TV shell's own link (the phone app keeps `clearstream://play/<id>`). */
    fun playId(scheme: String?, host: String?, segments: List<String>): Long? =
        if (scheme == "clearstream" && host == "tv" && segments.size == 2 && segments[0] == "play") segments[1].toLongOrNull()?.takeIf { it > 0 } else null
}
