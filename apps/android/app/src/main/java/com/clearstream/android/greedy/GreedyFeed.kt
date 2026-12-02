package com.clearstream.android.greedy

import com.clearstream.android.player.PlayThrough
import java.io.IOException
import java.io.InterruptedIOException
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch

/**
 * A network or session failure. [status] is the HTTP status, 0 for aborted or dropped connections; [stopped] the
 * 404's `X-Clearstream-Stopped` reason (see [HttpResult.stopped]); [ended] its `X-Clearstream-Ended` (day 6).
 */
class FeedException(message: String, val status: Int = 0, val stopped: String? = null, val ended: String? = null) : IOException(message)

/**
 * [stopped]: `X-Clearstream-Stopped` of a 404, "account" or "share", when the server stopped the session for another
 * screen (day 3, PT-3). Null for a plain end (deploy, idle reaper) and on servers before day 3.
 * [ended]: `X-Clearstream-Ended` of a 404, "encoder", when the session's encoder stopped with an error after writing
 * part of the film (day 5's server; read since day 6). Null otherwise and on older servers.
 */
class HttpResult(
    val code: Int,
    val body: ByteArray?,
    val retryAfterSeconds: Double? = null,
    val stopped: String? = null,
    val ended: String? = null,
)

/** Fetches one URL. Throws [IOException] when the connection fails; must stop promptly once [abort] fires. */
fun interface Fetcher {
    fun get(url: String, abort: Abort): HttpResult
}

/** Cancels one fragment download (a seek elsewhere, or the feed closing). */
class Abort {
    @Volatile var aborted = false
        private set
    private val hooks = CopyOnWriteArrayList<() -> Unit>()
    private val lock = Object()

    fun onAbort(hook: () -> Unit) {
        hooks += hook
        if (aborted) hook()
    }

    fun abort() {
        if (aborted) return
        aborted = true
        hooks.forEach { runCatching(it) }
        synchronized(lock) { lock.notifyAll() }
    }

    /** Sleeps up to [ms], returning early when aborted. */
    fun sleep(ms: Long) {
        val until = System.currentTimeMillis() + ms
        synchronized(lock) {
            while (!aborted) {
                val left = until - System.currentTimeMillis()
                if (left <= 0) break
                lock.wait(left)
            }
        }
    }
}

/**
 * Downloads one session's fragments ahead of the player onto device storage: exactly one request at a time,
 * in order, from the first fragment not yet stored at or after the playhead to the end of the film.
 *
 * Rules shared with the web player (docs/GREEDY-CACHE.md):
 * - Order matters: the server's encoder serves the fragment after its newest at once, while a request far
 *   from it is a seek (a restarted encoder). The player's own requests go through [get], so the feed is the
 *   only thing talking to the server.
 * - 503 (still preparing) is retried after Retry-After; a dropped connection with backoff (0.5 s .. 2 s, day 23).
 * - 404 means the session ended (deploy, idle reaper): [Listener.onDead] fires once and fetching pauses
 *   until [rebase] hands over a new session with the same plan. Stored fragments are kept and reused. A 404 that
 *   says another screen took the session sets [stoppedBy] first (day 3): starting again is then not a reconnect.
 * - A request for a fragment far from the one in flight is a seek: the prefetch is dropped and the target
 *   fetched next.
 */
class GreedyFeed(
    plan: VodPlan,
    val film: String,
    private val title: String,
    private val store: FragmentStore?,
    private val fetcher: Fetcher,
    private val listener: Listener = object : Listener {},
    memoryCap: Long = 0,
    // Day 23 (PlayThrough): 0.5 s, 1 s, then every 2 s; up to 8 s before, so a NAS back went unasked that long.
    private val backoff: (attempt: Int) -> Long = PlayThrough::feedBackoff,
) {
    interface Listener {
        fun onChange() {}
        fun onDead() {}
    }

    @Volatile var plan: VodPlan = plan
        private set

    private val lock = Object()
    private val have = HashSet<Int>()
    private val hot = LinkedHashMap<Int, Pair<ByteArray, ByteArray>>()
    private val waiters = LinkedHashMap<Int, MutableList<Waiter>>()
    private val memCap = if (memoryCap > 0) memoryCap else (if (store != null) 96L else 320L) * 1024 * 1024
    private var hotBytes = 0L
    private var playhead = 0
    private var current = -1
    private var currentAbort: Abort? = null
    private var full = store == null
    private var dead = false
    private var held = false // day 10: parked as the app left (hold)
    private var destroyed = false
    private var loaded = false
    private var worker: Thread? = null

    /** Fragments fetched from the network by this feed (for tests and the stats line). */
    @Volatile var fetched = 0
        private set
    @Volatile var bytesFetched = 0L
        private set

    private class Waiter(val init: Boolean, val token: Any?) {
        val latch = CountDownLatch(1)
        @Volatile var result: ByteArray? = null
        @Volatile var error: IOException? = null
    }

    fun start() {
        synchronized(lock) {
            if (worker != null || destroyed) return
            worker = Thread(::pump, "greedy-feed").apply { isDaemon = true; priority = Thread.NORM_PRIORITY - 1; start() }
        }
    }

    /**
     * A fragment's init section or media: from memory or storage when there, otherwise fetched next in line.
     * Blocks the caller (a player loader thread); an interrupt (the player cancelled the load) gives up.
     */
    fun get(index: Int, init: Boolean, token: Any? = null): ByteArray {
        ensureLoaded()
        var waiter: Waiter? = null
        while (waiter == null) {
            val stored: Boolean
            synchronized(lock) {
                if (destroyed) throw FeedException("aborted")
                if (index !in plan.fragments.indices) throw FeedException("No such fragment", 404)
                readLocked(index, init)?.let {
                    playhead = index
                    lock.notifyAll()
                    return it
                }
                stored = index in have
                if (!stored) {
                    // A request far from the fragment in flight is a seek: stop prefetching there, fetch this.
                    if (current >= 0 && current != index && (index < current || index > current + 3)) {
                        currentAbort?.abort()
                    }
                    playhead = index
                    val w = Waiter(init, token)
                    val list = waiters.remove(index) ?: mutableListOf()
                    list += w
                    waiters[index] = list // re-inserted as the newest request
                    lock.notifyAll()
                    waiter = w
                }
            }
            if (stored) {
                // Storage reads happen outside the lock: they are disk I/O.
                val bytes = runCatching { store?.read(film, index, init) }.getOrNull()
                synchronized(lock) {
                    if (bytes != null) {
                        playhead = index
                        lock.notifyAll()
                        return bytes
                    }
                    have.remove(index) // removed from storage meanwhile: fetch it again
                }
            }
        }
        val w = waiter!!
        try {
            w.latch.await()
        } catch (e: InterruptedException) {
            release(w)
            Thread.currentThread().interrupt()
            throw InterruptedIOException("Load cancelled")
        }
        w.error?.let { throw it }
        return w.result!!
    }

    /** Playback moved (progress or seek): download ahead of where it is now. */
    fun position(seconds: Double) {
        val i = plan.indexAt(seconds)
        synchronized(lock) {
            if (i >= 0 && i != playhead) {
                playhead = i
                lock.notifyAll()
            }
        }
    }

    /** A new session for the same film after the old one ended. Returns false if its plan differs. */
    fun rebase(next: VodPlan): Boolean {
        if (!plan.samePlanAs(next) || next.size != plan.size) return false
        synchronized(lock) {
            plan = next
            dead = false
            stoppedBy = null
            endedBy = null
            endedAt = null
            lock.notifyAll()
        }
        return true
    }

    /**
     * Day 10 (docs/PLAY-NOW.md "Day 10: apps"; the web feed's `hold`): the app left with the film paused and parked the
     * session. Held, the feed fetches nothing, so no request revives the session out of sight (an encoder restart and
     * the screen's place taken again, for nothing). The fragment on its way is dropped and asked again later; waiting
     * loads keep waiting. `hold(false)` goes on.
     */
    fun hold(on: Boolean) {
        synchronized(lock) {
            held = on
            if (on) currentAbort?.abort()
            lock.notifyAll()
        }
    }

    val isHeld: Boolean get() = synchronized(lock) { held }

    /** Fails every waiting load (recovery gave up), so the player can report the problem. */
    fun failWaiters(error: IOException) {
        synchronized(lock) { for (i in waiters.keys.toList()) settleLocked(i, null, error) }
    }

    fun storedIndices(): Set<Int> = synchronized(lock) { have.toSet() }

    fun ranges(): List<ClosedFloatingPointRange<Double>> = synchronized(lock) { plan.ranges(have + hot.keys) }

    val storedCount: Int get() = synchronized(lock) { have.size }

    val complete: Boolean get() = synchronized(lock) { plan.fragments.indices.all { it in have } }

    val storageFull: Boolean get() = synchronized(lock) { full }

    val isDead: Boolean get() = synchronized(lock) { dead }

    /** Why the server stopped this feed's session, when it was for another screen ("account" or "share"), else null. */
    @Volatile var stoppedBy: String? = null
        private set

    /**
     * "encoder" when this feed's session ended because its encoder stopped (day 6), else null; [endedAt]: the film
     * time of the fragment it never wrote, where it stopped. Both set before `onDead`, cleared by [rebase].
     */
    @Volatile var endedBy: String? = null
        private set
    @Volatile var endedAt: Double? = null
        private set

    fun destroy() {
        synchronized(lock) {
            destroyed = true
            currentAbort?.abort()
            for (i in waiters.keys.toList()) settleLocked(i, null, FeedException("aborted"))
            hot.clear()
            hotBytes = 0
            lock.notifyAll()
        }
    }

    private fun release(waiter: Waiter) {
        synchronized(lock) {
            for ((i, list) in waiters.entries.toList()) {
                if (list.remove(waiter) && list.isEmpty()) waiters.remove(i)
            }
        }
    }

    private fun ensureLoaded() {
        synchronized(lock) { if (loaded) return }
        val stored = store?.let { s -> runCatching { s.touch(film, title); s.stored(film) }.getOrNull() }
        synchronized(lock) {
            if (loaded) return
            if (store != null && stored == null) full = true
            stored?.let { have += it.filter { i -> i in plan.fragments.indices } }
            loaded = true
        }
        if (!stored.isNullOrEmpty()) listener.onChange()
    }

    private fun readLocked(index: Int, init: Boolean): ByteArray? =
        hot[index]?.let { if (init) it.first else it.second }

    private fun rememberLocked(index: Int, init: ByteArray, media: ByteArray) {
        hot.remove(index)?.let { hotBytes -= it.first.size + it.second.size }
        hot[index] = init to media
        hotBytes += init.size + media.size
        val it = hot.entries.iterator()
        while (hotBytes > memCap && hot.size > 1 && it.hasNext()) {
            val (old, entry) = it.next()
            if (old == index) continue
            it.remove()
            hotBytes -= entry.first.size + entry.second.size
        }
    }

    private fun nextIndexLocked(): Int {
        // A dead session serves nothing; waiting loads continue once [rebase] brings a new one. A held one (parked)
        // asks nothing until hold(false).
        if (dead || held) return -1
        // The newest request first: after a seek, that is where the player waits.
        for (i in waiters.keys.reversed()) if (i !in have && i !in hot) return i
        var ahead = 0
        for (i in playhead until plan.size) {
            if (i in have) continue
            if (i in hot) { ahead++; continue }
            // Storage full or unavailable: keep only a short run ahead in memory.
            if (full && ahead * 6L * 1024 * 1024 >= memCap * 0.6) return -1
            return i
        }
        // Everything from the playhead to the end is stored: go back for what a seek skipped, so the whole film
        // ends up on the device. (One encoder restart per gap, only after the part ahead is safe.)
        if (!full) for (i in 0 until minOf(playhead, plan.size)) if (i !in have && i !in hot) return i
        return -1
    }

    private fun settleLocked(index: Int, result: Pair<ByteArray, ByteArray>?, error: IOException?) {
        for (w in waiters.remove(index) ?: return) {
            if (result != null) w.result = (if (w.init) result.first else result.second).copyOf()
            else w.error = error ?: FeedException("aborted")
            w.latch.countDown()
        }
    }

    private fun download(url: String, abort: Abort): ByteArray {
        var attempt = 0
        while (true) {
            if (abort.aborted) throw FeedException("aborted")
            val response = try {
                fetcher.get(url, abort)
            } catch (e: IOException) {
                if (abort.aborted) throw FeedException("aborted")
                abort.sleep(backoff(attempt++)) // the link dropped: try again
                continue
            }
            when (response.code) {
                in 200..299 -> return response.body ?: ByteArray(0)
                404 -> throw FeedException("Playback session has ended", 404, response.stopped?.takeIf { it.isNotBlank() },
                    response.ended?.takeIf { it.isNotBlank() })
                502, 503, 504 -> {
                    // Still preparing: wait as long as the server asks (at most 10 s).
                    val after = response.retryAfterSeconds?.takeIf { it.isFinite() && it >= 0 }
                    abort.sleep(((after ?: 1.0).coerceAtMost(10.0) * 1000).toLong())
                }
                else -> throw FeedException("Fragment failed (${response.code})", response.code)
            }
        }
    }

    private fun pump() {
        ensureLoaded()
        while (true) {
            val index: Int
            val fragment: Fragment
            val abort = Abort()
            synchronized(lock) {
                while (!destroyed && nextIndexLocked() < 0) lock.wait()
                if (destroyed) return
                index = nextIndexLocked()
                fragment = plan.fragments[index]
                current = index
                currentAbort = abort
            }
            try {
                val init = download(fragment.init, abort)
                val media = download(fragment.media, abort)
                synchronized(lock) {
                    fetched++
                    bytesFetched += init.size + media.size
                    rememberLocked(index, init, media)
                    settleLocked(index, init to media, null)
                }
                val keep = synchronized(lock) { store != null && !full && !destroyed }
                if (keep) {
                    val ok = runCatching { store!!.write(film, index, init, media) }.getOrDefault(false)
                    synchronized(lock) { if (ok) have += index else full = true }
                }
                listener.onChange()
            } catch (e: FeedException) {
                var died = false
                synchronized(lock) {
                    if (destroyed) return
                    when {
                        e.status == 404 -> {
                            died = !dead
                            dead = true
                            if (died) {
                                stoppedBy = e.stopped
                                endedBy = e.ended
                                endedAt = if (e.ended != null) fragment.start else null
                            }
                        }
                        e.message != "aborted" -> {
                            settleLocked(index, null, e) // the player's loader reports it; the feed moves on
                            if (waiters.isEmpty()) playhead = maxOf(playhead, index + 1)
                        }
                    }
                }
                if (died) listener.onDead()
            } finally {
                synchronized(lock) {
                    current = -1
                    currentAbort = null
                }
            }
        }
    }
}
