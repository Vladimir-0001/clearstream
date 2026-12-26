package com.clearstream.android.api

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

// Day 23 (docs/PLAY-NOW.md "Day 23: Get & play on Android"): the shapes the web's Get & play reads. The release lookup
// (`/api/entertainment/releases`, watch.py `as_dict`), availability (`/api/entertainment/availability`, watch.py
// `availability`) and the add (`/api/torrents/from-result`). Only the fields Get & play uses.

@Serializable
data class Level(val level: String = "unknown")

@Serializable
data class Confidence(@SerialName("year_differs") val yearDiffers: Boolean = false)

@Serializable
data class Quality(val resolution: Int? = null)

@Serializable
data class Release(
    val key: String? = null,
    val title: String = "",
    val provider: String = "",
    @SerialName("torrent_url") val torrentUrl: String? = null,
    @SerialName("magnet_url") val magnetUrl: String? = null,
    @SerialName("size_bytes") val sizeBytes: Long? = null,
    @SerialName("tier_label") val tierLabel: String = "",
    @SerialName("member_label") val memberLabel: String = "",
    val compat: Level = Level(),
    val availability: Level = Level(),
    val confidence: Confidence = Confidence(),
    val quality: Quality = Quality(),
    @SerialName("manual_only") val manualOnly: String? = null,
    /** The server's Get & play order (`releases.group`, day 27b): 0 first, unique across the answer. Null from an older server. */
    @SerialName("play_rank") val playRank: Int? = null,
)

@Serializable
data class Choice(val release: Release, val recommended: Boolean = false, val alternates: List<Release> = emptyList())

@Serializable
data class ReleaseError(val provider: String = "")

@Serializable
data class Releases(
    val choices: List<Choice> = emptyList(),
    val packs: List<Choice> = emptyList(),
    val errors: List<ReleaseError> = emptyList(),
    val sources: Int = 0,
    val complete: Boolean = true,
    val settled: Boolean = false,
    val pending: List<String> = emptyList(),
    val confident: Boolean = false,
)

/** `wait` (watch.wait_facts): what an unfinished download is doing; a member's has no counts (member_wait). */
@Serializable
data class WaitFacts(
    val stage: String? = null,
    val connected: Boolean = false,
    val peers: Int? = null,
    val age: Double? = null,
    val dead: String? = null,
    @SerialName("dead_after") val deadAfter: Double = 20.0,
    val queue: Int? = null,
    val held: String? = null,  // day 38 P0: why a stopped copy can't start again ("disk"), never the viewer's doing
)

@Serializable
data class StreamEpisode(val season: Int = 0, val episode: Int = 0, val media: MediaItem? = null, val ready: Boolean = false)

@Serializable
data class DownloadStream(
    val media: MediaItem? = null,
    val position: Double = 0.0,
    val duration: Double = 0.0,
    val ready: Boolean = false,
    val fraction: Double? = null,
    @SerialName("need_bytes") val needBytes: Long? = null,
    /** Day 28: the server's share of what "ready" waits for, 0-100 (100 when ready); null until the file's probe settles
     *  its opening (partial.opening_share). */
    val opening: Int? = null,
    /** A whole season pack: what Play on each episode plays (the web's `episodeView`). */
    val episodes: List<StreamEpisode> = emptyList(),
)

@Serializable
data class DownloadRow(
    val hash: String,
    val name: String = "",
    val phase: String = "",
    val label: String? = null,
    val progress: Double = 0.0,
    val dlspeed: Long = 0,
    val size: Long = 0,
    val season: Int? = null,
    val seasons: List<Int> = emptyList(),
    val episodes: List<Int> = emptyList(),
    val stream: DownloadStream? = null,
    val wait: WaitFacts? = null,
    val kept: Boolean = false,
    val ahead: Boolean = false,
)

@Serializable
data class NetworkFacts(val status: String? = null, val reachable: Boolean? = null, @SerialName("dht_nodes") val dhtNodes: Int? = null)

@Serializable
data class Availability(
    val local: List<LibraryFile> = emptyList(),
    val downloads: List<DownloadRow> = emptyList(),
    val network: NetworkFacts? = null,
    val version: String? = null,
    /** `library=true`'s quick answer: the library alone, no downloads. Play never decides on it. */
    val partial: Boolean = false,
    /** Set only where no VPN was ever set up, so nothing can fetch this title (docs/NEWCOMER-TEST.md, finding 3). */
    @SerialName("no_vpn") val noVpn: NoVpn? = null,
)

@Serializable
data class NoVpn(val words: String = "")

@Serializable
data class Submitted(@SerialName("info_hash") val infoHash: String = "", val name: String? = null, val joined: Boolean = false)

@Serializable
internal data class FromResultBody(
    val provider: String,
    @SerialName("torrent_url") val torrentUrl: String?,
    @SerialName("magnet_url") val magnetUrl: String?,
    val title: String,
    // No default: kotlinx-serialization leaves defaults out of the body, and the server's own default (false) refuses.
    @SerialName("attest_rights") val attestRights: Boolean,
)

@Serializable
internal data class ReadyAheadBody(val enabled: Boolean, @SerialName("attest_rights") val attestRights: Boolean)
