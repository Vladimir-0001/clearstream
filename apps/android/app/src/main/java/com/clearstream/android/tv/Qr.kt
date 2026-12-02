package com.clearstream.android.tv

/**
 * Day 22: the code sign-in's link as a QR code, made on the TV, so nobody types a URL on a phone from across the room
 * (the link carries a sign-in code, so no outside service draws it). A port of the TV web app's `CS.qrCode` (core.js,
 * day 21, checked there against an independent reader): byte mode, error correction M, versions 1-10 (up to 213
 * bytes), the mask with the lowest penalty (ISO/IEC 18004). [QrTest] checks this port module for module against it.
 * Returns the modules as rows (true = dark), without the quiet zone, or null for a text too long.
 */
object Qr {
    private val ECC_M = intArrayOf(0, 10, 16, 26, 18, 24, 16, 18, 22, 22, 26) // error-correction codewords per block
    private val BLOCKS_M = intArrayOf(0, 1, 1, 1, 2, 2, 4, 4, 4, 5, 5)

    private fun rawModules(ver: Int): Int {
        var n = (16 * ver + 128) * ver + 64
        if (ver >= 2) {
            val align = ver / 7 + 2
            n -= (25 * align - 10) * align - 55
            if (ver >= 7) n -= 36
        }
        return n
    }

    private fun alignments(ver: Int): List<Int> {
        if (ver == 1) return emptyList()
        val count = ver / 7 + 2
        val size = ver * 4 + 17
        val step = Math.ceil((ver * 4 + 4).toDouble() / (count * 2 - 2)).toInt() * 2
        val out = mutableListOf(6)
        var pos = size - 7
        while (out.size < count) { out.add(1, pos); pos -= step }
        return out
    }

    private fun mul(x: Int, y: Int): Int { // GF(2^8) modulo x^8 + x^4 + x^3 + x^2 + 1
        var z = 0
        for (i in 7 downTo 0) {
            z = (z shl 1) xor ((z ushr 7) * 0x11d)
            z = z xor (((y ushr i) and 1) * x)
        }
        return z
    }

    private fun ecc(data: List<Int>, degree: Int): List<Int> {
        val div = IntArray(degree).also { it[degree - 1] = 1 }
        var root = 1
        repeat(degree) {
            for (j in div.indices) {
                div[j] = mul(div[j], root)
                if (j + 1 < div.size) div[j] = div[j] xor div[j + 1]
            }
            root = mul(root, 2)
        }
        val out = ArrayDeque(List(degree) { 0 })
        for (b in data) {
            val factor = b xor out.removeFirst()
            out.addLast(0)
            for (i in div.indices) out[i] = out[i] xor mul(div[i], factor)
        }
        return out.toList()
    }

    fun code(text: String): Array<BooleanArray>? {
        val bytes = text.toByteArray(Charsets.UTF_8).map { it.toInt() and 0xff }
        fun capacity(v: Int) = rawModules(v) / 8 - ECC_M[v] * BLOCKS_M[v]
        var ver = 1
        while (ver <= 10 && 4 + (if (ver < 10) 8 else 16) + 8 * bytes.size > capacity(ver) * 8) ver++
        if (ver > 10) return null
        // The data: mode 0100 (bytes), the count, the bytes, a terminator, then the pad bytes 0xEC 0x11.
        val bits = ArrayList<Int>()
        fun put(value: Int, len: Int) { for (i in len - 1 downTo 0) bits.add((value ushr i) and 1) }
        put(4, 4)
        put(bytes.size, if (ver < 10) 8 else 16)
        bytes.forEach { put(it, 8) }
        val room = capacity(ver) * 8
        put(0, minOf(4, room - bits.size))
        put(0, (8 - bits.size % 8) % 8)
        var pad = 0xec
        while (bits.size < room) { put(pad, 8); pad = pad xor 0xec xor 0x11 }
        val data = (0 until bits.size / 8).map { i -> (0 until 8).fold(0) { b, j -> (b shl 1) or bits[i * 8 + j] } }
        // Blocks, each with its error correction, then interleaved column by column.
        val raw = rawModules(ver) / 8
        val blocks = BLOCKS_M[ver]
        val eccLen = ECC_M[ver]
        val short = blocks - raw % blocks
        val shortLen = raw / blocks
        val parts = ArrayList<Pair<List<Int>, List<Int>>>()
        var k = 0
        for (i in 0 until blocks) {
            val len = shortLen - eccLen + if (i < short) 0 else 1
            val dat = data.subList(k, k + len)
            k += len
            parts.add(dat to ecc(dat, eccLen))
        }
        val words = ArrayList<Int>()
        for (i in 0..shortLen - eccLen) parts.forEach { (d, _) -> if (i < d.size) words.add(d[i]) }
        for (i in 0 until eccLen) parts.forEach { (_, e) -> words.add(e[i]) }
        // The grid: finders, timing, alignment, the dark module and the reserved format and version areas first.
        val size = ver * 4 + 17
        val dark = Array(size) { BooleanArray(size) }
        val fixed = Array(size) { BooleanArray(size) }
        fun set(x: Int, y: Int, on: Boolean) { dark[y][x] = on; fixed[y][x] = true }
        for (i in 0 until size) { set(6, i, i % 2 == 0); set(i, 6, i % 2 == 0) }
        for ((cx, cy) in listOf(3 to 3, size - 4 to 3, 3 to size - 4)) {
            for (dy in -4..4) for (dx in -4..4) {
                val x = cx + dx
                val y = cy + dy
                val d = maxOf(Math.abs(dx), Math.abs(dy))
                if (x in 0 until size && y in 0 until size) set(x, y, d != 2 && d != 4)
            }
        }
        val al = alignments(ver)
        al.forEachIndexed { i, ay ->
            al.forEachIndexed { j, ax ->
                if (!((i == 0 && j == 0) || (i == 0 && j == al.size - 1) || (i == al.size - 1 && j == 0))) {
                    for (dy in -2..2) for (dx in -2..2) set(ax + dx, ay + dy, maxOf(Math.abs(dx), Math.abs(dy)) != 1)
                }
            }
        }
        fun format(mask: Int) { // error correction M (00) and the mask, BCH(15,5), XOR 0x5412
            var rem = mask
            repeat(10) { rem = (rem shl 1) xor ((rem ushr 9) * 0x537) }
            val f = ((mask shl 10) or rem) xor 0x5412
            fun bit(i: Int) = ((f ushr i) and 1) == 1
            for (i in 0..5) set(8, i, bit(i))
            set(8, 7, bit(6))
            set(8, 8, bit(7))
            set(7, 8, bit(8))
            for (i in 9 until 15) set(14 - i, 8, bit(i))
            for (i in 0 until 8) set(size - 1 - i, 8, bit(i))
            for (i in 8 until 15) set(8, size - 15 + i, bit(i))
            set(8, size - 8, true)
        }
        format(0)
        if (ver >= 7) {
            var rem = ver
            repeat(12) { rem = (rem shl 1) xor ((rem ushr 11) * 0x1f25) }
            val v = (ver shl 12) or rem
            for (i in 0 until 18) {
                val on = ((v ushr i) and 1) == 1
                val a = size - 11 + i % 3
                val b = i / 3
                set(a, b, on)
                set(b, a, on)
            }
        }
        // The codewords, two columns at a time, upwards then downwards, from the bottom right.
        var bit = 0
        var right = size - 1
        while (right >= 1) {
            if (right == 6) right = 5
            for (vert in 0 until size) for (j in 0 until 2) {
                val x = right - j
                val up = ((right + 1) and 2) == 0
                val y = if (up) size - 1 - vert else vert
                if (fixed[y][x] || bit >= words.size * 8) continue
                dark[y][x] = ((words[bit ushr 3] ushr (7 - (bit and 7))) and 1) == 1
                bit++
            }
            right -= 2
        }
        val masks: List<(Int, Int) -> Boolean> = listOf(
            { x, y -> (x + y) % 2 == 0 }, { _, y -> y % 2 == 0 }, { x, _ -> x % 3 == 0 }, { x, y -> (x + y) % 3 == 0 },
            { x, y -> (x / 3 + y / 2) % 2 == 0 }, { x, y -> (x * y) % 2 + (x * y) % 3 == 0 },
            { x, y -> ((x * y) % 2 + (x * y) % 3) % 2 == 0 }, { x, y -> ((x + y) % 2 + (x * y) % 3) % 2 == 0 },
        )
        fun apply(m: Int) {
            for (y in 0 until size) for (x in 0 until size) if (!fixed[y][x] && masks[m](x, y)) dark[y][x] = !dark[y][x]
        }
        fun penalty(): Int {
            var score = 0
            var total = 0
            fun line(get: (Int, Int) -> Boolean) {
                for (a in 0 until size) {
                    var run = 1
                    val s = StringBuilder()
                    for (b in 0 until size) {
                        val on = get(a, b)
                        s.append(if (on) '1' else '0')
                        if (b > 0 && on == get(a, b - 1)) { run++; if (run == 5) score += 3 else if (run > 5) score++ } else run = 1
                    }
                    val t = "0000${s}0000"
                    var i = t.indexOf("1011101")
                    while (i >= 0) {
                        // i >= 4 always (the pattern starts with a 1, after four zeros); the end may run short, as substr does
                        if (t.substring(maxOf(0, i - 4), i) == "0000" || t.substring(i + 7, minOf(t.length, i + 11)) == "0000") score += 40
                        i = t.indexOf("1011101", i + 1)
                    }
                }
            }
            line { y, x -> dark[y][x] }
            line { x, y -> dark[y][x] }
            for (y in 0 until size) for (x in 0 until size) {
                if (dark[y][x]) total++
                if (x < size - 1 && y < size - 1 && dark[y][x] == dark[y][x + 1] && dark[y][x] == dark[y + 1][x] &&
                    dark[y][x] == dark[y + 1][x + 1]) score += 3
            }
            return score + Math.abs(total * 20 - size * size * 10) / (size * size) * 10
        }
        var best = 0
        var low = Int.MAX_VALUE
        for (m in 0 until 8) {
            apply(m)
            format(m)
            val p = penalty()
            if (p < low) { low = p; best = m }
            apply(m) // XOR again: back to unmasked
        }
        apply(best)
        format(best)
        return dark
    }
}
