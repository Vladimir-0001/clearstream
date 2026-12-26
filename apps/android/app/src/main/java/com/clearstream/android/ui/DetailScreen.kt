package com.clearstream.android.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.filled.Warning
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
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
import coil.compose.AsyncImage
import androidx.compose.ui.layout.ContentScale
import com.clearstream.android.api.ContinueItem
import com.clearstream.android.api.Display
import com.clearstream.android.api.Health
import com.clearstream.android.api.InventoryEpisode
import com.clearstream.android.api.LibraryFile
import com.clearstream.android.api.LibraryItem
import com.clearstream.android.api.NextStatus
import com.clearstream.android.api.Position
import com.clearstream.android.api.SeriesEpisodes
import com.clearstream.android.api.UpNext
import com.clearstream.android.api.Downloading
import com.clearstream.android.player.EventEdge
import com.clearstream.android.player.PlayRequest
import com.clearstream.android.player.clock
import com.clearstream.android.player.resumePoint
import kotlinx.coroutines.async
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull

@OptIn(ExperimentalLayoutApi::class)
@Composable
fun DetailScreen(model: AppModel, item: LibraryItem) {
    val tv = LocalTv.current
    val scope = rememberCoroutineScope()
    val title = item.title
    var inventory by remember(item.key) { mutableStateOf<SeriesEpisodes?>(null) }
    var afterLast by remember(item.key) { mutableStateOf<Display?>(null) } // D14-9: TitleMain.askAbout's /display
    // Day 15 review: that /display is on its way (TitleMain.held). D16-7 (day 16): from the first frame, while the episode
    // list the main button waits for is on its way too (TitleMain.waitsForList); set again with the list.
    var checking by remember(item.key) { mutableStateOf(TitleMain.waitsForList(item, model.home.continueWatching)) }
    val health = remember(item.key) { mutableStateMapOf<Long, Health>() }
    var season by remember(item.key) { mutableStateOf<Int?>(null) }
    val primary = remember { FocusRequester() }
    val saved = title != null && title.id in model.home.myListIds
    val files = item.files.associateBy { it.media.id }

    LaunchedEffect(item.key) {
        runCatching { primary.requestFocus() }
        // D14-2: a title still downloading takes its Resume from Continue watching: asked again on opening the page and
        // on coming back to it from the player (after the closing save), not Home's last list.
        if (TitleMain.downloading(item)) model.refreshContinue()
        // Ask the NAS to read the start of the file into memory before Play (app/warmup.py). D14-10 (day 15): the file
        // the main button plays (TitleMain.warmId), not the largest one. A film or a point to resume needs no episode
        // list, so it goes at once; a show's goes once the list (and the server's word on the next episode) is in.
        // D13-2: a title still downloading, the part Continue watching plays.
        suspend fun warm(main: TitleMain.Main?) {
            TitleMain.warmId(main)?.let {
                model.graph.playback.prefetch(it)
                model.api.warm(it)
            }
        }
        val early = TitleMain.warmsBeforeList(item, model.home.continueWatching)
        if (early) warm(TitleMain.pick(item, null, model.home.continueWatching))
        var list: SeriesEpisodes? = null
        if (item.kind == "series" && title != null) list = runCatching { model.api.seriesEpisodes(title.id) }.getOrNull()
        // Day 15 (D14-9): the server's word (/display's next_status) on the episode the viewer is up to, when the page's
        // list says it can't play: ready, on its way (how far) or missing (then the next one on the NAS plays).
        // Day 15 review (next episode, item 2): the button says "Checking…" and does nothing until that word comes (at
        // most ASK_WAIT_MS, then the list's answer), set with the list in one go so no frame draws the list's answer.
        val ask = TitleMain.askAbout(item, list)
        checking = ask != null
        inventory = list
        if (ask != null) TitleMain.hear(ask, { model.api.display(it) }, said = { afterLast = it }, settled = {
            checking = false
            if (!early) launch { warm(TitleMain.pick(item, list, model.home.continueWatching, afterLast)) }
        }) else if (!early) warm(TitleMain.pick(item, list, model.home.continueWatching, afterLast))
        for (f in item.files.take(30)) runCatching { health[f.media.id] = model.api.health(f.media.id) }
    }

    fun playFile(file: LibraryFile, startAt: Double? = null, episode: InventoryEpisode? = null) {
        model.play(PlayRequest(
            media = file.media,
            title = title?.title ?: item.name,
            subtitle = episode?.let { "S${it.season} E${it.episode}" + if (it.title.isNotBlank()) " · ${it.title}" else "" }
                ?: file.season?.let { s -> "S$s" + (file.episodes.firstOrNull()?.let { " E$it" } ?: "") },
            artwork = title?.backdrop ?: title?.poster,
            seriesId = if (item.kind == "series") title?.id else null,
            season = episode?.season ?: file.season,
            episode = episode?.episode ?: file.episodes.firstOrNull(),
            startAt = startAt,
            // D11-2: the page's point for this file, for when the player can't ask the server's (StartPoint).
            known = Position(file.position, file.duration, file.playedAt).takeIf { file.duration > 0 },
            onItsWay = TitleMain.onItsWay(item, inventory, file, episode), // D12-17: for the end card
        ))
    }

    fun playEpisode(ep: InventoryEpisode) {
        val id = ep.mediaIds.firstOrNull() ?: return
        val file = files[id]
        if (file != null) playFile(file, episode = ep)
        else scope.launch {
            val media = runCatching { model.api.media(id) }.getOrNull() ?: return@launch
            playFile(LibraryFile(media, ep.season, listOf(ep.episode)), episode = ep)
        }
    }

    // The main button: resume where you were, else the first ready episode, else the (largest) film file (TitleMain).
    val resume = item.resume
    val main = TitleMain.pick(item, inventory, model.home.continueWatching, afterLast) // D13-2: a part already playing, too
    val shown = TitleMain.held(main, checking) // day 15 review: "Checking…" while the server's word is on its way
    val mainLabel = shown?.label
    val mainAction: () -> Unit = {
        when {
            main?.file != null -> playFile(main.file, startAt = null, episode = main.episode)
            main?.episode != null -> playEpisode(main.episode)
        }
    }

    val seasons = inventory?.episodes?.map { it.season }?.filter { it > 0 }?.distinct()?.sorted().orEmpty()
    val shownSeason = TitleSeason.opening(season, main, resume, seasons) // D15-6 (day 16): the main button's season
    val problems = health.values.flatMap { h -> h.issues.filter { it.severity == "bad" || it.severity == "warning" } }

    LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(bottom = 40.dp)) {
        item {
            Box(Modifier.fillMaxWidth().aspectRatio(if (tv) 2.6f else 16f / 9f)) {
                Artwork(title?.backdrop ?: item.image(model), item.name, Modifier.fillMaxSize(), alternate = item.image(model))
                Box(Modifier.fillMaxSize().background(Brush.verticalGradient(listOf(Color.Transparent, Brand.Ink))))
                Column(Modifier.align(Alignment.BottomStart).padding(horizontal = if (tv) 48.dp else 16.dp)) {
                    Text(title?.title ?: item.name, color = Brand.Text, fontSize = if (tv) 40.sp else 28.sp,
                        fontWeight = FontWeight.Bold, maxLines = 2, overflow = TextOverflow.Ellipsis)
                    val meta = listOfNotNull(
                        (title?.year ?: item.year).takeIf { it.isNotBlank() },
                        title?.runtime?.takeIf { it.isNotBlank() },
                        title?.rating?.takeIf { it.isNotBlank() }?.let { "★ $it" },
                        title?.genres?.take(3)?.joinToString(", ")?.takeIf { it.isNotBlank() },
                        item.summary?.takeIf { item.kind == "series" && it.total > 0 }?.let { "${it.ready} of ${it.total} episodes" },
                    ).joinToString("  ·  ")
                    if (meta.isNotBlank()) Text(meta, color = Brand.Muted, fontSize = if (tv) 17.sp else 14.sp)
                }
            }
        }
        item {
            Column(Modifier.padding(horizontal = if (tv) 48.dp else 16.dp, vertical = 12.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                FlowRow(horizontalArrangement = Arrangement.spacedBy(12.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    if (mainLabel != null) CsButton(mainLabel, mainAction, icon = Icons.Filled.PlayArrow, primary = true,
                        modifier = Modifier.focusRequester(primary), enabled = !checking && main?.waits != true) // D15-7: names it, plays nothing
                    // D11-14: whenever the main button resumes, a hidden point included.
                    if (main?.resumes == true && main.file != null) CsButton("From the beginning", { playFile(main.file, startAt = 0.0, episode = main.episode) })
                    // Day 18 (item 2): beside "S2 E5 airs …" (which plays nothing), the deliberate way back to the start.
                    main?.start?.takeIf { !checking }?.let { s ->
                        CsButton(s.label, {
                            when {
                                s.file != null -> playFile(s.file, startAt = if (s.resumes) null else 0.0, episode = s.episode)
                                else -> playEpisode(s.episode)
                            }
                        })
                    }
                    // D9-9: with nothing to play yet (still downloading), the first focus goes to My List.
                    if (title != null) CsButton(if (saved) "In My List" else "My List", { model.toggleMyList(title) },
                        icon = if (saved) Icons.Filled.Check else Icons.Filled.Add,
                        modifier = if (mainLabel == null) Modifier.focusRequester(primary) else Modifier)
                }
                if (main?.resumes == true && main.file != null) ProgressLine((main.file.position / main.file.duration).toFloat(), Modifier.widthIn(max = 420.dp))
                // Day 14 review (P3): why the button starts over: the episode the viewer is up to can't play yet.
                shown?.next?.let { Text(it, color = Brand.Muted, fontSize = if (tv) 17.sp else 14.sp) }
                // Day 12 (D11-11): a title still downloading (the library lists it with no file yet) said nothing at all.
                if (TitleMain.downloading(item)) DownloadingNote(TitleMain.downloadingWords(playable = main != null))
                if (!title?.description.isNullOrBlank()) {
                    Text(title!!.description.plain(), color = Brand.Text, fontSize = if (tv) 17.sp else 15.sp,
                        modifier = Modifier.widthIn(max = 900.dp), maxLines = if (tv) 4 else 8, overflow = TextOverflow.Ellipsis)
                }
                if (!title?.cast.isNullOrEmpty()) Text("With " + title!!.cast.take(4).joinToString(", ").plain(), color = Brand.Muted, fontSize = 14.sp)
                if (problems.isNotEmpty()) HealthNote(problems.map { it.message }.distinct())
            }
        }
        if (item.kind != "series" && item.files.size > 1) {
            item {
                Text("Versions", style = RowTitle, modifier = Modifier.padding(start = if (tv) 48.dp else 16.dp, top = 8.dp))
            }
            items(item.files.sortedByDescending { it.media.size }, key = { "v" + it.media.id }) { f ->
                FileRow(f.media.relPath.substringAfterLast('/'), "%.1f GB".format(f.media.size / 1e9), health[f.media.id]) { playFile(f) }
            }
        }
        if (seasons.isNotEmpty()) {
            item {
                LazyRow(contentPadding = PaddingValues(horizontal = if (tv) 48.dp else 16.dp, vertical = 10.dp),
                    horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    items(seasons) { s ->
                        val selected = s == shownSeason
                        Focusable(onClick = { season = s }, shape = androidx.compose.foundation.shape.RoundedCornerShape(20.dp)) {
                            Text("Season $s", color = if (selected) Brand.Ink else Brand.Text, fontWeight = FontWeight.SemiBold,
                                modifier = Modifier.background(if (selected) Brand.Gradient else Brush.linearGradient(listOf(Brand.Raised, Brand.Raised)))
                                    .padding(horizontal = 16.dp, vertical = 8.dp))
                        }
                    }
                }
            }
            items(inventory!!.episodes.filter { it.season == shownSeason }, key = { "e${it.season}-${it.episode}" }) { ep ->
                val file = ep.mediaIds.firstNotNullOfOrNull { files[it] }
                EpisodeRow(ep, file, health[ep.mediaIds.firstOrNull() ?: -1]) { playEpisode(ep) }
            }
        } else if (item.kind == "series") {
            // No catalog match: list the files as they are.
            items(item.files.sortedWith(compareBy({ it.season ?: 0 }, { it.episodes.firstOrNull() ?: 0 }, { it.media.relPath })),
                key = { "f" + it.media.id }) { f ->
                FileRow(f.media.relPath.substringAfterLast('/'), null, health[f.media.id], f) { playFile(f) }
            }
            // Day 13 (D12-17): and the files still on their way, which the library leaves out of the list.
            val more = TitleMain.moreDownloading(item, inventory)
            if (more > 0) item {
                Box(Modifier.padding(horizontal = if (tv) 48.dp else 16.dp, vertical = 8.dp)) { DownloadingNote(TitleMain.moreWords(more)) }
            }
        }
    }
}

/**
 * Day 11 Android resume point (D11-14, docs/PLAY-NOW.md "Day 11: Android resume point"): the title page's main button.
 * A title removed from Continue watching has no `resume` in the library (hidden), so the button said "Play", but Play
 * asked the server's point and resumed at it (397.00). The button still plays the same file: Continue watching's
 * resume, else the first ready episode, else (D13-16) the next episode of a show the catalog doesn't know
 * ([nextEpisode]), else the largest film file. It says "Resume … · N left" whenever the player
 * will resume that file from the page's point ([resumePoint]: past 5 s, short of the last 5 %), a hidden point or a
 * peek included, and "Play" otherwise. Continue watching itself keeps the server's rules (hidden until the point
 * moves more than 30 s; `continuing_at`).
 */
object TitleMain {
    /**
     * Day 12 (D11-11): a library title whose files are all still downloading. The library lists it with no files (the
     * web app's and the TV app's "downloading"), so the page had no Play and no words: it opened empty. It now says
     * what the TV app says. A title with a file to play (a series with some episodes ready) is not this.
     */
    fun downloading(item: LibraryItem): Boolean = item.files.isEmpty()

    /**
     * Day 13 (D13-2, docs/PLAY-NOW.md "Day 13: Android fixes (device QA)"): the words were "It plays here once it has
     * finished.", while the same film played at once from Continue watching (the NAS plays what has downloaded). The
     * page now offers that Play ([pick]'s `continuing`), and the words say what this page does: with a part to play,
     * that it plays what has downloaded so far; without one, that Play comes here once the download has finished.
     */
    fun downloadingWords(playable: Boolean): String =
        if (playable) "Still downloading to your library. You can watch what has downloaded so far."
        else "Downloading to your library now. Play shows here once it has finished."

    /**
     * D13-2: Continue watching's card for [item], a title still downloading (no file listed yet): the file it plays.
     * Matched by the catalog's title ([ContinueItem.display]'s `title_id`), or, for a title the catalog doesn't know,
     * by the library's key, which names the title's first file (`movie:11`). Null: none, so no Play.
     */
    fun continuingPart(item: LibraryItem, continuing: List<ContinueItem>): ContinueItem? {
        if (!downloading(item)) return null
        val titleId = item.title?.id
        return continuing.firstOrNull { c ->
            if (titleId != null) c.display?.titleId == titleId else item.key == "${item.kind}:${c.media.id}"
        }
    }

    /**
     * Day 13 (D12-17, docs/PLAY-NOW.md "Day 13: apps" item 4): a show the catalog doesn't know, with an episode still
     * downloading. The library leaves a file that hasn't finished out of `files` but counts it in `file_count`, so the
     * page listed only E1 and said nothing of E2. How many of the show's files are still on their way: 0 for a film,
     * for a title with nothing to play yet ([downloading] says so), and for a show the catalog knows (its episode list
     * already marks each one "Downloading").
     */
    fun moreDownloading(item: LibraryItem, inventory: SeriesEpisodes?): Int =
        if (item.kind != "series" || item.files.isEmpty() || !inventory?.episodes.isNullOrEmpty()) 0
        else maxOf(0, item.fileCount - item.files.size)

    fun moreWords(count: Int): String =
        (if (count == 1) "1 more file of this show is" else "$count more files of this show are") +
            " still downloading to your library. ${if (count == 1) "It plays" else "They play"} here once finished."

    /**
     * D12-17: the end card's words for [file] (the episode [episode] of the catalog's list, when known): the episode
     * after it is still downloading. With the catalog's list, the next regular episode by number, when its status is
     * "downloading" ("S1 E2 is still downloading…"); a ready one is the end card's Next Episode, a missing one says
     * nothing. Without it, [moreDownloading] files when [file] is the last of the files listed: which episode those
     * are isn't known, so the words name files. Null: nothing to say.
     */
    fun onItsWay(item: LibraryItem, inventory: SeriesEpisodes?, file: LibraryFile?, episode: InventoryEpisode?): String? {
        if (item.kind != "series") return null
        val episodes = inventory?.episodes.orEmpty()
        if (episodes.isNotEmpty()) {
            val season = episode?.season ?: file?.season ?: return null
            val number = episode?.episode ?: file?.episodes?.maxOrNull() ?: return null
            val next = episodes.filter { it.season > 0 && it.episode > 0 && (it.season > season || (it.season == season && it.episode > number)) }
                .minWithOrNull(compareBy({ it.season }, { it.episode })) ?: return null
            return if (next.status == "downloading") "S${next.season} E${next.episode} is still downloading to your library. It plays here once finished." else null
        }
        val more = moreDownloading(item, inventory)
        if (more == 0 || file == null) return null
        val last = item.files.maxWithOrNull(compareBy({ it.season ?: 0 }, { it.episodes.maxOrNull() ?: 0 })) ?: return null
        return if (last.media.id == file.media.id) moreWords(more) else null
    }

    /**
     * [file]: what the button plays, or null when only its [episode] is known (asked for when pressed). [next]: words
     * under the button when the episode that comes next can't play yet ([waitingWords]). [waits]: Day 16 (D15-7), the
     * button names [episode], which can't play yet, and plays nothing (the page disables it).
     */
    data class Main(val label: String, val file: LibraryFile?, val episode: InventoryEpisode?, val resumes: Boolean, val next: String? = null,
                    val waits: Boolean = false, val start: Start? = null)

    /**
     * Day 18 (docs/PLAY-NOW.md "Day 18: apps", item 2): the button beside a main button that says when the next episode
     * airs ([Main.start]): the first ready episode (day 14's Start over), [file] null when only its [episode] is known
     * (asked for when pressed). [resumes]: it is part-watched, so the button says "Resume S1 E1" and resumes it.
     */
    data class Start(val file: LibraryFile?, val episode: InventoryEpisode, val resumes: Boolean) {
        val label: String get() = if (resumes) "Resume S${episode.season} E${episode.episode}" else "Start over"
    }

    /** Day 18 (item 2): an episode's air day for the main button ([label]) and the words under it ([said]). */
    data class Airs(val label: String, val said: String)

    private val MONTHS = listOf("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")

    /**
     * Day 18 (item 2): when S[season] E[episode] airs, in the web's words (app.js renderPrimary with fmtDay): "S2 E5 airs
     * today / tomorrow / in 3 days / Mar 4, 2099", or "S2 E5 hasn't aired yet" with no date (or one already gone by: the
     * server still says it hasn't aired). [released]: the catalog's or the server's date ("2099-03-04", a time after it
     * ignored). [today]: this device's day ([deviceDay]), as days since 1970-01-01.
     */
    fun airs(season: Int, episode: Int, released: String, today: Long = deviceDay()): Airs {
        val name = "S$season E$episode"
        val m = Regex("""^(\d{4})-(\d{2})-(\d{2})""").find(released)
        val day = m?.destructured?.let { (y, mo, d) ->
            val diff = epochDay(y.toInt(), mo.toInt(), d.toInt()) - today
            when {
                diff == 0L -> "today"
                diff == 1L -> "tomorrow"
                diff in 2..6 -> "in $diff days"
                diff >= 7 && mo.toInt() in 1..12 -> "on ${MONTHS[mo.toInt() - 1]} ${d.toInt()}, $y"
                else -> null
            }
        }
        return Airs(if (day != null) "$name airs ${day.removePrefix("on ")}" else "$name hasn't aired yet",
            "$name hasn't aired yet" + (day?.let { ": it airs $it" } ?: "") + ".")
    }

    /** Days since 1970-01-01 of a calendar date (no java.time below API 26; the civil-from-days rule). */
    fun epochDay(year: Int, month: Int, day: Int): Long {
        val y = if (month <= 2) year - 1 else year
        val era = (if (y >= 0) y else y - 399) / 400
        val yoe = y - era * 400
        val doy = (153 * (if (month > 2) month - 3 else month + 9) + 2) / 5 + day - 1
        return era * 146_097L + (yoe * 365 + yoe / 4 - yoe / 100 + doy) - 719_468
    }

    /** This device's date today, as [epochDay]. */
    fun deviceDay(): Long = java.util.Calendar.getInstance().let {
        epochDay(it.get(java.util.Calendar.YEAR), it.get(java.util.Calendar.MONTH) + 1, it.get(java.util.Calendar.DAY_OF_MONTH))
    }

    /**
     * Day 14 review (P3, docs/PLAY-NOW.md "Day 14 review fixes: Android"): the words for [ep], the episode the viewer is
     * up to, when it can't play yet: still downloading, not aired, or not on the NAS (the episode list's own states).
     */
    fun waitingWords(ep: InventoryEpisode): String = waitingWords(ep, ep.status)

    /**
     * Day 15 (D14-9, docs/PLAY-NOW.md "Day 15: apps"): [waitingWords] in the [state] the server said (`next_status`),
     * with how far a download is ([progress] 0-1), and [instead], the next one on the NAS the button plays for a
     * missing one ("S1 E4 isn't in your library yet, so Play starts S2 E1, the next one you have.").
     */
    fun waitingWords(ep: InventoryEpisode, state: String, progress: Double? = null, instead: InventoryEpisode? = null,
                     playable: Boolean = false, noVpn: String? = null): String {
        val name = "S${ep.season} E${ep.episode}"
        val pct = progress?.takeIf { it > 0 && it < 1 }?.let { " (${(it * 100).toInt()} %)" }.orEmpty()
        return when (state) {
            // Day 16 (D15-7): [playable], the server gave a file this account may play now: Play plays what has arrived.
            "downloading" -> if (playable) "$name is still downloading to your library$pct. You can watch what has downloaded so far."
                else "$name is still downloading to your library$pct. It plays here once finished."
            "upcoming" -> "$name hasn't aired yet" + (ep.released.takeIf { it.isNotBlank() }?.let { " (${it.take(10)})" } ?: "") + "."
            else -> if (instead != null) "$name isn't in your library yet, so Play starts S${instead.season} E${instead.episode}, the next one you have."
                // D15-7 (day 16): how to get it, as the TV page says (this app can be the phone, so: the web app's Get & play).
                else "$name isn't in your library yet. " + (noVpn ?: "Get it with Get & play in Static on the web.")
        }
    }

    /**
     * Day 15 (D14-9): the media id whose `/display` speaks for the episode the button is up to ([catalogTarget]): the
     * episode watched to its end that it comes after, asked only when the page's own list says it can't play. Its
     * `next_status` (the server's day-14 rule) then decides [pick]: ready, downloading (how far) or missing. Null: nothing
     * to ask (no catalog list, a part-watched episode resumes, or the target is ready).
     */
    fun askAbout(item: LibraryItem, inventory: SeriesEpisodes?): Long? {
        val (target, from) = inventory?.let { targetFrom(item, it) } ?: return null
        // Day 17 apps 2: the library's resume already carries the server's word on that episode (`up_next`): no /display,
        // and no "Checking…" on the way to "Play S2 E4".
        if (item.resume?.upNext?.let { u -> target != null && u.season == target.season && u.episode == target.episode } == true) return null
        return from?.media?.id?.takeIf { target != null && !playable(target) }
    }

    /**
     * Day 15 review (next episode, item 2; docs/PLAY-NOW.md "Day 15 review fixes: next episode"): the page drew the main
     * button from its episode list (up to a minute old) before [askAbout]'s answer, and TV focus lands on it at once:
     * the list said S1 E4 "downloading", the server "ready", and a quick press ran "Start over S1 E1". While that answer
     * is on its way ([checking]) the button says so and does nothing (the page disables it), as the TV web app waits
     * (`ready = false`); its words under it wait too.
     */
    const val CHECKING = "Checking…"
    const val ASK_WAIT_MS = 3000L

    fun held(main: Main?, checking: Boolean): Main? = if (checking && main != null) main.copy(label = CHECKING, next = null) else main

    /**
     * Day 15 review (item 2): asks [ask] for [id]'s `/display`. An answer within [ASK_WAIT_MS] is [said] first, then
     * the wait is [settled] (the button's press comes back, already with the answer). None by then (a busy NAS; the
     * client's own read timeout is 90 s): [settled] on the list's answer, and a later answer is still [said] when it
     * comes, since it is the truer word. A failed ask is said as null (the list's answer stands).
     */
    suspend fun hear(id: Long, ask: suspend (Long) -> Display?, said: (Display?) -> Unit, settled: () -> Unit) = coroutineScope {
        val answer = async { runCatching { ask(id) }.getOrNull() }
        val inTime = withTimeoutOrNull(ASK_WAIT_MS) { answer.await() }
        if (inTime != null) said(inTime)
        settled()
        if (inTime == null) said(answer.await())
    }

    /**
     * D14-10 (docs/PLAY-NOW.md "Day 15: apps"): the file the page warms and prefetches, the main button's: [Main.file],
     * else its episode's file (asked for when pressed). The page warmed the library's resume, else the largest file,
     * which for a show is rarely the episode the button plays.
     */
    fun warmId(main: Main?): Long? = main?.file?.media?.id ?: main?.episode?.mediaIds?.firstOrNull()

    /** D14-10: [pick] needs no episode list for this title (a film, or a point to resume): warm before the list comes. */
    fun warmsBeforeList(item: LibraryItem, continuing: List<ContinueItem>): Boolean =
        item.kind != "series" || item.resume != null || continuingPart(item, continuing) != null

    /**
     * Day 16 (D16-7, docs/PLAY-NOW.md "Day 16: Android player"): the main button waits for the page's episode list, as
     * it waits for the server's word ([held]). Device QA on the TV: for about 0.25 s before the list came, the button
     * said the library's answer ("Play S1 E1"), enabled and focused, and a quick OK played it. A show the catalog
     * knows (the page asks for its list) whose button the list decides: not a film, not a point to resume (its Resume
     * needs no list: [warmsBeforeList]), so the hand-off's Resume stays one press.
     */
    fun waitsForList(item: LibraryItem, continuing: List<ContinueItem>): Boolean =
        item.title != null && !warmsBeforeList(item, continuing)

    /**
     * [after]: Day 15 (D14-9), the server's `/display` for [askAbout]'s file. Its `next_status` speaks for the episode the
     * viewer is up to (when it names the same episode); without it the page's list does, by the same rule:
     * - ready: play it (the server's file when the page's list, a minute old, has none yet);
     * - downloading: "Start over" the first ready one, and say it's on its way (how far, when the server said);
     * - missing (or no air date): say it isn't in the library and play the next one that is (the first ready episode
     *   after it, else the server's `next`), as the server's `next` does; nothing after it: "Start over";
     * - not aired: "Start over", and say when it airs.
     */
    fun pick(item: LibraryItem, inventory: SeriesEpisodes?, continuing: List<ContinueItem> = emptyList(), after: Display? = null,
             today: Long = deviceDay()): Main? {
        // D13-2: a title still downloading has no file listed, but Continue watching may already play a part of it.
        val resume = item.resume ?: continuingPart(item, continuing)?.let { c ->
            LibraryFile(c.media, c.display?.season, listOfNotNull(c.display?.episode), c.position, c.duration)
        }
        // Day 14: the catalog's next unwatched episode (catalogNext); the first ready one when it has none to offer.
        // Day 14 review (P3): only then. With the episode the viewer is up to still on its way (downloading, not aired,
        // not on the NAS), the first ready one is "Start over", and the words under the button say why: it said
        // "Play S1 E1" after S1 E1-E3 were watched, which read as the next one to watch.
        val target = inventory?.let { catalogTarget(item, it) }
        // Day 15 (D14-9): the server's word on that episode, else the page's list's.
        val said = after?.nextStatus?.takeIf { s -> target != null && s.season == target.season && s.episode == target.episode }
        val state = said?.state ?: target?.status.orEmpty()
        val ready = target?.let { t ->
            when {
                said == null -> t
                said.state == "ready" -> said.mediaId?.let { t.copy(status = "ready", mediaIds = listOf(it)) } ?: t.copy(status = "ready")
                else -> t.copy(status = said.state)
            }
        }?.takeIf { playable(it) }
        // Day 16 (D15-7, docs/PLAY-NOW.md "Day 16: apps"): on its way, with a file this account may play now (the server's
        // `media_id`; the page's list never has one for a download): Play plays what has arrived, as the web's Up next
        // and the TV page do. It said "Start over S1 E1".
        val streams = target?.takeIf { ready == null && said?.state == "downloading" }
            ?.let { t -> said?.mediaId?.let { t.copy(status = "downloading", mediaIds = listOf(it)) } }
        val waiting = target?.takeIf { ready == null && streams == null }
        val instead = if (waiting != null && (state == "missing" || state == "unknown")) laterReady(inventory, waiting, after) else null
        // D15-7: nothing of it to play (another account's download, or none indexed yet; or missing with nothing after
        // it on the NAS): the button names it and plays nothing, as the TV page's "Next: S1 E4 · downloading · 40 %".
        // "Start over S1 E1" read as the way on. Not aired yet keeps day 14's "Start over" and its date.
        if (resume == null && waiting != null && instead == null && state != "upcoming") {
            val pct = said?.progress?.takeIf { it > 0 && it < 1 }?.let { " · ${(it * 100).toInt()} %" }.orEmpty()
            val how = if (state == "downloading") "downloading$pct" else "not downloaded"
            return Main("Next: S${waiting.season} E${waiting.episode} · $how", null, waiting, false,
                next = waitingWords(waiting, state, said?.progress, null, noVpn = said?.noVpn), waits = true)
        }
        // Day 18 (docs/PLAY-NOW.md "Day 18: apps", item 2; the web's U17-10): the episode after the one watched to the end
        // hasn't aired. The big button said "Start over S1 E1" (day 14), so one stray OK restarted the show. It now says
        // when the next one airs and plays nothing (the page disables it, as D15-7's); [Main.start], beside it, is the
        // deliberate way back: day 14's first ready episode, "Resume S1 E1" when it is part-watched.
        if (resume == null && waiting != null && state == "upcoming") {
            val words = airs(waiting.season, waiting.episode, said?.released?.takeIf { it.isNotBlank() } ?: waiting.released, today)
            val start = inventory?.episodes?.firstOrNull { it.season > 0 && playable(it) }?.let { ep ->
                val file = item.files.firstOrNull { it.media.id == ep.mediaIds.first() }
                Start(file, ep, resumes = file != null && resumesAt(file, downloading = false) > 0)
            }
            val how = start?.let { s ->
                if (s.resumes) "Resume plays S${s.episode.season} E${s.episode.episode} from ${clock(s.file!!.position)}."
                else "Start over plays the show again from S${s.episode.season} E${s.episode.episode}."
            }
            return Main(words.label, null, waiting, false, next = listOfNotNull(words.said, how).joinToString(" "), waits = true, start = start)
        }
        val firstReady = ready ?: streams ?: instead
            ?: inventory?.episodes?.firstOrNull { it.season > 0 && playable(it) }
        // Day 17 apps 2 (docs/PLAY-NOW.md "Day 17: apps 2"): the library's resume is the next episode at 0:00 after a
        // finish (`up_next`, the card Home lists). The page's list never has a media id for a download: by its numbers.
        val upNext = item.resume?.upNext?.takeIf { it.season > 0 && it.episode > 0 }
        val (file, episode) = when {
            resume != null -> resume to (inventory?.episodes?.firstOrNull { resume.media.id in it.mediaIds }
                ?: upNext?.let { u -> inventory?.episodes?.firstOrNull { it.season == u.season && it.episode == u.episode } })
            firstReady != null -> item.files.firstOrNull { it.media.id == firstReady.mediaIds.first() } to firstReady
            else -> (nextEpisode(item) ?: item.files.maxByOrNull { it.media.size } ?: return null) to null
        }
        // Day 17 apps 2: "Play S2 E4" from `up_next` itself, as Home's "Next: S2 E4", before (or without) the list.
        val number = upNext?.let { " S${it.season} E${it.episode}" } ?: episode?.let { " S${it.season} E${it.episode}" }
            ?: file?.season?.let { " S$it E${file.episodes.firstOrNull() ?: ""}" }.orEmpty()
        // D15-2: a part from Continue watching (the title is still downloading) resumes by the player's downloading rule.
        val resumes = file != null && resumesAt(file, downloading = item.resume == null && resume != null) > 0
        // The first ready one, while the next is on its way (D14-9: a missing one with a later one here plays that).
        val over = resume == null && waiting != null && instead == null && episode != null
        val label = if (resumes) "Resume$number · ${clock(file!!.duration - file.position)} left" else if (over) "Start over$number" else "Play$number"
        // Day 17 apps 2: a resume drops the list's words (they speak of what the button doesn't play), but the 0:00 next
        // episode still downloading keeps its own: "S2 E4 is still downloading … You can watch what has downloaded so far."
        return Main(label, file, episode, resumes,
            next = (waiting ?: streams)?.takeIf { resume == null }?.let { waitingWords(it, state, said?.progress, instead, playable = streams != null, noVpn = said?.noVpn) }
                ?: upNextWords(upNext.takeIf { resume != null && !resumes }, episode, said))
    }

    /**
     * Day 17 apps 2 (docs/PLAY-NOW.md "Day 17: apps 2"): the words under the button when it plays [next], the library's
     * 0:00 next episode, while that episode is still downloading: the server's `up_next` state, or a fresher `/display`
     * word on the same episode ([said]; "ready" then says nothing). The resume is a file this account may play now (the
     * server names no one else's download), so Play plays what has arrived. Null: nothing to say.
     */
    fun upNextWords(next: UpNext?, ep: InventoryEpisode?, said: NextStatus? = null): String? {
        if (next == null) return null
        val now = said?.takeIf { it.season == next.season && it.episode == next.episode }
        if ((now?.state ?: next.state) != "downloading") return null
        val named = ep?.takeIf { it.season == next.season && it.episode == next.episode } ?: InventoryEpisode(season = next.season, episode = next.episode)
        return waitingWords(named, "downloading", now?.progress ?: next.progress, playable = true)
    }

    /**
     * Day 15 (D15-2, docs/PLAY-NOW.md "Day 15: Android fixes (device QA)"): where the main button's press starts [file]
     * (0: from the beginning), as the player decides it. Device QA: the edge's pause was saved at 261.2 of 270 s (96.7 %)
     * on a film still downloading; the page said only "Play", by [resumePoint]'s 95 % rule, but Play resumed at 4:12 by
     * the day-14 downloading rule ([EventEdge.resumeAt]). A file still [downloading] now takes that rule here too. The
     * page doesn't know how far the download reaches, so it is taken as short of the end (`playable_seconds` unknown),
     * as it is for any title the page lists as downloading.
     */
    fun resumesAt(file: LibraryFile, downloading: Boolean): Double {
        val at = resumePoint(file.position, file.duration)
        if (!downloading) return at
        return EventEdge.resumeAt(at, Position(file.position, file.duration), Downloading(), asked = null)
    }

    private fun playable(ep: InventoryEpisode) = ep.status == "ready" && ep.mediaIds.isNotEmpty()

    /**
     * D14-9: the next episode on the NAS after [ep] (missing): the first ready one after it in the page's list, else the
     * server's `next` from [after] (the next file on the NAS after the one watched to its end).
     */
    private fun laterReady(inventory: SeriesEpisodes?, ep: InventoryEpisode, after: Display?): InventoryEpisode? {
        val later = { s: Int, e: Int -> s > ep.season || (s == ep.season && e > ep.episode) }
        inventory?.episodes?.filter { it.season > 0 && it.episode > 0 && later(it.season, it.episode) && playable(it) }
            ?.minWithOrNull(compareBy({ it.season }, { it.episode }))?.let { return it }
        val next = after?.next?.takeIf { after.nextSaid && it.mediaId > 0 && later(it.season, it.episode) } ?: return null
        return InventoryEpisode(season = next.season, episode = next.episode, status = "ready", mediaIds = listOf(next.mediaId))
    }

    /**
     * Day 13 blind points (D13-16, docs/PLAY-NOW.md "Day 13: blind points"): the episode a show the catalog doesn't know
     * plays next, by the web's `primaryTarget` rule over the files' own S/E numbers. After E1 was watched to its end the
     * button said "Play S1 E1": it took the largest file, and the episodes were the same size. Where the viewer was last
     * (`played_at`; a peek or a hidden point doesn't count, a special neither): that episode while unfinished, else the
     * one after it, else (the last one finished) the first. Without play times (an older server): the first part-watched
     * episode, else the one after the furthest finished, else the first. Null: not a show, or no numbered files.
     */
    fun nextEpisode(item: LibraryItem): LibraryFile? {
        if (item.kind != "series") return null
        val order = item.files.filter { (it.season ?: 0) > 0 && it.episodes.isNotEmpty() }
            .sortedWith(compareBy({ it.season }, { it.episodes.first() }, { it.media.relPath }))
        val first = order.firstOrNull() ?: return null
        val after = { f: LibraryFile ->
            val season = f.season ?: 0
            val number = f.episodes.maxOf { it }
            order.firstOrNull { (it.season ?: 0) > season || (it.season == season && it.episodes.first() > number) }
        }
        val last = order.filter { it.playedAt > 0 && (finished(it) || partWatched(it)) }.maxByOrNull { it.playedAt }
        if (last != null) return if (finished(last)) after(last) ?: first else last
        order.firstOrNull(::partWatched)?.let { return it }
        val done = order.filter(::finished).maxWithOrNull(compareBy({ it.season }, { it.episodes.maxOf { e -> e } })) ?: return first
        return after(done) ?: first
    }

    private fun finished(f: LibraryFile) = f.duration > 0 && f.position >= f.duration * 0.95
    private fun partWatched(f: LibraryFile) = !f.hidden && TitleRefresh.continuing(f.position, f.duration)

    /**
     * Day 14 (docs/PLAY-NOW.md "Day 14: apps" item 2): [nextEpisode]'s rule for a show the catalog knows. Its button
     * took the first ready episode whatever had been watched: after S1 E1 was watched to its end it said "Play S1 E1"
     * (the day-13 fix covered only shows the catalog doesn't know). The order is the catalog's episodes (specials
     * left out), each one's point from its file on the page (matched by media id); where the viewer was last, as the
     * web's primaryTarget: that episode while unfinished, else the one after it. Without play times: the first
     * part-watched, else the one after the furthest finished. Null when that episode isn't ready to play (not on the
     * NAS yet, still downloading, or the last one finished): the caller then takes the first ready one, the web's
     * "start over".
     */
    fun catalogNext(item: LibraryItem, inventory: SeriesEpisodes): InventoryEpisode? =
        catalogTarget(item, inventory)?.takeIf { playable(it) }

    /**
     * Day 14 review (P3): [catalogNext]'s episode whether it can play yet or not. Null: nothing watched, or the last one
     * finished (the caller's "start over", as the web's primaryTarget).
     */
    fun catalogTarget(item: LibraryItem, inventory: SeriesEpisodes): InventoryEpisode? = targetFrom(item, inventory).first

    /** [catalogTarget], and (D14-9) the file watched to its end that it comes after (null: a part-watched one, or none). */
    private fun targetFrom(item: LibraryItem, inventory: SeriesEpisodes): Pair<InventoryEpisode?, LibraryFile?> {
        if (item.kind != "series") return null to null
        val order = inventory.episodes.filter { it.season > 0 && it.episode > 0 }.sortedWith(compareBy({ it.season }, { it.episode }))
        val watched = order.mapNotNull { ep -> item.files.firstOrNull { it.media.id in ep.mediaIds }?.let { ep to it } }
        val after = { ep: InventoryEpisode -> order.firstOrNull { it.season > ep.season || (it.season == ep.season && it.episode > ep.episode) } }
        val last = watched.filter { (_, f) -> f.playedAt > 0 && (finished(f) || partWatched(f)) }.maxByOrNull { it.second.playedAt }
        val done = when {
            last != null -> last.takeIf { finished(it.second) } ?: return last.first to null
            else -> watched.firstOrNull { partWatched(it.second) }?.let { return it.first to null }
                ?: watched.filter { finished(it.second) }.maxByOrNull { it.first.season * 10_000 + it.first.episode }
        } ?: return null to null
        return after(done.first) to done.second
    }
}

/** Day 12 (D11-11): the TV app's "Downloading" pill and words, for a title with no file listed yet (D13-2: [TitleMain.downloadingWords]). */
@Composable
private fun DownloadingNote(words: String) {
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
        Text("Downloading", color = Brand.Ink, fontSize = 13.sp, fontWeight = FontWeight.SemiBold,
            modifier = Modifier.background(Brand.Aqua, androidx.compose.foundation.shape.RoundedCornerShape(10.dp)).padding(horizontal = 10.dp, vertical = 3.dp))
        Text(words, color = Brand.Muted, fontSize = 15.sp)
    }
}

@Composable
private fun HealthNote(messages: List<String>) {
    Row(Modifier.fillMaxWidth().background(Color(0x33FBBF24)).padding(12.dp), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
        Icon(Icons.Filled.Warning, null, tint = Brand.Warning)
        Column {
            Text("Library health found a problem with this file", color = Brand.Text, fontWeight = FontWeight.SemiBold)
            messages.take(3).forEach { Text(it, color = Brand.Muted, fontSize = 14.sp) }
            Text("Find another copy in the web app (Library health).", color = Brand.Muted, fontSize = 13.sp)
        }
    }
}

@Composable
private fun EpisodeRow(ep: InventoryEpisode, file: LibraryFile?, health: Health?, onPlay: () -> Unit) {
    val tv = LocalTv.current
    val ready = ep.status == "ready"
    Focusable(onClick = { if (ready) onPlay() }, lift = 1.02f,
        modifier = Modifier.fillMaxWidth().padding(horizontal = if (tv) 40.dp else 8.dp, vertical = 4.dp)) {
        Row(Modifier.fillMaxWidth().background(Brand.Surface).padding(12.dp), horizontalArrangement = Arrangement.spacedBy(12.dp),
            verticalAlignment = Alignment.CenterVertically) {
            Text("${ep.episode}", color = Brand.Muted, fontSize = 22.sp, fontWeight = FontWeight.Bold, modifier = Modifier.width(36.dp))
            Column(Modifier.weight(1f)) {
                Text(ep.title.ifBlank { "Episode ${ep.episode}" }, color = if (ready) Brand.Text else Brand.Muted, fontWeight = FontWeight.SemiBold)
                val status = when (ep.status) {
                    "ready" -> null
                    "downloading" -> "Downloading"
                    "upcoming" -> "Not aired yet" + (ep.released.takeIf { it.isNotBlank() }?.let { " · ${it.take(10)}" } ?: "")
                    else -> "Not in your library"
                }
                if (status != null) Text(status, color = Brand.Muted, fontSize = 13.sp)
                if (ep.overview.isNotBlank()) Text(ep.overview.plain(), color = Brand.Muted, fontSize = 13.sp, maxLines = 2, overflow = TextOverflow.Ellipsis)
                if (health != null && health.issues.any { it.severity == "bad" }) Text("⚠ " + health.issues.first().message, color = Brand.Warning, fontSize = 13.sp)
                if (file != null && file.duration > 0 && file.position > 5) {
                    Spacer(Modifier.height(6.dp))
                    ProgressLine((file.position / file.duration).toFloat())
                }
            }
            if (ready) Icon(Icons.Filled.PlayArrow, "Play", tint = Brand.Aqua, modifier = Modifier.size(28.dp))
        }
    }
}

@Composable
private fun FileRow(name: String, detail: String?, health: Health?, file: LibraryFile? = null, onPlay: () -> Unit) {
    val tv = LocalTv.current
    Focusable(onClick = onPlay, lift = 1.02f, modifier = Modifier.fillMaxWidth().padding(horizontal = if (tv) 40.dp else 8.dp, vertical = 4.dp)) {
        Row(Modifier.fillMaxWidth().background(Brand.Surface).padding(12.dp), verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            Column(Modifier.weight(1f)) {
                Text(name, color = Brand.Text, maxLines = 2, overflow = TextOverflow.Ellipsis)
                if (detail != null) Text(detail, color = Brand.Muted, fontSize = 13.sp)
                if (health != null && health.issues.isNotEmpty()) Text("⚠ " + health.issues.first().message, color = Brand.Warning, fontSize = 13.sp)
                if (file != null && file.duration > 0 && file.position > 5) ProgressLine((file.position / file.duration).toFloat())
            }
            Icon(Icons.Filled.PlayArrow, "Play", tint = Brand.Aqua)
        }
    }
}
