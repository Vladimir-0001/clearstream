package com.clearstream.android

import android.app.Application
import android.app.UiModeManager
import android.content.Context
import android.content.SharedPreferences
import android.content.pm.PackageManager
import android.content.res.Configuration
import android.os.Build
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import androidx.annotation.OptIn
import androidx.media3.common.util.UnstableApi
import androidx.media3.database.StandaloneDatabaseProvider
import androidx.media3.datasource.cache.NoOpCacheEvictor
import androidx.media3.datasource.cache.SimpleCache
import coil.ImageLoader
import coil.ImageLoaderFactory
import com.clearstream.android.api.ApiClient
import com.clearstream.android.api.CookieStore
import com.clearstream.android.greedy.SimpleCacheStore
import com.clearstream.android.player.PlaybackController
import com.clearstream.android.player.PointStore
import com.clearstream.android.player.Unsent
import com.clearstream.android.tv.Who
import com.clearstream.android.tv.WhoMemory
import java.io.File
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

class ClearstreamApp : Application(), ImageLoaderFactory {
    lateinit var graph: Graph
        private set

    override fun onCreate() {
        super.onCreate()
        graph = Graph(this)
    }

    override fun newImageLoader(): ImageLoader = ImageLoader.Builder(this)
        .okHttpClient(graph.api.http) // posters from the server need the session cookie
        .crossfade(true)
        .build()
}

val Context.graph: Graph get() = (applicationContext as ClearstreamApp).graph

/** Per-device settings. */
class Settings(private val prefs: SharedPreferences, private val tv: Boolean) {
    var server: String
        get() = prefs.getString("server", "") ?: ""
        set(v) = prefs.edit().putString("server", v).apply()
    var username: String
        get() = prefs.getString("username", "") ?: ""
        set(v) = prefs.edit().putString("username", v).apply()

    /** Download ahead while watching (the greedy cache). On by default: this is the app. */
    var greedy: Boolean
        get() = prefs.getBoolean("greedy", true)
        set(v) = prefs.edit().putBoolean("greedy", v).apply()

    /** Space for downloaded video in GB. 8 GB on phones; TVs (often 8-16 GB in total) start at 3 GB. */
    var budgetGb: Int
        get() = prefs.getInt("budget_gb", if (tv) 3 else 8)
        set(v) = prefs.edit().putInt("budget_gb", v.coerceIn(1, 64)).apply()

    var subtitleLanguage: String?
        get() = prefs.getString("subtitle_language", null)
        set(v) = prefs.edit().putString("subtitle_language", v).apply()

    var autoplayNext: Boolean
        get() = prefs.getBoolean("autoplay_next", true)
        set(v) = prefs.edit().putBoolean("autoplay_next", v).apply()

    var pipOnLeave: Boolean
        get() = prefs.getBoolean("pip_on_leave", true)
        set(v) = prefs.edit().putBoolean("pip_on_leave", v).apply()

    /**
     * Day 22: the account whose password [Credentials] keeps. On a TV the person watching can be someone else (Who's
     * watching?, a code sign-in), and signing in again with this password must never turn them into this account.
     */
    var passwordUser: String?
        get() = prefs.getString("password_user", null)
        set(v) = prefs.edit().apply { if (v == null) remove("password_user") else putString("password_user", v) }.apply()

    /** Day 22 (tv/Who.kt): the person chosen on this TV and its last use. */
    var who: com.clearstream.android.tv.Who.Kept?
        get() = prefs.getString("who_user", null)?.let { com.clearstream.android.tv.Who.Kept(it, prefs.getLong("who_at", 0L)) }
        set(v) = prefs.edit().apply {
            if (v == null) remove("who_user").remove("who_at") else putString("who_user", v.user).putLong("who_at", v.at)
        }.apply()

    /** Day 23: Get & play's rights question was answered for [user] on this device (the web's `clearstream.rights.USER`). */
    fun rights(user: String): Boolean = prefs.getBoolean("rights.${user.lowercase()}", false)

    fun rightsAnswered(user: String) = prefs.edit().putBoolean("rights.${user.lowercase()}", true).apply()
}

/**
 * The password is kept so the app can sign in again when the server's 12-hour session expires ("sign in
 * once"). It is encrypted with an AES-GCM key that never leaves the Android Keystore.
 */
class Credentials(private val prefs: SharedPreferences) {
    private val alias = "clearstream-credentials"

    private fun key(): SecretKey {
        val ks = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (ks.getKey(alias, null) as? SecretKey)?.let { return it }
        val gen = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
        gen.init(KeyGenParameterSpec.Builder(alias, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
            .build())
        return gen.generateKey()
    }

    fun save(password: String) {
        runCatching {
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(Cipher.ENCRYPT_MODE, key())
            val sealed = cipher.iv + cipher.doFinal(password.toByteArray())
            prefs.edit().putString("secret", Base64.encodeToString(sealed, Base64.NO_WRAP)).apply()
        }
    }

    fun load(): String? = runCatching {
        val sealed = Base64.decode(prefs.getString("secret", null) ?: return null, Base64.NO_WRAP)
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, sealed.copyOfRange(0, 12)))
        String(cipher.doFinal(sealed.copyOfRange(12, sealed.size)))
    }.getOrNull()

    fun clear() = prefs.edit().remove("secret").apply()

    fun saved(): Boolean = prefs.contains("secret")
}

@OptIn(UnstableApi::class)
class Graph(val app: Application) {
    val isTv: Boolean = run {
        val ui = app.getSystemService(Context.UI_MODE_SERVICE) as UiModeManager
        ui.currentModeType == Configuration.UI_MODE_TYPE_TELEVISION ||
            app.packageManager.hasSystemFeature(PackageManager.FEATURE_LEANBACK) ||
            app.packageManager.hasSystemFeature("amazon.hardware.fire_tv")
    }
    private val prefs = app.getSharedPreferences("clearstream", Context.MODE_PRIVATE)
    val settings = Settings(prefs, isTv)
    val credentials = Credentials(app.getSharedPreferences("clearstream-auth", Context.MODE_PRIVATE))

    private val cookiePrefs = app.getSharedPreferences("clearstream-cookies", Context.MODE_PRIVATE)
    val api = ApiClient(settings.server, object : CookieStore {
        override fun load(): List<String> = cookiePrefs.getString("cookies", "")!!.split('\n').filter { it.isNotBlank() }
        override fun save(cookies: List<String>) = cookiePrefs.edit().putString("cookies", cookies.joinToString("\n")).apply()
    }, userAgent = ApiClient.agentFor(BuildConfig.VERSION_NAME, Build.VERSION.RELEASE ?: "", Build.MODEL ?: "", isTv)).also { api ->
        api.reauthenticate = reauth@{
            val user = settings.username
            // Day 22: only as the password's own account (Who's watching? may have made someone else the TV's person).
            if (user.isEmpty() || !Who.samePerson(settings.passwordUser, user)) return@reauth false
            val password = credentials.load() ?: return@reauth false
            runCatching { api.login(user, password).authenticated }.getOrDefault(false)
        }
    }

    init {
        // Day 22: a password saved before day 22 is the account signed in then.
        if (settings.passwordUser == null && settings.username.isNotEmpty() && credentials.saved()) settings.passwordUser = settings.username
    }

    /** Day 22 (tv/Who.kt): who this TV is watching as. */
    val who = WhoMemory({ settings.who }, { settings.who = it })

    /** Downloaded fragments live in the app's own storage (removed with the app, never in a public folder). */
    val cacheDir = File(app.filesDir, "greedy")
    val cache: SimpleCache by lazy { SimpleCache(cacheDir, NoOpCacheEvictor(), StandaloneDatabaseProvider(app)) }
    val store: SimpleCacheStore by lazy {
        SimpleCacheStore(cache, app.filesDir, app.getSharedPreferences("clearstream-cache", Context.MODE_PRIVATE)) {
            settings.budgetGb.toLong() * 1024 * 1024 * 1024
        }
    }

    /** D9-3: progress the server didn't get yet, per account and file, until it answers again. */
    private val unsentPrefs = app.getSharedPreferences("clearstream-unsent", Context.MODE_PRIVATE)
    val unsent = Unsent(object : PointStore {
        override fun read(): Map<String, String> = unsentPrefs.all.mapNotNull { (k, v) -> (v as? String)?.let { k to it } }.toMap()
        override fun write(key: String, value: String?) {
            unsentPrefs.edit().apply { if (value == null) remove(key) else putString(key, value) }.apply()
        }
    })

    val playback: PlaybackController by lazy { PlaybackController(app, this) }
}
