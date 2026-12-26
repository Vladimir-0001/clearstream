package com.clearstream.android.getplay

import com.clearstream.android.api.Availability
import com.clearstream.android.api.DownloadRow
import com.clearstream.android.api.LibraryFile
import com.clearstream.android.api.NetworkFacts
import com.clearstream.android.api.Release
import com.clearstream.android.api.Releases
import java.util.Locale
import kotlin.math.floor
import kotlin.math.min
import kotlin.math.roundToInt

/**
 * Day 23 (docs/PLAY-NOW.md "Day 23: Get & play on Android"): the web's Get & play decisions and words (app.js
 * `playCandidates`, `prepStatus`, `swapReason`, `localFor`, `downloadFor`, `getWait`, `getUnavailable`), as plain
 * functions. The words are the web's, character for character, so every screen says the same true thing.
 */
object GetPlay {
    /** An episode of a show; null for a film. */
    data class Target(val season: Int, val episode: Int)

    const val SWAP_AFTER_MS = 45_000L // PLAY_SWAP_AFTER
    const val STUCK_AFTER_MS = 60_000L // PLAY_STUCK_AFTER
    const val GIVE_UP_AFTER_MS = 30_000L // PLAY_GIVE_UP_AFTER
    const val MAX_COPIES = 3 // PLAY_MAX_COPIES
    const val MIN_RATE = 400L * 1024 // PLAY_MIN_RATE, B/s
    const val DEAD_ON_ARRIVAL_S = 180.0 // PLAY_DEAD_ON_ARRIVAL
    const val POLL_MS = 1_100L // PLAY_POLL_MS
    const val HELD_GAP_MS = 250L // PLAY_HELD_GAP_MS
    const val LOOK_MS = 6_000L // PLAY_LOOK_MS
    const val LOOK_STEP = 0.5 // PLAY_LOOK_STEP, s
    const val PATIENCE_MS = 25_000L // releaseChoices' patience
    private val STUCK_STAGES = setOf("metadata", "stalled")
    const val STUCK_WORDS = "try again later or choose a different version"
    /** Review S3: the NAS didn't answer; the press waits on (Cancel leaves), nothing given up on stale facts. */
    /** Copies exist, but only ones a viewer picks (`manual_only`: a dub, hard subs; another year's): the button and a press. */
    const val CHOOSE_IN_WEB = "No copy Get & play would pick right now. Choose a version in the web app to see what your sources list."
    const val NAS_AWAY = "Can’t reach your library right now. Asking again…"
    const val AWAY_PAUSE_MS = 2_000L

    /** The web's `playPollMs`: just over the NAS's 1 s read cache, every 2 s after a minute. */
    fun pollMs(waitedMs: Long) = if (waitedMs < 60_000) POLL_MS else 2_000L

    // ----- Which copy

    private fun startCost(r: Release) = (if (r.compat.level == "external") 2 else 0) + (if ((r.quality.resolution ?: 0) > 1080) 1 else 0)

    /**
     * The web's `playCandidates`: recommended first, then the server's `play_rank` order (the web's and the TV's, so a
     * Polish household's bilingual copies come before plain English). An answer without a rank on every copy (an older
     * server, or one held from it) keeps the old order: whatever starts soonest, smaller first. No language is guessed.
     * Never unshared, another year's, or one only the web app's chooser offers (`manual_only`).
     */
    fun candidates(data: Releases?, tried: Set<String> = emptySet()): List<Release> {
        val choices = data?.choices ?: return emptyList()
        val lead = choices.filter { it.recommended }.map { it.release }
        val others = choices.filter { !it.recommended }.map { it.release } + choices.flatMap { it.alternates }
        val ranked = (lead + others).all { it.playRank != null }
        val rest = others.sortedWith(if (ranked) compareBy<Release> { it.playRank }
            else compareBy<Release> { startCost(it) }.thenBy { it.sizeBytes ?: Long.MAX_VALUE })
        val seen = HashSet<String>()
        return (lead + rest).filter { r ->
            val ok = (r.torrentUrl != null || r.magnetUrl != null) && r.availability.level != "none" &&
                r.manualOnly.isNullOrEmpty() && !r.confidence.yearDiffers && r.title !in tried && r.title !in seen
            seen.add(r.title)
            ok
        }
    }

    /** A well-shared, quick-starting copy: the lookup may stop waiting for slower sources. */
    fun takesAtOnce(r: Release?) = r != null && r.availability.level in setOf("fast", "good") && startCost(r) == 0

    /** The rights question's "You'll get:" line (`confidentOffer`), when the local index is sure of the copy. */
    fun offer(data: Releases?): String? {
        if (data?.confident != true) return null
        val r = candidates(data).firstOrNull() ?: return null
        return listOfNotNull(r.memberLabel.ifEmpty { r.tierLabel }.ifEmpty { null }, r.sizeBytes?.takeIf { it > 0 }?.let(::bytes)).joinToString(" · ")
    }

    // ----- What is here already

    /** The web's `localFor`: the library's file for this title (the episode's), one with a point first, then the largest. */
    fun localFor(avail: Availability?, target: Target?): LibraryFile? = avail?.local
        ?.filter { target == null || (it.season == target.season && target.episode in it.episodes) }
        ?.sortedWith(compareByDescending<LibraryFile> { it.position > 0 }.thenByDescending { it.media.size })
        ?.firstOrNull()

    /** The web's `episodeView`: a season pack downloaded whole stands for the asked episode's own file, or for nothing. */
    fun episodeView(d: DownloadRow?, target: Target?): DownloadRow? {
        val per = d?.stream?.episodes
        if (d == null || target == null || per.isNullOrEmpty() || d.episodes.isNotEmpty()) return d
        val s = per.firstOrNull { it.season == target.season && it.episode == target.episode } ?: return null
        val stream = if (s.media != null) d.stream.copy(media = s.media, ready = s.ready, episodes = emptyList()) else null
        return d.copy(season = s.season, seasons = listOf(s.season), episodes = listOf(s.episode), stream = stream)
    }

    /** The web's `downloadFor`: an unfinished download of this title (the episode's), or null. */
    fun downloadFor(avail: Availability?, target: Target?): DownloadRow? {
        for (d in avail?.downloads.orEmpty()) {
            if (d.phase == "ready") continue
            val covers = target == null || if (d.episodes.isNotEmpty()) d.season == target.season && target.episode in d.episodes
            else d.seasons.isEmpty() || target.season in d.seasons
            val view = if (covers) episodeView(d, target) else null
            if (view != null) return view
        }
        return null
    }

    fun hasData(d: DownloadRow?) = d != null && (d.progress > 0 || (d.stream?.fraction ?: 0.0) > 0 || d.dlspeed > 0)
    fun moving(d: DownloadRow?) = d != null && (d.dlspeed > 0 || d.wait?.stage == "downloading")

    /** The web's `downloadDead`: a download already here that won't come; Play starts another copy instead. */
    fun dead(d: DownloadRow?) = d?.phase == "error" ||
        (d?.wait?.stage in STUCK_STAGES && d?.wait?.connected == false && !hasData(d) && (d.wait.age ?: 0.0) >= DEAD_ON_ARRIVAL_S)

    // ----- The title page's button and line

    data class Offer(val label: String, val hint: String?, val enabled: Boolean = true)

    const val GET_WAIT = "Plays while it downloads to your library, as soon as its opening is in."

    /** The web's `getWait`: how soon a new copy usually starts, from how shared the copy Play would pick is. */
    fun getWait(data: Releases?): String {
        if (data == null) return GET_WAIT
        val best = candidates(data).firstOrNull() ?: return if (!data.complete) GET_WAIT else "Not available to download right now."
        return when (best.availability.level) {
            "fast" -> "Plays while it downloads · widely shared, so it usually starts in seconds."
            "slow" -> "Plays while it downloads · few people share it, so the start may take minutes."
            else -> GET_WAIT
        }
    }

    /** An episode with a release date after [today] (both "YYYY-MM-DD") isn't out: nothing to get. No date: maybe. */
    fun aired(released: String, today: String) = released.length < 10 || released.take(10) <= today

    /** The web's `isResumable` (playback.py CONTINUE_AFTER, CONTINUE_SHARE, FINISHED_AT). */
    fun resumable(f: LibraryFile) = f.duration > 0 && f.position >= min(120.0, f.duration * 0.1) && f.position < f.duration * 0.95

    /** The web's `downloadState` (day 23, docs/BRAND.md "Day 23: web truth"): a download's one state, its row's words. */
    fun downloadingWords(d: DownloadRow): String {
        val pct = "${floor(d.progress * 100).toInt()}%"
        return when (d.phase) {
            "paused" -> "Paused · $pct"
            "preparing" -> "Getting file details"
            "queued" -> "${d.label?.takeIf { it.isNotEmpty() && it != "Waiting to start" } ?: "Waiting its turn"} · $pct"
            "finishing" -> "Adding to your library" // files moving into place: nothing is waited for from sources
            else -> "${if (d.dlspeed > 0) "Downloading" else "Waiting for sources"} · $pct"
        }
    }

    /**
     * The main button (the web's `renderPrimary`): "Play" for a file on the NAS or a download already under way (day 20,
     * U20-5; not one Play would give up on), else "Get & play" with how soon it usually starts; "Not available right now"
     * when the sources answered without a copy Play would pick (`getUnavailable`).
     */
    fun button(avail: Availability?, data: Releases?, target: Target?): Offer {
        localFor(avail, target)?.let { return Offer(if (resumable(it)) "Resume" else "Play", null) }
        val dl = downloadFor(avail, target)
        val coming = dl?.takeIf { !dead(it) }
        if (coming != null) return Offer("Play", downloadingWords(coming))
        avail?.noVpn?.let { return Offer("Not in your library", it.words.ifBlank { null }, enabled = false) }
        if (dl == null && data != null && data.complete && data.errors.isEmpty() && candidates(data).isEmpty()) {
            val hint = when {
                // Listed copies are evidence even when the count says 0 (a search answered from the local index before
                // source discovery finishes), so they come before "no sources".
                data.choices.isNotEmpty() -> CHOOSE_IN_WEB
                data.sources == 0 -> "No sources are connected yet."
                data.packs.isNotEmpty() -> "This episode only comes as part of a bigger pack. Choose it in the web app."
                else -> "None of your sources has a copy right now."
            }
            return Offer("Not available right now", hint, enabled = false)
        }
        return Offer("Get & play", getWait(data))
    }

    // ----- The wait, in words (the web's prepStatus)

    data class Step(val step: String, val pct: Int? = null, val words: List<String> = emptyList()) {
        val detail: String get() = words.joinToString(" · ")
    }

    /** The web's `waitAge`: "12 s", "3 min", "2 h". */
    fun age(s: Double?): String? = when {
        s == null || !s.isFinite() -> null
        s < 90 -> "${s.roundToInt()} s"
        s < 5400 -> "${(s / 60).roundToInt()} min"
        else -> "${(s / 3600).roundToInt()} h"
    }

    /** The web's `fmtBytes`. */
    fun bytes(n: Long): String {
        val units = listOf("B", "KB", "MB", "GB", "TB")
        var v = n.toDouble()
        var i = 0
        while (v >= 1024 && i < units.size - 1) { v /= 1024; i++ }
        return String.format(Locale.US, if (v >= 10 || i == 0) "%.0f %s" else "%.1f %s", v, units[i])
    }

    fun speed(n: Long) = "${bytes(n)}/s"

    private fun people(d: DownloadRow): String {
        val w = d.wait
        if (w?.peers != null) return "connected to ${w.peers} ${if (w.peers == 1) "person" else "people"}"
        return if (w?.connected == true) "connected to people sharing it" else "nobody connected"
    }

    /** The web's `clientOffline`: qBittorrent itself has lost the network (the watchdog's rule). */
    fun offline(net: NetworkFacts?) = net?.reachable == false || (net?.dhtNodes == 0 && net.status != "connected")

    /** What the wait knows beside a copy's own row: [copy] "copy 2 of 3", [note] why Play moved on, [stuck], [resumed],
     *  [shown] the press's hash -> the highest share of the opening it showed (day 28: it never goes back). */
    data class Ctx(val network: NetworkFacts? = null, val copy: String? = null, val note: String? = null, val stuck: Boolean = false,
                   val resumed: Boolean = false, val shown: MutableMap<String, Int>? = null)

    fun status(d: DownloadRow?, picked: String?, ctx: Ctx = Ctx()): Step {
        fun words(vararg more: String?) = listOfNotNull(picked, *more, ctx.copy, ctx.note).filter { it.isNotEmpty() }
        if (d == null) return Step("Starting the download…", words = words())
        val w = d.wait
        val age = age(w?.age)
        if (d.phase == "error") return Step(d.label ?: "Download error", words = words())
        if (w == null && d.phase != "downloading") return Step(d.label?.let { "$it…" } ?: "Waiting for the download…", words = words())
        if (w?.connected != true && offline(ctx.network))
            return Step("Your library can’t reach anyone sharing files right now", words = words("its download client has lost its connection", age))
        if (ctx.stuck && (w?.stage == "metadata" || w?.stage == "stalled"))
            return if (w.connected) Step("Stuck: connected, but nobody is sending this copy", words = words(people(d), age, STUCK_WORDS))
            else Step("Stuck: nobody sharing this copy can be reached", words = words("0 found", age, STUCK_WORDS))
        when (w?.stage) {
            "metadata" -> return if (w.connected) Step("Getting the file’s details from people sharing it…", words = words(people(d), age))
                else Step("Looking for people sharing this…", words = words("0 found so far", age))
            "queued" -> return Step("Waiting for a free download slot…",
                words = words("other downloads are using them all", w.queue?.let { "number $it in the queue" }, age))
            "checking" -> return Step("Checking what’s already in your library…", words = words(age))
            "allocating" -> return Step("Making room for it in your library…", words = words(age))
            "moving" -> return Step("Moving it into place…", words = words(age))
            // Day 38 P0 (the web's): the server starts a stopped copy again (watch.wake_for_play), so never "paused"
            "paused" -> return if (w?.held != null) Step("The library’s disk is full", words = words("not something you did"))
                else Step("This download was resting. Starting it again…", words = words())
        }
        val s = d.stream
        val size = s?.media?.size ?: 0
        // Day 28 P0 (docs/GET-AND-PLAY.md "Day 28: the wait's percentage"): the server's share of what "ready" waits for
        // (`opening`), never below what this press showed of the copy ([Ctx.shown]); null until the file's probe settles
        // the opening: no number. Before, a share of 24 MiB until the probe made it 8: "1% to about 25%, then it plays".
        val pct = s?.opening?.let { p -> maxOf(p, ctx.shown?.get(d.hash) ?: 0).also { ctx.shown?.set(d.hash, it) } }
        val opening = pct?.let { "$it% of the opening" }
        if (w?.stage == "stalled")
            return if (w.connected) Step("Connected, but nobody is sending yet…", pct, words(people(d), opening, age))
            else Step("Nobody sharing this is connected right now…", pct, words("0 found", opening, age))
        if (s?.ready == true) return Step("Starting…", 100, words())
        val who = if (w?.peers != null) people(d) else null
        val speed = if (d.dlspeed > 0) speed(d.dlspeed) else "nothing arriving this second"
        if (pct == null) return Step("Downloading the start…", words = words(who, speed))
        // The opening is in but not ready: the player also needs pieces from the end of the file (its index).
        if ((s?.fraction ?: 0.0) * size >= (s?.needBytes ?: Long.MAX_VALUE)) return Step("Getting the last pieces the player needs…", pct, words(who, speed))
        return Step("Downloading the start…", pct, words(who, speed, opening))
    }

    /** The lookup's own words while it is still asking (pressPlay's `seen`). */
    fun looking(data: Releases, tried: Set<String>, isAdmin: Boolean, waitedMs: Long): Step {
        val found = candidates(data, tried)
        val n = found.size
        return Step("Asking your sources for a copy…", words = listOfNotNull(
            if (n > 0) "$n ${if (n == 1) "copy" else "copies"} found so far" else "none found yet",
            "none well shared and quick to start yet".takeIf { n > 0 && !takesAtOnce(found.first()) },
            data.pending.takeIf { it.isNotEmpty() }?.let {
                if (isAdmin) "waiting on ${it.joinToString(", ")}" else "waiting on ${it.size} ${if (it.size == 1) "source" else "sources"}"
            },
            age(waitedMs / 1000.0),
        ))
    }

    /** The web's `swapReason`: why Play gave up on a copy, from the very answer it acted on. [theirs]: one already here. */
    fun swapReason(d: DownloadRow?, network: NetworkFacts? = null, theirs: Boolean = false): String {
        val after = "${SWAP_AFTER_MS / 1000} s"
        if (d == null) return "it never showed up in your library’s downloads within $after"
        val w = d.wait
        if (d.phase == "error" && w?.dead == "no_peers")
            return when {
                offline(network) -> "your library couldn’t reach anyone sharing it (its download client is offline)"
                theirs && (w.age ?: 0.0) > w.deadAfter -> "nobody has been sharing it for ${age(w.age)}"
                else -> "nobody was sharing it (none found in ${w.deadAfter.roundToInt()} s)"
            }
        if (theirs && w?.stage in STUCK_STAGES && w?.connected == false && (w.age ?: 0.0) >= DEAD_ON_ARRIVAL_S)
            return "nobody has been sharing it for ${age(w.age)}"
        if (d.phase == "error") return (d.label ?: "Download error").replaceFirstChar { it.lowercaseChar() }
        if (w?.stage == "paused") return if (w?.held != null) "the library’s disk is full" else "it wouldn’t start"  // day 38
        if (w?.stage == "queued" || d.phase == "queued") return "it was still waiting for a download slot after $after"
        if (w?.stage == "metadata" || d.phase == "preparing")
            return if (w?.connected == true) "its file details hadn’t arrived after $after" else "nobody sharing it was found in $after"
        if (d.phase == "stalled") return "nobody was sending it after $after"
        return "it was still too slow after $after (${speed(d.dlspeed)})"
    }

    /** Is this download stuck: nothing arriving, a stuck stage? (the web's `stuck` test, with its other conditions). */
    fun stuckStage(d: DownloadRow?) = d?.wait?.stage in STUCK_STAGES || d?.wait?.stage == "paused"  // day 38
}
