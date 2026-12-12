package com.clearstream.android.player

import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.withContext

/**
 * Day 12 (docs/PLAY-NOW.md "Day 12: apps and the start limit"): the NAS starts at most 20 event-HLS sessions per
 * sign-in in 10 s (docs/STREAMING.md "Day 12 follow-up: server" item 4); the 21st `/hls` ask gets 429 with
 * Retry-After and nothing is started or stopped. Android's `openSession` turned a 429 into the error card (a stopped
 * film), and on an event load (a file still downloading) every seek outside the buffer was its own `/hls` start, a
 * held D-pad arrow one per key repeat, each in its own coroutine.
 *
 * Now the seeks that start a session wait here: [ask] keeps only the newest spot, which goes once the viewer has
 * stopped pressing for [quietMs] (the TV app's 700 ms), at least [gapMs] after the last start, and after the NAS's
 * Retry-After ([limited]). A 429 waits Retry-After (1..10 s, [waitFor]) and then asks for the newest spot wanted
 * meanwhile. [now]: a monotonic clock in ms (SystemClock.elapsedRealtime; the test scheduler's time in tests).
 *
 * Day 15 (D15-1, docs/PLAY-NOW.md "Day 15: Android fixes (device QA)"): [burstQuietMs], the quiet time once presses
 * come in a burst ([pressed]); the TV's is [BURST_QUIET_MS], the phone's stays [quietMs].
 */
class StartPacer(
    private val now: () -> Long,
    private val quietMs: Long = QUIET_MS,
    private val gapMs: Long = GAP_MS,
    private val burstQuietMs: Long = quietMs,
) {
    /** The newest spot asked and not yet started, or null. */
    var wanted: Double? = null
        private set
    private var askedAt = 0L
    private var quiet = quietMs // the wanted spot's quiet time ([ask])
    private var lastStart: Long? = null
    private var limitedUntil = 0L
    private var pressAt: Long? = null // the last seek press ([pressed]) and the one before it
    private var pressBefore: Long? = null

    /**
     * Day 15 (D15-1): a seek press, whatever it does (one in the player's buffer starts nothing, but it is part of the
     * burst). Device QA on the TV: three Back 10 presses 0.8 s apart from the edge's pause; the first stayed in the
     * buffer, the second asked a start that went 0.7 s later ([QUIET_MS]), and the third, 0.1 s after that, asked
     * another: two `/hls` starts, one ffmpeg wasted. A press within [burstQuietMs] of the one before it is in a burst,
     * and the spot it asks waits [burstQuietMs] for the next press. A single press still goes after [quietMs].
     */
    fun pressed() {
        pressBefore = pressAt
        pressAt = now()
    }

    /** D15-1: the last press came within [burstQuietMs] of the one before it, and just now (not long before this ask). */
    private fun inBurst(t: Long): Boolean {
        val last = pressAt ?: return false
        val before = pressBefore ?: return false
        return last - before < burstQuietMs && t - last < burstQuietMs
    }

    /**
     * Day 13 (D13-5, docs/PLAY-NOW.md "Day 13: Android fixes (device QA)"): the spot a load took ([take]) and is opening,
     * until its new source is in place ([landed]). Meanwhile the old player is stopped, and its position is where the
     * picture froze, not where the viewer is going.
     */
    var onItsWay: Double? = null
        private set

    /** Where the seek pending goes: the newest spot asked, else the one on its way; null when no seek is pending. */
    val target: Double? get() = wanted ?: onItsWay

    /**
     * Day 13 (D13-5): what a press adds to. Device QA: 30 left presses 0.78 s apart from 242 s asked 220.34 → 211.94 →
     * … → 91.94 and then 211.95: once a start had taken the spot, the next press counted from the stopped player's
     * 241.94. The film landed at 2:12 instead of 0:00. Now a press adds to the pending target until the seek lands.
     */
    fun base(position: Double): Double = target ?: position

    /**
     * Day 14 (D14-5, docs/PLAY-NOW.md "Day 14: Android fixes (device QA)"): a seek to [t] moves the pending target (true
     * with none pending). Device QA: left presses after the target had reached 0:00 each asked for 0:00 again, and each
     * replaced the start on its way: `/hls?start=0.00` four more times. A press that doesn't move the target starts nothing.
     */
    fun moves(t: Double): Boolean = target?.let { kotlin.math.abs(it - t) >= SAME } ?: true

    /** The load that took the spot has its new source in place (or failed): the player's position is true again. */
    fun landed() {
        onItsWay = null
    }

    /** A seek that needs a new session, to [at]: the newest spot; earlier ones not yet sent are dropped. */
    fun ask(at: Double) {
        wanted = at
        askedAt = now()
        quiet = if (inBurst(askedAt)) burstQuietMs else quietMs // D15-1
    }

    /** Milliseconds before the wanted spot may go (0: now), or null when nothing is wanted. */
    fun waitMs(): Long? {
        if (wanted == null) return null
        val due = maxOf(askedAt + quiet, lastStart?.let { it + gapMs } ?: 0L, limitedUntil)
        return maxOf(0L, due - now())
    }

    /** An `/hls` start is sent now (any: the first, a reload, a retry): the spacing counts from here. */
    fun started() {
        lastStart = now()
    }

    /** The wanted spot, taken to start now (null: nothing wanted, e.g. another load already took it). */
    fun take(): Double? {
        val t = wanted ?: return null
        wanted = null
        onItsWay = t
        started()
        return t
    }

    /**
     * The NAS answered 429 to a start at [at]: nothing goes before Retry-After is over; [at] is wanted unless a newer
     * seek is. Returns the wait in ms.
     */
    fun limited(retryAfter: Double?, at: Double): Long {
        val wait = waitFor(retryAfter)
        limitedUntil = now() + wait
        if (wanted == null) {
            wanted = at
            askedAt = 0L
        }
        return wait
    }

    /** Suspends until the wanted spot may go and takes it; null when nothing is wanted (another load took it). */
    suspend fun next(): Double? {
        while (true) {
            val wait = waitMs() ?: return null
            if (wait <= 0) return take()
            delay(wait)
        }
    }

    /** openSession's 429: [limited], then [next]: the spot to ask for now, or null when a seek's own load took it. */
    suspend fun afterLimit(retryAfter: Double?, at: Double): Double? {
        limited(retryAfter, at)
        return next()
    }

    /** A new viewing. */
    fun reset() {
        wanted = null
        onItsWay = null
        lastStart = null
        limitedUntil = 0L
        pressAt = null
        pressBefore = null
    }

    companion object {
        const val QUIET_MS = 700L
        const val GAP_MS = 2000L

        /** D15-1: the TV's quiet time for a press in a burst (a remote's presses come about 0.8 s apart). */
        const val BURST_QUIET_MS = 1200L

        /** D14-5: targets this close (s) are the same spot ([moves]). */
        const val SAME = 0.05

        /**
         * Day 14 (D14-3): an event seek to [local] (s in the player's own time) may stay in the player's buffer
         * ([bufferedMs]): not while a seek is [pending] (D13-5), and not once the player is [idle] (stopped by an error
         * or a load: it holds nothing). Device QA: a Back 10 press came just after a load error, while the reconnect
         * waited out its backoff; it went to the dead player's seekTo, the reconnect then loaded the old spot, and the
         * press was lost (three presses from 260 s went back 20 s). Now it goes as a seek of its own (seekLater), which
         * replaces the reconnect's load.
         */
        fun inBuffer(local: Double, bufferedMs: Long, pending: Boolean, idle: Boolean): Boolean =
            !pending && !idle && local >= 0 && local * 1000 <= bufferedMs

        /** The web player's day-4 `slowDown` words (and the TV's), said while a 429's wait runs. */
        const val SLOW_DOWN = "Your library asked this screen to slow down. Going on in a moment…"

        /** Retry-After in ms, within 1..10 s (a broken header never holds the film long); 2 s without one. */
        fun waitFor(retryAfter: Double?): Long =
            ((retryAfter?.takeIf { it.isFinite() } ?: 2.0).coerceIn(1.0, 10.0) * 1000).toLong()

        /**
         * Day 13 (D13-5): a start ([open], `/hls`) whose load is replaced while it is on its way. Device QA's 30 presses
         * sent 9 starts. Each went 0.7 s after a press ([QUIET_MS]), so the next press, 0.78 s after the last, came well
         * under 0.1 s after the start and cancelled its load before the answer was read: the NAS's session had no owner
         * to end it (no `DELETE` in the log), and one ffmpeg ran on after the run. The answer is now waited
         * for whatever happens to the load, and a session nobody will play is handed to [drop] (ended at once).
         */
        suspend fun <T> owned(open: suspend () -> T, drop: (T) -> Unit): T {
            val s = withContext(NonCancellable) { open() }
            if (!currentCoroutineContext().isActive) {
                drop(s)
                throw kotlinx.coroutines.CancellationException("replaced while starting")
            }
            return s
        }
    }
}
