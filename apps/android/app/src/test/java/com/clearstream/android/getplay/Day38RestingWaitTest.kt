package com.clearstream.android.getplay

import com.clearstream.android.api.DownloadRow
import com.clearstream.android.api.WaitFacts
import kotlinx.serialization.json.Json
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Test

/**
 * Day 38 P0 (docs/PLAY-NOW.md "Day 38: never a dead end"): Play's wait on a stopped download said "This download is
 * paused" with no reason and no way on. The server starts a resting download again itself; the words say so calmly, and
 * only a download the disk guard holds (`wait.held`) says why it can't move. The words are app.js's.
 */
class Day38RestingWaitTest {
    private val json = Json { ignoreUnknownKeys = true; coerceInputValues = true; explicitNulls = false }
    private fun stopped(held: String? = null) =
        DownloadRow("a".repeat(40), phase = "paused", progress = 0.3, wait = WaitFacts("paused", true, held = held))

    @Test
    fun aRestingDownloadIsBeingStartedAgainNeverADeadPausedScreen() {
        val step = GetPlay.status(stopped(), null)
        assertEquals("This download was resting. Starting it again…", step.step)
        assertFalse(step.detail.contains("paused", ignoreCase = true))
        assertEquals("it wouldn’t start", GetPlay.swapReason(stopped()))
    }

    @Test
    fun aDiskHoldSaysWhyAndThatItIsNotTheViewersDoing() {
        val row = json.decodeFromString<DownloadRow>(
            """{"hash":"${"a".repeat(40)}","phase":"paused","wait":{"stage":"paused","connected":true,"held":"disk"}}""")
        val step = GetPlay.status(row, null)
        assertEquals("The library’s disk is full", step.step)
        assertEquals("not something you did", step.detail)
        assertEquals("the library’s disk is full", GetPlay.swapReason(row))
    }

    @Test
    fun aCopyWithoutTheEpisodeKeepsItsOwnReason() {
        val row = DownloadRow("b".repeat(40), phase = "error", label = "This copy doesn’t include this episode",
            wait = WaitFacts("paused", true, dead = "no_episode"))
        assertEquals("this copy doesn’t include this episode", GetPlay.swapReason(row))
    }
}
