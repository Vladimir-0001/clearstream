package com.clearstream.android.player

import com.clearstream.android.api.AudioTrack

/** The soundtrack a viewer chose, by what it is: its language (ISO 639-1 where known, "" for none) and title. */
data class AudioWant(val language: String, val title: String)

/**
 * Day 9 follow-up (docs/PLAY-NOW.md "Day 9 follow-up: apps", user team U9-4): the soundtrack chosen in one episode
 * goes on to the next by its language, then its title, never by its place (track 2 of one episode can be another
 * language in the next). The TV app's rule (core.js `pickAudio`, `audioMissing`); the controller carries the want in
 * [PlayRequest.audio] from [PlaybackController.playNext].
 */
object AudioCarry {
    private val ISO639 = mapOf(
        "eng" to "en", "swe" to "sv", "rus" to "ru", "fre" to "fr", "fra" to "fr", "ger" to "de", "deu" to "de",
        "ita" to "it", "spa" to "es", "jpn" to "ja", "kor" to "ko", "chi" to "zh", "zho" to "zh", "por" to "pt",
        "pol" to "pl", "dut" to "nl", "nld" to "nl", "dan" to "da", "nor" to "no", "fin" to "fi", "tur" to "tr",
        "hin" to "hi", "ara" to "ar", "cze" to "cs", "ces" to "cs", "hun" to "hu", "gre" to "el", "ell" to "el",
        "heb" to "he",
    )
    private val NAMES = mapOf(
        "en" to "English", "sv" to "Swedish", "ru" to "Russian", "fr" to "French", "de" to "German", "it" to "Italian",
        "es" to "Spanish", "ja" to "Japanese", "ko" to "Korean", "zh" to "Chinese", "pt" to "Portuguese", "pl" to "Polish",
        "nl" to "Dutch", "da" to "Danish", "no" to "Norwegian", "fi" to "Finnish", "tr" to "Turkish", "hi" to "Hindi",
        "ar" to "Arabic", "cs" to "Czech", "hu" to "Hungarian", "el" to "Greek", "he" to "Hebrew",
    )

    private fun tag(code: String?): String {
        val c = code.orEmpty().split('-', '_').first().lowercase() // "en-US" is English
        val t = ISO639[c] ?: c
        return if (t == "und") "" else t
    }

    private fun commentary(title: String?) = title.orEmpty().contains("comment", ignoreCase = true)

    fun want(track: AudioTrack?): AudioWant? = track?.let { AudioWant(tag(it.language), it.title.orEmpty()) }

    /**
     * The index of the track in [tracks] that answers [want], or -1 (then the episode's default plays): the web
     * player's rule (app.js `audioFor`, docs/IOS-PLAYBACK.md "Day 9 follow-up"). The same language and title first.
     * A commentary, or a want with no language, matches only so (a track with no language, by its title). Else the
     * same language, never a commentary, its default track first.
     */
    fun pick(tracks: List<AudioTrack>, want: AudioWant?): Int {
        if (want == null || tracks.isEmpty()) return -1
        fun same(t: AudioTrack) = if (want.language.isNotEmpty()) tag(t.language) == want.language else tag(t.language).isEmpty()
        val title = want.title.trim().lowercase()
        tracks.indices.firstOrNull { same(tracks[it]) && tracks[it].title.orEmpty().trim().lowercase() == title }?.let { return it }
        if (commentary(want.title) || want.language.isEmpty()) return -1
        val near = tracks.indices.filter { same(tracks[it]) && !commentary(tracks[it].title) }
        return near.firstOrNull { tracks[it].default } ?: near.firstOrNull() ?: -1
    }

    /**
     * What the viewer reads when the episode has no track in the chosen language ([pick] said -1) and plays [index]
     * instead (the web player's words), or null. Nothing when the track playing is in that language anyway, and
     * nothing when a track names no language: it may be the one wanted, so nothing is claimed.
     */
    fun missing(tracks: List<AudioTrack>, want: AudioWant?, index: Int): String? {
        if (want == null || want.language.isEmpty() || tracks.isEmpty()) return null
        if (tracks.any { tag(it.language).isEmpty() }) return null
        val playing = tracks.getOrNull(index)
        if (playing != null && tag(playing.language) == want.language) return null
        val wanted = NAMES[want.language] ?: want.language
        val name = playing?.let { NAMES[tag(it.language)] ?: it.language } ?: "its own soundtrack"
        return "This episode has no $wanted audio track. Playing $name."
    }

    /** The track an episode starts on, and the words said once it plays (null: nothing to say). */
    data class Start(val index: Int, val note: String?)

    /**
     * Day 9 review fixes (apps, docs/PLAY-NOW.md): where [want] goes in an episode. [direct]: the NAS can't convert the
     * file, so it plays as it is (`/stream`) and no session carries a track choice: its own default plays whatever was
     * carried. That used to be claimed as the carried track in the Audio menu, with English playing. Now the default is
     * what the menu says, and the viewer reads why once it plays. Nothing is said when the default is in that language.
     */
    fun start(tracks: List<AudioTrack>, want: AudioWant?, direct: Boolean): Start {
        val default = maxOf(0, tracks.indexOfFirst { it.default })
        val carried = pick(tracks, want)
        if (carried < 0) return Start(default, if (want != null) missing(tracks, want, default) else null)
        if (!direct || carried == default) return Start(carried, null)
        val playing = tracks.getOrNull(default)
        if (want == null || (want.language.isNotEmpty() && tag(playing?.language) == want.language)) return Start(default, null)
        val wanted = if (want.language.isNotEmpty()) NAMES[want.language] ?: want.language else want.title.trim()
        if (wanted.isEmpty()) return Start(default, null)
        val name = playing?.language?.let { tag(it) }?.takeIf { it.isNotEmpty() }?.let { NAMES[it] ?: it } ?: "its own soundtrack"
        return Start(default, "This episode can't switch to $wanted audio: your library can't convert it. Playing $name.")
    }
}
