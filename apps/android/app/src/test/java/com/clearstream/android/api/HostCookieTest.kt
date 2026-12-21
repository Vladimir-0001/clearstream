package com.clearstream.android.api

import okhttp3.Cookie
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrl
import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * Day 9 (docs/SECURITY.md "Day 9: security"): over https the server's session cookie is `__Host-cs_session`, and the
 * answer that sets it deletes every plain `cs_session` variant (host-only and `Domain=`, at each path). The jar keys
 * cookies by domain and name, so those deletions take the old cookie and never the new one.
 */
class HostCookieTest {
    private val host = "nas.example.ts.net"
    private val login = "https://$host/api/auth/login".toHttpUrl()
    private val media = "https://$host/api/media".toHttpUrl()

    // As OkHttp's own Cookie.parseAll: a cookie it refuses (Domain=ts.net, a public suffix) is dropped.
    private fun answer(vararg lines: String) = lines.mapNotNull { Cookie.parse(login, it) }

    private fun sent(jar: PersistentCookieJar, url: HttpUrl = media): String =
        jar.loadForRequest(url).joinToString("; ") { "${it.name}=${it.value}" }

    @Test fun theHostCookieReplacesThePlainOneAndSurvivesARestart() {
        val store = MemoryCookieStore()
        val jar = PersistentCookieJar(store)
        jar.saveFromResponse(login, answer("cs_session=old; Max-Age=43200; Path=/; HttpOnly")) // before the switch
        assertEquals("cs_session=old", sent(jar))

        val deletions = listOf(null, host, "example.ts.net", "ts.net").flatMap { domain ->
            listOf("/", "/api", "/api/", "/api/auth", "/api/auth/", "/api/auth/login").map { path ->
                "cs_session=; Path=$path" + (domain?.let { "; Domain=$it" } ?: "") +
                    "; Max-Age=0; Expires=Thu, 01 Jan 1970 00:00:00 GMT; HttpOnly; Secure"
            }
        }
        jar.saveFromResponse(login, answer(
            "__Host-cs_session=new; HttpOnly; Max-Age=43200; Path=/; SameSite=strict; Secure", *deletions.toTypedArray()))
        assertEquals("__Host-cs_session=new", sent(jar))
        assertEquals("kept across an app restart", "__Host-cs_session=new", sent(PersistentCookieJar(store)))
        assertEquals("Secure: https only", "", sent(PersistentCookieJar(store), "http://$host/api/media".toHttpUrl()))
    }

    @Test fun plainHttpKeepsThePlainCookie() {
        val lan = "http://192.168.1.13:8000/api/auth/login".toHttpUrl()
        val jar = PersistentCookieJar(MemoryCookieStore())
        jar.saveFromResponse(lan, listOfNotNull(Cookie.parse(lan, "cs_session=lan; Max-Age=43200; Path=/; HttpOnly")))
        assertEquals("cs_session=lan", sent(jar, "http://192.168.1.13:8000/api/media".toHttpUrl()))
    }
}
