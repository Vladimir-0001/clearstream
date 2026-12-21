package com.clearstream.android.lab

import android.app.Activity
import android.content.Context
import android.content.Intent
import android.graphics.Color
import android.net.Uri
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.util.Log
import android.view.LayoutInflater
import android.view.ViewGroup
import android.view.WindowManager
import android.webkit.WebView
import android.widget.FrameLayout
import androidx.annotation.OptIn
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.util.UnstableApi
import androidx.media3.exoplayer.DefaultRenderersFactory
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.Renderer
import androidx.media3.exoplayer.analytics.AnalyticsListener
import androidx.media3.exoplayer.mediacodec.MediaCodecSelector
import androidx.media3.exoplayer.trackselection.DefaultTrackSelector
import androidx.media3.exoplayer.video.MediaCodecVideoRenderer
import androidx.media3.exoplayer.video.VideoRendererEventListener
import androidx.media3.ui.AspectRatioFrameLayout
import androidx.media3.ui.PlayerView
import androidx.media3.datasource.okhttp.OkHttpDataSource
import androidx.media3.exoplayer.DefaultLoadControl
import androidx.media3.exoplayer.hls.HlsMediaSource
import com.clearstream.android.shell.PlaneRules
import okhttp3.OkHttpClient
import androidx.media3.datasource.DefaultDataSource
import androidx.media3.datasource.DefaultHttpDataSource
import androidx.media3.exoplayer.source.DefaultMediaSourceFactory
import java.io.File

/**
 * Debug-only control experiment for the native plane's frame drops (apps/android/README.md, "Plane lab").
 *
 * One deep link = one variant:
 *   cslab://play?url=<hls>&surface=surface|texture&overlay=none|webview|js|hidden|busy&rate=seamless|off
 *               &drop=on|off&tunnel=off|on&src=default|product&secs=150
 * Every 10 s it logs ExoPlayer's video DecoderCounters under the tag PlaneLab; after secs it logs a FINAL
 * line, releases the codec (so dumpsys media.metrics writes the entry) and finishes.
 */
@OptIn(UnstableApi::class)
class PlaneLabActivity : Activity() {
    private val main = Handler(Looper.getMainLooper())
    private var player: ExoPlayer? = null
    private var variant = ""
    private var startedAt = 0L
    private var droppedEvents = 0
    private var web: WebView? = null
    private var report = "none"

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        start(intent)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        stop("REPLACED")
        start(intent)
    }

    override fun onStop() {
        stop("FINAL")
        super.onStop()
        finish()
    }

    private fun start(intent: Intent) {
        val q = intent.data ?: return finish()
        val url = q.getQueryParameter("url") ?: return finish()
        val surface = q.getQueryParameter("surface") ?: "surface"
        val overlay = q.getQueryParameter("overlay") ?: "none"
        val rate = q.getQueryParameter("rate") ?: "seamless"
        val drop = q.getQueryParameter("drop") ?: "on"
        val tunnel = q.getQueryParameter("tunnel") ?: "off"
        val src = q.getQueryParameter("src") ?: "default"
        val secs = q.getQueryParameter("secs")?.toLongOrNull() ?: 150L
        variant = "surface=$surface overlay=$overlay rate=$rate drop=$drop tunnel=$tunnel src=$src"
        droppedEvents = 0

        val root = FrameLayout(this).apply { setBackgroundColor(Color.BLACK) }
        val layout = if (surface == "texture") LAB_TEXTURE_LAYOUT else 0
        val view = if (layout != 0) {
            LayoutInflater.from(this).inflate(layout, root, false) as PlayerView
        } else {
            PlayerView(this)
        }
        view.useController = false
        view.resizeMode = AspectRatioFrameLayout.RESIZE_MODE_FIT
        view.setShutterBackgroundColor(Color.BLACK)
        root.addView(view, 0, FrameLayout.LayoutParams(MATCH, MATCH))
        web = null
        if (overlay != "none") {
            // Copies the product: a transparent, hardware-composited WebView on top of the video view.
            // webview = static page; js = the product's 250 ms evaluateJavascript report with no DOM change;
            // hidden = it also updates an OSD at opacity 0; busy = the OSD is visible (bar + time text).
            val w = WebView(this).apply {
                setBackgroundColor(Color.TRANSPARENT)
                settings.javaScriptEnabled = true
                val osd = if (overlay == "busy") "1" else "0"
                loadData(BUSY_PAGE.replace("OSD_OPACITY", osd), "text/html", "utf-8")
            }
            root.addView(w, FrameLayout.LayoutParams(MATCH, MATCH))
            if (overlay != "webview") web = w
        }
        report = overlay
        setContentView(root)

        val selector = DefaultTrackSelector(this).apply {
            setParameters(buildUponParameters().setTunnelingEnabled(tunnel == "on"))
        }
        val builder = ExoPlayer.Builder(this, LabRenderers(this, drop != "off"))
        // A server playlist needs the session cookie. It comes from files/cookie (pushed with run-as, so it is never in
        // the intent or the log); the same headers go to both sources.
        val headers = buildMap {
            File(filesDir, "cookie").takeIf { it.isFile }?.readText()?.trim()?.takeIf { it.isNotEmpty() }
                ?.let { put("Cookie", it) }
            PlaneRules.referer(url)?.let { put("Referer", it) }
        }
        if (src != "product" && headers.isNotEmpty()) {
            val http = DefaultHttpDataSource.Factory().setDefaultRequestProperties(headers)
            builder.setMediaSourceFactory(DefaultMediaSourceFactory(DefaultDataSource.Factory(this, http)))
        }
        if (src == "product") {
            // NativePlane's source: OkHttp with the cookie and the page's Referer, and the product LoadControl.
            val http = OkHttpDataSource.Factory(OkHttpClient.Builder().build()).setDefaultRequestProperties(headers)
            builder.setMediaSourceFactory(HlsMediaSource.Factory(http)).setLoadControl(
                DefaultLoadControl.Builder()
                    .setBufferDurationsMs(15_000, 50_000, 1_500, 3_000)
                    .setTargetBufferBytes(64 * 1024 * 1024)
                    .build(),
            )
        }
        val p = builder
            .setTrackSelector(selector)
            .setVideoChangeFrameRateStrategy(
                if (rate == "off") C.VIDEO_CHANGE_FRAME_RATE_STRATEGY_OFF
                else C.VIDEO_CHANGE_FRAME_RATE_STRATEGY_ONLY_IF_SEAMLESS,
            )
            .build()
        p.addAnalyticsListener(object : AnalyticsListener {
            override fun onDroppedVideoFrames(t: AnalyticsListener.EventTime, n: Int, elapsedMs: Long) {
                droppedEvents += n
            }
            override fun onVideoDecoderInitialized(t: AnalyticsListener.EventTime, name: String, i: Long, d: Long) {
                Log.i(TAG, "decoder=$name variant=$variant")
            }
        })
        view.player = p
        p.setMediaItem(MediaItem.fromUri(Uri.parse(url)))
        p.prepare()
        p.playWhenReady = true
        player = p
        startedAt = SystemClock.elapsedRealtime()
        val refresh = windowManager.defaultDisplay.refreshRate
        Log.i(TAG, "START variant=$variant secs=$secs display=${refresh}Hz url=${url.substringBefore('?')}")
        tick()
        if (web != null) report()
        main.postDelayed({ stop("FINAL"); finish() }, secs * 1000)
    }

    private fun tick() {
        main.postDelayed({
            if (player != null) {
                Log.i(TAG, "TICK ${line()}")
                tick()
            }
        }, 10_000)
    }

    /** The product's NativePlane.TICK_MS report: position to the page every 250 ms. */
    private fun report() {
        main.postDelayed({
            val p = player ?: return@postDelayed
            val w = web ?: return@postDelayed
            val js = if (report == "js") "void ${p.currentPosition}" else "t(${p.currentPosition},${p.duration})"
            w.evaluateJavascript(js, null)
            report()
        }, 250)
    }

    private fun line(): String {
        val p = player ?: return ""
        val c = p.videoDecoderCounters
        val f = p.videoFormat
        c?.ensureUpdated()
        val t = (SystemClock.elapsedRealtime() - startedAt) / 1000.0
        return "variant=$variant t=${"%.0f".format(t)}s pos=${p.currentPosition / 1000}s " +
            "fmt=${f?.width}x${f?.height}@${f?.frameRate} rendered=${c?.renderedOutputBufferCount} " +
            "dropped=${c?.droppedBufferCount} skipped=${c?.skippedOutputBufferCount} " +
            "maxConsecDropped=${c?.maxConsecutiveDroppedBufferCount} toKeyframe=${c?.droppedToKeyframeCount} " +
            "queued=${c?.queuedInputBufferCount} droppedEvents=$droppedEvents " +
            "fps=${c?.let { "%.1f".format(it.renderedOutputBufferCount / t) }}"
    }

    private fun stop(tag: String) {
        val p = player ?: return
        web = null
        Log.i(TAG, "$tag ${line()}")
        main.removeCallbacksAndMessages(null)
        p.release()
        player = null
    }

    /** Video renderer whose late-frame dropping can be switched off (drop=off renders every frame, late or not). */
    private class LabRenderers(context: Context, private val dropLate: Boolean) : DefaultRenderersFactory(context) {
        override fun buildVideoRenderers(
            context: Context,
            extensionRendererMode: Int,
            mediaCodecSelector: MediaCodecSelector,
            enableDecoderFallback: Boolean,
            eventHandler: android.os.Handler,
            eventListener: VideoRendererEventListener,
            allowedVideoJoiningTimeMs: Long,
            out: ArrayList<Renderer>,
        ) {
            if (dropLate) {
                super.buildVideoRenderers(
                    context, extensionRendererMode, mediaCodecSelector, enableDecoderFallback,
                    eventHandler, eventListener, allowedVideoJoiningTimeMs, out,
                )
                return
            }
            out.add(object : MediaCodecVideoRenderer(
                context, codecAdapterFactory, mediaCodecSelector, allowedVideoJoiningTimeMs,
                enableDecoderFallback, eventHandler, eventListener, MAX_DROPPED_TO_NOTIFY,
            ) {
                override fun shouldDropOutputBuffer(earlyUs: Long, elapsedUs: Long, isLast: Boolean) = false
                override fun shouldDropBuffersToKeyframe(earlyUs: Long, elapsedUs: Long, isLast: Boolean) = false
            })
        }
    }

    companion object {
        private const val TAG = "PlaneLab"
        private const val MATCH = ViewGroup.LayoutParams.MATCH_PARENT
        private const val MAX_DROPPED_TO_NOTIFY = 50
        private val LAB_TEXTURE_LAYOUT = com.clearstream.android.R.layout.plane_lab_texture
        /** A player OSD like tv-web's: a scrub bar and time text, repainted on every report. */
        private val BUSY_PAGE = """
            <html><head><style>
            html,body{margin:0;background:transparent;font:28px sans-serif;color:#fff}
            #osd{position:absolute;left:96px;right:96px;bottom:60px;opacity:OSD_OPACITY}
            #bar{height:8px;background:rgba(255,255,255,.25);border-radius:4px}
            #fill{height:8px;width:0;background:#4fd1c5;border-radius:4px}
            #tm{margin-top:14px}
            </style></head><body><div id="osd"><div id="bar"><div id="fill"></div></div><div id="tm"></div></div>
            <script>
            var f=document.getElementById('fill'),tm=document.getElementById('tm');
            function c(ms){var s=Math.floor(ms/1000);return Math.floor(s/60)+':'+('0'+s%60).slice(-2)}
            function t(p,d){f.style.width=(d>0?100*p/d:0)+'%';tm.textContent=c(p)+' / '+c(d);
              document.dispatchEvent(new Event('timeupdate'))}
            </script></body></html>
        """.trimIndent()
    }
}
