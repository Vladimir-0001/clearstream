package com.clearstream.android.ui

import android.app.Application
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.clearstream.android.api.ApiClient
import com.clearstream.android.api.ApiException
import com.clearstream.android.api.ContinueItem
import com.clearstream.android.api.LibraryItem
import com.clearstream.android.api.NextUp
import com.clearstream.android.api.Position
import com.clearstream.android.api.Title
import com.clearstream.android.graph
import com.clearstream.android.player.PlayRequest
import com.clearstream.android.player.episodeText
import com.clearstream.android.tv.Who
import com.clearstream.android.api.Availability
import com.clearstream.android.api.Releases
import com.clearstream.android.getplay.GetPlay
import com.clearstream.android.getplay.GetPlayRun
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Job
import kotlinx.coroutines.async
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull

sealed interface Screen {
    data object Home : Screen
    data object Search : Screen
    data object Settings : Screen
    data object Player : Screen
    data class Detail(val item: LibraryItem) : Screen
    /** Day 23: a catalog title from search, not (or not yet) in the library: its page with Get & play (CatalogScreen). */
    data class Catalog(val title: Title) : Screen
}

data class HomeData(
    val loading: Boolean = true,
    val error: String? = null,
    val continueWatching: List<ContinueItem> = emptyList(),
    /** Day 17: next episodes not on the NAS (GET /api/playback/next-up), in Continue watching (HomeTab.continueCards). */
    val nextUp: List<NextUp> = emptyList(),
    val recent: List<LibraryItem> = emptyList(),
    val movies: List<LibraryItem> = emptyList(),
    val series: List<LibraryItem> = emptyList(),
    val myList: List<LibraryItem> = emptyList(),
    val myListIds: Set<String> = emptySet(),
)

class AppModel(app: Application) : AndroidViewModel(app) {
    val graph = app.graph
    val api get() = graph.api

    /** null while checking the saved session at start. */
    var signedIn by mutableStateOf<Boolean?>(null)
        private set
    var stack by mutableStateOf(listOf<Screen>(Screen.Home))
        private set
    var home by mutableStateOf(HomeData())
        private set

    val screen: Screen get() = stack.last()

    /** D16b TV focus (HomeTab.backFocus): the Home card last pressed, which Back to Home focuses again. */
    var homeOpened: HomeTab.Opened? = null

    /** Day 17 apps 2: the bar under Home after a Continue watching Hide (HomeTab.HideNote), or null. */
    var hideNote by mutableStateOf<HomeTab.HideNote?>(null)
        private set

    /** D14-2: the player's last closing save (Back), which a title page's refreshContinue waits for. */
    private var closing: Job? = null

    /**
     * Day 22 (tv/Who.kt, docs/PLAY-NOW.md "Day 22: Who's watching? on Android TV and Roku"): Who's watching? on a TV,
     * or null. [adding]: Add a person (the code sign-in) is up. [note]: a line under the tiles ("Ana isn't on this TV
     * any more."). Drawn over everything but the player, signed in or not.
     */
    data class WhoState(val tiles: Who.Tiles, val adding: Boolean = false, val note: String? = null)

    var whos by mutableStateOf<WhoState?>(null)
        private set

    /** Day 22: bumped when the TV's person changes, so an answer asked for the person before is never drawn. */
    private var personGen = 0
    private var asking: kotlinx.coroutines.Deferred<Boolean>? = null
    private val tv get() = graph.isTv

    init {
        viewModelScope.launch { checkSession() }
    }

    private suspend fun checkSession() {
        if (graph.settings.server.isEmpty()) {
            signedIn = false
            return
        }
        if (tv) return tvStart()
        signedIn = try {
            val info = api.session()
            info.authenticated || (api.reauthenticate?.invoke() == true)
        } catch (e: ApiException) {
            // Offline at start: show the app with what loads, rather than a sign-in form for a working account.
            graph.credentials.load() != null
        }
        if (signedIn == true) refreshHome()
    }

    /**
     * Day 22: a TV's start, as the TV web app's: the person chosen here within [Who.IDLE_MS] goes straight to Home (the
     * list, in the background, keeps a code sign-in on Who's watching); otherwise it asks who is watching before any
     * rows are asked for. Nobody to offer: the saved password signs in again (its own account), else the sign-in form.
     */
    private suspend fun tvStart() {
        val info = try { api.session() } catch (e: ApiException) { null } catch (e: IllegalArgumentException) {
            null // review: a 200 that isn't JSON (a captive portal) is no answer either
        }
        val user = info?.username.takeIf { info?.authenticated == true }
        if (user != null) graph.settings.username = user
        when (Who.start(info != null, user, graph.who.kept(), graph.credentials.load() != null, now())) {
            Who.Start.HOME -> {
                if (info == null) {
                    // Offline at start: Home with what loads, as before, for the person chosen here last. Review A1:
                    // as that person, so a later Who's watching? has their tile to offer.
                    api.username = Who.offlineUser(graph.settings.username, graph.who.kept())
                } else {
                    graph.who.chose(user, now())
                    viewModelScope.launch { runCatching { api.tvPeople() } }
                }
                signedIn = true
                refreshHome()
                return
            }
            Who.Start.SIGN_IN -> { signedIn = false; return }
            Who.Start.ASK -> Unit
        }
        if (askWho()) return
        if (api.reauthenticate?.invoke() == true) {
            // Signed in again with the saved password: still asked (the one tile is also where Add a person is).
            if (!askWho()) { signedIn = true; refreshHome() }
            return
        }
        signedIn = false
    }

    private fun now() = System.currentTimeMillis()

    /** Day 22: the TV is in use (a key, or the player open, every minute); never Who's watching? itself (review A3). */
    fun touch() { if (tv && whos == null) graph.who.touch(current(), now()) }

    /** Day 22: the account signed in now: the client's, else the one saved here (an unreached start: review A1). */
    private fun current(): String? = api.username?.takeIf { it.isNotEmpty() } ?: graph.settings.username.takeIf { it.isNotEmpty() }

    /** Day 22: time to ask again: somebody was chosen, and the TV was left [Who.IDLE_MS] since; never in the player. */
    fun whoDue(): Boolean = tv && Who.due(signedIn == true, whos != null, screen == Screen.Player, graph.who.kept(), now())

    /** Day 22, review: the TV's list, or null when the NAS doesn't answer it (also a 200 that isn't JSON: a captive portal). */
    private suspend fun listPeople(): List<com.clearstream.android.api.TvPerson>? =
        try { api.tvPeople() } catch (e: ApiException) { null } catch (e: IllegalArgumentException) { null }

    /**
     * Day 22: Who's watching?, when this TV has anyone to offer: true when it is shown, false when nobody linked it and
     * nobody is signed in. An older server without the list, or no answer, offers whoever is signed in. [saved]: the
     * account saved here counts as signed in while [signedIn] (not after its session ended or it signed out).
     */
    suspend fun askWho(note: String? = null, saved: Boolean = true): Boolean {
        asking?.let { return it.await() }
        val job = viewModelScope.async {
            val t = Who.offer(listPeople(), api.username, graph.settings.username, saved && signedIn == true, graph.who.kept()?.user)
            if (t == null) false else { whos = WhoState(t, note = note); true }
        }
        asking = job
        return try { job.await() } finally { asking = null }
    }

    /**
     * The waking key's ask. Review A1: nobody to offer still counts as use, so [whoDue] clears and the next key is the
     * person's own; before, every key after it was eaten as another wake.
     */
    fun askWhoNow() { viewModelScope.launch { if (!askWho()) graph.who.chose(current(), now()) } }

    /** Day 22: a tile picked. The person signed in now carries on; anyone else is the server's switch. */
    fun pickPerson(tile: Who.Tile) {
        val shown = whos ?: return
        if (Who.carriesOn(tile, api.username)) return watchAs(tile.name)
        val id = tile.id ?: return
        viewModelScope.launch {
            try {
                val s = api.tvSwitch(id)
                watchAs(s.username ?: tile.name)
            } catch (e: Exception) {
                if (e is kotlinx.coroutines.CancellationException) throw e
                if (e !is ApiException && e !is IllegalArgumentException) throw e // review: a 200 that isn't JSON too
                whos = WhoState(Who.offer(listPeople(), api.username, graph.settings.username, signedIn == true,
                    graph.who.kept()?.user) ?: Who.Tiles(emptyList(), 0),
                    note = when {
                        e is ApiException && e.status == 404 -> Who.goneWords(tile.name)
                        e is ApiException -> e.message ?: shown.note
                        else -> shown.note
                    })
            }
        }
    }

    fun addPerson(on: Boolean) { whos = whos?.copy(adding = on, note = null) }

    /** Day 22: a code sign-in went through (Add a person): the list keeps the new person on this TV, then their Home. */
    fun linked(username: String) {
        viewModelScope.launch {
            runCatching { api.tvPeople() }
            watchAs(username)
        }
    }

    private fun watchAs(username: String) {
        // A password sign-in was this TV's and someone else is chosen: the server ended it on the switch (a TV's
        // people are code sign-ins only), so its saved password goes too and never signs it in again unseen.
        val pw = graph.settings.passwordUser
        if (pw != null && graph.settings.username.equals(pw, ignoreCase = true) && !username.equals(pw, ignoreCase = true)) {
            graph.credentials.clear()
            graph.settings.passwordUser = null
        }
        if (!username.equals(graph.settings.username, ignoreCase = true)) forgetPerson()
        graph.settings.username = username
        graph.who.chose(username, now())
        whos = null
        signedIn = true
        stack = listOf(Screen.Home)
        refreshHome()
    }

    /**
     * Day 22: what this TV held for the person before (Home's rows, the Hide bar, the TV launcher's Continue watching
     * row) is never shown to the next one, and an answer asked for them is dropped ([personGen]).
     */
    private fun forgetPerson() {
        personGen++
        home = HomeData()
        hideNote = null
        homeOpened = null
        com.clearstream.android.tv.WatchNext.clear(getApplication())
    }

    /** Day 22: the person's TV session ended (Settings → Devices on their phone…): whoever else linked it, else sign-in. */
    private fun sessionEnded() {
        if (!tv) { signedIn = false; return }
        viewModelScope.launch {
            api.csrf = null
            api.username = null
            if (!askWho(saved = false)) signedIn = false // their saved name is not someone to offer now
        }
    }

    /** Tries what the user typed as https, then http; returns an error in plain words, or null. */
    suspend fun signIn(server: String, user: String, password: String): String? {
        if (server.isBlank()) return "Enter your Clearstream server's address."
        if (user.isBlank() || password.isEmpty()) return "Enter your username and password."
        var last: String? = null
        for (candidate in ApiClient.candidates(server)) {
            api.baseUrl = candidate
            try {
                val info = api.login(user.trim(), password)
                if (!info.authenticated) return "Sign-in was refused."
                graph.settings.server = candidate
                if (!user.trim().equals(graph.settings.username, ignoreCase = true)) forgetPerson()
                graph.settings.username = user.trim()
                graph.credentials.save(password)
                graph.settings.passwordUser = user.trim() // day 22: the password signs in again only as this account
                if (tv) graph.who.chose(user.trim(), now())
                signedIn = true
                stack = listOf(Screen.Home)
                refreshHome()
                return null
            } catch (e: ApiException) {
                SignInError.words(e.status, e.message)?.let { return it }
                last = "The server answered ${e.status}: ${e.message}".takeIf { e.status != 0 }
                    ?: "Can't reach $server. Check the address and that Tailscale is connected."
            }
        }
        return last
    }

    fun signOut() {
        viewModelScope.launch {
            graph.playback.stop()
            if (tv) return@launch tvSignOut()
            api.logout()
            graph.credentials.clear()
            home = HomeData()
            signedIn = false
        }
    }

    /**
     * Day 22: Settings → Sign out on a TV takes this person off it (their TV session ends, so the list drops them); the
     * jar of the others stays. The saved password goes only when it is theirs. Anyone else on this TV is asked for.
     */
    private suspend fun tvSignOut() {
        val user = api.username ?: graph.settings.username
        api.logoutPerson()
        if (user.isNotEmpty() && Who.samePerson(graph.settings.passwordUser, user)) {
            graph.credentials.clear()
            graph.settings.passwordUser = null
        }
        forgetPerson()
        graph.who.chose(null, now())
        if (!askWho(saved = false)) signedIn = false // nor the person who just signed out
    }

    /** [saving]: the player's closing save, waited for (up to 8 s) so Continue watching has its point (D9-4). */
    fun refreshHome(saving: Job? = null) {
        viewModelScope.launch {
            val gen = personGen // day 22: rows asked for the person before a switch are never drawn for the next
            home = home.copy(loading = home.recent.isEmpty() && home.continueWatching.isEmpty(), error = null)
            withTimeoutOrNull(8_000) { saving?.join() }
            try {
                // D9-3: points the server missed go up first, when there are any (none: no wait at all).
                if (graph.unsent.all(graph.settings.username.lowercase()).isNotEmpty()) graph.playback.sendUnsent()
                val cont = async { runCatching { api.continueWatching() }.getOrDefault(emptyList()) }
                // Day 17: asked beside it (the server answers both from one lookup); an older server has no route.
                val ups = async { runCatching { api.nextUp() }.getOrDefault(emptyList()) }
                val saved = async { runCatching { api.watchlist() }.getOrDefault(emptyList<Title>()) }
                val library = api.library(pageSize = 100).items
                val savedIds = saved.await().map { it.id }.toSet()
                if (gen != personGen) return@launch
                // Day 19 (HomeTab.keepHidden): a card whose Undo is still offered stays hidden, as the server has it.
                home = HomeTab.keepHidden(HomeData(
                    loading = false,
                    continueWatching = cont.await(),
                    nextUp = ups.await(),
                    recent = library.take(24),
                    movies = library.filter { it.kind == "movie" },
                    series = library.filter { it.kind == "series" },
                    myList = library.filter { it.title?.id in savedIds },
                    myListIds = savedIds,
                ), hideNote, System.currentTimeMillis())
            } catch (e: ApiException) {
                if (gen != personGen) return@launch
                if (e.status == 401) sessionEnded()
                home = home.copy(loading = false, error = when (e.status) {
                    0 -> "Can't reach your Clearstream server. Check that Tailscale is connected."
                    else -> e.message
                })
            }
        }
    }

    fun toggleMyList(title: Title) {
        val saved = title.id !in home.myListIds
        home = home.copy(myListIds = if (saved) home.myListIds + title.id else home.myListIds - title.id)
        viewModelScope.launch {
            runCatching { api.setWatchlist(title.kind, title.id, saved) }
            refreshHome()
        }
    }

    fun open(screen: Screen) {
        stack = stack + screen
    }

    fun tab(screen: Screen) {
        // D11-3: the Home tab asks for Home again, as Back to it does (HomeTab).
        val (next, reload) = HomeTab.go(screen)
        stack = next
        homeOpened = null // D16b: a tab opens Home on its first card, as before
        if (reload) refreshHome()
    }

    /** Back: true when handled inside the app. */
    fun back(): Boolean {
        if (stack.size <= 1) return false
        val saving = if (screen == Screen.Player) graph.playback.stop() else null
        if (saving != null) closing = saving // D14-2: refreshContinue waits for it
        val fromPlayer = screen == Screen.Player
        stack = stack.dropLast(1)
        if (screen == Screen.Home) refreshHome(saving)
        (screen as? Screen.Detail)?.takeIf { fromPlayer }?.let { refreshTitle(it, saving) }
        return true
    }

    /**
     * D9-4 (docs/PLAY-NOW.md "Day 9: Android fixes"): the title page after the player closed. It kept the item it was
     * opened with ("Play", no Resume, after watching). Once the closing save is done (up to 8 s) and any unsent points
     * went up, the library is asked for this title again, with this device's unsent points over it ([TitleRefresh]).
     */
    private fun refreshTitle(shown: Screen.Detail, saving: Job?) {
        // D10-3 (docs/PLAY-NOW.md "Day 10: Android fixes"): this device's points first, then the bounded waits and the
        // library's answer (TitleRefresh.after).
        val account = graph.settings.username.lowercase()
        val item = shown.item
        var current = shown
        viewModelScope.launch {
            TitleRefresh.after(
                item, saving,
                unsent = { graph.unsent.all(account).toMap() },
                offset = { graph.playback.clockOffset },
                nowSec = { System.currentTimeMillis() / 1000.0 },
                flush = { graph.playback.sendUnsent() },
                library = { runCatching { api.library(q = item.name, kind = item.kind, pageSize = 100).items.firstOrNull { it.key == item.key } }.getOrNull() },
                show = { next ->
                    val at = stack.indexOf(current)
                    if (at >= 0) {
                        val page = Screen.Detail(next)
                        stack = stack.toMutableList().also { it[at] = page }
                        current = page
                    }
                },
            )
        }
    }

    fun play(request: PlayRequest) {
        graph.playback.play(request)
        if (screen != Screen.Player) open(Screen.Player)
    }

    // ----- Day 23: Get & play (getplay/GetPlayRun.kt, docs/PLAY-NOW.md "Day 23: Get & play on Android")

    /** A press under way: its title, the wait's words, or how it ended ([fail]: the words and whether Try again helps). */
    data class Getting(val title: Title, val target: GetPlay.Target?, val step: GetPlay.Step?, val fail: GetPlayRun.Outcome.Fail? = null)

    var getting by mutableStateOf<Getting?>(null)
        private set

    /** The rights question on screen: [offer] "You'll get: …"; answered with null (Cancel) or whether ready-ahead was ticked. */
    data class RightsAsk(val offer: String?, val answer: CompletableDeferred<Boolean?>)

    var rightsAsk by mutableStateOf<RightsAsk?>(null)
        private set

    private var getJob: Job? = null

    private fun account() = current().orEmpty()

    fun getAndPlay(title: Title, target: GetPlay.Target?, avail: Availability?, prepared: Releases?) {
        getJob?.cancel()
        getting = null
        val api = api
        val port = object : GetPlayRun.Port {
            override fun now() = android.os.SystemClock.elapsedRealtime()
            override suspend fun sleep(ms: Long) = kotlinx.coroutines.delay(ms)
            override suspend fun releases(wait: Double) = api.releases(title.kind, title.id, target?.season, target?.episode, wait)
            override suspend fun availability(tracked: Set<String>, wait: Double, since: String?) =
                api.availability(title.kind, title.id, tracked, wait, since)
            override suspend fun add(r: com.clearstream.android.api.Release) = api.fromResult(r)
            override suspend fun call(hash: String, what: String) = api.torrentCall(hash, what)
            override fun rightsRemembered() = graph.settings.rights(account())
            override suspend fun rights(offer: String?): Boolean {
                if (rightsRemembered()) return true
                val ask = RightsAsk(offer, CompletableDeferred())
                rightsAsk = ask
                val ahead = try { ask.answer.await() } finally { if (rightsAsk === ask) rightsAsk = null }
                    ?: return false
                graph.settings.rightsAnswered(account())
                if (ahead) viewModelScope.launch {
                    runCatching { api.setReadyAhead(true) }.onFailure {
                        android.widget.Toast.makeText(getApplication(), "Couldn’t turn on ready-ahead. Try it in Settings.", android.widget.Toast.LENGTH_LONG).show()
                    }
                }
                return true
            }
        }
        val run = GetPlayRun(port, target, isAdmin = false, say = { step -> getting = Getting(title, target, step) })
        val pressed = android.os.SystemClock.elapsedRealtime()
        getJob = viewModelScope.launch {
            when (val out = run.run(avail, prepared)) {
                is GetPlayRun.Outcome.Play -> {
                    // The press's share of press → picture; the player's own first_frame line follows from the hand-off.
                    android.util.Log.i(com.clearstream.android.player.PlaybackController.METRIC,
                        "getplay_handoff ms=${android.os.SystemClock.elapsedRealtime() - pressed} media=${out.media.id} download=${out.download}")
                    getting = null
                    val ep = target?.let { t -> title.episodes.firstOrNull { it.season == t.season && it.episode == t.episode } }
                    play(PlayRequest(
                        media = out.media, title = title.title,
                        subtitle = target?.let { "S${it.season} E${it.episode}" + (ep?.title?.takeIf { t -> t.isNotBlank() }?.let { t -> " · $t" } ?: "") },
                        artwork = title.backdrop ?: title.poster,
                        seriesId = title.id.takeIf { title.kind == "series" },
                        season = target?.season, episode = target?.episode,
                    ))
                }
                is GetPlayRun.Outcome.Fail -> getting = Getting(title, target, getting?.step, out)
                GetPlayRun.Outcome.Declined -> getting = null
            }
        }
    }

    /** Back or Cancel on the wait: the press stops, and what it started is cancelled or kept (GetPlayRun's finally). */
    fun stopGetting() {
        getJob?.cancel()
        getJob = null
        getting = null
        rightsAsk?.answer?.complete(null)
    }

    fun answerRights(yes: Boolean, ahead: Boolean) {
        rightsAsk?.answer?.complete(if (yes) ahead else null)
    }

    fun closePlayer() {
        if (screen == Screen.Player) back()
    }

    /** Continue watching card → its library title, for the title page. */
    fun libraryItemFor(item: ContinueItem): LibraryItem? {
        val all = home.recent + home.movies + home.series
        return all.firstOrNull { li -> li.files.any { it.media.id == item.media.id } }
            ?: item.display?.titleId?.let { id -> all.firstOrNull { it.title?.id == id } }
    }

    /**
     * Day 17: a next-up card ([NextUp]) → the show's title page, whose main button names the episode and says where to
     * get it (TitleMain, D15-7). The show is in the library (an episode of it was watched); Home's first 100 titles may
     * not hold it, so the library is asked by name then. Nothing opens when it can't be found.
     */
    fun openNextUp(entry: NextUp) {
        val id = entry.title?.id ?: return
        homeOpened = HomeTab.Opened(HomeTab.CONTINUE, HomeTab.ContinueCard.Coming(entry).key)
        val known = (home.series + home.recent + home.movies).firstOrNull { it.title?.id == id }
        if (known != null) return open(Screen.Detail(known))
        viewModelScope.launch {
            runCatching { api.library(q = entry.show, kind = "series", pageSize = 100).items.firstOrNull { it.title?.id == id } }
                .getOrNull()?.let { open(Screen.Detail(it)) }
        }
    }

    /**
     * Day 17 apps 2 (docs/PLAY-NOW.md "Day 17: apps 2", item 3): the phone's long-press Hide on a Continue watching card
     * (HomeTab.hide: the server first, then the row), with Undo in the bar under Home. A Hide that fails says so.
     */
    fun hideContinue(card: HomeTab.ContinueCard) {
        viewModelScope.launch {
            hideNote = try {
                HomeTab.hide(card, { home }, { home = it }, { api.dismissContinue(it) }).let { HomeTab.HideNote(HomeTab.hiddenWords(it), it) }
            } catch (e: ApiException) {
                HomeTab.HideNote(HomeTab.hideFailed(e.message))
            }
        }
    }

    fun undoHide(hidden: HomeTab.Hidden) {
        hideNote = null
        viewModelScope.launch {
            try {
                HomeTab.undo(hidden, { home }, { home = it }, { api.restoreContinue(it) })
            } catch (e: ApiException) {
                hideNote = HomeTab.HideNote("Couldn't bring “${hidden.name}” back" + (e.message?.let { ": $it" } ?: "."))
            }
        }
    }

    /** The bar's time is up, or it was dismissed: only the note it showed goes (a newer Hide's note stays). */
    fun dropHideNote(note: HomeTab.HideNote) {
        if (hideNote === note) hideNote = null
    }

    /** Resume a file by id (TV home screen link): waits for the saved session check first. */
    fun playMediaId(id: Long) {
        viewModelScope.launch {
            while (signedIn == null && whos == null) kotlinx.coroutines.delay(100)
            // Day 22: the launcher's row may be the last person's. A TV that asks who's watching plays nothing.
            if (tv && (whos != null || whoDue())) {
                if (whos == null && !askWho()) graph.who.chose(current(), now()) // review A1: nobody to offer is use
                return@launch
            }
            if (signedIn != true) return@launch
            val media = runCatching { api.media(id) }.getOrNull() ?: return@launch
            val d = runCatching { api.display(id) }.getOrNull()
            play(PlayRequest(
                media = media, title = d?.title?.takeIf { it.isNotBlank() } ?: media.title, subtitle = episodeText(d?.subtitle), // day 14: "S1 E3"
                artwork = d?.backdrop ?: d?.poster, seriesId = d?.titleId?.takeIf { d.kind == "series" },
                season = d?.season, episode = d?.episode,
                known = CardPoint.of(id, home.continueWatching), // D14-1: Home's card for it, with its time
            ))
        }
    }

    fun playContinue(item: ContinueItem) {
        val d = item.display
        play(PlayRequest(
            media = item.media,
            title = d?.title?.takeIf { it.isNotBlank() } ?: item.media.title,
            subtitle = episodeText(d?.subtitle), // day 14: the title page's "S1 E3", not the server's "S1 · E3"
            artwork = d?.backdrop ?: d?.poster,
            seriesId = d?.titleId?.takeIf { d.kind == "series" },
            season = d?.season,
            episode = d?.episode,
            // D11-2: the card's point ("15:28 left"), for when the player can't ask the server's (StartPoint). D14-1: with
            // its time, so it beats an older answer (OpeningPoint), a prefetch included.
            known = CardPoint.of(item),
        ))
    }

    /**
     * D14-2: Continue watching asked again for a title page (a title still downloading takes its Play from it:
     * TitleMain.continuingPart), after the player's closing save ([closing], up to 8 s) and any unsent points.
     */
    fun refreshContinue() {
        val saving = closing
        viewModelScope.launch {
            ContinueRefresh.after(
                saving,
                unsent = { graph.unsent.all(graph.settings.username.lowercase()).isNotEmpty() },
                flush = { graph.playback.sendUnsent() },
                fetch = { runCatching { api.continueWatching() }.getOrNull() },
                show = { home = home.copy(continueWatching = it) },
            )
        }
    }
}

/** D14-1: the point a Continue watching card shows, with its time (`played_at`), as the player's [PlayRequest.known]. */
object CardPoint {
    fun of(item: ContinueItem): Position = Position(item.position, item.duration, item.playedAt)

    /** The TV launcher's row (a media id only): Home's card for that file, when Home has one. */
    fun of(id: Long, continuing: List<ContinueItem>): Position? = continuing.firstOrNull { it.media.id == id }?.let(::of)
}

/**
 * Day 14 (D14-2, docs/PLAY-NOW.md "Day 14: Android fixes (device QA)"): the title page of a title still downloading took
 * its Resume ("Resume · 0:35 left") from Home's last Continue watching list, never asked again, so the label stayed
 * after the point had moved (or finished). The page now asks again when it opens and when the player closes over it,
 * once the closing save is in.
 */
object ContinueRefresh {
    suspend fun after(
        saving: Job?,
        unsent: () -> Boolean,
        flush: suspend () -> Unit,
        fetch: suspend () -> List<ContinueItem>?,
        show: (List<ContinueItem>) -> Unit,
    ) {
        withTimeoutOrNull(8_000) { saving?.join() }
        if (unsent()) runCatching { flush() }
        fetch()?.let(show) // a failed ask leaves the list as it was
    }
}
