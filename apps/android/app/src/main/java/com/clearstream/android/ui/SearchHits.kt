package com.clearstream.android.ui

import com.clearstream.android.api.LibraryItem
import com.clearstream.android.api.Title

/**
 * D9-10 (docs/PLAY-NOW.md "Day 10: apps"): the search found only library titles whose name holds the words, so
 * "mr halfway s" missed the library's "Mr Halfway" while "halfway" found it. The TV web app's day-9 rule (U9-5,
 * `run` in apps/tv-web/www/js/app.js) also asks the catalog for the words, and a catalog hit the library holds is that
 * library title. Day 23: catalog titles the library doesn't hold are shown too ([newTitles]), each opening Get & play.
 */
object SearchHits {
    /**
     * [named]: the library's own answer for the words (name match), first, as it came. Then, in the catalog's order,
     * each library title of [library] that a catalog hit of [catalog] names, unless it is already there.
     */
    fun merge(named: List<LibraryItem>, catalog: List<Title>, library: List<LibraryItem>): List<LibraryItem> {
        val seen = named.map { it.key }.toMutableSet()
        val held = library.filter { it.title != null }.associateBy { it.kind to it.title!!.id }
        return named + catalog.mapNotNull { held[it.kind to it.id] }.filter { seen.add(it.key) }
    }

    /**
     * Day 23 (docs/PLAY-NOW.md "Day 23: Get & play on Android"): the catalog's titles the library doesn't hold, in the
     * catalog's order, for the web's "Movies" and "TV Shows" groups beside "In your library". A title [shown] holds (by
     * kind and id) or the whole [library] holds is the library's card instead, never twice.
     */
    fun newTitles(catalog: List<Title>, shown: List<LibraryItem>, library: List<LibraryItem>?): List<Title> {
        val held = (shown + library.orEmpty()).mapNotNull { it.title?.let { t -> it.kind to t.id } }.toSet()
        val seen = HashSet<Pair<String, String>>()
        return catalog.filter { (it.kind to it.id) !in held && seen.add(it.kind to it.id) }
    }

    /** Whether the catalog named any title [named] doesn't hold already: only then is the whole library asked for. */
    fun needsLibrary(named: List<LibraryItem>, catalog: List<Title>): Boolean {
        val known = named.mapNotNull { it.title?.let { t -> it.kind to t.id } }.toSet()
        return catalog.any { (it.kind to it.id) !in known }
    }
}
