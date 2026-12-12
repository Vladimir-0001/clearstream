package com.clearstream.android.player

import androidx.media3.common.PlaybackException

/**
 * Day 12 (D11-10, docs/PLAY-NOW.md "Day 12: apps"). A film whose picture this device can't decode (HEVC on a phone
 * whose decoder claims it and then fails, `ERROR_CODE_DECODING_FAILED`) went down the network path: "Reconnecting…",
 * the same session again, 7 tries in 37 s, then "Can't play this right now (ERROR_CODE_DECODING_FAILED)". The same
 * bytes never decode better. Now the first decoder failure of a viewing asks the NAS for its conversion to H.264 (the
 * `force` re-encode, which converts the sound too) at the same spot, once. A failure after that is the old path.
 */
object DecoderRetry {
    /** ExoPlayer's decoder failures: a decoder that won't start, can't be found, fails, or can't take this format. */
    private val DECODER = setOf(
        PlaybackException.ERROR_CODE_DECODER_INIT_FAILED,
        PlaybackException.ERROR_CODE_DECODER_QUERY_FAILED,
        PlaybackException.ERROR_CODE_DECODING_FAILED,
        PlaybackException.ERROR_CODE_DECODING_FORMAT_EXCEEDS_CAPABILITIES,
        PlaybackException.ERROR_CODE_DECODING_FORMAT_UNSUPPORTED,
    )

    /** The words while the NAS starts the conversion; they go with its first picture. */
    const val WORDS = "This device couldn't play this film's picture. Asking your library to convert it…"

    /**
     * Ask for the conversion: a decoder failure ([errorCode]) on a film the NAS plays through a session ([mode] not
     * DIRECT: a file played directly can't be converted), not already converted this viewing ([forced]).
     */
    fun converts(errorCode: Int, mode: Mode, forced: Boolean): Boolean =
        errorCode in DECODER && mode != Mode.DIRECT && !forced
}
