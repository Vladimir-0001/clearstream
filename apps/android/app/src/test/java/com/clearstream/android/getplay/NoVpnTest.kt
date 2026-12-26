package com.clearstream.android.getplay

import com.clearstream.android.api.ApiClient
import com.clearstream.android.api.Availability
import com.clearstream.android.api.Display
import com.clearstream.android.api.InventoryEpisode
import com.clearstream.android.api.MemoryCookieStore
import com.clearstream.android.api.NextUp
import com.clearstream.android.player.statusNext
import com.clearstream.android.ui.HomeTab
import com.clearstream.android.ui.TitleMain
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * docs/NEWCOMER-TEST.md, finding 3: where no VPN was ever set up the server refuses every Get & play, so the app offers
 * none and says why in the server's words. An answer without `no_vpn` (a VPN, or an older server) reads as before.
 */
class NoVpnTest {
    private val json = ApiClient("https://nas", MemoryCookieStore()).json
    private val off = "Downloads are off until a VPN is set up."
    private fun shown(more: String = "") = json.decodeFromString<Display>(
        """{"title":"VIP","next_status":{"season":2,"episode":4,"title":"Four","state":"missing","media_id":null$more}}""")

    @Test fun aTitlePageOffersNoGetAndPlay() {
        val none = json.decodeFromString<Availability>("""{"no_vpn":{"words":"Ask whoever runs this server","admin":false,"free":true}}""")
        val b = GetPlay.button(none, null, null)
        assertEquals("Not in your library", b.label)
        assertEquals("Ask whoever runs this server", b.hint)
        assertFalse(b.enabled)
        val usual = GetPlay.button(json.decodeFromString<Availability>("{}"), null, null)
        assertTrue(usual.label, usual.label.contains("Get & play"))
        assertTrue(usual.enabled)
    }

    @Test fun theEndOfAnEpisodeSaysWhy() {
        assertEquals("S2 E4 isn't in your library yet. $off", statusNext(shown(""","no_vpn":"$off""""), 23)!!.words)
        assertTrue(statusNext(shown(), 23)!!.words!!.endsWith("Get it with Get & play in Static on the web."))
        assertNull(shown().nextStatus!!.noVpn)
    }

    @Test fun homeAndTheTitlePageSayWhy() {
        val up = json.decodeFromString<NextUp>("""{"season":2,"episode":4,"state":"missing","no_vpn":"$off"}""")
        assertEquals(off, HomeTab.nextUpNote(up))
        assertEquals("Get it with Get & play in Static on the web.", HomeTab.nextUpNote(up.copy(noVpn = null)))
        val ep = InventoryEpisode(season = 2, episode = 4)
        assertEquals("S2 E4 isn't in your library yet. $off", TitleMain.waitingWords(ep, "missing", noVpn = off))
        assertEquals("S2 E4 isn't in your library yet. Get it with Get & play in Static on the web.", TitleMain.waitingWords(ep, "missing"))
    }
}
