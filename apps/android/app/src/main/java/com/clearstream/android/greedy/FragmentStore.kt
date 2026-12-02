package com.clearstream.android.greedy

/** Device storage for downloaded fragments, grouped by film key ([filmKey]). Thread-safe. */
interface FragmentStore {
    /** Fragment indices of [film] fully stored (both init section and media). */
    fun stored(film: String): Set<Int>

    fun read(film: String, index: Int, init: Boolean): ByteArray?

    /**
     * Stores one fragment, first making room under the budget by removing the least recently watched *other*
     * films whole. Returns false when [film] alone would exceed the budget or the disk refuses the write:
     * the feed then stops storing and keeps only a short run ahead in memory.
     */
    fun write(film: String, index: Int, init: ByteArray, media: ByteArray): Boolean

    /** Marks [film] as watched now (its place in the eviction order) and remembers its title. */
    fun touch(film: String, title: String)

    fun usage(): Long

    fun films(): List<FilmUsage>

    fun clear()
}

data class FilmUsage(val film: String, val bytes: Long, val lastUsed: Long, val title: String = "")

/**
 * Which films to remove so [need] more bytes for [active] fit under [budget]. Least recently watched first,
 * never the active film. Returns null when even removing every other film is not enough.
 */
fun evictionPlan(films: List<FilmUsage>, active: String, need: Long, budget: Long): List<String>? {
    val total = films.sumOf { it.bytes }
    if (total + need <= budget) return emptyList()
    val activeBytes = films.filter { it.film == active }.sumOf { it.bytes }
    if (activeBytes + need > budget) return null
    var freed = 0L
    val out = mutableListOf<String>()
    for (film in films.filter { it.film != active }.sortedBy { it.lastUsed }) {
        if (total - freed + need <= budget) break
        out += film.film
        freed += film.bytes
    }
    return out
}

/** In-memory store, for tests and for devices where storage is unavailable. */
class MemoryStore(private val budget: Long, private val clock: () -> Long = System::currentTimeMillis) : FragmentStore {
    private val data = HashMap<String, HashMap<Int, Pair<ByteArray, ByteArray>>>()
    private val used = HashMap<String, Long>()
    private val titles = HashMap<String, String>()
    var writes = 0
        private set

    @Synchronized override fun stored(film: String): Set<Int> = data[film]?.keys?.toSet() ?: emptySet()

    @Synchronized override fun read(film: String, index: Int, init: Boolean): ByteArray? =
        data[film]?.get(index)?.let { if (init) it.first else it.second }?.copyOf()

    @Synchronized override fun write(film: String, index: Int, init: ByteArray, media: ByteArray): Boolean {
        val plan = evictionPlan(films(), film, (init.size + media.size).toLong(), budget) ?: return false
        plan.forEach { data.remove(it); used.remove(it) }
        data.getOrPut(film) { HashMap() }[index] = init.copyOf() to media.copyOf()
        used.putIfAbsent(film, clock())
        writes++
        return true
    }

    @Synchronized override fun touch(film: String, title: String) {
        used[film] = clock()
        titles[film] = title
    }

    @Synchronized override fun usage(): Long = films().sumOf { it.bytes }

    @Synchronized override fun films(): List<FilmUsage> = data.map { (film, frags) ->
        FilmUsage(film, frags.values.sumOf { (it.first.size + it.second.size).toLong() }, used[film] ?: 0, titles[film] ?: "")
    }

    @Synchronized override fun clear() {
        data.clear(); used.clear()
    }
}
