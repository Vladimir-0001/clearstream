package com.clearstream.android.api

import com.clearstream.android.greedy.Abort
import com.clearstream.android.greedy.Fetcher
import com.clearstream.android.greedy.HttpResult
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.decodeFromJsonElement
import kotlinx.serialization.json.jsonObject
import okhttp3.ConnectionPool
import okhttp3.Cookie
import okhttp3.CookieJar
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import java.io.IOException
import java.net.URLEncoder
import java.util.concurrent.TimeUnit

/**
 * An HTTP error from the server. [status] 0 means the server could not be reached. [stopped]: a playlist 404's
 * `X-Clearstream-Stopped` (another screen took the session's place; [ApiClient.text], day-7 review), else null.
 * [takeBack] (day 8): the screen limit's 409, its message the server's words for which screen took this one's place
 * (`/screens/taken`), so the card offers "Play here instead" (PlaybackController.takeBack).
 */
class ApiException(
    val status: Int,
    message: String,
    val retryAfterSeconds: Double? = null,
    val stopped: String? = null,
    val takeBack: Boolean = false,
    /** Day 22: the answer's `reason` ("disk" on a 503 the NAS's disk held up), else null. */
    val reason: String? = null,
) : IOException(message)

/** Day 19: [ApiClient.healthz]'s answer, the web probe's "ok" / "nas" / "down" / "late" (app.js `probeLink`). */
enum class Reach { OK, NAS, DOWN, LATE }

/** Where cookies live between app starts (SharedPreferences on the device, a map in tests). */
interface CookieStore {
    fun load(): List<String>
    fun save(cookies: List<String>)
}

class MemoryCookieStore : CookieStore {
    private var saved: List<String> = emptyList()
    override fun load() = saved
    override fun save(cookies: List<String>) { saved = cookies }
}

/**
 * Keeps the server's session cookie across requests and app restarts: `__Host-cs_session` over https (day 9), and
 * `cs_session` over plain http and from older servers. Keyed by domain and name, so the server's deletions of the plain
 * name (sent with the new cookie) never take the `__Host-` one (`HostCookieTest`).
 */
class PersistentCookieJar(private val store: CookieStore) : CookieJar {
    private val cookies = mutableMapOf<String, Cookie>()
    private var loaded = false

    @Synchronized private fun ensure(url: HttpUrl) {
        if (loaded) return
        loaded = true
        for (line in store.load()) {
            val domain = line.substringBefore('\t')
            val raw = line.substringAfter('\t')
            val base = "https://$domain/".toHttpUrlOrNull() ?: url
            Cookie.parse(base, raw)?.let { cookies[it.domain + "|" + it.name] = it }
        }
    }

    @Synchronized override fun saveFromResponse(url: HttpUrl, cookies: List<Cookie>) {
        ensure(url)
        for (c in cookies) {
            val key = c.domain + "|" + c.name
            if (c.expiresAt < System.currentTimeMillis()) this.cookies.remove(key) else this.cookies[key] = c
        }
        persist()
    }

    @Synchronized override fun loadForRequest(url: HttpUrl): List<Cookie> {
        ensure(url)
        val now = System.currentTimeMillis()
        return cookies.values.filter { it.expiresAt > now && it.matches(url) }
    }

    @Synchronized fun clear() {
        cookies.clear()
        loaded = true
        persist()
    }

    /** Day 22: forgets the cookies [named] picks (a TV's Sign out forgets the session, never the jar of its people). */
    @Synchronized fun forget(named: (String) -> Boolean) {
        val url = "https://localhost/".toHttpUrlOrNull()
        if (url != null) ensure(url)
        cookies.keys.removeAll { named(it.substringAfter('|')) }
        persist()
    }

    private fun persist() {
        // Cookie.toString() drops "secure" only for http cookies; we store the domain beside it to re-parse.
        store.save(cookies.values.filter { it.persistent }.map { it.domain + "\t" + it.toString() })
    }
}

/**
 * The Clearstream API. Auth is the session cookie from `POST /api/auth/login` plus `X-CSRF-Token` on
 * state-changing requests. When the session has expired (sessions last 12 h by default), [reauthenticate]
 * signs in again with the saved credentials and the request is retried once. A mutation's 403 first asks
 * `/api/auth/session` for this sign-in's own CSRF token (day-8 review), so a stale token costs no new sign-in.
 */
class ApiClient(
    baseUrl: String,
    cookieStore: CookieStore,
    var reauthenticate: (suspend () -> Boolean)? = null,
    clientBuilder: OkHttpClient.Builder = OkHttpClient.Builder(),
    userAgent: String = agentFor("0", "", ""),
) {
    val json = Json { ignoreUnknownKeys = true; coerceInputValues = true; explicitNulls = false }
    val cookies = PersistentCookieJar(cookieStore)
    val http: OkHttpClient = clientBuilder
        .cookieJar(cookies)
        // D9-7: OkHttp said "okhttp/4.12.0", which names no system, so the server called this app "Browser" (with
        // the login's `app` flag: "Clearstream app"). A request that names its own agent (ExoPlayer's) keeps it.
        .addInterceptor { chain ->
            val req = chain.request()
            chain.proceed(if (req.header("User-Agent") != null) req else req.newBuilder().header("User-Agent", userAgent).build())
        }
        // Day 11: every answer from the server says its time (`Date`): the clock for a save's `observed_at` before the
        // first `server_time` of a run (ServerClock). Only the server's own answers (not artwork from elsewhere).
        .addInterceptor { chain ->
            val response = chain.proceed(chain.request())
            if (response.request.url.host == this.baseUrl.toHttpUrlOrNull()?.host) {
                ServerClock.fromDate(response.headers.getDate("Date")?.time, response.sentRequestAtMillis, response.receivedResponseAtMillis)
                    ?.let { dateClock = ServerClock.Anchor.of(it) } // D11-9: follows a change of this device's clock
            }
            response
        }
        .connectTimeout(10, TimeUnit.SECONDS)
        .readTimeout(90, TimeUnit.SECONDS) // a converting fragment can take a while on a busy NAS
        .retryOnConnectionFailure(true)
        .build()

    @Volatile var baseUrl: String = normalizeBase(baseUrl)

    /**
     * Day 11 (docs/PLAY-NOW.md "Day 11: apps"): the server's clock minus this device's (s), from the `Date` header of
     * its last answer, or null before any. The player stamps saves with it until a `server_time` arrives (R10-4).
     */
    val dateOffset: Double? get() = dateClock?.offset()

    @Volatile private var dateClock: ServerClock.Anchor? = null

    @Volatile var csrf: String? = null
    @Volatile var username: String? = null

    fun url(path: String): String = if (path.startsWith("http://") || path.startsWith("https://")) path
    else baseUrl.trimEnd('/') + "/" + path.trimStart('/')

    // ----- Auth

    suspend fun session(): SessionInfo = get<SessionInfo>("/api/auth/session", retryAuth = false).also { remember(it) }

    suspend fun login(user: String, password: String): SessionInfo {
        val body = json.encodeToString(LoginBody.serializer(), LoginBody(user, password, app = true))
        val info = request("POST", "/api/auth/login", body, retryAuth = false, csrfHeader = false)
            .let { json.decodeFromString(SessionInfo.serializer(), it) }
        remember(info)
        return info
    }

    suspend fun logout() {
        runCatching { request("POST", "/api/auth/logout", "", retryAuth = false) }
        cookies.clear()
        csrf = null
        username = null
    }

    /**
     * Day 22: signs this person out of this device and forgets only the session cookie. A TV's jar (`cs_tv`, the other
     * people who linked it, which only `/api/auth/tv/` reads) stays: Sign out on a TV takes one person off it.
     */
    suspend fun logoutPerson() {
        runCatching { request("POST", "/api/auth/logout", "", retryAuth = false) }
        cookies.forget { it.endsWith("_session") }
        csrf = null
        username = null
    }

    /** Day 22 (tv/Who.kt): a code for the code sign-in. Never signs in again with a password. */
    suspend fun deviceStart(client: String): DeviceStart = json.decodeFromString(
        request("POST", "/api/auth/device/start", json.encodeToString(DeviceStartBody.serializer(), DeviceStartBody(client)),
            retryAuth = false, csrfHeader = false))

    /** One poll of a code: its status, the session when approved (the cookie came with it), the 503's reason. */
    suspend fun devicePoll(deviceCode: String): com.clearstream.android.tv.DeviceLink.Answer = try {
        val text = request("POST", "/api/auth/device/poll", json.encodeToString(DevicePollBody.serializer(), DevicePollBody(deviceCode)),
            retryAuth = false, csrfHeader = false)
        val s = json.decodeFromString(DeviceSession.serializer(), text)
        if (s.authenticated) { csrf = s.csrfToken; username = s.username }
        com.clearstream.android.tv.DeviceLink.Answer(200, s)
    } catch (e: ApiException) {
        com.clearstream.android.tv.DeviceLink.Answer(e.status, reason = e.reason)
    }

    /** Day 22: the people who linked this TV, in link order (no session needed; never a password sign-in). */
    suspend fun tvPeople(): List<TvPerson> = get<TvPeople>("/api/auth/tv/people", retryAuth = false).people

    /** Day 22: makes [id]'s TV session this device's session (the server sets the cookie); 404 when they're gone. */
    suspend fun tvSwitch(id: Long): SessionInfo {
        val info = json.decodeFromString(SessionInfo.serializer(),
            request("POST", "/api/auth/tv/switch", json.encodeToString(TvSwitchBody.serializer(), TvSwitchBody(id)),
                retryAuth = false, csrfHeader = false))
        remember(info)
        return info
    }

    private fun remember(info: SessionInfo) {
        if (info.authenticated) {
            csrf = info.csrfToken
            username = info.username
        }
    }

    // ----- Browsing

    suspend fun continueWatching(): List<ContinueItem> = get("/api/playback")

    /** Day 17: next episodes not on the NAS for this account (docs/EPISODES.md "Day 16"); an older server answers 404. */
    suspend fun nextUp(): List<NextUp> = get("/api/playback/next-up")

    suspend fun library(q: String = "", kind: String? = null, sort: String = "recent", page: Int = 1, pageSize: Int = 48): LibraryPage =
        get("/api/library?" + query("q" to q, "kind" to kind, "sort" to sort, "page" to "$page", "page_size" to "$pageSize"))

    /**
     * D9-10: the whole library, a page of 100 at a time (the TV web app's `loadLibrary`), for the search's catalog
     * hits the library holds under another name. At most 50 pages.
     */
    suspend fun wholeLibrary(): List<LibraryItem> {
        val items = mutableListOf<LibraryItem>()
        for (page in 1 until 50) {
            val next = library(page = page, pageSize = 100)
            items += next.items
            if (items.size >= next.total || next.items.isEmpty()) break
        }
        return items
    }

    /** D9-10: catalog titles of [kind] ("movie" or "series") for the words [q], as the TV web app's search asks. */
    suspend fun catalog(kind: String, q: String): List<Title> =
        get<CatalogPage>("/api/entertainment/catalog?" + query("kind" to kind, "q" to q)).items

    // Day 23 (getplay/GetPlay.kt, docs/PLAY-NOW.md "Day 23: Get & play on Android"): the web's Get & play routes.

    /** The release lookup as Play asks it (`play=true`: never queued behind the server-wide cap). */
    suspend fun releases(kind: String, id: String, season: Int?, episode: Int?, wait: Double, prefetch: Boolean = false): Releases =
        get("/api/entertainment/releases/$kind/$id?" + query("season" to season?.toString(), "episode" to episode?.toString(),
            "wait" to "$wait", "play" to "true".takeIf { !prefetch }, "prefetch" to "true".takeIf { prefetch }))

    /**
     * [hashes]: the copies this press started or joined; [wait] with [since]: held until the answer changes. A press's
     * wait asks as the web's Play wait does (`plan=true`, docs/GET-AND-PLAY.md "December 25: a TV press is raced"), so
     * the server races a slow copy (app/race.py) and a winner stands in under the press's hash.
     */
    suspend fun availability(kind: String, id: String, hashes: Set<String> = emptySet(), wait: Double = 0.0, since: String? = null): Availability =
        get("/api/entertainment/availability/$kind/$id?" + query("hashes" to hashes.joinToString(",").takeIf { it.isNotEmpty() },
            "wait" to "$wait".takeIf { wait > 0 && since != null }, "since" to since.takeIf { wait > 0 },
            "plan" to "true".takeIf { hashes.isNotEmpty() }))

    suspend fun fromResult(r: Release): Submitted = json.decodeFromString(request("POST", "/api/torrents/from-result",
        json.encodeToString(FromResultBody.serializer(),
            FromResultBody(r.provider, r.torrentUrl, if (r.torrentUrl != null) null else r.magnetUrl, r.title, attestRights = true))))

    /** cancel, keep, resume or front: Play's calls on a copy (routers/torrents.py), each refused unless allowed. */
    suspend fun torrentCall(hash: String, call: String) { request("POST", "/api/torrents/$hash/$call", "") }

    suspend fun setReadyAhead(enabled: Boolean) {
        request("PUT", "/api/ready-ahead", json.encodeToString(ReadyAheadBody.serializer(), ReadyAheadBody(enabled, enabled)))
    }

    suspend fun watchlist(): List<Title> = get("/api/entertainment/watchlist")

    suspend fun setWatchlist(kind: String, id: String, saved: Boolean) {
        request(if (saved) "PUT" else "DELETE", "/api/entertainment/watchlist/$kind/$id", if (saved) "" else null)
    }

    suspend fun seriesEpisodes(titleId: String): SeriesEpisodes = get("/api/library/series/$titleId/episodes")

    suspend fun title(kind: String, id: String): Title = get("/api/entertainment/title/$kind/$id")

    suspend fun media(mediaId: Long): MediaItem = get("/api/media/$mediaId")

    suspend fun display(mediaId: Long): Display = get("/api/media/$mediaId/display")

    suspend fun health(mediaId: Long): Health = get("/api/media/$mediaId/health")

    /**
     * Day 19 (docs/PLAY-NOW.md "Day 19: apps", item 3): where this file's closing credits start (s), or null when the
     * server found none, can't say (a file still downloading, no probe) or is older than the route. The first ask samples
     * the file's end on the NAS (a few seconds); later ones are answered from its cache. Never throws.
     */
    suspend fun credits(mediaId: Long): Double? =
        runCatching { get<Credits>("/api/media/$mediaId/credits").start?.takeIf { it.isFinite() } }.getOrNull()

    /**
     * Native credits (docs/NATIVE-CREDITS.md): the server's whole answer, so the player can tell "none found"
     * ([com.clearstream.android.player.EndCard.creditsTerminal]) from "not known yet"; null when the request failed
     * (asked again). Never throws.
     */
    suspend fun creditsAnswer(mediaId: Long): Credits? = runCatching {
        val answer = json.parseToJsonElement(request("GET", "/api/media/$mediaId/credits", null)).jsonObject
        json.decodeFromJsonElement<Credits>(answer).copy(verdict = "guess" in answer)
    }.getOrNull()

    suspend fun subtitles(mediaId: Long): List<SubtitleTrack> = get("/api/media/$mediaId/subtitles")

    fun subtitleUrl(mediaId: Long, track: String) = url("/api/media/$mediaId/subtitles/$track.vtt")

    fun posterUrl(media: MediaItem) =
        url("/api/media/${media.id}/${if (media.hasPoster) "poster" else "thumbnail"}?v=${media.mtime}")

    // ----- Playback

    /**
     * [play] (day 27 review M1): the player asks, after a press. Then a file whose start isn't on the NAS yet resumes
     * its paused download; a prefetch (a look) leaves it paused.
     */
    suspend fun playbackInfo(mediaId: Long, hevc: Boolean, play: Boolean = false): PlaybackInfo =
        get(playbackInfoPath(mediaId, hevc, play))

    fun playbackInfoPath(mediaId: Long, hevc: Boolean, play: Boolean = false): String =
        "/api/media/$mediaId/playback-info" + listOfNotNull("hevc=true".takeIf { hevc }, "play=1".takeIf { play })
            .joinToString("&").let { if (it.isEmpty()) "" else "?$it" }

    suspend fun warm(mediaId: Long) { runCatching { request("POST", "/api/media/$mediaId/warm", "") } }

    suspend fun position(mediaId: Long): Position = get("/api/playback/$mediaId")

    /** [observedAt] (D9-3): an unsent point's time in the server's clock, so a newer one there wins; null for now. */
    suspend fun savePosition(mediaId: Long, position: Double, duration: Double, observedAt: Double? = null) {
        if (duration <= 0) return
        val body = json.encodeToString(SavePosition.serializer(), SavePosition(position.coerceIn(0.0, duration), duration, observedAt))
        request("PUT", "/api/playback/$mediaId", body)
    }

    suspend fun dismissContinue(mediaId: Long) { request("DELETE", "/api/playback/$mediaId", null) }

    /** Day 17 apps 2: Undo for [dismissContinue] (the web's Undo): the title is listed in Continue watching again. */
    suspend fun restoreContinue(mediaId: Long) { request("POST", "/api/playback/$mediaId/restore", null) }

    /** Day 7: the damage card's spot, recorded in library health (the title page then warns). Never throws. */
    suspend fun reportDamaged(mediaId: Long, report: DamageReport) {
        runCatching { request("POST", "/api/media/$mediaId/diagnostic", json.encodeToString(DamageReport.serializer(), report)) }
    }

    /** Day 8: the first picture of a viewing, counted with the other clients' starts. Never throws. */
    suspend fun reportStart(mediaId: Long, report: StartReport) {
        runCatching { request("POST", "/api/media/$mediaId/diagnostic", json.encodeToString(StartReport.serializer(), report)) }
    }

    /**
     * Day 8 (the screen limit's card): which of this account's other screens took this sign-in's place, or null when
     * the server can't say (none recorded, an older server, a failed ask). Never throws.
     */
    suspend fun screenTaken(): ScreenTaken? = runCatching { get<ScreenTaken>("/api/media/screens/taken") }.getOrNull()
        ?.takeIf { !it.text.isNullOrBlank() }

    /**
     * Day 8: "Play here instead" (`POST /api/media/screens/take-back`, CSRF): this sign-in's next start within a minute
     * takes the place of the screen that took its own. Throws [ApiException]; 409 when no screen holds its place now.
     * Day-8 review: never signs in again. The server keeps the place for the sign-in the card was about, so a new one
     * would get 409 and a plain limit card. A stale CSRF token is refreshed for the same sign-in ([exchange]); an
     * ended sign-in is a 401.
     */
    suspend fun takeBack() { request("POST", "/api/media/screens/take-back", "", signInAgain = false) }

    /**
     * Day 19 (docs/PLAY-NOW.md "Day 19: apps", item 1): is the NAS answering? `GET /healthz` (the server's liveness,
     * answered without a database or a disk), within [timeoutMs], with this app's cookies as its other requests (the
     * web's probe, day 16 review: a proxy that signs in by cookie). [Reach.OK] a 2xx, [Reach.NAS] another answer,
     * [Reach.DOWN] no connection (refused, no route, no name), [Reach.LATE] no answer in time. Never throws.
     * Day 19 Android fixes (D19-1, docs/PLAY-NOW.md "Day 19: Android fixes"): a new connection for every probe (a pool
     * that keeps none). The shared pool's connection was one uvicorn closes after its 5 s keep-alive, the probes' own
     * spacing, so every other probe failed on it at once and said [Reach.DOWN] ("Can't reach your NAS") while the NAS
     * answered. A fresh connection asks the question itself: can this device reach the NAS now?
     */
    suspend fun healthz(timeoutMs: Long = HEALTHZ_MS): Reach = withContext(Dispatchers.IO) {
        val quick = http.newBuilder().callTimeout(timeoutMs, TimeUnit.MILLISECONDS).retryOnConnectionFailure(false)
            .connectionPool(ConnectionPool(0, 1, TimeUnit.SECONDS)).build()
        try {
            quick.newCall(Request.Builder().url(url("/healthz")).header("Cache-Control", "no-store").build()).execute()
                .use { if (it.isSuccessful) Reach.OK else Reach.NAS }
        } catch (e: java.io.InterruptedIOException) {
            Reach.LATE // OkHttp's call timeout (and a read timeout): asked, no answer in time
        } catch (e: IOException) {
            Reach.DOWN
        }
    }

    /**
     * Starts the server's full-timeline VOD HLS session (`native_vod=true`). 503 carries Retry-After. Day 25: native VOD
     * asks for every soundtrack (`all_audio`); [HlsSession.audioTracks] says whether the session carries them.
     */
    suspend fun hlsSession(mediaId: Long, start: Double, audio: Int, hevc: Boolean, force: Boolean, vod: Boolean = true): HlsSession =
        get("/api/media/$mediaId/hls?" + query(
            "start" to "%.2f".format(java.util.Locale.ROOT, start), "audio" to "$audio",
            "hevc" to if (hevc) "true" else null, "force" to if (force) "true" else null,
            "native_vod" to if (vod) "true" else null, "all_audio" to if (vod) "true" else null,
        ))

    fun streamUrl(mediaId: Long) = url("/api/media/$mediaId/stream")

    suspend fun stopHls(session: String) { runCatching { request("DELETE", "/api/media/hls/$session", null) } }

    /**
     * Day 10 (docs/STREAMING.md "Day 9: closing without saying goodbye"): `POST /api/media/hls/{id}/park` (204, CSRF).
     * The NAS frees the native-VOD session's place, encoder and GPU at once and keeps it to revive at this app's next
     * request for it. Anything else (an event session, one already gone) is left alone, still 204. Never signs in
     * again: a sign-in that ended has no session to park. Never throws.
     */
    suspend fun parkHls(session: String) {
        runCatching { request("POST", "/api/media/hls/$session/park", "", signInAgain = false) }
    }

    /**
     * Asks after a running session: `GET /api/media/hls/{id}/stats`, with `playing=1` while the picture moves (the
     * playing heartbeat, day 3: the server then counts this screen as watching even when its fragments come from
     * storage, so a third screen stops a paused one rather than this). Returns the `X-Clearstream-Stopped` reason
     * when another screen took the session ("account" or "share"), else null: running, plainly ended, unreachable,
     * or a server before day 3 (it ignores `playing` and sends no header). Never throws.
     */
    suspend fun sessionStopped(session: String, playing: Boolean): String? = sessionBeat(session, playing).stopped

    /**
     * The same ask, with all it can say (day 6): [SessionBeat.stopped] as [sessionStopped]; [SessionBeat.ended] the
     * 404's `X-Clearstream-Ended` ("encoder": its encoder stopped after writing part of the film); [SessionBeat.audio]
     * a running session's `audio` ("other"/"silent": the conversion couldn't read the sound; native VOD says it only
     * here). All null when it can't tell (unreachable, an older server). Never throws.
     */
    suspend fun sessionBeat(session: String, playing: Boolean): SessionBeat = withContext(Dispatchers.IO) {
        runCatching {
            val path = "/api/media/hls/$session/stats" + if (playing) "?playing=1" else ""
            http.newCall(Request.Builder().url(url(path)).header("Accept", "application/json").build()).execute().use { r ->
                when {
                    r.code == 404 -> {
                        val stopped = r.header(STOPPED_HEADER)?.takeIf { it.isNotBlank() }
                        val ended = r.header(ENDED_HEADER)?.takeIf { it.isNotBlank() }
                        // D9-2: neither header: the server no longer has it (restarted), which the player renews.
                        SessionBeat(stopped = stopped, ended = ended, gone = stopped == null && ended == null)
                    }
                    r.isSuccessful -> SessionBeat(audio = runCatching {
                        json.decodeFromString<SessionStats>(r.body?.string() ?: "").audio?.takeIf { it.isNotBlank() }
                    }.getOrNull())
                    else -> SessionBeat()
                }
            }
        }.getOrDefault(SessionBeat())
    }

    /** The session playlist, which carries its own playback token. 503 while the server prepares it. */
    suspend fun text(url: String): String = withContext(Dispatchers.IO) {
        http.newCall(Request.Builder().url(url(url)).build()).execute().use { r ->
            if (!r.isSuccessful) throw ApiException(r.code, "HTTP ${r.code}", r.header("Retry-After")?.toDoubleOrNull(),
                r.header(STOPPED_HEADER)?.takeIf { it.isNotBlank() })
            r.body?.string() ?: ""
        }
    }

    /** Fragment downloads for the greedy feed: blocking, cancellable through [Abort]. */
    val fetcher = Fetcher { url, abort ->
        val call = http.newCall(Request.Builder().url(url(url)).build())
        abort.onAbort { call.cancel() }
        call.execute().use { r ->
            HttpResult(r.code, if (r.isSuccessful) r.body?.bytes() else null, r.header("Retry-After")?.toDoubleOrNull(),
                r.header(STOPPED_HEADER), r.header(ENDED_HEADER))
        }
    }

    // ----- Plumbing

    private suspend inline fun <reified T> get(path: String, retryAuth: Boolean = true): T =
        json.decodeFromString(request("GET", path, null, retryAuth))

    suspend fun request(
        method: String,
        path: String,
        body: String?,
        retryAuth: Boolean = true,
        csrfHeader: Boolean = true,
        signInAgain: Boolean = true,
    ): String = withContext(Dispatchers.IO) { exchange(method, path, body, retryAuth, csrfHeader, signInAgain) }

    private suspend fun exchange(
        method: String, path: String, body: String?, retryAuth: Boolean, csrfHeader: Boolean, signInAgain: Boolean,
    ): String {
        var attempt = 0
        while (true) {
            val req = Request.Builder().url(url(path)).header("Accept", "application/json")
            val payload: RequestBody? = when {
                body != null -> body.toRequestBody(JSON)
                method == "GET" || method == "DELETE" -> null
                else -> ByteArray(0).toRequestBody(null)
            }
            req.method(method, payload)
            val sent = if (method != "GET" && csrfHeader) csrf else null
            sent?.let { req.header("X-CSRF-Token", it) }
            val response = try {
                http.newCall(req.build()).execute()
            } catch (e: IOException) {
                throw ApiException(0, "Can't reach your Static server (${e.message ?: "network error"})")
            }
            val code = response.code
            val retryAfter = response.header("Retry-After")?.toDoubleOrNull()
            val text = response.use { it.body?.string() ?: "" }
            if (response.isSuccessful) return text
            if (retryAuth && attempt == 0) {
                attempt++
                // Day-8 review: a CSRF token from an older session, or none yet (the app started offline, so no
                // session() ran): ask this sign-in's own token first and retry with it, the same sign-in.
                if (code == 403 && method != "GET" && csrfHeader) {
                    val info = runCatching { session() }.getOrNull()
                    if (info?.authenticated == true && info.csrfToken != null && info.csrfToken != sent) continue
                    if (info?.authenticated == false && !signInAgain) throw ApiException(401, "Authentication required")
                }
                // Expired session (401), or a 403 the fresh token didn't explain: sign in again once.
                val reauth = reauthenticate
                if (signInAgain && (code == 401 || (code == 403 && method != "GET")) && reauth != null && reauth()) continue
            }
            throw ApiException(code, detail(text) ?: "HTTP $code", retryAfter, reason = field(text, "reason"))
        }
    }

    private fun field(text: String, name: String): String? =
        Regex("\"$name\"\\s*:\\s*\"([^\"]*)\"").find(text)?.groupValues?.get(1)

    private fun detail(text: String): String? = runCatching {
        Regex("\"detail\"\\s*:\\s*\"([^\"]*)\"").find(text)?.groupValues?.get(1)
    }.getOrNull()

    companion object {
        private val JSON = "application/json".toMediaType()

        /** [healthz]'s limit: the web's PROBE_MS (app.js). */
        const val HEALTHZ_MS = 3_000L

        /** On a 404 for a session the server stopped for another screen (day 3, PT-3): "account" or "share". */
        const val STOPPED_HEADER = "X-Clearstream-Stopped"

        /** On a 404 for a session whose encoder stopped after writing part of the film (day 5's server): "encoder". */
        const val ENDED_HEADER = "X-Clearstream-Ended"

        /**
         * D9-7: "Clearstream-Android/0.1.0 (Android 15; Pixel 6)", and "; TV" on a TV. The server's `client_name` finds
         * "Android" in it, and the app's sign-in is named "Clearstream app on Android" (the server can't tell a TV yet:
         * the "TV" mark is there for it). Never "Mozilla/…": the server's plain-http check (`_unproven_on_plain_http`)
         * asks that of browsers only, and this app sends no Origin or Referer.
         */
        fun agentFor(version: String, release: String, model: String, tv: Boolean = false): String {
            val details = listOf("Android" + if (release.isBlank()) "" else " $release", model.trim(), if (tv) "TV" else "")
                .filter { it.isNotBlank() }
            return "Clearstream-Android/$version (${details.joinToString("; ")})"
        }

        /** `nas.tailnet.ts.net:8450` → `https://nas.tailnet.ts.net:8450`; keeps an explicit http:// scheme. */
        fun normalizeBase(input: String): String {
            val t = input.trim().trimEnd('/')
            if (t.isEmpty()) return t
            return if (t.startsWith("http://") || t.startsWith("https://")) t else "https://$t"
        }

        /** Addresses to try for what the user typed: as typed when it has a scheme, else https then http. */
        fun candidates(input: String): List<String> {
            val t = input.trim().trimEnd('/')
            if (t.startsWith("http://") || t.startsWith("https://")) return listOf(t)
            return listOf("https://$t", "http://$t")
        }

        fun query(vararg pairs: Pair<String, String?>): String = pairs
            .filter { !it.second.isNullOrEmpty() }
            .joinToString("&") { "${it.first}=${URLEncoder.encode(it.second, "UTF-8")}" }
    }
}
