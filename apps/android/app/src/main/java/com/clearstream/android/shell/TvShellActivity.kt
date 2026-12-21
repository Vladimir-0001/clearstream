package com.clearstream.android.shell

import android.annotation.SuppressLint
import android.app.Activity
import android.content.Context
import android.graphics.Bitmap
import android.graphics.Color
import android.graphics.drawable.GradientDrawable
import android.graphics.drawable.StateListDrawable
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.text.InputType
import android.util.Log
import android.util.TypedValue
import android.view.Gravity
import android.view.KeyEvent
import android.view.View
import android.view.ViewGroup
import android.view.inputmethod.EditorInfo
import android.webkit.CookieManager
import android.webkit.JavascriptInterface
import android.webkit.RenderProcessGoneDetail
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.TextView
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import com.clearstream.android.BuildConfig
import com.clearstream.android.StaticIntro
import com.clearstream.android.tv.WatchNext

/**
 * Day 26: the Android TV entry (LEANBACK_LAUNCHER). A full-screen WebView on SERVER/tv/?launcher=android, the same TV
 * app the Samsung runs; this activity only asks for the address, routes Back and the media keys to the page, and starts
 * a fresh page when Android ends the renderer. No video, images or caches of its own: the page's buffer rules apply.
 * apps/android/README.md "Day 26: the TV app is the web TV app".
 */
class TvShellActivity : Activity() {
    private val main = Handler(Looper.getMainLooper())
    private val prefs by lazy { getSharedPreferences("clearstream-tv-shell", Context.MODE_PRIVATE) }
    private val load = ShellLoad()
    private val revivals = Revivals()
    private lateinit var root: FrameLayout
    private var web: WebView? = null
    @Volatile private var server = ""

    /**
     * PT-89: the main frame's address as the shell last saw it (its own loads, onPageStarted, doUpdateVisitedHistory),
     * readable off the main thread for planeCaps, which answers on the bridge's own thread.
     */
    @Volatile private var pageUrl: String? = null
    private var started = false

    private lateinit var prompt: LinearLayout
    private lateinit var field: EditText
    private lateinit var promptError: TextView
    private lateinit var connect: Button
    private lateinit var failure: LinearLayout
    private lateinit var failureLine: TextView
    private lateinit var retry: Button

    /** Day 34: every write to the TV provider on one thread, in the order the page asked (and after the one-time clear). */
    private val provider = java.util.concurrent.Executors.newSingleThreadExecutor()

    /** Queue a provider write; after onDestroy shut the executor down it is dropped, never thrown. */
    private fun write(block: () -> Unit) {
        try { provider.execute(block) } catch (_: java.util.concurrent.RejectedExecutionException) { /* the shell is gone */ }
    }

    /** The film a home-row press asked for, until the page is opened with it. */
    private var pendingPlay: Long? = null

    private var custom: View? = null

    /** Day 38: the native video plane, while a film plays through it (NativePlane; README "Day 38"). */
    private var plane: NativePlane? = null
    private var customDone: WebChromeClient.CustomViewCallback? = null

    /** Day 40: the native Static intro over the loading page, on a cold launch only (ShellIntro; README "Day 40"). */
    private var intro: StaticIntro? = null

    /** The intro goes at once: any key or touch, a link, the prompt, a failure, a film, or leaving the app. */
    private fun endIntro() { intro?.dismiss() }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        WindowCompat.getInsetsController(window, window.decorView).apply {
            systemBarsBehavior = WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
            hide(WindowInsetsCompat.Type.systemBars())
        }
        root = FrameLayout(this).apply { setBackgroundColor(INK) }
        buildPrompt()
        buildFailure()
        setContentView(root)
        if (BuildConfig.DEBUG) WebView.setWebContentsDebuggingEnabled(true) // chrome://inspect over adb
        // The native TV app's "Continue watching" rows on the TV's home screen would stay forever, stale, and open the
        // native app: removed once.
        if (!prefs.getBoolean("watch_next_cleared", false)) {
            val app = applicationContext
            write { WatchNext.clear(app); prefs.edit().putBoolean("watch_next_cleared", true).apply() }
        }
        pendingPlay = playIdOf(intent)
        val saved = prefs.getString("server", "") ?: ""
        if (saved.isEmpty()) showPrompt(ShellAddress.SUGGESTION, null) else open(saved)
        // Drawn above the page, after its load has started: the page never waits for it.
        val scale = android.provider.Settings.Global.getFloat(contentResolver, android.provider.Settings.Global.ANIMATOR_DURATION_SCALE, 1f)
        if (ShellIntro.wanted(savedInstanceState == null, intent?.action, intent?.data != null, saved, scale)) {
            val curtain = StaticIntro(this) { intro = null }
            intro = curtain
            root.addView(curtain, FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT))
            curtain.start()
        }
    }

    // ----- the page

    @SuppressLint("SetJavaScriptEnabled", "JavascriptInterface")
    private fun newWebView(): WebView = WebView(this).apply {
        layoutParams = FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT)
        setBackgroundColor(INK)
        isFocusable = true
        isFocusableInTouchMode = true
        settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true // localStorage: the TV app's settings and Who's watching?
            mediaPlaybackRequiresUserGesture = false // the remote's OK and a Continue card play at once
            useWideViewPort = true // the page's <meta viewport width=1920>, scaled to the screen
            loadWithOverviewMode = true
            textZoom = 100 // the TV's font size setting would break the 1920x1080 layout
            setSupportZoom(false)
            allowFileAccess = false
            allowContentAccess = false
            userAgentString = ShellAddress.userAgent(userAgentString, BuildConfig.VERSION_NAME)
        }
        // Sign-in is the server's session cookie on its own origin (no third-party cookies needed); kept across launches.
        CookieManager.getInstance().setAcceptCookie(true)
        addJavascriptInterface(Bridge(), "ClearstreamShell")
        webViewClient = Client()
        webChromeClient = Chrome()
        root.addView(this, 0)
    }

    private fun open(address: String) {
        server = address
        prompt.visibility = View.GONE
        failure.visibility = View.GONE
        val w = web ?: newWebView().also { web = it }
        w.visibility = View.VISIBLE
        load.start(SystemClock.elapsedRealtime())
        main.removeCallbacks(watchdog)
        main.postDelayed(watchdog, ShellLoad.TIMEOUT_MS)
        val url = ShellAddress.appUrl(address, pendingPlay)
        pageUrl = url
        w.loadUrl(url)
        pendingPlay = null
        w.requestFocus()
    }

    private fun playIdOf(intent: android.content.Intent?): Long? {
        val uri = intent?.takeIf { it.action == android.content.Intent.ACTION_VIEW }?.data ?: return null
        return HomeRow.playId(uri.scheme, uri.host, uri.pathSegments)
    }

    /** A press on the TV's home row while the shell is already open: the open page plays it, or loads with it. */
    override fun onNewIntent(intent: android.content.Intent) {
        endIntro()
        super.onNewIntent(intent)
        setIntent(intent)
        val id = playIdOf(intent) ?: return
        val w = web
        if (server.isEmpty() || prompt.visibility == View.VISIBLE) return // the address is asked first; the row is pressed again
        if (w != null && failure.visibility != View.VISIBLE && ShellAddress.onServer(w.url, server)) {
            w.evaluateJavascript("(window.ClearstreamTv&&window.ClearstreamTv.play('$id'))===true") { answer ->
                if (answer != "true") { pendingPlay = id; open(server) } // no TV page ready to take it: a page opened on it
            }
        } else {
            pendingPlay = id
            open(server)
        }
    }

    private val watchdog = Runnable { if (load.overdue(SystemClock.elapsedRealtime())) fail(ShellAddress.notAnswering(server)) }

    private fun fail(line: String) {
        endIntro()
        endPlane()
        main.removeCallbacks(watchdog)
        if (!load.failed()) return
        web?.apply { stopLoading(); loadUrl("about:blank"); visibility = View.INVISIBLE }
        showFailure(line)
    }

    private fun shown() {
        main.removeCallbacks(watchdog)
        if (!load.shown()) return
        prefs.edit().putString("server", server).apply() // remembered once it answered, as the launcher does
        web?.requestFocus()
    }

    private inner class Client : WebViewClient() {
        // Only the server's own pages load here: the shell is Clearstream, not a browser.
        override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean =
            !ShellAddress.onServer(request.url.toString(), server)

        // Day 38: a new page (a reload, another address) never inherits the last page's picture.
        override fun onPageStarted(view: WebView, url: String, favicon: Bitmap?) {
            pageUrl = url
            endPlane()
        }

        override fun doUpdateVisitedHistory(view: WebView, url: String, isReload: Boolean) {
            pageUrl = url
        }

        override fun onPageCommitVisible(view: WebView, url: String) {
            if (ShellAddress.onServer(url, server)) shown()
        }

        override fun onPageFinished(view: WebView, url: String) {
            if (ShellAddress.onServer(url, server)) shown()
        }

        override fun onReceivedError(view: WebView, request: WebResourceRequest, error: WebResourceError) {
            if (request.isForMainFrame) fail(ShellAddress.notAnswering(server))
        }

        override fun onReceivedHttpError(view: WebView, request: WebResourceRequest, response: WebResourceResponse) {
            // A 404 is a server without /tv/ (or not Clearstream); a 502/503 one that is down.
            if (request.isForMainFrame && response.statusCode >= 400) fail(ShellAddress.notAnswering(server))
        }

        override fun onRenderProcessGone(view: WebView, detail: RenderProcessGoneDetail): Boolean {
            Log.w("Clearstream", "TV page renderer gone (crash=${detail.didCrash()}, priority=${detail.rendererPriorityAtExit()})")
            endIntro()
            main.removeCallbacks(watchdog)
            endPlane() // the page that drove it is gone
            if (web === view) web = null
            root.removeView(view)
            view.destroy()
            if (custom != null) hideCustom()
            if (!started) {
                load.reset() // back in front, onStart opens the page again
                return true
            }
            if (revivals.gone(SystemClock.elapsedRealtime())) open(server) else {
                load.reset()
                showFailure(ShellAddress.stopped(server))
            }
            return true // handled: the app stays, instead of being killed with its renderer
        }
    }

    private inner class Chrome : WebChromeClient() {
        // The WebView's grey play-button poster flashes before a film's first frame otherwise.
        override fun getDefaultVideoPoster(): Bitmap = Bitmap.createBitmap(1, 1, Bitmap.Config.ARGB_8888)

        override fun onShowCustomView(view: View, callback: CustomViewCallback) {
            endIntro() // a film is never under the intro
            hideCustom()
            custom = view
            customDone = callback
            root.addView(view, FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT))
            view.requestFocus()
        }

        override fun onHideCustomView() = hideCustom()
    }

    private fun hideCustom() {
        val v = custom ?: return
        custom = null
        root.removeView(v)
        customDone?.onCustomViewHidden()
        customDone = null
        web?.requestFocus()
    }

    /**
     * What the page may ask of the shell (apps/tv-web/www/js/app.js, launcher=android): only while the main frame is the
     * TV page (PT-89, ShellAddress.onTvPage): every call reaches here from any frame, so the main frame's page decides.
     */
    private inner class Bridge {
        @JavascriptInterface
        fun exit() = onPage { finish() }

        /** Day 34: this person's Continue list (tv-web core.js watchNextJson) for the TV's home row; ignored unless built in. */
        @JavascriptInterface
        fun publishContinue(json: String?) {
            if (!BuildConfig.HOME_ROW) return
            main.post {
                if (!ShellAddress.onTvPage(web?.url, server)) return@post
                val entries = HomeRow.parse(json) ?: return@post
                val app = applicationContext
                write { WatchNext.sync(app, entries) }
            }
        }

        /** Who's watching? is asked (or someone signed out): the last person's films leave the TV's home screen. */
        @JavascriptInterface
        fun clearContinue() {
            if (!BuildConfig.HOME_ROW) return
            main.post {
                if (!ShellAddress.onTvPage(web?.url, server)) return@post
                val app = applicationContext
                write { WatchNext.sync(app, emptyList()) }
            }
        }

        /**
         * Day 38: what the TV's decoders offer ({web, hw}); tv-web core.js planeWanted picks the plane from it. Answered on
         * the bridge's thread, so the page is the one last seen; "null" elsewhere (the page reads it as an older APK).
         */
        @JavascriptInterface
        fun planeCaps(): String = if (ShellAddress.onTvPage(pageUrl, server)) VideoCaps.json() else "null"

        /**
         * Day 40: the shell draws the launch intro (ShellIntro), so the TV page's /static/intro.js stays off. True on the
         * TV page only, read with the page last seen as planeCaps is; an older APK has no method and the page's own runs.
         */
        @JavascriptInterface
        fun drawsIntro(): Boolean = ShellAddress.onTvPage(pageUrl, server)

        @JavascriptInterface
        fun planeLoad(url: String?, startSec: Double, cmd: Int) {
            main.post {
                val page = web?.url
                if (!ShellAddress.onTvPage(page, server)) return@post
                // The playlist is the server's (a relative address resolves against the page): never another host.
                val address = runCatching { java.net.URI(page).resolve(url ?: "").toString() }.getOrNull() ?: return@post
                if (!ShellAddress.onServer(address, server)) return@post
                val ua = web?.settings?.userAgentString ?: ""
                endIntro() // a film is never under the intro
                val p = plane ?: NativePlane(this@TvShellActivity, root, ua) { js -> web?.evaluateJavascript(js, null) }.also { plane = it }
                web?.setBackgroundColor(Color.TRANSPARENT) // the picture under the page shows through
                p.load(address, startSec, cmd)
            }
        }

        @JavascriptInterface
        fun planePlay(cmd: Int) = onPage { plane?.play(cmd) }

        @JavascriptInterface
        fun planePause(cmd: Int) = onPage { plane?.pause(cmd) }

        @JavascriptInterface
        fun planeSeek(sec: Double, cmd: Int) = onPage { plane?.seek(sec, cmd) }

        @JavascriptInterface
        fun planeStop(cmd: Int) = onPage { endPlane(cmd) }

        private fun onPage(run: () -> Unit) {
            main.post { if (ShellAddress.onTvPage(web?.url, server)) run() }
        }

        @JavascriptInterface
        fun changeServer() = onPage { askAgain() }
    }

    /** The plane's player is released and the page is opaque again (a film ended, or the page went away). */
    private fun endPlane(cmd: Int = 0) {
        val p = plane ?: return
        p.stop(cmd)
        plane = null
        web?.setBackgroundColor(INK)
    }

    private fun askAgain() {
        endPlane()
        main.removeCallbacks(watchdog)
        load.reset()
        web?.apply { loadUrl("about:blank"); visibility = View.INVISIBLE } // stops the film
        showPrompt(ShellAddress.suggestion(server), null)
    }

    // ----- keys

    override fun dispatchKeyEvent(event: KeyEvent): Boolean {
        endIntro() // any key, Back too, ends the intro and still does what it does
        val w = web
        if (w == null || prompt.visibility == View.VISIBLE || failure.visibility == View.VISIBLE) return super.dispatchKeyEvent(event)
        if (custom != null && event.keyCode == KeyEvent.KEYCODE_BACK) {
            if (event.action == KeyEvent.ACTION_UP) hideCustom()
            return true
        }
        val key = ShellKeys.forPage(event.keyCode) ?: return super.dispatchKeyEvent(event)
        val down = event.action == KeyEvent.ACTION_DOWN
        if (!down && event.action != KeyEvent.ACTION_UP) return true
        val first = down && event.repeatCount == 0
        w.evaluateJavascript(ShellKeys.script(key, down, event.repeatCount > 0)) { answer ->
            // No TV page took Back (still loading, or not Clearstream's): Back leaves, as on any TV app.
            if (first && key == ShellKeys.BACK && answer != "true") {
                if (w.canGoBack()) w.goBack() else finish()
            }
        }
        return true
    }

    /** A touch (a TV with a touch screen or a mouse) ends the intro too; the touch reaches the page. */
    override fun onUserInteraction() {
        endIntro()
        super.onUserInteraction()
    }

    // ----- lifecycle

    override fun onStart() {
        super.onStart()
        started = true
        web?.onResume()
        if (web == null && server.isNotEmpty() && prompt.visibility != View.VISIBLE && failure.visibility != View.VISIBLE) open(server)
        main.post(screenOn)
    }

    override fun onStop() {
        endIntro() // a return to the app is warm: the intro never plays again
        super.onStop()
        started = false
        main.removeCallbacks(screenOn)
        root.keepScreenOn = false
        if (!isChangingConfigurations) web?.apply {
            evaluateJavascript(ShellKeys.PAUSE, null)
            plane?.pause() // as the page asks: the picture stops even if the page is slow to answer
            onPause() // the page becomes hidden: tv-web parks the paused film's session
        }
        CookieManager.getInstance().flush()
    }

    override fun onDestroy() {
        endIntro()
        main.removeCallbacksAndMessages(null)
        endPlane()
        web?.apply { root.removeView(this); destroy() }
        web = null
        provider.shutdown() // writes already asked for still finish
        super.onDestroy()
    }

    /** The screen stays on while a film plays (Android TV's screensaver would start over it), and only then. */
    private val screenOn: Runnable = object : Runnable {
        override fun run() {
            val w = web
            if (!started) return
            if (w == null) root.keepScreenOn = false
            else w.evaluateJavascript(ShellKeys.PLAYING) { root.keepScreenOn = it == "true" }
            main.postDelayed(this, SCREEN_CHECK_MS)
        }
    }

    // ----- the address prompt and the failure line (plain views: a remote, the TV's on-screen keyboard)

    private fun buildPrompt() {
        field = EditText(this).apply {
            setSingleLine()
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI
            imeOptions = EditorInfo.IME_ACTION_GO
            sized(30f)
            setTextColor(TEXT)
            hint = "media.local:8000"
            setHintTextColor(MUTED)
            background = box(focused = false)
            setPadding(dp(18), dp(12), dp(18), dp(12))
            setOnEditorActionListener { _, action, _ -> if (action == EditorInfo.IME_ACTION_GO) { connectNow(); true } else false }
        }
        promptError = label("", 22f, ERROR)
        connect = button("Connect") { connectNow() }
        prompt = column(
            label("Static", 48f, TEXT),
            label("Server address", 24f, MUTED).spaced(28),
            field.wide(),
            promptError.spaced(10),
            connect.spaced(24),
        )
        root.addView(prompt)
    }

    private fun connectNow() {
        val address = ShellAddress.normalize(field.text.toString())
        if (address == null) {
            promptError.text = ShellAddress.INVALID
            return
        }
        revivals.clear()
        open(address)
    }

    private fun showPrompt(prefill: String, error: String?) {
        endIntro()
        failure.visibility = View.GONE
        prompt.visibility = View.VISIBLE
        field.setText(prefill)
        field.setSelection(prefill.length)
        promptError.text = error ?: ""
        if (prefill.isBlank()) field.requestFocus() else connect.requestFocus()
    }

    private fun buildFailure() {
        failureLine = label("", 30f, TEXT)
        retry = button("Retry") { revivals.clear(); open(server) }
        val change = button("Change address") { askAgain() }
        val row = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            addView(retry)
            addView(change.apply { layoutParams = LinearLayout.LayoutParams(-2, -2).apply { marginStart = dp(20) } })
        }
        failure = column(failureLine, row.spaced(32))
        root.addView(failure)
    }

    private fun showFailure(line: String) {
        endIntro()
        prompt.visibility = View.GONE
        failure.visibility = View.VISIBLE
        failureLine.text = line
        retry.requestFocus()
    }

    private fun column(vararg views: View) = LinearLayout(this).apply {
        orientation = LinearLayout.VERTICAL
        gravity = Gravity.CENTER_HORIZONTAL
        visibility = View.GONE
        setPadding(dp(96), 0, dp(96), 0)
        layoutParams = FrameLayout.LayoutParams(-1, -2, Gravity.CENTER)
        views.forEach { addView(it) }
    }

    private fun label(text: String, sp: Float, color: Int) = TextView(this).apply {
        this.text = text
        sized(sp)
        setTextColor(color)
        gravity = Gravity.CENTER
    }

    private fun button(text: String, run: () -> Unit) = Button(this).apply {
        this.text = text
        isAllCaps = false
        sized(24f)
        background = box(focused = true)
        setTextColor(android.content.res.ColorStateList(arrayOf(intArrayOf(android.R.attr.state_focused), intArrayOf()), intArrayOf(INK, TEXT)))
        setPadding(dp(32), dp(14), dp(32), dp(14))
        isFocusable = true
        setOnClickListener { run() }
    }

    /** A focus that shows from across the room: aqua when focused (buttons fill, the field gets a ring). */
    private fun box(focused: Boolean) = StateListDrawable().apply {
        val r = dp(14).toFloat()
        addState(intArrayOf(android.R.attr.state_focused), GradientDrawable().apply {
            cornerRadius = r
            if (focused) setColor(AQUA) else { setColor(SURFACE); setStroke(dp(3), AQUA) }
        })
        addState(intArrayOf(), GradientDrawable().apply { cornerRadius = r; setColor(SURFACE) })
    }

    private fun View.spaced(top: Int) = apply {
        layoutParams = LinearLayout.LayoutParams(-2, -2).apply { topMargin = dp(top); gravity = Gravity.CENTER_HORIZONTAL }
    }

    private fun View.wide() = apply { layoutParams = LinearLayout.LayoutParams(dp(720), -2).apply { topMargin = dp(10); gravity = Gravity.CENTER_HORIZONTAL } }

    private fun TextView.sized(sp: Float) = setTextSize(TypedValue.COMPLEX_UNIT_SP, sp * TV_SCALE)

    private fun dp(v: Int) = (v * TV_SCALE * resources.displayMetrics.density).toInt()

    private companion object {
        val INK = Color.rgb(0x0B, 0x0B, 0x0F)
        val SURFACE = Color.rgb(0x15, 0x15, 0x1C)
        val AQUA = Color.rgb(0x5E, 0xEA, 0xD4)
        val TEXT = Color.rgb(0xF4, 0xF4, 0xF5)
        val MUTED = Color.rgb(0xA1, 0xA1, 0xAA)
        val ERROR = Color.rgb(0xFC, 0xA5, 0xA5)
        const val TV_SCALE = 0.5f // sizes above are 1920x1080 px; a 1080p TV is 960x540 dp
        const val SCREEN_CHECK_MS = 30_000L
    }
}
