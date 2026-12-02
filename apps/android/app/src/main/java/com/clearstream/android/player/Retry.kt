package com.clearstream.android.player

/**
 * Day 9 (docs/PLAY-NOW.md "Day 9: apps"): where "Try again" starts. It used the player's position, which is 0 when the
 * refused load was the viewing's first: a film resumed at 1:10:00 whose first start was refused (the NAS busy, a 409,
 * a playlist that never came) started again at 0:00 on Try again, and the next progress save overwrote 1:10:00. Now an
 * error card set from a failed load ([mark]) carries that load's point, as "Play here instead" does (`takeBackAt`).
 */
object Retry {
    /** [state] with the error now showing tied to [at], the point the failed load asked for (null: none was asked). */
    fun mark(state: PlayerState, at: Double?): PlayerState = state.copy(retryAt = at, retryFor = state.error.takeIf { at != null })

    /**
     * Try again's point: the failed load's ([mark]) while its error is the one on screen; else the player's
     * [position] once it moved; else the request's own start, where null means the saved point (a start that failed
     * before any load, such as playback-info, resumes as the first press would have).
     */
    fun at(state: PlayerState, position: Double): Double? = when {
        state.retryAt != null && state.error != null && state.retryFor == state.error -> state.retryAt
        position > 0 -> position
        else -> state.request?.startAt
    }
}
