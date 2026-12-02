package com.clearstream.android.player

import android.net.TestUri
import androidx.media3.common.C
import androidx.media3.common.DataReader
import androidx.media3.common.Format
import androidx.media3.common.MimeTypes
import androidx.media3.common.Player
import androidx.media3.common.TrackGroup
import androidx.media3.common.TrackSelectionParameters
import androidx.media3.common.Tracks
import androidx.media3.common.util.ParsableByteArray
import androidx.media3.common.util.TimestampAdjuster
import androidx.media3.exoplayer.analytics.PlayerId
import androidx.media3.extractor.DefaultExtractorInput
import androidx.media3.extractor.ExtractorOutput
import androidx.media3.extractor.SeekMap
import androidx.media3.extractor.TrackOutput
import com.clearstream.android.api.ApiClient
import com.clearstream.android.api.MemoryCookieStore
import com.clearstream.android.greedy.filmKey
import com.clearstream.android.greedy.sessionParams
import com.google.common.collect.ImmutableList
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.lang.reflect.Proxy
import java.util.Base64

/**
 * Day 25 (apps/android/README.md "Day 25: audio without a reload"): on a native VOD session that carries every
 * soundtrack, Audio changes the audio selection only: no setMediaItem, no prepare, no stop, no seek (the picture and the
 * position stay: promises 3 and 5, principle 5). A session with one soundtrack still reloads, as before.
 */
@androidx.annotation.OptIn(markerClass = [androidx.media3.common.util.UnstableApi::class])
class Day25AudioTest {
    /** Media3's own Player interface, every call counted; parameters and tracks held as ExoPlayer holds them. */
    private class FakePlayer(var tracks: Tracks) {
        val calls = mutableListOf<String>()
        var parameters: TrackSelectionParameters = TrackSelectionParameters.DEFAULT_WITHOUT_CONTEXT
        val player = Proxy.newProxyInstance(Player::class.java.classLoader, arrayOf(Player::class.java)) { _, m, args ->
            calls += m.name
            when (m.name) {
                "getTrackSelectionParameters" -> parameters
                "setTrackSelectionParameters" -> { parameters = args[0] as TrackSelectionParameters; null }
                "getCurrentTracks" -> tracks
                "getCurrentPosition" -> 754_000L
                else -> when (m.returnType) {
                    java.lang.Boolean.TYPE -> false
                    Integer.TYPE -> 0
                    java.lang.Long.TYPE -> 0L
                    java.lang.Float.TYPE -> 0f
                    else -> null
                }
            }
        } as Player
        val reloads get() = calls.filter { it in setOf("setMediaItem", "setMediaItems", "prepare", "stop", "seekTo", "replaceMediaItem") }
    }

    /** As HlsSampleStreamWrapper lists a muxed chunk: the picture, then one group per soundtrack ("…:muxed:N"). */
    private fun tracks(soundtracks: Int, selected: Int): Tracks {
        val video = TrackGroup("0:main", Format.Builder().setId("1").setSampleMimeType(MimeTypes.VIDEO_H264).build())
        val audio = (0 until soundtracks).map { i ->
            TrackGroup("0:muxed:$i", Format.Builder().setId(AudioSwitch.id(i)).setSampleMimeType(MimeTypes.AUDIO_AAC).setLanguage("en").build())
        }
        val groups = (listOf(video) + audio).mapIndexed { n, g ->
            Tracks.Group(g, false, intArrayOf(C.FORMAT_HANDLED), booleanArrayOf(n == 0 || n - 1 == selected))
        }
        return Tracks(ImmutableList.copyOf(groups))
    }

    private fun override(p: TrackSelectionParameters): String? =
        p.overrides.values.singleOrNull { it.type == C.TRACK_TYPE_AUDIO }?.let { it.mediaTrackGroup.getFormat(it.trackIndices.single()).id }

    @Test fun switchingSoundtracksOnASessionWithEveryTrackNeverReloadsTheFilm() {
        val fake = FakePlayer(tracks(3, selected = 0))
        assertTrue(AudioSwitch.switch(fake.player, 2))
        assertEquals("a2", override(fake.parameters))
        fake.tracks = tracks(3, selected = 2)
        assertEquals(2, AudioSwitch.selected(fake.tracks))
        assertTrue(AudioSwitch.switch(fake.player, 1)) // and back to another, both English: told apart by id
        assertEquals("a1", override(fake.parameters))
        assertEquals("no setMediaItem, prepare, stop or seek: the picture and the position stay", emptyList<String>(), fake.reloads)
        assertEquals(2, fake.calls.count { it == "setTrackSelectionParameters" })
    }

    @Test fun aSessionWithOneSoundtrackChangesNothingSoAudioReloadsAsBefore() {
        val fake = FakePlayer(tracks(1, selected = 0)) // a conversion, an older server, or a film over the share
        assertFalse(AudioSwitch.switch(fake.player, 2))
        assertFalse("setTrackSelectionParameters" in fake.calls)
        assertEquals(emptyList<String>(), fake.reloads)
    }

    @Test fun onceTheTracksAreListedTheChosenSoundtrackIsSelected() {
        val fake = FakePlayer(tracks(3, selected = 0)) // the first selection took the first soundtrack
        AudioSwitch.settle(fake.player, 1)
        assertEquals("a1", override(fake.parameters))
        fake.calls.clear()
        fake.tracks = tracks(3, selected = 1)
        AudioSwitch.settle(fake.player, 1) // right already: nothing set, so no loop of track changes
        assertFalse("setTrackSelectionParameters" in fake.calls)
    }

    @Test fun aNewItemDropsTheLastFilmsAudioOverride() {
        val old = AudioSwitch.parameters(TrackSelectionParameters.DEFAULT_WITHOUT_CONTEXT, 2, tracks(3, selected = 0))
        assertEquals("a2", override(old))
        assertNull("the next item's groups are new: the old override would name a gone group", override(AudioSwitch.parameters(old, 1, null)))
    }

    /** Every track() and format() an extractor hands its output, as HlsSampleStreamWrapper receives them. */
    private class Recorder : ExtractorOutput {
        val tracks = mutableListOf<Pair<Int, Int>>()
        val formats = mutableMapOf<Int, Format>()
        var ended = false
        override fun track(id: Int, type: Int): TrackOutput {
            tracks += id to type
            return object : TrackOutput {
                override fun format(format: Format) { formats[id] = format }
                override fun sampleData(input: DataReader, length: Int, allowEndOfInput: Boolean, sampleDataPart: Int): Int = input.read(ByteArray(length), 0, length)
                override fun sampleData(data: ParsableByteArray, length: Int, sampleDataPart: Int) = data.skipBytes(length)
                override fun sampleMetadata(timeUs: Long, flags: Int, size: Int, offset: Int, cryptoData: TrackOutput.CryptoData?) = Unit
            }
        }
        override fun endTracks() { ended = true }
        override fun seekMap(seekMap: SeekMap) = Unit
    }

    private fun input(bytes: ByteArray): DefaultExtractorInput {
        var at = 0
        val reader = DataReader { buffer, offset, length ->
            if (at >= bytes.size) C.RESULT_END_OF_INPUT else minOf(length, bytes.size - at).also { n ->
                System.arraycopy(bytes, at, buffer, offset, n); at += n
            }
        }
        return DefaultExtractorInput(reader, 0, bytes.size.toLong())
    }

    @Test fun everySoundtrackGetsAQueueOfItsOwnInTheFilesOrder() {
        // What FragmentedMp4Extractor hands its output for a native VOD init section with every soundtrack (one
        // track() per trak in moov order, then each format). Media3 1.5.1's HLS sends a second track of one type to a
        // discarding output: before, only the first soundtrack could ever play.
        val out = Recorder()
        val wrapped = AudioSwitch.Output(out, chosen = 1)
        val picture = Format.Builder().setSampleMimeType(MimeTypes.VIDEO_H264).build()
        val sound = { lang: String -> Format.Builder().setId("2").setSampleMimeType(MimeTypes.AUDIO_AAC).setLanguage(lang).build() }
        val outputs = listOf(C.TRACK_TYPE_VIDEO, C.TRACK_TYPE_AUDIO, C.TRACK_TYPE_AUDIO, C.TRACK_TYPE_AUDIO).mapIndexed { id, type -> wrapped.track(id, type) }
        listOf(picture, sound("en"), sound("es"), sound("en")).forEachIndexed { i, f -> outputs[i].format(f) }
        wrapped.endTracks()
        val types = out.tracks.map { it.second }
        assertEquals(listOf(C.TRACK_TYPE_VIDEO, C.TRACK_TYPE_AUDIO, AudioSwitch.MORE_AUDIO, AudioSwitch.MORE_AUDIO), types)
        assertTrue("never a type Media3's HLS maps to one queue", AudioSwitch.MORE_AUDIO !in setOf(C.TRACK_TYPE_AUDIO, C.TRACK_TYPE_VIDEO, C.TRACK_TYPE_METADATA))
        val audio = (1..3).map { out.formats.getValue(it) }
        assertEquals(listOf("a0", "a1", "a2"), audio.map { it.id })
        assertEquals(listOf("en", "es", "en"), audio.map { it.language })
        assertTrue(audio.all { MimeTypes.isAudio(it.sampleMimeType) })
        assertEquals("the item's soundtrack is the default", listOf(0, C.SELECTION_FLAG_DEFAULT, 0), audio.map { it.selectionFlags })
        assertEquals("the picture is untouched", picture, out.formats.getValue(0))
        assertTrue(out.ended)
        // The next chunk's extractor (a new init section) asks again with the same ids: the same queues.
        wrapped.track(2, C.TRACK_TYPE_AUDIO)
        assertEquals(2 to AudioSwitch.MORE_AUDIO, out.tracks.last())
    }

    @Test fun theHlsExtractorsAreMediaThreesOwnForTheServersFragments() {
        // A native VOD copy run's init section with every soundtrack (app/vod.py on the day-25 test film): Media3's
        // factory still picks its fMP4 extractor (reusable across a run's chunks), wrapped.
        val init = Base64.getDecoder().decode(INIT_EVERY)
        val chunk = AudioSwitch.Extractors({ 1 }).createExtractor(TestUri("http://nas/api/media/hls/s/init00001.mp4"),
            Format.Builder().build(), null, TimestampAdjuster(0), emptyMap(), input(init), PlayerId.UNSET)
        assertTrue(chunk.isReusable)
        assertFalse(chunk.isPackedAudioExtractor)
    }

    @Test fun aSessionWithEveryTrackStoresOneSetOfFragmentsWhicheverPlays() {
        val playlist = "#EXTM3U\n#EXTINF:6.000000,\nseg00000.m4s\n"
        assertEquals("aall", sessionParams(null, hevc = false, force = false))
        assertEquals(filmKey(7, 1.0, sessionParams(null, true, false), playlist), filmKey(7, 1.0, sessionParams(null, true, false), playlist))
        assertEquals("a2h", sessionParams(2, hevc = true, force = false)) // one soundtrack: keyed by it, as before
    }

    @Test fun nativeVodAsksForEverySoundtrackAndReadsTheAnswer() = runBlocking {
        val server = MockWebServer()
        server.start()
        try {
            val api = ApiClient(server.url("/").toString(), MemoryCookieStore())
            val json = { body: String -> MockResponse().setHeader("Content-Type", "application/json").setBody(body) }
            server.enqueue(json("""{"session":"s1","playlist":"/p","timeline":"vod","audio_tracks":"all"}"""))
            server.enqueue(json("""{"session":"s2","playlist":"/p"}"""))
            assertEquals(AudioSwitch.EVERY, api.hlsSession(9, 0.0, 1, hevc = false, force = false).audioTracks)
            assertTrue(server.takeRequest().path!!.contains("&all_audio=true"))
            assertNull(api.hlsSession(9, 0.0, 1, hevc = false, force = false, vod = false).audioTracks)
            assertFalse("event HLS doesn't ask", server.takeRequest().path!!.contains("all_audio"))
        } finally {
            server.shutdown()
        }
    }

    @Test fun setAudioSelectsBeforeItReloads() {
        val source = java.io.File("src/main/java/com/clearstream/android/player/PlaybackController.kt").readText()
        val audio = source.substringAfter("fun setAudio(index: Int) {").substringBefore("\n    }\n")
        assertTrue("selection first", audio.indexOf("AudioSwitch.switch(player, index)") in 0 until audio.indexOf("replaceLoad("))
        val key = source.substringAfter("val (plan, film) = SessionHandover.prepare(").substringBefore("} ?: return")
        assertTrue("the key drops the soundtrack for such a session", "s.audioTracks == AudioSwitch.EVERY" in key)
    }

    private companion object {
        const val INIT_EVERY =
            "AAAAHGZ0eXBpc281AAACAGlzbzVpc282bXA0MQAACLltb292AAAAbG12aGQAAAAAAAAAAAAAAAAAAAPoAAAAAAABAAABAAAAAAAA" +
            "AAAAAAAAAQAAAAAAAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAACAAAB63Ry" +
            "YWsAAABcdGtoZAAAAAMAAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAQAAAAAAAAAAAAAAAAAAAAEAAAAAAAAA" +
            "AAAAAAAAAEAAAAAHgAAABDgAAAAAAYdtZGlhAAAAIG1kaGQAAAAAAAAAAAAAAAAAADAAAAAAAFXEAAAAAAAtaGRscgAAAAAAAAAA" +
            "dmlkZQAAAAAAAAAAAAAAAFZpZGVvSGFuZGxlcgAAAAEybWluZgAAABR2bWhkAAAAAQAAAAAAAAAAAAAAJGRpbmYAAAAcZHJlZgAA" +
            "AAAAAAABAAAADHVybCAAAAABAAAA8nN0YmwAAACmc3RzZAAAAAAAAAABAAAAlmF2YzEAAAAAAAAAAQAAAAAAAAAAAAAAAAAAAAAH" +
            "gAQ4AEgAAABIAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAY//8AAAAwYXZjQwFCwCj/4QAZZ0LAKNoB" +
            "4AiflwEQAAADABAAAAMDAPGDKgEABGjOPIAAAAAQcGFzcAAAAAEAAAABAAAAEHN0dHMAAAAAAAAAAAAAABBzdHNjAAAAAAAAAAAA" +
            "AAAUc3RzegAAAAAAAAAAAAAAAAAAABBzdGNvAAAAAAAAAAAAAAG/dHJhawAAAFx0a2hkAAAAAwAAAAAAAAAAAAAAAgAAAAAAAAAA" +
            "AAAAAAAAAAAAAAABAQAAAAABAAAAAAAAAAAAAAAAAAAAAQAAAAAAAAAAAAAAAAAAQAAAAAAAAAAAAAAAAAABW21kaWEAAAAgbWRo" +
            "ZAAAAAAAAAAAAAAAAAAAu4AAAAAAFccAAAAAAC1oZGxyAAAAAAAAAABzb3VuAAAAAAAAAAAAAAAAU291bmRIYW5kbGVyAAAAAQZt" +
            "aW5mAAAAEHNtaGQAAAAAAAAAAAAAACRkaW5mAAAAHGRyZWYAAAAAAAAAAQAAAAx1cmwgAAAAAQAAAMpzdGJsAAAAfnN0c2QAAAAA" +
            "AAAAAQAAAG5tcDRhAAAAAAAAAAEAAAAAAAAAAAACABAAAAAAu4AAAAAAADZlc2RzAAAAAAOAgIAlAAIABICAgBdAFQAAAAAC7gAA" +
            "Au4ABYCAgAURkFblAAaAgIABAgAAABRidHJ0AAAAAAAC7gAAAu4AAAAAEHN0dHMAAAAAAAAAAAAAABBzdHNjAAAAAAAAAAAAAAAU" +
            "c3RzegAAAAAAAAAAAAAAAAAAABBzdGNvAAAAAAAAAAAAAAG/dHJhawAAAFx0a2hkAAAAAgAAAAAAAAAAAAAAAwAAAAAAAAAAAAAA" +
            "AAAAAAAAAAABAQAAAAABAAAAAAAAAAAAAAAAAAAAAQAAAAAAAAAAAAAAAAAAQAAAAAAAAAAAAAAAAAABW21kaWEAAAAgbWRoZAAA" +
            "AAAAAAAAAAAAAAAAu4AAAAAATgEAAAAAAC1oZGxyAAAAAAAAAABzb3VuAAAAAAAAAAAAAAAAU291bmRIYW5kbGVyAAAAAQZtaW5m" +
            "AAAAEHNtaGQAAAAAAAAAAAAAACRkaW5mAAAAHGRyZWYAAAAAAAAAAQAAAAx1cmwgAAAAAQAAAMpzdGJsAAAAfnN0c2QAAAAAAAAA" +
            "AQAAAG5tcDRhAAAAAAAAAAEAAAAAAAAAAAACABAAAAAAu4AAAAAAADZlc2RzAAAAAAOAgIAlAAMABICAgBdAFQAAAAAC7gAAAu4A" +
            "BYCAgAURkFblAAaAgIABAgAAABRidHJ0AAAAAAAC7gAAAu4AAAAAEHN0dHMAAAAAAAAAAAAAABBzdHNjAAAAAAAAAAAAAAAUc3Rz" +
            "egAAAAAAAAAAAAAAAAAAABBzdGNvAAAAAAAAAAAAAAHFdHJhawAAAFx0a2hkAAAAAgAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAAA" +
            "AAAAAAABAQAAAAABAAAAAAAAAAAAAAAAAAAAAQAAAAAAAAAAAAAAAAAAQAAAAAAAAAAAAAAAAAABR21kaWEAAAAgbWRoZAAAAAAA" +
            "AAAAAAAAAAAAu4AAAAAAFccAAAAAAC1oZGxyAAAAAAAAAABzb3VuAAAAAAAAAAAAAAAAU291bmRIYW5kbGVyAAAAAPJtaW5mAAAA" +
            "EHNtaGQAAAAAAAAAAAAAACRkaW5mAAAAHGRyZWYAAAAAAAAAAQAAAAx1cmwgAAAAAQAAALZzdGJsAAAAanN0c2QAAAAAAAAAAQAA" +
            "AFptcDRhAAAAAAAAAAEAAAAAAAAAAAACABAAAAAAu4AAAAAAADZlc2RzAAAAAAOAgIAlAAQABICAgBdAFQAAAAAAAAAAAAAABYCA" +
            "gAURkFblAAaAgIABAgAAABBzdHRzAAAAAAAAAAAAAAAQc3RzYwAAAAAAAAAAAAAAFHN0c3oAAAAAAAAAAAAAAAAAAAAQc3RjbwAA" +
            "AAAAAAAAAAAAGnVkdGEAAAASbmFtZUNvbW1lbnRhcnkAAACIbXZleAAAACB0cmV4AAAAAAAAAAEAAAABAAAAAAAAAAAAAAAAAAAA" +
            "IHRyZXgAAAAAAAAAAgAAAAEAAAAAAAAAAAAAAAAAAAAgdHJleAAAAAAAAAADAAAAAQAAAAAAAAAAAAAAAAAAACB0cmV4AAAAAAAA" +
            "AAQAAAABAAAAAAAAAAAAAAAAAAAAj3VkdGEAAACHbWV0YQAAAAAAAAAhaGRscgAAAAAAAAAAbWRpcmFwcGwAAAAAAAAAAAAAAABa" +
            "aWxzdAAAAC2pbmFtAAAAJWRhdGEAAAABAAAAAFNhbmRib3ggU3VidGl0bGVkIE1LVgAAACWpdG9vAAAAHWRhdGEAAAABAAAAAExh" +
            "dmY1OC43Ni4xMDA="
    }
}
