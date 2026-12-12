package com.clearstream.android.player

/**
 * Day 8 (docs/PLAY-NOW.md "Day 8: apps"; the web player's card since day 7, "Day 7: screens"): the screen limit's 409
 * ("Your account is already playing on 2 other screens…") was a dead end here. Try again got the same answer for the
 * server's 10 minutes. Now the card says which of the account's screens took this one's place and when
 * (`/api/media/screens/taken`), and offers "Play here instead" (`/api/media/screens/take-back`; that screen then shows
 * this card). Only the viewer's press asks for it: a reconnect, a restart for another screen or Try again never does,
 * so two screens never take turns by themselves.
 */
object ScreensCard {
    private val SHARE = Regex("^(?:The NAS|Your library) converts \\d+ films at once")

    // Day 12 (docs/PLAY-NOW.md "Day 12: apps"; the web player's takenWords, docs/IOS-PLAYBACK.md "Day 11: player 3"
    // items 2 and 3): the card showed the server's "took this screen's place 3 minutes ago" and "Your NAS hasn't heard
    // from it for 25 s" as they were, true only when the card was asked for; the card can stay for minutes.
    private val WHEN = Regex("(took this screen's place )(just now|\\d+ s ago|\\d+ (?:minute|hour|day)s? ago)(?=:)")
    private val QUIET = Regex("(Your NAS hasn't heard from it )for (?:\\d+ s|\\d+ (?:minute|hour|day)s?|under a minute)(?=\\.)")

    /**
     * The card's words for [taken]: the "when" as this device's clock time with a 2-digit hour ("03:10", "03:10 AM":
     * never a film's "3:10"), from `ago` and `quiet`, which never go stale. A screen that still holds the place "has had
     * this screen's place since 03:10", one that stopped "took this screen's place at 03:10", a quiet one "Your NAS
     * hasn't heard from it since 03:09". Words of another shape, or no `ago` (an older server), stay as written.
     * [nowMs]: this device's clock; [h24]: its 24-hour setting (DateFormat.is24HourFormat).
     */
    fun words(taken: com.clearstream.android.api.ScreenTaken, nowMs: Long, h24: Boolean,
              zone: java.util.TimeZone = java.util.TimeZone.getDefault(), locale: java.util.Locale = java.util.Locale.getDefault()): String {
        val text = taken.text.orEmpty()
        val ago = taken.ago?.takeIf { it.isFinite() && it >= 0 } ?: return text
        val m = WHEN.find(text) ?: return text
        val clock = clockAt(nowMs, h24, zone, locale)
        val now = if (taken.holds) "has had this screen's place since ${clock(ago)}" else "${m.groupValues[1]}at ${clock(ago)}"
        val said = signedIn(text.substring(0, m.range.first), clock) + now + text.substring(m.range.last + 1)
        val quiet = taken.quiet?.takeIf { it.isFinite() && it >= 0 } ?: return said
        val q = QUIET.find(said) ?: return said
        return said.substring(0, q.range.first) + q.groupValues[1] + "since " + clock(quiet) + said.substring(q.range.last + 1)
    }

    // Day 13 blind points (D13-17, docs/PLAY-NOW.md "Day 13: blind points"): the card said "(Browser, signed in 1 minute
    // ago) took this screen's place at 11:58 AM", a relative time beside a clock time. The web player's replacedWords
    // rule: "N s ago" is exact, "N minutes ago" is N to N+1 minutes (the server rounds down), so the middle of that
    // minute is taken; "N hours/days ago" stays as written, as a clock with minutes can't say it.
    private val SIGNED = Regex("(, (?:started|signed in) )(just now|(\\d+) s ago|(\\d+) minutes? ago)(?=\\))")
    private val SIGNED_AT = Regex("(, (?:started|signed in) at )[^)]*(?=\\))")

    /** "03:10" or "03:10 AM" [seconds] before [nowMs] on this device's clock (2-digit hour: never a film's "3:10"). */
    private fun clockAt(nowMs: Long, h24: Boolean, zone: java.util.TimeZone, locale: java.util.Locale) = { seconds: Double ->
        java.text.SimpleDateFormat(if (h24) "HH:mm" else "hh:mm a", locale).apply { timeZone = zone }
            .format(java.util.Date(nowMs - (seconds * 1000).toLong()))
    }

    /**
     * Day 14 (docs/PLAY-NOW.md "Day 14: apps" item 2; the web player's replacedWords): a start's or a quiet renewal's
     * `replaced` words ("Started here. Playback on your other screen (Chrome on Linux, started 50 s ago) was stopped:
     * …") with the stopped screen's time as a clock time, "started at 03:10", as the card says it. [nowMs]: when the
     * answer came. Hours and days, and words of another shape, stay as written.
     */
    fun replacedWords(text: String, nowMs: Long, h24: Boolean,
                      zone: java.util.TimeZone = java.util.TimeZone.getDefault(), locale: java.util.Locale = java.util.Locale.getDefault()): String =
        signedIn(text, clockAt(nowMs, h24, zone, locale))

    /** [who] (the card's words before "took this screen's place") with its sign-in time as a [clock] time. */
    private fun signedIn(who: String, clock: (Double) -> String): String {
        val m = SIGNED.find(who) ?: return who
        val ago = m.groupValues[3].toDoubleOrNull() ?: m.groupValues[4].toDoubleOrNull()?.let { it * 60 + 30 } ?: 0.0
        return who.substring(0, m.range.first) + m.groupValues[1] + "at " + clock(ago) + who.substring(m.range.last + 1)
    }

    /** A refused start worth asking `/screens/taken` about: the screen limit, not another account's conversion. */
    fun asks(status: Int, message: String?): Boolean = status == 409 && !SHARE.containsMatchIn(message ?: "")

    /**
     * What a failed take-back says on the card, or null to start anyway: a 409 means no screen holds this one's place
     * any more, so the start goes ahead and shows its own answer.
     */
    fun failed(status: Int, message: String?): String? = when {
        status == 409 -> null
        status == 0 -> "Can't reach your library. Check your connection, then try again."
        // Day-8 review: the ask keeps the card's sign-in (ApiClient.takeBack), so an ended one is said, not replaced
        // by a new sign-in that the server has no place for. Back and a new start sign in again.
        status == 401 -> "This screen's sign-in has ended, so it can't take its place back. Press Back, then play the film again."
        status == 403 -> "That didn't work. Try again."
        !message.isNullOrBlank() && !message.startsWith("HTTP ") -> message
        else -> "That didn't work. Try again."
    }

    /**
     * The error card for [words]. The screen limit's ([takeBack]) offers "Play here instead", which starts at [at],
     * where the refused ask wanted to start. Day-8 review: the greedy feed's renewal asks `/hls` at the film's position
     * (1:10:00), not where the viewing's load began (0:00 or the first resume point); starting the take-back there
     * lost the viewer's place, and the next progress save overwrote the real one.
     */
    fun card(state: PlayerState, words: String, takeBack: Boolean, at: Double): PlayerState = state.copy(
        error = words, takeBack = words.takeIf { takeBack }, takeBackAt = if (takeBack) at else state.takeBackAt,
        takingBack = false, said = null,
    )

    /** The card shows for this error: [PlayerState.takeBack] is the words of the error now showing. */
    fun shows(state: PlayerState): Boolean = state.takeBack != null && state.takeBack == state.error

    // Day 13 (docs/PLAY-NOW.md "Day 13: apps" item 2; the web player's day-12 U12-6 `takenAgain`, docs/IOS-PLAYBACK.md
    // "Day 12: player 2" item 2): the card showed the NAS's answer from when it came up, so a screen that went quiet or
    // stopped while it showed was still "playing… Play here instead to stop it there" minutes later.
    const val AGAIN_MS = 12_000L

    /**
     * [state] with the NAS's new [words] for the card, or null to leave it as it is: the card no longer shows, no words
     * came (no screen holds this one's place any more, or no answer), or the same words (the card is read out again
     * when its words change, so the same ones are never set again). A failed take-back's words ([PlayerState.said])
     * stay. D13-17: words that differ only in the sign-in's clock time are the same: "N minutes ago" asked again can
     * move its middle-of-the-minute time by a minute, and the card would be read out again for that alone.
     */
    fun refreshed(state: PlayerState, words: String?): PlayerState? {
        if (!shows(state) || words.isNullOrBlank() || words == state.takeBack) return null
        if (SIGNED_AT.replace(words, "$1") == state.takeBack?.let { SIGNED_AT.replace(it, "$1") }) return null
        return state.copy(error = words, takeBack = words)
    }

    /**
     * While the card shows ([showing]), asks the NAS again every [AGAIN_MS] ([ask]: the card's words, or null) and
     * hands new words to [apply]. Returns once the card has gone (Play here instead, Back, another film).
     */
    suspend fun askAgain(showing: () -> Boolean, ask: suspend () -> String?, apply: (String?) -> Unit) {
        while (true) {
            kotlinx.coroutines.delay(AGAIN_MS)
            if (!showing()) return
            val words = ask()
            if (!showing()) return
            apply(words)
        }
    }
}
