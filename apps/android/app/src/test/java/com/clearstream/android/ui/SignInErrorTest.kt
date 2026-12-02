package com.clearstream.android.ui

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

/** Day 8: which sign-in answers end it at this address (AppModel.signIn), in whose words. */
class SignInErrorTest {
    @Test fun a503IsTheServerThereAndBusyNotTheWrongAddress() {
        val disk = "Your NAS is busy writing to its disk. Try again in a moment."
        assertEquals(disk, SignInError.words(503, disk))
        assertEquals("a 503 without the app's words", "Your Clearstream server is busy. Try again in a moment.", SignInError.words(503, "HTTP 503"))
        assertEquals("That username and password didn't work.", SignInError.words(401, "Invalid username or password"))
        assertEquals("Too many attempts. Wait a minute and try again.", SignInError.words(429, "Too many"))
        assertNull("unreachable: the next address", SignInError.words(0, "Can't reach"))
        assertNull("another answer: the next address, as before", SignInError.words(404, "Not Found"))
    }
}
