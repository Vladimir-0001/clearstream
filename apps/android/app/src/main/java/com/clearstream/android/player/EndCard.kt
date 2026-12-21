package com.clearstream.android.player

import com.clearstream.android.api.Credits

/**
 * Day 12 (docs/PLAY-NOW.md "Day 12: apps"; the web player's end card, docs/IOS-PLAYBACK.md "Day 11 follow-up" item 3).
 * At the end of a film (or of an episode Autoplay doesn't go on from) the player sat at −0:00 with a Play button, and
 * nothing said that the film had ended. Now, at a real end of this load ([Replay.realEnd]: not a stream that stopped
 * short) and while the player is still in its ended state, a card in the middle says so and offers Watch again (the
 * Play button's own press: Replay from the film's 0:00, day 11), the next episode when there is one, and Close. The
 * Play buttons say "Watch again" too. A seek or the replay leaves the ended state, and the card goes.
 */
object EndCard {
    fun confirmNext(idleMs: Long, unattended: Int): Boolean = idleMs >= 60 * 60 * 1000L || unattended >= 3

    /** [PlayerState.atEnd] after a change of the player: kept only while it is still in its ended state. */
    fun still(atEnd: Boolean, playbackEnded: Boolean): Boolean = atEnd && playbackEnded

    fun shows(state: PlayerState): Boolean = state.active && state.atEnd && state.error == null

    /** "End of this episode" for an episode (it has a season or an episode number), else "End of this film". */
    fun heading(state: PlayerState): String =
        when {
            state.confirmNext -> "Still watching?"
            state.request?.season != null || state.request?.episode != null -> "End of this episode"
            else -> "End of this film"
        }

    /** The Play button's words: Watch again at the end (its press replays), else Pause or Play. */
    fun playLabel(state: PlayerState): String = when {
        state.atEnd -> "Watch again"
        state.playing -> "Pause"
        else -> "Play"
    }

    /** The card's buttons ([buttons]). */
    enum class Button { NEXT, AGAIN, CLOSE }

    /**
     * Day 12 (D12-14, docs/PLAY-NOW.md "Day 12: apps 2 (device QA)"): the card's buttons in the order they show and are
     * read, left to right: the next episode when there is one, Watch again, Close. Device QA 2's screen reader read the
     * card as "Close, Watch again, Next Episode", the reverse; the player gives each its place in this order
     * (`traversalIndex`, in a traversal group of the card's own).
     */
    fun buttons(state: PlayerState): List<Button> = listOfNotNull(Button.NEXT.takeIf { state.next != null }, Button.AGAIN, Button.CLOSE)

    /**
     * Day 14 (D14-4, docs/PLAY-NOW.md "Day 14: Android fixes (device QA)"): where the D-pad's Right goes from [from] among
     * the card's [buttons]: the next one to its right, null at the last (the press stays there). Device QA on the TV: the
     * first Right went to the player's Replay button under the card, not Close, so Right then OK restarted the film. The
     * player sets each button's Right and Left from these (`focusProperties`), so they move within the card.
     */
    fun right(buttons: List<Button>, from: Button): Button? = buttons.indexOf(from).takeIf { it >= 0 }?.let { buttons.getOrNull(it + 1) }

    /** [right]'s Left: the button to its left, null at the first. */
    fun left(buttons: List<Button>, from: Button): Button? = buttons.indexOf(from).takeIf { it > 0 }?.let { buttons[it - 1] }

    /**
     * Day 13 (D13-3, docs/PLAY-NOW.md "Day 13: Android fixes (device QA)"): the card's own place among the player's
     * controls (`traversalIndex` on its traversal group). Device QA's accessibility tree had it after Back, the title,
     * the seek bar, the time and Speed: the controls are drawn first, under it, and a screen reader went in drawing
     * order, so its user heard the bar before "End of this episode". Every control keeps the default index, 0. The
     * card's index is lower, so it is read first while it shows.
     */
    const val TRAVERSAL = -1f

    /**
     * Day 13 (D12-17, docs/PLAY-NOW.md "Day 13: apps" item 4): at the end of an episode whose next one is still
     * downloading, the card offered nothing about it. The title page's words ([PlayRequest.onItsWay]: "S1 E2 is still
     * downloading to your library…"), while the card has no Next Episode of its own.
     * Day 16 (D16-1, D16-2): the server's words first ([PlayerState.nextWords]), also beside a Next Episode still
     * downloading ("S1 E4 · still downloading… 40% so far").
     */
    fun onItsWay(state: PlayerState): String? = state.nextWords ?: state.request?.onItsWay?.takeIf { state.next == null }

    /**
     * Day 16 (D16-2, docs/PLAY-NOW.md "Day 16: Android player"): the last 20 s of an episode whose next one can't play yet
     * ([statusNext]: missing, or downloading with nothing to play): its words in the countdown's place, with no
     * countdown and no Next. Long episodes only, as [nextCard]; the end card says them at any length ([onItsWay]).
     */
    fun waitCard(state: PlayerState, left: Double): Boolean =
        state.next == null && state.nextWords != null && state.duration > 120 && left in 0.0..20.0 && state.error == null && !state.atEnd

    /** D16-1: the next episode's words are asked again in the last 50 s, at most every 30 s (the web's `nextAgain`). */
    fun asksAgain(state: PlayerState, left: Double, sinceMs: Long): Boolean =
        state.nextWords != null && left in 0.0..50.0 && sinceMs >= 30_000 && !state.atEnd

    /**
     * D19-2 ([NextFetch], docs/PLAY-NOW.md "Day 19: Android fixes"): the next episode is being asked for while this
     * episode still plays (Next pressed before the end): its words in the corner instead of the Up next card. At the
     * end the end card says them ([PlayerState.nextWait]).
     */
    fun fetching(state: PlayerState): Boolean = state.nextWait != null && !shows(state) && state.error == null

    /** D12-14: the bottom bar's Next Episode, only while the card isn't showing its own: one Next, not two. */
    fun barNext(state: PlayerState): Boolean = state.next != null && !shows(state)

    /**
     * The last 20 s card (Watch Credits / Next Episode) gives way to this one at the end.
     * Day 19 (item 3): from the server's credits when it has them ([upNextLeft]); its countdown still fills over the last
     * 20 s, and it still moves on at the end (onEnded), as before.
     */
    fun nextCard(state: PlayerState, left: Double): Boolean =
        state.next != null && state.duration > 120 && left in 0.0..upNextLeft(state.duration, state.creditsAt) &&
            state.error == null && !state.atEnd && state.nextWait == null // D19-2: its words instead ([fetching])

    /** Day 18: the server's floor (`FINISH_FLOOR`, routers/playback.py): never finished before 85 % of the runtime. */
    const val FINISH_FLOOR = 0.85

    /** Day 18's card time: the last 20 s. */
    const val UP_NEXT_LEFT = 20.0

    /** Day 19: the credits are asked once this close to the end (they are used up to 600 s before it). */
    const val CREDITS_ASK_LEFT = 660.0

    /**
     * Day 19 (docs/PLAY-NOW.md "Day 19: apps", item 3): the server's credits ([PlayerState.creditsAt], `GET
     * /api/media/{id}/credits`) by the web's rule (app.js `upNextFrom`; routers/playback.py CREDITS_MIN_LEFT,
     * CREDITS_MAX_LEFT, UP_NEXT_MIN_RUNTIME): an episode over 120 s whose credits start 10 to 600 s before its end, and not
     * before [FINISH_FLOOR] (a long black run mid-episode is not the credits).
     */
    fun creditsUsable(total: Double, creditsAt: Double?): Boolean =
        creditsAt != null && creditsAt.isFinite() && total > 120 && creditsAt <= total - 10 && total - creditsAt <= 600 &&
            creditsAt >= total * FINISH_FLOOR

    /** Day 19: how long before the end the Up next card's time comes: at the credits when usable, else [UP_NEXT_LEFT]. */
    fun upNextLeft(total: Double, creditsAt: Double?): Double =
        if (creditsUsable(total, creditsAt)) total - creditsAt!! else UP_NEXT_LEFT

    /** Day 19: ask for the credits now? An episode with a next one, its last [CREDITS_ASK_LEFT] s ([asksCreditsNow]). */
    fun asksCredits(state: PlayerState, at: Double): Boolean =
        state.next != null && state.duration > 120 && state.duration - at in 0.0..CREDITS_ASK_LEFT && !state.atEnd

    /** Native credits (docs/NATIVE-CREDITS.md): an inconclusive answer is asked again no sooner than this (the web's 60 s). */
    const val CREDITS_RETRY_MS = 60_000L

    /** Native credits: no new ask this close to the end (the web's 20 s): the card's own fallback time is here. */
    const val CREDITS_STOP_LEFT = 20.0

    /** Native credits: at most this many asks per viewing (the window itself allows about 11 at one a minute). */
    const val CREDITS_MAX_ASKS = 10

    /**
     * Native credits (docs/NATIVE-CREDITS.md): does this answer settle the file? A marker (a finite `start`), or the
     * server's verdict that it looked and found none: a `guess` key, even `"guess": null` for a short file ([Credits.
     * verdict]; app/routers/media.py `end_credits`, the web player's own rule). A bare `{"start": null}` (the file still
     * downloading, its probe busy or the length unknown), `{"start": null, "duration": d}` (a failed read of the file)
     * and a failed request (null, a network hiccup) are not: all are asked again.
     */
    fun creditsTerminal(answer: Credits?): Boolean =
        answer != null && (answer.start?.isFinite() == true || answer.guess?.isFinite() == true || answer.verdict)

    /**
     * Native credits (docs/NATIVE-CREDITS.md): ask the server for the credits now? Day 19 asked once per file and kept a
     * missing answer for the rest of the file: a first episode still downloading, or one dropped request, meant no
     * marker at all. Now: never after a [creditsTerminal] answer ([done]) or while an ask is on its way ([asking]); the
     * first ask as soon as [asksCredits]; each later one [CREDITS_RETRY_MS] after the last ask started, while more than
     * [CREDITS_STOP_LEFT] s are left, and at most [CREDITS_MAX_ASKS] in all.
     */
    fun asksCreditsNow(
        state: PlayerState,
        at: Double,
        done: Boolean,
        asking: Boolean,
        asks: Int,
        lastAskMs: Long?,
        nowMs: Long,
    ): Boolean {
        if (done || asking || asks >= CREDITS_MAX_ASKS || !asksCredits(state, at)) return false
        if (asks == 0 || lastAskMs == null) return true
        return nowMs - lastAskMs >= CREDITS_RETRY_MS && state.duration - at > CREDITS_STOP_LEFT
    }

    /**
     * Day 18 (docs/PLAY-NOW.md "Day 18: apps", item 3): the point a save sends for [at] of [total]. Once the Up next card's
     * time has come (an episode over 120 s with a next one, its last 20 s: [nextCard]'s rule, whether the card shows or
     * was put away with Watch Credits) the episode is watched, so the save is its end, as the web player's `watchPoint` at
     * the credits. A close in the card then counts as finished without the server moving the point (docs/EPISODES.md
     * "Day 17: finished at the credits"). Never before [FINISH_FLOOR]; anywhere else the point is [at] as watched.
     * Day 19 (item 3): the card's time starts at the server's credits when it has them ([upNextLeft]).
     */
    fun watchPoint(state: PlayerState, at: Double, total: Double): Double {
        val point = at.coerceAtMost(total)
        val due = state.next != null && total > 120 && total - point in 0.0..upNextLeft(total, state.creditsAt) &&
            point >= total * FINISH_FLOOR
        return if (due) total else point
    }
}
