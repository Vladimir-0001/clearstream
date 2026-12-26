package com.clearstream.android.player

import android.content.Context
import android.net.Uri
import android.os.Looper
import android.os.SystemClock
import androidx.annotation.OptIn
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.MimeTypes
import androidx.media3.common.Player
import androidx.media3.common.TrackSelectionOverride
import androidx.media3.common.TrackSelectionParameters
import androidx.media3.common.Tracks
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.BaseDataSource
import androidx.media3.datasource.DataSource
import androidx.media3.datasource.DataSourceUtil
import androidx.media3.datasource.DataSpec
import androidx.media3.exoplayer.DefaultRenderersFactory
import androidx.media3.exoplayer.Renderer
import androidx.media3.exoplayer.drm.DrmSessionManagerProvider
import androidx.media3.exoplayer.source.MediaSource
import androidx.media3.exoplayer.source.MergingMediaSource
import androidx.media3.exoplayer.source.SingleSampleMediaSource
import androidx.media3.exoplayer.text.TextOutput
import androidx.media3.exoplayer.text.TextRenderer
import androidx.media3.datasource.HttpDataSource
import androidx.media3.exoplayer.upstream.DefaultLoadErrorHandlingPolicy
import androidx.media3.exoplayer.upstream.LoadErrorHandlingPolicy
import com.clearstream.android.api.SubtitleTrack
import java.io.InterruptedIOException

/**
 * Day 24 P0 (apps/android/README.md "Day 24 P0: subtitles without a reload"): every text track is on the media item from
 * the first build, and Subtitles only changes the track selection. The film is never prepared again for it.
 */
@OptIn(UnstableApi::class)
object SubtitleSwitch {
    const val WAITING = "Getting the subtitles ready…"
    /** app/subtitles.py PARTIAL_NOTE: a cold track's cues read so far; the server expects the player to ask again. */
    private val PARTIAL = "NOTE clearstream-partial".toByteArray()
    private val BOM = byteArrayOf(0xEF.toByte(), 0xBB.toByte(), 0xBF.toByte())
    const val AGAIN_MS = 2_000L // each ask itself waits up to the server's PARTIAL_AFTER (6 s)
    /** Partial answers in a row with no new bytes (about 8 s each, so ~2 min) before the wait ends. A failed read is a
     *  422, so a partial that doesn't grow is a read still crossing a stretch with no dialogue (day 24 review). */
    const val STALLED_ASKS = 15
    /** The server reads for max(180 s, size / 15 MB/s) (app/subtitles.py `_extraction`); 25 min covers a 22 GB file. */
    const val CEILING_MS = 25 * 60_000L
    /** A subtitle load's network errors, asked again every [AGAIN_MS]: about a minute of NAS drop ([TextPolicy]). */
    const val TEXT_TRIES = 30

    /**
     * Bug #26 (apps/android/README.md): the tracks this player offers. An `action` entry ("Get English subtitles") is a
     * press the server runs only with the viewer's `at` (a 409 without it), and this player has no press: never offered.
     */
    fun offered(tracks: List<SubtitleTrack>): List<SubtitleTrack> = tracks.filter { it.action == null }

    /** Every track, the chosen one flagged so the first selection lands on it before the player lists its tracks. */
    fun configurations(tracks: List<SubtitleTrack>, chosen: String?, uri: (SubtitleTrack) -> Uri): List<MediaItem.SubtitleConfiguration> =
        tracks.map { t ->
            MediaItem.SubtitleConfiguration.Builder(uri(t))
                .setMimeType(MimeTypes.TEXT_VTT)
                .setLanguage(t.language)
                .setLabel(t.label)
                .setId(t.id)
                .setSelectionFlags(if (t.id == chosen) C.SELECTION_FLAG_DEFAULT or C.SELECTION_FLAG_FORCED else 0)
                .build()
        }

    /**
     * The selection for [chosen] (null: Off). [playing] null is a new media item: an override left from the last one
     * could name another film's track. Otherwise the chosen track's group is named exactly (two English tracks).
     */
    fun parameters(now: TrackSelectionParameters, tracks: List<SubtitleTrack>, chosen: String?, playing: Tracks?): TrackSelectionParameters {
        val b = now.buildUpon().clearOverridesOfType(C.TRACK_TYPE_TEXT).setTrackTypeDisabled(C.TRACK_TYPE_TEXT, chosen == null)
        if (chosen == null) return b.build()
        // The system's caption language must not pick another track than the chosen one.
        b.setPreferredTextLanguage(tracks.firstOrNull { it.id == chosen }?.language).setPreferredTextRoleFlags(0)
            .setSelectUndeterminedTextLanguage(false)
        playing?.let { find(it, chosen) }?.let { (group, i) -> b.setOverrideForType(TrackSelectionOverride(group.mediaTrackGroup, i)) }
        return b.build()
    }

    /** The menu's choice, as a selection change: no setMediaItem, no prepare, no seek. */
    fun switch(player: Player, tracks: List<SubtitleTrack>, chosen: String?) {
        player.trackSelectionParameters = parameters(player.trackSelectionParameters, tracks, chosen, player.currentTracks)
    }

    /** onTracksChanged: once the player lists the tracks, the chosen one by its id if the first selection missed it. */
    fun settle(player: Player, tracks: List<SubtitleTrack>, chosen: String?) {
        val now = player.currentTracks
        if (chosen == null || selected(now) == chosen || find(now, chosen) == null) return
        switch(player, tracks, chosen)
    }

    fun selected(tracks: Tracks): String? = tracks.groups.filter { it.type == C.TRACK_TYPE_TEXT }
        .firstNotNullOfOrNull { g -> (0 until g.length).firstOrNull(g::isTrackSelected)?.let { g.getTrackFormat(it).id } }

    private fun find(tracks: Tracks, id: String): Pair<Tracks.Group, Int>? = tracks.groups.filter { it.type == C.TRACK_TYPE_TEXT }
        .firstNotNullOfOrNull { g -> (0 until g.length).firstOrNull { g.getTrackFormat(it).id == id }?.let { g to it } }

    fun partial(body: ByteArray): Boolean {
        val head = body.copyOf(minOf(64, body.size))
        val text = if (head.size >= 3 && head.copyOf(3).contentEquals(BOM)) head.copyOfRange(3, head.size) else head
        return String(text, Charsets.UTF_8).contains(String(PARTIAL, Charsets.UTF_8))
    }

    /**
     * The whole track: a partial answer is asked again (as the web player does) while the server's read goes on, so the
     * cues never stop at the point it had read to. The wait ends at a whole answer, after [STALLED_ASKS] answers in a
     * row that brought nothing new (the read stopped: then the cues read so far), or at [CEILING_MS]. [waiting] is told
     * once, when the first answer is partial.
     */
    fun whole(ask: () -> ByteArray, sleep: (Long) -> Unit, now: () -> Long, waiting: () -> Unit): ByteArray {
        val began = now()
        var body = ask()
        if (partial(body)) waiting()
        var stalled = 0
        while (partial(body) && stalled < STALLED_ASKS && now() - began < CEILING_MS) {
            sleep(AGAIN_MS)
            val next = ask()
            stalled = if (next.size > body.size) 0 else stalled + 1
            body = next
        }
        return body
    }

    /** One file of [track]: [whole], with [waiting] told (track, true) at a partial answer and (track, false) however it ends. */
    fun fetch(track: String?, ask: () -> ByteArray, sleep: (Long) -> Unit, now: () -> Long, waiting: (String?, Boolean) -> Unit): ByteArray {
        var waited = false
        try {
            return whole(ask, sleep, now) { waited = true; waiting(track, true) }
        } finally {
            if (waited) waiting(track, false) // a failed ask too: the note never outlives the wait
        }
    }

    /**
     * The player's note when [track]'s load starts waiting ([on]) or stops. Only the chosen track's wait is said or
     * taken down: a track switched away from keeps loading unseen (choosing it again reuses that load).
     */
    fun waitNote(note: String?, chosen: String?, track: String?, on: Boolean): String? = when {
        track == null || track != chosen -> note
        on -> note ?: WAITING
        note == WAITING -> null
        else -> note
    }

    /** Another track (or Off) chosen: the last one's wait is no longer what the viewer is waiting for. */
    fun changedNote(note: String?): String? = if (note == WAITING) null else note

    /**
     * Subtitle loads only. A 4xx (a picture track, no such track) ends the track at once. A dropped connection or a busy
     * NAS is asked again every [AGAIN_MS], [TEXT_TRIES] times, before the track ends for this film: Media3's own 3 tries
     * within about 3 s lost it to a short NAS drop.
     */
    class TextPolicy : DefaultLoadErrorHandlingPolicy() {
        override fun getRetryDelayMsFor(loadErrorInfo: LoadErrorHandlingPolicy.LoadErrorInfo): Long {
            val e = loadErrorInfo.exception
            if (e is HttpDataSource.InvalidResponseCodeException && e.responseCode in 400..499) return C.TIME_UNSET
            return if (super.getRetryDelayMsFor(loadErrorInfo) == C.TIME_UNSET) C.TIME_UNSET else AGAIN_MS
        }

        override fun getMinimumLoadableRetryCount(dataType: Int): Int = TEXT_TRIES
    }

    /**
     * Subtitles as single samples (loaded only once selected, and never holding up the film's prepare), a failed one
     * as the end of its track, not a player error. Media3's own side-loading (DefaultMediaSourceFactory 1.5.1) loads
     * every attached track at prepare, and the film starts only after each has answered: each embedded track would
     * read the whole file on the NAS at Play.
     */
    class Sources(
        private val film: MediaSource.Factory,
        private val text: DataSource.Factory,
        private val policy: LoadErrorHandlingPolicy,
    ) : MediaSource.Factory {
        override fun setDrmSessionManagerProvider(p: DrmSessionManagerProvider): MediaSource.Factory = apply { film.setDrmSessionManagerProvider(p) }
        override fun setLoadErrorHandlingPolicy(p: LoadErrorHandlingPolicy): MediaSource.Factory = apply { film.setLoadErrorHandlingPolicy(p) }
        override fun getSupportedTypes(): IntArray = film.supportedTypes

        override fun createMediaSource(mediaItem: MediaItem): MediaSource {
            val subtitles = mediaItem.localConfiguration?.subtitleConfigurations.orEmpty()
            if (subtitles.isEmpty()) return film.createMediaSource(mediaItem)
            val one = SingleSampleMediaSource.Factory(text).setLoadErrorHandlingPolicy(policy).setTreatLoadErrorsAsEndOfStream(true)
            val main = film.createMediaSource(mediaItem.buildUpon().setSubtitleConfigurations(emptyList()).build())
            return MergingMediaSource(main, *subtitles.map { one.createMediaSource(it, C.TIME_UNSET) }.toTypedArray())
        }
    }

    /** A single-sample WebVTT is decoded by the text renderer itself (Media3's legacy decoding). */
    class Renderers(context: Context) : DefaultRenderersFactory(context) {
        override fun buildTextRenderers(context: Context, output: TextOutput, outputLooper: Looper, extensionRendererMode: Int,
                                        out: ArrayList<Renderer>) {
            super.buildTextRenderers(context, output, outputLooper, extensionRendererMode, out)
            legacy(out)
        }
    }

    fun legacy(renderers: List<Renderer>) = renderers.filterIsInstance<TextRenderer>().forEach { it.experimentalSetLegacyDecodingEnabled(true) }

    /** Each subtitle file through [upstream], asked again while partial ([fetch]); [waiting] (track id, on) around a wait. */
    class Fetch(private val upstream: DataSource.Factory, private val waiting: (String?, Boolean) -> Unit) : DataSource.Factory {
        override fun createDataSource(): DataSource = Source()

        private inner class Source : BaseDataSource(/* isNetwork = */ true) {
            private var body = ByteArray(0)
            private var at = 0
            private var left = 0
            private var uri: Uri? = null
            private var opened = false

            override fun open(dataSpec: DataSpec): Long {
                uri = dataSpec.uri
                transferInitializing(dataSpec)
                body = fetch(dataSpec.uri.lastPathSegment?.substringBefore(".vtt"), { ask(dataSpec) }, ::pause,
                    SystemClock::elapsedRealtime, waiting)
                android.util.Log.i(PlayLog.TAG, "subtitle file ${dataSpec.uri.lastPathSegment} ${body.size} B${if (partial(body)) " partial" else ""}")
                at = minOf(dataSpec.position, body.size.toLong()).toInt()
                left = body.size - at
                if (dataSpec.length != C.LENGTH_UNSET.toLong()) left = minOf(left.toLong(), dataSpec.length).toInt()
                opened = true
                transferStarted(dataSpec)
                return left.toLong()
            }

            private fun ask(spec: DataSpec): ByteArray {
                val s = upstream.createDataSource()
                try {
                    s.open(spec.buildUpon().setPosition(0).setLength(C.LENGTH_UNSET.toLong()).build())
                    return DataSourceUtil.readToEnd(s)
                } finally {
                    s.close()
                }
            }

            private fun pause(ms: Long) {
                try {
                    Thread.sleep(ms)
                } catch (e: InterruptedException) {
                    throw InterruptedIOException("subtitle load cancelled") // the load was cancelled (Loader interrupts)
                }
            }

            override fun read(buffer: ByteArray, offset: Int, length: Int): Int {
                if (length == 0) return 0
                if (left == 0) return C.RESULT_END_OF_INPUT
                val n = minOf(length, left)
                System.arraycopy(body, at, buffer, offset, n)
                at += n
                left -= n
                bytesTransferred(n)
                return n
            }

            override fun getUri(): Uri? = uri

            override fun close() {
                if (opened) transferEnded()
                opened = false
                uri = null
            }
        }
    }
}
