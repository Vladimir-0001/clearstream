package com.clearstream.android.tv

import com.clearstream.android.api.TvPerson
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Day 22 review fixes (docs/PLAY-NOW.md "Day 22: Who's watching? on Android TV and Roku", "Review fixes"): the start
 * and the waking key (Who.start, offlineUser, due, offer, key, carriesOn), run as AppModel and MainActivity run them.
 * Review A1: a TV that opened before the NAS answered, then left 30 minutes, ate every key, Back included.
 */
class Day22ReviewWhoTest {
    private val t0 = 1_800_000_000_000L
    private val min = 60_000L

    /** AppModel.tvStart, whoDue, askWho/askWhoNow, pickPerson and touch, and MainActivity.dispatchKeyEvent's choice. */
    private class Tv(var kept: Who.Kept?, val saved: String, val hasPassword: Boolean) {
        val memory = WhoMemory({ kept }, { kept = it })
        var signedIn = false
        var current: String? = null
        var shown: Who.Tiles? = null
        var signInForm = false

        fun start(reached: Boolean, user: String?, now: Long) {
            when (Who.start(reached, user, memory.kept(), hasPassword, now)) {
                Who.Start.HOME -> {
                    current = if (reached) user else Who.offlineUser(saved, memory.kept())
                    if (reached) memory.chose(user, now)
                    signedIn = true
                }
                Who.Start.SIGN_IN -> signInForm = true
                Who.Start.ASK -> { current = user; ask(if (reached) emptyList() else null, now) }
            }
        }

        /** askWhoNow: nobody to offer is use. */
        fun ask(listed: List<TvPerson>?, now: Long) {
            val t = Who.offer(listed, current, saved, signedIn, memory.kept()?.user)
            if (t == null) memory.chose(current ?: saved.ifEmpty { null }, now) else shown = t
        }

        /** True when the key reaches the app (false: eaten as the wake). */
        fun key(listed: List<TvPerson>?, now: Long): Boolean =
            when (Who.key(Who.due(signedIn, shown != null, inPlayer = false, memory.kept(), now), shown != null)) {
                Who.Key.WAKE -> { ask(listed, now); false }
                Who.Key.USE -> { memory.touch(current, now); true }
                Who.Key.ASKING -> true
            }

        fun pick(i: Int, now: Long) {
            val tile = shown!!.tiles[i]
            assertTrue("carries on as the account signed in now, no switch", Who.carriesOn(tile, current))
            memory.chose(tile.name, now)
            shown = null
        }
    }

    @Test fun anOfflineStartThenAKeyAfterThirtyMinutes() {
        // Ana chose this TV 40 minutes ago; it opens before Tailscale is up (the session ask fails).
        val tv = Tv(Who.Kept("ana", t0 - 40 * min), saved = "ana", hasPassword = false)
        tv.start(reached = false, user = null, now = t0)
        assertTrue(tv.signedIn)
        assertEquals("Home as the person saved here, not as nobody", "ana", tv.current)
        // The first key: the wake, eaten; Who's watching? has Ana's tile (no list: the NAS still doesn't answer).
        assertFalse(tv.key(listed = null, now = t0 + min))
        assertNotNull(tv.shown)
        assertEquals(listOf(Who.Tile(null, "ana", true)), tv.shown!!.tiles)
        // OK on it carries on as Ana; the next key is hers.
        tv.pick(0, t0 + min + 2_000)
        assertTrue(tv.key(listed = null, now = t0 + min + 4_000))
        assertTrue(tv.key(listed = null, now = t0 + min + 6_000))
    }

    @Test fun theClientNotKnowingTheNameStillOffersTheSavedOne() {
        // The reviewer's path: the client's name empty (before the fix the offline start left it so).
        assertEquals(listOf(Who.Tile(null, "ana", true)), Who.offer(null, null, "ana", signedIn = true, last = "ana")!!.tiles)
        assertEquals("ana", Who.offlineUser("", Who.Kept("ana", t0)))
        assertEquals("sam", Who.offlineUser("sam", Who.Kept("ana", t0)))
        assertNull(Who.offlineUser("", null))
    }

    @Test fun aPasswordOnlyTv() {
        // A password sign-in: the server lists nobody for this TV (people: []), so the tile is the account itself.
        val online = Tv(Who.Kept("sbx-member", t0 - 40 * min), saved = "sbx-member", hasPassword = true)
        online.start(reached = true, user = "sbx-member", now = t0)
        assertEquals("left 40 minutes: it asks", listOf(Who.Tile(null, "sbx-member", true)), online.shown!!.tiles)
        online.signedIn = true
        online.pick(0, t0 + 3_000)
        assertTrue(online.key(listed = emptyList(), now = t0 + 5_000))

        // The same TV opened offline, then 30 minutes on: its tile, then its keys.
        val offline = Tv(Who.Kept("sbx-member", t0 - 40 * min), saved = "sbx-member", hasPassword = true)
        offline.start(reached = false, user = null, now = t0)
        assertFalse(offline.key(listed = null, now = t0 + min))
        offline.pick(0, t0 + min + 1_000)
        assertTrue(offline.key(listed = null, now = t0 + min + 2_000))
    }

    @Test fun nobodyToOfferIsUseSoTheNextKeyIsTheirs() {
        // Nobody listed, nobody named (settings lost the name): the ask offers nothing. Before: nobody chosen, whoDue
        // stayed true and every key (Back too) was eaten as another wake.
        val tv = Tv(Who.Kept("dad", t0 - 40 * min), saved = "", hasPassword = true)
        tv.signedIn = true
        assertNull(Who.offer(emptyList(), null, "", signedIn = true, last = "dad"))
        assertFalse("the first key is the wake", tv.key(listed = emptyList(), now = t0))
        assertNull(tv.shown)
        for (i in 1..5) assertTrue("key $i reaches the app", tv.key(listed = emptyList(), now = t0 + i * 1_000L))
    }

    @Test fun browsingTheTilesIsNotTheLastPersonsUse() {
        // Review A3: every key on Who's watching? refreshed the previous person's last use.
        val tv = Tv(Who.Kept("ana", t0 - 40 * min), saved = "ana", hasPassword = false)
        tv.start(reached = false, user = null, now = t0)
        tv.key(listed = null, now = t0)
        val before = tv.kept
        for (i in 1..10) assertTrue(tv.key(listed = null, now = t0 + i * 20_000L)) // arrows along the tiles
        assertEquals("not touched", before, tv.kept)
        assertEquals(Who.Key.ASKING, Who.key(due = false, shown = true))
        assertEquals(Who.Key.USE, Who.key(due = false, shown = false))
        assertEquals(Who.Key.WAKE, Who.key(due = true, shown = false))
    }

    @Test fun theStartsRules() {
        val kept = Who.Kept("ana", t0)
        assertEquals(Who.Start.HOME, Who.start(true, "ana", kept, false, t0 + 5 * min))
        assertEquals(Who.Start.ASK, Who.start(true, "ana", kept, false, t0 + 31 * min))
        assertEquals("another account signed in", Who.Start.ASK, Who.start(true, "sam", kept, false, t0 + 5 * min))
        assertEquals(Who.Start.HOME, Who.start(false, null, kept, false, t0 + 31 * min))
        assertEquals(Who.Start.HOME, Who.start(false, null, null, true, t0))
        assertEquals("unreached, nothing saved", Who.Start.SIGN_IN, Who.start(false, null, null, false, t0))
        assertFalse("not in the player", Who.due(true, false, inPlayer = true, kept, t0 + 60 * min))
        assertFalse("nobody chosen", Who.due(true, false, false, null, t0 + 60 * min))
        assertFalse("not signed in", Who.due(false, false, false, kept, t0 + 60 * min))
    }

    @Test fun anEndedSessionsSavedNameIsNotOffered() {
        // sessionEnded / tvSignOut ask with saved = false: the person whose session just ended is not a tile.
        val listed = listOf(TvPerson(4, "ana", false))
        assertEquals(listOf(Who.Tile(4, "ana", false)), Who.offer(listed, null, "sam", signedIn = false, last = "sam")!!.tiles)
        assertNull(Who.offer(emptyList(), null, "sam", signedIn = false, last = "sam"))
        assertFalse("a listed person is the server's switch", Who.carriesOn(Who.Tile(4, "ana", false), "sam"))
        assertTrue(Who.carriesOn(Who.Tile(9, "sam", true), "sam"))
    }
}
