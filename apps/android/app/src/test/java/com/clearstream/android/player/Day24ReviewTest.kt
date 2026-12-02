package com.clearstream.android.player

import android.net.TestUri
import android.net.Uri
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.datasource.DataSource
import androidx.media3.datasource.DataSpec
import androidx.media3.datasource.HttpDataSource
import androidx.media3.exoplayer.drm.DrmSessionManagerProvider
import androidx.media3.exoplayer.source.LoadEventInfo
import androidx.media3.exoplayer.source.MediaLoadData
import androidx.media3.exoplayer.source.MediaSource
import androidx.media3.exoplayer.source.MergingMediaSource
import androidx.media3.exoplayer.source.SingleSampleMediaSource
import androidx.media3.exoplayer.text.TextRenderer
import androidx.media3.exoplayer.upstream.LoadErrorHandlingPolicy
import com.clearstream.android.api.SubtitleTrack
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.io.FileNotFoundException
import java.io.IOException
import java.lang.reflect.Proxy

/**
 * Day 24 review of the P0 (apps/android/README.md "Day 24 P0: subtitles without a reload"): the wait's note is only ever
 * true, the wait lasts as long as the server's read, a NAS drop doesn't end a track, and the wiring stays lazy.
 */
@androidx.annotation.OptIn(markerClass = [androidx.media3.common.util.UnstableApi::class])
class Day24ReviewTest {
    private val waiting = SubtitleSwitch.WAITING
    private fun partial(cues: Int) = ("WEBVTT\n\nNOTE clearstream-partial\n\n" + "00:00:01.000 --> 00:00:02.000\nHi\n\n".repeat(cues)).toByteArray()
    private val whole = "WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nHi\n".toByteArray()

    // ----- 1. "Getting the subtitles ready…" only while true

    @Test fun aWaitThatFailsStillTakesItsNoteDown() {
        var note: String? = null
        val told = mutableListOf<Pair<String?, Boolean>>()
        var asks = 0
        assertThrows(IOException::class.java) {
            SubtitleSwitch.fetch("e0", { if (asks++ == 0) partial(1) else throw IOException("the NAS dropped") }, {}, { 0L }) { t, on ->
                told += t to on
                note = SubtitleSwitch.waitNote(note, "e0", t, on)
                if (on) assertEquals(waiting, note)
            }
        }
        assertEquals(listOf("e0" to true, "e0" to false), told)
        assertNull("the failed wait took its words down", note)
    }

    @Test fun aTrackSwitchedAwayFromNeitherSaysNorKeepsItsWait() {
        var note = SubtitleSwitch.waitNote(null, "e0", "e0", true) // a cold e0 is chosen and waits
        assertEquals(waiting, note)
        note = SubtitleSwitch.changedNote(note) // the viewer picks s0, a whole sidecar; e0's load runs on unseen
        assertNull(note)
        assertNull("e0's partial answer isn't said under s0", SubtitleSwitch.waitNote(note, "s0", "e0", true))
        assertEquals("e0's end doesn't take down e1's own wait", waiting, SubtitleSwitch.waitNote(waiting, "e1", "e0", false))
        assertEquals("other words stay", "Reconnecting…", SubtitleSwitch.changedNote("Reconnecting…"))
        assertEquals("never over other words", "Reconnecting…", SubtitleSwitch.waitNote("Reconnecting…", "e0", "e0", true))
        // The controller's two hooks use exactly these rules.
        val source = File("src/main/java/com/clearstream/android/player/PlaybackController.kt").readText()
        val set = source.substringAfter("fun setSubtitle(id: String?) {").substringBefore("\n    }\n")
        assertTrue("any change of track takes the wait down", "if (it.subtitle != id) SubtitleSwitch.changedNote(it.note)" in set)
        val wait = source.substringAfter("private fun subtitleWait(track: String?, on: Boolean) {").substringBefore("\n    }\n")
        assertTrue("only the chosen track's wait", "SubtitleSwitch.waitNote(it.note, it.subtitle, track, on)" in wait)
    }

    // ----- 2. The wait lasts as long as the server's read

    @Test fun anEightGigabyteFilmIsWaitedForPastTheOldTwoHundredSeconds() {
        // The server reads for max(180 s, 8 GB / 15 MB/s) ≈ 533 s; each answer has more cues until the track is whole.
        var clock = 0L
        var cues = 0
        val got = SubtitleSwitch.whole({ clock += 6_000; if (clock >= 540_000) whole else partial(++cues) }, { clock += it }, { clock }, {})
        assertTrue(got.contentEquals(whole))
        assertTrue("past the old 200 s cut ($clock ms)", clock >= 540_000)
    }

    @Test fun aReadThatGrowsForeverEndsAtTheCeiling() {
        var clock = 0L
        var cues = 0
        val got = SubtitleSwitch.whole({ clock += 6_000; partial(++cues) }, { clock += it }, { clock }, {})
        assertTrue(SubtitleSwitch.partial(got))
        assertTrue(clock in SubtitleSwitch.CEILING_MS..SubtitleSwitch.CEILING_MS + 8_000)
    }

    // ----- 3. A short NAS drop doesn't end a track

    // No android.net.Uri in a JVM test (TestUri stands in): the load's own facts are empty.
    private val empty: LoadEventInfo = LoadEventInfo::class.java.getConstructor(Long::class.javaPrimitiveType, DataSpec::class.java,
        Uri::class.java, Map::class.java, Long::class.javaPrimitiveType, Long::class.javaPrimitiveType, Long::class.javaPrimitiveType)
        .newInstance(0L, null, null, emptyMap<String, List<String>>(), 0L, 0L, 0L)
    private fun info(e: IOException, errors: Int = 1) = LoadErrorHandlingPolicy.LoadErrorInfo(empty, MediaLoadData(C.DATA_TYPE_MEDIA), e, errors)
    private fun http(code: Int) = HttpDataSource.InvalidResponseCodeException(code, "", null, emptyMap(),
        DataSpec.Builder().setUri(TestUri("https://nas/api/media/7/subtitles/i3.vtt")).build(), ByteArray(0))

    @Test fun aRefusedTrackEndsAtOnce() {
        val policy = SubtitleSwitch.TextPolicy()
        for (code in listOf(400, 401, 403, 404, 422)) assertEquals("HTTP $code", C.TIME_UNSET, policy.getRetryDelayMsFor(info(http(code))))
        assertEquals(C.TIME_UNSET, policy.getRetryDelayMsFor(info(FileNotFoundException("gone"))))
    }

    @Test fun aNasDropIsAskedAgainForAboutAMinute() {
        val policy = SubtitleSwitch.TextPolicy()
        for (n in 1..SubtitleSwitch.TEXT_TRIES) {
            assertEquals(SubtitleSwitch.AGAIN_MS, policy.getRetryDelayMsFor(info(IOException("connection reset"), n)))
            assertEquals(SubtitleSwitch.AGAIN_MS, policy.getRetryDelayMsFor(info(http(503), n)))
        }
        // SingleSampleMediaPeriod ends the track once the error count reaches this (Media3's own: 3, about 3 s).
        assertEquals(30, policy.getMinimumLoadableRetryCount(C.DATA_TYPE_MEDIA))
        assertEquals(3, PlayThrough.Policy().getMinimumLoadableRetryCount(C.DATA_TYPE_MEDIA))
    }

    // ----- 4. The wiring: every track lazy, a failure harmless, the WebVTT decoded

    private fun field(o: Any, name: String): Any? {
        var c: Class<*>? = o.javaClass
        while (c != null) {
            c.declaredFields.firstOrNull { it.name == name }?.let { it.isAccessible = true; return it.get(o) }
            c = c.superclass
        }
        error("no field $name")
    }

    @Test fun theSourcesKeepEveryTrackLazyAndAFailureHarmless() {
        val tracks = listOf(SubtitleTrack("e2", "eng", "English"), SubtitleTrack("e3", "eng", "English (SDH)"), SubtitleTrack("s0", "fra", "French"))
        val filmSource = Proxy.newProxyInstance(MediaSource::class.java.classLoader, arrayOf(MediaSource::class.java)) { _, m, _ ->
            when (m.returnType) { java.lang.Boolean.TYPE -> false; Integer.TYPE -> 0; java.lang.Long.TYPE -> 0L; else -> null }
        } as MediaSource
        var filmItem: MediaItem? = null
        val film = object : MediaSource.Factory {
            override fun setDrmSessionManagerProvider(p: DrmSessionManagerProvider) = this
            override fun setLoadErrorHandlingPolicy(p: LoadErrorHandlingPolicy) = this
            override fun getSupportedTypes() = intArrayOf(C.CONTENT_TYPE_HLS)
            override fun createMediaSource(mediaItem: MediaItem): MediaSource = filmSource.also { filmItem = mediaItem }
        }
        val text = DataSource.Factory { error("nothing loads while the source is built") }
        val sources = SubtitleSwitch.Sources(film, text, SubtitleSwitch.TextPolicy())
        val item = MediaItem.Builder().setUri(TestUri("https://nas/api/media/hls/abc/index.m3u8"))
            .setSubtitleConfigurations(SubtitleSwitch.configurations(tracks, "e2") { TestUri("https://nas/api/media/7/subtitles/${it.id}.vtt") })
            .build()

        val made = sources.createMediaSource(item)
        assertTrue(made is MergingMediaSource)
        @Suppress("UNCHECKED_CAST") val children = field(made, "mediaSources") as Array<MediaSource>
        assertSame("the film first", filmSource, children[0])
        assertEquals("the film is built without the tracks (Media3's own would fetch each at prepare)",
            0, filmItem!!.localConfiguration!!.subtitleConfigurations.size)
        val text3 = children.drop(1)
        assertEquals("one single sample per track, loaded only once chosen", 3, text3.size)
        for ((child, t) in text3.zip(tracks)) {
            assertTrue(child is SingleSampleMediaSource)
            assertEquals(t.id, (field(child, "format") as androidx.media3.common.Format).id)
            assertEquals("a failed subtitle ends its track, never the film", true, field(child, "treatLoadErrorsAsEndOfStream"))
            assertTrue("the subtitle-only retries", field(child, "loadErrorHandlingPolicy") is SubtitleSwitch.TextPolicy)
        }
        assertSame("no tracks: the film's own source", filmSource, sources.createMediaSource(item.buildUpon().setSubtitleConfigurations(emptyList()).build()))
    }

    @Test fun theTextRendererDecodesTheWebVttItself() {
        val renderer = TextRenderer({ }, null)
        assertEquals(false, field(renderer, "legacyDecodingEnabled"))
        SubtitleSwitch.legacy(listOf(renderer))
        assertEquals(true, field(renderer, "legacyDecodingEnabled"))
        // And the player is built with both.
        val switch = File("src/main/java/com/clearstream/android/player/SubtitleSwitch.kt").readText()
        assertTrue("Renderers turns legacy decoding on", "super.buildTextRenderers(context, output, outputLooper, extensionRendererMode, out)\n            legacy(out)" in switch)
        val controller = File("src/main/java/com/clearstream/android/player/PlaybackController.kt").readText()
        assertTrue("ExoPlayer.Builder(context, SubtitleSwitch.Renderers(context))" in controller)
        assertTrue("SubtitleSwitch.Sources(" in controller && "SubtitleSwitch.TextPolicy()," in controller)
    }
}
