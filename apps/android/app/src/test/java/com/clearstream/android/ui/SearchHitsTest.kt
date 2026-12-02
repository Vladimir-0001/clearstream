package com.clearstream.android.ui

import com.clearstream.android.api.LibraryItem
import com.clearstream.android.api.Title
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** D9-10 (docs/PLAY-NOW.md "Day 10: apps"): the TV web app's U9-5 rule for the Android search. */
class SearchHitsTest {
    private fun title(id: String, kind: String, name: String) = Title(id = id, kind = kind, title = name)
    private fun item(id: String, kind: String, name: String) = LibraryItem(key = "$kind:$id", kind = kind, name = name, title = title(id, kind, name))

    private val show = item("tt8100001", "series", "Mr Halfway")
    private val film = item("tt0133093", "movie", "The Matrix")
    private val library = listOf(film, show)

    /** What `/api/library?q=` answers: names that hold the words (app/routers/library.py `collection`). */
    private fun named(words: String) = library.filter { words.lowercase() in it.name.lowercase() }

    @Test fun aCatalogHitTheLibraryHoldsUnderAnotherNameIsFound() {
        assertEquals("the library alone misses it (the bug)", emptyList<LibraryItem>(), named("mr halfway s"))
        val catalog = listOf(title("tt8100001", "series", "Mr Halfway"), title("tt9999991", "series", "Mr In Between Worlds"))
        assertTrue(SearchHits.needsLibrary(named("mr halfway s"), catalog))
        assertEquals(listOf(show), SearchHits.merge(named("mr halfway s"), catalog, library))
    }

    @Test fun namesComeFirstAndNothingTwiceAndOnlyLibraryTitles() {
        val catalog = listOf(title("tt0133093", "movie", "The Matrix"), title("tt8100001", "series", "Mr Halfway"),
            title("tt0234215", "movie", "The Matrix Reloaded"))
        assertEquals(listOf(film, show), SearchHits.merge(named("matrix"), catalog, library))
        // A catalog id the library holds as the other kind is not that title.
        assertEquals(emptyList<LibraryItem>(), SearchHits.merge(emptyList(), listOf(title("tt8100001", "movie", "Mr Halfway")), library))
    }

    @Test fun theWholeLibraryIsAskedOnlyWhenTheCatalogNamesSomethingNew() {
        assertFalse("no catalog hits", SearchHits.needsLibrary(named("halfway"), emptyList()))
        assertFalse("every hit already found by name", SearchHits.needsLibrary(named("halfway"), listOf(title("tt8100001", "series", "Mr Halfway"))))
    }
}
