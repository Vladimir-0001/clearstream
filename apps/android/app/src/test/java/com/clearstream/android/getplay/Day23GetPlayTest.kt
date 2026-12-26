package com.clearstream.android.getplay

import com.clearstream.android.api.ApiException
import com.clearstream.android.api.Availability
import com.clearstream.android.api.Choice
import com.clearstream.android.api.Confidence
import com.clearstream.android.api.DownloadRow
import com.clearstream.android.api.DownloadStream
import com.clearstream.android.api.LibraryFile
import com.clearstream.android.api.LibraryItem
import com.clearstream.android.api.Level
import com.clearstream.android.api.MediaItem
import com.clearstream.android.api.NetworkFacts
import com.clearstream.android.api.Release
import com.clearstream.android.api.Releases
import com.clearstream.android.api.StreamEpisode
import com.clearstream.android.api.Submitted
import com.clearstream.android.api.Title
import com.clearstream.android.api.WaitFacts
import com.clearstream.android.ui.SearchHits
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.Json
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Day 23 (docs/PLAY-NOW.md "Day 23: Get & play on Android"): the web's Get & play on Android. The words are app.js's
 * (`prepStatus`, `swapReason`, `getWait`, `downloadingWords`), the copy is `playCandidates`', and one press
 * ([GetPlayRun]) runs against a fake NAS on a virtual clock.
 */
class Day23GetPlayTest {
    private val json = Json { ignoreUnknownKeys = true; coerceInputValues = true; explicitNulls = false }
    private val film = MediaItem(id = 77, title = "Film", kind = "video", size = 100L * 1024 * 1024)

    private fun rel(title: String, level: String = "fast", torrent: String? = "https://x/$title.torrent", magnet: String? = null,
                    size: Long? = 1_000, external: Boolean = false, res: Int = 1080, otherYear: Boolean = false, label: String = "Full HD 1080p") =
        Release(title = title, provider = "local", torrentUrl = torrent, magnetUrl = magnet, sizeBytes = size, memberLabel = label,
            availability = Level(level), compat = Level(if (external) "external" else "browser"),
            quality = com.clearstream.android.api.Quality(res), confidence = Confidence(otherYear))

    // ----- Which copy (playCandidates)

    @Test fun labelledDubsAndHardSubsNeverBecomeBackups() {
        val dub = json.decodeFromString<Release>("""{"title":"dub","torrent_url":"x","manual_only":"Polish audio"}""")
        val hard = rel("hc").copy(manualOnly = "Subtitles can’t be turned off")
        val data = Releases(choices = listOf(Choice(dub, alternates = listOf(rel("plain"), hard))))
        assertEquals(listOf("plain"), GetPlay.candidates(data).map { it.title })
        assertTrue(GetPlay.candidates(data, setOf("plain")).isEmpty())
    }

    @Test fun theRecommendedCopyFirstThenTheQuickestToStart() {
        val data = Releases(choices = listOf(
            Choice(rel("big4k", res = 2160, size = 10), alternates = listOf(rel("conv", external = true, size = 5), rel("small", size = 2_000))),
            Choice(rel("rec", size = 9_000), recommended = true),
            Choice(rel("nobody", level = "none")), Choice(rel("nolink", torrent = null)), Choice(rel("remake", otherYear = true)),
        ))
        assertEquals(listOf("rec", "small", "big4k", "conv"), GetPlay.candidates(data).map { it.title })
        assertEquals("a tried copy is never tried again", listOf("small", "big4k", "conv"), GetPlay.candidates(data, setOf("rec")).map { it.title })
        assertTrue(GetPlay.takesAtOnce(rel("a", level = "good")))
        assertFalse("a 4K copy waits for the other sources", GetPlay.takesAtOnce(rel("a", res = 2160)))
    }

    @Test fun theRightsQuestionNamesTheCopyOnlyWhenTheIndexIsSure() {
        val data = Releases(choices = listOf(Choice(rel("rec", size = 1_610_612_736), recommended = true)), confident = true)
        assertEquals("Full HD 1080p · 1.5 GB", GetPlay.offer(data))
        assertNull(GetPlay.offer(data.copy(confident = false)))
    }

    @Test fun theLookupAnswerDecodesAsTheServerSendsIt() {
        val data = json.decodeFromString(Releases.serializer(), """{"choices":[{"tier":"1080p","recommended":true,"release":{"key":"k",
            "title":"A.2024.1080p","provider":"bitmagnet","torrent_url":null,"magnet_url":"magnet:?xt=urn:btih:abc","size_bytes":123,
            "member_label":"Full HD 1080p","availability":{"level":"fast","label":"Widely available"},"compat":{"level":"browser"},
            "confidence":{"level":"high","year_differs":false},"quality":{"resolution":1080}},"alternates":[]}],"packs":[],
            "errors":[],"sources":2,"complete":false,"settled":true,"pending":["Public"],"confident":true}""")
        assertEquals("A.2024.1080p", GetPlay.candidates(data).single().title)
        assertEquals(listOf("Public"), data.pending)
    }

    // ----- The wait's words (prepStatus): only what the server says this copy is doing

    private fun row(stage: String? = "downloading", connected: Boolean = true, peers: Int? = null, speed: Long = 0, fraction: Double? = null,
                    ready: Boolean = false, phase: String = "downloading", age: Double? = 12.0, need: Long? = null, hash: String = "a".repeat(40),
                    progress: Double = 0.0, dead: String? = null, label: String? = null, queue: Int? = null, opening: Int? = null) =
        DownloadRow(hash = hash, phase = phase, label = label, dlspeed = speed, progress = progress,
            wait = stage?.let { WaitFacts(it, connected, peers, age, dead, queue = queue) },
            stream = if (fraction != null || ready) DownloadStream(film, ready = ready, fraction = fraction, needBytes = need, opening = opening) else null)

    @Test fun theStepsSayWhatTheDownloadIsDoing() {
        assertEquals(GetPlay.Step("Starting the download…", words = listOf("Full HD 1080p")), GetPlay.status(null, "Full HD 1080p"))
        val looking = GetPlay.status(row("metadata", connected = false), "Full HD 1080p")
        assertEquals("Looking for people sharing this…", looking.step)
        assertEquals("Full HD 1080p · 0 found so far · 12 s", looking.detail)
        assertEquals("Getting the file’s details from people sharing it…", GetPlay.status(row("metadata"), null).step)
        assertEquals("a member's answer has no count", "connected to people sharing it · 12 s", GetPlay.status(row("metadata"), null).detail)
        assertEquals("connected to 3 people · 12 s", GetPlay.status(row("metadata", peers = 3), null).detail)
        val queued = GetPlay.status(row("queued", queue = 2), null)
        assertEquals("Waiting for a free download slot…", queued.step)
        assertEquals("other downloads are using them all · number 2 in the queue · 12 s", queued.detail)
        // 8 MiB of a 100 MiB file at 4 MiB/s: half of the 16 MiB opening the server asks for (its `opening`, day 28).
        val start = GetPlay.status(row(speed = 4L * 1024 * 1024, fraction = 0.08, need = 16L * 1024 * 1024, opening = 50), "Full HD 1080p")
        assertEquals("Downloading the start…", start.step)
        assertEquals(50, start.pct)
        assertEquals("Full HD 1080p · 4.0 MB/s · 50% of the opening", start.detail)
        assertEquals("nothing arriving is said as such", "nothing arriving this second · 50% of the opening",
            GetPlay.status(row(fraction = 0.08, need = 16L * 1024 * 1024, opening = 50), null).detail)
        assertEquals("Getting the last pieces the player needs…", GetPlay.status(row(fraction = 0.3, need = 16L * 1024 * 1024, opening = 99), null).step)
        assertEquals("Starting…", GetPlay.status(row(ready = true, fraction = 0.3), null).step)
        assertEquals("Nobody sharing this is connected right now…", GetPlay.status(row("stalled", connected = false, fraction = 0.01), null).step)
        assertEquals("Your library can’t reach anyone sharing files right now",
            GetPlay.status(row("metadata", connected = false), null, GetPlay.Ctx(network = NetworkFacts(status = "firewalled", reachable = false))).step)
        assertEquals("Stuck: nobody sharing this copy can be reached",
            GetPlay.status(row("metadata", connected = false), null, GetPlay.Ctx(stuck = true)).step)
        assertEquals("copy 2 of 3 · copy 1: nobody was sharing it", GetPlay.status(row("metadata", connected = false, age = null), null,
            GetPlay.Ctx(copy = "copy 2 of 3", note = "copy 1: nobody was sharing it")).detail.removePrefix("0 found so far · "))
        for (s in listOf(looking, start, queued)) assertFalse(s.detail, s.detail.contains("magnet") || s.detail.contains("torrent"))
    }

    /** Day 28 P0 (docs/GET-AND-PLAY.md "Day 28: the wait's percentage"): "1% to about 25% loading at the start, then it
     *  begins playing". Before, the share of a 24 MiB stand-in until the file's probe lowered the opening to 8. Now the
     *  server's `opening`: none until it is settled, then never lower than what this press showed of the copy. */
    @Test fun theWaitsNumberIsTheServersAndNeverGoesBack() {
        val shown = HashMap<String, Int>()
        val ctx = GetPlay.Ctx(shown = shown)
        val mib = 1024L * 1024
        val before = GetPlay.status(row(speed = 4 * mib, fraction = 0.06, need = 24 * mib, opening = null), null, ctx)
        assertEquals("Downloading the start…", before.step)
        assertNull("no bar and no number before the opening is known (was 25)", before.pct)
        assertEquals(87, GetPlay.status(row(speed = 4 * mib, fraction = 0.07, need = 8 * mib, opening = 87), null, ctx).pct)
        assertEquals("the opening grew back when it slowed: held", 87,
            GetPlay.status(row(speed = 4 * mib, fraction = 0.08, need = 24 * mib, opening = 33), null, ctx).pct)
        assertEquals("another copy has its own", 40, GetPlay.status(row(fraction = 0.08, need = 24 * mib, opening = 40, hash = "b".repeat(40)), null, ctx).pct)
        assertEquals(100, GetPlay.status(row(ready = true, fraction = 0.09, opening = 100), null, ctx).pct)
    }

    @Test fun whyACopyWasGivenUp() {
        assertEquals("nobody was sharing it (none found in 20 s)",
            GetPlay.swapReason(row("metadata", connected = false, phase = "error", dead = "no_peers", label = "Nobody is sharing this copy right now")))
        assertEquals("your library couldn’t reach anyone sharing it (its download client is offline)",
            GetPlay.swapReason(row("metadata", connected = false, phase = "error", dead = "no_peers"), NetworkFacts(reachable = false)))
        assertEquals("its file details hadn’t arrived after 45 s", GetPlay.swapReason(row("metadata", phase = "preparing")))
        assertEquals("it never showed up in your library’s downloads within 45 s", GetPlay.swapReason(null))
        assertEquals("it was still too slow after 45 s (150 KB/s)", GetPlay.swapReason(row(speed = 150L * 1024)))
        assertEquals("12 s", GetPlay.age(12.4)); assertEquals("3 min", GetPlay.age(170.0)); assertEquals("2 h", GetPlay.age(7200.0))
    }

    // ----- The title page's button (renderPrimary): Play for what is here or under way, else Get & play

    @Test fun theButtonSaysWhatThePressWillDo() {
        val here = Availability(local = listOf(LibraryFile(film, position = 300.0, duration = 6000.0)))
        assertEquals("Resume", GetPlay.button(here, null, null).label)
        assertEquals("Play", GetPlay.button(Availability(local = listOf(LibraryFile(film))), null, null).label)
        val coming = GetPlay.button(Availability(downloads = listOf(row(progress = 0.3, speed = 0))), null, null)
        assertEquals("a download already under way plays, never got again (U20-5)", GetPlay.Offer("Play", "Waiting for sources · 30%"), coming)
        val deadHere = row("metadata", connected = false, phase = "error")
        assertEquals("Get & play", GetPlay.button(Availability(downloads = listOf(deadHere)), null, null).label)
        assertEquals(GetPlay.Offer("Get & play", GetPlay.GET_WAIT), GetPlay.button(Availability(), null, null))
        val fast = Releases(choices = listOf(Choice(rel("a"), recommended = true)), sources = 1)
        assertEquals("Plays while it downloads · widely shared, so it usually starts in seconds.", GetPlay.button(Availability(), fast, null).hint)
        val none = GetPlay.button(Availability(), Releases(sources = 1), null)
        assertEquals(GetPlay.Offer("Not available right now", "None of your sources has a copy right now.", enabled = false), none)
        assertEquals("a lookup still asking promises nothing", "Get & play", GetPlay.button(Availability(), Releases(sources = 1, complete = false), null).label)
        assertTrue(GetPlay.aired("2024-01-02", "2026-11-25")); assertFalse(GetPlay.aired("2027-01-02", "2026-11-25")); assertTrue(GetPlay.aired("", "2026-11-25"))
    }

    @Test fun aSeasonPackStandsForTheAskedEpisodeOnly() {
        val e3 = MediaItem(id = 3, title = "E3", kind = "video", size = 10)
        val pack = DownloadRow(hash = "b".repeat(40), phase = "downloading", season = 1, seasons = listOf(1),
            stream = DownloadStream(MediaItem(1, "E1", "video"), episodes = listOf(StreamEpisode(1, 3, e3, ready = true), StreamEpisode(1, 4, null))))
        val a = Availability(downloads = listOf(pack))
        assertEquals(e3, GetPlay.downloadFor(a, GetPlay.Target(1, 3))!!.stream!!.media)
        assertNull("not reached yet: no stream, so nothing plays", GetPlay.downloadFor(a, GetPlay.Target(1, 4))!!.stream)
        assertNull("another season", GetPlay.downloadFor(a, GetPlay.Target(2, 1)))
        val lib = Availability(local = listOf(LibraryFile(e3, season = 1, episodes = listOf(3))))
        assertEquals(e3, GetPlay.localFor(lib, GetPlay.Target(1, 3))!!.media)
        assertNull(GetPlay.localFor(lib, GetPlay.Target(1, 4)))
    }

    // ----- Search: the catalog's titles beside the library's

    @Test fun searchShowsCatalogTitlesTheLibraryDoesNotHold() {
        val held = Title("tt1", "movie", "Held")
        val lib = listOf(LibraryItem(key = "m1", kind = "movie", name = "Held", title = held))
        val catalog = listOf(held, Title("tt2", "movie", "New"), Title("tt2", "movie", "New"), Title("tt1", "series", "Same id, a show"))
        assertEquals(listOf("tt2" to "movie", "tt1" to "series"), SearchHits.newTitles(catalog, lib, null).map { it.id to it.kind })
        assertEquals("the whole library counts too", listOf("tt1" to "series"),
            SearchHits.newTitles(catalog, emptyList(), lib + LibraryItem(key = "m2", kind = "movie", name = "New", title = Title("tt2", "movie", "New"))).map { it.id to it.kind })
    }

    // ----- One press against a fake NAS

    private inner class FakeNas(var rights: Boolean = false, var answer: Boolean = true) : GetPlayRun.Port {
        var clock = 0L
        val calls = ArrayList<String>()
        val adds = ArrayList<String>()
        var asked = 0
        var releases = Releases(choices = listOf(Choice(rel("copy1", label = "Full HD 1080p"), recommended = true, alternates = listOf(rel("copy2", label = "HD 720p")))), sources = 1)
        /** hash -> what availability says about it, by how many asks it has seen. */
        var rows: (hash: String, asks: Int) -> DownloadRow? = { _, _ -> null }
        var local: List<LibraryFile> = emptyList()
        var addError: ApiException? = null
        var hold: CompletableDeferred<Unit>? = null
        var holdFrom = 1 // the ask (1-based) from which [hold] holds
        private val started = ArrayList<String>()
        private val askCount = HashMap<String, Int>()
        override fun now() = clock
        override suspend fun sleep(ms: Long) { clock += ms }
        override suspend fun releases(wait: Double) = releases
        override suspend fun availability(tracked: Set<String>, wait: Double, since: String?): Availability {
            if (asked + 1 >= holdFrom) hold?.await()
            clock += 100
            asked++
            val ds = started.mapNotNull { h -> askCount[h] = (askCount[h] ?: 0) + 1; rows(h, askCount[h]!!) }
            return Availability(local = local, downloads = ds, version = "v$asked")
        }
        override suspend fun add(r: Release): Submitted {
            addError?.let { throw it }
            adds += r.title
            val h = (if (r.title == "copy1") "1" else "2").repeat(40)
            started += h
            return Submitted(h, r.title)
        }
        override suspend fun call(hash: String, what: String) { calls += "$what ${hash.take(1)}" }
        override suspend fun rights(offer: String?): Boolean { if (!rights) rights = answer; return answer }
        override fun rightsRemembered() = rights
    }

    private fun press(nas: GetPlayRun.Port, said: MutableList<GetPlay.Step> = ArrayList(), avail: Availability? = Availability()): GetPlayRun.Outcome {
        var out: GetPlayRun.Outcome? = null
        runTest { out = GetPlayRun(nas, null, isAdmin = false) { said += it }.run(avail) }
        return out!!
    }

    @Test fun aNewTitleAsksTheRightsQuestionOnceAndPlaysWhenItsOpeningIsIn() {
        val nas = FakeNas()
        nas.rows = { h, n -> when {
            n == 1 -> row("metadata", connected = true, hash = h)
            n < 4 -> row(speed = 4L * 1024 * 1024, fraction = 0.04, need = 16L * 1024 * 1024, hash = h)
            else -> row(speed = 4L * 1024 * 1024, fraction = 0.2, ready = true, hash = h)
        } }
        val said = ArrayList<GetPlay.Step>()
        val out = press(nas, said)
        assertEquals(GetPlayRun.Outcome.Play(film, download = true), out)
        assertEquals(listOf("copy1"), nas.adds)
        assertTrue("nothing it started was cancelled", nas.calls.isEmpty())
        val steps = said.map { it.step }.distinct()
        assertEquals(listOf("Asking your sources for a copy…", "Starting the download…", "Getting the file’s details from people sharing it…",
            "Downloading the start…"), steps)
        assertTrue(nas.rights)
        assertEquals("asked once a poll, not in a busy loop", 4, nas.asked)
    }

    @Test fun cancellingTheRightsQuestionAddsNothing() {
        val nas = FakeNas(answer = false)
        assertEquals(GetPlayRun.Outcome.Declined, press(nas))
        assertTrue(nas.adds.isEmpty())
    }

    @Test fun aDeadCopyIsSwappedForTheNextAndCancelled() {
        val nas = FakeNas(rights = true)
        nas.rows = { h, n -> when {
            h.startsWith("1") -> row("metadata", connected = false, phase = "error", dead = "no_peers", hash = h, label = "Nobody is sharing this copy right now")
            n < 2 -> row("metadata", hash = h)
            else -> row(ready = true, fraction = 0.3, speed = 1, hash = h)
        } }
        val said = ArrayList<GetPlay.Step>()
        assertEquals(GetPlayRun.Outcome.Play(film, download = true), press(nas, said))
        assertEquals(listOf("copy1", "copy2"), nas.adds)
        assertEquals("the dead copy had nothing on the NAS: cancelled, not kept", listOf("cancel 1"), nas.calls)
        assertTrue(said.map { it.step }.toString(),
            said.any { it.step == "Copy 1 didn’t work: nobody was sharing it (none found in 20 s). Trying copy 2 of 2…" })
        assertTrue("the wait says which copy now", said.any { it.detail.contains("copy 2 of 2") })
    }

    @Test fun aDownloadAlreadyUnderWayIsPlayedNotGotAgain() {
        val nas = FakeNas(rights = false, answer = false) // never asked: nothing new is fetched
        val under = row(speed = 1_000, fraction = 0.05, need = 16L * 1024 * 1024, hash = "c".repeat(40), progress = 0.05)
        var n = 0
        val port = object : GetPlayRun.Port by nas {
            override suspend fun availability(tracked: Set<String>, wait: Double, since: String?): Availability {
                nas.clock += 100
                return Availability(downloads = listOf(if (++n < 3) under else under.copy(stream = under.stream!!.copy(ready = true))), version = "v$n")
            }
        }
        val said = ArrayList<GetPlay.Step>()
        val out = press(port, said, Availability(downloads = listOf(under)))
        assertEquals(GetPlayRun.Outcome.Play(film, download = true), out)
        assertTrue(nas.adds.isEmpty())
        assertEquals("Checking the download…", said.first().step)
        assertTrue("never cancelled or kept: it isn't this press's", nas.calls.isEmpty())
    }

    @Test fun aTitleOnTheNasPlaysAtOnce() {
        val nas = FakeNas(answer = false)
        assertEquals(GetPlayRun.Outcome.Play(film, download = false), press(nas, avail = Availability(local = listOf(LibraryFile(film)))))
        assertTrue(nas.adds.isEmpty())
        assertEquals("a partial (library-only) answer is asked again, never trusted", GetPlayRun.Outcome.Declined,
            press(FakeNas(answer = false), avail = Availability(partial = true)))
    }

    @Test fun aFullNasSaysSo() {
        val nas = FakeNas(rights = true)
        nas.addError = ApiException(507, "Not enough space")
        assertEquals(GetPlayRun.Outcome.Fail("Your library is full. Free some space in Downloads.", retry = false), press(nas))
    }

    @Test fun nothingToGetSaysWhy() {
        val nas = FakeNas(rights = true)
        nas.releases = Releases(sources = 1)
        assertEquals(GetPlayRun.Outcome.Fail("None of your sources can supply this one right now. Try again later.", retry = false), press(nas))
        nas.releases = Releases(sources = 0)
        assertEquals("No sources are connected yet.", (press(nas) as GetPlayRun.Outcome.Fail).text)
    }

    @Test fun closingTheWaitStopsWhatThePressStarted() = runTest {
        val nas = FakeNas(rights = true)
        nas.rows = { h, _ -> row(speed = 1_000, fraction = 0.01, progress = 0.01, hash = h) } // some of it is on the NAS
        // One answer with some of it on the NAS, then the next ask is held (the fake never gets ready), and the wait closes.
        nas.hold = CompletableDeferred()
        nas.holdFrom = 2
        val job = launch { GetPlayRun(nas, null, false) {}.run(Availability()) }
        testScheduler.advanceUntilIdle()
        assertEquals(1, nas.asked)
        job.cancel()
        testScheduler.advanceUntilIdle()
        assertEquals("a copy with data is kept for a later press, never left downloading", listOf("keep 1"), nas.calls)
    }

    // ----- The server's order (play_rank) and copies only the web app's chooser offers (manual_only)
    // Real answers: releases.group at ee5782b1 (#760) for "Harbor Signal 2026" (US) with the names and sizes below, for an
    // English household (no language) and a Polish one (language "Polish"); `play` lists entertainment.play_order's titles.

    private val en = "Harbor.Signal.2026.1080p.AMZN.WEB-DL.H264.AC3"
    private val pl = "Harbor.Signal.2026.PL.1080p.AMZN.WEB-DL.H264.AC3"
    private val plEng = "[PL] [ENG] Harbor Signal 2026 1080p AMZN WEB-DL H264 AC3"
    private val plDotEng = "Harbor.Signal.2026.PL.ENG.1080p.AMZN.WEB-DL.H264.AC3"
    private val korsub = "Harbor.Signal.2026.KORSUB.1080p.AMZN.WEB-DL.H264.AC3"
    private val hc = "Harbor.Signal.2026.HC.1080p.AMZN.WEB-DL.H264.AC3"
    private val plHc = "Harbor.Signal.2026.PL.HC.1080p.AMZN.WEB-DL.H264.AC3"
    private val dub = "Polish audio"
    private val burned = "Subtitles can’t be turned off"
    private val gib = 1L shl 30
    private val sizes = mapOf(en to gib, pl to 2 * gib, plEng to 3 * gib, plDotEng to 4 * gib, korsub to gib / 2, hc to gib / 3, plHc to gib / 4)

    private class Listed(val title: String, val rank: Int?, val manual: String? = null, val rankKey: Boolean = true)

    /** One tier's choice as the server sends it: [copies] first is the choice's release, the rest its alternates. */
    private fun answer(recommended: Boolean, vararg copies: Listed, sources: Int = 1): String {
        fun one(c: Listed) = buildString {
            append("""{"title":"${c.title}","provider":"test","torrent_url":"https://x/${c.title.replace(' ', '_')}","size_bytes":${sizes[c.title]},""")
            append(""""tier_label":"Full HD 1080p","availability":{"level":"fast"},"compat":{"level":"likely"},""")
            append(""""confidence":{"year_differs":false},"quality":{"resolution":1080},"manual_only":${c.manual?.let { "\"$it\"" } ?: "null"}""")
            if (c.rankKey) append(""","play_rank":${c.rank}""")
            append("}")
        }
        return """{"choices":[{"tier":"1080p","recommended":$recommended,"release":${one(copies[0])},"alternates":[${copies.drop(1).joinToString(",") { one(it) }}]}],
            "packs":[],"errors":[],"sources":$sources,"complete":true}"""
    }

    private val englishHome = listOf(Listed(en, 0), Listed(plEng, 1), Listed(plDotEng, 2), Listed(plHc, 3, "$dub · $burned"),
        Listed(hc, 4, burned), Listed(korsub, 5, burned), Listed(pl, 6, dub))
    private val polishHome = listOf(Listed(pl, 0), Listed(plEng, 1), Listed(plDotEng, 2), Listed(en, 3), Listed(plHc, 4, "$dub · $burned"),
        Listed(hc, 5, burned), Listed(korsub, 6, burned))

    private fun decode(text: String) = json.decodeFromString(Releases.serializer(), text)
    private fun home(copies: List<Listed>) = decode(answer(true, *copies.toTypedArray()))

    @Test fun eachHouseholdsBackupsFollowTheServersOrder() {
        assertEquals("the server's play_order for an English household", listOf(en, plEng, plDotEng),
            GetPlay.candidates(home(englishHome)).map { it.title })
        assertEquals("a Polish household: its dub, then the bilingual copies, then plain English (server play_order)",
            listOf(pl, plEng, plDotEng, en), GetPlay.candidates(home(polishHome)).map { it.title })
        assertEquals("a tried copy is never tried again", listOf(plDotEng, en), GetPlay.candidates(home(polishHome), setOf(pl, plEng)).map { it.title })
        for (h in listOf(englishHome, polishHome)) {
            val picked = GetPlay.candidates(home(h)).map { it.title }
            assertTrue("KORSUB, HC and labelled dubs only ever come from the web app's chooser: $picked",
                picked.none { it in setOf(korsub, hc, plHc) } && (h === polishHome || pl !in picked))
        }
    }

    @Test fun theRankIsFollowedAcrossTiersAndTheRecommendationStaysFirst() {
        val data = Releases(choices = listOf(
            Choice(rel("big4k", res = 2160, size = 10).copy(playRank = 1), alternates = listOf(rel("conv", external = true, size = 5).copy(playRank = 4))),
            Choice(rel("rec", size = 9_000).copy(playRank = 0), recommended = true, alternates = listOf(rel("hc").copy(playRank = 2, manualOnly = burned))),
            Choice(rel("small", size = 2_000).copy(playRank = 3), alternates = listOf(rel("nobody", level = "none").copy(playRank = 5))),
        ))
        assertEquals(listOf("rec", "big4k", "small", "conv"), GetPlay.candidates(data).map { it.title })
        val oddLead = data.copy(choices = data.choices.map { c -> if (c.recommended) c.copy(release = c.release.copy(playRank = 9)) else c })
        assertEquals("the server's recommendation leads even if its rank says otherwise", "rec", GetPlay.candidates(oddLead).first().title)
        assertEquals(listOf("big4k", "small", "conv"), GetPlay.candidates(data, setOf("rec")).map { it.title })
    }

    @Test fun anAnswerWithoutEveryRankKeepsTheOldOrder() {
        // An older server (before day 27b) or an answer held from one: no play_rank at all, or not on every copy.
        // No language is guessed from the names: the order is the old one (start cost, then size).
        val absent = decode(answer(true, *polishHome.map { Listed(it.title, null, it.manual, rankKey = false) }.toTypedArray()))
        val nulls = decode(answer(true, *polishHome.map { Listed(it.title, null, it.manual) }.toTypedArray()))
        val partly = decode(answer(true, *polishHome.mapIndexed { i, it -> Listed(it.title, it.rank.takeIf { i != 2 }, it.manual) }.toTypedArray()))
        for (d in listOf(absent, nulls, partly)) assertEquals(listOf(pl, en, plEng, plDotEng), GetPlay.candidates(d).map { it.title })
    }

    /** Every add refused (409): the press shows which copies it tried, in its order, without ever starting one. */
    private inner class Refusing(val tried: MutableList<String>, val base: FakeNas = FakeNas(rights = true)) : GetPlayRun.Port by base {
        override suspend fun add(r: Release): Submitted { tried += r.title; throw ApiException(409, "in use") }
    }

    @Test fun aPressTriesTheServersFirstThreeCopies() {
        val tried = ArrayList<String>()
        val nas = Refusing(tried)
        nas.base.releases = home(polishHome)
        val out = press(nas)
        assertEquals("the dub, then the two bilingual copies; the 3-copy limit leaves plain English", listOf(pl, plEng, plDotEng), tried)
        assertEquals(GetPlayRun.Outcome.Fail("All 3 copies’ names are already in use: files with those names are already in the downloads folder. Only an administrator can add them.", retry = false), out)
        val prepared = ArrayList<String>()
        var o: GetPlayRun.Outcome? = null
        runTest { o = GetPlayRun(Refusing(prepared), null, isAdmin = false) {}.run(Availability(), prepared = home(polishHome)) }
        assertEquals("a prepared (in-memory) answer is tried in the same order", listOf(pl, plEng, plDotEng), prepared)
        assertTrue(o is GetPlayRun.Outcome.Fail)
    }

    @Test fun aPressOnlyManualCopiesSaysChooseOneInTheWebApp() {
        // releases.group's answer when the only copies are a dub, KORSUB and hard subs: nothing recommended, all manual_only.
        val onlyManual = decode(answer(false, Listed(plHc, 0, "$dub · $burned"), Listed(hc, 1, burned), Listed(korsub, 2, burned), Listed(pl, 3, dub)))
        val button = GetPlay.button(Availability(), onlyManual, null)
        assertFalse(button.enabled)
        val nas = FakeNas(rights = true)
        nas.releases = onlyManual
        val out = press(nas)
        assertEquals("the press says what the disabled button says", GetPlayRun.Outcome.Fail(button.hint!!, retry = false), out)
        assertTrue("the web app's chooser, not a source outage", button.hint!!.contains("Choose a version in the web app"))
        assertTrue("nothing added", nas.adds.isEmpty())
        // A Polish household's answer for the same copies recommends its dub: that one is pressed.
        nas.releases = decode(answer(true, Listed(pl, 0), Listed(plHc, 1, "$dub · $burned"), Listed(hc, 2, burned), Listed(korsub, 3, burned)))
        nas.rows = { h, _ -> row(ready = true, fraction = 0.3, speed = 1, hash = h) }
        press(nas)
        assertEquals(listOf(pl), nas.adds)
    }

    @Test fun aRealEmptyOrBrokenLookupStillSaysSo() {
        val nas = FakeNas(rights = true)
        nas.releases = decode("""{"choices":[],"packs":[],"errors":[],"sources":1,"complete":true}""")
        assertEquals(GetPlayRun.Outcome.Fail("None of your sources can supply this one right now. Try again later.", retry = false), press(nas))
        nas.releases = decode("""{"choices":[],"packs":[],"errors":[{"provider":"Public"}],"sources":2,"complete":true}""")
        assertEquals(GetPlayRun.Outcome.Fail("Some of your sources aren’t answering, and the others don’t have this one.", retry = true), press(nas))
        assertTrue(nas.adds.isEmpty())
    }

    @Test fun listedCopiesAreEvidenceBeforeAZeroSourceCount() {
        // A real search can answer from the local index before source discovery finishes: complete, no errors,
        // sources 0, and three ranked manual_only copies. The listed copies win: the web app's chooser, nothing added.
        val early = decode(answer(false, Listed(plHc, 0, "$dub · $burned"), Listed(hc, 1, burned), Listed(korsub, 2, burned), sources = 0))
        assertEquals("the button", GetPlay.Offer("Not available right now", GetPlay.CHOOSE_IN_WEB, enabled = false),
            GetPlay.button(Availability(), early, null))
        val nas = FakeNas(rights = true)
        nas.releases = early
        assertEquals("the press", GetPlayRun.Outcome.Fail(GetPlay.CHOOSE_IN_WEB, retry = false), press(nas))
        assertTrue("nothing added", nas.adds.isEmpty())
        // Control: a truly empty answer with no sources still says none are connected, on the button and the press.
        val empty = decode("""{"choices":[],"packs":[],"errors":[],"sources":0,"complete":true}""")
        assertEquals(GetPlay.Offer("Not available right now", "No sources are connected yet.", enabled = false), GetPlay.button(Availability(), empty, null))
        nas.releases = empty
        assertEquals(GetPlayRun.Outcome.Fail("No sources are connected yet.", retry = false), press(nas))
        assertTrue(nas.adds.isEmpty())
        // Control: an eligible listed copy with sources 0 is still offered and pressed, in the server's order.
        val playable = decode(answer(true, Listed(en, 0), Listed(hc, 1, burned), sources = 0))
        assertEquals("Get & play", GetPlay.button(Availability(), playable, null).label)
        nas.releases = playable
        nas.rows = { h, _ -> row(ready = true, fraction = 0.3, speed = 1, hash = h) }
        press(nas)
        assertEquals(listOf(en), nas.adds)
    }
}
