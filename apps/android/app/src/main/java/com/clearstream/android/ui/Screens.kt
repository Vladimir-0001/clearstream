package com.clearstream.android.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Delete
import androidx.compose.material.icons.filled.Login
import androidx.compose.material.icons.filled.Logout
import androidx.compose.material.icons.filled.Person
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Slider
import androidx.compose.material3.SliderDefaults
import androidx.compose.material3.Switch
import androidx.compose.material3.SwitchDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.focus.focusProperties
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.onKeyEvent
import androidx.compose.ui.input.key.type
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.clearstream.android.BuildConfig
import com.clearstream.android.api.LibraryItem
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Deferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

@Composable
private fun field(): androidx.compose.material3.TextFieldColors = OutlinedTextFieldDefaults.colors(
    focusedBorderColor = Brand.Aqua, unfocusedBorderColor = Brand.Outline, cursorColor = Brand.Aqua,
    focusedLabelColor = Brand.Aqua, unfocusedLabelColor = Brand.Muted,
)

@Composable
fun SignInScreen(model: AppModel) {
    val tv = LocalTv.current
    val scope = rememberCoroutineScope()
    var server by remember { mutableStateOf(model.graph.settings.server.removePrefix("https://")) }
    var user by remember { mutableStateOf(model.graph.settings.username) }
    var password by remember { mutableStateOf("") }
    var error by remember { mutableStateOf<String?>(null) }
    var busy by remember { mutableStateOf(false) }
    val first = remember { FocusRequester() }
    val submit: () -> Unit = {
        if (!busy) {
            busy = true
            error = null
            scope.launch {
                error = model.signIn(server, user, password)
                busy = false
            }
        }
    }
    LaunchedEffect(Unit) { runCatching { first.requestFocus() } }
    // TV: offer to type it all on a phone instead of with the remote.
    var phoneUrl by remember { mutableStateOf<String?>(null) }
    if (tv) DisposableEffect(Unit) {
        val pairing = com.clearstream.android.tv.PhoneSignIn { s, u, p -> withContext(Dispatchers.Main) { model.signIn(s, u, p) } }
        phoneUrl = pairing.start()
        onDispose { pairing.stop() }
    }
    val intro: @Composable () -> Unit = {
        Wordmark(height = if (tv) 30.dp else 24.dp)
        Text("Sign in to your Clearstream", color = Brand.Text, fontSize = 24.sp, fontWeight = FontWeight.Bold)
        Text("Use the same address and account as the web app. You only do this once on this device.", color = Brand.Muted)
        phoneUrl?.let { url ->
            Column(Modifier.fillMaxWidth().background(Brand.Surface, RoundedCornerShape(16.dp)).padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Text("Easier: sign in from your phone", color = Brand.Text, fontWeight = FontWeight.SemiBold, fontSize = 18.sp)
                Text("On a phone on the same Wi-Fi, open this address and type there:", color = Brand.Muted)
                Text(url, color = Brand.Aqua, fontSize = 24.sp, fontWeight = FontWeight.Bold)
                Text("Or use the remote and the form beside this.", color = Brand.Muted)
            }
        }
    }
    val form: @Composable () -> Unit = {
        OutlinedTextField(
            server, { server = it }, label = { Text("Server address") },
            placeholder = { Text("nas.your-tailnet.ts.net:8450") }, singleLine = true, colors = field(),
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri, imeAction = ImeAction.Next),
            modifier = Modifier.fillMaxWidth().focusRequester(first),
        )
        OutlinedTextField(
            user, { user = it }, label = { Text("Username") }, singleLine = true, colors = field(),
            keyboardOptions = KeyboardOptions(imeAction = ImeAction.Next), modifier = Modifier.fillMaxWidth(),
        )
        OutlinedTextField(
            password, { password = it }, label = { Text("Password") }, singleLine = true, colors = field(),
            visualTransformation = PasswordVisualTransformation(),
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password, imeAction = ImeAction.Go),
            keyboardActions = KeyboardActions(onGo = { submit() }), modifier = Modifier.fillMaxWidth(),
        )
        if (error != null) Text(error!!, color = Brand.Bad)
        CsButton(if (busy) "Signing in…" else "Sign in", submit, icon = Icons.Filled.Login, primary = true)
    }
    Box(Modifier.fillMaxSize().background(Brand.Backdrop).statusBarsPadding(), contentAlignment = Alignment.Center) {
        if (tv) {
            // 10-foot: the phone option on the left, the remote form on the right, all on one screen.
            Row(Modifier.widthIn(max = 1300.dp).padding(48.dp), horizontalArrangement = Arrangement.spacedBy(48.dp)) {
                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(14.dp)) { intro() }
                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(14.dp)) { form() }
            }
        } else {
            Column(
                Modifier.widthIn(max = 460.dp).fillMaxWidth().verticalScroll(rememberScrollState()).padding(24.dp),
                verticalArrangement = Arrangement.spacedBy(14.dp),
            ) { intro(); form() }
        }
    }
}

@Composable
fun HomeScreen(model: AppModel) {
    // Day 17 apps 2 (docs/PLAY-NOW.md "Day 17: apps 2", item 3): the bar after a Continue watching Hide, over the rows.
    val first = remember { FocusRequester() } // Home's first focus (HomeRows); day 18: where the TV's focus goes after the bar
    val tv = LocalTv.current
    val undoFocus = remember { FocusRequester() } // D18-2 (TvHide): the bar's Undo, the rows' Down while it shows
    Box(Modifier.fillMaxSize()) {
        HomeRows(model, first, undoFocus.takeIf { tv && TvHide.keepsFocus(model.hideNote) })
        // Day 19 (HomeTab.undoLeft): Home drawn again shows the bar for the time it has left, and not at all once it's up.
        model.hideNote?.takeIf { HomeTab.undoLeft(it, System.currentTimeMillis()) > 0 }?.let { note ->
            HideBar(note, { model.undoHide(it) }, { model.dropHideNote(note) }, Modifier.align(Alignment.BottomCenter),
                refocus = if (tv) ({ runCatching { first.requestFocus() } }) else null, undoFocus = undoFocus, upTo = first.takeIf { tv })
        }
    }
}

/**
 * Day 17 apps 2: "Hidden “Larkspur” from Continue watching · Undo" for HomeTab.HIDE_UNDO_MS (the web's tile), or a Hide's failure.
 * Day 18 (docs/PLAY-NOW.md "Day 18: apps", item 1): on the TV ([refocus] set) Undo takes the focus when the bar comes up
 * (the hidden card has gone, and a remote can't point at the bar), as the web focuses its Undo; when Undo is pressed, or
 * the bar's time is up while Undo still has the focus, the focus goes back to Home's first card ([refocus]) rather than
 * nowhere.
 */
@Composable
private fun HideBar(note: HomeTab.HideNote, undo: (HomeTab.Hidden) -> Unit, done: () -> Unit, modifier: Modifier = Modifier,
                    refocus: (() -> Unit)? = null, undoFocus: FocusRequester = remember { FocusRequester() },
                    upTo: FocusRequester? = null) {
    var undoFocused by remember { mutableStateOf(false) }
    LaunchedEffect(note) {
        if (refocus != null && note.undo != null) runCatching { undoFocus.requestFocus() }
        delay(HomeTab.undoLeft(note, System.currentTimeMillis())) // day 19: from the Hide, not from this drawing
        // D18-2: refocus before done(): done() takes the bar away, which cancels this effect, so the refocus that
        // followed it (after a 100 ms wait) never ran and the focus fell to the Home tab (device check, 9 s).
        if (undoFocused && refocus != null) refocus()
        done()
    }
    Row(modifier.padding(16.dp).background(Brand.Raised, RoundedCornerShape(12.dp))
        .padding(start = 16.dp, end = 8.dp, top = 6.dp, bottom = 6.dp), verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp)) {
        Text(note.words, color = Brand.Text, fontSize = 14.sp, modifier = Modifier.weight(1f, fill = false))
        note.undo?.let { h ->
            CsButton("Undo", { undo(h); refocus?.invoke() },
                // D18-2: Up goes back to Home's first card (the hidden card's row), not whatever row sits above the bar.
                modifier = Modifier.focusRequester(undoFocus).onFocusChanged { undoFocused = it.isFocused }
                    .then(if (upTo != null) Modifier.focusProperties { up = upTo } else Modifier))
        }
    }
}

/**
 * Day 17 apps 2: the phone's long-press menu on a Continue watching card: Hide, and the title page when there is one.
 * Day 18 (item 1): the TV's long OK opens it too (it opened the title page, now the menu's second item). On the TV its
 * first item takes the focus, so the remote is in the menu at once.
 */
@Composable
private fun ContinueMenu(open: Boolean, close: () -> Unit, hide: () -> Unit, page: (() -> Unit)?) {
    // D18-1 (OwnPress): the held OK that opened the menu doesn't press its first item on release.
    DropdownMenu(expanded = open, onDismissRequest = close, modifier = Modifier.ownOkPress()) {
        val firstItem = remember { FocusRequester() }
        // Day 19 (docs/PLAY-NOW.md "Day 19: apps", item 4): opened by touch too (the phone's long press, a TV's touch),
        // Hide takes the focus, as on the TV since day 18: it is highlighted, TalkBack's focus follows the input focus and
        // reads "Hide from Continue watching", and a keyboard's Enter is on it. Focus never presses it: only a tap or OK
        // does (the touch that opened the menu stays with the card's window; OwnPress drops a held OK's release).
        LaunchedEffect(Unit) { delay(50); runCatching { firstItem.requestFocus() } }
        DropdownMenuItem(text = { Text(HomeTab.HIDE) }, onClick = { close(); hide() }, modifier = Modifier.focusRequester(firstItem))
        if (page != null) DropdownMenuItem(text = { Text(HomeTab.TITLE_PAGE) }, onClick = { close(); page() })
    }
}

/**
 * D18-2 (docs/PLAY-NOW.md "Day 18: Android TV"): Undo after a TV Hide. Device QA hid a card with the remote and the
 * focus landed on the next card (0.7, 3.7 and 8.6 s later), not Undo; Down ×3 went to Recently added, so Undo couldn't be
 * reached in its 6 s. The Hide shrinks Continue watching, which re-runs HomeRows' focus effect: 100 ms after the bar's
 * Undo took the focus, it moved it to Home's first card. Now that effect leaves the focus alone while the bar shows an
 * Undo ([keepsFocus]), and Down from the row holding Home's first card ([undoRow]) goes to Undo; Up from Undo goes back
 * there. After Undo, or the bar's time up with Undo focused, HideBar puts the focus on Home's first card, as before.
 */
internal object TvHide {
    /** Day 19: only while its time lasts ([HomeTab.undoLeft]): an old Hide's note no longer holds the rows' focus. */
    fun keepsFocus(note: HomeTab.HideNote?, now: Long = System.currentTimeMillis()): Boolean =
        note?.undo != null && HomeTab.undoLeft(note, now) > 0

    /** The row whose cards take Home's first focus (HomeRows' `first`): Continue watching, else My List, else Recently added. */
    fun undoRow(continueEmpty: Boolean, myListEmpty: Boolean): String =
        if (!continueEmpty) HomeTab.CONTINUE else if (!myListEmpty) HomeTab.MY_LIST else HomeTab.RECENT
}

/** D18-2: Down on a card in this row goes to [target] (the bar's Undo), when there is one. */
private fun Modifier.downTo(target: FocusRequester?): Modifier = if (target == null) this else onKeyEvent { e ->
    e.type == KeyEventType.KeyDown && e.key == Key.DirectionDown && runCatching { target.requestFocus() }.isSuccess
}

@Composable
private fun HomeRows(model: AppModel, first: FocusRequester, undo: FocusRequester? = null) {
    val tv = LocalTv.current
    val home = model.home
    var menuFor by remember { mutableStateOf<Any?>(null) } // day 17 apps 2: the card whose long-press menu is open (day 18: the TV's too)
    val pressed = remember { FocusRequester() } // D16b: the card Back from a title page or the player focuses again
    val list = rememberLazyListState()
    val shown = remember { mutableStateOf<HomeData?>(null) } // D14-8: the rows the list last settled on
    val opened = model.homeOpened.takeIf { tv }
    val back = HomeTab.backFocus(home, opened)
    LaunchedEffect(home.loading, home.recent.size, home.continueWatching.size, home.nextUp.size) {
        if (!home.loading) {
            // D11-3: back up to the first focus's row when the list shows a later one first (HomeTab.scrollTo): a card
            // above the screen isn't laid out, so the focus asked for on it went nowhere. D14-8 (day 15): on the phone
            // too, when Continue watching has just appeared above a list at its top (HomeTab.scrollFor).
            HomeTab.scrollFor(tv, shown.value, home, list.firstVisibleItemIndex, list.firstVisibleItemScrollOffset)
                ?.let { runCatching { list.scrollToItem(it) } }
            shown.value = home
            if (tv) {
                // D16b (HomeTab.backFocus): Back focuses the card that was pressed, on its row (scrolled into view, and
                // the row to the card: CardRow), not the first Continue watching card, whose OK replayed another film.
                val target = HomeTab.backFocus(home, model.homeOpened)
                target?.let { runCatching { list.scrollToItem(it.item) } }
                delay(100)
                // D18-2 (TvHide): a Hide shrinks Continue watching and lands here; the bar's Undo keeps the focus it took.
                if (TvHide.keepsFocus(model.hideNote)) return@LaunchedEffect
                if (target == null || runCatching { pressed.requestFocus() }.isFailure) runCatching { first.requestFocus() }
            }
        }
    }
    val pressedIn = { row: String -> pressed.takeIf { back != null && opened?.row == row } }
    when {
        home.loading -> Loading()
        home.error != null && home.recent.isEmpty() ->
            Message("Can't load your library", home.error, "Try again", { model.refreshHome() })
        home.recent.isEmpty() && home.continueWatching.isEmpty() ->
            Message("Your library is empty", "Films and series you add in Clearstream on the web appear here.",
                "Refresh", { model.refreshHome() })
        else -> LazyColumn(state = list, contentPadding = PaddingValues(bottom = 32.dp)) {
            // The first Continue watching card is the likeliest Play: get its playback info ready.
            home.continueWatching.firstOrNull()?.let { model.graph.playback.prefetch(it.media.id) }
            if (home.error != null) item { Text(home.error, color = Brand.Warning, modifier = Modifier.padding(16.dp)) }
            // D18-2 (TvHide.undoRow): while the bar's Undo shows, Down from the row with Home's first card goes to Undo.
            val undoRow = TvHide.undoRow(HomeTab.continueCards(home).isEmpty(), home.myList.isEmpty())
            val toUndo = { row: String -> Modifier.downTo(undo.takeIf { undoRow == row }) }
            item { Box(toUndo(HomeTab.CONTINUE)) {
                // Day 17: the server's points and the next-up entries (episodes not on the NAS), one card per show.
                CardRow(HomeTab.CONTINUE, HomeTab.continueCards(home), { it.key }, first,
                    pressedIn(HomeTab.CONTINUE), opened?.key) { card ->
                    // Day 17 apps 2: the title page, the long press's action before (the TV's until day 18).
                    val page: (() -> Unit)? = when (card) {
                        is HomeTab.ContinueCard.Coming -> ({ model.openNextUp(card.entry) })
                        is HomeTab.ContinueCard.Playing -> model.libraryItemFor(card.item)?.let { item -> {
                            model.homeOpened = HomeTab.Opened(HomeTab.CONTINUE, card.item.media.id)
                            model.open(Screen.Detail(item))
                        } }
                    }
                    // The long press opens a menu: Hide (as the web's ×), and the title page. Day 18 (item 1): the TV's long
                    // OK too, with Undo in the bar after (HideBar); it opened the title page, the menu's second item now.
                    val longPress: () -> Unit = { menuFor = card.key }
                    val menu: @Composable () -> Unit = { ContinueMenu(menuFor == card.key, { menuFor = null }, { model.hideContinue(card) }, page) }
                    if (card is HomeTab.ContinueCard.Coming) {
                        val u = card.entry
                        Box {
                            WideCard(
                                title = u.show.ifBlank { u.title?.title.orEmpty() },
                                caption = u.words, // "Next: S2 E4 · Title"
                                image = u.title?.backdrop ?: u.display?.backdrop ?: u.title?.poster,
                                progress = 0f,
                                onClick = { model.openNextUp(u) },
                                onLongClick = longPress,
                                note = HomeTab.nextUpNote(u), // "Not in your library yet. Get it with Get & play …"
                            )
                            menu()
                        }
                        return@CardRow
                    }
                    val c = (card as HomeTab.ContinueCard.Playing).item
                    val d = c.display
                    Box {
                        WideCard(
                            title = d?.title?.takeIf { it.isNotBlank() } ?: c.media.title,
                            caption = HomeTab.continueCaption(c), // day 14: "S1 E3"; day 16: "Next: S2 E4 · Title"
                            image = d?.backdrop ?: model.api.posterUrl(c.media),
                            progress = (c.position / c.duration).toFloat(),
                            onClick = { model.homeOpened = HomeTab.Opened(HomeTab.CONTINUE, c.media.id); model.playContinue(c) },
                            onLongClick = longPress,
                        )
                        menu()
                    }
                }
            } }
            val noContinue = HomeTab.continueCards(home).isEmpty() // day 17: next-up cards alone take the first focus too
            item { Box(toUndo(HomeTab.MY_LIST)) { LibraryRow(model, HomeTab.MY_LIST, home.myList, first.takeIf { noContinue }, pressedIn(HomeTab.MY_LIST), opened?.key) } }
            item { Box(toUndo(HomeTab.RECENT)) { LibraryRow(model, HomeTab.RECENT, home.recent, first.takeIf { noContinue && home.myList.isEmpty() }, pressedIn(HomeTab.RECENT), opened?.key) } }
            item { LibraryRow(model, HomeTab.FILMS, home.movies, pressed = pressedIn(HomeTab.FILMS), pressedKey = opened?.key) }
            item { LibraryRow(model, HomeTab.SERIES, home.series, pressed = pressedIn(HomeTab.SERIES), pressedKey = opened?.key) }
            if (tv) item { Spacer(Modifier.height(40.dp)) }
        }
    }
}

fun LibraryItem.caption(): String? = when {
    kind == "series" && summary != null && summary.total > 0 -> "${summary.ready} of ${summary.total} episodes"
    kind == "series" -> "${files.size} episode${if (files.size == 1) "" else "s"}"
    else -> year.ifBlank { null }
}

fun LibraryItem.image(model: AppModel): String? = poster ?: files.firstOrNull()?.media?.let { model.api.posterUrl(it) }

@Composable
fun LibraryRow(model: AppModel, title: String, items: List<LibraryItem>, first: FocusRequester? = null,
               pressed: FocusRequester? = null, pressedKey: Any? = null) {
    CardRow(title, items, { it.key }, first, pressed, pressedKey) { item ->
        val resume = item.resume
        PosterCard(
            item.name, item.caption(), item.image(model),
            onClick = { model.homeOpened = HomeTab.Opened(title, item.key); model.open(Screen.Detail(item)) }, // D16b

            progress = resume?.let { (it.position / it.duration).toFloat() },
        )
    }
}

/**
 * Day 10 review (R10-3, docs/PLAY-NOW.md "Day 10 review fixes"): one load shared by every caller, run in [scope] (the
 * screen's), not the caller's. Search's whole-library fetch (up to 49 pages) ran in the keystroke's LaunchedEffect,
 * so each keystroke cancelled it and the next started again at page 1, and it was kept only once it finished. A caller
 * cancelled while waiting leaves the load running; the next caller waits for the same one. A failed load (null) is
 * forgotten, so the next caller asks again.
 */
class SharedLoad<T : Any>(private val scope: CoroutineScope, private val load: suspend () -> T) {
    private var running: Deferred<T?>? = null

    suspend fun get(): T? {
        val job = synchronized(this) { running ?: scope.async { runCatching { load() }.getOrNull() }.also { running = it } }
        val got = job.await()
        if (got == null) synchronized(this) { if (running === job) running = null }
        return got
    }
}

@Composable
fun SearchScreen(model: AppModel) {
    val tv = LocalTv.current
    var query by remember { mutableStateOf("") }
    var results by remember { mutableStateOf<List<LibraryItem>?>(null) }
    var fresh by remember { mutableStateOf<List<com.clearstream.android.api.Title>>(emptyList()) } // day 23: not on the NAS
    var error by remember { mutableStateOf<String?>(null) }
    var searching by remember { mutableStateOf(false) }
    // D9-10: the whole library, once a visit. R10-3: asked in the screen's own scope, so the next keystroke (which
    // cancels the search below) doesn't cancel it and start again at page 1; the next search waits for the same one.
    val wholeScope = rememberCoroutineScope()
    val whole = remember { SharedLoad(wholeScope) { model.api.wholeLibrary() } }
    val focus = remember { FocusRequester() }
    LaunchedEffect(Unit) { runCatching { focus.requestFocus() } }
    LaunchedEffect(query) {
        if (query.isBlank()) { results = null; fresh = emptyList(); searching = false; return@LaunchedEffect }
        delay(250) // typing: search when it pauses
        val words = query.trim()
        try {
            val named = model.api.library(q = words, pageSize = 60).items
            error = null
            // D9-10 (SearchHits): names that hold the words show at once; the catalog's answer may add the library's
            // titles under another name ("mr halfway s" → "Mr Halfway"). "Nothing called…" waits for it.
            results = named
            fresh = emptyList()
            searching = true
            val catalog = coroutineScope {
                listOf("movie", "series").map { kind -> async { runCatching { model.api.catalog(kind, words) }.getOrDefault(emptyList()) } }
                    .flatMap { it.await() }
            }
            if (SearchHits.needsLibrary(named, catalog)) {
                val all = whole.get()
                results = SearchHits.merge(named, catalog, all.orEmpty())
                fresh = SearchHits.newTitles(catalog, results.orEmpty(), all) // day 23: Get & play from search
            } else {
                results = named
                fresh = emptyList()
            }
        } catch (e: Exception) {
            if (e is kotlinx.coroutines.CancellationException) throw e
            error = e.message
        } finally {
            searching = false
        }
    }
    Column(Modifier.fillMaxSize().padding(horizontal = if (tv) 48.dp else 16.dp)) {
        OutlinedTextField(
            query, { query = it }, singleLine = true, colors = field(),
            placeholder = { Text("Search films and shows") },
            modifier = Modifier.fillMaxWidth().padding(top = 12.dp).focusRequester(focus),
        )
        if (error != null) Text(error!!, color = Brand.Bad, modifier = Modifier.padding(8.dp))
        val list = results
        // Day 23: the web's groups, "In your library" first (it plays at once), then the catalog's "Movies" and
        // "TV Shows" the library doesn't hold, each opening its title page with Get & play.
        val groups = listOf("In your library" to null, "Movies" to "movie", "TV Shows" to "series")
        when {
            searching && list.isNullOrEmpty() && fresh.isEmpty() -> Text("Searching…", color = Brand.Muted, modifier = Modifier.padding(top = 16.dp))
            list == null -> Text("Films and shows in your library, and new ones to Get & play.", color = Brand.Muted, modifier = Modifier.padding(top = 16.dp))
            list.isEmpty() && fresh.isEmpty() -> Message("Nothing called “$query”", "Check the spelling, or try fewer words.")
            else -> LazyVerticalGrid(
                GridCells.Adaptive(if (tv) 160.dp else 112.dp),
                contentPadding = PaddingValues(vertical = 16.dp),
                horizontalArrangement = Arrangement.spacedBy(12.dp),
                verticalArrangement = Arrangement.spacedBy(16.dp),
            ) {
                for ((label, kind) in groups) {
                    val titles = if (kind == null) emptyList() else fresh.filter { it.kind == kind }
                    if (kind == null && list.isEmpty() || kind != null && titles.isEmpty()) continue
                    item(key = "head:$label", span = { androidx.compose.foundation.lazy.grid.GridItemSpan(maxLineSpan) }) {
                        Text(label, color = Brand.Text, fontWeight = FontWeight.SemiBold, fontSize = if (tv) 20.sp else 16.sp)
                    }
                    if (kind == null) items(list, key = { it.key }) { item ->
                        PosterCard(item.name, item.caption(), item.image(model), onClick = { model.open(Screen.Detail(item)) })
                    } else items(titles, key = { "cat:${it.kind}:${it.id}" }) { t ->
                        PosterCard(t.title, t.year.ifBlank { null }, t.poster, onClick = { model.open(Screen.Catalog(t)) })
                    }
                }
            }
        }
    }
}

@Composable
fun SettingsScreen(model: AppModel) {
    val tv = LocalTv.current
    val settings = model.graph.settings
    val scope = rememberCoroutineScope()
    var greedy by remember { mutableStateOf(settings.greedy) }
    var budget by remember { mutableFloatStateOf(settings.budgetGb.toFloat()) }
    var autoplay by remember { mutableStateOf(settings.autoplayNext) }
    var pip by remember { mutableStateOf(settings.pipOnLeave) }
    var usage by remember { mutableLongStateOf(-1L) }
    var films by remember { mutableStateOf(0) }
    suspend fun measure() = withContext(Dispatchers.IO) {
        val list = model.graph.store.films()
        usage = list.sumOf { it.bytes }
        films = list.count { it.bytes > 0 }
    }
    LaunchedEffect(Unit) { measure() }
    Column(
        Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(horizontal = if (tv) 48.dp else 16.dp, vertical = 16.dp),
        verticalArrangement = Arrangement.spacedBy(14.dp),
    ) {
        Text("Settings", color = Brand.Text, fontSize = 26.sp, fontWeight = FontWeight.Bold)
        Section("Account")
        if (tv) {
            // Day 22 (tv/Who.kt): the person in words, Who's watching? from here too, and Sign out takes only them off.
            Text("Signed in as ${com.clearstream.android.tv.Who.personName(settings.username)}", color = Brand.Muted)
            Row(horizontalArrangement = Arrangement.spacedBy(14.dp), verticalAlignment = Alignment.CenterVertically) {
                CsButton("Switch person", { model.askWhoNow() }, icon = Icons.Filled.Person)
                CsButton("Sign out", { model.signOut() }, icon = Icons.Filled.Logout)
                Text(com.clearstream.android.tv.Who.signOutWords(settings.username), color = Brand.Muted)
            }
        } else {
            Text("${settings.username} on ${settings.server}", color = Brand.Muted)
            CsButton("Sign out", { model.signOut() }, icon = Icons.Filled.Logout)
        }

        Section("Player")
        Toggle("Download ahead while watching",
            "Saves the whole film to this device, in order, as fast as your library sends it. Pauses and slow Wi-Fi then don't stop playback, and skipping within what is saved is instant.",
            greedy) { greedy = it; settings.greedy = it }
        Text("Space for downloaded video: ${budget.toInt()} GB", color = Brand.Text)
        Slider(
            budget, { budget = kotlin.math.round(it) }, valueRange = 1f..64f,
            onValueChangeFinished = { settings.budgetGb = budget.toInt() },
            colors = SliderDefaults.colors(thumbColor = Brand.Aqua, activeTrackColor = Brand.Aqua),
        )
        Text(
            if (usage < 0) "Measuring…" else "${"%.1f".format(usage / 1e9)} GB used by $films film${if (films == 1) "" else "s"}. " +
                "When space runs out, the films you watched longest ago are removed first.",
            color = Brand.Muted,
        )
        CsButton("Clear downloaded video", {
            scope.launch {
                withContext(Dispatchers.IO) { model.graph.store.clear() }
                measure()
            }
        }, icon = Icons.Filled.Delete)
        Toggle("Play the next episode automatically", "Stops after three episodes in a row without a button press.", autoplay) {
            autoplay = it; settings.autoplayNext = it
        }
        if (!tv) Toggle("Picture in Picture when I leave the app", "Keeps the film playing in a small window.", pip) {
            pip = it; settings.pipOnLeave = it
        }
        Section("About")
        Text("Clearstream for Android ${BuildConfig.VERSION_NAME}", color = Brand.Muted)
        CsButton("Refresh library", { model.refreshHome() }, icon = Icons.Filled.Refresh)
    }
}

@Composable
private fun Section(text: String) {
    Text(text, color = Brand.Aqua, fontWeight = FontWeight.SemiBold, fontSize = 15.sp, modifier = Modifier.padding(top = 10.dp))
}

@Composable
private fun Toggle(title: String, body: String, value: Boolean, onChange: (Boolean) -> Unit) {
    Focusable(onClick = { onChange(!value) }, lift = 1.02f, modifier = Modifier.fillMaxWidth()) {
        Row(Modifier.fillMaxWidth().background(Brand.Surface).padding(14.dp), verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text(title, color = Brand.Text, fontWeight = FontWeight.SemiBold)
                Text(body, color = Brand.Muted, fontSize = 13.sp)
            }
            Spacer(Modifier.padding(6.dp))
            Switch(value, null, colors = SwitchDefaults.colors(checkedTrackColor = Brand.Aqua, checkedThumbColor = Brand.Ink))
        }
    }
}
