package com.clearstream.android.player

import com.clearstream.android.api.Position
import kotlinx.coroutines.CompletableDeferred

/**
 * Day 13 (D12-10, docs/PLAY-NOW.md "Day 13: apps" item 3): one ask for the server's point per Back. With a blind point
 * (D11-2: the start couldn't learn the server's point) every save first asks `GET /api/playback/ID` ([UnsentFlush.clear]).
 * One Back asked it up to five times within 300 ms: the pause's save, the closing save that replaced it, the title
 * page's flush of unsent points (TitleRefresh) and the page's own prefetch, each for the same file and the same answer
 * (device QA 2: four `GET /api/playback/13` between 12:32:18.573 and .865, all 500s).
 *
 * Now callers for one file share one ask: one on its way is waited for, and its answer (or its failure) serves every
 * caller for [SHARE_MS] after it came. A save the server took ([changed]) drops it, since the server's point moved.
 * The 10 s saves of a long viewing ask afresh, as before: they are further apart than [SHARE_MS].
 */
class PointAsk(private val clock: () -> Long, private val ask: suspend (Long) -> Position) {
    private class Asked(val answer: CompletableDeferred<Result<Position>?> = CompletableDeferred(), var doneAt: Long = 0)

    private val asked = HashMap<Long, Asked>()

    /** The server's point for [media]: shared with a recent or running ask, else asked now. Throws the ask's failure. */
    suspend fun get(media: Long): Position {
        while (true) {
            val (entry, mine) = synchronized(this) {
                val held = asked[media]
                if (held != null && (!held.answer.isCompleted || clock() - held.doneAt < SHARE_MS)) held to false
                else Asked().also { asked[media] = it } to true
            }
            if (mine) {
                val result = try {
                    Result.success(ask(media))
                } catch (e: Exception) {
                    if (e is kotlinx.coroutines.CancellationException) {
                        // The asker went (its viewing or page closed): the others ask for themselves.
                        synchronized(this) { if (asked[media] === entry) asked.remove(media) }
                        entry.answer.complete(null)
                        throw e
                    }
                    Result.failure(e)
                }
                synchronized(this) { entry.doneAt = clock() }
                entry.answer.complete(result)
                return result.getOrThrow()
            }
            val result = entry.answer.await() ?: continue // its asker was cancelled: ask again
            return result.getOrThrow()
        }
    }

    /** The server took a save for [media]: its point moved, so the next caller asks again. */
    fun changed(media: Long) {
        synchronized(this) { asked.remove(media) }
    }

    companion object {
        /** How long an answer serves other callers: a Back's asks came within 300 ms; the viewing's saves are 10 s apart. */
        const val SHARE_MS = 5_000L
    }
}
