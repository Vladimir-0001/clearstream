package com.clearstream.android.player

import android.net.Uri
import androidx.annotation.OptIn
import androidx.media3.common.C
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.DataSource
import androidx.media3.datasource.DataSpec
import androidx.media3.datasource.TransferListener
import com.clearstream.android.api.Downloading
import java.io.ByteArrayOutputStream
import java.util.Locale

/**
 * D11-6 (docs/PLAY-NOW.md "Day 11: Android event loads"): an event load (a file still downloading) starts exactly
 * where it was asked to.
 *
 * The server's event playlist (`-hls_playlist_type event`, 2 s fragments) has no `#EXT-X-ENDLIST` until its copy is
 * done, so ExoPlayer plays it as a live stream. A live window's default position is its newest fragment minus three
 * target durations (6 s; `HlsMediaSource.getTargetLiveOffsetUs`). The session starts at the asked point, so the
 * player's own start in it is 0, and ExoPlayer's `MaskingMediaSource` takes a start of 0 for "the default position"
 * and replaces it. The server's copy runs far ahead of the picture, so a resume at 3:20 began at 4:20 (and saved
 * 260 as its first point). With an `#EXT-X-START` line, ExoPlayer's default position is that line's offset instead
 * (`getLiveWindowDefaultStartPositionUs`; `PRECISE=YES`: the exact point, not the fragment's start). The server's
 * playlist has none, so the client adds it to the playlist it reads ([rewrite], [EventStartDataSource]). No server
 * change: the server team owns its playlists.
 */
object EventStart {
    /** The event playlist to add the start line to ([url], exactly as the player asks for it) and its offset (s). */
    data class Target(val url: String, val startSec: Double)

    /**
     * [text] with `#EXT-X-START:TIME-OFFSET=[startSec],PRECISE=YES` after its `#EXTM3U` line. A multivariant playlist,
     * one that already says where to start, or anything that isn't a playlist is left as it is.
     */
    fun rewrite(text: String, startSec: Double): String {
        if (!text.startsWith("#EXTM3U") || text.contains("#EXT-X-STREAM-INF") || text.contains("#EXT-X-START")) return text
        val line = String.format(Locale.US, "#EXT-X-START:TIME-OFFSET=%.3f,PRECISE=YES", maxOf(0.0, startSec))
        val end = text.indexOf('\n')
        return if (end < 0) "$text\n$line\n" else text.substring(0, end + 1) + line + "\n" + text.substring(end + 1)
    }

    /** The player's data sources, with [target]'s playlist rewritten ([EventStartDataSource]). */
    @OptIn(UnstableApi::class)
    class Factory(private val target: () -> Target?, private val upstream: DataSource.Factory) : DataSource.Factory {
        override fun createDataSource(): DataSource = EventStartDataSource(target, upstream.createDataSource())
    }
}

/**
 * Reads the event playlist ([EventStart.Target]) whole from [upstream] and serves it with the start line
 * ([EventStart.rewrite]). Everything else (fragments, subtitles, the greedy feed's reads) passes through untouched,
 * and so do the upstream's errors (a 503, a 404 with its headers), so the player's error handling sees them as before.
 */
@OptIn(UnstableApi::class)
class EventStartDataSource(private val target: () -> EventStart.Target?, private val upstream: DataSource) : DataSource {
    private var data: ByteArray? = null
    private var at = 0
    private var uri: Uri? = null

    override fun addTransferListener(transferListener: TransferListener) = upstream.addTransferListener(transferListener)

    override fun open(dataSpec: DataSpec): Long {
        val t = target()
        if (t == null || dataSpec.position != 0L || dataSpec.length != C.LENGTH_UNSET.toLong() || dataSpec.uri.toString() != t.url) {
            data = null
            return upstream.open(dataSpec)
        }
        val body = ByteArrayOutputStream()
        try {
            upstream.open(dataSpec)
            val buffer = ByteArray(16 * 1024)
            while (true) {
                val n = upstream.read(buffer, 0, buffer.size)
                if (n == C.RESULT_END_OF_INPUT) break
                body.write(buffer, 0, n)
            }
        } finally {
            upstream.close()
        }
        val bytes = EventStart.rewrite(body.toString(Charsets.UTF_8.name()), t.startSec).toByteArray(Charsets.UTF_8)
        data = bytes
        at = 0
        uri = dataSpec.uri
        return bytes.size.toLong()
    }

    override fun read(buffer: ByteArray, offset: Int, length: Int): Int {
        val bytes = data ?: return upstream.read(buffer, offset, length)
        if (length == 0) return 0
        if (at >= bytes.size) return C.RESULT_END_OF_INPUT
        val n = minOf(length, bytes.size - at)
        System.arraycopy(bytes, at, buffer, offset, n)
        at += n
        return n
    }

    override fun getUri(): Uri? = if (data != null) uri else upstream.uri

    override fun getResponseHeaders(): Map<String, List<String>> = upstream.responseHeaders

    override fun close() {
        if (data != null) data = null else upstream.close()
    }
}

/**
 * D11-8 (docs/PLAY-NOW.md "Day 11: Android event loads"): the download edge. A file still downloading can be played
 * up to `playable_seconds` (playback-info's `downloading`). There the server's playlist stops growing (ExoPlayer's
 * PlaylistStuckException), and a new session from that point gets 503 for its playlist until more has come. The app
 * took both for a lost connection: "Reconnecting…", a new session every ~37 s, and the words stayed after the film
 * ended. Now, as the TV app does (`onTime`'s `s.limit`): the start and seeks stay [START_BEFORE] short of the edge, the
 * film pauses [STOP_BEFORE] short of it with [words], an error that close is the edge (no restart), and Play there
 * goes on only once the download has gone further ([canGoOn]).
 */
object EventEdge {
    /** Pause this far before the edge (the TV app's 2 s). */
    const val STOP_BEFORE = 2.0

    /** A start or seek stays this far before it (the TV app's and `seekTo`'s 10 s); an error this close is the edge. */
    const val START_BEFORE = 10.0

    /** Ask the server how far the download has got when this close, at most every [ASK_EVERY_MS]. */
    const val ASK_BEFORE = 15.0
    const val ASK_EVERY_MS = 10_000L

    /** Where a load starts: [at], or [START_BEFORE] short of the [edge] (null: no edge known, or the download is done). */
    fun startAt(at: Double, edge: Double?): Double = if (edge == null) at else minOf(at, maxOf(0.0, edge - START_BEFORE))

    /** Playing at [at]: time to pause and say so. */
    fun reached(at: Double, edge: Double?): Boolean = edge != null && at >= edge - STOP_BEFORE

    /** Playing at [at]: time to ask how far the download has got. */
    fun askDue(at: Double, edge: Double?): Boolean = edge != null && at >= edge - ASK_BEFORE

    /**
     * How far ahead of the picture the player may be fetching when a fragment turns out malformed (day 11 review,
     * D11-15): ExoPlayer reads fragments ahead of the picture, so a fragment cut short at the edge fails while the
     * picture is still short of [START_BEFORE].
     */
    const val FETCH_AHEAD = 10.0

    /**
     * A load error at [at] is the edge, not a lost connection: no "Reconnecting…", no new session. Day 11 review
     * (D11-15): a [malformed] fragment (ExoPlayer's "Invalid NAL length": the server read bytes of the download not yet
     * on disk) counts from [FETCH_AHEAD] further back, since the fragment that failed was ahead of the picture. On the
     * phone it failed at 225.96 with the edge at 236.33: 0.37 s outside the plain rule, so the app said "Reconnecting…".
     */
    fun errorIsEdge(at: Double, edge: Double?, malformed: Boolean = false): Boolean =
        edge != null && at >= edge - START_BEFORE - (if (malformed) FETCH_AHEAD else 0.0)

    /** [errorCode] (a PlaybackException's) is a malformed media fragment ([errorIsEdge]'s `malformed`). */
    fun malformed(errorCode: Int): Boolean = errorCode == androidx.media3.common.PlaybackException.ERROR_CODE_PARSING_CONTAINER_MALFORMED

    /** Play pressed at the edge: go on from [at] once the download reaches [START_BEFORE] past it (or is done). */
    fun canGoOn(at: Double, edge: Double?): Boolean = edge == null || at < edge - START_BEFORE

    /**
     * The edge after a fresh playback-info: none once the download is done; the old one if the answer has no figure.
     * Day 22: an answer whose NAS couldn't ask its download client ([unknown], `download_unknown`) is not "done": the
     * edge heard last stands (an old figure the server remembers is never further than what it knows).
     */
    fun next(old: Double?, downloading: Downloading?, unknown: Boolean = false): Double? = when {
        unknown -> old
        downloading == null -> null
        else -> downloading.playableSeconds ?: old
    }

    // ----- Day 22 review fix A2 (docs/PLAY-NOW.md "Day 22", "Review fixes"): a first answer that doesn't know
    // (`download_unknown`, no figures) played as a finished film with no limit, and nothing asked again (the edge's asks
    // were for event loads only), so the film never got its limit, and a damaged one never its card. As the web's 10 s
    // refresh (app.js "Day 21 review fix 4"): it asks again until an answer knows.

    /** Not known yet ([unknown]): ask again, every [ASK_EVERY_MS] since the last answer, one ask at a time. */
    fun unknownAsk(unknown: Boolean, heardAgoMs: Long, askingMs: Long?): Boolean = unknown && waitAsk(heardAgoMs, askingMs)

    /**
     * The film is held to an edge: an [event] load, or a viewing that [openedUnknown] and has since heard of a download
     * ([edge], a later answer's figure). A file played directly keeps its day-11 rule (its seeks only).
     */
    fun holds(event: Boolean, openedUnknown: Boolean, edge: Double?): Boolean = event || openedUnknown && edge != null

    /**
     * An encoder stop is a download's (it starts again; never "damaged"): an [event] load, a NAS that can't say yet
     * ([unknown]), or a viewing that [openedUnknown] and has since heard of a download ([edge]).
     */
    fun stopIsDownload(event: Boolean, unknown: Boolean, openedUnknown: Boolean, edge: Double?): Boolean =
        event || unknown || openedUnknown && edge != null

    /** The TV app's words. */
    fun words(edge: Double): String = "$WORDS_START${clock(edge)}."

    private const val WORDS_START = "Still downloading. You can watch up to "

    // ----- Day 12 (D12-11, D12-12; docs/PLAY-NOW.md "Day 12: apps 2 (device QA)")
    // Device QA 2: with the download moving, the film paused at 186.67 while the edge was 194.4 and 7.3 s was buffered:
    // [reached] used a figure asked up to [ASK_EVERY_MS] before. The words then changed "up to 3:08" → "up to 3:15" under
    // a film paused at 3:06, and while it waited there nothing asked again: "up to" was 65 s stale, and only Play went on.

    /**
     * An edge figure this young (ms since its answer) is fresh: the film pauses at it ([step]). The download moves on
     * meanwhile, so the pause comes at most [STOP_BEFORE] plus this much of the download's progress short of it.
     */
    const val FRESH_MS = 2_000L

    /** An ask unanswered this long: the edge heard last stands, and the film pauses at it ([step]). */
    const val ANSWER_WAIT_MS = 5_000L

    /** What a tick of a playing event load does about the edge ([step]). */
    enum class Step { PLAY, ASK, STOP }

    /**
     * Playing at [at] with the [edge] heard [heardAgoMs] ago and an ask on its way for [askingMs] (null: none). Short of
     * the edge: ask every [ASK_EVERY_MS] once near it, as before. At it ([reached]): pause only at a fresh figure; with an
     * older one, ask now and play on meanwhile (what was asked a while ago is usually short of the download, and the
     * player holds what it fetched); with no answer after [ANSWER_WAIT_MS], the old figure stands.
     *
     * Day 13 (D13-6): not while a seek is [seeking] (StartPacer.target): the picture playing is the old spot's, which the
     * seek's load replaces. Device QA: during a grouped backward seek the old picture played on to the edge, the pause
     * there cancelled the seek's load, and the film ended up paused at 0:00 under the edge's words.
     */
    fun step(at: Double, edge: Double?, heardAgoMs: Long, askingMs: Long?, seeking: Boolean = false): Step = when {
        edge == null || seeking -> Step.PLAY
        !reached(at, edge) -> if (askDue(at, edge) && askingMs == null && heardAgoMs >= ASK_EVERY_MS) Step.ASK else Step.PLAY
        heardAgoMs <= FRESH_MS -> Step.STOP
        askingMs == null -> Step.ASK
        askingMs >= ANSWER_WAIT_MS -> Step.STOP
        else -> Step.PLAY
    }

    /** Waiting at the edge: ask again (every [ASK_EVERY_MS]), so the words follow the download and the film can go on. */
    fun waitAsk(heardAgoMs: Long, askingMs: Long?): Boolean = askingMs == null && heardAgoMs >= ASK_EVERY_MS

    /**
     * Waiting at the edge with the app in front ([away] false): the download has gone [START_BEFORE] past [at] (or is
     * done), so the film goes on by itself, as Play would ([canGoOn]). Not out of sight: a paused film never starts
     * playing in the background; it goes on there once the app is back.
     */
    fun goesOn(at: Double, edge: Double?, away: Boolean): Boolean = !away && canGoOn(at, edge)

    /**
     * The words while waiting at the edge: how far it reaches now, and that it goes on by itself ([goesOn]). Day 22
     * ([motion]): with what the NAS says of the download, as the web's (app.js `edgeStill`, `EDGE_UNKNOWN_WORDS`).
     */
    fun waitWords(edge: Double, downloading: Downloading? = null, unknown: Boolean = false): String =
        words(edge) + (motion(downloading, unknown)?.let { " $it" } ?: "") + " It goes on by itself once more has downloaded."

    /**
     * Day 22 (docs/STREAMING.md "Day 21": `downloading.speed` / `.arriving`, `download_unknown`): the web's words, as a
     * sentence. Data still arrives (a speed, or pieces landed: one slow piece can hold the start while MB/s arrive behind
     * it); nothing does (speed 0, no piece landed); the NAS couldn't ask (never "damaged", and no rate from an old answer);
     * null when nothing is known (an older NAS), the day-12 words alone.
     */
    fun motion(downloading: Downloading?, unknown: Boolean): String? {
        val speed = downloading?.speed
        return when {
            unknown -> "Your library is slow to answer right now."
            speed != null && speed > 0 || downloading?.arriving == true -> "The next part is still on its way."
            speed == 0.0 -> "Nothing is arriving right now."
            else -> null
        }
    }

    /**
     * A load's first picture: are its loading words ("Reconnecting…", busy, "Getting it ready…") over? Yes when the film
     * goes on ([playWhenReady]); not while a paused reload says "Ready. Paused at …", while the greedy feed's session is
     * still being renewed under a picture that plays from storage ([renewing]), or at the edge.
     */
    fun noteOver(playWhenReady: Boolean, renewing: Boolean, atEdge: Boolean): Boolean = playWhenReady && !renewing && !atEdge

    // ----- Day 13 (D13-6; docs/PLAY-NOW.md "Day 13: Android fixes (device QA)")

    /** [note] is the edge's own words ([words], [waitWords]). */
    fun edgeWords(note: String?): Boolean = note?.startsWith(WORDS_START) == true

    /**
     * A load that leaves the edge (a seek back, Replay, going on): the words it keeps. The edge's words go with the edge;
     * any other words ("Reconnecting…", the start limit's) are the load's own. They said "Still downloading. You can
     * watch up to 4:27" over a film paused at 0:00.
     */
    fun leaveWords(note: String?): String? = note?.takeUnless { edgeWords(it) }

    /**
     * A load that leaves the edge's pause ([fromEdge]) plays, as a fresh start does: the edge paused the film, not the
     * viewer (PauseKept keeps only the viewer's pause). Elsewhere [fresh] as before.
     */
    fun leavePlays(fromEdge: Boolean, fresh: Boolean): Boolean = fromEdge || fresh

    // ----- Day 14 (D14-3, D14-2; docs/PLAY-NOW.md "Day 14: Android fixes (device QA)")

    /**
     * [error] is ExoPlayer's PlaylistStuckException (anywhere in its causes): the event playlist stopped growing. On a
     * file still downloading that is the download edge, wherever the picture is: the server's copy stops there.
     */
    @OptIn(UnstableApi::class)
    fun stuck(error: Throwable?): Boolean =
        generateSequence(error) { it.cause }.take(8).any { it is androidx.media3.exoplayer.hls.playlist.HlsPlaylistTracker.PlaylistStuckException }

    /** What a load error of an event load does ([onError]). */
    enum class Err {
        /** Not the edge: as before (the encoder's end, a decoder retry, "Reconnecting…"). */
        NOT_EDGE,

        /** The edge while a seek is pending: the seek's own load replaces the player (D13-6). */
        SEEK_GOES_ON,

        /** The edge: paused there with its words, no new session until the download has moved ([stopAtEdge]). */
        STOP,

        /** The playlist stopped growing with the picture short of the edge: the same session goes on from here. */
        PLAY_ON,
    }

    /** A second [Err.PLAY_ON] within this long is the edge itself ([Err.STOP]): no loop of quiet reloads. */
    const val PLAY_ON_AGAIN_MS = 10_000L

    /**
     * Day 14 review (docs/PLAY-NOW.md "Day 14 review fixes: Android"): the picture within this many seconds of the last
     * [Err.PLAY_ON]'s spot hasn't moved since: that play-on held nothing, so the next one would loop.
     */
    const val PLAY_ON_STILL = 1.0

    /**
     * Day 14 (D14-3): a load error at [at] with the [edge] known (null: not downloading, or no figure). Device QA: near the
     * edge ExoPlayer raised PlaylistStuckException four times, each within a second of a Back 10 press: the press moved
     * the picture to 250 s, under [errorIsEdge]'s 252.3, so the app said "Reconnecting…" and opened a new session. A
     * [stuck] playlist on a file still downloading is now the edge too: with a seek pending ([seeking]) the seek goes
     * on; with the picture short of the edge by the old rule it plays on in the same session (what it holds is still
     * good), once in [PLAY_ON_AGAIN_MS] ([playOnAgoMs]: since the last; null: none this viewing); else the edge's pause.
     *
     * Day 14 review (P2): the loop is decided by where the picture is, not by the clock alone. After a play-on ExoPlayer
     * reports the same stuck playlist again some 7 s later (3.5 × its target duration), on the next seek within the
     * buffer: Back 10 → play on at 250; 8 s of film; Back 10 again (248): the second error came within 10 s and was the
     * edge's pause, `player.stop()` and the session ended, the picture frozen 14 s short of the edge under words saying
     * it was at it. Now a repeat within [PLAY_ON_AGAIN_MS] is the pause only when the picture hasn't moved since the last
     * play-on ([playOnSpot], within [PLAY_ON_STILL]; null: not known, the clock alone decides as before); a picture that
     * played on and was moved back plays on again. Near the edge it is the pause, as before.
     */
    fun onError(at: Double, edge: Double?, malformed: Boolean, stuck: Boolean, seeking: Boolean, playOnAgoMs: Long?,
                playOnSpot: Double? = null): Err {
        if (edge == null) return Err.NOT_EDGE
        val near = errorIsEdge(at, edge, malformed)
        val again = playOnAgoMs != null && playOnAgoMs < PLAY_ON_AGAIN_MS &&
            (playOnSpot == null || kotlin.math.abs(at - playOnSpot) < PLAY_ON_STILL)
        return when {
            !near && !stuck -> Err.NOT_EDGE
            seeking -> Err.SEEK_GOES_ON
            !near && !again -> Err.PLAY_ON
            else -> Err.STOP
        }
    }

    /**
     * Day 14 (D14-2): where a start resumes a file still downloading. Device QA: the edge's pause was saved at 261.2 of 270
     * s (96.7 %), and the next Resume started at 0:00: [resumePoint]'s rule counts a point past 95 % as finished. While
     * the file is still downloading and the download doesn't reach the film's end, no one can have finished it, so its
     * point ([saved], past 5 s, short of the end) is where it resumes ([startAt] then keeps it [START_BEFORE] short of
     * the edge). The edge moves on between the save and the next start, so "near the edge now" would miss the same
     * point a minute later. [at]: the start's pick ([StartPoint.pick]); a request's own point ([asked]) stays as it is.
     */
    fun resumeAt(at: Double, saved: com.clearstream.android.api.Position?, downloading: Downloading?, asked: Double?): Double {
        if (asked != null || at > 0 || saved == null || downloading == null || saved.duration <= 0) return at
        val reachesEnd = downloading.playableSeconds?.let { it >= saved.duration - STOP_BEFORE } ?: false
        return if (!reachesEnd && saved.position > 5 && saved.position < saved.duration) saved.position else at
    }
}
