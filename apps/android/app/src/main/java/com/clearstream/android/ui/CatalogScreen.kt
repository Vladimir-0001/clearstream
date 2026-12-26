package com.clearstream.android.ui

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Dialog
import com.clearstream.android.api.Availability
import com.clearstream.android.api.Releases
import com.clearstream.android.api.Title
import com.clearstream.android.getplay.GetPlay
import kotlinx.coroutines.delay

/**
 * Day 23 (docs/PLAY-NOW.md "Day 23: Get & play on Android"): a catalog title from search, as the web's title sheet has
 * it for a title not on the NAS: "Get & play" (or "Play" for a download already under way, "Resume"/"Play" once it is in
 * the library), the line under it, and for a show its episodes, each with its own button. The press is
 * [AppModel.getAndPlay]; its wait draws over this page ([GetWait]) and Back stops it.
 */
@OptIn(ExperimentalLayoutApi::class)
@Composable
fun CatalogScreen(model: AppModel, start: Title) {
    val tv = LocalTv.current
    var title by remember(start.id) { mutableStateOf(start) }
    var avail by remember(start.id) { mutableStateOf<Availability?>(null) }
    var prepared by remember(start.id) { mutableStateOf<Releases?>(null) } // the film's lookup, as the web's prepareTitle
    var season by remember(start.id) { mutableStateOf<Int?>(null) }
    val primary = remember { FocusRequester() }
    val getting = model.getting?.takeIf { it.title.id == start.id && it.title.kind == start.kind }
    val saved = start.id in model.home.myListIds

    LaunchedEffect(start.id) {
        runCatching { primary.requestFocus() }
        runCatching { model.api.title(start.kind, start.id) }.getOrNull()?.let { title = it }
        // The page's answer, asked again every 4 s while one of the title's downloads is still coming (schedulePoll).
        while (true) {
            runCatching { model.api.availability(start.kind, start.id) }.getOrNull()?.let { avail = it }
            val a = avail
            if (start.kind == "movie" && prepared == null && a != null && a.noVpn == null && GetPlay.localFor(a, null) == null && GetPlay.downloadFor(a, null) == null)
                prepared = prepare(model, start)
            if (a == null || a.downloads.none { it.phase != "ready" }) break
            delay(4_000)
        }
    }

    fun press(target: GetPlay.Target?) = model.getAndPlay(title, target, avail, prepared.takeIf { target == null })

    BackHandler(enabled = getting != null) { model.stopGetting() }
    model.rightsAsk?.let { RightsDialog(model, it) }

    Box(Modifier.fillMaxSize()) {
        LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(bottom = 40.dp)) {
            item {
                Box(Modifier.fillMaxWidth().aspectRatio(if (tv) 2.6f else 16f / 9f)) {
                    Artwork(title.backdrop ?: title.poster, title.title, Modifier.fillMaxSize(), alternate = title.poster)
                    Box(Modifier.fillMaxSize().background(Brush.verticalGradient(listOf(Color.Transparent, Brand.Ink))))
                    Column(Modifier.align(Alignment.BottomStart).padding(horizontal = if (tv) 48.dp else 16.dp)) {
                        Text(title.title, color = Brand.Text, fontSize = if (tv) 40.sp else 28.sp, fontWeight = FontWeight.Bold,
                            maxLines = 2, overflow = TextOverflow.Ellipsis)
                        val meta = listOfNotNull(title.year.ifBlank { null }, title.runtime.ifBlank { null },
                            title.rating.ifBlank { null }?.let { "★ $it" }, title.genres.take(3).joinToString(", ").ifBlank { null })
                            .joinToString("  ·  ")
                        if (meta.isNotBlank()) Text(meta, color = Brand.Muted, fontSize = if (tv) 17.sp else 14.sp)
                    }
                }
            }
            item {
                Column(Modifier.padding(horizontal = if (tv) 48.dp else 16.dp, vertical = 12.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(12.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                        if (start.kind == "movie") {
                            val offer = GetPlay.button(avail, prepared, null)
                            CsButton(offer.label, { press(null) }, icon = Icons.Filled.PlayArrow, primary = true,
                                modifier = Modifier.focusRequester(primary), enabled = offer.enabled && avail != null)
                        }
                        CsButton(if (saved) "In My List" else "My List", { model.toggleMyList(title) },
                            icon = if (saved) Icons.Filled.Check else Icons.Filled.Add,
                            modifier = if (start.kind == "movie") Modifier else Modifier.focusRequester(primary))
                    }
                    if (start.kind == "movie") {
                        val hint = if (avail == null) "Checking your library…" else GetPlay.button(avail, prepared, null).hint
                        if (hint != null) Text(hint, color = Brand.Muted, fontSize = if (tv) 16.sp else 14.sp)
                    } else avail?.noVpn?.let { // said once here, not on every episode
                        Text(it.words, color = Brand.Muted, fontSize = if (tv) 16.sp else 14.sp)
                    }
                    if (title.description.isNotBlank()) Text(title.description, color = Brand.Text, fontSize = if (tv) 18.sp else 15.sp,
                        modifier = Modifier.widthIn(max = 900.dp))
                    if (title.cast.isNotEmpty()) Text("Cast: " + title.cast.take(6).joinToString(", "), color = Brand.Muted, fontSize = 14.sp)
                }
            }
            if (start.kind == "series") {
                val seasons = title.episodes.map { it.season }.filter { it > 0 }.distinct().sorted()
                val shown = season ?: seasons.firstOrNull()
                if (seasons.size > 1) item {
                    FlowRow(Modifier.padding(horizontal = if (tv) 48.dp else 16.dp), horizontalArrangement = Arrangement.spacedBy(10.dp),
                        verticalArrangement = Arrangement.spacedBy(10.dp)) {
                        for (s in seasons) CsButton("Season $s", { season = s }, primary = s == shown)
                    }
                }
                val today = java.text.SimpleDateFormat("yyyy-MM-dd", java.util.Locale.US).format(java.util.Date())
                items(title.episodes.filter { it.season == shown }, key = { "${it.season}:${it.episode}" }) { ep ->
                    val target = GetPlay.Target(ep.season, ep.episode)
                    val out = GetPlay.aired(ep.released, today)
                    val offer = GetPlay.button(avail, null, target)
                    Row(Modifier.fillMaxWidth().padding(horizontal = if (tv) 48.dp else 16.dp, vertical = 6.dp),
                        verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(14.dp)) {
                        Column(Modifier.weight(1f)) {
                            Text("${ep.episode}. ${ep.title.ifBlank { "Episode ${ep.episode}" }}", color = Brand.Text, fontWeight = FontWeight.SemiBold,
                                fontSize = if (tv) 18.sp else 15.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
                            val line = if (!out) "Airs ${ep.released.take(10)}" else offer.hint.takeIf { avail?.noVpn == null }
                            if (line != null) Text(line, color = Brand.Muted, fontSize = 13.sp, maxLines = 2)
                        }
                        if (out) CsButton(offer.label, { press(target) }, icon = Icons.Filled.PlayArrow, enabled = offer.enabled && avail != null)
                    }
                }
            }
        }
        if (getting != null) GetWait(model, getting, title, ::press)
    }
}

/** The web's prepareTitle: the lookup Play would make, while the page is read (a well-shared copy ends it early). */
private suspend fun prepare(model: AppModel, title: Title): Releases? {
    val until = android.os.SystemClock.elapsedRealtime() + GetPlay.PATIENCE_MS
    var data = runCatching { model.api.releases(title.kind, title.id, null, null, 1.5) }.getOrNull() ?: return null
    while (!data.complete && !GetPlay.takesAtOnce(GetPlay.candidates(data).firstOrNull()) && android.os.SystemClock.elapsedRealtime() < until)
        data = runCatching { model.api.releases(title.kind, title.id, null, null, 4.0) }.getOrNull() ?: return null
    return data
}

/**
 * The wait over the title's artwork, as the web's player shows it before the picture: the step in words, the opening's
 * share as a bar, the detail line (who is sending, the speed), and Cancel. A press that ended without a picture says
 * why, with Try again when trying again can help.
 */
@Composable
private fun GetWait(model: AppModel, g: AppModel.Getting, title: Title, again: (GetPlay.Target?) -> Unit) {
    val tv = LocalTv.current
    val first = remember { FocusRequester() }
    LaunchedEffect(g.fail != null) { runCatching { first.requestFocus() } }
    Box(Modifier.fillMaxSize().background(Brand.Ink)) {
        Artwork(title.backdrop ?: title.poster, title.title, Modifier.fillMaxSize(), alternate = title.poster)
        Box(Modifier.fillMaxSize().background(Brand.Ink.copy(alpha = 0.78f)))
        Column(Modifier.align(Alignment.Center).padding(horizontal = if (tv) 96.dp else 24.dp).verticalScroll(rememberScrollState()),
            horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(14.dp)) {
            Text(title.title + (g.target?.let { " · S${it.season} E${it.episode}" } ?: ""), color = Brand.Muted, fontSize = if (tv) 18.sp else 14.sp)
            val fail = g.fail
            if (fail == null) {
                CircularProgressIndicator(color = Brand.Aqua, modifier = Modifier.size(if (tv) 48.dp else 40.dp))
                val step = g.step
                Text(step?.step ?: "Asking your sources for a copy…", color = Brand.Text, fontSize = if (tv) 24.sp else 18.sp, fontWeight = FontWeight.SemiBold)
                step?.pct?.let { LinearProgressIndicator(progress = { it / 100f }, color = Brand.Aqua, trackColor = Brand.Raised,
                    modifier = Modifier.widthIn(min = 200.dp, max = 420.dp).fillMaxWidth()) }
                step?.detail?.takeIf { it.isNotEmpty() }?.let { Text(it, color = Brand.Muted, fontSize = if (tv) 16.sp else 14.sp) }
                CsButton("Cancel", { model.stopGetting() }, modifier = Modifier.focusRequester(first))
            } else {
                Text(fail.text, color = Brand.Text, fontSize = if (tv) 20.sp else 16.sp)
                Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                    if (fail.retry) CsButton("Try again", { again(g.target) }, primary = true, modifier = Modifier.focusRequester(first))
                    CsButton("Close", { model.stopGetting() }, modifier = if (fail.retry) Modifier else Modifier.focusRequester(first))
                }
            }
        }
    }
}

/** The web's `rightsAcknowledged`, word for word: asked once per account on this device, before a first new title. */
@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun RightsDialog(model: AppModel, ask: AppModel.RightsAsk) {
    val tv = LocalTv.current
    var ahead by remember(ask) { mutableStateOf(false) } // an opt-in, so it starts unticked
    val ok = remember { FocusRequester() }
    LaunchedEffect(ask) { runCatching { ok.requestFocus() } }
    Dialog(onDismissRequest = { model.answerRights(false, false) }) {
        Column(Modifier.background(Brand.Surface).padding(if (tv) 32.dp else 20.dp).widthIn(max = 560.dp).verticalScroll(rememberScrollState()),
            verticalArrangement = Arrangement.spacedBy(14.dp)) {
            Text("Before your first new title", color = Brand.Text, fontSize = if (tv) 26.sp else 20.sp, fontWeight = FontWeight.Bold)
            Text("Titles that aren’t in your library yet are fetched from the sources you connected when you press Get & play. " +
                "Only play what you have the right to download. You won’t be asked again on this device.", color = Brand.Muted)
            ask.offer?.let { Text("You’ll get: $it", color = Brand.Text) }
            Focusable(onClick = { ahead = !ahead }, lift = 1.02f, modifier = Modifier.fillMaxWidth()) {
                Row(Modifier.fillMaxWidth().background(Brand.Raised).padding(12.dp), verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                    androidx.compose.material3.Checkbox(ahead, null, colors = androidx.compose.material3.CheckboxDefaults.colors(
                        checkedColor = Brand.Aqua, checkmarkColor = Brand.Ink, uncheckedColor = Brand.Muted))
                    Text("Have My List and my next episodes ready to play instantly (fetches the first few minutes of each ahead of time)",
                        color = Brand.Text, fontSize = 14.sp)
                }
            }
            FlowRow(horizontalArrangement = Arrangement.spacedBy(12.dp, Alignment.End), verticalArrangement = Arrangement.spacedBy(10.dp),
                modifier = Modifier.fillMaxWidth()) {
                CsButton("Cancel", { model.answerRights(false, false) })
                CsButton("I have the right: Get & play", { model.answerRights(true, ahead) }, primary = true, modifier = Modifier.focusRequester(ok))
            }
        }
    }
}
