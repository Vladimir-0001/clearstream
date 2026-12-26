package com.clearstream.android.api

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.Transient

// Shapes of the Clearstream server API (app/routers/*.py). Unknown fields are ignored, so the server can grow.

@Serializable
data class SessionInfo(
    val authenticated: Boolean = false,
    @SerialName("setup_required") val setupRequired: Boolean = false,
    val username: String? = null,
    @SerialName("csrf_token") val csrfToken: String? = null,
    val admin: Boolean = false,
)

@Serializable
data class MediaItem(
    val id: Long,
    val title: String,
    val kind: String,
    val mime: String = "",
    val size: Long = 0,
    val mtime: Double = 0.0,
    @SerialName("rel_path") val relPath: String = "",
    @SerialName("has_poster") val hasPoster: Boolean = false,
)

@Serializable
data class Display(
    val title: String = "",
    val subtitle: String? = null,
    val kind: String? = null,
    @SerialName("title_id") val titleId: String? = null,
    val backdrop: String? = null,
    val poster: String? = null,
    val season: Int? = null,
    val episode: Int? = null,
    /**
     * Day 8: the show's next episode on the NAS (the server's /display `next`), or null: the server says there is none
     * (none on the NAS, or the next one still downloading). Day 9: an older server sends no `next` at all, which
     * decodes to [DisplayNext.UNSAID] (the client's `explicitNulls = false` keeps a default for an absent key and
     * gives null for a JSON null), so [nextSaid] can tell "none" from "can't say".
     */
    val next: DisplayNext? = DisplayNext.UNSAID,
    /** Day 15 (D14-9): where the episode right after this one is (the server's day-14 `next_status`); null: unknown. */
    @SerialName("next_status") val nextStatus: NextStatus? = null,
) {
    /** Day 9: the answer carried `next` (null or an episode): the server's rule decides, not the app's own guess. */
    val nextSaid: Boolean get() = next !== DisplayNext.UNSAID
}

/** Day 8 (docs/EPISODES.md "Day 8: server"): `{media_id, season, episode, last, title, subtitle}`. */
@Serializable
data class DisplayNext(
    @SerialName("media_id") val mediaId: Long,
    val season: Int,
    val episode: Int,
    val last: Int? = null,
    val title: String = "",
    val subtitle: String = "",
) {
    companion object {
        /** Day 9: [Display.next]'s value when the answer had no `next` key (an older server). Never an episode. */
        val UNSAID = DisplayNext(0, 0, 0)
    }
}

/**
 * Day 15 (D14-9, docs/PLAY-NOW.md "Day 15: apps"): `/display`'s `next_status` (docs/STREAMING.md "Day 14: server" item
 * 2): the episode right after this one. [state]: "ready" ([mediaId] its file), "downloading" ([progress] 0-1; [mediaId]
 * when this account may play it now), "missing" (aired, not on the NAS), "upcoming" ([released]) or "unknown".
 */
@Serializable
data class NextStatus(
    val season: Int,
    val episode: Int,
    val title: String = "",
    val state: String = "unknown",
    @SerialName("media_id") val mediaId: Long? = null,
    val progress: Double? = null,
    val released: String = "",
    /** Why a missing episode can't be fetched here, in a sentence: no VPN was ever set up. */
    @SerialName("no_vpn") val noVpn: String? = null,
)

@Serializable
data class ContinueItem(
    val media: MediaItem,
    val position: Double,
    val duration: Double,
    val display: Display? = null,
    /** D14-1: when the server got [position] (its clock; the server sends it since day 12), 0 from an older server. */
    @SerialName("played_at") val playedAt: Double = 0.0,
    /** Day 16: set on a show's next episode after one was watched to the end ([UpNext]); null on every other card. */
    @SerialName("up_next") val upNext: UpNext? = null,
)

/**
 * Day 16 (docs/EPISODES.md "Day 16: the next episode in Continue watching"): the server's words for a show's next
 * episode in Continue watching, listed at 0:00 after the one before was watched to the end: [words] "Next: S2 E4 · Title",
 * [statusWords] where it is when it isn't simply on the NAS ("Still downloading: 40% so far"), else "".
 */
@Serializable
data class UpNext(
    val season: Int = 0,
    val episode: Int = 0,
    val state: String = "",
    val words: String = "",
    @SerialName("status_words") val statusWords: String = "",
    /** Day 17 apps 2: how far a download is (0-1), when [state] is "downloading" and the server knows. */
    val progress: Double? = null,
)

/**
 * Day 17 (docs/PLAY-NOW.md "Day 17: apps"): `GET /api/playback/next-up` (docs/EPISODES.md "Day 16: the next episode in
 * Continue watching"): a show's next episode after one watched to the end that no file plays for this account yet.
 * [state] "missing" (aired, not on the NAS), "upcoming" ([released]), "unknown" (no air date) or "downloading" (another
 * account's copy, or nothing indexed yet). [title]: the catalog title (Home opens its page); [afterMediaId]: the episode
 * watched to the end, the id a Hide hides (the web's rule); [playedAt]: when it ended, for the row's order.
 */
@Serializable
data class NextUp(
    val title: Title? = null,
    val show: String = "",
    val season: Int = 0,
    val episode: Int = 0,
    @SerialName("episode_title") val episodeTitle: String = "",
    val state: String = "",
    val progress: Double? = null,
    val released: String = "",
    val words: String = "",
    @SerialName("status_words") val statusWords: String = "",
    @SerialName("no_vpn") val noVpn: String? = null, // as NextStatus.noVpn
    @SerialName("after_media_id") val afterMediaId: Long = 0,
    @SerialName("played_at") val playedAt: Double = 0.0,
    val display: Display? = null,
)

@Serializable
data class Episode(
    val season: Int,
    val episode: Int,
    val title: String = "",
    val released: String = "",
    val overview: String = "",
)

@Serializable
data class Title(
    val id: String,
    val kind: String,
    val title: String,
    val year: String = "",
    val description: String = "",
    val poster: String? = null,
    val backdrop: String? = null,
    val rating: String = "",
    val runtime: String = "",
    val genres: List<String> = emptyList(),
    val cast: List<String> = emptyList(),
    val directors: List<String> = emptyList(),
    val episodes: List<Episode> = emptyList(),
)

@Serializable
data class LibraryFile(
    val media: MediaItem,
    val season: Int? = null,
    val episodes: List<Int> = emptyList(),
    val position: Double = 0.0,
    val duration: Double = 0.0,
    val hidden: Boolean = false,
    /** When the server got [position] (its clock), 0 for never (D9-4: a newer unsent point shows over it). */
    @SerialName("played_at") val playedAt: Double = 0.0,
    /**
     * Day 17 apps 2 (docs/PLAY-NOW.md "Day 17: apps 2"): on a show's library `resume` after an episode was watched to the
     * end, the server's words for the next one, the card Continue watching lists (docs/EPISODES.md "Day 17: the
     * Library's resume names the next episode"). Null on every other file.
     */
    @SerialName("up_next") val upNext: UpNext? = null,
)

@Serializable
data class Summary(
    val ready: Int = 0,
    val missing: Int = 0,
    val downloading: Int = 0,
    val total: Int = 0,
    val seasons: Int = 0,
    val complete: Boolean = false,
)

@Serializable
data class LibraryItem(
    val key: String,
    val kind: String,
    val name: String,
    val year: String = "",
    val title: Title? = null,
    val files: List<LibraryFile> = emptyList(),
    @SerialName("file_count") val fileCount: Int = 0,
    val size: Long = 0,
    val mtime: Double = 0.0,
    val summary: Summary? = null,
    val resume: LibraryFile? = null,
) {
    val poster: String? get() = title?.poster
    val backdrop: String? get() = title?.backdrop ?: title?.poster
}

@Serializable
data class LibraryPage(val items: List<LibraryItem> = emptyList(), val total: Int = 0)

/** D9-10: a page of `/api/entertainment/catalog` (the search's catalog hits). */
@Serializable
data class CatalogPage(val items: List<Title> = emptyList())

@Serializable
data class InventoryEpisode(
    val season: Int,
    val episode: Int,
    val title: String = "",
    val released: String = "",
    val overview: String = "",
    val status: String = "unknown",
    @SerialName("media_ids") val mediaIds: List<Long> = emptyList(),
)

@Serializable
data class SeriesEpisodes(
    val title: Title,
    val episodes: List<InventoryEpisode> = emptyList(),
    val summary: Summary? = null,
)

@Serializable
data class AudioTrack(
    val codec: String? = null,
    val channels: Int? = null,
    val language: String? = null,
    val title: String? = null,
    val default: Boolean = false,
)

/**
 * Day 22 (docs/STREAMING.md "Day 21: the download, shown honestly"): [speed] the torrent's speed now (bytes/s) and
 * [arriving] whether pieces landed since an earlier look, both null when not known (an older NAS, qBittorrent not
 * answering, a first look).
 */
@Serializable
data class Downloading(
    val fraction: Double = 0.0,
    @SerialName("playable_seconds") val playableSeconds: Double? = null,
    val speed: Double? = null,
    val arriving: Boolean? = null,
)

@Serializable
data class PlaybackInfo(
    val mode: String = "direct",
    val reason: String? = null,
    val duration: Double? = null,
    val audio: List<AudioTrack> = emptyList(),
    val convertible: Boolean = false,
    val downloading: Downloading? = null,
    /** Day 22 (STREAMING.md "Day 21: a qBittorrent timeout"): the NAS couldn't ask its download client. Not finished. */
    @SerialName("download_unknown") val downloadUnknown: Boolean = false,
)

@Serializable
data class HlsSession(
    val session: String,
    val playlist: String,
    val start: Double = 0.0,
    val timeline: String? = null,
    val duration: Double? = null,
    /** This start stopped another screen of the account (day 3): the server's words, shown once it plays. */
    val replaced: String? = null,
    /** "other"/"silent" when the conversion couldn't read this copy's sound (day 5's server; shown since day 6). */
    val audio: String? = null,
    /** Day 25: "all" when every soundtrack is in each fragment (player/AudioSwitch); else one, the one asked. */
    @SerialName("audio_tracks") val audioTracks: String? = null,
)

/** What `/stats` says that the player shows (day 6): the sound a running conversion plays. */
@Serializable
data class SessionStats(val audio: String? = null)

/**
 * One heartbeat's answer ([ApiClient.sessionBeat]). [gone] (D9-2): a plain 404, neither stopped for another screen nor
 * its encoder's stop: the server no longer has the session (a restart, the idle reaper).
 */
data class SessionBeat(val stopped: String? = null, val ended: String? = null, val audio: String? = null, val gone: Boolean = false)

@Serializable
data class Position(
    val position: Double = 0.0,
    val duration: Double = 0.0,
    @SerialName("updated_at") val updatedAt: Double = 0.0,
    /** The server's clock when it answered (D9-3: an unsent point's time is sent in it). 0: an older server. */
    @SerialName("server_time") val serverTime: Double = 0.0,
)

/** [observedAt] (D9-3): when an unsent point was seen, in the server's clock; null: now (a live save). */
@Serializable
data class SavePosition(val position: Double, val duration: Double, @SerialName("observed_at") val observedAt: Double? = null)

/**
 * Day 7: the damage card's report to library health (`POST /api/media/{id}/diagnostic`, the server's
 * PlaybackDiagnostic), as the web player's reportDamaged. No defaults: the client's Json leaves defaults out.
 */
@Serializable
data class DamageReport(
    val event: String,
    @SerialName("damaged_at") val damagedAt: Int,
    val trigger: String,
    val reason: String,
    val mode: String,
    val native: Boolean,
    val engine: String,
    val greedy: Boolean,
    val position: Double,
    val agent: String,
)

/**
 * Day 8: the first picture of a viewing (`POST /api/media/{id}/diagnostic`, event "start"), as the web player, the TV
 * and the Roku send it, so Android's starts are counted with theirs. No defaults, as [DamageReport]; a null
 * [cachedFragments] is left out (`explicitNulls = false`).
 */
@Serializable
data class StartReport(
    val event: String,
    val mode: String,
    val native: Boolean,
    val engine: String,
    val greedy: Boolean,
    @SerialName("cached_fragments") val cachedFragments: Int?,
    val position: Double,
    @SerialName("audio_tracks") val audioTracks: Int,
    val agent: String,
    /** Day 13 (D12-13): "decoder_retry" for a start after this device's decoder failed ([error]: ExoPlayer's code). */
    val reason: String? = null,
    val error: String? = null,
)

/**
 * Day 8: `GET /api/media/screens/taken` (media.screen_taken): which of the account's other screens took this sign-in's
 * place, as the card's words ([text]); null [text] when none did within the server's 10 minutes, or an older server.
 */
@Serializable
data class ScreenTaken(
    val text: String? = null,
    val holds: Boolean = false,
    val ago: Double? = null,
    /** U11-4 (server, day 11): seconds the NAS hasn't heard from that screen, or null. Read since day 12 (ScreensCard.words). */
    val quiet: Double? = null,
)

@Serializable
data class SubtitleTrack(
    val id: String,
    val language: String? = null,
    val label: String = "",
    val forced: Boolean = false,
    val default: Boolean = false,
    /** Bug #26 (server: app/routers/media.py `_find_track`): "find" is the "Get English subtitles" press, not a file. */
    val action: String? = null,
)

@Serializable
data class HealthIssue(val code: String = "", val severity: String = "", val message: String = "")

@Serializable
data class Health(val status: String = "unchecked", val issues: List<HealthIssue> = emptyList())

/**
 * Day 19: `GET /api/media/{id}/credits` (app/routers/media.py `end_credits`): where the closing credits start, or null.
 * Native credits (docs/NATIVE-CREDITS.md): a `guess` key (even `"guess": null`) comes only with the server's verdict of
 * no credits; [verdict] says the answer had one ([ApiClient.creditsAnswer] sets it). `{"start": null}` and
 * `{"start": null, "duration": d}` mean "not known yet" ([com.clearstream.android.player.EndCard.creditsTerminal]).
 */
@Serializable
data class Credits(
    val start: Double? = null,
    val duration: Double? = null,
    val guess: Double? = null,
    @Transient val verdict: Boolean = false,
)

/**
 * D9-7 (docs/PLAY-NOW.md "Day 10: apps"): [app] tells the server this is an app's sign-in (`app/routers/auth.py`
 * `login`: kind "app", named "Clearstream app on Android" from the User-Agent, kept 90 days and extended by use). Without
 * it the server saved a 12 h "browser" sign-in named "Browser", which is how other screens and the signed-in devices
 * list showed this app. No default: the client's Json leaves out a field equal to its default.
 */
@Serializable
data class LoginBody(val username: String, val password: String, val app: Boolean)

// Day 22 (docs/PLAY-NOW.md "Day 22: Who's watching? on Android TV and Roku"): the code sign-in and the TV's people.

@Serializable
data class DeviceStartBody(val client: String)

/** `POST /api/auth/device/start`: the code a phone approves, and the link (with the code) its QR code opens. */
@Serializable
data class DeviceStart(
    @SerialName("device_code") val deviceCode: String,
    @SerialName("user_code") val userCode: String,
    @SerialName("verification_uri") val verificationUri: String = "",
    @SerialName("verification_uri_complete") val verificationUriComplete: String = "",
    val interval: Int = 3,
    @SerialName("expires_in") val expiresIn: Int = 600,
)

@Serializable
data class DevicePollBody(@SerialName("device_code") val deviceCode: String)

/** A code sign-in that went through: the session cookie came with it (this app keeps cookies, so no token). */
@Serializable
data class DeviceSession(
    val authenticated: Boolean = false,
    val username: String? = null,
    @SerialName("csrf_token") val csrfToken: String? = null,
)

/** One person who linked this TV: [id] is the session's row id, as Settings → Devices lists it (not a secret). */
@Serializable
data class TvPerson(val id: Long, val name: String = "", val current: Boolean = false)

@Serializable
data class TvPeople(val people: List<TvPerson> = emptyList())

@Serializable
data class TvSwitchBody(val id: Long)
