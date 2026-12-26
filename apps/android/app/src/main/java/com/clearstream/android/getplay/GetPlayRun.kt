package com.clearstream.android.getplay

import com.clearstream.android.api.ApiException
import com.clearstream.android.api.Availability
import com.clearstream.android.api.DownloadRow
import com.clearstream.android.api.MediaItem
import com.clearstream.android.api.Release
import com.clearstream.android.api.Releases
import com.clearstream.android.api.Submitted
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.withContext

/**
 * Day 23 (docs/PLAY-NOW.md "Day 23: Get & play on Android"): one press of Get & play, the web's `pressPlay` (app.js):
 * play the library's file, or a download already under way, or ask the rights question once, start the copy Play would
 * pick, wait in true words until its opening is in, and swap a copy that won't come (dead, or nothing arriving for
 * [GetPlay.SWAP_AFTER_MS]) for the next, up to [GetPlay.MAX_COPIES]. Closing before the picture cancels what this press
 * started (one with data is paused and kept for a later press). Everything it asks goes through [Port], so the tests run
 * it against a fake NAS on a virtual clock.
 *
 * Not ported (docs, Limits): the slow copy's per-copy words beside a second copy ("started alongside"), and a member's
 * join of the very download that was dead here (it is swapped as any dead copy is, one copy number later).
 */
class GetPlayRun(
    private val port: Port,
    private val target: GetPlay.Target?,
    private val isAdmin: Boolean,
    private val say: (GetPlay.Step) -> Unit,
) {
    interface Port {
        fun now(): Long
        suspend fun sleep(ms: Long)
        /** The release lookup, `play=true`, the server holding it up to [wait] s. */
        suspend fun releases(wait: Double): Releases
        suspend fun availability(tracked: Set<String>, wait: Double, since: String?): Availability
        suspend fun add(r: Release): Submitted
        /** cancel, keep, resume or front. */
        suspend fun call(hash: String, what: String)
        /** The rights question, when this device hasn't had it answered: true to go on. [offer]: "You'll get: …". */
        suspend fun rights(offer: String?): Boolean
        fun rightsRemembered(): Boolean
    }

    sealed interface Outcome {
        /** [download]: a file still downloading (the player holds at its edge). */
        data class Play(val media: MediaItem, val download: Boolean) : Outcome
        data class Fail(val text: String, val retry: Boolean) : Outcome
        /** The rights question was cancelled: nothing happened. */
        data object Declined : Outcome
    }

    private val tried = LinkedHashSet<String>() // release titles tried
    private val seenHashes = HashSet<String>()
    private val tracked = LinkedHashSet<String>() // the availability ask's `hashes`
    private val racing = LinkedHashMap<String, Long>() // copies this press started: hash -> when
    private val others = LinkedHashMap<String, Long>() // downloads already there it waits on: hash -> since
    private val given = HashMap<String, DownloadRow?>() // downloads already there it stopped waiting on
    private val rows = HashMap<String, DownloadRow>()
    private val fronted = HashSet<String>()
    private val backed = HashSet<String>()
    private val numbers = HashMap<String, Int>()
    private val shown = HashMap<String, Int>() // day 28: the highest share of the opening the wait showed, per copy
    private val labels = HashMap<String, String?>()
    private val notes = ArrayList<String>()
    private var copyNo = 0
    private var refused = 0
    private var capped: String? = null
    private var picked: String? = null
    private var found: Releases? = null
    private var deadHere: DownloadRow? = null
    private var abandoned = false
    private var looked = 0L

    /** [avail]: the title page's last full answer (or null); [prepared]: its release lookup, when it finished. */
    suspend fun run(avail: Availability?, prepared: Releases? = null): Outcome {
        var answer = avail
        GetPlay.localFor(answer, target)?.let { return Outcome.Play(it.media, download = false) }
        if (answer == null || answer.partial) {
            // Without a full answer Play could fetch a film that is already here or downloading: ask, never guess.
            answer = try { port.availability(emptySet(), 0.0, null) } catch (e: Exception) { if (e is CancellationException) throw e; null }
                ?: return Outcome.Fail("Couldn’t check your library just now. Try Play again in a moment.", retry = true)
            GetPlay.localFor(answer, target)?.let { return Outcome.Play(it.media, download = false) }
        }
        var dl = GetPlay.downloadFor(answer, target)
        if (dl?.stream?.ready == true) return watch(dl)
        if (dl != null && GetPlay.dead(dl)) { deadHere = dl; dl = null }
        found = prepared?.takeIf { it.complete && it.errors.isEmpty() }
        if (dl == null && !port.rights(GetPlay.offer(found))) return Outcome.Declined
        joinedFirst = dl != null
        if (dl != null) (if (dl.kept && !dl.ahead) racing else others)[dl.hash] = port.now()
        say(GetPlay.Step(if (dl != null) "Checking the download…" else "Asking your sources for a copy…"))
        var watching = false
        try {
            return wait(answer, dl).also { watching = it is Outcome.Play }
        } catch (e: ApiException) {
            return when (e.status) {
                503 -> Outcome.Fail("No sources are connected yet.", retry = false)
                507 -> Outcome.Fail("Your library is full. Free some space in Downloads.", retry = false)
                else -> Outcome.Fail("Couldn’t start this one. Try again in a moment.", retry = true)
            }
        } catch (e: IllegalArgumentException) {
            return Outcome.Fail("Couldn’t start this one. Try again in a moment.", retry = true) // a 200 that isn't JSON
        } finally {
            // Closed (or failed) before the picture: what this press started stops. One with nothing on the NAS is
            // cancelled, one with data is paused and kept for 30 min, so Get & play again resumes it.
            if (!watching) withContext(NonCancellable) {
                abandoned = true
                racing.keys.toList().forEach { letGo(it) }
            }
        }
    }

    private suspend fun watch(d: DownloadRow): Outcome.Play {
        if (d.phase == "paused" || d.ahead) quietly(d.hash, "resume") // the rest arrives while it plays
        return Outcome.Play(d.stream!!.media!!, download = true)
    }

    private suspend fun quietly(hash: String, what: String) {
        try { port.call(hash, what) } catch (e: Exception) { if (e is CancellationException) throw e }
    }

    // A copy of its own only once the rights question was answered: now, or on this device before.
    private var joinedFirst = false
    private fun mayAdd() = !joinedFirst || port.rightsRemembered()

    private fun copies() = copyNo + minOf(GetPlay.candidates(found, tried).size, maxOf(0, GetPlay.MAX_COPIES - tried.size))

    // ----- The lookup (the web's releaseChoices, eager)

    private suspend fun lookup(): Releases {
        val begun = port.now()
        var data = port.releases(0.0)
        while (!data.complete && port.now() < begun + GetPlay.PATIENCE_MS) {
            if (copyNo == 0 && deadHere == null) say(GetPlay.looking(data, tried, isAdmin, port.now() - looked))
            if (GetPlay.takesAtOnce(GetPlay.candidates(data).firstOrNull())) return data
            val wait = if (port.now() - begun < GetPlay.LOOK_MS) GetPlay.LOOK_STEP else 4.0
            val asked = port.now()
            data = port.releases(wait)
            val rest = (wait * 1000).toLong() - (port.now() - asked)
            if (!data.complete && rest > 50) port.sleep(rest) // a server that doesn't hold never makes a busy loop
        }
        return data
    }

    private suspend fun lookupOnce(): Releases = try {
        lookup()
    } catch (e: ApiException) {
        if (e.status == 503) throw e
        if (copyNo == 0) say(GetPlay.Step("The lookup failed. Trying once more…"))
        port.sleep(2_000)
        lookup()
    }

    private suspend fun next(): Release? {
        val have = found ?: lookupOnce().also { found = it }
        var r = GetPlay.candidates(have, tried).firstOrNull()
        if (r == null && !have.complete) {
            found = lookupOnce()
            r = GetPlay.candidates(found, tried).firstOrNull()
        }
        return r
    }

    // ----- Copies

    private suspend fun add(r: Release): Boolean {
        tried.add(r.title)
        try {
            val res = port.add(r)
            val digest = res.infoHash.lowercase()
            if (!HASH.matches(digest) || digest in seenHashes) return false // same torrent, another listing
            seenHashes.add(digest)
            tracked.add(digest)
            picked = r.memberLabel.ifEmpty { null } ?: picked // the member-safe words, never the release name
            numbers[digest] = ++copyNo
            labels[digest] = r.memberLabel.ifEmpty { null }
            if (res.joined) { others[digest] = port.now(); return true } // someone's download: watched, never cancelled
            racing[digest] = port.now()
            if (abandoned) drop(digest)
            return true
        } catch (e: ApiException) {
            if (e.status == 0) {
                // Review S3: the NAS didn't answer, so this copy wasn't tried. Counted, a drop used all 3 in a second.
                tried.remove(r.title)
                say(GetPlay.Step(GetPlay.NAS_AWAY))
                port.sleep(GetPlay.AWAY_PAUSE_MS)
                return false
            }
            if (e.status == 507) throw e // the NAS is full: no other copy will fit either
            if (e.status == 409) refused++ // its name is already in the downloads folder (PT-60)
            if (e.status == 429 && e.message?.isNotBlank() == true && e.message != "HTTP 429") capped = e.message // PT-68
            return false
        }
    }

    private suspend fun startNext(first: Release?): Boolean {
        var r = first
        while (r != null) {
            if (add(r)) return true
            if (tried.size >= GetPlay.MAX_COPIES) return false
            r = next()
        }
        return false
    }

    private suspend fun drop(digest: String) {
        racing.remove(digest)
        tracked.remove(digest)
        quietly(digest, "cancel")
    }

    private suspend fun letGo(digest: String) {
        if (digest !in racing) {
            if (digest in others) given[digest] = rows[digest]
            others.remove(digest)
            return
        }
        if (!GetPlay.hasData(rows[digest])) return drop(digest)
        racing.remove(digest)
        quietly(digest, "keep")
    }

    private fun copyName(digest: String) = numbers[digest]?.let { "copy $it" } ?: "the download already here"
    private fun copyLabel(digest: String?) = if (copyNo > 1) labels[digest] else picked
    private fun upper(s: String) = s.replaceFirstChar { it.uppercaseChar() }

    private fun noCopy(network: com.clearstream.android.api.NetworkFacts?): Outcome {
        val cause = if (GetPlay.offline(network)) " Your library’s download client has lost its connection, so no copy could be reached." else ""
        val told = notes.joinToString(". ") { upper(it) }
        return Outcome.Fail("No working copy found.${if (told.isNotEmpty()) " $told." else ""}$cause Try again later or choose a different version.", retry = true)
    }

    private fun missing(): String {
        val f = found
        val outage = f != null && f.errors.isNotEmpty() && f.choices.isEmpty() && f.packs.isEmpty()
        return when {
            f == null -> "No sources are connected yet."
            // Copies only the web app's chooser offers, as the button says. Listed copies count even when sources is 0
            // (a search answered from the local index before source discovery finishes).
            f.choices.isNotEmpty() -> GetPlay.CHOOSE_IN_WEB
            f.sources == 0 -> "No sources are connected yet."
            f.packs.isNotEmpty() -> "This episode only comes as part of a bigger pack."
            outage -> "Some of your sources aren’t answering, and the others don’t have this one."
            else -> "None of your sources can supply this one right now. Try again later."
        }
    }

    // ----- The wait

    private suspend fun wait(first: Availability, dl: DownloadRow?): Outcome {
        looked = port.now()
        var avail = first
        deadHere?.let { d ->
            val reason = GetPlay.swapReason(d, avail.network, theirs = true)
            notes.add("the download already here: $reason")
            given[d.hash] = d
            say(GetPlay.Step("The download already here isn’t working: $reason. Looking for another copy…"))
        }
        if (dl == null) {
            startNext(next())
            if (racing.isEmpty() && others.isEmpty()) {
                if (deadHere != null && found?.choices?.isNotEmpty() == true) return noCopy(avail.network)
                if (refused > 0 && refused == tried.size) return Outcome.Fail(if (refused == 1)
                    "This copy’s name is already in use: files with that name are already in the downloads folder. Only an administrator can add it."
                else "All $refused copies’ names are already in use: files with those names are already in the downloads folder. Only an administrator can add them.", retry = false)
                capped?.let { return Outcome.Fail(it, retry = true) }
                val outage = found?.let { it.errors.isNotEmpty() && it.choices.isEmpty() && it.packs.isEmpty() } == true
                return Outcome.Fail(if (tried.isNotEmpty()) "Your sources couldn’t hand over ${if (tried.size == 1) "the copy" else "any of the ${tried.size} copies"} just now. Try again in a moment."
                else missing(), retry = tried.isNotEmpty() || outage)
            }
            say(GetPlay.status(null, picked))
        } else if (dl.phase == "paused" || dl.ahead) {
            quietly(dl.hash, "resume")
        }
        var started = port.now()
        var stuckSince: Long? = null
        var failed = false
        var awaySince: Long? = null
        while (true) {
            val asked = port.now()
            val held = avail.version != null && !failed
            try {
                avail = port.availability(tracked, if (held) GetPlay.pollMs(asked - started) / 1000.0 else 0.0, avail.version.takeIf { held })
                failed = false
            } catch (e: Exception) {
                if (e is CancellationException) throw e
                failed = true // asked again after a pause
            }
            if (failed) {
                // Review S3: the last answer is stale, so nothing is swapped or given up on it (a cancel would fail
                // too, leaving the copy downloading on the NAS), and the words say whose silence it is.
                if (awaySince == null) awaySince = asked
                stuckSince = null
                say(GetPlay.Step(GetPlay.NAS_AWAY))
                port.sleep(maxOf(100, GetPlay.pollMs(port.now() - started) - (port.now() - asked)))
                continue
            }
            awaySince?.let { away ->
                // The time the NAS couldn't be seen isn't a copy's wait (PLAY_SWAP_AFTER, the stuck deadline).
                val lost = asked - away
                for (e in racing.entries) e.setValue(e.value + lost)
                for (e in others.entries) e.setValue(e.value + lost)
                started += lost
                awaySince = null
            }
            val downloads = avail.downloads.mapNotNull { GetPlay.episodeView(it, target) }
            fun row(digest: String) = downloads.firstOrNull { it.hash == digest }
            GetPlay.localFor(avail, target)?.let { ready ->
                // In the library now, most often because a copy finished. Only copies still coming are cancelled.
                for (digest in racing.keys.toList()) {
                    val d = row(digest) ?: continue
                    if (d.phase == "ready" || d.progress >= 1) racing.remove(digest)
                    else if (d.stream?.ready == true) { rows[digest] = d; letGo(digest) } else drop(digest)
                }
                return Outcome.Play(ready.media, download = false)
            }
            for (digest in racing.keys + others.keys) row(digest)?.let { rows[digest] = it }
            val winner = racing.keys.firstNotNullOfOrNull { row(it)?.takeIf { d -> d.stream?.ready == true } }
                ?: downloads.firstOrNull { (it.hash in others || it.hash in given) && it.stream?.ready == true }
            if (winner != null) {
                racing.keys.filter { it != winner.hash }.forEach { drop(it) }
                return watch(winner)
            }
            // Queued behind other downloads: to the front of qBittorrent's queue, once per copy.
            for (digest in racing.keys + others.keys) {
                val d = row(digest) ?: continue
                if (digest !in fronted && (d.wait?.stage ?: if (d.label == "Waiting to start") "queued" else null) == "queued") {
                    fronted.add(digest)
                    quietly(d.hash, "front")
                }
            }
            var swapped = false
            for ((digest, since) in (racing.entries + others.entries).map { it.key to it.value }) {
                if (digest !in racing && digest !in others) continue
                val d = row(digest)
                val own = digest in racing
                val age = port.now() - since
                val dead = d?.phase == "error" || (d == null && age >= GetPlay.SWAP_AFTER_MS)
                val moving = !dead && GetPlay.moving(d)
                if (!dead && age < GetPlay.SWAP_AFTER_MS) continue
                if (moving && d!!.dlspeed >= GetPlay.MIN_RATE) continue
                if (moving) {
                    // Slow but moving: kept, with one more copy alongside it, once, if another is worth trying.
                    if (digest in backed || racing.size + others.size >= 2 || tried.size >= GetPlay.MAX_COPIES || !mayAdd()) continue
                    backed.add(digest)
                    val r = next() ?: continue
                    say(GetPlay.Step("${upper(copyName(digest))} is slow (${GetPlay.speed(d!!.dlspeed)}), so copy ${copyNo + 1} of ${maxOf(copies(), copyNo + 1)} is starting alongside it…",
                        words = listOfNotNull(copyLabel(digest))))
                    swapped = true
                    startNext(r)
                    continue
                }
                val label = copyName(digest)
                val reason = GetPlay.swapReason(d, avail.network, theirs = !own || digest !in numbers)
                fun gaveUp() { if (notes.none { it.startsWith("$label:") }) notes.add("$label: $reason") }
                val failedWord = if (digest in numbers) "didn’t work" else "isn’t working"
                val can = tried.size < GetPlay.MAX_COPIES && mayAdd()
                if (can && GetPlay.candidates(found, tried).isEmpty() && found?.complete != true)
                    say(GetPlay.Step("${upper(label)}: $reason. Looking for another copy…", words = listOfNotNull(picked)))
                val r = if (can) next() else null
                if (r != null) {
                    letGo(digest)
                    gaveUp()
                    say(GetPlay.Step("${upper(label)} $failedWord: $reason. Trying copy ${copyNo + 1} of ${maxOf(copies(), copyNo + 1)}…", words = listOfNotNull(picked)))
                    swapped = true
                    startNext(r)
                } else if (dead) {
                    letGo(digest) // nothing left to try; a slow copy is still better than none
                    gaveUp()
                }
            }
            if (racing.isEmpty() && others.isEmpty()) return noCopy(avail.network)
            val waited = port.now() - started
            if (!swapped) {
                val all = (racing.keys + others.keys).mapNotNull { row(it) }
                val lead = all.maxByOrNull { it.dlspeed } // the one getting the most now, this press's own first
                val more = lead != null && mayAdd() && copies() > copyNo
                val leadAge = lead?.let { port.now() - (racing[it.hash] ?: others[it.hash] ?: started) } ?: 0
                val stuck = !more && waited >= GetPlay.STUCK_AFTER_MS && leadAge >= GetPlay.SWAP_AFTER_MS && all.none { GetPlay.moving(it) } &&
                    GetPlay.stuckStage(lead)
                stuckSince = if (stuck) stuckSince ?: port.now() else null
                if (stuck && lead != null && port.now() - stuckSince!! >= GetPlay.GIVE_UP_AFTER_MS) {
                    // A total deadline: end it, say why. A copy with data is kept for a later press.
                    val label = copyName(lead.hash)
                    val took = GetPlay.age((port.now() - (racing[lead.hash] ?: others[lead.hash] ?: started)) / 1000.0)
                    if (notes.none { it.startsWith("$label:") })
                        notes.add("$label: " + if (lead.wait?.stage == "paused") GetPlay.swapReason(lead)  // day 38
                            else "${if (lead.wait?.connected == true) "connected, but nothing arrived" else "nobody sharing it could be reached"} in $took")
                    (racing.keys + others.keys).toList().forEach { letGo(it) }
                    return noCopy(avail.network)
                }
                val of = maxOf(copies(), copyNo)
                say(GetPlay.status(lead, copyLabel(lead?.hash), GetPlay.Ctx(
                    network = avail.network, stuck = stuck, note = notes.lastOrNull(),
                    copy = if (copyNo > 1) "copy ${numbers[lead?.hash] ?: copyNo} of $of" else null,
                    resumed = dl != null && lead?.hash == dl.hash && (dl.phase == "paused" || dl.ahead), shown = shown,
                )))
            }
            // A NAS that holds the ask paces the loop itself; otherwise one ask every poll, whatever the answer took.
            val nowHeld = avail.version != null && !failed
            val pause = if (nowHeld) GetPlay.HELD_GAP_MS - (port.now() - asked) else maxOf(100, GetPlay.pollMs(waited) - (port.now() - asked))
            if (pause > 0) port.sleep(pause)
        }
    }

    companion object {
        private val HASH = Regex("^[0-9a-f]{40}([0-9a-f]{24})?$")
    }
}
