package com.clearstream.android.getplay

import com.clearstream.android.api.ApiException
import com.clearstream.android.api.Availability
import com.clearstream.android.api.Choice
import com.clearstream.android.api.Confidence
import com.clearstream.android.api.DownloadRow
import com.clearstream.android.api.DownloadStream
import com.clearstream.android.api.Level
import com.clearstream.android.api.MediaItem
import com.clearstream.android.api.Release
import com.clearstream.android.api.Releases
import com.clearstream.android.api.Submitted
import com.clearstream.android.api.WaitFacts
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Day 23 review (docs/PLAY-NOW.md "Day 23: Get & play on Android", "Review fixes"): S3, a NAS that doesn't answer
 * mid-press gives up nothing on stale facts and counts no copy as tried; N6, the button's line is the web's
 * `downloadState`. Family promise 2: search → Get & play without a false word ("No working copy found" was false).
 */
private fun rel(title: String) = Release(title = title, provider = "local", torrentUrl = "https://x/$title.torrent", sizeBytes = 1_000,
    memberLabel = "Full HD 1080p", availability = Level("fast"), compat = Level("browser"),
    quality = com.clearstream.android.api.Quality(1080), confidence = Confidence(false))

class Day23ReviewTest {
    private val film = MediaItem(id = 77, title = "Film", kind = "video", size = 100L * 1024 * 1024)

    /** The NAS doesn't answer anything (status 0, as ApiClient throws for an IOException) while the clock is in [down]. */
    private class DroppingNas(val down: LongRange) : GetPlayRun.Port {
        var clock = 0L
        val adds = ArrayList<String>()
        val calls = ArrayList<String>()
        val hashes = ArrayList<String>()
        var asks = 0
        /** What availability says of a started copy once the NAS is back ([back]) or before the drop. */
        var row: (hash: String, back: Boolean) -> DownloadRow = { h, _ -> DownloadRow(h, phase = "preparing", wait = WaitFacts("metadata", true)) }
        private fun away() { if (clock in down) throw ApiException(0, "Can't reach your Clearstream server (timeout)") }
        override fun now() = clock
        override suspend fun sleep(ms: Long) { clock += ms }
        override suspend fun releases(wait: Double) = Releases(choices = listOf(
            Choice(rel("copy1"), recommended = true, alternates = listOf(rel("copy2"), rel("copy3")))), sources = 1)
        override suspend fun availability(tracked: Set<String>, wait: Double, since: String?): Availability {
            clock += 100
            asks++
            away()
            return Availability(downloads = hashes.map { row(it, clock > down.last) }, version = "v$asks")
        }
        override suspend fun add(r: Release): Submitted {
            away()
            adds += r.title
            val h = r.title.last().toString().repeat(40)
            hashes += h
            return Submitted(h, r.title)
        }
        override suspend fun call(hash: String, what: String) { calls += "$what ${hash.take(1)}"; away() }
        override suspend fun rights(offer: String?) = true
        override fun rightsRemembered() = true
    }

    private fun press(nas: GetPlayRun.Port, said: MutableList<GetPlay.Step>): GetPlayRun.Outcome {
        var out: GetPlayRun.Outcome? = null
        runTest { out = GetPlayRun(nas, null, isAdmin = false) { said += it }.run(Availability()) }
        return out!!
    }

    @Test fun aDropOfAMinuteDuringASlowWaitGivesUpNothing() {
        // Copy 1 is getting its details; the NAS goes quiet for 60 s at 1 s and comes back with its opening in.
        val nas = DroppingNas(1_000L..61_000L)
        nas.row = { h, back -> if (back) DownloadRow(h, phase = "downloading", dlspeed = 4L shl 20, progress = 0.2, stream = DownloadStream(film, ready = true, fraction = 0.2))
            else DownloadRow(h, phase = "preparing", wait = WaitFacts("metadata", true)) }
        val said = ArrayList<GetPlay.Step>()
        val out = press(nas, said)
        // Was "No working copy found. …": copy 1 let go at 45 s (its cancel failing silently, so it kept downloading on
        // the NAS) and copies 2 and 3 "tried" by adds that never reached the NAS, all within about a second.
        assertEquals(GetPlayRun.Outcome.Play(film, download = true), out)
        assertEquals(listOf("copy1"), nas.adds)
        assertTrue("nothing cancelled or kept on stale facts: ${nas.calls}", nas.calls.none { it.startsWith("cancel") || it.startsWith("keep") })
        assertTrue("the wait says whose silence it is", said.any { it.step == GetPlay.NAS_AWAY })
        assertTrue("asked about once a second while away, not in a busy loop: ${nas.asks}", nas.asks in 40..80)
    }

    @Test fun theDropDoesNotCountAsACopysWait() {
        // Back after the drop, copy 1 is still getting its details. Its 45 s (PLAY_SWAP_AFTER) count from before the
        // drop, without the drop, so it is not swapped at the first answer back.
        val nas = DroppingNas(1_000L..61_000L)
        var backAsks = 0
        nas.row = { h, back ->
            if (back && ++backAsks > 3) DownloadRow(h, phase = "downloading", dlspeed = 4L shl 20, stream = DownloadStream(film, ready = true, fraction = 0.2))
            else DownloadRow(h, phase = "preparing", wait = WaitFacts("metadata", true)) }
        assertEquals(GetPlayRun.Outcome.Play(film, download = true), press(nas, ArrayList()))
        assertEquals(listOf("copy1"), nas.adds)
    }

    @Test fun anAddTheNasDidNotAnswerIsNotATriedCopy() {
        // The NAS is away for the first 5 s of the press: the add is asked again after a pause, never copy 2 and 3.
        val nas = DroppingNas(0L..5_000L)
        nas.row = { h, _ -> DownloadRow(h, phase = "downloading", dlspeed = 4L shl 20, stream = DownloadStream(film, ready = true, fraction = 0.2)) }
        val said = ArrayList<GetPlay.Step>()
        // Was "Your sources couldn’t hand over any of the 3 copies just now. Try again in a moment."
        assertEquals(GetPlayRun.Outcome.Play(film, download = true), press(nas, said))
        assertEquals(listOf("copy1"), nas.adds)
        assertTrue(said.any { it.step == GetPlay.NAS_AWAY })
    }

    @Test fun theButtonsLineIsTheWebsDownloadState() {
        fun row(phase: String, speed: Long = 0, label: String? = null) = DownloadRow("a".repeat(40), phase = phase, label = label, dlspeed = speed, progress = 0.3)
        // Was "Downloading · 30% · nothing arriving right now" (day 22) beside the Downloads row's "Waiting for sources".
        assertEquals("Waiting for sources · 30%", GetPlay.downloadingWords(row("downloading")))
        assertEquals("Waiting for sources · 30%", GetPlay.downloadingWords(row("stalled")))
        assertEquals("Downloading · 30%", GetPlay.downloadingWords(row("downloading", speed = 1)))
        assertEquals("Paused · 30%", GetPlay.downloadingWords(row("paused")))
        assertEquals("Getting file details", GetPlay.downloadingWords(row("preparing")))
        assertEquals("Waiting its turn · 30%", GetPlay.downloadingWords(row("queued", label = "Waiting to start")))
        assertEquals("Checking files · 30%", GetPlay.downloadingWords(row("queued", label = "Checking files")))
        assertEquals("files moving into place", "Adding to your library", GetPlay.downloadingWords(row("finishing", label = "Moving files")))
    }
}
