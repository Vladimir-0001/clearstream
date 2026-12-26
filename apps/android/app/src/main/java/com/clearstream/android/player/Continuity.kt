package com.clearstream.android.player

import com.clearstream.android.api.InventoryEpisode

/**
 * Where to start: a saved point counts when it is past the first 5 s and before 95 % (the server's Continue
 * Watching rule); otherwise from the beginning.
 */
fun resumePoint(position: Double, duration: Double): Double =
    if (duration > 0 && position > 5 && position < duration * 0.95) position else 0.0

/**
 * Day 8: the server's next episode on the NAS (/display `next`), as the player's [NextUp]; null for none, this same
 * file, or a special. Its name is the heading's part after "S1 · E3 · " ("" without one). The server's rule differs
 * from [nextEpisode]'s: the next file on the NAS, past a missing episode too. The card names the episode it plays.
 */
fun serverNext(next: com.clearstream.android.api.DisplayNext?, mediaId: Long): NextUp? {
    if (next == null || next.mediaId == mediaId || next.season <= 0 || next.episode <= 0) return null
    return NextUp(next.season, next.episode, next.subtitle.split(" · ").drop(2).joinToString(" · "), next.mediaId)
}

/**
 * Day 9 (docs/PLAY-NOW.md "Day 9: apps"): may the player fall back on its own next (the catalog's episode list,
 * [nextEpisode])? Only when the server couldn't say: `/display` failed, or an older server sent no `next`. When it
 * answered `next: null` (none on the NAS, or the next one still downloading; docs/EPISODES.md "Day 8: server"), the
 * household's one rule is the server's, so there is no Next. Before, the catalog path then offered an episode the
 * server had left out on purpose.
 */
fun ownNextAllowed(shown: com.clearstream.android.api.Display?): Boolean = shown == null || !shown.nextSaid

/** Day 16 ([statusNext]): the player's Next ([next], null: none) and its words ([words], null: none). */
data class NextWord(val next: NextUp?, val words: String?)

/**
 * Day 16 (D16-1, D16-2; docs/PLAY-NOW.md "Day 16: Android player"): the web player's rule for the episode right after
 * this one (docs/IOS-PLAYBACK.md "Day 15 review fixes: next episode"), from `/display`'s `next_status`. The player read
 * only `next`, the next file on the NAS: with S1 E4 still downloading (or missing) and S2 E1 on the NAS, the countdown
 * said "Next Episode · S2 E1" and autoplayed it, skipping S1 E4 without a word.
 * - downloading with a file this account may play now (`media_id`): that episode is Next, countdown and autoplay
 *   included (it plays what has arrived), with how far it is;
 * - downloading without one (another account's download, or no file indexed yet): words alone, no Next;
 * - missing: words alone, no Next; this app has no Get & play, so they point to the web app's.
 * Null: `next_status` doesn't decide (ready, not aired, no air date, none, or an older server): `next` as before.
 */
fun statusNext(shown: com.clearstream.android.api.Display?, mediaId: Long): NextWord? {
    val s = shown?.nextStatus ?: return null
    if (s.season <= 0 || s.episode <= 0) return null
    val name = "S${s.season} E${s.episode}"
    val soFar = s.progress?.takeIf { it > 0 && it < 1 }?.let { " ${(it * 100).toInt()}% so far" }.orEmpty()
    return when (s.state) {
        "downloading" -> s.mediaId?.takeIf { it > 0 && it != mediaId }?.let { id ->
            NextWord(NextUp(s.season, s.episode, s.title, id, downloading = true),
                name + (if (s.title.isNotBlank()) " · ${s.title}" else "") + " · still downloading…$soFar")
        } ?: NextWord(null, "$name is still downloading to your library…$soFar. It plays here once finished.")
        "missing" -> NextWord(null, "$name isn't in your library yet. " + (s.noVpn ?: "Get it with Get & play in Static on the web."))
        else -> null
    }
}

/**
 * The episode after (season, episode): the next regular episode (specials, season 0, are skipped), offered only
 * when it is already in the library. A missing episode is not skipped over silently.
 */
fun nextEpisode(episodes: List<InventoryEpisode>, season: Int, episode: Int): InventoryEpisode? {
    val next = episodes
        .filter { it.season > 0 && it.episode > 0 && (it.season > season || (it.season == season && it.episode > episode)) }
        .filter { it.status != "upcoming" && it.status != "unknown" }
        .minWithOrNull(compareBy({ it.season }, { it.episode }))
        ?: return null
    return next.takeIf { it.status == "ready" && it.mediaIds.isNotEmpty() }
}

/**
 * Day 14 (docs/PLAY-NOW.md "Day 14: apps" item 4): one form for an episode, the web sheet's "S1 E3" (app.js epShort),
 * as on the TV app. Continue watching and the player's heading said the server's `/display` "S1 · E3 · Pilot", the title
 * page "S1 E3 · Pilot". [text] with a leading "S<n> · E<n>" in that form; other words (a title alone, none) as they are.
 */
fun episodeText(text: String?): String? = text?.replace(SERVER_EPISODE, "S\$1 E\$2")

private val SERVER_EPISODE = Regex("^S(\\d+) · E(\\d+)(?=$| )")

/** Remaining time, as Netflix and the web player show it: `-1:02:03` or `-4:05`. */
fun clock(seconds: Double, negative: Boolean = false): String {
    val s = maxOf(0, seconds.toLong())
    val text = if (s >= 3600) "%d:%02d:%02d".format(s / 3600, (s % 3600) / 60, s % 60) else "%d:%02d".format(s / 60, s % 60)
    return if (negative) "-$text" else text
}
