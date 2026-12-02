package com.clearstream.android.player

import android.net.Uri
import androidx.media3.common.C
import androidx.media3.common.Format
import androidx.media3.common.MimeTypes
import androidx.media3.common.Player
import androidx.media3.common.TrackGroup
import androidx.media3.common.TrackSelectionParameters
import androidx.media3.common.Tracks
import com.clearstream.android.api.SubtitleTrack
import com.google.common.collect.ImmutableList
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.lang.reflect.Proxy

/**
 * Day 24 P0 (apps/android/README.md "Day 24 P0: subtitles without a reload"): the owner's "why does it reload when I turn
 * on the subtitles" on the Hisense TV. Turning subtitles on, switching and turning them off change the text selection
 * only: no setMediaItem, no prepare, no stop, no seek (the picture and position stay: promises 3 and 5).
 */
@androidx.annotation.OptIn(markerClass = [androidx.media3.common.util.UnstableApi::class])
class Day24SubtitleTest {
    private val list = listOf(
        SubtitleTrack("e2", "eng", "English"),
        SubtitleTrack("e3", "eng", "English (SDH)"),
        SubtitleTrack("s0", "fra", "French", forced = true),
    )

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

    private fun text(group: String, id: String, language: String) =
        TrackGroup(group, Format.Builder().setId(id).setSampleMimeType(MimeTypes.TEXT_VTT).setLanguage(language).build())

    /** As MergingMediaPeriod lists them: the film first, then one group per attached track ("1:", "2:", "3:"). */
    private fun tracks(selected: String? = null): Tracks {
        val video = TrackGroup("0:1", Format.Builder().setId("1").setSampleMimeType(MimeTypes.VIDEO_H264).build())
        val groups = listOf(video, text("1:", "e2", "eng"), text("2:", "e3", "eng"), text("3:", "s0", "fra")).map { g ->
            Tracks.Group(g, false, intArrayOf(C.FORMAT_HANDLED), booleanArrayOf(g.type == C.TRACK_TYPE_VIDEO || g.getFormat(0).id == selected))
        }
        return Tracks(ImmutableList.copyOf(groups))
    }

    // No android.net.Uri in a JVM test (Uri.parse is null there): the configurations only carry it.
    @Suppress("UNCHECKED_CAST")
    private val noUri = { _: SubtitleTrack -> null } as (SubtitleTrack) -> Uri

    private fun override(p: TrackSelectionParameters): String? =
        p.overrides.values.singleOrNull { it.type == C.TRACK_TYPE_TEXT }?.let { it.mediaTrackGroup.getFormat(it.trackIndices.single()).id }

    @Test fun turningOnSwitchingAndOffNeverReloadTheFilm() {
        val fake = FakePlayer(tracks())
        SubtitleSwitch.switch(fake.player, list, "e2") // on
        assertFalse(C.TRACK_TYPE_TEXT in fake.parameters.disabledTrackTypes)
        assertEquals("e2", override(fake.parameters))
        fake.tracks = tracks("e2")
        SubtitleSwitch.switch(fake.player, list, "s0") // another track
        assertEquals("s0", override(fake.parameters))
        assertEquals(listOf("fr"), fake.parameters.preferredTextLanguages)
        fake.tracks = tracks("s0")
        SubtitleSwitch.switch(fake.player, list, null) // off
        assertTrue(C.TRACK_TYPE_TEXT in fake.parameters.disabledTrackTypes)
        assertEquals(null, override(fake.parameters))
        assertEquals("no setMediaItem, prepare, stop or seek: the picture and the position stay", emptyList<String>(), fake.reloads)
        assertEquals(3, fake.calls.count { it == "setTrackSelectionParameters" })
    }

    @Test fun twoTracksInOneLanguageAreChosenByTheirId() {
        val fake = FakePlayer(tracks("e2"))
        SubtitleSwitch.switch(fake.player, list, "e3") // English (SDH), beside English
        assertEquals("e3", override(fake.parameters))
        assertEquals(listOf("en"), fake.parameters.preferredTextLanguages)
    }

    @Test fun everyTrackIsAttachedWhenTheItemIsFirstBuilt() {
        // Day 23 attached only the chosen track, so a change rebuilt the media item and prepared it again.
        val built = SubtitleSwitch.configurations(list, "e2", noUri)
        assertEquals(listOf("e2", "e3", "s0"), built.map { it.id })
        assertEquals(listOf(C.SELECTION_FLAG_DEFAULT or C.SELECTION_FLAG_FORCED, 0, 0), built.map { it.selectionFlags })
        assertTrue(built.all { it.mimeType == MimeTypes.TEXT_VTT })
        assertEquals(listOf(0, 0, 0), SubtitleSwitch.configurations(list, null, noUri).map { it.selectionFlags })
    }

    @Test fun aNewItemDropsTheLastFilmsOverrideAndKeepsOff() {
        val old = SubtitleSwitch.parameters(TrackSelectionParameters.DEFAULT_WITHOUT_CONTEXT, list, "e3", tracks())
        assertEquals("e3", override(old))
        val fresh = SubtitleSwitch.parameters(old, list, "e2", null) // the next episode's item, built before its tracks
        assertEquals(null, override(fresh))
        assertEquals(listOf("en"), fresh.preferredTextLanguages)
        assertFalse(fresh.selectUndeterminedTextLanguage)
        assertTrue(C.TRACK_TYPE_TEXT in SubtitleSwitch.parameters(old, list, null, null).disabledTrackTypes)
    }

    @Test fun onceTheTracksAreListedTheChosenOneIsSelectedByItsId() {
        val fake = FakePlayer(tracks("e3")) // the first selection, by language, landed on the other English track
        SubtitleSwitch.settle(fake.player, list, "e2")
        assertEquals("e2", override(fake.parameters))
        fake.calls.clear()
        fake.tracks = tracks("e2")
        SubtitleSwitch.settle(fake.player, list, "e2") // right already: nothing set, so no loop of track changes
        SubtitleSwitch.settle(fake.player, list, null)
        assertFalse("setTrackSelectionParameters" in fake.calls)
        assertEquals(emptyList<String>(), fake.reloads)
    }

    @Test fun aPartialAnswerIsAskedAgainUntilTheTrackIsWhole() {
        val partial = "﻿WEBVTT\n\nNOTE clearstream-partial\n\n00:00:01.000 --> 00:00:02.000\nHi\n".toByteArray()
        val whole = "WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nHi\n\n01:40:00.000 --> 01:40:02.000\nBye\n".toByteArray()
        assertTrue(SubtitleSwitch.partial(partial))
        assertFalse(SubtitleSwitch.partial(whole))
        var clock = 0L
        val answers = ArrayDeque(listOf(partial, partial, whole))
        var asks = 0
        var told = 0
        val got = SubtitleSwitch.whole({ asks++; clock += 6_000; answers.removeFirst() }, { clock += it }, { clock }, { told++ })
        assertTrue(got.contentEquals(whole))
        assertEquals(3, asks)
        assertEquals("said once, while the NAS reads the file", 1, told)
    }

    @Test fun aTrackThatStopsGrowingEndsTheWaitWithTheCuesReadSoFar() {
        // Day 24 review: the server's read grows the answer 4 times, then stops (failed, or past its limit).
        fun partial(cues: Int) = ("WEBVTT\n\nNOTE clearstream-partial\n\n" + "00:00:01.000 --> 00:00:02.000\nHi\n\n".repeat(cues)).toByteArray()
        val sizes = ArrayDeque(listOf(1, 2, 3, 4, 5) + List(SubtitleSwitch.STALLED_ASKS + 2) { 5 })
        var clock = 0L
        var asks = 0
        val told = mutableListOf<Pair<String?, Boolean>>()
        val got = SubtitleSwitch.fetch("e0", { asks++; clock += 6_000; partial(sizes.removeFirst()) }, { clock += it }, { clock }) { t, on -> told += t to on }
        assertTrue(got.contentEquals(partial(5)))
        assertEquals("1 + 4 that grew + ${SubtitleSwitch.STALLED_ASKS} with nothing new", 1 + 4 + SubtitleSwitch.STALLED_ASKS, asks)
        assertEquals(listOf("e0" to true, "e0" to false), told)
    }
}
