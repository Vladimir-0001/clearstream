package com.clearstream.android.ui

import com.clearstream.android.api.ContinueItem
import com.clearstream.android.api.NextUp
import com.clearstream.android.player.clock
import com.clearstream.android.player.episodeText

/**
 * Day 11 Android fixes (D11-3, docs/PLAY-NOW.md "Day 11: Android fixes (device QA)"): Home on the TV.
 * - Going back to Home with its tab kept the rows it had when it was left: only Back from a title page or the player
 *   asked again ([AppModel.back]). The tab now asks too ([go]).
 * - After a refresh where Continue watching appeared for the first time, the list stayed scrolled to Recently added
 *   (the row the remote was on) with the new row above the screen, and the first focus, asked for on a card that
 *   wasn't laid out, went nowhere. The list now scrolls back to the row the first focus is in ([scrollTo]) first.
 */
object HomeTab {
    /**
     * A Continue watching card's caption: "S1 E3 · 20:00 left" (day 14), and day 16 (docs/EPISODES.md "Day 16: the next
     * episode in Continue watching") a show's next episode at 0:00 says the server's "Next: S2 E4 · Title" (and where it
     * is) with no time left: nothing of it was watched. With a point of its own the time left follows.
     */
    fun continueCaption(c: ContinueItem): String {
        val next = c.upNext?.takeIf { it.words.isNotBlank() }
        val left = clock(c.duration - c.position) + " left"
        if (next != null) return (listOf(next.words, next.statusWords) + if (c.position > 0) listOf(left) else emptyList())
            .filter { it.isNotBlank() }.joinToString(" · ")
        val d = c.display
        return listOfNotNull(episodeText(d?.subtitle)?.takeIf { d?.kind == "series" }, left).joinToString(" · ")
    }

    /**
     * Day 17 (docs/PLAY-NOW.md "Day 17: apps", item 1): a card of the Continue watching row. [Playing]: a point from
     * `GET /api/playback` (day 16's 0:00 next episodes included), which plays. [Coming]: a next episode that isn't on the
     * NAS for this account (`GET /api/playback/next-up`), which opens the show's title page and plays nothing.
     * [hideId] is the id a Hide sends (DELETE /api/playback/ID): the file, or for [Coming] the episode watched to the end
     * (`after_media_id`), as the web hides it. Day 17 apps 2: the phone's long-press Hide sends it ([hide]).
     */
    sealed interface ContinueCard {
        val key: Any
        val playedAt: Double
        val hideId: Long

        data class Playing(val item: ContinueItem) : ContinueCard {
            override val key: Any get() = item.media.id
            override val playedAt: Double get() = item.playedAt
            override val hideId: Long get() = item.media.id
        }

        data class Coming(val entry: NextUp) : ContinueCard {
            override val key: Any get() = "next-up:" + entry.title?.id
            override val playedAt: Double get() = entry.playedAt
            override val hideId: Long get() = entry.afterMediaId
        }
    }

    /**
     * The Continue watching row: the server's points in its order (newest first, one per show), with each next-up entry
     * put by when its episode before ended, a show listed once (as the web's `continueCards`). An entry with no catalog
     * title or no finished episode is left out: there is no page to open.
     *
     * Day 18 (docs/PLAY-NOW.md "Day 18: apps", item 4): the newer of a show's point and its next-up entry is its card, as
     * on the web (`continueCards` sorts both by `played_at`, then keeps a show's first). A show's point always won before,
     * so an episode left part-watched long ago hid the next one after a later finish. The sort is stable: equal times keep
     * the server's order, points first.
     */
    fun continueCards(home: HomeData): List<ContinueCard> {
        val shows = mutableSetOf<String>()
        return (home.continueWatching.map<ContinueItem, ContinueCard> { ContinueCard.Playing(it) } +
            home.nextUp.filter { it.title?.id != null && it.afterMediaId > 0 }.map { ContinueCard.Coming(it) })
            .sortedByDescending { it.playedAt }
            .filter { card ->
                val show = when (card) {
                    is ContinueCard.Playing -> card.item.display?.titleId?.takeIf { card.item.display?.kind == "series" }
                    is ContinueCard.Coming -> card.entry.title?.id
                }
                show == null || shows.add(show)
            }
    }

    /**
     * A next-up card's line under its "Next: S2 E4 · Title" (the server's [NextUp.words]): where the episode is (the
     * server's words) and, when there is a way, how it gets here. The phone and the TV don't download (D15-7), so a missing
     * episode says where Get & play is; another account's download says it plays here once finished; an episode not aired
     * yet says only its date.
     */
    fun nextUpNote(u: NextUp): String {
        val how = when (u.state) {
            "missing" -> u.noVpn ?: "Get it with Get & play in Static on the web."
            "downloading" -> "It plays here once it has finished."
            else -> ""
        }
        val said = u.statusWords.trim()
        return when {
            how.isEmpty() -> said
            said.isEmpty() -> how
            else -> "$said. $how"
        }
    }

    /**
     * Day 17 apps 2 (docs/PLAY-NOW.md "Day 17: apps 2", item 3): Hide on a Continue watching card, as the web's ×
     * (`DELETE /api/playback/{hideId}`; Undo `POST /api/playback/{hideId}/restore`). The phone's long press opens a small
     * menu (Hide, and the title page the long press opened before); the TV keeps its long press (no Menu-key pattern in
     * this app). [at]: where the card was in its own list (points, or next-up entries), for Undo.
     */
    data class Hidden(val card: ContinueCard, val name: String, val at: Int)

    /**
     * The bar under Home after a Hide: [words], with Undo when [undo] is set (a Hide that failed has none).
     * Day 19 (docs/PLAY-NOW.md "Day 19: apps", item 2): [at], when it was said (System.currentTimeMillis()): its
     * HIDE_UNDO_MS run from there ([undoLeft]), not from each time Home is drawn again.
     */
    data class HideNote(val words: String, val undo: Hidden? = null, val at: Long = System.currentTimeMillis())

    const val HIDE_UNDO_MS = 6000L // the web's CONTINUE_UNDO_MS
    const val HIDE = "Hide from Continue watching" // the web's menu item
    const val TITLE_PAGE = "Go to title page"

    fun cardName(card: ContinueCard): String = when (card) {
        is ContinueCard.Playing -> card.item.display?.title?.takeIf { it.isNotBlank() } ?: card.item.media.title
        is ContinueCard.Coming -> card.entry.show.ifBlank { card.entry.title?.title.orEmpty() }
    }

    fun hiddenWords(h: Hidden): String = "Hidden “${h.name}” from Continue watching"

    fun hideFailed(why: String?): String = "Couldn't hide it" + (why?.takeIf { it.isNotBlank() }?.let { ": $it" } ?: ".")

    /** [home] without [card] (its point, or its next-up entry), and where it was in that list (-1: not there). */
    fun without(home: HomeData, card: ContinueCard): Pair<HomeData, Int> = when (card) {
        is ContinueCard.Playing -> home.continueWatching.indexOfFirst { it.media.id == card.item.media.id }
            .let { at -> home.copy(continueWatching = home.continueWatching.filterIndexed { i, _ -> i != at }) to at }
        is ContinueCard.Coming -> home.nextUp.indexOfFirst { it.afterMediaId == card.entry.afterMediaId }
            .let { at -> home.copy(nextUp = home.nextUp.filterIndexed { i, _ -> i != at }) to at }
    }

    /**
     * Day 19 (item 2): the bar's time left at [now]. Home drawn again (Back from a title page or the player, the Home
     * tab) shows the bar for what is left, and none once it is up. The bar used to start its 6 s, and take the TV's focus
     * for Undo, every time Home was drawn, however old the Hide.
     */
    fun undoLeft(note: HideNote, now: Long): Long = (note.at + HIDE_UNDO_MS - now).coerceIn(0, HIDE_UNDO_MS)

    /**
     * Day 19 (item 2): a refresh's rows while [note]'s Undo is offered: without the hidden card. A list asked before the
     * Hide reached the server (a refresh already on its way) still has it, and drew it again under "Hidden “Larkspur”".
     */
    fun keepHidden(home: HomeData, note: HideNote?, now: Long): HomeData {
        val h = note?.undo?.takeIf { undoLeft(note, now) > 0 } ?: return home
        return without(home, h.card).first
    }

    /** Undo: [home] with [h]'s card back where it was, unless a refresh has listed it again meanwhile. */
    fun restored(home: HomeData, h: Hidden): HomeData = when (val card = h.card) {
        is ContinueCard.Playing -> if (home.continueWatching.any { it.media.id == card.item.media.id }) home
            else home.copy(continueWatching = home.continueWatching.toMutableList().apply { add(h.at.coerceIn(0, size), card.item) })
        is ContinueCard.Coming -> if (home.nextUp.any { it.afterMediaId == card.entry.afterMediaId }) home
            else home.copy(nextUp = home.nextUp.toMutableList().apply { add(h.at.coerceIn(0, size), card.entry) })
    }

    /**
     * The server first, then the row: the card goes only once the server has hidden it ([send] throws: nothing changes,
     * the UI never says "Hidden" for a card the next refresh would bring back).
     */
    suspend fun hide(card: ContinueCard, home: () -> HomeData, show: (HomeData) -> Unit, send: suspend (Long) -> Unit): Hidden {
        send(card.hideId)
        val (rest, at) = without(home(), card)
        show(rest)
        return Hidden(card, cardName(card), at)
    }

    /** Undo: the server's restore first, then the card comes back where it was. */
    suspend fun undo(h: Hidden, home: () -> HomeData, show: (HomeData) -> Unit, send: suspend (Long) -> Unit) {
        send(h.card.hideId)
        show(restored(home(), h))
    }

    /** The stack after a tab press, and whether Home is asked again (the tab is Home: from another tab or on Home). */
    fun go(to: Screen): Pair<List<Screen>, Boolean> =
        (listOf(Screen.Home) + if (to == Screen.Home) emptyList() else listOf(to)) to (to == Screen.Home)

    /**
     * The Home list's item the first focus is in (HomeScreen's `first`): Continue watching, else My List, else Recently
     * added, after the error line when one shows. Empty rows take no room but keep their place in the list.
     */
    fun firstRow(home: HomeData): Int {
        val error = if (home.error != null) 1 else 0
        return error + when {
            continueCards(home).isNotEmpty() -> 0 // day 17: next-up cards alone make the row
            home.myList.isNotEmpty() -> 1
            else -> 2
        }
    }

    /** Where to scroll before the first focus: that row when the list shows a later item first ([firstVisible]); else null. */
    fun scrollTo(home: HomeData, firstVisible: Int): Int? = firstRow(home).takeIf { it < firstVisible }

    /**
     * Day 15 (D14-8, docs/PLAY-NOW.md "Day 15: apps"): where Home scrolls after its rows change. On the TV, [scrollTo] as
     * before. On the phone [scrollTo] never ran: Back to Home drew the old rows (Continue watching empty, so the list's
     * first item took no room and the list's first visible item was My List), the refresh then filled Continue watching,
     * and the list kept its first visible item, so the new row sat above the screen. Now the phone scrolls up to it too,
     * but only when the row has just appeared ([before] had none) and the list was at its top ([firstVisible] no later
     * than [before]'s first row, [offset] 0): a phone scrolled down by hand stays where it is.
     */
    fun scrollFor(tv: Boolean, before: HomeData?, home: HomeData, firstVisible: Int, offset: Int): Int? = when {
        tv -> scrollTo(home, firstVisible)
        before == null || continueCards(before).isNotEmpty() || continueCards(home).isEmpty() -> null
        offset != 0 || firstVisible > firstRow(before) -> null
        else -> scrollTo(home, firstVisible)
    }

    /**
     * Day 16 (D15-5, docs/PLAY-NOW.md "Day 16: apps"): where a row of cards ([CardRow]) scrolls sideways after its cards
     * change. Device QA: a new Continue watching card came in at the front, but the row kept its first visible card (a
     * keyed LazyRow follows that card's key), so the new card sat off the left edge. Now, when cards came in before the
     * one the row showed first ([before]'s first) and the row was at its start, it goes back to the start (0). The
     * row's own state may not have followed the key yet when this runs: at its start means [offset] 0 and [firstVisible]
     * either 0 (not yet) or that card's new place (followed). A row scrolled sideways by hand stays where it is.
     */
    fun rowScroll(before: List<Any>?, now: List<Any>, firstVisible: Int, offset: Int): Int? {
        val was = before?.firstOrNull() ?: return null
        if (now.isEmpty() || now.first() == was || offset != 0) return null
        val moved = now.indexOf(was).takeIf { it > 0 } ?: return null // gone: the row keeps its place, the new first shows
        return 0.takeIf { firstVisible == 0 || firstVisible == moved }
    }

    /** The Home rows in list order (HomeScreen's items after the error line), with each card's key as CardRow keys it. */
    const val CONTINUE = "Continue watching"
    const val MY_LIST = "My List"
    const val RECENT = "Recently added"
    const val FILMS = "Films"
    const val SERIES = "Series"

    private fun rows(home: HomeData): List<Pair<String, List<Any>>> = listOf(
        CONTINUE to continueCards(home).map { it.key }, MY_LIST to home.myList.map { it.key },
        RECENT to home.recent.map { it.key }, FILMS to home.movies.map { it.key }, SERIES to home.series.map { it.key },
    )

    /** The Home card a press left from (D16b TV focus): its row's title and its key. */
    data class Opened(val row: String, val key: Any)

    /** Where Back puts the focus: the Home list's item ([item], counting the error line) and the card in its row. */
    data class Focus(val item: Int, val card: Int)

    /**
     * Day 16 (D16b TV focus, docs/PLAY-NOW.md "Day 16: Android follow-ups"): Back to Home put the focus on the first
     * Continue watching card, whatever card had been opened ([firstRow]'s first). Device QA opened Mr Halfway's title
     * page, pressed Back, and the next OK replayed Paper club (the first card), twice. Now Back focuses the card that
     * was pressed ([opened]) when its row still has it, wherever it moved to in the row; else null: the first focus, as
     * before (the card has gone, or nothing on Home was pressed: the Home tab clears it, AppModel.tab).
     *
     * Day 16 review: [Focus.item] is the row's place in [rows] (plus the error line), so Screens.kt's HomeScreen must keep
     * one list item for every row, in [rows]' order, even an empty one (Continue watching with no cards, an empty My
     * List). A row drawn only when it has cards would shift every later row's item and focus the wrong card.
     */
    fun backFocus(home: HomeData, opened: Opened?): Focus? {
        opened ?: return null
        val all = rows(home)
        val row = all.indexOfFirst { it.first == opened.row }.takeIf { it >= 0 } ?: return null
        val card = all[row].second.indexOf(opened.key).takeIf { it >= 0 } ?: return null
        return Focus((if (home.error != null) 1 else 0) + row, card)
    }
}
