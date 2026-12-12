package com.clearstream.android.ui

import androidx.activity.compose.BackHandler
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsFocusedAsState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.scale
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusProperties
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.runtime.withFrameNanos
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.clearstream.android.api.ApiException
import com.clearstream.android.tv.DeviceLink
import com.clearstream.android.tv.Qr
import com.clearstream.android.tv.Who

/**
 * Day 22 (tv/Who.kt; docs/PLAY-NOW.md "Day 22: Who's watching? on Android TV and Roku"): the TV web app's Who's
 * watching? on Android TV. One round tile per person (their initial and name, in link order), then Add a person. The
 * last person chosen here has the focus, so carrying on is one OK. The focused tile takes the brand gradient and a white
 * ring. Back on the list leaves the app (the TV's Exit); Back in Add a person returns to the list.
 */
@Composable
fun WhosScreen(model: AppModel, state: AppModel.WhoState) {
    if (state.adding) return AddPerson(model)
    val first = remember(state) { FocusRequester() }
    LaunchedEffect(state) { runCatching { first.requestFocus() } }
    Box(Modifier.fillMaxSize().background(Brand.Ink), contentAlignment = Alignment.Center) {
        Column(horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(28.dp)) {
            Wordmark(height = 28.dp)
            Text("Who’s watching?", color = Brand.Text, fontSize = 40.sp, fontWeight = FontWeight.Bold)
            Row(horizontalArrangement = Arrangement.spacedBy(36.dp)) {
                state.tiles.tiles.forEachIndexed { i, tile ->
                    PersonTile(Who.personName(tile.name), Who.initialOf(tile.name),
                        Modifier.then(if (i == state.tiles.focus) Modifier.focusRequester(first) else Modifier)) { model.pickPerson(tile) }
                }
                PersonTile("Add a person", null, if (state.tiles.tiles.isEmpty()) Modifier.focusRequester(first) else Modifier) {
                    model.addPerson(true)
                }
            }
            state.note?.let { Text(it, color = Brand.Muted, fontSize = 18.sp) }
        }
    }
}

@Composable
private fun PersonTile(name: String, initial: String?, modifier: Modifier, onPick: () -> Unit) {
    val source = remember { MutableInteractionSource() }
    val focused by source.collectIsFocusedAsState()
    val scale by animateFloatAsState(if (focused) 1.08f else 1f, label = "person")
    Column(
        modifier
            .clearAndSetSemantics { contentDescription = name } // the name once, not "Sbx ana, S"
            .focusProperties { canFocus = true }
            .clickable(interactionSource = source, indication = null, onClick = onPick)
            .scale(scale)
            .width(170.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(14.dp),
    ) {
        Box(
            Modifier.size(150.dp).clip(CircleShape)
                .then(if (focused) Modifier.background(Brand.Gradient) else Modifier.background(Brand.Raised))
                .border(if (focused) 4.dp else 0.dp, if (focused) Color.White else Color.Transparent, CircleShape),
            contentAlignment = Alignment.Center,
        ) {
            val ink = if (focused) Brand.Ink else Brand.Text
            if (initial == null) Icon(Icons.Filled.Add, null, tint = ink, modifier = Modifier.size(64.dp))
            else Text(initial, color = ink, fontSize = 64.sp, fontWeight = FontWeight.Bold)
        }
        Text(name, color = if (focused) Brand.Text else Brand.Muted, fontSize = 20.sp, fontWeight = FontWeight.SemiBold,
            textAlign = TextAlign.Center, maxLines = 2)
    }
}

/**
 * Add a person: the code sign-in, approved on that person's own phone, with a QR code of the link (made on the TV) and
 * the address and code beside it for a phone that can't scan. A declined code is replaced, saying so; an expired one
 * quietly. The NAS's busy disk is said while polling goes on. Cancel and Back return to the list.
 */
@Composable
private fun AddPerson(model: AppModel) {
    var start by remember { mutableStateOf<com.clearstream.android.api.DeviceStart?>(null) }
    var said by remember { mutableStateOf("") }
    var note by remember { mutableStateOf("") }
    var trouble by remember { mutableStateOf<String?>(null) }
    var round by remember { mutableStateOf(0) }
    val cancel = remember { FocusRequester() }
    BackHandler { model.addPerson(false) }
    // Day 22 device QA: asked on the first composition, the focus went nowhere (Cancel showed no focus); a frame later.
    LaunchedEffect(Unit) { withFrameNanos { }; runCatching { cancel.requestFocus() } }
    LaunchedEffect(round) {
        start = null
        trouble = null
        note = said
        val d = try { model.api.deviceStart("Clearstream TV (Android TV)") } catch (e: ApiException) {
            trouble = if (e.status == 0) e.message else "This TV couldn’t get a code just now. Press Cancel and try again."
            return@LaunchedEffect
        }
        start = d
        // The composition leaving (Cancel, Back) cancels this effect, and with it the poll.
        when (val r = DeviceLink.poll({ model.api.devicePoll(d.deviceCode) }, d.interval, d.expiresIn, cancelled = { false },
            onBusy = { note = if (it) "Your library is busy writing to its disk. This TV keeps checking…" else said })) {
            // Review: an answer without a name is nobody to watch as (a TV signed in as "" asked again at every key).
            is DeviceLink.Result.Ok -> r.session.username?.takeIf { it.isNotEmpty() }?.let(model::linked) ?: run { said = ""; round++ }
            DeviceLink.Result.Denied -> { said = "The phone said no. Here is a new code."; round++ }
            DeviceLink.Result.Expired -> { said = ""; round++ }
            DeviceLink.Result.Cancelled -> Unit
        }
    }
    Box(Modifier.fillMaxSize().background(Brand.Ink), contentAlignment = Alignment.Center) {
        // Day 22 device QA: fits a 1080p TV (960 x 540 dp) with Cancel on screen; it fell below it at 240 dp of QR code.
        Column(Modifier.widthIn(max = 1100.dp).padding(horizontal = 48.dp, vertical = 20.dp), horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(12.dp)) {
            Wordmark(height = 22.dp)
            Text("Add a person", color = Brand.Text, fontSize = 30.sp, fontWeight = FontWeight.Bold)
            Text("Each person links this TV once, with their own phone. This TV then shows them their own Continue watching, and nobody else’s.",
                color = Brand.Muted, fontSize = 16.sp, textAlign = TextAlign.Center)
            val d = start
            when {
                trouble != null -> Text(trouble!!, color = Brand.Text, fontSize = 20.sp)
                d == null -> Text("Getting a code…", color = Brand.Muted, fontSize = 20.sp)
                else -> Row(horizontalArrangement = Arrangement.spacedBy(36.dp), verticalAlignment = Alignment.CenterVertically) {
                    val qr = remember(d.verificationUriComplete) { d.verificationUriComplete.takeIf { it.isNotEmpty() }?.let(Qr::code) }
                    if (qr != null) QrCode(qr, 200.dp, "QR code: scan it with their phone to link this TV")
                    Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                        Text((if (qr != null) "Scan this with their phone’s camera, or open " else "On their phone, open ") +
                            d.verificationUri.ifEmpty { model.api.baseUrl + "/#link" } + " and enter",
                            color = Brand.Text, fontSize = 20.sp)
                        Text(d.userCode, color = Brand.Aqua, fontSize = 40.sp, fontWeight = FontWeight.Bold)
                    }
                }
            }
            if (note.isNotEmpty()) Text(note, color = Brand.Muted, fontSize = 18.sp)
            CsButton("Cancel", { model.addPerson(false) }, modifier = Modifier.focusRequester(cancel))
        }
    }
}

/** Dark modules on a white card with the four-module quiet zone a phone's camera needs. */
@Composable
fun QrCode(modules: Array<BooleanArray>, size: Dp, label: String) {
    Canvas(Modifier.size(size).clip(RoundedCornerShape(8.dp)).semantics { contentDescription = label }) {
        val n = modules.size + 8
        val cell = this.size.width / n
        drawRect(Color.White)
        for (y in modules.indices) for (x in modules.indices) if (modules[y][x]) {
            drawRect(Color.Black, Offset((x + 4) * cell, (y + 4) * cell), Size(cell + 0.5f, cell + 0.5f))
        }
    }
}
