package com.clearstream.android.ui

import android.view.KeyEvent as AndroidKey
import android.view.ViewGroup
import androidx.activity.compose.BackHandler
import androidx.annotation.OptIn
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.focusable
import androidx.compose.foundation.gestures.detectHorizontalDragGestures
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsFocusedAsState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.ClosedCaption
import androidx.compose.material.icons.filled.Forward10
import androidx.compose.material.icons.filled.Pause
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.filled.Replay
import androidx.compose.material.icons.filled.Replay10
import androidx.compose.material.icons.filled.SkipNext
import androidx.compose.material.icons.filled.Speed
import androidx.compose.material.icons.filled.VolumeUp
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.focus.focusProperties
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.onKeyEvent
import androidx.compose.ui.input.key.onPreviewKeyEvent
import androidx.compose.ui.input.key.type
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.isTraversalGroup
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.traversalIndex
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.lifecycle.compose.LifecycleResumeEffect
import androidx.media3.common.util.UnstableApi
import androidx.media3.ui.AspectRatioFrameLayout
import androidx.media3.ui.CaptionStyleCompat
import androidx.media3.ui.PlayerView
import com.clearstream.android.player.EndCard
import com.clearstream.android.player.Mode
import com.clearstream.android.player.PlaybackController
import com.clearstream.android.player.PlayRequest
import com.clearstream.android.player.PlayerState
import com.clearstream.android.player.ScreensCard
import com.clearstream.android.player.clock
import com.clearstream.android.api.Reach
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

private val Speeds = listOf(1f, 1.25f, 1.5f, 0.5f, 0.75f)

@OptIn(UnstableApi::class)
@Composable
fun PlayerScreen(model: AppModel, pip: Boolean) {
    val tv = LocalTv.current
    val controller = model.graph.playback
    val state by controller.state.collectAsState()
    var visible by remember { mutableStateOf(true) }
    var lastTouch by remember { mutableLongStateOf(System.currentTimeMillis()) }
    var scrubbing by remember { mutableStateOf<Double?>(null) }
    val stage = remember { FocusRequester() }
    var onStage by remember { mutableStateOf(false) } // D15-3: the stage itself has focus (not a control in it)
    val cardFirst = remember { FocusRequester() } // D15-3: the end card's first button
    val playButton = remember { FocusRequester() }
    val scrubber = remember { FocusRequester() }
    // Day 11 (ControlsFocus): the Audio and Subtitles buttons, the control the viewer was on, and when the controls went.
    val audioButton = remember { FocusRequester() }
    val subsButton = remember { FocusRequester() }
    var focused by remember { mutableStateOf<String?>(null) } // read only in effects: no recomposition
    var leftAt by remember { mutableLongStateOf(0L) }
    val onFocused: (String) -> Unit = { focused = it }
    var seekFocus by remember { mutableStateOf(false) } // controls shown by a D-pad skip: focus the scrubber
    var menu by remember { mutableStateOf<String?>(null) } // D9-1: the Audio or Subtitles menu open, by its label
    val poke: () -> Unit = {
        visible = true
        lastTouch = System.currentTimeMillis()
        controller.touch()
    }

    // Controls fade 3 s after the last touch or key while playing; they stay while paused, loading or failing.
    // D9-1: an open menu keeps them up to 25 s from the last touch (ControlsHide); fading closes it.
    LaunchedEffect(visible, lastTouch, state.playing, scrubbing, menu) {
        if (!visible) return@LaunchedEffect
        val wait = ControlsHide.after(state.playing, menu != null, scrubbing != null) ?: return@LaunchedEffect
        delay(wait)
        leftAt = System.currentTimeMillis()
        visible = false
        menu = null
        runCatching { stage.requestFocus() }
    }
    // D11-4 (PlayerKeys): paused, the controls stay drawn; [focusAsk] puts the remote back on them when it was off them.
    val paused = !state.playing && !(state.loading || state.buffering)
    var focusAsk by remember { mutableIntStateOf(0) }
    val focusPlay: () -> Unit = {
        leftAt = 0L // on Play, not back where the viewer was (ControlsFocus.back)
        seekFocus = false
        visible = true
        lastTouch = System.currentTimeMillis()
        focusAsk++
    }
    val hide: () -> Unit = {
        leftAt = System.currentTimeMillis()
        visible = false
        runCatching { stage.requestFocus() }
    }
    // Day 18 (WaitWatch): words over a long wait's spinner. A hand-over is a new episode of the same show in this player.
    var waitSaid by remember { mutableStateOf<String?>(null) }
    var handover by remember { mutableStateOf(false) }
    var lastRequest by remember { mutableStateOf(state.request) }
    LaunchedEffect(state.request) {
        if (WaitWatch.handover(lastRequest, state.request)) handover = true
        lastRequest = state.request
    }
    val waiting = (state.loading || state.buffering) && state.error == null
    LaunchedEffect(state.playing, waiting) {
        if (state.playing && !waiting) handover = false // its picture came: a later wait is that episode's own
    }
    LaunchedEffect(waiting, state.request) {
        waitSaid = null
        if (!waiting) return@LaunchedEffect
        val watch = WaitWatch()
        val uid = android.os.Process.myUid()
        while (true) {
            val now = android.os.SystemClock.elapsedRealtime()
            waitSaid = watch.sample(now, android.net.TrafficStats.getUidRxBytes(uid),
                controller.player.bufferedPosition, handover, starting = state.loading) // loading: no first frame yet
            if (watch.probeDue(now, state.loading)) launch { watch.heard(model.api.healthz()) } // day 19: whose silence
            delay(WaitWatch.EVERY_MS)
        }
    }
    // D11-4: back from Home (the TV paused the film on leaving), the remote goes back on the controls.
    LifecycleResumeEffect(tv) {
        if (tv) focusPlay()
        onPauseOrDispose { }
    }
    LaunchedEffect(visible, focusAsk) {
        if (visible && tv) {
            // Day 11: back where the viewer was (Audio after an Audio change), not always on Play (ControlsFocus).
            val target = ControlsFocus.back(seekFocus, focused, leftAt, System.currentTimeMillis(), RESTORABLE)
            val requester = when (target) {
                ControlsFocus.SCRUBBER -> scrubber
                AUDIO -> audioButton
                SUBTITLES -> subsButton
                else -> playButton
            }
            runCatching { requester.requestFocus() }.onFailure { runCatching { playButton.requestFocus() } }
        } else runCatching { stage.requestFocus() }
        if (!visible) seekFocus = false
    }
    // D11-4: Back on the TV (PlayerKeys.back). Taken from the key first (below), before Compose moves focus with it; this
    // handler is for a Back that comes with nothing focused.
    val backAction = PlayerKeys.back(visible, paused)
    val onBack: (PlayerKeys.Back) -> Unit = { action ->
        when (action) {
            PlayerKeys.Back.HIDE -> hide()
            PlayerKeys.Back.FOCUS_PLAY -> focusPlay()
            PlayerKeys.Back.CLOSE -> model.closePlayer()
        }
    }
    BackHandler(enabled = tv && state.error == null && backAction != PlayerKeys.Back.CLOSE) { onBack(backAction) }
    // Day 17 (MediaKeys): the media Play/Pause keys, also while a load is on its way (`playing` is false then).
    val onMediaKey: (MediaKeys.Key) -> Unit = { key ->
        when (MediaKeys.action(key, state.playing, state.loading)) {
            MediaKeys.Action.TOGGLE -> controller.togglePlay()
            MediaKeys.Action.KEEP_PAUSED -> { controller.player.pause(); controller.pausedWhileLoading() }
            MediaKeys.Action.RESUME -> controller.player.play()
            MediaKeys.Action.NONE -> Unit
        }
    }

    val context = LocalContext.current
    DisposableEffect(Unit) {
        onDispose { }
    }

    Box(
        Modifier
            .fillMaxSize()
            .background(Color.Black)
            .onPreviewKeyEvent { e ->
                if (e.type == KeyEventType.KeyDown) lastTouch = System.currentTimeMillis()
                // D11-4: the TV's Back, down and up, before the focused control sees it (PlayerKeys.back).
                if (tv && state.error == null && e.nativeKeyEvent.keyCode == AndroidKey.KEYCODE_BACK) {
                    if (e.type == KeyEventType.KeyDown && e.nativeKeyEvent.repeatCount == 0) onBack(PlayerKeys.back(visible, paused))
                    return@onPreviewKeyEvent true
                }
                // Media keys work everywhere: remotes, keyboards, headsets.
                if (e.type != KeyEventType.KeyDown) return@onPreviewKeyEvent false
                if (MediaKeys.repeatEaten(e.nativeKeyEvent.keyCode, e.nativeKeyEvent.repeatCount)) return@onPreviewKeyEvent true // day 24: once per press
                when (e.nativeKeyEvent.keyCode) {
                    AndroidKey.KEYCODE_MEDIA_PLAY_PAUSE, AndroidKey.KEYCODE_SPACE -> { controller.togglePlay(); poke(); true }
                    AndroidKey.KEYCODE_MEDIA_PLAY -> { onMediaKey(MediaKeys.Key.PLAY); true }
                    AndroidKey.KEYCODE_MEDIA_PAUSE -> { onMediaKey(MediaKeys.Key.PAUSE); true }
                    AndroidKey.KEYCODE_MEDIA_FAST_FORWARD -> { controller.seekBy(10.0); poke(); true }
                    AndroidKey.KEYCODE_MEDIA_REWIND -> { controller.seekBy(-10.0); poke(); true }
                    AndroidKey.KEYCODE_MEDIA_NEXT -> { if (state.next != null) controller.playNext(); true }
                    else -> false
                }
            }
            .focusRequester(stage)
            .onKeyEvent { e ->
                // Controls hidden: the stage has focus. Centre plays/pauses, left/right skip 10 s, up/down show.
                if (e.type != KeyEventType.KeyDown || visible) return@onKeyEvent false
                // D11-4: paused, the controls are drawn: an arrow puts the remote on them, not a skip (PlayerKeys).
                // D15-3: not while the end card shows: an arrow from its buttons passes on to Compose's focus move (the
                // card's own Right/Left), and one with the remote on the bare picture goes to the card (EndCardKeys).
                val arrow = e.key == Key.DirectionLeft || e.key == Key.DirectionRight || e.key == Key.DirectionUp || e.key == Key.DirectionDown
                if (arrow) when (EndCardKeys.arrow(paused, EndCard.shows(state), onStage)) {
                    EndCardKeys.Arrow.PASS -> return@onKeyEvent false
                    EndCardKeys.Arrow.CARD -> { runCatching { cardFirst.requestFocus() }; return@onKeyEvent true }
                    EndCardKeys.Arrow.CONTROLS -> { focusPlay(); return@onKeyEvent true }
                    EndCardKeys.Arrow.SKIP -> Unit
                }
                when (e.key) {
                    Key.DirectionCenter, Key.Enter, Key.NumPadEnter -> { controller.togglePlay(); poke(); true }
                    Key.DirectionLeft -> { seekFocus = true; controller.seekBy(-10.0); poke(); true }
                    Key.DirectionRight -> { seekFocus = true; controller.seekBy(10.0); poke(); true }
                    Key.DirectionUp, Key.DirectionDown -> { poke(); true }
                    else -> false
                }
            }
            .onFocusChanged { onStage = it.isFocused } // D15-3: the stage's own focus, not a child's
            .focusable()
            .pointerInput(Unit) {
                // A tap only shows or hides the controls; it never pauses (docs/BRAND.md). Double tap sides skip.
                detectTapGestures(
                    onTap = { if (visible) visible = false else poke() },
                    onDoubleTap = { o ->
                        if (o.x < size.width / 3f) controller.seekBy(-10.0)
                        else if (o.x > size.width * 2 / 3f) controller.seekBy(10.0)
                        poke()
                    },
                )
            },
    ) {
        AndroidView(
            factory = { ctx ->
                PlayerView(ctx).apply {
                    useController = false
                    setShowBuffering(PlayerView.SHOW_BUFFERING_NEVER)
                    resizeMode = AspectRatioFrameLayout.RESIZE_MODE_FIT
                    keepScreenOn = true
                    isFocusable = false
                    layoutParams = ViewGroup.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT)
                    // Day 28 (SubtitleStyle): white with a black outline and no box, unless the member set Android's own.
                    val captions = ctx.getSystemService(android.content.Context.CAPTIONING_SERVICE)
                        as? android.view.accessibility.CaptioningManager
                    if (SubtitleStyle.ours(captions?.isEnabled == true)) subtitleView?.apply {
                        setStyle(CaptionStyleCompat(SubtitleStyle.FOREGROUND, SubtitleStyle.BACKGROUND, SubtitleStyle.WINDOW,
                            CaptionStyleCompat.EDGE_TYPE_OUTLINE, SubtitleStyle.EDGE, null))
                        setFractionalTextSize(SubtitleStyle.TEXT_SIZE)
                        setBottomPaddingFraction(SubtitleStyle.BOTTOM)
                    }
                    player = controller.player
                }
            },
            onRelease = { it.player = null },
            modifier = Modifier.fillMaxSize(),
        )
        if (pip) return@Box

        val busy = state.loading || state.buffering
        if (busy && state.error == null) {
            CircularProgressIndicator(color = Brand.Aqua, modifier = Modifier.align(Alignment.Center).size(56.dp))
        }
        // Day 11 review (D11-14): the words show whenever the controls are drawn (PlayerNote), so the download edge's
        // pause says why, and TalkBack reads them as they come (a polite live region).
        // Day 18 (WaitWatch): a long wait with no words of the controller's own says what it waits for.
        (state.note ?: waitSaid?.takeIf { busy })?.takeIf { PlayerNote.shows(it, state.error, busy, visible, state.playing) }?.let { note ->
            Text(note, color = Brand.Text, modifier = Modifier.align(Alignment.Center).padding(top = 120.dp)
                .semantics { liveRegion = LiveRegionMode.Polite }
                .background(Color(0xAA000000), RoundedCornerShape(16.dp)).padding(horizontal = 14.dp, vertical = 6.dp))
        }
        // "Started here. Playback on your other screen (…) was stopped…" (day 3): shown with or without the controls.
        // D14-11 (day 15): under the controls' heading (PlayerNote.noticeTopDp), not across its episode line.
        val noticeTop = PlayerNote.noticeTopDp(tv, LocalDensity.current.fontScale).dp
        state.notice?.takeIf { state.error == null }?.let { notice ->
            Text(notice, color = Brand.Text, modifier = Modifier.align(Alignment.TopCenter).safeDrawingPadding().padding(top = noticeTop, start = 24.dp, end = 24.dp)
                .background(Color(0xAA000000), RoundedCornerShape(16.dp)).padding(horizontal = 14.dp, vertical = 6.dp))
        }

        AnimatedVisibility(PlayerNote.controlsDrawn(visible, state.error, state.playing, busy), enter = fadeIn(), exit = fadeOut()) {
            Controls(model, controller, state, tv, ControlFocus(playButton, scrubber, audioButton, subsButton, onFocused),
                scrubbing, { scrubbing = it }, poke, menu, { menu = it })
        }

        // Last 20 s of an episode: Watch Credits / Next Episode, the Next button filling as the countdown runs.
        val left = state.duration - state.position
        // Day 19 (item 3): the card can now come at the credits, minutes before the end, so Watch Credits puts it away for
        // this episode (it only showed the controls); the save is still the end (EndCard.watchPoint), as the TV web's.
        var creditsWatched by remember(state.request) { mutableStateOf(false) }
        // D19-2: Next pressed before the end, its ask still on its way: its words in the card's place (EndCard.fetching).
        if (EndCard.nextCard(state, left) && !creditsWatched) { // day 12: not over the end card
            NextCard(state, left, onNext = { controller.playNext() }, onCredits = { creditsWatched = true; poke() },
                modifier = Modifier.align(Alignment.BottomEnd).safeDrawingPadding().padding(end = 32.dp, bottom = 120.dp))
        }
        if (EndCard.fetching(state)) state.nextWait?.let { words ->
            Text(words, color = Brand.Text, modifier = Modifier.align(Alignment.BottomEnd).safeDrawingPadding()
                .padding(start = 32.dp, end = 32.dp, bottom = 120.dp).widthIn(max = 520.dp)
                .semantics { liveRegion = LiveRegionMode.Polite }
                .background(Brand.Surface, RoundedCornerShape(12.dp)).padding(horizontal = 16.dp, vertical = 12.dp))
        }
        // D16-2: the next episode can't play yet (missing, or downloading with nothing to play): its words there instead.
        if (EndCard.waitCard(state, left)) state.nextWords?.let { words ->
            Text(words, color = Brand.Text, modifier = Modifier.align(Alignment.BottomEnd).safeDrawingPadding()
                .padding(start = 32.dp, end = 32.dp, bottom = 120.dp).widthIn(max = 520.dp)
                .background(Brand.Surface, RoundedCornerShape(12.dp)).padding(horizontal = 16.dp, vertical = 12.dp))
        }

        // Day 12 (EndCard): at a real end, a card in the middle says so: Watch again, the next episode, Close.
        if (EndCard.shows(state)) {
            val first = cardFirst // D15-3: the stage's arrows put the remote here too
            LaunchedEffect(state.atEnd, tv) { if (tv) runCatching { first.requestFocus() } }
            // D12-14: the card is its own traversal group, read heading first, then its buttons left to right
            // (EndCard.buttons: each its traversalIndex); the screen reader had them reversed.
            // D13-3: and the card is read first while it shows (EndCard.TRAVERSAL), before the controls drawn under it.
            Column(
                Modifier.align(Alignment.Center).widthIn(max = 520.dp).background(Brand.Surface, RoundedCornerShape(12.dp)).padding(24.dp)
                    .semantics { isTraversalGroup = true; traversalIndex = EndCard.TRAVERSAL },
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                Text(EndCard.heading(state), color = Brand.Text, fontSize = 20.sp, fontWeight = FontWeight.SemiBold,
                    modifier = Modifier.semantics { traversalIndex = -2f; heading() })
                state.request?.let { r ->
                    Text(listOfNotNull(r.title, r.subtitle).joinToString(" · "), color = Brand.Muted, maxLines = 2, overflow = TextOverflow.Ellipsis,
                        modifier = Modifier.semantics { traversalIndex = -1f })
                }
                // Day 13 (D12-17): the next episode is on its way, read after the title line.
                EndCard.onItsWay(state)?.let { words ->
                    Text(words, color = Brand.Text, modifier = Modifier.semantics { traversalIndex = -0.5f })
                }
                // D19-2 (NextFetch): the next episode is being asked for; a frozen NAS sat behind a silent card.
                state.nextWait?.let { words ->
                    Text(words, color = Brand.Text, modifier = Modifier.semantics { traversalIndex = -0.4f; liveRegion = LiveRegionMode.Polite })
                }
                Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                    // D14-4: Right and Left move within the card (EndCard.right/left); the first Right went to Replay under it.
                    // D15-3: that took the stage's arrows passing on (EndCardKeys.arrow), and Up and Down stay on the
                    // card too: under it are the seek bar and Back 10, where an arrow seeks out of the ended state.
                    val buttons = EndCard.buttons(state)
                    val requesters = remember { EndCard.Button.entries.associateWith { FocusRequester() } }
                    buttons.forEachIndexed { i, button ->
                        val self = requesters.getValue(button)
                        val order = Modifier.semantics { traversalIndex = i.toFloat() }
                            .focusRequester(self)
                            .focusProperties { // at either end the press stays on the button
                                this.right = requesters.getValue(EndCard.right(buttons, button) ?: button)
                                this.left = requesters.getValue(EndCard.left(buttons, button) ?: button)
                                this.up = self
                                this.down = self
                            }
                        val focusFirst = if (i == 0) order.focusRequester(first) else order
                        when (button) {
                            EndCard.Button.NEXT -> state.next?.let { n ->
                                CsButton("Next Episode · S${n.season} E${n.episode}", { controller.playNext() }, icon = Icons.Filled.SkipNext,
                                    primary = true, modifier = focusFirst)
                            }
                            EndCard.Button.AGAIN -> CsButton("Watch again", { controller.togglePlay(); poke() }, icon = Icons.Filled.Replay,
                                primary = state.next == null, modifier = focusFirst)
                            EndCard.Button.CLOSE -> CsButton("Close", { model.closePlayer() }, modifier = focusFirst)
                        }
                    }
                }
            }
        }

        state.error?.let { error ->
            Column(
                Modifier.align(Alignment.Center).widthIn(max = 520.dp).background(Brand.Surface, RoundedCornerShape(12.dp)).padding(24.dp),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                val damaged = state.damagedAt != null // its encoder stopped twice near one spot (day 6)
                // Day 8: the screen limit names the screen that took this one's place, with "Play here instead"
                // (ScreensCard). Try again isn't offered there: it only got the same answer.
                val taken = !damaged && ScreensCard.shows(state)
                Text(when {
                    damaged -> "This copy is damaged"
                    taken -> "Playing on too many screens"
                    else -> "Can't play this right now"
                }, color = Brand.Text, fontSize = 20.sp, fontWeight = FontWeight.SemiBold)
                Text(error, color = Brand.Muted)
                state.said?.takeIf { taken }?.let { Text(it, color = Brand.Bad) }
                Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                    when {
                        taken -> CsButton("Play here instead", { controller.takeBack() }, icon = Icons.Filled.PlayArrow, primary = true,
                            enabled = !state.takingBack, modifier = Modifier.focusRequester(playButton))
                        !damaged -> CsButton("Try again", { controller.retry() }, primary = true, modifier = Modifier.focusRequester(playButton))
                        controller.damageSkipTarget() != null ->
                            CsButton("Skip ahead 1 minute", { controller.skipDamage() }, primary = true, modifier = Modifier.focusRequester(playButton))
                    }
                    CsButton("Back", { model.closePlayer() },
                        primary = damaged && controller.damageSkipTarget() == null,
                        modifier = if (damaged && controller.damageSkipTarget() == null) Modifier.focusRequester(playButton) else Modifier)
                }
            }
        }
    }
}

@Composable
private fun Controls(
    model: AppModel,
    controller: PlaybackController,
    state: PlayerState,
    tv: Boolean,
    focus: ControlFocus,
    scrubbing: Double?,
    setScrubbing: (Double?) -> Unit,
    poke: () -> Unit,
    menu: String?,
    setMenu: (String?) -> Unit,
) {
    val request = state.request
    // D9-1: opening, moving in and closing a menu are touches; which one is open is the player's (its fade timer).
    val menus = MenuState(menu, { setMenu(it); poke() }, poke)
    Box(Modifier.fillMaxSize().background(
        Brush.verticalGradient(0f to Color(0xAA000000), 0.25f to Color.Transparent, 0.65f to Color.Transparent, 1f to Color(0xCC000000)),
    )) {
        Row(Modifier.align(Alignment.TopStart).safeDrawingPadding().padding(12.dp), verticalAlignment = Alignment.CenterVertically) {
            if (!tv) RoundIcon(Icons.AutoMirrored.Filled.ArrowBack, "Back", 44) { model.closePlayer() }
            Column(Modifier.padding(start = 12.dp)) {
                Text(request?.title ?: "", color = Brand.Text, fontSize = if (tv) 26.sp else 18.sp, fontWeight = FontWeight.SemiBold,
                    maxLines = 1, overflow = TextOverflow.Ellipsis)
                request?.subtitle?.let { Text(it, color = Brand.Muted, fontSize = if (tv) 18.sp else 14.sp, maxLines = 1) }
            }
        }
        if (!tv && !EndCard.shows(state)) { // day 12: at the end, the end card has the centre (and Watch again)
            // Touch: big back 10 / play / forward 10 in the centre.
            Row(Modifier.align(Alignment.Center), horizontalArrangement = Arrangement.spacedBy(40.dp), verticalAlignment = Alignment.CenterVertically) {
                RoundIcon(Icons.Filled.Replay10, "Back 10 seconds", 56) { controller.seekBy(-10.0); poke() }
                RoundIcon(playIcon(state), EndCard.playLabel(state), 76) { // day 12: "Watch again" at the end
                    controller.togglePlay(); poke()
                }
                RoundIcon(Icons.Filled.Forward10, "Forward 10 seconds", 56) { controller.seekBy(10.0); poke() }
            }
        }
        Column(Modifier.align(Alignment.BottomCenter).fillMaxWidth().safeDrawingPadding().padding(horizontal = if (tv) 48.dp else 16.dp, vertical = 12.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Scrubber(state, controller, scrubbing, setScrubbing, poke,
                    Modifier.weight(1f).focusRequester(focus.scrubber).onFocusChanged { if (it.isFocused) focus.on(ControlsFocus.SCRUBBER) })
                Text(
                    clock(state.duration - (scrubbing ?: state.position), negative = true),
                    color = Brand.Text, fontSize = if (tv) 18.sp else 14.sp, modifier = Modifier.padding(start = 12.dp),
                )
            }
            Row(Modifier.fillMaxWidth().padding(top = 8.dp), verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(if (tv) 14.dp else 8.dp)) {
                if (tv) {
                    RoundIcon(playIcon(state), EndCard.playLabel(state), 52,
                        Modifier.focusRequester(focus.play).onFocusChanged { if (it.isFocused) focus.on(ControlsFocus.PLAY) }) { controller.togglePlay(); poke() }
                    RoundIcon(Icons.Filled.Replay10, "Back 10 seconds", 44, focus.other("Back 10")) { controller.seekBy(-10.0); poke() }
                    RoundIcon(Icons.Filled.Forward10, "Forward 10 seconds", 44, focus.other("Forward 10")) { controller.seekBy(10.0); poke() }
                }
                CacheLabel(state, Modifier.weight(1f))
                // Day 9 review fixes: a file played directly (the NAS can't convert it) plays only its own default track,
                // so no Audio menu claims another one.
                if (state.audioTracks.size > 1 && state.mode != Mode.DIRECT) {
                    Menu(menus, focus.audio, focus.on, Icons.Filled.VolumeUp, AUDIO, state.audioTracks.mapIndexed { i, a ->
                        (listOfNotNull(a.title, a.language?.uppercase(), a.channels?.let { "$it ch" }).joinToString(" · ").ifBlank { "Track ${i + 1}" }) to (i == state.audio)
                    }) { i -> controller.setAudio(i); poke() }
                }
                if (state.subtitleTracks.isNotEmpty()) {
                    Menu(menus, focus.subtitles, focus.on, Icons.Filled.ClosedCaption, SUBTITLES,
                        listOf("Off" to (state.subtitle == null)) + state.subtitleTracks.map { it.label.ifBlank { it.id } to (it.id == state.subtitle) },
                    ) { i -> controller.setSubtitle(if (i == 0) null else state.subtitleTracks[i - 1].id); poke() }
                }
                CsButton("Speed (${state.speed.toString().removeSuffix(".0")}x)", {
                    controller.setSpeed(Speeds[(Speeds.indexOf(state.speed) + 1) % Speeds.size]); poke()
                }, icon = Icons.Filled.Speed, modifier = focus.other("Speed"))
                // D12-14: not while the end card shows its own Next Episode (one Next, not two).
                if (EndCard.barNext(state)) CsButton("Next Episode", { controller.playNext() }, icon = Icons.Filled.SkipNext, modifier = focus.other("Next"))
            }
        }
    }
}

/** Day 12: the Play button's icon: Replay at the end (EndCard), else Pause or Play. */
private fun playIcon(state: PlayerState) = when {
    state.atEnd -> Icons.Filled.Replay
    state.playing -> Icons.Filled.Pause
    else -> Icons.Filled.PlayArrow
}

/** What this device holds: "Saved 42%", "Whole film saved", or why it stopped saving. */
@Composable
private fun CacheLabel(state: PlayerState, modifier: Modifier) {
    val text = when {
        !state.greedy || state.totalFragments == 0 -> ""
        state.storedFragments >= state.totalFragments -> "All of it is saved on this device"
        state.storageFull -> "Storage full · saving only a little ahead"
        else -> "Saving to this device · ${100 * state.storedFragments / state.totalFragments}%"
    }
    Text(text, color = Brand.Muted, fontSize = 13.sp, modifier = modifier, maxLines = 1, overflow = TextOverflow.Ellipsis)
}

@Composable
private fun RoundIcon(icon: androidx.compose.ui.graphics.vector.ImageVector, label: String, size: Int, modifier: Modifier = Modifier, onClick: () -> Unit) {
    Focusable(onClick = onClick, shape = CircleShape, modifier = modifier, lift = 1.08f) { focused ->
        Box(Modifier.size(size.dp).background(if (focused) Brand.Aqua else Color(0xA6060E18), CircleShape), contentAlignment = Alignment.Center) {
            Icon(icon, label, tint = if (focused) Brand.Ink else Brand.Text, modifier = Modifier.size((size * 0.6f).dp))
        }
    }
}

/** D9-1: the open menu (by label), how to open or close one, and the touch its D-pad moves count as. */
private class MenuState(val open: String?, val set: (String?) -> Unit, val activity: () -> Unit)

private const val AUDIO = "Audio"
private const val SUBTITLES = "Subtitles"
/** Day 11: the controls the remote is put back on when the controls come back (ControlsFocus). */
private val RESTORABLE = setOf(ControlsFocus.PLAY, ControlsFocus.SCRUBBER, AUDIO, SUBTITLES)

/** Day 11: the controls' focus requesters, and [on]: which control has focus (ControlsFocus). */
private class ControlFocus(
    val play: FocusRequester,
    val scrubber: FocusRequester,
    val audio: FocusRequester,
    val subtitles: FocusRequester,
    val on: (String) -> Unit,
) {
    /** A control focus is never put back on: noted so the controls come back on Play from it. */
    fun other(name: String): Modifier = Modifier.onFocusChanged { if (it.isFocused) on(name) }
}

@Composable
private fun Menu(
    menus: MenuState,
    button: FocusRequester,
    onFocused: (String) -> Unit,
    icon: androidx.compose.ui.graphics.vector.ImageVector,
    label: String,
    options: List<Pair<String, Boolean>>,
    onPick: (Int) -> Unit,
) {
    val open = menus.open == label
    val tv = LocalTv.current
    // D10-5: on a TV the remote starts on the checked item, not the first (MenuFocus).
    val checked = remember { FocusRequester() }
    val start = MenuFocus.start(options.map { it.second })
    var startFocused by remember { mutableStateOf(false) }
    var keyed by remember { mutableStateOf(false) } // a remote key in this menu: the viewer moves focus from here
    LaunchedEffect(open, tv) {
        keyed = false
        if (!open || !tv) return@LaunchedEffect
        // The popup's window takes focus as it opens and puts it on its first item: until the first key, put it back.
        repeat(MenuFocus.TRIES) {
            delay(MenuFocus.TRY_MS)
            if (keyed) return@LaunchedEffect
            if (!startFocused) runCatching { checked.requestFocus() } // not yet attached: the next try
        }
    }
    // Day 11: after a pick (an Audio change reloads the film), the remote stays on this button. The popup's window gives
    // focus back as it closes; until the button has it once, ask again (as D10-5 does for the checked item).
    var picks by remember { mutableStateOf(0) }
    var buttonFocused by remember { mutableStateOf(false) }
    LaunchedEffect(picks, tv) {
        if (picks == 0 || !tv) return@LaunchedEffect
        repeat(MenuFocus.TRIES) {
            delay(MenuFocus.TRY_MS)
            if (buttonFocused) return@LaunchedEffect
            runCatching { button.requestFocus() }
        }
    }
    Box {
        CsButton(label, { menus.set(label) }, icon = icon,
            modifier = Modifier.focusRequester(button).onFocusChanged { buttonFocused = it.isFocused; if (it.isFocused) onFocused(label) })
        // The menu is its own window: its keys never pass the player's onPreviewKeyEvent, so they count here.
        DropdownMenu(open, { if (open) menus.set(null) },
            modifier = Modifier.onPreviewKeyEvent { e -> if (e.type == KeyEventType.KeyDown) { keyed = true; menus.activity() }; false }) {
            options.forEachIndexed { i, (text, selected) ->
                DropdownMenuItem(
                    text = { Text((if (selected) "✓  " else "    ") + text) },
                    onClick = { menus.set(null); buttonFocused = false; picks++; onPick(i) },
                    modifier = if (tv && i == start) {
                        // As Focusable on a TV (D9-9): it can take focus even after a touch put the TV in touch mode.
                        Modifier.focusRequester(checked).onFocusChanged { startFocused = it.isFocused }
                            .focusProperties { canFocus = true }
                    } else if (tv) Modifier.focusProperties { canFocus = true } else Modifier,
                )
            }
        }
    }
}

/**
 * The progress bar: played part in the brand gradient, the part stored on this device as a lighter band.
 * Touch: tap or drag (seeks on release). D-pad: left/right skip 10 s, holding speeds up to 60 s steps.
 */
@Composable
private fun Scrubber(
    state: PlayerState,
    controller: PlaybackController,
    scrubbing: Double?,
    setScrubbing: (Double?) -> Unit,
    poke: () -> Unit,
    modifier: Modifier,
) {
    val source = remember { MutableInteractionSource() }
    val focused by source.collectIsFocusedAsState()
    val total = state.duration.takeIf { it > 0 } ?: 1.0
    val shown = scrubbing ?: state.position
    var repeat by remember { mutableStateOf(0) }
    Box(
        modifier
            .height(36.dp)
            .border(if (focused) 2.dp else 0.dp, if (focused) Brand.Gradient else Brush.linearGradient(listOf(Color.Transparent, Color.Transparent)), RoundedCornerShape(8.dp))
            .onKeyEvent { e ->
                when {
                    // D15-3: device QA's Right on the bar at the end card seeked (to 54.1 s, the end less 1 s) and played on.
                    !EndCardKeys.barSeeks(EndCard.shows(state)) -> false
                    e.type == KeyEventType.KeyDown && (e.key == Key.DirectionLeft || e.key == Key.DirectionRight) -> {
                        val held = e.nativeKeyEvent.repeatCount
                        val step = when { held > 20 -> 60.0; held > 8 -> 30.0; else -> 10.0 }
                        // D13-5: a press adds to the seek pending until it lands (seekBase), not to the stopped player's spot.
                        val base = scrubbing ?: controller.seekBase()
                        val target = (base + if (e.key == Key.DirectionLeft) -step else step).coerceIn(0.0, total)
                        repeat = held
                        if (held == 0) {
                            controller.seekTo(target)
                        } else {
                            setScrubbing(target) // holding: move the marker, seek when released
                        }
                        poke()
                        true
                    }
                    e.type == KeyEventType.KeyUp && (e.key == Key.DirectionLeft || e.key == Key.DirectionRight) -> {
                        scrubbing?.let { controller.seekTo(it) }
                        setScrubbing(null)
                        true
                    }
                    else -> false
                }
            }
            .focusable(interactionSource = source)
            .pointerInput(total) {
                detectTapGestures { o ->
                    controller.seekTo((o.x / size.width) * total)
                    poke()
                }
            }
            .pointerInput(total) {
                detectHorizontalDragGestures(
                    onDragStart = { o -> setScrubbing(((o.x / size.width) * total).coerceIn(0.0, total)) },
                    onHorizontalDrag = { change, _ ->
                        setScrubbing(((change.position.x / size.width) * total).coerceIn(0.0, total))
                        poke()
                    },
                    onDragEnd = { scrubbing?.let { controller.seekTo(it) }; setScrubbing(null) },
                    onDragCancel = { setScrubbing(null) },
                )
            },
        contentAlignment = Alignment.CenterStart,
    ) {
        Canvas(Modifier.fillMaxWidth().height(if (focused) 10.dp else 6.dp)) {
            val h = size.height
            val r = CornerRadius(h / 2, h / 2)
            drawRoundRect(Color(0x40FFFFFF), cornerRadius = r)
            for (range in state.cached) {
                val x0 = (range.start / total * size.width).toFloat()
                val x1 = (range.endInclusive / total * size.width).toFloat()
                drawRoundRect(Color(0x80FFFFFF), topLeft = Offset(x0, 0f), size = Size(maxOf(1f, x1 - x0), h), cornerRadius = r)
            }
            val x = (shown / total * size.width).toFloat().coerceIn(0f, size.width)
            drawRoundRect(Brand.Gradient, size = Size(x, h), cornerRadius = r)
            drawCircle(Color.White, radius = h * 1.2f, center = Offset(x, h / 2))
        }
        if (scrubbing != null) {
            Text(clock(scrubbing), color = Brand.Text, fontSize = 14.sp, fontWeight = FontWeight.SemiBold,
                modifier = Modifier.padding(start = 0.dp).background(Color(0xCC000000), RoundedCornerShape(6.dp)).padding(horizontal = 8.dp, vertical = 2.dp))
        }
    }
}

@Composable
private fun NextCard(state: PlayerState, left: Double, onNext: () -> Unit, onCredits: () -> Unit, modifier: Modifier) {
    val next = state.next ?: return
    // D16-1: an episode still downloading says so, with how far it is, above the countdown.
    Column(modifier, horizontalAlignment = Alignment.End, verticalArrangement = Arrangement.spacedBy(8.dp)) {
        state.nextWords?.takeIf { next.downloading }?.let { words ->
            Text(words, color = Brand.Text, modifier = Modifier.widthIn(max = 520.dp)
                .background(Color(0xCC000000), RoundedCornerShape(8.dp)).padding(horizontal = 10.dp, vertical = 4.dp))
        }
        Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            CsButton("Watch Credits", onCredits)
            Box {
                CsButton("Next Episode · S${next.season} E${next.episode}", onNext, icon = Icons.Filled.SkipNext, primary = true)
                // The countdown fills under the button; matchParentSize keeps it inside the button's width.
                Box(Modifier.matchParentSize().padding(horizontal = 6.dp), contentAlignment = Alignment.BottomStart) {
                    Box(Modifier.height(3.dp).fillMaxWidth(((20 - left) / 20).toFloat().coerceIn(0f, 1f)).background(Brand.Ink))
                }
            }
            Spacer(Modifier.width(1.dp))
        }
    }
}

/**
 * Day 15 (D15-3, docs/PLAY-NOW.md "Day 15: Android fixes (device QA)"): the TV remote's arrows at the end card. Device
 * QA on the TV, after the day-14 fix (D14-4, the card's own Right and Left): Right from Watch again still went to Replay
 * under the card (2 of 2), and Close was never reached. A key goes to the focused button first and then up to the
 * stage's `onKeyEvent`; Compose moves focus only for a key nobody took. At the end the film is paused and the controls
 * hidden, so the stage took every arrow as D11-4's "put the remote on the controls" (`focusPlay`), and the card's
 * `focusProperties` never had a turn.
 */
internal object EndCardKeys {
    /**
     * What the stage does with an arrow while the controls are hidden: [SKIP] 10 s (Left, Right) or show them (Up,
     * Down); [CONTROLS]: put the remote on the drawn controls (paused, D11-4); [PASS]: leave it to Compose's focus move;
     * [CARD]: put the remote on the end card's first button.
     */
    enum class Arrow { SKIP, CONTROLS, PASS, CARD }

    /**
     * [paused]: the controls are drawn because the film is paused; [endCard]: the end card shows ([EndCard.shows]);
     * [onStage]: the remote is on the bare picture, not on a button. While the card shows, an arrow never skips and never
     * leaves the card: from its buttons it passes on, and from the picture it goes to the card.
     */
    fun arrow(paused: Boolean, endCard: Boolean, onStage: Boolean): Arrow = when {
        endCard && onStage -> Arrow.CARD
        endCard -> Arrow.PASS
        !PlayerKeys.arrowSkips(paused) -> Arrow.CONTROLS
        else -> Arrow.SKIP
    }

    /** The seek bar's Left and Right seek, except while the end card shows (an arrow there never seeks). */
    fun barSeeks(endCard: Boolean): Boolean = !endCard
}

/**
 * Day 18 (docs/PLAY-NOW.md "Day 18: Android TV", item 3): words over a long wait. Device QA froze the NAS for about 25 s
 * at an Up next hand-over, and the player showed a bare spinner the whole time, where the web says "Nothing is arriving
 * from your library…". One watch per wait (the spinner up, no error), [sample]d every [EVERY_MS]. After [SAY_MS] of waiting:
 * - nothing arrived in the last [SAY_MS] ([quiet]: the app received under [QUIET_BYTES] and the player's buffered end
 *   didn't move): [QUIET], or [NEXT_QUIET] at a hand-over;
 * - bytes are arriving (a slow link, a slow start) at a hand-over: [NEXT], which claims nothing about the link;
 * - otherwise nothing: the spinner alone, as before.
 * The controller's own words (`note`: the download edge, a slow start) win over these.
 * Day 18 review (docs/PLAY-NOW.md "Day 18 review fixes: apps", item 2): before a load's first frame (`starting`) a quiet
 * NAS is as likely at work (a transcode warming up, a torrent opening) as cut off, and the app can't tell which, so it
 * says [STARTING], what it knows, never "Waiting for the connection…". A hand-over keeps [NEXT_QUIET] (no cause either).
 * Day 19 (docs/PLAY-NOW.md "Day 19: apps", item 1): a quiet start asks the NAS's `/healthz` ([probeDue], [heard]; the
 * web's `whose`), from [PROBE_LEAD_MS] before the words and every [PROBE_EVERY_MS] while it starts, and says what the
 * answer shows: [STARTING_OK] (it answers: it is preparing the film), [NAS_DOWN] (another answer, or two asks in a row
 * with no answer in time), [UNREACHABLE] (no connection). Before an answer, or after one late answer alone, [STARTING]
 * as on day 18. A hand-over's [NEXT_QUIET] gives way only to a failure's words.
 */
internal class WaitWatch {
    private val seen = ArrayDeque<LongArray>() // [at ms, app's received bytes (or < 0: unknown), buffered end ms]
    private var since = -1L
    private var probeAt = -1L // when /healthz was last asked in this wait
    private var reach: Reach? = null // its last answer
    private var lates = 0 // answers in a row that didn't come in time

    /** Ask `/healthz` now? While [starting], from [PROBE_LEAD_MS] before the words, then every [PROBE_EVERY_MS]. */
    fun probeDue(at: Long, starting: Boolean): Boolean {
        if (!starting || since < 0 || at - since < SAY_MS - PROBE_LEAD_MS) return false
        if (probeAt >= 0 && at - probeAt < PROBE_EVERY_MS) return false
        probeAt = at
        return true
    }

    /** `/healthz` answered [result] ([ApiClient.healthz]). */
    fun heard(result: Reach) {
        lates = if (result == Reach.LATE) lates + 1 else 0
        reach = result
    }

    /** What the answers so far show: null while none says anything (none yet, or one late answer alone). */
    private fun probed(): Reach? = when {
        reach == Reach.LATE -> if (lates >= 2) Reach.NAS else null
        else -> reach
    }

    /** [rx]: TrafficStats' bytes received by the app so far (UNSUPPORTED: -1); [buffered]: the player's buffered end (ms). */
    fun sample(at: Long, rx: Long, buffered: Long, handover: Boolean, starting: Boolean = false): String? {
        if (since < 0) since = at
        seen.addLast(longArrayOf(at, rx, buffered))
        while (seen.size > 1 && seen[1][0] <= at - SAY_MS) seen.removeFirst()
        val old = seen.first()
        if (at - since < SAY_MS || at - old[0] < SAY_MS) return null
        val got = if (rx >= 0 && old[1] >= 0) rx - old[1] else null
        val quiet = quiet(got, buffered - old[2])
        if (quiet && starting) when (probed()) {
            Reach.DOWN -> return UNREACHABLE
            Reach.NAS -> return NAS_DOWN
            Reach.OK -> if (!handover) return STARTING_OK
            else -> {}
        }
        return words(quiet, handover, starting)
    }

    companion object {
        const val SAY_MS = 10_000L
        const val EVERY_MS = 1_000L
        /** Less than this in [SAY_MS] is nothing arriving: the app's own asks and saves are a few kB. */
        const val QUIET_BYTES = 64L * 1024
        const val QUIET = "Nothing is arriving from your library. Waiting for the connection…" // the web's QUIET_WORDS
        const val NEXT = "Waiting for the next episode…"
        const val NEXT_QUIET = "Waiting for the next episode. Nothing is arriving from your library…"
        const val STARTING = "Still starting. Nothing has arrived from your library yet…"
        const val STARTING_OK = "Your library is answering and still preparing this…"
        const val NAS_DOWN = "Your library isn’t answering right now. Waiting for it…" // the web's NAS_DOWN_WORDS
        const val UNREACHABLE = "Can’t reach your library. Waiting for the connection…"
        /** The web's PROBE_LEAD_MS and PROBE_EVERY_MS (app.js). */
        const val PROBE_LEAD_MS = 2_000L
        const val PROBE_EVERY_MS = 5_000L

        /** [got]: bytes the app received in the window (null: unknown); [moved]: the buffered end's move (ms). */
        fun quiet(got: Long?, moved: Long): Boolean = moved <= 0 && (got == null || got < QUIET_BYTES)

        fun words(quiet: Boolean, handover: Boolean, starting: Boolean = false): String? = when {
            quiet && handover -> NEXT_QUIET
            quiet && starting -> STARTING
            quiet -> QUIET
            handover -> NEXT
            else -> null
        }

        /** Is [now] a hand-over from [before]: another episode of the same show, in the same player (Up next, Next)? */
        fun handover(before: PlayRequest?, now: PlayRequest?): Boolean =
            before != null && now != null && before.seriesId != null && before.seriesId == now.seriesId && before.media.id != now.media.id
    }
}
