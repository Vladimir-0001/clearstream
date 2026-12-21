package com.clearstream.android

import android.app.PictureInPictureParams
import android.content.ComponentName
import android.content.pm.ActivityInfo
import android.content.res.Configuration
import android.os.Build
import android.os.Bundle
import android.util.Rational
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.viewModels
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Home
import androidx.compose.material.icons.filled.Search
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material3.Icon
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.NavigationBarItemDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import androidx.media3.session.MediaController
import androidx.media3.session.SessionToken
import com.clearstream.android.player.PlaybackService
import com.clearstream.android.ui.AppModel
import com.clearstream.android.ui.Brand
import com.clearstream.android.ui.ClearstreamTheme
import com.clearstream.android.ui.DetailScreen
import com.clearstream.android.ui.Focusable
import com.clearstream.android.ui.HomeScreen
import com.clearstream.android.ui.LocalTv
import com.clearstream.android.ui.Loading
import com.clearstream.android.ui.PlayerScreen
import com.clearstream.android.ui.Screen
import com.clearstream.android.ui.SearchScreen
import com.clearstream.android.ui.SettingsScreen
import com.clearstream.android.ui.SignInScreen
import com.clearstream.android.ui.Wordmark
import com.google.common.util.concurrent.ListenableFuture

class MainActivity : ComponentActivity() {
    private val model: AppModel by viewModels()
    private val inPip = mutableStateOf(false)
    private var controllerFuture: ListenableFuture<MediaController>? = null

    private var intro: StaticIntro? = null

    override fun onUserInteraction() {
        intro?.dismiss()
        super.onUserInteraction()
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        enableEdgeToEdge()
        super.onCreate(savedInstanceState)
        val tv = graph.isTv
        openLink(intent)
        setContent {
            CompositionLocalProvider(LocalTv provides tv) {
                ClearstreamTheme { Root(model, inPip.value) }
            }
        }
        if (!tv && savedInstanceState == null && intent.action == android.content.Intent.ACTION_MAIN &&
            intent.data == null && android.provider.Settings.Global.getFloat(
                contentResolver, android.provider.Settings.Global.ANIMATOR_DURATION_SCALE, 1f
            ) > 0f) {
            val curtain = StaticIntro(this) { intro = null }
            intro = curtain
            val fill = android.view.ViewGroup.LayoutParams.MATCH_PARENT
            addContentView(curtain, android.view.ViewGroup.LayoutParams(fill, fill))
            curtain.start()
        }
    }

    override fun onNewIntent(intent: android.content.Intent) {
        intro?.dismiss()
        super.onNewIntent(intent)
        openLink(intent)
    }

    /** `clearstream://play/<media id>` from the TV home screen: resume that file. */
    private fun openLink(intent: android.content.Intent?) {
        com.clearstream.android.tv.WatchNext.mediaIdFrom(intent?.data)?.let { model.playMediaId(it) }
    }

    /** Day 22 (tv/Who.kt): the key that woke a TV left 30 minutes; its repeats and release are eaten too. */
    private val wakeKey = com.clearstream.android.tv.WakeKey()

    /**
     * Day 22: a TV left longer than [com.clearstream.android.tv.Who.IDLE_MS] asks Who's watching? first (never in the
     * player); that key only wakes it, so nothing happens as the person who was watching before. Every other key is use.
     */
    override fun dispatchKeyEvent(event: android.view.KeyEvent): Boolean {
        if (graph.isTv) {
            val down = event.action == android.view.KeyEvent.ACTION_DOWN
            if (wakeKey.eats(event.keyCode, down, event.repeatCount)) return true
            if (down) when (com.clearstream.android.tv.Who.key(model.whoDue(), model.whos != null)) {
                com.clearstream.android.tv.Who.Key.WAKE -> {
                    wakeKey.woke(event.keyCode)
                    model.askWhoNow()
                    return true
                }
                com.clearstream.android.tv.Who.Key.USE -> model.touch()
                com.clearstream.android.tv.Who.Key.ASKING -> Unit // review A3: browsing the tiles isn't the last person's use
            }
        }
        return super.dispatchKeyEvent(event)
    }

    override fun onStart() {
        super.onStart()
        // Day 22: the TV comes back to the front after 30 minutes (Android TV keeps the app): ask then, not at the next key.
        if (graph.isTv && model.whoDue()) model.askWhoNow()
        graph.playback.cameBack() // day 10: a session parked on leaving comes back with the app's next request for it
        // Binding a controller starts the playback service: notification, lock screen and remote keys.
        controllerFuture = MediaController.Builder(this, SessionToken(this, ComponentName(this, PlaybackService::class.java))).buildAsync()
    }

    override fun onStop() {
        intro?.dismiss()
        super.onStop()
        controllerFuture?.let { MediaController.releaseFuture(it) }
        controllerFuture = null
        // A TV leaving the app (Home button) stops the film; a phone keeps playing (PiP or background audio).
        // Day 17 (docs/PLAY-NOW.md "Day 17: Android UI"): during a load too; its setSource played it behind the Home screen.
        if (graph.isTv && !isChangingConfigurations) {
            graph.playback.player.pause()
            graph.playback.pausedWhileLoading()
        }
        // Day 23 review S1: a Get & play wait stops on leaving (a copy with data is kept for the next press). Left
        // running, its Play started the film behind the TV's Home screen, or as a phone's background audio.
        if (!isChangingConfigurations) model.stopGetting()
        // Day 10 (docs/PLAY-NOW.md "Day 10: apps"): left with the film paused: the NAS frees its session at once.
        if (!isChangingConfigurations) graph.playback.left(pip = Build.VERSION.SDK_INT >= 24 && isInPictureInPictureMode)
    }

    /** Leaving the app mid-film on a phone: continue in Picture in Picture. */
    override fun onUserLeaveHint() {
        super.onUserLeaveHint()
        if (canPip()) runCatching { enterPictureInPictureMode(pipParams()) }
    }

    private fun canPip(): Boolean = !graph.isTv && Build.VERSION.SDK_INT >= 26 && graph.settings.pipOnLeave &&
        model.screen == Screen.Player && graph.playback.player.isPlaying &&
        packageManager.hasSystemFeature("android.software.picture_in_picture")

    private fun pipParams(): PictureInPictureParams {
        val aspect = graph.playback.state.value.videoAspect.coerceIn(0.42f, 2.38f)
        val b = PictureInPictureParams.Builder().setAspectRatio(Rational((aspect * 1000).toInt(), 1000))
        if (Build.VERSION.SDK_INT >= 31) b.setAutoEnterEnabled(canPip()).setSeamlessResizeEnabled(true)
        return b.build()
    }

    fun updatePip() {
        if (Build.VERSION.SDK_INT >= 31 && !graph.isTv) runCatching { setPictureInPictureParams(pipParams()) }
    }

    override fun onPictureInPictureModeChanged(isInPictureInPictureMode: Boolean, newConfig: Configuration) {
        super.onPictureInPictureModeChanged(isInPictureInPictureMode, newConfig)
        inPip.value = isInPictureInPictureMode
        // The PiP window was closed (not expanded): stop, as a closed player should.
        if (!isInPictureInPictureMode && !lifecycle.currentState.isAtLeast(androidx.lifecycle.Lifecycle.State.STARTED)) {
            graph.playback.player.pause()
            graph.playback.pausedWhileLoading() // Day 17: a load on its way stays paused too
        }
    }

    /** The player fills the screen: landscape on phones, system bars hidden. */
    fun immersive(on: Boolean) {
        val c = WindowCompat.getInsetsController(window, window.decorView)
        if (on) {
            c.systemBarsBehavior = WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
            c.hide(WindowInsetsCompat.Type.systemBars())
            if (!graph.isTv) requestedOrientation = ActivityInfo.SCREEN_ORIENTATION_SENSOR_LANDSCAPE
        } else {
            c.show(WindowInsetsCompat.Type.systemBars())
            if (!graph.isTv) requestedOrientation = ActivityInfo.SCREEN_ORIENTATION_UNSPECIFIED
        }
    }
}

@Composable
private fun Root(model: AppModel, pip: Boolean) {
    val tv = LocalTv.current
    val activity = androidx.compose.ui.platform.LocalContext.current as MainActivity
    val signedIn = model.signedIn
    val playing by model.graph.playback.state.collectAsState()
    val screen = model.screen
    LaunchedEffect(screen == Screen.Player) { activity.immersive(screen == Screen.Player) }
    LaunchedEffect(playing.playing, screen) { activity.updatePip() }
    // Day 22: a film plays for hours without a key; the player counts as use, so its end doesn't ask who's watching.
    if (tv && screen == Screen.Player) LaunchedEffect(Unit) { while (true) { kotlinx.coroutines.delay(60_000); model.touch() } }
    val whos = if (tv) model.whos else null
    BackHandler(enabled = whos == null && signedIn == true && model.stack.size > 1) { model.back() }

    Box(Modifier.fillMaxSize().background(Brand.Ink)) {
        when {
            whos != null -> com.clearstream.android.ui.WhosScreen(model, whos)
            signedIn == null -> Loading()
            signedIn == false -> SignInScreen(model)
            screen == Screen.Player -> PlayerScreen(model, pip)
            tv -> Column(Modifier.fillMaxSize()) {
                TvTabs(model)
                Box(Modifier.weight(1f)) { Content(model, screen) }
            }
            else -> Column(Modifier.fillMaxSize()) {
                Row(Modifier.fillMaxWidth().statusBarsPadding().padding(horizontal = 16.dp, vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
                    Wordmark(height = 18.dp)
                }
                Box(Modifier.weight(1f)) { Content(model, screen) }
                PhoneTabs(model)
            }
        }
    }
}

@Composable
private fun Content(model: AppModel, screen: Screen) {
    when (screen) {
        Screen.Home -> HomeScreen(model)
        Screen.Search -> SearchScreen(model)
        Screen.Settings -> SettingsScreen(model)
        is Screen.Detail -> DetailScreen(model, screen.item)
        is Screen.Catalog -> com.clearstream.android.ui.CatalogScreen(model, screen.title) // day 23: Get & play
        Screen.Player -> Unit
    }
}

private val Tabs = listOf(Triple(Screen.Home, "Home", Icons.Filled.Home), Triple(Screen.Search, "Search", Icons.Filled.Search),
    Triple(Screen.Settings, "Settings", Icons.Filled.Settings))

@Composable
private fun PhoneTabs(model: AppModel) {
    val root = model.stack.getOrNull(1)?.takeIf { it == Screen.Search || it == Screen.Settings } ?: Screen.Home
    NavigationBar(containerColor = Brand.Surface) {
        for ((screen, label, icon) in Tabs) {
            NavigationBarItem(
                selected = root == screen, onClick = { model.tab(screen) }, icon = { Icon(icon, label) }, label = { Text(label) },
                colors = NavigationBarItemDefaults.colors(selectedIconColor = Brand.Ink, indicatorColor = Brand.Aqua,
                    unselectedIconColor = Brand.Muted, unselectedTextColor = Brand.Muted, selectedTextColor = Brand.Text),
            )
        }
    }
}

@Composable
private fun TvTabs(model: AppModel) {
    val root = model.stack.getOrNull(1)?.takeIf { it == Screen.Search || it == Screen.Settings } ?: Screen.Home
    Row(Modifier.fillMaxWidth().padding(start = 48.dp, end = 48.dp, top = 24.dp, bottom = 4.dp), verticalAlignment = Alignment.CenterVertically) {
        Wordmark(height = 24.dp)
        Spacer(Modifier.width(36.dp))
        for ((screen, label, _) in Tabs) {
            val selected = root == screen
            Focusable(onClick = { model.tab(screen) }, shape = RoundedCornerShape(20.dp), modifier = Modifier.padding(end = 12.dp)) { focused ->
                Text(
                    label, fontSize = 18.sp, fontWeight = FontWeight.SemiBold,
                    color = if (focused || selected) Brand.Ink else Brand.Muted,
                    modifier = Modifier
                        .background(
                            when {
                                focused -> Brush.linearGradient(listOf(Brand.Text, Brand.Text))
                                selected -> Brand.Gradient
                                else -> Brush.linearGradient(listOf(Brand.Ink, Brand.Ink))
                            },
                        )
                        .padding(horizontal = 18.dp, vertical = 8.dp),
                )
            }
        }
    }
}
