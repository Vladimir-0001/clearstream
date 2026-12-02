package com.clearstream.android.player

import com.clearstream.android.api.Position

/**
 * Day 11 Android fixes (D11-2, docs/PLAY-NOW.md "Day 11: Android fixes (device QA)"): where a viewing starts when the
 * opening request for the saved point fails. Continue watching's card said "15:28 left", the server's
 * `GET /api/playback/ID` answered 500, and the player started at 0:00 (`startAt ?: saved ?: 0.0` had nothing but the
 * failed answer). The pause save then wrote 46.525 over the server's 271.586: it was the newest save, so it won.
 *
 * Now the card's or the title page's point ([PlayRequest.known]) stands in for the server's when, and only when, that
 * request fails. A start that still knows no point at all (no answer, no card point, nothing on the device) is
 * *blind*: its points carry [Point.blind], and such a point never replaces a server point it didn't see that is
 * further on ([overwrites]): it is checked against the server's point before it is sent, and the resume rule
 * ([Unsent.newer]) and the title page apply the same rule.
 */
object StartPoint {
    /** Where a viewing starts ([at]), the saved point it took it from, and whether the start was [blind]. */
    data class Start(val at: Double, val saved: Position?, val blind: Boolean)

    /**
     * [startAt]: the request's own point (Replay, From the beginning, Try again), used as it is. [server]: the answer to
     * `GET /api/playback/ID`, [heard] false when that request failed. [local]: this device's unsent point (D9-3).
     * [known]: the point the card or title page showed, used only when the server wasn't heard.
     */
    fun pick(startAt: Double?, server: Position?, heard: Boolean, local: Point?, known: Position?, offset: Double, nowSec: Double): Start {
        if (startAt != null) return Start(startAt, server, blind = false)
        val base = if (heard) server else known
        val saved = Unsent.newer(base, local, offset, nowSec)
        val at = saved?.let { resumePoint(it.position, it.duration) } ?: 0.0
        // Blind: the server wasn't heard and nothing else gave a point, or only an earlier blind point of this device did:
        // as itself, or (D13-14) as the page's point, which the title page took from it.
        val blind = !heard && (saved == null || (local?.blind == true && (saved !== base || own(known, local))))
        return Start(at, saved, blind)
    }

    /**
     * Day 13 blind points (D13-14, docs/PLAY-NOW.md "Day 13: blind points"): whether the page's point [known] is this
     * device's own blind point [local]. The title page puts the device's unsent point over its file ([TitleRefresh]), so
     * the next start from the page got it back as [PlayRequest.known], not newer than itself: `saved === base`, and the
     * start wasn't blind. Its saves then went straight to `PUT` with no check, and a PUT that got through while the GET
     * failed could overwrite another screen's point further on. The same place in the same file is the same point.
     */
    fun own(known: Position?, local: Point): Boolean =
        local.blind && known != null && known.position == local.position && known.duration == local.duration

    /**
     * Whether [point] may replace the [server]'s point. Any point may, except a blind one behind a server point that is
     * a place to resume (past the first 5 s, short of the end: [resumePoint]): the start never saw it, so 0:00 wasn't
     * the viewer's choice. Once the blind viewing plays past it, it may, as it may when the server has no such point.
     */
    fun overwrites(server: Position?, point: Point): Boolean =
        !point.blind || server == null || resumePoint(server.position, server.duration) <= 0.0 || point.position >= server.position
}
