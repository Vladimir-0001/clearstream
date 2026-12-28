package com.clearstream.android.player

import com.clearstream.android.api.ApiException
import com.clearstream.android.api.Position
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import java.io.IOException

/**
 * Day 19 Android fixes (D19-2, docs/PLAY-NOW.md "Day 19: Android fixes"): the next episode asked for at Up next
 * ([PlaybackController.playNext]: `GET /api/media/{id}`). Device QA froze the NAS at an episode's end: the end card sat
 * with no words while the ask hung (up to its 90 s read timeout), and a freeze over 90 s gave up silently: the ask
 * failed, nothing played, and nothing moved on once the NAS was back. Now the card says it is waiting ([WAITING], after
 * [WORDS_AFTER_MS], so a normal answer shows nothing), and a failed ask is asked again ([again]) until the NAS answers
 * or the viewer acts (Watch again, Close, another film), saying why ([after]).
 *
 * Day 19 review fixes (docs/PLAY-NOW.md "Day 19: review fixes"): the asks had no end, so a TV left on the end card
 * overnight with the NAS answering 500 asked every 3 s until morning. They now stop after [GIVE_UP_MS] and say so
 * ([GAVE_UP]); the card's Next asks again by hand. The loop is [ask], which the tests run on a virtual clock.
 */
object NextFetch {
    const val WORDS_AFTER_MS = 1_500L
    const val RETRY_MS = 3_000L
    const val GIVE_UP_MS = 10 * 60_000L
    const val WAITING = "Waiting for the next episode…" // the player's WaitWatch.NEXT
    const val NO_ANSWER = "Waiting for the next episode. Your library hasn’t answered yet…"
    const val BUSY = "Waiting for the next episode. Your library is busy, asking again…"
    const val GAVE_UP = "Your library didn’t send the next episode. Press Next Episode to try again."
    /** Bugfinder (12-26): the NAS answered 404 (the file was moved or deleted); before, Next did nothing and said nothing. */
    const val MISSING = "The next episode's file is missing."

    /**
     * The next episode's ask ([PlaybackController.playNext]): [fetch] until it answers, [again]'s waits apart, saying
     * [WAITING] after [WORDS_AFTER_MS] and then why ([after]) through [say], and no words (null) at the end. Null when the
     * NAS has no such file ([MISSING] is then left said, [missing]), when the viewing is no longer [mine] (nothing more is said), or when the next ask would come
     * after [GIVE_UP_MS] from the first ([now], ms): [GAVE_UP] is then left said. A new ask first clears those words.
     */
    suspend fun <T : Any> ask(fetch: suspend () -> T, mine: () -> Boolean, say: (String?) -> Unit, now: () -> Long): T? =
        coroutineScope {
            val started = now()
            say(null)
            val words = launch {
                delay(WORDS_AFTER_MS)
                if (mine()) say(WAITING)
            }
            var answer: T? = null
            var end: String? = null
            while (answer == null) {
                try {
                    answer = fetch()
                } catch (e: Exception) {
                    if (e is CancellationException) throw e
                    words.cancel()
                    val wait = again(e)
                    if (wait == null) {
                        if (missing(e)) end = MISSING
                        break
                    }
                    if (!mine()) break
                    if (now() - started + wait > GIVE_UP_MS) {
                        end = GAVE_UP
                        break
                    }
                    say(after(e))
                    delay(wait)
                }
            }
            words.cancel()
            if (mine()) say(end)
            answer
        }

    /**
     * Ask again after a failed ask, in this many ms, or null: give up (the NAS answered that it has no such file). The
     * client's status 0 ([ApiException]) is no answer: no connection, or none in time.
     */
    fun again(e: Throwable): Long? = when {
        e is ApiException && answered(e) -> if (e.status == 429 || e.status >= 500) busyWait(e) else null
        e is IOException -> RETRY_MS // no answer in time, or no connection
        else -> null
    }

    /** The words while [again] waits: an answer that was an error is the NAS busy; no answer is no answer. */
    fun after(e: Throwable): String = if (e is ApiException && answered(e)) BUSY else NO_ANSWER

    internal fun answered(e: ApiException): Boolean = e.status > 0

    /** The NAS answered that the next episode's file isn't there (404: moved, deleted, or its row pruned). */
    fun missing(e: Throwable): Boolean = e is ApiException && e.status == 404

    internal fun busyWait(e: ApiException): Long =
        ((e.retryAfterSeconds ?: (RETRY_MS / 1000.0)).coerceIn(1.0, 10.0) * 1000).toLong()
}

/**
 * Day 19 Android fixes (D19-3): a hand-over's playback info (Up next, Next) that failed with the NAS busy (a 502, 503 or
 * 504: device QA's 503 "qBittorrent request timed out" after a freeze) or no answer in time showed the error card at
 * once, with nobody there to press Try again. A hand-over now asks again [TRIES] times, [NextFetch]'s waits apart, before
 * the card; the spinner's words meanwhile are the hand-over's own (WaitWatch). A viewer's own start shows the card as
 * before (Try again is theirs).
 */
object HandoverInfo {
    const val TRIES = 3

    /** Ask again after the [tries]-th failure, in this many ms, or null: the error card. */
    fun again(e: Throwable, handover: Boolean, tries: Int): Long? = when {
        !handover || tries > TRIES -> null
        e is ApiException && NextFetch.answered(e) -> if (e.status in 502..504) NextFetch.busyWait(e) else null
        e is IOException -> NextFetch.RETRY_MS
        else -> null
    }
}

/**
 * Day 19 Android fixes (D19-7): Play after a pause. Device QA paused the phone at 63.1 s, played on to ~76 s on the web,
 * then pressed Play on the phone: it went on from its own 63 s and its saves pulled the server's point back. After a
 * pause of at least [ASK_AFTER_MS] the player asks the server's point first, and goes on from there when it is newer
 * than this pause ([from]: another screen saved since), the newer point winning as on every start (StartPoint).
 */
object PlayOn {
    const val ASK_AFTER_MS = 5_000L
    const val ASK_MS = 2_000L // the ask's limit; no answer by then: on from here, as before
    /** Saved later than the pause by more than this (s, the server's clock): another screen's point, not this pause's save. */
    const val NEWER_S = 2.0
    /** A point this close to where the player is (s) is no move. */
    const val MOVE_S = 2.0

    /**
     * Where Play goes on from: the [server]'s point when it was saved after this device's pause ([pausedAtSec], the
     * device's clock; [offset]: the server's clock minus the device's) and is elsewhere in the same file ([here] of
     * [duration]), else null (on from [here]).
     */
    fun from(server: Position?, pausedAtSec: Double, offset: Double, here: Double, duration: Double): Double? {
        server ?: return null
        if (server.updatedAt <= pausedAtSec + offset + NEWER_S) return null
        if (server.position < 0 || (duration > 0 && server.position >= duration)) return null
        if (duration > 0 && server.duration > 0 && kotlin.math.abs(server.duration - duration) > 5) return null
        if (kotlin.math.abs(server.position - here) < MOVE_S) return null
        return server.position
    }
}
