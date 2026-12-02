package com.clearstream.android.player

import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.Player
import androidx.media3.common.Timeline
import androidx.media3.common.util.Util
import androidx.media3.exoplayer.hls.HlsMediaSource
import androidx.media3.exoplayer.hls.playlist.HlsMediaPlaylist
import androidx.media3.exoplayer.hls.playlist.HlsMultivariantPlaylist
import androidx.media3.exoplayer.hls.playlist.HlsPlaylistParser
import androidx.media3.exoplayer.hls.playlist.HlsPlaylistTracker
import com.clearstream.android.api.ApiClient
import com.clearstream.android.api.Downloading
import com.clearstream.android.api.MemoryCookieStore
import com.clearstream.android.api.ServerClock
import kotlinx.coroutines.runBlocking
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.BufferedReader
import java.io.StringReader
import java.lang.reflect.Proxy
import java.text.SimpleDateFormat
import java.util.ArrayDeque
import java.util.Date
import java.util.Locale
import java.util.Queue
import java.util.TimeZone

/** Day 11 Android event loads (docs/PLAY-NOW.md "Day 11: Android event loads"): D11-6, D11-7b, D11-8, D11-9. */
class Day11EventTest {
    private val wall = ServerClock.wallMs
    private val elapsed = ServerClock.elapsedMs

    @After fun restoreClocks() {
        ServerClock.wallMs = wall
        ServerClock.elapsedMs = elapsed
    }

    // ----- D11-6: an event load starts where it was asked

    /** The server's event playlist (`-hls_playlist_type event`, 2 s fragments), [count] fragments in, no ENDLIST yet. */
    private fun eventPlaylist(count: Int) = buildString {
        append("#EXTM3U\n#EXT-X-VERSION:7\n#EXT-X-TARGETDURATION:2\n#EXT-X-MEDIA-SEQUENCE:0\n#EXT-X-PLAYLIST-TYPE:EVENT\n")
        append("#EXT-X-INDEPENDENT-SEGMENTS\n#EXT-X-MAP:URI=\"init.mp4\"\n")
        repeat(count) { append("#EXTINF:2.000000,\nseg_%05d.m4s\n".format(it)) }
    }

    /** media3 1.5.1's own parser (its public parse() needs an android.net.Uri, which the JVM's stub can't make). */
    private fun parse(text: String): HlsMediaPlaylist {
        val lines = Class.forName("androidx.media3.exoplayer.hls.playlist.HlsPlaylistParser\$LineIterator")
        val iterator = lines.getDeclaredConstructor(Queue::class.java, BufferedReader::class.java)
            .apply { isAccessible = true }
            .newInstance(ArrayDeque<String>(), BufferedReader(StringReader(text)))
        val method = HlsPlaylistParser::class.java.getDeclaredMethod("parseMediaPlaylist", HlsMultivariantPlaylist::class.java,
            HlsMediaPlaylist::class.java, lines, String::class.java).apply { isAccessible = true }
        return method.invoke(null, HlsMultivariantPlaylist.EMPTY, null, iterator, "http://nas/api/media/hls/s/") as HlsMediaPlaylist
    }

    /**
     * Where ExoPlayer starts a live window by default: media3 1.5.1's own `HlsMediaSource.createTimelineForLive` (run on
     * a bare instance: it reads only the live configuration, the media item and the tracker's initial start time).
     */
    private fun defaultStartSec(playlist: HlsMediaPlaylist): Double {
        val unsafe = Class.forName("sun.misc.Unsafe").getDeclaredField("theUnsafe").apply { isAccessible = true }.get(null)
        val source = unsafe.javaClass.getMethod("allocateInstance", Class::class.java).invoke(unsafe, HlsMediaSource::class.java) as HlsMediaSource
        fun set(name: String, value: Any?) = HlsMediaSource::class.java.getDeclaredField(name).apply { isAccessible = true }.set(source, value)
        set("mediaItem", MediaItem.EMPTY)
        set("liveConfiguration", MediaItem.LiveConfiguration.UNSET)
        set("playlistTracker", Proxy.newProxyInstance(javaClass.classLoader, arrayOf(HlsPlaylistTracker::class.java)) { _, m, _ ->
            if (m.name == "getInitialStartTimeUs") playlist.startTimeUs else null
        })
        val live = HlsMediaSource::class.java.declaredMethods.first { it.name == "createTimelineForLive" }.apply { isAccessible = true }
        val timeline = live.invoke(source, playlist, C.TIME_UNSET, C.TIME_UNSET, null) as Timeline
        return timeline.getWindow(0, Timeline.Window()).defaultPositionUs / 1e6
    }

    @Test fun anEventLoadStartsWhereItWasAskedNotNearItsNewestFragment() {
        // A resume at 3:20 of a file still downloading: the session starts at 200, so the player's start in it is 0,
        // which ExoPlayer's MaskingMediaSource reads as "the default position". The copy is 70 s ahead by then.
        val text = eventPlaylist(35)
        val raw = parse(text)
        assertFalse("no ENDLIST: ExoPlayer plays it as live", raw.hasEndTag)
        assertEquals("as the server sends it: 6 s from the newest fragment (the picture at 4:24, the first save 264)",
            64.0, defaultStartSec(raw), 1e-6)
        assertEquals("with the start line: the asked point", 0.0, defaultStartSec(parse(EventStart.rewrite(text, 0.0))), 1e-6)
        val within = parse(EventStart.rewrite(text, 3.25))
        assertTrue("PRECISE=YES: not the fragment's start", within.preciseStart)
        assertEquals("a session that began 3.25 s before the point", 3.25, defaultStartSec(within), 1e-6)
        // The playlist grows (as the player reads it again): the start stays put.
        assertEquals(3.25, defaultStartSec(parse(EventStart.rewrite(eventPlaylist(90), 3.25))), 1e-6)
    }

    @Test fun theStartLineGoesOnlyIntoAMediaPlaylistThatHasNone() {
        assertEquals("#EXTM3U\n#EXT-X-START:TIME-OFFSET=12.500,PRECISE=YES\n#EXT-X-TARGETDURATION:2\n",
            EventStart.rewrite("#EXTM3U\n#EXT-X-TARGETDURATION:2\n", 12.5))
        val multivariant = "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nindex.m3u8\n"
        assertEquals(multivariant, EventStart.rewrite(multivariant, 5.0))
        val own = "#EXTM3U\n#EXT-X-START:TIME-OFFSET=1\n"
        assertEquals(own, EventStart.rewrite(own, 5.0))
        assertEquals("an error page", "Service Unavailable", EventStart.rewrite("Service Unavailable", 5.0))
    }

    // ----- D11-7b: the notification's Play at the end replays from 0:00

    /** A player at its end that records what media3's session does to it. */
    private fun endedPlayer(calls: MutableList<String>): Player = Proxy.newProxyInstance(javaClass.classLoader, arrayOf(Player::class.java)) { _, m, _ ->
        when (m.name) {
            "getPlaybackState" -> Player.STATE_ENDED
            "isCommandAvailable" -> true
            "getPlayWhenReady" -> true
            else -> { calls += m.name; if (m.returnType == java.lang.Boolean.TYPE) false else null }
        }
    } as Player

    @Test fun theSessionsPlayAtTheEndReplaysInsteadOfSeekingToTheLiveDefault() {
        // media3's own Play button rule (Util.handlePlayButtonAction, what MediaSession runs for the notification, the
        // lock screen and a headset).
        val before = mutableListOf<String>()
        Util.handlePlayButtonAction(endedPlayer(before))
        assertEquals("day 11: the live window's default position (6 s into a 12 s window), then play",
            listOf("seekToDefaultPosition", "play"), before)

        val after = mutableListOf<String>()
        var replays = 0
        Util.handlePlayButtonAction(SessionPlayer(endedPlayer(after)) { replays++; true })
        assertEquals("the replay is asked for, in the ended state", 1, replays)
        assertEquals("no seek to the default position; play() plays the replay", listOf("play"), after)

        val early = mutableListOf<String>()
        Util.handlePlayButtonAction(SessionPlayer(endedPlayer(early)) { false })
        assertEquals("not a real end of this load: the session's own way, as before", listOf("seekToDefaultPosition", "play"), early)
    }

    // ----- D11-8: the download edge

    @Test fun atTheDownloadEdgeItPausesWithTheTvAppsWordsInsteadOfReconnecting() {
        val edge = 266.0 // the evidence: the playlist stuck at 265.92 of a 4:30 episode, new sessions there got 503
        assertEquals("a resume past the edge starts 10 s short of it, not where nothing can come", 256.0, EventEdge.startAt(265.92, edge), 0.0)
        assertEquals("well short of it: where asked", 200.0, EventEdge.startAt(200.0, edge), 0.0)
        assertEquals("no edge (downloaded, or not said): where asked", 265.92, EventEdge.startAt(265.92, null), 0.0)
        assertTrue("the stuck playlist's error at 265.92 is the edge: no Reconnecting…, no new session", EventEdge.errorIsEdge(265.92, edge))
        assertTrue("so is the new session's 503 at its start, 10 s short", EventEdge.errorIsEdge(256.0, edge))
        assertFalse("an error well short of it is a lost connection, as before", EventEdge.errorIsEdge(200.0, edge))
        assertFalse(EventEdge.errorIsEdge(265.92, null))
        assertTrue("playing: pause 2 s short of it", EventEdge.reached(264.0, edge))
        assertFalse(EventEdge.reached(263.9, edge))
        assertTrue("ask how far it has got 15 s short", EventEdge.askDue(251.0, edge))
        assertFalse(EventEdge.askDue(250.0, edge))
        assertEquals("Still downloading. You can watch up to 4:26.", EventEdge.words(edge))
    }

    @Test fun playAtTheEdgeGoesOnOnlyOnceTheDownloadHasMoved() {
        // Day 11 started a new session every ~37 s by itself. Now only Play does, and only once there is more to play.
        assertFalse("still 266: stay, say it again", EventEdge.canGoOn(264.0, EventEdge.next(266.0, Downloading(0.98, 266.0))))
        assertFalse("4 s more isn't enough to start a session", EventEdge.canGoOn(264.0, EventEdge.next(266.0, Downloading(0.99, 270.0))))
        assertTrue("10 s past here", EventEdge.canGoOn(264.0, EventEdge.next(266.0, Downloading(0.99, 274.5))))
        assertNull("downloaded: no edge any more", EventEdge.next(266.0, null))
        assertTrue(EventEdge.canGoOn(264.0, null))
        assertEquals("an answer with no figure keeps the edge heard last", 266.0, EventEdge.next(266.0, Downloading(0.98, null))!!, 0.0)
    }

    @Test fun aReloadsFirstPictureEndsItsReconnectingWords() {
        // Only the first start's frame cleared the note: after a reconnect "Reconnecting…" stayed, after the end too.
        assertTrue("a reload's picture, the film going on", EventEdge.noteOver(playWhenReady = true, renewing = false, atEdge = false))
        assertFalse("a paused reload's \"Ready. Paused at …\" stays", EventEdge.noteOver(playWhenReady = false, renewing = false, atEdge = false))
        assertFalse("the greedy feed's session still being renewed", EventEdge.noteOver(playWhenReady = true, renewing = true, atEdge = false))
        assertFalse("the edge's words stay", EventEdge.noteOver(playWhenReady = true, renewing = false, atEdge = true))
    }

    // ----- D11-9: the clock offset follows a change of the phone's clock

    private fun httpDate(ms: Long) = SimpleDateFormat("EEE, dd MMM yyyy HH:mm:ss 'GMT'", Locale.US)
        .apply { timeZone = TimeZone.getTimeZone("UTC") }.format(Date(ms))

    @Test fun aChangeOfThePhonesClockDoesntStaleTheServersClock() = runBlocking {
        var wallMs = System.currentTimeMillis()
        var elapsedMs = 5_000_000L
        ServerClock.wallMs = { wallMs }
        ServerClock.elapsedMs = { elapsedMs }
        val server = MockWebServer().apply { start() }
        try {
            val api = ApiClient(server.url("/").toString(), MemoryCookieStore())
            val serverAtLearn = wallMs / 1000.0 + 600 // the server's clock is 10 minutes ahead of this phone's
            server.enqueue(MockResponse().setHeader("Content-Type", "application/json").setHeader("Date", httpDate((serverAtLearn * 1000).toLong()))
                .setBody("""{"authenticated":true,"setup_required":false,"username":"viewer","csrf_token":"c","admin":false}"""))
            api.session()
            assertEquals(600.0, api.dateOffset!!, 1.0)
            // A second later the phone's clock is moved 754.8 s ahead (by hand, a time zone, a network time fix).
            elapsedMs += 1_000
            wallMs += 1_000 + 754_800
            val point = Point(1500.0, 3600.0, wallMs / 1000.0) // a save seen now, on the moved clock
            val stamp = Saves.observedAt(point, api.dateOffset, wallMs / 1000.0)!!
            assertEquals("stamped at the server's now (day 11: 754.8 s ahead, as device QA saw)", serverAtLearn + 1, stamp, 1.0)

            // The `server_time` offset (PlaybackController.learnClock) keeps the same anchor.
            val learnt = ServerClock.Anchor.of(600.0)
            wallMs -= 3_600_000 // moved an hour back
            elapsedMs += 2_000
            assertEquals(600.0 + 3600 + 2, learnt.offset(), 1e-6)
        } finally {
            server.shutdown()
        }
    }
}
