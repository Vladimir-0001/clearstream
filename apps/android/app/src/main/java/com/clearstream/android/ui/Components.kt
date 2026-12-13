package com.clearstream.android.ui

import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsFocusedAsState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxScope
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.material3.ripple
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.focus.focusProperties
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.draw.scale
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Shape
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.onPreviewKeyEvent
import androidx.compose.ui.input.key.type
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import coil.compose.AsyncImage
import com.clearstream.android.R

/**
 * Anything that can be chosen: a ripple for touch, and for the D-pad a focus that is always visible (aqua
 * gradient ring and a slight lift). Enter / DPAD_CENTER clicks, as Compose's clickable does.
 */
@OptIn(ExperimentalFoundationApi::class)
@Composable
fun Focusable(
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    shape: Shape = RoundedCornerShape(12.dp),
    onLongClick: (() -> Unit)? = null,
    lift: Float = 1.06f,
    content: @Composable BoxScope.(focused: Boolean) -> Unit,
) {
    val source = remember { MutableInteractionSource() }
    val focused by source.collectIsFocusedAsState()
    val scale by animateFloatAsState(if (focused) lift else 1f, label = "focus")
    val tv = LocalTv.current
    val longOk = remember { LongOk() }
    Box(
        modifier
            .scale(scale)
            .border(if (focused) 3.dp else 0.dp, if (focused) Brand.Gradient else NoBrush, shape)
            .clip(shape)
            // D9-9 (docs/PLAY-NOW.md "Day 10: apps"): Compose's clickable can't take focus in touch mode (its
            // FocusableInNonTouchMode), and one touch puts the TV there (a tap on Sign in, a title opened by touch).
            // Home's and the title page's first focus then went nowhere, and the remote started from nothing. On a TV
            // it can always take focus; this outer setting wins over the clickable's own (Compose applies a focus
            // target's properties innermost first). Phones keep the touch rule.
            .then(if (tv) Modifier.focusProperties { canFocus = true } else Modifier)
            // D18-1 (docs/PLAY-NOW.md "Day 18: Android TV", [LongOk]): a held OK is the long press. Compose's
            // combinedClickable (foundation 1.7.6) has no key long-press and clicks on the key's release however long
            // it was held, so a held OK on a Continue watching card played it instead of opening its menu.
            .then(if (onLongClick != null) Modifier.onPreviewKeyEvent { e ->
                if (e.key != Key.DirectionCenter && e.key != Key.Enter && e.key != Key.NumPadEnter) return@onPreviewKeyEvent false
                val n = e.nativeKeyEvent
                when (longOk.key(e.type == KeyEventType.KeyDown, n.repeatCount, n.isLongPress, n.isCanceled)) {
                    LongOk.Act.CLICK -> onClick()
                    LongOk.Act.LONG -> onLongClick()
                    LongOk.Act.NONE -> Unit
                }
                true
            } else Modifier)
            .combinedClickable(interactionSource = source, indication = ripple(), onClick = onClick, onLongClick = onLongClick),
    ) { content(focused) }
}

private val NoBrush = Brush.linearGradient(listOf(Color.Transparent, Color.Transparent))

/**
 * D18-1 (docs/PLAY-NOW.md "Day 18: Android TV"): OK (DPAD_CENTER, Enter) on a [Focusable] with a long press, one key at a
 * time. A remote's held key sends KeyDown (repeat 0), then KeyDowns with repeat 1, 2… (the first about 0.4–0.5 s in,
 * flagged long-press), then KeyUp. The first repeat is the long press, once; the release after it does nothing. A press
 * released before any repeat is a click, on the release as Compose's clickable does. A release or repeat whose KeyDown
 * this card didn't see (the focus came here mid-press), or a cancelled release, does nothing.
 */
internal class LongOk {
    enum class Act { CLICK, LONG, NONE }

    private var down = false
    private var fired = false

    fun key(keyDown: Boolean, repeat: Int, longPress: Boolean, canceled: Boolean = false): Act = when {
        keyDown && repeat == 0 && !longPress -> { down = true; fired = false; Act.NONE }
        keyDown -> if (down && !fired) { fired = true; Act.LONG } else Act.NONE
        else -> (if (down && !fired && !canceled) Act.CLICK else Act.NONE).also { down = false; fired = false }
    }
}

/**
 * D18-1 (device check, docs/PLAY-NOW.md "Day 18: Android TV"): the menu a held OK opens is a popup that takes the focus
 * while the key is still down, and its first item's clickable took the rest of that hold (repeats, then the release) as
 * its own press: the held OK opened the menu and hid the card on release. [lets] passes an OK event on to the item only
 * when this press began here (a KeyDown with repeat 0); the leftover repeats and release are eaten.
 */
internal class OwnPress {
    private var down = false

    fun lets(keyDown: Boolean, repeat: Int): Boolean =
        if (keyDown) { if (repeat == 0) down = true; down } else down.also { down = false }
}

/** [OwnPress] as a modifier: OK's leftover repeats and release from a press begun elsewhere never reach what's inside. */
@Composable
fun Modifier.ownOkPress(): Modifier {
    val own = remember { OwnPress() }
    return onPreviewKeyEvent { e ->
        if (e.key != Key.DirectionCenter && e.key != Key.Enter && e.key != Key.NumPadEnter) false
        else !own.lets(e.type == KeyEventType.KeyDown, e.nativeKeyEvent.repeatCount)
    }
}

@Composable
fun CsButton(
    text: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    icon: ImageVector? = null,
    primary: Boolean = false,
    enabled: Boolean = true,
) {
    val tv = LocalTv.current
    Focusable(onClick = { if (enabled) onClick() }, modifier = modifier, shape = RoundedCornerShape(12.dp), lift = 1.04f) { focused ->
        val (surface, color) = buttonColors(primary, focused, enabled)
        Row(
            Modifier
                .heightIn(min = if (tv) 48.dp else 44.dp)
                .background(surface?.let { Brush.linearGradient(listOf(it, it)) } ?: Brand.Gradient)
                .padding(horizontal = if (tv) 22.dp else 16.dp, vertical = if (tv) 12.dp else 10.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            // D17b-1: a disabled button's icon is dim (it plays nothing); its words stay readable.
            if (icon != null) Icon(icon, null, tint = if (enabled) color else Brand.Muted, modifier = Modifier.size(if (tv) 24.dp else 20.dp))
            Text(text, color = color, fontWeight = FontWeight.SemiBold, fontSize = if (tv) 18.sp else 15.sp, maxLines = 1)
        }
    }
}

/**
 * D17b-1 (docs/PLAY-NOW.md "Day 17 review fixes: Android"): a button's surface (null: the brand gradient) and its words'
 * colour. A disabled primary button (the title page's "Next: S2 E4 · not downloaded", "Play here instead" while taking
 * back) kept the bright gradient with grey words (about 1.8:1), and on the TV it has focus, whose gradient ring vanished
 * on the gradient. Disabled now is the neutral raised surface with full-contrast words, focused or not; Focusable's
 * ring and lift still show the focus.
 */
internal fun buttonColors(primary: Boolean, focused: Boolean, enabled: Boolean): Pair<Color?, Color> = when {
    !enabled -> Brand.Raised to Brand.Text
    primary -> null to Brand.Ink
    focused -> Brand.Text to Brand.Ink
    else -> Brand.Raised to Brand.Text
}

@Composable
fun Wordmark(modifier: Modifier = Modifier, height: Dp = 18.dp) {
    Image(
        painterResource(R.drawable.wordmark), contentDescription = "Clearstream",
        modifier = modifier.height(height).width(height * 7.6f), contentScale = ContentScale.Fit,
    )
}

@Composable
fun Artwork(url: String?, fallback: String, modifier: Modifier = Modifier, alternate: String? = null) {
    Box(modifier.background(Brand.Poster), contentAlignment = Alignment.Center) {
        Text(fallback, color = Brand.Text, textAlign = TextAlign.Center, fontWeight = FontWeight.SemiBold,
            fontSize = if (LocalTv.current) 16.sp else 14.sp, maxLines = 3,
            overflow = TextOverflow.Ellipsis, modifier = Modifier.padding(8.dp))
        var failed by remember(url) { mutableStateOf(false) }
        val shown = if (failed) alternate else url ?: alternate
        if (shown != null) AsyncImage(shown, contentDescription = null, contentScale = ContentScale.Crop,
            onError = { if (!failed && alternate != null) failed = true }, modifier = Modifier.fillMaxSize())
    }
}

/** Catalog text arrives HTML-escaped at times ("O&apos;Dea"): show it as plain text. */
fun String.plain(): String = if ('&' !in this) this
else androidx.core.text.HtmlCompat.fromHtml(this, androidx.core.text.HtmlCompat.FROM_HTML_MODE_LEGACY).toString()

@Composable
fun ProgressLine(fraction: Float, modifier: Modifier = Modifier) {
    Box(modifier.fillMaxWidth().height(5.dp).background(Color(0xB309111C))) {
        Box(Modifier.fillMaxWidth(fraction.coerceIn(0f, 1f)).height(5.dp).background(Brand.Gradient))
    }
}

/** Poster card (2:3) with its name below, as in the web app's rows. */
@Composable
fun PosterCard(title: String, caption: String?, image: String?, onClick: () -> Unit, onLongClick: (() -> Unit)? = null, progress: Float? = null) {
    val tv = LocalTv.current
    val width = if (tv) 150.dp else 112.dp
    Column(Modifier.width(width)) {
        Focusable(onClick = onClick, onLongClick = onLongClick, modifier = Modifier.fillMaxWidth().aspectRatio(2f / 3f)) {
            Artwork(image, title, Modifier.fillMaxSize())
            if (progress != null && progress > 0f) ProgressLine(progress, Modifier.align(Alignment.BottomCenter))
        }
        Spacer(Modifier.height(6.dp))
        Text(title, color = Brand.Text, fontWeight = FontWeight.SemiBold, fontSize = if (tv) 16.sp else 14.sp,
            maxLines = 1, overflow = TextOverflow.Ellipsis)
        if (caption != null) Text(caption, color = Brand.Muted, fontSize = if (tv) 13.sp else 12.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
    }
}

/** Landscape card (16:9) for Continue watching: picture, progress, title and episode line. */
@Composable
fun WideCard(title: String, caption: String?, image: String?, progress: Float, onClick: () -> Unit, onLongClick: (() -> Unit)? = null,
             note: String? = null) {
    val tv = LocalTv.current
    val width = if (tv) 280.dp else 220.dp
    Column(Modifier.width(width)) {
        Focusable(onClick = onClick, onLongClick = onLongClick, modifier = Modifier.fillMaxWidth().aspectRatio(16f / 9f)) {
            Artwork(image, title, Modifier.fillMaxSize())
            // D17b-2 (day 17 review): no empty track on a next-up card or a 0:00 next episode, as PosterCard.
            if (progress > 0f) ProgressLine(progress, Modifier.align(Alignment.BottomCenter))
        }
        Spacer(Modifier.height(6.dp))
        Text(title, color = Brand.Text, fontWeight = FontWeight.SemiBold, fontSize = if (tv) 16.sp else 14.sp,
            maxLines = 1, overflow = TextOverflow.Ellipsis)
        if (caption != null) Text(caption, color = Brand.Muted, fontSize = 12.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
        // Day 17: a next-up card's where and how (HomeTab.nextUpNote), up to two lines.
        if (!note.isNullOrBlank()) Text(note, color = Brand.Muted, fontSize = 12.sp, maxLines = 2, overflow = TextOverflow.Ellipsis)
    }
}

@Composable
fun <T> CardRow(title: String, items: List<T>, key: (T) -> Any, first: androidx.compose.ui.focus.FocusRequester? = null,
                pressed: androidx.compose.ui.focus.FocusRequester? = null, pressedKey: Any? = null, card: @Composable (T) -> Unit) {
    if (items.isEmpty()) return
    val tv = LocalTv.current
    // D15-5 (day 16): a card that comes in at the front of a row at its start shows (HomeTab.rowScroll).
    val row = rememberLazyListState()
    val keys = items.map(key)
    val shown = remember { mutableStateOf<List<Any>?>(null) }
    LaunchedEffect(keys) {
        HomeTab.rowScroll(shown.value, keys, row.firstVisibleItemIndex, row.firstVisibleItemScrollOffset)
            ?.let { runCatching { row.scrollToItem(it) } }
        shown.value = keys
    }
    // D16b (HomeTab.backFocus): the card Back focuses ([pressed], keyed [pressedKey]) is brought into the row's view, so
    // it is laid out when HomeScreen asks for its focus.
    val pressedAt = if (pressed != null) keys.indexOf(pressedKey) else -1
    LaunchedEffect(pressedAt) {
        if (pressedAt > 0 && row.layoutInfo.visibleItemsInfo.none { it.index == pressedAt }) runCatching { row.scrollToItem(pressedAt) }
    }
    Column(Modifier.padding(top = if (tv) 18.dp else 14.dp)) {
        Text(title, style = RowTitle, fontSize = if (tv) 22.sp else 18.sp,
            modifier = Modifier.padding(start = if (tv) 48.dp else 16.dp, bottom = 8.dp))
        LazyRow(
            state = row,
            contentPadding = PaddingValues(horizontal = if (tv) 48.dp else 16.dp, vertical = 6.dp),
            horizontalArrangement = Arrangement.spacedBy(if (tv) 18.dp else 10.dp),
        ) {
            items(items.size, key = { key(items[it]) }) { i ->
                // TV: the first card of the first row takes focus when Home opens, so the remote has a starting point.
                // D16b: and the card pressed last takes it on Back (HomeTab.backFocus).
                val focus = if (i == 0 && first != null) Modifier.focusRequester(first) else Modifier
                Box(if (i == pressedAt && pressed != null) focus.focusRequester(pressed) else focus) { card(items[i]) }
            }
        }
    }
}

@Composable
fun Loading(modifier: Modifier = Modifier) {
    Box(modifier.fillMaxSize(), contentAlignment = Alignment.Center) { CircularProgressIndicator(color = Brand.Aqua) }
}

/** Errors and empty states in plain words, with one obvious next step. */
@Composable
fun Message(title: String, body: String? = null, action: String? = null, onAction: (() -> Unit)? = null, modifier: Modifier = Modifier) {
    Column(modifier.fillMaxWidth().padding(32.dp), horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(10.dp)) {
        Text(title, color = Brand.Text, fontSize = 20.sp, fontWeight = FontWeight.SemiBold, textAlign = TextAlign.Center)
        if (body != null) Text(body, color = Brand.Muted, textAlign = TextAlign.Center)
        if (action != null && onAction != null) CsButton(action, onAction, primary = true)
    }
}
