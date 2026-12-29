package com.clearstream.android.shell

import android.view.KeyEvent
import com.clearstream.android.BuildConfig

/*
 * Day 26 (apps/android/README.md "Day 26: the TV app is the web TV app"): the Android TV entry is a full-screen WebView
 * around the server's own TV app at SERVER/tv/ (apps/tv-web), as the Samsung and LG launchers are. This file is the
 * shell's logic without Android views, so JVM tests cover it (shell/TvShellTest).
 */

/** The server address: asked once, remembered, and the page the shell opens on it. */
object ShellAddress {
    /** Empty in public TV builds. A suggestion is never a connection without a press. */
    val SUGGESTION = BuildConfig.TV_SUGGESTION

    private val VALID = Regex("^https?://[^/\\s?#]+(/[^\\s?#]*)?$", RegexOption.IGNORE_CASE)

    /** The launcher's rule (apps/tv-web/launcher/launcher.js `normalize`): `192.168.1.11:8002/tv/` → `http://192.168.1.11:8002`. */
    fun normalize(text: String): String? {
        var s = text.trim()
        if (s.isEmpty()) return null
        if (!Regex("^https?://", RegexOption.IGNORE_CASE).containsMatchIn(s)) s = "http://$s"
        s = s.trimEnd('/').replace(Regex("/tv$", RegexOption.IGNORE_CASE), "").trimEnd('/')
        if (!VALID.matches(s)) return null
        // As the WebView reports URLs (lowercase scheme and host, no default port), or onServer never matches a page
        // and a working page is blanked as "isn't answering" (review of #146)
        val m = PARTS.matchEntire(s) ?: return null
        val scheme = m.groupValues[1].lowercase()
        val host = m.groupValues[2].lowercase()
        if ('@' in host) return null // userinfo: another origin, given the bridge
        return "$scheme://${host.removeSuffix(if (scheme == "http") ":80" else ":443")}${m.groupValues[3]}"
    }

    private val PARTS = Regex("^(https?)://([^/]+)(/.*)?$", RegexOption.IGNORE_CASE)

    /** What the prompt shows: the address in use or tried last, else the build's suggestion. */
    fun suggestion(saved: String): String = saved.ifBlank { SUGGESTION }

    fun appUrl(server: String, playId: Long? = null): String =
        "$server/tv/?launcher=android" + (playId?.let { "&play=$it" } ?: "")

    /** Is [url] a page of [server]? Only those load in the shell (and only SERVER/tv/ may call its bridge, onTvPage). */
    fun onServer(url: String?, server: String): Boolean =
        server.isNotEmpty() && url != null && (url == server || url.startsWith("$server/"))

    /**
     * PT-89 (docs/SECURITY.md "PT-89: the TV shell's bridge answers the TV page only"): is [url] the TV app, SERVER/tv/?
     * Only it may call the bridge. `addJavascriptInterface` reaches every frame of the page shown, and the shell can't
     * tell which frame called; the TV page frames nothing (its CSP says `frame-src 'none'`, app/middleware.py tv_csp),
     * while the main site at SERVER/ may frame a YouTube trailer, whose code would pass a check on the server alone.
     */
    fun onTvPage(url: String?, server: String): Boolean {
        if (url == null || !onServer(url, server)) return false
        val path = url.substring(server.length).substringBefore('#').substringBefore('?')
        if (path.contains("/.") || path.contains("%2e", ignoreCase = true) || path.contains('\\')) return false
        return path == "/tv" || path.startsWith("/tv/")
    }

    // No address in either line (lead, December 26, bugfinder list #9): the family sees these over the player and Home, and
    // an address is plumbing. The address stays where someone sets the server up: Change address (prefilled) and INVALID.
    const val NOT_ANSWERING = "Static isn't answering. Check that your server is on, then retry."

    /** The page's renderer was ended (Android ran out of memory) again and again within a couple of minutes. */
    const val STOPPED = "Static stopped on this TV. Retry."

    const val INVALID = "Enter your Static server address, for example media.local:8000."

    /** The server's device list names a user agent with "; TV)" "Chrome on Android TV" (app/security.py client_name). */
    fun userAgent(base: String, version: String) = "$base ClearstreamTV/$version (Android; TV)"
}

/**
 * Remote keys. D-pad, OK and digits reach the page as the WebView's own key events. Back and the media keys don't
 * reliably (the WebView leaves Back to the activity, and media keys have no keyCode tv-web knows), so the shell sends
 * them as DOM key events with the names and codes tv-web's table maps (apps/tv-web/www/js/core.js KEY_CODES).
 */
object ShellKeys {
    /** A DOM key: [key] is its `key` name, [code] its `keyCode`. */
    data class PageKey(val key: String, val code: Int)

    val BACK = PageKey("Escape", 27)

    fun forPage(keyCode: Int): PageKey? = when (keyCode) {
        KeyEvent.KEYCODE_BACK -> BACK
        KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE, KeyEvent.KEYCODE_HEADSETHOOK -> PageKey("MediaPlayPause", 179)
        KeyEvent.KEYCODE_MEDIA_PLAY -> PageKey("MediaPlay", 415)
        KeyEvent.KEYCODE_MEDIA_PAUSE -> PageKey("MediaPause", 19)
        KeyEvent.KEYCODE_MEDIA_STOP -> PageKey("MediaStop", 413)
        KeyEvent.KEYCODE_MEDIA_FAST_FORWARD, KeyEvent.KEYCODE_MEDIA_SKIP_FORWARD, KeyEvent.KEYCODE_MEDIA_STEP_FORWARD ->
            PageKey("MediaFastForward", 417)
        KeyEvent.KEYCODE_MEDIA_REWIND, KeyEvent.KEYCODE_MEDIA_SKIP_BACKWARD, KeyEvent.KEYCODE_MEDIA_STEP_BACKWARD ->
            PageKey("MediaRewind", 412)
        KeyEvent.KEYCODE_MEDIA_NEXT -> PageKey("MediaTrackNext", 176)
        KeyEvent.KEYCODE_MEDIA_PREVIOUS -> PageKey("MediaTrackPrevious", 177)
        KeyEvent.KEYCODE_CHANNEL_UP, KeyEvent.KEYCODE_PAGE_UP -> PageKey("PageUp", 33)
        KeyEvent.KEYCODE_CHANNEL_DOWN, KeyEvent.KEYCODE_PAGE_DOWN -> PageKey("PageDown", 34)
        KeyEvent.KEYCODE_INFO -> PageKey("Info", 457)
        KeyEvent.KEYCODE_PROG_RED -> PageKey("ColorF0Red", 403)
        KeyEvent.KEYCODE_PROG_GREEN -> PageKey("ColorF1Green", 404)
        KeyEvent.KEYCODE_PROG_YELLOW -> PageKey("ColorF2Yellow", 405)
        KeyEvent.KEYCODE_PROG_BLUE -> PageKey("ColorF3Blue", 406)
        else -> null
    }

    /**
     * The JS that presses [k] on the page: true when tv-web is there (`window.CS`) and got it, false otherwise, so the
     * shell itself leaves on a Back no page took. A keydown and its keyup each, as a remote sends them (the page's
     * held-key gate needs the release, apps/tv-web/www/js/core.js PressGate).
     */
    fun script(k: PageKey, down: Boolean, repeat: Boolean): String =
        "(function(){if(!window.CS)return false;var t=document.activeElement||document;" +
            "t.dispatchEvent(new KeyboardEvent(\"${if (down) "keydown" else "keyup"}\",{key:\"${k.key}\",code:\"${k.key}\"," +
            "keyCode:${k.code},which:${k.code},repeat:$repeat,bubbles:true,cancelable:true}));return true})()"

    /** Leaving the app stops the film, as the native TV app did; the page then parks its session (tv-web day 10). */
    const val PAUSE = "(function(){var v=document.querySelectorAll('video');for(var i=0;i<v.length;i++)v[i].pause()})()"

    /** Whether a film plays: the shell keeps the screen on (no screensaver) only then. */
    const val PLAYING =
        "(function(){var v=document.querySelectorAll('video');for(var i=0;i<v.length;i++)if(!v[i].paused&&!v[i].ended)return true;return false})()"
}

/**
 * One page load: it shows (the page committed), fails (a main-frame network or HTTP error), or takes longer than
 * [timeoutMs] (an address on the LAN that never answers can hang for minutes before the WebView gives up).
 */
class ShellLoad(private val timeoutMs: Long = TIMEOUT_MS) {
    enum class State { IDLE, LOADING, SHOWN, FAILED }

    var state = State.IDLE
        private set
    private var startedAt = 0L

    fun start(now: Long) {
        state = State.LOADING
        startedAt = now
    }

    fun reset() { state = State.IDLE }

    /** The page committed: true the first time for this load, when the shell remembers the address. */
    fun shown(): Boolean {
        if (state != State.LOADING) return false
        state = State.SHOWN
        return true
    }

    /** A failure: true when the shell should say so (once; a failure after the page showed is one too). */
    fun failed(): Boolean {
        if (state == State.FAILED || state == State.IDLE) return false
        state = State.FAILED
        return true
    }

    fun overdue(now: Long): Boolean = state == State.LOADING && now - startedAt >= timeoutMs

    companion object {
        const val TIMEOUT_MS = 20_000L
    }
}

/**
 * Android ends a WebView's renderer when memory runs out (the Hisense has 1.8 GB). An app that doesn't handle it is
 * killed with it, which looks like a random exit. The shell starts a fresh page instead (it resumes from the server),
 * up to [max] times within [windowMs]; more than that says so rather than looping.
 */
class Revivals(private val max: Int = 3, private val windowMs: Long = 120_000L) {
    private val times = ArrayDeque<Long>()

    /** The renderer is gone at [now]: true to load the page again, false to stop and say so. */
    fun gone(now: Long): Boolean {
        while (times.isNotEmpty() && now - times.first() >= windowMs) times.removeFirst()
        if (times.size >= max) return false
        times.addLast(now)
        return true
    }

    fun clear() = times.clear()
}

/**
 * Day 40 (README "Day 40: the Static intro on Android TV"): the TV shell draws the phone's native Static intro
 * (StaticIntro) over the WebView while the TV page loads, because a network /static/intro.js may arrive after its
 * 1800 ms window and would leave the projector on a blank page. Only a cold launch from the TV's launcher plays it.
 */
object ShellIntro {
    /**
     * [firstCreate]: onCreate without a saved state (not a warm return or a restored task); [action] and [hasData]: the
     * launching intent (a home-row link plays a film, so no intro); [server]: the remembered address (empty means the
     * address prompt shows first); [animatorScale]: Android's animator duration scale (0 = "Remove animations").
     */
    fun wanted(firstCreate: Boolean, action: String?, hasData: Boolean, server: String, animatorScale: Float): Boolean =
        firstCreate && action == ACTION_MAIN && !hasData && server.isNotEmpty() && animatorScale > 0f

    const val ACTION_MAIN = "android.intent.action.MAIN"
}
