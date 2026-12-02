package com.clearstream.android.ui

import com.clearstream.android.api.LibraryFile
import com.clearstream.android.api.LibraryItem
import com.clearstream.android.api.MediaItem
import com.clearstream.android.player.Point
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Test

/** D9-4 (docs/PLAY-NOW.md "Day 9: Android fixes"): the title page after the player closed. */
class TitleRefreshTest {
    private fun file(id: Long, position: Double = 0.0, playedAt: Double = 0.0, hidden: Boolean = false) =
        LibraryFile(MediaItem(id = id, title = "f$id", relPath = "f$id.mkv", size = 1, mtime = 1.0, kind = "video"),
            position = position, duration = if (position > 0) 3600.0 else 0.0, hidden = hidden, playedAt = playedAt)

    private val shown = LibraryItem(key = "movie:1", kind = "movie", name = "Film", files = listOf(file(7)))
    private val now = 2_000_000.0

    @Test fun theLibrarysNewAnswerShowsResume() {
        val fresh = shown.copy(files = listOf(file(7, 900.0, now - 5)), resume = file(7, 900.0, now - 5))
        assertSame("the server's answer as it is", fresh, TitleRefresh.item(shown, fresh, emptyMap(), 0.0, now))
    }

    @Test fun anUnsentPointShowsOverTheServersWithResume() {
        val item = TitleRefresh.item(shown, null, mapOf(7L to Point(900.0, 3600.0, now - 5)), 0.0, now)
        assertEquals(900.0, item.files[0].position, 0.0)
        assertEquals("the server didn't answer: Resume from this device's point", 7L, item.resume?.media?.id)
        val older = shown.copy(files = listOf(file(7, 1500.0, now - 2)), resume = file(7, 1500.0, now - 2))
        assertEquals("the server's newer point wins", older, TitleRefresh.item(shown, older, mapOf(7L to Point(900.0, 3600.0, now - 5)), 0.0, now))
        val peek = TitleRefresh.item(shown, null, mapOf(7L to Point(60.0, 3600.0, now - 5)), 0.0, now)
        assertNull("a minute in isn't Continue watching (continuing_at)", peek.resume)
        val hidden = shown.copy(files = listOf(file(7, 880.0, now - 50, hidden = true)))
        assertNull("a hidden file moved under 30 s stays hidden", TitleRefresh.item(shown, hidden, mapOf(7L to Point(900.0, 3600.0, now - 5)), 0.0, now).resume)
    }
}
