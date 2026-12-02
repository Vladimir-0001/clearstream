package com.clearstream.android.api

import android.os.SystemClock

/**
 * Day 11 (docs/PLAY-NOW.md "Day 11: apps", day 10's Next steps 2): the server's clock from an answer's `Date` header.
 * A save's `observed_at` is this device's time in the server's clock, learnt from `server_time` (D9-3), which only
 * GET /api/playback/ID carries. Until one came in a run (a title page opened from a link, the opening GET failed) a
 * save went unstamped or on the device's own clock (R10-4). Every answer from the server carries `Date`, so the clock
 * is known from the first answer of the run: signing in, Home, the title page.
 */
object ServerClock {
    /**
     * The server's clock minus this device's, in seconds. [dateMs] is the header's time: whole seconds, so the server's
     * own time was in [date, date + 1 s), taken as its middle. [sentMs] and [receivedMs] are this device's clock as the
     * request left and its answer came: the server read its clock between the two, taken as their middle. Null without
     * a date. Within half a second plus half the round trip, against `server_time`'s half round trip.
     */
    fun fromDate(dateMs: Long?, sentMs: Long, receivedMs: Long): Double? {
        if (dateMs == null || dateMs <= 0) return null
        return (dateMs + 500) / 1000.0 - (sentMs + receivedMs) / 2000.0
    }

    /**
     * D11-9: this device's clock that a change of its wall clock doesn't move (elapsed realtime, deep sleep counted).
     * The JVM unit tests' Android stub answers 0 there, so they get a monotonic clock of their own; tests may set both.
     */
    @Volatile var elapsedMs: () -> Long = { SystemClock.elapsedRealtime().takeIf { it > 0 } ?: (System.nanoTime() / 1_000_000) }

    /** This device's wall clock, the one a save's point is seen on (`PlaybackController.nowSec`). */
    @Volatile var wallMs: () -> Long = { System.currentTimeMillis() }

    /**
     * D11-9 (docs/PLAY-NOW.md "Day 11: Android event loads"): a learnt offset that follows changes of this device's
     * clock. The offset (server minus this device) was kept as a number, so after the phone's clock was moved (by
     * hand, a time zone or network time fix) every save was stamped off by the move: a save went with `observed_at`
     * 754.8 s ahead. Now the server's time is kept against the elapsed clock, which a clock change doesn't move, and
     * the offset to the wall clock is worked out each time it is read: it follows any jump at once, with no broadcast.
     */
    class Anchor private constructor(private val serverMinusElapsed: Double) {
        /** The server's clock minus this device's wall clock now (s). */
        fun offset(): Double = serverMinusElapsed + elapsedMs() / 1000.0 - wallMs() / 1000.0

        companion object {
            /** [offset] (server minus this device, s) as learnt now. */
            fun of(offset: Double): Anchor = Anchor(offset + wallMs() / 1000.0 - elapsedMs() / 1000.0)
        }
    }
}
