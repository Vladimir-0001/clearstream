package com.clearstream.android.greedy

import android.net.Uri
import androidx.annotation.OptIn
import androidx.media3.common.C
import androidx.media3.common.PlaybackException
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.BaseDataSource
import androidx.media3.datasource.DataSource
import androidx.media3.datasource.DataSourceException
import androidx.media3.datasource.DataSpec

/**
 * The player's only way to the server for a greedy session. The session playlist is served from memory and
 * every init section and media fragment comes from the [GreedyFeed] (storage, memory, or fetched next in line),
 * so the player never opens a second, out-of-order connection to the encoder. Anything else (subtitles) goes
 * to [upstream].
 */
@OptIn(UnstableApi::class)
class GreedyDataSource(
    private val feed: () -> GreedyFeed?,
    private val upstream: DataSource,
) : BaseDataSource(/* isNetwork = */ true) {
    private var data: ByteArray? = null
    private var offset = 0
    private var remaining = 0L
    private var uri: Uri? = null
    private var upstreamOpen = false
    private var opened = false

    override fun open(dataSpec: DataSpec): Long {
        uri = dataSpec.uri
        val current = feed()
        val url = dataSpec.uri.toString()
        val ref = fragmentRef(url)
        val bytes = when {
            current != null && dataSpec.uri.path?.endsWith("/index.m3u8") == true -> playerPlaylist(current.plan.text).toByteArray()
            current != null && ref != null -> {
                val t0 = System.nanoTime()
                current.get(ref.index, ref.init).also {
                    if (com.clearstream.android.BuildConfig.DEBUG) android.util.Log.d("CSFeed", "read ${if (ref.init) "init" else "seg"} ${ref.index} " +
                        "pos=${dataSpec.position} ${it.size}B in ${(System.nanoTime() - t0) / 1_000_000}ms")
                }
            }
            else -> null
        }
        if (bytes == null) {
            upstreamOpen = true
            return upstream.open(dataSpec)
        }
        transferInitializing(dataSpec)
        if (dataSpec.position > bytes.size) {
            throw DataSourceException(PlaybackException.ERROR_CODE_IO_READ_POSITION_OUT_OF_RANGE)
        }
        offset = dataSpec.position.toInt()
        val available = (bytes.size - offset).toLong()
        remaining = if (dataSpec.length != C.LENGTH_UNSET.toLong()) minOf(dataSpec.length, available) else available
        data = bytes
        opened = true
        transferStarted(dataSpec)
        return remaining
    }

    override fun read(buffer: ByteArray, offset: Int, length: Int): Int {
        if (upstreamOpen) return upstream.read(buffer, offset, length)
        if (length == 0) return 0
        if (remaining == 0L) return C.RESULT_END_OF_INPUT
        val bytes = data ?: return C.RESULT_END_OF_INPUT
        val n = minOf(length.toLong(), remaining).toInt()
        System.arraycopy(bytes, this.offset, buffer, offset, n)
        this.offset += n
        remaining -= n
        bytesTransferred(n)
        return n
    }

    override fun getUri(): Uri? = if (upstreamOpen) upstream.uri else uri

    override fun close() {
        if (upstreamOpen) {
            upstreamOpen = false
            upstream.close()
        } else if (opened) {
            opened = false
            transferEnded()
        }
        data = null
        uri = null
    }

    companion object {
        /**
         * The server cuts every fragment at a keyframe with its own init section (app/vod.py), so each one can be
         * decoded alone. Saying so lets ExoPlayer start and seek at a fragment start instead of decoding from the
         * previous keyframe up to the exact point (seen: 4 fragments decoded before the first frame of a resume).
         */
        fun playerPlaylist(text: String): String =
            if ("#EXT-X-INDEPENDENT-SEGMENTS" in text) text
            else text.replaceFirst("#EXTM3U\n", "#EXTM3U\n#EXT-X-INDEPENDENT-SEGMENTS\n")
    }

    class Factory(private val feed: () -> GreedyFeed?, private val upstream: DataSource.Factory) : DataSource.Factory {
        override fun createDataSource(): DataSource = GreedyDataSource(feed, upstream.createDataSource())
    }
}
