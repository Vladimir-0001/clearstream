package com.clearstream.android.tv

import android.util.Log
import kotlinx.coroutines.runBlocking
import java.io.BufferedReader
import java.io.InputStreamReader
import java.net.Inet4Address
import java.net.InetSocketAddress
import java.net.NetworkInterface
import java.net.ServerSocket
import java.net.Socket
import java.net.URLDecoder
import java.security.SecureRandom

/**
 * Sign in on a TV without typing on it: the TV serves a one-page form on the home network, at an address with
 * a random one-time code, and the phone's browser fills it in. Runs only while the TV's sign-in screen is shown,
 * accepts one successful sign-in, then stops. The password travels over the home network to the TV once (as it
 * would from the remote's on-screen keyboard), and is then kept like any sign-in (Android Keystore).
 */
class PhoneSignIn(private val signIn: suspend (server: String, user: String, password: String) -> String?) {
    private var socket: ServerSocket? = null
    val code: String = (1..6).map { "abcdefghjkmnpqrstuvwxyz23456789"[SecureRandom().nextInt(31)] }.joinToString("")

    /** Starts listening; returns the address to type on the phone, or null without a network. */
    fun start(): String? {
        val ip = lanAddress() ?: return null
        val server = runCatching { ServerSocket().apply { reuseAddress = true; bind(InetSocketAddress(PORT)) } }
            .recoverCatching { ServerSocket(0) }.getOrNull() ?: return null
        socket = server
        Thread({ serve(server) }, "phone-sign-in").apply { isDaemon = true }.start()
        return "http://$ip:${server.localPort}/$code"
    }

    fun stop() {
        runCatching { socket?.close() }
        socket = null
    }

    private fun serve(server: ServerSocket) {
        while (!server.isClosed) {
            val client = runCatching { server.accept() }.getOrNull() ?: break
            runCatching { client.use { handle(it) } }.onFailure { Log.w("Clearstream", "phone sign-in request failed", it) }
        }
    }

    private fun handle(client: Socket) {
        client.soTimeout = 15_000
        val input = BufferedReader(InputStreamReader(client.getInputStream(), Charsets.UTF_8))
        val request = input.readLine() ?: return
        var length = 0
        while (true) {
            val line = input.readLine() ?: break
            if (line.isEmpty()) break
            if (line.lowercase().startsWith("content-length:")) length = line.substringAfter(':').trim().toIntOrNull() ?: 0
        }
        val (method, path) = request.split(' ').let { (it.getOrNull(0) ?: "") to (it.getOrNull(1) ?: "") }
        if (path.substringBefore('?') != "/$code") return respond(client, 404, page("Not found", "<p>Use the address shown on the TV.</p>"))
        if (method == "GET") return respond(client, 200, form(null))
        if (method != "POST" || length !in 1..8192) return respond(client, 400, page("Try again", "<p>Bad request.</p>"))
        val body = CharArray(length).let { buf -> var n = 0; while (n < length) { val r = input.read(buf, n, length - n); if (r < 0) break; n += r }; String(buf, 0, n) }
        val fields = body.split('&').associate { kv ->
            URLDecoder.decode(kv.substringBefore('='), "UTF-8") to URLDecoder.decode(kv.substringAfter('=', ""), "UTF-8")
        }
        val error = runBlocking { signIn(fields["server"].orEmpty(), fields["user"].orEmpty(), fields["password"].orEmpty()) }
        if (error != null) return respond(client, 200, form(error))
        respond(client, 200, page("Signed in", "<p>The TV is signed in. You can close this page.</p>"))
        stop()
    }

    private fun respond(client: Socket, status: Int, html: String) {
        val bytes = html.toByteArray(Charsets.UTF_8)
        val head = "HTTP/1.1 $status OK\r\nContent-Type: text/html; charset=utf-8\r\nContent-Length: ${bytes.size}\r\n" +
            "Cache-Control: no-store\r\nReferrer-Policy: no-referrer\r\nConnection: close\r\n\r\n"
        client.getOutputStream().apply { write(head.toByteArray()); write(bytes); flush() }
    }

    private fun esc(s: String) = s.replace("&", "&amp;").replace("<", "&lt;").replace("\"", "&quot;")

    private fun form(error: String?) = page("Sign in the TV", """
        <p>Use the same address and account as the Clearstream web app.</p>
        ${if (error != null) "<p class=e>${esc(error)}</p>" else ""}
        <form method=post>
          <label>Server address<input name=server autocomplete=url placeholder="nas.your-tailnet.ts.net:8450" required></label>
          <label>Username<input name=user autocomplete=username autocapitalize=none required></label>
          <label>Password<input name=password type=password autocomplete=current-password required></label>
          <button>Sign in the TV</button>
        </form>""")

    private fun page(title: String, body: String) = """<!doctype html><html><head><meta charset=utf-8>
        <meta name=viewport content="width=device-width,initial-scale=1"><title>${esc(title)}</title><style>
        body{margin:0;background:#0b0b0f;color:#f4f4f5;font:17px system-ui,sans-serif;padding:24px}
        h1{font-size:24px;background:linear-gradient(90deg,#5eead4,#38bdf8);-webkit-background-clip:text;color:transparent}
        label{display:block;margin:14px 0;color:#a1a1aa}input{display:block;width:100%;box-sizing:border-box;margin-top:6px;
        padding:12px;font-size:17px;border-radius:8px;border:1px solid #2a2a33;background:#15151c;color:#f4f4f5}
        button{margin-top:10px;padding:12px 20px;font-size:17px;font-weight:600;border:0;border-radius:8px;
        background:linear-gradient(90deg,#5eead4,#38bdf8);color:#0b0b0f}.e{color:#f87171}p{color:#a1a1aa}</style></head>
        <body><h1>${esc(title)}</h1>$body</body></html>"""

    companion object {
        const val PORT = 8732

        fun lanAddress(): String? = runCatching {
            NetworkInterface.getNetworkInterfaces().toList()
                .filter { it.isUp && !it.isLoopback }
                .flatMap { it.inetAddresses.toList() }
                .filterIsInstance<Inet4Address>()
                .firstOrNull { it.isSiteLocalAddress }?.hostAddress
        }.getOrNull()
    }
}
