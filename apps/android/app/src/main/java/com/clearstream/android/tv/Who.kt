package com.clearstream.android.tv

import com.clearstream.android.api.TvPerson

/**
 * Day 22 (docs/PLAY-NOW.md "Day 22: Who's watching? on Android TV and Roku"): a shared living-room TV asks who is
 * watching before it shows anyone's Continue watching, as the TV web app does since day 20 (core.js `whoIdle`,
 * `whoStillHere`, `whoTiles`, `initialOf`, `personName`; the same rules, the same words). Each person links the TV once
 * with their own phone (the code sign-in). The server keeps their TV sessions in an HttpOnly cookie, the jar, which
 * this app's cookie jar keeps like the session cookie and which only `GET /api/auth/tv/people` and
 * `POST /api/auth/tv/switch` read. The TV remembers who it is watching as ([Kept]) and asks again when it opens or is
 * used after [IDLE_MS] unused, never in the player.
 */
object Who {
    /** The pick-up's own window (ROADMAP.md "Lead decisions"): a pause or a snack keeps the person; a new sitting asks. */
    const val IDLE_MS = 30 * 60_000L

    /** The person chosen on this TV, and the TV's last use (ms). */
    data class Kept(val user: String, val at: Long)

    /** Time to ask: nobody chosen, left [IDLE_MS] or longer, or a clock that went back more than a minute. */
    fun idle(kept: Kept?, nowMs: Long): Boolean = kept == null || nowMs - kept.at >= IDLE_MS || kept.at - nowMs > 60_000

    /** The person chosen here is still watching: the same account, used within [IDLE_MS]. */
    fun stillHere(kept: Kept?, user: String?, nowMs: Long): Boolean =
        !user.isNullOrEmpty() && kept != null && kept.user == user && !idle(kept, nowMs)

    /** A tile: [id] null for the account signed in now when the server doesn't list it (a password sign-in). */
    data class Tile(val id: Long?, val name: String, val current: Boolean)

    data class Tiles(val tiles: List<Tile>, val focus: Int)

    /**
     * The server's people in link order, then the account signed in now when the server doesn't list it. [focus]: the
     * last person chosen here, else the one signed in now, else the first.
     */
    fun tiles(people: List<TvPerson>?, signedIn: String?, last: String?): Tiles {
        val tiles = (people ?: emptyList()).filter { it.name.isNotEmpty() }.map { Tile(it.id, it.name, it.current) }.toMutableList()
        fun named(n: String?) = tiles.indexOfFirst { it.name == n }
        if (!signedIn.isNullOrEmpty() && tiles.none { it.current } && named(signedIn) < 0) tiles += Tile(null, signedIn, true)
        var focus = if (last != null) named(last) else -1
        if (focus < 0) focus = tiles.indexOfFirst { it.current }
        return Tiles(tiles, maxOf(0, focus))
    }

    /** The big letter on a person's tile. */
    fun initialOf(name: String?): String {
        val s = (name ?: "").replace(Regex("^[^0-9A-Za-zÀ-￿]+"), "")
        return if (s.isEmpty()) "?" else s.substring(0, 1).uppercase()
    }

    /** "Sbx member" for "sbx-member", "Quill" for "quill": only the words on the screen change, never the account. */
    fun personName(name: String?): String {
        val s = (name ?: "").replace(Regex("[-_.]+"), " ").replace(Regex("\\s+"), " ").trim()
        return if (s.isEmpty()) "" else s.substring(0, 1).uppercase() + s.substring(1)
    }

    /** The toast when a picked person's TV session is gone (Settings → Devices on their phone, a password reset…). */
    fun goneWords(name: String): String = "${personName(name)} isn’t on this TV any more."

    /** Signing in again with the saved password is only for its own account (null: saved before day 22, the same). */
    fun samePerson(passwordUser: String?, user: String): Boolean = passwordUser == null || passwordUser.equals(user, ignoreCase = true)

    /** Settings → Sign out's line. */
    fun signOutWords(name: String?): String = "Takes ${personName(name).ifEmpty { "you" }} off this TV"

    // ----- Day 22 review fixes (docs/PLAY-NOW.md "Day 22", "Review fixes"): the start and the waking key, as rules.
    // Review A1: a TV that opened before Tailscale or the NAS answered was signed in as nobody; after 30 minutes its
    // first key asked Who's watching?, which had no tile to offer, so nobody was chosen and every key (Back too) was
    // eaten as a wake from then on.

    /** What a TV's start shows (AppModel.tvStart). */
    enum class Start { HOME, ASK, SIGN_IN }

    /**
     * [reached]: the NAS answered the session ask, signed in as [user] (null: not). Unreached: Home with what loads, as
     * before, when this TV has a saved password or a person chosen. Reached: Home for the person chosen here within
     * [IDLE_MS], else Who's watching? (then the saved password, then the sign-in form).
     */
    fun start(reached: Boolean, user: String?, kept: Kept?, hasPassword: Boolean, nowMs: Long): Start = when {
        !reached -> if (hasPassword || kept != null) Start.HOME else Start.SIGN_IN
        stillHere(kept, user, nowMs) -> Start.HOME
        else -> Start.ASK
    }

    /** Who an unreached start watches as: the account saved here, else the person chosen here (review A1). */
    fun offlineUser(saved: String?, kept: Kept?): String? =
        saved?.takeIf { it.isNotEmpty() } ?: kept?.user?.takeIf { it.isNotEmpty() }

    /** Time to ask again (AppModel.whoDue): signed in, nothing asked, not in the player, somebody chosen and left. */
    fun due(signedIn: Boolean, shown: Boolean, inPlayer: Boolean, kept: Kept?, nowMs: Long): Boolean =
        signedIn && !shown && !inPlayer && kept != null && idle(kept, nowMs)

    /**
     * Who's watching?'s tiles, or null when there is nobody to offer. The account signed in now is the client's, else,
     * while [signedIn], the one saved here ([saved]: an unreached start, or a password TV the server lists nobody for).
     */
    fun offer(listed: List<TvPerson>?, current: String?, saved: String?, signedIn: Boolean, last: String?): Tiles? {
        val now = current?.takeIf { it.isNotEmpty() } ?: saved?.takeIf { signedIn && it.isNotEmpty() }
        return tiles(listed, now, last).takeIf { it.tiles.isNotEmpty() }
    }

    /** A picked tile that carries on as the account signed in now (no switch): the server's current, or ours unlisted. */
    fun carriesOn(tile: Tile, current: String?): Boolean = tile.current && (tile.name == current || tile.id == null)

    /** A key on a TV (MainActivity.dispatchKeyEvent). */
    enum class Key { WAKE, USE, ASKING }

    /**
     * [due]: the key only wakes the TV (eaten; Who's watching? comes up). On Who's watching? itself ([shown]) a key is
     * not use (review A3: browsing the tiles kept the last person's time fresh). Else it is use.
     */
    fun key(due: Boolean, shown: Boolean): Key = when {
        due -> Key.WAKE
        shown -> Key.ASKING
        else -> Key.USE
    }
}

/**
 * What the TV remembers between starts: [Who.Kept]. [touch] marks use (a key, or the player open every minute), written
 * at most every 15 s, and only once somebody was chosen, as the TV web app's `who.touch`.
 */
class WhoMemory(private val read: () -> Who.Kept?, private val write: (Who.Kept?) -> Unit) {
    fun kept(): Who.Kept? = read()

    fun chose(user: String?, nowMs: Long) = write(user?.takeIf { it.isNotEmpty() }?.let { Who.Kept(it, nowMs) })

    fun touch(user: String?, nowMs: Long) {
        val kept = read() ?: return
        if (!user.isNullOrEmpty() && nowMs - kept.at > 15_000) write(Who.Kept(user, nowMs))
    }
}

/**
 * The key that woke a TV left [Who.IDLE_MS] (it only puts up Who's watching?): its repeats and its release are eaten
 * too, so a held OK on Home doesn't then pick the focused tile on its release, and a held arrow doesn't run along the
 * tiles. The next key press is the person's own.
 */
class WakeKey {
    private var code: Int? = null

    fun woke(keyCode: Int) { code = keyCode }

    /** True when this event belongs to the waking press (and is eaten). */
    fun eats(keyCode: Int, keyDown: Boolean, repeat: Int): Boolean {
        val held = code ?: return false
        if (keyCode != held) return false
        if (keyDown && repeat == 0) { code = null; return false } // a fresh press of the same key is the person's
        if (!keyDown) code = null
        return true
    }
}

/**
 * The code sign-in's poll (`POST /api/auth/device/poll`), as core.js `pollDeviceLogin`: every [intervalS] until
 * the code's [expiresInS] runs out. 200 is the session; 410/404 expired; 403 declined on the phone. Any other answer
 * (428 waiting, 429 too fast, 503) goes on; [onBusy] says whether the last one was the NAS's disk (503 "disk").
 */
object DeviceLink {
    sealed interface Result {
        data class Ok(val session: com.clearstream.android.api.DeviceSession) : Result
        data object Denied : Result
        data object Expired : Result
        data object Cancelled : Result
    }

    data class Answer(val status: Int, val session: com.clearstream.android.api.DeviceSession? = null, val reason: String? = null)

    suspend fun poll(
        post: suspend () -> Answer, intervalS: Int, expiresInS: Int, cancelled: () -> Boolean,
        onBusy: (Boolean) -> Unit = {}, now: () -> Long = System::currentTimeMillis,
        wait: suspend (Long) -> Unit = { kotlinx.coroutines.delay(it) },
    ): Result {
        val deadline = now() + expiresInS.coerceAtLeast(1) * 1000L
        while (now() < deadline) {
            if (cancelled()) return Result.Cancelled
            val a = runCatching { post() }.getOrElse { Answer(0) }
            if (cancelled()) return Result.Cancelled
            if (a.status == 200 && a.session?.authenticated == true) return Result.Ok(a.session)
            if (a.status == 410 || a.status == 404) return Result.Expired
            if (a.status == 403) return Result.Denied
            onBusy(a.status == 503 && a.reason == "disk")
            wait(intervalS.coerceAtLeast(1) * 1000L)
        }
        return Result.Expired
    }
}
