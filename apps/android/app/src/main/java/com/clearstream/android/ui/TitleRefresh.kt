package com.clearstream.android.ui

import com.clearstream.android.api.LibraryItem
import com.clearstream.android.api.Position
import com.clearstream.android.player.Point
import com.clearstream.android.player.Unsent
import kotlinx.coroutines.Job
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull
import kotlin.math.abs

/**
 * Day 9 Android fixes (D9-4, docs/PLAY-NOW.md "Day 9: Android fixes"): the title page after the player closes. It kept
 * the library item it was opened with, so after watching it still said "Play" with no Resume until Home and back. Now
 * AppModel asks the library again once the closing save is done, and this puts this device's unsent points (D9-3) over
 * the files the server hasn't heard about since, with Resume chosen by the server's rule (`continuing_at`, newest
 * first), so a film watched while the NAS was away resumes on the page as the player will.
 */
object TitleRefresh {
    /** [fresh]: the library's answer for the title (null: it didn't answer); [offset]: the server's clock minus ours. */
    fun item(shown: LibraryItem, fresh: LibraryItem?, unsent: Map<Long, Point>, offset: Double, nowSec: Double): LibraryItem {
        val base = fresh ?: shown
        if (base.files.none { it.media.id in unsent }) return base
        val seen = HashMap<Long, Double>() // D13-14: a blind point's stamp, for Resume's order only
        val files = base.files.map { f ->
            val local = unsent[f.media.id] ?: return@map f
            val p = Unsent.newer(Position(f.position, f.duration, f.playedAt), local, offset, nowSec) ?: return@map f
            if (p.updatedAt == f.playedAt) return@map f
            // Day 13 blind points (D13-14, docs/PLAY-NOW.md "Day 13: blind points"): a blind point keeps the file's
            // own `played_at`. As the page's point (PlayRequest.known) it then never passes for a point newer than a
            // heard answer (OpeningPoint), which put it over another screen's point further on, unchecked.
            if (local.blind) seen[f.media.id] = p.updatedAt
            // The server lists a hidden file again once its point moves more than 30 s (routers/playback.py `save`).
            f.copy(position = p.position, duration = p.duration, playedAt = if (local.blind) f.playedAt else p.updatedAt,
                hidden = f.hidden && abs(p.position - f.position) <= 30)
        }
        return base.copy(files = files,
            resume = files.filter { !it.hidden && continuing(it.position, it.duration) }.maxByOrNull { seen[it.media.id] ?: it.playedAt })
    }

    /** D10-3: how long the page waits for the closing save, then for the other unsent points, before the library. */
    const val SAVE_WAIT_MS = 8_000L
    const val UNSENT_WAIT_MS = 4_000L

    /**
     * Day 10 Android fixes (D10-3, docs/PLAY-NOW.md "Day 10: Android fixes"): the title page after the player closed,
     * step by step. Back during a disk stall left "Play" on the page for 28 s: the 8 s wait for the closing save, then
     * the unsent points with no time limit, then the library. Now this device's points go over the page at once
     * ([show] before anything is asked), the closing save gets [SAVE_WAIT_MS] and the other points [UNSENT_WAIT_MS]
     * (each in its own job, which goes on after the wait: a blocked request can't be cut short), and the library's
     * answer, when it comes, goes over what the page shows. The [unsent] points are read again at each step.
     *
     * Day 11 Android fixes (D11-1, docs/PLAY-NOW.md "Day 11: Android fixes (device QA)"): Back while the server was
     * frozen, then the server woke and answered the held saves and the library ask within 20 ms; the library had read
     * the row before the saves were written. The closing save's 204 had taken its point out of [unsent] by then, so
     * the library's older answer won and the page said "Play" while Play resumed at 146.655. The points the page
     * started with are now kept to the end: one stays over the library's answer while it is newer than the file's
     * `played_at` ([Unsent.newer]); a library that read the row after the save has its stamp and wins as before.
     */
    suspend fun after(
        shown: LibraryItem,
        saving: Job?,
        unsent: () -> Map<Long, Point>,
        offset: () -> Double,
        nowSec: () -> Double,
        flush: suspend () -> Unit,
        library: suspend () -> LibraryItem?,
        show: (LibraryItem) -> Unit,
    ): Unit = coroutineScope {
        val seen = unsent().toMap() // D11-1: the closing point among them, kept for the library's answer
        val current = item(shown, null, seen, offset(), nowSec())
        if (current != shown) show(current)
        withTimeoutOrNull(SAVE_WAIT_MS) { saving?.join() }
        if (unsent().isNotEmpty()) {
            val sending = launch { flush() }
            withTimeoutOrNull(UNSENT_WAIT_MS) { sending.join() }
        }
        val fresh = library()
        val next = item(current, fresh, newest(seen, unsent()), offset(), nowSec())
        if (next != current) show(next)
    }

    /** D11-1: each file's newer point of [a] and [b] (by when it was seen). */
    fun newest(a: Map<Long, Point>, b: Map<Long, Point>): Map<Long, Point> =
        (a.keys + b.keys).associateWith { id -> listOfNotNull(a[id], b[id]).maxBy { it.at } }

    /**
     * The server's `continuing_at`: past a peek, and short of the last 5 %. Day 10 review (R10-2): a peek is the day-10
     * rule (CONTINUE_SHARE, docs/EPISODES.md "Day 10"): under two minutes, or 10 % of a file under 20 minutes. It was
     * two minutes flat, so a 0:43 point in a 3-minute episode, Resume on the server and the web, wasn't here.
     */
    fun continuing(position: Double, duration: Double): Boolean =
        duration > 0 && position >= minOf(120.0, duration * 0.1) && position < duration * 0.95
}
