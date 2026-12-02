package com.clearstream.android.tv

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/**
 * Day 22: [Qr] is a port of the TV web app's CS.qrCode (core.js, day 21), which apps/tv-web/tests/polish21.test.js
 * checks against an independent reader. These are its modules for the same texts, row by row in hex (4 modules a digit,
 * the last digit padded with light modules): a port that differs by one module fails.
 */
class QrTest {
    private val gold = listOf(
        "https://nas.example.ts.net/#link?code=K7QM42" to "fe18bd3f8.822d88208.bac12e2e8.baa9d3ae8.ba847dae8.82910e208.feaaaabf8.00a3bd000.be6753be0.e0fcb1b78.be4f060a0.c8f585ee0.7a33e28c0.5c245da78.dad9aef70.3c3996620.f77aca5c8.e98efb378.8b6f0cfa0.34749e3e8.2778124c0.94a5fd208.8b2bc85f0.bdc53e6b0.9f6b52fd8.00c4588b8.fe3d63aa0.82f30d8e0.bab2eafd8.badd91498.babd89320.8208966a0.feafdbb10",
        "xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx" to "fe1fb0d608bf8.82121a7ca3a08.bac18f29f1ae8.bab0f5835d2e8.bacee7f60c2e8.82b9323ca6208.feaaaaaaaabf8.008de229f3800.be343be358be0.ad6896d60c670.5ab0047ca74d8.ecc7a929f3988.f383a38358b20.99505ed60c670.a24aac7ca74d8.85061929f3988.26bf5b8358b20.811a56d60c670.a304e47ca74d8.80ea2929f3988.df425b8358b20.f52156d60c670.3f95e7fca7fd8.08844e29f3888.4ad93ea359aa0.68a832360c8f0.6fbb63fca6fd8.e02c4a69f2c88.4bb18523591a0.a4e045960d370.b33542dca6e58.75972a69f2c80.5270bd23591b8.bca915960d370.3290c2dca6e58.a9380a69f2c88.efa39d23591a0.d97535960d370.47a182dca6e58.71adea69f2c88.e2e37fe359fa0.008bd6360d8f0.fe4ca6bca7ad8.82d0ee29f3888.baae7be358fa0.bae533360c9f8.ba9be79ca6340.82350cc9f3608.fead786359cb8",
        "\u00e9t\u00e9" to "fea3f8.826208.ba0ae8.baf2e8.bacae8.82f208.feabf8.009800.8bd7c8.c13910.6e3388.8de698.f3ee58.00ee78.fecc58.825930.ba93a8.ba3838.ba73a0.8266e0.fe8e88",
    )

    private fun hex(m: Array<BooleanArray>): String = m.joinToString(".") { r ->
        (r.indices step 4).joinToString("") { i -> (0 until 4).fold(0) { v, j -> v * 2 + if (i + j < r.size && r[i + j]) 1 else 0 }.toString(16) }
    }

    @Test fun everyModuleIsTheTvWebAppS() {
        for ((text, rows) in gold) assertEquals(text, rows, hex(Qr.code(text)!!))
    }

    @Test fun sizesAndLimits() {
        assertEquals("version 4: 33 modules", 33, Qr.code("https://nas.example.ts.net/#link?code=K7QM42")!!.size)
        assertEquals("version 10 at its limit", 57, Qr.code("x".repeat(213))!!.size)
        assertNull("too long for version 10: no code, the words stay", Qr.code("x".repeat(300)))
    }
}
