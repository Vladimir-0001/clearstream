package com.clearstream.android.player

import android.net.Uri
import androidx.annotation.OptIn
import androidx.media3.common.C
import androidx.media3.common.DataReader
import androidx.media3.common.Format
import androidx.media3.common.MediaItem
import androidx.media3.common.Player
import androidx.media3.common.TrackSelectionOverride
import androidx.media3.common.TrackSelectionParameters
import androidx.media3.common.Tracks
import androidx.media3.common.util.ParsableByteArray
import androidx.media3.common.util.TimestampAdjuster
import androidx.media3.common.util.UnstableApi
import androidx.media3.common.util.Util
import androidx.media3.exoplayer.analytics.PlayerId
import androidx.media3.exoplayer.drm.DrmSessionManagerProvider
import androidx.media3.exoplayer.hls.DefaultHlsExtractorFactory
import androidx.media3.exoplayer.hls.HlsExtractorFactory
import androidx.media3.exoplayer.hls.HlsMediaChunkExtractor
import androidx.media3.exoplayer.source.MediaSource
import androidx.media3.exoplayer.upstream.LoadErrorHandlingPolicy
import androidx.media3.extractor.ExtractorInput
import androidx.media3.extractor.ExtractorOutput
import androidx.media3.extractor.SeekMap
import androidx.media3.extractor.TrackOutput
import androidx.media3.extractor.text.SubtitleParser

/**
 * Day 25 (apps/android/README.md "Day 25: audio without a reload"): a native VOD session asked for every soundtrack
 * (`all_audio`, docs/STREAMING.md "Day 25: every soundtrack in one session") carries them all in each fragment, in the
 * file's order, so Audio changes the track selection only, as Subtitles has since day 24. The film is never prepared
 * again for it, and the fragments already stored are the same for every soundtrack.
 */
@OptIn(UnstableApi::class)
object AudioSwitch {
    /** The `/hls` answer's `audio_tracks` for a session that carries every soundtrack. */
    const val EVERY = "all"

    /**
     * Media3 1.5.1's HLS keeps one sample queue per type of audio, video and metadata in a chunk, and a second audio track
     * goes to a discarding output (`HlsSampleStreamWrapper.getMappedTrackOutput`). The second and later soundtracks are
     * handed to it under this type, which gets a queue per track; their formats still say audio, so each is its own
     * audio group the selector can choose.
     */
    const val MORE_AUDIO = C.TRACK_TYPE_CUSTOM_BASE + 25

    /** The format id of the file's soundtrack [index] (0-based, as playback-info's `audio` lists them). */
    fun id(index: Int) = "a$index"

    /**
     * Every soundtrack of a chunk numbered in order as [id] and given a queue of its own. [chosen]: the item's soundtrack,
     * flagged default so the first selection lands on it before the player lists its tracks. Read once per item, so
     * a fragment's formats never change after a switch (a changed format would reconfigure the audio decoder).
     */
    class Output(private val out: ExtractorOutput, private val chosen: Int) : ExtractorOutput {
        private val order = mutableMapOf<Int, Int>()

        override fun track(id: Int, type: Int): TrackOutput {
            if (type != C.TRACK_TYPE_AUDIO) return out.track(id, type)
            val index = order.getOrPut(id) { order.size }
            return Track(out.track(id, if (index == 0) type else MORE_AUDIO), index, chosen)
        }

        override fun endTracks() = out.endTracks()
        override fun seekMap(seekMap: SeekMap) = out.seekMap(seekMap)
    }

    private class Track(private val out: TrackOutput, private val index: Int, private val chosen: Int) : TrackOutput {
        override fun format(format: Format) = out.format(
            format.buildUpon().setId(id(index)).setSelectionFlags(if (index == chosen) C.SELECTION_FLAG_DEFAULT else 0).build())

        override fun sampleData(input: DataReader, length: Int, allowEndOfInput: Boolean, sampleDataPart: Int): Int =
            out.sampleData(input, length, allowEndOfInput, sampleDataPart)

        override fun sampleData(data: ParsableByteArray, length: Int, sampleDataPart: Int) = out.sampleData(data, length, sampleDataPart)

        override fun sampleMetadata(timeUs: Long, flags: Int, size: Int, offset: Int, cryptoData: TrackOutput.CryptoData?) =
            out.sampleMetadata(timeUs, flags, size, offset, cryptoData)
    }

    /** Media3's own HLS chunk extractors, each writing through [Output]. */
    class Extractors(private val chosen: () -> Int, private val inner: HlsExtractorFactory = DefaultHlsExtractorFactory()) : HlsExtractorFactory {
        override fun createExtractor(uri: Uri, format: Format, muxedCaptionFormats: List<Format>?, timestampAdjuster: TimestampAdjuster,
                                     responseHeaders: Map<String, List<String>>, sniffingExtractorInput: ExtractorInput,
                                     playerId: PlayerId): HlsMediaChunkExtractor =
            Chunk(inner.createExtractor(uri, format, muxedCaptionFormats, timestampAdjuster, responseHeaders, sniffingExtractorInput, playerId), chosen())

        override fun setSubtitleParserFactory(subtitleParserFactory: SubtitleParser.Factory): HlsExtractorFactory =
            apply { inner.setSubtitleParserFactory(subtitleParserFactory) }

        override fun experimentalParseSubtitlesDuringExtraction(parseSubtitlesDuringExtraction: Boolean): HlsExtractorFactory =
            apply { inner.experimentalParseSubtitlesDuringExtraction(parseSubtitlesDuringExtraction) }

        override fun getOutputTextFormat(sourceFormat: Format): Format = inner.getOutputTextFormat(sourceFormat)
    }

    private class Chunk(private val inner: HlsMediaChunkExtractor, private val chosen: Int) : HlsMediaChunkExtractor {
        override fun init(extractorOutput: ExtractorOutput) = inner.init(Output(extractorOutput, chosen))
        override fun read(extractorInput: ExtractorInput): Boolean = inner.read(extractorInput)
        override fun isPackedAudioExtractor(): Boolean = inner.isPackedAudioExtractor
        override fun isReusable(): Boolean = inner.isReusable
        override fun recreate(): HlsMediaChunkExtractor = Chunk(inner.recreate(), chosen)
        override fun onTruncatedSegmentParsed() = inner.onTruncatedSegmentParsed()
    }

    /** HLS through [hls] (its extractors are [Extractors]); everything else (a file played directly) through [other]. */
    class Sources(private val other: MediaSource.Factory, private val hls: MediaSource.Factory) : MediaSource.Factory {
        override fun setDrmSessionManagerProvider(p: DrmSessionManagerProvider): MediaSource.Factory =
            apply { other.setDrmSessionManagerProvider(p); hls.setDrmSessionManagerProvider(p) }

        override fun setLoadErrorHandlingPolicy(p: LoadErrorHandlingPolicy): MediaSource.Factory =
            apply { other.setLoadErrorHandlingPolicy(p); hls.setLoadErrorHandlingPolicy(p) }

        override fun getSupportedTypes(): IntArray = other.supportedTypes

        override fun createMediaSource(mediaItem: MediaItem): MediaSource {
            val local = mediaItem.localConfiguration
            val type = local?.let { Util.inferContentTypeForUriAndMimeType(it.uri, it.mimeType) }
            return (if (type == C.CONTENT_TYPE_HLS) hls else other).createMediaSource(mediaItem)
        }
    }

    /**
     * The selection for soundtrack [chosen]. [playing] null is a new media item: an override left from the last one
     * names another film's group. Otherwise the chosen soundtrack's group is named exactly (two English soundtracks).
     */
    fun parameters(now: TrackSelectionParameters, chosen: Int, playing: Tracks?): TrackSelectionParameters {
        val b = now.buildUpon().clearOverridesOfType(C.TRACK_TYPE_AUDIO)
        playing?.let { find(it, chosen) }?.let { (group, i) -> b.setOverrideForType(TrackSelectionOverride(group.mediaTrackGroup, i)) }
        return b.build()
    }

    /**
     * The menu's choice as a selection change (no setMediaItem, no prepare, no seek), when the playing item lists that
     * soundtrack; false otherwise (a session with one soundtrack, or tracks not listed yet), and nothing is changed.
     */
    fun switch(player: Player, chosen: Int): Boolean {
        val now = player.currentTracks
        if (find(now, chosen) == null) return false
        player.trackSelectionParameters = parameters(player.trackSelectionParameters, chosen, now)
        return true
    }

    /** onTracksChanged: once the player lists the soundtracks, the chosen one if the first selection missed it. */
    fun settle(player: Player, chosen: Int) {
        val now = player.currentTracks
        if (selected(now) == chosen || find(now, chosen) == null) return
        switch(player, chosen)
    }

    /** The soundtrack playing, by its [id]; null when none of ours is selected. */
    fun selected(tracks: Tracks): Int? = tracks.groups.filter { it.type == C.TRACK_TYPE_AUDIO }
        .firstNotNullOfOrNull { g -> (0 until g.length).firstOrNull(g::isTrackSelected)?.let { index(g.getTrackFormat(it).id) } }

    private fun index(id: String?): Int? = id?.takeIf { it.startsWith("a") }?.drop(1)?.toIntOrNull()

    private fun find(tracks: Tracks, chosen: Int): Pair<Tracks.Group, Int>? = tracks.groups.filter { it.type == C.TRACK_TYPE_AUDIO }
        .firstNotNullOfOrNull { g -> (0 until g.length).firstOrNull { g.getTrackFormat(it).id == id(chosen) }?.let { g to it } }
}
