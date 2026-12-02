package com.clearstream.android.tv

import android.annotation.SuppressLint
import android.content.Context
import android.net.Uri
import android.os.Build
import android.util.Log
import androidx.tvprovider.media.tv.TvContractCompat
import androidx.tvprovider.media.tv.WatchNextProgram

/**
 * Android TV / Google TV home screen: the film or episode being watched appears in the system's
 * "Continue watching" (Play Next) row, and selecting it opens `clearstream://play/<media id>`, which resumes it.
 * Fire TV has no such row; there it does nothing. Programs are keyed by media id and removed when finished.
 */
object WatchNext {
    fun deepLink(mediaId: Long): Uri = Uri.parse("clearstream://play/$mediaId")

    fun mediaIdFrom(uri: Uri?): Long? =
        uri?.takeIf { it.scheme == "clearstream" && it.host == "play" }?.lastPathSegment?.toLongOrNull()

    private fun supported(context: Context) =
        Build.VERSION.SDK_INT >= 26 && context.packageManager.hasSystemFeature("android.software.leanback")

    @SuppressLint("RestrictedApi")
    fun update(
        context: Context, mediaId: Long, title: String, subtitle: String?, poster: String?,
        position: Double, duration: Double, episode: Boolean,
    ) {
        if (!supported(context) || duration <= 0) return
        runCatching {
            val existing = find(context, mediaId)
            if (position < 5 || position >= duration * 0.95) {
                existing?.let { context.contentResolver.delete(TvContractCompat.buildWatchNextProgramUri(it), null, null) }
                return
            }
            val program = WatchNextProgram.Builder()
                .setType(if (episode) TvContractCompat.WatchNextPrograms.TYPE_TV_EPISODE else TvContractCompat.WatchNextPrograms.TYPE_MOVIE)
                .setWatchNextType(TvContractCompat.WatchNextPrograms.WATCH_NEXT_TYPE_CONTINUE)
                .setLastEngagementTimeUtcMillis(System.currentTimeMillis())
                .setTitle(title)
                .setEpisodeTitle(subtitle)
                .setDescription(subtitle)
                .setLastPlaybackPositionMillis((position * 1000).toInt())
                .setDurationMillis((duration * 1000).toInt())
                .setInternalProviderId(mediaId.toString())
                .setIntentUri(deepLink(mediaId))
                .apply { poster?.let { setPosterArtUri(Uri.parse(it)) } }
                .build()
            if (existing != null) {
                context.contentResolver.update(TvContractCompat.buildWatchNextProgramUri(existing), program.toContentValues(), null, null)
            } else {
                context.contentResolver.insert(TvContractCompat.WatchNextPrograms.CONTENT_URI, program.toContentValues())
            }
        }.onFailure { Log.w("Clearstream", "watch next update failed", it) }
    }

    /**
     * Day 22 (tv/Who.kt): another person was chosen on Who's watching?, so the home screen's row (the last person's
     * films) goes: a shared TV never offers someone else's film as yours. The new person's fill it as they watch.
     */
    @SuppressLint("RestrictedApi")
    fun clear(context: Context) {
        if (!supported(context)) return
        runCatching {
            val ids = context.contentResolver.query(TvContractCompat.WatchNextPrograms.CONTENT_URI, WatchNextProgram.PROJECTION, null, null, null)
                ?.use { c -> buildList { while (c.moveToNext()) add(WatchNextProgram.fromCursor(c).id) } } ?: emptyList()
            for (id in ids) context.contentResolver.delete(TvContractCompat.buildWatchNextProgramUri(id), null, null)
        }.onFailure { Log.w("Clearstream", "watch next clear failed", it) }
    }

    @SuppressLint("RestrictedApi")
    private fun find(context: Context, mediaId: Long): Long? =
        context.contentResolver.query(TvContractCompat.WatchNextPrograms.CONTENT_URI, WatchNextProgram.PROJECTION, null, null, null)
            ?.use { c ->
                while (c.moveToNext()) {
                    val p = WatchNextProgram.fromCursor(c)
                    if (p.internalProviderId == mediaId.toString()) return@use p.id
                }
                null
            }
}
