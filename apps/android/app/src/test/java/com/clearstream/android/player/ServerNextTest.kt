package com.clearstream.android.player

import com.clearstream.android.api.ApiClient
import com.clearstream.android.api.DisplayNext
import com.clearstream.android.api.MemoryCookieStore
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** Day 8 (docs/PLAY-NOW.md "Day 8: apps"): the next episode from the server's /display `next`. */
class ServerNextTest {
    private val json = ApiClient("https://nas", MemoryCookieStore()).json

    @Test fun theServersNextIsTheNextCardsEpisode() {
        val d = json.decodeFromString(com.clearstream.android.api.Display.serializer(),
            """{"title":"Larkspur","subtitle":"S1 · E2","kind":"series","title_id":"tt8100002","season":1,"episode":2,
               "next":{"media_id":13,"season":1,"episode":4,"last":4,"title":"Larkspur","subtitle":"S1 · E4 · Part Four"}}""")
        assertEquals(NextUp(1, 4, "Part Four", 13), serverNext(d.next, 12))
        assertEquals(NextUp(2, 1, "", 20), serverNext(DisplayNext(20, 2, 1, 1, "Larkspur", "S2 · E1"), 12))
        assertEquals("a name with the separator in it", NextUp(1, 3, "Part 1 · Part 2", 9),
            serverNext(DisplayNext(9, 1, 3, 3, "X", "S1 · E3 · Part 1 · Part 2"), 12))
    }

    @Test fun noneAnOlderServerItselfOrASpecialIsNoNext() {
        val older = json.decodeFromString(com.clearstream.android.api.Display.serializer(), """{"title":"Larkspur","subtitle":"S1 · E2"}""")
        assertNull(serverNext(older.next, 12))
        val none = json.decodeFromString(com.clearstream.android.api.Display.serializer(), """{"title":"Larkspur","next":null}""")
        assertNull(serverNext(none.next, 12))
        assertNull(serverNext(DisplayNext(12, 1, 3), 12))
        assertNull(serverNext(DisplayNext(14, 0, 1), 12))
    }

    @Test fun theServersNoneHidesTheAppsOwnGuess() {
        // Day 9 (docs/PLAY-NOW.md "Day 9: apps"): `next: null` is the server's rule (none on the NAS, or the next one
        // still downloading), so the catalog path offers nothing. No `next` key (an older server), or no answer: the
        // catalog's episode list, as before.
        val decode = { text: String -> json.decodeFromString(com.clearstream.android.api.Display.serializer(), text) }
        val none = decode("""{"title":"Larkspur","kind":"series","next":null}""")
        val older = decode("""{"title":"Larkspur","kind":"series"}""")
        val named = decode("""{"title":"Larkspur","next":{"media_id":13,"season":1,"episode":4}}""")
        assertEquals(listOf(true, false, true), listOf(none.nextSaid, older.nextSaid, named.nextSaid))
        assertEquals("none on the NAS: no guess", false, ownNextAllowed(none))
        assertEquals("an older server: the catalog's", true, ownNextAllowed(older))
        assertEquals("no answer: the catalog's", true, ownNextAllowed(null))
        assertNull("an older server's answer names no episode", serverNext(older.next, 12))
    }
}
