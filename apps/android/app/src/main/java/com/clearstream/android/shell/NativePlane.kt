package com.clearstream.android.shell

import android.content.Context
import android.graphics.Color
import android.os.Handler
import android.os.Looper
import android.view.View
import android.view.ViewGroup
import android.webkit.CookieManager
import android.widget.FrameLayout
import androidx.annotation.OptIn
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.common.Timeline
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.okhttp.OkHttpDataSource
import androidx.media3.exoplayer.DefaultLoadControl
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.hls.HlsMediaSource
import androidx.media3.ui.AspectRatioFrameLayout
import androidx.media3.ui.PlayerView
import okhttp3.Cookie
import okhttp3.CookieJar
import okhttp3.HttpUrl
import okhttp3.OkHttpClient

/**
 * Day 38: the native video plane (README "Day 38: the native video plane"). A Media3 player drawn behind the
 * transparent WebView; tv-web keeps its whole UI and drives this through its <video> element (core.js nativePlane).
 * Used only where the WebView would hand 1080p to a software decoder (PlaneRules). One player at a time, released on
 * stop, so the shell stays thin on 2 GB TVs.
 *
 * [send] runs a report script in the page; every report echoes the command number it answers ([PlaneRules.report]).
 */
@OptIn(UnstableApi::class)
class NativePlane(private val context: Context, private val root: FrameLayout, private val userAgent: String, private val send: (String) -> Unit) {
    private val main = Handler(Looper.getMainLooper())
    private var player: ExoPlayer? = null
    private var view: PlayerView? = null
    private var cmd = 0
    private var metadata = false
    private var ready = false
    private var seekPending = false
    private var err = 0

    val active: Boolean get() = player != null

    fun load(url: String, startSec: Double, command: Int) {
        stop(command)
        cmd = command
        metadata = false; ready = false; seekPending = false; err = 0
        val p = ExoPlayer.Builder(context)
            .setMediaSourceFactory(HlsMediaSource.Factory(dataSource(url)))
            .setLoadControl(
                DefaultLoadControl.Builder()
                    .setBufferDurationsMs(15_000, 50_000, 1_500, 3_000)
                    .setTargetBufferBytes(64 * 1024 * 1024)
                    .setPrioritizeTimeOverSizeThresholds(false)
                    .build(),
            )
            .build()
        player = p
        val v = PlayerView(context).apply {
            layoutParams = FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT)
            useController = false
            isFocusable = false
            isFocusableInTouchMode = false
            descendantFocusability = ViewGroup.FOCUS_BLOCK_DESCENDANTS
            resizeMode = AspectRatioFrameLayout.RESIZE_MODE_FIT
            setShutterBackgroundColor(Color.BLACK)
            subtitleView?.visibility = View.GONE // the page draws its own subtitles
            player = p
        }
        view = v
        root.addView(v, 0) // under the WebView
        p.addListener(listener)
        val item = MediaItem.Builder()
            .setUri(url)
            .setLiveConfiguration(MediaItem.LiveConfiguration.Builder().setMinPlaybackSpeed(1f).setMaxPlaybackSpeed(1f).build())
            .build()
        p.setMediaItem(item, (startSec * 1000).toLong().coerceAtLeast(0))
        p.playWhenReady = false // the page calls play() once it has its start position
        p.prepare()
        main.post(ticker)
    }

    fun play(command: Int) {
        val p = player ?: return
        cmd = command
        if (p.playbackState == Player.STATE_ENDED) p.seekTo(0)
        p.playWhenReady = true
        report()
    }

    /** Without a [command] (the app leaving) the page's own pause follows and is the one answered. */
    fun pause(command: Int = cmd) {
        val p = player ?: return
        cmd = command
        p.playWhenReady = false
        report()
    }

    fun seek(sec: Double, command: Int) {
        val p = player ?: return
        cmd = command
        seekPending = true
        p.seekTo((sec * 1000).toLong().coerceAtLeast(0))
    }

    /** The film ends (Back, a new film, the app leaving): the player and its decoder are released at once. */
    fun stop(command: Int) {
        cmd = command
        main.removeCallbacks(ticker)
        player?.apply { removeListener(listener); release() }
        player = null
        view?.let { it.player = null; root.removeView(it) }
        view = null
    }

    /**
     * Day 38 review: the server's plain-HTTP LAN guard (app/middleware.py `_unproven_on_plain_http`) refuses a cookie
     * request with a browser's `Mozilla/` User-Agent and no `Referer` naming its origin. The page's own `<video>` sends
     * one; ExoPlayer did not, so a downloading film's event playlist (no playback token) got 403 on the LAN address.
     * The plane plays for the page, so it says so: the playlist's own origin (already checked as the server's), no path.
     */
    private fun dataSource(url: String): OkHttpDataSource.Factory {
        val client = OkHttpClient.Builder().cookieJar(WebViewCookies).build()
        val factory = OkHttpDataSource.Factory(client).setUserAgent(userAgent)
        PlaneRules.referer(url)?.let { factory.setDefaultRequestProperties(mapOf("Referer" to it)) }
        return factory
    }

    private val listener = object : Player.Listener {
        override fun onTimelineChanged(timeline: Timeline, reason: Int) {
            if (!metadata && !timeline.isEmpty) {
                metadata = true
                report("durationchange", "loadedmetadata")
            }
        }

        override fun onPlaybackStateChanged(state: Int) {
            val p = player ?: return
            when (state) {
                Player.STATE_READY -> {
                    val events = mutableListOf<String>()
                    if (!metadata) { metadata = true; events += "loadedmetadata" }
                    if (!ready) { ready = true; events += listOf("loadeddata", "canplay") }
                    if (seekPending) { seekPending = false; events += "seeked" }
                    if (events.isNotEmpty()) report(*events.toTypedArray())
                }
                Player.STATE_BUFFERING -> if (p.playWhenReady) report("waiting")
                Player.STATE_ENDED -> { seekPending = false; report("timeupdate", "ended") }
                else -> Unit
            }
        }

        override fun onIsPlayingChanged(isPlaying: Boolean) {
            if (isPlaying) report("playing") else report()
        }

        override fun onPlayerError(error: PlaybackException) {
            err = PlaneRules.mediaError(error.errorCode)
            report("error")
        }
    }

    /** Four reports a second: timeupdate while playing, and a seek that landed inside the buffer (no state change). */
    private val ticker: Runnable = object : Runnable {
        override fun run() {
            val p = player ?: return
            if (seekPending && p.playbackState == Player.STATE_READY) { seekPending = false; report("seeked") }
            if (p.isPlaying) report("timeupdate")
            main.postDelayed(this, TICK_MS)
        }
    }

    private fun report(vararg events: String) {
        val p = player ?: return
        val state = p.playbackState
        val duration = p.duration.let { if (it == C.TIME_UNSET) -1.0 else it / 1000.0 }
        val r = when {
            state == Player.STATE_READY || state == Player.STATE_ENDED -> 4
            ready -> 2 // buffering again after it played
            metadata -> 1
            else -> 0
        }
        val ended = state == Player.STATE_ENDED
        send(PlaneRules.report(cmd, events.toList(), p.currentPosition / 1000.0, duration, ended || !p.playWhenReady, ended, r, p.bufferedPosition / 1000.0, err))
    }

    /** The WebView's own session cookie on the server, so the playlist and segments are fetched as the signed-in page. */
    private object WebViewCookies : CookieJar {
        override fun loadForRequest(url: HttpUrl): List<Cookie> {
            val header = CookieManager.getInstance().getCookie(url.toString()) ?: return emptyList()
            return header.split(";").mapNotNull { Cookie.parse(url, it.trim()) }
        }

        override fun saveFromResponse(url: HttpUrl, cookies: List<Cookie>) {
            val manager = CookieManager.getInstance()
            cookies.forEach { manager.setCookie(url.toString(), it.toString()) }
        }
    }

    private companion object {
        const val TICK_MS = 250L
    }
}
