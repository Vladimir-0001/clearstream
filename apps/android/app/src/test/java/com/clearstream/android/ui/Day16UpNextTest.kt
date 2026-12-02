package com.clearstream.android.ui

import com.clearstream.android.api.ContinueItem
import com.clearstream.android.api.Display
import com.clearstream.android.api.MediaItem
import kotlinx.serialization.builtins.ListSerializer
import kotlinx.serialization.json.Json
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/**
 * Day 16, owner P0 (docs/EPISODES.md "Day 16: the next episode in Continue watching"): after S2 E3 was watched to the
 * end, GET /api/playback lists the show's next episode at 0:00 with `up_next`. The card says "Next: S2 E4 · Title" with
 * no time left; an older answer (no `up_next`) and every other card read as before.
 */
class Day16UpNextTest {
    private val json = Json { ignoreUnknownKeys = true; coerceInputValues = true; explicitNulls = false } // ApiClient.json
    private val media = MediaItem(id = 44, title = "Larkspur S02E04.mkv", kind = "video", mime = "video/x-matroska", size = 1,
        mtime = 1.0, relPath = "Larkspur S02E04.mkv", hasPoster = false)

    @Test
    fun `the server's next-episode card parses and says Next with no time left`() {
        val body = """[{"media":{"id":44,"title":"Larkspur S02E04.mkv","kind":"video","mime":"video/x-matroska","size":1,
            "mtime":1,"rel_path":"Larkspur S02E04.mkv","has_poster":false,"browser_playable":false},"position":0,
            "duration":1500,"played_at":500,"display":{"title":"Larkspur","subtitle":"S2 E4 · Naranja","kind":"series"},
            "up_next":{"season":2,"episode":4,"episode_title":"Naranja","state":"ready","progress":1,"released":"",
            "words":"Next: S2 E4 · Naranja","status_words":""}}]"""
        val item = json.decodeFromString(ListSerializer(ContinueItem.serializer()), body).single()
        assertEquals("Next: S2 E4 · Naranja", item.upNext?.words)
        assertEquals("was \"S2 E4 · Naranja · 25:00 left\"", "Next: S2 E4 · Naranja", HomeTab.continueCaption(item))
        val coming = item.copy(upNext = item.upNext!!.copy(state = "downloading", statusWords = "Still downloading: 40% so far"))
        assertEquals("Next: S2 E4 · Naranja · Still downloading: 40% so far", HomeTab.continueCaption(coming))
        // Its own point (left at 5:00 before the episode before was watched again): the time left follows.
        assertEquals("Next: S2 E4 · Naranja · 20:00 left", HomeTab.continueCaption(item.copy(position = 300.0)))
    }

    @Test
    fun `an ordinary card and an older server's answer read as before`() {
        val plain = ContinueItem(media = media, position = 300.0, duration = 1500.0,
            display = Display(title = "Larkspur", subtitle = "S2 · E3 · Wolves", kind = "series"))
        assertNull(plain.upNext)
        assertEquals("S2 E3 · Wolves · 20:00 left", HomeTab.continueCaption(plain))
        val film = plain.copy(display = Display(title = "A Film", subtitle = "2020", kind = "movie"))
        assertEquals("20:00 left", HomeTab.continueCaption(film))
    }
}
