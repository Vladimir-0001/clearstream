package com.clearstream.android.player

import com.clearstream.android.api.Position

/**
 * Where a film was, seen at [at] (this device's clock, epoch seconds). [blind] (D11-2, [StartPoint]): seen in a viewing
 * whose start didn't know the server's point; it never replaces a server point further on ([StartPoint.overwrites]).
 */
data class Point(val position: Double, val duration: Double, val at: Double, val blind: Boolean = false)

/** Where [Unsent] keeps its points: SharedPreferences on the device, a map in tests. */
interface PointStore {
    fun read(): Map<String, String>
    fun write(key: String, value: String?)
}

class MemoryPointStore : PointStore {
    private val saved = HashMap<String, String>()
    @Synchronized override fun read(): Map<String, String> = HashMap(saved)
    @Synchronized override fun write(key: String, value: String?) { if (value == null) saved.remove(key) else saved[key] = value }
}

/**
 * Day 9 Android fixes (D9-3, docs/PLAY-NOW.md "Day 9: Android fixes"): progress the server didn't get. A save that
 * failed (the NAS unreachable, a restart, a disk stall) was dropped, so a film watched from the device's store while
 * the server was away resumed where the server last heard. Every save is kept here first, per account and file, and
 * forgotten once the server has it; what's left goes up when the server answers again ([PlaybackController.sendUnsent])
 * with the time it was seen (`observed_at`), so a newer point from another screen wins on the server. The TV web app
 * does the same with its `resume:` checkpoint (apps/tv-web, `writeCheckpoint`/`flush`, `CS.pickProgress`).
 */
class Unsent(private val store: PointStore) {
    private fun key(account: String, media: Long) = "$account|$media"

    fun keep(account: String, media: Long, point: Point) =
        store.write(key(account, media), "${point.position},${point.duration},${point.at}" + if (point.blind) ",1" else "")

    fun get(account: String, media: Long): Point? = parse(store.read()[key(account, media)])

    /** [point] reached the server (or never will: the file is gone): forget it, unless a newer one was kept since. */
    fun sent(account: String, media: Long, point: Point) {
        val kept = get(account, media) ?: return
        if (kept.at <= point.at) store.write(key(account, media), null)
    }

    /** This account's unsent points, oldest first. */
    fun all(account: String): List<Pair<Long, Point>> = store.read().mapNotNull { (k, v) ->
        if (k.substringBeforeLast('|') != account) return@mapNotNull null
        val media = k.substringAfterLast('|').toLongOrNull() ?: return@mapNotNull null
        parse(v)?.let { media to it }
    }.sortedBy { it.second.at }

    companion object {
        private fun parse(v: String?): Point? {
            val parts = v?.split(',')?.mapNotNull { it.toDoubleOrNull() } ?: return null
            if (parts.size != 3 && parts.size != 4) return null
            return Point(parts[0], parts[1], parts[2], blind = parts.getOrNull(3) == 1.0)
        }

        /**
         * Where a file resumes: this device's unsent [local] point when it is newer than the [server]'s, else the
         * server's (CS.pickProgress's rule). [offset]: the server's clock minus this device's, in seconds ([nowSec] is
         * this device's). A local point from the future (a clock set wrong) or over a week old doesn't win. D11-2: nor
         * does a blind one behind the server's ([StartPoint.overwrites]).
         */
        fun newer(server: Position?, local: Point?, offset: Double, nowSec: Double): Position? {
            local ?: return server
            val serverNow = nowSec + offset
            val stamp = local.at + offset
            val valid = local.duration > 0 && local.position >= 0 && local.position <= local.duration
            if (!valid || stamp <= (server?.updatedAt ?: 0.0) || stamp > serverNow + 60 || stamp < serverNow - 7 * 86400) return server
            if (!StartPoint.overwrites(server, local)) return server
            return Position(local.position, local.duration, stamp)
        }

        /**
         * Whether a failed save is worth keeping: anything but the server's refusal of this point (404: the file gone;
         * 422: not a point it takes). On the emulator a request held through a frozen server came back 400 (its body
         * cut off), and dropping on that lost the point; a point kept by mistake ends at a week ([stale]).
         */
        fun keepAfter(status: Int): Boolean = status != 404 && status != 422

        /** Over a week old: no longer sent, and no longer a resume point ([newer]). */
        fun stale(point: Point, nowSec: Double): Boolean = point.at < nowSec - 7 * 86400
    }
}
