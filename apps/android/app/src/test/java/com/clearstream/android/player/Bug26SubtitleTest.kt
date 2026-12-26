package com.clearstream.android.player

import com.clearstream.android.api.SubtitleTrack
import kotlinx.serialization.builtins.ListSerializer
import kotlinx.serialization.json.Json
import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * Bug #26 (apps/android/README.md "Bug #26: Get English subtitles"): the server lists "Get English subtitles" as a track
 * with `action: "find"`. It is a press the server runs only with the viewer's `at`; this player never sends one, so the
 * entry is not offered (it would be a subtitle configuration that answers 409).
 */
class Bug26SubtitleTest {
    private val json = Json { ignoreUnknownKeys = true; coerceInputValues = true; explicitNulls = false }

    @Test
    fun theGetSubtitlesPressIsNeverOfferedAsATrack() {
        // GET /api/media/{id}/subtitles for a file with no English yet (tests/test_d38_get_subtitles.py PRESS) + French.
        val listed = json.decodeFromString(ListSerializer(SubtitleTrack.serializer()), """[
            {"id":"find","language":"","forced":false,"default":false,"action":"find","label":"Get English subtitles"},
            {"id":"x1","language":"fre","label":"French","forced":false,"default":false}]""")
        assertEquals("find", listed[0].action)
        assertEquals(listOf("x1"), SubtitleSwitch.offered(listed).map { it.id })
        assertEquals(emptyList<String>(), SubtitleSwitch.offered(listed.take(1)).map { it.id })
    }
}
