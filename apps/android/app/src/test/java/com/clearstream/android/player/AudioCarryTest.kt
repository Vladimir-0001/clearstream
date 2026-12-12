package com.clearstream.android.player

import com.clearstream.android.api.AudioTrack
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/**
 * Day 9 follow-up (docs/PLAY-NOW.md "Day 9 follow-up: apps", user team U9-4): the soundtrack chosen in one episode goes
 * on to the next by its language, never by its place.
 */
class AudioCarryTest {
    private val eng = AudioTrack(language = "eng", title = "English")
    private val spa = AudioTrack(language = "spa", title = "Español")

    @Test fun spanishFollowsToAnotherPlace() {
        val want = AudioCarry.want(spa)
        assertEquals(AudioWant("es", "Español"), want)
        // E1: [English (default), Spanish]; E2 lists them the other way round.
        assertEquals("E2's Spanish track", 0, AudioCarry.pick(listOf(spa, eng.copy(default = true)), want))
        assertEquals(1, AudioCarry.pick(listOf(eng.copy(default = true), AudioTrack(language = "es")), want))
    }

    @Test fun titleThenDefaultThenNeverACommentary() {
        val want = AudioCarry.want(spa)
        assertEquals("the same title first", 1,
            AudioCarry.pick(listOf(AudioTrack(language = "spa", title = "Latino"), AudioTrack(language = "spa", title = "Español")), want))
        assertEquals("else the language's default", 1,
            AudioCarry.pick(listOf(AudioTrack(language = "spa", title = "A"), AudioTrack(language = "spa", title = "B", default = true)), want))
        assertEquals("a commentary is not the language", 2,
            AudioCarry.pick(listOf(eng, AudioTrack(language = "spa", title = "Commentary"), AudioTrack(language = "spa")), want))
        assertEquals(-1, AudioCarry.pick(listOf(eng), want))
        assertEquals("nothing chosen: the default", -1, AudioCarry.pick(listOf(eng), null))
        assertEquals("a region is the same language", 1, AudioCarry.pick(listOf(AudioTrack(language = "en-US"), AudioTrack(language = "es-419")), want))
        assertEquals("a commentary only by its title", -1,
            AudioCarry.pick(listOf(AudioTrack(language = "spa", title = "Commentary 2")), AudioWant("es", "Commentary")))
    }

    @Test fun theFallbackSaysOnlyWhatItKnows() {
        val want = AudioCarry.want(spa)
        assertEquals("This episode has no Spanish audio track. Playing English.", AudioCarry.missing(listOf(eng), want, 0))
        assertNull("a track naming no language may be Spanish", AudioCarry.missing(listOf(eng, AudioTrack(language = "und")), want, 0))
        assertNull(AudioCarry.missing(listOf(eng), null, 0))
    }

    // Day 9 review fixes (docs/PLAY-NOW.md "Day 9 review fixes (apps)"): a file the NAS can't convert plays as it is,
    // its own default track, whatever was carried; the menu said Spanish over English.
    @Test fun aFilePlayedDirectlyPlaysItsDefaultAndSaysSo() {
        val want = AudioCarry.want(spa)
        val tracks = listOf(eng.copy(default = true), spa)
        assertEquals(AudioCarry.Start(1, null), AudioCarry.start(tracks, want, direct = false))
        assertEquals(AudioCarry.Start(0, "This episode can't switch to Spanish audio: your library can't convert it. Playing English."),
            AudioCarry.start(tracks, want, direct = true))
        assertEquals("the default is the Spanish one", AudioCarry.Start(1, null),
            AudioCarry.start(listOf(eng, spa.copy(default = true)), want, direct = true))
        assertEquals("another Spanish track is the default: nothing to say", AudioCarry.Start(0, null),
            AudioCarry.start(listOf(AudioTrack(language = "spa", title = "Latino", default = true), spa), want, direct = true))
        assertEquals("a default naming no language", AudioCarry.Start(0, "This episode can't switch to Spanish audio: your library can't convert it. Playing its own soundtrack."),
            AudioCarry.start(listOf(AudioTrack(language = "und", default = true), spa), want, direct = true))
        assertEquals("nothing carried: the default, nothing said", AudioCarry.Start(0, null), AudioCarry.start(tracks, null, direct = true))
        assertEquals("not in this episode: the day-9 words, direct or not", AudioCarry.Start(0, "This episode has no Spanish audio track. Playing English."),
            AudioCarry.start(listOf(eng), want, direct = true))
    }
}
