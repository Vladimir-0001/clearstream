package com.clearstream.android.player

import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch

/** One save: [account]'s [point] in file [media], as it was seen. */
data class Save(val account: String, val media: Long, val point: Point)

object Saves {
    /**
     * D10-1: when [point] was seen, in the server's clock ([offset]: the server's minus this device's, from the last
     * `server_time`), for every save, live or unsent. The server caps a stamp in the future at its own now. Null (the
     * server stamps it) only for a clock that makes no sense.
     */
    fun observedAt(point: Point, offset: Double): Double? = (point.at + offset).takeIf { it > 0 }

    /** R10-4: a point seen this long ago or less is "now" to the server, within a request's time on the way. */
    const val FRESH_S = 60.0

    /**
     * Day 10 review (R10-4, docs/PLAY-NOW.md "Day 10 review fixes"): [offset] null while no `server_time` has come
     * this run (the opening GET failed). It was 0 then, so a device whose clock is behind stamped its saves in the
     * past, older than the row's `updated_at`, and the server kept the row: the save was lost. A fresh point (seen
     * within [FRESH_S] of [nowSec]) then goes without a stamp, and the server stamps it as it runs it; the line
     * ([SaveLine]) keeps this device's saves in order. An older unsent point keeps this device's own clock, as before:
     * stamped "now" it would win over a newer point another screen saved since.
     */
    fun observedAt(point: Point, offset: Double?, nowSec: Double): Double? = when {
        offset != null -> observedAt(point, offset)
        nowSec - point.at <= FRESH_S -> null
        else -> point.at.takeIf { it > 0 }
    }
}

/**
 * Day 10 Android fixes (D10-1, docs/PLAY-NOW.md "Day 10: Android fixes"): saves go to the server one at a time. On the
 * TV, a film playing, the server frozen for 30–40 s, D-pad seeks, then Back: every seek and the close sent its own PUT
 * at once, the server held all nine, and when it woke it ran them in any order (the row became 1064.46 instead of
 * about 1007). Now at most one save is on its way. A newer point for a file replaces the one still waiting for it, so
 * when the held save comes back, only the newest goes next. Every save also says when it was seen (`observed_at`,
 * [PlaybackController.send]), so a held request the server runs late doesn't win over a newer one.
 *
 * Files are sent in the order their first waiting point came; a point for another file (the next episode) never
 * replaces this file's closing save.
 */
class SaveLine(private val scope: CoroutineScope, private val send: suspend (Save) -> Unit) {
    private class Waiting(var save: Save, val done: MutableList<CompletableDeferred<Unit>>)

    private val waiting = LinkedHashMap<Pair<String, Long>, Waiting>()
    private var busy = false

    /**
     * [save] goes after the one on its way. The job completes once the server has answered this point or a newer one
     * for the same file that replaced it (the closing save's job: AppModel waits for it).
     */
    fun offer(save: Save): Job {
        val done = CompletableDeferred<Unit>()
        val start: Boolean
        synchronized(this) {
            val key = save.account to save.media
            val held = waiting[key]
            if (held == null) waiting[key] = Waiting(save, mutableListOf(done))
            else {
                if (save.point.at >= held.save.point.at) held.save = save
                held.done += done
            }
            start = !busy
            busy = true
        }
        if (start) scope.launch { drain() }
        return done
    }

    /** How many files have a point waiting (not the one on its way). */
    val waitingCount: Int get() = synchronized(this) { waiting.size }

    private suspend fun drain() {
        while (true) {
            val next = synchronized(this) {
                val first = waiting.entries.firstOrNull()
                if (first == null) {
                    busy = false
                    return
                }
                waiting.remove(first.key)
                first.value
            }
            try {
                send(next.save)
            } catch (e: Exception) {
                // send keeps a point it couldn't send ([Unsent]); a throw here must not stop the line.
                if (e is kotlinx.coroutines.CancellationException) {
                    synchronized(this) { busy = false }
                    next.done.forEach { it.complete(Unit) }
                    throw e
                }
            }
            next.done.forEach { it.complete(Unit) }
        }
    }
}
