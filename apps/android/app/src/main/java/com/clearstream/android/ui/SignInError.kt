package com.clearstream.android.ui

/**
 * Sign-in's answers that end it at this address (AppModel.signIn tries https, then http). Day 8: a 503 is the server
 * there and busy. Since day 7 a sign-in whose session write waited out a disk stall answers 503 with "Your NAS is busy
 * writing to its disk. Try again in a moment." (`reason: "disk"`). Android said "The server answered 503: …" and went
 * on to the next address, into the same stall. Now its own words show, and no other address is tried.
 */
object SignInError {
    /** The words to show, or null to try the next address. */
    fun words(status: Int, message: String?): String? = when (status) {
        401 -> "That username and password didn't work."
        429 -> "Too many attempts. Wait a minute and try again."
        503 -> message?.takeIf { it.isNotBlank() && !it.startsWith("HTTP ") } ?: "Your Clearstream server is busy. Try again in a moment."
        else -> null
    }
}
