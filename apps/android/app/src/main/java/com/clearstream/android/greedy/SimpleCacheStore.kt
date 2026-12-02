package com.clearstream.android.greedy

import android.content.SharedPreferences
import android.net.Uri
import androidx.annotation.OptIn
import androidx.media3.common.C
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.DataSpec
import androidx.media3.datasource.PlaceholderDataSource
import androidx.media3.datasource.cache.CacheDataSink
import androidx.media3.datasource.cache.CacheDataSource
import androidx.media3.datasource.cache.ContentMetadata
import androidx.media3.datasource.cache.ContentMetadataMutations
import androidx.media3.datasource.cache.SimpleCache
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.File

/**
 * Fragments on device storage in Media3's [SimpleCache] (written with [CacheDataSink], read with
 * [CacheDataSource]). Keys are `<film>/<index>.i` (init section) and `<film>/<index>.m` (media). Eviction is
 * whole films, least recently watched first, under [budget] ([evictionPlan]); the cache itself uses a no-op
 * evictor so it never removes part of a film behind the feed's back.
 */
@OptIn(UnstableApi::class)
class SimpleCacheStore(
    private val cache: SimpleCache,
    private val dir: File,
    private val prefs: SharedPreferences,
    private val budget: () -> Long,
) : FragmentStore {
    private val metaKey = "films"

    private fun key(film: String, index: Int, init: Boolean) = "$film/$index.${if (init) "i" else "m"}"

    private fun filmOf(key: String) = key.substringBeforeLast('/', "")

    private fun length(key: String): Long = ContentMetadata.getContentLength(cache.getContentMetadata(key))

    private fun complete(key: String): Boolean {
        val len = length(key)
        return len >= 0 && cache.isCached(key, 0, len)
    }

    @Synchronized override fun stored(film: String): Set<Int> {
        val parts = HashMap<Int, Int>()
        for (k in cache.keys) {
            if (filmOf(k) != film || !complete(k)) continue
            val index = k.substringAfterLast('/').substringBefore('.').toIntOrNull() ?: continue
            parts[index] = (parts[index] ?: 0) + 1
        }
        return parts.filterValues { it == 2 }.keys
    }

    override fun read(film: String, index: Int, init: Boolean): ByteArray? {
        val k = key(film, index, init)
        if (!complete(k)) return null
        val source = CacheDataSource(cache, PlaceholderDataSource.INSTANCE)
        return try {
            source.open(DataSpec.Builder().setUri(Uri.parse("clearstream-cache://$k")).setKey(k).build())
            val out = ByteArrayOutputStream(maxOf(0, length(k).toInt()))
            val buf = ByteArray(64 * 1024)
            while (true) {
                val n = source.read(buf, 0, buf.size)
                if (n == C.RESULT_END_OF_INPUT) break
                out.write(buf, 0, n)
            }
            out.toByteArray()
        } catch (e: Exception) {
            null
        } finally {
            runCatching { source.close() }
        }
    }

    @Synchronized override fun write(film: String, index: Int, init: ByteArray, media: ByteArray): Boolean {
        val need = (init.size + media.size).toLong()
        val plan = evictionPlan(films(), film, need, effectiveBudget())
        if (plan == null) {
            android.util.Log.i("Clearstream", "budget full for $film (${effectiveBudget()} bytes)")
            return false
        }
        plan.forEach(::removeFilm)
        // Keep 512 MB of the disk free for the system and other apps, whatever the budget says.
        if (dir.usableSpace < need + 512L * 1024 * 1024) return false
        return try {
            put(key(film, index, true), init)
            put(key(film, index, false), media)
            if (meta().optJSONObject(film) == null) touch(film, "")
            true
        } catch (e: Exception) {
            android.util.Log.w("Clearstream", "storing fragment $index of $film failed", e)
            cache.removeResource(key(film, index, true))
            cache.removeResource(key(film, index, false))
            false
        }
    }

    private fun put(key: String, bytes: ByteArray) {
        cache.removeResource(key) // a partial earlier write: start the key over
        // SimpleCache only lets the holder of a span's lock write it.
        val hole = cache.startReadWriteNonBlocking(key, 0, bytes.size.toLong())
            ?: throw java.io.IOException("fragment $key is being written elsewhere")
        try {
            val sink = CacheDataSink(cache, C.LENGTH_UNSET.toLong())
            sink.open(DataSpec.Builder().setUri(Uri.parse("clearstream-cache://$key")).setKey(key)
                .setLength(bytes.size.toLong()).build())
            sink.write(bytes, 0, bytes.size)
            sink.close()
        } finally {
            cache.releaseHoleSpan(hole)
        }
        val mutations = ContentMetadataMutations()
        ContentMetadataMutations.setContentLength(mutations, bytes.size.toLong())
        cache.applyContentMetadataMutations(key, mutations)
    }

    /** The configured budget, but never more than the disk can hold next to what is stored already. */
    private fun effectiveBudget(): Long {
        val room = dir.usableSpace + usage() - 512L * 1024 * 1024
        return minOf(budget(), maxOf(0L, room))
    }

    private fun removeFilm(film: String) {
        cache.keys.filter { filmOf(it) == film }.forEach(cache::removeResource)
        val m = meta()
        m.remove(film)
        prefs.edit().putString(metaKey, m.toString()).apply()
    }

    private fun meta(): JSONObject = runCatching { JSONObject(prefs.getString(metaKey, "{}") ?: "{}") }
        .getOrDefault(JSONObject())

    @Synchronized override fun touch(film: String, title: String) {
        val m = meta()
        val entry = m.optJSONObject(film) ?: JSONObject()
        entry.put("used", System.currentTimeMillis())
        if (title.isNotEmpty() || !entry.has("title")) entry.put("title", title)
        m.put(film, entry)
        prefs.edit().putString(metaKey, m.toString()).apply()
    }

    @Synchronized override fun usage(): Long = cache.cacheSpace

    @Synchronized override fun films(): List<FilmUsage> {
        val bytes = HashMap<String, Long>()
        for (k in cache.keys) {
            val film = filmOf(k)
            bytes[film] = (bytes[film] ?: 0) + cache.getCachedBytes(k, 0, C.LENGTH_UNSET.toLong())
        }
        val m = meta()
        return bytes.map { (film, size) ->
            val entry = m.optJSONObject(film)
            FilmUsage(film, size, entry?.optLong("used") ?: 0L, entry?.optString("title") ?: "")
        }
    }

    @Synchronized override fun clear() {
        cache.keys.toList().forEach(cache::removeResource)
        prefs.edit().remove(metaKey).apply()
    }
}
